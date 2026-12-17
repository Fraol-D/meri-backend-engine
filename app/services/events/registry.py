from __future__ import annotations

from typing import Any
from uuid import UUID, uuid4, uuid5

from sqlalchemy.orm import Session

from app.errors import AppError, NeedsClarification, ValidationFailed
from app.models import Event
from app.schemas import EventRequest, SUPPORTED_EVENT_TYPES
from app.services.events.base import EventHandler
from app.services.events.customer_debt import CustomerDebtHandler
from app.services.events.debt_payment import DebtPaymentHandler
from app.services.events.expense import ExpenseHandler
from app.services.events.inventory_adjustment import InventoryAdjustmentHandler
from app.services.events.purchase import PurchaseHandler
from app.services.events.sale import SaleHandler
from app.services.events.sale_return import SaleReturnHandler
from app.services.inventory import enforce_sale_stock_guard
from app.services.normalization import is_blank
from app.services.units import get_stocked_item_names, is_unit_word

_IDEMPOTENCY_NAMESPACE = UUID("8f1a7c4e-9a2d-4c5b-b3e1-6d4f8a9c2e10")

_HANDLERS: dict[str, EventHandler] = {
    handler.event_type: handler
    for handler in (
        SaleHandler(),
        SaleReturnHandler(),
        ExpenseHandler(),
        PurchaseHandler(),
        InventoryAdjustmentHandler(),
        CustomerDebtHandler(),
        DebtPaymentHandler(),
    )
}


def get_handler(event_type: str) -> EventHandler:
    handler = _HANDLERS.get(event_type)
    if handler is None:
        supported = ", ".join(SUPPORTED_EVENT_TYPES)
        raise ValidationFailed(
            f"Unsupported event_type '{event_type}'. Supported types: {supported}."
        )
    return handler


def normalize_idempotency_key(idempotency_key: str | None) -> str | None:
    if idempotency_key is None:
        return None
    cleaned = idempotency_key.strip()
    if not cleaned:
        raise ValidationFailed("Idempotency-Key header must not be empty.")
    if len(cleaned) > 255:
        raise ValidationFailed("Idempotency-Key header is too long.")
    return cleaned


def idempotent_event_id(business_id: str, idempotency_key: str) -> str:
    """Derive a deterministic, tenant-scoped Event.id without altering DB schema."""
    return f"event_{uuid5(_IDEMPOTENCY_NAMESPACE, f'{business_id}\x00{idempotency_key}')}"


def assert_idempotent_match(
    existing: Event,
    *,
    business_id: str,
    event_type: str,
    language: str,
    data: dict[str, Any],
) -> None:
    if existing.deleted_at is not None:
        raise AppError(
            "IDEMPOTENCY_CONFLICT",
            "Idempotency-Key refers to a deleted event.",
            status_code=409,
        )
    if (
        existing.business_id != business_id
        or existing.event_type != event_type
        or existing.language != language
        or existing.data != data
    ):
        raise AppError(
            "IDEMPOTENCY_CONFLICT",
            "Idempotency-Key was already used with a different request payload.",
            status_code=409,
        )


def _same_stored_date(incoming: Any, stored: Any) -> bool:
    if is_blank(incoming) or is_blank(stored):
        return False
    if type(incoming) is not type(stored):
        return False
    if isinstance(incoming, str) and isinstance(stored, str):
        return incoming.strip() == stored.strip()
    return incoming == stored


def validate_event_data(
    event_type: str,
    data: dict[str, Any],
    *,
    db: Session | None = None,
    business_id: str | None = None,
    exclude_event_id: str | None = None,
    existing_data: dict[str, Any] | None = None,
) -> tuple[EventHandler, dict[str, Any]]:
    if not isinstance(data, dict):
        raise ValidationFailed("data must be an object.")

    handler = get_handler(event_type.strip())
    stocked_items: list[str] | None = None
    if (
        db is not None
        and business_id is not None
        and handler.event_type in {"sale", "inventory_adjustment"}
        and isinstance(data.get("item"), str)
        and is_unit_word(data["item"])
    ):
        stocked_items = get_stocked_item_names(
            db, business_id, exclude_event_id=exclude_event_id
        )

    preserve_date: Any = None
    has_preserved_date = False
    validation_data = data
    if (
        existing_data is not None
        and "date" in data
        and _same_stored_date(data.get("date"), existing_data.get("date"))
    ):
        preserve_date = existing_data.get("date")
        has_preserved_date = True
        validation_data = dict(data)
        validation_data["date"] = None

    try:
        if handler.event_type in {"sale", "inventory_adjustment"}:
            normalized = handler.validate(validation_data, stocked_items=stocked_items)
        else:
            normalized = handler.validate(validation_data)
    except ValueError as exc:
        raise ValidationFailed(str(exc)) from exc
    except NeedsClarification:
        raise

    if has_preserved_date:
        normalized["date"] = preserve_date
    return handler, normalized


def validate_event_request(
    payload: EventRequest,
    *,
    db: Session | None = None,
) -> tuple[EventHandler, str, str, dict[str, Any]]:
    business_id = payload.business_id.strip()
    if not business_id:
        raise ValidationFailed("business_id is required.")
    language = payload.language.strip()
    if not language:
        raise ValidationFailed("language is required.")

    handler, normalized = validate_event_data(
        payload.event_type,
        payload.data,
        db=db,
        business_id=business_id,
    )
    return handler, business_id, language, normalized


def process_event(
    db: Session,
    payload: EventRequest,
    *,
    idempotency_key: str | None = None,
    allow_oversell: bool = False,
) -> tuple[Event, str]:
    cleaned_key = normalize_idempotency_key(idempotency_key)
    handler, business_id, language, normalized = validate_event_request(payload, db=db)

    event_id = (
        idempotent_event_id(business_id, cleaned_key)
        if cleaned_key is not None
        else f"event_{uuid4()}"
    )
    if cleaned_key is not None:
        existing = db.get(Event, event_id)
        if existing is not None:
            assert_idempotent_match(
                existing,
                business_id=business_id,
                event_type=handler.event_type,
                language=language,
                data=normalized,
            )
            return existing, handler.success_message(existing.data)

    if handler.event_type == "sale" and not allow_oversell:
        enforce_sale_stock_guard(db, business_id, normalized)

    event = Event(
        id=event_id,
        business_id=business_id,
        event_type=handler.event_type,
        language=language,
        data=normalized,
    )
    db.add(event)
    db.flush()
    return event, handler.success_message(normalized)
