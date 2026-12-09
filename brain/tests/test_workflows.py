import asyncio
from types import SimpleNamespace

import pytest

from dofus_brain.server import Hub
from dofus_brain.world.goal_runner import AgentGoalRun
from dofus_brain.world.workflows import make_workflow, next_work_step


def test_ordered_workflow_uses_confirmed_inventory_then_confirmed_crafts():
    plan = make_workflow("Profession", [
        {"type": "gather", "items": [{"item_id": 1, "quantity": 3}, {"item_id": 2, "quantity": 2}]},
        {"type": "hunt", "item_id": 3, "quantity": 1, "region": "Incarnam"},
        {"type": "craft", "item_id": 4, "quantity": 2},
        {"type": "bank", "all_resources": True},
    ])
    assert next_work_step(plan, {})["progress"]["state"] == "waiting_inventory"
    inventory = {"observed": True, "objects": [{"gid": 1, "quantity": 3}, {"gid": 2, "quantity": 1}]}
    step = next_work_step(plan, inventory)
    assert step["type"] == "gather" and step["progress"]["items"][1]["missing"] == 1
    inventory["objects"].extend([{"gid": 2, "quantity": 1}, {"gid": 3, "quantity": 1}])
    step = next_work_step(plan, inventory)
    assert step["type"] == "craft" and plan["current_index"] == 2
    step["crafted"] = 1
    assert next_work_step(plan, inventory)["type"] == "craft"
    step["crafted"] = 2
    assert next_work_step(plan, inventory)["progress"]["state"] == "bank_pending"
    assert plan["steps"][0]["status"] == "done" and plan["steps"][3]["status"] == "doing"


def test_mixed_workflow_waits_for_pods_and_moves_to_bank_at_threshold():
    plan = make_workflow("Incarnam", [{"type": "mixed", "region": "Incarnam", "min_pack_size": 3},
                                       {"type": "bank", "all_resources": True}])
    assert next_work_step(plan, {})["progress"]["state"] == "waiting_pods"
    assert next_work_step(plan, {"weight": 99, "weight_max": 100})["type"] == "mixed"
    assert next_work_step(plan, {"weight": 100, "weight_max": 100})["type"] == "bank"
    continuous = make_workflow("Bank and continue", [{"type": "mixed", "region": "Incarnam"}], bank_at_pods=95)
    assert next_work_step(continuous, {"weight": 100, "weight_max": 100})["type"] == "mixed"


def test_workflow_waits_for_destination_interactives_before_rerouting():
    hub = object.__new__(Hub)
    hub._agent_goal_store = SimpleNamespace(save=lambda run: None)
    hub._game_data = SimpleNamespace(recipe_info=lambda _: {
        "job_id": 28, "level": 1, "skill_id": 27, "ingredients": [{"gid": 289, "quantity": 4}]
    })
    waits = []
    hub._schedule_farming_recheck = lambda _, delay_s: waits.append(delay_s)
    workflow = make_workflow("Craft", [{"type": "craft", "item_id": 468, "quantity": 1}])
    run = AgentGoalRun(0, "Craft", job_spec={"workflow": workflow})
    run.last_action = {"action": "navigate_to_map", "args": {"map_id": 153354242},
                       "reason": "reach the workflow recipe workshop"}
    result = {"inventory": {"observed": True, "objects": [{"gid": 289, "quantity": 4, "position": 63}]},
              "jobs": [{"job_id": 28, "level": 6}],
              "map_events": [{"kind": "map_snapshot", "map_id": 154010372}]}
    assert asyncio.run(hub._advance_workflow(run, result, SimpleNamespace(map_id=153354242)))
    assert run.state == "waiting_confirmation"
    assert waits == [.5] and "checked_workshop_maps" not in workflow["steps"][0]


@pytest.mark.parametrize("steps", [
    [{"type": "gather", "items": [{"item_id": 1, "quantity": 0}]}],
    [{"type": "mixed", "region": "Incarnam", "min_pack_size": 9}],
    [{"type": "bank", "items": []}],
    [{"type": "fake"}],
])
def test_workflow_rejects_invalid_steps(steps):
    with pytest.raises(ValueError):
        make_workflow("Test", steps)


def test_mixed_dispatch_uses_existing_farming_job_without_quest():
    hub = object.__new__(Hub)
    hub._agent_goal_store = SimpleNamespace(save=lambda run: None)
    plan = make_workflow("Incarnam", [{"type": "mixed", "region": "Incarnam", "min_pack_size": 3}])
    run = AgentGoalRun(0, "Workflow: Incarnam", job_kind="supervisor", job_spec={"workflow": plan})
    result = {"inventory": {"observed": True, "weight": 30, "weight_max": 100}}
    assert asyncio.run(hub._advance_workflow(run, result, None)) is False
    subgoal = run.job_spec["quest_subgoal"]
    assert subgoal["mixed_mode"] and subgoal["min_pack_size"] == 3 and subgoal["region"] == "Incarnam"


def test_bank_step_stays_pending_without_claiming_a_deposit():
    hub = object.__new__(Hub)
    hub._agent_goal_store = SimpleNamespace(save=lambda run: None)
    hub._game_data = SimpleNamespace(recipe_info=lambda _: None)
    waits = []
    hub._schedule_farming_recheck = waits.append
    plan = make_workflow("Bank", [{"type": "bank", "all_resources": True}])
    run = AgentGoalRun(0, "Workflow: Bank", job_kind="supervisor", job_spec={"workflow": plan})
    result = {"inventory": {"observed": True, "objects": [
        {"uid": 7, "gid": 1, "name": "Wheat", "quantity": 6, "weight": 2, "position": 63, "category_id": 2},
    ]}}
    assert asyncio.run(hub._advance_workflow(run, result, None)) is True
    assert run.state == "waiting_confirmation" and waits == [0]
    assert plan["steps"][0]["progress"]["state"] == "bank_pending"
    assert plan["current_index"] == 0


def test_gather_workflow_routes_only_to_resources_unlocked_at_observed_levels():
    hub = object.__new__(Hub)
    hub._agent_goal_store = SimpleNamespace(save=lambda run: None)
    hub._game_data = SimpleNamespace(
        gathering_requirements=lambda ids: {1: {(2, 10)}, 3: {(4, 1)}},
        item_info=lambda item_id: {"name": str(item_id)},
    )
    hub._make_farming_subgoal = lambda result, item_id, quantity, region: {"item_id": item_id, "region": region}
    plan = make_workflow("Gather", [{"type": "gather", "region": "Incarnam",
                                     "items": [{"item_id": 1, "quantity": 2}, {"item_id": 3, "quantity": 4}]}])
    import time
    deferred = {"153880324": {"489678": time.time() + 120, "489679": time.time() - 1}}
    run = AgentGoalRun(0, "Gather", job_kind="supervisor",
                      job_spec={"workflow": plan, "deferred_resource_nodes": deferred})
    result = {"inventory": {"observed": True, "objects": []}, "jobs": [
        {"job_id": 2, "level": 9}, {"job_id": 4, "level": 1},
    ]}
    assert asyncio.run(hub._advance_workflow(run, result, None)) is False
    subgoal = run.job_spec["quest_subgoal"]
    assert subgoal["deferred_resource_nodes"] == {"153880324": {"489678": deferred["153880324"]["489678"]}}
    assert subgoal["item_id"] == 3 and subgoal["gatherable_item_ids"] == [3]
    assert all(item["missing"] > 0 for item in subgoal["requirements"])


def test_workflow_craft_delegates_missing_gatherables_before_workshop_travel():
    hub = object.__new__(Hub)
    hub._agent_goal_store = SimpleNamespace(save=lambda run: None)
    hub._game_data = SimpleNamespace(
        recipe_info=lambda _: {"name": "Flour", "skill_id": 27, "job_id": 2, "level": 1,
                               "ingredients": [{"gid": 1, "quantity": 3}, {"gid": 4, "quantity": 2}]},
        gathering_requirements=lambda ids: {1: {(2, 1)}},
        item_info=lambda item_id: {"name": str(item_id)},
    )
    hub._make_farming_subgoal = lambda result, item_id, quantity, region: {"item_id": item_id, "region": region}
    plan = make_workflow("Craft", [{"type": "craft", "item_id": 5, "quantity": 2, "region": "Incarnam"}])
    run = AgentGoalRun(0, "Craft", job_kind="supervisor", job_spec={"workflow": plan})
    result = {"inventory": {"observed": True, "objects": [{"gid": 1, "quantity": 1}]}, "jobs": [{"job_id": 2, "level": 1}]}
    assert asyncio.run(hub._advance_workflow(run, result, None)) is False
    job = run.job_spec["quest_subgoal"]
    assert job["gatherable_item_ids"] == [1] and job["region"] == "Incarnam"
    assert [(row["item_id"], row["missing"]) for row in job["requirements"]] == [(1, 2), (4, 2)]
    assert plan["steps"][0]["crafted"] == 0


def test_workflow_uses_planned_workshop_and_remembers_a_stale_location():
    from dofus_brain.world.state import WorldState

    hub = object.__new__(Hub)
    hub._agent_goal_store = SimpleNamespace(save=lambda run: None)
    hub._game_data = SimpleNamespace(recipe_info=lambda _: {"name": "Flour", "skill_id": 27, "job_id": 2,
                                                            "level": 1, "ingredients": []})
    plan = make_workflow("Craft", [{"type": "craft", "item_id": 5, "quantity": 1}])
    plan["steps"][0]["location"] = {"map_id": 2, "evidence": "historical_workshop"}
    run = AgentGoalRun(0, "Craft", job_spec={"workflow": plan})
    hub._agent_goals = {0: run}
    result = {"map_id": 1, "inventory": {"observed": True, "objects": []}, "jobs": [{"job_id": 2, "level": 1}]}
    hub._selected_result = lambda: result
    hub._farm_world_changed = lambda *_: False
    hub.world_route_payload = lambda target, _: {"found": True, "execution": {"ready": True}}
    hub._workshop_on_current_map = lambda state, *_: (99, None) if state.map_id == 3 else (None, None)
    hub._find_workshop_destination = lambda *_, **__: (0, 3, 5)
    actions = []
    def execute(action, args, reason, *, native):
        assert native
        actions.append((action, args))
        return {"sent": True}
    hub.execute_agent_intent = execute

    for map_id in (1, 2, 3):
        result["map_id"] = map_id
        result["map_events"] = [{"kind": "map_snapshot", "map_id": map_id}]
        run.set_state("running")
        assert asyncio.run(hub._advance_workflow(run, result, WorldState.from_scan(result)))

    assert actions == [("navigate_to_map", {"map_id": 2}), ("navigate_to_map", {"map_id": 3, "target_zone_id": 5}),
                       ("use_interactive", {"element_id": 99})]
    assert plan["steps"][0]["checked_workshop_maps"] == [1, 2]


def test_mixed_workflow_persists_selection_and_preserves_legacy_gather_all():
    hub = object.__new__(Hub)
    hub._agent_goal_store = SimpleNamespace(save=lambda run: None)
    hub._game_data = SimpleNamespace(item_info=lambda gid: {"name": {312: "Fer", 421: "Ortie"}[gid]})
    for config, expected in [
        ({}, {}),
        ({"resource_ids": [421, 312, 421], "prefer_fights": True},
         {"resource_ids": [312, 421], "resource_names": ["Fer", "Ortie"], "prefer_fights": True}),
        ({"resource_ids": [], "prefer_fights": True},
         {"resource_ids": [], "resource_names": [], "prefer_fights": True}),
    ]:
        workflow = make_workflow("Incarnam", [{"type": "mixed", "region": "Incarnam", **config}])
        run = AgentGoalRun(0, "Workflow: Incarnam", job_spec={"workflow": workflow})
        assert not asyncio.run(hub._advance_workflow(run, {"inventory": {"weight": 20, "weight_max": 100}}, None))
        subgoal = run.job_spec["quest_subgoal"]
        assert {k: subgoal[k] for k in ("resource_ids", "resource_names", "prefer_fights") if k in subgoal} == expected
        assert not subgoal.get("monster")


def test_resource_choice_uses_ids_and_distinguishes_empty_from_all():
    from dofus_brain.world.offline_planning import farming_candidates

    wheat = {"id": 5, "cell": 55, "resource_id": 289, "resource_name": "Blé",
             "skill_instances": [{"skill_id": 1, "skill_instance_uid": 10}]}
    nettles = dict(wheat, id=6, cell=56, resource_id=421, resource_name="Ortie")
    result = {"interactives": [wheat, nettles]}
    assert len(farming_candidates(result)["candidates"]) == 2
    assert farming_candidates(result, resource_ids=[])["candidates"] == []
    assert [node["resource_id"] for node in farming_candidates(result, resource_ids=[421])["candidates"]] == [421]


def test_timed_workflow_leaves_current_fight_running_and_stops_before_new_work():
    hub = object.__new__(Hub)
    saves = []
    hub._agent_goal_store = SimpleNamespace(save=saves.append)
    hub.broadcast = lambda *args: None
    hub.agent_goal_payload = lambda _account: {}
    workflow = make_workflow("Timed mixed", [{"type": "mixed", "region": "Incarnam"}])
    run = AgentGoalRun(0, "Workflow: Timed mixed", job_spec={"workflow": workflow, "ends_at": 200})
    assert not hub._complete_timed_workflow(run, {}, 199)
    assert not hub._complete_timed_workflow(run, {"fight": {"active": True}}, 201)
    run.job_spec["bank_trip"] = {"stage": "transferring"}
    assert not hub._complete_timed_workflow(run, {}, 201)
    del run.job_spec["bank_trip"]
    assert hub._complete_timed_workflow(run, {}, 201)
    assert run.state == "completed" and saves == [run]
    assert workflow["steps"][0]["status"] == "done"


def test_fight_first_workflow_routes_to_under_collected_resource_and_keeps_detour():
    hub = object.__new__(Hub)
    hub._map_observation_store = SimpleNamespace(
        resource_counts=lambda gids, confirmed_only: {312: {3: 9, 4: 2, 8: 50}, 303: {2: 8}}[next(iter(gids))]
    )
    hub._workflow_gatherable = lambda ids, result: ids
    hub.world_route_payload = lambda target, result: {
        "found": True, "execution": {"ready": True}, "hops": {2: 1, 3: 2, 4: 5}[target],
    }
    job = {"mixed_mode": True, "prefer_fights": True, "resource_ids": [303, 312],
           "mixed_harvest_counts": {"303": 20}, "regional_target_map": 2}
    region = {1, 2, 3, 4}
    assert hub._mixed_resource_detour(job, {"map_id": 1}, region, 1000) == 3
    assert "regional_target_map" not in job
    assert hub._mixed_resource_detour(job, {"map_id": 2}, region, 1001) == 3
    assert hub._mixed_resource_detour(job, {"map_id": 3}, region, 1002) is None
    assert "mixed_detour_map" not in job and job["mixed_next_detour_at"] == 1900
    assert hub._mixed_resource_detour(job, {"map_id": 3}, region, 1100) is None


def test_mixed_loop_admits_observed_interior_packs_without_resource_detour(tmp_path):
    import time
    from dofus_brain.world.map_observations import MapObservationStore

    hub = object.__new__(Hub)
    hub._map_observation_store = MapObservationStore(tmp_path / "atlas.sqlite3")
    pack = {"members": [{"monster_id": 1, "level": 1}] * 3}
    hub._map_observation_store.observe({"map_id": 2, "groups": [pack]}, time.time())
    hub._map_observation_store.observe({"map_id": 4, "groups": [{"members": pack["members"][:2]}]}, time.time())
    hub._game_data = SimpleNamespace(region_scope=lambda _: {"found": True, "map_ids": [1, 2, 3, 4]})
    hub._map_assets = SimpleNamespace(position=lambda mid: {"world_map": -1 if mid in {2, 4} else 2})
    hub.world_route_payload = lambda target, result: {"found": True, "execution": {"ready": True}, "hops": 1}
    job = {"region": "Incarnam", "target_kind": "monster", "mixed_mode": True, "prefer_fights": True,
           "resource_ids": [], "min_pack_size": 3}
    assert hub._farm_region_target(job, {"map_id": 1})[0] == 2
    job["map_memory"] = {"2": {"cooldown_until": time.time() + 120}}
    job.pop("regional_target_map")
    assert hub._farm_region_target(job, {"map_id": 1})[0] == 3
