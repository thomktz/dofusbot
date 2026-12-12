import asyncio
from types import SimpleNamespace
from dofus_brain.server import Hub, NativePendingAction
from dofus_brain.world.goal_runner import AgentGoalRun
from dofus_brain.world.state import WorldState
from dofus_brain.world.orchestrator import LocalWorldOrchestrator


def guided_decision(reason, selected, schema):
    ids = schema["properties"]["reply_id"]["enum"]
    return {"guide_step": 1, "condition_fact": None,
            "options": [{"reply_id": ident, "verdict": "supports" if ident == selected else "unknown"}
                        for ident in ids if ident is not None],
            "reason": reason, "decision": "reply", "reply_id": selected}


def test_starter_retry_remembers_the_failed_branch_before_quest_acceptance():
    async def scenario():
        hub = object.__new__(Hub)
        run = AgentGoalRun(0, "Follow the guide", job_kind="questing")
        run.pending_start_quest_id = run.starter_dialogue_open_for = 1960
        run.job_spec["starter_dialogue_target"] = {"quest_id": 1960, "map_id": 42, "npc_id": 4333}
        hub._agent_goals = {0: run}
        hub._agent_llm_busy = set()
        hub._game_data = SimpleNamespace(quest_info=lambda ident: {"name": "Ça sent le gaz"})
        hub._dialogue_plans = SimpleNamespace(choose=lambda **kwargs: None)
        hub._prepare_quest_guide = lambda *args: asyncio.sleep(0, result=True)
        hub.broadcast = lambda *args: None
        hub.agent_goal_payload = lambda account: {}
        dialogue = {"npc_id": 4333, "npc_name": "Setsinbol", "actor_id": -20, "stages": [
            {"message_id": 30830, "options": [
                {"reply_id": 37232, "text": "En savoir plus sur Astrub."},
                {"reply_id": 37235, "text": "Demander s'il a encore besoin de vous."},
            ]}]}
        payload = {"map_id": 42, "dialog": dialogue, "quests": {"active": [], "completed": []}}
        hub._selected_result = lambda: payload
        sent = []
        hub.execute_agent_intent = lambda action, args, reason: sent.append(args["reply_id"]) or {"sent": True}

        async def choose(account, prompt, schema, validate, **kwargs):
            ids = schema["properties"]["reply_id"]["enum"]
            if sent:
                assert ids == [None, 37235]
                assert "no_quest_progress" in prompt
            return SimpleNamespace(data=validate({"reason": "Try a live branch.", "decision": "reply", "reply_id": ids[1]}))

        hub._llm_coordinator = SimpleNamespace(chat_json=choose)
        await hub._resolve_agent_dialogue_mode(0, run, WorldState.from_scan(payload), [], 1960)
        hub._record_quest_action_confirmation(0, NativePendingAction("choose_dialogue_reply", {"reply_id": 37232}, {}))
        payload["dialog"] = None
        assert not hub._retry_finished_quest_dialogue(run, WorldState.from_scan(payload), [], None, payload)
        payload["dialog"] = dialogue
        await hub._resolve_agent_dialogue_mode(0, run, WorldState.from_scan(payload), [], 1960)
        assert sent == [37232, 37235]

    asyncio.run(scenario())


def test_exploratory_dialogue_does_not_click_sole_reply_for_another_effect():
    async def scenario():
        hub = object.__new__(Hub)
        run = AgentGoalRun(0, "Complete quests", job_kind="questing")
        vendor = {"mode": "talk", "map_id": 42, "npc_id": 17, "item_id": 81,
                  "target_quantity": 1, "resource": "Milk", "shop_available": True,
                  "alternatives": ["Parler", "Acheter/Vendre"]}
        run.job_spec["vendor_acquisition"] = vendor
        hub._agent_goals = {0: run}
        hub._agent_llm_busy = set()
        hub.broadcast = lambda *args: None
        hub.agent_goal_payload = lambda account: {}
        payload = {"map_id": 42, "dialog": {"npc_id": 17, "npc_name": "Merchant",
                   "options": [{"reply_id": 18, "text": "Order a beer."}]}}
        hub._selected_result = lambda: payload
        hub._vendor_dialogue_ocr = lambda profile: asyncio.sleep(0, result=[
            {"text": "Order a beer.", "box": [100, 220, 200, 245]}])
        async def classify(account, prompt, **kwargs):
            assert "Milk" in prompt and "Order a beer." in prompt and "Acheter/Vendre" in prompt
            assert "[100, 220, 200, 245]" in prompt
            assert "reply" not in kwargs["schema"]["properties"]["decision"]["enum"]
            return SimpleNamespace(data={"reason": "The only offer is beer.", "decision": "different_action", "reply_id": None})
        hub._llm_coordinator = SimpleNamespace(chat_json=classify)
        sent = []
        hub.execute_agent_intent = lambda action, args, reason: sent.append(action) or {"sent": True}
        assert await hub._resolve_agent_dialogue_mode(0, run, WorldState.from_scan(payload), [], None)
        assert sent == ["leave_dialogue"]
        assert vendor["mode"] == "review"
        assert "did not yield Milk" in vendor["talk_failure"]
        assert run.state == "waiting_confirmation"
    asyncio.run(scenario())


def test_vendor_supervisor_uses_ocr_then_yields_to_a_verified_item_reply():
    async def scenario():
        hub = object.__new__(Hub)
        run = AgentGoalRun(0, "Get Milk", job_kind="questing")
        vendor = {"mode": "talk", "map_id": 42, "npc_id": 17, "item_id": 81,
                  "target_quantity": 1, "resource": "Milk", "price_limit": 5, "verified_reply_ids": [22]}
        run.job_spec["vendor_acquisition"] = vendor
        hub._agent_goals = {0: run}
        hub._agent_llm_busy = set()
        hub.broadcast = lambda *args: None
        hub.agent_goal_payload = lambda account: {}
        payload = {"map_id": 42, "dialog": {"npc_id": 17, "npc_name": "Merchant", "stages": [
            {"message_id": 11, "options": [{"reply_id": 21, "text": "Ask about the products"}]},
        ]}}
        hub._selected_result = lambda: payload
        hub._vendor_dialogue_ocr = lambda profile: asyncio.sleep(0, result=[
            {"text": "Ask about the products", "box": [100, 220, 200, 245]}])
        calls = []

        async def classify(account, prompt, **kwargs):
            calls.append(prompt)
            assert "visible_ocr" in prompt
            return SimpleNamespace(data={"reason": "Asking about products may reveal the milk.", "decision": "reply", "reply_id": 21})

        hub._llm_coordinator = SimpleNamespace(chat_json=classify)
        sent = []
        hub.execute_agent_intent = lambda action, args, reason: sent.append((action, args)) or {"sent": True}
        await hub._resolve_agent_dialogue_mode(0, run, WorldState.from_scan(payload), [], None)
        assert run.state == "waiting_confirmation"
        payload["dialog"]["stages"].append({"message_id": 12, "options": [
            {"reply_id": 22, "text": "Buy Milk for 5 kamas"},
        ]})
        run.set_state("running")
        await hub._resolve_agent_dialogue_mode(0, run, WorldState.from_scan(payload), [], None)
        assert sent == [("choose_dialogue_reply", {"reply_id": 21}), ("choose_dialogue_reply", {"reply_id": 22})]
        assert len(calls) == 1

    asyncio.run(scenario())


def test_terminal_dialogue_closes_without_model_and_waits_for_confirmation():
    async def scenario():
        hub = object.__new__(Hub)
        run = AgentGoalRun(0, "Complete quests", job_kind="questing")
        sent = []
        hub.execute_agent_intent = lambda action, args, reason: sent.append((action, args)) or {"sent": True}
        payload = {"dialog": {"stages": [
            {"message_id": 1, "options": [{"reply_id": 12, "text": "Propose a solution"}]},
            {"message_id": 2, "options": [], "replies_decoded": True},
        ]}}
        assert await hub._resolve_agent_dialogue_mode(0, run, WorldState.from_scan(payload), [], None)
        assert sent == [("leave_dialogue", {})]
        assert run.state == "waiting_confirmation"

        payload["dialog"]["stages"][-1]["replies_decoded"] = False
        assert await hub._resolve_agent_dialogue_mode(0, run, WorldState.from_scan(payload), [], None)
        assert sent == [("leave_dialogue", {})]
        assert run.state == "paused"
    asyncio.run(scenario())


def test_confirmed_quest_completion_closes_the_old_dialogue_before_other_replies():
    async def scenario():
        hub = object.__new__(Hub)
        run = AgentGoalRun(0, "Complete quests", job_kind="questing")
        run.job_spec["open_quest_dialogue"] = {"map_id": 42, "actor_id": -20, "progress": {"quest_id": 1}}
        sent = []
        hub.execute_agent_intent = lambda action, args, reason: sent.append((action, args)) or {"sent": True}
        payload = {"map_id": 42, "quests": {"completed": [{"quest_id": 1}]},
                   "dialog": {"actor_id": -20, "stages": [{"message_id": 4,
                       "options": [{"reply_id": 7, "text": "Use the keyring"}], "replies_decoded": True}]}}
        hub._selected_result = lambda: payload
        assert await hub._resolve_agent_dialogue_mode(0, run, WorldState.from_scan(payload), [], None)
        assert sent == [("leave_dialogue", {})]
        assert run.state == "waiting_confirmation"

    asyncio.run(scenario())


def test_ambiguous_quest_dialogue_loads_relevant_guide_before_model():
    async def scenario():
        hub = object.__new__(Hub)
        hub.account_manager = SimpleNamespace(active_account_id=0)
        run = AgentGoalRun(0, 'Complete quests', job_kind='questing')
        hub._agent_goals = {0: run}
        hub._agent_goal_store = SimpleNamespace(save=lambda run: None)
        hub._agent_llm_busy = set()
        hub.broadcast = lambda *args: None
        hub.agent_goal_payload = lambda account: {}
        hub._dialogue_plans = SimpleNamespace(choose=lambda **kwargs: None)
        fetched = []
        def fetch(quest_id, name, previous):
            fetched.append((quest_id, name))
            return {'found': True, 'quest_id': quest_id, 'preparation_version': 1, 'guide': {'sections': ['Challenge his story']}}
        hub._guides = SimpleNamespace(prepare_guide=fetch)
        hub._game_data = SimpleNamespace(quest_info=lambda quest_id: {})
        payload = {'map_id': 42, 'dialog': {'npc_id': 1515, 'stages': [{'message_id': 99, 'options': [
            {'reply_id': 1, 'text': 'Challenge'}, {'reply_id': 2, 'text': 'Leave'}]}]}}
        hub._selected_result = lambda: payload
        seen = []
        async def choose(account, prompt, **kwargs):
            seen.append((run.job_spec.get('guide_context'), prompt))
            return SimpleNamespace(data=guided_decision("Challenge matches the guide.", 1, kwargs["schema"]))
        hub._llm_coordinator = SimpleNamespace(chat_json=choose)
        hub.execute_agent_intent = lambda *args: {'sent': True}
        quests = [{'quest_id': 1, 'name': 'Other', 'objectives': [{'map_id': 9, 'reached': False}]},
                  {'quest_id': 1634, 'name': 'Espoirs et tragédies', 'objectives': [{'map_id': 42, 'reached': False}]}]
        assert await hub._resolve_agent_dialogue_mode(0, run, WorldState.from_scan(payload), quests, None)
        assert fetched == [(1634, 'Espoirs et tragédies')]
        assert seen[0][0]['guide']['sections'] == ['Challenge his story']
        assert 'unfinished_objectives' in seen[0][1]
        assert 'Challenge his story' in seen[0][1]
        assert '"reply_id": 1' in seen[0][1]
        assert run.last_action['args']['reply_id'] == 1
        assert run.last_action['reason'] == 'Challenge matches the guide.'
        assert any('Challenge matches the guide.' in entry['text'] for entry in run.messages)
    asyncio.run(scenario())


def test_quest_dialogue_reopens_failed_branch_and_excludes_it_from_next_model_choice():
    from dofus_brain.server import NativePendingAction
    from dofus_brain.world import Actor

    async def scenario():
        hub = object.__new__(Hub)
        run = AgentGoalRun(0, "Complete Chacha Blues", job_kind="questing")
        hub._agent_goals = {0: run}
        hub._agent_llm_busy = set()
        hub.broadcast = lambda *args: None
        hub.agent_goal_payload = lambda account: {}
        hub._dialogue_plans = SimpleNamespace(choose=lambda **kwargs: None)
        hub._prepare_quest_guide = lambda *args: asyncio.sleep(0, result=True)
        hub._map_assets = SimpleNamespace(position=lambda mid: {})
        run.job_spec["guide_context"] = {"quest_id": 1992, "supplemental": {"sections": [
            "Caresser le chacha pour lancer la quête. Après la promenade, choisir « Constater sa tristesse »."
        ]}}
        quest = {"quest_id": 1992, "step_id": 2653, "name": "Chacha Blues", "objectives": [
            {"objective_id": 14154, "description": "Donner du lait", "reached": True},
            {"objective_id": 14206, "description": "Vérifier que le chacha se porte bien", "map_id": 42, "reached": False},
        ]}
        dialogue = {"npc_id": 1515, "npc_name": "Soki", "actor_id": -20002,
                    "stages": [{"message_id": 99, "options": [
                        {"reply_id": 1, "text": "Caresser le chacha"},
                        {"reply_id": 2, "text": "Constater sa tristesse"},
                        {"reply_id": 3, "text": "Quitter"},
                    ]}]}
        payload = {"map_id": 42, "dialog": dialogue, "quests": {"active": [quest]}}
        hub._selected_result = lambda: payload
        calls = []

        async def choose(account, prompt, schema, validate, **kwargs):
            assert list(schema["properties"]) == ["guide_step", "condition_fact", "options", "reason", "decision", "reply_id"]
            permitted = schema["properties"]["reply_id"]["enum"]
            calls.append(permitted)
            assert '"description": "Donner du lait", "reached": true' in prompt
            assert "Constater sa tristesse" in prompt
            if len(calls) == 1:
                return SimpleNamespace(data=guided_decision("Test the initial branch.", 1, schema))
            assert "no_quest_progress" in prompt
            assert "Soki" in prompt
            assert '"path": [{"message_id": 99' in prompt
            assert '"result": "no_quest_progress"' in prompt
            return SimpleNamespace(data=validate(guided_decision(
                "The guide says to observe his sadness after the walk.", 2, schema)))

        hub._llm_coordinator = SimpleNamespace(chat_json=choose)
        sent = []
        hub.execute_agent_intent = lambda action, args, reason: sent.append((action, args)) or {"sent": True}

        await hub._resolve_agent_dialogue_mode(0, run, WorldState.from_scan(payload), [quest], None)
        hub._record_quest_action_confirmation(0, NativePendingAction("choose_dialogue_reply", {"reply_id": 1}, {}))
        payload["dialog"] = None
        closed = WorldState.from_scan(payload)
        closed.actors[-20002] = Actor(-20002, "npc", "Soki", 375, metadata={"npc_id": 1515})
        assert hub._retry_finished_quest_dialogue(run, closed, [quest], None)
        payload["dialog"] = dialogue
        await hub._resolve_agent_dialogue_mode(0, run, WorldState.from_scan(payload), [quest], None)
        hub._record_quest_action_confirmation(0, NativePendingAction("choose_dialogue_reply", {"reply_id": 2}, {}))
        payload["dialog"] = None
        quest["objectives"][1]["reached"] = True
        assert not hub._retry_finished_quest_dialogue(run, closed, [quest], None)
        assert sent == [("choose_dialogue_reply", {"reply_id": 1}), ("talk_to_npc", {"entity_id": -20002}),
                        ("choose_dialogue_reply", {"reply_id": 2})]
        assert calls == [[None, 1, 2, 3], [None, 2, 3]]
        assert run.job_spec["quest_dialogue_history"][-1]["outcome"] == "quest_progress_changed"

    asyncio.run(scenario())


def test_ordinary_dialogue_sends_its_sole_reply_without_a_prior_stage_or_model():
    async def scenario():
        hub = object.__new__(Hub)
        run = AgentGoalRun(0, "Complete quests", job_kind="questing")
        payload = {"map_id": 42, "dialog": {"npc_id": 5, "actor_id": -20012, "stages": [
            {"message_id": 13, "options": [{"reply_id": 8, "text": "Donner les objets demandés."}]},
        ]}}
        hub._selected_result = lambda: payload
        sent = []
        hub.execute_agent_intent = lambda action, args, reason: sent.append((action, args)) or {"sent": True}
        quests = [{"quest_id": 13, "name": "A quest", "objectives": [{"map_id": 42, "reached": False}]}]
        assert await hub._resolve_agent_dialogue_mode(0, run, WorldState.from_scan(payload), quests, None)
        assert sent == [("choose_dialogue_reply", {"reply_id": 8})]

    asyncio.run(scenario())


def test_open_starter_dialogue_does_not_inherit_the_active_quests_guide():
    from dofus_brain.world import Actor

    async def scenario():
        hub = object.__new__(Hub)
        run = AgentGoalRun(0, "Complete both achievements", job_kind="questing")
        payload = {"map_id": 42, "dialog": {"npc_id": 15, "actor_id": -20, "npc_name": "A starter", "stages": [
            {"message_id": 90, "options": [{"reply_id": 1, "text": "Ask about the class quest."},
                                           {"reply_id": 2, "text": "Leave."}]},
        ]}}
        state = WorldState.from_scan(payload)
        hub._bind_starter_dialogue(run, 11, state, Actor(-20, "npc", "A starter", 21, metadata={"npc_id": 15}))
        hub._selected_result = lambda: payload
        hub._game_data = SimpleNamespace(quest_info=lambda ident: {"name": "The class quest"})
        hub._agent_goals = {0: run}
        hub._agent_llm_busy = set()
        hub.broadcast = lambda *args: None
        hub.agent_goal_payload = lambda account: {}
        hub._dialogue_plans = SimpleNamespace(choose=lambda **kwargs: None)
        hub.execute_agent_intent = lambda *args: {"sent": True}
        run.job_spec["guide_context"] = {"quest_id": 29, "guide": {"sections": ["Find the tourists."]}}

        async def prepare(account, job, quest_id, name):
            assert quest_id == 11
            job.job_spec["guide_context"] = {"quest_id": quest_id, "guide": {"sections": ["Meet the class trainer."]}}
            return True

        async def choose(account, prompt, **kwargs):
            assert "Accept The class quest from A starter" in prompt
            assert "Meet the class trainer." in prompt
            assert "Find the tourists." not in prompt
            return SimpleNamespace(data=guided_decision("The class question can lead to the offer.", 1, kwargs["schema"]))

        hub._prepare_quest_guide = prepare
        hub._llm_coordinator = SimpleNamespace(chat_json=choose)
        current = {"quest_id": 29, "name": "Tourists", "objectives": [{"map_id": 42, "description": "Find the tourists."}]}
        assert await hub._resolve_agent_dialogue_mode(0, run, state, [current], None)
        assert run.last_action["args"] == {"reply_id": 1}
        payload["dialog"]["npc_id"] = 16
        assert hub._active_starter_dialogue(run, WorldState.from_scan(payload)) is None

    asyncio.run(scenario())


def test_prepared_guide_picks_lykhen_quest_option_not_exit():
    async def scenario():
        hub = object.__new__(Hub)
        hub.account_manager = SimpleNamespace(active_account_id=0)
        run = AgentGoalRun(0, 'Complete quests', job_kind='questing')
        run.job_spec['prepared_quest_guides'] = {'1634': {'quest_id': 1634, 'preparation_version': 1,
            'supplemental': {'sections': ["Lykhen Lesurviven : choisissez « Lui demander s’il a cherché les 6 Dofus »."]}}}
        hub._agent_goals = {0: run}
        hub._dialogue_plans = SimpleNamespace(choose=lambda **kwargs: None)
        hub._game_data = SimpleNamespace(quest_info=lambda quest_id: {})
        payload = {'map_id': 42, 'dialog': {'npc_id': 1515, 'npc_name': 'Lykhen Lesurviven',
            'stages': [{'message_id': 99, 'options': [
                {'reply_id': 24903, 'text': "Lui souhaiter une bonne retraite et s'en aller"},
                {'reply_id': 24916, 'text': "Lui demander s'il a cherché les 6 Dofus"}]}]}}
        hub._selected_result = lambda: payload
        sent = []
        hub.execute_agent_intent = lambda action, args, reason: sent.append((action, args, reason)) or {'sent': True}
        quests = [{'quest_id': 1634, 'name': 'Espoirs et tragédies',
                   'objectives': [{'map_id': 42, 'reached': False}]}]
        assert await hub._resolve_agent_dialogue_mode(0, run, WorldState.from_scan(payload), quests, None)
        assert sent[0][1]['reply_id'] == 24916
        assert 'walkthrough' in sent[0][2]
    asyncio.run(scenario())


def test_unmapped_tavern_guide_context_includes_visible_npc_and_instruction():
    state = {"map": {"id": 153357316, "coords": [0, -3]},
             "actors": [{"entity_id": -20001, "kind": "npc", "name": "Aléha", "cell": 340}],
             "quests": {"active": [{"quest_id": 1634, "name": "Espoirs et tragédies",
                       "objectives": [{"objective_id": 9775, "description": "#1", "reached": False}]}]}}
    knowledge = {"loaded_quest_guide": {"guide": {"sections": [
        "En [0,-3], à l'intérieur de la taverne, vous pourrez parler à Aléha une Ecaflip."]}}}
    context = LocalWorldOrchestrator._compact_retry_context(state, knowledge)
    assert context["actors"][0]["entity_id"] == -20001
    assert "parler à Aléha" in context["guide_excerpt"]
    assert context["active_quests"][0]["objectives"][0]["objective_id"] == 9775


def test_completed_quest_closes_its_dialogue_and_waits_for_confirmation():
    hub = object.__new__(Hub)
    run = AgentGoalRun(0, "Follow the guide", job_kind="questing")
    run.job_spec["open_quest_dialogue"] = {"progress": {"quest_id": 239}, "map_id": 42, "actor_id": -20}
    payload = {"map_id": 42, "dialog": {"actor_id": -20, "options": [{"reply_id": 3}]},
               "quests": {"completed": [{"quest_id": 239}]}}
    sent = []
    hub.execute_agent_intent = lambda action, args, reason: sent.append(action) or {"sent": True}

    assert not hub._close_completed_quest_dialogue(run, {**payload, "fight": {"active": True}})
    assert not hub._close_completed_quest_dialogue(run, {**payload, "dialog": {"actor_id": -21}})
    assert hub._close_completed_quest_dialogue(run, payload)
    assert run.state == "waiting_confirmation"
    assert sent == ["leave_dialogue"]
    assert not hub._close_completed_quest_dialogue(run, {**payload, "dialog": None})


def test_guide_completion_closes_an_untracked_terminal_dialogue():
    hub = object.__new__(Hub)
    run = AgentGoalRun(0, "Follow the guide", job_kind="questing")
    payload = {"dialog": {"stages": [{"options": [{"reply_id": 3}]},
                                     {"replies_decoded": True, "options": []}]}}
    hub.execute_agent_intent = lambda action, args, reason: {"sent": action == "leave_dialogue"}
    assert not hub._close_completed_quest_dialogue(run, payload)
    assert hub._close_completed_quest_dialogue(run, payload, allow_terminal=True)
    assert run.state == "waiting_confirmation"


def test_reply_that_advanced_to_another_question_is_not_a_failed_branch_when_dialogue_closes():
    hub = object.__new__(Hub)
    run = AgentGoalRun(0, "Cross the river", job_kind="questing")
    hub._agent_goals = {0: run}
    quest = {"quest_id": 60, "step_id": 4, "objectives": [{"objective_id": 9, "reached": False}]}
    progress = hub._quest_dialogue_progress(quest)
    turn = {"message_id": 1001, "reply_id": 11, "text": "Verify the crossing", "alternatives": [12]}
    run.job_spec["open_quest_dialogue"] = {"map_id": 42, "actor_id": -20, "npc_id": 5,
                                          "progress": progress, "turns": [turn], "stock": {}}
    pending = NativePendingAction("choose_dialogue_reply", {"reply_id": 11}, {})
    hub._record_quest_action_confirmation(0, pending, {"map_id": 42,
                                                       "dialog": {"actor_id": -20, "message_id": 1002}})
    assert turn["next_message_id"] == 1002
    assert not hub._retry_finished_quest_dialogue(run, WorldState.from_scan({"map_id": 42}), [quest], None)
    assert run.job_spec["quest_dialogue_history"][0]["branch"] is None


def test_terminated_dialogue_does_not_reopen_after_reconnecting_on_the_same_map():
    hub = object.__new__(Hub)
    run = AgentGoalRun(0, "Cross the river", job_kind="questing")
    quest = {"quest_id": 60, "step_id": 4, "objectives": [{"objective_id": 9, "reached": False}]}
    run.job_spec["open_quest_dialogue"] = {
        "map_id": 42, "actor_id": -20, "npc_id": 5, "stock": {},
        "progress": hub._quest_dialogue_progress(quest),
        "turns": [{"message_id": 1001, "reply_id": 11, "text": "Verify the crossing",
                   "alternatives": [12], "confirmed": True, "terminal_receipt": {"client_port": 62000}}],
    }
    fresh = {"map_id": 42, "flow": {"client_port": 62001}}
    assert not hub._retry_finished_quest_dialogue(run, WorldState.from_scan(fresh), [quest], None, fresh)
    assert run.job_spec["quest_dialogue_history"][0]["outcome"] == "scene_or_inventory_changed"


def test_failure_recovery_cannot_click_a_quest_reply_rejected_by_dialogue_planner():
    hub = object.__new__(Hub)
    run = AgentGoalRun(0, "Cross the river", job_kind="questing")
    hub._selected_result = lambda: {"map_id": 42, "dialog": {"message_id": 11, "replies": [12, 13]}}
    hub._failure_review_scope = lambda _payload: "live-dialogue"
    proposal = {"action": "choose_dialogue_reply", "args": {"reply_id": 12}}
    recovery = {"scope": "live-dialogue", "evidence": {"alternative": proposal}}

    assert not hub._apply_goal_failure_alternative(run, recovery)
