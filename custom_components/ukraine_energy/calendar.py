"""Outage calendar of a followed queue.

Works with the calendar dashboard card and with calendar triggers, e.g.
"15 minutes before an outage starts".
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import TYPE_CHECKING

from homeassistant.components.calendar import CalendarEntity, CalendarEvent
from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util

from .const import DAY_STATUS_EMERGENCY, OUTAGE_OFF
from .entity import UkraineEnergyQueueEntity, async_setup_queue_entities
from .hub import UkraineEnergyHub
from .models import QueueData
from .schedule import Interval, build_intervals, kyiv_date
from .texts import texts

if TYPE_CHECKING:
    from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

    from . import UkraineEnergyConfigEntry

PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant,
    entry: UkraineEnergyConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the calendars."""
    async_setup_queue_entities(
        entry.runtime_data,
        async_add_entities,
        lambda hub, queue_id: (UkraineEnergyCalendar(hub, queue_id),),
    )


class UkraineEnergyCalendar(UkraineEnergyQueueEntity, CalendarEntity):
    """Calendar with planned and possible outages."""

    _attr_translation_key = "outages"

    def __init__(self, hub: UkraineEnergyHub, queue_id: int) -> None:
        """Initialize the calendar."""
        super().__init__(hub, queue_id, "calendar")

    def _events(self, queue: QueueData) -> list[CalendarEvent]:
        t = texts(self.hass.config.language)
        info = queue.info
        description = " · ".join(part for part in (info.title, info.operator, info.region) if part)
        oldest = min(queue.days, default=None)
        events: list[CalendarEvent] = []
        if oldest is not None:
            for interval in build_intervals(queue.days, oldest):
                events.append(self._interval_event(interval, t, description))
        for day in queue.days.values():
            if day.status == DAY_STATUS_EMERGENCY:
                events.append(
                    CalendarEvent(
                        start=day.date,
                        end=day.date + timedelta(days=1),
                        summary=t["emergency"],
                        description=description,
                        uid=f"{self.unique_id}-{day.date.isoformat()}-emergency",
                    )
                )
        events.sort(key=lambda e: e.start_datetime_local)
        return events

    def _interval_event(
        self, interval: Interval, t: dict[str, str], description: str
    ) -> CalendarEvent:
        summary = t["outage"] if interval.kind == OUTAGE_OFF else t["possible_outage"]
        return CalendarEvent(
            start=dt_util.as_local(interval.start),
            end=dt_util.as_local(interval.end),
            summary=summary,
            description=description,
            uid=f"{self.unique_id}-{interval.start.isoformat()}-{interval.kind}",
        )

    @property
    def event(self) -> CalendarEvent | None:
        """Return the current or next upcoming outage."""
        queue = self.queue
        if queue is None:
            return None
        now = self.snapshot.now if self.snapshot else None
        if now is None:
            return None
        today = kyiv_date(now)
        t = texts(self.hass.config.language)
        info = queue.info
        description = " · ".join(part for part in (info.title, info.operator, info.region) if part)
        today_day = queue.days.get(today)
        if today_day is not None and today_day.status == DAY_STATUS_EMERGENCY:
            return CalendarEvent(
                start=today,
                end=today + timedelta(days=1),
                summary=t["emergency"],
                description=description,
                uid=f"{self.unique_id}-{today.isoformat()}-emergency",
            )
        for interval in build_intervals(queue.days, today):
            if interval.end > now:
                return self._interval_event(interval, t, description)
        return None

    async def async_get_events(
        self, hass: HomeAssistant, start_date: datetime, end_date: datetime
    ) -> list[CalendarEvent]:
        """Return outages between two moments."""
        queue = self.queue
        if queue is None:
            return []
        return [
            event
            for event in self._events(queue)
            if event.start_datetime_local < end_date and event.end_datetime_local > start_date
        ]
