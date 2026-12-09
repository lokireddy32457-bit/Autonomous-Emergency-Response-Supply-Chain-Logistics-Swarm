from typing import Any

from bus import bus
from state import haversine_m, state

ITEM_KEYS = ("water", "food", "medicine", "blankets")


class SupplyAgent:
    """Finds nearest supplier(s) with stock, reserves inventory, and reports shortages."""

    NAME = "SupplyAgent"

    def allocate(self, camp_id: str, items: dict[str, int]) -> dict[str, Any]:
        camp = state.get_camp(camp_id)
        if not camp:
            msg = f"Unknown relief camp '{camp_id}'."
            bus.publish(self.NAME, "Coordinator", "supply_error", msg, {"camp_id": camp_id})
            return {"ok": False, "error": msg, "allocations": [], "shortage": items}

        needed = {k: max(0, int(items.get(k, 0))) for k in ITEM_KEYS}
        total_needed = sum(needed.values())
        if total_needed == 0:
            msg = "No relief items requested."
            bus.publish(self.NAME, "Coordinator", "supply_error", msg)
            return {"ok": False, "error": msg, "allocations": [], "shortage": {}}

        # Sort suppliers by distance to camp; prefer suppliers with an idle vehicle
        def supplier_sort_key(sup: dict[str, Any]) -> tuple[int, float]:
            has_idle = any(
                v["supplier_id"] == sup["id"] and v["status"] == "idle"
                for v in state.vehicles
            )
            dist = haversine_m(sup["lat"], sup["lng"], camp["lat"], camp["lng"])
            return (0 if has_idle else 1, dist)

        ordered_suppliers = sorted(state.suppliers, key=supplier_sort_key)

        remaining = dict(needed)
        allocations: list[dict[str, Any]] = []

        for sup in ordered_suppliers:
            if sum(remaining.values()) == 0:
                break
            inv = sup["inventory"]
            take: dict[str, int] = {}
            for k in ITEM_KEYS:
                if remaining[k] > 0 and inv.get(k, 0) > 0:
                    qty = min(remaining[k], inv[k])
                    take[k] = qty
                    inv[k] -= qty
                    remaining[k] -= qty
            if sum(take.values()) > 0:
                dist_km = round(
                    haversine_m(sup["lat"], sup["lng"], camp["lat"], camp["lng"]) / 1000.0,
                    2,
                )
                allocations.append(
                    {
                        "supplier_id": sup["id"],
                        "supplier_name": sup["name"],
                        "origin": {"lat": sup["lat"], "lng": sup["lng"]},
                        "items": take,
                        "distance_km": dist_km,
                    }
                )

        shortage = {k: v for k, v in remaining.items() if v > 0}
        if not allocations:
            msg = f"Insufficient stock across all suppliers for {camp['name']}. Shortage: {shortage}."
            bus.publish(
                self.NAME,
                "Coordinator",
                "supply_shortage",
                msg,
                {"camp_id": camp_id, "shortage": shortage},
            )
            return {"ok": False, "allocations": [], "shortage": shortage}

        parts = [
            f"{a['supplier_name']} ({a['distance_km']} km): "
            + ", ".join(f"{k}={v}" for k, v in a["items"].items())
            for a in allocations
        ]
        if shortage:
            msg = (
                f"Partial stock reserved for {camp['name']}: {'; '.join(parts)}. "
                f"Shortage: {shortage}."
            )
            ev_type = "supply_shortage"
        else:
            msg = f"Reserved stock for {camp['name']} from {'; '.join(parts)}."
            ev_type = "supply_allocated"

        bus.publish(
            self.NAME,
            "Coordinator",
            ev_type,
            msg,
            {"camp_id": camp_id, "allocations": allocations, "shortage": shortage},
        )
        return {
            "ok": True,
            "allocations": allocations,
            "shortage": shortage,
        }


supply_agent = SupplyAgent()
