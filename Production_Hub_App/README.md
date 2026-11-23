# Production Hub

Production Hub is the macOS-first backend control plane for ICAS production remotes.
It hosts the API used by the existing browser pages, persists configuration/state,
and provides a desktop admin interface for setup, diagnostics, and health checks.

Camera Control includes Camera Sync (Audience-to-PTZ calibration) and
click-to-frame: click or drag on the Audience view and the Panasonic PTZ makes
one calibrated absolute move. Automatic subject tracking was removed in
November 2026.

## Install

```bash
cd Production_Hub_App
python3 -m venv .venv
source .venv/bin/activate
python3 -m pip install -r requirements.txt
```

The official NDI Runtime 6 must also be installed on the Production Hub Mac.
Production Hub loads that runtime dynamically; the repository and application
bundle do not redistribute it.

## Run

Desktop app plus embedded API:

```bash
cd Production_Hub_App
source .venv/bin/activate
python3 main.py
```

API/background service only:

```bash
cd Production_Hub_App
source .venv/bin/activate
python3 main.py --api-only
```

Development data directory:

```bash
python3 main.py --api-only --data-dir ./dev-data
```

Default API binding is local-only:

```text
http://127.0.0.1:1337
```

## Build And Install The macOS App

Build `Production Hub.app` and update `/Applications/Production Hub.app`:

```bash
python3 Production_Hub_App/scripts/build_macos_app.py --install-deps --install
```

After the first dependency install, you can usually rebuild with:

```bash
python3 Production_Hub_App/scripts/build_macos_app.py --install
```

### Trying a change before it reaches the installed app

There is no separate staging app (Production Hub Dev was removed with PTZ
subject tracking in November 2026). A change is checked like this:

1. `python3 testing/run_end_to_end.py --mode fast` on every edit.
2. To try it on the real rig, build a local bundle without installing it:
   `python3 Production_Hub_App/scripts/build_macos_app.py --no-install`, then
   open `Production_Hub_App/dist/Production Hub.app` when no service is
   running. Quit the installed app first: the two share a single-instance lock
   and the same settings.
3. `python3 testing/run_end_to_end.py --mode quick` (the release gate).
4. `python3 Production_Hub_App/scripts/build_macos_app.py --install`.
5. Restart before the next service, never during one.

Treat the installed `Production Hub.app` as production: it is what runs on a
Sunday, and it should only ever be updated deliberately, between services.

Installed release builds must use the same persistent signing identity every
time. Create the local one once:

```bash
python3 Production_Hub_App/scripts/ensure_codesign_identity.py --create
```

That adds a self-signed `Production Hub Local Signing` certificate to the login
keychain, and every later build picks it up automatically.

Two password prompts follow, and both block until answered. The script itself
prompts once to trust the certificate. Then the **first build** that uses the
key stops with "codesign wants to access key ... in your keychain" — answer it
with **Always Allow**, because plain "Allow" brings the prompt back on every
rebuild. Until it is answered the build produces no output and appears hung. macOS ties a privacy
grant to an application's Designated Requirement; an ad-hoc signature (`-`)
names one exact build, so each rebuild reads as a different application and its
Accessibility, Input Monitoring, Camera, and local-network grants are silently
dropped while System Settings still shows them enabled.

A Developer ID certificate can be used instead, by flag or by
`PRODUCTION_HUB_CODESIGN_IDENTITY`:

```bash
python3 Production_Hub_App/scripts/build_macos_app.py --install \
  --codesign-identity "Developer ID Application: Your Team (TEAMID)"
```

With no identity available the build still succeeds, but warns that the ad-hoc
signature cannot retain permissions across rebuilds.

Never rebuild during a live-verification session: build, install, grant
permissions, then test, in that order, once.

The generated app is written to:

```text
Production_Hub_App/dist/Production Hub.app
```

The build compiles and packages Production Hub's small in-process NDI receiver
bridge automatically. No NDI helper executable or video subprocess is launched.

When `--install` is used, the script replaces the existing app at:

```text
/Applications/Production Hub.app
```

If macOS denies write access to `/Applications`, rerun the same command with
`sudo` or pass a writable destination:

```bash
python3 Production_Hub_App/scripts/build_macos_app.py --install --install-destination ~/Applications
```

## Existing Remote Page URLs

Production Hub serves the current browser pages at:

```text
http://127.0.0.1:1337/remote/index.html
http://127.0.0.1:1337/remote/control.html
http://127.0.0.1:1337/remote/score.html
```

`score.html` now prefers the current Production Hub origin when served from
`/remote/score.html`. It also supports `?api=http://host:port` and the
`icas-score-api-base` localStorage key for manual overrides.

The other current HTML files still contain ICAS hosted defaults. For local
testing, change their API base constants to `http://127.0.0.1:1337` or add the
same base-URL selector pattern.

## Desktop Pages

The desktop UI includes:

- Overview
- Endpoints, with editable endpoint definition JSON
- Automations, with editable automation definition JSON and pause/resume
- Integrations
- Camera Control, including independent NDI/local inputs, bounded video
  diagnostics, Camera Sync calibration, click-to-frame, Panasonic PTZ/lens
  controls, and presets
- Scoreboard, with native row editing, per-row score controls, queue controls,
  local action history, and undo
- Remote Pages
- Data & Storage
- Diagnostics
- Extensions
- Settings

## App Icon

For a Production Hub icon, keep the Apple Icon Composer source at
`Production_Hub_App/Production_hub.icon`. That source keeps the Liquid Glass
layers, translucency, dark appearance, and platform metadata intact.

Qt cannot load that `.icon` folder directly for the live window/menu-bar icon.
The custom runtime and bundle icon now use native `.icns` files only:

```text
Production_Hub_App/assets/ProductionHub.icns
Production_Hub_App/assets/production_hub_icon.icns
```

Recommended workflow:

```text
Production_hub.icon     Apple Icon Composer source
ProductionHub.icns      exported macOS app icon file
```

The macOS build script first looks for `Production_Hub_App/assets/ProductionHub.icns`.
If that file does not exist, it tries to render one from
`Production_Hub_App/Production_hub.icon` using Apple Icon Composer's bundled
`ictool` and macOS `iconutil`.

To generate only the `.icns` file:

```bash
python3 Production_Hub_App/scripts/build_macos_app.py --icon-only
```

If `ictool` cannot open the `.icon` document, the build stops instead of using
the flat PNG fallback. Open the `.icon` in Icon Composer, re-save it, and rerun
the script.

## Application Preferences

Settings now includes preferences for:

- Keeping Production Hub running when the main window is closed
- Showing a macOS menu-bar status icon
- Saving a launch-at-login preference

The close-window behavior and menu-bar icon are active in the desktop app.
Launch-at-login is saved as a preference for now; installing the LaunchAgent
should be done during packaging, when the final app bundle identifier and
executable path are known.

## Compatibility Routes

Implemented routes include:

- `GET /health`
- `GET /active-presentation`
- `GET /presentation/{uuid}`
- `POST /presentation/{uuid}/{index}/trigger`
- `GET /slide-index`
- `GET /thumbnail?uuid=...&index=...`
- `GET|POST /focus?index=...`
- `GET|POST /next`
- `GET|POST /previous`
- `GET|POST /prev`
- `GET /current-base`
- `GET /service_logos`
- `GET /macros`
- `POST /macro`
- `POST /preset`
- `GET /audio/playlists`
- `GET /audio/tracks?playlist=...`
- `POST /audio/trigger`
- `POST /audio/clear`
- `GET /audio/active`
- `GET /auto-show`
- `POST /auto-show`
- `GET /score`
- `POST /score`
- OBS bridge compatibility routes such as `/scene/current`, `/scene/set`,
  `/scene/items`, `/scene/items/apply`, `/obs/look/refresh`, and `/debug`

## Storage

By default, Production Hub stores data in:

```text
~/Library/Application Support/Production Hub/
```

Set `PRODUCTION_HUB_HOME` or pass `--data-dir` to override this. The app creates:

- `config/default_profile.json`
- `config/endpoints.json`
- `config/automations.json`
- `state/runtime_state.json`
- `state/scoreboard.json`
- `logs/production-hub-YYYY-MM-DD.log`
- `backups/automatic/`
- `backups/manual/`

Writes are atomic and existing files are backed up before replacement.

## Phase 1 Video Inputs

The Camera Control page has independent Audience and PTZ video slots. Either
slot can use a discovered NDI source or any local camera/capture device exposed
by Qt Multimedia. Audience defaults to `Production Hub - Audience Cam` over
NDI; PTZ defaults to explicit local-camera selection so Production Hub does not
accidentally grab an unrelated webcam. Once a PTZ capture device is selected
and saved, that input auto-connects at application startup.

Local cameras request macOS Camera permission when Production Hub first tries
to connect (at startup for a saved PTZ input, or after Connect for a newly
selected input). A denial is shown directly in source health instead of leaving
the source in a permanent Starting state, and Camera Control links to the
correct System Settings privacy page.

Performance safeguards are intentional:

- NDI receive and local frame conversion run outside Qt's UI thread.
- Each source has a one-frame broker slot; stale work is replaced, never queued.
- The full NDI stream is continuously drained while preview publication is capped.
- Pixel copying and preview rendering suspend when Camera Control and the
  click-to-frame window are hidden; source health and reconnection continue.
- Audience relocalization sleeps on runtime activity events when neither
  calibration/review nor click-to-frame is in use.
- Preview delivery is capped at 12 fps.
- Video capture is stopped cleanly when Production Hub quits.

## Calibration, Curation, and Relocalization

Camera Control includes a large Camera Sync Marker Review popup. It loads the
latest accepted calibration without requiring live cameras, shows each unique
Audience point beside its mapped PTZ point across eleven structural motor poses,
and lets an operator select the same marker in either image. Markers can be
reversibly excluded/restored; edited maps require explicit approval and prior
approved maps remain available for rollback. The same review is
available through **Tools → Calibrate PTZ Camera to Audience Camera**.

The calibration button first checks illumination and visible detail in both
live feeds. If either feed is missing, dark, or featureless, movement is blocked.
After operator confirmation, the packaged workflow captures a direct reference,
runs the guarded eleven-pose PTZ sweep, restores the recorded starting pose, and
builds the composed synchronization map. The standalone read-only
`scripts/calibrate_camera_views.py` remains available for diagnostics. See
`docs/CAMERA_CALIBRATION_PHASE3.md` for commands, confidence gates, and the
single-plane/parallax limitation.

An approved map also drives an activity-gated latest-frame relocalization worker. It
uses curated landmarks to compensate live Audience-camera drift and reports
Locked, Degraded, Lost, or Error health at `GET /api/camera/calibration`. Only
Locked plus approved reports `motionSafe=true`; no Phase 3 service imports the
Panasonic client or grants camera-motion authority.

## Tests

These tests use the Python standard library `unittest` runner:

```bash
cd Production_Hub_App
python3 -m unittest discover production_hub/tests
```

They cover configuration seeding/backups, endpoint sequencing, automation
cooldown/debounce behavior, audio normalization, OBS look rule mapping,
Panasonic CGI URL construction, VISCA parsing/mapping/responses, and scoreboard
revision conflict handling. Phase 2 tests also cover frame supersession,
subject association, selection persistence, empty-room scene-region setup, and
safe configuration defaults.
