"""Small, explicit deterministic job classifications for the supervisor.

Jobs are intentionally conservative: an unrecognised request remains a
general supervisor task instead of guessing an irreversible game action.
"""
from __future__ import annotations

import re
from time import time
from typing import Any


def _apply_level_progression(goal: str, result: dict[str, Any]) -> None:
    """Attach the explicit character-level target after monster classification."""
    level_goal = re.search(r"\b(?:reach|get to|attain|atteindre|atteins)\s+(?:the\s+)?(?:level|niveau|lvl)\s*(\d+)\b", goal.casefold())
    if result.get("target_kind") != "monster" or level_goal is None:
        return
    level = int(level_goal.group(1))
    if not 1 <= level <= 200:
        return
    result["target_level"] = level
    result.setdefault("progression", {"phase": "assessment", "max_pack_size": 2, "max_level_ratio": 1.25,
                                      "observations": [], "reason": "Start with small packs and assess confirmed fights."})
    result.setdefault("min_pack_size", 1)
    result.setdefault("max_pack_size", 2)


_LOCATION_END = r"(?=\s+(?:for|pendant|during)\b|[,.!?;]|$)"


def validated_farming_limits(value: dict[str, Any]) -> dict[str, int | None]:
    """Validate user-entered limits before either applying or queueing them."""
    keys = ("min_level", "max_level", "min_size", "max_size")
    if not isinstance(value, dict) or set(value) - {"fight_hp_percent"} != set(keys):
        raise ValueError("provide minimum and maximum group levels and pack sizes")
    result = {}
    for key in keys:
        n = value[key]
        upper = 8 if key.endswith("size") else 1600
        if n is not None and (type(n) is not int or not 1 <= n <= upper):
            raise ValueError(f"{key} must be empty or between 1 and {upper}")
        result[key] = n
    for low, high in (("min_level", "max_level"), ("min_size", "max_size")):
        if result[low] is not None and result[high] is not None and result[low] > result[high]:
            raise ValueError(f"{low} cannot exceed {high}")
    if "fight_hp_percent" in value:
        hp = value["fight_hp_percent"]
        if type(hp) is not int or not 1 <= hp <= 100:
            raise ValueError("Fight health threshold must be a whole percentage from 1 to 100")
        result["fight_hp_percent"] = hp
    return result


def apply_farming_limits(spec: dict[str, Any], limits: dict[str, Any], character_level: int | None = None) -> None:
    limits = validated_farming_limits(limits)
    if "fight_hp_percent" in limits:
        spec["fight_hp_percent"] = limits["fight_hp_percent"]
    for source, destination in (("min_level", "user_min_total_level"), ("max_level", "user_max_total_level"),
                                ("min_size", "user_min_pack_size"), ("max_size", "user_max_pack_size"),
                                ("min_size", "min_pack_size"), ("max_size", "max_pack_size")):
        if limits[source] is None:
            spec.pop(destination, None)
        else:
            spec[destination] = limits[source]
    if limits["max_level"] is not None and character_level and character_level > 0:
        spec["user_total_level_baseline"] = int(character_level)
    if limits["min_size"] is None:
        spec["min_pack_size"] = 1
    # Old hunt decisions may have been made against different criteria.
    spec.pop("regional_target_map", None)


def apply_pack_steering(text: str, spec: dict[str, Any]) -> bool:
    """Apply an explicit pack-size range to the persistent farming contract."""
    if spec.get("target_kind") != "monster":
        return False
    level = re.search(r"\b(?:max(?:imum)?\s+)?(?:total\s+level|(?:pack|group|mob)\s+(?:total\s+)?level)\s*(?:of|:|=|to|at)?\s*(\d{1,4})\b", text.casefold())
    applied_level = False
    if level:
        value = int(level.group(1))
        if 1 <= value <= 1600:
            spec["user_max_total_level"] = value
            applied_level = True
    match = re.search(r"\b([1-8])\s*(?:-|–|—|to|à)\s*([1-8])\b", text.casefold())
    if not match:
        return applied_level
    low, high = sorted(map(int, match.groups()))
    spec.update({"min_pack_size": low, "max_pack_size": high,
                 "user_min_pack_size": low, "user_max_pack_size": high})
    if re.search(r"\b(?:no|without) (?:pack[- ]?)?size preference\b|\bno preference\b", text.casefold()):
        spec["pack_size_preference"] = "none"
    progression = spec.get("progression")
    if isinstance(progression, dict):
        progression["max_pack_size"] = high
    return True


async def apply_pack_steering_with_model(coordinator: Any, account_id: int, text: str, spec: dict[str, Any]) -> bool:
    if apply_pack_steering(text, spec):
        return True
    if spec.get("target_kind") != "monster":
        return False
    schema = {"type": "object", "properties": {
        "min_size": {"type": ["integer", "null"]}, "max_size": {"type": ["integer", "null"]}},
        "required": ["min_size", "max_size"], "additionalProperties": False}
    def validate(value: Any) -> dict[str, Any]:
        if not isinstance(value, dict):
            raise ValueError("invalid pack steering")
        for key in ("min_size", "max_size"):
            n = value.get(key)
            if n is not None and (type(n) is not int or not 1 <= n <= 8):
                raise ValueError("invalid pack size")
        return value
    reply = await coordinator.chat_json(account_id,
        "Extract only explicit monster pack minimum and maximum sizes from this instruction. "
        "Use null for unspecified limits. Do not infer values or other instructions: " + text,
        schema=schema, validate=validate, max_tokens=100)
    data = validate(reply.data)
    low, high = data.get("min_size"), data.get("max_size")
    if low is None and high is None:
        return False
    # A model response must be grounded in numbers actually stated by the user.
    stated = {int(n) for n in re.findall(r"\b[1-8]\b", text)}
    if any(n not in stated for n in (low, high) if n is not None):
        return False
    low = low if low is not None else int(spec.get("user_min_pack_size", 1))
    high = high if high is not None else int(spec.get("user_max_pack_size", spec.get("max_pack_size", 8)))
    if low > high:
        return False
    return apply_pack_steering(f"{low}-{high}", spec)


def requested_region(goal: str) -> str | None:
    """Return the human location scope in a farming request.

    The local game-data resolver decides whether a name exists.  Keeping the
    words here prevents a subarea such as ``Paturages`` from silently being
    widened to its parent island.
    """
    source = str(goal or "").strip()
    match = re.search(
        rf"\b(?:all\s+over|throughout|in|around|dans|au|aux|à|a)\s+(?:les?\s+)?([\wàâçéèêëîïôûùüÿñæœ'’ -]+?){_LOCATION_END}",
        source,
        flags=re.IGNORECASE,
    )
    if match:
        value = match.group(1).strip(" '\u2019-")
        if value:
            return value
    # Backwards-compatible fallback for terse requests such as "Incarnam
    # mobs", where there is no preposition to delimit a location phrase.
    lowered = source.casefold()
    for known in ("incarnam", "astrub"):
        if known in lowered:
            return known
    return None


def classify_goal(goal: str) -> str:
    text = str(goal or "").casefold()
    if re.search(r"\b(?:reach|get to|attain|atteindre|atteins)\s+(?:the\s+)?(?:level|niveau|lvl)\s*\d+", text) and re.search(r"\b(?:mobs?|monsters?|monstres?|kill(?:ing)?|combat|fights?)\b", text):
        return "farming"
    # A time-bounded request to kill monsters describes repeated farming,
    # including when a place name appears in the same sentence.
    if (re.search(r"\b(?:kill|killing|hunt|hunting|tuer|chasser|combattre|fight|fighting)\b", text)
            and re.search(r"\b(?:mobs?|monsters?|monstres?|packs?|pious?)\b", text)
            and re.search(r"\b(?:for|pendant|during)\s+\d+(?:[.,]\d+)?\s*(?:hours?|hrs?|h|minutes?|mins?|mn)\b", text)):
        return "farming"
    if any(phrase in text for phrase in ("farm mobs", "farming mobs", "farm monsters", "farming monsters", "farm monstre", "farm combat")):
        # Repeated mob farming is a regional gathering job, not a one-off
        # combat request.  The combat solver still owns each actual fight.
        return "farming"
    # A place is a scope, not a job.  "farm wheat in Incarnam" must not turn
    # into questing merely because the word Incarnam appears in the request.
    if any(word in text for word in ("farm", "récolt", "recolt", "harvest", "gather", "blé", "wheat")):
        return "farming"
    if any(word in text for word in ("quête", "quetes", "quest", "success", "succès")):
        return "questing"
    if any(word in text for word in ("combat", "fight", "kill", "mob", "monster", "monstre")):
        return "combat"
    return "supervisor"


async def classify_goal_with_model(coordinator: Any, account_id: int, goal: str) -> str:
    """Choose the top-level job from the complete user request, before dispatch."""
    kinds = ("questing", "farming", "combat", "supervisor")
    schema = {"type": "object", "properties": {"job_kind": {"type": "string", "enum": list(kinds)}},
              "required": ["job_kind"], "additionalProperties": False}
    prompt = ("Classify the user's Dofus request as one job: questing for quests or achievements; "
              "farming for repeated gathering or monster fights over time, an area, or to gain levels; "
              "combat for one fight; supervisor for other or unclear requests. Place names are scope, "
              "not evidence of a quest. Do not choose a quest merely because the player has one. "
              "Return JSON with job_kind only. User request: " + goal)
    def validate(value: Any) -> dict[str, Any]:
        if not isinstance(value, dict) or value.get("job_kind") not in kinds:
            raise ValueError("invalid goal job kind")
        return value
    response = await coordinator.chat_json(account_id, prompt, schema=schema, validate=validate, max_tokens=100)
    return validate(response.data)["job_kind"]


def requested_resource(goal: str) -> str | None:
    """Extract a narrow resource hint suitable for ``farming_candidates``."""
    text = str(goal or "").casefold()
    for needle, resource in (("wheat", "blé"), ("blé", "blé"), ("ash", "frêne"), ("frene", "frêne")):
        if needle in text:
            return resource
    match = re.search(r"(?:farm|harvest|gather|récolter|recolter)\s+([\wàâçéèêëîïôûùüÿñæœ-]+)", text)
    return match.group(1) if match else None


def requested_challenge_bonus(goal: str) -> str:
    """Classify explicit reward intent; an unspecified farm stays automatic."""
    text = str(goal or "").casefold()
    if re.search(r"\b(?:drops?|loot|butin|ressources?|resources?)\b", text):
        return "drop"
    if re.search(r"\b(?:xp|experience|expérience|levelling|leveling)\b", text) or re.search(
        r"\b(?:reach|get to|gain|attain|achieve|atteindre|atteins|passer|monter)\s+(?:(?:au|le)\s+)?(?:level|niveau)\b|\blevel\s+up\b",
        text,
    ):
        return "xp"
    return "auto"


def requested_monster(goal: str) -> str | None:
    """Extract a monster-family hint without pretending it is an exact ID.

    The live map remains authoritative for the actual group and member IDs.
    This simply lets a durable farming job say e.g. ``farm tofu in Incarnam``
    instead of treating every visible group as interchangeable.
    """
    text = str(goal or "").casefold()
    patterns = (
        r"(?:mobs?|monsters?|monstres?)\s+(?:of\s+|de\s+type\s+)?([\wàâçéèêëîïôûùüÿñæœ-]+)",
        r"(?:farm(?:ing)?|hunt(?:ing)?|kill(?:ing)?|chasse(?:r)?|tuer)\s+(?:des?\s+|du\s+|de\s+|the\s+)?([\wàâçéèêëîïôûùüÿñæœ-]+)",
    )
    for pattern in patterns:
        match = re.search(pattern, text)
        if match:
            value = match.group(1)
            # Location/preposition words are not monster families.  In
            # particular, ``farm mobs in Incarnam`` previously became a hunt
            # for the imaginary species "in" and skipped every real pack.
            if value not in {"mob", "mobs", "monster", "monsters", "monstre", "monstres", "combat",
                             "in", "dans", "near", "près", "a", "à", "the", "incarnam", "astrub",
                             "all", "any", "every", "throughout", "around", "partout", "tous", "toutes"}:
                return value
    return None


def farming_job_spec(goal: str, *, now: int | None = None) -> dict[str, Any]:
    """Turn a human farming request into a small, durable job contract.

    Location words scope the job; they do not change it into a quest.  The
    actual map-to-map route still has to be backed by a learned/static resource
    atlas rather than invented by a language model.
    """
    text = str(goal or "").casefold()
    duration_minutes: int | None = None
    match = re.search(r"(?:for|pendant)\s+(\d+(?:[.,]\d+)?)\s*(hours?|hrs?|h|minutes?|mins?|mn)\b", text)
    if match:
        quantity = float(match.group(1).replace(",", "."))
        unit = match.group(2)
        duration_minutes = max(1, round(quantity * 60 if unit.startswith(("h", "hour")) else quantity))
    region = requested_region(goal)
    started_at = int(time() if now is None else now)
    mob_mode = any(word in text for word in ("mob", "monster", "monstre", "hunt", "chasse", "tuer", "kill"))
    result: dict[str, Any] = {
        "engine": "deterministic_regional",
        "llm_role": "supervise_exceptions_only",
        "target_kind": "monster" if mob_mode else "resource",
        "resource": None if mob_mode else requested_resource(goal),
        "monster": requested_monster(goal) if mob_mode else None,
        "region": region,
        "duration_minutes": duration_minutes,
        "fight_hp_percent": 95 if re.search(r"\bfast[ -]farm(?:ing)?\b", text) else 100,
        "started_at": started_at,
        # Dynamic sightings, visit timestamps and readiness are deliberately
        # stored inside the durable job contract.  A backend restart must not
        # make a two-hour route forget every map it has already inspected.
        "map_memory": {},
    }
    if mob_mode:
        result["challenge_bonus"] = requested_challenge_bonus(goal)
        if re.search(r"\b(?:random|aleatoire|aléatoire)\s+challenges?\b|\bchallenges?\s+(?:random|aleatoire|aléatoire)\b", text):
            result["challenge_selection"] = "random"
    _apply_level_progression(goal, result)
    level_range = re.search(r"\b(?:total\s+)?(?:group|pack|mob|monster)\s+levels?\s*(?:of\s+)?(\d+)\s*(?:-|–|to|à)\s*(\d+)", text)
    if mob_mode and level_range:
        low_level, high_level = sorted(map(int, level_range.groups()))
        if 1 <= low_level <= high_level <= 1600:
            result["user_min_total_level"] = low_level
            result["user_max_total_level"] = high_level
    if mob_mode and re.search(r"\b(?:any|no matter|regardless of)\s+(?:pack |group )?size\b", text):
        result.update({"min_pack_size": 1, "max_pack_size": 8, "pack_size_preference": "none"})
    pack_range = re.search(r"\bpacks?\s+(?:of\s+)?(\d+)\s*(?:-|–|to|à)\s*(\d+)\s*(?:monsters?|mobs?|memb(?:ers|res)|pious?)\b", text)
    if mob_mode and pack_range:
        low, high = sorted(map(int, pack_range.groups()))
        if 1 <= low <= high <= 8:
            result["min_pack_size"] = low
            result["max_pack_size"] = high
            result["user_min_pack_size"] = low
            result["user_max_pack_size"] = high
            if isinstance(result.get("progression"), dict):
                result["progression"]["max_pack_size"] = high
    if duration_minutes is not None:
        result["ends_at"] = started_at + duration_minutes * 60
    return result


async def parse_farming_with_model(coordinator: Any, account_id: int, goal: str, spec: dict[str, Any]) -> dict[str, Any]:
    """Interpret the user's farming request once, retaining a validated job contract."""
    schema = {"type": "object", "properties": {
        "target_kind": {"type": "string", "enum": ["monster", "resource"]},
        "target": {"type": ["string", "null"]},
        "region": {"type": ["string", "null"]},
        "duration_minutes": {"type": ["number", "null"]},
        "challenge_bonus": {"type": "string", "enum": ["xp", "drop", "auto"]},
    }, "required": ["target_kind", "target", "region", "duration_minutes"], "additionalProperties": False}
    prompt = ("Interpret this Dofus farming request. Return only the requested target kind, "
              "specific monster or resource (null means any monster), region, and duration in minutes. "
              "'all over Incarnam' is a region, never a monster named all. "
              "For challenge_bonus, use xp for leveling, drop for collecting monster loot, "
              "or auto if the reward intent is unclear. Do not invent a target, place, or duration. Request: " + goal)
    def validate(value: Any) -> dict[str, Any]:
        if not isinstance(value, dict) or value.get("target_kind") not in {"monster", "resource"}:
            raise ValueError("invalid farming target kind")
        for key in ("target", "region"):
            if value.get(key) is not None and not isinstance(value[key], str):
                raise ValueError(f"invalid {key}")
        duration = value.get("duration_minutes")
        if duration is not None and (isinstance(duration, bool) or not isinstance(duration, (int, float)) or not 1 <= duration <= 1440):
            raise ValueError("invalid duration")
        return value
    response = await coordinator.chat_json(account_id, prompt, schema=schema, validate=validate, max_tokens=160)
    data = validate(response.data)
    result = dict(spec)
    if result.get("challenge_bonus_source") != "user" and result.get("challenge_bonus", "auto") == "auto" and data.get("challenge_bonus") in {"xp", "drop"}:
        result["challenge_bonus"] = data["challenge_bonus"]
    # Resolve names against what the user actually said. The regional map
    # provider will independently check whether a returned place exists.
    original = goal.casefold()
    kind = data["target_kind"]
    if kind == "monster":
        result.setdefault("challenge_bonus", requested_challenge_bonus(goal))
    target = (data.get("target") or "").strip()
    region = (data.get("region") or "").strip()
    result["target_kind"] = kind
    if kind == "monster":
        result["resource"] = None
        result["monster"] = target if target and target.casefold() in original and target.casefold() not in {
            "all", "any", "mobs", "monsters", "monstres", "incarnam", "astrub"} else None
    else:
        result["monster"] = None
        if target and target.casefold() in original:
            result["resource"] = requested_resource("farm " + target) or target
    if region and region.casefold() in original:
        result["region"] = region
    _apply_level_progression(goal, result)
    if result.get("duration_minutes") is None and data.get("duration_minutes") is not None and re.search(r"\d", goal):
        duration = round(data["duration_minutes"])
        result["duration_minutes"] = duration
        result["ends_at"] = int(result["started_at"]) + duration * 60
    result["parse_source"] = "llm"
    return result
