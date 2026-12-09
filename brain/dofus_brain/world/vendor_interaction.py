"""Quest acquisition decisions bound to an item, NPC and observed interface."""
from __future__ import annotations

import re

from ..textnorm import norm

SHOP_LABELS = ("acheter/vendre", "acheter / vendre", "acheter", "buy/sell", "buy", "shop")


def initial_vendor_mode(item: dict, npc_id: int, map_id: int, instruction: str, shop_available: bool) -> str:
    """Prefer a shop only when there is evidence for this item at this vendor."""
    if not shop_available:
        return "talk"
    known = any(location.get("npc_id") == npc_id and location.get("map_id") == map_id
                for source in item.get("sources") or () if source.get("kind") == "observed_shop"
                for offer in source.get("offers") or ()
                for location in offer.get("observed_locations") or ())
    names_shop_menu = bool(re.search(r"\b(?:acheter\s*/\s*vendre|buy\s*/\s*sell)\b", norm(instruction)))
    return "shop" if known or names_shop_menu else "talk"


def vendor_context(interaction: dict, *, stock: int, recent_actions: list[dict], goal: str) -> dict:
    return {"goal": goal, "item": interaction["resource"], "item_id": interaction["item_id"],
            "quantity_missing": max(0, interaction["target_quantity"] - stock),
            "npc": interaction.get("npc_name"), "npc_id": interaction["npc_id"],
            "guide_instruction": interaction.get("instruction"),
            "failure": interaction.get("talk_failure") or interaction.get("shop_failure"),
            "attempted_replies": interaction.get("reply_ids") or [],
            "recent_actions": [row.get("action") for row in recent_actions if row.get("kind") == "decision"][-5:]}


def eligible_vendor_replies(options: list[dict], attempted: list[int], item: str, missing: int,
                            price_limit: int | None) -> list[dict]:
    attempted_ids = set(attempted)
    name = r"(?<!\w)" + re.escape(norm(item)) + r"(?!\w)"
    eligible = []
    for option in options:
        if option.get("reply_id") in attempted_ids:
            continue
        text = norm(str(option.get("text") or ""))
        price = re.search(r"\b(\d+)\s*kamas?\b", text)
        purchase = price is not None or re.search(r"^(?:acheter|commander|payer|order|buy|purchase|pay)\b", text)
        if purchase and not (missing == 1 and price and price_limit is not None
                             and 0 < int(price[1]) <= price_limit and re.search(name, text)):
            continue
        eligible.append(option)
    return eligible
