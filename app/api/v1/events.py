from datetime import date, datetime, timezone
import re
from uuid import uuid4

from fastapi import APIRouter, Body, Depends, Header, Query, status
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.api.v1.dependencies import get_authenticated_business_id
from app.business_time import to_business_date
from app.db import get_db
from app.errors import AppError, NotFoundError, ValidationFailed
from app.models import Event, active_events_query, utcnow
from app.schemas import (
    BulkDeleteEventsRequest,
    BulkDeleteEventsResponse,
    EventDeleteResponse,
    EventListResponse,
    EventPayload,
    EventRecord,
    EventRecordResponse,
    EventRequest,
    EventSuccessResponse,
    EventUpdateRequest,
    EventUpdateResponse,
    SUPPORTED_EVENT_TYPES,
)
from app.services.events.registry import (
    assert_idempotent_match,
    idempotent_event_id,
    normalize_idempotency_key,
    validate_event_data,
    validate_event_request,
)
from app.services.inventory import (
    enforce_sale_stock_guard,
    sale_edit_can_reduce_stock,
)

router = APIRouter()

_ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_SUPPORTED_TYPE_SET = frozenset(SUPPORTED_EVENT_TYPES)
_MIN_UTC = datetime.min.replace(tzinfo=timezone.utc)


def _persistence_error(message: str = "Failed to save event.") -> AppError:
    return AppError(
        "PERSISTENCE_ERROR",
        message,
        status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
    )


def _iso_utc(value: datetime | None) -> str | None:
    if value is None:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.isoformat()


def _event_record(event: Event) -> EventRecord:
    return EventRecord(
        id=event.id,
        event_type=event.event_type,
        language=event.language,
        data=dict(event.data) if isinstance(event.data, dict) else {},
        created_at=_iso_utc(event.created_at) or "",
        updated_at=_iso_utc(event.updated_at),
    )


def _event_response(event: Event, message: str) -> EventSuccessResponse:
    return EventSuccessResponse(
        event=EventPayload(
            id=event.id,
            event_type=event.event_type,
            data=dict(event.data),
        ),
        message=message,
    )


def _parse_types_filter(raw_types: str | None) -> list[str] | None:
    if raw_types is None or not raw_types.strip():
        return None
    parsed: list[str] = []
    seen: set[str] = set()
    for part in raw_types.split(","):
        token = part.strip()
        if not token or token not in _SUPPORTED_TYPE_SET:
            supported = ", ".join(SUPPORTED_EVENT_TYPES)
            raise ValidationFailed(
                f"Unsupported event_type '{token}'. Supported types: {supported}."
            )
        if token not in seen:
            seen.add(token)
            parsed.append(token)
    return parsed


def _normalize_types_list(raw_types: list[str] | None) -> list[str] | None:
    if not raw_types:
        return None
    parsed: list[str] = []
    seen: set[str] = set()
    for raw in raw_types:
        token = raw.strip()
        if not token or token not in _SUPPORTED_TYPE_SET:
            supported = ", ".join(SUPPORTED_EVENT_TYPES)
            raise ValidationFailed(
                f"Unsupported event_type '{token}'. Supported types: {supported}."
            )
        if token not in seen:
            seen.add(token)
            parsed.append(token)
    return parsed or None


def _parse_iso_date_param(raw_value: str | None, field: str) -> date | None:
    if raw_value is None:
        return None
    cleaned = raw_value.strip()
    if not cleaned or not _ISO_DATE_RE.match(cleaned):
        raise ValidationFailed(f"{field} must be an ISO date (YYYY-MM-DD).")
    try:
        return date.fromisoformat(cleaned)
    except ValueError as exc:
        raise ValidationFailed(f"{field} must be an ISO date (YYYY-MM-DD).") from exc


def _event_date_value(event: Event) -> str:
    if isinstance(event.data, dict):
        raw = event.data.get("date")
        if isinstance(raw, str) and raw.strip():
            return raw.strip()
    if event.created_at is not None:
        return to_business_date(event.created_at).isoformat()
    return ""


def _event_created_at_utc(event: Event) -> datetime:
    if event.created_at is None:
        return _MIN_UTC
    if event.created_at.tzinfo is None:
        return event.created_at.replace(tzinfo=timezone.utc)
    return event.created_at.astimezone(timezone.utc)


@router.get("/events", response_model=EventListResponse)
def list_events(
    types: str | None = Query(default=None),
    start: str | None = Query(default=None),
    end: str | None = Query(default=None),
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    db: Session = Depends(get_db),
    business_id: str = Depends(get_authenticated_business_id),
) -> EventListResponse:
    parsed_types = _parse_types_filter(types)
    start_date = _parse_iso_date_param(start, "start")
    end_date = _parse_iso_date_param(end, "end")
    if start_date is not None and end_date is not None and start_date > end_date:
        raise ValidationFailed("start date must not be after end date.")

    stmt = active_events_query(business_id)
    if parsed_types:
        stmt = stmt.where(Event.event_type.in_(parsed_types))

    events = list(db.scalars(stmt).all())

    start_iso = start_date.isoformat() if start_date is not None else None
    end_iso = end_date.isoformat() if end_date is not None else None
    if start_iso is not None or end_iso is not None:
        filtered: list[Event] = []
        for event in events:
            event_day = _event_date_value(event)
            if not event_day:
                continue
            if start_iso is not None and event_day < start_iso:
                continue
            if end_iso is not None and event_day > end_iso:
                continue
            filtered.append(event)
    else:
        filtered = events

    # Deterministic order: data.date desc, created_at desc, id asc.
    filtered.sort(key=lambda e: e.id)
    filtered.sort(
        key=lambda e: (_event_date_value(e), _event_created_at_utc(e)),
        reverse=True,
    )

    total = len(filtered)
    page = filtered[offset : offset + limit]
    return EventListResponse(
        items=[_event_record(event) for event in page],
        total=total,
        limit=limit,
        offset=offset,
    )


@router.get("/events/{event_id}", response_model=EventRecordResponse)
def get_event(
    event_id: str,
    db: Session = Depends(get_db),
    business_id: str = Depends(get_authenticated_business_id),
) -> EventRecordResponse:
    event = db.scalar(active_events_query(business_id).where(Event.id == event_id))
    if event is None:
        raise NotFoundError("Record not found.")
    return EventRecordResponse(event=_event_record(event))


@router.patch("/events/{event_id}", response_model=EventUpdateResponse)
def update_event(
    event_id: str,
    payload: EventUpdateRequest,
    allow_oversell: bool = Query(default=False),
    db: Session = Depends(get_db),
    business_id: str = Depends(get_authenticated_business_id),
) -> EventUpdateResponse:
    try:
        event = db.scalar(active_events_query(business_id).where(Event.id == event_id))
    except Exception as exc:
        db.rollback()
        raise _persistence_error("Failed to load event.") from exc
    if event is None:
        raise NotFoundError("Record not found.")

    handler, normalized = validate_event_data(
        event.event_type,
        payload.data,
        db=db,
        business_id=business_id,
        exclude_event_id=event.id,
        existing_data=event.data if isinstance(event.data, dict) else None,
    )
    if (
        handler.event_type == "sale"
        and not allow_oversell
        and sale_edit_can_reduce_stock(event.data, normalized)
    ):
        enforce_sale_stock_guard(
            db,
            business_id,
            normalized,
            exclude_event_id=event.id,
        )

    event.data = dict(normalized)
    event.updated_at = utcnow()
    message = handler.update_message(normalized)

    try:
        db.flush()
        record = _event_record(event)
        db.commit()
    except Exception as exc:
        db.rollback()
        raise _persistence_error("Failed to update event.") from exc

    return EventUpdateResponse(event=record, message=message)


@router.delete("/events/{event_id}", response_model=EventDeleteResponse)
def delete_event(
    event_id: str,
    db: Session = Depends(get_db),
    business_id: str = Depends(get_authenticated_business_id),
) -> EventDeleteResponse:
    try:
        event = db.scalar(
            select(Event).where(Event.id == event_id, Event.business_id == business_id)
        )
    except Exception as exc:
        db.rollback()
        raise _persistence_error("Failed to load event.") from exc
    if event is None:
        raise NotFoundError("Record not found.")

    if event.deleted_at is not None:
        return EventDeleteResponse(
            event_id=event.id,
            deleted_at=_iso_utc(event.deleted_at) or "",
            message="Record deleted.",
        )

    now = utcnow()
    event.deleted_at = now
    event_id_out = event.id
    deleted_at_out = _iso_utc(now) or ""

    try:
        db.flush()
        db.commit()
    except Exception as exc:
        db.rollback()
        raise _persistence_error("Failed to delete event.") from exc

    return EventDeleteResponse(
        event_id=event_id_out,
        deleted_at=deleted_at_out,
        message="Record deleted.",
    )


@router.post("/events/bulk-delete", response_model=BulkDeleteEventsResponse)
def bulk_delete_events(
    payload: BulkDeleteEventsRequest = Body(default_factory=BulkDeleteEventsRequest),
    db: Session = Depends(get_db),
    business_id: str = Depends(get_authenticated_business_id),
) -> BulkDeleteEventsResponse:
    normalized_types = _normalize_types_list(payload.types)

    stmt = active_events_query(business_id)
    if normalized_types:
        stmt = stmt.where(Event.event_type.in_(normalized_types))

    try:
        events = list(db.scalars(stmt).all())
    except Exception as exc:
        db.rollback()
        raise _persistence_error("Failed to load events.") from exc

    count = len(events)

    if payload.confirm is not True:
        record_word = "record" if count == 1 else "records"
        if normalized_types:
            scope_label = ", ".join(normalized_types)
            message = (
                f"Confirmation required before deleting {count} active "
                f"{scope_label} {record_word}."
            )
        else:
            message = f"Confirmation required before deleting {count} active {record_word}."
        raise AppError(
            "CONFIRMATION_REQUIRED",
            message,
            status_code=status.HTTP_400_BAD_REQUEST,
            details={"active_count": count, "types": normalized_types},
        )

    if count == 0:
        return BulkDeleteEventsResponse(
            deleted_count=0,
            types=normalized_types,
            deleted_at=None,
            message="No active records to delete.",
        )

    now = utcnow()
    deleted_at_out = _iso_utc(now)
    for event in events:
        event.deleted_at = now

    try:
        db.flush()
        db.commit()
    except Exception as exc:
        db.rollback()
        raise _persistence_error("Failed to delete events.") from exc

    record_word = "record" if count == 1 else "records"
    return BulkDeleteEventsResponse(
        deleted_count=count,
        types=normalized_types,
        deleted_at=deleted_at_out,
        message=f"Deleted {count} {record_word}.",
    )


@router.post(
    "/events",
    status_code=status.HTTP_201_CREATED,
    response_model=EventSuccessResponse,
)
def create_event(
    payload: EventRequest,
    allow_oversell: bool = Query(default=False),
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    db: Session = Depends(get_db),
    business_id: str = Depends(get_authenticated_business_id),
) -> EventSuccessResponse:
    payload.business_id = business_id
    cleaned_key = normalize_idempotency_key(idempotency_key)
    handler, clean_business_id, clean_language, normalized = validate_event_request(
        payload, db=db
    )

    event_id = (
        idempotent_event_id(clean_business_id, cleaned_key)
        if cleaned_key is not None
        else f"event_{uuid4()}"
    )

    if cleaned_key is not None:
        try:
            existing = db.get(Event, event_id)
        except Exception as exc:
            db.rollback()
            raise _persistence_error() from exc
        if existing is not None:
            assert_idempotent_match(
                existing,
                business_id=clean_business_id,
                event_type=handler.event_type,
                language=clean_language,
                data=normalized,
            )
            return _event_response(existing, handler.success_message(existing.data))

    if handler.event_type == "sale" and not allow_oversell:
        enforce_sale_stock_guard(db, clean_business_id, normalized)

    event = Event(
        id=event_id,
        business_id=clean_business_id,
        event_type=handler.event_type,
        language=clean_language,
        data=normalized,
    )
    message = handler.success_message(normalized)
    event_payload = EventPayload(
        id=event.id,
        event_type=event.event_type,
        data=dict(event.data),
    )

    try:
        db.add(event)
        db.flush()
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        if cleaned_key is not None:
            try:
                existing = db.get(Event, event_id)
            except Exception as lookup_exc:
                db.rollback()
                raise _persistence_error() from lookup_exc
            if existing is not None:
                assert_idempotent_match(
                    existing,
                    business_id=clean_business_id,
                    event_type=handler.event_type,
                    language=clean_language,
                    data=normalized,
                )
                return _event_response(existing, handler.success_message(existing.data))
        raise _persistence_error() from exc
    except Exception as exc:
        db.rollback()
        raise _persistence_error() from exc

    return EventSuccessResponse(
        event=event_payload,
        message=message,
    )
