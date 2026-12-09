from unittest.mock import AsyncMock

import pytest
from fastapi.testclient import TestClient

import main
from agents.hazard import hazard_agent
from agents.route import route_agent
from bus import bus
from state import state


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
    state.reset()
    bus.clear()


def test_health(client):
    r = client.get("/health")
    assert r.status_code == 200
    assert r.json() == {"status": "ok"}


def test_state_and_reset(client):
    r = client.get("/api/state")
    assert r.status_code == 200
    data = r.json()
    assert len(data["suppliers"]) == 3
    assert len(data["camps"]) == 2
    assert len(data["vehicles"]) == 4

    rr = client.post("/api/reset")
    assert rr.status_code == 200
    assert rr.json()["status"] == "reset"


def test_requests_and_hazard_trigger(client):
    req = client.post(
        "/api/requests",
        json={"camp_id": "camp-lbnagar", "items": {"water": 20, "food": 10}, "priority": "high"},
    )
    assert req.status_code == 200
    body = req.json()
    assert body["ok"] is True
    assert len(body["dispatched"]) >= 1
    assert body["order"]["priority"] == "high"

    hz = client.post("/api/hazard/trigger", json={})
    assert hz.status_code == 200
    assert hz.json()["hazard"]["type"] == "flood"
