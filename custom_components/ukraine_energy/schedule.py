"""Time logic: turns day schedules into a timeline and answers "what now?".

All schedule times are Kyiv wall-clock times; they are converted to aware
datetimes here, so Home Assistant's own time zone never matters.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta

from .const import (
    DAY_STATUS_EMERGENCY,
    DAY_STATUS_UNKNOWN,
    KYIV_TZ,
    OUTAGE_MAYBE,
    OUTAGE_OFF,
    STATE_EMERGENCY,
    STATE_OUTAGE,
    STATE_POSSIBLE_OUTAGE,
    STATE_POWER_ON,
)
from .models import MINUTES_PER_DAY, DaySchedule


@dataclass(frozen=True, slots=True)
class Interval:
    """An outage on the timeline, as aware datetimes."""

    start: datetime
    end: datetime
    kind: str  # OUTAGE_OFF or OUTAGE_MAYBE

    @property
    def minutes(self) -> int:
        """Return the real duration in minutes (DST-aware)."""
        return int((self.end - self.start).total_seconds() // 60)


@dataclass(frozen=True, slots=True)
class Snapshot:
    """Everything derived from a queue's schedule at one moment."""

    now: datetime
    today: DaySchedule | None
    tomorrow: DaySchedule | None
    state: str | None
    current: Interval | None
    next_outage: Interval | None
    next_possible_outage: Interval | None
    power_on_at: datetime | None
    next_change: datetime


def kyiv_date(moment: datetime) -> date:
    """Return the Kyiv calendar date of a moment."""
    return moment.astimezone(KYIV_TZ).date()


def kyiv_datetime(day: date, minute: int) -> datetime:
    """Return the moment of a Kyiv wall-clock minute of a day, in UTC.

    UTC is used for all moments: Python ignores DST offsets when comparing or
    subtracting datetimes that share a tzinfo, which would be wrong on the
    days the clocks change.
    """
    if minute >= MINUTES_PER_DAY:
        day += timedelta(days=minute // MINUTES_PER_DAY)
        minute %= MINUTES_PER_DAY
    return datetime.combine(day, time(minute // 60, minute % 60), KYIV_TZ).astimezone(UTC)


def next_kyiv_midnight(moment: datetime) -> datetime:
    """Return the next midnight in Kyiv after a moment."""
    return kyiv_datetime(kyiv_date(moment) + timedelta(days=1), 0)


def build_intervals(days: Mapping[date, DaySchedule], since: date) -> list[Interval]:
    """Build the timeline of outages from day `since` on.

    Outages of the same kind that touch (e.g. 22:00–24:00 and 00:00–02:00 of
    the next day) are merged into one interval.
    """
    intervals: list[Interval] = []
    for day in sorted(d for d in days if d >= since):
        for outage in days[day].outages:
            start = kyiv_datetime(day, outage.start)
            end = kyiv_datetime(day, outage.end)
            if intervals and intervals[-1].kind == outage.kind and intervals[-1].end == start:
                intervals[-1] = Interval(intervals[-1].start, end, outage.kind)
            else:
                intervals.append(Interval(start, end, outage.kind))
    return intervals


def compute_snapshot(days: Mapping[date, DaySchedule], now: datetime) -> Snapshot:
    """Compute the state of a queue at `now`."""
    today_date = kyiv_date(now)
    today = days.get(today_date)
    tomorrow = days.get(today_date + timedelta(days=1))
    intervals = build_intervals(days, today_date)

    current = next((i for i in intervals if i.start <= now < i.end), None)
    next_outage = next((i for i in intervals if i.kind == OUTAGE_OFF and i.start > now), None)
    next_possible = next((i for i in intervals if i.kind == OUTAGE_MAYBE and i.start > now), None)

    if today is None or today.status == DAY_STATUS_UNKNOWN:
        state = None
    elif today.status == DAY_STATUS_EMERGENCY:
        state = STATE_EMERGENCY
    elif current is None:
        state = STATE_POWER_ON
    elif current.kind == OUTAGE_OFF:
        state = STATE_OUTAGE
    else:
        state = STATE_POSSIBLE_OUTAGE

    if current is not None and current.kind == OUTAGE_OFF:
        power_on_at: datetime | None = current.end
    elif next_outage is not None:
        power_on_at = next_outage.end
    else:
        power_on_at = None

    next_change = next_kyiv_midnight(now)
    for interval in intervals:
        for boundary in (interval.start, interval.end):
            if now < boundary < next_change:
                next_change = boundary

    return Snapshot(
        now=now,
        today=today,
        tomorrow=tomorrow,
        state=state,
        current=current,
        next_outage=next_outage,
        next_possible_outage=next_possible,
        power_on_at=power_on_at,
        next_change=next_change,
    )
