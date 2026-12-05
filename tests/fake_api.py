"""A faithful fake of the Tviy Elektryk API, for tests and local end-to-end runs.

It follows the public documentation (https://elektrik.alex1811.ovh/developers):
/v1/me, /v1/schedule (Premium only) and the /v1/stream SSE endpoint, including
session limits and the "more than 3 connections in 5 minutes" rate limit.

Run standalone (for a real Home Assistant pointed at it via
UKRAINE_ENERGY_API_URL):

    python -m tests.fake_api --port 8899 --key te_demo

Admin endpoints (no auth) let you change data while Home Assistant watches:
    POST /admin/queue        body: queue object -> upsert + "changed" event
    POST /admin/remove/{id}  remove a queue (queue_removed event)
    POST /admin/close        close all streams (like a server restart)
    GET  /admin/state        counters
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
from datetime import UTC, date, datetime, timedelta
import json
import time
from typing import Any
from zoneinfo import ZoneInfo

from aiohttp import web

KYIV = ZoneInfo("Europe/Kyiv")


def kyiv_today() -> date:
    """Return today's date in Kyiv."""
    return datetime.now(KYIV).date()


def make_day(
    day: date,
    outages: list[tuple[str, str, str]] | None = None,
    status: str = "schedule",
    updated_at: str | None = None,
) -> dict[str, Any]:
    """Build a day object; outages are (from, to, type)."""
    items = []
    off = 0
    for start, end, kind in outages or []:
        h1, m1 = map(int, start.split(":"))
        h2, m2 = map(int, end.split(":"))
        minutes = (h2 * 60 + m2) - (h1 * 60 + m1)
        if kind == "off":
            off += minutes
        items.append({"from": start, "to": end, "type": kind, "minutes": minutes})
    return {
        "date": day.isoformat(),
        "status": status,
        "allDayLight": status == "schedule" and not items,
        "outages": items,
        "offMinutes": off,
        "updatedAt": updated_at or datetime.now(UTC).isoformat().replace("+00:00", "Z"),
    }


def make_queue(
    queue_id: int = 412,
    code: str = "3.1",
    name: str | None = "Дім",
    today: dict[str, Any] | None = None,
    tomorrow: dict[str, Any] | None = None,
    *,
    region: str = "Хмельницька область",
    company: str = "Хмельницькобленерго",
    label: str = "Черга",
) -> dict[str, Any]:
    """Build a queue object in API format."""
    return {
        "id": queue_id,
        "code": code,
        "queueLabel": label,
        "name": name,
        "region": {"id": 22, "name": region},
        "company": {
            "id": 36,
            "name": f'АТ "{company}"',
            "shortName": company,
            "kind": "local",
            "railway": None,
        },
        "today": today if today is not None else make_day(kyiv_today()),
        "tomorrow": tomorrow,
    }


def queue_info(queue: dict[str, Any]) -> dict[str, Any]:
    """Return the queue without schedules (as in /v1/me)."""
    return {k: v for k, v in queue.items() if k not in ("today", "tomorrow")}


class FakeApi:
    """In-memory API server."""

    def __init__(
        self,
        key: str = "te_test",
        plan: str = "free",
        user_id: int = 123456789,
        queues: list[dict[str, Any]] | None = None,
        ping_interval: float = 25,
    ) -> None:
        """Initialize the fake."""
        self.key = key
        self.plan = plan
        self.user_id = user_id
        self.queues: dict[int, dict[str, Any]] = {q["id"]: q for q in queues or []}
        self.ping_interval = ping_interval
        self.clients: set[asyncio.Queue[tuple[str, Any] | None]] = set()
        self.connections: list[float] = []
        self.rate_limited_until = 0.0
        self.polls = 0
        self.me_calls = 0
        self.stream_attempts = 0
        self.user_agents: list[str] = []
        self.event_id = 0

    @property
    def max_sessions(self) -> int:
        """Return the number of simultaneous SSE sessions of the plan."""
        return 3 if self.plan == "premium" else 1

    def app(self) -> web.Application:
        """Return the aiohttp application."""
        app = web.Application()
        app.router.add_get("/v1/me", self._me)
        app.router.add_get("/v1/schedule", self._schedule)
        app.router.add_get("/v1/stream", self._stream)
        app.router.add_post("/admin/queue", self._admin_queue)
        app.router.add_post("/admin/remove/{queue_id}", self._admin_remove)
        app.router.add_post("/admin/close", self._admin_close)
        app.router.add_get("/admin/state", self._admin_state)
        return app

    # --- helpers --------------------------------------------------------

    def _error(self, status: int, code: str, **extra: Any) -> web.Response:
        return web.json_response({"error": code, "message": code, **extra}, status=status)

    def _authorized(self, request: web.Request) -> bool:
        self.user_agents.append(request.headers.get("User-Agent", ""))
        header = request.headers.get("Authorization", "")
        key = header.removeprefix("Bearer ").strip() or request.headers.get("X-API-Key", "")
        key = key or request.query.get("key", "")
        return key == self.key

    def broadcast(self, event: str, data: Any) -> None:
        """Send an event to every open stream."""
        for client in list(self.clients):
            client.put_nowait((event, data))

    def upsert(self, queue: dict[str, Any], change: str = "changed") -> None:
        """Add or change a queue and notify streams."""
        is_new = queue["id"] not in self.queues
        self.queues[queue["id"]] = queue
        self.broadcast(
            "schedule",
            {
                "type": "snapshot" if is_new else change,
                "date": queue["today"]["date"],
                "queue": queue,
            },
        )

    def remove(self, queue_id: int) -> None:
        """Remove a queue and notify streams."""
        self.queues.pop(queue_id, None)
        self.broadcast("queue_removed", {"queueId": queue_id})

    def close_streams(self) -> None:
        """Close all streams (like a server restart)."""
        for client in list(self.clients):
            client.put_nowait(None)

    # --- API ------------------------------------------------------------

    async def _me(self, request: web.Request) -> web.Response:
        if not self._authorized(request):
            return self._error(401, "unauthorized")
        self.me_calls += 1
        return web.json_response(
            {
                "userId": self.user_id,
                "plan": self.plan,
                "premiumUntil": "2027-11-29T10:00:00.000Z" if self.plan == "premium" else None,
                "limits": {
                    "pollingPerDay": 250 if self.plan == "premium" else 0,
                    "sseSessions": self.max_sessions,
                    "webhookQueues": 10 if self.plan == "premium" else 1,
                },
                "usage": {"pollingToday": self.polls, "sseSessions": len(self.clients)},
                "webhook": None,
                "queues": [queue_info(q) for q in self.queues.values()],
            }
        )

    async def _schedule(self, request: web.Request) -> web.Response:
        if not self._authorized(request):
            return self._error(401, "unauthorized")
        if self.plan != "premium":
            return self._error(403, "polling_not_available")
        self.polls += 1
        return web.json_response(
            {
                "generatedAt": datetime.now(UTC).isoformat(),
                "queues": list(self.queues.values()),
            },
            headers={"X-RateLimit-Limit": "250", "X-RateLimit-Remaining": str(250 - self.polls)},
        )

    async def _stream(self, request: web.Request) -> web.StreamResponse:
        self.stream_attempts += 1
        if not self._authorized(request):
            return self._error(401, "unauthorized")
        now = time.time()
        if now < self.rate_limited_until:
            return self._error(
                429,
                "rate_limited",
                until=datetime.fromtimestamp(self.rate_limited_until, UTC).isoformat(),
                retryAfter=int(self.rate_limited_until - now),
            )
        if len(self.clients) >= self.max_sessions:
            return self._error(429, "too_many_sessions")
        self.connections = [t for t in self.connections if now - t < 300]
        self.connections.append(now)
        if len(self.connections) > 4:  # more than 3 repeated connections
            self.rate_limited_until = now + 600
            return self._error(429, "rate_limited", retryAfter=600)

        response = web.StreamResponse(
            headers={
                "Content-Type": "text/event-stream; charset=utf-8",
                "Cache-Control": "no-cache",
            }
        )
        await response.prepare(request)
        client: asyncio.Queue[tuple[str, Any] | None] = asyncio.Queue()
        self.clients.add(client)
        try:
            await response.write(b"retry: 15000\n\n")
            await self._send(
                response,
                "hello",
                {
                    "plan": self.plan,
                    "limits": {"sseSessions": self.max_sessions},
                    "serverTime": datetime.now(UTC).isoformat(),
                },
            )
            if not self.queues:
                await self._send(response, "notice", {"message": "no queues"})
            for queue in self.queues.values():
                await self._send(
                    response,
                    "schedule",
                    {"type": "snapshot", "date": queue["today"]["date"], "queue": queue},
                )
            while True:
                try:
                    item = await asyncio.wait_for(client.get(), self.ping_interval)
                except TimeoutError:
                    await response.write(b": ping\n\n")
                    continue
                if item is None:
                    break
                await self._send(response, *item)
        except (ConnectionResetError, asyncio.CancelledError):
            pass
        finally:
            self.clients.discard(client)
        with contextlib.suppress(Exception):
            await response.write_eof()
        return response

    async def _send(self, response: web.StreamResponse, event: str, data: Any) -> None:
        self.event_id += 1
        payload = json.dumps(data, ensure_ascii=False)
        await response.write(f"event: {event}\nid: {self.event_id}\ndata: {payload}\n\n".encode())

    # --- admin ----------------------------------------------------------

    async def _admin_queue(self, request: web.Request) -> web.Response:
        self.upsert(await request.json())
        return web.json_response({"ok": True})

    async def _admin_remove(self, request: web.Request) -> web.Response:
        self.remove(int(request.match_info["queue_id"]))
        return web.json_response({"ok": True})

    async def _admin_close(self, request: web.Request) -> web.Response:
        self.close_streams()
        return web.json_response({"ok": True})

    async def _admin_state(self, request: web.Request) -> web.Response:
        return web.json_response(
            {
                "clients": len(self.clients),
                "connections": len(self.connections),
                "stream_attempts": self.stream_attempts,
                "me_calls": self.me_calls,
                "polls": self.polls,
                "user_agents": sorted(set(self.user_agents)),
            }
        )


def demo_queues() -> list[dict[str, Any]]:
    """Queues around the current time, so a dashboard shows every state."""
    now = datetime.now(KYIV)
    today = now.date()
    tomorrow = today + timedelta(days=1)
    hour = now.hour

    def hhmm(h: int) -> str:
        return f"{max(0, min(24, h)):02d}:00"

    home = make_queue(
        412,
        "3.1",
        "Дім",
        make_day(
            today,
            [
                (hhmm(hour - 1), hhmm(hour + 1), "off"),
                (hhmm(hour + 3), hhmm(hour + 5), "maybe"),
                (hhmm(hour + 6), hhmm(min(hour + 9, 24)), "off"),
            ]
            if hour <= 20
            else [(hhmm(hour - 1), "24:00", "off")],
        ),
        make_day(
            tomorrow,
            [("00:00", "02:00", "off"), ("08:00", "12:00", "off"), ("18:00", "21:00", "off")],
        ),
    )
    office = make_queue(
        98,
        "15",
        "Офіс",
        make_day(
            today, [("01:00", "04:00", "off"), (hhmm(hour + 2), hhmm(min(hour + 4, 24)), "off")]
        ),
        None,
        region="м. Київ",
        company="ДТЕК Київські електромережі",
    )
    return [home, office]


def main() -> None:
    """Run the fake server."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=8899)
    parser.add_argument("--key", default="te_demo")
    parser.add_argument("--plan", default="free", choices=["free", "premium"])
    args = parser.parse_args()
    api = FakeApi(key=args.key, plan=args.plan, queues=demo_queues())
    web.run_app(api.app(), host=args.host, port=args.port)


if __name__ == "__main__":
    main()
