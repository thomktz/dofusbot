from dofus_brain.server import Hub
from dofus_brain.world.goal_runner import AgentGoalRun


class FakeLoop:
    def __init__(self):
        self.callbacks = []

    def call_soon(self, callback):
        self.callbacks.append(callback)


def test_goal_waits_for_live_map_and_wakes_once():
    hub = object.__new__(Hub)
    run = AgentGoalRun(0, "Complete current quests")
    hub._agent_goals = {0: run}
    hub.loop = FakeLoop()
    hub._wait_for_live_map(run)
    hub._wait_for_live_map(run)
    assert run.state == "waiting_confirmation"
    assert len(run.messages) == 1
    hub._wake_goal_on_live_map(0, {})
    assert not hub.loop.callbacks
    hub._wake_goal_on_live_map(0, {"map_id": 154010882})
    hub._wake_goal_on_live_map(0, {"map_id": 154010882})
    assert run.state == "running"
    assert not run.job_spec.get("waiting_for_live_map")
    assert len(hub.loop.callbacks) == 1


def test_live_map_does_not_resume_interrupted_goal():
    hub = object.__new__(Hub)
    run = AgentGoalRun(0, "Complete current quests")
    hub._agent_goals = {0: run}
    hub.loop = FakeLoop()
    hub._wait_for_live_map(run)
    run.set_state("paused")
    hub._wake_goal_on_live_map(0, {"map_id": 154010882})
    assert run.state == "paused"
    assert not hub.loop.callbacks
