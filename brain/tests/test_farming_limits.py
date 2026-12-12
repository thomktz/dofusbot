import asyncio
from types import SimpleNamespace
import time

import pytest

from dofus_brain.server import Hub
from dofus_brain.world.goal_runner import AgentGoalRun
from dofus_brain.world.job_modes import validated_farming_limits


def make_hub(active):
    hub = object.__new__(Hub)
    run = AgentGoalRun(account_id=0, goal="Farm", job_kind="farming", state="running",
                       job_spec={"target_kind": "monster", "user_min_total_level": 30,
                                 "user_max_total_level": 45, "min_pack_size": 1, "ends_at": 12345})
    hub.account_manager = SimpleNamespace(active_account_id=0)
    hub._agent_goals = {0: run}
    hub._network_status = {"state": "listening"}
    hub._agent_goal_store = SimpleNamespace(save=lambda r: None)
    hub._selected_result = lambda: {"fight": {"active": active}, "character": {"level": 36}}
    hub.agent_goal_payload = lambda account_id: {"state": run.state}
    hub.broadcast = lambda *args: None
    return hub, run


def test_limits_apply_immediately_outside_fight_without_resuming_goal():
    hub, run = make_hub(False)
    run.state = "paused"
    hub.set_farming_limits({"min_level": 30, "max_level": 60, "min_size": None, "max_size": 4})
    assert run.job_spec["user_max_total_level"] == 60
    assert run.job_spec["min_pack_size"] == 1 and run.job_spec["max_pack_size"] == 4
    assert run.job_spec["user_total_level_baseline"] == 36
    assert run.job_spec["ends_at"] == 12345 and run.state == "paused"


def test_limits_are_queued_during_fight_until_authoritative_end():
    hub, run = make_hub(True)
    requested = {"min_level": 30, "max_level": 60, "min_size": 2, "max_size": 5, "fight_hp_percent": 70}
    hub.set_farming_limits(requested)
    assert run.job_spec["user_max_total_level"] == 45
    assert "fight_hp_percent" not in run.job_spec
    assert run.job_spec["pending_farming_limits"] == requested
    assert not hub._apply_pending_farming_limits(run, {"fight": {"active": True}}, 0)
    assert not hub._apply_pending_farming_limits(run, {}, 0)
    assert hub._apply_pending_farming_limits(run, {"fight": {"active": False}, "character": {"level": 36}}, 0)
    assert run.job_spec["user_max_total_level"] == 60 and run.job_spec["min_pack_size"] == 2
    assert run.job_spec["fight_hp_percent"] == 70
    assert "pending_farming_limits" not in run.job_spec


def test_farming_contract_preserves_exact_deadline_and_manual_loss_policy():
    hub, previous = make_hub(False)
    previous.state = "paused"
    hub._active_profile_id = "cra1"
    hub._farming_reward_verified = {}
    hub._selected_result = lambda: {"map_id": 42, "character": {"name": "Cra"}}
    hub.action_status_payload = lambda: {"idle": True}
    hub._register_agent_goal = lambda run: hub._agent_goals.update({0: run})
    hub._ensure_farming_watchdog = lambda account_id, run: None
    async def no_op(*_):
        pass
    hub._dismiss_visible_main_menu = no_op
    hub._advance_agent_goal = no_op
    deadline = int(time.time()) + 600

    asyncio.run(hub.start_farming_contract({
        "goal": "Cawotte XP", "profile_id": "cra1", "character": "Cra", "region": "Île de la Cawotte",
        "ends_at": deadline, "challenge_bonus": "xp", "stop_on_defeat": False, "lower_level_on_defeat": False,
        "limits": {"min_level": None, "max_level": 115, "min_size": 1, "max_size": 2},
    }))

    job = hub._agent_goals[0].job_spec
    assert job["ends_at"] == deadline
    assert job["stop_on_defeat"] is False
    assert job["lower_level_on_defeat"] is False
    assert job["user_max_total_level"] == 115


@pytest.mark.parametrize("limits", [
    {"min_level": 61, "max_level": 60, "min_size": 1, "max_size": 8},
    {"min_level": 1, "max_level": 60, "min_size": 9, "max_size": 8},
    {"min_level": 1, "max_level": 60, "min_size": True, "max_size": 8},
    {"min_level": 1, "max_level": 60, "min_size": 1, "max_size": 8, "fight_hp_percent": 101},
])
def test_invalid_limits_are_rejected(limits):
    with pytest.raises(ValueError):
        validated_farming_limits(limits)
