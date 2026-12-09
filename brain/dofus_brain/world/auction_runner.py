"""Auction state helpers used by the native seller and its acknowledgement tests."""
from __future__ import annotations

from typing import Any

from ..textnorm import norm

# Verified resource auction house observed on this map, not a global nearest
# auction-house lookup.
ASTRUB_RESOURCE_AUCTION_MAP = 191104004


def _grid_edge_consistency(grey: Any, left: int, top: int, pitch: int) -> bool:
    """Check that every proposed row and column has a real aligned edge."""
    import numpy as np
    height, width = grey.shape
    span_start, span_end = max(2, int(.09 * pitch)), int(.78 * pitch)
    strengths = []
    for col in range(5):
        expected = left + col * pitch
        values = []
        for x in range(max(0, expected - 3), min(width - 1, expected + 4)):
            segments = []
            for row in range(4):
                lo, hi = top + row * pitch + span_start, top + row * pitch + span_end
                if lo < 0 or hi > height or hi <= lo:
                    return False
                segments.append(float(np.abs(grey[lo:hi, x + 1] - grey[lo:hi, x]).mean()))
            values.append(sum(segments) / 4)
        if not values:
            return False
        strengths.append(max(values))
    for row in range(4):
        expected = top + row * pitch
        values = []
        for y in range(max(0, expected - 3), min(height - 1, expected + 4)):
            segments = []
            for col in range(5):
                lo, hi = left + col * pitch + span_start, left + col * pitch + span_end
                if lo < 0 or hi > width or hi <= lo:
                    return False
                segments.append(float(np.abs(grey[y + 1, lo:hi] - grey[y, lo:hi]).mean()))
            values.append(sum(segments) / 5)
        if not values:
            return False
        strengths.append(max(values))
    return min(strengths) >= 8 and min(strengths) >= max(strengths) * .22


def _opposite_border_score(grey: Any, left: int, top: int, pitch: int) -> float:
    """Measure whether a common slot width reaches the opposite edges on both axes."""
    import numpy as np
    height, width = grey.shape
    scores = []
    for axis, count in (("x", 5), ("y", 4)):
        candidates = []
        for span in range(max(1, int(.65 * pitch)), max(2, int(.99 * pitch))):
            values = []
            for index in range(count):
                edge = (left if axis == "x" else top) + index * pitch + span
                if axis == "x":
                    if edge < 0 or edge + 1 >= width or top < 0 or top + 4 * pitch > height:
                        break
                    values.append(float(np.abs(grey[top:top + 4 * pitch, edge + 1] - grey[top:top + 4 * pitch, edge]).mean()))
                else:
                    if edge < 0 or edge + 1 >= height or left < 0 or left + 5 * pitch > width:
                        break
                    values.append(float(np.abs(grey[edge + 1, left:left + 5 * pitch] - grey[edge, left:left + 5 * pitch]).mean()))
            if len(values) == count and min(values) >= 4:
                candidates.append(sum(values))
        if not candidates:
            return 0.0
        scores.append(max(candidates))
    return (scores[0] * scores[1]) ** .5


def sell_tab_center(lines: list[Any]) -> tuple[float, float]:
    """Find the unique Vente tab, with Achat present to identify this UI."""
    buys = [line for line in lines if norm(line.text) == "achat"]
    sells = [line for line in lines if norm(line.text) == "vente"]
    if len(buys) != 1 or len(sells) != 1:
        raise ValueError("could not identify the auction house's Vente tab in the configured OCR area")
    buy, sell = buys[0], sells[0]
    bx, by = (buy.box[0] + buy.box[2]) / 2, (buy.box[1] + buy.box[3]) / 2
    sx, sy = (sell.box[0] + sell.box[2]) / 2, (sell.box[1] + sell.box[3]) / 2
    if sx <= bx or abs(sy - by) > max(20, sell.box[3] - sell.box[1]):
        raise ValueError("auction tabs have an unexpected layout")
    return sx, sy


def seller_grid(lines: list[Any], width: int, height: int, image: Any, *, rows: int = 4) -> list[tuple[float, float]]:
    """Locate the visible inventory grid relative to the seller UI's live labels."""
    if not 1 <= rows <= 12:
        raise ValueError("requested auction grid row count is outside the supported visible range")
    headers = [line for line in lines if norm(line.text) == "inventaire"]
    filters = [line for line in lines if "filtrer les ventes possibles" in norm(line.text)]
    if len(headers) != 1 or len(filters) != 1:
        raise ValueError("auction inventory and sale filter are not both visible in the configured OCR area")
    header, label = headers[0], filters[0]
    h = float(label.box[3] - label.box[1])
    if h <= 0 or label.box[1] <= header.box[3] or abs(label.box[0] - header.box[0]) > 15 * h:
        raise ValueError("auction inventory labels have an unexpected layout")
    # Find the actual repeating slot borders. OCR supplies a search region,
    # not the slot size: font bounding boxes do not scale with inventory cells.
    import numpy as np
    pixels = np.asarray(image)
    if pixels.ndim != 3 or pixels.shape[:2] != (height, width):
        raise ValueError("auction screenshot dimensions do not match the window")
    grey = pixels[:, :, :3].astype(np.float32).mean(axis=2)
    label_x, label_bottom = float(label.box[0]), float(label.box[3])
    pitch_min, pitch_max = max(8, int(2.2 * h)), int(5 * h)
    xa, xb = max(0, int(label_x - 2 * h)), min(width - 1, int(label_x + 5.5 * pitch_max))
    ya, yb = max(0, int(label_bottom)), min(height - 1, int(label_bottom + 4.8 * pitch_max))
    if xb <= xa or yb <= ya:
        raise ValueError("auction inventory grid is not visible")
    xedges = np.abs(np.diff(grey[ya:yb, xa:xb], axis=1)).mean(axis=0)
    yedges = np.abs(np.diff(grey[ya:yb, xa:xb], axis=0)).mean(axis=1)
    xstarts = range(max(xa, int(label_x - 2 * h)), min(xb, int(label_x + h)) + 1)
    ystarts = range(max(ya, int(label_bottom + .8 * h)), min(yb, int(label_bottom + 2 * h)) + 1)
    candidates = []
    for pitch in range(pitch_min, pitch_max + 1):
        xs = [(sum(float(xedges[x + col * pitch - xa]) for col in range(5)), x)
              for x in xstarts if x + 4 * pitch - xa < len(xedges)]
        ys = [(sum(float(yedges[y + row * pitch - ya]) for row in range(4)), y)
              for y in ystarts if y + 3 * pitch - ya < len(yedges)]
        if xs and ys:
            xscore, x = max(xs)
            yscore, y = max(ys)
            # Both axes must form a grid. A strong vertical panel border or
            # icon pattern alone must not outweigh weak horizontal slot rows.
            candidates.append(((xscore * yscore) ** .5, pitch, x, y))
    if not candidates:
        raise ValueError("could not measure the auction inventory grid")
    score, step, left, top = max(candidates)
    competing = max((value for value, pitch, _, _ in candidates if abs(pitch - step) > 2), default=0)
    if score < 10:
        raise ValueError(f"auction slot boundaries are unclear (pitch {step}px, score {score:.1f}, "
                         f"competing score {competing:.1f}); no grid clicks were sent")
    if score < competing * 1.12:
        plausible = [candidate for candidate in candidates
                     if candidate[0] >= score / 1.12 and abs(candidate[1] - step) > 2]
        rivals = [(other_step, other_left, other_top) for _, other_step, other_left, other_top in plausible
                  if _grid_edge_consistency(grey, other_left, other_top, other_step)]
        border_score = _opposite_border_score(grey, left, top, step)
        rival_score = max((_opposite_border_score(grey, x, y, p) for p, x, y in rivals), default=0.0)
        if (not _grid_edge_consistency(grey, left, top, step)
                or (rivals and (border_score < 10 or border_score < rival_score * 1.25))):
            raise ValueError(f"auction slot boundaries are unclear (pitch {step}px, score {score:.1f}, "
                             f"competing score {competing:.1f}); no grid clicks were sent")
    # Slots have a gap between them; use the opposite borders rather than
    # treating half the pitch as half the clickable cell width.
    widths = range(max(1, int(.65 * step)), max(2, int(.99 * step)))
    xwidths = [(sum(float(xedges[left + col * step + span - xa]) for col in range(5)), span)
               for span in widths if left + 4 * step + span - xa < len(xedges)]
    ywidths = [(sum(float(yedges[top + row * step + span - ya]) for row in range(4)), span)
               for span in widths if top + 3 * step + span - ya < len(yedges)]
    if not xwidths or not ywidths:
        raise ValueError("auction inventory slot borders are not fully visible")
    cell_w, cell_h = max(xwidths)[1], max(ywidths)[1]
    # Validate every extra row against the actual image. Never extrapolate
    # coordinates past the inventory panel just because the window is tall.
    for row in range(4, rows):
        expected_top = top + row * step
        if expected_top + cell_h + 3 >= height:
            raise ValueError("not all resource rows fit visibly in the auction inventory")
        margin = max(3, row + 1)  # permit subpixel pitch rounding over rows
        edge_scores = []
        for edge_y in range(max(0, expected_top - margin), min(height - 1, expected_top + margin + 1)):
            column_scores = []
            for col in range(5):
                lo = max(0, int(left + col * step + cell_w * .1))
                hi = min(width, int(left + col * step + cell_w * .9))
                if hi > lo:
                    column_scores.append(float(np.abs(grey[edge_y + 1, lo:hi] - grey[edge_y, lo:hi]).mean()))
            if len(column_scores) == 5:
                edge_scores.append(sum(column_scores) / 5)
        if not edge_scores or max(edge_scores) < 4:
            raise ValueError(f"auction inventory row {row + 1} is not visibly bounded; no grid clicks were sent")
    points = [(left + col * step + cell_w / 2, top + row * step + cell_h / 2)
              for row in range(rows) for col in range(5)]
    if any(not (0 <= x < width and 0 <= y < height) for x, y in points):
        raise ValueError("auction inventory grid extends outside the game window")
    return points


def scan_path(points: list[tuple[float, float]], columns: int = 5) -> list[tuple[float, float]]:
    """Traverse adjacent grid cells in a serpentine path without row resets."""
    if columns <= 0:
        raise ValueError("auction grid must have a positive column count")
    result = []
    for start in range(0, len(points), columns):
        row = points[start:start + columns]
        result.extend(reversed(row) if (start // columns) % 2 else row)
    return result


def occupied_grid_prefix(points: list[tuple[float, float]], image: Any) -> int:
    """Count a contiguous prefix of visibly occupied inventory slots.

    Reject holes; icon identities must still be confirmed by fresh packets.
    """
    import numpy as np

    pixels = np.asarray(image)
    if pixels.ndim != 3 or len(points) < 2:
        raise ValueError("cannot inspect auction inventory slots")
    pitch = abs(points[1][0] - points[0][0])
    radius = max(2, int(pitch * .29))
    occupied = []
    for index, (x, y) in enumerate(points):
        x, y = int(round(x)), int(round(y))
        patch = pixels[max(0, y-radius):y+radius, max(0, x-radius):x+radius, :3]
        if patch.shape[:2] != (2 * radius, 2 * radius):
            raise ValueError("auction slot is not fully visible")
        variation = float(patch.astype(np.float32).std(axis=(0, 1)).mean())
        if 20 <= variation <= 25:
            # The last measured row can be clipped by the inventory footer.
            # Scan only preceding complete, occupied rows in that case; do
            # not assign a packet to a partially visible cell. Ambiguity in
            # any earlier row still invalidates the scan.
            last_row_start = ((len(points) - 1) // 5) * 5
            if (index >= last_row_start and last_row_start >= 5
                    and all(occupied[:last_row_start])):
                return last_row_start
            # Dark resource icons can have low contrast. Include them in
            # the scan; packet reconciliation must verify their identity
            # before any listing is submitted.
        occupied.append(variation > 20)
    first_empty = next((i for i, present in enumerate(occupied) if not present), len(occupied))
    if any(occupied[first_empty:]):
        raise ValueError("auction inventory contains gaps; cannot match clicks safely")
    return first_empty


def reconcile_price_scan(points: list[tuple[float, float]], requests: list[dict[str, Any]],
                         baseline: int, expected: set[int], *, allow_subset: bool = False) -> dict[int, tuple[float, float]] | None:
    """Bind ordered client price requests to the preceding burst of clicks.

    Return None while packets are incomplete. Never guess a location if a
    click generated no request, an item repeats, or extra input intervened.
    """
    recent = [int(row["gid"]) for row in requests if int(row.get("offset", -1)) > baseline and row.get("gid") is not None]
    if len(recent) < len(points):
        return None
    if (len(recent) != len(points) or len(set(recent)) != len(recent)
            or (not set(recent).issubset(expected) if allow_subset else set(recent) != expected)):
        raise ValueError("auction price requests did not uniquely match the clicked resource icons")
    return dict(zip(recent, points, strict=True))


def confirmed_listing(before: dict, after: dict, gid: int, lot: int, price: int) -> bool:
    """Require a newly observed matching listing; a count alone is insufficient."""
    old = {item.get("uid") for item in before.get("listings") or ()}
    return any(item.get("uid") not in old and item.get("uid") is not None
               and item.get("gid") == gid and item.get("quantity") == lot and item.get("price") == price
               for item in after.get("listings") or ())


def sale_confirmation_button(lines: list[Any], item_name: str, quantity: int, price: int) -> tuple[float, float] | None:
    """Find Valider only in a visibly matching in-game sale confirmation."""
    import re

    titles = [line for line in lines if "confirmer la mise en vente" in norm(line.text)]
    buttons = [line for line in lines if norm(line.text) == "valider"]
    if len(titles) != 1 or len(buttons) != 1 or not item_name:
        return None
    title, button = titles[0], buttons[0]
    tx0, ty0, tx1, ty1 = title.box
    bx0, by0, bx1, by1 = button.box
    if by0 <= ty1:
        return None
    relevant = [line for line in lines if ty1 <= (line.box[1] + line.box[3]) / 2 < by0]
    target = norm(item_name)
    names = [line for line in relevant if target in norm(line.text)]
    labels = [line for line in relevant if "prix total" in norm(line.text)]
    if len(names) != 1 or len(labels) != 1:
        return None
    name, label = names[0], labels[0]
    def numeric(text: str) -> list[int]:
        return [int(re.sub(r"\D", "", value)) for value in re.findall(r"\d(?:[\d\s\u00a0\u202f]*\d)?", text)]
    # Quantity is next to the item name; the total price is on the total
    # line, not the unit-price or tax line.
    def same_row(a: Any, b: Any) -> bool:
        return abs((a.box[1] + a.box[3]) / 2 - (b.box[1] + b.box[3]) / 2) <= max(12, (a.box[3] - a.box[1]))
    quantity_lines = [line for line in relevant if same_row(line, name) and line.box[0] >= name.box[0]]
    price_lines = [line for line in relevant if same_row(line, label) and line.box[0] >= label.box[0]]
    if not any(quantity in numeric(line.text) for line in quantity_lines):
        return None
    if not any(price in numeric(line.text) for line in price_lines):
        return None
    return ((bx0 + bx1) / 2, (by0 + by1) / 2)
