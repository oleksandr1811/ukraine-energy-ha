"""Event entity fired when a queue's schedule is published or changed.

Ideal for notifications: "tomorrow's schedule is out" or "today's schedule
changed", with a ready-to-send summary in the event attributes.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from homeassistant.components.event import EventEntity
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.dispatcher import async_dispatcher_connect

from .const import EVENT_CHANGED, EVENT_PUBLISHED
from .entity import UkraineEnergyQueueEntity, async_setup_queue_entities
from .hub import UkraineEnergyHub, signal_queue_event

if TYPE_CHECKING:
    from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

    from . import UkraineEnergyConfigEntry

PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant,
    entry: UkraineEnergyConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the event entities."""
    async_setup_queue_entities(
        entry.runtime_data,
        async_add_entities,
        lambda hub, queue_id: (UkraineEnergyScheduleEvent(hub, queue_id),),
    )


class UkraineEnergyScheduleEvent(UkraineEnergyQueueEntity, EventEntity):
    """Fires "published" (a new day, usually tomorrow) or "changed"."""

    _attr_event_types = [EVENT_PUBLISHED, EVENT_CHANGED]  # noqa: RUF012 - HA convention
    _attr_translation_key = "schedule_update"

    def __init__(self, hub: UkraineEnergyHub, queue_id: int) -> None:
        """Initialize the event entity."""
        super().__init__(hub, queue_id, "schedule_update")

    async def async_added_to_hass(self) -> None:
        """Subscribe to schedule events of the queue."""
        await super().async_added_to_hass()
        self.async_on_remove(
            async_dispatcher_connect(
                self.hass,
                signal_queue_event(self.hub.entry.entry_id, self.queue_id),
                self._handle_schedule_event,
            )
        )

    @callback
    def _handle_schedule_event(self, event_type: str, attributes: dict[str, Any]) -> None:
        self._trigger_event(event_type, attributes)
        self.async_write_ha_state()
