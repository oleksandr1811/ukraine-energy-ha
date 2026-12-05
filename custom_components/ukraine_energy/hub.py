"""Runtime hub of a config entry.

The hub keeps one Server-Sent Events stream to the API open, applies schedule
updates, persists them (so entities have data right after a restart, even
offline), wakes entities exactly when an outage starts or ends, and reconnects
politely: it never makes more stream connections than the API allows, even
across Home Assistant restarts.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
import contextlib
import dataclasses
from datetime import date, datetime, timedelta
import logging
import random
import time
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.helpers import device_registry as dr, issue_registry as ir
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.event import async_track_point_in_utc_time
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from .api import (
    SseEvent,
    UkraineEnergyApiClient,
    UkraineEnergyAuthError,
    UkraineEnergyBannedError,
    UkraineEnergyError,
    UkraineEnergyPollingNotAvailableError,
    UkraineEnergyRateLimitError,
)
from .const import (
    ACCOUNT_REFRESH_INTERVAL,
    BANNED_RETRY_DELAY,
    BOT_URL,
    CONNECTION_WINDOW,
    DOMAIN,
    ERROR_BACKOFF,
    EVENT_CHANGED,
    EVENT_PUBLISHED,
    HISTORY_DAYS,
    ISSUE_ACCOUNT_BANNED,
    ISSUE_API_BANNED,
    ISSUE_NO_QUEUES,
    ISSUE_SESSION_BUSY,
    MAX_CONNECTIONS_PER_WINDOW,
    MAX_RETRY_DELAY,
    NAME,
    PLAN_PREMIUM,
    POLL_INTERVAL,
    RATE_LIMITED_MIN_DELAY,
    RECONNECT_BASE_DELAY,
    RECONNECT_JITTER,
    SESSION_BUSY_BACKOFF,
    SESSION_BUSY_ISSUE_AFTER,
    STABLE_CONNECTION,
    STORAGE_SAVE_DELAY,
    STORAGE_VERSION,
    VERSION,
)
from .models import (
    DaySchedule,
    QueueData,
    QueueInfo,
    parse_queue_info,
    parse_queue_update,
)
from .schedule import Snapshot, compute_snapshot, kyiv_date
from .texts import day_summary

_LOGGER = logging.getLogger(__name__)

TRANSPORT_STREAM = "stream"
TRANSPORT_POLLING = "polling"
# Log a warning only when the connection keeps failing for a while.
WARN_AFTER_FAILURES = 4
EXPLICIT_CHANGES = frozenset({"added", "changed"})


def signal_queue_event(entry_id: str, queue_id: int) -> str:
    """Return the dispatcher signal for schedule events of a queue."""
    return f"{DOMAIN}_{entry_id}_{queue_id}_event"


def _jitter(base: float) -> float:
    """Spread retries of many clients over time."""
    return base * random.uniform(1.0, 1.5) + random.uniform(0, RECONNECT_JITTER / 3)


def _seconds_until(moment: datetime | None) -> float:
    if moment is None:
        return 0.0
    return max(0.0, (moment - dt_util.utcnow()).total_seconds())


def _int(value: Any) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


# Home Assistant 2026.8 made device identifiers unique per config entry only and
# replaced `via_device` with `via_device_id`; 2026.12 turned DeviceInfo into a
# dataclass. Support every generation without touching deprecated APIs.
def _device_info_fields() -> frozenset[str]:
    if dataclasses.is_dataclass(DeviceInfo):
        return frozenset(field.name for field in dataclasses.fields(DeviceInfo))
    return frozenset(DeviceInfo.__required_keys__ | DeviceInfo.__optional_keys__)


_HAS_VIA_DEVICE_ID = "via_device_id" in _device_info_fields()


def _find_device(
    registry: dr.DeviceRegistry, identifier: tuple[str, str], entry_id: str
) -> dr.DeviceEntry | None:
    if hasattr(registry, "async_get_device_by_identifier"):
        return registry.async_get_device_by_identifier(identifier, entry_id)
    return registry.async_get_device(identifiers={identifier})


def _store_for(hass: HomeAssistant, entry_id: str) -> Store[dict[str, Any]]:
    return Store(hass, STORAGE_VERSION, f"{DOMAIN}.{entry_id}", private=True)


async def async_remove_stored_data(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Delete the cache and repair issues of a removed config entry."""
    for issue in (ISSUE_API_BANNED, ISSUE_ACCOUNT_BANNED, ISSUE_SESSION_BUSY, ISSUE_NO_QUEUES):
        ir.async_delete_issue(hass, DOMAIN, f"{issue}_{entry.entry_id}")
    await _store_for(hass, entry.entry_id).async_remove()


class UkraineEnergyHub:
    """Keeps the data of one account up to date."""

    def __init__(
        self,
        hass: HomeAssistant,
        entry: ConfigEntry,
        client: UkraineEnergyApiClient,
    ) -> None:
        """Initialize the hub."""
        self.hass = hass
        self.entry = entry
        self.client = client
        self.account_id: str = entry.unique_id or entry.entry_id
        self.queues: dict[int, QueueData] = {}
        self.snapshots: dict[int, Snapshot] = {}
        self.account: dict[str, Any] = {}
        self.account_device_id: str | None = None

        # Connection state (shown by the "Connection" diagnostic entity).
        self.connected = False
        self.transport: str | None = None
        self.connected_since: datetime | None = None
        self.last_data: datetime | None = None
        self.last_error: str | None = None
        self.next_retry: datetime | None = None

        self._store = _store_for(hass, entry.entry_id)
        self._connections: list[float] = []  # wall-clock times of stream connections
        self._listeners: list[CALLBACK_TYPE] = []
        self._queue_added_listeners: list[Callable[[list[int]], None]] = []
        self._task: asyncio.Task[None] | None = None
        self._unsub_timer: CALLBACK_TYPE | None = None
        self._timer_point: datetime | None = None
        self._error_count = 0
        self._busy_count = 0
        self._warned = False
        self._account_refreshed_at: float | None = None
        self._disconnected_at: float = time.monotonic()
        self._last_poll: float | None = None
        self._polling_blocked_until: datetime | None = None
        self._stopped = False

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    async def async_load(self) -> None:
        """Restore cached schedules and connection history."""
        try:
            data = await self._store.async_load()
        except Exception:
            _LOGGER.warning("Ignoring unreadable cache of %s", NAME, exc_info=True)
            data = None
        if not isinstance(data, dict):
            return
        for raw in data.get("queues") or ():
            if (queue := QueueData.from_dict(raw)) is not None:
                self.queues[queue.info.id] = queue
        now = time.time()
        self._connections = [
            float(t)
            for t in data.get("connections") or ()
            if isinstance(t, (int, float)) and -60 < now - t < CONNECTION_WINDOW
        ]
        if isinstance(data.get("account"), dict):
            self.account = data["account"]
        self._prune_days()
        self._recompute()

    @callback
    def async_start(self) -> None:
        """Start receiving updates."""
        self._async_schedule_timer()
        self._task = self.entry.async_create_background_task(
            self.hass, self._async_run(), f"{DOMAIN} stream ({self.entry.title})"
        )

    async def async_stop(self) -> None:
        """Stop receiving updates and flush the cache."""
        self._stopped = True
        if self._unsub_timer is not None:
            self._unsub_timer()
            self._unsub_timer = None
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
            self._task = None
        self.connected = False
        await self._store.async_save(self._data_to_store())

    # ------------------------------------------------------------------
    # Listeners used by entities
    # ------------------------------------------------------------------

    @callback
    def async_add_listener(self, update_callback: CALLBACK_TYPE) -> CALLBACK_TYPE:
        """Listen for any change (data, time-based state or connection)."""
        self._listeners.append(update_callback)

        @callback
        def remove() -> None:
            self._listeners.remove(update_callback)

        return remove

    @callback
    def async_add_queue_listener(self, add_callback: Callable[[list[int]], None]) -> CALLBACK_TYPE:
        """Listen for queues that appear while running."""
        self._queue_added_listeners.append(add_callback)

        @callback
        def remove() -> None:
            self._queue_added_listeners.remove(add_callback)

        return remove

    @callback
    def _async_update_listeners(self) -> None:
        for update_callback in list(self._listeners):
            update_callback()

    # ------------------------------------------------------------------
    # Devices
    # ------------------------------------------------------------------

    @property
    def plan(self) -> str | None:
        """Return the API plan ("free" or "premium")."""
        plan = self.account.get("plan")
        return str(plan) if plan else None

    def queue_identifier(self, queue_id: int) -> str:
        """Return the device identifier of a queue."""
        return f"{self.account_id}_{queue_id}"

    def _account_device(self) -> dict[str, Any]:
        return {
            "identifiers": {(DOMAIN, self.account_id)},
            "name": NAME,
            "manufacturer": "Твій Електрик",
            "model": "Telegram bot API",
            "sw_version": VERSION,
            "entry_type": DeviceEntryType.SERVICE,
            "configuration_url": BOT_URL,
        }

    def account_device_info(self) -> DeviceInfo:
        """Return the device of the account (the API connection)."""
        return DeviceInfo(**self._account_device())

    def queue_device_info(self, queue_id: int) -> DeviceInfo:
        """Return the device of a queue."""
        info = self.queues[queue_id].info
        link: dict[str, Any] = {}
        if not _HAS_VIA_DEVICE_ID:
            link["via_device"] = (DOMAIN, self.account_id)
        elif self.account_device_id is not None:
            link["via_device_id"] = self.account_device_id
        return DeviceInfo(
            identifiers={(DOMAIN, self.queue_identifier(queue_id))},
            name=info.display_name,
            manufacturer=info.operator or NAME,
            model=info.title,
            entry_type=DeviceEntryType.SERVICE,
            configuration_url=BOT_URL,
            **link,
        )

    @callback
    def async_register_account_device(self) -> None:
        """Create the account device (queue devices link to it)."""
        device = dr.async_get(self.hass).async_get_or_create(
            config_entry_id=self.entry.entry_id, **self._account_device()
        )
        self.account_device_id = device.id

    def _find_queue_device(self, queue_id: int) -> dr.DeviceEntry | None:
        return _find_device(
            dr.async_get(self.hass),
            (DOMAIN, self.queue_identifier(queue_id)),
            self.entry.entry_id,
        )

    @callback
    def _async_update_device(self, info: QueueInfo) -> None:
        device_registry = dr.async_get(self.hass)
        device = self._find_queue_device(info.id)
        if device is not None:
            device_registry.async_update_device(
                device.id,
                name=info.display_name,
                manufacturer=info.operator or NAME,
                model=info.title,
            )

    @callback
    def _async_remove_queue(self, queue_id: int) -> None:
        if self.queues.pop(queue_id, None) is None:
            return
        self.snapshots.pop(queue_id, None)
        _LOGGER.debug("Queue %s was removed in the bot", queue_id)
        if (device := self._find_queue_device(queue_id)) is not None:
            dr.async_get(self.hass).async_update_device(
                device.id, remove_config_entry_id=self.entry.entry_id
            )

    # ------------------------------------------------------------------
    # Data
    # ------------------------------------------------------------------

    def _prune_days(self) -> None:
        oldest = kyiv_date(dt_util.utcnow()) - timedelta(days=HISTORY_DAYS)
        for queue in self.queues.values():
            for day in [d for d in queue.days if d < oldest]:
                del queue.days[day]

    def _recompute(self, now: datetime | None = None) -> None:
        now = now or dt_util.utcnow()
        self.snapshots = {
            queue_id: compute_snapshot(queue.days, now) for queue_id, queue in self.queues.items()
        }

    @callback
    def _async_data_changed(self) -> None:
        self._recompute()
        self._async_schedule_timer()
        self._store.async_delay_save(self._data_to_store, STORAGE_SAVE_DELAY)
        self._async_update_listeners()

    def _data_to_store(self) -> dict[str, Any]:
        return {
            "queues": [queue.as_dict() for queue in self.queues.values()],
            "connections": self._connections,
            "account": self.account,
        }

    @callback
    def _async_apply_update(self, raw: Any, change_type: str | None) -> None:
        """Apply a full queue object received from the API."""
        update = parse_queue_update(raw)
        if update is None:
            _LOGGER.debug("Ignoring malformed queue object: %s", raw)
            return
        today = kyiv_date(dt_util.utcnow())
        queue = self.queues.get(update.info.id)
        is_new = queue is None
        if queue is None:
            queue = self.queues[update.info.id] = QueueData(info=update.info)
        had_history = any(day.is_known for day in queue.days.values())
        info_changed = queue.info != update.info
        queue.info = update.info

        events: list[tuple[str, DaySchedule]] = []
        for day_date in update.covered:
            old = queue.days.get(day_date)
            new = update.days.get(day_date)
            if new is None:
                if old is not None and day_date > today:
                    del queue.days[day_date]  # tomorrow's schedule was withdrawn
                continue
            if (
                old is not None
                and old.updated_at is not None
                and new.updated_at is not None
                and new.updated_at < old.updated_at
            ):
                continue  # an older version arrived late
            queue.days[day_date] = new
            if day_date < today or not new.is_known:
                continue
            if old is not None and old.is_known:
                if old.signature != new.signature:
                    events.append((EVENT_CHANGED, new))
            elif change_type in EXPLICIT_CHANGES or (had_history and day_date > today):
                events.append((EVENT_PUBLISHED, new))

        if info_changed and not is_new:
            self._async_update_device(update.info)
        self._async_data_changed()
        if is_new:
            for add_callback in list(self._queue_added_listeners):
                add_callback([update.info.id])
        for event_type, day in events:
            async_dispatcher_send(
                self.hass,
                signal_queue_event(self.entry.entry_id, update.info.id),
                event_type,
                self._event_attributes(queue, day, today),
            )

    def _event_attributes(self, queue: QueueData, day: DaySchedule, today: date) -> dict[str, Any]:
        if day.date == today:
            which: str | None = "today"
        elif day.date == today + timedelta(days=1):
            which = "tomorrow"
        else:
            which = None
        return {
            "date": day.date.isoformat(),
            "day": which,
            "status": day.status,
            "summary": day_summary(day, self.hass.config.language),
            "outages": [
                {"from": o.start_text, "to": o.end_text, "type": o.kind} for o in day.outages
            ],
            "off_minutes": day.off_minutes,
            "possible_minutes": day.maybe_minutes,
            "queue": queue.info.title,
            "queue_name": queue.info.display_name,
        }

    @callback
    def _async_set_queue_list(self, infos: list[QueueInfo]) -> None:
        """Make the followed queues match the authoritative list of the API."""
        wanted = {info.id: info for info in infos}
        for queue_id in [q for q in self.queues if q not in wanted]:
            self._async_remove_queue(queue_id)
        added: list[int] = []
        for queue_id, info in wanted.items():
            queue = self.queues.get(queue_id)
            if queue is None:
                self.queues[queue_id] = QueueData(info=info)
                added.append(queue_id)
            elif queue.info != info:
                queue.info = info
                self._async_update_device(info)
        if wanted:
            self._delete_issue(ISSUE_NO_QUEUES)
        else:
            self._create_issue(ISSUE_NO_QUEUES, ir.IssueSeverity.WARNING)
        self._async_data_changed()
        if added:
            for add_callback in list(self._queue_added_listeners):
                add_callback(added)

    # ------------------------------------------------------------------
    # Timer: wake up exactly when something changes (outage start/end, midnight)
    # ------------------------------------------------------------------

    @callback
    def _async_schedule_timer(self) -> None:
        if self._unsub_timer is not None:
            self._unsub_timer()
            self._unsub_timer = None
        if self._stopped or not self.snapshots:
            return
        self._timer_point = min(s.next_change for s in self.snapshots.values())
        self._unsub_timer = async_track_point_in_utc_time(
            self.hass, self._async_on_timer, self._timer_point
        )

    @callback
    def _async_on_timer(self, _now: datetime) -> None:
        self._unsub_timer = None
        now = dt_util.utcnow()
        if self._timer_point is not None and now < self._timer_point:
            now = self._timer_point
        self._prune_days()
        self._recompute(now)
        self._async_schedule_timer()
        self._async_update_listeners()

    # ------------------------------------------------------------------
    # Connection loop
    # ------------------------------------------------------------------

    async def _async_sleep(self, seconds: float) -> None:
        await asyncio.sleep(seconds)

    async def _async_run(self) -> None:
        while not self._stopped:
            try:
                delay = await self._async_cycle()
            except asyncio.CancelledError:
                raise
            except Exception:
                _LOGGER.exception("Unexpected error in the %s connection", NAME)
                self._error_count += 1
                delay = _jitter(ERROR_BACKOFF[-1])
            if delay is None:
                return
            await self._async_wait(delay)

    async def _async_cycle(self) -> float | None:
        """Connect once; return the delay before the next attempt (None = stop)."""
        await self._async_wait_for_connection_slot()
        opened_at: float | None = None
        error: UkraineEnergyError | None = None
        try:
            if self._account_refresh_due():
                await self._async_refresh_account()
            async with self.client.async_open_stream() as events:
                opened_at = time.monotonic()
                self._on_stream_opened()
                async for event in events:
                    self._handle_event(event)
        except UkraineEnergyError as err:
            error = err
        finally:
            if self.connected:
                self._on_stream_closed()
        stable = opened_at is not None and time.monotonic() - opened_at >= STABLE_CONNECTION
        if stable:
            self._error_count = 0
            self._busy_count = 0
        return self._delay_after(error, stable)

    def _account_refresh_due(self) -> bool:
        return (
            self._account_refreshed_at is None
            or time.monotonic() - self._account_refreshed_at >= ACCOUNT_REFRESH_INTERVAL
        )

    async def _async_refresh_account(self) -> None:
        me = await self.client.async_get_me()
        self._account_refreshed_at = time.monotonic()
        self.account = {
            key: me[key] for key in ("plan", "premiumUntil", "limits", "usage") if key in me
        }
        raw_queues = me.get("queues")
        if isinstance(raw_queues, list):
            infos = [info for raw in raw_queues if (info := parse_queue_info(raw))]
            self._async_set_queue_list(infos)

    async def _async_wait_for_connection_slot(self) -> None:
        """Never exceed MAX_CONNECTIONS_PER_WINDOW stream connections per window."""
        while True:
            now = time.time()
            # Times in the future can only come from a clock jump; forget them.
            self._connections = [t for t in self._connections if -60 < now - t < CONNECTION_WINDOW]
            if len(self._connections) < MAX_CONNECTIONS_PER_WINDOW:
                return
            wait = min(
                CONNECTION_WINDOW + 5, max(1.0, self._connections[0] + CONNECTION_WINDOW + 5 - now)
            )
            _LOGGER.debug("Connection limit reached, waiting %.0f s", wait)
            await self._async_wait(wait, allow_polling=False)

    def _on_stream_opened(self) -> None:
        self._connections.append(time.time())
        self.connected = True
        self.transport = TRANSPORT_STREAM
        self.connected_since = dt_util.utcnow()
        self.last_data = self.connected_since
        self.last_error = None
        self.next_retry = None
        for issue in (ISSUE_API_BANNED, ISSUE_ACCOUNT_BANNED, ISSUE_SESSION_BUSY):
            self._delete_issue(issue)
        if self._warned:
            _LOGGER.info("Connection to the %s API restored", NAME)
            self._warned = False
        self._store.async_delay_save(self._data_to_store, STORAGE_SAVE_DELAY)
        self._async_update_listeners()

    def _on_stream_closed(self) -> None:
        self.connected = False
        self.connected_since = None
        self._disconnected_at = time.monotonic()
        self._async_update_listeners()

    def _delay_after(self, error: UkraineEnergyError | None, stable: bool) -> float | None:
        """Decide how long to wait before reconnecting."""
        if error is None:
            if stable:
                # The server closed a healthy stream (e.g. a deploy): come back
                # after the delay it suggests, spread out over time.
                base = self.client.server_retry or RECONNECT_BASE_DELAY
                return min(max(base, 5.0), 300.0) + random.uniform(0, RECONNECT_JITTER)
            # Closed soon after connecting: back off like after an error.
            error = UkraineEnergyError("The stream was closed by the server")

        self.last_error = str(error)
        if isinstance(error, UkraineEnergyAuthError):
            _LOGGER.warning(
                "The %s API key was rejected (it may have been replaced in the bot); "
                "please enter the new key",
                NAME,
            )
            self.entry.async_start_reauth(self.hass)
            self._async_update_listeners()
            return None

        if isinstance(error, UkraineEnergyBannedError):
            if error.code == "api_banned":
                until = error.retry_at
                self._create_issue(
                    ISSUE_API_BANNED,
                    ir.IssueSeverity.ERROR,
                    {"until": dt_util.as_local(until).strftime("%Y-%m-%d %H:%M") if until else "?"},
                )
                delay = _seconds_until(until) or BANNED_RETRY_DELAY
            else:
                self._create_issue(ISSUE_ACCOUNT_BANNED, ir.IssueSeverity.ERROR)
                delay = BANNED_RETRY_DELAY
            _LOGGER.warning("%s API access is blocked: %s", NAME, error)
            self._async_update_listeners()
            return min(max(delay, RATE_LIMITED_MIN_DELAY), MAX_RETRY_DELAY) + random.uniform(0, 120)

        if isinstance(error, UkraineEnergyRateLimitError):
            if error.code == "too_many_sessions":
                self._busy_count += 1
                if self._busy_count == SESSION_BUSY_ISSUE_AFTER:
                    limit = (self.account.get("limits") or {}).get("sseSessions", 1)
                    self._create_issue(
                        ISSUE_SESSION_BUSY, ir.IssueSeverity.WARNING, {"limit": str(limit)}
                    )
                    _LOGGER.warning(
                        "All %s stream sessions of this key are used by other apps; "
                        "retrying with long pauses",
                        NAME,
                    )
                step = SESSION_BUSY_BACKOFF[
                    min(self._busy_count - 1, len(SESSION_BUSY_BACKOFF) - 1)
                ]
                self._async_update_listeners()
                return _jitter(step)
            # rate_limited (or an unknown 429): respect the server's pause.
            _LOGGER.warning("%s API asked to slow down: %s", NAME, error)
            delay = max(RATE_LIMITED_MIN_DELAY, _seconds_until(error.retry_at))
            self._async_update_listeners()
            return min(delay, MAX_RETRY_DELAY) + random.uniform(10, 90)

        self._error_count += 1
        if self._error_count >= WARN_AFTER_FAILURES and not self._warned:
            _LOGGER.warning(
                "Cannot reach the %s API (%s); cached schedules stay in use and "
                "reconnecting continues in the background",
                NAME,
                error,
            )
            self._warned = True
        else:
            _LOGGER.debug("%s connection problem: %s", NAME, error)
        step = ERROR_BACKOFF[min(self._error_count - 1, len(ERROR_BACKOFF) - 1)]
        self._async_update_listeners()
        return _jitter(step)

    async def _async_wait(self, delay: float, allow_polling: bool = True) -> None:
        """Wait before reconnecting; Premium accounts poll meanwhile if needed."""
        self.next_retry = dt_util.utcnow() + timedelta(seconds=delay)
        self._async_update_listeners()
        deadline = time.monotonic() + delay
        while (remaining := deadline - time.monotonic()) > 0:
            if allow_polling and self._polling_due():
                await self._async_poll()
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                await self._async_sleep(min(remaining, POLL_INTERVAL))
            else:
                await self._async_sleep(remaining)
        self.next_retry = None

    def _polling_due(self) -> bool:
        if self.plan != PLAN_PREMIUM or self.connected:
            return False
        now = time.monotonic()
        if now - self._disconnected_at < POLL_INTERVAL / 3:
            return False  # short hiccup, the stream will be back soon
        if self._last_poll is not None and now - self._last_poll < POLL_INTERVAL:
            return False
        return (
            self._polling_blocked_until is None or dt_util.utcnow() >= self._polling_blocked_until
        )

    async def _async_poll(self) -> None:
        """Fetch all schedules once (Premium fallback while the stream is down)."""
        self._last_poll = time.monotonic()
        try:
            data = await self.client.async_get_schedule()
        except UkraineEnergyPollingNotAvailableError:
            self.account["plan"] = "free"
            return
        except UkraineEnergyRateLimitError as err:
            self._polling_blocked_until = err.retry_at or (dt_util.utcnow() + timedelta(hours=1))
            return
        except UkraineEnergyError as err:
            _LOGGER.debug("Polling failed: %s", err)
            return
        raw_queues = data.get("queues")
        if not isinstance(raw_queues, list):
            return
        infos = [info for raw in raw_queues if (info := parse_queue_info(raw))]
        self._async_set_queue_list(infos)
        for raw in raw_queues:
            self._async_apply_update(raw, None)
        self.transport = TRANSPORT_POLLING
        self.last_data = dt_util.utcnow()
        self._async_update_listeners()

    def _handle_event(self, event: SseEvent) -> None:
        """Handle one stream event; a bad event never breaks the stream."""
        self.last_data = dt_util.utcnow()
        try:
            payload = event.json() if event.data else None
        except ValueError:
            _LOGGER.debug("Ignoring non-JSON %s event", event.event)
            return
        if not isinstance(payload, dict):
            return
        try:
            if event.event == "schedule":
                self._async_apply_update(payload.get("queue"), payload.get("type"))
            elif event.event == "queue_removed":
                if (queue_id := _int(payload.get("queueId"))) is not None:
                    self._async_remove_queue(queue_id)
                    self._async_data_changed()
            elif event.event == "hello":
                for key in ("plan", "premiumUntil", "limits"):
                    if key in payload:
                        self.account[key] = payload[key]
                self._async_update_listeners()
            elif event.event == "notice":
                _LOGGER.debug("Notice from the %s API: %s", NAME, payload)
            else:
                _LOGGER.debug("Ignoring unknown event %s", event.event)
        except Exception:
            _LOGGER.exception("Error handling %s event %s", NAME, event.event)

    # ------------------------------------------------------------------
    # Repairs
    # ------------------------------------------------------------------

    def _create_issue(
        self,
        issue: str,
        severity: ir.IssueSeverity,
        placeholders: dict[str, str] | None = None,
    ) -> None:
        ir.async_create_issue(
            self.hass,
            DOMAIN,
            f"{issue}_{self.entry.entry_id}",
            is_fixable=False,
            is_persistent=False,
            learn_more_url=BOT_URL,
            severity=severity,
            translation_key=issue,
            translation_placeholders={"bot": "@tviy_elektrik_bot", **(placeholders or {})},
        )

    def _delete_issue(self, issue: str) -> None:
        ir.async_delete_issue(self.hass, DOMAIN, f"{issue}_{self.entry.entry_id}")

    # ------------------------------------------------------------------
    # Diagnostics
    # ------------------------------------------------------------------

    def diagnostics(self) -> dict[str, Any]:
        """Return the runtime state for the diagnostics download."""
        now = time.time()
        return {
            "connected": self.connected,
            "transport": self.transport,
            "connected_since": self.connected_since,
            "last_data": self.last_data,
            "last_error": self.last_error,
            "next_retry": self.next_retry,
            "error_count": self._error_count,
            "busy_count": self._busy_count,
            "connections_in_window": [round(now - t) for t in self._connections],
            "server_retry": self.client.server_retry,
            "timer_point": self._timer_point,
        }
