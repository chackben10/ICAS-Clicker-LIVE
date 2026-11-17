# Stream Deck 1.1.0 release verification

Verified on this Apple silicon Mac on 2026-11-17. This record covers the software release; it is not certification of every connected booth output.

## Software checks

- Fast regression suite: 563 passed.
- Complete quick release suite: 583 Python/UI/performance checks passed, 207 local browser checks passed in each of Chromium and WebKit, and 15 Swift tests plus the C/NDI bridge and app build passed. The 16 deployed-site smoke checks in each browser are opt-in and were not run; live NDI output is outside quick mode.
- Final quick report: `testing/benchmarks/outputs/20261117-164312-511e6e2-quick/summary.json` (local ignored artifact).
- Packaged production startup passed using an isolated data folder with hardware integrations and automations disabled.
- Production ignores a saved Dev input-test setting, reports input monitoring disabled, and does not collect input receipts. The production editor omits the monitor, test-mode switch and monitor timer. Dev retains those features.
- The app's Apple Development signature passes deep, strict verification. The app is a local development-signed build, not a notarized distribution.
- Both setup files are bundled in the app. The plugin contains the same profile as the standalone installer, with all 36 key and six encoder bindings, the correct + XL model and profile page reference, and no embedded access tokens.
- SHA256SUMS records the two versioned installers. Layout, choices and colors remain in the user's Hub data folder; they are not embedded in the installers.

The signed app was installed at `/Applications/Production Hub.app` and opened successfully. Its actual Stream Deck editor showed the saved choices, layout controls and bottom setup helper, with no developer monitor. Its running API reported `inputMonitoring: false`, `testMode: false`, 36 keys and six dials. The installed Elgato plugin was updated to 1.1.0 while preserving local connection settings.

## Physical and downstream scope

The earlier input-test session confirmed Hub receipt of all 36 physical keys and Dial A rotation/push. It did not establish physical operation of dials B-F or touch-strip taps. Input receipt is distinct from successful cue output.

ProPresenter, OBS, the Panasonic camera and MIDI were unavailable during release verification. End-to-end logo/macro execution, audio clear/playback, camera behavior, OBS transitions and operation during a WAN outage still require a protected booth rehearsal. No live-output certification is claimed.

## Browser test correction

The original quick run exposed two existing browser checks waiting for network idle on continuously polling control pages. Those checks now wait for completed document loading and the actual control, assert a successful response, and require the control to exist before dispatch. JavaScript error assertions remain. All 12 focused button checks passed in Chromium and WebKit. No performance baseline was changed.
