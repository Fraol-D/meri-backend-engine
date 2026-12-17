from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.business_time import BUSINESS_ZONE, business_today
from app.models import Event
from app.services.analytics_service import execute_deterministic_query
from app.services.events.sale_service import process_sale_event
from app.services.inventory import sale_edit_can_reduce_stock
from tests.conftest import auth_headers

# 2026-10-07 22:30 UTC == 2026-10-08 01:30 Africa/Addis_Ababa (UTC+3)
MIDNIGHT_BOUNDARY_UTC = datetime(2026, 10, 7, 22, 30, 0, tzinfo=timezone.utc)
MIDNIGHT_BOUNDARY_NAIVE_UTC = datetime(2026, 10, 7, 22, 30, 0)


def _freeze_addis(monkeypatch, instant_utc: datetime) -> None:
    localized = instant_utc.astimezone(BUSINESS_ZONE)
    monkeypatch.setattr("app.business_time.business_now", lambda: localized)


def _post_event(client, payload: dict, *, sub: str = "b3_user", params: dict | None = None):
    return client.post(
        "/api/v1/events",
        json=payload,
        params=params,
        headers=auth_headers(sub),
    )


def _patch_event(client, event_id: str, data: dict, *, sub: str = "b3_user", params: dict | None = None):
    return client.patch(
        f"/api/v1/events/{event_id}",
        json={"data": data},
        params=params,
        headers=auth_headers(sub),
    )


def _delete_event(client, event_id: str, *, sub: str = "b3_user"):
    return client.delete(f"/api/v1/events/{event_id}", headers=auth_headers(sub))


def _post_query(client, query: str, *, sub: str = "b3_user"):
    return client.post(
        "/api/v1/query",
        json={"business_id": "ignored", "language": "en", "query": query},
        headers=auth_headers(sub),
    )


def _get_dashboard(client, *, sub: str = "b3_user"):
    return client.get("/api/v1/dashboard", headers=auth_headers(sub))


# ---------------------------------------------------------------------------
# Case 1: Refunds and returns (first-class sale_return event type)
# ---------------------------------------------------------------------------


def test_sale_return_crud_validation_and_messages(client):
    sub = "b3_return_crud"
    today = business_today().isoformat()
    tomorrow = (business_today() + timedelta(days=1)).isoformat()

    # Missing required fields -> 400 needs_clarification
    missing = _post_event(
        client,
        {
            "business_id": "ignored",
            "language": "en",
            "event_type": "sale_return",
            "data": {"item": "shirts"},
        },
        sub=sub,
    )
    assert missing.status_code == 400
    assert missing.json()["status"] == "needs_clarification"
    assert set(missing.json()["missing_fields"]) == {"quantity", "amount"}

    # Invalid & future dates -> 400 needs_clarification
    bad_date = _post_event(
        client,
        {
            "business_id": "ignored",
            "language": "en",
            "event_type": "sale_return",
            "data": {"item": "shirts", "quantity": 1, "amount": 100, "date": "2026-02-30"},
        },
        sub=sub,
    )
    assert bad_date.status_code == 400
    assert bad_date.json()["status"] == "needs_clarification"
    assert "date" in bad_date.json()["missing_fields"]

    future_date = _post_event(
        client,
        {
            "business_id": "ignored",
            "language": "en",
            "event_type": "sale_return",
            "data": {"item": "shirts", "quantity": 1, "amount": 100, "date": tomorrow},
        },
        sub=sub,
    )
    assert future_date.status_code == 400
    assert future_date.json()["status"] == "needs_clarification"
    assert "date" in future_date.json()["missing_fields"]

    # Non-positive amount -> 400 VALIDATION_ERROR
    bad_amt = _post_event(
        client,
        {
            "business_id": "ignored",
            "language": "en",
            "event_type": "sale_return",
            "data": {"item": "shirts", "quantity": 1, "amount": 0},
        },
        sub=sub,
    )
    assert bad_amt.status_code == 400
    assert bad_amt.json()["error"]["code"] == "VALIDATION_ERROR"
    assert bad_amt.json()["error"]["message"] == "Amount must be greater than zero."

    # Create valid sale_return (omitted currency defaults to ETB, omitted date defaults to Addis today)
    created = _post_event(
        client,
        {
            "business_id": "ignored",
            "language": "en",
            "event_type": "sale_return",
            "data": {
                "item": "shirts",
                "quantity": 2,
                "amount": 450.50,
                "customer": "Abebe",
                "unit": "pieces",
            },
        },
        sub=sub,
    )
    assert created.status_code == 201
    c_body = created.json()
    event_id = c_body["event"]["id"]
    assert c_body["event"]["event_type"] == "sale_return"
    assert c_body["event"]["data"]["item"] == "shirts"
    assert c_body["event"]["data"]["quantity"] == 2
    assert c_body["event"]["data"]["amount"] == 450.5
    assert c_body["event"]["data"]["currency"] == "ETB"
    assert c_body["event"]["data"]["customer"] == "Abebe"
    assert c_body["event"]["data"]["unit"] == "pieces"
    assert c_body["event"]["data"]["date"] == today
    assert c_body["message"] == "Return recorded successfully: 2 shirts refunded 450.5 ETB."

    # List filtered by types=sale_return
    listed = client.get("/api/v1/events", params={"types": "sale_return"}, headers=auth_headers(sub))
    assert listed.status_code == 200
    assert listed.json()["total"] == 1
    assert listed.json()["items"][0]["id"] == event_id

    # Update via PATCH
    updated = _patch_event(
        client,
        event_id,
        {
            "item": "shirts",
            "quantity": 1,
            "amount": 225.25,
            "customer": "Hana",
            "date": today,
        },
        sub=sub,
    )
    assert updated.status_code == 200
    u_body = updated.json()
    assert u_body["event"]["data"]["quantity"] == 1
    assert u_body["event"]["data"]["amount"] == 225.25
    assert u_body["event"]["data"]["currency"] == "ETB"
    assert u_body["event"]["data"]["customer"] == "Hana"
    assert u_body["message"] == "Return updated: 1 shirts refunded 225.25 ETB."

    # Delete via DELETE
    deleted = _delete_event(client, event_id, sub=sub)
    assert deleted.status_code == 200
    listed_after = client.get("/api/v1/events", params={"types": "sale_return"}, headers=auth_headers(sub))
    assert listed_after.json()["total"] == 0


def test_sale_return_stock_restoration_stock_guard_dashboard_and_queries(client):
    sub = "b3_return_e2e"
    today = business_today().isoformat()
    yesterday = (business_today() - timedelta(days=1)).isoformat()

    # 1. Purchase 5 shirts at 200 ETB each (total 1000 ETB)
    assert (
        _post_event(
            client,
            {
                "business_id": "ignored",
                "language": "en",
                "event_type": "purchase",
                "data": {"item": "shirt", "quantity": 5, "amount": 1000, "currency": "ETB", "date": today},
            },
            sub=sub,
        ).status_code
        == 201
    )

    # 2. Sell all 5 shirts for 1500.50 ETB
    sale_resp = _post_event(
        client,
        {
            "business_id": "ignored",
            "language": "en",
            "event_type": "sale",
            "data": {"item": "shirts", "quantity": 5, "amount": 1500.50, "currency": "ETB", "date": today},
        },
        sub=sub,
    )
    assert sale_resp.status_code == 201
    sale_id = sale_resp.json()["event"]["id"]

    # 3. Attempting to sell 1 more shirt is blocked (0 in stock)
    blocked = _post_event(
        client,
        {
            "business_id": "ignored",
            "language": "en",
            "event_type": "sale",
            "data": {"item": "shirts", "quantity": 1, "amount": 300, "currency": "ETB", "date": today},
        },
        sub=sub,
    )
    assert blocked.status_code == 409
    assert blocked.json()["error"]["code"] == "INSUFFICIENT_STOCK"

    # 4. Record an expense today (100.25 ETB)
    assert (
        _post_event(
            client,
            {
                "business_id": "ignored",
                "language": "en",
                "event_type": "expense",
                "data": {"description": "delivery", "amount": 100.25, "currency": "ETB", "date": today},
            },
            sub=sub,
        ).status_code
        == 201
    )

    # 5. Customer returns 2 shirts for 600.20 ETB today (plural matches 'shirt')
    ret_resp = _post_event(
        client,
        {
            "business_id": "ignored",
            "language": "en",
            "event_type": "sale_return",
            "data": {
                "item": "Shirts",
                "quantity": 2,
                "amount": 600.20,
                "currency": "ETB",
                "customer": "Dawit",
                "date": today,
            },
        },
        sub=sub,
    )
    assert ret_resp.status_code == 201
    ret_id = ret_resp.json()["event"]["id"]

    # Also add a yesterday sale_return that should NOT affect today's sales_today (1 qty? wait, keep separate item so shirt stock stays clean)
    assert (
        _post_event(
            client,
            {
                "business_id": "ignored",
                "language": "en",
                "event_type": "sale_return",
                "data": {"item": "hat", "quantity": 1, "amount": 50, "currency": "ETB", "date": yesterday},
            },
            sub=sub,
        ).status_code
        == 201
    )

    # 6. Inventory queries reflect restored stock (2 shirts, valued at 2 * 200 = 400 ETB)
    inv_qty = _post_query(client, "How many shirts do I have left?", sub=sub).json()
    assert inv_qty["query_type"] == "inventory_quantity"
    assert inv_qty["result"]["quantity"] == 2
    assert inv_qty["result"]["in_inventory"] is True

    inv_val = _post_query(client, "What is my shirt inventory worth?", sub=sub).json()
    assert inv_val["query_type"] == "inventory_value"
    assert inv_val["result"]["total"] == 400

    # 7. Dashboard reflects net sales today (1500.50 - 600.20 = 900.30), restored stock, and clean recent_activity
    dash = _get_dashboard(client, sub=sub).json()
    assert dash["sales_today"]["amount"] == 900.3
    assert dash["sales_today"]["currency"] == "ETB"
    assert dash["sales_today"]["count"] == 1
    shirt_inv = next(i for i in dash["inventory"]["all_items"] if i["item"].lower() == "shirt")
    assert shirt_inv["quantity"] == 2

    ret_activity = next(a for a in dash["recent_activity"] if a["id"] == ret_id)
    assert ret_activity["type"] == "sale_return"
    assert ret_activity["description"] == "Return: 2 Shirts from Dawit"
    assert ret_activity["amount"] == 600.2
    assert ret_activity["currency"] == "ETB"

    # Activity without customer renders "Return: 1 hat"
    hat_activity = next(a for a in dash["recent_activity"] if a["type"] == "sale_return" and a["id"] != ret_id)
    assert hat_activity["description"] == "Return: 1 hat"

    # 8. Query net sales today (overall and item-filtered) & profit today
    sales_q = _post_query(client, "How much did I sell today?", sub=sub).json()
    assert sales_q["query_type"] == "sales_total"
    assert sales_q["result"]["amount"] == 900.3
    assert sales_q["result"]["gross_amount"] == 1500.5
    assert sales_q["result"]["returns_amount"] == 600.2
    assert sales_q["result"]["returns_count"] == 1
    assert "900.30 ETB" in sales_q["message"]

    item_sales_q = _post_query(client, "How many shirts did I sell today?", sub=sub).json()
    assert item_sales_q["query_type"] == "sales_total"
    assert item_sales_q["result"]["amount"] == 900.3
    assert item_sales_q["result"]["quantity"] == 3  # 5 sold - 2 returned

    profit_q = _post_query(client, "What is my profit today?", sub=sub).json()
    assert profit_q["query_type"] == "profit"
    # Net sales (900.30) - expenses (100.25) = 800.05
    assert profit_q["result"]["amount"] == 800.05
    assert profit_q["result"]["sales"] == 900.3
    assert profit_q["result"]["gross_sales"] == 1500.5
    assert profit_q["result"]["returns"] == 600.2
    assert profit_q["result"]["expenses"] == 100.25
    assert "800.05 ETB" in profit_q["message"]

    # 9. Stock guard accounts for restored stock on PATCH sale and new POST sale
    # Excluding sale_id (5), available = purchase(5) + return(2) = 7. Editing sale_id to 7 is allowed, 8 is rejected!
    too_high = _patch_event(
        client,
        sale_id,
        {"item": "shirts", "quantity": 8, "amount": 2400, "currency": "ETB", "date": today},
        sub=sub,
    )
    assert too_high.status_code == 409
    assert too_high.json()["error"]["code"] == "INSUFFICIENT_STOCK"

    within_restored = _patch_event(
        client,
        sale_id,
        {"item": "shirts", "quantity": 6, "amount": 1800, "currency": "ETB", "date": today},
        sub=sub,
    )
    assert within_restored.status_code == 200

    # Now 1 shirt left (5 + 2 - 6 = 1); selling 1 succeeds, selling 1 more fails
    assert (
        _post_event(
            client,
            {
                "business_id": "ignored",
                "language": "en",
                "event_type": "sale",
                "data": {"item": "shirts", "quantity": 1, "amount": 300, "currency": "ETB", "date": today},
            },
            sub=sub,
        ).status_code
        == 201
    )
    assert (
        _post_event(
            client,
            {
                "business_id": "ignored",
                "language": "en",
                "event_type": "sale",
                "data": {"item": "shirts", "quantity": 1, "amount": 300, "currency": "ETB", "date": today},
            },
            sub=sub,
        ).status_code
        == 409
    )

    # 10. Deleting the sale_return removes the restored stock and restores gross sales in queries/dashboard
    assert _delete_event(client, ret_id, sub=sub).status_code == 200
    dash_after = _get_dashboard(client, sub=sub).json()
    assert dash_after["sales_today"]["amount"] == 2100  # 1800 + 300
    sales_after = _post_query(client, "How much did I sell today?", sub=sub).json()
    assert sales_after["result"]["amount"] == 2100
    inv_after = _post_query(client, "How many shirts do I have left?", sub=sub).json()
    assert inv_after["result"]["quantity"] == -2  # 5 - 6 - 1


def test_sale_edit_can_reduce_stock_accounts_for_sale_and_sale_return():
    # sale: increasing qty or changing item can reduce stock
    assert sale_edit_can_reduce_stock({"item": "shirts", "quantity": 2}, {"item": "shirts", "quantity": 3}) is True
    assert sale_edit_can_reduce_stock({"item": "shirts", "quantity": 2}, {"item": "shirts", "quantity": 2}) is False
    assert sale_edit_can_reduce_stock({"item": "shirts", "quantity": 2}, {"item": "shirts", "quantity": 1}) is False
    assert sale_edit_can_reduce_stock({"item": "shirts", "quantity": 2}, {"item": "shoes", "quantity": 1}) is True

    # sale_return: decreasing qty or changing item can reduce stock
    assert (
        sale_edit_can_reduce_stock(
            {"item": "shirts", "quantity": 3},
            {"item": "shirts", "quantity": 1},
            event_type="sale_return",
        )
        is True
    )
    assert (
        sale_edit_can_reduce_stock(
            {"item": "shirts", "quantity": 3},
            {"item": "shirts", "quantity": 3},
            event_type="sale_return",
        )
        is False
    )
    assert (
        sale_edit_can_reduce_stock(
            {"item": "shirts", "quantity": 3},
            {"item": "shirts", "quantity": 5},
            event_type="sale_return",
        )
        is False
    )
    assert (
        sale_edit_can_reduce_stock(
            {"item": "shirts", "quantity": 3},
            {"item": "shoes", "quantity": 5},
            event_type="sale_return",
        )
        is True
    )


# ---------------------------------------------------------------------------
# Case 2: Prices with decimals or missing currency symbols
# ---------------------------------------------------------------------------


def test_decimal_prices_and_missing_currency_default_etb_across_all_money_events(client):
    sub = "b3_decimals"
    today = business_today().isoformat()

    events_to_create = [
        ("purchase", {"item": "coffee", "quantity": 10, "amount": 63.75, "date": today}),
        ("sale", {"item": "coffee", "quantity": 2, "amount": 150.50, "currency": "", "date": today}),
        ("sale_return", {"item": "coffee", "quantity": 1, "amount": 45.25, "currency": "   ", "date": today}),
        ("expense", {"description": "sugar", "amount": "19.95", "currency": None, "date": today}),
        (
            "customer_debt",
            {"customer": "Meron", "amount": 88.60, "direction": "owed_to_business", "date": today},
        ),
        ("debt_payment", {"customer": "Meron", "amount": 25.35, "currency": "", "date": today}),
    ]

    created_ids: dict[str, str] = {}
    for event_type, data in events_to_create:
        resp = _post_event(
            client,
            {
                "business_id": "ignored",
                "language": "en",
                "event_type": event_type,
                "data": data,
            },
            sub=sub,
        )
        assert resp.status_code == 201, f"{event_type}: {resp.text}"
        body = resp.json()
        assert body["event"]["data"]["currency"] == "ETB"
        created_ids[event_type] = body["event"]["id"]

    # Verify exact decimal values stored
    # PATCH each event with new decimal amounts and omitted/blank currency -> preserves decimals & defaults ETB
    patch_cases = [
        ("purchase", {"item": "coffee", "quantity": 10, "amount": 63.75, "date": today}, 63.75),
        ("sale", {"item": "coffee", "quantity": 2, "amount": 150.50, "date": today}, 150.5),
        ("sale_return", {"item": "coffee", "quantity": 1, "amount": 45.25, "currency": "", "date": today}, 45.25),
        ("expense", {"description": "sugar", "amount": 20.15, "currency": "  ", "date": today}, 20.15),
        (
            "customer_debt",
            {"customer": "Meron", "amount": 88.60, "direction": "owed_to_business", "currency": None, "date": today},
            88.6,
        ),
        ("debt_payment", {"customer": "Meron", "amount": 25.35, "date": today}, 25.35),
    ]
    for event_type, data, expected_amt in patch_cases:
        patched = _patch_event(client, created_ids[event_type], data, sub=sub)
        assert patched.status_code == 200, f"PATCH {event_type}: {patched.text}"
        p_data = patched.json()["event"]["data"]
        assert p_data["amount"] == expected_amt
        assert p_data["currency"] == "ETB"

    # Dashboard preserves decimal accuracy and ETB
    dash = _get_dashboard(client, sub=sub).json()
    assert dash["sales_today"]["amount"] == 105.25  # 150.50 - 45.25
    assert dash["sales_today"]["currency"] == "ETB"
    assert dash["expenses_today"]["amount"] == 20.15
    assert dash["expenses_today"]["currency"] == "ETB"
    assert dash["customer_debt"]["total"] == 63.25  # 88.60 - 25.35
    assert dash["customer_debt"]["currency"] == "ETB"
    for item in dash["recent_activity"]:
        assert item["currency"] == "ETB"

    # Queries preserve decimal accuracy and ETB
    q_sales = _post_query(client, "How much did I sell today?", sub=sub).json()
    assert q_sales["result"]["amount"] == 105.25
    assert q_sales["result"]["currency"] == "ETB"

    q_purchases = _post_query(client, "What were my purchases today?", sub=sub).json()
    assert q_purchases["result"]["amount"] == 63.75
    assert q_purchases["result"]["currency"] == "ETB"

    q_expenses = _post_query(client, "How much did I spend today?", sub=sub).json()
    assert q_expenses["result"]["amount"] == 20.15
    assert q_expenses["result"]["currency"] == "ETB"

    q_profit = _post_query(client, "What is my profit today?", sub=sub).json()
    assert q_profit["result"]["amount"] == 85.1  # 105.25 - 20.15
    assert q_profit["result"]["currency"] == "ETB"

    q_debt = _post_query(client, "How much does Meron owe?", sub=sub).json()
    assert q_debt["result"]["amount"] == 63.25
    assert q_debt["result"]["currency"] == "ETB"


# ---------------------------------------------------------------------------
# Case 3: Zero-quantity asks (POST and PATCH for all quantity-bearing types)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("event_type", ["sale", "purchase", "sale_return"])
@pytest.mark.parametrize("bad_qty", [0, 0.0, "0", -1, -0.5])
def test_zero_or_negative_quantity_rejected_on_post_and_patch(client, event_type, bad_qty):
    sub = f"b3_zero_{event_type}"
    today = business_today().isoformat()

    # POST with quantity <= 0 -> 400 VALIDATION_ERROR
    post_bad = _post_event(
        client,
        {
            "business_id": "ignored",
            "language": "en",
            "event_type": event_type,
            "data": {"item": "soap", "quantity": bad_qty, "amount": 50, "currency": "ETB", "date": today},
        },
        sub=sub,
    )
    assert post_bad.status_code == 400
    assert post_bad.json()["error"]["code"] == "VALIDATION_ERROR"
    assert post_bad.json()["error"]["message"] == "Quantity must be greater than zero."

    # Create a valid event, then PATCH it to quantity <= 0 -> 400 VALIDATION_ERROR
    valid = _post_event(
        client,
        {
            "business_id": "ignored",
            "language": "en",
            "event_type": event_type,
            "data": {"item": "soap", "quantity": 2, "amount": 100, "currency": "ETB", "date": today},
        },
        sub=sub,
    )
    assert valid.status_code == 201
    event_id = valid.json()["event"]["id"]

    patch_bad = _patch_event(
        client,
        event_id,
        {"item": "soap", "quantity": bad_qty, "amount": 100, "currency": "ETB", "date": today},
        sub=sub,
    )
    assert patch_bad.status_code == 400
    assert patch_bad.json()["error"]["code"] == "VALIDATION_ERROR"
    assert patch_bad.json()["error"]["message"] == "Quantity must be greater than zero."


@pytest.mark.parametrize("zero_qty", [0, 0.0, "0"])
def test_inventory_adjustment_zero_quantity_rejected_on_post_and_patch(client, zero_qty):
    sub = "b3_zero_inv_adj"
    today = business_today().isoformat()

    post_bad = _post_event(
        client,
        {
            "business_id": "ignored",
            "language": "en",
            "event_type": "inventory_adjustment",
            "data": {"item": "soap", "quantity": zero_qty, "reason": "recount", "date": today},
        },
        sub=sub,
    )
    assert post_bad.status_code == 400
    assert post_bad.json()["error"]["code"] == "VALIDATION_ERROR"
    assert post_bad.json()["error"]["message"] == "Quantity must not be zero."

    # Valid negative adjustment succeeds
    valid = _post_event(
        client,
        {
            "business_id": "ignored",
            "language": "en",
            "event_type": "inventory_adjustment",
            "data": {"item": "soap", "quantity": -2, "reason": "damaged", "date": today},
        },
        sub=sub,
    )
    assert valid.status_code == 201
    event_id = valid.json()["event"]["id"]

    patch_bad = _patch_event(
        client,
        event_id,
        {"item": "soap", "quantity": zero_qty, "reason": "recount", "date": today},
        sub=sub,
    )
    assert patch_bad.status_code == 400
    assert patch_bad.json()["error"]["code"] == "VALIDATION_ERROR"
    assert patch_bad.json()["error"]["message"] == "Quantity must not be zero."


# ---------------------------------------------------------------------------
# Case 4: Midnight boundary (Africa/Addis_Ababa UTC+3: 22:30 UTC == 01:30 next day)
# ---------------------------------------------------------------------------


def test_midnight_utc_plus_3_boundary_events_list_dashboard_and_query(
    client, session_factory, monkeypatch
):
    _freeze_addis(monkeypatch, MIDNIGHT_BOUNDARY_UTC)
    assert business_today().isoformat() == "2026-10-08"

    sub = "b3_midnight"
    biz_id = f"biz_{sub}"

    # 1. Event created via POST without date gets Addis date 2026-10-08
    posted = _post_event(
        client,
        {
            "business_id": "ignored",
            "language": "en",
            "event_type": "sale",
            "data": {"item": "tea", "quantity": 1, "amount": 100},
        },
        sub=sub,
    )
    assert posted.status_code == 201
    assert posted.json()["event"]["data"]["date"] == "2026-10-08"

    # 2. Seed legacy/dateless events with created_at at 2026-10-07 22:30 UTC (both naive & aware)
    #    In Africa/Addis_Ababa this is 2026-10-08 01:30 — MUST count as 2026-10-08, NOT 2026-10-07!
    db = session_factory()
    try:
        db.add_all(
            [
                Event(
                    id="evt_midnight_naive_sale",
                    business_id=biz_id,
                    event_type="sale",
                    language="en",
                    data={"item": "coffee", "quantity": 2, "amount": 250.5, "currency": "ETB"},
                    created_at=MIDNIGHT_BOUNDARY_NAIVE_UTC,
                ),
                Event(
                    id="evt_midnight_aware_return",
                    business_id=biz_id,
                    event_type="sale_return",
                    language="en",
                    data={"item": "coffee", "quantity": 1, "amount": 50.25, "currency": "ETB", "date": "  "},
                    created_at=MIDNIGHT_BOUNDARY_UTC,
                ),
                Event(
                    id="evt_midnight_naive_expense",
                    business_id=biz_id,
                    event_type="expense",
                    language="en",
                    data={"description": "night transport", "amount": 40.0, "currency": "ETB"},
                    created_at=MIDNIGHT_BOUNDARY_NAIVE_UTC,
                ),
            ]
        )
        db.commit()
    finally:
        db.close()

    # 3. GET /api/v1/events date filtering classifies all 4 events on 2026-10-08, none on 2026-10-07
    oct8_list = client.get(
        "/api/v1/events",
        params={"start": "2026-10-08", "end": "2026-10-08"},
        headers=auth_headers(sub),
    )
    assert oct8_list.status_code == 200
    oct8_ids = {item["id"] for item in oct8_list.json()["items"]}
    assert oct8_list.json()["total"] == 4
    assert "evt_midnight_naive_sale" in oct8_ids
    assert "evt_midnight_aware_return" in oct8_ids
    assert "evt_midnight_naive_expense" in oct8_ids

    oct7_list = client.get(
        "/api/v1/events",
        params={"start": "2026-10-07", "end": "2026-10-07"},
        headers=auth_headers(sub),
    )
    assert oct7_list.status_code == 200
    assert oct7_list.json()["total"] == 0

    # 4. Dashboard counts all midnight UTC+3 events on 2026-10-08 (today)
    dash = _get_dashboard(client, sub=sub).json()
    # Sales: 100 + 250.50 - 50.25 return = 300.25
    assert dash["sales_today"]["amount"] == 300.25
    assert dash["sales_today"]["count"] == 2
    assert dash["expenses_today"]["amount"] == 40
    assert dash["expenses_today"]["count"] == 1

    # 5. Query counts all midnight UTC+3 events on today (2026-10-08), and 0 on yesterday (2026-10-07)
    q_today = _post_query(client, "How much did I sell today?", sub=sub).json()
    assert q_today["result"]["amount"] == 300.25
    assert q_today["result"]["period"] == {"start": "2026-10-08", "end": "2026-10-08"}

    q_yesterday = _post_query(client, "How much did I sell yesterday?", sub=sub).json()
    assert q_yesterday["result"]["amount"] == 0
    assert q_yesterday["result"]["period"] == {"start": "2026-10-07", "end": "2026-10-07"}

    q_profit = _post_query(client, "What is my profit today?", sub=sub).json()
    assert q_profit["result"]["amount"] == 260.25  # 300.25 - 40.00
    assert q_profit["result"]["period"] == {"start": "2026-10-08", "end": "2026-10-08"}

    q_top_exp = _post_query(client, "What were my biggest expenses today?", sub=sub).json()
    assert len(q_top_exp["result"]["expenses"]) == 1
    assert q_top_exp["result"]["expenses"][0]["description"] == "night transport"
    assert q_top_exp["result"]["expenses"][0]["date"] == "2026-10-08"


def test_legacy_analytics_and_sale_service_use_addis_business_clock(monkeypatch):
    _freeze_addis(monkeypatch, MIDNIGHT_BOUNDARY_UTC)

    # analytics_service.execute_deterministic_query
    mock_db = MagicMock()
    mock_result = MagicMock()
    mock_result.scalar.return_value = 500.0
    mock_db.execute = AsyncMock(return_value=mock_result)

    analytics_out = asyncio.run(
        execute_deterministic_query(mock_db, "biz_legacy", "How much did I sell today?")
    )
    assert analytics_out["result"]["period"] == {"start": "2026-10-08", "end": "2026-10-08"}

    # sale_service.process_sale_event
    mock_sale_db = MagicMock()
    mock_inv_res = MagicMock()
    mock_inv_res.scalar_one_or_none.return_value = None
    mock_sale_db.execute = AsyncMock(return_value=mock_inv_res)
    mock_sale_db.flush = AsyncMock()
    added_objects = []
    mock_sale_db.add.side_effect = added_objects.append

    sale_out = asyncio.run(
        process_sale_event(
            mock_sale_db,
            "biz_legacy",
            "en",
            {"item": "tea", "quantity": 1, "amount": 50},
        )
    )
    assert sale_out["data"]["date"] == "2026-10-08"
    assert len(added_objects) == 1
    assert added_objects[0].event_date.astimezone(BUSINESS_ZONE).date().isoformat() == "2026-10-08"
