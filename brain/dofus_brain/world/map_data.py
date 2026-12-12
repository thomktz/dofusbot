"""AstraBot-compatible local Dofus map archive reader.

The archive is expected to contain ``map/map_<id>.json`` with 560 ordered
``cellsData`` entries. No terrain is guessed when the archive is absent.
"""
from __future__ import annotations

import json
import io
import math
import copy
import os
import re
import struct
import threading
import unicodedata
from collections import Counter, OrderedDict
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any

from ..game.grid import Grid
from ..textnorm import norm
from zipfile import BadZipFile, ZipFile

try:
    import UnityPy
except ImportError:  # pragma: no cover - optional on non-game machines
    UnityPy = None


class MapAssetProvider:
    def __init__(self, archive: str | Path | None = None):
        configured = archive or os.environ.get("DOFUS_MAPS_ARCHIVE")
        self.path = Path(configured) if configured else Path(__file__).resolve().parents[2] / "data" / "maps.zip"
        self._zip: ZipFile | None = None
        self._archive_lock = threading.Lock()
        self.bundle_dir = Path(os.environ.get(
            "DOFUS_MAP_BUNDLES",
            "/Applications/Ankama/Dofus-dofus3/DofusContent/Content/Map/Data",
        ))
        self._bundle_for_map: dict[int, Path] = {}
        self._bundle_index_complete = False
        self._unity_cache: OrderedDict[int, dict] = OrderedDict()
        self._unity_cache_limit = 32
        self._unity_lock = threading.RLock()
        self._sprite_mesh_cache: dict[int, tuple[float, float] | None] = {}
        self._sprite_retry_cache: dict[int, tuple[float, float] | None] = {}
        self._sprite_mesh_centers: dict[int, list[tuple[float, float]]] = {}
        self._active_animation_centers: dict[int, tuple[float, float] | None] = {}
        self._positions: dict[int, dict] | None = None
        self._positions_lock = threading.Lock()

    def position(self, map_id: int) -> dict | None:
        """Resolve a network map ID through the installed map-position asset."""
        if self._positions is None:
            with self._positions_lock:
                if self._positions is None:
                    positions: dict[int, dict] = {}
                    source = self.bundle_dir.parents[1] / "Data" / "data_assets_mapsinformationdataroot.asset.bundle"
                    if UnityPy is not None and source.is_file():
                        try:
                            UnityPy.config.FALLBACK_UNITY_VERSION = "2022.3.0f1"
                            env = UnityPy.load(str(source))
                            for obj in env.objects:
                                if obj.type.name != "MonoBehaviour" or obj.peek_name() != "MapsInformationDataRoot":
                                    continue
                                raw = obj.parse_as_dict(); refs = {x.get("rid"): x.get("data", {}) for x in raw.get("references", {}).get("RefIds", [])}
                                entries = raw.get("objectsById", {})
                                for ident, ref in zip(entries.get("m_keys", []), entries.get("m_values", []), strict=False):
                                    data = refs.get(ref.get("rid"), {}) if isinstance(ref, dict) else {}
                                    if "posX" in data and "posY" in data:
                                        positions[int(ident)] = {"x": int(data["posX"]), "y": int(data["posY"]), "sub_area_id": data.get("subAreaId"), "world_map": data.get("worldMap")}
                        except (OSError, ValueError, TypeError, AttributeError):
                            pass
                    # Publish only after parsing, so concurrent readers never
                    # see the empty or partially-filled cache.
                    self._positions = positions
        return self._positions.get(int(map_id))

    def positions_at(self, x: int, y: int) -> list[tuple[int, dict]]:
        """Return all maps at coordinates; callers must disambiguate world and area."""
        self.position(0)  # initialize the shared position index
        return [(map_id, dict(position)) for map_id, position in (self._positions or {}).items()
                if position.get("x") == int(x) and position.get("y") == int(y)]

    def _open(self) -> ZipFile | None:
        if self._zip is not None:
            return self._zip
        with self._archive_lock:
            if self._zip is not None:
                return self._zip
            if not self.path.is_file():
                return None
            try:
                self._zip = ZipFile(self.path)
            except (OSError, BadZipFile):
                # This optional cache may be truncated or unreadable. The
                # installed Unity map is still a valid source.
                return None
            return self._zip

    def load(self, map_id: int) -> dict | None:
        archive = self._open()
        if archive is not None:
            name = f"map/map_{int(map_id)}.json"
            try:
                raw = json.loads(archive.read(name).decode("utf-8"))
                cells = raw.get("mapData", raw).get("cellsData", []) if isinstance(raw, dict) else []
                if isinstance(cells, list) and len(cells) == 560:
                    return raw
            except (KeyError, OSError, ValueError, UnicodeDecodeError, BadZipFile):
                pass
        # The optional AstraBot archive is a cache, not an authority.  Maps
        # absent from a partial archive must still use the exact local Unity
        # asset rather than silently falling back to a fake generic grid.
        return self._load_unity_map(map_id)

    def _load_unity_map(self, map_id: int) -> dict | None:
        # Unity bundle readers and the map-to-bundle index are shared by the
        # atlas and live planner. Serialize loads, including cache eviction.
        with self._unity_lock:
            return self._load_unity_map_locked(map_id)

    def _load_unity_map_locked(self, map_id: int) -> dict | None:
        if UnityPy is None or not self.bundle_dir.is_dir():
            return None
        if map_id in self._unity_cache:
            self._unity_cache.move_to_end(map_id)
            return self._unity_cache[map_id]
        bundle = self._bundle_for_map.get(map_id)
        asset_name = f"map_{int(map_id)}.asset"

        def contains_map_id(path: Path, needle: bytes) -> bool:
            """Search a bundle without materialising it in memory.

            Map IDs can occur incidentally in unrelated serialized data, so
            this is only a cheap candidate filter; ``asset_name`` below is
            the authoritative check.
            """
            try:
                with path.open("rb") as handle:
                    tail = b""
                    while chunk := handle.read(64 * 1024):
                        if needle in tail + chunk:
                            return True
                        tail = (tail + chunk)[-3:]
            except OSError:
                return False
            return False

        env = None
        candidates = [bundle] if bundle is not None else list(self.bundle_dir.glob("mapdata_assets_world_*.bundle"))
        needle = struct.pack("<I", int(map_id))
        for candidate in candidates:
            if candidate is None:
                continue
            if bundle is None and not contains_map_id(candidate, needle):
                continue
            try:
                UnityPy.config.FALLBACK_UNITY_VERSION = "2022.3.0f1"
                possible_env = UnityPy.load(str(candidate))
                obj = possible_env.container[asset_name] if asset_name in possible_env.container else None
            except (OSError, ValueError, TypeError, AttributeError):
                continue
            if obj is None:
                continue
            bundle, env = candidate, possible_env
            self._bundle_for_map[map_id] = candidate
            break
        if env is None and bundle is None and not self._bundle_index_complete:
            # Bundle payloads can be compressed: the map ID is then absent
            # from the raw bytes even though Unity's container contains it.
            # Index actual container names once, preferring bundles already
            # encountered for nearby maps, without keeping Unity environments
            # alive in memory.
            known = list(dict.fromkeys(self._bundle_for_map.values()))
            all_candidates = list(dict.fromkeys(known + list(self.bundle_dir.glob("mapdata_assets_world_*.bundle"))))
            complete = True
            for candidate in all_candidates:
                try:
                    UnityPy.config.FALLBACK_UNITY_VERSION = "2022.3.0f1"
                    possible_env = UnityPy.load(str(candidate))
                    names = possible_env.container
                    for name in names:
                        match = re.fullmatch(r"map_(\d+)\.asset", name)
                        if match:
                            self._bundle_for_map[int(match.group(1))] = candidate
                    if asset_name in names:
                        bundle, env, obj = candidate, possible_env, names[asset_name]
                        complete = False
                        break
                    del names, possible_env
                except (OSError, ValueError, TypeError, AttributeError):
                    continue
            self._bundle_index_complete = complete
        if bundle is None or env is None:
            return None
        try:
            data = obj.read()
            cells = []
            for cell in getattr(data, "cellsData", []):
                entry = {
                    "cellNumber": int(getattr(cell, "cellNumber", len(cells))),
                    "mov": int(getattr(cell, "mov", 0)), "los": int(getattr(cell, "los", 0)),
                    "altitude": int(getattr(cell, "altitude", getattr(cell, "floor", 0))),
                    "red": int(getattr(cell, "red", 0)), "blue": int(getattr(cell, "blue", 0)),
                }
                linked_zone = getattr(cell, "linkedZone", None)
                if linked_zone is not None:
                    entry["linkedZone"] = int(linked_zone)
                move_zone = getattr(cell, "moveZone", None)
                if move_zone is not None and (hasattr(cell, "altitude") or hasattr(cell, "floor")):
                    entry["moveZone"] = int(move_zone)
                farm_cell = getattr(cell, "farmCell", None)
                if farm_cell is not None:
                    entry["farmCell"] = int(farm_cell)
                cells.append(entry)
            if len(cells) != 560:
                return None
            raw = {"mapData": {"cellsData": cells}, "_source_bundle": str(bundle)}
            # AstraBot joins an InteractiveElement's protocol id to this map
            # reference table for the authoritative cell/gfx.  It is stored
            # alongside the map rather than guessed from screen pixels.
            typed = data.object_reader.parse_as_dict()
            ref_entries = typed.get("references", {}).get("RefIds", [])
            refs = {entry.get("rid"): entry.get("data", {}) for entry in ref_entries}

            # Dofus 3's current map assets no longer duplicate ``cellId`` on
            # an InteractiveElement itself.  The cell belongs to the
            # containing map-element layer instead: its ``mapElements`` list
            # references the interactive object and the layer owns ``cellId``.
            # Joining those two asset records is still fully local and avoids
            # any screen-coordinate guesswork (important for quest objects
            # such as the six Incarnam Dofus statues).
            element_cells: dict[int, int] = {}

            def collect_element_cells(value: Any) -> None:
                if isinstance(value, dict):
                    cell = value.get("cellId")
                    elements = value.get("mapElements")
                    if isinstance(cell, int) and 0 <= cell < 560 and isinstance(elements, list):
                        for element in elements:
                            if isinstance(element, dict) and isinstance(element.get("rid"), int):
                                element_cells[int(element["rid"])] = int(cell)
                    for child in value.values():
                        collect_element_cells(child)
                elif isinstance(value, list):
                    for child in value:
                        collect_element_cells(child)

            for layer in ("backgroundMapElements", "middlegroundMapElements", "foregroundMapElements"):
                collect_element_cells(typed.get(layer, []))
            sprite_sizes: dict[int, tuple[float, float]] = {}
            for material_name in ("backgroundMaterialData", "middlegroundMaterialData", "foregroundMaterialData"):
                atlas = (typed.get(material_name) or {}).get("atlas1x") or {}
                indexed = atlas.get("idsToRects") or {}
                for gfx_id, rect in zip(indexed.get("m_keys") or (), indexed.get("m_values") or (), strict=False):
                    if isinstance(rect, dict) and isinstance(atlas.get("width"), (int, float)) and isinstance(atlas.get("height"), (int, float)):
                        sprite_sizes[int(gfx_id)] = (float(rect.get("width", 0)) * float(atlas["width"]),
                                                     float(rect.get("height", 0)) * float(atlas["height"]))
            # Keep the real Unity anchor for every cell-bound object.  The
            # anchor is where its sprite lives in the map, whereas a cell
            # centre is only the logical walk tile beneath it.
            raw["_element_positions"] = [
                {"rid": int(entry["rid"]), "cell": int(element_cells[entry["rid"]]),
                 "x": float(ref["position"]["x"]), "y": float(ref["position"]["y"])}
                for entry in ref_entries
                for ref in [entry.get("data", {})]
                if isinstance(entry.get("rid"), int) and entry.get("rid") in element_cells
                and isinstance(ref, dict) and isinstance(ref.get("position"), dict)
                and isinstance(ref["position"].get("x"), (int, float))
                and isinstance(ref["position"].get("y"), (int, float))
            ]
            raw["interactives"] = {
                int(ref.get("<interactiveId>k__BackingField")): {
                    "cell": ref.get("cellId", element_cells.get(int(entry.get("rid")))) ,
                    "gfx_id": ref.get("gfxId"),
                    "position": dict(ref.get("position") or {}),
                    "scale": dict(ref.get("scale") or {}),
                    "rotation": ref.get("rotation", 0),
                    "sprite_size": sprite_sizes.get(int(ref.get("gfxId", -1))),
                }
                for entry in ref_entries
                for ref in [entry.get("data", {})]
                if isinstance(ref, dict) and ref.get("<interactiveId>k__BackingField") is not None
            }
            self._unity_cache[map_id] = raw
            self._unity_cache.move_to_end(map_id)
            while len(self._unity_cache) > self._unity_cache_limit:
                self._unity_cache.popitem(last=False)
            return raw
        except (OSError, ValueError, TypeError, AttributeError):
            return None

    def terrain(self, map_id: int) -> dict | None:
        raw = self.load(map_id)
        if raw is None:
            return None
        cells = raw.get("mapData", raw).get("cellsData", [])
        if not isinstance(cells, list):
            return None
        blocked: list[int] = []
        red: list[int] = []
        blue: list[int] = []
        los_blocked: list[int] = []
        seen: set[int] = set()
        floors: dict[int, int] = {}
        zones: dict[int, int] = {}
        farm_cells: list[int] = []
        farm_flags = 0
        for index, cell in enumerate(cells):
            if not isinstance(cell, dict):
                return None
            # The asset's cellNumber is the Dofus protocol id.  Do not use
            # the array position: Unity/JSON map assets are allowed to store
            # cells in a different order (and AstraBot keys them by this
            # explicit number).
            cell_id = int(cell.get("cellNumber", index))
            if not 0 <= cell_id < 560 or cell_id in seen:
                return None
            seen.add(cell_id)
            floor = cell.get("altitude", cell.get("floor"))
            zone = cell.get("moveZone")
            if isinstance(floor, int) and isinstance(zone, int):
                floors[cell_id], zones[cell_id] = floor, zone
            if isinstance(cell.get("farmCell"), (int, bool)):
                farm_flags += 1
                if cell["farmCell"]:
                    farm_cells.append(cell_id)
            if int(cell.get("mov", 0)) == 0:
                blocked.append(cell_id)
            if int(cell.get("los", 0)) == 0:
                los_blocked.append(cell_id)
            if int(cell.get("red", 0)):
                red.append(cell_id)
            if int(cell.get("blue", 0)):
                blue.append(cell_id)
        if len(seen) != 560:
            return None
        blocked_set = set(blocked)
        terrain = {"map_id": int(map_id), "walkable": 560 - len(blocked),
                "walkable_cells": [i for i in range(560) if i not in blocked_set],
                "blocked": blocked, "holes": [], "los_blocked": los_blocked,
                "red": red, "blue": blue, "source": "map-asset",
                "source_path": str(raw.get("_source_bundle", self.path))}
        if len(floors) == 560:
            terrain["movement_floors"] = [floors[i] for i in range(560)]
            terrain["movement_zones"] = [zones[i] for i in range(560)]
        if farm_flags == 560:
            terrain["farm_cells"] = farm_cells
        return terrain

    def interactive_ref(self, map_id: int, element_id: int) -> dict | None:
        raw = self.load(map_id)
        if raw is None:
            return None
        item = raw.get("interactives", {}).get(int(element_id))
        return dict(item) if isinstance(item, dict) else None

    def linked_zone(self, map_id: int, cell_id: int) -> int | None:
        """Astra's role-play graph zone from the player's actual map cell."""
        raw = self.load(map_id)
        if not raw:
            return None
        cells = raw.get("mapData", raw).get("cellsData", [])
        for index, cell in enumerate(cells):
            if isinstance(cell, dict) and int(cell.get("cellNumber", index)) == int(cell_id):
                value = cell.get("linkedZone")
                return (int(value) & 0xF0) >> 4 if isinstance(value, int) and not isinstance(value, bool) else None
        return None

    @staticmethod
    def _solve3(matrix: list[list[float]], values: list[float]) -> list[float] | None:
        """Small dependency-free Gaussian solve for the 3-term affine fit."""
        rows = [list(matrix[index]) + [values[index]] for index in range(3)]
        for pivot in range(3):
            best = max(range(pivot, 3), key=lambda row: abs(rows[row][pivot]))
            if abs(rows[best][pivot]) < 1e-9:
                return None
            rows[pivot], rows[best] = rows[best], rows[pivot]
            scale = rows[pivot][pivot]
            rows[pivot] = [value / scale for value in rows[pivot]]
            for row in range(3):
                if row == pivot:
                    continue
                factor = rows[row][pivot]
                rows[row] = [value - factor * base for value, base in zip(rows[row], rows[pivot])]
        return [rows[index][3] for index in range(3)]

    def interactive_screen_anchor(self, map_id: int, element_id: int, grid: Grid) -> tuple[float, float] | None:
        """Project a map asset's true object anchor into calibrated window points.

        Unity positions live in map space, not macOS window coordinates.  The
        asset's cell-bound elements give enough local correspondences to fit
        an affine map-space → Dofus-grid transform per map.  This is used for
        floating quest objects, whose visual hit target can differ materially
        from the logical cell centre.
        """
        raw = self.load(map_id)
        ref = self.interactive_ref(map_id, element_id)
        if raw is None or not ref:
            return None
        position = ref.get("position") or {}
        if not isinstance(position.get("x"), (int, float)) or not isinstance(position.get("y"), (int, float)):
            return None
        samples = raw.get("_element_positions") or []
        if len(samples) < 3:
            return None
        normal = [[0.0] * 3 for _ in range(3)]
        bx, by = [0.0] * 3, [0.0] * 3
        for sample in samples:
            x, y, one = float(sample["x"]), float(sample["y"]), 1.0
            target_x, target_y = grid.center(int(sample["cell"]))
            vector = (x, y, one)
            for row in range(3):
                bx[row] += vector[row] * target_x
                by[row] += vector[row] * target_y
                for col in range(3):
                    normal[row][col] += vector[row] * vector[col]
        fit_x, fit_y = self._solve3(normal, bx), self._solve3(normal, by)
        if fit_x is None or fit_y is None:
            return None
        vector = (float(position["x"]), float(position["y"]), 1.0)
        return (sum(value * coefficient for value, coefficient in zip(vector, fit_x)),
                sum(value * coefficient for value, coefficient in zip(vector, fit_y)))

    def _sprite_assets(self, gfx_id: int):
        if UnityPy is None:
            return
        directory = self.bundle_dir.parent / "Textures" / "1x"
        # Current installations group textures by hundreds. Older ones
        # group them more coarsely, and their filenames can coexist.
        buckets = dict.fromkeys(gfx_id // size * size for size in (100, 1000, 10000))
        UnityPy.config.FALLBACK_UNITY_VERSION = "2022.3.0f1"
        for bucket in buckets:
            path = directory / f"mapgfx_1x_{bucket}_assets_all.bundle"
            if not path.is_file():
                continue
            try:
                env = UnityPy.load(str(path))
                for obj in env.objects:
                    if obj.type.name == "Sprite" and obj.peek_name() == str(gfx_id):
                        yield obj
            except (OSError, ValueError, TypeError, AttributeError, struct.error):
                continue

    def _sprite_mesh_point(self, gfx_id: int) -> tuple[float, float] | None:
        """Return a point inside the installed sprite mesh, relative to its pivot."""
        if gfx_id in self._sprite_mesh_cache:
            return self._sprite_mesh_cache[gfx_id]
        point = None
        triangles = []
        try:
            for obj in self._sprite_assets(gfx_id):
                render = obj.parse_as_dict().get("m_RD") or {}
                vertex_data = render.get("m_VertexData") or {}
                channels = vertex_data.get("m_Channels") or []
                channel = channels[0] if channels else {}
                if (channel.get("stream") != 0 or channel.get("offset") != 0
                        or channel.get("format") != 0 or channel.get("dimension") != 3):
                    break
                count = int(vertex_data.get("m_VertexCount") or 0)
                data = bytes(vertex_data.get("m_DataSize") or b"")
                index_data = bytes(render.get("m_IndexBuffer") or b"")
                if count < 3 or len(data) < count * 12 or len(index_data) < 6 or len(index_data) % 6:
                    break
                vertices = [struct.unpack_from("<fff", data, index * 12)[:2] for index in range(count)]
                indices = struct.unpack("<" + "H" * (len(index_data) // 2), index_data)
                for index in range(0, len(indices), 3):
                    ids = indices[index:index + 3]
                    if any(value >= count for value in ids):
                        triangles = []
                        break
                    a, b, c = (vertices[value] for value in ids)
                    def cross(u: tuple[float, float], v: tuple[float, float], p: tuple[float, float]) -> float:
                        return (v[0] - u[0]) * (p[1] - u[1]) - (v[1] - u[1]) * (p[0] - u[0])
                    area = abs(cross(a, b, c))
                    if area < 1e-6:
                        continue
                    signs = [cross(a, b, (0, 0)), cross(b, c, (0, 0)), cross(c, a, (0, 0))]
                    if all(value >= 0 for value in signs) or all(value <= 0 for value in signs):
                        point = (0.0, 0.0)
                    triangles.append((area, ((a[0] + b[0] + c[0]) / 3, (a[1] + b[1] + c[1]) / 3)))
                if point is None and triangles:
                    point = max(triangles, key=lambda item: item[0])[1]
                break
        except (OSError, ValueError, TypeError, AttributeError, struct.error):
            point = None
        self._sprite_mesh_cache[gfx_id] = point
        # A visible sprite can overlap another mesh at its pivot. Use a
        # distinct point inside the same asset after an unconfirmed click.
        candidates = [(area, candidate) for area, candidate in triangles
                      if point is not None and math.dist(candidate, point) >= 12 and area >= 36]
        self._sprite_retry_cache[gfx_id] = max(candidates, default=(0, None))[1]
        self._sprite_mesh_centers[gfx_id] = [
            center for _, center in sorted(triangles, reverse=True)
        ]
        return point

    @staticmethod
    def _project_map_position(grid: Grid, x: float, y: float) -> tuple[float, float]:
        # oe.dff in the Unity 6000.3.16 client maps cell 0 to
        # (-580.5, 483.75), with 86 x 43 world units per grid tile.
        origin_x, origin_y = -580.5, 483.75
        return (grid.ox + (x - origin_x) * grid.cw / 86.0,
                grid.oy + (origin_y - y) * grid.ch / 43.0)

    def interactive_pivot_target(self, map_id: int, element_id: int, grid: Grid) -> tuple[float, float] | None:
        """Project the installed sprite pivot even when its mesh is unavailable."""
        ref = self.interactive_ref(map_id, element_id) or {}
        position = ref.get("position") or {}
        x, y = position.get("x"), position.get("y")
        if not isinstance(x, (int, float)) or not isinstance(y, (int, float)):
            return None
        return self._project_map_position(grid, x, y)

    def animated_resource_target(self, map_id: int, element_id: int, grid: Grid) -> tuple[float, float] | None:
        """Project the living resource animation bounds for a verified hover."""
        ref = self.interactive_ref(map_id, element_id) or {}
        gfx_id = ref.get("gfx_id")
        position = ref.get("position") or {}
        if type(gfx_id) is not int or not all(isinstance(position.get(k), (int, float)) for k in ("x", "y")):
            return None
        if gfx_id not in self._active_animation_centers:
            point = None
            bundle = self.bundle_dir.parents[1] / "Characters" / "Bones" / f"bones_assets_bone_{gfx_id}.bundle"
            if UnityPy is not None and bundle.is_file():
                try:
                    UnityPy.config.FALLBACK_UNITY_VERSION = "2022.3.0f1"
                    env = UnityPy.load(str(bundle))
                    for obj in env.objects:
                        if obj.type.name != "MonoBehaviour" or obj.peek_name() != str(gfx_id):
                            continue
                        bounds = next((animation["bounds"] for animation in obj.parse_as_dict().get("animations", ())
                                       if animation.get("name") == "AnimState0_0" and "bounds" in animation), None)
                        if bounds and bounds["width"] > 0 and bounds["height"] > 0:
                            point = (bounds["x"] + bounds["width"] / 2, bounds["y"] + bounds["height"] / 2)
                        break
                except (OSError, ValueError, TypeError, KeyError, AttributeError):
                    pass
            self._active_animation_centers[gfx_id] = point
        if (point := self._active_animation_centers[gfx_id]) is None:
            return None
        scale = ref.get("scale") or {}
        dx, dy = point[0] * float(scale.get("x", 1.0)), point[1] * float(scale.get("y", 1.0))
        angle = math.radians(float(ref.get("rotation") or 0))
        sin, cos = math.sin(angle), math.cos(angle)
        return self._project_map_position(grid, position["x"] + dx * cos - dy * sin,
                                          position["y"] + dx * sin + dy * cos)

    def interactive_mesh_target(self, map_id: int, element_id: int, grid: Grid, *,
                                alternate: bool = False, contains=None) -> tuple[float, float] | None:
        """Project a sprite-mesh point using the client's cell-to-world origin."""
        ref = self.interactive_ref(map_id, element_id)
        if not ref or not isinstance(ref.get("gfx_id"), int):
            return None
        position = ref.get("position") or {}
        if not isinstance(position.get("x"), (int, float)) or not isinstance(position.get("y"), (int, float)):
            return None
        mesh = self._sprite_mesh_point(int(ref["gfx_id"]))
        if alternate:
            mesh = self._sprite_retry_cache.get(int(ref["gfx_id"])) or mesh
        if mesh is None:
            return None
        scale = ref.get("scale") or {}
        sx, sy = float(scale.get("x", 1.0)), float(scale.get("y", 1.0))
        angle = math.radians(float(ref.get("rotation") or 0))
        sin, cos = math.sin(angle), math.cos(angle)
        world_x, world_y = float(position["x"]), float(position["y"])
        centers = (mesh,) if contains is None else (mesh, *self._sprite_mesh_centers.get(ref["gfx_id"], ()))
        for mx, my in centers:
            dx, dy = mx * sx, my * sy
            x, y = self._project_map_position(grid, world_x + dx * cos - dy * sin,
                                               world_y + dx * sin + dy * cos)
            if contains is None or contains(x, y):
                return x, y
        return None

    def interactive_visual_center(self, map_id: int, element_id: int, grid: Grid) -> tuple[float, float] | None:
        """Return a point within a cell-bound sprite in calibrated window points.

        Map assets anchor role-play sprites at their ground cell's lower
        centre.  Their atlas dimensions and per-instance scale identify the
        a visual estimate above that cell. The fraction is measured from the
        ground anchor and is not a verified client hitbox.
        """
        ref = self.interactive_ref(map_id, element_id)
        if not ref or ref.get("cell") is None:
            return None
        size = ref.get("sprite_size") or ()
        scale = ref.get("scale") or {}
        if len(size) != 2 or not isinstance(size[1], (int, float)):
            return None
        center_x, ground_y = grid.center(int(ref["cell"]))
        height = float(size[1]) * abs(float(scale.get("y", 1.0)))
        # Atlas pixels use the same baseline as the default 68×34 Dofus
        # diamonds; rescale to this calibrated content window.
        height *= grid.ch / 34.0
        return center_x, ground_y - height / 2.0


class GameDataProvider:
    """Small local-data joiner, matching AstraBot's DataReader + I18N flow."""

    def __init__(self, data_dir: str | Path | None = None, i18n_path: str | Path | None = None):
        content = Path("/Applications/Ankama/Dofus-dofus3/DofusContent/Content")
        self.data_dir = Path(data_dir) if data_dir else content / "Data"
        self.i18n_path = Path(i18n_path) if i18n_path else content / "I18n" / "fr.bin"
        self._tables: dict[str, dict[int, dict]] = {}
        self._item_effect_bounds: dict[int, dict[int, int]] = {}
        self._i18n: dict[int, str] | None = None
        self._data_lock = threading.RLock()
        self._region_cache: dict[str, dict[str, Any]] = {}
        self._quest_relationships: tuple[dict, dict] | None = None

    def _table(self, stem: str) -> dict[int, dict]:
        with self._data_lock:
            return self._load_table(stem)

    def _load_table(self, stem: str) -> dict[int, dict]:
        if stem in self._tables:
            return self._tables[stem]
        out: dict[int, dict] = {}
        path = self.data_dir / f"data_assets_{stem}dataroot.asset.bundle"
        if UnityPy is None or not path.is_file():
            self._tables[stem] = out
            return out
        try:
            UnityPy.config.FALLBACK_UNITY_VERSION = "2022.3.0f1"
            obj = next(o for o in UnityPy.load(str(path)).objects if o.type.name == "MonoBehaviour")
            raw = obj.parse_as_dict()
            refs = {entry.get("rid"): entry.get("data", {}) for entry in raw.get("references", {}).get("RefIds", [])}
            entries = raw.get("objectsById", {})
            for ident, ref in zip(entries.get("m_keys", []), entries.get("m_values", []), strict=False):
                data = refs.get(ref.get("rid"), {}) if isinstance(ref, dict) else {}
                if isinstance(data, dict):
                    out[int(ident)] = data
                    if stem == "items" and data.get("possibleEffects"):
                        bounds = {}
                        for effect in data["possibleEffects"]:
                            if not isinstance(effect, dict):
                                continue
                            values = refs.get(effect.get("rid"), {})
                            if type(action := values.get("actionId")) is int:
                                bounds[action] = max(bounds.get(action, 0), *(
                                    values.get(field) or 0 for field in ("diceNum", "diceSide", "value")))
                        self._item_effect_bounds[int(ident)] = bounds
        except (OSError, ValueError, TypeError, AttributeError, StopIteration):
            pass
        self._tables[stem] = out
        return out

    def item_effect_actions(self, item_id: int) -> tuple[int, ...]:
        return tuple(self.item_effect_bounds(item_id))

    def item_effect_bounds(self, item_id: int) -> dict[int, int]:
        self._table("items")
        return self._item_effect_bounds.get(item_id, {})

    def _texts(self) -> dict[int, str]:
        with self._data_lock:
            return self._load_texts()

    def _load_texts(self) -> dict[int, str]:
        if self._i18n is not None:
            return self._i18n
        out: dict[int, str] = {}
        try:
            raw = self.i18n_path.read_bytes()
            offset = 0
            language_size = raw[offset]; offset += 1 + language_size
            count = struct.unpack_from("<I", raw, offset)[0]; offset += 4
            entries: list[tuple[int, int]] = []
            for _ in range(count):
                ident, cursor = struct.unpack_from("<II", raw, offset); offset += 8
                entries.append((ident, cursor))
            ui_count = struct.unpack_from("<I", raw, offset)[0]; offset += 4
            for _ in range(ui_count):
                ident = struct.unpack_from("<Q", raw, offset)[0]; offset += 8
                cursor = struct.unpack_from("<I", raw, offset)[0]; offset += 4
                entries.append((ident, cursor))
            for ident, cursor in entries:
                size = shift = value = 0
                while cursor + size < len(raw):
                    byte = raw[cursor + size]; value |= (byte & 0x7F) << shift; size += 1; shift += 7
                    if byte < 0x80:
                        start = cursor + size
                        out[int(ident)] = raw[start:start + value].decode("utf-8", "replace")
                        break
        except (OSError, IndexError, struct.error, UnicodeDecodeError):
            pass
        self._i18n = out
        return out

    def npc_name(self, npc_id: int) -> str | None:
        npc = self._table("npcs").get(int(npc_id), {})
        name_id = npc.get("nameId")
        return self._texts().get(int(name_id)) if name_id is not None else None

    def npc_has_talk_menu(self, npc_id: int) -> bool:
        actions = set(self._table("npcs").get(int(npc_id), {}).get("actions") or ())
        return 3 in actions and len(actions) > 1

    def npc_menu_actions(self, npc_id: int) -> list[dict]:
        npc = self._table("npcs").get(int(npc_id), {})
        definitions, texts = self._table("npcactions"), self._texts()
        return [{"id": action, "name": texts.get((definitions.get(action) or {}).get("nameId"))}
                for action in npc.get("actions") or ()]

    def npc_name_in_objective(self, description: str) -> str | None:
        def phrase(value: str) -> str:
            return " " + re.sub(r"[^\w]+", " ", norm(value)).strip() + " "

        text = phrase(description)
        matches = {name for npc_id in self._table("npcs")
                   if (name := self.npc_name(npc_id)) and len(norm(name).split()) >= 2
                   and phrase(name) in text}
        longest = max((len(name) for name in matches), default=0)
        candidates = [name for name in matches if len(name) == longest]
        return candidates[0] if len(candidates) == 1 else None

    def monster_name(self, monster_id: int) -> str | None:
        monster = self._table("monsters").get(int(monster_id), {})
        name_id = monster.get("nameId")
        return self._texts().get(int(name_id)) if name_id is not None else None

    def monster_icon_id(self, monster_id: int) -> int | None:
        gfx_id = self._table("monsters").get(int(monster_id), {}).get("gfxId")
        return gfx_id if type(gfx_id) is int and gfx_id > 0 else None

    def monster_ids_matching(self, requested: str) -> set[int]:
        """Find installed monster definitions by a requested family name."""
        from .offline_planning import _contains_named_target
        wanted = norm(requested)
        if not wanted:
            return set()
        variants = {wanted, wanted[:-1]} if len(wanted) > 3 and wanted.endswith("s") else {wanted}
        return {int(monster_id) for monster_id in self._table("monsters")
                if (name := self.monster_name(int(monster_id)))
                and any(_contains_named_target(name, variant) for variant in variants)}

    def monster_habitats(self, requested: str) -> dict[str, Any]:
        """Return asset-defined subareas, not claims about current spawns."""
        ids = self.monster_ids_matching(requested)
        habitats = []
        for raw_id, subarea in self._table("subareas").items():
            matched = ids.intersection(int(value) for value in subarea.get("monsters") or ())
            maps = sorted({int(value) for value in subarea.get("mapIds") or () if int(value) > 0})
            if not matched or not maps:
                continue
            labels = self.subarea_info(int(raw_id))
            if labels.get("subarea_name"):
                habitats.append({"subarea_id": int(raw_id), **labels, "map_ids": maps,
                                 "monster_ids": sorted(matched)})
        return {"query": requested, "monster_ids": sorted(ids), "habitats": habitats,
                "source": "installed game subarea data; live spawns are not guaranteed"}

    def dungeon_room_maps(self) -> frozenset[int]:
        return frozenset(int(map_id) for dungeon in self._table("dungeons").values()
                         for map_id in dungeon.get("mapIds") or ())

    def dungeon_for_boss(self, map_id: int, monster_id: int) -> dict | None:
        matches = [dungeon for dungeon in self._table("dungeons").values()
                   if map_id in (dungeon.get("mapIds") or ()) and monster_id in (dungeon.get("bosses") or ())]
        if len(matches) != 1:
            return None
        return self._dungeon_info(matches[0])

    def dungeon_named(self, name: str) -> dict | None:
        texts = self._texts()
        key = norm(name)
        matches = [dungeon for dungeon in self._table("dungeons").values()
                   if norm(texts.get(dungeon.get("nameId"), "")) == key]
        return self._dungeon_info(matches[0]) if len(matches) == 1 else None

    def _dungeon_info(self, dungeon: dict) -> dict:
        return {"id": dungeon["id"], "name": self._texts().get(dungeon["nameId"]),
                "entrance": dungeon["entranceMapId"], "exit": dungeon["exitMapId"],
                "rooms": dungeon["mapIds"], "keys": dungeon.get("requiredObjects") or [],
                "min_level": dungeon.get("minLevel") or 0}

    def challenge_info(self, challenge_id: int) -> dict[str, Any]:
        raw = self._table("challenges").get(int(challenge_id), {})
        texts = self._texts()
        return {"id": int(challenge_id), "name": texts.get(int(raw.get("nameId", -1))),
                "description": texts.get(int(raw.get("descriptionId", -1))),
                "icon_id": raw.get("iconId"), "completion_criterion": raw.get("completionCriterion"),
                "activation_criterion": raw.get("activationCriterion")}

    def job_name(self, job_id: int) -> str | None:
        job = self._table("jobs").get(int(job_id), {})
        name_id = job.get("nameId")
        return self._texts().get(int(name_id)) if name_id is not None else None

    def monster_drop_sources(self, item_id: int) -> list[int]:
        """Potential asset-defined sources; drop criteria are not evaluated."""
        wanted = int(item_id)
        return sorted(int(monster_id) for monster_id, monster in self._table("monsters").items()
                      if any(isinstance(drop, dict) and drop.get("objectId") == wanted
                             for key in ("drops", "globalDrops")
                             for drop in (monster.get(key) or ())))

    def monster_drop_conditions(self, item_id: int) -> list[str]:
        """Expose raw asset criteria without claiming to evaluate them."""
        wanted = int(item_id)
        conditions = {str(drop.get("criterions") or drop.get("receiverCriterion") or "").strip()
                      for monster in self._table("monsters").values()
                      for key in ("drops", "globalDrops") for drop in (monster.get(key) or ())
                      if isinstance(drop, dict) and drop.get("objectId") == wanted}
        return sorted(condition for condition in conditions if condition)

    def quest_objective_drop(self, objective_id: int) -> dict | None:
        """Find a unique drop bound by assets to an objective and bag quantity."""
        with self._data_lock:
            index = getattr(self, "_quest_objective_drops", None)
            if index is None:
                index = {}
                for monster_id, monster in self._table("monsters").items():
                    for drop in (*(monster.get("drops") or ()), *(monster.get("globalDrops") or ())):
                        if not isinstance(drop, dict):
                            continue
                        gid = drop.get("objectId")
                        criterion = re.sub(r"\s+", "", str(drop.get("criterions") or drop.get("receiverCriterion") or ""))
                        if type(gid) is not int or "Qo=" not in criterion or f"PO<{gid}," not in criterion:
                            continue
                        objectives, limits, maps = set(), set(), set()
                        for clause in criterion.split("&"):
                            clause = clause.removeprefix("(").removesuffix(")")
                            if match := re.fullmatch(r"Qo=(\d+)", clause):
                                objectives.add(int(match[1]))
                            elif match := re.fullmatch(rf"PO<{gid},(\d+)", clause):
                                limits.add(int(match[1]))
                            elif re.fullmatch(r"Pm=\d+(?:\|Pm=\d+)*", clause):
                                eligible = {int(value) for value in re.findall(r"Pm=(\d+)", clause)}
                                maps = eligible if not maps else maps & eligible
                                if not maps:
                                    break
                            else:
                                break
                        else:
                            if len(objectives) == len(limits) == 1 and maps and (quantity := next(iter(limits))) > 0:
                                bindings = index.setdefault(next(iter(objectives)), {})
                                bindings.setdefault((gid, quantity, frozenset(maps)), set()).add(int(monster_id))
                self._quest_objective_drops = index
            matches = index.get(int(objective_id)) or {}
            if len(matches) != 1:
                return None
            (gid, quantity, maps), monsters = next(iter(matches.items()))
            return {"item_id": gid, "quantity": quantity, "map_ids": sorted(maps), "monster_ids": sorted(monsters)}

    def monster_resistances(self, monster_id: int, grade: int | None) -> dict[str, float]:
        """Grade-specific base resistances from the installed game assets."""
        if grade is None:
            return {}
        monster = self._table("monsters").get(int(monster_id), {})
        item = next((row for row in monster.get("grades", ())
                     if isinstance(row, dict) and row.get("grade") == int(grade)), None)
        if item is None:
            return {}
        bonus = item.get("bonusCharacteristics") or {}
        result: dict[str, float] = {}
        for element in ("earth", "fire", "water", "air", "neutral"):
            for suffix, output in (("", "resistance"), ("Flat", "resistance_flat")):
                key = "reduction" + element.title() + suffix
                if isinstance(item.get(key), (int, float)):
                    result[f"{element}_{output}"] = float(item[key]) + float(bonus.get(key) or 0)
        return result

    def subarea_info(self, subarea_id: int) -> dict:
        """Resolve the map's human region names from Dofus local data."""
        subarea = self._table("subareas").get(int(subarea_id), {})
        area = self._table("areas").get(int(subarea.get("areaId", -1)), {})
        return {
            "subarea_name": self._texts().get(int(subarea["nameId"])) if subarea.get("nameId") is not None else None,
            "area_name": self._texts().get(int(area["nameId"])) if area.get("nameId") is not None else None,
        }

    def rank_zone_bonuses(self, modifiers: dict[int | str, int], min_level: int, max_level: int,
                          include_dungeons: bool = False) -> list[dict]:
        """Join a server bonus snapshot to the installed subareas."""
        subareas = self._table("subareas")
        zones = []
        for raw_id, percent in modifiers.items():
            ident = int(raw_id)
            data = subareas.get(ident, {})
            level = data.get("level")
            dungeon = (data.get("dungeonId") or 0) > 0
            if level is None or not min_level <= level <= max_level or (dungeon and not include_dungeons):
                continue
            labels = self.subarea_info(ident)
            if labels["subarea_name"]:
                zones.append({"subarea_id": ident, "level": level, "bonus_percent": percent,
                              "dungeon": dungeon, **labels})
        return sorted(zones, key=lambda zone: (-zone["bonus_percent"], norm(zone["subarea_name"]), zone["subarea_id"]))

    def region_scope(self, label: str) -> dict[str, Any]:
        """Resolve once per normalized name and return a private result."""
        key = norm(str(label or ""))
        with self._data_lock:
            if key not in self._region_cache:
                self._region_cache[key] = self._resolve_region_scope(label)
            result = copy.deepcopy(self._region_cache[key])
        if key:
            result["label"] = label
            if not result.get("found"):
                result["reason"] = f"no local maps matched region {label!r}"
        return result

    def _resolve_region_scope(self, label: str) -> dict[str, Any]:
        """Resolve a human region/subarea name into static local game maps.

        This is the same data boundary Astra uses for regional farming.  It
        is not inferred from screenshots, coordinates, or a web guide.
        """
        wanted = norm(str(label or ""))
        if not wanted:
            return {"found": False, "reason": "region is required", "map_ids": []}
        areas = self._table("areas")
        subareas = self._table("subareas")
        area_labels = {int(area_id): self._texts().get(int(area.get("nameId", -1))) or ""
                       for area_id, area in areas.items()}
        subarea_labels = {int(subarea_id): self._texts().get(int(subarea.get("nameId", -1))) or ""
                          for subarea_id, subarea in subareas.items()}
        # Prefer exact accent-insensitive local names.  Permit an expanded
        # spelling only if it identifies a single local region; never guess.
        matching_areas = [ident for ident, name in area_labels.items() if norm(name) == wanted]
        matching_subareas = [ident for ident, name in subarea_labels.items() if norm(name) == wanted]
        if not matching_areas and not matching_subareas:
            candidates = [("area", ident) for ident, name in area_labels.items()
                          if norm(name) and (f" {wanted} " in f" {norm(name)} " or wanted.startswith(norm(name) + " "))]
            candidates += [("subarea", ident) for ident, name in subarea_labels.items()
                           if norm(name) and (f" {wanted} " in f" {norm(name)} " or wanted.startswith(norm(name) + " "))]
            if len(candidates) == 1:
                kind, ident = candidates[0]
                if kind == "area":
                    matching_areas = [ident]
                else:
                    matching_subareas = [ident]
        canonical_labels = [area_labels[ident] for ident in matching_areas if area_labels.get(ident)]
        canonical_labels += [subarea_labels[ident] for ident in matching_subareas if subarea_labels.get(ident)]
        for area_id in matching_areas:
            matching_subareas.extend(int(value) for value in (areas.get(area_id, {}).get("subareaIds") or ()))
        matching_subareas = sorted(set(matching_subareas))
        map_ids: set[int] = set()
        monster_ids: set[int] = set()
        harvestable_ids: set[int] = set()
        for subarea_id in matching_subareas:
            subarea = subareas.get(subarea_id, {})
            map_ids.update(int(value) for value in (subarea.get("mapIds") or ()) if int(value) > 0)
            monster_ids.update(int(value) for value in (subarea.get("monsters") or ()) if int(value) > 0)
            harvestable_ids.update(int(value) for value in (subarea.get("harvestables") or ()) if int(value) > 0)
        monster_names = sorted({name for monster_id in monster_ids
                                if (name := self.monster_name(monster_id))})
        scope_kind = "area" if matching_areas else "subarea" if matching_subareas else None
        return {"found": bool(map_ids), "label": label, "canonical_label": canonical_labels[0] if canonical_labels else None,
                "scope_kind": scope_kind, "area_ids": sorted(set(matching_areas)),
                "subarea_ids": matching_subareas, "map_ids": sorted(map_ids),
                "monster_ids": sorted(monster_ids), "monster_names": monster_names,
                "harvestable_ids": sorted(harvestable_ids),
                "reason": None if map_ids else f"no local maps matched region {label!r}"}

    def monster_spellbook(self, monster_id: int, grade: int | None) -> tuple[dict, ...]:
        """Join a fight monster's grade to its installed spell ranks."""
        monster = self._table("monsters").get(int(monster_id), {})
        grades = monster.get("spellGrades") or ()
        results = []
        for index, spell_id in enumerate(monster.get("spells") or ()):
            ranks = grades[index].split(";") if index < len(grades) else ()
            rank = ranks[grade - 1].split(",", 1)[0] if grade and 0 < grade <= len(ranks) else None
            if rank is not None and not rank.isdecimal():
                continue
            details = self.spell_info(int(spell_id), int(rank) if rank is not None else None)
            if details.get("ap_cost") is not None:
                results.append(details)
        return tuple(results)

    def companion_name(self, companion_id: int) -> str | None:
        name_id = self._table("companions").get(companion_id, {}).get("nameId")
        return self._texts().get(name_id) if name_id is not None else None

    def spell_info(self, spell_id: int, level: int | None = None) -> dict:
        spell = self._table("spells").get(int(spell_id), {})
        name_id = spell.get("nameId")
        description_id = spell.get("descriptionId")
        levels = self._table("spelllevels")
        selected = next((levels.get(int(level_id), {}) for level_id in spell.get("spellLevels", [])
                         if level is None or levels.get(int(level_id), {}).get("grade") == level), {})
        def decode_effects(raw_effects: list) -> list[dict]:
            effects = []
            for effect in raw_effects:
                if not isinstance(effect, dict):
                    continue
                zone = effect.get("zoneDescr") or {}
                effects.append({
                    "action_id": effect.get("actionId"), "element": effect.get("effectElement"),
                    "min": effect.get("diceNum"), "max": effect.get("diceSide"),
                    "value": effect.get("value"), "duration": effect.get("duration"),
                    "target_mask": effect.get("targetMask"),
                    "triggers": effect.get("triggers"), "delay": effect.get("delay"),
                    "zone": {"shape": zone.get("shape"), "param1": zone.get("param1"), "param2": zone.get("param2")},
                })
            return effects
        effects = decode_effects(selected.get("effects") or [])
        critical_effects = decode_effects(selected.get("criticalEffect") or [])
        return {"spell_id": int(spell_id), "name": self._texts().get(int(name_id)) if name_id is not None else None,
                "description": self._texts().get(int(description_id)) if description_id is not None else None,
                "icon_id": spell.get("iconId"), "ap_cost": selected.get("apCost"),
                "min_range": selected.get("minRange"), "range": selected.get("range"),
                # AstraBot's spell flag semantics: 1=line-only, 2=diagonal,
                # 4=requires line of sight, 64=range modifiable by character PO.
                "cast_in_line": bool(int(selected.get("m_flags", 0)) & 1),
                "cast_in_diagonal": bool(int(selected.get("m_flags", 0)) & 2),
                "requires_los": bool(int(selected.get("m_flags", 0)) & 4),
                "needs_target": bool(int(selected.get("m_flags", 0)) & 16),
                "range_modifiable": bool(int(selected.get("m_flags", 0)) & 64),
                "critical_hit_probability": selected.get("criticalHitProbability"),
                "max_cast_turn": selected.get("maxCastPerTurn"),
                "max_cast_target": selected.get("maxCastPerTarget"),
                "max_global_cast_turn": selected.get("maxGlobalCastPerTurn"),
                "min_cast_interval": selected.get("minCastInterval"),
                "initial_cooldown": selected.get("initialCooldown"),
                "global_cooldown": selected.get("globalCooldown"),
                "min_player_level": selected.get("minPlayerLevel"), "states_criterion": selected.get("statesCriterion"),
                "effects": effects, "critical_effects": critical_effects}

    def quest_info(self, quest_id: int, step_id: int | None = None) -> dict:
        """Resolve quest/step IDs using the same local data tables as AstraBot."""
        quest = self._table("quests").get(int(quest_id), {})
        selected_step = int(step_id) if step_id is not None else next(iter(quest.get("stepIds", [])), None)
        step = self._table("queststeps").get(selected_step, {}) if selected_step is not None else {}
        text = self._texts()
        return {"quest_id": int(quest_id), "name": text.get(int(quest["nameId"])) if quest.get("nameId") is not None else None,
                "level_min": quest.get("levelMin"), "step_id": selected_step,
                "step_name": text.get(int(step["nameId"])) if step.get("nameId") is not None else None,
                "step_description": text.get(int(step["descriptionId"])) if step.get("descriptionId") is not None else None,
                "objective_ids": list(step.get("objectiveIds", []))}

    def search_quests(self, query: str = "", limit: int = 20) -> list[dict]:
        """Search the installed Dofus quest database without network access."""
        needle = query.strip().casefold()
        limit = max(1, min(int(limit), 100))
        texts = self._texts()
        matches: list[dict] = []
        for quest_id, quest in self._table("quests").items():
            name = texts.get(int(quest["nameId"])) if quest.get("nameId") is not None else None
            if needle and needle not in str(quest_id) and needle not in (name or "").casefold():
                continue
            matches.append({"quest_id": int(quest_id), "name": name,
                            "level_min": quest.get("levelMin"), "level_max": quest.get("levelMax"),
                            "step_count": len(quest.get("stepIds", []))})
            if len(matches) >= limit:
                break
        return matches

    def resolve_quest_from_goal(self, goal: str) -> dict:
        """Resolve a human request to one installed quest, without a web guess.

        Goals usually contain prose around the quest name ("complete X and its
        questline").  Matching every significant normalised word against the
        local I18N title lets the runner discover X before it has an active
        quest packet.  An ambiguous match stays explicit; callers must not
        silently start an arbitrary quest.
        """
        def words(value: str | None) -> set[str]:
            return set(re.findall(r"[a-z0-9àâçéèêëîïôûùüÿñæœ]+", (value or "").casefold()))

        ignored = {"complete", "completer", "quest", "quete", "quête", "questline", "line", "its", "and", "the", "a", "de", "du", "des", "et"}
        query = words(goal) - ignored
        if not query:
            return {"found": False, "reason": "the goal did not name a quest"}
        texts = self._texts()
        scored: list[tuple[float, int, str]] = []
        for quest_id, quest in self._table("quests").items():
            name_id = quest.get("nameId")
            name = texts.get(int(name_id)) if name_id is not None else None
            name_words = words(name)
            overlap = len(query & name_words)
            if not overlap:
                continue
            # Prefer a title wholly named by the request, then partial title
            # overlap.  This makes exact quest names deterministic.
            score = overlap / max(1, len(name_words)) + overlap / max(1, len(query))
            if name_words <= query:
                score += 2.0
            scored.append((score, int(quest_id), name or ""))
        if not scored:
            return {"found": False, "reason": "no installed quest title matched the goal"}
        scored.sort(reverse=True)
        best = scored[0]
        tied = [entry for entry in scored if abs(entry[0] - best[0]) < 1e-9]
        if len(tied) > 1:
            return {"found": False, "reason": "the requested quest title is ambiguous",
                    "candidates": [{"quest_id": qid, "name": name} for _, qid, name in tied[:6]]}
        return {"found": True, "quest_id": best[1], "name": best[2]}

    def quest_record(self, quest_id: int) -> dict:
        """Return a full local quest record suitable for a future planner/tool."""
        quest = self._table("quests").get(int(quest_id), {})
        if not quest:
            return {"quest_id": int(quest_id), "found": False}
        base = self.quest_info(int(quest_id))
        steps = []
        for step_id in quest.get("stepIds", []):
            step = self.quest_info(int(quest_id), int(step_id))
            step["objectives"] = [self.quest_objective_info(int(objective_id))
                                  for objective_id in step.get("objective_ids", [])]
            steps.append(step)
        base.update({"found": True, "level_max": quest.get("levelMax"), "repeat_type": quest.get("repeatType"),
                     "is_dungeon": bool(quest.get("isDungeonQuest")), "is_party": bool(quest.get("isPartyQuest")),
                     "start_criterion": quest.get("startCriterion") or "",
                     "followable": bool(quest.get("followable")), "start_positions": list(quest.get("startPosition", [])),
                     "steps": steps})
        return base

    @staticmethod
    def _criterion_quest_ids(criterion: str | None) -> list[int]:
        """Extract explicit completed-quest requirements from an Ankama criterion.

        The raw criterion is retained as well: it can include ORs, level checks
        and event flags that cannot safely be reduced without live character
        state. ``Qf=<id>`` is nevertheless a stable enough atom to build the
        prerequisite and unlock graph used by quest guides.
        """
        return sorted({int(value) for value in re.findall(r"Qf=([0-9]+)", criterion or "")})

    @staticmethod
    def _criterion_achievement_ids(criterion: str | None) -> list[int]:
        """Extract nested achievement requirements from an achievement criterion.

        Incarnam's ``Des débuts exemplaires`` is a useful example: it is made
        of four *other achievements*, each of which owns a set of quests.  A
        flat scan for ``Qf`` therefore silently loses almost the entire route.
        """
        return sorted({int(value) for value in re.findall(r"OA=([0-9]+)", criterion or "")})

    def _quest_summary(self, quest_id: int) -> dict:
        quest = self._table("quests").get(int(quest_id), {})
        name_id = quest.get("nameId")
        return {
            "quest_id": int(quest_id),
            "name": self._texts().get(int(name_id)) if name_id is not None else None,
            "level_min": quest.get("levelMin"),
            "level_max": quest.get("levelMax"),
            "start_criterion": quest.get("startCriterion") or "",
            "start_positions": list(quest.get("startPosition") or []),
        }

    def character_appearance_gender(self, character: dict) -> str | None:
        """Resolve the installed breed's distinct base skins from the selected character look."""
        breed_id = character.get("breed_id")
        if type(breed_id) is not int or not character.get("appearance_skins"):
            return None
        breed = self._table("breeds").get(breed_id, {})
        skins = set(character["appearance_skins"])
        matches = []
        for gender, field in (("male", "maleLook"), ("female", "femaleLook")):
            look = (breed.get(field) or "").split("|")
            if len(look) > 1 and (base := {int(value) for value in look[1].split(",") if value.isdecimal()}):
                if base <= skins:
                    matches.append(gender)
        return matches[0] if len(matches) == 1 else None

    def character_breed_from_spells(self, spells: list[dict]) -> int | None:
        """Use live class-exclusive spells to identify the character's breed."""
        live_ids = {row.get("spell_id") for row in spells if type(row.get("spell_id")) is int}
        if len(live_ids) < 2:
            return None
        owners: dict[int, set[int]] = {}
        for breed, row in self._table("breeds").items():
            for spell in live_ids.intersection(row.get("breedSpellsId") or ()):
                owners.setdefault(spell, set()).add(breed)
        exclusive = [next(iter(choices)) for choices in owners.values() if len(choices) == 1]
        return exclusive[0] if len(exclusive) >= 2 and len(set(exclusive)) == 1 else None

    def excludes_quest_breed(self, quest_id: int, breed: int | None) -> bool:
        """Recognize mandatory PG clauses without guessing a branch in an OR expression."""
        if breed is None:
            return False
        criterion = self._quest_summary(quest_id)["start_criterion"]
        if "|" in criterion:
            return False
        return any(int(value) != breed for value in re.findall(r"(?:^|[(&])\s*PG\s*=\s*(\d+)\s*(?=$|[)&])", criterion))

    def _achievement_summary(self, achievement_id: int) -> dict:
        achievement = self._table("achievements").get(int(achievement_id), {})
        category = self._table("achievementcategories").get(int(achievement.get("categoryId", -1)), {})
        texts = self._texts()
        name_id, category_name_id = achievement.get("nameId"), category.get("nameId")
        return {
            "achievement_id": int(achievement_id),
            "name": texts.get(int(name_id)) if name_id is not None else None,
            "category_id": achievement.get("categoryId"),
            "category": texts.get(int(category_name_id)) if category_name_id is not None else None,
            "points": achievement.get("points"),
            "level": achievement.get("level"),
        }

    def achievement_plan(self, achievement_id: int) -> dict:
        """Expand an achievement into its nested achievements and quest set.

        The returned graph is deliberately data-only.  Route selection belongs
        to the supervisor, but it needs the complete precedence graph first.
        ``OA`` links are achievement membership/dependency links and ``Qf``
        links are concrete quest completion requirements.
        """
        achievements = self._table("achievements")
        objectives = self._table("achievementobjectives")
        seen: set[int] = set()
        nodes: list[dict] = []
        edges: list[dict] = []
        quest_ids: set[int] = set()
        required_quests: set[int] = set()
        alternative_quests: set[tuple[int, ...]] = set()

        def visit(current_id: int) -> None:
            if current_id in seen:
                return
            seen.add(current_id)
            if current_id not in achievements:
                return
            nodes.append(self._achievement_summary(current_id))
            for objective_id in achievements[current_id].get("objectiveIds") or ():
                criterion = str(objectives.get(int(objective_id), {}).get("criterion") or "")
                linked = self._criterion_quest_ids(criterion)
                expression = re.sub(r"\s+", "", criterion)
                if expression.startswith("(") and expression.endswith(")"):
                    expression = expression[1:-1]
                if re.fullmatch(r"Qf=\d+(?:\|Qf=\d+)+", expression):
                    alternative_quests.add(tuple(sorted(linked)))
                else:
                    required_quests.update(linked)
                for quest_id in linked:
                    quest_ids.add(quest_id)
                    edges.append({"from": f"quest:{quest_id}", "to": f"success:{current_id}", "kind": "quest"})
                for child_id in self._criterion_achievement_ids(criterion):
                    edges.append({"from": f"success:{child_id}", "to": f"success:{current_id}", "kind": "achievement"})
                    visit(child_id)

        visit(int(achievement_id))
        return {
            "achievement": self._achievement_summary(int(achievement_id)),
            "achievements": nodes,
            "edges": edges,
            "quest_ids": sorted(quest_ids),
            "required_quest_ids": sorted(required_quests),
            "alternative_quest_groups": [list(group) for group in sorted(alternative_quests)],
            "quests": [self._quest_summary(item) for item in sorted(quest_ids)],
        }

    def resolve_achievements(self, query: str) -> list[dict]:
        """Resolve one or more achievement names mentioned in a free-form goal.

        This is intentionally conservative: an achievement is selected only
        when its normalized title occurs in the goal, or all meaningful words
        from a sufficiently specific title occur.  Category words alone (such
        as "Incarnam") must not pull the whole achievement catalogue in.
        """
        def words(value: str | None) -> set[str]:
            # Goals are commonly typed without French accents on a phone;
            # success names in game assets retain them.  Match them as the
            # same title without weakening matching to category-only terms.
            folded = unicodedata.normalize("NFKD", (value or "").casefold())
            folded = "".join(char for char in folded if not unicodedata.combining(char))
            folded = "".join(char if char.isalnum() else " " for char in folded)
            return {word for word in folded.split() if len(word) > 2}

        wanted = words(query)
        if not wanted:
            return []
        # Keep the ordered, accent-insensitive words as well.  ``wanted`` is
        # intentionally a set for exact title inclusion, but a set cannot
        # distinguish a human typo in a whole title from a different success
        # that happens to share one generic word.  The agent is commonly
        # driven from a phone, where ``examplaires`` for ``exemplaires`` is a
        # realistic request and must not silently drop that entire success
        # graph from the route.
        ordered_query = " ".join(re.findall(r"[a-z0-9]+", "".join(
            char for char in unicodedata.normalize("NFKD", (query or "").casefold())
            if not unicodedata.combining(char)
        )))
        clauses = [" ".join(part.split()) for part in re.split(r"\b(?:and|et|avec)\b|[,;+&]", ordered_query)
                   if len(part.split()) >= 2]
        matches: list[dict] = []
        normalized_query = " ".join(sorted(wanted))
        for achievement_id in self._table("achievements"):
            summary = self._achievement_summary(achievement_id)
            title_words = words(summary.get("name"))
            if len(title_words) < 2:
                continue
            title_normalized = " ".join(sorted(title_words))
            if title_words <= wanted or title_normalized in normalized_query:
                matches.append(summary)
        # A typo-tolerant fallback is deliberately whole-title only.  It is
        # never used to match a one-word success and it needs a very high
        # similarity against an explicit clause of the request.  That keeps
        # success selection conservative while fixing omitted graphs such as
        # “Des debuts examplaires”.
        matched_ids = {int(item["achievement_id"]) for item in matches}
        for achievement_id in self._table("achievements"):
            if int(achievement_id) in matched_ids:
                continue
            summary = self._achievement_summary(achievement_id)
            title_words = words(summary.get("name"))
            if len(title_words) < 2:
                continue
            title_phrase = " ".join(re.findall(r"[a-z0-9]+", "".join(
                char for char in unicodedata.normalize("NFKD", str(summary.get("name") or "").casefold())
                if not unicodedata.combining(char)
            )))
            if not title_phrase:
                continue
            if any(SequenceMatcher(None, title_phrase, clause).ratio() >= 0.89 for clause in clauses):
                matches.append(summary)
        return sorted(matches, key=lambda item: int(item["achievement_id"]))

    def quest_graph(self, quest_id: int) -> dict:
        """Return local prerequisite, unlock and achievement relationships."""
        from .quest_criteria import prerequisite_branches

        target = self._table("quests").get(int(quest_id))
        if not target:
            return {"quest_id": int(quest_id), "found": False}

        criterion = str(target.get("startCriterion") or "")
        prerequisites = self._criterion_quest_ids(criterion)
        unlocked_by, grouped_by = self._quest_relationship_index()
        unlocks = [self._quest_summary(candidate_id) for candidate_id in unlocked_by.get(int(quest_id), ())]
        unlocks.sort(key=lambda item: (item["level_min"] is None, item["level_min"] or 0, item["quest_id"]))

        success_groups: list[dict] = []
        for achievement_id, grouped_quests in grouped_by.get(int(quest_id), ()):
            group = self._achievement_summary(achievement_id)
            group["quests"] = [self._quest_summary(item) for item in grouped_quests]
            success_groups.append(group)
        success_groups.sort(key=lambda item: (str(item.get("category") or ""), str(item.get("name") or ""), item["achievement_id"]))

        return {
            "quest": self._quest_summary(int(quest_id)),
            "found": True,
            "prerequisites": [self._quest_summary(item) for item in prerequisites],
            "prerequisite_branches": prerequisite_branches(criterion),
            "unlocks": unlocks,
            "success_groups": success_groups,
        }

    def _quest_relationship_index(self) -> tuple[dict, dict]:
        """Index reverse relationships once for the lifetime of the installed tables."""
        with self._data_lock:
            if self._quest_relationships is None:
                unlocked_by: dict[int, list[int]] = {}
                for candidate_id, candidate in self._table("quests").items():
                    for prerequisite in self._criterion_quest_ids(candidate.get("startCriterion")):
                        unlocked_by.setdefault(prerequisite, []).append(candidate_id)
                grouped_by: dict[int, list[tuple[int, tuple[int, ...]]]] = {}
                objectives = self._table("achievementobjectives")
                for achievement_id, achievement in self._table("achievements").items():
                    quests = tuple(sorted({quest_id for objective_id in achievement.get("objectiveIds") or ()
                                           for quest_id in self._criterion_quest_ids(
                                               objectives.get(int(objective_id), {}).get("criterion"))}))
                    for quest_id in quests:
                        grouped_by.setdefault(quest_id, []).append((achievement_id, quests))
                self._quest_relationships = unlocked_by, grouped_by
            return self._quest_relationships

    def quest_objective_info(self, objective_id: int) -> dict:
        """Resolve a live QuestObjective without turning it into screen text.

        The objective's static target/map parameters stay machine-readable for
        a planner, while the objective type is resolved through the same local
        I18N table used everywhere else.
        """
        objective = self._table("questobjectives").get(int(objective_id), {})
        objective_type = self._table("questobjectivetypes").get(int(objective.get("typeId", -1)), {})
        parameters = objective.get("parameters") or {}
        coords = objective.get("coords") or {}
        x, y = coords.get("x"), coords.get("y")
        type_name = self._texts().get(int(objective_type["nameId"])) if objective_type.get("nameId") is not None else None
        raw_parameters = {key: value for key, value in parameters.items()
                          if key.startswith("parameter") and value not in (None, 0)}
        # Quest objective templates use #1, #2 … for their stored parameters.
        # Resolve only unambiguous local entities; retain the numeric fallback
        # where the type's parameter semantics are not known yet.
        parameter_labels: dict[str, str] = {}
        objective_type_id = objective.get("typeId")
        prefers_npc = bool(type_name and any(word in type_name.casefold() for word in ("voir", "parler", "dialogue")))
        for key, value in raw_parameters.items():
            value = int(value)
            # Generic objectives use a localized text ID, not an entity ID.
            # Other objective types use entity IDs that can collide with text
            # IDs, so only apply this interpretation to the generic template.
            if objective_type_id == 0:
                label = self._texts().get(value)
                if label:
                    parameter_labels[key] = str(label)
                continue
            if objective_type_id in (6, 14, 16):
                if key == "parameter0" and (label := self.monster_name(value)):
                    parameter_labels[key] = label
                elif key == "parameter1":
                    parameter_labels[key] = str(value)
                elif objective_type_id == 16 and key == "parameter2":
                    dungeon = self.dungeon_for_boss(value, int(raw_parameters.get("parameter0") or 0))
                    parameter_labels[key] = (dungeon or {}).get("name") or str(value)
                continue
            if objective_type_id == 3:
                if key == "parameter0":
                    label = self.npc_name(value)
                elif key == "parameter1":
                    label = self.item_info(value).get("name")
                else:
                    label = str(value) if key == "parameter2" else None
                if label:
                    parameter_labels[key] = label
                continue
            npc = self.npc_name(value)
            item = self.item_info(value).get("name")
            monster = self._table("monsters").get(value, {})
            monster_name = self._texts().get(int(monster["nameId"])) if monster.get("nameId") is not None else None
            # Only prefer NPC IDs for an explicitly conversational template.
            # Small quantities (for example the `1` in “Craft 1 item”) often
            # collide with perfectly valid NPC IDs, so generic objectives must
            # not use NPC names as a fallback.
            label = (npc if prefers_npc else item) or (item or monster_name if not prefers_npc else None)
            if label:
                parameter_labels[key] = str(label)
        description = type_name
        if description:
            for index in range(5):
                key = f"parameter{index}"
                # Plain small values are quantities; larger unresolved values
                # are internal game references. Keep those references in the
                # machine-readable ``parameters`` field, not in human text.
                raw_value = raw_parameters.get(key)
                value = parameter_labels.get(key) or (str(raw_value) if isinstance(raw_value, int) and raw_value <= 99 else None)
                if value is not None:
                    description = description.replace(f"#{index + 1}", value)
        return {
            "objective_id": int(objective_id),
            "step_id": objective.get("stepId"),
            "type_id": objective.get("typeId"),
            "type_name": type_name,
            "description": description,
            "dialog_id": objective.get("dialogId"),
            "map_id": objective.get("mapId"),
            "coords": {"x": x, "y": y} if x not in (None, -2147483648) and y not in (None, -2147483648) else None,
            "parameters": raw_parameters,
            "parameter_labels": parameter_labels,
        }

    def dialog_text(self, message_id: int, params: list[str] | None = None, *, npc_id: int | None = None) -> str | None:
        npc = self._table("npcs").get(int(npc_id), {}) if npc_id is not None else {}
        text_id = next((values[1] for entry in npc.get("dialogMessages", ()) if isinstance(entry, dict)
                        if len(values := entry.get("values") or ()) >= 2 and int(values[0]) == int(message_id)),
                       message_id)
        text = self._texts().get(int(text_id))
        if text is None:
            return None
        for index, param in enumerate(params or [], start=1):
            text = text.replace(f"#{index}", param).replace(f"{{{index - 1}}}", param)
        return text

    def npc_reply_text(self, npc_id: int, reply_id: int) -> str | None:
        npc = self._table("npcs").get(int(npc_id), {})
        for entry in npc.get("dialogReplies", []):
            values = entry.get("values", []) if isinstance(entry, dict) else []
            if len(values) >= 2 and int(values[0]) == int(reply_id):
                return self._texts().get(int(values[1]))
        return None

    def npc_replies(self, npc_id: int) -> dict[int, str]:
        texts = self._texts()
        return {int(values[0]): texts[int(values[1])]
                for entry in self._table("npcs").get(int(npc_id), {}).get("dialogReplies") or ()
                if len(values := entry.get("values") or ()) >= 2 and int(values[1]) in texts}

    def item_info(self, item_id: int) -> dict:
        """AstraBot-compatible item/I18N join for inventory and equipment."""
        item = self._table("items").get(int(item_id), {})
        name_id = item.get("nameId")
        return {
            "gid": int(item_id),
            "name": self._texts().get(int(name_id)) if name_id is not None else None,
            "type_id": item.get("typeId"),
            "level": item.get("level"),
            "icon_id": item.get("iconId"),
            "weight": item.get("realWeight"),
            "base_price": item.get("price"),
            "category_id": self._table("itemtypes").get(int(item["typeId"]), {}).get("categoryId") if item.get("typeId") is not None else None,
            "criteria": item.get("criterions"),
            "set_id": item.get("itemSetId"),
            "equipment_metadata_complete": all(key in item for key in ("typeId", "level", "criterions", "itemSetId")),
        }

    def item_is_weapon(self, item_id: int) -> bool:
        type_id = self.item_info(item_id).get("type_id")
        return (self._table("itemtypes").get(type_id) or {}).get("superTypeId") == 2

    def items_named_in(self, text: str) -> list[dict]:
        """Resolve whole item names mentioned in quest text against the installed catalog."""
        normalized = " " + re.sub(r"[^\w]+", " ", norm(text)).strip() + " "
        texts = self._texts()
        matches = {}
        for gid, item in self._table("items").items():
            name = texts.get(item.get("nameId"))
            if not name or len(name) < 3:
                continue
            phrase = re.sub(r"[^\w]+", " ", norm(name)).strip()
            if phrase and f" {phrase} " in normalized:
                matches.setdefault(phrase, []).append({"item_id": int(gid), "resource": name})
        return [items[0] for items in matches.values() if len(items) == 1]

    def recipe_info(self, result_id: int) -> dict | None:
        """Resolve an output item to its installed recipe and ingredient IDs."""
        recipe = self._table("recipes").get(int(result_id))
        if not recipe or int(recipe.get("resultId", -1)) != int(result_id):
            return None
        ids, quantities = recipe.get("ingredientIds") or [], recipe.get("quantities") or []
        if not ids or len(ids) != len(quantities):
            return None
        ingredients = []
        for ident, count in zip(ids, quantities):
            if not isinstance(ident, int) or not isinstance(count, int) or count <= 0:
                return None
            item = self.item_info(ident)
            ingredients.append({"gid": ident, "name": item.get("name"), "icon_id": item.get("icon_id"), "quantity": count})
        job_id = recipe.get("jobId")
        job = self._table("jobs").get(int(job_id), {}) if isinstance(job_id, int) else {}
        job_name_id = job.get("nameId")
        result = self.item_info(result_id)
        return {"result_id": int(result_id), "name": result.get("name"), "icon_id": result.get("icon_id"),
                "job_id": job_id, "job_name": self._texts().get(int(job_name_id)) if job_name_id is not None else None,
                "skill_id": recipe.get("skillId"),
                "level": recipe.get("resultLevel"), "ingredients": ingredients}

    def recipe_output_for_ingredients(self, skill_id: int, ingredients: dict[int, int]) -> int | None:
        """Resolve a workshop's exact ingredient quantities to a unique output."""
        outputs = []
        for gid, recipe in self._table("recipes").items():
            if recipe.get("skillId") != skill_id:
                continue
            quantities: Counter[int] = Counter()
            for item, amount in zip(recipe.get("ingredientIds") or (), recipe.get("quantities") or ()):
                quantities[item] += amount
            if quantities == ingredients:
                outputs.append(gid)
        return outputs[0] if len(outputs) == 1 else None

    def gathering_requirements(self, item_ids: set[int]) -> dict[int, set[tuple[int, int]]]:
        requirements: dict[int, set[tuple[int, int]]] = {}
        for skill in self._table("skills").values():
            item_id, job_id, level = (skill.get(key) for key in ("gatheredRessourceItem", "parentJobId", "levelMin"))
            if item_id in item_ids and type(job_id) is int and job_id > 0 and type(level) is int:
                requirements.setdefault(item_id, set()).add((job_id, level))
        return requirements

    def item_sources(self, item_id: int) -> dict:
        """Join installed gathering, recipe, and drop evidence for one exact item."""
        gid = int(item_id)
        item = self._table("items").get(gid)
        if not item:
            return {"item_id": gid, "found": False}
        skills = self.gathering_requirements({gid}).get(gid, set())
        monsters = set(self.monster_drop_sources(gid))
        subareas = self._table("subareas")
        gather_subareas = {}
        if skills:
            for entry in item.get("resourcesBySubarea") or ():
                values = entry.get("values") or ()
                if len(values) == 2 and values[0] in subareas and type(values[1]) is int and values[1] > 0:
                    gather_subareas[int(values[0])] = int(values[1])
            for sid, subarea in subareas.items():
                if gid in (subarea.get("harvestables") or ()):
                    gather_subareas.setdefault(int(sid), None)
        habitats = []
        if monsters:
            for sid, subarea in subareas.items():
                ids = monsters.intersection(subarea.get("monsters") or ())
                if ids:
                    habitats.append({"subarea_id": int(sid), **self.subarea_info(int(sid)), "monster_ids": sorted(ids)})
        info = self.item_info(gid)
        name = info["name"]
        return {
            "item_id": gid, "name": name, "found": True, "category_id": info["category_id"],
            "gathering": {
                "professions": [{"job_id": jid, "name": self.job_name(jid), "min_level": level}
                                for jid, level in sorted(skills)],
                "subareas": [{"subarea_id": sid, **self.subarea_info(sid), "asset_count": amount}
                             for sid, amount in sorted(gather_subareas.items(),
                                 key=lambda entry: (-(entry[1] or 0), entry[0]))],
            },
            "recipe": self.recipe_info(gid),
            "drops": {
                "monsters": [{"id": mid, "name": self.monster_name(mid)} for mid in sorted(monsters)],
                "subareas": habitats, "conditions": self.monster_drop_conditions(gid) if monsters else [],
            },
            "npc_dialogue_offers": self.npc_dialogue_item_offers(name) if name else [],
        }

    def npc_dialogue_item_offers(self, name: str) -> list[dict]:
        """Find catalogue-independent NPC offers from installed, priced dialogue replies."""
        cached = getattr(self, "_priced_npc_replies", None)
        if cached is None:
            texts = self._texts()
            cached = []
            for npc_id, npc in self._table("npcs").items():
                for entry in npc.get("dialogReplies") or ():
                    ids = entry.get("values") or ()
                    if len(ids) != 2 or not (reply := texts.get(ids[1])):
                        continue
                    label = norm(reply)
                    if not re.match(r"^(?:prendre|commander|acheter|order|buy|purchase)\b", label):
                        continue
                    price = re.search(r"\b(\d+)\s*kamas?\b", label)
                    if price:
                        cached.append({"npc_id": int(npc_id), "npc": texts.get(npc.get("nameId")),
                                       "reply_id": int(ids[0]), "reply": reply, "price": int(price[1])})
            self._priced_npc_replies = cached
        pattern = r"(?<!\w)" + re.escape(norm(name)) + r"(?!\w)"
        return [dict(row) for row in cached if re.search(pattern, norm(row["reply"]))]

    def profession_catalog(self) -> tuple[list[dict], dict[int, set[tuple[int, int]]]]:
        """Return the installed recipes and gathering unlocks used by the optimizer."""
        cached = getattr(self, "_profession_catalog", None)
        if cached is None:
            items, types = self._table("items"), self._table("itemtypes")
            recipes = []
            for gid in self._table("recipes"):
                item = items.get(gid) or {}
                if (item.get("craftConditionalCriterion")
                        or item.get("craftFeasibleCriterion") not in (None, "", "SC!5|ST!5")):
                    continue
                recipe = self.recipe_info(gid)
                if not recipe or not all(type(recipe.get(key)) is int for key in ("job_id", "skill_id", "level")):
                    continue
                ratio = item.get("craftXpRatio", -1)
                if ratio < 0:
                    ratio = types.get(item.get("typeId"), {}).get("craftXpRatio", -1)
                recipes.append({**recipe, "xp_ratio": 100 if ratio < 0 else ratio})
            gather_ids = {row["gatheredRessourceItem"] for row in self._table("skills").values()
                          if type(row.get("gatheredRessourceItem")) is int and row["gatheredRessourceItem"] > 0}
            cached = recipes, self.gathering_requirements(gather_ids)
            self._profession_catalog = cached
        return cached

    def describe_interactive(self, element_id: int, gfx_id: int | None = None,
                             skills: list[int] | None = None) -> dict:
        """Join a live interactive's skill IDs to local resource/job data."""
        interactive = self._table("interactives").get(int(element_id), {})
        name_id = interactive.get("nameId")
        name = self._texts().get(int(name_id)) if name_id is not None else None
        out: dict = {"name": name, "gfx_id": gfx_id, "kind": "interactive"}
        out["skill_actions"] = [{"skill_id": int(skill_id), "name": self._texts().get(int(skill["nameId"]))}
                                for skill_id in skills or []
                                if (skill := self._table("skills").get(int(skill_id), {})).get("nameId") is not None]
        for skill_id in skills or []:
            skill = self._table("skills").get(int(skill_id), {})
            resource_id = skill.get("gatheredRessourceItem")
            if resource_id in (None, -1, 0):
                continue
            resource = self._table("items").get(int(resource_id), {})
            job_id = skill.get("parentJobId")
            job = self._table("jobs").get(int(job_id), {}) if job_id is not None else {}
            job_name_id = job.get("nameId")
            out.update({
                "kind": "resource",
                "resource_name": (self._texts().get(int(resource["nameId"]))
                                  if resource.get("nameId") is not None else None) or f"resource {resource_id}",
                "resource_id": int(resource_id), "job_id": job_id,
                "icon_id": resource.get("iconId"),
                "job_name": self._texts().get(int(job_name_id)) if job_name_id is not None else None,
                "level_min": skill.get("levelMin"), "skill_id": int(skill_id),
                "skill_range": skill.get("range"),
            })
            break
        return out


class GameIconProvider:
    """Serve Dofus icons directly from the installed bundles.

    The dashboard never copies the game's icon archive into this repository;
    this provider exposes only a requested PNG and keeps the Unity bundle open
    in memory after the first request.
    """
    def __init__(self, content: str | Path | None = None, *, game_data: GameDataProvider | None = None):
        base = Path(content) if content else Path("/Applications/Ankama/Dofus-dofus3/DofusContent/Content")
        self._game_data = game_data if game_data is not None else GameDataProvider(data_dir=base / "Data")
        self.path = base / "Picto" / "Items" / "item_assets_1x.bundle"
        self.spell_path = base / "Picto" / "Spells" / "spell_assets_1x.bundle"
        self.monster_path = base / "Picto" / "Monsters" / "monster_assets_1x.bundle"
        self._env = None
        self._spell_env = None
        self._monster_env = None
        self._icon_lock = threading.RLock()

    def item_png(self, item_id: int) -> bytes | None:
        return self._png("item", item_id)

    def spell_png(self, icon_id: int) -> bytes | None:
        return self._png("spell", icon_id)

    def monster_png(self, monster_id: int) -> bytes | None:
        icon_id = self._game_data.monster_icon_id(monster_id)
        return self._png("monster", icon_id) if icon_id is not None else None

    def _png(self, kind: str, icon_id: int) -> bytes | None:
        # UnityPy keeps shared bundle readers; serialize load and extraction
        # when several dashboard icons arrive at the same time.
        with self._icon_lock:
            return self._png_locked(kind, icon_id)

    def _png_locked(self, kind: str, icon_id: int) -> bytes | None:
        path, attr, asset = {
            "item": (self.path, "_env", "items/1x/{}"),
            "spell": (self.spell_path, "_spell_env", "spells/1x/sort_{}"),
            "monster": (self.monster_path, "_monster_env", "monsters/1x/{}"),
        }[kind]
        if UnityPy is None or not path.is_file():
            return None
        try:
            if getattr(self, attr) is None:
                UnityPy.config.FALLBACK_UNITY_VERSION = "2022.3.0f1"
                setattr(self, attr, UnityPy.load(str(path)))
            env = getattr(self, attr)
            name = f"Assets/BuiltAssets/{asset.format(int(icon_id))}.png"
            obj = env.container.container_dict.get(name)
            if obj is None:
                return None
            image = obj.read().image
            out = io.BytesIO()
            image.save(out, format="PNG")
            return out.getvalue()
        except (OSError, ValueError, TypeError, AttributeError):
            return None
