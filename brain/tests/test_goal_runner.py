import pytest

from dofus_brain.world.goal_runner import AgentGoalRun, select_quest_starter


def test_quest_deferral_requires_a_fresh_defeat_of_the_bound_character():
    from dofus_brain.world.goal_runner import quest_combat_defeat

    proof = {"quest_id": 7, "objective_id": 12, "character_id": 5, "client_port": 40, "previous_offset": 100}
    live = {"character": {"entity_id": 5}, "flow": {"client_port": 40},
            "fight_events": [{"kind": "fight_result", "offset": 101, "rewards": [{"actor_id": 5, "outcome": 0}]}]}
    assert quest_combat_defeat(proof, live)["result_offset"] == 101
    assert quest_combat_defeat({**proof, "previous_offset": 101}, live) is None
    assert quest_combat_defeat(proof, {**live, "flow": {"client_port": 42}}) is None
    assert quest_combat_defeat(proof, {**live, "fight": {"active": True}}) is None
    live["fight_events"][0]["rewards"][0]["outcome"] = 2
    assert quest_combat_defeat(proof, live) is None


def test_reviewed_deferral_moves_quest_to_queue_tail_without_unlocking_dependents():
    from types import SimpleNamespace
    from dofus_brain.server import Hub
    from dofus_brain.world.goal_runner import success_scope

    hub = object.__new__(Hub)
    hub._game_data = SimpleNamespace(
        resolve_achievements=lambda _: [{"achievement_id": 1}],
        achievement_plan=lambda _: {"quest_ids": [7, 8, 9], "achievements": [], "edges": []},
        quest_record=lambda q: {"name": str(q), "steps": [{"step_id": 42, "objectives": [
            {"objective_id": q * 10, "description": "Work", "map_id": 10}]}]},
        quest_graph=lambda q: {"prerequisites": [{"quest_id": 7}] if q == 9 else []},
    )
    run = AgentGoalRun(0, "success", job_kind="questing")
    result = {"map_id": 10, "quests": {"active": [{"quest_id": 7}, {"quest_id": 8}], "completed": []}}
    run.job_spec["deferred_quests"] = {"7": {"reason": "Lost the required dungeon fight", "defeated_quest_id": 7}}
    progress = hub._success_goal_progress(result, run)
    assert [a["quest_id"] for a in progress["actions"]] == [8, 9, 7]
    assert [a["route_rank"] for a in progress["actions"] if "route_rank" in a] == [1]
    assert progress["actions"][-1]["deferred_reason"] == "Lost the required dungeon fight"
    assert success_scope(progress, {7, 8}, {"active_quest_plans": [{"quest_id": 7}, {"quest_id": 8}]}) == (
        {8}, {"active_quest_plans": [{"quest_id": 8}]})
    result["quests"]["completed"] = [{"quest_id": 7}]
    assert not hub._success_goal_progress(result, run)["deferred_quest_ids"]


def test_review_control_rejects_an_ocr_failure_and_defers_only_after_verified_defeat():
    import asyncio
    from types import SimpleNamespace
    from dofus_brain.server import Hub

    hub = object.__new__(Hub)
    run = AgentGoalRun(0, "success", job_kind="questing", state="paused", error="OCR failed")
    focus = {"quest_id": 7, "quest": "Fight quest", "step_id": 9, "objective_id": 12}
    run.job_spec["quest_objective_focus"] = focus
    run.job_spec["quest_objective_child"] = {"quest_id": 7, "parent": {"quest_id": 6}}
    hub.account_manager = SimpleNamespace(active_account_id=0)
    hub._agent_goals = {0: run}
    hub._network_status = {"state": "listening"}
    hub.action_status_payload = lambda: {"idle": True}
    hub._agent_goal_store = SimpleNamespace(save=lambda _: None)
    hub._selected_result = lambda: {"character": {"entity_id": 5},
        "quests": {"active": [{"quest_id": 7, "step_id": 9, "objectives": [{"objective_id": 12, "reached": False}]}]}}

    async def resume():
        return {"active": True}

    hub.resume_agent_goal = resume
    with pytest.raises(ValueError, match="confirmed combat defeat"):
        asyncio.run(hub.defer_reviewed_quest(7, 101, "OCR could not read the prompt"))
    assert "deferred_quests" not in run.job_spec
    run.job_spec["quest_defeat_evidence"] = {**focus, "result_offset": 101, "character_id": 5, "outcome": "defeat"}
    assert asyncio.run(hub.defer_reviewed_quest(7, 101, "Defeated after legal combat actions")) == {"active": True}
    assert set(run.job_spec["deferred_quests"]) == {"6", "7"}
    assert "quest_objective_focus" not in run.job_spec


def test_region_goal_uses_live_progress_before_tutorial_bootstrap():
    goal = "Finish incarnam quest lines and successes."
    assert select_quest_starter(goal, {"found": False}, [], {2004, 1637, 1638, 1639, 1642}, {1631}) is None
    assert select_quest_starter(goal, {"found": False}, [], set(), {1631}) is None
    assert select_quest_starter(goal, {"found": False}, [], {2004}, set()) is None
    assert select_quest_starter(goal, {"found": False}, [], set(), set()) == 1631


def test_inventory_preflight_failure_remains_retryable_without_forgetting_dispatch():
    run = AgentGoalRun(0, "Questing")
    args = {"object_uid": 91}
    action = {"action": "use_inventory_item", "args": args, "scope": "quest:step"}
    for preflight in (1, 2):
        run.record(action, None)
        assert run.mark_last_action_not_sent("use_inventory_item", args) == preflight
        assert not run.recently_attempted("use_inventory_item", args, scope="quest:step")
    run.record(action, None)
    assert run.recently_attempted("use_inventory_item", args, scope="quest:step")
    assert run.mark_last_action_not_sent("use_inventory_item", {"object_uid": 32}) == 0
    assert run.recently_attempted("use_inventory_item", args, scope="quest:step")


def test_duplicate_actions_can_be_scoped_to_quest_progress_and_recovery():
    run = AgentGoalRun(0, "Questing")
    args = {"entity_id": -20000}
    run.record({"action": "talk_to_npc", "args": args, "scope": "map:objective:0"}, None)
    assert run.recently_attempted("talk_to_npc", args, scope="map:objective:0")
    assert not run.recently_attempted("talk_to_npc", args, scope="map:objective:reconnected")
    assert not run.recently_attempted("talk_to_npc", args, scope="othermap:objective:0")


def test_explicit_starter_uses_completion_and_success_goals_do_not_pick_one():
    quest = {"found": True, "quest_id": 1631}
    assert select_quest_starter("Réponses à tout", quest, [], set(), {1631}) is None
    assert select_quest_starter("Réponses à tout", quest, [], {2004}, set()) == 1631
    assert select_quest_starter("Incarnam success", quest, [{"achievement_id": 1378}], set(), set()) is None


def test_success_plan_uses_quest_step_order_instead_of_numeric_ids():
    from types import SimpleNamespace
    from dofus_brain.server import Hub
    hub = object.__new__(Hub)
    steps = [{"step_id": step, "objectives": [{"objective_id": objective, "description": str(objective), "map_id": 10}]}
             for step, objective in ((100, 1), (5, 2), (80, 3))]
    hub._game_data = SimpleNamespace(
        resolve_achievements=lambda _: [{"achievement_id": 1}],
        achievement_plan=lambda _: {"quest_ids": [7], "achievements": [{"achievement_id": 1, "name": "Success"}], "edges": []},
        quest_record=lambda _: {"name": "Quest", "steps": steps},
        quest_graph=lambda _: {"prerequisites": []})
    result = {"map_id": 10, "quests": {"active": [{"quest_id": 7, "step_id": 5, "objectives": []}], "completed": []}}
    run = AgentGoalRun(account_id=0, goal="success", job_kind="questing")
    payload = hub._success_goal_progress(result, run)
    actions = {item["objective_id"]: item for item in payload["actions"]}
    assert actions[1]["status"] == "done"
    assert actions[2]["status"] == "doing"
    assert actions[3]["status"] == "will_do"
    assert next(node for node in payload["quests"][0]["nodes"] if node["id"] == "success:1")["status"] == "planned"
    result["achievements"] = {"completed": [{"achievement_id": 1}]}
    updated = hub._success_goal_progress(result, run)
    assert next(node for node in updated["quests"][0]["nodes"] if node["id"] == "success:1")["status"] == "done"


def test_success_plan_shows_interactive_progress_and_invalidates_cache():
    from types import SimpleNamespace
    from dofus_brain.server import Hub
    hub = object.__new__(Hub)
    hub._game_data = SimpleNamespace(
        resolve_achievements=lambda _: [{"achievement_id": 1}],
        achievement_plan=lambda _: {"quest_ids": [1631], "achievements": [], "edges": []},
        quest_record=lambda _: {"name": "Quest", "steps": [{"step_id": 42, "objectives": [
            {"objective_id": 9, "type_name": "#1", "map_id": 10}]}]},
        quest_graph=lambda _: {"prerequisites": []})
    run = AgentGoalRun(account_id=0, goal="success", job_kind="questing")
    result = {"map_id": 10, "quests": {"active": [{"quest_id": 1631, "step_id": 42,
              "objectives": [{"objective_id": 9, "reached": False}]}], "completed": []},
              "interactives": [{"id": 20, "cell": 100, "skills": [184]},
                               {"id": 21, "cell": 101, "skills": [184]}]}
    run.mark_interactive_used("1631:42:9", 20)
    first = hub._success_goal_progress(result, run)
    children = {item["element_id"]: item["status"] for item in first["actions"] if "element_id" in item}
    assert children == {20: "done", 21: "doing"}
    run.mark_interactive_used("1631:42:9", 21)
    second = hub._success_goal_progress(result, run)
    assert {item["element_id"]: item["status"] for item in second["actions"] if "element_id" in item} == {20: "done", 21: "done"}


def test_success_route_excludes_other_class_quests_and_respects_unavailable_starters():
    from types import SimpleNamespace
    from dofus_brain.server import Hub
    from dofus_brain.world.map_data import GameDataProvider

    table = {"breeds": {1: {"breedSpellsId": [11, 12]}, 2: {"breedSpellsId": [21, 22]}}}
    summary = {8: "Qf=5&PG=2", 9: "(PG=2|Qf=6)", 10: "Qf=5&PG=1"}
    data = SimpleNamespace(_table=table.__getitem__, _quest_summary=lambda ident: {"start_criterion": summary[ident]})
    data.character_breed_from_spells = GameDataProvider.character_breed_from_spells.__get__(data)
    data.excludes_quest_breed = GameDataProvider.excludes_quest_breed.__get__(data)
    data.resolve_achievements = lambda _: [{"achievement_id": 1}]
    data.achievement_plan = lambda _: {"quest_ids": [8, 9, 10], "achievements": [], "edges": []}
    data.quest_record = lambda ident: {"name": str(ident), "steps": [{"step_id": 1, "objectives": [
        {"objective_id": ident, "map_id": 20}]}]}
    data.quest_graph = lambda _: {"prerequisites": []}
    hub = object.__new__(Hub)
    hub._game_data = data
    result = {"map_id": 20, "spells": [{"spell_id": 11}, {"spell_id": 12}]}
    run = AgentGoalRun(account_id=0, goal="success", job_kind="questing")
    run.job_spec["deferred_starter_signatures"] = {"9": hub._quest_wait_signature(result)}
    actions = {row["quest_id"]: row for row in hub._success_goal_progress(result, run)["actions"]}
    assert 8 not in actions
    assert actions[9].get("deferred_reason") and not actions[9].get("route_rank")
    assert actions[10]["route_rank"] == 1
    result["quests"] = {"completed": [{"quest_id": 5}]}
    actions = {row["quest_id"]: row for row in hub._success_goal_progress(result, run)["actions"]}
    assert actions[9].get("route_rank") and not actions[9].get("deferred_reason")


def test_achievement_scope_keeps_completed_alternative_and_requirements_shared_with_other_achievements():
    from dofus_brain.world.goal_runner import achievement_quest_scope

    plans = [{"required_quest_ids": [1], "alternative_quest_groups": [[2, 3, 4]]},
             {"required_quest_ids": [4]}]
    assert achievement_quest_scope(plans, set(), set(), lambda ident: ident != 2) == {1, 3, 4}
    assert achievement_quest_scope(plans, {2}, set(), lambda _: True) == {1, 2, 4}
    assert achievement_quest_scope(plans, {2}, {3}, lambda _: True) == {1, 3, 4}


def test_dialogue_fight_uses_the_live_enemy_to_bind_the_following_kill_objective():
    from dofus_brain.world.goal_runner import quest_dialogue_combat_focus

    visit = {"quest_id": 1, "step_id": 2, "objective_id": 3}
    kill = {"objective_id": 4, "description": "Defeat the guard", "type_id": 6, "reached": False,
            "parameters": {"parameter0": 91, "parameter1": 1}}
    snapshot = {"character": {"entity_id": 99},
                "quests": {"active": [{"quest_id": 1, "step_id": 2, "objectives": [kill]}]},
                "fight": {"active": True, "fighters": [
                    {"id": 99, "team": 0}, {"id": -1, "team": 0, "monster_id": 91},
                    {"id": -2, "team": 1, "monster_id": 92}]}}
    assert quest_dialogue_combat_focus(snapshot, visit) is None
    snapshot["fight"]["fighters"].append({"id": -3, "team": 1, "monster_id": 91})
    assert quest_dialogue_combat_focus(snapshot, visit)["objective_id"] == 4
    kill["reached"] = True
    assert quest_dialogue_combat_focus(snapshot, visit) is None


def test_quest_prerequisites_keep_nested_alternatives():
    from dofus_brain.world.goal_runner import quest_prerequisite_options
    from dofus_brain.world.quest_criteria import prerequisite_branches

    branches = prerequisite_branches("(Qf=10|Qf=20&Qf=30)&Qf=40&PG=9")
    assert quest_prerequisite_options({"prerequisite_branches": branches}) == [
        {10, 40}, {20, 30, 40},
    ]
    assert prerequisite_branches("(Qf=10|Qf=10&Qf=20)") == [[10]]


def test_individual_quest_graph_does_not_invent_a_current_step_or_objective():
    from types import SimpleNamespace
    from dofus_brain.server import Hub
    hub = object.__new__(Hub)
    hub.account_manager = SimpleNamespace(active_account_id=0)
    hub._agent_goals = {}
    hub._success_goal_progress = lambda *_: None
    hub._game_data = SimpleNamespace(
        quest_record=lambda _: {"name": "Quest", "steps": [{"step_id": 42, "objectives": [
            {"objective_id": 9, "description": "First task"}]}]},
        quest_graph=lambda _: {"prerequisites": [], "unlocks": [], "success_groups": []})
    snapshot = {"quests": {"active": [{"quest_id": 7, "objectives": []}], "completed": []}}
    hub._selected_result = lambda: snapshot
    progress = hub.quest_progress_payload()
    assert progress["current_action_id"] is None
    assert progress["actions"][0]["status"] == "will_do"
    assert next(node for node in progress["quests"][0]["nodes"] if node["id"] == "step:7:42")["status"] == "planned"
    snapshot["quests"]["active"][0]["step_id"] = 42
    progress = hub.quest_progress_payload()
    assert progress["current_action_id"] is None  # Step known, objective not yet observed.
    snapshot["quests"]["active"][0]["objectives"] = [{"objective_id": 9, "reached": False}]
    assert hub.quest_progress_payload()["current_action_id"] == "objective:7:9"


def test_interactive_checklist_records_only_successfully_dispatched_clicks():
    import asyncio
    from types import SimpleNamespace
    from dofus_brain.server import Hub
    async def exercise():
        hub = object.__new__(Hub)
        run = AgentGoalRun(account_id=0, goal="quest", job_kind="questing")
        hub._active_profile_id = None
        hub._profile_native_pending = {}
        hub._agent_goals = {0: run}
        hub._agent_goal_store = SimpleNamespace(save=lambda _: None)
        hub.agent_goal_payload = lambda _: {}
        hub.broadcast = lambda *_: None
        failed = asyncio.get_running_loop().create_future()
        hub._native_pending = {0: SimpleNamespace(dispatch_task=failed)}
        hub._record_quest_interactive_on_dispatch(0, run, "7:42:9", 20)
        failed.set_exception(ValueError("click failed"))
        await asyncio.sleep(0)
        assert run.used_interactives("7:42:9") == set()
        success = asyncio.get_running_loop().create_future()
        hub._native_pending[0] = SimpleNamespace(dispatch_task=success)
        hub._record_quest_interactive_on_dispatch(0, run, "7:42:9", 21)
        success.set_result(None)
        await asyncio.sleep(0)
        assert run.used_interactives("7:42:9") == {21}
    asyncio.run(exercise())


def test_restored_gather_requirements_reconcile_with_current_inventory():
    from dofus_brain.world.inventory_stock import ingredient_stock, refresh_requirements
    requirements = [{"item_id": 42, "target_quantity": 4, "have": 0, "missing": 4}]
    inventory = {"objects": [{"gid": 42, "quantity": 4, "position": 63}]}
    assert refresh_requirements(requirements, ingredient_stock(inventory))
    assert requirements[0]["missing"] == 0
    assert not refresh_requirements(requirements, ingredient_stock(inventory))


def test_live_inventory_refreshes_gather_checklist_while_waiting():
    from types import SimpleNamespace
    from dofus_brain.server import Hub
    hub = object.__new__(Hub)
    run = AgentGoalRun(account_id=0, goal="quests", job_kind="questing", state="waiting_confirmation",
                       job_spec={"quest_preparation_phase": {"requirements": [
                           {"item_id": 421, "resource": "Ortie", "have": 0, "target_quantity": 4, "missing": 4}]},
                           "quest_subgoal": {"item_id": 1782, "have": 0, "requirements": [
                           {"item_id": 421, "resource": "Ortie", "have": 0, "target_quantity": 4, "missing": 4},
                           {"item_id": 1782, "resource": "Goujon", "have": 0, "target_quantity": 4, "missing": 4}]}})
    hub._agent_goals = {0: run}
    saved, broadcasts = [], []
    hub._agent_goal_store = SimpleNamespace(save=lambda value: saved.append(value))
    hub.agent_goal_payload = lambda account: {"account": account}
    hub.broadcast = lambda *args: broadcasts.append(args)
    hub._update_gather_progress(0, {"inventory": {"observed": True, "objects": [{"gid": 421, "quantity": 2}]}})
    assert run.job_spec["quest_subgoal"]["requirements"][0]["have"] == 2
    assert run.job_spec["quest_subgoal"]["requirements"][0]["missing"] == 2
    assert run.job_spec["quest_preparation_phase"]["requirements"][0]["have"] == 2
    assert run.job_spec["quest_preparation_phase"]["requirements"][0]["missing"] == 2
    assert len(saved) == len(broadcasts) == 1


def test_waiting_for_objective_wakes_only_after_quest_data_changes():
    from types import SimpleNamespace
    from dofus_brain.server import Hub
    hub = object.__new__(Hub)
    old = {"quests": {"active": [{"quest_id": 1, "step_id": 2, "objectives": []}], "completed": []}}
    run = AgentGoalRun(account_id=0, goal="quests", state="waiting_confirmation",
                       job_spec={"waiting_for_quest_update": hub._quest_wait_signature(old)})
    hub._agent_goals = {0: run}
    hub.account_manager = SimpleNamespace(active_account_id=0)
    hub._agent_goal_store = SimpleNamespace(save=lambda _: None)
    scheduled = []
    hub.loop = SimpleNamespace(call_soon=lambda fn: scheduled.append(fn))
    hub._wake_goal_on_quest_update(0, {**old, "map_id": 999})
    assert not scheduled and run.state == "waiting_confirmation"
    run.job_spec["waiting_for_quest_update_reason"] = "craft quantity complete; waiting for quest validation"
    hub._wake_goal_on_quest_update(0, {"quests": {"active": [], "completed": [], "snapshot_observed": False}})
    assert not scheduled and run.state == "waiting_confirmation"
    new = {"quests": {"active": [{"quest_id": 1, "step_id": 2, "objectives": [
        {"objective_id": 3, "reached": False}]}], "completed": []}}
    hub._wake_goal_on_quest_update(0, new)
    assert len(scheduled) == 1 and run.state == "running"
    assert "waiting_for_quest_update" not in run.job_spec
    assert "waiting_for_quest_update_reason" not in run.job_spec


def test_quest_wait_yields_to_new_dialogue_or_fight():
    from types import SimpleNamespace
    from dofus_brain.server import Hub
    for interruption in ({"dialog": {"message_id": 42}}, {"fight": {"active": True}}):
        hub = object.__new__(Hub)
        old = {"quests": {"active": [{"quest_id": 1, "step_id": 2, "objectives": []}], "completed": []}}
        run = AgentGoalRun(account_id=0, goal="quests", state="waiting_confirmation",
                           job_spec={"waiting_for_quest_update": hub._quest_wait_signature(old)})
        hub._agent_goals = {0: run}
        hub.account_manager = SimpleNamespace(active_account_id=0)
        hub._agent_goal_store = SimpleNamespace(save=lambda _: None)
        scheduled = []
        hub.loop = SimpleNamespace(call_soon=lambda fn: scheduled.append(fn))
        hub._wake_goal_on_quest_update(0, {**old, **interruption})
        assert run.state == "running" and len(scheduled) == 1


def test_quest_wait_wakes_for_counter_change_even_when_step_is_unchanged():
    from types import SimpleNamespace
    from dofus_brain.server import Hub
    hub = object.__new__(Hub)
    def snapshot(current):
        return {"quests": {"active": [{"quest_id": 1, "step_id": 2, "objectives": [
            {"objective_id": 3, "reached": False, "completion": {"current": current, "max": 3}}]}]}}
    run = AgentGoalRun(account_id=0, goal="quests", state="waiting_confirmation",
                       job_spec={"waiting_for_quest_update": hub._quest_wait_signature(snapshot(1))})
    hub._agent_goals = {0: run}
    hub.account_manager = SimpleNamespace(active_account_id=0)
    hub._agent_goal_store = SimpleNamespace(save=lambda _: None)
    scheduled = []
    hub.loop = SimpleNamespace(call_soon=lambda fn: scheduled.append(fn))
    hub._wake_goal_on_quest_update(0, snapshot(1))
    assert not scheduled
    hub._wake_goal_on_quest_update(0, snapshot(2))
    assert run.state == "running" and len(scheduled) == 1


def test_unchanged_quest_wait_is_investigated_without_sending_proposal():
    import asyncio
    from types import SimpleNamespace
    from unittest.mock import AsyncMock, patch
    from dofus_brain.server import Hub

    async def exercise():
        hub = object.__new__(Hub)
        snapshot = {"quests": {"active": [{"quest_id": 1, "step_id": 2, "objectives": []}], "completed": []}}
        signature = hub._quest_wait_signature(snapshot)
        run = AgentGoalRun(account_id=0, goal="quests", state="waiting_confirmation",
                           job_spec={"waiting_for_quest_update": signature})
        hub._agent_goals = {0: run}
        hub._active_profile_id = "cra"
        hub.account_manager = SimpleNamespace(active_account_id=0)
        hub._quest_wait_investigations = {}
        hub._agent_llm_busy = set()
        hub._agent_goal_store = SimpleNamespace(save=lambda _: None)
        hub._selected_result = lambda: snapshot
        hub.agent_goal_payload = lambda _: {}
        hub.broadcast = lambda *args: None
        frame = object()
        hub._save_failure_screenshot = AsyncMock(return_value=frame)
        hub._dialog_ocr_areas = {"configured": [0, 0, 1, 1]}
        masked = object()
        hub._allowed_ocr_image = lambda captured: masked if captured is frame else None
        hub.agent = SimpleNamespace(perceiver=SimpleNamespace(ocr=SimpleNamespace(
            recognize=lambda image: [SimpleNamespace(text="Objective displayed") ] if image is masked else [])))
        hub.propose_agent_action = AsyncMock(return_value={"narration": "Quest step data is missing.",
                                                          "proposal": {"action": "navigate_to_map"}})
        run.job_spec["waiting_for_quest_update_reason"] = "craft quantity complete; waiting for quest validation"
        hub.execute_agent_intent = lambda *args: (_ for _ in ()).throw(AssertionError("must not send"))
        with patch("dofus_brain.server.asyncio.sleep", new=AsyncMock()):
            hub._schedule_quest_wait_investigation(0, signature)
            await hub._quest_wait_investigations[0]
        hub._save_failure_screenshot.assert_awaited_once()
        hub.propose_agent_action.assert_awaited_once()
        assert "Objective displayed" in hub.propose_agent_action.await_args.args[1]
        assert "unverified OCR" in hub.propose_agent_action.await_args.args[1]
        assert "craft quantity complete; waiting for quest validation" in hub.propose_agent_action.await_args.args[1]
        assert run.state == "waiting_confirmation" and run.job_spec["waiting_for_quest_update"] == signature
        assert any("No action was sent" in item.get("text", "") for item in run.messages)
    asyncio.run(exercise())


def test_preparation_without_delegated_subgoal_updates_and_wakes_when_ready():
    from types import SimpleNamespace
    from dofus_brain.server import Hub
    hub = object.__new__(Hub)
    run = AgentGoalRun(account_id=0, goal="quests", state="waiting_confirmation",
                       job_spec={"quest_preparation_phase": {"requirements": [
                           {"item_id": 55, "have": 0, "target_quantity": 1, "missing": 1}]}})
    hub._agent_goals = {0: run}
    hub._agent_goal_store = SimpleNamespace(save=lambda _: None)
    hub.agent_goal_payload = lambda _: {}
    hub.broadcast = lambda *args: None
    scheduled = []
    hub.loop = SimpleNamespace(call_soon=lambda fn: scheduled.append(fn))
    hub._update_gather_progress(0, {"inventory": {"observed": True, "objects": [{"gid": 55, "quantity": 1}]}})
    assert run.job_spec["quest_preparation_phase"]["requirements"][0]["missing"] == 0
    assert run.job_spec["gather_wake_pending"]
    assert len(scheduled) == 1


def test_completed_inventory_wakes_waiting_hunt_only_outside_combat():
    from types import SimpleNamespace
    from dofus_brain.server import Hub
    hub = object.__new__(Hub)
    run = AgentGoalRun(account_id=0, goal="quests", job_kind="questing", state="waiting_confirmation",
                       job_spec={"quest_subgoal": {"item_id": 55, "have": 0, "target_quantity": 2}})
    hub._agent_goals = {0: run}
    hub._agent_goal_store = SimpleNamespace(save=lambda _: None)
    hub.agent_goal_payload = lambda _: {}
    hub.broadcast = lambda *args: None
    scheduled = []
    hub.loop = SimpleNamespace(call_soon=lambda fn: scheduled.append(fn))
    inventory = {"observed": True, "objects": [{"gid": 55, "quantity": 2}]}
    hub._update_gather_progress(0, {"inventory": inventory, "fight": {"active": True}})
    assert not scheduled
    # The same inventory outside combat must wake the parent goal; no new
    # inventory packet or artificially changed quantity is required.
    hub._update_gather_progress(0, {"inventory": inventory, "fight": {"active": False}})
    assert len(scheduled) == 1
    hub._update_gather_progress(0, {"inventory": inventory, "fight": {"active": False}})
    assert len(scheduled) == 1


def test_ready_preparation_survives_fight_until_unpaused_and_out_of_combat():
    from types import SimpleNamespace
    from dofus_brain.server import Hub
    hub = object.__new__(Hub)
    run = AgentGoalRun(account_id=0, goal="quests", state="waiting_confirmation",
                       job_spec={"quest_preparation_phase": {"requirements": [
                           {"item_id": 55, "have": 0, "target_quantity": 1, "missing": 1}]}})
    hub._agent_goals = {0: run}
    hub._agent_goal_store = SimpleNamespace(save=lambda _: None)
    hub.agent_goal_payload = lambda _: {}
    hub.broadcast = lambda *args: None
    scheduled = []
    hub.loop = SimpleNamespace(call_soon=lambda fn: scheduled.append(fn))
    inventory = {"observed": True, "objects": [{"gid": 55, "quantity": 1}]}
    hub._update_gather_progress(0, {"inventory": inventory, "fight": {"active": True}})
    assert run.job_spec["gather_wake_pending"] and not scheduled
    run.state = "paused"
    hub._update_gather_progress(0, {"inventory": inventory, "fight": {"active": False}})
    assert run.job_spec["gather_wake_pending"] and not scheduled
    run.state = "waiting_confirmation"
    hub._update_gather_progress(0, {"inventory": inventory, "fight": {"active": False}})
    # It stays armed until the runner passes its input/UI barriers.
    assert run.job_spec["gather_wake_pending"] and len(scheduled) == 1


def test_unstarted_harvest_defers_node_but_started_harvest_is_not_skipped():
    from types import SimpleNamespace
    from dofus_brain.server import Hub, NativePendingAction
    hub = object.__new__(Hub)
    scheduled = []
    hub.loop = SimpleNamespace(call_soon=lambda fn: scheduled.append(fn))
    run = AgentGoalRun(account_id=0, goal="quests", job_kind="questing", state="waiting_confirmation",
                       job_spec={"quest_subgoal": {"target_kind": "resource"}})
    hub._agent_goals = {0: run}
    hub._network_status = {"state": "listening"}
    hub._selected_result = lambda: {"map_id": 123, "character": {"entity_id": 42}, "map_events": []}
    hub._agent_goal_store = SimpleNamespace(save=lambda value: None)
    hub.agent_goal_payload = lambda account: {}
    hub.broadcast = lambda *args: None
    pending = NativePendingAction("use_interactive", {"interactive_id": 537829, "harvest_item_id": 1782},
                                  {"map_id": 123, "map_last_offset": 100})
    assert hub._retry_unstarted_harvest(0, pending)
    assert "537829" in run.job_spec["quest_subgoal"]["deferred_resource_nodes"]["123"]
    assert run.state == "running" and len(scheduled) == 1
    run.set_state("waiting_confirmation")
    hub._selected_result = lambda: {"map_id": 123, "character": {"entity_id": 42}, "map_events": [
        {"kind": "interactive_used", "offset": 101, "element_id": 537829, "actor_id": 42}]}
    assert not hub._retry_unstarted_harvest(0, pending)
    # A local quest ingredient can be gathered without a subgoal.
    run.job_spec.pop("quest_subgoal")
    hub._selected_result = lambda: {"map_id": 123, "character": {"entity_id": 42}, "map_events": []}
    assert hub._retry_unstarted_harvest(0, pending)
    assert "537829" in run.job_spec["deferred_resource_nodes"]["123"]


def test_harvest_map_change_releases_profile_barrier_and_defers_node_on_source():
    from types import SimpleNamespace
    from dofus_brain.server import Hub, NativePendingAction

    hub = object.__new__(Hub)
    callbacks = []
    hub.loop = SimpleNamespace(call_soon=callbacks.append)
    run = AgentGoalRun(0, "Mine", job_kind="supervisor", state="waiting_confirmation",
                      job_spec={"quest_subgoal": {"target_kind": "resource"}, "workflow": {"steps": []}})
    hub._agent_goals = {0: run}
    hub._network_status = {"state": "listening"}
    hub._active_profile_id = "cra1"
    hub.account_manager = SimpleNamespace(active_account_id=0)
    hub._agent_goal_store = SimpleNamespace(save=lambda _: None)
    hub.agent_goal_payload = lambda _: {}
    hub.broadcast = lambda *args: None
    payload = {"map_id": 312, "character": {"entity_id": 42}, "flow": {"client_port": 9000}}
    hub._selected_result = lambda: payload
    pending = NativePendingAction("use_interactive", {"interactive_id": 537884, "harvest_item_id": 312},
                                  {"map_id": 314, "character_id": 42, "client_port": 9000})
    hub._profile_native_pending = {"cra1": pending}

    assert hub._observe_profile_native_pending("cra1", payload)["reason"] == "map changed before harvest"
    assert not hub._profile_native_pending
    assert "537884" in run.job_spec["quest_subgoal"]["deferred_resource_nodes"]["314"]
    assert "312" not in run.job_spec["deferred_resource_nodes"]
    assert run.state == "running" and len(callbacks) == 1


def test_farming_dismisses_unrelated_choices_without_interfering_with_quest_or_bank():
    from dofus_brain.server import Hub

    subgoal = {"target_kind": "resource"}
    standalone = AgentGoalRun(0, "Farm", job_kind="farming")
    mixed = AgentGoalRun(0, "Workflow", job_kind="supervisor",
                        job_spec={"quest_subgoal": subgoal, "workflow": {"steps": []}})
    quest = AgentGoalRun(0, "Quest", job_kind="questing", job_spec={"quest_subgoal": subgoal})
    assert Hub._farming_owns_unexpected_choices(standalone)
    assert Hub._farming_owns_unexpected_choices(mixed)
    assert not Hub._farming_owns_unexpected_choices(quest)
    mixed.job_spec["bank_trip"] = {"stage": "transferring"}
    assert not Hub._farming_owns_unexpected_choices(mixed)


def test_farming_arrival_fast_path_is_one_shot_after_confirmed_key_travel():
    from dofus_brain.server import Hub, NativePendingAction

    hub = object.__new__(Hub)
    run = AgentGoalRun(0, "Farm", job_kind="farming", state="waiting_confirmation")
    hub._agent_goals = {0: run}
    hub._active_profile_id = "cra1"
    hub._client_ui_observations = {}
    hub._confirmed_farm_arrivals = {}
    world = {"map_id": 25, "flow": {"client_port": 9000}}
    key = NativePendingAction("navigate_to_map", {"map_key_direction": "up"}, {"map_id": 24})
    click = NativePendingAction("navigate_to_map", {}, {"map_id": 24})

    hub._note_confirmed_farm_arrival(0, click, world)
    assert hub._take_confirmed_farm_arrival(0, run, world) is None
    hub._note_confirmed_farm_arrival(0, key, world)
    assert hub._take_confirmed_farm_arrival(0, run, world) is not None
    assert hub._take_confirmed_farm_arrival(0, run, world) is None
    hub._note_confirmed_farm_arrival(0, key, world)
    assert hub._take_confirmed_farm_arrival(0, run, {**world, "dialog": {"active": True}}) is None


@pytest.mark.parametrize("kind", ["farming", "questing"])
def test_unavailable_hunt_target_continues_standalone_or_workflow(kind):
    from types import SimpleNamespace
    from dofus_brain.server import Hub, NativePendingAction

    job = {"pending_hunt": {"map_id": 123, "entity_id": -45}}
    run = AgentGoalRun(account_id=0, goal="Farm", job_kind=kind, state="waiting_confirmation",
                       job_spec=job if kind == "farming" else {"quest_subgoal": job, "workflow": {"steps": []}})
    hub = object.__new__(Hub)
    hub._agent_goals = {0: run}
    hub._active_profile_id = "cra1"
    hub.account_manager = SimpleNamespace(active_account_id=0)
    hub._selected_result = lambda: {"map_id": 123, "fight": {"active": False}}
    hub._agent_goal_store = SimpleNamespace(save=lambda _: None)
    hub.agent_goal_payload = lambda _: {}
    hub.broadcast = lambda *args: None
    scheduled = []
    hub.loop = SimpleNamespace(call_soon=scheduled.append)
    pending = NativePendingAction("attack_monster_group", {"map_id_at_attack": 123, "group_id": -45}, {})

    assert not hub._retry_unstarted_hunt(0, "another-profile", run, pending)
    assert hub._retry_unstarted_hunt(0, "cra1", run, pending)
    actual_job = run.job_spec.get("quest_subgoal", run.job_spec)
    assert "pending_hunt" not in actual_job
    assert "-45" in actual_job["avoid_attack_groups"]["123"]
    assert run.state == "running" and len(scheduled) == 1


def test_recently_attempted_matches_only_the_same_structured_action():
    run = AgentGoalRun(account_id=1, goal="quest")
    run.record({"action": "talk_to_npc", "args": {"entity_id": -20000}}, "talk")

    assert run.recently_attempted("talk_to_npc", {"entity_id": -20000})
    assert not run.recently_attempted("talk_to_npc", {"entity_id": -20001})
    assert not run.recently_attempted("navigate_to_map", {"map_id": 154010371})
    run.record({"action": "talk_to_npc", "args": {"entity_id": -20001}, "reason": "read the guide"}, "talk again")
    assert run.recently_attempted("talk_to_npc", {"entity_id": -20001})


def test_repeated_dialogue_requires_two_talks_followed_by_replies():
    run = AgentGoalRun(account_id=1, goal="quest")
    run.record({"action": "talk_to_npc", "args": {"entity_id": -2}}, "talk")
    run.record({"action": "choose_dialogue_reply", "args": {"reply_id": 1}}, "reply")
    assert run.repeated_dialogue_entities() == set()
    run.record({"action": "talk_to_npc", "args": {"entity_id": -2}}, "talk")
    run.record({"action": "choose_dialogue_reply", "args": {"reply_id": 2}}, "reply")
    assert run.repeated_dialogue_entities() == {-2}


def test_quest_gathering_subgoal_preserves_parent_goal_across_restart(tmp_path):
    from types import SimpleNamespace
    from dofus_brain.server import Hub
    from dofus_brain.world.goal_runner import AgentGoalStore

    hub = object.__new__(Hub)
    hub._game_data = SimpleNamespace(item_info=lambda ident: {"name": "Blé"},
                                     _table=lambda name: {45: {"gatheredRessourceItem": 289}})
    subgoal = hub._make_farming_subgoal({"map_position": {"area_name": "Incarnam"}}, 289, 10, quest_id=1649)
    run = AgentGoalRun(account_id=1, goal="Complete my quests", job_kind="questing",
                       job_spec={"quest_subgoal": subgoal})
    store = AgentGoalStore(tmp_path)
    store.save(run)
    restored = store.load(1)
    assert restored.goal == "Complete my quests" and restored.job_kind == "questing"
    assert restored.job_spec["quest_subgoal"]["target_quantity"] == 10
    assert restored.job_spec["quest_subgoal"]["region"] == "Incarnam"


def test_shared_job_contract_and_results_survive_restart_per_account(tmp_path):
    from dofus_brain.world.goal_runner import AgentGoalStore
    from dofus_brain.world.orchestrator import LocalWorldOrchestrator
    subgoal = {"target_kind": "resource", "resource": "Blé", "item_id": 289,
               "target_quantity": 10, "have": 7, "region": "Incarnam",
               "parent_objective": "Bake bread"}
    run = AgentGoalRun(account_id=1, goal="Complete quests", job_kind="questing",
                       job_spec={"quest_subgoal": subgoal})
    job = run.job_contract()
    assert job["kind"] == "gather" and job["parent_goal"] == run.goal
    assert job["completion"] == [{"kind": "inventory_total", "item_id": 289, "target": 10, "current": 7}]
    run.record_job_result(subgoal, "gatherable_targets_met", "other source still needed")
    store = AgentGoalStore(tmp_path); store.save(run)
    restored = store.load(1)
    assert restored.job_contract()["latest_result"]["outcome"] == "gatherable_targets_met"
    assert store.load(2) is None
    compact = LocalWorldOrchestrator._compact_retry_context({}, {"current_job": job, "recent_job_results": restored.job_results})
    assert compact["current_job"]["kind"] == "gather"
    assert compact["recent_job_results"][0]["reason"] == "other source still needed"
    restored.job_spec["quest_preparation_active"] = False
    assert restored.job_contract()["kind"] == "questing"


def test_shared_job_contract_restores_older_goal_without_new_fields(tmp_path):
    import json
    from dofus_brain.world.goal_runner import AgentGoalStore
    store = AgentGoalStore(tmp_path)
    store.path(1).write_text(json.dumps({"account_id": 1, "goal": "Farm wheat", "job_kind": "farming",
                                         "job_spec": {"resource": "Blé", "region": "Incarnam"}}))
    restored = store.load(1)
    assert restored.job_results == []
    assert restored.job_contract()["target"] == "Blé"


def test_root_job_interruption_and_completion_preserve_distinct_results(tmp_path):
    from dofus_brain.world.goal_runner import AgentGoalStore
    spec = {"target_kind": "monster", "monster": "Piou", "region": "Astrub", "target_level": 40,
            "progression": {"current_level": 40}, "stats": {"wins": 12, "fights": 13, "xp_gained": 500}}
    run = AgentGoalRun(account_id=1, goal="Reach level 40", job_kind="farming", job_spec=spec)
    run.record_interruption("Paused by user")
    run.set_state("paused")
    assert run.job_results[-1]["outcome"] == "interrupted"
    run.set_state("running")
    run.complete("level target reached", {"character_level": 40, "source": "live game state"})
    run.complete("duplicate call")
    assert len(run.job_results) == 2
    assert run.job_results[-1]["stats"]["wins"] == 12
    spec["stats"]["wins"] = 99
    assert run.job_results[-1]["stats"]["wins"] == 12
    store = AgentGoalStore(tmp_path); store.save(run)
    restored = store.load(1)
    assert restored.state == "completed"
    assert restored.job_contract()["latest_result"]["evidence"]["character_level"] == 40


def test_hunting_subgoal_records_asset_drop_sources_without_claiming_conditions():
    from types import SimpleNamespace
    from dofus_brain.server import Hub
    from dofus_brain.world.map_data import GameDataProvider
    data = object.__new__(GameDataProvider)
    data._table = lambda name: {10: {"drops": [{"objectId": 55, "criterions": "unknown"}]},
                               11: {"globalDrops": [{"objectId": 55}]},
                               12: {"drops": [{"objectId": 56}]}}
    assert data.monster_drop_sources(55) == [10, 11]
    assert data.monster_drop_conditions(55) == ["unknown"]
    data._table = lambda name: {41: {"nameId": 200}} if name == "jobs" else {}
    data._texts = lambda: {200: "Chasseur"}
    assert data.job_name(41) == "Chasseur"
    data._table = lambda name: {10: {"drops": [{"objectId": 55, "criterions": "unknown"}]},
                               11: {"globalDrops": [{"objectId": 55}]},
                               12: {"drops": [{"objectId": 56}]}}
    hub = object.__new__(Hub)
    hub._game_data = SimpleNamespace(item_info=lambda _: {"name": "Meat"},
                                     monster_drop_sources=data.monster_drop_sources)
    job = hub._make_hunting_subgoal({"map_position": {"area_name": "Incarnam"}}, 55, 2)
    assert job["potential_drop_monster_ids"] == [10, 11]
    assert job["target_quantity"] == 2


def test_fight_confirmation_commits_hunt_to_quest_subgoal():
    from types import SimpleNamespace
    from dofus_brain.server import Hub
    hub = object.__new__(Hub)
    saved = []
    hub._agent_goal_store = SimpleNamespace(save=lambda run: saved.append(run))
    subgoal = {"target_kind": "monster", "pending_hunt": {"entity_id": 123, "map_id": 45, "signature": "piou"}}
    run = AgentGoalRun(account_id=1, goal="Complete my quest", job_kind="questing", job_spec={"quest_subgoal": subgoal})
    hub._commit_pending_hunt(run)
    assert "pending_hunt" not in subgoal
    assert subgoal["map_memory"]["45"]["hunt"]["fought_entity_ids"] == [123]
    assert subgoal["map_memory"]["45"]["hunt"]["fought_signatures"] == ["piou"]
    assert "map_memory" not in run.job_spec
    assert saved == [run]


def test_moving_monster_updates_quest_hunt_instead_of_losing_the_attempt():
    from types import SimpleNamespace
    from dofus_brain.server import Hub, NativePendingAction
    hub = object.__new__(Hub)
    hunt = {"entity_id": 123, "replans": 0}
    run = AgentGoalRun(account_id=1, goal="Quest", job_kind="questing", state="waiting_confirmation",
                       job_spec={"quest_subgoal": {"target_kind": "monster", "pending_hunt": hunt}})
    hub._agent_goals = {1: run}
    hub._agent_goal_store = SimpleNamespace(save=lambda _: None)
    hub._combat_debug = SimpleNamespace(record=lambda *args: None)
    hub._replan_moved_hunt(1, NativePendingAction("attack_monster_group", {"group_id": 123}, {}))
    assert hunt["replans"] == 1


def test_resource_farming_does_not_explore_or_continue_to_unobserved_interiors():
    from types import SimpleNamespace
    from dofus_brain.server import Hub

    hub = object.__new__(Hub)
    hub._game_data = SimpleNamespace(region_scope=lambda region: {"found": True, "map_ids": [1, 2, 3]})
    hub._map_assets = SimpleNamespace(position=lambda ident: {"world_map": -1 if ident == 2 else 2})
    calls = []
    def route(ident, result):
        calls.append(ident)
        return {"found": True, "execution": {"ready": True}, "hops": 1}
    hub.world_route_payload = route
    job = {"target_kind": "resource", "resource": "Goujon", "region": "Incarnam",
           "regional_target_map": 2, "map_memory": {}}
    target, _ = hub._farm_region_target(job, {"map_id": 1})
    assert target == 3
    assert 2 not in calls
    job["map_memory"]["2"] = {"ready_count": 2}
    job["regional_target_map"] = 2
    assert hub._farm_region_target(job, {"map_id": 1})[0] == 2


def test_resource_search_prefers_revisiting_a_known_source_subarea(monkeypatch):
    from types import SimpleNamespace

    import dofus_brain.server as server

    monkeypatch.setattr(server.time, "time", lambda: 1000)
    hub = object.__new__(server.Hub)
    hub._game_data = SimpleNamespace(
        region_scope=lambda _: {"found": True, "map_ids": [1, 2, 3, 4], "subarea_ids": [10, 11]},
        _table=lambda _: {10: {"mapIds": [1, 2]}, 11: {"mapIds": [3, 4]}},
    )
    hub._map_assets = SimpleNamespace(position=lambda mid: {"world_map": 1, "sub_area_id": 10 if mid <= 2 else 11})
    hub._map_observation_store = SimpleNamespace(resource_counts=lambda *_, **__: {4: 2})
    hub.world_route_payload = lambda mid, _: {"found": True, "execution": {"ready": True}, "hops": mid}
    job = {"region": "Coast and city", "target_kind": "resource", "item_id": 13285, "regional_target_map": 2,
           "map_memory": {"4": {"seen_at": 600, "ready_count": 0}}}
    assert hub._farm_region_target(job, {"map_id": 1})[0] == 4


def test_farming_route_plans_off_loop_on_private_job_copy():
    import asyncio
    import threading
    from dofus_brain.server import Hub

    async def exercise():
        hub = object.__new__(Hub)
        loop_thread = threading.get_ident()
        threads = []
        job = {"region": "Incarnam", "map_memory": {"2": {"visited": 1}}}
        def plan(spec, result):
            threads.append(threading.get_ident())
            spec["map_memory"]["2"]["visited"] = 9
            spec["regional_target_map"] = 3
            return 3, None
        hub._farm_region_target = plan
        planned, before, candidate = await hub._plan_farm_region_async(job, {"map_id": 1})
        assert planned == (3, None) and threads[0] != loop_thread
        assert job == before and job["map_memory"]["2"]["visited"] == 1
        assert candidate["regional_target_map"] == 3 and candidate["map_memory"]["2"]["visited"] == 9
    asyncio.run(exercise())


def test_farming_search_is_discarded_after_switch_interrupt_or_changed_world():
    from copy import deepcopy
    from types import SimpleNamespace
    from dofus_brain.server import Hub
    hub = object.__new__(Hub)
    hub.account_manager = SimpleNamespace(active_account_id=1)
    hub._active_profile_id = "cra"
    job = {"region": "Incarnam"}
    run = AgentGoalRun(account_id=1, goal="Farm", state="running", job_spec=job)
    hub._agent_goals = {1: run}
    before = deepcopy(job)
    snapshot = {"map_id": 12, "character": {"cell": 5}}
    check = lambda latest=snapshot: hub._farm_search_is_current(1, "cra", run, job, before, False, snapshot, latest)
    assert check()
    hub._active_profile_id = "other"
    assert not check()
    hub._active_profile_id = "cra"
    hub.account_manager.active_account_id = 2
    assert not check()
    hub.account_manager.active_account_id = 1
    run.state = "paused"
    assert not check()
    run.state = "running"
    assert not check({"map_id": 12, "character": {"cell": 6}})
    assert not check({"map_id": 12, "character": {"cell": 5}, "fight": {"active": True}})
    assert not check({"map_id": 12, "character": {"cell": 5}, "dialog": {"message_id": 123}})
    assert not check({"map_id": 12, "character": {"cell": 5, "server_id": 8}})
    assert not check({"map_id": 12, "character": {"cell": 5}, "craft": {"skill_id": 27}})
    assert not check({"map_id": 12, "character": {"cell": 5}, "market": {"house_open": True}})
    job["requirements"] = [{"item_id": 1, "missing": 0}]
    assert not check()  # Inventory progress changed the active job while routing.
    job.pop("requirements")
    run.job_spec = dict(job)  # Same content, different active job.
    assert not check()


def test_farming_target_resolves_monster_names_without_turning_drops_into_mobs():
    from types import SimpleNamespace
    from dofus_brain.server import Hub
    hub = object.__new__(Hub)
    hub._game_data = SimpleNamespace(region_scope=lambda _: {"monster_names": ["Tofu Chimérique", "Bouftou"]})
    monster = {"target_kind": "resource", "resource": "tofu chimerique", "region": "Incarnam"}
    hub._resolve_farm_target_kind(monster)
    assert monster["target_kind"] == "monster"
    family = {"target_kind": "resource", "resource": "tofus", "region": "Incarnam"}
    hub._resolve_farm_target_kind(family)
    assert family["target_kind"] == "monster"
    drop = {"target_kind": "resource", "resource": "plume de tofu", "region": "Incarnam"}
    hub._resolve_farm_target_kind(drop)
    assert drop["target_kind"] == "resource"


def test_quest_gathering_prefers_subareas_with_any_missing_ingredient():
    from types import SimpleNamespace
    from dofus_brain.server import Hub
    hub = object.__new__(Hub)
    subareas = {10: {"harvestables": [1782], "mapIds": [2]},
                11: {"harvestables": [421], "mapIds": [3]},
                12: {"harvestables": [289], "mapIds": [4]}}
    hub._game_data = SimpleNamespace(region_scope=lambda _: {"found": True, "map_ids": [1, 2, 3, 4], "subarea_ids": [10, 11, 12]},
                                     _table=lambda name: subareas)
    hub._map_assets = SimpleNamespace(position=lambda _: {"world_map": 2})
    hub.world_route_payload = lambda ident, result: {"found": True, "execution": {"ready": True}, "hops": {2: 3, 3: 2, 4: 1}[ident]}
    job = {"target_kind": "resource", "region": "Incarnam", "gatherable_item_ids": [1782, 421],
           "requirements": [{"item_id": 1782, "missing": 4}, {"item_id": 421, "missing": 4}]}
    assert hub._farm_region_target(job, {"map_id": 1})[0] == 3


def test_quest_gathering_uses_historically_observed_resource_maps(tmp_path):
    from types import SimpleNamespace
    from dofus_brain.server import Hub
    from dofus_brain.world.map_observations import MapObservationStore
    hub = object.__new__(Hub)
    hub._map_observation_store = MapObservationStore(tmp_path / "atlas.sqlite3")
    hub._map_observation_store.observe({"map_id": 3, "interactives": [{"id": 7, "resource_id": 1782}]}, 10)
    hub._game_data = SimpleNamespace(region_scope=lambda _: {"found": True, "map_ids": [1, 2, 3]})
    hub._map_assets = SimpleNamespace(position=lambda _: {"world_map": 2})
    hub.world_route_payload = lambda ident, result: {"found": True, "execution": {"ready": True}, "hops": ident}
    job = {"target_kind": "resource", "region": "Incarnam", "item_id": 1782}
    assert hub._farm_region_target(job, {"map_id": 1})[0] == 3


def test_quest_gathering_can_return_to_historically_observed_interior(tmp_path):
    from types import SimpleNamespace
    from dofus_brain.server import Hub
    from dofus_brain.world.map_observations import MapObservationStore
    hub = object.__new__(Hub)
    hub._map_observation_store = MapObservationStore(tmp_path / "atlas.sqlite3")
    hub._map_observation_store.observe({"map_id": 2, "interactives": [{"id": 7, "resource_id": 1782, "available": True}]}, 10)
    hub._game_data = SimpleNamespace(region_scope=lambda _: {"found": True, "map_ids": [1, 2, 3]})
    hub._map_assets = SimpleNamespace(position=lambda mid: {"world_map": -1 if mid == 2 else 2})
    hub.world_route_payload = lambda ident, result: {"found": True, "execution": {"ready": True}, "hops": 1}
    job = {"target_kind": "resource", "region": "Incarnam", "item_id": 1782}
    assert hub._farm_region_target(job, {"map_id": 1})[0] == 2


def test_gathering_prefers_confirmed_map_over_legacy_unknown_sighting(tmp_path):
    from types import SimpleNamespace
    from dofus_brain.server import Hub
    from dofus_brain.world.map_observations import MapObservationStore
    hub = object.__new__(Hub)
    hub._map_observation_store = MapObservationStore(tmp_path / "atlas.sqlite3")
    hub._map_observation_store.observe({"map_id": 2, "interactives": [{"id": 7, "resource_id": 1782}]}, 10)
    hub._map_observation_store.observe({"map_id": 3, "interactives": [{"id": 8, "resource_id": 1782, "available": True}]}, 11)
    hub._game_data = SimpleNamespace(region_scope=lambda _: {"found": True, "map_ids": [1, 2, 3]})
    hub._map_assets = SimpleNamespace(position=lambda _: {"world_map": 2})
    hub.world_route_payload = lambda ident, result: {"found": True, "execution": {"ready": True}, "hops": ident}
    assert hub._farm_region_target({"target_kind": "resource", "region": "Incarnam", "item_id": 1782}, {"map_id": 1})[0] == 3


def test_gathering_route_replans_when_remaining_ingredients_change(tmp_path):
    from types import SimpleNamespace
    from dofus_brain.server import Hub
    from dofus_brain.world.map_observations import MapObservationStore
    hub = object.__new__(Hub)
    hub._map_observation_store = MapObservationStore(tmp_path / "atlas.sqlite3")
    hub._map_observation_store.observe({"map_id": 2, "interactives": [{"id": 7, "resource_id": 10}]}, 10)
    hub._map_observation_store.observe({"map_id": 3, "interactives": [{"id": 8, "resource_id": 20}]}, 10)
    hub._game_data = SimpleNamespace(region_scope=lambda _: {"found": True, "map_ids": [1, 2, 3]})
    hub._map_assets = SimpleNamespace(position=lambda _: {"world_map": 2})
    hub.world_route_payload = lambda ident, result: {"found": True, "execution": {"ready": True}, "hops": 1}
    job = {"target_kind": "resource", "region": "Incarnam", "gatherable_item_ids": [10, 20],
           "requirements": [{"item_id": 10, "missing": 1}, {"item_id": 20, "missing": 0}]}
    assert hub._farm_region_target(job, {"map_id": 1})[0] == 2
    job["map_memory"] = {"2": {"ready_count": 5, "seen_at": 1}}
    job["requirements"][0]["missing"] = 0
    job["requirements"][1]["missing"] = 1
    assert hub._farm_region_target(job, {"map_id": 1})[0] == 3


def test_hunting_prefers_map_with_historical_matching_monsters(tmp_path):
    from types import SimpleNamespace
    from dofus_brain.server import Hub
    from dofus_brain.world.map_observations import MapObservationStore
    hub = object.__new__(Hub)
    hub._map_observation_store = MapObservationStore(tmp_path / "atlas.sqlite3")
    hub._map_observation_store.observe({"map_id": 3, "character": {"server_id": 7},
                                       "groups": [{"members": [{"monster_id": 123}]}]}, 10)
    hub._game_data = SimpleNamespace(region_scope=lambda _: {"found": True, "map_ids": [1, 2, 3]})
    hub._map_assets = SimpleNamespace(position=lambda _: {"world_map": 2})
    hub.world_route_payload = lambda ident, result: {"found": True, "execution": {"ready": True}, "hops": ident}
    # A real quest hunt has both the target item and its potential monster
    # sources; the item must not switch this into resource-map lookup.
    job = {"target_kind": "monster", "region": "Incarnam", "item_id": 1782,
           "potential_drop_monster_ids": [123]}
    assert hub._farm_region_target(job, {"map_id": 1, "character": {"server_id": 7}})[0] == 3


def test_named_hunt_uses_catalog_and_historical_matching_sightings(tmp_path):
    from types import SimpleNamespace
    from dofus_brain.server import Hub
    from dofus_brain.world.map_observations import MapObservationStore
    hub = object.__new__(Hub)
    hub._map_observation_store = MapObservationStore(tmp_path / "atlas.sqlite3")
    hub._map_observation_store.observe({"map_id": 3, "character": {"server_id": 7},
                                       "groups": [{"members": [{"monster_id": 123}]}]}, 10)
    hub._game_data = SimpleNamespace(region_scope=lambda _: {"found": True, "map_ids": [1, 2, 3]},
                                     monster_ids_matching=lambda _: {123})
    hub._map_assets = SimpleNamespace(position=lambda _: {"world_map": 2})
    hub.world_route_payload = lambda ident, result: {"found": True, "execution": {"ready": True}, "hops": ident}
    job = {"target_kind": "monster", "region": "Astrub", "monster": "pious",
           "progression": {"model_review": {"target_map_id": 2}}}
    assert hub._farm_region_target(job, {"map_id": 1, "character": {"server_id": 7}})[0] == 3


def test_named_hunt_revisits_known_spawns_after_cooldown_instead_of_exploring_entire_region(tmp_path):
    from types import SimpleNamespace
    from dofus_brain.server import Hub
    from dofus_brain.world.map_observations import MapObservationStore
    hub = object.__new__(Hub)
    hub._map_observation_store = MapObservationStore(tmp_path / "atlas.sqlite3")
    hub._map_observation_store.observe({"map_id": 3, "character": {"server_id": 7},
                                       "groups": [{"members": [{"monster_id": 123}]}]}, 10)
    hub._game_data = SimpleNamespace(region_scope=lambda _: {"found": True, "map_ids": [1, 2, 3]},
                                     monster_ids_matching=lambda _: {123})
    hub._map_assets = SimpleNamespace(position=lambda _: {"world_map": 2})
    hub.world_route_payload = lambda ident, result: {"found": True, "execution": {"ready": True}, "hops": ident}
    job = {"target_kind": "monster", "region": "Astrub", "monster": "pious",
           "map_memory": {"3": {"seen_at": 10, "cooldown_until": 1}}}
    assert hub._farm_region_target(job, {"map_id": 1, "character": {"server_id": 7}})[0] == 3


def test_farm_navigation_timeout_temporarily_excludes_failed_destination():
    from dofus_brain.server import Hub
    from dofus_brain.world.goal_runner import AgentGoalRun


def test_two_monster_packs_exclude_named_families_but_singles_remain_allowed():
    from dofus_brain.server import Hub
    hub = object.__new__(Hub)
    spec = {"target_kind": "monster", "min_pack_size": 1, "max_pack_size": 2,
            "multi_pack_excluded_monsters": ["Sanglier", "Cochon de Lait"]}
    groups = [
        {"entity_id": -1, "members": [{"name": "Berger Porkass"}, {"name": "Cavalier Porkass"}]},
        {"entity_id": -2, "members": [{"name": "Berger Porkass"}, {"name": "Cochon de Lait"}]},
        {"entity_id": -3, "members": [{"name": "Sanglier des Plaines"}, {"name": "Berger Porkass"}]},
        {"entity_id": -4, "members": [{"name": "Cochon de Lait"}]},
        {"entity_id": -5, "members": [{"name": "Berger Porkass"}, {"name": ""}]},
    ]
    assessed = [{"entity_id": g["entity_id"], "cell": 200-i, "members": len(g["members"]), "total_level": 40}
                for i, g in enumerate(groups)]
    result = {"map_id": 1, "character": {"level": 50, "cell": 200}, "groups": groups}
    chosen, _ = hub._choose_hunt_pack(spec, result, assessed)
    assert chosen["entity_id"] == -1
    chosen, _ = hub._choose_hunt_pack(spec, result, assessed[1:])
    assert chosen["entity_id"] == -4


def test_farming_skips_blocked_transition_for_all_routes_using_it():
    from dofus_brain.server import Hub
    import time

    run = AgentGoalRun(account_id=0, goal="farm", job_kind="farming",
                       job_spec={"regional_target_map": 241445377, "regional_search_cursor": {"offset": 1}})
    assert Hub._avoid_farming_transition(run, {"source_map_id": 154010883, "map_id": 241445377})
    assert "regional_target_map" not in run.job_spec and "regional_search_cursor" not in run.job_spec
    blocked = run.job_spec["blocked_farm_transitions"]
    bad = {"steps": [{"from_map_id": 1, "to_map_id": 154010883},
                     {"from_map_id": 154010883, "to_map_id": 241445377}]}
    good = {"steps": [{"from_map_id": 154010883, "to_map_id": 154010882}]}
    assert not Hub._farm_route_avoids_blocked_transitions(bad, blocked, time.time())
    assert Hub._farm_route_avoids_blocked_transitions(good, blocked, time.time())
    assert Hub._farm_route_avoids_blocked_transitions(bad, blocked, time.time() + 301)
    assert not Hub._avoid_farming_transition(run, {"map_id": 1})
    run = AgentGoalRun(0, "farm", job_kind="farming", job_spec={"regional_target_map": 42})
    Hub._mark_farming_timeout(run, "navigate_to_map", {"map_id": 1})
    assert "regional_target_map" not in run.job_spec
    assert run.job_spec["unreachable_farm_targets"]["42"] > 0


def test_resource_shortlist_keeps_known_map_in_large_region_without_subarea_hints(tmp_path):
    from types import SimpleNamespace
    from dofus_brain.server import Hub
    from dofus_brain.world.map_observations import MapObservationStore
    hub = object.__new__(Hub)
    hub._map_observation_store = MapObservationStore(tmp_path / "atlas.sqlite3")
    hub._map_observation_store.observe({"map_id": 200, "interactives": [{"id": 7, "resource_id": 1782}]}, 10)
    hub._game_data = SimpleNamespace(region_scope=lambda _: {"found": True, "map_ids": list(range(1, 201))})
    hub._map_assets = SimpleNamespace(position=lambda _: {"world_map": 2})
    calls = []
    def route(ident, result):
        calls.append(ident)
        return {"found": True, "execution": {"ready": True}, "hops": ident}
    hub.world_route_payload = route
    job = {"target_kind": "resource", "region": "Incarnam", "item_id": 1782}
    assert hub._farm_region_target(job, {"map_id": 1})[0] == 200
    assert 200 in calls and len(calls) <= 96


def test_regional_search_continues_after_unroutable_first_batch():
    from types import SimpleNamespace
    from dofus_brain.server import Hub
    hub = object.__new__(Hub)
    hub._game_data = SimpleNamespace(region_scope=lambda _: {"found": True, "map_ids": list(range(1, 201))})
    hub._map_assets = SimpleNamespace(position=lambda _: {"world_map": 2})
    hub.world_route_payload = lambda ident, result: {"found": ident == 200, "execution": {"ready": ident == 200}, "hops": 1}
    job = {"target_kind": "resource", "region": "Incarnam", "item_id": 1782}
    first, reason = hub._farm_region_target(job, {"map_id": 1})
    assert first is None and "continuing the search" in reason
    second, _ = hub._farm_region_target(job, {"map_id": 1})
    if second is None:
        second, _ = hub._farm_region_target(job, {"map_id": 1})
    assert second == 200 and "regional_search_cursor" not in job


def test_farming_recheck_can_schedule_its_next_pass():
    import asyncio
    from types import SimpleNamespace
    from dofus_brain.server import Hub

    async def exercise():
        hub = object.__new__(Hub)
        hub._farming_retry_tasks = {}
        run = SimpleNamespace(job_kind="farming", job_spec={}, state="waiting_confirmation")
        run.set_state = lambda state: setattr(run, "state", state)
        hub._agent_goals = {1: run}
        hub._agent_goal_store = SimpleNamespace(save=lambda _: None)
        hub.broadcast = lambda *args: None
        hub.agent_goal_payload = lambda _: {}
        passes = []
        async def advance(account_id):
            passes.append(account_id)
            if len(passes) < 3:
                run.state = "waiting_confirmation"
                hub._schedule_farming_recheck(account_id, delay_s=0)
        hub._advance_agent_goal = advance
        hub._schedule_farming_recheck(1, delay_s=0)
        for _ in range(10):
            await asyncio.sleep(0)
        assert passes == [1, 1, 1]
    asyncio.run(exercise())


def test_agent_status_identifies_scheduled_farming_search(config_dir):
    from types import SimpleNamespace
    from dofus_brain.config import BrainConfig
    from dofus_brain.mock_control import MockController
    from dofus_brain.server import create_app
    hub = create_app(mock=True, controller=MockController(), config=BrainConfig.load(config_dir)).state.hub
    account = hub.account_manager.active_account_id
    run = AgentGoalRun(account_id=account, goal="farm", job_kind="farming", state="waiting_confirmation",
                       job_spec={"regional_search_cursor": {"offset": 96}})
    hub._agent_goals[account] = run
    hub._farming_retry_tasks[account] = SimpleNamespace(done=lambda: False)
    hub.action_status_payload = lambda: {"pending": {}}
    hub._selected_result = lambda: {}
    assert hub.agent_goal_payload(account)["activity"]["detail"] == "searching more maps"
    run.job_spec.pop("regional_search_cursor")
    assert hub.agent_goal_payload(account)["activity"]["detail"] == "waiting to recheck farming state"
    run.job_spec.update({"waiting_for_quest_update": "signature",
                         "waiting_for_quest_update_reason": "craft quantity complete; waiting for quest validation"})
    assert hub.agent_goal_payload(account)["activity"]["detail"] == "craft quantity complete; waiting for quest validation"
    run.job_spec.pop("waiting_for_quest_update")
    run.job_spec["craft_job"] = {"name": "Pain d'Incarnam"}
    hub.action_status_payload = lambda: {"pending": {"native_ui": {"action": "craft_fuse"}}}
    assert hub.agent_goal_payload(account)["activity"]["detail"] == "crafting Pain d'Incarnam; waiting for the result"
def test_deferred_starter_retries_only_after_quest_progress():
    from dofus_brain.server import Hub
    from dofus_brain.world.goal_runner import AgentGoalRun
    run = AgentGoalRun(0, "successes", job_kind="questing")
    run.job_spec["deferred_starter_signatures"] = {"1638": "before"}
    run.starter_dialogue_passes["1638"] = 2
    assert not Hub._starter_eligible_after_progress(run, 1638, "before")
    assert Hub._starter_eligible_after_progress(run, 1638, "after")
    assert "1638" not in run.starter_dialogue_passes
    assert "1638" not in run.job_spec["deferred_starter_signatures"]



def test_quest_progress_cache_invalidates_on_live_inputs():
    from types import SimpleNamespace
    from dofus_brain.server import Hub
    hub = object.__new__(Hub)
    hub.account_manager = SimpleNamespace(active_account_id=0)
    hub._agent_goals = {}
    snapshot = {'map_id': 1, 'quests': {'active': [], 'completed': []}, 'interactives': []}
    hub._selected_result = lambda: snapshot
    calls = []
    hub._compute_quest_progress_payload = lambda result: calls.append(1) or {'count': len(calls)}
    assert hub.quest_progress_payload()['count'] == 1
    assert hub.quest_progress_payload()['count'] == 1
    snapshot['quests']['active'].append({'quest_id': 7})
    assert hub.quest_progress_payload()['count'] == 2
    snapshot['interactives'].append({'id': 9, 'cell': 10})
    assert hub.quest_progress_payload()['count'] == 3
    snapshot['map_id'] = 2
    assert hub.quest_progress_payload()['count'] == 4
def test_repeated_error_detects_five_consecutive_identical_failures():
    from dofus_brain.world.goal_runner import AgentGoalRun
    run = AgentGoalRun(account_id=0, goal="quest")
    for _ in range(4):
        run.say("agent", "No route", kind="error")
    assert run.repeated_error() is None
    run.say("agent", "No route", kind="error")
    assert run.repeated_error() == "No route"
    run.say("system", "Trying another route", kind="status")
    assert run.repeated_error() is None


def test_achievement_scope_ignores_unrelated_active_quests():
    from dofus_brain.world.goal_runner import success_scope
    progress = {"actions": [{"quest_id": 1655}, {"quest_id": 1633}]}
    plan = {"active_quest_plans": [{"quest_id": 1958}, {"quest_id": 2005}]}
    active, scoped = success_scope(progress, {1958, 2005}, plan)
    assert active == set() and scoped["active_quest_plans"] == []
    plan["active_quest_plans"].append({"quest_id": 1655})
    active, scoped = success_scope(progress, {1958, 1655}, plan)
    assert active == {1655} and scoped["active_quest_plans"] == [{"quest_id": 1655}]


def test_achievement_scope_ignores_stale_active_completed_quest():
    from dofus_brain.world.goal_runner import success_scope
    progress = {"actions": [
        {"quest_id": 1655, "status": "done"},
        {"quest_id": 1633, "status": "will_do", "route_rank": 1},
    ]}
    active, _ = success_scope(progress, {1655, 1958}, {})
    assert active == set()
    progress["actions"].append({"quest_id": 1655, "status": "doing"})
    active, _ = success_scope(progress, {1655}, {})
    assert active == {1655}
