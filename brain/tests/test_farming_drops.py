import sqlite3

import pytest

from dofus_brain.network_scan import _fight_events
from dofus_brain.world.farming_drops import FarmingDropStore, observed_monsters


def test_failed_attack_defers_only_that_pack_and_picks_another():
    from dofus_brain.server import Hub
    from dofus_brain.world.goal_runner import AgentGoalRun
    hub = object.__new__(Hub)
    job = {"target_kind": "monster", "min_pack_size": 1, "max_pack_size": 8,
           "pack_size_preference": "none", "pending_hunt": {"map_id": 42, "entity_id": -2}}
    run = AgentGoalRun(0, "farm mobs", job_kind="farming", job_spec=job)
    Hub._mark_farming_timeout(run, "attack_monster_group", {"map_id": 42})
    assert "pending_hunt" not in job
    assert job["avoid_attack_groups"]["42"]["-2"] > 0
    candidate, reason = hub._choose_hunt_pack(job, {"map_id": 42, "character": {"cell": 100}}, [
        {"entity_id": -2, "cell": 101, "members": 1},
        {"entity_id": -3, "cell": 102, "members": 1},
    ])
    assert candidate["entity_id"] == -3 and reason is None
from test_fight_snapshot import _event, _message, _scalar


def test_resource_values_are_snapshotted_and_exclude_equipment_and_unknown(tmp_path):
    store = FarmingDropStore(tmp_path / "drops.sqlite3")
    store.record_quotes(123, {1: 5, 2: 999}, observed_at=50)
    context = {"map_id": 123, "map_position": {"area_name": "Astrub"}, "started_at": 100}
    reward = {"outcome": 2, "kamas": 7, "groups": [{"items": [
        {"item_id": 1, "quantity": 3}, {"item_id": 2, "quantity": 1},
        {"item_id": 3, "quantity": 2}, {"item_id": 4, "quantity": 4}]}]}
    assert store.record("fight", 123, context, reward, [], {1: 2, 2: 0, 3: 2, 4: None})
    store.record_quotes(123, {1: 50}, observed_at=200)
    summary = store.session_resource_value(123, 100, now=3700)
    assert summary == {"resource_value": 15, "resource_unpriced": 2, "resource_unknown_category": 4, "resource_value_per_hour": 15}
    assert store.fight_value("fight")["resource_value"] == 15
    assert store.fight_value("fight")["kamas"] == 7
    assert store.fight_value("missing") is None
    with sqlite3.connect(store.path) as db:
        assert db.execute("SELECT direct_kamas, estimated_resource_kamas, unpriced_resource_units FROM fight_value_by_area WHERE area_name='Astrub'").fetchone() == (7, 15, 2)
        assert db.execute("SELECT unit_price, quote_observed_at FROM fight_resource_values WHERE item_id=1").fetchone() == (5, 50)


def test_quotes_are_scoped_to_character(tmp_path):
    store = FarmingDropStore(tmp_path / "drops.sqlite3")
    store.record_quotes(1, {1: 42})
    store.record("fight", 2, {"started_at": 10}, {"groups": [{"items": [{"item_id": 1, "quantity": 1}]}]}, [], {1: 2})
    assert store.session_resource_value(2, 10, now=20)["resource_unpriced"] == 1


def test_fight_intervals_use_durable_result_and_next_attack_times(tmp_path):
    store = FarmingDropStore(tmp_path / "drops.sqlite3")
    assert store.session_fight_intervals(1, 100) == []
    reward = {"outcome": 2, "groups": []}
    for fight_id, character, start, end in [("before", 1, 80, 90), ("first", 1, 100, 130),
                                             ("other", 2, 135, 145), ("second", 1, 150, 170),
                                             ("overlap", 1, 160, 200), ("third", 1, 220, 240)]:
        assert store.record(fight_id, character, {"started_at": start, "result_observed_at": end}, reward, [])
    intervals = store.session_fight_intervals(1, 100)
    assert [(x["previous_fight_id"], x["next_fight_id"], x["seconds"]) for x in intervals] == [
        ("first", "second", 20), ("overlap", "third", 20)]
    assert all(x["basis"] == "result_observed_to_next_attack_queued" for x in intervals)


def test_fight_result_decodes_player_loot_groups():
    # Current build: group field 4 names the source monster type; field 3
    # holds item quantity and GID. A group without field 4 is unassigned.
    item = _scalar(1, 2) + _scalar(3, 16503)
    group = _message(3, item) + _scalar(4, 979)
    generic = _message(3, _scalar(1, 1) + _scalar(3, 34618))
    loot = _message(1, group) + _message(1, generic) + _scalar(2, 6)
    fighter = _scalar(2, 1) + _scalar(5, 123)
    entry = _scalar(1, 2) + _message(2, fighter) + _message(3, loot)
    event = _fight_events(_event("jwp", _message(4, entry)))[0]
    assert event["rewards"] == [{"actor_id": 123, "outcome": 2, "kamas": 6, "groups": [
        {"source_monster_id": 979, "items": [{"item_id": 16503, "quantity": 2}], "unparsed": []},
        {"source_monster_id": None, "items": [{"item_id": 34618, "quantity": 1}], "unparsed": []}]}]


def test_fight_xp_is_read_from_the_player_result_not_level_floor():
    # Values observed in a real fight result. Astra's generated mapping
    # incorrectly calls field 6 the fight delta; it is the next-level floor.
    xp = _scalar(1, 1) + _scalar(2, 1) + _scalar(3, 52919) + _scalar(4, 50500) + _scalar(5, 1) + _scalar(6, 61000) + _scalar(7, 1) + _scalar(8, 221) + _scalar(9, 1)
    player = _message(1, _message(1, xp))
    fighter = _scalar(5, 123) + _message(3, player)
    entry = _scalar(1, 2) + _message(2, fighter)
    event = _fight_events(_event("jwp", _message(4, entry)))[0]
    assert event["rewards"][0]["experience_fight_delta"] == 221


def test_fight_xp_summary_counts_only_confirmed_results(tmp_path):
    store = FarmingDropStore(tmp_path / "drops.sqlite3")
    context = {"map_id": 5, "started_at": 100}
    assert store.record("a", 123, context, {"outcome": 2, "experience_fight_delta": 221}, [])
    assert store.record("b", 123, context, {"outcome": 2}, [])
    assert store.session_fight_xp(123, 100) == {"fight_xp": 221, "fight_xp_records": 1}


def test_farming_drop_store_is_idempotent_and_does_not_invent_attribution(tmp_path):
    store = FarmingDropStore(tmp_path / "drops.sqlite3")
    context = {"map_id": 123, "map_position": {"x": 1, "y": -2, "sub_area_id": 443,
               "subarea_name": "Forêt", "area_name": "Incarnam"}, "roster_complete": True}
    monsters = [{"actor_id": -1, "monster_id": 979, "name": "Pissenlit", "level": 2},
                {"actor_id": -2, "monster_id": 979, "name": "Pissenlit", "level": 3}]
    reward = {"actor_id": 123, "outcome": 2, "kamas": 6, "groups": [
        {"source_monster_id": 979, "items": [{"item_id": 16503, "quantity": 2}]},
        {"source_monster_id": None, "items": [{"item_id": 34618, "quantity": 1}]},
        {"source_monster_id": 999, "items": [{"item_id": 519, "quantity": 1}]}]}
    assert store.record("fight-1", 123, context, reward, monsters)
    assert not store.record("fight-1", 123, context, reward, monsters)
    with sqlite3.connect(store.path) as db:
        assert db.execute("select count(*) from fights").fetchone()[0] == 1
        assert db.execute("select monster_id, monsters_observed, fights from monster_encounters").fetchone() == (979, 2, 1)
        assert db.execute("select monster_id, item_id, quantity from drops_by_monster").fetchall() == [(979, 16503, 2)]
        assert db.execute("select count(*) from drops where source_verified=0").fetchone()[0] == 2
        assert db.execute("select map_id from fights").fetchone() == (123,)


def test_roster_excludes_allies_and_records_late_enemy_arrivals():
    events = [{"kind": "fighter_show", "actor_id": 10, "team": 0},
              {"kind": "fighter_show", "actor_id": 11, "team": 0, "monster_id": 3},
              {"kind": "fighter_show", "actor_id": -1, "team": 1, "monster_id": 979},
              {"kind": "turn_marker"},
              {"kind": "fighter_show", "actor_id": -2, "team": 1, "monster_id": 970}]
    mobs = observed_monsters(events, 10)
    assert [(m["monster_id"], m["observed_after_first_turn"]) for m in mobs] == [(979, False), (970, True)]


def test_roster_accepts_nested_fighter_refresh_and_synchronization_without_counting_twice():
    from dofus_brain.world.farming_drops import observed_fighter_team

    own = {"id": 10, "team": 0}
    enemy = {"id": -1, "team": 1, "monster_id": 979, "level": 38}
    events = [
        {"kind": "fighter_refresh", "fighter": enemy},
        {"kind": "fighter_synchronize", "fighters": [own, enemy, {"id": -2, "team": 0, "monster_id": 22}]},
        {"kind": "turn_marker"},
        {"kind": "fighter_refresh", "fighter": {"id": -3, "team": 1, "monster_id": 970, "level": 40}},
    ]
    assert observed_fighter_team(events, 10) == 0
    assert [(mob["monster_id"], mob["level"], mob["observed_after_first_turn"])
            for mob in observed_monsters(events, 10)] == [(979, 38, False), (970, 40, True)]


def test_farming_timer_finishes_after_current_fight():
    from dofus_brain.server import Hub
    from dofus_brain.world.job_modes import farming_job_spec

    spec = farming_job_spec("Farm mobs in Incarnam for 3 hours", now=1000)
    assert spec["ends_at"] == 1000 + 3 * 3600
    assert not Hub._farming_duration_finished(spec, False, spec["ends_at"] - 1)
    assert not Hub._farming_duration_finished(spec, True, spec["ends_at"] + 1)
    assert Hub._farming_duration_finished(spec, False, spec["ends_at"] + 1)


def test_watchdog_rechecks_idle_jobs_but_respects_pending_actions_and_pause():
    import asyncio
    from types import SimpleNamespace
    from dofus_brain.server import Hub
    from dofus_brain.world.goal_runner import AgentGoalRun

    async def exercise():
        hub = object.__new__(Hub)
        run = AgentGoalRun(0, "farm mobs", job_kind="farming", state="waiting_confirmation")
        hub.account_manager = SimpleNamespace(active_account_id=0)
        hub._network_status = {"state": "listening"}
        expirations = []
        hub._expire_protocol_actions = lambda: expirations.append(True)
        hub._active_profile_id = None
        hub._profile_processes = {}
        hub._profile_live_ports = {}
        hub._profile_last_connected = {}
        hub._recovery_guard = SimpleNamespace(status=lambda account_id: {"state": "idle"})
        hub._agent_goal_busy = set()
        hub._auto_fight = SimpleNamespace(enabled=False)
        hub._selected_result = lambda: {}
        hub.bus = SimpleNamespace(log=lambda *args: None)
        checks = []
        async def advance(account_id):
            checks.append(account_id)
        hub._advance_agent_goal = advance
        hub.action_status_payload = lambda: {"idle": False}
        await hub._check_farming_watchdog(0, run)
        assert checks == []
        assert expirations == [True]
        hub.action_status_payload = lambda: {"idle": True}
        await hub._check_farming_watchdog(0, run)
        assert checks == [0]
        run.state = "paused"
        await hub._check_farming_watchdog(0, run)
        assert checks == [0]
    asyncio.run(exercise())


def test_live_farming_result_is_saved_once_with_map_and_monsters(tmp_path):
    import asyncio
    from types import SimpleNamespace
    from dofus_brain.server import Hub
    from dofus_brain.world.goal_runner import AgentGoalRun

    async def exercise():
        hub = object.__new__(Hub)
        hub.loop = asyncio.get_running_loop()
        hub._farming_drop_store = FarmingDropStore(tmp_path / "drops.sqlite3")
        hub._farming_drop_tasks, hub._farming_drop_retry_at = {}, {}
        hub._agent_goal_store = SimpleNamespace(save=lambda run: None)
        hub.broadcast = lambda *args: None
        hub.agent_goal_payload = lambda account_id: {}
        hub.bus = SimpleNamespace(log=lambda *args: None)
        context = {"fight_id": "new-fight", "character_id": 123, "map_id": 456, "started_at": 110, "members": 3, "total_level": 39,
                   "map_position": {"area_name": "Incarnam"}, "previous_result_offset": 20}
        run = AgentGoalRun(0, "farm mobs", job_kind="farming", job_spec={"active_farm_fight": context, "started_at": 100})
        hub._agent_goals = {0: run}
        reward = {"actor_id": 123, "outcome": 2, "kamas": 0, "experience_fight_delta": 4000, "groups": [
            {"source_monster_id": 979, "items": [{"item_id": 42, "quantity": 3}]}]}
        payload = {"character": {"entity_id": 123}, "fight_events": [
            {"kind": "fight_result", "offset": 20, "rewards": [reward]},
            {"kind": "context_creation", "context": 1, "offset": 21},
            {"kind": "fighter_show", "actor_id": 123, "team": 0},
            {"kind": "fighter_show", "actor_id": -1, "team": 1, "monster_id": 979, "level": 38},
            {"kind": "fight_result", "offset": 30, "rewards": [reward]}]}
        hub._collect_farming_drops(0, payload)
        await hub._farming_drop_tasks[0]
        assert "active_farm_fight" not in run.job_spec
        assert run.job_spec["stats"]["fights"] == 1
        with sqlite3.connect(hub._farming_drop_store.path) as db:
            assert db.execute("select map_id, area_name from fights").fetchall() == [(456, "Incarnam")]
            assert db.execute("select monster_count, total_monster_level, xp from fight_measurements").fetchall() == [(1, 38, 4000)]
            assert db.execute("select monster_id, item_id, quantity from drops_by_monster").fetchall() == [(979, 42, 3)]
    asyncio.run(exercise())


@pytest.mark.parametrize("workflow", [False, True])
@pytest.mark.parametrize("fight_ends", [False, True])
def test_fight_timeout_waits_for_new_turn_before_resuming(workflow, fight_ends):
    from types import SimpleNamespace
    from dofus_brain.server import Hub
    from dofus_brain.world.goal_runner import AgentGoalRun

    hub = object.__new__(Hub)
    fight = {"active": True, "turn": 3, "actor_id": 123}
    hub._selected_result = lambda: {"fight": fight}
    hub._agent_goal_store = SimpleNamespace(save=lambda run: None)
    hub.broadcast = lambda *args: None
    hub.agent_goal_payload = lambda account_id: {}
    hub.loop = None
    spec = {"target_kind": "monster"}
    run = AgentGoalRun(0, "farm mobs", job_kind="supervisor" if workflow else "farming",
                      job_spec={"quest_subgoal": spec} if workflow else spec)
    assert Hub._farming_action_job(run) is not None
    run.set_state("paused")
    Hub._mark_farming_timeout(run, "fight_cast", {"fight": fight})
    hub._agent_goals = {0: run}
    hub._recover_farming_after_change(0)
    assert run.state == "paused"
    assert run.job_spec["farming_recover_after_change"]
    if fight_ends:
        fight["active"] = False
    else:
        fight["turn"] = 4
    hub._recover_farming_after_change(0)
    assert run.state == "running"
    assert "farming_recover_wait_turn" not in run.job_spec


def test_navigation_recovery_records_retry_and_checks_menu_without_blind_escape(monkeypatch, tmp_path):
    import asyncio
    from types import SimpleNamespace
    from dofus_brain.server import Hub, NativePendingAction
    from dofus_brain.world.goal_runner import AgentGoalRun

    async def exercise():
        hub = object.__new__(Hub)
        hub.loop = asyncio.get_running_loop()
        hub._farming_recovery_tasks = {}
        hub._active_profile_id = "cra"
        hub._profile_native_pending = {}
        hub._native_pending = {}
        hub._debug_dump_dir = tmp_path
        hub.bus = SimpleNamespace(log=lambda *args: None)
        hub.account_manager = SimpleNamespace(active_account_id=0)
        hub._selected_result = lambda: {"map_id": 123, "character": {"entity_id": 10}}
        hub._require_live_native_ui = lambda: None
        hub._recovery_guard = SimpleNamespace(clear=lambda _: None)
        hub._account_scheduler = SimpleNamespace(request=lambda _: None)
        hub._agent_goal_store = SimpleNamespace(save=lambda _: None)
        hub.broadcast = lambda *args: None
        hub.agent_goal_payload = lambda _: {}
        actions = []
        async def act(action): actions.append(action); return True
        async def advance(_):
            hub._profile_native_pending["cra"] = NativePendingAction("navigate_to_map", {}, {"map_id": 123})
        async def screenshot(*args, **kwargs): pass
        menu_checks = []
        async def check_menu(profile): menu_checks.append(profile); return False
        hub._execute_profile_action = act
        hub._dismiss_visible_main_menu = check_menu
        hub._advance_agent_goal = advance
        hub._save_failure_screenshot = screenshot
        run = AgentGoalRun(0, "farm mobs", job_kind="farming", state="paused", job_spec={"stats": {"character_id": 10}, "farming_recover_after_change": True})
        hub._agent_goals = {0: run}
        original_sleep = asyncio.sleep
        async def immediate(_): await original_sleep(0)
        monkeypatch.setattr("dofus_brain.server.asyncio.sleep", immediate)
        hub._schedule_farming_timeout_recovery(0, run, "navigate_to_map", "cra")
        await hub._farming_recovery_tasks[0]
        assert menu_checks == ["cra"]
        assert actions == []
        assert run.state == "running"
        assert run.job_spec["recovery_attempts"]["navigate_to_map:123"] == 1
        assert list(tmp_path.glob("incident-*.jsonl"))
    asyncio.run(exercise())


def test_farming_timeout_replans_after_change_but_user_pause_does_not():
    import asyncio
    from types import SimpleNamespace
    from dofus_brain.server import Hub
    from dofus_brain.world.goal_runner import AgentGoalRun

    async def exercise():
        hub = object.__new__(Hub)
        hub.loop = asyncio.get_running_loop()
        hub._agent_goal_store = SimpleNamespace(save=lambda run: None)
        hub.broadcast = lambda *args: None
        hub.agent_goal_payload = lambda account_id: {}
        calls = []
        async def advance(account_id):
            calls.append(account_id)
        hub._advance_agent_goal = advance
        run = AgentGoalRun(0, "farm mobs", job_kind="farming", state="paused",
                           job_spec={"farming_recover_after_change": True})
        hub._agent_goals = {0: run}
        hub._recover_farming_after_change(0)
        await asyncio.sleep(0)
        assert run.state == "running" and calls == [0]
        run.state = "paused"  # No recovery marker: a deliberate pause stays paused.
        hub._recover_farming_after_change(0)
        await asyncio.sleep(0)
        assert run.state == "paused" and calls == [0]
    asyncio.run(exercise())
