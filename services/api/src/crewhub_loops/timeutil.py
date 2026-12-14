"""Timestamps: ISO-8601 UTC with a `Z` suffix and millisecond precision."""

from datetime import UTC, datetime, timedelta


def utcnow() -> datetime:
    return datetime.now(UTC)


def to_iso(value: datetime) -> str:
    if value.tzinfo is None:
        raise ValueError("naive datetime")
    return (
        value.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.") + f"{value.microsecond // 1000:03d}Z"
    )


def now_iso() -> str:
    return to_iso(utcnow())


def parse_iso(value: str) -> datetime:
    """Parse a timestamp written by `to_iso` (or any ISO-8601 with an offset)."""
    return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(UTC)


def iso_after(seconds: float, *, base: datetime | None = None) -> str:
    return to_iso((base or utcnow()) + timedelta(seconds=seconds))
