import pytest
import asyncio
from types import SimpleNamespace

from dofus_brain.managed_transport import GameIntent
from dofus_brain.world import Actor, Interactive, WorldState
from dofus_brain.world.orchestrator import WorldIntent, WorldToolRegistry


def test_dialogue_encounter_does_not_allow_visible_pack_or_unrelated_npc():
    from dofus_brain.world.orchestrator import LocalWorldOrchestrator

    state = WorldState.empty()
    state.map_id = 101
    state.actors[-7] = Actor(-7, "npc", "Merchant", 100, metadata={"npc_id": 1})
    state.actors[-8] = Actor(-8, "npc", "Rat", 103, metadata={"npc_id": 2})
    state.actors[-9] = Actor(-9, "monster_group", "Rat pack", 108,
                            metadata={"members": [{"monster_id": 10}]})

    class FakeLLM:
        async def chat_json(self, prompt, schema, validate, **kwargs):
            with pytest.raises(ValueError, match="no verified role"):
                validate({"action": "attack_monster_group", "args": {"entity_id": -9}})
            with pytest.raises(ValueError, match="not the encounter starter"):
                validate({"action": "talk_to_npc", "args": {"entity_id": -7}})
            data = validate({"action": "talk_to_npc", "args": {"entity_id": -8}})
            return SimpleNamespace(data=data, timings=SimpleNamespace(as_dict=lambda: {}))

    knowledge = {"quest_focus": {"objective": {"type_id": 0},
                                 "encounter": {"method": "dialogue", "monster": "Rat", "monster_ids": [10]}}}
    action, _, _ = asyncio.run(LocalWorldOrchestrator(FakeLLM()).propose(state, "Do the quest", knowledge))
    assert action.args == {"entity_id": -8}


def test_quest_fallback_cannot_navigate_to_current_map_or_repeat_failed_conversation():
    from dofus_brain.world.orchestrator import LocalWorldOrchestrator

    state = WorldState.empty()
    state.map_id = 101
    state.actors[-7] = Actor(-7, "npc", "Previously tried NPC", cell=100, metadata={"npc_id": 1})
    state.actors[-8] = Actor(-8, "npc", "Other NPC", cell=101, metadata={"npc_id": 2})

    class FakeLLM:
        async def chat_json(self, prompt, **kwargs):
            assert "navigate_to_map" not in kwargs["schema"]["properties"]["action"]["enum"]
            assert "Previously tried NPC" not in prompt
            with pytest.raises(ValueError, match="not an allowed destination"):
                kwargs["validate"]({"action": "navigate_to_map", "args": {"map_id": 101}})
            with pytest.raises(ValueError, match="already ran"):
                kwargs["validate"]({"action": "talk_to_npc", "args": {"entity_id": "-7"}})
            data = {"action": "talk_to_npc", "args": {"entity_id": -8}}
            return SimpleNamespace(data=kwargs["validate"](data), timings=SimpleNamespace(as_dict=lambda: {}))

    action, _, _ = asyncio.run(LocalWorldOrchestrator(FakeLLM()).propose(
        state, "Resolve current quest", {"navigation_targets": [], "excluded_npcs": [-7]}))
    assert action.args == {"entity_id": -8}


def test_invalid_monster_handle_replans_with_typed_live_targets_and_guide():
    from dofus_brain.llm.base import LLMError
    from dofus_brain.world.orchestrator import LocalWorldOrchestrator
    state = WorldState.empty()
    state.map_id, state.coords = 101, (1, 0)
    state.actors[-7] = Actor(-7, "npc", "Kruella Freuz", cell=100, metadata={"npc_id": 2892})
    state.actors[-8] = Actor(-8, "monster_group", cell=102)
    calls = []

    class FakeLLM:
        async def chat_json(self, prompt, **kwargs):
            calls.append(prompt)
            if len(calls) == 1:
                with pytest.raises(ValueError, match="does not contain a current local quest target"):
                    kwargs["validate"]({"action": "attack_monster_group", "args": {"entity_id": -8}})
                raise LLMError("no valid JSON after 2 attempts: group does not contain a current local quest target")
            assert "previous proposal was rejected" in prompt
            assert '"npc":[{"entity_id":-7,"name":"Kruella Freuz","cell":100}]' in prompt
            assert '"matching_npcs_by_name":[{"entity_id":-7,"name":"Kruella Freuz","cell":100}]' in prompt
            assert "Défiez" in prompt
            data = {"action": "talk_to_npc", "args": {"entity_id": -7}}
            kwargs["validate"](data)
            return SimpleNamespace(data=data, timings=SimpleNamespace(as_dict=lambda: {}))

    guide = {"loaded_quest_guide": {"guide": {"sections": ["Vous trouverez Kruella en [1,0].", "Défiez-la."]}},
             "quest_focus": {"objective": {"type_id": 6, "map_id": 101, "protocol_observed": True,
                 "reached": False, "parameters": {"parameter0": 4097},
                 "parameter_labels": {"parameter0": "Kruella Freuz"}}},
             "quest_plan": {"active_quest_plans": [{"objectives": [{"type_id": 6, "map_id": 101,
                 "protocol_observed": True, "reached": False, "parameters": {"parameter0": 4097}}]}]}}
    intent, _, _ = asyncio.run(LocalWorldOrchestrator(FakeLLM()).propose(state, "Complete quest", guide))
    assert intent == WorldIntent("talk_to_npc", {"entity_id": -7}, "")


def test_guide_backed_npc_step_rejects_ordinary_monster_pack():
    from dofus_brain.world.orchestrator import LocalWorldOrchestrator

    state = WorldState.empty()
    state.map_id, state.coords = 303, (4, -17)
    state.actors[-7] = Actor(-7, "npc", "Gredin Crâ", cell=100, metadata={"npc_id": 4408})
    state.actors[-8] = Actor(-8, "monster_group", cell=102)

    class FakeLLM:
        async def chat_json(self, prompt, **kwargs):
            with pytest.raises(ValueError, match="normal pack is not a verified target"):
                kwargs["validate"]({"action": "attack_monster_group", "args": {"entity_id": -8}})
            data = {"action": "talk_to_npc", "args": {"entity_id": -7}}
            kwargs["validate"](data)
            return SimpleNamespace(data=data, timings=SimpleNamespace(as_dict=lambda: {}))

    knowledge = {"loaded_quest_guide": {"guide": {"sections": [
        "Go to [4,-17].", "Speak to Gredin Crâ and choose « S’interposer »."
    ]}}, "quest_focus": {"objective": {"type_id": 0, "map_id": 303}}}
    action, _, _ = asyncio.run(LocalWorldOrchestrator(FakeLLM()).propose(state, "Complete quest", knowledge))
    assert action == WorldIntent("talk_to_npc", {"entity_id": -7}, "")


def test_starter_object_step_rejects_unrelated_live_npc():
    from dofus_brain.llm.base import LLMError
    from dofus_brain.world.orchestrator import LocalWorldOrchestrator
    state = WorldState.empty()
    state.map_id = 101
    state.actors[-7] = Actor(-7, "npc", "Berb", cell=100, metadata={"npc_id": 2892})
    state.interactives[4] = Interactive(4, cell=22, available=True,
        details={"skill_instances": [{"skill_id": 68, "skill_instance_uid": 99123}]})
    calls = []

    class FakeLLM:
        async def chat_json(self, prompt, **kwargs):
            calls.append(prompt)
            if len(calls) == 1:
                with pytest.raises(ValueError, match="first acceptance action is an object"):
                    kwargs["validate"]({"action": "talk_to_npc", "args": {"entity_id": -7}})
                raise LLMError("no valid JSON after 2 attempts: wrong target")
            data = {"action": "use_interactive", "args": {"element_id": 4}}
            kwargs["validate"](data)
            return SimpleNamespace(data=data, timings=SimpleNamespace(as_dict=lambda: {}))

    knowledge = {"quest_starter_evidence": {"kind": "interactive", "target": "offer",
                 "instruction": "Click the posted offer."}}
    intent, _, _ = asyncio.run(LocalWorldOrchestrator(FakeLLM()).propose(state, "Start quest", knowledge))
    assert intent.action == "use_interactive"


def test_world_tools_validate_and_translate_protocol_actions():
    state = WorldState.empty()
    state.map_id = 101
    state.actors[-7] = Actor(-7, "npc", "Anta", cell=100, metadata={"npc_id": 2892})
    state.actors[-8] = Actor(-8, "monster_group", cell=102)
    state.interactives[4] = Interactive(4, cell=22, available=True,
                                        details={"skill_instances": [{"skill_id": 68, "skill_instance_uid": 99123}]})
    state.inventory = {"objects": [{"uid": 55, "gid": 88, "quantity": 2, "position": 63}]}
    tools = WorldToolRegistry(state)
    assert tools.game_intent(WorldIntent("talk_to_npc", {"entity_id": -7})) == GameIntent("npc_action", {"npc_id": 2892, "npc_action_id": 3, "npc_map_id": 101})
    assert tools.game_intent(WorldIntent("attack_monster_group", {"entity_id": -8})) == GameIntent("attack_monster", {"monster_group_id": -8})
    state.dialog = {"stages": [{"message_id": 4, "options": [{"reply_id": 17, "text": "Continue"}]}]}
    assert tools.game_intent(WorldIntent("choose_dialogue_reply", {"reply_id": 17})) == GameIntent("npc_dialog_reply", {"reply_id": 17})
    assert tools.game_intent(WorldIntent("leave_dialogue", {})) == GameIntent("dialog_leave", {})
    assert tools.game_intent(WorldIntent("use_interactive", {"element_id": 4})) == GameIntent("interactive_use", {"element_id": 4, "skill_instance_uid": 99123})
    assert tools.game_intent(WorldIntent("use_inventory_item", {"object_uid": 55})) == GameIntent("object_use", {"object_uid": 55})
    assert tools.game_intent(WorldIntent("equip_inventory_item", {"object_uid": 55, "position": 6})) == GameIntent("object_set_position", {"object_uid": 55, "position": 6, "quantity": 1})
    with pytest.raises(ValueError):
        tools.validate(WorldIntent("choose_dialogue_reply", {"reply_id": 18}))


def test_equipment_slot_name_from_model_is_normalized_before_dispatch():
    state = WorldState.empty()
    state.inventory = {"objects": [{"uid": 55, "gid": 30832, "position": 63}]}
    tools = WorldToolRegistry(state)
    assert tools.validate(WorldIntent("equip_inventory_item", {"object_uid": 55, "position": "Weapon"})).args["position"] == 1
    assert tools.game_intent(WorldIntent("equip_inventory_item", {"object_uid": 55, "position": "arme"})).payload["position"] == 1
    with pytest.raises(ValueError, match="unknown equipment"):
        tools.validate(WorldIntent("equip_inventory_item", {"object_uid": 55, "position": "unknown"}))


def test_equip_resolves_companion_slot_and_rejects_mismatched_items():
    state = WorldState.empty()
    sign = {"uid": 12, "type_id": 169, "position": 63}
    state.inventory = {"objects": [sign, {"uid": 13, "type_id": 16, "position": 63}]}
    tools = WorldToolRegistry(state)
    intent = WorldIntent("equip_inventory_item", {"object_uid": 12})
    assert tools.validate(intent).args == {"object_uid": 12, "position": 28}
    sign["position"] = 28
    assert tools.validate(intent).args["position"] == 28
    with pytest.raises(ValueError, match="does not match"):
        tools.validate(WorldIntent("equip_inventory_item", {"object_uid": 13, "position": "companion"}))
    state.fight_phase = "placement"
    with pytest.raises(ValueError, match="outside a fight"):
        tools.validate(intent)


def test_world_tools_reject_invalid_fight_action():
    with pytest.raises(ValueError):
        WorldToolRegistry(WorldState.empty()).validate(WorldIntent("cast_spell", {"spell_id": 1, "cell": 2}))


def test_world_tools_accept_a_quantity_based_farming_subgoal():
    tools = WorldToolRegistry(WorldState.empty())
    intent = WorldIntent("start_farming_subgoal", {"item_id": 289, "quantity": 10, "region": "Incarnam"})
    assert tools.validate(intent) == intent
    assert tools.game_intent(intent) is None  # the Hub runs the subgoal, not a fake packet
    with pytest.raises(ValueError):
        tools.validate(WorldIntent("start_farming_subgoal", {"item_id": 289, "quantity": 0}))


def test_world_tools_accept_hunt_for_drop_only_with_required_weapon_equipped():
    state = WorldState.empty()
    state.inventory = {"objects": [{"uid": 55, "gid": 30832, "position": 1}]}
    tools = WorldToolRegistry(state)
    action = WorldIntent("start_hunting_subgoal", {"item_id": 90001, "quantity": 1, "region": "Incarnam", "required_weapon_uid": 55})
    assert tools.validate(action) == action
    assert tools.game_intent(action) is None
    state.inventory["objects"][0]["position"] = 63
    with pytest.raises(ValueError, match="not equipped"):
        tools.validate(action)


def test_hunting_tool_accepts_a_named_guide_target():
    tools = WorldToolRegistry(WorldState.empty())
    intent = WorldIntent("start_hunting_subgoal", {"item_id": 55, "quantity": 2, "monster": "Bouftou"})
    assert tools.validate(intent) == intent
    with pytest.raises(ValueError, match="non-empty"):
        tools.validate(WorldIntent("start_hunting_subgoal", {"item_id": 55, "quantity": 2, "monster": "  "}))


def test_hunting_subgoal_keeps_drop_target_and_weapon_across_uid_changes():
    from types import SimpleNamespace
    from dofus_brain.server import Hub
    hub = object.__new__(Hub)
    hub._game_data = SimpleNamespace(item_info=lambda gid: {"name": "Viande Intangible"} if gid == 90001 else {})
    result = {"map_id": 153879299, "map_position": {"area_name": "Incarnam"}, "inventory": {"objects": [{"uid": 55, "gid": 30832, "position": 1}]}}
    goal = hub._make_hunting_subgoal(result, 90001, 1, required_weapon_uid=55)
    assert (goal["target_kind"], goal["resource"], goal["target_quantity"], goal["required_weapon_gid"], goal["min_pack_size"]) == ("monster", "Viande Intangible", 1, 30832, 1)
    assert hub._make_hunting_subgoal(result, 90001, 1, monster=" Bouftou ")["monster"] == "Bouftou"
    assert hub._make_hunting_subgoal(result, 90001, 1, region=153879299)["region"] == "Incarnam"
    with pytest.raises(ValueError, match="not a region"):
        hub._make_hunting_subgoal(result, 90001, 1, region=42)
    result["inventory"]["objects"][0]["position"] = 63
    with pytest.raises(ValueError, match="not equipped"):
        hub._make_hunting_subgoal(result, 90001, 1, required_weapon_uid=55)


def test_world_tools_admit_navigation_only_as_a_hub_expanded_intent():
    state = WorldState.empty()
    state.map_id = 101
    tools = WorldToolRegistry(state)
    intent = WorldIntent("navigate_to_map", {"map_id": 202})
    assert tools.validate(intent) is intent
    assert tools.game_intent(intent) is None
    with pytest.raises(ValueError, match="already"):
        tools.validate(WorldIntent("navigate_to_map", {"map_id": 101}))
    detour = WorldIntent("navigate_to_map", {"map_id": 101, "target_zone_id": 2})
    assert tools.validate(detour) is detour
    with pytest.raises(ValueError, match="target zone"):
        tools.validate(WorldIntent("navigate_to_map", {"map_id": 101, "target_zone_id": 0}))


def test_auction_tools_are_available_to_world_supervisor_and_require_out_of_combat():
    state = WorldState.empty()
    state.map_id = 191104004
    state.market = {"house_open": True, "open": False, "mode": "buy"}
    tools = WorldToolRegistry(state)
    assert {"go_to_resource_auction", "sell_auction_resources"} <= {tool["name"] for tool in tools.schema()}
    assert tools.game_intent(WorldIntent("go_to_resource_auction", {})) is None
    assert tools.game_intent(WorldIntent("sell_auction_resources", {})) is None
    assert tools.observe()["auction"]["mode"] == "buy"
    state.fight_phase = "turn"
    with pytest.raises(ValueError, match="outside combat"):
        tools.validate(WorldIntent("sell_auction_resources", {}))


def test_world_tools_distinguish_missing_navigation_target_from_missing_current_map():
    state = WorldState.empty()
    state.map_id = 101
    with pytest.raises(ValueError, match="target map ID is missing"):
        WorldToolRegistry(state).validate(WorldIntent("navigate_to_map", {"map_id": 0}))
    state.map_id = None
    with pytest.raises(ValueError, match="current map ID is not"):
        WorldToolRegistry(state).validate(WorldIntent("navigate_to_map", {"map_id": 202}))


def test_world_tools_scope_quest_guide_lookup_to_active_quests():
    state = WorldState.empty()
    state.quests = {"active": [{"quest_id": 1649}]}
    tools = WorldToolRegistry(state)
    assert tools.validate(WorldIntent("inspect_active_quests", {})).action == "inspect_active_quests"
    assert tools.game_intent(WorldIntent("get_active_quest_guide", {"quest_id": 1649})) is None
    with pytest.raises(ValueError, match="not active"):
        tools.validate(WorldIntent("get_active_quest_guide", {"quest_id": 999}))


def test_world_tools_gate_spell_and_turn_by_real_turn_state():
    state = WorldState.empty()
    state.fight_phase = "turn"
    state.character = {"cell": 42}
    state.spells = [{"spell_id": 25, "available": True, "min_range": 1, "range": 2}]
    tools = WorldToolRegistry(state)
    assert tools.game_intent(WorldIntent("cast_spell", {"spell_id": 25, "cell": 57})) == GameIntent("fight_cast", {"spell_id": 25, "cell": 57})
    assert tools.game_intent(WorldIntent("end_turn", {})) == GameIntent("fight_turn_finish", {})
    with pytest.raises(ValueError, match="outside known spell range"):
        tools.validate(WorldIntent("cast_spell", {"spell_id": 25, "cell": 140}))


def test_world_tools_enforce_spell_line_and_known_los():
    state = WorldState.empty()
    state.fight_phase, state.character = "turn", {"cell": 42}
    state.spells = [{"spell_id": 9, "available": True, "min_range": 1, "range": 8, "cast_in_line": True, "requires_los": True}]
    tools = WorldToolRegistry(state)
    # 57 is an edge-neighbour of 42 and therefore a legal straight-line cast.
    assert tools.validate(WorldIntent("cast_spell", {"spell_id": 9, "cell": 57})).action == "cast_spell"
    with pytest.raises(ValueError, match="straight line"):
        tools.validate(WorldIntent("cast_spell", {"spell_id": 9, "cell": 58}))
    # Cell 57 lies between 42 and 71 on this Dofus diamond grid.
    state.cells[57].obstacle = True
    with pytest.raises(ValueError, match="line of sight"):
        tools.validate(WorldIntent("cast_spell", {"spell_id": 9, "cell": 71}))


def test_agent_context_exposes_all_actionable_entities_and_terrain():
    state = WorldState.empty()
    state.map_id = 101
    state.cells[7].movable = True
    state.cells[8].obstacle = True
    state.actors[-7] = Actor(-7, "npc", "Anta", cell=100, metadata={"npc_id": 2892})
    state.interactives[4] = Interactive(4, cell=22, name="Wheat", available=True,
                                        details={"skill_instances": [{"skill_instance_uid": 99123}]})
    context = state.agent_context()
    assert context["map"]["terrain"]["walkable_cells"] == [7]
    assert context["map"]["terrain"]["blocked_cells"] == [8]
    assert context["actors"] == [{"entity_id": -7, "kind": "npc", "name": "Anta", "cell": 100,
                                   "level": None, "team": None, "alive": True, "metadata": {"npc_id": 2892}}]
    assert context["interactives"][0]["name"] == "Wheat"
def test_compact_planner_prefers_guide_passage_for_current_coordinates():
    from dofus_brain.world.orchestrator import LocalWorldOrchestrator
    state = {"map": {"coords": [0, -3]}, "actors": [{"name": "A nearby person"}],
             "enabled_interactives": [{"element_id": 123, "name": None}], "quests": {"active": []}}
    knowledge = {"loaded_quest_guide": {"guide": {"sections": [
        "At [1, -2], talk to A nearby person.", "At [0, -3], inspect the memorial."]}}}
    result = LocalWorldOrchestrator._compact_retry_context(state, knowledge)
    assert "inspect the memorial" in result["guide_excerpt"]
    assert "nearby person" not in result["guide_excerpt"]
    assert result["enabled_interactives"][0]["element_id"] == 123


def test_local_guide_keeps_following_instructions_until_next_location():
    from dofus_brain.world.orchestrator import LocalWorldOrchestrator
    state = {"map": {"coords": [2, 3]}, "quests": {"active": []}}
    knowledge = {"loaded_quest_guide": {"guide": {"sections": [
        "At [2,3] visit the object.", "Select the available views.", "At [4,5] return."]}}}
    excerpt = LocalWorldOrchestrator._compact_retry_context(state, knowledge)["guide_excerpt"]
    assert "Select the available views" in excerpt
    assert "return" not in excerpt
