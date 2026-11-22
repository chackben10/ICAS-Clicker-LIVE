"""Cut real people out of the diagnostic recordings to act in the virtual stage.

Usage (framework Python, from the dev root):
  python3 -m testing.tools.virtual_stage.extract_people [--every SECONDS] [--limit N]

For every PTZ (and Audience) recording under Production Hub's recordings
folder it samples a frame every few seconds, asks Apple Vision for each
person's instance mask and body pose, and writes one RGBA cut-out per person
to testing/benchmarks/outputs/virtual_stage/people/ (git-ignored: these are
congregants and must stay on this Mac), with a sidecar JSON holding the
joints in cut-out coordinates. The joints are the *truth* the simulator scores
against, so a sprite's head, torso and hands are where the picture has them.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import cv2
import numpy as np

from testing.tools.virtual_stage.paths import PEOPLE_DIR, RECORDINGS_ROOT

JOINTS = {
    "head": ("nose", "head_joint"),
    "neck": ("neck_1_joint",),
    "left_shoulder": ("left_shoulder_1_joint",),
    "right_shoulder": ("right_shoulder_1_joint",),
    "left_hip": ("left_upLeg_joint",),
    "right_hip": ("right_upLeg_joint",),
    "left_wrist": ("left_hand_joint",),
    "right_wrist": ("right_hand_joint",),
    "left_ankle": ("left_foot_joint",),
    "right_ankle": ("right_foot_joint",),
    "left_ear": ("left_ear_joint",),
    "right_ear": ("right_ear_joint",),
}


class Vision:
    def __init__(self) -> None:
        import Quartz
        import Vision as V
        import objc

        self.Q, self.V, self.objc = Quartz, V, objc
        self.space = Quartz.CGColorSpaceCreateDeviceRGB()

    def _cg(self, rgba: np.ndarray):
        h, w = rgba.shape[:2]
        provider = self.Q.CGDataProviderCreateWithCFData(rgba.tobytes())
        return self.Q.CGImageCreate(w, h, 8, 32, w * 4, self.space,
                                    self.Q.kCGBitmapByteOrderDefault | self.Q.kCGImageAlphaLast,
                                    provider, None, False, self.Q.kCGRenderingIntentDefault)

    def _buffer(self, pixel_buffer) -> np.ndarray:
        Q = self.Q
        Q.CVPixelBufferLockBaseAddress(pixel_buffer, 1)
        try:
            h = Q.CVPixelBufferGetHeight(pixel_buffer)
            w = Q.CVPixelBufferGetWidth(pixel_buffer)
            stride = Q.CVPixelBufferGetBytesPerRow(pixel_buffer)
            base = Q.CVPixelBufferGetBaseAddress(pixel_buffer)
            raw = np.frombuffer(base.as_buffer(stride * h), dtype=np.uint8).reshape(h, stride)
            kind = Q.CVPixelBufferGetPixelFormatType(pixel_buffer)
            if kind == Q.kCVPixelFormatType_OneComponent32Float:
                return raw[:, : w * 4].copy().view(np.float32).reshape(h, w)
            return raw[:, :w].astype(np.float32) / 255.0
        finally:
            Q.CVPixelBufferUnlockBaseAddress(pixel_buffer, 1)

    def people(self, bgr: np.ndarray) -> list[dict]:
        """[{mask: HxW float, joints: {name: (x, y, conf)} in pixels}] per person."""
        V = self.V
        h, w = bgr.shape[:2]
        rgba = cv2.cvtColor(bgr, cv2.COLOR_BGR2RGBA)
        with self.objc.autorelease_pool():
            handler = V.VNImageRequestHandler.alloc().initWithCGImage_options_(self._cg(rgba), {})
            masks_req = V.VNGeneratePersonInstanceMaskRequest.alloc().init()
            pose_req = V.VNDetectHumanBodyPoseRequest.alloc().init()
            ok, error = handler.performRequests_error_([masks_req, pose_req], None)
            if not ok:
                raise RuntimeError(f"Vision failed: {error}")
            poses = []
            for observation in pose_req.results() or []:
                points, _ = observation.recognizedPointsForJointsGroupName_error_(V.VNHumanBodyPoseObservationJointsGroupNameAll, None)
                joints = {}
                for key, value in (points or {}).items():
                    if value.confidence() >= 0.2:
                        location = value.location()
                        joints[str(key)] = (location.x * w, (1 - location.y) * h, float(value.confidence()))
                poses.append(joints)
            found = []
            for observation in masks_req.results() or []:
                instances = observation.allInstances()
                index = instances.firstIndex()
                while index != 0x7FFFFFFFFFFFFFFF and index is not None:
                    single = __import__("Foundation").NSIndexSet.indexSetWithIndex_(index)
                    buffer, _ = observation.generateScaledMaskForImageForInstances_fromRequestHandler_error_(single, handler, None)
                    if buffer is not None:
                        mask = self._buffer(buffer)
                        if mask.shape != (h, w):
                            mask = cv2.resize(mask, (w, h))
                        found.append({"mask": mask, "joints": {}})
                    index = instances.indexGreaterThanIndex_(index)
            # Each pose belongs to the mask that covers most of its joints.
            for joints in poses:
                best, score = None, 0
                for person in found:
                    hits = sum(1 for x, y, _ in joints.values()
                               if 0 <= int(y) < h and 0 <= int(x) < w and person["mask"][int(y), int(x)] > 0.5)
                    if hits > score:
                        best, score = person, hits
                if best is not None and score >= 3 and not best["joints"]:
                    best["joints"] = joints
            return found


def _named(joints: dict, names: tuple[str, ...]):
    for name in names:
        if name in joints:
            return joints[name]
    return None


def cutout(frame: np.ndarray, person: dict, pad: int = 6):
    mask = person["mask"].copy()
    # Keep the person, not stray fragments of the mask (hair wisps, a pew end).
    count, labels, stats, _ = cv2.connectedComponentsWithStats((mask > 0.5).astype(np.uint8))
    if count > 2:
        largest = 1 + int(np.argmax(stats[1:, cv2.CC_STAT_AREA]))
        mask[(labels != largest) & (labels != 0)] = 0
    ys, xs = np.nonzero(mask > 0.5)
    if len(xs) < 400:
        return None
    x0, x1 = max(0, xs.min() - pad), min(frame.shape[1], xs.max() + pad + 1)
    y0, y1 = max(0, ys.min() - pad), min(frame.shape[0], ys.max() + pad + 1)
    crop = cv2.cvtColor(frame[y0:y1, x0:x1], cv2.COLOR_BGR2BGRA)
    alpha = np.clip(mask[y0:y1, x0:x1] * 255, 0, 255).astype(np.uint8)
    crop[:, :, 3] = cv2.GaussianBlur(alpha, (3, 3), 0)
    w, h = x1 - x0, y1 - y0
    joints = {}
    for label, names in JOINTS.items():
        point = _named(person["joints"], names)
        if point is not None:
            joints[label] = [round((point[0] - x0) / w, 4), round((point[1] - y0) / h, 4), round(point[2], 2)]
    touches = {"left": x0 <= 1, "right": x1 >= frame.shape[1] - 1, "top": y0 <= 1, "bottom": y1 >= frame.shape[0] - 1}
    feet = "left_ankle" in joints or "right_ankle" in joints
    return crop, {
        "size": [int(w), int(h)],
        "joints": joints,
        "full_body": bool(feet and not touches["bottom"] and not touches["top"]),
        "touches_edge": [k for k, v in touches.items() if v],
        "frame_box": [int(x0), int(y0), int(w), int(h)],
    }


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--every", type=float, default=3.0, help="seconds between sampled frames")
    parser.add_argument("--limit", type=int, default=0, help="stop after N cut-outs (0: no limit)")
    parser.add_argument("--min-height", type=int, default=160, help="smallest cut-out height in pixels")
    parser.add_argument("--cameras", default="ptz", help="comma list: ptz,audience")
    parser.add_argument("--recording", default="", help="only this recording folder name")
    parser.add_argument("--frames", default="", help="frame range START:END")
    args = parser.parse_args(argv)
    first, last = (int(v) for v in args.frames.split(":")) if args.frames else (0, 10 ** 9)
    vision = Vision()
    PEOPLE_DIR.mkdir(parents=True, exist_ok=True)
    index = []
    for recording in sorted(RECORDINGS_ROOT.glob(f"{args.recording or '*'}/manifest.json")):
        manifest = json.loads(recording.read_text())
        for camera in args.cameras.split(","):
            video = recording.parent / manifest["files"].get(camera, "")
            if not video.is_file():
                continue
            capture = cv2.VideoCapture(str(video))
            frames = int(capture.get(cv2.CAP_PROP_FRAME_COUNT))
            fps = capture.get(cv2.CAP_PROP_FPS) or 30
            step = max(1, int(args.every * fps))
            for number in range(max(0, first), min(frames, last), step):
                capture.set(cv2.CAP_PROP_POS_FRAMES, number)
                ok, frame = capture.read()
                if not ok:
                    break
                for k, person in enumerate(vision.people(frame)):
                    made = cutout(frame, person)
                    if made is None or made[1]["size"][1] < args.min_height:
                        continue
                    image, meta = made
                    name = f"{recording.parent.name}-{camera}-{number:06d}-{k}"
                    cv2.imwrite(str(PEOPLE_DIR / f"{name}.png"), image)
                    meta.update({"id": name, "recording": recording.parent.name, "camera": camera,
                                 "frame": number, "file": f"{name}.png"})
                    (PEOPLE_DIR / f"{name}.json").write_text(json.dumps(meta))
                    index.append(meta)
                    print(name, meta["size"], "full" if meta["full_body"] else "partial", flush=True)
                    if args.limit and len(index) >= args.limit:
                        break
                if args.limit and len(index) >= args.limit:
                    break
            capture.release()
    index_path = PEOPLE_DIR / "index.json"
    if args.recording or args.frames:   # a partial pass adds to the index
        known = {m["id"]: m for m in json.loads(index_path.read_text())} if index_path.is_file() else {}
        known.update({m["id"]: m for m in index})
        index = list(known.values())
    index_path.write_text(json.dumps(index, indent=1))
    print(f"{len(index)} cut-outs in {PEOPLE_DIR}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
