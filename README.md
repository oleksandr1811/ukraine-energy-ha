<p align="center">
  <img src="custom_components/ukraine_energy/brand/icon@2x.png" width="128" alt="Ukraine Energy">
</p>

<h1 align="center">Ukraine Energy</h1>

<p align="center">
  Power outage schedules for <b>every region of Ukraine</b> in Home Assistant — in real time.
</p>

<p align="center">
  <a href="https://github.com/hacs/integration"><img src="https://img.shields.io/badge/HACS-Custom-41BDF5.svg" alt="HACS"></a>
  <a href="https://github.com/oleksandr1811/ukraine-energy-ha/releases"><img src="https://img.shields.io/github/v/release/oleksandr1811/ukraine-energy-ha" alt="Release"></a>
  <img src="https://img.shields.io/badge/Home%20Assistant-2025.2%2B-03a9f4" alt="Home Assistant 2025.2+">
  <a href="https://t.me/tviy_elektrik_bot"><img src="https://img.shields.io/badge/Telegram-@tviy__elektrik__bot-2481CC?logo=telegram" alt="Telegram bot"></a>
</p>

---

## Why it is different

Ukraine Energy gets its schedules from the Telegram bot **[Tviy Elektryk (@tviy_elektrik_bot)](https://t.me/tviy_elektrik_bot)** through its official API:

- ⚡ **Super-accurate schedules for all regions of Ukraine** — every oblenergo, DTEK, and even Ukrzaliznytsia networks, in one format.
- 🛡️ **A rock-solid API** — the same one the bot runs on. Changes arrive instantly over a live connection, no polling every few minutes.
- 🧘 **No more broken scrapers** — utilities change their websites all the time, and integrations that parse those sites break with them. This one doesn't parse anything, so you don't have to update it every week. Install it and forget about it.

<p align="center">
  <img src="docs/images/cards.png" alt="Dashboard card" width="680">
</p>

## Features

- **Live updates** over Server-Sent Events: a new or changed schedule shows up in seconds.
- **Exact timing without polling**: states change precisely when an outage starts or ends.
- **Works offline**: the last known schedules are cached and survive restarts, even without internet.
- **Clean and light**: a few useful entities per queue, extras disabled by default, schedule details kept out of the recorder database, no YAML, no log spam. Removing the integration removes everything it created.
- **Dashboard card included**: a timeline for today and tomorrow, loaded automatically — no extra installs.
- **Automation-ready**: calendar triggers ("15 minutes before an outage"), schedule-change events with a ready-to-send summary, and timestamp sensors.
- **Every queue you follow in the bot** appears automatically, and disappears when you remove it in the bot.
- **Polite to the API**: it never reconnects more often than the API allows, even if you restart Home Assistant many times in a row, so your key is never rate-limited.
- English and Ukrainian.

## Before you start

1. Open **[@tviy_elektrik_bot](https://t.me/tviy_elektrik_bot)** in Telegram.
2. Add the cities and queues you want to follow: 📋 **Мої черги** (My queues). Only these queues are available in Home Assistant.
3. Create an API key: ⚙️ **Налаштування → 👨‍💻 Для розробників → 🔑 Створити ключ** (Settings → For developers → Create key). The bot shows the key once — copy it.

## Installation

### HACS (recommended)

[![Open your Home Assistant instance and open this repository in HACS.](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=oleksandr1811&repository=ukraine-energy-ha&category=integration)

Or manually: HACS → ⋮ → **Custom repositories** → add `https://github.com/oleksandr1811/ukraine-energy-ha` with category **Integration** → install **Ukraine Energy** → restart Home Assistant.

### Manual

Copy `custom_components/ukraine_energy` into the `custom_components` folder of your Home Assistant configuration and restart.

## Setup

[![Open your Home Assistant instance and start setting up Ukraine Energy.](https://my.home-assistant.io/badges/config_flow_start.svg)](https://my.home-assistant.io/redirect/config_flow_start/?domain=ukraine_energy)

**Settings → Devices & services → Add integration → Ukraine Energy**, paste the key, confirm the queues that were found. That's all.

<p align="center"><img src="docs/images/setup.png" alt="Setup" width="420"></p>

## What you get

Each queue you follow becomes a device (named as in the bot, e.g. "Home"):

| Entity | Example | What it is for |
| --- | --- | --- |
| `sensor.<queue>_electricity` | `power_on` / `outage` / `possible_outage` / `emergency` | The state right now, by the schedule. Carries the full schedule for the card. |
| `sensor.<queue>_next_outage` | in 2 hours | Start of the next outage (attribute `end`). |
| `sensor.<queue>_power_back_on` | in 40 minutes | When power returns (end of the current or next outage). |
| `sensor.<queue>_outage_time_today` | 6 h | Hours without power today. |
| `sensor.<queue>_outage_time_tomorrow` | 4 h | Hours without power tomorrow (unknown until published). |
| `calendar.<queue>_outages` | | Outages as calendar events — for the calendar card and calendar triggers. |
| `event.<queue>_schedule_update` | `published` / `changed` | Fires when tomorrow's schedule is published or a schedule changes. |
| `sensor.<queue>_next_possible_outage` | *disabled by default* | For regions that publish "possible" outages. |
| `sensor.<queue>_schedule_updated` | *diagnostic* | When the source last changed the schedule. |

Plus one diagnostic `binary_sensor.ukraine_energy_connection` that shows whether the live connection to the API is up.

All times are Kyiv time from the source and are handled correctly whatever time zone Home Assistant uses, including the days when clocks change.

## Dashboard card

The card is loaded automatically. Add it from the card picker (search for **Ukraine Energy**) or with YAML:

```yaml
type: custom:ukraine-energy-card
entity: sensor.home_electricity
# optional
title: Home
show_tomorrow: true
show_intervals: true
```

The built-in **Calendar** card works with `calendar.<queue>_outages` too.

## Automation examples

Entity ids below assume a queue named "Home" in the bot — use your own.

**Notify when tomorrow's schedule is published or a schedule changes:**

```yaml
automation:
  - alias: "Outage schedule updated"
    triggers:
      - trigger: state
        entity_id: event.home_schedule_update
        not_from: unavailable
        not_to: unavailable
    actions:
      - action: notify.mobile_app_phone
        data:
          title: >-
            {{ 'Tomorrow' if trigger.to_state.attributes.day == 'tomorrow' else 'Today' }}:
            {{ 'new schedule' if trigger.to_state.attributes.event_type == 'published' else 'schedule changed' }}
          message: "{{ trigger.to_state.attributes.summary }}"
```

**15 minutes before an outage — turn off the boiler:**

```yaml
automation:
  - alias: "Prepare for an outage"
    triggers:
      - trigger: calendar
        event: start
        entity_id: calendar.home_outages
        offset: "-0:15:00"
    conditions:
      - condition: template
        value_template: "{{ trigger.calendar_event.summary in ['Power outage', 'Відключення світла'] }}"
    actions:
      - action: switch.turn_off
        target:
          entity_id: switch.boiler
```

**When power is back by the schedule:**

```yaml
automation:
  - alias: "Power is back"
    triggers:
      - trigger: state
        entity_id: sensor.home_electricity
        from: outage
        to: power_on
    actions:
      - action: notify.mobile_app_phone
        data:
          message: "Power should be back now ⚡"
```

The event attributes are `event_type`, `date`, `day` (`today`/`tomorrow`), `status`, `summary` (e.g. `08:00–12:00, 18:00–20:00 (possible)`), `outages`, `off_minutes`, `possible_minutes`, `queue`, `queue_name`.

## Free and Premium API plans

The integration works on the **free plan**. It uses one live connection (the free plan allows one at a time).

| | Free | Premium (100 Telegram Stars / year) |
| --- | --- | --- |
| Queues | up to 3 | up to 10 |
| Live connections at once | 1 | 3 |
| Backup polling while the live connection is down | — | ✓ (automatic, every 15 minutes at most) |

Premium is bought in the bot: ⚙️ **Налаштування → 👨‍💻 Для розробників → 💳 Тариф**. Changing the plan needs no reconfiguration — the integration notices it by itself.

If another app or another Home Assistant uses the same key on the free plan, Home Assistant shows a repair notice and keeps the last known schedules while it retries with long pauses.

## Troubleshooting

- **"Enter the new API key"** — a new key was created in the bot, which disables the old one. Paste the new key into the notification Home Assistant shows.
- **No entities** — add queues in the bot (📋 Мої черги); they appear by themselves.
- **Connection is off** — check `binary_sensor.ukraine_energy_connection` attributes `last_error` and `next_retry`. Schedules stay available from the cache meanwhile.
- **Diagnostics** — Settings → Devices & services → Ukraine Energy → ⋮ → Download diagnostics. The key and personal data are removed from the file.
- **Debug logs**:
  ```yaml
  logger:
    logs:
      custom_components.ukraine_energy: debug
  ```

## Removal

Settings → Devices & services → Ukraine Energy → ⋮ → **Delete**. Devices, entities, the cache file and the dashboard card are removed. Then uninstall it in HACS if you installed it from there.

## Privacy

The integration talks only to `elektrik.alex1811.ovh` (the API of the bot) with your key. Nothing else is sent anywhere.

## Development

```bash
uv venv --python 3.14 && source .venv/bin/activate
uv pip install -r requirements_test.txt
pytest
```

`tests/fake_api.py` is a complete fake of the API (including the stream and rate limits). Run it with `python -m tests.fake_api --port 8899 --key te_demo` and start Home Assistant with `UKRAINE_ENERGY_API_URL=http://127.0.0.1:8899` to try everything locally.

## License

[The Unlicense](LICENSE) — public domain. Use it, copy it, change it, sell it; no strings attached.

Not affiliated with any power company, DTEK, Ukrzaliznytsia or Home Assistant.
