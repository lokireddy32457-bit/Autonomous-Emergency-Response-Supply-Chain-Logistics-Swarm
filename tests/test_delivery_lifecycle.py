import asyncio
from unittest.mock import AsyncMock

import pytest

import sim
from agents.coordinator import coordinator
from agents.route import route_agent
from bus import bus
from state import state


@pytest.fixture(autouse=True)
def reset_state_and_bus():
    state.reset()
    bus.clear()
    yield
    state.reset()
    bus.clear()


@pytest.mark.asyncio
async def test_complete_delivery_updates_order_camp_vehicle_and_bus():
    veh = state.get_vehicle("veh-4")
    camp = state.get_camp("camp-lbnagar")
    assert veh is not None and camp is not None

    order = {
        "id": "ord-deliv1",
        "camp_id": "camp-lbnagar",
        "camp": camp["name"],
        "items": {"water": 25, "food": 15},
        "priority": "normal",
        "status": "in_transit",
        "supplier": "Uppal Logistics Base",
        "vehicle": veh["name"],
        "eta_min": 4.2,
        "created_at": "2026-12-09T10:00:00+00:00",
    }
    state.orders.append(order)

    veh["status"] = "en_route"
    veh["destination_camp_id"] = "camp-lbnagar"
    veh["cargo"] = {"water": 25, "food": 15}
    veh["order_id"] = order["id"]

    await sim._complete_delivery(veh, tick=10)

    assert order["status"] == "delivered"
    assert order["eta_min"] == 0.0
    assert camp["received"]["water"] == 25
    assert camp["received"]["food"] == 15
    assert veh["status"] == "delivered"
    assert veh["_return_at"] == 15

    delivered_events = [e for e in bus.events if e["type"] == "vehicle_delivered"]
    assert len(delivered_events) == 1
    assert delivered_events[0]["data"]["order_id"] == order["id"]
    assert delivered_events[0]["data"]["vehicle_id"] == veh["id"]


@pytest.mark.asyncio
async def test_vehicle_returns_to_idle_after_return_tick(monkeypatch):
    veh = state.get_vehicle("veh-4")
    sup = state.get_supplier("sup-uppal")
    assert veh is not None and sup is not None

    veh["status"] = "delivered"
    veh["_return_at"] = 2
    veh["position"] = {"lat": 17.3457, "lng": 78.5522}
    veh["route"] = [[17.4058, 78.5591], [17.3457, 78.5522]]
    veh["route_index"] = 1
    veh["previous_route"] = [[17.40, 78.55]]
    veh["destination_camp_id"] = "camp-lbnagar"
    veh["cargo"] = {"water": 10}
    veh["order_id"] = "ord-ret1"

    ticks = 0

    async def fake_sleep(_seconds):
        nonlocal ticks
        ticks += 1
        if ticks > 2:
            raise asyncio.CancelledError

    monkeypatch.setattr(sim.asyncio, "sleep", fake_sleep)
    monkeypatch.setattr(coordinator, "dispatch_pending_orders", AsyncMock(return_value=None))

    with pytest.raises(asyncio.CancelledError):
        await sim.sim_loop()

    assert veh["status"] == "idle"
    assert veh["position"] == {"lat": sup["lat"], "lng": sup["lng"]}
    assert veh["route"] == []
    assert veh["route_index"] == 0
    assert veh["previous_route"] == []
    assert veh["destination_camp_id"] is None
    assert veh["cargo"] == {}
    assert "order_id" not in veh
    assert "_return_at" not in veh

    returned_events = [e for e in bus.events if e["type"] == "vehicle_returned"]
    assert len(returned_events) == 1
    assert returned_events[0]["data"]["vehicle_id"] == veh["id"]


@pytest.mark.asyncio
async def test_dispatch_pending_orders_respects_priority_and_fifo(monkeypatch):
    # Keep only veh-4 idle so only one pending order can be dispatched
    for vid in ("veh-1", "veh-2", "veh-3"):
        v = state.get_vehicle(vid)
        assert v is not None
        v["status"] = "en_route"

    async def fake_plan_route(origin, dest, label=""):
        return {
            "coordinates": [[origin["lat"], origin["lng"]], [dest["lat"], dest["lng"]]],
            "distance_m": 5000.0,
            "duration_s": 300.0,
            "source": "mock",
        }

    monkeypatch.setattr(route_agent, "plan_route", fake_plan_route)

    alloc = {
        "supplier_id": "sup-uppal",
        "supplier_name": "Uppal Logistics Base",
        "origin": {"lat": 17.4058, "lng": 78.5591},
        "items": {"water": 10},
        "distance_km": 6.0,
    }

    ord_normal_old = {
        "id": "ord-norm-1",
        "camp_id": "camp-lbnagar",
        "camp": "LB Nagar Relief Camp",
        "items": {"water": 10},
        "priority": "normal",
        "status": "pending",
        "supplier": None,
        "vehicle": None,
        "eta_min": None,
        "created_at": "2026-12-09T10:00:00+00:00",
        "_pending_allocs": [dict(alloc)],
    }
    ord_high_second = {
        "id": "ord-high-2",
        "camp_id": "camp-lbnagar",
        "camp": "LB Nagar Relief Camp",
        "items": {"water": 10},
        "priority": "high",
        "status": "pending",
        "supplier": None,
        "vehicle": None,
        "eta_min": None,
        "created_at": "2026-12-09T10:02:00+00:00",
        "_pending_allocs": [dict(alloc)],
    }
    ord_high_first = {
        "id": "ord-high-1",
        "camp_id": "camp-lbnagar",
        "camp": "LB Nagar Relief Camp",
        "items": {"water": 10},
        "priority": "high",
        "status": "pending",
        "supplier": None,
        "vehicle": None,
        "eta_min": None,
        "created_at": "2026-12-09T10:01:00+00:00",
        "_pending_allocs": [dict(alloc)],
    }
    state.orders.extend([ord_normal_old, ord_high_second, ord_high_first])

    await coordinator.dispatch_pending_orders()

    assert ord_high_first["status"] == "in_transit"
    assert ord_high_first["vehicle"] == "Charlie-1 (Truck)"
    assert ord_high_second["status"] == "pending"
    assert len(ord_high_second["_pending_allocs"]) == 1
    assert ord_normal_old["status"] == "pending"
    assert len(ord_normal_old["_pending_allocs"]) == 1


@pytest.mark.asyncio
async def test_partial_allocation_retains_undispatched_allocation(monkeypatch):
    # Only veh-4 (at sup-uppal) is idle; other vehicles are busy
    for vid in ("veh-1", "veh-2", "veh-3"):
        v = state.get_vehicle(vid)
        assert v is not None
        v["status"] = "en_route"

    async def fake_plan_route(origin, dest, label=""):
        return {
            "coordinates": [[origin["lat"], origin["lng"]], [dest["lat"], dest["lng"]]],
            "distance_m": 6000.0,
            "duration_s": 400.0,
            "source": "mock",
        }

    monkeypatch.setattr(route_agent, "plan_route", fake_plan_route)
    monkeypatch.delenv("LLM_API_KEY", raising=False)
    monkeypatch.delenv("GROQ_API_KEY", raising=False)

    # Uppal has 160 water; requesting 200 forces a 2-supplier split (Uppal + Charminar/Hitec)
    res = await coordinator.handle_request("camp-lbnagar", {"water": 200}, priority="high")
    assert res["ok"] is True
    assert len(res["dispatched"]) == 1

    order = state.orders[-1]
    assert len(order.get("_pending_allocs", [])) == 1


@pytest.mark.asyncio
async def test_duplicate_complete_delivery_is_idempotent():
    veh = state.get_vehicle("veh-4")
    camp = state.get_camp("camp-lbnagar")
    assert veh is not None and camp is not None

    veh["status"] = "en_route"
    veh["destination_camp_id"] = "camp-lbnagar"
    veh["cargo"] = {"water": 20}
    veh["order_id"] = "ord-dup1"

    await sim._complete_delivery(veh, tick=10)
    await sim._complete_delivery(veh, tick=10)

    assert camp["received"]["water"] == 20


@pytest.mark.asyncio
async def test_multi_vehicle_first_arrival_keeps_order_active_then_second_completes():
    v1 = state.get_vehicle("veh-1")
    v2 = state.get_vehicle("veh-3")
    camp = state.get_camp("camp-lbnagar")
    assert v1 is not None and v2 is not None and camp is not None

    order = {
        "id": "ord-multi1",
        "camp_id": "camp-lbnagar",
        "camp": camp["name"],
        "items": {"water": 50},
        "priority": "high",
        "status": "in_transit",
        "supplier": "Hitec City Relief Hub, Charminar Central Depot",
        "vehicle": f"{v1['name']}, {v2['name']}",
        "eta_min": 5.5,
        "created_at": "2026-12-09T10:00:00+00:00",
        "_total_allocs": 2,
        "_delivered_allocs": 0,
    }
    state.orders.append(order)

    v1["status"] = "en_route"
    v1["destination_camp_id"] = "camp-lbnagar"
    v1["cargo"] = {"water": 30}
    v1["order_id"] = order["id"]

    v2["status"] = "en_route"
    v2["destination_camp_id"] = "camp-lbnagar"
    v2["cargo"] = {"water": 20}
    v2["order_id"] = order["id"]

    # First vehicle arrives
    await sim._complete_delivery(v1, tick=10)
    assert camp["received"]["water"] == 30
    assert order["status"] == "in_transit"
    assert order["eta_min"] == 5.5

    # Second vehicle arrives
    await sim._complete_delivery(v2, tick=12)
    assert camp["received"]["water"] == 50
    assert order["status"] == "delivered"
    assert order["eta_min"] == 0.0


@pytest.mark.asyncio
async def test_order_with_pending_allocation_does_not_become_delivered():
    v1 = state.get_vehicle("veh-4")
    camp = state.get_camp("camp-lbnagar")
    assert v1 is not None and camp is not None

    order = {
        "id": "ord-pend1",
        "camp_id": "camp-lbnagar",
        "camp": camp["name"],
        "items": {"water": 200},
        "priority": "high",
        "status": "in_transit",
        "supplier": "Uppal Logistics Base",
        "vehicle": v1["name"],
        "eta_min": 4.0,
        "created_at": "2026-12-09T10:00:00+00:00",
        "_total_allocs": 2,
        "_delivered_allocs": 0,
        "_pending_allocs": [{"supplier_id": "sup-charminar", "items": {"water": 40}}],
    }
    state.orders.append(order)

    v1["status"] = "en_route"
    v1["destination_camp_id"] = "camp-lbnagar"
    v1["cargo"] = {"water": 160}
    v1["order_id"] = order["id"]

    await sim._complete_delivery(v1, tick=10)
    assert camp["received"]["water"] == 160
    assert order["status"] == "pending"
    assert order["eta_min"] == 4.0


@pytest.mark.asyncio
async def test_unroutable_second_allocation_stays_pending_then_completes_when_route_available(monkeypatch):
    camp = state.get_camp("camp-lbnagar")
    assert camp is not None

    route_calls = 0

    async def flaky_plan_route(origin, dest, label=""):
        nonlocal route_calls
        route_calls += 1
        # First call succeeds (Uppal), second call fails (Charminar), third call succeeds on retry
        if route_calls == 2:
            return None
        return {
            "coordinates": [[origin["lat"], origin["lng"]], [dest["lat"], dest["lng"]]],
            "distance_m": 6000.0,
            "duration_s": 400.0,
            "source": "mock",
        }

    monkeypatch.setattr(route_agent, "plan_route", flaky_plan_route)
    monkeypatch.delenv("LLM_API_KEY", raising=False)
    monkeypatch.delenv("GROQ_API_KEY", raising=False)

    # 200 water forces 2-supplier split (Uppal 160 + Charminar 40)
    res = await coordinator.handle_request("camp-lbnagar", {"water": 200}, priority="high")
    assert res["ok"] is True
    assert len(res["dispatched"]) == 1

    order = state.orders[-1]
    assert order["_total_allocs"] == 2
    assert len(order.get("_pending_allocs", [])) == 1

    # First vehicle arrives while second allocation is still pending
    v1 = state.get_vehicle(res["dispatched"][0]["vehicle_id"])
    assert v1 is not None
    await sim._complete_delivery(v1, tick=10)
    assert camp["received"]["water"] == 160
    assert order["status"] == "pending"

    # Route becomes available -> retry dispatches pending allocation
    await coordinator.dispatch_pending_orders()
    assert order["status"] == "in_transit"
    assert order.get("_pending_allocs") == []

    # Second vehicle arrives -> order completes
    v2 = next(v for v in state.vehicles if v["status"] == "en_route" and v.get("order_id") == order["id"])
    await sim._complete_delivery(v2, tick=15)
    assert camp["received"]["water"] == 200
    assert order["status"] == "delivered"
    assert order["eta_min"] == 0.0


@pytest.mark.asyncio
async def test_all_allocations_unroutable_remain_pending_or_blocked_never_allocated(monkeypatch):
    async def no_route(origin, dest, label=""):
        return None

    monkeypatch.setattr(route_agent, "plan_route", no_route)
    monkeypatch.delenv("LLM_API_KEY", raising=False)
    monkeypatch.delenv("GROQ_API_KEY", raising=False)

    res = await coordinator.handle_request("camp-lbnagar", {"water": 20}, priority="normal")
    assert res["ok"] is False
    order = state.orders[-1]
    assert order["status"] in ("pending", "blocked")
    assert order["status"] != "allocated"
    assert len(order.get("_pending_allocs", [])) == 1
