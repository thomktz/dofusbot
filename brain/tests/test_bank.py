import asyncio
import json
from io import BytesIO
from types import SimpleNamespace

import numpy as np
import pytest
from PIL import Image, ImageDraw

from dofus_brain.server import Hub, NativePendingAction
from dofus_brain.ocr.backends import OcrLine
from dofus_brain.perception.bank import (
    BankPane, bank_category_tabs, bank_item_visible, bank_panes, bank_quantity_dialog, bank_sprite_matches,
    compact_bank_quantity_controls,
)
from dofus_brain.world.bank import (
    ASTRUB_BANK_MAP, ASTRUB_PORTAL_MAP, INCARNAM_EXIT_MAP, astrub_bank_itinerary, automatic_bank_needed,
    automatic_bank_policy, bank_candidates, bank_deposits, bank_stock, bank_transfer_checkpoint,
    bank_transfer_confirmed, pods_threshold_reached, profession_unload_threshold, quest_bank_reservations,
    visible_bank_batch, workflow_reservations,
)
from dofus_brain.world.goal_runner import AgentGoalRun
from dofus_brain.world.state import WorldState
from dofus_brain.world.workflows import make_workflow, next_work_step
from dofus_brain.world.world_route import WorldRouteProvider


def test_profession_unload_uses_outstanding_collection_weight():
    inventory = {"observed": True, "weight_max": 1000, "objects": [
        {"gid": 1, "position": 63, "quantity": 12},
    ]}
    step = {"type": "gather", "items": [{"item_id": 1, "quantity": 30}, {"item_id": 2, "quantity": 5}]}
    assert profession_unload_threshold(inventory, step, 50, 30, lambda _: {"weight": 2}) == 44
    assert profession_unload_threshold(inventory, step, 50, 30, lambda _: {"weight": 20}) == 30
    assert profession_unload_threshold(inventory, step, 50, 30, lambda _: {}) == 30
    assert profession_unload_threshold(inventory, {"type": "craft"}, 50, 30, lambda _: {}) == 50


def test_bank_sprite_confirms_only_the_proposed_slot_at_different_scales():
    sprite = Image.new("RGBA", (48, 58))
    draw = ImageDraw.Draw(sprite)
    draw.polygon([(9, 48), (35, 4), (29, 48)], fill="#66bb22")
    draw.ellipse((4, 34, 24, 53), fill="#123cc2")
    png = BytesIO()
    sprite.save(png, format="PNG")

    for scale in (50, 100):
        image = Image.new("RGB", (550, 420), "#292937")
        pane = BankPane((80, 60), (100, 100), scale)
        icon = sprite.resize(tuple(round(d * scale / 100 * 1.10) for d in sprite.size), Image.Resampling.BILINEAR)
        x, y = round(100 + scale * .96), round(100 + scale * .05)
        image.paste(icon, (x - icon.width // 2, y - icon.height // 2), icon)
        frame = np.asarray(image)
        assert bank_sprite_matches(frame, pane, 1, png.getvalue())
        assert not bank_sprite_matches(frame, pane, 0, png.getvalue())
        assert not bank_sprite_matches(frame, pane, 2, png.getvalue())


@pytest.mark.parametrize("scale", [50, 100])
def test_bank_category_detection_is_scoped_to_its_own_pane(scale):
    panes = [BankPane((2 * scale, scale), (2 * scale, 2 * scale), scale),
             BankPane((7 * scale, scale), (7 * scale, 2 * scale), scale)]
    image = np.zeros((6 * scale, 10 * scale, 3), dtype=np.uint8)
    for pane, selected in zip(panes, (0, 1)):
        x, y = round(pane.slot[0] - .87 * scale), round(pane.search[1] + (.10 + .62 * selected) * scale)
        radius = round(.25 * scale)
        image[y-radius:y+radius, x-radius:x+radius] = (120, 139, 34)
    assert bank_category_tabs(image, panes[0]) == (True, (round(1.13 * scale), round(1.10 * scale)))
    assert bank_category_tabs(image, panes[1]) == (False, (round(6.13 * scale), round(1.10 * scale)))


def test_deposits_rank_by_pods_and_reserve_across_duplicate_stacks():
    inventory = {"observed": True, "objects": [
        {"uid": 11, "gid": 1, "position": 63, "quantity": 8, "weight": 4, "category_id": 2},
        {"uid": 12, "gid": 1, "position": 63, "quantity": 5, "weight": 4, "category_id": 2},
        {"uid": 21, "gid": 2, "position": 63, "quantity": 3, "weight": 10, "category_id": 2},
        {"uid": 31, "gid": 3, "position": 63, "quantity": 1, "weight": 100, "category_id": 1},
        {"uid": 32, "gid": 3, "position": 1, "quantity": 1, "weight": 100, "category_id": 2},
    ]}
    rows = bank_deposits(inventory, {"all_resources": True}, {1: 6})
    assert [(row["uid"], row["quantity"], row["pods_freed"]) for row in rows] == [(21, 3, 30), (11, 7, 28)]
    rows = bank_deposits(inventory, {"items": [{"item_id": 1, "quantity": 2}]}, {1: 6})
    assert len(rows) == 1 and rows[0]["quantity"] == 2
    assert bank_deposits({}, {"all_items": True}, {}) == []


def test_reservations_follow_recipe_dependencies_and_keep_current_gathering_target():
    workflow = make_workflow("Craft", [
        {"type": "gather", "items": [{"item_id": 5, "quantity": 10}]},
        {"type": "craft", "item_id": 10, "quantity": 3},
        {"type": "craft", "item_id": 20, "quantity": 2},
    ])
    workflow["steps"][1]["crafted"] = 1
    recipes = {10: {"ingredients": [{"gid": 5, "quantity": 2}]},
               20: {"ingredients": [{"gid": 10, "quantity": 2}, {"gid": 5, "quantity": 1}]}}
    assert workflow_reservations(workflow, recipes.get) == {5: 10, 10: 2}
    workflow["current_index"] = 1
    assert workflow_reservations(workflow, recipes.get) == {5: 6, 10: 2}


def test_incarnam_itinerary_uses_recorded_portal_and_graph_return():
    route = astrub_bank_itinerary(WorldRouteProvider(), 154010883, 1, from_incarnam=True)
    assert [leg["map_id"] for leg in route["outbound"]] == [153880835, 192416776, 192415750]
    assert route["outbound"][1]["npc"] == "Portail vers Astrub"
    assert route["return"][0]["map_id"] == 154010883 and route["return"][0]["target_zone_id"] == 1
    assert route["map_hops"] == 24


@pytest.mark.parametrize(("direction", "bag_after", "bank_after"), [("deposit", 8, 7), ("withdraw", 12, 3)])
def test_transfer_requires_both_exact_deltas_and_a_fresh_bank_update(direction, bag_after, bank_after):
    def bag(quantity):
        return {"observed": True, "objects": [{"gid": 5, "quantity": quantity, "position": 63}]}

    def bank(quantity, offset=4):
        return {"kind": "bank", "items_observed": True, "opened_offset": 1, "last_item_offset": offset,
                "objects": [{"gid": 5, "quantity": quantity}]}

    checkpoint = bank_transfer_checkpoint({"item_id": 5, "quantity": 2}, bag(10), bank(5), direction=direction)
    assert not bank_transfer_confirmed(checkpoint, bag(bag_after), bank(bank_after, offset=3))
    assert not bank_transfer_confirmed(checkpoint, bag(10), bank(bank_after, offset=6))
    assert not bank_transfer_confirmed(checkpoint, bag(bag_after), bank(5, offset=6))
    assert not bank_transfer_confirmed(checkpoint, bag(bag_after), {**bank(bank_after, offset=6), "opened_offset": 2})
    assert bank_transfer_confirmed(checkpoint, bag(bag_after), bank(bank_after, offset=6))
    assert bank_stock({"kind": "chest", "items_observed": True}) is None


def test_withdrawal_respects_live_stock_and_pods_after_a_reload():
    trip = {"direction": "withdraw", "targets": {"5": 8}}
    bag = {"observed": True, "weight": 94, "weight_max": 100, "objects": [
        {"gid": 5, "quantity": 3, "position": 63},
    ]}
    bank = {"kind": "bank", "items_observed": True, "objects": [{"uid": 8, "gid": 5, "quantity": 12}]}
    transfers = bank_candidates(trip, bag, bank, lambda _: {"name": "Wheat", "weight": 2})
    assert [(row["item_id"], row["quantity"]) for row in transfers] == [(5, 3)]
    assert pods_threshold_reached(bag, 94) and not pods_threshold_reached(bag, 95)


def test_selected_deposit_cap_does_not_reset_after_a_confirmed_transfer():
    trip = {"direction": "deposit", "policy": {"items": [{"item_id": 5, "quantity": 4}]},
            "confirmed": [{"item_id": 5, "quantity": 3}], "reserved": {"5": 1}}
    bag = {"observed": True, "objects": [{"uid": 7, "gid": 5, "quantity": 12, "position": 63, "weight": 2}]}
    assert bank_candidates(trip, bag, {}, None)[0]["quantity"] == 1


@pytest.mark.parametrize("automatic", [False, True])
def test_incarnam_bank_detour_waits_for_exact_transfer_and_returns_to_saved_cell(automatic):
    from dofus_brain.world.state import Actor

    hub = object.__new__(Hub)
    hub._agent_goal_store = SimpleNamespace(save=lambda _: None)
    hub._map_assets = SimpleNamespace(linked_zone=lambda _map, _cell: 1)
    hub._world_routes = WorldRouteProvider()
    hub._game_data = SimpleNamespace(recipe_info=lambda _: None, item_info=lambda _: {"name": "Wheat", "weight": 2})
    hub.action_status_payload = lambda: {"idle": True}
    calls = []

    def queue(action, coro, detail, expected):
        coro.close()
        calls.append((action, expected.copy()))

    hub._queue_native_ui_action = queue
    hub.start_world_navigation = lambda target, zone, *, native: calls.append(
        ("navigate", target, zone, native)) or {"sent": True}
    plan = make_workflow("Bank", [{"type": "bank", "items": [{"item_id": 5, "quantity": 2}]}])
    run = AgentGoalRun(0, "Continue questing" if automatic else "Bank",
                       job_kind="questing", job_spec={} if automatic else {"workflow": plan})
    run.set_state("running")
    hub._agent_goals = {0: run}
    origin_map, origin_cell = 154010883, 200
    inventory = {"observed": True, "kamas": 20, "weight": 96, "weight_max": 100, "objects": [
        {"uid": 7, "gid": 5, "name": "Wheat", "position": 63, "quantity": 10, "weight": 2, "category_id": 2},
    ]}
    result = {"map_id": origin_map, "map_position": {"area_name": "Incarnam"},
              "character": {"entity_id": 12, "cell": origin_cell}, "inventory": inventory, "flow": {"client_port": 9000}}
    hub._selected_result = lambda: result
    hub._farm_world_changed = lambda *_: False
    state = WorldState.from_scan(result)
    if automatic:
        assert not automatic_bank_needed({**inventory, "weight": 95})
        assert not automatic_bank_needed({**inventory, "observed": False})
        assert automatic_bank_needed(inventory)
        quests = [{"objectives": [{"type_id": 3, "protocol_observed": True,
                                   "parameters": {"parameter1": 5, "parameter2": 8}}]}]
        reserved = quest_bank_reservations(quests, {})
        assert asyncio.run(hub._start_workflow_bank(run, result, state, policy=automatic_bank_policy(inventory, reserved),
                                                     threshold=50))
    else:
        assert asyncio.run(hub._advance_workflow(run, result, state))
    assert calls[-1] == ("navigate", INCARNAM_EXIT_MAP, None, True)

    def advance(map_id, cell=300, actor=None, dialog=None, storage=None):
        result.update(map_id=map_id, character={"entity_id": 12, "cell": cell}, dialog=dialog, storage=storage)
        current = WorldState.from_scan(result)
        if actor is not None:
            current.actors[actor.id] = actor
        run.set_state("running")
        return hub._advance_workflow_bank(run, result, current)

    assert advance(INCARNAM_EXIT_MAP, actor=Actor(-1, "npc", name="Portail vers Astrub", cell=25))
    assert calls[-1] == ("bank_talk", {"bank_dialog_actor": -1, "map_id": ASTRUB_PORTAL_MAP})
    assert advance(ASTRUB_PORTAL_MAP, dialog={"message_id": 30636, "options": []})
    assert calls[-1] == ("bank_portal_welcome_close", {"dialog": "closed"})
    assert advance(ASTRUB_PORTAL_MAP)
    assert calls[-1] == ("navigate", ASTRUB_BANK_MAP, None, True)
    assert advance(ASTRUB_BANK_MAP, actor=Actor(-2, "npc", name="Essiac d'Engrape", cell=26))
    assert calls[-1] == ("bank_talk", {"bank_dialog_actor": -2})
    dialog = {"npc_name": "Essiac d'Engrape", "actor_id": -2, "message_id": 48366,
              "options": [{"reply_id": 64361, "text": "Consulter son coffre personnel."}]}
    with pytest.raises(ValueError, match="exceeds the available kamas"):
        advance(ASTRUB_BANK_MAP, dialog={**dialog, "params": ["21"]})
    assert calls[-1] == ("bank_talk", {"bank_dialog_actor": -2})
    assert advance(ASTRUB_BANK_MAP, dialog={**dialog, "params": ["20"]})
    assert calls[-1] == ("bank_open", {"storage": "bank"})
    storage = {"kind": "bank", "opened_offset": 1, "last_item_offset": 2, "items_observed": True, "objects": []}
    assert advance(ASTRUB_BANK_MAP, storage=storage)
    transfer = run.job_spec["bank_trip"]["pending_transfer"]
    transfer["issued"] = True
    pending = NativePendingAction("bank_transfer", {"bank_transfer": transfer}, {})
    assert not Hub._native_pending_transition(pending, result, WorldState.from_scan(result))
    assert not run.job_spec["bank_trip"]["confirmed"]

    # Persisted trip can reconcile an exact later acknowledgement without a repeat.
    run.job_spec["bank_trip"] = json.loads(json.dumps(run.job_spec["bank_trip"]))
    inventory["objects"][0]["quantity"] = 8
    storage.update(last_item_offset=3, objects=[{"uid": 9, "gid": 5, "quantity": 2}])
    assert Hub._native_pending_transition(pending, result, WorldState.from_scan(result))
    assert advance(ASTRUB_BANK_MAP, storage=storage)
    assert calls[-1] == ("bank_close", {"storage": "closed"})
    assert advance(ASTRUB_BANK_MAP)
    assert calls[-1] == ("navigate", origin_map, 1, True)
    assert advance(origin_map)
    assert calls[-1] == ("bank_return_cell", {"character_cell": origin_cell})
    assert not advance(origin_map, origin_cell)
    assert "bank_trip" not in run.job_spec
    assert run.job_spec["last_bank_trip"]["confirmed"][0]["quantity"] == 2
    if not automatic:
        assert next_work_step(plan, inventory) is None
        assert plan["steps"][0]["progress"]["confirmed"][0]["quantity"] == 2


def _panes():
    return [OcrLine("Coffre", (371, 221, 426, 235)), OcrLine("Inventaire", (710, 221, 799, 235)),
            OcrLine("Recherche", (316, 253, 366, 261)), OcrLine("Recherche", (672, 253, 722, 261)),
            OcrLine("Aucun tri", (314, 276, 360, 285)), OcrLine("Aucun tri", (670, 276, 714, 285))]


def test_bank_perception_rejects_the_search_text_and_requires_exact_popup_quantity():
    panes = bank_panes(_panes())
    assert 655 < panes["bag"].slot[0] < 695 and 301 < panes["bag"].slot[1] < 342
    before = _panes() + [OcrLine("Blé", (672, 254, 689, 262))]
    assert not bank_item_visible(before, [], "Blé", panes["bag"])
    tooltip = OcrLine("Blé", (675, 755, 697, 767))
    assert bank_item_visible(before + [tooltip], before, "Blé", panes["bag"])
    assert not bank_item_visible(before + [tooltip], before + [tooltip], "Blé", panes["bag"])
    wrapped = [OcrLine("Pétale de Tournesol", (675, 755, 787, 767)),
               OcrLine("Sauvage", (675, 771, 724, 783))]
    assert bank_item_visible(before + wrapped, before, "Pétale de Tournesol Sauvage", panes["bag"])
    assert not bank_item_visible(before + wrapped, before + wrapped, "Pétale de Tournesol Sauvage", panes["bag"])
    separated = [wrapped[0], OcrLine("Sauvage", (600, 771, 649, 783))]
    assert not bank_item_visible(before + separated, before, "Pétale de Tournesol Sauvage", panes["bag"])
    pop = [OcrLine("Quantité à transférer", (490, 400, 659, 420)),
           OcrLine("2", (566, 436, 578, 452)), OcrLine("Valider", (542, 472, 599, 488))]
    assert bank_quantity_dialog(pop, panes["bag"]) == ((572, 444), (570.5, 480), 2)
    assert bank_quantity_dialog(pop + [OcrLine("5", (625, 436, 636, 452))], panes["bag"]) is None


@pytest.mark.parametrize("max_label", ["MAX", "MAK", "MAК"])
@pytest.mark.parametrize("confirm_label", ["VALIDER", "WALIDER"])
def test_bank_perception_recognizes_live_compact_quantity_popup(max_label, confirm_label):
    controls = [OcrLine("MIN", (459, 667, 499, 684)), OcrLine(max_label, (630, 667, 677, 684)),
                OcrLine(confirm_label, (700, 667, 788, 687))]
    pane = bank_panes(_panes())["bag"]
    retina_pane = type(pane)(pane.search, pane.slot, 2 * pane.scale)
    assert compact_bank_quantity_controls(controls, retina_pane) == ((564.5, 675.5), (744, 677.0), (499, 656, 630, 694))
    assert compact_bank_quantity_controls(controls[1:], retina_pane) is None


def test_bank_perception_handles_search_text_persisting_on_reopen():
    heading_bank, heading_bag, search_bank, _, sort_bank, _ = _panes()
    panes = bank_panes([heading_bank, heading_bag, search_bank, sort_bank])
    assert panes["bag"].search[0] - panes["bank"].search[0] == 356
    assert panes["bag"].slot[1] == panes["bank"].slot[1]


def test_filtered_inventory_uses_the_search_field_edge_to_anchor_slots():
    heading_bank, heading_bag, search_bank, _, sort_bank, sort_bag = _panes()
    search = OcrLine("Q Fleur de Pissenlit Diabolique", (672, 253, 832, 261))
    panes = bank_panes([heading_bank, heading_bag, search_bank, sort_bank, sort_bag, search],
                      search_text="Fleur de Pissenlit Diabolique")
    assert panes["bag"].slot == bank_panes(_panes())["bag"].slot


@pytest.mark.parametrize("icons_match", [True, False])
def test_native_bank_batch_uses_only_exact_selection_and_requires_all_receipts(monkeypatch, icons_match):
    async def no_sleep(_):
        pass

    monkeypatch.setattr(asyncio, "sleep", no_sleep)
    hub = object.__new__(Hub)
    hub._require_live_native_ui = lambda: None
    hub._active_profile_id = "character"
    hub._profile_processes = {}
    hub.account_manager = SimpleNamespace(active_account_id=0)
    hub._agent_goal_store = SimpleNamespace(save=lambda _: None)
    frame = SimpleNamespace(image=SimpleNamespace(shape=(1000, 1200, 3)), scale=1)
    layout = _panes()
    pane = bank_panes(layout)["bag"]
    x, y = pane.slot
    scale = pane.scale
    selection = OcrLine("Sélectionnés: 2", (x + 2.5 * scale, y + 6.8 * scale, x + 3.8 * scale, y + 7 * scale))
    with_anchor = OcrLine("Sélectionnés: 3", selection.box)
    command = OcrLine("Transférer la sélection", (x + 4 * scale, y + 8 * scale, x + 6 * scale, y + 8.2 * scale))
    bag = {"observed": True, "objects": [
        {"gid": 5, "uid": 7, "name": "Blé", "quantity": 10, "position": 63, "weight": 4, "icon_id": 60},
        {"gid": 6, "uid": 8, "name": "Orge", "quantity": 9, "position": 63, "weight": 1, "icon_id": 61},
    ]}
    bank = {"kind": "bank", "items_observed": True, "opened_offset": 1, "last_item_offset": 2, "objects": []}
    items = visible_bank_batch(bank_deposits(bag, {"all_items": True}, {}), bag)
    transfer = {"direction": "deposit", "bank_opened_offset": 1, "bank_item_offset": 2, "client_port": 9000,
                "items": [bank_transfer_checkpoint(item, bag, bank, direction="deposit") for item in items]}
    reads = iter([layout, layout, layout + [with_anchor], layout + [selection], [], layout + [selection, command]])
    hub._bank_icon_png = lambda _: b"icon"
    monkeypatch.setattr("dofus_brain.perception.bank.bank_category_tabs", lambda *_: (True, None))
    monkeypatch.setattr("dofus_brain.perception.bank.bank_sprite_matches", lambda *_: icons_match)
    monkeypatch.setattr("dofus_brain.perception.bank.bank_footer_crop", lambda *_: None)
    monkeypatch.setattr("dofus_brain.perception.bank.bank_transfer_menu_crop", lambda *_: (frame.image, 0, 0))
    hub.agent = SimpleNamespace(ctl=SimpleNamespace(capture=lambda: frame),
                                perceiver=SimpleNamespace(ocr=SimpleNamespace(recognize=lambda _: next(reads))))
    run = AgentGoalRun(0, "Bank", job_spec={"bank_trip": {"character_id": 12}})
    run.set_state("waiting_confirmation")
    hub._agent_goals = {0: run}
    hub._selected_result = lambda: {"map_id": ASTRUB_BANK_MAP, "character": {"entity_id": 12},
                                    "inventory": bag, "storage": bank, "flow": {"client_port": 9000}}
    actions = []

    async def execute(action):
        actions.append(action)
        return True

    hub._execute_profile_action = execute
    if not icons_match:
        with pytest.raises(ValueError, match="visible icons"):
            asyncio.run(hub._send_bank_transfer(run, transfer))
        assert actions == []
        assert not transfer.get("issued")
        return
    asyncio.run(hub._send_bank_transfer(run, transfer))
    assert transfer["issued"]
    assert sum(action.get("modifiers") == ["ctrl"] for action in actions) == 3
    assert actions[-1]["x"] == (command.box[0] + command.box[2]) / 2
    assert not bank_transfer_confirmed(transfer, {**bag, "objects": [bag["objects"][1]]},
                                       {**bank, "last_item_offset": 3, "objects": [bag["objects"][0]]})
    assert bank_transfer_confirmed(transfer, {**bag, "objects": []},
                                   {**bank, "last_item_offset": 3, "objects": bag["objects"]})


@pytest.mark.parametrize(("tooltip_found", "quantity", "initially_occluded"),
                         [(True, 2, False), (False, 2, False), (True, 1, False), (True, 2, True), (True, 10, False)])
def test_native_bank_transfer_requires_verified_tooltip_and_quantity(monkeypatch, tooltip_found, quantity, initially_occluded):
    async def no_sleep(_):
        pass

    monkeypatch.setattr(asyncio, "sleep", no_sleep)
    monkeypatch.setattr("dofus_brain.perception.bank.bank_category_tabs", lambda *_: (True, None))
    hub = object.__new__(Hub)
    hub._require_live_native_ui = lambda: None
    hub._active_profile_id = "character"
    hub._profile_processes = {}
    hub.account_manager = SimpleNamespace(active_account_id=0)
    hub._agent_goal_store = SimpleNamespace(save=lambda _: None)
    frame = SimpleNamespace(image=SimpleNamespace(shape=(1000, 1200, 3)), scale=1)
    layout = _panes()
    tooltip = [OcrLine("Blé", (737, 320, 754, 334))] if tooltip_found else []
    pop = [OcrLine("Quantité à transférer", (490, 400, 659, 420)), OcrLine("10", (566, 436, 578, 452)),
           OcrLine("Valider", (542, 472, 599, 488))]
    entered = [pop[0], OcrLine("2", (566, 436, 578, 452)), pop[2]]
    occluded = [layout[1:]] * 2 if initially_occluded else []
    reads = iter(occluded + ([layout, layout, layout, layout + tooltip, pop, entered] if tooltip_found else [layout] * 7))
    hub.agent = SimpleNamespace(ctl=SimpleNamespace(capture=lambda: frame),
                                perceiver=SimpleNamespace(ocr=SimpleNamespace(recognize=lambda _: next(reads))))
    hub._allowed_ocr_image = lambda _: frame.image
    bag = {"observed": True, "objects": [{"gid": 5, "uid": 7, "name": "Blé", "quantity": 10, "position": 63}]}
    bank = {"kind": "bank", "items_observed": True, "opened_offset": 1, "last_item_offset": 2, "objects": []}
    transfer = bank_transfer_checkpoint({"item_id": 5, "uid": 7, "name": "Blé", "quantity": quantity, "stack_quantity": 10},
                                        bag, bank, direction="deposit")
    transfer["client_port"] = 9000
    run = AgentGoalRun(0, "Bank", job_spec={"bank_trip": {"character_id": 12}})
    run.set_state("waiting_confirmation")
    hub._agent_goals = {0: run}
    hub._selected_result = lambda: {"map_id": ASTRUB_BANK_MAP, "character": {"entity_id": 12},
                                    "inventory": bag, "storage": bank, "flow": {"client_port": 9000}}
    actions = []

    async def execute(action):
        actions.append(action)
        return True

    hub._execute_profile_action = execute
    if not tooltip_found:
        with pytest.raises(ValueError, match="tooltip"):
            asyncio.run(hub._send_bank_transfer(run, transfer))
        assert not any(action["kind"] == "drag" for action in actions)
        assert "issued" not in transfer
        return
    asyncio.run(hub._send_bank_transfer(run, transfer))
    if initially_occluded:
        assert actions[0]["kind"] == "move"
        assert (actions[0]["x"], actions[0]["y"]) == (600, 60)
        actions.pop(0)
    if quantity == 1:
        assert [action["kind"] for action in actions] == ["click", "key", "type", "move", "move", "click"]
        assert actions[-1]["double"] is True
        assert transfer["issued"]
        return
    if quantity == 10:
        assert [action["kind"] for action in actions] == ["click", "key", "type", "move", "move", "drag", "key"]
        assert actions[-1]["key"] == "enter"
        assert transfer["issued"]
        return
    assert [action["kind"] for action in actions] == ["click", "key", "type", "move", "move", "drag", "click", "key", "type", "click"]
    assert actions[5]["x"] == actions[4]["x"]
    assert actions[-2]["text"] == "2"
    assert transfer["issued"]
