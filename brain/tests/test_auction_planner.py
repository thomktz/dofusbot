import pytest

from dofus_brain.world.auction_planner import ResourceQuote, auction_preview, plan_resource_listings


def test_slots_are_allocated_across_resources_for_weight_then_value():
    result = plan_resource_listings([
        ResourceQuote(1, "Wheat", 34, 1, {1: 1, 10: 10}),
        ResourceQuote(2, "Ore", 10, 2, {10: 50}),
    ], 2)
    assert [(x.gid, x.quantity) for x in result] == [(2, 10), (1, 10)]


def test_revenue_breaks_weight_ties_and_quantities_are_not_reused():
    result = plan_resource_listings([
        ResourceQuote(1, "A", 11, 1, {1: 10, 10: 100}),
        ResourceQuote(2, "B", 1, 1, {1: 20}),
    ], 2)
    assert [(x.gid, x.quantity) for x in result] == [(1, 10), (2, 1)]


def test_lot_prices_are_not_guessed_and_empty_slots_are_allowed():
    result = plan_resource_listings([ResourceQuote(1, "Wheat", 34, 1, {10: 20})], 32)
    assert [x.quantity for x in result] == [10, 10, 10]


def test_plan_respects_largest_default_lot_even_if_singles_are_more_expensive():
    result = plan_resource_listings([ResourceQuote(1, "Wheat", 12, 1, {1: 500, 10: 10})], 2)
    assert [x.quantity for x in result] == [10, 1]


def test_unverified_weight_is_not_treated_as_zero_and_duplicate_ids_are_rejected():
    assert plan_resource_listings([ResourceQuote(1, "Unknown", 100, 0, {100: 100})], 1) == []
    with pytest.raises(ValueError):
        plan_resource_listings([ResourceQuote(1, "A", 1, 1, {1: 1})] * 2, 2)


def test_preview_uses_resource_category_allowed_types_and_free_slots():
    inventory = {"observed": True, "objects": [
        {"gid": 1, "name": "Wheat", "position": 63, "category_id": 2, "type_id": 10, "quantity": 34, "weight": 1},
        {"gid": 2, "name": "Hat", "position": 63, "category_id": 0, "type_id": 10, "quantity": 100, "weight": 20},
        {"gid": 3, "name": "Unknown price", "position": 63, "category_id": 2, "type_id": 10, "quantity": 10, "weight": 1},
    ]}
    market = {"open": True, "slots_max": 32, "allowed_types": [10], "listings": [{}] * 30,
              "prices": {"1": {"minimum_prices": [10, 100, 900]}}}
    preview = auction_preview(inventory, market)
    assert preview["slots_available"] == 2
    assert [(x["gid"], x["quantity"], x["price"]) for x in preview["listings"]] == [(1, 10, 99), (1, 10, 99)]
    assert [item["gid"] for item in preview["unpriced"]] == [3]
    market["open"] = False
    assert auction_preview(inventory, market)["state"] == "waiting"


def test_preview_does_not_undercut_own_matching_listing():
    inventory = {"observed": True, "objects": [{"gid": 1, "name": "Wheat", "position": 63,
        "category_id": 2, "type_id": 10, "quantity": 10, "weight": 1}]}
    market = {"open": True, "slots_max": 32, "allowed_types": [10],
        "listings": [{"gid": 1, "quantity": 10, "price": 99}],
        "prices": {"1": {"minimum_prices": [1, 99]}}}
    assert auction_preview(inventory, market)["listings"][0]["price"] == 99


def test_lots_list_in_descending_value_without_breaking_default_lot_order():
    result = plan_resource_listings([
        ResourceQuote(1, "A", 101, 1, {100: 100, 1: 1000}),
        ResourceQuote(2, "B", 10, 1, {10: 500}),
    ], 3)
    assert [(x.gid, x.quantity) for x in result] == [(2, 10), (1, 100), (1, 1)]
