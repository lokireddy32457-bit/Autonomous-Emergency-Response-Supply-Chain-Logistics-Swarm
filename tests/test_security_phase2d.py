import asyncio

import pytest

import agents.hazard as hazard_mod
import main
import sim
from agents.coordinator import coordinator
from agents.hazard import hazard_agent
from agents.route import route_agent
from bus import bus
from state import state


@pytest.fixture(autouse=True)
def clean_state(monkeypatch):
    monkeypatch.delenv("LLM_API_KEY", raising=False)
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    hazard_agent.clear_overrides()
    hazard_agent._last_weather_ts = 0.0
    hazard_agent._cached_weather.clear()
    state.reset()
    bus.clear()
    yield
    hazard_agent.clear_overrides()
    state.reset()
    bus.clear()


@pytest.mark.asyncio
async def test_a_request_reset_race(monkeypatch):
    entered = asyncio.Event()
    release = asyncio.Event()

    async def paused_plan_route(origin, dest, label=""):
        entered.set()
        await release.wait()
        return {
            "coordinates": [[origin["lat"], origin["lng"]], [dest["lat"], dest["lng"]]],
            "distance_m": 5000.0,
            "duration_s": 300.0,
            "source": "mock",
        }

    monkeypatch.setattr(route_agent, "plan_route", paused_plan_route)

    task = asyncio.create_task(coordinator.handle_request("camp-lbnagar", {"water": 20}, priority="high"))
    await entered.wait()

    prev_gen = state.generation
    state.reset()
    bus.clear()
    assert state.generation == prev_gen + 1

    release.set()
    res = await task
    assert res["ok"] is False
    assert all(v["status"] == "idle" for v in state.vehicles)
    assert state.orders == []
    assert bus.events == []


@pytest.mark.asyncio
async def test_b_hazard_reset_race(monkeypatch):
    veh = state.get_vehicle("veh-1")
    assert veh is not None
    veh["status"] = "en_route"
    veh["destination_camp_id"] = "camp-kukatpally"
    veh["route"] = [[17.44, 78.38], [17.47, 78.39], [17.49, 78.40]]
    veh["route_index"] = 0
    hz = hazard_agent.add_zone(17.47, 78.39, 800.0, "flood")

    entered = asyncio.Event()
    release = asyncio.Event()

    async def paused_replan(_veh):
        entered.set()
        await release.wait()
        return {
            "coordinates": [[17.44, 78.38], [17.49, 78.40]],
            "distance_m": 6000.0,
            "duration_s": 400.0,
            "source": "mock",
        }

    monkeypatch.setattr(route_agent, "replan", paused_replan)

    task = asyncio.create_task(coordinator.handle_hazard(hz))
    await entered.wait()

    state.reset()
    bus.clear()
    release.set()

    res = await task
    assert res == {"rerouted": [], "blocked": []}
    assert state.reroutes_count == 0
    assert state.route_comparisons == []
    assert bus.events == []


@pytest.mark.asyncio
async def test_c_weather_reset_race(monkeypatch):
    entered = asyncio.Event()
    release = asyncio.Event()

    class PausedWeatherClient:
        def __init__(self, *a, **kw):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def get(self, url, params=None):
            entered.set()
            await release.wait()

            class Resp:
                def raise_for_status(self):
                    return None

                def json(self):
                    return [{"current": {"temperature_2m": 31.0, "precipitation": 0.0, "wind_speed_10m": 5.0}}] * 5

            return Resp()

    monkeypatch.setattr(hazard_mod.httpx, "AsyncClient", PausedWeatherClient)

    task = asyncio.create_task(hazard_agent.poll_weather_once())
    await entered.wait()

    state.reset()
    bus.clear()
    release.set()
    await task

    assert state.weather == {}
    assert state.hazards == []
    assert bus.events == []


@pytest.mark.asyncio
async def test_d_autopilot_cancellation_during_inflight_call(monkeypatch):
    entered = asyncio.Event()

    async def blocked_poll():
        entered.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(hazard_agent, "poll_weather_once", blocked_poll)

    main.autopilot_task = asyncio.create_task(main._run_autopilot())
    await entered.wait()

    res = await main.reset_state()
    assert res["status"] == "reset"
    assert main.autopilot_task is None
    assert state.autopilot == {"running": False, "step": "Idle"}
    assert state.orders == []


@pytest.mark.asyncio
async def test_e_old_generation_autopilot_cannot_mutate_new_generation(monkeypatch):
    entered = asyncio.Event()
    release = asyncio.Event()

    async def paused_poll():
        entered.set()
        await release.wait()

    async def noop_sleep(_secs):
        return None

    monkeypatch.setattr(hazard_agent, "poll_weather_once", paused_poll)
    monkeypatch.setattr(main.asyncio, "sleep", noop_sleep)

    old_task = asyncio.create_task(main._run_autopilot())
    await entered.wait()

    # Start a new generation via reset
    state.reset()
    bus.clear()
    release.set()
    await old_task

    assert state.orders == []
    assert state.hazards == []
    assert bus.events == []


@pytest.mark.asyncio
async def test_f_simultaneous_requests_remain_consistent(monkeypatch):
    async def fast_plan(origin, dest, label=""):
        await asyncio.sleep(0)
        return {
            "coordinates": [[origin["lat"], origin["lng"]], [dest["lat"], dest["lng"]]],
            "distance_m": 6000.0,
            "duration_s": 400.0,
            "source": "mock",
        }

    monkeypatch.setattr(route_agent, "plan_route", fast_plan)

    r1, r2 = await asyncio.gather(
        coordinator.handle_request("camp-lbnagar", {"water": 50}, priority="high"),
        coordinator.handle_request("camp-kukatpally", {"water": 50}, priority="normal"),
    )
    assert r1["ok"] is True and r2["ok"] is True
    assert len(state.orders) == 2

    active_order_ids = [v["order_id"] for v in state.vehicles if v.get("order_id")]
    # Each vehicle assigned to at most one active order, and both orders got distinct vehicles
    v_ids_1 = {d["vehicle_id"] for d in r1["dispatched"]}
    v_ids_2 = {d["vehicle_id"] for d in r2["dispatched"]}
    assert v_ids_1.isdisjoint(v_ids_2)
    assert len(active_order_ids) == 2


@pytest.mark.asyncio
async def test_g_pending_dispatch_concurrency_prevents_double_dispatch(monkeypatch):
    first_entered = asyncio.Event()
    release = asyncio.Event()
    calls = 0

    async def controlled_plan(origin, dest, label=""):
        nonlocal calls
        calls += 1
        first_entered.set()
        await release.wait()
        return {
            "coordinates": [[origin["lat"], origin["lng"]], [dest["lat"], dest["lng"]]],
            "distance_m": 5000.0,
            "duration_s": 300.0,
            "source": "mock",
        }

    monkeypatch.setattr(route_agent, "plan_route", controlled_plan)

    order = {
        "id": "ord-conc1",
        "camp_id": "camp-lbnagar",
        "camp": "LB Nagar Relief Camp",
        "items": {"water": 20},
        "priority": "high",
        "status": "pending",
        "supplier": None,
        "vehicle": None,
        "eta_min": None,
        "created_at": "2026-12-09T10:00:00+00:00",
        "_total_allocs": 1,
        "_delivered_allocs": 0,
        "_pending_allocs": [
            {
                "supplier_id": "sup-uppal",
                "supplier_name": "Uppal Logistics Base",
                "origin": {"lat": 17.4058, "lng": 78.5591},
                "items": {"water": 20},
                "distance_km": 6.0,
            }
        ],
    }
    state.orders.append(order)

    t1 = asyncio.create_task(coordinator.dispatch_pending_orders())
    await first_entered.wait()
    t2 = asyncio.create_task(coordinator.dispatch_pending_orders())
    release.set()
    await asyncio.gather(t1, t2)

    assert calls == 1
    assert order["_pending_allocs"] == []
    assigned = [v for v in state.vehicles if v.get("order_id") == "ord-conc1"]
    assert len(assigned) == 1


@pytest.mark.asyncio
async def test_h_sim_loop_reset_prevents_stale_fleet_status_or_dispatch(monkeypatch):
    entered = asyncio.Event()
    release = asyncio.Event()
    ticks = 0

    async def fake_sleep(_s):
        nonlocal ticks
        ticks += 1
        if ticks > 10:
            raise asyncio.CancelledError

    async def paused_dispatch():
        entered.set()
        await release.wait()

    monkeypatch.setattr(sim.asyncio, "sleep", fake_sleep)
    monkeypatch.setattr(coordinator, "dispatch_pending_orders", paused_dispatch)

    # Put a vehicle en_route and a pending alloc so tick 10 triggers dispatch_pending_orders
    veh = state.get_vehicle("veh-1")
    assert veh is not None
    veh["status"] = "en_route"
    veh["route"] = [[17.44, 78.37], [17.45, 78.38], [17.49, 78.40]]
    veh["route_index"] = 0
    state.orders.append({"id": "ord-sim1", "status": "pending", "_pending_allocs": [{"supplier_id": "sup-uppal"}]})

    loop_task = asyncio.create_task(sim.sim_loop())
    await entered.wait()

    # Reset while sim_loop is awaiting dispatch_pending_orders at tick 10
    state.reset()
    bus.clear()
    release.set()

    with pytest.raises(asyncio.CancelledError):
        await loop_task

    # Stale tick 10 must not publish fleet_status into the new generation
    assert not any(e["type"] == "fleet_status" for e in bus.events)
