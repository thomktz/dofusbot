"""Verify exact single-item auction purchases from the native buy screen."""
from __future__ import annotations

import re
from math import ceil

from ..textnorm import norm

EQUIPMENT_AUCTION_MAP = 191106052
EQUIPMENT_AUCTION_BOARD = 515221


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


def search_result_point(lines, name: str) -> tuple[float, float]:
    heading = named_lines(lines, "Nom")
    if len(heading) != 1:
        raise ValueError("could not identify the auction search results")
    hx, hy = center(heading[0])
    h = heading[0].box[3] - heading[0].box[1]
    matches = []
    expected = norm(name)
    for line in lines:
        if line.box[0] < hx - 3 * h or center(line)[1] <= hy + h:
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
    if len(matches) != 1:
        raise ValueError(f"no unique auction search result for {name}")
    return center(matches[0])


def _price(text: str) -> int | None:
    match = re.fullmatch(r"\s*(\d{1,3}(?:[ .\u202f\u00a0]\d{3})+|\d+)\s*(?:[kK₭¤*#]+)?\s*", text)
    if match is None:
        return None
    value = int(re.sub(r"\D", "", match[1]))
    return value if value > 0 else None


def cheapest_listing_button(lines, name: str) -> tuple[float, float]:
    return cheapest_listing(lines, name)[0]


def cheapest_listing(lines, name: str, missing: int = 1, *, resource: bool = False) -> tuple[tuple[float, float], int]:
    lots = [line for line in lines if norm(line.text).strip(" -–▾▼") == "lot"]
    prices = named_lines(lines, "Prix")
    if len(lots) != 1 or len(prices) != 1:
        raise ValueError("could not identify the auction listing columns")
    lot_x, header_y = center(lots[0])
    price_x, _ = center(prices[0])
    if not any(center(line)[0] < price_x and center(line)[1] < header_y for line in named_lines(lines, name)):
        raise ValueError("auction listings are not verified for the requested item")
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
            rows.append((price * repeats, repeats * size - missing, y, x, size))
    if not rows:
        raise ValueError("no verified auction lot or asking price was visible")
    _, _, y, x, size = min(rows)
    return (x, y), size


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
    item = named_lines(modal, name)
    units = [line for line in modal if re.fullmatch(r"[x×]\s*[\d ]+", norm(line.text))
             and _price(re.sub(r"^[x×]\s*", "", norm(line.text))) == quantity]
    label = named_lines(modal, "Prix unitaire" if quantity == 1 else "Prix total")
    if len(item) != 1 or len(units) != 1 or len(label) != 1:
        raise ValueError("auction confirmation must show the exact item, quantity, and price label")
    ix, iy = center(item[0])
    ux, uy = center(units[0])
    px, py = center(label[0])
    amounts = [_price(line.text) for line in modal if center(line)[0] > px + span * .5
               and abs(center(line)[1] - py) <= h]
    amounts = [amount for amount in amounts if amount is not None]
    if ux <= ix or abs(uy - iy) > 2 * h or py <= iy or len(amounts) != 1:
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
