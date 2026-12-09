from dofus_brain.world.inventory_cleanup import CleanupPreferences, locate_destroy_confirmation, inventory_search_anchor, inventory_hover_matches, locate_delete_menu
from dofus_brain.ocr.backends import OcrLine
from dofus_brain.server import Hub
from dofus_brain.server import NativePendingAction
from dofus_brain.world.state import WorldState
from types import SimpleNamespace
import asyncio
import numpy as np
from dofus_brain.network_scan import _inventory_and_jobs
from test_fight_snapshot import _event, _message, _scalar


def test_cleanup_preferences_are_per_character_and_keep_old_items(tmp_path):
    path = tmp_path / "cleanup.json"
    prefs = CleanupPreferences(path)
    prefs.observe(1, [{"gid": 289, "name": "Blé", "quantity": 5}])
    prefs.set(1, [289], False)
    prefs.observe(2, [{"gid": 300, "name": "Autre"}])
    loaded = CleanupPreferences(path)
    assert loaded.payload(1, [])["items"] == [{"gid": 289, "name": "Blé", "icon_id": None, "quantity": 0}]
    assert loaded.payload(1, [])["selected"] == [289]
    assert loaded.payload(2, [])["selected"] == []


def test_cleanup_interval_is_persisted_and_validated(tmp_path):
    import pytest
    path = tmp_path / "cleanup.json"
    prefs = CleanupPreferences(path)
    prefs.observe(1, [{"gid": 289, "name": "Blé"}])
    prefs.set(1, [289], True, 45)
    assert CleanupPreferences(path).payload(1, [])["interval_minutes"] == 45
    with pytest.raises(ValueError):
        prefs.set(1, [289], True, 0)


def test_inventory_seen_items_survive_a_deletion_event():
    item = _scalar(3, 4) + _scalar(4, 289) + _scalar(5, 42)
    stream = _event("irl", _message(2, _message(1, item))) + _event("iqm", _scalar(1, 42))
    inventory, _ = _inventory_and_jobs(stream)
    assert inventory.objects == []
    assert inventory.seen_gids == [289]


def test_destroy_confirmation_requires_the_exact_item_and_quantity():
    lines = [OcrLine("Détruire un objet", (10, 10, 160, 30)),
             OcrLine("Voulez-vous vraiment détruire 2 Coiffe Antôme ?", (10, 40, 400, 60)),
             OcrLine("ANNULER", (10, 80, 100, 100)), OcrLine("DÉTRUIRE", (200, 80, 300, 100))]
    assert locate_destroy_confirmation(lines, "Coiffe Antôme", 2) == (250, 90)
    assert locate_destroy_confirmation(lines, "Coiffe Antôme", 1) is None
    assert locate_destroy_confirmation(lines, "Coiffe Antôme rare", 2) is None


def test_inventory_debug_dump_captures_ocr_without_sending_input(tmp_path):
    frame = SimpleNamespace(image=np.zeros((50, 100, 3), dtype=np.uint8), scale=2)
    ctl = SimpleNamespace(capture=lambda: frame)
    ocr = SimpleNamespace(recognize=lambda image: [OcrLine("Blé", (5, 10, 30, 25), 0.9)])
    hub = object.__new__(Hub)
    hub.agent = SimpleNamespace(ctl=ctl, perceiver=SimpleNamespace(ocr=ocr))
    hub._profile_processes = {}; hub._active_profile_id = None; hub._debug_dump_dir = tmp_path
    hub.bus = SimpleNamespace(log=lambda *args: None)
    result = asyncio.run(hub.dump_inventory_ocr_debug())
    assert all(__import__("pathlib").Path(path).is_file() for path in result.values())
    assert '"Blé"' in __import__("pathlib").Path(result["ocr"]).read_text()


def test_captured_hover_name_is_distinct_from_search_and_quest_text():
    lines = [OcrLine("Inventaire E", (1089, 495, 1254, 520)),
             OcrLine("Q Recherche", (1260, 549, 1368, 571)),
             OcrLine("Coiffe Antöme", (1843, 506, 1988, 526))]
    anchor = inventory_search_anchor(lines)
    assert anchor == (1260, 560, 22)
    assert inventory_hover_matches(lines, "Coiffe Antôme", *anchor)
    assert not inventory_hover_matches(lines[:2] + [OcrLine("Coiffe Antôme", (1260, 549, 1400, 571))], "Coiffe Antôme", *anchor)
    populated_search = [lines[0], OcrLine("t, Aucun tri", (1260, 593, 1357, 610))]
    fallback = inventory_search_anchor(populated_search)
    assert fallback and abs(fallback[1] - 560) < 1 and fallback[0] == 1260


def test_delete_menu_accepts_short_label_only_near_clicked_item():
    item = (1293, 674)
    for label in ("Détruire l'objet", "Détruire l’objet", "Détruire", "▣ Détruire l'objet"):
        assert locate_delete_menu([OcrLine(label, (1320, 700, 1460, 720))], item, 22) == (1390, 710)
    assert locate_delete_menu([OcrLine("• Detruire Fobjet", (1303, 1140, 1448, 1157))], (1293, 674), 22) == (1375.5, 1148.5)
    assert locate_delete_menu([OcrLine("Détruire un objet", (1320, 700, 1460, 720))], item, 22) is None
    assert locate_delete_menu([OcrLine("Détruire", (10, 10, 120, 30))], item, 22) is None
    assert locate_delete_menu([OcrLine("Détruire", (1320, 700, 1400, 720)), OcrLine("Détruire", (1320, 730, 1400, 750))], item, 22) is None
    # Actual OCR and placement from the reported failed Cape Syché run.
    line = OcrLine("d Détruire lobjet", (1297, 1116, 1441, 1137))
    assert locate_delete_menu([line], (1287, 651.6), 18) == (1369, 1126.5)
    assert locate_delete_menu([OcrLine("Détruire les objets", (1320, 700, 1460, 720))], item, 22) == (1390, 710)


def test_inventory_tooltip_accepts_exact_wrapped_name_at_search_height():
    lines = [OcrLine("Couteau de chasse de Berb", (1926, 461, 2257, 486)),
             OcrLine("Nhin", (1926, 493, 1985, 514))]
    assert inventory_hover_matches(lines, "Couteau de chasse de Berb Nhin", 1280, 515, 24)
    assert not inventory_hover_matches(lines[:1], "Couteau de chasse de Berb Nhin", 1280, 515, 24)


def test_inventory_search_ignores_chat_and_unrelated_search_controls():
    title = OcrLine("Inventaire", (1072, 445, 1250, 473))
    search = OcrLine("Q Recherche", (1277, 506, 1408, 526))
    sort = OcrLine("* Aucun tri", (1277, 552, 1394, 577))
    other_text = [OcrLine("recherche sur internet, assurez vous que ce m'est", (36, 1773, 419, 1794)),
                  OcrLine("Recherche", (581, 510, 700, 532))]

    assert inventory_search_anchor([title, search, sort, *other_text]) == (1277, 516, 20)
    assert inventory_search_anchor([title, sort, *other_text]) is not None
    assert inventory_search_anchor([title, *other_text]) is None
    assert inventory_search_anchor([title, search, sort, *other_text,
                                    OcrLine("Recherche", (1300, 519, 1431, 539))]) is None


def test_cleanup_multistack_uses_right_click_and_two_enters(monkeypatch):
    hub = object.__new__(Hub)
    frame = SimpleNamespace(image=np.zeros((20, 20, 3), dtype=np.uint8), scale=2)
    screens = iter([
        [OcrLine("Inventaire", (1000, 495, 1100, 520)), OcrLine("Recherche", (1260, 549, 1368, 571))],
        [OcrLine("Coiffe Antöme", (1843, 506, 1988, 526))],
        [OcrLine("Détruire l'objet", (1400, 850, 1550, 870))],
        [OcrLine("Quantité", (1000, 800, 1100, 820))],
        [OcrLine("Voulez-vous vraiment détruire 1 Coiffe Antôme ?", (930, 940, 1380, 970)),
         OcrLine("DÉTRUIRE", (1200, 990, 1320, 1015))],
    ])
    ctl = SimpleNamespace(capture=lambda: frame)
    hub.agent = SimpleNamespace(ctl=ctl, perceiver=SimpleNamespace(ocr=SimpleNamespace(recognize=lambda image: next(screens))))
    hub._profile_processes = {}; hub._active_profile_id = None
    hub._cleanup_manual = set()
    hub.account_manager = SimpleNamespace(active_account_id=0)
    hub._cleanup_preferences = SimpleNamespace(payload=lambda ident, objects: {"enabled": True, "selected": [468]})
    hub._selected_result = lambda: {"character": {"entity_id": 10}, "inventory": {"objects": [
        {"gid": 468, "quantity": 2, "position": 63}, {"gid": 468, "quantity": 1, "position": 63}]}}
    actions = []
    async def execute(action):
        actions.append(action); return True
    hub._execute_profile_action = execute
    async def immediate(_): pass
    monkeypatch.setattr("dofus_brain.server.asyncio.sleep", immediate)
    asyncio.run(hub._cleanup_one_item(10, 468, "Coiffe Antôme"))
    assert [item.get("text") for item in actions if item["kind"] == "type"] == ["Coiffe Antôme"]
    assert [item.get("button") for item in actions if item["kind"] == "click"] == [None, None, "right", None]
    assert [item.get("key") for item in actions if item["kind"] == "key" and item.get("key") == "enter"] == ["enter", "enter"]


def test_cleanup_ack_waits_for_actual_inventory_decrease_and_dispatch():
    state = WorldState.empty()
    state.inventory = {"observed": True, "objects": [{"gid": 468, "quantity": 2}]}
    pending = NativePendingAction("inventory_cleanup", {"inventory_cleanup_gid": 468},
                                  {"dialog": None, "inventory_quantities": {"468": 2}}, retry_in_progress=True)
    state.inventory["objects"][0]["quantity"] = 1
    assert not Hub._native_pending_transition(pending, {}, state)
    pending.retry_in_progress = False
    assert Hub._native_pending_transition(pending, {}, state)
    state.inventory["objects"][0]["quantity"] = 2
    assert not Hub._native_pending_transition(pending, {}, state)


def test_cleanup_never_opens_delete_menu_for_unverified_hover(monkeypatch):
    hub = object.__new__(Hub)
    frame = SimpleNamespace(image=np.zeros((20, 20, 3), dtype=np.uint8), scale=2)
    screens = iter([
        [OcrLine("Inventaire", (1000, 495, 1100, 520)), OcrLine("Recherche", (1260, 549, 1368, 571))],
        [OcrLine("Different item", (1843, 506, 1988, 526))],
    ])
    hub.agent = SimpleNamespace(ctl=SimpleNamespace(capture=lambda: frame), perceiver=SimpleNamespace(ocr=SimpleNamespace(recognize=lambda image: next(screens))))
    hub._profile_processes = {}; hub._active_profile_id = None
    hub._cleanup_manual = set()
    hub.account_manager = SimpleNamespace(active_account_id=0)
    hub._cleanup_preferences = SimpleNamespace(payload=lambda ident, objects: {"enabled": True, "selected": [468]})
    hub._selected_result = lambda: {"character": {"entity_id": 10}, "inventory": {"objects": [{"gid": 468, "quantity": 1, "position": 63}]}}
    actions = []
    async def execute(action): actions.append(action); return True
    hub._execute_profile_action = execute
    async def immediate(_): pass
    monkeypatch.setattr("dofus_brain.server.asyncio.sleep", immediate)
    import pytest
    with pytest.raises(ValueError, match="nothing was deleted"):
        asyncio.run(hub._cleanup_one_item(10, 468, "Coiffe Antôme"))
    assert len([a for a in actions if a["kind"] == "click"]) == 2


def test_manual_cleanup_waits_for_fight_and_other_actions_even_when_repeating_is_off():
    hub = object.__new__(Hub)
    hub.loop = object(); hub._network_status = {"state": "listening"}
    hub._cleanup_manual = {10}; hub._cleanup_next = {10: 0}; hub._cleanup_status = {}
    hub._cleanup_skipped = {}
    hub._cleanup_preferences = SimpleNamespace(payload=lambda ident, objects: {"enabled": False, "selected": [468], "interval_minutes": 30})
    hub.account_manager = SimpleNamespace(active_account_id=0)
    hub._agent_goals = {}; hub._agent_goal_busy = set()
    state = {"character": {"entity_id": 10}, "inventory": {"observed": True, "objects": [
        {"gid": 468, "quantity": 1, "position": 63, "name": "Item"}]}, "fight": {"active": True, "phase": "turn"}}
    hub._selected_result = lambda: state
    hub.action_status_payload = lambda: {"idle": True}
    queued = []
    def queue(action, coro, confirmation, expected):
        coro.close(); queued.append(action)
    hub._queue_native_ui_action = queue
    hub._maybe_schedule_inventory_cleanup()
    assert not queued and "combat" in hub._cleanup_status[10]
    state["fight"] = {"active": True}
    hub._maybe_schedule_inventory_cleanup()
    assert not queued and "combat" in hub._cleanup_status[10]
    state["fight"] = {"active": False}
    hub.action_status_payload = lambda: {"idle": False}
    hub._maybe_schedule_inventory_cleanup()
    assert not queued and "current action" in hub._cleanup_status[10]
    hub.action_status_payload = lambda: {"idle": True}
    hub._maybe_schedule_inventory_cleanup()
    assert queued == ["inventory_cleanup"]
