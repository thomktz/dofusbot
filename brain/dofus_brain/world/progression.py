"""Evidence-based difficulty updates for durable level farming jobs."""
from __future__ import annotations

from typing import Any
from time import time
import json


def adjust_farm_level_after_defeat(job: dict[str, Any], reward: dict[str, Any], *,
                                   defeated_total_level: int | None = None) -> int | None:
    """Lower an explicit total-level ceiling only for a confirmed defeat."""
    maximum = job.get("user_max_total_level")
    minimum = job.get("user_min_total_level", 1)
    if reward.get("outcome") != 0 or not isinstance(maximum, int) or not isinstance(minimum, int):
        return None
    ceiling = min(maximum, defeated_total_level) if type(defeated_total_level) is int and defeated_total_level > 0 else maximum
    lowered = max(minimum, ceiling - 5)
    if lowered == maximum:
        return None
    job["user_max_total_level"] = lowered
    job.pop("user_total_level_baseline", None)
    return lowered


def record_progression_fight(job: dict[str, Any], fight: dict[str, Any], reward: dict[str, Any], character: dict[str, Any]) -> bool:
    plan = job.get("progression")
    if not isinstance(plan, dict) or not fight.get("fight_id"):
        return False
    history = plan.setdefault("observations", [])
    if any(row.get("fight_id") == fight["fight_id"] for row in history):
        return False
    damage, maximum = fight.get("observed_damage"), fight.get("start_hp_max")
    loss = None
    if (fight.get("damage_events_complete") and all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in (damage, maximum))
            and damage >= 0 and maximum > 0):
        # Incoming damage is a conservative difficulty signal even if the
        # character heals. Never infer zero loss from a stale role-play HP.
        loss = round(damage / maximum, 3)
    started = fight.get("started_at")
    duration = round(max(0, time() - started), 1) if isinstance(started, (int, float)) else None
    row = {"fight_id": fight["fight_id"], "outcome": reward.get("outcome"), "hp_loss_fraction": loss, "duration_seconds": duration,
           "xp": reward.get("experience_fight_delta"),
           "map_id": fight.get("map_id"),
           "monster_names": fight.get("monster_names") or [],
           "members": fight.get("members"), "total_level": fight.get("total_level")}
    history.append(row)
    plan["observations_total"] = int(plan.get("observations_total", len(history) - 1)) + 1
    del history[:-30]
    recent = history[-3:]
    current = max(1, min(8, int(plan.get("max_pack_size", 2))))
    level_ratio = max(.5, min(2.0, float(plan.get("max_level_ratio", 1.25))))
    if reward.get("outcome") not in (None, 2) or (loss is not None and loss >= .5):
        current = max(1, current - 1)
        level_ratio = max(.5, round(level_ratio - .2, 2))
        reason = "Recent fight was lost or cost at least half of maximum health."
    elif (len(recent) == 3 and plan.get("last_increase_fight_id") not in {r["fight_id"] for r in recent}
          and all(r.get("outcome") == 2 and r.get("hp_loss_fraction") is not None and r["hp_loss_fraction"] <= .2 for r in recent)):
        current = min(8, current + 1)
        level_ratio = min(2.0, round(level_ratio + .15, 2))
        reason = "Three confirmed wins each cost at most 20% health."
        plan["last_increase_fight_id"] = fight["fight_id"]
    else:
        reason = "Gathering confirmed fight outcomes before changing difficulty."
    if job.get("user_max_pack_size") is not None:
        current = min(current, int(job["user_max_pack_size"]))
    if job.get("user_min_pack_size") is not None:
        minimum = int(job["user_min_pack_size"])
        if current < minimum:
            current = minimum
            reason += f" Keeping the requested minimum of {minimum} monsters per pack."
    if job.get("pack_size_preference") == "none" and job.get("user_max_pack_size") is not None:
        current = int(job["user_max_pack_size"])
    plan.update({"max_pack_size": current, "max_level_ratio": level_ratio, "phase": "farming", "reason": reason})
    job["max_pack_size"] = current
    return True


def summarize_encounters(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Summarize observed compositions without assigning group XP to one mob."""
    groups: dict[tuple[str, ...], list[dict[str, Any]]] = {}
    for row in rows:
        names = tuple(sorted(name for name in row.get("monster_names") or [] if isinstance(name, str) and name))
        if names:
            groups.setdefault(names, []).append(row)
    summary = []
    for names, fights in groups.items():
        xp_fights = [f for f in fights if isinstance(f.get("xp"), (int, float)) and isinstance(f.get("duration_seconds"), (int, float)) and f["duration_seconds"] > 0]
        damage = [f["hp_loss_fraction"] for f in fights if isinstance(f.get("hp_loss_fraction"), (int, float))]
        summary.append({"monsters": list(names), "fights": len(fights), "wins": sum(f.get("outcome") == 2 for f in fights),
                        "mean_damage_fraction": round(sum(damage) / len(damage), 3) if damage else None,
                        "xp_per_minute": round(60 * sum(f["xp"] for f in xp_fights) / sum(f["duration_seconds"] for f in xp_fights), 1) if xp_fights else None,
                        "xp_samples": len(xp_fights),
                        "rate_scope": "attack through result; excludes travel and later recovery"})
    return sorted(summary, key=lambda item: (-item["fights"], item["monsters"]))


async def review_progression(coordinator: Any, account_id: int, goal: str, plan: dict[str, Any]) -> dict[str, Any]:
    """Ask the shared model for a bounded plan grounded in observed fights."""
    history = list(plan.get("observations") or [])[-12:]
    visible = (plan.get("live_context") or {}).get("visible_monsters") or []
    historical_maps = list(plan.get("historical_maps") or [])[:12]
    historical_names = [member.get("name") for item in historical_maps for pack in item.get("packs") or ()
                        for member in pack.get("composition") or () if isinstance(member, dict)]
    names = sorted({name for name in [*(name for row in history for name in row.get("monster_names", [])), *visible, *historical_names]
                    if isinstance(name, str) and name})[:30]
    map_ids = {item.get("map_id") for item in historical_maps if isinstance(item.get("map_id"), int)}
    requested = str(plan.get("user_target") or "").strip()
    if not names:
        label = requested or "matching monsters"
        return {"target": None, "target_map_id": None,
                "reason": f"No verified sightings of {label} are available in the requested region yet.",
                "next_steps": ["Explore the requested region and check live monster packs.",
                               f"Start with packs of at most {int(plan.get('max_pack_size', 2))} monsters."]}
    schema = {"type": "object", "properties": {
        "target": {"type": ["string", "null"]}, "reason": {"type": "string"},
        "target_map_id": {"type": ["integer", "null"]},
        "next_steps": {"type": "array", "items": {"type": "string"}, "maxItems": 4},
    }, "required": ["target", "reason", "next_steps"], "additionalProperties": False}

    def validate(value: Any) -> dict[str, Any]:
        if not isinstance(value, dict) or not isinstance(value.get("reason"), str):
            raise ValueError("invalid progression review")
        target, steps = value.get("target"), value.get("next_steps")
        target_map = value.get("target_map_id")
        if target is not None and target not in names:
            raise ValueError("monster target was not observed")
        if requested and target is not None:
            from .offline_planning import _contains_named_target
            from ..textnorm import norm
            wanted = norm(requested)
            variants = {wanted, wanted[:-1]} if len(wanted) > 3 and wanted.endswith("s") else {wanted}
            if not any(_contains_named_target(target, variant) for variant in variants):
                raise ValueError("monster target does not match the user's requested family")
        if target_map is not None and (isinstance(target_map, bool) or not isinstance(target_map, int) or target_map not in map_ids):
            raise ValueError("suggested map was not present in historical observations")
        if target is not None and target_map is not None:
            selected = next(item for item in historical_maps if item.get("map_id") == target_map)
            seen_names = {member.get("name") for pack in selected.get("packs") or ()
                          for member in pack.get("composition") or () if isinstance(member, dict)}
            if target not in seen_names:
                raise ValueError("suggested monster was not observed on the suggested map")
        if not isinstance(steps, list) or len(steps) > 4 or any(not isinstance(s, str) or len(s) > 180 for s in steps):
            raise ValueError("invalid progression steps")
        if len(value["reason"]) > 300:
            raise ValueError("progression reason is too long")
        label = requested or target or "matching monsters"
        reason = (f"Recorded sightings of {label} are available on map {target_map}; current spawns require a live check."
                  if target_map is not None else f"Reviewing observed {label}; no destination was selected.")
        return {"target": target, "target_map_id": target_map, "reason": reason,
                "next_steps": ["Check the live packs in the requested region.",
                               f"Use packs of at most {int(plan.get('max_pack_size', 2))} monsters, adjusting from confirmed fights."]}

    prompt = ("Plan the next stage of this Dofus leveling goal using only the observed evidence. "
              "Choose target exactly from observed monster names or null to keep exploring. "
              "Optionally choose target_map_id from the historical maps; sightings are old, not proof of current spawns. "
              "If a target family was requested, choose only a monster in that family; do not suggest alternatives. "
              "Do not claim that equipment was equipped or invent XP. Explain uncertainty briefly. "
              + json.dumps({"goal": goal, "requested_family": requested, "live_context": plan.get("live_context"), "max_pack_size": plan.get("max_pack_size"),
                            "observed_monsters": names, "historical_maps": historical_maps,
                            "encounters": summarize_encounters(history), "fights": history}, ensure_ascii=False))
    response = await coordinator.chat_json(account_id, prompt, schema=schema, validate=validate, max_tokens=220)
    return validate(response.data)
