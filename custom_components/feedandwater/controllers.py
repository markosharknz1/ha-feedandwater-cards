"""Per-tank orchestration logic — the Python port of the YAML flavor's
three automation blueprints (reef_feed_mode, reef_water_change_mode,
reef_skimmer_power_delay). Behavior was live-verified in blueprint form
against a real HA instance before this port; the sequencing rules below
must stay identical to the blueprints unless both are changed together.
"""
from __future__ import annotations

import logging
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import Context, HomeAssistant, callback
from homeassistant.helpers.event import (
    async_call_later,
    async_track_point_in_time,
    async_track_state_change_event,
    async_track_time_change,
    async_track_time_interval,
)
from homeassistant.util import dt as dt_util
from homeassistant.util.unit_conversion import TemperatureConverter

from .const import (
    CONF_ATOS_FEED,
    CONF_ATOS_WATER_CHANGE,
    CONF_CABINET_LIGHTS,
    VALUE_CABINET_LIGHT_LINGER,
    CONF_HEATERS_FEED,
    CONF_HEATERS_WATER_CHANGE,
    CONF_KIND,
    CONF_LIGHTS,
    CONF_MAINT_ACTIONS,
    CONF_MAINT_INTERVAL,
    CONF_NOTIFY,
    CONF_POWER_SENSOR,
    CONF_TEMP_GUARD_RESTART,
    CONF_TEMP_SENSOR,
    CONF_PUMP_SPEED_CONTROLS,
    DOMAIN,
    CONF_SPEED_DISPLAYS,
    CONF_EQUIPMENT,
    CONF_NIGHT_CHANNELS,
    CONF_NIGHT_DIM_CHANNELS,
    CONF_NIGHT_MODE_OPTION,
    CONF_NIGHT_MODE_SELECTS,
    KIND_MAINTENANCE,
    CONF_RETURN_PUMPS,
    CONF_SKIMMERS,
    CONF_SLUG,
    CONF_WAVEMAKERS,
    FEED_FEEDING,
    FEED_IDLE,
    FEED_SETTLING,
    LIGHTS_OFF,
    LIGHTS_ON,
    LIGHTS_ON_TIMED,
    NUMBER_SPECS,
    SAFETY_TIMEOUT_HOURS,
    VALUE_FEED_DURATION,
    VALUE_LAST_WATER_CHANGE_VOLUME,
    VALUE_TEMP_GUARD_MIN,
    VALUE_LIGHT_TIMER,
    VALUE_NIGHT_LEVEL,
    VALUE_NIGHT_TIMER,
    VALUE_POWER_LOSS_DELAY,
    VALUE_RETURN_PUMP_FEED_SPEED,
    VALUE_SKIMMER_EXTRA_OFF,
    VALUE_SKIMMER_RESTART_DELAY,
    VALUE_WAVEMAKER_RESTART_DELAY,
    WC_IDLE,
    WC_PAUSED,
    WC_RESTARTING_SKIMMER,
    WC_RESTARTING_WAVEMAKERS,
)
from .util import next_feed_time


_LOGGER = logging.getLogger(__name__)


class _Notifier:
    """Minimal listener registry: stage sensors subscribe to be told when
    controller state changes so they can write their HA state."""

    def __init__(self) -> None:
        self._listeners: list[Callable[[], None]] = []

    @callback
    def async_add_listener(self, cb: Callable[[], None]) -> Callable[[], None]:
        self._listeners.append(cb)

        def _remove() -> None:
            if cb in self._listeners:
                self._listeners.remove(cb)

        return _remove

    @callback
    def _notify(self) -> None:
        for cb in list(self._listeners):
            cb()


@dataclass
class TankData:
    """Everything for one tank (one config entry), shared by all platforms.

    Number/text entities write their current values in here (instead of the
    controllers depending on entity_ids, which users can rename) and the
    controllers read from it.
    """

    hass: HomeAssistant
    entry: ConfigEntry
    values: dict[str, float] = field(
        default_factory=lambda: {key: spec[0] for key, spec in NUMBER_SPECS.items()}
    )
    tracked_devices: str = ""
    last_water_change: datetime | None = None
    last_water_change_listeners: _Notifier = field(default_factory=_Notifier)
    maintenance_last_done: datetime | None = None
    maintenance_done_listeners: _Notifier = field(default_factory=_Notifier)
    _maint_due_unsub: Callable[[], None] | None = field(default=None)
    # Water-change history: [{"at": iso, "volume_l": float}], newest last,
    # persisted via the stats sensor's restored attributes.
    water_change_log: list = field(default_factory=list)
    # Per-pump pause timers (Speed card: "off for X minutes, then back on";
    # None = off until resumed manually)
    pump_pauses: dict[str, datetime | None] = field(default_factory=dict)
    pump_pause_listeners: _Notifier = field(default_factory=_Notifier)
    _pump_pause_unsubs: dict[str, Callable[[], None]] = field(default_factory=dict)
    # Devices that didn't reach their commanded state (dead plug, lost
    # WiFi, ...) — surfaced as warnings on the cards rather than silently
    # trusting the command.
    unresponsive: set[str] = field(default_factory=set)
    unresponsive_listeners: _Notifier = field(default_factory=_Notifier)
    _verify_unsubs: dict[object, Callable[[], None]] = field(default_factory=dict)
    # Latest commanded state per entity — checks validate against this, not
    # the state captured at schedule time, so a quick off→on flip (e.g. a
    # short pump pause) can't leave a stale check raising a false warning.
    _verify_expected: dict[str, str] = field(default_factory=dict)
    # Watchdog: consecutive sweeps each entity has disagreed with its
    # commanded state, and the interval-timer cancel handle.
    _watchdog_retries: dict[str, int] = field(default_factory=dict)
    _watchdog_unsub: Callable[[], None] | None = field(default=None)
    # Devices a push alert has already gone out for, so one stuck device is
    # one alert, not one per sweep. Cleared when it recovers.
    _alerted_unresponsive: set[str] = field(default_factory=set)
    # Context ids of our own service calls, so a state change caused by
    # this integration is never mistaken for the user overriding it.
    _own_contexts: deque = field(default_factory=lambda: deque(maxlen=64))
    # Dropout diagnostics: availability bookkeeping for every watched
    # device, any brand. One dropout = one offline episode (counted when
    # it starts); completed episodes keep start/end/duration. Persisted
    # across restarts via the dropouts sensor's restored attributes.
    dropout_counts: dict[str, int] = field(default_factory=dict)
    dropout_offline_since: dict[str, datetime] = field(default_factory=dict)
    dropout_events: dict[str, list] = field(default_factory=dict)
    dropout_last_seen: dict[str, datetime] = field(default_factory=dict)
    dropout_listeners: _Notifier = field(default_factory=_Notifier)
    _dropout_unsub: Callable[[], None] | None = field(default=None)
    _dropout_seeded: bool = False
    # Night Feed switch: snapshot of every touched entity taken at turn-on
    # so turn-off restores exactly what was there (JSON-safe — it rides on
    # the switch entity's restored attributes across HA restarts).
    night_active: bool = False
    night_snapshot: dict[str, Any] = field(default_factory=dict)
    night_listeners: _Notifier = field(default_factory=_Notifier)
    # Night Feed auto-off: when a timer is set, the scheduled restore time and
    # its cancel handle (persisted via the Night Feed switch's attributes).
    night_off_at: datetime | None = None
    _night_timer_unsub: Callable[[], None] | None = field(default=None)
    feed: "FeedController" = field(init=False)
    water: "WaterChangeController" = field(init=False)
    power: "PowerLossController | None" = field(init=False, default=None)
    lights: "LightController | None" = field(init=False, default=None)
    cabinet: "CabinetLightController | None" = field(init=False, default=None)
    guard: "TemperatureGuard | None" = field(init=False, default=None)
    schedule: "FeedScheduler | None" = field(init=False, default=None)

    def __post_init__(self) -> None:
        self.feed = FeedController(self)
        self.water = WaterChangeController(self)
        if self.has_equipment:
            self.schedule = FeedScheduler(self)
        if self.entry.options.get(CONF_TEMP_SENSOR) and (
            self.option_entities(CONF_HEATERS_FEED)
            or self.option_entities(CONF_HEATERS_WATER_CHANGE)
        ):
            self.guard = TemperatureGuard(self)
        if self.entry.options.get(CONF_POWER_SENSOR):
            self.power = PowerLossController(self)
        if self.entry.options.get(CONF_LIGHTS):
            self.lights = LightController(self)
        if self.entry.options.get(CONF_CABINET_LIGHTS):
            self.cabinet = CabinetLightController(self)
        if self.watched_onoff_entities():
            self._watchdog_unsub = async_track_time_interval(
                self.hass,
                self._async_watchdog_sweep,
                timedelta(seconds=self.WATCHDOG_INTERVAL_S),
            )
        if self.dropout_watched_entities():
            self._dropout_unsub = async_track_state_change_event(
                self.hass,
                self.dropout_watched_entities(),
                self._async_dropout_state_changed,
            )

    @property
    def slug(self) -> str:
        return self.entry.data[CONF_SLUG]

    @property
    def has_equipment(self) -> bool:
        """Whether any pause/resume hardware is configured — gates the
        feed and water-change features (a lights-only entry has none)."""
        return any(
            self.option_entities(key)
            for key in (CONF_WAVEMAKERS, CONF_SKIMMERS, CONF_RETURN_PUMPS)
        )

    @property
    def has_night(self) -> bool:
        """Whether this entry is (or includes) a Night Feed switch."""
        return bool(self.option_entities(CONF_NIGHT_CHANNELS))

    @property
    def is_maintenance(self) -> bool:
        """Whether this entry is a maintenance task (fleece roll, ATO
        reset, …) rather than a tank/light."""
        return self.entry.data.get(CONF_KIND) == KIND_MAINTENANCE

    async def async_run_maintenance(self) -> None:
        """Fire the task's linked action entities (if any), then stamp the
        last-done timestamp. Buttons get pressed; switches/scripts get
        turned on — vendor-agnostic, same as everything else here."""
        for entity_id in self.option_entities(CONF_MAINT_ACTIONS):
            domain = entity_id.split(".", 1)[0]
            if domain == "button":
                await self.hass.services.async_call(
                    "button", "press", {"entity_id": entity_id}, blocking=True
                )
            else:
                await self.hass.services.async_call(
                    "homeassistant", "turn_on", {"entity_id": entity_id}, blocking=True
                )
        self.maintenance_last_done = dt_util.utcnow()
        self._maint_reschedule(dismiss=True)
        self.maintenance_done_listeners._notify()

    # --- Maintenance due dates ------------------------------------------

    @property
    def maintenance_interval_days(self) -> int:
        try:
            return int(self.entry.options.get(CONF_MAINT_INTERVAL) or 0)
        except (TypeError, ValueError):
            return 0

    @property
    def maintenance_due_at(self) -> datetime | None:
        interval = self.maintenance_interval_days
        if not interval or self.maintenance_last_done is None:
            return None
        return self.maintenance_last_done + timedelta(days=interval)

    @callback
    def async_maintenance_restore(self, last_done: datetime | None) -> None:
        """Called by the last-done sensor after restoring its state, so a
        task that came back overdue nags immediately and a future one is
        scheduled."""
        if last_done is not None and self.maintenance_last_done is None:
            self.maintenance_last_done = last_done
            self._maint_reschedule()
            self.maintenance_done_listeners._notify()

    @callback
    def _maint_reschedule(self, dismiss: bool = False) -> None:
        from homeassistant.components import persistent_notification

        if self._maint_due_unsub:
            self._maint_due_unsub()
            self._maint_due_unsub = None
        notif_id = f"{DOMAIN}_maintdue_{self.slug}"
        if dismiss:
            persistent_notification.async_dismiss(self.hass, notif_id)
        due = self.maintenance_due_at
        if due is None:
            return
        if due <= dt_util.utcnow():
            self._maint_announce()
            return

        async def _fire(_now: datetime) -> None:
            self._maint_due_unsub = None
            self._maint_announce()

        self._maint_due_unsub = async_track_point_in_time(self.hass, _fire, due)

    @callback
    def _maint_announce(self) -> None:
        """The task has crossed its due date: fire an event (for the
        user's own automations) and raise a persistent notification. The
        notification id is stable per task, so repeats replace rather
        than stack, and tapping Done dismisses it."""
        from homeassistant.components import persistent_notification

        task = self.entry.title or self.slug
        due = self.maintenance_due_at
        self.hass.bus.async_fire(
            f"{DOMAIN}_maintenance_due",
            {
                "task": task,
                "slug": self.slug,
                "due_at": due.isoformat() if due else None,
                "last_done": self.maintenance_last_done.isoformat()
                if self.maintenance_last_done
                else None,
                "interval_days": self.maintenance_interval_days,
            },
        )
        persistent_notification.async_create(
            self.hass,
            f"{task} is due (every {self.maintenance_interval_days} days). "
            "Tap Done on the Maintenance card when it's sorted.",
            title="Reef maintenance due",
            notification_id=f"{DOMAIN}_maintdue_{self.slug}",
        )
        self.maintenance_done_listeners._notify()

    @property
    def tank_volume_l(self) -> float:
        from .const import CONF_TANK_VOLUME

        try:
            return float(self.entry.options.get(CONF_TANK_VOLUME) or 0)
        except (TypeError, ValueError):
            return 0.0

    def option_entities(self, key: str) -> list[str]:
        value = self.entry.options.get(key) or []
        if isinstance(value, str):
            return [value]
        return list(value)

    # --- Push alerts ----------------------------------------------------

    def notify_targets(self) -> list[str]:
        value = self.entry.options.get(CONF_NOTIFY) or []
        if isinstance(value, str):
            value = [value]
        return [str(target).strip() for target in value if str(target).strip()]

    @callback
    def async_alert(self, title: str, message: str) -> None:
        """Send a push alert to every configured notify target. A target is
        a notify entity ("notify.kitchen_display") or a classic notify
        service ("notify.mobile_app_my_phone" — what the companion app
        registers). Fire-and-forget: a broken target is logged and never
        gets in the way of the tank sequencing that raised the alert."""
        for target in self.notify_targets():
            name = target.split(".", 1)[1] if target.startswith("notify.") else target
            if target.startswith("notify.") and self.hass.states.get(target) is not None:
                service, data = "send_message", {
                    "entity_id": target,
                    "title": title,
                    "message": message,
                }
            elif self.hass.services.has_service("notify", name):
                service, data = name, {"title": title, "message": message}
            else:
                _LOGGER.warning(
                    "Alert target %s doesn't exist (yet) — alert not sent: %s",
                    target,
                    message,
                )
                continue

            async def _send(service: str = service, data: dict = data) -> None:
                try:
                    await self.hass.services.async_call("notify", service, data)
                except Exception as err:  # noqa: BLE001
                    _LOGGER.warning("Alert via notify.%s failed: %s", service, err)

            self.entry.async_create_task(self.hass, _send())

    # How long after a command before checking the device actually obeyed —
    # long enough for slow-polling plug integrations to report back.
    VERIFY_DELAY_S = 15

    async def async_turn(self, service: str, entity_ids: list[str]) -> None:
        """homeassistant.turn_on/turn_off — domain-agnostic on purpose, the
        same guarantee the blueprints give (switch and fan both work).

        Every command is verified ~15 s later: devices that never reached
        the commanded state (dead plug, lost WiFi) land in
        self.unresponsive and show as warnings on the cards."""
        if not entity_ids:
            return
        ctx = Context()
        self._own_contexts.append(ctx.id)
        await self.hass.services.async_call(
            "homeassistant",
            service,
            {"entity_id": entity_ids},
            blocking=True,
            context=ctx,
        )
        self._schedule_turn_verify(entity_ids, expect_on=service == "turn_on")

    def _schedule_turn_verify(self, entity_ids: list[str], expect_on: bool) -> None:
        # Only stateful on/off domains can be verified this way (scripts,
        # for example, return to "off" by design).
        checkable = [
            entity_id
            for entity_id in entity_ids
            if entity_id.split(".", 1)[0] in ("switch", "fan", "light")
        ]
        if not checkable:
            return

        token = object()
        for entity_id in checkable:
            self._verify_expected[entity_id] = "on" if expect_on else "off"

        async def _check(_now: datetime) -> None:
            self._verify_unsubs.pop(token, None)
            changed = False
            for entity_id in checkable:
                expected = self._verify_expected.get(entity_id)
                if expected is None:
                    continue
                state = self.hass.states.get(entity_id)
                ok = state is not None and state.state == expected
                if not ok and entity_id not in self.unresponsive:
                    self.unresponsive.add(entity_id)
                    changed = True
                elif ok and entity_id in self.unresponsive:
                    self.unresponsive.discard(entity_id)
                    changed = True
            if changed:
                self.unresponsive_listeners._notify()

        self._verify_unsubs[token] = async_call_later(
            self.hass, self.VERIFY_DELAY_S, _check
        )

    async def async_set_speed(self, entity_id: str, value: float) -> None:
        """Set a speed control: number entities get a raw set_value; fan
        entities (pumps whose integration merges power+speed, e.g. newer
        Jebao builds) get their percentage set."""
        if entity_id.startswith("fan."):
            await self.hass.services.async_call(
                "fan",
                "set_percentage",
                {"entity_id": entity_id, "percentage": int(round(value))},
                blocking=True,
            )
            return
        if entity_id.startswith("switch."):
            # Single-speed pump: the only speeds are on and off.
            await self.async_turn("turn_on" if value > 0 else "turn_off", [entity_id])
            return
        await self.hass.services.async_call(
            "number", "set_value", {"entity_id": entity_id, "value": value}, blocking=True
        )

    def monitored_speed_entities(self) -> list[str]:
        """Every pump speed worth showing at a glance: the feed-mode speed
        controls plus any display-only additions, deduplicated in order."""
        seen: list[str] = []
        for key in (CONF_PUMP_SPEED_CONTROLS, CONF_SPEED_DISPLAYS):
            for entity_id in self.option_entities(key):
                if entity_id not in seen:
                    seen.append(entity_id)
        return seen

    def equipment_entities(self) -> list[str]:
        """Entities watched by the Equipment status card (any domain)."""
        return self.option_entities(CONF_EQUIPMENT)

    # --- Watchdog --------------------------------------------------------
    #
    # The 15s post-command verification is a one-shot: it flags a device
    # that ignored a command but never fixes it, and a device that dies
    # BETWEEN commands (a resumed skimmer dropping off WiFi an hour later)
    # is never rechecked. The watchdog closes both gaps: every sweep it
    # (1) forces each watched device's own integration to actually poll
    # the hardware (homeassistant.update_entity — this is what flips a
    # dead-but-cached smart plug to 'unavailable'), then (2) compares
    # every entity against the state this integration last commanded and
    # RE-SENDS the command on a mismatch. Transient blips self-heal; a
    # device still wrong after two consecutive sweeps joins
    # self.unresponsive (red card warnings + the problems sensor), and
    # keeps being retried each sweep so it recovers by itself when the
    # device comes back.

    WATCHDOG_INTERVAL_S = 120

    def watched_onoff_entities(self) -> list[str]:
        """Every on/off device this entry manages or watches."""
        seen: list[str] = []
        for key in (
            CONF_WAVEMAKERS,
            CONF_SKIMMERS,
            CONF_RETURN_PUMPS,
            CONF_LIGHTS,
            CONF_EQUIPMENT,
            # Heaters/ATOs are claimed while a mode holds them off, so they
            # must be watched too — otherwise a manual override can never
            # release the claim and the watchdog re-asserts it forever.
            CONF_HEATERS_FEED,
            CONF_HEATERS_WATER_CHANGE,
            CONF_ATOS_FEED,
            CONF_ATOS_WATER_CHANGE,
            # Cabinet lights are claimed while a mode runs and when the
            # linger timer turns them off — watched, so flipping one by
            # hand releases the claim instead of being re-asserted.
            CONF_CABINET_LIGHTS,
        ):
            for entity_id in self.option_entities(key):
                if (
                    entity_id.split(".", 1)[0] in ("switch", "fan", "light")
                    and entity_id not in seen
                ):
                    seen.append(entity_id)
        for entity_id in self.monitored_speed_entities():
            if (
                entity_id.split(".", 1)[0] in ("switch", "fan")
                and entity_id not in seen
            ):
                seen.append(entity_id)
        return seen

    @callback
    def async_drop_claims(self, entity_ids: list[str]) -> None:
        """Stop re-asserting these entities. Called when a controller
        concedes a state (the lights verify reverting its stage, or an
        external toggle it honors) — the watchdog must not keep fighting
        for a state the feature itself has given up on."""
        for entity_id in entity_ids:
            self._verify_expected.pop(entity_id, None)
            self._watchdog_retries.pop(entity_id, None)
            self._alerted_unresponsive.discard(entity_id)

    # --- Dropout diagnostics --------------------------------------------

    DROPOUT_EVENTS_PER_DEVICE = 5

    def dropout_watched_entities(self) -> list[str]:
        """Everything whose availability is worth tracking: all on/off
        hardware plus every Equipment-card device (probes included)."""
        seen = self.watched_onoff_entities()
        for entity_id in self.equipment_entities():
            if entity_id not in seen:
                seen.append(entity_id)
        return seen

    async def _async_dropout_state_changed(self, event: Any) -> None:
        entity_id = event.data["entity_id"]
        new = event.data.get("new_state")
        old = event.data.get("old_state")

        def available(state: Any) -> bool:
            return state is not None and state.state not in (
                "unavailable",
                "unknown",
            )

        # The user overriding a device wins over the watchdog: a state
        # change that contradicts our claim, between two AVAILABLE states
        # (so never a dropout, which passes through unavailable), and not
        # carrying one of our own command contexts, releases the claim —
        # the same concession the lights controller has always made. A
        # device that drops off the network keeps its claim, so the
        # watchdog still lands the pending command when it returns.
        expected = self._verify_expected.get(entity_id)
        if (
            expected is not None
            and available(new)
            and available(old)
            and new.state != expected
            and (event.context is None or event.context.id not in self._own_contexts)
        ):
            self.async_drop_claims([entity_id])
            self.unresponsive.discard(entity_id)
            _LOGGER.info(
                "%s was switched %s outside the integration — no longer re-asserting %s",
                entity_id,
                new.state,
                expected,
            )

        now = dt_util.utcnow()
        if available(new):
            self.dropout_last_seen[entity_id] = now
            start = self.dropout_offline_since.pop(entity_id, None)
            if start is not None:
                events = self.dropout_events.setdefault(entity_id, [])
                events.append(
                    {
                        "start": start.isoformat(),
                        "end": now.isoformat(),
                        "duration_s": int((now - start).total_seconds()),
                    }
                )
                del events[: -self.DROPOUT_EVENTS_PER_DEVICE]
                self.dropout_listeners._notify()
                self._dropout_announce(entity_id, offline=False)
        elif available(old) and entity_id not in self.dropout_offline_since:
            self.dropout_offline_since[entity_id] = now
            self.dropout_counts[entity_id] = (
                self.dropout_counts.get(entity_id, 0) + 1
            )
            self.dropout_listeners._notify()
            self._dropout_announce(entity_id, offline=True)

    def _device_label(self, entity_id: str) -> str:
        state = self.hass.states.get(entity_id)
        if state is not None:
            name = state.attributes.get("friendly_name")
            if name:
                return str(name)
        return entity_id

    def _dropout_announce(self, entity_id: str, *, offline: bool) -> None:
        """Fire an event and raise/clear a per-device persistent notification
        when a watched device drops out or returns — so a drop is actively
        surfaced, not just counted on the dropouts sensor."""
        from homeassistant.components import persistent_notification

        tank = self.entry.title or self.slug
        device = self._device_label(entity_id)
        notif_id = f"{DOMAIN}_dropout_{self.slug}_{entity_id}"
        if offline:
            self.hass.bus.async_fire(
                f"{DOMAIN}_dropout",
                {"tank": tank, "slug": self.slug, "entity_id": entity_id, "device": device},
            )
            persistent_notification.async_create(
                self.hass,
                f"{device} on {tank} has dropped out (gone unavailable). "
                "Check its power and WiFi.",
                title="Reef device offline",
                notification_id=notif_id,
            )
        else:
            self.hass.bus.async_fire(
                f"{DOMAIN}_reconnected",
                {"tank": tank, "slug": self.slug, "entity_id": entity_id, "device": device},
            )
            persistent_notification.async_dismiss(self.hass, notif_id)

    @callback
    def async_dropout_restore(self, attrs: dict[str, Any]) -> None:
        """Merge the dropouts sensor's restored attributes in after an HA
        restart. A live availability event can land before the sensor
        restores, so this merges per entity instead of refusing: an
        outage spanning the restart keeps its original start, one that
        ended mid-restart is closed at the first live sighting, and live
        episodes add on top of the restored totals. Runs once."""
        if self._dropout_seeded:
            return
        self._dropout_seeded = True
        per_device = attrs.get("devices") or {}
        for entity_id, info in per_device.items():
            restored_count = int(info.get("count") or 0)
            restored_open = dt_util.parse_datetime(info.get("offline_since") or "")
            restored_seen = dt_util.parse_datetime(info.get("last_seen") or "")
            if info.get("recent"):
                events = self.dropout_events.setdefault(entity_id, [])
                events[:0] = list(info["recent"])
                del events[: -self.DROPOUT_EVENTS_PER_DEVICE]
            live_open = self.dropout_offline_since.get(entity_id)
            live_seen = self.dropout_last_seen.get(entity_id)
            if restored_open is not None and live_open is not None:
                # Same outage, still running: restored count covers it,
                # and the pre-restart start keeps the duration honest.
                self.dropout_counts[entity_id] = restored_count
                self.dropout_offline_since[entity_id] = restored_open
            elif restored_open is not None and live_seen is not None:
                # Ended somewhere during the restart: close it off at the
                # first live sighting rather than losing the episode.
                self.dropout_counts[entity_id] = restored_count
                events = self.dropout_events.setdefault(entity_id, [])
                events.append(
                    {
                        "start": restored_open.isoformat(),
                        "end": live_seen.isoformat(),
                        "duration_s": int(
                            (live_seen - restored_open).total_seconds()
                        ),
                    }
                )
                del events[: -self.DROPOUT_EVENTS_PER_DEVICE]
            elif restored_open is not None:
                # No live sighting either way yet: adopt the open episode.
                self.dropout_counts[entity_id] = restored_count
                self.dropout_offline_since[entity_id] = restored_open
            elif restored_count:
                self.dropout_counts[entity_id] = restored_count + self.dropout_counts.get(entity_id, 0)
            if restored_seen is not None and (
                live_seen is None or restored_seen > live_seen
            ):
                self.dropout_last_seen[entity_id] = restored_seen
        self.dropout_listeners._notify()

    async def _async_watchdog_sweep(self, _now: datetime) -> None:
        # 1. Force-refresh so the comparison below sees real device state,
        # not a stale cache. Unknown entities are skipped (update_entity
        # rejects them); failures are logged, never fatal.
        watched = [
            entity_id
            for entity_id in self.watched_onoff_entities()
            if self.hass.states.get(entity_id) is not None
        ]
        if watched:
            try:
                await self.hass.services.async_call(
                    "homeassistant",
                    "update_entity",
                    {"entity_id": watched},
                    blocking=True,
                )
            except Exception as err:  # noqa: BLE001
                _LOGGER.debug("Watchdog refresh failed: %s", err)

        # 2. Reconcile commanded vs actual, retrying mismatches.
        changed = False
        for entity_id, expected in list(self._verify_expected.items()):
            if entity_id.split(".", 1)[0] not in ("switch", "fan", "light"):
                continue
            state = self.hass.states.get(entity_id)
            ok = state is not None and state.state == expected
            if ok:
                self._watchdog_retries.pop(entity_id, None)
                self._alerted_unresponsive.discard(entity_id)
                if entity_id in self.unresponsive:
                    self.unresponsive.discard(entity_id)
                    changed = True
                continue
            retries = self._watchdog_retries.get(entity_id, 0) + 1
            self._watchdog_retries[entity_id] = retries
            service = "turn_on" if expected == "on" else "turn_off"
            _LOGGER.warning(
                "Watchdog: %s should be %s but is %s — re-sending %s (attempt %d)",
                entity_id,
                expected,
                state.state if state else "missing",
                service,
                retries,
            )
            try:
                ctx = Context()
                self._own_contexts.append(ctx.id)
                await self.hass.services.async_call(
                    "homeassistant",
                    service,
                    {"entity_id": entity_id},
                    blocking=True,
                    context=ctx,
                )
            except Exception as err:  # noqa: BLE001
                _LOGGER.debug("Watchdog retry failed for %s: %s", entity_id, err)
            # One bad sweep is just a blip being fixed; two in a row is a
            # real problem worth surfacing.
            if retries >= 2 and entity_id not in self.unresponsive:
                self.unresponsive.add(entity_id)
                changed = True
            # ...and worth a push alert, once per episode. (The 15 s check
            # can flag a device first; the alert still waits for two failed
            # sweeps so a slow-to-report plug doesn't page anyone.)
            if retries >= 2 and entity_id not in self._alerted_unresponsive:
                self._alerted_unresponsive.add(entity_id)
                self.async_alert(
                    f"{self.entry.title or self.slug}: device not responding",
                    f"{self._device_label(entity_id)} should be {expected} but is "
                    f"{state.state if state else 'missing'}. Check its power and "
                    "WiFi — it will keep being retried.",
                )
        if changed:
            self.unresponsive_listeners._notify()

    def read_speed(self, entity_id: str) -> float | None:
        """Current value of a speed control, or None if unreadable."""
        state = self.hass.states.get(entity_id)
        if state is None or state.state in ("unknown", "unavailable"):
            return None
        if entity_id.startswith("fan."):
            pct = state.attributes.get("percentage")
            return float(pct) if pct is not None else None
        try:
            return float(state.state)
        except ValueError:
            return None

    @callback
    def async_log_water_change(self) -> None:
        now = dt_util.utcnow()
        self.last_water_change = now
        try:
            volume = float(self.values.get(VALUE_LAST_WATER_CHANGE_VOLUME) or 0)
        except (TypeError, ValueError):
            volume = 0.0
        self.water_change_log.append({"at": now.isoformat(), "volume_l": volume})
        del self.water_change_log[:-40]
        self.last_water_change_listeners._notify()

    # --- Speed-card pump pauses -----------------------------------------

    def _cancel_pump_timer(self, entity_id: str) -> None:
        unsub = self._pump_pause_unsubs.pop(entity_id, None)
        if unsub:
            unsub()

    async def async_pause_pump(self, entity_id: str, minutes: float) -> None:
        """Turn one monitored pump off; minutes > 0 schedules the automatic
        turn-back-on, 0 keeps it off until resumed manually."""
        self._cancel_pump_timer(entity_id)
        await self.async_turn("turn_off", [entity_id])
        resume_at = (
            dt_util.utcnow() + timedelta(minutes=minutes) if minutes > 0 else None
        )
        self.pump_pauses[entity_id] = resume_at
        if resume_at is not None:
            self._schedule_pump_resume(entity_id, resume_at)
        self.pump_pause_listeners._notify()

    async def async_resume_pump(self, entity_id: str) -> None:
        self._cancel_pump_timer(entity_id)
        self.pump_pauses.pop(entity_id, None)
        await self.async_turn("turn_on", [entity_id])
        self.pump_pause_listeners._notify()

    def _schedule_pump_resume(self, entity_id: str, resume_at: datetime) -> None:
        async def _fire(_now: datetime) -> None:
            self._pump_pause_unsubs.pop(entity_id, None)
            await self.async_resume_pump(entity_id)

        self._pump_pause_unsubs[entity_id] = async_track_point_in_time(
            self.hass, _fire, resume_at
        )

    async def async_restore_pump_pauses(self, paused: dict[str, Any]) -> None:
        """Rebuild pause timers after an HA restart (same overdue-runs-now,
        future-reschedules contract as the other controllers)."""
        now = dt_util.utcnow()
        for entity_id, iso in paused.items():
            if entity_id not in self.monitored_speed_entities():
                continue
            resume_at = dt_util.parse_datetime(str(iso)) if iso else None
            if resume_at is not None and resume_at <= now:
                await self.async_resume_pump(entity_id)
            else:
                self.pump_pauses[entity_id] = resume_at
                if resume_at is not None:
                    self._schedule_pump_resume(entity_id, resume_at)
        self.pump_pause_listeners._notify()

    # --- Night Feed switch ----------------------------------------------
    #
    # Generic percentage-light support: a channel is a number entity
    # (0-100 set-point, e.g. a reef light's per-channel slider) or a light
    # entity (brightness). On: snapshot everything, flip any mode selects
    # (e.g. a light's Scheduled -> Manual control), zero the dim channels,
    # raise the night channels to the Night level. Off: restore the
    # snapshot in reverse, so the light goes back to exactly what it was
    # doing — schedule included.

    def _night_read(self, entity_id: str) -> dict[str, Any] | None:
        state = self.hass.states.get(entity_id)
        if state is None or state.state in ("unknown", "unavailable"):
            return None
        domain = entity_id.split(".", 1)[0]
        if domain == "light":
            return {
                "domain": "light",
                "on": state.state == "on",
                "brightness": state.attributes.get("brightness"),
            }
        if domain == "switch":
            # A plain on/off night light (e.g. an AIPAI "Night feeding" switch,
            # whose own Off resumes the fixture's schedule).
            return {"domain": "switch", "on": state.state == "on"}
        if domain in ("select", "input_select"):
            return {"domain": domain, "option": state.state}
        try:
            return {"domain": domain, "value": float(state.state)}
        except ValueError:
            return None

    async def _night_set_pct(self, entity_id: str, pct: float) -> None:
        domain = entity_id.split(".", 1)[0]
        if domain == "switch":
            # Treat any positive level as "on"; a dim channel (pct 0) turns off.
            service = "turn_on" if pct > 0 else "turn_off"
            await self.hass.services.async_call(
                "switch", service, {"entity_id": entity_id}, blocking=True
            )
            return
        if domain == "light":
            if pct <= 0:
                await self.hass.services.async_call(
                    "light", "turn_off", {"entity_id": entity_id}, blocking=True
                )
            else:
                await self.hass.services.async_call(
                    "light",
                    "turn_on",
                    {"entity_id": entity_id, "brightness_pct": int(round(pct))},
                    blocking=True,
                )
            return
        await self.hass.services.async_call(
            "number", "set_value", {"entity_id": entity_id, "value": pct}, blocking=True
        )

    async def _night_restore_one(self, entity_id: str, snap: dict[str, Any]) -> None:
        domain = snap.get("domain")
        if domain == "switch":
            service = "turn_on" if snap.get("on") else "turn_off"
            await self.hass.services.async_call(
                "switch", service, {"entity_id": entity_id}, blocking=True
            )
            return
        if domain == "light":
            if snap.get("on"):
                data: dict[str, Any] = {"entity_id": entity_id}
                if snap.get("brightness") is not None:
                    data["brightness"] = snap["brightness"]
                await self.hass.services.async_call(
                    "light", "turn_on", data, blocking=True
                )
            else:
                await self.hass.services.async_call(
                    "light", "turn_off", {"entity_id": entity_id}, blocking=True
                )
        elif domain in ("select", "input_select"):
            await self.hass.services.async_call(
                domain,
                "select_option",
                {"entity_id": entity_id, "option": snap["option"]},
                blocking=True,
            )
        elif snap.get("value") is not None:
            await self.hass.services.async_call(
                "number",
                "set_value",
                {"entity_id": entity_id, "value": snap["value"]},
                blocking=True,
            )

    async def async_night_on(self) -> None:
        if not self.has_night:
            return
        fresh = not self.night_active
        night = self.option_entities(CONF_NIGHT_CHANNELS)
        dim = self.option_entities(CONF_NIGHT_DIM_CHANNELS)
        selects = self.option_entities(CONF_NIGHT_MODE_SELECTS)
        # Snapshot only on a fresh activation — re-applying while active
        # (e.g. the level slider moved) must not capture our own values.
        if fresh:
            snapshot: dict[str, Any] = {}
            for entity_id in [*night, *dim, *selects]:
                snap = self._night_read(entity_id)
                if snap is not None:
                    snapshot[entity_id] = snap
            self.night_snapshot = snapshot
        option = str(self.entry.options.get(CONF_NIGHT_MODE_OPTION) or "").strip()
        if option:
            for entity_id in selects:
                domain = entity_id.split(".", 1)[0]
                await self.hass.services.async_call(
                    domain,
                    "select_option",
                    {"entity_id": entity_id, "option": option},
                    blocking=True,
                )
        for entity_id in dim:
            await self._night_set_pct(entity_id, 0)
        level = float(self.values.get(VALUE_NIGHT_LEVEL, 25))
        for entity_id in night:
            await self._night_set_pct(entity_id, level)
        self.night_active = True
        # Start the auto-off timer only on a fresh activation, so retuning the
        # level while on doesn't restart the countdown.
        if fresh:
            self._night_schedule_timer()
        self.night_listeners._notify()

    async def async_apply_night_level(self) -> None:
        """Re-apply the night channels after the level slider moves."""
        if self.night_active:
            await self.async_night_on()

    def _night_cancel_timer(self) -> None:
        if self._night_timer_unsub:
            self._night_timer_unsub()
            self._night_timer_unsub = None

    def _night_schedule_timer(self) -> None:
        """Arm the auto-off for VALUE_NIGHT_TIMER minutes (0 = no auto-off)."""
        self._night_cancel_timer()
        minutes = float(self.values.get(VALUE_NIGHT_TIMER, 0))
        if minutes > 0:
            self.night_off_at = dt_util.utcnow() + timedelta(minutes=minutes)
            self._night_timer_unsub = async_track_point_in_time(
                self.hass, self._async_night_timer_fired, self.night_off_at
            )
        else:
            self.night_off_at = None

    async def _async_night_timer_fired(self, _now: datetime) -> None:
        self._night_timer_unsub = None
        await self.async_night_off()

    async def async_night_off(self) -> None:
        self._night_cancel_timer()
        self.night_off_at = None
        if not self.night_active and not self.night_snapshot:
            return
        order = [
            *self.option_entities(CONF_NIGHT_CHANNELS),
            *self.option_entities(CONF_NIGHT_DIM_CHANNELS),
            *self.option_entities(CONF_NIGHT_MODE_SELECTS),
        ]
        for entity_id in order:
            snap = self.night_snapshot.get(entity_id)
            if snap is not None:
                await self._night_restore_one(entity_id, snap)
        self.night_active = False
        self.night_snapshot = {}
        self.night_listeners._notify()

    async def async_night_restore(
        self, snapshot: dict[str, Any], off_at: datetime | None
    ) -> None:
        """Re-arm after an HA restart that happened mid-night-feed: keep the
        switch on and the saved snapshot so the next Off still restores. No
        commands are re-sent — the light is already lit. If an auto-off timer
        was pending, re-arm it for the remainder, or restore now if it already
        elapsed while HA was down."""
        self.night_active = True
        self.night_snapshot = dict(snapshot)
        if off_at is not None:
            if off_at <= dt_util.utcnow():
                await self.async_night_off()
                return
            self.night_off_at = off_at
            self._night_timer_unsub = async_track_point_in_time(
                self.hass, self._async_night_timer_fired, off_at
            )
        self.night_listeners._notify()

    @callback
    def async_shutdown(self) -> None:
        self.feed.async_shutdown()
        self.water.async_shutdown()
        if self.power:
            self.power.async_shutdown()
        if self.lights:
            self.lights.async_shutdown()
        if self.cabinet:
            self.cabinet.async_shutdown()
        if self.guard:
            self.guard.async_shutdown()
        if self.schedule:
            self.schedule.async_shutdown()
        self._night_cancel_timer()
        for entity_id in list(self._pump_pause_unsubs):
            self._cancel_pump_timer(entity_id)
        for unsub in self._verify_unsubs.values():
            unsub()
        self._verify_unsubs.clear()
        if self._watchdog_unsub:
            self._watchdog_unsub()
            self._watchdog_unsub = None
        if self._dropout_unsub:
            self._dropout_unsub()
            self._dropout_unsub = None
        if self._maint_due_unsub:
            self._maint_due_unsub()
            self._maint_due_unsub = None


def _restorable(tank: TankData, entity_ids: list[str]) -> list[str]:
    """The subset of held-off devices to turn back on afterwards: everything
    not explicitly off right now. Unknown/unavailable devices are included
    on purpose — for a heater or ATO the fail-safe is coming back on."""
    keep: list[str] = []
    for entity_id in entity_ids:
        state = tank.hass.states.get(entity_id)
        if state is None or state.state != "off":
            keep.append(entity_id)
    return keep


class FeedController(_Notifier):
    """Feed mode: wavemakers pause, return pump speed drops, skimmer pauses
    longer. Mirrors reef_feed_mode.yaml exactly:

    - start: save pump speeds -> wavemakers+skimmer off -> speeds to feed
      value -> wavemakers resume at T+duration, skimmer (+speed restore) at
      T+duration+extra.
    - cancel early: wavemakers + speeds restore NOW, but the skimmer is
      re-timed for a full extra-buffer from the moment of cancellation —
      never turned straight back on.
    """

    def __init__(self, tank: TankData) -> None:
        super().__init__()
        self.tank = tank
        self.stage = FEED_IDLE
        self.wavemakers_resume_at: datetime | None = None
        self.skimmer_resume_at: datetime | None = None
        self.saved_speeds: dict[str, float] = {}
        # Heaters/ATOs held off for the feed that should come back on
        self.saved_aux: list[str] = []
        self._unsub_wavemakers: Callable[[], None] | None = None
        self._unsub_skimmer: Callable[[], None] | None = None

    async def async_start(self, minutes: float) -> None:
        if self.stage != FEED_IDLE:
            return
        tank = self.tank
        extra = tank.values[VALUE_SKIMMER_EXTRA_OFF]
        now = dt_util.utcnow()

        # Save current pump speeds so they can be restored later. A
        # switch here is a single-speed pump: its "speed" is on (100) or
        # off (0), and its feed behavior is simply off-then-restore.
        self.saved_speeds = {}
        for entity_id in tank.option_entities(CONF_PUMP_SPEED_CONTROLS):
            if entity_id.startswith("switch."):
                state = tank.hass.states.get(entity_id)
                if state is not None and state.state in ("on", "off"):
                    self.saved_speeds[entity_id] = (
                        100.0 if state.state == "on" else 0.0
                    )
                continue
            value = tank.read_speed(entity_id)
            if value is not None:
                self.saved_speeds[entity_id] = value

        # Work light first, so you can see what you're doing.
        if tank.cabinet:
            await tank.cabinet.async_mode_started("feed")
        await tank.async_turn("turn_off", tank.option_entities(CONF_WAVEMAKERS))
        await tank.async_turn("turn_off", tank.option_entities(CONF_SKIMMERS))
        # Heaters/ATOs wired for feed mode: snapshot what's running, then
        # hold everything off for the duration.
        aux = tank.option_entities(CONF_HEATERS_FEED) + tank.option_entities(
            CONF_ATOS_FEED
        )
        self.saved_aux = _restorable(tank, aux)
        await tank.async_turn("turn_off", aux)
        feed_speed = tank.values[VALUE_RETURN_PUMP_FEED_SPEED]
        for entity_id in self.saved_speeds:
            if entity_id.startswith("switch."):
                # There is no "slower" for a single-speed pump — feed
                # mode turns it off; the restore brings back its prior
                # state through the verified turn path.
                await tank.async_turn("turn_off", [entity_id])
            else:
                await tank.async_set_speed(entity_id, feed_speed)

        self.stage = FEED_FEEDING
        self.wavemakers_resume_at = now + timedelta(minutes=minutes)
        self.skimmer_resume_at = now + timedelta(minutes=minutes + extra)
        self._schedule()
        self._notify()
        if tank.guard:
            await tank.guard.async_check(fresh=True)

    async def async_cancel(self) -> None:
        """Stop Feeding pressed: restore wavemakers + speeds immediately,
        skimmer still waits a full buffer re-timed from now."""
        if self.stage == FEED_IDLE:
            return
        tank = self.tank
        self._cancel_timers()
        await tank.async_turn("turn_on", tank.option_entities(CONF_WAVEMAKERS))
        await self._async_restore_aux()
        await self._async_restore_speeds()
        if tank.cabinet:
            await tank.cabinet.async_mode_finished("feed")
        self.stage = FEED_SETTLING
        self.wavemakers_resume_at = None
        self.skimmer_resume_at = dt_util.utcnow() + timedelta(
            minutes=tank.values[VALUE_SKIMMER_EXTRA_OFF]
        )
        self._schedule()
        self._notify()

    async def _async_wavemakers_done(self, _now: datetime) -> None:
        self._unsub_wavemakers = None
        await self.tank.async_turn("turn_on", self.tank.option_entities(CONF_WAVEMAKERS))
        await self._async_restore_aux()
        if self.tank.cabinet:
            await self.tank.cabinet.async_mode_finished("feed")
        self.stage = FEED_SETTLING
        self.wavemakers_resume_at = None
        self._notify()

    async def _async_skimmer_done(self, _now: datetime) -> None:
        self._unsub_skimmer = None
        await self.tank.async_turn("turn_on", self.tank.option_entities(CONF_SKIMMERS))
        await self._async_restore_speeds()
        self.stage = FEED_IDLE
        self.wavemakers_resume_at = None
        self.skimmer_resume_at = None
        self._notify()

    async def _async_restore_speeds(self) -> None:
        for entity_id, value in self.saved_speeds.items():
            await self.tank.async_set_speed(entity_id, value)
        self.saved_speeds = {}

    async def _async_restore_aux(self) -> None:
        """Bring held-off heaters/ATOs back on (verified by the watchdog)."""
        await self.tank.async_turn("turn_on", self.saved_aux)
        self.saved_aux = []

    def _schedule(self) -> None:
        self._cancel_timers()
        if self.wavemakers_resume_at is not None:
            self._unsub_wavemakers = async_track_point_in_time(
                self.tank.hass, self._async_wavemakers_done, self.wavemakers_resume_at
            )
        if self.skimmer_resume_at is not None:
            self._unsub_skimmer = async_track_point_in_time(
                self.tank.hass, self._async_skimmer_done, self.skimmer_resume_at
            )

    def _cancel_timers(self) -> None:
        if self._unsub_wavemakers:
            self._unsub_wavemakers()
            self._unsub_wavemakers = None
        if self._unsub_skimmer:
            self._unsub_skimmer()
            self._unsub_skimmer = None

    async def async_restore(
        self,
        stage: str,
        wavemakers_resume_at: datetime | None,
        skimmer_resume_at: datetime | None,
        saved_speeds: dict[str, float],
        saved_aux: list[str] | None = None,
    ) -> None:
        """Rebuild an in-flight sequence after HA restart/reload: overdue
        actions run immediately, future ones are rescheduled. This is a
        capability the blueprint flavor doesn't have (its `delay:` steps die
        with a restart)."""
        if stage == FEED_IDLE:
            return
        self.saved_speeds = dict(saved_speeds)
        self.saved_aux = list(saved_aux or [])
        now = dt_util.utcnow()

        if stage == FEED_FEEDING and wavemakers_resume_at is not None:
            if wavemakers_resume_at <= now:
                await self.tank.async_turn(
                    "turn_on", self.tank.option_entities(CONF_WAVEMAKERS)
                )
                if self.tank.cabinet:
                    await self.tank.cabinet.async_mode_finished("feed")
                stage = FEED_SETTLING
                wavemakers_resume_at = None
            else:
                if self.tank.cabinet:
                    await self.tank.cabinet.async_mode_started("feed", resume=True)
                self.stage = FEED_FEEDING
                self.wavemakers_resume_at = wavemakers_resume_at
                self.skimmer_resume_at = skimmer_resume_at
                self._schedule()
                self._notify()
                if self.tank.guard:
                    await self.tank.guard.async_check()
                return

        if stage == FEED_SETTLING:
            # Aux devices restore at the wavemaker point, which has passed
            # by the time we're settling — catch up if a restart landed in
            # the window between wavemakers-on and the aux restore.
            await self._async_restore_aux()
            if skimmer_resume_at is None or skimmer_resume_at <= now:
                await self.tank.async_turn(
                    "turn_on", self.tank.option_entities(CONF_SKIMMERS)
                )
                await self._async_restore_speeds()
                self.stage = FEED_IDLE
            else:
                self.stage = FEED_SETTLING
                self.skimmer_resume_at = skimmer_resume_at
                self._schedule()
            self._notify()

    @callback
    def async_shutdown(self) -> None:
        self._cancel_timers()


class WaterChangeController(_Notifier):
    """Water change: instant pause of all three device groups; resume runs
    the staged restart (pumps now -> wavemakers +delay1 -> skimmer +delay2).
    Mirrors reef_water_change_mode.yaml, including the safety timeout that
    force-runs the restart if a pause is left on too long."""

    def __init__(self, tank: TankData) -> None:
        super().__init__()
        self.tank = tank
        self.stage = WC_IDLE
        self.wavemakers_restart_at: datetime | None = None
        self.skimmer_restart_at: datetime | None = None
        self.safety_at: datetime | None = None
        # Heaters/ATOs held off for the water change that should come back on
        self.saved_aux: list[str] = []
        self._unsub_wavemakers: Callable[[], None] | None = None
        self._unsub_skimmer: Callable[[], None] | None = None
        self._unsub_safety: Callable[[], None] | None = None

    async def async_pause(self) -> None:
        if self.stage != WC_IDLE:
            return
        tank = self.tank
        # Work light first, so you can see what you're doing.
        if tank.cabinet:
            await tank.cabinet.async_mode_started("water")
        await tank.async_turn("turn_off", tank.option_entities(CONF_RETURN_PUMPS))
        await tank.async_turn("turn_off", tank.option_entities(CONF_WAVEMAKERS))
        await tank.async_turn("turn_off", tank.option_entities(CONF_SKIMMERS))
        # Heaters off before the level drops (an exposed heater can crack);
        # ATO off so the falling level doesn't make it dump fresh water.
        aux = tank.option_entities(CONF_HEATERS_WATER_CHANGE) + tank.option_entities(
            CONF_ATOS_WATER_CHANGE
        )
        self.saved_aux = _restorable(tank, aux)
        await tank.async_turn("turn_off", aux)
        self.stage = WC_PAUSED
        self.safety_at = dt_util.utcnow() + timedelta(hours=SAFETY_TIMEOUT_HOURS)
        self._schedule()
        self._notify()
        if tank.guard:
            await tank.guard.async_check(fresh=True)

    async def async_resume(self) -> None:
        if self.stage != WC_PAUSED:
            return
        tank = self.tank
        self._cancel_timers()
        self.safety_at = None

        # Stage 1: return pump(s) restart immediately — and with the water
        # level back, held-off heaters/ATOs come back on too.
        await tank.async_turn("turn_on", tank.option_entities(CONF_RETURN_PUMPS))
        await self._async_restore_aux()
        # Water change is done — start the cabinet light's off countdown.
        if tank.cabinet:
            await tank.cabinet.async_mode_finished("water")
        now = dt_util.utcnow()
        delay1 = tank.values[VALUE_WAVEMAKER_RESTART_DELAY]
        delay2 = tank.values[VALUE_SKIMMER_RESTART_DELAY]
        self.stage = WC_RESTARTING_WAVEMAKERS
        self.wavemakers_restart_at = now + timedelta(minutes=delay1)
        self.skimmer_restart_at = now + timedelta(minutes=delay1 + delay2)
        self._schedule()
        self._notify()

    async def _async_wavemakers_restart(self, _now: datetime) -> None:
        self._unsub_wavemakers = None
        await self.tank.async_turn("turn_on", self.tank.option_entities(CONF_WAVEMAKERS))
        self.stage = WC_RESTARTING_SKIMMER
        self.wavemakers_restart_at = None
        self._notify()

    async def _async_skimmer_restart(self, _now: datetime) -> None:
        self._unsub_skimmer = None
        await self.tank.async_turn("turn_on", self.tank.option_entities(CONF_SKIMMERS))
        self.stage = WC_IDLE
        self.skimmer_restart_at = None
        self._notify()

    async def _async_restore_aux(self) -> None:
        """Bring held-off heaters/ATOs back on (verified by the watchdog)."""
        await self.tank.async_turn("turn_on", self.saved_aux)
        self.saved_aux = []

    async def _async_safety_fired(self, _now: datetime) -> None:
        """Pause left on too long — force the same staged restart."""
        self._unsub_safety = None
        self.safety_at = None
        self.tank.async_alert(
            f"{self.tank.entry.title or self.tank.slug}: water change auto-resumed",
            f"The water change was left paused for {SAFETY_TIMEOUT_HOURS} hours, "
            "so the pumps have been restarted automatically.",
        )
        await self.async_resume()

    def _schedule(self) -> None:
        self._cancel_timers()
        if self.wavemakers_restart_at is not None:
            self._unsub_wavemakers = async_track_point_in_time(
                self.tank.hass, self._async_wavemakers_restart, self.wavemakers_restart_at
            )
        if self.skimmer_restart_at is not None:
            self._unsub_skimmer = async_track_point_in_time(
                self.tank.hass, self._async_skimmer_restart, self.skimmer_restart_at
            )
        if self.safety_at is not None:
            self._unsub_safety = async_track_point_in_time(
                self.tank.hass, self._async_safety_fired, self.safety_at
            )

    def _cancel_timers(self) -> None:
        for attr in ("_unsub_wavemakers", "_unsub_skimmer", "_unsub_safety"):
            unsub = getattr(self, attr)
            if unsub:
                unsub()
                setattr(self, attr, None)

    async def async_restore(
        self,
        stage: str,
        wavemakers_restart_at: datetime | None,
        skimmer_restart_at: datetime | None,
        safety_at: datetime | None,
        saved_aux: list[str] | None = None,
    ) -> None:
        if stage == WC_IDLE:
            return
        self.saved_aux = list(saved_aux or [])
        now = dt_util.utcnow()

        if stage != WC_PAUSED:
            # Aux devices restore with the return pump, which has already
            # restarted by these stages — catch up if a restart landed in
            # the window between pump-on and the aux restore.
            await self._async_restore_aux()

        if stage == WC_PAUSED:
            if self.tank.cabinet:
                await self.tank.cabinet.async_mode_started("water", resume=True)
            self.stage = WC_PAUSED
            self.safety_at = safety_at
            if safety_at is not None and safety_at <= now:
                await self.async_resume()
            else:
                self._schedule()
                self._notify()
                if self.tank.guard:
                    await self.tank.guard.async_check()
            return

        if stage == WC_RESTARTING_WAVEMAKERS and wavemakers_restart_at is not None:
            if wavemakers_restart_at <= now:
                await self.tank.async_turn(
                    "turn_on", self.tank.option_entities(CONF_WAVEMAKERS)
                )
                stage = WC_RESTARTING_SKIMMER
                wavemakers_restart_at = None
            else:
                self.stage = stage
                self.wavemakers_restart_at = wavemakers_restart_at
                self.skimmer_restart_at = skimmer_restart_at
                self._schedule()
                self._notify()
                return

        if stage == WC_RESTARTING_SKIMMER:
            if skimmer_restart_at is None or skimmer_restart_at <= now:
                await self.tank.async_turn(
                    "turn_on", self.tank.option_entities(CONF_SKIMMERS)
                )
                self.stage = WC_IDLE
            else:
                self.stage = stage
                self.skimmer_restart_at = skimmer_restart_at
                self._schedule()
            self._notify()

    @callback
    def async_shutdown(self) -> None:
        self._cancel_timers()


class TemperatureGuard(_Notifier):
    """Safety net for held-off heaters. While feed mode or a water change
    is holding heaters off, a tank temperature below the "Heater guard
    temperature" number raises an alert — and, unless the restart option
    is switched off, turns the held heaters back on early. The mode itself
    carries on; only the heaters leave its hold list."""

    def __init__(self, tank: TankData) -> None:
        super().__init__()
        self.tank = tank
        self.sensor: str = str(tank.entry.options[CONF_TEMP_SENSOR])
        self.tripped_at: datetime | None = None
        self.last_reading: float | None = None
        self._alerted = False
        self._unsub: Callable[[], None] | None = async_track_state_change_event(
            tank.hass, [self.sensor], self._async_sensor_changed
        )

    @property
    def restarts_heaters(self) -> bool:
        return bool(self.tank.entry.options.get(CONF_TEMP_GUARD_RESTART, True))

    def reading(self) -> float | None:
        """The sensor's value in the system temperature unit (the unit the
        threshold number uses), or None when it can't be read."""
        hass = self.tank.hass
        state = hass.states.get(self.sensor)
        if state is None or state.state in ("unknown", "unavailable"):
            return None
        try:
            value = float(state.state)
        except ValueError:
            return None
        unit = state.attributes.get("unit_of_measurement")
        system = hass.config.units.temperature_unit
        if unit in TemperatureConverter.VALID_UNITS and unit != system:
            value = TemperatureConverter.convert(value, unit, system)
        return value

    def held_heaters(self) -> dict[str, list[str]]:
        """Heaters currently held off, per mode ("feed" / "water")."""
        tank = self.tank
        held: dict[str, list[str]] = {}
        for mode, controller, key in (
            ("feed", tank.feed, CONF_HEATERS_FEED),
            ("water", tank.water, CONF_HEATERS_WATER_CHANGE),
        ):
            heaters = tank.option_entities(key)
            mine = [e for e in controller.saved_aux if e in heaters]
            if mine:
                held[mode] = mine
        return held

    async def _async_sensor_changed(self, _event: Any) -> None:
        await self.async_check()

    async def async_check(self, fresh: bool = False) -> None:
        """Compare the reading to the threshold; `fresh` marks the start of
        a new hold, so an alert-only guard speaks up again."""
        if fresh:
            self._alerted = False
        held = self.held_heaters()
        if not held:
            self._alerted = False
            return
        reading = self.reading()
        if reading is None:
            return
        self.last_reading = reading
        tank = self.tank
        threshold = float(tank.values[VALUE_TEMP_GUARD_MIN])
        if reading >= threshold:
            return
        restart = self.restarts_heaters
        if not restart and self._alerted:
            return
        self._alerted = True
        self.tripped_at = dt_util.utcnow()

        heaters: list[str] = []
        for mine in held.values():
            heaters += [e for e in mine if e not in heaters]
        if restart:
            # Out of the hold lists first (synchronously), so neither a
            # second sensor update nor the mode's own restore re-commands.
            for controller in (tank.feed, tank.water):
                if any(e in heaters for e in controller.saved_aux):
                    controller.saved_aux = [
                        e for e in controller.saved_aux if e not in heaters
                    ]
                    controller._notify()
            await tank.async_turn("turn_on", heaters)

        unit = tank.hass.config.units.temperature_unit
        name = tank.entry.title or tank.slug
        modes = " and ".join(
            "feed mode" if mode == "feed" else "a water change" for mode in held
        )
        labels = ", ".join(tank._device_label(e) for e in heaters)
        message = (
            f"{name} is at {reading:.1f} {unit} — below the {threshold:g} {unit} "
            f"heater guard while {modes} holds the heater off. "
        ) + (
            f"Turned back on: {labels}."
            if restart
            else f"Still off: {labels} — finish up or switch it back on."
        )
        tank.hass.bus.async_fire(
            f"{DOMAIN}_temperature_guard",
            {
                "tank": name,
                "slug": tank.slug,
                "temperature": reading,
                "threshold": threshold,
                "unit": unit,
                "heaters": heaters,
                "restarted": restart,
            },
        )
        from homeassistant.components import persistent_notification

        persistent_notification.async_create(
            tank.hass,
            message,
            title="Reef temperature guard",
            notification_id=f"{DOMAIN}_tempguard_{tank.slug}",
        )
        tank.async_alert(f"{name}: temperature guard", message)
        self._notify()

    @callback
    def async_shutdown(self) -> None:
        if self._unsub:
            self._unsub()
            self._unsub = None


class FeedScheduler(_Notifier):
    """Scheduled feeds: start feed mode at fixed local times every day,
    using the Feed duration slider. A slot is skipped (never queued) when a
    feed or water change is already running, or when the Scheduled feeds
    switch is off. Slots missed while HA was down are not run late."""

    def __init__(self, tank: TankData) -> None:
        super().__init__()
        self.tank = tank
        self.times: list[tuple[int, int]] = []
        self.enabled = True
        self._unsubs: list[Callable[[], None]] = []

    @property
    def next_at(self) -> datetime | None:
        if not self.enabled:
            return None
        return next_feed_time(self.times, dt_util.now())

    @callback
    def async_set_times(self, times: list[tuple[int, int]]) -> None:
        self.times = list(times)
        self._cancel()
        for hour, minute in self.times:
            self._unsubs.append(
                async_track_time_change(
                    self.tank.hass, self._async_fire, hour=hour, minute=minute, second=0
                )
            )
        self._notify()

    @callback
    def async_set_enabled(self, enabled: bool) -> None:
        self.enabled = enabled
        self._notify()

    async def _async_fire(self, _now: datetime) -> None:
        tank = self.tank
        if not self.enabled:
            return
        if tank.feed.stage != FEED_IDLE or tank.water.stage != WC_IDLE:
            _LOGGER.info(
                "%s: scheduled feed skipped — a feed or water change is running",
                tank.slug,
            )
        else:
            await tank.feed.async_start(tank.values[VALUE_FEED_DURATION])
        # Either way "next feed" has moved on.
        self._notify()

    def _cancel(self) -> None:
        for unsub in self._unsubs:
            unsub()
        self._unsubs = []

    @callback
    def async_shutdown(self) -> None:
        self._cancel()


class LightController(_Notifier):
    """Tap-to-run light timer: turn the tank's light group on, optionally
    auto-off after the "Light timer" slider's duration (0 = stay on until
    turned off manually). Tracks the real device states too, so a light
    toggled at the wall or in another card keeps the stage honest."""

    # How long to wait before checking that a commanded on/off actually
    # reached the device. Long enough for slow-polling plug integrations to
    # report back; short enough that a dead plug (e.g. a Tapo that HA has
    # lost) stops showing a phantom "On" within a reasonable time.
    VERIFY_DELAY_S = 15

    def __init__(self, tank: TankData) -> None:
        super().__init__()
        self.tank = tank
        self.stage = LIGHTS_OFF
        self.off_at: datetime | None = None
        self._unsub_timer: Callable[[], None] | None = None
        self._unsub_listener: Callable[[], None] | None = None
        self._unsub_verify: Callable[[], None] | None = None

    @callback
    def async_setup(self) -> None:
        entities = self.tank.option_entities(CONF_LIGHTS)
        if entities:
            self._unsub_listener = async_track_state_change_event(
                self.tank.hass, entities, self._async_member_changed
            )

    def _any_member_on(self) -> bool:
        return any(
            (state := self.tank.hass.states.get(entity_id)) is not None
            and state.state == "on"
            for entity_id in self.tank.option_entities(CONF_LIGHTS)
        )

    def _schedule_verify(self, expect_on: bool) -> None:
        """Confirm the command actually reached the device — if the plug's
        integration is dead (e.g. HA lost a Tapo), the state never changes
        and the card would otherwise lie about being on/off forever."""
        self._cancel_verify()

        async def _verify(_now: datetime) -> None:
            self._unsub_verify = None
            actually_on = self._any_member_on()
            if expect_on and not actually_on and self.stage != LIGHTS_OFF:
                self._cancel_timer()
                self.stage = LIGHTS_OFF
                self.off_at = None
                self.tank.async_drop_claims(self.tank.option_entities(CONF_LIGHTS))
                self._notify()
            elif not expect_on and actually_on and self.stage == LIGHTS_OFF:
                self.stage = LIGHTS_ON
                self.off_at = None
                self.tank.async_drop_claims(self.tank.option_entities(CONF_LIGHTS))
                self._notify()

        self._unsub_verify = async_call_later(
            self.tank.hass, self.VERIFY_DELAY_S, _verify
        )

    def _cancel_verify(self) -> None:
        if self._unsub_verify:
            self._unsub_verify()
            self._unsub_verify = None

    async def async_turn_on(self) -> None:
        tank = self.tank
        await tank.async_turn("turn_on", tank.option_entities(CONF_LIGHTS))
        minutes = tank.values[VALUE_LIGHT_TIMER]
        self._cancel_timer()
        if minutes > 0:
            self.stage = LIGHTS_ON_TIMED
            self.off_at = dt_util.utcnow() + timedelta(minutes=minutes)
            self._schedule()
        else:
            self.stage = LIGHTS_ON
            self.off_at = None
        self._notify()
        self._schedule_verify(expect_on=True)

    async def async_turn_off(self) -> None:
        self._cancel_timer()
        await self.tank.async_turn("turn_off", self.tank.option_entities(CONF_LIGHTS))
        self.stage = LIGHTS_OFF
        self.off_at = None
        self._notify()
        self._schedule_verify(expect_on=False)

    async def _async_timer_fired(self, _now: datetime) -> None:
        self._unsub_timer = None
        await self.async_turn_off()

    async def _async_member_changed(self, _event: Any) -> None:
        """Keep the stage honest when a light is toggled outside the card
        (wall switch, another dashboard, the plug's own button)."""
        any_on = self._any_member_on()
        if not any_on and self.stage != LIGHTS_OFF:
            self._cancel_timer()
            self.stage = LIGHTS_OFF
            self.off_at = None
            self.tank.async_drop_claims(self.tank.option_entities(CONF_LIGHTS))
            self._notify()
        elif any_on and self.stage == LIGHTS_OFF:
            # Turned on externally — reflect it, but don't start a timer the
            # user never asked for.
            self.stage = LIGHTS_ON
            self.off_at = None
            self.tank.async_drop_claims(self.tank.option_entities(CONF_LIGHTS))
            self._notify()

    def _schedule(self) -> None:
        self._cancel_timer()
        if self.off_at is not None:
            self._unsub_timer = async_track_point_in_time(
                self.tank.hass, self._async_timer_fired, self.off_at
            )

    def _cancel_timer(self) -> None:
        if self._unsub_timer:
            self._unsub_timer()
            self._unsub_timer = None

    async def async_restore(self, stage: str, off_at: datetime | None) -> None:
        if stage == LIGHTS_OFF:
            return
        if stage == LIGHTS_ON_TIMED and off_at is not None:
            if off_at <= dt_util.utcnow():
                await self.async_turn_off()
                return
            self.stage = LIGHTS_ON_TIMED
            self.off_at = off_at
            self._schedule()
        else:
            self.stage = LIGHTS_ON
            self.off_at = None
        self._notify()

    @callback
    def async_shutdown(self) -> None:
        self._cancel_timer()
        self._cancel_verify()
        if self._unsub_listener:
            self._unsub_listener()
            self._unsub_listener = None


class CabinetLightController(_Notifier):
    """Cabinet/stand-interior work light: on when a feed or water change
    starts, held on through the mode, off a slider-set delay after the
    LAST active mode finishes ("Cabinet light off delay", 0 = straight
    away, up to an hour). The lights are in the watched set, so a manual
    flip at any point releases the claim — neither the linger timer's
    bookkeeping nor the watchdog pulls the light back after that."""

    def __init__(self, tank: TankData) -> None:
        super().__init__()
        self.tank = tank
        self.off_at: datetime | None = None
        self._active_modes: set[str] = set()
        self._unsub: Callable[[], None] | None = None

    def _entities(self) -> list[str]:
        return self.tank.option_entities(CONF_CABINET_LIGHTS)

    async def async_mode_started(self, mode: str, resume: bool = False) -> None:
        """A feed or water change began — light on, pending off cancelled.

        ``resume=True`` is the restart-restore path: the mode is registered
        (so its finish schedules the linger) but no command is sent — the
        light was already lit at the original start, and re-commanding at
        boot would re-light one the user had since switched off by hand."""
        if not self._entities():
            return
        self._cancel()
        self.off_at = None
        self._active_modes.add(mode)
        if not resume:
            await self.tank.async_turn("turn_on", self._entities())
        self._notify()

    async def async_mode_finished(self, mode: str) -> None:
        """A mode's hands-on phase ended — once no mode is active, start
        the linger countdown (or turn straight off at 0)."""
        if not self._entities():
            return
        self._active_modes.discard(mode)
        if self._active_modes:
            return  # the other mode still wants the light
        minutes = self.tank.values.get(VALUE_CABINET_LIGHT_LINGER, 0)
        if minutes <= 0:
            await self._async_off(dt_util.utcnow())
            return
        self.off_at = dt_util.utcnow() + timedelta(minutes=minutes)
        self._schedule()
        self._notify()

    async def _async_off(self, _now: datetime) -> None:
        self._unsub = None
        self.off_at = None
        await self.tank.async_turn("turn_off", self._entities())
        self._notify()

    def _schedule(self) -> None:
        self._cancel()
        if self.off_at is not None:
            self._unsub = async_track_point_in_time(
                self.tank.hass, self._async_off, self.off_at
            )

    def _cancel(self) -> None:
        if self._unsub:
            self._unsub()
            self._unsub = None

    async def async_restore(self, off_at: datetime | None) -> None:
        """Rebuild a pending linger after an HA restart. A None (the timer
        had fired, or none was running) restores nothing, so a light the
        user turned on since is left alone. An active restored mode also
        wins — its own finish will schedule a fresh linger."""
        if off_at is None or self._active_modes:
            return
        if self.off_at is not None and off_at <= self.off_at:
            return
        self.off_at = off_at
        if off_at <= dt_util.utcnow():
            await self._async_off(off_at)
        else:
            self._schedule()
            self._notify()

    @callback
    def async_shutdown(self) -> None:
        self._cancel()


class PowerLossController:
    """Optional: when the configured mains/UPS power sensor flips back on,
    delay the skimmer's restart so it doesn't foam over from a sudden
    restart. Mirrors reef_skimmer_power_delay.yaml (mode: restart — a new
    power event re-times a pending restart)."""

    def __init__(self, tank: TankData) -> None:
        self.tank = tank
        self._unsub_listener: Callable[[], None] | None = None
        self._unsub_timer: Callable[[], None] | None = None

    @callback
    def async_setup(self) -> None:
        sensor = self.tank.entry.options.get(CONF_POWER_SENSOR)
        if not sensor:
            return
        self._unsub_listener = async_track_state_change_event(
            self.tank.hass, [sensor], self._async_power_changed
        )

    async def _async_power_changed(self, event: Any) -> None:
        new_state = event.data.get("new_state")
        old_state = event.data.get("old_state")
        if new_state is None or new_state.state != "on":
            return
        if old_state is not None and old_state.state == "on":
            return
        # Power restored: (re-)schedule the delayed skimmer restart
        if self._unsub_timer:
            self._unsub_timer()
        restart_at = dt_util.utcnow() + timedelta(
            minutes=self.tank.values[VALUE_POWER_LOSS_DELAY]
        )
        self._unsub_timer = async_track_point_in_time(
            self.tank.hass, self._async_restart_skimmer, restart_at
        )

    async def _async_restart_skimmer(self, _now: datetime) -> None:
        self._unsub_timer = None
        await self.tank.async_turn("turn_on", self.tank.option_entities(CONF_SKIMMERS))

    @callback
    def async_shutdown(self) -> None:
        if self._unsub_listener:
            self._unsub_listener()
            self._unsub_listener = None
        if self._unsub_timer:
            self._unsub_timer()
            self._unsub_timer = None
