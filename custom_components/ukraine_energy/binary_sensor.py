"""Connection status of the account (diagnostic)."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
)
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant

from .entity import UkraineEnergyEntity
from .hub import UkraineEnergyHub

if TYPE_CHECKING:
    from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

    from . import UkraineEnergyConfigEntry

PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant,
    entry: UkraineEnergyConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the connection sensor."""
    async_add_entities([UkraineEnergyConnectionSensor(entry.runtime_data)])


class UkraineEnergyConnectionSensor(UkraineEnergyEntity, BinarySensorEntity):
    """On while the real-time stream from the API is open."""

    _attr_device_class = BinarySensorDeviceClass.CONNECTIVITY
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_translation_key = "connection"
    _unrecorded_attributes = frozenset(
        {"transport", "plan", "connected_since", "last_data", "last_error", "next_retry"}
    )

    def __init__(self, hub: UkraineEnergyHub) -> None:
        """Initialize the sensor."""
        super().__init__(hub)
        self._attr_unique_id = f"{hub.account_id}_connection"
        self._attr_device_info = hub.account_device_info()

    @property
    def is_on(self) -> bool:
        """Return True if the stream is connected."""
        return self.hub.connected

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return details useful for troubleshooting."""
        hub = self.hub
        return {
            "transport": hub.transport,
            "plan": hub.plan,
            "connected_since": hub.connected_since,
            "last_data": hub.last_data,
            "last_error": None if hub.connected else hub.last_error,
            "next_retry": None if hub.connected else hub.next_retry,
        }
