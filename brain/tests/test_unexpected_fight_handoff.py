import asyncio
from types import SimpleNamespace

from dofus_brain.server import Hub, NativeAutoFight, NativePendingAction
from dofus_brain.world.goal_runner import AgentGoalRun
from dofus_brain.world.state import WorldState
from dofus_brain.world.recovery_guard import blocking_context, unexpected_workshop


def test_shared_recovery_classifies_current_ui_and_prioritizes_fight():
    assert blocking_context({"fight": {"active": True}, "market": {"house_open": True}}) == "fight"
    assert blocking_context({"market": {"house_open": True}}) == "unexpected_auction"
    assert blocking_context({"market": {"house_open": True}}, intentional_market=True) == "auction"
    assert blocking_context({"dialog": {"message_id": 5}}) == "dialogue"
    assert blocking_context({"craft": {"skill_id": 27}}) == "workshop"
    assert blocking_context({}) is None
    assert unexpected_workshop({"action": "navigate_to_map"}, None)
    assert not unexpected_workshop({"action": "use_interactive", "reason": "open quest workshop"}, None)
    assert not unexpected_workshop(None, {"stage": "selecting"})


def test_recovery_waits_for_market_close_event():
    pending = NativePendingAction("recovery_close_market", {"market": "closed"}, {"market_open": True})
    assert not Hub._native_pending_transition(pending, {"market": {"house_open": True}}, WorldState.empty())
    assert not Hub._native_pending_transition(pending, {}, WorldState.empty())
    assert Hub._native_pending_transition(pending, {"market": {"house_open": False}}, WorldState.empty())


def test_unexpected_market_defers_the_missed_cell_and_keeps_goal_running():
    hub = object.__new__(Hub)
    hub._auto_fight_after_agent_engage = True
    run = AgentGoalRun(0, 'Farm', job_kind='farming', state='waiting_confirmation')
    hub._agent_goals = {0: run}
    hub._agent_goal_store = SimpleNamespace(save=lambda run: None)
    hub.agent_goal_payload = lambda account_id: {}
    hub.broadcast = lambda *args: None
    hub._combat_debug = SimpleNamespace(record=lambda *args: None)
    pending = NativePendingAction('attack_monster_group', {'map_id_at_attack': 42, 'target_cell': 163}, {})
    hub._interrupt_attack_for_market(0, pending)
    assert run.state == 'waiting_confirmation' and run.job_spec['avoid_attack_cells']['42']['163'] > 0
    assert not hub._auto_fight_after_agent_engage


def test_fight_packet_interrupts_dialogue_and_arms_quest_combat_once():
    async def scenario():
        hub = object.__new__(Hub)
        hub._active_profile_id = 'one'
        hub.account_manager = SimpleNamespace(active_account_id=0)
        run = AgentGoalRun(0, 'Complete quests', job_kind='questing', state='waiting_confirmation')
        hub._agent_goals = {0: run}
        hub._agent_fight_handoffs = set()
        hub._progression_review_tasks = {}
        hub._agent_goal_store = SimpleNamespace(save=lambda run: None)
        hub._auto_fight = NativeAutoFight()
        hub._auto_fight_after_agent_engage = False
        hub._auto_fight_handoff_profile = None
        hub._profile_native_pending = {'one': NativePendingAction('talk_to_npc', {'dialog': 'open'}, {})}
        hub.loop = asyncio.get_running_loop()
        hub.agent_goal_payload = lambda account_id: {}
        hub.broadcast = lambda *args: None
        calls = []
        async def arm(account_id, profile_id): calls.append((account_id, profile_id))
        hub._arm_agent_auto_fight = arm
        payload = {'fight': {'active': True, 'phase': 'placement'}}
        transition = hub._observe_profile_native_pending('one', payload)
        assert transition['reason'] == 'fight started'
        assert not hub._profile_native_pending
        hub._observe_auto_fight_turn('one', payload)
        hub._observe_auto_fight_turn('one', payload)
        await asyncio.sleep(0)
        assert calls == [(0, 'one')]
        assert run.state == 'waiting_confirmation'
        assert 'unexpected fight' in run.messages[-1]['text']
    asyncio.run(scenario())


def test_fight_does_not_auto_resume_paused_goal():
    async def scenario():
        hub = object.__new__(Hub)
        hub._active_profile_id = 'one'
        hub.account_manager = SimpleNamespace(active_account_id=0)
        run = AgentGoalRun(0, 'Complete quests', job_kind='questing', state='paused')
        hub._agent_goals = {0: run}
        hub._agent_fight_handoffs = set()
        hub._auto_fight = NativeAutoFight()
        hub._auto_fight_after_agent_engage = False
        hub.loop = asyncio.get_running_loop()
        hub._observe_auto_fight_turn('one', {'fight': {'active': True, 'phase': 'placement'}})
        assert run.state == 'paused' and not hub._auto_fight.enabled
    asyncio.run(scenario())
