# Virtual stage

A 3D model of the ICAS sanctuary and its two cameras for testing PTZ tracking
without a live service. Run everything from the repo root with the framework
Python and `PYTHONPATH=Production_Hub_App:.`.

```
python3 -m testing.tools.virtual_stage.server        # viewer at http://127.0.0.1:8700/
python3 -m testing.tools.virtual_stage.fast live_20261025_R [--seed N] [--set velocity_controller._HEADROOM=0.12]
PYTHONPATH=$(python3 -m testing.tools.virtual_stage.codever 749e7b1):. python3 -m testing.tools.virtual_stage.fast live_20261025_R
python3 -m testing.tools.virtual_stage.recreate [--sheets DIR]   # rebuild the live-test scenes
python3 -m testing.tools.virtual_stage.fit_room                  # refit room + cameras to the calibration photos
```

- **Room and cameras** (`venue.py`, `optics.py`): fitted by `fit_room.py` to the
  live calibration photos (median 6 px landmark error). The PTZ uses AW motor
  units, the measured speed model, and per-axis, zoom-dependent rate errors
  (`CameraTruth`).
- **People** (`cast.py`, `extract_people.py`): real cut-outs from the diagnostic
  recordings, with Vision joints as the truth for torso, head and hands.
  They are git-ignored under `testing/benchmarks/outputs/virtual_stage/people/`.
- **Scenes** (`scenes/*.json`): scripted ones (`01`-`09`) and recreated live
  tests (`live_20261025_P/Q/R`). In a recreated test the people are placed from
  the Audience camera's detections, and `live_20261025_labels.json` (labelled by
  eye) says who is who. The PTZ starts from the operator's shot at arm, and
  only the tracking under test moves it after that. The real camera's track is
  kept as `reference`, used only for scoring and display.
- **Fast mode** (`fast.py`): the real `PtzAutomationService` in-process against
  the virtual AW-HE120 and the virtual calibration, with a Vision-like detector,
  at ~40x real time. Each viewer run is a subprocess, so it runs current code;
  `codever.py` runs any commit.
- **Live mode** (viewer → "Live with Production Hub"): unmodified Production Hub
  Dev on its own `PRODUCTION_HUB_HOME`, which sees rendered NDI feeds and drives
  the virtual camera over the real AW HTTP protocol. This mode is written but
  has not been run end to end yet.
- **Viewer**: shows the simulated vs the real camera path vs the real PTZ
  recording, scores computed from truth, 👍/👎 notes saved per run (`notes.json`),
  and A/B comparison.

Runs, notes, code exports and transcoded recordings are written under
`testing/benchmarks/outputs/virtual_stage/` (git-ignored).
