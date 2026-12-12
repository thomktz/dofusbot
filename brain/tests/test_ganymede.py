import asyncio
import json
from types import SimpleNamespace

from dofus_brain.ganymede import guide_follower_actor, guide_interactive, guide_inventory_item, guide_npc_search, guide_pressure_gate, guide_reply, guide_starter, quest_guide, read_guide
from dofus_brain.guide_resolver import GuideResolver, guide_preparation_current
from dofus_brain.server import Hub
from dofus_brain.world.goal_runner import AgentGoalRun
from dofus_brain.world.guide_actions import guide_start_location
from dofus_brain.world.obstacles import observed_gate_states, observed_pressure_gates
from dofus_brain.world.state import WorldState


def page(*steps, guide_id=2):
    data = {"props": {"guide": {"id": guide_id, "name": "Guide principal", "steps": [
        {"order": index, "pos_x": 1, "pos_y": -23, "map": "Astrub", "web_text": markup}
        for index, markup in enumerate(steps, 1)
    ]}}}
    payload = json.dumps(data).replace("<", "\\u003c")
    return f'<script data-page="app" type="application/json">{payload}</script>'.encode()


def block(name, body, phase="in_progress"):
    return f'<div data-type="quest-block" questname="{name}" status="{phase}">{body}</div>'


def highlight(text):
    return f'<span style="color: rgb(255, 255, 0);">{text}</span>'


def test_post_fight_dialogue_uses_next_npc_at_the_same_stop():
    from dofus_brain.ganymede import guide_local_post_fight_actor

    guide = quest_guide(read_guide(page(block("Voyage", "<p>Parlez à Jules pour lancer un combat.</p>"
                                                       "<p>Une fois le combat terminé, parlez à Sylvain.</p>")), 2), "Voyage")
    previous = {"objective_id": 1, "map_id": 17, "protocol_observed": True, "reached": True}
    objective = {"objective_id": 2, "map_id": 17, "protocol_observed": True,
                 "description": "Parler au capitaine", "reached": False}
    quest = {"quest": "Voyage", "objectives": [previous, objective]}
    actors = {-20001: "Jules", -20002: "Sylvain"}
    assert guide_local_post_fight_actor(guide, quest, objective, 17, (1, -23), actors) == -20002
    previous["reached"] = False
    assert guide_local_post_fight_actor(guide, quest, objective, 17, (1, -23), actors) is None


def test_guide_discovery_follows_a_start_only_guides_link_before_using_its_excerpt():
    start = page(block("Voyage", '<p>Parlez à Jules.</p><p>Suite '
                       '<span data-type="guide-step" guideid="3" stepnumber="5">Guide</span></p>', "start"))
    continuation = page(block("Voyage", "<p>Parlez au Gardien Sylvain pour " +
                              highlight("Remettre le message") + ".</p>"), guide_id=3)
    guides = {2: read_guide(start, 2), 3: read_guide(continuation, 3)}
    resolver = GuideResolver(ganymede_ids=(2,))
    resolver.ganymede_guide = guides.get
    compiled = resolver.prepare_guide(17, "Voyage", preferred_guide_id=2)
    assert compiled["guide"]["url"].endswith("/3")
    instruction = compiled["guide"]["route"][0]["instructions"][0]
    assert instruction["npc"] == "gardien sylvain"
    assert instruction["replies"] == ["Remettre le message"]


def test_tagged_pickup_uses_its_guide_stop_and_indoor_context():
    from dofus_brain.ganymede import guide_item_pickup

    item = {"kind": "item", "game_id": 9, "name": "Un colis"}
    row = {"coords": [1, -3], "instructions": [
        {"phase": "in_progress", "text": "Entrez dans l'atelier.", "tags": []},
        {"phase": "in_progress", "text": "Cliquez sur le coffre pour obtenir le colis.", "tags": [item]},
    ]}
    pickup = guide_item_pickup({"route": [row]}, {9})
    assert pickup["coords"] == [1, -3]
    assert pickup["indoors"] is True
    assert pickup["target"] == "le coffre"
    assert guide_item_pickup({"route": [row, {**row, "coords": [2, -3]}]}, {9}) is None
    assert guide_item_pickup({"route": [row]}, {10}) is None


def test_mapless_reading_objective_uses_the_named_item_and_respects_map_criteria():
    from dofus_brain.ganymede import guide_inventory_item

    objective = {"objective_id": 1, "map_id": 0, "description": "Lire le parchemin traduit", "protocol_observed": True}
    guide = {"route": [{"coords": [7, -19], "instructions": [
        {"phase": "in_progress", "text": "Double cliquez sur le Parchemin traduit par Aisling."},
    ]}]}
    item = {"name": "Parchemin traduit par Aisling", "uid": 77, "position": 63}
    state = SimpleNamespace(map_id=18, coords=(4, -18), dialog=None,
                            inventory={"observed": True, "objects": [item]})
    assert guide_inventory_item(guide, state, objective) == item
    state.inventory["objects"] = [{**item, "criteria": "Pm=17"}]
    assert guide_inventory_item(guide, state, objective) is None


def test_tagged_monster_drop_binds_a_count_and_pluralized_live_objective():
    from dofus_brain.ganymede import guide_monster_drop

    guide = {"route": [{"instructions": [{"phase": "in_progress",
        "text": "Allez drop 3 Ceinture de Gargrouille à 100% sur les Gargrouille.", "tags": [
            {"kind": "item", "game_id": 19704, "name": "Ceinture de Gargrouille"},
            {"kind": "monster", "game_id": 498, "name": "Gargrouille"},
        ]}]}]}
    assert guide_monster_drop(guide, "Arracher 3 ceintures aux Gargrouilles") == {
        "item_id": 19704, "monster_id": 498, "quantity": 3, "monster": "Gargrouille"}
    assert guide_monster_drop(guide, "Récupérer une relique en combattant des spectres") is None


def test_timed_gate_requires_local_guide_and_closed_open_closed_protocol_sequence():
    raw = page(block("Passage", "<p>Placez-vous sur la dalle pour ouvrir la grille.</p>"))
    guide = quest_guide(read_guide(raw, 2), "Passage")
    assert guide_pressure_gate(guide, (1, -23))
    assert not guide_pressure_gate(guide, (1, -22))
    events = [
        {"kind": "map_snapshot", "map_id": 42, "offset": 10, "obstacles": [{"cell": 80, "closed": True}]},
        {"kind": "movement", "actor_id": 5, "end_cell": 92, "offset": 11},
        {"kind": "stated_update", "offset": 12, "elements": [{"cell": 80, "state": 1}]},
        {"kind": "obstacle_update", "offset": 13, "obstacles": [{"cell": 80, "closed": False}]},
        {"kind": "obstacle_update", "offset": 14, "obstacles": [{"cell": 80, "closed": True}]},
    ]
    assert observed_pressure_gates({"map_events": events}, 42, 5) == {(92, 80)}
    assert not observed_pressure_gates({"map_events": events[:-1]}, 42, 5)
    assert not observed_pressure_gates({"map_events": events}, 42, 6)
    assert observed_gate_states({"map_id": 42, "map_events": events[:-1]}) == {80: (False, 13)}
    assert observed_gate_states({"map_id": 42, "map_events": events}) == {80: (True, 14)}
    assert not observed_gate_states({"map_id": 43, "map_events": events})


def test_prepares_one_public_guide_for_multiple_quests_and_decodes_preparation():
    ingredient = '<span data-type="custom-tag" type="item" name="Blé" dofusdbid="289"><img src="wheat.png">Blé</span>'
    raw = page(block("Recette", f'<ul><li data-type="taskItem"><p>4 {ingredient} (18 pour tout le guide)</p></li></ul>', "setup"),
               block("Avis public", '<p>Cliquez sur le panneau ci-dessous puis sur Accepter.</p><img src="poster.png">', "start"))
    downloads = []
    resolver = GuideResolver(fetcher=lambda url: downloads.append(url) or raw, ganymede_ids=(2,))
    recipe = resolver.prepare_guide(100, "Recette")
    advertisement = resolver.prepare_guide(101, "Avis public")
    assert len(downloads) == 1
    assert guide_preparation_current(recipe, (2,))
    assert not guide_preparation_current(recipe, (2, 2747))
    material = recipe["guide"]["route"][0]["instructions"][0]
    assert material["tags"] == [{"kind": "item", "name": "Blé", "game_id": 289, "quantity": 4}]
    assert material["checklist"]
    assert guide_start_location(advertisement) == ("Astrub", (1, -23))
    starter = guide_starter(advertisement["guide"])
    assert starter["kind"] == "interactive"
    assert starter["target"] == "le panneau"
    assert starter["images"] == ["poster.png"]


def test_extracts_untagged_same_stop_approach_as_context():
    raw = page(block("Autre quête", "<p>Entrez dans la bibliothèque.</p>"),
               "<p>Entrez dans la mine puis allez à droite.</p>",
               block("Enquête", "<p>Parlez au Gardoa vétéran.</p>"))
    guide = quest_guide(read_guide(raw, 2), "Enquête")
    assert [row["step"] for row in guide["route"]] == [2, 3]
    assert guide["route"][0]["instructions"] == []
    assert "Entrez dans la mine" in guide["sections"][0]
    assert all("bibliothèque" not in text for text in guide["sections"])


def test_guide_turn_in_is_not_a_location_for_objectives_before_a_different_stop():
    from dofus_brain.ganymede import objective_walkthrough_sections

    raw = page(block("Enquête", "<p>Examinez la mine.</p>"),
               block("Enquête", "<p>Terminez la quête à la bibliothèque.</p>", "end"))
    parsed = read_guide(raw, 2)
    parsed["rows"][1]["coords"] = [5, -12]
    guide = quest_guide(parsed, "Enquête")
    current = {"objective_id": 1}
    next_objective = {"objective_id": 2, "map_id": 100}
    quest = {"all_objectives": [current, next_objective]}
    position = {100: {"x": 1, "y": -23}}.get
    assert objective_walkthrough_sections(guide, quest, 1, position) == [guide["sections"][0]]
    assert objective_walkthrough_sections(guide, quest, 2, position) == guide["sections"]


def test_active_objective_excludes_acceptance_only_stops_but_keeps_post_acceptance_actions():
    from dofus_brain.ganymede import objective_walkthrough_sections

    guide = {"sections": ["[1,1] Lancez la quête. Ensuite, allez en [2,1].",
                          "[3,1] Cliquez sur le coffre."], "route": [
        {"section_index": 0, "instructions": [{"phase": "start", "text": "Acceptez pour lancer la quête."}]},
        {"section_index": 1, "instructions": [{"phase": "start", "text": "Acceptez pour lancer la quête."},
                                               {"phase": "start", "text": "Cliquez sur le coffre."}]},
    ]}
    quest = {"objectives": [{"objective_id": 1}]}
    assert objective_walkthrough_sections(guide, quest, 1, lambda _: None) == guide["sections"][1:]


def test_named_npc_stop_follows_the_last_confirmed_position():
    from dofus_brain.ganymede import guide_npc_stop_after

    npc = {"phase": "in_progress", "npc": "rathrosk", "text": "Parlez à Rathrosk."}
    guide = {"route": [{"coords": [4, -19], "instructions": [npc]},
                       {"coords": [-1, -14], "instructions": []},
                       {"coords": [2, -10], "section_index": 2, "instructions": [npc]}]}
    objective = {"objective_id": 9, "description": "Retrouver Rathrosk dans le cimetière"}
    assert guide_npc_stop_after(guide, objective, {"x": -1, "y": -14})["coords"] == [2, -10]
    assert guide_npc_stop_after(guide, objective, {"x": -1, "y": -13}) is None


def test_quest_item_pickup_then_use_needs_the_same_item_in_the_bag():
    from dofus_brain.ganymede import guide_acquired_item

    tag = '<span data-type="custom-tag" type="item" name="Fée" dofusdbid="12">Fée</span>'
    raw = page(block("Enquête", f"<p>Cliquez sur la sacoche pour prendre la {tag}.</p>") +
               "<p>1 map en bas</p>",
               block("Enquête", f"<p>Double cliquez sur la {tag} dans vos objets de quêtes.</p>"))
    guide = quest_guide(read_guide(raw, 2), "Enquête")
    item = {"gid": 12, "uid": 34, "position": 63}
    inventory = {"observed": True, "objects": [item]}
    assert guide_acquired_item(guide, guide["sections"][0], inventory) == (item, "1 map en bas")
    assert guide_acquired_item(guide, guide["sections"][1], inventory) is None
    assert guide_acquired_item(guide, guide["sections"][0], {"observed": True, "objects": []}) is None


def test_guide_equipment_detour_requires_the_matching_dialogue_and_exit():
    from dofus_brain.ganymede import guide_equipment_detour

    tag = '<span data-type="custom-tag" type="item" name="Marteau" dofusdbid="12">Marteau</span>'
    talk = block("Enquête", f"<p>Parlez à Gardien pour {highlight('Proposer de l’aider')}.</p>")
    equipment = block("Enquête", f"<p>Cliquez sur le marteau au sol.</p><p>Équipez le {tag}.</p>")
    guide = quest_guide(read_guide(page(talk, "<p>Sortez de la mine.</p>", equipment), 2), "Enquête")
    assert guide_equipment_detour(guide, "Gardien", ["Proposer de l’aider."])["item_id"] == 12
    assert guide_equipment_detour(guide, "Gardien", ["S'en aller."]) is None
    indoors = quest_guide(read_guide(page(talk, equipment), 2), "Enquête")
    assert guide_equipment_detour(indoors, "Gardien", ["Proposer de l’aider."]) is None


def test_collection_handoff_requires_the_next_objectives_npc_and_coordinates():
    from dofus_brain.ganymede import guide_collection_handoff

    collect = {"objective_id": 1}
    deliver = {"objective_id": 2, "map_id": 12, "description": "Apporter les échantillons à Nibé Lulle"}
    destination = {"coords": [3, -21], "instructions": [{"npc": "nibe lulle"}]}
    guide = {"route": [{"coords": [10, -19], "instructions": [{"npc": "Feldz Paffe"}]}, destination]}
    quest = {"all_objectives": [collect, deliver]}

    def position(map_id):
        assert map_id == 12
        return {"x": 3, "y": -21}

    def npc_name(description):
        assert description == deliver["description"]
        return "Nibé Lulle"

    assert guide_collection_handoff(guide, quest, collect, position, npc_name) == {
        "map_id": 12, "npc": "Nibé Lulle", "objective_id": 2,
    }
    assert guide_collection_handoff({"route": guide["route"][:1]}, quest, collect, position, npc_name) is None


def test_collection_checks_the_quest_items_instead_of_the_materials_harvested():
    from dofus_brain.world.inventory_stock import ingredient_stock, refresh_requirements
    from dofus_brain.ganymede import guide_collection_checklist

    grain = '<span data-type="custom-tag" type="item" name="Échantillon de céréale contaminée" dofusdbid="12">Échantillon de céréale contaminée</span>'
    herb = '<span data-type="custom-tag" type="item" name="Échantillon de plante contaminée" dofusdbid="14">Échantillon de plante contaminée</span>'
    raw = page(block("Enquête", f"<p>1 {grain} sur du blé.</p><p>2 {herb} sur des orties.</p>") +
               "<p>Ensuite, allez en [3,-21]</p>")
    guide = quest_guide(read_guide(raw, 2), "Enquête")
    checklist = guide_collection_checklist(guide, "Prélever des échantillons contaminés")
    assert [(item["item_id"], item["target_quantity"]) for item in checklist] == [(12, 1), (14, 2)]
    refresh_requirements(checklist, ingredient_stock({"objects": [
        {"gid": 12, "quantity": 1}, {"gid": 14, "quantity": 1}, {"gid": 421, "quantity": 25}]}))
    assert [item["missing"] for item in checklist] == [0, 1]
    assert guide_collection_checklist(guide, "Aller voir Feldz Paffe") == []


def test_reply_requires_same_quest_stop_and_live_npc():
    raw = page(block("Another quest", f'<p>Parlez à Gardien pour {highlight("Donner la clé")}.</p>')
               + block("Mon enquête", f'<p>Reparlez lui pour {highlight("Demander où se cache...")}.</p>'))
    guide = quest_guide(read_guide(raw, 2), "Mon enquête")
    state = SimpleNamespace(coords=(1, -23), map_id=42)
    dialog = {"npc": "Gardien", "npc_id": 24}
    objective = {"type_id": 1, "map_id": 42, "parameters": {"parameter0": 24},
                 "parameter_labels": {"parameter0": "Gardien"}, "protocol_observed": True}
    other = {"reply_id": 8, "text": "Donner la clé."}
    expected = {"reply_id": 9, "text": "Demander où se cache la bête."}
    assert guide_reply(guide, state, dialog, [other, expected], objective=objective) == expected
    assert guide_reply(guide, state, dialog, [other], objective=objective) is None
    assert guide_reply(guide, state, {**dialog, "npc_id": 25}, [expected], objective=objective) is None
    assert guide_reply(guide, state, dialog, [expected], objective={**objective, "map_id": 43}) is None
    assert guide_reply(guide, state, dialog, [expected], objective={**objective, "reached": True}) is None
    ambiguous = {"reply_id": 10, "text": "Demander où se cache le coffre."}
    assert guide_reply(guide, state, dialog, [expected, ambiguous], objective=objective) is None


def test_starter_reply_keeps_the_npc_name_separate_from_the_previous_reply():
    raw = page(block("Another quest", f'<p>Parlez à Gardien et {highlight("Donner la clé")}.</p>')
               + block("Mon enquête", f'<p>Reparlez lui et {highlight("Demander où se cache...")}.</p>', phase="start"))
    guide = quest_guide(read_guide(raw, 2), "Mon enquête")
    instruction = guide["route"][0]["instructions"][0]
    assert instruction["npc"] == "gardien"
    state = SimpleNamespace(coords=(1, -23), map_id=42)
    dialog = {"npc": "Gardien", "npc_id": 24}
    expected = {"reply_id": 9, "text": "Demander où se cache la bête."}
    assert guide_reply(guide, state, dialog, [expected], starter=True) == expected
    instruction["npc"] = "gardien et donner la cle"
    assert guide_reply(guide, state, dialog, [expected], starter=True) == expected
    assert guide_reply(guide, state, {**dialog, "npc": "Autre"}, [expected], starter=True) is None


def test_guide_object_requires_unique_live_target_named_by_the_objective():
    raw = page(block("Voyage", "<p>Cliquez sur le Zaap pour l'examiner.</p>"))
    guide = quest_guide(read_guide(raw, 2), "Voyage")
    item = {"id": 13, "name": "Zaap", "cell": 400, "skill_instances": [{"skill_instance_uid": 12}]}
    payload = {"map_id": 42, "map_position": {"x": 1, "y": -23}, "interactives": [item]}
    objective = {"map_id": 42, "description": "Examiner le Zaap des pâturages"}
    assert guide_interactive(guide, WorldState.from_scan(payload), objective, set()) == 13
    assert guide_interactive(guide, WorldState.from_scan(payload), objective, {13}) is None
    assert guide_interactive(guide, WorldState.from_scan(payload), {**objective, "description": "Examiner la pierre"}, set()) is None
    payload["interactives"].append({**item, "id": 14})
    assert guide_interactive(guide, WorldState.from_scan(payload), objective, set()) is None


def test_short_item_use_objective_resolves_from_the_local_instruction_and_bag():
    guide = quest_guide(read_guide(page(block("Voyage", "<p>Double cliquez sur l'Eau bénite de Nistracolamus dans vos objets de quête.</p>")), 2), "Voyage")
    item = {"uid": 12, "position": 63, "name": "Eau bénite de Nistracolamus", "criteria": "Qo=17&Pm=42"}
    payload = {"map_id": 42, "map_position": {"x": 1, "y": -23},
               "inventory": {"observed": True, "objects": [item]}}
    objective = {"objective_id": 17, "map_id": 42, "protocol_observed": True,
                 "description": "Utiliser l’eau bénite"}
    state = WorldState.from_scan(payload)
    assert guide_inventory_item(guide, state, objective) == item
    assert guide_inventory_item(guide, state, {**objective, "objective_id": 18}) is None
    item["criteria"] = "Qo=17&(Pm=43|Pm=42|Pm=44)"
    assert guide_inventory_item(guide, state, objective) == item
    item["criteria"] = "(Qo=17&Pm=43)|(Qo=18&Pm=42)"
    assert guide_inventory_item(guide, state, objective) is None
    assert guide_inventory_item(guide, state, {**objective, "description": "Trouver l'eau bénite"}) is None
    assert guide_inventory_item(guide, state, {**objective, "reached": True}) is None
    payload["inventory"]["objects"].append({**item, "uid": 13})
    assert guide_inventory_item(guide, WorldState.from_scan(payload), objective) is None


def test_drink_objective_accepts_a_guide_item_with_the_exact_installed_use_criterion():
    guide = quest_guide(read_guide(page(block("Voyage", "<p>Double cliquez sur la Pinte de lait de bambou fermenté.</p>")), 2), "Voyage")
    item = {"uid": 12, "position": 63, "name": "Pinte de lait de bambou fermenté", "criteria": "Qo=17"}
    state = WorldState.from_scan({"map_id": 42, "map_position": {"x": 1, "y": -23},
                                  "inventory": {"observed": True, "objects": [item]}})
    objective = {"objective_id": 17, "map_id": 42, "protocol_observed": True,
                 "description": "Boire la bière pour ouvrir votre conscience aux esprits"}
    assert guide_inventory_item(guide, state, objective) == item
    assert guide_inventory_item(guide, state, {**objective, "objective_id": 18}) is None


def test_shared_guide_delivery_waits_for_confirmed_pickups_and_visits():
    from dofus_brain.ganymede import guide_prerequisite_before_delivery

    delivery = {"objective_id": 1, "type_id": 3, "map_id": 10, "protocol_observed": True,
                "parameters": {"parameter0": 4}, "parameter_labels": {"parameter0": "Lina"}}
    another_delivery = {**delivery, "objective_id": 2}
    visit = {"objective_id": 3, "type_id": 1, "protocol_observed": True,
             "parameter_labels": {"parameter0": "Jules"}}
    pickup = {"objective_id": 4, "type_id": 0, "protocol_observed": True,
              "description": "Voler du Jus de Cawotte râpée"}
    guide = {"route": [{"instructions": [{"quest": "Voyage", "phase": "in_progress", "npc": "Jules"}]},
                       {"instructions": [{"quest": "Voyage", "phase": "in_progress",
                                          "tags": [{"kind": "item", "name": "Jus de Cawotte râpée"}]}]},
                       {"instructions": [{"quest": "Voyage", "phase": "end", "npc": "Lina"}]}]}
    quest = {"quest": "Voyage", "objectives": [delivery], "all_objectives": [delivery, another_delivery, pickup, visit]}
    assert guide_prerequisite_before_delivery(guide, quest, delivery) is visit
    visit["reached"] = True
    assert guide_prerequisite_before_delivery(guide, quest, delivery) is pickup
    pickup["protocol_observed"] = False
    assert guide_prerequisite_before_delivery(guide, quest, delivery) is None


def test_combat_guide_binds_victory_target_and_summon_mechanics_to_one_stop():
    from dofus_brain.ganymede import guide_combat_rules

    guide = {"route": [{"coords": [1, -20], "instructions": [
        {"quest": "Voyage", "text": "Le but du combat est de tuer le Feu prophétique.",
         "tags": [{"kind": "monster", "name": "Feu prophétique", "game_id": 15}]},
        {"quest": "Voyage", "text": "Les flammes invoquées OS au CAC."},
        {"quest": "Voyage", "text": "Vous échangez de place avec une flamme si vous la tapez."}]}]}
    assert guide_combat_rules(guide, "Voyage", (1, -20)) == {
        "target": 15, "summon_melee_lethal": True, "summon_swaps_on_hit": True}
    assert guide_combat_rules(guide, "Voyage", (1, -21)) == {}


def test_current_local_talk_binds_guide_reply_before_later_exit():
    from dofus_brain.ganymede import guide_local_talk

    guide = {"route": [{"coords": [1, -20], "instructions": [
        {"phase": "end", "quest": "Voyage", "npc": "Lina",
         "text": "Parlez à Lina pour présenter vos excuses.", "replies": ["Présenter vos excuses."]},
        {"phase": "end", "quest": "Voyage", "text": "Sortez de la pièce."}]}]}
    actor = SimpleNamespace(id=-4, name="Lina", kind="npc", alive=True, cell=39, metadata={"npc_id": 41})
    state = SimpleNamespace(coords=(1, -20), map_id=12, actors={-4: actor})
    objective = {"objective_id": 17, "description": "Parler à l'esprit dans la pièce",
                 "map_id": 12, "protocol_observed": True}
    assert guide_local_talk(guide, state, objective, "Voyage")["reply"] == "Présenter vos excuses."
    assert guide_local_talk(guide, state, {**objective, "map_id": 14}, "Voyage") is None
    assert guide_local_talk(guide, state, {**objective, "description": "Sortir de la pièce"}, "Voyage") is None
    assert guide_local_talk(guide, state, objective, "Other quest") is None


def test_search_at_exact_objective_room_can_use_dialogue_after_connected_exit():
    from dofus_brain.ganymede import guide_local_talk

    guide = {"route": [{"coords": [23, -7], "instructions": [
        {"phase": "in_progress", "quest": "Voyage", "text": "Cliquez sur le tunnel pour sortir."},
        {"phase": "in_progress", "quest": "Voyage", "npc": "Wob", "text": "Parlez à Wob.", "replies": []},
    ]}]}
    actor = SimpleNamespace(id=-4, name="Wob", kind="npc", alive=True, cell=39, metadata={"npc_id": 41})
    state = SimpleNamespace(coords=(22, -7), map_id=12, actors={-4: actor})
    objective = {"objective_id": 17, "description": "Chercher le Wabbit enfermé dans les souterrains",
                 "map_id": 12, "protocol_observed": True}
    assert guide_local_talk(guide, state, objective, "Voyage") is None
    result = guide_local_talk(guide, state, objective, "Voyage", connected_rooms={(23, -7)})
    assert (result["name"], result["reply"]) == ("Wob", None)
    assert guide_local_talk(guide, state, {**objective, "map_id": 14}, "Voyage",
                            connected_rooms={(23, -7)}) is None


def test_follower_recruitment_resolves_the_npc_instead_of_an_item():
    guide = {"route": [{"coords": [1, -20], "instructions": [
        {"phase": "in_progress", "npc": "Lina",
         "text": "Parlez à Lina pour obtenir Lina en personnage suiveur."}]}]}
    actor = SimpleNamespace(id=-4, name="Lina", kind="npc", alive=True, cell=39, metadata={"npc_id": 41})
    state = SimpleNamespace(coords=(1, -20), map_id=12, dialog=None, actors={-4: actor})
    objective = {"description": "Prendre Lina avec vous", "map_id": 12, "protocol_observed": True}
    assert guide_follower_actor(guide, state, objective) is actor
    assert guide_follower_actor(guide, state, {**objective, "map_id": 14}) is None
    assert guide_follower_actor(guide, state, {**objective, "description": "Rejoindre Léon"}) is None


def test_referenced_gate_requires_a_matching_live_transition_for_the_active_quest():
    hub = object.__new__(Hub)
    edge = SimpleNamespace(id=12, direction=255, from_map_id=10, to_map_id=81, skill_id=184,
                           criterion="(Qa=24&Qo>30)", cell_id=94)
    hub._world_routes = SimpleNamespace(outgoing=lambda _: [edge])
    hub.world_route_payload = lambda target, _: {"steps": [{"id": 12}], "execution": {"ready": target == 81}}
    guide = {"route": [
        {"step": 5, "coords": [1, -8], "instructions": [
            {"phase": "in_progress", "text": "Cliquez sur la grille ci-dessous :"}]},
        {"step": 8, "coords": [1, -8], "instructions": [
            {"phase": "in_progress", "text": "Cliquez sur la grille comme à l'étape 5.",
             "references": [{"guide_id": 0, "step": 5}]}]},
    ]}
    item = {"id": 12, "cell": 94, "available": True,
            "skill_instances": [{"skill_id": 184, "skill_instance_uid": 10}]}
    result = {"map_id": 10, "map_position": {"x": 1, "y": -8}, "interactives": [item]}
    objective = {"objective_id": 31, "map_id": 10, "protocol_observed": True}
    step = hub._guide_referenced_quest_transition(24, objective, result, guide)
    assert step.intent.args == {"map_id": 81}
    assert hub._guide_referenced_quest_transition(23, objective, result, guide) is None
    hub.world_route_payload = lambda *_: {"found": False}
    blocked = hub._guide_referenced_quest_transition(24, objective, result, guide,
                                                    blocked_transition="10:81:94:12")
    assert blocked.state == "blocked_allowed_area" and blocked.intent is None
    item["available"] = False
    assert hub._guide_referenced_quest_transition(24, objective, result, guide) is None


def test_local_guide_entrance_uses_supported_branch_of_a_complex_live_gate():
    hub = object.__new__(Hub)
    edge = SimpleNamespace(id=12, direction=255, from_map_id=10, to_map_id=81, skill_id=184,
                           criterion="((Sc=705&OO=17)|(Qa=24&Qo>30)|Qf=24)", cell_id=94)
    hub._world_routes = SimpleNamespace(outgoing=lambda _: [edge])
    hub.world_route_payload = lambda target, _: {"steps": [{"id": 12}], "execution": {"ready": target == 81}}
    result = {"map_id": 10, "map_position": {"x": 1, "y": -8},
              "interactives": [{"id": 12, "cell": 94, "available": True,
                                "skill_instances": [{"skill_id": 184, "skill_instance_uid": 10}]}]}
    guide = {"route": [{"coords": [1, -8], "instructions": [
        {"phase": "in_progress", "text": "Entrez dans la cascade."}]}]}
    objective = {"objective_id": 31, "map_id": 10, "protocol_observed": True,
                 "type_id": 0, "description": "Entrer dans la grotte"}
    assert hub._guide_referenced_quest_transition(24, objective, result, guide).intent.args == {"map_id": 81}
    assert hub._guide_referenced_quest_transition(24, {**objective, "objective_id": 30}, result, guide) is None
    assert hub._guide_referenced_quest_transition(25, objective, result, guide) is None
    assert hub._guide_referenced_quest_transition(24, {**objective, "description": "Parler au garde"}, result, guide) is None


def test_quest_action_opens_live_gate_to_the_next_map_discovery_objective():
    hub = object.__new__(Hub)
    edge = SimpleNamespace(id=12, direction=255, from_map_id=10, to_map_id=81, skill_id=184,
                           criterion="(Qo>30&Qo<33)&(Qo>30&Qo<33)", cell_id=94)
    hub._world_routes = SimpleNamespace(outgoing=lambda _: [edge], quest_objective_transitions=lambda *_: [])
    hub.world_route_payload = lambda target, _: {"steps": [{"id": 12}], "execution": {"ready": target == 81}}
    item = {"id": 12, "cell": 94, "available": True,
            "skill_instances": [{"skill_id": 184, "skill_instance_uid": 10}]}
    result = {"map_id": 10, "interactives": [item]}
    objective = {"objective_id": 31, "map_id": 10, "protocol_observed": True, "type_id": 0}
    discovery = {"objective_id": 32, "map_id": 81, "type_id": 4}
    quest = {"quest_id": 24, "objectives": [objective], "all_objectives": [objective, discovery]}
    assert hub._quest_conditioned_transition_step(quest, objective, result).intent.args == {"map_id": 81}
    discovery["map_id"] = 82
    assert hub._quest_conditioned_transition_step(quest, objective, result) is None


def test_next_guide_dialogue_uses_the_first_npc_at_the_confirmed_onward_address():
    from dofus_brain.ganymede import guide_next_dialogue_after

    before = {"coords": [12, -21], "context": [{"text": "Ensuite allez en [3,-21][zaap:5,-18]"}]}
    after = {"coords": [3, -21], "instructions": [
        {"phase": "in_progress", "text": "Entrez dans la maison."},
        {"phase": "in_progress", "text": "Parlez à Nepra Lido.", "npc": "nepra lido",
         "replies": ["Annoncer venir pour un sérum..."]},
        {"phase": "in_progress", "text": "Parlez à Nibé Lulle.", "npc": "nibe lulle",
         "replies": ["Demander s'il lui reste du sérum."]},
    ]}
    guide = {"route": [before, after]}
    assert guide_next_dialogue_after(guide, {"x": 12, "y": -21}) == {
        "name": "nepra lido", "coords": [[3, -21]], "reply": "Annoncer venir pour un sérum...",
    }
    after["instructions"].insert(1, {"phase": "in_progress", "text": "Descendez dans le souterrain."})
    guide["route"].append({"coords": [12, -21], "context": []})
    assert guide_next_dialogue_after(guide, {"x": 12, "y": -21}) == {
        "name": "nepra lido", "coords": [[3, -21]], "reply": "Annoncer venir pour un sérum...",
        "descend": True,
    }
    after["instructions"].insert(1, {"phase": "in_progress", "text": "Récupérez un objet."})
    assert guide_next_dialogue_after(guide, {"x": 12, "y": -21}) is None


def test_missing_npc_named_ingredient_uses_guide_dialogue():
    from dofus_brain.ganymede import guide_ingredient_dialogue

    requirement = {"item_id": 23038, "resource": "Échantillon sanguin de Sel Dawa", "missing": 1}
    guide = {"route": [{"coords": [6, -18], "instructions": [
        {"phase": "in_progress", "npc": "sel dawa", "replies": ["Demander un peu de son sang"]},
    ]}]}
    resolve = lambda _: "Sel Dawa"
    assert guide_ingredient_dialogue(guide, [requirement], resolve) == {
        "name": "Sel Dawa", "coords": [(6, -18)], "reply": "Demander un peu de son sang", "item_id": 23038,
    }
    assert guide_ingredient_dialogue(guide, [{**requirement, "missing": 0}], resolve) is None


def test_named_npc_search_crosses_subareas_without_matching_an_overlapping_world():
    hub = object.__new__(Hub)
    run = AgentGoalRun(0, "Find the guide", job_kind="questing")
    guide = {"route": [{"coords": [1, -20], "instructions": [
        {"phase": "in_progress", "npc": "L’Éclaireur", "text": "Parlez à l’Éclaireur."}]}]}
    search = guide_npc_search(guide, "L'Eclaireur")
    assert search == {"name": "L'Eclaireur", "coords": [(1, -20)]}
    maps = {10: {"world_map": 1, "sub_area_id": 25},
            20: {"world_map": 1, "sub_area_id": 26, "x": 1, "y": -20},
            30: {"world_map": 2, "sub_area_id": 25, "x": 1, "y": -20}}
    hub._map_assets = SimpleNamespace(position=maps.get, positions_at=lambda *_: [(20, maps[20]), (30, maps[30])])
    hub.world_route_payload = lambda target, _: {
        "hops": 6 if target == 20 else 1, "execution": {"ready": True}, "steps": [{"criterion": ""}]}
    sent = []
    hub.execute_agent_intent = lambda action, args, _: sent.append((action, args)) or {"sent": True}
    hub._remember_goal_route = lambda *_: None
    result = {"map_id": 10, "map_position": {"sub_area_id": 25}}
    assert hub._advance_guide_npc_search(run, WorldState.from_scan(result), result, {**search, "checked_maps": []})
    assert sent == [("navigate_to_map", {"map_id": 20})]


def test_runner_dispatches_compiled_dialogue_without_model():
    async def scenario():
        hub = object.__new__(Hub)
        run = AgentGoalRun(0, "Mon enquête", job_kind="questing")
        hub._agent_goals = {0: run}
        hub.account_manager = SimpleNamespace(active_account_id=0)
        hub._agent_goal_store = SimpleNamespace(save=lambda run: None)
        hub._agent_llm_busy = set()
        hub.broadcast = lambda *args: None
        hub.agent_goal_payload = lambda account: {}
        hub._dialogue_plans = SimpleNamespace(choose=lambda **kwargs: None)
        hub._game_data = SimpleNamespace(quest_info=lambda ident: {})
        raw = page(block("Mon enquête", f'<p>Parlez à Gardien pour {highlight("Demander des nouvelles")}.</p>'))
        hub._guides = GuideResolver(fetcher=lambda url: raw, ganymede_ids=(2,))
        payload = {"map_id": 42, "map_position": {"x": 1, "y": -23}, "dialog": {
            "npc_name": "Gardien", "npc_id": 24, "actor_id": -20,
            "stages": [{"message_id": 500, "options": [
                {"reply_id": 8, "text": "Lui acheter une boisson."},
                {"reply_id": 9, "text": "Demander des nouvelles."},
            ]}],
        }}
        hub._selected_result = lambda: payload
        sent = []
        hub.execute_agent_intent = lambda action, args, reason: sent.append((action, args)) or {"sent": True}
        quest = {"quest_id": 100, "name": "Mon enquête", "objectives": [
            {"objective_id": 4, "description": "Aller voir Gardien", "protocol_observed": True,
             "map_id": 42, "type_id": 1, "parameters": {"parameter0": 24}, "parameter_labels": {"parameter0": "Gardien"}},
        ]}
        assert await hub._resolve_agent_dialogue_mode(0, run, WorldState.from_scan(payload), [quest], None)
        assert sent == [("choose_dialogue_reply", {"reply_id": 9})]
        assert run.state == "waiting_confirmation"
        assert "Ganymède" in run.last_action["reason"]

    asyncio.run(scenario())
def test_confirmed_guide_stop_leads_to_its_next_teleport_and_arrival_action():
    from types import SimpleNamespace

    from dofus_brain.ganymede import guide_next_interactive_stop

    guide = {"route": [
        {"coords": [-3, -15], "context": [{"text": "Ensuite, allez en [-2,-18]"}]},
        {"coords": [-2, -18], "section_index": 1, "instructions": [
            {"text": "Cliquez sur le livre dans la tente."},
            {"text": "Une fois téléporté, parlez à Fée Brèze."},
        ]}, {"coords": [0, -25]},
    ]}
    maps = {10: {"x": -3, "y": -15}}
    edge = SimpleNamespace(direction=255, skill_id=184, criterion="", to_map_id=21)

    def resolve(current):
        return guide_next_interactive_stop(guide, {"objective_id": 14132}, 10, current, maps.get,
                                   lambda *_: [(20, {}), (21, {})], lambda mid: [edge] if mid == 20 else [])

    assert resolve(30)["destination_map_id"] == 20
    assert resolve(20)["destination_map_id"] == 21
    assert resolve(21)["arrival_walkthrough"] == ["Une fois téléporté, parlez à Fée Brèze."]
    guide["route"][1]["instructions"] = [{"text": "Cliquez sur la souche."}]
    stop = guide_next_interactive_stop(guide, {"objective_id": 14132}, 10, 30, maps.get,
                                       lambda *_: [(20, {})], lambda _: [])
    assert stop["destination_map_id"] == 20
    assert stop["arrival_walkthrough"] == ["Cliquez sur la souche."]
    guide["route"][0]["context"] = []
    assert resolve(30) is None


def test_collection_stops_precede_the_matching_turn_in():
    from dofus_brain.ganymede import collection_before_turn_in

    delivery = {"type_id": 3, "objective_id": 1, "protocol_pending": True,
                "parameter_labels": {"parameter0": "Lilou la Lenalde"}}
    last = {"type_id": 0, "objective_id": 2, "protocol_pending": True, "coords": {"x": 24, "y": -10}}
    first = {**last, "objective_id": 3, "coords": {"x": 24, "y": -6}}
    guide = {"route": [
        {"coords": [24, -6], "instructions": [{"phase": "in_progress", "text": "Cliquez sur le tapis."}]},
        {"coords": [24, -10], "instructions": [{"phase": "in_progress", "text": "Cliquez sur le trou."}]},
        {"coords": [24, -3], "instructions": [{"phase": "end", "npc": "lilou la lenalde"}]},
    ]}
    assert collection_before_turn_in(guide, {"objectives": [delivery, last, first]}, 1) == first
    assert collection_before_turn_in({"route": guide["route"][:-1]}, {"objectives": [delivery, last, first]}, 1) is None


def test_explicit_any_except_rule_is_bound_to_matching_live_reply_and_stop():
    from dofus_brain.ganymede import guide_dialogue_exceptions

    guide = {"route": [{"step": 4, "coords": [-56, 0], "instructions": [
        {"text": "Première question : toutes les réponses sauf \"J’aime une autre couleur\"."}]}]}
    options = [{"reply_id": 3594, "text": "« J'aime une autre couleur. »"},
               {"reply_id": 3595, "text": "« Rouge ! »"}]
    assert guide_dialogue_exceptions(guide, (-56, 0), options) == {3594}
    assert not guide_dialogue_exceptions(guide, (-56, -1), options)
    assert not guide_dialogue_exceptions(guide, (-56, 0), options[1:])


def test_guide_reopens_only_the_local_npc_whose_dialogue_advanced_the_current_objective():
    from dofus_brain.ganymede import guide_dialogue_resume_actor
    from dofus_brain.world.state import Actor, WorldState

    state = WorldState(map_id=42, coords=(5, 6), actors={
        -20: Actor(-20, "npc", "River Warden", 52, metadata={"npc_id": 25}),
        -21: Actor(-21, "npc", "Fisher", 53, metadata={"npc_id": 26}),
    })
    guide = {"route": [{"coords": [5, 6], "instructions": [{"npc": "river warden"}]}]}
    quest = {"quest_id": 6, "step_id": 7}
    objective = {"objective_id": 8, "map_id": 42, "protocol_observed": True}
    attempt = {"map_id": 42, "npc_id": 25, "progress": {**quest, "objectives": [objective]},
               "turns": [{"confirmed": True, "next_message_id": 11}]}
    assert guide_dialogue_resume_actor(guide, state, quest, objective, [attempt]).id == -20
    assert guide_dialogue_resume_actor(guide, state, quest, {**objective, "objective_id": 10}, [attempt]) is None
    assert guide_dialogue_resume_actor(guide, state, quest, objective, [{**attempt, "npc_id": 26}]) is None
