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
        for loc, item in zip(locations, results):
            current = item.get("current", {})
            temp = float(current.get("temperature_2m", 0.0) or 0.0)
            precip = float(current.get("precipitation", 0.0) or 0.0)
            wind = float(current.get("wind_speed_10m", 0.0) or 0.0)
            elevated = precip > PRECIP_THRESHOLD_MM or wind > WIND_THRESHOLD_KMH
            status_label = "elevated" if elevated else "normal"
            bus.publish(
                self.NAME,
                "All",
                "weather_status",
                f"Weather @ {loc['name']}: {temp:.0f}C, {precip:.1f}mm rain, {wind:.0f}km/h wind - {status_label}",
                {
                    "location": loc["name"],
                    "temperature_c": temp,
                    "precipitation_mm": precip,
                    "wind_kmh": wind,
                    "status": status_label,
                },
            )
            if elevated:
                advisories.append(
                    f"{loc['name']} (precip {precip}mm, wind {wind}km/h)"
                )

        if advisories:
            bus.publish(
                self.NAME,
                "Coordinator",
                "weather_advisory",
                f"Weather advisory (Open-Meteo): elevated conditions at {'; '.join(advisories)}.",
                {"advisories": advisories},
            )

    async def weather_loop(self) -> None:
        # Initial check shortly after startup, then every 30s
        await asyncio.sleep(2.0)
        while True:
            await self.poll_weather_once()
            await asyncio.sleep(30.0)


hazard_agent = HazardAgent()
