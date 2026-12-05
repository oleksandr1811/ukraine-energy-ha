"""Consistency checks of manifest, translations and icons."""

from __future__ import annotations

import json
from pathlib import Path

from custom_components.ukraine_energy.const import ELECTRICITY_STATES, VERSION

ROOT = Path(__file__).parent.parent / "custom_components" / "ukraine_energy"


def load(name: str) -> dict:
    """Load a JSON file of the integration."""
    return json.loads((ROOT / name).read_text(encoding="utf-8"))


def keys(data: object, prefix: str = "") -> set[str]:
    """Return all key paths of a nested dict."""
    if not isinstance(data, dict):
        return {prefix}
    result: set[str] = set()
    for key, value in data.items():
        result |= keys(value, f"{prefix}.{key}" if prefix else key)
    return result


def test_version_matches_manifest() -> None:
    """The version constant matches manifest.json and the card."""
    assert load("manifest.json")["version"] == VERSION
    card = (ROOT / "frontend" / "ukraine-energy-card.js").read_text(encoding="utf-8")
    assert f'const VERSION = "{VERSION}";' in card


def test_translations_complete() -> None:
    """strings.json is the English file and Ukrainian has every key."""
    strings = load("strings.json")
    assert strings == load("translations/en.json")
    assert keys(load("translations/uk.json")) == keys(strings)


def test_every_entity_has_name_and_icon() -> None:
    """Each translation key has an icon, and enum states are translated."""
    entities = load("strings.json")["entity"]
    icons = load("icons.json")["entity"]
    for platform, items in entities.items():
        for key in items:
            assert key in icons[platform], f"{platform}.{key} has no icon"
    assert set(entities["sensor"]["electricity"]["state"]) == set(ELECTRICITY_STATES)
    assert set(icons["sensor"]["electricity"]["state"]) == set(ELECTRICITY_STATES)


def test_brand_images() -> None:
    """Brand images exist in the sizes Home Assistant expects."""
    for name, size in (("icon.png", 256), ("icon@2x.png", 512)):
        data = (ROOT / "brand" / name).read_bytes()
        assert data[:8] == b"\x89PNG\r\n\x1a\n"
        width = int.from_bytes(data[16:20], "big")
        height = int.from_bytes(data[20:24], "big")
        assert (width, height) == (size, size)
