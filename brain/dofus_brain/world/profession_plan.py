"""Receding-horizon planning for observed profession levels."""
from __future__ import annotations

from collections import Counter
from math import ceil
from statistics import median

from .bank import bank_deposits
from .craft_queue import recipe_ingredients
from .inventory_stock import ingredient_stock

SECONDS_PER_HOP = 5
SECONDS_PER_GATHERED_UNIT = 4
SECONDS_PER_CRAFT = 5
SECONDS_PER_DROP_ATTEMPT = 12
MAX_BATCH = 25


def profession_targets(rows):
    if not isinstance(rows, list) or not 1 <= len(rows) <= 23:
        raise ValueError("enter between one and 23 profession targets")
    targets = {}
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError("invalid profession target")
        ident, level = row.get("job_id"), row.get("level")
        if type(ident) is not int or ident <= 0 or type(level) is not int or not 1 <= level <= 200 or ident in targets:
            raise ValueError("each profession needs one target level between 1 and 200")
        targets[ident] = level
    return targets


def profession_estimate(samples, kind, gid, job_id, level):
    matching = [sample for sample in samples
                if (sample["kind"], sample["item_id"], sample["job_id"], sample["level"]) == (kind, gid, job_id, level)]
    evidence = "measured_estimate"
    if not matching and kind == "gather":
        prior = [sample for sample in samples
                 if (sample["kind"], sample["item_id"], sample["job_id"]) == (kind, gid, job_id)
                 and 0 < level - sample["level"] <= 3 and sample["xp"] > 0]
        if prior:
            closest = max(sample["level"] for sample in prior)
            matching = [sample for sample in prior if sample["level"] == closest]
            evidence = "recent_level_estimate"
    if not matching:
        return {"xp_per_unit": None, "samples": 0, "evidence": "unknown"}
    xp = sum(sample["xp"] for sample in matching)
    units = sum(sample["quantity"] for sample in matching)
    estimate = {"xp_per_unit": xp / units if kind == "gather" else median(sample["xp"] / sample["quantity"] for sample in matching),
                "samples": len(matching), "evidence": evidence}
    if all(sample.get("actions") for sample in matching):
        actions = sum(sample["actions"] for sample in matching)
        estimate.update(xp_per_action=xp / actions, units_per_action=units / actions)
    return estimate


def _unlocked(entries, levels):
    return any(levels.get(job, 0) >= minimum for job, minimum in entries)


def _goal_rows(targets, jobs, job_name):
    rows = []
    for job, target in targets.items():
        live = jobs.get(job) or {}
        level, xp, floor = live.get("level"), live.get("xp"), live.get("xp_next")
        remaining = max(0, floor - xp) if type(floor) is int and type(xp) is int else None
        rows.append({"job_id": job, "name": job_name(job) or f"Profession {job}", "level": level,
                     "target_level": target, "xp": xp, "xp_to_next": remaining,
                     "state": "unknown" if level is None else "complete" if level >= target else "pending"})
    return rows


class _Batch:
    """Track one candidate's dependencies, bag and route without spending shared stock twice."""

    def __init__(self, *, inventory, bank, region, sources, workshops, route, recipes, gathering,
                 levels, item_info, map_id, bank_hops, hunt_sources):
        self.bag = Counter(ingredient_stock(inventory))
        self.bank = Counter(bank or {})
        self.region = region
        self.sources, self.workshops, self.route = sources, workshops, route
        self.recipes, self.gathering, self.levels, self.item_info = recipes, gathering, levels, item_info
        self.map_id, self.bank_hops = map_id, bank_hops
        self.hunt_sources = hunt_sources
        self.weight = inventory.get("weight")
        self.maximum = inventory.get("weight_max")
        self.peak = self.weight
        self.hops = 0
        self.seconds = 0
        self.uncertainty = 0
        self.steps = []
        self.inputs = Counter()
        self.reserved = Counter()
        self.withdrawn = {}

    def weight_change(self, gid, amount):
        weight = self.item_info(gid).get("weight")
        if type(self.weight) is not int or type(weight) is not int:
            self.weight = self.peak = None
            return
        self.weight += amount * weight
        self.peak = max(self.peak, self.weight)

    def destination(self, options):
        usable = [(option, self.route(self.map_id, option["map_id"])) for option in options]
        usable = [(option, hops) for option, hops in usable if type(hops) is int]
        if not usable:
            return None
        return min(usable, key=lambda pair: (pair[1] + pair[0].get("penalty", 0), pair[0]["map_id"]))

    def move(self, destination):
        option, hops = destination
        self.hops += hops
        self.seconds += hops * SECONDS_PER_HOP
        self.uncertainty += option.get("penalty", 0)
        self.map_id = option["map_id"]
        return {key: value for key, value in option.items() if key != "penalty"}

    def gather(self, gid, amount):
        destination = self.destination(self.sources(gid))
        if destination is None:
            return False
        location = self.move(destination)
        self.bag[gid] += amount
        if not self.steps or self.steps[-1]["type"] != "gather" or self.steps[-1]["location"] != location:
            self.steps.append({"type": "gather", "region": self.region, "items": [], "location": location})
        items = self.steps[-1]["items"]
        items[:] = [item for item in items if item["item_id"] != gid]
        items.append({"item_id": gid, "name": self.item_info(gid).get("name"),
                      "quantity": self.bag[gid] + self.reserved[gid]})
        self.weight_change(gid, amount)
        self.seconds += amount * SECONDS_PER_GATHERED_UNIT
        return True

    def withdraw_ingredients(self, missing):
        quantities = {gid: min(amount, self.bank[gid]) for gid, amount in missing.items() if self.bank[gid] > 0}
        hops = self.bank_hops(self.map_id) if quantities and self.bank_hops else None
        if type(hops) is not int:
            return
        if not self.steps or self.steps[-1]["type"] != "withdraw":
            self.steps.append({"type": "withdraw", "items": [], "location": {"evidence": "bank_observation"}})
            self.hops += hops
            self.seconds += hops * SECONDS_PER_HOP + 8
        items = self.steps[-1]["items"]
        for gid, taken in quantities.items():
            self.withdrawn[gid] = self.withdrawn.get(gid, 0) + taken
            self.bag[gid] += taken
            self.bank[gid] -= taken
            self.weight_change(gid, taken)
            items[:] = [item for item in items if item["item_id"] != gid]
            items.append({"item_id": gid, "name": self.item_info(gid).get("name"),
                          "quantity": self.bag[gid] + self.reserved[gid]})

    def acquire(self, gid, amount, ancestors):
        missing = max(0, amount - self.bag[gid])
        if not missing:
            return True
        if _unlocked(self.gathering.get(gid, ()), self.levels) and self.gather(gid, missing):
            return True
        recipe = self.recipes.get(gid)
        if (gid in ancestors or len(ancestors) >= 8 or not recipe
                or self.levels.get(recipe["job_id"], 0) < recipe["level"]):
            destination = self.destination(self.hunt_sources(gid)) if self.hunt_sources else None
            if destination is None:
                return False
            location = self.move(destination)
            self.bag[gid] += missing
            self.weight_change(gid, missing)
            self.seconds += ceil(missing / location["drop_rate"]) * SECONDS_PER_DROP_ATTEMPT
            self.steps.append({"type": "hunt", "item_id": gid, "quantity": self.bag[gid] + self.reserved[gid],
                               "region": location["region"], "name": self.item_info(gid).get("name"),
                               "location": location})
            return True
        return self.craft(recipe, missing, ancestors | {gid})

    def craft(self, recipe, count, ancestors):
        gid = recipe["result_id"]
        ingredients = {ident: quantity * count for ident, quantity in recipe_ingredients(recipe).items()}
        self.inputs.update(ingredients)
        # A nested recipe shares this bag. Protect every direct input already
        # on hand and fetch the bank allocations in one visit before recursing.
        missing = {}
        for ingredient, amount in ingredients.items():
            available = min(amount, self.bag[ingredient])
            self.bag[ingredient] -= available
            self.reserved[ingredient] += available
            if available < amount:
                missing[ingredient] = amount - available
        self.withdraw_ingredients(missing)
        for ingredient, amount in missing.items():
            available = min(amount, self.bag[ingredient])
            self.bag[ingredient] -= available
            self.reserved[ingredient] += available
            missing[ingredient] -= available
        for ingredient, amount in missing.items():
            if not self.acquire(ingredient, amount, ancestors):
                return False
            self.bag[ingredient] -= amount
            self.reserved[ingredient] += amount
        # Ingredients remain in the physical bag until the craft succeeds.
        destination = self.destination(self.workshops(recipe["skill_id"]))
        if destination is None:
            return False
        location = self.move(destination)
        self.steps.append({"type": "craft", "item_id": gid, "name": recipe.get("name"), "quantity": count,
                           "region": self.region, "location": location})
        for ingredient, amount in ingredients.items():
            self.weight_change(ingredient, -amount)
            self.reserved[ingredient] -= amount
        self.bag[gid] += count
        self.weight_change(gid, count)
        self.seconds += count * SECONDS_PER_CRAFT
        return True

def _unloaded_bag(inventory, deposits):
    quantities = {row["uid"]: row["quantity"] for row in deposits}
    remaining = [{**obj, "quantity": obj.get("quantity", 0) - quantities.get(obj.get("uid"), 0)}
                 if obj.get("uid") in quantities else obj for obj in inventory.get("objects") or ()]
    return {**inventory, "objects": remaining, "weight": inventory["weight"] - sum(row["pods_freed"] for row in deposits)}


def plan_profession_batch(targets, *, inventory, jobs, recipes, gathering, sources, workshops, route,
                          item_info, job_name, region, map_id, samples=(), unmeasured=(), bank=None,
                          bank_hops=None, bank_at_pods=None, hunt_sources=None):
    """Rank the next executable batch for any unfinished profession.

    A batch reaches at most the next observed XP threshold. Unknown gains get
    one bounded measurement attempt. Future unlocks require another live plan.
    """
    jobs = {row["job_id"]: row for row in jobs if type(row.get("job_id")) is int}
    goal_rows = _goal_rows(targets, jobs, job_name)
    if all(row["state"] == "complete" for row in goal_rows):
        return {"state": "complete", "targets": goal_rows, "batch": None}
    if inventory.get("observed") is not True:
        return {"state": "waiting", "targets": goal_rows, "batch": None, "reason": "waiting for observed bag stock"}
    levels = {job: live["level"] for job, live in jobs.items() if type(live.get("level")) is int}
    recipes = {recipe["result_id"]: recipe for recipe in recipes}
    stock = ingredient_stock(inventory)
    maximum = inventory.get("weight_max")
    threshold = (maximum * bank_at_pods / 100 if type(maximum) is int and bank_at_pods is not None else None)
    best = None
    for goal in goal_rows:
        if goal["state"] != "pending":
            continue
        ident, level = goal["job_id"], goal["level"]
        unlocked = [recipe for recipe in recipes.values() if recipe["job_id"] == ident and recipe["level"] <= level]
        # Prioritize the stock already available for routine scoring, then
        # bound the expensive recipe-chain and route search per profession.
        shortlisted = sorted(unlocked, key=lambda recipe: (
            sum(max(0, count - stock.get(gid, 0) - (bank or {}).get(gid, 0))
                for gid, count in recipe_ingredients(recipe).items()),
            -recipe["level"], recipe["result_id"]))[:32]
        candidates = [("craft", recipe["result_id"]) for recipe in shortlisted]
        candidates += [("gather", gid) for gid, skills in gathering.items()
                       if any(job == ident and minimum <= level for job, minimum in skills)]
        for kind, gid in candidates:
            estimate = profession_estimate(samples, kind, gid, ident, level)
            xp_per_unit = estimate["xp_per_unit"]
            if xp_per_unit == 0 or (xp_per_unit is None and (kind, gid, ident, level) in unmeasured):
                continue
            if xp_per_unit is None and kind == "craft" and "xp_ratio" in recipes[gid]:
                from .profession_guide import craft_xp

                xp_per_unit = craft_xp(recipes[gid], level)
                if not xp_per_unit:
                    continue
                estimate = {"xp_per_unit": xp_per_unit, "samples": 0, "evidence": "guide_estimate"}
            count = min(MAX_BATCH, max(1, ceil(goal["xp_to_next"] / xp_per_unit))) if xp_per_unit and goal["xp_to_next"] else 1
            for attempt in dict.fromkeys((count, max(1, count // 2), 1)):
                def build(bag, available_bank):
                    candidate = _Batch(inventory=bag, bank=available_bank, region=region, sources=sources,
                                       workshops=workshops, route=route, recipes=recipes, gathering=gathering,
                                       levels=levels, item_info=item_info, map_id=map_id, bank_hops=bank_hops,
                                       hunt_sources=hunt_sources)
                    ready = candidate.gather(gid, attempt) if kind == "gather" else candidate.craft(recipes[gid], attempt, {gid})
                    return candidate if ready else None

                options = [candidate for stock_option in ([{}, bank] if bank else [{}])
                           if (candidate := build(inventory, stock_option)) is not None]
                if not options:
                    continue
                batch = min(options, key=lambda candidate: (
                    type(candidate.peak) is int and type(maximum) is int and candidate.peak > maximum,
                    candidate.seconds + candidate.uncertainty, candidate.hops))
                initial = stock
                if threshold is not None and type(batch.peak) is int and batch.peak >= threshold and bank_hops:
                    # Preserve every reachable dependency and the starting
                    # stock of this batch's training resource across a detour.
                    reserved = dict(batch.inputs)
                    if kind == "gather":
                        reserved[gid] = stock.get(gid, 0)
                    deposits = [row for row in bank_deposits(inventory, {"all_resources": True}, reserved)
                                if row.get("pods_freed")]
                    trip_hops = bank_hops(map_id) if deposits else None
                    if type(trip_hops) is int:
                        bag_after = _unloaded_bag(inventory, deposits)
                        bank_after = Counter(bank or {})
                        totals = Counter()
                        for item in deposits:
                            totals[item["item_id"]] += item["quantity"]
                        bank_after.update(totals)
                        alternative = build(bag_after, bank_after)
                        if alternative and type(alternative.peak) is int and alternative.peak < batch.peak:
                            batch = alternative
                            initial = ingredient_stock(bag_after)
                            batch.hops += trip_hops
                            batch.seconds += trip_hops * SECONDS_PER_HOP + 8
                            batch.steps.insert(0, {"type": "bank", "items": [
                                {"item_id": item, "quantity": qty, "name": item_info(item).get("name")}
                                for item, qty in sorted(totals.items())],
                                                   "reserve_items": reserved, "location": {"evidence": "pods_projection"}})
                if type(batch.peak) is int and type(maximum) is int and batch.peak > maximum:
                    continue
                predicted = xp_per_unit * attempt if xp_per_unit is not None else None
                score = (predicted is None, (batch.seconds + batch.uncertainty) / max(predicted or 1, 1),
                         batch.hops, ident, gid)
                if best is None or score < best[0]:
                    best = score, {"job_id": ident, "kind": kind, "item_id": gid, "quantity": attempt,
                                   "name": item_info(gid).get("name") or str(gid), "xp": predicted, "xp_estimate": estimate,
                                   "seconds": batch.seconds, "time_evidence": "estimated_action_and_map_hop_costs",
                                   "peak_pods": batch.peak, "map_hops": batch.hops, "steps": batch.steps,
                                   "ingredients": [{"item_id": item, "quantity": qty, "bag": initial.get(item, 0),
                                                    "bank": batch.withdrawn.get(item, 0),
                                                    "name": item_info(item).get("name") or str(item)}
                                                   for item, qty in sorted(batch.inputs.items())]}
                break
    unknown = any(goal["state"] == "unknown" for goal in goal_rows)
    if best is None:
        return {"state": "waiting" if unknown else "blocked", "targets": goal_rows, "batch": None,
                "reason": "waiting for observed profession levels" if unknown else
                "no eligible reachable recipe or gathering route fits the observed stock and pods"}
    return {"state": "planned", "targets": goal_rows, "batch": best[1]}
