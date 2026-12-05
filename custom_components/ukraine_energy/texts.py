"""Human-readable texts that cannot come from translation files.

Calendar event titles and event summaries are data, not UI strings, so they
are picked here by the Home Assistant language (Ukrainian or English).
"""

from __future__ import annotations

from .const import DAY_STATUS_EMERGENCY, DAY_STATUS_UNKNOWN, OUTAGE_MAYBE
from .models import DaySchedule

_TEXTS: dict[str, dict[str, str]] = {
    "en": {
        "outage": "Power outage",
        "possible_outage": "Possible power outage",
        "emergency": "Emergency outages",
        "no_outages": "No outages",
        "unknown": "No schedule yet",
        "possible": "possible",
    },
    "uk": {
        "outage": "Відключення світла",
        "possible_outage": "Можливе відключення світла",
        "emergency": "Екстрені відключення",
        "no_outages": "Без відключень",
        "unknown": "Графіка ще немає",
        "possible": "можливе",
    },
}


def texts(language: str | None) -> dict[str, str]:
    """Return the texts for a Home Assistant language."""
    if language and language.split("-")[0].lower() == "uk":
        return _TEXTS["uk"]
    return _TEXTS["en"]


def day_summary(day: DaySchedule, language: str | None) -> str:
    """Summarize a day, e.g. "08:00–12:00, 18:00–20:00 (possible)"."""
    t = texts(language)
    if day.status == DAY_STATUS_EMERGENCY:
        return t["emergency"]
    if day.status == DAY_STATUS_UNKNOWN:
        return t["unknown"]
    if not day.outages:
        return t["no_outages"]
    parts = []
    for outage in day.outages:
        part = f"{outage.start_text}–{outage.end_text}"
        if outage.kind == OUTAGE_MAYBE:
            part += f" ({t['possible']})"
        parts.append(part)
    return ", ".join(parts)
