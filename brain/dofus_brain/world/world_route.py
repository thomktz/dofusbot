"""World-graph routing from the same explicit transition data AstraBot uses.

The graph records *how* one map leads to the next: the transition cell, its
kind, any interactive skill and its intermediate transition-map id.  It is not
safe to replace this with coordinate adjacency: interiors, doors, zaaps and
multiple map zones make that guess wrong.

The exported AstraBot-compatible graph is installed with this project under
``brain/data/world``. A caller can still override it with ``DOFUS_WORLD_GRAPH``
for a newer export, but normal routing must never depend on a deleted temporary
checkout.
"""
from __future__ import annotations

from dataclasses import dataclass
from collections import OrderedDict, deque
import heapq
import json
import os
import re
import threading
from pathlib import Path
from typing import Any

from ..game.grid import Grid
from .roleplay_path import roleplay_neighbours


# Verified graph crossings whose client interaction is an NPC dialogue.
# Key: (source map, destination map), value: (NPC template, reply, fare).
NPC_CROSSINGS = {
    (68420613, 99614728): (134, 387, 500),
    (99614728, 68420613): (136, 388, 0),
}
_CARDINAL_DELTAS = {0: (1, 0), 2: (0, 1), 4: (-1, 0), 6: (0, -1)}

# Ordered paths from Ganymède #24, registered to the installed isometric grids.
# Some pitfalls have mov=1. Adjacent marked cells alone do not prove that the
# guide crosses the edge between them.
_WALK_CORRIDORS = {
    106694150: (
        {119: 133, 554: 540},
        ((120, 133, 147, 161, 189, 217, 245, 259, 287, 315, 343, 357, 385, 399,
          427, 455, 469, 484, 512, 540),),
    ),
    106696198: (
        {114: 128, 148: 162, 544: 543},
        (
            # Step 24, red route.
            (162, 177, 191, 206, 220, 248, 276, 275, 274, 288, 316,
             344, 372, 400, 428, 442, 457, 471, 486, 500, 515, 529, 543),
            # Return landing from the pit. Entering 162 from here can
            # activate the north-side door before the next waypoint.
            (163, 177),
            # Step 34, yellow branch to the left-hand doorway.
            (400, 399, 384, 370, 342, 314, 300, 272, 258, 257, 229,
             201, 186, 172, 157, 143, 128),
        ),
    ),
}

# These approaches have confirmed map changes from an ordinary waypoint click.
# Re-enter the approach when a reverse crossing spawns the player on it.
_CORRIDOR_STEP_PORTALS = {(106694150, 554)}


class CorridorNotReachable(ValueError):
    """A surveyed exit has no validated walk from the current cell."""


def transition_corridor(map_id: int, start: int | None, portal: int, *,
                        snapshot: dict | None = None) -> tuple[int, ...] | None:
    """Return only edges explicitly traversed in the supplied survey."""
    data = _WALK_CORRIDORS.get(map_id)
    if data is None or portal not in data[0]:
        return None
    approaches, segments = data
    edges: dict[int, list[int]] = {}
    grid = Grid()
    for segment in segments:
        for before, after in zip(segment, segment[1:]):
            if after not in roleplay_neighbours(grid, before):
                raise ValueError(f"invalid surveyed corridor edge {before} to {after} on map {map_id}")
            edges.setdefault(before, []).append(after)
            edges.setdefault(after, []).append(before)
    return_path = ()
    if start not in edges and snapshot and snapshot.get("map_id") == map_id:
        own = (snapshot.get("character") or {}).get("entity_id")
        start_map, is_fighting = None, False
        observed = []
        transitions = [(event["offset"], event.get("context")) for event in snapshot.get("fight_events") or ()
                       if event.get("kind") == "context_creation" and type(event.get("offset")) is int]
        context = iter(sorted(transitions))
        following = next(context, None)
        for event in snapshot.get("map_events") or ():
            offset = event.get("offset", -1)
            while following is not None and following[0] <= offset:
                is_fighting = following[1] == 1
                following = next(context, None)
            if event.get("kind") == "map_snapshot":
                if event.get("map_id") != start_map:
                    observed.clear()
                start_map = event.get("map_id")
            elif (start_map == map_id and not is_fighting and own is not None
                  and event.get("kind") == "movement" and event.get("actor_id") == own):
                path = event.get("path_cells") or ()
                if len(path) >= 2 and path[-1] == event.get("end_cell"):
                    observed.append(path)
        for path in reversed(observed):
            if path[-1] != start:
                continue
            for index in range(len(path) - 2, -1, -1):
                if path[index] in edges:
                    suffix = path[index:]
                    if all(grid.is_valid(a) and grid.is_valid(b) and b in roleplay_neighbours(grid, a)
                           for a, b in zip(suffix, suffix[1:])):
                        return_path, start = tuple(reversed(suffix[:-1])), path[index]
                    break
            if return_path:
                break
    if start not in edges:
        raise CorridorNotReachable(f"cell {start} is outside the surveyed walkable corridor on map {map_id}")
    goal = approaches[portal]
    if start == goal and (map_id, portal) in _CORRIDOR_STEP_PORTALS:
        # Walk back along the surveyed approach, away from the door its
        # neighboring cells could activate, then re-enter the trigger.
        return (*return_path, edges[start][0], start)
    queue = deque([(start, ())])
    visited = {start}
    while queue:
        cell, path = queue.popleft()
        if cell == goal:
            return (*return_path, *path)
        for adjacent in edges[cell]:
            if adjacent not in visited:
                visited.add(adjacent)
                queue.append((adjacent, (*path, adjacent)))
    raise CorridorNotReachable(f"no surveyed walkable corridor to portal cell {portal} on map {map_id}")


class WorldGraphUnavailable(RuntimeError):
    """Raised when no real exported world graph is available locally."""


def route_is_ungated(route: dict[str, Any]) -> bool:
    """Whether the graph supplies a complete route without access criteria."""
    steps = route.get("steps") or ()
    return bool(steps) and all(isinstance(step.get("criterion"), str) and not step["criterion"].strip() for step in steps)


def _surface_edge(kind, direction, skill, criterion, source, target, previous, position) -> bool:
    return bool(kind in (1, 2) and skill <= 0 and criterion == "" and (source, target) not in NPC_CROSSINGS
                and previous and position and position.get("world_map") == previous.get("world_map")
                and (position["x"] - previous["x"], position["y"] - previous["y"]) == _CARDINAL_DELTAS.get(direction))


def autotravel_destination(route: dict, positions, graph, minimum_hops: int,
                           *, snapshot: dict | None = None) -> tuple[int, int, int] | None:
    """Prefer the exact outdoor destination so Dofus can use learned Zaaps."""
    steps = route.get("steps") or ()
    if len(steps) < minimum_hops:
        return None
    source = steps[0]["from_map_id"]
    previous = positions.position(source)
    if not previous or previous.get("world_map") in (None, -1):
        return None
    world = previous["world_map"]

    def unambiguous(target, position, layer, *, exterior=False):
        return (position is not None and position.get("world_map") == layer
                and (exterior or len(graph.zones(target)) == 1)
                and {ident for ident, other in positions.positions_at(position["x"], position["y"])
                     if other.get("world_map") == layer} == {target})

    def client_route_access(edges):
        access = route_access_requirements({"steps": edges}, snapshot, client_chooses_transport=True)
        equipped = {entry.get("gid") for entry in ((snapshot or {}).get("inventory") or {}).get("objects", ())
                    if entry.get("position") == 1}
        return access is not None and access[0] <= equipped

    destination = steps[-1]["to_map_id"]
    position = positions.position(destination)
    destination_layer = (position or {}).get("world_map")
    if destination_layer not in {None, -1} and unambiguous(destination, position, destination_layer):
        if client_route_access(steps):
            # A ferry or tunnel in our walking graph is not proof the client
            # needs it. /travel can select a learned Zaap and continue on foot,
            # including on another outdoor layer. Require its exact live map
            # ID afterward because coordinates can overlap across layers.
            return (destination, position["x"], position["y"])
    elif destination_layer not in {None, -1}:
        # A coordinate can name both an outdoor map and a hidden map.
        # Keep the exact destination, but let the client handle most of the
        # trip if the final outdoor leg starts at an unambiguous coordinate.
        following = position
        for index in range(len(steps) - 1, minimum_hops - 1, -1):
            edge = steps[index]
            approach = edge["from_map_id"]
            approach_position = positions.position(approach)
            if not _surface_edge(edge["type"], edge["direction"], edge["skill_id"], edge["criterion"],
                                 approach, edge["to_map_id"], approach_position, following):
                break
            if (unambiguous(approach, approach_position, destination_layer)
                    and client_route_access(steps[:index])):
                return (approach, approach_position["x"], approach_position["y"])
            following = approach_position
    entrance = steps[-1]
    if destination_layer == -1 and len(steps) - 1 >= minimum_hops and entrance.get("type") == 32:
        exterior_map = entrance["from_map_id"]
        exterior = positions.position(exterior_map)
        exterior_layer = (exterior or {}).get("world_map")
        if (exterior_map != source and exterior_layer not in {None, -1}
                and unambiguous(exterior_map, exterior, exterior_layer, exterior=True)
                and (exterior["x"], exterior["y"]) == (position["x"], position["y"])
                and client_route_access(steps[:-1])):
            # Confirm the street map, then plan the door from the player's
            # actual arrival zone. Travel only chooses world coordinates.
            return (exterior_map, exterior["x"], exterior["y"])
    if position and position.get("world_map") not in {None, -1, world}:
        # A long prefix in the departure world is not a useful autopilot
        # destination when the actual endpoint is on a different map layer.
        return None

    # An interior, ambiguous map or unverified requirement still needs an
    # explicit graph transition. Autopilot may handle the outdoor approach.

    candidates = []
    for index, edge in enumerate(steps, 1):
        target = edge["to_map_id"]
        position = positions.position(target)
        if (edge["from_map_id"] != source or not _surface_edge(edge["type"], edge["direction"], edge["skill_id"],
                edge["criterion"], source, target, previous, position)):
            break
        source, previous = target, position
        if index >= minimum_hops:
            candidates.append((target, position))
    return next(((ident, position["x"], position["y"]) for ident, position in reversed(candidates)
                 if unambiguous(ident, position, world)), None)


def route_access_requirements(route: dict[str, Any], snapshot: dict[str, Any] | None = None,
                              *, plan_quests: bool = False,
                              client_chooses_transport: bool = False) -> tuple[frozenset[int], frozenset[int]] | None:
    """Return needed weapons and, for quest planning only, unfinished quest gates."""
    from .quest_criteria import criterion_branches

    snapshot = snapshot or {}
    completed = {quest.get("quest_id") for quest in (snapshot.get("quests") or {}).get("completed") or ()}
    achievements = {entry.get("achievement_id")
                    for entry in (snapshot.get("achievements") or {}).get("completed") or ()}
    inventory = snapshot.get("inventory") or {}
    observed = inventory.get("observed") is True
    kamas = inventory.get("kamas") if observed else None
    equipped = {entry.get("gid") for entry in inventory.get("objects") or () if entry.get("position") == 1}
    quantities: dict[int, int] = {}
    if observed:
        for entry in inventory.get("objects") or ():
            gid, quantity = entry.get("gid"), entry.get("quantity")
            if type(gid) is int and type(quantity) is int and quantity > 0:
                quantities[gid] = quantities.get(gid, 0) + quantity
    energy = (snapshot.get("character") or {}).get("energy_points")
    ids = set()
    quests = set()
    for step in route.get("steps") or ():
        condition = str(step.get("criterion") or "").strip()
        if not condition:
            continue
        try:
            branches = criterion_branches(condition)
        except ValueError:
            return None
        supported = []
        for branch in branches:
            weapons = set()
            missing_quests = set()
            for predicate in branch:
                if match := re.fullmatch(r"POE(\d+),1", predicate):
                    weapons.add(int(match[1]))
                elif match := re.fullmatch(r"PO>(\d+),(\d+)", predicate):
                    if not observed or quantities.get(int(match[1]), 0) <= int(match[2]):
                        break
                elif match := re.fullmatch(r"(Qf=|OA=|PK>|CE>)(\d+)", predicate):
                    key, value = match[1], int(match[2])
                    if client_chooses_transport and step.get("type") == 32 and key in {"OA=", "PK>"}:
                        # The walking graph's ferry or portal can demand a
                        # badge or fare. Dofus chooses and validates its own
                        # transport when we submit a destination to /travel.
                        continue
                    if key == "Qf=" and plan_quests and value not in completed:
                        missing_quests.add(value)
                        continue
                    confirmed = (value in completed if key == "Qf=" else
                                 value in achievements if key == "OA=" else
                                 type(energy) is int and energy > value if key == "CE>" else
                                 type(kamas) is int and kamas > value)
                    if not confirmed:
                        break
                else:
                    break
            else:
                supported.append((weapons, missing_quests))
        if not supported:
            return None
        weapons, missing_quests = min(supported, key=lambda branch: (
            len(branch[1]), len(branch[0] - equipped), len(branch[0]), sorted(branch[0]), sorted(branch[1])))
        ids.update(weapons)
        quests.update(missing_quests)
    return frozenset(ids), frozenset(quests)


def route_access_weapons(route: dict[str, Any], snapshot: dict[str, Any] | None = None) -> frozenset[int] | None:
    access = route_access_requirements(route, snapshot)
    return access[0] if access is not None else None


def _active_quest_range_matches(criterion: str, quest_id: int, objective_id: int) -> bool:
    """Conservatively evaluate simple same-quest Qa/Qf/Qo expressions."""
    criterion = criterion.strip()
    token_re = re.compile(r"\s*(Qa=\d+|Qf=\d+|Qo[<>]\d+|[()&|])")
    tokens = []
    offset = 0
    while offset < len(criterion):
        match = token_re.match(criterion, offset)
        if not match:
            return False
        tokens.append(match.group(1)); offset = match.end()
    if not tokens:
        return False
    index = 0
    def atom():
        nonlocal index
        if index >= len(tokens):
            raise ValueError("incomplete criterion")
        token = tokens[index]; index += 1
        if token == "(":
            value = expression()
            if index >= len(tokens) or tokens[index] != ")":
                raise ValueError("unclosed criterion")
            index += 1
            return value
        if token.startswith(("Qa=", "Qf=")):
            if int(token[3:]) != quest_id:
                raise ValueError("other quest state is unknown")
            return token.startswith("Qa=")
        if token.startswith("Qo>"):
            return objective_id > int(token[3:])
        if token.startswith("Qo<"):
            return objective_id < int(token[3:])
        raise ValueError("unsupported criterion")
    def conjunction():
        nonlocal index
        value = atom()
        while index < len(tokens) and tokens[index] == "&":
            index += 1
            right = atom()
            value = value and right
        return value
    def expression():
        nonlocal index
        value = conjunction()
        while index < len(tokens) and tokens[index] == "|":
            index += 1
            right = conjunction()
            value = value or right
        return value
    try:
        answer = expression()
        return answer and index == len(tokens)
    except ValueError:
        return False


def active_quest_transition_branch(criterion: str, quest_id: int, objective_id: int) -> bool:
    """Prove an active-quest route through one fully known disjunct."""
    from .quest_criteria import criterion_branches

    try:
        branches = criterion_branches(criterion)
    except ValueError:
        return False
    for branch in branches:
        active = f"Qa={quest_id}"
        if active not in branch:
            continue
        bounds = [re.fullmatch(r"Qo([<>])(\d+)", token) for token in branch - {active}]
        if bounds and all(bound is not None and
                          (objective_id > int(bound[2]) if bound[1] == ">" else objective_id < int(bound[2]))
                          for bound in bounds):
            return True
    return False


@dataclass(frozen=True)
class RouteTransition:
    from_map_id: int
    from_zone_id: int
    to_map_id: int
    to_zone_id: int
    type: int
    direction: int
    skill_id: int
    criterion: str
    transition_map_id: int
    cell_id: int
    id: int

    def to_json(self) -> dict[str, int | str]:
        return {
            "from_map_id": self.from_map_id, "from_zone_id": self.from_zone_id,
            "to_map_id": self.to_map_id, "to_zone_id": self.to_zone_id,
            "type": self.type, "direction": self.direction, "skill_id": self.skill_id,
            "criterion": self.criterion, "transition_map_id": self.transition_map_id,
            "cell_id": self.cell_id, "id": self.id,
        }


class WorldRouteProvider:
    """Read explicit world transitions and find a minimum-map-hop route."""

    def __init__(self, path: str | Path | None = None):
        default = Path(__file__).resolve().parents[2] / "data" / "world" / "world-graph.json"
        self.path = Path(path or os.environ.get("DOFUS_WORLD_GRAPH") or default).expanduser()
        self._edges: dict[tuple[int, int], list[RouteTransition]] | None = None
        self._maps: dict[int, set[tuple[int, int]]] | None = None
        self._error: str | None = None
        self._load_lock = threading.RLock()
        self._route_lock = threading.RLock()
        # A regional job asks for many destinations from the same cell zone.
        # Cache at most two complete search trees to bound memory use.
        self._route_trees: OrderedDict[tuple, tuple[dict, dict]] = OrderedDict()

    def status(self) -> dict[str, Any]:
        try:
            self._load()
        except WorldGraphUnavailable as exc:
            return {"available": False, "source": str(self.path), "reason": str(exc)}
        return {"available": True, "source": str(self.path), "vertices": sum(len(v) for v in self._maps.values())}

    def route(self, source_map_id: int, target_map_id: int, source_zone_id: int | None = None,
              target_zone_id: int | None = None, *,
              excluded: frozenset[tuple[int, int, int, int]] = frozenset()) -> dict[str, Any]:
        self._load()
        assert self._edges is not None and self._maps is not None
        source_map_id, target_map_id = int(source_map_id), int(target_map_id)
        starts = self._vertices_for(source_map_id, source_zone_id)
        targets = set(self._vertices_for(target_map_id, target_zone_id))
        if not starts:
            raise ValueError(f"world graph has no vertex for source map {source_map_id}")
        if not targets:
            raise ValueError(f"world graph has no vertex for target map {target_map_id}")
        if set(starts) & targets:
            return {"source_map_id": source_map_id, "target_map_id": target_map_id, "steps": [], "hops": 0}

        # A shortcut with an unverified access condition can strand a player.
        # Minimize gated edges first, then minimize hops.
        key = (tuple(starts), excluded)
        with self._route_lock:
            tree = self._route_trees.get(key)
            if tree is None:
                queue = [(0, 0, vertex) for vertex in starts]
                heapq.heapify(queue)
                best = {vertex: (0, 0) for vertex in starts}
                previous: dict[tuple[int, int], tuple[tuple[int, int], RouteTransition] | None] = {vertex: None for vertex in starts}
                while queue:
                    conditions, hops, vertex = heapq.heappop(queue)
                    if best.get(vertex) != (conditions, hops):
                        continue
                    for transition in self._edges.get(vertex, ()):
                        if (transition.from_map_id, transition.to_map_id, transition.cell_id, transition.id) in excluded:
                            continue
                        next_vertex = (transition.to_map_id, transition.to_zone_id)
                        cost = (conditions + int(bool(transition.criterion.strip())), hops + 1)
                        if next_vertex in best and best[next_vertex] <= cost:
                            continue
                        best[next_vertex] = cost
                        previous[next_vertex] = (vertex, transition)
                        heapq.heappush(queue, (*cost, next_vertex))
                tree = (best, previous)
                self._route_trees[key] = tree
                if len(self._route_trees) > 2:
                    self._route_trees.popitem(last=False)
            else:
                self._route_trees.move_to_end(key)
        best, previous = tree
        reachable = [vertex for vertex in targets if vertex in best]
        if not reachable:
            raise ValueError(f"no route from map {source_map_id} to map {target_map_id}")
        end = min(reachable, key=lambda vertex: (*best[vertex], vertex))
        steps: list[RouteTransition] = []
        while previous[end] is not None:
            parent, transition = previous[end]  # type: ignore[misc]
            steps.append(transition)
            end = parent
        steps.reverse()
        return {"source_map_id": source_map_id, "target_map_id": target_map_id,
                "steps": [step.to_json() for step in steps], "hops": len(steps)}

    def hop_counts(self, source_map_id: int, targets: set[int]) -> dict[int, int]:
        """Find minimum hops to many maps in one search over the directed zone graph."""
        self._load()
        assert self._edges is not None and self._maps is not None
        starts = self._vertices_for(source_map_id, None)
        remaining = targets & self._maps.keys()
        seen = set(starts)
        queue = deque((vertex, 0) for vertex in starts)
        found = {}
        while queue and remaining:
            vertex, hops = queue.popleft()
            if vertex[0] in remaining:
                found[vertex[0]] = hops
                remaining.remove(vertex[0])
            for step in self._edges.get(vertex, ()):
                next_vertex = (step.to_map_id, step.to_zone_id)
                if next_vertex not in seen:
                    seen.add(next_vertex)
                    queue.append((next_vertex, hops + 1))
        return found

    def exit_cells(self, map_id: int) -> frozenset[int]:
        """Cells reserved for graph transitions, never harvest/use targets."""
        self._load()
        assert self._edges is not None
        return frozenset(
            step.cell_id for vertex, steps in self._edges.items() if vertex[0] == int(map_id)
            for step in steps if step.cell_id >= 0
        )

    def zones(self, map_id: int) -> set[int]:
        """Return graph zones for one map, preserving split-map topology."""
        self._load()
        assert self._maps is not None
        return {zone for _, zone in self._maps.get(int(map_id), set())}

    def surface_reachable(self, source: int, target: int, position) -> bool:
        self._load()
        assert self._edges is not None
        seen = set(self._vertices_for(source, None))
        remaining = deque(seen)
        while remaining:
            vertex = remaining.popleft()
            previous = position(vertex[0])
            for step in self._edges.get(vertex, ()):
                other = (step.to_map_id, step.to_zone_id)
                if other in seen or not _surface_edge(step.type, step.direction, step.skill_id, step.criterion,
                        step.from_map_id, step.to_map_id, previous, position(step.to_map_id)):
                    continue
                if step.to_map_id == target:
                    return True
                seen.add(other)
                remaining.append(other)
        return False

    def outgoing(self, map_id: int) -> list[RouteTransition]:
        """Return installed transitions originating on a map."""
        self._load()
        assert self._edges is not None
        return [step for vertex, steps in self._edges.items() if vertex[0] == int(map_id) for step in steps]

    def quest_objective_transitions(self, quest_id: int, objective_id: int) -> list[RouteTransition]:
        """Return interactive edges with an explicit matching quest/objective range.

        Only a literal conjunction is recognized. Other criterion syntax is
        deliberately not evaluated or treated as proof of availability.
        """
        self._load()
        assert self._edges is not None
        pattern = re.compile(r"\(\s*Qa\s*=\s*(\d+)\s*&\s*Qo\s*>\s*(\d+)\s*&\s*Qo\s*<\s*(\d+)\s*\)")
        matches = {}
        for transitions in self._edges.values():
            for transition in transitions:
                if transition.id <= 0 or transition.skill_id <= 0:
                    continue
                if (any(int(q) == int(quest_id) and int(low) < int(objective_id) < int(high)
                        for q, low, high in pattern.findall(transition.criterion))
                        and _active_quest_range_matches(transition.criterion, int(quest_id), int(objective_id))):
                    matches[(transition.from_map_id, transition.from_zone_id,
                             transition.to_map_id, transition.to_zone_id, transition.id)] = transition
        return list(matches.values())

    def _vertices_for(self, map_id: int, zone_id: int | None) -> list[tuple[int, int]]:
        assert self._maps is not None
        vertices = self._maps.get(map_id, set())
        if zone_id is not None:
            vertex = (map_id, int(zone_id))
            return [vertex] if vertex in vertices else []
        return sorted(vertices)

    def _load(self) -> None:
        with self._load_lock:
            self._load_locked()

    def _load_locked(self) -> None:
        if self._edges is not None:
            return
        if self._error is not None:
            raise WorldGraphUnavailable(self._error)
        if not self.path.is_file():
            self._error = f"world graph is not installed: {self.path}"
            raise WorldGraphUnavailable(self._error)
        try:
            raw_bytes = self.path.read_bytes()
        except OSError as exc:
            self._error = f"could not read world graph: {exc}"
            raise WorldGraphUnavailable(self._error) from exc
        if raw_bytes.startswith(b"version https://git-lfs.github.com/spec/"):
            self._error = "world graph is a Git-LFS pointer, not the exported graph data"
            raise WorldGraphUnavailable(self._error)
        try:
            raw = json.loads(raw_bytes)
            vertices = raw["m_vertices"]
            outgoing = raw["m_outgoingEdges"]
        except (ValueError, KeyError, TypeError) as exc:
            self._error = f"invalid world graph JSON: {exc}"
            raise WorldGraphUnavailable(self._error) from exc
        by_uid: dict[int, tuple[int, int]] = {}
        maps: dict[int, set[tuple[int, int]]] = {}
        for map_key, zones in vertices.items():
            for zone_key, vertex in zones.items():
                map_id = int(vertex.get("m_mapId", map_key))
                zone_id = int(vertex.get("m_zoneId", zone_key))
                by_uid[int(vertex["m_uid"])] = (map_id, zone_id)
                maps.setdefault(map_id, set()).add((map_id, zone_id))
        edges: dict[tuple[int, int], list[RouteTransition]] = {}
        for uid_key, outgoing_edge in outgoing.items():
            source = by_uid.get(int(uid_key))
            if source is None:
                continue
            for edge in outgoing_edge.get("m_edgeList", ()):
                target_data = edge.get("m_to", {})
                target = by_uid.get(int(target_data.get("m_uid", -1)))
                if target is None:
                    target = (int(target_data["m_mapId"]), int(target_data["m_zoneId"]))
                for item in edge.get("m_transitions", ()):
                    transition = RouteTransition(
                        source[0], source[1], target[0], target[1],
                        int(item.get("m_type", 0)), int(item.get("m_direction", 0)),
                        int(item.get("m_skillId", 0)), str(item.get("m_criterion", "")),
                        int(item.get("m_transitionMapId", 0)), int(item.get("m_cellId", -1)),
                        int(item.get("m_id", 0)),
                    )
                    edges.setdefault(source, []).append(transition)
        for values in edges.values():
            values.sort(key=lambda step: (step.to_map_id, step.to_zone_id, step.type, step.id))
        self._edges, self._maps = edges, maps
