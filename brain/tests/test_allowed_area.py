import asyncio
from types import SimpleNamespace

import numpy as np
import pytest

from dofus_brain.perception.allowed_area import contains, mask_image, polygon_points
from dofus_brain.server import Hub


def test_step_aside_excludes_a_walkable_cell_when_click_hits_an_overlay(monkeypatch):
    from dofus_brain import server
    from dofus_brain.world.state import WorldState

    async def scenario():
        hub = object.__new__(Hub)
        hub._active_profile_id = "cra1"
        hub.account_manager = SimpleNamespace(active_account_id=0)
        hub._world_routes = SimpleNamespace(exit_cells=lambda _: frozenset())
        hub.bus = SimpleNamespace(log=lambda *_: None)
        live = {"map_id": 10, "character": {"entity_id": 42, "cell": 190},
                "flow": {"client_port": 4321}}
        hub._selected_result = lambda: live
        clicks = []

        async def click_cell(cell, reason, *, clear_player):
            clicks.append(cell)
            if cell == 204:
                live["character"]["cell"] = cell

        hub.click_cell = click_cell
        monkeypatch.setattr(server, "uncover_cell_step", lambda *_, excluded, **__: 204 if 176 in excluded else 176)
        monkeypatch.setattr(server, "player_obscures_cell", lambda state, *_, **__: state.character["cell"] == 190)
        timer = iter((0, 7, 7))
        monkeypatch.setattr(server, "time", SimpleNamespace(monotonic=lambda: next(timer)))
        await hub._step_aside_for_map_click(190, WorldState.from_scan(live), live, "talk to NPC")
        assert clicks == [176, 204]

    asyncio.run(scenario())


def test_harvest_filter_skips_disagreement_and_loads_fallback_off_event_loop():
    import threading
    async def scenario():
        hub = object.__new__(Hub)
        async def region():
            return (100, 100, [(0, 0), (1, 0), (1, 1), (0, 1)])
        hub._allowed_click_region = region
        hub.agent = SimpleNamespace(perceiver=SimpleNamespace(grid_for=lambda *_: SimpleNamespace(center=lambda _: (50, 50))))
        event_thread = threading.get_ident()
        fallback_threads = []
        def visual(_map, _element, _grid):
            fallback_threads.append(threading.get_ident())
            return (50, 50)
        hub._map_assets = SimpleNamespace(interactive_ref=lambda _m, e: {"cell": 99 if e == 1 else 2},
            interactive_mesh_target=lambda *_: None, interactive_visual_center=visual)
        candidates = [{"element_id": 1, "cell": 1}, {"element_id": 2, "cell": 2}]
        assert await hub._filter_allowed_harvest_nodes(42, candidates) == [candidates[1]]
        assert fallback_threads and fallback_threads[0] != event_thread
    asyncio.run(scenario())


def test_harvest_filter_skips_resources_hidden_by_player():
    from dofus_brain.world.state import WorldState
    async def scenario():
        hub = object.__new__(Hub)
        async def region(): return (1000, 1000, [(0, 0), (1, 0), (1, 1), (0, 1)])
        hub._allowed_click_region = region
        hub.agent = SimpleNamespace(perceiver=SimpleNamespace(grid_for=lambda *_: SimpleNamespace(center=lambda _: (500, 500))))
        hub._map_assets = SimpleNamespace(interactive_ref=lambda *_: None,
            interactive_mesh_target=lambda *_: None, interactive_visual_center=lambda *_: None)
        state = WorldState.empty(); state.character = {"cell": 186}
        candidates = [{"element_id": 1, "cell": 173}, {"element_id": 2, "cell": 42}]
        assert await hub._filter_allowed_harvest_nodes(42, candidates, state) == [candidates[1]]
    asyncio.run(scenario())


def test_harvest_filter_checks_player_occlusion_without_polygon():
    from dofus_brain.world.state import WorldState
    async def scenario():
        hub = object.__new__(Hub)
        async def region(): return None
        hub._allowed_click_region = region
        state = WorldState.empty(); state.character = {"cell": 186}
        candidates = [{"element_id": 1, "cell": 173}, {"element_id": 2, "cell": 42}]
        assert await hub._filter_allowed_harvest_nodes(42, candidates, state) == [candidates[1]]
    asyncio.run(scenario())


def test_concave_polygon_masks_excluded_quest_tracker():
    points = polygon_points([[0, 0], [1, 0], [1, 1], [.3, 1], [.3, .4], [0, .4]])
    assert points is not None
    assert contains(points, .8, .8)
    assert not contains(points, .1, .8)
    assert contains(points, .3, .5)
    image = np.full((100, 100, 3), 255, dtype=np.uint8)
    masked = mask_image(image, points)
    assert masked[80, 10].sum() == 0
    assert masked[80, 80].sum() == 765
    assert image[80, 10].sum() == 765


def test_saved_ocr_polygon_survives_capture_scale_change():
    hub = object.__new__(Hub)
    hub._dialog_ocr_areas = {"200x100@2.00": [[.3, 0], [1, 0], [1, 1], [.3, 1]]}
    frame = SimpleNamespace(image=np.full((50, 100, 3), 255, dtype=np.uint8), scale=1)
    masked = hub._allowed_ocr_image(frame)
    assert masked[25, 10].sum() == 0
    assert masked[25, 80].sum() == 765


def test_clicks_reject_outside_and_wrong_window_size():
    async def scenario():
        hub = object.__new__(Hub)
        hub._dialog_ocr_areas = {"2000x1000@2.00": [[.3, 0], [1, 0], [1, 1], [.3, 1]]}
        hub._active_profile_id = None
        hub._profile_processes = {}
        window = SimpleNamespace(content=SimpleNamespace(w=1000, h=500))
        hub.agent = SimpleNamespace(ctl=SimpleNamespace(find_window=lambda: window))
        await hub._validate_allowed_click(500, 250)
        with pytest.raises(ValueError, match="outside"):
            await hub._validate_allowed_click(100, 250)
        window.content.w = 800
        with pytest.raises(ValueError, match="window size"):
            await hub._validate_allowed_click(500, 250)
    asyncio.run(scenario())


def test_rejects_invalid_polygons():
    assert polygon_points([[0, 0], [1, 1]]) is None
    assert polygon_points([[0, 0], [1, 1], [2, 0]]) is None
    assert polygon_points([[0, 0], [.5, .5], [1, 1]]) is None


def test_farming_skips_outside_pack_before_ranking():
    async def scenario():
        hub = object.__new__(Hub)
        hub._selected_result = lambda: {"map_id": 10}
        async def region():
            return 1000, 500, polygon_points([[.3, 0], [1, 0], [1, 1], [.3, 1]])
        hub._allowed_click_region = region
        grid = SimpleNamespace(center=lambda cell: (100, 200) if cell == 1 else (600, 200))
        hub.agent = SimpleNamespace(perceiver=SimpleNamespace(grid_for=lambda width, height: grid))
        packs = [{"entity_id": -1, "cell": 1, "members": 6}, {"entity_id": -2, "cell": 2, "members": 3}]
        allowed, skipped = await hub._filter_allowed_monster_packs(packs)
        assert [p["entity_id"] for p in allowed] == [-2]
        assert skipped == 1
        chosen, reason = hub._choose_hunt_pack({"target_kind": "monster", "map_memory": {}},
                                                {"map_id": 10, "character": {"level": 20}}, allowed)
        assert reason is None and chosen["entity_id"] == -2
    asyncio.run(scenario())


def test_polygon_only_restricts_map_clicks_not_interface_buttons():
    async def scenario():
        hub = object.__new__(Hub)
        checked = []
        async def guard(x, y):
            checked.append((x, y))
            raise ValueError("outside")
        hub._validate_allowed_click = guard
        hub._active_profile_id = None
        hub._profile_processes = {}
        # UI click is permitted even before any profile-specific executor exists.
        assert not await hub._execute_profile_action({"kind": "click", "x": 5, "y": 5, "reason": "semi-auto fight: Prêt"})
        assert checked == []
        with pytest.raises(ValueError, match="outside"):
            await hub._execute_profile_action({"kind": "click", "x": 5, "y": 5, "cell": 22, "reason": "attack"})
        assert checked == [(5, 5)]
    asyncio.run(scenario())


def test_map_transition_uses_faster_profile_input():
    import asyncio
    from types import SimpleNamespace
    from dofus_brain.server import Hub
    async def scenario():
        hub = object.__new__(Hub)
        hub._active_profile_id = 'cra1'
        hub._profile_processes = {'cra1': SimpleNamespace(pid=123)}
        hub._profile_input_lock = asyncio.Lock()
        calls = []
        controller = SimpleNamespace(execute_for_pid=lambda *a: calls.append('normal'),
                                     execute_combat_for_pid=lambda *a: calls.append('fast'))
        hub.agent = SimpleNamespace(ctl=controller)
        hub._combat_debug = SimpleNamespace(record=lambda *args: None)
        hub.bus = SimpleNamespace(log=lambda *args, **kwargs: None)
        assert await hub._execute_profile_action({'kind': 'key', 'key': 'o', 'reason': 'change map north'})
        assert calls == ['fast']
    asyncio.run(scenario())
