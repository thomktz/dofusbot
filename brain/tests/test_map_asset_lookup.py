from types import SimpleNamespace

import pytest

from dofus_brain.game.grid import Grid
from dofus_brain.world import map_data


def test_monster_portrait_resolves_species_id_to_graphics_id(monkeypatch):
    data = map_data.GameDataProvider()
    data._tables["monsters"] = {54: {"gfxId": 16}, 55: {"gfxId": 17}, 56: {"gfxId": 18}, 57: {"gfxId": 19}}
    icons = map_data.GameIconProvider(game_data=data)
    assets = {("monster", 16): b"chafer", ("monster", 17): b"blue jelly",
              ("monster", 18): b"green jelly", ("monster", 19): b"red jelly",
              ("monster", 56): b"unrelated artwork"}
    monkeypatch.setattr(icons, "_png", lambda kind, icon_id: assets[kind, icon_id])

    assert [icons.monster_png(i) for i in (54, 55, 56, 57)] == [
        b"chafer", b"blue jelly", b"green jelly", b"red jelly",
    ]
    assert icons.monster_png(18) is None


def test_sprite_lookup_checks_the_installed_buckets_for_the_exact_id(tmp_path, monkeypatch):
    provider = map_data.MapAssetProvider()
    provider.bundle_dir = tmp_path / "Map" / "Data"
    textures = tmp_path / "Map" / "Textures" / "1x"
    textures.mkdir(parents=True)
    buckets = {bucket: textures / f"mapgfx_1x_{bucket}_assets_all.bundle"
               for bucket in (37400, 37000, 30000)}
    for path in buckets.values():
        path.touch()
    door = SimpleNamespace(type=SimpleNamespace(name="Sprite"), peek_name=lambda: "37438")
    unrelated = SimpleNamespace(type=SimpleNamespace(name="Sprite"), peek_name=lambda: "37439")
    contents = {str(buckets[37400]): [door], str(buckets[37000]): [unrelated], str(buckets[30000]): [door]}
    monkeypatch.setattr(map_data, "UnityPy", SimpleNamespace(config=SimpleNamespace(),
                        load=lambda path: SimpleNamespace(objects=contents[path])))
    assert next(provider._sprite_assets(37438)) is door
    contents[str(buckets[37400])] = [unrelated]
    assert list(provider._sprite_assets(37438)) == [door]


def test_concurrent_position_reads_wait_for_complete_cache(tmp_path, monkeypatch):
    import threading
    from concurrent.futures import ThreadPoolExecutor
    provider = map_data.MapAssetProvider()
    provider.bundle_dir = tmp_path / "Map" / "Data"
    source = tmp_path / "Data" / "data_assets_mapsinformationdataroot.asset.bundle"
    source.parent.mkdir(parents=True)
    source.touch()
    started, release = threading.Event(), threading.Event()
    calls = []
    raw = {"references": {"RefIds": [{"rid": 1, "data": {"posX": 4, "posY": -18, "worldMap": 2}}]},
           "objectsById": {"m_keys": [42], "m_values": [{"rid": 1}]}}
    obj = SimpleNamespace(type=SimpleNamespace(name="MonoBehaviour"), peek_name=lambda: "MapsInformationDataRoot",
                          parse_as_dict=lambda: raw)
    def load(_):
        calls.append(1)
        started.set()
        assert release.wait(5)
        return SimpleNamespace(objects=[obj])
    monkeypatch.setattr(map_data, "UnityPy", SimpleNamespace(config=SimpleNamespace(), load=load))
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(provider.position, 42)
        assert started.wait(5)
        second = pool.submit(provider.position, 42)
        release.set()
        assert first.result(timeout=5)["x"] == second.result(timeout=5)["x"] == 4
    assert len(calls) == 1


def test_concurrent_archive_open_reuses_one_handle(tmp_path, monkeypatch):
    import threading
    from concurrent.futures import ThreadPoolExecutor
    archive = tmp_path / "maps.zip"; archive.touch()
    provider = map_data.MapAssetProvider(archive)
    started, release = threading.Event(), threading.Event()
    calls, handle = [], object()
    def open_archive(path):
        calls.append(path)
        started.set()
        assert release.wait(5)
        return handle
    monkeypatch.setattr(map_data, "ZipFile", open_archive)
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(provider._open)
        assert started.wait(5)
        second = pool.submit(provider._open)
        release.set()
        assert first.result(timeout=5) is handle
        assert second.result(timeout=5) is handle
    assert len(calls) == 1


def test_corrupt_optional_map_archive_falls_back_to_unity_asset(tmp_path):
    archive = tmp_path / "maps.zip"
    archive.write_bytes(b"incomplete archive")
    provider = map_data.MapAssetProvider(archive)
    unity = {"mapData": {"cellsData": [{"cellNumber": i, "mov": 1, "los": 1} for i in range(560)]}}
    provider._load_unity_map = lambda _: unity
    assert provider.load(42) is unity
    assert len(provider.terrain(42)["walkable_cells"]) == 560


def test_concurrent_game_data_reads_do_not_load_same_bundle_twice(tmp_path, monkeypatch):
    import threading
    from concurrent.futures import ThreadPoolExecutor
    (tmp_path / "data_assets_monstersdataroot.asset.bundle").touch()
    provider = map_data.GameDataProvider(data_dir=tmp_path)
    started, release = threading.Event(), threading.Event()
    calls = []
    raw = {"references": {"RefIds": [{"rid": 1, "data": {"nameId": 200}}]},
           "objectsById": {"m_keys": [42], "m_values": [{"rid": 1}]}}
    obj = SimpleNamespace(type=SimpleNamespace(name="MonoBehaviour"), parse_as_dict=lambda: raw)
    def load(_):
        calls.append(1)
        started.set()
        assert release.wait(5)
        return SimpleNamespace(objects=[obj])
    monkeypatch.setattr(map_data, "UnityPy", SimpleNamespace(config=SimpleNamespace(), load=load))
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(provider._table, "monsters")
        assert started.wait(5)
        second = pool.submit(provider._table, "monsters")
        release.set()
        assert first.result(timeout=5)[42]["nameId"] == second.result(timeout=5)[42]["nameId"] == 200
    assert len(calls) == 1


def test_sprite_mesh_target_uses_map_space_offsets_not_cell_center():
    from dofus_brain.game.grid import Grid
    provider = map_data.MapAssetProvider()
    items = {}
    # Three agreeing assets establish the map's grid origin in native pixels.
    for element_id, cell in enumerate((0, 15, 30), 1):
        row, col = divmod(cell, 14)
        items[element_id] = {"cell": cell, "position": {"x": -580.5 + (col + .5 * (row % 2)) * 86,
                                                       "y": 483.75 - row * 21.5}}
    items[4] = {"cell": 301, "gfx_id": 49288, "position": {"x": 105.5, "y": 45.25}, "scale": {"x": 1, "y": 1}}
    provider.load = lambda map_id: {"interactives": items}
    provider._sprite_mesh_point = lambda gfx_id: (0.0, 0.0)
    grid = Grid(ox=80.24941406249994, oy=62.468485169491444, cw=73.66859853316328, ch=36.965638241525426)
    x, y = provider.interactive_mesh_target(153878785, 4, grid)
    assert abs(x - 667.885) < .01 and abs(y - 439.432) < .01
    assert (x, y) != grid.center(301)


def test_recorded_wall_ore_keeps_installed_position_without_a_sprite_mesh():
    from dofus_brain.game.grid import Grid

    provider = map_data.MapAssetProvider()
    ore = {"cell": 50, "gfx_id": 4918, "position": {"x": 91.5, "y": 283.25}}
    provider.load = lambda map_id: {"interactives": {515637: ore}}
    provider._sprite_mesh_point = lambda gfx_id: None
    grid = Grid(ox=80.24941406249994, oy=62.468485169491444, cw=73.66859853316328, ch=36.965638241525426)

    assert provider.interactive_mesh_target(193331715, 515637, grid) is None
    target = provider.interactive_pivot_target(193331715, 515637, grid)
    assert tuple(round(value * 2) for value in target) == (1312, 470)
    assert tuple(round(value * 2) for value in grid.center(50)) == (1413, 236)


def test_recorded_library_door_uses_client_cell_origin_without_other_interactives():
    from dofus_brain.game.grid import Grid
    provider = map_data.MapAssetProvider()
    door = {"cell": 285, "gfx_id": 42508, "position": {"x": -188.5, "y": 94.75},
            "scale": {"x": 1, "y": 1}, "rotation": 0}
    provider.load = lambda map_id: {"interactives": {489337: door}}
    provider._sprite_mesh_point = lambda gfx_id: (0.0, 0.0)
    grid = Grid(ox=80.24941406249994, oy=62.468485169491444, cw=73.66859853316328, ch=36.965638241525426)
    x, y = provider.interactive_mesh_target(153879811, 489337, grid)
    assert abs(x - 416.00) < .1
    assert abs(y - 396.88) < .1


def test_sprite_mesh_target_can_pick_a_visible_part_of_a_clipped_door():
    from dofus_brain.game.grid import Grid

    provider = map_data.MapAssetProvider()
    door = {"cell": 532, "gfx_id": 44035, "position": {"x": -586.5, "y": -313.25},
            "scale": {"x": -1, "y": 1}}
    provider.load = lambda map_id: {"interactives": {515970: door}}
    provider._sprite_mesh_point = lambda gfx_id: (0.0, 0.0)
    provider._sprite_mesh_centers[44035] = [(-10.0, -40.0), (8.0, 35.0)]
    grid = Grid(ox=80.25, oy=62.47, cw=73.67, ch=36.97)

    assert provider.interactive_mesh_target(188482052, 515970, grid)[1] > 730
    point = provider.interactive_mesh_target(188482052, 515970, grid, contains=lambda x, y: y < 730)
    assert point is not None and 710 < point[1] < 730
    assert provider.interactive_mesh_target(188482052, 515970, grid, contains=lambda x, y: y < 700) is None


def test_sprite_mesh_chooses_point_inside_real_triangle(tmp_path, monkeypatch):
    import struct
    provider = map_data.MapAssetProvider()
    provider.bundle_dir = tmp_path / "Data"
    texture_dir = tmp_path / "Textures" / "1x"
    texture_dir.mkdir(parents=True)
    (texture_dir / "mapgfx_1x_40000_assets_all.bundle").touch()
    data = {"m_RD": {"m_VertexData": {"m_VertexCount": 3,
                 "m_Channels": [{"stream": 0, "offset": 0, "format": 0, "dimension": 3}],
                 "m_DataSize": struct.pack("<9f", 10, 10, 0, 20, 10, 0, 10, 20, 0)},
                 "m_IndexBuffer": struct.pack("<3H", 0, 1, 2)}}
    sprite = SimpleNamespace(type=SimpleNamespace(name="Sprite"), peek_name=lambda: "49288", parse_as_dict=lambda: data)
    fake = SimpleNamespace(config=SimpleNamespace(FALLBACK_UNITY_VERSION=None),
                           load=lambda path: SimpleNamespace(objects=[sprite]))
    monkeypatch.setattr(map_data, "UnityPy", fake)
    x, y = provider._sprite_mesh_point(49288)
    assert abs(x - 40 / 3) < .001 and abs(y - 40 / 3) < .001


def test_live_interactive_preserves_protocol_cell_and_uses_asset_target():
    from dofus_brain.server import Hub
    hub = object.__new__(Hub)
    hub._map_assets = SimpleNamespace(terrain=lambda _: None, position=lambda _: None,
                                      interactive_ref=lambda map_id, element_id: {"cell": 336, "gfx_id": 3212})
    hub._game_data = SimpleNamespace(describe_interactive=lambda *args: {"kind": "resource"})
    result = {"map_id": 153879812, "interactives": [{"id": 489704, "skills": [68]}],
              "stated_elements": [{"id": 489704, "cell": 348}], "map_events": []}
    hub._attach_map_asset(result)
    item = result["interactives"][0]
    assert (item["cell"], item["asset_cell"], item["protocol_cell"]) == (336, 336, 348)


def test_interactive_definition_uses_type_id_not_map_instance():
    from dofus_brain.server import Hub
    hub = object.__new__(Hub)
    hub._map_assets = SimpleNamespace(terrain=lambda _: None, position=lambda _: None,
                                      interactive_ref=lambda *_: {"cell": 303})
    seen = []
    def describe(type_id, gfx, skills):
        seen.append(type_id)
        return {"name": "Zaap"} if type_id == 16 else {}
    hub._game_data = SimpleNamespace(describe_interactive=describe)
    result = {"map_id": 153879813, "interactives": [{"id": 538794, "type_id": 16, "skills": [114]}],
              "stated_elements": [], "map_events": []}
    hub._attach_map_asset(result)
    assert seen == [16]
    assert result["interactives"][0]["name"] == "Zaap"


def test_compressed_bundle_is_searched_by_container_not_raw_map_id(tmp_path, monkeypatch):
    bundle = tmp_path / "mapdata_assets_world_587.bundle"
    bundle.write_bytes(b"compressed payload without the numeric map id")
    cells = [SimpleNamespace(cellNumber=i, mov=1, los=1, red=0, blue=0, farmCell=int(i == 10)) for i in range(560)]
    data = SimpleNamespace(cellsData=cells, object_reader=SimpleNamespace(parse_as_dict=lambda: {}))
    asset = SimpleNamespace(read=lambda: data)
    env = SimpleNamespace(container={"map_153885954.asset": asset, "map_153885958.asset": asset})
    loads = []
    fake = SimpleNamespace(config=SimpleNamespace(FALLBACK_UNITY_VERSION=None),
                           load=lambda path: loads.append(path) or env)
    monkeypatch.setattr(map_data, "UnityPy", fake)
    provider = map_data.MapAssetProvider()
    provider.bundle_dir = tmp_path
    terrain = provider.terrain(153885954)
    assert terrain is not None and terrain["map_id"] == 153885954
    assert terrain["farm_cells"] == [10]
    assert provider._bundle_for_map[153885958] == bundle
    assert len(loads) == 1


def test_unity_map_cache_evicts_least_recently_used_map(tmp_path, monkeypatch):
    (tmp_path / "mapdata_assets_world_1.bundle").write_bytes(b"map_100 map_101 map_102")
    cells = [SimpleNamespace(cellNumber=i, mov=1, los=1, red=0, blue=0) for i in range(560)]
    data = SimpleNamespace(cellsData=cells, object_reader=SimpleNamespace(parse_as_dict=lambda: {}))
    asset = SimpleNamespace(read=lambda: data)
    env = SimpleNamespace(container={f"map_{ident}.asset": asset for ident in (100, 101, 102)})
    monkeypatch.setattr(map_data, "UnityPy", SimpleNamespace(config=SimpleNamespace(), load=lambda _: env))
    provider = map_data.MapAssetProvider(); provider.bundle_dir = tmp_path; provider._unity_cache_limit = 2
    assert provider.load(100) is not None and provider.load(101) is not None
    assert provider.load(100) is not None  # Refresh 100, making 101 oldest.
    assert provider.load(102) is not None
    assert list(provider._unity_cache) == [100, 102]
    assert provider.load(101) is not None
    assert list(provider._unity_cache) == [102, 101]


def test_incomplete_or_duplicate_cell_assets_do_not_invent_walkable_cells():
    provider = map_data.MapAssetProvider()
    cells = [{"cellNumber": cell, "mov": 1, "los": 1} for cell in range(560)]
    provider.load = lambda _: {"mapData": {"cellsData": cells}}
    assert len(provider.terrain(42)["walkable_cells"]) == 560
    cells[-1] = {"cellNumber": 0, "mov": 1, "los": 1}
    assert provider.terrain(42) is None
    cells.pop()
    assert provider.terrain(42) is None


def test_terrain_preserves_complete_movement_zone_and_elevation_data():
    provider = map_data.MapAssetProvider()
    cells = [{"cellNumber": cell, "mov": 1, "los": 1, "moveZone": cell % 2, "altitude": cell % 3}
             for cell in range(560)]
    provider.load = lambda _: {"mapData": {"cellsData": list(reversed(cells))}}
    terrain = provider.terrain(42)
    assert terrain["movement_zones"][5] == 1 and terrain["movement_floors"][5] == 2
    del cells[0]["moveZone"]
    assert "movement_zones" not in provider.terrain(42)


def test_terrain_farm_cells_use_explicit_cell_numbers_and_require_complete_flags():
    provider = map_data.MapAssetProvider()
    cells = [{"cellNumber": cell, "mov": 1, "los": 1, "farmCell": int(cell in (4, 555))}
             for cell in range(560)]
    provider.load = lambda _: {"mapData": {"cellsData": list(reversed(cells))}}
    assert set(provider.terrain(42)["farm_cells"]) == {4, 555}
    del cells[0]["farmCell"]
    assert "farm_cells" not in provider.terrain(42)


def test_monster_resistance_uses_exact_grade_and_bonus():
    provider = map_data.GameDataProvider()
    provider._tables["monsters"] = {5: {"grades": [
        {"grade": 1, "reductionAir": 5, "bonusCharacteristics": {"reductionAir": 2}},
        {"grade": 2, "reductionAir": -10, "bonusCharacteristics": {"reductionAir": 3}},
    ]}}
    assert provider.monster_resistances(5, 1)["air_resistance"] == 7
    assert provider.monster_resistances(5, 2)["air_resistance"] == -7
    assert provider.monster_resistances(5, None) == {}
def test_animated_resource_aim_uses_the_active_bounds(tmp_path, monkeypatch):
    provider = map_data.MapAssetProvider()
    provider.bundle_dir = tmp_path / "Map" / "Data"
    bundle = tmp_path / "Characters" / "Bones" / "bones_assets_bone_3212.bundle"
    bundle.parent.mkdir(parents=True)
    bundle.touch()
    asset = SimpleNamespace(type=SimpleNamespace(name="MonoBehaviour"), peek_name=lambda: "3212",
                            parse_as_dict=lambda: {"animations": [
                                {"name": "AnimState1_0", "bounds": {"x": 0, "y": 0, "width": 4, "height": 2}},
                                {"name": "AnimState0_0", "bounds": {"x": -20, "y": -10, "width": 40, "height": 44}},
                            ]})
    monkeypatch.setattr(map_data, "UnityPy", SimpleNamespace(config=SimpleNamespace(),
                                                            load=lambda _: SimpleNamespace(objects=[asset])))
    monkeypatch.setattr(provider, "interactive_ref", lambda *_: {"gfx_id": 3212, "position": {"x": 0, "y": 0}})
    grid = Grid(cw=86, ch=43)
    x, y = provider.interactive_pivot_target(1, 2, grid)
    assert provider.animated_resource_target(1, 2, grid) == pytest.approx((x, y - 12))
