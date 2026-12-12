"""Dashboard fight flow: Locate NPCs (Z scan) -> Attack a monster -> fight sequence ->
done, with live planner status, and the kill switch that also leaves the window alone."""
import asyncio

import pytest

from dofus_brain.config import BrainConfig
from dofus_brain.game.grid import Grid
from dofus_brain.game.state import FightState, GameState, MapInfo
from dofus_brain.mock_control import MockController
from dofus_brain.npcs import Entity
from dofus_brain.planner import PlanContext, PlannedStep, StepResult
from dofus_brain.planner.phases import PhasePlanner
from dofus_brain.server import Hub, create_app, world_cell_point
from dofus_brain.skills import Outcome
from dofus_brain.skills.attack import AttackSkill, FightSequenceSkill, target_point
from dofus_brain.skills.config import load_phases_config
from dofus_brain.skills.quest import LocationBook
from dofus_brain.skills.travel import MapGraph

MOB = Entity("Feu Follet (7)", "monster", 7, 1, 640.0, 300.0, 259, 0.9, "Niveau 7 | Feu Follet (7)")
NPC = Entity("Ganymede", "npc", None, None, 400.0, 200.0, 120, 0.9, "Ganymede")


def test_roleplay_click_projects_quarry_floor_and_ignores_stale_terrain():
    grid = Grid(cw=73.8, ch=37.0)
    map_id, cell = 193331713, 273
    floor = [0] * grid.n_cells
    floor[cell] = -100
    result = {"map_id": map_id, "terrain": {"map_id": map_id, "movement_floors": floor}}
    x, y = grid.center(cell)
    assert world_cell_point(grid, result, cell) == pytest.approx((x, y + 100 * grid.ch / 43))
    assert world_cell_point(grid, result, 144) == grid.center(144)
    assert world_cell_point(grid, {**result, "map_id": 42}, cell) == (x, y)
    assert world_cell_point(grid, {**result, "fight": {"active": True}}, cell) == (x, y)


def test_native_spell_accepts_summon_in_live_roster_and_rejects_moved_target(app, monkeypatch):
    from dofus_brain.server import StaleCombatCast

    dashboard, _ = app
    hub = dashboard.state.hub
    payload = {"fight": {"active": True, "phase": "turn", "turn": 13, "actor_id": 42,
                         "fighters": [{"id": -6, "alive": True, "cell": 257}]},
               "fight_events": [{"kind": "fighter_synchronize", "fighters": [{"id": 42}]}]}
    actions = []

    async def key(action):
        actions.append(action["key"])
        return True

    async def click(cell, _reason):
        actions.append(cell)

    monkeypatch.setattr(hub, "_selected_result", lambda: payload)
    monkeypatch.setattr(hub, "_require_live_native_ui", lambda: None)
    monkeypatch.setattr(hub, "_execute_profile_action", key)
    monkeypatch.setattr(hub, "click_cell", click)
    asyncio.run(hub.cast_spell_key_native("1", 257, "Test spell", "-6", expected_turn=(13, 42)))
    assert actions == ["1", 257]

    payload["fight"]["fighters"][0]["cell"] = 258
    actions.clear()
    with pytest.raises(StaleCombatCast):
        asyncio.run(hub.cast_spell_key_native("1", 257, "Test spell", "-6", expected_turn=(13, 42)))
    assert not actions


@pytest.mark.parametrize("turn_already_advanced", [False, True])
def test_stale_spell_releases_confirmation_and_replans_without_disabling_combat(app, monkeypatch, turn_already_advanced):
    from dofus_brain.server import StaleCombatCast

    dashboard, _ = app
    hub = dashboard.state.hub
    payload = {"map_id": 42, "character": {"entity_id": 1}}
    hub._network_status = {"state": "listening", "result": payload}
    hub._auto_fight.enabled = True
    wakes = []
    account = hub.account_manager.active_account_id
    monkeypatch.setattr(hub, "_schedule_auto_fight", lambda: wakes.append(account not in hub._native_pending))

    async def stale():
        if turn_already_advanced:
            hub._native_pending.pop(account)
        raise StaleCombatCast("the target moved")

    async def exercise():
        hub._queue_native_ui_action("fight_cast", stale(), "wait for cast")
        await asyncio.sleep(.01)

    asyncio.run(exercise())
    assert wakes == [True]
    assert hub._auto_fight.enabled and hub._auto_fight.status == "waiting"


class Clock:
    t = 0.0

    def __call__(self):
        return self.t


def world():
    return GameState(screen="world", confidence=0.9, map=MapInfo((3, -3)))


def fight(phase="placement"):
    return GameState(screen="fight", confidence=0.9, fight=FightState(phase=phase))


# ------------------------------------------------------------------ skills
def test_attack_clicks_the_monster_then_follows_the_fight():
    grid = Grid()
    sk = AttackSkill(MOB, Clock())
    ctx = PlanContext(goal=None, mode="auto", grid=grid, config={})
    s = sk.step(world(), ctx)
    assert isinstance(s, PlannedStep) and s.action["kind"] == "click" and s.action["cell"] == 259
    assert (s.action["x"], s.action["y"]) == tuple(round(v, 1) for v in grid.center(259))
    assert s.verify(world(), fight()) and not s.verify(world(), world())
    sk.on_result(StepResult(s, True, "verified"), fight())
    sk.note(fight())
    assert sk.step(fight("my_turn"), ctx).status == "wait"
    assert sk.step(world(), ctx).status == "done"             # back on the map after the fight


def test_attack_gives_up_after_configured_neighbour_clicks():
    sk = AttackSkill(MOB, Clock())
    ctx = PlanContext(goal=None, mode="auto", grid=Grid(), config={})
    for _ in range(sk.max_clicks):
        s = sk.step(world(), ctx)
        sk.on_result(StepResult(s, False, "timeout"), world())
    out = sk.step(world(), ctx)
    assert isinstance(out, Outcome) and out.status == "failed"


def test_target_point_without_cell_clicks_below_the_plate():
    e = Entity("X", "monster", 1, 1, 100.0, 50.0, None, 1.0, "")
    assert target_point(e, None) == (100.0, 80.0)


def test_transient_ui_is_dismissed_only_on_proven_fight_or_level_edge():
    fighting = {"fight": {"active": True}, "character": {"level": 10}}
    after_fight = {"fight": {"active": False}, "character": {"level": 10}}
    assert Hub._transient_dismiss_reason(fighting, after_fight) == "close confirmed fight result"
    level_up = {"fight": {"active": False}, "character": {"level": 11}}
    assert Hub._transient_dismiss_reason(after_fight, level_up) == "close confirmed level-up window"
    # Passive scans preserve old messages, so a stable snapshot must never
    # manufacture repeated Escape actions.
    assert Hub._transient_dismiss_reason(level_up, level_up) is None


def test_fight_sequence_waits_for_placement_then_ends_with_the_fight():
    clock = Clock()
    sk = FightSequenceSkill(clock, wait_for_fight_s=30)
    ctx = PlanContext(goal=None, mode="auto", grid=Grid(), config={})
    assert sk.step(world(), ctx).status == "wait"
    sk.note(fight())
    assert sk.step(world(), ctx).status == "done"
    sk2 = FightSequenceSkill(clock, wait_for_fight_s=30)
    clock.t = 31
    assert sk2.step(world(), ctx).status == "failed"


def test_planner_goals_and_status(tmp_path):
    clock = Clock()
    p = PhasePlanner(load_phases_config(), graph=MapGraph(), book=LocationBook(), clock=clock,
                     maps_path=tmp_path / "maps.json")
    ctx = PlanContext(goal=None, mode="auto", grid=Grid(), config={})
    p.set_goal("attack Feu Follet (7)")
    assert "locate NPCs first" in p._build_goal(world())   # no target picked yet
    p.attack_target = MOB
    p.set_goal("attack Feu Follet (7)")
    s = asyncio.run(p.propose(world(), ctx))          # no Z scan request first: the dashboard did it
    assert s is not None and s.meta["skill"] == "attack"
    st = p.status()
    assert st["goal"] == "attack Feu Follet (7)" and st["skill"] == "attack" and st["attack_target"] == MOB.name
    p.on_result(StepResult(s, True, "verified"), fight())
    asyncio.run(p.propose(fight(), ctx))              # the fight interrupt runs (placement)
    asyncio.run(p.propose(world(), ctx))
    assert p.goal is None                             # done after the fight


# ------------------------------------------------------------------ server
class KotController(MockController):
    def __init__(self):
        super().__init__()
        self.kot = []

    def keep_on_top(self, enabled):
        self.kot.append(bool(enabled))


@pytest.fixture
def app(config_dir, monkeypatch):
    import dofus_brain.npcs as npcs_mod

    monkeypatch.setattr(npcs_mod, "list_npcs", lambda ctl, ocr, regions, grid, key: ([NPC, MOB], ctl.capture()))
    ctl = KotController()
    a = create_app(mock=True, controller=ctl, planner=PhasePlanner(load_phases_config(), graph=MapGraph(),
                                                                   book=LocationBook(), maps_path=config_dir / "m.json"),
                   config=BrainConfig.load(config_dir))
    return a, ctl


class FakeClient:
    def __init__(self):
        self.sent = []
        self.preview = False

    def put(self, text):
        import json
        self.sent.append(json.loads(text))


def run(hub, client, type_, payload=None):
    asyncio.run(hub.handle(client, {"type": type_, "payload": payload or {}, "id": "1"}))
    return client.sent[-1]


def test_locate_attack_fight_and_kill(app):
    a, ctl = app
    hub, agent = a.state.hub, a.state.agent
    c = FakeClient()
    hub.clients.add(c)
    assert not run(hub, c, "npcs.scan")["payload"]["ok"]            # buttons primed only after Start
    assert run(hub, c, "session.start")["payload"]["ok"]
    assert hub.armed and hub.planner_payload()["armed"] and ctl.kot[-1] is True and hub.slot.keep_on_top
    assert run(hub, c, "npcs.scan")["payload"]["ok"]
    lists = [m for m in c.sent if m["type"] == "npcs.list"]
    assert lists and [e["name"] for e in lists[-1]["payload"]["entities"]] == ["Ganymede", "Feu Follet (7)"]
    # NPCs can't be attacked; monsters can
    assert not run(hub, c, "npcs.attack", {"index": 0})["payload"]["ok"]
    assert run(hub, c, "npcs.attack", {"index": 1})["payload"]["ok"]
    assert agent.status.goal == "attack Feu Follet (7)" and agent.status.mode == "auto"
    assert agent.planner.attack_target is MOB
    assert hub.planner_payload()["attack_target"] == "Feu Follet (7)"
    # fight sequence, started during placement
    assert run(hub, c, "fight.start")["payload"]["ok"]
    assert agent.status.goal == "fight sequence"
    # kill: input stops, and the window is left alone (no keep-on-top, no auto-align)
    assert run(hub, c, "steer.kill")["payload"]["ok"]
    assert agent.status.state == "stopped" and ctl.killed
    assert ctl.kot[-1] is False and hub.slot.status()["keep_on_top"] is False and hub.slot.suspended
    with pytest.raises(ValueError):
        asyncio.run(hub.slot.align())
    assert not run(hub, c, "npcs.scan")["payload"]["ok"]          # nothing is sent while killed
    assert not hub.armed and not run(hub, c, "fight.start")["payload"]["ok"]
    assert not run(hub, c, "session.start")["payload"]["ok"]       # kill switch still on
    assert run(hub, c, "steer.resume")["payload"]["ok"]
    assert hub.slot.suspended and ctl.kot[-1] is False             # resume alone doesn't take the window
    assert run(hub, c, "session.start")["payload"]["ok"]
    assert hub.slot.suspended is None and ctl.kot[-1] is True and hub.armed


def test_hotkey_kill_also_leaves_the_window_alone(app):
    a, ctl = app
    hub = a.state.hub
    c = FakeClient()
    assert run(hub, c, "session.start")["payload"]["ok"] and hub.armed
    ctl.kill()                                     # what ctrl+alt+cmd+K does in dofus_control
    assert hub.slot.suspended and ctl.kot[-1] is False and not hub.armed


def test_agent_intent_uses_one_native_click_when_passive_listener_is_live(app):
    """The LLM API must share the dashboard's non-Frida native action path."""
    a, ctl = app
    hub = a.state.hub
    content = ctl.find_window().content
    hub._dialog_ocr_areas = {f"{content.w}x{content.h}@1.00": [[0, 0], [1, 0], [1, 1], [0, 1]]}
    hub._network_status = {"state": "listening", "error": None, "result": {
        "map_id": 42,
        "character": {"hp": 100, "hp_max": 100},
        "groups": [{"entity_id": -8, "cell": 100, "members": []}],
    }}

    async def run_native_action():
        result = hub.execute_agent_intent("attack_monster_group", {"entity_id": -8}, "test native")
        assert result["channel"] == "native_ui"
        await asyncio.sleep(0.35)

    asyncio.run(run_native_action())
    click = ctl.executed[-1]
    assert click["kind"] == "click"
    assert click["cell"] == 100
    assert not hub.action_status_payload()["idle"]
    hub._observe_protocol_payload(0, {**hub._network_status["result"], "fight": {"active": True, "phase": "placement", "fighters": []}})
    assert hub.action_status_payload()["idle"]


def test_agent_native_spell_uses_observed_shortcut_then_target_cell(app):
    a, ctl = app
    hub = a.state.hub
    content = ctl.find_window().content
    hub._dialog_ocr_areas = {f"{content.w}x{content.h}@1.00": [[0, 0], [1, 0], [1, 1], [0, 1]]}
    hub._network_status = {"state": "listening", "error": None, "result": {
        "character": {"entity_id": 1, "cell": 100, "hp": 100, "hp_max": 100},
        "fight": {"active": True, "phase": "turn", "fighters": []},
        "spells": [{"spell_id": 77, "available": True, "name": "Flèche test"}],
        "shortcuts": [{"bar": 0, "slot": 1, "kind": "spell", "spell_id": 77, "name": "Flèche test"}],
    }}

    async def run_native_cast():
        result = hub.execute_agent_intent("cast_spell", {"spell_id": 77, "cell": 101}, "test native")
        assert result["channel"] == "native_ui"
        await asyncio.sleep(0.5)

    asyncio.run(run_native_cast())
    assert ctl.executed[-2]["kind"] == "key"
    assert ctl.executed[-2]["key"] == "é"  # physical second spell key on French AZERTY
    assert ctl.executed[-1]["kind"] == "click"
    assert ctl.executed[-1]["cell"] == 101


def test_agent_native_navigation_uses_the_same_map_key_api_as_dashboard(app, monkeypatch):
    a, ctl = app
    hub = a.state.hub
    hub._network_status = {"state": "listening", "error": None, "result": {
        "map_id": 42, "character": {"cell": 100, "hp": 100, "hp_max": 100},
    }}
    monkeypatch.setattr(hub, "world_route_payload", lambda target: {
        "found": True, "target_map_id": target,
        "execution": {"ready": True, "kind": "map_key",
                      "map_change": {"expected_map_id": 43, "direction": "right"}},
    })

    async def run_native_leg():
        result = hub.execute_agent_intent("navigate_to_map", {"map_id": 99}, "test native")
        assert result["channel"] == "native_ui"
        await asyncio.sleep(0.35)

    asyncio.run(run_native_leg())
    assert ctl.executed[-1]["kind"] == "key"
    assert ctl.executed[-1]["key"] == "m"  # right = the configured M map key
    assert not hub.action_status_payload()["idle"]
    hub._observe_protocol_payload(0, {"map_id": 43, "character": {"cell": 12}})
    assert hub.action_status_payload()["idle"]


def test_agent_native_special_transition_clicks_live_object_not_ground_cell(app, monkeypatch):
    a, ctl = app
    hub = a.state.hub
    monkeypatch.setattr(hub._map_assets, "interactive_mesh_target", lambda map_id, element_id, grid: (300, 250))
    monkeypatch.setattr(hub._map_assets, "interactive_ref", lambda map_id, element_id: {"cell": 274})
    async def allow_test_click(x, y):
        return None
    monkeypatch.setattr(hub, "_validate_allowed_click", allow_test_click)
    hub._network_status = {"state": "listening", "error": None, "result": {
        "map_id": 42, "character": {"cell": 100, "hp": 100, "hp_max": 100},
        "interactives": [{"id": 489326, "cell": 274, "available": True,
                          "skills": [184], "skill_instances": [{"skill_instance_uid": 1}]}],
    }}
    monkeypatch.setattr(hub, "world_route_payload", lambda target: {
        "found": True, "target_map_id": target,
        "steps": [{"from_map_id": 42, "to_map_id": 43, "cell_id": 274, "id": 489326}],
        "execution": {"ready": True, "kind": "transition_interactive",
                      "transition": {"element_id": 489326, "cell": 274, "skill_id": 184},
                      "map_change": {"expected_map_id": 43}},
    })

    async def run_native_leg():
        result = hub.execute_agent_intent("navigate_to_map", {"map_id": 99}, "test door")
        assert result["channel"] == "native_ui"
        await asyncio.sleep(0.35)

    asyncio.run(run_native_leg())
    assert ctl.executed[-1]["kind"] == "click"
    assert ctl.executed[-1]["reason"].startswith("use ")
    assert ctl.executed[-1]["cell"] == 274


def test_quest_interactive_uses_asset_mesh_projection(app, monkeypatch):
    a, ctl = app
    hub = a.state.hub
    hub._network_status = {"state": "listening", "error": None, "result": {
        "map_id": 42, "character": {"cell": 100},
        "interactives": [{"id": 541703, "cell": 270, "available": True}],
    }}
    monkeypatch.setattr(hub._map_assets, "interactive_ref", lambda map_id, element_id: {"cell": 270})
    monkeypatch.setattr(hub._map_assets, "interactive_mesh_target", lambda map_id, element_id, grid: (300, 250))
    async def allow_test_click(x, y):
        return None
    monkeypatch.setattr(hub, "_validate_allowed_click", allow_test_click)
    asyncio.run(hub.use_interactive(541703, 270))
    assert ctl.executed[-1]["kind"] == "click"
    assert ctl.executed[-1]["cell"] == 270
    assert (ctl.executed[-1]["x"], ctl.executed[-1]["y"]) == (300, 250)


@pytest.mark.parametrize("change", [{"state": 1}, {"skill_instances": []}])
def test_resource_depleted_while_locating_sprite_is_not_clicked(app, monkeypatch, change):
    a, ctl = app
    hub = a.state.hub
    resource = {"id": 541703, "cell": 270, "available": True, "resource_id": 289, "state": 0,
                "skill_instances": [{"skill_id": 1, "skill_instance_uid": 2}]}
    hub._network_status = {"state": "listening", "error": None, "result": {
        "map_id": 42, "character": {"cell": 100}, "interactives": [resource]}}
    monkeypatch.setattr(hub._map_assets, "interactive_ref", lambda *_: {"cell": 270})
    def sprite(*_):
        resource.update(change)
        return (300, 250)
    monkeypatch.setattr(hub._map_assets, "interactive_mesh_target", sprite)
    with pytest.raises(ValueError, match="resource became unavailable"):
        asyncio.run(hub.use_interactive(541703, 270))
    assert not ctl.executed


def test_workflow_replans_after_live_validation_rejects_stale_node(app, monkeypatch):
    from dofus_brain.world.goal_runner import AgentGoalRun
    from dofus_brain.world.offline_planning import farming_candidates

    a, ctl = app
    hub = a.state.hub
    account = hub.account_manager.active_account_id
    job = {"target_kind": "resource"}
    run = AgentGoalRun(account, "Mixed", job_kind="supervisor",
                      job_spec={"quest_subgoal": job, "workflow": {"steps": []}})
    resource = {"id": 489050, "cell": 457, "available": True, "resource_id": 289, "state": 0,
                "skill_instances": [{"skill_id": 1, "skill_instance_uid": 2}]}
    replacement = dict(resource, id=489051, cell=458)
    map_id = 154010374
    snapshot = {"map_id": map_id, "interactives": [resource, replacement]}
    selected = farming_candidates(snapshot)["candidates"][0]["element_id"]
    assert selected == 489050
    snapshot["interactives"][0] = dict(resource, skill_instances=[])
    monkeypatch.setattr(hub, "_selected_result", lambda: snapshot)
    monkeypatch.setattr(hub, "action_status_payload", lambda: {"idle": True})
    rechecks = []
    monkeypatch.setattr(hub, "_schedule_farming_recheck", lambda account_id, delay_s: rechecks.append((account_id, delay_s)))
    proposal = {"action": "use_interactive", "args": {"element_id": selected}, "reason": "harvest Blé"}

    assert hub._dispatch_farming_harvest(run, job, map_id, proposal, native=True) is None
    assert run.state == "waiting_confirmation" and run.error is None
    assert rechecks == [(account, .25)] and not ctl.executed
    assert str(selected) in job["deferred_resource_nodes"][str(map_id)]
    assert str(selected) in run.job_spec["deferred_resource_nodes"][str(map_id)]
    assert run.messages[-1]["kind"] == "error"
    assert run.job_spec["harvest_failures"][-1]["element_id"] == 489050
    assert hub._execution(account).trace.payload()["entries"][-1]["category"] == "harvest_failure"
    assert [entry["element_id"] for entry in farming_candidates(snapshot)["candidates"]] == [489051]


def test_depleted_node_resumes_farming_and_chooses_another(app, monkeypatch):
    from types import SimpleNamespace
    from dofus_brain.server import HarvestNodeUnavailable
    from dofus_brain.world.goal_runner import AgentGoalRun
    a, ctl = app
    hub = a.state.hub
    payload = {"map_id": 42, "character": {"entity_id": 1}, "interactives": []}
    monkeypatch.setattr(hub, "_selected_result", lambda: payload)
    monkeypatch.setattr(hub, "_schedule_failure_screenshot", lambda *args, **kwargs: None)
    hub._network_status = {"state": "listening", "result": payload}
    hub._agent_goal_store = SimpleNamespace(save=lambda _: None)
    account = hub.account_manager.active_account_id
    run = AgentGoalRun(account_id=account, goal="Farm wheat", job_kind="farming", state="waiting_confirmation",
                       job_spec={"target_kind": "resource"})
    hub._agent_goals[account] = run
    advanced = []
    async def advance(account_id):
        advanced.append(account_id)
    monkeypatch.setattr(hub, "_advance_agent_goal", advance)
    async def depleted():
        raise HarvestNodeUnavailable("resource became unavailable")
    async def exercise():
        hub.loop = asyncio.get_running_loop()
        hub._queue_native_ui_action("use_interactive", depleted(), "harvest", {"interactive_id": 7, "harvest_item_id": 289})
        await asyncio.sleep(.05)
    asyncio.run(exercise())
    assert run.state == "running" and advanced == [account]
    assert "7" in run.job_spec["deferred_resource_nodes"]["42"]
    assert run.messages[-1]["kind"] == "error"
    assert not ctl.executed


def test_farming_replans_when_transition_is_outside_allowed_area(app, monkeypatch):
    from types import SimpleNamespace
    from dofus_brain.server import OutsideAllowedArea
    from dofus_brain.world.goal_runner import AgentGoalRun

    a, _ = app
    hub = a.state.hub
    payload = {"map_id": 154010883, "character": {"entity_id": 1}, "interactives": []}
    monkeypatch.setattr(hub, "_selected_result", lambda: payload)
    monkeypatch.setattr(hub, "_schedule_failure_screenshot", lambda *args, **kwargs: None)
    hub._network_status = {"state": "listening", "result": payload}
    hub._agent_goal_store = SimpleNamespace(save=lambda _: None)
    account = hub.account_manager.active_account_id
    run = AgentGoalRun(account_id=account, goal="Farm mobs", job_kind="farming", state="waiting_confirmation",
                       job_spec={"target_kind": "monster", "regional_target_map": 241445377})
    hub._agent_goals[account] = run
    advanced = []
    async def advance(account_id):
        advanced.append(account_id)
    monkeypatch.setattr(hub, "_advance_agent_goal", advance)
    async def blocked():
        raise OutsideAllowedArea("target is outside the configured allowed area; no click was sent")
    async def exercise():
        hub.loop = asyncio.get_running_loop()
        hub._queue_native_ui_action("navigate_to_map", blocked(), "route",
                                    {"source_map_id": 154010883, "map_id": 241445377,
                                     "target_map_id": 241445377})
        await asyncio.sleep(.05)
    asyncio.run(exercise())
    assert run.state == "running" and advanced == [account]
    assert "154010883:241445377" in run.job_spec["blocked_farm_transitions"]
    assert "regional_target_map" not in run.job_spec


def test_harvest_ack_received_during_dispatch_is_rechecked_without_new_packet(app, monkeypatch):
    from types import SimpleNamespace
    from dofus_brain.world.goal_runner import AgentGoalRun
    from dofus_brain.world.state import WorldState
    a, _ = app
    hub = a.state.hub
    payload = {"map_id": 42, "character": {"entity_id": 1}, "map_events": []}
    monkeypatch.setattr(hub, "_selected_result", lambda: payload)
    monkeypatch.setattr(hub, "action_status_payload", lambda: {"idle": True})
    hub._network_status = {"state": "listening", "result": payload}
    hub._agent_goal_store = SimpleNamespace(save=lambda _: None)
    account = hub.account_manager.active_account_id
    run = AgentGoalRun(account_id=account, goal="Farm wheat", job_kind="farming", state="waiting_confirmation",
                       job_spec={"target_kind": "resource"})
    hub._agent_goals[account] = run
    advanced = []
    async def advance(account_id):
        advanced.append(account_id)
    monkeypatch.setattr(hub, "_advance_agent_goal", advance)
    async def click():
        payload["map_events"].append({"kind": "interactive_used", "element_id": 7, "actor_id": 1, "offset": 0})
        payload["map_events"].append({"kind": "interactive_ended", "element_id": 7, "offset": 1})
        # Simulate packet processing before native dispatch has finished.
        assert hub._observe_native_pending(account, payload, WorldState.from_scan(payload)) is None
    async def exercise():
        hub.loop = asyncio.get_running_loop()
        hub._queue_native_ui_action("use_interactive", click(), "harvest", {"interactive_id": 7, "harvest_item_id": 289})
        await asyncio.sleep(.05)
    asyncio.run(exercise())
    assert account not in hub._native_pending
    assert run.state == "running" and advanced == [account]


def test_profile_harvest_ack_during_dispatch_resumes_selected_account(app, monkeypatch):
    from types import SimpleNamespace
    from dofus_brain.world.goal_runner import AgentGoalRun
    from dofus_brain.world.state import WorldState
    a, _ = app
    hub = a.state.hub
    payload = {"map_id": 42, "character": {"entity_id": 1}, "map_events": []}
    hub._active_profile_id = "cra"
    hub._profile_observations["cra"] = payload
    hub._profile_sessions = SimpleNamespace(load=lambda _: None)
    monkeypatch.setattr(hub, "_selected_result", lambda: payload)
    monkeypatch.setattr(hub, "action_status_payload", lambda: {"idle": True})
    hub._network_status = {"state": "listening", "result": payload}
    hub._agent_goal_store = SimpleNamespace(save=lambda _: None)
    account = hub.account_manager.active_account_id
    run = AgentGoalRun(account_id=account, goal="Farm wheat", job_kind="farming", state="waiting_confirmation",
                       job_spec={"target_kind": "resource"})
    hub._agent_goals[account] = run
    advanced = []
    async def advance(account_id):
        advanced.append(account_id)
    monkeypatch.setattr(hub, "_advance_agent_goal", advance)
    async def click():
        payload["map_events"].append({"kind": "interactive_used", "element_id": 7, "actor_id": 1, "offset": 0})
        payload["map_events"].append({"kind": "interactive_ended", "element_id": 7, "offset": 1})
        assert hub._observe_profile_native_pending("cra", payload) is None
    async def exercise():
        hub.loop = asyncio.get_running_loop()
        hub._queue_native_ui_action("use_interactive", click(), "harvest", {"interactive_id": 7, "harvest_item_id": 289})
        await asyncio.sleep(.05)
    asyncio.run(exercise())
    assert "cra" not in hub._profile_native_pending
    assert run.state == "running" and advanced == [account]
