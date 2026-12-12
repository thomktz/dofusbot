"""Confirmation barrier for engaging a role-play monster group."""
from __future__ import annotations

from dataclasses import dataclass, field
from time import monotonic
from typing import Any

from ..managed_transport import ManagedTransport
from .state import WorldState
from ..game.grid import Grid


def player_obscures_cell(state: WorldState, target_cell: int, *, aim_above: bool = False) -> bool:
    """Detect when a player sprite can intercept a click aimed at a cell.

    Cells provide anchors, not sprite hitboxes. A player in front of a
    near-aligned target can cover its click point.
    """
    grid = Grid()
    try:
        target_row, target_col = grid.rc(int(target_cell))
    except (TypeError, ValueError):
        return True
    target_x = target_col * 2 + target_row % 2
    cells = [state.character.get("cell")]
    cells.extend(actor.cell for actor in state.actors.values() if actor.kind == "player" and actor.alive)
    for cell in cells:
        if cell is None:
            continue
        try:
            row, col = grid.rc(int(cell))
        except (TypeError, ValueError):
            continue
        # A sprite click is raised half a cell, so the adjacent row behind
        # the target can also intercept it.
        if -int(aim_above) <= row - target_row <= 4 and abs((2 * col + row % 2) - target_x) <= 1:
            return True
    return False


def player_obscures_screen_point(state: WorldState, grid: Grid, point: tuple[float, float]) -> bool:
    """Check raised sprite targets against projected player bodies, including mounts."""
    cells = {state.character.get("cell"), *(actor.cell for actor in state.actors.values()
                                               if actor.kind == "player" and actor.alive)}
    for cell in cells:
        if type(cell) is not int or not 0 <= cell < grid.n_cells:
            continue
        x, y = grid.center(cell)
        if abs(point[0] - x) <= .6 * grid.cw and -.25 * grid.ch <= y - point[1] <= 5 * grid.ch:
            return True
    return False


def uncover_cell_step(state: WorldState, target_cell: int, *, excluded: set[int] | None = None,
                      transitions: frozenset[int] = frozenset(), aim_above: bool = False,
                      obscures=None) -> int | None:
    """Choose a nearby reachable cell that uncovers the target."""
    own = state.character.get("cell")
    if obscures is None:
        def obscures(current):
            return player_obscures_cell(current, target_cell, aim_above=aim_above)
    if not isinstance(own, int) or not obscures(state):
        return None
    grid = Grid()
    occupied = {target_cell, *(actor.cell for actor in state.actors.values() if actor.alive and actor.cell is not None)}
    edges = {cell for direction in ("left", "right", "top", "bottom") for cell in grid.edge_cells(direction)}
    blocked = {cell for cell, info in state.cells.items() if info.movable is not True or info.obstacle}
    blocked.update(edges | transitions)
    blocked.update(item.cell for item in state.interactives.values() if item.cell is not None)
    reachable = grid.reachable(own, 3, blocked | (set(range(560)) - state.cells.keys()), occupied)
    candidates = sorted((cell for cell in state.cells if 0 < grid.distance(own, cell) <= 3),
                        key=lambda cell: (grid.distance(own, cell), cell))
    for cell in candidates:
        if cell not in reachable or cell in (excluded or ()) or player_obscures_cell(state, cell):
            continue
        other = WorldState(character={**state.character, "cell": cell}, actors={
            ident: actor for ident, actor in state.actors.items()
            if ident != state.character.get("entity_id")})
        if not obscures(other):
            return cell
    return None


pack_obscured_by_player = player_obscures_cell
uncover_pack_step = uncover_cell_step


@dataclass
class PendingAttack:
    group_id: int
    source_map_id: int | None
    started_at: float = field(default_factory=monotonic)


def engagement_health(character: dict[str, Any], *, fight_hp_percent: int = 100) -> tuple[bool, str]:
    hp, hp_max = character.get("hp"), character.get("hp_max")
    if (type(hp) not in (int, float) or type(hp_max) not in (int, float)
            or not 0 <= hp <= hp_max or not 0 < hp_max < float("inf")):
        return False, "waiting for protocol-confirmed health before starting a fight"
    if fight_hp_percent < 100:
        if 100 * hp > fight_hp_percent * hp_max:
            return True, f"character health is protocol-confirmed above {fight_hp_percent}%"
        return False, f"wait for health above {fight_hp_percent}% ({int(hp)}/{int(hp_max)}) before initiating a fight"
    if hp < hp_max:
        return False, f"character is not at full health ({int(hp)}/{int(hp_max)}); wait for protocol-confirmed recovery before fighting"
    return True, "character health is protocol-confirmed at full"


class AttackExecutor:
    def __init__(self) -> None:
        self.pending: PendingAttack | None = None

    def status(self) -> dict[str, Any]:
        return {"state": "awaiting_fight_start", "group_id": self.pending.group_id} if self.pending else {"state": "idle"}

    def attack(self, state: WorldState, group_id: int, transport: ManagedTransport, *, fight_hp_percent: int = 100) -> None:
        if self.pending is not None:
            raise ValueError("previous monster attack is awaiting a fight-start confirmation")
        actor = state.actors.get(int(group_id))
        if actor is None or actor.kind != "monster_group" or not actor.alive or state.fight_phase != "out_of_fight":
            raise ValueError("target is not a live monster group on the current map")
        ready, reason = self.fight_readiness(state, fight_hp_percent=fight_hp_percent)
        if not ready:
            raise ValueError(reason)
        transport.attack_monster(int(group_id))
        self.pending = PendingAttack(int(group_id), state.map_id)

    @staticmethod
    def fight_readiness(state: WorldState, *, fight_hp_percent: int = 100) -> tuple[bool, str]:
        return engagement_health(state.character, fight_hp_percent=fight_hp_percent)

    def observe(self, state: WorldState) -> dict[str, Any] | None:
        if self.pending is None:
            return None
        pending = self.pending
        if state.fight_phase != "out_of_fight":
            self.pending = None
            return {"state": "confirmed", "kind": "attack", "group_id": pending.group_id,
                    "fight_map_id": state.map_id}
        if state.map_id != pending.source_map_id:
            self.pending = None
            return {"state": "cancelled", "kind": "attack", "group_id": pending.group_id,
                    "reason": "map changed before fight start"}
        return None

    def expire(self, timeout_s: float = 20.0) -> dict[str, Any] | None:
        if self.pending is None or monotonic() - self.pending.started_at < timeout_s:
            return None
        group_id = self.pending.group_id
        self.pending = None
        return {"state": "timed_out", "kind": "attack", "group_id": group_id}
