import asyncio
from bus import bus
from state import haversine_m, state

STEP_METERS_PER_TICK = 380.0


async def sim_loop() -> None:
    """Tick every 1s to advance en-route vehicles along their route polylines."""
    while True:
        await asyncio.sleep(1.0)
        for veh in state.vehicles:
            if veh["status"] != "en_route":
                continue
            route = veh.get("route") or []
            if not route:
                continue

            idx = int(veh.get("route_index", 0))
            if idx >= len(route) - 1:
                veh["status"] = "delivered"
                veh["position"] = {"lat": route[-1][0], "lng": route[-1][1]}
                camp = state.get_camp(veh.get("destination_camp_id") or "")
                camp_name = camp["name"] if camp else "destination"
                bus.publish(
                    "DispatchAgent",
                    "All",
                    "vehicle_delivered",
                    f"{veh['name']} arrived at {camp_name} and delivered relief cargo.",
                    {"vehicle_id": veh["id"], "camp_id": veh.get("destination_camp_id")},
                )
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
                veh["status"] = "delivered"
                camp = state.get_camp(veh.get("destination_camp_id") or "")
                camp_name = camp["name"] if camp else "destination"
                bus.publish(
                    "DispatchAgent",
                    "All",
                    "vehicle_delivered",
                    f"{veh['name']} arrived at {camp_name} and delivered relief cargo.",
                    {"vehicle_id": veh["id"], "camp_id": veh.get("destination_camp_id")},
                )
            else:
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
