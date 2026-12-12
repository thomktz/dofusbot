"""Recognize the Dofus chat input border without reading chat text."""
from __future__ import annotations

import numpy as np


def chat_input_state(image: np.ndarray) -> tuple[bool, int, int] | None:
    """Return the focus state and a point inside the visible input border."""
    if image.ndim != 3 or image.shape[2] < 3:
        return None
    height, width = image.shape[:2]
    if height < 200 or width < 280:
        return None
    # Read a horizontal band inside the left-aligned chat field, away from
    # its rounded corners and channel selector. Two matching rails plus a
    # dark field between them distinguish it from text and nearby UI.
    row_start = int(height * .92)
    left, right = int(width * .041), int(width * .133)
    band = image[row_start:, left:right, :3].astype(np.int16)
    modes = []
    for focused, shades, tolerance in (
        (True, ((175, 172, 221), (175, 172, 221)), 26),
        (False, ((67, 67, 89), (65, 65, 87)), 8),
        (False, ((102, 101, 131), (101, 100, 130)), 10),
    ):
        rows = [np.flatnonzero((np.max(np.abs(band - shade), axis=2) <= tolerance).mean(axis=1) >= .9)
                for shade in shades]
        for bottom in rows[1]:
            if bottom < len(band) - max(4, int(height * .009)):
                continue
            for top in rows[0]:
                if max(8, int(height * .009)) <= bottom - top <= int(height * .05):
                    interior = band[top + 3:bottom - 2]
                    if interior.size and np.median(interior.max(axis=2)) < 60:
                        modes.append((focused, (left + right) // 2, row_start + (int(top) + int(bottom)) // 2))
                        break
    return modes[0] if modes and all(mode[0] == modes[0][0] for mode in modes) else None


def chat_input_focused(image: np.ndarray) -> bool | None:
    """Return focus when both rails of the input border are visible."""
    state = chat_input_state(image)
    return state[0] if state is not None else None
