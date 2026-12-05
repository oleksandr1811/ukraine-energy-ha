"""Constants for the Ukraine Energy integration."""

from __future__ import annotations

import os
from typing import Final
from zoneinfo import ZoneInfo

from homeassistant.const import __version__ as HA_VERSION

DOMAIN: Final = "ukraine_energy"
NAME: Final = "Ukraine Energy"
# Keep in sync with manifest.json (a test enforces it).
VERSION: Final = "1.0.0"

# The API base URL can be overridden for local development and end-to-end tests
# (e.g. against a fake server). Regular users never need to set this.
API_BASE_URL: Final = os.environ.get(
    "UKRAINE_ENERGY_API_URL", "https://elektrik.alex1811.ovh"
).rstrip("/")
BOT_URL: Final = "https://t.me/tviy_elektrik_bot"
BOT_USERNAME: Final = "@tviy_elektrik_bot"
API_DOCS_URL: Final = "https://elektrik.alex1811.ovh/developers"
REPO_URL: Final = "https://github.com/oleksandr1811/ukraine-energy-ha"

# Sent with every request so the API can tell Home Assistant clients apart.
USER_AGENT: Final = f"UkraineEnergy-HomeAssistant/{VERSION} HomeAssistant/{HA_VERSION}"

# All schedule times and dates published by the API are in Kyiv time,
# regardless of the Home Assistant time zone.
KYIV_TZ: Final = ZoneInfo("Europe/Kyiv")

# --- Network tuning --------------------------------------------------------
REQUEST_TIMEOUT: Final = 30  # seconds, regular JSON requests
CONNECT_TIMEOUT: Final = 20  # seconds, establishing a connection
# The server sends a ping comment every 25 s; three missed pings => dead stream.
STREAM_READ_TIMEOUT: Final = 80

# The API bans keys that make more than 3 successful stream connections in
# 5 minutes. We never make more than MAX_CONNECTIONS_PER_WINDOW in any rolling
# window, and we remember the attempts across Home Assistant restarts.
CONNECTION_WINDOW: Final = 300  # seconds
MAX_CONNECTIONS_PER_WINDOW: Final = 3
# A stream that stayed up this long is "healthy" and resets the backoff.
STABLE_CONNECTION: Final = 300  # seconds

# Delay before reconnecting after the server closed the stream gracefully.
# The server suggests 15 s; jitter spreads reconnects of many clients out so a
# server restart does not turn into a thundering herd.
RECONNECT_BASE_DELAY: Final = 15
RECONNECT_JITTER: Final = 45
# Backoff after errors (network problems, 5xx, unexpected responses).
ERROR_BACKOFF: Final = (15, 30, 60, 120, 300, 600, 900)
# Backoff while all stream sessions of the plan are taken by other clients.
SESSION_BUSY_BACKOFF: Final = (90, 180, 300, 600, 900)
SESSION_BUSY_ISSUE_AFTER: Final = 3  # consecutive rejections
RATE_LIMITED_MIN_DELAY: Final = 600  # API blocks reconnects for 10 minutes
BANNED_RETRY_DELAY: Final = 6 * 3600
MAX_RETRY_DELAY: Final = 26 * 3600
# Refresh the account (plan, queue list) on reconnect if older than this.
ACCOUNT_REFRESH_INTERVAL: Final = 12 * 3600

# Premium accounts may poll /v1/schedule (250 requests/day). We only use it as a
# fallback while the stream is down, at most once per POLL_INTERVAL.
POLL_INTERVAL: Final = 900  # seconds, ~96 requests/day worst case

# --- Storage ---------------------------------------------------------------
STORAGE_VERSION: Final = 1
STORAGE_SAVE_DELAY: Final = 10  # seconds
HISTORY_DAYS: Final = 7  # past days kept for the calendar

# --- Schedule values -------------------------------------------------------
OUTAGE_OFF: Final = "off"
OUTAGE_MAYBE: Final = "maybe"

DAY_STATUS_SCHEDULE: Final = "schedule"
DAY_STATUS_NO_OUTAGES: Final = "no_outages"
DAY_STATUS_EMERGENCY: Final = "emergency"
DAY_STATUS_UNKNOWN: Final = "unknown"

# States of the main "electricity" sensor.
STATE_POWER_ON: Final = "power_on"
STATE_OUTAGE: Final = "outage"
STATE_POSSIBLE_OUTAGE: Final = "possible_outage"
STATE_EMERGENCY: Final = "emergency"
ELECTRICITY_STATES: Final = [
    STATE_POWER_ON,
    STATE_OUTAGE,
    STATE_POSSIBLE_OUTAGE,
    STATE_EMERGENCY,
]

# Event types of the "schedule update" event entity.
EVENT_PUBLISHED: Final = "published"
EVENT_CHANGED: Final = "changed"

PLAN_PREMIUM: Final = "premium"

# --- Repair issues ---------------------------------------------------------
ISSUE_API_BANNED: Final = "api_banned"
ISSUE_ACCOUNT_BANNED: Final = "account_banned"
ISSUE_SESSION_BUSY: Final = "session_busy"
ISSUE_NO_QUEUES: Final = "no_queues"

# --- Frontend --------------------------------------------------------------
CARD_FILENAME: Final = "ukraine-energy-card.js"
CARD_URL: Final = f"/{DOMAIN}/{CARD_FILENAME}"
