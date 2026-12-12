"""Screen landmarks for the personal forgemagie workshop."""
import asyncio
import re

from ..textnorm import norm
from .bank import BankPane, bank_item_visible, bank_slot


def exact_label(lines, text):
    matches = [line for line in lines if norm(line.text).strip() == norm(text).strip()]
    if len(matches) == 1:
        x0, y0, x1, y1 = matches[0].box
        return (x0 + x1) / 2, (y0 + y1) / 2
    return None


def forge_skill_option(lines, name):
    """Require the magic-workshop menu heading and the installed skill label."""
    header = exact_label(lines, "Atelier Magique")
    target = exact_label(lines, name)
    if header is not None and target is not None and 0 < target[1] - header[1] < 180 and abs(target[0] - header[0]) < 160:
        return target
    return None


def forge_inventory(lines, station_name, previous_search=""):
    station = exact_label(lines, station_name)
    inventory = exact_label(lines, "Inventaire")
    if not station or not inventory or station[0] >= inventory[0] or abs(station[1] - inventory[1]) > 12:
        return None
    hx, hy = inventory
    candidates = []
    for line in lines:
        # Vision can transcribe the magnifying-glass icon as Q, O, or @.
        label = re.sub(r"^\S\s+", "", norm(line.text).strip())
        if label not in {"recherche", "search", norm(previous_search).strip()}:
            continue
        x0, y0, x1, y1 = line.box
        sx, sy = (x0 + x1) / 2, (y0 + y1) / 2
        if 12 < sy - hy < 85 and sx > (hx + station[0]) / 2 and abs(sx - hx) < 220:
            gap = sy - hy
            candidates.append(BankPane((sx, sy), (x0 + .6 * gap, sy + 2.25 * gap), 1.85 * gap))
    return candidates[0] if len(candidates) == 1 else None


async def select_forge_inventory_item(read, act, station, name, modifier, *, previous_search=""):
    frame, lines = await read()
    pane = forge_inventory(lines, station, previous_search)
    if pane is None:
        raise ValueError("the personal forgemagie inventory search is not uniquely visible")

    def point(target, kind):
        return {"kind": kind, "x": target[0] / frame.scale, "y": target[1] / frame.scale,
                "exact": True, "reason": "forgemagie inventory"}

    await act(point(pane.search, "click"))
    await act({"kind": "key", "key": "a", "modifiers": [modifier], "reason": "forgemagie inventory search"})
    await act({"kind": "type", "text": name, "reason": "forgemagie inventory search"})
    await asyncio.sleep(.35)
    frame, before = await read()
    for index in range(5):
        slot = bank_slot(pane, index)
        await act(point(slot, "move"))
        await asyncio.sleep(.65)
        frame, lines = await read()
        if bank_item_visible(lines, before, name, pane):
            await act({**point(slot, "click"), "double": True})
            return
        before = lines
    raise ValueError(f"the filtered inventory did not show a unique tooltip for {name}")


def forge_equipment_slot(lines, station_name):
    header = exact_label(lines, station_name)
    fuse = exact_label(lines, "Fusionner")
    if header is None:
        return None
    if fuse:
        gap = fuse[1] - header[1]
        if 30 < gap < 155:
            return fuse[0] - .90 * gap, fuse[1] - .47 * gap
    weights = [line for line in lines if norm(line.text).strip().startswith("reliquat")]
    if len(weights) == 1:
        x0, y0, x1, y1 = weights[0].box
        x, y = (x0 + x1) / 2, (y0 + y1) / 2
        shift = header[0] - x
        if 20 < shift < 160 and 12 < y - header[1] < 85:
            return header[0] + .14 * shift, y
    return None


def forge_rune_slots(lines, characteristic):
    """Derive the rune cells from the stat row and the aligned Pa/Ra headings."""
    pa, ra = exact_label(lines, "Pa"), exact_label(lines, "Ra")
    if not pa or not ra or not (10 <= ra[0] - pa[0] <= 90 and abs(ra[1] - pa[1]) <= 8):
        return ()
    rows = []
    for line in lines:
        x0, y0, x1, y1 = line.box
        x, y = (x0 + x1) / 2, (y0 + y1) / 2
        label = norm(line.text).strip()
        if re.search(rf"(?:^|\s)(?:\d+|o)\s+{re.escape(norm(characteristic))}$", label):
            if x < pa[0] and 0 < y - pa[1] < 16 * (ra[0] - pa[0]):
                rows.append(y)
    return tuple((x, rows[0]) for x in (2 * pa[0] - ra[0], pa[0], ra[0])) if len(rows) == 1 else ()
