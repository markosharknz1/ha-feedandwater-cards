"""Feed mode and water-change sequencing against a real HA core."""
from __future__ import annotations

from homeassistant.core import HomeAssistant

from custom_components.feedandwater.const import (
    CONF_ATOS_FEED,
    CONF_ATOS_WATER_CHANGE,
    CONF_HEATERS_FEED,
    CONF_HEATERS_WATER_CHANGE,
    CONF_PUMP_SPEED_CONTROLS,
)

from conftest import (
    ATO,
    HEATER_1,
    HEATER_2,
    RETURN,
    RETURN_SPEED,
    SKIMMER,
    WAVE_1,
    WAVE_2,
    advance,
    press,
)

FEED_STAGE = "sensor.reef_feed_stage"
WC_STAGE = "sensor.reef_water_change_stage"


async def test_entities_created(hass: HomeAssistant, setup_tank):
    await setup_tank()
    for entity_id in (
        "button.reef_start_feed",
        "button.reef_stop_feed",
        "button.reef_start_water_change",
        "button.reef_resume_water_change",
        "number.reef_feed_duration",
        FEED_STAGE,
        WC_STAGE,
    ):
        assert hass.states.get(entity_id) is not None, entity_id
    # Defaults: 20 min feed, pump slows to 30 %
    assert float(hass.states.get("number.reef_feed_duration").state) == 20
    assert hass.states.get(FEED_STAGE).state == "idle"


async def test_feed_full_cycle(hass: HomeAssistant, setup_tank, devices, freezer):
    """Wavemakers + skimmer off and the pump slowed for the feed; wavemakers
    back at T+20, skimmer and pump speed back after the 10-min buffer."""
    await setup_tank()
    await press(hass, "button.reef_start_feed")

    assert hass.states.get(FEED_STAGE).state == "feeding"
    assert devices.state(WAVE_1) == "off"
    assert devices.state(WAVE_2) == "off"
    assert devices.state(SKIMMER) == "off"
    assert devices.state(RETURN) == "on"  # return pump keeps running
    assert float(devices.state(RETURN_SPEED)) == 30

    await advance(hass, freezer, minutes=19)
    assert devices.state(WAVE_1) == "off"

    await advance(hass, freezer, minutes=2)
    assert hass.states.get(FEED_STAGE).state == "settling"
    assert devices.state(WAVE_1) == "on"
    assert devices.state(WAVE_2) == "on"
    assert devices.state(SKIMMER) == "off"  # still in its buffer

    await advance(hass, freezer, minutes=10)
    assert hass.states.get(FEED_STAGE).state == "idle"
    assert devices.state(SKIMMER) == "on"
    assert float(devices.state(RETURN_SPEED)) == 80


async def test_feed_cancel_retimes_skimmer(
    hass: HomeAssistant, setup_tank, devices, freezer
):
    """Stop Feeding restores wavemakers + speed now; the skimmer still waits
    a full buffer counted from the cancel, never straight back on."""
    await setup_tank()
    await press(hass, "button.reef_start_feed")
    await advance(hass, freezer, minutes=3)
    await press(hass, "button.reef_stop_feed")

    assert hass.states.get(FEED_STAGE).state == "settling"
    assert devices.state(WAVE_1) == "on"
    assert float(devices.state(RETURN_SPEED)) == 80
    assert devices.state(SKIMMER) == "off"

    await advance(hass, freezer, minutes=9)
    assert devices.state(SKIMMER) == "off"
    await advance(hass, freezer, minutes=2)
    assert devices.state(SKIMMER) == "on"
    assert hass.states.get(FEED_STAGE).state == "idle"


async def test_feed_single_speed_pump(hass: HomeAssistant, setup_tank, devices, freezer):
    """A plain switch as the speed control has no 'slower' — feed mode turns
    it off and brings its prior state back afterwards."""
    await setup_tank({CONF_PUMP_SPEED_CONTROLS: [RETURN]})
    await press(hass, "button.reef_start_feed")
    assert devices.state(RETURN) == "off"
    await press(hass, "button.reef_stop_feed")
    assert devices.state(RETURN) == "on"


async def test_water_change_staged_restart(
    hass: HomeAssistant, setup_tank, devices, freezer
):
    await setup_tank()
    await press(hass, "button.reef_start_water_change")
    assert hass.states.get(WC_STAGE).state == "paused"
    for entity_id in (RETURN, WAVE_1, WAVE_2, SKIMMER):
        assert devices.state(entity_id) == "off", entity_id

    await press(hass, "button.reef_resume_water_change")
    assert hass.states.get(WC_STAGE).state == "restarting_wavemakers"
    assert devices.state(RETURN) == "on"
    assert devices.state(WAVE_1) == "off"

    await advance(hass, freezer, minutes=5, seconds=5)
    assert hass.states.get(WC_STAGE).state == "restarting_skimmer"
    assert devices.state(WAVE_1) == "on"
    assert devices.state(SKIMMER) == "off"

    await advance(hass, freezer, minutes=10)
    assert hass.states.get(WC_STAGE).state == "idle"
    assert devices.state(SKIMMER) == "on"


async def test_water_change_safety_timeout(
    hass: HomeAssistant, setup_tank, devices, freezer
):
    """A pause left on for two hours restarts by itself."""
    await setup_tank()
    await press(hass, "button.reef_start_water_change")
    await advance(hass, freezer, hours=2, seconds=5)
    assert hass.states.get(WC_STAGE).state == "restarting_wavemakers"
    assert devices.state(RETURN) == "on"


async def test_heaters_and_ato_held_for_water_change(
    hass: HomeAssistant, setup_tank, devices, freezer
):
    """Running heaters/ATO go off for the pause and come back with the
    return pump; a heater that was already off stays off."""
    await setup_tank(
        {
            CONF_HEATERS_WATER_CHANGE: [HEATER_1, HEATER_2],
            CONF_ATOS_WATER_CHANGE: [ATO],
        }
    )
    await press(hass, "button.reef_start_water_change")
    assert devices.state(HEATER_1) == "off"
    assert devices.state(ATO) == "off"
    held = hass.states.get(WC_STAGE).attributes["held_off"]
    assert held == [HEATER_1, ATO]  # HEATER_2 was off already — not held

    await press(hass, "button.reef_resume_water_change")
    assert devices.state(HEATER_1) == "on"
    assert devices.state(ATO) == "on"
    assert devices.state(HEATER_2) == "off"
    assert hass.states.get(WC_STAGE).attributes["held_off"] == []


async def test_feed_and_water_roles_are_separate(
    hass: HomeAssistant, setup_tank, devices, freezer
):
    """A device wired only for water changes is untouched by a feed."""
    await setup_tank(
        {CONF_HEATERS_FEED: [HEATER_1], CONF_ATOS_WATER_CHANGE: [ATO]}
    )
    await press(hass, "button.reef_start_feed")
    assert devices.state(HEATER_1) == "off"
    assert devices.state(ATO) == "on"
    await press(hass, "button.reef_stop_feed")
    assert devices.state(HEATER_1) == "on"


async def test_unavailable_heater_is_restored_on(
    hass: HomeAssistant, setup_tank, devices, freezer
):
    """Fail-safe: a heater that is offline when the pause starts is still
    commanded back on afterwards."""
    await setup_tank({CONF_ATOS_FEED: [], CONF_HEATERS_WATER_CHANGE: [HEATER_1]})
    devices.drop(HEATER_1)
    await hass.async_block_till_done()
    await press(hass, "button.reef_start_water_change")
    assert hass.states.get(WC_STAGE).attributes["held_off"] == [HEATER_1]
    await press(hass, "button.reef_resume_water_change")
    assert devices.commands_for(HEATER_1)[-1] == "turn_on"
