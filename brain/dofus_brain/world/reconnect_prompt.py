"""Recognize the explicit Dofus fight-rejoin confirmation."""
from __future__ import annotations

import unicodedata


def _normalized(value: str) -> str:
    return " ".join("".join(c for c in unicodedata.normalize("NFKD", value.casefold())
                            if not unicodedata.combining(c)).split())


def fight_rejoin_yes(lines):
    """Return the Oui button center only for an unambiguous rejoin dialog."""
    text = " ".join(_normalized(line.text) for line in lines)
    if "reprendre le combat" not in text or "deconnecte" not in text:
        return None
    buttons = [line for line in lines if _normalized(line.text).strip(" .!:") == "oui"]
    if len(buttons) != 1:
        return None
    x0, y0, x1, y1 = buttons[0].box
    if x1 <= x0 or y1 <= y0:
        return None
    return ((x0 + x1) / 2, (y0 + y1) / 2)
