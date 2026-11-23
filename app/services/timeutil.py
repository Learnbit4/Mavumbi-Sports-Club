"""Times are stored as naive UTC. 'Today' for matches is the Africa/Nairobi calendar date."""
from __future__ import annotations

from datetime import date, datetime, timezone
from zoneinfo import ZoneInfo

TZ = ZoneInfo("Africa/Nairobi")


def utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def nairobi_today(now: datetime | None = None) -> date:
    return (now or utcnow()).replace(tzinfo=timezone.utc).astimezone(TZ).date()


def to_local(dt: datetime | None) -> str:
    return "" if dt is None else dt.replace(tzinfo=timezone.utc).astimezone(TZ).strftime("%Y-%m-%d %H:%M")


def to_ts(dt: datetime) -> float:
    return dt.replace(tzinfo=timezone.utc).timestamp()


def iso_z(dt: datetime | None) -> str | None:
    return None if dt is None else dt.isoformat() + "Z"
