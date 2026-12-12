import asyncio
from types import SimpleNamespace
import pytest

from dofus_brain.world.guide_actions import (interpret_guide, interpretation_key, local_guide_dialogues,
                                             matching_guide_location, named_guide_location, validate_interpretation)


def test_guide_location_keeps_the_coordinate_attached_to_the_matching_sentence():
    objective = {"objective_id": 14166, "description": "Suivre les traces de tomates"}
    sections = ["Discutez avec René Gossian en [3,-19].",
                "Suivez les traces de tomate jusqu’en [2,-17] pour retrouver les voleuses. "
                "Prévenez ensuite la milice en [1,-16]. Les traces continuent jusqu’en [7,-10]."]
    assert matching_guide_location(objective, sections)["coords"] == [2, -17]
    assert matching_guide_location(objective, [*sections, "Suivez les traces de tomates en [7,-10]."]) is None

    next_objective = {"objective_id": 14169, "description": "Suivre les traces en direction de l'entrée du Cloaque"}
    sections[-1] = ("Suivez les traces de tomate jusqu’en [2,-17]. "
                    "Prévenez le mercenaire d’Astrub en [1,-16]. "
                    "En suivant de nouveau les traces, vous arrivez jusqu’en [7,-10].")
    assert matching_guide_location(next_objective, sections) is None
    assert matching_guide_location(next_objective, sections, after_npc="Mercenaire d'Astrub")["coords"] == [7, -10]


def test_delivery_variant_requires_confirmed_collection_and_live_stock():
    from dofus_brain.world.guide_actions import confirmed_delivery_variants

    earlier = [{"description": "Récupérer du lailait de boufette", "protocol_observed": True, "reached": True}]
    bag = {"observed": True, "objects": [{"name": "Lailait de boufette", "quantity": 1},
                                         {"name": "Lailait", "quantity": 1}]}
    assert confirmed_delivery_variants(bag, earlier) == {"lailait", "lailait de boufette"}
    assert confirmed_delivery_variants({**bag, "observed": False}, earlier) == set()
    assert confirmed_delivery_variants(bag, [{**earlier[0], "reached": False}]) == set()


def test_same_name_npcs_require_an_identical_single_reply_when_templates_differ():
    from dofus_brain.server import Hub

    hub = Hub.__new__(Hub)
    catalog = {1: {11: "Défendre le village."}, 2: {22: "Défendre le village."}}
    hub._game_data = SimpleNamespace(npc_replies=catalog.__getitem__)
    actors = [SimpleNamespace(id=-1, metadata={"npc_id": 1}), SimpleNamespace(id=-2, metadata={"npc_id": 2})]
    assert hub._equivalent_guide_npc(actors) is actors[1]
    catalog[2][22] = "Acheter une potion."
    assert hub._equivalent_guide_npc(actors) is None


def test_local_guide_dialogues_preserve_npc_order_and_stop_at_other_coordinates():
    sections = ["Enter the tavern at [6,-18].",
                "Talk to the Tavernkeeper « Order a drink ». Then talk to the Historian « Ask about the relic ».",
                "Go to [2,-15] to speak to the Tavernkeeper « Report back »."]
    actors = {1: "Historian", 2: "Tavernkeeper"}
    assert local_guide_dialogues(sections, (6, -18), actors) == [(2, "Order a drink"), (1, "Ask about the relic")]


def test_local_guide_dialogues_follow_the_last_stop_in_a_mixed_paragraph():
    sections = ["Talk to the Tavernkeeper at [6,-18] and say « Pour a drink ». Then go to [4,-17].",
                "Talk to the Thug and choose « Intervene »."]
    actors = {1: "Thug", 2: "Tavernkeeper"}
    assert local_guide_dialogues(sections, (4, -17), actors) == [(1, "Intervene")]


def test_named_guide_location_rejects_conflicting_facts():
    sections = ["Talk to the Tavernkeeper at [6,-18].", "Find Camille Démouleur in [4,-17]."]
    assert named_guide_location("Camille Démouleur", 55, sections)["coords"] == [4, -17]
    assert named_guide_location("Camille Démouleur", 55, sections + ["Find Camille Démouleur at [1,-1]."]) is None


def test_interpretation_is_bound_to_live_objective_and_exact_source_coordinates():
    objectives = [{"objective_id": 1, "description": "Visit the lake", "map_id": 0,
                   "reached": False, "protocol_observed": True}]
    sections = ["Visit the lake at [-2,-2].", "An unrelated location [4,5]."]
    value = {"locations": [{"objective_id": 1, "section_index": 0}]}
    result = validate_interpretation(value, objectives, sections)
    assert result[0]["instruction"] == sections[0]
    assert result[0]["source"] == "model interpretation of guide"
    for invalid in ({"objective_id": 1, "section_index": 3},
                    {"objective_id": 2, "section_index": 0}):
        with pytest.raises(ValueError):
            validate_interpretation({"locations": [invalid]}, objectives, sections)


def test_model_sees_a_stop_with_both_a_current_and_an_onward_coordinate():
    objectives = [{"objective_id": 1, "description": "Collect contaminated samples", "map_id": 0,
                   "reached": False, "protocol_observed": True}]
    sections = ["[1,-21] Collect samples. Then bring them to [3,-21].", "[10,-19] Visit the quarry."]

    async def ask(account_id, prompt, **kwargs):
        assert sections[0] in prompt
        assert '"coordinates": [[1, -21], [3, -21]]' in prompt
        raw = {"locations": [{"objective_id": 1, "section_index": 0, "coords": [1, -21]}]}
        return SimpleNamespace(data=kwargs["validate"](raw))

    result = asyncio.run(interpret_guide(SimpleNamespace(chat_json=ask), 0,
                                         {"quest": "Example", "objectives": objectives}, sections))
    assert result[0]["coords"] == [1, -21]
    with pytest.raises(ValueError):
        validate_interpretation({"locations": [{"objective_id": 1, "section_index": 0, "coords": [10, -19]}]},
                                objectives, sections)


def test_model_matches_semantics_without_quest_specific_keyword_lists():
    objectives = [{"objective_id": 1, "description": "Visit the lakeside monument",
                   "map_id": 0, "reached": False, "protocol_observed": True}]
    sections = ["The Sacrier shrine stands beside the lake at [-2,-2]."]
    async def ask(account_id, prompt, **kwargs):
        assert "lakeside monument" in prompt and "Sacrier shrine" in prompt
        result = {"locations": [{"objective_id": 1, "section_index": 0}]}
        kwargs["validate"](result)
        return SimpleNamespace(data=result)
    result = asyncio.run(interpret_guide(SimpleNamespace(chat_json=ask), 0,
                                        {"quest": "Example", "objectives": objectives}, sections))
    assert result[0]["coords"] == [-2, -2]
    assert interpretation_key(1, objectives, sections) != interpretation_key(1, objectives, sections + ["new"])


def test_invalid_model_matches_do_not_discard_valid_evidence_or_crash():
    objectives = [{"objective_id": 10, "description": "Find the entrance", "map_id": 0,
                   "reached": False, "protocol_observed": True}]
    sections = ["Entrance at [4,1].", "Return at [0,-4]."]
    async def ask(account_id, prompt, **kwargs):
        schema = kwargs["schema"]["properties"]["locations"]["items"]["properties"]
        assert schema["objective_id"]["enum"] == [10]
        raw = {"locations": [{"objective_id": 99, "section_index": 0},
                             {"objective_id": 10, "section_index": 0},
                             {"objective_id": 10, "section_index": 1}]}
        return SimpleNamespace(data=kwargs["validate"](raw))
    result = asyncio.run(interpret_guide(SimpleNamespace(chat_json=ask), 0,
                                        {"quest": "Example", "objectives": objectives}, sections))
    assert len(result) == 1 and result[0]["coords"] == [4, 1]


def test_discovery_uses_named_following_indoor_objective_and_its_guide_entrance():
    from dofus_brain.world.guide_actions import discovery_destination_from_following_steps
    quest = {"objectives": [
        {"objective_id": 1, "type_id": 4, "map_id": 0, "reached": False, "protocol_observed": True},
        {"objective_id": 2, "map_id": 300, "parameter_labels": {}},
        {"objective_id": 3, "map_id": 300, "parameter_labels": {"parameter0": "Percy Klop"}},
        {"objective_id": 4, "map_id": 400, "parameter_labels": {"parameter0": "Capitaine"}},
    ]}
    sections = ["Le Tombeau de Percy Klop se trouve en [4,1].", "Retournez au Capitaine en [0,-4]."]
    positions = {200: {"x": 4, "y": 1, "world_map": 2}, 300: {"x": 4, "y": 0, "world_map": -1}}
    route = lambda a, b: {"steps": [{"from_map_id": 200, "to_map_id": 300}]}
    result = discovery_destination_from_following_steps(quest, sections, 100, positions.get, route)
    assert result["destination_map_id"] == 300 and result["coords"] == [4, 1]
    assert discovery_destination_from_following_steps(quest, [sections[1]], 100, positions.get, route) is None


def test_exploration_uses_matching_entrance_instead_of_later_building():
    from dofus_brain.world.guide_actions import discovery_destination_from_following_steps

    discovery = {"objective_id": 1, "type_id": 0, "map_id": 0, "protocol_observed": True,
                 "description": "Explorer la mine de la carrière"}
    quest = {"objectives": [discovery], "all_objectives": [discovery, {"objective_id": 2, "map_id": 400}]}
    positions = {200: {"x": 4, "y": 1, "world_map": 2}, 300: {"world_map": -1}, 400: {"world_map": -1}}

    def route(source, target):
        assert (source, target) == (100, 400)
        return {"steps": [{"from_map_id": 200, "to_map_id": 300}, {"from_map_id": 300, "to_map_id": 400}]}

    sections = ["[7,-19] Entrez dans la bibliothèque.", "[4,1] Entrez dans la mine puis allez à droite."]
    result = discovery_destination_from_following_steps(quest, sections, 100, positions.get, route)
    assert result["destination_map_id"] == 300 and result["coords"] == [4, 1]
    assert discovery_destination_from_following_steps(quest, sections[:1], 100, positions.get, route) is None


def test_exploration_resumes_on_the_verified_indoor_corridor():
    from dofus_brain.world.guide_actions import discovery_destination_from_following_steps

    discovery = {"objective_id": 1, "type_id": 0, "map_id": 0, "protocol_observed": True,
                 "description": "Explorer la mine de la carrière"}
    quest = {"objectives": [discovery], "all_objectives": [discovery, {"objective_id": 2, "map_id": 500}]}
    street = {"x": 4, "y": 1, "world_map": 2}
    positions = {200: street, **{mid: {"x": 4, "y": 1, "world_map": -1} for mid in (300, 400, 500, 600)}}

    def route(source, target):
        assert (source, target) == (200, 500)
        return {"steps": [{"from_map_id": a, "to_map_id": b} for a, b in ((200, 300), (300, 400), (400, 500))]}

    def positions_at(x, y):
        assert (x, y) == (4, 1)
        return list(positions.items())

    sections = ["[7,-19] Entrez dans la bibliothèque.", "[4,1] Entrez dans la mine puis allez à droite."]
    for current, expected in ((300, 400), (400, 500), (500, 500), (600, None)):
        result = discovery_destination_from_following_steps(
            quest, sections, current, positions.get, route, positions_at=positions_at)
        assert (result or {}).get("destination_map_id") == expected


def test_street_objective_can_continue_inside_the_guide_confirmed_building():
    from dofus_brain.world.guide_actions import discovery_destination_from_following_steps

    entrance = {"objective_id": 1, "type_id": 0, "map_id": 200, "protocol_observed": True,
                "description": "Entrer dans la maison pour voir le sage"}
    quest = {"objectives": [entrance], "all_objectives": [entrance, {"objective_id": 2, "map_id": 300}]}
    positions = {200: {"x": 4, "y": 1, "world_map": 1}, 300: {"x": 4, "y": 1, "world_map": -1},
                 400: {"x": 4, "y": 1, "world_map": -1}}
    sections = ["[4,1] Entrez dans la maison."]
    route = lambda a, b: {"steps": [{"from_map_id": a, "to_map_id": b}]}
    for current in (200, 300):
        bound = discovery_destination_from_following_steps(quest, sections, current, positions.get, route)
        assert bound["destination_map_id"] == 300
    assert discovery_destination_from_following_steps(quest, sections, 400, positions.get, route) is None


def test_same_named_npcs_require_game_data_for_the_guide_reply():
    from dofus_brain.world.guide_actions import local_guide_dialogues

    sections = ["[4,1] Parlez au gardien vétéran et « S'en aller »."]
    actors = {1: "Gardien vétéran", 2: "Gardien vétéran"}
    assert local_guide_dialogues(sections, (4, 1), actors) == []
    replies = {1: ["Entrer."], 2: ["S'en aller."]}
    assert local_guide_dialogues(sections, (4, 1), actors, known_replies=replies.get) == [(2, "S'en aller")]
    replies[1].append("S'en aller.")
    assert local_guide_dialogues(sections, (4, 1), actors, known_replies=replies.get) == [
        (1, "S'en aller"), (2, "S'en aller")]


def test_inside_continuation_inherits_entrance_at_the_same_guide_address():
    from dofus_brain.world.guide_actions import guide_location_traversal

    match = {"coords": [4, 1], "section_index": 1}
    next_step = "[4,1] Ensuite, toujours dans la mine, allez une salle plus loin."
    assert guide_location_traversal(match, ["[4,1] Entrez dans la mine.", next_step]) is not None
    assert guide_location_traversal(match, ["[4,2] Entrez dans la mine.", next_step]) is None
    assert guide_location_traversal(match, ["[4,1] Entrez dans la mairie.", next_step]) is None


def test_indoor_directions_use_the_confirmed_dialogue_room_and_previous_hop():
    from dofus_brain.world.guide_actions import confirmed_dialogue_route

    def edge(map_id, cell):
        return SimpleNamespace(to_map_id=map_id, cell_id=cell, criterion="")

    edges = {30: [edge(20, 200)], 20: [edge(30, 200), edge(40, 78), edge(50, 550)]}
    paths = {(10, 30): [20, 30], (10, 40): [20, 40]}
    attempt = {"map_id": 30, "npc_id": 9, "turns": [{"text": "S'en aller.", "confirmed": True}]}
    passage = "Parlez au Gardien vétéran et « S'en aller ». Ensuite, toujours dans la mine, allez 1 map en arrière 1 map en haut."
    def resolve(attempts):
        return confirmed_dialogue_route(10, passage, attempts, 10, lambda _: "Gardien vétéran",
                                        edges.__getitem__, lambda a, b: {"steps": [{"to_map_id": mid} for mid in paths[a, b]]},
                                        lambda _: {"world_map": -1})
    assert resolve([attempt]) == 40
    assert resolve([]) is None


def test_travel_object_can_be_protocol_npc_and_must_match_uniquely():
    from dofus_brain.world.guide_actions import matching_travel_npc
    actors = [{"entity_id": -1, "kind": "npc", "name": "Portail vers Astrub", "cell": 430, "alive": True},
              {"entity_id": -2, "kind": "npc", "name": "Maître Anemo", "cell": 200, "alive": True}]
    description = "Utiliser le portail pour se rendre à Astrub sur le Monde des Douze"
    assert matching_travel_npc(description, actors)["entity_id"] == -1
    assert matching_travel_npc(description, actors + [dict(actors[0], entity_id=-3)]) is None
    assert matching_travel_npc("Utiliser le bateau de Pandala", actors) is None
def test_guide_start_coordinates_requires_an_unambiguous_label():
    from dofus_brain.world.guide_actions import guide_start_coordinates, guide_start_location

    guide = {"guide": {"sections": ["Position de lancement : Incarnam [0,-3]. Puis aller [2,-1]."]}}
    assert guide_start_coordinates(guide) == (0, -3)
    assert guide_start_location(guide) == ("Incarnam", (0, -3))
    assert guide_start_coordinates({"guide": {"sections": ["Allez en [0,-3]."]}}) is None
    guide["guide"]["sections"].append("Position de lancement : [1,2].")
    assert guide_start_coordinates(guide) is None


def test_starter_object_uses_only_proven_live_ids():
    from dofus_brain.world.guide_actions import identify_guide_object

    async def ask(account, prompt, **kwargs):
        assert kwargs["images"] == ["live screenshot"]
        for invalid in ("Offre d'emploi", 123, True):
            with pytest.raises(ValueError):
                kwargs["validate"]({"element_id": invalid})
        return SimpleNamespace(data={"element_id": 456})

    result = asyncio.run(identify_guide_object(SimpleNamespace(chat_json=ask), 0,
                         {"target": "Offre d'emploi"}, [{"element_id": 456}], "live screenshot"))
    assert result == 456


def test_progressed_quest_dialogue_is_bound_to_the_unfinished_objective_and_options():
    from dofus_brain.world.guide_actions import choose_progressed_quest_reply

    async def ask(account, prompt, **kwargs):
        assert '"description": "Defeat the rat", "reached": true' in prompt
        assert '"description": "Report back", "reached": false' in prompt
        assert '"relevant_items_already_held": ["Lemonade"]' in prompt
        assert '"live_npc": "Innkeeper"' in prompt
        assert '"walkthrough_at_current_location": ["[5,-7] Ask the Inkeeper about the report."]' in prompt
        assert kwargs["schema"]["properties"]["reply_id"]["enum"] == [None, 42, 43]
        with pytest.raises(ValueError):
            kwargs["validate"]({"reply_id": 41})
        return SimpleNamespace(data={"reply_id": 43})

    quest = {"name": "Quest", "objectives": [{"description": "Defeat the rat", "reached": True},
                                              {"description": "Report back", "reached": False}]}
    dialogue = {"npc": "Innkeeper", "current": {"options": [{"reply_id": 42, "text": "Buy a drink"},
                                                            {"reply_id": 43, "text": "Report success"}]}}
    guide = {"guide": {"sections": ["[2,-3] Buy Lemonade first.", "[5,-7] Ask the Inkeeper about the report."]}}
    result = asyncio.run(choose_progressed_quest_reply(SimpleNamespace(chat_json=ask), 0, quest, dialogue,
                                                       guide, {"objects": [{"name": "Lemonade"}]}, coords=(5, -7)))
    assert result == 43


def test_starter_interpretation_cites_real_guide_section():
    import pytest
    from dofus_brain.world.guide_actions import validate_starter_interpretation

    sections = ["Accept the posted offer.", "Then speak to the tavern keeper."]
    evidence = validate_starter_interpretation(
        {"section_index": 0, "kind": "interactive", "target": "posted offer"}, sections)
    assert evidence["instruction"] == sections[0]
    with pytest.raises(ValueError):
        validate_starter_interpretation({"section_index": 2, "kind": "npc", "target": "keeper"}, sections)
    with pytest.raises(ValueError):
        validate_starter_interpretation({"section_index": True, "kind": "npc", "target": "keeper"}, sections)


def test_post_combat_talk_evidence_must_name_the_defeated_opponent():
    from dofus_brain.world.guide_actions import guide_requires_post_combat_talk

    async def ask(account, prompt, **kwargs):
        assert "Speak to Scout again after winning" in prompt
        assert "Then take him to the captain" in prompt
        assert kwargs["validate"]({"section_index": None}) == {"section_index": None}
        with pytest.raises(ValueError):
            kwargs["validate"]({"section_index": 1})
        return SimpleNamespace(data={"section_index": 0})

    assert asyncio.run(guide_requires_post_combat_talk(
        SimpleNamespace(chat_json=ask), 0, "Scout", "Escort Scout",
        ["Speak to Scout again after winning", "Then take him to the captain"]))


def test_guide_delivery_uses_required_items_and_the_purchase_sentence():
    from dofus_brain.world.guide_actions import guide_delivery_requirements

    answer = {"requirements": [{"item_id": 41, "quantity": 1, "delivery_index": 1, "purchase_index": None},
                               {"item_id": 42, "quantity": 1, "delivery_index": 1, "purchase_index": None}]}

    async def ask(account, prompt, **kwargs):
        assert "Resolve references" in prompt
        assert kwargs["validate"](answer) == answer
        with pytest.raises(ValueError):
            kwargs["validate"]({"requirements": [{**answer["requirements"][0], "delivery_index": 0}]})
        with pytest.raises(ValueError):
            kwargs["validate"]({"requirements": [{**answer["requirements"][0], "purchase_index": 0}]})
        return SimpleNamespace(data=answer)

    plan = asyncio.run(guide_delivery_requirements(
        SimpleNamespace(chat_json=ask), 0, {"description": "Feed the animal"},
        [{"item_id": 41, "resource": "Milk"}, {"item_id": 42, "resource": "Fish"}],
        ["Meet the animal at [7,-20]. Bring it a Fish and a Milk. "
         "The latter can be bought at the tavern at [6,-18]."]))
    assert plan[0]["purchase"]["coords"] == [6, -18]
    assert plan[1]["purchase"] is None

def test_named_turn_in_uses_live_npc_and_exact_reply_even_if_guide_lists_later_stops():
    from dofus_brain.world.guide_actions import explicit_objective_dialogue

    actors = {-8: "Soki", -9: "Aida"}
    sections = [
        "Retournez alors auprès de Soki pour « Donner le lailait et le goujon au chacha ». "
        "Puis allez à la boutique en [3,-17] et à la place du temple en [6,-19].",
        "Ce que cherche Soki est l’amour d’Aida.",
    ]
    assert explicit_objective_dialogue("Donner à boire et à manger à Soki", sections, actors) == (
        -8, "Donner le lailait et le goujon au chacha")
    assert explicit_objective_dialogue("Promener Soki sur la place", sections, actors) is None
    assert explicit_objective_dialogue("Donner à boire à Soki", sections, {-9: "Aida"}) is None
    assert explicit_objective_dialogue("Donner à boire à Soki", sections + [
        "Parlez à Soki pour « Donner les ressources »."], actors) is None


def test_guide_preparation_does_not_reload_items_used_by_an_earlier_objective():
    from dofus_brain.server import Hub
    from dofus_brain.world.goal_runner import AgentGoalRun
    from dofus_brain.world.guide_actions import interpretation_key

    hub = object.__new__(Hub)
    examined = []

    def named_items(text):
        examined.append(text)
        assert "Lailait" not in text
        return []

    hub._game_data = SimpleNamespace(items_named_in=named_items)
    run = AgentGoalRun(0, "Complete Chacha Blues")
    sections = ["Donner le Goujon et le Lailait à Soki, puis promener Soki."]
    run.job_spec["guide_context"] = {"quest_id": 1992, "guide": {"sections": sections}}
    walk = {"objective_id": 14201, "type_id": 0, "protocol_observed": True,
            "reached": False, "description": "Promener Soki sur la place", "map_id": 191106048}
    old_key = "source-bindings:" + interpretation_key(1992, [walk], sections)
    run.job_spec["guide_delivery_requirements"] = {old_key: [{"resource": "Lailait", "item_id": 99}]}
    quest = {"quest_id": 1992, "step_id": 2653, "step_description": "Donner du Lailait à Soki, puis le promener",
             "objectives": [{"objective_id": 14154, "reached": True, "protocol_observed": True}, walk]}
    assert asyncio.run(hub._guide_delivery_phase(0, run, quest)) is None
    assert examined == []
    walk["description"] = "Interroger le Chasseur"
    assert asyncio.run(hub._guide_delivery_phase(0, run, quest)) is None
    assert examined == ["Interroger le Chasseur"]


def test_combat_guide_binds_a_dialogue_starter_and_relative_door_to_the_named_enemy():
    from dofus_brain.world.guide_actions import guide_combat_start

    guide = ["Allez en [4,-2] et entrez dans la maison en bas à gauche. "
             "Ignorez le marchand et descendez au sous-sol. Vous y trouverez des Rats Gris. "
             "Parlez à l’un d’eux pour engager le combat."]
    encounter = guide_combat_start("Rats Gris", guide)
    assert encounter["method"] == "dialogue"
    assert encounter["coords"] == [4, -2]
    assert encounter["indoors"] is True
    assert encounter["entrance_corner"] == [-1, -1]
    assert guide_combat_start("Bouftou", guide) is None
    assert guide_combat_start("Bouftou", ["En [9,1], vous trouverez Bouftou. Attaquez-le."])["method"] == "attack"


def test_delivery_objective_reuses_the_guides_verified_dialogue_encounter():
    from dofus_brain.server import Hub

    hub = object.__new__(Hub)
    hub._game_data = SimpleNamespace(
        npc_name_in_objective=lambda _: None,
        items_named_in=lambda description: [{"item_id": 56, "resource": "Rat gris"}],
        item_info=lambda item_id: {"name": "Rat gris"},
        monster_drop_sources=lambda item_id: [481] if item_id == 56 else [],
        monster_name=lambda monster_id: "Rat gris",
    )
    guide = ["En [4,-2], entrez dans la maison. Vous y trouverez un Rat gris. "
             "Parlez-lui pour engager le combat."]
    acquisition = {"type_id": 0, "protocol_observed": True, "description": "Trouver un rat gris"}
    delivery = {"type_id": 3, "protocol_observed": True, "parameters": {"parameter0": 20, "parameter1": 56}}
    encounter = hub._quest_encounter_evidence(delivery, guide)
    assert encounter == hub._quest_encounter_evidence(acquisition, guide)
    assert encounter["method"] == "dialogue"
    assert encounter["monster_ids"] == [481]
    assert encounter["coords"] == [4, -2]


def test_guide_traversal_distinguishes_same_coordinates_across_world_layers():
    from dofus_brain.world.guide_actions import guide_graph_traversal, guide_location_traversal

    sections = ["La bibliothécaire conseille d’aller voir la Gardienne de la mine.",
                "En [1,-17], « Demander si les touristes sont passés ». Entrez dans la mine et descendez dans les égouts.",
                "En [3,-17], engagez la conversation avec la Touriste perdue."]
    traversal = guide_location_traversal({"section_index": 1, "coords": [1, -17]}, sections)
    assert traversal["reply"] == "Demander si les touristes sont passés"
    assert "Gardienne de la mine" in traversal["entry_npc_context"]
    assert "Touriste perdue" in traversal["arrival_npc_context"]
    assert traversal["arrival_coords"] == [3, -17]

    positions = {100: {"world_map": 1}, 200: {"world_map": 3},
                 201: {"world_map": 3}, 202: {"world_map": 3}, 300: {"world_map": 1}}
    edges = {100: [SimpleNamespace(direction=2, skill_id=-1, id=-1, to_map_id=300),
                   SimpleNamespace(direction=255, skill_id=184, id=500, to_map_id=200)]}
    path = guide_graph_traversal([(100, positions[100]), (200, positions[200])],
        [(300, positions[300]), (202, positions[202])], lambda mid: edges.get(mid, []),
        lambda source, target: {"steps": [{"to_map_id": 201}, {"to_map_id": target}]}, positions.get)
    assert path == [100, 200, 201, 202]


def test_named_objective_area_uses_the_tunnel_to_the_actual_outdoor_stop():
    from dofus_brain.world.guide_actions import guide_graph_traversal, guide_location_traversal

    objective = {"objective_id": 5310, "description": "Sur l’îlot des Tombeaux, chercher des indices"}
    sections = ["[24,-3] Lancez la quête auprès de Lilou.",
                "[22,-7] Entrez dans la maison. Suivez le passage souterrain pour ressortir sur "
                "l'Îlot des Tombeaux en [21,-11]. Une fois dehors, allez en [21,-12].",
                "[21,-12] Parlez au capitaine.", "[24,-3] Revenez voir Lilou."]
    location = matching_guide_location(objective, sections)
    assert location["coords"] == [22, -7]
    traversal = guide_location_traversal(location, sections)
    assert traversal["arrival_coords"] == [21, -11]
    assert traversal["outdoor_stop_coords"] == [21, -12]
    positions = {100: {"world_map": 1}, 200: {"world_map": -1},
                 201: {"world_map": 1}, 300: {"world_map": 1}}
    walk = SimpleNamespace(direction=2, skill_id=-1, id=-1, to_map_id=301, type=1)
    door = SimpleNamespace(direction=255, skill_id=184, id=500, to_map_id=200, type=32)
    edges = {100: [walk, door], 300: [walk]}
    path = guide_graph_traversal([(100, positions[100]), (200, positions[200])],
        [(201, positions[201]), (300, positions[300])], lambda mid: edges.get(mid, []),
        lambda source, target: {"steps": [{"to_map_id": 201, "type": 32, "skill_id": 184},
                                           {"to_map_id": target, "type": 8}]},
        positions.get, surface_exit=traversal["surface_exit"])
    assert path == [100, 200, 201, 300]


def test_guide_traversal_does_not_repeat_a_confirmed_entry_conversation():
    from dofus_brain.world.guide_actions import guide_entry_prerequisite_reached

    preceding = {"objective_id": 11, "reached": True, "protocol_observed": True,
                 "type_id": 1, "map_id": 100, "parameter_labels": {"parameter0": "La Gardienne"}}
    quest = {"objectives": [preceding, {"objective_id": 12, "reached": False}]}
    assert guide_entry_prerequisite_reached(quest, 12, 100, "Demandez à la Gardienne de la mine.")
    assert not guide_entry_prerequisite_reached(quest, 12, 101, "Demandez à la Gardienne de la mine.")
    preceding["reached"] = False
    assert not guide_entry_prerequisite_reached(quest, 12, 100, "Demandez à la Gardienne de la mine.")


def test_unmarked_guide_stop_uses_later_same_room_objectives_over_stale_coordinates():
    from dofus_brain.world.guide_actions import corroborated_traversal_destination, guide_location_traversal

    discovery = {"objective_id": 1, "map_id": 0}
    defense = {"objective_id": 2, "map_id": 300, "type_id": 0}
    conversation = {"objective_id": 3, "map_id": 300, "type_id": 1, "parameters": {"parameter0": 42},
                    "parameter_labels": {"parameter0": "Joséphine"}}
    quest = {"objectives": [discovery], "all_objectives": [discovery, defense, conversation]}
    sections = ["En [1,-17], entrez dans la mine et descendez dans les égouts.",
                "En [3,-17], engagez la conversation avec Marie-Denise.",
                "Défendez les touristes.",
                "Une fois le combat terminé, parlez avec Joséphine.",
                "Retournez en [1,-17] voir Gasdaure."]
    traversal = guide_location_traversal({"section_index": 0, "coords": [1, -17]}, sections)
    assert traversal["arrival_coords"] == [3, -17]
    assert "Joséphine" not in traversal["arrival_npc_context"]
    outgoing = lambda mid: [SimpleNamespace(to_map_id=301)] if mid == 300 else []
    no_sightings = lambda npc_id: []
    known_rooms = lambda npc_id: [{"map_id": 301}, {"map_id": 999}] if npc_id == 42 else []
    assert corroborated_traversal_destination(
        quest, discovery, traversal["arrival_evidence"], outgoing, no_sightings) == 300
    assert corroborated_traversal_destination(
        quest, discovery, traversal["arrival_evidence"], outgoing, known_rooms) == 301
    assert corroborated_traversal_destination(
        quest, discovery, traversal["arrival_npc_context"], outgoing, known_rooms) is None

    conversation["map_id"] = 400
    assert corroborated_traversal_destination(
        quest, discovery, traversal["arrival_evidence"], outgoing, known_rooms) is None
def test_guide_npc_search_retains_all_cited_alternate_locations():
    from dofus_brain.world.guide_actions import interpret_npc_search

    sections = ["Talk to the guide in [1,-1].",
                "Look for the Lost Guide. They can be in [2,-2], [3,-4] or [5,-6]."]

    async def choose(account, prompt, **kwargs):
        assert "[2, -2]" in prompt and "[5, -6]" in prompt
        return SimpleNamespace(data=kwargs["validate"]({"section_index": 1}))

    result = asyncio.run(interpret_npc_search(SimpleNamespace(chat_json=choose), 0,
                         {"description": "Locate the guide"}, sections, lambda text: "Lost Guide"))
    assert result["coords"] == [(2, -2), (3, -4), (5, -6)]


def test_guide_binds_dialogue_and_fight_across_consecutive_sentences():
    from dofus_brain.world.guide_actions import guide_combat_start

    text = "Engagez la conversation avec la Poupée Champêtre. Un combat se lance alors."
    assert guide_combat_start("Poupée Champêtre", [text])["method"] == "dialogue"


def test_visit_prerequisite_binds_purchase_to_the_named_recipient_and_vendor():
    from dofus_brain.world.guide_actions import visit_purchase_requirement

    text = ("Parlez à la gardienne en [2,-8]. Il vous faudra une Tisane du village, "
            "que vous pourrez acheter à Léonie pour 12 Kamas. Parlez ensuite à Nathan.")
    items = lambda _: [{"item_id": 25, "resource": "Tisane du village"}]
    npcs = lambda passage: "Léonie" if "leonie" in passage else None
    result = visit_purchase_requirement("La gardienne", [text], items, npcs)
    assert result["target_quantity"] == 1
    assert result["purchase"]["coords"] == [2, -8]
    assert result["purchase"]["vendor"] == "Léonie"
    assert visit_purchase_requirement("Nathan", [text], items, npcs) is None


def test_walkthrough_stop_confirms_mapless_objective_coordinates():
    objective = {"objective_id": 5287, "map_id": 0, "coords": {"x": 24, "y": -7},
                 "description": "Trouver du Bois de chauffage au centre de l’île de la Cawotte"}
    sections = ["[24,-6] Entrez. Ensuite allez en [24,-7]", "[24,-7] Cliquez sur un tas de bois."]
    assert matching_guide_location(objective, sections)["section_index"] == 1


def test_guide_reply_compares_live_menu_to_numbered_instructions_before_selecting():
    from dofus_brain.world.guide_actions import choose_reply_for_effect

    intent = {"immediate_objective": "Cross the river", "guide_steps": [
        "Ask the guard for the crossing.", "Take the ferry unless the river is flooded."],
        "confirmed_facts": {"river_flooded": True}}
    dialog = {"npc": "Guard", "current": {"text": "Which route?", "options": [
        {"reply_id": 11, "text": "Take the ferry."},
        {"reply_id": 12, "text": "Use the footbridge."}]}}
    decision = {"guide_step": 2, "condition_fact": "river_flooded", "options": [{"reply_id": 11, "verdict": "contradicts"},
                                           {"reply_id": 12, "verdict": "supports"}],
                "reason": "The flood rules out the ferry. The footbridge crosses the river.",
                "decision": "reply", "reply_id": 12}

    async def choose(_account, prompt, *, schema, validate, max_tokens):
        assert '"river_flooded": true' in prompt
        assert '"number": 2' in prompt and "Take the ferry unless" in prompt
        assert schema["required"] == ["guide_step", "condition_fact", "options", "reason", "decision", "reply_id"]
        with pytest.raises(ValueError, match="instruction is conditional"):
            validate({**decision, "condition_fact": None})
        with pytest.raises(ValueError, match="supplied observations"):
            validate({**decision, "condition_fact": "invented"})
        with pytest.raises(ValueError, match="only a reply supported"):
            validate({**decision, "reply_id": 11})
        with pytest.raises(ValueError, match="every available reply"):
            validate({**decision, "options": decision["options"][1:]})
        return SimpleNamespace(data=validate(decision))

    assert asyncio.run(choose_reply_for_effect(SimpleNamespace(chat_json=choose), 0, intent, dialog, [])) == decision
