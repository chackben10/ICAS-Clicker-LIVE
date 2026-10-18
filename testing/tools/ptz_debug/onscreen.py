"""What the PTZ viewer saw during armed tracking, from a telemetry JSONL.

Usage: onscreen.py TELEMETRY.jsonl START END   (UTC HH:MM:SS, inclusive)

Follows the locked subject(s) through PTZ detections by continuity (detector
IDs are renumbered live, and decision.targetIds are lock IDs), then reports
retention, off-centre time, edge/loss episodes, holds, zoom/pan reversals and
the analysis rate. decision.targetBounds is in reference coordinates and is
deliberately not used for on-screen measurements.
"""
import json
import statistics as st
import sys


def secs(stamp):
    return int(stamp[0:2]) * 3600 + int(stamp[3:5]) * 60 + float(stamp[6:])


def main(path, lo, hi):
    rows = [json.loads(line) for line in open(path)]
    out, last, previous = [], None, None
    for row in rows:
        t = row["wall_utc"][11:23]
        a = row.get("automation") or {}
        if not (lo <= t[:8] <= hi) or not a.get("armed"):
            continue
        p = row["tracking"]["ptz"]
        if p["analyzedSequence"] == last:
            continue
        last = p["analyzedSequence"]
        d = a.get("decision") or {}
        locks = max(1, len([i for i in d.get("targetIds") or [] if i.startswith(("ptz:", "locked:"))]))
        candidates = [s["bounds"] for s in p["subjects"]]
        locked = []
        for prior in (previous or [None] * locks)[:locks]:
            if not candidates:
                break
            if prior is None:
                pick = max(candidates, key=lambda b: b["height"])
            else:
                pick = min(candidates, key=lambda b: abs(b["x"] + b["width"] / 2 - prior[0]) + abs(b["y"] - prior[1]))
                if abs(pick["x"] + pick["width"] / 2 - prior[0]) > 0.25:
                    continue
            candidates.remove(pick)
            locked.append(pick)
        if locked:
            previous = [(b["x"] + b["width"] / 2, b["y"]) for b in locked]
        pose = a.get("actualPose") or {}
        item = dict(t=t, src=a.get("trackingSource"), state=a.get("state"), fps=p["analysisFps"],
                    pan=pose.get("pan"), zoom=pose.get("zoom"), n=len(p["subjects"]))
        if locked:
            x0 = min(b["x"] for b in locked); x1 = max(b["x"] + b["width"] for b in locked)
            y0 = min(b["y"] for b in locked); y1 = max(b["y"] + b["height"] for b in locked)
            item.update(cx=(x0 + x1) / 2, top=y0, h=y1 - y0, left=x0, right=x1)
        else:
            item.update(cx=None)
        out.append(item)
    if not out:
        print(f"{lo}-{hi}: no armed analyses"); return
    seen = [o for o in out if o["cx"] is not None]
    print(f"== {lo}-{hi}: {len(out)} analyses, subject visible {100*len(seen)/len(out):.0f}%, "
          f"median rate {st.median(o['fps'] for o in out):.1f}/s")
    if seen:
        off = [abs(o["cx"] - .5) for o in seen]
        print(f"   |cx-0.5| median {st.median(off):.3f} p90 {sorted(off)[int(.9*len(off))]:.3f} max {max(off):.3f}; "
              f">0.25 in {100*sum(x > .25 for x in off)/len(off):.0f}%; head <=0.015 in {sum(o['top'] <= .015 for o in seen)}; "
              f"height median {st.median(o['h'] for o in seen):.2f}")
    holds = sum(1 for a, b in zip(out, out[1:]) if b["state"] == "armed_waiting" and a["state"] != "armed_waiting")
    print(f"   entered 'waiting/holding' {holds} times; sources {sorted(set(o['src'] for o in out))}")
    for key, label in (("zoom", "zoom"), ("pan", "pan")):
        values = [o[key] for o in out if o[key] is not None]
        moves = [b - a for a, b in zip(values, values[1:]) if b != a]
        reversals = sum(1 for a, b in zip(moves, moves[1:]) if (a > 0) != (b > 0))
        print(f"   {label}: travel {sum(map(abs, moves))}, reversals {reversals}, range {min(values)}-{max(values)}")
    # episodes
    def bad(o):
        if o["cx"] is None: return "LOST"
        if abs(o["cx"] - .5) > .30: return "NEAR-EDGE"
        if o["top"] <= .015: return "HEAD-CUT"
        return None
    i = 0
    while i < len(out):
        kind = bad(out[i])
        if not kind:
            i += 1; continue
        j = i
        while j + 1 < len(out) and bad(out[j + 1]) == kind:
            j += 1
        seg = out[i:j + 1]
        duration = secs(seg[-1]["t"]) - secs(seg[0]["t"])
        if duration >= .5:
            worst = "" if kind != "NEAR-EDGE" else f" worst cx {max(seg, key=lambda o: abs(o['cx']-.5))['cx']:.2f}"
            print(f"   {seg[0]['t'][:11]}-{seg[-1]['t'][3:11]} ({duration:4.1f}s) {kind}{worst} "
                  f"pan {seg[0]['pan']}->{seg[-1]['pan']} zoom {seg[0]['zoom']}->{seg[-1]['zoom']} src {seg[0]['src']}->{seg[-1]['src']}")
        i = j + 1


if __name__ == "__main__":
    main(*sys.argv[1:4])
