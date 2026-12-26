# Reef Feed & Water integration (HACS install)

The integration is the recommended way to install this pack: no YAML
pasting, no blueprints, no Python — add it via HACS, fill in one form per
tank, and every helper, automation behavior, and sensor is created for
you. The [manual YAML flavor](INSTALL.md) remains available if you prefer
hand-editable configuration.

## Install

1. **HACS** — search for **Reef Feed & Water** (it is in the HACS default
   store, no custom repository needed), download it and restart HA.
   Needs Home Assistant 2024.8 or newer.
2. **Settings > Devices & Services > + Add Integration** — search
   "Reef Feed & Water".
3. **Step 1 — identity**: tank name (shown on dashboards) and slug (the
   entity_id prefix, e.g. `reef` → `button.reef_start_feed`). Lowercase
   letters/digits/underscores, starting with a letter.
4. **Step 2 — hardware**: pick your entities. The form is grouped into
   sections; only **Pumps & skimmer** is open to begin with, the rest are
   optional and stay folded until you want them:
   - **Pumps & skimmer** — Wavemaker(s), Skimmer(s) and Return pump(s)
     accept any `switch` or `fan` entities, any brand. Optionally add
     return-pump speed controls (enables the feed-mode speed drop with
     automatic save/restore).
   - **Heaters & ATO** — devices to hold off while feeding and/or during
     a water change (picked separately per mode), plus the temperature
     guard (see below).
   - **Lighting** — a tap-to-run light timer and a cabinet work light.
   - **Monitoring & extras** — extra pumps for the Speed card, devices
     for the Equipment card, a mains/UPS `binary_sensor` (enables the
     power-loss skimmer restart delay) and the tank volume.
   - **Phone alerts** — who to tell when the tank needs you.

Repeat once per tank — every tank's entities are prefixed with its own
slug, so nothing collides.

**Practicing first?** Add HA's built-in **Demo** integration to get fake
switches, wire a practice tank at them, then later open the tank's
**Configure** (options) dialog and swap in your real hardware — settings
sliders and history are kept.

## What one tank gives you

Everything the YAML flavor's helpers + blueprints provided, as native
entities on a single device (`<slug>` = your slug):

| Entity | Purpose |
|---|---|
| `button.<slug>_start_feed` | Timed feed using the Feed duration slider |
| `button.<slug>_feed_until_stop` | Feed at max duration — tap Stop Feeding when done |
| `button.<slug>_stop_feed` | Early cancel: wavemakers/pump restore now, skimmer still waits its buffer |
| `button.<slug>_start_water_change` | Instant pause of pumps, wavemakers, skimmer |
| `button.<slug>_resume_water_change` | Staged restart: pump now → wavemakers +delay → skimmer +delay |
| `button.<slug>_log_water_change` | Stamp the last-water-change timestamp |
| `sensor.<slug>_feed_stage` | `idle` / `feeding` / `settling` (+ resume times as attributes) |
| `sensor.<slug>_water_change_stage` | `idle` / `paused` / `restarting_wavemakers` / `restarting_skimmer` |
| `sensor.<slug>_last_water_change` | Timestamp of the last logged change |
| `sensor.<slug>_device_off_durations` | Off-duration table for the tracked-devices list |
| `number.<slug>_feed_duration` etc. | The settings sliders |
| `text.<slug>_tracked_devices` | Comma-separated entity_ids for the off-duration table |

Tanks with **lights** configured (optional hardware field — e.g. stand
lights on a smart plug) additionally get:

| Entity | Purpose |
|---|---|
| `button.<slug>_lights_on` | Turn the light group on; auto-off after the Light timer |
| `button.<slug>_lights_off` | Turn them off (or end a running timer early) |
| `number.<slug>_light_timer` | Minutes until auto-off — **0 = stay on until you tap off** |
| `sensor.<slug>_light_stage` | `off` / `on` / `on_timed` (+ the scheduled off time) |

Every tank also gets **scheduled feeds**:

| Entity | Purpose |
|---|---|
| `text.<slug>_feed_schedule` | Daily feed times, 24-hour, comma-separated — e.g. `08:00, 18:30`. Empty = no schedule |
| `switch.<slug>_scheduled_feeds` | Pause the schedule without losing the times |

At each time, feed mode starts with the Feed duration slider's value. A
slot is skipped (not queued) if a feed or water change is already running,
and slots missed while HA was down are not run late. Both are editable in
the tank card's ⚙ drawer, and the card shows the next scheduled feed.
`sensor.<slug>_feed_stage` carries `schedule` and `next_scheduled_feed`
attributes.

Tanks with a **temperature sensor and at least one heater role** get the
**heater guard**:

| Entity | Purpose |
|---|---|
| `number.<slug>_temp_guard_min` | Heater guard temperature (default 24 °C / 75 °F) |

While feed mode or a water change is holding a heater off, a reading below
this raises an alert (phone alert, HA notification and a
`feedandwater_temperature_guard` event) and turns the held heater(s) back
on early; the mode itself carries on. **If your heater sits where the
water level drops during a water change, switch off "Guard turns held
heaters back on"** in the Heaters & ATO section — a heater running dry can
crack — and the guard will only alert you.

**Phone alerts** (optional, pick targets under Phone alerts — the Home
Assistant app shows up as `notify.mobile_app_<your phone>`) are sent for:
a device that still hasn't obeyed after two watchdog retries (for example
a heater that didn't come back on), the heater guard tripping, and a water
change left paused until the 2-hour safety restart.

The feed and water-change sequences also **survive HA restarts** — an
in-flight sequence is recovered on startup (overdue steps run immediately,
future ones are rescheduled), which the blueprint flavor's `delay:` steps
can't do.

## Dashboard: the bundled cards (recommended)

The integration ships **three** Lovelace cards — no YAML, no
placeholders, no manual resource registration. Add a card to any
dashboard view and search for "Reef Feed & Water" in the picker:

| Card | What it shows |
|---|---|
| **Reef Feed & Water** (`custom:feedandwater-card`) | The main control: one compact row per tank — status dot, live countdowns, pump-speeds line, and contextual chips (Feed / Until I Stop / Water Change / Lights). ⚙ per row opens the settings drawer. |
| **Reef Feed & Water — Device Tracker** (`custom:feedandwater-devices-card`) | The off-duration table per tank, with the tracked-devices list editable right on the card. |
| **Reef Feed & Water — Lights** (`custom:feedandwater-lights-card`) | Dedicated light control per tank with the auto-off **timer slider front and center** (0 = stay on until turned off) and a live countdown. Shows only tanks that have lights configured. |

All three discover tanks automatically and need zero config:

```yaml
type: custom:feedandwater-card          # or -devices-card / -lights-card
```

Optional config (each card's visual editor provides these as form
fields — a title box and tank checkboxes):

```yaml
type: custom:feedandwater-card
title: Fish Room        # heading above the tank rows
tanks: [reef, frag]     # limit to specific tank slugs (default: all tanks)
```

**One card per tank?** Add the same card several times and tick a single
tank in each one's editor (or set `tanks: [reef]` etc.) — handy for
Sections-layout dashboards where each tank gets its own grid slot.

**YAML-mode dashboards only** (`lovelace: mode: yaml` in
configuration.yaml — if you don't know what that is, you're not using
it): the automatic resource registration can't reach YAML-mode resource
lists, so declare it yourself:

```yaml
lovelace:
  mode: yaml
  resources:
    - url: /feedandwater/feedandwater-card.js
      type: module
```

## Dashboard: stock-card snippets (alternative)

If you'd rather compose from stock HA cards (more customizable, more
work), the same compact design as plain YAML. Replace `<slug>` and the
title, paste into a Lovelace view:

```yaml
type: vertical-stack
cards:
  - type: markdown
    content: >
      {% if is_state('sensor.<slug>_feed_stage', 'feeding') %}
      🔵 **<Tank Title> — Feeding** · wavemakers resume {{ relative_time(as_datetime(state_attr('sensor.<slug>_feed_stage','wavemakers_at'))) }}
      {% elif is_state('sensor.<slug>_feed_stage', 'settling') %}
      🟡 **<Tank Title> — Settling** · skimmer resumes {{ relative_time(as_datetime(state_attr('sensor.<slug>_feed_stage','skimmer_at'))) }}
      {% else %}
      🟢 **<Tank Title> — Idle**
      {% endif %}
  - type: horizontal-stack
    cards:
      - type: conditional
        conditions:
          - entity: sensor.<slug>_feed_stage
            state: idle
        card:
          type: button
          name: Start Feed
          icon: mdi:food-drumstick
          tap_action:
            action: call-service
            service: button.press
            target: {entity_id: button.<slug>_start_feed}
      - type: conditional
        conditions:
          - entity: sensor.<slug>_feed_stage
            state: idle
        card:
          type: button
          name: Until I Stop
          icon: mdi:infinity
          tap_action:
            action: call-service
            service: button.press
            target: {entity_id: button.<slug>_feed_until_stop}
      - type: conditional
        conditions:
          - entity: sensor.<slug>_feed_stage
            state_not: idle
        card:
          type: button
          name: Stop Feeding
          icon: mdi:stop-circle-outline
          tap_action:
            action: call-service
            service: button.press
            target: {entity_id: button.<slug>_stop_feed}
```

```yaml
type: vertical-stack
cards:
  - type: markdown
    content: >
      {% if is_state('sensor.<slug>_water_change_stage', 'paused') %}
      🔵 **<Tank Title> — Water Change Paused** · tap Resume when done
      {% elif is_state('sensor.<slug>_water_change_stage', 'restarting_wavemakers') %}
      🟡 **<Tank Title> — Resuming** · wavemakers restart {{ relative_time(as_datetime(state_attr('sensor.<slug>_water_change_stage','wavemakers_at'))) }}
      {% elif is_state('sensor.<slug>_water_change_stage', 'restarting_skimmer') %}
      🟠 **<Tank Title> — Resuming** · skimmer restarts {{ relative_time(as_datetime(state_attr('sensor.<slug>_water_change_stage','skimmer_at'))) }}
      {% else %}
      🟢 **<Tank Title> — Idle**
      {% endif %}
  - type: conditional
    conditions:
      - entity: sensor.<slug>_water_change_stage
        state: idle
    card:
      type: button
      name: Start Water Change
      icon: mdi:water-sync
      tap_action:
        action: call-service
        service: button.press
        target: {entity_id: button.<slug>_start_water_change}
  - type: conditional
    conditions:
      - entity: sensor.<slug>_water_change_stage
        state: paused
    card:
      type: button
      name: Resume (Staged Restart)
      icon: mdi:play-circle-outline
      tap_action:
        action: call-service
        service: button.press
        target: {entity_id: button.<slug>_resume_water_change}
```

Settings view (sliders live here, off the main multi-tank screen):

```yaml
type: entities
title: "<Tank Title> — Settings"
show_header_toggle: false
entities:
  - number.<slug>_feed_duration
  - number.<slug>_return_pump_feed_speed
  - number.<slug>_skimmer_extra_off
  - type: divider
  - number.<slug>_wavemaker_restart_delay
  - number.<slug>_skimmer_restart_delay
  - number.<slug>_power_loss_delay
  - type: divider
  - sensor.<slug>_last_water_change
  - number.<slug>_last_water_change_volume
  - type: divider
  - text.<slug>_tracked_devices
```

Tracked-devices table (the bundled **Device Tracker card** above does
this with zero YAML — this snippet is the stock-card equivalent):

```yaml
type: markdown
content: >
  {% set devices = state_attr('sensor.<slug>_device_off_durations', 'devices') %}
  {% if not devices %}
  _No devices being tracked yet — add entity_ids to the Tracked devices field._
  {% else %}
  | Device | Status | Off For |
  |---|---|---|
  {% for d in devices %}
  | {{ d.name }} | {{ '🔴 OFF' if d.state == 'off' else '🟢 ON' if d.state == 'on' else d.state }} | {{ d.off_minutes ~ ' min' if d.state == 'off' else '—' }} |
  {% endfor %}
  {% endif %}
```

## Reporting a problem

Open the tank under **Settings > Devices & services > Reef Feed & Water**,
choose **⋮ > Download diagnostics**, and attach the file to a
[new issue](https://github.com/markosharknz1/ha-feedandwater-cards/issues/new/choose).
It records how the tank is wired, what each device is reporting, where
each sequence is up to and what the watchdog has commanded. Phone alert
targets are left out.

## Notes

- The water-change safety timeout (force-runs the staged restart if a
  pause is left on) is fixed at 2 hours in this version.
- The power-loss skimmer delay runs only if you picked a power sensor;
  there's no dedicated countdown sensor for it yet.
