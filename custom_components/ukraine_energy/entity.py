"""Base entities of the Ukraine Energy integration."""

from __future__ import annotations

from collections.abc import Callable, Iterable
from typing import TYPE_CHECKING

from homeassistant.core import callback
from homeassistant.helpers.entity import Entity

from .hub import UkraineEnergyHub
from .models import QueueData
from .schedule import Snapshot

if TYPE_CHECKING:
    from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback


class UkraineEnergyEntity(Entity):
    """An entity that is updated by the hub (never polled)."""

    _attr_has_entity_name = True
    _attr_should_poll = False

    def __init__(self, hub: UkraineEnergyHub) -> None:
        """Initialize the entity."""
        self.hub = hub

    async def async_added_to_hass(self) -> None:
        """Subscribe to hub updates."""
        await super().async_added_to_hass()
        self.async_on_remove(self.hub.async_add_listener(self._handle_hub_update))

    @callback
    def _handle_hub_update(self) -> None:
        """Write the state; Home Assistant skips it if nothing changed."""
        self.async_write_ha_state()


class UkraineEnergyQueueEntity(UkraineEnergyEntity):
    """An entity that belongs to one followed queue."""

    def __init__(self, hub: UkraineEnergyHub, queue_id: int, key: str) -> None:
        """Initialize the entity."""
        super().__init__(hub)
        self.queue_id = queue_id
        self._attr_unique_id = f"{hub.queue_identifier(queue_id)}_{key}"
        self._attr_device_info = hub.queue_device_info(queue_id)

    @property
    def available(self) -> bool:
        """Return True while the queue is followed."""
        return self.queue_id in self.hub.queues

    @property
    def queue(self) -> QueueData | None:
        """Return the queue data."""
        return self.hub.queues.get(self.queue_id)

    @property
    def snapshot(self) -> Snapshot | None:
        """Return the current state of the queue's schedule."""
        return self.hub.snapshots.get(self.queue_id)


def async_setup_queue_entities(
    hub: UkraineEnergyHub,
    async_add_entities: AddConfigEntryEntitiesCallback,
    factory: Callable[[UkraineEnergyHub, int], Iterable[Entity]],
) -> None:
    """Add entities for known queues and for queues that appear later."""

    @callback
    def add(queue_ids: list[int]) -> None:
        entities = [
            entity
            for queue_id in queue_ids
            if queue_id in hub.queues
            for entity in factory(hub, queue_id)
        ]
        if entities:
            async_add_entities(entities)

    add(list(hub.queues))
    hub.entry.async_on_unload(hub.async_add_queue_listener(add))
