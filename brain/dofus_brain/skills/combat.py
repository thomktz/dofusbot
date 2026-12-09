"""Fight session + turn solver on the spell effect model.

FightSession lives for one fight: monster knowledge, cooldowns, active self buffs (range),
casts per turn/target, the once-per-fight strategy. TurnSolver searches, for every cell we
can reach, a self buff (optional) then up to `max_casts` casts within PA, and scores:

    score = expected damage after resistances (capped by HP) + kill bonus
          + control (push with collision, AP/MP removal)
          - friendly damage
          - danger: threat map of the cell we end on (enemies we kill this turn removed)
          - small move cost (+ approach pull when nothing can be hit)

It is deterministic and fast (no LLM). The skill re-plans after every action.
"""
from __future__ import annotations

import itertools
import time
from dataclasses import dataclass, field, replace

from ..game.grid import Grid
from ..game.state import Fighter, FightState
from .spellmodel import CastValue, SpellModel, SURVIVAL_BEACON_MONSTER_ID, can_target, evaluate_cast, zone_cells
from .threat import MonsterBook, ThreatMap


def observed_spell_history(events: list[dict], actor_id: int, spells: list[SpellModel]) -> tuple[dict, dict]:
    """Rebuild our cast counts from decoded fight events, including manual casts.

    Context creation resets history. A turn marker resets only the turn counts;
    fight counts survive opponent turns. Events without a confirmed source or
    recognized spell are ignored rather than guessed.
    """
    keys = {s.spell_id: s.tracking_key for s in spells if s.spell_id is not None}
    fight: dict[str, int] = {}
    turn: dict[str, int] = {}
    active_actor = None
    for event in events:
        kind = event.get("kind")
        if kind == "context_creation":
            fight.clear(); turn.clear(); active_actor = None
        elif kind == "turn_marker":
            active_actor = event.get("actor_id")
            turn.clear()
        elif kind == "spell_cast" and event.get("source_id") == actor_id:
            key = keys.get(event.get("spell_id"))
            if key is not None:
                fight[key] = fight.get(key, 0) + 1
                if active_actor == actor_id:
                    turn[key] = turn.get(key, 0) + 1
    return turn, fight


def observed_turn_start(events: list[dict], actor_id: int) -> int | None:
    """Return the protocol-confirmed cell at the current player's turn start."""
    cell = start = None
    owner = None
    for event in events:
        kind = event.get("kind")
        if kind == "context_creation":
            cell = start = owner = None
        elif kind == "fighter_dispositions":
            for item in event.get("dispositions") or []:
                if item.get("actor_id") == actor_id and item.get("cell") is not None:
                    cell = int(item["cell"])
        elif kind == "movement" and event.get("actor_id") == actor_id and event.get("end_cell") is not None:
            cell = int(event["end_cell"])
        elif kind in {"slide", "teleport"} and event.get("target_id") == actor_id and event.get("end_cell") is not None:
            cell = int(event["end_cell"])
        elif kind == "turn_marker":
            owner = event.get("actor_id")
            start = cell if owner == actor_id else None
        elif kind == "turn_end" and owner == actor_id:
            start = None
    return start


def observed_challenge_history(events: list[dict], actor_id: int, grid: Grid) -> dict:
    """Reconstruct movement, damage focus and kills from ordered fight events.

    Unknown movement paths are represented as None, so we never pretend to
    know whether Zombie has been met after an incomplete capture.
    """
    owner = None
    walked: int | None = None
    focus = None
    complete = False
    killed_turn: list[int] = []
    killed_cells: list[int] = []
    attacked_turn: set[int] = set()
    positions: dict[int, int] = {}
    turn_positions: dict[int, int] = {}
    hurt_by: set[int] = set()
    for event in events:
        kind = event.get("kind")
        if kind == "context_creation":
            owner = focus = walked = None
            killed_turn.clear(); killed_cells.clear(); attacked_turn.clear(); positions.clear(); turn_positions.clear(); hurt_by.clear()
            complete = event.get("context") == 1
        elif kind == "turn_marker":
            owner = event.get("actor_id")
            walked = 0 if owner == actor_id else None
            turn_positions = dict(positions) if owner == actor_id else {}
            killed_turn.clear(); killed_cells.clear(); attacked_turn.clear()
        elif kind == "fighter_dispositions":
            for item in event.get("dispositions") or []:
                if item.get("actor_id") is not None and item.get("cell") is not None:
                    positions[int(item["actor_id"])] = int(item["cell"])
        elif kind == "fighter_show":
            fighter = event.get("fighter") or {}
            ident = event.get("actor_id", fighter.get("id"))
            cell = event.get("cell", fighter.get("cell"))
            if ident is not None and cell is not None:
                positions[int(ident)] = int(cell)
        elif kind == "movement":
            if event.get("actor_id") is not None and event.get("end_cell") is not None:
                positions[int(event["actor_id"])] = int(event["end_cell"])
            if owner != actor_id or event.get("actor_id") != actor_id:
                continue
            path = event.get("path_cells") or []
            if walked is not None and len(path) >= 2 and all(grid.is_valid(int(c)) for c in path):
                walked += sum(grid.distance(int(a), int(b)) for a, b in zip(path, path[1:]))
            else:
                walked = None
        elif kind in {"slide", "teleport"} and event.get("target_id") is not None and event.get("end_cell") is not None:
            positions[int(event["target_id"])] = int(event["end_cell"])
        elif kind == "hp_loss" and (event.get("hp_loss") or 0) > 0:
            source, target = event.get("source_id"), event.get("target_id")
            if source == actor_id and target is not None and target != actor_id and focus is None:
                focus = int(target)
            if owner == actor_id and source == actor_id and target is not None and target != actor_id:
                attacked_turn.add(int(target))
            if target == actor_id and source is not None and source != actor_id:
                hurt_by.add(int(source))
        elif kind == "death":
            dead = event.get("dead_id")
            if dead is not None:
                if owner == actor_id and event.get("source_id") == actor_id:
                    killed_turn.append(int(dead))
                    if int(dead) in positions:
                        killed_cells.append(positions[int(dead)])
                if focus == dead:
                    focus = None
    return {"walked": walked, "focus": focus, "killed_turn": killed_turn, "hurt_by": hurt_by,
            "killed_cells": killed_cells, "attacked_turn": attacked_turn, "complete": complete,
            "turn_positions": turn_positions, "positions": positions, "actor_id": actor_id}

WEIGHTS = {"kill": 25.0, "ap": 5.0, "mp": 4.0, "push_cell": 1.5, "friendly": 2.0, "threat": 1.0,
           "move": 0.05, "approach": 0.5, "focus": 1.5,
           # a "situational" spell (Flèche de Barrage) hitting one far enemy loses this much,
           # so the all-direction ranged spell (Flèche Glacée) is the default attack
           "situational": 15.0, "close": 2.0,
           # When two destinations expose the Cra to the same verified
           # threat, preserve range instead of taking an arbitrary cell.
           # This is deliberately small: actual expected damage always wins.
           "standoff": 0.04}


def challenge_spell_cost(challenges: list[dict], casts: list["PlannedCast"],
                         used_turn: dict, used_fight: dict, reward: str = "auto", *,
                         fight: FightState | None = None, grid: Grid | None = None,
                         source_cell: int | None = None, dead: set[str] | None = None,
                         spellbook: list[SpellModel] | None = None, history: dict | None = None,
                         blocked: set[int] | None = None, available_pa: int | None = None,
                         maximum_pa: int | None = None) -> float:
    """Soft cost for breaking supported live challenges, following ScoredHeuristic.

    Unknown challenges are deliberately ignored. Counts are the local action
    ledger, so mid-fight attachment cannot reconstruct earlier manual casts.
    The server's challenge result remains authoritative.
    """
    counts: dict[str, int] = {}
    for cast in casts:
        key = cast.spell.tracking_key
        counts[key] = counts.get(key, 0) + 1
    cost = 0.0
    history = history or {}
    for challenge in challenges:
        if challenge.get("state") != 2 or challenge.get("success") is not None:
            continue
        name = str(challenge.get("name") or "").casefold()
        if name == "versatile":
            broken = any(used_turn.get(k, 0) + n > 1 for k, n in counts.items())
        elif name in {"économe", "econome"}:
            broken = any(used_fight.get(k, 0) + n > 1 for k, n in counts.items())
        elif name in {"élitiste", "elitiste", "imprévisible", "imprevisible"}:
            targets = {str(t["actor_id"]) for t in challenge.get("targets", []) if t.get("actor_id") is not None}
            # Missing target packets provide no grounds for constraining a shot.
            if not targets:
                continue
            hit = {str(fid) for cast in casts if cast.value for fid, damage in cast.value.damage.items() if damage > 0}
            broken = bool(hit - targets)
        elif name in {"tueur en vue", "tueur à vue", "tueur a vue"} and fight is not None and grid is not None and source_cell is not None:
            enemies = [f for f in fight.enemies() if f.cell is not None and (f.hp is None or f.hp > 0)]
            if not enemies:
                continue
            target_ids = {str(t["actor_id"]) for t in challenge.get("targets", []) if t.get("actor_id") is not None}
            positions = (history.get("positions") if history.get("killed_turn") else history.get("turn_positions")) or {}
            origin = positions.get(history.get("actor_id"))
            # For Tueur à vue, proximity is fixed at turn start; never infer it
            # from the player's new cell after walking.
            if not target_ids and name != "tueur en vue" and (origin is None or any(int(e.id) not in positions for e in enemies if str(e.id).lstrip('-').isdigit())):
                continue
            def distance(e):
                pos = positions.get(int(e.id)) if str(e.id).lstrip('-').isdigit() else None
                return grid.distance(int(origin), int(pos)) if origin is not None and pos is not None else grid.distance(source_cell, int(e.cell))
            nearest = min(distance(e) for e in enemies) if not target_ids else None
            allowed = target_ids or {str(e.id) for e in enemies if distance(e) == nearest}
            hit = {str(fid) for cast in casts if cast.value for fid, damage in cast.value.damage.items() if damage > 0}
            broken = bool(hit - allowed)
        elif name in {"premier", "dernier", "tueur à gages", "tueur a gages"} and fight is not None:
            targets = {str(t["actor_id"]) for t in challenge.get("targets", []) if t.get("actor_id") is not None}
            if not targets:
                continue
            killed = {str(fid) for fid in (dead or set())}
            alive = {str(e.id) for e in fight.enemies() if e.hp is None or e.hp > 0}
            if name == "dernier":
                broken = bool(killed & targets and alive - killed - targets)
            else:
                broken = bool(killed - targets and alive & targets and not killed & targets)
        elif name in {"élémentaire", "elementaire"} and spellbook is not None:
            spells_used = [s for s in spellbook if used_fight.get(s.tracking_key, 0)] + [c.spell for c in casts]
            elements = {e.element for s in spells_used for e in s.effects if e.kind == "damage" and e.element}
            broken = len(elements) > 1
        elif name in {"cruel", "ordonné", "ordonne"} and fight is not None:
            killed = {str(fid) for fid in (dead or set())}
            living = [e for e in fight.enemies() if e.hp is None or e.hp > 0]
            # Multiple simultaneous deaths have no verified ordering.
            if len(killed) != 1 or not living or any(e.characteristics.get("level") is None for e in living):
                continue
            victim = next((e for e in living if str(e.id) in killed), None)
            if victim is None:
                continue
            others = [e for e in living if str(e.id) not in killed]
            level = victim.characteristics["level"]
            broken = any((e.characteristics["level"] < level if name == "cruel" else e.characteristics["level"] > level) for e in others)
        elif name == "focus" and fight is not None:
            live = {str(e.id) for e in fight.enemies() if e.hp is None or e.hp > 0}
            hit = {str(fid) for cast in casts if cast.value for fid, damage in cast.value.damage.items() if damage > 0} & live
            target = str(history.get("focus")) if history.get("focus") is not None else None
            broken = bool(hit - {target}) if target in live else len(hit) > 1
        elif name == "doume" and fight is not None:
            live = {str(e.id) for e in fight.enemies() if e.hp is None or e.hp > 0}
            killed = {str(fid) for fid in (dead or set())}
            broken = bool(killed and live - killed)
        elif name in {"mains propres", "infatigable"} and fight is not None:
            if name == "infatigable" and (available_pa is None or maximum_pa is None):
                continue
            hp = {str(e.id): float(e.hp) for e in fight.enemies() if e.hp is not None}
            remaining_pa = available_pa
            broken = False
            for cast in casts:
                if remaining_pa is not None:
                    remaining_pa -= cast.spell.pa
                if cast.value is None:
                    continue
                for fid, damage in cast.value.damage.items():
                    fid = str(fid)
                    if fid not in hp or hp[fid] <= 0:
                        continue
                    direct = cast.value.direct_damage.get(fid, 0.0)
                    if name == "mains propres" and direct >= hp[fid]:
                        broken = True
                    hp[fid] -= damage
                    if name == "infatigable" and hp[fid] <= 0 and remaining_pa < maximum_pa / 2:
                        broken = True
        elif name == "blitzkrieg" and fight is not None:
            live = {str(e.id) for e in fight.enemies() if e.hp is None or e.hp > 0}
            hit = ({str(fid) for cast in casts if cast.value for fid, damage in cast.value.damage.items() if damage > 0}
                   | {str(fid) for fid in history.get("attacked_turn", set())})
            broken = bool(hit & live - {str(fid) for fid in (dead or set())})
        elif name in {"deux pour le prix d'un", "deux pour le prix d’un"}:
            killed_count = len(history.get("killed_turn", [])) + len(dead or set())
            broken = killed_count not in (0, 2)
        elif name in {"j'en ai fait un pin's", "j’en ai fait un pin’s"} and fight is not None and grid is not None and blocked is not None:
            victims = [e for e in fight.enemies() if str(e.id) in {str(fid) for fid in (dead or set())}]
            if any(v.cell is None for v in victims):
                continue
            broken = any(len(grid.neighbours(int(v.cell))) == 4 and not any(c in blocked for c in grid.neighbours(int(v.cell))) for v in victims)
        elif name in {"légitime défense", "legitime defense"} and fight is not None:
            if not history.get("complete"):
                continue
            hurt_by = {str(fid) for fid in history.get("hurt_by", set())}
            hit = {str(fid) for cast in casts if cast.value for fid, damage in cast.value.damage.items() if damage > 0}
            broken = bool(hit - hurt_by)
        else:
            continue
        if broken:
            field = "drop_bonus" if reward == "drop" else "xp_bonus"
            bonus = max(0, min(250, int(challenge.get(field) or 0)))
            cost += 15.0 + bonus * 0.25
    return cost


def challenge_position_cost(challenges: list[dict], cell: int, enemies: list[Fighter],
                            grid: Grid, reward: str = "auto", *, blocked: set[int] | None = None,
                            los_blocked: set[int] | None = None, turn_start: int | None = None,
                            walked: int | None = None, planned_walk: int = 0, available_pm: int | None = None,
                            turn_number: int | None = None, killed_cells: list[int] | None = None) -> float:
    """Cost of violating a supported end-of-turn position condition."""
    cells = [e.cell for e in enemies if e.cell is not None and (e.hp is None or e.hp > 0)]
    # Live recordings show Zombie/Nomade are checked even when the final
    # attack ends the fight. Other positional challenges retain their usual
    # end-of-turn check only while enemies remain.
    adjacent = any(grid.distance(cell, target) == 1 for target in cells)
    cost = 0.0
    for challenge in challenges:
        if challenge.get("state") != 2 or challenge.get("success") is not None:
            continue
        name = str(challenge.get("name") or "").casefold()
        if not cells and name not in {"zombie", "nomade"}:
            continue
        broken = (name == "prudent" and adjacent) or (name == "hardi" and not adjacent)
        if name == "statue" and turn_start is not None:
            broken = cell != turn_start
        elif name == "zombie" and walked is not None:
            broken = walked + planned_walk != 1
        elif name == "nomade" and available_pm is not None:
            broken = planned_walk < available_pm
        elif name in {"suis-moi je te fuis, fuis-moi je te suis", "suis-moi je te fuis fuis-moi je te suis"} and turn_number:
            broken = adjacent if turn_number % 2 else not adjacent
        elif name in {"conquérant", "conquerant"} and killed_cells:
            broken = cell not in killed_cells
        if name in {"pas vu pas pris", "en ligne de mire"} and los_blocked is not None:
            los = any(grid.has_los(cell, target, (los_blocked | set(cells)) - {cell, target}) for target in cells)
            broken = los if name == "pas vu pas pris" else not los
        elif name == "raser les murs" and blocked is not None:
            neighbours = grid.neighbours(cell)
            broken = len(neighbours) == 4 and not any(n in blocked for n in neighbours)
        if broken:
            field = "drop_bonus" if reward == "drop" else "xp_bonus"
            cost += 15.0 + max(0, min(250, int(challenge.get(field) or 0))) * 0.25
    return cost


def _position_penalty(cost: float, danger: float, hp: int | None, cast_score: float) -> float:
    """Value a challenge without preferring it over an imminent knockout."""
    if hp is None:
        cap = 5.0  # Unknown health is not proof we can absorb damage.
    else:
        cap = max(5.0, min(25.0, max(0.0, hp - danger) * .1))
    return min(cost, max(cap, cast_score * .6))


@dataclass
class PlannedCast:
    spell: SpellModel
    target_cell: int
    target_id: str          # main target (or "" for a self buff / empty cell)
    damage: float
    value: CastValue | None = None


@dataclass
class TurnPlan:
    move_to: int | None
    casts: list[PlannedCast] = field(default_factory=list)
    move_after: int | None = None
    score: float = 0.0
    why: str = ""
    end_cell: int | None = None
    danger: float = 0.0


def live_cast_target_valid(grid: Grid, cast: PlannedCast, me: Fighter, fighters: list[Fighter]) -> bool:
    """Validate enemy shots and explicitly modelled self-buffs separately."""
    if me.cell is None:
        return False
    if cast.spell.survival_beacon:
        return not cast.target_id and not any(
            fighter.cell == cast.target_cell and (fighter.hp is None or fighter.hp > 0) for fighter in fighters)
    if not cast.spell.offensive:
        return (not cast.target_id and int(cast.target_cell) == int(me.cell)
                and (cast.spell.range_buff > 0 or cast.spell.min_range_buff > 0))
    target = next((fighter for fighter in fighters
                   if str(fighter.id) == str(cast.target_id) and fighter.team == "enemy"
                   and (fighter.hp is None or fighter.hp > 0)), None)
    if cast.target_id and (target is None or target.cell is None or int(target.cell) != int(cast.target_cell)):
        return False
    area = zone_cells(grid, int(me.cell), int(cast.target_cell), cast.spell.zone)
    return any(fighter.team == "enemy" and (fighter.hp is None or fighter.hp > 0)
               and fighter.cell in area for fighter in fighters)


class TurnSolver:
    def __init__(self, grid: Grid, spells: list[SpellModel], role: str = "ranged", book: MonsterBook | None = None,
                 level: int = 1, weights: dict | None = None, max_casts: int = 3, options_per_spell: int = 6,
                 shot_first: bool = False, challenge_spellbook: list[SpellModel] | None = None,
                 planning_budget: float | None = None):
        self.grid = grid
        self.spells = spells
        self.challenge_spellbook = challenge_spellbook if challenge_spellbook is not None else spells
        self.role = role
        self.book = book or MonsterBook()
        self.level = level
        self.w = {**WEIGHTS, **(weights or {})}
        self.max_casts = max_casts
        self.options_per_spell = options_per_spell
        self.shot_first = shot_first
        self.planning_budget = planning_budget

    @staticmethod
    def _apply_hit_exchange(value: CastValue, caster: Fighter, fighters: list[Fighter]) -> bool:
        exchanges = [fighter for fighter in fighters if fighter.characteristics.get("swap_on_damage")
                     and fighter.cell is not None and value.damage.get(fighter.id, 0) > 0]
        if not exchanges:
            return True
        # A chain's wire order depends on the encounter. One reactive swap
        # has a determinate landing cell and can be evaluated before input.
        if len(exchanges) != 1 or value.caster_to is not None or caster.cell is None:
            return False
        target = exchanges[0]
        value.caster_to = value.pushed_to.get(target.id, target.cell)
        value.pushed_to[target.id] = caster.cell
        return True

     # -- cast options from one cell
    def _options(self, me: Fighter, cell: int, fight: FightState, blocked: set[int], occupied: set[int],
                 range_bonus: int, refused: set, usable: list[SpellModel], min_bonus: int = 0,
                 focus: str | None = None) -> list[PlannedCast]:
        caster = Fighter(me.id, me.name, me.team, True, cell, me.hp, me.hp_max,
                         characteristics=me.characteristics)
        fighters = [caster if f.is_self else f for f in fight.fighters]
        enemies = [f for f in fighters if f.team == "enemy" and f.cell is not None and (f.hp is None or f.hp > 0)]
        priority_ids = {f.id for f in enemies if focus and focus.casefold() in f.name.casefold()}
        sight_walls = set(fight.los_blocked_cells) if fight.los_blocked_cells is not None else set(blocked)
        blockers = sight_walls | {f.cell for f in fighters if f.cell is not None and not f.is_self}
        occ = {f.cell for f in fighters if f.cell is not None and not f.is_self}
        targetable = set(fight.targetable_cells) if fight.targetable_cells is not None else None
        out = []
        for sp in usable:
            if not sp.offensive:
                continue
            cand: set[int] = set()
            for e in enemies:
                cand.add(e.cell)  # type: ignore[arg-type]
                if sp.zone.size > 0:
                    cand |= {c for c in range(self.grid.n_cells)
                             if self.grid.distance(c, e.cell) <= sp.zone.size}  # type: ignore[arg-type]
            opts = []
            for t in cand:
                if targetable is not None and t not in targetable:
                    continue
                if (sp.name, t) in refused or not can_target(self.grid, sp, cell, t, blockers, occ, range_bonus, min_bonus,
                                                             int(me.characteristics.get("range", 0))):
                    continue
                v = evaluate_cast(self.grid, sp, caster, t, fighters, blocked, self.book.resist, self.level)
                if not self._apply_hit_exchange(v, caster, fighters):
                    continue
                if not v.damage and not v.ap_removed and not v.mp_removed and not v.pushed_to and v.caster_to is None:
                    continue
                main = next((f.id for f in fighters if f.cell == t), "")
                opts.append(PlannedCast(sp, t, main, v.total_enemy_damage(), v))
            opts.sort(key=lambda o: -(o.damage + self.w["mp"] * sum(o.value.mp_removed.values())
                                      + (self.w["focus"] - 1) * sum(o.value.damage.get(actor, 0)
                                                                   for actor in priority_ids)))
            out += opts[: self.options_per_spell]
        return out

    def _simulate_displacement_sequence(self, seq: list[PlannedCast], fight: FightState, me_cell: int,
                                        blocked: set[int], range_bonus: int, min_bonus: int,
                                        refused: set) -> list[PlannedCast] | None:
        """Re-evaluate each cast against the positions left by prior casts."""
        fighters = [replace(f, cell=me_cell) if f.is_self else replace(f) for f in fight.fighters]
        caster = next((f for f in fighters if f.is_self), None)
        if caster is None:
            return None
        result = []
        for original in seq:
            target = next((f for f in fighters if f.id == original.target_id), None) if original.target_id else None
            if original.target_id and (target is None or target.cell is None or (target.hp is not None and target.hp <= 0)):
                return None
            destination = int(target.cell) if target is not None else int(original.target_cell)
            if fight.targetable_cells is not None and destination not in fight.targetable_cells:
                return None
            occupied = {f.cell for f in fighters if f.cell is not None and not f.is_self and (f.hp is None or f.hp > 0)}
            sight = set(fight.los_blocked_cells) if fight.los_blocked_cells is not None else set(blocked)
            if ((original.spell.name, destination) in refused or caster.cell is None
                    or not can_target(self.grid, original.spell, caster.cell, destination, sight | occupied, occupied,
                                      range_bonus, min_bonus, int(caster.characteristics.get("range", 0)))):
                return None
            value = evaluate_cast(self.grid, original.spell, caster, destination, fighters, blocked,
                                  self.book.resist, self.level)
            if not self._apply_hit_exchange(value, caster, fighters):
                return None
            result.append(PlannedCast(original.spell, destination, original.target_id,
                                      value.total_enemy_damage(), value))
            for fighter in fighters:
                if fighter.hp is not None and fighter.id in value.damage:
                    fighter.hp = max(0, fighter.hp - value.damage[fighter.id])
                if fighter.id in value.pushed_to and (fighter.hp is None or fighter.hp > 0):
                    fighter.cell = value.pushed_to[fighter.id]
            if value.caster_to is not None:
                caster.cell = value.caster_to
        return result

    def _score(self, seq: list[PlannedCast], fight: FightState, me_cell: int, focus: str | None,
               *, preserve_order: bool = False) -> tuple[float, set[str], list[PlannedCast]]:
        hp: dict[str, float] = {f.id: float(f.hp) if f.hp is not None else 1e9 for f in fight.fighters}
        names = {f.id: f.name for f in fight.fighters}
        cells = {f.id: f.cell for f in fight.fighters}
        priority = [f for f in fight.enemies() if focus and focus.casefold() in f.name.casefold()]
        boss = priority[0] if len(priority) == 1 else None
        nearby_harm = {f.id: f.characteristics["effect_radius"] for f in fight.enemies()
                       if f.characteristics.get("near_priority_target") is False
                       and type(f.characteristics.get("effect_radius")) is int}
        dead: set[str] = set()
        score = 0.0
        ordered = list(seq) if preserve_order else sorted(seq, key=lambda c: min((hp.get(i, 1e9) for i in (c.value.damage if c.value else {})), default=1e9))
        for c in ordered:
            v = c.value
            if v is None:
                continue
            gained = 0.0
            for fid, dmg in v.damage.items():
                if fid in dead:
                    gained -= 1.0
                    continue
                dealt = min(dmg, hp[fid])
                hp[fid] -= dealt
                g = dealt + (self.w["kill"] if hp[fid] <= 0 else 0.0)
                if hp[fid] <= 0:
                    dead.add(fid)
                if focus and focus.casefold() in (names.get(fid) or "").casefold():
                    g *= self.w["focus"]
                if boss is not None and boss.id not in dead and fid in nearby_harm:
                    old_cell, boss_cell = cells.get(fid), cells.get(boss.id)
                    if (dealt > 0 and old_cell is not None and boss_cell is not None
                            and self.grid.distance(old_cell, boss_cell) <= nearby_harm[fid]):
                        # The hit can heal or shield the objective before
                        # the swap changes either fighter's position.
                        gained -= self.w["focus"] * 0.25 * (boss.hp_max or 100)
                gained += g
            gained += self.w["ap"] * sum(n for i, n in v.ap_removed.items() if i not in dead)
            gained += self.w["mp"] * sum(n for i, n in v.mp_removed.items() if i not in dead)
            for fid, to in v.pushed_to.items():
                if fid not in dead and cells.get(fid) is not None:
                    gained += self.w["push_cell"] * max(0, self.grid.distance(to, me_cell) - self.grid.distance(cells[fid], me_cell))
            gained -= self.w["friendly"] * v.friendly
            if getattr(c.spell, "use", "any") == "situational":
                hit = [fid for fid, dmg in v.damage.items() if dmg > 0]
                close = self.w["close"]
                pushed_close = any(cells.get(fid) is not None and self.grid.distance(cells[fid], me_cell) <= close
                                   and self.grid.distance(to, me_cell) > self.grid.distance(cells[fid], me_cell)
                                   for fid, to in v.pushed_to.items())
                if len(hit) < 2 and not pushed_close:
                    gained -= self.w["situational"]
            score += gained
            cells.update(v.pushed_to)
            if v.caster_to is not None:
                me_cell = v.caster_to
        if boss is not None and boss.id not in dead:
            boss_end = cells.get(boss.id)
            for fighter in fight.enemies():
                desired = fighter.characteristics.get("near_priority_target")
                radius = fighter.characteristics.get("effect_radius")
                end = cells.get(fighter.id)
                if (desired is None or type(radius) is not int or fighter.id in dead
                        or fighter.cell is None or end is None or boss.cell is None or boss_end is None):
                    continue
                before_dist = self.grid.distance(fighter.cell, boss.cell)
                after_dist = self.grid.distance(end, boss_end)
                # Put the effect across its threshold, with partial credit
                # for moving it closer to that threshold in stages.
                before_gap = max(0, before_dist - radius if desired else radius + 1 - before_dist)
                after_gap = max(0, after_dist - radius if desired else radius + 1 - after_dist)
                score += 60 * (min(before_gap, radius) - min(after_gap, radius))
        return score, dead, ordered

    def plan(self, fight: FightState, pa: int, pm: int, *, refused: set = frozenset(), refused_moves=(), used: dict | None = None,
             per_target_used: dict | None = None, range_bonus: int = 0, min_range_bonus: int = 0,
             focus: str | None = None, style: str = "aggressive", challenges: list[dict] | None = None,
             used_fight: dict | None = None, challenge_reward: str = "auto",
             challenge_used_turn: dict | None = None, challenge_turn_start: int | None = None,
             challenge_history: dict | None = None, challenge_turn_number: int | None = None) -> TurnPlan:
        me = fight.me()
        deadline = time.monotonic() + self.planning_budget if self.planning_budget is not None else float("inf")
        if me is None or me.cell is None:
            return TurnPlan(None, why="own fighter not found")
        used = used or {}
        used_fight = used_fight or {}
        challenges = challenges or []
        challenge_history = challenge_history or {}
        challenge_used_turn = used if challenge_used_turn is None else challenge_used_turn
        per_target_used = per_target_used or {}
        enemies = [e for e in fight.enemies() if e.cell is not None]
        priority_ids = {e.id for e in enemies if focus and focus.casefold() in e.name.casefold()}
        # A fighter whose team has not yet been decoded may be a summoned
        # enemy. It must not be targeted as an enemy, but can still tackle.
        unknown_tacklers = {int(f.cell) for f in fight.fighters
                            if f.cell is not None and not f.is_self and f.team == "unknown"}
        occupied = {f.cell for f in fight.fighters if f.cell is not None and not f.is_self}
        blocked = set(fight.blocked_cells)
        sight = set(fight.los_blocked_cells) if fight.los_blocked_cells is not None else blocked
        wounded = me.hp is not None and me.hp_max is not None and 0 < me.hp <= .65 * me.hp_max
        beacons = {f.cell for f in fight.fighters if f.team == "ally" and f.cell is not None
                   and f.characteristics.get("monster_id") == SURVIVAL_BEACON_MONSTER_ID
                   and (f.hp is None or f.hp > 0)}
        reach = self.grid.reachable(me.cell, max(0, pm), blocked, occupied,
                                    tacklers={int(e.cell) for e in enemies if e.cell is not None} | unknown_tacklers)
        reach = {cell: steps for cell, steps in reach.items() if not steps or cell not in refused_moves}
        threat_cache: dict[tuple, tuple[set[int], ThreatMap]] = {}

        def threats(living: list[Fighter], blockers: set[int], destinations) -> ThreatMap:
            key = (tuple((enemy.id, enemy.cell) for enemy in living), frozenset(blockers))
            if key not in threat_cache:
                threat_cache[key] = (set(), ThreatMap({}, {}))
            seen, cached = threat_cache[key]
            missing = set(destinations) - seen
            if missing:
                new = ThreatMap.build(self.grid, living, blocked, blockers, self.book, sorted(missing),
                                      los_blocked=fight.los_blocked_cells, player=me)
                seen.update(missing)
                cached.danger.update(new.danger)
                for enemy_id, damage in new.by_enemy.items():
                    cached.by_enemy.setdefault(enemy_id, {}).update(damage)
            return cached

        threat = threats(enemies, occupied, reach)
        active_names = {str(c.get("name") or "").casefold() for c in challenges
                        if c.get("state") == 2 and c.get("success") is None}
        walked = challenge_history.get("walked")
        # A healthy ranged fighter can afford a one-cell turn. Cap the
        # actual walk in both halves of the plan so a safe multi-cell route
        # cannot beat Zombie simply by opening a higher-damage shot.
        zombie_budget = None
        if "zombie" in active_names and walked in (0, 1) and me.hp is not None:
            remaining = 1 - walked
            if any(steps == remaining and threat[cell] * 2 < me.hp for cell, steps in reach.items()):
                zombie_budget = remaining
                reach = {cell: steps for cell, steps in reach.items() if steps <= remaining}
        tw = self.w["threat"] * (2.0 if style == "defensive" else 1.0)
        if any(str(c.get("name") or "").casefold() == "intouchable" and c.get("state") == 2
               and c.get("success") is None for c in challenges):
            tw *= 1.5
        usable = [s for s in self.spells if used.get(s.tracking_key, 0) < s.per_turn]
        buffs = [s for s in usable if s.range_buff > 0 and s.pa <= pa and (s.name, me.cell) not in refused]
        max_r = max((s.targeting.max_range for s in usable if s.offensive), default=1)

        # A human ranged player takes a clean shot that is available *now*
        # before using MP.  Moving first was the reason the old global search
        # could walk past a target or burn a turn on a less useful setup cell.
        # We still consider a same-cell range buff when it is what enables the
        # shot.  If there is no current shot, retain the exhaustive search over
        # all reachable cells to find a safe move-to-shot.
        immediate = False
        movement_required = any(
            c.get("state") == 2 and c.get("success") is None and
            ((str(c.get("name") or "").casefold() == "zombie" and challenge_history.get("walked") is not None
              and challenge_history["walked"] != 1 and pm > 0) or
             (str(c.get("name") or "").casefold() == "nomade" and pm > 0))
            for c in challenges)
        if self.shot_first and not movement_required:
            for buff in [None, *buffs]:
                bonus = range_bonus + (buff.range_buff if buff else 0)
                min_bonus = min_range_bonus + (buff.min_range_buff if buff else 0)
                current_options = self._options(me, me.cell, fight, blocked, occupied, bonus, set(refused),
                                                [s for s in usable if s is not buff], min_bonus, focus)
                if any(option.spell.pa <= pa - (buff.pa if buff else 0)
                       and (not priority_ids or priority_ids.intersection(option.value.damage))
                       for option in current_options):
                    immediate = True
                    break
        cells_to_consider = {me.cell: 0} if immediate else reach
        best = TurnPlan(None, score=float("-inf"))
        best_ends_fight = False
        for cell, steps in cells_to_consider.items():
            if best.score != float("-inf") and time.monotonic() >= deadline:
                break
            for buff in [None, *buffs]:
                if best.score != float("-inf") and time.monotonic() >= deadline:
                    break
                left_pa = pa - (buff.pa if buff else 0)
                bonus = range_bonus + (buff.range_buff if buff else 0)
                min_bonus = min_range_bonus + (buff.min_range_buff if buff else 0)
                opts = self._options(me, cell, fight, blocked, occupied, bonus, set(refused),
                                     [s for s in usable if s is not buff], min_bonus, focus)
                legal_option_count = len(opts)
                # A displacement can bring a target into a spell's range or
                # line of sight. Retain target templates that aren't legal
                # yet; the sequential simulator will only admit them after a
                # preceding cast actually makes them legal.
                if self.max_casts > 1 and any(e.kind in {"push", "retreat"} for sp in usable for e in sp.effects):
                    caster = replace(me, cell=cell)
                    current_fighters = [caster if f.is_self else f for f in fight.fighters]
                    seen = {(o.spell.tracking_key, o.target_id, o.target_cell) for o in opts}
                    for sp in usable:
                        if sp is buff or not sp.offensive:
                            continue
                        for enemy in enemies:
                            if enemy.cell is None or (enemy.hp is not None and enemy.hp <= 0):
                                continue
                            key = (sp.tracking_key, enemy.id, enemy.cell)
                            if key in seen:
                                continue
                            value = evaluate_cast(self.grid, sp, caster, int(enemy.cell), current_fighters,
                                                  blocked, self.book.resist, self.level)
                            opts.append(PlannedCast(sp, int(enemy.cell), enemy.id, value.total_enemy_damage(), value))
                            seen.add(key)
                # Keep the best sequence for each distinct tactical outcome.
                # Maximum damage alone can discard the push that makes a safe end cell possible.
                outcomes: dict[tuple, tuple[float, set[str], list[PlannedCast]]] = {}
                for n in range(1, self.max_casts + 1):
                    for combo in itertools.combinations_with_replacement(range(len(opts)), n):
                        if sum(opts[i].spell.pa for i in combo) > left_pa:
                            continue
                        cnt: dict[str, int] = {}
                        tcnt: dict[tuple, int] = {}
                        ok = True
                        for i in combo:
                            o = opts[i]
                            spell_key = o.spell.tracking_key
                            cnt[spell_key] = cnt.get(spell_key, 0) + 1
                            k = (spell_key, o.target_id or o.target_cell)
                            tcnt[k] = tcnt.get(k, 0) + 1
                            if cnt[spell_key] + used.get(spell_key, 0) > o.spell.per_turn or \
                                    tcnt[k] + per_target_used.get(k, 0) > o.spell.per_target:
                                ok = False
                                break
                        if not ok:
                            continue
                        # A push or retreat changes the legality and value of
                        # every later cast. Explore distinct orders and resolve
                        # each intended target again in its simulated location.
                        displaced = any((opts[i].value is not None and opts[i].value.caster_to is not None)
                                        or any(e.kind in {"push", "retreat"} for e in opts[i].spell.effects)
                                        for i in combo)
                        if not displaced and any(i >= legal_option_count for i in combo):
                            continue
                        orders = sorted(set(itertools.permutations(combo))) if displaced else [combo]
                        for order in orders:
                            seq = [opts[i] for i in order]
                            if displaced:
                                seq = self._simulate_displacement_sequence(seq, fight, cell, blocked,
                                                                           bonus, min_bonus, set(refused))
                                if seq is None:
                                    continue
                            sc = self._score(seq, fight, cell, focus, preserve_order=displaced)
                            if zombie_budget is not None and steps < zombie_budget and len(sc[1]) == len(enemies):
                                continue  # the last kill would end the fight before the required step
                            if challenges:
                                seq = ([PlannedCast(buff, cell, "", 0.0)] if buff else []) + sc[2]
                                if ("versatile" in active_names and me.hp is not None
                                        and threat[cell] * 2 < me.hp):
                                    keys = [cast.spell.tracking_key for cast in seq]
                                    if len(set(keys)) < len(keys) or any(challenge_used_turn.get(key, 0) for key in keys):
                                        continue
                                penalty = challenge_spell_cost(challenges, seq, challenge_used_turn, used_fight, challenge_reward,
                                                               fight=fight, grid=self.grid, source_cell=cell, dead=sc[1], spellbook=self.challenge_spellbook,
                                                               history=challenge_history, blocked=blocked, available_pa=pa, maximum_pa=me.pa)
                                # Preserve optional challenges in comfortable fights,
                                # but keep a useful attack positive when survival is
                                # uncertain. End-position danger is scored below.
                                immediate_danger = threat.without(cell, set())
                                safe = me.hp is not None and me.hp > max(1.0, immediate_danger) * 2
                                cap = 0.9 if safe else 0.6
                                sc = (sc[0] - min(penalty, max(0.0, sc[0]) * cap), sc[1], sc[2])
                            pushed = {}
                            caster_to = None
                            for planned_cast in sc[2]:
                                if planned_cast.value:
                                    pushed.update(planned_cast.value.pushed_to)
                                    if planned_cast.value.caster_to is not None:
                                        caster_to = planned_cast.value.caster_to
                            outcome = (tuple(sorted(pushed.items())), tuple(sorted(sc[1])), caster_to)
                            if outcome not in outcomes or sc[0] > outcomes[outcome][0] + 1e-9:
                                outcomes[outcome] = sc
                if not outcomes:
                    outcomes[((), (), None)] = (0.0, set(), [])
                for cast_score, dead, casts in outcomes.values():
                    killed_cells = list(challenge_history.get("killed_cells") or []) + [int(e.cell) for e in enemies if e.id in dead and e.cell is not None]
                    if buff is not None and not casts:
                        continue  # a range buff only helps if it enables a cast this turn
                    left_pm = pm - steps
                    if zombie_budget is not None:
                        left_pm = min(left_pm, zombie_budget - steps)
                    pushed_positions = {}
                    for planned_cast in casts:
                        if planned_cast.value:
                            pushed_positions.update(planned_cast.value.pushed_to)
                    alive = [replace(e, cell=pushed_positions.get(e.id, e.cell))
                             for e in enemies if e.id not in dead]
                    plan_occupied = {f.cell for f in fight.fighters if f.cell is not None and not f.is_self
                                     and f.id not in dead and f.id not in pushed_positions}
                    plan_occupied.update(e.cell for e in alive if e.cell is not None)
                    final_walk = steps
                    moved_by = next((c.value.caster_to for c in reversed(casts) if c.value and c.value.caster_to is not None), None)
                    post_cast_cell = moved_by if moved_by is not None else cell
                    kite_reach = {post_cast_cell: 0}
                    if left_pm > 0 and self.role == "ranged" and alive:
                        kite_reach = self.grid.reachable(post_cast_cell, left_pm, blocked, plan_occupied,
                                                         tacklers={e.cell for e in alive} | unknown_tacklers)
                        if not casts and not steps:
                            kite_reach = {dst: cost for dst, cost in kite_reach.items() if not cost or dst not in refused_moves}
                    plan_threat = threats(alive, plan_occupied, kite_reach)
                    end, end_danger = post_cast_cell, plan_threat[post_cast_cell]
                    position_challenges = challenges
                    if len(kite_reach) > 1:
                        # Safety order follows the reference policy: least
                        # expected incoming damage, then greatest distance, then
                        # the cheaper walk.  The previous strict-damage-only
                        # test failed to kite whenever every destination had the
                        # same (often zero) estimated threat.
                        alive_for_safety = alive
                        if alive_for_safety:
                            def kite_key(candidate: int) -> tuple[float, bool, int, int]:
                                candidate_walk = (int(reach[candidate]) if not casts and buff is None and candidate in reach
                                                  else steps + int(kite_reach[candidate]))
                                position_cost = challenge_position_cost(position_challenges, candidate, alive_for_safety, self.grid, challenge_reward,
                                                                      blocked=blocked, los_blocked=(set(fight.los_blocked_cells) | plan_occupied) if fight.los_blocked_cells is not None else None,
                                                                          turn_start=challenge_turn_start, walked=challenge_history.get("walked"),
                                                                          planned_walk=candidate_walk, available_pm=pm,
                                                                          turn_number=challenge_turn_number, killed_cells=killed_cells)
                                candidate_danger = plan_threat[candidate]
                                return (tw * candidate_danger + _position_penalty(position_cost, candidate_danger, me.hp, cast_score),
                                        wounded and bool(beacons) and not any(
                                            self.grid.has_los(beacon, candidate, sight | plan_occupied)
                                            for beacon in beacons),
                                        -min(self.grid.distance(candidate, e.cell) for e in alive_for_safety),
                                        int(kite_reach[candidate]))
                            chosen = min(kite_reach, key=kite_key)
                            chosen_danger = plan_threat[chosen]
                            if chosen != post_cast_cell:
                                end, end_danger = chosen, chosen_danger
                                final_walk = (int(reach[chosen]) if not casts and buff is None and chosen in reach
                                              else steps + int(kite_reach[chosen]))
                    approach = 0.0
                    if alive and not casts:
                        approach_targets = [e for e in alive if e.id in priority_ids] or alive
                        dmin = min(self.grid.distance(end, e.cell) for e in approach_targets)  # type: ignore[arg-type]
                        want = 1 if self.role == "melee" else max_r
                        approach = -self.w["approach"] * max(0, dmin - want)
                    standoff = 0.0
                    if alive:
                        standoff = self.w["standoff"] * min(self.grid.distance(end, e.cell) for e in alive)  # type: ignore[arg-type]
                    score = cast_score - tw * end_danger - self.w["move"] * steps + approach + standoff
                    if position_challenges:
                        position_cost = challenge_position_cost(position_challenges, end, alive, self.grid, challenge_reward,
                                                            blocked=blocked, los_blocked=(set(fight.los_blocked_cells) | plan_occupied) if fight.los_blocked_cells is not None else None,
                                                                turn_start=challenge_turn_start, walked=challenge_history.get("walked"),
                                                                planned_walk=final_walk, available_pm=pm, turn_number=challenge_turn_number,
                                                                killed_cells=killed_cells)
                        score -= _position_penalty(position_cost, end_danger, me.hp, cast_score)
                    if score > best.score + 1e-9:
                        seq = ([PlannedCast(buff, me.cell if cell == me.cell else cell, "", 0.0)] if buff else []) + casts
                        # Without a cast between them, walking to a staging cell
                        # and immediately kiting again can reverse the path.
                        # Choose the final reachable cell in one movement.
                        first_move = (end if end != me.cell else None) if not seq else (cell if cell != me.cell else None)
                        kite_move = end if seq and end != post_cast_cell else None
                        best = TurnPlan(first_move, seq, kite_move, score,
                                        end_cell=end, danger=end_danger)
                        best_ends_fight = not alive
        if best.score == float("-inf"):
            return TurnPlan(None, why="no reachable cell")
        if wounded and enemies and not best_ends_fight and not beacons:
            targetable = fight.targetable_cells if fight.targetable_cells is not None else range(self.grid.n_cells)
            for spell in usable:
                if not spell.survival_beacon or spell.pa > pa:
                    continue
                landing = best.end_cell if best.end_cell is not None else me.cell
                cells = [cell for cell in targetable if cell not in blocked and cell != landing
                         and (spell.name, cell) not in refused
                         and can_target(self.grid, spell, me.cell, cell, sight | occupied, occupied | {me.cell})
                         and self.grid.has_los(cell, landing, sight | occupied)]
                if cells:
                    cell = max(cells, key=lambda dst: (
                        min(self.grid.distance(dst, enemy.cell) for enemy in enemies),
                        -self.grid.distance(dst, landing), -dst))
                    return TurnPlan(None, [PlannedCast(spell, cell, "", 0.0)], end_cell=me.cell,
                                    why="place a survival beacon in line of sight while injured")
        dmg = sum(c.damage for c in best.casts)
        shot_mode = "take current shot" if immediate else "move-to-shot search"
        best.why = (f"{shot_mode}; {len([c for c in best.casts if c.damage])} cast(s) for {dmg:.0f} expected dmg, "
                    f"end danger {best.danger:.0f}"
                    + (f", move to {best.move_to}" if best.move_to is not None else "")
                    + (f", then kite to {best.move_after}" if best.move_after is not None else ""))
        supported = {"versatile", "économe", "econome", "élitiste", "elitiste", "imprévisible", "imprevisible", "prudent", "hardi",
                     "tueur en vue", "tueur à vue", "tueur a vue", "premier", "dernier", "tueur à gages", "tueur a gages",
                     "pas vu pas pris", "en ligne de mire", "raser les murs", "statue", "intouchable",
                     "élémentaire", "elementaire", "cruel", "ordonné", "ordonne",
                     "zombie", "nomade", "focus", "doume", "légitime défense", "legitime defense", "blitzkrieg",
                     "deux pour le prix d'un", "deux pour le prix d’un", "j'en ai fait un pin's", "j’en ai fait un pin’s",
                     "conquérant", "conquerant", "suis-moi je te fuis, fuis-moi je te suis", "mains propres", "infatigable"}
        active = [str(c["name"]) for c in challenges if c.get("state") == 2 and c.get("success") is None
                  and str(c.get("name") or "").casefold() in supported]
        if active:
            best.why += "; challenge scoring: " + ", ".join(active)
        return best


class FightSession:
    """One fight: turn counter, cooldowns, buffs, per-turn use counts, strategy, log."""

    def __init__(self, spells: list[SpellModel], role: str, book: MonsterBook | None = None, level: int = 1,
                 strategy: dict | None = None):
        self.spells = spells
        self.role = role
        self.book = book or MonsterBook()
        self.level = level
        self.strategy = strategy or {}
        self.turn = 0
        self.used: dict[str, int] = {}
        self.used_fight: dict[str, int] = {}
        self.observed_used: dict[str, int] = {}
        self.observed_used_fight: dict[str, int] = {}
        self.challenges: list[dict] = []
        self.challenge_reward = "auto"
        self.challenge_turn_start: int | None = None
        self.challenge_history: dict = {}
        self.per_target: dict[tuple, int] = {}
        # The passive fight snapshot reliably exposes turn-start AP/PM, but
        # does not always include a fresh characteristics packet after each
        # individual movement/cast.  Keep a conservative local ledger for
        # actions *we* sent, so a re-plan never treats turn-start points as
        # freshly available points.
        self.pa_spent = 0
        self.pm_spent = 0
        self.turn_start_pa: int | None = None
        self.turn_start_pm: int | None = None
        self.turn_start_cell: int | None = None
        self.visited_cells: set[int] = set()
        self.last_action_was_move = False
        self.last_cast_turn: dict[str, int] = {}
        self.range_bonus_until: list[tuple[int, int]] = []   # (bonus, last turn it applies)
        self.min_bonus_until: list[tuple[int, int]] = []
        self.buff_durations: dict[int, dict[int, int]] = {}
        self.log: list[dict] = []

    def start_turn(self, pa_current: int | None = None, pm_current: int | None = None) -> None:
        self.turn += 1
        self.used = {}
        self.per_target = {}
        self.pa_spent = 0
        self.pm_spent = 0
        self.turn_start_pa = pa_current
        self.turn_start_pm = pm_current
        self.turn_start_cell = None
        self.visited_cells.clear()
        self.last_action_was_move = False
        self.range_bonus_until = [(b, t) for b, t in self.range_bonus_until if t >= self.turn]
        self.min_bonus_until = [(b, t) for b, t in self.min_bonus_until if t >= self.turn]

    @property
    def range_bonus(self) -> int:
        return sum(b for b, t in self.range_bonus_until if t >= self.turn)

    @property
    def min_range_bonus(self) -> int:
        return sum(b for b, t in self.min_bonus_until if t >= self.turn)

    def available(self) -> list[SpellModel]:
        return [s for s in self.spells
                if self.turn > s.initial_cooldown and self.used.get(s.tracking_key, 0) < s.per_turn
                and self.turn - self.last_cast_turn.get(s.tracking_key, -99) >= s.cooldown]

    def record_cast(self, spell: SpellModel, target_id: str = "", target_cell: int | None = None) -> None:
        self.last_action_was_move = False
        self.pa_spent += max(0, int(spell.pa))
        self.used[spell.tracking_key] = self.used.get(spell.tracking_key, 0) + 1
        self.used_fight[spell.tracking_key] = self.used_fight.get(spell.tracking_key, 0) + 1
        k = (spell.tracking_key, target_id or target_cell)
        self.per_target[k] = self.per_target.get(k, 0) + 1
        self.last_cast_turn[spell.tracking_key] = self.turn
        for e in spell.effects:
            if e.kind in {"range_buff", "min_range_buff"}:
                # Tirs Éloignés' spell modifiers are removed at the end of
                # the casting turn, even in captures with a nominal duration of two.
                expires = self.turn if spell.spell_id == 32465 else self.turn + max(0, e.turns - 1)
                bonuses = self.range_bonus_until if e.kind == "range_buff" else self.min_bonus_until
                bonuses.append((e.value, expires))
        self.log.append({"turn": self.turn, "spell": spell.name, "target": target_id, "cell": target_cell})

    def record_move(self, steps: int) -> None:
        """Reserve PM for a native movement click until the next turn.

        A failed/shortened move can only leave the solver with *less* PM than
        is actually available, which is safe.  Letting it spend those PM a
        second time is not.
        """
        self.pm_spent += max(0, int(steps))
        if steps > 0:
            self.last_action_was_move = True

    def remaining_points(self, pa: int, pm: int, *, pa_current: int | None = None,
                         pm_current: int | None = None) -> tuple[int, int]:
        pa_base = self.turn_start_pa if self.turn_start_pa is not None else int(pa)
        pm_base = self.turn_start_pm if self.turn_start_pm is not None else int(pm)
        left_pa, left_pm = max(0, pa_base - self.pa_spent), max(0, pm_base - self.pm_spent)
        if pa_current is not None:
            left_pa = min(left_pa, max(0, int(pa_current)))
        if pm_current is not None:
            left_pm = min(left_pm, max(0, int(pm_current)))
        return left_pa, left_pm

    def solver(self, grid: Grid) -> TurnSolver:
        # The live executor acts one confirmed action at a time.  A clean shot
        # already available this frame is safer than spending PM first and
        # hoping the target/terrain stays unchanged.
        reactive = (self.strategy.get("guide_combat_rules") or {}).get("summon_swaps_on_hit")
        # A confirmed input can trigger several server-side reactions.
        # Rank the next move and cast, then solve the actual board again.
        return TurnSolver(grid, self.available(), self.role, self.book, self.level,
                          weights={"focus": self.strategy.get("focus_weight", WEIGHTS["focus"])},
                          max_casts=1 if reactive else 3, planning_budget=2.5 if reactive else None,
                          shot_first=bool(self.strategy.get("shot_first", True)), challenge_spellbook=self.spells)

    def plan(self, grid: Grid, fight: FightState, pa: int, pm: int, refused: set = frozenset(), *, refused_moves=()) -> TurnPlan:
        for f in fight.enemies():
            if f.name and not f.name.startswith("enemy"):  # placeholder names from the grid reader
                self.book.ensure(f.name)
        # Don't re-plan a second consecutive walk back through the first
        # path. A spell between moves makes another kite decision useful.
        needs_remaining_move = any(str(c.get("name") or "").casefold() == "nomade" and c.get("state") == 2
                                   and c.get("success") is None for c in self.challenges)
        if self.last_action_was_move and not needs_remaining_move:
            pm = 0
        challenge_turn = {k: max(self.used.get(k, 0), self.observed_used.get(k, 0))
                          for k in self.used.keys() | self.observed_used.keys()}
        challenge_fight = {k: max(self.used_fight.get(k, 0), self.observed_used_fight.get(k, 0))
                           for k in self.used_fight.keys() | self.observed_used_fight.keys()}
        return self.solver(grid).plan(fight, pa, pm, refused=refused, refused_moves=refused_moves,
                                      used=self.used, per_target_used=self.per_target,
                                      range_bonus=self.range_bonus, min_range_bonus=self.min_range_bonus,
                                      focus=self.strategy.get("focus"),
                                      style=self.strategy.get("style", "aggressive"), challenges=self.challenges,
                                      used_fight=challenge_fight, challenge_reward=self.challenge_reward,
                                      challenge_used_turn=challenge_turn, challenge_turn_start=self.challenge_turn_start,
                                      challenge_history=self.challenge_history, challenge_turn_number=self.turn)


__all__ = ["FightSession", "PlannedCast", "TurnPlan", "TurnSolver", "zone_cells"]
