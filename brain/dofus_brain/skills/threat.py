"""Enemy threat map and the per-monster knowledge cache.

threat[cell] = expected damage we would take next enemy turn if we end our turn on `cell`:
for each enemy, if it can walk (its MP, around obstacles and fighters) to a cell from which
`cell` is within its attack range (with line of sight when its attack needs it), add its
expected damage. Unknown monsters get a conservative melee default.

brain/data/monsters.json (learned in game; unknown values are null):
    {"monsters": {"Bouftou Nuageux": {"resistances": {"neutral": null, "earth": null, ...},
                                      "ap": null, "mp": null, "attack": {"min_range": 1,
                                      "max_range": 1, "los": true, "damage": null}, "seen": 1}}}
"""
from __future__ import annotations

import json
from dataclasses import dataclass, replace
from functools import lru_cache
from pathlib import Path
from time import monotonic
from typing import Callable

from ..game.grid import Grid
from ..game.state import Fighter
from ..textnorm import norm
from .spellmodel import ELEMENTS, SpellModel, Zone, can_target, evaluate_cast, zone_cells

DEFAULT_ATTACK = {"min_range": 1, "max_range": 1, "los": True, "damage": 12.0}
DEFAULT_MP = 3


def observed_enemy_turn_damage(events: list[dict], player_id: int) -> dict[int, float]:
    """Largest observed damage to this player by each actor in one fight turn."""
    totals: dict[tuple[int, int], float] = {}
    for event in events:
        if event.get("kind") in ("context_creation", "fight_result"):
            totals.clear()
        if event.get("kind") != "hp_loss" or event.get("target_id") != player_id:
            continue
        source, turn = event.get("source_id"), event.get("turn")
        if source is None or turn is None or source == player_id:
            continue
        try:
            key = (int(source), int(turn))
            totals[key] = totals.get(key, 0.0) + max(0.0, float(event.get("hp_loss") or 0))
        except (TypeError, ValueError):
            continue
    observed: dict[int, float] = {}
    for (source, _turn), damage in totals.items():
        observed[source] = max(observed.get(source, 0.0), damage)
    return observed


def _empty_entry() -> dict:
    return {"resistances": {e: None for e in ELEMENTS}, "ap": None, "mp": None,
            "attack": {"min_range": None, "max_range": None, "los": None, "damage": None}, "seen": 0}


class MonsterBook:
    def __init__(self, data: dict | None = None, path: Path | None = None, *,
                 attack_models: Callable[[int, int | None], tuple[SpellModel, ...]] | None = None):
        self.path = path
        self.monsters: dict[str, dict] = dict((data or {}).get("monsters", {}))
        self._load_attack_models = attack_models
        self._attack_models: dict[tuple[int, int | None], tuple[SpellModel, ...]] = {}

    @classmethod
    def load(cls, path: Path) -> "MonsterBook":
        if not path.exists():
            return cls(path=path)
        return cls(json.loads(path.read_text(encoding="utf-8")), path)

    def save(self, path: Path | None = None) -> None:
        p = path or self.path
        if p is None:
            raise ValueError("no path to save the monster book to")
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps({"_comment": "Learned in game. null = not read yet.", "monsters": self.monsters},
                                indent=1, ensure_ascii=False) + "\n", encoding="utf-8")

    def _key(self, name: str) -> str | None:
        n = norm(name)
        for k in self.monsters:
            if norm(k) == n:
                return k
        # fighters may carry a level suffix "Bouftou Nuageux (6)"
        base = norm(name.split("(")[0])
        for k in self.monsters:
            if norm(k) == base:
                return k
        return None

    def get(self, name: str) -> dict | None:
        k = self._key(name)
        return self.monsters.get(k) if k else None

    def ensure(self, name: str) -> dict:
        k = self._key(name)
        if k is None:
            k = name.split("(")[0].strip()
            self.monsters[k] = _empty_entry()
        entry = self.monsters[k]
        for key, val in _empty_entry().items():   # fill keys missing from hand-written entries
            entry.setdefault(key, val)
        return entry

    def saw(self, name: str) -> None:
        self.ensure(name)["seen"] = int(self.ensure(name).get("seen", 0)) + 1

    def set_resistances(self, name: str, res: dict[str, float]) -> None:
        r = self.ensure(name)["resistances"]
        for e, v in res.items():
            if e in ELEMENTS:
                r[e] = float(v)

    def resist(self, f: Fighter) -> dict[str, float | None]:
        out: dict[str, float | None] = {e: None for e in ELEMENTS}
        m = self.get(f.name)
        if m:
            out.update(m.get("resistances") or {})
        for element in ELEMENTS:
            value = f.characteristics.get(f"{element}_resistance")
            if value is not None:
                out[element] = float(value)
        return out

    def attack(self, name: str) -> dict:
        m = self.get(name) or {}
        a = dict(DEFAULT_ATTACK)
        for k, v in (m.get("attack") or {}).items():
            if v is not None:
                a[k] = v
        return a

    def mp(self, f: Fighter) -> int:
        if f.pm is not None:
            return int(f.pm)
        m = self.get(f.name) or {}
        mp = m.get("mp")
        return int(mp) if mp is not None else DEFAULT_MP

    def spells(self, f: Fighter) -> tuple[SpellModel, ...]:
        monster_id = f.characteristics.get("monster_id")
        if self._load_attack_models is None or monster_id is None:
            return ()
        grade = f.characteristics.get("monster_grade")
        key = (int(monster_id), int(grade) if grade is not None else None)
        if key not in self._attack_models:
            self._attack_models[key] = self._load_attack_models(*key)
        return self._attack_models[key]


def _spell_threat(grid: Grid, enemy: Fighter, player: Fighter, spells: tuple[SpellModel, ...],
                  reach: dict[int, int], targets: list[int], occupied: set[int],
                  sight: set[int], blocked: set[int], observed: float, mp: int, deadline: float) -> dict[int, float]:
    budget = enemy.pa
    bonus_range = int(enemy.characteristics.get("range", 0))
    resist = {element: player.characteristics.get(f"{element}_resistance") for element in ELEMENTS}
    spells = tuple(spell for spell in spells if budget is None or spell.pa <= budget)

    @lru_cache(maxsize=256)
    def affordable_damage(values: tuple[float, ...]) -> float:
        if budget is None:
            return max(values, default=0.0)
        totals = [0.0] * (budget + 1)
        for spell, value in zip(spells, values):
            if not value:
                continue
            limit = min(budget // spell.pa, spell.per_turn, spell.per_target if spell.zone.size == 0 else budget)
            if spell.cooldown:
                limit = min(limit, 1)
            for _ in range(limit):
                for ap in range(budget, spell.pa - 1, -1):
                    totals[ap] = max(totals[ap], totals[ap - spell.pa] + value)
        return totals[-1]

    push_spell = [any(effect.kind == "push" for effect in spell.effects) for spell in spells]
    cast_radii = [max(spell.targeting.min_range, spell.targeting.max_range
                      + (bonus_range if spell.targeting.boostable else 0)) for spell in spells]

    @lru_cache(maxsize=None)
    def cast_centers(origin: int, radius: int) -> list[int]:
        return zone_cells(grid, origin, origin, Zone("circle", radius))

    direct_damage: dict[tuple[int, bool], float] = {}
    result = {}
    for cell in targets:
        victim = replace(player, cell=cell, team="enemy")
        actors = (occupied - {enemy.cell}) | {cell}
        # A useful center is within both the caster's range and the victim's
        # splash radius. Enumerate the smaller disk. A self-cast with a huge
        # area needs only one center per casting position.
        centers = [None if radius < spell.zone.size else cast_centers(cell, spell.zone.size)
                   for spell, radius in zip(spells, cast_radii)]
        best = 0.0
        threatened = False
        origins = grid.reachable(enemy.cell, mp, blocked, actors) if cell in reach else reach
        for origin in origins:
            if monotonic() >= deadline:
                raise TimeoutError("combat threat evaluation reached the planning deadline")
            caster = replace(enemy, cell=origin, team="ally")
            cast_occupied = actors | {origin}
            values = []
            for index, (spell, victim_centers) in enumerate(zip(spells, centers)):
                damage = 0.0
                options = (cast_centers(origin, cast_radii[index]) if victim_centers is None
                           else victim_centers)
                for center in options:
                    if victim_centers is None and grid.distance(center, cell) > spell.zone.size:
                        continue
                    if center in blocked and center not in cast_occupied:
                        continue
                    if not can_target(grid, spell, origin, center, sight | cast_occupied, cast_occupied,
                                      stat_range=bonus_range):
                        continue
                    if spell.zone.size and spell.zone.shape != "circle" and cell not in zone_cells(grid, origin, center, spell.zone):
                        continue
                    threatened = True
                    key = (index, grid.distance(origin, cell) <= 1)
                    value = direct_damage.get(key)
                    if value is None or push_spell[index]:
                        cast = evaluate_cast(grid, spell, caster, center, [victim], blocked | cast_occupied,
                                             lambda _: resist, int(enemy.characteristics.get("level", 1)))
                        value = cast.total_enemy_damage()
                        if not push_spell[index]:
                            direct_damage[key] = value
                    damage = max(damage, value)
                    if not push_spell[index]:
                        break
                values.append(damage)
            best = max(best, affordable_damage(tuple(values)))
        if threatened:
            result[cell] = max(best, observed)
    return result


@dataclass
class ThreatMap:
    """danger[cell] = total; by_enemy[id][cell] lets the solver drop enemies it kills."""
    danger: dict[int, float]
    by_enemy: dict[str, dict[int, float]]

    def __getitem__(self, cell: int) -> float:
        return self.danger.get(cell, 0.0)

    def without(self, cell: int, dead: set[str]) -> float:
        return sum(m.get(cell, 0.0) for eid, m in self.by_enemy.items() if eid not in dead)

    @classmethod
    def build(cls, grid: Grid, enemies: list[Fighter], blocked: set[int], occupied: set[int],
              book: MonsterBook | None = None, cells: list[int] | None = None,
              los_blocked: list[int] | None = None, player: Fighter | None = None,
              deadline: float = float("inf")) -> "ThreatMap":
        book = book or MonsterBook()
        targets = cells if cells is not None else list(range(grid.n_cells))
        sight = set(los_blocked) if los_blocked is not None else set(blocked)
        blockers = sight | occupied
        by_enemy: dict[str, dict[int, float]] = {}
        for e in enemies:
            if monotonic() >= deadline:
                raise TimeoutError("combat threat evaluation reached the planning deadline")
            if e.cell is None or (e.hp is not None and e.hp <= 0):
                continue
            observed = float(e.characteristics.get("observed_turn_damage") or 0)
            mp = book.mp(e)
            reach = grid.reachable(e.cell, mp, blocked, occupied - {e.cell})
            if e.characteristics.get("lethal_melee"):
                damage = 2 * max(float((player.hp_max or player.hp or 100) if player else 100), observed)
                by_enemy[e.id] = {cell: damage for cell in targets
                                  if any(grid.distance(origin, cell) == 1 for origin in reach)}
                continue
            spells = book.spells(e) if player is not None else ()
            if spells:
                by_enemy[e.id] = _spell_threat(grid, e, player, spells, reach, targets,
                                               occupied, sight, blocked, observed, mp, deadline)
                continue
            atk = book.attack(e.name)
            lo, hi = int(atk["min_range"]), int(atk["max_range"])
            dmg = max(float(atk["damage"]), observed)
            m: dict[int, float] = {}
            for c in targets:
                if monotonic() >= deadline:
                    raise TimeoutError("combat threat evaluation reached the planning deadline")
                for r in reach:
                    if lo <= grid.distance(r, c) <= hi and (
                            not atk.get("los", True) or grid.has_los(r, c, blockers - {r, c, e.cell})):
                        m[c] = dmg
                        break
            by_enemy[e.id] = m
        danger: dict[int, float] = {}
        for m in by_enemy.values():
            for c, v in m.items():
                danger[c] = danger.get(c, 0.0) + v
        return cls(danger, by_enemy)
