from dofus_brain.world.quest_planner import QuestPlanner


class GameData:
    def quest_info(self, quest_id, step_id):
        assert (quest_id, step_id) == (42, 7)
        return {"name": "Milk for Cat", "step_id": 7, "step_name": "Feed the cat", "step_description": "Bring milk."}

    def quest_graph(self, quest_id):
        assert quest_id == 42
        return {"prerequisites": [], "unlocks": [{"quest_id": 43}], "success_groups": [{"achievement_id": 9}]}


class Guides:
    def resolve(self, quest_id, name):
        return {"found": True, "quest_id": quest_id, "quest_name": name}

    def resolve_success(self, achievement_id):
        assert achievement_id == 9
        return {"found": True, "achievement_id": 9, "preparation": {"items": [["Milk", 2], ["Bread", 1]]}}


def test_future_objectives_are_planned_but_not_protocol_observed():
    class Data(GameData):
        def quest_record(self, quest_id):
            return {"steps": [{"step_id": 7, "objectives": [
                {"objective_id": 1, "description": "First"},
                {"objective_id": 2, "description": "Later"}]}]}
    result = {"quests": {"active": [{"quest_id": 42, "step_id": 7,
              "objectives": [{"objective_id": 1, "reached": False}]}]}, "inventory": {}}
    objectives = QuestPlanner(Data(), Guides()).plan(result)["active_quest_plans"][0]["objectives"]
    assert [objective["protocol_observed"] for objective in objectives] == [True, False]


def test_live_objective_missing_from_installed_step_is_not_discarded():
    class Data(GameData):
        def quest_record(self, quest_id):
            return {"steps": [{"step_id": 7, "objectives": [{"objective_id": 1, "description": "Old data"}]}]}
    result = {"quests": {"active": [{"quest_id": 42, "step_id": 7, "objectives": [
        {"objective_id": 2, "description": "Live objective", "map_id": 43, "reached": False}]}]}, "inventory": {}}
    plan = QuestPlanner(Data(), Guides()).plan(result)
    objectives = plan["active_quest_plans"][0]["objectives"]
    assert [(item["objective_id"], item["protocol_observed"]) for item in objectives] == [(1, False), (2, True)]
    from dofus_brain.world.quest_execution import QuestExecutor
    from dofus_brain.world.state import WorldState
    state = WorldState.empty(); state.map_id = 42
    step = QuestExecutor().next_step(plan, state)
    assert step.objective_id == 2 and step.intent.args == {"map_id": 43}


def test_quest_planner_exposes_success_prep_without_misrepresenting_it_as_current_requirement():
    result = {
        "quests": {"active": [{"quest_id": 42, "step_id": 7, "objectives": [{"description": "Give milk", "reached": False}]}]},
        "inventory": {"objects": [{"name": "Milk", "quantity": 1}, {"name": "Bread", "quantity": 1}]},
    }
    plan = QuestPlanner(GameData(), Guides()).plan(result)["active_quest_plans"][0]
    assert plan["status"] == "ready_for_next_objective"
    assert plan["missing"] == []
    assert plan["checklist"] == [
        {"item": "Bread", "needed": 1, "have": 1, "missing": 0},
        {"item": "Milk", "needed": 2, "have": 1, "missing": 1},
    ]
    assert plan["unlocks"] == [{"quest_id": 43}]


def test_guide_craft_can_supply_a_missing_delivery_item_at_completed_acquisition_map():
    class CraftData(GameData):
        def recipe_info(self, result_id):
            return {"result_id": result_id, "name": "Pain d'Incarnam", "skill_id": 27,
                    "ingredients": [{"gid": 289, "name": "Blé", "quantity": 4}]}

    prepared = {"quest_id": 42, "guide": {"route": [{"instructions": [
        {"phase": "in_progress", "text": "Fabriquez 1 Pain d'Incarnam.",
         "tags": [{"kind": "item", "game_id": 468, "name": "Pain d'Incarnam"}]},
    ]}]}}
    result = {"quests": {"active": [{"quest_id": 42, "step_id": 7, "objectives": [
        {"objective_id": 1, "type_id": 0, "description": "Récupérer 1 Pain d'Incarnam",
         "map_id": 100, "reached": True},
        {"objective_id": 2, "type_id": 3, "map_id": 200,
         "parameters": {"parameter0": 15, "parameter1": 468, "parameter2": 1}},
    ]}]}, "inventory": {"observed": True, "objects": [{"gid": 289, "quantity": 4}]}}
    planner = QuestPlanner(CraftData(), Guides())
    plan = planner.plan(result, prepared=prepared)
    objective = plan["active_quest_plans"][0]["objectives"][1]
    assert objective["map_id"] == 200 and objective["craft_source_map"] == 100
    assert objective["craft"]["delivery_prerequisite"] is True
    from dofus_brain.world.quest_execution import QuestExecutor
    from dofus_brain.world.state import WorldState
    step = QuestExecutor().next_step(plan, WorldState.from_scan({**result, "map_id": 90}))
    assert step.intent.args == {"map_id": 100}
    result["inventory"]["objects"].append({"gid": 468, "quantity": 1})
    plan = planner.plan(result, prepared=prepared)
    assert "craft" not in plan["active_quest_plans"][0]["objectives"][1]


def test_craft_objective_uses_recipe_and_combines_inventory_stacks_by_gid():
    class CraftData(GameData):
        def recipe_info(self, result_id):
            assert result_id == 468
            return {"result_id": 468, "name": "Pain d'Incarnam", "skill_id": 27,
                    "ingredients": [{"gid": 289, "name": "Blé", "quantity": 4}]}
    result = {"quests": {"active": [{"quest_id": 42, "step_id": 7, "objectives": [
        {"objective_id": 1, "type_id": 17, "parameters": {"parameter0": 468, "parameter1": 1}}]}]},
        "inventory": {"observed": True, "objects": [{"gid": 289, "quantity": 1}, {"gid": 289, "quantity": 2}]}}
    craft = QuestPlanner(CraftData(), Guides()).plan(result)["active_quest_plans"][0]["objectives"][0]["craft"]
    assert (craft["skill_id"], craft["ingredients"][0]["needed"], craft["ingredients"][0]["missing"]) == (27, 4, 1)
    result["quests"]["active"][0]["objectives"][0]["parameters"]["parameter1"] = 3
    result["quests"]["active"][0]["objectives"][0]["completion"] = {"current": 1, "max": 3}
    craft = QuestPlanner(CraftData(), Guides()).plan(result)["active_quest_plans"][0]["objectives"][0]["craft"]
    assert craft["quantity"] == 2 and craft["ingredients"][0]["needed"] == 8
    result["quests"]["active"][0]["objectives"][0]["completion"] = {"current": 3, "max": 3}
    plan = QuestPlanner(CraftData(), Guides()).plan(result)
    craft = plan["active_quest_plans"][0]["objectives"][0]["craft"]
    assert craft["quantity"] == 0 and craft["ingredients"][0]["needed"] == 0
    from dofus_brain.world.craft_queue import plan_craft_queue
    from dofus_brain.world.quest_execution import QuestExecutor
    from dofus_brain.world.state import WorldState
    assert plan_craft_queue(plan, result["inventory"])["requirements"] == []
    assert QuestExecutor().next_step(plan, WorldState.empty()).state == "waiting_for_server"
    result["inventory"]["observed"] = False
    craft = QuestPlanner(CraftData(), Guides()).plan(result)["active_quest_plans"][0]["objectives"][0]["craft"]
    assert craft["ingredients"][0]["missing"] is None
