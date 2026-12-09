from types import SimpleNamespace

from dofus_brain.skills.combat import FightSession
from dofus_brain.skills.rl_fight import policy_snapshot


def test_rl_snapshot_keeps_turn_start_points_and_confirmed_cells():
    own = SimpleNamespace(id="1", name="Cra", team="ally", is_self=True, cell=330,
                          hp=790, hp_max=790, pa=8, pm=4, characteristics={})
    fight = SimpleNamespace(fighters=[own], blocked_cells=[], los_blocked_cells=[])
    raw = {"fighters": [{"id": 1}], "events": [
        {"kind": "fighter_show", "actor_id": 1, "cell": 330},
        {"kind": "turn_marker", "actor_id": 1},
    ]}
    session = FightSession([], "ranged")
    session.start_turn()
    policy_snapshot(fight, raw, session, 9, 8, 4, range(560), 0, [])

    raw["events"].extend([
        {"kind": "movement", "actor_id": 1, "path_cells": [330, 316, 302], "end_cell": 302},
        {"kind": "fighter_dispositions", "dispositions": [{"actor_id": 1, "cell": 289}]},
        {"kind": "slide", "target_id": 1, "start_cell": 289, "end_cell": 303},
    ])
    own.cell = 303
    own.pa = own.pm = 0
    row = policy_snapshot(fight, raw, session, 9, 0, 0, range(560), 2, [])["fighters"][0]
    assert (row["pa"], row["pa_max"], row["pm"], row["pm_max"]) == (0, 8, 0, 4)
    assert row["turn_start_cell"] == 330
    assert row["visited_cells"] == [289, 302, 303, 316, 330]

    session.start_turn(pa_current=7, pm_current=0)
    raw["events"].append({"kind": "turn_marker", "actor_id": 1})
    row = policy_snapshot(fight, raw, session, 9, 7, 0, range(560), 0, [])["fighters"][0]
    assert (row["pa_max"], row["pm_max"]) == (7, 0)
    assert row["turn_start_cell"] == 303
    assert row["visited_cells"] == [303]


def test_rl_snapshot_uses_confirmed_turn_order_and_inserts_live_summons():
    fighters = [SimpleNamespace(id=str(ident), name=str(ident), team="ally" if ident == 1 else "enemy",
                                is_self=ident == 1, cell=cell, hp=10, hp_max=10, pa=2, pm=1, characteristics={})
                for ident, cell in [(1, 330), (-1, 302), (-2, 289), (-3, 303), (-4, 315)]]
    raw = {"fighters": [{"id": 1}, {"id": -1}, {"id": -2, "summoner_id": -1},
                        {"id": -3, "summoner_id": -1}, {"id": -4, "summoner_id": -1}],
           "events": [{"kind": "turn_marker", "actor_id": actor} for actor in (1, -1, -3, -2, 1)]}
    fight = SimpleNamespace(fighters=fighters, blocked_cells=[], los_blocked_cells=[])
    session = FightSession([], "ranged")
    session.start_turn(2, 1)
    snapshot = policy_snapshot(fight, raw, session, 9, 2, 1, range(560), 0, [])
    assert snapshot["order"] == ["1", "-1", "-4", "-3", "-2"]

    raw["events"] = raw["events"][-1:]
    assert policy_snapshot(fight, raw, session, 9, 2, 1, range(560), 0, [])["order"] == []
    raw["order"] = [-1, -3, -2, 1]
    assert policy_snapshot(fight, raw, session, 9, 2, 1, range(560), 0, [])["order"] == ["-1", "-4", "-3", "-2", "1"]


def test_rl_snapshot_exposes_active_buffs_and_effective_opponent_points():
    own = SimpleNamespace(id="1", name="Cra", team="ally", is_self=True, cell=330,
                          hp=790, hp_max=790, pa=8, pm=4, characteristics={"power": 30})
    enemy = SimpleNamespace(id="-1", name="Flame", team="enemy", is_self=False, cell=302,
                            hp=350, hp_max=350, pa=2, pm=1, characteristics={})
    fight = SimpleNamespace(fighters=[own, enemy], blocked_cells=[], los_blocked_cells=[])
    raw = {"fighters": [
        {"id": 1, "buff_stat_base": {"power": 10}, "turn_count": 4, "buffs": [
            {"spell_id": 200, "effect_id": 138, "applied_turn": 3, "stats": {"power": 20}, "source": 1},
            {"spell_id": 32465, "effect_id": 280, "modified_spell_id": 32445, "value": 3},
        ]},
        {"id": -1, "pm_current": 0, "pm_effective": 2, "buffs": [
            {"spell_id": 16995, "effect_id": 128, "stats": {"pm": 1}, "source": -1},
        ]},
    ]}
    session = FightSession([], "ranged")
    session.start_turn()
    snapshot = policy_snapshot(fight, raw, session, 9, 7, 3, range(560), 1, [],
                               spell_info=lambda _: {"effects": [{"action_id": 138, "duration": 3}]})
    own_row, enemy_row = snapshot["fighters"]
    assert own_row["characteristics"]["power"] == 10
    assert own_row["buffs"] == [{"source": 1, "spell_id": 200, "effect_id": 138, "stats": {"power": 20}, "turns": 2}]
    assert own_row["spell_buffs"][0]["modified_spell_id"] == 32445
    assert (own_row["pa"], own_row["pm"], enemy_row["pa"], enemy_row["pm"]) == (7, 3, 2, 2)


def test_rl_snapshot_passes_current_shields_as_remaining_buff_amounts():
    own = SimpleNamespace(id="1", name="Cra", team="ally", is_self=True, cell=330,
                          hp=120, hp_max=150, pa=8, pm=4, characteristics={})
    enemy = SimpleNamespace(id="-1", name="Flame", team="enemy", is_self=False, cell=302,
                            hp=30, hp_max=350, pa=2, pm=1, characteristics={})
    fight = SimpleNamespace(fighters=[own, enemy], blocked_cells=[], los_blocked_cells=[])
    raw = {"fighters": [
        {"id": 1, "shield_points": 20},
        {"id": -1, "shield_points": 25, "buffs": [
            {"spell_id": 16996, "effect_id": 1040, "shield": 60, "source": -2, "turns": 2},
        ]},
    ]}
    session = FightSession([], "ranged")
    session.start_turn()
    snapshot = policy_snapshot(fight, raw, session, 9, 8, 4, range(560), 0, [])
    our_row, enemy_row = snapshot["fighters"]
    assert our_row["shield_points"] == 20 and our_row["buffs"] == [{"shield": 20, "turns": 1}]
    assert enemy_row["hp"] == 30 and enemy_row["shield_points"] == 25
    assert (our_row["shield"], enemy_row["shield"]) == (20, 25)
    assert enemy_row["buffs"] == [{"spell_id": 16996, "effect_id": 1040, "shield": 25, "source": -2, "turns": 2}]
    assert raw["fighters"][1]["buffs"][0]["shield"] == 60
    raw["fighters"][0]["shield_points"] = 0
    raw["fighters"][1].pop("shield_points")
    raw["fighters"][1]["buffs"].append({"shield": 15, "turns": 1})
    snapshot = policy_snapshot(fight, raw, session, 9, 8, 4, range(560), 0, [])
    assert [row["shield"] for row in snapshot["fighters"]] == [0, 75]


def test_rl_snapshot_includes_unmodelled_learned_spells_and_zero_point_summons():
    own = SimpleNamespace(id="1", name="Cra", team="ally", is_self=True, cell=330,
                          hp=120, hp_max=150, pa=8, pm=4, characteristics={})
    beacon = SimpleNamespace(id="-2", name="Beacon", team="ally", is_self=False, cell=302,
                             hp=420, hp_max=420, pa=0, pm=0, characteristics={})
    fight = SimpleNamespace(fighters=[own, beacon], blocked_cells=[], los_blocked_cells=[])
    raw = {"fighters": [{"id": 1}, {"id": -2, "summoner_id": 1, "shield_points": 0}]}
    session = FightSession([], "ranged")
    session.start_turn()
    session.last_cast_turn["spell:32480"] = session.turn
    spells = [{"spell_id": 32480, "available": True, "min_cast_interval": 2},
              {"spell_id": 2, "available": False}]
    player, summon = policy_snapshot(fight, raw, session, 9, 8, 4, range(560), 0, [],
                                     live_spells=spells)["fighters"]
    assert player["spells"] == [32480] and player["cooldowns"] == {"32480": 2}
    assert (summon["hp"], summon["max_hp"], summon["shield"], summon["pa"], summon["pm"]) == (420, 420, 0, 0, 0)
    assert (summon["cell"], summon["team"], summon["buffs"], summon["summoner_id"]) == (302, "ally", [], "1")
