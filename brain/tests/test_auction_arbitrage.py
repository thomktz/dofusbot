import pytest

from dofus_brain.world.auction_arbitrage import arbitrage_snapshot


def test_split_and_bundle_apply_per_lot_tax_and_score_matching_units():
    market = {
        "arbitrage_quotes": {"6902": {"lot_sizes": [1, 10, 100, 1000], "minimum_prices": [89, 396, 3000, 0], "tax_percentage": 2}},
        "price_history": {"6902": {"last_24h": 323, "last_month": 51729}},
    }
    item, = arbitrage_snapshot(market, lambda _: {"category_id": 2})["items"]
    assert item["daily_volume"] == pytest.approx(1023.65)
    assert all(1000 not in (trade["buy_size"], trade["sell_size"]) for trade in item["options"])
    trades = {(trade["buy_size"], trade["sell_size"]): trade for trade in item["options"]}
    split = trades[100, 10]
    assert (split["units"], split["cost"], split["fees"], split["net_profit"]) == (100, 3000, 80, 870)
    assert split["volume_score"] == pytest.approx(8905.755)
    bundle = trades[10, 100]
    assert (bundle["buy_lots"], bundle["sell_lots"], bundle["net_profit"]) == (10, 1, -1021)


def test_missing_volume_preserves_margin_and_equipment_shows_volume_without_flips():
    market = {"arbitrage_quotes": {gid: {"lot_sizes": [1, 10], "minimum_prices": [6, 40]} for gid in ("1", "2")},
              "price_history": {"2": {"last_24h": 0, "last_month": 30}}}
    resource, gear = arbitrage_snapshot(market, lambda gid: {"category_id": 2 if gid == 1 else 0})["items"]
    assert resource["daily_volume"] is None and resource["options"][0]["volume_score"] is None
    assert gear["daily_volume"] == 0.5 and gear["options"] == []
