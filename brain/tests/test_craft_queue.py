from dofus_brain.world.craft_queue import plan_craft_queue, craft_objective_confirmed


def test_delivery_craft_confirms_inventory_increase_before_quest_handoff():
    pending = {"delivery_item_id": 25, "inventory_before": {"25": 1}}
    stock = {"observed": True, "objects": [{"gid": 25, "quantity": 1}]}
    assert not craft_objective_confirmed(pending, {}, stock)
    stock["objects"][0]["quantity"] = 2
    assert craft_objective_confirmed(pending, {}, stock)
    stock["observed"] = False
    assert not craft_objective_confirmed(pending, {}, stock)


def test_craft_completion_requires_fresh_quest_evidence():
    waiting = {"quest_id": 1, "step_id": 2, "objective_id": 3}
    assert not craft_objective_confirmed(waiting, {})
    assert not craft_objective_confirmed(waiting, {"active": [{"quest_id": 1, "step_id": 2, "objectives": []}]})
    assert craft_objective_confirmed(waiting, {"active": [{"quest_id": 1, "step_id": 2, "objectives": [{"objective_id": 3, "reached": True}]}]})
    assert craft_objective_confirmed(waiting, {"active": [{"quest_id": 1, "step_id": 4}]})
    assert craft_objective_confirmed(waiting, {"completed": [{"quest_id": 1}]})
    waiting["progress_before"] = 1
    assert craft_objective_confirmed(waiting, {"active": [{"quest_id": 1, "step_id": 2, "objectives": [{"objective_id": 3, "completion": {"current": 2}}]}]})


def test_previous_completion_does_not_confirm_active_repeatable_craft():
    waiting = {"quest_id": 1, "step_id": 2, "objective_id": 3}
    quests = {"completed": [{"quest_id": 1}], "active": [{"quest_id": 1, "step_id": 2,
              "objectives": [{"objective_id": 3, "reached": False}]}]}
    assert not craft_objective_confirmed(waiting, quests)
    quests["active"][0]["objectives"][0]["reached"] = True
    assert craft_objective_confirmed(waiting, quests)


def test_shared_ingredients_counted_once_against_combined_demand():
    recipe = lambda result, qty: {"result_id": result, "name": str(result), "skill_id": 4,
                                  "quantity": 1, "inventory_observed": True,
                                  "ingredients": [{"gid": 10, "name": "Wheat", "needed": qty}]}
    plan = {"active_quest_plans": [{"quest_id": 1, "step_id": 2, "objectives": [
        {"objective_id": 3, "craft": recipe(11, 4)}, {"objective_id": 4, "craft": recipe(12, 3)}]}]}
    result = plan_craft_queue(plan, {"observed": True, "objects": [{"gid": 10, "quantity": 5}]})
    assert len(result["workshops"]) == 1 and len(result["workshops"][0]["recipes"]) == 2
    assert result["requirements"][0]["needed"] == 7 and result["requirements"][0]["missing"] == 2
    assert plan_craft_queue(plan, {"observed": False})["state"] == "waiting_inventory"


def test_batch_reserves_shared_stock_once_and_prioritizes_active_recipes():
    def objective(ident, observed, amount):
        return {"objective_id": ident, "protocol_observed": observed, "craft": {
            "result_id": ident, "name": str(ident), "skill_id": 4, "inventory_observed": True,
            "ingredients": [{"gid": 10, "name": "Wheat", "needed": amount}]}}
    plan = {"active_quest_plans": [{"quest_id": 1, "step_id": 2, "objectives": [
        objective(1, False, 4), objective(2, True, 4), objective(3, True, 2)]}]}
    queue = plan_craft_queue(plan, {"observed": True, "objects": [{"gid": 10, "quantity": 5}]})
    recipes = {item["objective_id"]: item["batch_ready"] for item in queue["workshops"][0]["recipes"]}
    assert recipes == {1: False, 2: True, 3: False}
    assert queue["requirements"][0]["missing"] == 5


def test_craft_plan_preserves_installed_item_icons():
    recipe = {"result_id": 11, "icon_id": 1011, "skill_id": 4, "inventory_observed": True,
              "ingredients": [{"gid": 10, "name": "Wheat", "icon_id": 1010, "needed": 4}]}
    plan = {"active_quest_plans": [{"quest_id": 1, "step_id": 2,
                                   "objectives": [{"objective_id": 3, "craft": recipe}]}]}
    result = plan_craft_queue(plan, {"observed": True, "objects": []})
    assert result["workshops"][0]["recipes"][0]["icon_id"] == 1011
    assert result["requirements"][0]["icon_id"] == 1010


def test_quest_plan_includes_deduplicated_astra_workshop_references(monkeypatch):
    from types import SimpleNamespace
    import dofus_brain.server as server
    hub = object.__new__(server.Hub)
    hub._game_data = object(); hub._guides = object()
    hub._map_observation_store = SimpleNamespace(skill_sources=lambda _: [{"map_id": 217061382, "confirmed_stations": 1}])
    monkeypatch.setattr(server, "QuestPlanner", lambda *_: SimpleNamespace(plan=lambda _: {}))
    monkeypatch.setattr(server, "plan_craft_queue", lambda *_: {"workshops": [{"skill_id": 27}]})
    maps = hub.quest_plan_payload({"map_id": 42})["craft_queue"]["workshops"][0]["known_maps"]
    assert [entry["map_id"] for entry in maps] == [217061382, 192939008]
    assert maps[1]["source"] == "Astra static reference" and maps[1]["confirmed_stations"] == 0


def test_craft_queue_deduplicates_the_same_objective_but_not_distinct_recipes():
    recipe = {"result_id": 11, "name": "Bread", "skill_id": 4, "inventory_observed": True,
              "ingredients": [{"gid": 10, "name": "Wheat", "needed": 4}]}
    objective = {"objective_id": 3, "craft": recipe}
    quest = {"quest_id": 1, "step_id": 2, "objectives": [objective, dict(objective),
             {"objective_id": 4, "craft": recipe}]}
    result = plan_craft_queue({"active_quest_plans": [quest]}, {"observed": True, "objects": []})
    assert len(result["workshops"][0]["recipes"]) == 2
    assert result["requirements"][0]["needed"] == 8


def test_equipped_object_is_not_counted_as_available_recipe_ingredient():
    from dofus_brain.world.offline_planning import quest_crafting_requirements
    recipe = {"result_id": 11, "skill_id": 4, "inventory_observed": True,
              "ingredients": [{"gid": 10, "name": "Ingredient", "needed": 2}]}
    plan = {"active_quest_plans": [{"quest_id": 1, "step_id": 2,
                                   "objectives": [{"objective_id": 3, "craft": recipe}]}]}
    inventory = {"observed": True, "objects": [{"gid": 10, "quantity": 1, "position": 1},
                                                {"gid": 10, "quantity": 1, "position": 63}]}
    assert plan_craft_queue(plan, inventory)["requirements"][0]["missing"] == 1
    assert quest_crafting_requirements(plan, inventory)[0]["missing"] == 1


def test_quest_plan_endpoint_uses_snapshot_and_runs_off_event_loop(config_dir):
    import asyncio
    import threading
    import httpx
    from dofus_brain.config import BrainConfig
    from dofus_brain.mock_control import MockController
    from dofus_brain.server import create_app

    async def exercise():
        app = create_app(mock=True, controller=MockController(), config=BrainConfig.load(config_dir))
        hub = app.state.hub
        loop_thread = threading.get_ident()
        snapshot = {"map_id": 42}
        hub._selected_result = lambda: snapshot
        called = []
        def plan(result):
            called.append((threading.get_ident(), result))
            return {"active_quest_plans": []}
        hub.quest_plan_payload = plan
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            response = await client.get("/api/quest-plan")
        assert response.status_code == 200
        assert called[0][0] != loop_thread and called[0][1] is snapshot
    asyncio.run(exercise())


def test_delegated_gathering_groups_quest_materials_without_ignoring_explicit_scope():
    from types import SimpleNamespace
    from dofus_brain.server import Hub
    from dofus_brain.world.goal_runner import AgentGoalRun
    hub = object.__new__(Hub)
    run = AgentGoalRun(0, "quests", job_kind="questing")
    run.job_spec["quest_preparation_phase"] = {"objective": "Craft bread"}
    hub._agent_goals = {0: run}
    hub.account_manager = SimpleNamespace(active_account_id=0)
    hub._agent_goal_store = SimpleNamespace(save=lambda value: None)
    hub._execution = lambda: SimpleNamespace(trace=SimpleNamespace(record=lambda *args: None))
    hub.action_status_payload = lambda: {"idle": True}
    result = {"map_id": 10, "map_position": {"area_name": "Incarnam"},
              "inventory": {"observed": True, "objects": []}}
    hub._selected_result = lambda: result
    hub._game_data = SimpleNamespace(_table=lambda name: {1: {"gatheredRessourceItem": 10}, 2: {"gatheredRessourceItem": 11}})
    hub._make_farming_subgoal = lambda result, item_id, quantity, region=None: {
        "item_id": item_id, "target_quantity": quantity, "target_kind": "resource", "region": region}
    ingredients = [{"gid": 10, "name": "Wheat", "needed": 2}, {"gid": 11, "name": "Fish", "needed": 3}]
    hub.quest_plan_payload = lambda: {"active_quest_plans": [{"quest_id": 1, "step_id": 2, "objectives": [
        {"objective_id": 3, "craft": {"name": "Bread", "inventory_observed": True, "ingredients": ingredients}}]}]}
    response = hub.execute_agent_intent("start_farming_subgoal", {"item_id": 10, "quantity": 5, "region": "Incarnam"})
    requirements = response["subgoal"]["requirements"]
    assert {item["item_id"] for item in requirements} == {10, 11}
    assert next(item for item in requirements if item["item_id"] == 10)["target_quantity"] == 5
    run.job_spec.pop("quest_subgoal")
    response = hub.execute_agent_intent("start_farming_subgoal", {"item_id": 10, "quantity": 2, "region": "Fields"})
    assert [item["item_id"] for item in response["subgoal"]["requirements"]] == [10]


def test_supervisor_farming_monster_drop_starts_hunting():
    from types import SimpleNamespace
    from dofus_brain.server import Hub
    from dofus_brain.world.goal_runner import AgentGoalRun
    hub = object.__new__(Hub)
    run = AgentGoalRun(0, "quests", job_kind="questing")
    hub._agent_goals = {0: run}
    hub.account_manager = SimpleNamespace(active_account_id=0)
    hub._agent_goal_store = SimpleNamespace(save=lambda value: None)
    hub._execution = lambda: SimpleNamespace(trace=SimpleNamespace(record=lambda *args: None))
    hub.action_status_payload = lambda: {"idle": True}
    hub._selected_result = lambda: {"map_id": 10, "inventory": {"observed": True, "objects": []}}
    hub._game_data = SimpleNamespace(_table=lambda name: {}, monster_drop_sources=lambda item: [4109],
                                     item_info=lambda item: {"name": "Peau de Gloot"})
    response = hub.execute_agent_intent("start_farming_subgoal", {"item_id": 16522, "quantity": 2, "region": "Incarnam"})
    assert response["action"] == "start_hunting_subgoal"
    assert response["subgoal"]["target_kind"] == "monster"
    assert response["subgoal"]["potential_drop_monster_ids"] == [4109]


def test_quest_hunt_uses_same_area_recorded_sources_after_unproductive_maps():
    from types import SimpleNamespace
    from dofus_brain.server import Hub
    hub = object.__new__(Hub)
    hub._map_observation_store = SimpleNamespace(monster_counts=lambda ids, server: {12: 4})
    hub._map_assets = SimpleNamespace(position=lambda ident: {"sub_area_id": 442})
    hub._game_data = SimpleNamespace(region_scope=lambda name: {"found": True, "map_ids": [10, 11]},
                                     subarea_info=lambda ident: {"area_name": "Incarnam", "subarea_name": "Lac"})
    subgoal = {"target_kind": "monster", "item_id": 16522, "region": "Forêt", "potential_drop_monster_ids": [4109],
               "map_memory": {str(i): {"exhausted_at": 1, "eligible_count": 0} for i in range(3)}}
    result = {"map_position": {"area_name": "Incarnam"}, "character": {}}
    assert hub._quest_hunt_recorded_region(subgoal, result, "complete Incarnam quests") == "Lac"
    assert hub._quest_hunt_recorded_region(subgoal, result, "hunt in Forêt") is None
    hub._map_observation_store.monster_counts = lambda ids, server: {10: 1, 12: 4}
    assert hub._quest_hunt_recorded_region(subgoal, result, "complete Incarnam quests") is None


def test_numeric_gathering_map_is_resolved_to_its_verified_subarea():
    from types import SimpleNamespace
    import pytest
    from dofus_brain.server import Hub
    hub = object.__new__(Hub)
    hub._map_assets = SimpleNamespace(position=lambda ident: {"sub_area_id": 442} if ident == 153878786 else None)
    hub._game_data = SimpleNamespace(subarea_info=lambda _: {"subarea_name": "Lac", "area_name": "Incarnam"},
        region_scope=lambda label: {"found": True, "canonical_label": label,
                                    "map_ids": [153878786] if label in ("Lac", "Incarnam") else []})
    assert hub._resolve_numeric_farming_region(153878786, {"map_id": 153355272}) == ("Lac", 153878786)
    with pytest.raises(ValueError, match="no verified farming region"):
        hub._resolve_numeric_farming_region(999, {"map_id": 153355272})
