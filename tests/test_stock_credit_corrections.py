from __future__ import annotations

from sqlalchemy import func, select

from app.business_time import business_today
from app.models import Event
from tests.conftest import auth_headers


def post_event(
    client,
    payload,
    *,
    sub: str = "credit_user",
    params: dict | None = None,
    headers: dict[str, str] | None = None,
):
    req_headers = headers if headers is not None else auth_headers(sub)
    return client.post("/api/v1/events", json=payload, params=params, headers=req_headers)


def patch_event(
    client,
    event_id: str,
    data: dict,
    *,
    sub: str = "credit_user",
    params: dict | None = None,
):
    return client.patch(
        f"/api/v1/events/{event_id}",
        json={"data": data},
        params=params,
        headers=auth_headers(sub),
    )


def post_query(client, query: str, *, sub: str = "credit_user"):
    return client.post(
        "/api/v1/query",
        json={"business_id": "ignored", "language": "en", "query": query},
        headers=auth_headers(sub),
    )


def get_dashboard(client, *, sub: str = "credit_user"):
    return client.get("/api/v1/dashboard", headers=auth_headers(sub))


def event_count(session_factory) -> int:
    db = session_factory()
    try:
        return db.scalar(select(func.count()).select_from(Event)) or 0
    finally:
        db.close()


def load_event(session_factory, event_id: str) -> Event | None:
    db = session_factory()
    try:
        return db.get(Event, event_id)
    finally:
        db.close()


# ---------------------------------------------------------------------------
# Section A: Sale paid_amount (credit & partial-payment sales)
# ---------------------------------------------------------------------------


def test_sale_paid_amount_full_credit_partial_full_and_null(client, session_factory):
    sub = "sale_credit_shop"
    today = business_today().isoformat()

    # Purchase stock first so we also confirm stock decreases normally
    assert (
        post_event(
            client,
            {
                "business_id": "ignored",
                "language": "en",
                "event_type": "purchase",
                "data": {"item": "shirts", "quantity": 10, "amount": 3000, "currency": "ETB", "date": today},
            },
            sub=sub,
        ).status_code
        == 201
    )

    # 1. Partial payment: 2 shirts for 1000, paid 600, customer Abebe -> owes 400
    partial = post_event(
        client,
        {
            "business_id": "ignored",
            "language": "en",
            "event_type": "sale",
            "data": {
                "item": "shirts",
                "quantity": 2,
                "amount": 1000,
                "paid_amount": 600,
                "currency": "ETB",
                "customer": "Abebe",
                "date": today,
            },
        },
        sub=sub,
    )
    assert partial.status_code == 201
    p_body = partial.json()
    assert p_body["event"]["data"]["paid_amount"] == 600
    assert p_body["event"]["data"]["customer"] == "Abebe"
    assert (
        p_body["message"]
        == "Sale recorded successfully: 2 shirts for 1000 ETB. Abebe owes 400 ETB."
    )

    # 2. Full credit: paid_amount = 0, customer Hana -> owes 1500
    full_credit = post_event(
        client,
        {
            "business_id": "ignored",
            "language": "en",
            "event_type": "sale",
            "data": {
                "item": "shirts",
                "quantity": 3,
                "amount": 1500,
                "paid_amount": 0,
                "currency": "ETB",
                "customer": "Hana",
                "date": today,
            },
        },
        sub=sub,
    )
    assert full_credit.status_code == 201
    fc_body = full_credit.json()
    assert fc_body["event"]["data"]["paid_amount"] == 0
    assert (
        fc_body["message"]
        == "Sale recorded successfully: 3 shirts for 1500 ETB. Hana owes 1500 ETB."
    )

    # 3. Explicit full payment (paid_amount == amount) without customer -> no "owes"
    full_paid = post_event(
        client,
        {
            "business_id": "ignored",
            "language": "en",
            "event_type": "sale",
            "data": {
                "item": "shirts",
                "quantity": 1,
                "amount": 500,
                "paid_amount": 500,
                "currency": "ETB",
                "date": today,
            },
        },
        sub=sub,
    )
    assert full_paid.status_code == 201
    assert full_paid.json()["event"]["data"]["paid_amount"] == 500
    assert full_paid.json()["message"] == "Sale recorded successfully: 1 shirts for 500 ETB."

    # 4. paid_amount = None without customer -> treated as fully paid
    null_paid = post_event(
        client,
        {
            "business_id": "ignored",
            "language": "en",
            "event_type": "sale",
            "data": {
                "item": "shirts",
                "quantity": 1,
                "amount": 500,
                "paid_amount": None,
                "currency": "ETB",
                "date": today,
            },
        },
        sub=sub,
    )
    assert null_paid.status_code == 201
    assert null_paid.json()["event"]["data"]["paid_amount"] is None
    assert "owes" not in null_paid.json()["message"]

    # Stock decreased by 2 + 3 + 1 + 1 = 7 -> 3 shirts left
    stock_q = post_query(client, "How many shirts do I have left?", sub=sub).json()
    assert stock_q["result"]["quantity"] == 3

    # Sales totals count FULL sale amounts: 1000 + 1500 + 500 + 500 = 3500
    sales_q = post_query(client, "How much did I sell today?", sub=sub).json()
    assert sales_q["result"]["amount"] == 3500
    dash = get_dashboard(client, sub=sub).json()
    assert dash["sales_today"]["amount"] == 3500
    assert dash["sales_today"]["count"] == 4


def test_sale_paid_amount_invalid_values_and_missing_customer_clarification(
    client, session_factory
):
    sub = "sale_paid_val_shop"
    today = business_today().isoformat()

    # Invalid paid_amount values -> 400 VALIDATION_ERROR
    for bad_paid in (-1, -0.01, 1001, 1000.01, True, False, "abc", "NaN", "Infinity"):
        resp = post_event(
            client,
            {
                "business_id": "ignored",
                "language": "en",
                "event_type": "sale",
                "data": {
                    "item": "shirts",
                    "quantity": 2,
                    "amount": 1000,
                    "paid_amount": bad_paid,
                    "customer": "Abebe",
                    "currency": "ETB",
                    "date": today,
                },
            },
            sub=sub,
        )
        assert resp.status_code == 400, f"expected 400 for paid_amount={bad_paid!r}"
        assert resp.json()["error"]["code"] == "VALIDATION_ERROR"

    # Unpaid > 0 without customer -> 400 needs_clarification
    for customer_val in (None, "", "   "):
        data = {
            "item": "shirts",
            "quantity": 2,
            "amount": 1000,
            "paid_amount": 600,
            "currency": "ETB",
            "date": today,
        }
        if customer_val is not None:
            data["customer"] = customer_val
        resp = post_event(
            client,
            {
                "business_id": "ignored",
                "language": "en",
                "event_type": "sale",
                "data": data,
            },
            sub=sub,
        )
        assert resp.status_code == 400
        body = resp.json()
        assert body["success"] is False
        assert body["status"] == "needs_clarification"
        assert body["missing_fields"] == ["customer"]
        assert body["message"] == "Who owes the remaining 400 ETB?"

    # Full credit (paid_amount = 0) without customer -> asks for full amount
    full_credit_no_cust = post_event(
        client,
        {
            "business_id": "ignored",
            "language": "en",
            "event_type": "sale",
            "data": {
                "item": "shirts",
                "quantity": 2,
                "amount": 1000,
                "paid_amount": 0,
                "currency": "ETB",
                "date": today,
            },
        },
        sub=sub,
    )
    assert full_credit_no_cust.status_code == 400
    assert full_credit_no_cust.json()["status"] == "needs_clarification"
    assert full_credit_no_cust.json()["missing_fields"] == ["customer"]
    assert full_credit_no_cust.json()["message"] == "Who owes the remaining 1000 ETB?"

    assert event_count(session_factory) == 0


def test_patch_sale_paid_amount_updates_message_and_recalculates_debt(client):
    sub = "patch_credit_sale_shop"
    today = business_today().isoformat()

    created = post_event(
        client,
        {
            "business_id": "ignored",
            "language": "en",
            "event_type": "sale",
            "data": {
                "item": "shirts",
                "quantity": 2,
                "amount": 1000,
                "paid_amount": 600,
                "customer": "Abebe",
                "currency": "ETB",
                "date": today,
            },
        },
        sub=sub,
    )
    assert created.status_code == 201
    sale_id = created.json()["event"]["id"]
    assert post_query(client, "How much does Abebe owe me?", sub=sub).json()["result"]["amount"] == 400

    # Edit paid_amount 600 -> 800 => Abebe owes 200
    patched = patch_event(
        client,
        sale_id,
        {
            "item": "shirts",
            "quantity": 2,
            "amount": 1000,
            "paid_amount": 800,
            "customer": "Abebe",
            "currency": "ETB",
            "date": today,
        },
        sub=sub,
    )
    assert patched.status_code == 200
    assert patched.json()["message"] == "Sale updated: 2 shirts for 1000 ETB. Abebe owes 200 ETB."
    assert post_query(client, "How much does Abebe owe me?", sub=sub).json()["result"]["amount"] == 200
    assert get_dashboard(client, sub=sub).json()["customer_debt"]["total"] == 200

    # Invalid PATCH removing customer while unpaid > 0 -> needs_clarification
    bad_patch = patch_event(
        client,
        sale_id,
        {
            "item": "shirts",
            "quantity": 2,
            "amount": 1000,
            "paid_amount": 800,
            "currency": "ETB",
            "date": today,
        },
        sub=sub,
    )
    assert bad_patch.status_code == 400
    assert bad_patch.json()["status"] == "needs_clarification"
    assert bad_patch.json()["missing_fields"] == ["customer"]

    # Invalid PATCH paid_amount > amount -> 400 VALIDATION_ERROR
    over_paid = patch_event(
        client,
        sale_id,
        {
            "item": "shirts",
            "quantity": 2,
            "amount": 1000,
            "paid_amount": 1200,
            "customer": "Abebe",
            "currency": "ETB",
            "date": today,
        },
        sub=sub,
    )
    assert over_paid.status_code == 400
    assert over_paid.json()["error"]["code"] == "VALIDATION_ERROR"


# ---------------------------------------------------------------------------
# Section B & C: debt_payment CRUD & unified customer debt balances
# ---------------------------------------------------------------------------


def test_debt_payment_create_list_edit_delete_validation_and_activity(client, session_factory):
    sub = "debt_payment_crud_shop"
    today = business_today().isoformat()

    # Validation errors & clarification
    missing_cust = post_event(
        client,
        {
            "business_id": "ignored",
            "language": "en",
            "event_type": "debt_payment",
            "data": {"amount": 400},
        },
        sub=sub,
    )
    assert missing_cust.status_code == 400
    assert missing_cust.json()["status"] == "needs_clarification"
    assert missing_cust.json()["missing_fields"] == ["customer"]

    missing_amt = post_event(
        client,
        {
            "business_id": "ignored",
            "language": "en",
            "event_type": "debt_payment",
            "data": {"customer": "Abebe"},
        },
        sub=sub,
    )
    assert missing_amt.status_code == 400
    assert missing_amt.json()["status"] == "needs_clarification"
    assert missing_amt.json()["missing_fields"] == ["amount"]

    for bad_amt in (0, -100, True, "NaN"):
        bad = post_event(
            client,
            {
                "business_id": "ignored",
                "language": "en",
                "event_type": "debt_payment",
                "data": {"customer": "Abebe", "amount": bad_amt},
            },
            sub=sub,
        )
        assert bad.status_code == 400
        assert bad.json()["error"]["code"] == "VALIDATION_ERROR"

    # Seed credit sale where Abebe owes 1000
    assert (
        post_event(
            client,
            {
                "business_id": "ignored",
                "language": "en",
                "event_type": "sale",
                "data": {
                    "item": "shirts",
                    "quantity": 2,
                    "amount": 1000,
                    "paid_amount": 0,
                    "customer": "Abebe",
                    "currency": "ETB",
                    "date": today,
                },
            },
            sub=sub,
        ).status_code
        == 201
    )

    # Create debt_payment of 400 (default currency ETB)
    created = post_event(
        client,
        {
            "business_id": "ignored",
            "language": "en",
            "event_type": "debt_payment",
            "data": {"customer": "Abebe", "amount": 400, "note": "for shirts", "date": today},
        },
        sub=sub,
    )
    assert created.status_code == 201
    c_body = created.json()
    assert c_body["event"]["event_type"] == "debt_payment"
    assert c_body["event"]["data"]["customer"] == "Abebe"
    assert c_body["event"]["data"]["amount"] == 400
    assert c_body["event"]["data"]["currency"] == "ETB"
    assert c_body["event"]["data"]["note"] == "for shirts"
    assert c_body["message"] == "Debt payment recorded: Abebe paid 400 ETB."
    dp_id = c_body["event"]["id"]

    # Listed via GET /api/v1/events?types=debt_payment and GET /api/v1/events/{id}
    listed = client.get("/api/v1/events?types=debt_payment", headers=auth_headers(sub))
    assert listed.status_code == 200
    assert listed.json()["total"] == 1
    assert listed.json()["items"][0]["id"] == dp_id
    got = client.get(f"/api/v1/events/{dp_id}", headers=auth_headers(sub))
    assert got.status_code == 200
    assert got.json()["event"]["event_type"] == "debt_payment"

    # Balance is 1000 - 400 = 600 on dashboard & query; recent_activity shows debt payment
    dash = get_dashboard(client, sub=sub).json()
    assert dash["customer_debt"]["total"] == 600
    assert dash["sales_today"]["amount"] == 1000
    assert dash["expenses_today"]["amount"] == 0
    assert dash["recent_activity"][0]["type"] == "debt_payment"
    assert "Debt payment: Abebe paid" in dash["recent_activity"][0]["description"]
    assert dash["recent_activity"][0]["amount"] == 400
    assert dash["recent_activity"][0]["currency"] == "ETB"
    assert post_query(client, "How much does Abebe owe me?", sub=sub).json()["result"]["amount"] == 600

    # Edit debt_payment 400 -> 700 -> balance drops to 300
    patched = patch_event(
        client,
        dp_id,
        {"customer": "Abebe", "amount": 700, "currency": "ETB", "date": today},
        sub=sub,
    )
    assert patched.status_code == 200
    assert patched.json()["message"] == "Debt payment updated: Abebe paid 700 ETB."
    assert get_dashboard(client, sub=sub).json()["customer_debt"]["total"] == 300
    assert post_query(client, "How much does Abebe owe me?", sub=sub).json()["result"]["amount"] == 300
    assert get_dashboard(client, sub=sub).json()["recent_activity"][0]["description"] == "Debt payment: Abebe paid"

    # Soft-delete debt_payment -> balance goes back to 1000
    deleted = client.delete(f"/api/v1/events/{dp_id}", headers=auth_headers(sub))
    assert deleted.status_code == 200
    assert get_dashboard(client, sub=sub).json()["customer_debt"]["total"] == 1000
    assert post_query(client, "How much does Abebe owe me?", sub=sub).json()["result"]["amount"] == 1000


def test_combined_customer_debt_balances_overpayment_and_soft_deletes(client):
    sub = "combined_debt_shop"
    today = business_today().isoformat()

    # Abebe:
    # +300 customer_debt owed_to_business
    # -50 customer_debt owed_by_business
    # +400 sale unpaid (1000 - 600)
    # +0 cash sale (500, no paid_amount)
    # -200 debt_payment ("abebe" lowercase -> normalized match)
    # Net for Abebe = 450 ETB
    d_owe = post_event(
        client,
        {
            "business_id": "ignored",
            "language": "en",
            "event_type": "customer_debt",
            "data": {
                "customer": "Abebe",
                "amount": 300,
                "currency": "ETB",
                "direction": "owed_to_business",
                "date": today,
            },
        },
        sub=sub,
    )
    assert d_owe.status_code == 201
    d_owe_id = d_owe.json()["event"]["id"]

    assert (
        post_event(
            client,
            {
                "business_id": "ignored",
                "language": "en",
                "event_type": "customer_debt",
                "data": {
                    "customer": "Abebe",
                    "amount": 50,
                    "currency": "ETB",
                    "direction": "owed_by_business",
                    "date": today,
                },
            },
            sub=sub,
        ).status_code
        == 201
    )

    credit_sale = post_event(
        client,
        {
            "business_id": "ignored",
            "language": "en",
            "event_type": "sale",
            "data": {
                "item": "shirts",
                "quantity": 2,
                "amount": 1000,
                "paid_amount": 600,
                "customer": "Abebe",
                "currency": "ETB",
                "date": today,
            },
        },
        sub=sub,
    )
    assert credit_sale.status_code == 201
    credit_sale_id = credit_sale.json()["event"]["id"]

    # Fully paid sale in USD for Abebe must NOT pollute Abebe's ETB debt currencies
    assert (
        post_event(
            client,
            {
                "business_id": "ignored",
                "language": "en",
                "event_type": "sale",
                "data": {
                    "item": "coffee",
                    "quantity": 1,
                    "amount": 50,
                    "customer": "Abebe",
                    "currency": "USD",
                    "date": today,
                },
            },
            sub=sub,
        ).status_code
        == 201
    )

    dp = post_event(
        client,
        {
            "business_id": "ignored",
            "language": "en",
            "event_type": "debt_payment",
            "data": {"customer": "  abebe  ", "amount": 200, "currency": "ETB", "date": today},
        },
        sub=sub,
    )
    assert dp.status_code == 201

    # Hana: owes 500 via credit sale, then overpays 650 -> net -150 (allowed, hidden from positive lists)
    assert (
        post_event(
            client,
            {
                "business_id": "ignored",
                "language": "en",
                "event_type": "sale",
                "data": {
                    "item": "scarf",
                    "quantity": 1,
                    "amount": 500,
                    "paid_amount": 0,
                    "customer": "Hana",
                    "currency": "ETB",
                    "date": today,
                },
            },
            sub=sub,
        ).status_code
        == 201
    )
    overpay = post_event(
        client,
        {
            "business_id": "ignored",
            "language": "en",
            "event_type": "debt_payment",
            "data": {"customer": "Hana", "amount": 650, "currency": "ETB", "date": today},
        },
        sub=sub,
    )
    assert overpay.status_code == 201

    # Dashboard: only positive balances (Abebe 450; Hana excluded)
    dash = get_dashboard(client, sub=sub).json()
    assert dash["customer_debt"]["total"] == 450
    assert dash["customer_debt"]["currency"] == "ETB"
    assert len(dash["customer_debt"]["customers"]) == 1
    assert dash["customer_debt"]["customers"][0]["amount"] == 450

    # Query: named customer & "Who owes me?"
    q_abebe = post_query(client, "How much does Abebe owe me?", sub=sub).json()
    assert q_abebe["result"]["amount"] == 450
    assert q_abebe["result"]["currency"] == "ETB"
    assert q_abebe["result"]["direction"] == "owed_to_business"

    q_hana = post_query(client, "How much does Hana owe me?", sub=sub).json()
    assert q_hana["result"]["amount"] == -150
    assert q_hana["result"]["direction"] == "owed_by_business"
    assert "You owe Hana 150 ETB" in q_hana["message"]

    q_who = post_query(client, "Who owes me?", sub=sub).json()
    assert q_who["result"]["total"] == 450
    assert len(q_who["result"]["customers"]) == 1
    assert q_who["result"]["customers"][0]["amount"] == 450

    # Soft-delete credit sale (-400) -> Abebe balance becomes 50
    assert client.delete(f"/api/v1/events/{credit_sale_id}", headers=auth_headers(sub)).status_code == 200
    assert get_dashboard(client, sub=sub).json()["customer_debt"]["total"] == 50
    assert post_query(client, "How much does Abebe owe me?", sub=sub).json()["result"]["amount"] == 50

    # Soft-delete customer_debt (+300 removed) -> Abebe balance becomes -250 -> hidden from dashboard
    assert client.delete(f"/api/v1/events/{d_owe_id}", headers=auth_headers(sub)).status_code == 200
    assert get_dashboard(client, sub=sub).json()["customer_debt"]["total"] == 0
    assert get_dashboard(client, sub=sub).json()["customer_debt"]["customers"] == []
    assert post_query(client, "Who owes me?", sub=sub).json()["result"]["total"] == 0
    assert post_query(client, "How much does Abebe owe me?", sub=sub).json()["result"]["amount"] == -250


# ---------------------------------------------------------------------------
# Section D: Stock guard (overselling)
# ---------------------------------------------------------------------------


def test_stock_guard_post_within_exact_over_allow_oversell_and_untracked(
    client, session_factory
):
    sub = "stock_guard_shop"
    today = business_today().isoformat()

    # 1. Untracked item (no purchase or adjustment) is never blocked, even repeatedly
    for qty in (5, 10):
        resp = post_event(
            client,
            {
                "business_id": "ignored",
                "language": "en",
                "event_type": "sale",
                "data": {"item": "untracked_hat", "quantity": qty, "amount": 500, "date": today},
            },
            sub=sub,
        )
        assert resp.status_code == 201

    # 2. Purchase 5 Shirts (with unit="pcs") -> tracked
    p_resp = post_event(
        client,
        {
            "business_id": "ignored",
            "language": "en",
            "event_type": "purchase",
            "data": {"item": "Shirts", "quantity": 5, "amount": 2500, "unit": "pcs", "date": today},
        },
        sub=sub,
    )
    assert p_resp.status_code == 201

    # Within stock OK (sell 3 "shirt" — singular matches plural "Shirts") -> 2 left
    s1 = post_event(
        client,
        {
            "business_id": "ignored",
            "language": "en",
            "event_type": "sale",
            "data": {"item": "shirt", "quantity": 3, "amount": 1800, "date": today},
        },
        sub=sub,
    )
    assert s1.status_code == 201

    # Over stock -> HTTP 409 INSUFFICIENT_STOCK with exact details, nothing saved
    before_count = event_count(session_factory)
    over = post_event(
        client,
        {
            "business_id": "ignored",
            "language": "en",
            "event_type": "sale",
            "data": {"item": "shirts", "quantity": 4, "amount": 2400, "date": today},
        },
        sub=sub,
    )
    assert over.status_code == 409
    over_body = over.json()
    assert over_body == {
        "success": False,
        "error": {
            "code": "INSUFFICIENT_STOCK",
            "message": "Only 2 Shirts in stock, but this sale is for 4.",
            "details": {
                "item": "Shirts",
                "available": 2,
                "requested": 4,
                "unit": "pcs",
            },
        },
    }
    assert event_count(session_factory) == before_count

    # Exact stock OK (sell remaining 2) -> 0 left
    exact = post_event(
        client,
        {
            "business_id": "ignored",
            "language": "en",
            "event_type": "sale",
            "data": {"item": "Shirts", "quantity": 2, "amount": 1200, "date": today},
        },
        sub=sub,
    )
    assert exact.status_code == 201

    # Now available is 0 -> selling 1 is blocked with 409
    zero_block = post_event(
        client,
        {
            "business_id": "ignored",
            "language": "en",
            "event_type": "sale",
            "data": {"item": "Shirts", "quantity": 1, "amount": 600, "date": today},
        },
        sub=sub,
    )
    assert zero_block.status_code == 409
    assert zero_block.json()["error"]["code"] == "INSUFFICIENT_STOCK"
    assert zero_block.json()["error"]["details"]["available"] == 0
    assert zero_block.json()["error"]["details"]["requested"] == 1

    # allow_oversell=true overrides and saves without storing allow_oversell in data
    override = post_event(
        client,
        {
            "business_id": "ignored",
            "language": "en",
            "event_type": "sale",
            "data": {"item": "Shirts", "quantity": 3, "amount": 1800, "date": today},
        },
        sub=sub,
        params={"allow_oversell": "true"},
    )
    assert override.status_code == 201
    assert "allow_oversell" not in override.json()["event"]["data"]
    stored = load_event(session_factory, override.json()["event"]["id"])
    assert stored is not None
    assert "allow_oversell" not in stored.data

    # Dashboard inventory matches (-3 Shirts)
    dash = get_dashboard(client, sub=sub).json()
    shirts_inv = [x for x in dash["inventory"]["all_items"] if x["item"] == "Shirts"]
    assert shirts_inv == [{"item": "Shirts", "quantity": -3, "unit": "pcs"}]

    # Soft-deleting the only purchase makes Shirts untracked again -> sale allowed without allow_oversell
    p_id = p_resp.json()["event"]["id"]
    assert client.delete(f"/api/v1/events/{p_id}", headers=auth_headers(sub)).status_code == 200
    after_del_sale = post_event(
        client,
        {
            "business_id": "ignored",
            "language": "en",
            "event_type": "sale",
            "data": {"item": "Shirts", "quantity": 5, "amount": 3000, "date": today},
        },
        sub=sub,
    )
    assert after_del_sale.status_code == 201


def test_stock_guard_adjustment_tracked_unit_null_and_other_event_types_unaffected(client):
    sub = "adj_tracked_shop"
    today = business_today().isoformat()

    # Item tracked via inventory_adjustment only (no unit specified -> unit null)
    adj = post_event(
        client,
        {
            "business_id": "ignored",
            "language": "en",
            "event_type": "inventory_adjustment",
            "data": {"item": "Jackets", "quantity": 4, "reason": "opening count", "date": today},
        },
        sub=sub,
    )
    assert adj.status_code == 201

    over = post_event(
        client,
        {
            "business_id": "ignored",
            "language": "en",
            "event_type": "sale",
            "data": {"item": "jacket", "quantity": 5, "amount": 5000, "date": today},
        },
        sub=sub,
    )
    assert over.status_code == 409
    assert over.json()["error"]["details"] == {
        "item": "Jackets",
        "available": 4,
        "requested": 5,
        "unit": None,
    }
    assert over.json()["error"]["message"] == "Only 4 Jackets in stock, but this sale is for 5."

    # Purchase, expense, customer_debt, debt_payment are never blocked by stock guard
    for event_type, data in (
        ("purchase", {"item": "Jackets", "quantity": 2, "amount": 1000, "date": today}),
        ("expense", {"description": "rent", "amount": 2000, "date": today}),
        (
            "customer_debt",
            {"customer": "Abebe", "amount": 500, "direction": "owed_to_business", "date": today},
        ),
        ("debt_payment", {"customer": "Abebe", "amount": 500, "date": today}),
    ):
        resp = post_event(
            client,
            {"business_id": "ignored", "language": "en", "event_type": event_type, "data": data},
            sub=sub,
        )
        assert resp.status_code == 201


def test_stock_guard_patch_excludes_self_and_supports_allow_oversell(client, session_factory):
    sub = "patch_stock_shop"
    today = business_today().isoformat()

    assert (
        post_event(
            client,
            {
                "business_id": "ignored",
                "language": "en",
                "event_type": "purchase",
                "data": {"item": "Shoes", "quantity": 10, "amount": 40000, "date": today},
            },
            sub=sub,
        ).status_code
        == 201
    )

    # First sale: 3 Shoes (7 left)
    assert (
        post_event(
            client,
            {
                "business_id": "ignored",
                "language": "en",
                "event_type": "sale",
                "data": {"item": "Shoes", "quantity": 3, "amount": 15000, "date": today},
            },
            sub=sub,
        ).status_code
        == 201
    )

    # Second sale: 4 Shoes (3 left)
    s2 = post_event(
        client,
        {
            "business_id": "ignored",
            "language": "en",
            "event_type": "sale",
            "data": {"item": "Shoes", "quantity": 4, "amount": 20000, "date": today},
        },
        sub=sub,
    )
    assert s2.status_code == 201
    s2_id = s2.json()["event"]["id"]

    # Available excluding s2 = 10 - 3 = 7.
    # PATCH s2 quantity 4 -> 7 (exact available excluding self) -> 200 OK
    ok_patch = patch_event(
        client,
        s2_id,
        {"item": "Shoes", "quantity": 7, "amount": 35000, "date": today},
        sub=sub,
    )
    assert ok_patch.status_code == 200
    assert post_query(client, "How many shoes do I have left?", sub=sub).json()["result"]["quantity"] == 0

    # PATCH s2 quantity 7 -> 8 (exceeds available 7 excluding self) -> 409, nothing changed
    bad_patch = patch_event(
        client,
        s2_id,
        {"item": "Shoes", "quantity": 8, "amount": 40000, "date": today},
        sub=sub,
    )
    assert bad_patch.status_code == 409
    assert bad_patch.json()["error"]["code"] == "INSUFFICIENT_STOCK"
    assert bad_patch.json()["error"]["details"] == {
        "item": "Shoes",
        "available": 7,
        "requested": 8,
        "unit": None,
    }
    assert bad_patch.json()["error"]["message"] == "Only 7 Shoes in stock, but this sale is for 8."
    assert load_event(session_factory, s2_id).data["quantity"] == 7

    # PATCH s2 quantity 7 -> 8 WITH allow_oversell=true -> 200 OK
    override_patch = patch_event(
        client,
        s2_id,
        {"item": "Shoes", "quantity": 8, "amount": 40000, "date": today},
        sub=sub,
        params={"allow_oversell": "true"},
    )
    assert override_patch.status_code == 200
    assert load_event(session_factory, s2_id).data["quantity"] == 8
    assert "allow_oversell" not in load_event(session_factory, s2_id).data


def test_stock_guard_patch_non_stock_edits_and_qty_decrease_allowed_when_oversold(
    client, session_factory
):
    sub = "patch_oversold_nonstock_shop"
    today = business_today().isoformat()

    assert (
        post_event(
            client,
            {
                "business_id": "ignored",
                "language": "en",
                "event_type": "purchase",
                "data": {"item": "Shirts", "quantity": 5, "amount": 2500, "unit": "pcs", "date": today},
            },
            sub=sub,
        ).status_code
        == 201
    )

    # First oversold sale: 7 Shirts -> stock becomes -2
    s1 = post_event(
        client,
        {
            "business_id": "ignored",
            "language": "en",
            "event_type": "sale",
            "data": {
                "item": "Shirts",
                "quantity": 7,
                "price": 500,
                "amount": 3500,
                "paid_amount": 2000,
                "customer": "Abebe",
                "note": "initial",
                "currency": "ETB",
                "date": today,
            },
        },
        sub=sub,
        params={"allow_oversell": "true"},
    )
    assert s1.status_code == 201
    s1_id = s1.json()["event"]["id"]

    # Second oversold sale: 2 Shirts -> stock becomes -4
    s2 = post_event(
        client,
        {
            "business_id": "ignored",
            "language": "en",
            "event_type": "sale",
            "data": {
                "item": "Shirts",
                "quantity": 2,
                "price": 500,
                "amount": 1000,
                "paid_amount": 500,
                "customer": "Hana",
                "currency": "ETB",
                "date": today,
            },
        },
        sub=sub,
        params={"allow_oversell": "true"},
    )
    assert s2.status_code == 201
    s2_id = s2.json()["event"]["id"]

    # Editing price, amount, paid_amount, customer, date, and note on an oversold sale succeeds without allow_oversell
    edit_meta = patch_event(
        client,
        s2_id,
        {
            "item": "Shirts",
            "quantity": 2,
            "price": 600,
            "amount": 1200,
            "paid_amount": 900,
            "customer": "Mekdes",
            "note": "corrected price and payment",
            "currency": "ETB",
            "date": "2026-09-10",
        },
        sub=sub,
    )
    assert edit_meta.status_code == 200
    saved_s2 = load_event(session_factory, s2_id)
    assert saved_s2 is not None
    assert saved_s2.data["price"] == 600
    assert saved_s2.data["amount"] == 1200
    assert saved_s2.data["paid_amount"] == 900
    assert saved_s2.data["customer"] == "Mekdes"
    assert saved_s2.data["note"] == "corrected price and payment"
    assert saved_s2.data["date"] == "2026-09-10"

    # Normalized-equivalent item name ("shirt" == "Shirts") with same quantity also succeeds
    edit_norm_same = patch_event(
        client,
        s2_id,
        {
            "item": "shirt",
            "quantity": 2,
            "price": 600,
            "amount": 1200,
            "paid_amount": 1200,
            "customer": "Mekdes",
            "currency": "ETB",
            "date": "2026-09-10",
        },
        sub=sub,
    )
    assert edit_norm_same.status_code == 200

    # Decreasing quantity on an oversold sale succeeds even though stock remains negative (-3)
    qty_down = patch_event(
        client,
        s1_id,
        {
            "item": "Shirts",
            "quantity": 6,
            "price": 500,
            "amount": 3000,
            "paid_amount": 2000,
            "customer": "Abebe",
            "currency": "ETB",
            "date": today,
        },
        sub=sub,
    )
    assert qty_down.status_code == 200
    assert load_event(session_factory, s1_id).data["quantity"] == 6

    # Increasing quantity on s2 (2 -> 3) triggers stock guard; available excluding s2 = 5 - 6 = -1
    qty_up = patch_event(
        client,
        s2_id,
        {
            "item": "Shirts",
            "quantity": 3,
            "price": 600,
            "amount": 1800,
            "paid_amount": 1800,
            "customer": "Mekdes",
            "currency": "ETB",
            "date": "2026-09-10",
        },
        sub=sub,
    )
    assert qty_up.status_code == 409
    assert qty_up.json() == {
        "success": False,
        "error": {
            "code": "INSUFFICIENT_STOCK",
            "message": "No Shirts left in stock, but this sale is for 3.",
            "details": {
                "item": "Shirts",
                "available": -1,
                "requested": 3,
                "unit": "pcs",
            },
        },
    }
    assert load_event(session_factory, s2_id).data["quantity"] == 2

    # Same quantity increase with allow_oversell=true succeeds
    qty_up_override = patch_event(
        client,
        s2_id,
        {
            "item": "Shirts",
            "quantity": 3,
            "price": 600,
            "amount": 1800,
            "paid_amount": 1800,
            "customer": "Mekdes",
            "currency": "ETB",
            "date": "2026-09-10",
        },
        sub=sub,
        params={"allow_oversell": "true"},
    )
    assert qty_up_override.status_code == 200
    assert load_event(session_factory, s2_id).data["quantity"] == 3
    assert "allow_oversell" not in load_event(session_factory, s2_id).data


def test_stock_guard_patch_item_change_checks_target_item_stock(client, session_factory):
    sub = "patch_item_change_shop"
    today = business_today().isoformat()

    assert (
        post_event(
            client,
            {
                "business_id": "ignored",
                "language": "en",
                "event_type": "purchase",
                "data": {"item": "Shirts", "quantity": 5, "amount": 2500, "date": today},
            },
            sub=sub,
        ).status_code
        == 201
    )
    assert (
        post_event(
            client,
            {
                "business_id": "ignored",
                "language": "en",
                "event_type": "purchase",
                "data": {"item": "Shoes", "quantity": 2, "amount": 8000, "unit": "pairs", "date": today},
            },
            sub=sub,
        ).status_code
        == 201
    )

    sale = post_event(
        client,
        {
            "business_id": "ignored",
            "language": "en",
            "event_type": "sale",
            "data": {"item": "Shirts", "quantity": 4, "amount": 2400, "date": today},
        },
        sub=sub,
    )
    assert sale.status_code == 201
    sale_id = sale.json()["event"]["id"]

    # Changing item to a tracked item with too little stock returns 409 even when quantity decreases (4 -> 3)
    item_change_blocked = patch_event(
        client,
        sale_id,
        {"item": "Shoes", "quantity": 3, "amount": 15000, "date": today},
        sub=sub,
    )
    assert item_change_blocked.status_code == 409
    assert item_change_blocked.json() == {
        "success": False,
        "error": {
            "code": "INSUFFICIENT_STOCK",
            "message": "Only 2 Shoes in stock, but this sale is for 3.",
            "details": {
                "item": "Shoes",
                "available": 2,
                "requested": 3,
                "unit": "pairs",
            },
        },
    }
    stored_after_reject = load_event(session_factory, sale_id)
    assert stored_after_reject is not None
    assert stored_after_reject.data["item"] == "Shirts"
    assert stored_after_reject.data["quantity"] == 4

    # Changing item to tracked Shoes with allow_oversell=true succeeds
    item_change_override = patch_event(
        client,
        sale_id,
        {"item": "Shoes", "quantity": 3, "amount": 15000, "date": today},
        sub=sub,
        params={"allow_oversell": "true"},
    )
    assert item_change_override.status_code == 200
    stored_after_override = load_event(session_factory, sale_id)
    assert stored_after_override is not None
    assert stored_after_override.data["item"] == "Shoes"
    assert stored_after_override.data["quantity"] == 3
    assert "allow_oversell" not in stored_after_override.data

    # Changing item to an untracked item succeeds without allow_oversell
    item_change_untracked = patch_event(
        client,
        sale_id,
        {"item": "Hats", "quantity": 10, "amount": 5000, "date": today},
        sub=sub,
    )
    assert item_change_untracked.status_code == 200
    assert load_event(session_factory, sale_id).data["item"] == "Hats"


def test_stock_guard_zero_and_negative_available_message_preserves_details(client):
    sub = "zero_neg_stock_msg_shop"
    today = business_today().isoformat()

    assert (
        post_event(
            client,
            {
                "business_id": "ignored",
                "language": "en",
                "event_type": "purchase",
                "data": {"item": "Shirts", "quantity": 3, "amount": 1500, "unit": "pcs", "date": today},
            },
            sub=sub,
        ).status_code
        == 201
    )

    # Sell all 3 -> available = 0
    assert (
        post_event(
            client,
            {
                "business_id": "ignored",
                "language": "en",
                "event_type": "sale",
                "data": {"item": "Shirts", "quantity": 3, "amount": 1800, "date": today},
            },
            sub=sub,
        ).status_code
        == 201
    )

    # available == 0 -> human message says "No Shirts left in stock, ..." and details.available == 0
    at_zero = post_event(
        client,
        {
            "business_id": "ignored",
            "language": "en",
            "event_type": "sale",
            "data": {"item": "Shirts", "quantity": 1, "amount": 600, "date": today},
        },
        sub=sub,
    )
    assert at_zero.status_code == 409
    assert at_zero.json() == {
        "success": False,
        "error": {
            "code": "INSUFFICIENT_STOCK",
            "message": "No Shirts left in stock, but this sale is for 1.",
            "details": {
                "item": "Shirts",
                "available": 0,
                "requested": 1,
                "unit": "pcs",
            },
        },
    }

    # Oversell 3 more -> available = -3
    assert (
        post_event(
            client,
            {
                "business_id": "ignored",
                "language": "en",
                "event_type": "sale",
                "data": {"item": "Shirts", "quantity": 3, "amount": 1800, "date": today},
            },
            sub=sub,
            params={"allow_oversell": "true"},
        ).status_code
        == 201
    )

    # available == -3 -> human message never says "Only -3 Shirts", details.available stays -3
    at_neg = post_event(
        client,
        {
            "business_id": "ignored",
            "language": "en",
            "event_type": "sale",
            "data": {"item": "Shirts", "quantity": 2, "amount": 1200, "date": today},
        },
        sub=sub,
    )
    assert at_neg.status_code == 409
    assert at_neg.json() == {
        "success": False,
        "error": {
            "code": "INSUFFICIENT_STOCK",
            "message": "No Shirts left in stock, but this sale is for 2.",
            "details": {
                "item": "Shirts",
                "available": -3,
                "requested": 2,
                "unit": "pcs",
            },
        },
    }


def test_stock_guard_idempotent_replay_returns_saved_event_without_409(client, session_factory):
    sub = "idem_stock_shop"
    today = business_today().isoformat()

    assert (
        post_event(
            client,
            {
                "business_id": "ignored",
                "language": "en",
                "event_type": "purchase",
                "data": {"item": "Shirts", "quantity": 5, "amount": 2000, "date": today},
            },
            sub=sub,
        ).status_code
        == 201
    )

    sale_payload = {
        "business_id": "ignored",
        "language": "en",
        "event_type": "sale",
        "data": {"item": "Shirts", "quantity": 5, "amount": 3000, "currency": "ETB", "date": today},
    }
    headers = {**auth_headers(sub), "Idempotency-Key": "sell-all-5-shirts"}

    first = post_event(client, sale_payload, headers=headers)
    assert first.status_code == 201
    # Stock is now 0; replaying the same Idempotency-Key must return the saved event, NOT 409
    replay = post_event(client, sale_payload, headers=headers)
    assert replay.status_code == 201
    assert replay.json() == first.json()
    assert event_count(session_factory) == 2

    # Oversell created with allow_oversell=true, then replayed without allow_oversell=true
    oversell_payload = {
        "business_id": "ignored",
        "language": "en",
        "event_type": "sale",
        "data": {"item": "Shirts", "quantity": 2, "amount": 1200, "currency": "ETB", "date": today},
    }
    ov_headers = {**auth_headers(sub), "Idempotency-Key": "oversell-replay-key"}
    ov_first = post_event(
        client,
        oversell_payload,
        headers=ov_headers,
        params={"allow_oversell": "true"},
    )
    assert ov_first.status_code == 201
    ov_replay = post_event(client, oversell_payload, headers=ov_headers)
    assert ov_replay.status_code == 201
    assert ov_replay.json() == ov_first.json()
    assert event_count(session_factory) == 3


def test_tenant_isolation_of_balances_and_stock_guard(client):
    tenant_a = "iso_credit_a"
    tenant_b = "iso_credit_b"
    today = business_today().isoformat()

    # Tenant A: stocks 2 Shirts and sells 1 on credit to Abebe (owes 500)
    assert (
        post_event(
            client,
            {
                "business_id": "ignored",
                "language": "en",
                "event_type": "purchase",
                "data": {"item": "Shirts", "quantity": 2, "amount": 600, "date": today},
            },
            sub=tenant_a,
        ).status_code
        == 201
    )
    assert (
        post_event(
            client,
            {
                "business_id": "ignored",
                "language": "en",
                "event_type": "sale",
                "data": {
                    "item": "Shirts",
                    "quantity": 1,
                    "amount": 500,
                    "paid_amount": 0,
                    "customer": "Abebe",
                    "currency": "ETB",
                    "date": today,
                },
            },
            sub=tenant_a,
        ).status_code
        == 201
    )

    # Tenant A cannot sell 2 more Shirts (only 1 left)
    assert (
        post_event(
            client,
            {
                "business_id": "ignored",
                "language": "en",
                "event_type": "sale",
                "data": {"item": "Shirts", "quantity": 2, "amount": 1000, "date": today},
            },
            sub=tenant_a,
        ).status_code
        == 409
    )

    # Tenant B has untracked Shirts -> selling 10 Shirts succeeds (not affected by Tenant A's stock)
    assert (
        post_event(
            client,
            {
                "business_id": "ignored",
                "language": "en",
                "event_type": "sale",
                "data": {"item": "Shirts", "quantity": 10, "amount": 5000, "date": today},
            },
            sub=tenant_b,
        ).status_code
        == 201
    )

    # Tenant B records a debt_payment from Abebe -> must NOT affect Tenant A's Abebe balance
    assert (
        post_event(
            client,
            {
                "business_id": "ignored",
                "language": "en",
                "event_type": "debt_payment",
                "data": {"customer": "Abebe", "amount": 500, "currency": "ETB", "date": today},
            },
            sub=tenant_b,
        ).status_code
        == 201
    )

    assert get_dashboard(client, sub=tenant_a).json()["customer_debt"]["total"] == 500
    assert post_query(client, "How much does Abebe owe me?", sub=tenant_a).json()["result"]["amount"] == 500

    assert get_dashboard(client, sub=tenant_b).json()["customer_debt"]["total"] == 0
    assert post_query(client, "How much does Abebe owe me?", sub=tenant_b).json()["result"]["amount"] == -500
