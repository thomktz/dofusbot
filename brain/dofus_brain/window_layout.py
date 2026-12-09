"""Deterministic, per-client Dofus window layout and coordinate transforms."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable


@dataclass(frozen=True)
class WindowSlot:
    profile_id: str
    x: float
    y: float
    w: float
    h: float

    def as_dict(self) -> dict[str, float | str]:
        return {"profile_id": self.profile_id, "x": self.x, "y": self.y, "w": self.w, "h": self.h}

    def screen_point(self, normalized_x: float, normalized_y: float) -> tuple[float, float]:
        """Map canonical game/content coordinates in [0, 1] into this window."""
        return self.x + self.w * normalized_x, self.y + self.h * normalized_y


def two_up(profile_ids: Iterable[str], display: tuple[float, float, float, float], *,
           gap: float = 12.0, top_inset: float = 38.0, margin: float = 12.0) -> list[WindowSlot]:
    """Return two content rectangles side by side in the usable main display.

    The input is intentionally plain numbers so the layout is testable without
    AppKit.  We reserve the macOS menu-bar/title-bar area and keep a small gap
    that makes focus changes visually obvious.
    """
    ids = list(profile_ids)
    if len(ids) != 2:
        raise ValueError("two_up needs exactly two profiles")
    x, y, w, h = (float(v) for v in display)
    usable_x, usable_y = x + margin, y + max(margin, top_inset)
    usable_w, usable_h = w - margin * 2, h - max(margin, top_inset) - margin
    if usable_w <= gap or usable_h <= 120:
        raise ValueError("display is too small for two Dofus windows")
    slot_w = (usable_w - gap) / 2
    return [
        WindowSlot(ids[0], usable_x, usable_y, slot_w, usable_h),
        WindowSlot(ids[1], usable_x + slot_w + gap, usable_y, slot_w, usable_h),
    ]
