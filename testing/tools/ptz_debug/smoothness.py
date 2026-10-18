"""How watchable the PTZ motion was, from the camera's reported pose.

Usage: smoothness.py TELEMETRY.jsonl START END   (UTC HH:MM:SS)

Converts pan/tilt/zoom changes into *picture* motion (frame widths per
second, via the measured AW-HE120 frame size at each zoom) and reports
what a viewer feels: how often the picture starts and stops, reverses,
how abruptly its speed changes (jerk), and zoom pumping.
"""
import json, math, statistics as st, sys
from datetime import datetime
sys.path[:0] = ["Production_Hub_App"]
from production_hub.integrations.panasonic_awp import speed_model


def main(path, lo, hi):
    samples = []
    for line in open(path):
        r = json.loads(line)
        a = r.get("automation") or {}
        t = r["wall_utc"][11:19]
        if not (lo <= t <= hi) or not a.get("armed") or not a.get("actualPose"):
            continue
        p = a["actualPose"]
        samples.append((datetime.fromisoformat(r["wall_utc"]).timestamp(), p["pan"], p["tilt"], p["zoom"]))
    # The pose updates when queried; collapse repeats so velocity is real.
    pts = [samples[0]] if samples else []
    for s in samples[1:]:
        if s[1:] != pts[-1][1:] or s[0] - pts[-1][0] > 0.4:
            pts.append(s)
    pv, tv, zv, ts = [], [], [], []
    for (t0, p0, q0, z0), (t1, p1, q1, z1) in zip(pts, pts[1:]):
        dt = t1 - t0
        if dt <= 0.03 or dt > 0.6:
            continue
        fu = speed_model.frame_units("pan", z0); fv = speed_model.frame_units("tilt", z0)
        pv.append((p1 - p0) / dt / fu); tv.append((q1 - q0) / dt / fv); zv.append((z1 - z0) / dt); ts.append(t1)
    if len(pv) < 5:
        print("too few samples"); return
    duration = ts[-1] - ts[0]
    def moving(v, eps): return [abs(x) > eps for x in v]
    def starts(v, eps):
        m = moving(v, eps); return sum(1 for a, b in zip(m, m[1:]) if b and not a)
    def reversals(v, eps):
        signs = [math.copysign(1, x) for x in v if abs(x) > eps]
        return sum(1 for a, b in zip(signs, signs[1:]) if a != b)
    def jerk(v):
        d = [abs(b - a) for a, b in zip(v, v[1:])]
        return st.median(d), sorted(d)[int(.95 * len(d))], max(d)
    print(f"== {lo}-{hi}: {duration:.0f} s, {len(pv)} pose steps")
    for name, v, eps in (("pan", pv, .01), ("tilt", tv, .01)):
        m, p95, mx = jerk(v)
        mov = sum(moving(v, eps)) / len(v)
        print(f"   {name}: moving {100*mov:.0f}% of the time, starts {starts(v, eps)} ({60*starts(v, eps)/duration:.0f}/min), "
              f"reversals {reversals(v, eps)} ({60*reversals(v, eps)/duration:.0f}/min), peak {max(map(abs, v)):.2f} frames/s, "
              f"speed change per step median {m:.3f} p95 {p95:.3f} max {mx:.3f}")
    zm = sum(moving(zv, 15)) / len(zv)
    print(f"   zoom: moving {100*zm:.0f}%, starts {starts(zv, 15)} ({60*starts(zv, 15)/duration:.0f}/min), "
          f"reversals {reversals(zv, 15)} ({60*reversals(zv, 15)/duration:.0f}/min)")


if __name__ == "__main__":
    main(*sys.argv[1:4])
