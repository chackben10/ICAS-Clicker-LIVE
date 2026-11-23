"""Camera Sync status for click-to-frame, and the privileged-request check."""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, Request

from production_hub.core.security.request_auth import is_authorized


def router(context) -> APIRouter:
    api = APIRouter(prefix="/api/camera", tags=["camera"])

    @api.get("/calibration")
    async def calibration_state() -> dict:
        return _relocalization_payload(context.video.relocalization.snapshot())

    return api


def _require_privileged(request: Request, context) -> None:
    headers = {key.casefold(): value for key, value in request.headers.items()}
    if not is_authorized(headers, context.config.api, privileged=True):
        raise HTTPException(status_code=401, detail="A privileged Production Hub token is required")


def _relocalization_payload(snapshot, *, include_markers: bool = True) -> dict:
    payload = {
        "state": snapshot.state.value,
        "message": snapshot.message,
        "motionSafe": snapshot.motion_safe,
        "motionAuthority": False,
        "calibrationPath": snapshot.calibration_path,
        "approvalStatus": snapshot.approval_status,
        "analyzedSequence": snapshot.analyzed_sequence,
        "analyzedFrames": snapshot.analyzed_frames,
        "analysisFps": snapshot.analysis_fps,
        "inferenceMs": snapshot.inference_ms,
        "candidateMatches": snapshot.candidate_matches,
        "inliers": snapshot.inliers,
        "inlierRatio": snapshot.inlier_ratio,
        "medianErrorPixels": snapshot.median_error_pixels,
        "referenceCoverage": snapshot.reference_coverage,
        "referenceSize": list(snapshot.reference_size),
        "liveSize": list(snapshot.live_size),
        "referenceToLive": [list(row) for row in snapshot.reference_to_live],
        "lastError": snapshot.last_error,
    }
    if include_markers:
        payload["markers"] = [
            {"id": item.marker_id, "x": item.x, "y": item.y}
            for item in snapshot.marker_positions
        ]
    return payload
