from dofus_brain.world.state import WorldState


def test_world_state_reduces_actors_and_paths() -> None:
    state = WorldState.from_scan({
        "groups": [{"entity_id": -1, "cell": 231, "members": [{"monster_id": 3250}]}],
        "players": [{"entity_id": 42, "name": "Cra", "cell": 317}],
        "fight_events": [
            {"kind": "fighter_show", "actor_id": -1, "cell": 231, "team": 1},
            {"kind": "movement", "actor_id": -1, "path_cells": [231, 245, 259], "end_cell": 259, "turn": 1},
            {"kind": "death", "dead_id": -1, "turn": 2},
        ],
    })
    assert state.actors[-1].cell == 259
    assert state.actors[-1].alive is False
    assert state.movement_paths == [{"actor_id": -1, "cells": [231, 245, 259], "turn": 1}]
    assert state.actor_ids_at(259) == []


def test_world_state_marks_saved_terrain() -> None:
    state = WorldState.from_scan({"map_id": 42, "terrain": {
        "map_id": 42, "walkable_cells": [cell for cell in range(560) if cell not in {10, 11}],
        "blocked": [10], "holes": [11], "red": [12], "blue": [13],
    }})
    assert state.cells[10].obstacle is True and state.cells[10].movable is False
    assert state.cells[11].movable is None
    assert state.cells[12].start_team == "red"
    assert state.cells[13].start_team == "blue"


def test_world_state_respects_walkable_list_without_a_redundant_blocked_list():
    state = WorldState.from_scan({"map_id": 42, "terrain": {"map_id": 42, "walkable_cells": [10, 11]}})
    assert state.cells[10].movable is True and not state.cells[10].obstacle
    assert state.cells[12].movable is False and state.cells[12].obstacle


def test_world_state_does_not_fabricate_all_walkable_map_without_exact_terrain() -> None:
    state = WorldState.from_scan({"map_id": 42})
    assert all(cell.movable is None for cell in state.cells.values())
    assert not any(cell.obstacle for cell in state.cells.values())


def test_roleplay_obstacle_updates_preserve_static_terrain():
    result = {"map_id": 42, "terrain": {"map_id": 42, "walkable_cells": list(range(560)),
                                        "blocked": [12]},
              "map_events": [{"kind": "map_snapshot", "map_id": 42, "offset": 1,
                              "obstacles": [{"cell": 11, "closed": True}]}]}
    state = WorldState.from_scan(result)
    assert state.cells[11].obstacle and not state.cells[11].movable
    result["map_events"].append({"kind": "obstacle_update", "offset": 2,
                                 "obstacles": [{"cell": 11, "closed": False}, {"cell": 12, "closed": False}]})
    state = WorldState.from_scan(result)
    assert state.cells[11].movable and state.cells[12].obstacle


def test_fight_obstacle_replay_keeps_only_latest_list_and_static_walls():
    result = {"map_id": 42, "fight": {"active": True, "map_id": 42, "dynamic_blocked": [13]},
              "terrain": {"map_id": 42, "walkable_cells": list(range(560)), "blocked": [12]},
              "fight_events": [{"kind": "obstacle_update", "obstacles": [{"cell": 11, "closed": True}]},
                               {"kind": "obstacle_update", "obstacles": [{"cell": 13, "closed": True},
                                                                           {"cell": 12, "closed": False}]}]}
    state = WorldState.from_scan(result)
    assert state.cells[11].movable
    assert state.cells[12].obstacle and state.cells[13].obstacle


def test_fight_state_tracks_phase_and_placement_ack() -> None:
    state = WorldState.from_scan({
        "fight": {"active": True, "map_id": 123, "fighters": [{"id": 10, "cell": 100, "team": 0}]},
        "fight_events": [
            {"kind": "fighter_show", "actor_id": 10, "cell": 100, "team": 0},
            {"kind": "placement_possible", "cells": [100, 101, 102]},
            {"kind": "placement_update", "actor_id": 10, "cell": 101},
            {"kind": "turn_marker", "actor_id": 10, "turn": 1},
        ],
    })
    assert state.fight_phase == "turn"
    assert state.fight_turn == 1
    assert state.fight_actor_id == 10
    assert state.legal_placement_cells == {100, 101, 102}
    assert state.actors[10].cell == 101


def test_fight_state_uses_current_turn_owner_from_snapshot() -> None:
    # A compact live snapshot is also used by profile-scoped passive capture,
    # where consumers must not infer the current owner from stale replay data.
    state = WorldState.from_scan({
        "fight": {"active": True, "phase": "turn", "turn": 7, "actor_id": 42,
                  "map_id": 123, "fighters": [{"id": 42, "cell": 101, "team": 0}]},
        "fight_events": [],
    })
    assert state.fight_phase == "turn"
    assert state.fight_turn == 7
    assert state.fight_actor_id == 42


def test_fight_teams_are_relative_to_the_confirmed_player_not_hard_coded() -> None:
    """Current live Dofus uses team 1 for the player and team 5 for monsters."""
    state = WorldState.from_scan({
        "character": {"entity_id": 42},
        "fight": {"active": True, "phase": "turn", "turn": 1, "actor_id": 42, "map_id": 123,
                  "fighters": [
                      {"id": 42, "name": "Cra", "cell": 226, "team": 1},
                      {"id": -1, "name": "Tournesol", "cell": 298, "team": 5},
                  ]},
    })
    assert state.actors[42].kind == "player"
    assert state.actors[-1].kind == "monster"
    assert state.actors[42].team == 1 and state.actors[-1].team == 5


def test_world_state_exposes_safe_action_affordances() -> None:
    state = WorldState.from_scan({
        "groups": [{"entity_id": -1, "cell": 231, "members": [{"monster_id": 3250}]}],
        "players": [{"entity_id": 42, "name": "Cra", "cell": 317}],
        "interactives": [{"id": 9, "cell": 81, "name": "Ortie", "available": True, "skills": [68]}],
        "map_events": [{"kind": "map_snapshot", "actors": [
            {"entity_id": -1, "kind": "monster_group", "cell": 231, "metadata": {"members": [{"monster_id": 3250}]}},
            {"entity_id": -2, "kind": "npc", "name": "Anta Brok", "cell": 123, "metadata": {}},
        ]}],
        "dialog": {"stages": [{"options": [{"reply_id": 17, "text": "Continue"}]}]},
    })
    actions = state.to_json()["affordances"]
    assert {action["kind"] for action in actions} == {"attack", "talk", "use", "dialog_reply"}
    assert next(action for action in actions if action["kind"] == "talk")["label"] == "Anta Brok"
    assert next(action for action in actions if action["kind"] == "dialog_reply")["reply_id"] == 17
    attack = next(action for action in actions if action["kind"] == "attack")
    assert attack["label"] == "Monster 3250"
    assert attack["members"] == [{"name": "Monster 3250", "level": None, "monster_id": 3250}]
    compact = state.agent_context()
    assert compact["map"]["in_fight"] is False
    assert "cells" not in compact and "events" not in compact
    assert compact["affordances"] == actions


def test_agent_context_compacts_inventory_spells_quests_and_dialogue() -> None:
    state = WorldState.from_scan({
        "inventory": {"kamas": 321, "weight": 17, "weight_max": 100, "objects": [
            {"uid": 1, "gid": 44, "name": "Ash wood", "quantity": 3, "container": "bag"},
            {"uid": 2, "gid": 44, "name": "Ash wood", "quantity": 7, "container": "bag"},
            {"uid": 3, "gid": 45, "name": "Starter hat", "quantity": 1, "container": "equipped", "position": 6, "position_name": "Hat"},
        ]},
        "spells": [{"spell_id": 9, "name": "Magic Arrow", "available": True, "ap_cost": 3, "range": 8}],
        "shortcuts": [{"kind": "spell", "spell_id": 9, "slot": 2}],
        "quests": {"active": [{"quest_id": 12, "name": "First steps", "step_id": 4, "step_name": "Talk",
                                  "objectives": [{"objective_id": 22, "reached": False, "description": "Visit Anta", "coords": {"x": 4, "y": -18}}]}],
                   "completed": [{"quest_id": 1}]},
        "dialog": {"npc_name": "Anta", "npc_id": 7, "actor_id": -9, "stages": [
            {"message_id": 100, "text": "Hello", "options": [{"reply_id": 1, "text": "Continue"}]},
            {"message_id": 101, "text": "Choose", "options": [{"reply_id": 2, "text": "Leave"}]},
        ]},
    })
    context = state.agent_context()
    assert context["inventory"] == {
        "kamas": 321, "pods": {"used": 17, "max": 100, "percent": 17.0},
        "items": [
            {"name": "Starter hat", "item_id": 45, "level": None, "container": "equipped", "slot": "Hat", "quantity": 1, "object_uids": [3]},
            {"name": "Ash wood", "item_id": 44, "level": None, "container": "bag", "slot": None, "quantity": 10, "object_uids": [1, 2]},
        ],
    }
    assert context["spells"] == [{"spell_id": 9, "name": "Magic Arrow", "available": True, "ap_cost": 3, "range": 8, "slot": 2}]
    assert context["quests"] == {"active": [{"quest_id": 12, "name": "First steps", "step_id": 4, "step": "Talk", "objectives": [
        {"objective_id": 22, "reached": False, "description": "Visit Anta", "type_name": None, "completion": None, "coords": {"x": 4, "y": -18}, "map_id": None},
    ]}], "completed_count": 1}
    assert context["dialog"] == {"npc": "Anta", "npc_id": 7, "actor_id": -9, "stage": 2,
                                  "history": [{"message_id": 100, "text": "Hello", "options": [{"reply_id": 1, "text": "Continue"}]}],
                                  "current": {"message_id": 101, "text": "Choose", "options": [{"reply_id": 2, "text": "Leave"}]}}


def test_removed_map_actor_is_not_available_to_planner():
    from dofus_brain.world.state import WorldState

    state = WorldState.from_scan({"map_id": 1, "map_events": [
        {"offset": 10, "kind": "map_snapshot", "actors": [
            {"entity_id": -20002, "kind": "monster_group", "cell": 226},
        ]},
        {"offset": 11, "kind": "element_removed", "element_id": -20002},
    ]})
    assert -20002 not in state.actors
    assert not any(action["kind"] == "attack" for action in state.affordances())


def test_current_fight_does_not_replay_fighters_from_previous_fight():
    from dofus_brain.world.state import WorldState

    state = WorldState.from_scan({"character": {"entity_id": 10}, "fight": {
        "active": True, "phase": "turn", "actor_id": 10, "turn": 1, "map_id": 2,
        "fighters": [{"id": 10, "cell": 120, "team": 1}, {"id": -1, "cell": 150, "team": 2}],
    }, "fight_events": [
        {"kind": "fighter_show", "actor_id": -99, "cell": 5, "team": 2},
        {"kind": "fight_result"},
        {"kind": "context_creation", "context": 1},
        {"kind": "fighter_show", "actor_id": -1, "cell": 150, "team": 2},
        {"kind": "turn_marker", "actor_id": 10, "turn": 1},
    ]})
    assert -99 not in state.actors
    assert state.fight_phase == "turn" and state.fight_actor_id == 10
