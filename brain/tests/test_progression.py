from dofus_brain.world.job_modes import classify_goal, farming_job_spec
import asyncio
from types import SimpleNamespace
import pytest
from dofus_brain.world.progression import record_progression_fight, review_progression, summarize_encounters


def test_confirmed_defeat_lowers_explicit_level_ceiling_without_changing_minimum():
    from dofus_brain.world.progression import adjust_farm_level_after_defeat
    job = {"user_min_total_level": 25, "user_max_total_level": 50}
    assert adjust_farm_level_after_defeat(job, {"outcome": 2}) is None
    assert adjust_farm_level_after_defeat(job, {"outcome": 0}) == 45
    assert adjust_farm_level_after_defeat(job, {"outcome": 0}, defeated_total_level=37) == 32
    assert job["user_min_total_level"] == 25


def test_level_goal_becomes_durable_farming_plan():
    goal = "reach level 40 by killing mobs around Astrub"
    assert classify_goal(goal) == "farming"
    spec = farming_job_spec(goal, now=100)
    assert spec["target_level"] == 40
    assert spec["region"] == "Astrub"
    assert (spec["min_pack_size"], spec["max_pack_size"]) == (1, 2)


def test_model_monster_classification_preserves_level_goal_and_small_start():
    from dofus_brain.world.job_modes import parse_farming_with_model, requested_monster
    goal = "Reach level 40 by farming pious in Astrub"
    assert requested_monster(goal) == "pious"
    class Model:
        async def chat_json(self, account_id, prompt, **kwargs):
            data = {"target_kind": "monster", "target": "pious", "region": "Astrub", "duration_minutes": None}
            kwargs["validate"](data)
            return SimpleNamespace(data=data)
    spec = asyncio.run(parse_farming_with_model(Model(), 1, goal, farming_job_spec(goal, now=100)))
    assert (spec["target_kind"], spec["target_level"], spec["monster"]) == ("monster", 40, "pious")
    assert (spec["min_pack_size"], spec["max_pack_size"]) == (1, 2)
    assert spec["progression"]["phase"] == "assessment"


def test_difficulty_changes_only_after_new_confirmed_fights():
    job = {"progression": {"max_pack_size": 2, "observations": []}}
    def fight(n, hp=95, outcome=2):
        return record_progression_fight(job, {"fight_id": str(n), "start_hp_max": 100, "observed_damage": 100 - hp, "damage_events_complete": True}, {"outcome": outcome}, {"hp": hp})
    for i in range(3): assert fight(i)
    assert job["max_pack_size"] == 3
    assert job["progression"]["max_level_ratio"] == 1.4
    assert not fight(2)
    assert fight(3) and job["max_pack_size"] == 3
    assert fight(4) and job["max_pack_size"] == 3
    assert fight(5) and job["max_pack_size"] == 4
    assert fight(6, hp=20) and job["max_pack_size"] == 3
    assert job["progression"]["max_level_ratio"] == 1.35


def test_unknown_health_never_counts_as_easy():
    job = {"progression": {"max_pack_size": 2, "observations": []}}
    for i in range(4):
        record_progression_fight(job, {"fight_id": str(i)}, {"outcome": 2}, {})
    assert job["max_pack_size"] == 2


def test_explicit_pack_steering_persists_through_adaptation():
    from dofus_brain.world.job_modes import apply_pack_steering
    job = {"target_kind": "monster", "min_pack_size": 1, "max_pack_size": 2,
           "progression": {"max_pack_size": 2, "observations": []}}
    assert apply_pack_steering("Avoid 1 mob groups. 2-3", job)
    for i in range(6):
        record_progression_fight(job, {"fight_id": str(i), "start_hp_max": 100,
                                      "observed_damage": 0, "damage_events_complete": True},
                                 {"outcome": 2}, {})
    assert (job["min_pack_size"], job["max_pack_size"]) == (2, 3)
    record_progression_fight(job, {"fight_id": "hard", "start_hp_max": 100,
                                  "observed_damage": 70, "damage_events_complete": True},
                             {"outcome": 2}, {})
    record_progression_fight(job, {"fight_id": "hard-again", "start_hp_max": 100,
                                  "observed_damage": 70, "damage_events_complete": True},
                             {"outcome": 2}, {})
    assert (job["min_pack_size"], job["max_pack_size"]) == (2, 2)
    assert "requested minimum" in job["progression"]["reason"]


def test_model_review_only_allows_observed_monsters():
    class Model:
        async def chat_json(self, account_id, prompt, **kwargs):
            return SimpleNamespace(data={"target": "Dragon", "reason": "try it", "next_steps": []})
    with pytest.raises(ValueError, match="not observed"):
        asyncio.run(review_progression(Model(), 1, "reach level 40", {"observations": [{"monster_names": ["Piou Rouge"]}]}))


def test_encounter_xp_rate_uses_only_fights_with_confirmed_xp():
    rows = [{"monster_names": ["Piou", "Piou"], "outcome": 2, "xp": 100, "duration_seconds": 30, "hp_loss_fraction": .1},
            {"monster_names": ["Piou", "Piou"], "outcome": 2, "xp": None, "duration_seconds": 60},
            {"monster_names": ["Piou"], "outcome": 2, "xp": 90, "duration_seconds": 30}]
    summary = summarize_encounters(rows)
    assert summary[0]["monsters"] == ["Piou", "Piou"]
    assert summary[0]["xp_per_minute"] == 200
    assert summary[0]["xp_samples"] == 1


def test_progression_review_uses_only_observed_map_and_monster_evidence():
    class Model:
        async def chat_json(self, account_id, prompt, **kwargs):
            assert 'Piou Rouge' in prompt and '123' in prompt
            value = {"target": "Piou Rouge", "target_map_id": 123,
                     "reason": "Previously observed", "next_steps": ["Check for live packs"]}
            kwargs["validate"](value)
            return SimpleNamespace(data=value)
    evidence = {"historical_maps": [{"map_id": 123, "packs": [{"composition": [{"name": "Piou Rouge"}]}]}]}
    result = asyncio.run(review_progression(Model(), 0, "Reach level 40", evidence))
    assert result["target_map_id"] == 123
    class Invented(Model):
        async def chat_json(self, account_id, prompt, **kwargs):
            value = {"target": "Piou Rouge", "target_map_id": 999, "reason": "", "next_steps": []}
            kwargs["validate"](value)
    with pytest.raises(ValueError, match="historical"):
        asyncio.run(review_progression(Invented(), 0, "Reach level 40", evidence))
    class WrongMap(Model):
        async def chat_json(self, account_id, prompt, **kwargs):
            value = {"target": "Piou Rouge", "target_map_id": 456, "reason": "", "next_steps": []}
            kwargs["validate"](value)
    evidence["historical_maps"].append({"map_id": 456, "packs": [{"composition": [{"name": "Piou Bleu"}]}]})
    with pytest.raises(ValueError, match="not observed"):
        asyncio.run(review_progression(WrongMap(), 0, "Reach level 40", evidence))


def test_supervisor_can_choose_a_visible_monster_from_the_requested_region():
    from dofus_brain.server import Hub
    from dofus_brain.world.goal_runner import AgentGoalRun

    async def exercise():
        class Model:
            async def chat_json(self, account_id, prompt, **kwargs):
                return SimpleNamespace(data={"target": "Piou Rouge", "reason": "Observed here", "next_steps": ["Try small packs"]})
        hub = object.__new__(Hub)
        hub.loop = asyncio.get_running_loop()
        hub._progression_review_tasks = {}
        hub._llm_coordinator = Model()
        hub._game_data = SimpleNamespace(region_scope=lambda _: {"found": True, "map_ids": [123]})
        hub._selected_result = lambda: {"map_id": 123, "character": {"level": 10}, "groups": [{"members": [{"name": "Piou Rouge"}]}]}
        hub._agent_goal_store = SimpleNamespace(save=lambda run: None)
        hub.broadcast = lambda *args: None
        hub.agent_goal_payload = lambda account_id: {}
        run = AgentGoalRun(0, "reach level 40", job_kind="farming", job_spec={"region": "Astrub", "progression": {"observations": []}})
        hub._agent_goals = {0: run}
        hub._schedule_progression_review(0, run, initial=True)
        await hub._progression_review_tasks[0]
        assert run.job_spec["monster"] == "Piou Rouge"
        assert "at most 2" in run.job_spec["progression"]["model_review"]["next_steps"][1]
    asyncio.run(exercise())


def test_empty_evidence_does_not_ask_model_to_invent_monsters():
    class Model:
        async def chat_json(self, *args, **kwargs):
            raise AssertionError("no model call is needed without sightings")
    result = asyncio.run(review_progression(Model(), 0, "farm pious", {"user_target": "pious", "observations": []}))
    assert result["target"] is None
    assert "pious" in result["reason"]
