from types import SimpleNamespace

from dofus_brain.world.profession_guide import ProfessionGuide, XP_THRESHOLDS, job_level, workshop_steps


def recipe(result, level, ingredient, ratio=20):
    return {"result_id": result, "job_id": 2, "level": level, "xp_ratio": ratio,
            "ingredients": [{"gid": ingredient, "quantity": 1}]}


def step(recipe, quantity=1):
    return recipe, quantity, 0, 0, True


def test_batches_a_same_workshop_recipe_chain_and_recalculates_levels():
    board = recipe(2, 20, 1)
    substrate = recipe(3, 20, 2)
    steps = [step(board), step(substrate), step(board, 2), step(substrate, 2)]
    ordered = workshop_steps(steps, {}, {2: XP_THRESHOLDS[20] - 100})

    assert [row[0] for row in ordered] == [board, board, substrate, substrate]
    assert [row[1] for row in ordered] == [1, 2, 1, 2]
    assert ordered[0][2] == 20
    assert ordered[1][3] == ordered[2][2] == 21


def test_batches_respect_resource_checkpoints():
    board = recipe(2, 20, 1)
    substrate = recipe(3, 20, 2)
    steps = [step(board), step(substrate), step(board), step(substrate)]

    ordered = workshop_steps(steps, {2}, {2: XP_THRESHOLDS[19]})

    assert [row[0] for row in ordered] == [board, substrate, board, substrate]


def test_keeps_the_order_when_batching_would_change_end_xp():
    board = recipe(2, 1, 1, ratio=100)
    substrate = recipe(3, 2, 2, ratio=100)
    steps = [step(board), step(substrate), step(board), step(substrate)]

    ordered = workshop_steps(steps, {}, {2: 0})

    assert [row[0] for row in ordered] == [board, substrate, board, substrate]
    assert ordered[-1][3] == job_level(111)


def test_pods_bonus_steps_down_after_each_200_gained_levels():
    from dofus_brain.world.profession_guide_bank import profession_pods

    assert profession_pods(0) == 0
    assert profession_pods(200) == 2400
    assert profession_pods(201) == 2411
    assert profession_pods(2401) - profession_pods(2400) == 1


def test_trip_accounts_for_pods_gained_after_departure():
    from dofus_brain.world.profession_guide_bank import WorkshopTrip

    trip = WorkshopTrip()
    weight = {1: 6, 2: 10, 3: 4, 4: 11, 5: 1}.__getitem__
    board = recipe(2, 1, 1)
    substrate = recipe(4, 1, 3)
    assert trip.add(board, {1: 1}, 1, 0, 0, weight, 10, (1, 2), after_capacity=22)
    assert trip.add(substrate, {3: 1}, 1, 1, 0, weight, 22, (2, 2))
    assert trip.start_capacity == 10
    assert trip.peak == 21
    assert not trip.add(recipe(5, 1, 5), {5: 1}, 1, 2, 0, weight, 22, (2, 2))
    assert trip.withdrawal == {1: 1, 3: 1}


def test_mixed_targets_start_at_observed_xp_and_credit_existing_ingredients():
    training = recipe(4, 1, 3, ratio=100)
    catalog = SimpleNamespace(
        jobs={2: "Bûcheron", 28: "Paysan"}, subareas={}, gathering={}, harvest_zones={},
        by_job={2: [training]}, recipes={4: training}, drop_zones=lambda _: {},
    )
    guide = ProfessionGuide(catalog, levels={2: 1, 28: 25}, observed_xp={2: 16}, inventory={3: 2})
    band, = guide.build({2: 2, 28: 20}, 20)
    assert [(r["job_id"], count) for r, count, *_ in band["steps"]] == [(2, 1)]
    assert guide.level_snapshot() == {2: 2, 28: 25}
    assert guide.bag_used == {3: 1}
    assert not band["needs"]
