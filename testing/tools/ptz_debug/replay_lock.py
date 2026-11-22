"""Replay recorded detections through SubjectTargetLock (no camera, no app).

Usage: replay_lock.py TELEMETRY.jsonl ARM_UTC END_UTC [--strict] [--every N]

Feeds each new PTZ/Audience analysis from a telemetry log into a fresh lock
armed at ARM_UTC, with the live calibration geometry and the camera's
recorded pose, and prints which PTZ detection the lock claims. Compare the
claimed detector IDs against the video to see where identity went wrong and
whether a change would have kept it. The Audience view is mapped to the
reference with an identity transform (a fixed, approved camera).
"""
import json
import sys
from datetime import datetime
from pathlib import Path

sys.path[:0] = ["Production_Hub_App", "."]
from production_hub.tracking.models import NormalizedRect, TrackedSubject, TrackingSnapshot, TrackingState
from production_hub.tracking.ptz_geometry import PtzGeometryModel, PtzMotorPose
from production_hub.tracking.target_lock import SubjectTargetLock
from production_hub.video.models import VideoSourceKey
from testing.harness.ptz_tracking import locked_relocalization


def snapshot(source, payload, stamp):
    subjects = tuple(
        TrackedSubject(
            track_id=s["id"],
            bounds=NormalizedRect(s["bounds"]["x"], s["bounds"]["y"], s["bounds"]["width"], s["bounds"]["height"]),
            confidence=s["confidence"], selected=s["selected"], age_frames=s["ageFrames"],
            last_seen_monotonic=stamp,
        )
        for s in payload["subjects"]
    )
    return TrackingSnapshot(source=source, state=TrackingState.RUNNING, subjects=subjects,
                            last_analysis_monotonic=stamp)


def main(argv):
    path, arm, end = argv[:3]
    strict = "--strict" in argv
    every = int(argv[argv.index("--every") + 1]) if "--every" in argv else 1
    json_out = argv[argv.index("--json") + 1] if "--json" in argv else None
    quiet = "--quiet" in argv
    records = []
    geometry = PtzGeometryModel.load_active(Path.home() / "Library/Application Support/Production Hub")
    reloc = locked_relocalization()
    lock = SubjectTargetLock()
    lock.strict_identity = strict
    last = None
    count = 0
    for line in open(path):
        row = json.loads(line)
        t = row["wall_utc"][11:23]
        if not (arm <= t[:8] <= end) or "tracking" not in row:
            continue
        a = row.get("automation") or {}
        pose = a.get("actualPose")
        if not pose:
            continue
        key = (row["tracking"]["ptz"]["analyzedSequence"], row["tracking"]["audience"]["analyzedSequence"])
        if key == last:
            continue
        last = key
        now = datetime.fromisoformat(row["wall_utc"]).timestamp()
        ptz = snapshot(VideoSourceKey.PTZ, row["tracking"]["ptz"], now)
        audience = snapshot(VideoSourceKey.AUDIENCE, row["tracking"]["audience"], now)
        result = lock.update(ptz, audience, reloc, geometry,
                             PtzMotorPose(pose["pan"], pose["tilt"], pose["zoom"]),
                             minimum_age_frames=2, now=now)
        count += 1
        if json_out:
            claimed = []
            for item in lock._locks:
                hit = next((s for s in result.ptz.subjects if s.track_id == item.lock_id), None)
                if hit is not None:
                    raw = next((s for s in ptz.subjects if s.bounds == hit.bounds), None)
                    ref = geometry.ptz_rect_to_reference(hit.bounds, PtzMotorPose(pose["pan"], pose["tilt"], pose["zoom"]))
                    claimed.append({"lock": item.lock_id, "track": raw.track_id if raw else None,
                                    "ref": ref.center, "h": ref.height, "img": [hit.bounds.x, hit.bounds.width]})
            records.append({"t": row["wall_utc"][11:23], "claimed": claimed,
                            "aud": result.audience_matches, "verified": result.verified_audience_matches,
                            "crossing": any(now < getattr(item, "crossing_until", 0) for item in lock._locks),
                            "seen": len(row["tracking"]["ptz"]["subjects"]), "locks": lock.lock_count,
                            "live_source": a.get("trackingSource")})
        if quiet or count % every:
            continue
        claimed = ", ".join(f"#{s.track_id} x{s.bounds.x:.2f}-{s.bounds.x + s.bounds.width:.2f} h{s.bounds.height:.2f}"
                            for s in result.ptz.subjects) or "-"
        seen = " ".join(f"#{s['id']}x{s['bounds']['x']:.2f}" for s in row["tracking"]["ptz"]["subjects"])
        crossing = any(now < getattr(item, "crossing_until", 0) for item in lock._locks)
        print(f"{t[3:]} claims [{claimed}] aud={result.audience_matches}/v{result.verified_audience_matches}"
              f"{' CROSSING' if crossing else ''} | seen {seen} | live src {a.get('trackingSource')}")
    _finish(records, json_out)


def _finish(records, json_out):
    if json_out:
        json.dump(records, open(json_out, "w"))


if __name__ == "__main__":
    main(sys.argv[1:])
