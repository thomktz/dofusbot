"""Read-only quest planning over live protocol state and local guide metadata."""
from __future__ import annotations

import re
from typing import Any
from ..ganymede import guide_acquisition_recipe
from .inventory_stock import ingredient_stock


def _name_key(value: str | None) -> str:
    return " ".join(re.sub(r"[^a-z0-9àâçéèêëîïôûùüÿñæœ]+", " ", (value or "").casefold()).split())


class QuestPlanner:
    """Produce a compact, non-mutating plan for currently active quests.

    Routing and acquisition are deliberately left as named subgoals until the
    movement/shop protocol layers exist. This prevents a high-level planner
    from pretending that a missing item is already actionable.
    """

    def __init__(self, game_data: Any, guides: Any):
        self.game_data, self.guides = game_data, guides

    @staticmethod
    def _inventory(result: dict[str, Any]) -> dict[str, int]:
        quantities: dict[str, int] = {}
        for item in (result.get("inventory") or {}).get("objects", []):
            name = item.get("name")
            quantity = item.get("quantity")
            if name is None or quantity is None:
                continue
            key = _name_key(str(name))
            quantities[key] = quantities.get(key, 0) + max(0, int(quantity))
        return quantities

    def plan(self, result: dict[str, Any], *, prepared: dict | None = None) -> dict[str, Any]:
        inventory = self._inventory(result)
        plans: list[dict[str, Any]] = []
        for live in (result.get("quests") or {}).get("active", []):
            quest_id = live.get("quest_id")
            if quest_id is None:
                continue
            quest_id = int(quest_id)
            info = self.game_data.quest_info(quest_id, live.get("step_id"))
            # The live packet often exposes only objectives that have already
            # become active.  The installed quest record contains the full
            # ordered step, including the next map/NPC action after a
            # multi-object generic objective.  Merge both: protocol decides
            # completion, local data supplies the not-yet-emitted plan.
            record_fn = getattr(self.game_data, "quest_record", None)
            record = record_fn(quest_id) if callable(record_fn) else {}
            static_step = next((item for item in record.get("steps", ())
                                if item.get("step_id") == live.get("step_id")), {})
            graph = self.game_data.quest_graph(quest_id)
            guide = self.guides.resolve(quest_id, info.get("name"))
            compiled = (prepared.get("guide") or {}) if prepared and prepared.get("quest_id") == quest_id else {}
            success_preflight = []
            for group in graph.get("success_groups", []):
                success = self.guides.resolve_success(int(group["achievement_id"]))
                if success.get("found"):
                    success_preflight.append(success)
            # A guide's success-level preparation list is useful planning
            # context, but is not a protocol requirement of *this current
            # quest step*.  For example, the Incarnam profession success
            # lists materials used by several future quests.  Treating that
            # whole list as a missing requirement of Produits naturels froze
            # unrelated active quests and was simply false.
            preparation: dict[str, int] = {}
            for success in success_preflight:
                for item in (success.get("preparation") or {}).get("items", []):
                    if isinstance(item, list) and len(item) == 2:
                        preparation[str(item[0])] = max(preparation.get(str(item[0]), 0), int(item[1]))
            checklist = [
                {"item": item, "needed": needed, "have": inventory.get(_name_key(item), 0),
                 "missing": max(0, needed - inventory.get(_name_key(item), 0))}
                for item, needed in sorted(preparation.items(), key=lambda pair: _name_key(pair[0]))
            ]
            observed = {int(item["objective_id"]): item for item in live.get("objectives", [])
                        if item.get("objective_id") is not None}
            static_objectives = list(static_step.get("objectives") or ())
            if static_objectives:
                source_objectives = [(item, observed.get(int(item["objective_id"]))
                                      if item.get("objective_id") is not None else None)
                                     for item in static_objectives]
                static_ids = {int(item["objective_id"]) for item in static_objectives
                              if item.get("objective_id") is not None}
                # A newer server can introduce an objective absent from the
                # installed asset version. Keep that live record; do not let
                # a non-empty static list silently discard it.
                source_objectives.extend((item, item) for item in live.get("objectives") or ()
                                         if item.get("objective_id") is None
                                         or int(item["objective_id"]) not in static_ids)
            else:
                source_objectives = [(item, item) for item in live.get("objectives") or ()]
            objectives = []
            for static, live_objective in source_objectives:
                merged = dict(static)
                if live_objective:
                    merged.update({key: value for key, value in live_objective.items() if value is not None})
                # A static, later objective is deliberately not rendered as
                # completed merely because the server has not introduced it.
                merged.setdefault("reached", False)
                objective = {key: merged.get(key) for key in (
                    "objective_id", "description", "type_name", "type_id", "reached", "map_id", "coords",
                    "parameters", "parameter_labels", "dialog_id", "completion")}
                # Installed records can contain objectives that have not yet
                # been introduced by the server. Keep them for planning, but
                # do not treat them as active instructions.
                objective["protocol_observed"] = live_objective is not None
                recipe_request = None
                craft_delivery = False
                if merged.get("type_id") == 17:
                    params = merged.get("parameters") or {}
                    recipe_request = (params.get("parameter0"), params.get("parameter1"))
                elif compiled and not objective.get("reached"):
                    recipe_request = guide_acquisition_recipe(compiled, objective)
                    if objective.get("type_id") == 3 and objective["protocol_observed"]:
                        params = objective.get("parameters") or {}
                        gid, needed = params.get("parameter1"), params.get("parameter2")
                        inv = result.get("inventory") or {}
                        if type(gid) is int and type(needed) is int and inv.get("observed") is True:
                            missing = needed - ingredient_stock(inv).get(gid, 0)
                            if missing > 0:
                                sources = [(prior, request) for prior in objectives
                                           if prior.get("reached") and prior.get("map_id")
                                           and (request := guide_acquisition_recipe(compiled, prior))
                                           and request[0] == gid]
                                maps = {prior["map_id"] for prior, _ in sources}
                                if len(maps) == 1:
                                    recipe_request = (gid, missing)
                                    objective["craft_source_map"] = maps.pop()
                                    craft_delivery = True
                if recipe_request:
                    result_id, count = recipe_request
                    recipe_fn = getattr(self.game_data, "recipe_info", None)
                    recipe = recipe_fn(int(result_id)) if callable(recipe_fn) and isinstance(result_id, int) else None
                    if recipe:
                        count = max(1, int(count or 1))
                        completion = objective.get("completion") or {}
                        if isinstance(completion.get("current"), int):
                            progress = max(0, completion["current"])
                            maximum = completion.get("max")
                            # A complete, explicit counter means there is no
                            # remaining craft quantity, even while the quest
                            # awaits a separate UI-close/validation event.
                            counter_complete = isinstance(maximum, int) and maximum > 0 and progress >= maximum and progress >= count
                            count = 0 if counter_complete else max(1, count - progress)
                        inv = result.get("inventory") or {}
                        observed_inventory = inv.get("observed") is True
                        stock = ingredient_stock(inv)
                        ingredients = [{**item, "needed": item["quantity"] * count,
                                        "have": stock.get(item["gid"], 0) if observed_inventory else None,
                                        "missing": max(0, item["quantity"] * count - stock.get(item["gid"], 0)) if observed_inventory else None}
                                       for item in recipe["ingredients"]]
                        objective["craft"] = {**recipe, "quantity": count,
                                              "inventory_observed": observed_inventory, "ingredients": ingredients}
                        if craft_delivery:
                            objective["craft"]["delivery_prerequisite"] = True
                objectives.append(objective)
            plans.append({
                "quest_id": quest_id, "quest": info.get("name"),
                "step_id": info.get("step_id"), "step": info.get("step_name"),
                "step_description": info.get("step_description"), "objectives": objectives,
                # ``checklist`` is an advisory, goal-level shopping list.
                # It must never be passed to QuestExecutor as a blocker until
                # the live protocol exposes a requirement for the active step.
                "status": "ready_for_next_objective",
                "checklist": checklist, "missing": [],
                "guide": guide,
                "success_preflight": success_preflight,
                "prerequisites": graph.get("prerequisites", []),
                "unlocks": graph.get("unlocks", []),
            })
        return {"source": "dofus-protocol + installed-assets + on-demand-guide-index",
                "active_quest_plans": plans, "inventory_items_observed": len(inventory)}
