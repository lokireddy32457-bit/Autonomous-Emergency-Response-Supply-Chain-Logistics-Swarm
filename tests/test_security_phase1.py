from pathlib import Path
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


@pytest.mark.parametrize(
    "payload",
    [
        {"camp_id": "camp-unknown", "items": {"water": 10}},
        {"camp_id": "camp-lbnagar", "items": {"gold": 10}},
        {"camp_id": "camp-lbnagar", "items": {}},
        {"camp_id": "camp-lbnagar", "items": {"water": 0}},
        {"camp_id": "camp-lbnagar", "items": {"water": -5}},
        {"camp_id": "camp-lbnagar", "items": {"water": 1001}},
        {"camp_id": "camp-lbnagar", "items": {"water": True}},
        {"camp_id": "camp-lbnagar", "items": {"water": 10}, "priority": "urgent"},
        {"camp_id": "camp-lbnagar", "items": {"water": 10}, "extra": "unexpected"},
    ],
)
def test_relief_request_rejects_invalid_inputs(client, payload):
    r = client.post("/api/requests", json=payload)
    assert r.status_code == 422


def test_relief_request_accepts_valid_input(client):
    r = client.post(
        "/api/requests",
        json={"camp_id": "camp-lbnagar", "items": {"water": 20, "food": 10}, "priority": "high"},
    )
    assert r.status_code == 200
    assert r.json()["ok"] is True


@pytest.mark.parametrize(
    "payload",
    [
        {"lat": 91.0, "lng": 78.4},
        {"lat": -91.0, "lng": 78.4},
        {"lat": 17.4, "lng": 181.0},
        {"lat": 17.4, "lng": -181.0},
        {"lat": 17.4},
        {"lng": 78.4},
        {"radius_m": 0},
        {"radius_m": -100},
        {"radius_m": 5001},
        {"type": "earthquake"},
        {"type": "<script>alert(1)</script>"},
        {"extra": 123},
    ],
)
def test_hazard_trigger_rejects_invalid_inputs(client, payload):
    r = client.post("/api/hazard/trigger", json=payload)
    assert r.status_code == 422


def test_hazard_trigger_accepts_valid_inputs(client):
    r = client.post(
        "/api/hazard/trigger",
        json={"lat": 17.4, "lng": 78.45, "radius_m": 1200.0, "type": "road_closure"},
    )
    assert r.status_code == 200
    assert r.json()["hazard"]["type"] == "road_closure"


@pytest.mark.parametrize(
    "payload",
    [
        {"location_name": "Unknown Hub"},
        {"camp_id": "camp-nonexistent"},
        {"extra": "bad"},
    ],
)
def test_simulate_rain_rejects_invalid_locations(client, payload):
    r = client.post("/api/weather/simulate_rain", json=payload)
    assert r.status_code == 422
    assert hazard_agent.rain_overrides == {}


def test_simulate_rain_accepts_valid_location(client):
    r = client.post("/api/weather/simulate_rain", json={"camp_id": "camp-lbnagar"})
    assert r.status_code == 200
    assert r.json()["ok"] is True
    assert "LB Nagar Relief Camp" in hazard_agent.rain_overrides


def test_frontend_app_js_has_no_innerhtml_sinks():
    js_path = Path(__file__).parent.parent / "static" / "app.js"
    js_text = js_path.read_text(encoding="utf-8")
    assert "innerHTML" not in js_text
    assert "textContent" in js_text
    assert "createElement" in js_text
