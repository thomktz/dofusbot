from dofus_brain.ocr.backends import OcrLine
from dofus_brain.perception.forgemagie import forge_equipment_slot, forge_rune_slots, forge_skill_option
from dofus_brain.world.forgemagie import forgemage_receipt, training_pair
from dofus_brain.world.ui_observation import roleplay_inactivity_region
from dofus_brain.world.workflows import make_workflow, next_work_step


def test_roleplay_inactivity_needs_the_client_closure_warning():
    title = {"text": "Inactivité", "box": [541, 432, 612, 445]}
    first = {"text": "Vous êtes resté inactif trop longtemps. Le jeu va se fermer", "box": [420, 460, 736, 474]}
    second = {"text": "automotiquement si vous ne donnez aucun signe d’activité.", "box": [417, 474, 738, 488]}
    region = roleplay_inactivity_region([title, first, second], 1153, 959)
    assert region is not None and region[1] == 488
    assert roleplay_inactivity_region([title, second], 1153, 959) is None


def test_forgemagie_menu_and_initiative_row_follow_observed_landmarks():
    menu = [OcrLine("Atelier Magique", (722, 506, 815, 519)),
            OcrLine("Sculptemager", (724, 525, 788, 538)),
            OcrLine("Forgemager", (722, 542, 776, 560))]
    assert forge_skill_option(menu, "Forgemager") == (749, 551)
    assert forge_skill_option(menu[1:], "Forgemager") is None
    panel = [OcrLine("Forgemager", (367, 221, 474, 240)), OcrLine("Reliquat : 0", (335, 257, 386, 268)),
             OcrLine("Pa", (653, 315, 669, 326)), OcrLine("Ra", (681, 315, 699, 326)),
             OcrLine("• 1 Initiative", (403, 401, 482, 414))]
    assert forge_equipment_slot(panel, "Forgemager") == (428.9, 262.5)
    assert forge_rune_slots(panel, "Initiative") == ((632, 407.5), (661, 407.5), (690, 407.5))
    assert not forge_rune_slots(panel, "Vitalité")
    panel[-1] = OcrLine("O Initiative", (403, 401, 482, 414))
    assert forge_rune_slots(panel, "Initiative") == ((632, 407.5), (661, 407.5), (690, 407.5))


def test_training_waits_for_the_target_level_not_a_single_rune_receipt():
    workflow = make_workflow("Train", [{"type": "forgemage_train", "skill_id": 113,
                                       "workshop_map_id": 123, "target_level": 10}])
    step = next_work_step(workflow, {})
    step.update(level=9, receipt={"xp_gained": 1})
    assert next_work_step(workflow, {}) is step
    step["level"] = 10
    assert next_work_step(workflow, {}) is None


def test_training_can_choose_to_craft_the_practice_item_from_the_bag():
    from types import SimpleNamespace

    tables = {"items": {10: {"typeId": 7, "level": 1}, 20: {"typeId": 7, "level": 1},
                        30: {"typeId": 78, "level": 1}},
              "effects": {118: {"characteristic": 5}}, "characteristics": {5: {"nameId": 99}},
              "skills": {1: {"parentJobId": 24, "levelMin": 1, "gatheredRessourceItem": 40}}}
    recipes = {20: {"job_id": 11, "level": 1, "ingredients": [{"gid": 40, "quantity": 2}]}}
    data = SimpleNamespace(_table=tables.__getitem__, _texts=lambda: {99: "Force"}, recipe_info=recipes.get,
                           item_effect_bounds={10: {118: 3}, 20: {118: 3}, 30: {118: 1}}.get)
    skill = {"modifiableItemTypeIds": [7]}
    bag = {"objects": [{"gid": 40, "position": 63, "quantity": 2}, {"gid": 30, "position": 63, "quantity": 6}]}
    assert training_pair(data, skill, bag, 1, {}, {11: 1}) == {
        "item_id": 20, "rune_id": 30, "characteristic": "Force", "craft_equipment": True}
    assert training_pair(data, skill, bag, 1, {}, {})["item_id"] == 10
    assert training_pair(data, skill, bag, 1, {"20:30": 3}, {11: 1})["item_id"] == 10
    bag["objects"].pop(0)
    assert training_pair(data, skill, bag, 1, {}, {11: 1, 24: 1})["craft_equipment"]


def test_one_rune_and_fresh_experience_are_required_to_complete_workflow():
    workflow = make_workflow("Forgemage", [{"type": "forgemage", "item_id": 12, "rune_id": 56, "skill_id": 113,
                                            "workshop_map_id": 123}])
    checkpoint = {"job_id": 44, "xp": 2, "offset": 100, "runes": 2, "rune_id": 56}
    live = {"inventory": {"observed": True, "objects": [{"gid": 56, "position": 63, "quantity": 1}]},
            "jobs": [{"job_id": 44, "xp": 2, "level": 1, "update_offset": 100}]}
    step = next_work_step(workflow, live["inventory"])
    assert forgemage_receipt(checkpoint, live) is None
    live["jobs"][0].update(xp=12, update_offset=110)
    step["receipt"] = forgemage_receipt(checkpoint, live)
    assert step["receipt"]["xp_gained"] == 10
    assert next_work_step(workflow, live["inventory"]) is None
    live["inventory"]["objects"][0]["quantity"] = 0
    assert forgemage_receipt(checkpoint, live) is None


def test_forgemagie_failure_is_confirmed_by_fresh_matching_equipment_result():
    from dofus_brain.network_scan_38 import parse_current_build

    packet = bytes.fromhex("121e0a1a12090a0408051006408c16120340d50720d3d69b01280130ad5410001801")
    result = parse_current_build([(800, "kgr", packet)], 850, 1).forgemage_result
    snapshot = {"inventory": {"observed": True, "objects": [{"gid": 7448, "position": 63, "quantity": 1}]},
                "jobs": [{"job_id": 44, "xp": 0, "level": 1, "update_offset": 100}], "forgemage_result": result}
    checkpoint = {"job_id": 44, "runes": 2, "rune_id": 7448, "xp": 0, "offset": 100,
                  "item_id": 10797, "item_uid": 2550611, "result_offset": 799}
    assert forgemage_receipt(checkpoint, snapshot)["outcome"] == "failed"
    assert forgemage_receipt({**checkpoint, "item_uid": 5}, snapshot) is None
    assert forgemage_receipt({**checkpoint, "result_offset": 800}, snapshot) is None
