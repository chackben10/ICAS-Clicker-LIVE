from __future__ import annotations

from fastapi import APIRouter, HTTPException, Request

from production_hub.api.routes.camera_tracking import _require_privileged, subject_tracking_payload
from production_hub.core.config.defaults import PRESENTATION_FOCUS_AUTOMATION_KEY
from production_hub.integrations.stream_deck import StreamDeckConflict


def router(context) -> APIRouter:
    api = APIRouter(prefix="/api/stream-deck", tags=["stream-deck"])

    @api.get("/state")
    async def state(request: Request) -> dict:
        _require_privileged(request, context)
        focus = context.automation_engine.definitions.get(PRESENTATION_FOCUS_AUTOMATION_KEY)
        return {
            "config": context.stream_deck.snapshot(),
            "testMode": context.stream_deck.input_snapshot()["testMode"],
            "inputMonitoring": context.stream_deck.development_mode,
            "autoShow": context.runtime_state_repo.auto_show_enabled(),
            "clicker": context.runtime_state_repo.clicker_presentation_activation_enabled(),
            "focus": None if focus is None else {
                "enabled": focus.enabled, "debounceSeconds": focus.debounce_seconds,
            },
            "tracking": subject_tracking_payload(context),
            "integrations": [item.to_dict() for item in context.health_monitor.integration_list()],
            "obsScene": context.obs.current_scene,
        }

    @api.post("/config")
    async def configure(request: Request, payload: dict) -> dict:
        _require_privileged(request, context)
        try:
            return context.stream_deck.update(payload)
        except StreamDeckConflict as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except (ValueError, TypeError, AttributeError) as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @api.post("/input")
    async def deck_input(request: Request, payload: dict) -> dict:
        _require_privileged(request, context)
        try:
            return context.stream_deck.record_input(payload)
        except (ValueError, TypeError) as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @api.post("/input-result")
    async def deck_input_result(request: Request, payload: dict) -> dict:
        _require_privileged(request, context)
        try:
            return context.stream_deck.finish_input(payload)
        except (ValueError, TypeError) as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @api.get("/inputs")
    async def deck_inputs(request: Request) -> dict:
        _require_privileged(request, context)
        return context.stream_deck.input_snapshot()

    @api.post("/test-mode")
    async def deck_test_mode(request: Request, payload: dict) -> dict:
        _require_privileged(request, context)
        try:
            context.stream_deck.set_test_mode(payload.get("enabled"))
            return {"testMode": context.stream_deck.input_snapshot()["testMode"]}
        except (ValueError, TypeError) as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    return api
