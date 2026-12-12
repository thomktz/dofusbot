"""Fight turns: a deterministic move + spell search within PA/PM, executed one action at a
time with verification, and re-planned after every action (tackle, misses, deaths).

No LLM in the turn loop. An optional strategy hook is called once per fight (first own turn)
and may return {"focus": "<enemy name>", "style": "aggressive" | "defensive"}.
"""
from __future__ import annotations

import itertools
import time
from dataclasses import dataclass, field, replace
from typing import Callable

from ..game.grid import Grid
from ..game.state import Fighter, FightState, GameState
from ..planner import PlanContext, PlannedStep, StepResult
from . import Outcome, StepOrOutcome, wait


def kite_placement(result: dict) -> tuple[int, int, int] | None:
    """Return original cell, safer legal cell and placement packet offset."""
    fight = result.get("fight") or {}
    placement = fight.get("placement") or {}
    sides = placement.get("sides") or []
    character_id = (result.get("character") or {}).get("entity_id")
    fighters = [fighter for fighter in fight.get("fighters") or () if fighter.get("alive") is not False]
    own = next((fighter for fighter in fighters if fighter.get("id") == character_id), {})
    cell, team = own.get("cell"), own.get("team")
    if len(sides) != 2 or team is None or sum(cell in side for side in sides) != 1:
        return None
    own_side, enemy_side = sides if cell in sides[0] else sides[::-1]
    grid = Grid()
    enemies = {fighter["cell"] for fighter in fighters if fighter.get("team") not in (None, team)
               and fighter.get("cell") in enemy_side}
    if not enemies:
        return None
    occupied = {fighter.get("cell") for fighter in fighters if fighter.get("id") != character_id}
    terrain = result.get("terrain") or {}
    walkable = terrain.get("walkable_cells")
    blocked = set(fight.get("dynamic_blocked") or ())
    paths = []
    if fight.get("map_confirmed") and terrain.get("map_id") == fight.get("map_id") and isinstance(walkable, list):
        blocked.update(set(range(grid.n_cells)) - set(walkable))
        paths = [grid.reachable(enemy, grid.n_cells, blocked) for enemy in sorted(enemies)]
    legal = [position for position in own_side if position not in occupied and position not in blocked]
    if not legal:
        return None

    def score(position):
        threat = min((distances.get(position, grid.n_cells) for distances in paths), default=0)
        separation = min(grid.distance(position, enemy) for enemy in enemies)
        exits = sum(adjacent not in blocked and adjacent not in occupied for adjacent in grid.neighbours(position))
        return threat, separation, exits, position == cell, -position

    # A missing terrain record for our already-occupied starting cell
    # must not force a move that gives up distance.
    best = max([cell, *legal], key=score)
    return cell, best, placement["offset"]


@dataclass(frozen=True)
class Spell:
    name: str
    key: str
    pa: int
    min_range: int = 1
    max_range: int = 1
    los: bool = True
    line: bool = False
    damage: float = 0.0
    per_turn: int = 99
    per_target: int = 99
    cooldown: int = 0             # turns between casts (0 = none)
    kind: str = "damage"          # damage | teleport (moves us onto the target cell) | other

    @classmethod
    def from_json(cls, d: dict) -> "Spell":
        keys = cls.__dataclass_fields__
        return cls(**{k: d[k] for k in keys if k in d})


def _raw_spells(cfg: dict, character_class: str, config_dir=None) -> tuple[str, list[dict]]:
    from .spells import load_spells_file, spells_path

    fc = cfg["fight"]
    cls_cfg = fc["classes"].get(character_class) or {"role": "melee", "spells": []}
    raw = cls_cfg.get("spells", [])
    if config_dir is None:
        from ..paths import config_dir as _cd

        config_dir = _cd()
    from_file = load_spells_file(spells_path(config_dir, character_class))
    if from_file:
        raw = from_file
    return cls_cfg.get("role", "melee"), [s for s in raw if not s.get("disabled")]


def models_for(cfg: dict, character_class: str, config_dir=None) -> tuple[str, list]:
    """Like spells_for, as SpellModel (targeting, zone, effects) for the turn solver."""
    from .spellmodel import SpellModel

    role, raw = _raw_spells(cfg, character_class, config_dir)
    out = []
    for s in raw:
        try:
            out.append(SpellModel.from_json(s))
        except (TypeError, KeyError, ValueError):
            continue  # incomplete or unknown entry: never guessed into the solver
    return role, out


def _model_live_offensive_spell(details: dict, key: str, *, enemy_threat: bool = False):
    """Model class-independent damage spells from the installed game data.

    Unknown effects remain unknown; only supported damage and geometry are
    turned into tactical predictions. A spell whose damage uses mixed or
    unsupported zones cannot be represented by our one-zone model yet.
    """
    from .spellmodel import ASSET_ZONE_SHAPES, Effect, SpellModel, Targeting, Zone, direct_friendly_damage_zones

    name = details.get("name")
    pa, lo, hi = details.get("ap_cost"), details.get("min_range"), details.get("range")
    if not name or details.get("states_criterion") or not all(isinstance(v, int) for v in (pa, lo, hi)) or pa <= 0 or lo < 0 or hi < lo:
        return None
    elements = {96: "water", 97: "earth", 98: "air", 99: "fire", 100: "neutral"}
    shapes = ASSET_ZONE_SHAPES
    effects = []
    modelled_actions: set[int] = set()
    zone = None
    raw_effects = details.get("effects")
    if not isinstance(raw_effects, list):
        return None
    for raw in raw_effects:
        if not isinstance(raw, dict) or raw.get("action_id") not in elements:
            continue
        trigger = raw.get("triggers")
        turn_damage = enemy_threat and trigger in {"TB", "TE"} and (raw.get("duration") or 0) > 0
        if (trigger not in (None, "", "I") and not turn_damage) or raw.get("delay"):
            if enemy_threat:
                continue
            return None
        mask = str(raw.get("target_mask") or "")
        if mask and "A" not in mask:
            continue
        shape_data = raw.get("zone") or {}
        shape_id = shape_data.get("shape")
        shape = shapes.get(shape_id)
        size = shape_data.get("param1")
        minimum_radius = shape_data.get("param2") or 0
        if shape is None or not isinstance(size, int) or size < 0 or minimum_radius != 0:
            return None
        parsed_zone = Zone(shape, 0 if shape == "single" else size)
        if zone is not None and zone != parsed_zone:
            return None
        zone = parsed_zone
        low, high = raw.get("min"), raw.get("max")
        if turn_damage and high == 0:
            high = low
        if not isinstance(low, (int, float)) or not isinstance(high, (int, float)) or low <= 0 or high < low:
            return None
        critical = next((item for item in details.get("critical_effects") or []
                         if item.get("action_id") == raw["action_id"]
                         and isinstance(item.get("min"), (int, float))
                         and isinstance(item.get("max"), (int, float))
                         and 0 < item["min"] <= item["max"]), None)
        effects.append(Effect("damage", elements[raw["action_id"]], float(low), float(high),
                              crit_min=float(critical["min"]) if critical else None,
                              crit_max=float(critical["max"]) if critical else None))
        modelled_actions.add(raw["action_id"])
    if not effects or zone is None:
        return None
    # Recognized movement/point-removal effects are deliberately limited to
    # actions whose target and magnitude match the damage zone.
    for raw in raw_effects:
        if not isinstance(raw, dict):
            continue
        action = raw.get("action_id")
        kind = {5: "push", 1079: "ap_remove"}.get(action)
        value = raw.get("min")
        effect_zone = raw.get("zone") or {}
        shape = shapes.get(effect_zone.get("shape"))
        size = effect_zone.get("param1")
        mask = str(raw.get("target_mask") or "")
        if (kind and isinstance(value, int) and value > 0 and shape is not None
                and isinstance(size, int) and size >= 0 and not (effect_zone.get("param2") or 0)
                and Zone(shape, 0 if shape == "single" else size) == zone
                and raw.get("triggers") in (None, "", "I") and not raw.get("delay")
                and (not mask or "A" in mask)):
            effects.append(Effect(kind, value=value, turns=max(0, int(raw.get("duration") or 0))))
            modelled_actions.add(action)
    targeting = Targeting(min_range=lo, max_range=hi, boostable=bool(details.get("range_modifiable")),
                          line=bool(details.get("cast_in_line")), diagonal=bool(details.get("cast_in_diagonal")),
                          los=bool(details.get("requires_los")), needs_target=bool(details.get("needs_target")))
    return SpellModel(name=str(name), key=key, pa=pa, targeting=targeting, zone=zone, effects=effects,
                      cooldown=max(0, int(details.get("min_cast_interval") or 0), int(details.get("global_cooldown") or 0)),
                      per_turn=int(details.get("max_cast_turn") or 99),
                      per_target=int(details.get("max_cast_target") or 99), verified=True,
                      crit=max(0.0, min(1.0, float(details.get("critical_hit_probability") or 0) / 100)),
                      spell_id=int(details["spell_id"]) if details.get("spell_id") is not None else None,
                      initial_cooldown=max(0, int(details.get("initial_cooldown") or 0)),
                      friendly_damage_zones=direct_friendly_damage_zones(details),
                      unmodelled_effects=tuple(sorted({raw["action_id"] for raw in raw_effects
                          if isinstance(raw, dict) and isinstance(raw.get("action_id"), int)
                          and raw["action_id"] not in modelled_actions})))


def monster_attack_models(details: tuple[dict, ...]):
    # Estimate one poison tick at the real cast range. Player spell damage
    # still requires an immediate, supported effect for planning a kill.
    return tuple(model for spell in details
                 if (model := _model_live_offensive_spell(spell, "", enemy_threat=True)) is not None)


def _model_live_survival_beacon(details: dict, key: str):
    from .spellmodel import Effect, SpellModel, SURVIVAL_BEACON_MONSTER_ID, Targeting

    if details.get("spell_id") != 32474 or details.get("states_criterion"):
        return None
    effects = details.get("effects") or []
    if not any(effect.get("action_id") == 181 and effect.get("min") == SURVIVAL_BEACON_MONSTER_ID
               for effect in effects):
        return None
    lifetime = next((effect["delay"] for effect in effects
                     if effect.get("action_id") == 141 and isinstance(effect.get("delay"), int) and effect["delay"] > 0), None)
    pa, lo, hi = details.get("ap_cost"), details.get("min_range"), details.get("range")
    if lifetime is None or not all(isinstance(v, int) for v in (pa, lo, hi)) or not (pa > 0 and 0 <= lo <= hi):
        return None
    return SpellModel(
        name=details["name"], key=key, pa=pa, spell_id=32474, verified=True, per_turn=1,
        targeting=Targeting(min_range=lo, max_range=hi, free_cell=True, los=bool(details.get("requires_los")),
                            line=bool(details.get("cast_in_line")), diagonal=bool(details.get("cast_in_diagonal"))),
        effects=[Effect("survival_beacon", turns=lifetime)],
        cooldown=max(int(details.get("min_cast_interval") or 0), int(details.get("global_cooldown") or 0)),
        initial_cooldown=int(details.get("initial_cooldown") or 0),
    )


def live_spell_models(models: list, spells: list[dict], shortcuts: list[dict], keys: list[str]) -> list:
    """Join verified models to this character's live learned spells and bar.

    A saved class config describes spell effects, not which spells this
    particular character learned or which shortcut currently selects them.
    When protocol lists are unavailable, preserve the configured fallback;
    when provided, never treat an absent/unavailable entry as learned.
    """
    from ..textnorm import norm
    from .spellmodel import direct_friendly_damage_zones

    learned = {norm(str(spell.get("name") or "")): spell for spell in spells
               if spell.get("name") and spell.get("available") is not False}
    by_id = {int(spell["spell_id"]): spell for spell in spells if spell.get("spell_id") is not None}
    main_bar = [shortcut for shortcut in shortcuts if shortcut.get("kind") == "spell"
                and shortcut.get("bar") == 1 and shortcut.get("spell_id") is not None]
    out = []
    for model in models:
        if not model.verified:
            continue
        name = norm(model.name)
        live = learned.get(name)
        if spells and live is None:
            continue
        if shortcuts:
            matches = [item for item in main_bar
                       if norm(str(item.get("name") or (by_id.get(int(item["spell_id"])) or {}).get("name") or "")) == name]
            if live is not None and live.get("spell_id") is not None:
                matches = [item for item in matches if int(item["spell_id"]) == int(live["spell_id"])]
            details = next((item for item in matches if type(item.get("slot")) is int
                            and 0 <= item["slot"] < len(keys) and keys[item["slot"]]), None)
            if details is None:
                continue
            slot = details["slot"]
            if details.get("states_criterion"):
                continue
            targeting = model.targeting
            target_updates = {}
            for live_key, model_key in (("min_range", "min_range"), ("range", "max_range"),
                                        ("requires_los", "los"), ("cast_in_line", "line"),
                                        ("cast_in_diagonal", "diagonal"), ("range_modifiable", "boostable"),
                                        ("needs_target", "needs_target")):
                if details.get(live_key) is not None:
                    target_updates[model_key] = details[live_key]
            if target_updates:
                targeting = replace(targeting, **target_updates)
            effects = list(model.effects)
            # Damage dice and push distances vary by spell rank and game
            # updates. The live spell-bar metadata is loaded from the local
            # assets for this character's actual spell level.
            element_actions = {"water": 96, "earth": 97, "air": 98, "fire": 99, "neutral": 100}
            live_effects = details.get("effects") or []
            for index, effect in enumerate(effects):
                if effect.kind == "damage":
                    action_id = element_actions.get(effect.element)
                    live_effect = next((item for item in live_effects if item.get("action_id") == action_id
                                        and isinstance(item.get("min"), (int, float))
                                        and isinstance(item.get("max"), (int, float))
                                        and 0 < item["min"] <= item["max"]), None)
                    if live_effect:
                        critical = next((item for item in details.get("critical_effects") or []
                                         if item.get("action_id") == action_id
                                         and isinstance(item.get("min"), (int, float))
                                         and isinstance(item.get("max"), (int, float))
                                         and 0 < item["min"] <= item["max"]), None)
                        effects[index] = replace(effect, min=float(live_effect["min"]), max=float(live_effect["max"]),
                                                 crit_min=float(critical["min"]) if critical else None,
                                                 crit_max=float(critical["max"]) if critical else None)
                elif effect.kind == "push":
                    live_effect = next((item for item in live_effects if item.get("action_id") == 5
                                        and isinstance(item.get("min"), (int, float)) and item["min"] > 0), None)
                    if live_effect:
                        effects[index] = replace(effect, value=int(live_effect["min"]))
                elif effect.kind in {"range_buff", "min_range_buff"} and name == "tirs eloignes":
                    # Current game assets encode one per-spell adjustment for
                    # Tirs Éloignés: action 281 is maximum range, 280 is
                    # minimum range. These are not cumulative copies of a
                    # global bonus. When values differ, use the conservative
                    # bound because the solver cannot yet represent each
                    # offensive spell's individual modifier.
                    action_id = 281 if effect.kind == "range_buff" else 280
                    entries = [item for item in live_effects if item.get("action_id") == action_id
                               and item.get("target_mask") == "C" and isinstance(item.get("value"), int)]
                    values = {item["value"] for item in entries}
                    if values:
                        value = min(values) if effect.kind == "range_buff" else max(values)
                    else:
                        value = effect.value
                    effects[index] = replace(effect, value=value, turns=1)
            updates = {"key": str(keys[slot]), "targeting": targeting, "effects": effects,
                       "spell_id": int(details["spell_id"]),
                       "friendly_damage_zones": direct_friendly_damage_zones(live if live and live.get("effects") else details)}
            if isinstance(details.get("critical_hit_probability"), (int, float)):
                updates["crit"] = max(0.0, min(1.0, float(details["critical_hit_probability"]) / 100))
            if isinstance(details.get("ap_cost"), int) and details["ap_cost"] > 0:
                updates["pa"] = details["ap_cost"]
            for live_key, model_key in (("max_cast_turn", "per_turn"), ("max_cast_target", "per_target")):
                if isinstance(details.get(live_key), int) and details[live_key] > 0:
                    updates[model_key] = details[live_key]
            if isinstance(details.get("min_cast_interval"), int) and details["min_cast_interval"] >= 0:
                updates["cooldown"] = max(details["min_cast_interval"], int(details.get("global_cooldown") or 0))
            if isinstance(details.get("initial_cooldown"), int) and details["initial_cooldown"] >= 0:
                updates["initial_cooldown"] = details["initial_cooldown"]
            out.append(replace(model, **updates))
        else:
            out.append(model)
    # Do not limit the character to a hard-coded class list. Add supported
    # offensive spells learned by this character and placed on the active
    # bar, even when no hand-written model exists for their class.
    represented = {model.spell_id for model in out if model.spell_id is not None}
    for shortcut in main_bar:
        spell_id = int(shortcut["spell_id"])
        live = by_id.get(spell_id)
        if live is None or live.get("available") is False:
            continue
        details = {**shortcut, **{k: v for k, v in live.items() if v is not None}}
        name = norm(str(details.get("name") or ""))
        slot = shortcut.get("slot")
        if not name or spell_id in represented or not isinstance(slot, int) or not 0 <= slot < len(keys) or not keys[slot]:
            continue
        key = str(keys[slot])
        model = _model_live_survival_beacon(details, key) or _model_live_offensive_spell(details, key)
        if model is not None:
            out.append(model)
            represented.add(spell_id)
    return out


def spells_for(cfg: dict, character_class: str, config_dir=None) -> tuple[str, list[Spell]]:
    """Role from the class table; spells from config/spells_<class>.json when it exists
    (read from in-game tooltips), else the class table's placeholder spells."""
    role, raw = _raw_spells(cfg, character_class, config_dir)
    spells = []
    for s in raw:
        try:
            spells.append(Spell.from_json(s))
        except (TypeError, KeyError):
            continue  # incomplete entry (e.g. tooltip missing the PA cost): skip it
    return role, spells


@dataclass
class Cast:
    spell: Spell
    target_cell: int
    target_id: str
    damage: float


@dataclass
class TurnPlan:
    move_to: int | None                       # cell to walk to first (None = stay)
    casts: list[Cast] = field(default_factory=list)
    move_after: int | None = None             # cell to walk to after casting (kiting)
    score: float = 0.0
    why: str = ""


class FightSolver:
    def __init__(self, grid: Grid, spells: list[Spell], role: str = "melee", keep_distance: int = 0):
        self.grid = grid
        self.spells = spells
        self.role = role
        self.keep_distance = keep_distance

    def can_cast(self, spell: Spell, src: int, dst: int, blockers: set[int]) -> bool:
        d = self.grid.distance(src, dst)
        if not (spell.min_range <= d <= spell.max_range):
            return False
        if spell.line and not self.grid.in_line(src, dst):
            return False
        if spell.los and not self.grid.has_los(src, dst, blockers - {src, dst}):
            return False
        return True

    def _casts_from(self, src: int, pa: int, enemies: list[Fighter], blockers: set[int],
                    refused: set[tuple[str, int]], focus: str | None, limit: int = 4) -> tuple[list[Cast], float]:
        """Best cast sequence from one cell (small exhaustive search over spell/target
        multisets; few spells and few enemies so this stays tiny)."""
        options = []
        for sp in self.spells:
            if sp.kind != "damage" or sp.damage <= 0:
                continue
            for e in enemies:
                if e.cell is None or (sp.name, e.cell) in refused:
                    continue
                if self.can_cast(sp, src, e.cell, blockers):
                    options.append((sp, e))
        if not options:
            return [], 0.0
        best: tuple[list[Cast], float] = ([], 0.0)
        for n in range(1, limit + 1):
            for combo in itertools.combinations_with_replacement(range(len(options)), n):
                cost = sum(options[i][0].pa for i in combo)
                if cost > pa:
                    continue
                per_turn: dict[str, int] = {}
                per_target: dict[tuple[str, str], int] = {}
                ok = True
                for i in combo:
                    sp, e = options[i]
                    per_turn[sp.name] = per_turn.get(sp.name, 0) + 1
                    per_target[(sp.name, e.id)] = per_target.get((sp.name, e.id), 0) + 1
                    if per_turn[sp.name] > sp.per_turn or per_target[(sp.name, e.id)] > sp.per_target:
                        ok = False
                        break
                if not ok:
                    continue
                score, casts = self._score_casts([options[i] for i in combo], focus)
                if score > best[1] + 1e-9:
                    best = (casts, score)
        return best

    @staticmethod
    def _score_casts(seq: list[tuple[Spell, Fighter]], focus: str | None) -> tuple[float, list[Cast]]:
        hp_left: dict[str, float] = {}
        score = 0.0
        casts = []
        # kill order: lowest HP first, so finishing blows come before spreading damage
        for sp, e in sorted(seq, key=lambda t: (t[1].hp if t[1].hp is not None else 1e9)):
            left = hp_left.get(e.id, float(e.hp) if e.hp is not None else 1e9)
            if left <= 0:
                score -= 1.0  # wasted on a dead target
                casts.append(Cast(sp, e.cell, e.id, 0.0))  # type: ignore[arg-type]
                continue
            dealt = min(sp.damage, left)
            hp_left[e.id] = left - dealt
            gain = dealt + (25.0 if hp_left[e.id] <= 0 else 0.0)
            if focus and focus.casefold() in e.name.casefold():
                gain *= 1.5
            score += gain
            casts.append(Cast(sp, e.cell, e.id, dealt))  # type: ignore[arg-type]
        return score, casts

    def _safety(self, cell: int, enemies: list[Fighter]) -> float:
        """Penalty for ending next to enemies (ranged) / reward for being close (melee)."""
        ds = [self.grid.distance(cell, e.cell) for e in enemies if e.cell is not None]
        if not ds:
            return 0.0
        dmin = min(ds)
        if self.role == "ranged":
            reach = max((s.max_range for s in self.spells if s.kind == "damage"), default=1)
            # stay out of melee, but come within spell range for next turn
            return -4.0 * max(0, self.keep_distance - dmin) - 0.5 * max(0, dmin - reach)
        return -0.5 * dmin

    def plan(self, fight: FightState, pa: int, pm: int, refused: set[tuple[str, int]] = frozenset(),
             focus: str | None = None, style: str = "aggressive") -> TurnPlan:
        me = fight.me()
        if me is None or me.cell is None:
            return TurnPlan(None, why="own fighter not found")
        enemies = [e for e in fight.enemies() if e.cell is not None]
        occupied = {f.cell for f in fight.fighters if f.cell is not None and not f.is_self}
        blockers = set(fight.blocked_cells) | occupied
        reach = self.grid.reachable(me.cell, max(0, pm), fight.blocked_cells, occupied,
                                    tacklers={int(e.cell) for e in enemies if e.cell is not None})
        safety_w = 2.0 if style == "defensive" else 1.0
        best = TurnPlan(None, score=float("-inf"))
        for cell, steps in reach.items():
            casts, dmg = self._casts_from(cell, pa, enemies, blockers, set(refused), focus)
            left_pm = pm - steps
            after, after_score = None, self._safety(cell, enemies)
            if self.role == "ranged" and left_pm > 0:
                # kite with the leftover PM after casting
                occ2 = occupied
                for c2, s2 in self.grid.reachable(cell, left_pm, fight.blocked_cells, occ2,
                                                   tacklers={int(e.cell) for e in enemies if e.cell is not None}).items():
                    sc = self._safety(c2, enemies)
                    if sc > after_score + 1e-9:
                        after, after_score = (c2 if c2 != cell else None), sc
            score = dmg + safety_w * after_score - 0.05 * steps
            if score > best.score + 1e-9:
                best = TurnPlan(cell if cell != me.cell else None, casts, after, score)
        if best.score == float("-inf"):
            return TurnPlan(None, why="no reachable cell")
        best.why = (f"{len(best.casts)} cast(s) for {sum(c.damage for c in best.casts):.0f} dmg"
                    + (f", move to {best.move_to}" if best.move_to is not None else "")
                    + (f", then kite to {best.move_after}" if best.move_after is not None else ""))
        return best


def _fold(s: str) -> str:
    import unicodedata

    t = unicodedata.normalize("NFKD", s)
    return "".join(ch for ch in t if not unicodedata.combining(ch)).casefold()


def _new_cast_in_log(before: GameState, now: GameState, spell: str) -> bool:
    """The chat shows one more '<us> lance <spell>' line than before (real client)."""
    from ..perception.fight_real import casts_in_log

    def n(st: GameState) -> int:
        lines = getattr(st.fight, "log", None) if st.fight else None
        return sum(1 for _, sp in casts_in_log(lines or []) if _fold(sp) == _fold(spell))

    return bool(getattr(now.fight, "log", None)) and n(now) > n(before)


def _me(state: GameState) -> Fighter | None:
    return state.fight.me() if state.fight else None


class FightTurnSkill:
    """Plays our turns until the fight ends. One action per step; re-plans every step with
    the FightSession / TurnSolver (spell effect model + threat map)."""

    name = "fight"

    def __init__(self, cfg: dict, character_class: str, strategy_hook: Callable[[GameState], dict] | None = None,
                 clock: Callable[[], float] = time.monotonic, turn_seconds: float = 30.0, config_dir=None,
                 book=None):
        from .threat import MonsterBook

        self.cfg = cfg
        self.role, self.models = models_for(cfg, character_class, config_dir)
        self.keys = cfg["keys"]
        self.budget = float(cfg["fight"].get("turn_budget_frac", 0.7)) * turn_seconds
        self.hook = strategy_hook
        self.book = book if book is not None else MonsterBook()
        self.clock = clock
        self.session = None
        self.in_turn = False
        self.turn_started = 0.0
        self.refused: set[tuple[str, int]] = set()
        self.armed = None
        self.last_plan = None
        fc = cfg.get("fight", {})
        self.max_pa = int(fc.get("max_pa", 6))
        self.max_pm = int(fc.get("max_pm", 3))
        self.pa_left = self.max_pa                 # tracked when the HUD can't be read
        self.pm_left = self.max_pm
        self.end_button = None                     # FIN DE TOUR, when perception sees it
        self.refused_moves: set[int] = set()       # cells a move to failed this turn (hole, crate...)
        self.fails_in_row = 0
        self.max_fails_in_row = int(fc.get("end_turn_after_failures", 2))
        self.end_at_timer_s = float(fc.get("end_turn_at_timer_s", 4.0))

    @property
    def strategy(self) -> dict | None:
        return self.session.strategy if self.session is not None else None

    def _ensure_session(self, state: GameState):
        from .combat import FightSession

        if self.session is None:
            strategy: dict = {}
            if self.hook is not None:  # optional strategist: once per fight, never per action
                try:
                    strategy = dict(self.hook(state) or {})
                except Exception as e:  # the hook is optional; never let it break the fight
                    strategy = {"error": str(e)}
            self.session = FightSession(self.models, self.role, self.book, state.character.level or 1, strategy)

    def _new_turn(self) -> None:
        if not self.in_turn:
            self.in_turn = True
            self.turn_started = self.clock()
            self.refused = set()
            self.refused_moves: set[int] = set()
            self.fails_in_row = 0
            self.armed = None
            self.pa_left, self.pm_left = self.max_pa, self.max_pm
            self.session.start_turn()

    def step(self, state: GameState, ctx: PlanContext) -> StepOrOutcome:
        f = state.fight
        if state.screen != "fight" or f is None:
            return Outcome("done", "not in a fight")
        if f.phase == "ended":
            return Outcome("done", "fight ended")
        if f.phase == "placement":
            return wait("placement phase (placement skill)")
        if f.phase != "my_turn":
            self.armed = None
            self.in_turn = False
            return wait("enemy turn")
        self._ensure_session(state)
        self._new_turn()
        me = f.me()
        if me is None or me.cell is None:
            # the first frames of a turn often lack the rings (turn banner, camera, ring fade-in):
            # keep looking for a few seconds before asking the human
            grace = float(self.cfg.get("fight", {}).get("self_grace_s", 5.0))
            if self.clock() - self.turn_started < grace:
                return wait("looking for our fighter on the grid")
            return Outcome("ask", "cannot find own fighter on the grid")
        b = getattr(f, "button", None)
        self.end_button = b if b is not None and b.kind == "end_turn" else None
        pa = me.pa if me.pa is not None else state.character.pa
        pm = me.pm if me.pm is not None else state.character.pm
        # real client: the PA digit is often unreadable; use what we tracked this turn
        pa = self.pa_left if pa is None else min(pa, self.pa_left)
        pm = self.pm_left if pm is None else pm
        if pa is None or pm is None:
            return Outcome("ask", "PA/PM unreadable")
        if self.clock() - self.turn_started > self.budget:
            return self._end_turn("turn time budget used")
        if f.timer_s is not None and f.timer_s <= self.end_at_timer_s:
            return self._end_turn(f"turn timer at {f.timer_s:.0f}s")
        if self.fails_in_row >= self.max_fails_in_row:
            return self._end_turn(f"{self.fails_in_row} actions in a row did not land")
        grid = ctx.grid
        if self.armed is not None:
            return self._click_target(self.armed, grid, pa)
        if self.refused_moves:
            # plan around cells we failed to walk to (holes, crates the reader doesn't see)
            from dataclasses import replace as _replace
            f = _replace(f, blocked_cells=sorted(set(f.blocked_cells) | self.refused_moves))
        plan = self.session.plan(grid, f, pa, pm, self.refused)
        self.last_plan = plan
        if plan.move_to is not None and pm > 0:
            return self._move(plan.move_to, grid, me.cell, pm, plan.why)
        if plan.casts:
            c = plan.casts[0]
            self.armed = c
            return PlannedStep(
                action={"kind": "key", "key": c.spell.key, "reason": f"select {c.spell.name} ({plan.why})"},
                task=f"fight: select {c.spell.name}",
                verify=lambda before, now: now.screen == "fight" and now.fight is not None and now.fight.phase == "my_turn",
                timeout_s=1.5, meta={"skill": self.name, "op": "select", "spell": c.spell.name})
        if plan.move_after is not None and pm > 0:
            return self._move(plan.move_after, grid, me.cell, pm, "kite: " + plan.why)
        return self._end_turn("nothing useful left: " + (plan.why or "no plan"))

    def _move(self, cell: int, grid: Grid, src: int, pm: int, why: str) -> PlannedStep:
        x, y = grid.center(cell)

        def moved(before: GameState, now: GameState) -> bool:
            m = _me(now)
            return m is not None and (m.cell != src or (m.pm is not None and m.pm < pm))

        return PlannedStep(action={"kind": "click", "x": round(x, 1), "y": round(y, 1), "cell": cell, "reason": why},
                           task=f"fight: move to {cell}", verify=moved, timeout_s=5.0,
                           meta={"skill": self.name, "op": "move", "cell": cell, "from": src,
                                 "steps": grid.distance(src, cell)})

    def _click_target(self, c, grid: Grid, pa: int) -> PlannedStep:
        x, y = grid.center(c.target_cell)

        def cast_ok(before: GameState, now: GameState) -> bool:
            m = _me(now)
            now_pa = (m.pa if m is not None and m.pa is not None else now.character.pa)
            if now_pa is not None and now_pa < pa:
                return True
            if _new_cast_in_log(before, now, c.spell.name):
                return True
            tgt = next((e for e in (now.fight.fighters if now.fight else []) if e.id == c.target_id), None)
            old = next((e for e in (before.fight.fighters if before.fight else []) if e.id == c.target_id), None)
            return tgt is not None and old is not None and tgt.hp is not None and old.hp is not None and tgt.hp < old.hp

        return PlannedStep(action={"kind": "click", "x": round(x, 1), "y": round(y, 1), "cell": c.target_cell,
                                   "reason": f"cast {c.spell.name} on {c.target_id or 'cell ' + str(c.target_cell)}"},
                           # no retry: a second click on the cell, with the spell already spent,
                           # would walk us toward the enemy instead of casting
                           task=f"fight: cast {c.spell.name}", verify=cast_ok, timeout_s=5.0, retries=0,
                           meta={"skill": self.name, "op": "cast", "spell": c.spell.name, "cell": c.target_cell,
                                 "target_id": c.target_id})

    def _end_turn(self, why: str) -> PlannedStep:
        self.armed = None

        def ended(before: GameState, now: GameState) -> bool:
            return now.fight is None or now.fight.phase != "my_turn" or now.screen != "fight"

        b = self.end_button
        if b is not None:   # we can see FIN DE TOUR: click it rather than trust a key binding
            action = {"kind": "click", "x": round(b.x, 1), "y": round(b.y, 1), "reason": why + ": click FIN DE TOUR"}
        else:
            action = {"kind": "key", "key": self.keys["end_turn"], "reason": why}
        return PlannedStep(action=action, task="fight: end turn", verify=ended, timeout_s=5.0,
                           meta={"skill": self.name, "op": "end_turn"})

    def on_result(self, result: StepResult, state: GameState) -> None:
        m = result.step.meta
        if m.get("skill") != self.name:
            return
        op = m.get("op")
        # selecting a spell proves nothing landed: only casts and moves reset the count
        if op in ("cast", "move") or (op == "select" and not result.ok):
            self.fails_in_row = 0 if result.ok else self.fails_in_row + 1
        if op == "move" and not result.ok and m.get("cell") is not None:
            self.refused_moves.add(int(m["cell"]))
        if op == "select" and not result.ok:
            self.armed = None
        elif op == "cast":
            armed, self.armed = self.armed, None
            # real client: PA digit, chat log and HP bars are often unreadable, so a cast that
            # landed still times out. The target was checked in range/LoS by the solver, so
            # count it as spent (PA, per-turn use) instead of refusing the spell and ending the turn.
            assumed = not result.ok and result.reason == "timeout"
            if assumed:
                self.fails_in_row = 0
            if (result.ok or assumed) and self.session is not None:
                sp = armed.spell if armed is not None else next(s for s in self.models if s.name == m["spell"])
                self.session.record_cast(sp, m.get("target_id", ""), m.get("cell"))
                self.pa_left = max(0, self.pa_left - int(getattr(sp, "pa", 0) or 0))
            elif not result.ok:
                self.refused.add((m["spell"], int(m["cell"])))  # out of range / LoS: try something else
        elif op == "move" and result.ok:
            self.pm_left = max(0, self.pm_left - int(m.get("steps", 1)))
        elif op == "end_turn":
            self.armed = None
            if result.ok:
                self.in_turn = False

    def reset_fight(self) -> None:
        self.session = None
        self.in_turn = False
        self.armed = None
