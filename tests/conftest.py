"""Shared fixtures."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Generator
from contextlib import asynccontextmanager
import json
from typing import Any
from unittest.mock import patch

from homeassistant.const import CONF_API_KEY
from homeassistant.core import HomeAssistant
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.ukraine_energy.api import SseEvent
from custom_components.ukraine_energy.const import DOMAIN

from .fake_api import make_day, make_queue

API_KEY = "te_testkey0000000000000000000000"
USER_ID = 123456789

CLOSE = object()  # put into FakeClient.events to close the stream


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations: None) -> None:
    """Allow loading custom integrations in every test."""
    return


class FakeClock:
    """Monotonic and wall clock that only moves when told to."""

    def __init__(self, start: float = 1_800_000_000.0) -> None:
        """Initialize."""
        self.now = start

    def monotonic(self) -> float:
        """Return the monotonic time."""
        return self.now

    def time(self) -> float:
        """Return the wall clock time."""
        return self.now

    def advance(self, seconds: float) -> None:
        """Move the clock forward."""
        self.now += seconds


class FakeClient:
    """In-process stand-in for UkraineEnergyApiClient."""

    def __init__(self, me: dict[str, Any], clock: FakeClock | None = None) -> None:
        """Initialize."""
        self.me: dict[str, Any] | Exception = me
        self.schedule: dict[str, Any] | Exception = {"queues": []}
        self.stream_errors: list[Exception | None] = []
        self.events: asyncio.Queue[Any] = asyncio.Queue()
        self.clock = clock
        self.server_retry: float | None = None
        self.me_calls = 0
        self.polls = 0
        self.attempts = 0
        self.opens: list[float] = []
        self.open_streams = 0
        self.snapshot_on_open: list[dict[str, Any]] = []

    async def async_get_me(self) -> dict[str, Any]:
        """Return the account."""
        self.me_calls += 1
        if isinstance(self.me, Exception):
            raise self.me
        return self.me

    async def async_get_schedule(self) -> dict[str, Any]:
        """Return all schedules."""
        self.polls += 1
        if isinstance(self.schedule, Exception):
            raise self.schedule
        return self.schedule

    @asynccontextmanager
    async def async_open_stream(self) -> AsyncIterator[AsyncIterator[SseEvent]]:
        """Open a fake stream."""
        self.attempts += 1
        if self.stream_errors:
            error = self.stream_errors.pop(0)
            if error is not None:
                raise error
        self.opens.append(self.clock.time() if self.clock else 0.0)
        self.open_streams += 1
        try:
            yield self._iterate()
        finally:
            self.open_streams -= 1

    async def _iterate(self) -> AsyncIterator[SseEvent]:
        for queue in self.snapshot_on_open:
            yield sse(
                "schedule", {"type": "snapshot", "date": queue["today"]["date"], "queue": queue}
            )
        while True:
            item = await self.events.get()
            if item is CLOSE:
                return
            if isinstance(item, Exception):
                raise item
            yield item

    def push(self, event: str, data: Any) -> None:
        """Send an event on the open stream."""
        self.events.put_nowait(sse(event, data))

    def close(self) -> None:
        """Close the stream from the server side."""
        self.events.put_nowait(CLOSE)


def sse(event: str, data: Any) -> SseEvent:
    """Build an SSE event."""
    return SseEvent(event=event, data=json.dumps(data, ensure_ascii=False))


def me_payload(queues: list[dict[str, Any]], plan: str = "free") -> dict[str, Any]:
    """Build a /v1/me answer."""
    return {
        "userId": USER_ID,
        "plan": plan,
        "limits": {"pollingPerDay": 250 if plan == "premium" else 0, "sseSessions": 1},
        "usage": {"pollingToday": 0, "sseSessions": 0},
        "webhook": None,
        "queues": [{k: v for k, v in q.items() if k not in ("today", "tomorrow")} for q in queues],
    }


@pytest.fixture
def mock_entry(hass: HomeAssistant) -> MockConfigEntry:
    """Return a config entry (not yet set up)."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Ukraine Energy",
        unique_id=str(USER_ID),
        data={CONF_API_KEY: API_KEY},
        version=1,
    )
    entry.add_to_hass(hass)
    return entry


@pytest.fixture
def fake_clock() -> FakeClock:
    """Return a fake clock."""
    return FakeClock()


class SleepControl:
    """Records the hub's waits; can hold the hub at the n-th wait."""

    def __init__(self, clock: FakeClock) -> None:
        """Initialize."""
        self.clock = clock
        self.delays: list[float] = []
        self.block_after: int | None = None
        self._gate = asyncio.Event()

    async def sleep(self, seconds: float) -> None:
        """Advance the fake clock instead of sleeping."""
        if self.block_after is not None and len(self.delays) >= self.block_after:
            await self._gate.wait()
        self.delays.append(seconds)
        self.clock.advance(seconds)
        await asyncio.sleep(0)

    def release(self) -> None:
        """Let a held hub continue."""
        self.block_after = None
        self._gate.set()


@pytest.fixture
def no_sleep(fake_clock: FakeClock) -> Generator[SleepControl]:
    """Make the hub's waits instant (advancing the fake clock)."""
    control = SleepControl(fake_clock)

    async def fake_sleep(self: Any, seconds: float) -> None:
        await control.sleep(seconds)

    with (
        patch("custom_components.ukraine_energy.hub.time", fake_clock),
        patch(
            "custom_components.ukraine_energy.hub.UkraineEnergyHub._async_sleep",
            fake_sleep,
        ),
    ):
        yield control


async def settle(hass: HomeAssistant) -> None:
    """Let the background stream task run until it waits for something."""
    for _ in range(5):
        for _ in range(20):
            await asyncio.sleep(0)
        await hass.async_block_till_done()


def default_queue(today: Any, tomorrow: Any = None) -> dict[str, Any]:
    """Return the default test queue."""
    return make_queue(412, "3.1", "Дім", today, tomorrow)


__all__ = [
    "CLOSE",
    "FakeClient",
    "SleepControl",
    "default_queue",
    "make_day",
    "me_payload",
    "settle",
    "sse",
]
