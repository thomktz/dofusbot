"""Observed profession XP and action measurements."""
from __future__ import annotations

from collections import defaultdict


def receipt_xp_samples(events, gathering, recipes):
    """Attribute a job update to the sole matching action since its last XP update."""
    jobs = {}
    pending = defaultdict(list)
    ambiguous_jobs = set()
    samples = []
    for event in events:
        kind = event["kind"]
        if kind == "boundary":
            if event["scope"] == "map":
                pending.clear()
                ambiguous_jobs.clear()
            else:
                for job, actions in pending.items():
                    pending[job] = [row for row in actions if row["kind"] != "craft"]
        elif kind in {"gather", "craft"}:
            gid = event["item_id"]
            if kind == "gather":
                possible = {job for job, _ in gathering.get(gid, ())}
                if len(possible) != 1:
                    ambiguous_jobs.update(possible)
                    continue
                job = next(iter(possible))
            else:
                job = recipes.get(gid)
            if job in jobs:
                pending[job].append(event)
        elif kind == "xp":
            if len(event["jobs"]) > 1:
                pending.clear()
                ambiguous_jobs.clear()
            for row in event["jobs"]:
                job = row["job_id"]
                before = jobs.get(job)
                actions = pending.pop(job, [])
                if (before and job not in ambiguous_jobs and len(actions) == 1
                        and row["level"] >= before["level"] and row["xp"] >= before["xp"]
                        and 0 < event["offset"] - actions[0]["offset"] <= 8192):
                    action = actions[0]
                    samples.append({"kind": action["kind"], "item_id": action["item_id"], "job_id": job,
                                    "level": before["level"], "xp": row["xp"] - before["xp"],
                                    "quantity": action["quantity"], "actions": 1, "receipt_offset": action["offset"],
                                    "xp_offset": event["offset"], "evidence": "passive_receipt"})
                ambiguous_jobs.discard(job)
                jobs[job] = row
    return samples


def profession_observation(result, job_id):
    if type(job_id) is not int:
        return None
    for job in result.get("jobs") or ():
        if job.get("job_id") == job_id and all(type(job.get(key)) is int for key in ("level", "xp", "update_offset")):
            return {**job, "client_port": (result.get("flow") or {}).get("client_port")}
    return None


def xp_measurement(before, after):
    """Measure absolute gain across level boundaries with a fresh job update."""
    if (before is None or after is None or before["job_id"] != after["job_id"]
            or before["client_port"] != after["client_port"]
            or after["update_offset"] <= before["update_offset"]
            or after["level"] < before["level"] or after["xp"] < before["xp"]):
        return None
    return after["xp"] - before["xp"]
