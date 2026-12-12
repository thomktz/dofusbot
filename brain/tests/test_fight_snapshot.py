from dofus_brain.network_scan import _fight_events, _fight_map_id, _fight_snapshot, _map_events, _self_server_id


def _varint(value: int) -> bytes:
    result = bytearray()
    while value > 0x7F:
        result.append((value & 0x7F) | 0x80)
        value >>= 7
    result.append(value)
    return bytes(result)


def _scalar(field: int, value: int) -> bytes:
    return _varint(field << 3) + _varint(value)


def _message(field: int, value: bytes) -> bytes:
    return _varint((field << 3) | 2) + _varint(len(value)) + value


def _event(alias: str, payload: bytes) -> bytes:
    name = f"type.ankama.com/{alias}".encode()
    return b"\x0a" + _varint(len(name)) + name + b"\x12" + _varint(len(payload)) + payload


def test_recorded_summon_effect_preserves_fighter_identity_team_and_movement():
    from pathlib import Path
    raw = bytes.fromhex((Path(__file__).parent / "fixtures" / "summon_effect_181.hex").read_text())
    event = _fight_events(_event("jsq", raw))[0]
    assert event["kind"] == "fighter_summoned"
    fighter = event["fighter"]
    assert (fighter["id"], fighter["alive"], fighter["cell"], fighter["team"]) == (-2, True, 302, 1)
    assert fighter["summoned"] and fighter["summoner_id"] == -1
    assert (fighter["monster_id"], fighter["grade"], fighter["pa"], fighter["pm"]) == (36, 1, 5, 2)
    assert fighter["characteristics"]["air_resistance"] == -50
    events = [{"kind": "context_creation", "context": 1}, event,
              {"kind": "movement", "actor_id": 727272, "end_cell": 340},
              {"kind": "fighter_dispositions", "dispositions": [{"actor_id": 727272, "cell": 341}]},
              {"kind": "movement", "actor_id": -2, "end_cell": 329},
              {"kind": "fighter_stats_update", "actor_id": -2, "characteristics": {"damage": 10}}]
    [fighter] = _fight_snapshot(events, [], [], 123)["fighters"]
    assert (fighter["id"], fighter["team"], fighter["cell"], fighter["summoner_id"]) == (-2, 1, 329, -1)


def test_recorded_porkass_placement_decodes_sides_and_updates_the_player_cell():
    from dofus_brain.skills.fight import kite_placement

    raw = bytes.fromhex("0a340a18a002af02da028c03b603c603ae02bd02cb029a03a903b703"
                        "1218c902f202f4029c03d702e402e502e602ff02800381038f03")
    placement = _fight_events(_event("jxk", raw))[0]
    assert 288 in placement["sides"][0] and 329 in placement["sides"][1]
    events = [{"kind": "context_creation", "context": 1}, placement,
              {"kind": "fighter_show", "actor_id": 42, "team": 0, "cell": 329},
              {"kind": "fighter_show", "actor_id": -1, "team": 1, "cell": 288}]
    fight = _fight_snapshot(events, [], [], 123)
    original, target, _ = kite_placement({"character": {"entity_id": 42}, "fight": fight})
    assert original == 329 and target == 412 and target in placement["sides"][1]
    events.append({"kind": "placement_update", "actor_id": 42, "cell": target})
    confirmed = _fight_snapshot(events, [], [], 123)
    assert kite_placement({"character": {"entity_id": 42}, "fight": confirmed})[:2] == (target, target)
    events.append({"kind": "context_creation", "context": 1})
    assert _fight_snapshot(events, [], [], 123)["placement"] is None


def test_summon_team_zero_is_decoded_from_spawn_not_guessed_from_caster():
    position = _scalar(1, 42) + _message(2, _scalar(3, 315))
    spawn = _scalar(1, 1) + _message(3, position)  # proto3 omits team zero
    fighter_info = _message(5, spawn)
    summon = _message(12, _message(2, _message(1, fighter_info))) + _scalar(22, 181) + _scalar(36, 99)
    event = _fight_events(_event("jsq", summon))[0]
    assert event["fighter"]["team"] == 0
    assert event["fighter"]["id"] == 42


def test_shortcut_refresh_uses_refresh_fields_and_replaces_existing_slot():
    from dofus_brain.network_scan import _shortcuts

    def shortcut(spell_id, slot):
        return _message(2, _scalar(1, spell_id)) + _scalar(3, slot)

    content = _event("ism", _message(1, shortcut(32455, 4)) + _scalar(2, 1))
    refresh = _event("ite", _scalar(1, 1) + _message(2, shortcut(32445, 4)))
    assert _shortcuts(content + refresh) == [{"bar": 1, "slot": 4, "kind": "spell", "spell_id": 32445}]


def test_fight_spell_sync_is_used_only_for_current_character():
    from dofus_brain.network_scan import _spells

    original = _event("hkh", _message(1, _scalar(1, 1) + _scalar(2, 32455) + _scalar(4, 1)))
    entry = _message(5, _scalar(1, 1) + _scalar(2, 32445) + _scalar(4, 1))
    other = _event("juf", _scalar(4, 99) + entry)
    own = _event("juf", _scalar(4, 42) + entry)
    assert _spells(original + other, 42)[0]["spell_id"] == 32455
    assert _spells(original + own, 42)[0] == {"spell_id": 32445, "level": 1, "available": True}
    assert _spells(original + own, None)[0]["spell_id"] == 32455


def test_server_id_requires_whois_for_the_current_character():
    other = _event("lns", _scalar(3, 0) + _scalar(6, 22) + _scalar(12, 123))
    prior_character = _event("lns", _scalar(3, 1) + _scalar(6, 33) + _scalar(12, 456))
    current = _event("lns", _scalar(3, 1) + _scalar(6, 44) + _scalar(12, 123))
    assert _self_server_id(other + prior_character, 123) is None
    assert _self_server_id(current + other + prior_character, 123) == 44
    assert _self_server_id(current, None) is None


def test_postfight_health_uses_observed_max_and_current_and_discards_stale_value():
    from dofus_brain.network_scan import _character_stats
    full = _event("kqo", _scalar(1, 146) + _scalar(3, 146))
    fight_end = _event("jwp", b"")
    hurt = _event("kqo", _scalar(1, 146) + _scalar(3, 99))
    healing = _event("kqo", _scalar(1, 146) + _scalar(3, 109))
    assert _character_stats(full + fight_end).hp is None
    character = _character_stats(full + fight_end + hurt + healing)
    assert (character.hp, character.hp_max) == (109, 146)


def test_character_experience_is_not_the_level_floor():
    from dofus_brain.network_scan import _character_stats

    stats = _scalar(8, 50500) + _scalar(11, 55950) + _scalar(2, 61000)
    character = _character_stats(_event("krg", _message(1, stats)))
    assert character.experience == 55950
    assert character.experience_next == 61000
    assert character.experience_floor == 50500


def test_login_characteristics_provide_health_from_complete_stat_set():
    from dofus_brain.network_scan import _character_stats
    def stat(identifier, value):
        return _message(1, (_scalar(2, identifier) if identifier else b'') + _message(5, _scalar(7, value) if value else b''))
    full = _event('krg', _message(1, stat(0, 145) + stat(11, 8) + stat(97, 0)))
    character = _character_stats(full)
    assert (character.hp, character.hp_max) == (153, 153)
    assert _character_stats(full + _event('jwp', b'')).hp is None
    partial = _event('krg', _message(1, stat(0, 145) + stat(11, 8)))
    assert _character_stats(partial).hp is None


def test_characteristics_are_decoded_and_carried_into_the_fight_snapshot():
    from dofus_brain.network_scan import _character_stats, _fighter_position

    agility = _scalar(2, 14) + _message(5, _scalar(7, 15) + _scalar(4, 5))
    roleplay = _event("krg", _message(1, _message(1, agility)))
    assert _character_stats(roleplay).characteristics["agility"] == 20
    # Later characteristic packets can be partial updates; they must not
    # erase previously learned damage stats while the fight is running.
    partial = _event("krg", _message(1, _scalar(8, 500)))
    assert _character_stats(roleplay + partial).characteristics["agility"] == 20
    resist = _scalar(2, 36) + _message(3, _scalar(2, (1 << 64) - 10))
    stats = _message(4, resist)
    fighter = _scalar(1, 10) + _message(2, _scalar(2, 100) + _scalar(4, 1)) + _message(3, _message(4, _message(7, stats)))
    decoded = _fighter_position(fighter)
    assert decoded["characteristics"]["air_resistance"] == -10
    snapshot = _fight_snapshot([{"kind": "fighter_show", "actor_id": 10, "fighter": decoded}], [], [], 123)
    assert snapshot["fighters"][0]["characteristics"]["air_resistance"] == -10


def test_inventory_quantity_updates_existing_stack():
    from dofus_brain.network_scan import _inventory_and_jobs

    item = _scalar(3, 2) + _scalar(4, 289) + _scalar(5, 42)
    content = _event("irl", _message(2, _message(1, item)))
    quantity = _event("irx", _message(3, _scalar(1, 6) + _scalar(3, 42)))
    inventory, _ = _inventory_and_jobs(content + quantity)
    assert inventory.observed and inventory.objects[0]["quantity"] == 6


def test_fight_range_debuff_refresh_and_expiry_reach_the_snapshot():
    debuff = _scalar(2, 19) + _message(5, _scalar(2, (1 << 64) - 2))
    reset = _scalar(2, 19) + _message(5, b"")
    update = lambda record: _event("jtk", _message(1, _message(4, record)) + _scalar(2, 10))
    events = _fight_events(update(debuff) + update(reset))
    assert [event["characteristics"]["range"] for event in events] == [-2, 0]
    start = {"kind": "fighter_show", "actor_id": 10, "cell": 100, "team": 1,
             "fighter": {"id": 10, "characteristics": {"agility": 30, "range": 1}}}
    active = _fight_snapshot([start, events[0]], [], [], 123)["fighters"][0]
    assert active["characteristics"] == {"agility": 30, "range": -2}
    expired = _fight_snapshot([start, *events], [], [], 123)["fighters"][0]
    assert expired["characteristics"]["range"] == 0


def test_crafting_exchange_lifecycle_is_visible_to_the_supervisor():
    from dofus_brain.network_scan import _craft_state
    from dofus_brain.world.state import WorldState

    opened = _event("jyz", _scalar(1, 27))
    result = _event("kco", _scalar(1, 2) + _scalar(3, 468))
    craft = _craft_state(opened + result)
    assert craft["skill_id"] == 27 and craft["last_result"]["item_id"] == 468
    assert WorldState.from_scan({"craft": craft}).craft == craft
    assert _craft_state(opened + result + _event("kbr", b"")) is None


def test_crafting_result_decodes_recorded_nested_item_description():
    from dofus_brain.network_scan import _craft_state

    # Exact kco body from a successful recorded Pain d'Incarnam craft.
    result = bytes.fromhex("08021211220f180120d4032885ea183a04280c506e")
    craft = _craft_state(_event("jyz", _scalar(1, 27)) + _event("kco", result))
    assert craft["last_result"]["result_code"] == 2
    assert craft["last_result"]["item_id"] == 468


def test_fighter_team_comes_from_spawn_not_facing_direction():
    from dofus_brain.network_scan import _fighter_position

    # The live fight had both actors facing direction 5, but opposite teams.
    # Proto3 omits team 0 in the player's present spawn envelope.
    def position(actor_id, team):
        disposition = _scalar(3, 312) + _scalar(4, 5)
        spawn = _scalar(1, 1) + (_scalar(2, team) if team else b"")
        fighter = _message(8, spawn)
        return _scalar(1, actor_id) + _message(2, disposition) + _message(3, _message(4, fighter))

    assert _fighter_position(position(10, 0))["team"] == 0
    assert _fighter_position(position(20, 1))["team"] == 1
    no_spawn = _scalar(1, 10) + _message(2, _scalar(3, 312) + _scalar(4, 5))
    assert "team" not in _fighter_position(no_spawn)


def test_turn_counter_restarts_when_the_next_fight_begins():
    stream = (_event("kjp", _scalar(1, 1)) + _event("jvj", _scalar(3, 10))
              + _event("jvj", _scalar(3, 20)) + _event("jwp", b"")
              + _event("kjp", _scalar(1, 1)) + _event("jvj", _scalar(3, 10)))
    events = _fight_events(stream)
    assert [event["turn"] for event in events if event["kind"] == "turn_marker"] == [1, 2, 1]
    second_context = [event for event in events if event["kind"] == "context_creation"][-1]
    assert "turn" not in second_context


def test_fight_snapshot_tracks_turn_and_death():
    events = [
        {"kind": "fighter_show", "actor_id": 10, "cell": 100, "team": 0},
        {"kind": "fighter_show", "actor_id": -20, "cell": 200, "team": 1},
        {"kind": "turn_marker", "actor_id": 10, "turn": 3},
        {"kind": "movement", "actor_id": 10, "end_cell": 101},
        {"kind": "death", "dead_id": -20},
    ]
    fight = _fight_snapshot(events, [], [], 123)
    assert fight["active"] is True
    assert fight["turn"] == 3
    assert fight["actor_id"] == 10
    assert {f["id"] for f in fight["fighters"]} == {10, -20}
    assert next(f for f in fight["fighters"] if f["id"] == -20)["alive"] is False


def test_damage_exceeding_estimated_hp_keeps_fighter_alive_until_death_event():
    # When a capture is incomplete, damage can exceed the last known HP
    # without proving death. A later death/refresh resolves the uncertainty.
    events = [
        {"kind": "fighter_show", "actor_id": -1,
         "fighter": {"id": -1, "cell": 243, "team": 1, "hp": 36, "hp_max": 36}},
        {"kind": "hp_loss", "target_id": -1, "hp_loss": 25},
        {"kind": "hp_loss", "target_id": -1, "hp_loss": 21},
        {"kind": "movement", "actor_id": -1, "end_cell": 270},
        {"kind": "turn_marker", "actor_id": 10, "turn": 13},
    ]
    enemy = _fight_snapshot(events, [], [], 123)["fighters"][0]
    assert enemy["alive"] is True and enemy["hp"] is None and enemy["cell"] == 270

    dead = _fight_snapshot(events + [{"kind": "death", "dead_id": -1}], [], [], 123)["fighters"][0]
    assert dead["alive"] is False

    refreshed = _fight_snapshot(events + [{"kind": "fighter_refresh", "fighter": {"id": -1, "hp": 8}}], [], [], 123)["fighters"][0]
    assert refreshed["alive"] is True and refreshed["hp"] == 8


def test_fight_healing_packets_replay_tigrimas_health():
    # Recorded 2026-11-28: both Tigrimas healed between damage events.
    def damage(target, amount):
        return _event("jsq", _message(37, _scalar(5, (1 << 64) + target) + _scalar(6, amount)))

    def heal(target, amount):
        return _event("jsq", _message(39, _scalar(2, (1 << 64) + target) + _scalar(4, amount)))

    decoded = _fight_events(damage(-3, 24) + heal(-3, 22) + damage(-3, 24)
                            + damage(-1, 25) + heal(-1, 23) + damage(-1, 21))
    assert [(e["kind"], e["target_id"], e.get("hp_gain")) for e in decoded if e["kind"] == "hp_gain"] == [
        ("hp_gain", -3, 22), ("hp_gain", -1, 23),
    ]
    initial = [
        {"kind": "fighter_show", "actor_id": -3,
         "fighter": {"id": -3, "cell": 299, "team": 1, "hp": 32, "hp_max": 32}},
        {"kind": "fighter_show", "actor_id": -1,
         "fighter": {"id": -1, "cell": 270, "team": 1, "hp": 36, "hp_max": 36}},
    ]
    fighters = {f["id"]: f for f in _fight_snapshot(initial + decoded, [], [], 123)["fighters"]}
    assert (fighters[-3]["hp"], fighters[-1]["hp"]) == (6, 13)
    assert fighters[-3]["alive"] and fighters[-1]["alive"]

    capped = _fight_snapshot(initial + decoded + [{"kind": "hp_gain", "target_id": -3, "hp_gain": 100}], [], [], 123)
    assert next(f for f in capped["fighters"] if f["id"] == -3)["hp"] == 32

    unknown = _fight_snapshot(initial + [{"kind": "hp_loss", "target_id": -3, "hp_loss": 40},
                                        {"kind": "hp_gain", "target_id": -3, "hp_gain": 5}], [], [], 123)
    assert next(f for f in unknown["fighters"] if f["id"] == -3)["hp"] is None


def test_turn_owner_survives_other_fighter_movement_and_damage():
    fight = _fight_snapshot([
        {"kind": "context_creation", "context": 1},
        {"kind": "turn_marker", "actor_id": 10, "turn": 1},
        {"kind": "movement", "actor_id": 20, "end_cell": 101},
        {"kind": "hp_loss", "target_id": 20, "hp_loss": 4},
    ], [], [], 123)
    assert fight["actor_id"] == 10


def test_new_fight_does_not_reuse_previous_tactical_confirmation():
    fight = _fight_snapshot([
        {"kind": "context_creation", "context": 1},
        {"kind": "fight_map_information", "map_id": 123},
        {"kind": "fight_result"},
        {"kind": "context_creation", "context": 1},
    ], [], [], 123)
    assert fight["active"] and not fight["map_confirmed"]


def test_fighter_show_during_turn_does_not_restart_placement():
    fight = _fight_snapshot([
        {"kind": "context_creation", "context": 1},
        {"kind": "turn_marker", "actor_id": 10, "turn": 1},
        {"kind": "fighter_show", "actor_id": -3, "cell": 240, "team": 2},
    ], [], [], 123)
    assert fight["phase"] == "turn" and fight["actor_id"] == 10
    assert any(fighter["id"] == -3 for fighter in fight["fighters"])


def test_push_updates_current_target_cell_before_next_decision():
    stream = _event("jsq", _message(5, _scalar(1, (1 << 64) - 2) + _scalar(2, 247) + _scalar(3, 234)))
    event = _fight_events(stream)[0]
    assert (event["target_id"], event["start_cell"], event["end_cell"]) == (-2, 247, 234)
    fight = _fight_snapshot([
        {"kind": "fighter_show", "actor_id": -2, "cell": 247, "team": 3},
        {"kind": "turn_marker", "actor_id": 10, "turn": 1}, event,
    ], [], [], 123)
    assert next(item for item in fight["fighters"] if item["id"] == -2)["cell"] == 234
    assert fight["actor_id"] == 10


def test_fight_snapshot_clears_after_result():
    fight = _fight_snapshot([{"kind": "fighter_show", "actor_id": 10}, {"kind": "fight_result"}], [], [], 123)
    assert fight["active"] is False
    assert fight["phase"] == "out_of_fight"
    assert fight["fighters"] == []
    assert fight["actor_id"] is None


def test_tactical_map_comes_from_fight_map_information_not_context_ready():
    # Astra's current FightMapInformation alias is jnv, with map id on field 3.
    stream = _event("kjp", _scalar(1, 1))
    stream += _event("kjt", _scalar(1, 154010883))
    stream += _event("jnv", _scalar(3, 153890816) + _scalar(5, 445))
    assert _fight_map_id(stream) == 153890816


def test_tactical_map_prefers_the_fight_context_map_current_event():
    # AstraBot applies MapCurrentEvent while ContextCreationEvent says FIGHT;
    # it is the same ID its local MapReader later renders.
    stream = _event("kjp", _scalar(1, 1))
    stream += _event("jow", _scalar(1, 153891078))
    stream += _event("kjp", _scalar(1, 0))
    stream += _event("jow", _scalar(1, 154010883))
    assert _fight_map_id(stream) == 153891078


def test_tactical_map_is_not_overwritten_by_roleplay_map_after_fight_result():
    stream = _event("kjp", _scalar(1, 1))
    stream += _event("jnv", _scalar(3, 153890816))
    stream += _event("jwp", b"")
    stream += _event("jow", _scalar(1, 154010883))
    assert _fight_map_id(stream) == 153890816


def test_context_creation_marks_fight_before_fighters_arrive():
    events = _fight_events(_event("kjp", _scalar(1, 1)))
    fight = _fight_snapshot(events, [], [], 153890816)
    assert fight["active"] is True
    assert fight["phase"] == "placement"


def test_turn_event_uses_current_obfuscated_character_id_field():
    # Astra names this semantic field character_id, but this current wire
    # build maps it to field 3. Field 2 is the base turn time (e.g. 300).
    events = _fight_events(_event("jvj", _scalar(2, 300) + _scalar(3, 798638932259)))
    assert events[0]["actor_id"] == 798638932259
    assert events[0]["turn"] == 1


def test_fight_synchronize_disposition_and_obstacles_reduce_authoritative_state():
    # ActorPositionInformation: actor id=1; EntityDisposition cell=2.
    one = _message(1, _scalar(1, 10) + _message(2, _scalar(2, 101)))
    two = _message(1, _scalar(1, 20) + _message(2, _scalar(2, 201)))
    # EntitiesDispositionEvent moves actor 20; MapObstacleUpdate closes 300.
    disposition = _message(1, _scalar(1, 20) + _scalar(2, 202))
    obstacle = _message(2, _scalar(1, 1) + _scalar(2, 300))
    stream = (
        _event("kjp", _scalar(1, 1))
        + _event("juo", one + two)
        + _event("kjl", disposition)
        + _event("jpn", obstacle)
    )
    fight = _fight_snapshot(_fight_events(stream), [], [], 153890816)
    assert {fighter["id"] for fighter in fight["fighters"]} == {10, 20}
    assert next(fighter for fighter in fight["fighters"] if fighter["id"] == 20)["cell"] == 202
    assert fight["dynamic_blocked"] == [300]


def test_recorded_position_exchanges_update_the_player_and_each_flame():
    from dofus_brain.world.state import WorldState

    raw_exchanges = [
        "220d0894b4e4f4cb0310d40218f302b00108a002fcffffffffffffffff01",
        "220d0894b4e4f4cb0310f302188f03b00108a002fbffffffffffffffff01",
        "220d0894b4e4f4cb03108f0318a903b00108a002faffffffffffffffff01",
    ]
    events = _fight_events(_event("kjp", _scalar(1, 1)) + b"".join(
        _event("jsq", bytes.fromhex(raw)) for raw in raw_exchanges))
    expected_cells = {123456789012: 425, -4: 340, -5: 371, -6: 399}
    fight = _fight_snapshot(events, [], [], 207753736)
    assert {fighter["id"]: fighter["cell"] for fighter in fight["fighters"]} == expected_cells
    state = WorldState.from_scan({"fight": {"active": True, "map_id": 207753736}, "fight_events": events})
    assert {actor.id: actor.cell for actor in state.actors.values()} == expected_cells


def test_roleplay_obstacles_use_current_wire_fields_and_do_not_leak_across_fights():
    from dofus_brain.world.obstacles import roleplay_blocked
    closed = _scalar(1, 1) + _scalar(2, 101)
    opened = _scalar(2, 101)  # proto3 omits the zero-valued open state
    snapshot = _event("jnj", _scalar(10, 153890816) + _message(4, closed))
    update = _event("jpn", _message(2, opened))
    _, events, _, _ = _map_events(snapshot)
    assert roleplay_blocked({"map_id": 153890816, "map_events": events}) == {101}
    _, events, _, _ = _map_events(snapshot + update)
    assert roleplay_blocked({"map_id": 153890816, "map_events": events}) == set()
    _, events, _, _ = _map_events(snapshot + _event("kjp", _scalar(1, 1)) + _event("jpn", _message(2, closed)))
    assert roleplay_blocked({"map_id": 153890816, "map_events": events}) == set()
    _, events, _, _ = _map_events(snapshot + _event("jnj", _scalar(10, 153890817)))
    assert roleplay_blocked({"map_id": 153890817, "map_events": events}) == set()


def test_obstacle_update_replaces_earlier_list_in_both_contexts():
    from dofus_brain.world.obstacles import roleplay_blocked
    first = _event("jpn", _message(2, _scalar(1, 1) + _scalar(2, 101)))
    second = _event("jpn", _message(2, _scalar(1, 1) + _scalar(2, 102)))
    _, events, _, _ = _map_events(_event("jnj", _scalar(10, 153890816)) + first + second)
    assert roleplay_blocked({"map_id": 153890816, "map_events": events}) == {102}
    fight = _fight_snapshot(_fight_events(_event("kjp", _scalar(1, 1)) + first + second), [], [], 153890816)
    assert fight["dynamic_blocked"] == [102]
    fight = _fight_snapshot(_fight_events(_event("kjp", _scalar(1, 1)) + first + _event("jpn", b"")), [], [], 153890816)
    assert fight["dynamic_blocked"] == []


def test_fighter_sync_removes_stale_actor_and_refreshes_position():
    old = {"kind": "fighter_show", "actor_id": 10, "cell": 100, "team": 1}
    sync = {"kind": "fighter_synchronize", "fighters": [{"id": 10, "cell": 101, "alive": True}]}
    refresh = {"kind": "fighter_refresh", "fighter": {"id": 10, "cell": 102, "alive": True}}
    fight = _fight_snapshot([old, {"kind": "fighter_show", "actor_id": 20, "cell": 200, "team": 5}, sync, refresh], [], [], 1)
    assert fight["fighters"] == [{"id": 10, "cell": 102, "team": 1, "alive": True}]


def test_sequence_end_uses_current_action_completion_fields():
    events = _fight_events(_event("jsy", _scalar(2, 300) + _scalar(3, 0) + _scalar(4, 42)))
    assert events == [{"offset": 0, "type": "jsy", "kind": "sequence_end",
                       "action_id": 300, "sequence_type": 0, "author_id": 42}]


def test_fight_buff_updates_effective_points_and_removal_restores_base():
    info = _scalar(5, 173) + _scalar(8, 42) + _scalar(10, 1) + _scalar(16, 16995)
    add = _message(1, _message(1, info) + _scalar(2, 128) + _scalar(3, 43))
    remove = _scalar(1, 173) + _scalar(2, 42)
    effects = _fight_events(_event("juh", add) + _event("juu", remove))
    assert effects[0]["buff"] == {"id": 173, "target_id": 42, "source": 43, "spell_id": 16995,
                                  "effect_id": 128, "stats": {"pm": 1}}
    events = [{"kind": "fighter_show", "actor_id": 42, "pm": 1, "pa": 3}, effects[0]]
    fighter = _fight_snapshot(events, [], [], 123)["fighters"][0]
    assert (fighter["pa_effective"], fighter["pm_effective"]) == (3, 2)

    refresh = {"kind": "fighter_stats_update", "actor_id": 42, "pm": 2, "pm_current": 1}
    fighter = _fight_snapshot([*events, refresh], [], [], 123)["fighters"][0]
    assert fighter["pm_effective"] == 2  # refresh already includes the buff
    fighter = _fight_snapshot([*events, refresh, effects[1]], [], [], 123)["fighters"][0]
    assert fighter["pm_effective"] == 1 and not fighter.get("buffs")


def test_shield_refresh_before_damage_preserves_partial_shield():
    info = _scalar(5, 50) + _scalar(8, 42) + _scalar(10, 60) + _scalar(16, 16996)
    grant = _event("juh", _message(1, _message(1, info) + _scalar(2, 1040) + _scalar(3, 43)))
    stat = _scalar(2, 96) + _message(3, _scalar(2, 25))
    refresh = _event("jtk", _message(1, _message(4, stat)) + _scalar(2, 42))
    hit = _event("jsq", _message(37, _scalar(2, 35) + _scalar(5, 42) + _scalar(6, 12)))
    initial = {"kind": "fighter_show", "actor_id": 42, "hp": 100, "hp_max": 100}
    events = _fight_events(grant + refresh + hit)
    assert events[0]["buff"]["shield"] == 60
    assert events[1]["shield_points"] == 25
    assert events[2]["shield_loss"] == 35
    assert _fight_events(_event("jsq", _message(37, _scalar(5, 42) + _scalar(6, 12))))[0]["shield_loss"] == 0
    for trace in (events, [events[0], events[2]]):
        fighter = _fight_snapshot([initial, *trace], [], [], 123)["fighters"][0]
        assert fighter["hp"] == 88
        assert fighter["shield_points"] == 25
