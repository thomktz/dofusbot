"""Map-scoped obstacle facts from the passive protocol stream."""
from typing import Any


# Verified movement, obstacle update and destination from a live route replay.
# Guide: https://www.dofuspourlesnoobs.com/donjon-des-squelettes.html
PRESSURE_PASSAGES = {(82314497, 87032320): (99, 260)}


def observed_gate_states(result: dict[str, Any]) -> dict[int, tuple[bool, int]]:
    """Return the latest explicit obstacle states in the current map epoch."""
    states = {}
    current = False
    for event in result.get("map_events") or ():
        kind = event.get("kind")
        if kind in {"map_snapshot", "roleplay_map_invalidated"}:
            states.clear()
            current = kind == "map_snapshot" and event.get("map_id") == result.get("map_id")
        if current and kind in {"map_snapshot", "obstacle_update"}:
            for entry in event.get("obstacles") or ():
                cell, closed = entry.get("cell"), entry.get("closed")
                if type(cell) is int and 0 <= cell < 560 and type(closed) is bool:
                    states[cell] = (closed, int(event.get("offset", -1)))
    return states


def observed_pressure_gates(snapshot: dict, map_id: int, actor_id: int) -> set[tuple[int, int]]:
    """Learn a timed plate from a movement, matching gate state, and reclosure."""
    current = False
    closed = set()
    arrival = None
    state_cells = set()
    opened = {}
    learned = set()
    for event in snapshot.get("map_events") or ():
        kind = event.get("kind")
        if kind in {"map_snapshot", "roleplay_map_invalidated"}:
            current = kind == "map_snapshot" and event.get("map_id") == map_id
            arrival = None
            state_cells.clear()
            opened.clear()
            closed = {item.get("cell") for item in event.get("obstacles") or () if item.get("closed") is True}
        if not current:
            continue
        if kind == "movement":
            arrival = event.get("end_cell") if event.get("actor_id") == actor_id else None
            state_cells.clear()
        elif kind == "stated_update" and arrival is not None:
            state_cells = {item.get("cell") for item in event.get("elements") or () if item.get("state") == 1}
        elif kind == "interactive_used":
            arrival = None
            state_cells.clear()
        elif kind == "obstacle_update":
            for item in event.get("obstacles") or ():
                cell = item.get("cell")
                if type(cell) is not int or not 0 <= cell < 560:
                    continue
                if item.get("closed") is True:
                    closed.add(cell)
                    if cell in opened:
                        learned.add((opened.pop(cell), cell))
                elif item.get("closed") is False:
                    if cell in closed and cell in state_cells and type(arrival) is int and 0 <= arrival < 560 and cell != arrival:
                        opened[cell] = arrival
                    closed.discard(cell)
            arrival = None
            state_cells.clear()
    return learned


def roleplay_blocked(result: dict[str, Any]) -> set[int]:
    if (result.get("fight") or {}).get("active"):
        return set()
    blocked: set[int] = set()
    current = False
    for event in result.get("map_events") or ():
        if event.get("kind") == "roleplay_map_invalidated":
            current = False
            blocked.clear()
            continue
        if event.get("kind") == "map_snapshot":
            current = event.get("map_id") is not None and event.get("map_id") == result.get("map_id")
            blocked.clear()
        elif event.get("kind") == "obstacle_update":
            # Like Astra's set_map_obstacles, each event replaces the full
            # obstacle list; absent cells are no longer dynamically blocked.
            blocked.clear()
        else:
            continue
        if current:
            for obstacle in event.get("obstacles") or ():
                cell = obstacle.get("cell")
                if not isinstance(cell, int) or not 0 <= cell < 560:
                    continue
                if obstacle.get("closed") is True:
                    blocked.add(cell)
                elif obstacle.get("closed") is False:
                    blocked.discard(cell)
    return blocked
