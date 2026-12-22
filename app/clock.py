from datetime import datetime, timezone


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def as_utc(dt: datetime | None) -> datetime | None:
    """SQLite hands timestamps back without a timezone. Treat those as UTC."""
    if dt is None or dt.tzinfo is not None:
        return dt
    return dt.replace(tzinfo=timezone.utc)


def get_now() -> datetime:
    """FastAPI dependency. Tests override it to freeze time."""
    return utcnow()
