import asyncio
import copy
import json
import math
import time
from pathlib import Path
from typing import Any

import httpx

from bus import bus
from state import haversine_m, state

OSRM_BASE = "https://router.project-osrm.org/route/v1/driving"
FALLBACK_PATH = Path(__file__).parent.parent / "data" / "fallback_routes.json"
OSRM_MAX_CONCURRENT = 4
OSRM_SEMAPHORE_TIMEOUT_S = 2.0
OSRM_CACHE_MAX_ENTRIES = 64
OSRM_CACHE_TTL_S = 300.0


def route_hits_hazard(
    coords: list[list[float]], hazards: list[dict[str, Any]]
) -> dict[str, Any] | None:
    """Return the first active hazard that intersects any point on coords, else None."""
    if not hazards or not coords:
        return None
    for pt in coords:
        lat, lng = pt[0], pt[1]
        for hz in hazards:
            if haversine_m(lat, lng, hz["lat"], hz["lng"]) < hz["radius_m"]:
                return hz
    return None


class RouteAgent:
    """Plans safe road routes via OSRM with hazard avoidance and fallback support."""

    NAME = "RouteAgent"

    def __init__(self) -> None:
        self._osrm_sem = asyncio.Semaphore(OSRM_MAX_CONCURRENT)
        self._route_cache: dict[tuple[Any, ...], tuple[float, list[dict[str, Any]]]] = {}

    def _get_cached(self, key: tuple[Any, ...]) -> list[dict[str, Any]] | None:
        entry = self._route_cache.get(key)
        if not entry:
            return None
        ts, routes = entry
        if time.monotonic() - ts >= OSRM_CACHE_TTL_S:
            self._route_cache.pop(key, None)
            return None
        return copy.deepcopy(routes)

    def _set_cached(self, key: tuple[Any, ...], routes: list[dict[str, Any]]) -> None:
        now = time.monotonic()
        expired = [k for k, (ts, _) in self._route_cache.items() if now - ts >= OSRM_CACHE_TTL_S]
        for k in expired:
            self._route_cache.pop(k, None)
        while len(self._route_cache) >= OSRM_CACHE_MAX_ENTRIES:
            oldest_key = min(self._route_cache, key=lambda k: self._route_cache[k][0])
            self._route_cache.pop(oldest_key, None)
        self._route_cache[key] = (now, copy.deepcopy(routes))

    async def _call_osrm(
        self, waypoints: list[tuple[float, float]], alternatives: bool = True
    ) -> list[dict[str, Any]]:
        use_alts = bool(alternatives and len(waypoints) == 2)
        cache_key = (
            tuple((round(float(lat), 6), round(float(lng), 6)) for lat, lng in waypoints),
            use_alts,
        )
        cached = self._get_cached(cache_key)
        if cached is not None:
            return cached

        coord_str = ";".join(f"{lng},{lat}" for lat, lng in waypoints)
        url = f"{OSRM_BASE}/{coord_str}"
        params = {
            "alternatives": "true" if use_alts else "false",
            "overview": "full",
            "geometries": "geojson",
        }
        await asyncio.wait_for(self._osrm_sem.acquire(), timeout=OSRM_SEMAPHORE_TIMEOUT_S)
        try:
            async with httpx.AsyncClient(timeout=8.0) as client:
                resp = await client.get(url, params=params)
                resp.raise_for_status()
                data = resp.json()
        finally:
            self._osrm_sem.release()

        if not isinstance(data, dict):
            raise ValueError("Invalid OSRM response: expected JSON object")
        raw_routes = data.get("routes")
        if not isinstance(raw_routes, list):
            raise ValueError("Invalid OSRM response: missing routes list")

        routes = []
        for r in raw_routes:
            if not isinstance(r, dict):
                continue
            geom_obj = r.get("geometry")
            if not isinstance(geom_obj, dict):
                continue
            geom = geom_obj.get("coordinates")
            if not isinstance(geom, list):
                continue
            # OSRM returns [lng, lat]; convert to [lat, lng]
            latlngs = [
                [float(c[1]), float(c[0])]
                for c in geom
                if isinstance(c, (list, tuple)) and len(c) >= 2
            ]
            if latlngs:
                routes.append(
                    {
                        "coordinates": latlngs,
                        "distance_m": float(r.get("distance", 0.0)),
                        "duration_s": float(r.get("duration", 0.0)),
                        "source": "osrm",
                        "detour": False,
                    }
                )
        if routes:
            self._set_cached(cache_key, routes)
        return routes

    def _perpendicular_waypoints(
        self,
        origin: dict[str, float],
        dest: dict[str, float],
        hazard: dict[str, Any],
    ) -> list[tuple[float, float]]:
        dlat = dest["lat"] - origin["lat"]
        dlng = dest["lng"] - origin["lng"]
        cos_lat = max(0.2, math.cos(math.radians(hazard["lat"])))
        vx = dlng * cos_lat
        vy = dlat
        norm = math.hypot(vx, vy)
        if norm < 1e-9:
            px, py = 1.0, 0.0
        else:
            px, py = -vy / norm, vx / norm

        radius = float(hazard["radius_m"])
        waypoints: list[tuple[float, float]] = []
        for offset_m in (max(radius * 1.8, 1500.0), max(radius * 3.2, 2800.0)):
            d_lat = (py * offset_m) / 111320.0
            d_lng = (px * offset_m) / (111320.0 * cos_lat)
            waypoints.append((hazard["lat"] + d_lat, hazard["lng"] + d_lng))
            waypoints.append((hazard["lat"] - d_lat, hazard["lng"] - d_lng))
        return waypoints

    def _load_fallback(
        self, origin: dict[str, float], dest: dict[str, float]
    ) -> dict[str, Any] | None:
        if not FALLBACK_PATH.exists():
            return None
        try:
            with FALLBACK_PATH.open("r", encoding="utf-8") as f:
                entries = json.load(f)
        except Exception:
            return None

        best: dict[str, Any] | None = None
        best_score = float("inf")
        for entry in entries:
            coords = entry.get("coordinates", [])
            if not coords or route_hits_hazard(coords, state.hazards):
                continue
            start_dist = haversine_m(
                origin["lat"], origin["lng"], coords[0][0], coords[0][1]
            )
            end_dist = haversine_m(
                dest["lat"], dest["lng"], coords[-1][0], coords[-1][1]
            )
            score = start_dist + end_dist
            if score < best_score and start_dist < 5000 and end_dist < 5000:
                best_score = score
                best = {
                    "coordinates": coords,
                    "distance_m": float(entry.get("distance_m", 0.0)),
                    "duration_s": float(entry.get("duration_s", 0.0)),
                    "source": "fallback",
                    "detour": False,
                }
        return best

    async def plan_route(
        self,
        origin: dict[str, float],
        dest: dict[str, float],
        label: str = "delivery",
    ) -> dict[str, Any] | None:
        osrm_routes: list[dict[str, Any]] = []
        osrm_failed = False
        try:
            osrm_routes = await self._call_osrm(
                [(origin["lat"], origin["lng"]), (dest["lat"], dest["lng"])],
                alternatives=True,
            )
        except Exception as exc:
            osrm_failed = True
            bus.publish(
                self.NAME,
                "Coordinator",
                "route_fallback",
                f"OSRM unavailable for {label} ({exc}); checking fallback routes.",
            )

        if osrm_failed or not osrm_routes:
            fb = self._load_fallback(origin, dest)
            if fb and route_hits_hazard(fb["coordinates"], state.hazards) is None:
                bus.publish(
                    self.NAME,
                    "Coordinator",
                    "route_planned",
                    f"Using cached fallback route for {label} ({fb['distance_m']/1000:.2f} km).",
                    {"source": "fallback"},
                )
                return fb
            bus.publish(
                self.NAME,
                "Coordinator",
                "route_failed",
                f"Route planning failed for {label}: OSRM unreachable and no safe fallback available.",
            )
            return None

        safe_routes = [
            r for r in osrm_routes if route_hits_hazard(r["coordinates"], state.hazards) is None
        ]
        if safe_routes:
            chosen = min(safe_routes, key=lambda r: r["distance_m"])
            bus.publish(
                self.NAME,
                "Coordinator",
                "route_planned",
                (
                    f"Safe OSRM route selected for {label}: {chosen['distance_m']/1000:.2f} km "
                    f"({len(safe_routes)}/{len(osrm_routes)} alternatives safe)."
                ),
                {"distance_m": chosen["distance_m"], "alternatives": len(osrm_routes)},
            )
            return chosen

        # All direct alternatives intersect a hazard -> retry once with perpendicular detour waypoint
        shortest = min(osrm_routes, key=lambda r: r["distance_m"])
        blocking_hz = route_hits_hazard(shortest["coordinates"], state.hazards)
        if blocking_hz:
            bus.publish(
                self.NAME,
                "Coordinator",
                "route_detour",
                (
                    f"All {len(osrm_routes)} OSRM route(s) for {label} intersect hazard "
                    f"{blocking_hz['id']}. Computing perpendicular detour waypoint..."
                ),
            )
            detour_candidates: list[dict[str, Any]] = []
            for wp in self._perpendicular_waypoints(origin, dest, blocking_hz):
                try:
                    res = await self._call_osrm(
                        [(origin["lat"], origin["lng"]), wp, (dest["lat"], dest["lng"])],
                        alternatives=False,
                    )
                    for r in res:
                        if route_hits_hazard(r["coordinates"], state.hazards) is None:
                            r["detour"] = True
                            detour_candidates.append(r)
                except Exception:
                    continue

            if detour_candidates:
                chosen = min(detour_candidates, key=lambda r: r["distance_m"])
                bus.publish(
                    self.NAME,
                    "Coordinator",
                    "route_planned",
                    (
                        f"Safe detour route found for {label}: {chosen['distance_m']/1000:.2f} km "
                        f"(avoids {blocking_hz['id']})."
                    ),
                    {"distance_m": chosen["distance_m"], "detour": True},
                )
                return chosen

        bus.publish(
            self.NAME,
            "Coordinator",
            "route_blocked",
            f"No safe route available for {label}; delivery blocked by active hazard(s).",
        )
        return None

    async def replan(self, vehicle: dict[str, Any]) -> dict[str, Any] | None:
        camp_id = vehicle.get("destination_camp_id")
        camp = state.get_camp(camp_id) if camp_id else None
        if not camp:
            return None
        return await self.plan_route(
            vehicle["position"],
            {"lat": camp["lat"], "lng": camp["lng"]},
            label=f"{vehicle['name']} -> {camp['name']}",
        )


route_agent = RouteAgent()
