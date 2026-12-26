"""Temperature guard, push alerts and scheduled feeds."""
from __future__ import annotations

from datetime import timedelta

import pytest
from homeassistant.core import HomeAssistant, State
from homeassistant.exceptions import HomeAssistantError
from homeassistant.util import dt as dt_util
from homeassistant.util.unit_system import US_CUSTOMARY_SYSTEM
from pytest_homeassistant_custom_component.common import (
    async_capture_events,
    async_mock_service,
    mock_restore_cache,
)

from custom_components.feedandwater.const import (
    CONF_ATOS_WATER_CHANGE,
    CONF_HEATERS_FEED,
    CONF_HEATERS_WATER_CHANGE,
    CONF_NOTIFY,
    CONF_TEMP_GUARD_RESTART,
    CONF_TEMP_SENSOR,
)

from conftest import ATO, HEATER_1, RETURN, TEMP, WAVE_1, advance, press, tank_of

PHONE = "notify.mobile_app_phone"
GUARD = {
    CONF_HEATERS_WATER_CHANGE: [HEATER_1],
    CONF_ATOS_WATER_CHANGE: [ATO],
    CONF_TEMP_SENSOR: TEMP,
    CONF_NOTIFY: [PHONE],
}


def _temp(hass, value, unit="°C"):
    hass.states.async_set(TEMP, str(value), {"unit_of_measurement": unit})


# --- Temperature guard -----------------------------------------------------


async def test_guard_number_only_exists_with_a_sensor_and_heaters(
    hass: HomeAssistant, setup_tank
):
    await setup_tank()
    assert hass.states.get("number.reef_temp_guard_min") is None
    await setup_tank({CONF_TEMP_SENSOR: TEMP}, slug="nano", title="Nano")
    assert hass.states.get("number.nano_temp_guard_min") is None  # no heaters
    await setup_tank(GUARD, slug="frag", title="Frag")
    state = hass.states.get("number.frag_temp_guard_min")
    assert float(state.state) == 24
    assert state.attributes["unit_of_measurement"] == "°C"


async def test_guard_turns_held_heater_back_on_and_alerts(
    hass: HomeAssistant, setup_tank, devices, freezer
):
    alerts = async_mock_service(hass, "notify", "mobile_app_phone")
    events = async_capture_events(hass, "feedandwater_temperature_guard")
    await setup_tank(GUARD)

    await press(hass, "button.reef_start_water_change")
    assert devices.state(HEATER_1) == "off"
    _temp(hass, 24.4)  # still above the 24 °C guard
    await hass.async_block_till_done()
    assert devices.state(HEATER_1) == "off"
    assert alerts == []

    _temp(hass, 23.6)
    await hass.async_block_till_done()
    assert devices.state(HEATER_1) == "on"
    assert devices.state(ATO) == "off"  # only heaters come back early
    assert devices.state(RETURN) == "off"  # the water change itself carries on
    stage = hass.states.get("sensor.reef_water_change_stage")
    assert stage.state == "paused"
    assert stage.attributes["held_off"] == [ATO]
    assert len(alerts) == 1
    assert "23.6" in alerts[0].data["message"]
    assert "Turned back on" in alerts[0].data["message"]
    assert events[0].data["restarted"] is True
    assert events[0].data["heaters"] == [HEATER_1]

    _temp(hass, 23.2)  # still cold: nothing left to do, no second alert
    await hass.async_block_till_done()
    assert len(alerts) == 1

    await press(hass, "button.reef_resume_water_change")
    assert devices.state(ATO) == "on"
    assert devices.state(HEATER_1) == "on"


async def test_guard_trips_immediately_if_already_cold(
    hass: HomeAssistant, setup_tank, devices, freezer
):
    _temp(hass, 22.0)
    await setup_tank(GUARD)
    await press(hass, "button.reef_start_water_change")
    assert devices.state(HEATER_1) == "on"


async def test_guard_alert_only_leaves_the_heater_off(
    hass: HomeAssistant, setup_tank, devices, freezer
):
    """For heaters that sit where the water level drops: tell the user,
    don't run the heater dry."""
    alerts = async_mock_service(hass, "notify", "mobile_app_phone")
    await setup_tank({**GUARD, CONF_TEMP_GUARD_RESTART: False})
    await press(hass, "button.reef_start_water_change")
    _temp(hass, 23.0)
    await hass.async_block_till_done()
    _temp(hass, 22.5)
    await hass.async_block_till_done()

    assert devices.state(HEATER_1) == "off"
    assert len(alerts) == 1  # once per hold, however long it stays cold
    assert "Still off" in alerts[0].data["message"]
    assert HEATER_1 in hass.states.get(
        "sensor.reef_water_change_stage"
    ).attributes["held_off"]

    # A new hold speaks up again
    await press(hass, "button.reef_resume_water_change")
    await advance(hass, freezer, minutes=16)
    await press(hass, "button.reef_start_water_change")
    assert len(alerts) == 2


async def test_guard_covers_feed_mode_and_ignores_an_unreadable_sensor(
    hass: HomeAssistant, setup_tank, devices, freezer
):
    await setup_tank({CONF_HEATERS_FEED: [HEATER_1], CONF_TEMP_SENSOR: TEMP})
    await press(hass, "button.reef_start_feed")
    hass.states.async_set(TEMP, "unavailable")
    await hass.async_block_till_done()
    assert devices.state(HEATER_1) == "off"  # can't tell — do nothing
    _temp(hass, 20)
    await hass.async_block_till_done()
    assert devices.state(HEATER_1) == "on"
    assert hass.states.get("sensor.reef_feed_stage").attributes["held_off"] == []


async def test_guard_converts_a_sensor_in_another_unit(
    hass: HomeAssistant, setup_tank, devices, freezer
):
    """Threshold is in the system unit (°C here); a probe reporting °F is
    converted rather than compared raw."""
    await setup_tank(GUARD)
    await press(hass, "button.reef_start_water_change")
    _temp(hass, 78.0, "°F")  # 25.6 °C — fine
    await hass.async_block_till_done()
    assert devices.state(HEATER_1) == "off"
    _temp(hass, 74.0, "°F")  # 23.3 °C — below 24
    await hass.async_block_till_done()
    assert devices.state(HEATER_1) == "on"


async def test_guard_threshold_in_fahrenheit_on_us_systems(
    hass: HomeAssistant, setup_tank, devices, freezer
):
    hass.config.units = US_CUSTOMARY_SYSTEM
    _temp(hass, 78.0, "°F")
    await setup_tank(GUARD)
    state = hass.states.get("number.reef_temp_guard_min")
    assert float(state.state) == 75
    assert state.attributes["unit_of_measurement"] == "°F"
    await press(hass, "button.reef_start_water_change")
    assert devices.state(HEATER_1) == "off"
    _temp(hass, 74.0, "°F")
    await hass.async_block_till_done()
    assert devices.state(HEATER_1) == "on"


# --- Push alerts -----------------------------------------------------------


async def test_alert_goes_to_notify_entities_and_services(
    hass: HomeAssistant, setup_tank, devices
):
    legacy = async_mock_service(hass, "notify", "mobile_app_phone")
    modern = async_mock_service(hass, "notify", "send_message")
    hass.states.async_set("notify.kitchen_display", "unknown")
    entry = await setup_tank(
        {CONF_NOTIFY: [PHONE, "notify.kitchen_display", "notify.gone"]}
    )
    tank_of(hass, entry).async_alert("Title", "Body")
    await hass.async_block_till_done()

    assert legacy[0].data == {"title": "Title", "message": "Body"}
    assert modern[0].data["entity_id"] == "notify.kitchen_display"
    assert modern[0].data["message"] == "Body"
    # the missing target is logged and skipped, nothing raised


async def test_water_change_safety_restart_alerts(
    hass: HomeAssistant, setup_tank, devices, freezer
):
    alerts = async_mock_service(hass, "notify", "mobile_app_phone")
    await setup_tank({CONF_NOTIFY: [PHONE]})
    await press(hass, "button.reef_start_water_change")
    await advance(hass, freezer, hours=2, seconds=5)
    assert devices.state(RETURN) == "on"
    assert len(alerts) == 1
    assert "left paused" in alerts[0].data["message"]


async def test_no_targets_means_no_alert_calls(
    hass: HomeAssistant, setup_tank, devices, freezer
):
    alerts = async_mock_service(hass, "notify", "mobile_app_phone")
    await setup_tank()
    await press(hass, "button.reef_start_water_change")
    await advance(hass, freezer, hours=2, seconds=5)
    assert alerts == []


# --- Scheduled feeds -------------------------------------------------------

SCHEDULE = "text.reef_feed_schedule"
SWITCH = "switch.reef_scheduled_feeds"
FEED_STAGE = "sensor.reef_feed_stage"


async def _set_schedule(hass, value):
    await hass.services.async_call(
        "text", "set_value", {"entity_id": SCHEDULE, "value": value}, blocking=True
    )
    await hass.async_block_till_done()


def _slot(minutes_from_now: int) -> str:
    return (dt_util.now() + timedelta(minutes=minutes_from_now)).strftime("%H:%M")


async def test_schedule_starts_a_feed_at_the_set_time(
    hass: HomeAssistant, setup_tank, devices, freezer
):
    freezer.move_to("2026-12-26 20:00:00+00:00")
    await setup_tank()
    assert hass.states.get(SCHEDULE).state == ""
    assert hass.states.get(SWITCH).state == "on"
    assert "next_scheduled_feed" not in hass.states.get(FEED_STAGE).attributes

    slot = _slot(30)
    await _set_schedule(hass, slot)
    attrs = hass.states.get(FEED_STAGE).attributes
    assert attrs["schedule"] == [slot]
    assert attrs["next_scheduled_feed"] is not None

    await advance(hass, freezer, minutes=29)
    assert hass.states.get(FEED_STAGE).state == "idle"
    await advance(hass, freezer, minutes=2)
    assert hass.states.get(FEED_STAGE).state == "feeding"
    assert devices.state(WAVE_1) == "off"


async def test_schedule_normalizes_and_rejects_bad_times(
    hass: HomeAssistant, setup_tank
):
    await setup_tank()
    await _set_schedule(hass, "18:30,8:00, 08:00")
    assert hass.states.get(SCHEDULE).state == "08:00, 18:30"

    with pytest.raises(HomeAssistantError, match="not a time"):
        await _set_schedule(hass, "8am")
    assert hass.states.get(SCHEDULE).state == "08:00, 18:30"  # unchanged

    await _set_schedule(hass, "")
    assert "schedule" not in hass.states.get(FEED_STAGE).attributes


async def test_schedule_skips_while_a_water_change_is_running(
    hass: HomeAssistant, setup_tank, devices, freezer
):
    freezer.move_to("2026-12-26 20:00:00+00:00")
    await setup_tank()
    await _set_schedule(hass, _slot(10))
    await press(hass, "button.reef_start_water_change")
    await advance(hass, freezer, minutes=11)
    assert hass.states.get(FEED_STAGE).state == "idle"
    assert hass.states.get("sensor.reef_water_change_stage").state == "paused"


async def test_schedule_switch_pauses_without_losing_times(
    hass: HomeAssistant, setup_tank, devices, freezer
):
    freezer.move_to("2026-12-26 20:00:00+00:00")
    await setup_tank()
    slot = _slot(10)
    await _set_schedule(hass, slot)
    await hass.services.async_call(
        "switch", "turn_off", {"entity_id": SWITCH}, blocking=True
    )
    await hass.async_block_till_done()
    assert hass.states.get(FEED_STAGE).attributes["next_scheduled_feed"] is None

    await advance(hass, freezer, minutes=11)
    assert hass.states.get(FEED_STAGE).state == "idle"
    assert hass.states.get(SCHEDULE).state == slot

    await hass.services.async_call(
        "switch", "turn_on", {"entity_id": SWITCH}, blocking=True
    )
    await advance(hass, freezer, hours=24)
    assert hass.states.get(FEED_STAGE).state == "feeding"


async def test_schedule_and_switch_survive_a_restart(
    hass: HomeAssistant, setup_tank, devices, freezer
):
    freezer.move_to("2026-12-26 20:00:00+00:00")
    slot = _slot(10)
    mock_restore_cache(hass, [State(SCHEDULE, slot), State(SWITCH, "off")])
    entry = await setup_tank()
    schedule = tank_of(hass, entry).schedule
    assert hass.states.get(SCHEDULE).state == slot
    assert hass.states.get(SWITCH).state == "off"
    assert schedule.enabled is False
    assert len(schedule.times) == 1
    await advance(hass, freezer, minutes=11)
    assert hass.states.get(FEED_STAGE).state == "idle"
