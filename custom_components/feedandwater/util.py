"""Pure helpers, kept free of Home Assistant imports so plain pytest can
run them (same testing convention as the maintainer's jebao_local repo —
no pytest-homeassistant-custom-component)."""
from __future__ import annotations

import re
from datetime import datetime
from typing import Any, Protocol

SLUG_PATTERN = re.compile(r"[a-z][a-z0-9_]*")


def valid_slug(slug: str) -> bool:
    """Lowercase letters/digits/underscores, starting with a letter —
    identical rule to generate_tank.py in the YAML flavor."""
    return bool(SLUG_PATTERN.fullmatch(slug))


def slugify_name(name: str) -> str:
    """Derive a valid slug from a tank name, so the config flow's prefix
    field can be optional ("Main Display Tank" -> "main_display_tank").

    Returns "" when nothing valid can be derived (e.g. all digits/symbols);
    the caller decides how to error in that case.
    """
    cleaned = re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_")
    cleaned = cleaned.lstrip("0123456789_")
    return cleaned if valid_slug(cleaned) else ""


def parse_tracked_devices(raw: str) -> list[str]:
    """Comma-separated entity_ids -> cleaned list."""
    return [item.strip() for item in raw.split(",") if item.strip()]


class _StateLike(Protocol):
    state: str
    last_changed: datetime

    @property
    def attributes(self) -> dict[str, Any]: ...


def compute_off_durations(
    tracked: list[str],
    get_state: Any,
    now: datetime,
) -> list[dict[str, Any]]:
    """Port of the YAML flavor's off-duration Jinja template.

    get_state is hass.states.get (or any callable returning an object with
    .state, .last_changed, .attributes, or None). Entities that are
    missing/unknown/unavailable are skipped, matching the template.
    """
    result: list[dict[str, Any]] = []
    for entity_id in tracked:
        state: _StateLike | None = get_state(entity_id)
        if state is None or state.state in ("unknown", "unavailable"):
            continue
        off_minutes = 0.0
        if state.state == "off":
            off_minutes = round((now - state.last_changed).total_seconds() / 60, 1)
        result.append(
            {
                "entity_id": entity_id,
                "name": state.attributes.get("friendly_name") or entity_id,
                "state": state.state,
                "off_minutes": off_minutes,
            }
        )
    return result


_FEED_TIME = re.compile(r"^(\d{1,2})[:.](\d{2})$")


def parse_feed_times(raw: str) -> list[tuple[int, int]]:
    """'8:00, 18:30' -> [(8, 0), (18, 30)] — the scheduled-feed times, as
    24-hour local times separated by commas/spaces/semicolons. Sorted and
    de-duplicated; empty input is an empty schedule. Raises ValueError
    naming the first entry that isn't a valid time."""
    times: set[tuple[int, int]] = set()
    for part in re.split(r"[,;\s]+", (raw or "").strip()):
        if not part:
            continue
        match = _FEED_TIME.match(part)
        if not match:
            raise ValueError(part)
        hour, minute = int(match.group(1)), int(match.group(2))
        if hour > 23 or minute > 59:
            raise ValueError(part)
        times.add((hour, minute))
    return sorted(times)


def format_feed_times(times: list[tuple[int, int]]) -> str:
    return ", ".join(f"{hour:02d}:{minute:02d}" for hour, minute in times)


def next_feed_time(times: list[tuple[int, int]], now: datetime) -> datetime | None:
    """The next occurrence of any scheduled time strictly after `now`
    (a timezone-aware local datetime)."""
    if not times:
        return None
    from datetime import timedelta

    candidates = []
    for hour, minute in times:
        at = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
        if at <= now:
            at += timedelta(days=1)
        candidates.append(at)
    return min(candidates)
