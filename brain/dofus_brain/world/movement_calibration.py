"""User-driven, packet-confirmed calibration of the role-play grid.

Every accepted sample is a real left click inside Dofus paired with the
following *own-character* movement destination from the passive protocol
stream.  We never infer a cell from a timer or a screenshot.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from time import monotonic
from typing import Any

import numpy as np

# A movement click can legitimately land anywhere inside a diamond, rather
# than precisely at its geometric centre.  On Thomas's current client that is
# roughly 36 px wide and 18 px high.  These values are deliberately wider than
# the old centre-click-only limit, but still small enough to reject a click
# intercepted by a UI element or paired with a different movement.
INLIER_FLOOR_PX = 34.0
# This is not a centre-click tolerance.  It is only the permitted amount by
# which a fitted destination may fall *outside* its own diamond, accounting
# for a finite sample set and rounding by Dofus's click-to-cell routing.
OUTSIDE_TOLERANCE_PX = 10.0


def cell_features(cell: int) -> tuple[float, float]:
    row, col = divmod(int(cell), 14)
    return float(col + (row % 2) / 2), float(row / 2)


@dataclass
class MovementSample:
    id: int
    x: float
    y: float
    offset_floor: int
    state: str = "waiting"  # waiting | accepted | excluded
    cell: int | None = None
    reason: str | None = None
    residual: float | None = None

    def payload(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class MovementCalibration:
    """One calibration session for one immutable Dofus content rectangle."""
    window: tuple[float, float, float, float]
    own_id: int
    samples: list[MovementSample] = field(default_factory=list)
    next_id: int = 1
    started_at: float = field(default_factory=monotonic)

    def click(self, x: float, y: float, offset_floor: int) -> MovementSample:
        for sample in self.samples:
            if sample.state == "waiting":
                sample.state = "excluded"
                sample.reason = "a newer click arrived before a player movement"
        sample = MovementSample(self.next_id, float(x), float(y), int(offset_floor))
        self.next_id += 1
        self.samples.append(sample)
        return sample

    def observe_movement(self, offset: int | None, actor_id: int | None, end_cell: int | None) -> MovementSample | None:
        if actor_id != self.own_id or end_cell is None or not 0 <= int(end_cell) < 560:
            return None
        waiting = next((item for item in reversed(self.samples) if item.state == "waiting"), None)
        if waiting is None or offset is None or int(offset) <= waiting.offset_floor:
            return None
        waiting.state = "accepted"
        waiting.cell = int(end_cell)
        return waiting

    def remove(self, sample_id: int) -> None:
        sample = next((item for item in self.samples if item.id == int(sample_id)), None)
        if sample is None:
            raise ValueError("calibration sample was not found")
        sample.state = "excluded"
        sample.reason = "removed by user"

    def accepted(self) -> list[MovementSample]:
        return [item for item in self.samples if item.state == "accepted" and item.cell is not None]

    def payload(self, fit: dict[str, Any] | None = None) -> dict[str, Any]:
        samples = self.samples
        return {
            "state": "recording", "message": "Click walkable map cells; each completed own movement becomes a sample.",
            "samples": [item.payload() for item in samples],
            "accepted": len(self.accepted()), "waiting": sum(item.state == "waiting" for item in samples),
            "window": list(self.window), "fit": fit,
        }


def fit_grid(samples: list[MovementSample]) -> dict[str, Any]:
    """Robustly fit the four canonical Dofus grid parameters.

    The map is a regular staggered diamond grid.  Fitting arbitrary shear
    would hide bad samples and produce a grid the click engine cannot safely
    invert, so use the known geometry and reject outliers instead.
    """
    accepted = [item for item in samples if item.state == "accepted" and item.cell is not None]
    if len(accepted) < 8:
        raise ValueError("collect at least 8 confirmed movement samples before fitting")
    q = np.array([cell_features(item.cell)[0] for item in accepted], dtype=float)
    r = np.array([cell_features(item.cell)[1] for item in accepted], dtype=float)
    px = np.array([item.x for item in accepted], dtype=float)
    py = np.array([item.y for item in accepted], dtype=float)
    keep = np.ones(len(accepted), dtype=bool)
    for _ in range(4):
        if int(keep.sum()) < 6:
            break
        ox, cw = np.linalg.lstsq(np.column_stack((np.ones(int(keep.sum())), q[keep])), px[keep], rcond=None)[0]
        oy, ch = np.linalg.lstsq(np.column_stack((np.ones(int(keep.sum())), r[keep])), py[keep], rcond=None)[0]
        residual = np.hypot(px - (ox + cw * q), py - (oy + ch * r))
        median = float(np.median(residual[keep]))
        # A real map click need not be at a cell centre: it can be anywhere in
        # the destination diamond.  The old 5 px floor silently assumed
        # centre-clicks and turned normal clicks near actors into "outliers".
        # Keep the model robust against an intercepted/mismatched click, but
        # allow that physical within-cell variation.
        limit = max(INLIER_FLOOR_PX, median * 3.0)
        next_keep = residual <= limit
        if np.array_equal(next_keep, keep):
            break
        keep = next_keep
    if int(keep.sum()) < 6:
        raise ValueError("too few consistent samples; remove outliers and capture more movements")
    ox, cw = np.linalg.lstsq(np.column_stack((np.ones(int(keep.sum())), q[keep])), px[keep], rcond=None)[0]
    oy, ch = np.linalg.lstsq(np.column_stack((np.ones(int(keep.sum())), r[keep])), py[keep], rcond=None)[0]
    residual = np.hypot(px - (ox + cw * q), py - (oy + ch * r))

    # A click is evidence that the corresponding *diamond contains that
    # point*, not evidence that the point is the diamond centre.  The centre
    # residual is still useful to robustly discard an obviously unrelated
    # movement, but it must never be used as the success criterion.
    #
    # In diamond coordinates, |dx|/(cw/2) + |dy|/(ch/2) <= 1 means inside.
    # Convert only the amount outside back to pixels for a human-readable
    # diagnostic.  Valid off-centre clicks therefore have zero outside error.
    norm = (np.abs(px - (ox + cw * q)) / max(abs(float(cw)) / 2.0, 1e-6)
            + np.abs(py - (oy + ch * r)) / max(abs(float(ch)) / 2.0, 1e-6))
    outside = np.maximum(0.0, norm - 1.0) * min(abs(float(cw)) / 2.0, abs(float(ch)) / 2.0)
    for item, error, retained in zip(accepted, residual, keep):
        item.residual = round(float(error), 2)
        if not retained:
            item.state = "excluded"
            item.reason = f"automatic outlier ({error:.1f}px)"
    retained = [item for item in accepted if item.state == "accepted"]
    retained_indices = [i for i, item in enumerate(accepted) if item.state == "accepted"]
    coverage = len({(int(item.cell) // 14 // 10, int(item.cell) % 14 // 4) for item in retained})
    return {
        "ox": float(ox), "oy": float(oy), "cw": abs(float(cw)), "ch": abs(float(ch)),
        "mean_error": round(float(np.mean([item.residual or 0.0 for item in retained])), 2),
        "max_error": round(max((item.residual or 0.0 for item in retained), default=0.0), 2),
        "mean_outside": round(float(np.mean(outside[retained_indices])) if retained_indices else 0.0, 2),
        "max_outside": round(float(np.max(outside[retained_indices])) if retained_indices else 0.0, 2),
        "inliers": len(retained), "outliers": len(accepted) - len(retained), "coverage": coverage,
    }
