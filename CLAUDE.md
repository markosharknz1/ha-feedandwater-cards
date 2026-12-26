# CLAUDE.md — Reef Feed & Water

Context for anyone (or any Claude session) opening this repo.

## What this is

A vendor-agnostic Home Assistant pack for reef tanks, in two flavors that
share one repo:

1. **The integration** (`custom_components/feedandwater/`, domain
   `feedandwater`) — the recommended path, in the HACS default store. One
   config entry per tank; it only ever calls generic HA services
   (`homeassistant.turn_on/off`, `number.set_value`, `fan.set_percentage`)
   against entities the user picks, so any brand works. Ships its own
   Lovelace cards (`lovelace/feedandwater-card.js`, one file, 13 cards).
2. **The YAML flavor** (`blueprints/`, `templates/`, `generate_tank.py`,
   `tanks/`) — the original hand-pasted helpers + blueprints. Kept for
   people who want to own every line. `generate_tank.py <slug> "<Title>"`
   stamps `templates/` into `tanks/<slug>/` using only the `{{SLUG}}` and
   `{{TITLE}}` placeholders; never hand-edit `tanks/`.

User docs: `README.md`, `docs/INTEGRATION.md` (integration), the other
`docs/*.md` (YAML flavor). Release history: `CHANGELOG.md`.

## Integration layout

```
const.py         option keys, number specs, stage names, form section names
config_flow.py   menu flow (tank / light / night / speeds / equipment /
                 maintenance / redsea); tank hardware form in sections,
                 _flatten() keeps entry.options a flat dict
controllers.py   all behavior. TankData (one per entry) + FeedController,
                 WaterChangeController, PowerLossController, LightController,
                 CabinetLightController, TemperatureGuard, FeedScheduler
button/number/sensor/switch/text.py   thin entities over TankData
diagnostics.py   Download diagnostics
frontend.py      serves + registers the card JS (CARD_VERSION cache-buster)
util.py          pure helpers (no HA imports) — unit-tested directly
```

## Rules that have bitten before

- **Every role that `async_turn` commands must be in
  `TankData.watched_onoff_entities()`.** `async_turn` registers a
  watchdog claim; only watched entities can have that claim released by
  a manual override. Miss one and the watchdog fights the user forever
  (found in HACS review, v0.21.0 → fixed v0.22.0).
- **A manual flip always wins; a dropout never does.** A state change
  between two available states without one of our contexts releases the
  claim. Passing through `unavailable` keeps it.
- **Restore never re-commands.** Controller state persists through the
  stage sensors' attributes; on restart, overdue steps run, future ones
  are rescheduled, and anything already in the right state is left alone.
- **Card HTML: every external string goes through `esc()`** before it is
  interpolated into `innerHTML` (also from HACS review).
- `strings.json` and `translations/en.json` must stay byte-identical.
- Bump `CARD_VERSION` (frontend.py) with any card JS change, and
  `manifest.json` `version` every release.
- Sequencing in `controllers.py` mirrors the blueprints; change both or
  neither.

## Testing

```bash
pytest                                  # tests/test_*.py — pure logic, no HA
pip install -r requirements-test.txt
pytest -c pytest-ha.ini                 # tests/ha — integration in a real HA core
```

`tests/ha/conftest.py` fakes the hardware at the service layer (a
`Devices` helper that can make a device dead, drop it offline, or flip it
by hand) and works natively on Windows. New behavior gets a test there.
CI (`.github/workflows/ci.yml`) runs both suites, a card syntax check,
hassfest and the HACS action.

What the suites cannot see: the card in a real dashboard and the config
form as the HA frontend renders it. Check those in a live HA when they
change (card logic can be exercised by loading the JS file in a browser
with a synthetic `hass` object).

## Releasing

HACS installs GitHub **releases**, never `main`. So: bump versions, add a
`CHANGELOG.md` entry, commit, push, wait for CI to go green, then
`gh release create vX.Y.Z`.
