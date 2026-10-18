"""Run the stage motion matrix at a chosen decision interval (scratch tool)."""
import sys, json, collections
from dataclasses import replace
sys.path[:0] = ["Production_Hub_App", "."]
import testing.harness.stage_simulation as sim
from testing.harness.ptz_tracking import run_scenario

import testing.harness.ptz_tracking as harness
from production_hub.video.models import VideoSourceKey

# Adaptive mode: the automation asks the (fake) tracker for a PTZ rate; the
# PTZ detections then refresh only that often, as the live tracker would.
harness._ScriptedTracking.set_analysis_rate = lambda self, source, fps: setattr(self, "_rate", fps)


class NoisyObservation:
    """Jitter PTZ boxes like live Vision does (gestures, lecterns, occlusion)."""
    def __init__(self, inner, seed):
        import random
        self.inner=inner; self.rng=random.Random(seed)
    def __call__(self, video, now, index):
        from dataclasses import replace as _replace
        from production_hub.tracking.models import NormalizedRect
        self.inner(video, now, index)
        snap=video.tracking.values[VideoSourceKey.PTZ]
        g=self.rng.gauss
        subjects=tuple(_replace(s, bounds=NormalizedRect(
            s.bounds.x+g(0,.012), s.bounds.y+g(0,.02),
            s.bounds.width*(1+g(0,.05)), s.bounds.height*(1+g(0,.06)))) for s in snap.subjects)
        clone=snap.copy(); clone.subjects=subjects
        video.tracking.values[VideoSourceKey.PTZ]=clone


class AdaptiveObservation:
    def __init__(self, inner):
        self.inner = inner; self.last = None; self.held = None; self.fast_steps = 0; self.steps = 0
    def __call__(self, video, now, index):
        self.inner(video, now, index)
        rate = getattr(video.tracking, "_rate", None) or 4.0
        self.steps += 1; self.fast_steps += rate > 4.0
        if self.last is not None and now - self.last < 1.0 / rate - 1e-6:
            video.tracking.values[VideoSourceKey.PTZ] = self.held
        else:
            self.last = now; self.held = video.tracking.values[VideoSourceKey.PTZ]


MODEL_ERROR=(1.0,1.0)
NOISY=False


def smoothness(rec, dt):
    """Picture-motion smoothness: reversals/min, mean |speed change|/s, zoom busy."""
    g=harness._harness_geometry()
    from production_hub.tracking.ptz_geometry import PtzMotorPose
    steps=rec.steps
    vx=[];vy=[];zm=[]
    for a,b in zip(steps,steps[1:]):
        ps,ts=g.image_axis_motor_units(PtzMotorPose(a.pan,a.tilt,a.zoom))
        vx.append((b.pan-a.pan)/dt/ps); vy.append((b.tilt-a.tilt)/dt/ts); zm.append(b.zoom!=a.zoom)
    def rev(v,eps=.02):
        s=[1 if x>0 else -1 for x in v if abs(x)>eps]; return sum(1 for a,b in zip(s,s[1:]) if a!=b)
    minutes=len(steps)*dt/60
    jerk=lambda v: sum(abs(b-a) for a,b in zip(v,v[1:]))/(len(v)*dt)
    return {'pan_rev_min':rev(vx)/minutes,'tilt_rev_min':rev(vy)/minutes,'pan_jerk':jerk(vx),'tilt_jerk':jerk(vy),'zoom_busy':sum(zm)/max(1,len(zm))}


def run(dt, counts, adaptive=False):
    sim.DT = dt
    out = []
    for count in counts:
        specs=[('still',0),('walk',.5),('walk',1.5),('walk',3.),('walk',5.),('reverse',3.),('duck',1.)]
        if count>1: specs.append(('separate_regroup',4.))
        for kind,speed in specs:
            for direction in ((-1,1) if kind in ('walk','reverse') else (1,)):
                for profile in ('ideal','video-lag','motor-lag','delayed','dropout','bad-box'):
                    name=f'{count}p-{kind}-{speed:g}-{direction:+d}-{profile}'
                    case,_=sim.make_case(name,count=count,speed=speed,direction=direction,kind=kind)
                    case=replace(case,motion_easing_enabled=True,tracking_refinements_enabled=True)
                    vl=profile in ('video-lag','delayed','dropout','bad-box'); ml=profile in ('motor-lag','delayed','dropout','bad-box')
                    eff=sim.ObservationEffects(latency=.25 if vl else 0,dropout=profile=='dropout',oversized=profile=='bad-box')
                    if NOISY: eff=NoisyObservation(eff, hash(name)%100000)
                    if adaptive: eff=AdaptiveObservation(eff)
                    def cam(pose, ml=ml, err=MODEL_ERROR):
                        camera=sim.DelayedPanasonic(pose,delay=.15 if ml else 0,response=.12 if ml else 0)
                        camera.rate_error=err
                        return camera
                    rec=run_scenario(case,decision_interval=dt,camera_factory=cam,observation_transform=eff)
                    r=sim.evaluate(rec,case,dt=dt); r.pop('series',None)
                    r.update(smoothness(rec, dt))
                    tail=rec.steps[-round(2/dt):]; zs=[t.zoom for t in tail]; mv=[b-a for a,b in zip(zs,zs[1:]) if b!=a]
                    r['tail_zoom_moves']=mv; r['tail_zoom_monotonic']=all(m>0 for m in mv) or all(m<0 for m in mv)
                    if adaptive: r['fast_fraction']=eff.fast_steps/max(1,eff.steps)
                    out.append({'name':name,'count':count,'kind':kind,'profile':profile,**r})
    return out

if __name__=="__main__":
    if "--noisy" in sys.argv:
        NOISY=True; sys.argv.remove("--noisy")
    if "--model-error" in sys.argv:
        MODEL_ERROR=(1.5,2.5); sys.argv.remove("--model-error")
    adaptive=sys.argv[1]=="adaptive"
    dt=1/12 if adaptive else float(sys.argv[1]); counts=tuple(int(c) for c in sys.argv[2].split(",")); path=sys.argv[3]
    res=run(dt,counts,adaptive); json.dump(res,open(path,"w"))
    if adaptive: print("time at fast rate: %.0f%%" % (100*sum(c['fast_fraction'] for c in res)/len(res)))
    by=collections.defaultdict(lambda:[0,0]); reasons=collections.Counter()
    for c in res:
        by[(c['count'],c['kind'])][0]+=c['passed']; by[(c['count'],c['kind'])][1]+=1
        for f in c['failures']: reasons[f]+=1
    print(f"dt={dt}: {sum(c['passed'] for c in res)}/{len(res)} passed")
    print("  "+"  ".join(f"{k[0]}p-{k[1][:8]} {v[0]}/{v[1]}" for k,v in sorted(by.items())))
    print("  reasons:", dict(reasons))
    import statistics as st
    print("  smoothness (mean over cases): pan rev/min %.1f, tilt rev/min %.1f, pan jerk %.2f, tilt jerk %.2f, zoom busy %.0f%%" % (
        st.mean(c['pan_rev_min'] for c in res), st.mean(c['tilt_rev_min'] for c in res),
        st.mean(c['pan_jerk'] for c in res), st.mean(c['tilt_jerk'] for c in res), 100*st.mean(c['zoom_busy'] for c in res)))
