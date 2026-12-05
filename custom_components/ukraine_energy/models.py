"""Data models of the Ukraine Energy integration.

Parsing is deliberately tolerant: a malformed or unexpected field never breaks
the integration, it is skipped instead.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, date, datetime
import logging
from typing import Any

from .const import (
    DAY_STATUS_EMERGENCY,
    DAY_STATUS_NO_OUTAGES,
    DAY_STATUS_SCHEDULE,
    DAY_STATUS_UNKNOWN,
    OUTAGE_MAYBE,
    OUTAGE_OFF,
)

_LOGGER = logging.getLogger(__name__)

MINUTES_PER_DAY = 1440
KNOWN_DAY_STATUSES = frozenset(
    {DAY_STATUS_SCHEDULE, DAY_STATUS_NO_OUTAGES, DAY_STATUS_EMERGENCY, DAY_STATUS_UNKNOWN}
)
# Coverage levels used while normalizing outages (higher wins on overlap).
_LEVEL = {OUTAGE_MAYBE: 1, OUTAGE_OFF: 2}
_KIND = {1: OUTAGE_MAYBE, 2: OUTAGE_OFF}


def parse_time(value: Any) -> int | None:
    """Parse "HH:MM" (Kyiv time, "24:00" = end of day) into minutes."""
    if not isinstance(value, str):
        return None
    hours, sep, minutes = value.strip().partition(":")
    if not sep or not hours.isdigit() or not minutes.isdigit():
        return None
    total = int(hours) * 60 + int(minutes)
    if int(minutes) >= 60 or total > MINUTES_PER_DAY:
        return None
    return total


def format_minutes(minutes: int) -> str:
    """Format minutes since midnight as "HH:MM" ("24:00" for end of day)."""
    return f"{minutes // 60:02d}:{minutes % 60:02d}"


def parse_datetime(value: Any) -> datetime | None:
    """Parse an ISO 8601 timestamp into an aware datetime."""
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def parse_date(value: Any) -> date | None:
    """Parse "YYYY-MM-DD"."""
    if not isinstance(value, str):
        return None
    try:
        return date.fromisoformat(value.strip()[:10])
    except ValueError:
        return None


def _text(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


@dataclass(frozen=True, slots=True)
class Outage:
    """An outage interval within one day, in minutes since Kyiv midnight."""

    start: int
    end: int
    kind: str  # OUTAGE_OFF or OUTAGE_MAYBE

    @property
    def minutes(self) -> int:
        """Return the duration in minutes."""
        return self.end - self.start

    @property
    def start_text(self) -> str:
        """Return the start as "HH:MM"."""
        return format_minutes(self.start)

    @property
    def end_text(self) -> str:
        """Return the end as "HH:MM"."""
        return format_minutes(self.end)

    def as_dict(self) -> dict[str, Any]:
        """Return the outage in API format."""
        return {
            "from": self.start_text,
            "to": self.end_text,
            "type": self.kind,
            "minutes": self.minutes,
        }


def normalize_outages(outages: list[Outage]) -> tuple[Outage, ...]:
    """Sort, merge adjacent/overlapping outages; "off" wins over "maybe"."""
    if not outages:
        return ()
    coverage = bytearray(MINUTES_PER_DAY)
    for outage in outages:
        level = _LEVEL[outage.kind]
        for minute in range(outage.start, outage.end):
            coverage[minute] = max(coverage[minute], level)
    result: list[Outage] = []
    start = 0
    current = coverage[0]
    for minute in range(1, MINUTES_PER_DAY + 1):
        level = coverage[minute] if minute < MINUTES_PER_DAY else -1
        if level != current:
            if current:
                result.append(Outage(start, minute, _KIND[current]))
            start = minute
            current = level
    return tuple(result)


@dataclass(frozen=True, slots=True)
class DaySchedule:
    """The schedule of one queue for one Kyiv calendar day."""

    date: date
    status: str
    all_day_light: bool
    outages: tuple[Outage, ...]
    updated_at: datetime | None = None

    @property
    def off_minutes(self) -> int:
        """Return the minutes without power."""
        return sum(o.minutes for o in self.outages if o.kind == OUTAGE_OFF)

    @property
    def maybe_minutes(self) -> int:
        """Return the minutes of possible outages."""
        return sum(o.minutes for o in self.outages if o.kind == OUTAGE_MAYBE)

    @property
    def signature(self) -> tuple[Any, ...]:
        """Return what matters to people; used to detect real changes."""
        return (self.status, self.all_day_light, self.outages)

    @property
    def is_known(self) -> bool:
        """Return True if the day holds real data (not "unknown")."""
        return self.status != DAY_STATUS_UNKNOWN

    def as_dict(self) -> dict[str, Any]:
        """Return the day in API format (also used for storage)."""
        return {
            "date": self.date.isoformat(),
            "status": self.status,
            "allDayLight": self.all_day_light,
            "outages": [o.as_dict() for o in self.outages],
            "offMinutes": self.off_minutes,
            "updatedAt": self.updated_at.isoformat() if self.updated_at else None,
        }


def parse_day(data: Any) -> DaySchedule | None:
    """Parse a day object of the API; return None if it is unusable."""
    if not isinstance(data, dict):
        return None
    day = parse_date(data.get("date"))
    if day is None:
        return None
    status = _text(data.get("status")) or DAY_STATUS_UNKNOWN
    outages: list[Outage] = []
    raw_outages = data.get("outages")
    for raw in raw_outages if isinstance(raw_outages, list) else ():
        if not isinstance(raw, dict):
            continue
        start = parse_time(raw.get("from"))
        end = parse_time(raw.get("to"))
        kind = raw.get("type", OUTAGE_OFF)
        if end == 0 and start:
            end = MINUTES_PER_DAY  # "00:00" used as end of day
        if start is None or end is None or end <= start or kind not in _LEVEL:
            _LOGGER.debug("Skipping invalid outage %s on %s", raw, day)
            continue
        outages.append(Outage(start, end, kind))
    if status not in KNOWN_DAY_STATUSES:
        _LOGGER.debug("Unknown day status %r on %s", status, day)
        status = DAY_STATUS_SCHEDULE if outages else DAY_STATUS_UNKNOWN
    return DaySchedule(
        date=day,
        status=status,
        all_day_light=bool(data.get("allDayLight")),
        outages=normalize_outages(outages),
        updated_at=parse_datetime(data.get("updatedAt")),
    )


@dataclass(frozen=True, slots=True)
class QueueInfo:
    """Static information about a followed queue."""

    id: int
    code: str
    label: str
    name: str | None
    region: str | None
    region_id: int | None
    company: str | None
    company_short: str | None
    company_id: int | None
    company_kind: str | None
    railway: str | None

    @property
    def title(self) -> str:
        """Return e.g. "Черга 3.1"."""
        return f"{self.label} {self.code}"

    @property
    def display_name(self) -> str:
        """Return the user's name of the queue in the bot, or its title."""
        return self.name or self.title

    @property
    def operator(self) -> str | None:
        """Return the short name of the power company."""
        return self.company_short or self.company

    def as_dict(self) -> dict[str, Any]:
        """Return the queue info in API format."""
        return {
            "id": self.id,
            "code": self.code,
            "queueLabel": self.label,
            "name": self.name,
            "region": {"id": self.region_id, "name": self.region},
            "company": {
                "id": self.company_id,
                "name": self.company,
                "shortName": self.company_short,
                "kind": self.company_kind,
                "railway": self.railway,
            },
        }


def _int(value: Any) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def parse_queue_info(data: Any) -> QueueInfo | None:
    """Parse the static part of a queue object."""
    if not isinstance(data, dict):
        return None
    queue_id = _int(data.get("id"))
    if queue_id is None:
        return None
    region = data.get("region") if isinstance(data.get("region"), dict) else {}
    company = data.get("company") if isinstance(data.get("company"), dict) else {}
    railway = company.get("railway")
    if isinstance(railway, dict):
        railway = railway.get("name") or railway.get("shortName")
    return QueueInfo(
        id=queue_id,
        code=_text(data.get("code")) or "?",
        label=_text(data.get("queueLabel")) or "Черга",
        name=_text(data.get("name")),
        region=_text(region.get("name")),
        region_id=_int(region.get("id")),
        company=_text(company.get("name")),
        company_short=_text(company.get("shortName")),
        company_id=_int(company.get("id")),
        company_kind=_text(company.get("kind")),
        railway=_text(railway),
    )


@dataclass(slots=True)
class QueueData:
    """A queue with every known day schedule (past days kept for history)."""

    info: QueueInfo
    days: dict[date, DaySchedule] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        """Serialize for storage."""
        return {
            **self.info.as_dict(),
            "days": [self.days[d].as_dict() for d in sorted(self.days)],
        }

    @classmethod
    def from_dict(cls, data: Any) -> QueueData | None:
        """Restore from storage."""
        info = parse_queue_info(data)
        if info is None:
            return None
        days: dict[date, DaySchedule] = {}
        raw_days = data.get("days")
        for raw in raw_days if isinstance(raw_days, list) else ():
            if (day := parse_day(raw)) is not None:
                days[day.date] = day
        return cls(info=info, days=days)


@dataclass(frozen=True, slots=True)
class QueueUpdate:
    """A queue object received from the API (stream event or polling)."""

    info: QueueInfo
    days: dict[date, DaySchedule]
    # Dates the update is authoritative for: today and tomorrow of the update.
    # A missing "tomorrow" means it has not been published (or was withdrawn).
    covered: tuple[date, ...]


def parse_queue_update(data: Any) -> QueueUpdate | None:
    """Parse a full queue object with "today" and "tomorrow"."""
    info = parse_queue_info(data)
    if info is None:
        return None
    days: dict[date, DaySchedule] = {}
    today = parse_day(data.get("today"))
    tomorrow = parse_day(data.get("tomorrow"))
    for day in (today, tomorrow):
        if day is not None:
            days[day.date] = day
    covered: tuple[date, ...] = ()
    if today is not None:
        covered = (today.date, date.fromordinal(today.date.toordinal() + 1))
    elif tomorrow is not None:
        covered = (tomorrow.date,)
    return QueueUpdate(info=info, days=days, covered=covered)
