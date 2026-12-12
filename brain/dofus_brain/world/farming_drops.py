"""Durable, deduplicated farming-fight loot observations."""
from __future__ import annotations

import json
import sqlite3
import time
from pathlib import Path
from typing import Any


class FarmingDropStore:
    def __init__(self, path: Path):
        self.path = path

    @staticmethod
    def _value_schema(db: sqlite3.Connection) -> None:
        db.executescript("""
            CREATE TABLE IF NOT EXISTS resource_quotes (
                character_id INTEGER NOT NULL, item_id INTEGER NOT NULL,
                unit_price REAL NOT NULL, observed_at REAL NOT NULL,
                source TEXT NOT NULL, PRIMARY KEY(character_id, item_id)
            );
            CREATE TABLE IF NOT EXISTS fight_resource_values (
                fight_id TEXT NOT NULL, item_id INTEGER NOT NULL, quantity INTEGER NOT NULL,
                category_id INTEGER, unit_price REAL, quote_observed_at REAL, quote_source TEXT,
                PRIMARY KEY(fight_id, item_id)
            );
            CREATE INDEX IF NOT EXISTS fight_resource_values_item ON fight_resource_values(item_id);
        """)

    def record_quotes(self, character_id: int, quotes: dict[int, float], observed_at: float | None = None) -> None:
        if not quotes:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(self.path, timeout=5) as db:
            self._value_schema(db)
            db.executemany("INSERT INTO resource_quotes VALUES (?,?,?,?,?) ON CONFLICT(character_id,item_id) DO UPDATE SET unit_price=excluded.unit_price, observed_at=excluded.observed_at, source=excluded.source", [
                (int(character_id), int(gid), float(price), observed_at if observed_at is not None else time.time(), "auction_minimum")
                for gid, price in quotes.items() if price > 0])

    def session_resource_value(self, character_id: int, started_at: float, now: float | None = None) -> dict[str, Any]:
        if not self.path.exists():
            return {"resource_value": 0, "resource_unpriced": 0, "resource_unknown_category": 0}
        with sqlite3.connect(self.path, timeout=5) as db:
            self._value_schema(db)
            value, unpriced, unknown = db.execute("""
                SELECT COALESCE(SUM(CASE WHEN v.category_id=2 AND v.unit_price IS NOT NULL THEN v.quantity*v.unit_price ELSE 0 END),0),
                       COALESCE(SUM(CASE WHEN v.category_id=2 AND v.unit_price IS NULL THEN v.quantity ELSE 0 END),0),
                       COALESCE(SUM(CASE WHEN v.category_id IS NULL THEN v.quantity ELSE 0 END),0)
                FROM fight_resource_values v JOIN fights f USING(fight_id)
                WHERE f.character_id=? AND f.started_at>=?""", (int(character_id), float(started_at))).fetchone()
        elapsed = max(0, (time.time() if now is None else now) - float(started_at))
        return {"resource_value": round(value, 2), "resource_unpriced": int(unpriced),
                "resource_unknown_category": int(unknown),
                "resource_value_per_hour": round(value * 3600 / elapsed, 2) if elapsed > 0 else None}

    def fight_value(self, fight_id: str) -> dict[str, Any] | None:
        """Return observed direct kamas and the price snapshot for one fight."""
        if not self.path.exists():
            return None
        with sqlite3.connect(self.path, timeout=5) as db:
            self._value_schema(db)
            db.row_factory = sqlite3.Row
            fight = db.execute("SELECT fight_id, character_id, map_id, area_name, subarea_name, started_at, observed_at, kamas FROM fights WHERE fight_id=?", (fight_id,)).fetchone()
            if fight is None:
                return None
            items = [dict(row) for row in db.execute("SELECT item_id, quantity, category_id, unit_price, quote_observed_at, quote_source FROM fight_resource_values WHERE fight_id=? ORDER BY item_id", (fight_id,))]
        return {**dict(fight), "items": items,
                "resource_value": round(sum(item["quantity"] * item["unit_price"] for item in items if item["category_id"] == 2 and item["unit_price"] is not None), 2),
                "resource_unpriced": sum(item["quantity"] for item in items if item["category_id"] == 2 and item["unit_price"] is None),
                "unclassified": sum(item["quantity"] for item in items if item["category_id"] is None)}

    def session_summary(self, character_id: int, started_at: float) -> dict[str, int]:
        if not self.path.exists():
            return {"fights": 0, "wins": 0, "kamas": 0}
        with sqlite3.connect(self.path, timeout=5) as db:
            fights, wins, kamas = db.execute(
                "SELECT COUNT(*), COALESCE(SUM(CASE WHEN outcome=2 THEN 1 ELSE 0 END), 0), "
                "COALESCE(SUM(kamas), 0) FROM fights WHERE character_id=? AND started_at>=?",
                (int(character_id), float(started_at)),
            ).fetchone()
        return {"fights": int(fights), "wins": int(wins), "kamas": int(kamas)}

    def session_fight_intervals(self, character_id: int, started_at: float) -> list[dict[str, Any]]:
        """Time from one recorded fight result to the next queued attack.

        These source timestamps are already written durably for every fight,
        including by older running backends. Do not infer an interval across
        characters, before the session start, or when timestamps overlap.
        """
        if not self.path.exists():
            return []
        with sqlite3.connect(self.path.resolve().as_uri() + "?mode=ro", uri=True, timeout=5) as db:
            db.row_factory = sqlite3.Row
            rows = [dict(row) for row in db.execute(
                "SELECT fight_id, map_id, started_at, observed_at FROM fights "
                "WHERE character_id=? AND started_at>=? AND started_at IS NOT NULL "
                "ORDER BY started_at, observed_at, fight_id", (int(character_id), float(started_at)))]
        intervals = []
        for previous, following in zip(rows, rows[1:]):
            end, start = previous.get("observed_at"), following.get("started_at")
            if end is None or start is None or float(start) < float(end):
                continue
            intervals.append({"previous_fight_id": previous["fight_id"], "next_fight_id": following["fight_id"],
                              "previous_map_id": previous["map_id"], "next_map_id": following["map_id"],
                              "previous_result_at": float(end), "next_attack_queued_at": float(start),
                              "seconds": round(float(start) - float(end), 3),
                              "basis": "result_observed_to_next_attack_queued"})
        return intervals

    def session_fight_xp(self, character_id: int, started_at: float) -> dict[str, int]:
        """Sum only result packets that actually contained a fight XP value."""
        if not self.path.exists():
            return {"fight_xp": 0, "fight_xp_records": 0}
        total = count = 0
        with sqlite3.connect(self.path, timeout=5) as db:
            rows = db.execute("SELECT result_json FROM fights WHERE character_id=? AND started_at>=?",
                              (int(character_id), float(started_at)))
            for (raw,) in rows:
                try:
                    value = json.loads(raw).get("experience_fight_delta")
                except (TypeError, ValueError):
                    continue
                if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
                    total += value
                    count += 1
        return {"fight_xp": total, "fight_xp_records": count}

    def record(self, fight_id: str, character_id: int, context: dict[str, Any],
               reward: dict[str, Any], monsters: list[dict[str, Any]], item_categories: dict[int, int | None] | None = None) -> bool:
        """Write one complete fight and its observed result atomically.

        Attribution is to a monster *type* in the result packet, not an
        individual actor. Group IDs absent from the observed roster are kept
        as candidates but are not counted as confirmed monster attribution.
        """
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(self.path, timeout=5) as db:
            self._value_schema(db)
            db.executescript("""
                PRAGMA foreign_keys=ON;
                CREATE TABLE IF NOT EXISTS fights (
                    fight_id TEXT PRIMARY KEY, character_id INTEGER NOT NULL,
                    map_id INTEGER, x INTEGER, y INTEGER, subarea_id INTEGER,
                    subarea_name TEXT, area_name TEXT, started_at REAL,
                    observed_at REAL NOT NULL, outcome INTEGER, kamas INTEGER,
                    roster_complete INTEGER NOT NULL, result_json TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS fight_measurements (
                    fight_id TEXT PRIMARY KEY REFERENCES fights(fight_id),
                    duration_seconds REAL, monster_count INTEGER, total_monster_level INTEGER,
                    xp INTEGER, duration_basis TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS fight_monsters (
                    fight_id TEXT NOT NULL REFERENCES fights(fight_id), actor_id INTEGER NOT NULL,
                    monster_id INTEGER NOT NULL, name TEXT, level INTEGER, grade INTEGER,
                    observed_after_first_turn INTEGER NOT NULL DEFAULT 0,
                    PRIMARY KEY(fight_id, actor_id)
                );
                CREATE TABLE IF NOT EXISTS drops (
                    fight_id TEXT NOT NULL REFERENCES fights(fight_id), group_index INTEGER NOT NULL,
                    source_monster_id INTEGER, source_verified INTEGER NOT NULL,
                    item_id INTEGER NOT NULL, quantity INTEGER NOT NULL
                );
                CREATE INDEX IF NOT EXISTS drops_item ON drops(item_id);
                CREATE INDEX IF NOT EXISTS drops_monster ON drops(source_monster_id);
                CREATE VIEW IF NOT EXISTS drops_by_map AS
                    SELECT f.map_id, d.item_id, d.source_monster_id, d.source_verified,
                           SUM(d.quantity) AS quantity, COUNT(DISTINCT d.fight_id) AS fights_with_drop
                    FROM drops d JOIN fights f USING(fight_id)
                    GROUP BY f.map_id, d.item_id, d.source_monster_id, d.source_verified;
                CREATE VIEW IF NOT EXISTS drops_by_area AS
                    SELECT f.area_name, d.item_id, d.source_monster_id,
                           d.source_verified, SUM(d.quantity) AS quantity, COUNT(DISTINCT d.fight_id) AS fights_with_drop
                    FROM drops d JOIN fights f USING(fight_id)
                    GROUP BY f.area_name, d.item_id, d.source_monster_id, d.source_verified;
                CREATE VIEW IF NOT EXISTS drops_by_subarea AS
                    SELECT f.subarea_id, f.subarea_name, d.item_id, d.source_monster_id, d.source_verified,
                           SUM(d.quantity) AS quantity, COUNT(DISTINCT d.fight_id) AS fights_with_drop
                    FROM drops d JOIN fights f USING(fight_id)
                    GROUP BY f.subarea_id, f.subarea_name, d.item_id, d.source_monster_id, d.source_verified;
                CREATE VIEW IF NOT EXISTS drops_by_monster AS
                    SELECT d.source_monster_id AS monster_id, d.item_id, SUM(d.quantity) AS quantity,
                           COUNT(DISTINCT d.fight_id) AS fights_with_drop
                    FROM drops d WHERE d.source_verified = 1 GROUP BY d.source_monster_id, d.item_id;
                CREATE VIEW IF NOT EXISTS monster_encounters AS
                    SELECT monster_id, COUNT(*) AS monsters_observed, COUNT(DISTINCT fight_id) AS fights
                    FROM fight_monsters GROUP BY monster_id;
                CREATE VIEW IF NOT EXISTS fight_value_by_area AS
                    SELECT f.character_id, f.area_name, f.subarea_id, f.subarea_name, f.map_id,
                           COUNT(*) AS fights, SUM(COALESCE(f.kamas, 0)) AS direct_kamas,
                           SUM(COALESCE((SELECT SUM(v.quantity*v.unit_price) FROM fight_resource_values v
                               WHERE v.fight_id=f.fight_id AND v.category_id=2 AND v.unit_price IS NOT NULL), 0)) AS estimated_resource_kamas,
                           SUM(COALESCE((SELECT SUM(v.quantity) FROM fight_resource_values v
                               WHERE v.fight_id=f.fight_id AND v.category_id=2 AND v.unit_price IS NULL), 0)) AS unpriced_resource_units
                    FROM fights f GROUP BY f.character_id, f.area_name, f.subarea_id, f.subarea_name, f.map_id;
            """)
            position = context.get("map_position") or {}
            observed_at = context.get("result_observed_at") or time.time()
            cursor = db.execute("INSERT OR IGNORE INTO fights VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)", (
                fight_id, int(character_id), context.get("map_id"), position.get("x"), position.get("y"),
                position.get("sub_area_id"), position.get("subarea_name"), position.get("area_name"),
                context.get("started_at"), observed_at, reward.get("outcome"), reward.get("kamas"),
                int(bool(context.get("roster_complete"))), json.dumps(reward, ensure_ascii=False)))
            if cursor.rowcount == 0:
                return False
            started = context.get("started_at")
            duration = max(0.0, observed_at - float(started)) if isinstance(started, (int, float)) else None
            db.execute("INSERT INTO fight_measurements VALUES (?,?,?,?,?,?)", (
                fight_id, duration, context.get("members"), context.get("total_level"),
                reward.get("experience_fight_delta"), "attack_queued_to_result_recorded"))
            known = {int(m["monster_id"]) for m in monsters}
            for monster in monsters:
                db.execute("INSERT OR IGNORE INTO fight_monsters VALUES (?,?,?,?,?,?,?)", (
                    fight_id, int(monster["actor_id"]), int(monster["monster_id"]), monster.get("name"),
                    monster.get("level"), monster.get("grade"), int(bool(monster.get("observed_after_first_turn")))))
            for index, group in enumerate(reward.get("groups") or ()):
                source = group.get("source_monster_id")
                for item in group.get("items") or ():
                    db.execute("INSERT INTO drops VALUES (?,?,?,?,?,?)", (
                        fight_id, index, source, int(source is not None and int(source) in known),
                        int(item["item_id"]), int(item["quantity"])))
            for gid, amount in db.execute("SELECT item_id, SUM(quantity) FROM drops WHERE fight_id=? GROUP BY item_id", (fight_id,)).fetchall():
                category = (item_categories or {}).get(gid)
                quote = db.execute("SELECT unit_price, observed_at, source FROM resource_quotes WHERE character_id=? AND item_id=?", (int(character_id), gid)).fetchone() if category == 2 else None
                db.execute("INSERT INTO fight_resource_values VALUES (?,?,?,?,?,?,?)", (fight_id, gid, amount, category, *(quote or (None, None, None))))
            return True


def observed_fighter_updates(events: list[dict[str, Any]]):
    """Yield the fighter records carried by each supported fight event."""
    for event in events:
        kind = event.get("kind")
        if kind == "fighter_show":
            yield {**event, "id": event.get("actor_id")}
        elif kind == "fighter_refresh" and event.get("fighter"):
            yield event["fighter"]
        elif kind == "fighter_synchronize":
            yield from event.get("fighters") or ()


def observed_fighter_team(events: list[dict[str, Any]], actor_id: int) -> int | None:
    return next((fighter["team"] for fighter in observed_fighter_updates(events)
                 if fighter.get("id") == actor_id and fighter.get("team") is not None), None)


def observed_monsters(events: list[dict[str, Any]], character_id: int) -> list[dict[str, Any]]:
    """Extract enemy types observed during the fight, including late arrivals."""
    own_team = observed_fighter_team(events, character_id)
    if own_team is None:
        return []
    monsters: dict[int, dict[str, Any]] = {}
    first_turn = False
    for event in events:
        if event.get("kind") == "turn_marker":
            first_turn = True
        for fighter in observed_fighter_updates([event]):
            if (fighter.get("team") is None or fighter["team"] == own_team
                    or fighter.get("monster_id") is None or fighter.get("id") is None):
                continue
            actor = int(fighter["id"])
            if actor not in monsters:
                monsters[actor] = {"actor_id": actor, "monster_id": int(fighter["monster_id"]),
                                   "name": fighter.get("name"), "level": fighter.get("level"), "grade": fighter.get("grade"),
                                   "observed_after_first_turn": first_turn}
    return list(monsters.values())
