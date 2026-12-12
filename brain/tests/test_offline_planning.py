from dofus_brain.world.offline_planning import (
    farming_candidates, monster_candidates, pack_assessment, quest_preparation,
    monster_signature, rank_farming_maps, remember_farming_map, well_water_candidates,
)


def test_quest_crafting_requirements_add_shared_ingredients_then_subtract_inventory():
    from dofus_brain.world.offline_planning import quest_crafting_requirements
    def craft(oid, ingredients, reached=False):
        return {"objective_id": oid, "reached": reached, "craft": {"name": str(oid), "inventory_observed": True,
                "ingredients": [{"gid": gid, "name": name, "needed": count} for gid, name, count in ingredients]}}
    plan = {"active_quest_plans": [
        {"quest_id": 1, "step_id": 1, "objectives": [craft(10, [(1, "Wheat", 4), (2, "Fish", 4)]),
                                                       craft(11, [(1, "Wheat", 3)]),
                                                       craft(12, [(2, "Fish", 99)], reached=True)]},
    ]}
    inventory = {"observed": True, "objects": [{"gid": 1, "quantity": 2}, {"gid": 2, "quantity": 1}]}
    items = {item["item_id"]: item for item in quest_crafting_requirements(plan, inventory)}
    assert (items[1]["target_quantity"], items[1]["have"], items[1]["missing"]) == (7, 2, 5)
    assert (items[2]["target_quantity"], items[2]["missing"]) == (4, 3)
    assert quest_crafting_requirements(plan, {"observed": False}) == []


def test_unidentified_crafting_objectives_are_not_deduplicated():
    from dofus_brain.world.offline_planning import quest_crafting_requirements
    recipe = lambda needed: {"craft": {"inventory_observed": True,
        "ingredients": [{"gid": 1, "needed": needed}]}}
    plan = {"active_quest_plans": [{"quest_id": 1, "step_id": 2,
                                    "objectives": [recipe(2), recipe(3)]}]}
    requirement = quest_crafting_requirements(plan, {"observed": True, "objects": []})[0]
    assert requirement["target_quantity"] == 5


def test_farming_candidates_only_uses_visible_enabled_protocol_resources():
    result = {"interactives": [
        {"id": 1, "cell": 42, "name": "Blé", "resource_id": 289, "available": True, "skill_instances": [{"skill_id": 1, "skill_instance_uid": 9}]},
        {"id": 2, "cell": 43, "name": "Blé", "resource_id": 289, "available": False, "skill_instances": [{"skill_instance_uid": 10}]},
        {"id": 3, "cell": 44, "name": "Atelier", "available": True, "skill_instances": [{"skill_id": 12, "skill_instance_uid": 11}]},
    ]}
    candidate = farming_candidates(result, "blé")["candidates"][0]
    assert candidate["element_id"] == 1
    assert candidate["readiness"] == "unknown"  # on-map does not prove the node has respawned
    assert candidate["protocol_state"] is None
    assert farming_candidates(result, "ble")["candidates"][0]["element_id"] == 1
    assert [item["element_id"] for item in farming_candidates(result)["candidates"]] == [1]
    result["interactives"].append({"id": 4, "cell": 45, "name": "Sable", "resource_id": 999,
                                   "available": True, "skill_instances": [{"skill_instance_uid": 12}]})
    assert [item["element_id"] for item in farming_candidates(result, "ble")["candidates"]] == [1]


def test_well_water_candidates_skip_depleted_wells_and_other_water_sources():
    well = {"id": 1, "cell": 42, "resource_id": 311, "skill_id": 102, "state": 0,
            "available": True, "skill_instances": [{"skill_id": 102, "skill_instance_uid": 9}]}
    result = {"interactives": [
        well,
        {**well, "id": 2, "state": 2},
        {**well, "id": 3, "skill_id": 999},
        {**well, "id": 4, "available": False},
    ]}
    assert [node["element_id"] for node in well_water_candidates(result)] == [1]


def test_farming_candidates_skip_depleted_stated_elements():
    def node(ident, state):
        return {"id": ident, "cell": ident, "name": "Blé", "resource_id": 289,
                "state": state, "available": True, "skill_instances": [{"skill_instance_uid": ident}]}
    result = {"interactives": [node(1, 0), node(2, 1), node(3, 2), node(4, None)]}
    candidates = farming_candidates(result, "blé")["candidates"]
    assert [(item["element_id"], item["readiness"]) for item in candidates] == [(1, "ready"), (4, "unknown")]


def test_harvestable_requires_the_enabled_instance_of_its_own_skill():
    node = {"id": 1, "cell": 1, "name": "Blé", "resource_id": 289, "skill_id": 68,
            "available": True, "skill_instances": [{"skill_id": 68, "skill_instance_uid": None},
                                                    {"skill_id": 99, "skill_instance_uid": 100}]}
    assert farming_candidates({"interactives": [node]}, "blé")["candidates"] == []
    node["skill_instances"][0]["skill_instance_uid"] = 101
    skills = farming_candidates({"interactives": [node]}, "blé")["candidates"][0]["skills"]
    assert [skill["skill_id"] for skill in skills] == [68]


def test_monster_candidates_filter_by_live_member_name():
    result = {"groups": [
        {"entity_id": -1, "cell": 42, "members": [{"name": "Tofu", "level": 2}]},
        {"entity_id": -2, "cell": 43, "members": [{"name": "Boufton", "level": 3}]},
    ]}
    assert [entry["entity_id"] for entry in monster_candidates(result, "tofu")["candidates"]] == [-1]
    assert monster_signature(result["groups"][0]) == "?:tofu"
    result["groups"].append({"entity_id": -3, "cell": 44, "members": [{"name": "Tofu Chimérique", "level": 2}]})
    assert [entry["entity_id"] for entry in monster_candidates(result, "tofu chimerique")["candidates"]] == [-3]
    result["groups"].append({"entity_id": -4, "cell": 45, "members": [{"name": "Tofurby", "level": 2}]})
    assert {entry["entity_id"] for entry in monster_candidates(result, "tofu")["candidates"]} == {-1, -3}


def test_harvest_filters_known_insufficient_profession_but_keeps_unknown():
    node = {"id": 1, "cell": 42, "resource_name": "Blé", "resource_id": 289,
            "job_id": 28, "level_min": 10, "available": True,
            "skill_instances": [{"skill_id": 1, "skill_instance_uid": 9}]}
    result = {"interactives": [node], "jobs": [{"job_id": 28, "level": 9}]}
    blocked = farming_candidates(result)
    assert blocked["candidates"] == []
    assert blocked["level_blocked"][0]["required_level"] == 10
    assert "profession level" in blocked["reason"]
    result["jobs"][0]["level"] = 10
    assert len(farming_candidates(result)["candidates"]) == 1
    result["jobs"] = []
    assert len(farming_candidates(result)["candidates"]) == 1


def test_harvest_path_respects_asset_movement_zones_and_elevation():
    from dofus_brain.game.grid import Grid
    from dofus_brain.world.offline_planning import rank_harvest_candidates
    grid = Grid(); start = 100; u, v = grid.uv(start)
    middle, target = grid.from_uv(u + 1, v), grid.from_uv(u + 2, v)
    floors, zones = [0] * 560, [0] * 560
    floors[middle], zones[middle] = 1, 1
    terrain = {"map_id": 42, "walkable_cells": [start, middle],
               "movement_floors": floors, "movement_zones": zones}
    result = {"map_id": 42, "character": {"cell": start}, "terrain": terrain}
    nodes = [{"element_id": 1, "cell": target}]
    assert rank_harvest_candidates(result, nodes)["candidates"] == []
    floors[middle] = 0
    assert rank_harvest_candidates(result, nodes)["candidates"][0]["approach_cell"] == middle


def test_harvest_batch_minimizes_total_walking_instead_of_taking_nearest_first():
    from dofus_brain.game.grid import Grid
    from dofus_brain.world.offline_planning import harvest_node_order

    grid = Grid()
    start = 286
    u, v = grid.uv(start)
    cells = {offset: grid.from_uv(u + offset, v) for offset in range(-2, 5)}
    result = {"map_id": 42, "character": {"cell": start},
              "terrain": {"map_id": 42, "walkable_cells": list(cells.values())}}
    ranked = [{"element_id": index, "approach_cell": cells[offset], "path_cost": abs(offset)}
              for index, offset in enumerate((1, -2, 4))]
    assert [node["element_id"] for node in harvest_node_order(result, ranked)] == [1, 0, 2]


def test_harvest_does_not_count_adjacency_across_a_cliff():
    from dofus_brain.world.offline_planning import rank_harvest_candidates

    upper, lower, mineral = 101, 114, 100
    floors, zones = [0] * 560, [0] * 560
    floors[lower] = floors[mineral] = -100
    zones[lower] = zones[mineral] = 1
    terrain = {"map_id": 42, "walkable_cells": [upper, lower, mineral],
               "movement_floors": floors, "movement_zones": zones, "farm_cells": [mineral]}
    result = {"map_id": 42, "character": {"cell": upper}, "terrain": terrain}
    nodes = [{"element_id": 1, "cell": mineral}]
    assert rank_harvest_candidates(result, nodes)["candidates"] == []
    result["character"]["cell"] = lower
    assert rank_harvest_candidates(result, nodes)["candidates"][0]["approach_cell"] == lower


def test_harvest_approach_does_not_treat_farm_cells_as_standing_positions():
    from dofus_brain.game.grid import Grid
    from dofus_brain.world.offline_planning import rank_harvest_candidates
    grid = Grid(); start = 100; u, v = grid.uv(start)
    middle, target = grid.from_uv(u + 1, v), grid.from_uv(u + 2, v)
    terrain = {"map_id": 42, "walkable_cells": [start, middle, target], "farm_cells": [middle, target]}
    result = {"map_id": 42, "character": {"cell": start}, "terrain": terrain}
    nodes = [{"element_id": 1, "cell": target}]
    assert rank_harvest_candidates(result, nodes)["candidates"] == []
    terrain["farm_cells"] = [target]
    assert rank_harvest_candidates(result, nodes)["candidates"][0]["approach_cell"] == middle


def test_harvest_uses_known_long_skill_range_only_as_fallback():
    from dofus_brain.game.grid import Grid
    from dofus_brain.world.offline_planning import rank_harvest_candidates
    grid = Grid(); start = 100; u, v = grid.uv(start)
    target = grid.from_uv(u + 4, v)
    result = {"map_id": 42, "character": {"cell": start},
              "terrain": {"map_id": 42, "walkable_cells": [start]}}
    base = {"element_id": 1, "cell": target}
    assert not rank_harvest_candidates(result, [base])["candidates"]
    assert not rank_harvest_candidates(result, [{**base, "skill_range": 2}])["candidates"]
    match = rank_harvest_candidates(result, [{**base, "skill_range": 3}])["candidates"][0]
    assert match["approach_cell"] == start and match["range_fallback"] is True
    # A free adjacent cell exists but is isolated by terrain. Astra does not
    # treat that as the no-approach-cell case for its range fallback.
    isolated = grid.from_uv(u + 3, v)
    result["terrain"]["walkable_cells"].append(isolated)
    assert not rank_harvest_candidates(result, [{**base, "skill_range": 3}])["candidates"]


def test_installed_harvest_skill_range_reaches_candidate_ranking():
    from dofus_brain.game.grid import Grid
    from dofus_brain.world.map_data import GameDataProvider
    from dofus_brain.world.offline_planning import farming_candidates, rank_harvest_candidates
    provider = GameDataProvider()
    tables = {"interactives": {}, "skills": {8: {"gatheredRessourceItem": 42,
              "parentJobId": 3, "range": 10}}, "items": {42: {"nameId": 1}},
              "jobs": {3: {"nameId": 2}}}
    provider._table = lambda name: tables.get(name, {})
    provider._texts = lambda: {1: "Fish", 2: "Fisher"}
    grid = Grid(); start = 100; u, v = grid.uv(start)
    target = grid.from_uv(u + 4, v)
    node = {"id": 9, "cell": target, "available": True,
            "skill_instances": [{"skill_id": 8, "skill_instance_uid": 99}]}
    node.update(provider.describe_interactive(9, skills=[8]))
    result = {"map_id": 1, "character": {"cell": start}, "interactives": [node],
              "terrain": {"map_id": 1, "walkable_cells": [start]}}
    candidates = farming_candidates(result)["candidates"]
    assert candidates[0]["skill_range"] == 10
    assert rank_harvest_candidates(result, candidates)["candidates"][0]["range_fallback"] is True


def test_harvest_path_consumes_serialized_live_actor_and_obstacle_state():
    from dofus_brain.game.grid import Grid
    from dofus_brain.world.offline_planning import rank_harvest_candidates
    from dofus_brain.world.state import WorldState
    grid = Grid(); start = 100; u, v = grid.uv(start)
    middle, target = grid.from_uv(u + 1, v), grid.from_uv(u + 2, v)
    result = {"map_id": 42, "character": {"cell": start, "entity_id": 1},
              "terrain": {"map_id": 42, "walkable_cells": [start, middle]},
              "map_events": [{"kind": "map_snapshot", "map_id": 42, "actors": [
                  {"entity_id": 2, "kind": "npc", "cell": middle}]}]}
    result["world"] = WorldState.from_scan(result).to_json()
    node = [{"element_id": 9, "cell": target}]
    assert rank_harvest_candidates(result, node)["candidates"] == []
    result["map_events"][0]["actors"] = []
    result["map_events"].append({"kind": "obstacle_update", "obstacles": [{"cell": middle, "closed": True}]})
    result["world"] = WorldState.from_scan(result).to_json()
    assert rank_harvest_candidates(result, node)["candidates"] == []
    result["map_events"][-1]["obstacles"][0]["closed"] = False
    assert rank_harvest_candidates(result, node)["candidates"][0]["approach_cell"] == middle


def test_regional_memory_prefers_known_ready_maps_then_unseen_maps():
    spec = {"target_kind": "resource", "resource": "blé", "map_memory": {}}
    remember_farming_map(spec, {"map_id": 2}, {"candidates": [{"element_id": 1}]})
    remember_farming_map(spec, {"map_id": 3}, {"candidates": []})
    assert rank_farming_maps({1, 2, 3}, None, spec) == [2, 1, 3]


def test_regional_memory_counts_visits_not_repeated_planning_passes():
    spec = {"target_kind": "resource", "map_memory": {}}
    for _ in range(5):
        remember_farming_map(spec, {"map_id": 2}, {"candidates": []})
    assert spec["map_memory"]["2"]["visited"] == 1
    remember_farming_map(spec, {"map_id": 3}, {"candidates": []})
    remember_farming_map(spec, {"map_id": 2}, {"candidates": []})
    assert spec["map_memory"]["2"]["visited"] == 2


def test_quest_preparation_prefers_confirmed_missing_items():
    plan = {"source": "test", "active_quest_plans": [{"quest_id": 1, "quest": "Milk", "missing": [{"item": "Milk", "missing": 1}], "objectives": []}]}
    assert quest_preparation(plan)["actions"][0]["kind"] == "obtain_items"


def test_pack_assessment_never_claims_a_win():
    assessment = pack_assessment({"level": 10, "hp": 100, "hp_max": 100}, {"entity_id": -1, "cell": 3, "members": [{"level": 5}]})
    assert assessment["risk"] == "review"
    assert "inspect" in assessment["reason"]
    assert assessment["fight_ready"] is True


def test_pack_assessment_requires_protocol_confirmed_full_health():
    assessment = pack_assessment({"level": 10, "hp": 70, "hp_max": 100}, {"entity_id": -1, "cell": 3, "members": []})
    assert assessment["fight_ready"] is False
    assert "not at full health" in assessment["fight_readiness_reason"]


def test_scouting_at_low_hp_keeps_the_full_health_attack_requirement():
    character = {"level": 60, "hp": 20, "hp_max": 100}
    group = {"entity_id": -1, "cell": 3, "members": [{"level": 25}]}
    assert pack_assessment(character, group)["risk"] == "high_risk"
    scouted = pack_assessment(character, group, include_health_risk=False)
    assert scouted["risk"] != "high_risk"
    assert not scouted["fight_ready"]
    group["members"][0]["level"] = 121
    assert pack_assessment(character, group, include_health_risk=False)["risk"] == "high_risk"


def test_pack_assessment_waits_when_health_is_unknown():
    assessment = pack_assessment({"level": 10}, {"entity_id": -1, "cell": 3, "members": [{"level": 5}]})
    assert assessment["fight_ready"] is False
    assert "protocol-confirmed health" in assessment["fight_readiness_reason"]
def test_drop_source_filter_keeps_only_packs_with_a_known_source():
    from dofus_brain.world.offline_planning import potential_drop_packs
    packs = [{"entity_id": 1, "members": [{"monster_id": 10}]},
             {"entity_id": 2, "members": [{"monster_id": 11}, {"monster_id": 12}]}]
    assert [pack["entity_id"] for pack in potential_drop_packs(packs, {12})] == [2]
    assert potential_drop_packs(packs, set()) == packs

def test_drop_profession_facts_only_use_simple_conjunctions_and_live_levels():
    from dofus_brain.world.offline_planning import drop_job_condition_facts
    facts = drop_job_condition_facts(["Pj>41,0&CU>0", "(Pj>42,5|CU>0)", "Pj>43,10"],
                                     [{"job_id": 41, "level": 1}])
    assert facts == [{"job_id": 41, "level_above": 0, "observed_level": 1, "satisfied": True},
                     {"job_id": 43, "level_above": 10, "observed_level": None, "satisfied": None}]
