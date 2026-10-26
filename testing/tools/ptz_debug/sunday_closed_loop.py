"""Re-run real Sunday motion through the tracking, closed loop.

Usage (from the repo root):
  PYTHONPATH=Production_Hub_App:. sunday_closed_loop.py extract TELEMETRY.jsonl ARM END PATHS.json
  PYTHONPATH=<version>/Production_Hub_App:. sunday_closed_loop.py run PATHS.json NAME OUT.json [--release]
  sunday_closed_loop.py segments TELEMETRY.jsonl      (armed stretches, UTC)
  PYTHONPATH=<version>/Production_Hub_App:. sunday_closed_loop.py suite PATHS_DIR LABEL [--seeds N] [run options]

The Audience camera never moves, so its detections record where everyone
really was. This extracts the speaker (the person the PTZ locked at arm time,
followed through the Audience view) and every bystander, rescales their
paths into the stage simulator, and lets the tracking under test drive a
simulated AW-HE120 with live-like box jitter, 0.25 s video delay, motor
delay, and a speed model that is wrong by 1.5x (pan) / 2.5x (tilt).

A recorded camera cannot be re-aimed, so open-loop replays stop being fair
once a version points the camera somewhere else; this does not have that
problem. It is still a model: occlusion is approximated from the Audience
view, and the simulator's geometry is not the sanctuary's.
"""
import json
import math
import random
import sys
from dataclasses import replace
from datetime import datetime
from pathlib import Path

sys.path[:0] = [".", ]
import testing.harness.stage_simulation as sim  # noqa: E402
from testing.harness.ptz_tracking import (  # noqa: E402
    build_geometry, ptz_view_box, reference_rect_to_ptz_image, run_scenario, scenario,
)
from production_hub.tracking.models import BodyAnchors, NormalizedRect  # noqa: E402
from production_hub.tracking.ptz_geometry import PtzGeometryModel, PtzMotorPose  # noqa: E402
from production_hub.video.models import VideoSourceKey  # noqa: E402
from production_hub.integrations.panasonic_awp import speed_model  # noqa: E402

DT = 1 / 12


def ts(stamp):
    return datetime.fromisoformat(stamp).timestamp()


def extract(path, arm, end):
    """Per Audience analysis: (time, {track_id: (cx, cy, w, h)}, speaker_id).

    The speaker is the Audience detection the subject lock has *verified*
    against the PTZ (strict identity, current code); between verifications
    they are followed by continuity. Run this with the current code only.
    """
    from production_hub.tracking.target_lock import SubjectTargetLock
    from production_hub.tracking.models import TrackedSubject, TrackingSnapshot, TrackingState
    from testing.harness.ptz_tracking import locked_relocalization

    def snap(source, payload, stamp):
        return TrackingSnapshot(source=source, state=TrackingState.RUNNING, last_analysis_monotonic=stamp,
                                subjects=tuple(TrackedSubject(
                                    track_id=s["id"], bounds=NormalizedRect(s["bounds"]["x"], s["bounds"]["y"],
                                                                           s["bounds"]["width"], s["bounds"]["height"]),
                                    confidence=s["confidence"], selected=s["selected"], age_frames=s["ageFrames"],
                                    last_seen_monotonic=stamp) for s in payload["subjects"]))

    geometry = PtzGeometryModel.load_active(Path.home() / "Library/Application Support/Production Hub")
    lock = SubjectTargetLock()
    lock.strict_identity = True
    reloc = locked_relocalization()
    frames, last, speaker_pos = [], None, None
    for line in open(path):
        row = json.loads(line)
        t = row["wall_utc"][11:19]
        if not (arm <= t <= end) or "tracking" not in row:
            continue
        pose = (row.get("automation") or {}).get("actualPose")
        key = (row["tracking"]["ptz"]["analyzedSequence"], row["tracking"]["audience"]["analyzedSequence"])
        if key == last or not pose:
            continue
        last = key
        now = ts(row["wall_utc"])
        lock.update(snap(VideoSourceKey.PTZ, row["tracking"]["ptz"], now),
                    snap(VideoSourceKey.AUDIENCE, row["tracking"]["audience"], now),
                    reloc, geometry, PtzMotorPose(pose["pan"], pose["tilt"], pose["zoom"]),
                    minimum_age_frames=2, now=now)
        people = {
            s["id"]: (s["bounds"]["x"] + s["bounds"]["width"] / 2, s["bounds"]["y"] + s["bounds"]["height"] / 2,
                      s["bounds"]["width"], s["bounds"]["height"])
            for s in row["tracking"]["audience"]["subjects"]
        }
        speaker = None
        locked = lock._locks[0] if lock._locks else None
        if locked is not None and locked.audience_verified and locked.audience_track_id in people:
            speaker = locked.audience_track_id
        elif speaker_pos is not None and people:
            nearest = min(people, key=lambda k: math.dist(people[k][:2], speaker_pos))
            if math.dist(people[nearest][:2], speaker_pos) < 0.04:
                speaker = nearest
        if speaker is not None:
            speaker_pos = people[speaker][:2]
        frames.append((now, people, speaker))
    return frames


UPPER_BODY = (0.12, 0.30, 0.70)  # head, shoulders, hips as fractions of an Audience box


def _upper_body(cx, cy, w, h):
    top = cy - h / 2
    head, shoulders, hips = UPPER_BODY
    return BodyAnchors(head_x=cx, head_y=top + head * h, head_top=top, shoulder_x=cx,
                       shoulder_y=top + shoulders * h, hip_x=cx, hip_y=top + hips * h)


def build_case(frames, name):
    first = next((f for f in frames if f[2] is not None), None)
    if first is None:
        raise SystemExit("speaker never identified")
    sx, sy, sw, sh = first[1][first[2]]
    scale = 0.012 / max(0.01, sw)
    t0, t1 = frames[0][0], frames[-1][0]
    def to_sim(anchors):
        return anchors.mapped(scale, .40 - sx * scale, scale, .57 - sy * scale)

    steps, index = [], 0
    last_speaker = ((sx, sy, sw, sh), _upper_body(sx, sy, sw, sh))
    names = {}
    for k in range(int((t1 - t0) / DT)):
        t = t0 + k * DT
        while index + 1 < len(frames) and frames[index + 1][0] <= t:
            index += 1
        _, people, speaker = frames[index][:3]
        extra = frames[index][3] if len(frames[index]) > 3 else {}
        people_now = []
        visible = speaker is not None
        if visible:
            # Rebuilt speaker (pose_paths.py): smoothed torso, real gestures.
            rebuilt = extra.get("speaker")
            if rebuilt is not None:
                last_speaker = (tuple(rebuilt["box"]), BodyAnchors(**rebuilt["body"]))
            else:
                last_speaker = (people[speaker], _upper_body(*people[speaker]))
        (cx, cy, w, h), anchors = last_speaker
        people_now.append(sim.StagePerson(
            "speaker", x=.40 + (cx - sx) * scale, y=.57 + (cy - sy) * scale,
            width=w * scale, height=h * scale, seen_by_ptz=visible, seen_by_audience=visible,
            anatomy=to_sim(anchors),
        ))
        for track, (bx, by, bw, bh) in people.items():
            if track == speaker:
                continue
            label = names.setdefault(track, f"by{len(names)}")
            people_now.append(sim.StagePerson(
                label, x=.40 + (bx - sx) * scale, y=.57 + (by - sy) * scale,
                width=bw * scale, height=bh * scale, anatomy=to_sim(_upper_body(bx, by, bw, bh)),
            ))
        steps.append(tuple(people_now))
    return scenario(name, steps, initial_pose=sim.PtzMotorPose(round(46000 - .40 * 9000), round(32000 + .57 * 5200), 3450),
                    warmup_steps=12), steps


class Noisy:
    def __init__(self, inner, seed, scale=1.0):
        self.inner, self.rng, self.scale = inner, random.Random(seed), scale

    def __call__(self, video, now, index):
        self.inner(video, now, index)
        snap = video.tracking.values[VideoSourceKey.PTZ]
        def g(mean, sigma):
            return self.rng.gauss(mean, sigma * self.scale)
        clone = snap.copy()
        def jitter(s):
            # Box jitter as live Vision; pose joints wobble about half as much.
            body = None if s.body is None else s.body.mapped(1.0, g(0, .006), 1.0, g(0, .008))
            return replace(s, bounds=NormalizedRect(
                s.bounds.x + g(0, .012), s.bounds.y + g(0, .02),
                s.bounds.width * (1 + g(0, .05)), s.bounds.height * (1 + g(0, .06))), body=body)
        clone.subjects = tuple(jitter(s) for s in snap.subjects)
        video.tracking.values[VideoSourceKey.PTZ] = clone


HEADROOM = 0.10  # head top, as a fraction of frame height from the top


def _quantile(values, q):
    if not values:
        return 0.0
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, int(q * len(ordered)))]


def evaluate(recording, case, trace=None):
    geometry = build_geometry()
    visible = lost = wrong = framed = wide = tight = 0
    head_cut = limb_cut = 0
    torso_errors, head_errors = [], []
    worst = current = 0.0
    pans, tilts, zooms = [], [], []
    steps = list(zip(recording.steps, case.all_steps))[case.warmup_steps:]
    for record, truth in steps:
        view = ptz_view_box(geometry, PtzMotorPose(record.pan, record.tilt, record.zoom))
        speaker = truth[0]
        pans.append(record.pan); tilts.append(record.tilt); zooms.append(record.zoom)
        box = reference_rect_to_ptz_image(speaker.rect, view)
        if trace is not None:
            trace.append({"t": round(len(pans) * DT, 2), "pose": [record.pan, record.tilt, record.zoom],
                          "speaker": [round(box.center[0], 3), round(box.y, 3), round(box.height, 3)],
                          "seen": speaker.seen_by_ptz,
                          "others": [round(reference_rect_to_ptz_image(p.rect, view).center[0], 3) for p in truth[1:]]})
        if not speaker.seen_by_ptz:
            continue  # occluded in reality: nobody could frame them
        # The person is in frame when their torso and head are; a hand or
        # an arm past the edge is a framing fault, scored separately.
        body = speaker.body.between(speaker.rect, box)
        torso_x = body.torso_x
        okay = .03 <= torso_x <= .97 and 0.0 <= body.head_y <= .8
        if okay:
            visible += 1; current = 0.0
            torso_errors.append(abs(torso_x - .5))
            head_errors.append(abs(body.head_top - HEADROOM))
            head_cut += body.head_top < 0.0
            limb_cut += box.y < 0.0 or box.x < 0.0 or box.x + box.width > 1.0
            # A usable shot, not merely somewhere in frame: head not cut
            # and the person neither a speck (gone wide) nor bursting out.
            if .30 <= box.height <= 1.1 and body.head_top >= -.01:
                framed += 1
            elif box.height < .30:
                wide += 1
            else:
                tight += 1
        else:
            lost += 1; current += DT; worst = max(worst, current)
            if any(.25 <= reference_rect_to_ptz_image(p.rect, view).center[0] <= .75 for p in truth[1:]):
                wrong += 1
    minutes = max(1e-6, len(steps) * DT / 60)

    def reversals(values):
        moves = [b - a for a, b in zip(values, values[1:]) if b != a]
        return sum(1 for a, b in zip(moves, moves[1:]) if (a > 0) != (b > 0))

    def zoom_pumps(values, minimum=60):
        swings, current = [], 0
        for a, b in zip(values, values[1:]):
            move = b - a
            if move and current and (move > 0) != (current > 0):
                swings.append(current)
                current = 0
            current += move
        swings.append(current)
        return sum(1 for a, b in zip(swings, swings[1:]) if abs(a) >= minimum and abs(b) >= minimum)

    def visible_reversals(axis, values, minimum=0.02):
        # Reversals a viewer sees: the picture swung at least 2% of the
        # frame one way, then at least 2% back.
        swings, current = [], 0.0
        for a, b, zoom in zip(values, values[1:], zooms[1:]):
            move = (b - a) / speed_model.frame_units(axis, zoom)
            if move and current and (move > 0) != (current > 0):
                swings.append(current)
                current = 0.0
            current += move
        swings.append(current)
        return sum(1 for a, b in zip(swings, swings[1:]) if abs(a) >= minimum and abs(b) >= minimum)
    total = max(1, visible + lost)
    return {
        "speaker_in_shot": visible / total, "well_framed": framed / total,
        "too_wide": wide / total, "too_tight": tight / total,
        # Framing accuracy while in frame: torso off centre (frame widths),
        # head top off the headroom target (frame heights), cut head/limbs.
        "torso_error_p50": _quantile(torso_errors, .5), "torso_error_p90": _quantile(torso_errors, .9),
        "head_error_p50": _quantile(head_errors, .5), "head_error_p90": _quantile(head_errors, .9),
        "head_cut": head_cut / max(1, visible), "limb_cut": limb_cut / max(1, visible), "longest_loss_s": worst,
        "framing_someone_else_s": wrong * DT,
        "pan_rev_min": reversals(pans) / minutes, "tilt_rev_min": reversals(tilts) / minutes,
        "pan_visible_rev_min": visible_reversals("pan", pans) / minutes,
        "tilt_visible_rev_min": visible_reversals("tilt", tilts) / minutes,
        "pan_small_rev_min": visible_reversals("pan", pans, 0.005) / minutes,
        "tilt_small_rev_min": visible_reversals("tilt", tilts, 0.005) / minutes,
        "zoom_busy": sum(1 for a, b in zip(zooms, zooms[1:]) if a != b) / max(1, len(zooms) - 1),
        # In/out pumping: zoom moves of at least 60 units that reverse.
        "zoom_pumps_min": zoom_pumps(zooms) / minutes,
        "minutes": minutes,
    }


def armed_segments(path, minimum=10.0):
    """(start, end) UTC HH:MM:SS of each armed stretch at least ``minimum`` s long."""
    segments, start, last = [], None, None
    for line in open(path):
        row = json.loads(line)
        armed = bool((row.get("automation") or {}).get("armed"))
        stamp = row["wall_utc"]
        if armed and start is None:
            start = stamp
        if not armed and start is not None:
            segments.append((start, last))
            start = None
        last = stamp
    if start is not None:
        segments.append((start, last))
    return [(a[11:19], b[11:19]) for a, b in segments if ts(b) - ts(a) >= minimum]


def suite(argv):
    """suite PATHS_DIR LABEL [--seeds N] [--groups C,E,R] [run options...]

    Runs every PATHS_DIR/*.json under each seed in parallel subprocesses
    (with this process's PYTHONPATH), writes PATHS_DIR/results/LABEL/, and
    prints a time-weighted summary of the single-speaker runs plus groups.
    """
    import os
    import subprocess
    from concurrent.futures import ThreadPoolExecutor

    folder, label = Path(argv[1]), argv[2]
    rest = argv[3:]
    seeds = int(rest[rest.index("--seeds") + 1]) if "--seeds" in rest else 3
    groups = set(rest[rest.index("--groups") + 1].split(",")) if "--groups" in rest else {"C", "E", "R"}
    passthrough = [a for i, a in enumerate(rest)
                   if a not in ("--seeds", "--groups") and (i == 0 or rest[i - 1] not in ("--seeds", "--groups"))]
    out = folder / "results" / label
    out.mkdir(parents=True, exist_ok=True)
    jobs = [(path, seed) for path in sorted(folder.glob("*.json")) for seed in range(seeds)]

    def run(job):
        path, seed = job
        target = out / f"{path.stem}-{seed}.json"
        subprocess.run([sys.executable, __file__, "run", str(path), path.stem, str(target),
                        "--seed", str(seed), *passthrough],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=os.environ, check=False)
        return json.load(open(target)) if target.exists() else None

    with ThreadPoolExecutor(max_workers=os.cpu_count() or 8) as pool:
        results = [r for r in pool.map(run, jobs) if r]

    def weighted(rows, key):
        minutes = sum(r["minutes"] for r in rows)
        return sum(r[key] * r["minutes"] for r in rows) / max(1e-9, minutes)

    for title, rows in (("single", [r for r in results if r["name"] not in groups]),
                        ("groups", [r for r in results if r["name"] in groups])):
        if not rows:
            continue
        print(f"{label} {title}: framed {100 * weighted(rows, 'well_framed'):.1f}% "
              f"(wide {100 * weighted(rows, 'too_wide'):.0f}% tight {100 * weighted(rows, 'too_tight'):.0f}%) "
              f"in-frame {100 * weighted(rows, 'speaker_in_shot'):.1f}% "
              f"else {sum(r['framing_someone_else_s'] for r in rows) / seeds:.0f}s/seed "
              f"worst {max(r['longest_loss_s'] for r in rows):.1f}s | "
              f"pan vis {weighted(rows, 'pan_visible_rev_min'):.1f} small {weighted(rows, 'pan_small_rev_min'):.1f} "
              f"tilt vis {weighted(rows, 'tilt_visible_rev_min'):.1f} small {weighted(rows, 'tilt_small_rev_min'):.1f} | "
              f"torso off {weighted(rows, 'torso_error_p50'):.3f}/{weighted(rows, 'torso_error_p90'):.3f} "
              f"head off {weighted(rows, 'head_error_p50'):.3f}/{weighted(rows, 'head_error_p90'):.3f} "
              f"head cut {100 * weighted(rows, 'head_cut'):.0f}% limb cut {100 * weighted(rows, 'limb_cut'):.0f}% | "
              f"zoom busy {100 * weighted(rows, 'zoom_busy'):.0f}% pumps {weighted(rows, 'zoom_pumps_min'):.1f}/min")
        by_run = {}
        for r in rows:
            by_run.setdefault(r["name"], []).append(r)
        print("   " + " ".join(
            f"{name}:{100 * sum(x['well_framed'] for x in rs) / len(rs):.0f}%/p{sum(x['zoom_pumps_min'] for x in rs) / len(rs):.0f}"
            for name, rs in sorted(by_run.items())))


def main(argv):
    if argv[0] == "suite":
        suite(argv)
        return
    if argv[0] == "segments":
        for start, end in armed_segments(argv[1]):
            print(start, end)
        return
    if argv[0] == "extract":
        _, path, arm, end, out = argv[:5]
        frames = extract(path, arm, end)
        json.dump([[t, {str(k): v for k, v in people.items()}, speaker] for t, people, speaker in frames], open(out, "w"))
        print(f"{len(frames)} analyses, speaker verified/followed in {sum(f[2] is not None for f in frames)}")
        return
    _, paths_file, name, out = argv[:4]
    dev = "--release" not in argv
    # --set module.CONSTANT=value overrides a tuning constant (ablations).
    for item in [a for a in argv if a.startswith("--set=")]:
        target, value = item[len("--set="):].split("=")
        module_name, constant = target.rsplit(".", 1)
        module = __import__(f"production_hub.tracking.{module_name}", fromlist=[constant])
        setattr(module, constant, type(getattr(module, constant))(value))
    frames = [(item[0], {int(k): tuple(v) for k, v in item[1].items()}, item[2], *item[3:])
              for item in json.load(open(paths_file))]
    case, _ = build_case(frames, name)
    case = replace(case, motion_easing_enabled=dev, tracking_refinements_enabled=dev)

    rate_error = tuple(map(float, argv[argv.index("--rate-error") + 1].split(","))) if "--rate-error" in argv else (1.5, 2.5)

    def camera(pose):
        c = sim.DelayedPanasonic(pose, delay=.15, response=.12)
        c.rate_error = rate_error
        return c
    seed = int(argv[argv.index("--seed") + 1]) if "--seed" in argv else 0
    jitter = float(argv[argv.index("--jitter") + 1]) if "--jitter" in argv else 1.0
    effects = Noisy(sim.ObservationEffects(latency=.25), sum(map(ord, name)) + 1000 * seed, jitter)
    recording = run_scenario(case, decision_interval=DT, camera_factory=camera, observation_transform=effects)
    trace = [] if "--trace" in argv else None
    result = {"name": name, "armed": recording.armed, **evaluate(recording, case, trace)}
    if trace is not None:
        json.dump(trace, open(argv[argv.index("--trace") + 1], "w"))
    json.dump(result, open(out, "w"))
    print(json.dumps(result))


if __name__ == "__main__":
    main(sys.argv[1:])
