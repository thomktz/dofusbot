from dofus_brain.world.quest_preparation_phase import (
    guide_workshop_room, ingredient_source_passages, preparation_phase, prerequisite_craft_step, recipe_market_requirements,
)
from dofus_brain.world.orchestrator import LocalWorldOrchestrator


def test_guide_workshop_room_resolves_only_the_matching_coordinate_and_recipe():
    from types import SimpleNamespace

    rooms = {1: {"x": 2, "y": -16, "world_map": 1},
             2: {"x": 2, "y": -16, "world_map": -1},
             3: {"x": 3, "y": -15, "world_map": -1},
             4: {"x": 2, "y": -16, "world_map": -1}}
    edges = [SimpleNamespace(direction=255, skill_id=184, to_map_id=gid) for gid in (2, 3)]
    sections = ["[2,-16] Parlez à Oli Venders. Entrez dans l'Atelier des sculpteurs. "
                "Utilisez un établi pour fabriquer un Corps de Quintaine. Ensuite, allez en [3,-15]."]
    def room(name, known=()):
        return guide_workshop_room(1, name, sections, rooms.get, lambda _: edges, known)

    assert room("Corps de Quintaine") == 2
    assert room("Quintaine") is None
    edges.append(SimpleNamespace(direction=255, skill_id=184, to_map_id=4))
    assert room("Corps de Quintaine") is None
    assert room("Corps de Quintaine", [4]) == 4


def test_nested_craft_reserves_parent_inputs_and_replans_after_inventory_updates():
    phase = {"recipe": {"result_id": 1}, "requirements": [
        {"item_id": 2, "target_quantity": 1}, {"item_id": 3, "target_quantity": 1},
    ]}
    recipe = {"result_id": 3, "skill_id": 32, "job_id": 24, "level": 1,
              "ingredients": [{"gid": 2, "quantity": 10}]}
    result = {"inventory": {"observed": True, "objects": [{"gid": 2, "quantity": 6}]},
              "jobs": [{"job_id": 24, "level": 10}]}
    def plan():
        return prerequisite_craft_step(phase, result, {3: recipe}.get, lambda ids: {2: {(24, 1)}})

    assert plan() == {"kind": "gather", "item_id": 2, "target_quantity": 11}
    result["inventory"]["objects"][0]["quantity"] = 11
    assert plan() == {"kind": "craft", "item_id": 3, "recipe": recipe}
    result["jobs"][0]["level"] = 0
    assert plan() is None
    result["jobs"][0]["level"] = 10
    result["inventory"]["objects"].append({"gid": 3, "quantity": 1})
    assert plan() is None


def test_nested_craft_does_not_follow_recipe_cycles():
    phase = {"recipe": {"result_id": 1}, "requirements": [{"item_id": 2, "target_quantity": 1}]}
    recipes = {gid: {"result_id": gid, "skill_id": 32, "job_id": 24, "level": 1,
                     "ingredients": [{"gid": used, "quantity": 1}]}
               for gid, used in ((2, 3), (3, 2))}
    result = {"inventory": {"observed": True}, "jobs": [{"job_id": 24, "level": 10}]}
    assert prerequisite_craft_step(phase, result, recipes.get, lambda ids: {}) is None


def test_purchasable_recipe_input_does_not_inherit_the_next_guide_stop():
    phase = {"requirements": [{"item_id": 16490, "resource": "Planche Contreplaquée",
                               "target_quantity": 1, "have": 0, "missing": 1}]}
    sections = ["[4,-19] Acceptez la quête. Vérifiez que vous avez ou achetez : 1 Planche Contreplaquée. "
                "Ensuite, allez en [7,-16] pour fabriquer une quintaine."]
    assert list(ingredient_source_passages(sections, ["Planche Contreplaquée"])) == [
        "Vérifiez que vous avez ou achetez : 1 Planche Contreplaquée."]
    result = {"jobs": [{"job_id": 2, "level": 15}]}
    recipe = lambda gid: {"job_id": 2, "level": 20}
    catalog = lambda gid: {"category_id": 2}
    assert recipe_market_requirements(phase, result, sections, recipe, catalog)[0]["quantity"] == 1
    shop = ["Achetez une Planche Contreplaquée à l'épicerie [2,-4]."]
    assert recipe_market_requirements(phase, result, shop, recipe, catalog) == []
    result["jobs"][0]["level"] = 20
    assert recipe_market_requirements(phase, result, sections, recipe, catalog) == []


def test_missing_ingredient_sources_take_priority_over_long_recipe_lists():
    from dofus_brain.world.orchestrator import guide_preparation_excerpt
    sections = ["Recipe: Blé and Lailait " + "filler " * 500,
                "Visit the tavern [0,-3] to acheter du Lailait.",
                "Grobid sells Lailait for 4 kamas."]
    result = guide_preparation_excerpt(sections, [{"resource": "Blé", "missing": 0},
                                                  {"resource": "Lailait", "missing": 1}])
    assert "[0,-3]" in result and "Grobid" in result


def test_guide_destination_uses_source_instruction_and_region_not_quest_start():
    from types import SimpleNamespace
    from dofus_brain.server import Hub
    hub = object.__new__(Hub)
    hub._game_data = SimpleNamespace(region_scope=lambda area: {"map_ids": [10, 11]})
    hub._map_assets = SimpleNamespace(positions_at=lambda x, y: {
        (1, -2): [(10, {"world_map": 2})], (0, -3): [(11, {"world_map": 2}), (99, {"world_map": 1})]
    }.get((x, y), []))
    hub._world_routes = SimpleNamespace(zones=lambda mid: {1})
    run = SimpleNamespace(job_spec={"quest_preparation_phase": {"requirements": [{"resource": "Lailait", "missing": 1}]},
        "guide_context": {"guide": {"sections": ["Start [1,-2]. À prévoir : Lailait.",
                            "Go [0,-3] pour acheter du Lailait."]}}})
    result = hub._guide_resource_destinations(run, {"map_position": {"area_name": "Incarnam"}})
    assert [item["map_id"] for item in result] == [11]


def recipe_plan():
    return {"active_quest_plans": [{"quest_id": 2512, "quest": "Le métier des aventuriers", "step_id": 3193,
        "objectives": [{"objective_id": 19260, "description": "Fabriquer 1 Bouillon de Chair", "reached": False,
            "craft": {"result_id": 16670, "name": "Bouillon de Chair", "job_id": 41, "skill_id": 134,
                      "inventory_observed": True, "ingredients": [{"gid": 16663, "name": "Viande Intangible", "needed": 1}]}}]}]}


def test_preparation_retains_parent_recipe_and_checks_confirmed_inventory():
    inventory = {"observed": True, "objects": []}
    phase = preparation_phase(recipe_plan(), inventory)
    assert phase["mode"] == "llm" and phase["quest_id"] == 2512
    assert phase["recipe"]["skill_id"] == 134 and phase["requirements"][0]["missing"] == 1
    phase["read_actions"] = ["observe_world"]
    assert preparation_phase(recipe_plan(), {"observed": False}, phase) == phase
    assert preparation_phase(recipe_plan(), {"observed": True, "objects": [{"gid": 16663, "quantity": 1}]}, phase) is None


def test_preparation_stops_when_parent_step_advances_but_not_for_missing_data():
    from dofus_brain.world.quest_preparation_phase import parent_step_advanced
    inventory = {"observed": True, "objects": []}
    phase = preparation_phase(recipe_plan(), inventory)
    assert phase["step_id"] == 3193
    changed = recipe_plan()
    changed["active_quest_plans"][0]["step_id"] = 3194
    changed["active_quest_plans"][0]["objectives"] = []
    assert preparation_phase(changed, inventory, phase) is None
    assert preparation_phase({"active_quest_plans": []}, inventory, phase) == phase
    assert parent_step_advanced(phase, {"active": [{"quest_id": 2512, "step_id": 3194}]})
    assert not parent_step_advanced(phase, {"active": [{"quest_id": 2512, "step_id": None}]})
    assert not parent_step_advanced(phase, {"active": []})
    assert parent_step_advanced(phase, {"completed": [{"quest_id": 2512}], "active": []})
    assert not parent_step_advanced(phase, {"completed": [{"quest_id": 2512}],
                                           "active": [{"quest_id": 2512, "step_id": 3193}]})
    assert not parent_step_advanced(phase, {"completed": [{"quest_id": 500}], "active": []})


def test_missing_live_objective_preserves_preparation_until_it_reappears():
    inventory = {"observed": True, "objects": []}
    plan = recipe_plan()
    phase = preparation_phase(plan, inventory)
    plan["active_quest_plans"][0]["objectives"][0]["protocol_observed"] = False
    waiting = preparation_phase(plan, inventory, phase)
    assert waiting["awaiting_objective"] is True
    assert waiting["objective_id"] == phase["objective_id"]
    assert waiting["requirements"] == phase["requirements"]
    plan["active_quest_plans"][0]["objectives"][0]["protocol_observed"] = True
    resumed = preparation_phase(plan, inventory, waiting)
    assert not resumed.get("awaiting_objective")
    assert resumed["objective_id"] == phase["objective_id"]


def test_legacy_hunt_selects_quest_requiring_its_item():
    plan = recipe_plan()
    other = {"quest_id": 1, "step_id": 2, "objectives": [{"objective_id": 3, "craft": {
        "name": "Bread", "inventory_observed": True, "ingredients": [{"gid": 289, "needed": 2}]}}]}
    plan["active_quest_plans"].insert(0, other)
    phase = preparation_phase(plan, {"observed": True, "objects": []}, {"target_item_id": 16663})
    assert phase["quest_id"] == 2512 and phase["requirements"][0]["item_id"] == 16663


def test_preparation_skips_satisfied_and_future_recipes_to_find_missing_active_recipe():
    plan = recipe_plan()
    objectives = plan["active_quest_plans"][0]["objectives"]
    objectives.insert(0, {"objective_id": 1, "protocol_observed": True, "craft": {
        "name": "Bread", "inventory_observed": True,
        "ingredients": [{"gid": 289, "needed": 2}]}})
    objectives.insert(1, {"objective_id": 2, "protocol_observed": False, "craft": {
        "name": "Future recipe", "inventory_observed": True,
        "ingredients": [{"gid": 999, "needed": 1}]}})
    phase = preparation_phase(plan, {"observed": True, "objects": [{"gid": 289, "quantity": 2}]})
    assert phase["objective_id"] == 19260
    assert phase["requirements"][0]["item_id"] == 16663


def test_compact_guide_prioritizes_missing_ingredient_over_nearby_npc():
    phase = preparation_phase(recipe_plan(), {"observed": True, "objects": []})
    knowledge = {"quest_preparation_phase": phase, "loaded_quest_guide": {"guide": {"sections": [
        "Nearby NPC " + "irrelevant " * 300,
        "For Viande Intangible equip the hunting knife and fight monsters.",
    ]}}}
    context = LocalWorldOrchestrator._compact_retry_context({"actors": [{"name": "Nearby NPC"}]}, knowledge)
    assert "equip the hunting knife" in context["guide_excerpt"]
    assert context["quest_preparation_phase"]["recipe"]["job_id"] == 41


def test_compact_context_keeps_observed_ingredient_sources():
    sources = [{"item_id": 1782, "resource": "Goujon", "maps": [{"map_id": 153878785}]}]
    context = LocalWorldOrchestrator._compact_retry_context({}, {"observed_ingredient_sources": sources})
    assert context["observed_ingredient_sources"] == sources


def test_recipe_preparation_progresses_from_missing_to_workshop_using_live_evidence():
    from dofus_brain.world.quest_execution import QuestExecutor
    from dofus_brain.world.state import Interactive, WorldState
    plan = recipe_plan()
    objective = plan["active_quest_plans"][0]["objectives"][0]
    objective["type_id"] = 17
    objective["craft"]["ingredients"][0].update(quantity=1, missing=1)
    state = WorldState.empty(); state.map_id = 42
    executor = QuestExecutor()
    assert executor.next_step(plan, state).state == "needs_preparation"
    state.interactives[9] = Interactive(9, 100, None, None, True, [45], {}, {
        "resource_id": 16663, "skill_instances": [{"skill_id": 45, "skill_instance_uid": 500}]})
    gather = executor.next_step(plan, state)
    assert gather.state == "gather" and gather.intent.args == {"element_id": 9}
    phase = preparation_phase(plan, {"observed": True, "objects": []})
    assert phase["requirements"][0]["missing"] == 1
    assert preparation_phase(plan, {"observed": True, "objects": [{"gid": 16663, "quantity": 1}]}, phase) is None
    # As in a fresh quest plan, the recipe's missing counts follow the new inventory.
    objective["craft"]["ingredients"][0]["missing"] = 0
    state.interactives[10] = Interactive(10, 101, None, None, True, [134], {}, {
        "skill_instances": [{"skill_id": 134, "skill_instance_uid": 501}]})
    workshop = executor.next_step(plan, state)
    assert workshop.state == "open_workshop" and workshop.intent.args == {"element_id": 10}


def test_quest_recipe_pipeline_replans_from_inventory_and_waits_for_quest_confirmation():
    from dofus_brain.world.craft_queue import craft_objective_confirmed, plan_craft_queue
    from dofus_brain.world.quest_execution import QuestExecutor
    from dofus_brain.world.quest_planner import QuestPlanner
    from dofus_brain.world.state import Interactive, WorldState

    class Data:
        def quest_info(self, quest_id, step_id):
            return {"name": "Bread", "step_id": step_id}
        def quest_graph(self, quest_id):
            return {}
        def recipe_info(self, result_id):
            return {"result_id": result_id, "name": "Bread", "skill_id": 27,
                    "ingredients": [{"gid": 289, "name": "Wheat", "quantity": 4}]}
    class Guides:
        def resolve(self, quest_id, name):
            return {"found": False}
    quests = {"active": [{"quest_id": 42, "step_id": 7, "objectives": [{
        "objective_id": 9, "type_id": 17, "reached": False,
        "parameters": {"parameter0": 468, "parameter1": 1}}]}], "completed": []}
    inventory = {"observed": True, "objects": [{"gid": 289, "quantity": 1, "position": 63}]}
    planner, executor = QuestPlanner(Data(), Guides()), QuestExecutor()
    state = WorldState.empty(); state.map_id = 42
    plan = planner.plan({"quests": quests, "inventory": inventory})
    assert plan_craft_queue(plan, inventory)["requirements"][0]["missing"] == 3
    assert executor.next_step(plan, state).state == "needs_preparation"
    state.interactives[70] = Interactive(70, 100, None, None, True, [45], {}, {
        "resource_id": 289, "skill_instances": [{"skill_id": 45, "skill_instance_uid": 500}]})
    assert executor.next_step(plan, state).intent.args == {"element_id": 70}
    inventory["objects"][0]["quantity"] = 4
    plan = planner.plan({"quests": quests, "inventory": inventory})
    assert plan_craft_queue(plan, inventory)["requirements"][0]["missing"] == 0
    state.interactives[71] = Interactive(71, 101, None, None, True, [27], {}, {
        "skill_instances": [{"skill_id": 27, "skill_instance_uid": 501}]})
    assert executor.next_step(plan, state).intent.args == {"element_id": 71}
    pending = {"quest_id": 42, "step_id": 7, "objective_id": 9}
    assert not craft_objective_confirmed(pending, quests)
    quests["active"][0]["objectives"][0]["reached"] = True
    assert craft_objective_confirmed(pending, quests)
