from dofus_brain.world.farming_stats import observe_farming_stats


def test_old_level_floor_baseline_is_replaced_and_marked_partial():
    job = {"stats": {"character_id": 7, "xp_start": 41000, "xp_current": 50500, "xp_gained": 9500}}
    snapshot = {"character": {"entity_id": 7, "experience": 55800}}
    observe_farming_stats(job, snapshot, lambda _: None)
    assert job["stats"]["xp_start"] == 55800
    assert job["stats"]["xp_gained"] == 0
    assert job["stats"]["xp_partial"] is True
    snapshot["character"]["experience"] = 55900
    observe_farming_stats(job, snapshot, lambda _: None)
    assert job["stats"]["xp_gained"] == 100


def test_xp_and_inventory_increases_are_session_scoped_and_not_double_counted():
    job = {"target_kind": "resource", "resource": "blé"}
    snapshot = {"character": {"entity_id": 7, "experience": 1000}, "inventory": {"observed": True, "objects": [{"gid": 1, "quantity": 20}]}}
    names = lambda gid: {1: "Blé", 2: "Bois"}.get(gid)
    assert observe_farming_stats(job, snapshot, names)
    assert not observe_farming_stats(job, snapshot, names)
    snapshot["character"]["experience"] = 1120
    snapshot["inventory"]["objects"] = [{"gid": 1, "quantity": 26}, {"gid": 2, "quantity": 10}]
    assert observe_farming_stats(job, snapshot, names)
    assert job["stats"]["xp_gained"] == 120
    assert job["stats"]["resource_gains"] == {"1": {"name": "Blé", "quantity": 6}}
    snapshot["inventory"]["objects"][0]["quantity"] = 22
    observe_farming_stats(job, snapshot, names)
    snapshot["inventory"]["objects"][0]["quantity"] = 25
    observe_farming_stats(job, snapshot, names)
    assert job["stats"]["resource_gains"]["1"]["quantity"] == 9
    snapshot["character"]["entity_id"] = 8
    assert not observe_farming_stats(job, snapshot, names)


def test_no_xp_or_inventory_claim_without_observation():
    job = {"target_kind": "resource", "resource": "blé"}
    assert not observe_farming_stats(job, {"character": {}}, lambda gid: None)
    observe_farming_stats(job, {"character": {"entity_id": 1}, "inventory": {"observed": False}}, lambda gid: None)
    assert "xp_gained" not in job["stats"] and "inventory_observed" not in job["stats"]
