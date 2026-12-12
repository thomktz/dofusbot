"""Public guide catalog and progress derived from the selected character's quest log."""
from __future__ import annotations

import json
from pathlib import Path
import re
from threading import RLock
import time

from .ganymede import CATALOG_URL, GUIDE_URL, page_props, quest_line_phase
from .textnorm import norm
from .world.goal_runner import quest_prerequisite_options
from .world.quest_criteria import quest_start_requirements


# Guide-confirmed access requirements attached to live objectives.
# GP4 steps 4–9 unlock the Pandala bridge used by objective 16267.
_OBJECTIVE_ACCESS_QUESTS = {(2192, 16267): 2149}
GUIDE_MILESTONE_VERSION = 2


def _title_key(value: str) -> str:
    return " ".join(re.findall(r"\w+", norm(value)))


def _display_title(ident: int, title: str) -> str:
    if ident == 2747:
        return "Ganymède Complete Progression"
    if ident == 2:
        return "Incarnam & Astrub"
    return re.sub(r"^\[GP[^\]]*\]\s*", "", title, flags=re.IGNORECASE).strip() or title


def guide_quest_availability(game, snapshot: dict):
    resolve = getattr(game, "character_breed_from_spells", None)
    excludes = getattr(game, "excludes_quest_breed", None)
    breed = resolve(snapshot.get("spells") or []) if resolve else None
    journal = snapshot.get("quests") or {}
    observed = {item.get("quest_id") for field in ("active", "completed") for item in journal.get(field) or ()}
    return lambda quest_id: quest_id in observed or breed is None or excludes is None or not excludes(quest_id, breed)


def guide_start_only_ids(steps: list[dict]) -> set[int]:
    phases: dict[int, set[str]] = {}
    acceptance = set()
    for step in steps:
        for line in step["lines"]:
            ident = line.get("quest_id")
            phase = quest_line_phase(line["phase"], line.get("text") or "", line.get("quest"))
            if ident is not None and phase in {"start", "in_progress", "end"}:
                phases.setdefault(ident, set()).add(phase)
                if phase == "start" and re.search(
                    r"\b(?:lancer|commencer|accepter|start|accept)\b", norm(line.get("text") or "")
                ):
                    acceptance.add(ident)
    return {ident for ident in acceptance if phases[ident] == {"start"}}


def guide_progress(quests: list[dict], snapshot: dict, game=None, *, start_only=()) -> dict:
    journal = snapshot.get("quests") or {}
    allowed = guide_quest_availability(game, snapshot)
    ids = {quest["id"] for quest in quests if allowed(quest["id"])}
    active = {item.get("quest_id") for item in journal.get("active") or ()} & ids
    completed = {item.get("quest_id") for item in journal.get("completed") or ()} & ids
    activated_only = (active - completed) & set(start_only)
    completed |= activated_only
    total = len(ids)
    observed = journal.get("snapshot_observed") is True
    return {"total": total, "completed": len(completed), "active": sorted(active - completed),
            "completed_ids": sorted(completed), "activated_only_ids": sorted(activated_only),
            "percent": round(100 * len(completed) / total, 1) if total and observed else None,
            "observed": observed}


def guide_objective_progress(quest_ids, snapshot: dict, game, *, start_only=()) -> dict | None:
    """Count confirmed quest objectives across the selected guide scope."""
    journal = snapshot.get("quests") or {}
    if journal.get("snapshot_observed") is not True:
        return None
    available = guide_quest_availability(game, snapshot)
    completed_quests = {item["quest_id"] for item in journal.get("completed") or () if item.get("quest_id") is not None}
    active = {item["quest_id"]: item for item in journal.get("active") or () if item.get("quest_id") is not None}
    start_only = set(start_only)
    completed = total = 0
    for quest_id in dict.fromkeys(quest_ids):
        if not available(quest_id):
            continue
        live = active.get(quest_id, {})
        if quest_id in start_only:
            total += 1
            completed += int(quest_id in completed_quests or bool(live))
            continue
        steps = (game.quest_record(quest_id) or {}).get("steps") or ()
        current_step_id = live.get("step_id")
        current_index = next((index for index, step in enumerate(steps)
                              if step.get("step_id") == current_step_id), None) if current_step_id is not None else None
        reached = {item["objective_id"] for item in live.get("objectives") or ()
                   if item.get("reached") is True and item.get("objective_id") is not None}
        seen = set()
        for index, step in enumerate(steps):
            objectives = {item["objective_id"] for item in step.get("objectives") or ()
                          if item.get("objective_id") is not None} - seen
            seen.update(objectives)
            total += len(objectives)
            if quest_id in completed_quests or (current_index is not None and index < current_index):
                completed += len(objectives)
            elif index == current_index:
                completed += len(objectives & reached)
    return {"completed": completed, "total": total} if total else None


def next_guide_quest(quest_ids: list[int], completed: set[int], deferred: set[int], game,
                     *, allowed=lambda _quest_id: True, snapshot: dict | None = None) -> int | None:
    """Follow guide order, expanding each quest's missing legal prerequisites."""
    snapshot = snapshot or {}
    active = {quest.get("quest_id"): quest for quest in (snapshot.get("quests") or {}).get("active") or ()}
    resolve = getattr(game, "character_breed_from_spells", None)
    breed = resolve(snapshot.get("spells") or []) if resolve else None

    def ready(ident: int, visiting: set[int]) -> int | None:
        if ident in completed or ident in deferred or ident in visiting or not allowed(ident):
            return None
        if ident in active:
            for objective in active[ident].get("objectives") or ():
                access = _OBJECTIVE_ACCESS_QUESTS.get((ident, objective.get("objective_id")))
                if access is not None and access not in completed and (not objective.get("reached") or access in active):
                    return ready(access, visiting | {ident})
            return ident
        graph = game.quest_graph(ident)
        criterion = (graph.get("quest") or {}).get("start_criterion")
        branches = quest_start_requirements(criterion, snapshot, breed) if criterion and snapshot else None
        if branches is None:
            branches = [branch - completed for branch in quest_prerequisite_options(graph)]
        if any(not missing for missing in branches):
            return ident
        for missing in sorted(branches, key=lambda group: (len(group), sorted(group))):
            if any(need in deferred or not allowed(need) for need in missing):
                continue
            candidates = [ready(need, visiting | {ident}) for need in sorted(missing)]
            if all(candidate is not None for candidate in candidates):
                return candidates[0]
        return None

    for ident in quest_ids:
        if (candidate := ready(ident, set())) is not None:
            return candidate
    return None


def guide_quest_scope(quests: list[dict], target: int | None, game) -> list[dict]:
    """Keep guide order for the target and its mandatory prerequisite quests."""
    if target is None:
        return quests
    if target not in {quest["id"] for quest in quests}:
        raise ValueError("The target quest is not part of this guide")
    remaining = [target]
    required = set()
    while remaining:
        ident = remaining.pop()
        if ident in required:
            continue
        required.add(ident)
        branches = quest_prerequisite_options(game.quest_graph(ident))
        # A quest on only one OR branch is chosen later from live state.
        if branches:
            remaining.extend(set.intersection(*(set(branch) for branch in branches)) - required)
    return [quest for quest in quests if quest["id"] in required]


def walkthrough_stop(steps: list[dict], quest_id: int | None, coords: list[int] | None) -> dict | None:
    if quest_id is None:
        return None
    candidates = [step for step in steps if any(
        line["quest_id"] == quest_id and line["phase"] != "setup" for line in step["lines"])]
    local = [step for step in candidates if coords is not None and step["coords"] == coords]
    if len(local) == 1:
        return {"number": local[0]["number"], "quest_id": quest_id, "matches_location": True}
    if candidates:
        return {"number": (local or candidates)[0]["number"], "quest_id": quest_id, "matches_location": False}
    return None


class GuideLibrary:
    def __init__(self, resolver, game, cache_file: Path, map_assets=None):
        self.resolver = resolver
        self.game = game
        self.cache_file = cache_file
        self.map_assets = map_assets
        self.lock = RLock()
        self.refreshed = float("-inf")
        self.warning = None
        self.entries: list[dict] = []
        self.details: dict[int, dict] = {}
        try:
            stored = json.loads(cache_file.read_text(encoding="utf-8"))
            self.entries = stored["entries"]
            self.details = {int(key): value for key, value in stored["details"].items()}
            if self.entries:
                self.refreshed = time.monotonic() - max(0, time.time() - cache_file.stat().st_mtime)
        except (OSError, ValueError, TypeError, KeyError, AttributeError):
            pass

    def _save(self):
        self.cache_file.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.cache_file.with_suffix(".tmp")
        temporary.write_text(json.dumps({"entries": self.entries, "details": self.details}, ensure_ascii=False),
                             encoding="utf-8")
        temporary.replace(self.cache_file)

    def _refresh(self):
        if time.monotonic() - self.refreshed < (3600 if self.warning is None else 120):
            return
        self.refreshed = time.monotonic()
        try:
            props = page_props(self.resolver.fetcher(CATALOG_URL))
            if not isinstance(props.get("guides"), list):
                raise ValueError("the public page contains no guide list")
            tags = {tag["id"]: tag["name"] for tag in props.get("tags") or () if "id" in tag and "name" in tag}
            self.entries = [
                {"id": item["id"], "name": _display_title(item["id"], item["name"]), "title": item["name"],
                 "description": item.get("excerpt") or "", "kind": item.get("status"),
                 "language": item.get("lang"), "steps": item.get("steps_count"), "updated_at": item.get("updated_at"),
                 "downloads": item.get("downloads") or 0, "tags": [tags[tag] for tag in item.get("tag_ids") or () if tag in tags]}
                for item in props["guides"] if isinstance(item, dict) and type(item.get("id")) is int
                and isinstance(item.get("name"), str) and item.get("status") != "draft"
            ]
            self._save()
            self.warning = None
        except (ValueError, OSError) as exc:
            self.warning = str(exc)
            if not self.entries:
                raise ValueError(f"Could not load the Ganymède catalog: {exc}") from exc

    def catalog(self, snapshot: dict) -> dict:
        with self.lock:
            self._refresh()
            return {"guides": [self._entry(entry, snapshot) for entry in self.entries],
                    "warning": self.warning, "url": CATALOG_URL}

    def _entry(self, entry: dict, snapshot: dict) -> dict:
        detail = self.details.get(entry["id"])
        if detail is None:
            return entry
        return {**entry, "search": detail["search"], "regions": detail["regions"], "successes": detail["successes"],
                "progress": guide_progress(detail["quests"], snapshot, self.game,
                                           start_only=guide_start_only_ids(detail["steps"])),
                "unmapped": len(detail["unmapped"]),
                "linked_guides": len(detail["linked_guides"])}

    def detail(self, guide_id: int) -> dict:
        with self.lock:
            cached = self.details.get(guide_id)
            entry = next((item for item in self.entries if item["id"] == guide_id), {})
            if cached and cached.get("format") == 2 and (not entry or entry.get("updated_at") == cached.get("updated_at")):
                return cached
        guide = self.resolver.ganymede_guide(guide_id)
        if guide is None:
            if cached:
                return {"steps": [], **cached}
            raise ValueError("Could not load this Ganymède guide")
        detail = self._index(guide)
        with self.lock:
            self.details[guide_id] = detail
            self._save()
        return detail

    def _index(self, guide: dict) -> dict:
        rows = guide["rows"]
        visible_names: dict[str, str] = {}
        quest_tags: dict[str, int] = {}
        linked: list[int] = []
        named_people: set[str] = set()
        named_targets: set[str] = set()
        for row in rows:
            for line in row["instructions"]:
                label = line["quest"]
                # Prep blocks and prerequisite-only links are context.
                if label and line["phase"] in {"start", "in_progress", "end"}:
                    visible_names.setdefault(_title_key(label), label)
                if line["npc"]:
                    named_people.add(line["npc"])
                for tag in line["tags"]:
                    if tag["name"] and tag["kind"] in {"item", "monster", "dungeon"}:
                        named_targets.add(tag["name"])
                    if tag["kind"] == "quest" and tag["name"]:
                        quest_tags[_title_key(tag["name"])] = tag["game_id"]
                for ref in line["references"]:
                    if ref["guide_id"] != guide["id"] and ref["guide_id"] not in linked:
                        linked.append(ref["guide_id"])
        quests = []
        unmapped = []
        successes: set[str] = set()
        regions = {row["map"] for row in rows if row["map"] and _title_key(row["map"]) != "douze"}
        for key, name in visible_names.items():
            ident = quest_tags.get(key)
            if ident is not None:
                record = self.game.quest_info(ident)
                if not record.get("name"):
                    ident = None
            if ident is None:
                candidates = [row for row in self.game.search_quests(name, limit=100)
                              if _title_key(row.get("name") or "") == key]
                ident = candidates[0]["quest_id"] if len(candidates) == 1 else None
            if ident is None:
                unmapped.append(name)
                continue
            if any(row["id"] == ident for row in quests):
                continue
            record = self.game.quest_info(ident)
            quests.append({"id": ident, "name": record.get("name") or name})
            graph = self.game.quest_graph(ident)
            successes.update(group["name"] for group in graph.get("success_groups") or () if group.get("name"))
            if self.map_assets is not None:
                for start in (graph.get("quest") or {}).get("start_positions") or ():
                    if start.get("mapId") is not None:
                        location = self.map_assets.position(start["mapId"]) or {}
                        if location.get("sub_area_id") is not None:
                            area = self.game.subarea_info(location["sub_area_id"]).get("area_name")
                            if area:
                                regions.add(area)
        description = guide.get("description") or ""
        search = sorted(set(visible_names.values()) | successes | regions | named_people | named_targets)
        if description:
            search.append(description)
        ids = {_title_key(quest["name"]): quest["id"] for quest in quests}
        ids.update({title: ident for title, ident in quest_tags.items() if ident in ids.values()})
        steps = [{
            "number": row["step"], "coords": row["coords"],
            "area": row["map"] if _title_key(row["map"] or "") != "douze" else None,
            "lines": [{"text": line["text"], "quest": line["quest"], "phase": line["phase"],
                       "quest_id": ids.get(_title_key(line["quest"] or "")),
                       "checklist": line["checklist"], "references": line["references"],
                       "highlights": list(dict.fromkeys([*line["replies"], *(tag["name"] for tag in line["tags"]
                                                           if tag["name"] and tag["kind"] in {"item", "monster", "dungeon"})])),
                       "has_image": bool(line["images"])} for line in row["instructions"]
                      if line["text"] or line["images"]],
        } for row in rows]
        return {"id": guide["id"], "title": guide["title"], "name": _display_title(guide["id"], guide["title"]),
                "url": GUIDE_URL + str(guide["id"]), "updated_at": guide["updated_at"], "description": description,
                "regions": sorted(regions), "successes": sorted(successes), "quests": quests,
                "unmapped": unmapped, "linked_guides": linked, "search": search, "steps": steps, "format": 2}
