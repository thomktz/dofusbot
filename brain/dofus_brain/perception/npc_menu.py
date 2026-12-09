"""NPC context menu (opened by clicking an NPC): OCR a box around the click point and return
the menu entries with their window-point positions.

A menu is considered open when at least one line matches a known entry (talk, buy, sell,
exchange, ...), so random map text near the NPC is not mistaken for a menu.
"""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np
from PIL import Image

from ..ocr.backends import OcrBackend
from ..textnorm import norm

TALK_WORDS = ("parler", "discuter", "talk", "speak")
MENU_WORDS = TALK_WORDS + ("acheter", "vendre", "echanger", "buy", "sell", "trade", "exchange", "defier",
                           "challenge", "fermer", "close", "utiliser", "use", "boutique", "shop")


@dataclass
class MenuOption:
    text: str
    x: float      # window points
    y: float

    @property
    def is_talk(self) -> bool:
        n = norm(self.text)
        return any(n.startswith(w) or f" {w}" in n for w in TALK_WORDS)


class NpcMenuReader:
    """`box_pt` = (dx0, dy0, dx1, dy1) around the click point, in window points: the menu
    opens next to the cursor, usually to the right and below."""

    def __init__(self, ocr: OcrBackend, box_pt: tuple[float, float, float, float] = (-40, -40, 260, 220),
                 *, upscale: int = 1):
        self.ocr = ocr
        self.box = box_pt
        self.upscale = upscale

    def read(self, img: np.ndarray, scale: float, near: tuple[float, float], labels=()) -> list[MenuOption]:
        H, W = img.shape[:2]
        x0 = int(max(0, (near[0] + self.box[0]) * scale))
        y0 = int(max(0, (near[1] + self.box[1]) * scale))
        x1 = int(min(W, (near[0] + self.box[2]) * scale))
        y1 = int(min(H, (near[1] + self.box[3]) * scale))
        if x1 <= x0 or y1 <= y0:
            return []
        patch = img[y0:y1, x0:x1]
        if self.upscale > 1:
            patch = np.asarray(Image.fromarray(patch).resize(
                ((x1 - x0) * self.upscale, (y1 - y0) * self.upscale), Image.Resampling.LANCZOS))
        lines = self.ocr.recognize(patch)
        opts = []
        for ln in lines:
            bx0, by0, bx1, by1 = ln.box
            opts.append(MenuOption(ln.text.strip(), (x0 + (bx0 + bx1) / (2 * self.upscale)) / scale,
                                   (y0 + (by0 + by1) / (2 * self.upscale)) / scale))
        if not any(any(norm(o.text).startswith(w) for w in (*MENU_WORDS, *labels)) for o in opts):
            return []
        return [o for o in opts if o.text]

    __call__ = read


def named_npc_option(options: list[MenuOption], npc_name: str, labels: tuple[str, ...]) -> MenuOption | None:
    """Bind one exact menu row to the named NPC's live menu."""
    titles = [item for item in options if norm(item.text) == norm(npc_name)]
    if len(titles) != 1:
        return None
    title = titles[0]
    rows = [item for item in options if norm(item.text) in labels
            and 0 < item.y - title.y < 130 and abs(item.x - title.x) < 110]
    return rows[0] if len(rows) == 1 else None


def named_talk_option(options: list[MenuOption], npc_name: str) -> MenuOption | None:
    return named_npc_option(options, npc_name, TALK_WORDS)
