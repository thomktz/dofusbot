"""Session counters derived from observed character and inventory snapshots."""
from __future__ import annotations

from typing import Any, Callable

from ..textnorm import norm


def observe_gathering_session(job, payload, item_name, job_name):
    """Track server harvest receipts and profession XP on the live character."""
    ident = (payload.get("character") or {}).get("entity_id")
    port = (payload.get("flow") or {}).get("client_port")
    if ident is None or port is None:
        return False
    stats = job.setdefault("stats", {})
    previous = stats.get("gathering_checkpoint") or {}
    if previous.get("character_id", ident) != ident:
        return False
    events = payload.get("profession_events") or ()
    offset = max((event["offset"] for event in events), default=-1)
    xp = {str(row["job_id"]): row["xp"] for row in payload.get("jobs") or ()
          if type(row.get("job_id")) is int and type(row.get("xp")) is int}
    if previous.get("port") == port:
        old_offset = previous["offset"]
        if offset < old_offset:
            return False
        for event in events:
            if event["offset"] <= old_offset or event.get("kind") != "gather":
                continue
            gid = event["item_id"]
            resources = stats.setdefault("harvested_resources", {})
            row = resources.setdefault(str(gid), {"name": item_name(gid) or str(gid), "quantity": 0, "nodes": 0})
            row["quantity"] += event["quantity"]
            row["nodes"] += 1
            stats["nodes_harvested"] = stats.get("nodes_harvested", 0) + 1
        for gid, value in xp.items():
            old = previous["xp"].get(gid)
            if old is not None and value > old:
                row = stats.setdefault("profession_xp", {}).setdefault(
                    gid, {"name": job_name(int(gid)) or gid, "xp": 0})
                row["xp"] += value - old
        xp = {**previous["xp"], **xp}
    checkpoint = {"character_id": ident, "port": port, "offset": offset, "xp": xp}
    if checkpoint == previous:
        return False
    stats["gathering_checkpoint"] = checkpoint
    return True


def observe_farming_stats(job: dict[str, Any], payload: dict[str, Any], item_name: Callable[[int], str | None]) -> bool:
    character = payload.get("character") or {}
    character_id = character.get("entity_id")
    if character_id is None:
        return False
    stats = job.setdefault("stats", {})
    previous = dict(stats)
    if stats.get("character_id") not in (None, character_id):
        return False
    stats["character_id"] = character_id
    xp = character.get("experience")
    if isinstance(xp, int) and not isinstance(xp, bool) and xp >= 0:
        if stats.get("xp_tracking_version") != 2:
            # Older sessions saved the level floor as XP. It cannot be used
            # as a baseline for actual XP, so start a clearly partial count.
            stats["xp_partial"] = "xp_start" in stats
            stats["xp_start"] = xp
            stats["xp_tracking_version"] = 2
        stats.setdefault("xp_start", xp)
        stats["xp_current"] = xp
        stats["xp_gained"] = max(0, xp - stats["xp_start"]) if xp >= stats["xp_start"] else None
    inventory = payload.get("inventory") or {}
    if job.get("target_kind") == "resource" and inventory.get("observed") is True:
        quantities: dict[str, int] = {}
        names: dict[str, str] = {}
        wanted = norm(str(job.get("resource") or ""))
        for item in inventory.get("objects") or ():
            gid, amount = item.get("gid"), item.get("quantity")
            if not isinstance(gid, int) or not isinstance(amount, int):
                continue
            key = str(gid)
            quantities[key] = quantities.get(key, 0) + max(0, amount)
            if key not in names:
                names[key] = str(item.get("name") or "")
        old = stats.get("inventory_previous")
        gains = dict(stats.get("resource_gains") or {})
        if isinstance(old, dict):
            for gid, amount in quantities.items():
                delta = amount - int(old.get(gid, 0))
                name = names.get(gid, "") or (str(item_name(int(gid)) or "") if delta > 0 else "")
                if delta > 0 and name and (not wanted or wanted in norm(name)):
                    prior = gains.get(gid) or {"name": name, "quantity": 0}
                    gains[gid] = {"name": name, "quantity": int(prior["quantity"]) + delta}
        stats["resource_gains"] = gains
        stats["inventory_previous"] = quantities
        stats["inventory_observed"] = True
    return stats != previous
