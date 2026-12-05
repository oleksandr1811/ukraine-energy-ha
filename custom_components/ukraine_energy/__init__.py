"""Ukraine Energy: power outage schedules for every region of Ukraine.

Schedules come from the Telegram bot "Tviy Elektryk" (@tviy_elektrik_bot)
through its official API, pushed in real time over Server-Sent Events.
"""

from __future__ import annotations

from pathlib import Path

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_API_KEY, Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.device_registry import DeviceEntry
from homeassistant.helpers.typing import ConfigType
from homeassistant.util.hass_dict import HassKey

from .api import UkraineEnergyApiClient
from .const import CARD_FILENAME, CARD_URL, DOMAIN, USER_AGENT, VERSION
from .hub import UkraineEnergyHub, async_remove_stored_data

PLATFORMS: list[Platform] = [
    Platform.BINARY_SENSOR,
    Platform.CALENDAR,
    Platform.EVENT,
    Platform.SENSOR,
]

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)

type UkraineEnergyConfigEntry = ConfigEntry[UkraineEnergyHub]

_FRONTEND_KEY: HassKey[dict[str, bool]] = HassKey(f"{DOMAIN}_frontend")


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Set up the integration (nothing to do without a config entry)."""
    return True


async def async_setup_entry(hass: HomeAssistant, entry: UkraineEnergyConfigEntry) -> bool:
    """Set up Ukraine Energy from a config entry."""
    client = UkraineEnergyApiClient(
        async_get_clientsession(hass), entry.data[CONF_API_KEY], user_agent=USER_AGENT
    )
    hub = UkraineEnergyHub(hass, entry, client)
    await hub.async_load()
    entry.runtime_data = hub

    # The account device exists before the queue devices that link to it.
    hub.async_register_account_device()
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    await _async_register_card(hass)
    hub.async_start()
    return True


async def async_unload_entry(hass: HomeAssistant, entry: UkraineEnergyConfigEntry) -> bool:
    """Unload a config entry."""
    unloaded = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unloaded:
        await entry.runtime_data.async_stop()
        if not hass.config_entries.async_loaded_entries(DOMAIN):
            _unregister_card(hass)
    return unloaded


async def async_remove_entry(hass: HomeAssistant, entry: UkraineEnergyConfigEntry) -> None:
    """Clean up everything the integration stored when it is deleted."""
    await async_remove_stored_data(hass, entry)


async def async_remove_config_entry_device(
    hass: HomeAssistant, entry: UkraineEnergyConfigEntry, device: DeviceEntry
) -> bool:
    """Allow deleting a device only if its queue is no longer followed."""
    hub = entry.runtime_data
    identifiers = {identifier for domain, identifier in device.identifiers if domain == DOMAIN}
    if hub.account_id in identifiers:
        return False
    return not any(hub.queue_identifier(queue_id) in identifiers for queue_id in hub.queues)


async def _async_register_card(hass: HomeAssistant) -> None:
    """Serve the dashboard card and load it in every dashboard automatically."""
    state = hass.data.setdefault(_FRONTEND_KEY, {"static": False, "js": False})
    if getattr(hass, "http", None) is None or "frontend" not in hass.config.components:
        return
    if not state["static"]:
        from homeassistant.components.http import StaticPathConfig

        path = Path(__file__).parent / "frontend" / CARD_FILENAME
        await hass.http.async_register_static_paths(
            [StaticPathConfig(CARD_URL, str(path), cache_headers=True)]
        )
        state["static"] = True
    if not state["js"]:
        from homeassistant.components.frontend import add_extra_js_url

        add_extra_js_url(hass, f"{CARD_URL}?v={VERSION}")
        state["js"] = True


def _unregister_card(hass: HomeAssistant) -> None:
    state = hass.data.get(_FRONTEND_KEY)
    if not state or not state["js"]:
        return
    from homeassistant.components.frontend import remove_extra_js_url

    remove_extra_js_url(hass, f"{CARD_URL}?v={VERSION}")
    state["js"] = False
