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


class HazardTriggerRequest(BaseModel):
    lat: float | None = None
    lng: float | None = None
    radius_m: float = 800.0
    type: str = "flood"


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
    return await coordinator.handle_request(req.camp_id, req.items)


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


@app.post("/api/reset")
async def reset_state() -> dict[str, Any]:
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
