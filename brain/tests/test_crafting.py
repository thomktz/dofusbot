import asyncio

import pytest

from dofus_brain.ocr.backends import OcrLine
from dofus_brain.perception.crafting import (locate_recipe_search, locate_workshop_control,
    locate_single_filtered_recipe, workshop_level_notification_visible, selected_workshop_recipe_is_visible)
from dofus_brain.server import Hub, NativePendingAction
from dofus_brain.world.goal_runner import AgentGoalRun
from dofus_brain.world.state import WorldState


def test_recipe_ocr_ignores_quest_tracker_and_ambiguous_labels():
    lines = [OcrLine("Recettes", (600, 400, 700, 430)), OcrLine("Artisan", (1100, 400, 1200, 430)),
             OcrLine("Pain d'Incarnam", (40, 450, 200, 470)),
             OcrLine("Pain d’Incarnam", (480, 900, 620, 920)),
             OcrLine("FUSIONNER", (1100, 700, 1200, 720))]
    assert locate_workshop_control(lines, "Pain d'Incarnam", recipe=True) == (550, 910)
    assert locate_workshop_control(lines, "Fusionner") == (1150, 710)
    assert locate_workshop_control(lines + [OcrLine("Fusionner", (40, 40, 100, 60))], "Fusionner") is None


def test_recipe_search_uses_recipes_field_and_excludes_its_text_from_results():
    lines = [OcrLine("Recettes", (630, 482, 747, 503)), OcrLine("Artisan", (1129, 479, 1230, 503)),
             OcrLine("Q Recherche", (1468, 532, 1579, 553)),
             OcrLine("G Rechercher..", (422, 539, 550, 560))]
    assert locate_recipe_search(lines) == (486, 549.5)
    filtered = lines[:3] + [OcrLine("Potion de Mini Soin", (420, 539, 650, 560)),
                            OcrLine("Potion de Mini Soin", (505, 685, 700, 710))]
    assert locate_recipe_search(filtered, "Potion de Mini Soin") == (535, 549.5)
    assert locate_workshop_control(filtered, "Potion de Mini Soin", recipe=True) is None
    assert locate_workshop_control(filtered, "Potion de Mini Soin", recipe=True, recipe_below_y=566) == (602.5, 697.5)


def test_recipe_search_finds_previous_recipe_in_filled_field():
    lines = [OcrLine("Recettes", (556, 424, 714, 457)), OcrLine("Artisan", (1112, 424, 1251, 458)),
             OcrLine("Q Recherche", (1501, 485, 1636, 506)), OcrLine("a Cape S'loque", (378, 492, 530, 513))]
    assert locate_recipe_search(lines, "Le Floude") == (454, 502.5)
    assert locate_recipe_search(lines + [OcrLine("other", (500, 490, 600, 514))], "Le Floude") is None


def test_obscured_single_filtered_recipe_uses_visible_suffix():
    lines = [OcrLine("Recettes", (556, 425, 714, 457)), OcrLine("Artisan", (1112, 424, 1251, 458)),
             OcrLine("Votre metier [Forgeron] passe niveou 2.", (107, 643, 513, 664)),
             OcrLine("a Crypte de Kardorim", (526, 660, 754, 684)), OcrLine("1 Recette", (847, 1437, 942, 1459))]
    assert workshop_level_notification_visible(lines)
    assert locate_single_filtered_recipe(lines, "Clef de la Crypte de Kardorim") == (708.4, 672)
    assert locate_single_filtered_recipe(lines[:-1], "Clef de la Crypte de Kardorim") is None
    assert locate_single_filtered_recipe(lines, "Unrelated recipe") is None


def test_crafting_verifies_product_in_artisan_panel_not_search_or_results():
    lines = [OcrLine("Recettes", (400, 100, 500, 120)), OcrLine("Artisan", (900, 100, 1000, 120)),
             OcrLine("Inventaire", (1400, 100, 1500, 120)), OcrLine("Le S'Mesme", (400, 300, 550, 320)),
             OcrLine("Le S'Mesme", (900, 500, 1050, 520))]
    assert selected_workshop_recipe_is_visible(lines, "Le S'Mesme")
    assert not selected_workshop_recipe_is_visible(lines[:-1], "Le S'Mesme")
    assert not selected_workshop_recipe_is_visible(lines, "Le Plussain")
    assert not selected_workshop_recipe_is_visible(lines + [lines[-1]], "Le S'Mesme")


def test_crafting_verifies_a_wrapped_product_label_in_the_artisan_panel():
    lines = [OcrLine("Recettes", (559, 424, 714, 454)), OcrLine("Artisan", (1112, 424, 1250, 457)),
             OcrLine("Inventaire", (1610, 424, 1780, 457)),
             OcrLine("Vermifuge de Nibé Lulle", (439, 660, 694, 684)),
             OcrLine("Vermifuge de Nibé", (1106, 757, 1337, 788)), OcrLine("Lulle", (1102, 790, 1170, 815))]
    assert selected_workshop_recipe_is_visible(lines, "Vermifuge de Nibé Lulle")
    assert not selected_workshop_recipe_is_visible(lines[:-1], "Vermifuge de Nibé Lulle")
    assert not selected_workshop_recipe_is_visible([*lines[:-1], OcrLine("Lulle", (1250, 790, 1318, 815))],
                                                   "Vermifuge de Nibé Lulle")


def test_crafting_does_not_fuse_when_selected_product_does_not_match(tmp_path):
    from types import SimpleNamespace
    import numpy as np

    async def run():
        hub = object.__new__(Hub)
        hub._require_live_native_ui = lambda: None
        hub._active_profile_id = "cra"
        hub.account_manager = SimpleNamespace(active_account_id=0)
        hub._profile_processes = {"cra": SimpleNamespace(pid=1)}
        frame = SimpleNamespace(image=np.zeros((800, 1600, 3), dtype=np.uint8), scale=1)
        lines = [OcrLine("Recettes", (400, 100, 500, 120)), OcrLine("Artisan", (900, 100, 1000, 120)),
                 OcrLine("Inventaire", (1400, 100, 1500, 120)), OcrLine("Wrong product", (900, 500, 1050, 520)),
                 OcrLine("Fusionner", (900, 600, 1000, 620))]
        hub.agent = SimpleNamespace(ctl=SimpleNamespace(capture_for_pid=lambda pid: frame),
                                    perceiver=SimpleNamespace(ocr=SimpleNamespace(recognize=lambda image: lines)))
        hub._allowed_ocr_image = lambda current: current.image
        hub._agent_goals = {0: SimpleNamespace(state="waiting_confirmation")}
        hub._selected_result = lambda: {"craft": {"skill_id": 12}}
        hub._debug_dump_dir = tmp_path
        hub.bus = SimpleNamespace(log=lambda *args: None)
        clicks = []
        async def click(*args): clicks.append(args)
        hub.click_point = click
        with pytest.raises(ValueError, match="no craft was sent"):
            await hub._click_workshop_text("Fusionner", recipe=False, account_id=0, skill_id=12,
                                           selected_recipe="Le S'Mesme")
        assert not clicks
    asyncio.run(run())


def test_recipe_tolerates_ocr_punctuation_and_small_errors_but_not_ambiguity():
    headings = [OcrLine("Recettes", (630, 482, 747, 503)), OcrLine("Artisan", (1129, 479, 1230, 503))]
    potion = OcrLine("Potion de Mini Soin.", (505, 685, 700, 710))
    assert locate_workshop_control(headings + [potion], "Potion de Mini Soin", recipe=True) == (602.5, 697.5)
    typo = OcrLine("Potion de Minl Soin", (505, 685, 700, 710))
    assert locate_workshop_control(headings + [typo], "Potion de Mini Soin", recipe=True) == (602.5, 697.5)
    other = OcrLine("Potion de Mini Soir", (505, 740, 700, 765))
    assert locate_workshop_control(headings + [typo, other], "Potion de Mini Soin", recipe=True) is None


def test_workshop_search_handles_clipped_placeholder_and_missing_headings():
    # Positions and the clipped placeholder are from the user's masked
    # 2026-11-27 failure screenshot. The two search labels align vertically.
    initial = [OcrLine("techercher...", (376, 494, 494, 510)),
               OcrLine("Recherche", (1534, 488, 1634, 504)),
               OcrLine("BIJOUTIER", (1102, 522, 1212, 536))]
    assert locate_recipe_search(initial) == (435, 502)
    headings = [OcrLine("Recettes", (560, 426, 710, 453)), OcrLine("Artisan", (1100, 426, 1260, 453))]
    assert locate_recipe_search(initial + headings) == (435, 502)
    filtered = [OcrLine("Le S'Mesme", (376, 494, 520, 510)),
                OcrLine("Recherche", (1534, 488, 1634, 504)),
                OcrLine("Le S'Mesme", (455, 668, 600, 692))]
    assert locate_recipe_search(filtered, "Le S'Mesme") == (448, 502)
    assert locate_workshop_control(filtered, "Le S'Mesme", recipe=True, recipe_below_y=518) == (527.5, 680)
    assert locate_recipe_search(initial[:1]) is None
    assert locate_workshop_control(filtered + [OcrLine("Le S'Mesme", (455, 710, 600, 734))],
                                   "Le S'Mesme", recipe=True, recipe_below_y=518) is None


def test_missing_recipe_is_searched_then_selected_with_no_fuse():
    from types import SimpleNamespace
    import numpy as np
    async def run():
        hub = object.__new__(Hub)
        hub._require_live_native_ui = lambda: None
        hub._active_profile_id = "cra"
        hub.account_manager = SimpleNamespace(active_account_id=0)
        hub._profile_processes = {"cra": SimpleNamespace(pid=1)}
        frame = SimpleNamespace(image=np.zeros((1000, 1600, 3), dtype=np.uint8), scale=2)
        initial = [OcrLine("Recettes", (630, 482, 747, 503)), OcrLine("Artisan", (1129, 479, 1230, 503)),
                   OcrLine("G Rechercher..", (422, 539, 550, 560))]
        filtered = initial[:2] + [OcrLine("Potion de Mini Soin", (420, 539, 650, 560)),
                                  OcrLine("Potion de Mini Soin", (505, 685, 700, 710))]
        reads = iter([initial, filtered])
        hub.agent = SimpleNamespace(ctl=SimpleNamespace(capture_for_pid=lambda pid: frame),
                                    perceiver=SimpleNamespace(ocr=SimpleNamespace(recognize=lambda image: next(reads))))
        hub._allowed_ocr_image = lambda frame: frame.image
        hub._agent_goals = {0: SimpleNamespace(state="waiting_confirmation")}
        hub._selected_result = lambda: {"craft": {"skill_id": 23}}
        actions = []
        async def click(x, y, reason): actions.append(("click", x, y, reason))
        async def execute(action): actions.append((action["kind"], action)); return True
        hub.click_point, hub._execute_profile_action = click, execute
        await hub._click_workshop_text("Potion de Mini Soin", recipe=True, account_id=0, skill_id=23)
        assert [action[0] for action in actions] == ["click", "key", "type", "click"]
        assert actions[2][1]["text"] == "Potion de Mini Soin"
        assert actions[-1][1:3] == (301.25, 348.75)
    asyncio.run(run())


def test_recipe_waits_for_level_notification_then_verifies_label(monkeypatch):
    from types import SimpleNamespace
    import numpy as np

    async def no_sleep(_):
        pass

    monkeypatch.setattr(asyncio, "sleep", no_sleep)

    async def run():
        hub = object.__new__(Hub)
        hub._require_live_native_ui = lambda: None
        hub._active_profile_id = "cra"
        hub.account_manager = SimpleNamespace(active_account_id=0)
        hub._profile_processes = {"cra": SimpleNamespace(pid=1)}
        frame = SimpleNamespace(image=np.zeros((1000, 1600, 3), dtype=np.uint8), scale=2)
        headings = [OcrLine("Recettes", (630, 482, 747, 503)), OcrLine("Artisan", (1129, 479, 1230, 503))]
        initial = headings + [OcrLine("Rechercher", (422, 539, 550, 560))]
        notification = OcrLine("Votre métier [Cordonnier] passe niveau 2.", (50, 650, 700, 680))
        obscured = headings + [notification]
        revealed = headings + [OcrLine("La Cape S'loque", (505, 685, 700, 710))]
        reads = iter([initial] + [obscured] * 6 + [revealed])
        hub.agent = SimpleNamespace(ctl=SimpleNamespace(capture_for_pid=lambda pid: frame),
                                    perceiver=SimpleNamespace(ocr=SimpleNamespace(recognize=lambda image: next(reads))))
        hub._allowed_ocr_image = lambda current: current.image
        hub._agent_goals = {0: SimpleNamespace(state="waiting_confirmation")}
        hub._selected_result = lambda: {"craft": {"skill_id": 23}}
        actions = []
        async def click(x, y, reason): actions.append((x, y, reason))
        async def execute(action): return True
        hub.click_point, hub._execute_profile_action = click, execute
        await hub._click_workshop_text("La Cape S'loque", recipe=True, account_id=0, skill_id=23)
        assert len(actions) == 2
        assert actions[-1][:2] == (301.25, 348.75)
    asyncio.run(run())


def test_clipped_workshop_search_runs_full_selection_without_headings():
    from types import SimpleNamespace
    import numpy as np
    async def run():
        hub = object.__new__(Hub)
        hub._require_live_native_ui = lambda: None
        hub._active_profile_id = "cra"
        hub.account_manager = SimpleNamespace(active_account_id=0)
        hub._profile_processes = {"cra": SimpleNamespace(pid=1)}
        frame = SimpleNamespace(image=np.zeros((1000, 1800, 3), dtype=np.uint8), scale=2)
        initial = [OcrLine("techercher...", (376, 494, 494, 510)), OcrLine("Recherche", (1534, 488, 1634, 504))]
        filtered = [OcrLine("Le S'Mesme", (376, 494, 520, 510)), OcrLine("Recherche", (1534, 488, 1634, 504)),
                    OcrLine("Le S'Mesme", (455, 668, 600, 692))]
        reads = iter([initial, filtered])
        hub.agent = SimpleNamespace(ctl=SimpleNamespace(capture_for_pid=lambda pid: frame),
                                    perceiver=SimpleNamespace(ocr=SimpleNamespace(recognize=lambda image: next(reads))))
        hub._allowed_ocr_image = lambda current: current.image
        hub._agent_goals = {0: SimpleNamespace(state="waiting_confirmation")}
        hub._selected_result = lambda: {"craft": {"skill_id": 12}}
        actions = []
        async def click(x, y, reason): actions.append(("click", x, y))
        async def execute(action): actions.append((action["kind"], action)); return True
        hub.click_point, hub._execute_profile_action = click, execute
        await hub._click_workshop_text("Le S'Mesme", recipe=True, account_id=0, skill_id=12)
        assert [item[0] for item in actions] == ["click", "key", "type", "click"]
        assert actions[0][1:] == (217.5, 251)
        assert actions[-1][1:] == (263.75, 340)
    asyncio.run(run())


def test_recorded_workshop_ingredients_packet():
    from dofus_brain.network_scan import _craft_state
    from test_fight_snapshot import _event, _scalar

    # kch body in the user's recording: four wheat (GID 289).
    packet = bytes.fromhex("15000000001a0d0a09180420a1022894fc19203f")
    state = _craft_state(_event("jyz", _scalar(1, 27)) + _event("kch", packet))
    assert state["ingredients"] == [{"gid": 289, "quantity": 4}]


def test_recorded_recipe_ingredient_updates_are_combined():
    from dofus_brain.network_scan import _craft_state
    from test_fight_snapshot import _event, _scalar

    first = bytes.fromhex("15000000001a0d0a09180220f60d28a2bc2c203f")
    second = bytes.fromhex("15000000001a0e0a0a18022080810128c7d51e203f")
    state = _craft_state(_event("jyz", _scalar(1, 12)) + _event("kch", first) + _event("kch", second))
    assert state["ingredients"] == [{"gid": 1782, "quantity": 2}, {"gid": 16512, "quantity": 2}]


def test_workshop_ack_requires_new_matching_ingredients_and_new_result():
    state = WorldState.empty()
    state.craft = {"ingredients_offset": 11, "ingredients": [{"gid": 289, "quantity": 4}]}
    before = {"dialog": None, "craft_ingredients_offset": 11, "craft_result_offset": -1}
    pending = NativePendingAction("craft_select_recipe", {"craft": "ingredients", "ingredients": [{"gid": 289, "quantity": 4}]}, before)
    assert not Hub._native_pending_transition(pending, {}, state)
    state.craft["ingredients_offset"] = 12
    assert Hub._native_pending_transition(pending, {}, state)
    pending = NativePendingAction("craft_fuse", {"craft": "result"}, before)
    assert not Hub._native_pending_transition(pending, {}, state)
    state.craft["last_result"] = {"offset": 20, "result_code": 2, "item_id": 468}
    assert Hub._native_pending_transition(pending, {}, state)


def test_workshop_destination_prefers_confirmed_then_shorter_route():
    from types import SimpleNamespace
    hub = object.__new__(Hub)
    hub._map_observation_store = SimpleNamespace(skill_sources=lambda _, limit=None: [
        {"map_id": 2, "confirmed_stations": 0}, {"map_id": 3, "confirmed_stations": 1},
        {"map_id": 4, "confirmed_stations": 1}])
    hub.world_route_payload = lambda target, result: {"found": True, "execution": {"ready": True},
                                                       "hops": {2: 1, 3: 5, 4: 3}[target]}
    assert hub._find_workshop_destination(27, {"map_id": 1}) == (0, 4, None)


def test_astra_workshop_reference_is_only_routed_within_same_subarea():
    from types import SimpleNamespace
    hub = object.__new__(Hub)
    hub._map_observation_store = SimpleNamespace(skill_sources=lambda _, limit=None: [])
    hub._map_assets = SimpleNamespace(position=lambda target: {"sub_area_id": 95 if target == 192939008 else 973})
    hub.world_route_payload = lambda target, result: {"found": True, "execution": {"ready": True}, "hops": 2}
    assert hub._find_workshop_destination(27, {"map_id": 1, "map_position": {"sub_area_id": 95}}) == (2, 192939008, None)
    assert hub._find_workshop_destination(27, {"map_id": 1, "map_position": {"sub_area_id": 95}}, {192939008}) is None
    assert hub._find_workshop_destination(27, {"map_id": 1, "map_position": {"sub_area_id": 777}}) is None


def test_workshop_destination_checks_past_first_page_for_reachable_station():
    from types import SimpleNamespace
    hub = object.__new__(Hub)
    stations = [{"map_id": index, "confirmed_stations": 1} for index in range(2, 17)]
    hub._map_observation_store = SimpleNamespace(skill_sources=lambda _, limit=None: stations if limit is None else stations[:limit])
    hub.world_route_payload = lambda target, result: {"found": target == 16, "execution": {"ready": True}, "hops": 2}
    assert hub._find_workshop_destination(27, {"map_id": 1}) == (0, 16, None)


def test_workshop_route_targets_the_station_zone_on_split_map():
    from types import SimpleNamespace
    hub = object.__new__(Hub)
    hub._map_observation_store = SimpleNamespace(skill_sources=lambda _, limit=None: [
        {"map_id": 2, "confirmed_stations": 1, "station_cells": [88], "confirmed_cells": [88]}])
    hub._map_assets = SimpleNamespace(position=lambda _: {}, linked_zone=lambda mid, cell: 2 if cell == 88 else None)
    hub._world_routes = SimpleNamespace(zones=lambda _: {1, 2})
    calls = []
    def route(target, result, target_zone_id=None):
        calls.append((target, target_zone_id))
        return {"found": True, "execution": {"ready": True}, "hops": 3}
    hub.world_route_payload = route
    assert hub._find_workshop_destination(27, {"map_id": 1}) == (0, 2, 2)
    assert calls == [(2, 2)]
    hub._map_observation_store.skill_sources = lambda _, limit=None: [{"map_id": 2, "confirmed_stations": 1}]
    assert hub._find_workshop_destination(27, {"map_id": 1}) is None


def test_workshop_zone_confidence_belongs_to_the_station_not_just_its_map():
    from types import SimpleNamespace
    hub = object.__new__(Hub)
    hub._map_observation_store = SimpleNamespace(skill_sources=lambda _, limit=None: [
        {"map_id": 2, "confirmed_stations": 1, "station_cells": [10, 20], "confirmed_cells": [20]}])
    hub._map_assets = SimpleNamespace(position=lambda _: {}, linked_zone=lambda _, cell: cell // 10)
    hub._world_routes = SimpleNamespace(zones=lambda _: {1, 2})
    hub.world_route_payload = lambda target, result, target_zone_id=None: {
        "found": True, "execution": {"ready": True}, "hops": 1 if target_zone_id == 1 else 3}
    assert hub._find_workshop_destination(27, {"map_id": 1}) == (0, 2, 2)


def test_same_map_workshop_prefers_own_side_or_routes_around_barrier():
    from types import SimpleNamespace
    hub = object.__new__(Hub)
    hub._world_routes = SimpleNamespace(zones=lambda _: {1, 2})
    hub._map_assets = SimpleNamespace(linked_zone=lambda _, cell: 1 if cell < 100 else 2)
    hub.world_route_payload = lambda target, result, target_zone_id=None: {
        "found": True, "execution": {"ready": True}, "hops": 3}
    def station(element, cell):
        return SimpleNamespace(id=element, cell=cell, available=True,
                               details={"skill_instances": [{"skill_id": 27, "skill_instance_uid": 1}]})
    state = SimpleNamespace(interactives={1: station(1, 200), 2: station(2, 80)})
    snapshot = {"map_id": 10, "character": {"cell": 50}}
    assert hub._workshop_on_current_map(state, snapshot, 27) == (2, None)
    state.interactives.pop(2)
    assert hub._workshop_on_current_map(state, snapshot, 27) == (None, 2)
    hub.world_route_payload = lambda *args, **kwargs: {"found": False}
    assert hub._workshop_on_current_map(state, snapshot, 27) == (None, -1)
    hub._world_routes = SimpleNamespace(zones=lambda _: {1})
    hub._map_assets = SimpleNamespace(linked_zone=lambda _, cell: 0 if cell == 200 else 1)
    assert hub._workshop_on_current_map(state, snapshot, 27) == (1, None)


def test_same_zone_workshop_uses_local_terrain_to_avoid_blocked_approach():
    from types import SimpleNamespace
    from dofus_brain.game.grid import Grid
    hub = object.__new__(Hub)
    hub._world_routes = SimpleNamespace(zones=lambda _: {1, 2})
    hub._map_assets = SimpleNamespace(linked_zone=lambda *_: 1)
    grid = Grid(); start = 100; u, v = grid.uv(start)
    distant = grid.from_uv(u + 4, v)
    station = SimpleNamespace(id=1, cell=distant, available=True,
                              details={"skill_instances": [{"skill_id": 27, "skill_instance_uid": 9}]})
    state = SimpleNamespace(interactives={1: station})
    snapshot = {"map_id": 10, "character": {"cell": start},
                "terrain": {"map_id": 10, "walkable_cells": [start]}}
    assert hub._workshop_on_current_map(state, snapshot, 27) == (None, -1)
    hub._world_routes = SimpleNamespace(zones=lambda _: {1})
    assert hub._workshop_on_current_map(state, snapshot, 27) == (None, -1)


def test_workshop_navigation_intent_passes_zone_to_executor():
    from types import SimpleNamespace
    hub = object.__new__(Hub)
    hub.account_manager = SimpleNamespace(active_account_id=0)
    hub._agent_goals = {}
    hub._selected_result = lambda: {"map_id": 10, "character": {"cell": 50}}
    hub.action_status_payload = lambda: {"idle": True, "pending": {}}
    hub._execution = lambda: SimpleNamespace(trace=SimpleNamespace(record=lambda *args: None))
    calls = []
    hub.start_world_navigation = lambda map_id, zone=None: calls.append((map_id, zone)) or {"sent": True}
    assert hub.execute_agent_intent("navigate_to_map", {"map_id": 10, "target_zone_id": 2})["sent"]
    assert calls == [(10, 2)]


def test_quest_crafting_sequence_waits_for_confirmations():
    hub = object.__new__(Hub)
    hub.loop = None
    hub.quest_plan_payload = lambda: {"active_quest_plans": [{"objectives": [{
        "objective_id": 9863, "map_id": 42, "craft": {"skill_id": 27, "result_id": 468,
        "name": "Pain d'Incarnam", "quantity": 1, "inventory_observed": True,
        "ingredients": [{"gid": 289, "quantity": 4, "missing": 0}]}}]}]}
    queued = []
    def queue(action, coro, confirmation, expected):
        coro.close()
        queued.append((action, expected))
    hub._queue_native_ui_action = queue
    run = AgentGoalRun(0, "quest", job_kind="questing")
    state = WorldState.empty(); state.map_id = 42; state.craft = {"skill_id": 27}
    asyncio.run(hub._advance_quest_craft(run, state))
    assert queued[-1][0] == "craft_select_recipe"
    state.craft.update({"ingredients_offset": 10, "ingredients": [{"gid": 289, "quantity": 4}]})
    asyncio.run(hub._advance_quest_craft(run, state))
    assert queued[-1][0] == "craft_fuse"
    state.craft["last_result"] = {"offset": 20, "result_code": 2, "item_id": 468}
    asyncio.run(hub._advance_quest_craft(run, state))
    assert queued[-1][0] == "craft_close"
    state.craft = None
    asyncio.run(hub._advance_quest_craft(run, state))
    assert "craft_job" not in run.job_spec and run.state == "running"


def test_complete_recipe_counter_closes_workshop_without_crafting_again():
    from types import SimpleNamespace
    hub = object.__new__(Hub)
    hub.loop = None
    hub._agent_goal_store = SimpleNamespace(save=lambda _: None)
    hub.quest_plan_payload = lambda: {"active_quest_plans": [{"quest_id": 1, "step_id": 2, "objectives": [{
        "objective_id": 3, "protocol_observed": True, "map_id": 42, "completion": {"current": 1, "max": 1},
        "craft": {"skill_id": 27, "name": "Bread", "quantity": 0}}]}]}
    queued = []
    def queue(action, coro, confirmation, expected):
        coro.close()
        queued.append((action, expected))
    hub._queue_native_ui_action = queue
    run = AgentGoalRun(0, "quest", job_kind="questing")
    state = WorldState.empty(); state.map_id = 42; state.craft = {"skill_id": 27}
    asyncio.run(hub._advance_quest_craft(run, state))
    assert queued == [("craft_close", {"craft": "closed"})]
    assert run.job_spec["craft_job"]["stage"] == "closing"
    state.craft = None
    asyncio.run(hub._advance_quest_craft(run, state))
    assert run.job_spec["craft_awaiting_objective"]["objective_id"] == 3


def test_multiple_completed_craft_counters_still_close_workshop():
    from types import SimpleNamespace
    hub = object.__new__(Hub)
    hub.loop = None
    hub._agent_goal_store = SimpleNamespace(save=lambda _: None)
    def objective(ident):
        return {"objective_id": ident, "protocol_observed": True, "map_id": 42,
                "completion": {"current": 1, "max": 1}, "craft": {"skill_id": 27, "name": str(ident), "quantity": 0}}
    hub.quest_plan_payload = lambda: {"active_quest_plans": [{"quest_id": 1, "step_id": 2,
                                                               "objectives": [objective(3), objective(4)]}]}
    queued = []
    def queue(action, coro, confirmation, expected):
        coro.close()
        queued.append(action)
    hub._queue_native_ui_action = queue
    run = AgentGoalRun(0, "quest", job_kind="questing")
    state = WorldState.empty(); state.map_id = 42; state.craft = {"skill_id": 27}
    asyncio.run(hub._advance_quest_craft(run, state))
    assert queued == ["craft_close"] and run.job_spec["craft_job"]["objective_id"] == 3


@pytest.mark.parametrize("recipe_map", [0, 42])
def test_workshop_with_two_ready_quest_recipes_selects_first_for_confirmed_execution(recipe_map):
    hub = object.__new__(Hub)
    hub.loop = None
    def objective(ident, result, name):
        return {"objective_id": ident, "map_id": recipe_map, "craft": {"skill_id": 27, "result_id": result,
                "name": name, "quantity": 1, "inventory_observed": True,
                "ingredients": [{"gid": 289, "quantity": 4, "missing": 0}]}}
    hub.quest_plan_payload = lambda: {"active_quest_plans": [{"objectives": [
        objective(1, 468, "Bread"), objective(2, 469, "Other bread")]}]}
    queued = []
    def queue(action, coro, confirmation, expected):
        coro.close()
        queued.append((action, expected))
    hub._queue_native_ui_action = queue
    run = AgentGoalRun(0, "quest", job_kind="questing")
    state = WorldState.empty(); state.map_id = 42; state.craft = {"skill_id": 27}
    asyncio.run(hub._advance_quest_craft(run, state))
    assert run.job_spec["craft_job"]["name"] == "Bread"
    assert queued[0][0] == "craft_select_recipe" and run.state == "waiting_confirmation"


def test_workshop_does_not_execute_recipe_for_unobserved_future_objective():
    hub = object.__new__(Hub)
    hub.loop = None
    hub.quest_plan_payload = lambda: {"active_quest_plans": [{"objectives": [{
        "objective_id": 4, "protocol_observed": False, "map_id": 42,
        "craft": {"skill_id": 27, "result_id": 468, "name": "Bread", "quantity": 1,
                  "inventory_observed": True, "ingredients": [{"gid": 289, "quantity": 4, "missing": 0}]}}]}]}
    run = AgentGoalRun(0, "quest", job_kind="questing")
    state = WorldState.empty(); state.map_id = 42; state.craft = {"skill_id": 27}
    asyncio.run(hub._advance_quest_craft(run, state))
    assert run.state == "paused"
    assert "craft_job" not in run.job_spec


def test_workshop_selects_ready_active_recipe_after_an_unready_one():
    hub = object.__new__(Hub)
    hub.loop = None
    def objective(ident, name, missing):
        return {"objective_id": ident, "protocol_observed": True, "map_id": 42,
                "craft": {"skill_id": 27, "result_id": 467 + ident, "name": name, "quantity": 1,
                          "inventory_observed": True, "ingredients": [{"gid": 289, "quantity": 4, "missing": missing}]}}
    hub.quest_plan_payload = lambda: {"active_quest_plans": [{"quest_id": 9, "step_id": 8,
        "objectives": [objective(1, "First", 4), objective(2, "Second", 0)]}]}
    queued = []
    def queue(action, coro, confirmation, expected):
        coro.close()
        queued.append(action)
    hub._queue_native_ui_action = queue
    run = AgentGoalRun(0, "quest", job_kind="questing")
    state = WorldState.empty(); state.map_id = 42; state.craft = {"skill_id": 27}
    asyncio.run(hub._advance_quest_craft(run, state))
    assert queued == ["craft_select_recipe"]
    assert run.job_spec["craft_job"]["objective_id"] == 2
    assert run.job_spec["craft_job"]["name"] == "Second"


def test_confirmed_craft_waits_for_its_quest_update_before_next_recipe():
    hub = object.__new__(Hub); hub.loop = None
    run = AgentGoalRun(0, "quest", job_kind="questing")
    run.job_spec["craft_job"] = {"name": "Bread", "stage": "closing", "quest_id": 5, "step_id": 6, "objective_id": 7}
    asyncio.run(hub._advance_quest_craft(run, WorldState.empty()))
    assert run.job_spec["craft_awaiting_objective"]["objective_id"] == 7
    assert "craft_job" not in run.job_spec


def test_retry_of_failed_recipe_selection_reopens_closed_workshop():
    hub = object.__new__(Hub)
    hub.loop = None
    run = AgentGoalRun(0, "quest", job_kind="questing")
    run.job_spec["craft_job"] = {"name": "Potion de Mini Soin", "stage": "new"}
    run.job_spec["craft_batch_active"] = True
    state = WorldState.empty()
    state.craft = None
    asyncio.run(hub._advance_quest_craft(run, state))
    assert "craft_job" not in run.job_spec and "craft_batch_active" not in run.job_spec and run.state == "running"


def test_crafting_never_accepts_stale_or_wrong_result():
    hub = object.__new__(Hub)
    run = AgentGoalRun(0, "quest", job_kind="questing")
    run.job_spec["craft_job"] = {"name": "Pain d'Incarnam", "item_id": 468, "skill_id": 27,
                                  "ingredients": [{"gid": 289, "quantity": 4}], "stage": "crafting", "result_before": 20}
    state = WorldState.empty()
    state.craft = {"skill_id": 27, "last_result": {"offset": 20, "result_code": 2, "item_id": 468}}
    asyncio.run(hub._advance_quest_craft(run, state))
    assert run.state == "paused" and "did not confirm" in run.error
    state.craft["last_result"] = {"offset": 21, "result_code": 2, "item_id": 999}
    asyncio.run(hub._advance_quest_craft(run, state))
    assert run.state == "paused" and "did not confirm" in run.error


def test_workflow_craft_measures_fresh_xp_delta_or_preserves_unknown():
    from dofus_brain.world.profession_xp import profession_observation
    from dofus_brain.world.workflows import make_workflow

    hub = object.__new__(Hub)
    result = {"flow": {"client_port": 42}, "jobs": [{"job_id": 2, "level": 7, "xp": 555, "update_offset": 11}]}
    hub._selected_result = lambda: result
    workflow = make_workflow("Bread", [{"type": "craft", "item_id": 468, "quantity": 2}])
    run = AgentGoalRun(0, "Craft", job_kind="supervisor", job_spec={"workflow": workflow})
    job = {"job_id": 2, "workflow_step_id": 1, "xp_before": profession_observation(result, 2), "workflow_xp_pending": True}
    hub._record_workflow_craft_xp(run, job, wait=True)
    assert job["workflow_xp_pending"] is True
    result["jobs"][0].update(level=8, xp=565, update_offset=24)
    hub._record_workflow_craft_xp(run, job, wait=True)
    job["xp_before"] = profession_observation(result, 2)
    result["flow"]["client_port"] = 43
    result["jobs"][0].update(level=9, xp=725, update_offset=29)
    hub._record_workflow_craft_xp(run, job)
    assert workflow["steps"][0]["xp"] == {"observed_xp": 10, "measured_crafts": 1, "unknown_crafts": 1}


@pytest.mark.parametrize(("remaining", "expected"), [(6, "craft_select_recipe"), (10, "craft_close")])
def test_workflow_reuses_workshop_only_after_observed_consumption(remaining, expected):
    from types import SimpleNamespace
    from dofus_brain.world.workflows import make_workflow

    hub = object.__new__(Hub)
    hub._agent_goal_store = SimpleNamespace(save=lambda _: None)
    hub._game_data = SimpleNamespace(recipe_info=lambda gid: {
        "result_id": gid, "name": "Second bread", "job_id": 2, "skill_id": 27,
        "ingredients": [{"gid": 289, "quantity": 2}],
    })
    queued = []

    def queue(action, coro, confirmation, observable):
        coro.close()
        queued.append(action)

    hub._queue_native_ui_action = queue
    snapshot = {"map_id": 42, "inventory": {"observed": True, "objects": [{"gid": 289, "quantity": remaining}]},
                "craft": {"skill_id": 27, "last_result": {"offset": 21, "result_code": 2, "item_id": 468}}}
    hub._selected_result = lambda: snapshot
    workflow = make_workflow("Bread", [{"type": "craft", "item_id": gid, "quantity": 1} for gid in (468, 469)])
    run = AgentGoalRun(0, "Craft", job_kind="supervisor", job_spec={
        "workflow": workflow, "craft_job": {
            "name": "First bread", "item_id": 468, "skill_id": 27, "job_id": 2, "workflow_step_id": 1,
            "ingredients": [{"gid": 289, "quantity": 4}], "inventory_before": {"289": 10},
            "stage": "crafting", "result_before": 20,
        },
    })
    asyncio.run(hub._advance_quest_craft(run, WorldState.from_scan(snapshot)))
    assert workflow["steps"][0]["crafted"] == 1
    assert queued == [expected]
    assert run.job_spec["craft_job"]["workflow_step_id"] == (2 if remaining == 6 else 1)


def test_workshop_batch_selects_next_recipe_only_after_objective_and_stock_confirm():
    from types import SimpleNamespace
    hub = object.__new__(Hub)
    hub.loop = None
    hub._agent_goal_store = SimpleNamespace(save=lambda _: None)
    queued = []
    def queue(action, coro, confirmation, expected):
        coro.close()
        queued.append(action)
    hub._queue_native_ui_action = queue
    hub.quest_plan_payload = lambda: {"active_quest_plans": [{"quest_id": 1, "step_id": 2, "objectives": [
        {"objective_id": 3, "reached": True},
        {"objective_id": 4, "protocol_observed": True, "craft": {"skill_id": 27, "result_id": 469,
         "name": "Second", "quantity": 1, "inventory_observed": True,
         "ingredients": [{"gid": 289, "quantity": 2, "missing": 0}]}}]}]}
    latest = {"map_id": 42, "inventory": {"observed": True, "objects": [{"gid": 289, "quantity": 6}]},
              "quests": {"active": [{"quest_id": 1, "step_id": 2, "objectives": [
                  {"objective_id": 3, "reached": True}]}]},
              "craft": {"skill_id": 27, "last_result": {"offset": 21, "result_code": 2, "item_id": 468}}}
    hub._selected_result = lambda: latest
    def run_case(confirmed):
        run = AgentGoalRun(0, "quest", job_kind="questing")
        run.job_spec["craft_job"] = {"name": "First", "item_id": 468, "skill_id": 27,
            "quest_id": 1, "step_id": 2, "objective_id": 3, "progress_before": 0,
            "ingredients": [{"gid": 289, "quantity": 4}], "inventory_before": {"289": 10},
            "stage": "crafting", "result_before": 20}
        latest["quests"]["active"][0]["objectives"][0]["reached"] = confirmed
        state = WorldState.from_scan(latest)
        asyncio.run(hub._advance_quest_craft(run, state))
        return run
    run = run_case(True)
    assert queued.pop() == "craft_select_recipe"
    assert run.job_spec["craft_job"]["name"] == "Second"
    run_case(False)
    assert queued.pop() == "craft_close"
    latest["inventory"]["objects"][0]["quantity"] = 10  # No observed consumption yet.
    run_case(True)
    assert queued.pop() == "craft_close"


def test_workshop_batch_closes_cleanly_when_no_further_recipe_is_ready():
    from types import SimpleNamespace
    hub = object.__new__(Hub)
    hub.loop = None
    hub._agent_goal_store = SimpleNamespace(save=lambda _: None)
    hub.quest_plan_payload = lambda: {"active_quest_plans": []}
    queued = []
    def queue(action, coro, confirmation, expected):
        coro.close()
        queued.append(action)
    hub._queue_native_ui_action = queue
    run = AgentGoalRun(0, "quest", job_kind="questing", job_spec={"craft_batch_active": True})
    state = WorldState.empty(); state.craft = {"skill_id": 27}
    asyncio.run(hub._advance_quest_craft(run, state))
    assert queued == ["craft_close"] and run.job_spec["craft_job"]["stage"] == "closing"
    state.craft = None
    asyncio.run(hub._advance_quest_craft(run, state))
    assert "craft_batch_active" not in run.job_spec
    assert "craft_awaiting_objective" not in run.job_spec
