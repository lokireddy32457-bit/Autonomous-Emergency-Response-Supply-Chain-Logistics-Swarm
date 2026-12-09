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
        self.generation: int = 0
        self.suppliers: list[dict[str, Any]] = []
        self.camps: list[dict[str, Any]] = []
        self.vehicles: list[dict[str, Any]] = []
        self.hazards: list[dict[str, Any]] = []
        self.orders: list[dict[str, Any]] = []
        self.autopilot: dict[str, Any] = {"running": False, "step": "Idle"}
        self.weather: dict[str, dict[str, Any]] = {}
        self.reroutes_count: int = 0
        self.route_comparisons: list[dict[str, Any]] = []
        self.load_seed()

    def load_seed(self) -> None:
        with SEED_PATH.open("r", encoding="utf-8") as f:
            raw = json.load(f)
        self.suppliers = copy.deepcopy(raw.get("suppliers", []))
        self.camps = copy.deepcopy(raw.get("camps", []))
        for c in self.camps:
            c.setdefault("received", {"water": 0, "food": 0, "medicine": 0, "blankets": 0})
        self.vehicles = copy.deepcopy(raw.get("vehicles", []))
        self.hazards = copy.deepcopy(raw.get("hazards", []))
        self.orders = []
        self.autopilot = {"running": False, "step": "Idle"}
        self.weather = {}
        self.reroutes_count = 0
        self.route_comparisons = []

    def reset(self) -> None:
        self.generation += 1
        self.load_seed()

    def snapshot(self) -> dict[str, Any]:
        return {
            "suppliers": copy.deepcopy(self.suppliers),
            "camps": copy.deepcopy(self.camps),
            "vehicles": [
                {k: v for k, v in copy.deepcopy(veh).items() if not k.startswith("_")}
                for veh in self.vehicles
            ],
            "hazards": copy.deepcopy(self.hazards),
            "orders": [
                {k: v for k, v in copy.deepcopy(o).items() if not k.startswith("_")}
                for o in self.orders
            ],
            "autopilot": copy.deepcopy(self.autopilot),
            "weather": copy.deepcopy(self.weather),
            "reroutes_count": self.reroutes_count,
            "route_comparisons": copy.deepcopy(self.route_comparisons),
        }

    def get_camp(self, camp_id: str) -> dict[str, Any] | None:
        return next((c for c in self.camps if c["id"] == camp_id), None)

    def get_supplier(self, supplier_id: str) -> dict[str, Any] | None:
        return next((s for s in self.suppliers if s["id"] == supplier_id), None)

    def get_vehicle(self, vehicle_id: str) -> dict[str, Any] | None:
        return next((v for v in self.vehicles if v["id"] == vehicle_id), None)

    def get_order(self, order_id: str) -> dict[str, Any] | None:
        return next((o for o in self.orders if o["id"] == order_id), None)

    def prune_completed_orders(self, max_completed: int = 200) -> int:
        referenced_ids = {v.get("order_id") for v in self.vehicles if v.get("order_id")}
        eligible_indices = [
            idx
            for idx, o in enumerate(self.orders)
            if o.get("status") in ("delivered", "blocked")
            and not o.get("_pending_allocs")
            and o.get("id") not in referenced_ids
        ]
        excess = len(eligible_indices) - max_completed
        if excess <= 0:
            return 0
        to_remove = set(eligible_indices[:excess])
        self.orders = [o for idx, o in enumerate(self.orders) if idx not in to_remove]
        return excess


state = AppState()
