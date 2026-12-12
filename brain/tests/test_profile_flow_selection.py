from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
import time

from dofus_brain.network_scan import CapturedFlow
from dofus_brain.server import Hub


def test_profile_socket_ownership_matches_ipv6_and_ipv4():
    hub = object.__new__(Hub)
    hub._profile_processes = {"cra": SimpleNamespace(pid=100), "enu": SimpleNamespace(pid=101)}
    ipv6 = "p100\nf14\nn[2001:db8::1]:51723->[2001:db8::2]:5555\n"
    ipv4 = ("p101\nf14\nn192.0.2.1:51801->192.0.2.2:5555\n"
            "f15\nn192.0.2.1:5555->192.0.2.2:51723\n")
    with patch("dofus_brain.server.subprocess.run", side_effect=[
        SimpleNamespace(stdout=ipv6), SimpleNamespace(stdout=ipv4),
    ]) as run:
        assert hub._profile_tcp_ports() == {51723: "cra", 51801: "enu"}
        assert all("-Fn" in call.args[0] for call in run.call_args_list)


def test_newer_profile_connection_wins_over_larger_old_capture():
    hub = object.__new__(Hub)
    old = CapturedFlow("127.0.0.1", 100, "127.0.0.1", 5555, b"a" * 1000, b"", 10, 1)
    new = CapturedFlow("127.0.0.1", 101, "127.0.0.1", 5555, b"b", b"", 1, 2)
    hub._capture_tailer = SimpleNamespace(path=Path("/tmp/flow.pcap"), poll=lambda: [old, new],
                                          changed=True, changed_client_ports={100, 101})
    hub._profile_ports_checked_at = time.monotonic()
    hub._profile_live_ports = {100: "cra", 101: "cra"}
    hub._profile_observations = {}
    hub._attach_map_asset = lambda _: None
    hub._attach_latest_terrain = lambda *args, **kwargs: None
    with patch("dofus_brain.server.LiveFlowDecoder.decode", side_effect=lambda server, client, packets: len(server)), \
         patch("dofus_brain.server.scan_json", side_effect=lambda size: {"bytes": size}):
        result = hub._parse_profile_flows("/tmp/flow.pcap")
    assert result["cra"]["flow"]["client_port"] == 101
    assert result["cra"]["bytes"] == 1


def test_new_socket_binding_decodes_packets_already_captured():
    hub = object.__new__(Hub)
    path = Path("/tmp/flow.pcap")
    flow = CapturedFlow("127.0.0.1", 101, "127.0.0.1", 5555, b"map", b"", 3, 5)
    hub._capture_tailer = SimpleNamespace(path=path, poll=lambda: [], changed=False,
                                          changed_client_ports=set(), snapshot=lambda ports: [flow] if 101 in ports else [])
    hub._profile_ports_checked_at = 0
    hub._profile_live_ports = {}
    hub._profile_observations = {}
    hub._profile_last_connected = {}
    hub._profile_tcp_ports = lambda: {101: "cra"}
    hub._attach_map_asset = lambda _: None
    hub._attach_latest_terrain = lambda *args, **kwargs: None
    with (
        patch("dofus_brain.server.LiveFlowDecoder.decode", return_value={"map_id": 42}),
        patch("dofus_brain.server.scan_json", side_effect=lambda state: state),
    ):
        assert hub._parse_profile_flows(str(path))["cra"]["map_id"] == 42


def test_packet_confirmation_decode_never_waits_for_periodic_socket_lookup():
    hub = object.__new__(Hub)
    path = Path("/tmp/flow.pcap")
    flow = CapturedFlow("127.0.0.1", 101, "127.0.0.1", 5555, b"map", b"", 3, 5)
    hub._capture_tailer = SimpleNamespace(path=path, poll=lambda: [flow], changed=True, changed_client_ports={101})
    hub._profile_live_ports = {101: "cra"}
    hub._profile_observations = {}
    hub._attach_map_asset = lambda _: None
    hub._attach_latest_terrain = lambda *args, **kwargs: None
    with (
        patch.object(Hub, "_profile_tcp_ports", side_effect=AssertionError("lsof on the confirmation path")),
        patch("dofus_brain.server.LiveFlowDecoder.decode", return_value={"map_id": 42}),
        patch("dofus_brain.server.scan_json", side_effect=lambda state: state),
    ):
        assert hub._parse_profile_flows(str(path), refresh_ports=False)["cra"]["map_id"] == 42
