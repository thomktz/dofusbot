"""Regression coverage for the protocol state consumed by future automation."""
from collections import deque
import json
from pathlib import Path

from dofus_brain.network_scan import NetworkCharacter, NetworkPlayer, _dialog, _join_character_actor, _map_events, _quest_objective, _quests, _fight_events, _fight_snapshot
from dofus_brain.world.map_data import GameDataProvider


def _varint(value: int) -> bytes:
    result = bytearray()
    while value > 0x7F:
        result.append((value & 0x7F) | 0x80)
        value >>= 7
    result.append(value)
    return bytes(result)


def _scalar(field: int, value: int) -> bytes:
    return _varint(field << 3) + _varint(value)


def _blob(field: int, value: bytes) -> bytes:
    return _varint((field << 3) | 2) + _varint(len(value)) + value


def _event(alias: str, payload: bytes) -> bytes:
    name = f"type.ankama.com/{alias}".encode()
    return b"\x0a" + _varint(len(name)) + name + b"\x12" + _varint(len(payload)) + payload


def test_38_login_map_and_quest_state_without_reusing_37_aliases():
    from dofus_brain.network_scan import parse_streams, scan_json

    identity = _scalar(1, 12345) + _blob(2, _scalar(1, 75) + _blob(2, b"Test Cra"))
    login = _event("kxo", _blob(1, _blob(2, identity)))
    journal = _event("idx", _blob(1, _scalar(1, 896) + _scalar(2, 1)) + _blob(3, _varint(1001))
                     + _blob(4, _scalar(1, 831) + _blob(2, _scalar(3, 1454)
                             + _blob(1, _scalar(2, 1) + _scalar(3, 5263)))))
    quest_count = _event("idr", _scalar(1, 5263) + _scalar(3, 831)
                         + _blob(2, _scalar(1, 2) + _scalar(2, 5)))
    actor = _scalar(1, 12345) + _blob(2, _scalar(4, 518)) + _blob(3, _blob(3, _blob(6, _blob(2, b"Test Cra"))))
    boat = _scalar(5, 538708) + _scalar(4, 1) + _scalar(6, 454) + _blob(2, _scalar(3, 459) + _scalar(4, 17873))
    destination = _event("jrj", _scalar(11, 183762954) + _scalar(15, 10) + _blob(14, actor) + _blob(9, boat))
    move = _event("jsc", _scalar(3, 12345) + _blob(6, _varint(518) + _varint(4096 | 465)))
    old_alias = _event("jnj", _scalar(10, 88080660))
    stream = login + journal + quest_count + destination + move + old_alias
    result = scan_json(parse_streams(stream))
    assert result["protocol_version"] == "3.8"
    assert (result["character"]["name"], result["character"]["level"], result["character"]["cell"]) == ("Test Cra", 75, 465)
    assert result["map_id"] == 183762954
    assert [(item["id"], item["skills"]) for item in result["interactives"]] == [(538708, [459])]
    assert result["quests"]["snapshot_observed"]
    assert result["quests"]["completed"] == [{"quest_id": 896}]
    quest, = result["quests"]["active"]
    assert (quest["quest_id"], quest["step_id"]) == (831, 1454)
    objective, = quest["objectives"]
    assert not objective["reached"]
    assert objective["completion"] == {"current": 2, "max": 5}
    finished = scan_json(parse_streams(stream + _event("idq", _scalar(2, 831))))
    assert finished["quests"]["active"] == []
    assert finished["quests"]["completed"] == [{"quest_id": 831}, {"quest_id": 896}]
    crossing = scan_json(parse_streams(stream + _event("jrx", _scalar(1, 88080660))))
    assert crossing["map_id"] is None and not crossing["interactives"]

    fight = _event("kdg", _scalar(6, 18)) + _event("jtr", _scalar(1, 183762963))
    result = scan_json(parse_streams(stream + fight))
    assert result["map_id"] is None and result["fight"]["active"]
    assert result["fight_map_id"] == 183762963
    assert not scan_json(parse_streams(stream + fight + destination))["fight"]["active"]
    assert scan_json(parse_streams(old_alias))["map_id"] == 88080660

    level_up = _event("kvy", _scalar(2, 76))
    leveled = scan_json(parse_streams(stream + level_up))
    assert leveled["character"]["level"] == 76


def test_38_inventory_updates_live_stack_quantities_and_pods():
    from dofus_brain.network_scan import parse_streams, scan_json

    def item(uid, gid, count):
        return _blob(1, _scalar(1, 63) + _blob(2, _scalar(4, uid) + _scalar(5, count) + _scalar(6, gid)))

    map_event = _event("jrj", _scalar(11, 88085510) + _scalar(15, 12))
    starting_bag = _event("iuf", item(2440725, 13294, 1) + _scalar(3, 10))
    pickup = _event("iuu", item(751, 678, 1))
    amount = _event("iuv", _blob(2, _scalar(1, 5) + _scalar(2, 2440725))
                    + _blob(2, _scalar(1, 3) + _scalar(2, 751))
                    + _blob(2, _scalar(1, 100) + _scalar(2, 55)))
    pods = _event("iuz", _scalar(1, 1852) + _scalar(2, 4111))
    inventory = scan_json(parse_streams(map_event + starting_bag + pickup + amount + pods))["inventory"]
    assert inventory["observed"]
    assert {row["gid"]: row["quantity"] for row in inventory["objects"]} == {13294: 5, 678: 3}
    assert inventory["seen_gids"] == [678, 13294]
    assert (inventory["weight"], inventory["weight_max"], inventory["kamas"]) == (1852, 4111, 10)


def test_38_resource_deltas_replace_old_skills_and_acknowledge_completion():
    from dofus_brain.network_scan import parse_streams, scan_json

    node, skill, cell = 473875, 215, 272
    ready = _scalar(4, 1) + _scalar(5, node) + _scalar(6, 136)
    map_event = _event("jrj", _scalar(11, 88082432) + _scalar(15, 12)
                       + _blob(9, ready + _blob(2, _scalar(3, skill) + _scalar(4, 5321))))
    taken = _event("ixb", _blob(1, ready))
    start = _event("ixe", _scalar(1, node) + _scalar(2, 60) + _scalar(3, skill) + _scalar(5, 12345))
    finish = _event("ixc", _scalar(1, skill) + _scalar(3, node))
    cooldown = _event("ixd", _blob(1, _scalar(1, 1) + _scalar(2, cell) + _scalar(4, node)))
    stream = map_event + taken + start + finish + cooldown
    result = scan_json(parse_streams(stream))
    item, = result["interactives"]
    assert item["id"] == node and item["skills"] == []
    assert [(event["kind"], event.get("element_id"), event.get("actor_id"))
            for event in result["map_events"] if event["kind"] in {"interactive_used", "interactive_ended"}] == [
        ("interactive_used", node, 12345), ("interactive_ended", node, None),
    ]
    assert result["stated_elements"][0]["state"] == 1
    assert result["stated_elements"][0]["on_current_map"]


def test_38_per_quest_refresh_activates_a_later_objective_on_the_same_step():
    from dofus_brain.network_scan import parse_streams, scan_json

    def quest(quest_id, step_id, objectives):
        body = _scalar(3, step_id)
        body += b"".join(_blob(1, _scalar(3, ident) + _scalar(2, 1 if pending else 0))
                         for ident, pending in objectives)
        return _scalar(1, quest_id) + _blob(2, body)

    map_event = _event("jrj", _scalar(11, 88085510) + _scalar(15, 12))
    snapshot = _event("idx", _blob(4, quest(1825, 2461, [(12043, True)]))
                      + _blob(4, quest(897, 1513, [(5527, True)])))
    refresh = _event("idn", _blob(1, quest(1825, 2461, [(12043, False), (12022, True)])))
    journal = scan_json(parse_streams(map_event + snapshot + refresh))["quests"]
    quests = {record["quest_id"]: record for record in journal["active"]}
    assert set(quests) == {1825, 897}
    assert [(obj["objective_id"], obj["reached"]) for obj in quests[1825]["objectives"]] == [
        (12043, True), (12022, False),
    ]


def test_38_cast_requests_use_the_client_stream_and_current_spell_field():
    from dofus_brain.network_scan import parse_streams

    map_event = _event("jrj", _scalar(11, 88085510) + _scalar(15, 12))
    cast = _event("jtw", _scalar(2, 325) + _scalar(3, 32470))
    scan = parse_streams(map_event + cast, cast + cast[:-1])
    assert scan.fight_cast_requests == [{"offset": 0, "spell_id": 32470, "cell": 325}]


def test_38_monster_group_preserves_repeated_members_and_leader():
    from dofus_brain.network_scan import parse_streams, scan_json

    gel = _scalar(1, 4) + _scalar(4, 60) + _scalar(5, 57)
    leader = _scalar(1, 1) + _scalar(4, 54) + _scalar(5, 56)
    roster = _blob(1, gel) + _blob(1, gel) + _blob(2, leader)
    variant = _blob(2, _blob(2, roster))
    actor = _scalar(1, 2**64 - 20001) + _blob(2, _scalar(4, 333)) + _blob(3, _blob(3, variant))
    npc = _scalar(1, 2**64 - 20002) + _blob(2, _scalar(4, 330))
    npc += _blob(3, _blob(3, _blob(9, _scalar(5, 383))))
    map_data = _scalar(11, 88085510) + _scalar(15, 32) + _blob(14, actor) + _blob(14, npc)
    result = scan_json(parse_streams(_event("jrj", map_data)))
    group, = result["groups"]
    assert (group["entity_id"], group["cell"]) == (-20001, 333)
    assert [(mob["monster_id"], mob["level"], mob["grade"]) for mob in group["members"]] == [
        (57, 60, 4), (57, 60, 4), (56, 54, 1),
    ]


def test_static_npc_takes_precedence_over_matching_appearance_fields():
    from dofus_brain.network_scan import _actor_record

    npc = _blob(1, _blob(4, _scalar(7, 4373)))
    look = _blob(2, _blob(3, _scalar(5, 2062)))
    raw = _scalar(1, 2**64 - 20000) + _blob(2, _scalar(3, 267)) + _blob(3, npc + look)
    actor = _actor_record(raw)
    assert actor["kind"] == "npc"
    assert actor["metadata"]["npc_id"] == 4373
    assert "members" not in actor["metadata"]


def test_38_turn_spend_and_cast_confirmation_follow_live_packets():
    from dofus_brain.network_scan import parse_streams, scan_json

    identity = _scalar(1, 12345) + _blob(2, _scalar(1, 75) + _blob(2, b"Test Cra"))
    stream = _event("kxo", _blob(1, _blob(2, identity))) + _event("kdg", _scalar(6, 18))
    fighter = _scalar(1, 12345) + _blob(2, _scalar(4, 359))
    stream += _event("kaa", _blob(2, fighter))
    stream += _event("jza", _scalar(3, 300) + _scalar(7, 12345))
    spell = _blob(5, _scalar(4, 32443)) + _scalar(7, 316)
    stream += _event("jwy", _scalar(9, 12345) + _scalar(38, 300) + _blob(19, spell))
    stream += _event("jwy", _scalar(9, 12345) + _scalar(38, 300)
                     + _blob(19, spell + _blob(3, _scalar(6, 1))))
    spent = _scalar(1, 3) + _scalar(5, 2) + _scalar(6, 2**64 - 3) + _scalar(7, 6)
    stat = _blob(2, spent) + _scalar(5, 1)
    stream += _event("jzi", _blob(1, _blob(1, stat)) + _scalar(2, 12345))
    stream += _event("jxf", _scalar(2, 5) + _scalar(3, 12345))
    result = scan_json(parse_streams(stream))
    fight = result["fight"]
    assert fight["actor_id"] == 12345
    me, = fight["fighters"]
    assert (me["pa"], me["pa_current"]) == (8, 5)
    cast, = [event for event in result["fight_events"] if event["kind"] == "spell_cast"]
    assert (cast["spell_id"], cast["destination_cell"]) == (32443, 316)
    assert result["fight_events"][-1]["author_id"] == 12345


def test_38_fight_roster_separates_monster_species_from_level():
    from dofus_brain.network_scan import parse_streams, scan_json

    map_event = _event("jrj", _scalar(11, 88085510) + _scalar(15, 12))
    fight = _event("kdg", _scalar(6, 18))
    # FightSynchronize record for Gelanal le Huileux, captured at level 60.
    species = _scalar(1, 60) + _scalar(2, 4) + _scalar(3, 2487)
    stats = _blob(9, _blob(1, species))
    fighter = _scalar(1, 2**64 - 1) + _blob(2, _scalar(4, 325)) + _blob(3, _blob(2, stats))
    result = scan_json(parse_streams(map_event + fight + _event("kaa", _blob(2, fighter))))
    enemy, = result["fight"]["fighters"]
    assert (enemy["monster_id"], enemy["level"], enemy["grade"]) == (2487, 60, 4)


def test_38_summon_event_supplies_live_fighter_stats_and_team():
    from dofus_brain.network_scan import parse_streams, scan_json

    map_event = _event("jrj", _scalar(11, 88085510) + _scalar(15, 12))
    own_team = _blob(3, _blob(2, _blob(5, _scalar(1, 1))))
    roster = _event("kaa", _blob(2, _scalar(1, 12345) + own_team))
    turn = _event("jza", _scalar(7, 12345))
    actor = _blob(3, _blob(2, _scalar(1, 2**64 - 2) + _blob(2, _scalar(4, 241))))
    stats = _blob(1, _blob(3, _scalar(1, 425)))
    stats += b"".join(_blob(1, _blob(3, b"") + _scalar(5, stat)) for stat in (1, 11, 23, 96, 97))
    traits = _blob(4, stats + _scalar(4, 12345))
    model = _blob(7, _blob(3, _scalar(1, 8348) + _scalar(2, 1)))
    summon = _event("jwy", _scalar(38, 181) + _blob(5, _blob(1, _blob(1, actor + traits + model))))
    result = scan_json(parse_streams(map_event + _event("kdg", _scalar(6, 18)) + roster + turn + summon))
    bot, = [f for f in result["fight"]["fighters"] if f["id"] == -2]
    assert result["fight"]["phase"] == "turn"
    assert {key: bot[key] for key in ("team", "monster_id", "summoner_id", "cell", "hp", "hp_max", "pa", "pm", "shield_points")} == {
        "team": 0, "monster_id": 8348, "summoner_id": 12345, "cell": 241, "hp": 425, "hp_max": 425,
        "pa": 0, "pm": 0, "shield_points": 0,
    }


def test_38_fight_result_records_outcome_and_loot():
    from dofus_brain.network_scan import parse_streams, scan_json

    map_event = _event("jrj", _scalar(11, 88085510) + _scalar(15, 12))
    fight = _event("kdg", _scalar(6, 18))
    fighter = _scalar(5, 12345) + _blob(1, _blob(1, _blob(1, _scalar(3, 12176))))
    loot = _blob(1, _scalar(3, 57) + _blob(5, _scalar(1, 13294) + _scalar(3, 1))) + _scalar(2, 6)
    win = _event("jyd", _blob(4, _blob(2, loot) + _scalar(3, 2) + _blob(4, fighter)))
    loss = _event("jyd", _blob(4, _blob(2, b"") + _blob(4, _scalar(5, 12345))))
    result = scan_json(parse_streams(map_event + fight + win))
    assert not result["fight"]["active"]
    reward, = result["fight_events"][-1]["rewards"]
    assert (reward["actor_id"], reward["outcome"], reward["kamas"], reward["experience_fight_delta"]) == (12345, 2, 6, 12176)
    assert reward["groups"] == [{"source_monster_id": 57, "items": [{"item_id": 13294, "quantity": 1}], "unparsed": []}]
    defeat = scan_json(parse_streams(map_event + fight + loss))
    assert defeat["fight_events"][-1]["rewards"][0]["outcome"] == 0


def test_dialogue_identity_does_not_reuse_an_actor_id_from_an_older_map():
    from types import SimpleNamespace
    from dofus_brain.server import Hub

    hub = Hub.__new__(Hub)
    hub._map_assets = SimpleNamespace(terrain=lambda _: None, position=lambda _: None)
    hub._game_data = SimpleNamespace(npc_name=lambda _: "Old NPC", dialog_text=lambda *a, **k: "Dialogue")
    old = {"kind": "map_snapshot", "offset": 1, "map_id": 10,
           "actors": [{"entity_id": -9, "kind": "npc", "metadata": {"npc_id": 123}}]}
    current = {"kind": "map_snapshot", "offset": 2, "map_id": 11,
               "actors": [{"entity_id": -9, "kind": "monster_group"}]}
    result = {"map_id": 11, "map_events": [old, current],
              "dialog": {"actor_id": -9, "npc_id": 123, "message_id": 42, "replies": [77]}}
    hub._attach_map_asset(result)
    assert "npc_id" not in result["dialog"]
    assert result["dialog"]["options"] == [{"reply_id": 77, "text": None}]


def test_archived_astrub_bank_and_profession_xp_receipts():
    from dofus_brain.network_scan import _any_events, _fields, _inventory_and_jobs, _storage_state
    from dofus_brain.world.profession_plan import profession_estimate
    from dofus_brain.world.profession_xp import receipt_xp_samples
    from dofus_brain.world.world_route import WorldRouteProvider

    fixture = json.loads((Path(__file__).parent / "fixtures/profession_capture_excerpt.json").read_text())
    packets = fixture["packets"]

    def stream(rows):
        return b"".join(_event(alias, bytes.fromhex(payload)) for _, alias, payload in rows)

    def through(offset):
        return [row for row in packets if row[0] <= offset]

    def current_maps(rows):
        return [v for _, alias, data in _any_events(stream(rows)) if alias == "jow"
                for n, wire, v in _fields(data) if n == 1 and wire == 0]

    dialogue = _dialog(stream(through(192480)))
    assert (dialogue.message_id, dialogue.params, dialogue.replies) == (48366, ["0"], [64361, 64362])
    game_data = GameDataProvider()
    assert game_data.npc_name(520) == "Essiac d'Engrape"
    assert game_data.npc_reply_text(520, dialogue.replies[0]) == "Consulter son coffre personnel."
    assert current_maps(through(192628)) == [153880835, 192416776, 192415750]
    bank = _storage_state(stream(through(192628)))
    assert (bank["kind"], bank["exchange_type"], bank["max_slots"], bank["items_observed"]) == ("bank", 15, 2147483647, True)
    assert _storage_state(stream(through(193816))) is None
    assert current_maps(packets)[-4:] == [192415750, 191104002, 192416776, 153880835]
    _, route_events, *_ = _map_events(stream(packets))
    portal = next(event for event in route_events if event["kind"] == "interactive_used")
    edge = WorldRouteProvider().route(192416776, 153880835)["steps"][0]
    assert (portal["element_id"], portal["skill_id"]) == (edge["id"], edge["skill_id"]) == (515866, 184)

    activity = deque(maxlen=256)
    _, jobs = _inventory_and_jobs(stream(packets), profession_events=activity)
    assert (jobs[0].job_id, jobs[0].level, jobs[0].xp) == (28, 8, 574)
    samples = receipt_xp_samples(activity, {289: {(28, 1)}, 303: {(2, 1)}}, {399: 28})
    assert (samples[0]["kind"], samples[0]["item_id"], samples[0]["xp"]) == ("craft", 399, 5)
    wheat = samples[1:-1]
    assert [row["quantity"] for row in wheat] == [6, 4, 6, 7, 2, 7, 6, 8]
    assert [row["xp"] for row in wheat] == [10, 11, 10, 10, 10, 11, 10, 10]
    estimate = profession_estimate(samples, "gather", 289, 28, 7)
    assert estimate["xp_per_action"] == 72 / 7
    assert estimate["xp_per_unit"] == 72 / 38
    assert estimate["units_per_action"] == 38 / 7
    ash = samples[-1]
    assert (ash["job_id"], ash["level"], ash["item_id"], ash["quantity"], ash["xp"]) == (2, 6, 303, 1, 10)


def test_profession_receipts_do_not_assign_xp_to_two_possible_actions_or_across_a_map_change():
    from dofus_brain.world.profession_xp import receipt_xp_samples

    before = {"kind": "xp", "offset": 1, "jobs": [{"job_id": 28, "level": 1, "xp": 3}]}
    action = {"kind": "gather", "offset": 2, "item_id": 289, "quantity": 2}
    after = {"kind": "xp", "offset": 4, "jobs": [{"job_id": 28, "level": 1, "xp": 8}]}
    gather = {289: {(28, 1)}}
    assert not receipt_xp_samples([before, action, {**action, "offset": 3}, after], gather, {})
    ambiguous = {**action, "offset": 3, "item_id": 290}
    assert not receipt_xp_samples([before, action, ambiguous, after], {**gather, 290: {(28, 1), (2, 1)}}, {})
    assert not receipt_xp_samples([before, action, {"kind": "boundary", "scope": "map", "offset": 3}, after], gather, {})
    assert receipt_xp_samples([before, action, after], gather, {})[0]["xp"] == 5


def test_haven_chest_snapshot_and_transfer_follow_recorded_exchange_events():
    from dofus_brain.network_scan import _storage_state
    def item(qty):
        return _blob(1, _scalar(3, qty) + _scalar(4, 385) + _scalar(5, 1193840)) + _scalar(4, 63)
    opened = _event("jyf", _scalar(1, 18))
    snapshot = _event("irp", _blob(2, item(1)))
    weight = _event("keg", _scalar(1, 1015) + _scalar(2, 1))
    state = _storage_state(opened + snapshot + weight)
    assert state["kind"] == "chest" and state["items_observed"] is True
    assert state["objects"] == [{"quantity": 1, "gid": 385, "uid": 1193840}]
    assert (state["weight"], state["weight_max"]) == (1, 1015)
    updated = _event("itn", _blob(1, item(13)))
    assert _storage_state(opened + snapshot + weight + updated)["objects"][0]["quantity"] == 13
    removed = _event("isl", _blob(2, _varint(1193840)))
    assert _storage_state(opened + snapshot + weight + updated + removed)["objects"] == []
    assert _storage_state(opened + _event("kbr", b"")) is None
    assert _storage_state(_event("jyf", _scalar(1, 2)) + snapshot) is None


def test_bank_exchange_uses_slot_limit_and_single_storage_removals():
    from dofus_brain.network_scan import _storage_state

    opened = _event("jyf", _scalar(1, 6) + _scalar(2, 20_000))
    item = _blob(1, _scalar(3, 5) + _scalar(4, 385) + _scalar(5, 123))
    snapshot = _event("irp", _scalar(1, 250) + _blob(2, item))
    state = _storage_state(opened + snapshot)
    assert state["kind"] == "bank"
    assert state["items_observed"] is True and state["kamas"] == 250
    assert state["objects"] == [{"uid": 123, "gid": 385, "quantity": 5}]
    assert _storage_state(opened + snapshot + _event("itf", _scalar(1, 123)))["objects"] == []
    assert _storage_state(opened + snapshot + _event("jow", _scalar(1, 111))) is None


def test_bulk_bag_events_keep_stock_accurate_for_bank_confirmation():
    from dofus_brain.network_scan import _inventory_and_jobs

    def item(uid, gid, quantity):
        return _blob(1, _scalar(3, quantity) + _scalar(4, gid) + _scalar(5, uid)) + _scalar(4, 63)

    initial = _event("irl", _blob(2, item(10, 385, 50)))
    added = _event("isg", _blob(1, item(11, 386, 20)) + _blob(1, item(12, 387, 10)))
    updated = _event("irq", _blob(1, _scalar(1, 3) + _scalar(3, 10))
                     + _blob(1, _scalar(1, 8) + _scalar(3, 12)))
    removed = _event("iru", _blob(1, _varint(11)))
    inventory, _ = _inventory_and_jobs(initial + added + updated + removed)
    assert inventory.observed
    assert {obj["gid"]: obj["quantity"] for obj in inventory.objects} == {385: 3, 387: 8}


def test_profession_experience_preserves_job_identity_and_absolute_xp():
    from dofus_brain.network_scan import _inventory_and_jobs

    # Layout of the observed baseline: Farmer 7 at 426 XP and
    # a different profession at level 1 with omitted zero fields.
    farmer = _scalar(1, 7) + _scalar(2, 426) + _scalar(3, 420) + _scalar(5, 2) + _scalar(6, 560)
    starter = _scalar(1, 1) + _scalar(5, 13) + _scalar(6, 20)
    first = _event("ipz", _blob(1, farmer) + _blob(1, starter))
    _, jobs = _inventory_and_jobs(first)
    assert [(job.job_id, job.level, job.xp, job.xp_floor, job.xp_next) for job in jobs] == [
        (2, 7, 426, 420, 560), (13, 1, 0, 0, 20),
    ]
    leveled = _scalar(1, 8) + _scalar(2, 565) + _scalar(3, 560) + _scalar(5, 2) + _scalar(6, 720)
    _, updated = _inventory_and_jobs(first + _event("ipz", _blob(1, leveled)))
    assert len(updated) == 2 and updated[1] == jobs[1]
    assert updated[0].level == 8 and updated[0].xp - jobs[0].xp == 139
    assert updated[0].update_offset > jobs[0].update_offset


def test_challenge_proposals_selection_and_result_follow_recorded_wire_fields():
    # Field layout from a recorded placement: proposal 4 vs 969, then 4 fails.
    first = _scalar(1, 2) + _scalar(2, 4) + _scalar(3, 95) + _scalar(4, 95)
    second = _scalar(1, 2) + _scalar(2, 969) + _scalar(3, 125) + _scalar(4, 125)
    stream = (_event("kjp", _scalar(1, 1)) + _event("kue", _scalar(3, 15) + _blob(4, first) + _blob(4, second))
              + _event("ktm", _blob(2, first)) + _event("ktk", _scalar(3, 4)))
    events = _fight_events(stream)
    snap = _fight_snapshot(events, [], [], None)
    assert [entry["id"] for entry in snap["challenge_proposals"]] == [4, 969]
    assert snap["challenges"][0]["id"] == 4 and snap["challenges"][0]["success"] is False


def test_fight_stats_decode_current_mp_without_double_counting_spent_points():
    # Captured jtk: base MP=3, current adjustment=-2, spent counter=2.
    usable = _scalar(4, 3) + _scalar(6, (1 << 64) - 2) + _scalar(7, 2)
    record = _blob(1, usable) + _scalar(2, 23)
    events = _fight_events(_event("jtk", _blob(1, _blob(4, record)) + _scalar(2, 100)))
    assert events[0]["pm_current"] == 1
    snapshot = _fight_snapshot([{"kind": "fighter_show", "actor_id": 100,
                                 "fighter": {"id": 100, "cell": 1, "team": 0, "pm": 3}}, *events], [], [], 10)
    assert snapshot["fighters"][0]["pm"] == 3
    assert snapshot["fighters"][0]["pm_current"] == 1


def test_active_quest_snapshot_retains_step_and_objective_progress() -> None:
    # The current obfuscated build shuffles field numbers.  This records only
    # the stable nested shape: QuestActive → Details → QuestObjective.
    objective = _scalar(4, 12345) + _scalar(1, 0) + _blob(3, _scalar(1, 2) + _scalar(2, 5))
    details = _scalar(1, 42) + _blob(2, objective)
    active = _scalar(1, 123) + _blob(2, details)
    result = _quests(_event("ica", _blob(6, active)))
    assert result == {"active": [{"quest_id": 123, "step_id": 42, "objectives": [
        {"objective_id": 12345, "reached": True, "protocol_pending": False, "params": [], "completion": {"current": 2, "max": 5}},
    ]}], "completed": [], "snapshot_observed": True}


def test_objective_completion_uses_field_numbers_and_preserves_missing_values() -> None:
    objective = _scalar(4, 12345)
    assert _quest_objective(objective + _blob(3, _scalar(2, 5) + _scalar(1, 2)))["completion"] == {"current": 2, "max": 5}
    assert _quest_objective(objective + _blob(3, _scalar(2, 5)))["completion"] == {"current": None, "max": 5}
    assert _quest_objective(objective + _blob(3, _scalar(1, 2)))["completion"] == {"current": 2, "max": None}


def test_quest_snapshot_inverts_the_live_client_pending_flag() -> None:
    # Astra maps ibf field 1 by name, but the current client presents 1 as a
    # pending objective in its quest UI.  Keep the raw flag for diagnostics
    # and expose a truthy ``reached`` only for a completed objective.
    objective = _scalar(4, 12345) + _scalar(1, 1)
    details = _scalar(1, 42) + _blob(2, objective)
    active = _scalar(1, 123) + _blob(2, details)
    result = _quests(_event("ica", _blob(6, active)))
    objective = result["active"][0]["objectives"][0]
    assert objective["protocol_pending"] is True
    assert objective["reached"] is False


def test_incremental_objective_validation_supersedes_snapshot_pending_flag():
    objective = _scalar(4, 12345) + _scalar(1, 1)
    details = _scalar(1, 42) + _blob(2, objective)
    active = _scalar(1, 123) + _blob(2, details)
    stream = _event("ica", _blob(6, active)) + _event("ibg", _scalar(1, 123) + _scalar(2, 12345))
    decoded = _quests(stream)["active"][0]["objectives"][0]
    assert decoded["reached"] is True and decoded["protocol_pending"] is True
    assert decoded["validated_after_snapshot"] is True


def test_recorded_incremental_counter_updates_only_known_objective():
    objective = _scalar(4, 19260) + _scalar(1, 1) + _blob(3, _scalar(2, 3))
    active = _scalar(1, 2512) + _blob(2, _scalar(1, 3193) + _blob(2, objective))
    snapshot = _event("ica", _blob(6, active))
    update = _event("ibw", _scalar(1, 19260) + _blob(3, _scalar(1, 1)) + _scalar(4, 2512))
    decoded = _quests(snapshot + update)["active"][0]["objectives"][0]
    assert decoded["completion"] == {"current": 1, "max": 3}
    assert decoded["reached"] is False
    other = _event("ibw", _scalar(1, 99999) + _blob(3, _scalar(1, 2)) + _scalar(4, 2512))
    assert _quests(snapshot + other)["active"][0]["objectives"][0]["completion"] == {"current": None, "max": 3}


def test_dialog_keeps_every_stage_and_clears_when_closed() -> None:
    created = _event("ilx", _scalar(5, 501))
    first = _event("ilf", _blob(1, _scalar(1, 11)) + _blob(1, _scalar(1, 12)) + _blob(2, b"Chern-Simons") + _scalar(3, 9001))
    second = _event("ilf", _blob(1, _scalar(1, 21)) + _scalar(3, 9002))
    dialog = _dialog(created + first + second)
    assert dialog is not None
    assert dialog.actor_id == 501
    assert dialog.message_id == 9002
    assert dialog.replies == [21]
    assert dialog.stages == [
        {"message_id": 9001, "params": ["Chern-Simons"], "replies": [11, 12], "replies_decoded": True},
        {"message_id": 9002, "params": [], "replies": [21], "replies_decoded": True},
    ]
    assert _dialog(created + first + _event("kis", b"")) is None


def test_dialog_distinguishes_terminal_message_from_undecoded_reply():
    created = _event("ilx", _scalar(5, 501))
    message = _scalar(3, 9003)
    terminal = _dialog(created + _event("ilf", message)).stages[-1]
    malformed = _dialog(created + _event("ilf", message + _blob(1, _scalar(2, 20)))).stages[-1]
    assert terminal["replies"] == malformed["replies"] == []
    assert terminal["replies_decoded"] is True
    assert malformed["replies_decoded"] is False


def test_interactive_retains_static_skill_and_protocol_instance_uid() -> None:
    # Astra's InteractiveElementSkill has skill_instance_uid (field 1) and
    # static skill_id (field 3). The former, not the latter, must be sent by
    # InteractiveUseRequest.
    skill = _scalar(1, 99123) + _scalar(3, 68)
    interactive = _scalar(2, 1) + _scalar(6, 444) + _blob(5, skill)
    _map, _events, interactives, _states = _map_events(_event("jnj", _blob(7, interactive)))
    assert interactives == [{"id": 444, "cell": None, "type_id": None, "skills": [68],
                             "skill_instances": [{"skill_id": 68, "skill_instance_uid": 99123, "name_id": None}],
                             "available": True, "_offset": 0, "metadata": {"raw": interactive.hex()}}]


def test_interactive_omitted_on_map_flag_is_false_even_with_enabled_skill():
    skill = _scalar(1, 99123) + _scalar(3, 68)
    interactive = _scalar(6, 444) + _blob(5, skill)
    _, _, records, _ = _map_events(_event("jnj", _blob(7, interactive)))
    assert records[0]["available"] is False
    assert records[0]["skill_instances"][0]["skill_instance_uid"] == 99123


def test_stated_resource_separates_on_map_flag_from_harvest_state():
    # Captured lfv records: field 2 is a boolean; absent proto3 state (5)
    # is zero. A later stated update reports state 1 after harvesting.
    initial = _scalar(2, 1) + _scalar(3, 537702) + _scalar(4, 54)
    used = _scalar(3, 537702) + _scalar(4, 54) + _scalar(5, 1)
    stream = _event("jnj", _blob(2, initial)) + _event("itw", _blob(1, used))
    _, events, _, stated = _map_events(stream)
    assert events[0]["kind"] == "map_snapshot"
    assert stated[0]["state"] == 1 and stated[0]["on_current_map"] is False
    _, _, _, initial_only = _map_events(_event("jnj", _blob(2, initial)))
    assert initial_only[0]["state"] == 0 and initial_only[0]["on_current_map"] is True


def test_interactive_error_identifies_the_actual_element_and_skill_instance():
    payload = _blob(1, _varint(55)) + _scalar(2, 537702) + _scalar(3, 981)
    _, events, _, _ = _map_events(_event("ity", payload))
    assert events[0]["kind"] == "interactive_error"
    assert events[0]["element_id"] == 537702
    assert events[0]["skill_instance_uid"] == 981


def test_success_expansion_follows_nested_achievement_criteria() -> None:
    """A combined success goal must not lose quests hidden behind ``OA``."""
    data = GameDataProvider()
    resolved = data.resolve_achievements("En route pour l aventure and Des debuts exemplaires")
    assert {item["achievement_id"] for item in resolved} == {644, 1378}
    plan = data.achievement_plan(644)
    assert {1639, 1642, 1649, 1633}.issubset(plan["quest_ids"])
    assert {1379, 1380, 649, 1381}.issubset({item["achievement_id"] for item in plan["achievements"]})


def test_success_goal_keeps_a_whole_success_graph_when_the_title_has_a_small_typo() -> None:
    """Phone-entered goals must not silently omit a requested success."""
    data = GameDataProvider()
    resolved = data.resolve_achievements("Do successes En route pour l'aventure AND des debuts examplaires")
    assert {item["achievement_id"] for item in resolved} == {644, 1378}


def test_trade_request_and_close_use_current_astra_aliases() -> None:
    request = _event("kaz", _scalar(1, 3) + _scalar(2, 42) + _scalar(3, 77))
    close = _event("kbr", _scalar(1, 3) + _scalar(2, 1))
    _map, events, _interactives, _states = _map_events(request + close)
    assert events == [
        {"kind": "trade_requested", "type": "kaz", "offset": 0, "exchange_type": 3, "target_id": 42, "source_id": 77},
        {"kind": "exchange_left", "type": "kbr", "offset": len(request), "dialog_type": 3, "success": True},
    ]


def test_incremental_quest_events_follow_known_quest_identity() -> None:
    # Give the snapshot one active quest/objective, then deliberately reverse
    # scalar ordering in the incremental packets. Known active quest identity
    # must win over wire order.
    objective = _scalar(4, 12345) + _scalar(1, 0)
    details = _scalar(1, 42) + _blob(2, objective)
    active = _scalar(1, 123) + _blob(2, details)
    stream = _event("ica", _blob(6, active))
    stream += _event("ici", _scalar(9, 77) + _scalar(2, 123))
    stream += _event("ibg", _scalar(8, 12345) + _scalar(1, 123))
    stream += _event("ibe", _scalar(1, 123) + _scalar(2, 77))
    quest = _quests(stream)["active"][0]
    assert quest["step_id"] == 77
    assert quest["validated_step_id"] == 77
    assert quest["objectives"] == []  # old step data is no longer current


def test_new_quest_snapshot_replaces_finished_list():
    old = _event("ica", _blob(1, _scalar(1, 1) + _scalar(2, 123)))
    new = _event("ica", _blob(1, _scalar(1, 1) + _scalar(2, 456)))
    assert _quests(old + new)["completed"] == [{"quest_id": 456}]
    assert _quests(b"")["snapshot_observed"] is False
    assert _quests(_event("ica", b""))["snapshot_observed"] is True


def test_repeatable_quest_is_active_and_historical_regardless_of_snapshot_order():
    details = _scalar(1, 42) + _blob(2, _scalar(4, 12345))
    active = _blob(6, _scalar(1, 123) + _blob(2, details))
    completed = _blob(1, _scalar(1, 1) + _scalar(2, 123))
    for records in (active + completed, completed + active):
        result = _quests(_event("ica", records))
        assert result["active"][0]["quest_id"] == 123
        assert result["active"][0]["step_id"] == 42
        assert result["completed"] == [{"quest_id": 123}]


def test_quest_objective_local_data_resolves_text_without_id_collisions() -> None:
    data = GameDataProvider()
    # Parameter 1 in this recipe objective is a quantity, but it also happens
    # to be a valid NPC ID. The resolver must not turn it into an NPC name.
    craft = data.quest_objective_info(9863)
    assert craft["description"] == "Fabriquer 1 Pain d'Incarnam et fermer l'interface"
    assert craft["parameter_labels"] == {"parameter0": "Pain d'Incarnam"}
    talk = data.quest_objective_info(13793)
    assert talk["description"] == "Aller voir Milicienne de Bonta"
    generic = data.quest_objective_info(9815)
    assert generic["description"] == "Examiner le zaap des pâturages"
    assert generic["parameters"]["parameter0"] == 544342
    assert data.quest_objective_info(9805)["description"] == "Lire la recette de la galette d'Incarnam"
    hunt = data.quest_objective_info(13787)
    assert hunt["description"] == "Vaincre x4 Boufton Blanc"
    assert hunt["parameter_labels"]["parameter0"] == "Boufton Blanc"
    assert data.quest_objective_info(13792)["description"] == "Ramener à Cindy Cah : x15 Caissette de Babioles"


def test_local_quest_database_search_and_record() -> None:
    data = GameDataProvider()
    assert any(result["quest_id"] == 1629 for result in data.search_quests("anneau"))
    record = data.quest_record(1629)
    assert record["found"] is True
    assert record["name"] == "L'anneau de tous les dangers"
    assert len(record["steps"]) == 1


def test_local_quest_graph_links_unlocks_and_success_groups() -> None:
    data = GameDataProvider()
    graph = data.quest_graph(1629)
    assert graph["found"] is True
    assert any(item["quest_id"] == 1630 for item in graph["unlocks"])
    assert any(item["achievement_id"] == 1378 for item in data.quest_graph(1631)["success_groups"])


def test_character_header_joins_name_and_cell_from_roleplay_or_fight_actor() -> None:
    character = NetworkCharacter(entity_id=42)
    _join_character_actor(character, [NetworkPlayer(42, "Chern-Simons", 22)], [])
    assert (character.name, character.cell) == ("Chern-Simons", 22)
    fighting = NetworkCharacter(entity_id=42)
    _join_character_actor(fighting, [], [NetworkPlayer(42, "Chern-Simons", 301)])
    assert (fighting.name, fighting.cell) == ("Chern-Simons", 301)
