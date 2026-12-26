"""The sectioned hardware form (create + rewire) and the diagnostics dump."""
from __future__ import annotations

from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from pytest_homeassistant_custom_component.common import async_mock_service

from custom_components.feedandwater.const import (
    CONF_CABINET_LIGHTS,
    CONF_HEATERS_WATER_CHANGE,
    CONF_LIGHTS,
    CONF_NOTIFY,
    CONF_RETURN_PUMPS,
    CONF_SKIMMERS,
    CONF_SLUG,
    CONF_TANK_VOLUME,
    CONF_TEMP_GUARD_RESTART,
    CONF_TEMP_SENSOR,
    CONF_WAVEMAKERS,
    DOMAIN,
)
from custom_components.feedandwater.diagnostics import (
    async_get_config_entry_diagnostics,
)

from conftest import CABINET, HEATER_1, RETURN, SKIMMER, TEMP, WAVE_1, press

PHONE = "notify.mobile_app_phone"
SECTIONS = ["pumps", "heaters_ato", "lighting", "monitoring", "alerts"]


def _sections(result) -> dict[str, bool]:
    """section name -> collapsed?"""
    return {
        str(marker): sec.options["collapsed"]
        for marker, sec in result["data_schema"].schema.items()
    }


async def test_create_tank_through_the_sectioned_form(
    hass: HomeAssistant, devices
):
    async_mock_service(hass, "notify", "mobile_app_phone")
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": "user"}
    )
    assert result["type"] is FlowResultType.MENU
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "tank"}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"name": "Nano Tank"}
    )
    assert result["step_id"] == "hardware"
    # A new tank opens on the pumps; everything optional starts folded.
    assert _sections(result) == {
        "pumps": False,
        "heaters_ato": True,
        "lighting": True,
        "monitoring": True,
        "alerts": True,
    }
    # The phone the instance knows about is offered for alerts
    alerts_schema = result["data_schema"].schema["alerts"].schema.schema
    notify_selector = next(iter(alerts_schema.values()))
    assert PHONE in notify_selector.config["options"]

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            "pumps": {
                CONF_WAVEMAKERS: [WAVE_1],
                CONF_SKIMMERS: [SKIMMER],
                CONF_RETURN_PUMPS: [RETURN],
            },
            "heaters_ato": {
                CONF_HEATERS_WATER_CHANGE: [HEATER_1],
                CONF_TEMP_SENSOR: TEMP,
            },
            "lighting": {CONF_CABINET_LIGHTS: [CABINET]},
            "monitoring": {},
            "alerts": {CONF_NOTIFY: [PHONE]},
        },
    )
    await hass.async_block_till_done()
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Nano Tank"
    assert result["data"] == {CONF_SLUG: "nano_tank"}

    # Options are stored flat — no section names leak into them
    options = result["options"]
    assert not set(SECTIONS) & set(options)
    assert options[CONF_WAVEMAKERS] == [WAVE_1]
    assert options[CONF_HEATERS_WATER_CHANGE] == [HEATER_1]
    assert options[CONF_TEMP_SENSOR] == TEMP
    assert options[CONF_TEMP_GUARD_RESTART] is True
    assert options[CONF_CABINET_LIGHTS] == [CABINET]
    assert options[CONF_NOTIFY] == [PHONE]
    assert options[CONF_LIGHTS] == []
    assert options[CONF_TANK_VOLUME] == 0

    # ...and the tank it made actually works
    await press(hass, "button.nano_tank_start_water_change")
    assert devices.state(HEATER_1) == "off"
    assert devices.state(CABINET) == "on"
    assert hass.states.get("number.nano_tank_temp_guard_min") is not None

    entry = hass.config_entries.async_entries(DOMAIN)[0]
    await hass.config_entries.async_unload(entry.entry_id)


async def test_rewire_opens_used_sections_and_can_clear_the_sensor(
    hass: HomeAssistant, setup_tank, devices
):
    entry = await setup_tank(
        {
            CONF_HEATERS_WATER_CHANGE: [HEATER_1],
            CONF_TEMP_SENSOR: TEMP,
            CONF_NOTIFY: ["notify.typed_in_by_hand"],
        }
    )
    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert result["type"] is FlowResultType.FORM
    assert _sections(result) == {
        "pumps": False,
        "heaters_ato": False,
        "lighting": True,
        "monitoring": True,
        "alerts": False,
    }
    alerts_schema = result["data_schema"].schema["alerts"].schema.schema
    assert "notify.typed_in_by_hand" in next(iter(alerts_schema.values())).config[
        "options"
    ]

    # Submit with the temperature sensor emptied and a light added
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        {
            # (the frontend sends an emptied multi-pick as [] — a key that is
            # left out altogether keeps its current value)
            "pumps": {
                CONF_WAVEMAKERS: [WAVE_1],
                CONF_SKIMMERS: [],
                CONF_RETURN_PUMPS: [RETURN],
            },
            "heaters_ato": {CONF_HEATERS_WATER_CHANGE: [HEATER_1]},
            "lighting": {CONF_CABINET_LIGHTS: [CABINET]},
            "monitoring": {},
            "alerts": {CONF_NOTIFY: []},
        },
    )
    await hass.async_block_till_done()
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert CONF_TEMP_SENSOR not in entry.options
    assert entry.options[CONF_CABINET_LIGHTS] == [CABINET]
    assert entry.options[CONF_NOTIFY] == []
    assert entry.options[CONF_SKIMMERS] == []
    # Reloaded with the new wiring: the guard's number is gone again
    assert hass.states.get("number.reef_cabinet_light_linger") is not None
    guard = hass.states.get("number.reef_temp_guard_min")
    assert guard is None or guard.state == "unavailable"


async def test_light_timer_entry_rewire_keeps_its_light(
    hass: HomeAssistant, setup_tank, devices
):
    """Standalone entries share the form: their one populated section opens."""
    entry = await setup_tank(slug="strip", title="Strip")
    hass.config_entries.async_update_entry(entry, options={CONF_LIGHTS: [CABINET]})
    await hass.async_block_till_done()
    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert _sections(result)["lighting"] is False
    assert _sections(result)["pumps"] is True


async def test_diagnostics(hass: HomeAssistant, setup_tank, devices):
    entry = await setup_tank(
        {
            CONF_HEATERS_WATER_CHANGE: [HEATER_1],
            CONF_TEMP_SENSOR: TEMP,
            CONF_NOTIFY: ["notify.mobile_app_sams_iphone"],
        }
    )
    await press(hass, "button.reef_start_water_change")
    data = await async_get_config_entry_diagnostics(hass, entry)

    assert "sams_iphone" not in str(data)  # notify targets are redacted
    assert data["alert_targets"] == 1
    assert data["entry"]["options"][CONF_HEATERS_WATER_CHANGE] == [HEATER_1]
    assert data["water_change"]["stage"] == "paused"
    assert data["water_change"]["held_off"] == [HEATER_1]
    assert data["watchdog"]["commanded"][HEATER_1] == "off"
    assert data["devices"][HEATER_1]["state"] == "off"
    assert data["devices"][TEMP]["unit"] == "°C"
    assert data["temperature_guard"]["sensor"] == TEMP
    assert data["temperature_guard"]["reading"] == 25.5
    assert data["feed_schedule"] == {"enabled": True, "times": [], "next_at": None}

    import json

    json.dumps(data)  # must be serializable as-is
