import json
import struct

from dofus_brain.world.incident_recording import IncidentRecording


def test_incident_copies_only_complete_new_packets_and_does_not_touch_debug_settings(tmp_path):
    capture = tmp_path / "live.pcap"
    header = bytes.fromhex("d4c3b2a1") + bytes(20)
    packet = struct.pack("<IIII", 1, 0, 3, 3) + b"abc"
    capture.write_bytes(header + packet)
    incident = IncidentRecording(tmp_path / "debug", capture, len(header) + len(packet))
    next_header = struct.pack("<IIII", 2, 0, 4, 4)
    with capture.open("ab") as out:
        out.write(next_header + b"ab")
    incident.sync()
    assert incident.pcap.read_bytes() == header
    with capture.open("ab") as out:
        out.write(b"cd")
    incident.stop()
    assert incident.pcap.read_bytes() == header + next_header + b"abcd"
    assert [json.loads(line)["kind"] for line in incident.trace.read_text().splitlines()] == ["started", "stopped"]
    assert not (incident.directory / "combat-debug-settings.json").exists()


def test_incident_handles_missing_capture_without_fabricating_a_pcap(tmp_path):
    incident = IncidentRecording(tmp_path, None, None)
    incident.stop()
    assert not incident.pcap.exists()
    assert "no complete live capture" in incident.error
