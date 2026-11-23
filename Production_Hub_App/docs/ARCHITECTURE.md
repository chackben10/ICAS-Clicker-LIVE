# Architecture

Production Hub is organized around four shared primitives:

- Validated configuration and durable runtime state
- Integration services with health reporting
- Endpoint definitions and action execution
- Automation definitions and safety gates

Browser pages, automations, and future device modules should call endpoints or
the endpoint action engine rather than reaching into integrations directly.

## Package Map

```text
production_hub/
  app/                 bootstrap, lifecycle, CLI entry
  api/                 embedded FastAPI server and compatibility routes
  ui/                  PySide6 desktop admin interface
  core/config/         typed config, defaults, atomic repositories
  core/endpoints/      endpoint registry and sequential executor
  core/automation/     definitions, cooldowns, debounce, engine
  core/health/         health status models and monitor
  core/logging/        structured JSON logs
  integrations/        ProPresenter, OBS, Panasonic, VISCA, scoreboard, MIDI
  video/               bounded NDI/local capture, frame broker
  tracking/            PTZ geometry and click-to-frame (calibrated absolute moves)
  calibration/         alignment, curation registry, live relocalization, confidence gates
  native/ndi_receiver/ narrow bridge to the installed official NDI runtime
  state/               runtime state repository
```

## Video Pipeline

```text
Audience: NDI or local ─┐
                        ├─> one-frame broker ─> throttled Qt previews
PTZ: NDI or local ──────┘          │
                                   ├─> bounded Qt recording/replay pipeline
                                   └─> latest-only Apple Vision worker
                                                 │
                                                 └─> overlays + subject selection

Audience preview ─> normalized semantic polygons (Stage / Front / Altar / Custom)
                         └─> validated config + read-only regions API

Standalone calibration CLI ─> multi-frame SIFT correspondence models
                             └─> consensus cluster + MAGSAC homography
                                  └─> immutable JSON and visual review artifacts

Approved marker atlas ─> latest-only low-rate relocalization worker
                       ├─> Locked / Degraded / Lost fail-closed health
                       ├─> live marker positions + read-only API
                       └─> calibration-reference scene planes projected into live video

Live Stage subjects + semantic regions ─> pure framing engine
                                      └─> shadow recommendation
                                           └─> runtime-only safety supervisor
                                                └─> bounded absolute Panasonic commands
```

The native bridge isolates the NDI C ABI from Python and is built into the app
bundle. The official NDI runtime remains a system dependency. NDI discovery,
receive, pixel copying, local capture conversion, encoding, and decoding run in
native or worker contexts rather than the Qt UI thread. The UI only submits
prepared frames to Qt Multimedia. Consumers poll immutable frame snapshots;
producers replace the one pending frame instead of accumulating latency.

Video configuration is backward-compatible because older profiles receive the
typed `VideoConfig` defaults when the field is absent. Each logical slot stores
its source type plus independent NDI and local identifiers, so switching source
types does not discard the previous selection. `CameraSyncConfig` (profile key
`camera_tracking`, kept from when it also held subject tracking) holds the
relocalization settings and the click-to-frame box size and arrival tolerance;
settings saved by the removed subject tracking are ignored on load.

Click-to-frame is the only PTZ automation: one calibrated absolute pan/tilt
(and, for a dragged box, zoom) command per operator click. Subject tracking,
person detection and scene regions were removed in November 2026.

The guarded Phase 3 calibration capture remains a separate process. Generated
maps are immutable; reversible review sidecars hold exclusions and approval,
and an active-map manifest provides rollback. Runtime relocalization consumes
only an approved map, uses the shared one-frame broker, and publishes immutable
health snapshots. Any stale frame, weak fit, or reference mismatch blocks
future motion consumers by setting `motionSafe=false`.

Relocalization has a multi-owner runtime activity gate: it sleeps without
polling frames unless a calibration/review workflow or click-to-frame is open.
The video service excludes idle analysis from its output-activity calculation,
so NDI/local capture can suspend pixel conversion while receivers remain
healthy. Click-to-frame refuses to move the camera on a stale Audience frame or
an unlocked calibration.

## First Version Boundaries

This milestone creates a maintainable foundation and the compatibility backend
for existing browser pages. It intentionally keeps profile switching, keychain
storage, advanced QR generation, and rich per-integration editors as next-layer
work, while the data model is prepared for them.
