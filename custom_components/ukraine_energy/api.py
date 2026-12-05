"""Client for the "Tviy Elektryk" outage schedule API.

Only the standard library and aiohttp (shipped with Home Assistant) are used, so
the integration has no third-party requirements that could break on upgrades.
"""

from __future__ import annotations

import asyncio
import codecs
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
import json
import logging
from typing import Any

import aiohttp

from .const import (
    API_BASE_URL,
    CONNECT_TIMEOUT,
    REQUEST_TIMEOUT,
    STREAM_READ_TIMEOUT,
    VERSION,
)

_LOGGER = logging.getLogger(__name__)

# Guard against a misbehaving server/proxy sending an endless line.
MAX_EVENT_SIZE = 1024 * 1024


class UkraineEnergyError(Exception):
    """Base error of the API client."""


class UkraineEnergyConnectionError(UkraineEnergyError):
    """The server could not be reached or the connection broke."""


class UkraineEnergyApiError(UkraineEnergyError):
    """The server answered with an error."""

    def __init__(
        self,
        status: int,
        code: str,
        message: str = "",
        retry_at: datetime | None = None,
    ) -> None:
        """Initialize the error."""
        super().__init__(f"{status} {code}: {message}" if message else f"{status} {code}")
        self.status = status
        self.code = code
        self.message = message
        self.retry_at = retry_at


class UkraineEnergyAuthError(UkraineEnergyApiError):
    """The API key is missing, wrong or was replaced by a new one."""


class UkraineEnergyBannedError(UkraineEnergyApiError):
    """The account (account_banned) or API access (api_banned) is blocked."""


class UkraineEnergyRateLimitError(UkraineEnergyApiError):
    """Too many requests: rate_limited, too_many_sessions or polling_limit."""


class UkraineEnergyPollingNotAvailableError(UkraineEnergyApiError):
    """Polling is only available on the Premium plan."""


@dataclass(frozen=True, slots=True)
class SseEvent:
    """A single Server-Sent Event."""

    event: str
    data: str
    id: str | None = None

    def json(self) -> Any:
        """Decode the data field as JSON."""
        return json.loads(self.data)


class SseParser:
    """Incremental parser for the text/event-stream format (WHATWG spec)."""

    def __init__(self) -> None:
        """Initialize the parser."""
        self._decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
        self._buffer = ""
        self._first_chunk = True
        self._event = ""
        self._data: list[str] = []
        self._data_size = 0
        self.last_event_id: str | None = None
        self.retry: int | None = None  # milliseconds, as sent by the server

    def feed(self, chunk: bytes) -> list[SseEvent]:
        """Feed raw bytes and return the events completed by them."""
        text = self._decoder.decode(chunk)
        if self._first_chunk and text:
            self._first_chunk = False
            text = text.removeprefix("﻿")
        self._buffer += text
        events: list[SseEvent] = []
        buffer = self._buffer
        pos = 0
        length = len(buffer)
        while pos < length:
            newline = buffer.find("\n", pos)
            carriage = buffer.find("\r", pos, newline if newline != -1 else length)
            if carriage != -1:
                if carriage + 1 == length:
                    break  # a "\n" may still follow in the next chunk
                end = carriage
                nxt = carriage + 2 if buffer[carriage + 1] == "\n" else carriage + 1
            elif newline != -1:
                end = newline
                nxt = newline + 1
            else:
                break
            self._process_line(buffer[pos:end], events)
            pos = nxt
        self._buffer = buffer[pos:]
        if len(self._buffer) > MAX_EVENT_SIZE:
            _LOGGER.debug("Dropping oversized line from the event stream")
            self._buffer = ""
            self._reset_event()
        return events

    def _reset_event(self) -> None:
        self._event = ""
        self._data = []
        self._data_size = 0

    def _process_line(self, line: str, events: list[SseEvent]) -> None:
        if not line:
            if self._data:
                events.append(
                    SseEvent(
                        event=self._event or "message",
                        data="\n".join(self._data),
                        id=self.last_event_id,
                    )
                )
            self._reset_event()
            return
        if line.startswith(":"):
            return  # comment, e.g. the server's keep-alive ping
        field, sep, value = line.partition(":")
        if sep and value.startswith(" "):
            value = value[1:]
        if field == "event":
            self._event = value
        elif field == "data":
            self._data_size += len(value)
            if self._data_size > MAX_EVENT_SIZE:
                _LOGGER.debug("Dropping oversized event from the event stream")
                self._reset_event()
                return
            self._data.append(value)
        elif field == "id":
            if "\0" not in value:
                self.last_event_id = value
        elif field == "retry" and value.isdigit():
            self.retry = int(value)


def _parse_iso(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed


def _parse_seconds(value: Any) -> float | None:
    try:
        seconds = float(value)
    except (TypeError, ValueError):
        return None
    if seconds < 0:
        return None
    if seconds > 7 * 86400:
        seconds /= 1000  # looks like milliseconds
    return seconds


def _retry_at(payload: dict[str, Any], headers: Any) -> datetime | None:
    """Work out when a request may be retried, from every hint the server gave."""
    now = datetime.now(UTC)
    candidates: list[datetime] = []
    for key in ("until", "resetAt", "reset_at"):
        if (moment := _parse_iso(payload.get(key))) is not None:
            candidates.append(moment)
    for value in (payload.get("retryAfter"), headers.get("Retry-After")):
        if (seconds := _parse_seconds(value)) is not None:
            candidates.append(now + timedelta(seconds=seconds))
    return max(candidates) if candidates else None


class UkraineEnergyApiClient:
    """Asynchronous client of the API."""

    def __init__(
        self,
        session: aiohttp.ClientSession,
        api_key: str,
        *,
        base_url: str | None = None,
        user_agent: str | None = None,
    ) -> None:
        """Initialize the client."""
        self._session = session
        self._base_url = (base_url or API_BASE_URL).rstrip("/")
        self._headers = {
            "Authorization": f"Bearer {api_key.strip()}",
            "User-Agent": user_agent or f"UkraineEnergy-HomeAssistant/{VERSION}",
        }
        self.server_retry: float | None = None  # seconds, from the stream

    async def async_get_me(self) -> dict[str, Any]:
        """Return the account: plan, limits, usage and the list of queues."""
        return await self._async_get_json("/v1/me")

    async def async_get_schedule(self) -> dict[str, Any]:
        """Return the current schedules of all queues (Premium only)."""
        return await self._async_get_json("/v1/schedule")

    async def _async_get_json(self, path: str) -> dict[str, Any]:
        timeout = aiohttp.ClientTimeout(total=REQUEST_TIMEOUT, connect=CONNECT_TIMEOUT)
        try:
            async with self._session.get(
                self._base_url + path,
                headers={**self._headers, "Accept": "application/json"},
                timeout=timeout,
            ) as response:
                if response.status != 200:
                    await self._async_raise_for_status(response)
                try:
                    payload = await response.json(content_type=None)
                except (ValueError, aiohttp.ContentTypeError) as err:
                    raise UkraineEnergyApiError(
                        response.status, "invalid_response", "Response is not JSON"
                    ) from err
        except UkraineEnergyError:
            raise
        except (TimeoutError, aiohttp.ClientError) as err:
            raise UkraineEnergyConnectionError(str(err) or type(err).__name__) from err
        if not isinstance(payload, dict):
            raise UkraineEnergyApiError(200, "invalid_response", "Unexpected JSON")
        return payload

    @asynccontextmanager
    async def async_open_stream(self) -> AsyncIterator[AsyncIterator[SseEvent]]:
        """Open the event stream.

        Raises an error if the server refuses the connection. Leaving the
        context closes the connection immediately, so the server frees the
        session right away.
        """
        timeout = aiohttp.ClientTimeout(
            total=None,
            connect=CONNECT_TIMEOUT,
            sock_connect=CONNECT_TIMEOUT,
            sock_read=STREAM_READ_TIMEOUT,
        )
        headers = {
            **self._headers,
            "Accept": "text/event-stream",
            "Cache-Control": "no-cache",
        }
        try:
            response = await self._session.get(
                self._base_url + "/v1/stream", headers=headers, timeout=timeout
            )
        except (TimeoutError, aiohttp.ClientError) as err:
            raise UkraineEnergyConnectionError(str(err) or type(err).__name__) from err
        try:
            if response.status != 200:
                await self._async_raise_for_status(response)
            content_type = response.headers.get("Content-Type", "")
            if "text/event-stream" not in content_type:
                raise UkraineEnergyApiError(
                    response.status,
                    "invalid_response",
                    f"Unexpected content type {content_type!r}",
                )
            yield self._async_iter_events(response)
        finally:
            response.close()

    async def _async_iter_events(self, response: aiohttp.ClientResponse) -> AsyncIterator[SseEvent]:
        parser = SseParser()
        try:
            async for chunk in response.content.iter_any():
                for event in parser.feed(chunk):
                    yield event
                if parser.retry is not None:
                    self.server_retry = parser.retry / 1000
        except (TimeoutError, aiohttp.ClientError) as err:
            raise UkraineEnergyConnectionError(
                f"Stream interrupted: {err or type(err).__name__}"
            ) from err

    @staticmethod
    async def _async_raise_for_status(response: aiohttp.ClientResponse) -> None:
        payload: dict[str, Any] = {}
        try:
            body = await asyncio.wait_for(response.text(), 10)
            decoded = json.loads(body)
            if isinstance(decoded, dict):
                payload = decoded
        except (TimeoutError, ValueError, aiohttp.ClientError, UnicodeDecodeError):
            pass
        status = response.status
        code = str(payload.get("error") or f"http_{status}")
        message = str(payload.get("message") or "")
        retry_at = _retry_at(payload, response.headers)
        if status == 401 or code == "unauthorized":
            raise UkraineEnergyAuthError(status, code, message)
        if code in ("account_banned", "api_banned"):
            raise UkraineEnergyBannedError(status, code, message, retry_at)
        if code == "polling_not_available":
            raise UkraineEnergyPollingNotAvailableError(status, code, message)
        if status == 429:
            raise UkraineEnergyRateLimitError(status, code, message, retry_at)
        raise UkraineEnergyApiError(status, code, message, retry_at)
