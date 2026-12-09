import asyncio
import json
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from dotenv import load_dotenv
from fastapi import FastAPI
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

load_dotenv()

from agents.coordinator import coordinator
from agents.hazard import hazard_agent
from bus import bus
from sim import sim_loop
from state import state

STATIC_DIR = Path(__file__).parent / "static"


class ReliefRequest(BaseModel):
    camp_id: str
    items: dict[str, int]
    priority: str = "normal"


class HazardTriggerRequest(BaseModel):
    lat: float | None = None
    lng: float | None = None
    radius_m: float = 800.0
    type: str = "flood"


class RainSimRequest(BaseModel):
    location_name: str | None = None
    camp_id: str | None = None


@asynccontextmanager
async def lifespan(app: FastAPI):
    state.load_seed()
    sim_task = asyncio.create_task(sim_loop())
    weather_task = asyncio.create_task(hazard_agent.weather_loop())
    try:
        yield
    finally:
        sim_task.cancel()
        weather_task.cancel()
        await asyncio.gather(sim_task, weather_task, return_exceptions=True)


app = FastAPI(
    title="Autonomous Emergency Response & Supply Chain Logistics Swarm",
    lifespan=lifespan,
)

if STATIC_DIR.exists():
    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


@app.get("/")
async def index():
    index_file = STATIC_DIR / "index.html"
    if index_file.exists():
        return FileResponse(str(index_file))
    return {"status": "ok", "message": "Frontend not yet built"}


@app.get("/health")
async def health() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/api/state")
async def get_state() -> dict[str, Any]:
    return state.snapshot()


@app.post("/api/requests")
async def create_request(req: ReliefRequest) -> dict[str, Any]:
    return await coordinator.handle_request(req.camp_id, req.items, priority=req.priority)


@app.post("/api/hazard/trigger")
async def trigger_hazard(req: HazardTriggerRequest | None = None) -> dict[str, Any]:
    lat = req.lat if req else None
    lng = req.lng if req else None
    radius_m = req.radius_m if req else 800.0
    hazard_type = req.type if req else "flood"

    if lat is None or lng is None:
        # Place hazard 45% along an active vehicle's remaining route
        active = [
            v
            for v in state.vehicles
            if v["status"] in ("en_route", "rerouting") and v.get("route")
        ]
        if active:
            veh = active[0]
            remaining = veh["route"][veh["route_index"] :]
            if len(remaining) >= 3:
                pt = remaining[max(1, int(len(remaining) * 0.45))]
                lat, lng = pt[0], pt[1]
            else:
                lat, lng = veh["position"]["lat"], veh["position"]["lng"]
        else:
            # Default central Hyderabad location if no active vehicle
            lat, lng = 17.4150, 78.4500

    hazard = hazard_agent.add_zone(lat, lng, radius_m, hazard_type)
    replan = await coordinator.handle_hazard(hazard)
    return {"hazard": hazard, "replan": replan}


autopilot_task: asyncio.Task | None = None


def _pick_hazard_point(vehicle_idx: int = 0) -> tuple[float, float]:
    active = [
        v
        for v in state.vehicles
        if v["status"] in ("en_route", "rerouting") and v.get("route")
    ]
    if active:
        veh = active[min(vehicle_idx, len(active) - 1)]
        remaining = veh["route"][veh["route_index"] :]
        if len(remaining) >= 3:
            pt = remaining[max(1, int(len(remaining) * 0.45))]
            return pt[0], pt[1]
        return veh["position"]["lat"], veh["position"]["lng"]
    return (17.4150, 78.4500) if vehicle_idx == 0 else (17.4350, 78.4200)


async def _run_autopilot() -> None:
    def _step(label: str, running: bool = True) -> None:
        state.autopilot = {"running": running, "step": label}
        bus.publish("System", "All", "autopilot_status", label, {"running": running, "step": label})

    try:
        _step("t=0s: Weather scan")
        await hazard_agent.poll_weather_once()

        await asyncio.sleep(3.0)
        _step("t=3s: High-priority order (LB Nagar)")
        await coordinator.handle_request(
            "camp-lbnagar",
            {"water": 30, "food": 25, "medicine": 15, "blankets": 15},
            priority="high",
        )

        await asyncio.sleep(5.0)
        _step("t=8s: Normal order (Kukatpally)")
        await coordinator.handle_request(
            "camp-kukatpally",
            {"water": 25, "food": 20, "medicine": 10, "blankets": 10},
            priority="normal",
        )

        await asyncio.sleep(12.0)
        _step("t=20s: Flood zone on active route")
        lat1, lng1 = _pick_hazard_point(0)
        hz1 = hazard_agent.add_zone(lat1, lng1, 800.0, "flood")
        await coordinator.handle_hazard(hz1)

        await asyncio.sleep(15.0)
        _step("t=35s: Road closure on another route")
        lat2, lng2 = _pick_hazard_point(1)
        hz2 = hazard_agent.add_zone(lat2, lng2, 800.0, "road_closure")
        await coordinator.handle_hazard(hz2)

        await asyncio.sleep(2.0)
        _step("Completed", running=False)
        bus.publish(
            "Coordinator",
            "All",
            "coordinator_summary",
            "[LOW RISK] Autopilot demo completed: weather scanned, 2 orders coordinated, 2 hazards handled. (via fallback)",
            {"risk": "low", "llm": "fallback"},
        )
    except asyncio.CancelledError:
        state.autopilot = {"running": False, "step": "Idle"}
        raise


@app.post("/api/weather/simulate_rain")
async def simulate_rain(req: RainSimRequest | None = None) -> dict[str, Any]:
    loc_name = req.location_name if req else None
    if not loc_name and req and req.camp_id:
        camp = state.get_camp(req.camp_id)
        if camp:
            loc_name = camp["name"]
    if not loc_name and state.camps:
        loc_name = state.camps[0]["name"]
    if not loc_name:
        return {"ok": False, "error": "No location available"}
    ov = hazard_agent.set_rain_override(loc_name)
    await hazard_agent.poll_weather_once()
    return {"ok": True, "location": loc_name, "override": ov}


@app.post("/api/autopilot/start")
async def start_autopilot() -> dict[str, Any]:
    global autopilot_task
    if autopilot_task and not autopilot_task.done():
        return {"status": "already_running", "autopilot": state.autopilot}
    hazard_agent.clear_overrides()
    state.reset()
    bus.clear()
    state.autopilot = {"running": True, "step": "t=0s: Starting autopilot"}
    autopilot_task = asyncio.create_task(_run_autopilot())
    return {"status": "started", "autopilot": state.autopilot}


@app.post("/api/reset")
async def reset_state() -> dict[str, Any]:
    global autopilot_task
    if autopilot_task and not autopilot_task.done():
        autopilot_task.cancel()
        await asyncio.gather(autopilot_task, return_exceptions=True)
    autopilot_task = None
    hazard_agent.clear_overrides()
    state.reset()
    bus.clear()
    bus.publish("System", "All", "system_reset", "Simulation state reset to seed data.")
    return {"status": "reset", "state": state.snapshot()}


@app.get("/api/events")
async def stream_events():
    q = bus.subscribe()

    async def event_generator():
        try:
            for ev in list(bus.events[-100:]):
                yield f"data: {json.dumps(ev)}\n\n"
            while True:
                try:
                    ev = await asyncio.wait_for(q.get(), timeout=15.0)
                    yield f"data: {json.dumps(ev)}\n\n"
                except asyncio.TimeoutError:
                    yield ": keepalive\n\n"
        finally:
            bus.unsubscribe(q)

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )
