"""Plan confirmed current quest recipes without spending the same stock twice."""
from __future__ import annotations

from collections import Counter
from typing import Any
from .inventory_stock import ingredient_stock


def recipe_ingredients(recipe: dict[str, Any]) -> dict[int, int]:
    needed: Counter[int] = Counter()
    for item in recipe["ingredients"]:
        needed[item["gid"]] += item["quantity"]
    return dict(needed)


def verify_craft_level(recipe, result):
    job_id = recipe.get("job_id")
    level = next((entry["level"] for entry in result.get("jobs") or ()
                  if entry.get("job_id") == job_id and type(entry.get("level")) is int), None)
    minimum = recipe.get("level")
    if level is not None and type(minimum) is int and level < minimum:
        raise ValueError(f"{recipe['name']} requires profession level {minimum} (observed level {level})")


def workflow_craft_job(step, recipe, result):
    """Build one craft at the current workshop from confirmed stock."""
    inventory = result.get("inventory") or {}
    needed = recipe_ingredients(recipe)
    stock = ingredient_stock(inventory)
    if inventory.get("observed") is not True or any(stock.get(gid, 0) < amount for gid, amount in needed.items()):
        raise ValueError("workflow recipe ingredients are not confirmed in inventory")
    verify_craft_level(recipe, result)
    return {"name": recipe["name"], "item_id": recipe["result_id"], "job_id": recipe.get("job_id"),
            "skill_id": recipe["skill_id"], "ingredients": [{"gid": gid, "quantity": amount} for gid, amount in needed.items()],
            "stage": "new", "workflow_step_id": step["id"]}


def closed_workflow_craft_confirmed(job, inventory):
    """Reconcile a submitted one-unit craft after a workshop disconnect."""
    snapshot = job.get("inventory_before")
    if job.get("stage") != "crafting" or not isinstance(snapshot, dict) or inventory.get("observed") is not True:
        return False
    ingredients = recipe_ingredients(job)
    if not ingredients:
        return False
    current = ingredient_stock(inventory)
    item = job["item_id"]
    return (current.get(item, 0) == snapshot.get(str(item), 0) + 1
            and all(current.get(gid, 0) == snapshot.get(str(gid), 0) - quantity
                    for gid, quantity in ingredients.items()))


def craft_objective_confirmed(waiting: dict[str, Any], quests: dict[str, Any], inventory: dict | None = None) -> bool:
    """Confirm a quest update or the inventory output of a delivery prerequisite."""
    item_id = waiting.get("delivery_item_id")
    before = waiting.get("inventory_before")
    if type(item_id) is int and isinstance(before, dict) and (inventory or {}).get("observed") is True:
        if ingredient_stock(inventory).get(item_id, 0) > before.get(str(item_id), 0):
            return True
    quest_id, objective_id = waiting.get("quest_id"), waiting.get("objective_id")
    if quest_id is None or objective_id is None:
        return False
    quest = next((item for item in quests.get("active") or () if item.get("quest_id") == quest_id), None)
    if quest is None:
        # A repeatable quest may appear both in the completed history and in
        # the active list. Only consult history when it is no longer active.
        return any(item.get("quest_id") == quest_id for item in quests.get("completed") or ()
                   if isinstance(item, dict))
    if waiting.get("step_id") is not None and quest.get("step_id") is not None and quest["step_id"] != waiting["step_id"]:
        return True
    for item in quest.get("objectives") or ():
        if item.get("objective_id") != objective_id:
            continue
        if item.get("reached") is True:
            return True
        current = (item.get("completion") or {}).get("current")
        if isinstance(current, int) and isinstance(waiting.get("progress_before"), int) and current > waiting["progress_before"]:
            return True
    return False


def plan_craft_queue(plan: dict[str, Any], inventory: dict[str, Any]) -> dict[str, Any]:
    if inventory.get("observed") is not True:
        return {"state": "waiting_inventory", "workshops": [], "requirements": []}
    stock = ingredient_stock(inventory)
    totals: dict[int, dict[str, Any]] = {}
    groups: dict[int, list[dict[str, Any]]] = {}
    seen: set[tuple[int, int, int]] = set()
    for quest in plan.get("active_quest_plans") or ():
        for objective in quest.get("objectives") or ():
            recipe = objective.get("craft") or {}
            if objective.get("reached") or recipe.get("quantity") == 0 or not recipe.get("inventory_observed") or not recipe.get("ingredients"):
                continue
            skill = recipe.get("skill_id")
            if not isinstance(skill, int) or not isinstance(recipe.get("result_id"), int):
                continue
            identity = (quest.get("quest_id"), quest.get("step_id"), objective.get("objective_id"))
            # Duplicate references to one quest objective are not extra work.
            # Only deduplicate fully identified objectives: unknown IDs could
            # instead represent separate recipes.
            if all(isinstance(value, int) for value in identity):
                if identity in seen:
                    continue
            ingredients = []
            for ingredient in recipe["ingredients"]:
                gid, needed = ingredient.get("gid"), ingredient.get("needed")
                if not isinstance(gid, int) or not isinstance(needed, int) or needed <= 0:
                    ingredients = []
                    break
                ingredients.append({"item_id": gid, "name": ingredient.get("name"),
                                    "icon_id": ingredient.get("icon_id"), "needed": needed})
            if not ingredients:
                continue
            if all(isinstance(value, int) for value in identity):
                seen.add(identity)
            row = {"quest_id": quest.get("quest_id"), "quest": quest.get("quest"),
                   "step_id": quest.get("step_id"), "objective_id": objective.get("objective_id"),
                   "protocol_observed": objective.get("protocol_observed"),
                   "map_id": objective.get("map_id"), "result_id": recipe["result_id"],
                   "name": recipe.get("name"), "icon_id": recipe.get("icon_id"),
                   "job_name": recipe.get("job_name"), "quantity": recipe.get("quantity") or 1,
                   "ingredients": ingredients}
            groups.setdefault(skill, []).append(row)
            for item in ingredients:
                total = totals.setdefault(item["item_id"], {"item_id": item["item_id"], "name": item["name"],
                                                            "icon_id": item["icon_id"], "needed": 0})
                if total["icon_id"] is None:
                    total["icon_id"] = item["icon_id"]
                total["needed"] += item["needed"]
    for item in totals.values():
        item["have"] = stock.get(item["item_id"], 0)
        item["missing"] = max(0, item["needed"] - item["have"])
    # Reserve the shared bag once across the entire planned batch. Current
    # objectives take precedence over future objectives, but the original
    # display order is retained. A recipe is only reserved in full: a partial
    # reservation must not strand another recipe that can actually be made.
    remaining = dict(stock)
    recipes = [row for rows in groups.values() for row in rows]
    for row in sorted(recipes, key=lambda value: value.get("protocol_observed") is False):
        required: dict[int, int] = {}
        for ingredient in row["ingredients"]:
            gid = ingredient["item_id"]
            required[gid] = required.get(gid, 0) + ingredient["needed"]
        ready = all(remaining.get(gid, 0) >= quantity for gid, quantity in required.items())
        row["batch_ready"] = ready
        if ready:
            for gid, quantity in required.items():
                remaining[gid] -= quantity
    return {"state": "planned", "workshops": [{"skill_id": skill, "recipes": recipes} for skill, recipes in groups.items()],
            "requirements": list(totals.values())}
