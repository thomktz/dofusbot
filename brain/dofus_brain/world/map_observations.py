"""Persistent, historical facts observed on live exploration maps.

Rows are keyed by map ID (not coordinates). Availability and monster packs
are timestamped observations, never promises about the current spawn state.
"""
from __future__ import annotations

import json
import sqlite3
import time
from pathlib import Path
from typing import Any
from ..textnorm import norm


class MapObservationStore:
    def __init__(self, path: Path):
        self.path = Path(path)

    def pressure_gates(self, map_id: int, observed: set[tuple[int, int]]) -> set[tuple[int, int]]:
        """Keep confirmed plate and gate cells across reloads."""
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(self.path, timeout=5) as db:
            db.execute("""CREATE TABLE IF NOT EXISTS map_pressure_gates (
                map_id INTEGER NOT NULL, plate_cell INTEGER NOT NULL, gate_cell INTEGER NOT NULL,
                PRIMARY KEY(map_id, plate_cell, gate_cell))""")
            db.executemany("INSERT OR IGNORE INTO map_pressure_gates VALUES (?,?,?)",
                           [(map_id, plate, gate) for plate, gate in observed])
            return set(db.execute("SELECT plate_cell, gate_cell FROM map_pressure_gates WHERE map_id = ?",
                                  (map_id,)).fetchall())

    def confirmed_element_sources(self, element_id: int) -> list[tuple[int, int]]:
        """Return observed map/skill pairs for a previously confirmed element."""
        if not self.path.exists():
            return []
        with sqlite3.connect(self.path, timeout=5) as db:
            try:
                rows = db.execute("SELECT DISTINCT map_id, skill_id FROM map_skill_confirmations WHERE element_id = ?",
                                  (int(element_id),)).fetchall()
            except sqlite3.OperationalError:
                return []
        return [(int(map_id), int(skill_id)) for map_id, skill_id in rows]

    @staticmethod
    def _schema(db: sqlite3.Connection) -> None:
        db.executescript("""
            CREATE TABLE IF NOT EXISTS maps (
                map_id INTEGER PRIMARY KEY, world_map INTEGER, x INTEGER, y INTEGER,
                subarea_id INTEGER, area_name TEXT, subarea_name TEXT, last_seen REAL NOT NULL
            );
            CREATE TABLE IF NOT EXISTS resources (
                map_id INTEGER NOT NULL, element_id INTEGER NOT NULL, item_id INTEGER NOT NULL,
                name TEXT, gfx_id INTEGER, cell INTEGER, job_id INTEGER, skill_id INTEGER,
                level_min INTEGER, last_available INTEGER, last_seen REAL NOT NULL,
                PRIMARY KEY(map_id, element_id, item_id)
            );
            CREATE INDEX IF NOT EXISTS resource_by_item ON resources(item_id, map_id);
            CREATE TABLE IF NOT EXISTS npc_sightings (
                npc_id INTEGER NOT NULL, map_id INTEGER NOT NULL, cell INTEGER,
                last_seen REAL NOT NULL, PRIMARY KEY(npc_id, map_id)
            );
            CREATE TABLE IF NOT EXISTS npc_shop_purchases (
                item_id INTEGER NOT NULL, npc_id INTEGER NOT NULL, map_id INTEGER NOT NULL,
                unit_price REAL NOT NULL, last_seen REAL NOT NULL,
                PRIMARY KEY(item_id, npc_id, map_id)
            );
            CREATE TABLE IF NOT EXISTS resource_states (
                map_id INTEGER NOT NULL, element_id INTEGER NOT NULL, item_id INTEGER NOT NULL,
                server_id INTEGER NOT NULL DEFAULT 0, state INTEGER NOT NULL, last_seen REAL NOT NULL,
                PRIMARY KEY(map_id, element_id, item_id, server_id)
            );
            CREATE TABLE IF NOT EXISTS asset_resource_refs (
                map_id INTEGER NOT NULL, element_id INTEGER NOT NULL, gfx_id INTEGER NOT NULL,
                cell INTEGER, scanned_at REAL NOT NULL, PRIMARY KEY(map_id, element_id)
            );
            CREATE INDEX IF NOT EXISTS asset_resource_refs_gfx ON asset_resource_refs(gfx_id, map_id);
            CREATE TABLE IF NOT EXISTS asset_resource_scans (map_id INTEGER PRIMARY KEY, scanned_at REAL NOT NULL);
            CREATE TABLE IF NOT EXISTS asset_resource_failures (map_id INTEGER PRIMARY KEY, retry_after REAL NOT NULL);
            CREATE TABLE IF NOT EXISTS map_skills (
                map_id INTEGER NOT NULL, element_id INTEGER NOT NULL, skill_id INTEGER NOT NULL,
                cell INTEGER, last_seen REAL NOT NULL, PRIMARY KEY(map_id, element_id, skill_id)
            );
            CREATE INDEX IF NOT EXISTS map_skill_lookup ON map_skills(skill_id, map_id);
            CREATE TABLE IF NOT EXISTS map_skill_confirmations (
                map_id INTEGER NOT NULL, element_id INTEGER NOT NULL, skill_id INTEGER NOT NULL,
                last_seen REAL NOT NULL, PRIMARY KEY(map_id, element_id, skill_id)
            );
            CREATE TABLE IF NOT EXISTS map_skill_confirmed_cells (
                map_id INTEGER NOT NULL, element_id INTEGER NOT NULL, skill_id INTEGER NOT NULL,
                cell INTEGER NOT NULL, last_seen REAL NOT NULL, PRIMARY KEY(map_id, element_id, skill_id)
            );
            CREATE TABLE IF NOT EXISTS gfx_resources (
                gfx_id INTEGER NOT NULL, item_id INTEGER NOT NULL, job_id INTEGER,
                last_seen REAL NOT NULL, PRIMARY KEY(gfx_id, item_id)
            );
            CREATE TABLE IF NOT EXISTS monster_packs (
                map_id INTEGER NOT NULL, server_id INTEGER NOT NULL DEFAULT 0,
                composition TEXT NOT NULL, total_level INTEGER, last_seen REAL NOT NULL,
                PRIMARY KEY(map_id, server_id, composition)
            );
        """)

    def observe(self, payload: dict[str, Any], observed_at: float | None = None) -> None:
        map_id = payload.get("map_id")
        if map_id is None or (payload.get("fight") or {}).get("active"):
            return
        timestamp = float(observed_at if observed_at is not None else time.time())
        position = payload.get("map_position") or {}
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(self.path, timeout=5) as db:
            self._schema(db)
            server = (payload.get("character") or {}).get("server_id") or 0
            db.execute("""INSERT INTO maps VALUES (?,?,?,?,?,?,?,?)
                ON CONFLICT(map_id) DO UPDATE SET
                  world_map=COALESCE(excluded.world_map,maps.world_map), x=COALESCE(excluded.x,maps.x),
                  y=COALESCE(excluded.y,maps.y), subarea_id=COALESCE(excluded.subarea_id,maps.subarea_id),
                  area_name=COALESCE(excluded.area_name,maps.area_name),
                  subarea_name=COALESCE(excluded.subarea_name,maps.subarea_name), last_seen=excluded.last_seen
                  WHERE excluded.last_seen >= maps.last_seen""",
                (int(map_id), position.get("world_map"), position.get("x"), position.get("y"),
                 position.get("sub_area_id"), position.get("area_name"), position.get("subarea_name"), timestamp))
            for npc in payload.get("npcs") or ():
                db.execute("""INSERT INTO npc_sightings VALUES (?,?,?,?)
                    ON CONFLICT(npc_id,map_id) DO UPDATE SET cell=excluded.cell,last_seen=excluded.last_seen
                    WHERE excluded.last_seen >= npc_sightings.last_seen""",
                    (int(npc["npc_id"]), int(map_id), npc.get("cell"), timestamp))
            for node in payload.get("interactives") or ():
                # A protocol map snapshot can include elements for which the
                # explicit on-current-map flag is false, even with enabled
                # skills. They are not sightings on this map.
                if node.get("available") is False:
                    continue
                if node.get("id") is not None:
                    for skill in node.get("skill_instances") or ():
                        if isinstance(skill.get("skill_id"), int) and skill.get("skill_instance_uid") is not None:
                            db.execute("""INSERT INTO map_skills VALUES (?,?,?,?,?)
                                ON CONFLICT(map_id,element_id,skill_id) DO UPDATE SET
                                  cell=COALESCE(excluded.cell,map_skills.cell),last_seen=excluded.last_seen
                                  WHERE excluded.last_seen >= map_skills.last_seen""",
                                (int(map_id), int(node["id"]), int(skill["skill_id"]), node.get("cell"), timestamp))
                            if node.get("available") is True:
                                db.execute("""INSERT INTO map_skill_confirmations VALUES (?,?,?,?)
                                    ON CONFLICT(map_id,element_id,skill_id) DO UPDATE SET last_seen=excluded.last_seen
                                    WHERE excluded.last_seen >= map_skill_confirmations.last_seen""",
                                    (int(map_id), int(node["id"]), int(skill["skill_id"]), timestamp))
                                if node.get("cell") is not None:
                                    db.execute("""INSERT INTO map_skill_confirmed_cells VALUES (?,?,?,?,?)
                                        ON CONFLICT(map_id,element_id,skill_id) DO UPDATE SET cell=excluded.cell,last_seen=excluded.last_seen
                                        WHERE excluded.last_seen >= map_skill_confirmed_cells.last_seen""",
                                        (int(map_id), int(node["id"]), int(skill["skill_id"]), int(node["cell"]), timestamp))
                if node.get("resource_id") is None or node.get("id") is None:
                    continue
                item, element, gfx = int(node["resource_id"]), int(node["id"]), node.get("gfx_id")
                available = node.get("available")
                # A confirmed sighting is historical evidence even when its
                # asynchronous write arrives after a newer unknown snapshot.
                if available is True:
                    db.execute("""UPDATE resources SET last_available=1
                        WHERE map_id=? AND element_id=? AND item_id=? AND last_available IS NULL""",
                        (int(map_id), element, item))
                db.execute("""INSERT INTO resources VALUES (?,?,?,?,?,?,?,?,?,?,?)
                    ON CONFLICT(map_id,element_id,item_id) DO UPDATE SET
                    name=COALESCE(excluded.name,resources.name), gfx_id=COALESCE(excluded.gfx_id,resources.gfx_id),
                    cell=COALESCE(excluded.cell,resources.cell), job_id=COALESCE(excluded.job_id,resources.job_id),
                    skill_id=COALESCE(excluded.skill_id,resources.skill_id), level_min=COALESCE(excluded.level_min,resources.level_min),
                    last_available=COALESCE(excluded.last_available,resources.last_available), last_seen=excluded.last_seen
                    WHERE excluded.last_seen >= resources.last_seen""",
                    (int(map_id), element, item, node.get("resource_name"), gfx, node.get("cell"), node.get("job_id"),
                     node.get("skill_id"), node.get("level_min"), None if available is None else int(bool(available)), timestamp))
                state = node.get("state")
                if isinstance(state, int) and not isinstance(state, bool):
                    db.execute("""INSERT INTO resource_states VALUES (?,?,?,?,?,?)
                        ON CONFLICT(map_id,element_id,item_id,server_id) DO UPDATE SET
                          state=excluded.state, last_seen=excluded.last_seen
                        WHERE excluded.last_seen >= resource_states.last_seen""",
                        (int(map_id), element, item, int(server), state, timestamp))
                if gfx is not None and int(gfx) > 0:
                    db.execute("""INSERT INTO gfx_resources VALUES (?,?,?,?) ON CONFLICT(gfx_id,item_id)
                        DO UPDATE SET job_id=COALESCE(excluded.job_id,gfx_resources.job_id), last_seen=excluded.last_seen
                        WHERE excluded.last_seen >= gfx_resources.last_seen""",
                        (int(gfx), item, node.get("job_id"), timestamp))
            for group in payload.get("groups") or ():
                members = sorted(({"monster_id": member.get("monster_id"), "name": member.get("name"), "level": member.get("level")}
                                  for member in group.get("members") or () if member.get("monster_id") is not None),
                                 key=lambda member: (int(member["monster_id"]), int(member.get("level") or 0)))
                if not members:
                    continue
                levels = [member["level"] for member in members if isinstance(member.get("level"), int)]
                total = sum(levels) if len(levels) == len(members) else None
                db.execute("""INSERT INTO monster_packs VALUES (?,?,?,?,?)
                    ON CONFLICT(map_id,server_id,composition) DO UPDATE SET last_seen=excluded.last_seen
                    WHERE excluded.last_seen >= monster_packs.last_seen""",
                    (int(map_id), int(server), json.dumps(members, ensure_ascii=False, sort_keys=True), total, timestamp))

    def resource_counts(self, item_ids: set[int], *, confirmed_only: bool = False) -> dict[int, int]:
        if not item_ids or not self.path.exists():
            return {}
        with sqlite3.connect(self.path, timeout=5) as db:
            self._schema(db)
            marks = ",".join("?" for _ in item_ids)
            on_map = " AND last_available=1" if confirmed_only else ""
            return {int(map_id): int(count) for map_id, count in db.execute(
                f"SELECT map_id, COUNT(DISTINCT element_id) FROM resources WHERE item_id IN ({marks}){on_map} GROUP BY map_id",
                tuple(sorted(item_ids)))}

    def confirmed_resource_ids(self, map_ids: list[int]) -> set[int]:
        if not map_ids or not self.path.exists():
            return set()
        with sqlite3.connect(self.path, timeout=5) as db:
            self._schema(db)
            return {int(gid) for gid, in db.execute(
                """SELECT DISTINCT item_id FROM resources
                   WHERE last_available=1 AND map_id IN (SELECT value FROM json_each(?))""",
                (json.dumps(map_ids),))}

    def resource_sources(self, item_id: int, limit: int = 12) -> list[dict[str, Any]]:
        """Historical sightings, not a claim that the nodes are currently ready."""
        if not self.path.exists():
            return []
        with sqlite3.connect(self.path, timeout=5) as db:
            self._schema(db)
            db.row_factory = sqlite3.Row
            return [dict(row) for row in db.execute("""
                SELECT r.map_id, m.world_map, m.x, m.y, m.area_name, m.subarea_name,
                       COUNT(DISTINCT r.element_id) AS nodes,
                       COUNT(DISTINCT CASE WHEN r.last_available=1 THEN r.element_id END) AS confirmed_nodes,
                       MAX(r.last_seen) AS last_seen
                FROM resources r LEFT JOIN maps m ON m.map_id=r.map_id
                WHERE r.item_id=? GROUP BY r.map_id
                ORDER BY confirmed_nodes DESC, nodes DESC, last_seen DESC LIMIT ?
            """, (int(item_id), int(limit)))]

    def npc_locations(self, npc_id: int) -> list[dict]:
        if not self.path.exists():
            return []
        with sqlite3.connect(self.path, timeout=5) as db:
            self._schema(db)
            db.row_factory = sqlite3.Row
            return [dict(row) for row in db.execute("""
                SELECT n.map_id, n.cell, n.last_seen, m.x, m.y, m.area_name, m.subarea_name
                FROM npc_sightings n LEFT JOIN maps m USING(map_id)
                WHERE n.npc_id=? ORDER BY n.last_seen DESC
            """, (int(npc_id),))]

    def observe_npc_purchase(self, item_id: int, npc_id: int, map_id: int, unit_price: float) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(self.path, timeout=5) as db:
            self._schema(db)
            db.execute("""INSERT INTO npc_shop_purchases VALUES (?,?,?,?,?)
                ON CONFLICT(item_id,npc_id,map_id) DO UPDATE SET
                    unit_price=excluded.unit_price,last_seen=excluded.last_seen""",
                (item_id, npc_id, map_id, unit_price, time.time()))

    def npc_shops_for_item(self, item_id: int) -> list[dict]:
        if not self.path.exists():
            return []
        with sqlite3.connect(self.path, timeout=5) as db:
            self._schema(db)
            db.row_factory = sqlite3.Row
            return [dict(row) for row in db.execute("""
                SELECT n.npc_id,n.map_id,n.unit_price,n.last_seen,m.x,m.y,m.area_name,m.subarea_name
                FROM npc_shop_purchases n LEFT JOIN maps m USING(map_id)
                WHERE n.item_id=? ORDER BY n.last_seen DESC
            """, (int(item_id),))]

    def monster_counts(self, monster_ids: set[int], server_id: int | None = None, *,
                       min_pack_size: int = 1, all_members: bool = False,
                       max_total_level: int | None = None) -> dict[int, int]:
        """Historical matching pack compositions, never a live spawn claim."""
        if not monster_ids or not self.path.exists():
            return {}
        with sqlite3.connect(self.path, timeout=5) as db:
            self._schema(db)
            ids = json.dumps(sorted(monster_ids))
            return {int(map_id): int(count) for map_id, count in db.execute("""
                SELECT p.map_id, COUNT(DISTINCT p.composition)
                FROM monster_packs p
                WHERE (p.server_id = 0 OR (? IS NOT NULL AND p.server_id = ?))
                  AND json_array_length(p.composition) >= ?
                  AND (? IS NULL OR p.total_level <= ?)
                  AND EXISTS (SELECT 1 FROM json_each(p.composition) member
                    WHERE json_extract(member.value, '$.monster_id') IN
                        (SELECT value FROM json_each(?)))
                  AND (NOT ? OR NOT EXISTS (SELECT 1 FROM json_each(p.composition) member
                    WHERE COALESCE(json_extract(member.value, '$.monster_id'), 0) NOT IN
                        (SELECT value FROM json_each(?))))
                GROUP BY p.map_id
            """, (server_id, server_id, min_pack_size, max_total_level, max_total_level, ids, all_members, ids))}

    def maps_with_packs(self, map_ids: list[int], min_pack_size: int, server_id: int | None) -> set[int]:
        """Historical observations of packs meeting the requested size."""
        if not map_ids or not self.path.exists():
            return set()
        with sqlite3.connect(self.path, timeout=5) as db:
            self._schema(db)
            return {int(map_id) for map_id, in db.execute("""
                SELECT DISTINCT p.map_id FROM monster_packs p
                WHERE p.map_id IN (SELECT value FROM json_each(?))
                  AND (p.server_id = 0 OR p.server_id = ?)
                  AND json_array_length(p.composition) >= ?
            """, (json.dumps(map_ids), server_id, min_pack_size))}

    def xp_pack_sightings(self, subarea_ids: list[int], level: int, server_id: int | None) -> dict[int, dict]:
        """Find open-world maps where two- or three-monster packs were seen."""
        if not subarea_ids or not self.path.exists():
            return {}
        with sqlite3.connect(self.path, timeout=5) as db:
            self._schema(db)
            rows = db.execute("""
                SELECT m.subarea_id, m.map_id, m.x, m.y, MAX(p.last_seen)
                FROM monster_packs p JOIN maps m USING (map_id)
                WHERE m.subarea_id IN (SELECT value FROM json_each(?))
                  AND m.world_map = 1
                  AND (p.server_id = 0 OR p.server_id = ?)
                  AND p.total_level BETWEEN ? AND ?
                  AND json_array_length(p.composition) BETWEEN 2 AND 3
                GROUP BY m.subarea_id, m.map_id
                ORDER BY MAX(p.last_seen) DESC, m.map_id
            """, (json.dumps(subarea_ids), server_id, (3 * level + 3) // 4, 2 * level))
            sightings = {}
            for subarea_id, map_id, x, y, seen_at in rows:
                entry = sightings.setdefault(subarea_id, {
                    "observed_maps": 0, "last_seen": seen_at, "waypoint": {"map_id": map_id, "x": x, "y": y},
                })
                entry["observed_maps"] += 1
            return sightings

    def skill_sources(self, skill_id: int, limit: int | None = 12) -> list[dict[str, Any]]:
        if not self.path.exists():
            return []
        with sqlite3.connect(self.path, timeout=5) as db:
            self._schema(db)
            db.row_factory = sqlite3.Row
            rows = [dict(row) for row in db.execute("""SELECT s.map_id, m.x, m.y, m.area_name, m.subarea_name,
                        COUNT(*) AS stations, COUNT(c.element_id) AS confirmed_stations, MAX(s.last_seen) AS last_seen,
                        GROUP_CONCAT(DISTINCT s.cell) AS station_cells,
                        GROUP_CONCAT(DISTINCT CASE WHEN cc.cell=s.cell THEN cc.cell END) AS confirmed_cells
                    FROM map_skills s LEFT JOIN maps m ON m.map_id=s.map_id
                    LEFT JOIN map_skill_confirmations c ON c.map_id=s.map_id AND c.element_id=s.element_id AND c.skill_id=s.skill_id
                    LEFT JOIN map_skill_confirmed_cells cc ON cc.map_id=s.map_id AND cc.element_id=s.element_id AND cc.skill_id=s.skill_id
                    WHERE s.skill_id=? GROUP BY s.map_id ORDER BY confirmed_stations DESC, last_seen DESC LIMIT ?""",
                    (int(skill_id), -1 if limit is None else max(1, min(int(limit), 50))))]
            for row in rows:
                row["station_cells"] = [int(cell) for cell in (row["station_cells"] or "").split(",") if cell]
                row["confirmed_cells"] = [int(cell) for cell in (row["confirmed_cells"] or "").split(",") if cell]
            return rows

    def infer_asset_resources(self, asset: dict[str, Any] | None) -> list[dict[str, Any]]:
        """Match map references only to unambiguous, previously observed graphics.

        Static references do not establish that a node exists or is ready in
        the current server snapshot. Conflicting graphics are never inferred.
        """
        if not asset or not self.path.exists():
            return []
        with sqlite3.connect(self.path, timeout=5) as db:
            self._schema(db)
            rows = db.execute("""SELECT gfx_id, MIN(item_id), COUNT(DISTINCT item_id),
                                        MAX(job_id), MAX(last_seen)
                                 FROM gfx_resources GROUP BY gfx_id""").fetchall()
            lookup = {int(gfx): (int(item), job, seen) for gfx, item, count, job, seen in rows if count == 1}
            names = {int(gid): name for gid, name in db.execute(
                "SELECT item_id, MAX(name) FROM resources WHERE name IS NOT NULL GROUP BY item_id")}
        matches = []
        for element_id, ref in (asset.get("interactives") or {}).items():
            if not isinstance(ref, dict) or not isinstance(ref.get("gfx_id"), int):
                continue
            evidence = lookup.get(ref["gfx_id"])
            if evidence is None:
                continue
            item_id, job_id, last_seen = evidence
            matches.append({"element_id": int(element_id), "cell": ref.get("cell"), "gfx_id": ref["gfx_id"],
                            "item_id": item_id, "name": names.get(item_id), "job_id": job_id,
                            "evidence": "inferred_from_observed_graphic", "last_seen": last_seen,
                            "available": None})
        return matches

    def index_asset_map(self, map_id: int, asset: dict[str, Any] | None, scanned_at: float | None = None) -> bool:
        """Cache one installed map's graphic references without inferring spawns."""
        if not asset or not isinstance(asset.get("interactives"), dict):
            return False
        stamp = float(time.time() if scanned_at is None else scanned_at)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(self.path, timeout=5) as db:
            self._schema(db)
            # Scans run in worker threads. Serialize the timestamp check and
            # replacement so an older scan finishing late cannot discard a
            # newer map's references (or its completed-scan marker).
            db.execute("BEGIN IMMEDIATE")
            current = db.execute("SELECT scanned_at FROM asset_resource_scans WHERE map_id=?",
                                 (int(map_id),)).fetchone()
            if current is not None and float(current[0]) > stamp:
                return False
            db.execute("DELETE FROM asset_resource_refs WHERE map_id=?", (int(map_id),))
            refs = [(int(map_id), int(key), int(ref["gfx_id"]), ref.get("cell"), stamp)
                    for key, ref in asset["interactives"].items()
                    if isinstance(ref, dict) and isinstance(ref.get("gfx_id"), int) and ref["gfx_id"] > 0]
            db.executemany("INSERT INTO asset_resource_refs VALUES (?,?,?,?,?)", refs)
            db.execute("INSERT INTO asset_resource_scans VALUES (?,?) ON CONFLICT(map_id) DO UPDATE SET scanned_at=excluded.scanned_at", (int(map_id), stamp))
            db.execute("DELETE FROM asset_resource_failures WHERE map_id=?", (int(map_id),))
        return True

    def defer_asset_map(self, map_id: int, retry_after: float) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(self.path, timeout=5) as db:
            self._schema(db)
            db.execute("INSERT INTO asset_resource_failures VALUES (?,?) ON CONFLICT(map_id) DO UPDATE SET retry_after=excluded.retry_after", (int(map_id), float(retry_after)))

    def inferred_resource_counts(self, item_ids: set[int]) -> dict[int, int]:
        if not item_ids or not self.path.exists():
            return {}
        with sqlite3.connect(self.path, timeout=5) as db:
            self._schema(db)
            marks = ",".join("?" for _ in item_ids)
            return {int(mid): int(count) for mid, count in db.execute(f"""
                SELECT a.map_id, COUNT(*) FROM asset_resource_refs a
                JOIN (SELECT gfx_id, MIN(item_id) AS item_id FROM gfx_resources
                      GROUP BY gfx_id HAVING COUNT(DISTINCT item_id)=1) g ON g.gfx_id=a.gfx_id
                WHERE g.item_id IN ({marks}) GROUP BY a.map_id
            """, tuple(sorted(item_ids)))}

    def unscanned_asset_maps(self, map_ids: list[int], limit: int = 16) -> list[int]:
        if not self.path.exists():
            return [int(mid) for mid in map_ids[:limit]]
        with sqlite3.connect(self.path, timeout=5) as db:
            self._schema(db)
            scanned = {int(row[0]) for row in db.execute("SELECT map_id FROM asset_resource_scans")}
            scanned.update(int(row[0]) for row in db.execute("SELECT map_id FROM asset_resource_failures WHERE retry_after>?", (time.time(),)))
        return [int(mid) for mid in map_ids if int(mid) not in scanned][:max(0, min(int(limit), 32))]

    def asset_scan_progress(self, map_ids: list[int]) -> dict[str, int]:
        """Count successfully indexed, temporarily deferred and untried maps."""
        wanted = {int(mid) for mid in map_ids}
        scanned: set[int] = set()
        deferred: set[int] = set()
        if self.path.exists():
            with sqlite3.connect(self.path, timeout=5) as db:
                self._schema(db)
                scanned = {int(row[0]) for row in db.execute("SELECT map_id FROM asset_resource_scans")} & wanted
                deferred = {int(row[0]) for row in db.execute(
                    "SELECT map_id FROM asset_resource_failures WHERE retry_after>?", (time.time(),))} & wanted
        deferred -= scanned
        return {"total": len(wanted), "scanned": len(scanned), "deferred": len(deferred),
                "remaining": len(wanted - scanned - deferred)}

    def asset_atlas(self, limit: int = 250, *, query: str | None = None) -> list[dict[str, Any]]:
        """Cached map-asset hints; all matches remain unconfirmed."""
        if not self.path.exists():
            return []
        with sqlite3.connect(self.path, timeout=5) as db:
            self._schema(db)
            db.row_factory = sqlite3.Row
            db.create_function("casefold_text", 1, lambda value: norm(str(value or "")))
            needle = norm(query or "")
            rows = db.execute("""SELECT a.map_id, g.item_id, MAX(r.name) AS name,
                                        COUNT(DISTINCT a.element_id) AS nodes, MAX(a.scanned_at) AS scanned_at
                                 FROM asset_resource_refs a
                                 JOIN (SELECT gfx_id, MIN(item_id) AS item_id FROM gfx_resources
                                       GROUP BY gfx_id HAVING COUNT(DISTINCT item_id)=1) g ON a.gfx_id=g.gfx_id
                                 LEFT JOIN (SELECT item_id, MAX(name) AS name FROM resources GROUP BY item_id) r
                                   ON r.item_id=g.item_id
                                 WHERE (?='' OR instr(casefold_text(r.name), ?) > 0 OR
                                        instr(CAST(a.map_id AS TEXT), ?) > 0)
                                 GROUP BY a.map_id, g.item_id ORDER BY scanned_at DESC LIMIT ?""",
                              (needle, needle, needle, max(1, min(int(limit), 1000)))).fetchall()
            return [dict(row) for row in rows]

    def inferred_resource_sources(self, item_id: int, limit: int = 12) -> list[dict[str, Any]]:
        if not self.path.exists() or int(limit) <= 0:
            return []
        with sqlite3.connect(self.path, timeout=5) as db:
            self._schema(db)
            db.row_factory = sqlite3.Row
            rows = db.execute("""SELECT a.map_id, g.item_id, MAX(r.name) AS name,
                                        COUNT(DISTINCT a.element_id) AS nodes, MAX(a.scanned_at) AS scanned_at
                                 FROM asset_resource_refs a
                                 JOIN (SELECT gfx_id, MIN(item_id) AS item_id FROM gfx_resources
                                       GROUP BY gfx_id HAVING COUNT(DISTINCT item_id)=1) g ON a.gfx_id=g.gfx_id
                                 LEFT JOIN (SELECT item_id, MAX(name) AS name FROM resources GROUP BY item_id) r
                                   ON r.item_id=g.item_id
                                 WHERE g.item_id=?
                                 GROUP BY a.map_id, g.item_id ORDER BY scanned_at DESC LIMIT ?""",
                              (int(item_id), min(int(limit), 50))).fetchall()
            return [dict(row) for row in rows]

    def atlas(self, *, area: str | None = None, query: str | None = None, limit: int = 250) -> list[dict[str, Any]]:
        """Recently observed maps with resource and pack summaries."""
        if not self.path.exists():
            return []
        with sqlite3.connect(self.path, timeout=5) as db:
            self._schema(db)
            db.row_factory = sqlite3.Row
            db.create_function("casefold_text", 1, lambda value: norm(str(value or "")))
            needle = norm(query or "")
            maps = [dict(row) for row in db.execute(
                """SELECT m.* FROM maps m
                WHERE (? IS NULL OR m.area_name=? OR m.subarea_name=?)
                  AND (?='' OR instr(casefold_text(COALESCE(m.area_name,'') || ' ' ||
                      COALESCE(m.subarea_name,'') || ' ' || COALESCE(m.x,'') || ' ' ||
                      COALESCE(m.y,'') || ' ' || m.map_id), ?) > 0
                    OR EXISTS (SELECT 1 FROM resources r WHERE r.map_id=m.map_id
                               AND instr(casefold_text(r.name), ?) > 0)
                    OR EXISTS (SELECT 1 FROM monster_packs p WHERE p.map_id=m.map_id
                               AND instr(casefold_text(p.composition), ?) > 0))
                ORDER BY m.last_seen DESC LIMIT ?""",
                (area, area, area, needle, needle, needle, needle, max(1, min(int(limit), 500))))]
            by_id = {entry["map_id"]: entry for entry in maps}
            for entry in maps:
                entry["resources"], entry["packs"] = [], []
            if by_id:
                # A dashboard refresh may show hundreds of maps. Fetch all
                # resource and pack summaries in two queries, retaining the
                # original ten newest packs per map.
                ids = tuple(by_id)
                marks = ",".join("?" for _ in ids)
                for row in db.execute(f"""SELECT map_id, item_id, MAX(name) AS name, COUNT(*) AS nodes,
                        SUM(CASE WHEN last_available=1 THEN 1 ELSE 0 END) AS confirmed_nodes,
                        MAX(last_seen) AS last_seen FROM resources WHERE map_id IN ({marks})
                        GROUP BY map_id,item_id ORDER BY map_id,nodes DESC""", ids):
                    item = dict(row)
                    by_id[item.pop("map_id")]["resources"].append(item)
                for row in db.execute(f"""SELECT map_id,server_id,composition,total_level,last_seen FROM (
                        SELECT map_id,server_id,composition,total_level,last_seen,
                               ROW_NUMBER() OVER (PARTITION BY map_id ORDER BY last_seen DESC) AS rank
                        FROM monster_packs WHERE map_id IN ({marks}))
                        WHERE rank<=10 ORDER BY map_id,last_seen DESC""", ids):
                    item = dict(row)
                    target = by_id[item.pop("map_id")]["packs"]
                    item["composition"] = json.loads(item["composition"])
                    target.append(item)
            return maps

    def summary(self, map_id: int | None = None) -> dict[str, Any]:
        if not self.path.exists():
            return {"maps": 0, "resources": 0, "monster_packs": 0, "map": None}
        with sqlite3.connect(self.path, timeout=5) as db:
            self._schema(db)
            db.row_factory = sqlite3.Row
            counts = {name: int(db.execute(f"SELECT COUNT(*) FROM {name}").fetchone()[0])
                      for name in ("maps", "resources", "monster_packs")}
            selected = None
            if map_id is not None:
                row = db.execute("SELECT * FROM maps WHERE map_id=?", (int(map_id),)).fetchone()
                if row is not None:
                    selected = dict(row)
                    selected["resources"] = [dict(item) for item in db.execute(
                        "SELECT * FROM resources WHERE map_id=? ORDER BY item_id,element_id", (int(map_id),))]
                    selected["resource_states"] = [dict(item) for item in db.execute(
                        "SELECT * FROM resource_states WHERE map_id=? ORDER BY item_id,element_id,server_id", (int(map_id),))]
                    selected["monster_packs"] = [{**dict(item), "composition": json.loads(item["composition"])}
                        for item in db.execute("SELECT * FROM monster_packs WHERE map_id=? ORDER BY last_seen DESC LIMIT 100", (int(map_id),))]
            return {**counts, "map": selected}
