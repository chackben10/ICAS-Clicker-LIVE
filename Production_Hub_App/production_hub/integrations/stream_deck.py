from __future__ import annotations

import copy
import re
import threading
from dataclasses import dataclass, field

from production_hub.core.config.models import AppPaths, JsonModel, ValidationError
from production_hub.core.config.repository import AtomicJsonRepository


# Stable commands are independent of their physical positions and displayed names.
COMMANDS = {
    "blank": "Unused",
    "stream_beginning": "Opening Cue",
    "camera": "Camera",
    "show_slides": "Show Slides",
    "service_logo": "Service Logo",
    "testimonies": "Testimonies",
    "macro": "Run Macro",
    "ending_stream": "Closing Cue",
    "camera_clear": "Camera + Clear Slide",
    "logo_clear": "Logo + Clear Slide",
    "clear_slide": "Clear Slide",
    "nsc_setup": "NSC Setup",
    "service_picker": "Pick Service Logo",
    "testimony_picker": "Pick Testimony Logo",
    "macro_picker": "Pick Macro",
    "pads": "Pads",
    "auto_show": "Auto-show",
    "clicker": "Clicker Can Present",
    "focus": "Focus Time",
    "tracking": "PTZ Auto-track",
    "settings": "Settings",
    "status": "Status",
}
DIALS = {
    "service_logo": "Service Logo",
    "testimony_logo": "Testimony Logo",
    "macro": "Macro",
    "focus": "Focus Seconds",
    "playlist": "Pad Playlist",
    "status": "Status",
}
ICONS = ["cue", "camera", "slides", "logo", "macro", "folder", "audio", "toggle", "clear", "tracking", "status"]


def default_slots() -> list[dict]:
    slots = [{"command": "blank", "label": "", "color": "#243247", "icon": "cue", "inputs": {}} for _ in range(36)]
    assignments = {
        0: "stream_beginning", 1: "camera", 2: "show_slides", 3: "service_logo",
        4: "testimonies", 5: "macro", 8: "ending_stream", 12: "service_picker",
        13: "testimony_picker", 14: "macro_picker", 16: "pads", 17: "nsc_setup",
        18: "auto_show", 19: "clicker", 20: "focus", 21: "tracking",
        22: "settings", 26: "status", 33: "camera_clear", 34: "logo_clear", 35: "clear_slide",
    }
    for index, command in assignments.items():
        icon = "cue"
        color = "#174a70"
        if command.endswith("picker") or command in {"pads", "settings"}:
            icon, color = "folder", "#59418a"
        if command in {"auto_show", "clicker", "focus", "tracking"}:
            icon, color = "toggle", "#245446"
        if "clear" in command:
            icon, color = "clear", "#8a2635"
        if command == "tracking":
            icon = "tracking"
        icon = {
            "camera": "camera", "show_slides": "slides", "service_logo": "logo",
            "testimonies": "logo", "macro": "macro", "status": "status",
        }.get(command, icon)
        slots[index].update(command=command, label=COMMANDS[command], icon=icon, color=color)
    return slots


@dataclass
class StreamDeckConfig(JsonModel):
    revision: int = 0
    slots: list[dict] = field(default_factory=default_slots)
    dials: list[str] = field(default_factory=lambda: list(DIALS))
    selections: dict[str, str] = field(default_factory=lambda: {
        "service_logo": "", "testimony_logo": "", "macro": "", "playlist": "",
    })

    def __post_init__(self) -> None:
        if type(self.revision) is not int or self.revision < 0:
            raise ValidationError("Invalid Stream Deck revision")
        if len(self.slots) != 36 or len(self.dials) != 6:
            raise ValidationError("The + XL layout requires 36 keys and six dials")
        normalized = []
        for slot in self.slots:
            if not isinstance(slot, dict):
                raise ValidationError("Each key must be an object")
            command = slot.get("command", "blank")
            if command not in COMMANDS and not (isinstance(command, str) and command.startswith("endpoint:")):
                raise ValidationError("Unknown Stream Deck command")
            if not isinstance(slot.get("label", ""), str) or len(slot.get("label", "")) > 80:
                raise ValidationError("Key labels must be at most 80 characters")
            if not re.fullmatch(r"#[0-9a-fA-F]{6}", slot.get("color", "#243247")):
                raise ValidationError("Key color must be #RRGGBB")
            if slot.get("icon", "cue") not in ICONS or not isinstance(slot.get("inputs", {}), dict):
                raise ValidationError("Invalid key icon or inputs")
            normalized.append({
                "command": command, "label": slot.get("label", ""),
                "color": slot.get("color", "#243247"), "icon": slot.get("icon", "cue"),
                "inputs": slot.get("inputs", {}),
            })
        self.slots = normalized
        if any(item not in DIALS for item in self.dials):
            raise ValidationError("Unknown dial assignment")
        if set(self.selections) != {"service_logo", "testimony_logo", "macro", "playlist"}:
            raise ValidationError("Invalid saved selections")
        if any(not isinstance(value, str) for value in self.selections.values()):
            raise ValidationError("Selections must be strings")


class StreamDeckConflict(ValueError):
    pass


class StreamDeckService:
    """Atomic, revision-checked layout and selection storage shared by UI and API."""

    def __init__(self, paths: AppPaths) -> None:
        self._lock = threading.RLock()
        self.repository = AtomicJsonRepository(
            paths.config_dir / "stream_deck.json", StreamDeckConfig,
            StreamDeckConfig, paths.automatic_backups_dir,
        )
        self._config = self.repository.load()

    def snapshot(self) -> dict:
        with self._lock:
            return copy.deepcopy(self._config.to_dict())

    def update(self, payload: dict) -> dict:
        with self._lock:
            if payload.get("revision") != self._config.revision:
                raise StreamDeckConflict("The deck settings changed. Reload before applying your edit.")
            data = self._config.to_dict()
            for key in ("slots", "dials"):
                if key in payload:
                    data[key] = copy.deepcopy(payload[key])
            if "selections" in payload:
                if not isinstance(payload["selections"], dict):
                    raise ValidationError("Selections must be an object")
                data["selections"].update(payload["selections"])
            data["revision"] += 1
            updated = StreamDeckConfig.from_dict(data)
            self.repository.save(updated, create_backup="slots" in payload or "dials" in payload)
            self._config = updated
            return self.snapshot()
