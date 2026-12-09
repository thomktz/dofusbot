import json
import sqlite3

from dofus_brain.world.fight_training import FightTrainingRecorder


def test_training_records_distinct_fights_and_ordered_damage_without_inventing_labels(tmp_path):
    path = tmp_path / "training.sqlite3"
    recorder = FightTrainingRecorder(path)
    events = [
        {"offset": 10, "kind": "context_creation", "context": 1},
        {"offset": 11, "kind": "placement_positions", "team": 1, "raw_payload_hex": "0102"},
    ]
    fight = {"active": True, "phase": "placement", "map_id": 9, "map_confirmed": True,
             "fighters": [{"id": 7, "monster_id": 42, "level": 6, "pm": 3, "cell": 123}]}
    payload = {"fight": fight, "fight_events": events, "character": {"entity_id": 1, "pa": 8},
               "terrain": {"map_id": 9, "walkable_cells": [123], "blocked_cells": [124]}}
    recorder.observe(0, payload)
    recorder.observe(0, payload)  # repeated snapshots do not duplicate observations
    damage = {"offset": 12, "kind": "hp_loss", "source_id": 7, "target_id": 1, "hp_loss": 18,
              "raw_payload_hex": "0304"}
    recorder.observe(0, {**payload, "fight_events": [*events, damage],
                         "fight": {**fight, "phase": "turn"}})
    recorder.observe(0, {**payload, "fight": {"active": False},
                         "fight_events": [*events, damage, {"offset": 13, "kind": "fight_result"}]})
    recorder.observe(0, {**payload, "fight_events": [{"offset": 20, "kind": "context_creation", "context": 1}]})
    recorder.flush()
    with sqlite3.connect(path) as db:
        fights = db.execute("SELECT fight_id,ended_at FROM fights ORDER BY started_at").fetchall()
        assert len(fights) == 2 and fights[0][1] is not None
        rows = db.execute("SELECT kind,data_json FROM events WHERE fight_id=? ORDER BY offset", (fights[0][0],)).fetchall()
        assert [row[0] for row in rows] == ["context_creation", "placement_positions", "hp_loss", "fight_result"]
        assert json.loads(rows[1][1])["raw_payload_hex"] == "0102"
        assert json.loads(rows[2][1])["hp_loss"] == 18
        snapshots = [json.loads(row[0]) for row in db.execute(
            "SELECT data_json FROM snapshots WHERE fight_id=?", (fights[0][0],))]
        assert len(snapshots) == 2
        assert snapshots[0]["terrain"]["blocked_cells"] == [124]
        assert snapshots[0]["fight"]["fighters"][0]["pm"] == 3
        assert "wall_damage" not in snapshots[0]


def test_training_does_not_record_world_map_terrain_as_fight_map(tmp_path):
    recorder = FightTrainingRecorder(tmp_path / "training.sqlite3")
    recorder.observe(1, {"fight": {"active": True, "map_id": 9}, "terrain": {"map_id": 4}, "fight_events": []})
    recorder.flush()
    with sqlite3.connect(recorder.path) as db:
        snapshot = json.loads(db.execute("SELECT data_json FROM snapshots").fetchone()[0])
    assert snapshot["terrain"] is None
    assert snapshot["terrain_unavailable_or_mismatched"] is True


def test_training_tracks_profile_streams_and_capture_reset_independently(tmp_path):
    recorder = FightTrainingRecorder(tmp_path / "training.sqlite3")
    active = {"fight": {"active": True, "phase": "turn", "map_id": 1},
              "fight_events": [{"offset": 100, "kind": "turn_marker"}]}
    recorder.observe(0, active, source="profile:cra1")
    recorder.observe(None, active, source="profile:cra2")
    recorder.observe(0, {**active, "fight_events": [{"offset": 5, "kind": "turn_marker"}]}, source="profile:cra1")
    recorder.flush()
    with sqlite3.connect(recorder.path) as db:
        fights = db.execute("SELECT source,account_id,ended_at FROM fights ORDER BY started_at").fetchall()
        assert len(fights) == 3
        assert fights[0][0] == "profile:cra1" and fights[0][2] is not None
        assert fights[1][0:2] == ("profile:cra2", None)
