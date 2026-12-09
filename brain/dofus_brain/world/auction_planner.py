"""Plan resource listings from verified inventory and current market quotes.

The planner does not send input or infer prices for equipment. Prices are for
whole lots, not per unit. Unknown prices and weights are deliberately skipped.
"""
from __future__ import annotations

from dataclasses import dataclass
import heapq
from typing import Mapping, Sequence


@dataclass(frozen=True)
class ResourceQuote:
    gid: int
    name: str
    quantity: int
    weight: int
    prices: Mapping[int, int]


@dataclass(frozen=True)
class Listing:
    gid: int
    name: str
    quantity: int
    price: int
    weight_freed: int


def plan_resource_listings(resources: Sequence[ResourceQuote], slots: int) -> list[Listing]:
    """Maximize pods freed, then total asking price, using at most ``slots``.

    Resource quantities are shared between all lot sizes. A missing/zero quote
    means that lot cannot be priced and must not be guessed from another lot.
    Callers must supply only resources eligible for this auction house and
    validate listing fees, available slots and live quantities before posting.
    """
    if not 0 <= slots <= 32:
        raise ValueError("slots must be between 0 and 32")
    if len({item.gid for item in resources}) != len(resources):
        raise ValueError("aggregate duplicate resource IDs before planning")
    # Each DP entry represents the best use of exactly n slots. Keeping the
    # allocation per item prevents reusing its units across different lot sizes.
    dp: dict[int, tuple[int, int, list[Listing]]] = {0: (0, 0, [])}
    for item in resources:
        if item.quantity <= 0 or item.weight <= 0:
            continue
        prices = {lot: int(item.prices.get(lot, 0)) for lot in (1, 10, 100)}
        options: dict[int, tuple[int, int, list[Listing]]] = {0: (0, 0, [])}
        for hundreds in range(min(slots, item.quantity // 100) + 1 if prices[100] > 0 else 1):
            for tens in range(min(slots - hundreds, (item.quantity - 100 * hundreds) // 10) + 1 if prices[10] > 0 else 1):
                remainder = item.quantity - 100 * hundreds - 10 * tens
                for ones in range(min(slots - hundreds - tens, remainder) + 1 if prices[1] > 0 else 1):
                    # The game selects the largest available lot by default.
                    # Never plan a smaller lot while a larger one remains;
                    # execute listings for each item in the order below.
                    if tens and hundreds < item.quantity // 100:
                        continue
                    if ones and (hundreds < item.quantity // 100 or tens < (item.quantity % 100) // 10):
                        continue
                    count = hundreds + tens + ones
                    amount = 100 * hundreds + 10 * tens + ones
                    revenue = hundreds * prices[100] + tens * prices[10] + ones * prices[1]
                    score = (amount * item.weight, revenue)
                    if count in options and score <= options[count][:2]:
                        continue
                    listings = [Listing(item.gid, item.name, lot, prices[lot], lot * item.weight)
                                for lot, n in ((100, hundreds), (10, tens), (1, ones)) for _ in range(n)]
                    options[count] = (*score, listings)
        updated: dict[int, tuple[int, int, list[Listing]]] = {}
        for used, current in dp.items():
            for count, option in options.items():
                total = used + count
                if total > slots:
                    continue
                score = (current[0] + option[0], current[1] + option[1])
                if total not in updated or score > updated[total][:2]:
                    updated[total] = (*score, current[2] + option[2])
        dp = updated
    chosen = max(dp.values(), key=lambda value: (value[0], value[1], -len(value[2])))[2]
    # Send the most valuable currently executable lot first. Preserve each
    # item's 100 -> 10 -> 1 order because the game chooses the largest lot.
    groups: dict[int, list[Listing]] = {}
    for listing in chosen:
        groups.setdefault(listing.gid, []).append(listing)
    heap: list[tuple[int, int, int]] = []
    for gid, listings in groups.items():
        heapq.heappush(heap, (-listings[0].price, gid, 0))
    ordered = []
    while heap:
        _, gid, index = heapq.heappop(heap)
        ordered.append(groups[gid][index])
        index += 1
        if index < len(groups[gid]):
            heapq.heappush(heap, (-groups[gid][index].price, gid, index))
    return ordered


def auction_preview(inventory: Mapping, market: Mapping) -> dict:
    """Prepare a resource-only preview from the currently observed seller session."""
    if not market.get("open") or not inventory.get("observed"):
        return {"state": "waiting", "reason": "Open the resource auction house's Vente tab with live inventory available.", "listings": []}
    maximum = market.get("slots_max")
    allowed = set(market.get("allowed_types") or ())
    if not isinstance(maximum, int) or maximum < 0 or not allowed:
        return {"state": "waiting", "reason": "Waiting for seller limits and allowed item types from the game.", "listings": []}
    slots = max(0, min(32, maximum - len(market.get("listings") or ())))
    aggregates: dict[int, dict] = {}
    missing = []
    for item in inventory.get("objects") or ():
        gid = item.get("gid")
        if not isinstance(gid, int) or item.get("position") != 63 or item.get("category_id") != 2 or item.get("type_id") not in allowed:
            continue
        quantity, weight = item.get("quantity"), item.get("weight")
        if not isinstance(quantity, int) or quantity <= 0 or not isinstance(weight, int) or weight <= 0:
            continue
        entry = aggregates.setdefault(gid, {"gid": gid, "name": item.get("name") or f"Item {gid}", "quantity": 0, "weight": weight})
        entry["quantity"] += quantity
    candidates = []
    for gid, item in aggregates.items():
        quote = (market.get("prices") or {}).get(str(gid)) or {}
        prices = {}
        for lot, price in zip((1, 10, 100), quote.get("minimum_prices") or ()):
            if not isinstance(price, int) or price <= 0:
                continue
            own_lowest = any(row.get("gid") == gid and row.get("quantity") == lot and row.get("price") == price for row in market.get("listings") or ())
            prices[lot] = price if own_lowest else max(1, price - 1)
        if not prices:
            missing.append({"gid": gid, "name": item["name"], "quantity": item["quantity"]})
            continue
        candidates.append(ResourceQuote(**item, prices=prices))
    listings = plan_resource_listings(candidates, slots)
    from dataclasses import asdict
    return {"state": "partial" if missing else "ready" if listings else "waiting", "slots_available": slots,
            "listings": [asdict(item) for item in listings], "unpriced": missing,
            "total_weight": sum(item.weight_freed for item in listings), "total_asking": sum(item.price for item in listings),
            "reason": "Provisional plan: select every unpriced resource in the game to compare all eligible items before selling." if missing else None}
