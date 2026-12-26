# Changelog

Notable changes per release. Releases before 0.24.0 are described on the
[GitHub releases page](https://github.com/markosharknz1/ha-feedandwater-cards/releases).

## 0.24.0

Needs Home Assistant 2024.8 or newer (the setup form now uses sections).

### Added
- **Scheduled feeds.** Daily feed times per tank (`text.<slug>_feed_schedule`,
  e.g. `08:00, 18:30`) with a `switch.<slug>_scheduled_feeds` on/off that
  keeps the times. Editable in the tank card's ⚙ drawer; the card shows
  the next scheduled feed. A slot is skipped while a feed or water change
  is running.
- **Heater guard.** Pick a tank temperature sensor: if the tank drops below
  the new Heater guard temperature while a mode is holding a heater off,
  you are alerted and the heater is turned back on early. The restart can
  be switched off (alert only) for heaters that sit where the water level
  drops.
- **Phone alerts.** Choose notify targets per tank. Alerts go out for a
  device that still hasn't obeyed after two watchdog retries, the heater
  guard tripping, and a water change left paused until the 2-hour safety
  restart.
- **Diagnostics download** for bug reports (wiring, device states, sequence
  state, watchdog state; alert targets redacted).
- Issue templates for bug reports and feature requests.

### Changed
- The tank hardware form is grouped into collapsible sections: Pumps &
  skimmer, Heaters & ATO, Lighting, Monitoring & extras, Phone alerts.
  Sections that already have something in them open by default. Existing
  tanks keep all their wiring.
- The mains/UPS power sensor can now be cleared when rewiring a tank
  (previously the old pick came back).

### Development
- A second test suite loads the integration into a real Home Assistant
  core and runs feed mode, water changes, the watchdog, restart recovery,
  the config flow and the features above; CI runs it on every push.
