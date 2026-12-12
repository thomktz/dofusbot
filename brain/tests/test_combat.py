import json
import time

import pytest

from dofus_brain.game.grid import Grid
from dofus_brain.game.state import Character, Fighter, FightState, GameState
from dofus_brain.planner import PlanContext, StepResult
from dofus_brain.skills.combat import FightSession, TurnSolver
from dofus_brain.skills.config import load_phases_config
from dofus_brain.skills.fight import FightTurnSkill
from dofus_brain.skills.spellmodel import (SpellModel, Zone, collision_damage, evaluate_cast, push_result,
                                           zone_cells)
from dofus_brain.skills.spells import parse_spell_tooltip
from dofus_brain.skills.threat import MonsterBook, ThreatMap, observed_enemy_turn_damage

G = Grid()


def C(u, v):
    c = G.from_uv(u, v)
    assert c is not None, (u, v)
    return c


def UV(cell):
    return G.uv(cell)


def spell(name="Arrow", key="1", pa=3, lo=1, hi=6, dmg=(10, 10), element="air", zone=None, line=False, los=True,
          boost=False, effects=None, per_turn=3, per_target=3, cooldown=0):
    eff = effects if effects is not None else [{"kind": "damage", "element": element, "min": dmg[0], "max": dmg[1]}]
    d = {"name": name, "key": key, "pa": pa, "targeting": {"min_range": lo, "max_range": hi, "line": line, "los": los,
                                                           "boostable": boost},
         "effects": eff, "per_turn": per_turn, "per_target": per_target, "cooldown": cooldown}
    if zone:
        d["zone"] = {"shape": zone[0], "size": zone[1]}
    return SpellModel.from_json(d)


def me_at(cell, pa=6, pm=3):
    return Fighter("self", "Chern-Simons", "ally", True, cell, 100, 100, pa, pm)


def enemy(i, cell, hp=40, name="Bouftou Nuageux"):
    return Fighter(f"e{i}", name, "enemy", False, cell, hp, hp)


def test_enemy_threat_combines_walk_and_spell_range_with_ap_and_los():
    caster = me_at(C(10, 0))
    foe = enemy(1, C(5, 0))
    foe.pm, foe.pa = 2, 6
    foe.characteristics = {"monster_id": 123, "monster_grade": 2}
    caster.characteristics = {"air_resistance": 25}
    bow = spell(pa=3, hi=3, dmg=(20, 20), line=True)
    book = MonsterBook(attack_models=lambda ident, grade: (bow,) if (ident, grade) == (123, 2) else ())
    targets = [C(10, 0), C(11, 0), C(9, 2)]
    threat = ThreatMap.build(G, [foe], set(), {foe.cell}, book, targets, player=caster)
    assert threat[C(10, 0)] == 30  # 2 MP + 3 range, two casts for 15 each
    assert threat[C(11, 0)] == threat[C(9, 2)] == 0
    covered = ThreatMap.build(G, [foe], set(), {foe.cell}, book, targets,
                              los_blocked=[C(8, 0)], player=caster)
    assert covered[C(10, 0)] == 0


def test_self_centered_board_wide_attack_threatens_distant_cells():
    caster = me_at(C(10, 0))
    foe = enemy(1, C(5, 0))
    foe.pm, foe.pa = 0, 6
    foe.characteristics = {"monster_id": 123}
    gust = spell(pa=3, lo=0, hi=0, dmg=(20, 20), zone=("circle", 63))
    book = MonsterBook(attack_models=lambda *_: (gust,))
    targets = [caster.cell, C(17, 0)]

    threat = ThreatMap.build(G, [foe], set(), {foe.cell}, book, targets, player=caster)

    assert threat.danger == {cell: 40 for cell in targets}
    assert len(zone_cells(G, foe.cell, foe.cell, gust.zone)) == G.n_cells


def test_short_range_area_threat_checks_shape_after_finding_cast_center():
    caster = me_at(C(7, 0))
    foe = enemy(1, C(5, 0))
    foe.pm, foe.pa = 0, 3
    foe.characteristics = {"monster_id": 123}
    splash = spell(pa=3, lo=0, hi=0, dmg=(20, 20), zone=("cross", 2))
    book = MonsterBook(attack_models=lambda *_: (splash,))

    threat = ThreatMap.build(G, [foe], set(), {foe.cell}, book, [caster.cell, C(6, 1)], player=caster)

    assert threat.danger == {caster.cell: 20}


def test_kiting_takes_cover_from_an_enemy_aoe_after_shooting():
    caster = me_at(C(10, 0), 3, 2)
    foe = enemy(1, C(7, 0), 100)
    foe.pm, foe.pa = 0, 3
    foe.characteristics = {"monster_id": 42}
    splash = spell(pa=3, lo=1, hi=2, dmg=(30, 30), line=True, zone=("cross", 1))
    book = MonsterBook(attack_models=lambda *_: (splash,))
    fight = FightState(phase="my_turn", fighters=[caster, foe])
    threat = ThreatMap.build(G, [foe], set(), {foe.cell}, book, [caster.cell], player=caster)
    assert threat[caster.cell] == 30  # center is one cell short of our fighter
    plan = TurnSolver(G, [spell()], "ranged", book=book, shot_first=True).plan(fight, 3, 2)
    assert plan.casts and plan.move_to is None
    assert plan.move_after is not None and plan.danger == 0


def test_quest_focus_can_move_into_range_instead_of_shooting_a_summon():
    caster = me_at(C(10, 0), 3, 2)
    target = enemy(1, C(5, 0), 100, "Quest opponent")
    summon = enemy(2, C(10, 2), 100, "Summon")
    fight = FightState(phase="my_turn", fighters=[caster, target, summon])
    solver = TurnSolver(G, [spell(hi=3, los=False)], shot_first=True, weights={"focus": 5.0})
    assert solver.plan(fight, 3, 2).casts[0].target_id == summon.id
    plan = solver.plan(fight, 3, 2, focus=target.name)
    assert plan.move_to is not None and plan.casts[0].target_id == target.id


def test_live_solver_compares_a_current_aoe_with_a_better_shot_after_walking():
    caster = me_at(200, 8, 1)
    enemies = [enemy(index, cell, 60) for index, cell in enumerate((315, 342, 343, 344), 1)]
    blast = spell(pa=4, lo=4, hi=6, dmg=(100, 100), los=True, zone=("circle", 3))
    fight = FightState(phase="my_turn", fighters=[caster, *enemies],
                       targetable_cells=[272, 300])
    session = FightSession([blast], "ranged")
    session.start_turn()
    current = session.plan(G, fight, 8, 0)
    better = session.plan(G, fight, 8, 1)
    assert current.move_to is None and current.casts[0].target_cell == 272
    assert better.move_to == 214 and better.casts[0].target_cell == 300
    assert len(better.casts[0].value.damage) == 4


def test_planning_budget_cuts_off_displacement_search_with_a_usable_plan(monkeypatch):
    from time import monotonic
    from types import SimpleNamespace
    from dofus_brain.skills import combat

    start = monotonic()
    elapsed = 0.0
    monkeypatch.setattr(combat, "time", SimpleNamespace(monotonic=lambda: start + elapsed))
    arrow = spell(pa=2, dmg=(20, 20), effects=[
        {"kind": "damage", "element": "air", "min": 20, "max": 20},
        {"kind": "push", "value": 1},
    ])
    caster = me_at(C(5, 0), 6, 0)
    fight = FightState(phase="my_turn", fighters=[caster, enemy(1, C(7, 0)), enemy(2, C(5, 2))])
    solver = TurnSolver(G, [arrow], planning_budget=0.60)
    simulate = solver._simulate_displacement_sequence

    def measured_simulation(*args, **kwargs):
        nonlocal elapsed
        elapsed += 0.24
        return simulate(*args, **kwargs)

    monkeypatch.setattr(solver, "_simulate_displacement_sequence", measured_simulation)
    plan = solver.plan(fight, 6, 0)
    assert 0 < elapsed <= 0.60
    assert plan.casts and plan.casts[0].target_id in {"e1", "e2"}


def test_threat_timeout_uses_legal_actions_and_respects_cast_caps(monkeypatch):
    def time_out(*_args, **_kwargs):
        raise TimeoutError

    monkeypatch.setattr(ThreatMap, "build", time_out)
    caster = me_at(C(5, 0), 6, 1)
    nearest, other = enemy(1, C(7, 0), hp=8), enemy(2, C(5, 3))
    fight = FightState(phase="my_turn", fighters=[caster, nearest, other])
    arrow = spell(per_target=1)
    solver = TurnSolver(G, [arrow], options_per_spell=1)

    plan = solver.plan(fight, 6, 1, per_target_used={(arrow.tracking_key, nearest.id): 1})
    assert plan.casts[0].target_id == other.id
    assert "timeout" in plan.why

    plan = solver.plan(fight, 6, 1, refused={(arrow.name, other.cell)},
                       per_target_used={(arrow.tracking_key, nearest.id): 1})
    assert not plan.casts
    assert plan.move_to in G.reachable(caster.cell, 1, set(), {nearest.cell, other.cell})
    assert plan.move_to != caster.cell

    plan = solver.plan(fight, 0, 0)
    assert not plan.casts and plan.move_to is None


def test_loot_statue_keeps_the_starting_cell_when_a_bigger_aoe_would_break_it():
    caster = me_at(200, 8, 1)
    enemies = [enemy(index, cell, 60) for index, cell in enumerate((315, 342, 343, 344), 1)]
    blast = spell(pa=4, lo=4, hi=6, dmg=(100, 100), los=True, zone=("circle", 3))
    fight = FightState(phase="my_turn", fighters=[caster, *enemies],
                       targetable_cells=[272, 300])
    session = FightSession([blast], "ranged")
    session.start_turn()
    session.challenge_reward = "drop"
    session.challenge_turn_start = caster.cell
    session.challenges = [{"name": "Statue", "state": 2, "drop_bonus": 110}]
    plan = session.plan(G, fight, 8, 1)
    assert plan.move_to is None and plan.move_after is None
    assert plan.casts and plan.casts[0].target_cell == 272


def test_reactive_summons_have_a_swap_landing_and_lethal_movement_range():
    from dofus_brain.skills.spellmodel import CastValue

    caster = me_at(C(10, 0), 3, 2)
    summon = enemy(1, C(8, 0), 100, "Summon")
    summon.pm = 1
    summon.characteristics = {"swap_on_damage": True, "lethal_melee": True}
    other = enemy(2, C(8, 1), 100, "Summon")
    other.characteristics = {"swap_on_damage": True}
    board = [caster, summon, other]
    value = CastValue(damage={summon.id: 10})
    assert TurnSolver._apply_hit_exchange(value, caster, board)
    assert (value.caster_to, value.pushed_to) == (summon.cell, {summon.id: caster.cell})
    assert not TurnSolver._apply_hit_exchange(CastValue(damage={summon.id: 10, other.id: 10}), caster, board)
    threat = ThreatMap.build(G, [summon], set(), {summon.cell}, cells=[caster.cell, C(11, 0)], player=caster)
    assert threat[caster.cell] > caster.hp and threat[C(11, 0)] == 0


def test_solver_attacks_live_enemy_when_damage_exceeds_estimated_hp():
    from dofus_brain.network_scan import _fight_snapshot

    snapshot = _fight_snapshot([
        {"kind": "fighter_show", "actor_id": -1,
         "fighter": {"id": -1, "cell": 270, "team": 1, "hp": 36}},
        {"kind": "hp_loss", "target_id": -1, "hp_loss": 25},
        {"kind": "hp_loss", "target_id": -1, "hp_loss": 21},
    ], [], [], 123)
    target = snapshot["fighters"][0]
    state = FightState(phase="my_turn", fighters=[
        me_at(285), Fighter(str(target["id"]), "Tigrimas", "enemy", False,
                            target["cell"], target["hp"]),
    ])
    plan = TurnSolver(G, [spell()], "ranged").plan(state, pa=6, pm=0)
    assert plan.casts and plan.casts[0].target_id == "-1"


def test_unknown_adjacent_fighter_blocks_walking_but_is_not_an_attack_target():
    assert 329 in G.neighbours(315)
    unknown = Fighter("summon", "unknown", "unknown", False, 329, None, None)
    state = FightState(phase="my_turn", fighters=[me_at(315), enemy(1, 302), unknown])
    plan = TurnSolver(G, [spell()], "ranged").plan(state, pa=6, pm=4)
    assert plan.move_to is None and plan.move_after is None
    assert all(cast.target_id != "summon" for cast in plan.casts)


# ------------------------------------------------------------------ zones (one fixture per area type)
def test_zone_single_and_circle():
    t = C(10, 0)
    assert zone_cells(G, C(5, 0), t, Zone("single", 0)) == [t]
    circle = zone_cells(G, C(5, 0), t, Zone("circle", 1))
    assert sorted(circle) == sorted([t, C(11, 0), C(9, 0), C(10, 1), C(10, -1)])
    assert len(zone_cells(G, C(5, 0), t, Zone("circle", 2))) == 13


def test_explosive_arrow_game_data_models_radius_three_and_hits_multiple_targets():
    from dofus_brain.skills.fight import live_spell_models

    # Flèche Explosive rank 1, from the installed spell data (ID 32445).
    details = {"bar": 1, "slot": 1, "kind": "spell", "spell_id": 32445,
               "name": "Flèche Explosive", "ap_cost": 4, "min_range": 4, "range": 5,
               "requires_los": True, "range_modifiable": True,
               "effects": [{"action_id": 99, "min": 18, "max": 20, "target_mask": "a,A",
                            "triggers": "I", "zone": {"shape": 67, "param1": 3, "param2": 0}}]}
    model = live_spell_models([], [{"spell_id": 32445, "name": "Flèche Explosive", "available": True}],
                              [details], ["&", "é"])[0]
    assert (model.zone.shape, model.zone.size) == ("circle", 3)
    caster = me_at(C(4, 0), pa=4, pm=0)
    foes = [enemy(1, C(8, 0), 100), enemy(2, C(9, 2), 100), enemy(3, C(8, -3), 100)]
    state = FightState(phase="my_turn", fighters=[caster, *foes])
    plan = TurnSolver(G, [model], "ranged", shot_first=True).plan(state, 4, 0)
    assert plan.casts
    assert set(plan.casts[0].value.damage) == {foe.id for foe in foes}
    assert len(zone_cells(G, caster.cell, C(8, 0), model.zone)) == 25


def test_range_characteristic_applies_only_to_modifiable_spells():
    from dofus_brain.skills.spellmodel import can_target
    caster, target = C(5, 0), C(10, 0)
    flexible = spell(hi=6, boost=True)
    fixed = spell(hi=6, boost=False)
    assert not can_target(G, flexible, caster, target, set(), set(), stat_range=-2)
    assert can_target(G, fixed, caster, target, set(), set(), stat_range=-2)
    caster_fighter = me_at(caster); caster_fighter.characteristics = {"range": -2}
    fight = FightState(phase="my_turn", fighters=[caster_fighter, enemy(1, target)])
    plan = TurnSolver(G, [flexible], shot_first=True).plan(fight, 3, 0)
    assert not plan.casts
    caster_fighter.characteristics["range"] = 0
    assert TurnSolver(G, [flexible], shot_first=True).plan(fight, 3, 0).casts


def test_aoe_search_never_targets_cells_outside_known_fight_terrain():
    caster, mob = me_at(C(5, 0)), enemy(1, C(8, 0))
    aoe = spell(zone=("circle", 1))
    fight = FightState(phase="my_turn", fighters=[caster, mob], targetable_cells=[mob.cell])
    solver = TurnSolver(G, [aoe])
    options = solver._options(caster, caster.cell, fight, set(), {mob.cell}, 0, set(), [aoe])
    assert options and {option.target_cell for option in options} == {mob.cell}
    fight.targetable_cells = []
    assert not solver._options(caster, caster.cell, fight, set(), {mob.cell}, 0, set(), [aoe])


def test_aoe_search_does_not_rank_a_friendly_beacon_as_the_primary_target():
    caster, mob = me_at(C(5, 0)), enemy(1, C(8, 0))
    beacon = Fighter("beacon", "Balise de Survie", "ally", False, C(7, 0), 400, 465)
    aoe = spell(zone=("circle", 1), los=False)
    fight = FightState(phase="my_turn", fighters=[caster, mob, beacon],
                       targetable_cells=[mob.cell, beacon.cell])
    solver = TurnSolver(G, [aoe])
    options = solver._options(caster, caster.cell, fight, set(), {mob.cell, beacon.cell}, 0, set(), [aoe])
    assert {option.target_cell for option in options} == {mob.cell}


def test_zone_cross_line_cone_follow_cast_direction():
    caster, t = C(5, 0), C(10, 0)
    cross = zone_cells(G, caster, t, Zone("cross", 2))
    assert len(cross) == 9 and C(12, 0) in cross and C(10, -2) in cross and C(11, 1) not in cross
    line = zone_cells(G, caster, t, Zone("line", 2))
    assert line == [t, C(11, 0), C(12, 0)]                      # continues away from the caster
    cone = zone_cells(G, caster, t, Zone("cone", 2))
    assert t in cone and C(11, 1) in cone and C(12, -2) in cone and C(9, 0) not in cone
    assert len(cone) == 1 + 3 + 5


# ------------------------------------------------------------------ effects
def test_damage_after_resistances_and_unknown_flag():
    sp = spell(dmg=(8, 12))
    caster, e = me_at(C(5, 0)), enemy(1, C(9, 0))
    book = MonsterBook({"monsters": {"Bouftou Nuageux": {"resistances": {"air": 50}}}})
    v = evaluate_cast(G, sp, caster, e.cell, [caster, e], set(), book.resist)
    assert v.damage == {"e1": 5.0} and not v.unknown_resist
    v2 = evaluate_cast(G, sp, caster, e.cell, [caster, e], set(), MonsterBook().resist)
    assert v2.damage == {"e1": 10.0} and v2.unknown_resist         # unknown -> 0 %, flagged


def test_damage_uses_each_fighters_stats_and_resistance_in_solver():
    caster = me_at(C(5, 0))
    caster.characteristics = {"agility": 100, "power": 20, "damage": 3, "air_damage": 2}
    target = enemy(1, C(8, 0), hp=200)
    target.characteristics = {"air_resistance": 25}
    arrow = spell(dmg=(10, 10), element="air")
    result = evaluate_cast(G, arrow, caster, target.cell, [caster, target], set(), MonsterBook().resist)
    # (10 * (100 + 100 agility + 20 power)/100 + 3 + 2) * 0.75
    assert result.damage["e1"] == pytest.approx(20.25)
    fight = FightState(phase="my_turn", fighters=[caster, target])
    plan = TurnSolver(G, [arrow], shot_first=True).plan(fight, 3, 0)
    assert plan.casts and plan.casts[0].damage == pytest.approx(20.25)


def test_resistances_are_per_fighter_even_with_the_same_name():
    first = enemy(1, C(8, 0)); first.characteristics = {"air_resistance": 50}
    second = enemy(2, C(9, 0)); second.characteristics = {"air_resistance": -20}
    book = MonsterBook()
    assert book.resist(first)["air"] == 50
    assert book.resist(second)["air"] == -20


def test_solver_prefers_element_that_deals_more_after_stats_and_resistance():
    caster = me_at(C(5, 0)); caster.characteristics = {"agility": 200}
    target = enemy(1, C(8, 0), hp=200)
    target.characteristics = {"air_resistance": 10, "earth_resistance": 0}
    air = spell(name="Air", element="air", dmg=(10, 10))
    earth = spell(name="Earth", element="earth", dmg=(15, 15))
    fight = FightState(phase="my_turn", fighters=[caster, target])
    plan = TurnSolver(G, [earth, air], shot_first=True).plan(fight, 3, 0)
    assert plan.casts[0].spell.name == "Air"
    assert plan.casts[0].damage == pytest.approx(27)


def test_push_collision_and_friendly_fire():
    push = spell(effects=[{"kind": "damage", "element": "air", "min": 4, "max": 4}, {"kind": "push", "value": 3}])
    caster, e = me_at(C(5, 0)), enemy(1, C(8, 0))
    final, rem = push_result(G, caster.cell, e.cell, 3, {C(10, 0)})
    assert final == C(9, 0) and rem == 2
    v = evaluate_cast(G, push, caster, e.cell, [caster, e], {C(10, 0)}, level=10)
    assert v.pushed_to["e1"] == C(9, 0)
    assert v.damage["e1"] == pytest.approx(4 + collision_damage(2, 10))
    boom = spell(zone=("circle", 1), dmg=(10, 10))
    ally = Fighter("a", "Ally", "ally", False, C(9, 1), 50, 50)
    v2 = evaluate_cast(G, boom, caster, C(9, 0), [caster, e, ally], set())
    assert v2.friendly == 10 and "e1" in v2.damage


def test_ap_mp_removal_recorded():
    sp = spell(effects=[{"kind": "mp_remove", "value": 2}, {"kind": "ap_remove", "value": 1}])
    caster, e = me_at(C(5, 0)), enemy(1, C(8, 0))
    v = evaluate_cast(G, sp, caster, e.cell, [caster, e], set())
    assert v.mp_removed == {"e1": 2} and v.ap_removed == {"e1": 1} and not v.damage


# ------------------------------------------------------------------ threat map + monster book
def test_threat_map_melee_reach_and_los():
    e = enemy(1, C(10, 0))
    book = MonsterBook({"monsters": {"Bouftou Nuageux": {"mp": 2, "attack": {"min_range": 1, "max_range": 1,
                                                                            "damage": 9, "los": True}}}})
    t = ThreatMap.build(G, [e], set(), {e.cell}, book)
    assert t[C(13, 0)] == 9          # 2 MP + 1 range
    assert t[C(14, 0)] == 0
    assert t.without(C(13, 0), {"e1"}) == 0


def test_monster_book_roundtrip(tmp_path):
    p = tmp_path / "monsters.json"
    b = MonsterBook.load(p)
    b.saw("Bouftou Nuageux (6)")
    b.set_resistances("Bouftou Nuageux", {"air": 10, "fire": -5})
    b.save()
    b2 = MonsterBook.load(p)
    r = b2.resist(enemy(1, 0, name="Bouftou Nuageux (4)"))
    assert r["air"] == 10 and r["fire"] == -5 and r["earth"] is None
    assert b2.get("bouftou nuageux")["seen"] == 1


def test_repo_monster_cache_has_incarnam_bouftous_unknown():
    from dofus_brain.paths import data_dir

    b = MonsterBook.load(data_dir() / "monsters.json")
    for n in ("Bouftou Nuageux", "Bouftou Orageux", "Bouftou Pâlichon"):
        m = b.get(n)
        assert m is not None and all(v is None for v in m["resistances"].values())


# ------------------------------------------------------------------ tooltip: zones and effects
def test_tooltip_zone_effects_and_review():
    s = parse_spell_tooltip(["Flèche Explosive", "4 PA", "Portée : 1 - 8", "Dommages Feu : 20 à 24",
                             "Zone : cercle de rayon 1", "Retrait de 1 PM", "Effet bizarre inconnu", "Repousse de 2 cases"])
    assert s["zone"] == {"shape": "circle", "size": 1}
    assert {"kind": "damage", "element": "fire", "min": 20, "max": 24} in s["effects"]
    assert {"kind": "mp_remove", "value": 1} in s["effects"] and {"kind": "push", "value": 2} in s["effects"]
    assert s["review"] == ["effet bizarre inconnu"]
    m = SpellModel.from_json({"key": "1", **s})
    assert m.zone.shape == "circle" and len(m.effects) == 3
    en = parse_spell_tooltip(["Long Shot", "2 AP", "+3 range (2 turns)", "Zone: cross of 2"])
    assert {"kind": "range_buff", "value": 3, "turns": 2} in en["effects"] and en["zone"] == {"shape": "cross", "size": 2}


# ------------------------------------------------------------------ solver: Incarnam Bouftou scenario
def bouftou_fight(me_cell, pa=6, pm=3):
    """Level 13 group from the 9 Nov scan: Bouftou Nuageux (6), Bouftou Nuageux (4), Bouftou Orageux (3)."""
    fighters = [me_at(me_cell, pa, pm), enemy(1, C(14, 0), 30, "Bouftou Nuageux"),
                enemy(2, C(14, 2), 22, "Bouftou Nuageux"), enemy(3, C(15, -2), 12, "Bouftou Orageux")]
    return FightState(phase="my_turn", turn=1, fighters=fighters, blocked_cells=[C(12, 1)])


BOW = spell("Fleche", '"', pa=3, lo=1, hi=6, dmg=(10, 14))


def test_solver_kills_weakest_and_ends_out_of_melee():
    fs = bouftou_fight(C(8, 0))
    book = MonsterBook({"monsters": {"Bouftou Orageux": {"mp": 3}, "Bouftou Nuageux": {"mp": 3}}})
    t0 = time.perf_counter()
    plan = TurnSolver(G, [BOW], "ranged", book).plan(fs, 6, 3)
    assert (time.perf_counter() - t0) < 2.0
    assert [c.target_id for c in plan.casts].count("e3") >= 1        # Orageux (12 HP) dies
    end = plan.end_cell
    threat = ThreatMap.build(G, [f for f in fs.fighters if f.team == "enemy" and f.id != "e3"],
                             set(fs.blocked_cells), {f.cell for f in fs.fighters if not f.is_self}, book)
    assert threat[end] == plan.danger


def test_live_session_takes_a_current_shot_before_spending_pm():
    """The live runner re-plans after every confirmed action.

    Therefore a valid shot visible *now* is preferred to a speculative walk
    towards a better target, while the offline/global solver remains free to
    compare whole-turn positions.
    """
    fs = bouftou_fight(C(8, 0), pa=6, pm=3)
    session = FightSession([BOW], "ranged")
    session.start_turn()
    plan = session.plan(G, fs, 6, 3)
    assert plan.move_to is None
    assert plan.casts and plan.casts[0].target_id == "e1"
    assert "take current shot" in plan.why


def test_versatile_keeps_distinct_casts_while_safe_and_allows_repeats_under_pressure():
    a = spell(name="Arrow A", key="1", dmg=(10, 10))
    b = spell(name="Arrow B", key="2", dmg=(9, 9))
    fs = FightState(phase="my_turn", fighters=[me_at(C(5, 0)), enemy(1, C(8, 0), 100)])
    session = FightSession([a, b], "ranged")
    session.start_turn()
    session.challenges = [{"id": 42, "name": "Versatile", "state": 2, "xp_bonus": 100}]
    plan = session.plan(G, fs, 6, 0)
    assert {c.spell.name for c in plan.casts} == {"Arrow A", "Arrow B"}
    session.record_cast(a, "e1", C(8, 0))
    assert session.plan(G, fs, 3, 0).casts[0].spell.name == "Arrow B"
    session.spells = [a]
    assert not session.plan(G, fs, 3, 0).casts
    fs.me().hp = 10
    assert session.plan(G, fs, 3, 0).casts


def test_econome_tracks_casts_across_turns_and_ignores_failed_challenges():
    a = spell(name="Arrow A", key="1", dmg=(10, 10))
    b = spell(name="Arrow B", key="2", dmg=(9, 9))
    fs = FightState(phase="my_turn", fighters=[me_at(C(5, 0)), enemy(1, C(8, 0), 100)])
    session = FightSession([a, b], "ranged")
    session.start_turn()
    session.record_cast(a, "e1", C(8, 0))
    session.start_turn()
    session.challenges = [{"id": 43, "name": "Économe", "state": 2, "xp_bonus": 100}]
    assert session.plan(G, fs, 3, 0).casts[0].spell.name == "Arrow B"
    session.challenges[0]["success"] = False
    assert session.plan(G, fs, 3, 0).casts[0].spell.name == "Arrow A"


def test_designated_challenge_uses_protocol_target_and_falls_back_when_unknown():
    a = spell(name="Arrow A", key="1", dmg=(10, 10))
    fs = FightState(phase="my_turn", fighters=[me_at(C(5, 0)), enemy(1, C(8, 0), 100), enemy(2, C(8, 1), 100)])
    session = FightSession([a], "ranged")
    session.start_turn()
    session.challenges = [{"id": 44, "name": "Élitiste", "state": 2, "xp_bonus": 100,
                           "targets": [{"actor_id": "e2"}]}]
    assert session.plan(G, fs, 3, 0).casts[0].target_id == "e2"
    # Unknown targets do not invent a restriction.
    session.challenges[0]["targets"] = []
    assert session.plan(G, fs, 3, 0).casts


def test_challenge_history_includes_manual_casts_and_resets_per_turn_and_fight():
    from dofus_brain.skills.combat import observed_spell_history
    a = spell(name="Arrow A", key="1")
    a.spell_id = 123
    b = spell(name="Arrow B", key="2")
    b.spell_id = 456
    events = [
        {"kind": "context_creation", "context": 1},
        {"kind": "turn_marker", "actor_id": 100},
        {"kind": "spell_cast", "source_id": 100, "spell_id": 123},
        {"kind": "turn_marker", "actor_id": -1},
        {"kind": "spell_cast", "source_id": -1, "spell_id": 123},
        {"kind": "turn_marker", "actor_id": 100},
        {"kind": "spell_cast", "source_id": 100, "spell_id": 456},
    ]
    turn, fight = observed_spell_history(events, 100, [a, b])
    assert turn == {"spell:456": 1}
    assert fight == {"spell:123": 1, "spell:456": 1}
    assert observed_spell_history(events + [{"kind": "context_creation", "context": 1}], 100, [a, b]) == ({}, {})


def test_position_challenges_score_distance_and_ignore_fight_ending():
    from dofus_brain.skills.combat import challenge_position_cost
    mob = enemy(1, C(8, 0), 100)
    prudent = [{"name": "Prudent", "state": 2, "xp_bonus": 100}]
    hardi = [{"name": "Hardi", "state": 2, "xp_bonus": 100}]
    assert challenge_position_cost(prudent, C(7, 0), [mob], G) > 0
    assert challenge_position_cost(prudent, C(5, 0), [mob], G) == 0
    assert challenge_position_cost(hardi, C(5, 0), [mob], G) > 0
    assert challenge_position_cost(hardi, C(5, 0), [], G) == 0


def test_tueur_en_vue_prefers_closest_live_enemy():
    a = spell(name="Arrow A", key="1", dmg=(10, 10))
    fs = FightState(phase="my_turn", fighters=[me_at(C(5, 0)), enemy(1, C(7, 0), 100), enemy(2, C(8, 0), 100)])
    session = FightSession([a], "ranged")
    session.start_turn()
    session.challenges = [{"id": 45, "name": "Tueur en vue", "state": 2, "xp_bonus": 100}]
    assert session.plan(G, fs, 3, 0).casts[0].target_id == "e1"


def test_visibility_and_wall_challenges_use_live_terrain():
    from dofus_brain.skills.combat import challenge_position_cost
    mob = enemy(1, C(8, 0), 100)
    sight = [{"name": "En ligne de mire", "state": 2, "xp_bonus": 100}]
    assert challenge_position_cost(sight, C(5, 0), [mob], G, los_blocked=set()) == 0
    assert challenge_position_cost(sight, C(5, 0), [mob], G, los_blocked={C(6, 0)}) > 0
    wall = [{"name": "Raser les murs", "state": 2, "xp_bonus": 100}]
    assert challenge_position_cost(wall, C(5, 0), [mob], G, blocked=set()) > 0
    assert challenge_position_cost(wall, C(5, 0), [mob], G, blocked={C(5, 1)}) == 0


def test_statue_uses_observed_turn_start_even_after_manual_movement():
    from dofus_brain.skills.combat import observed_turn_start, challenge_position_cost
    events = [{"kind": "fighter_dispositions", "dispositions": [{"actor_id": 100, "cell": C(5, 0)}]},
              {"kind": "turn_marker", "actor_id": 100},
              {"kind": "movement", "actor_id": 100, "end_cell": C(6, 0)}]
    start = observed_turn_start(events, 100)
    assert start == C(5, 0)
    statue = [{"name": "Statue", "state": 2, "xp_bonus": 100}]
    assert challenge_position_cost(statue, C(6, 0), [enemy(1, C(8, 0))], G, turn_start=start) > 0
    assert challenge_position_cost(statue, C(6, 0), [enemy(1, C(8, 0))], G, turn_start=None) == 0


def test_elementaire_considers_spells_used_on_previous_turns():
    air = spell(name="Air", key="1", dmg=(10, 10), element="air")
    fire = spell(name="Fire", key="2", dmg=(11, 11), element="fire")
    fs = FightState(phase="my_turn", fighters=[me_at(C(5, 0)), enemy(1, C(8, 0), 100)])
    session = FightSession([air, fire], "ranged")
    session.start_turn()
    session.record_cast(air, "e1", C(8, 0))
    session.start_turn()
    session.challenges = [{"id": 46, "name": "Élémentaire", "state": 2, "xp_bonus": 100}]
    assert session.plan(G, fs, 3, 0).casts[0].spell.name == "Air"


def test_observed_challenge_history_reconstructs_walk_focus_and_attacker():
    from dofus_brain.skills.combat import observed_challenge_history
    events = [{"kind": "context_creation", "context": 1},
              {"kind": "hp_loss", "source_id": -2, "target_id": 100, "hp_loss": 10},
              {"kind": "turn_marker", "actor_id": 100},
              {"kind": "movement", "actor_id": 100, "path_cells": [C(5, 0), C(6, 0), C(7, 0)]},
              {"kind": "hp_loss", "source_id": 100, "target_id": -1, "hp_loss": 5}]
    h = observed_challenge_history(events, 100, G)
    assert (h["walked"], h["focus"], h["hurt_by"]) == (2, -1, {-2})
    h = observed_challenge_history(events + [{"kind": "death", "source_id": 100, "dead_id": -1}], 100, G)
    assert h["focus"] is None and h["killed_turn"] == [-1]


def test_challenge_history_records_placement_fighters_at_turn_start():
    from dofus_brain.skills.combat import observed_challenge_history
    events = [{"kind": "context_creation", "context": 1},
              {"kind": "fighter_show", "actor_id": 100, "cell": C(5, 0)},
              {"kind": "fighter_show", "actor_id": -1, "cell": C(7, 0)},
              {"kind": "fighter_show", "actor_id": -2, "cell": C(8, 0)},
              {"kind": "turn_marker", "actor_id": 100},
              {"kind": "movement", "actor_id": 100, "end_cell": C(6, 0)}]
    history = observed_challenge_history(events, 100, G)
    assert history["turn_positions"] == {100: C(5, 0), -1: C(7, 0), -2: C(8, 0)}
    assert history["positions"][100] == C(6, 0)


def test_tueur_a_vue_penalizes_area_attack_on_non_nearest_enemy():
    from dofus_brain.skills.combat import challenge_spell_cost, PlannedCast
    area = spell("Area", pa=4, zone=("circle", 2), dmg=(20, 20))
    caster = Fighter("100", "me", "ally", True, C(5, 0), 100, 100, 6, 0)
    foes = [Fighter("-1", "near", "enemy", False, C(7, 0), 20, 20),
            Fighter("-2", "far", "enemy", False, C(8, 0), 20, 20)]
    fight = FightState(phase="my_turn", fighters=[caster, *foes])
    value = evaluate_cast(G, area, caster, C(7, 0), fight.fighters, set())
    cast = PlannedCast(area, C(7, 0), "-1", value.total_enemy_damage(), value)
    challenge = [{"name": "Tueur à vue", "state": 2, "drop_bonus": 100}]
    history = {"actor_id": 100, "turn_positions": {100: C(5, 0), -1: C(7, 0), -2: C(8, 0)}}
    assert challenge_spell_cost(challenge, [cast], {}, {}, "drop", fight=fight, grid=G,
                                source_cell=caster.cell, history=history) > 0


def test_zombie_and_nomade_score_actual_and_planned_movement():
    from dofus_brain.skills.combat import challenge_position_cost
    mob = enemy(1, C(8, 0))
    zombie = [{"name": "Zombie", "state": 2}]
    nomade = [{"name": "Nomade", "state": 2}]
    assert challenge_position_cost(zombie, C(5, 0), [mob], G, walked=0, planned_walk=1) == 0
    assert challenge_position_cost(zombie, C(5, 0), [mob], G, walked=1, planned_walk=1) > 0
    assert challenge_position_cost(zombie, C(5, 0), [mob], G, walked=None, planned_walk=2) == 0
    assert challenge_position_cost(nomade, C(5, 0), [mob], G, planned_walk=2, available_pm=3) > 0
    assert challenge_position_cost(nomade, C(5, 0), [mob], G, planned_walk=3, available_pm=3) == 0


def test_focus_and_doume_influence_attack_choice_without_blocking_survival():
    a = spell(name="Arrow", key="1", dmg=(20, 20))
    fs = FightState(phase="my_turn", fighters=[me_at(C(5, 0)), enemy(1, C(7, 0), 20), enemy(2, C(5, 3), 100)])
    session = FightSession([a], "ranged")
    session.start_turn()
    session.challenge_history = {"focus": "e2"}
    session.challenges = [{"name": "Focus", "state": 2, "xp_bonus": 200}]
    assert session.plan(G, fs, 3, 0).casts[0].target_id == "e2"
    session.challenge_history = {}
    session.challenges = [{"name": "Doume", "state": 2, "xp_bonus": 200}]
    assert session.plan(G, fs, 3, 0).casts[0].target_id == "e2"


def test_solver_plans_one_step_for_zombie_and_all_available_steps_for_nomade():
    fs = FightState(phase="my_turn", fighters=[me_at(C(5, 0), 0, 3), enemy(1, C(12, 0), 100)])
    session = FightSession([spell()], "ranged")
    session.start_turn()
    session.challenge_history = {"walked": 0}
    session.challenges = [{"name": "Zombie", "state": 2, "xp_bonus": 100}]
    zombie = session.plan(G, fs, 0, 3)
    assert zombie.move_to is not None and G.distance(C(5, 0), zombie.move_to) == 1
    session.challenges = [{"name": "Nomade", "state": 2, "xp_bonus": 100}]
    nomade = session.plan(G, fs, 0, 3)
    assert nomade.move_to is not None and G.distance(C(5, 0), nomade.move_to) == 3


def test_zombie_does_not_spend_four_mp_to_open_a_high_damage_shot():
    caster = me_at(C(5, 0), 4, 4)
    foe = enemy(1, C(12, 0), 120)
    fight = FightState(phase="my_turn", fighters=[caster, foe])
    session = FightSession([spell(pa=4, hi=3, dmg=(100, 100))], "ranged")
    session.start_turn()
    session.challenge_history = {"walked": 0}
    session.challenges = [{"name": "Zombie", "state": 2, "xp_bonus": 85}]
    plan = session.plan(G, fight, 4, 4)
    assert plan.move_to is not None and G.distance(caster.cell, plan.move_to) == 1
    assert not plan.casts


def test_clean_hands_distinguishes_direct_and_collision_kills():
    from dofus_brain.skills.combat import PlannedCast, challenge_spell_cost
    from dofus_brain.skills.spellmodel import CastValue
    a = spell(name="Arrow", key="1")
    fs = FightState(phase="my_turn", fighters=[me_at(C(5, 0)), enemy(1, C(7, 0), 20)])
    ch = [{"name": "Mains propres", "state": 2, "xp_bonus": 100}]
    direct = PlannedCast(a, C(7, 0), "e1", 20, CastValue(damage={"e1": 20}, direct_damage={"e1": 20}))
    push = PlannedCast(a, C(7, 0), "e1", 20, CastValue(damage={"e1": 20}, direct_damage={"e1": 5}, collision_damage={"e1": 15}))
    assert challenge_spell_cost(ch, [direct], {}, {}, fight=fs) > 0
    assert challenge_spell_cost(ch, [push], {}, {}, fight=fs) == 0


@pytest.mark.parametrize("challenge,expected_walk", [("Zombie", 1), ("Nomade", 3)])
def test_required_movement_happens_before_a_fight_ending_attack(challenge, expected_walk):
    # Captures showed the server fails these challenges on the final kill if
    # this turn's movement requirement has not yet been met.
    fs = FightState(phase="my_turn", fighters=[me_at(C(5, 0), 3, 3), enemy(1, C(8, 0), 10)])
    session = FightSession([spell(dmg=(30, 30))], "ranged")
    session.start_turn()
    session.challenge_history = {"walked": 0}
    session.challenges = [{"name": challenge, "state": 2, "xp_bonus": 100}]
    plan = session.plan(G, fs, 3, 3)
    assert plan.move_to is not None and G.distance(C(5, 0), plan.move_to) == expected_walk
    assert plan.casts


def test_observed_current_mp_and_local_spend_are_not_double_counted():
    session = FightSession([spell()], "ranged")
    session.start_turn(pa_current=6, pm_current=1)
    assert session.remaining_points(6, 3, pa_current=6, pm_current=1) == (6, 1)
    session.record_move(1)
    assert session.remaining_points(6, 3, pa_current=6, pm_current=1) == (6, 0)
    assert session.remaining_points(6, 3, pa_current=6, pm_current=0) == (6, 0)


def test_nomade_can_spend_an_mp_restored_mid_turn_after_spending_the_opening_budget():
    from dofus_brain.skills.combat import observed_turn_point_gains

    events = [
        {"kind": "turn_marker", "turn": 8, "actor_id": 42},
        {"kind": "fighter_stats_update", "actor_id": 42, "pm_current": 0},
        {"kind": "fighter_stats_update", "actor_id": 42, "pm_current": 1},
    ]
    session = FightSession([spell()], "ranged")
    session.start_turn(pa_current=9, pm_current=2)
    session.record_move(2)
    gains = observed_turn_point_gains(events, 42, 8)
    assert gains == {"pa": 0, "pm": 1}
    assert session.remaining_points(9, 3, pm_current=1, pm_gained=gains["pm"]) == (9, 1)
    session.record_move(1)
    assert session.remaining_points(9, 3, pm_current=1, pm_gained=gains["pm"]) == (9, 0)
    assert not observed_turn_point_gains([*events, {"kind": "turn_end", "actor_id": 42}], 42, 8)


def test_challenge_value_considers_current_health_and_danger():
    from dofus_brain.skills.combat import _position_penalty
    # The recorded Zombie failure traded a 35-point challenge for avoiding
    # 12 damage at 487 HP; that is different from risking a knockout at 10 HP.
    assert _position_penalty(35, 12, 487, 0) > 12
    assert _position_penalty(35, 12, 10, 0) < 12


def test_live_session_kites_when_equal_threat_cells_are_available():
    me, e = C(10, 0), C(15, 0)
    fs = FightState(phase="my_turn", fighters=[me_at(me, 3, 3), enemy(1, e, 100)])
    session = FightSession([BOW], "ranged")
    session.start_turn()
    plan = session.plan(G, fs, 3, 3)
    assert plan.move_to is None and plan.casts
    assert plan.move_after is not None
    assert G.distance(plan.move_after, e) > G.distance(me, e)


@pytest.mark.parametrize("enemy_pm, expected", [(5, 272), (0, None)])
def test_ranged_turn_finishes_out_of_tackle_and_stays_put_if_already_safe(enemy_pm, expected):
    # Post-cast geometry from the recorded Crâ walk 316 → 330 → 345.
    # 345 is adjacent to the enemy at 358. The other route opens distance.
    walkable = {272, 287, 301, 316, 330, 345, 358}
    summon = enemy(12, 358, 340)
    summon.pm = enemy_pm
    fight = FightState(phase="my_turn", fighters=[me_at(316, 0, 3), summon],
                       targetable_cells=list(walkable))
    plan = FightSession([BOW], "ranged").plan(G, fight, 0, 3, position_only=True)
    assert plan.move_to == expected
    assert not plan.casts


def test_spell_sight_uses_map_los_not_walkability():
    me, wall, target = C(5, 0), C(6, 0), C(8, 0)
    fighter_list = [me_at(me, 3, 0), enemy(1, target, 100)]
    solver = TurnSolver(G, [BOW], "ranged")
    transparent = FightState(phase="my_turn", fighters=fighter_list, blocked_cells=[wall], los_blocked_cells=[])
    opaque = FightState(phase="my_turn", fighters=fighter_list, blocked_cells=[], los_blocked_cells=[wall])
    assert solver.plan(transparent, 3, 0).casts
    assert not solver.plan(opaque, 3, 0).casts


def test_solver_prefers_area_hitting_two():
    fs = FightState(phase="my_turn", fighters=[me_at(C(5, 0)), enemy(1, C(10, 0), 100), enemy(2, C(10, 2), 100)])
    single = spell("Single", "1", pa=4, lo=1, hi=8, dmg=(12, 12))
    area = spell("Burst", "2", pa=4, lo=1, hi=8, dmg=(10, 10), zone=("circle", 1))
    plan = TurnSolver(G, [single, area], "ranged").plan(fs, 4, 0)
    c = plan.casts[0]
    assert c.spell.name == "Burst" and c.target_cell == C(10, 1) and len(c.value.damage) == 2


def test_solver_uses_range_buff_only_when_it_enables_a_cast():
    buff = spell("Tirs", "è", pa=2, lo=0, hi=0, effects=[{"kind": "range_buff", "value": 3, "turns": 1}])
    bow = spell("Fleche", '"', pa=3, lo=1, hi=5, dmg=(10, 10), boost=True)
    far = FightState(phase="my_turn", fighters=[me_at(C(5, 0)), enemy(1, C(12, 0), 100)])
    plan = TurnSolver(G, [buff, bow], "ranged").plan(far, 5, 0)
    assert [c.spell.name for c in plan.casts] == ["Tirs", "Fleche"]
    near = FightState(phase="my_turn", fighters=[me_at(C(5, 0)), enemy(1, C(9, 0), 100)])
    plan2 = TurnSolver(G, [buff, bow], "ranged").plan(near, 5, 0)
    assert [c.spell.name for c in plan2.casts] == ["Fleche"]


def test_self_buff_is_valid_without_enemy_on_caster_cell():
    from dofus_brain.skills.combat import live_cast_target_valid
    buff = spell("Tirs", "è", pa=2, lo=0, hi=0, effects=[{"kind": "range_buff", "value": 3, "turns": 1}])
    bow = spell("Fleche", '"', pa=3, lo=1, hi=5, dmg=(10, 10), boost=True)
    me, opponent = me_at(C(5, 0)), enemy(1, C(12, 0), 100)
    fight = FightState(phase="my_turn", fighters=[me, opponent])
    plan = TurnSolver(G, [buff, bow], "ranged").plan(fight, 5, 0)
    assert plan.casts[0].spell.name == "Tirs"
    assert live_cast_target_valid(G, plan.casts[0], me, fight.fighters)
    plan.casts[0].target_cell = opponent.cell
    assert not live_cast_target_valid(G, plan.casts[0], me, fight.fighters)


@pytest.mark.parametrize("mask, accepted", [("a,A", False), ("A", True)])
def test_direct_damage_mask_blocks_a_cast_on_an_enemy_next_to_an_ally(mask, accepted):
    from dofus_brain.skills.combat import PlannedCast, live_cast_target_valid
    from dofus_brain.skills.fight import _model_live_offensive_spell

    details = {"name": "Cross attack", "ap_cost": 4, "min_range": 5, "range": 8, "effects": [
        {"action_id": 99, "min": 25, "max": 27, "target_mask": mask, "triggers": "I",
         "zone": {"shape": 88, "param1": 1, "param2": 0}},
    ]}
    caster = me_at(299)
    ally = Fighter("cra", "Crâ", "ally", cell=345, hp=1223)
    summon = enemy(12, 358, 340)
    model = _model_live_offensive_spell(details, "1")
    cast = PlannedCast(model, summon.cell, summon.id, 0)
    assert live_cast_target_valid(G, cast, caster, [caster, ally, summon]) is accepted
    ally.cell = 316
    assert live_cast_target_valid(G, cast, caster, [caster, ally, summon])


def test_solver_resistances_change_the_choice():
    fs = FightState(phase="my_turn", fighters=[me_at(C(5, 0)), enemy(1, C(9, 0), 100, "Bouftou Orageux")])
    air = spell("Air", "1", pa=3, dmg=(12, 12), element="air")
    fire = spell("Fire", "2", pa=3, dmg=(10, 10), element="fire")
    book = MonsterBook({"monsters": {"Bouftou Orageux": {"resistances": {"air": 50, "fire": 0}}}})
    plan = TurnSolver(G, [air, fire], "ranged", book).plan(fs, 3, 0)
    assert plan.casts[0].spell.name == "Fire"


def test_solver_mp_removal_and_push_have_value():
    fs = FightState(phase="my_turn", fighters=[me_at(C(5, 0)), enemy(1, C(7, 0), 100)])
    slow = spell("Glacee", '"', pa=3, effects=[{"kind": "mp_remove", "value": 2}])
    plan = TurnSolver(G, [slow], "ranged").plan(fs, 3, 0)
    assert plan.casts and plan.casts[0].spell.name == "Glacee"
    recul = spell("Recul", "é", pa=3, line=True, effects=[{"kind": "push", "value": 4}])
    plan2 = TurnSolver(G, [recul], "ranged").plan(fs, 3, 0)
    assert plan2.casts and plan2.casts[0].value.pushed_to["e1"] == C(11, 0)


def test_session_cooldown_buff_turns_and_per_target():
    buff = spell("Tirs", "è", pa=2, lo=0, hi=0, effects=[{"kind": "range_buff", "value": 3, "turns": 2}], cooldown=3)
    bow = spell("Fleche", '"', pa=3, per_target=1)
    s = FightSession([buff, bow], "ranged")
    s.start_turn()
    s.record_cast(buff, "", 1)
    assert s.range_bonus == 3 and buff not in s.available()
    s.record_cast(bow, "e1", 5)
    assert s.per_target[("Fleche", "e1")] == 1
    s.start_turn()
    assert s.range_bonus == 3 and s.per_target == {}          # buff lasts 2 turns
    s.start_turn()
    assert s.range_bonus == 0 and buff not in s.available()
    s.start_turn()
    assert buff in s.available()                               # cooldown 3


def test_session_reserves_turn_points_between_protocol_replans():
    """A passive scan can retain turn-start PA/PM after our first action."""
    bow = spell("Fleche", '"', pa=3)
    s = FightSession([bow], "ranged")
    s.start_turn()
    s.record_move(3)
    s.record_cast(bow, "e1", C(9, 0))
    assert s.remaining_points(6, 3) == (3, 0)
    s.start_turn()
    assert s.remaining_points(6, 3) == (6, 3)


def test_skill_replans_after_each_action_and_records_casts(tmp_path):
    spells_file = tmp_path / "spells_cra.json"
    spells_file.write_text(json.dumps({"spells": [{"name": "Fleche", "key": '"', "pa": 3,
                                                   "targeting": {"min_range": 1, "max_range": 6},
                                                   "effects": [{"kind": "damage", "element": "air", "min": 10, "max": 14}],
                                                   "per_turn": 2, "per_target": 2}]}))
    sk = FightTurnSkill(load_phases_config(), "cra", config_dir=tmp_path)
    fs = bouftou_fight(C(8, 0), pa=6, pm=0)
    st = GameState(screen="fight", character=Character(pa=6, pm=0, level=10), fight=fs)
    ctx = PlanContext(None, "auto", G, {})
    sel = sk.step(st, ctx)
    assert sel.action["key"] == '"' and sk.session is not None and sk.strategy == {}
    sk.on_result(StepResult(sel, True, "verified"), st)
    cast = sk.step(st, ctx)
    sk.on_result(StepResult(cast, True, "verified"), st)
    assert sk.session.used == {"Fleche": 1} and sk.session.log[0]["spell"] == "Fleche"
    fs2 = bouftou_fight(C(8, 0), pa=3, pm=3)
    fs2.fighters = [f for f in fs2.fighters if f.id != cast.meta.get("target_id")]   # target died
    nxt = sk.step(GameState(screen="fight", character=Character(pa=3, pm=3), fight=fs2), ctx)
    assert nxt.meta["op"] in ("select", "move")                 # re-planned on the new state
    assert sk.last_plan.casts and all(c.target_id != cast.meta.get("target_id") for c in sk.last_plan.casts)


def test_retreat_moves_the_caster_and_sets_end_cell():
    vag = spell("Vagabonde", "(", pa=3, lo=1, hi=6, line=True,
                effects=[{"kind": "retreat", "value": 1}, {"kind": "damage", "element": "earth", "min": 16, "max": 18}])
    caster, e = me_at(C(5, 0), pa=3, pm=0), enemy(1, C(7, 0), 100)
    v = evaluate_cast(G, vag, caster, e.cell, [caster, e], set())
    assert v.caster_to == C(4, 0) and v.damage == {"e1": 17.0}
    plan = TurnSolver(G, [vag], "ranged").plan(FightState(phase="my_turn", fighters=[caster, e]), 3, 0)
    assert plan.casts and plan.end_cell == C(4, 0)
    assert plan.move_after is None  # the spell moves the caster; no click is needed


def test_retreat_preserves_movement_points_for_kiting():
    vag = spell("Vagabonde", "(", pa=3, lo=1, hi=6, line=True,
                effects=[{"kind": "retreat", "value": 1},
                         {"kind": "damage", "element": "earth", "min": 16, "max": 18}])
    caster, foe = me_at(C(5, 0), pa=3, pm=3), enemy(1, C(6, 0), 100)
    plan = TurnSolver(G, [vag], "ranged", shot_first=True).plan(
        FightState(phase="my_turn", fighters=[caster, foe]), 3, 3)
    assert plan.casts and plan.casts[0].value.caster_to == C(4, 0)
    assert plan.move_after is not None
    assert G.distance(plan.move_after, foe.cell) > G.distance(C(4, 0), foe.cell)
    assert plan.end_cell == plan.move_after


def test_observed_damage_updates_threat_per_enemy_and_current_fight():
    events = [{"kind": "hp_loss", "source_id": -1, "target_id": 1, "hp_loss": 900, "turn": 1},
              {"kind": "fight_result"},
              {"kind": "hp_loss", "source_id": -1, "target_id": 1, "hp_loss": 30, "turn": 2},
              {"kind": "hp_loss", "source_id": -1, "target_id": 1, "hp_loss": 20, "turn": 2},
              {"kind": "hp_loss", "source_id": -1, "target_id": 1, "hp_loss": 40, "turn": 4},
              {"kind": "hp_loss", "source_id": -2, "target_id": 8, "hp_loss": 90, "turn": 2}]
    assert observed_enemy_turn_damage(events, 1) == {-1: 50}
    foe = enemy(1, C(6, 0))
    foe.characteristics["observed_turn_damage"] = 50
    threat = ThreatMap.build(G, [foe], set(), {foe.cell}, cells=[C(5, 0)])
    assert threat[C(5, 0)] == 50


def test_prudent_compares_push_outcome_with_higher_raw_damage():
    water = spell(name='Water', key='1', pa=3, dmg=(45, 45))
    push = spell(name='Push', key='2', pa=3, line=True,
                 effects=[{'kind': 'damage', 'element': 'air', 'min': 25, 'max': 25},
                          {'kind': 'push', 'value': 3}])
    fs = FightState(phase='my_turn', fighters=[me_at(C(5, 0), 6, 0), enemy(1, C(6, 0), 145)])
    plan = TurnSolver(G, [water, push], shot_first=True).plan(
        fs, 6, 0, challenges=[{'name': 'Prudent', 'state': 2, 'xp_bonus': 105}])
    assert any(c.spell.name == 'Push' for c in plan.casts)
    # Replanning after the first spell must still choose the escape.
    followup = TurnSolver(G, [water, push], shot_first=True).plan(
        fs, 3, 0, challenges=[{'name': 'Prudent', 'state': 2, 'xp_bonus': 105}])
    assert followup.casts and followup.casts[0].spell.name == 'Push'


def test_sequence_retargets_enemy_after_each_push_and_recalculates_value():
    push = spell(name='Push', pa=3, hi=8, line=True,
                 effects=[{'kind': 'damage', 'element': 'air', 'min': 10, 'max': 10},
                          {'kind': 'push', 'value': 2}])
    arrow = spell(name='Arrow', pa=3, hi=8, dmg=(20, 20))
    fs = FightState(phase='my_turn', fighters=[me_at(C(5, 0), 6, 0), enemy(1, C(6, 0), 145)])
    solver = TurnSolver(G, [push, arrow])
    opts = solver._options(fs.me(), C(5, 0), fs, set(), {C(6, 0)}, 0, set(), [push, arrow])
    first = next(x for x in opts if x.spell.name == 'Push')
    second = next(x for x in opts if x.spell.name == 'Arrow')
    seq = solver._simulate_displacement_sequence([first, second], fs, C(5, 0), set(), 0, 0, set())
    assert seq is not None and [x.target_cell for x in seq] == [C(6, 0), C(8, 0)]
    assert seq[1].value.damage['e1'] > 0
    short = spell(name='Short', pa=3, hi=2, dmg=(20, 20))
    short_option = solver._options(fs.me(), C(5, 0), fs, set(), {C(6, 0)}, 0, set(), [short])[0]
    assert solver._simulate_displacement_sequence([first, short_option], fs, C(5, 0), set(), 0, 0, set()) is None


def test_sequence_recalculates_pushes_against_new_obstacles():
    push = spell(name='Push', pa=3, hi=8, line=True,
                 effects=[{'kind': 'damage', 'element': 'air', 'min': 10, 'max': 10}, {'kind': 'push', 'value': 2}])
    fs = FightState(phase='my_turn', fighters=[me_at(C(5, 0), 6, 0), enemy(1, C(6, 0), 145), enemy(2, C(10, 0), 145)])
    solver = TurnSolver(G, [push])
    opts = solver._options(fs.me(), C(5, 0), fs, set(), {C(6, 0), C(10, 0)}, 0, set(), [push])
    first = next(x for x in opts if x.target_id == 'e1')
    seq = solver._simulate_displacement_sequence([first, first], fs, C(5, 0), set(), 0, 0, set())
    assert seq is not None
    assert seq[1].target_cell == C(8, 0)
    assert seq[1].value.pushed_to['e1'] == C(9, 0)
    assert seq[1].value.collision_damage['e1'] > 0


def test_planner_can_use_spell_made_legal_by_first_push():
    push = spell(name='Push', key='1', pa=3, hi=6, line=True,
                 effects=[{'kind': 'damage', 'element': 'air', 'min': 5, 'max': 5},
                          {'kind': 'push', 'value': 2}])
    arrow = spell(name='Long range', key='2', pa=3, lo=3, hi=6, dmg=(60, 60))
    fs = FightState(phase='my_turn', fighters=[me_at(C(5, 0), 6, 0), enemy(1, C(6, 0), 145)])
    plan = TurnSolver(G, [push, arrow], shot_first=True).plan(fs, 6, 0)
    assert [c.spell.name for c in plan.casts] == ['Push', 'Long range']
    assert [c.target_cell for c in plan.casts] == [C(6, 0), C(8, 0)]


def test_survival_beacon_uses_an_empty_cell_when_wounded_but_does_not_replace_a_kill():
    from dofus_brain.skills.combat import live_cast_target_valid
    from dofus_brain.skills.config import PHASES_DEFAULTS, native_spell_keys, spell_key_action
    from dofus_brain.skills.fight import live_spell_models

    live = {"spell_id": 32474, "name": "Balise de Survie", "ap_cost": 2, "min_range": 1,
            "range": 2, "requires_los": True, "min_cast_interval": 3,
            "effects": [{"action_id": 181, "min": 8348}, {"action_id": 141, "delay": 2}]}
    bar = [{"bar": 1, "slot": 0, "kind": "spell", "spell_id": 32474}]
    beacon, = live_spell_models([], [live], bar, ["&"])
    assert beacon.survival_beacon and beacon.targeting.free_cell
    assert (beacon.pa, beacon.cooldown, beacon.effects[0].turns) == (2, 3, 2)
    assert not live_spell_models([], [live], [dict(bar[0], slot=16)], ["&"])
    repeated_beacon = [dict(bar[0], slot=10), dict(bar[0], slot=16)]
    keys = native_spell_keys(PHASES_DEFAULTS)
    primary, = live_spell_models([], [live], repeated_beacon, keys)
    secondary, = live_spell_models([], [live], repeated_beacon[1:], keys)
    assert primary.key == "ansi-minus"
    assert spell_key_action(secondary.key, "select beacon") == {
        "kind": "key", "key": "5", "modifiers": ["ctrl"], "reason": "select beacon",
    }

    me = Fighter("me", "Cra", "ally", True, C(10, 4), 50, 100)
    enemy = Fighter("foe", "Scarecrow", "enemy", False, C(12, 4), 100, 100)
    landing = C(9, 4)
    state = FightState(fighters=[me, enemy], targetable_cells=[landing, me.cell, enemy.cell])
    solver = TurnSolver(G, [beacon, spell(pa=2)])
    cast, = solver.plan(state, 2, 0).casts
    assert cast.spell is beacon and cast.target_cell == landing
    assert live_cast_target_valid(G, cast, me, state.fighters)
    state.fighters.append(Fighter("beacon", "Balise de Survie", "ally", cell=landing,
                                  characteristics={"monster_id": 8348}))
    assert not live_cast_target_valid(G, cast, me, state.fighters)
    assert not any(c.spell.survival_beacon for c in solver.plan(state, 2, 0).casts)
    state.fighters.pop()
    enemy.hp = 5
    assert not any(c.spell.survival_beacon for c in solver.plan(state, 2, 0).casts)


def test_tirs_eloignes_range_adjustments_expire_at_next_turn_even_with_legacy_duration():
    from dataclasses import replace
    from dofus_brain.skills.spellmodel import Effect

    tirs = replace(spell(), spell_id=32465, effects=[Effect("range_buff", value=4, turns=2),
                                                     Effect("min_range_buff", value=3, turns=2)])
    session = FightSession([tirs], "ranged")
    session.start_turn()
    session.record_cast(tirs)
    assert (session.min_range_bonus, session.range_bonus) == (3, 4)
    session.start_turn()
    assert (session.min_range_bonus, session.range_bonus) == (0, 0)
