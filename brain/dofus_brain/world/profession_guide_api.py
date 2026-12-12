"""Build a read-only guide from one character's observed levels and bag."""
from collections import defaultdict
from functools import lru_cache
import json

from ..paths import brain_home
from .inventory_stock import ingredient_stock
from .profession_guide import BREEDER_JOB, GuideCatalog, ProfessionGuide
from .profession_guide_bank import bank_guide, choose_workshop_order, item_weight


@lru_cache(maxsize=1)
def guide_catalog(data):
    return GuideCatalog(data)


def profession_guide_status(catalog, snapshot):
    character = snapshot.get("character") or {}
    inventory = snapshot.get("inventory") or {}
    observed = {row["job_id"]: row for row in snapshot.get("jobs") or ()
                if type(row.get("level")) is int and 1 <= row["level"] <= 200}
    return {
        "character_id": character.get("entity_id"),
        "character_name": character.get("name"),
        "inventory_observed": inventory.get("observed") is True,
        "jobs": [{"job_id": job, "name": name, "level": observed.get(job, {}).get("level"),
                  "xp": observed.get(job, {}).get("xp"), "xp_floor": observed.get(job, {}).get("xp_floor"),
                  "xp_next": observed.get(job, {}).get("xp_next")}
                 for job, name in catalog.jobs.items()],
    }


@lru_cache(maxsize=1)
def _recipe_preferences():
    path = brain_home() / "data" / "profession-guide-preferences.json"
    if not path.is_file():
        return {}, None
    data = json.loads(path.read_text(encoding="utf-8"))
    preferences = defaultdict(set)
    for job, start, end, gid in data["recipe_ranges"]:
        for level in range(start, end + 1):
            preferences[job, level].add(gid)
    return preferences, data["source"]


def build_profession_guide(catalog, snapshot, targets, *, working_pods=None):
    status = profession_guide_status(catalog, snapshot)
    if status["character_id"] is None or not status["inventory_observed"]:
        raise ValueError("A character and its inventory must be observed before making a guide.")
    if unknown := targets.keys() - catalog.jobs.keys():
        raise ValueError(f"Unknown profession IDs: {sorted(unknown)}")
    levels = {row["job_id"]: row["level"] for row in status["jobs"] if row["level"] is not None}
    if missing := targets.keys() - levels.keys():
        names = ", ".join(catalog.jobs[job] for job in sorted(missing))
        raise ValueError(f"Waiting for levels from Dofus for {names}.")

    inventory = snapshot["inventory"]
    stock = {gid: quantity for gid, quantity in ingredient_stock(inventory).items() if quantity > 0}
    maximum, current = inventory.get("weight_max"), inventory.get("weight")
    capacity = None
    if type(maximum) is int and type(current) is int and 0 <= current <= maximum:
        removable = sum(count * (item_weight(catalog, gid) or 0) for gid, count in stock.items())
        capacity = max(0, min(maximum, maximum - current + removable))
    if working_pods is not None:
        if type(working_pods) is not int or working_pods <= 0:
            raise ValueError("The working pods budget must be a positive whole number.")
        capacity = working_pods if capacity is None else min(working_pods, capacity)
    preferences, source = _recipe_preferences()
    guide = ProfessionGuide(catalog, levels=levels, inventory=stock, preferences=preferences,
                            observed_xp={row["job_id"]: row["xp"] for row in status["jobs"]},
                            quotes=(snapshot.get("market") or {}).get("arbitrage_quotes"),
                            include_breeder=BREEDER_JOB in targets)
    bands = guide.build(targets, 20)
    if capacity:
        for band in bands:
            band["ordered_steps"] = choose_workshop_order(guide, band, capacity)
    projected = guide.level_snapshot()
    return {
        **status, "preference_source": source, "bank_capacity": capacity,
        "targets": [{"job_id": job, "name": catalog.jobs[job], "level": levels[job], "target_level": level,
                     "projected_level": projected[job]} for job, level in targets.items()],
        "inventory_used": [{"item_id": gid, "name": catalog.name(gid), "used": quantity, "in_bag": stock[gid]}
                           for gid, quantity in sorted(guide.bag_used.items(), key=lambda row: catalog.name(row[0]))],
        "bands": [{"start": band["start"], "end": band["end"],
                   "guide": "\n".join(guide.render(band, ordered_steps=band.get("ordered_steps"))),
                   "bank": "\n".join(bank_guide(guide, band, bands[index + 1:], capacity,
                                                ordered_steps=band.get("ordered_steps"))) if capacity else None}
                  for index, band in enumerate(bands)],
    }
