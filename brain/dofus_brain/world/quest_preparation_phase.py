"""Plan preparation for a live quest recipe."""
from __future__ import annotations

import re
from typing import Any

from ..textnorm import norm
from .offline_planning import quest_crafting_requirements
from .craft_queue import recipe_ingredients
from .inventory_stock import ingredient_stock


def ingredient_source_passages(sections, names):
    """Keep resource evidence and coordinates within one walkthrough instruction."""
    resources = [norm(name) for name in names if name]
    for section in sections:
        for passage in re.split(r"(?<=[.!?;])\s+|\n+", section):
            text = norm(passage)
            if (any(re.search(r"(?<!\w)" + re.escape(name) + r"(?!\w)", text) for name in resources)
                    and re.search(r"achet|vend|recolt|cueill|drop|obt[ie]|buy|sell|gather|purchase", text)):
                yield passage


def recipe_market_requirements(phase, result, sections, recipe_info, item_info):
    """Use a guide's location-independent purchase only for a known skill gate."""
    levels = {job["job_id"]: job["level"] for job in result.get("jobs") or ()
              if type(job.get("job_id")) is int and type(job.get("level")) is int}
    requirements = []
    for item in phase["requirements"]:
        gid = item["item_id"]
        if not item["missing"] or item_info(gid).get("category_id") != 2:
            continue
        recipe = recipe_info(gid) or {}
        level, minimum = levels.get(recipe.get("job_id")), recipe.get("level")
        if level is None or type(minimum) is not int or level >= minimum:
            continue
        passages = list(ingredient_source_passages(sections, [item.get("resource")]))
        purchase = [text for text in passages if re.search(r"achet|buy|purchase", norm(text))]
        if purchase and not any(re.search(r"\[\s*-?\d+\s*,\s*-?\d+\s*\]", text) for text in purchase):
            requirements.append({**item, "quantity": item["target_quantity"]})
    return requirements


def guide_workshop_room(map_id, recipe_name, sections, position, outgoing, known_workshops=()):
    """Resolve a guide's enter-workshop instruction to a mapped interior."""
    origin = position(map_id) or {}
    coords = origin.get("x"), origin.get("y")
    if origin.get("world_map") in (None, -1) or None in coords or not recipe_name:
        return None
    expected = norm(recipe_name)
    for section in sections:
        markers = list(re.finditer(r"\[\s*(-?\d+)\s*,\s*(-?\d+)\s*\]", section))
        for index, marker in enumerate(markers):
            if tuple(map(int, marker.groups())) != coords:
                continue
            text = norm(section[marker.end():markers[index + 1].start() if index + 1 < len(markers) else None])
            enter = re.search(r"\b(?:entrez|entrer|enter)\b[^.!?]*\b(?:atelier|workshop)\b", text)
            craft = re.search(r"\b(?:fabri[cq]\w*|craft\w*)\s+(?:(?:un|une|le|la|the|\d+)\s+|l')?"
                              + re.escape(expected) + r"(?=\s*(?:[.!?,;]|$)|\s+(?:puis|et|then)\b)", text)
            if not enter or not craft or enter.start() > craft.start():
                continue
            candidates = set()
            for edge in outgoing(map_id):
                if edge.direction != 255 or edge.skill_id <= 0:
                    continue
                room = position(edge.to_map_id) or {}
                if room.get("world_map") == -1 and (room.get("x"), room.get("y")) == coords:
                    candidates.add(edge.to_map_id)
            verified = candidates.intersection(known_workshops)
            rooms = verified or candidates
            if len(rooms) == 1:
                return next(iter(rooms))
    return None


def prerequisite_craft_step(phase, result, recipe_info, gathering_requirements, *, direct_gather=False):
    """Find the next supported step in a missing ingredient's recipe chain."""
    inventory = result.get("inventory") or {}
    if inventory.get("observed") is not True:
        return None
    stock = ingredient_stock(inventory)
    available = dict(stock)
    levels = {job["job_id"]: job["level"] for job in result.get("jobs") or ()
              if type(job.get("job_id")) is int and type(job.get("level")) is int}
    direct = {item["item_id"]: item["target_quantity"] for item in phase["requirements"]}

    def reserve(requirements):
        missing = {}
        for gid, amount in requirements.items():
            used = min(available.get(gid, 0), amount)
            available[gid] = available.get(gid, 0) - used
            if used < amount:
                missing[gid] = amount - used
        return missing

    def expand(gid, amount, parents):
        if gid in parents:
            return None
        recipe = recipe_info(gid)
        if (recipe and type(recipe.get("skill_id")) is int and type(recipe.get("level")) is int
                and levels.get(recipe.get("job_id"), 0) >= recipe["level"]):
            # The live workshop executor performs one verified craft per receipt.
            missing = reserve(recipe_ingredients(recipe))
            if not missing:
                return {"kind": "craft", "item_id": gid, "recipe": recipe}
            for ingredient, quantity in missing.items():
                if step := expand(ingredient, quantity, parents | {gid}):
                    return step
        if (direct_gather or len(parents) > 1) and any(levels.get(job, 0) >= minimum
                                    for job, minimum in gathering_requirements({gid}).get(gid, ())):
            return {"kind": "gather", "item_id": gid, "target_quantity": stock.get(gid, 0) + amount}
        return None

    missing = reserve(direct)
    for gid, amount in missing.items():
        baseline = available.copy()
        if step := expand(gid, amount, {phase["recipe"].get("result_id")}):
            return step
        available = baseline
    return None


def parent_step_advanced(phase: dict[str, Any], quests: dict[str, Any]) -> bool:
    """Only confirmed parent completion or a different step invalidates preparation."""
    if phase.get("quest_id") is None:
        return False
    parent = next((quest for quest in quests.get("active") or ()
                   if quest.get("quest_id") == phase["quest_id"]), None)
    # Repeatable quests can be active and previously completed at once. The
    # active entry takes precedence over historical completion in that case.
    if parent is None:
        return any(isinstance(quest, dict) and quest.get("quest_id") == phase["quest_id"]
                   for quest in quests.get("completed") or ())
    if (phase.get("step_id") is not None and parent.get("step_id") is not None
            and parent["step_id"] != phase["step_id"]):
        return True
    return phase.get("objective_id") is not None and any(
        objective.get("objective_id") == phase["objective_id"] and objective.get("reached") is True
        for objective in parent.get("objectives") or ())


def preparation_phase(plan: dict[str, Any], inventory: dict[str, Any],
                      previous: dict[str, Any] | None = None) -> dict[str, Any] | None:
    """Describe one unfinished recipe and its live missing ingredients.

    The model decides how to obtain the ingredients; this record keeps the
    parent objective and verified progress stable across individual actions.
    """
    if inventory.get("observed") is not True:
        return previous
    quests = list(plan.get("active_quest_plans") or ())
    if previous and previous.get("quest_id") is not None:
        quests.sort(key=lambda q: q.get("quest_id") != previous["quest_id"])
    for quest in quests:
        if previous and previous.get("quest_id") is not None and quest.get("quest_id") != previous["quest_id"]:
            continue
        if (previous and previous.get("step_id") is not None and quest.get("step_id") is not None
                and quest["step_id"] != previous["step_id"]):
            # The parent quest advanced; do not keep gathering for an obsolete
            # recipe. An absent quest/step alone isn't enough evidence.
            return None
        for objective in quest.get("objectives") or ():
            recipe = objective.get("craft") or {}
            if previous and previous.get("objective_id") is not None and objective.get("objective_id") != previous["objective_id"]:
                continue
            if objective.get("protocol_observed") is False:
                # Static objective metadata can remain present while a live
                # snapshot is incomplete. Absence is not completion and must
                # not cause a persisted ingredient plan to be discarded.
                if previous and previous.get("objective_id") == objective.get("objective_id"):
                    return {**previous, "awaiting_objective": True}
                continue
            if objective.get("reached"):
                if previous and previous.get("objective_id") == objective.get("objective_id"):
                    return None
                continue
            if not recipe.get("inventory_observed") or not recipe.get("ingredients"):
                continue
            if previous and previous.get("target_item_id") is not None and not any(
                    item.get("gid") == previous["target_item_id"] for item in recipe.get("ingredients") or ()):
                continue
            one = {"active_quest_plans": [{**quest, "objectives": [objective]}]}
            requirements = quest_crafting_requirements(one, inventory)
            if not any(item.get("missing", 0) > 0 for item in requirements):
                if previous and previous.get("objective_id") == objective.get("objective_id"):
                    return None
                continue
            return {"mode": "llm", "quest_id": quest.get("quest_id"), "quest": quest.get("quest"),
                    "step_id": quest.get("step_id"),
                    "objective_id": objective.get("objective_id"), "objective": objective.get("description"),
                    "recipe": {key: recipe.get(key) for key in ("result_id", "name", "job_id", "skill_id", "level", "quantity")},
                    "requirements": requirements,
                    "read_actions": list((previous or {}).get("read_actions") or [])}
    return previous
