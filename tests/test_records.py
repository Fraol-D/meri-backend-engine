from __future__ import annotations

from datetime import datetime, timezone
import json

from sqlalchemy import create_engine, inspect, text
from sqlalchemy.orm import Session

from app.business_time import business_today
from app.db import EVENTS_BUSINESS_DELETED_INDEX, _migrate_events_table, init_db
from app.models import Event
from app.services.units import get_stocked_item_names
from tests.conftest import auth_headers


def post_event(client, payload, sub: str = "rec_user", headers: dict[str, str] | None = None):
    req_headers = headers if headers is not None else auth_headers(sub)
    return client.post("/api/v1/events", json=payload, headers=req_headers)


def post_query(client, query: str, sub: str = "rec_user"):
    return client.post(
        "/api/v1/query",
        json={"business_id": "ignored", "language": "en", "query": query},
        headers=auth_headers(sub),
    )


def load_event(session_factory, event_id: str) -> Event | None:
    db = session_factory()
    try:
        return db.get(Event, event_id)
    finally:
        db.close()


def _instrumented_session_factory(session_factory, *, fail_on: str | None = None):
    stats = {"commits": 0, "rollbacks": 0, "closed": 0}

    def make_session():
        session = session_factory()
        original_commit = session.commit
        original_flush = session.flush
        original_rollback = session.rollback
        original_close = session.close

        def tracked_commit():
            stats["commits"] += 1
            if fail_on == "commit":
                raise RuntimeError("simulated DB commit failure")
            return original_commit()

        def tracked_flush(*args, **kwargs):
            if fail_on == "flush":
                raise RuntimeError("simulated DB flush failure")
            return original_flush(*args, **kwargs)

        def tracked_rollback():
            stats["rollbacks"] += 1
            return original_rollback()

        def tracked_close():
            stats["closed"] += 1
            return original_close()

        session.commit = tracked_commit
        session.flush = tracked_flush
        session.rollback = tracked_rollback
        session.close = tracked_close
        return session

    return make_session, stats


def test_list_events_filters_ordering_pagination_deleted_and_tenant_isolation(
    client, session_factory
):
    sub_a = "list_tenant_a"
    sub_b = "list_tenant_b"
    biz_a = f"biz_{sub_a}"
    biz_b = f"biz_{sub_b}"

    # Seed controlled timestamps & dates to verify deterministic ordering:
    # data.date desc, created_at desc, id asc.
    t1 = datetime(2026, 9, 17, 8, 0, 0, tzinfo=timezone.utc)
    t2 = datetime(2026, 9, 17, 9, 0, 0, tzinfo=timezone.utc)
    t3 = datetime(2026, 9, 18, 7, 0, 0, tzinfo=timezone.utc)

    db = session_factory()
    try:
        rows = [
            Event(
                id="evt_d18_t3",
                business_id=biz_a,
                event_type="sale",
                language="en",
                data={"item": "Shoes", "quantity": 1, "amount": 500, "currency": "ETB", "date": "2026-09-18"},
                created_at=t3,
            ),
            Event(
                id="evt_d17_t2_b",
                business_id=biz_a,
                event_type="purchase",
                language="en",
                data={"item": "Shoes", "quantity": 10, "amount": 3000, "currency": "ETB", "date": "2026-09-17"},
                created_at=t2,
            ),
            Event(
                id="evt_d17_t2_a",
                business_id=biz_a,
                event_type="expense",
                language="en",
                data={"description": "rent", "amount": 1000, "currency": "ETB", "date": "2026-09-17"},
                created_at=t2,
            ),
            Event(
                id="evt_d17_t1",
                business_id=biz_a,
                event_type="customer_debt",
                language="en",
                data={
                    "customer": "Hana",
                    "amount": 400,
                    "currency": "ETB",
                    "direction": "owed_to_business",
                    "date": "2026-09-17",
                },
                created_at=t1,
            ),
            Event(
                id="evt_d16_adj",
                business_id=biz_a,
                event_type="inventory_adjustment",
                language="en",
                data={"item": "Shoes", "quantity": -1, "reason": "damaged", "date": "2026-09-16"},
                created_at=t1,
            ),
            Event(
                id="evt_deleted",
                business_id=biz_a,
                event_type="sale",
                language="en",
                data={"item": "Hat", "quantity": 1, "amount": 200, "currency": "ETB", "date": "2026-09-19"},
                created_at=t3,
                deleted_at=t3,
            ),
            Event(
                id="evt_other_biz",
                business_id=biz_b,
                event_type="sale",
                language="en",
                data={"item": "Coat", "quantity": 1, "amount": 999, "currency": "ETB", "date": "2026-09-19"},
                created_at=t3,
            ),
        ]
        db.add_all(rows)
        db.commit()
    finally:
        db.close()

    # Unfiltered list for tenant A (spoofed business_id query param is ignored)
    resp = client.get(
        f"/api/v1/events?business_id={biz_b}",
        headers=auth_headers(sub_a),
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["success"] is True
    assert body["total"] == 5
    assert body["limit"] == 20
    assert body["offset"] == 0
    assert [item["id"] for item in body["items"]] == [
        "evt_d18_t3",
        "evt_d17_t2_a",
        "evt_d17_t2_b",
        "evt_d17_t1",
        "evt_d16_adj",
    ]
    first = body["items"][0]
    assert set(first.keys()) == {"id", "event_type", "language", "data", "created_at", "updated_at"}
    assert first["updated_at"] is None

    # Filter by types
    by_types = client.get(
        "/api/v1/events?types=sale,purchase",
        headers=auth_headers(sub_a),
    )
    assert by_types.status_code == 200
    assert by_types.json()["total"] == 2
    assert [i["id"] for i in by_types.json()["items"]] == ["evt_d18_t3", "evt_d17_t2_b"]

    # Filter by start/end (inclusive)
    by_date = client.get(
        "/api/v1/events?start=2026-09-17&end=2026-09-17",
        headers=auth_headers(sub_a),
    )
    assert by_date.status_code == 200
    assert by_date.json()["total"] == 3
    assert [i["id"] for i in by_date.json()["items"]] == [
        "evt_d17_t2_a",
        "evt_d17_t2_b",
        "evt_d17_t1",
    ]

    # Pagination
    page1 = client.get("/api/v1/events?limit=2&offset=0", headers=auth_headers(sub_a)).json()
    page2 = client.get("/api/v1/events?limit=2&offset=2", headers=auth_headers(sub_a)).json()
    page3 = client.get("/api/v1/events?limit=2&offset=4", headers=auth_headers(sub_a)).json()
    assert page1["total"] == 5 and page1["limit"] == 2 and page1["offset"] == 0
    assert [i["id"] for i in page1["items"]] == ["evt_d18_t3", "evt_d17_t2_a"]
    assert [i["id"] for i in page2["items"]] == ["evt_d17_t2_b", "evt_d17_t1"]
    assert [i["id"] for i in page3["items"]] == ["evt_d16_adj"]

    # Tenant B only sees its own event
    resp_b = client.get("/api/v1/events", headers=auth_headers(sub_b))
    assert resp_b.status_code == 200
    assert [i["id"] for i in resp_b.json()["items"]] == ["evt_other_biz"]


def test_list_events_validation_errors_and_auth(client):
    # Requires auth
    unauth = client.get("/api/v1/events")
    assert unauth.status_code == 401
    assert unauth.json()["error"]["code"] == "UNAUTHORIZED"

    headers = auth_headers("list_val_user")
    bad_queries = [
        "/api/v1/events?types=unknown_type",
        "/api/v1/events?types=sale,payroll",
        "/api/v1/events?types=sale,",
        "/api/v1/events?start=2026-13-01",
        "/api/v1/events?start=20260917",
        "/api/v1/events?end=not-a-date",
        "/api/v1/events?start=2026-09-20&end=2026-09-10",
        "/api/v1/events?limit=0",
        "/api/v1/events?limit=101",
        "/api/v1/events?limit=-5",
        "/api/v1/events?offset=-1",
    ]
    for url in bad_queries:
        resp = client.get(url, headers=headers)
        assert resp.status_code == 400, f"expected 400 for {url}, got {resp.status_code}"
        body = resp.json()
        assert body["success"] is False
        assert body["error"]["code"] == "VALIDATION_ERROR"


def test_get_patch_delete_404_tenant_isolation_and_delete_idempotency(client, session_factory):
    sub_a = "iso_owner"
    sub_b = "iso_other"
    today = business_today().isoformat()

    created = post_event(
        client,
        {
            "business_id": "ignored",
            "language": "en",
            "event_type": "sale",
            "data": {"item": "Shirt", "quantity": 2, "amount": 600, "currency": "ETB", "date": today},
        },
        sub=sub_a,
    )
    assert created.status_code == 201
    event_id = created.json()["event"]["id"]

    # Nonexistent ID -> 404 for GET, PATCH, DELETE
    for method in ("get", "patch", "delete"):
        kwargs = {"json": {"data": {"item": "Shirt", "quantity": 1, "amount": 300}}} if method == "patch" else {}
        resp = getattr(client, method)("/api/v1/events/event_does_not_exist", headers=auth_headers(sub_a), **kwargs)
        assert resp.status_code == 404
        assert resp.json() == {
            "success": False,
            "error": {"code": "NOT_FOUND", "message": "Record not found."},
        }

    # Another business -> 404 for GET, PATCH, DELETE, and data never changed
    assert client.get(f"/api/v1/events/{event_id}", headers=auth_headers(sub_b)).status_code == 404
    assert (
        client.patch(
            f"/api/v1/events/{event_id}",
            headers=auth_headers(sub_b),
            json={"data": {"item": "Hacked", "quantity": 99, "amount": 1}},
        ).status_code
        == 404
    )
    assert client.delete(f"/api/v1/events/{event_id}", headers=auth_headers(sub_b)).status_code == 404

    untouched = load_event(session_factory, event_id)
    assert untouched is not None
    assert untouched.data["item"] == "Shirt"
    assert untouched.data["amount"] == 600
    assert untouched.deleted_at is None

    # Owner can GET
    got = client.get(f"/api/v1/events/{event_id}", headers=auth_headers(sub_a))
    assert got.status_code == 200
    assert got.json()["success"] is True
    assert got.json()["event"]["id"] == event_id
    assert got.json()["event"]["updated_at"] is None

    # Owner soft-deletes -> 200
    del1 = client.delete(f"/api/v1/events/{event_id}", headers=auth_headers(sub_a))
    assert del1.status_code == 200
    del1_body = del1.json()
    assert del1_body["success"] is True
    assert del1_body["event_id"] == event_id
    assert del1_body["message"] == "Record deleted."
    assert del1_body["deleted_at"]

    # Second DELETE on same already-deleted event -> idempotent 200 with ORIGINAL deleted_at
    del2 = client.delete(f"/api/v1/events/{event_id}", headers=auth_headers(sub_a))
    assert del2.status_code == 200
    assert del2.json() == del1_body

    # After soft-delete: GET and PATCH return 404
    assert client.get(f"/api/v1/events/{event_id}", headers=auth_headers(sub_a)).status_code == 404
    assert (
        client.patch(
            f"/api/v1/events/{event_id}",
            headers=auth_headers(sub_a),
            json={"data": {"item": "Shirt", "quantity": 1, "amount": 300}},
        ).status_code
        == 404
    )


def test_soft_deleted_records_excluded_from_dashboard_queries_units_and_list(
    client, session_factory
):
    sub = "excl_shop"
    biz = f"biz_{sub}"
    today = business_today().isoformat()

    p_resp = post_event(
        client,
        {
            "business_id": "ignored",
            "language": "en",
            "event_type": "purchase",
            "data": {"item": "Shoes", "quantity": 10, "amount": 40000, "currency": "ETB", "date": today},
        },
        sub=sub,
    )
    s_resp = post_event(
        client,
        {
            "business_id": "ignored",
            "language": "en",
            "event_type": "sale",
            "data": {"item": "Shoes", "quantity": 2, "amount": 12000, "currency": "ETB", "date": today},
        },
        sub=sub,
    )
    e_resp = post_event(
        client,
        {
            "business_id": "ignored",
            "language": "en",
            "event_type": "expense",
            "data": {"description": "rent", "amount": 5000, "currency": "ETB", "date": today},
        },
        sub=sub,
    )
    d_resp = post_event(
        client,
        {
            "business_id": "ignored",
            "language": "en",
            "event_type": "customer_debt",
            "data": {
                "customer": "Hana",
                "amount": 1500,
                "currency": "ETB",
                "direction": "owed_to_business",
                "date": today,
            },
        },
        sub=sub,
    )
    p_id = p_resp.json()["event"]["id"]
    s_id = s_resp.json()["event"]["id"]
    e_id = e_resp.json()["event"]["id"]
    d_id = d_resp.json()["event"]["id"]

    # Delete the sale, expense, and debt
    for eid in (s_id, e_id, d_id):
        assert client.delete(f"/api/v1/events/{eid}", headers=auth_headers(sub)).status_code == 200

    # Dashboard excludes deleted sale, expense, debt
    dash = client.get("/api/v1/dashboard", headers=auth_headers(sub)).json()
    assert dash["sales_today"]["amount"] == 0
    assert dash["sales_today"]["count"] == 0
    assert dash["expenses_today"]["amount"] == 0
    assert dash["expenses_today"]["count"] == 0
    assert dash["customer_debt"]["total"] == 0
    assert dash["inventory"]["all_items"] == [{"item": "Shoes", "quantity": 10, "unit": "units"}]
    assert [a["id"] for a in dash["recent_activity"]] == [p_id]

    # Queries exclude deleted records
    assert post_query(client, "How much did I sell today?", sub=sub).json()["result"]["amount"] == 0
    assert post_query(client, "How many shoes do I have left?", sub=sub).json()["result"]["quantity"] == 10
    assert post_query(client, "What is my inventory cost?", sub=sub).json()["result"]["total"] == 40000

    # List excludes deleted records
    listed = client.get("/api/v1/events", headers=auth_headers(sub)).json()
    assert listed["total"] == 1
    assert [i["id"] for i in listed["items"]] == [p_id]

    # Delete the purchase too -> inventory quantity 0, inventory value 0, stocked item names empty
    assert client.delete(f"/api/v1/events/{p_id}", headers=auth_headers(sub)).status_code == 200
    assert post_query(client, "How many shoes do I have left?", sub=sub).json()["result"]["quantity"] == 0
    assert post_query(client, "What is my inventory cost?", sub=sub).json()["result"]["total"] == 0
    db = session_factory()
    try:
        assert get_stocked_item_names(db, biz) == []
    finally:
        db.close()


def test_patch_validation_parity_and_unit_word_guard_excludes_self(client, session_factory):
    sub = "val_parity_shop"
    biz = f"biz_{sub}"

    # Stock Shoes
    assert (
        post_event(
            client,
            {
                "business_id": "ignored",
                "language": "en",
                "event_type": "purchase",
                "data": {"item": "Shoes", "quantity": 10, "amount": 20000, "currency": "ETB"},
            },
            sub=sub,
        ).status_code
        == 201
    )
    sale_id = post_event(
        client,
        {
            "business_id": "ignored",
            "language": "en",
            "event_type": "sale",
            "data": {"item": "Shoes", "quantity": 1, "amount": 3000, "currency": "ETB"},
        },
        sub=sub,
    ).json()["event"]["id"]

    # Unit-word item rejected on PATCH when not stocked
    unit_reject = client.patch(
        f"/api/v1/events/{sale_id}",
        headers=auth_headers(sub),
        json={"data": {"item": "pair", "quantity": 1, "amount": 3000, "currency": "ETB"}},
    )
    assert unit_reject.status_code == 400
    assert unit_reject.json()["status"] == "needs_clarification"
    assert "item" in unit_reject.json()["missing_fields"]
    assert "Shoes" in unit_reject.json()["message"]

    # Unit-word guard computes stocked items EXCLUDING the event being edited:
    # Seed a bad inventory_adjustment (+5 pair) directly into DB; editing that same
    # adjustment while keeping item="pair" must be rejected because excluding itself
    # leaves no "pair" in stock.
    db = session_factory()
    try:
        bad_adj = Event(
            id="evt_bad_adj_pair",
            business_id=biz,
            event_type="inventory_adjustment",
            language="en",
            data={"item": "pair", "quantity": 5, "reason": "opening", "date": "2026-09-17"},
        )
        db.add(bad_adj)
        db.commit()
    finally:
        db.close()

    self_exclude = client.patch(
        "/api/v1/events/evt_bad_adj_pair",
        headers=auth_headers(sub),
        json={"data": {"item": "pair", "quantity": 4, "reason": "recount", "date": "2026-09-17"}},
    )
    assert self_exclude.status_code == 400
    assert self_exclude.json()["status"] == "needs_clarification"
    assert "item" in self_exclude.json()["missing_fields"]

    # If the business actually stocks a unit-word item ("box"), editing a sale to "boxes" is allowed
    assert (
        post_event(
            client,
            {
                "business_id": "ignored",
                "language": "en",
                "event_type": "purchase",
                "data": {"item": "box", "quantity": 10, "amount": 500, "currency": "ETB"},
            },
            sub=sub,
        ).status_code
        == 201
    )
    ok_box = client.patch(
        f"/api/v1/events/{sale_id}",
        headers=auth_headers(sub),
        json={"data": {"item": "boxes", "quantity": 2, "amount": 200, "currency": "ETB", "unit": "box"}},
    )
    assert ok_box.status_code == 200
    assert ok_box.json()["event"]["data"]["item"] == "boxes"
    assert ok_box.json()["event"]["data"]["unit"] == "box"
    assert ok_box.json()["event"]["updated_at"] is not None

    # Non-finite / too-large / boolean amounts rejected like create
    for bad_amount in ("Infinity", "-Infinity", "NaN", 1000000000001, True, 0, -10):
        resp = client.patch(
            f"/api/v1/events/{sale_id}",
            headers=auth_headers(sub),
            json={"data": {"item": "Shoes", "quantity": 1, "amount": bad_amount, "currency": "ETB"}},
        )
        assert resp.status_code == 400, f"expected 400 for amount={bad_amount!r}"
        assert resp.json()["error"]["code"] == "VALIDATION_ERROR"

    # Bad currency rejected like create; blank defaults to ETB; lowercase normalized
    bad_curr = client.patch(
        f"/api/v1/events/{sale_id}",
        headers=auth_headers(sub),
        json={"data": {"item": "Shoes", "quantity": 1, "amount": 1000, "currency": 123}},
    )
    assert bad_curr.status_code == 400
    assert bad_curr.json()["error"]["code"] == "VALIDATION_ERROR"

    norm_curr = client.patch(
        f"/api/v1/events/{sale_id}",
        headers=auth_headers(sub),
        json={"data": {"item": "Shoes", "quantity": 1, "amount": 1000, "currency": "usd"}},
    )
    assert norm_curr.status_code == 200
    assert norm_curr.json()["event"]["data"]["currency"] == "USD"

    default_curr = client.patch(
        f"/api/v1/events/{sale_id}",
        headers=auth_headers(sub),
        json={"data": {"item": "Shoes", "quantity": 1, "amount": 1000, "currency": ""}},
    )
    assert default_curr.status_code == 200
    assert default_curr.json()["event"]["data"]["currency"] == "ETB"

    # Missing required field -> needs_clarification
    missing_resp = client.patch(
        f"/api/v1/events/{sale_id}",
        headers=auth_headers(sub),
        json={"data": {"item": "Shoes", "quantity": 1}},
    )
    assert missing_resp.status_code == 400
    assert missing_resp.json()["status"] == "needs_clarification"
    assert "amount" in missing_resp.json()["missing_fields"]

    # event_type cannot be changed
    change_type = client.patch(
        f"/api/v1/events/{sale_id}",
        headers=auth_headers(sub),
        json={"event_type": "purchase", "data": {"item": "Shoes", "quantity": 1, "amount": 1000}},
    )
    assert change_type.status_code == 400
    assert change_type.json()["error"]["code"] == "VALIDATION_ERROR"


def test_patch_all_event_types_and_ignores_body_business_id(client, session_factory):
    sub = "all_types_patch_user"
    today = business_today().isoformat()

    cases = [
        (
            "purchase",
            {"item": "Shirts", "quantity": 10, "amount": 5000, "currency": "ETB", "date": today},
            {"item": "Shirts", "quantity": 12, "amount": 6000, "currency": "ETB", "supplier": "Addis Tex", "date": today},
            "Purchase updated:",
        ),
        (
            "expense",
            {"description": "rent", "amount": 2000, "currency": "ETB", "date": today},
            {"description": "shop rent", "amount": 2500, "currency": "ETB", "category": "rent", "date": today},
            "Expense updated:",
        ),
        (
            "customer_debt",
            {"customer": "Hana", "amount": 600, "currency": "ETB", "direction": "owed_to_business", "date": today},
            {"customer": "Hana", "amount": 400, "currency": "ETB", "direction": "owed_by_business", "date": today},
            "Customer debt updated:",
        ),
        (
            "inventory_adjustment",
            {"item": "Shirts", "quantity": -1, "reason": "damaged", "date": today},
            {"item": "Shirts", "quantity": 2, "reason": "recount", "date": today},
            "Inventory adjustment updated:",
        ),
    ]

    for event_type, initial_data, new_data, expected_prefix in cases:
        created = post_event(
            client,
            {"business_id": "ignored", "language": "en", "event_type": event_type, "data": initial_data},
            sub=sub,
        )
        assert created.status_code == 201
        eid = created.json()["event"]["id"]

        patched = client.patch(
            f"/api/v1/events/{eid}",
            headers=auth_headers(sub),
            json={"business_id": "biz_spoofed", "data": new_data},
        )
        assert patched.status_code == 200
        body = patched.json()
        assert body["success"] is True
        assert body["event"]["event_type"] == event_type
        assert body["event"]["updated_at"] is not None
        assert body["message"].startswith(expected_prefix)
        stored = load_event(session_factory, eid)
        assert stored is not None
        assert stored.business_id == f"biz_{sub}"


def test_friend_bug_regression_edit_pair_to_shoes_quantity_and_delete(client, session_factory):
    sub = "friend_shoes_shop"
    biz = f"biz_{sub}"
    today = business_today().isoformat()

    # 1. Purchase 34 Shoes for 153000 ETB
    p = post_event(
        client,
        {
            "business_id": "ignored",
            "language": "en",
            "event_type": "purchase",
            "data": {"item": "Shoes", "quantity": 34, "amount": 153000, "currency": "ETB", "date": today},
        },
        sub=sub,
    )
    assert p.status_code == 201

    # 2. Insert a bad sale with item "pair", quantity 5, amount 30000 directly into DB
    bad_sale_id = "event_bad_pair_sale"
    db = session_factory()
    try:
        db.add(
            Event(
                id=bad_sale_id,
                business_id=biz,
                event_type="sale",
                language="en",
                data={
                    "item": "pair",
                    "quantity": 5,
                    "amount": 30000,
                    "currency": "ETB",
                    "customer": None,
                    "date": today,
                },
            )
        )
        db.commit()
    finally:
        db.close()

    # Before fix: "How many shoes do I have left?" answers 34
    before_q = post_query(client, "How many shoes do I have left?", sub=sub)
    assert before_q.status_code == 200
    assert before_q.json()["result"]["quantity"] == 34

    # 3. PATCH that sale's data to item "Shoes" (quantity 5, amount 30000, currency ETB) -> 200
    patched = client.patch(
        f"/api/v1/events/{bad_sale_id}",
        headers=auth_headers(sub),
        json={"data": {"item": "Shoes", "quantity": 5, "amount": 30000, "currency": "ETB"}},
    )
    assert patched.status_code == 200
    patch_body = patched.json()
    assert patch_body["success"] is True
    assert patch_body["event"]["id"] == bad_sale_id
    assert patch_body["event"]["data"]["item"] == "Shoes"
    assert patch_body["event"]["updated_at"] is not None
    assert patch_body["message"].startswith("Sale updated:")

    # After fix: query answers 29, inventory cost gives 130500 ETB, dashboard all_items shows Shoes 29
    qty_after = post_query(client, "How many shoes do I have left?", sub=sub)
    assert qty_after.status_code == 200
    assert qty_after.json()["result"]["quantity"] == 29

    cost_after = post_query(client, "What is my inventory cost?", sub=sub)
    assert cost_after.status_code == 200
    assert cost_after.json()["query_type"] == "inventory_value"
    assert cost_after.json()["result"]["total"] == 130500
    assert cost_after.json()["result"]["currency"] == "ETB"

    dash = client.get("/api/v1/dashboard", headers=auth_headers(sub)).json()
    shoes_entries = [x for x in dash["inventory"]["all_items"] if x["item"] == "Shoes"]
    assert len(shoes_entries) == 1
    assert shoes_entries[0]["quantity"] == 29

    # 4. Quantity edit: change sale quantity 5 -> 4 -> 30 left
    qty_edit = client.patch(
        f"/api/v1/events/{bad_sale_id}",
        headers=auth_headers(sub),
        json={"data": {"item": "Shoes", "quantity": 4, "amount": 24000, "currency": "ETB"}},
    )
    assert qty_edit.status_code == 200
    assert post_query(client, "How many shoes do I have left?", sub=sub).json()["result"]["quantity"] == 30

    # 5. Delete it -> 34 left
    deleted = client.delete(f"/api/v1/events/{bad_sale_id}", headers=auth_headers(sub))
    assert deleted.status_code == 200
    assert post_query(client, "How many shoes do I have left?", sub=sub).json()["result"]["quantity"] == 34


def test_idempotency_replay_of_soft_deleted_event_returns_409_without_resurrecting(
    client, session_factory
):
    sub = "idem_del_shop"
    headers = {**auth_headers(sub), "Idempotency-Key": "sale-idem-delete-1"}
    payload = {
        "business_id": "ignored",
        "language": "en",
        "event_type": "sale",
        "data": {"item": "Coffee", "quantity": 2, "amount": 300, "currency": "ETB", "date": "2026-09-17"},
    }

    created = post_event(client, payload, headers=headers)
    assert created.status_code == 201
    event_id = created.json()["event"]["id"]

    deleted = client.delete(f"/api/v1/events/{event_id}", headers=auth_headers(sub))
    assert deleted.status_code == 200
    original_deleted_at = deleted.json()["deleted_at"]

    # Replay the exact same create request with the same Idempotency-Key
    replayed = post_event(client, payload, headers=headers)
    assert replayed.status_code == 409
    body = replayed.json()
    assert body["success"] is False
    assert body["error"]["code"] == "IDEMPOTENCY_CONFLICT"

    # Event remains soft-deleted (never resurrected)
    stored = load_event(session_factory, event_id)
    assert stored is not None
    assert stored.deleted_at is not None
    assert client.get(f"/api/v1/events/{event_id}", headers=auth_headers(sub)).status_code == 404
    assert client.get("/api/v1/events", headers=auth_headers(sub)).json()["total"] == 0
    assert client.delete(f"/api/v1/events/{event_id}", headers=auth_headers(sub)).json()["deleted_at"] == original_deleted_at


def test_patch_and_delete_commit_failure_return_500_and_rollback(session_factory, monkeypatch):
    import app.db as db_module
    from fastapi.testclient import TestClient
    from app.main import app

    sub = "tx_fail_shop"
    monkeypatch.setattr(db_module, "SessionLocal", session_factory)
    monkeypatch.setattr(app, "dependency_overrides", {})

    with TestClient(app) as ok_client:
        created = post_event(
            ok_client,
            {
                "business_id": "ignored",
                "language": "en",
                "event_type": "expense",
                "data": {"description": "fuel", "amount": 500, "currency": "ETB", "date": "2026-09-17"},
            },
            sub=sub,
        )
    assert created.status_code == 201
    event_id = created.json()["event"]["id"]

    # PATCH commit failure -> 500 without success body, rolled back
    failing_patch_factory, patch_stats = _instrumented_session_factory(
        session_factory, fail_on="commit"
    )
    monkeypatch.setattr(db_module, "SessionLocal", failing_patch_factory)
    with TestClient(app, raise_server_exceptions=False) as fail_client:
        patch_resp = fail_client.patch(
            f"/api/v1/events/{event_id}",
            headers=auth_headers(sub),
            json={"data": {"description": "fuel", "amount": 999, "currency": "ETB", "date": "2026-09-17"}},
        )
    assert patch_resp.status_code == 500
    patch_body = patch_resp.json()
    assert patch_body["success"] is False
    assert "event" not in patch_body
    assert patch_body["error"]["code"] == "PERSISTENCE_ERROR"
    assert patch_stats["rollbacks"] >= 1
    assert load_event(session_factory, event_id).data["amount"] == 500

    # DELETE commit failure -> 500 without success body, rolled back
    failing_del_factory, del_stats = _instrumented_session_factory(
        session_factory, fail_on="commit"
    )
    monkeypatch.setattr(db_module, "SessionLocal", failing_del_factory)
    with TestClient(app, raise_server_exceptions=False) as fail_client:
        del_resp = fail_client.delete(
            f"/api/v1/events/{event_id}",
            headers=auth_headers(sub),
        )
    assert del_resp.status_code == 500
    del_body = del_resp.json()
    assert del_body["success"] is False
    assert del_body["error"]["code"] == "PERSISTENCE_ERROR"
    assert del_stats["rollbacks"] >= 1
    assert load_event(session_factory, event_id).deleted_at is None


def test_startup_migration_adds_missing_columns_preserves_rows_and_is_idempotent(tmp_path):
    db_path = tmp_path / "legacy_events.db"
    engine = create_engine(
        f"sqlite:///{db_path}",
        connect_args={"check_same_thread": False},
        future=True,
    )
    try:
        # Create OLD schema without updated_at, deleted_at, or composite index
        with engine.begin() as conn:
            conn.execute(
                text(
                    """
                    CREATE TABLE events (
                        id VARCHAR(64) NOT NULL PRIMARY KEY,
                        business_id VARCHAR(128) NOT NULL,
                        event_type VARCHAR(64) NOT NULL,
                        language VARCHAR(16) NOT NULL,
                        data JSON NOT NULL,
                        created_at DATETIME NOT NULL
                    )
                    """
                )
            )
            conn.execute(
                text(
                    """
                    INSERT INTO events (id, business_id, event_type, language, data, created_at)
                    VALUES (:id, :business_id, :event_type, :language, :data, :created_at)
                    """
                ),
                {
                    "id": "evt_legacy_1",
                    "business_id": "biz_legacy",
                    "event_type": "sale",
                    "language": "en",
                    "data": json.dumps(
                        {
                            "item": "Shoes",
                            "quantity": 2,
                            "amount": 5000,
                            "currency": "ETB",
                            "date": "2026-09-17",
                        }
                    ),
                    "created_at": "2026-09-17 10:00:00",
                },
            )

        before_cols = {c["name"] for c in inspect(engine).get_columns("events")}
        assert "updated_at" not in before_cols
        assert "deleted_at" not in before_cols

        # First init_db adds missing columns & index without touching existing row
        init_db(engine)

        after_cols = {c["name"] for c in inspect(engine).get_columns("events")}
        assert "updated_at" in after_cols
        assert "deleted_at" in after_cols
        after_indexes = {idx["name"] for idx in inspect(engine).get_indexes("events")}
        assert EVENTS_BUSINESS_DELETED_INDEX in after_indexes

        # Second init_db is harmless / idempotent
        init_db(engine)

        with Session(engine) as db:
            row = db.get(Event, "evt_legacy_1")
            assert row is not None
            assert row.business_id == "biz_legacy"
            assert row.data["item"] == "Shoes"
            assert row.data["amount"] == 5000
            assert row.updated_at is None
            assert row.deleted_at is None
    finally:
        engine.dispose()


def test_startup_migration_uses_timestamptz_and_if_not_exists_on_postgres(monkeypatch):
    executed_sql: list[str] = []

    class FakeInspector:
        def has_table(self, name: str) -> bool:
            return name == "events"

        def get_columns(self, _name: str):
            return [{"name": "id"}, {"name": "business_id"}, {"name": "created_at"}]

        def get_indexes(self, _name: str):
            return []

    class FakeConn:
        def execute(self, stmt):
            executed_sql.append(str(stmt))

    class FakeBegin:
        def __enter__(self):
            return FakeConn()

        def __exit__(self, *args):
            return False

    class FakeDialect:
        name = "postgresql"

    class FakeEngine:
        dialect = FakeDialect()

        def begin(self):
            return FakeBegin()

    import app.db as db_module

    monkeypatch.setattr(db_module, "inspect", lambda _eng: FakeInspector())
    _migrate_events_table(FakeEngine())  # type: ignore[arg-type]

    assert any("updated_at TIMESTAMP WITH TIME ZONE" in sql for sql in executed_sql)
    assert any("deleted_at TIMESTAMP WITH TIME ZONE" in sql for sql in executed_sql)
    assert any(
        f"CREATE INDEX IF NOT EXISTS {EVENTS_BUSINESS_DELETED_INDEX}" in sql
        for sql in executed_sql
    )


def test_patch_event_date_validation_valid_future_and_invalid(
    client, session_factory, monkeypatch
):
    from datetime import date

    monkeypatch.setattr("app.business_time.business_today", lambda: date(2026, 12, 17))
    sub = "patch_date_shop"

    created = post_event(
        client,
        {
            "business_id": "ignored",
            "language": "en",
            "event_type": "sale",
            "data": {
                "item": "Shirts",
                "quantity": 2,
                "amount": 1000,
                "currency": "ETB",
                "date": "2026-12-10",
            },
        },
        sub=sub,
    )
    assert created.status_code == 201
    event_id = created.json()["event"]["id"]

    # Valid past date and today succeed on PATCH.
    for valid_date in ("2026-12-01", "2026-12-17"):
        ok = client.patch(
            f"/api/v1/events/{event_id}",
            headers=auth_headers(sub),
            json={
                "data": {
                    "item": "Shirts",
                    "quantity": 2,
                    "amount": 1100,
                    "currency": "ETB",
                    "date": valid_date,
                }
            },
        )
        assert ok.status_code == 200, valid_date
        assert ok.json()["event"]["data"]["date"] == valid_date

    # Future date rejected on PATCH without mutating stored record.
    future_resp = client.patch(
        f"/api/v1/events/{event_id}",
        headers=auth_headers(sub),
        json={
            "data": {
                "item": "Shirts",
                "quantity": 2,
                "amount": 9999,
                "currency": "ETB",
                "date": "2026-12-18",
            }
        },
    )
    assert future_resp.status_code == 400
    fbody = future_resp.json()
    assert fbody["success"] is False
    assert fbody["status"] == "needs_clarification"
    assert fbody["missing_fields"] == ["date"]
    assert fbody["message"] == (
        "This date is in the future. Records can only be saved for today or earlier."
    )

    # Invalid dates rejected on PATCH without mutating stored record.
    for bad_date in ("2026-02-30", "2026-13-01", "Feb 30", "20261217"):
        bad_resp = client.patch(
            f"/api/v1/events/{event_id}",
            headers=auth_headers(sub),
            json={
                "data": {
                    "item": "Shirts",
                    "quantity": 2,
                    "amount": 8888,
                    "currency": "ETB",
                    "date": bad_date,
                }
            },
        )
        assert bad_resp.status_code == 400, bad_date
        bbody = bad_resp.json()
        assert bbody["success"] is False
        assert bbody["status"] == "needs_clarification"
        assert bbody["missing_fields"] == ["date"]
        assert bbody["message"] == (
            "That date isn't a real calendar date. Use YYYY-MM-DD, for example 2026-12-17."
        )

    stored = load_event(session_factory, event_id)
    assert stored is not None
    assert stored.data["date"] == "2026-12-17"
    assert stored.data["amount"] == 1100


def test_patch_old_record_amount_without_touching_date_succeeds(
    client, session_factory, monkeypatch
):
    from datetime import date

    monkeypatch.setattr("app.business_time.business_today", lambda: date(2026, 12, 17))
    sub = "legacy_date_shop"
    biz = f"biz_{sub}"

    db = session_factory()
    try:
        db.add_all(
            [
                Event(
                    id="evt_legacy_future",
                    business_id=biz,
                    event_type="sale",
                    language="en",
                    data={
                        "item": "Shirts",
                        "quantity": 2,
                        "amount": 500,
                        "currency": "ETB",
                        "date": "2099-05-01",
                    },
                ),
                Event(
                    id="evt_legacy_invalid",
                    business_id=biz,
                    event_type="expense",
                    language="en",
                    data={
                        "description": "transport",
                        "amount": 400,
                        "currency": "ETB",
                        "date": "2026-02-30",
                    },
                ),
            ]
        )
        db.commit()
    finally:
        db.close()

    # Existing stored records stay readable and listable.
    listed = client.get("/api/v1/events", headers=auth_headers(sub))
    assert listed.status_code == 200
    assert listed.json()["total"] == 2
    assert (
        client.get("/api/v1/events/evt_legacy_future", headers=auth_headers(sub)).status_code
        == 200
    )
    assert (
        client.get("/api/v1/events/evt_legacy_invalid", headers=auth_headers(sub)).status_code
        == 200
    )

    # PATCH changing amount while keeping unchanged stored future date succeeds.
    patch_future = client.patch(
        "/api/v1/events/evt_legacy_future",
        headers=auth_headers(sub),
        json={
            "data": {
                "item": "Shirts",
                "quantity": 2,
                "amount": 650,
                "currency": "ETB",
                "date": "2099-05-01",
            }
        },
    )
    assert patch_future.status_code == 200
    assert patch_future.json()["event"]["data"]["amount"] == 650
    assert patch_future.json()["event"]["data"]["date"] == "2099-05-01"

    # PATCH changing amount while keeping unchanged stored invalid date succeeds.
    patch_invalid = client.patch(
        "/api/v1/events/evt_legacy_invalid",
        headers=auth_headers(sub),
        json={
            "data": {
                "description": "transport",
                "amount": 550,
                "currency": "ETB",
                "date": "2026-02-30",
            }
        },
    )
    assert patch_invalid.status_code == 200
    assert patch_invalid.json()["event"]["data"]["amount"] == 550
    assert patch_invalid.json()["event"]["data"]["date"] == "2026-02-30"

    # PATCH changing amount while omitting date also succeeds and defaults date to today.
    patch_omit = client.patch(
        "/api/v1/events/evt_legacy_future",
        headers=auth_headers(sub),
        json={"data": {"item": "Shirts", "quantity": 2, "amount": 700, "currency": "ETB"}},
    )
    assert patch_omit.status_code == 200
    assert patch_omit.json()["event"]["data"]["amount"] == 700
    assert patch_omit.json()["event"]["data"]["date"] == "2026-12-17"

    # Changing date on the legacy record to a different invalid or future date is still rejected.
    for new_bad in ("2026-13-01", "2099-06-01"):
        rejected = client.patch(
            "/api/v1/events/evt_legacy_invalid",
            headers=auth_headers(sub),
            json={
                "data": {
                    "description": "transport",
                    "amount": 999,
                    "currency": "ETB",
                    "date": new_bad,
                }
            },
        )
        assert rejected.status_code == 400
        assert rejected.json()["status"] == "needs_clarification"
        assert rejected.json()["missing_fields"] == ["date"]

    still_old = load_event(session_factory, "evt_legacy_invalid")
    assert still_old is not None
    assert still_old.data["amount"] == 550
    assert still_old.data["date"] == "2026-02-30"

    # Fixing the legacy invalid date to a valid date succeeds.
    fixed = client.patch(
        "/api/v1/events/evt_legacy_invalid",
        headers=auth_headers(sub),
        json={
            "data": {
                "description": "transport",
                "amount": 550,
                "currency": "ETB",
                "date": "2026-12-16",
            }
        },
    )
    assert fixed.status_code == 200
    assert fixed.json()["event"]["data"]["date"] == "2026-12-16"

