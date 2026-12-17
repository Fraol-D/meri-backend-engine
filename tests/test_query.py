from datetime import date, datetime, timezone

from app.business_time import BUSINESS_ZONE, business_today
from app.services.query import period_bounds
from tests.conftest import auth_headers


def post_event(client, payload, headers=None):
    if headers is None:
        sub = payload.get("business_id", "test_user") if isinstance(payload, dict) else "test_user"
        headers = auth_headers(sub)
    return client.post("/api/v1/events", json=payload, headers=headers)


def post_query(client, business_id, query, language="en", headers=None):
    if headers is None:
        headers = auth_headers(business_id)
    return client.post(
        "/api/v1/query",
        json={"business_id": business_id, "language": language, "query": query},
        headers=headers,
    )


def test_sales_total_today_uses_persisted_events(client):
    today = business_today().isoformat()
    post_event(
        client,
        {
            "business_id": "business_123",
            "language": "en",
            "event_type": "sale",
            "data": {
                "item": "shirts",
                "quantity": 3,
                "amount": 900,
                "currency": "ETB",
                "date": today,
            },
        },
    )
    post_event(
        client,
        {
            "business_id": "business_123",
            "language": "en",
            "event_type": "sale",
            "data": {
                "item": "shirts",
                "quantity": 2,
                "amount": 3600,
                "currency": "ETB",
                "date": today,
            },
        },
    )
    other_day = post_event(
        client,
        {
            "business_id": "business_123",
            "language": "en",
            "event_type": "sale",
            "data": {
                "item": "shirts",
                "quantity": 1,
                "amount": 100,
                "currency": "ETB",
                "date": "2020-01-01",
            },
        },
    )
    assert other_day.status_code == 201

    response = post_query(client, "business_123", "How much did I sell today?")
    assert response.status_code == 200
    body = response.json()
    assert body["success"] is True
    assert body["query_type"] == "sales_total"
    assert body["result"]["amount"] == 4500
    assert body["result"]["currency"] == "ETB"
    assert body["result"]["period"]["start"] == today
    assert "4,500 ETB" in body["message"]


def test_query_is_scoped_to_business_id(client):
    today = business_today().isoformat()
    post_event(
        client,
        {
            "business_id": "shop_one",
            "language": "en",
            "event_type": "sale",
            "data": {"item": "shirts", "quantity": 1, "amount": 900, "date": today},
        },
    )
    post_event(
        client,
        {
            "business_id": "shop_two",
            "language": "en",
            "event_type": "sale",
            "data": {"item": "shirts", "quantity": 1, "amount": 50, "date": today},
        },
    )
    body = post_query(client, "shop_one", "How much did I sell today?").json()
    assert body["result"]["amount"] == 900


def test_expenses_total(client):
    today = business_today().isoformat()
    post_event(
        client,
        {
            "business_id": "business_123",
            "language": "en",
            "event_type": "expense",
            "data": {
                "description": "transportation",
                "amount": 2000,
                "currency": "ETB",
                "date": today,
            },
        },
    )
    body = post_query(client, "business_123", "What did I spend this week?").json()
    assert body["query_type"] == "expenses_total"
    assert body["result"]["amount"] == 2000
    assert "2,000 ETB" in body["message"]


def test_inventory_quantity_from_events(client):
    post_event(
        client,
        {
            "business_id": "business_123",
            "language": "en",
            "event_type": "purchase",
            "data": {"item": "shirts", "quantity": 20, "amount": 8000, "date": "2026-09-01"},
        },
    )
    post_event(
        client,
        {
            "business_id": "business_123",
            "language": "en",
            "event_type": "sale",
            "data": {"item": "shirts", "quantity": 3, "amount": 900, "date": "2026-09-17"},
        },
    )
    body = post_query(client, "business_123", "How many shirts do I have left?").json()
    assert body["query_type"] == "inventory_quantity"
    assert body["result"]["quantity"] == 17
    assert body["result"]["item"] == "shirts"
    assert "17 shirts" in body["message"]


def test_inventory_matches_singular_query_to_plural_stored_item(client):
    post_event(
        client,
        {
            "business_id": "business_123",
            "language": "en",
            "event_type": "purchase",
            "data": {"item": "shirts", "quantity": 20, "amount": 5000, "currency": "ETB"},
        },
    )
    body = post_query(client, "business_123", "How many shirt do I have?").json()
    assert body["result"]["quantity"] == 20
    assert body["result"]["item"] == "shirt"


def test_inventory_matches_plural_query_to_singular_stored_item(client):
    post_event(
        client,
        {
            "business_id": "business_123",
            "language": "en",
            "event_type": "purchase",
            "data": {"item": "shirt", "quantity": 20, "amount": 5000, "currency": "ETB"},
        },
    )
    body = post_query(client, "business_123", "How many shirts do I have?").json()
    assert body["result"]["quantity"] == 20
    assert body["result"]["item"] == "shirts"


def test_inventory_does_not_merge_unrelated_item_names(client):
    post_event(
        client,
        {
            "business_id": "business_123",
            "language": "en",
            "event_type": "purchase",
            "data": {"item": "shirt", "quantity": 20, "amount": 5000, "currency": "ETB"},
        },
    )
    body = post_query(client, "business_123", "How many shoe do I have?").json()
    assert body["result"]["quantity"] == 0


def test_inventory_plural_matching_preserves_purchase_sale_and_adjustment_calculation(client):
    for event_type, quantity in (("purchase", 20), ("sale", 3), ("inventory_adjustment", -2)):
        post_event(
            client,
            {
                "business_id": "business_123",
                "language": "en",
                "event_type": event_type,
                "data": {
                    "item": "shirt",
                    "quantity": quantity,
                    "amount": 5000,
                    "reason": "damaged" if event_type == "inventory_adjustment" else None,
                },
            },
        )
    body = post_query(client, "business_123", "How many shirts do I have?").json()
    assert body["result"]["quantity"] == 15


def test_customer_debt_specific_and_list(client):
    post_event(
        client,
        {
            "business_id": "business_123",
            "language": "en",
            "event_type": "customer_debt",
            "data": {
                "customer": "Hana",
                "amount": 600,
                "currency": "ETB",
                "direction": "owed_to_business",
                "date": "2026-09-17",
            },
        },
    )
    hana = post_query(client, "business_123", "How much does Hana owe me?").json()
    assert hana["query_type"] == "customer_debt"
    assert hana["result"]["amount"] == 600
    assert hana["result"]["customer"] == "Hana"
    assert "Hana owes you 600 ETB" in hana["message"]

    listing = post_query(client, "business_123", "Who owes me money?").json()
    assert listing["result"]["total"] == 600
    assert listing["result"]["customers"][0]["customer"] == "Hana"


def test_biggest_expenses(client):
    today = business_today().isoformat()
    post_event(
        client,
        {
            "business_id": "business_123",
            "language": "en",
            "event_type": "expense",
            "data": {"description": "rent", "amount": 5000, "date": today},
        },
    )
    post_event(
        client,
        {
            "business_id": "business_123",
            "language": "en",
            "event_type": "expense",
            "data": {"description": "transportation", "amount": 200, "date": today},
        },
    )
    body = post_query(client, "business_123", "What were my biggest expenses this month?").json()
    assert body["query_type"] == "expenses_top"
    assert body["result"]["expenses"][0]["description"] == "rent"
    assert "rent" in body["message"]


def test_unrecognized_query_needs_clarification(client):
    response = post_query(client, "business_123", "Tell me a joke")
    assert response.status_code == 400
    body = response.json()
    assert body["success"] is False
    assert body["status"] == "needs_clarification"
    assert body["error"]["code"] == "NEEDS_CLARIFICATION"


def test_inventory_query_without_item_needs_clarification(client):
    response = post_query(client, "business_123", "How many do I have left?")
    assert response.status_code == 400
    assert "item" in response.json()["missing_fields"]


def test_missing_query_field(client):
    response = client.post(
        "/api/v1/query",
        json={"business_id": "business_123", "language": "en"},
        headers=auth_headers("business_123"),
    )
    assert response.status_code == 400
    assert response.json()["success"] is False


def test_inventory_includes_purchase_sale_and_adjustment(client):
    post_event(
        client,
        {
            "business_id": "business_123",
            "language": "en",
            "event_type": "purchase",
            "data": {"item": "shirts", "quantity": 20, "amount": 8000, "date": "2026-09-01"},
        },
    )
    post_event(
        client,
        {
            "business_id": "business_123",
            "language": "en",
            "event_type": "sale",
            "data": {"item": "shirts", "quantity": 3, "amount": 900, "date": "2026-09-17"},
        },
    )
    adjustment = post_event(
        client,
        {
            "business_id": "business_123",
            "language": "en",
            "event_type": "inventory_adjustment",
            "data": {
                "item": "shirts",
                "quantity": -2,
                "reason": "damaged",
                "date": "2026-09-18",
            },
        },
    )
    assert adjustment.status_code == 201
    body = post_query(client, "business_123", "How many shirts do I have left?").json()
    assert body["success"] is True
    assert body["query_type"] == "inventory_quantity"
    assert body["result"]["quantity"] == 15


def test_inventory_adjustment_alone_is_included(client):
    post_event(
        client,
        {
            "business_id": "business_123",
            "language": "en",
            "event_type": "inventory_adjustment",
            "data": {"item": "shirts", "quantity": 4, "reason": "found stock", "date": "2026-09-17"},
        },
    )
    body = post_query(client, "business_123", "How many shirts do I have left?").json()
    assert body["query_type"] == "inventory_quantity"
    assert body["result"]["quantity"] == 4


def test_purchase_wording_with_cost_is_not_treated_as_expense(client):
    post_event(
        client,
        {
            "business_id": "business_123",
            "language": "en",
            "event_type": "purchase",
            "data": {"item": "shirts", "quantity": 20, "amount": 8000, "date": "2026-09-17"},
        },
    )
    post_event(
        client,
        {
            "business_id": "business_123",
            "language": "en",
            "event_type": "expense",
            "data": {"description": "transportation", "amount": 2000, "date": "2026-09-17"},
        },
    )
    response = post_query(client, "business_123", "What's the cost of my purchases?")
    assert response.status_code == 200
    body = response.json()
    assert body["success"] is True
    assert body["query_type"] == "purchases_total"
    assert body["result"]["amount"] == 8000


def test_spend_buying_stock_is_ambiguous(client):
    post_event(
        client,
        {
            "business_id": "business_123",
            "language": "en",
            "event_type": "expense",
            "data": {"description": "transportation", "amount": 2000, "date": "2026-09-17"},
        },
    )
    response = post_query(client, "business_123", "How much did I spend buying stock?")
    assert response.status_code == 400
    body = response.json()
    assert body["success"] is False
    assert body["status"] == "needs_clarification"


def test_sales_left_to_record_is_ambiguous(client):
    post_event(
        client,
        {
            "business_id": "business_123",
            "language": "en",
            "event_type": "sale",
            "data": {"item": "shirts", "quantity": 3, "amount": 900, "date": "2026-09-17"},
        },
    )
    response = post_query(client, "business_123", "What sales are left to record?")
    assert response.status_code == 400
    body = response.json()
    assert body["success"] is False
    assert body["status"] == "needs_clarification"


def test_supplier_owe_wording_is_not_customer_debt(client):
    post_event(
        client,
        {
            "business_id": "business_123",
            "language": "en",
            "event_type": "customer_debt",
            "data": {
                "customer": "Hana",
                "amount": 600,
                "currency": "ETB",
                "direction": "owed_to_business",
                "date": "2026-09-17",
            },
        },
    )
    response = post_query(
        client, "business_123", "How much does the business owe suppliers?"
    )
    assert response.status_code == 400
    body = response.json()
    assert body["success"] is False
    assert body["status"] == "needs_clarification"


def test_who_do_i_owe_needs_clarification(client):
    post_event(
        client,
        {
            "business_id": "business_123",
            "language": "en",
            "event_type": "customer_debt",
            "data": {
                "customer": "Hana",
                "amount": 600,
                "currency": "ETB",
                "direction": "owed_to_business",
                "date": "2026-09-17",
            },
        },
    )
    response = post_query(client, "business_123", "Who do I owe?")
    assert response.status_code == 400
    body = response.json()
    assert body["success"] is False
    assert body["status"] == "needs_clarification"


def test_keyword_item_name_does_not_filter_sales(client):
    today = business_today().isoformat()
    post_event(
        client,
        {
            "business_id": "business_123",
            "language": "en",
            "event_type": "sale",
            "data": {"item": "today", "quantity": 1, "amount": 50, "date": today},
        },
    )
    post_event(
        client,
        {
            "business_id": "business_123",
            "language": "en",
            "event_type": "sale",
            "data": {"item": "shirts", "quantity": 1, "amount": 900, "date": today},
        },
    )
    body = post_query(client, "business_123", "How much did I sell today?").json()
    assert body["success"] is True
    assert body["query_type"] == "sales_total"
    assert "item" not in body["result"]
    assert body["result"]["amount"] == 950


def test_non_english_language_needs_clarification(client):
    response = post_query(
        client,
        "business_123",
        "ዛሬ ስንት ሸጥኩ?",
        language="am",
    )
    assert response.status_code == 400
    body = response.json()
    assert body["success"] is False
    assert body["status"] == "needs_clarification"
    assert "English only" in body["message"]


def test_english_query_with_amharic_language_answers_normally(client):
    today = business_today().isoformat()
    resp = post_event(
        client,
        {
            "business_id": "am_locale_shop",
            "language": "am",
            "event_type": "sale",
            "data": {"item": "coffee", "quantity": 2, "amount": 150, "currency": "ETB", "date": today},
        },
    )
    assert resp.status_code == 201

    q = post_query(client, "am_locale_shop", "How much did I sell today?", language="am")
    assert q.status_code == 200
    body = q.json()
    assert body["success"] is True
    assert body["query_type"] == "sales_total"
    assert body["result"]["amount"] == 150
    assert body["result"]["currency"] == "ETB"


def test_decimal_money_precision_point_one_plus_point_two(client):
    today = business_today().isoformat()
    for amt in (0.1, 0.2):
        r = post_event(
            client,
            {
                "business_id": "decimal_shop",
                "language": "en",
                "event_type": "sale",
                "data": {"item": "candy", "quantity": 1, "amount": amt, "currency": "ETB", "date": today},
            },
        )
        assert r.status_code == 201

    q = post_query(client, "decimal_shop", "How much did I sell today?")
    assert q.status_code == 200
    assert q.json()["result"]["amount"] == 0.3

    dash = client.get("/api/v1/dashboard", headers=auth_headers("decimal_shop"))
    assert dash.status_code == 200
    assert dash.json()["sales_today"]["amount"] == 0.3

    # Verify ROUND_HALF_UP (1.005 -> 1.01) and whole-number integer output (0.4 + 0.6 -> 1)
    assert post_event(
        client,
        {
            "business_id": "round_shop",
            "language": "en",
            "event_type": "expense",
            "data": {"description": "fee", "amount": 1.005, "currency": "ETB", "date": today},
        },
    ).status_code == 201
    exp_q = post_query(client, "round_shop", "How much did I spend today?")
    assert exp_q.status_code == 200
    assert exp_q.json()["result"]["amount"] == 1.01

    for amt in (0.4, 0.6):
        assert post_event(
            client,
            {
                "business_id": "whole_shop",
                "language": "en",
                "event_type": "sale",
                "data": {"item": "pen", "quantity": 1, "amount": amt, "currency": "ETB", "date": today},
            },
        ).status_code == 201
    whole_q = post_query(client, "whole_shop", "How much did I sell today?")
    assert whole_q.status_code == 200
    assert whole_q.json()["result"]["amount"] == 1
    assert isinstance(whole_q.json()["result"]["amount"], int)


def test_tester_shoes_conversation_replay(client, session_factory):
    from sqlalchemy import func, select
    from app.models import Event

    def count_events():
        db = session_factory()
        try:
            return db.scalar(select(func.count()).select_from(Event)) or 0
        finally:
            db.close()

    biz = "tester_shoes_shop"

    # 1. Purchase 34 Shoes for 153000 ETB
    p = post_event(
        client,
        {
            "business_id": biz,
            "language": "en",
            "event_type": "purchase",
            "data": {"item": "Shoes", "quantity": 34, "amount": 153000, "currency": "ETB"},
        },
    )
    assert p.status_code == 201
    assert count_events() == 1

    # 2. Sale with item "pair" -> 400 needs_clarification mentioning Shoes, nothing saved
    bad_sale = post_event(
        client,
        {
            "business_id": biz,
            "language": "en",
            "event_type": "sale",
            "data": {"item": "pair", "quantity": 5, "amount": 30000, "currency": "ETB"},
        },
    )
    assert bad_sale.status_code == 400
    bad_body = bad_sale.json()
    assert bad_body["status"] == "needs_clarification"
    assert "item" in bad_body["missing_fields"]
    assert "Shoes" in bad_body["message"]
    assert count_events() == 1

    # 3. Sale with item "Shoes" and unit "pair" -> 201
    good_sale = post_event(
        client,
        {
            "business_id": biz,
            "language": "en",
            "event_type": "sale",
            "data": {"item": "Shoes", "quantity": 5, "amount": 30000, "currency": "ETB", "unit": "pair"},
        },
    )
    assert good_sale.status_code == 201
    assert good_sale.json()["event"]["data"]["unit"] == "pair"
    assert count_events() == 2

    # 4. Query "How many shoes I have left?" -> 29
    qty_resp = post_query(client, biz, "How many shoes I have left?")
    assert qty_resp.status_code == 200
    qty_body = qty_resp.json()
    assert qty_body["query_type"] == "inventory_quantity"
    assert qty_body["result"]["quantity"] == 29

    # 5. Query "What is my inventory cost?" -> inventory_value, total 130500 ETB
    val_resp = post_query(client, biz, "What is my inventory cost?")
    assert val_resp.status_code == 200
    val_body = val_resp.json()
    assert val_body["query_type"] == "inventory_value"
    assert val_body["result"]["total"] == 130500
    assert val_body["result"]["currency"] == "ETB"
    assert val_body["result"]["items"] == [
        {
            "item": "Shoes",
            "quantity": 29,
            "unit_cost": 4500,
            "total_cost": 130500,
            "currency": "ETB",
            "cost_known": True,
        }
    ]
    assert val_body["result"]["unknown_cost_items"] == []
    assert "130,500 ETB" in val_body["message"]
    assert "29 Shoes" in val_body["message"]


def test_inventory_value_variants_weighted_avg_item_filter_and_unknown_cost(client):
    biz = "inv_val_shop"
    # Weighted avg for Shoes: (10 @ 40000 + 10 @ 50000) / 20 = 4500/unit; sell 5 -> 15 * 4500 = 67500
    assert post_event(
        client,
        {
            "business_id": biz,
            "language": "en",
            "event_type": "purchase",
            "data": {"item": "Shoes", "quantity": 10, "amount": 40000, "currency": "ETB"},
        },
    ).status_code == 201
    assert post_event(
        client,
        {
            "business_id": biz,
            "language": "en",
            "event_type": "purchase",
            "data": {"item": "Shoes", "quantity": 10, "amount": 50000, "currency": "ETB"},
        },
    ).status_code == 201
    assert post_event(
        client,
        {
            "business_id": biz,
            "language": "en",
            "event_type": "sale",
            "data": {"item": "shoes", "quantity": 5, "amount": 30000, "currency": "ETB"},
        },
    ).status_code == 201
    # Hats added only via adjustment -> unknown cost, excluded from total
    assert post_event(
        client,
        {
            "business_id": biz,
            "language": "en",
            "event_type": "inventory_adjustment",
            "data": {"item": "Hats", "quantity": 4, "reason": "opening count"},
        },
    ).status_code == 201

    for question in (
        "How much is my stock worth?",
        "inventory value",
        "what's the value of my stock",
    ):
        resp = post_query(client, biz, question)
        assert resp.status_code == 200, question
        body = resp.json()
        assert body["query_type"] == "inventory_value"
        assert body["result"]["total"] == 67500
        assert body["result"]["currency"] == "ETB"
        assert len(body["result"]["unknown_cost_items"]) == 1
        assert body["result"]["unknown_cost_items"][0]["item"] == "Hats"
        assert body["result"]["unknown_cost_items"][0]["quantity"] == 4

    # Item-filtered inventory value
    filtered = post_query(client, biz, "what is my shoes stock worth")
    assert filtered.status_code == 200
    fbody = filtered.json()
    assert fbody["query_type"] == "inventory_value"
    assert fbody["result"]["total"] == 67500
    assert len(fbody["result"]["items"]) == 1
    assert fbody["result"]["items"][0]["item"] == "Shoes"
    assert fbody["result"]["unknown_cost_items"] == []

    # Ensure purchase cost and expense questions remain unaffected
    purch_q = post_query(client, biz, "What's the cost of my purchases?")
    assert purch_q.status_code == 200
    assert purch_q.json()["query_type"] == "purchases_total"
    assert purch_q.json()["result"]["amount"] == 90000

    exp_q = post_query(client, biz, "How much did I spend?")
    assert exp_q.status_code == 200
    assert exp_q.json()["query_type"] == "expenses_total"


def _freeze_addis_day(monkeypatch, day: date) -> None:
    frozen = datetime(day.year, day.month, day.day, 12, 0, tzinfo=BUSINESS_ZONE)
    monkeypatch.setattr("app.business_time.business_now", lambda: frozen)


def test_period_bounds_yesterday_last_week_last_month():
    # Thursday 2026-10-08
    thu = date(2026, 10, 8)
    assert period_bounds("today", thu) == (date(2026, 10, 8), date(2026, 10, 8))
    assert period_bounds("yesterday", thu) == (date(2026, 10, 7), date(2026, 10, 7))
    assert period_bounds("week", thu) == (date(2026, 10, 5), date(2026, 10, 8))
    assert period_bounds("last_week", thu) == (date(2026, 9, 28), date(2026, 10, 4))
    assert period_bounds("month", thu) == (date(2026, 10, 1), date(2026, 10, 8))
    assert period_bounds("last_month", thu) == (date(2026, 9, 1), date(2026, 9, 30))
    assert period_bounds("all", thu) == (None, None)

    # Monday 2026-10-05: last week is the full previous Mon-Sun
    mon = date(2026, 10, 5)
    assert period_bounds("week", mon) == (date(2026, 10, 5), date(2026, 10, 5))
    assert period_bounds("last_week", mon) == (date(2026, 9, 28), date(2026, 10, 4))

    # Monday across year boundary
    assert period_bounds("last_week", date(2027, 1, 4)) == (date(2026, 12, 28), date(2027, 1, 3))

    # 1st of January 2027: yesterday and last_month cross the year boundary
    jan1 = date(2027, 1, 1)
    assert period_bounds("yesterday", jan1) == (date(2026, 12, 31), date(2026, 12, 31))
    assert period_bounds("last_month", jan1) == (date(2026, 12, 1), date(2026, 12, 31))

    # Leap-year February boundary
    mar1_leap = date(2028, 3, 1)
    assert period_bounds("yesterday", mar1_leap) == (date(2028, 2, 29), date(2028, 2, 29))
    assert period_bounds("last_month", mar1_leap) == (date(2028, 2, 1), date(2028, 2, 29))


def test_sales_yesterday_and_item_filtered_shirts_uses_addis_calendar(client, monkeypatch):
    # 2026-10-07 22:30 UTC is already 2026-10-08 01:30 in Africa/Addis_Ababa, so yesterday is 2026-10-07.
    addis_now = datetime(2026, 10, 7, 22, 30, tzinfo=timezone.utc).astimezone(BUSINESS_ZONE)
    monkeypatch.setattr("app.business_time.business_now", lambda: addis_now)

    biz = "yesterday_shop"
    sales = [
        ("shirts", 1, 300, "2026-10-06"),
        ("shirts", 3, 900, "2026-10-07"),
        ("shirt", 2, 600, "2026-10-07"),
        ("shoes", 1, 1000, "2026-10-07"),
        ("shirts", 4, 1200, "2026-10-08"),
    ]
    for item, qty, amount, day in sales:
        resp = post_event(
            client,
            {
                "business_id": biz,
                "language": "en",
                "event_type": "sale",
                "data": {"item": item, "quantity": qty, "amount": amount, "currency": "ETB", "date": day},
            },
        )
        assert resp.status_code == 201

    total_resp = post_query(client, biz, "How much did I sell yesterday?")
    assert total_resp.status_code == 200
    total_body = total_resp.json()
    assert total_body["query_type"] == "sales_total"
    assert total_body["result"]["amount"] == 2500
    assert total_body["result"]["count"] == 3
    assert total_body["result"]["period"] == {"start": "2026-10-07", "end": "2026-10-07"}
    assert total_body["message"] == "You sold 2,500 ETB yesterday."

    shirts_resp = post_query(client, biz, "How many shirts did I sell yesterday?")
    assert shirts_resp.status_code == 200
    shirts_body = shirts_resp.json()
    assert shirts_body["query_type"] == "sales_total"
    assert shirts_body["result"]["item"] == "shirts"
    assert shirts_body["result"]["quantity"] == 5
    assert shirts_body["result"]["amount"] == 1500
    assert shirts_body["result"]["count"] == 2
    assert shirts_body["result"]["period"] == {"start": "2026-10-07", "end": "2026-10-07"}
    assert shirts_body["message"] == "You sold 1,500 ETB of shirts yesterday."


def test_last_week_on_monday_returns_previous_monday_to_sunday(client, monkeypatch):
    # Monday 2026-10-05 -> previous week is Mon 2026-09-28 .. Sun 2026-10-04
    _freeze_addis_day(monkeypatch, date(2026, 10, 5))

    biz = "monday_shop"
    for day, amount in (
        ("2026-09-27", 100),  # Sunday before last week (excluded)
        ("2026-09-28", 250),  # Monday of last week (included)
        ("2026-10-04", 350),  # Sunday of last week (included)
        ("2026-10-05", 500),  # Monday of this week (excluded from last week)
    ):
        assert post_event(
            client,
            {
                "business_id": biz,
                "language": "en",
                "event_type": "sale",
                "data": {"item": "coffee", "quantity": 1, "amount": amount, "currency": "ETB", "date": day},
            },
        ).status_code == 201

    last_week = post_query(client, biz, "How much did I sell last week?")
    assert last_week.status_code == 200
    lw_body = last_week.json()
    assert lw_body["query_type"] == "sales_total"
    assert lw_body["result"]["amount"] == 600
    assert lw_body["result"]["count"] == 2
    assert lw_body["result"]["period"] == {"start": "2026-09-28", "end": "2026-10-04"}
    assert lw_body["message"] == "You sold 600 ETB last week."

    this_week = post_query(client, biz, "How much did I sell this week?")
    assert this_week.status_code == 200
    tw_body = this_week.json()
    assert tw_body["result"]["amount"] == 500
    assert tw_body["result"]["period"] == {"start": "2026-10-05", "end": "2026-10-05"}


def test_last_month_on_first_of_month_crosses_year_boundary(client, monkeypatch):
    # 2027-01-01 -> last month is December 2026 (2026-12-01 .. 2026-12-31)
    _freeze_addis_day(monkeypatch, date(2027, 1, 1))

    biz = "new_year_shop"
    for day, amount in (
        ("2026-11-30", 100),
        ("2026-12-01", 400),
        ("2026-12-31", 700),
        ("2027-01-01", 200),
    ):
        assert post_event(
            client,
            {
                "business_id": biz,
                "language": "en",
                "event_type": "sale",
                "data": {"item": "tea", "quantity": 1, "amount": amount, "currency": "ETB", "date": day},
            },
        ).status_code == 201

    last_month = post_query(client, biz, "How much did I sell last month?")
    assert last_month.status_code == 200
    lm_body = last_month.json()
    assert lm_body["query_type"] == "sales_total"
    assert lm_body["result"]["amount"] == 1100
    assert lm_body["result"]["count"] == 2
    assert lm_body["result"]["period"] == {"start": "2026-12-01", "end": "2026-12-31"}
    assert lm_body["message"] == "You sold 1,100 ETB last month."

    yesterday = post_query(client, biz, "How much did I sell yesterday?")
    assert yesterday.status_code == 200
    y_body = yesterday.json()
    assert y_body["result"]["amount"] == 700
    assert y_body["result"]["period"] == {"start": "2026-12-31", "end": "2026-12-31"}
    assert y_body["message"] == "You sold 700 ETB yesterday."


def test_yesterday_last_week_last_month_for_expenses_and_purchases(client, monkeypatch):
    # Thursday 2026-10-08: yesterday=10-07, last_week=09-28..10-04, last_month=09-01..09-30
    _freeze_addis_day(monkeypatch, date(2026, 10, 8))

    biz = "periods_all_types_shop"
    for desc, amount, day in (
        ("snacks", 150, "2026-10-08"),
        ("delivery", 450, "2026-10-07"),
        ("rent", 5000, "2026-10-01"),
        ("fuel", 800, "2026-09-29"),
        ("electricity", 1200, "2026-09-15"),
        ("old_bill", 999, "2026-08-20"),
    ):
        assert post_event(
            client,
            {
                "business_id": biz,
                "language": "en",
                "event_type": "expense",
                "data": {"description": desc, "amount": amount, "currency": "ETB", "date": day},
            },
        ).status_code == 201

    for item, qty, amount, day in (
        ("shirts", 5, 2000, "2026-10-08"),
        ("shirts", 10, 4000, "2026-10-07"),
        ("shoes", 4, 6000, "2026-09-30"),
        ("hats", 8, 1600, "2026-09-10"),
        ("belts", 2, 500, "2026-08-15"),
    ):
        assert post_event(
            client,
            {
                "business_id": biz,
                "language": "en",
                "event_type": "purchase",
                "data": {"item": item, "quantity": qty, "amount": amount, "currency": "ETB", "date": day},
            },
        ).status_code == 201

    exp_y = post_query(client, biz, "How much did I spend yesterday?").json()
    assert exp_y["query_type"] == "expenses_total"
    assert exp_y["result"]["amount"] == 450
    assert exp_y["result"]["period"] == {"start": "2026-10-07", "end": "2026-10-07"}
    assert exp_y["message"] == "You spent 450 ETB yesterday."

    exp_lw_top = post_query(client, biz, "What were my biggest expenses last week?").json()
    assert exp_lw_top["query_type"] == "expenses_top"
    assert exp_lw_top["result"]["period"] == {"start": "2026-09-28", "end": "2026-10-04"}
    assert [e["description"] for e in exp_lw_top["result"]["expenses"]] == ["rent", "fuel"]
    assert "last week" in exp_lw_top["message"]

    exp_lm = post_query(client, biz, "How much did I spend last month?").json()
    assert exp_lm["query_type"] == "expenses_total"
    assert exp_lm["result"]["amount"] == 2000  # 800 (09-29) + 1200 (09-15)
    assert exp_lm["result"]["period"] == {"start": "2026-09-01", "end": "2026-09-30"}
    assert exp_lm["message"] == "You spent 2,000 ETB last month."

    purch_y = post_query(client, biz, "How much did I buy yesterday?").json()
    assert purch_y["query_type"] == "purchases_total"
    assert purch_y["result"]["amount"] == 4000
    assert purch_y["result"]["period"] == {"start": "2026-10-07", "end": "2026-10-07"}
    assert purch_y["message"] == "You spent 4,000 ETB on purchases yesterday."

    purch_lw = post_query(client, biz, "What's the cost of my purchases last week?").json()
    assert purch_lw["query_type"] == "purchases_total"
    assert purch_lw["result"]["amount"] == 6000
    assert purch_lw["result"]["period"] == {"start": "2026-09-28", "end": "2026-10-04"}
    assert purch_lw["message"] == "You spent 6,000 ETB on purchases last week."

    purch_lm = post_query(client, biz, "What's the cost of my purchases last month?").json()
    assert purch_lm["query_type"] == "purchases_total"
    assert purch_lm["result"]["amount"] == 7600  # 6000 (09-30) + 1600 (09-10)
    assert purch_lm["result"]["period"] == {"start": "2026-09-01", "end": "2026-09-30"}
    assert purch_lm["message"] == "You spent 7,600 ETB on purchases last month."


def test_keyword_yesterday_item_name_does_not_filter_sales(client, monkeypatch):
    _freeze_addis_day(monkeypatch, date(2026, 10, 8))
    biz = "keyword_yesterday_shop"
    for item, amount in (("yesterday", 50), ("shirts", 900)):
        assert post_event(
            client,
            {
                "business_id": biz,
                "language": "en",
                "event_type": "sale",
                "data": {"item": item, "quantity": 1, "amount": amount, "date": "2026-10-07"},
            },
        ).status_code == 201

    body = post_query(client, biz, "How much did I sell yesterday?").json()
    assert body["success"] is True
    assert body["query_type"] == "sales_total"
    assert "item" not in body["result"]
    assert body["result"]["amount"] == 950
    assert body["result"]["period"] == {"start": "2026-10-07", "end": "2026-10-07"}


def test_inventory_quantity_never_stocked_vs_stocked(client):
    biz = "never_stocked_shop"

    # 1. Empty business -> never stocked
    empty_resp = post_query(client, biz, "How many umbrellas do I have left?")
    assert empty_resp.status_code == 200
    empty_body = empty_resp.json()
    assert empty_body["query_type"] == "inventory_quantity"
    assert empty_body["result"] == {"item": "umbrellas", "quantity": 0, "in_inventory": False}
    assert empty_body["message"] == "You haven't added umbrellas to your stock yet."

    are_resp = post_query(client, biz, "How many umbrellas are in stock?")
    assert are_resp.status_code == 200
    assert are_resp.json()["result"] == {"item": "umbrellas", "quantity": 0, "in_inventory": False}
    assert are_resp.json()["message"] == "You haven't added umbrellas to your stock yet."

    # 2. Non-stock event (expense with an item key) does NOT make an item stocked
    assert post_event(
        client,
        {
            "business_id": biz,
            "language": "en",
            "event_type": "expense",
            "data": {"description": "display stand", "item": "umbrellas", "amount": 300},
        },
    ).status_code == 201
    exp_only = post_query(client, biz, "How many umbrellas do I have left?").json()
    assert exp_only["result"] == {"item": "umbrellas", "quantity": 0, "in_inventory": False}
    assert exp_only["message"] == "You haven't added umbrellas to your stock yet."

    # 3. Stocked item via purchase -> in_inventory True, matches singular/plural & case
    assert post_event(
        client,
        {
            "business_id": biz,
            "language": "en",
            "event_type": "purchase",
            "data": {"item": "Shirts", "quantity": 10, "amount": 5000, "currency": "ETB"},
        },
    ).status_code == 201
    stocked_body = post_query(client, biz, "How many shirt do I have left?").json()
    assert stocked_body["query_type"] == "inventory_quantity"
    assert stocked_body["result"] == {"item": "shirt", "quantity": 10, "in_inventory": True}
    assert stocked_body["message"] == "You have 10 shirt left."

    # Unrelated never-stocked item still returns in_inventory False
    other_body = post_query(client, biz, "How many jackets do I have?").json()
    assert other_body["result"] == {"item": "jackets", "quantity": 0, "in_inventory": False}
    assert other_body["message"] == "You haven't added jackets to your stock yet."

    # 4. Stocked item sold down to 0 still has active stock events -> in_inventory True
    assert post_event(
        client,
        {
            "business_id": biz,
            "language": "en",
            "event_type": "sale",
            "data": {"item": "shirts", "quantity": 10, "amount": 8000, "currency": "ETB"},
        },
    ).status_code == 201
    sold_out_body = post_query(client, biz, "How many shirts do I have left?").json()
    assert sold_out_body["result"] == {"item": "shirts", "quantity": 0, "in_inventory": True}
    assert sold_out_body["message"] == "You have 0 shirts left."

    # 5. Active inventory_adjustment counts as in_inventory True, then soft-delete reverts to False
    adj_resp = post_event(
        client,
        {
            "business_id": biz,
            "language": "en",
            "event_type": "inventory_adjustment",
            "data": {"item": "Hats", "quantity": 3, "reason": "opening count"},
        },
    )
    assert adj_resp.status_code == 201
    adj_id = adj_resp.json()["event"]["id"]
    hat_body = post_query(client, biz, "How many hats do I have left?").json()
    assert hat_body["result"] == {"item": "hats", "quantity": 3, "in_inventory": True}
    assert hat_body["message"] == "You have 3 hats left."

    assert client.delete(f"/api/v1/events/{adj_id}", headers=auth_headers(biz)).status_code == 200
    deleted_hat_body = post_query(client, biz, "How many hats do I have left?").json()
    assert deleted_hat_body["result"] == {"item": "hats", "quantity": 0, "in_inventory": False}
    assert deleted_hat_body["message"] == "You haven't added hats to your stock yet."

    # 6. Active sale alone (untracked item) counts as in_inventory True
    assert post_event(
        client,
        {
            "business_id": biz,
            "language": "en",
            "event_type": "sale",
            "data": {"item": "scarves", "quantity": 2, "amount": 600, "currency": "ETB"},
        },
    ).status_code == 201
    sale_only_body = post_query(client, biz, "How many scarves do I have left?").json()
    assert sale_only_body["result"] == {"item": "scarves", "quantity": -2, "in_inventory": True}
    assert sale_only_body["message"] == "You have -2 scarves left."


