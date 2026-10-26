"""Rebuild a Sunday replay speaker with a torso and real gestures.

Usage (from the dev root):
  PYTHONPATH=Production_Hub_App:. pose_paths.py PATHS.json OUT.json [RECORDING_DIR]

The replay paths (sunday_closed_loop.py extract) hold the Audience camera's
boxes as the live tracker logged them: no pose, and limbs barely resolved at
~40x70 pixels. Each speaker is rebuilt as

- torso: the logged Audience box smoothed over ~0.7 s (a rolling median),
  so walking is real and box flicker is not;
- gestures: how far hands and arms reach beyond the torso, from Apple
  Vision body pose on the PTZ recording (the app's own detector), as a
  time series scaled to the person's size. The recorder's frame timing is
  only good to ~1 s (it stamps 30 fps, delivers 10-15 fps unevenly), which
  is fine for gesture dynamics but not for pairing frames with telemetry;
- without a recording, the raw Audience box around the smoothed torso.

Each path frame gains a fourth field {"speaker": {"box": [cx, cy, w, h],
"body": {...}}} in Audience/reference coordinates. Future live tests log the
anchors in telemetry directly and do not need this reconstruction.
"""
import json
import statistics
import sys
from datetime import datetime
from pathlib import Path

FIELDS = ("head_x", "head_y", "head_top", "shoulder_x", "shoulder_y", "hip_x", "hip_y")
SMOOTH_SECONDS = 0.7
# A person's height does not change: the Audience box flips between an
# upper-body and a full-body reading for seconds at a time, so the rebuilt
# speaker's height is the 85th percentile over a longer window.
HEIGHT_SECONDS = 12.0
HEIGHT_QUANTILE = 0.85
# ... and changes no faster than this fraction per second (walking toward
# or away from the camera); the windowed quantile could jump 1.3x at once.
HEIGHT_RATE = 0.15


def ts(stamp):
    return datetime.fromisoformat(stamp).timestamp()


def gesture_series(recording):
    """(time, left, right, up) reach beyond the torso, in units of the
    head-top-to-shoulder distance, for the most central person per frame."""
    import cv2
    from PySide6.QtGui import QImage
    from production_hub.tracking.apple_vision import AppleVisionPersonDetector

    manifest = json.load(open(recording / "manifest.json"))
    start, end = ts(manifest["started_at"]), ts(manifest["ended_at"])
    capture = cv2.VideoCapture(str(recording / manifest["files"]["ptz"]))
    count = int(capture.get(cv2.CAP_PROP_FRAME_COUNT))
    step = (end - start) / max(1, count)
    detector = AppleVisionPersonDetector()
    series = []
    for index in range(count):
        ok, frame = capture.read()
        if not ok:
            break
        if index % 2:
            continue
        rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
        h, w = rgb.shape[:2]
        image = QImage(rgb.data, w, h, w * 3, QImage.Format.Format_RGB888).copy()
        people = [c for c in detector.detect(image)
                  if c.body is not None and None not in (c.body.head_top, c.body.shoulder_y, c.body.torso_x)]
        if not people:
            continue
        item = min(people, key=lambda c: abs(c.body.torso_x - 0.5))
        body, box = item.body, item.bounds
        scale = body.shoulder_y - body.head_top
        if scale <= 0.01:
            continue
        aspect = w / h  # reach is measured in image units on both axes
        series.append((
            start + index * step,
            max(0.0, (body.torso_x - box.x) * aspect / scale),
            max(0.0, (box.x + box.width - body.torso_x) * aspect / scale),
            max(0.0, (body.head_top - box.y) / scale),
        ))
    return series


def main(argv):
    paths_file, out = argv[0], argv[1]
    recording = Path(argv[2]) if len(argv) > 2 else None
    frames = json.load(open(paths_file))
    series = []
    if recording:
        cache = Path(out).parent / "cache" / f"gestures-{recording.name}.json"
        cache.parent.mkdir(exist_ok=True)
        if cache.exists():
            series = [tuple(item) for item in json.load(open(cache))]
        else:
            series = gesture_series(recording)
            json.dump(series, open(cache, "w"))
    stamps = [item[0] for item in series]

    # The speaker's raw Audience box per frame, then its rolling median.
    raw = [(t, people[str(speaker)]) if speaker is not None and str(speaker) in people else (t, None)
           for t, people, speaker in frames]
    known = [(t, box) for t, box in raw if box is not None]
    known_t = [t for t, _ in known]

    def smoothed(moment):
        import bisect
        lo = bisect.bisect_left(known_t, moment - SMOOTH_SECONDS / 2)
        hi = bisect.bisect_right(known_t, moment + SMOOTH_SECONDS / 2)
        window = [box for _, box in known[lo:hi]] or [known[min(len(known) - 1, lo)][1]]
        cx = statistics.median(b[0] for b in window)
        top = statistics.median(b[1] - b[3] / 2 for b in window)
        w = statistics.median(b[2] for b in window)
        lo = bisect.bisect_left(known_t, moment - HEIGHT_SECONDS / 2)
        hi = bisect.bisect_right(known_t, moment + HEIGHT_SECONDS / 2)
        heights = sorted(b[3] for _, b in known[lo:hi]) or [window[0][3]]
        h = heights[min(len(heights) - 1, int(HEIGHT_QUANTILE * len(heights)))]
        return [cx, top + h / 2, w, h]

    def gesture(moment):
        import bisect
        if not series:
            return None
        k = min(len(series) - 1, bisect.bisect_left(stamps, moment))
        if abs(stamps[k] - moment) > 1.0:
            return None
        return series[k][1:]

    result, with_gesture = [], 0
    previous = None  # (time, height): a person's height changes gradually
    for (t, people, speaker), (_, box) in zip(frames, raw):
        extra = {}
        if box is not None:
            cx, cy, w, h = smoothed(t)
            if previous is not None:
                step = HEIGHT_RATE * max(0.0, t - previous[0])
                h = min(previous[1] * (1 + step), max(previous[1] * (1 - step), h))
                cy = (cy - smoothed(t)[3] / 2) + h / 2
            previous = (t, h)
            top = cy - h / 2
            # Standing proportions over the person's stable height.
            head_to_shoulder = 0.19 * h
            body = {
                "head_x": cx, "head_y": top + 0.06 * h, "head_top": top,
                "shoulder_x": cx, "shoulder_y": top + head_to_shoulder,
                "hip_x": cx, "hip_y": top + 0.52 * h,
            }
            reach = gesture(t)
            if reach is not None:
                with_gesture += 1
                left, right, up = reach
                # Aspect of the reference frame is the Audience camera's (16:9).
                unit_x = head_to_shoulder * 9 / 16
                x0 = cx - max(left * unit_x, w / 2)
                x1 = cx + max(right * unit_x, w / 2)
                y0 = top - up * head_to_shoulder
            else:
                # No recording: the raw box around the smoothed torso.
                rx, ry, rw, rh = box
                x0, x1, y0 = rx - rw / 2, rx + rw / 2, min(top, ry - rh / 2)
            y1 = top + h
            extra["speaker"] = {"box": [(x0 + x1) / 2, (y0 + y1) / 2, x1 - x0, y1 - y0], "body": body}
        result.append([t, people, speaker, extra])
    json.dump(result, open(out, "w"))
    print(f"{len(series)} PTZ pose frames; gestures on {with_gesture}/{len(frames)} analyses")


if __name__ == "__main__":
    main(sys.argv[1:])
