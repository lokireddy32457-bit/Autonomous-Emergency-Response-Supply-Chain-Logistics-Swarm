import asyncio
import time
import uuid
from typing import Any

import httpx

from bus import bus
from state import state

OPEN_METEO_URL = "https://api.open-meteo.com/v1/forecast"
PRECIP_THRESHOLD_MM = 2.0
WIND_THRESHOLD_KMH = 25.0
WEATHER_CACHE_TTL_S = 15.0


class HazardAgent:
    """Monitors real weather via Open-Meteo and manages active hazard zones."""

    NAME = "HazardAgent"

    def __init__(self) -> None:
        self.rain_overrides: dict[str, dict[str, Any]] = {}
        self._poll_lock = asyncio.Lock()
        self._last_weather_ts: float = 0.0
        self._cached_weather: dict[str, dict[str, float]] = {}

    def set_rain_override(
        self, location_name: str, precip_mm: float = 18.5, wind_kmh: float = 34.0
    ) -> dict[str, Any]:
        ov = {"precip_mm": precip_mm, "wind_kmh": wind_kmh, "triggered_hazard": False}
        self.rain_overrides[location_name] = ov
        return ov

    def clear_overrides(self) -> None:
        self.rain_overrides.clear()

    def add_zone(
        self,
        lat: float,
        lng: float,
        radius_m: float = 800.0,
        hazard_type: str = "flood",
    ) -> dict[str, Any]:
        hazard = {
            "id": f"hz-{uuid.uuid4().hex[:6]}",
            "lat": float(lat),
            "lng": float(lng),
            "radius_m": float(radius_m),
            "type": hazard_type,
        }
        state.hazards.append(hazard)
        bus.publish(
            self.NAME,
            "Coordinator",
            "hazard_alert",
            (
                f"HAZARD ALERT ({hazard_type.upper()}): Zone {hazard['id']} detected at "
                f"({lat:.4f}, {lng:.4f}), radius {int(radius_m)}m. Requesting route check."
            ),
            {"hazard": hazard},
        )
        return hazard

    async def poll_weather_once(self) -> None:
        gen = state.generation
        locations = [
            {"name": s["name"], "lat": s["lat"], "lng": s["lng"]}
            for s in state.suppliers
        ] + [
            {"name": c["name"], "lat": c["lat"], "lng": c["lng"]}
            for c in state.camps
        ]
        if not locations:
            return

        real_readings: dict[str, dict[str, float]] = {}
        fetch_failed = False

        async with self._poll_lock:
            if state.generation != gen:
                return
            now = time.monotonic()
            if self._cached_weather and (now - self._last_weather_ts) < WEATHER_CACHE_TTL_S:
                real_readings = {k: dict(v) for k, v in self._cached_weather.items()}
            else:
                lats = ",".join(str(loc["lat"]) for loc in locations)
                lngs = ",".join(str(loc["lng"]) for loc in locations)
                params = {
                    "latitude": lats,
                    "longitude": lngs,
                    "current": "temperature_2m,precipitation,wind_speed_10m",
                }
                try:
                    async with httpx.AsyncClient(timeout=6.0) as client:
                        resp = await client.get(OPEN_METEO_URL, params=params)
                        resp.raise_for_status()
                        payload = resp.json()
                    if state.generation != gen:
                        return
                    if isinstance(payload, dict):
                        results = [payload]
                    elif isinstance(payload, list):
                        results = payload
                    else:
                        raise ValueError("Invalid Open-Meteo payload type")

                    parsed_readings: dict[str, dict[str, float]] = {}
                    for loc, item in zip(locations, results):
                        if not isinstance(item, dict):
                            raise ValueError("Invalid Open-Meteo item type")
                        current = item.get("current", {})
                        if not isinstance(current, dict):
                            raise ValueError("Invalid Open-Meteo current object")
                        parsed_readings[loc["name"]] = {
                            "temperature_c": float(current.get("temperature_2m", 0.0) or 0.0),
                            "precipitation_mm": float(current.get("precipitation", 0.0) or 0.0),
                            "wind_kmh": float(current.get("wind_speed_10m", 0.0) or 0.0),
                        }
                    self._cached_weather = {k: dict(v) for k, v in parsed_readings.items()}
                    self._last_weather_ts = time.monotonic()
                    real_readings = parsed_readings
                except Exception as exc:
                    if state.generation != gen:
                        return
                    fetch_failed = True
                    bus.publish(
                        self.NAME,
                        "All",
                        "weather_status",
                        "weather feed unavailable",
                        {"error": type(exc).__name__},
                    )
                    if not self.rain_overrides:
                        return

        if state.generation != gen:
            return

        advisories: list[str] = []
        auto_hazards: list[dict[str, Any]] = []
        for loc in locations:
            ov = self.rain_overrides.get(loc["name"])
            if fetch_failed and not ov:
                continue
            base = real_readings.get(loc["name"], {})
            temp = float(base.get("temperature_c", 25.0))
            precip = float(base.get("precipitation_mm", 0.0))
            wind = float(base.get("wind_kmh", 0.0))
            source = "REAL"
            if ov:
                precip = float(ov["precip_mm"])
                wind = float(ov["wind_kmh"])
                source = "SIMULATED"
            elevated = precip > PRECIP_THRESHOLD_MM or wind > WIND_THRESHOLD_KMH
            status_label = "elevated" if elevated else "normal"
            prefix = "[SIMULATED] " if source == "SIMULATED" else ""
            w_data = {
                "location": loc["name"],
                "temperature_c": temp,
                "precipitation_mm": precip,
                "wind_kmh": wind,
                "status": status_label,
                "source": source,
            }
            state.weather[loc["name"]] = w_data
            bus.publish(
                self.NAME,
                "All",
                "weather_status",
                f"{prefix}Weather @ {loc['name']}: {temp:.0f}C, {precip:.1f}mm rain, {wind:.0f}km/h wind - {status_label}",
                w_data,
            )
            if elevated:
                advisories.append(
                    f"{loc['name']} ({source}: precip {precip}mm, wind {wind}km/h)"
                )
            if ov and not ov.get("triggered_hazard"):
                ov["triggered_hazard"] = True
                auto_hazards.append(loc)

        if state.generation != gen:
            return
        if advisories:
            bus.publish(
                self.NAME,
                "Coordinator",
                "weather_advisory",
                f"Weather advisory: elevated conditions at {'; '.join(advisories)}.",
                {"advisories": advisories},
            )

        if auto_hazards:
            from agents.coordinator import coordinator

            for loc in auto_hazards:
                if state.generation != gen:
                    return
                hz = self.add_zone(loc["lat"], loc["lng"], 800.0, "flood")
                await coordinator.handle_hazard(hz)
                if state.generation != gen:
                    return

    async def weather_loop(self) -> None:
        # Initial check shortly after startup, then every 30s
        await asyncio.sleep(2.0)
        while True:
            await self.poll_weather_once()
            await asyncio.sleep(30.0)


hazard_agent = HazardAgent()
