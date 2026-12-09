import asyncio
import uuid
from typing import Any

import httpx

from bus import bus
from state import state

OPEN_METEO_URL = "https://api.open-meteo.com/v1/forecast"
PRECIP_THRESHOLD_MM = 2.0
WIND_THRESHOLD_KMH = 25.0


class HazardAgent:
    """Monitors real weather via Open-Meteo and manages active hazard zones."""

    NAME = "HazardAgent"

    def __init__(self) -> None:
        self.rain_overrides: dict[str, dict[str, Any]] = {}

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
        locations = [
            {"name": s["name"], "lat": s["lat"], "lng": s["lng"]}
            for s in state.suppliers
        ] + [
            {"name": c["name"], "lat": c["lat"], "lng": c["lng"]}
            for c in state.camps
        ]
        if not locations:
            return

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
        except Exception as exc:
            bus.publish(
                self.NAME,
                "All",
                "weather_status",
                "weather feed unavailable",
                {"error": type(exc).__name__},
            )
            return

        results = payload if isinstance(payload, list) else [payload]
        advisories: list[str] = []
        auto_hazards: list[dict[str, Any]] = []
        for loc, item in zip(locations, results):
            current = item.get("current", {})
            temp = float(current.get("temperature_2m", 0.0) or 0.0)
            precip = float(current.get("precipitation", 0.0) or 0.0)
            wind = float(current.get("wind_speed_10m", 0.0) or 0.0)
            ov = self.rain_overrides.get(loc["name"])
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
                hz = self.add_zone(loc["lat"], loc["lng"], 800.0, "flood")
                await coordinator.handle_hazard(hz)

    async def weather_loop(self) -> None:
        # Initial check shortly after startup, then every 30s
        await asyncio.sleep(2.0)
        while True:
            await self.poll_weather_once()
            await asyncio.sleep(30.0)


hazard_agent = HazardAgent()
