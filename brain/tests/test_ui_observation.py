import asyncio
from types import SimpleNamespace
import pytest
from dofus_brain.world.ui_observation import (interpret_ui, snapshot_id, validate_ui_interpretation,
                                              new_text_indices, screen_change, same_action_on_unchanged_screen,
                                              resolve_information_action, returned_to_baseline, normalize_observation,
                                              initial_document_evidence, without_quest_tracker)


def test_action_rejected_notice_is_anchored_to_the_left_hud():
    from dofus_brain.world.ui_observation import action_rejected_notice

    notice = {"text": "ACTION IMPOSSIBLEX", "box": [70, 293, 190, 312]}
    assert action_rejected_notice([notice], 1153)
    assert not action_rejected_notice([{**notice, "box": [370, 293, 490, 312]}], 1153)


def test_release_notice_controls_require_a_centered_title_and_body():
    from dofus_brain.world.ui_observation import release_notice_button_region

    title = {"text": "La mise à jour 3.8 est en ligne !", "box": [464, 412, 690, 428]}
    body = [{"text": "La nouvelle classe des Bellaphones", "box": [418, 440, 736, 454]},
            {"text": "Découvrez toutes les nouveautés", "box": [407, 482, 748, 494]},
            {"text": "des Bellaphones !", "box": [530, 494, 625, 508]}]
    region = release_notice_button_region([title, *body], 1153, 959)
    assert region is not None
    west, north, east, south = region
    assert west < 576 < east and north < 535 < south
    assert release_notice_button_region([title], 1153, 959) is None
    assert release_notice_button_region([{**title, "box": [15, 412, 241, 428]}, *body], 1153, 959) is None
    assert release_notice_button_region([{**title, "text": "Confirmer la mise en vente"}, *body], 1153, 959) is None


def test_information_dialog_requires_an_unambiguous_centered_dismiss_button():
    from dofus_brain.world.ui_observation import information_dialog_dismiss_button

    title = {"text": "Information", "box": [520, 390, 612, 410]}
    body = {"text": "Vous avez reçu un nouveau message.", "box": [410, 454, 710, 472]}
    button = {"text": "OK", "box": [554, 500, 582, 516]}
    lines = [title, body, button]
    assert information_dialog_dismiss_button(lines, 1153, 959) == (568, 508)
    assert information_dialog_dismiss_button([title, button], 1153, 959) is None
    assert information_dialog_dismiss_button(
        [*lines, {"text": "Annuler", "box": [417, 500, 480, 516]}], 1153, 959) is None
    assert information_dialog_dismiss_button(
        [{**title, "box": [25, 390, 117, 410]}, body, button], 1153, 959) is None


def test_tracker_objective_text_cannot_masquerade_as_a_modal_control():
    heading = {"text": "QUÊTES SUIVIES (7)", "box": [35, 101, 140, 113]}
    tracker = {"text": "Aller voir Didier Jean", "box": [20, 404, 190, 416]}
    foreground = {"text": "Aller voir Didier Jean", "box": [475, 404, 615, 416]}
    quests = {"active": [{"name": "Ça tombe à l'eau", "objectives": [{"description": tracker["text"]}]}]}
    assert without_quest_tracker([heading, tracker, foreground], quests, 1100) == [foreground]
    assert without_quest_tracker([tracker, foreground], quests, 1100) == [tracker, foreground]
    misread = {"text": "Q Aller voir Didier Jean", "box": tracker["box"]}
    title = {"text": "Ça tombe à l'eau", "box": [20, 381, 190, 392]}
    assert without_quest_tracker([misread, title, foreground], quests, 1100) == [foreground]


def test_recovery_requires_return_toward_known_world_not_just_any_change():
    import numpy as np
    from dofus_brain.world.ui_observation import recovery_returned_to_world
    world = np.zeros((48, 48), dtype=np.int16)
    popup = np.full((48, 48), 100, dtype=np.int16)
    menu = np.full((48, 48), 200, dtype=np.int16)
    assert recovery_returned_to_world(popup, world, world)
    assert not recovery_returned_to_world(world, menu, world)
    assert not recovery_returned_to_world(popup, popup, world)
    assert not recovery_returned_to_world(popup, world, None)


@pytest.mark.parametrize("action,blocker,escape_works", [
    ("navigate_to_map", None, True),
    ("navigate_to_map", None, False),
    ("recovery_close_market", "unexpected_auction", False),
    ("recovery_close_market", "unexpected_auction", True),
    ("some_new_action", "workshop", False),
    ("retry_verified_map_key", None, False),
])
@pytest.mark.parametrize("review_enabled", [False, True])
def test_stuck_goal_tries_escape_before_restart(action, blocker, escape_works, tmp_path, review_enabled):
    import json
    import numpy as np
    from dofus_brain.server import Hub, NativePendingAction
    from dofus_brain.world.goal_runner import AgentGoalRun

    retry_map_key = action == "retry_verified_map_key"
    if retry_map_key:
        action = "navigate_to_map"

    async def scenario():
        hub = object.__new__(Hub)
        hub.loop = asyncio.get_running_loop()
        run = AgentGoalRun(0, "Test recovery", state="waiting_confirmation")
        hub._agent_goals = {0: run}
        hub.account_manager = SimpleNamespace(active_account_id=0)
        hub._active_profile_id = "cra1"
        hub._profile_processes = {"cra1": SimpleNamespace(pid=1)}
        hub._debug_dump_dir = tmp_path
        frames = iter([SimpleNamespace(image=np.full((48, 48, 3), 100, dtype=np.uint8), scale=1),
                       SimpleNamespace(image=np.zeros((48, 48, 3), dtype=np.uint8), scale=1)])
        lines = [SimpleNamespace(text="Menu principal", box=(1, 1, 2, 2)),
                 SimpleNamespace(text="Revenir au jeu", box=(1, 3, 5, 6))] if escape_works and blocker is None else []
        hub.agent = SimpleNamespace(ctl=SimpleNamespace(capture=lambda: next(frames)),
                                    perceiver=SimpleNamespace(ocr=SimpleNamespace(recognize=lambda image: lines if image.any() else [])))
        if retry_map_key:
            hub.agent.ctl.capture = lambda: SimpleNamespace(image=np.zeros((48, 48, 3), dtype=np.uint8), scale=1)
            hub.agent.perceiver.ocr.recognize = lambda image: [SimpleNamespace(text="Astrub", box=(1, 1, 8, 8))]
        hub.bus = SimpleNamespace(log=lambda *a: None)
        hub._allowed_ocr_image = lambda frame: frame.image
        hub._client_ui_world_pixels = {0: np.zeros((48, 48), dtype=np.int16)}
        hub._client_ui_observations = {0: {"kind": "world"}}
        hub._client_ui_pixels = {}
        snapshot = {"map_id": 10, "character": {"entity_id": 42}, "fight": {"active": False},
                    "flow": {"client_port": 4321}}
        if blocker == "unexpected_auction":
            snapshot["market"] = {"house_open": True}
        elif blocker == "workshop":
            snapshot["craft"] = {"skill_id": 1}
        hub._selected_result = lambda: snapshot
        hub.action_status_payload = lambda: {"idle": True}
        hub._agent_goal_store = SimpleNamespace(save=lambda *a: None)
        hub._recovery_guard = SimpleNamespace(clear=lambda *a: None)
        hub._account_scheduler = SimpleNamespace(request=lambda *a: None)
        hub.broadcast = lambda *a: None
        hub.agent_goal_payload = lambda *a: {}
        sent = []
        async def key(action):
            sent.append(action["key"])
            if escape_works:
                snapshot.pop("market", None)
            return True
        async def screenshot(*args, **kwargs): pass
        async def advance(account): sent.append("replan")
        async def review(run, reason, current, *, frame, lines, pending, actions):
            assert not retry_map_key
            assert pending.action == action
            assert current is snapshot and frame is not None
            assert not sent
            if review_enabled:
                assert [line["text"] for line in lines] == (
                    ["Menu principal", "Revenir au jeu"] if escape_works and blocker is None else [])
                return {"action": "dismiss" if "dismiss" in actions else "hold",
                        "observation": "Reviewed", "next_step": "Close the incidental menu"}
        async def reconnect(account, goal, profile, **kwargs):
            assert account == 0 and goal is run and profile == "cra1" and kwargs["expected_character_id"] == 42
            sent.append("restart")
            run.set_state("running")
        hub._execute_profile_action = key
        hub._save_failure_screenshot = screenshot
        hub._advance_agent_goal = advance
        hub._review_live_goal_failure = review
        hub._reconnect_farming_profile = reconnect
        expected = {"target_map_id": 12, "map_id": 11, "map_key_direction": "west"} if retry_map_key else {}
        before = {"map_id": 10, "blocking_context": blocker, "character_id": 42, "client_port": 4321}
        pending = NativePendingAction(action, expected, before)
        if retry_map_key:
            hub._profile_native_pending = {}
            hub.world_route_payload = lambda *a: {
                "execution": {"ready": True, "kind": "map_key",
                              "map_change": {"expected_map_id": 11, "direction": "west"}}}
            def start(target, zone, *, native):
                assert (target, zone, native) == (12, None, True)
                sent.append("map_key")
                hub._profile_native_pending["cra1"] = NativePendingAction(action, expected, before)
            hub.start_world_navigation = start
        assert hub._schedule_world_input_recovery(0, "cra1", pending)
        await hub._world_recovery_tasks[0]
        await asyncio.sleep(.01)
        if retry_map_key:
            assert sent == ["map_key"]
            retry = hub._profile_native_pending.pop("cra1")
            assert retry.retries == 1 and not retry.retried_after_escape
            assert hub._schedule_world_input_recovery(0, "cra1", retry)
            await hub._world_recovery_tasks[0]
            assert sent == ["map_key", "escape", "map_key"]
            retry = hub._profile_native_pending.pop("cra1")
            assert retry.retries == 2 and retry.retried_after_escape
            assert hub._schedule_world_input_recovery(0, "cra1", retry)
            await hub._world_recovery_tasks[0]
            assert sent == ["map_key", "escape", "map_key", "restart"]
            return
        should_hold = review_enabled and blocker is not None
        assert sent == ([] if should_hold else ["escape", "replan" if escape_works else "restart"])
        assert run.state == ("paused" if should_hold else "running")
        trace = next(tmp_path.glob("incident-*.jsonl"))
        events = [json.loads(line)["kind"] for line in trace.read_text().splitlines()]
        assert events == ["started", "world_action_failed", "ocr_screen",
                          *(["model_recovery"] if review_enabled else []),
                          *([] if should_hold else ["escape"]),
                          *([] if escape_works or should_hold else ["restart", "restart_result"]), "stopped"]
    asyncio.run(scenario())


def test_ui_choices_are_bound_to_observed_lines():
    lines = [{"text": "Lire", "box": [1, 2, 3, 4]}]
    value = {"kind": "choice", "summary": "Object menu", "blocking": True, "choice_indices": [0]}
    assert validate_ui_interpretation(value, lines)["choice_indices"] == [0]
    with pytest.raises(ValueError):
        validate_ui_interpretation({**value, "choice_indices": [1]}, lines)


def test_inventory_panel_is_visible_with_an_item_already_in_the_search_box():
    from dofus_brain.world.ui_observation import inventory_panel_visible

    lines = [{"text": "Inventaire", "box": [536, 222, 627, 236]},
             {"text": "Eau bénite de Nistracolamus", "box": [639, 253, 795, 263]},
             {"text": "Aucun tri", "box": [639, 277, 697, 289]},
             {"text": "Toutes catégo...", "box": [763, 277, 852, 289]}]
    assert inventory_panel_visible(lines)
    assert not inventory_panel_visible(lines[:2])
    assert not inventory_panel_visible(lines[1:])
    assert snapshot_id("a", 1, lines) != snapshot_id("b", 1, lines)


def test_model_receives_observed_before_and_after_text():
    async def ask(account, prompt, **kwargs):
        assert 'Ancien' not in prompt and 'Nouvelle option' in prompt
        data = {"kind": "choice", "summary": "menu", "blocking": True, "choice_indices": [0]}
        kwargs["validate"](data)
        return SimpleNamespace(data=data)
    before = [{"text": "Ancien", "box": [0, 0, 5, 5]}]
    after = [{"text": "Nouvelle option", "box": [1, 1, 6, 6]}]
    result = asyncio.run(interpret_ui(SimpleNamespace(chat_json=ask), 0, "goal", before, after))
    assert result["source"] == "model interpretation of OCR"


def test_persistent_hud_lines_are_not_new_panel_choices():
    before = [{"text": "VOIR PLUS...", "box": [10, 100, 80, 115]}]
    after = [{"text": "VOIR PLUS..", "box": [11, 101, 81, 116]},
             {"text": "Examiner", "box": [400, 300, 490, 320]}]
    assert new_text_indices(before, after) == [1]
    value = {"kind": "choice", "summary": "menu", "blocking": True, "choice_indices": [0]}
    with pytest.raises(ValueError, match="background"):
        validate_ui_interpretation(value, after, {1})


def test_detect_single_button_and_panel_disappearance_without_ocr_jitter():
    world = [{"text": "VOIR PLUS...", "box": [10, 100, 80, 115]}]
    popup = [{"text": "VOIR PLUS..", "box": [11, 101, 81, 116]},
             {"text": "OK", "box": [400, 300, 420, 320]}]
    assert screen_change(world, popup, 0.01) == "text_changed"
    assert screen_change(popup, world, 0.01) == "text_changed"
    assert screen_change(world, popup[:1], 0.01) == "unchanged"
    assert screen_change(world, popup, 0.25) == "visual_changed"


def test_does_not_repeat_close_until_screen_changes():
    panel = [{"text": "A story", "box": [20, 20, 100, 30]}]
    previous = {"last_ui_action": {"action": "close", "lines": panel}}
    assert same_action_on_unchanged_screen(previous, "close", panel)
    assert not same_action_on_unchanged_screen(previous, "click", panel)
    assert not same_action_on_unchanged_screen(previous, "close", [])


def test_read_only_popup_is_closed_only_after_observed_transition():
    decision = {"action": "observe", "line_index": -1, "reason": "reading"}
    document = {"kind": "information", "choice_indices": []}
    assert resolve_information_action(decision, document, same_context=True, change="text_changed")["action"] == "close"
    assert resolve_information_action(decision, document, same_context=False, change="initial") == decision
    assert resolve_information_action(decision, {"kind": "choice", "choice_indices": [1]}, same_context=True, change="text_changed") == decision


def test_hud_described_as_information_is_not_an_initial_click_target():
    result = normalize_observation({"kind": "information", "blocking": True, "choice_indices": [0]},
                                   same_context=False, change="initial")
    assert result["kind"] == "world" and not result["blocking"] and not result["choice_indices"]


def test_nonblocking_hud_change_does_not_block_world_but_existing_overlay_is_preserved():
    value = {"kind": "information", "blocking": False, "choice_indices": []}
    assert normalize_observation(value, same_context=True, change="text_changed", previous_world=True, document_evidence=False)["kind"] == "world"
    blocked = {**value, "blocking": True}
    fixed = normalize_observation(blocked, same_context=True, change="text_changed", previous_world=True, document_evidence=False)
    assert fixed["kind"] == "world" and fixed["blocking"] is False
    assert normalize_observation(value, same_context=True, change="text_changed", previous_world=False, document_evidence=False)["kind"] == "information"
    assert normalize_observation(value, same_context=True, change="text_changed", previous_world=True, document_evidence=True)["kind"] == "information"
    assert normalize_observation(value, same_context=True, change="visual_changed", previous_world=True, document_evidence=False)["kind"] == "information"


def test_information_paragraphs_cannot_become_click_targets():
    lines = [{"text": "A long story", "box": [1, 2, 100, 20]}]
    result = validate_ui_interpretation({"kind": "information", "summary": "document", "blocking": True,
                                         "choice_indices": [0]}, lines)
    assert result["choice_indices"] == []


def test_recognizes_return_to_pre_popup_screen():
    baseline = [{"text": "Quest tracker", "box": [10, 10, 90, 20]}]
    assert returned_to_baseline(baseline, baseline)
    assert not returned_to_baseline(baseline, [])


def test_initial_document_has_spatial_evidence_without_quest_keywords():
    tracker = [{"text": "A long quest description that wraps", "box": [10, y, 200, y + 10]}
               for y in (100, 115, 130)]
    document = [{"text": "A long paragraph of arbitrary text describing events.", "box": [350, y, 810, y + 10]}
                for y in (300, 315, 330)]
    assert not initial_document_evidence(tracker, 1153)
    assert initial_document_evidence(tracker + document, 1153)
    decision = {"action": "observe", "line_index": -1, "reason": "read"}
    assert resolve_information_action(decision, {"kind": "information", "choice_indices": []},
                                      same_context=False, change="initial", initial_document=True)["action"] == "close"
def test_player_context_menu_requires_aligned_game_commands():
    from dofus_brain.world.ui_observation import player_context_menu

    lines = [
        {"text": "Défier", "box": [739, 405, 771, 416]},
        {"text": "#t Inviter dans mon groupe", "box": [739, 504, 876, 516]},
        {"text": "Bloquer ce joueur", "box": [737, 581, 826, 593]},
    ]
    assert player_context_menu(lines)
    assert not player_context_menu(lines[1:])
    assert not player_context_menu([*lines[:2], {**lines[2], "box": [100, 581, 189, 593]}])

    own_menu = [{"text": text, "box": box} for text, box in zip(
        ("Baffer", "Orienter mon personnage", "Zoom"),
        ([529, 270, 558, 281], [529, 289, 655, 300], [529, 310, 556, 320]))]
    assert player_context_menu(own_menu)
    assert not player_context_menu(own_menu[1:])


def test_professions_panel_uses_heading_columns_and_recipe_tab():
    from dofus_brain.world.ui_observation import professions_panel

    lines = [
        {"text": "d Métiers", "box": [1042, 415, 1227, 446]},
        {"text": "RECETTES L:", "box": [1270, 489, 1401, 513]},
        {"text": "Mètier", "box": [479, 502, 553, 523]},
        {"text": "Niveau", "box": [975, 502, 1056, 523]},
        {"text": "GAIN DE NIVEAU DE MÉTIER", "box": [187, 596, 479, 620]},
    ]
    assert professions_panel(lines)
    assert not professions_panel(lines[1:])
    assert not professions_panel(lines[:1] + lines[2:])


def test_chat_only_update_preserves_changed_text_outside_the_chat_hud():
    from dofus_brain.world.ui_observation import chat_only_update

    area_label = {"text": "Forêt d'Astrub", "box": [16, 20, 120, 35]}
    old = {"text": "Previous chat message", "box": [12, 740, 180, 758]}
    new = {"text": "Quête mise à jour", "box": [12, 740, 180, 758]}
    popup = {"text": "Choose a destination", "box": [440, 340, 620, 356]}
    assert chat_only_update([area_label, old], [area_label, new], 1153, 959)
    assert not chat_only_update([area_label, old], [area_label, new, popup], 1153, 959)


def test_telescope_toolbar_exit_distinguishes_the_control_from_other_text():
    from dofus_brain.world.ui_observation import scene_view_exit

    text = "E S'ÉLOIGNER DU TÉLESCOPE"
    assert scene_view_exit([{"text": text, "box": [11.5, 6, 156, 18.5]}]) == (83.75, 12.25)
    assert scene_view_exit([{"text": text, "box": [11.5, 706, 156, 718.5]}]) is None


def test_fight_inactivity_requires_title_turn_warning_and_local_button():
    from dofus_brain.world.ui_observation import fight_inactivity_confirmation

    lines = [{"text": "Inactivité", "box": [540, 433, 615, 447]},
             {"text": "Vous êtes en état inactif. Vous allez automatiquement passer", "box": [413, 464, 741, 474]},
             {"text": "vos tours. Cliquez sur ok pour sortir de cet état.", "box": [450, 478, 704, 489]},
             {"text": "✓ OK", "box": [564, 510, 591, 522]}]
    assert fight_inactivity_confirmation(lines) == (577.5, 516)
    assert fight_inactivity_confirmation(lines[1:]) is None
    assert fight_inactivity_confirmation([lines[0], lines[-1]]) is None


def test_options_overlay_requires_both_settings_tabs_under_its_title():
    from dofus_brain.world.ui_observation import escape_dismissible_overlay

    lines = [{"text": "Options", "box": [509, 195, 574, 212]},
             {"text": "GÉNÉRAL", "box": [461, 224, 520, 236]},
             {"text": "RACCOURCIS", "box": [537, 224, 620, 236]}]
    assert escape_dismissible_overlay(lines) == "Options window"
    assert escape_dismissible_overlay(lines[:2]) is None


def test_menu_detection_uses_observed_labels_when_one_word_is_misread():
    from dofus_brain.world.ui_observation import escape_dismissible_overlay

    player = [{"text": label, "box": [604, y, 732, y + 10]} for label, y in (
        ("Baffer", 288), ("Orienter mon personnoge", 308), ("Zoom", 326)
    )]
    main = [{"text": label} for label in (
        "Menu principal", "CHANGER DE PERSONNAGE", "CHANGER DE SERVEUR", "OPTIONS", "REVENIR AU JEL"
    )]
    assert escape_dismissible_overlay(player) == "player menu"
    assert escape_dismissible_overlay(main) == "main menu"
    assert escape_dismissible_overlay(player[1:]) is None
def test_clear_roleplay_hud_identifies_the_live_map_and_rejects_centered_panels():
    from dofus_brain.world.ui_observation import clear_roleplay_hud

    lines = [
        {"text": "Astrub (Cité d’Astrub)", "box": [4, 25, 194, 44]},
        {"text": "4, -19 · Niveau 10", "box": [4, 47, 150, 66]},
        {"text": "Mini-carte", "box": [900, 840, 990, 860]},
    ]
    assert clear_roleplay_hud(lines, 1100, 960, (4, -19))
    assert not clear_roleplay_hud(lines, 1100, 960, (4, -18))
    popup = {"text": "Unknown message", "box": [420, 400, 690, 450]}
    assert not clear_roleplay_hud(lines + [popup], 1100, 960, (4, -19))
