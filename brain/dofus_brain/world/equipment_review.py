"""Compare observed equipment rolls without inventing missing item effects."""
from __future__ import annotations

from typing import Any

# Positive characteristic actions in the game's item-effect protocol.
BENEFICIAL_ACTIONS = {111, 118, 119, 123, 125, 126}
TYPE_SLOT = {1: 0, 10: 3, 11: 5, 16: 6, 17: 7, 82: 15}
COMPANION_ITEM_TYPE = 169
COMPANION_SLOT = 28
NATIVE_EQUIP_SLOTS = frozenset({1, COMPANION_SLOT, *TYPE_SLOT.values()})


def _bonuses(item: dict[str, Any]) -> dict[int, int] | None:
    effects = item.get("effects")
    if not isinstance(effects, list) or not effects:
        return None
    result: dict[int, int] = {}
    for effect in effects:
        action, value = effect.get("action"), effect.get("value")
        if action not in BENEFICIAL_ACTIONS or not isinstance(value, int) or isinstance(value, bool) or value < 0:
            return None
        result[action] = result.get(action, 0) + value
    return result


def equipment_upgrades(inventory: dict[str, Any], character: dict[str, Any]) -> list[dict[str, Any]]:
    """Suggest strictly better rolls of an already-equipped item type.

    Effects or restrictions we cannot compare rule the item out. This does
    not send an equip action, and does not compare different item types.
    """
    if inventory.get("observed") is not True:
        return []
    objects = inventory.get("objects") or []
    equipped = [x for x in objects if isinstance(x.get("position"), int) and 0 <= x["position"] <= 16]
    suggestions = []
    for current in equipped:
        old = _bonuses(current)
        if old is None:
            continue
        for candidate in objects:
            if candidate.get("position") != 63 or candidate.get("uid") is None:
                continue
            same_item = candidate.get("gid") == current.get("gid")
            if not same_item:
                # Astra's equipment type mapping, restricted to unambiguous
                # slots and items without criteria or set effects.
                if (candidate.get("equipment_metadata_complete") is not True or current.get("equipment_metadata_complete") is not True
                        or TYPE_SLOT.get(candidate.get("type_id")) != current.get("position")
                        or candidate.get("criteria") not in (None, "")
                        or candidate.get("set_id") not in (None, -1, 0)
                        or current.get("set_id") not in (None, -1, 0)
                        or not isinstance(candidate.get("level"), int)
                        or not isinstance(character.get("level"), int)
                        or candidate["level"] > character["level"]):
                    continue
            new = _bonuses(candidate)
            if new is None or set(new) != set(old):
                continue
            if all(new[key] >= old[key] for key in old) and any(new[key] > old[key] for key in old):
                suggestions.append({"uid": candidate["uid"], "gid": candidate.get("gid"),
                                    "name": candidate.get("name"), "position": current["position"],
                                    "current_effects": old, "candidate_effects": new,
                                    "state": "recommendation", "reason": "Observed bonuses improve every comparable stat without a set or criterion tradeoff."})
    return suggestions
