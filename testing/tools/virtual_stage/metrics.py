"""Scores for a run, from ground truth (never from what the detector claimed).

The same numbers sunday_closed_loop.py reports, so virtual and Sunday-replay
results compare directly: in shot, well framed (head not cut, 30-100% of the
frame tall), too wide/tight, headroom error, visible pan/tilt reversals
(>= 2% of the frame each way), zoom pumps (>= 60-unit in/out swings), lens
busy. Plus a per-second timeline of problems for the viewer's scrub bar.
"""
from __future__ import annotations

from production_hub.integrations.panasonic_awp import speed_model

HEADROOM = 0.10


def _swings(values, scale=None, zooms=None):
    swings, current = [], 0.0
    for i, (a, b) in enumerate(zip(values, values[1:])):
        move = b - a
        if scale is not None:
            move /= speed_model.frame_units(scale, zooms[i + 1])
        if move and current and (move > 0) != (current > 0):
            swings.append(current)
            current = 0.0
        current += move
    swings.append(current)
    return swings


def _reversals(swings, minimum):
    return sum(1 for a, b in zip(swings, swings[1:]) if abs(a) >= minimum and abs(b) >= minimum)


def score(frames: list[dict], targets: list[str], *, rate: float = 30.0, start: float = 0.0) -> dict:
    frames = [f for f in frames if f["t"] >= start]
    if not frames:
        return {}
    dt = 1.0 / rate
    pans = [f["pose"][0] for f in frames]
    tilts = [f["pose"][1] for f in frames]
    zooms = [f["pose"][2] for f in frames]
    shot = framed = wide = tight = head_cut = lost = 0
    counted = 0
    head_errors, torso_errors = [], []
    longest = current = 0.0
    events = []
    for f in frames:
        truths = [f.get("truth", {}).get("ptz", {}).get(pid) for pid in targets]
        truths = [t for t in truths if t]
        if not truths:
            continue
        counted += 1
        ok_all, framed_all = True, True
        for t in truths:
            torso = t.get("torso_x")
            head = t.get("head_top")
            extent = t.get("extent")
            ok = torso is not None and head is not None and 0.03 <= torso <= 0.97 and -0.02 <= head[1] <= 0.8
            ok_all &= ok
            if ok:
                torso_errors.append(abs(torso - 0.5))
                head_errors.append(abs(head[1] - HEADROOM))
                height = extent[3] if extent else 0
                cut = head[1] < -0.005
                head_cut += cut
                good = 0.30 <= height <= 1.1 and not cut
                framed_all &= good
                if not good:
                    if height < 0.30:
                        wide += 1
                    else:
                        tight += 1
            else:
                framed_all = False
        if ok_all:
            shot += 1
            framed += framed_all
            current = 0.0
        else:
            lost += 1
            current += dt
            longest = max(longest, current)
            events.append(round(f["t"], 2))
    minutes = max(1e-6, len(frames) * dt / 60)
    n = max(1, counted)
    pan_sw = _swings(pans, "pan", zooms)
    tilt_sw = _swings(tilts, "tilt", zooms)
    zoom_sw = _swings(zooms)

    def q(values, p):
        return sorted(values)[min(len(values) - 1, int(p * len(values)))] if values else 0.0
    return {
        "minutes": round(minutes, 2),
        "in_shot": round(shot / n, 3),
        "well_framed": round(framed / n, 3),
        "too_wide": round(wide / max(1, n * len(targets)), 3),
        "too_tight": round(tight / max(1, n * len(targets)), 3),
        "head_cut": round(head_cut / max(1, n * len(targets)), 3),
        "longest_loss_s": round(longest, 2),
        "torso_error_p50": round(q(torso_errors, .5), 3), "torso_error_p90": round(q(torso_errors, .9), 3),
        "headroom_error_p50": round(q(head_errors, .5), 3), "headroom_error_p90": round(q(head_errors, .9), 3),
        "pan_visible_rev_min": round(_reversals(pan_sw, 0.02) / minutes, 2),
        "tilt_visible_rev_min": round(_reversals(tilt_sw, 0.02) / minutes, 2),
        "pan_small_rev_min": round(_reversals(pan_sw, 0.005) / minutes, 2),
        "tilt_small_rev_min": round(_reversals(tilt_sw, 0.005) / minutes, 2),
        "zoom_pumps_min": round(_reversals(zoom_sw, 60) / minutes, 2),
        "zoom_busy": round(sum(1 for a, b in zip(zooms, zooms[1:]) if abs(a - b) > 0.5) / max(1, len(zooms) - 1), 3),
        "lost_at": events[::max(1, len(events) // 200)],
    }
