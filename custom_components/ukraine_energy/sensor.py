"""Sensors of a followed queue."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING, Any

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import EntityCategory, UnitOfTime
from homeassistant.core import HomeAssistant

from .const import DAY_STATUS_NO_OUTAGES, DAY_STATUS_SCHEDULE, ELECTRICITY_STATES
from .entity import UkraineEnergyQueueEntity, async_setup_queue_entities
from .hub import UkraineEnergyHub
from .models import DaySchedule, QueueData
from .schedule import Snapshot

if TYPE_CHECKING:
    from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

    from . import UkraineEnergyConfigEntry

PARALLEL_UPDATES = 0


def _day_minutes(day: DaySchedule | None) -> int | None:
    """Minutes without power, only when the day has a real schedule."""
    if day is None or day.status not in (DAY_STATUS_SCHEDULE, DAY_STATUS_NO_OUTAGES):
        return None
    return day.off_minutes


def _updated(snapshot: Snapshot) -> datetime | None:
    moments = [
        day.updated_at
        for day in (snapshot.today, snapshot.tomorrow)
        if day is not None and day.updated_at is not None
    ]
    return max(moments) if moments else None


def _day_attributes(day: DaySchedule | None) -> dict[str, Any] | None:
    if day is None:
        return None
    return {
        "date": day.date.isoformat(),
        "status": day.status,
        "outages": [{"from": o.start_text, "to": o.end_text, "type": o.kind} for o in day.outages],
        "off_minutes": day.off_minutes,
        "possible_minutes": day.maybe_minutes,
    }


def _electricity_attributes(queue: QueueData, snapshot: Snapshot) -> dict[str, Any]:
    """Everything the dashboard card needs, in one place."""
    info = queue.info
    return {
        "queue": info.code,
        "queue_label": info.label,
        "queue_name": info.name,
        "region": info.region,
        "company": info.operator,
        "railway": info.railway,
        "today": _day_attributes(snapshot.today),
        "tomorrow": _day_attributes(snapshot.tomorrow),
        "next_outage": snapshot.next_outage.start if snapshot.next_outage else None,
        "next_outage_end": snapshot.next_outage.end if snapshot.next_outage else None,
        "current_end": snapshot.current.end if snapshot.current else None,
        "power_on_at": snapshot.power_on_at,
        "updated_at": _updated(snapshot),
    }


@dataclass(frozen=True, kw_only=True)
class UkraineEnergySensorDescription(SensorEntityDescription):
    """Describes a queue sensor."""

    value_fn: Callable[[Snapshot], Any]
    attributes_fn: Callable[[QueueData, Snapshot], dict[str, Any] | None] | None = None


SENSORS: tuple[UkraineEnergySensorDescription, ...] = (
    UkraineEnergySensorDescription(
        key="electricity",
        translation_key="electricity",
        device_class=SensorDeviceClass.ENUM,
        options=ELECTRICITY_STATES,
        value_fn=lambda s: s.state,
        attributes_fn=_electricity_attributes,
    ),
    UkraineEnergySensorDescription(
        key="next_outage",
        translation_key="next_outage",
        device_class=SensorDeviceClass.TIMESTAMP,
        value_fn=lambda s: s.next_outage.start if s.next_outage else None,
        attributes_fn=lambda q, s: {"end": s.next_outage.end if s.next_outage else None},
    ),
    UkraineEnergySensorDescription(
        key="power_on",
        translation_key="power_on",
        device_class=SensorDeviceClass.TIMESTAMP,
        value_fn=lambda s: s.power_on_at,
    ),
    UkraineEnergySensorDescription(
        key="next_possible_outage",
        translation_key="next_possible_outage",
        device_class=SensorDeviceClass.TIMESTAMP,
        entity_registry_enabled_default=False,
        value_fn=lambda s: s.next_possible_outage.start if s.next_possible_outage else None,
        attributes_fn=lambda q, s: {
            "end": s.next_possible_outage.end if s.next_possible_outage else None
        },
    ),
    UkraineEnergySensorDescription(
        key="outage_today",
        translation_key="outage_today",
        device_class=SensorDeviceClass.DURATION,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfTime.MINUTES,
        suggested_unit_of_measurement=UnitOfTime.HOURS,
        suggested_display_precision=1,
        value_fn=lambda s: _day_minutes(s.today),
    ),
    UkraineEnergySensorDescription(
        key="outage_tomorrow",
        translation_key="outage_tomorrow",
        device_class=SensorDeviceClass.DURATION,
        native_unit_of_measurement=UnitOfTime.MINUTES,
        suggested_unit_of_measurement=UnitOfTime.HOURS,
        suggested_display_precision=1,
        value_fn=lambda s: _day_minutes(s.tomorrow),
    ),
    UkraineEnergySensorDescription(
        key="schedule_updated",
        translation_key="schedule_updated",
        device_class=SensorDeviceClass.TIMESTAMP,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=_updated,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: UkraineEnergyConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the sensors."""
    async_setup_queue_entities(
        entry.runtime_data,
        async_add_entities,
        lambda hub, queue_id: (
            UkraineEnergySensor(hub, queue_id, description) for description in SENSORS
        ),
    )


class UkraineEnergySensor(UkraineEnergyQueueEntity, SensorEntity):
    """A sensor of a followed queue."""

    entity_description: UkraineEnergySensorDescription
    # Schedule details change every day and are only useful "now": keep them
    # out of the recorder database so it does not grow.
    _unrecorded_attributes = frozenset(
        {
            "queue",
            "queue_label",
            "queue_name",
            "region",
            "company",
            "railway",
            "today",
            "tomorrow",
            "next_outage",
            "next_outage_end",
            "current_end",
            "power_on_at",
            "updated_at",
            "end",
        }
    )

    def __init__(
        self,
        hub: UkraineEnergyHub,
        queue_id: int,
        description: UkraineEnergySensorDescription,
    ) -> None:
        """Initialize the sensor."""
        super().__init__(hub, queue_id, description.key)
        self.entity_description = description

    @property
    def native_value(self) -> Any:
        """Return the state."""
        snapshot = self.snapshot
        return None if snapshot is None else self.entity_description.value_fn(snapshot)

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        """Return extra attributes."""
        if self.entity_description.attributes_fn is None:
            return None
        queue, snapshot = self.queue, self.snapshot
        if queue is None or snapshot is None:
            return None
        return self.entity_description.attributes_fn(queue, snapshot)
