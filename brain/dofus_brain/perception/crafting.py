"""Locate workshop controls from visible text, never from fixed screen coordinates."""
from __future__ import annotations

import re
from difflib import SequenceMatcher

from ..textnorm import norm


def _is_search_text(text: str) -> bool:
    words = re.sub(r"[^\w]+", " ", norm(text)).strip().split()
    return any(word in {"rechercher", "recherche", "search"}
               or (len(word) >= 7 and SequenceMatcher(None, word, "rechercher").ratio() >= .75)
               for word in words)


def workshop_level_notification_visible(lines) -> bool:
    """Detect the transient profession-level notification covering recipes."""
    text = " ".join(norm(line.text) for line in lines)
    return ("niveau de metier" in text or
            ("votre metier" in text and "passe" in text and
             any(SequenceMatcher(None, word, "niveau").ratio() >= .8 for word in text.split())))


def locate_single_filtered_recipe(lines, label: str):
    """Locate a partially obscured result only when OCR confirms one result.

    A click only selects the recipe; ingredient packets must still match
    before the separate crafting action can execute.
    """
    column = _recipe_column(lines)
    if column is None:
        return None
    left, right, header_y, gap = column
    count = [line for line in lines if re.fullmatch(r"1\s+recettes?", norm(line.text).strip())]
    if len(count) != 1:
        return None
    def clean(value):
        return re.sub(r"[^\w]+", " ", norm(value)).strip()
    target = clean(label)
    candidates = []
    for line in lines:
        x0, y0, x1, y1 = line.box
        text = clean(line.text)
        x, y = (x0 + x1) / 2, (y0 + y1) / 2
        if (left <= x < right and y > header_y + gap * .30 and len(text) >= max(12, len(target) * .60)
                and target.endswith(text)):
            candidates.append((x0 + (x1 - x0) * .8, y))
    return candidates[0] if len(candidates) == 1 else None


def selected_workshop_recipe_is_visible(lines, label: str) -> bool:
    """Verify the selected product name in the central Artisan panel."""
    def centre(line):
        x0, y0, x1, y1 = line.box
        return (x0 + x1) / 2, (y0 + y1) / 2
    artisans = [line for line in lines if norm(line.text) in {"artisan", "crafter"}]
    inventories = [line for line in lines if norm(line.text) in {"inventaire", "inventory"}]
    recipes = [line for line in lines if norm(line.text) in {"recettes", "recipes"}]
    if len(artisans) != 1 or len(inventories) != 1 or len(recipes) != 1:
        return False
    ax, ay = centre(artisans[0]); ix, _ = centre(inventories[0]); rx, _ = centre(recipes[0])
    if not rx < ax < ix:
        return False
    def clean(text):
        return re.sub(r"[^\w]+", " ", norm(text)).strip()
    target = clean(label)
    panel = sorted((line for line in lines if (rx + ax) / 2 < centre(line)[0] < (ax + ix) / 2
                    and centre(line)[1] > ay), key=lambda line: (line.box[1], line.box[0]))
    matches = 0
    for index, first in enumerate(panel):
        text = clean(first.text)
        if not text:
            continue
        previous = first
        for line in panel[index + 1:]:
            if not target.startswith(text + " "):
                break
            x0, y0, _, y1 = line.box
            height = max(y1 - y0, previous.box[3] - previous.box[1])
            if not (-.15 * height <= y0 - previous.box[3] <= .65 * height
                    and abs(x0 - first.box[0]) <= .55 * height):
                break
            text = f"{text} {clean(line.text)}"
            previous = line
        matches += text == target
    return matches == 1


def _search_pair(lines, value: str = ""):
    """Find the two aligned Recipes/Inventory searches when headers are missed."""
    matches, values = [], []
    for line in lines:
        is_search = _is_search_text(line.text)
        is_value = bool(value and norm(value) and norm(value) in norm(line.text))
        if is_search:
            x0, y0, x1, y1 = line.box
            matches.append(((x0 + x1) / 2, (y0 + y1) / 2, max(1, y1 - y0)))
        elif is_value:
            x0, y0, x1, y1 = line.box
            values.append(((x0 + x1) / 2, (y0 + y1) / 2, max(1, y1 - y0)))
    if len(matches) == 1:
        # After filtering, the recipe name also appears in the results. Only
        # a value aligned with the Inventory search can be the input field.
        anchor = matches[0]
        matches.extend(item for item in values if item[0] < anchor[0]
                       and abs(item[1] - anchor[1]) <= max(item[2], anchor[2]) * 1.5)
    if len(matches) != 2:
        return None
    left, right = sorted(matches)
    height = max(left[2], right[2])
    if abs(left[1] - right[1]) > height * 1.5 or right[0] - left[0] < height * 6:
        return None
    return left, right


def _recipe_column(lines):
    def center(line):
        return ((line.box[0] + line.box[2]) / 2, (line.box[1] + line.box[3]) / 2)
    headers = [line for line in lines if norm(line.text) in {"recettes", "recipes"}]
    artisans = [line for line in lines if norm(line.text) in {"artisan", "crafter"}]
    if len(headers) != 1 or len(artisans) != 1:
        return None
    hx, hy = center(headers[0]); ax, _ = center(artisans[0])
    if ax <= hx:
        return None
    return hx - (ax - hx) * .65, (hx + ax) / 2, hy, ax - hx


def locate_recipe_search(lines, value: str = ""):
    """Find the search text field in Recipes, excluding Inventory's search."""
    column = _recipe_column(lines)
    if column is None:
        pair = _search_pair(lines, value)
        return (pair[0][0], pair[0][1]) if pair is not None else None
    left, right, header_y, gap = column
    matches = []
    for line in lines:
        x0, y0, x1, y1 = line.box
        x, y = (x0 + x1) / 2, (y0 + y1) / 2
        text = norm(line.text)
        if (left <= x < right and header_y < y < header_y + gap * .30
                and (_is_search_text(line.text) or (value and text == norm(value)))):
            matches.append((x, y))
    if len(matches) == 1:
        return matches[0]
    if matches:
        return None
    # A previous recipe may still be in the search field. Identify its text
    # by alignment with Inventory's search and the Recipes column, rather
    # than assuming it already contains the next recipe's name.
    inventory = [line for line in lines if _is_search_text(line.text)
                 and (line.box[0] + line.box[2]) / 2 > right]
    if len(inventory) != 1:
        return None
    anchor = inventory[0]
    ay = (anchor.box[1] + anchor.box[3]) / 2
    height = max(1, anchor.box[3] - anchor.box[1])
    candidates = []
    for line in lines:
        x0, y0, x1, y1 = line.box
        x, y = (x0 + x1) / 2, (y0 + y1) / 2
        if (left <= x < right and header_y < y < header_y + gap * .30
                and abs(y - ay) <= max(height, y1 - y0) * 1.5):
            candidates.append((x, y))
    return candidates[0] if len(candidates) == 1 else None


def locate_workshop_control(lines, label: str, *, recipe: bool = False, recipe_below_y: float | None = None):
    """Return the centre of one unambiguous OCR label in image pixels.

    Recipe names may also occur in the quest tracker.  Require the Recettes
    and Artisan column headings and only accept a label below the former in
    its column.  Other controls must be unique across the visible screen.
    """
    def center(line):
        x0, y0, x1, y1 = line.box
        return ((x0 + x1) / 2, (y0 + y1) / 2)

    wanted = norm(label)
    matches = list(lines)
    if recipe:
        column = _recipe_column(lines)
        if column is None:
            pair = _search_pair(lines, label)
            if pair is None or recipe_below_y is None:
                return None
            search, inventory = pair
            left = search[0] - (inventory[0] - search[0]) * .15
            right = (search[0] + inventory[0]) / 2
            hy = search[1]
        else:
            left, right, hy, _gap = column
        lower_bound = max(hy, recipe_below_y if recipe_below_y is not None else hy)
        matches = [line for line in matches if left <= center(line)[0] < right and center(line)[1] > lower_bound]
    def cleaned(text):
        return re.sub(r"[^\w]+", " ", norm(text)).strip()

    target = cleaned(wanted)
    exact = [line for line in matches if cleaned(line.text) == target]
    if len(exact) == 1:
        return center(exact[0])
    if exact or not recipe or len(target) < 8:
        return None
    # Small OCR errors are common in the game's tiny recipe text. Restrict
    # fuzzy matching to the recipe column and reject competing candidates.
    scored = sorted(((SequenceMatcher(None, target, cleaned(line.text)).ratio(), i, line)
                     for i, line in enumerate(matches) if len(cleaned(line.text)) >= len(target) * .7),
                    key=lambda entry: entry[0], reverse=True)
    if scored and scored[0][0] >= .86 and (len(scored) == 1 or scored[0][0] - scored[1][0] >= .08):
        return center(scored[0][2])
    return None
