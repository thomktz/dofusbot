from dofus_brain.network_scan import _market_state


def varint(value):
    result = bytearray()
    while value > 127:
        result.append((value & 127) | 128)
        value >>= 7
    return bytes(result) + bytes([value])


def field(n, value):
    return varint(n * 8) + varint(value) if isinstance(value, int) else varint(n * 8 + 2) + varint(len(value)) + value


def event(alias, body):
    return field(1, f"type.ankama.com/{alias}".encode()) + field(2, body)


def test_seller_snapshot_and_packed_prices_follow_astra_mapping():
    item = field(1, 42) + field(3, 77) + field(4, 10)
    opening = field(1, field(2, 32)) + field(3, field(3, item) + field(4, 180))
    price = field(1, field(2, b"\x05\x32\xac\x02")) + field(2, 42) + field(3, 50)
    market = _market_state(event("kao", opening) + event("jyy", price))
    assert market["slots_max"] == 32
    assert market["listings"] == [{"gid": 42, "uid": 77, "quantity": 10, "price": 180}]
    assert market["prices"]["42"]["minimum_prices"] == [5, 50, 300]
    assert market["prices"]["42"]["average_price"] == 50
    assert market["selected_gid"] == 42


def test_listing_updates_and_new_seller_session_reset_old_quotes():
    start = event("kao", field(1, field(2, 32)))
    item = field(1, 42) + field(3, 77) + field(4, 100)
    added = event("jxt", field(1, 1000) + field(2, item) + field(3, 2419200))
    removed = event("jye", field(1, 77))
    assert _market_state(start + added)["listings"][0]["quantity"] == 100
    assert _market_state(start + added)["listings"][0]["price"] == 1000
    assert _market_state(start + added + removed)["listings"] == []
    assert _market_state(start + event("kbr", b""))["open"] is False
    buy = _market_state(event("jyt", b""))
    assert buy["house_open"] is True and buy["mode"] == "buy" and buy["open"] is False


def test_client_price_requests_are_exposed_in_wire_order():
    client = event("kap", field(1, 289)) + event("kap", field(1, 16511))
    requests = _market_state(event("kao", b""), client)["price_requests"]
    assert [row["gid"] for row in requests] == [289, 16511]
    assert requests[0]["offset"] < requests[1]["offset"]


def test_current_selection_follows_last_client_request_even_if_responses_reorder():
    def quote(gid):
        return event("jyy", field(1, field(2, b"\x05")) + field(2, gid))
    server = event("kao", b"") + quote(42) + quote(99)
    client = event("kap", field(1, 99)) + event("kap", field(1, 42))
    market = _market_state(server, client)
    assert market["selected_gid"] == 42


def test_market_chart_preserves_separate_volumes_and_rejects_truncated_response():
    def row(gid, sold):
        return field(1, 35) + field(2, gid) + field(3, b"2026-11-28T15:22:05.321Z") + field(4, sold)

    market_history = event("ire", field(1, row(6902, 323)) + field(3, row(6902, 1729)) + field(3, row(6902, 50000)))
    assert _market_state(market_history[:-1])["price_history"] == {}
    assert _market_state(market_history)["price_history"] == {"6902": {"last_24h": 323, "last_month": 51729}}


def test_arbitrage_keeps_quote_tax_and_lot_sizes_after_new_seller_session():
    import struct

    settings = varint(5 * 8 + 5) + struct.pack("<f", 2.5) + field(7, b"\x01\x0a\x64\xe8\x07")
    start = event("kao", field(1, settings))
    quote = event("jyy", field(1, field(2, varint(89) + varint(396) + varint(3000))) + field(2, 6902))
    market = _market_state(start + quote + event("kbr", b"") + start)
    assert market["prices"] == {}
    assert market["arbitrage_quotes"]["6902"] == {
        "tax_percentage": 2.5, "lot_sizes": [1, 10, 100, 1000], "minimum_prices": [89, 396, 3000],
    }
