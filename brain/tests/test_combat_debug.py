import json

from dofus_brain.combat_debug import CombatDebug


def test_recording_is_opt_in_persists_and_deduplicates(tmp_path):
    recorder = CombatDebug(tmp_path)
    recorder.record("ignored", {"cell": 10})
    assert list(tmp_path.iterdir()) == []
    recorder.set_enabled(True)
    path = recorder.path
    recorder.snapshot({"turn": 1, "cell": 10})
    recorder.snapshot({"turn": 1, "cell": 10})
    recorder.record("decision", {"target_cell": 20})
    events = [json.loads(line) for line in path.read_text().splitlines()]
    assert [event["kind"] for event in events] == ["recording_started", "state", "decision"]
    restored = CombatDebug(tmp_path)
    assert restored.enabled and restored.path != path
    recorder.set_enabled(False)
    assert not CombatDebug(tmp_path).enabled


def test_packet_capture_is_appended_without_limit_and_rotation_keeps_headers(tmp_path):
    recorder = CombatDebug(tmp_path)
    recorder.set_enabled(True)
    source = tmp_path / "live.pcap"
    source.write_bytes(b"pcap header and first packet")
    recorder.sync_pcap(source)
    first = recorder.pcap_path
    with source.open("ab") as out:
        out.write(b" second packet")
    recorder.sync_pcap(source)
    assert first.read_bytes() == b"pcap header and first packet second packet"
    recorder.reset_pcap_source()
    source.write_bytes(b"new pcap header")
    recorder.sync_pcap(source)
    assert recorder.pcap_path != first
    assert recorder.pcap_path.read_bytes() == b"new pcap header"
    assert first.read_bytes() == b"pcap header and first packet second packet"


def test_sudo_recordings_are_given_to_desktop_user(tmp_path, monkeypatch):
    from dofus_brain import combat_debug
    monkeypatch.setattr(combat_debug.os, "geteuid", lambda: 0)
    monkeypatch.setenv("SUDO_UID", "501")
    monkeypatch.setenv("SUDO_GID", "20")
    calls = []
    monkeypatch.setattr(combat_debug.os, "fchown", lambda fd, uid, gid: calls.append((uid, gid)))
    recorder = CombatDebug(tmp_path)
    recorder.set_enabled(True)
    source = tmp_path / "source.pcap"
    source.write_bytes(b"capture")
    recorder.sync_pcap(source)
    assert calls == [(501, 20), (501, 20)]
