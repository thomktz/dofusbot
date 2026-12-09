from dofus_brain.world.equipment_review import equipment_upgrades
from dofus_brain.network_scan import _inventory_and_jobs
from test_fight_snapshot import _event, _message, _scalar
from dofus_brain.ocr.backends import OcrLine
from dofus_brain.server import Hub, NativePendingAction
from dofus_brain.world.state import WorldState
from types import SimpleNamespace
import asyncio
import numpy as np
import pytest


def test_inventory_decodes_instance_effects():
    effect = _scalar(10, 118) + _scalar(5, 12)
    item = _scalar(3, 1) + _scalar(4, 2476) + _scalar(5, 42) + _message(7, effect)
    inventory, _ = _inventory_and_jobs(_event("irl", _message(2, _message(1, item) + _scalar(4, 63))))
    assert inventory.objects[0]["effects"] == [{"action": 118, "value": 12}]


def test_only_same_item_with_known_strictly_better_roll_is_suggested():
    current = {"uid": 1, "gid": 10, "position": 6, "effects": [{"action": 118, "value": 3}]}
    better = {"uid": 2, "gid": 10, "position": 63, "effects": [{"action": 118, "value": 5}]}
    unknown = {"uid": 3, "gid": 10, "position": 63, "effects": [{"action": 118, "value": 8}, {"action": 999, "value": 1}]}
    assert [r["uid"] for r in equipment_upgrades({"observed": True, "objects": [current, better, unknown]}, {})] == [2]


def test_equipment_movement_updates_exact_instance_and_accepts_slot_zero():
    item = _scalar(3, 1) + _scalar(4, 2476) + _scalar(5, 42)
    content = _event("irl", _message(2, _message(1, item) + _scalar(4, 63)))
    moved = _event("iqn", _scalar(1, 42))
    inventory, _ = _inventory_and_jobs(content + moved)
    assert inventory.objects[0]["position"] == 0


def test_equipment_swap_decodes_live_uid_and_position_fields():
    sword = _scalar(3, 1) + _scalar(4, 10797) + _scalar(5, 1862739)
    knife = _scalar(3, 1) + _scalar(4, 30832) + _scalar(5, 1128587)
    content = _event("irl", _message(2, _message(1, sword) + _scalar(4, 1)) +
                     _message(2, _message(1, knife) + _scalar(4, 63)))
    moved = _event("iqn", _scalar(1, 1862739) + _scalar(3, 63)) + _event("iqn", _scalar(1, 1128587) + _scalar(3, 1))
    inventory, _ = _inventory_and_jobs(content + moved)
    assert {item["uid"]: item["position"] for item in inventory.objects} == {1862739: 63, 1128587: 1}


def test_object_added_uses_the_current_inventory_wrapper():
    effect = _scalar(10, 118) + _scalar(5, 7)
    item = _scalar(3, 1) + _scalar(4, 2476) + _scalar(5, 42) + _message(7, effect)
    event = _event("iqx", _message(2, _message(1, item) + _scalar(4, 63)))
    inventory, _ = _inventory_and_jobs(event)
    assert inventory.objects == [{"uid": 42, "quantity": 1, "gid": 2476, "position": 63,
                                  "effects": [{"action": 118, "value": 7}]}]


def test_different_item_needs_complete_metadata_and_no_set_tradeoff():
    current = {"uid": 1, "gid": 10, "position": 6, "equipment_metadata_complete": True, "set_id": 0,
               "effects": [{"action": 118, "value": 3}]}
    candidate = {"uid": 2, "gid": 20, "position": 63, "type_id": 16, "level": 4,
                 "equipment_metadata_complete": True, "set_id": 0, "criteria": "", "effects": [{"action": 118, "value": 5}]}
    inventory = {"observed": True, "objects": [current, candidate]}
    assert [x["uid"] for x in equipment_upgrades(inventory, {"level": 10})] == [2]
    candidate["criteria"] = "PL>20"
    assert equipment_upgrades(inventory, {"level": 10}) == []


def test_native_equipment_waits_for_exact_uid_and_slot():
    state = WorldState.empty()
    state.inventory = {"observed": True, "objects": [{"uid": 42, "position": 63}]}
    pending = NativePendingAction("equip_inventory_item", {"equipped_uid": 42, "equipped_position": 6}, {}, retry_in_progress=False)
    assert not Hub._native_pending_transition(pending, {}, state)
    state.inventory["objects"][0]["position"] = 6
    assert Hub._native_pending_transition(pending, {}, state)
    pending.retry_in_progress = True
    assert not Hub._native_pending_transition(pending, {}, state)


def test_item_use_waits_for_inventory_or_quest_update():
    state = WorldState.empty()
    state.inventory = {"observed": True, "objects": [{"uid": 42, "gid": 7, "quantity": 1, "position": 63}]}
    original = {"quests": {"active": [{"quest_id": 1, "step_id": 2,
        "objectives": [{"objective_id": 3, "reached": False}]}]}}
    updated = {"quests": {"active": [{"quest_id": 1, "step_id": 2,
        "objectives": [{"objective_id": 3, "reached": True}]}]}}
    pending = NativePendingAction("use_inventory_item", {"used_item_gid": 7},
        {"inventory_quantities": {"7": 1}, "quest_signature": Hub._quest_wait_signature(original), "dialog": None},
        retry_in_progress=False)
    assert not Hub._native_pending_transition(pending, {}, state)
    assert not Hub._native_pending_transition(pending, original, state)
    assert Hub._native_pending_transition(pending, updated, state)


def test_native_equipment_verifies_tooltip_and_menu(monkeypatch):
    hub = object.__new__(Hub)
    frame = SimpleNamespace(image=np.zeros((20, 20, 3), dtype=np.uint8), scale=2)
    screens = iter([
        [OcrLine("Inventaire", (1000, 495, 1100, 520)), OcrLine("Recherche", (1260, 549, 1368, 571))],
        [OcrLine("Chapeau test", (1843, 506, 1988, 526))],
        [OcrLine("Équiper", (1320, 700, 1400, 720))],
    ])
    hub.agent = SimpleNamespace(ctl=SimpleNamespace(capture=lambda: frame), perceiver=SimpleNamespace(ocr=SimpleNamespace(recognize=lambda _: next(screens))))
    hub._profile_processes = {}; hub._active_profile_id = None
    hub.account_manager = SimpleNamespace(active_account_id=0)
    hub._allowed_ocr_image = lambda f: f.image
    hub._selected_result = lambda: {"character": {"entity_id": 10}, "inventory": {"objects": [
        {"uid": 42, "gid": 7, "name": "Chapeau test", "position": 63}]}}
    actions = []
    async def execute(action): actions.append(action); return True
    hub._execute_profile_action = execute
    async def immediate(_): pass
    monkeypatch.setattr("dofus_brain.server.asyncio.sleep", immediate)
    asyncio.run(hub._equip_live_inventory_item(42, 6))
    assert [a.get("button") for a in actions if a["kind"] == "click"] == [None, None, "right", None]
    with pytest.raises(ValueError, match="unambiguous"):
        asyncio.run(hub._equip_live_inventory_item(42, 2))


@pytest.mark.parametrize("teleport", [False, True])
def test_native_item_use_verifies_tooltip_and_use_menu(monkeypatch, teleport):
    hub = object.__new__(Hub)
    frame = SimpleNamespace(image=np.zeros((20, 20, 3), dtype=np.uint8), scale=2)
    screens = iter([
        [OcrLine("Inventaire", (1072, 445, 1250, 473)),
         OcrLine("Q Recherche", (1277, 506, 1408, 526)),
         OcrLine("recherche sur internet", (36, 1773, 419, 1794))],
        [OcrLine("Potion test", (1843, 506, 1988, 526))],
        [OcrLine("Utiliser", (1320, 700, 1400, 720))],
        [OcrLine("Inventaire", (1072, 445, 1250, 473)),
         OcrLine("Aucun tri", (1277, 552, 1394, 577)),
         OcrLine("Toutes catégories", (1524, 552, 1703, 578))],
    ])
    hub.agent = SimpleNamespace(ctl=SimpleNamespace(capture=lambda: frame), perceiver=SimpleNamespace(ocr=SimpleNamespace(recognize=lambda _: next(screens))))
    hub._profile_processes = {}; hub._active_profile_id = None
    hub._profile_native_pending = {}; hub._native_pending = {}
    hub._agent_goals = {0: SimpleNamespace(state="running")}
    hub.account_manager = SimpleNamespace(active_account_id=0)
    hub._allowed_ocr_image = lambda f: f.image
    live = {"map_id": 10, "flow": {"client_port": 12}, "character": {"entity_id": 10}, "inventory": {
        "observed": True, "objects": [{"uid": 42, "gid": 7, "quantity": 1, "name": "Potion test", "position": 63}]}}
    hub._selected_result = lambda: live
    if teleport:
        hub._native_pending[0] = NativePendingAction(
            "use_inventory_item", {"used_item_uid": 42, "used_item_gid": 7},
            {"inventory_quantities": {"7": 1}})
    actions = []
    async def execute(action):
        actions.append(action)
        if teleport and len([entry for entry in actions if entry["kind"] == "click"]) == 4:
            live["map_id"] = 20
            live["inventory"]["objects"] = []
        return True
    hub._execute_profile_action = execute
    async def immediate(_): pass
    monkeypatch.setattr("dofus_brain.server.asyncio.sleep", immediate)
    asyncio.run(hub._use_live_inventory_item(42))
    assert [a.get("button") for a in actions if a["kind"] == "click"] == [None, None, "right", None]
    if teleport:
        assert actions[-1]["key"] == "i"


def test_readonly_item_panel_closes_before_inventory(monkeypatch):
    hub = object.__new__(Hub)
    frame = SimpleNamespace(image=np.zeros((20, 20, 3), dtype=np.uint8), scale=2)
    inventory = [OcrLine("Inventaire", (1000, 495, 1100, 520)), OcrLine("Recherche", (1260, 549, 1368, 571))]
    screens = iter([inventory + [OcrLine("Ingrédients", (500, 500, 600, 520)), OcrLine("Une recette", (500, 530, 600, 550))],
                    inventory, []])
    hub.agent = SimpleNamespace(ctl=SimpleNamespace(capture=lambda: frame), perceiver=SimpleNamespace(ocr=SimpleNamespace(recognize=lambda _: next(screens))))
    hub._profile_processes = {}; hub._active_profile_id = None; hub._agent_goals = {}; hub._agent_llm_busy = set()
    hub.account_manager = SimpleNamespace(active_account_id=0)
    hub._allowed_ocr_image = lambda f: f.image
    hub._selected_result = lambda: {"fight": {"active": False}}
    async def classify(*args, **kwargs): return SimpleNamespace(data={"panel": "information"})
    hub._llm_coordinator = SimpleNamespace(chat_json=classify)
    actions = []
    async def execute(action): actions.append(action); return True
    hub._execute_profile_action = execute
    async def immediate(_): pass
    monkeypatch.setattr("dofus_brain.server.asyncio.sleep", immediate)
    asyncio.run(hub._finish_inventory_use_ui(None, 0, "Recette", inventory, True))
    assert [action["key"] for action in actions] == ["escape", "i"]
