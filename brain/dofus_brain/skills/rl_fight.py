"""Translate live combat state for the isolated RL worker and validate its decisions."""
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path

from ..game.grid import Grid
from .combat import PlannedCast, TurnPlan, cast_would_damage_ally, confirmed_target_casts, live_cast_target_valid
from .spellmodel import SpellModel, can_target, direct_friendly_damage_zones

LIVE_DIR = Path(__file__).resolve().parents[3] / "fight-rl" / "live"


def open_worker():
    spec = spec_from_file_location("dofus_rl_worker_client", LIVE_DIR / "client.py")
    module = module_from_spec(spec)
    spec.loader.exec_module(module)
    worker = module.RLFightClient(timeout_s=5.0)
    if not worker.info.get("ready"):
        worker.close()
        raise ValueError("the trained combat worker failed to load")
    return worker


def keyed_bar_spells(spells, shortcuts, keys):
    slots = {entry.get("spell_id") for entry in shortcuts
             if entry.get("bar") == 1 and entry.get("kind") == "spell"
             and type(entry.get("slot")) is int and 0 <= entry["slot"] < len(keys) and keys[entry["slot"]]}
    return [spell for spell in spells if spell.get("spell_id") in slots and spell.get("available") is not False]


def reachable_walks(grid, fight, pm, walkable):
    me = next(f for f in fight.fighters if f.is_self)
    occupied = {f.cell for f in fight.fighters if f.cell is not None and not f.is_self}
    tacklers = {f.cell for f in fight.fighters if f.cell is not None and not f.is_self and f.team != "ally"}
    blocked = set(range(grid.n_cells)) - set(walkable) | set(fight.blocked_cells)
    reachable = grid.reachable(me.cell, pm, blocked, occupied, tacklers=tacklers)
    return {cell for cell, steps in reachable.items() if steps > 0}


def _actor_cells(event, actor_id):
    kind = event.get("kind")
    if kind == "movement" and event.get("actor_id") == actor_id:
        return [*(event.get("path_cells") or ()), event.get("end_cell")]
    if kind in {"slide", "teleport"} and event.get("target_id") == actor_id:
        return [event.get("start_cell"), event.get("end_cell")]
    if kind == "fighter_dispositions":
        return [row.get("cell") for row in event.get("dispositions", ()) if row.get("actor_id") == actor_id]
    if kind == "fighter_synchronize":
        return [row.get("cell") for row in event.get("fighters", ()) if row.get("id") == actor_id]
    if kind in {"fighter_show", "fighter_refresh", "fighter_update", "placement_update"}:
        row = event.get("fighter") or {}
        if event.get("actor_id", row.get("id")) == actor_id:
            return [event.get("cell", row.get("cell"))]
    return []


def _turn_memory(events, actor_id, current_cell, session):
    # Find this turn's boundary before looking for the preceding position.
    # A sparse capture can still use the positions observed across snapshots.
    visited = set()
    moves = 0
    for index in range(len(events) - 1, -1, -1):
        event = events[index]
        kind = event.get("kind")
        if kind == "turn_marker":
            if event.get("actor_id") == actor_id:
                for prior_index in range(index - 1, -1, -1):
                    prior = events[prior_index]
                    if prior.get("kind") in {"context_creation", "fight_result"}:
                        break
                    cells = _actor_cells(prior, actor_id)
                    confirmed = next((cell for cell in reversed(cells) if isinstance(cell, int) and 0 <= cell < 560), None)
                    if confirmed is not None:
                        session.turn_start_cell = confirmed
                        break
                session.visited_cells.update(visited)
            break
        if kind in {"context_creation", "fight_result", "turn_end"}:
            break
        if kind == "movement" and event.get("actor_id") == actor_id and event.get("start_cell") != event.get("end_cell"):
            moves += 1
        visited.update(cell for cell in _actor_cells(event, actor_id) if isinstance(cell, int) and 0 <= cell < 560)
    if session.turn_start_cell is None:
        session.turn_start_cell = current_cell
    session.visited_cells.update((session.turn_start_cell, current_cell))
    return moves


def _turn_order(raw, rows, own_id):
    by_id = {row["id"]: row for row in rows}
    order = list(dict.fromkeys(str(ident) for ident in raw.get("order") or () if str(ident) in by_id))
    roots = {ident for ident, row in by_id.items() if row.get("summoner_id") not in by_id}
    if not order:
        cycle = []
        for event in reversed(raw.get("events") or ()):
            if event.get("kind") in {"context_creation", "fight_result"}:
                break
            if event.get("kind") != "turn_marker":
                continue
            ident = str(event.get("actor_id"))
            if ident == own_id and cycle:
                # Only infer an order after observing all live non-summons
                # between two of our turns in this fight.
                cycle_roots = [actor for actor in cycle if actor in roots]
                if cycle[0] == own_id and len(cycle_roots) == len(roots) and set(cycle_roots) == roots:
                    order = list(dict.fromkeys([own_id, *reversed(cycle[1:])]))
                break
            if ident in by_id:
                cycle.append(ident)
    if not order:
        return []

    # Keep wire order where observed. A newly summoned fighter precedes its
    # older siblings, as in the worker's initiative insertion rule.
    def with_summons(owner):
        children = [row["id"] for row in reversed(rows) if row.get("summoner_id") == owner]
        children.sort(key=lambda ident: order.index(ident) if ident in order else -1)
        yield owner
        for child in children:
            yield from with_summons(child)

    return [actor for ident in order if ident in roots for actor in with_summons(ident)]


def _fighter_buffs(actor, session, spell_info):
    buffs, spell_buffs = [], []
    for effect in actor.get("buffs") or ():
        if not any(key in effect for key in ("stats", "state", "modified_spell_id", "shield")):
            continue
        spell_id, effect_id = effect.get("spell_id"), effect.get("effect_id")
        if "turns" in effect:
            turns = effect["turns"]
        else:
            cache = session.buff_durations
            if spell_id not in cache and spell_info is not None and spell_id is not None:
                cache[spell_id] = {row["action_id"]: row["duration"] for row in spell_info(spell_id).get("effects", ())
                                   if type(row.get("duration")) is int and row["duration"] != 0}
            duration = cache.get(spell_id, {}).get(effect_id, 1)
            elapsed = actor.get("turn_count", 0) - effect.get("applied_turn", 0)
            # The add/remove packets determine presence. The spell data
            # supplies nominal duration where we don't have a live counter.
            turns = duration if duration < 0 else max(1, duration - elapsed)
        payload = {key: effect[key] for key in ("source", "spell_id", "effect_id", "stats", "state", "shield")
                   if effect.get(key) is not None}
        payload["turns"] = turns
        if effect.get("modified_spell_id") is not None:
            # The worker applies these per-spell effects by replaying the
            # current turn's self-cast. An inert entry in buffs would stop it.
            spell_buffs.append({**payload, "modified_spell_id": effect["modified_spell_id"], "value": effect.get("value")})
        else:
            buffs.append(payload)
    return buffs, spell_buffs


def _current_shield(actor, buffs):
    total = actor.get("shield_points")
    if total is None:
        return sum(buff.get("shield", 0) for buff in buffs)

    # Live updates give the aggregate, while the simulator absorbs shields
    # in buff order. Keep the unspent amounts on the newest buffs first.
    remaining = total
    for buff in reversed(buffs):
        if "shield" in buff:
            buff["shield"] = min(remaining, buff["shield"])
            remaining -= buff["shield"]
    buffs[:] = [buff for buff in buffs if "shield" not in buff or buff["shield"] > 0 or "stats" in buff or "state" in buff]
    if remaining:
        # A fresh roster can include existing shields without their add packets.
        buffs.insert(0, {"shield": remaining, "turns": 1})
    return total


def policy_snapshot(fight, raw, session, breed, pa, pm, walkable, action_count, movement_cells, *,
                    spell_info=None, live_spells=None, character_id=None, character_level=None,
                    character_spells=None):
    actors = {str(f["id"]): f for f in raw.get("fighters", ()) if f.get("id") is not None}
    spell_rows = {spell["spell_id"]: spell for spell in live_spells or ()
                  if type(spell.get("spell_id")) is int and spell.get("available") is not False}
    spell_models = {spell.spell_id: spell for spell in session.spells if spell.spell_id is not None}
    spell_ids = list(spell_rows if live_spells is not None else spell_models)
    blocked = set(fight.blocked_cells)
    rows = []
    for f in fight.fighters:
        if f.cell is None or f.team == "unknown" or f.hp is not None and f.hp <= 0:
            continue
        actor = actors.get(f.id, {})
        is_character = f.id == str(character_id) if character_id is not None else f.is_self
        row = {key: actor[key] for key in ("breed", "monster_id", "grade", "level", "invisible", "companion_id")
               if actor.get(key) is not None}
        for key in ("summoner_id", "owner_id"):
            if actor.get(key) is not None:
                row[key] = str(actor[key])
        buffs, spell_buffs = _fighter_buffs(actor, session, spell_info)
        shield_points = _current_shield(actor, buffs)
        characteristics = dict(f.characteristics)
        for key, value in (actor.get("buff_stat_base") or {}).items():
            if key not in {"pa", "pm"}:
                characteristics[key] = value
        row.update(id=f.id, name=f.name, cell=f.cell, team=f.team, is_self=is_character,
                   shield=shield_points, shield_points=shield_points, states=actor.get("states") or [],
                   pa=actor.get("pa_current", actor.get("pa_effective", f.pa)),
                   pm=actor.get("pm_current", actor.get("pm_effective", f.pm)),
                   characteristics=characteristics, buffs=buffs)
        if f.hp is not None:
            row["hp"] = f.hp
        if f.hp_max is not None:
            row.update(hp_max=f.hp_max, max_hp=f.hp_max)
        if is_character:
            row.update(breed=breed, level=character_level or session.level)
            if character_spells is not None:
                row["spells"] = [spell["spell_id"] for spell in character_spells]
        if is_character or "companion_id" in row:
            row.update(pa_max=actor.get("pa", f.pa), pm_max=actor.get("pm", f.pm))
        if spell_buffs:
            row["spell_buffs"] = spell_buffs
        if f.is_self:
            if session.turn_start_pa is None:
                session.turn_start_pa = f.pa if f.pa is not None else pa
            if session.turn_start_pm is None:
                session.turn_start_pm = f.pm if f.pm is not None else pm
            moves = _turn_memory(raw.get("events") or (), int(f.id), f.cell, session)
            target_casts = {}
            for (spell_id, target), count in confirmed_target_casts(
                    raw.get("events") or [], int(f.id), session.native_cast_targets).items():
                target_casts.setdefault(str(spell_id), {})[target] = count
            cooldowns = {}
            casts = {}
            for ident in spell_ids:
                details = spell_rows.get(ident, {})
                model = spell_models.get(ident)
                key = f"spell:{ident}"
                casts[str(ident)] = max(session.used.get(key, 0), session.observed_used.get(key, 0))
                last = session.last_cast_turn.get(key)
                initial = model.initial_cooldown if model else int(details.get("initial_cooldown") or 0)
                cooldown = model.cooldown if model else max(int(details.get("min_cast_interval") or 0),
                                                           int(details.get("global_cooldown") or 0))
                left = max(initial - session.turn + 1, cooldown - (session.turn - last) if last is not None else 0)
                if left > 0:
                    cooldowns[str(ident)] = left
            row.update(pa=pa, pm=pm,
                       pa_max=session.turn_start_pa, pm_max=session.turn_start_pm,
                       turn_start_cell=session.turn_start_cell, visited_cells=sorted(session.visited_cells),
                       spells=spell_ids,
                       cooldowns=cooldowns, casts_this_turn=casts, casts_by_target_this_turn=target_casts,
                       moves_this_turn=moves)
        rows.append(row)
    opaque = set(fight.los_blocked_cells)
    acting_id = next((f.id for f in fight.fighters if f.is_self), None)
    if not any(row["id"] == acting_id for row in rows):
        raise ValueError("the acting fighter has no confirmed cell or team")
    own_id = next((row["id"] for row in rows if row["is_self"]), acting_id)
    return {"turn": session.turn, "acting_id": acting_id, "walkable_cells": sorted(set(walkable) - blocked),
            "blocked_cells": sorted(blocked | opaque), "los_blocked_cells": sorted(opaque), "fighters": rows,
            "order": _turn_order(raw, rows, own_id),
            "movement_cells": sorted(movement_cells),
            "actions_this_turn": action_count,
            **{key: raw[key] for key in ("glyphs", "traps") if key in raw}}


def check_target_cast_limit(spell, target_id, counts):
    if (spell.spell_id is not None and target_id is not None
            and counts.get((spell.spell_id, str(target_id)), 0) >= spell.per_target):
        raise ValueError(f"{spell.name} reached its {spell.per_target}-cast limit on target {target_id} this turn")


def policy_plan(action, grid, fight, session, pa, pm, walkable):
    if action.get("why"):
        raise ValueError(action["why"])
    kind = action.get("kind")
    if kind == "end_turn":
        return TurnPlan(None, why="Trained model ends turn")
    cell = action.get("cell")
    if type(cell) is not int or cell not in fight.targetable_cells:
        raise ValueError("invalid combat cell")
    me = next(f for f in fight.fighters if f.is_self)
    occupied = {f.cell for f in fight.fighters if f.cell is not None and not f.is_self}
    if kind == "move":
        if cell not in reachable_walks(grid, fight, pm, walkable):
            raise ValueError("model move is unreachable without risking tackle")
        return TurnPlan(cell, why="Trained model move")
    if kind != "cast":
        raise ValueError("unknown model action")
    spell = next((s for s in session.available() if s.spell_id == action.get("spell_id")), None)
    if (spell is None or spell.pa > pa
            or session.observed_used.get(spell.tracking_key, 0) >= spell.per_turn):
        raise ValueError("model spell is unavailable")
    target = str(action["target"]) if spell.offensive and action.get("target") is not None else ""
    center_target = next((f.id for f in fight.fighters if f.cell == cell), None)
    check_target_cast_limit(spell, center_target, session.target_casts)
    if session.per_target.get((spell.tracking_key, center_target or cell), 0) >= spell.per_target:
        raise ValueError("model cast exceeds the per-target limit")
    cast = PlannedCast(spell, cell, target, 0)
    if cast_would_damage_ally(grid, cast, me, fight.fighters):
        raise ValueError(f"{spell.name} at cell {cell} would hit an ally")
    if not live_cast_target_valid(grid, cast, me, fight.fighters):
        raise ValueError(f"{spell.name} at cell {cell} has no valid live target")
    stat_range = int(me.characteristics.get("range", 0))
    if not can_target(grid, spell, me.cell, cell, set(fight.los_blocked_cells) | occupied,
                      occupied | {me.cell}, session.range_bonus, session.min_range_bonus, stat_range):
        details = f"distance {grid.distance(me.cell, cell)}, range bonuses {session.min_range_bonus:+d} min/{session.range_bonus:+d} max"
        raise ValueError(f"{spell.name} at cell {cell} fails live range or targeting ({details})")
    return TurnPlan(None, [cast], why="Trained model cast")


def worker_validated_cast(action, fight, pa, spells, shortcuts, keys, *, target_casts=None):
    """Bind a worker-only cast to a real learned spell and a live shortcut."""
    ident, cell = action.get("spell_id"), action.get("cell")
    if type(ident) is not int or type(cell) is not int or cell not in fight.targetable_cells:
        raise ValueError("invalid combat spell or cell")
    spell = next((row for row in spells if row.get("spell_id") == ident and row.get("available") is not False), {})
    cost = spell.get("ap_cost")
    if type(cost) is not int or not 0 <= cost <= pa or not spell.get("name"):
        raise ValueError(f"spell {ident} is unavailable with {pa} AP")
    slot = next((row["slot"] for row in shortcuts if row.get("kind") == "spell" and row.get("bar") == 1
                 and row.get("spell_id") == ident and type(row.get("slot")) is int
                 and 0 <= row["slot"] < len(keys) and keys[row["slot"]]), None)
    if slot is None:
        raise ValueError(f"{spell['name']} has no live shortcut")
    target_id = action.get("target")
    target = next((f for f in fight.fighters if f.id == str(target_id)), None)
    if target_id is not None and (target is None or target.cell != cell or (target.hp is not None and target.hp <= 0)):
        raise ValueError(f"{spell['name']} target moved or disappeared")
    limit = spell.get("max_cast_target")
    metadata = SpellModel(spell["name"], keys[slot], cost, spell_id=ident,
                          friendly_damage_zones=direct_friendly_damage_zones(spell),
                          per_target=limit if type(limit) is int and limit > 0 else 99)
    center_target = next((f.id for f in fight.fighters if f.cell == cell), None)
    check_target_cast_limit(metadata, center_target, target_casts or {})
    cast = PlannedCast(metadata, cell, str(target_id) if target is not None else "", 0)
    if (caster := fight.me()) is not None and cast_would_damage_ally(Grid(), cast, caster, fight.fighters):
        raise ValueError(f"{spell['name']} at cell {cell} would hit an ally")
    return TurnPlan(None, [cast], why="Trained model cast validated by the worker")


def first_plan_action(plan):
    """The native runner dispatches one action, in this order, per snapshot."""
    if plan.move_to is not None:
        return {"kind": "move", "cell": plan.move_to}
    if plan.casts:
        cast = plan.casts[0]
        return {"kind": "cast", "spell_id": cast.spell.spell_id, "spell": cast.spell.name, "cell": cast.target_cell}
    if plan.move_after is not None:
        return {"kind": "move", "cell": plan.move_after}
    return {"kind": "end_turn"}
