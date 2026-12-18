from __future__ import annotations

from sqlalchemy import select

from app.business_time import business_today
from app.models import Event
from tests.conftest import auth_headers


def _post_event(client, event_type: str, data: dict, *, sub: str = "b6_user"):
    resp = client.post(
        "/api/v1/events",
        json={
            "business_id": "ignored",
            "language": "en",
            "event_type": event_type,
            "data": data,
        },
        headers=auth_headers(sub),
    )
    assert resp.status_code == 201, resp.text
    return resp.json()["event"]["id"]


def _seed_sample_events(client, *, sub: str) -> dict[str, str]:
    today = business_today().isoformat()
    purchase_id = _post_event(
        client,
        "purchase",
        {"item": "Coffee", "quantity": 20, "amount": 4000, "currency": "ETB", "date": today},
        sub=sub,
    )
    sale_id_1 = _post_event(
        client,
        "sale",
        {"item": "Coffee", "quantity": 2, "amount": 600, "currency": "ETB", "date": today},
        sub=sub,
    )
    sale_id_2 = _post_event(
        client,
        "sale",
        {"item": "Coffee", "quantity": 3, "amount": 900, "currency": "ETB", "date": today},
        sub=sub,
    )
    expense_id = _post_event(
        client,
        "expense",
        {"description": "Delivery", "amount": 250, "currency": "ETB", "date": today},
        sub=sub,
    )
    return {
        "purchase": purchase_id,
        "sale_1": sale_id_1,
        "sale_2": sale_id_2,
        "expense": expense_id,
    }


def _load_events(session_factory, event_ids: list[str]) -> dict[str, Event]:
    with session_factory() as db:
        rows = db.scalars(select(Event).where(Event.id.in_(event_ids))).all()
        return {row.id: row for row in rows}


def test_bulk_delete_requires_confirmation_when_false_or_omitted(client, session_factory):
    sub = "b6_confirm_guard"
    ids = _seed_sample_events(client, sub=sub)
    all_ids = list(ids.values())

    # 1. Explicit confirm=False (unscoped)
    resp_false = client.post(
        "/api/v1/events/bulk-delete",
        json={"confirm": False},
        headers=auth_headers(sub),
    )
    assert resp_false.status_code == 400
    body_false = resp_false.json()
    assert body_false["success"] is False
    assert body_false["error"]["code"] == "CONFIRMATION_REQUIRED"
    assert "4" in body_false["error"]["message"]
    assert body_false["error"]["details"] == {"active_count": 4, "types": None}

    # 2. Omitted confirm in JSON object {}
    resp_empty_json = client.post(
        "/api/v1/events/bulk-delete",
        json={},
        headers=auth_headers(sub),
    )
    assert resp_empty_json.status_code == 400
    body_empty = resp_empty_json.json()
    assert body_empty["error"]["code"] == "CONFIRMATION_REQUIRED"
    assert body_empty["error"]["details"] == {"active_count": 4, "types": None}

    # 3. No request body at all
    resp_no_body = client.post(
        "/api/v1/events/bulk-delete",
        headers=auth_headers(sub),
    )
    assert resp_no_body.status_code == 400
    assert resp_no_body.json()["error"]["code"] == "CONFIRMATION_REQUIRED"
    assert resp_no_body.json()["error"]["details"] == {"active_count": 4, "types": None}

    # 4. Scoped types with confirm omitted
    resp_scoped = client.post(
        "/api/v1/events/bulk-delete",
        json={"types": ["sale"]},
        headers=auth_headers(sub),
    )
    assert resp_scoped.status_code == 400
    body_scoped = resp_scoped.json()
    assert body_scoped["error"]["code"] == "CONFIRMATION_REQUIRED"
    assert "2" in body_scoped["error"]["message"]
    assert "sale" in body_scoped["error"]["message"]
    assert body_scoped["error"]["details"] == {"active_count": 2, "types": ["sale"]}

    # Verify all 4 records remain active and untouched
    loaded = _load_events(session_factory, all_ids)
    assert len(loaded) == 4
    assert all(row.deleted_at is None for row in loaded.values())

    listed = client.get("/api/v1/events", headers=auth_headers(sub))
    assert listed.status_code == 200
    assert listed.json()["total"] == 4


def test_bulk_delete_confirmed_all_records_with_tenant_isolation(client, session_factory):
    sub_a = "b6_tenant_a"
    sub_b = "b6_tenant_b"

    ids_a = _seed_sample_events(client, sub=sub_a)
    ids_b = _seed_sample_events(client, sub=sub_b)

    resp = client.post(
        "/api/v1/events/bulk-delete",
        json={"confirm": True},
        headers=auth_headers(sub_a),
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["success"] is True
    assert body["deleted_count"] == 4
    assert body["types"] is None
    assert body["deleted_at"] is not None
    assert body["message"] == "Deleted 4 records."

    # Tenant A's rows are soft-deleted (still exist in DB, deleted_at set)
    rows_a = _load_events(session_factory, list(ids_a.values()))
    assert len(rows_a) == 4
    assert all(row.deleted_at is not None for row in rows_a.values())
    assert len({row.deleted_at for row in rows_a.values()}) == 1

    # Tenant A's active list and dashboard are now empty
    list_a = client.get("/api/v1/events", headers=auth_headers(sub_a)).json()
    assert list_a["total"] == 0
    assert list_a["items"] == []

    dash_a = client.get("/api/v1/dashboard", headers=auth_headers(sub_a)).json()
    assert dash_a["sales_today"]["count"] == 0
    assert dash_a["expenses_today"]["count"] == 0

    # Tenant B's records are completely untouched
    rows_b = _load_events(session_factory, list(ids_b.values()))
    assert len(rows_b) == 4
    assert all(row.deleted_at is None for row in rows_b.values())

    list_b = client.get("/api/v1/events", headers=auth_headers(sub_b)).json()
    assert list_b["total"] == 4


def test_bulk_delete_confirmed_scoped_by_types(client, session_factory):
    sub = "b6_scoped_types"
    ids = _seed_sample_events(client, sub=sub)

    # Delete only sales
    resp_sales = client.post(
        "/api/v1/events/bulk-delete",
        json={"confirm": True, "types": ["sale"]},
        headers=auth_headers(sub),
    )
    assert resp_sales.status_code == 200
    body_sales = resp_sales.json()
    assert body_sales["success"] is True
    assert body_sales["deleted_count"] == 2
    assert body_sales["types"] == ["sale"]
    assert body_sales["deleted_at"] is not None
    assert body_sales["message"] == "Deleted 2 records."

    loaded = _load_events(session_factory, list(ids.values()))
    assert loaded[ids["sale_1"]].deleted_at is not None
    assert loaded[ids["sale_2"]].deleted_at is not None
    assert loaded[ids["expense"]].deleted_at is None
    assert loaded[ids["purchase"]].deleted_at is None

    # Active list still has purchase and expense
    remaining = client.get("/api/v1/events", headers=auth_headers(sub)).json()
    assert remaining["total"] == 2
    assert {item["event_type"] for item in remaining["items"]} == {"purchase", "expense"}

    # Deleting a single remaining expense verifies singular message and deduplicated types
    resp_expense = client.post(
        "/api/v1/events/bulk-delete",
        json={"confirm": True, "types": [" expense ", "expense"]},
        headers=auth_headers(sub),
    )
    assert resp_expense.status_code == 200
    body_expense = resp_expense.json()
    assert body_expense["deleted_count"] == 1
    assert body_expense["types"] == ["expense"]
    assert body_expense["message"] == "Deleted 1 record."

    loaded_after = _load_events(session_factory, list(ids.values()))
    assert loaded_after[ids["expense"]].deleted_at is not None
    assert loaded_after[ids["purchase"]].deleted_at is None


def test_bulk_delete_confirmed_when_zero_active_records(client, session_factory):
    sub = "b6_empty_shop"

    # Brand new tenant with 0 records
    resp_empty = client.post(
        "/api/v1/events/bulk-delete",
        json={"confirm": True},
        headers=auth_headers(sub),
    )
    assert resp_empty.status_code == 200
    assert resp_empty.json() == {
        "success": True,
        "deleted_count": 0,
        "types": None,
        "deleted_at": None,
        "message": "No active records to delete.",
    }

    # Create one sale, delete it once, then call bulk-delete again -> 0 deleted and original deleted_at preserved
    today = business_today().isoformat()
    sale_id = _post_event(
        client,
        "sale",
        {"item": "Tea", "quantity": 1, "amount": 100, "currency": "ETB", "date": today},
        sub=sub,
    )
    first_del = client.post(
        "/api/v1/events/bulk-delete",
        json={"confirm": True, "types": ["sale"]},
        headers=auth_headers(sub),
    )
    assert first_del.status_code == 200
    assert first_del.json()["deleted_count"] == 1
    original_deleted_at = _load_events(session_factory, [sale_id])[sale_id].deleted_at
    assert original_deleted_at is not None

    second_del = client.post(
        "/api/v1/events/bulk-delete",
        json={"confirm": True, "types": ["sale"]},
        headers=auth_headers(sub),
    )
    assert second_del.status_code == 200
    assert second_del.json() == {
        "success": True,
        "deleted_count": 0,
        "types": ["sale"],
        "deleted_at": None,
        "message": "No active records to delete.",
    }
    assert _load_events(session_factory, [sale_id])[sale_id].deleted_at == original_deleted_at


def test_bulk_delete_invalid_event_type_returns_validation_error(client, session_factory):
    sub = "b6_invalid_type"
    ids = _seed_sample_events(client, sub=sub)

    for payload in (
        {"confirm": True, "types": ["unknown_type"]},
        {"confirm": False, "types": ["unknown_type"]},
        {"confirm": True, "types": ["sale", "not_supported"]},
        {"confirm": True, "types": [""]},
        {"confirm": True, "types": ["   "]},
    ):
        resp = client.post(
            "/api/v1/events/bulk-delete",
            json=payload,
            headers=auth_headers(sub),
        )
        assert resp.status_code == 400, payload
        body = resp.json()
        assert body["success"] is False
        assert body["error"]["code"] == "VALIDATION_ERROR"

    # Ensure nothing was deleted
    loaded = _load_events(session_factory, list(ids.values()))
    assert all(row.deleted_at is None for row in loaded.values())


def test_bulk_delete_requires_authentication(client):
    resp = client.post(
        "/api/v1/events/bulk-delete",
        json={"confirm": True},
    )
    assert resp.status_code == 401
    assert resp.json()["error"]["code"] == "UNAUTHORIZED"


def test_single_record_delete_remains_unchanged(client, session_factory):
    sub = "b6_single_delete"
    other = "b6_single_delete_other"
    ids = _seed_sample_events(client, sub=sub)
    target_id = ids["sale_1"]

    # Another business cannot delete it
    other_del = client.delete(f"/api/v1/events/{target_id}", headers=auth_headers(other))
    assert other_del.status_code == 404

    # Owner soft-deletes single record
    del_resp = client.delete(f"/api/v1/events/{target_id}", headers=auth_headers(sub))
    assert del_resp.status_code == 200
    del_body = del_resp.json()
    assert del_body["success"] is True
    assert del_body["event_id"] == target_id
    assert del_body["message"] == "Record deleted."
    assert del_body["deleted_at"]

    # Idempotent repeat delete returns exact same response
    del_resp_2 = client.delete(f"/api/v1/events/{target_id}", headers=auth_headers(sub))
    assert del_resp_2.status_code == 200
    assert del_resp_2.json() == del_body

    # Only that one record was soft-deleted; the other 3 remain active
    loaded = _load_events(session_factory, list(ids.values()))
    assert loaded[target_id].deleted_at is not None
    for key, eid in ids.items():
        if key != "sale_1":
            assert loaded[eid].deleted_at is None

    # Subsequent bulk-delete confirmation check reports 3 active records (not 4)
    guard_resp = client.post(
        "/api/v1/events/bulk-delete",
        json={"confirm": False},
        headers=auth_headers(sub),
    )
    assert guard_resp.status_code == 400
    assert guard_resp.json()["error"]["code"] == "CONFIRMATION_REQUIRED"
    assert guard_resp.json()["error"]["details"] == {"active_count": 3, "types": None}
