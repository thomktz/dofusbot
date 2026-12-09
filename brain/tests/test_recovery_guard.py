from dofus_brain.world.recovery_guard import RecoveryGuard
from dofus_brain.world.state import WorldState


def state(cell=1, phase="out_of_fight"):
    value = WorldState.empty()
    value.map_id = 42
    value.character = {"cell": cell}
    value.fight_phase = phase
    return value


def test_timeout_hold_blocks_until_materially_fresh_protocol_state_arrives():
    guard = RecoveryGuard()
    held = guard.hold(7, {"kind": "navigation", "state": "timed_out"}, state())
    assert held["state"] == "waiting_for_fresh_state"
    assert guard.observe(7, state()) is None
    assert guard.observe(7, state(cell=2)) == {"state": "recovered", "reason": "fresh protocol state observed"}
    assert guard.status(7) == {"state": "idle"}


def test_attack_recovery_notices_target_move_without_player_moving():
    from dofus_brain.world.state import Actor
    guard = RecoveryGuard()
    before = state()
    before.actors[-2] = Actor(-2, "monster_group", cell=430)
    guard.hold(7, {"kind": "native_ui", "action": "attack_monster_group", "group_id": -2}, before)
    after = state()
    after.actors[-2] = Actor(-2, "monster_group", cell=376)
    assert guard.observe(7, after) == {"state": "recovered", "reason": "fresh protocol state observed"}


def test_fight_recovery_accepts_ap_change_but_not_identical_state():
    before = state(5, "turn")
    before.character.update({"pa": 6, "pm": 3})
    guard = RecoveryGuard()
    guard.hold(7, {"kind": "native_ui", "action": "fight_cast"}, before)
    same = state(5, "turn"); same.character.update({"pa": 6, "pm": 3})
    assert guard.observe(7, same) is None
    after = state(5, "turn"); after.character.update({"pa": 3, "pm": 3})
    assert guard.observe(7, after)["state"] == "recovered"


def test_disconnected_profile_never_reuses_cached_map(tmp_path):
    from types import SimpleNamespace
    from dofus_brain.server import Hub
    hub = object.__new__(Hub)
    pcap = tmp_path / "capture.pcap"
    hub._capture_tailer = SimpleNamespace(path=pcap, poll=lambda: [], changed=False)
    hub._profile_ports_checked_at = 0
    hub._profile_tcp_ports = lambda: {}
    hub._profile_live_ports = {4000: "cra1"}
    hub._profile_last_connected = {}
    hub._profile_observations = {"cra1": {"map_id": 42, "flow": {"client_port": 4000}}}
    hub._profile_processes = {"cra1": SimpleNamespace(pid=99)}
    hub._active_profile_id = "cra1"
    assert hub._parse_profile_flows(str(pcap)) == {}
    assert hub._selected_result() == {}


def test_reconnect_resumes_only_after_same_character_and_fresh_map():
    import asyncio
    from types import SimpleNamespace
    from dofus_brain.server import Hub
    from dofus_brain.world.goal_runner import AgentGoalRun

    async def scenario():
        hub = object.__new__(Hub)
        run = AgentGoalRun(0, "farm mobs", job_kind="farming", state="waiting_confirmation", job_spec={"stats": {"character_id": 77}})
        hub._agent_goals = {0: run}
        hub._agent_goal_store = SimpleNamespace(save=lambda run: None)
        hub.broadcast = lambda *args: None
        hub.agent_goal_payload = lambda account_id: {}
        hub._account_scheduler = SimpleNamespace(request=lambda account_id: None)
        hub._recovery_guard = RecoveryGuard()
        hub._profile_live_ports = {}
        called = []
        def pause(account_id):
            run.set_state("paused")
            run.job_spec.pop("reconnecting", None)
        hub.pause_agent_goal = pause
        async def stop(profile, *, pause_goal):
            called.append("stop")
        async def launch(profile):
            called.append("launch")
            hub._profile_live_ports = {1234: profile}
        async def advance(account_id):
            called.append("advance")
        hub.stop_dofus, hub.launch_dofus, hub._advance_agent_goal = stop, launch, advance
        hub._selected_result = lambda: {"character": {"entity_id": 77}, "map_id": 123}
        await hub._reconnect_farming_profile(0, run, "cra1")
        assert called == ["stop", "launch", "advance"]
        assert run.state == "running" and "reconnecting" not in run.job_spec
    asyncio.run(scenario())


def test_reconnect_obeys_interrupt_during_shutdown():
    import asyncio
    from types import SimpleNamespace
    from dofus_brain.server import Hub
    from dofus_brain.world.goal_runner import AgentGoalRun
    async def scenario():
        hub = object.__new__(Hub)
        run = AgentGoalRun(0, "farm mobs", job_kind="farming", state="running", job_spec={"stats": {"character_id": 77}})
        hub._agent_goals = {0: run}
        hub._agent_goal_store = SimpleNamespace(save=lambda run: None)
        hub.broadcast = lambda *args: None
        hub.agent_goal_payload = lambda account_id: {}
        def pause(account_id):
            run.set_state("paused")
            run.job_spec.pop("reconnecting", None)
        hub.pause_agent_goal = pause
        async def stop(profile, *, pause_goal):
            pause(0)  # user interrupted while the game was closing
        calls = []
        async def launch(profile):
            calls.append(profile)
        hub.stop_dofus, hub.launch_dofus = stop, launch
        await hub._reconnect_farming_profile(0, run, "cra1")
        assert calls == [] and run.state == "paused"
    asyncio.run(scenario())


def test_reconnect_retries_then_accepts_only_same_live_character(monkeypatch):
    import asyncio
    from types import SimpleNamespace
    from dofus_brain.server import Hub
    from dofus_brain.world.goal_runner import AgentGoalRun
    async def no_delay(_):
        pass
    monkeypatch.setattr(asyncio, "sleep", no_delay)
    async def scenario():
        hub = object.__new__(Hub)
        run = AgentGoalRun(0, "farm mobs", job_kind="farming", job_spec={"stats": {"character_id": 77}})
        hub._agent_goals = {0: run}
        hub._agent_goal_store = SimpleNamespace(save=lambda run: None)
        hub.broadcast = lambda *args: None
        hub.agent_goal_payload = lambda account_id: {}
        hub._account_scheduler = SimpleNamespace(request=lambda account_id: None)
        hub._recovery_guard = RecoveryGuard()
        hub._profile_live_ports = {}
        hub.bus = SimpleNamespace(log=lambda *args: None)
        calls = []
        def pause(_):
            run.set_state("paused")
            run.job_spec.pop("reconnecting", None)
        hub.pause_agent_goal = pause
        async def stop(profile, *, pause_goal):
            calls.append("stop")
        async def launch(profile):
            calls.append("launch")
            if calls.count("launch") == 2:
                hub._profile_live_ports = {1234: profile}
        async def screenshot(*args, **kwargs):
            calls.append("screenshot")
        async def advance(_):
            calls.append("advance")
        hub.stop_dofus, hub.launch_dofus = stop, launch
        hub._save_failure_screenshot, hub._advance_agent_goal = screenshot, advance
        hub._selected_result = lambda: {"character": {"entity_id": 77}, "map_id": 123}
        await hub._reconnect_farming_profile(0, run, "cra1")
        assert calls == ["stop", "launch", "screenshot", "stop", "launch", "advance"]
        assert run.state == "running"
    asyncio.run(scenario())
