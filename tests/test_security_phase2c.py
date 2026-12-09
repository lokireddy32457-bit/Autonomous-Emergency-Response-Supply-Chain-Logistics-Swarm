from fastapi.testclient import TestClient

import bus as bus_mod
import main
from agents.dispatch import MAX_ROUTE_COMPARISONS, dispatch_agent
from bus import MAX_SSE_SUBSCRIBERS, bus
from state import state


def setup_function():
    state.reset()
    bus.clear()
    bus._subscribers.clear()


def teardown_function():
    state.reset()
    bus.clear()
    bus._subscribers.clear()


def test_sse_33rd_subscriber_rejected_and_existing_keep_receiving():
    subs = []
    for _ in range(MAX_SSE_SUBSCRIBERS):
        q = bus.subscribe()
        assert q is not None
        subs.append(q)

    # 33rd subscriber is rejected by bus
    assert bus.subscribe() is None

    # GET /api/events returns 503 with Retry-After: 5 when at capacity
    with TestClient(main.app) as client:
        r = client.get("/api/events")
        assert r.status_code == 503
        assert r.headers.get("Retry-After") == "5"
        assert "detail" in r.json()

    # Existing subscribers continue receiving events at capacity
    bus.publish("System", "All", "test_event", "hello")
    for q in subs:
        ev = q.get_nowait()
        assert ev["text"] == "hello"

    # Unsubscribing one frees a slot for a new subscriber
    bus.unsubscribe(subs[0])
    new_q = bus.subscribe()
    assert new_q is not None


def test_route_comparisons_never_exceed_100():
    veh = state.get_vehicle("veh-1")
    assert veh is not None
    veh["route"] = [[17.44, 78.37], [17.49, 78.39]]
    veh["route_index"] = 0

    for i in range(MAX_ROUTE_COMPARISONS + 25):
        veh["route"] = [[17.44, 78.37], [17.49, 78.39]]
        veh["route_index"] = 0
        dispatch_agent.apply_replan(
            veh,
            {"coordinates": [[17.44, 78.37], [17.49, 78.39]], "distance_m": (i + 1) * 1000.0, "source": "mock"},
            hazard={"id": f"hz-{i}", "type": "flood"},
        )

    assert len(state.route_comparisons) == MAX_ROUTE_COMPARISONS
    assert state.route_comparisons[0]["hazard_avoided"] == f"flood (hz-25)"
    assert state.route_comparisons[-1]["hazard_avoided"] == f"flood (hz-{MAX_ROUTE_COMPARISONS + 24})"


def test_completed_order_pruning_preserves_active_pending_and_vehicle_referenced_orders():
    # 1. Active orders (must never be pruned)
    for i, st in enumerate(("pending", "allocated", "dispatched", "in_transit")):
        state.orders.append({"id": f"ord-act-{i}", "status": st})

    # 2. Delivered order with pending allocs (must never be pruned)
    state.orders.append(
        {"id": "ord-pend-alloc", "status": "delivered", "_pending_allocs": [{"supplier_id": "sup-hitec"}]}
    )

    # 3. Delivered/blocked orders referenced by vehicles of various statuses (must never be pruned)
    v_idle = state.get_vehicle("veh-1")
    v_deliv = state.get_vehicle("veh-2")
    v_blocked = state.get_vehicle("veh-3")
    assert v_idle and v_deliv and v_blocked
    v_idle["status"] = "idle"
    v_idle["order_id"] = "ord-ref-idle"
    v_deliv["status"] = "delivered"
    v_deliv["order_id"] = "ord-ref-deliv"
    v_blocked["status"] = "blocked"
    v_blocked["order_id"] = "ord-ref-blocked"
    state.orders.extend([
        {"id": "ord-ref-idle", "status": "delivered"},
        {"id": "ord-ref-deliv", "status": "delivered"},
        {"id": "ord-ref-blocked", "status": "blocked"},
    ])

    # 4. 210 eligible completed orders (oldest 10 should be pruned)
    for i in range(210):
        state.orders.append({"id": f"ord-done-{i}", "status": "delivered" if i % 2 == 0 else "blocked"})

    pruned = state.prune_completed_orders(max_completed=200)
    assert pruned == 10

    remaining_ids = {o["id"] for o in state.orders}
    # Oldest 10 eligible pruned
    for i in range(10):
        assert f"ord-done-{i}" not in remaining_ids
    # Latest 200 eligible kept
    for i in range(10, 210):
        assert f"ord-done-{i}" in remaining_ids
    # All active, pending-alloc, and vehicle-referenced orders preserved
    for i in range(4):
        assert f"ord-act-{i}" in remaining_ids
    assert "ord-pend-alloc" in remaining_ids
    assert "ord-ref-idle" in remaining_ids
    assert "ord-ref-deliv" in remaining_ids
    assert "ord-ref-blocked" in remaining_ids
