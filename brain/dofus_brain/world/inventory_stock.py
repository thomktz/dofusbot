"""Inventory quantities usable as recipe ingredients."""
from typing import Any


def ingredient_stock(inventory: dict[str, Any]) -> dict[int, int]:
    totals: dict[int, int] = {}
    for item in inventory.get("objects") or ():
        # 63 is the unequipped inventory slot in the game protocol. Older
        # stored/synthetic snapshots can lack position; retain their previous
        # behaviour, while never counting an explicitly equipped object.
        if item.get("position") not in (None, 63):
            continue
        gid, quantity = item.get("gid"), item.get("quantity")
        if isinstance(gid, int) and isinstance(quantity, int):
            totals[gid] = totals.get(gid, 0) + max(0, quantity)
    return totals


def refresh_requirements(requirements: list[dict[str, Any]], stock: dict[int, int]) -> bool:
    """Reconcile persisted gathering targets against a current bag snapshot."""
    changed = False
    for item in requirements:
        have = stock.get(int(item["item_id"]), 0)
        missing = max(0, int(item["target_quantity"]) - have)
        if item.get("have") != have or item.get("missing") != missing:
            item.update(have=have, missing=missing)
            changed = True
    return changed
