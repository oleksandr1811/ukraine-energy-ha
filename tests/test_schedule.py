"""Tests of schedule parsing and time logic."""

from __future__ import annotations

from datetime import UTC, date, datetime

import pytest

from custom_components.ukraine_energy.const import (
    STATE_EMERGENCY,
    STATE_OUTAGE,
    STATE_POSSIBLE_OUTAGE,
    STATE_POWER_ON,
)
from custom_components.ukraine_energy.models import (
    Outage,
    QueueData,
    parse_day,
    parse_queue_update,
    parse_time,
)
from custom_components.ukraine_energy.schedule import (
    build_intervals,
    compute_snapshot,
    kyiv_datetime,
)
from custom_components.ukraine_energy.texts import day_summary

from .fake_api import make_day, make_queue

TODAY = date(2026, 12, 5)
TOMORROW = date(2026, 12, 6)


def kyiv(day: date, hhmm: str) -> datetime:
    """Return an aware Kyiv datetime."""
    h, m = map(int, hhmm.split(":"))
    return kyiv_datetime(day, h * 60 + m)


@pytest.mark.parametrize(
    ("text", "minutes"),
    [
        ("00:00", 0),
        ("08:30", 510),
        ("24:00", 1440),
        ("7:05", 425),
        ("24:01", None),
        ("12:60", None),
        ("ab:cd", None),
        ("", None),
        (None, None),
        ("12", None),
    ],
)
def test_parse_time(text: str | None, minutes: int | None) -> None:
    """Times are parsed strictly."""
    assert parse_time(text) == minutes


def test_parse_day_normalizes_outages() -> None:
    """Overlaps merge, "off" wins over "maybe", junk is skipped, "00:00" end works."""
    day = parse_day(
        {
            "date": "2026-12-05",
            "status": "schedule",
            "outages": [
                {"from": "10:00", "to": "12:00", "type": "maybe"},
                {"from": "08:00", "to": "11:00", "type": "off"},
                {"from": "11:00", "to": "11:30", "type": "off"},
                {"from": "20:00", "to": "18:00", "type": "off"},
                {"from": "bad", "to": "18:00", "type": "off"},
                {"from": "13:00", "to": "14:00", "type": "weird"},
                {"from": "23:00", "to": "00:00", "type": "off"},
                "garbage",
            ],
            "updatedAt": "2026-12-04T19:41:07.000Z",
        }
    )
    assert day is not None
    assert day.outages == (
        Outage(480, 690, "off"),
        Outage(690, 720, "maybe"),
        Outage(1380, 1440, "off"),
    )
    assert day.off_minutes == 270
    assert day.maybe_minutes == 30
    assert day.updated_at == datetime(2026, 12, 4, 19, 41, 7, tzinfo=UTC)


def test_parse_day_unknown_status_and_bad_input() -> None:
    """Unknown statuses degrade gracefully; unusable days are rejected."""
    day = parse_day({"date": "2026-12-05", "status": "future_status", "outages": []})
    assert day is not None
    assert day.status == "unknown"
    day = parse_day(
        {
            "date": "2026-12-05",
            "status": "future_status",
            "outages": [{"from": "01:00", "to": "02:00", "type": "off"}],
        }
    )
    assert day is not None
    assert day.status == "schedule"
    assert parse_day({"status": "schedule"}) is None
    assert parse_day("nope") is None


def test_queue_update_roundtrip() -> None:
    """A queue object survives storage serialization."""
    raw = make_queue(
        412,
        "3.1",
        "Дім",
        make_day(TODAY, [("08:00", "12:00", "off"), ("18:00", "20:00", "maybe")]),
        make_day(TOMORROW, [("00:00", "02:00", "off")]),
    )
    update = parse_queue_update(raw)
    assert update is not None
    assert update.covered == (TODAY, TOMORROW)
    queue = QueueData(info=update.info, days=dict(update.days))
    restored = QueueData.from_dict(queue.as_dict())
    assert restored == queue
    assert restored.info.display_name == "Дім"
    assert restored.info.title == "Черга 3.1"
    assert restored.info.operator == "Хмельницькобленерго"


def test_queue_without_name_uses_title() -> None:
    """Unnamed queues are called by label and code."""
    update = parse_queue_update(make_queue(5, "15", None))
    assert update is not None
    assert update.info.display_name == "Черга 15"
    assert parse_queue_update({"code": "1"}) is None


def _days() -> dict[date, object]:
    today = parse_day(
        make_day(
            TODAY,
            [("08:00", "12:00", "off"), ("18:00", "20:00", "maybe"), ("22:00", "24:00", "off")],
        )
    )
    tomorrow = parse_day(make_day(TOMORROW, [("00:00", "02:00", "off"), ("14:00", "16:00", "off")]))
    return {TODAY: today, TOMORROW: tomorrow}


def test_intervals_merge_across_midnight() -> None:
    """22:00–24:00 today and 00:00–02:00 tomorrow form one outage."""
    intervals = build_intervals(_days(), TODAY)
    assert [(i.start, i.end, i.kind) for i in intervals] == [
        (kyiv(TODAY, "08:00"), kyiv(TODAY, "12:00"), "off"),
        (kyiv(TODAY, "18:00"), kyiv(TODAY, "20:00"), "maybe"),
        (kyiv(TODAY, "22:00"), kyiv(TOMORROW, "02:00"), "off"),
        (kyiv(TOMORROW, "14:00"), kyiv(TOMORROW, "16:00"), "off"),
    ]


def test_snapshot_during_outage() -> None:
    """In an outage: state, when power returns, what's next."""
    snap = compute_snapshot(_days(), kyiv(TODAY, "10:00"))
    assert snap.state == STATE_OUTAGE
    assert snap.power_on_at == kyiv(TODAY, "12:00")
    assert snap.next_outage is not None
    assert snap.next_outage.start == kyiv(TODAY, "22:00")
    assert snap.next_outage.end == kyiv(TOMORROW, "02:00")
    assert snap.next_possible_outage is not None
    assert snap.next_possible_outage.start == kyiv(TODAY, "18:00")
    assert snap.next_change == kyiv(TODAY, "12:00")


def test_snapshot_boundaries() -> None:
    """Start is inclusive, end exclusive."""
    days = _days()
    assert compute_snapshot(days, kyiv(TODAY, "08:00")).state == STATE_OUTAGE
    assert compute_snapshot(days, kyiv(TODAY, "12:00")).state == STATE_POWER_ON
    snap = compute_snapshot(days, kyiv(TODAY, "19:00"))
    assert snap.state == STATE_POSSIBLE_OUTAGE
    assert snap.power_on_at == kyiv(TOMORROW, "02:00")  # end of the next real outage
    assert snap.next_change == kyiv(TODAY, "20:00")


def test_snapshot_power_on_and_next_change_is_midnight() -> None:
    """Without upcoming boundaries today, the next wake-up is Kyiv midnight."""
    days = {TODAY: parse_day(make_day(TODAY, [("01:00", "02:00", "off")]))}
    snap = compute_snapshot(days, kyiv(TODAY, "13:00"))
    assert snap.state == STATE_POWER_ON
    assert snap.next_outage is None
    assert snap.power_on_at is None
    assert snap.next_change == kyiv(TOMORROW, "00:00")


def test_snapshot_after_midnight_uses_tomorrow_as_today() -> None:
    """After midnight, yesterday's "tomorrow" becomes today without new data."""
    snap = compute_snapshot(_days(), kyiv(TOMORROW, "01:00"))
    assert snap.today is not None
    assert snap.today.date == TOMORROW
    assert snap.tomorrow is None
    assert snap.state == STATE_OUTAGE
    assert snap.power_on_at == kyiv(TOMORROW, "02:00")


def test_snapshot_unknown_and_emergency() -> None:
    """Unknown day => no state; emergency trumps the schedule."""
    assert compute_snapshot({}, kyiv(TODAY, "10:00")).state is None
    unknown = {TODAY: parse_day(make_day(TODAY, status="unknown"))}
    assert compute_snapshot(unknown, kyiv(TODAY, "10:00")).state is None
    emergency = {TODAY: parse_day(make_day(TODAY, [("08:00", "12:00", "off")], status="emergency"))}
    assert compute_snapshot(emergency, kyiv(TODAY, "13:00")).state == STATE_EMERGENCY


def test_snapshot_is_independent_of_home_assistant_timezone() -> None:
    """Kyiv times are used even when "now" is given in UTC."""
    now_utc = kyiv(TODAY, "10:00").astimezone(UTC)
    assert compute_snapshot(_days(), now_utc).state == STATE_OUTAGE


def test_dst_day_duration() -> None:
    """On the autumn DST change the 02:00–05:00 outage really lasts 4 hours."""
    dst_day = date(2026, 10, 25)
    days = {dst_day: parse_day(make_day(dst_day, [("02:00", "05:00", "off")]))}
    (interval,) = build_intervals(days, dst_day)
    assert interval.minutes == 240


def test_day_summary_languages() -> None:
    """Summaries are human friendly in both languages."""
    day = parse_day(make_day(TODAY, [("08:00", "12:00", "off"), ("18:00", "20:00", "maybe")]))
    assert day_summary(day, "uk") == "08:00–12:00, 18:00–20:00 (можливе)"
    assert day_summary(day, "en") == "08:00–12:00, 18:00–20:00 (possible)"
    assert day_summary(parse_day(make_day(TODAY)), "en") == "No outages"
    assert (
        day_summary(parse_day(make_day(TODAY, status="emergency")), "uk") == "Екстрені відключення"
    )
