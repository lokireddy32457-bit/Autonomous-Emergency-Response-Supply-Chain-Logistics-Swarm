import asyncio
import json
import os
import uuid
from datetime import datetime, timezone
from typing import Any

import httpx

from agents.dispatch import dispatch_agent
from agents.route import route_agent, route_hits_hazard
from agents.supply import supply_agent
from bus import bus
from state import state

DEFAULT_LLM_BASE_URL = "https://api.groq.com/openai/v1"
LLM_MAX_CONCURRENT = 3
LLM_SEMAPHORE_TIMEOUT_S = 1.5


def _strip_code_fences(text: str) -> str:
    s = text.strip()
    if s.startswith("```"):
        lines = s.splitlines()
        if len(lines) >= 2 and lines[-1].strip().startswith("```"):
            s = "\n".join(lines[1:-1]).strip()
        else:
            s = "\n".join(lines[1:]).strip()
    return s


class Coordinator:
    """Orchestrates Supply, Route, Dispatch, and Hazard agents; sole LLM caller."""

    NAME = "Coordinator"

    def __init__(self) -> None:
        self._llm_failure_logged = False
        self._llm_sem = asyncio.Semaphore(LLM_MAX_CONCURRENT)
        self._pending_dispatch_lock = asyncio.Lock()

    async def _summarize_with_llm(
        self, event_kind: str, context: dict[str, Any], fallback_summary: str, fallback_risk: str
    ) -> dict[str, str]:
        api_key = os.getenv("LLM_API_KEY", "").strip()
        if api_key:
            base_url = os.getenv("LLM_BASE_URL", "").strip() or DEFAULT_LLM_BASE_URL
            model = os.getenv("LLM_MODEL", "").strip() or "llama-3.1-8b-instant"
        else:
            api_key = os.getenv("GROQ_API_KEY", "").strip()
            base_url = DEFAULT_LLM_BASE_URL
            model = os.getenv("GROQ_MODEL", "llama-3.1-8b-instant").strip() or "llama-3.1-8b-instant"

        if not api_key:
            return {"summary": fallback_summary, "risk": fallback_risk, "llm": "fallback"}

        url = f"{base_url.rstrip('/')}/chat/completions"
        system_prompt = (
            "You are an emergency logistics coordinator. Given structured facts about a "
            "dispatch or re-plan event, respond ONLY with JSON: "
            '{"summary": "<1-2 concise sentences>", "risk": "low|medium|high"}. '
            "Never invent coordinates, routes, or inventory numbers; use only the provided facts."
        )
        payload = {
            "model": model,
            "response_format": {"type": "json_object"},
            "temperature": 0.2,
            "max_tokens": 160,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": json.dumps({"event": event_kind, **context})},
            ],
        }
        try:
            await asyncio.wait_for(self._llm_sem.acquire(), timeout=LLM_SEMAPHORE_TIMEOUT_S)
        except asyncio.TimeoutError:
            return {"summary": fallback_summary, "risk": fallback_risk, "llm": "fallback"}

        try:
            async with httpx.AsyncClient(timeout=8.0) as client:
                resp = await client.post(
                    url,
                    headers={"Authorization": f"Bearer {api_key}"},
                    json=payload,
                )
                if resp.status_code in (400, 422):
                    payload_no_rf = {k: v for k, v in payload.items() if k != "response_format"}
                    resp = await client.post(
                        url,
                        headers={"Authorization": f"Bearer {api_key}"},
                        json=payload_no_rf,
                    )
                resp.raise_for_status()
                resp_data = resp.json()
                if not isinstance(resp_data, dict):
                    raise ValueError("Invalid LLM JSON payload")
                choices = resp_data.get("choices")
                if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
                    raise ValueError("Invalid LLM choices")
                message = choices[0].get("message")
                if not isinstance(message, dict) or not isinstance(message.get("content"), str):
                    raise ValueError("Invalid LLM message content")
                parsed = json.loads(_strip_code_fences(message["content"]))
                if not isinstance(parsed, dict):
                    raise ValueError("Invalid LLM parsed JSON object")
                summary = str(parsed.get("summary", "")).strip()
                risk = str(parsed.get("risk", fallback_risk)).lower().strip()
                if risk not in ("low", "medium", "high"):
                    risk = fallback_risk
                if summary:
                    self._llm_failure_logged = False
                    return {"summary": summary, "risk": risk, "llm": "llm"}
        except httpx.HTTPStatusError as exc:
            if not self._llm_failure_logged:
                print(f"[Coordinator] LLM API failed with HTTP {exc.response.status_code}")
                self._llm_failure_logged = True
        except Exception as exc:
            if not self._llm_failure_logged:
                print(f"[Coordinator] LLM API failed: {type(exc).__name__}")
                self._llm_failure_logged = True
        finally:
            self._llm_sem.release()

        return {"summary": fallback_summary, "risk": fallback_risk, "llm": "fallback"}

    async def handle_request(
        self, camp_id: str, items: dict[str, int], priority: str = "normal"
    ) -> dict[str, Any]:
        gen = state.generation
        camp = state.get_camp(camp_id)
        camp_name = camp["name"] if camp else camp_id
        prio = "high" if str(priority).lower() == "high" else "normal"
        order = {
            "id": f"ord-{uuid.uuid4().hex[:6]}",
            "camp_id": camp_id,
            "camp": camp_name,
            "items": dict(items),
            "priority": prio,
            "status": "pending",
            "supplier": None,
            "vehicle": None,
            "eta_min": None,
            "created_at": datetime.now(timezone.utc).isoformat(),
        }
        state.orders.append(order)

        bus.publish(
            self.NAME,
            "SupplyAgent",
            "request_supply",
            f"Requesting relief supplies for {camp_name} (priority={prio}): {items}.",
            {"camp_id": camp_id, "items": items, "order_id": order["id"], "priority": prio},
        )
        sup_res = supply_agent.allocate(camp_id, items)
        if not sup_res["ok"]:
            order["status"] = "blocked"
            state.prune_completed_orders()
            return {
                "ok": False,
                "error": sup_res.get("error", "Insufficient supply"),
                "dispatched": [],
                "order": order,
            }

        order["status"] = "allocated"
        order["_total_allocs"] = len(sup_res["allocations"])
        order["_delivered_allocs"] = 0
        dispatched_vehicles: list[dict[str, Any]] = []
        pending_allocs: list[dict[str, Any]] = []
        dest = {"lat": camp["lat"], "lng": camp["lng"]}

        for alloc in sup_res["allocations"]:
            bus.publish(
                self.NAME,
                "RouteAgent",
                "request_route",
                f"Requesting safe route from {alloc['supplier_name']} to {camp_name}.",
                {"supplier_id": alloc["supplier_id"], "camp_id": camp_id},
            )
            route_info = await route_agent.plan_route(
                alloc["origin"],
                dest,
                label=f"{alloc['supplier_name']} -> {camp_name}",
            )
            if state.generation != gen:
                return {"ok": False, "error": "Simulation reset", "dispatched": []}
            if not route_info:
                pending_allocs.append(alloc)
                continue

            bus.publish(
                self.NAME,
                "DispatchAgent",
                "request_dispatch",
                f"Assigning vehicle at {alloc['supplier_name']} for {camp_name}.",
                {"supplier_id": alloc["supplier_id"], "camp_id": camp_id},
            )
            veh = dispatch_agent.dispatch(
                alloc["supplier_id"], camp_id, alloc["items"], route_info
            )
            if veh:
                veh["order_id"] = order["id"]
                eta_min = round((route_info["distance_m"] / 380.0) / 60.0, 1)
                order["status"] = "in_transit"
                order["supplier"] = (
                    f"{order['supplier']}, {alloc['supplier_name']}"
                    if order["supplier"]
                    else alloc["supplier_name"]
                )
                order["vehicle"] = (
                    f"{order['vehicle']}, {veh['name']}"
                    if order["vehicle"]
                    else veh["name"]
                )
                order["eta_min"] = eta_min
                dispatched_vehicles.append(
                    {
                        "vehicle_id": veh["id"],
                        "vehicle_name": veh["name"],
                        "supplier": alloc["supplier_name"],
                        "distance_km": round(route_info["distance_m"] / 1000.0, 2),
                    }
                )
            else:
                pending_allocs.append(alloc)

        if pending_allocs:
            order["_pending_allocs"] = pending_allocs
            if not dispatched_vehicles:
                order["status"] = "pending"
        elif not dispatched_vehicles:
            order["status"] = "blocked"

        fallback_risk = "medium" if sup_res.get("shortage") else "low"
        if dispatched_vehicles:
            names = ", ".join(d["vehicle_name"] for d in dispatched_vehicles)
            fallback_summary = (
                f"Dispatched {names} to {camp_name}. "
                + (
                    f"Partial shortage reported: {sup_res['shortage']}."
                    if sup_res.get("shortage")
                    else "All requested items allocated."
                )
            )
        else:
            fallback_summary = f"Unable to dispatch vehicles to {camp_name}; route or fleet unavailable."
            fallback_risk = "high"

        llm_res = await self._summarize_with_llm(
            "dispatch_plan",
            {
                "camp": camp_name,
                "dispatched": dispatched_vehicles,
                "shortage": sup_res.get("shortage", {}),
                "active_hazards": len(state.hazards),
            },
            fallback_summary,
            fallback_risk,
        )
        if state.generation != gen:
            return {"ok": False, "error": "Simulation reset", "dispatched": []}
        tag = "(via LLM)" if llm_res["llm"] == "llm" else "(via fallback)"
        bus.publish(
            self.NAME,
            "All",
            "coordinator_summary",
            f"[{llm_res['risk'].upper()} RISK] {llm_res['summary']} {tag}",
            {"risk": llm_res["risk"], "llm": llm_res["llm"]},
        )
        return {
            "ok": bool(dispatched_vehicles),
            "dispatched": dispatched_vehicles,
            "shortage": sup_res.get("shortage", {}),
            "summary": llm_res,
            "order": {k: v for k, v in order.items() if not k.startswith("_")},
        }

    async def dispatch_pending_orders(self) -> None:
        gen = state.generation
        async with self._pending_dispatch_lock:
            if state.generation != gen:
                return
            pending = [
                o
                for o in state.orders
                if o.get("_pending_allocs") and o["status"] != "blocked"
            ]
            if not pending:
                return
            pending.sort(key=lambda o: (0 if o["priority"] == "high" else 1, o["created_at"]))
            for order in pending:
                camp = state.get_camp(order["camp_id"])
                if not camp:
                    continue
                dest = {"lat": camp["lat"], "lng": camp["lng"]}
                remaining_allocs = []
                for alloc in order["_pending_allocs"]:
                    route_info = await route_agent.plan_route(
                        alloc["origin"], dest, label=f"{alloc['supplier_name']} -> {camp['name']}"
                    )
                    if state.generation != gen:
                        return
                    if not route_info:
                        remaining_allocs.append(alloc)
                        continue
                    veh = dispatch_agent.dispatch(
                        alloc["supplier_id"], order["camp_id"], alloc["items"], route_info
                    )
                    if veh:
                        veh["order_id"] = order["id"]
                        order["status"] = "in_transit"
                        order["supplier"] = (
                            f"{order['supplier']}, {alloc['supplier_name']}"
                            if order["supplier"]
                            else alloc["supplier_name"]
                        )
                        order["vehicle"] = (
                            f"{order['vehicle']}, {veh['name']}"
                            if order["vehicle"]
                            else veh["name"]
                        )
                        order["eta_min"] = round((route_info["distance_m"] / 380.0) / 60.0, 1)
                    else:
                        remaining_allocs.append(alloc)
                order["_pending_allocs"] = remaining_allocs

    async def handle_hazard(self, hazard: dict[str, Any]) -> dict[str, Any]:
        gen = state.generation
        active_vehicles = [
            v for v in state.vehicles if v["status"] in ("en_route", "rerouting")
        ]
        if not active_vehicles:
            bus.publish(
                self.NAME,
                "All",
                "coordinator_summary",
                f"[MEDIUM RISK] Hazard {hazard['id']} logged. No vehicles currently en route. (via fallback)",
                {"risk": "medium", "rerouted": [], "llm": "fallback"},
            )
            return {"rerouted": [], "blocked": []}

        bus.publish(
            self.NAME,
            "RouteAgent",
            "replan_check",
            f"Checking {len(active_vehicles)} active vehicle route(s) against hazard {hazard['id']}.",
            {"hazard_id": hazard["id"]},
        )

        rerouted: list[str] = []
        blocked: list[str] = []
        new_comps: list[dict[str, Any]] = []

        for veh in active_vehicles:
            remaining = veh["route"][veh["route_index"] :]
            hit = route_hits_hazard(remaining, state.hazards)
            if not hit:
                continue

            bus.publish(
                self.NAME,
                "RouteAgent",
                "replan_request",
                (
                    f"{veh['name']} remaining route intersects {hit['type']} zone {hit['id']}. "
                    "Requesting re-plan from current position."
                ),
                {"vehicle_id": veh["id"], "hazard_id": hit["id"]},
            )
            new_route = await route_agent.replan(veh)
            if state.generation != gen:
                return {"rerouted": [], "blocked": []}
            if new_route:
                comp = dispatch_agent.apply_replan(veh, new_route, hazard=hit)
                new_comps.append(comp)
                rerouted.append(veh["name"])
                state.reroutes_count += 1
            else:
                veh["status"] = "blocked"
                blocked.append(veh["name"])
                ord_obj = state.get_order(veh.get("order_id") or "")
                if ord_obj:
                    ord_obj["status"] = "blocked"

        if rerouted or blocked:
            fallback_risk = "high" if blocked else "medium"
            fallback_summary = (
                f"Re-routed {', '.join(rerouted)} from current GPS position around {hazard['type']} "
                f"zone {hazard['id']}."
                if rerouted
                else f"Delivery blocked for {', '.join(blocked)} due to {hazard['id']}."
            )
        else:
            fallback_risk = "low"
            fallback_summary = (
                f"Hazard {hazard['id']} does not intersect any active vehicle routes; continuing as planned."
            )

        llm_res = await self._summarize_with_llm(
            "hazard_replan",
            {
                "hazard": hazard,
                "rerouted_vehicles": rerouted,
                "blocked_vehicles": blocked,
            },
            fallback_summary,
            fallback_risk,
        )
        if state.generation != gen:
            return {"rerouted": [], "blocked": []}
        for comp in new_comps:
            comp["risk"] = llm_res["risk"]
        tag = "(via LLM)" if llm_res["llm"] == "llm" else "(via fallback)"
        bus.publish(
            self.NAME,
            "All",
            "coordinator_summary",
            f"[{llm_res['risk'].upper()} RISK] {llm_res['summary']} {tag}",
            {"risk": llm_res["risk"], "rerouted": rerouted, "blocked": blocked, "llm": llm_res["llm"]},
        )
        state.prune_completed_orders()
        return {"rerouted": rerouted, "blocked": blocked, "summary": llm_res}


coordinator = Coordinator()
