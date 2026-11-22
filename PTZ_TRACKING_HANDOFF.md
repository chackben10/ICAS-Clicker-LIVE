# PTZ tracking: state of the work (handoff for Claude and Codex)

Last updated 2026-10-26 by Claude. Read this before touching PTZ tracking.

## Repository layout (decided by the user)

- Exactly two worktrees:
  - `main` at `/Users/icas/Github/ICAS-Clicker-LIVE`
  - `dev` at `/Users/icas/Github/ICAS-Clicker-LIVE-dev` (branch `dev`)
- All in-progress PTZ work goes on `dev` (or a branch off it) until the user
  merges it into main. Don't create more worktrees.
- `dev` = the former Codex worktree (`~/.codex/worktrees/41e7`), committed
  as `1b66138` on top of `06044ad`. main's `f76b88f` ("improved PTZ subject
  tracking") was a **separate, parallel** tracking line.
- **2026-11-22: `dev` was merged into main** (the user's call: "bring in the
  ptz tracking things"). How it was resolved:
  - The tracking itself is dev's: `velocity_controller.py`,
    `target_lock.py`, `ptz_automation.py`, `framing.py`, the harness.
    main's parallel versions of those were dropped, with their tests
    (`test_safe_zone_tracking`, `test_single_subject_reacquisition`,
    `test_tracking_watchability`, `test_walker_pursuit`): safe-zone
    pursuit, `_WalkerVelocity`, `_SingleSubjectMemory` (appearance-based
    reacquisition), the front-of-stage medium shot, `decision_rate()`.
  - main's switch stays: the saved "Improved subject tracking" setting
    (on by default) turns dev's refinements on in Dev **and the release**,
    and off falls back to the original tracking mid-service. dev's
    "Dev launcher only" gating is gone.
  - main's detection guards stay, in front of dev's tracking: the
    drum-kit pose check (`pose_is_person`) and the conservative pose merge
    (now carrying body anchors), stage-fitted Audience windows, and the
    clothing-colour check on a lone-track handoff (`association.py`). Their
    surviving tests are in `test_detection_guards.py`.
  - With the setting on, poses now go through the conservative merge,
    which dev's tracking was not tuned with live.
- **`dev` is the only experimental branch** (user rule). Don't create
  side branches such as WIP branches; commit unfinished PTZ work to `dev`
  and say in the commit and here what isn't verified yet.
- `dev` now carries the new pursuit controller and variable rate. It passes
  every test but hasn't been tried on the real camera yet. See "Current
  work" below.

## Running Production Hub Dev from `dev`

Launch it from Terminal, with the framework Python:

    cd /Users/icas/Github/ICAS-Clicker-LIVE-dev
    /Library/Frameworks/Python.framework/Versions/3.12/bin/python3 Production_Hub_App/main.py

Or double-click `Launch Production Hub Dev.command`; it now prefers the
framework Python.

- Don't launch it from an agent's shell. macOS then charges the privacy
  permissions to the agent's app (Claude/Codex). The camera permission comes
  back "undetermined" and the PTZ local camera fails, hitting a separate
  crash: `local_camera_source.py:194` passes a lambda to
  `QCoreApplication.requestPermission`, which PySide6 rejects. That bug is
  also on main and not yet fixed.
- A bare `python3` lacks `httpx` and the other requirements.
- Quitting: the AppleScript `quit` is often ignored (the app hides to the
  tray). Agents used SIGTERM on the `--production-hub-dev-child` process,
  only after confirming `/api/camera/automation` showed `armed: false`.
- Audience Cam arrives over NDI as
  `ICASS-MAC-MINI-2.LOCAL (Production Hub - Audience Cam)`, published from
  the OBS Mac by the Video-to-NDI app. The receiver bridge is
  `Production_Hub_App/.build/native/libProductionHubNDI.dylib` (git-ignored;
  present in the dev worktree).
- The Dev process shares
  `~/Library/Application Support/Production Hub/config/default_profile.json`
  with the production app. Editing the profile changes production too.

## Committed on `dev` (in `1b66138`)

- **Diagnostic recording button never enabled.** Video services start
  lazily, after the diagnostics group is built, and nothing re-enabled the
  buttons. Fixed with `CameraControlPage._refresh_recording_controls`. The
  "Qt Multimedia could not initialize" notice now appears only after a
  real failure. Main has the same bug.
- **Diagnostic recorder hidden.** The section was built but never added to
  the page. It now shows on the camera page in Dev only (gated on
  `ptz_automation.tracking_refinements_enabled`).
- **Launcher Python.** `Launch Production Hub Dev.command` prefers the
  framework Python.
- Tests: three new ones in `testing/tests/unit/test_video_phase1.py`.

The recorder delivers about 10 frames/s even when `recording_fps` says 30.
The MP4 is stamped 30 fps, so it plays about 3x fast. Align it by frame
count over the manifest's `started_at`/`ended_at`, or by camera motion (see
tools below). The profile's `recording_fps` was put back to 10.

## What the live recordings showed

Two Dev sessions were recorded on 2026-10-11, with telemetry polled at 10 Hz
from `/api/camera/tracking` and `/api/camera/automation`. Annotated video:
`testing/benchmarks/outputs/ptz-debug-20261011-140345.mp4`, plus
`ptz-telemetry-*.jsonl` in the same folder. These outputs are git-ignored
and exist only on this Mac.

Note: `decision.targetBounds` is in **reference (Audience map)
coordinates**, not PTZ image coordinates; `framing.py` converts it with
`ptz_rect_to_reference`. Use the PTZ `subjects[].bounds` for on-screen
analysis.

| # | Symptom (live) | Root cause found |
|---|---|---|
| 1 | Two people split to opposite sides; the camera whip-pans 3,000 units to one side wall, then the other (run E, 21:10:57) | `ptz_automation.py`, partial-group branch of `_send_continuous_command`: with `widen_before_recentering` the speed command steers on `_subject_union(ptz_snapshot)`, i.e. **only the visible person**, against the correct composed `desired_pose` (the midpoint). **Fixed on dev:** Dev steers on `decision.live_subject_bounds` (whole group); a clipped group member no longer forces a hard pan (groups widen instead). |
| 2 | Walker reaches the frame edge every 10-15 s; camera crawls 6-60 units/0.1 s | At sermon zoom the AW-HE120 already slows pan (measured: speed 26 ≈ 390 units/s at zoom 3500 vs 2,800 at 2238). Dev's `continuous_pan_max_speed=26` plus `image_motion_scale` slowed it a **second** time, to ≈0.23 frame/s or less. A walker needs ~0.5-1 frame/s. |
| 3 | Camera keeps panning the wrong way ~1 s after the subject turns | Speed slew limit (18/s) also limits **braking**; `_predicted_error` zeroes the target rather than reversing. |
| 4 | Lost speaker for 10-12 s after walking off the edge (run D, 21:05:48) | The handoff followed the right person, but: (a) speed as in #2; (b) never widened (zoom held ~3516); (c) hit `audience_handoff_max_seconds=8` and held; (d) the guard rejects any Audience-reported reversal. |
| 5 | Speaker stepped down off the platform; only the top of the head visible at the bottom for 10 s (run D, 21:06:54) | Tilt barely moves (speed ~3 for 150-unit errors). The detector can't see a person from a head sliver. Widening on loss would have recovered it. |
| 6 | Two-person zoom hunt: 7 reversals / 1,470 units in 40 s; one person clipped at the edge (first recording, 20:49:34) | Portrait group composition fills `group_maximum_width_occupancy=0.92` with only a 0.015 edge margin. Box jitter flips between "zoom in" and "touches edge → widen". **On dev:** Dev never tightens while anyone is within 8% of a side edge. |
| 7 | "PTZ analysis 0.9/s" right after arming | Display only: the rate estimate warms up. The real rate was 4/s. **Fixed on dev:** the readout averages only the last 3 s. |

## Rate (user decisions)

- The user allows more than 4 analyses/s if it makes tracking fluid.
  **ProPresenter on the same Mac has priority.**
- **Variable rate, implemented on dev (Dev app only, while armed).**
  - PTZ analysis runs at 12/s while anything moves, or the subject is more
    than 25% off centre, or an escape or a reacquisition is running. It
    returns to the configured `analysis_fps` (4) after 1.5 s of calm.
  - The decision loop follows the same rate. Audience stays at 4/s.
  - Code: `PtzAutomationService._update_analysis_rate`,
    `PersonTrackingService.set_analysis_rate` / `analysis_rate`.
- **Measured cost** (`testing/tools/ptz_debug/vision_cost.py` on the
  recorded PTZ video): 6.3 ms CPU (11 ms wall) per analysis. That's 3% of
  one core at 4/s and 8% at 12/s, on a 10-core Mac. ProPresenter was at
  ~110% CPU / 495 MB at the time. Not yet measured: Vision's GPU/ANE use
  next to ProPresenter's rendering, live.
- Simulator, fixed rates vs adaptive: 4/s = 60, 8/s = 100, 12/s = 100,
  adaptive = 100 (fast 65% of the time in these motion-heavy cases).
- Earlier finding (memory): at 8/s, look-alikes crossing swapped IDs in
  main's twin scenarios. dev has no twin scenarios. Add one before shipping
  a higher rate.

## Current work on `dev` (not yet live-tested)

1. **Measured AW-HE120 speed model** copied unchanged from main:
   `Production_Hub_App/production_hub/integrations/panasonic_awp/speed_model.py`.
2. **Realistic stage simulation.**
   - `SimulatedPanasonic(measured_rates=True)` moves at the measured
     *picture speed* (frames/s per speed step and zoom), in the harness
     geometry's units. The harness sweep's frame is ~4x narrower in motor
     units than the real camera's at telephoto (432 vs measured 1,734
     pan units at zoom 3450; the live calibration says 2,798, i.e. inflated
     as noted in memory). So the old linear 2,600 units/s motor made
     telephoto pursuit look far easier than reality.
   - Only `stage_simulation.DelayedPanasonic` opts in. The golden recording
     and other harness tests keep the linear motor and still pass.
3. **New Dev pursuit** (`SmoothPtzVelocityController._pursue`, used only
   when `responsive_tracking`, i.e. Dev):
   - Works in picture speed (frames/s) and converts through `speed_model`.
   - Feed-forward on the subject's own motion: image velocity between two
     real detections (timed by `frame_captured_monotonic`, passed in as
     `observed_at`) plus the camera's motion over the same window, measured
     from its reported pose. Using the speed model for that caused limit
     cycles when the model was off.
   - The subject's speed counts only after two agreeing readings. A jump of
     more than 0.25 frame is a re-detection; speed is capped at 1 frame/s.
   - Centring gain 1.6/s with nothing inside the hold band. Adaptive per-axis
     gain halves on oscillation and recovers over ~6 s.
   - Accelerates at 2.4 frames/s², brakes and reverses at 6 frames/s².
   - Single subject: an edge-clipped box counts as further out. Head low with
     body off the bottom → tilt down. Headroom rule: a head within 4% of the
     top (predicted for a rising head) tilts up to 7% clearance.
   - Escape widening:
     - Triggered by a centre or an edge heading out of frame, starting at
       full widening speed.
     - At most 320 zoom units per episode.
     - No zoom-in mid-stride or while anyone is within 8% of a side edge.
     - Zoom-in restore speed scales with the distance left to go.
   - Audience recovery: motor error → picture speed via geometry
     `frame_spans`, capped at 0.6 frames/s.
4. **Handoff** (Dev only, `ptz_automation.py`):
   - Widens to ~1.6x the field of view at loss (`_HANDOFF_WIDENING`).
   - `_guard_audience_handoff(audience_fresh=...)`: while the Audience
     camera has a fresh (non-coast) match of the lock, it follows reversals
     and the time and travel limits restart. Stale or coasting estimates
     still face every limit.
   - Bug fix: the handoff anchor was the raw motor pose at the last PTZ
     sighting, usually with the person at the frame edge, so recovery fell
     short by up to half a frame. `_centred_motor_pose` corrects it.
   - Partial group steering fix (#1 above).
5. **Variable analysis rate** (see Rate above).

Stage motion matrix, 228 cases, realistic camera, `--counts 1,2,3`:

| Build | 4/s | 8/s | adaptive 4↔12 |
|---|---|---|---|
| `dev` at 1b66138 (Codex version) | 26 | 26 | – |
| `dev` now | 60 | 100 | 100 |

- Remaining failures:
  - Fast walks (3-5 body widths/s) leaving the harness's calibrated sweep
    (x 0.30-0.70). A harness limit: pose_for_target raises outside coverage.
  - Separate/regroup (0/12): the sim splits a pair to both edges within
    0.25 s.
  - Some reversal-with-delay cases.
- Tests:
  - All 213 PTZ unit tests pass, plus 8 new ones in
    `testing/tests/unit/test_dev_pursuit_and_variable_rate.py`.
  - `run_end_to_end.py --mode fast`: 522 passed.
  - Golden (release path) unchanged.
- Rewritten tests (old-controller tuning → intent; review these):
  - `test_edge_pursuit_reaches_higher_speeds_and_only_widens`: was
    "...without_changing_zoom", which pinned exact speeds 44/32.
  - `test_small_corrections_stay_gentle_and_stop`: was "Dev must equal
    release".
  - `test_recorded_telephoto_range_stays_within_a_followable_picture_speed`:
    was "AW offset ≤ 26 and Dev == release". That cap is exactly what
    couldn't follow a walker.
  - `test_stage_tracking_suite.py` motor tests now compare against the
    measured-rate camera, plus a new picture-speed test.

Next steps:

1. **Live staging test** in Production Hub Dev on this branch (quit the
   production app first; they share ports and the camera). Record with the
   diagnostic recorder plus `ptz_telemetry_logger.py`, then use
   `align.py` + `annotate.py`.
2. Check CPU/GPU next to ProPresenter during a moving test. Look for
   press-to-cue impact as AGENTS.md requires.
3. Add a look-alike crossing scenario before trusting 12/s identity.
4. Widen the harness calibrated sweep (or make it configurable) so fast
   walks are scored fairly.
5. If live testing goes badly, revert on `dev`. The Codex version the user
   live-tested is commit `1b66138`.

## 2026-10-18 live test on `dev` and fixes

Recording `recordings/20261018-143807-556804` plus telemetry
`ptz-telemetry-20261018-live.jsonl`; annotated video
`testing/benchmarks/outputs/ptz-debug-20261018-143807.mp4` (git-ignored).

| # | Live failure | Root cause | Fix (Dev only) |
|---|---|---|---|
| A | Followed a girl in red after the speaker stepped behind the podium (21:38:16-31); followed a boy (21:40:35, 21:41:59) | The PTZ re-match gate for one lock spans 0.55 of the reference frame with size barely weighted, so the next person seen became "her". The Audience side also adopted the girl's box as a blind-time replacement, then **promoted it to verified** when the PTZ saw anyone compatible (offset jumped from (-0.01,+0.03) to (-0.07,-0.05)). My 10-11 "trust fresh Audience" change then followed it unbounded. | `SubjectTargetLock.strict_identity` (set from `tracking_refinements_enabled`): a new PTZ detector ID needs a speed-limited position gate, a 0.65-1.55x height ratio, matching horizontal motion, 3 consecutive confirmations (plain ID renewals at the same spot excepted), and agreement within 0.06 with a **verified** Audience witness. With no witness it must be within 0.15 of where the PTZ last saw them. Blind-time Audience replacements need the person's Audience height and position. Verification requires offset continuity (≤0.05). The handoff's unbounded follow requires `verified_audience_matches`. |
| B | A passer-by crossed in front, Vision handed her the speaker's ID, then the camera adopted a man in the pews (21:41:37-43) | Same-ID matches skip every gate. | Crossing detection (single lock only): another detection overlapping, or the box swelling ≥1.35x with someone nearby, starts a crossing. Until 0.8 s after it ends, IDs are ignored and only a detection near the pre-crossing motion path is accepted. |
| C | Analysis ran at ~8/s, not 12 | The PTZ source gates frames to `preview_fps` 12. A 30 fps camera then passes every third frame (10/s). | `VideoService.set_publish_rate`; automation raises the PTZ pass-through to 20/s while fast. The NDI receiver re-reads the rate per frame. |
| D | Podium shot too tight: zoom pinned at max, head at the top edge, lost on any sidestep (21:38:17, 21:39:47, 21:40:15, 21:40:25) | 74-88% occupancy (84% podium) on a lectern-hidden upper body | `_dev_framing`: single-subject band 60-74%, podium 70%, off-podium 76%. Groups unchanged; the profile is untouched. |
| E | 107 pan reversals while the speaker stood near centre, 115 of them tiny steps (dithering) | Gesture, phone and lectern box jitter exceeds the ±0.05 centring band | Calm hold: smoothed error, start correcting at 0.08, settle at 0.03. Released immediately by a smoothed walking speed. Applies only to offsets under 0.25. |

Verification:

- `testing/tools/ptz_debug/replay_lock.py` replays the recorded detections and poses through the lock with the live calibration. With `--strict` it keeps the speaker, refuses the girl, the passer-by and the man in the pews, and re-acquires the speaker at the podium. Without `--strict` it reproduces the live failures.
- New harness tests: hidden speaker plus a child running through; a passer-by crossing in front; pass-through rate; Dev framing margin.
- Stage matrix: 116 at 8/s before the calm hold, 114 after. The calm hold's benefit can't be shown in the simulator (its boxes don't jitter), so judge it live.
- Fast suite: 526 passed. Golden (release path): unchanged.

Not yet verified live: everything in this table.

Note: the production app wrote `recording_fps: 30` back into the shared profile (it held the old value in memory).

## 2026-10-18 (second run): smoothness

User verdict: identity better, but "it hurts to watch".

Measured with `smoothness.py` (from the camera's reported pose):
- pan reversed 12 times a minute;
- **tilt reversed 29 times a minute, at up to 2.3 frames/s**;
- the lens moved 64% of the time.

Causes:
- Raw Vision boxes drove the controller directly. Their jitter (gestures, a phone, lecterns, a small full-body person in a wide shot) is larger than the centring bands.
- The tilt speed model is coarse. Its points at offsets 14/28 sit at only two zooms, and at zoom ~2570 the camera tilted ~3x faster than the model said, so tilt overshot and bounced.
- Group framing filled 92% of the width, right on the escape trigger, so still groups pumped the zoom every ~6 s.

Simulator realism:
- `stage_rate.py --noisy` jitters PTZ boxes like live Vision.
- `--model-error` makes the camera move 1.5x (pan) and 2.5x (tilt) faster than the model.
- Together they reproduce the live numbers (pan 11.5/min, tilt 16/min, zoom busy 68%) where the clean sim showed 2.4 / 1.5 / 42%.

Fixes (Dev only):
- Alpha-beta filter of the subject in stage coordinates, which replaces the raw image velocity. Urgent raw rules (edge clip, step down) still win.
- Calm zoom: a smoothed request with 110/30-unit hysteresis; hold decisions are ignored; groups widen urgently only when the smoothed request is clearly wider.
- Escape widening uses smoothed edges and needs sustained outward motion.
- Dev group width target 80% (was 92%), minimum 66%.

Tried and reverted: low-passing the speed command and lower acceleration. The lag caused overshoot (more reversals).

Results, noisy + model-error sim:

| Metric | Before | After |
|---|---|---|
| Pan reversals/min | 11.5 | 6.2 |
| Tilt reversals/min | 16.1 | 2.2 |
| Zoom busy | 68% | 42% |
| Passed (of 228) | 15 | 75 |

A single still speaker is now completely still. The clean sim dropped 114 → 86: the filter notices fast walk starts a little later, which is the deliberate trade for not twitching at every box.

Tests:
- New jitter tests (still speaker; still pair) fail on aa51f05 and pass now.
- Three older tests updated to the intended behaviour: brisk walks run Dev at its real 12/s; the small-correction test allows the calm hold's start delay; the regroup width allows the 80% group target.
- Fast suite: 531 passed.

## 2026-10-20: the two Sundays, re-run closed loop

Question from the user: does the new system hold up on the recordings from
the past two Sundays (10-11 runs A-F, 10-18 runs G-O)?

Method (`sunday_closed_loop.py`):
- The Audience camera never moves, so its detections record where everyone
  really was. `extract` finds the speaker with the strict lock and writes
  the paths; `run` re-plays them through the tracking under test.
- The camera is simulated (AW-HE120 rates, 0.15 s motor delay, 0.25 s video
  delay, live-like box jitter). `--rate-error P,T` makes it faster than the
  speed model (default 1.5,2.5); `--seed`, `--jitter`, `--trace` and
  `--set=module.CONSTANT=value` (ablations) exist.
- Open-loop replays (`replay_lock.py`) are only fair until a version aims
  the camera differently; this closed loop doesn't have that limit.
- Metrics: speaker in frame; **well framed** (in frame, head not cut,
  30-100% of frame height); time framing someone else; longest loss;
  reversals of pan/tilt (all, >=0.5% and >=2% of the frame each way); zoom
  busy. Three seeds; single-speaker runs; time-weighted.
- "In frame" alone rewards going wide: aa51f05 "kept" run L by zooming to
  1365 with the speaker 5% of the frame. Judge on well framed.

What it found:
1. **The live "hurts to watch" was a tilt limit cycle.** Live run O
   (aa51f05): the tilt swung ~2000 units every 2-3 s and the head went from
   the top edge to 77% down the frame. The camera tilted ~1.5 frames/s where
   the pursuit meant <=0.8: the speed table and the calibrated frame size
   are both off at zoom 2600-3000. Stale frames (~0.3 s) and the urgent
   headroom / step-down rules acting on them kept it going. Live visible
   (>=2% of frame) reversals: pan 9.5/min, tilt 23/min.
2. **The 10-18 smoothing commit (2b435e6) lost the speaker**: in frame 82%
   vs 94% for aa51f05. The cause was its alpha-beta filter's lag (filter
   off: 99.9% but 106 pan reversals/min). Adaptive versions traded
   following against small wobble at every setting, so it was removed.
3. The calm zoom sat at full telephoto for 12 s on a speaker taller than
   the frame (run N): a box can't be taller than the frame, so it
   under-reads.

Changes (Dev only, `velocity_controller.py`):
- aa51f05's motion estimate is back (raw box, camera motion from the
  reported pose, EWMA velocity). The alpha-beta filter is gone.
- **Measured rate correction**: a running least-squares fit of how far the
  picture really moved against how far the commands said, over 0.4 s
  one-way windows. Commands are divided by it. It never goes below 1.0
  (believing the camera slower strengthens commands, which is the dangerous
  direction) and stays across re-arms.
- **Tilt frame-age compensation**: the tilt error, headroom and step-down
  rules use where the head is now (camera motion since the frame added
  back). Pan doesn't: a slow walker isn't still, and the pursuit's
  look-ahead already covers walkers (tried both; pan compensation failed
  the two-person walk test).
- Vertical motion counts only after four consistent readings; box jitter
  no longer releases the tilt's calm hold.
- **Overfull widening**: a smoothed box height >=0.92, or >=0.84 and cut by
  the top or bottom edge, widens at once instead of through the calm zoom.
- Kept from 2b435e6: calm zoom, smoothed escape edges, group width 80%/66%.

Results (3 seeds; rate error 1.5/2.5; single-speaker runs):

| | aa51f05 | 2b435e6 | now |
|---|---|---|---|
| Well framed | 51.0% | 55.3% | 60.0% |
| Speaker in frame | 93.6% | 81.7% | 86.7% |
| Framing someone else (s/seed) | 10 | 50 | 31 |
| Longest loss | 88 s | 22 s | 14 s |
| Visible reversals pan/tilt per min | 2.6/1.5 | 5.4/3.9 | 3.0/1.3 |
| Small (>=0.5%) reversals pan/tilt | 4.1/5.0 | 10.7/8.7 | 5.2/4.0 |
| All tilt reversals/min | 37 | 13 | 10.5 |
| Zoom busy | 71% | 42% | 48% |

With a 2x/5x rate error (closer to what live tilt did), aa51f05 → now:
visible tilt 8.9 → 3.0/min, small tilt 23 → 7/min, well framed 50 → 55%.

Not as good as aa51f05: time framing someone else (31 vs 10 s/seed) and
the speaker in frame (87 vs 94%, partly because aa51f05 escapes by going
wide). Run N stays at ~50% well framed; its speaker grows to 1.3 frames
tall in the extracted path, which may be an extraction artefact (no video
for N). K is a crowd identity lottery for every version (13-97% by seed).

Uncommitted lock work from the previous session, committed with this:
- settled-newcomer re-acquisition (run K's 37 s gap);
- angular height (box height x tilt frame units) for the height gate;
- `_height_consistent`;
- a per-lock witness field.

Tests:
- New tests: rate learning (2.5x camera → gain 1.8-2.6; slower camera →
  stays 1.0); tilt frame-age compensation; overfull widening vs a calm
  normal shot.
- No existing test was removed or loosened. The 10-18 jitter tests
  (still speaker, still pair) pass without the filter.
- Fast suite: 535 passed.

Not verified live: all of the above. On the next live test, watch the tilt
on a standing speaker at zoom 2600-3000, and look for `_rate_gain` settling
near the real ratio.

## 2026-10-25 live test (749e7b1) and the zoom pump

User verdict: "better", people stay in frame, but still hard to watch,
"especially when zoomed in"; in duo mode, too much headroom when zoomed out.

Measured (telemetry `ptz-telemetry-20261025-live.jsonl`, runs P/Q/R; recording
`recordings/20261025-134600-540340`):
- Tilt bounce fixed: visible (>=2% of frame) tilt reversals 1-4/min (10-18:
  23/min).
- **The lens was almost never still**: the zoom changed on 77-82% of pose
  reports, pumping 2700 <-> 3300 every ~5 s (57 in/out reversals in 8.8
  armed minutes).
- Cause: tighten → a few steps trip the escape widening (-320 or more) → the
  box reads short (Vision flips 0.35 ↔ 0.7 of the frame for one person) → the
  "restore" zoom-in at up to speed 14 → repeat. Most zoom-out travel came
  while tracking normally on the PTZ (12,778 units), some in audience handoff
  (3,021).
- In the replays, a lock declining a crossing every other decision made the
  "lost person, widen at once" rule run the lens to its widest setting.

Changes (Dev only, `velocity_controller.py`):
- Zoom in reluctantly:
  - only after 3 s with no confirmed walk, escape or missing box;
  - at most speed 5;
  - never past the lowest request of the last 2.5 s (the tallest recent box).
  The speed-14 restore is gone.
- Escape memory (single subject only): after an escape, don't tighten past
  the zoom where it began minus 150. That limit relaxes at 8 units/s once
  calm. Groups that split and regroup still return to their tight two-shot
  (existing test).
- Lost-person widening is immediate but bounded: 900 units below where the
  dropout episode began. Past the bound it holds. The recovery request no
  longer leaks into the calm zoom request.
- Groups are placed by their highest head (12% headroom) instead of centred.
  While a group zoom runs, the tilt follows continuously rather than in
  calm-hold nudges.

Tool: `sunday_closed_loop.py suite PATHS_DIR LABEL` runs every extracted run ×
3 seeds in about 40 s. It adds zoom pumps (≥60-unit in/out swings), and
too-wide/too-tight splits of "well framed". The paths for A-R live in
`testing/benchmarks/outputs/sunday_paths/` (git-ignored; re-extract with
`segments` + `extract`).

Single-speaker runs, 3 seeds, 749e7b1 → now:
- zoom pumps 5.8 → 3.2/min; lens busy 48% → 35%;
- in frame 85% → 92%; on someone else 31 → 22 s/seed (mostly crowd run K,
  a seed lottery for every version);
- well framed 59% → 49%. The cost is **wider shots** (too wide 26% → 43%).
  This is deliberate, for a pacing speaker.

Groups: pumps 5.2 → 3.4/min, in frame 79% → 91%, on someone else 65 → 26
s/seed. Group visible tilt reversals rose 0.6 → 1.7/min (headroom tilt during
zooms).

Tests:
- New: settle-then-slow zoom-in, tallest-box limit, bounded lost widening,
  pair headroom.
- Deliberately changed:
  - stage-walk hold 8 → 10 s, and the brisk-walk still tail 40 → 60
    analyses (the zoom-in now finishes later; the settle criteria are
    unchanged);
  - edge-pursuit: a group near the top may need no tilt (headroom
    placement).
- Fast suite: 539 passed.

Next live check: does a pacing speaker get a steady, slightly wider shot
without breathing? Does the duo headroom look right zoomed out? Is a wide
shot too wide?

## 2026-10-26: torso/extent framing (WIP, uncommitted-quality, not live-tested)

User design: pan/tilt follow the torso and head (Vision body pose); the full
box (arms, raised hands) only sets framing room and zoom. Podium framing
stays region-based (a music stand shows knees/feet but should still get the
preacher view). Smoothing/damping comes after framing is right.

Done (Dev only):
- 909882c: BodyAnchors (head, head top, shoulders, hips) on every detection,
  through crops, the associator (learned proportions fill hidden parts),
  re-projection, the lock and /api/camera/tracking ("body").
- This commit:
  - Body boxes run head top → pose feet (hips × 1.95) off the podium, or the
    visible bottom at the podium, unclamped.
  - The lock gets narrow (shoulder-wide) body boxes; crossings are judged on
    the full boxes. Framing gets full-width boxes, with `extent` kept.
  - Pan follows the torso span; escape and clipped-edge rules fire on
    torsos, not arms.
  - Tilt places the head top at _HEADROOM 0.10 (hold band 0.035, calm start
    0.04).
  - Limb room: reach is held over 4 s (80th percentile, relative to body
    size). The camera recomposes up to 0.06, then widens (at most 1.3× per
    decision) and holds the room ceiling for 4 s.
  - A fit rule: the bodies must fit under the head line.
  - Zoom-induced image motion is removed from the velocity estimate.
  - The shot holds still while the lock withholds a match during a crossing.
- Tools:
  - pose_paths.py rebuilds the Sunday speakers: smoothed torso, stable height,
    and real gestures from PTZ-video pose. Outputs are in
    testing/benchmarks/outputs/sunday_paths/pose/.
  - sunday_closed_loop.py gained torso/head/limb-cut metrics and --seeds.

Replays, single speakers, 6 seeds, previous (909882c) → now:
- well framed 59% → 78%; too wide 34% → 9%;
- head error (typical / 90th pct) 0.17/0.30 → 0.03/0.09;
- lens busy 34% → 21%; zoom pumps 2.7 → 1.9/min.
- BUT: in frame 95% → 88%, and on someone else 16 → 133 s/seed. Almost all
  of that is crowd run A (~30% in frame), where the tighter shot lets the lock
  latch onto a bystander at ~25 s.
- Limb cuts 4%, head cuts 2%. Visible tilt moves 1.2 → 1.9/min.
- Groups slightly worse (tight 10%).
- The E speaker isn't in the locked group (metric artefact).

Follow-up commit (tests green, fast suite 549 passed):
- A full box touching the frame edge claims 0.06 more reach, so cut hands
  widen the shot.
- Near-centre pan/tilt corrections below AW offset 2 are dropped (they crawl
  for seconds).
- A zoom-in stops 25 units short of its target and rests until the target
  is 40 units tighter (no late 9-unit nudges).

Crowd identity fix (run A: 25% -> 88% well framed):
- Crossings are new overlaps only. A neighbour overlapping the speaker for
  more than the 0.8 s hold no longer keeps the crossing flag up (that had
  dropped the same-track cue and left height alone deciding).
- During a crossing the lock keeps learning the speaker's height while it is
  the same detection changing at most 10% per frame.
- Angular height uses the approved calibration's frame height (measured
  steadier across zoom on 10-18 and 10-25 than the speed model).
- Rebuilt replay heights change at most 15%/s (pose_paths.py).
- Guarded by test_sunday_packed_group.py: a real 28 s excerpt of run A,
  closed loop, 3 seeds. It fails without the fix (62% in frame).

Replays now (singles, 6 seeds), 909882c → now:
- well framed 59% → 83%;
- in frame 95% → 93%; on someone else 16 → 74 s/seed (D, M and one A
  seed);
- headroom error 0.17/0.30 → 0.025/0.083;
- lens busy 34% → 22%.
Run I is weak material (speaker unidentified 40% of the time).

Tilt frame-age compensation now runs before the urgent rules. The
step-down rule had taken the stale frame and overshot the biggest moves.
Virtual stage (other session's testing/tools/virtual_stage, 10-25 runs P/Q/R
recreated), with realistic frame timestamps:
- Q: 97% in shot, 97% well framed;
- P: 97% / 89%, worst loss 4 s (live build 749e7b1: 93% / 82%, worst 14 s);
- R: 99.8% / 55%.
- Visible tilt reversals 2.6-8/min, against 1.2-6 for 749e7b1.
NOTE: fast.py stamps detections with their arrival time (no
frame_captured_monotonic), which hides the frame age from the controller and
made dev look far worse (Q 57% in shot). Live, the tracking service stamps
the capture time.

Open, in order:
1. Remaining losses in D and M (≈15-20 s each on someone else).
2. The damping pass (deferred by the user).
3. The 3D virtual stage (other session, testing/tools/virtual_stage/,
   uncommitted): fast mode works; use it once its room is fitted to the
   photos.

## 2026-10-27: "zoomed out too far, not properly centred" (virtual P notes)

The user's notes on virtual run P (20261025-225421, 367ab75). Most of what
they saw came from the virtual detector, which drops a preacher whose body
is <22% visible even with head and shoulders in view. In that run the
camera was hunting for someone who was right there. Measured instead with
a scratch copy of fast.py that:
- detects head-and-shoulders people;
- runs the app's own SubjectAssociator, as the live tracking service does.
  fast.py builds TrackedSubjects directly, so it has no hip completion and
  no ID churn.
A strict, user-aligned score was used alongside:
- torso within 0.10 of centre;
- head top within 0.07 of the 0.10 headroom line;
- feet at 0.90 ± 0.07 when the hips show;
- head-to-shoulder at least 0.20 of the frame in the preacher view.

Fixes (Dev only):
- **Off-podium occupancy 0.76 → 0.86.** Feet now sit at about 0.91 of the
  frame, not 0.81.
- **Steady stature (`_StatureMemory`).** Each person's head-to-feet height
  is the 2 s median in camera angle, kept through a moment without hips.
  The hip joint wandered 15-25% between frames; wider requests act at once
  and tighter ones wait, so the noise ratcheted the shot wide.
- **Preacher view when the legs are hidden (`_LegsVisibility`).** Hips not
  seen where they should be in frame, for 0.6 s, trigger it, in addition to
  the drawn podium region. The region alone said "not podium" for 8 s at
  the pulpit.
- **Identity boxes are always head to feet.** Only the framing is cut at
  the lectern. The lock had learned a preacher's height from cut boxes,
  rejected them on the floor at twice the height, and held still for 24 s
  with them in view.
- **Zoom-in, single person:**
  - closes a long gap at up to the configured speed, creeping only for the
    last 250 units;
  - settle after walking 3 s → 2 s (a pair keeps 3 s);
  - hold requests (≈ current zoom) and no-box recovery requests no longer
    count toward the "tallest recent box";
  - a change of shot kind (full body ↔ preacher view) restarts the request
    window.
- **Pan speed is the least-squares slope of the last 0.5 s of ground
  position, not per-step.** At 12 Hz the torso jitter equalled a walk's
  per-step speed, the streak kept resetting, and the camera stopped
  mid-walk. Walking lag fell from 0.12 to 0.08 of the frame at 0.15-0.3
  frame/s. Applied to pan only; on tilt it doubled the reversals.

Results:
- Virtual P, 6 seeds, scored to 142 s (a teleport at 143 s is a scene
  artefact):
  - strict OK 0.22-0.28 → 0.30-0.35;
  - feet median 0.74 → 0.80;
  - centring median 0.054 → 0.042;
  - pan, tilt and zoom reversals about as before.
  - The person's standing sprites are cropped above the feet, so the
    virtual "feet" read high for this person.
- Sunday replays, singles, 6 seeds, against the committed code:
  - framed 83.2% → 86.9%; too wide 9% → 5%;
  - in frame 92.5% → 93.1%; worst loss 75.8 s → 33.2 s;
  - pumps 2.1 → 2.3/min; small pan reversals 4.1 → 6.8/min (sub-1% moves,
    for the damping pass).
  - Groups unchanged.
- Virtual R: with both people locked, in-shot is the same as before (≈99%).
  Every build drops one lock at ~175 s; after that a tighter single shot
  leaves the unlocked person out.

Follow-up the same day: feet from the ankles.
- BodyAnchors gains ankle_x/ankle_y (Vision's left/right_foot_joint). The
  virtual stage now reports them, and its sprites with feet cut off by the
  mask are out of the cast.
- A seen ankle places the feet at the ankle plus 6% of head-to-ankle; hips
  × 1.95 is only the fallback.
- On the rebuilt simulator, 3 seeds, 7222f9a → now: P feet median
  0.78-0.81 → 0.81-0.84, centring the same; Q identical.
- R is chaotic either way. Both builds keep both people locked 58% of the
  run.
- The simulator's P sprint at 143 s is real (he ran across the stage). It
  was the Audience associator's frozen box that made it look like a
  teleport.

Open:
1. Lock drop at ~175 s in virtual R (every build): the shawl target stands
   behind the pulpit and only her head clears it; the real camera did the
   same.
2. In Q and R the decision sometimes targets two PTZ subjects (a seated
   congregant or someone standing near) -- check whether the lock admits a
   second person it should not.
3. The damping pass.

## 2026-10-30: the user's notes on virtual P (32556f7)

Four notes on run 20261027-003518 (seed 0), all app behaviour:
- 5.4 s "cut off the subject head";
- 11.6 s "from 5.4 s till now the camera movement shouldn't have happened";
- 78 s "too much below the subject";
- 142.9 s "completely lost the subject".

The user wants a still subject to get one smooth correction with no
overshoot and no hunting.

**Still subject (arm: head 0.37 → -0.10, then 8 s of tilt hunting).** Three
causes, all in `velocity_controller.py`:
- The first update after a reset took 0.25 s as its acceleration step: a
  jump to 0.45 frame/s. The first tilt now ramps over one analysis.
  Resuming after a loss is not arming: `halt()` keeps full steps.
- A still subject's correction ignored the motion already in flight
  (command delay plus motor easing). `_pursuit_axis` now subtracts it
  (`_STILL_LEAD`, on the command eased like the motor), braking without
  ever reversing against it.
- The calm filter smoothed an error the correction itself was moving, so
  it lagged by its time constant and pushed past the line. It now filters
  in the world: it is shifted by the camera's motion between readings
  (still axes only) and starts from the first reading.
- Once started, a tilt correction finishes at the line (`_CORRECTION_HOLD`)
  instead of stopping at the band's edge.
- Closed loop with the measured delays: head 0.37 → 0.115 in one move with
  no reversal. The committed code went to 0.031 and back.

**Sprint (10 m in 3.5 s, 3,000-4,000 pan units/s).** It was lost through a
chain of separate faults:
- *Sprint response.* A single subject turning the camera faster than
  1,500 pan units/s (`_SPRINT_PAN_RATE`, an angle, not frames/s) widens at
  once by 650 units at speed 40, and accelerates the pan at 6/s².
- *Coasting.* Lost while heading out at the edge, the camera keeps turning
  at their speed (at least what it was already commanding) for 0.5 s, then
  fades to zero by 1.5 s, widening (`coast()`, called from the loss path).
  It survives `halt()` and brief re-sightings, and seeds the speed when they
  are found again.
- *Brief dropouts.* One or two missed analyses no longer forget the
  subject's speed (`_DROPOUT_KEEP_SECONDS`); detected every other frame at
  the edge, the sprinter never read as moving.
- *A sprint's widening* stops as soon as nothing asks for it. An ordinary
  escape keeps its slow ease-out: stopping that too cost Sunday Q half its
  in-shot time.
- *Pan span.* `image_axis_motor_units` took a 32-unit finite difference
  across calibration anchors; at an anchor boundary one frame read as 371
  pan units instead of ~4,000. The derivative now comes from the pose
  planes.
- *Same target.* 'locked:1' → 'ptz:1' is the same lock (`_lock_numbers`); the
  target dwell there halted the camera mid-sprint.
- *Identity (`target_lock.py`, strict/Dev only):*
  - The PTZ tracker hands a dropped ID to whoever is nearest. A remembered
    PTZ ID is forgotten when its box is no longer this person: height out
    of range (unless clipped by the frame), or further from the prediction
    than they could have moved (`_ID_JUMP_*`). Checked during crossings
    too. Seen at 142.7 s (a seated woman a third his height) and 119 s (a
    neighbour of the same height, followed for 42 s).
  - A newcomer slower than the lock may differ in speed by up to 0.15 more
    with time unseen: a sprinter who stopped was refused for his old speed.
    Faster is still refused (the child running past a hidden speaker).
  - The wide camera's witness tolerance grows with the lock's speed: its
    view is ~0.6 s old.

**Too much floor at 78 s.** Not fixed. A creep-in while walking raised the
feet median 0.72 → 0.77, but it tightened into a packed group and framed a
bystander for 12 s (`test_sunday_packed_group`), and it added zoom pumps on
Sunday L. Removed. Still open.

Results (virtual, fast mode; the virtual stage changes themselves are the
simulator session's):
- P, 16 seeds:
  - in shot 99.3%, longest loss 0.6 s (sprint 0.3-1.3 s);
  - before: 94.5% and 2.8-14.9 s on 3 seeds;
  - tilt reversals small 11.2 / visible 5.9 per min (before 13.9 / 7.5).
- Q, 8 seeds: 99.3% in shot. Seeds that lock the second person centre the
  pair (0.16 off the target), as before: open item 2.
- R, 8 seeds: 87.6% in shot (committed 87.6%), well framed 56% (52%).
- Sunday replays, 6 seeds, singles, committed → now:
  - framed 86.9 → 86.4%;
  - in frame 93.1 → 93.3%;
  - worst loss 33.2 → 23.2 s;
  - pumps 2.3 → 2.3/min;
  - visible pan reversals 3.0 → 2.1, small 6.8 → 7.5;
  - tilt small 5.2 → 4.8.
  - By scene: K 73 → 78%, M 75 → 81%; L 95 → 90%, P 84 → 79%, Q 46 → 34%.
  - Groups: framed 54.8 → 53.8%, in frame 99.1 → 98.7%, worst 6.8 → 6.6 s.
  - Q (27 s, frequent losses) varies a lot by seed in both builds. Its
    seed 5 fell 0.86 → 0.29 in shot, and no single change switched off
    brings it back. Earlier drafts that lost Q (an eased start after every
    loss; stopping every escape's ease-out) were found that way and fixed.

Open: the floor under a walking full-body shot; Sunday Q seed 5; the items
above.

Follow-up (simulator re-run of 2aa79c6, R seeds 1-2 worse):
- R s1: the jump rule took the shawl's own ID as she walked out of the
  pulpit at 0.2/s. Her widened box landed 0.077 ahead of the prediction,
  against a 0.073 gate. Distance ahead along a walker's own motion is now
  discounted by speed × 0.5 s (`_ID_JUMP_ALONG`); sideways or backwards is
  unchanged. s1 82 → 98% in shot.
- R s2 is not a regression in behaviour. Both builds retire the shawl's
  lock behind the pulpit at ~184 s (open item 1). 32556f7 then "recovered"
  only because its remaining lock, on the gray jacket, jumped onto the
  shawl through a swapped PTZ ID at 196 s, the swap this change blocks
  (the camera never switches to someone else on its own).
- R, 8 seeds: 87.6 → 89.2% in shot. P (16 seeds) and Sunday unchanged.

## 2026-10-31: corrected scenes (the user's notes on 0c3b7d9)

The simulator session rebuilt P/Q/R. The speaker is now also placed from
the real PTZ's own detections, and the box and head top now come out where
Apple Vision puts them. So Q is a different scene: he walks to the piano and
the drums on the raised back of the platform. Baselines moved; compare on
the corrected scenes only.

- Q, "head cut, 16-20% empty below the soles" (the same thing as P 78 s,
  "too much below the subject"). The cause was not the framing.
  `PtzFrameAlignment` re-projected each box through the calibration with
  `ptz_rect_to_reference`, which clamps to the Audience picture. The back
  of the platform is above that picture, so the head came back at 0.11 of
  the PTZ frame whatever it really was, and the shot put that false head
  top on the headroom line. Corner projection also widened tall boxes on
  every round trip (the calibration is sheared: +0.05 each side with the
  camera still). Alignment now re-projects edge midpoints, unclamped, via
  new `ptz_point_to_reference` / `reference_point_to_ptz_image`: the same
  box back at the same pose.
- P 5.5 s, "why did this fast motion start". Hips that just cleared the
  pulpit (he stands on its step) counted as legs seen. The drawn podium
  region still chose the podium shot, now around a head-to-feet box with
  feet estimated at 1.08 (behind the pulpit), and it zoomed out 3427 → 2935,
  then back in when the hips dropped. Hips now say legs visible only when
  the feet they imply are inside the frame (ankles seen still count). The
  operator's shot is now held.
  A first version cut every podium-region box at the lectern. That cost
  Sunday M 3 points: whole-body preachers in the region lost the stature
  memory.
- R seed 0: the pair locked at arm. The gray jacket's PTZ ID was dropped at
  35 s when his box grew 0.3 → 0.8 of the frame under the same head
  (stepping out from behind the front row), past the 2.4x height bound, with
  a centre that moved down with his legs. Held on the Audience camera alone,
  the pair's shot stayed wide to the end. `_id_still_this_person` now
  measures the head (box top), not the centre, and only "much shorter"
  (the seated bystander) fails on height.
  Removed the unused `_REACQUIRE_TALLER`.
- P 143.7 s, "keep him a bit more centred": no separate change. On the
  corrected scene the post-sprint offset drops from a worst of 0.26-0.54
  (s0 left the frame) to 0.23-0.38 across 6 seeds. The rest is the speed
  estimate trailing his stop by ~0.25 s.

Not changed, worth knowing: the controller receives boxes the alignment
has already moved to the present pose, but still treats them as frame-age
old. It adds the tilt since capture again, and its speed reading picks up
latency × camera deceleration (~0.2 frame/s after a sprint). Feeding it
consistent inputs either way (no alignment, or `observed_at=now`) nearly
doubled small pan/tilt reversals (P 9.7 → 17-19/min). Its constants are
tuned on the current inputs, so leave it unless retuning the controller.

Results (fast mode, corrected scenes, 0c3b7d9 → now):
- Q, 4 seeds: in shot 73 → 98%, well framed 59 → 97%, head cut 15 → 1%,
  longest loss 2.2 → 0.5 s.
- P, 8 seeds: in shot 98.2 → 97.9%, well framed 95.2 → 95.1%, too wide 2.6
  → 2.0%, zoom pumps 4.0 → 2.8/min, tilt small reversals 12.4 → 11.4/min,
  torso p50 0.042 → 0.048. Post-sprint "too wide" spans (slow re-tighten
  after the sprint widening) occur in both builds, seed by seed.
- R, 4 seeds: well framed 67.7 → 67.4% (s0 69 → 76%, it was 34% before the
  ID change), too wide 31 → 30%. R's remaining "too wide" is the pair
  locked at arm (open item 2).
- Sunday replays, 6 seeds: singles and groups identical to 0c3b7d9.

Follow-up (simulator re-run of ce93ef1: after the sprint, P s0 stood
centred at zoom 1623, 0.24 of the frame, still at 146.5 s; the real camera
sat at ~2273). The way back from a sprint's 2x widening tightened at the
ordinary top speed (8) after the 2 s settle: ~10 s for 1,000 units. For
20 s after a sprint widening, zoom-in may run at up to 20 while still more
than 250 units short (`_SPRINT_RETURN_SPEED`). The last stretch keeps the
creep (arriving fast pumped Sunday L). P, 8 seeds: well framed 95.1 →
96.4%, too wide 2.0 → 0.6%, pumps 2.8 → 2.5/min. Q, R, Sunday unchanged
(no sprints).

Still open: P 78 s. Feet now sit at 0.72-0.87 of the frame (0c3b7d9:
0.56-0.68). The remaining floor is the zoom holding while he walks: the
framing asks for 3127-3189, and the lens stays at ~2900 until he stops.

## 2026-11-01: scanned stage (the user's notes on fce652e)

The virtual stage now uses the LiDAR scan: the stage is 2 m shallower and
the PTZ lens narrower than the old model. The user flagged R at 142, 155,
164 and 198 s ("should be zoomed in by now") and P at 110-114 and 146 s.

Fixed:

- R: two locks became three. At arm the gray jacket stepped out from
  behind the front row; his own box grew 1.65x under the same head. The
  pair stood a fifth of a frame apart, so every detection was contested
  and had to pass the 1.55x re-acquisition height bound. His lock dropped
  his box, the shawl's lock took it when her detection blinked, and her
  own detection became a third lock. That stale member held the pair's
  shot wide; it was the `ptz:3` with no detection behind it.
  `_revealed_under_their_head` (groups only) now accepts a taller box
  whose head top and centre line are within 0.02 of the lock's own.
- Group zoom-in guard: one member's detection blinking is a single hold
  frame, and that restarted the 2 s wait every second or two. Now only a
  widening request, or 0.5 s with no tightening request, restarts it.

Results (scanned stage, 3 seeds; Sunday replays, 6 seeds):

| | fce652e | now |
|---|---|---|
| R in shot | 96.2% | 100% |
| R well framed | 62.9% | 78.6% |
| R too wide | 33.3% | 17.8% |
| R s2 well framed | 36% | ~80% |
| P, Q | | byte-identical |
| Sunday singles framed | 86.4% | 86.4% |
| Sunday groups framed | 53.8% | 53.9% |
| Sunday groups in frame | 98.7% | 99.2% |
| Sunday groups worst loss | 6.6 s | 2.5 s |

`test_ptz_single_subject_golden` is unchanged.

Tried and dropped:

- The far-gap zoom ramp for groups. R rose to 80.5%, but Sunday groups'
  too-wide share went 39 -> 41%, and it breaks
  `test_a_long_zoom_in_closes_fast_and_creeps_only_at_the_end` ("a pair
  keeps the creep").
- The sprint-return speed after any escape. P did not improve: the hold
  is the settle, not the speed.

Open:

- R's remaining wide stretches (110-135 s, 185 s) are the pair at opposite
  sides of the stage: group framing fits both. Decided below: pair mode
  frames the pair.
- P 143-148 s after the sprint: walking until 144 s, then the 2 s settle.
  A one-analysis dropout at 146.68 s is a target loss: a single lock has
  no brief-miss hold, so the camera stops and the controller restarts its
  zoom ramp. This is the tuned one-person loss path; not changed.
- P 107-110 s: an edge escape's ease-out widened 2818 -> 2175 while he
  was already back at centre (0.55 by 108.5 s). The way back is held
  by the post-escape ceiling (2668) and the creep.
- P 114.5/117.5 s: head top 0.01 and -0.05 (cut) during the slow zoom-in.

### Group zoom-in mirrors the zoom-out (the user, 2026-11-01)

"If the ptz tracking is on pair mode, then it is for the pair, not just one
speaker." And on the deliberate group creep: "i want similar logic for the
zoom out and zoom in, especially in this framing only mode where we arent
adding smoothing yet."

A group now tightens the way it widens (`velocity_controller._pursue`): the
same 300-unit ramp to the same top speed (`group_zoom_out_max_speed`, 20)
and the same slew, easing to speed 2 at the end (`_GROUP_TIGHTEN_FINISH`),
since an overshoot inward crops someone. One person's zoom-in is unchanged
and was already roughly symmetric with their ordinary widening (both reach
8; the creep's 5 is where the widening ramp is at that gap).

Measured (6 seeds; the virtual metric scores only the shawl, so a correct
pair shot of two people far apart still counts as "too wide"):

| | 49a9706 | mirrored |
|---|---|---|
| Virtual R well framed | 78.2% | 81.9% |
| Virtual R too wide | 18.6% | 15.2% |
| Virtual R regathered pair (141 s) to a two-shot | ~25 s | ~9 s |
| Virtual P / Q | 98.5 / 98.9% | identical |
| Sunday groups framed (12 seeds) | 54.2% | 55.8% |
| Sunday groups too wide (12 seeds) | 39% | 36% |
| Sunday groups in frame (12 seeds) | 98.8% | 98.1% |
| Sunday groups zoom pumps | 3.0/min | 3.7/min |
| Sunday singles | 86.4% | 86.4% |

The pumps are the damping pass's to take back. Finishing at 4 instead of 2
framed Sunday groups more often (57.5%) but cost E 6 points and R 1.4.

Kept (each one measured; removing them cost Sunday groups 4-7 points of
framing and about 1 point of in-frame): the 2 s group guard, the 3 s
settle after walking, the 2.5 s "tallest recent box" window, the 4 s room
hold. They are now the remaining stalls: R 144-148 s (the window still
holds the regathering's lower requests) and 187-195 s (the pair walking
together stays at 0.3 of the frame until they stop).

`test_separation_then_regrouping_returns_to_a_tight_stable_two_shot` now
runs at Dev's rate while the camera moves (12/s) with the same walks and
checks, plus a still-tail check. At a fixed 4/s each tilt step overshot
the 0.01 correction band and a still pair hunted forever; 49a9706 did that
too in 5 of 6 nearby spacings and passed at this one by luck. Dev never
analyses at 4/s while the aim is moving (`motion_active`).

## 2026-11-02: crowds, the lectern, and zooming in under a head (the user's notes on 99b6cb4)

The user kept the mirrored group zoom-in (99b6cb4) and asked for crowd
tracking and their notes to be fixed. Notes, in `notes.json` in each
virtual-stage run folder:
- crowd single s1: "lost the correct subject" (82 s), "should be
  following the subject" (119 s), "wrong subject" (138, 160, 165 s);
- crowd duo s0: "why is this too zoomed out" (12 s), "not focused on the
  actual speakers" (89 s), "not following actual speaker" (176 s);
- P s0: "it is still really zoomed out here" (16 s), "moving back for no
  reason" (36 s), "doesnt zoom into podium mode" (72 s);
- R s0: "why did it stop zooming in just because it needed to pan up?"
  (147 s).

What was wrong, and the change for each:
- **Front row locked at arm** (duo, every seed). The arm roster now drops
  anyone whose head is below the middle of the tallest person and who is
  under 0.6 of their height (`_without_the_audience_below`).
- **The musician behind the speaker** (crowd single 77 s, every seed).
  When they overlapped, the detector swapped their IDs. The lock stayed on
  the spot with the shorter musician, because the speaker's box, moving
  away, failed the "moving where a still person stood" rule.
  - Around a crossing (until 1 s after), a lone lock's match now costs a
    candidate's height shortfall against a slowly learned height (about
    4 s). Only shorter counts.
  - After a crossing, a height-matching candidate is excused the speed
    check.
- **The renewal that wasn't** (crowd single seed 2, 38.5 s). The speaker's
  box blinked and a musician 0.04 away, under her own long-standing ID,
  read as his ID renewed. For a lone lock a renewal must now be a new track.
- **An ID handed to the person behind** (duo, 48 s). The remembered-ID
  bonus shrinks for a box clearly shorter than the person (none past 20%
  shorter). Duo on A and B: 35.7% with it, 31.4% without.
- **The lectern** (P). The hips were seen and the feet they imply were
  inside the frame, so the legs read as visible. But the detector's box
  stopped at the lectern (0.53, against feet at 0.97). Legs now count as
  visible only if the box reaches 70% of the way from the hips to those
  feet (`_LEGS_REACH`), so a music stand hiding the shins also gives the
  preacher view. P now holds the operator's 3400 preacher shot from arm,
  with no move back at 32-38 s, and returns to it at the lectern
  (60-72 s).
- **The zoom-in stopping under a head** (R 143-148 s).
  - The cause: zooming in lifted the head to the top edge. The edge rule
    asked for 8% wider, the 2.5 s tightest-request window kept that, and
    the zoom stopped at 2225 of 3100 for 5 s.
  - Now, while a head is at the top during a zoom-in, one person's zoom-in
    keeps its last tight target, and a group holds. A hold is not
    remembered as a request, so the zoom-in resumes once the heads are down.
  - Tilt also gets half the zoom-in's drift as feed-forward:
    (head − 0.5) × the zoom rate, zoom-in only.

Results against 99b6cb4 (virtual, 6 seeds; Sunday, 6 seeds; all
sequential runs):

| | 99b6cb4 | now |
|---|---|---|
| crowd single in shot / on the speaker | 71.6% / 48.8% | 82.4% / 62.2% |
| crowd single on someone else | 72 s | 50 s |
| crowd duo in shot / on A and B | 77.2% / 46.6% | 66.6% / 35.7% |
| crowd duo on someone else | 166 s | 113 s |
| P in shot / zoom pumps | 99.2% / 3.5 min⁻¹ | 99.2% / 2.2 min⁻¹ |
| R in shot / zoom pumps | 99.6% / 5.0 min⁻¹ | 99.4% / 4.0 min⁻¹ |
| R zoom at 147 s (seeds 0/1/2) | 2225 / 2142 / 2319 | 3263 / 3400 / 2196 |
| Sunday singles framed (K) | 86.4% (78%) | 86.2% (73%) |
| Sunday groups framed | 55.5% | 53.5% |

The P "well framed" figure fell (98.5% → 94.9%) because the metric's
target is the full-length shot and P now gets the preacher view the user
asked for. The duo's in-shot fell because the front-row lock had held a
wide three-person shot that caught A and B by accident.

Sunday K: one event at about 82 s (the speaker walking quickly out to the
right) loses him for about 22 s in 6 of 12 seeds before and in 10 of 12
now. Both the height term and the zoom changes tip it. Applying the height
term everywhere, instead of only around crossings, brought K down to 66%.
Sunday A is 100% throughout. `test_sunday_packed_group` passes.

Tried and dropped (measured):
- Keeping a track confirmed during a crossing: a packed group's crossing
  flag never lapses, so it was trusted indefinitely (Sunday A, 63%).
- Ignoring the Audience update while a crossing is unresolved: in Sunday A
  that update is what drags the lock back to the speaker (87%).
- Height for groups: the duo was worse.
- Height when taller: a speaker stepping out from behind someone grows in
  frame (Sunday A).
- Full-strength feed-forward: a packed-group speaker was lost in 5 of 10
  excerpts (2 of 10 before, 2 at half strength). Zoom-out feed-forward:
  Sunday A seed 5.
- The renewal rule in groups: group members trade IDs (Sunday groups −3.5).
- Pushing a group's zoom-in on through a head at the top: Sunday groups.

Still open:
- Crowd duo: the pair splitting at a walk outruns the widening (47 s), and
  the B lock follows the musician B stops in front of.
- Crowd single: the aisle with the usher (117 s; same height and position,
  no cue left without appearance) and the group crossings (from 140 s).
- R seed 2 still holds at 2196 through 145-148 s.

Tooling pitfall: `sunday_closed_loop.py suite` writes
`PATHS_DIR/results/LABEL/`, so runs in parallel under one label overwrite
each other's results. Use a distinct label per run.
New test file: `test_dev_crowd_and_zoom_notes.py`; each test fails with its
change switched off. `test_dev_corrected_scenes.py`'s legs test now uses a
box reaching the feet for "visible", plus the box-at-the-hips case.

## 2026-11-07: the pair's zoom and tilt (the user's notes on 70d6a41)

Notes, virtual R seed 0:
- 146 s: "one of the speakers is cut off too much, I want retain the zoom
  but make sure during zoom, more accurate pan and tilt is used".
- 189 s: "you should start zooming in here because they are close together".
- 303 s: "why does it zoom out here".

Crowd duo seed 0: "don't like this zoom out" at 12, 27 and 40 s, then the
wrong person from 58 s. Crowd single seed 1: "lost subject here" at 79 s.

What each note was, and the change:
- **189 s: a group member disowned for a guessed height.**
  - Behind a lectern the shawl's hips were hidden. The associator filled
    them in from an offset learned in image units at zoom ~2500. At 1365
    that put her feet at twice her height (body box 0.28 tall, really
    0.14).
  - When she stepped out and her hips showed, her own ID's box read as
    half of her. `_id_still_this_person` dropped the ID, and her lock never
    took her back.
  - Her lock later borrowed her partner's ID through the group-trade rule,
    so both locks sat on one person. The pair read as partial, which holds
    the zoom, for 10 s.
  - Now a candidate whose feet come from guessed hips (and no seen ankles)
    has unknown height (`_feet_from_a_guess`, angular height 0). It neither
    teaches nor fails the height checks.
  - R seed 0 now zooms in from 186 s instead of 199 s.
- **303 s, and the duo at 12/27/40 s: an escape from switching edge
  basis.**
  - The escape rule watches torso edges. For one analysis there was no
    pose, so the edges jumped to the box edge, arms included, 0.08 further
    out. After a 0.25 s analysis gap that read as someone heading out, and
    a still pair widened 3430 → 2990.
  - Now, when the edges switch between torsos and boxes, the edge
    smoothing re-baselines instead of measuring a speed across the switch.
  - Both of the duo's zoom-outs before the split are gone; it holds 3260
    from 8 to 46 s.
- **146 s: the tilt trailing a group zoom-in.**
  - With half the zoom-in drift fed forward, the tallest head sat at the
    top edge for 1-3 s of every seed's zoom-in.
  - A group now takes the whole drift (`_GROUP_ZOOM_FEED_SHARE` 1.0); one
    person stays at half (the Sunday A finding above).
  - Head at the top edge, 140-152 s, mean of 6 seeds: 1.6 s → 0.7 s. R
    seed 2's stall at 2196 is gone (3159 at 146 s).

Results against 70d6a41 (virtual 6 seeds, Sunday 6 seeds):

| | 70d6a41 | now |
|---|---|---|
| R in shot / well framed | 99.4% / 81.8% | 99.8% / 83.1% |
| R zoom pumps / longest loss | 4.0 min⁻¹ / 1.8 s | 2.4 min⁻¹ / 0.4 s |
| R head at the top edge (whole run) | 5.1 s | 3.7 s |
| crowd single in shot / on the speaker | 82.4% / 67.7% | 85.2% / 70.6% |
| crowd single on someone else | 50 s | 45 s |
| crowd duo well framed / zoom pumps | 39.8% / 3.2 min⁻¹ | 55.2% / 2.2 min⁻¹ |
| crowd duo on A and B / on someone else | 48.4% / 77 s | 45.6% / 93 s |
| P, Q | | unchanged |
| Sunday singles framed | 86.2% | 86.2% |
| Sunday groups framed | 53.5% | 52.7% |

"On the speaker" here is a stricter identity measure than the previous
section's: the controller's live box contains every target's head and
torso. So 70d6a41 reads differently than in that table.

The Sunday group figure is the full feed-forward: at half it is 53.5%, at
0.75 it is 52.5%. Groups' head cut went 1% → 0%. Crowd single seed 1's note
at 79 s is fixed (on someone else 74 s → 25 s). Seeds 0 and 3 still lose
the speaker at 78 s.

Tried and dropped (measured):
- Height weight 0.75 around crossings: crowd single on the speaker 82%, but
  Sunday A 100% → 61%. At 0.5, A 75%.
- The speaker in A is penalised for 6% under their learned height, while
  the neighbour's box is cut by the frame edge and escapes the penalty. So
  I tried:
  - an 8% dead zone, which loses most of the crowd gain;
  - a penalty relative to the best complete box, which fixes A but costs D
    88 → 70% at weight 1.0, and at 0.5 gains little (M −3).
- Scaling the hip estimate by head-to-shoulder: at telephoto that unit is
  0.03-0.06 and noisy, so the guessed hips jumped 0.36-0.84 of the frame.
- Refusing a group ID trade while its owner is seen and refused elsewhere:
  R lost the pair for minutes after 220 s.

Still open:
- Crowd duo:
  - B stops in front of the musician and B's detector ID moves to the
    musician behind (48 s).
  - A's ID passes to someone crossing in front (56 s); A's lock is retired
    at 75 s.
- Crowd single seeds 0/3, 78 s: the speaker sets off left past the musician
  just as the crossing starts. The crossing prediction uses the speed at
  that moment (−0.035/s against his −0.07/s), so the still musician sits on
  the prediction. Height separates them (20% shorter), but at weight 0.25
  it doesn't outvote the distance.

New test file: `test_dev_pair_zoom_notes.py`; each test fails on 70d6a41.

## 2026-11-07 (later): a climb through a crossing (the user's notes on d016cf9)

Notes, virtual 10_crowd_single seed 1:
- 118.6 s: "the speaker is being cutoff".
- 150.0 s: "started following the wrong person".

What each note was, and the change:
- **118 s: the tilt stopped through a crossing while the speaker climbed.**
  - The speaker went up the stage steps while an usher passed in front.
    The lock withheld identity on two analyses in three, and the crossing
    hold (`hold_still`) set the tilt to zero on each of them. The tilt went
    stop-go and the head left the top of the frame for 1.5-2 s.
  - The hold now keeps the speaker's own vertical speed (`_trusted_vy`) for
    up to `_HOLD_CLIMB_SECONDS` (0.6 s) after the last live analysis. The
    pan still holds: carrying the pan on as well handed the 78 s crossing
    to the musician in two seeds. People crossing in front move sideways,
    so the vertical speed is the speaker's alone.
  - A box pinned at the top edge (|y| ≤ `_IMAGE_EDGE`) also no longer reads
    as a head at the edge. The headroom rule takes the head as
    `_TOP_CUT_HEAD` (0.20) above the frame, less the camera's progress
    since the frame. A box that reaches above the frame (y < -edge) carries
    its own estimate and is used as is (the still-subject test, head at
    -0.05, needs that).
- **150 s: not fixed. Both cameras swap the speaker and a crosser.**
  - At 146 s the speaker and the person 0.4 m beside them set off in
    opposite directions from standing and pass each other in ~0.2 s.
    Neither had a measured speed before the overlap.
  - The PTZ associator and the Audience associator both keep the IDs by
    position, so both swap at 146.75 s; no witness can catch it. Clothing
    is the only cue left; see "appearance" below.
- **Found on the way, not changed: a drifted Audience offset.**
  - At 127 s the Audience binding passed to someone beside the speaker. The
    offset learning (alpha 0.18, trusted offset updated every frame)
    followed them, and the binding dropped at 135 s with a trusted offset
    of -0.12. After that the real speaker's Audience detection (offset ~0)
    failed `_offset_consistent` for the rest of the run.
  - Tried: restore the offset proven at the binding's verification when a
    binding is cleared. It brings the witness back, but measured mixed
    (crowd duo well framed 58.3% → 53.7%, crowd single worse). Left out.

Measurement note: virtual results depended on machine load.
`_stop_continuous_motion` stamped the fast-analysis hold with
`time.monotonic()` while the cycle runs on its own clock; the fast mode's
clock runs ahead of the wall clock, so the hold was lost by however far a
run had pulled ahead. The same code gave crowd single seed 0 in shot 86% at
21:15 and 78% at 22:12. The in-cycle stops now take the cycle's `now` (no
change live, where the two clocks agree). P's baseline moved most (in shot
93.3% → 97.3%); compare only runs made after this fix.

Results against d016cf9, both with the clock fix (virtual 6 seeds, Sunday 6
seeds):

| | d016cf9 | now |
|---|---|---|
| crowd single in shot / well framed | 82.6% / 76.4% | 88.2% / 80.0% |
| crowd single head at top edge / longest loss | 4.4 s / 6.8 s | 0.9 s / 5.6 s |
| crowd single on the speaker / on someone else | 76.1% / 35 s | 76.4% / 35 s |
| crowd duo in shot / well framed | 66.0% / 57.8% | 70.4% / 59.0% |
| crowd duo head at top edge | 2.7 s | 1.3 s |
| P in shot / well framed | 97.3% / 91.3% | 97.2% / 91.1% |
| R well framed / head at top edge | 82.9% / 0.5 s | 82.5% / 0.2 s |
| tilt reversals P / R / Q | 6.2 / 7.3 / 12.4 min⁻¹ | 7.2 / 8.2 / 13.3 min⁻¹ |
| Sunday singles / groups framed | 85.2% / 54.1% | 85.6% / 54.1% |

The extra tilt reversals are the cost of the harder push on a cut head.

Still open:
- The 78 s musician crossing in crowd single fails in 1-2 seeds of 6 and
  flips with tiny timing changes.
- Appearance: two people who overlap and part with no prior motion cannot
  be told apart by position, size or speed. A clothing cue would cost
  per-frame work on the ProPresenter Mac and has not been tried.

## Debugging tools (`testing/tools/ptz_debug/`)

- `ptz_telemetry_logger.py OUT.jsonl`: 10 Hz poll of the Dev API.
  Read-only; never touches ProPresenter.
- `motion.py`, `align.py`, `annotate.py`: align a diagnostic recording to
  telemetry by camera motion, and render the annotated debug video.
- `stage_rate.py DT COUNTS OUT.json`: run the stage motion matrix at any
  decision interval (0.25 = 4/s, 0.125 = 8/s, 0.083 = 12/s).
- `trace.py COUNT KIND SPEED DIR PROFILE DT [EVERY]`: step-by-step trace of
  one stage case (truth vs detection vs pose vs speed).
- `stage_rate.py adaptive COUNTS OUT.json`: matrix at 12/s ticks with PTZ
  detections refreshed at the automation's requested rate.
- `vision_cost.py PTZ_VIDEO [FRAMES]`: CPU cost per analysis.
- `onscreen.py TELEMETRY START END`: per-run on-screen metrics. Its LOST
  detection uses continuity tracking and can be fooled by camera swings;
  confirm with the video.
- `replay_lock.py TELEMETRY ARM END [--strict] [--every N]`: replay recorded
  detections through `SubjectTargetLock` to check identity changes.
- `smoothness.py TELEMETRY START END`: picture-motion smoothness (reversals
  and starts per minute, speed jumps, zoom busy) from the logged poses.
- `stage_rate.py DT COUNTS OUT [--noisy] [--model-error]`: also prints
  smoothness; use both flags to judge watchability.
- `sunday_closed_loop.py extract|run ...`: re-run real Sunday motion
  closed loop (see the 2026-10-20 section). The paths for runs A-O must be
  re-extracted from the telemetry; they are not committed.
- `replay_lock.py ... --json OUT --quiet`: machine-readable lock replay.

Run tests with main's venv: `/Users/icas/Github/ICAS-Clicker-LIVE/testing/.venv/bin/python -m pytest`
(dev has no venv). The stage tools use the framework Python with
`PYTHONPATH=Production_Hub_App:.` and run from the dev root.

## Other open items

- Camera-permission lambda crash (above), offered as a separate task.
- The record-button fix is not on main yet.
- CPU/GPU cost next to ProPresenter at 12/s has not been measured live.
- `recording_fps: 30` is in the shared profile (the production app wrote it).
- A look-alike crossing (two similar people swapping places) has no test.
