"""Bounded execution bridge from a verified quest plan to one world intent."""
from __future__ import annotations
from dataclasses import dataclass
import re
from typing import Any

from ..textnorm import norm, tokens
from .orchestrator import WorldIntent
from .inventory_stock import ingredient_stock


@dataclass(frozen=True)
class QuestStep:
    state: str
    reason: str
    intent: WorldIntent | None = None
    objective_id: int | None = None


def quest_navigation_elements(result: dict, transitions) -> set[int]:
    """Keep exits out of object searches, including exits triggered by walking."""
    ids = {edge.id for edge in transitions if edge.id > 0}
    walk_exits = {edge.cell_id for edge in transitions if edge.type == 8}
    return ids | {item["id"] for item in result.get("interactives") or ()
                  if item.get("id") is not None
                  and (item.get("cell") in walk_exits or 339 in (item.get("skills") or ()))}


def sibling_quest_interactives(quest_id: int, objective: dict, result: dict, state: Any,
                               archived: dict | None = None, confirmed_history: dict[int, set[int]] | None = None) -> set[int]:
    """Match a generic live objective to the skill used by confirmed siblings."""
    quest = next((q for q in (result.get("quests") or {}).get("active") or ()
                  if q.get("quest_id") == quest_id), {})
    label = norm(str(objective.get("description") or ""))
    if not label or objective.get("type_id") != 0 or state.map_id != objective.get("map_id"):
        return set()
    siblings = {o["map_id"] for o in quest.get("objectives") or ()
                if o.get("type_id") == 0 and o.get("reached") is True
                and o.get("map_id") is not None and o.get("map_id") != state.map_id
                and norm(str(o.get("description") or "")).startswith(label.split()[0] + " ")
                and len(tokens(str(o.get("description") or "")) & tokens(label)) >= 2}
    exact = {o["map_id"] for o in quest.get("objectives") or ()
             if o.get("type_id") == 0 and o.get("reached") is True and o.get("map_id") in siblings
             and norm(str(o.get("description") or "")) == label}
    if not exact and len(siblings) < 2:
        return set()
    own_id = state.character.get("entity_id")
    seen = {map_id: set(skills) for map_id, skills in (confirmed_history or {}).items() if map_id in siblings}
    for snapshot in (result, archived or {}):
        if own_id is None or (snapshot.get("character") or {}).get("entity_id") != own_id:
            continue
        map_id = None
        for event in snapshot.get("map_events") or ():
            if event.get("kind") == "map_snapshot":
                map_id = event.get("map_id")
            if (map_id in siblings and event.get("actor_id") == own_id and event.get("kind") == "interactive_used"
                    and type(event.get("skill_id")) is int):
                seen.setdefault(map_id, set()).add(event["skill_id"])
    if not seen or len(seen) < 2 and not exact.intersection(seen):
        return set()
    skills = set.intersection(*seen.values())
    if len(skills) != 1:
        return set()
    return {element.id for element in state.interactives.values()
            if element.cell is not None and element.available is not False and not (element.details or {}).get("resource_id")
            and any(skill.get("skill_id") in skills and skill.get("skill_instance_uid") is not None
                    for skill in (element.details or {}).get("skill_instances") or ())}


def quest_completion_evidence(result: dict, achievements: list[dict], quest: dict) -> dict | None:
    """Only game completion records can close a requested quest or achievement."""
    if achievements:
        needed = {entry["achievement_id"] for entry in achievements}
        completed = {entry.get("achievement_id") for entry in (result.get("achievements") or {}).get("completed") or ()}
        return {"achievement_ids": sorted(needed)} if needed <= completed else None
    objectives = result.get("quests") or {}
    if quest.get("found"):
        completed = {entry.get("quest_id") for entry in objectives.get("completed") or ()}
        return {"quest_id": quest["quest_id"]} if quest["quest_id"] in completed else None
    return None


def active_objective_child(quests: dict, focus: dict, quest_setup, npc_name) -> dict | None:
    """Find an active child unlocked by this parent and started by its objective NPC."""
    active = quests.get("active") or ()
    parent = next((quest for quest in active if quest.get("quest_id") == focus["quest_id"]), {})
    objective = next((item for item in parent.get("objectives") or ()
                      if item.get("objective_id") == focus["objective_id"] and not item.get("reached")), {})
    marker = objective.get("map_id")
    description = norm(str(objective.get("description") or ""))
    if not marker or not description:
        return None
    children = []
    for candidate in active:
        if candidate.get("quest_id") in (None, parent.get("quest_id")):
            continue
        setup = quest_setup(candidate["quest_id"])
        criterion = str(setup.get("start_criterion") or "")
        required = {term.strip(" ()") for term in criterion.split("&")}
        if "|" in criterion or f"Qa={parent['quest_id']}" not in required:
            continue
        for start in setup.get("start_positions") or ():
            name = npc_name(start["npcId"]) if start.get("npcId") is not None else None
            if (start.get("mapId") == marker and name
                    and re.search(r"(?<!\w)" + re.escape(norm(name)) + r"(?!\w)", description)):
                children.append(candidate)
                break
    return children[0] if len(children) == 1 else None


def next_map_discovery(quest: dict, route_to) -> dict | None:
    """Choose among concurrent map visits by real graph cost."""
    pending = [item for item in quest.get("objectives") or ()
               if item.get("protocol_observed") is True and not item.get("reached")]
    if len(pending) < 2 or any(item.get("type_id") != 4 or type(item.get("map_id")) is not int for item in pending):
        return None
    available = []
    for order, objective in enumerate(pending):
        route = route_to(objective["map_id"])
        if route is None:
            continue
        steps = route.get("steps") or ()
        conditions = sum(bool(str(step.get("criterion") or "").strip()) for step in steps)
        available.append(((conditions, len(steps), order), objective))
    return min(available, key=lambda match: match[0])[1] if available else None


def map_discovery_label(objective: dict, position: dict | None) -> str | None:
    if objective.get("type_id") != 4:
        return None
    position = position or {}
    coords = objective.get("coords") or position
    x, y = coords.get("x"), coords.get("y")
    if type(x) is int and type(y) is int:
        place = "the interior" if position.get("world_map") == -1 else "the map"
        return f"Visit {place} at [{x}, {y}]"
    return f"Visit map {objective['map_id']}" if type(objective.get("map_id")) is int else None


def quest_objective_focus(quest: dict, objective: dict | None = None) -> dict | None:
    """Identify the live objective a quest action will work on."""
    if objective is None:
        objective = next((item for item in quest.get("objectives") or ()
                          if item.get("protocol_observed") is True and not item.get("reached")), {})
    if (type(quest.get("quest_id")) is not int or type(objective.get("objective_id")) is not int
            or objective.get("protocol_observed") is not True or objective.get("reached")):
        return None
    return {"quest_id": quest["quest_id"], "quest": quest.get("quest"), "step_id": quest.get("step_id"),
            "objective_id": objective["objective_id"], "label": objective.get("description"),
            **({"visit_map_id": objective["map_id"]} if objective.get("type_id") == 4 and objective.get("map_id") else {})}


def quest_focus_state(focus: dict, quests: dict) -> str:
    """Only live quest progress releases a selected objective."""
    quest = next((item for item in quests.get("active") or () if item.get("quest_id") == focus["quest_id"]), None)
    if quest is None:
        return ("advanced" if any(item.get("quest_id") == focus["quest_id"]
                                  for item in quests.get("completed") or ()) else "unconfirmed")
    if quest.get("step_id") is not None and focus.get("step_id") is not None and quest["step_id"] != focus["step_id"]:
        return "advanced"
    objective = next((item for item in quest.get("objectives") or ()
                      if item.get("objective_id") == focus["objective_id"]), None)
    if objective is None:
        return "unconfirmed"
    return "advanced" if objective.get("reached") is True else "active"


def focused_quest_plan(plan: dict, focus: dict | None) -> dict:
    """Keep other objectives available for context but out of executable selection."""
    if focus is None:
        return plan
    active = []
    for quest in plan.get("active_quest_plans") or ():
        if quest.get("quest_id") != focus["quest_id"]:
            continue
        objectives = quest.get("all_objectives") or quest.get("objectives") or ()
        selected = next((item for item in objectives if item.get("objective_id") == focus["objective_id"]
                         and item.get("protocol_observed") is True and not item.get("reached")), None)
        if selected is not None:
            active.append({**quest, "objectives": [item for item in objectives if item.get("reached") or item is selected],
                           "all_objectives": objectives})
    return {**plan, "active_quest_plans": active}


def delivery_requirement(objective: dict, inventory: dict) -> dict | None:
    """Decode a live deliver-item objective and reconcile the actual bag."""
    if objective.get("type_id") != 3 or objective.get("protocol_observed") is not True or objective.get("reached"):
        return None
    params = objective.get("parameters") or {}
    item, quantity = params.get("parameter1"), params.get("parameter2")
    if type(item) is not int or item <= 0 or type(quantity) is not int or quantity <= 0:
        return None
    observed = inventory.get("observed") is True
    have = ingredient_stock(inventory).get(item, 0) if observed else None
    return {"item_id": item, "quantity": quantity, "have": have,
            "missing": max(0, quantity - have) if have is not None else None,
            "name": (objective.get("parameter_labels") or {}).get("parameter1")}


def delivery_batch(quest: dict, objective: dict, inventory: dict) -> list[dict]:
    """Reconcile all confirmed items for this quest step's same NPC and map."""
    primary = delivery_requirement(objective, inventory)
    if primary is None:
        return []
    npc = (objective.get("parameters") or {}).get("parameter0")
    map_id = objective.get("map_id")
    if not npc or map_id is None:
        return [primary]
    requested = {}
    for candidate in quest.get("all_objectives", quest.get("objectives") or ()):
        if candidate.get("map_id") != map_id or (candidate.get("parameters") or {}).get("parameter0") != npc:
            continue
        requirement = delivery_requirement(candidate, inventory)
        if requirement is None:
            continue
        item = requested.get(requirement["item_id"])
        if item is None:
            requested[requirement["item_id"]] = requirement
        else:
            item["quantity"] += requirement["quantity"]
            if item["have"] is not None:
                item["missing"] = max(0, item["quantity"] - item["have"])
    return list(requested.values()) or [primary]


def delivery_sources(batch: list[dict], gatherable: set[int], harvestable: set[int]) -> tuple[list[dict], list[dict]]:
    """Split the unmet items into locally gatherable work and other sources."""
    local = gatherable & harvestable
    missing = [need for need in batch if need.get("missing")]
    return ([need for need in missing if need["item_id"] in local],
            [need for need in missing if need["item_id"] not in local])


def obsolete_quest_acquisition(subgoal: dict, quests: dict, focus: dict | None) -> bool:
    """Release delegated work only on confirmed progress of its parent."""
    if subgoal.get("source") not in {"LLM supervisor", "quest delivery", "guide collection"}:
        return False
    if subgoal.get("quest_id") is not None and subgoal.get("objective_id") is not None:
        return quest_focus_state(subgoal, quests) == "advanced"
    if subgoal.get("source") != "LLM supervisor" or not focus or subgoal.get("item_id") is None:
        return False
    quest = next((entry for entry in quests.get("active") or ()
                  if entry.get("quest_id") == focus["quest_id"]), {})
    deliveries = [item for item in quest.get("objectives") or ()
                  if item.get("type_id") == 3
                  and (item.get("parameters") or {}).get("parameter1") == subgoal["item_id"]]
    return bool(deliveries) and all(item.get("reached") is True for item in deliveries)


def quest_return_actor(quest: dict, state: Any) -> Any | None:
    """Resolve a generic return objective that explicitly names a live NPC."""
    objective = next((item for item in quest.get("objectives") or ()
                      if not item.get("reached") and item.get("protocol_observed") is not False), {})
    if (quest.get("missing") or objective.get("protocol_observed") is not True
            or objective.get("type_id") != 0 or objective.get("map_id") is None
            or objective["map_id"] != state.map_id or getattr(state, "dialog", None) is not None):
        return None
    description = norm(str(objective.get("description") or "")).rstrip(".!? ")
    # A directional destination distinguishes bringing a named character
    # somewhere from delivering an item to a recipient.
    named_target = re.fullmatch(r"retourner (?:voir|parler a|aupres de) (.+)", description)
    if named_target is None:
        named_target = re.fullmatch(
            r"(?:ramener|raccompagner|reconduire) (.+?) "
            r"(?:au (?:nord|sud|centre) (?:de |du |des )|a l['’](?:est|ouest) (?:de |du |des )).+",
            description,
        )
    if named_target is None:
        return None
    actors = [actor for actor in state.actors.values()
              if actor.kind == "npc" and actor.alive and actor.cell is not None
              and norm(actor.name or "") == named_target[1]]
    return actors[0] if len(actors) == 1 else None


def completed_step_elements(quest: dict, used_by_objective: dict[str, list[int]]) -> set[int]:
    """Keep element identity separate from reusable sprite and skill evidence."""
    prefix = f"{quest.get('quest_id')}:{quest.get('step_id')}:"
    return {element for objective in quest.get("objectives") or ()
            if objective.get("reached") is True and objective.get("protocol_observed") is True
            and objective.get("objective_id") is not None
            for element in used_by_objective.get(f"{prefix}{objective['objective_id']}", ())}


def match_completed_step_interactive(prior: list[tuple[int, int]], current: list[dict],
                                     *, used: set[int] | frozenset[int] = frozenset()) -> int | None:
    """Use completed same-step sprite/skill evidence to find a different object."""
    evidence = set(prior)
    matches = {int(item["element_id"]) for item in current
               if item["element_id"] not in used
               and item.get("available") is True and item.get("gfx_id") is not None
               and any((int(item["gfx_id"]), int(skill)) in evidence for skill in item.get("skills") or ())}
    return next(iter(matches)) if len(matches) == 1 else None


def quest_kill_targets(quest: dict[str, Any], monster_name, *, include_parallel: bool = False) -> list[dict[str, Any]]:
    """Decode live kill objectives using their installed monster IDs."""
    focus = next((objective for objective in quest.get("objectives") or ()
                  if objective.get("protocol_observed") is True and not objective.get("reached")), None)
    objectives = quest.get("objectives") or ()
    if include_parallel and focus and focus.get("type_id") in {6, 14} and not focus.get("map_id"):
        # Concurrent kill objectives on this step may advance in any order.
        # Keep location-bound encounters under single-objective focus.
        objectives = [focus, *(item for item in quest.get("all_objectives") or objectives
                               if item.get("objective_id") != focus.get("objective_id")
                               and item.get("type_id") == focus["type_id"] and not item.get("map_id"))]
    targets = []
    for objective in objectives:
        if (objective.get("reached") or objective.get("protocol_observed") is not True
                or objective.get("type_id") not in (6, 14)):
            continue
        params = objective.get("parameters") or {}
        monster_id, quantity = params.get("parameter0"), params.get("parameter1")
        if type(monster_id) is not int or monster_id <= 0 or type(quantity) is not int or quantity <= 0:
            continue
        name = monster_name(monster_id)
        if not name:
            continue
        targets.append({"objective_id": objective.get("objective_id"), "monster_id": monster_id,
                        "name": name, "quantity": quantity,
                        "single_fight": objective.get("type_id") == 6})
    return targets


def quest_kill_pack_matches(group: dict[str, Any], targets: list[dict[str, Any]]) -> bool:
    """Require a live pack to advance at least one confirmed kill objective."""
    members = group.get("members") or ()
    for target in targets:
        count = sum(member.get("monster_id") == target["monster_id"] for member in members)
        if count >= (target["quantity"] if target["single_fight"] else 1):
            return True
    return False


def quest_kill_report_reply(quest: dict, objective: dict, dialog: dict, map_id: int | None,
                            options: list[dict], monster_name) -> dict | None:
    """Bind a unique report about the preceding confirmed kill to its return NPC."""
    npc_id = (objective.get("parameters") or {}).get("parameter0")
    if (objective.get("type_id") != 9 or objective.get("reached")
            or objective.get("protocol_observed") is False
            or (objective.get("protocol_observed") is not True and objective.get("protocol_pending") is not True)
            or map_id is None or objective.get("map_id") != map_id
            or npc_id is None or dialog.get("npc_id") != npc_id):
        return None
    objectives = [item for item in quest.get("objectives") or () if item.get("protocol_observed") is not False]
    for previous, current in zip(objectives, objectives[1:]):
        if current.get("objective_id") != objective.get("objective_id"):
            continue
        if (previous.get("reached") is not True or previous.get("type_id") not in (6, 14)
                or (previous.get("protocol_observed") is not True and previous.get("protocol_pending") is not False)):
            return None
        monster_id = (previous.get("parameters") or {}).get("parameter0")
        name = monster_name(monster_id) if type(monster_id) is int else None
        if not name:
            return None
        mention = re.compile(r"\b" + re.escape(norm(name)) + r"s?\b")
        matches = [option for option in options
                   if mention.search(norm(str(option.get("text") or "")))]
        return matches[0] if len(matches) == 1 else None
    return None


def quest_kill_dialogue_actor(quest: dict, targets: list[dict], state: Any) -> Any | None:
    """Resolve a summoned quest opponent available as a dialogue actor."""
    local_objectives = {item["objective_id"] for item in quest.get("objectives") or ()
                        if item.get("map_id") == state.map_id}
    names = {norm(target["name"]) for target in targets if target.get("objective_id") in local_objectives
             and target.get("quantity") == 1}
    actors = [actor for actor in state.actors.values()
              if actor.kind == "npc" and actor.alive and actor.cell is not None
              and norm(actor.name or "") in names]
    return actors[0] if len(actors) == 1 else None


def guide_scene_actor(objective: dict, state: Any, sections: list[str]) -> Any | None:
    """Find a guide-named world object represented by a dialogue actor."""
    if (objective.get("type_id") != 0 or objective.get("protocol_observed") is not True
            or objective.get("reached") or objective.get("map_id") != state.map_id):
        return None
    description = norm(objective.get("description") or "")
    if not re.match(r"^(?:regarder|examiner|inspecter|lire|consulter|utiliser|cliquer|look|inspect|read|use)\b", description):
        return None
    matches = []
    for actor in state.actors.values():
        name = norm(actor.name or "")
        if actor.kind != "npc" or not actor.alive or actor.cell is None or not name:
            continue
        pattern = r"(?<!\w)" + re.escape(name) + r"(?!\w)"
        if re.search(pattern, description) and any(re.search(pattern, norm(section)) for section in sections):
            matches.append(actor)
    return matches[0] if len(matches) == 1 else None


def post_combat_quest_followup(quest: dict, monster_name) -> tuple[dict, dict, str] | None:
    """Find a confirmed victory immediately preceding an objective naming that opponent."""
    objectives = [item for item in quest.get("objectives") or () if item.get("protocol_observed") is True]
    for previous, current in zip(objectives, objectives[1:]):
        if not (previous.get("reached") and previous.get("type_id") in (6, 14)
                and previous.get("map_id") and current.get("type_id") == 0
                and not current.get("reached")):
            continue
        monster_id = (previous.get("parameters") or {}).get("parameter0")
        name = monster_name(monster_id) if type(monster_id) is int else None
        if not name or f" {norm(name)} " not in f" {norm(str(current.get('description') or ''))} ":
            continue
        return previous, current, name
    return None


def post_combat_quest_actor(quest: dict, state: Any, monster_name) -> tuple[dict, Any] | None:
    """Resolve a local defeated opponent explicitly named by the next objective."""
    followup = post_combat_quest_followup(quest, monster_name)
    if followup is not None:
        previous, current, name = followup
        if previous["map_id"] == state.map_id:
            actors = [actor for actor in state.actors.values() if actor.kind == "npc" and actor.alive
                      and actor.cell is not None and norm(actor.name or "") == norm(name)]
            if len(actors) == 1:
                return current, actors[0]
    return None


class QuestExecutor:
    """Never infer quest instructions beyond live/local evidence."""

    def __init__(self, npc_room=None):
        self.npc_room = npc_room
    @staticmethod
    def prioritize_success_route(plan: dict[str, Any], actions: list[dict[str, Any]]) -> dict[str, Any]:
        """Honor the success route for the currently executable objective of each active quest."""
        ranks = {(item.get("quest_id"), item.get("objective_id")): int(item["route_rank"])
                 for item in actions if item.get("quest_id") is not None
                 and item.get("objective_id") is not None and isinstance(item.get("route_rank"), int)}
        quests = list(plan.get("active_quest_plans") or ())
        def rank(quest):
            objective = next((o for o in quest.get("objectives") or ()
                              if not o.get("reached") and o.get("protocol_observed") is not False), None)
            return ranks.get((quest.get("quest_id"), (objective or {}).get("objective_id")), float("inf"))
        return {**plan, "active_quest_plans": sorted(quests, key=rank)}

    @staticmethod
    def prioritize_region(plan: dict[str, Any], map_ids: set[int], quest_start_maps=None) -> dict[str, Any]:
        """Try ready objectives in the requested region before leaving it."""
        quests = list(plan.get("active_quest_plans") or ())
        def in_region(quest: dict[str, Any]) -> bool:
            if quest.get("missing"):
                return False
            current = next((o for o in quest.get("objectives") or ()
                            if not o.get("reached") and o.get("protocol_observed") is not False), None)
            target = current.get("map_id") if current else None
            if isinstance(target, int) and not isinstance(target, bool) and target > 0:
                return target in map_ids
            # Zero or missing is an unspecified location, not a real map.
            # The quest's installed start locations can still establish scope.
            starts = quest_start_maps(quest.get("quest_id")) if quest_start_maps else ()
            return any(start in map_ids for start in starts)
        local = [quest for quest in quests if in_region(quest)]
        if not local:
            return plan
        return {**plan, "active_quest_plans": local + [quest for quest in quests if not in_region(quest)],
                "region_priority_quest_ids": [quest.get("quest_id") for quest in local]}

    @staticmethod
    def preferred_quest(plan: dict[str, Any], map_available=None) -> dict[str, Any] | None:
        """Prefer an actionable active objective over an unresolved quest."""
        ready = [quest for quest in plan.get("active_quest_plans") or () if not quest.get("missing")]
        regional_ids = set(plan.get("region_priority_quest_ids") or ())
        regional = [quest for quest in ready if quest.get("quest_id") in regional_ids]
        if regional:
            ready = regional
        if map_available is not None:
            def graph_supported(quest):
                objective = next((o for o in quest.get("objectives") or ()
                                  if not o.get("reached") and o.get("protocol_observed") is not False), None)
                target = objective.get("map_id") if objective else None
                return not target or map_available(int(target))
            supported = [quest for quest in ready if graph_supported(quest)]
            if supported:
                ready = supported
        return next((quest for quest in ready if any(
            not objective.get("reached") and objective.get("protocol_observed") is not False
            for objective in quest.get("objectives") or ())), ready[0] if ready else None)

    def local_plan(self, plan: dict[str, Any], state: Any, attempts: Any) -> dict[str, Any] | None:
        """Find an actionable current-map objective before leaving to gather."""
        for quest in plan.get("active_quest_plans") or ():
            objective = next((item for item in quest.get("objectives") or ()
                              if not item.get("reached") and item.get("protocol_observed") is not False), None)
            if not objective or (objective.get("type_id") not in {1, 9}
                                 and (objective.get("map_id") is None or state.map_id != int(objective["map_id"]))):
                continue
            key = ":".join(str(value) for value in (quest.get("quest_id"), quest.get("step_id"), objective.get("objective_id", 0)))
            single = {**plan, "active_quest_plans": [quest]}
            step = self.next_step(single, state, attempted_interactives=attempts(key))
            if step.intent is None or step.intent.action == "navigate_to_map":
                continue
            if step.state == "interact":
                ids = {value for value in (objective.get("parameters") or {}).values() if isinstance(value, int)}
                if step.intent.args.get("element_id") not in ids:
                    continue
            return single
        # A quest can expose several simultaneous craft objectives. The
        # first objective may point to a different map while a later active
        # recipe is ready at a confirmed workstation right here.
        for quest in plan.get("active_quest_plans") or ():
            for objective in quest.get("objectives") or ():
                recipe = objective.get("craft") or {}
                if (objective.get("reached") or objective.get("protocol_observed") is not True
                        or not recipe.get("inventory_observed") or not recipe.get("ingredients")
                        or any(int(item.get("missing") or 0) > 0 for item in recipe["ingredients"])):
                    continue
                single = {**plan, "active_quest_plans": [{**quest, "objectives": [objective]}]}
                step = self.next_step(single, state)
                if step.state == "open_workshop":
                    return single
        return None

    def next_step(self, plan: dict[str, Any], state: Any,
                  *, attempted_interactives: set[int] | dict[int, set[int]] | None = None) -> QuestStep:
        active = list(plan.get("active_quest_plans") or [])
        if not active:
            return QuestStep("idle", "no active protocol-confirmed quest")
        # Material requirements belong to the quest that declares them.  A
        # concurrent profession quest must not freeze an unrelated dialogue
        # or travel quest (for example, Transport peu commun) merely because
        # it appears first in the protocol's active-quest list.
        ready = [item for item in active if not item.get("missing")]
        if not ready:
            missing = [entry for quest in active for entry in (quest.get("missing") or ())]
            labels = []
            for item in missing:
                name = str(item.get("item") or "unknown item")
                quantity = int(item.get("missing") or 1)
                labels.append(f"{quantity} {name}")
            detail = ", ".join(labels[:4])
            if len(labels) > 4:
                detail += f", and {len(labels) - 4} more"
            return QuestStep("needs_preparation", f"all active quests need preparation: {detail or 'items unknown'}")
        quest = self.preferred_quest(plan) or ready[0]
        objectives = [item for item in quest.get("objectives", ()) if not item.get("reached")]
        if not objectives:
            return QuestStep("waiting_for_server", "all known objectives are complete; await quest update")
        def attempts_for(objective: dict) -> set[int]:
            if isinstance(attempted_interactives, dict):
                return {int(item) for item in attempted_interactives.get(int(objective.get("objective_id") or 0), set())}
            return {int(item) for item in (attempted_interactives or set())}

        # Objective order in a QuestStep is authoritative.  In particular a
        # generic '#1' objective may need several map elements, but it must
        # *never* be skipped merely because every currently visible candidate
        # was tried: the server has not marked it complete yet.  Skipping it
        # made the runner bounce between Xélora's current objective and the
        # later return-to-Ternette objective.
        objective = objectives[0]
        if objective.get("protocol_observed") is False:
            # Installed step data includes objectives the server may not have
            # activated yet. An explicitly observed later objective can be
            # acted on; an unobserved static objective cannot authorize input.
            objective = next((item for item in objectives if item.get("protocol_observed") is True), None)
            if objective is None:
                return QuestStep("waiting_for_server", "waiting for the game to activate a quest objective")
        objective_id = int(objective.get("objective_id") or 0)
        description = str(objective.get("description") or "")
        target_map = objective.get("craft_source_map") or objective.get("map_id") or None
        words = re.findall(r"[a-z0-9]+", norm(description))
        if (words and words[0] in {"lire", "read", "utiliser", "use", "consommer", "consume"}
                and (target_map is None or getattr(state, "map_id", None) == int(target_map))
                and (getattr(state, "inventory", {}) or {}).get("observed") is True):
            objective_tokens = tokens(description)
            matches = [item for item in state.inventory.get("objects", ())
                       if item.get("position") == 63 and item.get("uid") is not None
                       and len(tokens(str(item.get("name") or ""))) >= 2
                       and tokens(str(item.get("name") or "")) <= objective_tokens
                       and not (words[0] in {"utiliser", "use"} and re.search(
                           re.escape(norm(str(item["name"]))) + r"\s+(?:sur|on)\b", norm(description)))]
            if len(matches) == 1:
                return QuestStep("use_item", f"use the live inventory item named in {description}",
                                 WorldIntent("use_inventory_item", {"object_uid": int(matches[0]["uid"])}, "quest objective"), objective_id)
        kind = str(objective.get("type_name") or "").casefold()
        recipe = objective.get("craft") or {}
        is_craft = bool(recipe) or int(objective.get("type_id") or -1) == 17 or "fabriquer" in kind
        if is_craft and recipe.get("quantity") == 0:
            return QuestStep("waiting_for_server", "craft quantity complete; waiting for quest validation", objective_id=objective_id)
        if is_craft and recipe and recipe.get("inventory_observed"):
            missing = [item for item in recipe.get("ingredients", ()) if int(item.get("missing") or 0) > 0]
            if missing:
                attempted = attempts_for(objective)
                for ingredient in missing:
                    node = next((item for item in getattr(state, "interactives", {}).values()
                                 if item.cell is not None and item.available is not False
                                 and int(item.id) not in attempted
                                 and (item.details or {}).get("resource_id") == ingredient.get("gid")
                                 and any(entry.get("skill_instance_uid") is not None
                                         for entry in (item.details or {}).get("skill_instances", ()))), None)
                    if node is not None:
                        return QuestStep("gather", f"gather {ingredient['name'] or ingredient['gid']} for {recipe.get('name') or 'the recipe'}",
                                         WorldIntent("use_interactive", {"element_id": int(node.id)}, "gather quest recipe ingredient"), objective_id)
                # Several craft objectives can be active in the same step.
                # If another server-observed objective is ready at a live
                # workshop here, use it rather than abandoning that free
                # progress just because the first recipe needs materials.
                for other in objectives[1:]:
                    candidate = other.get("craft") or {}
                    if (other.get("protocol_observed") is not True or not candidate.get("inventory_observed")
                            or not candidate.get("ingredients")
                            or any(int(item.get("missing") or 0) > 0 for item in candidate["ingredients"])):
                        continue
                    alternate = self.next_step({**plan, "active_quest_plans": [{**quest, "objectives": [other]}]},
                                               state, attempted_interactives=attempted_interactives)
                    if alternate.state == "open_workshop":
                        return alternate
                detail = ", ".join(f"{item['missing']} {item.get('name') or item['gid']}" for item in missing)
                return QuestStep("needs_preparation", f"recipe needs {detail}; no matching available resource is visible on this map", objective_id=objective_id)
        delivery = None if recipe.get("delivery_prerequisite") else delivery_requirement(
            objective, getattr(state, "inventory", {}) or {})
        if delivery is not None:
            pending = next((item for item in delivery_batch(quest, objective, state.inventory)
                            if item["missing"] is None or item["missing"] > 0), None)
            if pending is not None:
                reason = ("waiting for complete live inventory" if pending["missing"] is None else
                          f"need {pending['missing']} more {pending.get('name') or pending['item_id']}")
                return QuestStep("needs_preparation", reason, objective_id=objective_id)
        if (delivery is not None or objective.get("type_id") in {1, 9}) and objective.get("protocol_observed") is True:
            npc_id = (objective.get("parameters") or {}).get("parameter0")
            if type(npc_id) is int and npc_id > 0:
                actors = [actor for actor in state.actors.values()
                          if actor.kind == "npc" and actor.alive and actor.cell is not None
                          and actor.metadata.get("npc_id") == npc_id]
                local = actors[0] if len(actors) == 1 else None
                coords = objective.get("coords")
                if self.npc_room is not None and (target_map or coords) and (local is None or target_map not in (None, state.map_id)):
                    target_map = self.npc_room(int(target_map) if target_map else None, npc_id,
                                               state.map_id if local else None,
                                               **({"coords": coords} if coords else {}))
                if local is not None and (target_map is None or target_map == state.map_id):
                    return QuestStep("talk", "objective names this live NPC",
                                     WorldIntent("talk_to_npc", {"entity_id": int(local.id)}, "quest objective"),
                                     objective_id)
        if target_map is not None and getattr(state, "map_id", None) != int(target_map):
            return QuestStep("navigate", "objective has a verified target map", WorldIntent("navigate_to_map", {"map_id": int(target_map)}, "quest objective"), objective_id)
        # Crafting is neither a dialogue nor a generic map interactive. Only
        # a workstation matching the recipe's skill may open the craft UI.
        if is_craft:
            label = str(objective.get("description") or objective.get("type_name") or "crafting objective")
            if recipe and not recipe.get("inventory_observed"):
                return QuestStep("needs_preparation", f"{label}: waiting for a complete live inventory before checking recipe ingredients", objective_id=objective_id)
            # Match the recipe's own skill to a live enabled workstation;
            # the captured bakery exchange confirms skill 27 for the bread.
            # An unconstrained objective can use a confirmed live station on
            # this map; a specified objective map was checked above.
            skill = recipe.get("skill_id")
            if (getattr(state, "map_id", None) is not None and recipe.get("inventory_observed") and recipe.get("ingredients") and skill is not None
                    and not any(int(item.get("missing") or 0) > 0 for item in recipe.get("ingredients", ()))
                    and getattr(state, "craft", None) is None):
                stations = sorted((item for item in getattr(state, "interactives", {}).values()
                                   if item.cell is not None and item.available is not False
                                   and any(entry.get("skill_id") == int(skill)
                                           and entry.get("skill_instance_uid") is not None
                                           for entry in (item.details or {}).get("skill_instances", ()))),
                                  key=lambda item: int(item.id))
                if stations:
                    return QuestStep("open_workshop", f"open a live workstation for {recipe.get('name') or label}",
                                     WorldIntent("use_interactive", {"element_id": int(stations[0].id)},
                                                 "open quest workshop"), objective_id)
            ingredients = ", ".join(f"{item['needed']} {item.get('name') or item['gid']}" for item in recipe.get("ingredients", ()))
            return QuestStep(
                "needs_crafting",
                f"crafting objective is protocol-confirmed: {label}" + (f" (recipe: {ingredients})" if ingredients else "") + "; waiting for its matching workshop and verified recipe",
                objective_id=objective_id,
            )
        # "Aller voir" objectives embed the NPC definition ID in the local
        # quest data.  When the target map is already loaded, this is just as
        # deterministic as routing: use the exact visible actor rather than
        # asking the language model to guess a conversation target.
        parameters = objective.get("parameters") or {}
        npc_ids = {int(value) for value in parameters.values()
                   if isinstance(value, int) and value > 0}
        npc_types = {2, 3} if objective.get("protocol_observed") is True else {1, 2, 3, 9}
        if npc_ids and objective.get("type_id") in npc_types:
            npc = next((actor for actor in getattr(state, "actors", {}).values()
                        if actor.kind == "npc" and actor.alive and actor.cell is not None
                        and int((actor.metadata or {}).get("npc_id", -1)) in npc_ids), None)
            if npc is not None:
                return QuestStep(
                    "talk", "objective has a verified NPC target on the current map",
                    WorldIntent("talk_to_npc", {"entity_id": int(npc.id)}, "quest objective"),
                    objective_id,
                )
        return_actor = quest_return_actor(quest, state)
        if return_actor is not None:
            return QuestStep(
                "talk", "return objective names a unique live NPC on its target map",
                WorldIntent("talk_to_npc", {"entity_id": int(return_actor.id)}, "quest return objective"),
                objective_id,
            )
        # A generic objective parameter may identify a specific map element.
        # A shared skill or being the only visible interactive does not prove
        # that element belongs to this objective (NPC objectives can also be
        # encoded as #1). Leave unmatched objectives to the guide supervisor.
        attempted = attempts_for(objective)
        available_interactives = sorted((
            item for item in getattr(state, "interactives", {}).values()
            if item.cell is not None and item.available is not False
            and any(entry.get("skill_instance_uid") is not None
                    for entry in (item.details.get("skill_instances", ()) if item.details else ()))
        ), key=lambda item: int(item.id))
        # Some generic objectives encode the map element itself. Prefer that
        # exact live ID over unrelated visible interactives on the same map.
        # Type zero parameters are localization IDs, not element handles.
        candidates = ([item for item in available_interactives if int(item.id) in npc_ids]
                      if objective.get("type_id") != 0 else [])
        quest_interactives = [item for item in candidates if int(item.id) not in attempted]
        if quest_interactives:
            item = quest_interactives[0]
            return QuestStep(
                "interact", "objective has an enabled protocol-confirmed quest interactive on the current map",
                WorldIntent("use_interactive", {"element_id": int(item.id)}, "quest objective"),
                objective_id,
            )
        all_quest_interactives = candidates
        if all_quest_interactives and attempted:
            return QuestStep(
                "waiting_for_server",
                "all visible quest interactives were used; awaiting objective progress",
                objective_id=objective_id,
            )
        guide = quest.get("guide") or {}
        if not guide.get("found"):
            return QuestStep("needs_guide", f"no local human guide is available for {quest.get('quest') or 'this quest'}: {objective.get('description') or objective.get('type_name') or 'unmapped objective'}", objective_id=objective_id)
        return QuestStep(
            "needs_human_or_guide",
            f"unmapped objective in {quest.get('quest') or 'this quest'}: {objective.get('description') or objective.get('type_name') or f'objective {objective_id}'}",
            objective_id=objective_id,
        )
