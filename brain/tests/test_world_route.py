import json

import pytest

from dofus_brain.world.world_route import (
    CorridorNotReachable, WorldGraphUnavailable, WorldRouteProvider, route_is_ungated, transition_corridor,
)


def test_surveyed_corridor_can_retrace_confirmed_roleplay_movement_after_a_fight():
    map_id = 106694150
    snapshot = {"map_id": map_id, "character": {"entity_id": 42}, "map_events": [
        {"kind": "map_snapshot", "map_id": map_id, "offset": 1},
        {"kind": "movement", "actor_id": 42, "offset": 2, "path_cells": [245, 232], "end_cell": 232},
        {"kind": "movement", "actor_id": 42, "offset": 4, "path_cells": [217, 232], "end_cell": 232},
    ], "fight_events": [{"kind": "context_creation", "context": 1, "offset": 3}]}
    assert transition_corridor(map_id, 232, 119, snapshot=snapshot)[:2] == (245, 217)
    with pytest.raises(CorridorNotReachable):
        transition_corridor(map_id, 232, 119)


def _graph() -> dict:
    vertex = lambda map_id, zone, uid: {"m_mapId": map_id, "m_zoneId": zone, "m_uid": uid}
    edge = lambda source, target, transition: {"m_from": source, "m_to": target, "m_transitions": [transition]}
    transition = lambda ident, cell: {"m_type": 1, "m_direction": 3, "m_skillId": 0, "m_criterion": "", "m_transitionMapId": ident + 1000, "m_cellId": cell, "m_id": ident}
    a, b, c = vertex(10, 1, 1), vertex(11, 1, 2), vertex(12, 2, 3)
    return {
        "m_vertices": {"10": {"1": a}, "11": {"1": b}, "12": {"2": c}},
        "m_outgoingEdges": {
            "1": {"m_edgeList": [edge(a, b, transition(101, 77)), edge(a, c, transition(102, 78))]},
            "2": {"m_edgeList": [edge(b, c, transition(103, 79))]},
        },
    }


def test_routes_explicit_transition_data(tmp_path) -> None:
    path = tmp_path / "world-graph.json"
    path.write_text(json.dumps(_graph()))
    result = WorldRouteProvider(path).route(10, 12)
    assert result["hops"] == 1
    assert result["steps"] == [{"from_map_id": 10, "from_zone_id": 1, "to_map_id": 12, "to_zone_id": 2,
                                "type": 1, "direction": 3, "skill_id": 0, "criterion": "",
                                "transition_map_id": 1102, "cell_id": 78, "id": 102}]


def test_ungated_graph_route_takes_priority_over_guide_travel_fallback():
    route = {"steps": [{"criterion": ""}, {"criterion": "  "}]}
    assert route_is_ungated(route)
    assert not route_is_ungated({"found": False})
    route["steps"][-1]["criterion"] = "Qa=1635"
    assert not route_is_ungated(route)


def test_habitat_route_checks_live_quest_achievement_and_wallet_gates():
    from dofus_brain.world.world_route import route_access_weapons

    route = {"steps": [{"criterion": "(Qf=2149&PK>99)"}, {"criterion": "(PK>499&OA=272)"}]}
    snapshot = {
        "quests": {"completed": [{"quest_id": 2149}]},
        "achievements": {"completed": [{"achievement_id": 272}]},
        "inventory": {"observed": True, "kamas": 500},
    }
    assert route_access_weapons(route, snapshot) == frozenset()
    assert route_access_weapons(route, {**snapshot, "achievements": {}}) is None
    assert route_access_weapons(route, {**snapshot, "inventory": {"observed": True, "kamas": 499}}) is None
    assert route_access_weapons(route, {**snapshot, "inventory": {"kamas": 500}}) is None
    route["steps"].append({"criterion": "POE960,1|PO>42,0"})
    assert route_access_weapons(route, snapshot) == frozenset({960})
    route["steps"].append({"criterion": "Qf=2149&PO>960,0&CE>0"})
    assert route_access_weapons(route, snapshot) is None
    snapshot["inventory"]["objects"] = [{"gid": 960, "quantity": 1}]
    assert route_access_weapons(route, snapshot) is None
    snapshot["character"] = {"energy_points": 0}
    assert route_access_weapons(route, snapshot) is None
    snapshot["character"]["energy_points"] = 1851
    assert route_access_weapons(route, snapshot) == frozenset({960})
    route["steps"].append({"criterion": "unknown=1"})
    assert route_access_weapons(route, snapshot) is None


def test_unfinished_quest_gate_is_a_dependency_not_permission_to_travel():
    from dofus_brain.world.world_route import route_access_requirements, route_access_weapons

    route = {"steps": [{"criterion": ""}, {"criterion": "(Qf=230|OA=272)"}, {"criterion": "POE960,1"}]}
    snapshot = {"quests": {"completed": []}}
    assert route_access_requirements(route, snapshot, plan_quests=True) == (frozenset({960}), frozenset({230}))
    assert route_access_weapons(route, snapshot) is None
    snapshot["achievements"] = {"completed": [{"achievement_id": 272}]}
    assert route_access_requirements(route, snapshot, plan_quests=True) == (frozenset({960}), frozenset())
    route["steps"].append({"criterion": "CE>0"})
    assert route_access_requirements(route, snapshot, plan_quests=True) is None


def test_batched_hop_counts_preserve_direction_and_split_map_zones(tmp_path):
    graph = _graph()
    graph["m_vertices"]["11"]["2"] = {"m_mapId": 11, "m_zoneId": 2, "m_uid": 4}
    graph["m_outgoingEdges"]["2"]["m_edgeList"] = []
    graph["m_outgoingEdges"]["4"] = {"m_edgeList": [{"m_to": {"m_uid": 3},
        "m_transitions": [{"m_criterion": "PL>20"}]}]}
    graph["m_outgoingEdges"]["1"]["m_edgeList"].pop()
    path = tmp_path / "world-graph.json"
    path.write_text(json.dumps(graph))
    world = WorldRouteProvider(path)
    assert world.hop_counts(10, {10, 11, 12, 99}) == {10: 0, 11: world.route(10, 11)["hops"]}
    assert world.hop_counts(11, {10, 12}) == {12: world.route(11, 12)["hops"]}


def test_quest_objective_transition_requires_explicit_bounded_conjunction(tmp_path):
    graph = _graph()
    item = graph["m_outgoingEdges"]["1"]["m_edgeList"][0]["m_transitions"][0]
    item.update({"m_type": 32, "m_skillId": 184, "m_criterion": "(Qa=1635&Qo>9783&Qo<9785)"})
    path = tmp_path / "world.json"
    path.write_text(json.dumps(graph))
    provider = WorldRouteProvider(path)
    assert [edge.id for edge in provider.quest_objective_transitions(1635, 9784)] == [101]
    assert provider.quest_objective_transitions(1635, 9783) == []
    assert provider.quest_objective_transitions(1636, 9784) == []


def test_quest_transition_condition_rejects_unverified_or_contradictory_terms():
    from dofus_brain.world.world_route import _active_quest_range_matches
    core = "(Qa=1635&Qo>9783&Qo<9785)"
    assert _active_quest_range_matches("((Qa=1635&Qo>9783)|Qf=1635)&" + core, 1635, 9784)
    assert not _active_quest_range_matches(core + "&Qf=1635", 1635, 9784)
    assert not _active_quest_range_matches(core + "&PL>20", 1635, 9784)
    assert not _active_quest_range_matches("!" + core, 1635, 9784)
    assert not _active_quest_range_matches(core + "&Qf=9999", 1635, 9784)


def test_quest_conditioned_route_needs_unique_edge_and_completed_previous_objective():
    from types import SimpleNamespace
    from dofus_brain.server import Hub
    edge = SimpleNamespace(from_map_id=10, to_map_id=11, id=101)
    hub = object.__new__(Hub)
    hub._world_routes = SimpleNamespace(quest_objective_transitions=lambda q, o: [edge])
    hub.world_route_payload = lambda target, result: {"found": True, "execution": {"ready": True}, "steps": [{"id": 101}]}
    objective = {"objective_id": 9784, "type_name": "#1", "reached": False, "protocol_observed": True}
    quest = {"quest_id": 1635, "objectives": [{"objective_id": 9783, "reached": True}, objective]}
    assert hub._quest_conditioned_transition_step(quest, objective, {"map_id": 9}).intent.args["map_id"] == 10
    assert hub._quest_conditioned_transition_step(quest, objective, {"map_id": 10}).intent.args["map_id"] == 11
    quest["objectives"][0]["reached"] = False
    assert hub._quest_conditioned_transition_step(quest, objective, {"map_id": 10}) is None


def test_regional_routes_reuse_bounded_source_trees(tmp_path):
    path = tmp_path / "world.json"
    path.write_text(json.dumps(_graph()))
    provider = WorldRouteProvider(path)
    assert provider.route(10, 11)["hops"] == 1
    key = (((10, 1),), frozenset())
    tree = provider._route_trees[key]
    assert provider.route(10, 12)["hops"] == 1
    assert provider._route_trees[key] is tree
    provider.route(11, 12)
    provider.route(12, 12)  # same-map routes need no search tree
    assert len(provider._route_trees) <= 2


def test_excluding_a_click_transition_uses_the_next_route(tmp_path):
    path = tmp_path / "world.json"
    path.write_text(json.dumps(_graph()))
    provider = WorldRouteProvider(path)
    assert [step["id"] for step in provider.route(10, 12)["steps"]] == [102]
    route = provider.route(10, 12, excluded=frozenset({(10, 12, 78, 102)}))
    assert [step["id"] for step in route["steps"]] == [101, 103]
    assert [step["id"] for step in provider.route(10, 12)["steps"]] == [102]


def test_concurrent_route_requests_share_valid_graph_and_bounded_cache(tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    path = tmp_path / "world.json"
    path.write_text(json.dumps(_graph()))
    provider = WorldRouteProvider(path)
    pairs = [(10, 11), (10, 12), (11, 12)] * 12
    with ThreadPoolExecutor(max_workers=6) as pool:
        results = list(pool.map(lambda pair: provider.route(*pair), pairs))
    assert all(result["source_map_id"] == source and result["target_map_id"] == target
               and result["hops"] == 1 for result, (source, target) in zip(results, pairs))
    assert len(provider._route_trees) <= 2


def test_route_prefers_fewer_unknown_conditions_even_with_more_hops(tmp_path):
    graph = _graph()
    direct = graph["m_outgoingEdges"]["1"]["m_edgeList"][1]["m_transitions"]
    direct[0]["m_criterion"] = "Qf=123"
    direct.append({**direct[0], "m_id": 999, "m_criterion": ""})
    path = tmp_path / "world.json"
    path.write_text(json.dumps(graph))
    route = WorldRouteProvider(path).route(10, 12)
    assert route["hops"] == 1 and route["steps"][0]["id"] == 999
    direct.pop()
    path.write_text(json.dumps(graph))
    route = WorldRouteProvider(path).route(10, 12)
    assert route["hops"] == 2 and all(not step["criterion"] for step in route["steps"])


def test_lfs_pointer_fails_closed(tmp_path) -> None:
    path = tmp_path / "world-graph.json"
    path.write_text("version https://git-lfs.github.com/spec/v1\noid sha256:abc\n")
    provider = WorldRouteProvider(path)
    assert provider.status()["available"] is False
    with pytest.raises(WorldGraphUnavailable, match="Git-LFS pointer"):
        provider.route(10, 12)


def test_split_map_routes_from_player_side_not_unreachable_shortcut(tmp_path):
    from types import SimpleNamespace
    from dofus_brain.server import Hub
    graph = _graph()
    other_side = {"m_mapId": 10, "m_zoneId": 2, "m_uid": 4}
    destination = graph["m_vertices"]["12"]["2"]
    graph["m_vertices"]["10"]["2"] = other_side
    graph["m_outgoingEdges"]["4"] = {"m_edgeList": [{"m_from": other_side, "m_to": destination,
        "m_transitions": [{"m_type": 1, "m_direction": 3, "m_skillId": 0, "m_criterion": "", "m_transitionMapId": 12, "m_cellId": 20, "m_id": 10}]}]}
    # Remove the direct edge from zone 1: only zone 2 can use it.
    graph["m_outgoingEdges"]["1"]["m_edgeList"].pop()
    path = tmp_path / "world.json"
    path.write_text(json.dumps(graph))
    hub = object.__new__(Hub)
    hub._world_routes = WorldRouteProvider(path)
    hub._map_assets = SimpleNamespace(linked_zone=lambda map_id, cell_id: 1 if cell_id == 77 else None)
    result = hub.world_route_payload(12, {"map_id": 10, "character": {"cell": 77}})
    assert result["source_zone"] == 1
    assert [step["to_map_id"] for step in result["steps"]] == [11, 12]
    missing = hub.world_route_payload(12, {"map_id": 10, "character": {}})
    assert not missing["found"] and "multiple disconnected" in missing["reason"]


def test_map_linked_zone_comes_from_actual_cell_and_high_bits():
    from dofus_brain.world.map_data import MapAssetProvider
    provider = MapAssetProvider()
    provider.load = lambda _: {"mapData": {"cellsData": [
        {"cellNumber": 100, "linkedZone": 0x2F}, {"cellNumber": 5, "linkedZone": 0x10}]}}
    assert provider.linked_zone(10, 100) == 2
    assert provider.linked_zone(10, 5) == 1
    assert provider.linked_zone(10, 6) is None


def test_route_can_leave_and_reenter_same_map_to_reach_other_side(tmp_path):
    graph = _graph()
    other = {"m_mapId": 10, "m_zoneId": 2, "m_uid": 4}
    source = graph["m_vertices"]["12"]["2"]
    graph["m_vertices"]["10"]["2"] = other
    graph["m_outgoingEdges"]["3"] = {"m_edgeList": [{"m_from": source, "m_to": other,
        "m_transitions": [{"m_type": 1, "m_direction": 3, "m_skillId": 0, "m_criterion": "", "m_transitionMapId": 10, "m_cellId": 20, "m_id": 10}]}]}
    path = tmp_path / "world.json"
    path.write_text(json.dumps(graph))
    route = WorldRouteProvider(path).route(10, 10, source_zone_id=1, target_zone_id=2)
    assert route["hops"] == 2
    assert [(s["to_map_id"], s["to_zone_id"]) for s in route["steps"]] == [(12, 2), (10, 2)]
