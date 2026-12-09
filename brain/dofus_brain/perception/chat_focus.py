"""Recognize the Dofus chat input border without reading chat text."""
from __future__ import annotations

import numpy as np


def chat_input_focused(image: np.ndarray) -> bool | None:
    """Return focus when both rails of the input border are visible."""
    if image.ndim != 3 or image.shape[2] < 3:
        return None
    height, width = image.shape[:2]
    if height < 200 or width < 280:
        return None
    # Read a horizontal band inside the left-aligned chat field, away from
    # its rounded corners and channel selector. Two matching rails plus a
    # dark field between them distinguish it from text and nearby UI.
    band = image[int(height * .92):, int(width * .041):int(width * .133), :3].astype(np.int16)
    modes = []
    for focused, shades, tolerance in (
        (True, ((175, 172, 221), (175, 172, 221)), 26),
        (False, ((67, 67, 89), (65, 65, 87)), 8),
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
                        modes.append(focused)
                        break
    return modes[0] if modes and all(mode == modes[0] for mode in modes) else None
