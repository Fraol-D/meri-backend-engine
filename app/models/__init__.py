"""Live models. Importing this package registers the events table."""

from app.models.event import Event, active_events_query, utcnow

__all__ = ["Event", "active_events_query", "utcnow"]
