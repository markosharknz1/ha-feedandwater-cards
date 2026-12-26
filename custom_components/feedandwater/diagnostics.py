"""Diagnostics download for a tank (Settings → Devices & services → the
entry's ⋮ menu → Download diagnostics).

One file answering what a bug report otherwise takes ten questions to
establish: how the tank is wired, what every wired device is reporting
right now, where each sequence is up to, and what the watchdog believes
it has commanded.
"""
from __future__ import annotations

from datetime import datetime
from typing import Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant

from .const import CONF_NOTIFY, DOMAIN
from .controllers import TankData

# Notify targets carry device names ("notify.mobile_app_sams_iphone").
TO_REDACT = {CONF_NOTIFY}


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value is not None else None


def _wired_entities(options: dict[str, Any]) -> list[str]:
    """Every entity_id mentioned anywhere in the entry's options."""
    found: list[str] = []
    for key, value in options.items():
        if key in TO_REDACT:
            continue
        for item in value if isinstance(value, list) else [value]:
            if isinstance(item, str) and "." in item and item not in found:
                found.append(item)
    return found


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: ConfigEntry
) -> dict[str, Any]:
    tank: TankData = hass.data[DOMAIN][entry.entry_id]
    options = dict(entry.options)

    devices: dict[str, Any] = {}
    for entity_id in _wired_entities(options):
        state = hass.states.get(entity_id)
        devices[entity_id] = (
            None
            if state is None
            else {
                "state": state.state,
                "last_changed": state.last_changed.isoformat(),
                "unit": state.attributes.get("unit_of_measurement"),
                "percentage": state.attributes.get("percentage"),
            }
        )

    data: dict[str, Any] = {
        "entry": {
            "title": entry.title,
            "version": entry.version,
            "data": dict(entry.data),
            "options": async_redact_data(options, TO_REDACT),
        },
        "settings": dict(tank.values),
        "devices": devices,
        "feed": {
            "stage": tank.feed.stage,
            "wavemakers_resume_at": _iso(tank.feed.wavemakers_resume_at),
            "skimmer_resume_at": _iso(tank.feed.skimmer_resume_at),
            "saved_speeds": dict(tank.feed.saved_speeds),
            "held_off": list(tank.feed.saved_aux),
        },
        "water_change": {
            "stage": tank.water.stage,
            "wavemakers_restart_at": _iso(tank.water.wavemakers_restart_at),
            "skimmer_restart_at": _iso(tank.water.skimmer_restart_at),
            "safety_at": _iso(tank.water.safety_at),
            "held_off": list(tank.water.saved_aux),
            "last_logged": _iso(tank.last_water_change),
            "log_entries": len(tank.water_change_log),
        },
        "watchdog": {
            "watched": tank.watched_onoff_entities(),
            "commanded": dict(tank._verify_expected),
            "retries": dict(tank._watchdog_retries),
            "unresponsive": sorted(tank.unresponsive),
            "alerted": sorted(tank._alerted_unresponsive),
        },
        "dropouts": {
            "counts": dict(tank.dropout_counts),
            "offline_since": {
                entity_id: _iso(since)
                for entity_id, since in tank.dropout_offline_since.items()
            },
            "recent": {k: list(v) for k, v in tank.dropout_events.items()},
        },
        "pump_pauses": {
            entity_id: _iso(until) for entity_id, until in tank.pump_pauses.items()
        },
        "alert_targets": len(tank.notify_targets()),
    }
    if tank.schedule is not None:
        data["feed_schedule"] = {
            "enabled": tank.schedule.enabled,
            "times": [f"{h:02d}:{m:02d}" for h, m in tank.schedule.times],
            "next_at": _iso(tank.schedule.next_at),
        }
    if tank.guard is not None:
        data["temperature_guard"] = {
            "sensor": tank.guard.sensor,
            "reading": tank.guard.reading(),
            "restarts_heaters": tank.guard.restarts_heaters,
            "held_heaters": tank.guard.held_heaters(),
            "tripped_at": _iso(tank.guard.tripped_at),
        }
    if tank.cabinet is not None:
        data["cabinet_light"] = {"off_at": _iso(tank.cabinet.off_at)}
    if tank.lights is not None:
        data["lights"] = {
            "stage": tank.lights.stage,
            "off_at": _iso(tank.lights.off_at),
        }
    if tank.has_night:
        data["night_feed"] = {
            "active": tank.night_active,
            "off_at": _iso(tank.night_off_at),
            "snapshot": dict(tank.night_snapshot),
        }
    if tank.is_maintenance:
        data["maintenance"] = {
            "last_done": _iso(tank.maintenance_last_done),
            "interval_days": tank.maintenance_interval_days,
            "due_at": _iso(tank.maintenance_due_at),
        }
    return data
