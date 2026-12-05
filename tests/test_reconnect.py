"""The connection loop must be polite: never get a user's key rate-limited."""

from __future__ import annotations

from datetime import date, timedelta
from itertools import pairwise
import logging
from unittest.mock import patch

from freezegun.api import FrozenDateTimeFactory
from homeassistant.core import HomeAssistant
from homeassistant.helpers import issue_registry as ir
from homeassistant.util import dt as dt_util
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.ukraine_energy.api import (
    UkraineEnergyApiError,
    UkraineEnergyBannedError,
    UkraineEnergyConnectionError,
    UkraineEnergyRateLimitError,
)
from custom_components.ukraine_energy.const import (
    CONNECTION_WINDOW,
    DOMAIN,
    ERROR_BACKOFF,
    MAX_CONNECTIONS_PER_WINDOW,
    POLL_INTERVAL,
    RATE_LIMITED_MIN_DELAY,
    SESSION_BUSY_BACKOFF,
)

from .conftest import (
    CLOSE,
    FakeClient,
    FakeClock,
    SleepControl,
    default_queue,
    make_day,
    me_payload,
    settle,
)

TODAY = date(2026, 12, 5)
START = "2026-12-05 08:00:00+00:00"


@pytest.fixture
def client(fake_clock: FakeClock) -> FakeClient:
    """Fake client on the fake clock."""
    queue = default_queue(make_day(TODAY, [("08:00", "12:00", "off")]))
    fake = FakeClient(me_payload([queue]), clock=fake_clock)
    fake.snapshot_on_open = [queue]
    return fake


async def run(hass: HomeAssistant, entry: MockConfigEntry, client: FakeClient) -> None:
    """Set up the entry with the fake client and let it run."""
    with patch("custom_components.ukraine_energy.UkraineEnergyApiClient", return_value=client):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await settle(hass)


async def stop(hass: HomeAssistant, entry: MockConfigEntry, no_sleep: SleepControl) -> None:
    """Unload the entry."""
    no_sleep.release()
    await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


def assert_window_respected(opens: list[float]) -> None:
    """No more than MAX_CONNECTIONS_PER_WINDOW successful connections in any window."""
    n = MAX_CONNECTIONS_PER_WINDOW
    for i in range(len(opens) - n):
        assert opens[i + n] - opens[i] >= CONNECTION_WINDOW, opens


async def test_backoff_grows_and_warns_once(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_entry: MockConfigEntry,
    client: FakeClient,
    no_sleep: SleepControl,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Network errors back off exponentially; the log is not spammed."""
    freezer.move_to(START)
    client.stream_errors = [UkraineEnergyConnectionError("down")] * 7
    with caplog.at_level(logging.DEBUG, logger="custom_components.ukraine_energy"):
        await run(hass, mock_entry, client)
    assert client.attempts == 8
    assert len(client.opens) == 1
    for delay, base in zip(no_sleep.delays, ERROR_BACKOFF, strict=True):
        assert base <= delay <= base * 1.5 + 15
    warnings = [
        r for r in caplog.records if r.levelno >= logging.WARNING and "Cannot reach" in r.message
    ]
    assert len(warnings) == 1
    assert "restored" in caplog.text
    assert client.me_calls == 1  # the account is not re-fetched on every retry
    await stop(hass, mock_entry, no_sleep)


async def test_server_closing_streams_never_triggers_rate_limit(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_entry: MockConfigEntry,
    client: FakeClient,
    no_sleep: SleepControl,
) -> None:
    """Even if the server drops every stream right away, we stay within the limit."""
    freezer.move_to(START)
    for _ in range(12):
        client.events.put_nowait(CLOSE)
    await run(hass, mock_entry, client)
    assert len(client.opens) == 13
    assert_window_respected(client.opens)
    await stop(hass, mock_entry, no_sleep)


async def test_connection_limit_survives_restart(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_entry: MockConfigEntry,
    client: FakeClient,
    fake_clock: FakeClock,
    no_sleep: SleepControl,
    hass_storage: dict,
) -> None:
    """Restarting Home Assistant repeatedly does not get the key rate-limited."""
    freezer.move_to(START)
    now = fake_clock.time()
    previous = [now - 100, now - 60, now - 20]
    hass_storage[f"{DOMAIN}.{mock_entry.entry_id}"] = {
        "version": 1,
        "minor_version": 1,
        "key": f"{DOMAIN}.{mock_entry.entry_id}",
        "data": {"queues": [], "connections": previous},
    }
    await run(hass, mock_entry, client)
    assert len(client.opens) == 1
    assert client.opens[0] - previous[0] >= CONNECTION_WINDOW
    assert_window_respected([*previous, *client.opens])
    await stop(hass, mock_entry, no_sleep)


async def test_healthy_stream_closed_by_server_reconnects_soon(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_entry: MockConfigEntry,
    client: FakeClient,
    fake_clock: FakeClock,
    no_sleep: SleepControl,
) -> None:
    """A long-lived stream closed by the server (deploy) comes back within a minute."""
    freezer.move_to(START)
    await run(hass, mock_entry, client)
    fake_clock.advance(3600)
    client.close()
    await settle(hass)
    assert len(client.opens) == 2
    assert 15 <= no_sleep.delays[0] <= 60


async def test_too_many_sessions(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_entry: MockConfigEntry,
    client: FakeClient,
    no_sleep: SleepControl,
) -> None:
    """Another app holding the session: long pauses, a repair issue, then recovery."""
    freezer.move_to(START)
    busy = UkraineEnergyRateLimitError(429, "too_many_sessions")
    client.stream_errors = [busy] * 4
    no_sleep.block_after = 3
    await run(hass, mock_entry, client)
    registry = ir.async_get(hass)
    issue_id = f"session_busy_{mock_entry.entry_id}"
    assert registry.async_get_issue(DOMAIN, issue_id) is not None
    # The queue is known from /v1/me, but there is no schedule yet.
    assert hass.states.get("sensor.dim_electricity").state == "unknown"
    no_sleep.release()
    await settle(hass)
    assert len(client.opens) == 1
    assert registry.async_get_issue(DOMAIN, issue_id) is None
    for delay, base in zip(no_sleep.delays, SESSION_BUSY_BACKOFF, strict=False):
        assert delay >= base
    await stop(hass, mock_entry, no_sleep)


async def test_rate_limited_waits_at_least_ten_minutes(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_entry: MockConfigEntry,
    client: FakeClient,
    no_sleep: SleepControl,
) -> None:
    """A 429 rate_limited is always honored for at least 10 minutes."""
    freezer.move_to(START)
    client.stream_errors = [
        UkraineEnergyRateLimitError(
            429, "rate_limited", retry_at=dt_util.utcnow() + timedelta(seconds=30)
        )
    ]
    await run(hass, mock_entry, client)
    assert no_sleep.delays[0] >= RATE_LIMITED_MIN_DELAY
    assert len(client.opens) == 1
    await stop(hass, mock_entry, no_sleep)


async def test_api_ban_is_respected_and_reported(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_entry: MockConfigEntry,
    client: FakeClient,
    no_sleep: SleepControl,
) -> None:
    """A temporary API ban: wait until it ends and tell the user why."""
    freezer.move_to(START)
    client.stream_errors = [
        UkraineEnergyBannedError(403, "api_banned", retry_at=dt_util.utcnow() + timedelta(hours=24))
    ]
    no_sleep.block_after = 0
    await run(hass, mock_entry, client)
    issue = ir.async_get(hass).async_get_issue(DOMAIN, f"api_banned_{mock_entry.entry_id}")
    assert issue is not None
    assert issue.translation_placeholders["until"].startswith("2026-12-06")
    no_sleep.release()
    await settle(hass)
    assert no_sleep.delays[0] >= 24 * 3600
    assert ir.async_get(hass).async_get_issue(DOMAIN, f"api_banned_{mock_entry.entry_id}") is None
    await stop(hass, mock_entry, no_sleep)


async def test_unexpected_server_error_backs_off(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_entry: MockConfigEntry,
    client: FakeClient,
    no_sleep: SleepControl,
) -> None:
    """5xx answers are retried with backoff, like network errors."""
    freezer.move_to(START)
    client.stream_errors = [UkraineEnergyApiError(500, "internal_error")] * 2
    await run(hass, mock_entry, client)
    assert len(client.opens) == 1
    assert no_sleep.delays[0] >= ERROR_BACKOFF[0]
    assert no_sleep.delays[1] >= ERROR_BACKOFF[1]
    await stop(hass, mock_entry, no_sleep)


async def test_premium_polls_while_stream_is_down(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_entry: MockConfigEntry,
    client: FakeClient,
    fake_clock: FakeClock,
    no_sleep: SleepControl,
) -> None:
    """Premium accounts fall back to polling, gently, while the stream is down."""
    freezer.move_to(START)
    queue = default_queue(make_day(TODAY, [("08:00", "11:00", "off")]))
    client.me = me_payload([queue], plan="premium")
    client.snapshot_on_open = []
    client.schedule = {"queues": [queue]}
    client.stream_errors = [UkraineEnergyConnectionError("blocked")] * 12
    poll_times: list[float] = []
    original = client.async_get_schedule

    async def tracked() -> dict:
        poll_times.append(fake_clock.time())
        return await original()

    client.async_get_schedule = tracked  # type: ignore[method-assign]
    await run(hass, mock_entry, client)
    assert poll_times, "polling fallback did not run"
    assert all(b - a >= POLL_INTERVAL for a, b in pairwise(poll_times))
    assert hass.states.get("sensor.dim_power_back_on").state == "2026-12-05T09:00:00+00:00"
    await stop(hass, mock_entry, no_sleep)


async def test_free_plan_never_polls(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_entry: MockConfigEntry,
    client: FakeClient,
    no_sleep: SleepControl,
) -> None:
    """Free accounts cannot poll, so they never try."""
    freezer.move_to(START)
    client.stream_errors = [UkraineEnergyConnectionError("blocked")] * 10
    await run(hass, mock_entry, client)
    assert client.polls == 0
    await stop(hass, mock_entry, no_sleep)
