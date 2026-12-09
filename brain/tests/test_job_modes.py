from dofus_brain.world.job_modes import classify_goal, farming_job_spec, requested_monster, requested_region, requested_resource


def test_group_level_range_and_unrestricted_size_are_preserved():
    spec = farming_job_spec("Farm any monsters in Tainéla for 2 hours; group levels 25-50; any size.", now=100)
    assert spec["duration_minutes"] == 120 and spec["ends_at"] == 7300
    assert spec["region"] == "Tainéla"
    assert (spec["user_min_total_level"], spec["user_max_total_level"]) == (25, 50)
    assert (spec["min_pack_size"], spec["max_pack_size"], spec["pack_size_preference"]) == (1, 8, "none")


def test_challenge_reward_preference_comes_from_goal_intent():
    from dofus_brain.world.job_modes import requested_challenge_bonus
    assert requested_challenge_bonus("Reach level 40 by killing mobs") == "xp"
    assert requested_challenge_bonus("Farm mobs for drops for 4 hours") == "drop"
    assert requested_challenge_bonus("Farm mobs in Incarnam for 4 hours") == "auto"
    assert requested_challenge_bonus("Farm mobs with a maximum total level 45") == "auto"
    assert requested_challenge_bonus("Atteindre le niveau 40") == "xp"


def test_model_classifies_full_goal_before_job_selection():
    import asyncio
    from types import SimpleNamespace
    from dofus_brain.world.job_modes import classify_goal_with_model
    class Coordinator:
        async def chat_json(self, account_id, prompt, **kwargs):
            assert account_id == 4
            assert "Kill mobs all over incarnam for 4 hours" in prompt
            return SimpleNamespace(data={"job_kind": "farming"})
    assert asyncio.run(classify_goal_with_model(Coordinator(), 4, "Kill mobs all over incarnam for 4 hours")) == "farming"


def test_invalid_model_classification_is_rejected():
    import asyncio
    from types import SimpleNamespace
    import pytest
    from dofus_brain.world.job_modes import classify_goal_with_model
    class Coordinator:
        async def chat_json(self, *args, **kwargs):
            return SimpleNamespace(data={"job_kind": "invented"})
    with pytest.raises(ValueError):
        asyncio.run(classify_goal_with_model(Coordinator(), 0, "do something"))


def test_farming_spec_preserves_requested_pack_size_range():
    spec = farming_job_spec("Farm mobs Piou in Astrub for 2 hours; packs of 1 to 2 monsters", now=100)
    assert (spec["monster"], spec["region"], spec["min_pack_size"], spec["max_pack_size"], spec["ends_at"]) == ("piou", "Astrub", 1, 2, 7300)


def test_goal_classification_prefers_deterministic_jobs():
    assert classify_goal("Complete all Incarnam quests") == "questing"
    assert classify_goal("farm wheat") == "farming"
    assert classify_goal("farm mobs in Incarnam") == "farming"
    assert classify_goal("Farm wheat in Incarnam for 2 hours") == "farming"
    assert classify_goal("farm mobs near the village") == "farming"
    assert classify_goal("fight this monster group") == "combat"
    assert classify_goal("sort my equipment") == "supervisor"


def test_known_resource_aliases_are_normalised_for_local_game_data():
    assert requested_resource("farm wheat for an hour") == "blé"
    assert requested_resource("récolter du blé") == "blé"
    assert requested_resource("farm") is None
    assert requested_monster("farm mobs of tofus in Incarnam") == "tofus"


def test_farming_job_spec_keeps_location_as_scope_and_parses_duration():
    spec = farming_job_spec("Farm wheat in Incarnam for 2 hours", now=10_000)
    assert spec == {"engine": "deterministic_regional", "llm_role": "supervise_exceptions_only",
                    "target_kind": "resource", "resource": "blé", "monster": None,
                    "region": "Incarnam", "duration_minutes": 120, "started_at": 10_000,
                    "map_memory": {}, "ends_at": 17_200}


def test_mob_farming_becomes_a_durable_regional_contract():
    spec = farming_job_spec("Farm mobs of tofus in Incarnam for 30 minutes", now=10_000)
    assert spec["target_kind"] == "monster"
    assert spec["monster"] == "tofus"
    assert spec["resource"] is None
    assert spec["ends_at"] == 11_800


def test_farm_mobs_all_over_region_means_any_monster():
    spec = farming_job_spec("Farm mobs all over incarnam for 3 hours", now=10_000)
    assert spec["monster"] is None
    assert spec["region"].casefold() == "incarnam"
    assert spec["ends_at"] == 20_800


def test_time_bounded_killing_is_farming_even_with_a_location():
    goal = "Kill mobs all over incarnam for 4 hours"
    spec = farming_job_spec(goal, now=10_000)
    assert classify_goal(goal) == "farming"
    assert (spec["target_kind"], spec["monster"], spec["region"], spec["ends_at"]) == (
        "monster", None, "incarnam", 24_400)
    assert classify_goal("Fight a monster in Astrub") == "combat"
    assert classify_goal("Complete quests in Incarnam") == "questing"


def test_farming_location_is_not_limited_to_hard_coded_parent_areas():
    assert requested_region("Farm mobs in Paturages for 2 hours") == "Paturages"
    assert farming_job_spec("Farm mobs in Paturages for 2 hours", now=10)["region"] == "Paturages"


def test_model_interprets_region_without_inventing_a_monster():
    import asyncio
    from types import SimpleNamespace
    from dofus_brain.world.job_modes import parse_farming_with_model
    class Coordinator:
        async def chat_json(self, account_id, prompt, **kwargs):
            assert account_id == 7
            return SimpleNamespace(data={"target_kind": "monster", "target": None,
                                         "region": "Incarnam", "duration_minutes": 180})
    goal = "Farm mobs all over incarnam for 3 hours"
    spec = asyncio.run(parse_farming_with_model(Coordinator(), 7, goal, farming_job_spec(goal, now=10_000)))
    assert spec["monster"] is None and spec["region"] == "Incarnam"
    assert spec["ends_at"] == 20_800 and spec["parse_source"] == "llm"


def test_model_reward_intent_respects_explicit_user_preference():
    import asyncio
    from types import SimpleNamespace
    from dofus_brain.world.job_modes import parse_farming_with_model

    class Coordinator:
        async def chat_json(self, *args, **kwargs):
            return SimpleNamespace(data={"target_kind": "monster", "target": None,
                                         "region": "Incarnam", "duration_minutes": 180,
                                         "challenge_bonus": "drop"})

    goal = "Farm mobs in Incarnam for 3 hours"
    spec = farming_job_spec(goal, now=10_000)
    assert asyncio.run(parse_farming_with_model(Coordinator(), 0, goal, spec))["challenge_bonus"] == "drop"
    spec.update(challenge_bonus="auto", challenge_bonus_source="user")
    assert asyncio.run(parse_farming_with_model(Coordinator(), 0, goal, spec))["challenge_bonus"] == "auto"


def test_model_cannot_invent_target_or_replace_explicit_duration():
    import asyncio
    from types import SimpleNamespace
    from dofus_brain.world.job_modes import parse_farming_with_model
    class Coordinator:
        async def chat_json(self, *args, **kwargs):
            return SimpleNamespace(data={"target_kind": "monster", "target": "tofu",
                                         "region": "Astrub", "duration_minutes": 60})
    goal = "Farm mobs all over incarnam for 3 hours"
    spec = asyncio.run(parse_farming_with_model(Coordinator(), 0, goal, farming_job_spec(goal, now=10_000)))
    assert spec["monster"] is None and spec["region"].casefold() == "incarnam"
    assert spec["ends_at"] == 20_800
