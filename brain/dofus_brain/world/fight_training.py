"""Persistent protocol observations for future combat-model training.

Snapshots and ordered events are evidence, not inferred ground truth. Missing
stats, placement lists and collision attribution stay missing; raw placement
and effect payloads can be decoded after the protocol is better understood.
"""
from __future__ import annotations

import copy
import json
import logging
import queue
import sqlite3
import threading
import time
import uuid
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)


class FightTrainingRecorder:
    def __init__(self, path: Path):
        self.path = Path(path)
        self.error: str | None = None
        self._states: dict[str, dict[str, Any]] = {}
        # A bounded queue prevents multi-hour runs growing Python memory. A
        # saturated disk applies backpressure instead of silently losing data.
        self._queue: queue.Queue = queue.Queue(maxsize=256)
        self._worker = threading.Thread(target=self._write_loop, name="fight-training", daemon=True)
        self._worker.start()

    def observe(self, account_id: int | None, payload: dict[str, Any], *, source: str | None = None) -> None:
        fight = payload.get("fight") or {}
        active = fight.get("active") is True
        key = source or f"account:{account_id}"
        state = self._states.get(key)
        if not active and state is None:
            return
        events = payload.get("fight_events") or []
        offsets = [event["offset"] for event in events if isinstance(event.get("offset"), int)]
        if active and state is not None and offsets and max(offsets) < state["offset"]:
            # A passive capture can be replaced while a fight is active.
            # Treat the new stream as a partial observation, not as old events.
            self._queue.put(("end", {"fight_id": state["id"], "observed_at": time.time()}))
            del self._states[key]
            state = None
        if active and state is None:
            last_result = max((i for i, event in enumerate(events) if event.get("kind") == "fight_result"), default=-1)
            events = events[last_result + 1:]
            state = {"id": uuid.uuid4().hex, "offset": -1, "signature": None}
            self._states[key] = state
            self._queue.put(("start", {"fight_id": state["id"], "account_id": account_id, "source": key,
                "character_id": (payload.get("character") or {}).get("entity_id"),
                "started_at": time.time(), "observed_from_placement": fight.get("phase") == "placement"}))
        assert state is not None
        fresh = [copy.deepcopy(event) for event in events
                 if isinstance(event.get("offset"), int) and event["offset"] > state["offset"]]
        if fresh:
            state["offset"] = max(event["offset"] for event in fresh)
            self._queue.put(("events", {"fight_id": state["id"], "events": fresh, "observed_at": time.time()}))
        if active:
            terrain = payload.get("terrain") or {}
            fight_map = fight.get("map_id")
            # Never mistake role-play terrain or a stale capture for the fight map.
            matching_terrain = terrain if fight_map is not None and terrain.get("map_id") == fight_map else None
            snapshot = {"fight": {key: fight.get(key) for key in (
                "active", "phase", "map_id", "map_confirmed", "turn", "actor_id", "fighters",
                "dynamic_blocked", "challenge_proposals", "challenges")},
                "character": copy.deepcopy(payload.get("character") or {}),
                "terrain": copy.deepcopy(matching_terrain),
                "terrain_unavailable_or_mismatched": matching_terrain is None,
                # The decoder currently exposes this as capture-wide history,
                # not a fight-scoped list. Keep the provenance explicit.
                "placement_moves_capture_history": copy.deepcopy(payload.get("placement_moves") or [])}
            signature = json.dumps(snapshot, sort_keys=True, ensure_ascii=False, default=str)
            if signature != state["signature"]:
                state["signature"] = signature
                self._queue.put(("snapshot", {"fight_id": state["id"], "observed_at": time.time(), "data": snapshot}))
        else:
            self._queue.put(("end", {"fight_id": state["id"], "observed_at": time.time()}))
            del self._states[key]

    def _write_loop(self) -> None:
        while True:
            kind, data = self._queue.get()
            try:
                self._write(kind, data)
            except (OSError, sqlite3.Error, TypeError, ValueError) as exc:
                self.error = str(exc)
                log.exception("fight training observation could not be saved")
            finally:
                self._queue.task_done()

    def _write(self, kind: str, data: dict[str, Any]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(self.path, timeout=10) as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS fights (
                    fight_id TEXT PRIMARY KEY, account_id INTEGER, source TEXT NOT NULL, character_id INTEGER,
                    started_at REAL NOT NULL, observed_from_placement INTEGER NOT NULL, ended_at REAL);
                CREATE TABLE IF NOT EXISTS snapshots (
                    id INTEGER PRIMARY KEY, fight_id TEXT NOT NULL, observed_at REAL NOT NULL, data_json TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS events (
                    fight_id TEXT NOT NULL, offset INTEGER NOT NULL, observed_at REAL NOT NULL,
                    kind TEXT, data_json TEXT NOT NULL, PRIMARY KEY(fight_id, offset));
                CREATE INDEX IF NOT EXISTS fight_training_snapshots ON snapshots(fight_id, id);
                CREATE INDEX IF NOT EXISTS fight_training_events ON events(fight_id, offset);
            """)
            if kind == "start":
                db.execute("INSERT INTO fights VALUES (?,?,?,?,?,?,NULL)", (data["fight_id"], data["account_id"],
                    data["source"], data["character_id"], data["started_at"], int(data["observed_from_placement"])))
            elif kind == "snapshot":
                db.execute("INSERT INTO snapshots(fight_id,observed_at,data_json) VALUES (?,?,?)",
                    (data["fight_id"], data["observed_at"], json.dumps(data["data"], ensure_ascii=False)))
            elif kind == "events":
                db.executemany("INSERT OR IGNORE INTO events VALUES (?,?,?,?,?)", [
                    (data["fight_id"], event["offset"], data["observed_at"], event.get("kind"),
                     json.dumps(event, ensure_ascii=False)) for event in data["events"]])
            elif kind == "end":
                db.execute("UPDATE fights SET ended_at=? WHERE fight_id=?", (data["observed_at"], data["fight_id"]))

    def flush(self) -> None:
        self._queue.join()

    def status(self) -> dict[str, Any]:
        return {"path": str(self.path), "queued_batches": self._queue.qsize(),
                "active_streams": len(self._states), "error": self.error}
