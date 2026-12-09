"""OCR landmarks for the two-pane bank UI and its quantity dialog."""
from __future__ import annotations

import re
from dataclasses import dataclass

from PIL import Image, ImageOps
import numpy as np

from ..textnorm import norm

_CONTROL_OCR_CONFUSABLES = str.maketrans("амкхі", "amkxi")


def _control_label(line):
    # Vision can switch alphabets within a single short word, including
    # recognizing MAX as MAК with a Cyrillic K. Keep this normalization
    # scoped to the fixed UI labels, not item names or numeric quantities.
    return norm(line.text).strip().translate(_CONTROL_OCR_CONFUSABLES)


def _center(line):
    x0, y0, x1, y1 = line.box
    return (x0 + x1) / 2, (y0 + y1) / 2


@dataclass(frozen=True)
class BankPane:
    search: tuple[float, float]
    slot: tuple[float, float]
    scale: float


def bank_panes(lines, search_text=None):
    bag = [line for line in lines if norm(line.text).strip() in {"inventaire", "inventory"}]
    bank = [line for line in lines if norm(line.text).strip() in {"banque", "coffre", "coffre de banque", "bank", "storage"}]
    if len(bag) != 1 or len(bank) != 1:
        raise ValueError("the bank and inventory headings must both be visible")
    headings = sorted((bank[0], bag[0]), key=lambda line: _center(line)[0])
    split = sum(_center(line)[0] for line in headings) / 2
    sorts = [line for line in lines if re.search(r"\b(aucun tri|no sort)\b", norm(line.text))]
    searches = [line for line in lines if re.fullmatch(r"(?:[a-z]\s+)?(?:recherche(?:r)?|search)\.*", norm(line.text).strip())
                or search_text and norm(line.text).strip() == norm(search_text)]
    panes = {}
    centers = {"bag": _center(bag[0]), "bank": _center(bank[0])}
    for header in (bag[0], bank[0]):
        hx, hy = _center(header)
        height = header.box[3] - header.box[1]
        side = "bag" if header is bag[0] else "bank"
        search_lines = [line for line in searches if (_center(line)[0] < split) == (hx < split)
                        and 1.3 * height <= _center(line)[1] - hy <= 3.2 * height
                        and abs(_center(line)[0] - hx) <= 11 * height]
        if height > 0 and len(search_lines) == 1:
            search = search_lines[0]
            sx, sy = _center(search)
            gap = sy - hy
            panes[side] = BankPane(search=(sx, sy), slot=(search.box[0] + gap * .22, sy + gap * 2.3), scale=gap * 1.85)
            continue
        candidates = [line for line in sorts if (_center(line)[0] < split) == (hx < split)
                      and 2 * height <= _center(line)[1] - hy <= 6 * height
                      and abs(_center(line)[0] - hx) <= 11 * height]
        if height <= 0 or len(candidates) != 1:
            continue
        sort = candidates[0]
        _, sy = _center(sort)
        # The search and first grid square are aligned with the sort control.
        # Keep the landmarks relative to the measured heading/filter positions.
        gap = sy - hy
        x = sort.box[0]
        panes[side] = BankPane(
            search=(x + gap * .55, hy + gap * .52),
            slot=(x + gap * .18, sy + gap * .79),
            scale=gap,
        )
    if len(panes) == 1:
        visible, = panes
        missing = "bank" if visible == "bag" else "bag"
        pane = panes[visible]
        vx, vy = centers[visible]
        mx, my = centers[missing]
        if abs(my - vy) <= pane.scale * .3 and abs(mx - vx) >= 3 * pane.scale:
            dx, dy = mx - vx, my - vy
            panes[missing] = BankPane((pane.search[0] + dx, pane.search[1] + dy),
                                      (pane.slot[0] + dx, pane.slot[1] + dy), pane.scale)
    if len(panes) != 2:
        raise ValueError("could not uniquely identify the bank's item filters")
    return panes


def bank_item_visible(lines, previous, name, pane):
    """Require a newly displayed exact tooltip outside the search field."""
    want = norm(name).strip()
    before = [line for line in previous if norm(line.text).strip() == want]
    for line in lines:
        if norm(line.text).strip() != want:
            continue
        x, y = _center(line)
        if abs(y - pane.search[1]) <= pane.scale * .30:
            continue
        # Dofus may pin the detailed tooltip to a corner far from the
        # hovered slot. The new exact label, outside the search row, is
        # the evidence that the hovered item matches.
        if all(abs(x - _center(old)[0]) > pane.scale * .3 or abs(y - _center(old)[1]) > pane.scale * .3 for old in before):
            return True
    return False


def bank_quantity_dialog(lines, pane):
    """Find a bounded numeric field and confirmation in the transfer popup."""
    prompts = [line for line in lines if "quantite" in norm(line.text) or "quantity" in norm(line.text)]
    buttons = [line for line in lines if norm(line.text).strip() in {"ok", "valider", "transferer", "confirm"}]
    found = []
    for prompt in prompts:
        px, py = _center(prompt)
        for button in buttons:
            bx, by = _center(button)
            if not (0 < by - py <= pane.scale * 4 and abs(bx - px) <= pane.scale * 4):
                continue
            for entry in lines:
                value = re.fullmatch(r"[0-9]+", entry.text.strip())
                ex, ey = _center(entry)
                if value and py < ey < by and abs(ex - px) <= pane.scale * 3:
                    found.append(((ex, ey), (bx, by), int(value.group())))
    return found[0] if len(found) == 1 else None


def compact_bank_quantity_controls(lines, pane):
    """Locate a numeric field between MIN and MAX in the compact transfer UI."""
    minimums = [line for line in lines if _control_label(line) == "min"]
    maximums = [line for line in lines if _control_label(line) in {"max", "mak"}]
    buttons = [line for line in lines if _control_label(line) in {"valider", "confirm"}]
    matches = []
    for low in minimums:
        lx, ly = _center(low)
        for high in maximums:
            hx, hy = _center(high)
            if not (pane.scale * .65 <= hx - lx <= pane.scale * 2.8 and abs(hy - ly) <= pane.scale * .22):
                continue
            for button in buttons:
                bx, by = _center(button)
                if not (0 < bx - hx <= pane.scale * 1.5 and abs(by - ly) <= pane.scale * .22):
                    continue
                x0, x1 = low.box[2], high.box[0]
                if x0 >= x1:
                    continue
                pad = (low.box[3] - low.box[1]) * .6
                region = (int(x0), int(low.box[1] - pad), int(x1), int(low.box[3] + pad))
                matches.append((((x0 + x1) / 2, ly), (bx, by), region))
    return matches[0] if len(matches) == 1 else None


def bank_quantity_image(image, region):
    """Prepare small transfer digits without magnifying the insertion caret."""
    x0, y0, x1, y1 = region
    gray = Image.fromarray(image[y0:y1, x0:x1]).convert("L")
    contrast = ImageOps.autocontrast(gray)
    return np.asarray(ImageOps.expand(contrast, border=10, fill=0).convert("RGB"))
