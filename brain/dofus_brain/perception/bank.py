"""OCR landmarks for the two-pane bank UI and its quantity dialog."""
from __future__ import annotations

import re
from dataclasses import dataclass
from io import BytesIO

from PIL import Image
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
    search_empty: bool = False


def bank_slot(pane, index):
    row, col = divmod(index, 5)
    pitch = pane.scale * .86
    return pane.slot[0] + col * pitch, pane.slot[1] + row * pitch


def bank_category_tabs(image, pane):
    """Find the selected tab in the pane's category strip and the All button."""
    x = round(pane.slot[0] - .87 * pane.scale)
    top = pane.search[1] + .10 * pane.scale
    radius = round(.25 * pane.scale)
    height, width = image.shape[:2]
    ys = [round(top + index * .62 * pane.scale) for index in range(5)]
    if radius < 5 or not (radius <= x < width - radius and radius <= ys[0] <= ys[-1] < height - radius):
        return None
    selected = []
    for index, y in enumerate(ys):
        patch = image[y-radius:y+radius, x-radius:x+radius, :3].astype(np.int16)
        red, green, blue = patch.transpose(2, 0, 1)
        highlight = ((red > 55) & (green > 65) & (green - blue > 32) & (red - blue > 25)
                     & (green > .8 * red) & (green < 1.6 * red))
        if highlight.mean() >= .35:
            selected.append(index)
    return (selected[0] == 0, (x, ys[0])) if len(selected) == 1 else None


def bank_sprite_matches(image, pane, index, png):
    """Verify an installed RGBA icon at the proposed inventory slot."""
    center_x, center_y = bank_slot(pane, index)
    radius = round(pane.scale * .82)
    x, y = round(center_x), round(center_y)
    height, width = image.shape[:2]
    if radius < 20 or x < radius or y < radius or x + radius > width or y + radius > height:
        return False
    with Image.open(BytesIO(png)) as source:
        sprite = source.convert("RGBA")
    # Render the asset at screen resolution. At 1x in particular, the game's
    # antialiasing mixes sprite edges and thin strokes with the slot color.
    patch = image[y-radius:y+radius, x-radius:x+radius, :3]
    shift = round(pane.scale * .38)
    offsets = np.arange(-shift, shift + 1, 1 if shift < 25 else 2)
    dx, dy = np.meshgrid(offsets, offsets)
    background = np.array((46, 47, 63), dtype=np.float32)
    for scale in (1.10, 1.17, 1.04, .97, .90, 1.24):
        size = tuple(round(d * scale * pane.scale / 100) for d in sprite.size)
        if min(size) < 1 or max(size) // 2 + shift >= radius:
            continue
        pixels = np.asarray(sprite.resize(size, Image.Resampling.BILINEAR), dtype=np.float32)
        alpha = pixels[:, :, 3:] / 255
        blended = alpha * pixels[:, :, :3] + (1 - alpha) * background
        # Ignore near-background pixels so an empty or dark slot cannot
        # pass on transparent padding or low-contrast art alone.
        foreground = np.abs(blended - background).mean(axis=-1) > 36
        sy, sx = np.where((alpha[:, :, 0] >= .47) & foreground)
        if len(sx) < 42:
            continue
        sample = slice(None, None, max(1, len(sx) // 144))
        sx, sy = sx[sample], sy[sample]
        colors = blended[sy, sx].astype(np.int16)
        grid = patch[radius - size[1] // 2 + dy[..., None] + sy,
                     radius - size[0] // 2 + dx[..., None] + sx]
        difference = np.abs(grid.astype(np.int16) - colors).mean(axis=-1)
        if np.any(((difference <= 27).mean(axis=-1) >= .73) & (difference.mean(axis=-1) <= 23)):
            return True
    return False


def bank_selection(lines, pane):
    """Find the count and adjacent transfer menu control for one pane."""
    matches = []
    for line in lines:
        count = re.fullmatch(r"(?:selectionnes?|selected)\s*:?\s*(\d+)", norm(line.text).strip())
        x, y = _center(line)
        if count and 2.5 * pane.scale < x - pane.slot[0] < 4.3 * pane.scale and y > pane.slot[1]:
            matches.append((int(count[1]), (line.box[2] + .25 * pane.scale, y + .09 * pane.scale)))
    return matches[0] if len(matches) == 1 else None


def bank_footer_crop(image, pane):
    """Magnify the small selection label independently of the tooltip."""
    height, width = image.shape[:2]
    x, y = pane.slot
    scale = pane.scale
    x0, x1 = max(0, round(x + 2.0 * scale)), min(width, round(x + 4.6 * scale))
    y0, y1 = max(0, round(y + 6.25 * scale)), min(height, round(y + 8.05 * scale))
    if x0 >= x1 or y0 >= y1:
        return None
    crop = Image.fromarray(image[y0:y1, x0:x1]).resize((3 * (x1 - x0), 3 * (y1 - y0)))
    return np.asarray(crop), x0, y0


def bank_footer_point(pane):
    """Keep the inventory footer visible without hovering an item tooltip."""
    x, y = bank_slot(pane, 44)
    return x + .42 * pane.scale, y + .28 * pane.scale


def bank_transfer_selection(lines, arrow, pane):
    label = {"transferer la selection", "transfer selection", "transfer selected items"}
    matches = [(x, y) for line in lines if norm(line.text).strip() in label
               for x, y in [_center(line)]
               if abs(x - arrow[0]) < 4 * pane.scale and abs(y - arrow[1]) < 3 * pane.scale]
    return matches[0] if len(matches) == 1 else None


def bank_transfer_menu_crop(image, arrow, pane):
    """Magnify the menu which opens beside the transfer arrow."""
    height, width = image.shape[:2]
    x, y = arrow
    scale = pane.scale
    x0 = max(0, round(x - (.4 if x + 4.1 * scale < width else 4.1) * scale))
    x1 = min(width, round(x + 4.1 * scale))
    y0 = max(0, round(y - (.5 if y + 2.4 * scale < height else 3.1) * scale))
    y1 = min(height, round(y + 2.4 * scale))
    crop = Image.fromarray(image[y0:y1, x0:x1]).resize((2 * (x1 - x0), 2 * (y1 - y0)))
    return np.asarray(crop), x0, y0


def bank_panes(lines, search_text=None):
    bag = [line for line in lines if norm(line.text).strip() in {"inventaire", "inventory"}]
    bank = [line for line in lines if norm(line.text).strip() in {"banque", "coffre", "coffre de banque", "bank", "storage"}]
    if len(bag) != 1 or len(bank) != 1:
        raise ValueError("the bank and inventory headings must both be visible")
    headings = sorted((bank[0], bag[0]), key=lambda line: _center(line)[0])
    split = sum(_center(line)[0] for line in headings) / 2
    sorts = [line for line in lines if re.search(r"\b(aucun tri|no sort)\b", norm(line.text))]
    def search_label(line):
        label = norm(line.text).strip()
        if re.fullmatch(r"(?:\S\s+)?(?:recherche(?:r)?|search)\.*", label):
            return True
        if search_text is None:
            return False
        wanted = norm(search_text).strip()
        return label == wanted or re.sub(r"^\S\s+", "", label, count=1) == wanted

    searches = [line for line in lines if search_label(line)]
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
            panes[side] = BankPane(search=(sx, sy), slot=(search.box[0] + gap * .22, sy + gap * 2.3),
                                   scale=gap * 1.85, search_empty=search_text is None)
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

    def matches(rows):
        labels = [(line, norm(line.text).strip()) for line in rows
                  if abs(_center(line)[1] - pane.search[1]) > pane.scale * .30]
        for line, label in labels:
            if label == want:
                yield _center(line)
            elif label and want.startswith(label + " "):
                for following, continuation in labels:
                    gap = following.box[1] - line.box[3]
                    if (label + " " + continuation == want
                            and abs(following.box[0] - line.box[0]) <= pane.scale * .15
                            and 0 <= gap <= pane.scale * .18):
                        yield _center(line)

    before = list(matches(previous))
    for x, y in matches(lines):
        # Dofus may pin the detailed tooltip to a corner far from the
        # hovered slot. The new exact label, outside the search row, is
        # the evidence that the hovered item matches.
        if all(abs(x - old_x) > pane.scale * .3 or abs(y - old_y) > pane.scale * .3 for old_x, old_y in before):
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
    buttons = [line for line in lines if re.fullmatch(r"[vwm]alider|confirm", _control_label(line))]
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
