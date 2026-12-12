from dofus_brain.world.map_observations import MapObservationStore


def test_xp_pack_sightings_excludes_over_level_packs_other_servers_and_interiors(tmp_path):
    store = MapObservationStore(tmp_path / "atlas.sqlite3")

    def observe(map_id, server_id, world_map, levels, seen_at):
        store.observe({
            "map_id": map_id, "character": {"server_id": server_id},
            "map_position": {"world_map": world_map, "sub_area_id": 31, "x": map_id, "y": 2},
            "groups": [{"members": [
                {"monster_id": 1 + index, "name": f"Monster {index}", "level": level}
                for index, level in enumerate(levels)
            ]}],
        }, seen_at)

    observe(1, 7, 1, [55, 55], 10)
    observe(2, 7, 1, [30, 30, 30], 20)
    observe(3, 7, 1, [90, 90], 30)
    observe(4, 8, 1, [55, 55], 40)
    observe(5, 7, -1, [55, 55], 50)
    assert store.xp_pack_sightings([31], 84, 7) == {
        31: {"observed_maps": 2, "last_seen": 20, "waypoint": {"map_id": 2, "x": 2, "y": 2}},
    }


def test_harvest_ranking_uses_reachable_approach_and_exact_terrain():
    from dofus_brain.world.offline_planning import rank_harvest_candidates
    from dofus_brain.world.roleplay_path import roleplay_neighbours
    from dofus_brain.game.grid import Grid

    grid = Grid()
    start, near, far = 100, 101, 500
    walkable = {start, near}
    nodes = [{"element_id": 1, "cell": far}, {"element_id": 2, "cell": near}]
    result = {"map_id": 10, "character": {"cell": start, "entity_id": 8},
              "terrain": {"map_id": 10, "walkable_cells": list(walkable)}}
    assert start in roleplay_neighbours(grid, near)
    ranked = rank_harvest_candidates(result, nodes)
    assert [item["element_id"] for item in ranked["candidates"]] == [2]
    assert ranked["candidates"][0]["path_cost"] == 0
    assert ranked["unreachable"] == 1
    result["terrain"]["map_id"] = 11
    assert rank_harvest_candidates(result, nodes)["state"] == "unknown"


def test_harvest_ranking_does_not_route_through_occupied_cell():
    from dofus_brain.world.offline_planning import rank_harvest_candidates
    result = {"map_id": 1, "character": {"cell": 100, "entity_id": 8},
              "terrain": {"map_id": 1, "walkable_cells": [100, 115, 129, 144]},
              "world": {"actors": {"blocker": {"id": 9, "cell": 115, "alive": True}}}}
    ranked = rank_harvest_candidates(result, [{"element_id": 1, "cell": 144}])
    assert ranked["candidates"] == []


def test_harvest_ranking_respects_current_map_dynamic_obstacles():
    from dofus_brain.world.offline_planning import rank_harvest_candidates
    result = {"map_id": 1, "character": {"cell": 100},
              "terrain": {"map_id": 1, "walkable_cells": [100, 115, 129, 144]},
              "map_events": [{"kind": "map_snapshot", "map_id": 1,
                              "obstacles": [{"cell": 115, "closed": True}]}]}
    nodes = [{"element_id": 1, "cell": 144}]
    assert rank_harvest_candidates(result, nodes)["candidates"] == []
    result["map_events"].append({"kind": "obstacle_update", "obstacles": [{"cell": 115, "closed": False}]})
    assert rank_harvest_candidates(result, nodes)["candidates"]


def test_harvest_ranking_does_not_cut_a_blocked_diagonal_corner():
    from dofus_brain.game.grid import Grid
    from dofus_brain.world.offline_planning import rank_harvest_candidates
    grid = Grid()
    start = grid.from_uv(10, -2)
    isolated = grid.from_uv(11, -1)
    target = grid.from_uv(12, 0)
    assert start is not None and isolated is not None and target is not None
    result = {"map_id": 1, "character": {"cell": start},
              "terrain": {"map_id": 1, "walkable_cells": [start, isolated]}}
    assert rank_harvest_candidates(result, [{"element_id": 7, "cell": target}])["candidates"] == []


def test_historical_resources_and_packs_are_scoped_by_unique_map_id(tmp_path):
    store = MapObservationStore(tmp_path / "atlas.sqlite3")
    incarnam = {"map_id": 153879812, "map_position": {"world_map": 2, "x": 2, "y": -4},
                "interactives": [{"id": 7, "resource_id": 1782, "resource_name": "Goujon", "gfx_id": 90,
                                  "cell": 12, "available": True}],
                "groups": [{"members": [{"monster_id": 11, "name": "Piou", "level": 3},
                                         {"monster_id": 12, "name": "Tofu", "level": 4}]}]}
    store.observe(incarnam, 10)
    store.observe({"map_id": 68553219, "map_position": {"world_map": 1, "x": 2, "y": -4},
                   "interactives": [{"id": 8, "resource_id": 289, "gfx_id": 90, "cell": 20}], "groups": []}, 20)
    store.observe({**incarnam, "fight": {"active": True}, "interactives": []}, 30)
    assert store.resource_counts({1782}) == {153879812: 1}
    assert store.resource_sources(1782) == [{"map_id": 153879812, "world_map": 2, "x": 2, "y": -4,
                                              "area_name": None, "subarea_name": None,
                                              "nodes": 1, "confirmed_nodes": 1, "last_seen": 10.0}]
    assert store.resource_sources(999) == []
    atlas = store.atlas()
    assert len(atlas) == 2 and next(row for row in atlas if row["map_id"] == 153879812)["resources"][0]["name"] == "Goujon"
    result = store.summary(153879812)
    assert result["maps"] == 2 and result["resources"] == 2
    assert result["map"]["world_map"] == 2 and result["map"]["last_seen"] == 10
    assert result["map"]["monster_packs"][0]["total_level"] == 7
    assert {member["name"] for member in result["map"]["monster_packs"][0]["composition"]} == {"Piou", "Tofu"}
    # Conflicting graphics IDs are retained as separate evidence, not silently overwritten.
    import sqlite3
    with sqlite3.connect(store.path) as db:
        assert db.execute("SELECT COUNT(*) FROM gfx_resources WHERE gfx_id=90").fetchone()[0] == 2


def test_existing_atlas_gains_new_tables_without_losing_observations(tmp_path):
    import sqlite3
    path = tmp_path / "atlas.sqlite3"
    with sqlite3.connect(path) as db:
        db.executescript("""
            CREATE TABLE maps (map_id INTEGER PRIMARY KEY, world_map INTEGER, x INTEGER, y INTEGER,
                subarea_id INTEGER, area_name TEXT, subarea_name TEXT, last_seen REAL NOT NULL);
            CREATE TABLE resources (map_id INTEGER NOT NULL, element_id INTEGER NOT NULL, item_id INTEGER NOT NULL,
                name TEXT, gfx_id INTEGER, cell INTEGER, job_id INTEGER, skill_id INTEGER,
                level_min INTEGER, last_available INTEGER, last_seen REAL NOT NULL,
                PRIMARY KEY(map_id, element_id, item_id));
            CREATE TABLE gfx_resources (gfx_id INTEGER NOT NULL, item_id INTEGER NOT NULL, job_id INTEGER,
                last_seen REAL NOT NULL, PRIMARY KEY(gfx_id, item_id));
            CREATE TABLE monster_packs (map_id INTEGER NOT NULL, server_id INTEGER NOT NULL DEFAULT 0,
                composition TEXT NOT NULL, total_level INTEGER, last_seen REAL NOT NULL,
                PRIMARY KEY(map_id, server_id, composition));
            INSERT INTO maps VALUES (1, 2, 0, 0, NULL, 'Incarnam', NULL, 10);
            INSERT INTO resources VALUES (1, 2, 3, 'Blé', 4, 5, NULL, NULL, NULL, NULL, 10);
        """)
    store = MapObservationStore(path)
    assert store.summary()["resources"] == 1
    assert store.atlas(query="ble")[0]["resources"][0]["item_id"] == 3
    assert store.unscanned_asset_maps([1]) == [1]


def test_observation_keeps_historical_nodes_when_a_later_snapshot_is_empty(tmp_path):
    store = MapObservationStore(tmp_path / "atlas.sqlite3")
    store.observe({"map_id": 1, "interactives": [{"id": 2, "resource_id": 3, "available": True}]}, 10)
    store.observe({"map_id": 1, "interactives": [], "groups": []}, 20)
    assert store.resource_counts({3}) == {1: 1}
    assert store.summary(1)["map"]["resources"][0]["last_seen"] == 10


def test_workshop_skill_index_uses_observed_interactive_skills(tmp_path):
    store = MapObservationStore(tmp_path / "atlas.sqlite3")
    store.observe({"map_id": 42, "map_position": {"x": 1, "y": -4}, "interactives": [
        {"id": 9, "cell": 100, "skill_instances": [{"skill_id": 27, "skill_instance_uid": 99}]},
        {"id": 10, "cell": 101, "skill_instances": [{"skill_id": 12, "skill_instance_uid": None}]}]}, 10)
    assert store.skill_sources(27)[0]["map_id"] == 42
    assert store.skill_sources(12) == []


def test_workshop_sources_prioritize_explicit_on_map_sightings(tmp_path):
    store = MapObservationStore(tmp_path / "atlas.sqlite3")
    skill = [{"skill_id": 27, "skill_instance_uid": 99}]
    store.observe({"map_id": 42, "interactives": [{"id": 1, "skill_instances": skill}]}, 20)
    store.observe({"map_id": 43, "interactives": [{"id": 2, "available": True, "skill_instances": skill}]}, 10)
    sources = store.skill_sources(27)
    assert [(item["map_id"], item["confirmed_stations"]) for item in sources] == [(43, 1), (42, 0)]


def test_workshop_cells_retain_separate_confirmation_provenance(tmp_path):
    store = MapObservationStore(tmp_path / "atlas.sqlite3")
    skill = [{"skill_id": 27, "skill_instance_uid": 99}]
    store.observe({"map_id": 42, "interactives": [
        {"id": 1, "cell": 10, "available": True, "skill_instances": skill},
        {"id": 2, "cell": 20, "skill_instances": skill}]}, 10)
    source = store.skill_sources(27)[0]
    assert set(source["station_cells"]) == {10, 20}
    assert source["confirmed_cells"] == [10]
    store.observe({"map_id": 42, "interactives": [
        {"id": 1, "cell": 30, "skill_instances": skill}]}, 20)
    source = store.skill_sources(27)[0]
    assert set(source["station_cells"]) == {20, 30}
    assert source["confirmed_cells"] == []


def test_asset_inference_rejects_ambiguous_graphics_and_never_claims_availability(tmp_path):
    store = MapObservationStore(tmp_path / "atlas.sqlite3")
    store.observe({"map_id": 1, "interactives": [
        {"id": 1, "resource_id": 1782, "resource_name": "Goujon", "gfx_id": 7},
        {"id": 2, "resource_id": 3, "gfx_id": 8}, {"id": 3, "resource_id": 4, "gfx_id": 8}]}, 10)
    inferred = store.infer_asset_resources({"interactives": {
        99: {"gfx_id": 7, "cell": 100}, 100: {"gfx_id": 8, "cell": 101}}})
    assert len(inferred) == 1 and inferred[0]["item_id"] == 1782
    assert inferred[0]["available"] is None and inferred[0]["evidence"] == "inferred_from_observed_graphic"
    assert store.index_asset_map(42, {"interactives": {99: {"gfx_id": 7, "cell": 100}, 100: {"gfx_id": 8, "cell": 101}}}, 11)
    assert store.inferred_resource_counts({1782}) == {42: 1}
    assert store.asset_atlas()[0]["map_id"] == 42
    store.observe({"map_id": 2, "interactives": [
        {"id": 5, "resource_id": 1782, "resource_name": "Goujon", "gfx_id": 7}]}, 11)
    assert store.asset_atlas()[0]["nodes"] == 1
    assert store.inferred_resource_sources(1782)[0]["name"] == "Goujon"
    assert store.unscanned_asset_maps([42, 43]) == [43]
    store.defer_asset_map(43, 9999999999)
    assert store.unscanned_asset_maps([42, 43, 44]) == [44]
    store.observe({"map_id": 3, "interactives": [{"id": 4, "resource_id": 42, "gfx_id": 7}]}, 12)
    assert store.inferred_resource_counts({1782}) == {}


def test_live_map_ingestion_requires_matching_map_snapshot_and_deduplicates(tmp_path):
    import asyncio
    from dofus_brain.server import Hub

    async def exercise():
        hub = object.__new__(Hub)
        hub.loop = asyncio.get_running_loop()
        hub._map_observation_store = MapObservationStore(tmp_path / "atlas.sqlite3")
        hub._map_observation_tasks = {}
        hub._map_observation_signatures = {}
        payload = {"map_id": 1, "map_events": [{"kind": "map_snapshot", "map_id": 2}],
                   "interactives": [{"id": 4, "resource_id": 7}], "groups": []}
        hub._record_observed_map("profile:cra", payload)
        assert not hub._map_observation_tasks
        payload["map_events"][0]["map_id"] = 1
        hub._record_observed_map("profile:cra", payload)
        await hub._map_observation_tasks["profile:cra"]
        first = hub._map_observation_tasks["profile:cra"]
        hub._record_observed_map("profile:cra", payload)
        assert hub._map_observation_tasks["profile:cra"] is first
        assert hub._map_observation_store.resource_counts({7}) == {1: 1}
        # Newly resolved metadata and a fresh visit both need persistence even
        # when the same nodes and packs are visible.
        payload["map_position"] = {"area_name": "Incarnam"}
        payload["interactives"][0]["resource_name"] = "Blé"
        hub._record_observed_map("profile:cra", payload)
        await hub._map_observation_tasks["profile:cra"]
        assert hub._map_observation_store.atlas()[0]["area_name"] == "Incarnam"
        assert hub._map_observation_store.atlas()[0]["resources"][0]["name"] == "Blé"
        payload["character"] = {"server_id": 7}
        payload["interactives"][0]["state"] = 0
        hub._record_observed_map("profile:cra", payload)
        await hub._map_observation_tasks["profile:cra"]
        payload["interactives"][0]["state"] = 1
        hub._record_observed_map("profile:cra", payload)
        await hub._map_observation_tasks["profile:cra"]
        states = hub._map_observation_store.summary(1)["map"]["resource_states"]
        assert len(states) == 1 and states[0]["state"] == 1 and states[0]["server_id"] == 7
        first = hub._map_observation_tasks["profile:cra"]
        payload["map_events"][0]["offset"] = 10
        hub._record_observed_map("profile:cra", payload)
        await hub._map_observation_tasks["profile:cra"]
        assert hub._map_observation_tasks["profile:cra"] is not first
        first = hub._map_observation_tasks["profile:cra"]
        payload["map_events"].append({"kind": "roleplay_map_invalidated", "offset": 20})
        payload["interactives"] = []
        hub._record_observed_map("profile:cra", payload)
        assert hub._map_observation_tasks["profile:cra"] is first
    asyncio.run(exercise())


def test_map_ingestion_keeps_snapshots_received_during_an_inflight_write(tmp_path):
    import asyncio
    import threading
    from dofus_brain.server import Hub

    async def exercise():
        hub = object.__new__(Hub)
        hub.loop = asyncio.get_running_loop()
        store = MapObservationStore(tmp_path / "atlas.sqlite3")
        started, release = threading.Event(), threading.Event()

        class SlowStore:
            def observe(self, payload):
                if payload["map_id"] == 1:
                    started.set()
                    assert release.wait(5)
                store.observe(payload)

        hub._map_observation_store = SlowStore()
        hub._map_observation_tasks = {}
        hub._map_observation_signatures = {}
        def snapshot(map_id, element_id):
            return {"map_id": map_id, "map_events": [{"kind": "map_snapshot", "map_id": map_id}],
                    "interactives": [{"id": element_id, "resource_id": 7}], "groups": []}
        hub._record_observed_map("profile:cra", snapshot(1, 4))
        assert await asyncio.to_thread(started.wait, 5)
        hub._record_observed_map("profile:cra", snapshot(2, 5))
        release.set()
        await hub._map_observation_tasks["profile:cra"]
        assert store.resource_counts({7}) == {1: 1, 2: 1}
    asyncio.run(exercise())


def test_atlas_http_combines_live_history_and_unconfirmed_asset_hints(tmp_path, config_dir):
    import asyncio
    import threading
    from types import SimpleNamespace
    import httpx
    from dofus_brain.config import BrainConfig
    from dofus_brain.mock_control import MockController
    from dofus_brain.server import create_app

    async def exercise():
        app = create_app(mock=True, controller=MockController(), config=BrainConfig.load(config_dir))
        hub = app.state.hub
        store = MapObservationStore(tmp_path / "atlas.sqlite3")
        store.observe({"map_id": 1, "map_position": {"x": 0, "y": -1, "world_map": 2},
                       "interactives": [{"id": 2, "resource_id": 1782, "resource_name": "Goujon", "gfx_id": 7}],
                       "groups": [{"members": [{"monster_id": 123, "name": "Piou", "level": 2}]}]}, 10)
        store.observe({"map_id": 1, "interactives": [], "groups": []}, 20)
        store.index_asset_map(3, {"interactives": {4: {"gfx_id": 7, "cell": 40}}}, 11)
        store.observe({"map_id": 4, "map_position": {"x": 2, "y": -1, "world_map": 2},
                       "interactives": [{"id": 5, "resource_id": 289, "resource_name": "Blé", "gfx_id": 8}]}, 12)
        store.index_asset_map(5, {"interactives": {6: {"gfx_id": 8, "cell": 41}}}, 13)
        hub._map_observation_store = store
        hub._map_assets = SimpleNamespace(position=lambda mid: {"x": 1, "y": -1, "world_map": 2, "sub_area_id": 9})
        event_loop_thread = threading.get_ident()
        label_threads = []
        def subarea_info(ident):
            label_threads.append(threading.get_ident())
            return {"area_name": "Incarnam", "subarea_name": "Lac"}
        icon_threads = []
        def item_table(name):
            icon_threads.append(threading.get_ident())
            assert name == "items"
            return {1782: {"iconId": 7001}, 289: {"iconId": 7002}}
        hub._game_data = SimpleNamespace(subarea_info=subarea_info, _table=item_table)
        route_threads = []
        def route_payload(target, result=None):
            route_threads.append(threading.get_ident())
            return {"found": True, "source_map_id": 1, "target_map_id": target,
                    "steps": [{"from_map_id": 1, "to_map_id": target}]}
        hub.world_route_payload = route_payload
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            response = await client.get("/api/map-atlas")
            search = await client.get("/api/map-atlas", params={"query": "ble"})
            route = await client.get("/api/routes/3")
        assert response.status_code == 200
        maps = {row["map_id"]: row for row in response.json()["maps"]}
        assert maps[1]["resources"][0]["name"] == "Goujon"
        assert maps[1]["resources"][0]["icon_id"] == 7001
        assert maps[1]["last_seen"] == 20 and maps[1]["resources"][0]["last_seen"] == 10
        assert maps[1]["packs"][0]["last_seen"] == 10
        assert maps[3]["asset_only"] is True and maps[3]["resources"][0]["evidence"] == "asset_hint"
        assert maps[3]["resources"][0]["last_seen"] == 11
        assert {row["map_id"] for row in search.json()["maps"]} == {4, 5}
        # Two requests, each with multiple asset maps in the same subarea.
        assert len(label_threads) == 2 and all(thread != event_loop_thread for thread in label_threads)
        assert len(icon_threads) == 2 and all(thread != event_loop_thread for thread in icon_threads)
        assert route_threads and route_threads[0] != event_loop_thread
        assert route.json()["positions"]["3"]["x"] == 1
    asyncio.run(exercise())


def test_navigation_status_reports_final_target_and_next_leg(config_dir):
    import asyncio
    import httpx
    from dofus_brain.config import BrainConfig
    from dofus_brain.mock_control import MockController
    from dofus_brain.server import NativePendingAction, create_app

    async def exercise():
        app = create_app(mock=True, controller=MockController(), config=BrainConfig.load(config_dir))
        hub = app.state.hub
        account_id = hub.account_manager.active_account_id
        hub._native_pending[account_id] = NativePendingAction("navigate_to_map", {"map_id": 2, "target_map_id": 8}, {})
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            response = await client.get("/api/navigation/status")
        assert response.json() == {"state": "waiting_confirmation", "target_map_id": 8, "next_map_id": 2,
                                   "target_zone_id": None}
        hub._native_pending[account_id].expected["target_zone_id"] = 3
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            response = await client.get("/api/navigation/status")
        assert response.json()["target_zone_id"] == 3
    asyncio.run(exercise())


def test_route_endpoint_passes_destination_zone_to_graph(config_dir):
    import asyncio
    import httpx
    from types import SimpleNamespace
    from dofus_brain.config import BrainConfig
    from dofus_brain.mock_control import MockController
    from dofus_brain.server import create_app

    async def exercise():
        app = create_app(mock=True, controller=MockController(), config=BrainConfig.load(config_dir))
        hub = app.state.hub
        hub._selected_result = lambda: {"map_id": 10}
        hub._map_assets = SimpleNamespace(position=lambda _: None)
        seen = []
        def route(target, snapshot, target_zone_id=None):
            seen.append((target, snapshot["map_id"], target_zone_id))
            return {"found": True, "source_map_id": 10, "target_map_id": target,
                    "steps": [{"from_map_id": 10, "to_map_id": 11},
                              {"from_map_id": 11, "to_map_id": 10}]}
        hub.world_route_payload = route
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            response = await client.get("/api/routes/10", params={"target_zone_id": 2})
        assert response.status_code == 200
        assert seen == [(10, 10, 2)]
        assert len(response.json()["steps"]) == 2
    asyncio.run(exercise())


def test_game_icon_endpoints_do_not_block_event_loop(config_dir, monkeypatch):
    import asyncio
    import threading
    import httpx
    from dofus_brain.config import BrainConfig
    from dofus_brain.mock_control import MockController
    from dofus_brain.server import create_app
    from dofus_brain.world.map_data import GameIconProvider

    async def exercise():
        loop_thread = threading.get_ident()
        threads = []
        def icon(_self, _icon_id):
            threads.append(threading.get_ident())
            return b"png"
        monkeypatch.setattr(GameIconProvider, "item_png", icon)
        monkeypatch.setattr(GameIconProvider, "spell_png", icon)
        app = create_app(mock=True, controller=MockController(), config=BrainConfig.load(config_dir))
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            item = await client.get("/assets/items/42.png")
            spell = await client.get("/assets/spells/42.png")
        assert item.status_code == spell.status_code == 200
        assert len(threads) == 2 and all(thread != loop_thread for thread in threads)
    asyncio.run(exercise())


def test_region_scan_defers_bad_asset_and_continues(config_dir, tmp_path):
    import asyncio
    from types import SimpleNamespace
    import httpx
    from dofus_brain.config import BrainConfig
    from dofus_brain.mock_control import MockController
    from dofus_brain.server import create_app

    async def exercise():
        app = create_app(mock=True, controller=MockController(), config=BrainConfig.load(config_dir))
        hub = app.state.hub
        hub._map_observation_store = MapObservationStore(tmp_path / "atlas.sqlite3")
        hub._game_data = SimpleNamespace(region_scope=lambda _: {"found": True, "map_ids": [1, 2]})
        def load(mid):
            if mid == 1:
                raise RuntimeError("bad bundle")
            return {"interactives": {}}
        hub._map_assets = SimpleNamespace(_unity_cache={}, load=load)
        hub._selected_result = lambda: {}
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            response = await client.post("/api/map-atlas/scan", json={"region": "Incarnam"})
        assert response.status_code == 200
        assert response.json()["progress"] == {"total": 2, "scanned": 1, "deferred": 1, "remaining": 0}
    asyncio.run(exercise())
def test_monster_sightings_are_historical_and_server_scoped(tmp_path):
    store = MapObservationStore(tmp_path / "atlas.sqlite3")
    store.observe({"map_id": 10, "character": {"server_id": 7}, "groups": [
        {"members": [{"monster_id": 123, "level": 2}]}]}, 10)
    store.observe({"map_id": 11, "character": {"server_id": 8}, "groups": [
        {"members": [{"monster_id": 123, "level": 2}]}]}, 11)
    store.observe({"map_id": 12, "groups": [{"members": [{"monster_id": 123, "level": 2}]}]}, 12)
    assert store.monster_counts({123}, 7) == {10: 1, 12: 1}
    assert store.monster_counts({123}, 8) == {11: 1, 12: 1}
    assert store.monster_counts({123}, None) == {12: 1}
    assert store.monster_counts({123}, 7, max_total_level=2) == {10: 1, 12: 1}
    assert store.monster_counts({123}, 7, max_total_level=1) == {}
    assert store.monster_counts({999}, 7) == {}
    atlas = {entry["map_id"]: entry for entry in store.atlas()}
    assert atlas[10]["packs"][0]["server_id"] == 7
    assert atlas[12]["packs"][0]["server_id"] == 0


def test_atlas_limits_and_sorts_packs_independently_per_map(tmp_path):
    store = MapObservationStore(tmp_path / "atlas.sqlite3")
    for map_id in (10, 11):
        for level in range(1, 13):
            store.observe({"map_id": map_id, "groups": [{"members": [
                {"monster_id": map_id, "level": level}]}]}, level)
    atlas = {item["map_id"]: item for item in store.atlas()}
    for map_id in (10, 11):
        assert [pack["total_level"] for pack in atlas[map_id]["packs"]] == list(range(12, 2, -1))
        assert all(pack["composition"][0]["monster_id"] == map_id for pack in atlas[map_id]["packs"])


def test_late_older_observation_does_not_overwrite_newer_map_data(tmp_path):
    import sqlite3
    store = MapObservationStore(tmp_path / "atlas.sqlite3")
    def sample(cell, available, area):
        return {"map_id": 10, "map_position": {"area_name": area},
                "interactives": [{"id": 7, "resource_id": 8, "gfx_id": 9, "cell": cell,
                                  "available": available, "skill_instances": [
                                      {"skill_id": 11, "skill_instance_uid": 12}]}],
                "groups": [{"members": [{"monster_id": 123, "level": 2}]}]}
    store.observe(sample(30, True, "New"), 20)
    store.observe(sample(10, False, "Old"), 10)
    detail = store.summary(10)["map"]
    assert detail["area_name"] == "New" and detail["last_seen"] == 20
    assert detail["resources"][0]["cell"] == 30
    assert detail["resources"][0]["last_available"] == 1
    with sqlite3.connect(store.path) as db:
        assert db.execute("SELECT cell,last_seen FROM map_skills").fetchone() == (30, 20)
        assert db.execute("SELECT last_seen FROM gfx_resources").fetchone() == (20,)
        assert db.execute("SELECT last_seen FROM monster_packs").fetchone() == (20,)


def test_off_map_interactive_is_not_recorded_as_resource_or_workshop(tmp_path):
    store = MapObservationStore(tmp_path / "atlas.sqlite3")
    store.observe({"map_id": 10, "interactives": [
        {"id": 7, "resource_id": 8, "available": False,
         "skill_instances": [{"skill_id": 11, "skill_instance_uid": 12}]},
        {"id": 8, "resource_id": 9, "available": True,
         "skill_instances": [{"skill_id": 11, "skill_instance_uid": 13}]}]}, 10)
    assert store.resource_counts({8}) == {}
    assert store.resource_counts({9}) == {10: 1}
    assert store.skill_sources(11)[0]["stations"] == 1


def test_legacy_unknown_on_map_flag_is_not_a_confirmed_resource_sighting(tmp_path):
    store = MapObservationStore(tmp_path / "atlas.sqlite3")
    store.observe({"map_id": 10, "interactives": [{"id": 7, "resource_id": 8}]}, 10)
    store.observe({"map_id": 11, "interactives": [{"id": 9, "resource_id": 8, "available": True}]}, 11)
    assert store.resource_counts({8}) == {10: 1, 11: 1}
    assert store.resource_counts({8}, confirmed_only=True) == {11: 1}
    assert [source["confirmed_nodes"] for source in store.resource_sources(8)] == [1, 0]
    atlas = {item["map_id"]: item for item in store.atlas()}
    assert atlas[10]["resources"][0]["confirmed_nodes"] == 0
    assert atlas[11]["resources"][0]["confirmed_nodes"] == 1


def test_unknown_sighting_does_not_erase_confirmation_even_if_writes_arrive_out_of_order(tmp_path):
    store = MapObservationStore(tmp_path / "atlas.sqlite3")
    def observe(map_id, available, timestamp):
        store.observe({"map_id": map_id, "interactives": [
            {"id": 7, "resource_id": 8, "available": available}]}, timestamp)
    observe(10, True, 10)
    observe(10, None, 20)
    observe(11, None, 20)
    observe(11, True, 10)
    observe(12, None, 20)
    assert store.resource_counts({8}, confirmed_only=True) == {10: 1, 11: 1}
    assert {item["map_id"]: item["confirmed_nodes"] for item in store.resource_sources(8)} == {
        10: 1, 11: 1, 12: 0}


def test_late_older_asset_scan_cannot_replace_newer_map(tmp_path):
    import sqlite3
    store = MapObservationStore(tmp_path / "atlas.sqlite3")
    assert store.index_asset_map(10, {"interactives": {1: {"gfx_id": 8, "cell": 50}}}, 20)
    assert not store.index_asset_map(10, {"interactives": {2: {"gfx_id": 9, "cell": 10}}}, 10)
    with sqlite3.connect(store.path) as db:
        assert db.execute("SELECT element_id,gfx_id,cell,scanned_at FROM asset_resource_refs").fetchall() == [(1, 8, 50, 20)]
        assert db.execute("SELECT scanned_at FROM asset_resource_scans WHERE map_id=10").fetchone() == (20,)

def test_inferred_sources_filter_requested_item_before_global_result_limit(tmp_path):
    import sqlite3
    store = MapObservationStore(tmp_path / "atlas.sqlite3")
    with sqlite3.connect(store.path) as db:
        store._schema(db)
        db.executemany("INSERT INTO gfx_resources VALUES (?,?,?,?)", [(1, 10, None, 1), (2, 20, None, 1)])
        db.execute("INSERT INTO asset_resource_refs VALUES (?,?,?,?,?)", (1, 1, 1, 1, 1))
        db.executemany("INSERT INTO asset_resource_refs VALUES (?,?,?,?,?)",
                       [(map_id, 1, 2, 1, 2) for map_id in range(2, 1004)])
    assert store.inferred_resource_sources(10)[0]["map_id"] == 1
    assert store.inferred_resource_sources(10, 0) == []
    store.observe({"map_id": 2000, "interactives": [
        {"id": 77, "resource_id": 10, "resource_name": "Riz", "gfx_id": 1}]}, 3)
    assert [row["map_id"] for row in store.asset_atlas(query="RIZ")] == [1]


def test_scan_progress_distinguishes_indexed_deferred_and_untried(tmp_path):
    store = MapObservationStore(tmp_path / "atlas.sqlite3")
    assert store.asset_scan_progress([1, 2, 3]) == {"total": 3, "scanned": 0, "deferred": 0, "remaining": 3}
    store.index_asset_map(1, {"interactives": {}}, 10)
    store.defer_asset_map(2, 9999999999)
    assert store.asset_scan_progress([1, 2, 3]) == {"total": 3, "scanned": 1, "deferred": 1, "remaining": 1}


def test_atlas_search_finds_old_records_beyond_recent_map_limit(tmp_path):
    import sqlite3
    store = MapObservationStore(tmp_path / "atlas.sqlite3")
    store.observe({"map_id": 1, "map_position": {"area_name": "Forêt"}, "groups": [
        {"members": [{"monster_id": 9, "name": "Écureuil", "level": 2}]}]}, 1)
    with sqlite3.connect(store.path) as db:
        db.executemany("INSERT INTO maps VALUES (?,?,?,?,?,?,?,?)",
                       [(mid, 1, mid, 0, None, "Other", None, mid) for mid in range(2, 260)])
    assert 1 not in {entry["map_id"] for entry in store.atlas()}
    assert [entry["map_id"] for entry in store.atlas(query="ÉCUREUIL")] == [1]
    assert [entry["map_id"] for entry in store.atlas(query="FORÊT")] == [1]
