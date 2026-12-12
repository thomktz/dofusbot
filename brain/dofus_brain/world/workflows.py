"""Ordered, persistent work goals independent of the game's quest system."""
from __future__ import annotations

import copy
from typing import Any

from .inventory_stock import ingredient_stock


def _positive(value: Any, label: str) -> int:
    if type(value) is not int or value <= 0:
        raise ValueError(f"{label} must be a positive integer")
    return value


def make_workflow(title: str, steps: Any, *, bank_at_pods=None, use_bank_for_crafts=False) -> dict[str, Any]:
    if not isinstance(title, str) or not title.strip():
        raise ValueError("workflow title is required")
    if not isinstance(steps, list) or not steps or len(steps) > 100:
        raise ValueError("workflow needs between 1 and 100 ordered steps")
    if bank_at_pods is not None and not 1 <= _positive(bank_at_pods, "bank pods threshold") <= 100:
        raise ValueError("bank pods threshold cannot exceed 100")
    if type(use_bank_for_crafts) is not bool:
        raise ValueError("use_bank_for_crafts must be true or false")
    normalized = []
    for index, raw in enumerate(steps):
        if not isinstance(raw, dict):
            raise ValueError(f"step {index + 1} must be an object")
        kind = raw.get("type")
        if kind not in {"gather", "hunt", "craft", "bank", "withdraw", "mixed", "forgemage", "forgemage_train"}:
            raise ValueError(f"step {index + 1} has an unknown type")
        step = {"id": index + 1, "type": kind, "status": "pending"}
        if kind in {"gather", "bank", "withdraw"}:
            items = raw.get("items")
            if kind == "bank" and (raw.get("all_items") is True or raw.get("all_resources") is True):
                step["all_items" if raw.get("all_items") is True else "all_resources"] = True
                items = []
            if not isinstance(items, list) or (not items and not step.get("all_resources") and not step.get("all_items")):
                raise ValueError(f"step {index + 1} needs an items list")
            seen = set()
            step["items"] = []
            for item in items:
                if not isinstance(item, dict):
                    raise ValueError("each item must be an object")
                gid = _positive(item.get("item_id"), "item_id")
                if gid in seen:
                    raise ValueError("an item may occur only once in a step")
                seen.add(gid)
                step["items"].append({"item_id": gid, "quantity": _positive(item.get("quantity"), "quantity")})
        elif kind in {"hunt", "craft"}:
            step["item_id"] = _positive(raw.get("item_id"), "item_id")
            step["quantity"] = _positive(raw.get("quantity"), "quantity")
            if kind == "craft":
                step["crafted"] = 0
        elif kind == "forgemage":
            for key in ("item_id", "rune_id", "skill_id", "workshop_map_id"):
                step[key] = _positive(raw.get(key), key)
        elif kind == "forgemage_train":
            for key in ("skill_id", "workshop_map_id", "target_level"):
                step[key] = _positive(raw.get(key), key)
            if step["target_level"] > 200:
                raise ValueError("the maximum profession level is 200")
        elif kind == "mixed":
            if "resource_ids" in raw:
                ids = raw["resource_ids"]
                if not isinstance(ids, list):
                    raise ValueError("mixed farming resources must be a list of item IDs")
                step["resource_ids"] = sorted({_positive(gid, "resource ID") for gid in ids})
            if "prefer_fights" in raw:
                if type(raw["prefer_fights"]) is not bool:
                    raise ValueError("prefer_fights must be true or false")
                step["prefer_fights"] = raw["prefer_fights"]
            step["min_pack_size"] = _positive(raw.get("min_pack_size", 3), "min_pack_size")
            if step["min_pack_size"] > 8:
                raise ValueError("min_pack_size cannot exceed 8")
            step["pods_percent"] = _positive(raw.get("pods_percent", 100), "pods_percent")
            if step["pods_percent"] > 100:
                raise ValueError("pods_percent cannot exceed 100")
        for key in ("region", "monster"):
            value = raw.get(key)
            if value is not None:
                if not isinstance(value, str) or not value.strip():
                    raise ValueError(f"{key} must be a non-empty string")
                step[key] = value.strip()
        if kind == "mixed" and not step.get("region"):
            raise ValueError("mixed farming needs a region")
        normalized.append(step)
    return {"version": 1, "title": title.strip(), "steps": normalized, "current_index": 0,
            "bank_at_pods": bank_at_pods, "use_bank_for_crafts": use_bank_for_crafts}


def next_work_step(workflow: dict[str, Any], inventory: dict[str, Any]) -> dict[str, Any] | None:
    """Advance only from observed inventory or confirmed craft counts."""
    steps = workflow["steps"]
    while workflow["current_index"] < len(steps):
        step = steps[workflow["current_index"]]
        step["status"] = "doing"
        if step["type"] in {"gather", "hunt"}:
            if inventory.get("observed") is not True:
                step["progress"] = {"state": "waiting_inventory"}
                return step
            stock = ingredient_stock(inventory)
            targets = step["items"] if step["type"] == "gather" else [step]
            progress = [{"item_id": item["item_id"], "target_quantity": item["quantity"],
                         "have": stock.get(item["item_id"], 0),
                         "missing": max(0, item["quantity"] - stock.get(item["item_id"], 0))}
                        for item in targets]
            step["progress"] = {"state": "collecting", "items": progress}
            complete = all(not item["missing"] for item in progress)
        elif step["type"] == "craft":
            complete = int(step.get("crafted") or 0) >= step["quantity"]
            step["progress"] = {"crafted": int(step.get("crafted") or 0), "quantity": step["quantity"]}
            if step.get("xp"):
                step["progress"]["xp"] = dict(step["xp"])
        elif step["type"] == "forgemage":
            complete = bool(step.get("receipt"))
        elif step["type"] == "forgemage_train":
            complete = step.get("level", 0) >= step["target_level"]
        elif step["type"] == "mixed":
            used, maximum = inventory.get("weight"), inventory.get("weight_max")
            if not isinstance(used, (int, float)) or not isinstance(maximum, (int, float)) or maximum <= 0:
                step["progress"] = {"state": "waiting_pods"}
                return step
            percentage = 100 * used / maximum
            step["progress"] = {"state": "farming", "pods_percent": round(percentage, 1),
                                "target_percent": step["pods_percent"]}
            continuous = workflow.get("bank_at_pods") is not None and step is steps[-1]
            complete = not continuous and percentage >= step["pods_percent"]
        else:
            # Deposits must be confirmed by an actual bank transaction.
            step.setdefault("progress", {"state": "bank_pending"})
            complete = step["progress"]["state"] == "bank_complete"
        if not complete:
            return step
        step["status"] = "done"
        workflow["current_index"] += 1
    return None


def workflow_payload(workflow: dict[str, Any]) -> dict[str, Any]:
    return copy.deepcopy(workflow)
