from dofus_brain.world.map_data import GameDataProvider


def test_monster_habitats_returns_asset_subareas_not_live_spawn_claims(tmp_path):
    provider = GameDataProvider(data_dir=tmp_path)
    provider.monster_ids_matching = lambda name: {1, 2}
    provider._table = lambda name: {10: {"monsters": [2], "mapIds": [101, 102]},
                                    11: {"monsters": [9], "mapIds": [103]}}
    provider.subarea_info = lambda ident: {"subarea_name": "Tainéla", "area_name": "Astrub"}
    result = provider.monster_habitats("Bouftou")
    assert result["monster_ids"] == [1, 2]
    assert result["habitats"][0]["map_ids"] == [101, 102]
    assert result["habitats"][0]["monster_ids"] == [2]
    assert "not guaranteed" in result["source"]


def test_region_scope_cache_is_accent_insensitive_and_returns_private_values(tmp_path):
    provider = GameDataProvider(data_dir=tmp_path)
    calls = []
    def resolve(label):
        calls.append(label)
        return {"found": True, "label": label, "map_ids": [1, 2], "subarea_ids": [3]}
    provider._resolve_region_scope = resolve
    first = provider.region_scope("Pâturages")
    first["map_ids"].append(999)
    second = provider.region_scope("paturages")
    assert calls == ["Pâturages"]
    assert second["label"] == "paturages" and second["map_ids"] == [1, 2]
