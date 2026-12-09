import asyncio
from types import SimpleNamespace

from dofus_brain.server import Hub


def setup_hub():
    hub = object.__new__(Hub)
    hub._auto_fight = SimpleNamespace(enabled=True)
    hub._active_profile_id = 'cra1'
    hub.account_manager = SimpleNamespace(active_account_id=0)
    hub._profile_processes = {'cra1': SimpleNamespace(pid=10)}
    hub._profile_input_lock = asyncio.Lock()
    state = {'fight': {'active': True, 'phase': 'turn', 'actor_id': 100, 'turn': 2,
                       'fighters': [{'id': -1, 'cell': 42, 'alive': True}]}}
    hub._selected_result = lambda: state
    actions = []
    controller = SimpleNamespace(find_window_by_pid=lambda pid: SimpleNamespace(content=SimpleNamespace(w=100, h=100)),
                                 preposition_for_pid=lambda pid, action: actions.append(action))
    grid = SimpleNamespace(center=lambda cell: (cell, 30))
    hub.agent = SimpleNamespace(ctl=controller, perceiver=SimpleNamespace(grid_for=lambda *args: grid))
    hub._combat_debug = SimpleNamespace(record=lambda *args: None)
    async def allowed(*args): pass
    hub._validate_allowed_click = allowed
    pending_action = SimpleNamespace(before={'fight_actor_id': 100, 'fight_turn': 2})
    return hub, state, actions, pending_action


def test_preposition_moves_only_while_confirmation_is_pending():
    async def run():
        hub, state, actions, pending = setup_hub()
        table = {'cra1': pending}
        await hub._preposition_combat_followup('cra1', 0, table, 'cra1', pending, {'cell': 42, 'target_id': '-1'})
        assert [a['kind'] for a in actions] == ['move']
        table.clear()
        await hub._preposition_combat_followup('cra1', 0, table, 'cra1', pending, {'cell': 42, 'target_id': '-1'})
        assert len(actions) == 1
    asyncio.run(run())


def test_preposition_skips_moved_target_changed_turn_or_interruption():
    async def run():
        hub, state, actions, pending = setup_hub()
        table = {'cra1': pending}
        state['fight']['fighters'][0]['cell'] = 43
        await hub._preposition_combat_followup('cra1', 0, table, 'cra1', pending, {'cell': 42, 'target_id': '-1'})
        state['fight']['fighters'][0]['cell'] = 42
        state['fight']['turn'] = 3
        await hub._preposition_combat_followup('cra1', 0, table, 'cra1', pending, {'cell': 42, 'target_id': '-1'})
        state['fight']['turn'] = 2
        hub._auto_fight.enabled = False
        await hub._preposition_combat_followup('cra1', 0, table, 'cra1', pending, {'cell': 42, 'target_id': '-1'})
        assert actions == []
    asyncio.run(run())


def test_preposition_rechecks_interruption_after_waiting_for_input_lock():
    async def run():
        hub, state, actions, pending = setup_hub()
        table = {'cra1': pending}
        await hub._profile_input_lock.acquire()
        task = asyncio.create_task(hub._preposition_combat_followup(
            'cra1', 0, table, 'cra1', pending, {'cell': 42, 'target_id': '-1'}))
        await asyncio.sleep(.05)
        hub._auto_fight.enabled = False
        hub._profile_input_lock.release()
        await task
        assert actions == []
    asyncio.run(run())
