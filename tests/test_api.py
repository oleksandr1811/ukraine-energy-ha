"""Tests of the HTTP client against the fake API over real HTTP."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime

import aiohttp
from aiohttp import web
import pytest

from custom_components.ukraine_energy.api import (
    UkraineEnergyApiClient,
    UkraineEnergyApiError,
    UkraineEnergyAuthError,
    UkraineEnergyBannedError,
    UkraineEnergyConnectionError,
    UkraineEnergyPollingNotAvailableError,
    UkraineEnergyRateLimitError,
)

from .fake_api import FakeApi, make_day, make_queue

KEY = "te_secret"

# These tests talk to a local fake server over real HTTP.
pytestmark = pytest.mark.usefixtures("socket_enabled")


async def start(aiohttp_server, app: web.Application) -> str:
    """Start a server; return its base URL."""
    server = await aiohttp_server(app)
    return str(server.make_url("")).rstrip("/")


@pytest.fixture
async def session():
    """Return a plain client session."""
    async with aiohttp.ClientSession() as client_session:
        yield client_session


async def test_me_and_headers(aiohttp_server, session) -> None:
    """/v1/me works with the Bearer key and our User-Agent."""
    api = FakeApi(key=KEY, queues=[make_queue()])
    base = await start(aiohttp_server, api.app())
    client = UkraineEnergyApiClient(session, f"  {KEY} \n", base_url=base, user_agent="UA-test")
    me = await client.async_get_me()
    assert me["userId"] == 123456789
    assert me["queues"][0]["code"] == "3.1"
    assert "today" not in me["queues"][0]
    assert api.user_agents == ["UA-test"]


async def test_wrong_key(aiohttp_server, session) -> None:
    """401 raises the auth error."""
    base = await start(aiohttp_server, FakeApi(key=KEY).app())
    client = UkraineEnergyApiClient(session, "te_wrong", base_url=base)
    with pytest.raises(UkraineEnergyAuthError):
        await client.async_get_me()
    with pytest.raises(UkraineEnergyAuthError):
        async with client.async_open_stream():
            pass


async def test_polling_free_and_premium(aiohttp_server, session) -> None:
    """Polling is refused on Free and works on Premium."""
    api = FakeApi(key=KEY, queues=[make_queue()])
    base = await start(aiohttp_server, api.app())
    client = UkraineEnergyApiClient(session, KEY, base_url=base)
    with pytest.raises(UkraineEnergyPollingNotAvailableError):
        await client.async_get_schedule()
    api.plan = "premium"
    data = await client.async_get_schedule()
    assert data["queues"][0]["id"] == 412


@pytest.mark.parametrize(
    ("status", "payload", "error", "code"),
    [
        (
            403,
            {"error": "api_banned", "until": "2030-01-01T00:00:00Z"},
            UkraineEnergyBannedError,
            "api_banned",
        ),
        (403, {"error": "account_banned"}, UkraineEnergyBannedError, "account_banned"),
        (
            429,
            {"error": "rate_limited", "retryAfter": 600},
            UkraineEnergyRateLimitError,
            "rate_limited",
        ),
        (429, {"error": "too_many_sessions"}, UkraineEnergyRateLimitError, "too_many_sessions"),
        (500, {"error": "internal_error"}, UkraineEnergyApiError, "internal_error"),
        (502, None, UkraineEnergyApiError, "http_502"),
    ],
)
async def test_error_mapping(aiohttp_server, session, status, payload, error, code) -> None:
    """Documented errors map to typed exceptions with retry hints."""

    async def handler(request: web.Request) -> web.Response:
        if payload is None:
            return web.Response(
                status=status, text="<html>Bad gateway</html>", content_type="text/html"
            )
        return web.json_response(payload, status=status)

    app = web.Application()
    app.router.add_get("/v1/me", handler)
    base = await start(aiohttp_server, app)
    client = UkraineEnergyApiClient(session, KEY, base_url=base)
    with pytest.raises(error) as info:
        await client.async_get_me()
    assert info.value.code == code
    if code == "api_banned":
        assert info.value.retry_at == datetime(2030, 1, 1, tzinfo=UTC)
    if code == "rate_limited":
        remaining = (info.value.retry_at - datetime.now(UTC)).total_seconds()
        assert 590 < remaining <= 600


async def test_connection_error(session) -> None:
    """An unreachable server raises the connection error."""
    client = UkraineEnergyApiClient(session, KEY, base_url="http://127.0.0.1:9")
    with pytest.raises(UkraineEnergyConnectionError):
        await client.async_get_me()
    with pytest.raises(UkraineEnergyConnectionError):
        async with client.async_open_stream():
            pass


async def test_stream_events_and_server_retry(aiohttp_server, session) -> None:
    """The stream delivers hello, snapshots and live changes."""
    queue = make_queue(today=make_day(datetime.now(UTC).date()))
    api = FakeApi(key=KEY, queues=[queue], ping_interval=0.05)
    base = await start(aiohttp_server, api.app())
    client = UkraineEnergyApiClient(session, KEY, base_url=base)
    received = []
    async with client.async_open_stream() as events:
        async for event in events:
            received.append((event.event, event.json()))
            if len(received) == 2:
                await asyncio.sleep(0.15)  # a few pings pass by
                changed = make_queue(name="Нова назва", today=queue["today"])
                api.upsert(changed)
            if len(received) == 3:
                api.close_streams()
    assert [name for name, _ in received] == ["hello", "schedule", "schedule"]
    assert received[1][1]["type"] == "snapshot"
    assert received[2][1]["type"] == "changed"
    assert received[2][1]["queue"]["name"] == "Нова назва"
    assert client.server_retry == 15
    assert not api.clients  # the session was released


async def test_stream_session_limit(aiohttp_server, session) -> None:
    """A second stream on Free is refused with too_many_sessions."""
    api = FakeApi(key=KEY, queues=[make_queue()])
    base = await start(aiohttp_server, api.app())
    client = UkraineEnergyApiClient(session, KEY, base_url=base)
    async with client.async_open_stream():
        with pytest.raises(UkraineEnergyRateLimitError) as info:
            async with client.async_open_stream():
                pass
        assert info.value.code == "too_many_sessions"


async def test_stream_wrong_content_type(aiohttp_server, session) -> None:
    """A proxy page instead of an event stream is an error, not silence."""

    async def portal(request: web.Request) -> web.Response:
        return web.Response(text="<html>captive portal</html>", content_type="text/html")

    app = web.Application()
    app.router.add_get("/v1/stream", portal)
    base = await start(aiohttp_server, app)
    client = UkraineEnergyApiClient(session, KEY, base_url=base)
    with pytest.raises(UkraineEnergyApiError) as info:
        async with client.async_open_stream():
            pass
    assert info.value.code == "invalid_response"


async def test_stream_read_timeout(aiohttp_server, session, monkeypatch) -> None:
    """A silent stream (no pings) is detected as dead."""
    monkeypatch.setattr("custom_components.ukraine_energy.api.STREAM_READ_TIMEOUT", 0.2)

    async def silent(request: web.Request) -> web.StreamResponse:
        response = web.StreamResponse(headers={"Content-Type": "text/event-stream"})
        await response.prepare(request)
        await asyncio.sleep(5)
        return response

    app = web.Application()
    app.router.add_get("/v1/stream", silent)
    base = await start(aiohttp_server, app)
    client = UkraineEnergyApiClient(session, KEY, base_url=base)
    with pytest.raises(UkraineEnergyConnectionError):
        async with client.async_open_stream() as events:
            async for _ in events:
                pass
