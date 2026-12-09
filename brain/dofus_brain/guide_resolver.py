"""On-demand bridge from a Dofus quest ID to its human-written guide.

The local game assets remain authoritative for the quest state.  This module
resolves public guide pages on demand for quest preparation. The planner may
persist their extracted text with the character's goal; images are not
downloaded and there is no background crawl.
"""
from __future__ import annotations

from collections import OrderedDict
from dataclasses import dataclass, field
from html.parser import HTMLParser
import json
from pathlib import Path
import re
import threading
import time
import unicodedata
from typing import Any, Callable
from urllib.parse import urljoin
from urllib.request import Request, urlopen
from difflib import SequenceMatcher


class GuideUnavailable(ValueError):
    pass


def _normalise(text: str) -> str:
    return " ".join(re.sub(r"[^a-z0-9àâçéèêëîïôûùüÿñæœ]+", " ", text.casefold()).split())


def _guide_slug(text: str) -> str:
    folded = unicodedata.normalize("NFKD", text.casefold().replace("œ", "oe").replace("æ", "ae"))
    folded = "".join(c for c in folded if not unicodedata.combining(c))
    return re.sub(r"[^a-z0-9]+", "-", re.sub(r"['’]", "", folded)).strip("-")


def guide_preparation_current(prepared: dict, ganymede_ids: tuple[int, ...] = ()) -> bool:
    from .ganymede import QUEST_GUIDE_FORMAT

    if ganymede_ids and prepared.get("ganymede_ids") != list(ganymede_ids):
        return False
    guide = prepared.get("guide") or {}
    if guide.get("source") == "ganymede" and guide.get("format") != QUEST_GUIDE_FORMAT:
        return False
    if (guide.get("source") == "ganymede" and prepared.get("discovery_version") != 3
            and all(line.get("phase") == "start" for row in guide.get("route", ())
                    for line in row.get("instructions", ()))):
        return False
    return prepared.get("preparation_version") == 1 and bool(
        prepared.get("found") or prepared.get("guide") or prepared.get("supplemental") or prepared.get("discovery_version") == 2)


class _PageParser(HTMLParser):
    """Extract article paragraphs, links and image references—not page chrome."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.title = ""
        self._in_h2 = False
        self._article_started = False
        self._article_image_depth = 0
        self._paragraph_depth = 0
        self._parts: list[str] = []
        self.sections: list[str] = []
        self.links: list[tuple[str, str]] = []
        self._link_href: str | None = None
        self._link_text: list[str] = []
        self.images: list[dict[str, str]] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attr = dict(attrs)
        if tag == "h2":
            self._in_h2 = True
        if tag == "div":
            classes = (attr.get("class") or "").split()
            if "paragraph" in classes:
                self._paragraph_depth += 1
            if self._article_started and "wsite-image" in classes:
                self._article_image_depth += 1
        if tag == "a" and self._paragraph_depth:
            self._link_href, self._link_text = attr.get("href"), []
        if tag == "img" and (self._paragraph_depth or self._article_image_depth) and attr.get("src"):
            self.images.append({"url": attr["src"] or "", "alt": attr.get("alt") or ""})
        if tag in {"br", "li", "p"} and self._paragraph_depth:
            self._parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag == "h2":
            self._in_h2 = False
            self._article_started = True
        if tag == "a" and self._link_href is not None:
            label = " ".join("".join(self._link_text).split())
            if label:
                self.links.append((label, self._link_href))
            self._link_href, self._link_text = None, []
        if tag == "div":
            if self._article_image_depth:
                self._article_image_depth -= 1
            if self._paragraph_depth:
                self._paragraph_depth -= 1
                if self._paragraph_depth == 0:
                    section = " ".join("".join(self._parts).split())
                    if section:
                        self.sections.append(section)
                    self._parts = []

    def handle_data(self, data: str) -> None:
        if self._in_h2:
            self.title += data
        if self._paragraph_depth:
            self._parts.append(data)
            if self._link_href is not None:
                self._link_text.append(data)


class _ArticleParser(HTMLParser):
    """Read article paragraphs and their quoted dialogue choices."""
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.depth = 0
        self.parts: list[str] = []
        self.sections: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "p" and not self.depth:
            classes = (dict(attrs).get("class") or "").split()
            if "wp-block-paragraph" in classes:
                self.depth = 1
                self.parts = []
                return
        if self.depth and tag not in {"br", "img", "input", "hr", "meta", "link", "source"}:
            self.depth += 1

    def handle_endtag(self, tag: str) -> None:
        if self.depth:
            self.depth -= 1
            if self.depth == 0:
                text = " ".join("".join(self.parts).split())
                if text:
                    self.sections.append(text)

    def handle_data(self, data: str) -> None:
        if self.depth:
            self.parts.append(data)


def explicit_dialogue_choices(sections: list[str]) -> list[str]:
    """Extract quoted choices from walkthrough prose without guessing IDs."""
    choices: list[str] = []
    for section in sections:
        for match in re.findall(r"«\s*(.*?)\s*»", section):
            choice = " ".join(match.split())
            if choice and choice not in choices:
                choices.append(choice)
    return choices


def arrival_dialogue_quotes(prepared: dict, coords: tuple[int, int], npc: str) -> list[str]:
    """Match quotes from an explicitly located stop, tolerating one name typo."""
    npc_words = _normalise(npc).split()
    if not npc_words:
        return []
    npc_text = " ".join(npc_words)
    stops = re.compile(r"\[\s*(-?\d+)\s*,\s*(-?\d+)\s*\]")
    passages = [text for part in ("guide", "supplemental") for text in (prepared.get(part) or {}).get("sections", ())]
    selected = []
    for passage in passages:
        markers = list(stops.finditer(passage))
        for index, marker in enumerate(markers):
            if (int(marker[1]), int(marker[2])) != coords:
                continue
            end = markers[index + 1].start() if index + 1 < len(markers) else len(passage)
            segment = passage[marker.end():end]
            words = _normalise(segment).split()
            neighbors = [" ".join(words[start:start + len(npc_words)])
                         for start in range(len(words) - len(npc_words) + 1)]
            if any(name == npc_text or (len(npc_text) >= 7 and len(name) == len(npc_text)
                                       and SequenceMatcher(None, npc_text, name).ratio() >= .85)
                   for name in neighbors):
                selected.append(segment)
    return explicit_dialogue_choices(selected)


def guide_dialogue_choice(prepared: dict, npc_name: str | None, options: list[dict]) -> dict | None:
    """Match exact guide-quoted text for this NPC to one live reply."""
    if not npc_name:
        return None
    npc = _normalise(npc_name)
    sections = ((prepared.get("supplemental") or {}).get("sections") or [])
    relevant = [text for text in sections if isinstance(text, str) and npc in _normalise(text)]
    return unique_quoted_reply(relevant, options)


def unique_quoted_reply(sections: list[str], options: list[dict]) -> dict | None:
    """Match one exact quoted instruction to a live reply."""
    def key(value: str) -> str:
        text = unicodedata.normalize("NFKD", value.casefold())
        text = "".join(char for char in text if not unicodedata.combining(char))
        return " ".join(re.sub(r"[^a-z0-9]+", " ", text).split())
    choices = {key(choice) for choice in explicit_dialogue_choices(sections)}
    matches = [option for option in options if option.get("reply_id") is not None
               and key(str(option.get("text") or "")) in choices]
    return matches[0] if len(matches) == 1 else None


@dataclass
class GuideResolver:
    """Resolve a quest via a small, user-curated source manifest."""

    manifest_path: Path | None = None
    fetcher: Callable[[str], bytes] | None = None
    min_interval_s: float = 5.0
    ganymede_ids: tuple[int, ...] = ()
    _last_fetch: float = 0.0
    _ganymede_guides: OrderedDict[int, tuple[float, dict | None]] = field(default_factory=OrderedDict, init=False)
    _ganymede_lock: Any = field(default_factory=threading.Lock, init=False, repr=False)

    def __post_init__(self) -> None:
        if self.manifest_path is None:
            self.manifest_path = Path(__file__).resolve().parents[1] / "data" / "guide-pilot" / "incarnam.json"
        if self.fetcher is None:
            self.fetcher = self._fetch

    def _manifest(self) -> dict:
        try:
            return json.loads(self.manifest_path.read_text(encoding="utf-8"))
        except (OSError, ValueError, AttributeError) as exc:
            raise GuideUnavailable("local guide-source manifest is unavailable") from exc

    def _fetch(self, url: str) -> bytes:
        wait = self.min_interval_s - (time.monotonic() - self._last_fetch)
        if wait > 0:
            time.sleep(wait)
        limit = 4_000_000 if url.startswith("https://ganymede-app.com/guides/") else 1_500_000
        request = Request(url, headers={"User-Agent": "DofusAgent on-demand guide lookup (personal local use)"})
        try:
            with urlopen(request, timeout=20) as response:
                content = response.read(limit + 1)
        except OSError as exc:
            raise GuideUnavailable(f"could not retrieve guide: {exc}") from exc
        self._last_fetch = time.monotonic()
        if len(content) > limit:
            raise GuideUnavailable("guide page exceeds the on-demand size limit")
        return content

    def resolve(self, quest_id: int, quest_name: str | None) -> dict:
        for group in self._manifest().get("success_groups", []):
            if int(quest_id) in {int(item) for item in group.get("quest_ids", [])}:
                return {
                    "found": True,
                    "quest_id": int(quest_id), "quest_name": quest_name,
                    "group": {key: group.get(key) for key in ("achievement_id", "name", "url", "preparation")},
                    "mode": "resolve_then_fetch",
                    "retention": "on-demand; extracted text may be retained with the goal; images are links only",
                }
        return {"found": False, "quest_id": int(quest_id), "quest_name": quest_name,
                "reason": "quest is not in the currently indexed guide pilot"}

    def resolve_success(self, achievement_id: int) -> dict:
        """Return the preflight information for one locally indexed success."""
        manifest = self._manifest()
        for group in manifest.get("success_groups", []):
            if int(group.get("achievement_id", -1)) != int(achievement_id):
                continue
            names = manifest.get("quest_names", {})
            return {
                "found": True,
                "achievement_id": int(achievement_id), "name": group.get("name"),
                "source_url": group.get("url"), "preparation": group.get("preparation", {}),
                "quests": [{"quest_id": int(quest_id), "name": names.get(str(quest_id))}
                           for quest_id in group.get("quest_ids", [])],
                "retention": "local factual pilot metadata only; use the source URL for the full guide",
            }
        return {"found": False, "achievement_id": int(achievement_id),
                "reason": "success is not in the currently indexed guide pilot"}

    def quest_bootstrap(self, region: str) -> dict:
        """Small local starting point for a region goal with no active quest yet."""
        if region.casefold() != "incarnam":
            return {"found": False, "region": region}
        manifest = self._manifest()
        groups = list(manifest.get("success_groups") or ())
        names = manifest.get("quest_names") or {}
        if not groups or not groups[0].get("quest_ids"):
            return {"found": False, "region": region}
        first_id = int(groups[0]["quest_ids"][0])
        return {"found": True, "region": "Incarnam", "first_quest": {
            "quest_id": first_id, "name": names.get(str(first_id)),
            "success": groups[0].get("name")},
            "rule": "No active quest is normal at the beginning: use a visible NPC or current dialogue to start it; do not stop merely to inspect an empty quest log."}

    def fetch_guide(self, quest_id: int, quest_name: str | None) -> dict:
        resolved = self.resolve(quest_id, quest_name)
        if not resolved["found"]:
            return resolved
        if not quest_name:
            raise GuideUnavailable("quest has no local name to match against the guide index")
        group_url = str(resolved["group"]["url"])
        index = _PageParser()
        index.feed(self.fetcher(group_url).decode("utf-8", "replace"))
        expected = _normalise(quest_name)
        matching = [(label, href) for label, href in index.links if _normalise(label).rstrip(".") == expected.rstrip(".")]
        if not matching:
            raise GuideUnavailable(f"guide index did not link a walkthrough named {quest_name!r}")
        label, href = matching[0]
        guide_url = urljoin(group_url, href)
        raw = self.fetcher(guide_url)
        page = _PageParser()
        page.feed(raw.decode("utf-8", "replace"))
        return {
            **resolved,
            "guide": {
                "url": guide_url, "title": " ".join(page.title.split()) or label,
                "sections": page.sections,
                "images": [{**image, "url": urljoin(guide_url, image["url"])} for image in page.images],
                "html_bytes": len(raw),
                "fetched_at_ms": int(time.time() * 1000),
            },
        }

    def ganymede_guide(self, guide_id: int) -> dict | None:
        from .ganymede import GUIDE_URL, read_guide

        with self._ganymede_lock:
            fetched, guide = self._ganymede_guides.get(guide_id, (float("-inf"), None))
            if time.monotonic() - fetched >= (3600 if guide is not None else 120):
                try:
                    guide = read_guide(self.fetcher(GUIDE_URL + str(guide_id)), guide_id)
                except (GuideUnavailable, OSError, ValueError):
                    pass
                self._ganymede_guides[guide_id] = (time.monotonic(), guide)
            self._ganymede_guides.move_to_end(guide_id)
            if len(self._ganymede_guides) > 8:
                self._ganymede_guides.popitem(last=False)
            return guide

    def _ganymede_quest(self, quest_name: str, preferred_id: int | None = None) -> dict | None:
        from .ganymede import quest_guide

        ids = list(dict.fromkeys(([preferred_id] if preferred_id else []) + list(self.ganymede_ids)))
        visited = set()
        partial = None
        while ids and len(visited) < 8:
            guide_id = ids.pop(0)
            if guide_id in visited:
                continue
            visited.add(guide_id)
            guide = self.ganymede_guide(guide_id)
            if guide is None:
                continue
            matched = quest_guide(guide, quest_name)
            if matched:
                if any(line.get("phase") in {"in_progress", "end"} for row in matched["route"]
                       for line in row["instructions"]):
                    return matched
                partial = partial or matched
            # Follow explicit links on the preferred guide or the matching
            # start section before trying an unrelated default guide.
            rows = matched["route"] if matched else guide["rows"] if guide_id == preferred_id else ()
            links = dict.fromkeys(ref["guide_id"] for row in rows
                                  for line in (*row["instructions"], *row.get("context", ()))
                                  for ref in line["references"] if ref["guide_id"] and ref["guide_id"] not in visited)
            ids[:0] = links
        return partial

    def prepare_guide(self, quest_id: int, quest_name: str | None, previous: dict | None = None,
                      *, preferred_guide_id: int | None = None) -> dict:
        """Prepare primary and, when available, detailed dialogue guidance."""
        previous = previous or {}
        if quest_name and (self.ganymede_ids or preferred_guide_id):
            ganymede = self._ganymede_quest(quest_name, preferred_guide_id)
            if ganymede is not None:
                return {"quest_id": int(quest_id), "quest_name": quest_name, "found": True,
                        "guide": ganymede, "ganymede_ids": list(self.ganymede_ids),
                        "preparation_version": 1, "discovery_version": 3}
        if previous.get("quest_id") == int(quest_id) and previous.get("found"):
            prepared = dict(previous)
        else:
            try:
                prepared = self.fetch_guide(quest_id, quest_name)
            except (GuideUnavailable, OSError, ValueError) as exc:
                prepared = {"found": False, "quest_id": int(quest_id), "error": str(exc)}
        prepared["quest_id"] = int(quest_id)
        prepared["discovery_version"] = 2
        if self.ganymede_ids:
            prepared["ganymede_ids"] = list(self.ganymede_ids)
        if not quest_name:
            prepared["preparation_version"] = 1
            return prepared
        # Gamosaurus uses this conventional quest-guide URL on many pages.
        # Treat it as discovery, verify the returned article mentions the
        # actual quest, and retain the existing guide when no page exists.
        slug = _guide_slug(quest_name)
        if slug and not prepared.get("found"):
            primary_url = f"https://www.dofuspourlesnoobs.com/{slug}.html"
            try:
                page = _PageParser()
                page.feed(self.fetcher(primary_url).decode("utf-8", "replace"))
                if slug not in _guide_slug(page.title) or not page.sections:
                    raise GuideUnavailable("direct guide page did not identify the requested quest")
                prepared.update({"found": True, "quest_name": quest_name,
                                 "guide": {"url": primary_url, "title": " ".join(page.title.split()),
                                           "sections": page.sections,
                                           "images": [{**image, "url": urljoin(primary_url, image["url"])} for image in page.images]}})
                prepared.pop("reason", None)
                prepared.pop("error", None)
            except (GuideUnavailable, OSError, ValueError):
                pass
        url = f"https://www.gamosaurus.com/guide/solution-de-la-quete-{slug}-dofus"
        try:
            page = _ArticleParser()
            page.feed(self.fetcher(url).decode("utf-8", "replace"))
            if slug not in _guide_slug(" ".join(page.sections[:5])):
                raise GuideUnavailable("supplementary page does not identify the requested quest")
            prepared["supplemental"] = {"url": url, "sections": page.sections,
                                        "dialogue_choices": explicit_dialogue_choices(page.sections)}
        except (GuideUnavailable, OSError, ValueError):
            prepared["supplemental"] = None
        prepared["preparation_version"] = 1
        return prepared

    def starter_reference(self, quest_name: str) -> dict | None:
        """Read the opening dialogue paragraph when the main guide omits it."""
        slug = _guide_slug(quest_name)
        if not slug:
            return None
        url = f"https://www.dofuspourlesnoobs.com/{slug}.html"
        try:
            page = _PageParser()
            page.feed(self.fetcher(url).decode("utf-8", "replace"))
        except (GuideUnavailable, OSError, ValueError):
            return None
        if slug not in _guide_slug(page.title):
            return None
        passage = next((section for section in page.sections if explicit_dialogue_choices([section])), None)
        return {"url": url, "sections": [passage]} if passage else None
