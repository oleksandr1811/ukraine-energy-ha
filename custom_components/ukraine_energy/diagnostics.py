"""Diagnostics download (secrets and personal data redacted)."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.const import CONF_API_KEY
from homeassistant.core import HomeAssistant

from .const import VERSION

if TYPE_CHECKING:
    from . import UkraineEnergyConfigEntry

TO_REDACT = {CONF_API_KEY, "unique_id", "userId", "url", "title"}


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: UkraineEnergyConfigEntry
) -> dict[str, Any]:
    """Return diagnostics for a config entry."""
    hub = entry.runtime_data
    return {
        "version": VERSION,
        "entry": async_redact_data(entry.as_dict(), TO_REDACT),
        "account": async_redact_data(hub.account, TO_REDACT),
        "connection": hub.diagnostics(),
        "queues": [
            {
                **queue.as_dict(),
                "name": "**REDACTED**" if queue.info.name else None,
                "snapshot": {
                    "state": snapshot.state if (snapshot := hub.snapshots.get(queue_id)) else None,
                    "next_change": snapshot.next_change if snapshot else None,
                },
            }
            for queue_id, queue in hub.queues.items()
        ],
    }
