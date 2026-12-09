from dofus_brain.game.grid import Grid
from dofus_brain.game.state import Fighter, FightState
from dofus_brain.skills.combat import TurnSolver
from dofus_brain.world.attack_execution import AttackExecutor
from dofus_brain.world.state import WorldState


def test_full_health_is_required_even_when_unknown():
    state = WorldState.empty()
    assert not AttackExecutor.fight_readiness(state)[0]
    state.character = {"hp": 99, "hp_max": 146}
    assert not AttackExecutor.fight_readiness(state)[0]
    state.character = {"hp": 146, "hp_max": 146}
    assert AttackExecutor.fight_readiness(state)[0]
    state.character = {"hp": 146, "hp_max": 99}
    assert not AttackExecutor.fight_readiness(state)[0]


def test_walk_can_end_adjacent_to_enemy_but_cannot_walk_out_of_tackle():
    grid = Grid()
    origin = grid.from_uv(5, 0)
    adjacent = grid.from_uv(6, 0)
    enemy = grid.from_uv(7, 0)
    assert None not in (origin, adjacent, enemy)
    assert adjacent in grid.reachable(origin, 3, occupied={enemy}, tacklers={enemy})
    assert grid.reachable(adjacent, 3, occupied={enemy}, tacklers={enemy}) == {adjacent: 0}


def test_combat_solver_does_not_plan_kiting_away_from_adjacent_enemy():
    grid = Grid()
    own = grid.from_uv(5, 0)
    enemy = grid.from_uv(6, 0)
    fighter = Fighter("self", "Me", "ally", True, own, 100, 100, 6, 3)
    target = Fighter("enemy", "Mob", "enemy", False, enemy, 100, 100)
    plan = TurnSolver(grid, [], "ranged").plan(FightState(phase="my_turn", fighters=[fighter, target]), 6, 3)
    assert plan.move_to is None and plan.move_after is None
