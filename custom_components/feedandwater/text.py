"""Text entities: the tracked-devices list the off-duration sensor reads
(comma-separated entity_ids, same UX as the YAML flavor's input_text
helper), and the scheduled-feed times ("08:00, 18:30")."""
from __future__ import annotations

from homeassistant.components.text import TextEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.restore_state import RestoreEntity

from .const import DOMAIN
from .controllers import TankData
from .entity import FeedAndWaterEntity
from .util import format_feed_times, parse_feed_times


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    tank: TankData = hass.data[DOMAIN][entry.entry_id]
    if tank.has_equipment:
        async_add_entities([TrackedDevicesText(tank), FeedScheduleText(tank)])


class TrackedDevicesText(FeedAndWaterEntity, RestoreEntity, TextEntity):
    _attr_icon = "mdi:format-list-bulleted"
    _attr_native_max = 255

    def __init__(self, tank: TankData) -> None:
        super().__init__(tank, "text", "tracked_devices")
        self._attr_native_value = ""

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        last = await self.async_get_last_state()
        if last is not None and last.state not in ("unknown", "unavailable"):
            self._attr_native_value = last.state
        self.tank.tracked_devices = self._attr_native_value or ""

    async def async_set_value(self, value: str) -> None:
        self._attr_native_value = value
        self.tank.tracked_devices = value
        self.async_write_ha_state()


class FeedScheduleText(FeedAndWaterEntity, RestoreEntity, TextEntity):
    """Daily feed times as 24-hour local times, e.g. "08:00, 18:30". Empty
    means no schedule. Stored normalized (sorted, zero-padded)."""

    _attr_icon = "mdi:clock-outline"
    _attr_native_max = 120

    def __init__(self, tank: TankData) -> None:
        super().__init__(tank, "text", "feed_schedule")
        self._attr_native_value = ""

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        last = await self.async_get_last_state()
        if last is not None and last.state not in ("unknown", "unavailable"):
            try:
                times = parse_feed_times(last.state)
            except ValueError:
                times = []
            self._attr_native_value = format_feed_times(times)
            if self.tank.schedule:
                self.tank.schedule.async_set_times(times)

    async def async_set_value(self, value: str) -> None:
        try:
            times = parse_feed_times(value)
        except ValueError as err:
            raise HomeAssistantError(
                f"'{err}' is not a time. Use 24-hour times separated by commas, "
                "for example 08:00, 18:30"
            ) from err
        self._attr_native_value = format_feed_times(times)
        if self.tank.schedule:
            self.tank.schedule.async_set_times(times)
        self.async_write_ha_state()
