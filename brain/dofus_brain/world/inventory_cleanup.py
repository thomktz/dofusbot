"""Per-character, explicitly selected inventory cleanup preferences."""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from ..textnorm import norm


def inventory_search_anchor(lines: list[Any]) -> tuple[float, float, float] | None:
    """Anchor a search or sort control to its inventory title."""
    headers = [line for line in lines
               if re.fullmatch(r"(?:inventaire|inventory)(?: [\w])?", norm(line.text))]
    if not headers:
        return None

    def control(pattern: str) -> list:
        return [line for line in lines
                if re.fullmatch(pattern, norm(line.text))
                and line.box[1] < line.box[3]
                and any(
                    (title.box[0] + title.box[2]) / 2 <= line.box[0]
                    <= title.box[2] + 12 * (title.box[3] - title.box[1])
                    and title.box[3] < line.box[1]
                    <= title.box[3] + 6 * (title.box[3] - title.box[1])
                    for title in headers)]

    # Vision sometimes reads an icon as an extra glyph before a UI label.
    searches = control(r"(?:\S\s+)?(?:recherche|search)")
    if len(searches) == 1:
        line = searches[0]
        return float(line.box[0]), (line.box[1] + line.box[3]) / 2, float(line.box[3] - line.box[1])
    # A previous attempt may have left the item name in the search field,
    # replacing its placeholder. The adjacent sort label has the same left
    # edge and remains visible in the captured inventory interface.
    sorts = control(r"(?:\S{1,2}\s+)?(?:aucun tri|no sort)")
    if not searches and len(sorts) == 1:
        line = sorts[0]
        height = (line.box[3] - line.box[1]) * 22 / 17
        return float(line.box[0]), (line.box[1] + line.box[3]) / 2 - 1.9 * height, height
    return None


def inventory_hover_matches(lines: list[Any], name: str, search_x: float, search_y: float, height: float) -> bool:
    """Require the exact item name in a tooltip, outside the search field."""
    wanted = norm(name)
    # The tooltip can start alongside the search field and wrap to the same
    # vertical level; its horizontal separation distinguishes it from search.
    candidates = [line for line in lines if line.box[0] > search_x + 10 * height]
    if any(norm(line.text) == wanted for line in candidates):
        return True
    # Long item names can wrap in the tooltip. Join only adjacent,
    # left-aligned OCR lines and still require the full exact item name.
    for first in candidates:
        for second in candidates:
            gap = second.box[1] - first.box[3]
            line_height = max(first.box[3] - first.box[1], second.box[3] - second.box[1])
            if (0 <= gap <= line_height * 1.5 and abs(first.box[0] - second.box[0]) <= line_height
                    and norm(first.text + " " + second.text) == wanted):
                return True
    return False


def unique_text_center(lines: list[Any], text: str) -> tuple[float, float] | None:
    matches = [line for line in lines if norm(line.text) == norm(text)]
    if len(matches) != 1:
        return None
    x0, y0, x1, y1 = matches[0].box
    return ((x0 + x1) / 2, (y0 + y1) / 2)


class CleanupItemVerificationError(ValueError):
    """An item could not be verified before opening its delete menu."""


class InventoryActionNotSent(ValueError):
    """Inventory UI verification failed before the actual item action."""


def locate_delete_menu(lines: list[Any], item_point: tuple[float, float], text_height: float) -> tuple[float, float] | None:
    """Locate a unique delete command near the opened item context menu.

    The short command can be displayed with or without "l'objet". Limit
    matching to that command and the area around the clicked item, so an
    unrelated quest or modal heading cannot be used as a menu action.
    """
    matches = []
    for line in lines:
        label = norm(line.text)
        label = re.sub(r"^[^a-z0-9]+", "", label).strip()
        # Vision can render the trash-can icon as a single leading letter,
        # and it often drops the apostrophe in "l'objet".
        if not re.fullmatch(r"(?:[a-z0-9]\s+)?detruire(?:\s+(?:(?:[lf][' ]?)?objet|(?:les|ces) objets(?: selectionnes)?))?[.!]?", label):
            continue
        x0, y0, x1, y1 = line.box
        x, y = (x0 + x1) / 2, (y0 + y1) / 2
        if abs(x - item_point[0]) <= 20 * text_height and abs(y - item_point[1]) <= 34 * text_height:
            matches.append((x, y))
    return matches[0] if len(matches) == 1 else None


def locate_destroy_confirmation(lines: list[Any], item_name: str, quantity: int) -> tuple[float, float] | None:
    """Find the destructive confirmation only when its item and count match.

    The text and button are OCR observations from the actual inventory modal,
    not inferred from inventory coordinates. No click is performed here.
    """
    if not item_name or quantity < 1:
        return None
    expected = re.compile(r"\b" + str(int(quantity)) + r"\s+" + re.escape(norm(item_name)) + r"\b")
    prompts = [line for line in lines if "detruire" in norm(line.text) and expected.search(norm(line.text))]
    buttons = [line for line in lines if norm(line.text) == "detruire"]
    if len(prompts) != 1 or len(buttons) != 1:
        return None
    prompt, button = prompts[0], buttons[0]
    x0, y0, x1, y1 = button.box
    if y0 <= prompt.box[3]:
        return None
    return ((x0 + x1) / 2, (y0 + y1) / 2)


class CleanupPreferences:
    def __init__(self, path: Path):
        self.path = path
        try:
            self.data = json.loads(path.read_text())
        except (OSError, ValueError):
            self.data = {}

    def _character(self, ident: int) -> dict[str, Any]:
        return self.data.setdefault(str(int(ident)), {"items": {}, "selected": [], "enabled": False})

    def _save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.data, ensure_ascii=False, indent=2))
        tmp.replace(self.path)

    def observe(self, ident: int, objects: list[dict[str, Any]]) -> None:
        entry = self._character(ident); items = entry["items"]; changed = False
        for obj in objects:
            gid = obj.get("gid")
            if gid is None:
                continue
            key = str(int(gid))
            previous = items.get(key, {})
            new = {"gid": int(gid), "name": obj.get("name") or previous.get("name"),
                   "icon_id": obj.get("icon_id") if obj.get("icon_id") is not None else previous.get("icon_id")}
            if new != previous:
                items[key] = new; changed = True
        if changed:
            self._save()

    def set(self, ident: int, selected: list[int], enabled: bool, interval_minutes: int = 30) -> None:
        entry = self._character(ident)
        values = sorted({int(gid) for gid in selected})
        if any(str(gid) not in entry["items"] for gid in values):
            raise ValueError("select only items observed in this character's inventory")
        if isinstance(interval_minutes, bool) or not 1 <= int(interval_minutes) <= 1440:
            raise ValueError("cleanup interval must be between 1 and 1440 minutes")
        entry["selected"], entry["enabled"] = values, bool(enabled)
        entry["interval_minutes"] = int(interval_minutes)
        self._save()

    def payload(self, ident: int | None, objects: list[dict[str, Any]]) -> dict[str, Any]:
        if ident is None:
            return {"character_id": None, "enabled": False, "selected": [], "items": [], "interval_minutes": 30}
        entry = self._character(ident)
        counts: dict[int, int] = {}
        for obj in objects:
            if obj.get("gid") is not None and obj.get("quantity") is not None:
                gid = int(obj["gid"]); counts[gid] = counts.get(gid, 0) + int(obj["quantity"])
        items = [{**item, "quantity": counts.get(int(item["gid"]), 0)} for item in entry["items"].values()]
        return {"character_id": ident, "enabled": entry["enabled"], "selected": entry["selected"],
                "interval_minutes": entry.get("interval_minutes", 30),
                "items": sorted(items, key=lambda item: (str(item.get("name") or "").casefold(), item["gid"]))}
