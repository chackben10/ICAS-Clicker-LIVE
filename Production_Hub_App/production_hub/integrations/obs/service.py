from __future__ import annotations

import asyncio
import threading
from contextlib import asynccontextmanager
from typing import Any

from production_hub.core.config.models import ObsConfig
from production_hub.integrations.obs.client import ObsClient
from production_hub.integrations.obs.models import ObsSceneItem
from production_hub.integrations.obs.scene_mapping import find_rule, rule_payload, rule_signature, transition_for_scene
from production_hub.state.state_repository import RuntimeStateRepository

PAUSE_SCENE = "Pause Stream"


class ObsTemporarilyNotReady(RuntimeError):
    pass


def _is_obs_not_ready(exc: Exception) -> bool:
    message = str(exc)
    return "code 207" in message or "OBS is not ready to perform the request" in message


class ObsService:
    def __init__(self, config: ObsConfig, runtime_state_repo: RuntimeStateRepository | None = None) -> None:
        self.config = config
        # Older booth profiles call the same scene "Stream Pause". Prefer the
        # operator's requested spelling when both names are configured.
        self.pause_scene = "Stream Pause" if "Stream Pause" in config.known_scenes and PAUSE_SCENE not in config.known_scenes else PAUSE_SCENE
        self.client = ObsClient(config)
        self.scene_item_cache: dict[tuple[str, str], int] = {}
        self.last_scene_items: dict[str, list[ObsSceneItem]] = {}
        self.current_scene = ""
        self.last_visibility_signature = ""
        self.runtime_state_repo = runtime_state_repo
        saved = runtime_state_repo.load() if runtime_state_repo else None
        self._pause_state = (bool(saved.stream_paused), saved.stream_resume_scene) if saved else (False, "")
        # The API and automation runner use separate event loops. Serialize scene
        # changes across both without blocking either loop during OBS I/O.
        self._scene_lock = threading.Lock()

    @asynccontextmanager
    async def _scene_operation(self):
        while not self._scene_lock.acquire(blocking=False):
            await asyncio.sleep(0.01)
        try:
            yield
        finally:
            self._scene_lock.release()

    def pause_state(self) -> dict:
        enabled, resume_scene = self._pause_state
        return {"enabled": enabled, "scene": self.pause_scene, "resumeScene": resume_scene,
                "obsScene": self.current_scene}

    def _save_pause_state(self, enabled: bool, resume_scene: str) -> None:
        if (enabled, resume_scene) == self._pause_state:
            return
        if self.runtime_state_repo:
            def mutate(state):
                state.stream_paused = enabled
                state.stream_resume_scene = resume_scene
            self.runtime_state_repo.update(mutate)
        self._pause_state = (enabled, resume_scene)

    async def connect(self) -> bool:
        async with self._scene_operation():
            connected = await self.client.connect()
            self.current_scene = ""
            if connected and self._pause_state[0]:
                try:
                    await self._set_scene(self.pause_scene)
                except Exception as exc:
                    self.client.mark_error(str(exc))
                    return False
            return connected

    async def get_current_scene(self) -> str:
        async with self._scene_operation():
            await self._read_current_scene()
            # The existing connection watchdog restores the hold after an OBS
            # restart or an external scene change. Reading never changes intent.
            if self._pause_state[0]:
                await self._set_scene(self.pause_scene)
            return self.current_scene

    async def _read_current_scene(self) -> str:
        data = await self.client.call("get_current_program_scene")
        scene = getattr(data, "current_program_scene_name", "") or getattr(data, "currentProgramSceneName", "")
        self.current_scene = str(scene or self.current_scene)
        return self.current_scene

    async def set_transition(self, transition_name: str, duration_ms: int | None = None) -> None:
        if transition_name:
            await self.client.call("set_current_scene_transition", transition_name)
        if duration_ms is not None:
            try:
                await self.client.call("set_current_scene_transition_duration", duration_ms)
            except Exception:
                pass

    async def set_stream_pause(self, enabled: bool) -> dict:
        if type(enabled) is not bool:
            raise ValueError("enabled must be a boolean")
        async with self._scene_operation():
            await self._set_stream_pause(enabled)
            return self.pause_state()

    async def _set_stream_pause(self, enabled: bool) -> None:
        paused, resume_scene = self._pause_state
        if enabled:
            if not resume_scene:
                resume_scene = await self._read_current_scene()
                if not resume_scene or resume_scene == self.pause_scene:
                    raise ValueError("Select a Hub cue before pausing so there is a scene to resume")
            # Persist the hold before OBS I/O. Failures remain visibly paused and
            # subsequent Hub cues cannot accidentally release the stream.
            self._save_pause_state(True, resume_scene)
            await self._set_scene(self.pause_scene)
        elif paused:
            if not resume_scene or resume_scene == self.pause_scene:
                raise ValueError("Select a Hub cue before resuming the stream")
            await self._set_scene(resume_scene)
            try:
                self._save_pause_state(False, resume_scene)
            except Exception:
                # A failed durable release must not leave the live output out of
                # agreement with the persisted hold.
                self.current_scene = ""
                await self._set_scene(self.pause_scene)
                raise

    async def set_scene(self, scene_name: str, use_policy: bool = True, *,
                        transition_name: str = "", duration_ms: int | None = None) -> bool:
        async with self._scene_operation():
            if scene_name == self.pause_scene:
                await self._set_stream_pause(True)
                return True
            if not scene_name.strip():
                raise ValueError("Scene name is required")
            paused = self._pause_state[0]
            self._save_pause_state(paused, scene_name)
            if paused:
                # Update only the resume destination, never the paused output's
                # transition or the ProPresenter side of the cue.
                return await self._set_scene(self.pause_scene)
            return await self._set_scene(scene_name, use_policy, transition_name, duration_ms)

    async def _set_scene(self, scene_name: str, use_policy: bool = True,
                         transition_name: str = "", duration_ms: int | None = None) -> bool:
        # Auto Show can request the same scene for every cue. Avoid repeatedly
        # resetting OBS's transition and program scene when nothing changed.
        if self.current_scene == scene_name and not transition_name:
            return True
        transition = transition_name or self.config.default_transition
        duration = duration_ms
        if use_policy and not transition_name:
            transition, duration = transition_for_scene(self.config, scene_name, self.current_scene)
        try:
            await self.set_transition(transition, duration)
            await self.client.call("set_current_program_scene", scene_name)
            self.current_scene = scene_name
            return True
        except Exception:
            if transition == self.config.special_transition:
                await self.set_transition(self.config.fallback_transition, self.config.fallback_duration_ms)
                await self.client.call("set_current_program_scene", scene_name)
                self.current_scene = scene_name
                return True
            raise

    async def get_scene_items(self, scene_name: str | None = None) -> list[ObsSceneItem]:
        scene_name = scene_name or self.config.main_layout_scene
        data = await self.client.call("get_scene_item_list", scene_name)
        raw_items = getattr(data, "scene_items", None) or getattr(data, "sceneItems", None) or []
        items: list[ObsSceneItem] = []
        for raw in raw_items:
            if not isinstance(raw, dict):
                raw = raw.__dict__
            item = ObsSceneItem(
                scene_item_id=int(raw.get("sceneItemId") or raw.get("scene_item_id")),
                source_name=str(raw.get("sourceName") or raw.get("source_name") or ""),
                source_uuid=str(raw.get("sourceUuid") or raw.get("source_uuid") or ""),
                source_type=str(raw.get("sourceType") or raw.get("source_type") or ""),
                input_kind=str(raw.get("inputKind") or raw.get("input_kind") or ""),
                enabled=bool(raw.get("sceneItemEnabled") or raw.get("scene_item_enabled")),
                raw=dict(raw),
            )
            items.append(item)
        self.last_scene_items[scene_name] = items
        return items

    async def set_scene_item_enabled(self, scene_name: str, scene_item_id: int, enabled: bool) -> None:
        try:
            await self.client.call("set_scene_item_enabled", scene_name, int(scene_item_id), bool(enabled))
        except Exception as exc:
            if _is_obs_not_ready(exc):
                raise ObsTemporarilyNotReady(str(exc)) from exc
            raise

    async def apply_scene_item_visibility(self, scene_name: str, payload: dict[str, Any]) -> list[dict[str, Any]]:
        operations: list[dict[str, Any]] = []
        for scene_item_id in payload.get("show", []):
            operations.append({"sceneItemId": int(scene_item_id), "enabled": True})
        for scene_item_id in payload.get("hide", []):
            operations.append({"sceneItemId": int(scene_item_id), "enabled": False})
        for item in payload.get("items", []):
            scene_item_id = int(item.get("sceneItemId") or item.get("id") or item.get("scene_item_id"))
            operations.append({"sceneItemId": scene_item_id, "enabled": bool(item.get("enabled", item.get("sceneItemEnabled")))})

        applied: list[dict[str, Any]] = []
        for operation in operations:
            await self.set_scene_item_enabled(scene_name, operation["sceneItemId"], operation["enabled"])
            applied.append(operation)
        return applied

    async def apply_look_rule(self, look_name: str, force: bool = False) -> dict[str, Any] | None:
        rule = find_rule(self.config, look_name)
        if not rule:
            return None
        payload = rule_payload(rule)
        signature = rule_signature(look_name, payload)
        if not force and signature == self.last_visibility_signature:
            return {"ok": True, "skipped": True, "signature": signature}
        applied = await self.apply_scene_item_visibility(str(payload["sceneName"]), payload)
        self.last_visibility_signature = signature
        return {"ok": True, "signature": signature, "applied": applied}
