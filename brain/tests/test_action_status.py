from dofus_brain.world.combat_execution import CombatExecutor
from dofus_brain.world.dialogue_execution import DialogueExecutor
from dofus_brain.world.interaction_execution import InteractiveExecutor
from dofus_brain.world.inventory_execution import InventoryExecutor
from dofus_brain.world.navigation_execution import NavigationExecutor
from dofus_brain.world.attack_execution import AttackExecutor
from dofus_brain.world.talk_execution import TalkExecutor


def test_executor_statuses_have_one_explicit_idle_shape():
    executors = [DialogueExecutor(), InteractiveExecutor(), NavigationExecutor(), CombatExecutor(), InventoryExecutor(), AttackExecutor(), TalkExecutor()]
    assert all(executor.status() == {"state": "idle"} for executor in executors)


def test_native_cast_waits_for_full_spell_sequence_after_push_effects():
    from dofus_brain.server import Hub, NativePendingAction
    from dofus_brain.world.state import WorldState

    pending = NativePendingAction("fight_cast", {"fight_action": "cast", "source_id": 10, "cast_spell_id": 32470},
                                  {"dialog": None, "fight_events": 0, "fight_last_offset": 100})
    state = WorldState.empty()
    cast = {"offset": 101, "kind": "spell_cast", "source_id": 10, "spell_id": 32470}
    assert not Hub._native_pending_transition(pending, {"fight_events": [cast]}, state)
    end = {"offset": 103, "kind": "sequence_end", "author_id": 10, "sequence_type": None}
    assert not Hub._native_pending_transition(pending, {"fight_events": [end]}, state)
    assert not Hub._native_pending_transition(pending, {"fight_events": [{**cast, "spell_id": 32437}, end]}, state)
    assert Hub._native_pending_transition(pending, {"fight_events": [cast, end]}, state)


def test_native_cast_accepts_a_trigger_only_after_the_matching_outbound_request():
    from dofus_brain.server import Hub, NativePendingAction
    from dofus_brain.world.state import WorldState

    pending = NativePendingAction("fight_cast", {"fight_action": "cast", "source_id": 10,
                                                "cast_spell_id": 32474, "cast_cell": 241},
                                  {"dialog": None, "fight_last_offset": 100, "cast_request_offset": 20})
    state = WorldState.empty()
    events = [{"offset": 101, "kind": "spell_effect_trigger", "source_id": 10,
               "spell_id": 32474, "destination_cell": 241},
              {"offset": 103, "kind": "sequence_end", "author_id": 10, "sequence_type": 0}]
    assert not Hub._native_pending_transition(pending, {"fight_events": events}, state)
    request = {"offset": 21, "spell_id": 32474, "cell": 241}
    assert Hub._native_pending_transition(pending, {"fight_events": events, "fight_cast_requests": [request]}, state)
    assert not Hub._native_pending_transition(pending, {"fight_events": events,
                                                       "fight_cast_requests": [{**request, "cell": 242}]}, state)
    receipts = []
    pending.confirm_cast = receipts.append
    Hub._record_native_cast_receipt(pending, {"fight_events": events})
    assert not receipts
    Hub._record_native_cast_receipt(pending, {"fight_events": events, "fight_cast_requests": [request]})
    assert receipts == [events[0]]


def test_unsubmitted_cast_replans_only_with_the_same_live_turn_and_no_new_request():
    from types import SimpleNamespace

    from dofus_brain.server import Hub, NativeAutoFight, NativePendingAction

    scheduled = []
    snapshot = {"flow": {"client_port": 4321}, "fight": {"active": True, "phase": "turn", "turn": 4, "actor_id": 10},
                "fight_cast_requests": [{"offset": 61}]}
    hub = SimpleNamespace(_auto_fight=NativeAutoFight(enabled=True, turn_token=(4, 10)),
                          _network_status={"state": "listening"}, _selected_result=lambda: snapshot,
                          _native_pending_evidence=Hub._native_pending_evidence,
                          _combat_debug=SimpleNamespace(record=lambda *_: None),
                          bus=SimpleNamespace(log=lambda *_: None), _schedule_auto_fight=object(),
                          loop=SimpleNamespace(call_soon=scheduled.append))
    pending = NativePendingAction("fight_cast", {"fight_action": "cast", "cast_spell_id": 32470,
                                  "cast_name": "Tir de Repli", "cast_cell": 325, "source_id": 10},
                                  {"fight_turn": 4, "fight_actor_id": 10, "client_port": 4321, "cast_request_offset": 60,
                                   "dialog": None, "fight_last_offset": 100},
                                  confirm_cast=lambda: None, dispatch_finished_at=0)

    assert not Hub._recover_unsubmitted_fight_cast(hub, pending)
    snapshot["fight_cast_requests"][-1]["offset"] = 60
    assert Hub._recover_unsubmitted_fight_cast(hub, pending)
    assert hub._auto_fight.missed_casts == {("Tir de Repli", 325)}
    assert scheduled == [hub._schedule_auto_fight]


def test_unsubmitted_move_refunds_only_its_reservation_and_excludes_the_destination():
    from types import SimpleNamespace

    from dofus_brain.server import Hub, NativeAutoFight, NativePendingAction

    pending = NativePendingAction("fight_move", {"fight_action": "move", "actor_id": -1, "cell": 368},
                                  {"fight_turn": 38, "client_port": 4321, "movement_request_offset": 61,
                                   "fighter_cells": {"-1": 398}, "pm_spent": 1, "last_action_was_move": False},
                                  dispatch_finished_at=1)
    fighter = {"id": -1, "cell": 398}
    snapshot = {"flow": {"client_port": 4321}, "movement_request_offset": 61,
                "fight": {"active": True, "phase": "turn", "turn": 38, "actor_id": -1, "fighters": [fighter]}}
    session = SimpleNamespace(pm_spent=3, turn_start_pm=4, last_action_was_move=True)
    auto = NativeAutoFight(enabled=True, turn_token=(38, -1), session=session)
    records = []
    hub = SimpleNamespace(_auto_fight=auto, _selected_result=lambda: snapshot,
                          _network_status={"state": "listening"},
                          _combat_debug=SimpleNamespace(record=lambda _, row: records.append(row)),
                          bus=SimpleNamespace(log=lambda *_: None),
                          _schedule_auto_fight=lambda: None, _send_network=lambda: None)

    assert Hub._recover_unconfirmed_fight_move(hub, pending)
    assert (session.pm_spent, session.last_action_was_move, auto.missed_moves) == (1, False, {368})
    assert records[-1]["status"] == "not_submitted"

    for offset, cell in [(62, 398), (None, 398), (61, 384)]:
        snapshot["movement_request_offset"], fighter["cell"] = offset, cell
        session.pm_spent, session.last_action_was_move = 3, True
        auto.missed_moves.clear()
        assert Hub._recover_unconfirmed_fight_move(hub, pending)
        assert session.pm_spent >= session.turn_start_pm and not auto.missed_moves
        assert records[-1]["status"] == "unconfirmed"

    snapshot["flow"]["client_port"] = 4322
    assert not Hub._recover_unconfirmed_fight_move(hub, pending)


def test_end_turn_confirms_when_complete_cycle_arrives_in_one_update():
    from dofus_brain.server import Hub, NativePendingAction
    from dofus_brain.world.state import WorldState

    pending = NativePendingAction("fight_end_turn", {"fight_action": "end_turn"},
                                  {"dialog": None, "fight_actor_id": 10, "fight_turn": 15,
                                   "fight_last_offset": 100})
    state = WorldState.empty()
    state.fight_phase, state.fight_actor_id, state.fight_turn = "turn", 10, 15
    assert not Hub._native_pending_transition(pending, {"fight_events": [
        {"offset": 99, "kind": "turn_end", "actor_id": 10},
        {"offset": 101, "kind": "turn_end", "actor_id": -1}]}, state)
    events = [{"offset": 101, "kind": "turn_end", "actor_id": 10},
              {"offset": 102, "kind": "turn_marker", "actor_id": -1},
              {"offset": 103, "kind": "turn_marker", "actor_id": 10}]
    assert Hub._native_pending_transition(pending, {"fight_events": events}, state)
    state.fight_turn = 18
    assert Hub._native_pending_transition(pending, {"fight_events": []}, state)


def test_unconfirmed_cast_is_released_when_live_turn_advances():
    from dofus_brain.server import Hub, NativePendingAction
    from dofus_brain.world.state import WorldState

    pending = NativePendingAction("fight_cast", {"fight_action": "cast"}, {"fight_turn": 12})
    state = WorldState.empty()
    state.fight_turn = 12
    assert not Hub._native_fight_action_turn_expired(pending, state)
    state.fight_turn = 15
    assert Hub._native_fight_action_turn_expired(pending, state)


def test_moved_pack_is_replanned_only_after_approach_reaches_old_cell():
    from dofus_brain.server import Hub, NativePendingAction
    from dofus_brain.world.state import WorldState

    pending = NativePendingAction("attack_monster_group",
                                  {"group_id": -20002, "target_cell": 430, "map_id_at_attack": 123},
                                  {"map_last_offset": 99})
    payload = {"map_id": 123, "character": {"entity_id": 10}, "map_events": [
        {"offset": 100, "kind": "map_snapshot", "actors": [
            {"entity_id": -20002, "kind": "monster_group", "cell": 376},
            {"entity_id": 10, "kind": "player", "cell": 410},
        ]},
        {"offset": 101, "kind": "movement", "actor_id": 10, "end_cell": 430},
    ]}
    assert Hub._attack_target_moved(pending, payload, WorldState.from_scan(payload))
    payload["map_events"][-1]["offset"] = 98
    assert not Hub._attack_target_moved(pending, payload, WorldState.from_scan(payload))


def test_attack_retry_recognizes_confirmed_walk_without_combat():
    from dofus_brain.server import Hub, NativePendingAction

    pending = NativePendingAction("attack_monster_group",
                                  {"group_id": -20, "target_cell": 339, "map_id_at_attack": 123},
                                  {"map_last_offset": 80, "client_port": 9000})
    pack = {"entity_id": -20, "cell": 339}
    result = {"map_id": 123, "character": {"entity_id": 10, "cell": 339}, "groups": [pack],
              "flow": {"client_port": 9000}, "fight": {"active": False}, "map_events": [
                  {"kind": "movement", "actor_id": 10, "end_cell": 339, "offset": 81},
              ]}
    assert Hub._attack_click_only_walked(pending, result)
    assert not Hub._attack_click_only_walked(pending, {**result, "fight": {"active": True}})
    assert not Hub._attack_click_only_walked(pending, {**result, "map_events": []})
    pack["cell"] = 340
    assert not Hub._attack_click_only_walked(pending, result)


def test_hunt_is_only_counted_after_confirmed_combat():
    from types import SimpleNamespace
    from dofus_brain.server import Hub
    from dofus_brain.world.goal_runner import AgentGoalRun

    run = AgentGoalRun(0, "farm mobs", job_kind="farming", job_spec={
        "pending_hunt": {"entity_id": -20002, "map_id": 123, "signature": "pack", "replans": 1},
    })
    hub = object.__new__(Hub)
    saved = []
    hub._agent_goal_store = SimpleNamespace(save=lambda goal: saved.append(goal))
    assert not run.job_spec.get("map_memory")
    hub._commit_pending_hunt(run)
    hunt = run.job_spec["map_memory"]["123"]["hunt"]
    assert hunt["fought_entity_ids"] == [-20002]
    assert hunt["fought_signatures"] == ["pack"]
    assert "pending_hunt" not in run.job_spec and saved == [run]


def test_fight_after_map_change_does_not_consume_original_pack():
    from types import SimpleNamespace
    from dofus_brain.server import Hub, NativePendingAction
    from dofus_brain.world.goal_runner import AgentGoalRun
    from dofus_brain.world.state import WorldState

    hub = object.__new__(Hub)
    hub._agent_goal_store = SimpleNamespace(save=lambda _: None)
    selection = {"entity_id": -20, "map_id": 123, "signature": "old pack", "source_map_offset": 100}
    run = AgentGoalRun(0, "farm mobs", job_kind="farming",
                       job_spec={"target_kind": "monster", "pending_hunt": selection})
    result = {"map_id": 456, "character": {"entity_id": 10},
              "map_events": [{"kind": "map_snapshot", "map_id": 456, "offset": 101}]}
    pending = NativePendingAction("attack_monster_group",
                                  {"group_id": -20, "target_cell": 430, "map_id_at_attack": 123},
                                  {"map_last_offset": 100})
    assert Hub._attack_target_moved(pending, result, WorldState.from_scan(result))
    hub._commit_pending_hunt(run, result)
    assert not run.job_spec.get("map_memory")
    assert run.job_spec["active_farm_fight"]["map_id"] == 456
    assert run.job_spec["active_farm_fight"]["entity_id"] is None


def test_two_live_packs_with_same_composition_are_distinct():
    from dofus_brain.server import Hub
    hub = object.__new__(Hub)
    job = {"map_memory": {"123": {"hunt": {"fight_budget": 3, "fought_entity_ids": [-1],
                                                "fought_signatures": ["same"]}}}}
    pack, reason = hub._choose_hunt_pack(job, {"map_id": 123, "character": {"level": 6}}, [
        {"entity_id": -2, "cell": 200, "signature": "same", "total_level": 6},
    ])
    assert reason is None and pack["entity_id"] == -2


def test_farming_prefers_pack_nearest_explicit_target_within_the_updated_ceiling():
    from dofus_brain.server import Hub
    hub = object.__new__(Hub)
    job = {"target_kind": "monster", "preferred_total_level": 174,
           "user_max_total_level": 174, "min_pack_size": 2, "max_pack_size": 4}
    result = {"map_id": 123, "character": {"level": 87, "cell": 100}}
    packs = [{"entity_id": -1, "cell": 101, "members": 4, "total_level": 150},
             {"entity_id": -2, "cell": 110, "members": 2, "total_level": 170},
             {"entity_id": -3, "cell": 112, "members": 3, "total_level": 174},
             {"entity_id": -4, "cell": 120, "members": 4, "total_level": 175}]
    assert hub._choose_hunt_pack(job, result, packs) == (packs[2], None)
    job["user_max_total_level"] = 169
    assert hub._choose_hunt_pack(job, result, packs) == (packs[0], None)


def test_monster_farming_prefers_biggest_safe_pack_in_any_region():
    from dofus_brain.server import Hub
    hub = object.__new__(Hub)
    job = {"target_kind": "monster", "region": "Astrub", "map_memory": {"123": {"hunt": {"fight_budget": 3, "fought_entity_ids": []}}}}
    result = {"map_id": 123, "character": {"level": 30, "cell": 100}}
    candidates = [{"entity_id": -1, "cell": 101, "members": 2, "total_level": 6},
                  {"entity_id": -2, "cell": 110, "members": 4, "total_level": 12},
                  {"entity_id": -3, "cell": 120, "members": 6, "total_level": 18}]
    pack, reason = hub._choose_hunt_pack(job, result, candidates)
    assert reason is None and pack["entity_id"] == -3
    pack, reason = hub._choose_hunt_pack(job, result, candidates[:1])
    assert pack is None and "at least 3" in reason
    pack, reason = hub._choose_hunt_pack(job, result, [{"entity_id": -4, "cell": 115, "members": 3, "total_level": 9}])
    assert reason is None and pack["entity_id"] == -4


def test_quest_drop_hunt_prefers_a_level_band_with_easier_fallbacks():
    from dofus_brain.server import Hub

    hub = object.__new__(Hub)
    job = {"target_kind": "monster", "source": "quest delivery", "item_id": 18470, "min_pack_size": 1}
    result = {"map_id": 123, "character": {"level": 75, "cell": 400}}
    solo = {"entity_id": -1, "cell": 399, "members": 1, "total_level": 50}
    pair = {"entity_id": -2, "cell": 398, "members": 2, "total_level": 75}
    harder_pair = {"entity_id": -3, "cell": 401, "members": 2, "total_level": 96, "signature": "harder"}
    assert hub._choose_hunt_pack(job, result, [solo, pair, harder_pair]) == (pair, None)
    assert hub._choose_hunt_pack(job, result, [solo, harder_pair]) == (solo, None)
    chosen, reason = hub._choose_hunt_pack(job, result, [harder_pair])
    assert chosen is None and "above the preferred range" in reason
    job["drop_matchups"] = {"harder": 92}
    assert hub._choose_hunt_pack(job, result, [harder_pair]) == (harder_pair, None)
    chosen, reason = hub._choose_hunt_pack(job, result, [{**harder_pair, "total_level": 98}])
    assert chosen is None and "above the preferred range" in reason
    job["drop_matchups"]["harder"] = "defeat"
    chosen, reason = hub._choose_hunt_pack(job, result, [harder_pair])
    assert chosen is None and "confirmed defeat" in reason


def test_hunt_skips_a_larger_pack_on_a_disconnected_ledge():
    from dofus_brain.server import Hub

    hub = object.__new__(Hub)
    job = {"target_kind": "monster", "min_pack_size": 1}
    result = {"map_id": 123, "character": {"level": 30, "cell": 441},
              "terrain": {"map_id": 123, "walkable_cells": [440, 441, 442, 189, 190]}}
    reachable = {"entity_id": -1, "cell": 442, "members": 1, "total_level": 12}
    ledge = {"entity_id": -2, "cell": 189, "members": 4, "total_level": 40}
    assert hub._choose_hunt_pack(job, result, [reachable, ledge])[0] == reachable
    chosen, reason = hub._choose_hunt_pack(job, result, [ledge])
    assert chosen is None and "walkable section" in reason


def test_progression_pack_cap_excludes_larger_packs():
    from dofus_brain.server import Hub
    hub = object.__new__(Hub)
    job = {"target_kind": "monster", "min_pack_size": 1, "max_pack_size": 2,
           "map_memory": {"123": {"hunt": {"fight_budget": 3, "fought_entity_ids": []}}}}
    candidates = [{"entity_id": -1, "cell": 101, "members": 2, "total_level": 6},
                  {"entity_id": -2, "cell": 110, "members": 4, "total_level": 12}]
    pack, reason = hub._choose_hunt_pack(job, {"map_id": 123, "character": {"level": 10}}, candidates)
    assert reason is None and pack["entity_id"] == -1


def test_named_target_only_requires_complete_matching_pack():
    from dofus_brain.server import Hub
    hub = object.__new__(Hub)
    job = {"target_kind": "monster", "monster": "Berger Porkass", "target_only_packs": True,
           "min_pack_size": 1, "max_pack_size": 2, "user_max_total_level": 110, "map_memory": {}}
    result = {"map_id": 123, "character": {"level": 53}, "groups": [
        {"entity_id": -1, "members": [{"name": "Berger Porkass"}, {"name": "Berger Porkass"}]},
        {"entity_id": -2, "members": [{"name": "Berger Porkass"}, {"name": "Cavalier Porkass"}]},
        {"entity_id": -3, "members": [{"name": "Berger Porkass"}]},
    ]}
    pairs = [{"entity_id": n, "cell": 100-n, "members": 2, "total_level": 100} for n in (-1, -2, -3)]
    pack, reason = hub._choose_hunt_pack(job, result, pairs)
    assert reason is None and pack["entity_id"] == -1
    pack, reason = hub._choose_hunt_pack(job, result, pairs[1:])
    assert pack is None and "allowed monsters" in reason
    job["solo_alternative_monsters"] = ["Cavalier Porkass"]
    result["groups"].extend([
        {"entity_id": -4, "members": [{"name": "Cavalier Porkass"}]},
        {"entity_id": -5, "members": [{"name": "Cavalier Porkass"}, {"name": "Cavalier Porkass"}]},
    ])
    solo = {"entity_id": -4, "cell": 104, "members": 1, "total_level": 48}
    double = {"entity_id": -5, "cell": 105, "members": 2, "total_level": 96}
    pack, reason = hub._choose_hunt_pack(job, result, [*pairs[1:], solo, double])
    assert reason is None and pack == solo


def test_world_updates_do_not_cancel_pending_fight_handoff():
    from types import SimpleNamespace
    from dofus_brain.server import Hub
    hub = object.__new__(Hub)
    hub._active_profile_id = "one"
    hub._auto_fight_after_agent_engage = True
    hub._auto_fight_handoff_profile = "one"
    hub._auto_fight = SimpleNamespace(enabled=False)
    hub.account_manager = SimpleNamespace(active_account_id=0)
    hub._agent_goals = {}
    hub._agent_fight_handoffs = set()
    hub._observe_auto_fight_turn("one", {"fight": {"active": False}})
    assert hub._auto_fight_after_agent_engage
    # A fight on another profile must not start the selected one.
    hub._observe_auto_fight_turn("two", {"fight": {"active": True, "phase": "placement"}})
    assert hub._auto_fight_after_agent_engage


def test_auto_fight_is_account_scoped_and_arming_is_idempotent():
    import asyncio
    from types import SimpleNamespace
    from dofus_brain.server import Hub, NativeAutoFight

    hub = object.__new__(Hub)
    hub._auto_fight = NativeAutoFight(True, status="arming")
    hub._active_profile_id = "two"
    hub._auto_fight_owner_profile = "one"
    hub._auto_fight_owner_account = 1
    hub.account_manager = SimpleNamespace(active_account_id=2)
    updates = []
    hub._send_network = lambda: updates.append(hub._auto_fight.detail)
    asyncio.run(hub._advance_auto_fight())
    assert hub._auto_fight.enabled
    assert hub._auto_fight.detail == "select the profile that started this fight"
    import pytest
    with pytest.raises(ValueError, match="another profile"):
        asyncio.run(hub.start_auto_fight())
    # Seeing the start edge twice must not send Prêt twice or reset state.
    hub._active_profile_id = "one"
    hub.account_manager.active_account_id = 1
    result = asyncio.run(hub.start_auto_fight())
    assert result["enabled"] and hub._auto_fight.status == "waiting"
def test_interactive_ack_requires_fresh_matching_event_after_dispatch():
    from types import SimpleNamespace
    from dofus_brain.server import Hub, NativePendingAction
    from dofus_brain.world.state import WorldState
    state = WorldState.empty()
    state.character["entity_id"] = 42
    pending = NativePendingAction("use_interactive", {"interactive_id": 489704},
                                  {"dialog": None, "fight_events": 0, "fight_last_offset": -1,
                                   "map_last_offset": 100, "fight_actor_id": None})
    pending.dispatch_task = SimpleNamespace(done=lambda: False)
    exact = {"kind": "interactive_used", "offset": 101, "element_id": 489704, "actor_id": 42}
    assert not Hub._native_pending_transition(pending, {"map_events": [exact]}, state)
    pending.dispatch_task = SimpleNamespace(done=lambda: True)
    stale = {**exact, "offset": 99}
    other = {**exact, "element_id": 489701}
    other_actor = {**exact, "actor_id": 43}
    assert not Hub._native_pending_transition(pending, {"map_events": [stale, other, other_actor]}, state)
    assert Hub._native_pending_transition(pending, {"map_events": [exact]}, state)
    update = {"kind": "stated_update", "offset": 102, "elements": [{"id": 489704}]}
    assert Hub._native_pending_transition(pending, {"map_events": [update]}, state)


def test_navigation_to_same_map_requires_a_new_map_snapshot():
    from dofus_brain.server import Hub, NativePendingAction
    from dofus_brain.world.state import WorldState
    state = WorldState.empty()
    state.map_id = 10
    pending = NativePendingAction("navigate_to_map", {"map_id": 10},
        {"map_id": 10, "map_last_offset": 100, "dialog": None, "fight_events": 0})
    assert not Hub._native_pending_transition(pending, {"map_events": []}, state)
    assert not Hub._native_pending_transition(pending, {"map_events": [
        {"kind": "map_snapshot", "map_id": 10, "offset": 100}]}, state)
    assert not Hub._native_pending_transition(pending, {"map_events": [
        {"kind": "map_snapshot", "map_id": 11, "offset": 101}]}, state)
    assert Hub._native_pending_transition(pending, {"map_events": [
        {"kind": "map_snapshot", "map_id": 10, "offset": 101}]}, state)


def test_harvest_waits_for_its_end_not_start_or_node_update():
    from dofus_brain.server import Hub, NativePendingAction
    from dofus_brain.world.state import WorldState
    state = WorldState.empty()
    pending = NativePendingAction("use_interactive", {"interactive_id": 489701, "harvest_item_id": 421},
                                  {"fight_last_offset": -1, "map_last_offset": 100})
    updates = [{"offset": 101, "kind": "stated_update", "elements": [{"id": 489701}]},
               {"offset": 102, "kind": "interactive_used", "element_id": 489701, "actor_id": 42}]
    base = {"character": {"entity_id": 42}, "map_events": updates}
    assert not Hub._native_pending_transition(pending, base, state)
    assert not Hub._native_pending_transition(pending, {**base, "map_events": updates + [
        {"offset": 103, "kind": "interactive_ended", "element_id": 42}]}, state)
    assert Hub._native_pending_transition(pending, {**base, "map_events": updates + [
        {"offset": 104, "kind": "interactive_ended", "element_id": 489701}]}, state)
    assert not Hub._native_pending_transition(pending, {"character": {"entity_id": 43}, "map_events": updates + [
        {"offset": 104, "kind": "interactive_ended", "element_id": 489701}]}, state)


def test_harvest_receipt_must_be_fresh_and_match_item_map_character_and_flow():
    from dofus_brain.server import Hub, NativePendingAction
    from dofus_brain.world.state import WorldState

    pending = NativePendingAction("use_interactive", {"interactive_id": 489701, "harvest_item_id": 421},
                                  {"map_id": 10, "client_port": 9000, "character_id": 42,
                                   "profession_last_offset": 100})
    receipt = {"kind": "gather", "offset": 101, "item_id": 421, "quantity": 3}
    payload = {"map_id": 10, "flow": {"client_port": 9000}, "character": {"entity_id": 42},
               "profession_events": [receipt]}
    for changed in (
        {"map_id": 11},
        {"flow": {"client_port": 9001}},
        {"character": {"entity_id": 43}},
        {"profession_events": [{**receipt, "item_id": 422}, {**receipt, "offset": 100}]},
    ):
        stale = {**payload, **changed}
        assert not Hub._native_pending_transition(pending, stale, WorldState.from_scan(stale))
    assert Hub._native_pending_transition(pending, payload, WorldState.from_scan(payload))


def test_harvest_inventory_gain_confirms_only_after_our_matching_start():
    from dofus_brain.server import Hub, NativePendingAction
    from dofus_brain.world.state import WorldState
    pending = NativePendingAction("use_interactive", {"interactive_id": 537829, "harvest_item_id": 1782},
                                  {"fight_last_offset": -1, "map_last_offset": 100,
                                   "inventory_quantities": {"1782": 3}})
    state = WorldState.empty()
    payload = {"character": {"entity_id": 42}, "inventory": {"observed": True, "objects": [{"gid": 1782, "quantity": 5}]}, "map_events": []}
    assert not Hub._native_pending_transition(pending, payload, state)
    payload["map_events"] = [{"offset": 101, "kind": "interactive_used", "element_id": 537829, "actor_id": 42}]
    assert Hub._native_pending_transition(pending, payload, state)


def test_harvest_rejection_requires_fresh_matching_element():
    from dofus_brain.server import Hub, NativePendingAction
    pending = NativePendingAction("use_interactive", {"interactive_id": 7, "harvest_item_id": 289},
                                  {"map_last_offset": 100})
    event = {"kind": "interactive_error", "element_id": 7, "offset": 101}
    assert Hub._harvest_rejected(pending, {"map_events": [event]})
    assert not Hub._harvest_rejected(pending, {"map_events": [{**event, "offset": 100}]})
    assert not Hub._harvest_rejected(pending, {"map_events": [{**event, "element_id": 8}]})


def test_harvest_start_gets_separate_bounded_completion_window(monkeypatch):
    from dofus_brain.server import Hub, NativePendingAction
    import dofus_brain.server as server
    pending = NativePendingAction("use_interactive", {"interactive_id": 7, "harvest_item_id": 289},
                                  {"map_last_offset": 100}, started_at=100.0)
    payload = {"character": {"entity_id": 42}, "map_events": [
        {"kind": "interactive_used", "element_id": 7, "actor_id": 42, "offset": 101}]}
    monkeypatch.setattr(server.time, "monotonic", lambda: 119.0)
    Hub._note_harvest_start(pending, payload)
    assert not Hub._native_pending_expired(pending, 120.0)
    assert not Hub._native_pending_expired(pending, 138.9)
    monkeypatch.setattr(server.time, "monotonic", lambda: 138.0)
    Hub._note_harvest_start(pending, payload)  # Replayed event must not extend forever.
    assert Hub._native_pending_expired(pending, 139.0)


def test_harvest_miss_expires_quickly_but_own_approach_extends_it(monkeypatch):
    import dofus_brain.server as server
    from dofus_brain.server import Hub, NativePendingAction

    pending = NativePendingAction("use_interactive", {"interactive_id": 7, "harvest_item_id": 289},
                                  {"map_id": 12, "map_last_offset": 100}, started_at=100.0)
    assert Hub._native_pending_expired(pending, 106.0)
    movement = {"kind": "movement", "actor_id": 42, "offset": 101, "path_cells": [14, 28, 42, 56, 70, 84]}
    payload = {"map_id": 12, "character": {"entity_id": 42}, "map_events": [movement]}
    monkeypatch.setattr(server.time, "monotonic", lambda: 104.0)
    Hub._note_harvest_start(pending, {**payload, "character": {"entity_id": 99}})
    assert Hub._native_pending_expired(pending, 106.0)
    Hub._note_harvest_start(pending, payload)
    assert not Hub._native_pending_expired(pending, 106.0)
    deadline = pending.harvest_approach_until
    monkeypatch.setattr(server.time, "monotonic", lambda: 107.0)
    Hub._note_harvest_start(pending, payload)
    assert pending.harvest_approach_until == deadline
    assert Hub._native_pending_expired(pending, 116.0)


def test_recipe_ocr_dispatch_has_separate_bounded_timeout():
    from types import SimpleNamespace
    from dofus_brain.server import Hub, NativePendingAction
    pending = NativePendingAction("craft_select_recipe", {}, {}, started_at=100.0)
    pending.dispatch_task = SimpleNamespace(done=lambda: False)
    assert not Hub._native_pending_expired(pending, 120.0)
    assert Hub._native_pending_expired(pending, 175.0)
    pending.dispatch_task = SimpleNamespace(done=lambda: True)
    pending.started_at = 160.0
    assert not Hub._native_pending_expired(pending, 179.9)
    assert Hub._native_pending_expired(pending, 180.0)


def test_all_native_actions_have_bounded_dispatch_before_confirmation():
    from types import SimpleNamespace
    from dofus_brain.server import Hub, NativePendingAction
    pending = NativePendingAction("talk_to_npc", {}, {}, started_at=100.0)
    pending.dispatch_task = SimpleNamespace(done=lambda: False)
    assert not Hub._native_pending_expired(pending, 120.0)
    assert Hub._native_pending_expired(pending, 175.0)
    pending.action = "fight_move"
    assert not Hub._native_pending_expired(pending, 129.9)
    assert Hub._native_pending_expired(pending, 130.0)

def test_unconfirmed_combat_move_replans_without_movement_only_on_same_live_turn():
    from types import SimpleNamespace
    from dofus_brain.server import Hub, NativeAutoFight, NativePendingAction
    hub = object.__new__(Hub)
    session = SimpleNamespace(pm_spent=1, turn_start_pm=4, last_action_was_move=False)
    hub._auto_fight = NativeAutoFight(enabled=True, session=session, turn_token=(7, 42))
    hub._network_status = {"state": "listening"}
    fight = {"active": True, "phase": "turn", "actor_id": 42, "turn": 7}
    hub._selected_result = lambda: {"fight": fight, "flow": {"client_port": 4321}}
    hub._combat_debug = SimpleNamespace(record=lambda *args: None)
    hub.bus = SimpleNamespace(log=lambda *args: None)
    called = []
    hub._schedule_auto_fight = lambda: called.append(True)
    hub._send_network = lambda: None
    pending = NativePendingAction("fight_move", {"actor_id": 42, "cell": 258},
                                  {"fight_turn": 7, "client_port": 4321})
    assert hub._recover_unconfirmed_fight_move(pending)
    assert session.pm_spent >= 4 and session.last_action_was_move and called
    fight["turn"] = 8
    assert not hub._recover_unconfirmed_fight_move(pending)

def test_travel_actor_confirms_destination_or_dialogue_without_inventing_result():
    from dofus_brain.server import Hub, NativePendingAction
    from dofus_brain.world.state import WorldState
    pending = NativePendingAction("travel_actor", {"map_id": 200, "dialog": "open"},
        {"map_id": 100, "dialog": None, "fight_last_offset": -1, "map_last_offset": -1,
         "fight_events": 0, "pa": None})
    state = WorldState.empty()
    state.map_id = 100
    assert not Hub._native_pending_transition(pending, {}, state)
    state.map_id = 200
    assert Hub._native_pending_transition(pending, {}, state)
    state.map_id = 100
    state.dialog = {"message_id": 1}
    assert Hub._native_pending_transition(pending, {}, state)


def test_family_farming_accepts_large_all_piou_packs_and_rejects_mixed_species():
    from dofus_brain.server import Hub
    from dofus_brain.world.offline_planning import pack_assessment

    hub = object.__new__(Hub)
    job = {"target_kind": "monster", "target_only_packs": True, "target_match": "family",
           "monster": "Piou", "min_pack_size": 5}
    character = {"level": 15, "hp": 100, "hp_max": 100}
    group = {"entity_id": -1, "cell": 55, "members": [{"name": "Piou Vert", "level": 15}] * 8}
    mixed = {"entity_id": -2, "cell": 56, "members": group["members"][:-1] + [{"name": "Tofu", "level": 15}]}
    small = {"entity_id": -3, "cell": 57, "members": group["members"][:4]}
    result = {"map_id": 123, "character": character, "groups": [group, mixed, small]}
    assessed = [pack_assessment(character, pack, limit_group_level=False) for pack in result["groups"]]
    assert pack_assessment(character, group)["risk"] == "high_risk"
    assert assessed[0]["risk"] != "high_risk" and assessed[0]["fight_ready"]
    assert hub._choose_hunt_pack(job, result, assessed)[0]["entity_id"] == -1
    assert hub._choose_hunt_pack(job, result, assessed[1:])[0] is None


def test_farming_prefers_visible_priority_monsters_even_in_smaller_packs():
    from dofus_brain.server import Hub
    from dofus_brain.world.offline_planning import pack_assessment

    hub = object.__new__(Hub)
    job = {"target_kind": "monster", "min_pack_size": 4, "priority_monsters": ["Rose Obscure"]}
    character = {"level": 81, "hp": 100, "hp_max": 100}
    groups = [
        {"entity_id": -1, "cell": 55, "members": [{"name": "Rose Obscure", "level": 23}]},
        {"entity_id": -2, "cell": 56, "members": [{"name": "Tournesol Sauvage", "level": 16}] * 6},
        {"entity_id": -3, "cell": 57, "members": [{"name": "Rose Démoniaque", "level": 16}]},
    ]
    result = {"map_id": 123, "character": character, "groups": groups}
    assessed = [pack_assessment(character, group) for group in groups]
    assert hub._choose_hunt_pack(job, result, assessed)[0]["entity_id"] == -1
    assert hub._choose_hunt_pack(job, result, assessed[1:])[0]["entity_id"] == -2
    assert hub._choose_hunt_pack(job, result, assessed[2:])[0] is None


def test_quest_travel_logs_one_confirmation_at_the_final_destination():
    from types import SimpleNamespace
    from dofus_brain.server import Hub, NativePendingAction
    from dofus_brain.world.goal_runner import AgentGoalRun

    hub = object.__new__(Hub)
    run = AgentGoalRun(0, "Complete quests", job_kind="questing")
    hub._agent_goals = {0: run}
    hub._agent_goal_store = SimpleNamespace(save=lambda run: None)
    hub.agent_goal_payload = lambda account: {}
    hub.broadcast = lambda *args: None
    pending = NativePendingAction("navigate_to_map", {"map_id": 2, "target_map_id": 3}, {},
                                  quest_timeline=(run, "Go to [3, 5]"))
    hub._record_quest_action_confirmation(0, pending)
    assert run.confirmed_quest_actions == []
    pending.expected["map_id"] = 3
    hub._record_quest_action_confirmation(0, pending)
    assert [row["label"] for row in run.confirmed_quest_actions] == ["Go to [3, 5]"]
