"""Tests of the Server-Sent Events parser."""

from __future__ import annotations

from custom_components.ukraine_energy.api import MAX_EVENT_SIZE, SseParser


def feed_all(parser: SseParser, *chunks: bytes) -> list[tuple[str, str]]:
    """Feed chunks and return (event, data) pairs."""
    events = []
    for chunk in chunks:
        events.extend((e.event, e.data) for e in parser.feed(chunk))
    return events


def test_basic_event_with_id_and_retry() -> None:
    """A normal event from the server."""
    parser = SseParser()
    events = parser.feed(b'retry: 15000\n\nevent: schedule\nid: 3\ndata: {"a":1}\n\n')
    assert [(e.event, e.data, e.id) for e in events] == [("schedule", '{"a":1}', "3")]
    assert parser.retry == 15000


def test_split_everywhere() -> None:
    """Events split at any byte boundary are reassembled."""
    raw = 'event: hello\ndata: {"t":"Привіт ⚡"}\n\n: ping\n\nevent: notice\ndata: x\n\n'.encode()
    expected = [("hello", '{"t":"Привіт ⚡"}'), ("notice", "x")]
    for size in range(1, 12):
        parser = SseParser()
        chunks = [raw[i : i + size] for i in range(0, len(raw), size)]
        assert feed_all(parser, *chunks) == expected, size


def test_line_endings_crlf_and_cr() -> None:
    """CRLF and lone CR are valid line endings, also split across chunks."""
    parser = SseParser()
    assert feed_all(parser, b"event: a\r\ndata: 1\r", b"\n\r\n") == [("a", "1")]
    parser = SseParser()
    # The last CR might still be followed by LF, so the event completes with
    # the next byte.
    assert feed_all(parser, b"event: b\rdata: 2\r\r") == []
    assert feed_all(parser, b"event: c") == [("b", "2")]


def test_comments_are_ignored() -> None:
    """Keep-alive pings produce no events."""
    parser = SseParser()
    assert feed_all(parser, b": ping\n\n: ping\n\n") == []


def test_multiline_data_and_default_event() -> None:
    """Data lines are joined with newlines; the default event is "message"."""
    parser = SseParser()
    assert feed_all(parser, b"data: line1\ndata:line2\n\n") == [("message", "line1\nline2")]


def test_bom_and_field_without_colon() -> None:
    """A leading BOM is skipped and "data" without a colon means empty data."""
    parser = SseParser()
    assert feed_all(parser, "﻿event: x\ndata\ndata: y\n\n".encode()) == [("x", "\ny")]


def test_event_without_data_is_not_dispatched() -> None:
    """An event with no data lines is dropped, and its type does not leak."""
    parser = SseParser()
    assert feed_all(parser, b"event: lonely\n\ndata: z\n\n") == [("message", "z")]


def test_oversized_line_is_dropped() -> None:
    """A runaway line does not eat memory and the stream recovers."""
    parser = SseParser()
    assert parser.feed(b"data: " + b"a" * (MAX_EVENT_SIZE + 10)) == []
    assert feed_all(parser, b"\n\nevent: ok\ndata: 1\n\n") == [("ok", "1")]
