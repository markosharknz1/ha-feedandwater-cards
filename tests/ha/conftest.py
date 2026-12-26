"""Fixtures that load the real integration into a Home Assistant instance.

The tank's hardware is faked at the service layer: ``homeassistant.turn_on``
/ ``turn_off`` (what the integration calls) are replaced with handlers that
flip plain states, so tests can make a device dead, drop it off the
network, or flip it "by hand" — the three situations the watchdog exists
for — without any real switch platform.
"""
from __future__ import annotations

import asyncio
import sys
from datetime import timedelta
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest
from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.helpers.entity_component import DATA_INSTANCES
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_fire_time_changed,
)

from custom_components.feedandwater.const import (
    CONF_PUMP_SPEED_CONTROLS,
    CONF_RETURN_PUMPS,
    CONF_SKIMMERS,
    CONF_SLUG,
    CONF_WAVEMAKERS,
    DOMAIN,
)

if sys.platform.startswith("win"):
    asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())

    # The event loop builds its wake-up pipe from loopback sockets, and the
    # Home Assistant test plugin blocks every socket, so on Windows the loop
    # cannot even start. Nothing here talks to the network.
    import pytest_socket

    pytest_socket.disable_socket = lambda *args, **kwargs: None

pytest_plugins = ["pytest_homeassistant_custom_component"]

WAVE_1 = "switch.wave_1"
WAVE_2 = "fan.wave_2"
SKIMMER = "switch.skimmer"
RETURN = "switch.return_pump"
RETURN_SPEED = "number.return_speed"
HEATER_1 = "switch.heater_1"
HEATER_2 = "switch.heater_2"
ATO = "switch.ato"
CABINET = "light.cabinet"
TEMP = "sensor.tank_temp"

BASE_OPTIONS = {
    CONF_WAVEMAKERS: [WAVE_1, WAVE_2],
    CONF_SKIMMERS: [SKIMMER],
    CONF_RETURN_PUMPS: [RETURN],
    CONF_PUMP_SPEED_CONTROLS: [RETURN_SPEED],
}


@pytest.fixture(autouse=True)
def _enable(enable_custom_integrations):
    yield


@pytest.fixture(autouse=True)
def _no_frontend(hass: HomeAssistant):
    """The integration depends on http + frontend only to serve its card.
    Mark them as already set up and stub the card registration, so a test
    instance doesn't need a web server."""
    hass.config.components.add("http")
    hass.config.components.add("frontend")
    with patch(
        "custom_components.feedandwater.async_register_card", AsyncMock()
    ):
        yield


class Devices:
    """The fake hardware layer."""

    def __init__(self, hass: HomeAssistant) -> None:
        self.hass = hass
        self.dead: set[str] = set()
        self.calls: list[tuple[str, str]] = []

        self.fake_numbers: set[str] = set()

        hass.services.async_register("homeassistant", "turn_on", self._turn)
        hass.services.async_register("homeassistant", "turn_off", self._turn)
        hass.services.async_register("homeassistant", "update_entity", self._noop)
        hass.services.async_register("fan", "set_percentage", self._set_pct)
        self.install_number_service()

    def install_number_service(self) -> None:
        """(Re)claim number.set_value. Setting up the integration loads HA's
        real number component, whose service only knows real entities — so
        this runs again after every entry setup and forwards the tank's own
        number entities to their real setter."""
        self.hass.services.async_register("number", "set_value", self._set_value)

    @staticmethod
    def _ids(call: ServiceCall) -> list[str]:
        ids = call.data["entity_id"]
        return [ids] if isinstance(ids, str) else list(ids)

    async def _noop(self, call: ServiceCall) -> None:
        return

    async def _turn(self, call: ServiceCall) -> None:
        state = "on" if call.service == "turn_on" else "off"
        for entity_id in self._ids(call):
            self.calls.append((call.service, entity_id))
            current = self.hass.states.get(entity_id)
            if entity_id in self.dead or current is None:
                continue
            if current.state == "unavailable":
                continue
            self.hass.states.async_set(
                entity_id, state, current.attributes, context=call.context
            )

    async def _set_value(self, call: ServiceCall) -> None:
        for entity_id in self._ids(call):
            if entity_id not in self.fake_numbers:
                component = self.hass.data[DATA_INSTANCES]["number"]
                await component.get_entity(entity_id).async_set_native_value(
                    float(call.data["value"])
                )
                continue
            self.calls.append(("set_value", entity_id))
            self.hass.states.async_set(
                entity_id, str(float(call.data["value"])), context=call.context
            )

    async def _set_pct(self, call: ServiceCall) -> None:
        for entity_id in self._ids(call):
            pct = int(call.data["percentage"])
            self.calls.append(("set_percentage", entity_id))
            self.hass.states.async_set(
                entity_id,
                "on" if pct > 0 else "off",
                {"percentage": pct},
                context=call.context,
            )

    def add(self, entity_id: str, state: str = "on", **attrs: Any) -> None:
        self.hass.states.async_set(entity_id, state, attrs)

    def manual(self, entity_id: str, state: str) -> None:
        """Someone flips the device outside the integration."""
        current = self.hass.states.get(entity_id)
        self.hass.states.async_set(
            entity_id, state, current.attributes if current else {}
        )

    def drop(self, entity_id: str) -> None:
        self.manual(entity_id, "unavailable")

    def state(self, entity_id: str) -> str | None:
        current = self.hass.states.get(entity_id)
        return current.state if current else None

    def commands_for(self, entity_id: str) -> list[str]:
        return [service for service, eid in self.calls if eid == entity_id]


@pytest.fixture
def devices(hass: HomeAssistant) -> Devices:
    dev = Devices(hass)
    for entity_id in (WAVE_1, SKIMMER, RETURN, HEATER_1, ATO):
        dev.add(entity_id, "on")
    dev.add(WAVE_2, "on", percentage=60)
    dev.add(HEATER_2, "off")
    dev.add(CABINET, "off")
    dev.add(RETURN_SPEED, "80.0")
    dev.fake_numbers.add(RETURN_SPEED)
    dev.add(TEMP, "25.5", unit_of_measurement="°C")
    return dev


@pytest.fixture
async def setup_tank(hass: HomeAssistant, devices: Devices):
    """Factory: create + set up a tank entry; entries unload at teardown
    (which also proves every timer is cancelled on unload)."""
    entries: list[MockConfigEntry] = []

    async def _make(options: dict | None = None, slug: str = "reef", **kwargs):
        entry = MockConfigEntry(
            domain=DOMAIN,
            title=kwargs.pop("title", "Reef"),
            unique_id=slug,
            data={CONF_SLUG: slug, **kwargs.pop("data", {})},
            options={**BASE_OPTIONS, **(options or {})},
        )
        entry.add_to_hass(hass)
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        devices.install_number_service()
        entries.append(entry)
        return entry

    yield _make

    for entry in entries:
        if entry.state.value == "loaded":
            await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


def tank_of(hass: HomeAssistant, entry: MockConfigEntry):
    return hass.data[DOMAIN][entry.entry_id]


async def press(hass: HomeAssistant, entity_id: str) -> None:
    await hass.services.async_call(
        "button", "press", {"entity_id": entity_id}, blocking=True
    )
    await hass.async_block_till_done()


async def advance(hass: HomeAssistant, freezer, **delta) -> None:
    """Move the clock forward and let every due timer run."""
    freezer.tick(timedelta(**delta))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
