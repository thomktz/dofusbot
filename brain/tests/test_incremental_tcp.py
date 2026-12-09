from dofus_brain.network_scan import IncrementalCaptureFlows


def test_tcp_gap_waits_for_missing_segment_before_decoding_later_bytes():
    record = {"server": bytearray(), "server_end": None, "server_segments": []}
    append = IncrementalCaptureFlows._append
    assert append(record, "server", 100, b"abc")
    assert not append(record, "server", 106, b"ghi")
    assert bytes(record["server"]) == b"abc"
    assert append(record, "server", 103, b"def")
    assert bytes(record["server"]) == b"abcdefghi"
    assert not append(record, "server", 106, b"ghi")
