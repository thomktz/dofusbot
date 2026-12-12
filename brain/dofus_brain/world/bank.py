"""Bank stock, transfer planning and passive confirmation."""
from __future__ import annotations

from collections import Counter

from ..textnorm import norm
from .inventory_stock import ingredient_stock

ASTRUB_BANK_MAP = 192415750
ASTRUB_BANKERS = ("Essiac d'Engrape", "Al Etsop")
# The current French dialogue for both NPC templates has a numeric fee.
ASTRUB_BANK_FEE_MESSAGES = frozenset({318, 13403, 48356, 48366})
INCARNAM_EXIT_MAP = 153880835
ASTRUB_PORTAL_MAP = 192416776
AUTOMATIC_BANK_PODS_LIMIT = 95
AUTOMATIC_BANK_UNLOAD_TO = 50


class BankStackNotVerified(ValueError):
    """A transfer was rejected before sending any item movement."""


def astrub_bank_itinerary(route_provider, origin_map, origin_zone, *, from_incarnam):
    """Include the observed NPC portal edge absent from the exported graph."""
    hops = []

    def graph_leg(source, destination, source_zone=None, target_zone=None):
        route = route_provider.route(source, destination, source_zone, target_zone)
        if not isinstance(route.get("hops"), int):
            raise ValueError(f"no world route from {source} to {destination}")
        if route["hops"]:
            hops.append({"from_map_id": source, "map_id": destination, "hops": route["hops"],
                         "target_zone_id": target_zone, "evidence": "world_graph"})

    if from_incarnam:
        graph_leg(origin_map, INCARNAM_EXIT_MAP, origin_zone)
        hops.append({"from_map_id": INCARNAM_EXIT_MAP, "map_id": ASTRUB_PORTAL_MAP,
                     "hops": 1, "npc": "Portail vers Astrub", "evidence": "recorded_portal_transition"})
        graph_leg(ASTRUB_PORTAL_MAP, ASTRUB_BANK_MAP)
    else:
        graph_leg(origin_map, ASTRUB_BANK_MAP, origin_zone)
    outbound = len(hops)
    graph_leg(ASTRUB_BANK_MAP, origin_map, target_zone=origin_zone)
    return {"outbound": hops[:outbound], "return": hops[outbound:],
            "map_hops": sum(leg["hops"] for leg in hops)}


def workflow_reservations(workflow, recipe_info):
    """Reserve input stock needed before the remaining crafts produce it."""
    required: Counter[int] = Counter()
    produced: Counter[int] = Counter()
    index = workflow["current_index"]
    steps = workflow["steps"]
    for step in steps[index:]:
        if step["type"] != "craft":
            continue
        count = step["quantity"] - step.get("crafted", 0)
        if count <= 0:
            continue
        recipe = recipe_info(step["item_id"])
        if not recipe:
            raise ValueError(f"cannot reserve ingredients for unknown recipe {step['item_id']}")
        for item in recipe["ingredients"]:
            gid = item["gid"]
            quantity = count * item["quantity"]
            from_queue = min(quantity, produced[gid])
            produced[gid] -= from_queue
            required[gid] += quantity - from_queue
        produced[step["item_id"]] += count
    if index < len(steps):
        current = steps[index]
        targets = current["items"] if current["type"] == "gather" else [current] if current["type"] == "hunt" else []
        for item in targets:
            gid = item["item_id"]
            required[gid] = max(required[gid], item["quantity"])
    return dict(required)


def bank_stock(storage):
    if storage.get("kind") != "bank" or storage.get("items_observed") is not True:
        return None
    return ingredient_stock(storage)


def bank_withdrawals(storage, inventory, targets, item_info):
    """Take only the current recipe's shortage from observed bank stock."""
    if bank_stock(storage) is None or inventory.get("observed") is not True:
        return []
    stock = ingredient_stock(inventory)
    needed = {gid: max(0, quantity - stock.get(gid, 0)) for gid, quantity in targets.items()}
    used, maximum = inventory.get("weight"), inventory.get("weight_max")
    if type(used) is not int or type(maximum) is not int or maximum <= 0:
        raise ValueError("bag pods must be observed before withdrawing ingredients")
    capacity = max(0, maximum - used)
    transfers = []
    for obj in sorted(storage.get("objects") or (), key=lambda row: (row["gid"], -row["quantity"], row["uid"])):
        gid = obj["gid"]
        if not needed.get(gid):
            continue
        info = item_info(gid)
        weight = info.get("weight")
        if type(weight) is not int or weight < 0:
            continue
        quantity = min(needed[gid], obj["quantity"], capacity // weight if weight else obj["quantity"])
        if quantity:
            transfers.append({"uid": obj["uid"], "item_id": gid, "name": info.get("name"),
                              "quantity": quantity, "stack_quantity": obj["quantity"]})
            needed[gid] -= quantity
            capacity -= quantity * weight
    return transfers


def pods_threshold_reached(inventory, threshold):
    used, maximum = inventory.get("weight"), inventory.get("weight_max")
    return (type(used) is int and type(maximum) is int and maximum > 0
            and used * 100 >= threshold * maximum)


def profession_unload_threshold(inventory, step, trigger, fallback, item_info):
    """Make room for at least one full remaining material target."""
    if step.get("type") == "craft":
        return trigger
    maximum = inventory.get("weight_max")
    if step.get("type") not in {"gather", "hunt"} or type(maximum) is not int or maximum <= 0:
        return fallback
    stock = ingredient_stock(inventory)
    targets = step["items"] if step["type"] == "gather" else [step]
    required = 0
    for item in targets:
        gid = item["item_id"]
        missing = max(0, item["quantity"] - stock.get(gid, 0))
        weight = item_info(gid).get("weight")
        if missing and (type(weight) is not int or weight < 0):
            return fallback
        if missing:
            required = max(required, missing * weight)
    headroom = (required * 100 + maximum - 1) // maximum + 2
    return max(fallback, trigger - headroom)


def automatic_bank_needed(inventory):
    used, maximum = inventory.get("weight"), inventory.get("weight_max")
    return (inventory.get("observed") is True
            and type(used) is int and type(maximum) is int and maximum > 0
            and used * 100 > AUTOMATIC_BANK_PODS_LIMIT * maximum)


def quest_bank_reservations(quests, job_spec):
    """Keep live quest hand-ins, craft ingredients and current collection targets in the bag."""
    required: Counter[int] = Counter()
    for quest in quests:
        for objective in quest.get("objectives") or ():
            if objective.get("reached") or objective.get("protocol_observed") is not True:
                continue
            if objective.get("type_id") in {2, 3}:
                params = objective.get("parameters") or {}
                gid, count = params.get("parameter1"), params.get("parameter2")
                if type(gid) is int and gid > 0 and type(count) is int and count > 0:
                    required[gid] += count
            for ingredient in (objective.get("craft") or {}).get("ingredients") or ():
                required[ingredient["gid"]] += ingredient.get("needed", ingredient["quantity"])

    subgoal = job_spec.get("quest_subgoal") or job_spec
    gid = subgoal.get("item_id") or subgoal.get("resource_id")
    count = subgoal.get("target_quantity")
    if type(gid) is int and gid > 0 and type(count) is int and count > 0:
        required[gid] = max(required[gid], count)
    for key in ("guide_delivery_preparation", "quest_preparation_phase"):
        for item in (job_spec.get(key) or {}).get("requirements") or ():
            gid = item.get("item_id") or item.get("gid")
            count = item.get("target_quantity") or item.get("quantity")
            if type(gid) is int and gid > 0 and type(count) is int and count > 0:
                required[gid] = max(required[gid], count)
    return dict(required)


def automatic_bank_policy(inventory, reserved):
    """Deposit heavy surplus stacks while keeping consumables and quest items on hand."""
    surplus: Counter[int] = Counter()
    for obj in inventory.get("objects") or ():
        if (obj.get("position") == 63 and obj.get("category_id") in {0, 2}
                and type(obj.get("weight")) is int and obj["weight"] > 0):
            surplus[obj["gid"]] += obj["quantity"]
    return {"items": [{"item_id": gid, "quantity": qty} for gid, qty in sorted(surplus.items())],
            "reserve_items": reserved}


def bank_candidates(trip, inventory, storage, item_info):
    if trip["direction"] == "withdraw":
        return bank_withdrawals(storage, inventory, {int(gid): qty for gid, qty in trip["targets"].items()}, item_info)
    policy = trip["policy"]
    if "items" in policy and not (policy.get("all_resources") or policy.get("all_items")):
        confirmed: Counter[int] = Counter()
        for row in trip["confirmed"]:
            confirmed[row["item_id"]] += row["quantity"]
        policy = {**policy, "items": [
            {**item, "quantity": max(0, item["quantity"] - confirmed[item["item_id"]])}
            for item in policy["items"]
        ]}
    skipped_stacks = set(trip.get("unverified_stacks") or ())
    return [row for row in bank_deposits(inventory, policy, {int(gid): qty for gid, qty in trip["reserved"].items()})
            if row["uid"] not in skipped_stacks]


def bank_deposits(inventory, step, reserved):
    """Rank movable stacks by known pods freed. Unweighed stacks are last."""
    if inventory.get("observed") is not True:
        return []
    bag = [obj for obj in inventory.get("objects") or () if obj.get("position") == 63]
    stock = ingredient_stock({"objects": bag})
    remaining = {gid: max(0, quantity - reserved.get(gid, 0)) for gid, quantity in stock.items()}
    if not (step.get("all_resources") or step.get("all_items")):
        targets = {item["item_id"]: item["quantity"] for item in step["items"]}
        remaining = {gid: min(available, targets.get(gid, 0)) for gid, available in remaining.items()}
    stacks = sorted(
        (obj for obj in bag
         if type(obj.get("uid")) is int
         and type(obj.get("quantity")) is int and obj["quantity"] > 0
         and remaining.get(obj.get("gid"), 0) > 0
         and (not step.get("all_resources") or obj.get("category_id") == 2)),
        key=lambda obj: (-obj["quantity"], obj["uid"]),
    )
    deposits = []
    for obj in stacks:
        gid = obj["gid"]
        quantity = min(remaining[gid], obj["quantity"])
        if quantity <= 0:
            continue
        remaining[gid] -= quantity
        weight = obj.get("weight")
        deposits.append({"uid": obj["uid"], "item_id": gid, "name": obj.get("name"),
                         "quantity": quantity, "stack_quantity": obj["quantity"],
                         "pods_freed": quantity * weight if type(weight) is int and weight >= 0 else None})
    return sorted(deposits, key=lambda row: (row["pods_freed"] is None, -(row["pods_freed"] or 0), row["uid"]))


def visible_bank_batch(candidates, inventory):
    """Propose full stacks in the first eight rows of the unsorted bag."""
    bag = [row for row in inventory.get("objects") or () if row.get("position") == 63]
    names = Counter(norm(str(row.get("name") or "")) for row in bag)
    positions = {row["uid"]: index for index, row in enumerate(reversed(bag[-40:]))}
    return [{**row, "slot_index": positions[row["uid"]]} for row in candidates
            if row["uid"] in positions and row["quantity"] == row["stack_quantity"]
            and row.get("name") and names[norm(row["name"])] == 1][:8]


def bank_transfer_checkpoint(transfer, inventory, storage, *, direction):
    """Capture both quantities before issuing exactly one native transfer."""
    stock = bank_stock(storage)
    if stock is None or inventory.get("observed") is not True:
        raise ValueError("the bag and bank inventories must both be observed")
    if direction not in {"deposit", "withdraw"}:
        raise ValueError("unknown bank transfer direction")
    gid = transfer["item_id"]
    bag_quantity = ingredient_stock(inventory).get(gid, 0)
    bank_quantity = stock.get(gid, 0)
    if not 0 < transfer["quantity"] <= (bag_quantity if direction == "deposit" else bank_quantity):
        raise ValueError("source stock changed before the transfer")
    if "uid" in transfer:
        source = inventory if direction == "deposit" else storage
        if not any(obj.get("uid") == transfer["uid"] and obj.get("gid") == gid
                   and obj.get("quantity") == transfer["stack_quantity"]
                   and (direction == "withdraw" or obj.get("position") == 63)
                   for obj in source.get("objects") or ()):
            raise ValueError("source stack changed before the transfer")
    return {**transfer, "direction": direction, "bag_before": bag_quantity, "bank_before": bank_quantity,
            "bank_opened_offset": storage["opened_offset"], "bank_item_offset": storage["last_item_offset"]}


def bank_transfer_confirmed(checkpoint, inventory, storage, *, reopened=False):
    """Require both quantity deltas and fresh storage evidence."""
    stock = bank_stock(storage)
    if stock is None or inventory.get("observed") is not True:
        return False
    if not reopened and (storage.get("opened_offset") != checkpoint["bank_opened_offset"]
                         or storage.get("last_item_offset", -1) <= checkpoint["bank_item_offset"]):
        return False
    if "items" in checkpoint:
        return bool(checkpoint["items"]) and all(bank_transfer_confirmed(item, inventory, storage, reopened=reopened)
                                                 for item in checkpoint["items"])
    gid = checkpoint["item_id"]
    delta = checkpoint["quantity"] * (1 if checkpoint["direction"] == "deposit" else -1)
    return (stock.get(gid, 0) == checkpoint["bank_before"] + delta
            and ingredient_stock(inventory).get(gid, 0) == checkpoint["bag_before"] - delta)
