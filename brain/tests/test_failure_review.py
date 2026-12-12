import asyncio
from types import SimpleNamespace

import pytest

from dofus_brain.server import Hub, NativePendingAction
from dofus_brain.world.failure_review import active_visit_target, alternative_goal_action, review_goal_failure
from dofus_brain.world.goal_runner import AgentGoalRun


@pytest.mark.parametrize("request_image", [False, True])
def test_recovery_sends_positioned_text_first(request_image):
    async def scenario():
        image = object()
        calls = []

        async def chat(account, prompt, **options):
            assert account == 4 and "Revenir au jeu" in prompt and "[15, 20, 91, 40]" in prompt
            calls.append(options.get("images"))
            action = "inspect_image" if request_image and len(calls) == 1 else "hold"
            return SimpleNamespace(data={"action": action, "observation": "Menu visible", "next_step": "Read the controls"})

        async def screenshot():
            return image

        result = await review_goal_failure(SimpleNamespace(chat_json=chat), 4, {
            "ocr": [{"text": "Revenir au jeu", "box": [15, 20, 91, 40]}],
        }, set(), screenshot)
        assert result["action"] == "hold"
        assert calls == ([None, [image]] if request_image else [None])

    asyncio.run(scenario())


def test_automatic_recovery_rejects_repeated_mutations_and_cross_modal_clicks():
    failed = {"action": "choose_dialogue_reply", "args": {"reply_id": 12}}
    assert not alternative_goal_action({"action": "choose_dialogue_reply", "args": {"reply_id": "12"}}, failed, "dialogue")
    assert alternative_goal_action({"action": "choose_dialogue_reply", "args": {"reply_id": 13}}, failed, "dialogue")
    assert not alternative_goal_action({"action": "choose_dialogue_reply", "args": {"reply_id": 13}},
                                       failed, "dialogue", reply_dispatch_failed=True)
    assert not alternative_goal_action({"action": "talk_to_npc", "args": {"entity_id": 3}}, failed, "dialogue")
    assert not alternative_goal_action({"action": "quest_vendor_purchase", "args": {"item_id": 1}}, failed, None)


def test_visit_recovery_rejects_unrelated_npc_and_workshop():
    focus = {"quest_id": 1977, "step_id": 2648, "objective_id": 14114}
    objective = {"objective_id": 14114, "type_id": 1, "parameters": {"parameter0": 4349}}
    quests = {"active": [{"quest_id": 1977, "step_id": 2648, "objectives": [objective]}]}
    visit = active_visit_target(quests, focus)
    assert visit["npc_id"] == 4349
    failed = {"action": "talk_to_npc", "args": {"entity_id": -20000}}
    workshop = {"action": "use_interactive", "args": {"element_id": 515740}}
    other_npc = {"action": "talk_to_npc", "args": {"entity_id": -20001}, "npc_id": 42}
    for candidate in (workshop, other_npc, {**failed, "npc_id": 4349}):
        assert not alternative_goal_action(candidate, failed, None, visit_npc_id=visit["npc_id"])
    assert alternative_goal_action({**other_npc, "npc_id": 4349}, failed, None, visit_npc_id=visit["npc_id"])
    objective["reached"] = True
    assert active_visit_target(quests, focus) is None


def test_farming_recovery_returns_target_selection_to_the_runner():
    hub = object.__new__(Hub)
    run = AgentGoalRun(0, "Farm small packs", job_kind="farming")
    hub._selected_result = lambda: {"map_id": 101}
    hub._failure_review_scope = lambda _: "same map"
    recovery = {
        "scope": "same map",
        "evidence": {"alternative": {"action": "use_interactive", "args": {"element_id": 44}}},
    }

    assert not hub._apply_goal_failure_alternative(run, recovery)
    assert run.error is None


def test_unconfirmed_uncover_rechecks_even_if_a_live_update_woke_the_runner():
    hub = object.__new__(Hub)
    run = AgentGoalRun(0, "Farm small packs", job_kind="farming")
    run.set_state("running")
    hub.loop = object()
    hub.account_manager = SimpleNamespace(active_account_id=0)
    hub._active_profile_id = "cra1"
    hub._agent_goals = {0: run}
    hub._network_status = {"state": "listening"}
    hub._agent_goal_store = SimpleNamespace(save=lambda _: None)
    hub._schedule_failure_screenshot = lambda *_, **__: None
    hub.broadcast = lambda *args: None
    hub.agent_goal_payload = lambda account: {}
    rechecks = []
    hub._schedule_farming_recheck = lambda account, **_: rechecks.append(account)
    pending = NativePendingAction("uncover_monster_pack", {"character_cell": 211}, {"map_id": 101})

    assert hub._retry_unconfirmed_uncover(0, pending)
    assert "211" in run.job_spec["avoid_uncover_cells"]["101"]
    assert run.state == "waiting_confirmation"
    assert rechecks == [0]


def test_recovery_selects_an_observed_alternative_in_one_model_call():
    async def scenario():
        calls = 0

        async def chat(account, prompt, *, schema, validate, max_tokens):
            nonlocal calls
            calls += 1
            with pytest.raises(ValueError):
                validate({"action": "replan", "observation": "NPC visible", "next_step": "Talk", "alternative_index": 1})
            return SimpleNamespace(data={"action": "replan", "observation": "NPC visible",
                                         "next_step": "Talk", "alternative_index": 0})

        result = await review_goal_failure(SimpleNamespace(chat_json=chat), 0,
                                           {"alternatives": [{"action": "talk_to_npc", "label": "Guide"}]},
                                           {"replan"})
        assert result["alternative_index"] == 0
        assert calls == 1

    asyncio.run(scenario())


@pytest.mark.parametrize("mode", ["questing", "farming", "supervisor"])
def test_goal_error_reviews_once_across_jobs_and_manual_pause_does_not_review(mode):
    async def scenario():
        hub = object.__new__(Hub)
        hub.loop = asyncio.get_running_loop()
        hub._agent_goals = {}
        hub._active_profile_id = "cra1"
        hub.account_manager = SimpleNamespace(active_account_id=0)
        hub._selected_result = lambda: {"map_id": 101, "character": {"entity_id": 1}}
        hub._network_status = {"state": "listening"}
        hub._agent_goal_store = SimpleNamespace(save=lambda run: None)
        hub.broadcast = lambda *args: None
        hub.agent_goal_payload = lambda account: {}
        calls = []

        async def review(run, reason, snapshot, *, actions):
            calls.append((run.job_kind, reason, actions))
            return {"action": "hold", "observation": "Uncertain", "next_step": "Inspect the map"}

        hub._review_live_goal_failure = review
        run = AgentGoalRun(0, "Test failure", job_kind=mode)
        hub._register_agent_goal(run)
        run.set_state("paused")
        assert not getattr(hub, "_goal_failure_reviews", {})
        run.set_state("running")
        run.record({"action": "unexpected_action", "args": {"element_id": 44}}, None)
        run.set_state("error", error="unknown view")
        await hub._goal_failure_reviews[0]
        run.set_state("running")
        run.set_state("paused", error="unknown view with different wording")
        assert not hub._goal_failure_reviews
        assert calls == [(mode, "unknown view", {"replan"})]

    asyncio.run(scenario())
