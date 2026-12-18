from __future__ import annotations

import pytest

from app.business_time import business_today
from app.services.normalization import (
    apply_currency_conversion,
    damerau_levenshtein_distance,
    find_close_item_matches,
    normalize_currency,
)
from tests.conftest import auth_headers


def _post_event(client, payload: dict, *, sub: str = "b4_user", params: dict | None = None):
    return client.post(
        "/api/v1/events",
        json=payload,
        params=params,
        headers=auth_headers(sub),
    )


def _patch_event(client, event_id: str, data: dict, *, sub: str = "b4_user", params: dict | None = None):
    return client.patch(
        f"/api/v1/events/{event_id}",
        json={"data": data},
        params=params,
        headers=auth_headers(sub),
    )


def _post_query(client, query: str, *, sub: str = "b4_user"):
    return client.post(
        "/api/v1/query",
        json={"business_id": "ignored", "language": "en", "query": query},
        headers=auth_headers(sub),
    )


def _get_dashboard(client, *, sub: str = "b4_user"):
    return client.get("/api/v1/dashboard", headers=auth_headers(sub))


# ---------------------------------------------------------------------------
# Case 1: Currency symbol normalization & foreign currency conversion to ETB
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("$", "USD"),
        ("US$", "USD"),
        ("us$", "USD"),
        ("USD", "USD"),
        ("usd", "USD"),
        ("dollar", "USD"),
        ("DOLLARS", "USD"),
        ("US Dollar", "USD"),
        ("us  dollars", "USD"),
        ("€", "EUR"),
        ("EUR", "EUR"),
        ("euro", "EUR"),
        ("Euros", "EUR"),
        ("£", "GBP"),
        ("GBP", "GBP"),
        ("pound", "GBP"),
        ("POUNDS", "GBP"),
        ("birr", "ETB"),
        ("BR", "ETB"),
        ("etb", "ETB"),
        ("Ethiopian Birr", "ETB"),
        ("ብር", "ETB"),
        ("kes", "KES"),
        ("KES", "KES"),
        (None, "ETB"),
        ("", "ETB"),
        ("   ", "ETB"),
    ],
)
def test_normalize_currency_symbols_names_and_iso_codes(raw, expected):
    assert normalize_currency(raw) == expected


def test_apply_currency_conversion_decimal_half_up_rounding():
    # 10.05 * 120.5 = 1211.025 -> ROUND_HALF_UP -> 1211.03
    out = apply_currency_conversion(
        {
            "amount": 10.05,
            "currency": "$",
            "exchange_rate": 120.5,
        }
    )
    assert out["amount"] == 1211.03
    assert out["currency"] == "ETB"
    assert out["original_amount"] == 10.05
    assert out["original_currency"] == "USD"
    assert out["exchange_rate"] == 120.5

    # Exact integer result stays int
    whole = apply_currency_conversion(
        {
            "amount": 50,
            "currency": "€",
            "exchange_rate": 130,
        }
    )
    assert whole["amount"] == 6500
    assert isinstance(whole["amount"], int)
    assert whole["currency"] == "ETB"
    assert whole["original_amount"] == 50
    assert whole["original_currency"] == "EUR"
    assert whole["exchange_rate"] == 130


def test_foreign_currency_conversion_across_all_money_event_types_and_dashboard(client):
    sub = "b4_fx_all"
    today = business_today().isoformat()

    # 1. Purchase: 10 jackets for $100 @ 120.5 = 12,050 ETB
    p_resp = _post_event(
        client,
        {
            "business_id": "ignored",
            "language": "en",
            "event_type": "purchase",
            "data": {
                "item": "jackets",
                "quantity": 10,
                "amount": 100,
                "currency": "$",
                "exchange_rate": 120.5,
                "date": today,
            },
        },
        sub=sub,
    )
    assert p_resp.status_code == 201, p_resp.text
    p_data = p_resp.json()["event"]["data"]
    assert p_data["amount"] == 12050
    assert p_data["currency"] == "ETB"
    assert p_data["original_amount"] == 100
    assert p_data["original_currency"] == "USD"
    assert p_data["exchange_rate"] == 120.5

    # 2. Sale: 2 jackets for 10.05 EUR @ 130.5 -> 1311.525 -> ROUND_HALF_UP -> 1311.53 ETB
    s_resp = _post_event(
        client,
        {
            "business_id": "ignored",
            "language": "en",
            "event_type": "sale",
            "data": {
                "item": "jackets",
                "quantity": 2,
                "amount": 10.05,
                "currency": "€",
                "exchange_rate": 130.5,
                "date": today,
            },
        },
        sub=sub,
    )
    assert s_resp.status_code == 201, s_resp.text
    s_id = s_resp.json()["event"]["id"]
    s_data = s_resp.json()["event"]["data"]
    assert s_data["amount"] == 1311.53
    assert s_data["currency"] == "ETB"
    assert s_data["original_amount"] == 10.05
    assert s_data["original_currency"] == "EUR"
    assert s_data["exchange_rate"] == 130.5

    # Plus an ordinary ETB sale of 500 ETB (using Amharic symbol "ብር")
    s2_resp = _post_event(
        client,
        {
            "business_id": "ignored",
            "language": "en",
            "event_type": "sale",
            "data": {
                "item": "jackets",
                "quantity": 1,
                "amount": 500,
                "currency": "ብር",
                "date": today,
            },
        },
        sub=sub,
    )
    assert s2_resp.status_code == 201
    assert s2_resp.json()["event"]["data"]["currency"] == "ETB"

    # 3. Sale return: 1 jacket refunded £5 @ 150.25 = 751.25 ETB
    r_resp = _post_event(
        client,
        {
            "business_id": "ignored",
            "language": "en",
            "event_type": "sale_return",
            "data": {
                "item": "jackets",
                "quantity": 1,
                "amount": 5,
                "currency": "£",
                "exchange_rate": 150.25,
                "date": today,
            },
        },
        sub=sub,
    )
    assert r_resp.status_code == 201, r_resp.text
    r_data = r_resp.json()["event"]["data"]
    assert r_data["amount"] == 751.25
    assert r_data["currency"] == "ETB"
    assert r_data["original_amount"] == 5
    assert r_data["original_currency"] == "GBP"
    assert r_data["exchange_rate"] == 150.25

    # 4. Expense: shipping 12 USD @ 120 = 1440 ETB
    e_resp = _post_event(
        client,
        {
            "business_id": "ignored",
            "language": "en",
            "event_type": "expense",
            "data": {
                "description": "shipping",
                "amount": 12,
                "currency": "dollars",
                "exchange_rate": 120,
                "date": today,
            },
        },
        sub=sub,
    )
    assert e_resp.status_code == 201, e_resp.text
    e_data = e_resp.json()["event"]["data"]
    assert e_data["amount"] == 1440
    assert e_data["currency"] == "ETB"
    assert e_data["original_amount"] == 12
    assert e_data["original_currency"] == "USD"
    assert e_data["exchange_rate"] == 120

    # 5. Customer debt: Abebe owes 20 US$ @ 120 = 2400 ETB
    d_resp = _post_event(
        client,
        {
            "business_id": "ignored",
            "language": "en",
            "event_type": "customer_debt",
            "data": {
                "customer": "Abebe",
                "amount": 20,
                "currency": "US$",
                "exchange_rate": 120,
                "direction": "owed_to_business",
                "date": today,
            },
        },
        sub=sub,
    )
    assert d_resp.status_code == 201, d_resp.text
    d_data = d_resp.json()["event"]["data"]
    assert d_data["amount"] == 2400
    assert d_data["currency"] == "ETB"
    assert d_data["original_amount"] == 20
    assert d_data["original_currency"] == "USD"
    assert d_data["exchange_rate"] == 120

    # 6. Debt payment: Abebe paid 5 USD @ 120 = 600 ETB
    dp_resp = _post_event(
        client,
        {
            "business_id": "ignored",
            "language": "en",
            "event_type": "debt_payment",
            "data": {
                "customer": "Abebe",
                "amount": 5,
                "currency": "US dollar",
                "exchange_rate": 120,
                "date": today,
            },
        },
        sub=sub,
    )
    assert dp_resp.status_code == 201, dp_resp.text
    dp_data = dp_resp.json()["event"]["data"]
    assert dp_data["amount"] == 600
    assert dp_data["currency"] == "ETB"
    assert dp_data["original_amount"] == 5
    assert dp_data["original_currency"] == "USD"
    assert dp_data["exchange_rate"] == 120

    # Dashboard ETB totals include all converted events seamlessly (no mixed-currency split)
    dash = _get_dashboard(client, sub=sub)
    assert dash.status_code == 200
    body = dash.json()
    assert "currency_breakdown" not in body
    # Net sales today: 1311.53 + 500 - 751.25 = 1060.28 ETB
    assert body["sales_today"]["amount"] == 1060.28
    assert body["sales_today"]["currency"] == "ETB"
    assert body["sales_today"]["count"] == 2
    assert body["expenses_today"]["amount"] == 1440
    assert body["expenses_today"]["currency"] == "ETB"
    # Net customer debt: 2400 - 600 = 1800 ETB
    assert body["customer_debt"]["total"] == 1800
    assert body["customer_debt"]["currency"] == "ETB"

    # PATCH the already-converted sale preserving its metadata without double-converting
    patched = _patch_event(
        client,
        s_id,
        {
            "item": "jackets",
            "quantity": 2,
            "amount": 1311.53,
            "currency": "ETB",
            "original_amount": 10.05,
            "original_currency": "EUR",
            "exchange_rate": 130.5,
            "customer": "Dawit",
            "date": today,
        },
        sub=sub,
    )
    assert patched.status_code == 200
    p_sale = patched.json()["event"]["data"]
    assert p_sale["amount"] == 1311.53
    assert p_sale["currency"] == "ETB"
    assert p_sale["original_amount"] == 10.05
    assert p_sale["original_currency"] == "EUR"
    assert p_sale["exchange_rate"] == 130.5
    assert p_sale["customer"] == "Dawit"


def test_preconverted_etb_event_with_and_without_exchange_rate(client):
    sub = "b4_preconverted"
    today = business_today().isoformat()

    # Pre-converted by AI engine: currency is ETB, original_amount + original_currency + exchange_rate
    with_rate = _post_event(
        client,
        {
            "business_id": "ignored",
            "language": "en",
            "event_type": "sale",
            "data": {
                "item": "watch",
                "quantity": 1,
                "amount": 6000,
                "currency": "ETB",
                "original_amount": 50,
                "original_currency": "$",
                "exchange_rate": 120,
                "date": today,
            },
        },
        sub=sub,
    )
    assert with_rate.status_code == 201
    wr_data = with_rate.json()["event"]["data"]
    assert wr_data["amount"] == 6000
    assert wr_data["currency"] == "ETB"
    assert wr_data["original_amount"] == 50
    assert wr_data["original_currency"] == "USD"
    assert wr_data["exchange_rate"] == 120

    # User supplied explicit ETB equivalent without exchange_rate (e.g. "6000 birr" for "$50")
    without_rate = _post_event(
        client,
        {
            "business_id": "ignored",
            "language": "en",
            "event_type": "expense",
            "data": {
                "description": "software tool",
                "amount": 6000,
                "currency": "birr",
                "original_amount": 50,
                "original_currency": "us dollars",
                "date": today,
            },
        },
        sub=sub,
    )
    assert without_rate.status_code == 201
    wor_data = without_rate.json()["event"]["data"]
    assert wor_data["amount"] == 6000
    assert wor_data["currency"] == "ETB"
    assert wor_data["original_amount"] == 50
    assert wor_data["original_currency"] == "USD"
    assert "exchange_rate" not in wor_data

    # Credit sale with foreign currency + paid_amount converts both amount and paid_amount cleanly
    credit_sale = _post_event(
        client,
        {
            "business_id": "ignored",
            "language": "en",
            "event_type": "sale",
            "data": {
                "item": "bag",
                "quantity": 1,
                "amount": 50,
                "paid_amount": 20,
                "currency": "USD",
                "exchange_rate": 120,
                "customer": "Hana",
                "date": today,
            },
        },
        sub=sub,
    )
    assert credit_sale.status_code == 201
    cs_data = credit_sale.json()["event"]["data"]
    assert cs_data["amount"] == 6000
    assert cs_data["paid_amount"] == 2400
    assert cs_data["currency"] == "ETB"
    assert cs_data["original_amount"] == 50
    assert cs_data["original_currency"] == "USD"
    assert cs_data["exchange_rate"] == 120

    debt_q = _post_query(client, "How much does Hana owe?", sub=sub)
    assert debt_q.status_code == 200
    assert debt_q.json()["result"]["amount"] == 3600
    assert debt_q.json()["result"]["currency"] == "ETB"


@pytest.mark.parametrize("bad_rate", [0, 0.0, "0", -120, "-5.5", "abc", "", True, False, "NaN", "inf"])
def test_invalid_exchange_rate_rejected_with_400(client, bad_rate):
    sub = "b4_bad_rate"
    resp = _post_event(
        client,
        {
            "business_id": "ignored",
            "language": "en",
            "event_type": "sale",
            "data": {
                "item": "coffee",
                "quantity": 1,
                "amount": 10,
                "currency": "USD",
                "exchange_rate": bad_rate,
            },
        },
        sub=sub,
    )
    assert resp.status_code == 400
    body = resp.json()
    assert body["error"]["code"] == "VALIDATION_ERROR"
    assert body["error"]["message"] == "exchange_rate must be a positive number."


@pytest.mark.parametrize("bad_orig", [0, -10, "abc", "", True])
def test_invalid_original_amount_rejected_with_400(client, bad_orig):
    sub = "b4_bad_orig"
    resp = _post_event(
        client,
        {
            "business_id": "ignored",
            "language": "en",
            "event_type": "expense",
            "data": {
                "description": "hosting",
                "amount": 1200,
                "currency": "ETB",
                "original_amount": bad_orig,
                "original_currency": "USD",
            },
        },
        sub=sub,
    )
    assert resp.status_code == 400
    assert resp.json()["error"]["code"] == "VALIDATION_ERROR"


def test_direct_foreign_currency_without_exchange_rate_never_fabricates_fx(client):
    sub = "b4_no_fx"
    resp = _post_event(
        client,
        {
            "business_id": "ignored",
            "language": "en",
            "event_type": "sale",
            "data": {
                "item": "shoes",
                "quantity": 1,
                "amount": 50,
                "currency": "$",
            },
        },
        sub=sub,
    )
    assert resp.status_code == 201
    data = resp.json()["event"]["data"]
    assert data["amount"] == 50
    assert data["currency"] == "USD"
    assert "exchange_rate" not in data
    assert "original_amount" not in data


# ---------------------------------------------------------------------------
# Case 2: Near-miss typos in item names (unit + /api/v1/query)
# ---------------------------------------------------------------------------


def test_damerau_levenshtein_and_close_item_matcher_unit():
    assert damerau_levenshtein_distance("shirst", "shirts") == 1
    assert damerau_levenshtein_distance("shrt", "shirt") == 1
    assert damerau_levenshtein_distance("coffe", "coffee") == 1
    assert damerau_levenshtein_distance("tshrit", "tshirt") == 1

    # Single-word typos
    assert find_close_item_matches("shirst", ["shirts", "shoes"]) == ["shirts"]
    assert find_close_item_matches("shrt", ["shirts", "shoes"]) == ["shirts"]
    assert find_close_item_matches("coffe", ["coffee", "tea"]) == ["coffee"]
    assert find_close_item_matches("tshrit", ["t-shirt", "jeans"]) == ["t-shirt"]

    # Multi-word typos
    assert find_close_item_matches("blue shrt", ["blue shirts", "shoes"]) == ["blue shirts"]
    assert find_close_item_matches("blu shrt", ["blue shirts", "shoes"]) == ["blue shirts"]

    # Exact / singular-plural match always wins first
    assert find_close_item_matches("shirt", ["shirts", "blue shirts"]) == ["shirts"]

    # Ambiguous head-noun typo returns all matching candidates
    assert find_close_item_matches("shrt", ["blue shirts", "red shirts"]) == [
        "blue shirts",
        "red shirts",
    ]

    # False-positive guards
    assert find_close_item_matches("hats", ["cats", "shirts"]) == []
    assert find_close_item_matches("red shirts", ["blue shirts"]) == []
    assert find_close_item_matches("shorts", ["shirts"]) == []


def test_query_inventory_quantity_typo_resolution_and_false_positive_guards(client):
    sub = "b4_typo_single"

    for item, qty, amt in (
        ("blue shirts", 12, 6000),
        ("coffee", 25, 2500),
        ("t-shirt", 8, 2400),
        ("cats", 3, 900),
    ):
        assert (
            _post_event(
                client,
                {
                    "business_id": "ignored",
                    "language": "en",
                    "event_type": "purchase",
                    "data": {"item": item, "quantity": qty, "amount": amt, "currency": "ETB"},
                },
                sub=sub,
            ).status_code
            == 201
        )

    # 1. "how many blue shrt left?" -> resolves to "blue shirts"
    r1 = _post_query(client, "how many blue shrt left?", sub=sub)
    assert r1.status_code == 200
    b1 = r1.json()
    assert b1["query_type"] == "inventory_quantity"
    assert b1["result"] == {
        "item": "blue shirts",
        "quantity": 12,
        "in_inventory": True,
        "matched_from": "blue shrt",
    }
    assert b1["message"] == "Showing stock for blue shirts: you have 12 blue shirts left."

    # 2. "how many blu shrt left?" -> resolves to "blue shirts"
    r2 = _post_query(client, "how many blu shrt left?", sub=sub)
    assert r2.status_code == 200
    b2 = r2.json()
    assert b2["result"]["item"] == "blue shirts"
    assert b2["result"]["quantity"] == 12
    assert b2["result"]["in_inventory"] is True
    assert b2["result"]["matched_from"] == "blu shrt"

    # 3. "how many coffe left?" -> resolves to "coffee"
    r3 = _post_query(client, "how many coffe left?", sub=sub)
    assert r3.status_code == 200
    assert r3.json()["result"]["item"] == "coffee"
    assert r3.json()["result"]["quantity"] == 25
    assert r3.json()["result"]["matched_from"] == "coffe"

    # 4. "how many tshrit left?" -> resolves to "t-shirt"
    r4 = _post_query(client, "how many tshrit left?", sub=sub)
    assert r4.status_code == 200
    assert r4.json()["result"]["item"] == "t-shirt"
    assert r4.json()["result"]["quantity"] == 8
    assert r4.json()["result"]["matched_from"] == "tshrit"

    # 5. Non-typo unknown short word ("hats") must NOT match "cats" or "blue shirts"
    r_hats = _post_query(client, "how many hats left?", sub=sub)
    assert r_hats.status_code == 200
    assert r_hats.json()["result"] == {"item": "hats", "quantity": 0, "in_inventory": False}
    assert r_hats.json()["message"] == "You haven't added hats to your stock yet."

    # 6. Distinct color modifier ("red shirts") must NOT auto-resolve to "blue shirts"
    r_red = _post_query(client, "how many red shirts left?", sub=sub)
    assert r_red.status_code == 200
    assert r_red.json()["result"] == {"item": "red shirts", "quantity": 0, "in_inventory": False}
    assert r_red.json()["message"] == "You haven't added red shirts to your stock yet."


def test_query_single_word_typo_shirst_and_ambiguous_shrt(client):
    # Single-word stock "shirts" -> "how many shirst left?" resolves to "shirts"
    sub_one = "b4_typo_shirts"
    assert (
        _post_event(
            client,
            {
                "business_id": "ignored",
                "language": "en",
                "event_type": "purchase",
                "data": {"item": "shirts", "quantity": 15, "amount": 7500, "currency": "ETB"},
            },
            sub=sub_one,
        ).status_code
        == 201
    )

    resp = _post_query(client, "how many shirst left?", sub=sub_one)
    assert resp.status_code == 200
    body = resp.json()
    assert body["query_type"] == "inventory_quantity"
    assert body["result"] == {
        "item": "shirts",
        "quantity": 15,
        "in_inventory": True,
        "matched_from": "shirst",
    }
    assert body["message"] == "Showing stock for shirts: you have 15 shirts left."

    # Ambiguous typo: both "blue shirts" and "red shirts" in stock -> clarification
    sub_amb = "b4_typo_ambiguous"
    for item, qty in (("blue shirts", 10), ("red shirts", 7)):
        assert (
            _post_event(
                client,
                {
                    "business_id": "ignored",
                    "language": "en",
                    "event_type": "purchase",
                    "data": {"item": item, "quantity": qty, "amount": 5000, "currency": "ETB"},
                },
                sub=sub_amb,
            ).status_code
            == 201
        )

    amb = _post_query(client, "how many shrt left?", sub=sub_amb)
    assert amb.status_code == 400
    amb_body = amb.json()
    assert amb_body["status"] == "needs_clarification"
    assert "item" in amb_body["missing_fields"]
    assert 'I don\'t see "shrt" in your stock.' in amb_body["message"]
    assert "blue shirts" in amb_body["message"]
    assert "red shirts" in amb_body["message"]

    # Non-typo unknown item still uses existing message
    hats = _post_query(client, "how many hats left?", sub=sub_amb)
    assert hats.status_code == 200
    assert hats.json()["result"] == {"item": "hats", "quantity": 0, "in_inventory": False}
    assert hats.json()["message"] == "You haven't added hats to your stock yet."


def test_query_typo_fallback_for_inventory_value_sales_and_purchases(client):
    sub = "b4_typo_other_queries"
    today = business_today().isoformat()

    assert (
        _post_event(
            client,
            {
                "business_id": "ignored",
                "language": "en",
                "event_type": "purchase",
                "data": {"item": "blue shirts", "quantity": 10, "amount": 4000, "currency": "ETB", "date": today},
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
                "data": {"item": "blue shirts", "quantity": 3, "amount": 1800, "currency": "ETB", "date": today},
            },
            sub=sub,
        ).status_code
        == 201
    )

    # 1. inventory_value with unambiguous typo ("blue shrt")
    inv_val = _post_query(client, "What is my blue shrt inventory worth?", sub=sub)
    assert inv_val.status_code == 200
    iv_body = inv_val.json()
    assert iv_body["query_type"] == "inventory_value"
    assert iv_body["result"]["item"] == "blue shirts"
    assert iv_body["result"]["matched_from"] == "blue shrt"
    # 7 remaining * 400 unit cost = 2800 ETB
    assert iv_body["result"]["total"] == 2800

    # 2. sales_total with unambiguous typo ("blue shrt")
    sales_q = _post_query(client, "How many blue shrt did I sell today?", sub=sub)
    assert sales_q.status_code == 200
    sq_body = sales_q.json()
    assert sq_body["query_type"] == "sales_total"
    assert sq_body["result"]["item"] == "blue shirts"
    assert sq_body["result"]["matched_from"] == "blue shrt"
    assert sq_body["result"]["amount"] == 1800
    assert sq_body["result"]["quantity"] == 3

    # 3. purchases_total with unambiguous typo ("blue shrt")
    purch_q = _post_query(client, "How many blue shrt did I buy today?", sub=sub)
    assert purch_q.status_code == 200
    pq_body = purch_q.json()
    assert pq_body["query_type"] == "purchases_total"
    assert pq_body["result"]["item"] == "blue shirts"
    assert pq_body["result"]["matched_from"] == "blue shrt"
    assert pq_body["result"]["amount"] == 4000

    # Add "red shirts" so "shrt" becomes ambiguous across all three query types
    assert (
        _post_event(
            client,
            {
                "business_id": "ignored",
                "language": "en",
                "event_type": "purchase",
                "data": {"item": "red shirts", "quantity": 5, "amount": 2000, "currency": "ETB", "date": today},
            },
            sub=sub,
        ).status_code
        == 201
    )

    for question in (
        "What is my shrt inventory worth?",
        "How many shrt did I sell today?",
        "How many shrt did I buy today?",
    ):
        resp = _post_query(client, question, sub=sub)
        assert resp.status_code == 400, question
        body = resp.json()
        assert body["status"] == "needs_clarification"
        assert "item" in body["missing_fields"]
        assert "blue shirts" in body["message"]
        assert "red shirts" in body["message"]
