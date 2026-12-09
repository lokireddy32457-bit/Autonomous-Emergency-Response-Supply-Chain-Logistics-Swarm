import copy
import json
import math
from pathlib import Path
from typing import Any

SEED_PATH = Path(__file__).parent / "data" / "seed.json"


def haversine_m(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    """Return great-circle distance in meters between two WGS84 points."""
    r = 6371000.0
    phi1 = math.radians(lat1)
    phi2 = math.radians(lat2)
    dphi = math.radians(lat2 - lat1)
    dlambda = math.radians(lng2 - lng1)
    a = (
        math.sin(dphi / 2.0) ** 2
        + math.cos(phi1) * math.cos(phi2) * math.sin(dlambda / 2.0) ** 2
    )
    return 2.0 * r * math.atan2(math.sqrt(a), math.sqrt(1.0 - a))


class AppState:
    """In-memory application state seeded from data/seed.json."""

    def __init__(self) -> None:
        self.suppliers: list[dict[str, Any]] = []
        self.camps: list[dict[str, Any]] = []
        self.vehicles: list[dict[str, Any]] = []
        self.hazards: list[dict[str, Any]] = []
        self.load_seed()

    def load_seed(self) -> None:
        with SEED_PATH.open("r", encoding="utf-8") as f:
            raw = json.load(f)
        self.suppliers = copy.deepcopy(raw.get("suppliers", []))
        self.camps = copy.deepcopy(raw.get("camps", []))
        self.vehicles = copy.deepcopy(raw.get("vehicles", []))
        self.hazards = copy.deepcopy(raw.get("hazards", []))

    def reset(self) -> None:
        self.load_seed()

    def snapshot(self) -> dict[str, Any]:
        return {
            "suppliers": copy.deepcopy(self.suppliers),
            "camps": copy.deepcopy(self.camps),
            "vehicles": copy.deepcopy(self.vehicles),
            "hazards": copy.deepcopy(self.hazards),
        }

    def get_camp(self, camp_id: str) -> dict[str, Any] | None:
        return next((c for c in self.camps if c["id"] == camp_id), None)

    def get_supplier(self, supplier_id: str) -> dict[str, Any] | None:
        return next((s for s in self.suppliers if s["id"] == supplier_id), None)

    def get_vehicle(self, vehicle_id: str) -> dict[str, Any] | None:
        return next((v for v in self.vehicles if v["id"] == vehicle_id), None)


state = AppState()
