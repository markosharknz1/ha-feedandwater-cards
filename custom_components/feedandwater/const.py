"""Constants for the Reef Feed & Water integration."""
from __future__ import annotations

DOMAIN = "feedandwater"

# Config entry data (immutable identity)
CONF_SLUG = "slug"

# Config entry options (hardware wiring — editable via OptionsFlow)
CONF_WAVEMAKERS = "wavemakers"
CONF_SKIMMERS = "skimmers"
CONF_RETURN_PUMPS = "return_pumps"
CONF_PUMP_SPEED_CONTROLS = "pump_speed_controls"
CONF_POWER_SENSOR = "power_sensor"
# Optional heater / ATO roles — separate pick-lists per mode, so what feed
# mode powers off and what a water change powers off are chosen
# independently. Only devices that were running are turned back on
# afterwards; a device you'd deliberately left off stays off.
CONF_HEATERS_FEED = "heaters_feed"
CONF_HEATERS_WATER_CHANGE = "heaters_water_change"
CONF_ATOS_FEED = "atos_feed"
CONF_ATOS_WATER_CHANGE = "atos_water_change"
CONF_LIGHTS = "lights"
# Cabinet/stand-interior lighting: turned on when a feed or water change
# starts (hands-on work light), turned off a slider-set delay after the
# mode finishes. Watched, so a manual flip releases the claim.
CONF_CABINET_LIGHTS = "cabinet_lights"
CONF_SPEED_DISPLAYS = "speed_displays"
# Temperature guard: an optional tank temperature sensor. While a mode is
# holding heaters off and the reading drops below the "Heater guard
# temperature" number, an alert goes out and (unless the restart option is
# switched off) the held heaters are turned back on.
CONF_TEMP_SENSOR = "temperature_sensor"
CONF_TEMP_GUARD_RESTART = "temperature_guard_restart"
# Push alerts: notify targets ("notify.mobile_app_x" services or notify
# entities) told about confirmed problems — a device that won't obey, the
# temperature guard tripping, a water change left paused.
CONF_NOTIFY = "notify_targets"
# Equipment status card: any entities to watch (dosers, ATO, heaters…)
CONF_EQUIPMENT = "equipment"

# Night Feed switch entries: a red-only (or any-channel) viewing light.
# Channels are generic percentage controls — number entities (e.g. a
# reef light's per-channel sliders) or light entities (brightness).
CONF_NIGHT_CHANNELS = "night_channels"
CONF_NIGHT_DIM_CHANNELS = "night_dim_channels"
CONF_NIGHT_MODE_SELECTS = "night_mode_selects"
CONF_NIGHT_MODE_OPTION = "night_mode_option"

# Maintenance-task entries (repeatable, like light timers)
CONF_KIND = "kind"
KIND_MAINTENANCE = "maintenance"
CONF_MAINT_ACTIONS = "maintenance_actions"
CONF_MAINT_STATUS = "maintenance_status"
# Repeat every N days (0 = no schedule, the task is log-only)
CONF_MAINT_INTERVAL = "maintenance_interval"
# Optional tank volume in litres — enables water-change percentage stats
CONF_TANK_VOLUME = "tank_volume_l"

# TankData.values keys — one per settings number entity
VALUE_FEED_DURATION = "feed_duration"
VALUE_RETURN_PUMP_FEED_SPEED = "return_pump_feed_speed"
VALUE_SKIMMER_EXTRA_OFF = "skimmer_extra_off"
VALUE_WAVEMAKER_RESTART_DELAY = "wavemaker_restart_delay"
VALUE_SKIMMER_RESTART_DELAY = "skimmer_restart_delay"
VALUE_POWER_LOSS_DELAY = "power_loss_delay"
VALUE_LAST_WATER_CHANGE_VOLUME = "last_water_change_volume"
VALUE_LIGHT_TIMER = "light_timer"
VALUE_CABINET_LIGHT_LINGER = "cabinet_light_linger"
VALUE_TEMP_GUARD_MIN = "temp_guard_min"
VALUE_NIGHT_LEVEL = "night_level"
VALUE_NIGHT_TIMER = "night_timer"

# (default, min, max, step, unit) per number entity
NUMBER_SPECS: dict[str, tuple[float, float, float, float, str]] = {
    # 5-min increments, same feel as the light timer slider
    VALUE_FEED_DURATION: (20, 5, 60, 5, "min"),
    VALUE_RETURN_PUMP_FEED_SPEED: (30, 0, 100, 5, "%"),
    VALUE_SKIMMER_EXTRA_OFF: (10, 0, 30, 1, "min"),
    VALUE_WAVEMAKER_RESTART_DELAY: (5, 0, 30, 1, "min"),
    VALUE_SKIMMER_RESTART_DELAY: (10, 0, 30, 1, "min"),
    VALUE_POWER_LOSS_DELAY: (5, 0, 60, 1, "min"),
    VALUE_LAST_WATER_CHANGE_VOLUME: (0, 0, 500, 1, "L"),
    # 0 = stay on until turned off manually; up-to-an-hour range keeps the
    # slider usable (user feedback: 8h max made real values a sliver)
    VALUE_LIGHT_TIMER: (0, 0, 60, 5, "min"),
    # How long the cabinet light stays on after a feed/water change is
    # done (0 = off as soon as the mode finishes, up to an hour)
    VALUE_CABINET_LIGHT_LINGER: (15, 0, 60, 5, "min"),
    # Temperature guard threshold, in the system temperature unit (these
    # are the °C figures; number.py swaps in TEMP_GUARD_SPEC_F on °F systems)
    VALUE_TEMP_GUARD_MIN: (24, 15, 30, 0.5, "°C"),
    # Night Feed viewing-light brightness
    VALUE_NIGHT_LEVEL: (25, 5, 100, 5, "%"),
    # Night Feed auto-off timer: 0 = stay on until turned off manually. Read
    # when Night Feed is switched on; on expiry the snapshot is restored (the
    # schedule resumes), same feel as the Light timer.
    VALUE_NIGHT_TIMER: (0, 0, 60, 5, "min"),
}

TEMP_GUARD_SPEC_F: tuple[float, float, float, float, str] = (75, 59, 86, 1, "°F")

# Hardware-form sections: section key -> the option keys shown inside it.
# The form nests its input per section; the flow flattens it again, so
# entry.options keeps the same flat shape it always had.
SECTION_PUMPS = "pumps"
SECTION_HEATERS = "heaters_ato"
SECTION_LIGHTING = "lighting"
SECTION_MONITORING = "monitoring"
SECTION_ALERTS = "alerts"

# "Until I Stop" starts a feed at the max duration rather than a true
# no-timer mode — the user always taps Stop Feeding first in practice, and
# the early-cancel path (immediate restore + skimmer buffer) handles it.
MAX_FEED_MINUTES = 60

# Water change safety timeout: if a pause is left on this long, the staged
# restart force-runs (same guard the YAML blueprint has, fixed at its
# default rather than exposed as a setting in v1).
SAFETY_TIMEOUT_HOURS = 2

# Feed stages
FEED_IDLE = "idle"
FEED_FEEDING = "feeding"
FEED_SETTLING = "settling"

# Water change stages
WC_IDLE = "idle"
WC_PAUSED = "paused"
WC_RESTARTING_WAVEMAKERS = "restarting_wavemakers"
WC_RESTARTING_SKIMMER = "restarting_skimmer"

# Light stages
LIGHTS_OFF = "off"
LIGHTS_ON = "on"          # on until turned off manually (timer 0)
LIGHTS_ON_TIMED = "on_timed"  # on with a scheduled auto-off
