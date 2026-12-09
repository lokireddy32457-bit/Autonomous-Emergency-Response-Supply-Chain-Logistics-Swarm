from typing import Any

from bus import bus
from state import haversine_m, state

MAX_ROUTE_COMPARISONS = 100


class DispatchAgent:
    """Assigns idle vehicles to routes and updates them during re-planning."""

    NAME = "DispatchAgent"

    def dispatch(
        self,
        supplier_id: str,
        camp_id: str,
        items: dict[str, int],
        route_info: dict[str, Any],
    ) -> dict[str, Any] | None:
        total_units = sum(items.values())
        supplier = state.get_supplier(supplier_id)
        camp = state.get_camp(camp_id)
        if not supplier or not camp:
            return None

        # Prefer idle vehicle stationed at this supplier with enough capacity
        candidates = [
            v
            for v in state.vehicles
            if v["status"] == "idle"
            and v["supplier_id"] == supplier_id
            and v["capacity"] >= total_units
        ]
        if not candidates:
            # Fallback: any idle vehicle with enough capacity, sorted by distance to supplier
            candidates = sorted(
                [
                    v
                    for v in state.vehicles
                    if v["status"] == "idle" and v["capacity"] >= total_units
                ],
                key=lambda v: haversine_m(
                    v["position"]["lat"],
                    v["position"]["lng"],
                    supplier["lat"],
                    supplier["lng"],
                ),
            )
        if not candidates:
            # Last resort: any idle vehicle at supplier regardless of capacity
            candidates = [
                v
                for v in state.vehicles
                if v["status"] == "idle" and v["supplier_id"] == supplier_id
            ]

        if not candidates:
            msg = f"No idle vehicle available at {supplier['name']} for {camp['name']}."
            bus.publish(
                self.NAME,
                "Coordinator",
                "dispatch_failed",
                msg,
                {"supplier_id": supplier_id, "camp_id": camp_id},
            )
            return None

        vehicle = candidates[0]
        coords = route_info["coordinates"]
        vehicle["status"] = "en_route"
        vehicle["route"] = coords
        vehicle["route_index"] = 0
        vehicle["previous_route"] = []
        vehicle["destination_camp_id"] = camp_id
        vehicle["cargo"] = dict(items)
        if coords:
            vehicle["position"] = {"lat": coords[0][0], "lng": coords[0][1]}

        dist_km = round(route_info.get("distance_m", 0.0) / 1000.0, 2)
        msg = (
            f"Dispatched {vehicle['name']} from {supplier['name']} to {camp['name']} "
            f"({dist_km} km, {total_units} units, source={route_info.get('source', 'osrm')})."
        )
        bus.publish(
            self.NAME,
            "All",
            "vehicle_dispatched",
            msg,
            {
                "vehicle_id": vehicle["id"],
                "vehicle_name": vehicle["name"],
                "camp_id": camp_id,
                "distance_km": dist_km,
            },
        )
        return vehicle

    def apply_replan(
        self,
        vehicle: dict[str, Any],
        new_route_info: dict[str, Any],
        hazard: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        # Preserve remaining old route so UI can render the replaced path
        remaining_old = vehicle["route"][vehicle["route_index"] :]
        vehicle["previous_route"] = remaining_old
        vehicle["status"] = "rerouting"

        old_m = sum(
            haversine_m(remaining_old[i][0], remaining_old[i][1], remaining_old[i + 1][0], remaining_old[i + 1][1])
            for i in range(max(0, len(remaining_old) - 1))
        )
        original_km = round(old_m / 1000.0, 2)

        bus.publish(
            self.NAME,
            "Coordinator",
            "vehicle_rerouting",
            f"Updating {vehicle['name']} status to REROUTING around hazard zone.",
            {"vehicle_id": vehicle["id"]},
        )

        new_coords = new_route_info["coordinates"]
        vehicle["route"] = new_coords
        vehicle["route_index"] = 0
        vehicle["status"] = "en_route"

        dist_km = round(new_route_info.get("distance_m", 0.0) / 1000.0, 2)
        comp = {
            "vehicle_id": vehicle["id"],
            "vehicle_name": vehicle["name"],
            "original_km": original_km,
            "new_km": dist_km,
            "delta_km": round(dist_km - original_km, 2),
            "hazard_avoided": f"{hazard['type']} ({hazard['id']})" if hazard else "hazard",
            "risk": "medium",
        }
        state.route_comparisons.append(comp)
        if len(state.route_comparisons) > MAX_ROUTE_COMPARISONS:
            state.route_comparisons = state.route_comparisons[-MAX_ROUTE_COMPARISONS:]
        bus.publish(
            self.NAME,
            "All",
            "vehicle_rerouted",
            (
                f"{vehicle['name']} re-routed and EN ROUTE ({dist_km} km remaining, "
                f"source={new_route_info.get('source', 'osrm')})."
            ),
            {
                "vehicle_id": vehicle["id"],
                "distance_km": dist_km,
                "detour": new_route_info.get("detour", False),
                "comparison": comp,
            },
        )
        return comp


dispatch_agent = DispatchAgent()
