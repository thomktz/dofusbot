"""Reconcile a single rune submission against fresh character observations."""
from .craft_queue import recipe_ingredients
from .inventory_stock import ingredient_stock


def training_pair(data, skill, inventory, level, failures, job_levels):
    """Choose equipment and a basic rune from the installed effects and live bag."""
    catalog = data._table("items")
    stock = ingredient_stock(inventory)
    bag = {}
    for row in inventory.get("objects") or ():
        if row.get("position") == 63:
            bag.setdefault(row.get("gid"), []).append(row)
    compatible = set(skill.get("modifiableItemTypeIds") or ())
    gatherable = {row.get("gatheredRessourceItem") for row in data._table("skills").values()
                  if job_levels.get(row.get("parentJobId"), 0) >= row.get("levelMin", 1)}
    effects = data._table("effects")
    characteristics = data._table("characteristics")
    texts = data._texts()
    runes = {}
    for gid, item in catalog.items():
        if item.get("typeId") != 78 or item.get("level", 201) > level:
            continue
        bounds = data.item_effect_bounds(gid)
        if len(bounds) != 1:
            continue
        effect, power = next(iter(bounds.items()))
        characteristic = characteristics.get((effects.get(effect) or {}).get("characteristic")) or {}
        if power > 0 and (label := texts.get(characteristic.get("nameId"))):
            runes.setdefault(effect, []).append((power, gid, label))
    best = None
    for gid, item in catalog.items():
        if item.get("typeId") not in compatible or not 1 <= item.get("level", 201) <= level:
            continue
        rows = bag.get(gid, [])
        if rows and (len(rows) != 1 or rows[0].get("quantity") != 1 or type(rows[0].get("uid")) is not int):
            continue
        supply = 0 if rows else 3
        missing_units = 0
        if not rows and item.get("craftFeasibleCriterion") in (None, "", "SC!5|ST!5"):
            recipe = data.recipe_info(gid)
            if recipe and type(recipe.get("level")) is int and job_levels.get(recipe["job_id"], 0) >= recipe["level"]:
                missing = {ingredient: required - stock.get(ingredient, 0)
                           for ingredient, required in recipe_ingredients(recipe).items()
                           if stock.get(ingredient, 0) < required}
                if missing.keys() <= gatherable:
                    supply = 2 if missing else 1
                    missing_units = sum(missing.values())
        for effect, cap in data.item_effect_bounds(gid).items():
            if cap <= 0:
                continue
            for power, rune, label in runes.get(effect, ()):
                if failures.get(f"{gid}:{rune}", 0) >= 3:
                    continue
                # Prefer tuning a natural stat within its range. Avoid buying
                # disposable equipment for a pairing that requires overmaging.
                if not rows and power > cap:
                    continue
                score = (power > cap, supply, not stock.get(rune), missing_units,
                         level - item["level"], power, gid, rune, label)
                if best is None or score < best:
                    best = score
    if best is None:
        return None
    _, supply, _, _, _, _, equipment, rune, characteristic = best
    pair = {"item_id": equipment, "rune_id": rune, "characteristic": characteristic}
    if supply in (1, 2):
        pair["craft_equipment"] = True
    return pair


def forgemage_receipt(checkpoint, snapshot):
    inventory = snapshot.get("inventory") or {}
    if inventory.get("observed") is not True:
        return None
    spent = checkpoint["runes"] - ingredient_stock(inventory).get(checkpoint["rune_id"], 0)
    if spent != 1:
        return None
    job = next((row for row in snapshot.get("jobs") or () if row["job_id"] == checkpoint["job_id"]), None)
    if job is None or type(job.get("xp")) is not int:
        return None
    gained = job["xp"] - checkpoint["xp"]
    if gained > 0 and (job.get("update_offset") or 0) > checkpoint["offset"]:
        outcome = "xp_gained"
    else:
        result = snapshot.get("forgemage_result") or {}
        if (gained != 0 or checkpoint.get("item_uid") is None or result.get("item_uid") != checkpoint["item_uid"]
                or result.get("item_id") != checkpoint.get("item_id")
                or result.get("offset", -1) <= checkpoint.get("result_offset", -1)
                or result.get("status") != 1):
            return None
        outcome = "failed"
    return {"outcome": outcome, "runes_spent": 1, "xp_before": checkpoint["xp"], "xp_after": job["xp"],
            "xp_gained": gained, "level": job["level"]}
