"""Read-only comparisons between observed lot sizes for fungible resources."""
from __future__ import annotations

from itertools import permutations
import math


MONTH_DAYS = 30


def arbitrage_snapshot(market: dict, item_info) -> dict:
    quotes = market.get("arbitrage_quotes") or {}
    histories = market.get("price_history") or {}
    items = []
    for gid in quotes.keys() | histories.keys():
        info = item_info(int(gid))
        quote = quotes.get(gid) or {}
        history = histories.get(gid)
        resource = info.get("category_id") == 2
        if not resource and history is None:
            continue
        prices = {size: price for size, price in zip(quote.get("lot_sizes", ()), quote.get("minimum_prices", ()))
                  if size in (1, 10, 100, 1000) and type(price) is int and price > 0}
        tax = quote.get("tax_percentage")
        tax_observed = isinstance(tax, (int, float)) and 0 <= tax <= 100
        if not tax_observed:
            tax = 2
        daily = (history["last_24h"] + history["last_month"] / MONTH_DAYS) / 2 if history is not None else None
        options = []
        if resource:
            for buy, sell in permutations(sorted(prices), 2):
                units = max(buy, sell)
                buy_lots, sell_lots = units // buy, units // sell
                sell_price = max(1, prices[sell] - 1)
                fee = max(1, math.floor(sell_price * tax / 100 + 0.5)) if tax else 0
                cost, fees = buy_lots * prices[buy], sell_lots * fee
                profit = sell_lots * sell_price - cost - fees
                options.append({"buy_size": buy, "sell_size": sell, "buy_lots": buy_lots, "sell_lots": sell_lots,
                                "buy_price": prices[buy], "sell_price": sell_price, "cost": cost, "fees": fees,
                                "units": units, "net_profit": profit, "net_per_unit": profit / units,
                                "volume_score": profit * daily / units if daily is not None else None})
        if history is not None or options:
            items.append({"gid": int(gid), "name": info.get("name") or f"Item {gid}", "icon_id": info.get("icon_id"),
                          "captured_at": (history or {}).get("captured_at"), "last_24h": (history or {}).get("last_24h"),
                          "last_month": (history or {}).get("last_month"), "daily_volume": daily,
                          "tax_percentage": tax, "tax_observed": tax_observed, "options": options})
    return {"month_days": MONTH_DAYS, "items": sorted(items, key=lambda row: row["name"].casefold())}
