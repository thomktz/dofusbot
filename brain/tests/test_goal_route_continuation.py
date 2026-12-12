import asyncio
import threading
from itertools import chain, repeat

import pytest
from types import SimpleNamespace

from dofus_brain.server import Hub, NativePendingAction
from dofus_brain.game.grid import Grid
from dofus_brain.world.goal_runner import AgentGoalRun
from dofus_brain.world.roleplay_path import roleplay_neighbours
from dofus_brain.world.state import WorldState
from dofus_brain.world.world_route import autotravel_destination, transition_corridor


def test_autotravel_can_take_a_zaap_but_preserves_gates_and_exact_map():
    positions = {map_id: {"x": map_id, "y": -3, "world_map": 1} for map_id in range(1, 7)}
    assets = SimpleNamespace(position=positions.get, positions_at=lambda x, y: [
        (ident, pos) for ident, pos in positions.items() if (pos["x"], pos["y"]) == (x, y)
    ])
    graph = SimpleNamespace(zones=lambda _: {1})
    steps = [{"from_map_id": n, "to_map_id": n + 1, "type": 1, "direction": 0, "skill_id": 0, "criterion": ""}
             for n in range(1, 6)]
    assert autotravel_destination({"steps": steps}, assets, graph, 3) == (6, 6, -3)
    steps[3]["type"] = 32
    assert autotravel_destination({"steps": steps}, assets, graph, 3) == (6, 6, -3)
    steps[3]["criterion"] = "OA=388&PK>99"
    assert autotravel_destination({"steps": steps}, assets, graph, 3) == (6, 6, -3)
    steps[3]["type"] = 1
    assert autotravel_destination({"steps": steps}, assets, graph, 3) == (4, 4, -3)
    steps[3]["type"] = 32
    steps[3]["criterion"] = "Qf=230"
    assert autotravel_destination({"steps": steps}, assets, graph, 3) == (4, 4, -3)
    completed = {"quests": {"completed": [{"quest_id": 230}]}}
    assert autotravel_destination({"steps": steps}, assets, graph, 3, snapshot=completed) == (6, 6, -3)
    steps[3]["criterion"] = ""
    positions[6]["world_map"] = -1
    assert autotravel_destination({"steps": steps}, assets, graph, 3) == (4, 4, -3)
    positions[99] = dict(positions[4])
    assert autotravel_destination({"steps": steps}, assets, graph, 3) is None
    positions[99]["world_map"] = 2
    assert autotravel_destination({"steps": steps}, assets, graph, 3) == (4, 4, -3)
    assert autotravel_destination({"steps": steps[:2]}, assets, graph, 3) is None
    assert autotravel_destination({"steps": steps}, assets, SimpleNamespace(zones=lambda _: {1, 2}), 3) is None

    positions[6]["world_map"] = 10
    positions[100] = {**positions[6], "world_map": 1}
    assert autotravel_destination({"steps": steps}, assets, graph, 3) == (6, 6, -3)
    positions[101] = dict(positions[6])
    assert autotravel_destination({"steps": steps}, assets, graph, 3) is None


def test_autotravel_prefers_verified_approach_to_an_ambiguous_endpoint():
    positions = {map_id: {"x": map_id, "y": -3, "world_map": 1} for map_id in range(1, 7)}
    positions[99] = dict(positions[6])
    assets = SimpleNamespace(position=positions.get, positions_at=lambda x, y: [
        (ident, pos) for ident, pos in positions.items() if (pos["x"], pos["y"]) == (x, y)
    ])
    graph = SimpleNamespace(zones=lambda _: {1})
    steps = [{"from_map_id": n, "to_map_id": n + 1, "type": 1, "direction": 0, "skill_id": 0, "criterion": ""}
             for n in range(1, 6)]
    steps[1]["type"] = 32
    assert autotravel_destination({"steps": steps}, assets, graph, 3) == (5, 5, -3)


def test_regional_return_uses_a_verified_alternative_to_committed_walking_route():
    hub = object.__new__(Hub)
    hub._active_profile_id = "cra1"
    hub.cfg = {"autotravel_min_hops": 3}
    hub._game_data = SimpleNamespace(region_scope=lambda _: {"found": True, "map_ids": [5, 9]})
    positions = {map_id: {"x": map_id, "y": 2, "world_map": 1} for map_id in range(1, 10)}
    positions[10] = dict(positions[5])
    hub._map_assets = SimpleNamespace(position=positions.get, positions_at=lambda x, y: [
        (ident, pos) for ident, pos in positions.items() if (pos["x"], pos["y"]) == (x, y)
    ])
    hub._world_routes = SimpleNamespace(zones=lambda _: {1})

    def route(target, result):
        steps = [{"from_map_id": n, "to_map_id": n + 1, "type": 32, "direction": 0,
                  "skill_id": 0, "criterion": ""} for n in range(1, target)]
        return {"found": True, "hops": len(steps), "steps": steps, "execution": {"ready": True}}

    hub.world_route_payload = route
    live = {"map_id": 1, "flow": {"client_port": 122}, "character": {"entity_id": 9}}
    job = {"region": "Test region", "target_kind": "monster", "regional_target_map": 5}
    assert hub._farm_region_target(job, live)[0] == 9
    assert job["regional_target_map"] == 9


def test_autotravel_uses_exact_outdoor_entrance_of_an_interior_destination():
    positions = {map_id: {"x": map_id, "y": -3, "world_map": 1} for map_id in range(1, 7)}
    positions[6] = {**positions[5], "world_map": -1}
    assets = SimpleNamespace(position=positions.get, positions_at=lambda x, y: [
        (ident, pos) for ident, pos in positions.items() if (pos["x"], pos["y"]) == (x, y)
    ])
    graph = SimpleNamespace(zones=lambda _: {1, 2})
    steps = [{"from_map_id": n, "to_map_id": n + 1, "type": 32, "direction": 0, "skill_id": 184, "criterion": ""}
             for n in range(1, 6)]
    assert autotravel_destination({"steps": steps}, assets, graph, 3) == (5, 5, -3)
    positions[99] = dict(positions[5])
    assert autotravel_destination({"steps": steps}, assets, graph, 3) is None


def test_autotravel_runs_before_an_unavailable_first_crossing_and_then_respects_cooldown():
    hub = object.__new__(Hub)
    hub._active_profile_id = "cra1"
    hub.cfg = {"autotravel_min_hops": 8}
    live = {"map_id": 1, "flow": {"client_port": 122}, "character": {"entity_id": 9}}
    hub._selected_result = lambda: live
    hub._managed_socket_ready = lambda: False
    positions = {map_id: {"x": map_id, "y": 17, "world_map": 1} for map_id in range(1, 10)}
    hub._map_assets = SimpleNamespace(position=positions.get, positions_at=lambda x, y: [(x, positions[x])])
    hub._world_routes = SimpleNamespace(zones=lambda _: {1})
    steps = [{"from_map_id": n, "to_map_id": n + 1, "type": 32, "direction": 0, "skill_id": 0,
              "criterion": "", "cell_id": 80, "id": n}
             for n in range(1, 9)]
    route = {"found": True, "steps": steps, "execution": {"ready": False, "reason": "ferry not in view"}}
    hub.world_route_payload = lambda _target: route

    def queue(action, operation, reason, expectation):
        operation.close()
        return expectation

    hub._queue_native_ui_action = queue
    request = hub.start_world_navigation(9)
    assert request["map_id"] == 9 and request["client_travel"]["coords"] == [9, 17]
    hub._client_travel_cooldowns = {"cra1": (122, float("inf"))}
    with pytest.raises(ValueError, match="ferry not in view"):
        hub.start_world_navigation(9)
    route["execution"] = {"ready": True, "kind": "map_key",
                          "map_change": {"expected_map_id": 2, "direction": "right"}}
    request = hub.start_world_navigation(9)
    assert request["map_id"] == 2 and request["target_map_id"] == 9
    assert request["map_key_direction"] == "right" and "client_travel" not in request


def test_autotravel_renews_on_real_hops_and_confirms_exact_same_flow_destination(monkeypatch):
    pending = NativePendingAction("navigate_to_map", {"client_travel": {"submitted": True}, "map_id": 40},
                                  {"map_id": 10, "map_last_offset": 100, "client_port": 123, "character_id": 7}, started_at=100)
    monkeypatch.setattr("dofus_brain.server.time.monotonic", lambda: 112.0)
    payload = {"map_id": 20, "flow": {"client_port": 123}, "character": {"entity_id": 7},
               "map_events": [{"kind": "map_snapshot", "map_id": 20, "offset": 101}]}
    Hub._note_client_travel_progress(pending, payload)
    assert pending.started_at == 112 and not Hub._native_pending_expired(pending, 121)
    assert not Hub._native_pending_transition(pending, payload, WorldState.from_scan(payload))
    payload["map_events"][-1]["offset"] = 102
    Hub._note_client_travel_progress(pending, payload)
    assert pending.travel_last_map_offset == 101
    payload.update(map_id=40, flow={"client_port": 124})
    payload["map_events"].append({"kind": "map_snapshot", "map_id": 40, "offset": 110})
    assert not Hub._native_pending_transition(pending, payload, WorldState.from_scan(payload))
    payload["flow"] = {"client_port": 123}
    assert Hub._native_pending_transition(pending, payload, WorldState.from_scan(payload))


@pytest.mark.parametrize("focus,leave_departure", [
    ([False, True], False), ([True], False), ([False, False], False), ([False, True], True), ([None], False),
    ([False, False, True], False),
])
def test_autotravel_submits_only_with_focus_and_same_departure_context(focus, leave_departure):
    hub = object.__new__(Hub)
    hub._active_profile_id = "cra1"
    hub.account_manager = SimpleNamespace(active_account_id=0)
    hub.cfg = {}
    hub.bus = SimpleNamespace(log=lambda *_: None)
    hub._require_live_native_ui = lambda: None
    result = {"map_id": 40, "flow": {"client_port": 123}, "character": {"entity_id": 7}}
    hub._selected_result = lambda: result
    commands = []
    frames = chain(focus, repeat(focus[-1]))

    async def chat_focused():
        return next(frames)

    async def chat_state():
        focused = await chat_focused()
        return (focused, 100, 940) if focused is not None else None

    async def execute(action):
        commands.append(action.get("key") or action.get("text") or action["kind"])
        if leave_departure and action["kind"] == "type":
            result["map_id"] = 41
        return True

    hub._execute_profile_action = execute
    hub._chat_input_state = chat_state
    hub._chat_input_focused = chat_focused
    released = []

    async def release(initial, scope):
        released.append(scope)

    hub._release_travel_chat = release
    travel = {"submitted": False}
    if leave_departure:
        with pytest.raises(ValueError, match="departure context changed"):
            asyncio.run(hub._start_client_travel(dict(result), -5, 18, travel))
    elif focus[-1] is not True:
        with pytest.raises(ValueError, match="visible chat input|confirm chat focus"):
            asyncio.run(hub._start_client_travel(result, -5, 18, travel))
    else:
        asyncio.run(hub._start_client_travel(result, -5, 18, travel))
    expected = ["enter"] if focus[0] is False else []
    if focus[0] is False and focus[1] is False:
        expected += ["click"]
    if focus[-1] is True:
        expected += ["a", "/travel -5,18"]
        if not leave_departure:
            expected += ["enter"]
    assert commands == expected
    assert travel["submitted"] == (focus[-1] is True and not leave_departure)
    assert released == ([("cra1", 0)] if travel["submitted"] else [])


@pytest.mark.parametrize("new_flow,in_fight,expected", [(123, False, True), (124, False, False), (123, True, False)])
def test_post_travel_chat_release_accepts_a_new_map_in_the_same_session(new_flow, in_fight, expected):
    hub = object.__new__(Hub)
    hub._active_profile_id = "cra1"
    hub.account_manager = SimpleNamespace(active_account_id=0)
    initial = {"map_id": 10, "flow": {"client_port": 123}, "character": {"entity_id": 5}}
    live = {**initial, "map_id": 20, "flow": {"client_port": new_flow}, "fight": {"active": in_fight}}
    hub._selected_result = lambda: live
    released = []

    async def release(state, scope):
        released.append((state["map_id"], scope))

    hub._release_chat_input = release
    asyncio.run(hub._release_travel_chat(initial, ("cra1", 0)))
    assert released == ([(20, ("cra1", 0))] if expected else [])


@pytest.mark.parametrize("focus,escape,blocked", [
    ([True, False], True, False), ([False], False, False), ([True, True], True, True), ([None], False, True),
    ([True, True, None, False], True, False),
])
def test_map_keyboard_input_only_defocuses_a_confirmed_chat_field(focus, escape, blocked):
    hub = object.__new__(Hub)
    hub._active_profile_id = "cra1"
    hub.account_manager = SimpleNamespace(active_account_id=0)
    hub._selected_result = lambda: {}
    frames = chain(focus, repeat(focus[-1]))
    keys = []

    async def chat_focused():
        return next(frames)

    async def execute(action):
        keys.append(action["key"])
        return True

    hub._chat_input_focused = chat_focused
    hub._execute_profile_action = execute
    if blocked:
        with pytest.raises(ValueError, match="chat is unfocused"):
            asyncio.run(hub._release_chat_input({}, ("cra1", 0)))
    else:
        asyncio.run(hub._release_chat_input({}, ("cra1", 0)))
    assert keys == (["escape"] if escape else [])


@pytest.mark.parametrize("top,bottom,expected", [
    ((182, 179, 230), (182, 179, 230), True),
    ((67, 67, 89), (65, 65, 87), False),
    ((102, 101, 131), (101, 100, 130), False),
    ((33, 33, 44), (33, 33, 44), None),
])
def test_chat_focus_requires_both_rails_of_the_visible_input(top, bottom, expected):
    import numpy as np

    from dofus_brain.perception.chat_focus import chat_input_focused

    image = np.zeros((959, 1153, 3), dtype=np.uint8)
    image[938, 30:216, :] = top
    assert chat_input_focused(image) is None
    image[957, 30:216, :] = bottom
    assert chat_input_focused(image) is expected


def test_ferry_crossing_uses_the_bound_npc_and_reply_after_walking():
    hub = object.__new__(Hub)
    hub._active_profile_id = "cra1"
    initial = {"map_id": 68420613, "flow": {"client_port": 123}, "character": {"entity_id": 42, "cell": 30},
               "inventory": {"kamas": 500}}
    state = dict(initial)
    hub._selected_result = lambda: state
    actions = []

    async def talk(entity, cell, *, native):
        actions.append((entity, cell))
        state["character"] = {**initial["character"], "cell": cell}
        state["dialog"] = {"actor_id": entity, "npc_id": 134, "replies": [387, 18885]}

    async def reply(reply_id, *, native):
        actions.append(reply_id)

    hub.talk_to_npc = talk
    hub.choose_dialog_reply = reply
    asyncio.run(hub._take_npc_crossing(initial, {"entity_id": -20001, "cell": 314, "npc_id": 134,
                                               "reply_id": 387, "fare": 500}))
    assert actions == [(-20001, 314), 387]


def test_ferry_dialogue_belongs_to_pending_route_until_map_changes():
    pending = NativePendingAction("navigate_to_map", {"source_map_id": 99614728,
        "transport_dialogue": {"actor_id": -20000, "npc_id": 136}}, {})
    payload = {"map_id": 99614728, "dialog": {"actor_id": -20000, "npc_id": 136, "replies": [388]}}
    assert not Hub._navigation_dialogue_interrupts(pending, WorldState.from_scan(payload))
    assert Hub._navigation_dialogue_interrupts(pending, WorldState.from_scan({**payload, "map_id": 68420613}))
    payload["dialog"]["npc_id"] = 134
    assert Hub._navigation_dialogue_interrupts(pending, WorldState.from_scan(payload))


@pytest.mark.parametrize(("map_id", "start", "portal", "end", "pit"), [
    (106694150, 133, 554, 540, 371), (106694150, 540, 119, 133, 371),
    (106696198, 162, 544, 543, 328), (106696198, 162, 114, 128, 328),
])
def test_surveyed_portal_routes_use_adjacent_cells_and_avoid_pit(map_id, start, portal, end, pit):
    corridor = transition_corridor(map_id, start, portal)
    assert corridor[-1] == end and pit not in corridor
    assert all(next_cell in roleplay_neighbours(Grid(), cell)
               for cell, next_cell in zip((start, *corridor), corridor))
    with pytest.raises(ValueError, match="outside the surveyed"):
        transition_corridor(map_id, pit, portal)


def test_surveyed_wabbit_route_rejoins_from_pit_exit_and_keeps_marked_turn():
    red = (162, 177, 191, 206, 220, 248, 276, 275, 274, 288, 316,
           344, 372, 400, 428, 442, 457, 471, 486, 500, 515, 529, 543)
    assert transition_corridor(106696198, 163, 544) == red[1:]
    assert transition_corridor(106696198, 162, 544) == red[1:]
    assert transition_corridor(106696198, 543, 148) == red[-2::-1]
    assert transition_corridor(106694150, 540, 554) == (512, 540)


@pytest.mark.parametrize("lands_ahead", [False, True])
def test_corridor_click_hands_off_to_verified_portal_after_the_last_cell(lands_ahead):
    hub = object.__new__(Hub)
    hub._active_profile_id = "cra1"
    hub.account_manager = SimpleNamespace(active_account_id=0)
    hub._world_routes = SimpleNamespace(exit_cells=lambda _: frozenset({544}))
    initial = {"map_id": 106696198, "flow": {"client_port": 123}, "character": {"entity_id": 7, "cell": 500}}
    live = {**initial, "character": dict(initial["character"])}
    hub._selected_result = lambda: live
    actions = []

    async def click(cell, _reason, *, clear_player, try_visible_insets, inset=(0.0, 0.0)):
        assert not clear_player
        actions.append(cell)
        live["character"]["cell"] = 529 if cell == 515 and lands_ahead else cell

    async def use(element, cell, **kwargs):
        assert kwargs["transition_target"] and kwargs["transition_skill_id"] == 184
        actions.append((element, cell))

    hub.click_cell = click
    hub.use_interactive = use
    asyncio.run(hub._approach_portal_in_corridor(initial, (515, 529, 543), 481125, 544, 184,
                                                 native=True, expected_map=106698246))
    expected_moves = [515, 543] if lands_ahead else [515, 529, 543]
    assert actions == [*expected_moves, (481125, 544)]


def test_corridor_step_retries_once_then_accepts_automatic_arrival(monkeypatch):
    hub = object.__new__(Hub)
    hub._active_profile_id = "cra1"
    hub.account_manager = SimpleNamespace(active_account_id=0)
    hub._world_routes = SimpleNamespace(exit_cells=lambda _: frozenset())
    hub.bus = SimpleNamespace(log=lambda *_: None)
    hub.agent = SimpleNamespace(ctl=SimpleNamespace(capture=lambda: None))
    hub._profile_processes = {}
    initial = {"map_id": 10, "flow": {"client_port": 123}, "character": {"entity_id": 7, "cell": 512}}
    live = {**initial, "character": dict(initial["character"])}
    hub._selected_result = lambda: live
    actions = []
    elapsed = 0.0
    monkeypatch.setattr("dofus_brain.server.time.monotonic", lambda: elapsed)

    async def advance(_):
        nonlocal elapsed
        elapsed += 1

    async def click(cell, _reason, *, clear_player, try_visible_insets, inset=(0.0, 0.0)):
        assert not clear_player
        actions.append(cell)
        if len(actions) == 2:
            live["map_id"] = 20

    monkeypatch.setattr("dofus_brain.server.asyncio.sleep", advance)
    hub.click_cell = click
    asyncio.run(hub._approach_portal_in_corridor(initial, (540,), 12, 554, 184, native=True, expected_map=20))
    assert actions == [540, 540]


@pytest.mark.parametrize(("start", "walk", "first_inset"), [
    (529, (515, 500), (-0.4, -0.4)),
    (428, (400, 372), (-0.65, 0.0)),
])
def test_corridor_reverse_aim_stays_on_path_while_avoiding_click_intercepts(start, walk, first_inset):
    hub = object.__new__(Hub)
    hub._active_profile_id = "cra1"
    hub.account_manager = SimpleNamespace(active_account_id=0)
    hub._world_routes = SimpleNamespace(exit_cells=lambda _: frozenset({148, 544}))
    initial = {"map_id": 106696198, "flow": {"client_port": 123}, "character": {"entity_id": 7, "cell": start}}
    live = {**initial, "character": dict(initial["character"])}
    hub._selected_result = lambda: live
    actions = []

    async def click(cell, _reason, *, clear_player, try_visible_insets, inset=(0.0, 0.0)):
        actions.append((cell, inset))
        live["character"]["cell"] = cell

    async def use(*_args, **_kwargs):
        pass

    hub.click_cell = click
    hub.use_interactive = use
    asyncio.run(hub._approach_portal_in_corridor(initial, walk, 483096, 148, 184,
                                                 native=True, expected_map=106694150))
    assert tuple(cell for cell, _ in actions) == walk
    assert actions[0][1] == pytest.approx(first_inset)
    assert all(abs(dx) + abs(dy) < 1 for _, (dx, dy) in actions)


def test_failed_shared_travel_object_excludes_all_of_its_destinations():
    hub = object.__new__(Hub)
    run = AgentGoalRun(0, "Reach the cemetery", state="running")
    hub._world_routes = SimpleNamespace(outgoing=lambda _: [
        SimpleNamespace(id=472880, cell_id=217, to_map_id=95422464),
        SimpleNamespace(id=472880, cell_id=217, to_map_id=95423492),
        SimpleNamespace(id=17, cell_id=217, to_map_id=99),
    ])
    assert hub._avoid_failed_world_transition(run, "68420616:95422464:217:472880", shared_object=True)
    assert set(run.job_spec["blocked_click_transitions"]) == {
        "68420616:95422464:217:472880", "68420616:95423492:217:472880",
    }


def test_recovery_excludes_wrong_portal_arrival_before_replanning():
    async def exercise():
        hub = object.__new__(Hub)
        hub.loop = asyncio.get_running_loop()
        hub._active_profile_id = "cra1"
        hub.account_manager = SimpleNamespace(active_account_id=0)
        run = AgentGoalRun(0, "Return to Logel", state="waiting_confirmation")
        hub._agent_goals = {0: run}
        hub._client_ui_observations = {}
        hub._client_ui_pixels = {}
        hub._recovery_guard = SimpleNamespace(clear=lambda _: None)
        hub._account_scheduler = SimpleNamespace(request=lambda _: None)
        hub._agent_goal_store = SimpleNamespace(save=lambda _: None)
        hub._world_routes = SimpleNamespace(outgoing=lambda _: ())
        hub.bus = SimpleNamespace(log=lambda *_: None)
        hub.agent_goal_payload = lambda _: {}
        hub.broadcast = lambda *_: None
        hub.action_status_payload = lambda: {"idle": True}
        hub._selected_result = lambda: {"map_id": 106697226, "character": {"entity_id": 5},
                                         "flow": {"client_port": 123}}
        edge = "99747585:116916230:187:481734"
        pending = NativePendingAction("navigate_to_map", {"map_id": 116916230, "click_transition": edge},
                                      {"map_id": 99747585, "character_id": 5, "client_port": 123})
        replanned = asyncio.Event()

        async def advance(_):
            replanned.set()

        hub._advance_agent_goal = advance
        assert hub._schedule_world_input_recovery(0, "cra1", pending)
        await hub._world_recovery_tasks[0]
        await asyncio.wait_for(replanned.wait(), timeout=1)
        assert run.state == "running"
        assert edge in run.job_spec["blocked_click_transitions"]

    asyncio.run(exercise())


def test_farming_recovery_releases_destination_beyond_unconfirmed_corridor():
    async def exercise():
        from types import SimpleNamespace

        hub = object.__new__(Hub)
        hub.loop = asyncio.get_running_loop()
        hub._active_profile_id = "cra1"
        hub.account_manager = SimpleNamespace(active_account_id=0)
        run = AgentGoalRun(0, "Farm small packs", job_kind="farming", state="waiting_confirmation",
                           job_spec={"target_kind": "monster", "regional_target_map": 12})
        hub._agent_goals = {0: run}
        hub._client_ui_observations = {}
        hub._client_ui_pixels = {}
        hub._recovery_guard = SimpleNamespace(clear=lambda _: None)
        hub._account_scheduler = SimpleNamespace(request=lambda _: None)
        hub._agent_goal_store = SimpleNamespace(save=lambda _: None)
        hub._world_routes = SimpleNamespace(outgoing=lambda _: ())
        hub.bus = SimpleNamespace(log=lambda *_: None)
        hub.agent_goal_payload = lambda _: {}
        hub.broadcast = lambda *_: None
        hub.action_status_payload = lambda: {"idle": True}
        hub._selected_result = lambda: {"map_id": 10, "character": {"entity_id": 5},
                                         "flow": {"client_port": 123}}
        hub.agent = SimpleNamespace(ctl=SimpleNamespace(capture=lambda: None))
        hub.world_route_payload = lambda *_: {"found": False}
        edge = "10:11:44:1234"
        pending = NativePendingAction("navigate_to_map", {
            "map_id": 11, "source_map_id": 10, "target_map_id": 12,
            "click_transition": edge, "surveyed_portal_corridor": True,
        }, {"map_id": 10, "character_id": 5, "client_port": 123})
        replanned = asyncio.Event()

        async def screenshot(*args, **kwargs):
            return None

        async def advance(_):
            replanned.set()

        hub._save_failure_screenshot = screenshot
        hub._advance_agent_goal = advance
        assert hub._schedule_world_input_recovery(
            0, "cra1", pending, error="the game did not confirm corridor cell 33 after alternate tile clicks")
        await hub._world_recovery_tasks[0]
        await asyncio.wait_for(replanned.wait(), timeout=1)
        assert run.state == "running"
        assert edge in run.job_spec["blocked_click_transitions"]
        assert "10:11" in run.job_spec["blocked_farm_transitions"]
        assert "regional_target_map" not in run.job_spec

    asyncio.run(exercise())


def test_crypt_passage_replays_the_plate_and_requires_the_destination_map():
    from dofus_brain.world.obstacles import PRESSURE_PASSAGES

    source, target = 82314497, 87032320
    plate, gate = PRESSURE_PASSAGES[source, target]
    hub = object.__new__(Hub)
    run = AgentGoalRun(0, "Reach the crypt", state="waiting_confirmation")
    hub._agent_goals = {0: run}
    hub._active_profile_id = "cra1"
    result = {"map_id": source, "character": {"entity_id": 5, "cell": 537}, "flow": {"client_port": 123},
              "map_events": [{"kind": "map_snapshot", "map_id": source, "offset": 40,
                              "obstacles": [{"cell": gate, "closed": True}]}]}
    hub._selected_result = lambda: result
    clicks = []

    async def click(cell, _reason, *, clear_player):
        clicks.append(cell)
        result["character"]["cell"] = cell
        if cell == plate:
            result["map_events"].append({"kind": "obstacle_update", "offset": 44,
                                        "obstacles": [{"cell": gate, "closed": False}]})

    hub.click_cell = click
    asyncio.run(hub._cross_pressure_gate(run, 0, source, 5, plate, gate))
    assert clicks == [99, 260]

    pending = SimpleNamespace(expected={"pressure_gate_source": source, "pressure_gate_target": target},
                              before={"character_id": 5, "client_port": 123, "map_last_offset": 40})
    for destination in (83103232, target):
        result["map_events"].append({"kind": "map_snapshot", "map_id": destination, "offset": 48})
        state = SimpleNamespace(map_id=destination, character=result["character"])
        assert hub._native_pending_evidence(pending, result, state) == (destination == target)


@pytest.mark.parametrize("requested, clicks", [(212, ["travel menu: Se rendre à Sufokia"]), (200, [])])
def test_travel_menu_matches_graph_skill_and_never_uses_another(requested, clicks, monkeypatch):
    from dofus_brain.perception.npc_menu import MenuOption, NpcMenuReader

    hub = object.__new__(Hub)
    hub._active_profile_id = "cra1"
    hub.account_manager = SimpleNamespace(active_account_id=0)
    item = {"id": 472880, "name": "Sous-marin Steamer", "skills": [212, 200], "skill_actions": [
        {"skill_id": 212, "name": "Se rendre à Sufokia"}, {"skill_id": 200, "name": "Se rendre au temple"},
    ]}
    source = {"map_id": 68420616, "character": {"entity_id": 5}, "flow": {"client_port": 123}, "interactives": [item]}
    hub._selected_result = lambda: source

    async def frame():
        return SimpleNamespace(scale=1)

    async def click(_x, _y, reason):
        actual.append(reason)

    actual = []
    hub.click_point = click
    hub._allowed_ocr_image = lambda _: None
    hub.agent = SimpleNamespace(_capture_frame=frame, perceiver=SimpleNamespace(ocr=None))
    monkeypatch.setattr(NpcMenuReader, "read", lambda *_: [
        MenuOption("Sous-marin Steamer", 700, 230), MenuOption("Se rendre à Sufokia", 700, 248),
    ])
    work = hub._select_transition_skill(item, source, (690, 223), requested)
    if clicks:
        asyncio.run(work)
    else:
        with pytest.raises(ValueError, match="no verified entry"):
            asyncio.run(work)
    assert actual == clicks


def test_obscured_entrance_has_a_retry_only_if_the_graph_route_exists(monkeypatch):
    hub = object.__new__(Hub)
    hub.account_manager = SimpleNamespace(active_account_id=0)
    hub._world_graph_zone = lambda *_: 1
    run = AgentGoalRun(0, "Enter the building", state="running")
    hub._agent_goals = {0: run}
    monkeypatch.setattr("dofus_brain.server.time.time", lambda: 100.0)
    edge = (10, 20, 42, 17)

    def route(source, target, *_zones, excluded=frozenset()):
        if edge in excluded or target != 20:
            raise ValueError(f"no route from {source} to {target}")
        return {"steps": [], "hops": 0}

    hub._world_routes = SimpleNamespace(zones=lambda _: [1], route=route, status=lambda: {})
    assert hub._avoid_click_transition(run, {"click_transition": "10:20:42:17"}, obscured=True)
    assert hub.world_route_payload(20, {"map_id": 10})["retry_at"] == 108.0
    assert "retry_at" not in hub.world_route_payload(30, {"map_id": 10})


@pytest.mark.parametrize("interrupt", [None, "destination", "quest", "steering", "connection"])
def test_validated_goal_destination_is_kept_until_arrival_or_context_change(interrupt):
    hub = object.__new__(Hub)
    hub._active_profile_id = "cra1"
    run = AgentGoalRun(0, "Complete the current quest")
    result = {"map_id": 10, "flow": {"client_port": 34}, "quests": {"active": [{"quest_id": 1, "step_id": 2}]}}
    run.last_action = {"action": "navigate_to_map", "args": {"map_id": 20}}
    run.job_spec["planned_goal_route"] = {"args": run.last_action["args"], "profile": "cra1", "flow": 34,
                                        "quest_state": hub._quest_wait_signature(result), "steering": []}
    sent = []

    def execute(action, args, reason):
        sent.append((action, args["map_id"]))
        return {"sent": True}

    hub.execute_agent_intent = execute
    result["map_id"] = 20 if interrupt == "destination" else 11
    if interrupt == "quest":
        result["quests"]["active"][0]["step_id"] += 1
    elif interrupt == "steering":
        run.guidance.append("Take a different route")
    elif interrupt == "connection":
        result["flow"]["client_port"] += 1
    assert hub._continue_planned_goal_route(run, result) is (interrupt is None)
    if interrupt is None:
        assert sent == [("navigate_to_map", 20)]
        assert run.state == "waiting_confirmation"
    else:
        assert not sent
        assert "planned_goal_route" not in run.job_spec


@pytest.mark.parametrize("next_transition,fast", [("map_key", True), ("transition_interactive", False)])
def test_second_confirmed_quest_hop_keeps_fast_path_without_a_new_timeline_entry(next_transition, fast):
    hub = object.__new__(Hub)
    hub._active_profile_id = "cra1"
    hub._client_ui_observations = {}
    hub._confirmed_farm_arrivals = {}
    run = AgentGoalRun(0, "Complete quest", job_kind="questing", state="waiting_confirmation")
    hub._agent_goals = {0: run}
    world = {"map_id": 11, "flow": {"client_port": 34}, "quests": {"active": [{"quest_id": 1, "step_id": 2}]}}
    hub._remember_goal_route(run, world, {"map_id": 20})
    hub.world_route_payload = lambda target, result: {"execution": {"kind": next_transition}}
    pending = NativePendingAction("navigate_to_map", {"map_key_direction": "right", "map_id": 11, "target_map_id": 20},
                                  {"map_id": 10, "quest_signature": hub._quest_wait_signature(world)})
    hub._note_confirmed_farm_arrival(0, pending, world)
    assert (hub._take_confirmed_farm_arrival(0, run, world) is not None) is fast
    hub._note_confirmed_farm_arrival(0, pending, {**world, "dialog": {"active": True}})
    assert hub._take_confirmed_farm_arrival(0, run, world) is None


def test_dashboard_reuses_quest_plan_between_hops_and_refreshes_on_arrival():
    hub = object.__new__(Hub)
    hub._active_profile_id = "cra1"
    hub.account_manager = SimpleNamespace(active_account_id=0)
    run = AgentGoalRun(0, "Complete quest", job_kind="questing")
    hub._agent_goals = {0: run}
    world = {"map_id": 10, "flow": {"client_port": 34}, "quests": {"active": [{"quest_id": 1, "step_id": 2}]}}
    hub._selected_result = lambda: world
    computed = []
    hub._compute_quest_progress_payload = lambda data: computed.append(data["map_id"]) or {"map_id": data["map_id"]}
    hub.quest_progress_payload()
    hub._remember_goal_route(run, world, {"map_id": 20})
    for map_id in (11, 12, 13):
        world["map_id"] = map_id
        hub.quest_progress_payload()
    assert computed == [10]
    world["quests"]["active"][0]["step_id"] += 1
    hub.quest_progress_payload()
    world["map_id"] = 20
    hub.quest_progress_payload()
    assert computed == [10, 13, 20]


def test_map_key_dispatch_does_not_wait_for_next_map_asset():
    async def scenario():
        hub = object.__new__(Hub)
        calls = []
        release = threading.Event()
        hub._combat_debug = SimpleNamespace(record=lambda *args: None)

        async def key(direction):
            calls.append(direction)

        def load(map_id):
            calls.append(map_id)
            release.wait(timeout=2)

        hub.move_map = key
        hub._map_assets = SimpleNamespace(load=load)
        await hub._move_world_map_key("right", 11)
        assert calls == ["right"]
        assert not hub._next_map_prefetch.done()
        release.set()
        await hub._next_map_prefetch
        assert calls == ["right", 11]

    asyncio.run(scenario())
