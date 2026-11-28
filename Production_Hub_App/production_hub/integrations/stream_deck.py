from __future__ import annotations

import copy
import re
import threading
import time
import sys
from collections import deque
from dataclasses import dataclass, field

from production_hub.core.config.models import AppPaths, JsonModel, ValidationError
from production_hub.core.config.repository import AtomicJsonRepository


# Stable commands are independent of their physical positions and displayed names.
COMMANDS = {
    "blank": "Unused",
    "stream_beginning": "Stream Beginning",
    "camera": "Camera",
    "show_slides": "Show Slides",
    "service_logo": "Service Logo",
    "testimonies": "Testimonies",
    "macro": "Run Macro",
    "ending_stream": "Ending Stream",
    "camera_clear": "Camera + Clear Slide",
    "logo_clear": "Logo + Clear Slide",
    "clear_slide": "Clear Slide",
    "nsc_setup": "NSC Setup",
    "service_picker": "Pick Service Logo",
    "testimony_picker": "Pick Testimony Logo",
    "macro_picker": "Pick Macro",
    "pads": "Pads",
    "clear_pads": "Clear Music",
    "auto_show": "Auto-Show",
    "clicker": "Clicker Can Present",
    "focus": "Focus Time",
    "settings": "Settings",
    "status": "Status",
    "pause_stream": "Pause Stream",
}
# Keys whose feature was removed load as blank keys instead of failing the
# whole layout: "tracking" was the PTZ Auto-Track toggle (removed 2026-11).
RETIRED_COMMANDS = {"tracking"}
RETIRED_ICONS = {"tracking"}


def _blank_slot() -> dict:
    return {"command": "blank", "label": "", "color": "#151a21", "icon": "cue", "inputs": {}}


DEFAULT_DIALS = ["service_logo", "testimony_logo", "macro", "focus", "blank", "blank"]
DIALS = {
    "blank": "Unused",
    "service_logo": "Service Logo",
    "testimony_logo": "Testimony Logo",
    "macro": "Macro",
    "focus": "Focus Seconds",
    "playlist": "Pad Playlist",
    "status": "Status",
}
ICONS = ["cue", "broadcast", "broadcast_stop", "camera", "slides", "logo", "testimonies", "macro", "folder", "audio", "audio_clear", "toggle", "pause", "clear", "status", "setup", "focus", "clicker", "home", "back", "previous", "next", "refresh", "history"]
DEFAULT_STYLES = {
    "cue": {"accent":"#79c4ff", "background":"#222c39"},
    "service_logo": {"accent":"#79c4ff", "background":"#223346"},
    "testimony_logo": {"accent":"#71d0ca", "background":"#203a3c"},
    "macro": {"accent":"#bb9bed", "background":"#302b40"},
    "focus": {"accent":"#ffc354", "background":"#3a3020"},
    "gold": {"accent":"#ffc354", "background":"#3a3020"},
    "toggle": {"accent":"#7bd8ac", "background":"#222c39"},
    "clear": {"accent":"#ff95a6", "background":"#602a39"},
    "neutral": {"accent":"#b7c1cf", "background":"#2c323c"},
}



def default_slots() -> list[dict]:
    slots = [_blank_slot() for _ in range(36)]
    assignments = {
        0: "stream_beginning", 1: "camera", 2: "show_slides", 3: "service_logo",
        4: "testimonies", 5: "ending_stream", 7: "nsc_setup", 8: "status",
        10: "camera_clear", 11: "clear_slide", 12: "logo_clear",
        17: "pause_stream",
        18: "auto_show", 19: "clicker", 20: "focus",
        22: "pads", 23: "macro", 31: "clear_pads",
    }
    for index, command in assignments.items():
        icon = "cue"
        color = "#174a70"
        if command.endswith("picker") or command in {"pads", "settings"}:
            icon, color = "folder", "#59418a"
        if command in {"auto_show", "clicker", "focus"}:
            icon, color = "toggle", "#245446"
        if "clear" in command:
            icon, color = "clear", "#8a2635"
        icon = {
            "camera": "camera", "show_slides": "slides", "service_logo": "logo",
            "testimonies": "testimonies", "macro": "macro", "status": "status",
            "stream_beginning": "broadcast", "ending_stream": "broadcast_stop", "nsc_setup": "setup",
            "camera_clear": "camera", "logo_clear": "logo", "clear_pads": "audio_clear",
            "focus": "focus", "clicker": "clicker", "pads": "audio", "pause_stream": "pause",
        }.get(command, icon)
        color = ("#602a39" if command in {"clear_slide", "clear_pads"} else
                 "#3a3020" if command in {"stream_beginning", "ending_stream", "nsc_setup"} else
                 "#2c323c" if command == "status" else
                 "#292638" if command in {"service_logo", "testimonies", "logo_clear", "macro", "pads"} else "#222c39")
        slots[index].update(command=command, label={"camera_clear":"Camera", "logo_clear":"Service Logo"}.get(command, COMMANDS[command]), icon=icon, color=color)
    return slots


@dataclass
class StreamDeckConfig(JsonModel):
    revision: int = 0
    slots: list[dict] = field(default_factory=default_slots)
    dials: list[str] = field(default_factory=lambda: list(DEFAULT_DIALS))
    styles: dict = field(default_factory=lambda: copy.deepcopy(DEFAULT_STYLES))
    selections: dict[str, str] = field(default_factory=lambda: {
        "service_logo": "", "testimony_logo": "", "macro": "", "playlist": "",
    })

    def __post_init__(self) -> None:
        if type(self.revision) is not int or self.revision < 0:
            raise ValidationError("Invalid Stream Deck revision")
        if len(self.slots) != 36 or len(self.dials) != 6:
            raise ValidationError("The + XL layout requires 36 keys and six dials")
        if not isinstance(self.styles, dict) or set(self.styles) - set(DEFAULT_STYLES):
            raise ValidationError("Unknown display style")
        styles = copy.deepcopy(DEFAULT_STYLES)
        for name, colors in self.styles.items():
            if not isinstance(colors, dict) or set(colors) != {"accent", "background"}:
                raise ValidationError("Styles require accent and background colors")
            if any(not isinstance(value, str) or not re.fullmatch(r"#[0-9a-fA-F]{6}", value) for value in colors.values()):
                raise ValidationError("Style colors must be #RRGGBB")
            styles[name] = colors
        self.styles = styles
        normalized = []
        for slot in self.slots:
            if not isinstance(slot, dict):
                raise ValidationError("Each key must be an object")
            if slot.get("command") in RETIRED_COMMANDS:
                slot = _blank_slot()
            elif slot.get("icon") in RETIRED_ICONS:
                slot = {**slot, "icon": "cue"}
            command = slot.get("command", "blank")
            if command not in COMMANDS and not (isinstance(command, str) and command.startswith("endpoint:")):
                raise ValidationError("Unknown Stream Deck command")
            if not isinstance(slot.get("label", ""), str) or len(slot.get("label", "")) > 80:
                raise ValidationError("Key labels must be at most 80 characters")
            if not re.fullmatch(r"#[0-9a-fA-F]{6}", slot.get("color", "#243247")):
                raise ValidationError("Key color must be #RRGGBB")
            if slot.get("icon", "cue") not in ICONS or not isinstance(slot.get("inputs", {}), dict):
                raise ValidationError("Invalid key icon or inputs")
            accent = slot.get("accent", "")
            if not isinstance(accent, str) or (accent and not re.fullmatch(r"#[0-9a-fA-F]{6}", accent)):
                raise ValidationError("Key accent must be blank or #RRGGBB")
            normalized.append({
                "command": command, "label": slot.get("label", ""),
                "color": slot.get("color", "#243247"), "icon": slot.get("icon", "cue"),
                "inputs": slot.get("inputs", {}),
                **({"accent": accent} if accent else {}),
            })
        self.slots = normalized
        if any(item not in DIALS for item in self.dials):
            raise ValidationError("Unknown dial assignment")
        if set(self.selections) != {"service_logo", "testimony_logo", "macro", "playlist"}:
            raise ValidationError("Invalid saved selections")
        if any(not isinstance(value, str) for value in self.selections.values()):
            raise ValidationError("Selections must be strings")


@dataclass
class StreamDeckInputSettings(JsonModel):
    enabled: bool = False

    def __post_init__(self) -> None:
        if type(self.enabled) is not bool:
            raise ValidationError("Input-test mode must be a boolean")


class StreamDeckConflict(ValueError):
    pass


class StreamDeckService:
    """Atomic, revision-checked layout and selection storage shared by UI and API."""

    def __init__(self, paths: AppPaths, *, development_mode: bool | None = None) -> None:
        self.development_mode = not getattr(sys, "frozen", False) if development_mode is None else development_mode
        self._lock = threading.RLock()
        self.repository = AtomicJsonRepository(
            paths.config_dir / "stream_deck.json", StreamDeckConfig,
            StreamDeckConfig, paths.automatic_backups_dir,
        )
        self._config = self.repository.load()
        # Add the new control below Status only when that position is unused.
        # Existing custom keys and layouts that already include it are preserved.
        if not any(slot['command'] == 'pause_stream' for slot in self._config.slots):
            status = next((i for i, slot in enumerate(self._config.slots) if slot['command'] == 'status'), None)
            if status is not None and status + 9 < 36 and self._config.slots[status + 9]['command'] == 'blank':
                self._config.slots[status + 9] = dict(_blank_slot(), command='pause_stream', label='Pause Stream', icon='pause', color='#222c39')
                self._config.revision += 1
                self.repository.save(self._config)
        self._events = deque(maxlen=200)
        self._sequence = 0
        self._input_settings = AtomicJsonRepository(paths.config_dir / "stream_deck_input_test.json", StreamDeckInputSettings, StreamDeckInputSettings, paths.automatic_backups_dir)
        self._test_mode = self.development_mode and self._input_settings.load().enabled
        self._keys_seen = set()
        self._dials_seen = set()
        self._touch_seen = set()

    def snapshot(self) -> dict:
        with self._lock:
            return copy.deepcopy(self._config.to_dict())

    def update(self, payload: dict) -> dict:
        with self._lock:
            if payload.get("revision") != self._config.revision:
                raise StreamDeckConflict("The deck settings changed. Reload before applying your edit.")
            data = self._config.to_dict()
            for key in ("slots", "dials", "styles"):
                if key in payload:
                    data[key] = copy.deepcopy(payload[key])
            if "selections" in payload:
                if not isinstance(payload["selections"], dict):
                    raise ValidationError("Selections must be an object")
                data["selections"].update(payload["selections"])
            data["revision"] += 1
            updated = StreamDeckConfig.from_dict(data)
            self.repository.save(updated, create_backup=any(key in payload for key in ("slots", "dials", "styles", "selections")))
            self._config = updated
            return self.snapshot()


    def set_test_mode(self, enabled: bool) -> None:
        if not self.development_mode:
            raise ValidationError("Input-test mode is available only when Production Hub runs from source")
        if type(enabled) is not bool:
            raise ValidationError("Test mode must be a boolean")
        with self._lock:
            self._input_settings.save(StreamDeckInputSettings(enabled), create_backup=False)
            self._test_mode = enabled

    def input_snapshot(self) -> dict:
        with self._lock:
            return {"testMode": self._test_mode, "sequence": self._sequence,
                    "keys": sorted(self._keys_seen), "dials": sorted(self._dials_seen), "touch": sorted(self._touch_seen),
                    "events": copy.deepcopy(list(self._events))}

    def clear_inputs(self) -> None:
        with self._lock:
            self._events.clear()
            self._keys_seen.clear()
            self._dials_seen.clear()
            self._touch_seen.clear()

    def record_input(self, payload: dict) -> dict:
        event_id = payload.get("id")
        kind = payload.get("type")
        controller = payload.get("controller")
        slot = payload.get("slot")
        allowed = {"Keypad": {"keyDown"}, "Encoder": {"dialRotate", "dialDown", "touchTap"}}
        if not isinstance(event_id, str) or not re.fullmatch(r"[a-zA-Z0-9_-]{1,80}", event_id):
            raise ValidationError("Invalid input identifier")
        if controller not in allowed or kind not in allowed[controller] or type(slot) is not int or not 0 <= slot < (36 if controller == "Keypad" else 6):
            raise ValidationError("Invalid deck input")
        for field in ("label", "command", "page"):
            if not isinstance(payload.get(field, ""), str) or len(payload.get(field, "")) > 160:
                raise ValidationError("Invalid input description")
        ticks = payload.get("ticks", 0)
        if type(ticks) is not int or abs(ticks) > 10000:
            raise ValidationError("Invalid dial rotation")
        with self._lock:
            if not self.development_mode:
                return {"received": True, "sequence": 0, "testMode": False, "duplicate": False, "monitoring": False}
            existing = next((value for value in self._events if value["id"] == event_id), None)
            if existing:
                return {"received": True, "sequence": existing["sequence"], "testMode": self._test_mode, "duplicate": True}
            self._sequence += 1
            event = {"id": event_id, "sequence": self._sequence, "time": time.strftime("%H:%M:%S"),
                     "controller": controller, "slot": slot, "type": kind, "ticks": ticks,
                     "page": payload.get("page", ""), "label": payload.get("label", ""),
                     "command": payload.get("command", ""), "status": "Received", "detail": "Received by Production Hub"}
            self._events.append(event)
            (self._keys_seen if controller == "Keypad" else self._touch_seen if kind == "touchTap" else self._dials_seen).add(slot)
            return {"received": True, "sequence": self._sequence, "testMode": self._test_mode, "duplicate": False}

    def finish_input(self, payload: dict) -> dict:
        if payload.get("status") not in {"Test only", "Handled", "Failed", "Ignored"}:
            raise ValidationError("Invalid input result")
        detail = payload.get("detail", "")
        if not isinstance(detail, str) or len(detail) > 240:
            raise ValidationError("Invalid input result detail")
        with self._lock:
            event = next((value for value in self._events if value["id"] == payload.get("id")), None)
            if event is None:
                raise ValidationError("Unknown input identifier")
            event.update(status=payload["status"], detail=detail)
            return {"ok": True}
