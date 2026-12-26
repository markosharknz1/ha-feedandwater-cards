"""Pure-logic tests for custom_components/feedandwater/util.py.

Plain pytest, no Home Assistant test harness — same deliberate convention
as the maintainer's jebao_local repo (pytest-homeassistant-custom-component
breaks plain tests on native Windows via its import-time event-loop-policy
side effects).
"""
from __future__ import annotations

import importlib.util
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

# Load util.py directly by file path rather than importing the package —
# the package __init__ imports homeassistant, which deliberately isn't
# installed in CI (plain pytest, no HA test harness).
_UTIL_PATH = (
    Path(__file__).resolve().parents[1]
    / "custom_components"
    / "feedandwater"
    / "util.py"
)
_spec = importlib.util.spec_from_file_location("fw_util", _UTIL_PATH)
_util = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_util)

compute_off_durations = _util.compute_off_durations
parse_tracked_devices = _util.parse_tracked_devices
slugify_name = _util.slugify_name
valid_slug = _util.valid_slug


def test_slugify_name() -> None:
    assert slugify_name("Main Display Tank") == "main_display_tank"
    assert slugify_name("Reef") == "reef"
    assert slugify_name("Frag Tank #2") == "frag_tank_2"
    assert slugify_name("  2-Foot MOW  ") == "foot_mow"
    # nothing derivable -> empty string, caller shows the error
    assert slugify_name("123") == ""
    assert slugify_name("!!!") == ""


def test_valid_slugs() -> None:
    assert valid_slug("reef")
    assert valid_slug("frag_2")
    assert valid_slug("a")


def test_invalid_slugs() -> None:
    assert not valid_slug("")
    assert not valid_slug("Reef")
    assert not valid_slug("2tank")
    assert not valid_slug("my tank")
    assert not valid_slug("tank-1")
    assert not valid_slug("_tank")


def test_parse_tracked_devices() -> None:
    assert parse_tracked_devices("") == []
    assert parse_tracked_devices(" ,  , ") == []
    assert parse_tracked_devices("switch.a, fan.b ,switch.c") == [
        "switch.a",
        "fan.b",
        "switch.c",
    ]


@dataclass
class FakeState:
    state: str
    last_changed: datetime
    attributes: dict[str, Any] = field(default_factory=dict)


def test_compute_off_durations() -> None:
    now = datetime(2026, 8, 2, 12, 0, 0, tzinfo=timezone.utc)
    states = {
        "switch.skimmer": FakeState(
            "off", now - timedelta(minutes=90), {"friendly_name": "Skimmer"}
        ),
        "fan.wavemaker": FakeState("on", now - timedelta(hours=5)),
        "switch.gone": FakeState("unavailable", now),
    }
    result = compute_off_durations(
        ["switch.skimmer", "fan.wavemaker", "switch.gone", "switch.missing"],
        states.get,
        now,
    )
    # unavailable and missing entities are skipped, matching the YAML template
    assert [d["entity_id"] for d in result] == ["switch.skimmer", "fan.wavemaker"]
    assert result[0] == {
        "entity_id": "switch.skimmer",
        "name": "Skimmer",
        "state": "off",
        "off_minutes": 90.0,
    }
    # entities that are on report zero off-time and fall back to entity_id as name
    assert result[1]["off_minutes"] == 0.0
    assert result[1]["name"] == "fan.wavemaker"


# --- Scheduled-feed time parsing ------------------------------------------

parse_feed_times = _util.parse_feed_times
format_feed_times = _util.format_feed_times
next_feed_time = _util.next_feed_time


def test_parse_feed_times_sorts_and_dedupes():
    assert parse_feed_times("18:30, 8:00,08:00") == [(8, 0), (18, 30)]
    assert parse_feed_times("7.15; 12:00  21:45") == [(7, 15), (12, 0), (21, 45)]


def test_parse_feed_times_empty_is_no_schedule():
    assert parse_feed_times("") == []
    assert parse_feed_times("  ,  ") == []
    assert parse_feed_times(None) == []


def test_parse_feed_times_rejects_bad_entries():
    import pytest

    for bad in ("25:00", "8:60", "8am", "0800", "8:5"):
        with pytest.raises(ValueError):
            parse_feed_times(f"08:00, {bad}")


def test_format_feed_times_round_trip():
    assert format_feed_times(parse_feed_times("8:00,18:30")) == "08:00, 18:30"


def test_next_feed_time_rolls_to_tomorrow():
    now = datetime(2026, 12, 26, 12, 0, tzinfo=timezone.utc)
    times = [(8, 0), (18, 30)]
    assert next_feed_time(times, now) == now.replace(hour=18, minute=30)
    late = now.replace(hour=19)
    assert next_feed_time(times, late) == datetime(
        2026, 12, 27, 8, 0, tzinfo=timezone.utc
    )
    # Exactly on a slot: that slot is "now", so the next one is returned
    assert next_feed_time(times, now.replace(hour=8)) == now.replace(
        hour=18, minute=30
    )
    assert next_feed_time([], now) is None
