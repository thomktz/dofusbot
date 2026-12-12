import pytest

from dofus_brain.world.attack_execution import AttackExecutor
from dofus_brain.world.state import Actor, WorldState


def test_attack_market_interrupt_requires_open_market_and_no_fight():
    from dofus_brain.server import Hub, NativePendingAction
    attack = NativePendingAction("attack_monster_group", {"group_id": -5}, {})
    talk = NativePendingAction("talk_to_npc", {}, {})
    assert Hub._attack_opened_market(attack, {"market": {"house_open": True}})
    assert not Hub._attack_opened_market(attack, {"market": {"house_open": False}})
    assert not Hub._attack_opened_market(attack, {"market": {"house_open": True}, "fight": {"active": True}})
    assert not Hub._attack_opened_market(talk, {"market": {"house_open": True}})


class Transport:
    def __init__(self): self.attacks = []
    def attack_monster(self, group_id): self.attacks.append(group_id)


def state(map_id=10, fight="out_of_fight"):
    value = WorldState.empty(); value.map_id = map_id; value.fight_phase = fight
    value.character = {"hp": 100, "hp_max": 100}
    value.actors[-5] = Actor(-5, "monster_group", cell=100)
    return value


def test_attack_waits_for_fight_state_confirmation():
    executor, transport = AttackExecutor(), Transport()
    executor.attack(state(), -5, transport)  # type: ignore[arg-type]
    assert transport.attacks == [-5]
    assert executor.observe(state()) is None
    assert executor.observe(state(fight="placement")) == {"state": "confirmed", "kind": "attack", "group_id": -5, "fight_map_id": 10}


def test_attack_timeout_and_map_change_are_not_success():
    executor, transport = AttackExecutor(), Transport()
    executor.attack(state(), -5, transport)  # type: ignore[arg-type]
    assert executor.observe(state(map_id=11)) == {"state": "cancelled", "kind": "attack", "group_id": -5, "reason": "map changed before fight start"}
    executor.attack(state(), -5, transport)  # type: ignore[arg-type]
    executor.pending.started_at = 0
    assert executor.expire(0.1) == {"state": "timed_out", "kind": "attack", "group_id": -5}


def test_attack_refuses_any_non_full_or_unconfirmed_health():
    executor, transport = AttackExecutor(), Transport()
    wounded = state(); wounded.character = {"hp": 99, "hp_max": 100}
    import pytest
    with pytest.raises(ValueError, match="not at full health"):
        executor.attack(wounded, -5, transport)  # type: ignore[arg-type]
    unconfirmed = state(); unconfirmed.character = {}
    with pytest.raises(ValueError, match="protocol-confirmed"):
        executor.attack(unconfirmed, -5, transport)  # type: ignore[arg-type]
    assert transport.attacks == []


@pytest.mark.parametrize("threshold", [90, 95])
def test_fast_farming_uses_the_same_strict_health_threshold_for_planning_and_attack(threshold):
    from dofus_brain.world.offline_planning import pack_assessment

    executor, transport = AttackExecutor(), Transport()
    live = state()
    for hp in (None, 10 * threshold - 1, 10 * threshold):
        live.character = {"hp": hp, "hp_max": 1000}
        assert not pack_assessment(live.character, {}, fight_hp_percent=threshold)["fight_ready"]
        with pytest.raises(ValueError):
            executor.attack(live, -5, transport, fight_hp_percent=threshold)
    live.character["hp"] = 10 * threshold + 1
    assert pack_assessment(live.character, {}, fight_hp_percent=threshold)["fight_ready"]
    executor.attack(live, -5, transport, fight_hp_percent=threshold)
    assert transport.attacks == [-5]


def test_native_attack_waits_for_post_fight_dismissal_and_refreshes_pack():
    import asyncio
    from types import SimpleNamespace
    from dofus_brain.server import Hub, NativePendingAction

    async def scenario():
        hub = object.__new__(Hub)
        hub._active_profile_id = "one"
        hub.account_manager = SimpleNamespace(active_account_id=0)
        pending = NativePendingAction("attack_monster_group", {"group_id": -5}, {})
        hub._profile_native_pending = {"one": pending}
        hub._native_pending = {}
        result = {"map_id": 10, "fight": {"active": False}, "groups": [{"entity_id": -5, "cell": 100}]}
        hub._selected_result = lambda: result
        clicks = []
        async def click(cell, reason, *, clear_player=True, target_pack_id=None):
            assert target_pack_id == -5
            clicks.append(cell)
        hub.click_cell = click
        ready = asyncio.Event()
        dismiss = asyncio.create_task(ready.wait())
        hub._transient_dismiss_tasks = {"one": dismiss}
        action = asyncio.create_task(hub._attack_live_group(-5, 10, expected_pending=pending))
        await asyncio.sleep(0)
        assert clicks == []
        result["groups"][0]["cell"] = 120
        ready.set()
        await action
        assert clicks == [120]
        assert pending.expected["target_cell"] == 120
    asyncio.run(scenario())


def test_native_attack_retry_keeps_the_existing_confirmation_barrier(tmp_path):
    import asyncio
    from types import SimpleNamespace
    from dofus_brain.server import Hub, NativePendingAction

    async def scenario():
        hub = object.__new__(Hub)
        hub._active_profile_id = "one"
        hub.account_manager = SimpleNamespace(active_account_id=0)
        hub.bus = SimpleNamespace(log=lambda *args, **kwargs: None)
        hub._combat_debug = SimpleNamespace(record=lambda *args, **kwargs: None)
        hub._debug_dump_dir = tmp_path
        hub._network_path = None
        hub._send_network = lambda: None
        hub._require_live_native_ui = lambda: None
        hub._agent_goals = {}
        hub._selected_result = lambda: {"map_id": 10, "fight": {"active": False}}
        async def save_screenshot(*args, **kwargs):
            pass
        hub._save_failure_screenshot = save_screenshot
        keys = []
        async def send_key(action):
            keys.append(action["key"])
            return True
        hub._execute_profile_action = send_key
        pending = NativePendingAction("attack_monster_group", {"group_id": -5, "map_id_at_attack": 10}, {})
        hub._profile_native_pending = {"one": pending}
        calls = []
        async def attack(group_id, map_id, expected_pending=None):
            calls.append((group_id, map_id, expected_pending))
        hub._attack_live_group = attack
        for attempt in (1, 2):
            hub._schedule_attack_retry(pending, profile_id="one")
            await pending.retry_task
            assert pending.retries == attempt and not pending.retry_in_progress
        assert calls == [(-5, 10, pending), (-5, 10, pending)]
        assert keys == []  # An unknown overlay must not open the main menu.
        assert hub._profile_native_pending["one"] is pending
    asyncio.run(scenario())


def test_post_fight_dismisses_level_and_recap_before_waking_job():
    import asyncio
    from types import SimpleNamespace
    from dofus_brain.server import Hub

    async def scenario():
        hub = object.__new__(Hub)
        hub._active_profile_id = "one"
        hub._transient_dismiss_tasks = {}
        hub._profile_processes = {}
        hub.account_manager = SimpleNamespace(active_account_id=0)
        hub._agent_goals = {}
        hub._client_ui_observations = {0: {"kind": "world"}}
        hub._client_ui_pixels = {0: "old pixels"}
        hub._client_ui_world_pixels = {0: "old baseline"}
        hub.bus = SimpleNamespace(log=lambda *args, **kwargs: None)
        controller = SimpleNamespace(permissions=lambda: SimpleNamespace(screen_recording=True),
                                     capture=lambda: SimpleNamespace(image=None, scale=1))
        buttons = iter([SimpleNamespace(kind="level_up", x=10, y=20),
                        SimpleNamespace(kind="fight_result", x=30, y=40)])
        hub.agent = SimpleNamespace(ctl=controller, perceiver=SimpleNamespace(
            closer=SimpleNamespace(read=lambda image, scale: next(buttons))))
        clicked = []
        async def click(x, y, reason):
            clicked.append((x, y, reason))
        hub.click_point = click
        keys = []
        async def send(action):
            keys.append(action["key"])
            return True
        hub._execute_profile_action = send
        hub._selected_result = lambda: {"fight": {"active": False}}
        hub._dismiss_transient_ui_after_edge("one", "close confirmed fight result")
        await hub._transient_dismiss_tasks["one"]
        assert clicked == [(10, 20, "close level_up")]
        assert keys == ["escape", "escape"]
        assert not hub._client_ui_observations and not hub._client_ui_pixels and not hub._client_ui_world_pixels
    asyncio.run(scenario())


def test_main_menu_recovery_requires_title_and_unique_return_button():
    import asyncio
    from types import SimpleNamespace
    from dofus_brain.server import Hub

    async def scenario():
        hub = object.__new__(Hub)
        hub._active_profile_id = "one"
        hub._profile_processes = {}
        hub.bus = SimpleNamespace(log=lambda *args, **kwargs: None)
        frame = SimpleNamespace(image=None, scale=2)
        lines = [SimpleNamespace(text="Menu principal", box=(1, 1, 2, 2)),
                 SimpleNamespace(text="Revenir au jeu", box=(100, 200, 300, 240))]
        hub.agent = SimpleNamespace(ctl=SimpleNamespace(capture=lambda: frame),
                                    perceiver=SimpleNamespace(ocr=SimpleNamespace(recognize=lambda _: lines)))
        hub._allowed_ocr_image = lambda frame: frame.image
        hub._selected_result = lambda: {"fight": {"active": False}}
        keys = []
        async def press(action): keys.append(action["key"]); return True
        hub._execute_profile_action = press
        assert await hub._dismiss_visible_main_menu("one")
        assert keys == ["escape"]
        lines.pop(0)
        assert not await hub._dismiss_visible_main_menu("one")
        assert keys == ["escape"]
    asyncio.run(scenario())


def test_post_fight_resumes_quest_goal():
    import asyncio
    from types import SimpleNamespace
    from dofus_brain.server import Hub
    from dofus_brain.world.goal_runner import AgentGoalRun

    async def scenario():
        hub = object.__new__(Hub)
        hub._active_profile_id = "one"
        hub._transient_dismiss_tasks = {}
        hub._profile_processes = {}
        hub.account_manager = SimpleNamespace(active_account_id=0)
        run = AgentGoalRun(0, "Complete quests", job_kind="questing", state="waiting_confirmation")
        hub._agent_goals = {0: run}
        hub._agent_goal_store = SimpleNamespace(save=lambda run: None)
        hub.agent_goal_payload = lambda account: {}
        hub.broadcast = lambda *args: None
        hub.bus = SimpleNamespace(log=lambda *args, **kwargs: None)
        hub._network_status = {"state": "listening"}
        hub.action_status_payload = lambda: {"idle": True}
        hub._selected_result = lambda: {"fight": {"active": False}}
        hub.agent = SimpleNamespace(ctl=SimpleNamespace(permissions=lambda: None))
        async def send(action): return True
        hub._execute_profile_action = send
        calls = []
        async def advance(account): calls.append(account)
        hub._advance_agent_goal = advance
        hub._dismiss_transient_ui_after_edge("one", "close confirmed fight result")
        await hub._transient_dismiss_tasks["one"]
        assert calls == [0] and run.state == "running"
    asyncio.run(scenario())


def test_interrupt_cancels_pending_attack_and_retry():
    import asyncio
    from types import SimpleNamespace
    from dofus_brain.server import Hub, NativePendingAction
    from dofus_brain.world.goal_runner import AgentGoalRun

    async def scenario():
        hub = object.__new__(Hub)
        hub.account_manager = SimpleNamespace(active_account_id=0)
        hub._active_profile_id = "one"
        hub._agent_goals = {0: AgentGoalRun(0, "farm mobs", job_kind="farming", state="waiting_confirmation")}
        hub._auto_fight_after_agent_engage = True
        hub._auto_fight = SimpleNamespace(enabled=False)
        hub._auto_fight_task = None
        hub._transient_dismiss_tasks = {}
        hub._native_pending = {}
        hub._agent_goal_store = SimpleNamespace(save=lambda run: None)
        hub.broadcast = lambda *args: None
        hub.agent_goal_payload = lambda account_id: {}
        hub.bus = SimpleNamespace(log=lambda *args, **kwargs: None)
        reached = []
        async def retry():
            await asyncio.sleep(.05)
            reached.append("clicked")
        pending = NativePendingAction("attack_monster_group", {"group_id": -5}, {})
        pending.retry_task = asyncio.create_task(retry())
        hub._profile_native_pending = {"one": pending}
        hub.pause_agent_goal(0)
        await asyncio.sleep(.1)
        assert reached == []
        assert hub._profile_native_pending == {}
        assert hub._agent_goals[0].state == "paused"
    asyncio.run(scenario())
def test_pack_behind_player_is_not_clicked():
    from dofus_brain.world.attack_execution import pack_obscured_by_player
    from dofus_brain.world.state import WorldState, Actor
    state = WorldState(character={"cell": 518})
    assert pack_obscured_by_player(state, 504)
    assert pack_obscured_by_player(state, 490)
    assert not pack_obscured_by_player(state, 450)
    state.character["cell"] = 100
    state.actors[42] = Actor(id=42, kind="player", cell=518)
    assert pack_obscured_by_player(state, 490)


def test_uncover_step_requires_walkable_empty_non_edge_cell():
    from dofus_brain.world.attack_execution import uncover_pack_step, pack_obscured_by_player
    from dofus_brain.world.state import WorldState
    from dofus_brain.game.grid import Grid
    state = WorldState.empty()
    state.character = {"entity_id": 10, "cell": 518}
    for cell in state.cells.values():
        cell.movable = False
    assert uncover_pack_step(state, 490) is None
    for cell in state.cells.values():
        cell.movable = True
    step = uncover_pack_step(state, 490)
    assert step is not None and 0 < Grid().distance(518, step) <= 3
    assert not pack_obscured_by_player(state, step)
    assert uncover_pack_step(state, 490, excluded={step}) != step
    state.character["cell"] = step
    assert not pack_obscured_by_player(state, 490)

def test_raised_transition_detects_a_mounted_player_above_the_old_cell_limit():
    from dofus_brain.game.grid import Grid
    from dofus_brain.world.attack_execution import player_obscures_screen_point
    from dofus_brain.world.state import WorldState

    grid = Grid(ox=80.25, oy=62.47, cw=73.67, ch=36.97)
    aim = (559.1, 275.7)
    state = WorldState(character={"cell": 300})
    assert player_obscures_screen_point(state, grid, aim)
    state.character["cell"] = 301
    assert not player_obscures_screen_point(state, grid, aim)



def test_monster_pack_occlusion_uses_live_elevated_anchor_for_walk_clicks():
    from dofus_brain.game.grid import Grid
    from dofus_brain.server import monster_pack_covers_point, world_cell_point

    current = state()
    grid = Grid()
    height = [0] * grid.n_cells
    height[100] = 86
    payload = {"map_id": 10, "terrain": {"map_id": 10, "movement_floors": height}}
    x, y = world_cell_point(grid, payload, 100)
    assert monster_pack_covers_point(grid, payload, current, (x, y))
    assert not monster_pack_covers_point(grid, payload, current, (x + .42 * grid.cw, y))
    assert not monster_pack_covers_point(grid, payload, current, grid.center(100))
    current.actors[-5].cell = 101
    assert not monster_pack_covers_point(grid, payload, current, (x, y))


def test_native_attack_never_clicks_an_anchor_shared_by_two_live_packs():
    from dofus_brain.game.grid import Grid
    from dofus_brain.server import MonsterPackUnavailable, monster_pack_click_inset

    current = state()
    current.actors[-6] = Actor(-6, "monster_group", cell=100)
    with pytest.raises(MonsterPackUnavailable, match="another live sprite"):
        monster_pack_click_inset(Grid(), {"map_id": 10}, current, -5, 100)
    current.actors[-6].cell = 101
    assert monster_pack_click_inset(Grid(), {"map_id": 10}, current, -5, 100) == (0., 0.)
