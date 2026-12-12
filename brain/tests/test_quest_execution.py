import pytest

from dofus_brain.world.quest_execution import QuestExecutor


def test_guide_scene_actor_resolves_telescope_as_dialogue_actor():
    from types import SimpleNamespace

    from dofus_brain.world.quest_execution import guide_scene_actor

    telescope = SimpleNamespace(id=-2, kind="npc", name="Longue-vue", alive=True, cell=17)
    state = SimpleNamespace(map_id=10, actors={-2: telescope})
    objective = {"type_id": 0, "description": "Regarder dans la longue-vue",
                 "protocol_observed": True, "map_id": 10}
    assert guide_scene_actor(objective, state, ["Examinez la longue-vue."]) is telescope
    assert guide_scene_actor({**objective, "map_id": 12}, state, ["Examinez la longue-vue."]) is None
    assert guide_scene_actor({**objective, "description": "Obtenir une longue-vue"},
                             state, ["Examinez la longue-vue."]) is None


@pytest.mark.parametrize("objective_type", [6, 16])
def test_dungeon_objective_routes_to_entrance_and_confirms_a_saved_room(objective_type):
    from types import SimpleNamespace

    from dofus_brain.server import Hub
    from dofus_brain.world.goal_runner import AgentGoalRun

    hub = object.__new__(Hub)
    run = AgentGoalRun(0, "Follow guide", job_kind="questing")
    boss = {"objective_id": 21, "map_id": 30, "type_id": objective_type,
            "parameters": {"parameter0": 42}, "protocol_observed": True}
    quest = {"quest_id": 1, "step_id": 2, "objectives": [boss]}
    hub._quest_executor = SimpleNamespace(preferred_quest=lambda _: quest)
    dungeon = {"id": 1, "name": "Cour du Bouftou Royal", "entrance": 10, "exit": 10,
               "rooms": [20, 30], "keys": [{"id": 4, "quantity": 1}], "min_level": 20}
    hub._game_data = SimpleNamespace(dungeon_for_boss=lambda room, monster: dungeon if (room, monster) == (30, 42) else None)
    actions = []

    def execute(action, args, reason):
        actions.append((action, args))
        return {"sent": True}

    hub.execute_agent_intent = execute
    state = SimpleNamespace(map_id=5)
    assert hub._advance_quest_dungeon(run, {}, state, {})
    assert actions[-1] == ("navigate_to_map", {"map_id": 10})

    state.map_id = 10
    state.inventory = {"observed": True, "objects": [{"gid": 4, "quantity": 1, "position": 63}]}
    dialog = {"current": {"params": ["30"], "options": [
        {"reply_id": 80, "text": "Retourner dans cette salle."}]}}
    state._agent_dialog = lambda: dialog
    assert hub._advance_quest_dungeon(run, {}, state, {"character": {"level": 45}})
    assert actions[-1] == ("choose_dialogue_reply", {"reply_id": 80})

    dialog["current"] = {"options": [{"reply_id": 79, "text": "Continuer la discussion."}]}
    assert hub._advance_quest_dungeon(run, {}, state, {"character": {"level": 45}})
    assert actions[-1] == ("choose_dialogue_reply", {"reply_id": 79})

    dialog["current"] = {"options": [{"reply_id": 83, "text": "Poser une question sur le donjon."}]}
    assert not hub._advance_quest_dungeon(run, {}, state, {"character": {"level": 45}})
    assert actions[-1] == ("choose_dialogue_reply", {"reply_id": 79})

    dialog["current"] = {"text": "Veux-tu vraiment utiliser une clef pour entrer ?", "options": [
        {"reply_id": 84, "text": "Oui."}, {"reply_id": 85, "text": "Non."},
    ]}
    assert hub._advance_quest_dungeon(run, {}, state, {"character": {"level": 45}})
    assert actions[-1] == ("choose_dialogue_reply", {"reply_id": 84})
    dialog["current"]["text"] = "Veux-tu vraiment abandonner ta progression ?"
    assert not hub._advance_quest_dungeon(run, {}, state, {"character": {"level": 45}})

    dialog["current"] = {"options": [
        {"reply_id": 81, "text": "Confirmer l’utilisation d’une clef."},
        {"reply_id": 82, "text": "Ne pas utiliser de clef."},
    ]}
    assert hub._advance_quest_dungeon(run, {}, state, {"character": {"level": 45}})
    assert actions[-1] == ("choose_dialogue_reply", {"reply_id": 81})

    checkpoint = run.job_spec["quest_dungeon"]
    checkpoint["pending_fight"] = {"map_id": 20, "offset": 40}
    state.map_id = 30
    state.actors = {10: SimpleNamespace(id=10, kind="monster_group", cell=100,
                                       metadata={"members": [{"monster_id": 42}]})}
    state.dialog = None
    state.character = {"hp": 70, "hp_max": 100}
    hub._schedule_farming_recheck = lambda _: None
    result = {"character": {"entity_id": 100}, "fight_events": [
        {"kind": "fight_result", "offset": 50, "rewards": [{"actor_id": 100, "outcome": 2}]},
    ]}
    assert hub._advance_quest_dungeon(run, {}, state, result)
    assert checkpoint["wins"] == [20]
    assert actions[-1] == ("choose_dialogue_reply", {"reply_id": 81})
    assert "70/100" in run.last_narration

    state.character["hp"] = 100
    assert hub._advance_quest_dungeon(run, {}, state, result)
    assert actions[-1] == ("attack_monster_group", {"entity_id": 10})
    assert checkpoint["pending_fight"]["map_id"] == 30


def test_guide_selection_releases_a_saved_focus_for_another_active_quest():
    from dofus_brain.server import Hub
    from dofus_brain.world.goal_runner import AgentGoalRun

    run = AgentGoalRun(0, "Follow guide", job_kind="questing")
    focus = {"quest_id": 2006, "step_id": 2620, "objective_id": 13798}
    run.job_spec.update(quest_objective_focus=focus, quest_subgoal=dict(focus), planned_goal_route={"map": 1})
    journal = {"active": [{"quest_id": 2006, "step_id": 2620, "objectives": [{"objective_id": 13798, "reached": False}]}]}
    assert Hub._reconcile_quest_focus(run, journal, guide_target=2006) == "active"
    assert Hub._reconcile_quest_focus(run, journal, guide_target=1960) is None
    assert not run.job_spec
    assert journal["active"][0]["objectives"][0]["reached"] is False


def test_kill_report_reply_uses_raw_protocol_progress_and_exact_return_npc():
    from dofus_brain.world.quest_execution import quest_kill_report_reply

    kills = {"objective_id": 14083, "type_id": 14, "reached": True,
             "protocol_pending": False, "parameters": {"parameter0": 159}}
    visit = {"objective_id": 14084, "type_id": 9, "reached": False, "protocol_pending": True,
             "map_id": 189531140, "parameters": {"parameter0": 4311}}
    quest = {"objectives": [kills, visit]}
    dialog = {"npc_id": 4311}
    small_talk = {"reply_id": 37838, "text": "Se renseigner sur Sêpt."}
    report = {"reply_id": 37846, "text": "Dire que vous avez molesté quelques milimulous."}
    options = [small_talk, report]

    def pick(conversation, replies):
        return quest_kill_report_reply(quest, visit, conversation, 189531140, replies, {159: "Milimulou"}.get)

    assert pick(dialog, options) == report
    assert pick({"npc_id": 4449}, options) is None
    assert pick(dialog, [*options, {**report, "reply_id": 123}]) is None
    assert pick(dialog, [small_talk]) is None
    kills["reached"] = False
    assert pick(dialog, options) is None


def test_achievement_completion_needs_every_requested_game_record():
    from dofus_brain.world.quest_execution import quest_completion_evidence

    successes = [{"achievement_id": 10}, {"achievement_id": 20}]
    result = {"quests": {"completed": [{"quest_id": 40}]},
              "achievements": {"completed": [{"achievement_id": 10}]}}
    assert quest_completion_evidence(result, successes, {"found": True, "quest_id": 40}) is None
    result["achievements"]["completed"].append({"achievement_id": 20})
    assert quest_completion_evidence(result, successes, {}) == {"achievement_ids": [10, 20]}


def test_delegated_acquisition_ends_after_confirmed_delivery():
    from dofus_brain.world.quest_execution import obsolete_quest_acquisition

    item = {"type_id": 3, "objective_id": 100, "parameters": {"parameter1": 40}, "reached": True}
    quests = {"active": [{"quest_id": 1, "step_id": 10, "objectives": [item]}]}
    goal = {"source": "LLM supervisor", "item_id": 40}
    assert obsolete_quest_acquisition(goal, quests, {"quest_id": 1})
    assert not obsolete_quest_acquisition(goal, quests, {"quest_id": 2})
    assert obsolete_quest_acquisition({**goal, "quest_id": 1, "step_id": 10, "objective_id": 100}, quests, None)
    batched = {**goal, "source": "quest delivery", "quest_id": 1, "step_id": 10, "objective_id": 100}
    assert obsolete_quest_acquisition(batched, quests, None)
    assert not obsolete_quest_acquisition(batched, {"active": []}, None)
    item["reached"] = False
    assert not obsolete_quest_acquisition(goal, quests, {"quest_id": 1})
    assert not obsolete_quest_acquisition(batched, quests, None)


def test_parent_objective_delegates_to_active_child_and_returns_after_completion():
    from types import SimpleNamespace

    from dofus_brain.server import Hub
    from dofus_brain.world.goal_runner import AgentGoalRun

    run = AgentGoalRun(0, "Quest goal")
    focus = {"quest_id": 1, "step_id": 10, "objective_id": 100, "label": "Help the Guide"}
    run.job_spec["quest_objective_focus"] = focus
    parent = {"quest_id": 1, "objectives": [{"objective_id": 100, "map_id": 90, "description": "Help the Guide"}]}
    child = {"quest_id": 2, "step_id": 20, "name": "Gather wood", "objectives": [{"objective_id": 200}]}
    unrelated = {"quest_id": 3, "objectives": [{"objective_id": 300}]}
    hub = object.__new__(Hub)
    hub._game_data = SimpleNamespace(npc_name=lambda _: "Guide",
        _quest_summary=lambda qid: {"start_criterion": f"Qa={1 if qid == 2 else 4}&PL>14",
                                    "start_positions": [{"mapId": 90, "npcId": 42}]})
    assert hub._focus_active_quest_child(run, {"active": [parent, child, unrelated]})
    assert run.job_spec["quest_objective_focus"]["objective_id"] == 200
    assert hub._focus_active_quest_child(run, {"active": [parent, unrelated], "completed": [child]})
    assert run.job_spec["quest_objective_focus"] == focus


def test_visit_objective_uses_actual_npc_room_before_routing_to_marker():
    from types import SimpleNamespace

    from dofus_brain.server import Hub
    from dofus_brain.world import Actor, WorldState

    hub = object.__new__(Hub)
    sightings = []
    hub._map_observation_store = SimpleNamespace(npc_locations=lambda _: sightings)
    hub._world_routes = SimpleNamespace(outgoing=lambda _: [
        SimpleNamespace(type=8, to_map_id=21), SimpleNamespace(type=1, to_map_id=22)])
    executor = QuestExecutor(hub._quest_npc_room)
    objective = {"objective_id": 11, "protocol_observed": True, "map_id": 20,
                 "type_id": 1, "parameters": {"parameter0": 200}}
    plan = {"active_quest_plans": [{"objectives": [objective]}]}
    state = WorldState(map_id=21)
    state.actors[-2] = Actor(-2, "npc", "Guide", 299, metadata={"npc_id": 200})
    assert executor.next_step(plan, state).intent.args == {"entity_id": -2}
    assert executor.local_plan(plan, state, lambda _: set()) == plan

    state.map_id = 20
    state.actors.clear()
    sightings[:] = [{"map_id": 21}, {"map_id": 22}]
    assert executor.next_step(plan, state).intent.args == {"map_id": 21}

    sightings.append({"map_id": 20})
    assert executor.next_step(plan, state).state != "navigate"


def test_return_objective_prefers_exact_live_npc_in_room_with_only_reverse_edge():
    from types import SimpleNamespace

    from dofus_brain.server import Hub
    from dofus_brain.world import Actor, WorldState

    hub = object.__new__(Hub)
    hub._map_observation_store = SimpleNamespace(npc_locations=lambda _: [{"map_id": 20}])
    hub._world_routes = SimpleNamespace(outgoing=lambda map_id: [SimpleNamespace(type=32, to_map_id=20)]
                                       if map_id == 21 else [])
    executor = QuestExecutor(hub._quest_npc_room)
    objective = {"objective_id": 11, "protocol_observed": True, "map_id": 20,
                 "type_id": 9, "parameters": {"parameter0": 200}}
    plan = {"active_quest_plans": [{"objectives": [objective]}]}
    state = WorldState(map_id=21)
    state.actors[-2] = Actor(-2, "npc", "Guide", 299, metadata={"npc_id": 200})
    assert executor.next_step(plan, state).intent.args == {"entity_id": -2}
    assert executor.local_plan(plan, state, lambda _: set()) == plan
    state.map_id = 22
    assert executor.next_step(plan, state).intent.args == {"map_id": 20}


def test_handoff_batches_confirmed_siblings_and_chooses_local_gathering_before_purchase():
    from dofus_brain.world.quest_execution import delivery_batch, delivery_sources

    def item(gid, *, npc=12, map_id=11, observed=True):
        return {"protocol_observed": observed, "type_id": 3, "map_id": map_id,
                "parameters": {"parameter0": npc, "parameter1": gid, "parameter2": 3}}

    powder, nettle, sage = item(8), item(9), item(10)
    quest = {"objectives": [powder], "all_objectives": [powder, nettle, sage,
             item(15, npc=13), item(16, map_id=13), item(17, observed=False)]}
    inventory = {"observed": True, "objects": [{"gid": 8, "quantity": 3}]}
    batch = delivery_batch(quest, powder, inventory)
    assert [need["item_id"] for need in batch] == [8, 9, 10]
    gather, other = delivery_sources(batch, {9}, {9, 10})
    assert [need["item_id"] for need in gather] == [9]
    assert [need["item_id"] for need in other] == [10]
    assert delivery_sources(delivery_batch(quest, powder, {}), {9}, {9, 10}) == ([], [])


def test_delivery_waits_for_sibling_item_then_routes_to_verified_npc_location():
    from types import SimpleNamespace

    from dofus_brain.server import Hub

    hub = object.__new__(Hub)
    hub._world_routes = SimpleNamespace(zones=lambda ident: {1} if ident == 80 else set())
    hub._map_observation_store = SimpleNamespace(npc_locations=lambda npc: [
        {"map_id": 80, "x": -2, "y": -4}, {"map_id": 81, "x": -2, "y": -4},
    ] if npc == 12 else [])
    primary = {"type_id": 3, "objective_id": 50, "protocol_observed": True,
               "map_id": 81, "coords": {"x": -2, "y": -4},
               "parameters": {"parameter0": 12, "parameter1": 100, "parameter2": 1}}
    sibling = {**primary, "objective_id": 51, "parameters": {**primary["parameters"], "parameter1": 101}}
    quest = {"quest_id": 1, "objectives": [primary], "all_objectives": [primary, sibling]}
    plan = {"active_quest_plans": [quest]}
    state = SimpleNamespace(map_id=79, actors={}, inventory={"observed": True, "objects": [{"gid": 100, "quantity": 1}]})
    executor = QuestExecutor(hub._quest_npc_room)
    assert executor.next_step(plan, state).state == "needs_preparation"
    state.inventory["objects"].append({"gid": 101, "quantity": 1})
    assert executor.next_step(plan, state).intent.args == {"map_id": 80}
    primary["map_id"] = 0
    sibling["map_id"] = 0
    assert executor.next_step(plan, state).intent.args == {"map_id": 80}
    hub._world_routes.zones = lambda ident: {1}
    assert executor.next_step(plan, state).intent is None


def test_parallel_map_discoveries_choose_reachable_nearest_and_label_exact_interiors():
    from dofus_brain.world.quest_execution import map_discovery_label, next_map_discovery

    def visit(map_id):
        return {"map_id": map_id, "type_id": 4, "protocol_observed": True, "reached": False}

    far, nearby, gated, completed = map(visit, (10, 20, 30, 40))
    completed["reached"] = True
    routes = {10: {"steps": [{}, {}, {}]}, 20: {"steps": [{}, {}]},
              30: {"steps": [{"criterion": "Qf=123"}]}, 40: {"steps": []}}
    quest = {"objectives": [far, gated, nearby, completed]}
    assert next_map_discovery(quest, routes.get) is nearby
    assert next_map_discovery({"objectives": [far, {**nearby, "type_id": 1}]}, routes.get) is None
    assert map_discovery_label(nearby, {"world_map": -1, "x": 12, "y": 24}) == "Visit the interior at [12, 24]"
    assert map_discovery_label(nearby, {"world_map": 1, "x": 12, "y": 24}) == "Visit the map at [12, 24]"


def test_started_objective_owns_selection_across_map_changes_and_partial_quest_updates():
    from dofus_brain.server import Hub
    from dofus_brain.world import Actor, WorldState
    from dofus_brain.world.goal_runner import AgentGoalRun
    from dofus_brain.world.quest_execution import focused_quest_plan

    run = AgentGoalRun(0, "Complete both achievements", job_kind="questing")
    first = {"objective_id": 11, "protocol_observed": True, "reached": False, "map_id": 20,
             "type_id": 1, "parameters": {"parameter0": 200}}
    later = {**first, "objective_id": 12, "parameters": {"parameter0": 201}}
    quest = {"quest_id": 1, "step_id": 100, "objectives": [first, later]}
    nearby = {"quest_id": 2, "step_id": 200, "objectives": [{**first, "objective_id": 21,
                                                         "parameters": {"parameter0": 300}}]}
    state = WorldState.empty()
    state.map_id = 10
    executor = QuestExecutor()
    Hub._focus_quest_objective(run, quest, first)

    # Arrival moves the player next to the more highly ranked competing NPC.
    # A passage or workshop arrival is still only one action in the objective.
    state.map_id = 20
    state.actors[-3] = Actor(-3, "npc", "Nearby Quest NPC", 350, metadata={"npc_id": 300})
    state.actors[-2] = Actor(-2, "npc", "Current Quest NPC", 399, metadata={"npc_id": 200})
    plan = {"active_quest_plans": [nearby, quest], "region_priority_quest_ids": [2]}
    assert Hub._reconcile_quest_focus(run, {"active": [nearby, quest]}) == "active"
    focus = run.job_spec["quest_objective_focus"]
    scoped = focused_quest_plan(plan, focus)
    assert executor.local_plan(scoped, state, lambda _: set()) is not None
    step = executor.next_step(scoped, state)
    assert step.objective_id == 11
    assert step.intent.args == {"entity_id": -2}
    assert [item["objective_id"] for item in scoped["active_quest_plans"][0]["objectives"]] == [11]

    # The objective vanishing from a partial live snapshot is not completion.
    assert Hub._reconcile_quest_focus(run, {"active": [{**quest, "objectives": [later]}, nearby]}) == "unconfirmed"
    assert run.job_spec["quest_objective_focus"] == focus
    assert Hub._reconcile_quest_focus(run, {"active": [nearby]}) == "unconfirmed"
    first["reached"] = True
    assert Hub._reconcile_quest_focus(run, {"active": [nearby, quest]}) == "advanced"
    assert "quest_objective_focus" not in run.job_spec
    assert executor.next_step(plan, state).objective_id == 21


def test_saved_encounter_route_migrates_to_general_quest_objective_focus():
    from dofus_brain.server import Hub
    from dofus_brain.world.goal_runner import AgentGoalRun

    run = AgentGoalRun(0, "Continue quests", job_kind="questing")
    run.job_spec["quest_encounter_route"] = {"key": "4:12", "visited": [100, 101]}
    quest = {"quest_id": 4, "step_id": 16, "objectives": [{"objective_id": 12, "reached": False}]}
    assert Hub._reconcile_quest_focus(run, {"active": [quest]}) == "active"
    assert run.job_spec["quest_objective_focus"]["objective_id"] == 12
    quest["step_id"] = 17
    assert Hub._reconcile_quest_focus(run, {"active": [quest]}) == "advanced"
    assert "quest_encounter_route" not in run.job_spec


def test_generic_return_objective_uses_only_a_unique_npc_on_the_confirmed_map():
    from dofus_brain.world import Actor, WorldState

    objective = {"objective_id": 14205, "type_id": 0, "map_id": 188746754,
                 "protocol_observed": True, "description": "Ramener Soki au nord de la bibliothèque"}
    quest = {"quest_id": 1992, "objectives": [objective]}
    plan = {"active_quest_plans": [quest]}
    state = WorldState.empty()
    state.map_id = 188746754
    state.actors[-20002] = Actor(-20002, "npc", "Soki", 375)
    state.actors[-20000] = Actor(-20000, "npc", "Aida", 231)
    executor = QuestExecutor()

    step = executor.next_step(plan, state)
    assert step.intent.action == "talk_to_npc"
    assert step.intent.args == {"entity_id": -20002}
    assert step.objective_id == 14205

    state.map_id = 188746755
    assert executor.next_step(plan, state).intent.action == "navigate_to_map"
    state.map_id = 188746754
    state.actors[-20003] = Actor(-20003, "npc", "Soki", 376)
    assert executor.next_step(plan, state).state == "needs_guide"
    state.actors.pop(-20003)

    objective["description"] = "Ramener du Lailait à Soki"
    assert executor.next_step(plan, state).state == "needs_guide"
    objective["description"] = "Retourner voir Soki"
    assert executor.next_step(plan, state).intent.args == {"entity_id": -20002}
    objective["protocol_observed"] = False
    assert executor.next_step(plan, state).state == "waiting_for_server"


def test_quest_kill_dialogue_actor_requires_a_unique_named_target_on_the_objective_map():
    from dofus_brain.world import Actor, WorldState
    from dofus_brain.world.quest_execution import quest_kill_dialogue_actor

    state = WorldState.empty()
    state.map_id = 10
    state.actors[-1] = Actor(-1, "npc", "Rat Soiffé", 44)
    state.actors[-2] = Actor(-2, "npc", "Tavernier", 50)
    quest = {"objectives": [{"objective_id": 1, "map_id": 10}]}
    targets = [{"objective_id": 1, "name": "Rat Soiffé", "quantity": 1}]
    assert quest_kill_dialogue_actor(quest, targets, state).id == -1
    state.map_id = 11
    assert quest_kill_dialogue_actor(quest, targets, state) is None
    state.map_id = 10
    state.actors[-3] = Actor(-3, "npc", "Rat Soiffé", 42)
    assert quest_kill_dialogue_actor(quest, targets, state) is None


def test_delivery_objective_requires_confirmed_inventory_before_talking():
    from dofus_brain.world import Actor, WorldState
    from dofus_brain.world.quest_execution import delivery_requirement
    objective = {"objective_id": 7, "type_id": 3, "map_id": 10, "reached": False,
                 "protocol_observed": True, "parameters": {"parameter0": 20, "parameter1": 30, "parameter2": 3},
                 "parameter_labels": {"parameter1": "Powder"}}
    state = WorldState.empty(); state.map_id = 10
    state.actors[-1] = Actor(-1, "npc", "Collector", 100, metadata={"npc_id": 20})
    plan = {"active_quest_plans": [{"quest_id": 1, "objectives": [objective]}]}
    state.inventory = {"observed": False}
    assert QuestExecutor().next_step(plan, state).state == "needs_preparation"
    state.inventory = {"observed": True, "objects": [{"gid": 30, "quantity": 1, "position": 63}]}
    assert delivery_requirement(objective, state.inventory)["missing"] == 2
    assert QuestExecutor().next_step(plan, state).state == "needs_preparation"
    state.inventory["objects"][0]["quantity"] = 3
    assert QuestExecutor().next_step(plan, state).intent.action == "talk_to_npc"


def test_quest_kill_targets_and_pack_requirements_use_live_monster_ids():
    from dofus_brain.world.quest_execution import quest_kill_targets, quest_kill_pack_matches
    quest = {"objectives": [
        {"objective_id": 1, "type_id": 14, "reached": False, "protocol_observed": True,
         "parameters": {"parameter0": 4109, "parameter1": 2}},
        {"objective_id": 2, "type_id": 6, "reached": False, "protocol_observed": True,
         "parameters": {"parameter0": 4110, "parameter1": 2}},
        {"objective_id": 3, "type_id": 14, "reached": True, "protocol_observed": True,
         "parameters": {"parameter0": 4108, "parameter1": 2}},
        {"objective_id": 4, "type_id": 14, "reached": False, "protocol_observed": False,
         "parameters": {"parameter0": 4107, "parameter1": 2}},
    ]}
    targets = quest_kill_targets(quest, lambda ident: {4109: "Petit Gloot", 4110: "Grand Splatch"}.get(ident))
    assert [item["monster_id"] for item in targets] == [4109, 4110]
    assert not quest_kill_pack_matches({"members": [{"monster_id": 9999}]}, targets)
    assert quest_kill_pack_matches({"members": [{"monster_id": 4109}]}, targets)
    assert not quest_kill_pack_matches({"members": [{"monster_id": 4110}]}, targets)
    assert quest_kill_pack_matches({"members": [{"monster_id": 4110}, {"monster_id": 4110}]}, targets)


def test_quest_hunt_filters_live_packs_before_the_farming_runner_selects():
    from dofus_brain.world.quest_execution import quest_kill_pack_matches
    from dofus_brain.world.offline_planning import monster_candidates, potential_drop_packs
    targets = [{"monster_id": 4109, "quantity": 2, "single_fight": False}]
    world = {"groups": [
        {"entity_id": -1, "cell": 123, "members": [{"monster_id": 4242, "name": "Pissenlit Miroitant", "level": 2}]},
        {"entity_id": -2, "cell": 124, "members": [{"monster_id": 4109, "name": "Petit Gloot", "level": 3}]},
    ]}
    candidates = monster_candidates(world)["candidates"]
    candidates = potential_drop_packs(candidates, {4109})
    candidates = [group for group in candidates if quest_kill_pack_matches(group, targets)]
    assert [group["entity_id"] for group in candidates] == [-2]


def test_quest_hunt_accepts_parallel_live_counters_without_widening_encounters():
    from dofus_brain.world.quest_execution import quest_kill_targets

    def objective(identifier, **details):
        return {"objective_id": identifier, "type_id": 14, "protocol_observed": True,
                "parameters": {"parameter0": identifier, "parameter1": 15}, **details}

    primary = objective(96)
    quest = {"objectives": [primary], "all_objectives": [
        primary, objective(64), objective(65, map_id=22), objective(68, reached=True),
        {**objective(72), "protocol_observed": False}, {**objective(89), "type_id": 6},
    ]}
    assert [t["monster_id"] for t in quest_kill_targets(quest, str)] == [96]
    assert [t["monster_id"] for t in quest_kill_targets(quest, str, include_parallel=True)] == [96, 64]
    same_hunt = [{**objective(1057), "type_id": 6}, {**objective(1058), "type_id": 6},
                 {**objective(1059, map_id=22), "type_id": 6}]
    parallel = quest_kill_targets({"objectives": same_hunt[:1], "all_objectives": same_hunt},
                                  str, include_parallel=True)
    assert [t["monster_id"] for t in parallel] == [1057, 1058]
    assert all(t["single_fight"] for t in parallel)


def test_guide_dungeon_hunt_uses_verified_dungeon_and_key_before_routing():
    import asyncio
    from types import SimpleNamespace

    from dofus_brain.server import Hub
    from dofus_brain.world.goal_runner import AgentGoalRun
    from dofus_brain.world.state import WorldState

    goal = AgentGoalRun(0, "Hunt in the dungeon", job_kind="questing")
    goal.job_spec["guide_context"] = {"quest_id": 45, "guide": {"route": [
        {"instructions": [{"text": "Entrez dans la Cale."}]},
    ]}}
    hub = object.__new__(Hub)
    target = {"objective_id": 1, "type_id": 6, "protocol_observed": True,
              "parameters": {"parameter0": 7, "parameter1": 1}}
    quest = {"quest_id": 45, "step_id": 91, "objectives": [target]}
    dungeon = {"id": 8, "name": "Cale", "entrance": 42, "rooms": [55], "min_level": 60,
               "keys": [{"id": 17, "quantity": 1}]}
    hub._quest_executor = SimpleNamespace(preferred_quest=lambda plan: quest)
    hub._game_data = SimpleNamespace(monster_name=lambda ident: "Pirate",
                                    dungeon_named=lambda name: dungeon if name == "cale" else None,
                                    monster_habitats=lambda name: {"habitats": [{"map_ids": [55]}]},
                                    dungeon_room_maps=lambda: {55},
                                    subarea_info=lambda sid: {"subarea_name": "Arche"})
    hub._map_observation_store = SimpleNamespace(monster_counts=lambda *a, **k: {})
    hub._map_assets = SimpleNamespace(position=lambda mid: {"sub_area_id": 88})
    state = WorldState.empty()
    state.map_id = 1
    state.character = {"level": 84}
    purchases = []

    async def buy(run, result, missing, scope):
        purchases.append((missing, scope))
        return True

    hub._advance_quest_resource_purchase = buy
    assert asyncio.run(hub._prepare_guide_dungeon_hunt(goal, {}, state, {}, None))
    assert purchases == [([{"item_id": 17, "missing": 1}], {"quest_id": 45, "step_id": 91, "map_id": 42})]
    state.inventory = {"objects": [{"gid": 17, "quantity": 1}]}
    assert not asyncio.run(hub._prepare_guide_dungeon_hunt(goal, {}, state, {}, None))
    assert goal.job_spec["quest_dungeon"]["hunt_objectives"] == [1]
    assert goal.job_spec["quest_dungeon"]["entrance"] == 42

    hub._map_observation_store.monster_counts = lambda *a, **k: {1: 2, 55: 10}
    assert not asyncio.run(hub._prepare_guide_dungeon_hunt(goal, {}, state, {}, None))
    assert "quest_dungeon" not in goal.job_spec
    assert goal.job_spec["quest_subgoal"]["habitat_map_ids"] == [1]
    assert goal.job_spec["quest_subgoal"]["quest_kill_targets"][0]["monster_id"] == 7


def test_success_route_prioritizes_ranked_live_objective_not_first_active_quest():
    remote = {"quest_id": 1, "objectives": [{"objective_id": 11, "map_id": 900, "reached": False, "protocol_observed": True}]}
    nearby = {"quest_id": 2, "objectives": [{"objective_id": 21, "map_id": 100, "reached": False, "protocol_observed": True}]}
    later = {"quest_id": 3, "objectives": [{"objective_id": 31, "map_id": 101, "reached": False, "protocol_observed": True}]}
    actions = [{"quest_id": 1, "objective_id": 11, "route_rank": 9},
               {"quest_id": 2, "objective_id": 21, "route_rank": 1},
               {"quest_id": 3, "objective_id": 32, "route_rank": 0}]
    executor = QuestExecutor()
    plan = executor.prioritize_success_route({"active_quest_plans": [remote, later, nearby]}, actions)
    assert executor.preferred_quest(plan) is nearby


def test_regional_goal_prioritizes_unfinished_local_objectives_before_leaving():
    plans = [
        {"quest_id": 2004, "objectives": [{"map_id": 192416776, "reached": False}]},
        {"quest_id": 1638, "objectives": [{"map_id": 152834048, "reached": False}]},
        {"quest_id": 1639, "objectives": [{"map_id": 153879813, "reached": False}]},
    ]
    executor = QuestExecutor()
    reordered = executor.prioritize_region({"active_quest_plans": plans}, {152834048, 153879813})
    assert [q["quest_id"] for q in reordered["active_quest_plans"]] == [1638, 1639, 2004]
    assert executor.preferred_quest(reordered)["quest_id"] == 1638
    assert executor.prioritize_region({"active_quest_plans": plans}, {999})["active_quest_plans"] == plans


def test_regional_priority_ignores_completed_unobserved_and_missing_objectives():
    plans = [
        {"quest_id": 1, "objectives": [{"map_id": 10, "reached": True}]},
        {"quest_id": 2, "objectives": [{"map_id": 10, "reached": False, "protocol_observed": False}]},
        {"quest_id": 3, "missing": [{"item": "wheat"}], "objectives": [{"map_id": 10, "reached": False}]},
        {"quest_id": 4, "objectives": [{"map_id": 10, "reached": False}]},
    ]
    reordered = QuestExecutor.prioritize_region({"active_quest_plans": plans}, {10})
    assert [q["quest_id"] for q in reordered["active_quest_plans"]] == [4, 1, 2, 3]


def test_unspecified_objective_map_uses_quest_origin_and_keeps_regional_priority():
    plans = [
        {"quest_id": 2004, "objectives": [{"map_id": 99, "reached": False}]},
        {"quest_id": 1637, "objectives": [{"map_id": 0, "type_id": 0,
            "description": "Lire la recette", "reached": False, "protocol_observed": True}]},
    ]
    executor = QuestExecutor()
    ordered = executor.prioritize_region({"active_quest_plans": plans}, {10}, lambda q: [10] if q == 1637 else [])
    assert executor.preferred_quest(ordered, lambda m: m == 99)["quest_id"] == 1637
    state = WorldState.empty(); state.map_id = 10
    assert executor.next_step(ordered, state).state in {"needs_guide", "needs_human_or_guide"}


def test_local_quest_with_exact_element_outranks_crafting_preparation():
    state = WorldState.empty(); state.map_id = 153356296
    state.interactives[529428] = Interactive(529428, 285, None, None, True, [471], {}, {
        "skill_instances": [{"skill_id": 471, "skill_instance_uid": 1}]})
    state.interactives[1] = Interactive(1, 200, None, None, True, [99], {}, {
        "skill_instances": [{"skill_id": 99, "skill_instance_uid": 2}]})
    plan = {"active_quest_plans": [
        {"quest_id": 1649, "objectives": [{"map_id": 42, "type_id": 17}]},
        {"quest_id": 1634, "step_id": 2254, "objectives": [{"objective_id": 9772,
          "map_id": 153356296, "parameters": {"parameter0": 529428}}]},
    ]}
    executor = QuestExecutor()
    selected = executor.local_plan(plan, state, lambda key: set())
    assert selected["active_quest_plans"][0]["quest_id"] == 1634
    assert executor.next_step(selected, state).intent.args == {"element_id": 529428}
    assert executor.local_plan(plan, state, lambda key: {529428}) is None
from dofus_brain.world.state import Actor, WorldState
from dofus_brain.world.state import Interactive


def test_localized_objective_text_does_not_prove_an_interactive_identity():
    state = WorldState.empty(); state.map_id = 153879813
    state.interactives[538794] = Interactive(538794, 303, "Zaap", None, True, [114], {},
                                             {"skill_instances": [{"skill_id": 114, "skill_instance_uid": 1}]})
    plan = {"active_quest_plans": [{"quest_id": 1639, "objectives": [{"objective_id": 9815,
        "map_id": state.map_id, "type_id": 0, "description": "Examiner le zaap des pâturages",
        "parameters": {"parameter0": 544342}, "protocol_observed": True}]}]}
    assert QuestExecutor().next_step(plan, state).intent is None
    state.interactives[22] = Interactive(22, 300, "Zaap", None, True, [114], {},
                                        {"skill_instances": [{"skill_id": 114, "skill_instance_uid": 2}]})
    assert QuestExecutor().next_step(plan, state).intent is None


def test_read_objective_uses_unique_named_live_inventory_item():
    state = WorldState.empty(); state.map_id = 12
    state.inventory = {"observed": True, "objects": [{"uid": 42, "gid": 7, "position": 63,
        "name": "Recette de la galette d'Incarnam", "quantity": 1}]}
    plan = {"active_quest_plans": [{"quest_id": 1, "objectives": [{"objective_id": 2, "map_id": 0,
        "description": "Lire la recette de la galette d'Incarnam", "protocol_observed": True}]}]}
    step = QuestExecutor().next_step(plan, state)
    assert step.intent.action == "use_inventory_item" and step.intent.args == {"object_uid": 42}
    state.inventory["objects"].append({**state.inventory["objects"][0], "uid": 43})
    assert QuestExecutor().next_step(plan, state).intent is None


def test_targeted_quest_item_requires_its_map_and_an_interaction():
    state = WorldState.empty()
    state.map_id = 12
    state.inventory = {"observed": True, "objects": [
        {"uid": 42, "gid": 7, "position": 63, "name": "Seringue de Lilou", "quantity": 1}]}
    objective = {"objective_id": 2, "map_id": 13, "type_id": 0, "protocol_observed": True,
                 "description": "Utiliser la Seringue de Lilou sur une cawotte en pleine croissance"}
    plan = {"active_quest_plans": [{"quest_id": 1, "objectives": [objective]}]}
    assert QuestExecutor().next_step(plan, state).intent.action == "navigate_to_map"
    state.map_id = 13
    assert QuestExecutor().next_step(plan, state).intent is None


def test_guide_hint_does_not_masquerade_as_protocol_element_identity():
    state = WorldState.empty(); state.map_id = 42
    state.interactives[7] = Interactive(7, 100, None, None, True, [184], {},
                                      {"skill_instances": [{"skill_id": 184, "skill_instance_uid": 4}]})
    plan = {"active_quest_plans": [{"quest_id": 1, "objectives": [{"objective_id": 2, "map_id": 42,
        "guide_element_id": 7, "description": "Examiner la stèle", "protocol_observed": True}]}]}
    assert QuestExecutor().next_step(plan, state).intent is None
    state.interactives[7].available = False
    assert QuestExecutor().next_step(plan, state).intent is None


def test_quest_executor_only_navigates_to_verified_objective_map():
    plan = {"active_quest_plans": [{"guide": {"found": True}, "missing": [], "objectives": [{"map_id": 42, "reached": False}]}]}
    state = WorldState.empty(); state.map_id = 41
    step = QuestExecutor().next_step(plan, state)
    assert step.state == "navigate" and step.intent and step.intent.args == {"map_id": 42}


def test_static_future_objective_cannot_authorize_input():
    state = WorldState.empty(); state.map_id = 41
    plan = {"active_quest_plans": [{"quest_id": 1, "objectives": [
        {"objective_id": 2, "map_id": 42, "protocol_observed": False}]}]}
    step = QuestExecutor().next_step(plan, state)
    assert step.state == "waiting_for_server" and step.intent is None


def test_another_confirmed_quest_can_progress_while_first_waits_for_server():
    state = WorldState.empty(); state.map_id = 41
    pending = {"quest_id": 1, "objectives": [{"objective_id": 2, "map_id": 42, "protocol_observed": False}]}
    active = {"quest_id": 3, "objectives": [{"objective_id": 4, "map_id": 43, "protocol_observed": True}]}
    executor = QuestExecutor()
    plan = {"active_quest_plans": [pending, active]}
    assert executor.preferred_quest(plan) is active
    step = executor.next_step(plan, state)
    assert step.objective_id == 4 and step.intent.args == {"map_id": 43}


def test_confirmed_later_objective_can_be_done_on_current_map():
    state = WorldState.empty(); state.map_id = 41
    state.interactives[7] = Interactive(7, 100, None, None, True, [9], {}, {
        "skill_instances": [{"skill_id": 9, "skill_instance_uid": 4}]})
    plan = {"active_quest_plans": [{"quest_id": 1, "step_id": 3, "objectives": [
        {"objective_id": 2, "map_id": 42, "protocol_observed": False},
        {"objective_id": 3, "map_id": 41, "protocol_observed": True, "parameters": {"parameter0": 7}}]}]}
    executor = QuestExecutor()
    selected = executor.local_plan(plan, state, lambda _: set())
    assert selected is not None
    step = executor.next_step(selected, state)
    assert step.objective_id == 3 and step.intent.args == {"element_id": 7}


def test_quest_executor_routes_from_local_objective_even_without_a_guide():
    plan = {"active_quest_plans": [{"guide": {"found": False}, "missing": [], "objectives": [{"map_id": 42, "reached": False}]}]}
    state = WorldState.empty(); state.map_id = 41
    step = QuestExecutor().next_step(plan, state)
    assert step.state == "navigate" and step.intent and step.intent.args == {"map_id": 42}


def test_quest_executor_stops_for_missing_items_or_ambiguous_objectives():
    state = WorldState.empty()
    missing = QuestExecutor().next_step({"active_quest_plans": [{"missing": [{"item": "Milk", "missing": 2}]}]}, state)
    assert missing.state == "needs_preparation"
    assert "2 Milk" in missing.reason
    assert QuestExecutor().next_step({"active_quest_plans": [{"guide": {"found": True}, "objectives": [{}]}]}, state).state == "needs_human_or_guide"


def test_quest_executor_labels_crafting_as_a_missing_crafting_runner_not_dialogue():
    state = WorldState.empty(); state.map_id = 42
    step = QuestExecutor().next_step({"active_quest_plans": [{"quest": "Produits naturels", "guide": {"found": True}, "objectives": [{
        "objective_id": 9863, "map_id": 42, "type_id": 17,
        "type_name": "Fabriquer #2 #1 et fermer l’interface",
        "description": "Fabriquer 1 Pain d’Incarnam et fermer l’interface",
    }]}]}, state)
    assert step.state == "needs_crafting"
    assert "Pain d’Incarnam" in step.reason


def test_craft_gathers_matching_live_ingredient_before_routing_to_workshop():
    state = WorldState.empty(); state.map_id = 41
    state.interactives[32] = Interactive(32, 216, None, None, True, [45], {}, {
        "resource_id": 289, "skill_instances": [{"skill_id": 45, "skill_instance_uid": 99}],
    })
    plan = {"active_quest_plans": [{"objectives": [{"objective_id": 9863, "map_id": 42, "type_id": 17,
        "craft": {"name": "Pain d'Incarnam", "inventory_observed": True,
                  "ingredients": [{"gid": 289, "name": "Blé", "needed": 4, "missing": 4}]}}]}]}
    step = QuestExecutor().next_step(plan, state)
    assert step.state == "gather" and step.intent.args == {"element_id": 32}
    assert QuestExecutor().next_step(plan, state, attempted_interactives={32}).state == "needs_preparation"
    plan["active_quest_plans"][0]["objectives"][0]["craft"]["ingredients"][0]["missing"] = 0
    assert QuestExecutor().next_step(plan, state).state == "navigate"


def test_ready_parallel_craft_can_use_live_workshop_before_missing_recipe():
    state = WorldState.empty(); state.map_id = 42
    state.interactives[10] = Interactive(10, 101, None, None, True, [27], {}, {
        "skill_instances": [{"skill_id": 27, "skill_instance_uid": 2}]})
    missing = {"objective_id": 1, "type_id": 17, "protocol_observed": True,
               "craft": {"name": "First", "skill_id": 27, "inventory_observed": True,
                         "ingredients": [{"gid": 289, "name": "Wheat", "needed": 4, "missing": 4}]}}
    ready = {"objective_id": 2, "type_id": 17, "protocol_observed": True,
             "craft": {"name": "Second", "skill_id": 27, "inventory_observed": True,
                       "ingredients": [{"gid": 290, "name": "Other", "needed": 1, "missing": 0}]}}
    plan = {"active_quest_plans": [{"objectives": [missing, ready]}]}
    step = QuestExecutor().next_step(plan, state)
    assert step.state == "open_workshop" and step.objective_id == 2
    ready["protocol_observed"] = False
    assert QuestExecutor().next_step(plan, state).state == "needs_preparation"


def test_local_ready_parallel_workshop_is_found_when_first_objective_is_elsewhere():
    state = WorldState.empty(); state.map_id = 42
    state.interactives[10] = Interactive(10, 101, None, None, True, [27], {}, {
        "skill_instances": [{"skill_id": 27, "skill_instance_uid": 2}]})
    first = {"objective_id": 1, "map_id": 99, "type_id": 17, "protocol_observed": True,
             "craft": {"name": "First", "skill_id": 27, "inventory_observed": True,
                       "ingredients": [{"gid": 289, "name": "Wheat", "needed": 4, "missing": 4}]}}
    local = {"objective_id": 2, "map_id": 42, "type_id": 17, "protocol_observed": True,
             "craft": {"name": "Second", "skill_id": 27, "inventory_observed": True,
                       "ingredients": [{"gid": 290, "name": "Other", "needed": 1, "missing": 0}]}}
    plan = {"active_quest_plans": [{"quest_id": 5, "objectives": [first, local]}]}
    selected = QuestExecutor().local_plan(plan, state, lambda _: set())
    assert QuestExecutor().next_step(selected, state).objective_id == 2
    local["protocol_observed"] = False
    assert QuestExecutor().local_plan(plan, state, lambda _: set()) is None


def test_craft_opens_matching_enabled_workshop_on_objective_map():
    state = WorldState.empty(); state.map_id = 42
    state.interactives[9] = Interactive(9, 100, None, None, True, [99], {}, {
        "skill_instances": [{"skill_id": 99, "skill_instance_uid": 1}]})
    state.interactives[10] = Interactive(10, 101, None, None, True, [27], {}, {
        "skill_instances": [{"skill_id": 27, "skill_instance_uid": 2}]})
    plan = {"active_quest_plans": [{"objectives": [{"objective_id": 9863, "map_id": 42, "type_id": 17,
        "craft": {"name": "Pain d'Incarnam", "skill_id": 27, "inventory_observed": True,
                  "ingredients": [{"gid": 289, "name": "Blé", "needed": 4, "missing": 0}]}}]}]}
    step = QuestExecutor().next_step(plan, state)
    assert step.state == "open_workshop" and step.intent.args == {"element_id": 10}
    # Old persisted one-shot records must not stop a reusable workstation.
    assert QuestExecutor().next_step(plan, state, attempted_interactives={10}).state == "open_workshop"
    state.craft = {"active": True, "skill_id": 27}
    assert QuestExecutor().next_step(plan, state).state == "needs_crafting"


def test_unconstrained_recipe_uses_live_matching_station_on_current_map():
    state = WorldState.empty(); state.map_id = 42
    state.interactives[10] = Interactive(10, 101, None, None, True, [27], {}, {
        "skill_instances": [{"skill_id": 27, "skill_instance_uid": 2}]})
    plan = {"active_quest_plans": [{"objectives": [{"objective_id": 1, "map_id": None, "type_id": 17,
        "craft": {"name": "Bread", "skill_id": 27, "inventory_observed": True,
                  "ingredients": [{"gid": 289, "name": "Wheat", "needed": 4, "missing": 0}]}}]}]}
    step = QuestExecutor().next_step(plan, state)
    assert step.state == "open_workshop" and step.intent.args == {"element_id": 10}


def test_quest_executor_does_not_block_a_ready_quest_on_another_quest_materials():
    state = WorldState.empty(); state.map_id = 41
    plan = {"active_quest_plans": [
        {"quest_id": 1649, "missing": [{"item": "Blé", "missing": 8}], "objectives": []},
        {"quest_id": 1639, "missing": [], "objectives": [{"map_id": 42, "reached": False}]},
    ]}
    step = QuestExecutor().next_step(plan, state)
    assert step.state == "navigate"
    assert step.intent and step.intent.args == {"map_id": 42}


def test_quest_executor_uses_exact_npc_encoded_by_current_objective():
    state = WorldState.empty(); state.map_id = 42
    state.actors[-20] = Actor(-20, "npc", "Target", 120, metadata={"npc_id": 2905})
    plan = {"active_quest_plans": [{"missing": [], "objectives": [{
        "map_id": 42, "reached": False, "type_id": 1, "parameters": {"parameter0": 2905},
    }]}]}
    step = QuestExecutor().next_step(plan, state)
    assert step.state == "talk"
    assert step.intent and step.intent.action == "talk_to_npc"
    assert step.intent.args == {"entity_id": -20}


def test_unmapped_objective_does_not_assume_a_single_interactive_is_correct():
    state = WorldState.empty(); state.map_id = 241443329
    state.interactives[32] = Interactive(32, 216, None, None, True, [184], {}, {
        "skill_instances": [{"skill_id": 184, "skill_instance_uid": 99}],
    })
    plan = {"active_quest_plans": [{"quest_id": 1631, "missing": [], "objectives": [{
        "objective_id": 9738, "map_id": 241443329, "reached": False, "parameters": {"parameter0": 1188595},
    }]}]}
    step = QuestExecutor().next_step(plan, state)
    assert step.intent is None


def test_unmapped_objective_does_not_guess_multiple_interactives():
    state = WorldState.empty(); state.map_id = 241443329
    for element_id, cell in ((32, 216), (33, 233)):
        state.interactives[element_id] = Interactive(element_id, cell, None, None, True, [184], {}, {
            "skill_instances": [{"skill_id": 184, "skill_instance_uid": element_id}],
        })
    plan = {"active_quest_plans": [{"quest_id": 1631, "missing": [], "objectives": [{"objective_id": 9738, "map_id": 241443329, "reached": False, "parameters": {"parameter0": 1188595}}]}]}
    first = QuestExecutor().next_step(plan, state)
    assert first.intent is None
    second = QuestExecutor().next_step(plan, state, attempted_interactives={32})
    assert second.intent is None
    done = QuestExecutor().next_step(plan, state, attempted_interactives={32, 33})
    assert done.intent is None


def test_quest_executor_never_skips_an_unconfirmed_generic_objective():
    """A later return-to-NPC objective cannot outrank the current #1 step."""
    state = WorldState.empty(); state.map_id = 42
    state.interactives[32] = Interactive(32, 216, None, None, True, [184], {}, {
        "skill_instances": [{"skill_id": 184, "skill_instance_uid": 99}],
    })
    plan = {"active_quest_plans": [{"missing": [], "objectives": [
        {"objective_id": 1, "map_id": 42, "reached": False, "type_name": "#1"},
        {"objective_id": 2, "map_id": 99, "reached": False, "parameters": {"parameter0": 2905}},
    ]}]}
    step = QuestExecutor().next_step(plan, state, attempted_interactives={1: {32}})
    assert step.state == "needs_guide"
    assert step.objective_id == 1


def test_tavern_generic_objective_does_not_click_unrelated_skill_184():
    state = WorldState.empty(); state.map_id = 153357316
    state.actors[-20001] = Actor(-20001, "npc", "Aléha", 340, metadata={"npc_id": 2909})
    state.interactives[488960] = Interactive(488960, 387, None, None, True, [184], {}, {
        "skill_instances": [{"skill_id": 184, "skill_instance_uid": 7029}]})
    plan = {"active_quest_plans": [{"quest_id": 1634, "guide": {"found": True}, "objectives": [{
        "objective_id": 9775, "map_id": 153357316, "type_name": "#1", "parameters": {"parameter0": 529420}}]}]}
    step = QuestExecutor().next_step(plan, state)
    assert step.intent is None and step.state == "needs_human_or_guide"
def test_preferred_quest_defers_missing_graph_map_when_alternative_exists():
    from dofus_brain.world.quest_execution import QuestExecutor
    dungeon = {"quest_id": 1638, "objectives": [{"map_id": 152834048, "reached": False}]}
    craft = {"quest_id": 1660, "objectives": [{"map_id": 153354240, "reached": False}]}
    plan = {"active_quest_plans": [dungeon, craft]}
    assert QuestExecutor.preferred_quest(plan, lambda map_id: map_id != 152834048) is craft
    assert QuestExecutor.preferred_quest({"active_quest_plans": [dungeon]}, lambda _: False) is dungeon

def test_completed_step_sprite_and_skill_match_is_unique_and_available():
    from dofus_brain.world.quest_execution import match_completed_step_interactive
    candidates = [{"element_id": 1, "gfx_id": 50, "skills": [7], "available": True},
                  {"element_id": 2, "gfx_id": 60, "skills": [7], "available": True}]
    assert match_completed_step_interactive([(50, 7)], candidates) == 1
    assert match_completed_step_interactive([(50, 8)], candidates) is None
    assert match_completed_step_interactive([(50, 7)], candidates + [dict(candidates[0], element_id=3)]) is None
    assert match_completed_step_interactive([(50, 7)], [dict(candidates[0], available=False)]) is None
    assert match_completed_step_interactive([(50, 7)], candidates, used={1}) is None
    assert match_completed_step_interactive([(50, 7)], candidates + [dict(candidates[0], element_id=3)],
                                            used={1}) == 3
def test_quest_habitat_selection_checks_executable_routes_before_preferring_coverage():
    from types import SimpleNamespace
    from dofus_brain.server import Hub
    hub = object.__new__(Hub)
    habitats = [
        {"subarea_id": 1, "subarea_name": "Crypt", "area_name": "Incarnam", "monster_ids": [10], "map_ids": [111]},
        {"subarea_id": 2, "subarea_name": "Cemetery", "area_name": "Incarnam", "monster_ids": [10], "map_ids": [222]},
    ]
    hub._game_data = SimpleNamespace(monster_habitats=lambda name: {"habitats": habitats},
                                     dungeon_room_maps=lambda: frozenset({111}))
    hub._map_assets = SimpleNamespace(position=lambda mid: {"world_map": 1})
    hub.world_route_payload = lambda mid, result: {"found": mid == 222, "execution": {"ready": mid == 222}, "hops": 3}
    targets = [{"name": "Skeleton", "monster_id": 10}]
    result = {"map_id": 100, "map_position": {"area_name": "Incarnam"}}
    assert hub._reachable_quest_habitat(targets, result)["subarea_name"] == "Cemetery"
    assert hub._reachable_quest_habitat(targets, result, {"Cemetery"}) is None
    hub.world_route_payload = lambda mid, result: {"found": True, "execution": {"ready": True},
        "hops": 1 if mid == 111 else 3, "steps": [{"criterion": "(POE15990,1|PO>31494,0)"}] if mid == 222 else []}
    chosen = hub._reachable_quest_habitat(targets, result)
    assert chosen["subarea_name"] == "Cemetery"
    assert chosen["entry_weapon_gid"] == 15990
def test_post_combat_quest_actor_binds_the_named_defeated_opponent():
    from types import SimpleNamespace
    from dofus_brain.world.quest_execution import post_combat_quest_actor

    actor = SimpleNamespace(kind="npc", name="Opponent", cell=40, alive=True)
    state = SimpleNamespace(map_id=18, actors={-1: actor})
    defeated = {"type_id": 6, "map_id": 18, "reached": True,
                "parameters": {"parameter0": 100}, "protocol_observed": True}
    escort = {"type_id": 0, "map_id": 25, "description": "Escort Opponent to the captain",
              "protocol_observed": True, "reached": False}
    quest = {"objectives": [defeated, escort]}
    assert post_combat_quest_actor(quest, state, lambda _: "Opponent") == (escort, actor)
    defeated["reached"] = False
    assert post_combat_quest_actor(quest, state, lambda _: "Opponent") is None


def test_sibling_interactive_uses_confirmed_skill_and_excludes_unrelated_named_prop():
    from dofus_brain.world.quest_execution import sibling_quest_interactives
    from dofus_brain.world.state import WorldState

    objective = {"objective_id": 3, "type_id": 0, "map_id": 303, "description": "Placer le troisième objet"}
    state = {
        "map_id": 303, "character": {"entity_id": 15},
        "quests": {"active": [{"quest_id": 40, "objectives": [
            {"objective_id": 1, "type_id": 0, "map_id": 301, "description": "Placer le premier objet", "reached": True},
            {"objective_id": 2, "type_id": 0, "map_id": 302, "description": "Placer le deuxième objet", "reached": True},
            objective,
        ]}]},
        "interactives": [
            {"id": 21, "cell": 44, "name": "Panneau", "available": True,
             "skill_instances": [{"skill_id": 6, "skill_instance_uid": 500}]},
            {"id": 22, "cell": 45, "available": True,
             "skill_instances": [{"skill_id": 7, "skill_instance_uid": 501}]},
        ],
    }
    history = {"character": {"entity_id": 15}, "map_events": [
        {"kind": "map_snapshot", "map_id": 301},
        {"kind": "interactive_used", "actor_id": 15, "skill_id": 7},
        {"kind": "map_snapshot", "map_id": 302},
        {"kind": "interactive_used", "actor_id": 15, "skill_id": 7},
        {"kind": "interactive_used", "actor_id": 16, "skill_id": 6},
    ]}
    world = WorldState.from_scan(state)
    assert sibling_quest_interactives(40, objective, state, world, history) == {22}
    assert sibling_quest_interactives(40, objective, state, world, {**history, "character": {"entity_id": 16}}) == set()
    assert sibling_quest_interactives(40, objective, state, world, {
        **history, "map_events": [*history["map_events"], {"kind": "interactive_used", "actor_id": 15, "skill_id": 6} ],
    }) == {22}
    assert sibling_quest_interactives(40, objective, state, world, confirmed_history={301: {6, 7}, 302: {6, 7}}) == set()
    assert sibling_quest_interactives(40, objective, state, world, confirmed_history={301: {7}}) == set()
    state["quests"]["active"][0]["objectives"][0]["description"] = objective["description"]
    assert sibling_quest_interactives(40, objective, state, world, confirmed_history={301: {7}}) == {22}


def test_quest_drop_requires_a_single_objective_bound_bag_threshold_and_maps():
    from dofus_brain.world.map_data import GameDataProvider

    data = GameDataProvider()
    bound = {"objectId": 50, "criterions": "(Pm=12|Pm=14)&Qo=3&PO<50,8"}
    unrelated = {"objectId": 50, "criterions": "(Pm=12|Qo=3)&PO<50,8"}
    data._table = lambda _: {11: {"drops": [bound]}, 22: {"globalDrops": [bound]}, 33: {"drops": [unrelated]}}
    assert data.quest_objective_drop(3) == {
        "item_id": 50, "quantity": 8, "map_ids": [12, 14], "monster_ids": [11, 22],
    }
    assert data.quest_objective_drop(4) is None


def test_quest_object_candidates_exclude_interior_exit_markers_by_cell_or_skill():
    from types import SimpleNamespace
    from dofus_brain.world.quest_execution import quest_navigation_elements

    snapshot = {"interactives": [{"id": 21, "cell": 400}, {"id": 22, "cell": 358, "skills": [184]},
                                 {"id": 23, "cell": 44, "skills": [339]}]}
    transitions = [SimpleNamespace(id=-1, type=8, cell_id=400), SimpleNamespace(id=25, type=32, cell_id=88)]
    assert quest_navigation_elements(snapshot, transitions) == {21, 23, 25}
