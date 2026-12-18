from __future__ import annotations

from datetime import date, datetime

import pytest

from app.business_time import BUSINESS_ZONE, business_today
from app.services.query import QueryIntent, parse_query
from app.services.units import UNIT_WORDS, is_unit_word
from tests.conftest import auth_headers


def _freeze_addis_day(monkeypatch, day: date) -> None:
    frozen = datetime(day.year, day.month, day.day, 12, 0, tzinfo=BUSINESS_ZONE)
    monkeypatch.setattr("app.business_time.business_now", lambda: frozen)


def _post_event(client, payload: dict, *, sub: str = "b5_user"):
    return client.post(
        "/api/v1/events",
        json=payload,
        headers=auth_headers(sub),
    )


def _post_query(client, query: str, *, sub: str = "b5_user", language: str = "en"):
    return client.post(
        "/api/v1/query",
        json={"business_id": "ignored", "language": language, "query": query},
        headers=auth_headers(sub),
    )


# ---------------------------------------------------------------------------
# Task 1: business_summary & timeless total queries (unit + API)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "expected_period"),
    [
        ("show my summary", "all"),
        ("my summary", "all"),
        ("summary", "all"),
        ("business summary", "all"),
        ("give me a summary", "all"),
        ("business overview", "all"),
        ("show my report", "all"),
        ("summary today", "today"),
        ("show my summary today", "today"),
        ("summary yesterday", "yesterday"),
        ("summary this week", "week"),
        ("summary last week", "last_week"),
        ("summary this month", "month"),
        ("summary last month", "last_month"),
        ("summary all time", "all"),
        ("show my summary all time", "all"),
        ("summary all-time", "all"),
        ("summary overall", "all"),
        ("summary so far", "all"),
        ("lifetime summary", "all"),
        ("summary ever", "all"),
    ],
)
def test_parse_query_business_summary_variants(text: str, expected_period: str):
    intent = parse_query(text)
    assert intent == QueryIntent(query_type="business_summary", period_kind=expected_period)


@pytest.mark.parametrize(
    ("text", "expected_type", "expected_period"),
    [
        ("say my spending", "expenses_total", "all"),
        ("what are my sales?", "sales_total", "all"),
        ("show my expenses", "expenses_total", "all"),
        ("my total spending", "expenses_total", "all"),
        ("how much did I spend?", "expenses_total", "all"),
        ("say my spending all time", "expenses_total", "all"),
        ("my sales all time", "sales_total", "all"),
        ("my sales all-time", "sales_total", "all"),
        ("total sales overall", "sales_total", "all"),
        ("how much did I sell so far?", "sales_total", "all"),
        ("total spending lifetime", "expenses_total", "all"),
        ("how much did I spend ever?", "expenses_total", "all"),
        # Specific single metric overrides generic summary/report keywords
        ("sales report today", "sales_total", "today"),
        ("expense summary this week", "expenses_total", "week"),
        ("profit summary this month", "profit", "month"),
    ],
)
def test_parse_query_timeless_totals_and_metric_precedence(
    text: str, expected_type: str, expected_period: str
):
    intent = parse_query(text)
    assert intent.query_type == expected_type
    assert intent.period_kind == expected_period
    assert intent.item is None


def test_reserved_words_not_misparsed_as_items():
    known = ["summary", "spending", "time", "overall", "lifetime", "ever", "coffee"]
    for text, expected_type in (
        ("show my summary", "business_summary"),
        ("say my spending", "expenses_total"),
        ("my sales all time", "sales_total"),
        ("my sales overall", "sales_total"),
        ("my sales lifetime", "sales_total"),
        ("my sales ever", "sales_total"),
    ):
        intent = parse_query(text, known_items=known)
        assert intent.query_type == expected_type
        assert intent.item is None


def test_business_summary_across_all_periods(client, monkeypatch):
    # Thursday 2026-10-08:
    # today:      2026-10-08
    # yesterday:  2026-10-07
    # this week:  2026-10-05 .. 2026-10-08
    # last week:  2026-09-28 .. 2026-10-04
    # this month: 2026-10-01 .. 2026-10-08
    # last month: 2026-09-01 .. 2026-09-30
    _freeze_addis_day(monkeypatch, date(2026, 10, 8))
    sub = "b5_summary_periods"

    seed_events = [
        # Today (2026-10-08)
        ("sale", {"item": "coffee", "quantity": 2, "amount": 500, "currency": "ETB", "date": "2026-10-08"}),
        ("expense", {"description": "delivery", "amount": 200, "currency": "ETB", "date": "2026-10-08"}),
        ("purchase", {"item": "coffee", "quantity": 10, "amount": 1000, "currency": "ETB", "date": "2026-10-08"}),
        # Yesterday (2026-10-07, also this week & this month)
        ("sale", {"item": "tea", "quantity": 3, "amount": 300, "currency": "ETB", "date": "2026-10-07"}),
        ("expense", {"description": "snacks", "amount": 100, "currency": "ETB", "date": "2026-10-07"}),
        ("purchase", {"item": "tea", "quantity": 5, "amount": 400, "currency": "ETB", "date": "2026-10-07"}),
        # Earlier this month, outside this week (2026-10-02, also in last week)
        ("sale", {"item": "sugar", "quantity": 1, "amount": 150, "currency": "ETB", "date": "2026-10-02"}),
        ("expense", {"description": "rent", "amount": 500, "currency": "ETB", "date": "2026-10-02"}),
        ("purchase", {"item": "sugar", "quantity": 4, "amount": 250, "currency": "ETB", "date": "2026-10-02"}),
        # Older month (2026-09-15, last month & all-time)
        ("sale", {"item": "coffee", "quantity": 4, "amount": 800, "currency": "ETB", "date": "2026-09-15"}),
        ("expense", {"description": "power", "amount": 350, "currency": "ETB", "date": "2026-09-15"}),
        ("purchase", {"item": "coffee", "quantity": 8, "amount": 900, "currency": "ETB", "date": "2026-09-15"}),
    ]
    for event_type, data in seed_events:
        resp = _post_event(
            client,
            {"business_id": "ignored", "language": "en", "event_type": event_type, "data": data},
            sub=sub,
        )
        assert resp.status_code == 201, resp.text

    # 1. Today
    r_today = _post_query(client, "show my summary today", sub=sub)
    assert r_today.status_code == 200
    b_today = r_today.json()
    assert b_today["query_type"] == "business_summary"
    assert b_today["result"] == {
        "sales": 500,
        "expenses": 200,
        "purchases": 1000,
        "currency": "ETB",
        "sales_count": 1,
        "expenses_count": 1,
        "purchases_count": 1,
        "period": {"start": "2026-10-08", "end": "2026-10-08"},
    }
    assert b_today["message"] == "Summary for today: sales 500 ETB, expenses 200 ETB, purchases 1,000 ETB."

    # 2. Yesterday
    r_yest = _post_query(client, "summary yesterday", sub=sub)
    assert r_yest.status_code == 200
    b_yest = r_yest.json()
    assert b_yest["query_type"] == "business_summary"
    assert b_yest["result"] == {
        "sales": 300,
        "expenses": 100,
        "purchases": 400,
        "currency": "ETB",
        "sales_count": 1,
        "expenses_count": 1,
        "purchases_count": 1,
        "period": {"start": "2026-10-07", "end": "2026-10-07"},
    }
    assert b_yest["message"] == "Summary for yesterday: sales 300 ETB, expenses 100 ETB, purchases 400 ETB."

    # 3. This week (Oct 5..Oct 8: today + yesterday)
    r_week = _post_query(client, "summary this week", sub=sub)
    assert r_week.status_code == 200
    b_week = r_week.json()
    assert b_week["query_type"] == "business_summary"
    assert b_week["result"] == {
        "sales": 800,
        "expenses": 300,
        "purchases": 1400,
        "currency": "ETB",
        "sales_count": 2,
        "expenses_count": 2,
        "purchases_count": 2,
        "period": {"start": "2026-10-05", "end": "2026-10-08"},
    }
    assert b_week["message"] == "Summary for this week: sales 800 ETB, expenses 300 ETB, purchases 1,400 ETB."

    # 4. This month (Oct 1..Oct 8: today + yesterday + Oct 2)
    r_month = _post_query(client, "summary this month", sub=sub)
    assert r_month.status_code == 200
    b_month = r_month.json()
    assert b_month["query_type"] == "business_summary"
    assert b_month["result"] == {
        "sales": 950,
        "expenses": 800,
        "purchases": 1650,
        "currency": "ETB",
        "sales_count": 3,
        "expenses_count": 3,
        "purchases_count": 3,
        "period": {"start": "2026-10-01", "end": "2026-10-08"},
    }
    assert b_month["message"] == "Summary for this month: sales 950 ETB, expenses 800 ETB, purchases 1,650 ETB."

    # 5. All time & no-period ("show my summary", "show my summary all time")
    for q in ("show my summary", "show my summary all time", "my summary", "business summary"):
        r_all = _post_query(client, q, sub=sub)
        assert r_all.status_code == 200, q
        b_all = r_all.json()
        assert b_all["query_type"] == "business_summary"
        assert "period" not in b_all["result"]
        assert b_all["result"] == {
            "sales": 1750,
            "expenses": 1150,
            "purchases": 2550,
            "currency": "ETB",
            "sales_count": 4,
            "expenses_count": 4,
            "purchases_count": 4,
        }
        assert (
            b_all["message"]
            == "All-time summary: sales 1,750 ETB, expenses 1,150 ETB, purchases 2,550 ETB."
        )


def test_business_summary_nets_sale_returns_and_handles_empty_and_mixed_currency(client):
    today = business_today().isoformat()

    # Empty business defaults to ETB and zeros
    empty_resp = _post_query(client, "show my summary", sub="b5_empty_biz")
    assert empty_resp.status_code == 200
    empty_body = empty_resp.json()
    assert empty_body["query_type"] == "business_summary"
    assert empty_body["result"] == {
        "sales": 0,
        "expenses": 0,
        "purchases": 0,
        "currency": "ETB",
        "sales_count": 0,
        "expenses_count": 0,
        "purchases_count": 0,
    }
    assert empty_body["message"] == "All-time summary: sales 0 ETB, expenses 0 ETB, purchases 0 ETB."

    # Netting sale_return against sales
    sub = "b5_summary_returns"
    for event_type, data in (
        ("purchase", {"item": "shirts", "quantity": 10, "amount": 2000, "currency": "ETB", "date": today}),
        ("sale", {"item": "shirts", "quantity": 4, "amount": 1200.50, "currency": "ETB", "date": today}),
        ("sale", {"item": "shirts", "quantity": 1, "amount": 300, "currency": "ETB", "date": today}),
        ("sale_return", {"item": "shirts", "quantity": 1, "amount": 300.25, "currency": "ETB", "date": today}),
        ("expense", {"description": "transport", "amount": 150.75, "currency": "ETB", "date": today}),
    ):
        assert (
            _post_event(
                client,
                {"business_id": "ignored", "language": "en", "event_type": event_type, "data": data},
                sub=sub,
            ).status_code
            == 201
        )

    resp = _post_query(client, "summary today", sub=sub)
    assert resp.status_code == 200
    body = resp.json()
    assert body["query_type"] == "business_summary"
    # Net sales: 1200.50 + 300 - 300.25 = 1200.25
    assert body["result"]["sales"] == 1200.25
    assert body["result"]["expenses"] == 150.75
    assert body["result"]["purchases"] == 2000
    assert body["result"]["currency"] == "ETB"
    assert body["result"]["sales_count"] == 2
    assert body["result"]["expenses_count"] == 1
    assert body["result"]["purchases_count"] == 1
    assert (
        body["message"]
        == "Summary for today: sales 1,200.25 ETB, expenses 150.75 ETB, purchases 2,000 ETB."
    )

    # Mixed currency across summary events -> 400 needs_clarification on currency
    assert (
        _post_event(
            client,
            {
                "business_id": "ignored",
                "language": "en",
                "event_type": "expense",
                "data": {"description": "hosting", "amount": 20, "currency": "USD", "date": today},
            },
            sub=sub,
        ).status_code
        == 201
    )
    mixed = _post_query(client, "summary today", sub=sub)
    assert mixed.status_code == 400
    assert mixed.json()["status"] == "needs_clarification"
    assert "currency" in mixed.json()["missing_fields"]


def test_timeless_total_queries_api_e2e(client):
    sub = "b5_timeless_totals"
    for event_type, data in (
        ("sale", {"item": "coffee", "quantity": 2, "amount": 400, "currency": "ETB", "date": "2025-01-10"}),
        ("sale", {"item": "tea", "quantity": 3, "amount": 600, "currency": "ETB", "date": "2026-02-15"}),
        ("expense", {"description": "rent", "amount": 1500, "currency": "ETB", "date": "2025-01-10"}),
        ("expense", {"description": "wifi", "amount": 500, "currency": "ETB", "date": "2026-02-15"}),
    ):
        assert (
            _post_event(
                client,
                {"business_id": "ignored", "language": "en", "event_type": event_type, "data": data},
                sub=sub,
            ).status_code
            == 201
        )

    for q in (
        "say my spending",
        "show my expenses",
        "my total spending",
        "how much did I spend?",
        "say my spending all time",
    ):
        resp = _post_query(client, q, sub=sub)
        assert resp.status_code == 200, q
        body = resp.json()
        assert body["query_type"] == "expenses_total"
        assert body["result"]["amount"] == 2000
        assert "period" not in body["result"]
        assert body["message"] == "You spent 2,000 ETB."

    for q in ("what are my sales?", "my sales all time"):
        resp = _post_query(client, q, sub=sub)
        assert resp.status_code == 200, q
        body = resp.json()
        assert body["query_type"] == "sales_total"
        assert body["result"]["amount"] == 1000
        assert "period" not in body["result"]
        assert body["message"] == "You sold 1,000 ETB."


# ---------------------------------------------------------------------------
# Task 2: Expanded unit words in app/services/units.py
# ---------------------------------------------------------------------------

NEW_UNIT_WORDS = [
    "crate",
    "crates",
    "sack",
    "sacks",
    "tray",
    "trays",
    "case",
    "cases",
    "bale",
    "bales",
    "gross",
    "ደርዘን",
    "ካርቶን",
    "ሳጥን",
    "ጆንያ",
    "እሽግ",
]


@pytest.mark.parametrize("word", NEW_UNIT_WORDS)
def test_new_unit_words_recognized_by_units_module(word: str):
    assert word in UNIT_WORDS
    assert is_unit_word(word) is True
    assert is_unit_word(f"  {word.upper()}  ") is True


@pytest.mark.parametrize("unit_item", ["crate", "sack", "tray", "case", "bale", "gross", "ደርዘን", "ካርቶን", "ሳጥን", "ጆንያ", "እሽግ"])
def test_new_unit_words_rejected_as_bare_sale_item_names(client, unit_item: str):
    sub = "b5_unit_guard"
    resp = _post_event(
        client,
        {
            "business_id": "ignored",
            "language": "en",
            "event_type": "sale",
            "data": {"item": unit_item, "quantity": 2, "amount": 500, "currency": "ETB"},
        },
        sub=sub,
    )
    assert resp.status_code == 400, unit_item
    body = resp.json()
    assert body["status"] == "needs_clarification"
    assert "item" in body["missing_fields"]


@pytest.mark.parametrize("unit_item", ["crates", "sacks", "ደርዘን", "ጆንያ"])
def test_new_unit_words_rejected_as_bare_inventory_adjustment_item_names(client, unit_item: str):
    sub = "b5_unit_guard_adj"
    resp = _post_event(
        client,
        {
            "business_id": "ignored",
            "language": "en",
            "event_type": "inventory_adjustment",
            "data": {"item": unit_item, "quantity": -1, "reason": "damaged"},
        },
        sub=sub,
    )
    assert resp.status_code == 400, unit_item
    body = resp.json()
    assert body["status"] == "needs_clarification"
    assert "item" in body["missing_fields"]


def test_stocked_unit_word_item_remains_sellable(client):
    # If a merchant actually stocks an item named "crate" via purchase, selling it still works.
    sub = "b5_stocked_crate"
    assert (
        _post_event(
            client,
            {
                "business_id": "ignored",
                "language": "en",
                "event_type": "purchase",
                "data": {"item": "crate", "quantity": 5, "amount": 2500, "currency": "ETB"},
            },
            sub=sub,
        ).status_code
        == 201
    )
    sale = _post_event(
        client,
        {
            "business_id": "ignored",
            "language": "en",
            "event_type": "sale",
            "data": {"item": "crate", "quantity": 1, "amount": 700, "currency": "ETB"},
        },
        sub=sub,
    )
    assert sale.status_code == 201
