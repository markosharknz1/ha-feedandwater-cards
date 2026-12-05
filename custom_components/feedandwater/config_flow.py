"""Config flow for Reef Feed & Water: one entry per tank.

Step 1 asks for the tank name + slug (the entity_id prefix — same rule as
generate_tank.py in the YAML flavor). Step 2 picks the hardware entities.
Hardware picks land in entry.options so the OptionsFlow can rewire them
later (e.g. demo entities -> real pumps) without recreating the entry.
"""
from __future__ import annotations

from typing import Any

import voluptuous as vol

from homeassistant.config_entries import (
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlow,
)
from homeassistant.core import callback
from homeassistant.helpers import selector

from .const import (
    CONF_ATOS_FEED,
    CONF_ATOS_WATER_CHANGE,
    CONF_CABINET_LIGHTS,
    CONF_HEATERS_FEED,
    CONF_HEATERS_WATER_CHANGE,
    CONF_KIND,
    CONF_LIGHTS,
    CONF_MAINT_ACTIONS,
    CONF_MAINT_INTERVAL,
    CONF_TANK_VOLUME,
    CONF_MAINT_STATUS,
    CONF_POWER_SENSOR,
    CONF_PUMP_SPEED_CONTROLS,
    CONF_RETURN_PUMPS,
    CONF_SKIMMERS,
    CONF_SLUG,
    CONF_SPEED_DISPLAYS,
    CONF_EQUIPMENT,
    CONF_NIGHT_CHANNELS,
    CONF_NIGHT_DIM_CHANNELS,
    CONF_NIGHT_MODE_OPTION,
    CONF_NIGHT_MODE_SELECTS,
    CONF_WAVEMAKERS,
    DOMAIN,
    KIND_MAINTENANCE,
)
from .util import slugify_name, valid_slug

ON_OFF_SELECTOR = selector.EntitySelector(
    selector.EntitySelectorConfig(domain=["switch", "fan"], multiple=True)
)
# Speed controls accept either a number entity (a raw set-point, e.g. a
# separate Flow control) or a fan entity (pumps whose integration merges
# power+speed into one fan — the fan's percentage is used).
SPEED_SELECTOR = selector.EntitySelector(
    selector.EntitySelectorConfig(domain=["number", "fan", "switch"], multiple=True)
)
# The Speed card additionally takes plain switches (e.g. a pump on a Tapo
# plug) — no speed to read, but the per-pump Off button + timer still work.
SPEED_CARD_SELECTOR = selector.EntitySelector(
    selector.EntitySelectorConfig(domain=["number", "fan", "switch"], multiple=True)
)
# Equipment status card: anything worth watching — switchable gear gets
# On/Off buttons, sensors show their reading, everything shows availability.
EQUIPMENT_SELECTOR = selector.EntitySelector(
    selector.EntitySelectorConfig(
        domain=["switch", "fan", "light", "binary_sensor", "sensor", "number"],
        multiple=True,
    )
)
# Night Feed switch: percentage-controllable channels — a number entity
# (a light's per-channel slider) or a light entity (brightness).
NIGHT_CHANNEL_SELECTOR = selector.EntitySelector(
    selector.EntitySelectorConfig(domain=["number", "light", "switch"], multiple=True)
)
NIGHT_MODE_SELECTOR = selector.EntitySelector(
    selector.EntitySelectorConfig(domain=["select", "input_select"], multiple=True)
)
POWER_SELECTOR = selector.EntitySelector(
    selector.EntitySelectorConfig(domain="binary_sensor")
)
LIGHTS_SELECTOR = selector.EntitySelector(
    selector.EntitySelectorConfig(domain=["switch", "light", "fan"], multiple=True)
)
MAINT_ACTION_SELECTOR = selector.EntitySelector(
    selector.EntitySelectorConfig(domain=["button", "switch", "script"], multiple=True)
)
MAINT_STATUS_SELECTOR = selector.EntitySelector(
    selector.EntitySelectorConfig(domain=["binary_sensor", "sensor"])
)
MAINT_INTERVAL_SELECTOR = selector.NumberSelector(
    selector.NumberSelectorConfig(
        min=0, max=365, step=1, unit_of_measurement="days",
        mode=selector.NumberSelectorMode.BOX,
    )
)
TANK_VOLUME_SELECTOR = selector.NumberSelector(
    selector.NumberSelectorConfig(
        min=0, max=10000, step=1, unit_of_measurement="L",
        mode=selector.NumberSelectorMode.BOX,
    )
)


def _maintenance_options(user_input: dict) -> dict:
    """The options dict shared by the create steps and the options flow."""
    options: dict = {CONF_MAINT_ACTIONS: user_input.get(CONF_MAINT_ACTIONS, [])}
    if user_input.get(CONF_MAINT_STATUS):
        options[CONF_MAINT_STATUS] = user_input[CONF_MAINT_STATUS]
    options[CONF_MAINT_INTERVAL] = int(user_input.get(CONF_MAINT_INTERVAL) or 0)
    return options


def _maintenance_schema(current: dict, action_sel=None, status_sel=None) -> vol.Schema:
    schema: dict = {
        vol.Optional(
            CONF_MAINT_ACTIONS, default=current.get(CONF_MAINT_ACTIONS, [])
        ): action_sel or MAINT_ACTION_SELECTOR,
    }
    status_current = current.get(CONF_MAINT_STATUS)
    if status_current:
        schema[vol.Optional(CONF_MAINT_STATUS, default=status_current)] = (
            status_sel or MAINT_STATUS_SELECTOR
        )
    else:
        schema[vol.Optional(CONF_MAINT_STATUS)] = status_sel or MAINT_STATUS_SELECTOR
    schema[
        vol.Optional(CONF_MAINT_INTERVAL, default=current.get(CONF_MAINT_INTERVAL, 0))
    ] = MAINT_INTERVAL_SELECTOR
    return vol.Schema(schema)

# RedSea-targeted variants: same shapes, but the pickers only offer
# entities from the ReefBeat integration (domain "redsea",
# Elwinmage/ha-reefbeat-component) — for the dedicated ReefMat/ATO flows.
REDSEA_ACTION_SELECTOR = selector.EntitySelector(
    selector.EntitySelectorConfig(
        multiple=True,
        filter=selector.EntityFilterSelectorConfig(
            integration="redsea", domain=["button", "switch", "number"]
        ),
    )
)
REDSEA_STATUS_SELECTOR = selector.EntitySelector(
    selector.EntitySelectorConfig(
        filter=selector.EntityFilterSelectorConfig(
            integration="redsea", domain=["binary_sensor", "sensor"]
        )
    )
)


def _hardware_schema(current: dict[str, Any]) -> vol.Schema:
    """Hardware pickers, pre-filled with current values when re-shown by
    the OptionsFlow."""
    # All equipment is optional: a "tank" can be as small as a single light
    # on a plug (lights-only entry) — features whose hardware is absent
    # simply don't create their entities.
    schema: dict[Any, Any] = {
        vol.Optional(
            CONF_WAVEMAKERS, default=current.get(CONF_WAVEMAKERS, [])
        ): ON_OFF_SELECTOR,
        vol.Optional(
            CONF_SKIMMERS, default=current.get(CONF_SKIMMERS, [])
        ): ON_OFF_SELECTOR,
        vol.Optional(
            CONF_RETURN_PUMPS, default=current.get(CONF_RETURN_PUMPS, [])
        ): ON_OFF_SELECTOR,
        vol.Optional(
            CONF_PUMP_SPEED_CONTROLS,
            default=current.get(CONF_PUMP_SPEED_CONTROLS, []),
        ): SPEED_SELECTOR,
        vol.Optional(
            CONF_HEATERS_WATER_CHANGE,
            default=current.get(CONF_HEATERS_WATER_CHANGE, []),
        ): ON_OFF_SELECTOR,
        vol.Optional(
            CONF_HEATERS_FEED, default=current.get(CONF_HEATERS_FEED, [])
        ): ON_OFF_SELECTOR,
        vol.Optional(
            CONF_ATOS_WATER_CHANGE,
            default=current.get(CONF_ATOS_WATER_CHANGE, []),
        ): ON_OFF_SELECTOR,
        vol.Optional(
            CONF_ATOS_FEED, default=current.get(CONF_ATOS_FEED, [])
        ): ON_OFF_SELECTOR,
        vol.Optional(
            CONF_LIGHTS, default=current.get(CONF_LIGHTS, [])
        ): LIGHTS_SELECTOR,
        vol.Optional(
            CONF_CABINET_LIGHTS, default=current.get(CONF_CABINET_LIGHTS, [])
        ): LIGHTS_SELECTOR,
        vol.Optional(
            CONF_SPEED_DISPLAYS, default=current.get(CONF_SPEED_DISPLAYS, [])
        ): SPEED_CARD_SELECTOR,
        vol.Optional(
            CONF_EQUIPMENT, default=current.get(CONF_EQUIPMENT, [])
        ): EQUIPMENT_SELECTOR,
    }
    power_current = current.get(CONF_POWER_SENSOR)
    if power_current:
        schema[vol.Optional(CONF_POWER_SENSOR, default=power_current)] = POWER_SELECTOR
    else:
        schema[vol.Optional(CONF_POWER_SENSOR)] = POWER_SELECTOR
    schema[
        vol.Optional(CONF_TANK_VOLUME, default=current.get(CONF_TANK_VOLUME, 0))
    ] = TANK_VOLUME_SELECTOR
    return vol.Schema(schema)


def _night_options_schema(current: dict[str, Any]) -> vol.Schema:
    """Night Feed pickers for the OptionsFlow, pre-filled with current values.

    A Night Feed is its own entry, so Configure must re-show the night fields
    (not the tank hardware pickers) - otherwise reconfiguring would wipe the
    night channels."""
    return vol.Schema(
        {
            vol.Required(
                CONF_NIGHT_CHANNELS, default=current.get(CONF_NIGHT_CHANNELS, [])
            ): NIGHT_CHANNEL_SELECTOR,
            vol.Optional(
                CONF_NIGHT_DIM_CHANNELS, default=current.get(CONF_NIGHT_DIM_CHANNELS, [])
            ): NIGHT_CHANNEL_SELECTOR,
            vol.Optional(
                CONF_NIGHT_MODE_SELECTS, default=current.get(CONF_NIGHT_MODE_SELECTS, [])
            ): NIGHT_MODE_SELECTOR,
            vol.Optional(
                CONF_NIGHT_MODE_OPTION, default=current.get(CONF_NIGHT_MODE_OPTION, "")
            ): str,
        }
    )


class FeedAndWaterConfigFlow(ConfigFlow, domain=DOMAIN):
    """Menu flow: a full tank (identity -> hardware), or a standalone
    light timer (one small form) — the latter repeatable for as many
    light circuits as wanted."""

    VERSION = 1

    def __init__(self) -> None:
        self._name: str | None = None
        self._slug: str | None = None

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        return self.async_show_menu(
            step_id="user",
            menu_options=[
                "tank",
                "light",
                "night",
                "speeds",
                "equipment",
                "maintenance",
                "redsea",
            ],
        )

    async def async_step_redsea(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        return self.async_show_menu(
            step_id="redsea", menu_options=["redsea_mat", "redsea_ato"]
        )

    def _resolve_identity(
        self, user_input: dict[str, Any], errors: dict[str, str]
    ) -> str | None:
        """Validate name+optional slug; returns the slug or records an error."""
        name = user_input["name"].strip()
        slug = (user_input.get(CONF_SLUG) or "").strip().lower()
        if not slug:
            slug = slugify_name(name)
        if not valid_slug(slug):
            errors[CONF_SLUG] = "invalid_slug"
            return None
        self._name = name
        return slug

    async def async_step_tank(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            slug = self._resolve_identity(user_input, errors)
            if slug is not None:
                await self.async_set_unique_id(slug)
                self._abort_if_unique_id_configured()
                self._slug = slug
                return await self.async_step_hardware()

        return self.async_show_form(
            step_id="tank",
            data_schema=vol.Schema(
                {
                    vol.Required("name"): str,
                    vol.Optional(CONF_SLUG): str,
                }
            ),
            errors=errors,
        )

    async def async_step_light(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Standalone light timer: name + the light(s), done."""
        errors: dict[str, str] = {}
        if user_input is not None:
            slug = self._resolve_identity(user_input, errors)
            if slug is not None:
                await self.async_set_unique_id(slug)
                self._abort_if_unique_id_configured()
                return self.async_create_entry(
                    title=self._name or slug,
                    data={CONF_SLUG: slug},
                    options={CONF_LIGHTS: user_input[CONF_LIGHTS]},
                )

        return self.async_show_form(
            step_id="light",
            data_schema=vol.Schema(
                {
                    vol.Required("name"): str,
                    vol.Optional(CONF_SLUG): str,
                    vol.Required(CONF_LIGHTS): LIGHTS_SELECTOR,
                }
            ),
            errors=errors,
        )

    async def async_step_night(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Standalone Night Feed switch: a red-only (or any-channel)
        viewing light for after-dark feeding. Vendor-agnostic — works with
        any light whose channels are percentage-controllable."""
        errors: dict[str, str] = {}
        if user_input is not None:
            slug = self._resolve_identity(user_input, errors)
            if slug is not None:
                await self.async_set_unique_id(slug)
                self._abort_if_unique_id_configured()
                options: dict[str, Any] = {
                    CONF_NIGHT_CHANNELS: user_input[CONF_NIGHT_CHANNELS],
                    CONF_NIGHT_DIM_CHANNELS: user_input.get(
                        CONF_NIGHT_DIM_CHANNELS, []
                    ),
                    CONF_NIGHT_MODE_SELECTS: user_input.get(
                        CONF_NIGHT_MODE_SELECTS, []
                    ),
                }
                if user_input.get(CONF_NIGHT_MODE_OPTION):
                    options[CONF_NIGHT_MODE_OPTION] = user_input[
                        CONF_NIGHT_MODE_OPTION
                    ]
                return self.async_create_entry(
                    title=self._name or slug,
                    data={CONF_SLUG: slug},
                    options=options,
                )

        return self.async_show_form(
            step_id="night",
            data_schema=vol.Schema(
                {
                    vol.Required("name", default="Night Feed"): str,
                    vol.Optional(CONF_SLUG): str,
                    vol.Required(CONF_NIGHT_CHANNELS): NIGHT_CHANNEL_SELECTOR,
                    vol.Optional(
                        CONF_NIGHT_DIM_CHANNELS, default=[]
                    ): NIGHT_CHANNEL_SELECTOR,
                    vol.Optional(
                        CONF_NIGHT_MODE_SELECTS, default=[]
                    ): NIGHT_MODE_SELECTOR,
                    vol.Optional(CONF_NIGHT_MODE_OPTION): str,
                }
            ),
            errors=errors,
        )

    async def async_step_speeds(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Standalone Speed-card entry: name + the pumps to monitor, done.
        Same shape as a light timer — repeatable, and expandable into a
        full tank later via its Configure dialog."""
        errors: dict[str, str] = {}
        if user_input is not None:
            slug = self._resolve_identity(user_input, errors)
            if slug is not None:
                await self.async_set_unique_id(slug)
                self._abort_if_unique_id_configured()
                return self.async_create_entry(
                    title=self._name or slug,
                    data={CONF_SLUG: slug},
                    options={CONF_SPEED_DISPLAYS: user_input[CONF_SPEED_DISPLAYS]},
                )

        return self.async_show_form(
            step_id="speeds",
            data_schema=vol.Schema(
                {
                    vol.Required("name", default="Speeds"): str,
                    vol.Optional(CONF_SLUG): str,
                    vol.Required(CONF_SPEED_DISPLAYS): SPEED_CARD_SELECTOR,
                }
            ),
            errors=errors,
        )

    async def async_step_equipment(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Standalone Equipment status entry: name + the devices to watch."""
        errors: dict[str, str] = {}
        if user_input is not None:
            slug = self._resolve_identity(user_input, errors)
            if slug is not None:
                await self.async_set_unique_id(slug)
                self._abort_if_unique_id_configured()
                return self.async_create_entry(
                    title=self._name or slug,
                    data={CONF_SLUG: slug},
                    options={CONF_EQUIPMENT: user_input[CONF_EQUIPMENT]},
                )

        return self.async_show_form(
            step_id="equipment",
            data_schema=vol.Schema(
                {
                    vol.Required("name", default="Equipment"): str,
                    vol.Optional(CONF_SLUG): str,
                    vol.Required(CONF_EQUIPMENT): EQUIPMENT_SELECTOR,
                }
            ),
            errors=errors,
        )

    async def async_step_maintenance(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Repeatable maintenance task: fleece roll change, ATO reset, …"""
        errors: dict[str, str] = {}
        if user_input is not None:
            slug = self._resolve_identity(user_input, errors)
            if slug is not None:
                await self.async_set_unique_id(slug)
                self._abort_if_unique_id_configured()
                return self.async_create_entry(
                    title=self._name or slug,
                    data={CONF_SLUG: slug, CONF_KIND: KIND_MAINTENANCE},
                    options=_maintenance_options(user_input),
                )

        return self.async_show_form(
            step_id="maintenance",
            data_schema=vol.Schema(
                {
                    vol.Required("name"): str,
                    vol.Optional(CONF_SLUG): str,
                    vol.Optional(CONF_MAINT_ACTIONS, default=[]): MAINT_ACTION_SELECTOR,
                    vol.Optional(CONF_MAINT_STATUS): MAINT_STATUS_SELECTOR,
                    vol.Optional(CONF_MAINT_INTERVAL, default=0): MAINT_INTERVAL_SELECTOR,
                }
            ),
            errors=errors,
        )

    async def _async_step_redsea_task(
        self, step_id: str, default_name: str, user_input: dict[str, Any] | None
    ) -> ConfigFlowResult:
        """Shared RedSea-targeted maintenance form (ReefMat / ATO)."""
        errors: dict[str, str] = {}
        if user_input is not None:
            slug = self._resolve_identity(user_input, errors)
            if slug is not None:
                await self.async_set_unique_id(slug)
                self._abort_if_unique_id_configured()
                return self.async_create_entry(
                    title=self._name or slug,
                    data={CONF_SLUG: slug, CONF_KIND: KIND_MAINTENANCE},
                    options=_maintenance_options(user_input),
                )

        return self.async_show_form(
            step_id=step_id,
            data_schema=vol.Schema(
                {
                    vol.Required("name", default=default_name): str,
                    vol.Optional(CONF_SLUG): str,
                    vol.Optional(
                        CONF_MAINT_ACTIONS, default=[]
                    ): REDSEA_ACTION_SELECTOR,
                    vol.Optional(CONF_MAINT_STATUS): REDSEA_STATUS_SELECTOR,
                    vol.Optional(CONF_MAINT_INTERVAL, default=0): MAINT_INTERVAL_SELECTOR,
                }
            ),
            errors=errors,
        )

    async def async_step_redsea_mat(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        return await self._async_step_redsea_task(
            "redsea_mat", "Fleece Roll", user_input
        )

    async def async_step_redsea_ato(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        return await self._async_step_redsea_task(
            "redsea_ato", "ATO Reset", user_input
        )

    async def async_step_hardware(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        if user_input is not None:
            return self.async_create_entry(
                title=self._name or self._slug or "Tank",
                data={CONF_SLUG: self._slug},
                options=user_input,
            )
        return self.async_show_form(
            step_id="hardware", data_schema=_hardware_schema({})
        )

    @staticmethod
    @callback
    def async_get_options_flow(entry: ConfigEntry) -> "FeedAndWaterOptionsFlow":
        return FeedAndWaterOptionsFlow(entry)


class FeedAndWaterOptionsFlow(OptionsFlow):
    """Re-shows the hardware pickers so a tank can be rewired (e.g. demo
    entities swapped for real hardware) without recreating the entry."""

    def __init__(self, entry: ConfigEntry) -> None:
        self.entry = entry

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        # A Night Feed is its own entry — show (and save) its night fields, not
        # the tank hardware pickers, so Configure doesn't wipe the night config.
        is_night = bool(self.entry.options.get(CONF_NIGHT_CHANNELS))
        is_maint = self.entry.data.get(CONF_KIND) == KIND_MAINTENANCE
        if user_input is not None:
            if is_maint:
                return self.async_create_entry(data=_maintenance_options(user_input))
            if is_night:
                options: dict[str, Any] = {
                    CONF_NIGHT_CHANNELS: user_input[CONF_NIGHT_CHANNELS],
                    CONF_NIGHT_DIM_CHANNELS: user_input.get(CONF_NIGHT_DIM_CHANNELS, []),
                    CONF_NIGHT_MODE_SELECTS: user_input.get(CONF_NIGHT_MODE_SELECTS, []),
                }
                if user_input.get(CONF_NIGHT_MODE_OPTION):
                    options[CONF_NIGHT_MODE_OPTION] = user_input[CONF_NIGHT_MODE_OPTION]
                return self.async_create_entry(data=options)
            return self.async_create_entry(data=user_input)
        if is_maint:
            schema = _maintenance_schema(dict(self.entry.options))
        elif is_night:
            schema = _night_options_schema(dict(self.entry.options))
        else:
            schema = _hardware_schema(dict(self.entry.options))
        return self.async_show_form(step_id="init", data_schema=schema)
