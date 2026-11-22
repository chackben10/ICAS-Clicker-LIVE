"""The ICAS sanctuary as boxes, in metres.

Axes: x to the right as the congregation faces the stage, y up, z from the
stage toward the cameras. z = 0 is the front edge of the platform's side
blocks; the centre steps are recessed behind it. Dimensions come from the
calibration stills and the 2026-10 diagnostic recordings (pews, two side
blocks with three centre steps, pulpit, communion table, green alcove with a
drum riser). They are estimates: the viewer can overlay the real Audience
and PTZ photos to check them, and every number here is one place to fix.

Everything the cameras can see is a box. ``occludes`` marks the ones that hide
people (pews, pulpit, table, piano, stands): the fast simulator ray-tests
against those, and the browser renders the same list, so the picture the app
analyses and the truth the simulator scores agree.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field

# Fitted to the calibration photos by fit_room.py (2026-10-25): median
# landmark error 6 px across the Audience photo and two PTZ poses.
DECK = 0.61          # platform height
RISER = 0.91         # drum/keyboard riser height
FRONT_WALL_Z = -4.04 # white wall with the two doors
ALCOVE_Z = -5.6      # green back wall
NAVE_HALF = 5.45
BACK_Z = 13.4
CEILING = 6.4
BLOCK_INNER, BLOCK_LEFT, BLOCK_RIGHT = 1.36, -3.57, 5.37   # side blocks' x edges
PULPIT_Z, PULPIT_HALF, PULPIT_HEIGHT = -1.20, 0.31, 1.32   # front face, half width, above the deck
TABLE_Z, TABLE_HALF = 1.43, 0.74                           # front face
PEW_FIRST, PEW_SPACING, AISLE_HALF = 3.52, 0.9435, 0.73


@dataclass
class Box:
    name: str
    min: tuple[float, float, float]
    max: tuple[float, float, float]
    kind: str = "solid"      # material key for the renderer
    occludes: bool = True
    walkable: bool = False   # its top is floor someone can stand on


@dataclass
class Venue:
    boxes: list[Box] = field(default_factory=list)
    lights: list[dict] = field(default_factory=list)

    def floor_height(self, x: float, z: float) -> float:
        """Height of whatever someone standing at (x, z) stands on."""
        height = 0.0
        for box in self.boxes:
            if box.walkable and box.min[0] <= x <= box.max[0] and box.min[2] <= z <= box.max[2]:
                height = max(height, box.max[1])
        return height

    def occluders(self) -> list[Box]:
        return [box for box in self.boxes if box.occludes]

    def as_json(self) -> dict:
        return {"boxes": [asdict(box) for box in self.boxes], "lights": self.lights,
                "nave_half": NAVE_HALF, "back_z": BACK_Z, "ceiling": CEILING,
                "front_wall_z": FRONT_WALL_Z, "alcove_z": ALCOVE_Z, "deck": DECK,
                "pew_first": PEW_FIRST, "pew_spacing": PEW_SPACING, "pew_banks": PEW_BANKS}


PEW_BANKS = {"L": (-AISLE_HALF - 4.1, -AISLE_HALF), "R": (AISLE_HALF, AISLE_HALF + 4.1)}


def _pews(boxes: list[Box]) -> None:
    rows, first, spacing = 9, PEW_FIRST, PEW_SPACING
    for side, (x0, x1) in PEW_BANKS.items():
        for row in range(rows):
            z = first + row * spacing
            boxes.append(Box(f"pew-{side}{row + 1}-seat", (x0, 0.38, z), (x1, 0.46, z + 0.48), "pew"))
            boxes.append(Box(f"pew-{side}{row + 1}-back", (x0, 0.40, z + 0.50), (x1, 0.95, z + 0.58), "pew"))
            for end_x in (x0, x1 - 0.07):
                boxes.append(Box(f"pew-{side}{row + 1}-end{'a' if end_x == x0 else 'b'}",
                                 (end_x, 0.0, z - 0.02), (end_x + 0.07, 1.00, z + 0.60), "pew_end"))


def build_venue() -> Venue:
    b: list[Box] = []
    # Room shell (seen, never hides anyone: people are always inside it).
    b.append(Box("floor", (-NAVE_HALF, -0.05, ALCOVE_Z), (NAVE_HALF, 0.0, BACK_Z), "carpet", False, True))
    b.append(Box("wall-left", (-NAVE_HALF - 0.2, 0.0, FRONT_WALL_Z), (-NAVE_HALF, CEILING, BACK_Z), "wall", False))
    b.append(Box("wall-right", (NAVE_HALF, 0.0, FRONT_WALL_Z), (NAVE_HALF + 0.2, CEILING, BACK_Z), "wall", False))
    b.append(Box("wall-back", (-NAVE_HALF, 0.0, BACK_Z), (NAVE_HALF, CEILING, BACK_Z + 0.2), "wall", False))
    b.append(Box("ceiling", (-NAVE_HALF, CEILING, ALCOVE_Z), (NAVE_HALF, CEILING + 0.2, BACK_Z), "ceiling", False))
    for side, sign in (("left", -1), ("right", 1)):
        x_in, x_out = sorted((sign * 2.5, sign * NAVE_HALF))
        b.append(Box(f"front-wall-{side}", (x_in, 0.0, FRONT_WALL_Z - 0.2), (x_out, CEILING, FRONT_WALL_Z), "wall", False))
        x_a, x_b = sorted((sign * 2.5, sign * 2.7))
        b.append(Box(f"alcove-side-{side}", (x_a, 0.0, ALCOVE_Z), (x_b, CEILING, FRONT_WALL_Z), "wall", False))
        # The right door opens onto the deck; the left (EXIT) one is past the
        # left block, at floor level.
        door_x, door_y = (4.95, DECK) if sign > 0 else (-4.75, 0.0)
        b.append(Box(f"door-{side}", (door_x - 0.45, door_y, FRONT_WALL_Z - 0.05), (door_x + 0.45, door_y + 2.1, FRONT_WALL_Z + 0.03), "door", False))
        b.append(Box(f"tv-{side}", (sign * 3.9 - 0.75, 3.2, FRONT_WALL_Z), (sign * 3.9 + 0.75, 4.05, FRONT_WALL_Z + 0.08), "tv", False))
        for k, z in enumerate((0.6, 4.6, 8.6)):
            wx0, wx1 = sorted((sign * NAVE_HALF, sign * (NAVE_HALF - 0.04)))
            b.append(Box(f"window-{side}-{k}", (wx0, 1.3, z), (wx1, 3.9, z + 1.1), "window", False))
        # Dark wooden arch ribs down the nave walls.
        for k, z in enumerate((-0.6, 3.1, 6.8, 10.5)):
            rx0, rx1 = sorted((sign * NAVE_HALF, sign * (NAVE_HALF - 0.18)))
            b.append(Box(f"rib-{side}-{k}", (rx0, 0.0, z), (rx1, CEILING, z + 0.22), "trim", False))
    b.append(Box("alcove-wall", (-2.5, 0.0, ALCOVE_Z - 0.2), (2.5, CEILING, ALCOVE_Z), "alcove", False))
    b.append(Box("cross-panel", (-1.0, 3.0, ALCOVE_Z), (1.0, 5.6, ALCOVE_Z + 0.06), "panel", False))
    b.append(Box("cross-upright", (-0.07, 3.5, ALCOVE_Z + 0.06), (0.07, 5.2, ALCOVE_Z + 0.1), "cross", False))
    b.append(Box("cross-bar", (-0.45, 4.55, ALCOVE_Z + 0.06), (0.45, 4.68, ALCOVE_Z + 0.1), "cross", False))

    # Platform: two side blocks to the front line, three recessed centre steps.
    b.append(Box("deck", (BLOCK_LEFT, 0.0, ALCOVE_Z), (BLOCK_RIGHT, DECK, -0.6), "stage", False, True))
    b.append(Box("block-left", (BLOCK_LEFT, 0.0, -0.6), (-BLOCK_INNER, DECK, 0.0), "stage", False, True))
    b.append(Box("block-right", (BLOCK_INNER, 0.0, -0.6), (BLOCK_RIGHT, DECK, 0.0), "stage", False, True))
    b.append(Box("step-1", (-BLOCK_INNER, 0.0, -0.3), (BLOCK_INNER, DECK / 3, 0.0), "stage", False, True))
    b.append(Box("step-2", (-BLOCK_INNER, 0.0, -0.6), (BLOCK_INNER, 2 * DECK / 3, -0.3), "stage", False, True))
    b.append(Box("riser", (0.4, DECK, ALCOVE_Z), (2.5, RISER, -4.4), "stage", False, True))

    # Furniture that hides people.
    pz, ph, pw = PULPIT_Z, PULPIT_HEIGHT, PULPIT_HALF
    b.append(Box("pulpit", (-pw, DECK, pz - 0.45), (pw, DECK + ph, pz), "wood"))
    b.append(Box("pulpit-wing-left", (-pw - 0.26, DECK, pz - 0.4), (-pw, DECK + ph - 0.22, pz - 0.05), "wood"))
    b.append(Box("pulpit-wing-right", (pw, DECK, pz - 0.4), (pw + 0.26, DECK + ph - 0.22, pz - 0.05), "wood"))
    tz, th = TABLE_Z, TABLE_HALF
    b.append(Box("table-top", (-th, 0.78, tz - 0.5), (th, 0.86, tz), "wood"))
    b.append(Box("table-front", (-th, 0.30, tz - 0.07), (th, 0.78, tz), "wood"))
    for side, x in (("l", -th + 0.04), ("r", th - 0.08)):
        b.append(Box(f"table-leg-{side}", (x, 0.0, tz - 0.5), (x + 0.04, 0.78, tz), "wood"))
    # 2026-10 layout: grand piano back left, drums and keyboard on the riser.
    b.append(Box("piano", (-2.45, DECK + 0.25, -5.1), (-0.9, DECK + 1.0, -3.5), "piano"))
    b.append(Box("piano-bench", (-1.9, DECK, -3.3), (-1.2, DECK + 0.5, -2.95), "piano"))
    b.append(Box("keyboard", (1.0, RISER + 0.85, -5.0), (2.2, RISER + 0.95, -4.65), "black"))
    b.append(Box("drums", (0.6, RISER, -5.5), (1.7, RISER + 1.1, -4.8), "black"))
    for side, x in (("left", -3.0), ("right", 3.6)):
        b.append(Box(f"speaker-{side}", (x - 0.25, DECK, -3.7), (x + 0.25, DECK + 0.75, -3.3), "black"))
    b.append(Box("monitor-left", (-2.3, DECK, -0.5), (-1.7, DECK + 0.32, -0.1), "black"))
    b.append(Box("monitor-right", (1.8, DECK, -0.5), (2.4, DECK + 0.32, -0.1), "black"))
    b.append(Box("stand-desk", (1.0, DECK + 1.05, -1.75), (1.45, DECK + 1.35, -1.68), "black"))
    b.append(Box("stand-pole", (1.2, DECK, -1.73), (1.24, DECK + 1.05, -1.69), "black"))
    _pews(b)
    lights = [
        {"type": "hemisphere", "sky": "#fff7e8", "ground": "#6d6a5c", "intensity": 1.1},
        {"type": "directional", "color": "#fff1d6", "intensity": 1.6, "position": [-6, 9, 6]},
        {"type": "directional", "color": "#ffffff", "intensity": 0.5, "position": [4, 6, 14]},
    ]
    return Venue(b, lights)


VENUE = build_venue()
