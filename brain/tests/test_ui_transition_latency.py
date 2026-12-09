import asyncio
from types import SimpleNamespace

from dofus_brain.server import Hub


def test_ui_scan_yields_to_confirmed_fight_and_cancels_observation():
    async def scenario():
        hub = object.__new__(Hub)
        state = {'map_id': 1, 'fight': {'active': False}}
        hub._selected_result = lambda: state
        cancelled = asyncio.Event()
        async def observe(*args):
            try:
                await asyncio.sleep(10)
            finally:
                cancelled.set()
        hub._observe_client_ui_before_step = observe
        action = SimpleNamespace(before={'map_id': 1}, expected={})
        pending = {'cra1': action}
        async def fight_arrives():
            await asyncio.sleep(.02)
            state['fight']['active'] = True
        asyncio.create_task(fight_arrives())
        assert not await asyncio.wait_for(hub._observe_ui_until_transition(0, None, 'attack_monster_group', action, pending, 'cra1'), .5)
        assert cancelled.is_set()
    asyncio.run(scenario())


def test_ui_scan_still_handles_popup_without_protocol_transition():
    async def scenario():
        hub = object.__new__(Hub)
        hub._selected_result = lambda: {'map_id': 1, 'fight': {'active': False}}
        async def observe(*args):
            await asyncio.sleep(.01)
            return True
        hub._observe_client_ui_before_step = observe
        action = SimpleNamespace(before={'map_id': 1}, expected={})
        assert await hub._observe_ui_until_transition(0, None, 'attack_monster_group', action, {'cra1': action}, 'cra1')
    asyncio.run(scenario())


def test_ui_scan_yields_to_map_transition():
    async def scenario():
        hub = object.__new__(Hub)
        state = {'map_id': 1}
        hub._selected_result = lambda: state
        async def observe(*args):
            await asyncio.sleep(10)
        hub._observe_client_ui_before_step = observe
        action = SimpleNamespace(before={'map_id': 1}, expected={})
        async def arrived():
            await asyncio.sleep(.02)
            state['map_id'] = 2
        asyncio.create_task(arrived())
        assert not await asyncio.wait_for(hub._observe_ui_until_transition(0, None, 'navigate_to_map', action, {'cra1': action}, 'cra1'), .5)
    asyncio.run(scenario())


def test_ui_scan_yields_to_interactive_confirmation_without_waiting_for_dispatch():
    async def scenario():
        hub = object.__new__(Hub)
        state = {'map_id': 1, 'character': {'entity_id': 99}, 'map_events': []}
        hub._selected_result = lambda: state
        cancelled = asyncio.Event()
        async def observe(*args):
            try:
                await asyncio.sleep(10)
            finally:
                cancelled.set()
        hub._observe_client_ui_before_step = observe
        action = SimpleNamespace(before={'map_id': 1, 'map_last_offset': 30}, expected={'interactive_id': 18})
        async def confirmation():
            await asyncio.sleep(.02)
            state['map_events'] = [{'kind': 'interactive_used', 'offset': 35, 'element_id': 18, 'actor_id': 99}]
        asyncio.create_task(confirmation())
        assert not await asyncio.wait_for(hub._observe_ui_until_transition(0, None, 'use_interactive', action, {'cra1': action}, 'cra1'), .5)
        assert cancelled.is_set()
    asyncio.run(scenario())
