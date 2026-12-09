from dofus_brain.world.health_regeneration import HealthRegeneration


def snapshot(events, *, hp=146, port=100, fight=False):
    return {"profile_id": "cra1", "flow": {"client_port": port, "first_seen_order": 1},
            "character": {"entity_id": 77, "hp": hp, "hp_max": 163},
            "fight": {"active": fight}, "protocol_events": events}


def event(alias, offset, rate=None):
    return {"alias": alias, "offset": offset, "scalar_fields": {"1": [rate]} if rate is not None else {}}


def test_live_server_regeneration_updates_and_caps_health():
    tracker = HealthRegeneration()
    snap = snapshot([event("jwp", 1), event("krg", 2), event("kqw", 3, 5)])
    assert tracker.apply(snap, now=10)["character"]["hp"] == 146
    assert tracker.apply(snap, now=11)["character"]["hp"] == 148
    assert tracker.apply(snap, now=20)["character"]["hp"] == 163
    assert snap["character"]["hp"] == 146


def test_real_packet_order_regeneration_then_characteristics():
    tracker = HealthRegeneration()
    snap = snapshot([event("jwp", 1), event("kqw", 2, 5), event("krg", 3)])
    assert tracker.apply(snap, now=0)["character"]["hp"] == 146
    assert tracker.apply(snap, now=9)["character"]["hp"] == 163


def test_rate_change_continues_and_fresh_health_or_fight_stops_estimate():
    tracker = HealthRegeneration()
    events = [event("krg", 1), event("kqw", 2, 10)]
    tracker.apply(snapshot(events), now=0)
    changed = snapshot(events + [event("kqw", 3, 5)])
    assert tracker.apply(changed, now=2)["character"]["hp"] == 148
    assert tracker.apply(changed, now=3)["character"]["hp"] == 150
    fresh = snapshot(events + [event("kqw", 3, 5), event("kqo", 4)], hp=149)
    assert tracker.apply(fresh, now=10)["character"]["hp"] == 149
    assert tracker.apply(snapshot(events, fight=True), now=20)["character"]["hp"] == 146


def test_reconnect_starts_conservatively_and_never_uses_unknown_rate():
    tracker = HealthRegeneration()
    events = [event("krg", 1), event("kqw", 2, 5)]
    tracker.apply(snapshot(events), now=0)
    assert tracker.apply(snapshot(events, port=101), now=50)["character"]["hp"] == 146
    assert tracker.apply(snapshot([event("kqw", 3, 0)]), now=100)["character"]["hp"] == 146


def test_current_build_regeneration_continues_across_repeated_characteristics():
    tracker = HealthRegeneration()
    events = [event("kdg", 1), event("kvw", 2, 5), event("kwb", 3)]
    initial = {**snapshot(events), "protocol_version": "3.8"}
    assert tracker.apply(initial, now=0)["character"]["hp"] == 146
    same_health = {**initial, "protocol_events": events + [event("kwb", 4)]}
    assert tracker.apply(same_health, now=4)["character"]["hp"] == 154
    assert tracker.apply(same_health, now=10)["character"]["hp"] == 163
    new_fight = {**initial, "protocol_events": events + [event("kdg", 5)]}
    assert tracker.apply(new_fight, now=12)["character"]["hp"] == 146
