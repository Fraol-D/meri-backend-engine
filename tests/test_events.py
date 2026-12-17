from sqlalchemy import func, select

from app.models import Event


from tests.conftest import auth_headers


def post_event(client, payload, headers=None):
    if headers is None:
        sub = payload.get("business_id", "test_user") if isinstance(payload, dict) else "test_user"
        headers = auth_headers(sub)
    return client.post("/api/v1/events", json=payload, headers=headers)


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


SALE = {
    "business_id": "business_123",
    "language": "en",
    "event_type": "sale",
    "data": {
        "item": "shirts",
        "quantity": 3,
        "amount": 900,
        "currency": "ETB",
        "customer": None,
        "date": "2026-09-17",
    },
}


def test_valid_sale_is_persisted(client, session_factory):
    response = post_event(client, SALE)
    assert response.status_code == 201
    body = response.json()
    assert body["success"] is True
    assert body["event"]["event_type"] == "sale"
    assert body["event"]["id"].startswith("event_")
    assert body["event"]["data"]["item"] == "shirts"
    assert body["event"]["data"]["quantity"] == 3
    assert body["event"]["data"]["amount"] == 900
    assert body["event"]["data"]["currency"] == "ETB"
    assert body["event"]["data"]["date"] == "2026-09-17"
    assert "Sale recorded successfully" in body["message"]

    stored = load_event(session_factory, body["event"]["id"])
    assert stored is not None
    assert stored.business_id == "biz_business_123"
    assert stored.event_type == "sale"
    assert stored.language == "en"
    assert stored.data["item"] == "shirts"
    assert stored.created_at is not None


def test_invalid_sale_missing_item_is_rejected(client, session_factory):
    payload = {
        "business_id": "business_123",
        "language": "en",
        "event_type": "sale",
        "data": {"quantity": 3, "amount": 900, "currency": "ETB"},
    }
    response = post_event(client, payload)
    assert response.status_code == 400
    body = response.json()
    assert body["success"] is False
    assert body["status"] == "needs_clarification"
    assert "item" in body["missing_fields"]
    assert event_count(session_factory) == 0


def test_valid_expense(client, session_factory):
    response = post_event(
        client,
        {
            "business_id": "business_123",
            "language": "en",
            "event_type": "expense",
            "data": {
                "description": "transportation",
                "amount": 2000,
                "currency": "ETB",
                "category": "transportation",
                "date": "2026-09-17",
            },
        },
    )
    assert response.status_code == 201
    body = response.json()
    assert body["event"]["event_type"] == "expense"
    assert body["event"]["data"]["description"] == "transportation"
    assert body["event"]["data"]["amount"] == 2000
    assert load_event(session_factory, body["event"]["id"]) is not None


def test_valid_purchase_preserves_inventory_fields(client, session_factory):
    response = post_event(
        client,
        {
            "business_id": "shop_a",
            "language": "en",
            "event_type": "purchase",
            "data": {
                "item": "shirts",
                "quantity": 20,
                "amount": 8000,
                "currency": "ETB",
                "supplier": None,
                "date": "2026-09-17",
            },
        },
    )
    assert response.status_code == 201
    body = response.json()
    assert body["event"]["event_type"] == "purchase"
    stored = load_event(session_factory, body["event"]["id"])
    assert stored is not None
    assert stored.business_id == "biz_shop_a"
    assert stored.data["item"] == "shirts"
    assert stored.data["quantity"] == 20
    assert stored.data["amount"] == 8000


def test_valid_inventory_adjustment(client, session_factory):
    response = post_event(
        client,
        {
            "business_id": "business_123",
            "language": "en",
            "event_type": "inventory_adjustment",
            "data": {
                "item": "shirts",
                "quantity": -2,
                "reason": "damaged",
                "date": "2026-09-17",
            },
        },
    )
    assert response.status_code == 201
    body = response.json()
    assert body["event"]["data"]["quantity"] == -2
    assert body["event"]["data"]["reason"] == "damaged"
    stored = load_event(session_factory, body["event"]["id"])
    assert stored is not None
    assert stored.event_type == "inventory_adjustment"


def test_valid_customer_debt(client, session_factory):
    response = post_event(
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
    assert response.status_code == 201
    body = response.json()
    assert body["event"]["event_type"] == "customer_debt"
    assert body["event"]["data"]["direction"] == "owed_to_business"
    assert body["event"]["data"]["customer"] == "Hana"
    assert "Hana owes 600 ETB" in body["message"]
    stored = load_event(session_factory, body["event"]["id"])
    assert stored is not None
    assert stored.data["direction"] == "owed_to_business"


def test_unsupported_event_type(client, session_factory):
    response = post_event(
        client,
        {
            "business_id": "business_123",
            "language": "en",
            "event_type": "payroll",
            "data": {"amount": 100},
        },
    )
    assert response.status_code == 400
    body = response.json()
    assert body["success"] is False
    assert body["error"]["code"] == "VALIDATION_ERROR"
    assert "Unsupported event_type" in body["error"]["message"]
    assert event_count(session_factory) == 0


def test_missing_required_sale_amount(client, session_factory):
    response = post_event(
        client,
        {
            "business_id": "business_123",
            "language": "en",
            "event_type": "sale",
            "data": {
                "item": "shirts",
                "quantity": 3,
                "date": "2026-09-17",
            },
        },
    )
    assert response.status_code == 400
    body = response.json()
    assert body["success"] is False
    assert body["status"] == "needs_clarification"
    assert "amount" in body["missing_fields"]
    assert body["error"]["code"] == "NEEDS_CLARIFICATION"
    assert event_count(session_factory) == 0


def test_invalid_amount(client, session_factory):
    response = post_event(
        client,
        {
            "business_id": "business_123",
            "language": "en",
            "event_type": "sale",
            "data": {
                "item": "shirts",
                "quantity": 3,
                "amount": 0,
                "currency": "ETB",
                "date": "2026-09-17",
            },
        },
    )
    assert response.status_code == 400
    body = response.json()
    assert body["error"]["code"] == "VALIDATION_ERROR"
    assert "greater than zero" in body["error"]["message"]
    assert event_count(session_factory) == 0


def test_invalid_quantity(client, session_factory):
    response = post_event(
        client,
        {
            "business_id": "business_123",
            "language": "en",
            "event_type": "purchase",
            "data": {
                "item": "shirts",
                "quantity": -5,
                "amount": 8000,
                "currency": "ETB",
                "date": "2026-09-17",
            },
        },
    )
    assert response.status_code == 400
    body = response.json()
    assert body["error"]["code"] == "VALIDATION_ERROR"
    assert "greater than zero" in body["error"]["message"]
    assert event_count(session_factory) == 0


def test_zero_inventory_adjustment_quantity_rejected(client, session_factory):
    response = post_event(
        client,
        {
            "business_id": "business_123",
            "language": "en",
            "event_type": "inventory_adjustment",
            "data": {
                "item": "shirts",
                "quantity": 0,
                "reason": "noop",
                "date": "2026-09-17",
            },
        },
    )
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "VALIDATION_ERROR"
    assert event_count(session_factory) == 0


def test_invalid_debt_direction(client, session_factory):
    response = post_event(
        client,
        {
            "business_id": "business_123",
            "language": "en",
            "event_type": "customer_debt",
            "data": {
                "customer": "Hana",
                "amount": 600,
                "currency": "ETB",
                "direction": "maybe",
                "date": "2026-09-17",
            },
        },
    )
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "VALIDATION_ERROR"
    assert event_count(session_factory) == 0


def test_missing_business_id(client, session_factory):
    response = post_event(
        client,
        {
            "language": "en",
            "event_type": "sale",
            "data": {"item": "shirts", "quantity": 1, "amount": 100},
        },
    )
    assert response.status_code == 400
    assert response.json()["success"] is False
    assert event_count(session_factory) == 0


def test_business_id_is_not_hard_coded(client, session_factory):
    first = post_event(
        client,
        {
            "business_id": "shop_one",
            "language": "en",
            "event_type": "expense",
            "data": {"description": "rent", "amount": 100, "currency": "ETB"},
        },
    )
    second = post_event(
        client,
        {
            "business_id": "shop_two",
            "language": "am",
            "event_type": "expense",
            "data": {"description": "rent", "amount": 200, "currency": "ETB"},
        },
    )
    assert first.status_code == 201
    assert second.status_code == 201
    assert load_event(session_factory, first.json()["event"]["id"]).business_id == "biz_shop_one"
    assert load_event(session_factory, second.json()["event"]["id"]).business_id == "biz_shop_two"
    assert load_event(session_factory, second.json()["event"]["id"]).language == "am"


def _instrumented_session_factory(session_factory, *, fail_on: str | None = None):
    stats = {"commits": 0, "rollbacks": 0, "closed": 0}
    sessions = []

    def make_session():
        session = session_factory()
        sessions.append(session)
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

    return make_session, stats, sessions


def test_commit_failure_returns_500_without_success_body(session_factory, monkeypatch):
    import app.db as db_module
    from fastapi.testclient import TestClient
    from app.main import app

    failing_factory, stats, _sessions = _instrumented_session_factory(
        session_factory, fail_on="commit"
    )
    monkeypatch.setattr(db_module, "SessionLocal", failing_factory)
    monkeypatch.setattr(app, "dependency_overrides", {})

    with TestClient(app, raise_server_exceptions=False) as test_client:
        response = post_event(test_client, SALE)

    assert response.status_code == 500
    body = response.json()
    assert body.get("success") is False
    assert "event" not in body
    assert body["error"]["code"] == "PERSISTENCE_ERROR"
    assert "simulated DB commit failure" not in response.text
    assert stats["commits"] == 1
    assert stats["rollbacks"] >= 1
    assert stats["closed"] == 1
    assert event_count(session_factory) == 0


def test_flush_failure_returns_500_and_closes_session(session_factory, monkeypatch):
    import app.db as db_module
    from fastapi.testclient import TestClient
    from app.main import app

    failing_factory, stats, _sessions = _instrumented_session_factory(
        session_factory, fail_on="flush"
    )
    monkeypatch.setattr(db_module, "SessionLocal", failing_factory)
    monkeypatch.setattr(app, "dependency_overrides", {})

    with TestClient(app, raise_server_exceptions=False) as test_client:
        response = post_event(test_client, SALE)

    assert response.status_code == 500
    body = response.json()
    assert body.get("success") is False
    assert "event" not in body
    assert body["error"]["code"] == "PERSISTENCE_ERROR"
    assert "simulated DB flush failure" not in response.text
    assert stats["commits"] == 0
    assert stats["rollbacks"] >= 1
    assert stats["closed"] == 1
    assert event_count(session_factory) == 0


def test_successful_event_commits_once_and_closes_session(session_factory, monkeypatch):
    import app.db as db_module
    from fastapi.testclient import TestClient
    from app.main import app

    tracked_factory, stats, _sessions = _instrumented_session_factory(session_factory)
    monkeypatch.setattr(db_module, "SessionLocal", tracked_factory)
    monkeypatch.setattr(app, "dependency_overrides", {})

    with TestClient(app) as test_client:
        response = post_event(test_client, SALE)

    assert response.status_code == 201
    assert stats["commits"] == 1
    assert stats["rollbacks"] == 0
    assert stats["closed"] == 1
    assert event_count(session_factory) == 1
    assert load_event(session_factory, response.json()["event"]["id"]) is not None


def test_idempotency_key_replays_original_event_without_duplicating(client, session_factory):
    headers = {**auth_headers("business_123"), "Idempotency-Key": "sale-req-1"}
    first = post_event(client, SALE, headers=headers)
    second = post_event(client, SALE, headers=headers)

    assert first.status_code == 201
    assert second.status_code == 201
    assert second.json() == first.json()
    assert first.json()["event"]["id"].startswith("event_")
    assert event_count(session_factory) == 1


def test_idempotency_key_conflict_on_different_payload_returns_409(client, session_factory):
    headers = {**auth_headers("business_123"), "Idempotency-Key": "sale-req-conflict"}
    first = post_event(client, SALE, headers=headers)
    assert first.status_code == 201

    modified_sale = {
        **SALE,
        "data": {**SALE["data"], "amount": 1200},
    }
    second = post_event(client, modified_sale, headers=headers)
    assert second.status_code == 409
    body = second.json()
    assert body["success"] is False
    assert body["error"]["code"] == "IDEMPOTENCY_CONFLICT"
    assert event_count(session_factory) == 1
    assert load_event(session_factory, first.json()["event"]["id"]).data["amount"] == 900


def test_idempotency_key_is_scoped_per_business(client, session_factory):
    first = post_event(
        client,
        {**SALE, "business_id": "shop_alpha"},
        headers={**auth_headers("shop_alpha"), "Idempotency-Key": "shared-key-1"},
    )
    second = post_event(
        client,
        {**SALE, "business_id": "shop_beta"},
        headers={**auth_headers("shop_beta"), "Idempotency-Key": "shared-key-1"},
    )

    assert first.status_code == 201
    assert second.status_code == 201
    assert first.json()["event"]["id"] != second.json()["event"]["id"]
    assert event_count(session_factory) == 2


def test_blank_idempotency_key_is_rejected(client, session_factory):
    headers = {**auth_headers("business_123"), "Idempotency-Key": "   "}
    response = post_event(client, SALE, headers=headers)

    assert response.status_code == 400
    assert response.json()["error"]["code"] == "VALIDATION_ERROR"
    assert event_count(session_factory) == 0


def test_idempotency_key_recovers_from_concurrent_integrity_error(session_factory, monkeypatch):
    import app.db as db_module
    from fastapi.testclient import TestClient
    from app.main import app

    headers = {**auth_headers("business_123"), "Idempotency-Key": "race-key-1"}

    # Seed the winning event first.
    monkeypatch.setattr(db_module, "SessionLocal", session_factory)
    monkeypatch.setattr(app, "dependency_overrides", {})
    with TestClient(app) as test_client:
        first = post_event(test_client, SALE, headers=headers)
    assert first.status_code == 201

    # Simulate a concurrent request whose pre-check db.get misses the row,
    # causing an IntegrityError on insert/flush that must recover via rollback + re-read.
    miss_once = {"done": False}

    def racing_session_factory():
        session = session_factory()
        original_get = session.get

        def get_with_initial_miss(entity, ident, *args, **kwargs):
            if not miss_once["done"]:
                miss_once["done"] = True
                return None
            return original_get(entity, ident, *args, **kwargs)

        session.get = get_with_initial_miss
        return session

    monkeypatch.setattr(db_module, "SessionLocal", racing_session_factory)
    with TestClient(app) as test_client:
        second = post_event(test_client, SALE, headers=headers)

    assert second.status_code == 201
    assert second.json() == first.json()
    assert event_count(session_factory) == 1


def test_idempotency_key_allows_retry_after_commit_failure(session_factory, monkeypatch):
    import app.db as db_module
    from fastapi.testclient import TestClient
    from app.main import app

    headers = {**auth_headers("business_123"), "Idempotency-Key": "retry-after-fail"}
    failing_factory, _stats, _sessions = _instrumented_session_factory(
        session_factory, fail_on="commit"
    )
    monkeypatch.setattr(db_module, "SessionLocal", failing_factory)
    monkeypatch.setattr(app, "dependency_overrides", {})

    with TestClient(app, raise_server_exceptions=False) as test_client:
        failed = post_event(test_client, SALE, headers=headers)

    assert failed.status_code == 500
    assert failed.json()["error"]["code"] == "PERSISTENCE_ERROR"
    assert event_count(session_factory) == 0

    monkeypatch.setattr(db_module, "SessionLocal", session_factory)
    with TestClient(app) as test_client:
        retried = post_event(test_client, SALE, headers=headers)

    assert retried.status_code == 201
    assert event_count(session_factory) == 1


def test_non_finite_absurd_numbers_and_booleans_are_rejected(client, session_factory):
    bad_amounts = ["inf", "-inf", "Infinity", "-Infinity", "NaN", "nan", "1e999", 1000000000001, True, False]
    for bad in bad_amounts:
        response = post_event(
            client,
            {
                "business_id": "bounds_shop",
                "language": "en",
                "event_type": "sale",
                "data": {"item": "shirts", "quantity": 1, "amount": bad, "currency": "ETB"},
            },
        )
        assert response.status_code == 400, f"expected 400 for amount={bad!r}"
        assert response.json()["error"]["code"] == "VALIDATION_ERROR"

    bad_quantities = ["inf", "-inf", "Infinity", "NaN", "1e999", 1000000001, True, False]
    for bad in bad_quantities:
        response = post_event(
            client,
            {
                "business_id": "bounds_shop",
                "language": "en",
                "event_type": "purchase",
                "data": {"item": "shirts", "quantity": bad, "amount": 100, "currency": "ETB"},
            },
        )
        assert response.status_code == 400, f"expected 400 for quantity={bad!r}"
        assert response.json()["error"]["code"] == "VALIDATION_ERROR"

    bad_adj = post_event(
        client,
        {
            "business_id": "bounds_shop",
            "language": "en",
            "event_type": "inventory_adjustment",
            "data": {"item": "shirts", "quantity": -1000000001, "reason": "recount"},
        },
    )
    assert bad_adj.status_code == 400
    assert bad_adj.json()["error"]["code"] == "VALIDATION_ERROR"
    assert event_count(session_factory) == 0

    # Boundary values at the exact limits are accepted
    ok_max = post_event(
        client,
        {
            "business_id": "bounds_shop",
            "language": "en",
            "event_type": "purchase",
            "data": {
                "item": "shirts",
                "quantity": 1000000000,
                "amount": 1000000000000,
                "currency": "ETB",
            },
        },
    )
    assert ok_max.status_code == 201


def test_unit_word_rejected_in_sale_and_inventory_adjustment(client, session_factory):
    # Without any stock, generic clarification is returned
    no_stock_sale = post_event(
        client,
        {
            "business_id": "unit_shop",
            "language": "en",
            "event_type": "sale",
            "data": {"item": "pair", "quantity": 5, "amount": 30000, "currency": "ETB"},
        },
    )
    assert no_stock_sale.status_code == 400
    body = no_stock_sale.json()
    assert body["status"] == "needs_clarification"
    assert "item" in body["missing_fields"]
    assert "Which item did you sell?" in body["message"]
    assert event_count(session_factory) == 0

    # Stock 6 items; unit-word rejection should list at most 5 stocked items
    for name in ("Belts", "Caps", "Hats", "Jackets", "Shirts", "Shoes"):
        r = post_event(
            client,
            {
                "business_id": "unit_shop",
                "language": "en",
                "event_type": "purchase",
                "data": {"item": name, "quantity": 10, "amount": 1000, "currency": "ETB"},
            },
        )
        assert r.status_code == 201

    before_count = event_count(session_factory)
    bad_sale = post_event(
        client,
        {
            "business_id": "unit_shop",
            "language": "en",
            "event_type": "sale",
            "data": {"item": "Pairs", "quantity": 2, "amount": 500, "currency": "ETB"},
        },
    )
    assert bad_sale.status_code == 400
    bad_sale_body = bad_sale.json()
    assert bad_sale_body["status"] == "needs_clarification"
    assert "item" in bad_sale_body["missing_fields"]
    assert "Belts" in bad_sale_body["message"]
    assert "Shoes" not in bad_sale_body["message"]  # 6th item alphabetically, capped at 5
    assert event_count(session_factory) == before_count

    bad_adj = post_event(
        client,
        {
            "business_id": "unit_shop",
            "language": "en",
            "event_type": "inventory_adjustment",
            "data": {"item": "pcs", "quantity": -1, "reason": "damaged"},
        },
    )
    assert bad_adj.status_code == 400
    assert bad_adj.json()["status"] == "needs_clarification"
    assert "item" in bad_adj.json()["missing_fields"]
    assert event_count(session_factory) == before_count

    # If the business actually stocks an item with that exact unit-word name, selling it is allowed
    stock_box = post_event(
        client,
        {
            "business_id": "unit_shop",
            "language": "en",
            "event_type": "purchase",
            "data": {"item": "box", "quantity": 15, "amount": 750, "currency": "ETB"},
        },
    )
    assert stock_box.status_code == 201

    sell_box = post_event(
        client,
        {
            "business_id": "unit_shop",
            "language": "en",
            "event_type": "sale",
            "data": {"item": "boxes", "quantity": 3, "amount": 300, "currency": "ETB"},
        },
    )
    assert sell_box.status_code == 201


def test_sale_keeps_optional_unit_key_and_case_singular_plural_stock(client):
    assert post_event(
        client,
        {
            "business_id": "shoes_shop",
            "language": "en",
            "event_type": "purchase",
            "data": {"item": "Shoes", "quantity": 34, "amount": 153000, "currency": "ETB"},
        },
    ).status_code == 201

    sale_resp = post_event(
        client,
        {
            "business_id": "shoes_shop",
            "language": "en",
            "event_type": "sale",
            "data": {"item": "shoe", "quantity": 2, "amount": 12000, "currency": "ETB", "unit": "pair"},
        },
    )
    assert sale_resp.status_code == 201
    assert sale_resp.json()["event"]["data"]["unit"] == "pair"

    sale_resp2 = post_event(
        client,
        {
            "business_id": "shoes_shop",
            "language": "en",
            "event_type": "sale",
            "data": {"item": "shoes", "quantity": 3, "amount": 18000, "currency": "ETB"},
        },
    )
    assert sale_resp2.status_code == 201

    q = client.post(
        "/api/v1/query",
        json={"business_id": "shoes_shop", "language": "en", "query": "How many shoes I have left?"},
        headers=auth_headers("shoes_shop"),
    )
    assert q.status_code == 200
    assert q.json()["result"]["quantity"] == 29


def test_event_date_valid_past_today_missing_and_addis_timezone_boundary(
    client, session_factory, monkeypatch
):
    from datetime import datetime, timezone
    from app.business_time import BUSINESS_ZONE

    # 2026-10-07 22:30 UTC is already 2026-10-08 01:30 in Africa/Addis_Ababa.
    addis_now = datetime(2026, 10, 7, 22, 30, tzinfo=timezone.utc).astimezone(BUSINESS_ZONE)
    monkeypatch.setattr("app.business_time.business_now", lambda: addis_now)

    # Valid past dates (including leap day) and Addis today (which is tomorrow in UTC) succeed.
    for valid_date in ("2024-02-29", "2026-09-17", "2026-10-08"):
        resp = post_event(
            client,
            {
                "business_id": "date_ok_shop",
                "language": "en",
                "event_type": "sale",
                "data": {
                    "item": "coffee",
                    "quantity": 1,
                    "amount": 100,
                    "currency": "ETB",
                    "date": valid_date,
                },
            },
        )
        assert resp.status_code == 201, valid_date
        assert resp.json()["event"]["data"]["date"] == valid_date

    # Missing or blank date keeps defaulting to Addis today.
    for missing_payload in (
        {"description": "rent", "amount": 500, "currency": "ETB"},
        {"description": "water", "amount": 100, "currency": "ETB", "date": None},
        {"description": "power", "amount": 200, "currency": "ETB", "date": "   "},
    ):
        resp = post_event(
            client,
            {
                "business_id": "date_ok_shop",
                "language": "en",
                "event_type": "expense",
                "data": missing_payload,
            },
        )
        assert resp.status_code == 201
        assert resp.json()["event"]["data"]["date"] == "2026-10-08"

    # Non-event-date fields such as due_date on customer_debt are out of scope and unaffected.
    debt_resp = post_event(
        client,
        {
            "business_id": "date_ok_shop",
            "language": "en",
            "event_type": "customer_debt",
            "data": {
                "customer": "Hana",
                "amount": 500,
                "currency": "ETB",
                "direction": "owed_to_business",
                "date": "2026-10-08",
                "due_date": "2027-01-15",
            },
        },
    )
    assert debt_resp.status_code == 201
    assert debt_resp.json()["event"]["data"]["due_date"] == "2027-01-15"
    assert event_count(session_factory) == 7


def test_event_date_future_and_invalid_rejected_on_post(client, session_factory, monkeypatch):
    from datetime import date

    monkeypatch.setattr("app.business_time.business_today", lambda: date(2026, 12, 17))

    expected_future = "This date is in the future. Records can only be saved for today or earlier."
    expected_invalid = (
        "That date isn't a real calendar date. Use YYYY-MM-DD, for example 2026-12-17."
    )

    event_templates = [
        ("sale", {"item": "shirts", "quantity": 1, "amount": 500, "currency": "ETB"}),
        ("expense", {"description": "rent", "amount": 500, "currency": "ETB"}),
        ("purchase", {"item": "shirts", "quantity": 5, "amount": 1500, "currency": "ETB"}),
        ("inventory_adjustment", {"item": "shirts", "quantity": 2, "reason": "recount"}),
        (
            "customer_debt",
            {
                "customer": "Hana",
                "amount": 400,
                "currency": "ETB",
                "direction": "owed_to_business",
            },
        ),
        ("debt_payment", {"customer": "Hana", "amount": 200, "currency": "ETB"}),
    ]

    for event_type, base_data in event_templates:
        for future_date in ("2026-12-18", "2099-01-01"):
            resp = post_event(
                client,
                {
                    "business_id": "date_reject_shop",
                    "language": "en",
                    "event_type": event_type,
                    "data": {**base_data, "date": future_date},
                },
            )
            assert resp.status_code == 400, (event_type, future_date)
            body = resp.json()
            assert body["success"] is False
            assert body["status"] == "needs_clarification"
            assert body["missing_fields"] == ["date"]
            assert body["message"] == expected_future
            assert body["error"]["code"] == "NEEDS_CLARIFICATION"
            assert body["error"]["message"] == expected_future

    invalid_dates = [
        "2026-02-30",
        "2026-02-29",
        "2026-13-01",
        "Feb 30",
        "20260917",
        "2026-9-1",
        "2026-12-17T10:00:00",
        12345,
        True,
    ]
    for bad_date in invalid_dates:
        resp = post_event(
            client,
            {
                "business_id": "date_reject_shop",
                "language": "en",
                "event_type": "sale",
                "data": {
                    "item": "shirts",
                    "quantity": 1,
                    "amount": 500,
                    "currency": "ETB",
                    "date": bad_date,
                },
            },
        )
        assert resp.status_code == 400, f"expected 400 for date={bad_date!r}"
        body = resp.json()
        assert body["success"] is False
        assert body["status"] == "needs_clarification"
        assert body["missing_fields"] == ["date"]
        assert body["message"] == expected_invalid
        assert body["error"]["code"] == "NEEDS_CLARIFICATION"
        assert body["error"]["message"] == expected_invalid

    assert event_count(session_factory) == 0


def test_normalize_date_injectable_today_and_tzdata_fallback(monkeypatch):
    from datetime import date, timedelta
    from zoneinfo import ZoneInfoNotFoundError
    import pytest

    from app import business_time
    from app.errors import NeedsClarification
    from app.services.normalization import (
        FUTURE_EVENT_DATE_MESSAGE,
        INVALID_EVENT_DATE_MESSAGE,
        normalize_date,
    )

    fixed_today = date(2026, 5, 10)
    assert normalize_date(None, today=fixed_today) == "2026-05-10"
    assert normalize_date("2026-05-10", today=fixed_today) == "2026-05-10"
    assert normalize_date("2026-05-09", today=fixed_today) == "2026-05-09"

    with pytest.raises(NeedsClarification) as future_exc:
        normalize_date("2026-05-11", today=fixed_today)
    assert future_exc.value.missing_fields == ["date"]
    assert future_exc.value.message == FUTURE_EVENT_DATE_MESSAGE

    with pytest.raises(NeedsClarification) as invalid_exc:
        normalize_date("2026-02-30", today=fixed_today)
    assert invalid_exc.value.missing_fields == ["date"]
    assert invalid_exc.value.message == INVALID_EVENT_DATE_MESSAGE

    def _missing_tz(_key: str):
        raise ZoneInfoNotFoundError("tzdata missing")

    monkeypatch.setattr(business_time, "ZoneInfo", _missing_tz)
    fallback_tz = business_time._load_business_zone()
    assert fallback_tz.utcoffset(None) == timedelta(hours=3)


