"""The watchdog, manual overrides, the cabinet light and restart recovery."""
from __future__ import annotations

from datetime import timedelta

from homeassistant.core import HomeAssistant, State
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import (
    async_mock_service,
    mock_restore_cache,
)

from custom_components.feedandwater.const import (
    CONF_CABINET_LIGHTS,
    CONF_HEATERS_FEED,
    CONF_HEATERS_WATER_CHANGE,
    CONF_NOTIFY,
)

from conftest import (
    CABINET,
    HEATER_1,
    RETURN_SPEED,
    SKIMMER,
    WAVE_1,
    advance,
    press,
    tank_of,
)

PHONE = "notify.mobile_app_phone"


async def _sweep(hass, freezer):
    await advance(hass, freezer, minutes=2, seconds=1)


async def test_dead_device_is_retried_flagged_and_alerted_once(
    hass: HomeAssistant, setup_tank, devices, freezer
):
    """A skimmer that ignores its turn-on is re-sent every sweep, shows as
    a problem, pushes exactly one alert, and clears itself on recovery."""
    alerts = async_mock_service(hass, "notify", "mobile_app_phone")
    entry = await setup_tank({CONF_NOTIFY: [PHONE]})
    tank = tank_of(hass, entry)

    await press(hass, "button.reef_start_feed")
    await press(hass, "button.reef_stop_feed")
    devices.dead.add(SKIMMER)
    await advance(hass, freezer, minutes=10, seconds=5)  # skimmer buffer ends
    assert devices.state(SKIMMER) == "off"
    assert devices.commands_for(SKIMMER)[-1] == "turn_on"

    sent = len(devices.commands_for(SKIMMER))
    await _sweep(hass, freezer)
    await _sweep(hass, freezer)
    assert len(devices.commands_for(SKIMMER)) > sent  # re-sent
    assert SKIMMER in tank.unresponsive
    assert hass.states.get("sensor.reef_problems").state != "0"
    assert len(alerts) == 1
    assert "should be on" in alerts[0].data["message"]

    await _sweep(hass, freezer)
    assert len(alerts) == 1  # one alert per episode, not per sweep

    devices.dead.clear()
    await _sweep(hass, freezer)  # the retry lands
    await _sweep(hass, freezer)  # and is seen to have worked
    assert devices.state(SKIMMER) == "on"
    assert SKIMMER not in tank.unresponsive


async def test_manual_override_releases_the_claim(
    hass: HomeAssistant, setup_tank, devices, freezer
):
    """A held-off heater switched on by hand stays on — the watchdog must
    not fight the user (hacs/default review, round 2)."""
    await setup_tank({CONF_HEATERS_WATER_CHANGE: [HEATER_1]})
    await press(hass, "button.reef_start_water_change")
    assert devices.state(HEATER_1) == "off"

    devices.manual(HEATER_1, "on")
    await hass.async_block_till_done()
    sent = devices.commands_for(HEATER_1)
    await _sweep(hass, freezer)
    await _sweep(hass, freezer)
    assert devices.state(HEATER_1) == "on"
    assert devices.commands_for(HEATER_1) == sent  # nothing re-asserted


async def test_dropout_keeps_the_claim(
    hass: HomeAssistant, setup_tank, devices, freezer
):
    """A device that drops off the network and comes back in the wrong
    state is put right — a dropout is not a manual override."""
    await setup_tank()
    await press(hass, "button.reef_start_water_change")
    await press(hass, "button.reef_resume_water_change")
    await advance(hass, freezer, minutes=5, seconds=5)
    assert devices.state(WAVE_1) == "on"

    devices.drop(WAVE_1)
    await hass.async_block_till_done()
    devices.manual(WAVE_1, "off")  # plug rebooted into "off"
    await hass.async_block_till_done()
    await _sweep(hass, freezer)
    assert devices.state(WAVE_1) == "on"
    dropouts = hass.states.get("sensor.reef_dropouts")
    assert dropouts.attributes["devices"][WAVE_1]["count"] == 1


async def test_cabinet_light_on_for_the_job_then_lingers(
    hass: HomeAssistant, setup_tank, devices, freezer
):
    await setup_tank({CONF_CABINET_LIGHTS: [CABINET]})
    assert hass.states.get("number.reef_cabinet_light_linger") is not None

    await press(hass, "button.reef_start_water_change")
    assert devices.state(CABINET) == "on"
    await press(hass, "button.reef_resume_water_change")
    assert devices.state(CABINET) == "on"  # 15-min linger by default

    await advance(hass, freezer, minutes=14)
    assert devices.state(CABINET) == "on"
    await advance(hass, freezer, minutes=2)
    assert devices.state(CABINET) == "off"


async def test_cabinet_light_switched_off_by_hand_is_not_pulled_back(
    hass: HomeAssistant, setup_tank, devices, freezer
):
    await setup_tank({CONF_CABINET_LIGHTS: [CABINET]})
    await press(hass, "button.reef_start_water_change")
    devices.manual(CABINET, "off")
    await hass.async_block_till_done()
    await _sweep(hass, freezer)
    await _sweep(hass, freezer)
    assert devices.state(CABINET) == "off"


async def test_paused_water_change_survives_a_restart(
    hass: HomeAssistant, setup_tank, devices, freezer
):
    """State comes back from the stage sensor's restored attributes: still
    paused, nothing re-commanded, and Resume restores the held heater."""
    safety = dt_util.utcnow() + timedelta(hours=1)
    mock_restore_cache(
        hass,
        [
            State(
                "sensor.reef_water_change_stage",
                "paused",
                {"safety_at": safety.isoformat(), "held_off": [HEATER_1]},
            )
        ],
    )
    devices.manual(HEATER_1, "off")
    await setup_tank({CONF_HEATERS_WATER_CHANGE: [HEATER_1]})

    assert hass.states.get("sensor.reef_water_change_stage").state == "paused"
    assert devices.commands_for(HEATER_1) == []
    await press(hass, "button.reef_resume_water_change")
    assert devices.state(HEATER_1) == "on"


async def test_feed_overdue_at_restart_catches_up(
    hass: HomeAssistant, setup_tank, devices, freezer
):
    """HA was down past the wavemaker point: they (and the held heater)
    come straight back, and the skimmer keeps its remaining buffer."""
    now = dt_util.utcnow()
    mock_restore_cache(
        hass,
        [
            State(
                "sensor.reef_feed_stage",
                "feeding",
                {
                    "wavemakers_at": (now - timedelta(minutes=1)).isoformat(),
                    "skimmer_at": (now + timedelta(minutes=5)).isoformat(),
                    "saved_speeds": {RETURN_SPEED: 80.0},
                    "held_off": [HEATER_1],
                },
            )
        ],
    )
    for entity_id in (WAVE_1, SKIMMER, HEATER_1):
        devices.manual(entity_id, "off")
    devices.manual(RETURN_SPEED, "30.0")
    await setup_tank({CONF_HEATERS_FEED: [HEATER_1]})

    assert hass.states.get("sensor.reef_feed_stage").state == "settling"
    assert devices.state(WAVE_1) == "on"
    assert devices.state(HEATER_1) == "on"
    assert devices.state(SKIMMER) == "off"

    await advance(hass, freezer, minutes=5, seconds=5)
    assert devices.state(SKIMMER) == "on"
    assert float(devices.state(RETURN_SPEED)) == 80
    assert hass.states.get("sensor.reef_feed_stage").state == "idle"
