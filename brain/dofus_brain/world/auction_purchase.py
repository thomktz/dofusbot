"""Verify exact single-item auction purchases from the native buy screen."""
from __future__ import annotations

import re
from math import ceil

from ..textnorm import norm

EQUIPMENT_AUCTION_MAP = 191106052
EQUIPMENT_AUCTION_BOARD = 515221

# Astrub boards are distinct interactive types despite sharing skill 355.
# map_id, instance_id, interactive_type
ASTRUB_AUCTION_BOARDS = {
    0: (EQUIPMENT_AUCTION_MAP, EQUIPMENT_AUCTION_BOARD, 314),
    1: (191102976, 515219, 315),
    2: (191104004, 515220, 313),
}

OTOMAI_AUCTION_BOARDS = {
    1: (154641, 515297, 315),
    2: (155155, 515298, 313),
}
BONTA_AUCTION_BOARDS = {
    0: (212600837, 522691, 314),
    1: (212600839, None, 315),
    2: (212601350, 522694, 313),
}

# Some item types trade in a specialty market despite their catalog category.
# Carburant d'enclos belongs to the creature market in Village des Éleveurs.
SPECIALTY_AUCTION_BOARDS = {
    326: (73532928, None, 319),
}


def quest_auction_board(item: dict, delivery_area: str | None) -> tuple[int, int | None, int] | None:
    if (board := SPECIALTY_AUCTION_BOARDS.get(item.get("type_id"))) is not None:
        return board
    category = item.get("category_id")
    if "otomai" in norm(delivery_area or "") and category in OTOMAI_AUCTION_BOARDS:
        return OTOMAI_AUCTION_BOARDS[category]
    if (item.get("level") or 0) > 60:
        return BONTA_AUCTION_BOARDS.get(category)
    return ASTRUB_AUCTION_BOARDS.get(category)




def center(line) -> tuple[float, float]:
    x1, y1, x2, y2 = line.box
    return (x1 + x2) / 2, (y1 + y2) / 2


def named_lines(lines, label: str) -> list:
    return [line for line in lines if norm(line.text) == norm(label)]


def auction_search_point(lines) -> tuple[float, float]:
    tabs, levels = named_lines(lines, "Achat"), named_lines(lines, "Niveaux")
    if len(tabs) != 1 or len(levels) != 1:
        raise ValueError("could not identify the equipment auction search")
    x, y = center(levels[0])
    h = levels[0].box[3] - levels[0].box[1]
    tab_x, tab_y = center(tabs[0])
    search_y = y - 2.8 * h
    if not (x < tab_x and tab_y < search_y < y):
        raise ValueError("equipment auction search has an unexpected layout")
    return x, search_y


def search_result_point(lines, name: str, *, level: int | None = None) -> tuple[float, float]:
    heading = named_lines(lines, "Nom")
    if len(heading) != 1:
        raise ValueError("could not identify the auction search results")
    hx, hy = center(heading[0])
    h = heading[0].box[3] - heading[0].box[1]
    level_headers = [line for line in named_lines(lines, "Niveau")
                     if center(line)[0] > hx and abs(center(line)[1] - hy) <= h]
    level_x = center(level_headers[0])[0] if len(level_headers) == 1 else None
    matches = []
    expected = norm(name)
    for line in lines:
        if (line.box[0] < hx - 3 * h or center(line)[1] <= hy + h
                or (level_x is not None and line.box[0] >= level_x - h)):
            continue
        text = norm(line.text)
        if text == expected:
            matches.append(line)
            continue
        # Only the search row can be truncated. The final confirmation
        # must independently show the complete item name and quantity.
        truncated = re.fullmatch(r"(.{8,}?)(?:\.{2,}|…)", text)
        if truncated and expected.startswith(truncated[1].rstrip()):
            matches.append(line)
    if type(level) is int and level_x is not None:
        observed_levels = [(center(line)[1], value) for line in lines
                           if abs(center(line)[0] - level_x) <= 2 * h and (value := _price(line.text)) is not None]
        matched_level = []
        unreadable_level = []
        for line in matches:
            row_levels = {value for row_y, value in observed_levels if abs(center(line)[1] - row_y) <= 1.5 * h}
            if row_levels == {level}:
                matched_level.append(line)
            elif not row_levels:
                unreadable_level.append(line)
        matches = matched_level or (unreadable_level if len(matches) == 1 else [])
    if len(matches) != 1:
        raise ValueError(f"no unique auction search result for {name}")
    return center(matches[0])


def auction_search_scroll_point(lines) -> tuple[float, float]:
    """Locate the scrollable result list between its name and price columns."""
    names, prices = named_lines(lines, "Nom"), named_lines(lines, "Prix moyen")
    if len(names) != 1 or len(prices) != 1:
        raise ValueError("could not identify the scrollable auction results")
    nx, ny = center(names[0])
    px, py = center(prices[0])
    height = names[0].box[3] - names[0].box[1]
    if px <= nx or abs(ny - py) > height:
        raise ValueError("auction search headers are not aligned")
    return (nx + px) / 2, ny + 4 * height

def _price(text: str) -> int | None:
    match = re.fullmatch(r"\s*(\d{1,3}(?:[ .\u202f\u00a0]\d{3})+|\d+)\s*(?:[kK₭¤*#]+)?\s*", text)
    if match is None:
        return None
    value = int(re.sub(r"\D", "", match[1]))
    return value if value > 0 else None


def cheapest_listing_button(lines, name: str) -> tuple[float, float]:
    return cheapest_listing(lines, name)[0]


def cheapest_listing(lines, name: str, missing: int = 1, *, resource: bool = False) -> tuple[tuple[float, float], int]:
    point, quantity, _price = cheapest_listing_quote(lines, name, missing, resource=resource)
    return point, quantity


class UnverifiedListingTitle(ValueError):
    """The listing columns were identified, but the item title was unreadable."""


def listing_title_bounds(lines, width: int, height: int) -> tuple[int, int, int, int]:
    lots = [line for line in lines if norm(line.text).strip(" -–▾▼") == "lot"]
    prices = named_lines(lines, "Prix")
    if len(lots) != 1 or len(prices) != 1:
        raise ValueError("could not identify the auction listing columns")
    lot_x, header_y = center(lots[0])
    price_x, price_y = center(prices[0])
    h = max(1, lots[0].box[3] - lots[0].box[1])
    levels = [line for line in lines if re.match(r"^niv\.?\s*\d", norm(line.text))
              and abs(line.box[0] - lot_x) <= 3 * h
              and 2 * h < header_y - center(line)[1] < 9 * h]
    if len(levels) != 1 or price_x <= lot_x or abs(price_y - header_y) > h:
        raise ValueError("could not isolate the auction listing title")
    x, y = levels[0].box[:2]
    return max(0, x - h), max(0, y - 3 * h), min(width, round(price_x + 2 * (price_x - lot_x))), min(height, y)


def cheapest_listing_quote(lines, name: str, missing: int = 1, *,
                           resource: bool = False, title_lines=None,
                           confirmed_item: bool = False) -> tuple[tuple[float, float], int, int]:
    lots = [line for line in lines if norm(line.text).strip(" -–▾▼") == "lot"]
    prices = named_lines(lines, "Prix")
    if len(lots) != 1 or len(prices) != 1:
        raise ValueError("could not identify the auction listing columns")
    lot_x, header_y = center(lots[0])
    price_x, _ = center(prices[0])
    header_height = lots[0].box[3] - lots[0].box[1]
    titles = (named_lines(title_lines, name) if title_lines is not None else
              [line for line in named_lines(lines, name) if abs(line.box[0] - lot_x) <= 3 * header_height
               and 0 < header_y - center(line)[1] < 12 * header_height])
    if not titles and title_lines is not None and confirmed_item:
        expected = norm(name)
        titles = [line for line in title_lines
                  if (match := re.fullmatch(r"(.{8,}?)(?:\.{2,}|…)", norm(line.text)))
                  and expected.startswith(match[1].rstrip())]
    if len(titles) != 1:
        raise UnverifiedListingTitle("auction listings are not verified for the requested item")
    rows = []
    for button in named_lines(lines, "Acheter"):
        x, y = center(button)
        if x <= price_x or y <= header_y:
            continue
        h = button.box[3] - button.box[1]
        aligned = [line for line in lines if abs(center(line)[1] - y) <= h]
        sizes = [_price(line.text) for line in aligned if abs(center(line)[0] - lot_x) <= 3 * h]
        sizes = [size for size in sizes if size in ({1, 10, 100, 1000} if resource else {1})]
        if len(sizes) != 1:
            continue
        amounts = [_price(line.text) for line in aligned if lot_x + 3 * h < center(line)[0] < x - 2 * h]
        amounts = [amount for amount in amounts if amount is not None]
        if len(amounts) == 1:
            size, price = sizes[0], amounts[0]
            repeats = ceil(missing / size)
            rows.append((price * repeats, repeats * size - missing, y, x, size, price))
    if not rows:
        raise ValueError("no verified auction lot or asking price was visible")
    _, _, y, x, size, price = min(rows)
    return (x, y), size, price



def purchase_confirmation_bounds(lines, width: int, height: int) -> tuple[int, int, int, int]:
    """Crop the verification modal from its uniquely identified action buttons."""
    confirm, cancel = named_lines(lines, "Confirmer"), named_lines(lines, "Annuler")
    if len(confirm) != 1 or len(cancel) != 1:
        raise ValueError("could not identify the auction purchase confirmation")
    cx, cy = center(confirm[0])
    lx, ly = center(cancel[0])
    span = cx - lx
    if span <= 0 or abs(ly - cy) > confirm[0].box[3] - confirm[0].box[1]:
        raise ValueError("auction confirmation buttons have an unexpected layout")
    return (max(0, round(lx - .63 * span)), max(0, round(cy - .96 * span)),
            min(width, round(cx + .63 * span)), min(height, round(cy + .16 * span)))


def purchase_confirmation(lines, name: str, quantity: int = 1) -> tuple[int, tuple[float, float]]:
    confirm, cancel = named_lines(lines, "Confirmer"), named_lines(lines, "Annuler")
    if len(confirm) != 1 or len(cancel) != 1:
        raise ValueError("could not identify the auction purchase confirmation")
    cx, cy = center(confirm[0])
    lx, ly = center(cancel[0])
    h = confirm[0].box[3] - confirm[0].box[1]
    span = cx - lx
    if span <= 0 or abs(ly - cy) > h:
        raise ValueError("auction confirmation buttons have an unexpected layout")
    modal = [line for line in lines if lx - span * .65 <= center(line)[0] <= cx + span * .65
             and cy - span * 1.4 < center(line)[1] < cy - h]
    units = [line for line in modal if re.fullmatch(r"[x×]\s*[\d ]+", norm(line.text))
             and _price(re.sub(r"^[x×]\s*", "", norm(line.text))) == quantity]
    label = named_lines(modal, "Prix unitaire" if quantity == 1 else "Prix total")
    if len(units) != 1 or len(label) != 1:
        raise ValueError("auction confirmation must show the exact item, quantity, and price label")
    ux, uy = center(units[0])
    px, py = center(label[0])
    # Long names wrap to multiple rows in the modal's item header. Only
    # combine adjacent, left-aligned text beside the count and above prices.
    name_rows = sorted(
        (line for line in modal if line.box[2] < ux and abs(center(line)[1] - uy) <= 3 * h
         and center(line)[1] < py),
        key=lambda line: (center(line)[1], line.box[0]),
    )
    names = []
    for start, first in enumerate(name_rows):
        parts = [first]
        for line in name_rows[start + 1:start + 3]:
            if norm(" ".join(part.text for part in parts)) == norm(name):
                break
            gap = center(line)[1] - center(parts[-1])[1]
            if not 0 < gap <= 2 * h or abs(line.box[0] - first.box[0]) > h:
                break
            parts.append(line)
        if norm(" ".join(part.text for part in parts)) == norm(name):
            names.append((sum(center(part)[1] for part in parts) / len(parts)))
    if len(names) != 1:
        raise ValueError("auction confirmation must show the exact item, quantity, and price label")
    amounts = [_price(line.text) for line in modal if center(line)[0] > px + span * .5
               and abs(center(line)[1] - py) <= h]
    amounts = [amount for amount in amounts if amount is not None]
    if abs(uy - names[0]) > 2 * h or len(amounts) != 1:
        raise ValueError("could not verify the exact auction purchase total")
    return amounts[0], (cx, cy)


def visible_wallet(lines, width: int, height: int) -> int:
    headers = named_lines(lines, "Inventaire")
    if len(headers) != 1:
        raise ValueError("the auction inventory balance is not visible")
    hx, hy = center(headers[0])
    amounts = [_price(line.text) for line in lines if hx < center(line)[0] < width * .98
               and hy + (height - hy) * .55 < center(line)[1] < height * .9
               and re.search(r"[kK₭¤*]\s*$", line.text)]
    amounts = [amount for amount in amounts if amount is not None]
    if len(amounts) != 1:
        raise ValueError("could not uniquely read the current kamas balance in the auction inventory")
    return amounts[0]


def within_purchase_budget(price: int, capital: int, balance: int, committed: int) -> bool:
    return price > 0 and committed >= 0 and 10 * (committed + price) < capital and 10 * price < balance
