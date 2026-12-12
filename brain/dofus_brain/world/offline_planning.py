"""Pure, conservative planning facts derived from decoded protocol snapshots.

These helpers never send a packet.  They give the LLM evidence for goals such
as farming or choosing a monster pack while making uncertainty explicit.
"""
from __future__ import annotations

from collections import deque
from functools import lru_cache
import re
from typing import Any

from ..game.grid import Grid
from ..textnorm import norm
from .attack_execution import engagement_health
from .roleplay_path import roleplay_neighbours
from .obstacles import roleplay_blocked
from .inventory_stock import ingredient_stock


def _contains_named_target(name: str, target: str) -> bool:
    """Match normalized names at word boundaries, not inside other words."""
    return bool(re.search(r"(?<!\w)" + re.escape(target) + r"(?!\w)", norm(name)))


def drop_job_condition_facts(conditions: list[str], jobs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Extract simple conjunctive Pj requirements; never infer unknown operators."""
    levels = {job.get("job_id"): job.get("level") for job in jobs
              if isinstance(job.get("job_id"), int) and isinstance(job.get("level"), int)}
    facts: list[dict[str, Any]] = []
    seen: set[tuple[int, int]] = set()
    for condition in conditions:
        # Parentheses/OR require a full expression evaluator. Do not turn one
        # branch into an unconditional requirement.
        if any(token in condition for token in "|()"):
            continue
        for term in condition.split("&"):
            match = re.fullmatch(r"Pj>(\d+),(\d+)", term.strip())
            if match is None:
                continue
            job_id, minimum_exclusive = map(int, match.groups())
            if (job_id, minimum_exclusive) in seen:
                continue
            seen.add((job_id, minimum_exclusive))
            observed = levels.get(job_id)
            facts.append({"job_id": job_id, "level_above": minimum_exclusive,
                          "observed_level": observed,
                          "satisfied": observed > minimum_exclusive if observed is not None else None})
    return facts


def roleplay_distances(result: dict[str, Any]):
    terrain = result.get("terrain") or {}
    start = (result.get("character") or {}).get("cell")
    if (result.get("map_id") is None or terrain.get("map_id") != result.get("map_id")
            or not isinstance(terrain.get("walkable_cells"), list)
            or not isinstance(start, int) or not 0 <= start < 560):
        return {}, set(), set(), "current terrain or player cell is not confirmed"
    grid = Grid()
    walkable = {int(c) for c in terrain["walkable_cells"] if isinstance(c, int) and 0 <= c < 560}
    walkable.difference_update(roleplay_blocked(result))
    if start not in walkable:
        return {}, set(), set(), "player cell is not walkable in current terrain"
    own_id = (result.get("character") or {}).get("entity_id")
    actors = ((result.get("world") or {}).get("actors") or {}).values()
    occupied = {a.get("cell") for a in actors if isinstance(a, dict) and a.get("id") != own_id
                and a.get("alive") is not False and isinstance(a.get("cell"), int)}
    occupied.discard(start)
    floors, zones = terrain.get("movement_floors"), terrain.get("movement_zones")
    has_elevation = (isinstance(floors, list) and len(floors) == 560 and all(isinstance(v, int) for v in floors)
                     and isinstance(zones, list) and len(zones) == 560 and all(isinstance(v, int) for v in zones))
    new_movement = has_elevation and len(set(zones)) > 1
    def can_step(source: int, target: int | None) -> bool:
        if target is None or target not in walkable or target in occupied:
            return False
        if new_movement:
            delta = abs(floors[source] - floors[target])
            if (zones[source] != zones[target] and delta > 0) or (zones[source] == zones[target] == 0 and delta > 11):
                return False
        return True
    distances = {start: 0}
    todo = deque([start])
    while todo:
        here = todo.popleft()
        for cell in roleplay_neighbours(grid, here):
            if cell in distances or not can_step(here, cell):
                continue
            u, v = grid.uv(here)
            nu, nv = grid.uv(cell)
            if u != nu and v != nv:
                # Astra's role-play pathfinder requires at least one open
                # orthogonal side when crossing a diagonal corner.
                side_a, side_b = grid.from_uv(nu, v), grid.from_uv(u, nv)
                if not any(can_step(here, side) for side in (side_a, side_b)):
                    continue
            distances[cell] = distances[here] + 1
            todo.append(cell)
    return distances, walkable, occupied, None


def rank_harvest_candidates(result: dict[str, Any], candidates: list[dict[str, Any]]) -> dict[str, Any]:
    """Rank visible nodes by reachable approach distance on this exact map."""
    distances, walkable, occupied, reason = roleplay_distances(result)
    if reason:
        return {"state": "unknown", "candidates": [], "reason": reason}
    grid = Grid()
    terrain = result["terrain"]
    start = result["character"]["cell"]
    floors = terrain.get("movement_floors")
    has_floors = isinstance(floors, list) and len(floors) == 560
    ranked = []
    farm_cells = {int(cell) for cell in terrain.get("farm_cells") or () if isinstance(cell, int)}
    for candidate in candidates:
        cell = candidate.get("cell")
        if not isinstance(cell, int) or not grid.is_valid(cell):
            continue
        # Interactives can be unwalkable: the client can use them from an
        # adjacent cell. Do not treat the blocked node itself as traversable.
        approaches = [p for p in [cell, *roleplay_neighbours(grid, cell)]
                      if p in distances and (p not in farm_cells or p == start)]
        if has_floors:
            # A cliff edge can be adjacent in cell coordinates while the
            # interactable is only usable from its own level.
            approaches = [p for p in approaches if abs(floors[p] - floors[cell]) <= 11]
        fallback = False
        skill_range = candidate.get("skill_range")
        free_adjacent = any(p in walkable and p not in occupied and p not in farm_cells
                            for p in roleplay_neighbours(grid, cell))
        if (not approaches and not free_adjacent and isinstance(skill_range, int)
                and not isinstance(skill_range, bool) and skill_range > 1):
            # Astra allows the nearest reachable cell as a fallback when no
            # adjacent interactive destination exists and its distance less
            # one is within the server skill's range. This is a route hint;
            # the live harvest lifecycle still confirms the actual use.
            approaches = [p for p in distances if (p not in farm_cells or p == start)
                          and (not has_floors or abs(floors[p] - floors[cell]) <= 11)
                          and grid.distance(p, cell) - 1 <= skill_range]
            fallback = bool(approaches)
        if not approaches:
            continue
        best = min(approaches, key=lambda p: (distances[p], p))
        ranked.append({**candidate, "approach_cell": best, "path_cost": distances[best],
                       "range_fallback": fallback})
    ranked.sort(key=lambda c: (c["path_cost"], int(c.get("element_id") or 0)))
    return {"state": "ranked", "candidates": ranked, "unreachable": len(candidates) - len(ranked)}


def harvest_node_order(result: dict[str, Any], ranked: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Find a shortest open route over a small batch of verified approaches."""
    nodes = ranked[:8]
    if len(nodes) < 2:
        return nodes
    character = result["character"]
    destinations = [node["approach_cell"] for node in nodes]
    # Pin each destination to the candidate's approach cell for both ends
    # of each leg. These are path estimates. The client chooses actual feet.
    costs = []
    for node in nodes:
        source = node["approach_cell"]
        simulated = {**result, "character": {**character, "cell": source}}
        costs.append(roleplay_distances(simulated)[0])

    @lru_cache(maxsize=None)
    def route(previous: int, remaining: int) -> tuple[int, int, tuple[int, ...]]:
        best = (0, 0, ())
        for index, node in enumerate(nodes):
            if not remaining & (1 << index):
                continue
            distance = (node["path_cost"] if previous < 0
                        else costs[previous].get(destinations[index]))
            if distance is None:
                continue
            count, tail_cost, tail = route(index, remaining ^ (1 << index))
            best = min(best, (count - 1, distance + tail_cost, (index, *tail)))
        return best

    return [nodes[index] for index in route(-1, (1 << len(nodes)) - 1)[2]]


def quest_crafting_requirements(plan: dict[str, Any], inventory: dict[str, Any]) -> list[dict[str, Any]]:
    """Combine ingredients for unfinished active-step recipes before subtracting stock."""
    if inventory.get("observed") is not True:
        return []
    stock = ingredient_stock(inventory)
    totals: dict[int, dict[str, Any]] = {}
    seen: set[tuple[Any, Any, Any]] = set()
    for quest in plan.get("active_quest_plans") or ():
        for objective in quest.get("objectives") or ():
            craft = objective.get("craft") or {}
            key = (quest.get("quest_id"), quest.get("step_id"), objective.get("objective_id"))
            identified = all(isinstance(value, int) and not isinstance(value, bool) for value in key)
            if objective.get("reached") or not craft.get("inventory_observed") or (identified and key in seen):
                continue
            # Missing identities do not prove two recipes are the same
            # objective. Dropping one undercounts the delegated shopping list.
            if identified:
                seen.add(key)
            for ingredient in craft.get("ingredients") or ():
                if ingredient.get("gid") is None:
                    continue
                gid = int(ingredient["gid"])
                entry = totals.setdefault(gid, {"item_id": gid, "resource": ingredient.get("name") or str(gid),
                                                "target_quantity": 0, "recipes": []})
                entry["target_quantity"] += max(0, int(ingredient.get("needed") or 0))
                name = craft.get("name") or objective.get("description")
                if name and name not in entry["recipes"]:
                    entry["recipes"].append(name)
    for gid, entry in totals.items():
        entry["have"] = stock.get(gid, 0)
        entry["missing"] = max(0, entry["target_quantity"] - entry["have"])
    return list(totals.values())


def harvest_not_ready(item: dict[str, Any]) -> bool:
    """A stated nonzero resource state means Astra cannot collect it now."""
    state = item.get("state")
    return (isinstance(item.get("resource_id"), int) and not isinstance(item.get("resource_id"), bool)
            and item["resource_id"] > 0 and isinstance(state, int) and not isinstance(state, bool) and state != 0)


def enabled_harvest_skills(item: dict[str, Any]) -> list[dict[str, Any]]:
    """Enabled protocol instances for the actual gathering skill."""
    skill = item.get("skill_id")
    return [entry for entry in item.get("skill_instances") or ()
            if entry.get("skill_instance_uid") is not None
            and (not isinstance(skill, int) or entry.get("skill_id") == skill)]


def farming_candidates(result: dict[str, Any], resource: str | None = None, *,
                       resource_ids: list[int] | None = None) -> dict[str, Any]:
    """Rank currently visible, usable resources; never claim off-map knowledge."""
    wanted = norm(resource or "")
    job_levels = {entry.get("job_id"): entry.get("level") for entry in result.get("jobs") or ()
                  if isinstance(entry, dict) and isinstance(entry.get("job_id"), int)
                  and isinstance(entry.get("level"), int)}
    candidates = []
    level_blocked = []
    selected = None if resource_ids is None else set(resource_ids)
    for item in result.get("interactives") or ():
        resource_id = item.get("resource_id")
        if (item.get("available") is False or item.get("cell") is None
                or not isinstance(resource_id, int) or isinstance(resource_id, bool) or resource_id <= 0):
            continue
        if selected is not None and resource_id not in selected:
            continue
        # Astra's collector uses stated state 0 for an available harvestable
        # and waits for state 1 after collection. Other stated states are not
        # actionable; a missing stated record remains explicitly unknown.
        stated = item.get("state")
        if harvest_not_ready(item):
            continue
        name = str(item.get("resource_name") or item.get("name") or "")
        if wanted and not _contains_named_target(name, wanted):
            continue
        job_id, minimum = item.get("job_id"), item.get("level_min")
        if (isinstance(job_id, int) and isinstance(minimum, int)
                and job_id in job_levels and job_levels[job_id] < minimum):
            level_blocked.append({"element_id": item.get("id"), "resource_id": resource_id,
                                  "name": name or None, "job_id": job_id,
                                  "level": job_levels[job_id], "required_level": minimum})
            continue
        skills = enabled_harvest_skills(item)
        if not skills:
            continue
        candidates.append({"element_id": item.get("id"), "cell": item.get("cell"), "name": name or None, "resource_id": resource_id,
                           "job": item.get("job_name"), "level_min": item.get("level_min"), "skill_range": item.get("skill_range"),
                           "readiness": "ready" if stated == 0 and not isinstance(stated, bool) else "unknown", "protocol_state": stated,
                           "skills": [{"skill_id": entry.get("skill_id"), "name": entry.get("name_id")}
                                      for entry in skills]})
    candidates.sort(key=lambda item: (str(item.get("name") or "").casefold(), int(item["cell"])))
    return {"scope": "current_protocol_map", "requested_resource": resource, "candidates": candidates,
            "level_blocked": level_blocked,
            "reason": None if candidates else ("matching resources exceed the observed profession level" if level_blocked
                                                else "no enabled matching resource is visible on the current map")}


def well_water_candidates(result: dict[str, Any]) -> list[dict[str, Any]]:
    """Water from visible, enabled wells, excluding other water sources."""
    wells = [item for item in result.get("interactives") or ()
             if type(item.get("id")) is int and item.get("resource_id") == 311 and item.get("skill_id") == 102]
    return farming_candidates({**result, "interactives": wells})["candidates"] if wells else []


def monster_candidates(result: dict[str, Any], monster: str | None = None) -> dict[str, Any]:
    """Return only current-map groups matching an optional monster family.

    This is intentionally a fact extractor, not a battle prediction.  The
    caller must still apply ``pack_assessment`` and wait for the fight runner.
    """
    wanted = norm(monster or "")
    candidates: list[dict[str, Any]] = []
    for group in result.get("groups") or ():
        members = list(group.get("members") or ())
        names = [str(member.get("name") or "") for member in members]
        variants = {wanted}
        if len(wanted) > 3 and wanted.endswith("s"):
            variants.add(wanted[:-1])
        if wanted and not any(any(_contains_named_target(name, variant) for variant in variants) for name in names):
            continue
        if group.get("entity_id") is None or group.get("cell") is None:
            continue
        candidates.append({"entity_id": group.get("entity_id"), "cell": group.get("cell"),
                           "members": members, "names": names,
                           "total_level": sum(int(member["level"]) for member in members
                                              if member.get("level") is not None) or None})
    candidates.sort(key=lambda entry: (int(entry.get("total_level") or 10**6), int(entry["entity_id"])))
    return {"scope": "current_protocol_map", "requested_monster": monster,
            "candidates": candidates,
            "reason": None if candidates else "no matching monster group is visible on the current map"}


def monster_signature(group: dict[str, Any]) -> str:
    """Stable pack identity across short-lived role-play entity IDs."""
    members = group.get("members") or ()
    values = [f"{member.get('monster_id', '?')}:{str(member.get('name') or '').casefold()}"
              for member in members]
    return "|".join(sorted(values)) or "unknown-pack"


def potential_drop_packs(groups: list[dict[str, Any]], source_ids: set[int]) -> list[dict[str, Any]]:
    """Use known item sources when present; eligibility conditions remain unknown."""
    if not source_ids:
        return groups
    return [group for group in groups if any(member.get("monster_id") in source_ids
                                               for member in group.get("members") or ())]


def remember_farming_map(job_spec: dict[str, Any], result: dict[str, Any], candidates: dict[str, Any]) -> dict[str, Any]:
    """Persist a compact observed-map fact for weighted regional routing."""
    map_id = result.get("map_id")
    if map_id is None:
        return {}
    memory = job_spec.setdefault("map_memory", {})
    entry = memory.setdefault(str(int(map_id)), {})
    # The planner may inspect the same map many times while harvesting or
    # waiting for input. Count a visit only on a map transition, not on every
    # planning pass; otherwise routing weights depend on polling frequency.
    previous_map = job_spec.get("last_observed_farming_map")
    visited = int(entry.get("visited", 0)) + (previous_map != int(map_id))
    job_spec["last_observed_farming_map"] = int(map_id)
    entry.update({
        "seen_at": int(__import__("time").time()),
        "visited": visited,
        "ready_count": len(candidates.get("candidates") or ()),
        "target_kind": job_spec.get("target_kind", "resource"),
    })
    if job_spec.get("target_kind") == "resource":
        entry["resource"] = job_spec.get("resource")
    else:
        entry["monster"] = job_spec.get("monster")
    return entry


def rank_farming_maps(map_ids: set[int], current_map_id: int | None, job_spec: dict[str, Any]) -> list[int]:
    """Rank a finite region without inventing terrain or resource spawns.

    Known ready sightings come first.  Among ties, least-recently visited and
    never-observed maps win, which is the useful anti-loop behaviour from
    Astra's regional farming runner.  The server subsequently discards maps
    with no legal world-graph route.
    """
    memory = job_spec.get("map_memory") or {}

    def score(map_id: int) -> tuple[int, int, int, int]:
        entry = memory.get(str(int(map_id))) or {}
        ready = int(entry.get("ready_count") or 0)
        seen = int(entry.get("seen_at") or 0)
        visited = int(entry.get("visited") or 0)
        # Negative values produce descending resource priority while leaving
        # unexplored/old maps ahead of recently revisited empty maps.
        return (-ready, 0 if not seen else 1, seen, visited)

    return sorted((int(map_id) for map_id in map_ids if current_map_id is None or int(map_id) != int(current_map_id)), key=score)


def quest_preparation(quest_plan: dict[str, Any]) -> dict[str, Any]:
    """Flatten verified quest needs into a safe, compact planner view."""
    actions: list[dict[str, Any]] = []
    for quest in quest_plan.get("active_quest_plans") or ():
        missing = list(quest.get("missing") or ())
        if missing:
            actions.append({"kind": "obtain_items", "quest_id": quest.get("quest_id"),
                            "quest": quest.get("quest"), "missing": missing})
            continue
        for objective in quest.get("objectives") or ():
            if objective.get("reached"):
                continue
            actions.append({"kind": "objective", "quest_id": quest.get("quest_id"), "quest": quest.get("quest"),
                            "objective": objective.get("description"), "map_id": objective.get("map_id"),
                            "coords": objective.get("coords"), "type": objective.get("type_name")})
            break
    return {"source": quest_plan.get("source"), "actions": actions}


def pack_assessment(character: dict[str, Any] | None, group: dict[str, Any], *,
                    max_total_level: int | None = None, limit_group_level: bool = True,
                    include_health_risk: bool = True, fight_hp_percent: int = 100) -> dict[str, Any]:
    """Report transparent pack facts and only a coarse risk tier.

    Without monster spells/resistances or an in-fight snapshot, a claim that a
    pack is beatable would be fiction.  ``unknown`` is deliberate.
    """
    character = character or {}
    members = list(group.get("members") or ())
    levels = [int(member["level"]) for member in members if member.get("level") is not None]
    total = sum(levels) if levels else None
    own_level = character.get("level")
    hp, hp_max = character.get("hp"), character.get("hp_max")
    hp_ratio = round(float(hp) / float(hp_max), 3) if isinstance(hp, (int, float)) and isinstance(hp_max, (int, float)) and hp_max > 0 else None
    tier, reason = "unknown", "combat stats/spells are incomplete"
    if own_level is not None and total is not None:
        # This is a gate for human/LLM attention, not a win prediction.
        ratio = total / max(1, int(own_level))
        if include_health_risk and hp_ratio is not None and hp_ratio < 0.45:
            tier, reason = "high_risk", "current health is below 45%"
        elif limit_group_level and (total > max_total_level if max_total_level is not None else ratio > 2.0):
            tier, reason = "high_risk", "combined monster level exceeds twice character level"
        elif ratio <= 1.25 and (hp_ratio is None or hp_ratio >= 0.75):
            tier, reason = "review", "level/health gate is favourable; inspect live fight stats before attacking"
        else:
            tier, reason = "review", "requires a live fight-stat assessment"
    can_engage, readiness_reason = engagement_health(character, fight_hp_percent=fight_hp_percent)
    return {"entity_id": group.get("entity_id"), "cell": group.get("cell"), "members": len(members),
            "member_levels": levels, "total_level": total, "character_level": own_level,
            "health_ratio": hp_ratio, "full_health_required": fight_hp_percent == 100, "fight_ready": can_engage,
            "fight_readiness_reason": readiness_reason,
            "risk": tier, "reason": reason}
