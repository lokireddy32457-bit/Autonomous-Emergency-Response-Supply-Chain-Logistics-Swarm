import asyncio
import json
import math
import time
from collections import deque
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Literal

from dotenv import load_dotenv
from fastapi import FastAPI
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field, StrictInt, field_validator, model_validator

load_dotenv()

from agents.coordinator import coordinator
from agents.hazard import hazard_agent
from agents.supply import ITEM_KEYS
from bus import bus
from sim import sim_loop
from state import state

STATIC_DIR = Path(__file__).parent / "static"


class ReliefRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    camp_id: str = Field(min_length=1, max_length=64)
    items: dict[str, StrictInt] = Field(min_length=1)
    priority: Literal["normal", "high"] = "normal"

    @field_validator("camp_id")
    @classmethod
    def validate_camp_id(cls, v: str) -> str:
        valid_camps = {c["id"] for c in state.camps}
        if v not in valid_camps:
            raise ValueError(f"Unknown camp_id '{v}'")
        return v

    @field_validator("items")
    @classmethod
    def validate_items(cls, v: dict[str, int]) -> dict[str, int]:
        if not v:
            raise ValueError("items must not be empty")
        allowed = set(ITEM_KEYS)
        for key, qty in v.items():
            if key not in allowed:
                raise ValueError(f"Unsupported item '{key}'")
            if isinstance(qty, bool) or not isinstance(qty, int) or qty < 1 or qty > 1000:
                raise ValueError(f"Quantity for '{key}' must be an integer between 1 and 1000")
        return v


class HazardTriggerRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    lat: float | None = Field(default=None, ge=-90.0, le=90.0, allow_inf_nan=False)
    lng: float | None = Field(default=None, ge=-180.0, le=180.0, allow_inf_nan=False)
    radius_m: float = Field(default=800.0, gt=0.0, le=5000.0, allow_inf_nan=False)
    type: Literal["flood", "road_closure"] = "flood"

    @model_validator(mode="after")
    def validate_lat_lng_pair(self) -> "HazardTriggerRequest":
        if (self.lat is None) != (self.lng is None):
            raise ValueError("Both lat and lng must be provided together")
        return self


class RainSimRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    location_name: str | None = Field(default=None, min_length=1, max_length=120)
    camp_id: str | None = Field(default=None, min_length=1, max_length=64)

    @field_validator("location_name")
    @classmethod
    def validate_location_name(cls, v: str | None) -> str | None:
        if v is None:
            return v
        valid_locs = {s["name"] for s in state.suppliers} | {c["name"] for c in state.camps}
        if v not in valid_locs:
            raise ValueError(f"Unknown location_name '{v}'")
        return v

    @field_validator("camp_id")
    @classmethod
    def validate_camp_id(cls, v: str | None) -> str | None:
        if v is None:
            return v
        valid_camps = {c["id"] for c in state.camps}
        if v not in valid_camps:
            raise ValueError(f"Unknown camp_id '{v}'")
        return v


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


MAX_BODY_BYTES = 64 * 1024  # 64 KB

RATE_LIMITS: dict[str, tuple[int, float]] = {
    "/api/requests": (20, 60.0),
    "/api/hazard/trigger": (15, 60.0),
    "/api/weather/simulate_rain": (10, 60.0),
    "/api/autopilot/start": (5, 60.0),
    "/api/reset": (10, 60.0),
}


class RateLimiter:
    """Bounded per-IP, per-endpoint sliding-window in-memory rate limiter."""

    def __init__(self, limits: dict[str, tuple[int, float]], max_keys: int = 1024) -> None:
        self.limits = limits
        self.max_keys = max_keys
        self._buckets: dict[tuple[str, str], deque[float]] = {}
        self._lock = asyncio.Lock()

    async def check(self, client_ip: str, path: str, now: float | None = None) -> tuple[bool, int]:
        rule = self.limits.get(path)
        if not rule:
            return True, 0
        max_reqs, window = rule
        ts = time.monotonic() if now is None else now
        cutoff = ts - window
        key = (client_ip, path)

        async with self._lock:
            dq = self._buckets.get(key)
            if dq is None:
                if len(self._buckets) >= self.max_keys:
                    self._evict_expired_or_oldest(ts)
                dq = deque()
                self._buckets[key] = dq
            else:
                while dq and dq[0] <= cutoff:
                    dq.popleft()

            if len(dq) >= max_reqs:
                retry_after = max(1, math.ceil(window - (ts - dq[0])))
                return False, retry_after

            dq.append(ts)
            return True, 0

    def _evict_expired_or_oldest(self, now: float) -> None:
        expired_keys = []
        for k, dq in self._buckets.items():
            _, window = self.limits.get(k[1], (0, 60.0))
            cutoff = now - window
            while dq and dq[0] <= cutoff:
                dq.popleft()
            if not dq:
                expired_keys.append(k)
        for k in expired_keys:
            del self._buckets[k]
        while len(self._buckets) >= self.max_keys:
            oldest_key = min(self._buckets, key=lambda k: self._buckets[k][-1] if self._buckets[k] else 0.0)
            del self._buckets[oldest_key]


rate_limiter = RateLimiter(RATE_LIMITS)


class _BodyTooLargeError(Exception):
    pass


class BodySizeLimitMiddleware:
    """Reject HTTP request bodies exceeding max_bytes before buffering."""

    def __init__(self, app: Any, max_bytes: int = MAX_BODY_BYTES) -> None:
        self.app = app
        self.max_bytes = max_bytes

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope["type"] != "http" or scope.get("method") not in ("POST", "PUT", "PATCH"):
            await self.app(scope, receive, send)
            return

        for name, val in scope.get("headers", []):
            if name.lower() == b"content-length":
                try:
                    cl = int(val.decode("ascii"))
                except ValueError:
                    cl = -1
                if cl < 0 or cl > self.max_bytes:
                    resp = JSONResponse(
                        status_code=413,
                        content={"detail": f"Request body too large (max {self.max_bytes} bytes)."},
                    )
                    await resp(scope, receive, send)
                    return

        total = 0
        too_large = False
        response_started = False

        async def limited_receive() -> dict[str, Any]:
            nonlocal total, too_large
            msg = await receive()
            if msg["type"] == "http.request":
                total += len(msg.get("body", b""))
                if total > self.max_bytes:
                    too_large = True
                    raise _BodyTooLargeError()
            return msg

        async def tracked_send(msg: dict[str, Any]) -> None:
            nonlocal response_started
            if too_large:
                return
            if msg["type"] == "http.response.start":
                response_started = True
            await send(msg)

        try:
            await self.app(scope, limited_receive, tracked_send)
        except _BodyTooLargeError:
            pass

        if too_large and not response_started:
            resp = JSONResponse(
                status_code=413,
                content={"detail": f"Request body too large (max {self.max_bytes} bytes)."},
            )
            await resp(scope, receive, send)


class RateLimitMiddleware:
    """Enforce per-IP, per-endpoint rate limits on configured POST endpoints."""

    def __init__(self, app: Any, limiter: RateLimiter) -> None:
        self.app = app
        self.limiter = limiter

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope["type"] != "http" or scope.get("method") != "POST":
            await self.app(scope, receive, send)
            return

        path = scope.get("path", "")
        if path in self.limiter.limits:
            client = scope.get("client")
            client_ip = client[0] if client else "unknown"
            allowed, retry_after = await self.limiter.check(client_ip, path)
            if not allowed:
                resp = JSONResponse(
                    status_code=429,
                    content={"detail": f"Rate limit exceeded for {path}. Retry in {retry_after}s."},
                    headers={"Retry-After": str(retry_after)},
                )
                await resp(scope, receive, send)
                return

        await self.app(scope, receive, send)


app = FastAPI(
    title="Autonomous Emergency Response & Supply Chain Logistics Swarm",
    lifespan=lifespan,
)

app.add_middleware(RateLimitMiddleware, limiter=rate_limiter)
app.add_middleware(BodySizeLimitMiddleware, max_bytes=MAX_BODY_BYTES)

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
    gen = state.generation

    def _step(label: str, running: bool = True) -> None:
        if state.generation != gen:
            return
        state.autopilot = {"running": running, "step": label}
        bus.publish("System", "All", "autopilot_status", label, {"running": running, "step": label})

    try:
        _step("t=0s: Weather scan")
        await hazard_agent.poll_weather_once()
        if state.generation != gen:
            return

        await asyncio.sleep(3.0)
        if state.generation != gen:
            return
        _step("t=3s: High-priority order (LB Nagar)")
        await coordinator.handle_request(
            "camp-lbnagar",
            {"water": 30, "food": 25, "medicine": 15, "blankets": 15},
            priority="high",
        )
        if state.generation != gen:
            return

        await asyncio.sleep(5.0)
        if state.generation != gen:
            return
        _step("t=8s: Normal order (Kukatpally)")
        await coordinator.handle_request(
            "camp-kukatpally",
            {"water": 25, "food": 20, "medicine": 10, "blankets": 10},
            priority="normal",
        )
        if state.generation != gen:
            return

        await asyncio.sleep(12.0)
        if state.generation != gen:
            return
        _step("t=20s: Flood zone on active route")
        lat1, lng1 = _pick_hazard_point(0)
        hz1 = hazard_agent.add_zone(lat1, lng1, 800.0, "flood")
        await coordinator.handle_hazard(hz1)
        if state.generation != gen:
            return

        await asyncio.sleep(15.0)
        if state.generation != gen:
            return
        _step("t=35s: Road closure on another route")
        lat2, lng2 = _pick_hazard_point(1)
        hz2 = hazard_agent.add_zone(lat2, lng2, 800.0, "road_closure")
        await coordinator.handle_hazard(hz2)
        if state.generation != gen:
            return

        await asyncio.sleep(2.0)
        if state.generation != gen:
            return
        _step("Completed", running=False)
        bus.publish(
            "Coordinator",
            "All",
            "coordinator_summary",
            "[LOW RISK] Autopilot demo completed: weather scanned, 2 orders coordinated, 2 hazards handled. (via fallback)",
            {"risk": "low", "llm": "fallback"},
        )
    except asyncio.CancelledError:
        if state.generation == gen:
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
    if q is None:
        return JSONResponse(
            status_code=503,
            content={"detail": "Too many SSE subscribers. Try again later."},
            headers={"Retry-After": "5"},
        )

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
