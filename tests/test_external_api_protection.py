import asyncio
import json
from unittest.mock import AsyncMock

import httpx
import pytest

import agents.coordinator as coord_mod
import agents.hazard as hazard_mod
import agents.route as route_mod
from agents.coordinator import Coordinator
from agents.hazard import HazardAgent
from agents.route import RouteAgent
from bus import bus
from state import state


@pytest.fixture(autouse=True)
def reset_state():
    state.reset()
    bus.clear()
    yield
    state.reset()
    bus.clear()


def _fake_osrm_response(coords):
    class FakeResp:
        def raise_for_status(self):
            return None

        def json(self):
            return {
                "routes": [
                    {
                        "geometry": {"coordinates": [[lng, lat] for lat, lng in coords]},
                        "distance": 5000.0,
                        "duration": 360.0,
                    }
                ]
            }

    return FakeResp()


@pytest.mark.asyncio
async def test_osrm_cache_hit_and_current_hazard_recheck(monkeypatch):
    agent = RouteAgent()
    calls = 0

    class FakeClient:
        def __init__(self, *a, **kw):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def get(self, url, params=None):
            nonlocal calls
            calls += 1
            return _fake_osrm_response([[17.4435, 78.3772], [17.47, 78.39], [17.4948, 78.3996]])

    monkeypatch.setattr(route_mod.httpx, "AsyncClient", FakeClient)

    origin = {"lat": 17.4435, "lng": 78.3772}
    dest = {"lat": 17.4948, "lng": 78.3996}

    r1 = await agent.plan_route(origin, dest, label="test1")
    r2 = await agent.plan_route(origin, dest, label="test2")
    assert r1 is not None and r2 is not None
    assert calls == 1  # Second call hit cache

    # Add hazard intersecting cached route -> current hazards MUST be rechecked
    state.hazards.append({"id": "hz-new", "lat": 17.47, "lng": 78.39, "radius_m": 800.0, "type": "flood"})
    # Detours also hit same mocked coords -> returns None (not unsafe cached route!)
    r3 = await agent.plan_route(origin, dest, label="test3")
    assert r3 is None


@pytest.mark.asyncio
async def test_osrm_cache_expires_and_remains_bounded(monkeypatch):
    agent = RouteAgent()
    now = 1000.0
    monkeypatch.setattr(route_mod.time, "monotonic", lambda: now)

    calls = 0

    class FakeClient:
        def __init__(self, *a, **kw):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def get(self, url, params=None):
            nonlocal calls
            calls += 1
            return _fake_osrm_response([[17.40, 78.40], [17.45, 78.45]])

    monkeypatch.setattr(route_mod.httpx, "AsyncClient", FakeClient)

    await agent._call_osrm([(17.40, 78.40), (17.45, 78.45)])
    assert calls == 1

    now += route_mod.OSRM_CACHE_TTL_S + 1.0
    await agent._call_osrm([(17.40, 78.40), (17.45, 78.45)])
    assert calls == 2

    # Bound check: insert > 64 distinct keys
    for i in range(80):
        agent._set_cached((i,), [{"coordinates": [[17.4, 78.4]], "distance_m": 1.0, "duration_s": 1.0}])
    assert len(agent._route_cache) <= route_mod.OSRM_CACHE_MAX_ENTRIES


@pytest.mark.asyncio
async def test_osrm_semaphore_limits_concurrency_and_timeout_falls_back(monkeypatch):
    agent = RouteAgent()
    active = 0
    peak = 0

    class SlowClient:
        def __init__(self, *a, **kw):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def get(self, url, params=None):
            nonlocal active, peak
            active += 1
            peak = max(peak, active)
            await asyncio.sleep(0.05)
            active -= 1
            return _fake_osrm_response([[17.40, 78.40], [17.45, 78.45]])

    monkeypatch.setattr(route_mod.httpx, "AsyncClient", SlowClient)
    await asyncio.gather(
        *[agent._call_osrm([(17.40 + i * 0.01, 78.40), (17.45, 78.45)]) for i in range(8)]
    )
    assert peak <= route_mod.OSRM_MAX_CONCURRENT

    # Semaphore wait timeout falls back safely via plan_route
    monkeypatch.setattr(route_mod, "OSRM_SEMAPHORE_TIMEOUT_S", 0.01)
    for _ in range(route_mod.OSRM_MAX_CONCURRENT):
        await agent._osrm_sem.acquire()
    res = await agent.plan_route({"lat": 17.4435, "lng": 78.3772}, {"lat": 17.3457, "lng": 78.5522})
    for _ in range(route_mod.OSRM_MAX_CONCURRENT):
        agent._osrm_sem.release()
    assert res is not None and res["source"] == "fallback"


@pytest.mark.asyncio
async def test_osrm_malformed_json_falls_back_safely(monkeypatch):
    agent = RouteAgent()

    class BadClient:
        def __init__(self, *a, **kw):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def get(self, url, params=None):
            class Resp:
                def raise_for_status(self):
                    return None

                def json(self):
                    return {"routes": "not-a-list"}

            return Resp()

    monkeypatch.setattr(route_mod.httpx, "AsyncClient", BadClient)
    res = await agent.plan_route({"lat": 17.4435, "lng": 78.3772}, {"lat": 17.3457, "lng": 78.5522})
    assert res is not None and res["source"] == "fallback"


@pytest.mark.asyncio
async def test_open_meteo_cache_rain_override_and_overlapping_polls(monkeypatch):
    agent = HazardAgent()
    calls = 0

    class FakeWeatherClient:
        def __init__(self, *a, **kw):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def get(self, url, params=None):
            nonlocal calls
            calls += 1
            await asyncio.sleep(0.02)

            class Resp:
                def raise_for_status(self):
                    return None

                def json(self):
                    return [{"current": {"temperature_2m": 30.0, "precipitation": 0.0, "wind_speed_10m": 5.0}}] * 5

            return Resp()

    monkeypatch.setattr(hazard_mod.httpx, "AsyncClient", FakeWeatherClient)

    # Overlapping polls do not make duplicate external requests (lock + 15s cache)
    await asyncio.gather(agent.poll_weather_once(), agent.poll_weather_once())
    assert calls == 1

    # New rain override is evaluated even within 15s cache window
    monkeypatch.setattr(coord_mod.coordinator, "handle_hazard", AsyncMock(return_value={"rerouted": []}))
    agent.set_rain_override("LB Nagar Relief Camp")
    await agent.poll_weather_once()
    assert calls == 1
    assert state.weather["LB Nagar Relief Camp"]["source"] == "SIMULATED"
    assert len(state.hazards) == 1


@pytest.mark.asyncio
async def test_open_meteo_timeout_and_malformed_payload_preserve_rain_override(monkeypatch):
    agent = HazardAgent()
    monkeypatch.setattr(coord_mod.coordinator, "handle_hazard", AsyncMock(return_value={"rerouted": []}))

    class TimeoutClient:
        def __init__(self, *a, **kw):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def get(self, url, params=None):
            raise httpx.ReadTimeout("timeout")

    monkeypatch.setattr(hazard_mod.httpx, "AsyncClient", TimeoutClient)
    agent.set_rain_override("LB Nagar Relief Camp")
    await agent.poll_weather_once()
    assert len(state.hazards) == 1
    assert state.weather["LB Nagar Relief Camp"]["source"] == "SIMULATED"

    # Malformed payload does not crash
    agent.clear_overrides()
    agent._last_weather_ts = 0.0

    class MalformedClient:
        def __init__(self, *a, **kw):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def get(self, url, params=None):
            class Resp:
                def raise_for_status(self):
                    return None

                def json(self):
                    return "unexpected-string"

            return Resp()

    monkeypatch.setattr(hazard_mod.httpx, "AsyncClient", MalformedClient)
    await agent.poll_weather_once()
    assert any(e["text"] == "weather feed unavailable" for e in bus.events)


@pytest.mark.asyncio
async def test_llm_semaphore_concurrency_timeout_and_error_fallbacks(monkeypatch):
    coord = Coordinator()
    monkeypatch.setenv("LLM_API_KEY", "test-key-never-logged")
    monkeypatch.setenv("LLM_BASE_URL", "https://example.invalid/v1")

    active = 0
    peak = 0

    class SlowLLMClient:
        def __init__(self, *a, **kw):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def post(self, url, headers=None, json=None):
            nonlocal active, peak
            active += 1
            peak = max(peak, active)
            await asyncio.sleep(0.04)
            active -= 1

            class Resp:
                status_code = 200

                def raise_for_status(self):
                    return None

                def json(self_r):
                    return {"choices": [{"message": {"content": '{"summary":"All clear.","risk":"low"}'}}]}

            return Resp()

    monkeypatch.setattr(coord_mod.httpx, "AsyncClient", SlowLLMClient)
    results = await asyncio.gather(
        *[coord._summarize_with_llm("dispatch", {}, "fb", "low") for _ in range(6)]
    )
    assert peak <= coord_mod.LLM_MAX_CONCURRENT
    assert all(r["llm"] == "llm" for r in results)

    # Capacity wait timeout returns deterministic fallback
    monkeypatch.setattr(coord_mod, "LLM_SEMAPHORE_TIMEOUT_S", 0.01)
    for _ in range(coord_mod.LLM_MAX_CONCURRENT):
        await coord._llm_sem.acquire()
    fb_res = await coord._summarize_with_llm("dispatch", {}, "fallback text", "medium")
    for _ in range(coord_mod.LLM_MAX_CONCURRENT):
        coord._llm_sem.release()
    assert fb_res == {"summary": "fallback text", "risk": "medium", "llm": "fallback"}

    # 400 response_format retry compatibility
    monkeypatch.setattr(coord_mod, "LLM_SEMAPHORE_TIMEOUT_S", 1.5)
    post_calls = 0

    class CompatClient:
        def __init__(self, *a, **kw):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def post(self, url, headers=None, json=None):
            nonlocal post_calls
            post_calls += 1
            if post_calls == 1:
                class BadResp:
                    status_code = 400
                return BadResp()

            class OkResp:
                status_code = 200

                def raise_for_status(self):
                    return None

                def json(self_r):
                    return {"choices": [{"message": {"content": '```json\n{"summary":"Retried ok.","risk":"low"}\n```'}}]}

            return OkResp()

    monkeypatch.setattr(coord_mod.httpx, "AsyncClient", CompatClient)
    res_compat = await coord._summarize_with_llm("dispatch", {}, "fb", "low")
    assert res_compat == {"summary": "Retried ok.", "risk": "low", "llm": "llm"}

    # 429, 500, timeout, and malformed JSON all return deterministic fallback
    for exc_or_status in (429, 500, "timeout", "malformed"):
        class ErrClient:
            def __init__(self, *a, **kw):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *a):
                return False

            async def post(self, url, headers=None, json=None):
                if exc_or_status == "timeout":
                    raise httpx.ReadTimeout("timeout")
                if exc_or_status == "malformed":
                    class MalResp:
                        status_code = 200

                        def raise_for_status(self):
                            return None

                        def json(self_r):
                            return {"choices": "bad"}

                    return MalResp()

                class HttpErrResp:
                    status_code = exc_or_status

                    def raise_for_status(self):
                        raise httpx.HTTPStatusError("err", request=None, response=self)

                return HttpErrResp()

        monkeypatch.setattr(coord_mod.httpx, "AsyncClient", ErrClient)
        r = await coord._summarize_with_llm("dispatch", {}, "fb", "high")
        assert r == {"summary": "fb", "risk": "high", "llm": "fallback"}


@pytest.mark.asyncio
async def test_osrm_failure_selects_safe_fallback_or_returns_none_and_keeps_pending(monkeypatch, tmp_path):
    agent = RouteAgent()

    class FailClient:
        def __init__(self, *a, **kw):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def get(self, url, params=None):
            raise httpx.ConnectError("osrm down")

    monkeypatch.setattr(route_mod.httpx, "AsyncClient", FailClient)

    fb_file = tmp_path / "fallback.json"
    fb_file.write_text(
        json.dumps([
            {
                "coordinates": [[17.4058, 78.5591], [17.37, 78.55], [17.3457, 78.5522]],
                "distance_m": 6000.0,
                "duration_s": 400.0,
            },
            {
                "coordinates": [[17.4058, 78.5591], [17.40, 78.58], [17.3457, 78.5522]],
                "distance_m": 8000.0,
                "duration_s": 550.0,
            },
        ]),
        encoding="utf-8",
    )
    monkeypatch.setattr(route_mod, "FALLBACK_PATH", fb_file)

    # Hazard hits first fallback route -> safe second fallback route is selected
    state.hazards.append({"id": "hz-fb1", "lat": 17.37, "lng": 78.55, "radius_m": 800.0, "type": "flood"})
    safe_fb = await agent.plan_route({"lat": 17.4058, "lng": 78.5591}, {"lat": 17.3457, "lng": 78.5522})
    assert safe_fb is not None
    assert safe_fb["distance_m"] == 8000.0

    # Hazard also hits second fallback route -> plan_route returns None
    state.hazards.append({"id": "hz-fb2", "lat": 17.40, "lng": 78.58, "radius_m": 800.0, "type": "flood"})
    none_fb = await agent.plan_route({"lat": 17.4058, "lng": 78.5591}, {"lat": 17.3457, "lng": 78.5522})
    assert none_fb is None

    # Coordinator retains allocation in _pending_allocs and does not dispatch unsafe route
    monkeypatch.setattr(coord_mod.route_agent, "plan_route", agent.plan_route)
    monkeypatch.delenv("LLM_API_KEY", raising=False)
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    res = await coord_mod.coordinator.handle_request("camp-lbnagar", {"water": 20}, priority="high")
    assert res["ok"] is False
    assert res["dispatched"] == []
    assert state.orders[-1]["status"] == "pending"
    assert len(state.orders[-1].get("_pending_allocs", [])) == 1


@pytest.mark.asyncio
async def test_osrm_cache_deep_copy_and_6_decimal_precision(monkeypatch):
    agent = RouteAgent()
    calls = 0

    class FakeClient:
        def __init__(self, *a, **kw):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def get(self, url, params=None):
            nonlocal calls
            calls += 1
            return _fake_osrm_response([[17.400000, 78.400000], [17.450000, 78.450000]])

    monkeypatch.setattr(route_mod.httpx, "AsyncClient", FakeClient)

    r1 = await agent.plan_route({"lat": 17.400000, "lng": 78.400000}, {"lat": 17.450000, "lng": 78.450000})
    assert r1 is not None
    # Mutate returned nested coordinates
    r1["coordinates"][0][0] = 99.0
    r1["coordinates"].append([88.0, 88.0])

    # Subsequent cache hit must not see the mutation
    r2 = await agent.plan_route({"lat": 17.400000, "lng": 78.400000}, {"lat": 17.450000, "lng": 78.450000})
    assert r2 is not None
    assert calls == 1
    assert r2["coordinates"][0][0] == 17.4
    assert len(r2["coordinates"]) == 2

    # Nearby route differing at 5th decimal place (0.00001 deg ~ 1.1m) must NOT collide
    await agent.plan_route({"lat": 17.400010, "lng": 78.400000}, {"lat": 17.450000, "lng": 78.450000})
    assert calls == 2
