import asyncio
from types import SimpleNamespace

import pytest

from dofus_brain.server import Hub
from dofus_brain.world.attack_execution import player_obscures_cell
from dofus_brain.world.state import Actor, WorldState
from dofus_brain.world.talk_execution import TalkExecutor


class Transport:
    def __init__(self): self.talks = []
    def talk(self, npc_id, action_id, map_id): self.talks.append((npc_id, action_id, map_id))


def state(map_id=10, dialog=None):
    value = WorldState.empty(); value.map_id = map_id; value.dialog = dialog
    value.actors[-2] = Actor(-2, "npc", cell=100, metadata={"npc_id": 77})
    return value


def test_talk_waits_for_the_matching_npc_dialogue_open():
    executor, transport = TalkExecutor(), Transport()
    executor.talk(state(), -2, transport)  # type: ignore[arg-type]
    assert transport.talks == [(77, 3, 10)]
    assert executor.observe(state()) is None
    assert executor.observe(state(dialog={"npc_id": 77, "message_id": 44})) == {"state": "confirmed", "kind": "talk", "npc_id": 77, "message_id": 44}


def test_talk_cancels_on_wrong_dialogue_or_timeout():
    executor, transport = TalkExecutor(), Transport()
    executor.talk(state(), -2, transport)  # type: ignore[arg-type]
    assert executor.observe(state(dialog={"npc_id": 99})) == {"state": "cancelled", "kind": "talk", "npc_id": 77, "reason": "a different dialogue opened"}
    executor.talk(state(), -2, transport)  # type: ignore[arg-type]
    executor.pending.started_at = 0
    assert executor.expire(0.1) == {"state": "timed_out", "kind": "talk", "npc_id": 77}


@pytest.mark.parametrize("confirmation", ["arrived", "map_changed", "interrupted"])
def test_native_npc_click_waits_for_confirmed_step_aside(confirmation):
    async def scenario():
        result = {
            "map_id": 10, "flow": {"client_port": 9000},
            "character": {"entity_id": 42, "cell": 327},
            "terrain": {"map_id": 10, "walkable_cells": list(range(560))},
            "map_events": [{"kind": "map_snapshot", "actors": [
                {"entity_id": -2, "kind": "npc", "name": "Tourist", "cell": 299},
            ]}],
        }
        hub = object.__new__(Hub)
        hub._active_profile_id = "cra1"
        hub.account_manager = SimpleNamespace(active_account_id=0)
        hub._world_routes = SimpleNamespace(exit_cells=lambda _: frozenset({300}))
        hub._selected_result = lambda: result
        clicks = []
        moved = asyncio.Event()

        async def click(cell, reason, *, top_corner=False, clear_player=True):
            clicks.append((cell, top_corner))
            moved.set()
            return (0, 0)

        hub.click_cell = click
        world = WorldState.from_scan(result)
        assert player_obscures_cell(world, 299)
        task = asyncio.create_task(hub._click_native_npc(world.actors[-2], world, result, "talk"))
        await asyncio.wait_for(moved.wait(), 1)
        step, top_corner = clicks[0]
        assert step not in {299, 300, 327} and not top_corner
        assert len(clicks) == 1
        if confirmation == "arrived":
            result["character"]["cell"] = step
            await task
            assert clicks == [(step, False), (299, True)]
        elif confirmation == "map_changed":
            result["map_id"] = 20
            with pytest.raises(ValueError, match="context changed"):
                await task
            assert len(clicks) == 1
        else:
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            assert len(clicks) == 1

    asyncio.run(scenario())


def test_raised_npc_click_considers_the_adjacent_player_behind_it():
    world = WorldState(character={"entity_id": 42, "cell": 240})
    assert player_obscures_cell(world, 254, aim_above=True)
    assert not player_obscures_cell(world, 254)


def test_aim_retry_only_accepts_the_named_npc_hover():
    import numpy as np

    async def scenario():
        hub = object.__new__(Hub)
        frame = SimpleNamespace(scale=1, image=np.zeros((600, 800, 3), dtype=np.uint8))
        names = iter(["Test character", "Shani Sings"])
        ocr = SimpleNamespace(recognize=lambda _: [SimpleNamespace(text=next(names))])
        hub.agent = SimpleNamespace(perceiver=SimpleNamespace(grid_for=lambda *_: SimpleNamespace(ch=36, cw=72), ocr=ocr))
        hub._allowed_ocr_image = lambda image_frame: image_frame.image
        hovers = []

        async def move(action):
            hovers.append((action["x"], action["y"]))
            return True

        hub._execute_profile_action = move
        actor = Actor(-20000, "npc", "Shani Sings", 301)
        point = await hub._find_verified_npc_hover(actor, (633, 432), frame, lambda: frame, lambda: True)
        assert point == (633, 468)
        assert hovers == [(633, 450), (633, 468)]

    asyncio.run(scenario())


def test_dialogue_encounter_keeps_recovery_bound_to_the_npc_until_objective_advances():
    live = state()
    live.actors[-2].name = "Quest opponent"
    focus = {"quest_id": 1, "step_id": 2, "objective_id": 3}
    run = SimpleNamespace(job_spec={"quest_objective_focus": focus, "open_quest_encounter": {
        "quest_id": 1, "objective_id": 3, "map_id": 10, "actor_id": -2,
        "monster": "Quest opponent", "method": "dialogue",
    }})
    objective = {"objective_id": 3, "type_id": 0, "reached": False}
    result = {"map_id": 10, "quests": {"active": [{"quest_id": 1, "step_id": 2, "objectives": [objective]}]}}

    assert Hub._bound_quest_npc(run, result, live)["npc_id"] == 77
    objective["reached"] = True
    assert Hub._bound_quest_npc(run, result, live) is None
