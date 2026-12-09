import asyncio
from bus import bus
from state import haversine_m, state

STEP_METERS_PER_TICK = 380.0


def _remaining_km(veh: dict) -> float:
    route = veh.get("route") or []
    idx = int(veh.get("route_index", 0))
    if idx >= len(route) - 1:
        return 0.0
    total_m = 0.0
    for i in range(idx, len(route) - 1):
        total_m += haversine_m(route[i][0], route[i][1], route[i + 1][0], route[i + 1][1])
    return total_m / 1000.0


async def _complete_delivery(veh: dict, tick: int) -> None:
    if veh.get("status") == "delivered":
        return
    veh["status"] = "delivered"
    veh["_return_at"] = tick + 5
    camp = state.get_camp(veh.get("destination_camp_id") or "")
    camp_name = camp["name"] if camp else "destination"
    if camp:
        received = camp.setdefault("received", {"water": 0, "food": 0, "medicine": 0, "blankets": 0})
        for k, qty in (veh.get("cargo") or {}).items():
            received[k] = received.get(k, 0) + int(qty)
    ord_obj = state.get_order(veh.get("order_id") or "")
    if ord_obj:
        ord_obj["_delivered_allocs"] = ord_obj.get("_delivered_allocs", 0) + 1
        other_active = any(
            v["id"] != veh["id"]
            and v.get("order_id") == ord_obj["id"]
            and v.get("status") in ("en_route", "rerouting")
            for v in state.vehicles
        )
        has_pending = bool(ord_obj.get("_pending_allocs"))
        all_fulfilled = ord_obj["_delivered_allocs"] >= ord_obj.get("_total_allocs", 1)
        if not has_pending and not other_active and all_fulfilled:
            ord_obj["status"] = "delivered"
            ord_obj["eta_min"] = 0.0
        elif other_active:
            ord_obj["status"] = "in_transit"
        elif has_pending:
            ord_obj["status"] = "pending"
    bus.publish(
        "DispatchAgent",
        "All",
        "vehicle_delivered",
        f"{veh['name']} arrived at {camp_name} and delivered relief cargo.",
        {"vehicle_id": veh["id"], "camp_id": veh.get("destination_camp_id"), "order_id": veh.get("order_id")},
    )
    state.prune_completed_orders()


async def sim_loop() -> None:
    """Tick every 1s to advance en-route vehicles along their route polylines."""
    from agents.coordinator import coordinator

    tick = 0
    while True:
        await asyncio.sleep(1.0)
        tick += 1
        gen = state.generation
        returned_any = False
        for veh in state.vehicles:
            if veh["status"] == "delivered" and veh.get("_return_at") and tick >= veh["_return_at"]:
                sup = state.get_supplier(veh["supplier_id"])
                if sup:
                    veh["position"] = {"lat": sup["lat"], "lng": sup["lng"]}
                veh["status"] = "idle"
                veh["route"] = []
                veh["route_index"] = 0
                veh["previous_route"] = []
                veh["destination_camp_id"] = None
                veh["cargo"] = {}
                veh.pop("order_id", None)
                veh.pop("_return_at", None)
                returned_any = True
                bus.publish(
                    "DispatchAgent",
                    "All",
                    "vehicle_returned",
                    f"{veh['name']} returned to hub and is now idle.",
                    {"vehicle_id": veh["id"]},
                )
                continue

            if veh["status"] != "en_route":
                continue
            route = veh.get("route") or []
            if not route:
                continue

            idx = int(veh.get("route_index", 0))
            if idx >= len(route) - 1:
                veh["position"] = {"lat": route[-1][0], "lng": route[-1][1]}
                await _complete_delivery(veh, tick)
                continue

            # Advance along polyline by STEP_METERS_PER_TICK
            covered = 0.0
            cur_lat = veh["position"]["lat"]
            cur_lng = veh["position"]["lng"]
            while idx < len(route) - 1 and covered < STEP_METERS_PER_TICK:
                nxt = route[idx + 1]
                seg = haversine_m(cur_lat, cur_lng, nxt[0], nxt[1])
                covered += seg
                cur_lat, cur_lng = nxt[0], nxt[1]
                idx += 1

            veh["route_index"] = idx
            veh["position"] = {"lat": route[idx][0], "lng": route[idx][1]}

            if idx >= len(route) - 1:
                await _complete_delivery(veh, tick)
            else:
                ord_obj = state.get_order(veh.get("order_id") or "")
                if ord_obj and ord_obj["status"] == "in_transit":
                    ord_obj["eta_min"] = round((_remaining_km(veh) * 1000.0 / STEP_METERS_PER_TICK) / 60.0, 1)
                bus.publish(
                    "Sim",
                    "UI",
                    "vehicle_position",
                    f"{veh['name']} position update",
                    {
                        "vehicle_id": veh["id"],
                        "position": veh["position"],
                        "status": veh["status"],
                        "route_index": veh["route_index"],
                        "route": veh["route"],
                        "previous_route": veh.get("previous_route", []),
                    },
                )

        if returned_any or (
            tick % 10 == 0 and any(o.get("_pending_allocs") and o["status"] != "blocked" for o in state.orders)
        ):
            await coordinator.dispatch_pending_orders()
        if state.generation != gen:
            continue

        if tick % 10 == 0:
            en_route = [v for v in state.vehicles if v["status"] == "en_route"]
            if en_route:
                parts = [f"{v['name']}: {_remaining_km(v):.1f}km remaining" for v in en_route]
                bus.publish(
                    "DispatchAgent",
                    "All",
                    "fleet_status",
                    f"Fleet status - {'; '.join(parts)}.",
                    {
                        "vehicles": [
                            {
                                "id": v["id"],
                                "name": v["name"],
                                "remaining_km": round(_remaining_km(v), 2),
                            }
                            for v in en_route
                        ]
                    },
                )
