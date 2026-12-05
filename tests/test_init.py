"""End-to-end tests of the integration inside Home Assistant."""

from __future__ import annotations

from collections.abc import Generator
from datetime import date, datetime
from typing import Any
from unittest.mock import patch

from freezegun.api import FrozenDateTimeFactory
from homeassistant.components.calendar import DOMAIN as CALENDAR_DOMAIN
from homeassistant.config_entries import SOURCE_REAUTH, ConfigEntryState
from homeassistant.const import STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.util import dt as dt_util
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry, async_fire_time_changed

from custom_components.ukraine_energy.api import (
    UkraineEnergyAuthError,
    UkraineEnergyConnectionError,
)
from custom_components.ukraine_energy.const import DOMAIN
from custom_components.ukraine_energy.diagnostics import async_get_config_entry_diagnostics

from .conftest import (
    API_KEY,
    USER_ID,
    FakeClient,
    SleepControl,
    default_queue,
    make_day,
    me_payload,
    settle,
)
from .fake_api import make_queue

TODAY = date(2026, 12, 5)
TOMORROW = date(2026, 12, 6)
# 10:00 in Kyiv (UTC+2 in December)
START = "2026-12-05 08:00:00+00:00"

ELECTRICITY = "sensor.dim_electricity"
NEXT_OUTAGE = "sensor.dim_next_outage"
POWER_ON = "sensor.dim_power_back_on"
OUTAGE_TODAY = "sensor.dim_outage_time_today"
OUTAGE_TOMORROW = "sensor.dim_outage_time_tomorrow"
UPDATED = "sensor.dim_schedule_updated"
CALENDAR = "calendar.dim_outages"
EVENT = "event.dim_schedule_update"
CONNECTION = "binary_sensor.ukraine_energy_connection"


def get_device(
    hass: HomeAssistant, entry: MockConfigEntry, identifier: str
) -> dr.DeviceEntry | None:
    """Find a device of the entry (works before and after Home Assistant 2026.8)."""
    registry = dr.async_get(hass)
    if hasattr(registry, "async_get_device_by_identifier"):
        return registry.async_get_device_by_identifier((DOMAIN, identifier), entry.entry_id)
    return registry.async_get_device(identifiers={(DOMAIN, identifier)})


def queue_today(**kwargs: Any) -> dict[str, Any]:
    """The default queue with a realistic schedule."""
    return default_queue(
        make_day(
            TODAY,
            [("08:00", "12:00", "off"), ("18:00", "20:00", "maybe"), ("22:00", "24:00", "off")],
            updated_at="2026-12-04T19:41:07.000Z",
        ),
        kwargs.get(
            "tomorrow",
            make_day(
                TOMORROW,
                [("00:00", "02:00", "off"), ("14:00", "16:00", "off")],
                updated_at="2026-12-04T19:41:07.000Z",
            ),
        ),
    )


@pytest.fixture
def client() -> FakeClient:
    """Return a fake API client with one queue."""
    queue = queue_today()
    fake = FakeClient(me_payload([queue]))
    fake.snapshot_on_open = [queue]
    return fake


@pytest.fixture
def patched_client(client: FakeClient) -> Generator[FakeClient]:
    """Make the integration use the fake client."""
    with patch("custom_components.ukraine_energy.UkraineEnergyApiClient", return_value=client):
        yield client


async def setup_entry(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    """Set up the entry and let the stream deliver the snapshot."""
    assert await hass.config_entries.async_setup(entry.entry_id)
    await settle(hass)


@pytest.fixture
async def loaded(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_entry: MockConfigEntry,
    patched_client: FakeClient,
) -> MockConfigEntry:
    """A loaded entry at 10:00 Kyiv time, during an outage."""
    freezer.move_to(START)
    await setup_entry(hass, mock_entry)
    yield mock_entry
    if mock_entry.state is ConfigEntryState.LOADED:
        await hass.config_entries.async_unload(mock_entry.entry_id)
        await hass.async_block_till_done()


async def test_entities_and_states(
    hass: HomeAssistant, loaded: MockConfigEntry, client: FakeClient
) -> None:
    """A queue becomes a device with useful, correct entities."""
    state = hass.states.get(ELECTRICITY)
    assert state.state == "outage"
    assert state.attributes["queue"] == "3.1"
    assert state.attributes["company"] == "Хмельницькобленерго"
    assert state.attributes["today"]["outages"][0] == {
        "from": "08:00",
        "to": "12:00",
        "type": "off",
    }
    assert state.attributes["tomorrow"]["date"] == "2026-12-06"

    assert hass.states.get(POWER_ON).state == "2026-12-05T10:00:00+00:00"
    # 22:00 today and 00:00-02:00 tomorrow are one outage
    next_outage = hass.states.get(NEXT_OUTAGE)
    assert next_outage.state == "2026-12-05T20:00:00+00:00"
    assert next_outage.attributes["end"] == datetime.fromisoformat("2026-12-06T00:00:00+00:00")
    assert float(hass.states.get(OUTAGE_TODAY).state) == pytest.approx(6.0)
    assert float(hass.states.get(OUTAGE_TOMORROW).state) == pytest.approx(4.0)
    assert hass.states.get(UPDATED).state == "2026-12-04T19:41:07+00:00"
    assert hass.states.get(CALENDAR).state == "on"
    assert hass.states.get(CALENDAR).attributes["message"] == "Power outage"
    assert hass.states.get(EVENT).state == STATE_UNKNOWN  # nothing fired yet
    assert hass.states.get(CONNECTION).state == "on"

    device = get_device(hass, loaded, f"{USER_ID}_412")
    assert device.name == "Дім"
    assert device.manufacturer == "Хмельницькобленерго"
    assert device.model == "Черга 3.1"
    account = get_device(hass, loaded, str(USER_ID))
    assert device.via_device_id == account.id

    # The optional entity exists but is disabled by default.
    registry = er.async_get(hass)
    assert (
        registry.async_get("sensor.dim_next_possible_outage").disabled_by
        is er.RegistryEntryDisabler.INTEGRATION
    )


async def test_schedule_details_are_not_recorded(
    hass: HomeAssistant, loaded: MockConfigEntry
) -> None:
    """Large schedule attributes stay out of the recorder database."""
    from custom_components.ukraine_energy.sensor import UkraineEnergySensor

    unrecorded = UkraineEnergySensor._Entity__combined_unrecorded_attributes
    assert {"today", "tomorrow", "next_outage", "power_on_at", "end"} <= unrecorded


async def test_state_follows_the_clock(
    hass: HomeAssistant, loaded: MockConfigEntry, freezer: FrozenDateTimeFactory
) -> None:
    """States change exactly at outage boundaries, without polling."""
    for moment, expected, power_on in (
        ("2026-12-05 10:00:00+00:00", "power_on", "2026-12-06T00:00:00+00:00"),  # 12:00
        ("2026-12-05 16:00:00+00:00", "possible_outage", "2026-12-06T00:00:00+00:00"),  # 18:00
        ("2026-12-05 18:00:00+00:00", "power_on", "2026-12-06T00:00:00+00:00"),  # 20:00
        ("2026-12-05 20:00:00+00:00", "outage", "2026-12-06T00:00:00+00:00"),  # 22:00
        # After midnight tomorrow's schedule is used as today's.
        ("2026-12-05 22:30:00+00:00", "outage", "2026-12-06T00:00:00+00:00"),  # 00:30
        ("2026-12-06 00:00:00+00:00", "power_on", "2026-12-06T14:00:00+00:00"),  # 02:00
    ):
        freezer.move_to(moment)
        async_fire_time_changed(hass, dt_util.utcnow())
        await hass.async_block_till_done()
        assert hass.states.get(ELECTRICITY).state == expected, moment
        assert hass.states.get(POWER_ON).state == power_on, moment
    assert hass.states.get(ELECTRICITY).attributes["today"]["date"] == "2026-12-06"
    assert hass.states.get(ELECTRICITY).attributes["tomorrow"] is None
    assert hass.states.get(OUTAGE_TOMORROW).state == STATE_UNKNOWN


async def test_schedule_events(
    hass: HomeAssistant, loaded: MockConfigEntry, client: FakeClient
) -> None:
    """Changes fire events with a ready-to-send summary; duplicates do not."""
    changed = queue_today()
    changed["today"] = make_day(TODAY, [("08:00", "13:00", "off")])
    client.push("schedule", {"type": "changed", "date": "2026-12-05", "queue": changed})
    await settle(hass)
    state = hass.states.get(EVENT)
    assert state.attributes["event_type"] == "changed"
    assert state.attributes["day"] == "today"
    assert state.attributes["summary"] == "08:00–13:00"
    assert state.attributes["off_minutes"] == 300
    assert hass.states.get(POWER_ON).state == "2026-12-05T11:00:00+00:00"
    fired_at = state.state

    # Same content again (e.g. a duplicate delivery): no new event.
    client.push("schedule", {"type": "changed", "date": "2026-12-05", "queue": changed})
    await settle(hass)
    assert hass.states.get(EVENT).state == fired_at


async def test_tomorrow_published_event(
    hass: HomeAssistant, freezer, mock_entry, client: FakeClient
) -> None:
    """Publishing tomorrow's schedule fires "published"."""
    freezer.move_to(START)
    queue = queue_today(tomorrow=None)
    client.me = me_payload([queue])
    client.snapshot_on_open = [queue]
    with patch("custom_components.ukraine_energy.UkraineEnergyApiClient", return_value=client):
        await setup_entry(hass, mock_entry)
        assert hass.states.get(OUTAGE_TOMORROW).state == STATE_UNKNOWN
        published = queue_today()
        client.push("schedule", {"type": "added", "date": "2026-12-06", "queue": published})
        await settle(hass)
        state = hass.states.get(EVENT)
        assert state.attributes["event_type"] == "published"
        assert state.attributes["day"] == "tomorrow"
        assert state.attributes["summary"] == "00:00–02:00, 14:00–16:00"
        assert float(hass.states.get(OUTAGE_TOMORROW).state) == pytest.approx(4.0)
        await hass.config_entries.async_unload(mock_entry.entry_id)


async def test_new_and_removed_queues(
    hass: HomeAssistant, loaded: MockConfigEntry, client: FakeClient
) -> None:
    """Queues added or removed in the bot appear and disappear by themselves."""
    office = make_queue(98, "15", "Офіс", make_day(TODAY), region="м. Київ", company="ДТЕК")
    client.push("schedule", {"type": "snapshot", "date": "2026-12-05", "queue": office})
    await settle(hass)
    assert hass.states.get("sensor.ofis_electricity").state == "power_on"

    client.push("queue_removed", {"queueId": 412})
    await settle(hass)
    assert get_device(hass, loaded, f"{USER_ID}_412") is None
    assert er.async_get(hass).async_get(ELECTRICITY) is None
    assert hass.states.get(ELECTRICITY) is None


async def test_queue_renamed_in_bot(
    hass: HomeAssistant, loaded: MockConfigEntry, client: FakeClient
) -> None:
    """A new name in the bot renames the device (entity ids stay stable)."""
    renamed = queue_today()
    renamed["name"] = "Дача"
    client.push("schedule", {"type": "snapshot", "date": "2026-12-05", "queue": renamed})
    await settle(hass)
    device = get_device(hass, loaded, f"{USER_ID}_412")
    assert device.name == "Дача"
    assert hass.states.get(ELECTRICITY) is not None


async def test_cached_data_survives_restart_offline(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_entry: MockConfigEntry,
    client: FakeClient,
    no_sleep: SleepControl,
) -> None:
    """After a restart without internet the last schedules are still shown."""
    freezer.move_to(START)
    with patch("custom_components.ukraine_energy.UkraineEnergyApiClient", return_value=client):
        await setup_entry(hass, mock_entry)
        assert hass.states.get(ELECTRICITY).state == "outage"
        await hass.config_entries.async_unload(mock_entry.entry_id)
        await hass.async_block_till_done()

    offline = FakeClient(UkraineEnergyConnectionError("offline"))  # type: ignore[arg-type]
    offline.stream_errors = [UkraineEnergyConnectionError("offline")] * 50
    no_sleep.block_after = 3
    with patch("custom_components.ukraine_energy.UkraineEnergyApiClient", return_value=offline):
        await setup_entry(hass, mock_entry)
        assert hass.states.get(ELECTRICITY).state == "outage"
        assert hass.states.get(POWER_ON).state == "2026-12-05T10:00:00+00:00"
        assert hass.states.get(CONNECTION).state == "off"
        assert hass.states.get(CONNECTION).attributes["last_error"] == "offline"
        await hass.config_entries.async_unload(mock_entry.entry_id)
    no_sleep.release()


async def test_stale_cached_queue_is_removed(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_entry: MockConfigEntry,
    client: FakeClient,
) -> None:
    """A queue deleted in the bot while Home Assistant was off disappears."""
    freezer.move_to(START)
    with patch("custom_components.ukraine_energy.UkraineEnergyApiClient", return_value=client):
        await setup_entry(hass, mock_entry)
        await hass.config_entries.async_unload(mock_entry.entry_id)
        await hass.async_block_till_done()
        client.me = me_payload([])
        client.snapshot_on_open = []
        await setup_entry(hass, mock_entry)
        assert hass.states.get(ELECTRICITY) is None
        assert get_device(hass, mock_entry, f"{USER_ID}_412") is None
        # ... and the user is told how to add queues.
        from homeassistant.helpers import issue_registry as ir

        assert ir.async_get(hass).async_get_issue(DOMAIN, f"no_queues_{mock_entry.entry_id}")
        await hass.config_entries.async_unload(mock_entry.entry_id)


async def test_invalid_key_starts_reauth(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_entry: MockConfigEntry,
    client: FakeClient,
) -> None:
    """A key replaced in the bot asks the user for the new one, without hammering the API."""
    freezer.move_to(START)
    client.me = UkraineEnergyAuthError(401, "unauthorized")
    with patch("custom_components.ukraine_energy.UkraineEnergyApiClient", return_value=client):
        await setup_entry(hass, mock_entry)
    flows = hass.config_entries.flow.async_progress()
    assert [flow["context"]["source"] for flow in flows] == [SOURCE_REAUTH]
    assert client.attempts == 0
    assert client.me_calls == 1
    await hass.config_entries.async_unload(mock_entry.entry_id)


async def test_calendar_events(hass: HomeAssistant, loaded: MockConfigEntry) -> None:
    """The calendar lists outages for the dashboard and calendar triggers."""
    await hass.config.async_set_time_zone("Europe/Kyiv")
    result = await hass.services.async_call(
        CALENDAR_DOMAIN,
        "get_events",
        {
            "entity_id": CALENDAR,
            "start_date_time": "2026-12-05T00:00:00+02:00",
            "duration": {"hours": 48},
        },
        blocking=True,
        return_response=True,
    )
    events = result[CALENDAR]["events"]
    assert [(e["start"], e["end"], e["summary"]) for e in events] == [
        ("2026-12-05T08:00:00+02:00", "2026-12-05T12:00:00+02:00", "Power outage"),
        ("2026-12-05T18:00:00+02:00", "2026-12-05T20:00:00+02:00", "Possible power outage"),
        ("2026-12-05T22:00:00+02:00", "2026-12-06T02:00:00+02:00", "Power outage"),
        ("2026-12-06T14:00:00+02:00", "2026-12-06T16:00:00+02:00", "Power outage"),
    ]


async def test_diagnostics_redact_secrets(hass: HomeAssistant, loaded: MockConfigEntry) -> None:
    """Diagnostics never contain the key or personal data."""
    diagnostics = await async_get_config_entry_diagnostics(hass, loaded)
    text = str(diagnostics)
    assert API_KEY not in text
    assert str(USER_ID) not in text
    assert "Дім" not in text
    assert diagnostics["connection"]["connected"] is True
    assert diagnostics["queues"][0]["snapshot"]["state"] == "outage"


async def test_unload_and_remove_leave_nothing_behind(
    hass: HomeAssistant, loaded: MockConfigEntry, client: FakeClient, hass_storage: dict
) -> None:
    """Removing the integration deletes its cache, devices and stream."""
    await hass.config_entries.async_unload(loaded.entry_id)
    await hass.async_block_till_done()
    assert client.open_streams == 0
    assert hass.states.get(ELECTRICITY).state == STATE_UNAVAILABLE
    assert f"{DOMAIN}.{loaded.entry_id}" in hass_storage

    await hass.config_entries.async_remove(loaded.entry_id)
    await hass.async_block_till_done()
    assert f"{DOMAIN}.{loaded.entry_id}" not in hass_storage
    assert not dr.async_entries_for_config_entry(dr.async_get(hass), loaded.entry_id)
    assert hass.states.get(ELECTRICITY) is None
