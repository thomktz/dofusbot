"""Passive Dofus 3.8 schemas verified against an in-game login capture."""
from __future__ import annotations

from dataclasses import dataclass, field

from .network_scan import (
    COMBAT_CHARACTERISTICS,
    FIGHT_BUFF_STATS,
    NetworkCharacter,
    NetworkDialog,
    NetworkGroup,
    NetworkInventory,
    NetworkJob,
    NetworkMember,
    NetworkPlayer,
    NetworkProtocolEvent,
    NetworkScan,
    _MONSTER_CATALOG,
    _MONSTER_XP,
    _fields,
    _packed_varints,
    _signed,
)


def _wire_fields(blob):
    return _fields(blob) if isinstance(blob, bytes) else []


def _parts(blob):
    return {number: value for number, _, value in _wire_fields(blob)}


def _name(blob):
    if not isinstance(blob, bytes):
        return None
    try:
        value = blob.decode("utf-8")
    except UnicodeDecodeError:
        return None
    return value if value and value.isprintable() else None


def _selection(blob):
    success = _parts(_parts(blob).get(1, b""))
    selected = _parts(success.get(2, b""))
    details = _parts(selected.get(2, b""))
    ident, level, name = selected.get(1), details.get(1), _name(details.get(2))
    if type(ident) is int and ident > 0 and type(level) is int and 1 <= level <= 200 and name:
        return ident, level, name
    return None


def _selection_appearance(blob):
    selected = _parts(_parts(_parts(blob).get(1)).get(2))
    details = _parts(selected.get(2))
    appearance = _parts(details.get(5))
    breed = appearance.get(6)
    look = _parts(_parts(appearance.get(2)).get(5))
    if look.get(2) == 2:
        # The mount is the outer look. The carried character has its own skin.
        look = _parts(look.get(3))
    skins = look.get(1)
    if type(breed) is int and breed > 0 and isinstance(skins, bytes):
        return breed, _packed_varints(skins)
    return None, []


def _map_id(blob):
    fields = _parts(blob)
    map_id, subarea = fields.get(11), fields.get(15)
    if type(map_id) is int and map_id > 0 and type(subarea) is int and subarea > 0:
        return map_id
    return None


def is_current_build(events):
    # Aliases can be reused across releases. Match the login success or map
    # envelope shape before switching the entire stream to the 3.8 schema.
    return any((alias == "kxo" and _selection(blob)) or (alias == "jrj" and _map_id(blob))
               for _, alias, blob in events)


def _counts(blob):
    fields = _parts(blob)
    maximum, current = fields.get(2), fields.get(1, 0)
    if type(maximum) is int and type(current) is int and 0 <= current <= maximum:
        return {"current": current, "max": maximum}
    return None


def _active_quest(entry):
    ident = entry.get(1)
    if type(ident) is not int or ident <= 0:
        return None
    details = _wire_fields(entry.get(2))
    step_id = next((v for n, w, v in details if n == 3 and w == 0 and v > 0), None)
    if step_id is None:
        return None
    objectives = []
    for field, objective_wire, value in details:
        if (field, objective_wire) != (1, 2):
            continue
        objective = _parts(value)
        objective_id, pending = objective.get(3), objective.get(2, 0)
        if type(objective_id) is not int or objective_id <= 0 or pending not in (0, 1):
            return None
        params = [text for n, w, v in _fields(value) if n == 4 and w == 2 and (text := _name(v))]
        objectives.append({"objective_id": objective_id, "protocol_pending": bool(pending),
                           "reached": not pending, "params": params,
                           "completion": _counts(objective.get(1, b""))})
    return {"quest_id": ident, "step_id": step_id, "objectives": objectives}


def _journal(blob):
    active, completed = {}, set()
    for number, wire, record in _fields(blob):
        if wire != 2 or number not in (1, 4):
            continue
        entry = _parts(record)
        if number == 1:
            ident = entry.get(1)
            if type(ident) is not int or ident <= 0:
                return None
            completed.add(ident)
        elif quest := _active_quest(entry):
            active[quest["quest_id"]] = quest
        else:
            return None
    return active, completed


def _stat_totals(records):
    totals, available = {}, {}
    for record in records:
        entry = _parts(record)
        stat = entry.get(5, 0)
        for variant in (2, 3, 4):
            if variant not in entry:
                continue
            components = {n: _signed(value) for n, wire, value in _wire_fields(entry[variant]) if wire == 0}
            totals[stat] = sum(components.values())
            if variant == 2:
                # The positive spent counter mirrors the negative adjustment.
                # Equipment and the base stat are separate components.
                totals[stat] -= components.get(1, 0) + components.get(6, 0)
                available[stat] = max(0, totals[stat] + components.get(6, 0))
            break
    return totals, available


def _life(stats):
    if {0, 11, 97} <= stats.keys():
        maximum = stats[0] + stats[11]
        current = maximum + stats[97]
        if maximum > 0 and 0 <= current <= maximum:
            return {"hp": current, "hp_max": maximum}
    return {}


def _stats(character, blob):
    fields = _wire_fields(_parts(blob).get(3, b""))
    scalars = {n: v for n, w, v in fields if w == 0}
    xp, floor, ceiling = scalars.get(4), scalars.get(5, 0), scalars.get(10)
    if xp is not None and ceiling is not None and 0 <= floor <= xp <= ceiling:
        character.experience, character.experience_floor, character.experience_next = xp, floor, ceiling
    stats, available = _stat_totals(record for number, wire, record in fields if (number, wire) == (6, 2))
    character.pa = available.get(1, stats.get(1, character.pa))
    character.pm = available.get(23, stats.get(23, character.pm))
    character.energy_points = stats.get(29, character.energy_points)
    for key, value in _life(stats).items():
        setattr(character, key, value)
    character.characteristics.update({name: stats[stat] for stat, name in COMBAT_CHARACTERISTICS.items()
                                      if stat in stats})


def _actor(blob):
    fields = _parts(blob)
    raw_id = fields.get(1)
    if type(raw_id) is not int:
        return None
    ident = _signed(raw_id)
    cell = _parts(fields.get(2, b"")).get(4, 0)
    cell = cell if type(cell) is int and 0 <= cell <= 559 else None
    variants = _parts(_parts(fields.get(3, b"")).get(3, b""))
    player_name = _name(_parts(variants.get(6, b"")).get(2))
    npc_id = _parts(variants.get(9, b"")).get(5)
    kind, metadata = "unknown", {}
    if player_name:
        kind = "player"
    elif type(npc_id) is int and npc_id > 0:
        kind, metadata = "npc", {"npc_id": npc_id}
    elif 2 in variants:
        roster = _wire_fields(_parts(variants[2]).get(2))
        members = []
        for n, w, record in roster:
            if w != 2 or n not in (1, 2):
                continue
            member = _parts(record)
            monster_id, level, grade = member.get(5), member.get(4), member.get(1)
            if not all(type(value) is int and value > 0 for value in (monster_id, level, grade)):
                continue
            catalog = _MONSTER_CATALOG.get(monster_id, {})
            members.append({"monster_id": monster_id, "raw_field_4": grade, "level_override": level,
                            "name": catalog.get("name"), "levels": catalog.get("levels", []),
                            "xp_levels": _MONSTER_XP.get(monster_id, [])})
        if members:
            kind, metadata = "monster_group", {"members": members}
    return {"entity_id": ident, "cell": cell, "kind": kind, "name": player_name, "metadata": metadata}


def _interactive(blob):
    fields = _parts(blob)
    ident = fields.get(5)
    if type(ident) is not int or ident <= 0:
        return None
    skills = []
    for n, w, record in _fields(blob):
        if (n, w) != (2, 2):
            continue
        skill = _parts(record)
        if type(skill.get(3)) is int and skill[3] > 0:
            skills.append({"skill_id": skill[3], "skill_instance_uid": skill.get(4), "name_id": skill.get(2)})
    element_type = fields.get(6)
    return {"id": ident, "type_id": _signed(element_type) if type(element_type) is int else None,
            "cell": None, "skills": [skill["skill_id"] for skill in skills], "skill_instances": skills,
            "available": fields.get(4) == 1, "metadata": {"raw": blob.hex()}}


def _stated_element(blob):
    fields = _parts(blob)
    ident, cell = fields.get(4), fields.get(2, 0)
    if type(ident) is int and ident > 0 and type(cell) is int and 0 <= cell <= 559:
        return {"id": ident, "cell": cell, "state": fields.get(1, 0), "on_current_map": fields.get(5) == 1}
    return None


def _inventory_objects(fields):
    for number, wire, record in fields:
        if (number, wire) == (1, 2):
            entry = _parts(record)
            item = _parts(entry.get(2))
            uid, quantity, gid = item.get(4), item.get(5), item.get(6)
            if all(type(value) is int and value > 0 for value in (uid, quantity, gid)):
                yield {"uid": uid, "gid": gid, "quantity": quantity, "position": entry.get(1, 63)}


def _learned_spells(fields):
    spells = []
    for n, w, record in fields:
        if (n, w) != (1, 2):
            continue
        entry = _parts(record)
        spell_id, level = entry.get(3), entry.get(5)
        if type(spell_id) is int and spell_id > 0 and type(level) is int and level > 0:
            spells.append({"spell_id": spell_id, "level": level, "available": bool(entry.get(2))})
    return spells


def _spell_shortcuts(fields, entry_field):
    shortcuts = []
    for n, w, record in fields:
        if (n, w) != (entry_field, 2):
            continue
        entry = _parts(record)
        slot, spell_id = entry.get(4, 0), _parts(entry.get(5)).get(1)
        if type(slot) is int and type(spell_id) is int and spell_id > 0:
            shortcuts.append({"bar": 1, "slot": slot, "kind": "spell", "spell_id": spell_id})
    return sorted(shortcuts, key=lambda record: record["slot"])


def _dialog_question(current, blob, offset):
    fields = _fields(blob)
    message = next((v for n, w, v in fields if n == 2 and w == 0 and v > 0), None)
    if message is None or current is None:
        return
    replies = []
    reply_kamas_costs = {}
    decoded = True
    for n, wire, value in fields:
        if n != 1:
            continue
        reply_fields = _parts(value) if wire == 2 else {}
        reply = reply_fields.get(3)
        if type(reply) is int and reply > 0:
            replies.append(reply)
            # The 3.8 bank quote is attached to the storage reply itself.
            cost = _parts(reply_fields.get(2)).get(3)
            if type(cost) is int and 0 <= cost < 2**63:
                reply_kamas_costs[str(reply)] = cost
        else:
            decoded = False
    current.message_id, current.replies = message, replies
    current.stages.append({"message_id": message, "params": [], "replies": replies,
                           "reply_kamas_costs": reply_kamas_costs,
                           "replies_decoded": decoded, "offset": offset})


def _fighter(blob):
    fields = _parts(blob)
    ident = fields.get(1)
    if type(ident) is not int:
        return None
    cell = _parts(fields.get(2, b"")).get(4, 0)
    info = _parts(_parts(fields.get(3, b"")).get(2, b""))
    stats, available = _stat_totals(record for n, w, record in _wire_fields(info.get(1, b""))
                                   if (n, w) == (1, 2))
    disposition = _parts(info.get(5, b""))
    monster = _parts(_parts(info.get(9, b"")).get(1, b""))
    companion = _parts(info.get(3))
    # This status record sets team 1 explicitly and omits the default team 0.
    # A missing status record does not establish a team.
    fighter = {"id": _signed(ident), **_life(stats),
               "characteristics": {name: stats[stat] for stat, name in COMBAT_CHARACTERISTICS.items() if stat in stats}}
    if type(cell) is int and 0 <= cell <= 559:
        fighter["cell"] = cell
    if disposition and disposition.get(3, 0) in (0, 1):
        fighter["team"] = disposition.get(3, 0)
    if monster:
        fighter.update(kind="monster", monster_id=monster.get(3), grade=monster.get(2), level=monster.get(1))
    elif all(type(companion.get(i)) is int and companion[i] > 0 for i in (2, 3, 4)) and companion[2] == info.get(6):
        fighter.update(kind="companion", owner_id=_signed(companion[2]), level=companion[3], companion_id=companion[4])
    for stat, key in ((1, "pa"), (23, "pm"), (96, "shield_points")):
        if stat in stats:
            fighter[key] = stats[stat]
        if stat in available:
            fighter[f"{key}_current"] = available[stat]
    return fighter


def _combat_effect(blob):
    fields = _parts(blob)
    action, source = fields.get(38), fields.get(9)
    if type(source) is not int:
        return None
    event = {"action_id": action, "source_id": _signed(source)}
    if action == 300 and isinstance(fields.get(19), bytes):
        body = _parts(fields[19])
        spell_id = _parts(body.get(5, b"")).get(4)
        # A combat cast can carry both a locked target and a destination cell.
        target = body.get(9)
        cast_number = _parts(body.get(3, b"")).get(6)
        return {**event, "kind": "spell_cast" if cast_number else "spell_effect_trigger", "spell_id": spell_id,
                "destination_cell": body.get(7, 0), "target_id": _signed(target) if type(target) is int else None}
    if action in {80, *range(91, 101)} and isinstance(fields.get(1), bytes):
        body = _parts(fields[1])
        target, loss = body.get(5), body.get(4, 0)
        shield_loss = body.get(2, 0)
        if type(target) is int and type(loss) is int:
            return {**event, "kind": "hp_loss", "target_id": _signed(target), "hp_loss": loss,
                    "shield_loss": shield_loss if type(shield_loss) is int else 0}
    if action in {2998, 2999, 3000, 3001} and isinstance(fields.get(2), bytes):
        body = _parts(fields[2])
        target, gain = body.get(1), body.get(2)
        if type(target) is int and type(gain) is int and gain > 0:
            return {**event, "kind": "hp_gain", "target_id": _signed(target), "hp_gain": gain}
    if action == 4 and isinstance(fields.get(34), bytes):
        body = _parts(fields[34])
        target, destination = body.get(1), body.get(3, 0)
        if type(target) is int and type(destination) is int and 0 <= destination < 560:
            return {**event, "kind": "teleport", "target_id": _signed(target), "end_cell": destination}
    if action == 8 and isinstance(fields.get(10), bytes):
        body = _parts(fields[10])
        target, target_cell, source_cell = body.get(2), body.get(1, 0), body.get(3, 0)
        if (type(target) is int and target != source
                and all(type(cell) is int and 0 <= cell < 560 for cell in (target_cell, source_cell))):
            return {**event, "kind": "fighter_dispositions", "dispositions": [
                {"actor_id": _signed(target), "cell": target_cell},
                {"actor_id": _signed(source), "cell": source_cell},
            ]}
    if action == 5 and isinstance(fields.get(12), bytes):
        body = _parts(fields[12])
        target, start, end = body.get(4), body.get(5, 0), body.get(3, 0)
        if type(target) is int and all(type(cell) is int and 0 <= cell <= 559 for cell in (start, end)):
            return {**event, "kind": "slide", "target_id": _signed(target), "start_cell": start, "end_cell": end}
    if action == 103 and isinstance(fields.get(6), bytes):
        target = _parts(fields[6]).get(1)
        if type(target) is int:
            return {**event, "kind": "death", "dead_id": _signed(target)}
    return None


def _summoned_fighters(blob):
    fields = _parts(blob)
    if fields.get(38) != 181:
        return
    for number, wire, record in _wire_fields(_parts(fields.get(5)).get(1)):
        if (number, wire) != (1, 2):
            continue
        summary = _parts(record)
        actor = _parts(_parts(summary.get(3)).get(2))
        monster = _parts(_parts(summary.get(7)).get(3))
        characteristics = _wire_fields(summary.get(4))
        ident, owner = actor.get(1), _parts(summary.get(4)).get(4)
        cell = _parts(actor.get(2)).get(4, 0)
        species, grade = monster.get(1), monster.get(2)
        if not (all(type(value) is int for value in (ident, owner, cell, species, grade))
                and 0 <= cell < 560 and species > 0 and grade > 0):
            continue
        stats, available = _stat_totals(value for n, w, value in characteristics if (n, w) == (1, 2))
        fighter = {"id": _signed(ident), "summoner_id": _signed(owner), "kind": "monster",
                   "monster_id": species, "grade": grade, "cell": cell, **_life(stats)}
        for stat, key in ((1, "pa"), (23, "pm"), (96, "shield_points")):
            if stat in stats:
                fighter[key] = stats[stat]
            if stat in available:
                fighter[f"{key}_current"] = available[stat]
        yield fighter


def _fight_buff(blob):
    wrapper = _parts(_parts(blob).get(3))
    payload = _parts(wrapper.get(2))
    detail = _parts(payload.get(2))
    source, effect = wrapper.get(1), payload.get(3)
    target, spell, ident = detail.get(10), detail.get(8), detail.get(16)
    if not all(type(value) is int for value in (source, effect, target, spell, ident)):
        return None
    buff = {"source": _signed(source), "effect_id": effect, "target_id": _signed(target),
            "spell_id": spell, "id": ident}
    amount, turns = detail.get(5), detail.get(11)
    if type(turns) is int:
        buff["turns"] = _signed(turns)
    if type(amount) is int and effect in FIGHT_BUFF_STATS:
        stat, sign = FIGHT_BUFF_STATS[effect]
        buff["stats"] = {stat: sign * abs(_signed(amount))}
    elif type(amount) is int and amount > 0 and effect in {1020, 1039, 1040}:
        buff["shield" if effect == 1040 else "shield_percent"] = amount
    elif type(amount) is int and amount > 0 and effect in {950, 951}:
        buff["state" if effect == 950 else "removed_state"] = amount
    return buff if any(key in buff for key in ("stats", "shield", "shield_percent", "state", "removed_state")) else None


def _fight_rewards(fields):
    rewards = []
    for number, wire, record in fields:
        if (number, wire) != (4, 2):
            continue
        summary = _parts(record)
        fighter = _parts(summary.get(4))
        ident, outcome = fighter.get(5), summary.get(3, 0)
        if type(ident) is not int or type(outcome) is not int:
            continue
        loot = _wire_fields(summary.get(2))
        groups = []
        for field, group_wire, group in loot:
            if (field, group_wire) != (1, 2):
                continue
            source = _parts(group).get(3)
            items = []
            for entry_field, entry_wire, entry in _wire_fields(group):
                if (entry_field, entry_wire) == (5, 2):
                    item = _parts(entry)
                    gid, amount = item.get(1), item.get(3)
                    if all(type(value) is int and value > 0 for value in (gid, amount)):
                        items.append({"item_id": gid, "quantity": amount})
            groups.append({"source_monster_id": source, "items": items, "unparsed": []})
        reward = {"actor_id": _signed(ident), "outcome": outcome,
                  "kamas": next((value for n, w, value in loot if (n, w) == (2, 0)), 0),
                  "groups": groups}
        xp = _parts(_parts(_parts(fighter.get(1)).get(1)).get(1)).get(3)
        if type(xp) is int and xp >= 0:
            reward["experience_fight_delta"] = xp
        rewards.append(reward)
    return rewards


def _fight_terrain(fields):
    cells = [_parts(blob) for n, w, blob in fields if (n, w) == (4, 2)]
    cells_by_id = {cell.get(2, 0): cell for cell in cells}
    if len(cells) != 560 or cells_by_id.keys() != set(range(560)):
        return None
    walkable = sorted(ident for ident, cell in cells_by_id.items() if cell.get(4) == 1)
    if not walkable:
        return None
    return {"walkable_cells": walkable, "walkable": len(walkable),
            "blocked": sorted(cells_by_id.keys() - set(walkable)),
            "los_blocked": sorted(ident for ident, cell in cells_by_id.items() if cell.get(3) != 1),
            "source": "fight-protocol"}


def _placement_sides(blob):
    wrapped = _wire_fields(_parts(blob).get(1))
    sides = [[], []]
    for n, w, value in wrapped:
        if n in (1, 2) and w == 2:
            sides[n - 1].extend(_packed_varints(value))
    if all(sides) and all(0 <= cell < 560 for side in sides for cell in side) and not set(sides[0]) & set(sides[1]):
        return [sorted(set(side)) for side in sides]
    return None


@dataclass
class CurrentBuildState:
    scan: NetworkScan = field(default_factory=lambda: NetworkScan([], [], 0, 0, protocol_version="3.8"))
    active: dict = field(default_factory=dict)
    completed: set = field(default_factory=set)
    actors: dict = field(default_factory=dict)
    bag: dict = field(default_factory=dict)
    seen_gids: set = field(default_factory=set)
    jobs: dict = field(default_factory=dict)
    craft_ingredients: dict = field(default_factory=dict)
    in_fight: bool = False
    turn: int = 0
    terrain: dict | None = None


def _challenge(blob):
    row = _parts(blob)
    ident = row.get(1)
    if type(ident) is not int or ident <= 0 or type(row.get(2, 0)) is not int:
        return None
    targets = []
    for number, wire, value in _wire_fields(blob):
        if (number, wire) == (3, 2):
            target = _parts(value)
            actor_id = target.get(2)
            if type(actor_id) is int:
                targets.append({"actor_id": _signed(actor_id), "cell": target.get(3, 0)})
    return {"id": ident, "state": row.get(2, 0),
            "drop_bonus": row.get(4, 0), "xp_bonus": row.get(5, 0), "targets": targets}


def parse_current_build(events, stream_size, packets, *, state=None):
    state = state if state is not None else CurrentBuildState()
    scan = state.scan
    scan.bytes, scan.packets = stream_size, packets
    active, completed, actors = state.active, state.completed, state.actors
    bag, seen_gids = state.bag, state.seen_gids
    in_fight, turn, terrain = state.in_fight, state.turn, state.terrain
    for offset, alias, blob in events:
        fields = _fields(blob)
        scalars = {}
        for n, wire, raw in fields:
            if wire == 0:
                scalars.setdefault(str(n), []).append(_signed(raw))
        scan.protocol_events.append(NetworkProtocolEvent(offset, alias, len(blob), scalars))
        if alias == "kxo" and (selected := _selection(blob)):
            ident, level, name = selected
            if scan.character.entity_id not in (None, ident):
                scan.character = NetworkCharacter()
                active, completed = {}, set()
                scan.quests["snapshot_observed"] = False
                scan.map_id, actors = None, {}
                scan.interactives, scan.stated_elements = [], []
                scan.dialog = None
                scan.storage = None
                scan.craft = None
                scan.inventory = NetworkInventory()
                state.jobs.clear()
                scan.jobs = []
                scan.profession_events.clear()
                scan.forgemage_result = None
                bag.clear()
                seen_gids.clear()
                scan.map_events.append({"kind": "roleplay_map_invalidated", "type": alias, "offset": offset})
            scan.character.entity_id, scan.character.level, scan.character.name = ident, level, name
            scan.character.breed_id, scan.character.appearance_skins = _selection_appearance(blob)
        elif alias == "kwb":
            _stats(scan.character, blob)
        elif alias == "itb":  # JobExperiencesUpdateEvent, including the login snapshot
            updates = []
            for number, wire, record in fields:
                if (number, wire) != (2, 2):
                    continue
                row = _parts(record)
                level, job_id = row.get(1), row.get(2)
                xp, next_xp, floor = row.get(3, 0), row.get(4), row.get(6, 0)
                if (type(job_id) is not int or job_id <= 0 or type(level) is not int or not 1 <= level <= 200
                        or type(floor) is not int or type(xp) is not int or not 0 <= floor <= xp
                        or (next_xp is not None and (type(next_xp) is not int or next_xp < xp))):
                    continue
                state.jobs[job_id] = NetworkJob(job_id=job_id, level=level, xp=xp, xp_floor=floor,
                                                 xp_next=next_xp, update_offset=offset)
                updates.append({"job_id": job_id, "level": level, "xp": xp})
            if updates:
                scan.profession_events.append({"kind": "xp", "offset": offset, "jobs": updates})
                del scan.profession_events[:-256]
            scan.jobs = list(state.jobs.values())
        elif alias == "kgr":  # Personal workshop result, including forgemagie
            row = _parts(blob)
            equipment = _parts(_parts(row.get(2)).get(1))
            uid, gid, status = equipment.get(4), equipment.get(6), row.get(3)
            if type(uid) is int and uid > 0 and type(gid) is int and gid > 0 and type(status) is int:
                scan.forgemage_result = {"offset": offset, "item_uid": uid, "item_id": gid, "status": status}
                if scan.craft is not None:
                    scan.craft["last_result"] = {"offset": offset, "item_id": gid, "result_code": status}
        elif alias == "kvy" and scan.character.entity_id is not None:
            level = _parts(blob).get(2)
            if type(level) is int and (scan.character.level or 0) <= level <= 200:
                scan.character.level = level
        elif alias == "idx" and (journal := _journal(blob)) is not None:
            active, completed = journal
            scan.quests["snapshot_observed"] = True
        elif alias == "idn" and (quest := _active_quest(_parts(_parts(blob).get(1)))):
            active[quest["quest_id"]] = quest
        elif alias == "idq" and len(fields) == 1 and fields[0][:2] == (2, 0) and fields[0][2] > 0:
            # QuestValidatedEvent can replace the last objective receipt.
            # Completion is authoritative even when that objective never
            # had an individual ObjectiveValidatedEvent in this flow.
            quest_id = fields[0][2]
            completed.add(quest_id)
            active.pop(quest_id, None)
        elif alias == "idr":
            update = _parts(blob)
            counts = _counts(update.get(2, b""))
            for objective in active.get(update.get(3), {}).get("objectives", ()):
                if objective["objective_id"] == update.get(1) and counts is not None:
                    objective["completion"] = counts
        elif alias == "ieb":
            update = _parts(blob)
            for objective in active.get(update.get(1), {}).get("objectives", ()):
                if objective["objective_id"] == update.get(3):
                    objective.update(reached=True, protocol_pending=False)
        elif alias == "iuf":
            items = list(_inventory_objects(fields))
            bag = {item["uid"]: item for item in items}
            seen_gids.update(item["gid"] for item in items)
            kamas = next((v for n, w, v in fields if (n, w) == (3, 0)), None)
            scan.inventory = NetworkInventory(observed=True, kamas=kamas, weight=scan.inventory.weight,
                                              weight_max=scan.inventory.weight_max)
        elif alias == "iup" and scan.inventory.observed and len(fields) == 1 and fields[0][:2] == (1, 0):
            scan.inventory.kamas = fields[0][2]
        elif (alias == "iuu" or (alias == "ivh" and scan.craft is not None)) and scan.inventory.observed:
            for item in _inventory_objects(fields):
                bag[item["uid"]] = item
                seen_gids.add(item["gid"])
        elif alias == "iuh" and scan.inventory.observed:
            uid = _parts(blob).get(1)
            if type(uid) is int:
                bag.pop(uid, None)
        elif alias == "iwn" and scan.inventory.observed:
            for n, w, record in fields:
                if (n, w) == (1, 2):
                    for uid in _packed_varints(record):
                        bag.pop(uid, None)
                elif (n, w) == (1, 0):
                    bag.pop(record, None)
        elif alias == "iuv" and scan.inventory.observed:
            for n, w, record in fields:
                if (n, w) != (2, 2):
                    continue
                entry = _parts(record)
                uid, quantity = entry.get(2), entry.get(1)
                if type(uid) is int and uid in bag and type(quantity) is int:
                    if quantity > 0:
                        bag[uid]["quantity"] = quantity
                    elif quantity == 0:
                        del bag[uid]
        elif alias == "iux" and scan.inventory.observed:
            movement = _parts(blob)
            uid, position = movement.get(2), movement.get(3, 0)
            if type(uid) is int and uid in bag and type(position) is int:
                bag[uid]["position"] = position
        elif alias == "iuz":
            weight = _parts(blob)
            current, maximum = weight.get(1, 0), weight.get(2)
            if type(current) is int and current >= 0 and type(maximum) is int and maximum > 0:
                scan.inventory.weight, scan.inventory.weight_max = current, maximum
        elif alias == "kha":
            skill = _parts(blob).get(3)
            # The personal workshop opens after our own use of a station
            # with this exact skill, not after another actor's interaction.
            if type(skill) is int and skill > 0 and scan.map_id is not None and any(
                    event.get("kind") == "interactive_used" and event.get("actor_id") == scan.character.entity_id
                    and event.get("skill_id") == skill and 0 < offset - event["offset"] < 65_536
                    for event in list(scan.map_events)[-12:]):
                scan.craft = {"active": True, "skill_id": skill, "opened_offset": offset}
                state.craft_ingredients.clear()
        elif alias == "kht" and scan.craft is not None:
            # Workshop ingredient add. Field 4 carries the same ObjectItem
            # envelope used by bag snapshots; these are workstation slots.
            records = [(1, 2, value) for number, wire, value in fields if (number, wire) == (4, 2)]
            changed = False
            for item in _inventory_objects(records):
                state.craft_ingredients[item["uid"]] = {"gid": item["gid"], "quantity": item["quantity"]}
                changed = True
            if changed:
                scan.craft["ingredients"] = list(state.craft_ingredients.values())
                scan.craft["ingredients_offset"] = offset
        elif alias == "kgh" and scan.craft is not None:
            uid = _parts(blob).get(2)
            if uid in state.craft_ingredients:
                del state.craft_ingredients[uid]
                scan.craft["ingredients"] = list(state.craft_ingredients.values())
                scan.craft["ingredients_offset"] = offset
        elif alias == "khm":
            exchange = _parts(blob)
            slots, exchange_type = exchange.get(1), exchange.get(2)
            scan.storage = (
                {"kind": "bank", "exchange_type": exchange_type, "max_slots": slots,
                 "opened_offset": offset, "items_observed": False, "objects": []}
                if exchange_type == 15 and type(slots) is int and slots > 10_000 else None
            )
        elif scan.storage is not None and alias in {"ivv", "iwa", "iwt"}:
            if alias == "ivv":
                scan.storage["items_observed"] = True
                scan.storage["kamas"] = _parts(blob).get(2, 0)
            if scan.storage["items_observed"]:
                objects = {} if alias == "ivv" else {row["uid"]: row for row in scan.storage["objects"]}
                for item in _inventory_objects(fields):
                    objects[item["uid"]] = {key: item[key] for key in ("uid", "gid", "quantity")}
                scan.storage.update(objects=list(objects.values()), last_item_offset=offset)
        elif alias == "ivd" and scan.storage is not None and scan.storage["items_observed"]:
            uid = _parts(blob).get(1)
            objects = scan.storage["objects"]
            if type(uid) is int and any(row["uid"] == uid for row in objects):
                scan.storage.update(objects=[row for row in objects if row["uid"] != uid],
                                    last_item_offset=offset)
        elif alias == "mcr":
            # Brial capture: subareas 31, 161 and 1025 matched +67%, +66% and
            # +64% on screen. An absent percentage field represents zero.
            rows = {}
            for number, wire, value in fields:
                if (number, wire) != (2, 2):
                    continue
                entry = _parts(value)
                ident, percent = entry.get(4), _signed(entry.get(3, 0)) if type(entry.get(3, 0)) is int else None
                if type(ident) is not int or ident <= 0 or percent is None or not -100 <= percent <= 120 or ident in rows:
                    break
                rows[ident] = percent
            else:
                if rows:
                    scan.zone_bonuses = {"offset": offset, "modifiers": rows}
        elif alias == "kfj":
            # 3.8 buyer-open. Validate the exchange limits and the packed
            # catalog before treating a packet as an open window.
            buyer = _parts(_parts(blob).get(1))
            max_level, types = buyer.get(2), buyer.get(3)
            if type(max_level) is int and max_level > 0 and isinstance(types, bytes):
                allowed_types = _packed_varints(types)
                if allowed_types and all(0 < ident < 10000 for ident in allowed_types):
                    scan.market = {"observed": True, "open": False, "house_open": True,
                                   "mode": "buy", "session_offset": offset,
                                   "allowed_types": allowed_types, "max_item_level": max_level}
        elif alias == "kjo" and scan.market.get("mode") == "buy":
            # The buyer's item-detail response repeats the selected item ID
            # in its envelope and in the item record.
            listing = _parts(blob)
            item_type, gid = listing.get(1), listing.get(3)
            details = _parts(listing.get(2))
            scan.market.pop("selected_listing", None)
            if (item_type in scan.market.get("allowed_types", ()) and type(gid) is int and gid > 0
                    and details.get(3) == item_type and details.get(5) == gid):
                scan.market["selected_listing"] = {"gid": gid, "offset": offset}
        elif alias == "kjl" and _parts(blob).get(1) == 11:
            scan.storage = None
            scan.craft = None
            if scan.market.get("house_open"):
                scan.market.update(open=False, house_open=False, mode=None, closed_offset=offset)
                scan.market.pop("selected_listing", None)
        elif alias == "hnj":
            if spells := _learned_spells(fields):
                scan.spells = spells
        elif alias == "jzj" and in_fight:
            bar = _parts(blob)
            controller, actor = bar.get(4), bar.get(6)
            if controller == scan.character.entity_id and type(actor) is int:
                scan.fight_loadouts[_signed(actor)] = {"spells": _learned_spells(fields),
                                                        "shortcuts": _spell_shortcuts(fields, 2)}
        elif alias == "iwr" and _parts(blob).get(2) == 1:
            scan.shortcuts = _spell_shortcuts(fields, 3)
        elif alias == "iow":
            dialogue = _parts(blob)
            if dialogue.get(2) == scan.map_id and type(dialogue.get(3)) is int:
                scan.dialog = NetworkDialog(actor_id=_signed(dialogue[3]))
        elif alias == "ipd":
            _dialog_question(scan.dialog, blob, offset)
        elif alias == "knq" and _parts(blob).get(2) == 1:
            scan.dialog = None
        elif alias == "kdg" and type(_parts(blob).get(6)) is int:
            in_fight, turn = True, 0
            scan.fight_loadouts.clear()
            terrain = scan.fight_terrain = None
            scan.dialog = None
            scan.market = {}
            scan.map_id, actors = None, {}
            scan.interactives, scan.stated_elements = [], []
            scan.fight_map_id = None
            scan.map_events.append({"kind": "roleplay_map_invalidated", "type": alias, "offset": offset})
            scan.fight_events.append({"kind": "context_creation", "type": alias, "offset": offset, "context": 1})
        elif alias == "kdj" and in_fight:
            terrain = _fight_terrain(fields)
        elif alias == "kde" and in_fight and (sides := _placement_sides(blob)):
            scan.fight_events.append({"kind": "placement_positions", "type": alias, "offset": offset, "sides": sides})
        elif alias == "jtr" and in_fight:
            fight_map = _parts(blob).get(1)
            if type(fight_map) is int and fight_map > 0:
                scan.fight_map_id = fight_map
                if terrain:
                    scan.fight_terrain = {**terrain, "map_id": fight_map}
                    scan.fight_events.append({"kind": "fight_map_information", "type": alias,
                                              "offset": offset, "map_id": fight_map})
        elif alias == "jyd" and in_fight and (rewards := _fight_rewards(fields)):
            scan.fight_events.append({"kind": "fight_result", "type": alias, "offset": offset, "rewards": rewards})
        elif in_fight and alias in {"kyw", "kys", "kze"}:
            proposal = alias == "kyw"
            choices = [item for n, w, record in fields if (n, w) == (2 if proposal else 1, 2)
                       if (item := _challenge(record)) is not None]
            event = {"kind": {"kyw": "challenge_proposals", "kys": "challenge_selected",
                              "kze": "challenge_targets"}[alias],
                     "type": alias, "offset": offset, "challenges": choices}
            if proposal:
                event["timer"] = next((v for n, w, v in fields if (n, w) == (3, 0)), None)
            scan.fight_events.append(event)
        elif alias == "kzl" and in_fight:
            result = _parts(blob)
            ident, success = result.get(1), result.get(2, 0)
            if type(ident) is int and ident > 0 and success in (0, 1):
                scan.fight_events.append({"kind": "challenge_result", "type": alias, "offset": offset,
                                          "challenge_id": ident, "success": bool(success)})
        elif in_fight and alias in {"jyx", "kaa", "jza", "jzz", "jxf", "jwy", "jzi", "jys", "jzu"}:
            update = _parts(blob)
            event = None
            if alias == "jyx":
                fighter = _fighter(update.get(2, b""))
                if fighter:
                    event = {"kind": "fighter_refresh", "fighter": fighter}
            elif alias == "kaa":
                roster = [_fighter(record) for n, w, record in fields if (n, w) == (2, 2)]
                if roster and all(roster):
                    event = {"kind": "fighter_synchronize", "fighters": roster}
            elif alias == "jza" and type(update.get(7)) is int:
                turn += 1
                event = {"kind": "turn_marker", "turn": turn, "actor_id": _signed(update[7])}
            elif alias == "jzz" and type(update.get(2)) is int:
                event = {"kind": "turn_end", "actor_id": _signed(update[2])}
            elif alias == "jxf" and type(update.get(3)) is int:
                event = {"kind": "sequence_end", "sequence_type": update.get(1, 0),
                         "action_id": update.get(2), "author_id": _signed(update[3])}
            elif alias == "jwy":
                event = _combat_effect(blob)
                for fighter in _summoned_fighters(blob):
                    scan.fight_events.append({"kind": "fighter_show", "type": alias, "offset": offset,
                                              "actor_id": fighter["id"], "fighter": fighter})
            elif alias == "jys" and (buff := _fight_buff(blob)) is not None:
                event = {"kind": "buff_added", "buff": buff}
            elif alias == "jzu" and type(update.get(2)) is int and type(update.get(3)) is int:
                event = {"kind": "buff_removed", "buff_id": update[2], "target_id": _signed(update[3])}
            elif alias == "jzi" and type(update.get(2)) is int:
                stats, available = _stat_totals(record for n, w, record in _wire_fields(update.get(1))
                                               if (n, w) == (1, 2))
                event = {"kind": "fighter_stats_update", "actor_id": _signed(update[2]),
                         "characteristics": {name: stats[stat] for stat, name in COMBAT_CHARACTERISTICS.items()
                                             if stat in stats}}
                for stat, key in ((1, "pa"), (23, "pm"), (96, "shield_points")):
                    if stat in stats:
                        if stat in available or stat == 96:
                            event[key] = stats[stat]
                        if stat != 96:
                            # The simple stat variant carries the current
                            # points for non-player actors. Preserve the
                            # maximum from the fighter roster.
                            event[f"{key}_current"] = available.get(stat, stats[stat])
            if event:
                scan.fight_events.append({"offset": offset, "type": alias, **event})
        elif alias == "jrx":
            target = _parts(blob).get(1)
            if type(target) is int and target > 0 and target != scan.map_id:
                scan.map_id, actors = None, {}
                scan.dialog = None
                scan.storage = None
                scan.craft = None
                scan.market = {}
                scan.interactives, scan.stated_elements = [], []
                scan.map_events.append({"kind": "roleplay_map_invalidated", "type": alias, "offset": offset})
        elif alias == "jrj" and (map_id := _map_id(blob)) is not None:
            if map_id != scan.map_id:
                scan.storage = None
                scan.craft = None
            if in_fight:
                in_fight = False
                scan.fight_loadouts.clear()
                scan.fight_map_id = None
                scan.fight_terrain = None
                scan.fight_events.append({"kind": "context_creation", "type": alias, "offset": offset, "context": 0})
            scan.map_id = map_id
            actors = {actor["entity_id"]: actor for n, w, v in fields
                      if n == 14 and w == 2 and (actor := _actor(v)) is not None}
            scan.interactives = [item for n, w, v in fields if (n, w) == (9, 2)
                                 if (item := _interactive(v)) is not None]
            scan.stated_elements = [item for n, w, v in fields if (n, w) == (8, 2)
                                    if (item := _stated_element(v)) is not None]
            scan.map_events.append({"kind": "map_snapshot", "type": alias, "offset": offset,
                                    "map_id": map_id, "actors": list(actors.values()), "obstacles": []})
        elif alias in {"ixb", "ixd"} and scan.map_id is not None:
            is_stated = alias == "ixd"
            parse = _stated_element if is_stated else _interactive
            updated = [entry for n, w, record in fields if (n, w) == (1, 2)
                       if (entry := parse(record)) is not None]
            if updated:
                # Updates are already scoped to the current map. Unlike
                # full snapshots, stated deltas omit the on-map flag.
                if is_stated:
                    for entry in updated:
                        entry["on_current_map"] = True
                live = scan.stated_elements if is_stated else scan.interactives
                ids = {entry["id"] for entry in updated}
                live[:] = [entry for entry in live if entry["id"] not in ids] + updated
                scan.map_events.append({"kind": "stated_update" if is_stated else "interactive_update",
                                        "type": alias, "offset": offset, "elements": updated})
        elif alias == "ixe" and scan.map_id is not None:
            use = _parts(blob)
            if all(type(use.get(field)) is int for field in (1, 3, 5)):
                scan.map_events.append({"kind": "interactive_used", "type": alias, "offset": offset,
                                        "element_id": use[1], "skill_id": use[3], "actor_id": _signed(use[5]),
                                        "duration": use.get(2)})
        elif alias == "ixc" and scan.map_id is not None:
            end = _parts(blob)
            if all(type(end.get(field)) is int for field in (1, 3)):
                scan.map_events.append({"kind": "interactive_ended", "type": alias, "offset": offset,
                                        "element_id": end[3], "skill_id": end[1]})
        elif alias == "jsc" and (scan.map_id is not None or in_fight):
            move = _parts(blob)
            ident, path = move.get(3), move.get(6)
            if type(ident) is int and isinstance(path, bytes):
                actor_id = _signed(ident)
                cells = [waypoint & 0xfff for waypoint in _packed_varints(path)]
                if cells and all(0 <= cell <= 559 for cell in cells):
                    if actor_id in actors:
                        actors[actor_id] = {**actors[actor_id], "cell": cells[-1]}
                    timeline = scan.fight_events if in_fight else scan.map_events
                    timeline.append({"kind": "movement", "type": alias, "offset": offset,
                                     "actor_id": actor_id, "path_cells": cells,
                                     "start_cell": cells[0], "end_cell": cells[-1]})
    scan.character.cell = actors.get(scan.character.entity_id, {}).get("cell")
    scan.players = [NetworkPlayer(actor["entity_id"], actor["name"], actor["cell"])
                    for actor in actors.values() if actor["kind"] == "player"]
    scan.groups = [NetworkGroup(actor["entity_id"], actor["cell"],
                                [NetworkMember(**member) for member in actor["metadata"]["members"]])
                   for actor in actors.values() if actor["kind"] == "monster_group"]
    scan.inventory.objects = list(bag.values())
    scan.inventory.seen_gids = sorted(seen_gids)
    scan.quests.update(active=list(active.values()), completed=[{"quest_id": ident} for ident in sorted(completed)])
    state.active, state.completed, state.actors = active, completed, actors
    state.bag, state.seen_gids = bag, seen_gids
    state.in_fight, state.turn, state.terrain = in_fight, turn, terrain
    return scan
