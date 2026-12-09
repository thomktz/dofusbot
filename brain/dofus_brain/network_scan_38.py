"""Passive Dofus 3.8 schemas verified against an in-game login capture."""
from __future__ import annotations

from .network_scan import (
    COMBAT_CHARACTERISTICS,
    NetworkCharacter,
    NetworkDialog,
    NetworkGroup,
    NetworkInventory,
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


def _map_id(blob):
    fields = _parts(blob)
    map_id, subarea = fields.get(11), fields.get(15)
    if type(map_id) is int and map_id > 1000000 and type(subarea) is int and subarea > 0:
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


def _dialog_question(current, blob, offset):
    fields = _fields(blob)
    message = next((v for n, w, v in fields if n == 2 and w == 0 and v > 0), None)
    if message is None or current is None:
        return
    replies = []
    decoded = True
    for n, wire, value in fields:
        if n != 1:
            continue
        reply = _parts(value).get(3) if wire == 2 else None
        if type(reply) is int and reply > 0:
            replies.append(reply)
        else:
            decoded = False
    current.message_id, current.replies = message, replies
    current.stages.append({"message_id": message, "params": [], "replies": replies,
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
    # This status record sets team 1 explicitly and omits the default team 0.
    # A missing status record does not establish a team.
    fighter = {"id": _signed(ident), **_life(stats)}
    if type(cell) is int and 0 <= cell <= 559:
        fighter["cell"] = cell
    if disposition and disposition.get(3, 0) in (0, 1):
        fighter["team"] = disposition.get(3, 0)
    if monster:
        fighter.update(kind="monster", monster_id=monster.get(3), grade=monster.get(2), level=monster.get(1))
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
    if action in (99, 100) and isinstance(fields.get(1), bytes):
        body = _parts(fields[1])
        target, loss = body.get(5), body.get(4, 0)
        if type(target) is int and type(loss) is int:
            return {**event, "kind": "hp_loss", "target_id": _signed(target), "hp_loss": loss}
    if action == 5 and isinstance(fields.get(12), bytes):
        body = _parts(fields[12])
        target, start, end = body.get(4), body.get(5, 0), body.get(3, 0)
        if type(target) is int and all(type(cell) is int and 0 <= cell <= 559 for cell in (start, end)):
            return {**event, "kind": "slide", "target_id": _signed(target), "start_cell": start, "end_cell": end}
    if action == 103 and isinstance(fields.get(6), bytes):
        target = _parts(fields[6]).get(1)
        if type(target) is int:
            return {**event, "kind": "action_effect", "dead_id": _signed(target)}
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


def parse_current_build(events, stream_size, packets):
    scan = NetworkScan(groups=[], players=[], packets=packets, bytes=stream_size,
                       protocol_version="3.8")
    active, completed, actors = {}, set(), {}
    bag, seen_gids = {}, set()
    in_fight, turn = False, 0
    terrain = None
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
                scan.inventory = NetworkInventory()
                bag.clear()
                seen_gids.clear()
                scan.map_events.append({"kind": "roleplay_map_invalidated", "type": alias, "offset": offset})
            scan.character.entity_id, scan.character.level, scan.character.name = ident, level, name
        elif alias == "kwb":
            _stats(scan.character, blob)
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
            scan.inventory = NetworkInventory(observed=True, kamas=kamas)
        elif alias == "iuu" and scan.inventory.observed:
            for item in _inventory_objects(fields):
                bag[item["uid"]] = item
                seen_gids.add(item["gid"])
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
        elif alias == "iuz":
            weight = _parts(blob)
            current, maximum = weight.get(1, 0), weight.get(2)
            if type(current) is int and current >= 0 and type(maximum) is int and maximum > 0:
                scan.inventory.weight, scan.inventory.weight_max = current, maximum
        elif alias in {"hnj", "jzj"}:
            spells = []
            for n, w, record in fields:
                if (n, w) != (1, 2):
                    continue
                entry = _parts(record)
                spell_id, level = entry.get(3), entry.get(5)
                if type(spell_id) is int and spell_id > 0 and type(level) is int and level > 0:
                    spells.append({"spell_id": spell_id, "level": level, "available": bool(entry.get(2))})
            if spells:
                scan.spells = spells
        elif alias == "iwr" and _parts(blob).get(2) == 1:
            shortcuts = []
            for n, w, record in fields:
                if (n, w) != (3, 2):
                    continue
                entry = _parts(record)
                slot, spell_id = entry.get(4, 0), _parts(entry.get(5)).get(1)
                if type(slot) is int and type(spell_id) is int and spell_id > 0:
                    shortcuts.append({"bar": 1, "slot": slot, "kind": "spell", "spell_id": spell_id})
            scan.shortcuts = sorted(shortcuts, key=lambda record: record["slot"])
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
            terrain = scan.fight_terrain = None
            scan.dialog = None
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
            if type(fight_map) is int and fight_map > 1000000:
                scan.fight_map_id = fight_map
                if terrain:
                    scan.fight_terrain = {**terrain, "map_id": fight_map}
                    scan.fight_events.append({"kind": "fight_map_information", "type": alias,
                                              "offset": offset, "map_id": fight_map})
        elif alias == "jyd" and in_fight and (rewards := _fight_rewards(fields)):
            scan.fight_events.append({"kind": "fight_result", "type": alias, "offset": offset, "rewards": rewards})
        elif in_fight and alias in {"jyx", "kaa", "jza", "jzz", "jxf", "jwy", "jzi"}:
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
            elif alias == "jzi" and type(update.get(2)) is int:
                stats, available = _stat_totals(record for n, w, record in _wire_fields(update.get(1))
                                               if (n, w) == (1, 2))
                event = {"kind": "fighter_stats_update", "actor_id": _signed(update[2]),
                         "characteristics": {name: stats[stat] for stat, name in COMBAT_CHARACTERISTICS.items()
                                             if stat in stats}}
                for stat, key in ((1, "pa"), (23, "pm"), (96, "shield_points")):
                    if stat in stats:
                        event[key] = stats[stat]
                    if stat in available:
                        event[f"{key}_current"] = available[stat]
            if event:
                scan.fight_events.append({"offset": offset, "type": alias, **event})
        elif alias == "jrx":
            target = _parts(blob).get(1)
            if type(target) is int and target > 1000000 and target != scan.map_id:
                scan.map_id, actors = None, {}
                scan.dialog = None
                scan.interactives, scan.stated_elements = [], []
                scan.map_events.append({"kind": "roleplay_map_invalidated", "type": alias, "offset": offset})
        elif alias == "jrj" and (map_id := _map_id(blob)) is not None:
            if in_fight:
                in_fight = False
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
    return scan
