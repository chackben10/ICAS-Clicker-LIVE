"""Normalized image rectangles shared by PTZ geometry and click-to-frame."""

from __future__ import annotations

import math
from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class NormalizedRect:
    """Top-left-origin rectangle whose values are normalized to the video frame."""

    x: float
    y: float
    width: float
    height: float

    def clamped(self) -> NormalizedRect:
        left = max(0.0, min(1.0, float(self.x)))
        top = max(0.0, min(1.0, float(self.y)))
        right = max(left, min(1.0, float(self.x + self.width)))
        bottom = max(top, min(1.0, float(self.y + self.height)))
        return NormalizedRect(left, top, right - left, bottom - top)

    @property
    def area(self) -> float:
        return max(0.0, self.width) * max(0.0, self.height)

    @property
    def center(self) -> tuple[float, float]:
        return self.x + self.width / 2.0, self.y + self.height / 2.0

    def contains(self, x: float, y: float) -> bool:
        return self.x <= x <= self.x + self.width and self.y <= y <= self.y + self.height

    def intersection_over_union(self, other: NormalizedRect) -> float:
        left = max(self.x, other.x)
        top = max(self.y, other.y)
        right = min(self.x + self.width, other.x + other.width)
        bottom = min(self.y + self.height, other.y + other.height)
        intersection = max(0.0, right - left) * max(0.0, bottom - top)
        union = self.area + other.area - intersection
        return intersection / union if union > 0 else 0.0

    def center_distance(self, other: NormalizedRect) -> float:
        own_x, own_y = self.center
        other_x, other_y = other.center
        return math.hypot(own_x - other_x, own_y - other_y)


_BODY_FIELDS = (
    "head_x", "head_y", "head_top", "shoulder_x", "shoulder_y", "hip_x", "hip_y", "ankle_x", "ankle_y",
)
