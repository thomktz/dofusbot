import asyncio
from types import SimpleNamespace

from dofus_brain.server import Hub
from dofus_brain.world.goal_runner import AgentGoalRun
from dofus_brain.world.profession_plan import plan_profession_batch, profession_estimate


def _recipe(gid, job, level, skill, ingredients):
    return {"result_id": gid, "name": f"Recipe {gid}", "job_id": job, "skill_id": skill, "level": level,
            "ingredients": [{"gid": item, "quantity": qty} for item, qty in ingredients.items()]}


def _bag(items=(), *, pods=0, maximum=30):
    return {"observed": True, "weight": pods, "weight_max": maximum,
            "objects": [{"uid": gid + 900, "gid": gid, "quantity": qty, "position": 63, "category_id": 2, "weight": 1}
                        for gid, qty in items]}


def _plan(targets, **changes):
    arguments = dict(
        inventory=_bag(),
        jobs=[{"job_id": 1, "level": 1, "xp": 3, "xp_next": 15},
              {"job_id": 2, "level": 2, "xp": 14, "xp_next": 20}],
        recipes=[], gathering={10: {(1, 1)}}, region="Incarnam", map_id=1,
        sources=lambda gid: [{"map_id": 2, "evidence": "historical_atlas"}] if gid == 10 else [],
        workshops=lambda skill: [{"map_id": skill, "evidence": "historical_workshop"}],
        route=lambda source, target: abs(source - target),
        item_info=lambda gid: {"weight": 1, "name": f"Item {gid}"},
        job_name=lambda job: f"Profession {job}",
    )
    return plan_profession_batch(targets, **{**arguments, **changes})


def test_joint_plan_prefers_measured_progress_and_ignores_locked_recipes():
    plan = _plan({1: 2, 2: 3}, recipes=[_recipe(90, 2, 3, 1, {10: 1})], gathering={10: {(1, 1)}, 11: {(1, 2)}},
                 samples=[{"kind": "gather", "item_id": 10, "job_id": 1, "level": 1, "xp": 6, "quantity": 2},
                          {"kind": "craft", "item_id": 90, "job_id": 2, "level": 2, "xp": 60, "quantity": 1}])
    assert [row["state"] for row in plan["targets"]] == ["pending", "pending"]
    batch = plan["batch"]
    assert (batch["kind"], batch["item_id"], batch["quantity"], batch["xp"]) == ("gather", 10, 4, 12)
    assert batch["seconds"] == 21 and batch["steps"][0]["location"]["evidence"] == "historical_atlas"
    assert profession_estimate([], "craft", 90, 2, 2)["xp_per_unit"] is None


def test_craft_chain_reserves_shared_bag_and_withdraws_only_known_shortfall():
    # The outer recipe reserves two wheat before the flour recipe needs
    # another two. The planner must request four in the physical bag.
    recipes = [_recipe(90, 2, 2, 5, {10: 2, 70: 1, 11: 1}), _recipe(11, 1, 1, 4, {10: 2})]
    plan = _plan({2: 3}, recipes=recipes, inventory=_bag([(10, 2)], pods=2),
                 bank={10: 1, 70: 1}, bank_hops=lambda _: 4)
    steps = plan["batch"]["steps"]
    assert [step["type"] for step in steps] == ["withdraw", "gather", "craft", "craft"]
    assert {item["item_id"]: item["quantity"] for item in steps[0]["items"]} == {10: 3, 70: 1}
    assert steps[1]["items"][0]["quantity"] == 4
    assert [step["item_id"] for step in steps[2:]] == [11, 90]
    assert plan["batch"]["peak_pods"] == 5
    assert plan["batch"]["map_hops"] == 8
    assert plan["batch"]["xp"] is None and plan["batch"]["quantity"] == 1


def test_optimizer_skips_a_bank_trip_when_a_resource_is_already_nearby():
    plan = _plan({2: 3}, recipes=[_recipe(90, 2, 2, 5, {10: 2})],
                 bank={10: 2}, bank_hops=lambda _: 20)
    assert [step["type"] for step in plan["batch"]["steps"]] == ["gather", "craft"]


def test_direct_bank_allocations_are_grouped_before_gathering():
    plan = _plan({2: 3}, recipes=[_recipe(90, 2, 2, 5, {70: 1, 10: 2, 71: 1})],
                 bank={70: 1, 71: 1}, bank_hops=lambda _: 4)
    batch = plan["batch"]
    assert [step["type"] for step in batch["steps"]] == ["withdraw", "gather", "craft"]
    assert [item["item_id"] for item in batch["steps"][0]["items"]] == [70, 71]
    assert batch["map_hops"] == 8


def test_nested_recipe_cannot_borrow_a_direct_parent_ingredient():
    recipes = [_recipe(90, 2, 2, 5, {11: 1, 10: 2}), _recipe(11, 1, 1, 4, {10: 2})]
    plan = _plan({2: 3}, recipes=recipes, inventory=_bag([(10, 2)], pods=2))
    batch = plan["batch"]
    assert [step["type"] for step in batch["steps"]] == ["gather", "craft", "craft"]
    assert batch["steps"][0]["items"][0]["quantity"] == 4
    assert batch["steps"][1]["location"]["map_id"] == 4
    assert batch["steps"][2]["location"]["map_id"] == 5


def test_carry_projection_schedules_surplus_bank_detour_and_keeps_training_stock():
    bag = _bag([(10, 2), (50, 7)], pods=9, maximum=10)
    sample = {"kind": "gather", "item_id": 10, "job_id": 1, "level": 1, "xp": 3, "quantity": 1}
    plan = _plan({1: 2}, inventory=bag, samples=[sample], bank_at_pods=90, bank_hops=lambda _: 6)
    batch = plan["batch"]
    assert [step["type"] for step in batch["steps"]] == ["bank", "gather"]
    assert batch["steps"][0]["items"][0]["item_id"] == 50
    assert batch["steps"][0]["reserve_items"] == {10: 2}
    assert batch["steps"][1]["items"][0]["quantity"] == 6
    assert batch["peak_pods"] == 6 and batch["map_hops"] == 7


def test_missing_observations_and_unmeasured_probes_do_not_complete_the_goal():
    unknown = _plan({2: 3}, jobs=[])
    assert unknown["state"] == "waiting"
    blocked = _plan({1: 2}, unmeasured={("gather", 10, 1, 1)})
    assert blocked["state"] == "blocked"
    assert _plan({2: 2})["state"] == "complete"


def test_gathering_dependencies_share_one_map_visit():
    plan = _plan({2: 3}, recipes=[_recipe(90, 2, 2, 5, {10: 2, 20: 1})],
                 gathering={10: {(1, 1)}, 20: {(1, 1)}},
                 sources=lambda _: [{"map_id": 2, "evidence": "historical_atlas"}])
    assert [step["type"] for step in plan["batch"]["steps"]] == ["gather", "craft"]
    assert [(item["item_id"], item["quantity"]) for item in plan["batch"]["steps"][0]["items"]] == [(10, 2), (20, 1)]
    assert plan["batch"]["map_hops"] == 4


def test_training_recipe_can_farm_an_observed_drop_before_crafting():
    location = {"map_id": 3, "region": "Champs", "evidence": "observed_drop_habitat",
                "drop_rate": .5, "monster_ids": [970], "required_weapon_gid": 1934}
    plan = _plan({2: 3}, recipes=[_recipe(90, 2, 2, 5, {70: 1})],
                 hunt_sources=lambda gid: [location] if gid == 70 else [])
    hunt, craft = plan["batch"]["steps"]
    assert hunt["type"] == "hunt" and hunt["location"] == location and hunt["quantity"] == 1
    assert craft["type"] == "craft" and craft["item_id"] == 90


def test_unassigned_asset_cell_only_resolves_on_a_single_zone_map():
    hub = object.__new__(Hub)
    hub._map_assets = SimpleNamespace(linked_zone=lambda *_: 0)
    hub._world_routes = SimpleNamespace(zones=lambda mid: {1} if mid == 1 else {1, 2})
    assert hub._world_graph_zone(1, 200) == 1
    assert hub._world_graph_zone(2, 200) == 0


def test_profession_runner_replans_when_a_level_unlocks_and_completes_on_live_levels():
    hub = object.__new__(Hub)
    hub._agent_goal_store = SimpleNamespace(save=lambda _: None)
    snapshots = {"map_id": 1, "character": {"entity_id": 12, "cell": 55}, "inventory": _bag(),
                 "flow": {"client_port": 9000},
                 "jobs": [{"job_id": 1, "level": 1, "xp": 3, "xp_next": 10, "update_offset": 1}]}
    hub._selected_result = lambda: snapshots
    hub._make_profession_plan = lambda targets, region, result, **_: _plan(
        targets, jobs=result["jobs"], inventory=result["inventory"])
    profession = {"targets": {1: 2}, "region": "Incarnam", "revision": 0, "bank_at_pods": 90,
                  "samples": [], "unmeasured": []}
    run = AgentGoalRun(0, "Reach level 2", job_spec={"profession_goal": profession,
                       "workflow": {"title": "Training", "steps": [], "current_index": 0}})
    run.set_state("running")
    hub._agent_goals = {0: run}
    assert not asyncio.run(hub._refresh_profession_plan(run, snapshots, None))
    assert run.job_spec["workflow"]["steps"][0]["type"] == "gather"
    snapshots["inventory"] = _bag([(10, 1)], pods=1)
    snapshots["jobs"][0].update(level=2, xp=11, update_offset=2)
    assert asyncio.run(hub._refresh_profession_plan(run, snapshots, None))
    assert run.state == "completed" and profession["revision"] == 2
    assert profession["samples"][0]["xp"] == 8
