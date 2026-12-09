from unittest.mock import AsyncMock

import pytest

from agents.dispatch import dispatch_agent
from agents.route import route_agent, route_hits_hazard
from agents.supply import supply_agent
from bus import bus
from state import haversine_m, state


@pytest.fixture(autouse=True)
def reset_state():
    state.reset()
    bus.clear()
    yield
    state.reset()
    bus.clear()


def test_haversine_m():
    assert haversine_m(17.4, 78.4, 17.4, 78.4) == pytest.approx(0.0, abs=1e-6)
    dist = haversine_m(17.4435, 78.3772, 17.3457, 78.5522)
    assert 20000 < dist < 23000


def test_route_hits_hazard():
    coords = [[17.40, 78.40], [17.41, 78.41], [17.42, 78.42]]
    hazards = [{"id": "hz-1", "lat": 17.41, "lng": 78.41, "radius_m": 500.0, "type": "flood"}]
    assert route_hits_hazard(coords, hazards) == hazards[0]
    far_hazards = [{"id": "hz-2", "lat": 17.90, "lng": 78.90, "radius_m": 500.0, "type": "flood"}]
    assert route_hits_hazard(coords, far_hazards) is None


def test_supply_allocate_multi_supplier_and_shortage():
    res = supply_agent.allocate("camp-lbnagar", {"water": 400})
    assert res["ok"] is True
    assert len(res["allocations"]) >= 2
    assert res["shortage"] == {}

    res_short = supply_agent.allocate("camp-lbnagar", {"water": 9999})
    assert res_short["ok"] is True
    assert res_short["shortage"]["water"] > 0


def test_dispatch_nearest_idle_with_capacity():
    # Mark Charlie-1 (at sup-uppal) as en_route so DispatchAgent must pick nearest idle with capacity >= 100
    charlie = state.get_vehicle("veh-4")
    assert charlie is not None
    charlie["status"] = "en_route"

    route_info = {
        "coordinates": [[17.4058, 78.5591], [17.3457, 78.5522]],
        "distance_m": 8000.0,
        "duration_s": 600.0,
        "source": "mock",
    }
    veh = dispatch_agent.dispatch("sup-uppal", "camp-lbnagar", {"water": 100}, route_info)
    assert veh is not None
    # Bravo-1 (veh-3, Charminar, cap 150) is closer to Uppal than Alpha-1 (veh-1, Hitec, cap 120)
    assert veh["id"] == "veh-3"
    assert veh["status"] == "en_route"


@pytest.mark.asyncio
async def test_replan_with_mocked_osrm(monkeypatch):
    veh = state.get_vehicle("veh-1")
    assert veh is not None
    veh["status"] = "en_route"
    veh["destination_camp_id"] = "camp-kukatpally"
    veh["position"] = {"lat": 17.45, "lng": 78.38}

    hazard = {"id": "hz-test", "lat": 17.47, "lng": 78.39, "radius_m": 800.0, "type": "flood"}
    state.hazards.append(hazard)

    direct_route = {
        "coordinates": [[17.45, 78.38], [17.47, 78.39], [17.4948, 78.3996]],
        "distance_m": 5000.0,
        "duration_s": 400.0,
        "source": "mock-osrm",
    }
    detour_route = {
        "coordinates": [[17.45, 78.38], [17.45, 78.43], [17.4948, 78.3996]],
        "distance_m": 8500.0,
        "duration_s": 650.0,
        "source": "mock-osrm",
    }

    mock_osrm = AsyncMock(side_effect=[[direct_route], [detour_route], [detour_route]])
    monkeypatch.setattr(route_agent, "_call_osrm", mock_osrm)

    new_route = await route_agent.replan(veh)
    assert new_route is not None
    assert new_route.get("detour") is True
    assert route_hits_hazard(new_route["coordinates"], state.hazards) is None
