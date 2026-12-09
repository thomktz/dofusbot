"""Window-normalized polygon shared by OCR and native mouse clicks."""
from __future__ import annotations

import math
from typing import Any

import numpy as np
from PIL import Image, ImageDraw


def polygon_points(value: Any) -> list[tuple[float, float]] | None:
    if not isinstance(value, list) or len(value) < 3:
        return None
    try:
        points = [(float(p[0]), float(p[1])) for p in value if isinstance(p, (list, tuple)) and len(p) == 2]
    except (ValueError, TypeError):
        return None
    if len(points) != len(value) or any(not math.isfinite(x) or not math.isfinite(y) or not (0 <= x <= 1 and 0 <= y <= 1) for x, y in points):
        return None
    area = abs(sum(x * points[(i+1) % len(points)][1] - points[(i+1) % len(points)][0] * y for i, (x, y) in enumerate(points))) / 2
    return points if area >= 0.001 else None


def contains(points: list[tuple[float, float]], x: float, y: float) -> bool:
    inside = False
    for i, (x1, y1) in enumerate(points):
        x2, y2 = points[(i + 1) % len(points)]
        cross = (x - x1) * (y2 - y1) - (y - y1) * (x2 - x1)
        if abs(cross) < 1e-9 and min(x1, x2) <= x <= max(x1, x2) and min(y1, y2) <= y <= max(y1, y2):
            return True
        if (y1 > y) != (y2 > y) and x < (x2 - x1) * (y - y1) / (y2 - y1) + x1:
            inside = not inside
    return inside


def mask_image(image: np.ndarray, points: list[tuple[float, float]]) -> np.ndarray:
    height, width = image.shape[:2]
    mask = Image.new("L", (width, height), 0)
    ImageDraw.Draw(mask).polygon([(round(x * (width - 1)), round(y * (height - 1))) for x, y in points], fill=255)
    out = image.copy()
    out[np.asarray(mask) == 0] = 0
    return out
