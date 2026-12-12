import asyncio
import time
from types import SimpleNamespace

import pytest

from dofus_brain.server import Hub, NativeAutoFight, NativePendingAction
from dofus_brain.world.dialogue_branches import dialogue_attempt_trace, stage_evidence
from dofus_brain.world.goal_runner import AgentGoalRun
from dofus_brain.world.state import WorldState


@pytest.mark.parametrize("required_combat", [False, True])
def test_bridge_recorded_branch_replays_prefix_and_changes_only_the_failed_answer(required_combat):
    async def scenario():
        hub = object.__new__(Hub)
        run = AgentGoalRun(0, "Cross the bridge", job_kind="questing")
        hub._active_profile_id = "one"
        hub.account_manager = SimpleNamespace(active_account_id=0)
        hub._agent_goals = {0: run}
        hub._agent_fight_handoffs = set()
        hub._auto_fight = NativeAutoFight()
        hub._auto_fight_after_agent_engage = False
        hub._auto_fight_handoff_profile = None
        hub._progression_review_tasks = {}
        hub.loop = None
        hub._agent_goal_store = SimpleNamespace(save=lambda run: None)
        hub.agent_goal_payload = lambda account_id: {}
        hub.broadcast = lambda *args: None
        hub._schedule_farming_recheck = lambda *args, **kwargs: None
        hub._dialogue_plans = SimpleNamespace(choose=lambda **kwargs: None)
        hub._prepare_quest_guide = lambda *args: asyncio.sleep(0, result=True)
        hub._llm_coordinator = None

        quest = {"quest_id": 230, "step_id": 423, "name": "Le Gardien du Pont de la Mort",
                 "objectives": [{"objective_id": 91, "reached": False, "type_id": 6 if required_combat else 1,
                                 "parameters": {"parameter0": 72, "parameter1": 1}}]}
        progress = hub._quest_dialogue_progress(quest)
        run.job_spec["guide_context"] = {"quest_id": 230, "supplemental": {"sections": [
            'Si vous connaissez l\'attitude "Croiser les Bras", répondez oui. Sinon, répondez Non.',
        ]}}
        turns = [
            {"message_id": 4114, "reply_id": 3589, "alternatives": [3590], "next_message_id": 4115, "confirmed": True},
            {"message_id": 4115, "reply_id": 3593, "alternatives": [3591, 3592, 3594], "next_message_id": 4116, "confirmed": True},
            {"message_id": 4116, "reply_id": 3596, "alternatives": [3595, 3597], "next_message_id": 4117, "confirmed": True},
            {"message_id": 4117, "reply_id": 3598, "alternatives": [3599, 3600], "text": "Oui."},
        ]
        attempt = {"progress": progress, "starter": False, "path_scoped": True,
                   "npc_id": 928, "npc": "Gardien du Pont de la Mort", "actor_id": -20,
                   "map_id": 42, "turns": turns, "stock": {}}
        run.job_spec["open_quest_dialogue"] = attempt
        run.last_action = {"action": "choose_dialogue_reply", "args": {"reply_id": 3598}}
        base = {"character": {"entity_id": 31}, "flow": {"client_port": 77},
                "quests": {"active": [quest]}, "map_id": 42, "dialog": None}
        hub._record_quest_action_confirmation(0, NativePendingAction("choose_dialogue_reply", {"reply_id": 3598},
            {"character_id": 31, "client_port": 77, "fight_last_offset": 40, "dialog": "previous stage"}), base)
        start = {"kind": "context_creation", "context": 1, "offset": 41}
        loss = {"kind": "fight_result", "offset": 59, "rewards": [{"actor_id": 31, "outcome": 0}]}
        hub._observe_auto_fight_turn("one", {**base, "fight_events": [start], "fight": {
            "active": True, "phase": "placement", "fighters": [
                {"id": 31, "team": 0}, {"id": -1, "team": 1, "monster_id": 72}]}})
        hub._observe_auto_fight_turn("one", {**base, "map_id": 44, "fight_events": [start, loss]})
        if required_combat:
            assert not run.job_spec.get("quest_dialogue_history")
            return
        assert run.job_spec["dialogue_branch_retry"]["map_id"] == 42
        history, = run.job_spec["quest_dialogue_history"]
        assert history["branch"]["reply_id"] == 3598 and history["outcome"] == "dialogue_defeat"
        sent = []

        def dispatch(action, args, reason):
            sent.append((action, args))
            return {"sent": True}

        hub.execute_agent_intent = dispatch
        hub._remember_goal_route = lambda *args: None
        respawn = {**base, "map_id": 44}
        assert hub._advance_dialogue_branch_retry(run, WorldState.from_scan(respawn), respawn, None)
        assert sent.pop() == ("navigate_to_map", {"map_id": 42})

        for turn, options in zip(turns, [
            [(3589, "Accepter."), (3590, "Partir.")],
            [(3591, "Vert gloutovore."), (3592, "Rose kralamoure."), (3593, "Orange prespic."), (3594, "Une autre couleur.")],
            [(3595, "Féminin."), (3596, "Masculin."), (3597, "Je ne sais pas.")],
            [(3598, "« Oui. »"), (3599, "« Non. »"), (3600, "Ça dépend du prix des zaaps.")],
        ]):
            current = {"message_id": turn["message_id"],
                       "text": "Sais-tu croiser les bras à la façon des mineurs d’Astrub ?" if turn["message_id"] == 4117 else "",
                       "options": [{"reply_id": key, "text": text} for key, text in options]}
            dialogue = {"npc_id": 928, "npc_name": "Gardien du Pont de la Mort", "actor_id": -21, "stages": [current]}
            snapshot = {**base, "dialog": dialogue}
            hub._selected_result = lambda: snapshot
            assert await hub._resolve_agent_dialogue_mode(0, run, WorldState.from_scan(snapshot), [quest], None)
            if turn.get("next_message_id"):
                confirmed = {**base, "dialog": {**dialogue, "stages": [{"message_id": turn["next_message_id"]}]}}
                hub._record_quest_action_confirmation(0, NativePendingAction(
                    "choose_dialogue_reply", {"reply_id": turn["reply_id"]}, {}), confirmed)
        assert [args["reply_id"] for _, args in sent] == [3589, 3593, 3596, 3599]

    asyncio.run(scenario())


def test_failed_leaf_is_tied_to_its_path_and_visible_options():
    prefix = {"message_id": 73, "reply_id": 10, "next_message_id": 74, "confirmed": True, "alternatives": [11]}
    leaf = {"message_id": 74, "reply_id": 20, "confirmed": True, "alternatives": [21]}
    attempt = {"turns": [prefix, leaf], "branch": leaf, "outcome": "dialogue_defeat"}
    assert stage_evidence([attempt], [], 73, {10, 11}) == ({10: 74}, {})
    assert stage_evidence([attempt], [prefix], 74, {20, 21}) == ({}, {20: "dialogue_defeat"})
    assert stage_evidence([attempt], [{**prefix, "reply_id": 11}], 74, {20, 21}) == ({}, {})
    assert stage_evidence([attempt], [prefix], 74, {20, 22}) == ({}, {})


def test_model_trace_distinguishes_earlier_answers_from_the_failed_leaf():
    prefix = {"message_id": 4, "question": "Can I see your permit?", "reply_id": 8, "text": "Show permit",
              "next_message_id": 5, "confirmed": True}
    leaf = {"message_id": 5, "question": "Which road?", "reply_id": 10, "text": "The west road", "confirmed": True}
    queued = {"message_id": 5, "reply_id": 11, "text": "The east road"}
    trace = dialogue_attempt_trace({"npc": "Gatekeeper", "outcome": "dialogue_defeat",
                                    "turns": [prefix, leaf, queued], "branch": leaf})
    assert [(edge["reply_id"], edge["result"]) for edge in trace["path"]] == [
        (8, "advanced_to_next_question"), (10, "dialogue_defeat"),
    ]


def test_walkthrough_rules_match_verified_character_values_to_replies():
    from dofus_brain.world.guide_actions import verified_guide_fact_reply

    def options(*texts):
        return [{"reply_id": i, "text": text} for i, text in enumerate(texts, start=1)]

    answers = options("« Féminin. »", "« Masculin. »", "Je ne sais pas.")
    steps = ["Deuxième question : Sexe de votre personnage"]
    assert verified_guide_fact_reply(steps, "Quel est le sexe de la personne ?", answers,
                                     {"character_gender": "male"}) == answers[1]
    assert verified_guide_fact_reply(steps, "Comment s'appelle ton mentor ?", answers,
                                     {"character_gender": "male"}) is None
    amounts = options("100 coraux moritos.", "200 coraux moritos.", "600 coraux moritos.")
    steps = ["Si vous avez entre 500 et 1499 pods libre, répondez 200 coraux.",
             "Si vous avez 2500 pods de libre ou plus, répondez 600 coraux."]
    assert verified_guide_fact_reply(steps, "Combien de coraux pourrais-tu porter ?", amounts,
                                     {"free_pods": 693}) == amounts[1]
    assert verified_guide_fact_reply(steps, "Combien de coraux pourrais-tu porter ?", amounts,
                                     {"free_pods": 2500}) == amounts[2]


def test_numbered_guide_answer_matches_the_live_reply_despite_small_grammar_difference():
    from dofus_brain.world.guide_actions import numbered_guide_reply

    answer = {"reply_id": 3610, "text": "« Un corbac normal ou un vilain petit corbac ? »"}
    steps = ["Sixième question : Un Corbac normal ou d'un vilain petit Corbac."]
    assert numbered_guide_reply(steps, "Combien de noix peut porter un corbac ?", [answer]) == answer
    assert numbered_guide_reply(steps, "Quel est le sexe de la personne ?", [answer]) is None
