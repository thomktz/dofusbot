import asyncio
import json
from types import SimpleNamespace

from dofus_brain.guide_library import (GuideLibrary, guide_objective_progress, guide_progress, guide_quest_scope,
                                      guide_start_only_ids, next_guide_quest)
from dofus_brain.guide_resolver import GuideResolver
from dofus_brain.server import Hub


def as_page(props):
    return ('<script data-page="app" type="application/json">' + json.dumps({"props": props}) + "</script>").encode()


def test_guide_objective_progress_counts_all_scoped_quests_and_live_steps():
    def step(step_id, *objectives):
        return {"step_id": step_id, "objectives": [{"objective_id": ident} for ident in objectives]}

    records = {1: [step(10, 11, 12)], 2: [step(20, 21), step(22, 23, 24)],
               3: [step(30, 31, 32)]}
    game = SimpleNamespace(quest_record=lambda ident: {"steps": records.get(ident, [])})
    journal = {"snapshot_observed": True, "completed": [{"quest_id": 1}],
               "active": [{"quest_id": 2, "step_id": 22, "objectives": [
                   {"objective_id": 23, "reached": True}, {"objective_id": 24, "reached": False}]},
                          {"quest_id": 4}]}
    assert guide_objective_progress([1, 2, 3, 4], {"quests": journal}, game, start_only={4}) == {
        "completed": 5, "total": 8,
    }
    assert guide_objective_progress([1, 2], {}, game) is None


def test_catalog_indexes_quests_regions_successes_and_recomputes_progress(tmp_path):
    catalog = as_page({"guides": [{"id": 2, "name": "[GP1] Incarnam Astrub", "lang": "fr", "tag_ids": [3]}],
                       "tags": [{"id": 3, "name": "quest"}]})
    guide = as_page({"guide": {"id": 2, "name": "Incarnam Astrub", "steps": [
        {"order": 1, "map": "Astrub", "pos_x": 1, "pos_y": -20, "web_text":
         '<div data-type="quest-block" questname="Petite enquête" status="start"><p>Parlez à Gardien.</p></div>'}
    ]}})
    game = SimpleNamespace(quest_info=lambda ident: {"name": "Petite enquête"},
                           search_quests=lambda query, limit: [{"quest_id": 41, "name": query}],
                           quest_graph=lambda ident: {"success_groups": [{"name": "Périple astrubien"}]})
    path = tmp_path / "catalog.json"
    library = GuideLibrary(GuideResolver(fetcher=lambda url: guide if url.endswith("/2") else catalog), game, path)
    assert library.catalog({})["guides"][0]["name"] == "Incarnam & Astrub"
    detail = library.detail(2)
    assert {"Petite enquête", "Astrub", "Périple astrubien", "gardien"} <= set(detail["search"])
    assert guide_progress(detail["quests"], {})["percent"] is None
    journal = {"snapshot_observed": True, "active": [{"quest_id": 41}], "completed": []}
    first = library.catalog({"quests": journal})["guides"][0]["progress"]
    assert first["percent"] == 0 and first["active"] == [41]
    journal["completed"] = [{"quest_id": 41}]
    offline = GuideLibrary(GuideResolver(fetcher=lambda url: b""), game, path)
    updated = offline.catalog({"quests": journal})["guides"][0]["progress"]
    assert updated["percent"] == 100 and updated["active"] == []


def test_resume_picks_unfinished_quest_in_guide_order_and_expands_prerequisites():
    game = SimpleNamespace(quest_graph=lambda ident: {"prerequisites": [{"quest_id": 99}] if ident == 41 else []})
    assert next_guide_quest([30, 41, 12], {30}, set(), game) == 99
    assert next_guide_quest([30, 41, 12], {30, 99}, set(), game) == 41
    assert next_guide_quest([30, 41, 12], {30}, {99}, game) == 12
    assert next_guide_quest([30, 41, 12], {30, 41, 12}, set(), game) is None


def test_target_scope_keeps_mandatory_quests_and_leaves_alternatives_to_live_planner():
    branches = {4: [[3, 5], [3, 6]], 3: [[2]], 2: [[9]], 9: [[1]]}
    game = SimpleNamespace(quest_graph=lambda ident: {"prerequisite_branches": branches.get(ident, [[]])})
    quests = [{"id": ident} for ident in (1, 7, 2, 5, 6, 3, 4)]
    assert [quest["id"] for quest in guide_quest_scope(quests, 4, game)] == [1, 2, 3, 4]
    assert next_guide_quest([1, 2, 3, 4], {1, 2, 3, 6, 9}, set(), game) == 4


def test_guide_finishes_the_access_quest_before_routing_to_an_active_objective():
    game = SimpleNamespace(quest_graph=lambda _: {})
    objective = {"objective_id": 16267, "reached": False}
    snapshot = {"quests": {"active": [{"quest_id": 2192, "objectives": [objective]}]}}
    assert next_guide_quest([2192], set(), set(), game, snapshot=snapshot) == 2149
    assert next_guide_quest([2192], {2149}, set(), game, snapshot=snapshot) == 2192
    objective["reached"] = True
    assert next_guide_quest([2192], set(), set(), game, snapshot=snapshot) == 2192
    snapshot["quests"]["active"].append({"quest_id": 2149, "objectives": [{"objective_id": 16323}]})
    assert next_guide_quest([2192], set(), set(), game, snapshot=snapshot) == 2149
    assert next_guide_quest([2192], {2149}, set(), game, snapshot=snapshot) == 2192


def test_guide_uses_completed_or_branch_and_skips_unavailable_class_quests():
    from dofus_brain.guide_library import guide_quest_availability

    branches = {1960: [[704], [1971], [1963]], 1962: [[1960]]}
    game = SimpleNamespace(quest_graph=lambda ident: {"prerequisite_branches": branches.get(ident, [[]])},
                           character_breed_from_spells=lambda _: 9,
                           excludes_quest_breed=lambda ident, breed: breed == 9 and ident in {704, 1963})
    snapshot = {"quests": {"snapshot_observed": True, "completed": [{"quest_id": 1971}]}}
    allowed = guide_quest_availability(game, snapshot)
    assert next_guide_quest([704, 1960, 1999], {1971}, set(), game, allowed=allowed) == 1960
    assert next_guide_quest([1960, 1999], set(), set(), game, allowed=allowed) == 1971
    assert next_guide_quest([1962, 1999], {1971}, {1960}, game, allowed=allowed) == 1999
    assert guide_progress([{"id": 704}, {"id": 1960}, {"id": 1971}], snapshot, game)["percent"] == 50


def test_guide_uses_live_quest_stage_and_maps_from_the_same_class_branch():
    criterion = "(Qf=1973&PG=11&Pm=192939018)|(Qf=1971&PG=9&Pm=188744198)"
    records = {1960: {"start_criterion": criterion, "start_positions": [
        {"mapId": 192939018, "npcId": 4347}, {"mapId": 188744198, "npcId": 4333}]},
        1984: {"start_criterion": "(Qa=1960&Qo>13932)|Qf=1960"}}
    game = SimpleNamespace(quest_graph=lambda ident: {"quest": records[ident]},
                           character_breed_from_spells=lambda _: 9)
    hub = object.__new__(Hub)
    hub._game_data = game
    snapshot = {"map_id": 192939018, "quests": {"completed": [{"quest_id": 1971}], "active": []}}
    assert hub._quest_start_positions(records[1960], snapshot) == [{"mapId": 188744198, "npcId": 4333}]
    assert next_guide_quest([1984], {1971}, set(), game, snapshot=snapshot) == 1960
    snapshot["quests"]["active"] = [{"quest_id": 1960, "objectives": [{"objective_id": 13931}]}]
    assert next_guide_quest([1984], {1971}, set(), game, snapshot=snapshot) == 1960
    snapshot["quests"]["active"][0]["objectives"][0]["objective_id"] = 13933
    assert next_guide_quest([1984], {1971}, set(), game, snapshot=snapshot) == 1984


def test_guide_progress_distinguishes_start_only_from_full_quests():
    steps = [{"lines": [{"quest_id": 1, "phase": "start", "text": "Prenez le message pour lancer la quête."},
                        {"quest_id": 2, "phase": "start", "text": "Accepter la quête."},
                        {"quest_id": 2, "phase": "in_progress"}, {"quest_id": 1, "phase": "setup"}]}]
    required = guide_start_only_ids(steps)
    assert required == {1}
    journal = {"snapshot_observed": True, "active": [{"quest_id": 1}, {"quest_id": 2}], "completed": []}
    progress = guide_progress([{"id": 1}, {"id": 2}], {"quests": journal}, start_only=required)
    assert progress["completed_ids"] == progress["activated_only_ids"] == [1]
    assert progress["active"] == [2]
    assert journal["completed"] == []


def test_guide_progress_requires_hand_in_when_its_tag_says_start():
    quest = "Scaéroplane à très grande vitesse"
    steps = [{"lines": [
        {"quest_id": 239, "quest": quest, "phase": "start",
         "text": f"Parlez à Spitte Fayeur pour lancer la quête {quest}."},
        {"quest_id": 239, "quest": quest, "phase": "start",
         "text": f"Reparlez lui et Donner les objets pour finir la quête {quest}."},
    ]}]
    journal = {"snapshot_observed": True, "active": [{"quest_id": 239}], "completed": []}
    start_only = guide_start_only_ids(steps)
    assert start_only == set()
    assert guide_progress([{"id": 239}], {"quests": journal}, start_only=start_only)["completed"] == 0


def test_start_guide_binds_character_and_registered_quest_ids(tmp_path):
    from dofus_brain.world.goal_runner import AgentGoalStore

    async def scenario():
        hub = object.__new__(Hub)
        hub.account_manager = SimpleNamespace(active_account_id=0)
        hub._active_profile_id = "cra"
        hub._agent_goals = {}
        hub._agent_goal_store = AgentGoalStore(tmp_path)
        hub._guide_goal_checkpoint = lambda character, guide: AgentGoalStore(tmp_path / str(character) / str(guide))
        hub._guide_library = SimpleNamespace(detail=lambda ident: {"name": "Mysteries", "quests": [{"id": 42}], "steps": []})
        hub._selected_result = lambda: {"character": {"entity_id": 11},
                                        "quests": {"snapshot_observed": True, "active": [], "completed": []}}
        hub.agent_goal_payload = lambda account: {"kind": hub._agent_goals[account].job_kind}
        hub.broadcast = lambda *args: None

        async def advance(account):
            assert hub._agent_goals[account].job_spec["guide_goal"] == {
                "id": 2, "character_id": 11, "quest_ids": [42], "start_only_ids": [], "milestone_version": 2,
            }

        hub._advance_agent_goal = advance
        assert await hub.start_guide_goal(2) == {"kind": "questing"}
        assert hub._agent_goal_store.load(0).job_spec["classification_source"] == "ganymede"

    asyncio.run(scenario())


def test_library_http_reads_updated_quest_progress_and_indexes_public_selection(config_dir, tmp_path):
    import httpx

    from dofus_brain.config import BrainConfig
    from dofus_brain.mock_control import MockController
    from dofus_brain.server import create_app

    async def scenario():
        app = create_app(mock=True, controller=MockController(), config=BrainConfig.load(config_dir))
        hub = app.state.hub
        catalog_page = as_page({"guides": [
            {"id": 2, "name": "Incarnam Astrub", "status": "gp"},
            {"id": 3, "name": "Draft", "status": "draft"},
        ]})
        guide_page = as_page({"guide": {"id": 2, "name": "Incarnam Astrub", "steps": [
            {"order": 1, "web_text": '<div data-type="quest-block" questname="Mysteries" status="start"><p>Parlez au gardien.</p></div>'}
        ]}})
        game = SimpleNamespace(quest_info=lambda ident: {"name": "Mysteries"},
                               search_quests=lambda query, limit: [{"quest_id": 41, "name": query}],
                               quest_graph=lambda ident: {})
        hub._game_data = game
        hub._guide_library = GuideLibrary(
            GuideResolver(fetcher=lambda url: guide_page if url.endswith("/2") else catalog_page), game, tmp_path / "library.json")
        journal = {"active": [{"quest_id": 41}], "completed": [], "snapshot_observed": True}
        hub._selected_result = lambda: {"character": {"entity_id": 11, "name": "Cra"}, "quests": journal}
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            response = await client.get("/api/agent/guide-library")
            assert [guide["id"] for guide in response.json()["guides"]] == [2]
            response = await client.post("/api/agent/guide-library/index", json={"ids": [2, 3]})
            assert response.json()["total"] == 1
            await hub._guide_index_task
            response = await client.get("/api/agent/guide-library/2")
            assert response.json()["progress"]["active"] == [41]
            assert response.json()["next_quest"]["id"] == 41
            journal["completed"] = [{"quest_id": 41}]
            response = await client.get("/api/agent/guide-library")
            assert response.json()["guides"][0]["progress"]["percent"] == 100

    asyncio.run(scenario())


def test_walkthrough_stop_uses_live_location_only_when_unambiguous():
    from dofus_brain.guide_library import walkthrough_stop

    steps = [
        {"number": 8, "coords": [1, -23], "lines": [{"quest_id": 41, "phase": "setup"}]},
        {"number": 9, "coords": [1, -23], "lines": [{"quest_id": 41, "phase": "in_progress"}]},
        {"number": 10, "coords": [3, -23], "lines": [{"quest_id": 41, "phase": "end"}]},
    ]
    assert walkthrough_stop(steps, 41, [3, -23]) == {"number": 10, "quest_id": 41, "matches_location": True}
    assert walkthrough_stop(steps, 41, [9, 9]) == {"number": 9, "quest_id": 41, "matches_location": False}
    assert walkthrough_stop(steps, 99, [3, -23]) is None
