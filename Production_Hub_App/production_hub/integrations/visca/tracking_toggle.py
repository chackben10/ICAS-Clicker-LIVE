from __future__ import annotations

import asyncio
import threading
import time
from typing import Any, Callable

from production_hub.integrations.panasonic_awp.models import PanasonicCommand


TRACKING_ACTIVITY_OWNER = "visca_autofocus_toggle"
ARM_RETRY_SECONDS = 6.0
ARM_RETRY_INTERVAL_SECONDS = 0.25


class ViscaAutofocusTrackingToggle:
    """Shared Subject Tracking switch for VISCA and local control surfaces."""

    def __init__(
        self,
        context: Any,
        *,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.context = context
        self._clock = clock
        self._last_toggle_at = float("-inf")
        self._lock = threading.RLock()
        self._arm_task: asyncio.Task[None] | None = None

    async def consume(self, command: PanasonicCommand) -> bool:
        """Return True when an autofocus command was handled and consumed."""

        visca = self.context.config.integrations.visca
        if (
            not visca.autofocus_toggles_subject_tracking
            # The Tenveo key alternates VISCA Auto Focus and Manual Focus
            # packets as its internal state changes. Both packets come from
            # the same physical button and are intentionally consumed as the
            # tracking toggle; neither should alter camera focus mode.
            or command.command not in {"#D11", "#D10"}
        ):
            return False

        with self._lock:
            now = self._clock()
            if now - self._last_toggle_at < visca.tracking_toggle_debounce_seconds:
                self._log(
                    "info",
                    "visca_tracking_toggle_debounced",
                    "Ignored a repeated VISCA autofocus packet",
                )
                return True
            self._last_toggle_at = now
            try:
                self._set_enabled_locked(not self.requested())
            except Exception:
                # Hardware packets are consumed even if persistence fails.
                pass
        return True

    def requested(self) -> bool:
        return bool(
            self.context.config.integrations.camera_tracking.automation.mode == "subject"
            and self.context.ptz_automation.arm_requested
        )

    async def set_enabled(self, enabled: bool) -> None:
        """Set a desired state from any of Hub's API or background event loops."""
        with self._lock:
            self._set_enabled_locked(enabled)

    def _set_enabled_locked(self, enabled: bool) -> None:
        if enabled and self.requested():
            return
        if not enabled:
            self._cancel_pending_arm()
            self._set_requested(False, "Operator turned Subject Tracking off")
            self._log(
                "info",
                "visca_tracking_toggled",
                "Subject Tracking turned off by an operator",
                enabled=False,
            )
        else:
            try:
                self.context.ptz_automation.set_arm_requested(
                    True,
                    owner=TRACKING_ACTIVITY_OWNER,
                )
                self.context.video.set_tracking_activity(
                    True,
                    owner=TRACKING_ACTIVITY_OWNER,
                )
                self._persist_mode(True)
            except Exception as exc:
                self.context.ptz_automation.set_arm_requested(
                    False,
                    owner=TRACKING_ACTIVITY_OWNER,
                )
                self.context.video.set_tracking_activity(
                    False,
                    owner=TRACKING_ACTIVITY_OWNER,
                )
                self._log(
                    "warning",
                    "visca_tracking_toggle_failed",
                    "Subject Tracking could not be requested",
                    error=str(exc),
                )
                raise
            self._cancel_pending_arm()
            self._arm_task = asyncio.create_task(self._arm_when_ready())
            self._log(
                "info", "visca_tracking_toggled",
                "Subject Tracking requested by an operator", enabled=True,
            )

    async def cancel_pending(self, reason: str) -> None:
        """Cancel a delayed hardware arm when the operator moves the camera."""

        with self._lock:
            if not self.context.ptz_automation.arm_requested:
                return
            self._cancel_pending_arm()
            self._set_requested(False, reason)

    def shutdown(self) -> None:
        with self._lock:
            self._cancel_pending_arm()
            self._release_analysis()

    async def _arm_when_ready(self) -> None:
        deadline = asyncio.get_running_loop().time() + ARM_RETRY_SECONDS
        task = asyncio.current_task()
        try:
            while True:
                with self._lock:
                    # A newer request may have replaced this task on another loop.
                    if self._arm_task is not task:
                        return
                    if self.context.config.integrations.camera_tracking.automation.mode != "subject":
                        self._release_analysis()
                        self._arm_task = None
                        return
                    ok, message = self.context.ptz_automation.arm()
                    if ok:
                        # The armed automation service now owns analysis activity.
                        self._release_analysis()
                        self._arm_task = None
                        self._log("info", "visca_tracking_armed", "Subject Tracking started")
                        return
                    if not _start_retryable(message):
                        self._arm_task = None
                        self._set_requested(False, f"Subject Tracking could not start: {message}")
                        self._log("warning", "visca_tracking_arm_failed", "Subject Tracking could not start", error=message)
                        return
                    if asyncio.get_running_loop().time() >= deadline:
                        self._arm_task = None
                        self._set_requested(False, "Subject Tracking timed out waiting for camera analysis")
                        self._log("warning", "visca_tracking_arm_timed_out", "Subject Tracking timed out waiting for fresh analysis")
                        return
                await asyncio.sleep(ARM_RETRY_INTERVAL_SECONDS)
        except asyncio.CancelledError:
            return

    def _release_analysis(self) -> None:
        self.context.ptz_automation.set_arm_requested(False, owner=TRACKING_ACTIVITY_OWNER)
        self.context.video.set_tracking_activity(False, owner=TRACKING_ACTIVITY_OWNER)

    def _set_requested(self, enabled: bool, reason: str) -> None:
        if not enabled:
            self.context.ptz_automation.set_arm_requested(
                False,
                owner=TRACKING_ACTIVITY_OWNER,
            )
            self.context.ptz_automation.disarm(reason)
            self.context.video.set_tracking_activity(
                False,
                owner=TRACKING_ACTIVITY_OWNER,
            )
        self._persist_mode(enabled)

    def _persist_mode(self, enabled: bool) -> None:
        current = self.context.config.integrations.camera_tracking
        config = type(current).from_dict(current.to_dict())
        config.enabled = True
        config.analyze_ptz = True
        config.analyze_audience = True
        config.automation.mode = "subject" if enabled else "off"
        config.automation.podium_zoom_enabled = True
        config.__post_init__()
        self.context.config.integrations.camera_tracking = config
        save = getattr(
            self.context.config_repository,
            "save_runtime_app_config",
            self.context.config_repository.save_app_config,
        )
        # This button is expected to be used frequently during a service, so
        # persist the mode atomically without creating a backup for every press.
        try:
            save(self.context.config)
        except Exception:
            self.context.config.integrations.camera_tracking = current
            raise
        self.context.video.reconfigure_tracking(config)
        self.context.ptz_automation.reconfigure(config)

    def _cancel_pending_arm(self) -> None:
        task = self._arm_task
        self._arm_task = None
        if task is not None and not task.done():
            loop = task.get_loop()
            if not loop.is_closed():
                loop.call_soon_threadsafe(task.cancel)

    def _log(self, level: str, event: str, message: str, **metadata: object) -> None:
        callback = getattr(self.context.logger, level, None)
        if callback is not None:
            callback(event, message, **metadata)


def _start_retryable(message: str) -> bool:
    return any(
        text in str(message)
        for text in (
            "fresh analysis",
            "fresh frame",
            "Waiting for",
            "calibration is not locked",
        )
    )
