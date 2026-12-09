import asyncio
from unittest.mock import AsyncMock

import httpx
import pytest
from fastapi.testclient import TestClient

import main
from agents.hazard import hazard_agent
from agents.route import route_agent
from bus import bus
from state import state


@pytest.fixture(autouse=True)
def clear_rate_limiter():
    main.rate_limiter._buckets.clear()
    yield
    main.rate_limiter._buckets.clear()


@pytest.fixture
def client(monkeypatch):
    monkeypatch.delenv("LLM_API_KEY", raising=False)
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    monkeypatch.setattr(hazard_agent, "poll_weather_once", AsyncMock(return_value=None))

    async def fake_osrm(waypoints, alternatives=True):
        coords = [[lat, lng] for lat, lng in waypoints]
        return [
            {
                "coordinates": coords,
                "distance_m": 6000.0,
                "duration_s": 450.0,
                "source": "mock-osrm",
            }
        ]

    monkeypatch.setattr(route_agent, "_call_osrm", fake_osrm)
    state.reset()
    bus.clear()
    with TestClient(main.app) as c:
        yield c
    if main.autopilot_task and not main.autopilot_task.done():
        main.autopilot_task.cancel()
    state.reset()
    bus.clear()


@pytest.mark.parametrize(
    "path,payload",
    [
        ("/api/requests", {"camp_id": "camp-lbnagar", "items": {"water": 5}}),
        ("/api/hazard/trigger", {}),
        ("/api/weather/simulate_rain", {"camp_id": "camp-lbnagar"}),
        ("/api/autopilot/start", None),
        ("/api/reset", None),
    ],
)
def test_protected_post_endpoints_return_429_and_retry_after(client, path, payload):
    limit, _ = main.RATE_LIMITS[path]
    for _ in range(limit):
        r = client.post(path, json=payload) if payload is not None else client.post(path)
        assert r.status_code != 429

    blocked = client.post(path, json=payload) if payload is not None else client.post(path)
    assert blocked.status_code == 429
    assert "Retry-After" in blocked.headers
    assert int(blocked.headers["Retry-After"]) >= 1
    assert "Rate limit exceeded" in blocked.json()["detail"]


@pytest.mark.asyncio
async def test_different_client_ips_have_independent_counters():
    limiter = main.RateLimiter({"/api/reset": (2, 60.0)})
    assert (await limiter.check("10.0.0.1", "/api/reset", now=100.0))[0] is True
    assert (await limiter.check("10.0.0.1", "/api/reset", now=100.1))[0] is True
    assert (await limiter.check("10.0.0.1", "/api/reset", now=100.2))[0] is False

    # Independent IP is not affected
    assert (await limiter.check("10.0.0.2", "/api/reset", now=100.2))[0] is True


def test_x_forwarded_for_does_not_bypass_rate_limit(client):
    limit, _ = main.RATE_LIMITS["/api/reset"]
    for i in range(limit):
        r = client.post("/api/reset", headers={"X-Forwarded-For": f"1.2.3.{i}"})
        assert r.status_code == 200

    blocked = client.post("/api/reset", headers={"X-Forwarded-For": "9.9.9.9"})
    assert blocked.status_code == 429


def test_get_endpoints_are_not_rate_limited(client):
    for _ in range(30):
        assert client.get("/health").status_code == 200
        assert client.get("/api/state").status_code == 200


@pytest.mark.asyncio
async def test_sse_events_endpoint_is_not_rate_limited():
    # Confirm RateLimitMiddleware passes GET /api/events through without touching limiter
    called = False

    async def dummy_app(scope, receive, send):
        nonlocal called
        called = True

    mw = main.RateLimitMiddleware(dummy_app, main.rate_limiter)
    await mw({"type": "http", "method": "GET", "path": "/api/events", "client": ("1.1.1.1", 1234)}, None, None)
    assert called is True


@pytest.mark.asyncio
async def test_expired_rate_limit_entries_are_cleaned_up():
    limiter = main.RateLimiter({"/api/reset": (2, 10.0)}, max_keys=2)
    await limiter.check("10.0.0.1", "/api/reset", now=0.0)
    await limiter.check("10.0.0.2", "/api/reset", now=0.0)
    assert len(limiter._buckets) == 2

    # Advance time past window (10s) -> adding a 3rd key evicts expired entries
    await limiter.check("10.0.0.3", "/api/reset", now=15.0)
    assert ("10.0.0.1", "/api/reset") not in limiter._buckets
    assert ("10.0.0.2", "/api/reset") not in limiter._buckets
    assert ("10.0.0.3", "/api/reset") in limiter._buckets


def test_oversized_content_length_returns_413(client):
    oversized = "x" * (main.MAX_BODY_BYTES + 100)
    r = client.post(
        "/api/requests",
        content=f'{{"camp_id": "camp-lbnagar", "items": {{"water": 1}}, "pad": "{oversized}"}}',
        headers={"Content-Type": "application/json"},
    )
    assert r.status_code == 413
    assert "too large" in r.json()["detail"].lower()


@pytest.mark.asyncio
async def test_oversized_streamed_body_without_content_length_returns_413():
    async def chunk_gen():
        for _ in range(10):
            yield b"x" * 8192  # 80 KB total > 64 KB

    transport = httpx.ASGITransport(app=main.app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as ac:
        r = await ac.post(
            "/api/requests",
            content=chunk_gen(),
            headers={"Content-Type": "application/json"},
        )
    assert r.status_code == 413
    assert "too large" in r.json()["detail"].lower()


def test_normal_request_under_64kb_succeeds(client):
    r = client.post("/api/requests", json={"camp_id": "camp-lbnagar", "items": {"water": 10}})
    assert r.status_code == 200
    assert r.json()["ok"] is True
