"""Decode Ganymède's public guide data into ordered, quest-scoped instructions."""
from __future__ import annotations

from dataclasses import dataclass, field
from html.parser import HTMLParser
import json
import re
from typing import Any

from .textnorm import norm

GUIDE_URL = "https://ganymede-app.com/guides/"
QUEST_GUIDE_FORMAT = 4
CATALOG_URL = GUIDE_URL.rstrip("/")
VOID_TAGS = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "param", "source", "track", "wbr"}


def quest_line_phase(phase: str | None, text: str, quest_name: str | None) -> str | None:
    """Correct an acceptance tag when the instruction explicitly finishes that quest."""
    if phase != "start" or not quest_name:
        return phase
    title = norm(quest_name).strip(" .!?")
    instruction = norm(text)
    finish = r"(?:pour (?:finir|terminer|achever|valider) la quete|to (?:finish|complete|turn in) the quest)"
    if re.search(rf"\b{finish}\s+[«\"']?{re.escape(title)}\s*[.'\"»!?]*$", instruction):
        return "end"
    return phase


class _GuidePage(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.reading = False
        self.payload: list[str] = []

    def handle_starttag(self, tag, attrs):
        attributes = dict(attrs)
        if tag == "script" and attributes.get("data-page") == "app" and attributes.get("type") == "application/json":
            self.reading = True

    def handle_endtag(self, tag):
        if tag == "script":
            self.reading = False

    def handle_data(self, data):
        if self.reading:
            self.payload.append(data)


@dataclass
class _Line:
    parts: list[str] = field(default_factory=list)
    highlights: list[tuple[int, str]] = field(default_factory=list)
    items: list[dict] = field(default_factory=list)
    references: list[dict] = field(default_factory=list)
    images: list[str] = field(default_factory=list)


class _StepMarkup(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.stack: list[tuple[str, dict, list[str] | None]] = []
        self.line: _Line | None = None
        self.lines: list[dict] = []
        self.npc_anchor: str | None = None

    def handle_starttag(self, tag, attrs):
        attributes = dict(attrs)
        kind = attributes.get("data-type")
        style = re.sub(r"\s+", "", attributes.get("style") or "").lower()
        highlight = [] if tag == "span" and re.search(r"(?:^|;)color:(?:rgb\(255,255,0\)|#ffff00)(?:;|$)", style) else None
        if tag not in VOID_TAGS:
            self.stack.append((tag, attributes, highlight))
        if tag == "p":
            self.line = _Line()
        if self.line is not None and tag == "br":
            self.line.parts.append(" ")
        if self.line is not None and kind == "custom-tag":
            item_id = attributes.get("dofusdbid") or ""
            if item_id.isdecimal():
                self.line.items.append({"kind": attributes.get("type"), "name": attributes.get("name"),
                                        "game_id": int(item_id)})
        if self.line is not None and kind == "guide-step":
            guide_id, number = attributes.get("guideid") or "", attributes.get("stepnumber") or ""
            if guide_id.isdecimal() and number.isdecimal():
                self.line.references.append({"guide_id": int(guide_id), "step": int(number)})
        if tag == "img" and attributes.get("src"):
            if not any(frame.get("data-type") == "custom-tag" for _, frame, _ in self.stack):
                if self.line is None:
                    self._append("", _Line(images=[attributes["src"]]))
                else:
                    self.line.images.append(attributes["src"])

    def _append(self, text: str, line: _Line) -> None:
        quest = next((a for _, a, _ in reversed(self.stack) if a.get("data-type") == "quest-block"), {})
        normalized = norm(text)
        replies = _replies(text, line.highlights)
        reply_start = min((offset for offset, label in line.highlights if label in replies), default=None)
        actor_text = normalized
        if reply_start is not None:
            actor_text = re.sub(r"\s+(?:et|puis|pour)\s*$", "", norm(text[:reply_start]))
        actor = re.match(r"^(?:parlez|reparlez)\s+(?:a|au|aux)\s+(.+?)(?:\s+pour\b|[.!?]?$)", actor_text)
        if actor:
            self.npc_anchor = actor[1]
        elif text and not re.match(r"^(?:reparlez\s+(?:lui|leur)|continuez de (?:lui|leur) parler|choisissez)\b", normalized):
            self.npc_anchor = None
        quantity = re.match(r"^\s*(\d+)\s*x?\s+", text)
        tags = [{**tag, **({"quantity": int(quantity[1])} if quantity and len(line.items) == 1
                            and tag["kind"] == "item" else {})} for tag in line.items]
        self.lines.append({
            "text": " ".join(text.split()), "quest": quest.get("questname"),
            "phase": quest_line_phase(quest.get("status"), text, quest.get("questname")), "replies": replies,
            "npc": self.npc_anchor, "tags": tags, "references": line.references, "images": line.images,
            "checklist": any(a.get("data-type") == "taskItem" for _, a, _ in self.stack),
        })

    def handle_endtag(self, tag):
        index = next((i for i in range(len(self.stack) - 1, -1, -1) if self.stack[i][0] == tag), None)
        if index is None:
            return
        if self.line is not None:
            for _, _, highlight in reversed(self.stack[index:]):
                if highlight:
                    self.line.highlights.append((int(highlight[0]), " ".join("".join(highlight[1:]).split())))
            if tag == "p":
                text = "".join(self.line.parts)
                if text.strip() or self.line.images:
                    self._append(text, self.line)
                self.line = None
        del self.stack[index:]

    def handle_data(self, data):
        if self.line is None:
            return
        offset = sum(map(len, self.line.parts))
        self.line.parts.append(data)
        for _, _, highlight in self.stack:
            if highlight is not None:
                if not highlight:
                    highlight.append(str(offset))
                highlight.append(data)


def _replies(text: str, spans: list[tuple[int, str]]) -> list[str]:
    """Take highlighted choices after an explicit dialogue instruction."""
    opener = re.match(r"^(?:reparlez|parlez|continuez de (?:lui )?parler|choisissez)\b", norm(text))
    if not opener:
        return []
    replies = []
    for offset, label in sorted(spans):
        before = norm(text[:offset]).rstrip()
        if label and re.search(r"\b(?:pour|puis|choisissez|et)$", before):
            replies.append(label)
    return list(dict.fromkeys(replies))


def page_props(raw: bytes) -> dict:
    page = _GuidePage()
    page.feed(raw.decode("utf-8"))
    data = json.loads("".join(page.payload))
    props = data.get("props") if isinstance(data, dict) else None
    if not isinstance(props, dict):
        raise ValueError("Ganymède returned no public page data")
    return props


def read_guide(raw: bytes, guide_id: int) -> dict:
    guide = page_props(raw).get("guide")
    if not isinstance(guide, dict) or guide.get("id") != guide_id or not isinstance(guide.get("steps"), list):
        raise ValueError(f"Ganymède page did not contain guide {guide_id}")
    rows = []
    for row in guide["steps"]:
        if not isinstance(row, dict) or type(row.get("order")) is not int or not isinstance(row.get("web_text"), str):
            continue
        parser = _StepMarkup()
        parser.feed(row["web_text"])
        coords = [row.get("pos_x"), row.get("pos_y")]
        rows.append({"step": row["order"], "step_id": row.get("id"),
                     "map": row.get("map") if isinstance(row.get("map"), str) else None,
                     "coords": coords if all(type(axis) is int for axis in coords) else None,
                     "instructions": parser.lines})
    return {"id": guide_id, "title": guide.get("name"), "updated_at": guide.get("updated_at"),
            "description": guide.get("description"),
            "rows": sorted(rows, key=lambda row: row["step"])}


def _key(text: str) -> str:
    return " ".join(re.findall(r"\w+", norm(text)))


def quest_guide(guide: dict, quest_name: str) -> dict | None:
    name = _key(quest_name)
    if not name:
        return None
    source_rows = guide["rows"]
    tagged = {index: [item for item in row["instructions"] if _key(item["quest"] or "") == name]
              for index, row in enumerate(source_rows)}
    stops = [index for index, lines in tagged.items() if lines]
    bridges = set()
    for stop in stops:
        row = source_rows[stop]
        if row["coords"] is None or not any(line["phase"] == "in_progress" for line in tagged[stop]):
            continue
        # A separate, untagged approach row can lead into the first
        # quest instruction at this stop. Keep it as route context.
        for index in range(stop - 1, -1, -1):
            previous = source_rows[index]
            if (previous["coords"] != row["coords"] or previous["map"] != row["map"]
                    or any(line["quest"] for line in previous["instructions"])):
                break
            bridges.add(index)
    for start, end in zip(stops, stops[1:]):
        window = source_rows[start:end + 1]
        # A guide can leave a same-location instruction untagged between
        # two tagged stops. Keep it as context without authorizing clicks.
        if window[0]["coords"] is not None and all(
            row["coords"] == window[0]["coords"] and row["map"] == window[0]["map"] for row in window
        ):
            bridges.update(range(start + 1, end))
    rows = []
    sections = []
    images = []
    for index, row in enumerate(source_rows):
        instructions = row["instructions"]
        matched = tagged[index]
        if not matched and index not in bridges:
            continue
        # Nearby unlabelled walkthrough lines provide context for the existing
        # resolver. Only explicitly tagged lines are eligible to select replies.
        context = [item for item in instructions if not item["quest"] or item in matched]
        coords = row["coords"]
        position = f"[{coords[0]},{coords[1]}]" if coords is not None else ""
        if any(item["phase"] == "start" for item in matched) and position:
            region = row["map"] if norm(row["map"] or "") != "douze" else None
            sections.append("Position de lancement : " + " ".join(filter(None, (region, position))) + ".")
        prose = []
        for item in context:
            text = item["text"]
            for reply in item["replies"] if item in matched else ():
                text = text.replace(reply, f"« {reply} »", 1)
            if text:
                prose.append(text)
            images.extend({"url": src, "alt": "", "step": row["step"]} for src in item["images"])
        section_index = None
        if prose:
            section_index = len(sections)
            sections.append(" ".join(filter(None, (position, *prose))))
        rows.append({**row, "instructions": matched,
                     "section_index": section_index,
                     "context": [item for item in context if not item["quest"]]})
    if not rows:
        return None
    return {"url": GUIDE_URL + str(guide["id"]), "title": guide["title"], "source": "ganymede",
            "sections": sections, "images": images, "route": rows, "updated_at": guide["updated_at"],
            "format": QUEST_GUIDE_FORMAT}


def objective_walkthrough_sections(guide: dict, quest: dict, objective_id: int, position) -> list[str]:
    """Keep completed acceptance and unrelated turn-in stops out of route matching."""
    sections = guide.get("sections") or []
    sequence = quest.get("all_objectives") or quest.get("objectives") or ()
    index = next((i for i, item in enumerate(sequence) if item.get("objective_id") == objective_id), None)
    if index is None or not guide.get("route"):
        return sections
    completed_starters = {row.get("section_index") for row in guide["route"]
                          if (lines := row.get("instructions"))
                          and {line.get("phase") for line in lines} == {"start"}
                          and re.search(r"\b(?:lancer|commencer|accepter|start|accept)\b",
                                        norm(lines[-1].get("text") or ""))}
    next_map = next((item["map_id"] for item in sequence[index + 1:]
                     if item.get("map_id") and not item.get("reached")), None)
    next_stop = position(next_map) if next_map else None
    terminal = set()
    if next_stop and None not in (next_stop.get("x"), next_stop.get("y")):
        terminal = {row.get("section_index") for row in guide["route"]
                    if row.get("coords") and row["coords"] != [next_stop["x"], next_stop["y"]]
                    and {line.get("phase") for line in row.get("instructions") or ()} == {"end"}}
    return [text for index, text in enumerate(sections) if index not in completed_starters | terminal]


def guide_collection_checklist(guide: dict, description: str) -> list[dict]:
    """Bind a multi-item collection objective to one tagged source checklist."""
    words = _key(description).split()
    if not words or words[0] not in {"prelever", "recolter", "collecter", "recueillir", "collect", "gather"}:
        return []
    roots = {word[:6] for word in words[1:] if len(word) >= 6}
    matches = {}
    for row in guide.get("route") or ():
        items = []
        for line in row["instructions"]:
            if line.get("phase") != "in_progress":
                continue
            text = norm(line["text"])
            source = re.match(r"^(\d+)\s+(.+?)\s+sur\s+(.+)", text)
            if not source or not int(source[1]):
                continue
            head = _key(source[2])
            tags = [tag for tag in line["tags"] if tag.get("kind") == "item" and type(tag.get("game_id")) is int
                    and f" {_key(tag['name'])} " in f" {head} "]
            if len(tags) != 1 or len(roots & {word[:6] for word in head.split() if len(word) >= 6}) < 2:
                continue
            gear = [tag["game_id"] for tag in line["tags"] if tag.get("kind") == "item" and type(tag.get("game_id")) is int
                    and tag["game_id"] != tags[0]["game_id"]
                    and f" {_key(tag['name'])} " in f" {_key(source[3])} "]
            items.append({"item_id": tags[0]["game_id"], "resource": tags[0]["name"],
                          "target_quantity": int(source[1]), "source_text": source[3],
                          "instruction": line["text"], "guide_equipment_ids": gear})
        if len({item["item_id"] for item in items}) > 1:
            matches[tuple(item["item_id"] for item in items)] = items
    return next(iter(matches.values())) if len(matches) == 1 else []


def guide_item_pickup(guide: dict, item_ids: set[int]) -> dict | None:
    """Use a tagged click instruction as the source of a quest item."""
    matches = {}
    for row in guide.get("route") or ():
        coords = row.get("coords")
        if not coords:
            continue
        indoors = False
        for line in row.get("instructions") or ():
            if line.get("phase") != "in_progress":
                continue
            instruction = line["text"]
            action = norm(instruction)
            indoors |= bool(re.match(r"^(?:entrez|descendez|montez|enter)\b", action))
            click = re.match(r"^(?:double[- ]cliquez|cliquez|click)\s+(?:sur\s+|on\s+)?(.+?)\s+(?:pour|to)\s+", action)
            if not click:
                continue
            for tag in line.get("tags") or ():
                if (tag.get("kind") == "item" and tag.get("game_id") in item_ids
                        and re.search(r"\b(?:obtenir|recuperer|ramasser|prendre|get|collect|pick up)\b", action)):
                    key = (tag["game_id"], tuple(coords), click[1], indoors)
                    matches[key] = {"method": "pickup", "item_id": tag["game_id"], "resource": tag["name"],
                                    "coords": coords, "indoors": indoors, "entrance_corner": None,
                                    "target": click[1], "instruction": instruction}
    return next(iter(matches.values())) if len(matches) == 1 else None


def guide_acquisition_recipe(guide: dict, objective: dict) -> tuple[int, int] | None:
    """Translate a generic acquire objective only with an exact tagged craft instruction."""
    if objective.get("type_id") != 0 or objective.get("protocol_observed") is not True:
        return None
    acquisition = re.fullmatch(r"(?:recuperer|obtenir|acquerir|collect|get|obtain)\s+(\d+)\s+(.+)",
                               norm(str(objective.get("description") or "")).rstrip("."))
    if not acquisition or not int(acquisition[1]):
        return None
    quantity, name = int(acquisition[1]), _key(acquisition[2])
    matches = {
        tag["game_id"] for row in guide.get("route") or () for line in row.get("instructions") or ()
        if line.get("phase") == "in_progress"
        and (craft := re.fullmatch(r"(?:fabriquez|fabriquer|craft|make)\s+(\d+)\s+(.+)",
                                   norm(line.get("text") or "").rstrip(".")))
        and int(craft[1]) == quantity and _key(craft[2]) == name
        for tag in line.get("tags") or ()
        if tag.get("kind") == "item" and type(tag.get("game_id")) is int and _key(tag.get("name") or "") == name
    }
    return (matches.pop(), quantity) if len(matches) == 1 else None


def guide_monster_drop(guide: dict, description: str) -> dict | None:
    """Bind a numbered guide drop to the product and monster in the live objective."""
    def meaningful_words(value):
        return {word.rstrip("s") for word in _key(value).split() if len(word) >= 4}

    objective = meaningful_words(description)
    matches = {}
    for row in guide.get("route") or ():
        for line in row.get("instructions") or ():
            if line.get("phase") != "in_progress":
                continue
            action = norm(line["text"])
            quantity = re.search(r"\b(?:drop(?:per)?|obtenir|recuperer|obtenez|recuperez)\s+([1-9]\d*)\b.*\bsur\b", action)
            if quantity is None:
                continue
            tags = [tag for tag in line.get("tags") or () if type(tag.get("game_id")) is int]
            items = [tag for tag in tags if tag.get("kind") == "item"
                     and len(meaningful_words(tag["name"])) >= 2 and meaningful_words(tag["name"]) <= objective]
            monsters = [tag for tag in tags if tag.get("kind") == "monster"
                        and meaningful_words(tag["name"]) and meaningful_words(tag["name"]) <= objective]
            if len(items) == len(monsters) == 1:
                item, monster = items[0], monsters[0]
                key = (item["game_id"], monster["game_id"], int(quantity[1]))
                matches[key] = {"item_id": key[0], "monster_id": key[1], "quantity": key[2], "monster": monster["name"]}
    return next(iter(matches.values())) if len(matches) == 1 else None


def guide_collection_handoff(guide: dict, quest: dict, objective: dict, position, npc_name) -> dict | None:
    """Confirm the immediate turn-in against the quest map and guide NPC."""
    sequence = quest.get("all_objectives") or quest.get("objectives") or ()
    for current, following in zip(sequence, sequence[1:]):
        if current.get("objective_id") != objective["objective_id"]:
            continue
        description = following.get("description") or ""
        if following.get("reached") or not re.match(r"^(apporter|rapporter|remettre|donner|livrer|deliver|bring)\b", _key(description)):
            return None
        map_id = following.get("map_id")
        name = npc_name(description)
        coordinates = position(map_id) if map_id else None
        if name and coordinates and any(
                row.get("coords") == [coordinates.get("x"), coordinates.get("y")]
                and any(_key(line.get("npc") or "") == _key(name) for line in row.get("instructions") or ())
                for row in guide.get("route") or ()):
            return {"map_id": map_id, "npc": name, "objective_id": following["objective_id"]}
        return None
    return None


def guide_starter(guide: dict) -> dict | None:
    """Bind the first explicitly tagged acceptance instruction to its target."""
    for row in guide.get("route") or ():
        for line in row["instructions"]:
            instruction = line["text"]
            if line["phase"] != "start" or not instruction:
                continue
            if match := re.match(r"^Cliquez\s+sur\s+(.+?)(?:\s+puis\b|[.!:]?$)", instruction, re.IGNORECASE):
                target = re.sub(r"\s+ci-(?:dessous|contre|dessus)$", "", match[1], flags=re.IGNORECASE)
                images = [image for entry in row["instructions"] if entry["phase"] == "start" for image in entry["images"]]
                return {"kind": "interactive", "target": target, "instruction": instruction,
                        "guide_step": row["step"], "images": images}
            return None
    return None


def local_walkthrough(guide: dict, coords: tuple[int, int] | None) -> list[str]:
    if coords is None:
        return []
    return [f"Ganymède step {row['step']} [{coords[0]},{coords[1]}]: " + " ".join(
        line["text"] for line in row["instructions"] if line["text"])
        for row in guide.get("route") or () if row.get("coords") == list(coords)
        and any(line["text"] for line in row["instructions"])]



def guide_dialogue_exceptions(guide: dict, coords: tuple[int, int] | None, options: list[dict]) -> set[int]:
    """Bind an explicit 'any answer except X' instruction to a live option set."""
    if coords is None or len(options) < 2:
        return set()
    pattern = r"""(?:toutes les (?:reponses|options) sauf|any (?:answer|option|reply) except)\s+["«“]([^"»”]+)["»”]"""
    excluded = {_key(match)
                for section in local_walkthrough(guide, coords)
                for match in re.findall(pattern, norm(section))}
    return {option["reply_id"] for option in options
            if _key(str(option.get("text") or "")) in excluded}

def guide_pressure_gate(guide: dict, coords: tuple[int, int] | None) -> bool:
    """Recognize a guide instruction to stand on a plate that opens a gate."""
    return any(re.search(r"\b(?:placez|marchez|montez)\b[^.]{0,40}\b(?:dalle|plaque)\b[^.]{0,55}\b(?:ouvr\w*)\b[^.]{0,22}\b(?:grille|porte|passage)\b", norm(section))
               for section in local_walkthrough(guide, coords))


def guide_npc_search(guide: dict, npc_name: str | None) -> dict | None:
    if not npc_name:
        return None
    name = _key(npc_name)
    coords = list(dict.fromkeys(tuple(row["coords"]) for row in guide.get("route") or ()
                               if row.get("coords") and any(
                                   _key(line.get("npc") or "") == name and line.get("phase") in {"in_progress", "end"}
                                   for line in row.get("instructions") or ())))
    return {"name": npc_name, "coords": coords} if coords else None


def guide_npc_stop_after(guide: dict, objective: dict, previous: dict) -> dict | None:
    """Use a named NPC stop after the last confirmed, unambiguous guide position."""
    coords = [previous.get("x"), previous.get("y")]
    rows = guide.get("route") or ()
    anchors = [index for index, row in enumerate(rows) if row.get("coords") == coords]
    if None in coords or len(anchors) != 1:
        return None
    description = f" {_key(objective.get('description') or '')} "
    matches = {}
    for row in rows[anchors[0] + 1:]:
        if not row.get("coords"):
            continue
        for line in row.get("instructions") or ():
            name = _key(line.get("npc") or "")
            if line.get("phase") == "in_progress" and name and f" {name} " in description:
                matches.setdefault(tuple(row["coords"]), {
                    "objective_id": objective["objective_id"], "coords": row["coords"],
                    "section_index": row.get("section_index"), "instruction": line["text"],
                    "source": "named guide stop after confirmed quest progress",
                })
    return next(iter(matches.values())) if len(matches) == 1 else None


def guide_local_post_fight_actor(guide: dict, quest: dict, objective: dict, map_id: int,
                                coords: tuple[int, int], actors: dict[int, str]) -> int | None:
    """Resolve the walkthrough's explicit local handoff after combat."""
    sequence = quest.get("all_objectives") or quest.get("objectives") or ()
    prior = next((left for left, right in zip(sequence, sequence[1:])
                  if right.get("objective_id") == objective.get("objective_id")), {})
    if (objective.get("protocol_observed") is not True or objective.get("reached")
            or objective.get("map_id") != map_id or prior.get("map_id") != map_id
            or prior.get("protocol_observed") is not True or prior.get("reached") is not True
            or not re.match(r"^(?:parler|talk)\b", norm(objective.get("description") or ""))):
        return None
    names = set()
    for row in guide.get("route") or ():
        if row.get("coords") != list(coords):
            continue
        for line in row.get("instructions") or ():
            if norm(line.get("quest") or "") != norm(quest.get("quest") or ""):
                continue
            match = re.match(
                r"^(?:une fois le combat termine|apres le combat|after the fight),?\s+"
                r"(?:parlez a|talk to|speak to)\s+([^.!?]+)[.!?]?$",
                norm(line.get("text") or ""),
            )
            if match:
                names.add(match[1].strip())
    matches = [ident for ident, name in actors.items() if norm(name) in names]
    return matches[0] if len(names) == len(matches) == 1 else None


def guide_next_dialogue_after(guide: dict, previous: dict) -> dict | None:
    """Find the first dialogue at the explicit next stop after a known objective."""
    coords = [previous.get("x"), previous.get("y")]
    rows = guide.get("route") or ()
    if None in coords:
        return None
    matches = []
    for before, after in zip(rows, rows[1:]):
        target = after.get("coords")
        if before.get("coords") != coords or not target:
            continue
        onward = {tuple(map(int, match.groups())) for line in before.get("context") or ()
                  if re.match(r"^(?:ensuite,?\s+)?(?:allez|go)\b", norm(line.get("text") or ""))
                  for match in re.finditer(r"\[\s*(-?\d+)\s*,\s*(-?\d+)\s*\]", line["text"])}
        if onward != {tuple(target)}:
            continue
        descend = False
        for line in after.get("instructions") or ():
            text = _key(line.get("text") or "")
            descend |= bool(re.match(r"^(?:descendez|go down|descend)\b", text))
            if not text or re.match(r"^(?:entrez|prenez le passage|montez|descendez|enter|go down|descend)\b", text):
                continue
            if line.get("phase") == "in_progress" and line.get("npc") and len(line.get("replies") or ()) == 1:
                matches.append({"name": line["npc"], "coords": [target], "reply": line["replies"][0],
                                **({"descend": True} if descend else {})})
            break
    return matches[0] if len(matches) == 1 else None


def guide_ingredient_dialogue(guide: dict, requirements: list[dict], npc_name_in_objective) -> dict | None:
    """Bind a missing ingredient named for an NPC to that NPC's guide dialogue."""
    for requirement in requirements:
        if not requirement.get("missing"):
            continue
        name = npc_name_in_objective(requirement.get("resource") or "")
        if not name:
            continue
        matches = {(tuple(row["coords"]), line["replies"][0]) for row in guide.get("route") or ()
                   if row.get("coords") for line in row.get("instructions") or ()
                   if line.get("phase") == "in_progress" and _key(line.get("npc") or "") == _key(name)
                   and len(line.get("replies") or ()) == 1}
        if len(matches) == 1:
            coords, reply = next(iter(matches))
            return {"name": name, "coords": [coords], "reply": reply, "item_id": requirement["item_id"]}
    return None


def guide_next_interactive_stop(guide, objective, previous_map, current_map, position, positions_at, outgoing):
    """Keep the next explicit interactive after a confirmed walkthrough step."""
    origin = position(previous_map) or {}
    coords = [origin.get("x"), origin.get("y")]
    rows = guide.get("route") or ()
    anchors = [index for index, row in enumerate(rows) if row.get("coords") == coords]
    if None in coords or len(anchors) != 1 or anchors[0] + 1 >= len(rows):
        return None
    before, after = rows[anchors[0]:anchors[0] + 2]
    target = after.get("coords")
    if not target:
        return None
    onward = [tuple(map(int, match.groups())) for line in before.get("context") or ()
              if re.match(r"^(?:ensuite,?\s+)?(?:allez|go)\b", norm(line.get("text") or ""))
              for match in re.finditer(r"\[\s*(-?\d+)\s*,\s*(-?\d+)\s*\]", line["text"])]
    if onward != [tuple(target)]:
        return None
    actions = [line["text"] for line in after.get("instructions") or () if line.get("text")]
    if not actions or not re.match(r"^(?:cliquez|click)\b", norm(actions[0])):
        return None
    variants = {mid for mid, _ in positions_at(*target)}
    teleport = len(actions) > 1 and re.match(r"^(?:une fois teleporte|after teleporting)\b", norm(actions[1]))
    if teleport:
        links = {(mid, edge.to_map_id) for mid in variants for edge in outgoing(mid)
                 if edge.direction == 255 and edge.skill_id > 0 and not edge.criterion
                 and edge.to_map_id != mid and edge.to_map_id in variants}
        if len(links) != 1:
            return None
        entry, arrival = next(iter(links))
        destination = arrival if current_map in (entry, arrival) else entry
        if destination == arrival:
            actions = actions[1:]
    else:
        if len(variants) != 1:
            return None
        destination = next(iter(variants))
    return {"objective_id": objective["objective_id"], "destination_map_id": destination,
            "coords": target, "section_index": after.get("section_index"),
            "arrival_walkthrough": actions,
            "source": "next guide action after confirmed quest progress"}


def guide_prerequisite_before_delivery(guide: dict, quest: dict, delivery: dict) -> dict | None:
    """Find an unfinished same-stage step explicitly placed before a shared hand-in."""
    params = delivery.get("parameters") or {}
    recipient_id = params.get("parameter0")
    recipient = _key((delivery.get("parameter_labels") or {}).get("parameter0") or "")
    quest_name = _key(quest.get("quest") or "")
    if delivery.get("type_id") != 3 or not recipient_id or not recipient or not quest_name:
        return None
    objectives = [item for item in (quest.get("all_objectives") or quest.get("objectives") or ())
                  if item.get("protocol_observed") is True and not item.get("reached")]
    handins = [item for item in objectives if item.get("type_id") == 3
               and (item.get("parameters") or {}).get("parameter0") == recipient_id
               and item.get("map_id") == delivery.get("map_id")]
    if len(handins) < 2:
        return None
    rows = list(guide.get("route") or ())
    boundary = next((index for index, row in enumerate(rows)
                     if any(_key(line.get("npc") or "") == recipient and line.get("phase") == "end"
                            and _key(line.get("quest") or "") == quest_name for line in row.get("instructions") or ())), None)
    if boundary is None:
        return None
    for row in rows[:boundary]:
        for line in row.get("instructions") or ():
            if line.get("phase") != "in_progress" or _key(line.get("quest") or "") != quest_name:
                continue
            names = {_key(tag["name"]) for tag in line.get("tags") or ()
                     if tag.get("kind") == "item" and tag.get("name")}
            matches = []
            for item in objectives:
                label = f" {_key(item.get('description') or '')} "
                npc = _key((item.get("parameter_labels") or {}).get("parameter0") or "")
                if ((item.get("type_id") == 1 and npc and _key(line.get("npc") or "") == npc)
                        or (item.get("type_id") == 0 and any(f" {name} " in label for name in names))):
                    matches.append(item)
            if len(matches) == 1:
                return matches[0]
    return None


def guide_combat_rules(guide: dict, quest_name: str, coords: tuple[int, int] | None) -> dict:
    """Resolve explicit encounter rules for the current stop and quest."""
    if coords is None:
        return {}
    lines = [line for row in guide.get("route") or () if row.get("coords") == list(coords)
             for line in row.get("instructions") or () if _key(line.get("quest") or "") == _key(quest_name)]
    targets = {
        tag["game_id"]
        for line in lines
        if re.match(r"^(?:le but du combat est de (?:tuer|vaincre)|to win (?:the fight )?(?:kill|defeat))\b",
                     _key(line.get("text") or ""))
        for tag in line.get("tags") or ()
        if tag.get("kind") == "monster" and type(tag.get("game_id")) is int
        and tag.get("name") and f" {_key(tag['name'])} " in f" {_key(line['text'])} "
    }
    if len(targets) != 1:
        return {}
    texts = [_key(line.get("text") or "") for line in lines]
    positioning = next((match for text in texts if (match := re.search(
        r"\bplacer les? (.+?) proche(?:s)? du boss et les? (.+?) loin de lui\b", text))), None)
    radius = next((int(match[1]) for text in texts if (match := re.search(
        r"\bzone de (\d+) cases autour\b", text))), None)
    directions = {}
    if positioning and radius is not None:
        for line in lines:
            for tag in line.get("tags") or ():
                name = _key(tag.get("name") or "")
                if tag.get("kind") != "monster" or not name:
                    continue
                # The recommendation often abbreviates names after the
                # first actor in a list; match the suffix of tagged names.
                for names, nearby in ((positioning[1], True), (positioning[2], False)):
                    if re.search(rf"\b{re.escape(name.split()[-1])}\b", names):
                        directions[name] = nearby
    return {"target": next(iter(targets)),
            "summon_melee_lethal": any(re.search(r"\binvoque(?:s|es)? (?:os|tuent) au (?:cac|corps a corps)\b", text)
                                       for text in texts),
            "summon_swaps_on_hit": any(re.search(r"\bechangez de place avec .+ si vous (?:la|le|les) tapez\b", text)
                                       for text in texts),
            **({"summon_positioning": directions, "effect_radius": radius} if directions else {})}


def guide_local_talk(guide: dict, state: Any, objective: dict, quest_name: str,
                     *, connected_rooms: set[tuple[int, int]] = frozenset()) -> dict | None:
    """Bind an explicit local conversation objective to a unique guide NPC and live actor."""
    description = _key(objective.get("description") or "")
    searching = bool(re.match(r"^(?:chercher|retrouver|rechercher|find|search for)\b", description))
    if (state.coords is None or state.map_id != objective.get("map_id")
            or objective.get("protocol_observed") is not True or objective.get("reached")
            or objective.get("type_id", 0) != 0
            or not (searching or re.match(r"^(?:parler (?:a|au|aux)|s adresser (?:a|au|aux)|talk to|speak to)\b", description)
                    or re.match(r"^se rendre .+ pour remettre\b", description))):
        return None
    names_and_replies = {
        (_key(line["npc"]), next(iter(line.get("replies") or ()), None))
        for row in guide.get("route") or ()
        for index, line in enumerate(row.get("instructions") or ())
        if (row.get("coords") == list(state.coords) or (
            searching and tuple(row.get("coords") or ()) in connected_rooms
            and any(re.search(r"\b(?:sortir|ressortir|exit|emerge)\b", norm(prior.get("text") or ""))
                    for prior in row["instructions"][:index])))
        and line.get("npc") and line.get("phase") in ({"in_progress"} if searching else {"in_progress", "end"})
        and _key(line.get("quest") or "") == _key(quest_name)
        and (len(line.get("replies") or ()) <= 1 if searching else len(line.get("replies") or ()) == 1)
        and re.match(r"^(?:parlez (?:a|au|aux)|adressez vous (?:a|au|aux)|talk to|speak to)\b", _key(line.get("text") or ""))
    }
    if len(names_and_replies) != 1:
        return None
    name, reply = next(iter(names_and_replies))
    actors = [actor for actor in state.actors.values()
              if actor.kind == "npc" and actor.alive and actor.cell is not None
              and actor.metadata.get("npc_id") is not None and _key(actor.name or "") == name]
    return {"name": actors[0].name, "coords": [list(state.coords)], "reply": reply,
            "checked_maps": [], "objective_id": objective.get("objective_id")} if len(actors) == 1 else None



def guide_dialogue_resume_actor(guide: dict, state: Any, quest: dict, objective: dict, attempts: list) -> Any | None:
    """Return to a guide NPC whose conversation advanced this same unfinished objective."""
    if (state.coords is None or state.map_id != objective.get("map_id") or objective.get("reached")
            or objective.get("protocol_observed") is not True):
        return None
    local_names = {_key(line["npc"])
                   for row in guide.get("route") or () if row.get("coords") == list(state.coords)
                   for line in row.get("instructions") or () if line.get("npc")}
    previous_npcs = {
        attempt["npc_id"] for attempt in attempts
        if attempt.get("npc_id") is not None and attempt.get("map_id") == state.map_id
        and (progress := attempt.get("progress") or {}).get("quest_id") == quest.get("quest_id")
        and progress.get("step_id") == quest.get("step_id")
        and any(item.get("objective_id") == objective.get("objective_id") and not item.get("reached")
                for item in progress.get("objectives") or ())
        and any(turn.get("confirmed") and turn.get("next_message_id") is not None
                for turn in attempt.get("turns") or ())
    }
    actors = [actor for actor in state.actors.values()
              if actor.kind == "npc" and actor.alive and actor.cell is not None
              and actor.metadata.get("npc_id") in previous_npcs and _key(actor.name or "") in local_names]
    return actors[0] if len(actors) == 1 else None

def guide_follower_actor(guide: dict, state: Any, objective: dict) -> Any | None:
    """Resolve a guide's follower recruitment to the live actor who joins."""
    if (state.coords is None or state.dialog is not None or state.map_id != objective.get("map_id")
            or objective.get("protocol_observed") is not True or objective.get("reached")):
        return None
    description = f" {_key(objective.get('description') or '')} "
    names = {_key(line["npc"]) for row in guide.get("route") or () if row.get("coords") == list(state.coords)
             for line in row.get("instructions") or ()
             if line.get("npc") and line.get("phase") in {"in_progress", "end"}
             and re.search(r"\b(?:personnage suiveur|follower)\b", _key(line.get("text") or ""))
             and f" {_key(line['npc'])} " in description}
    actors = [actor for actor in state.actors.values()
              if actor.kind == "npc" and actor.alive and actor.cell is not None
              and actor.metadata.get("npc_id") is not None and _key(actor.name or "") in names]
    return actors[0] if len(actors) == 1 else None


def guide_referenced_interactive(guide: dict, coords: tuple[int, int] | None) -> bool:
    """Verify that a local click refers back to another local click instruction."""
    route = guide.get("route") or ()
    if coords is None:
        return False
    labels = {}
    for row in route:
        if row.get("coords") != list(coords):
            continue
        for line in row.get("instructions") or ():
            if line.get("phase") not in {"in_progress", "end"}:
                continue
            match = re.match(r"^(?:double )?cliquez sur (.+?)(?: ci dessous| comme a|$)", _key(line.get("text") or ""))
            if match:
                labels.setdefault(row["step"], []).append((match[1], line.get("references") or ()))
    return any(reference.get("guide_id") in {0, guide.get("guide_id")} and reference.get("step") != step
               and any(target == label for target, _ in labels.get(reference.get("step"), ()))
               for step, instructions in labels.items() for label, references in instructions for reference in references)


def guide_inventory_item(guide: dict, state: Any, objective: dict) -> dict | None:
    """Resolve an explicit item-use objective against the guide and the live bag."""
    from .world.quest_criteria import criterion_branches

    target_map = objective.get("map_id")
    if (state.map_id is None or state.coords is None or (target_map and target_map != state.map_id) or state.dialog is not None
            or objective.get("protocol_observed") is not True or objective.get("reached")
            or state.inventory.get("observed") is not True):
        return None
    words = _key(str(objective.get("description") or "")).split()
    if not words or words[0] not in {"utiliser", "lire", "consommer", "boire", "use", "read", "consume", "drink"}:
        return None
    target = " " + " ".join(words[1:]).removeprefix("l ").removeprefix("la ").removeprefix("le ") + " "
    if len(target.strip()) < 4:
        return None
    instructions = []
    for row in guide.get("route") or ():
        if target_map and row.get("coords") != list(state.coords):
            continue
        for line in row.get("instructions") or ():
            if line.get("phase") not in {"in_progress", "end"}:
                continue
            instruction = _key(line.get("text") or "")
            if re.match(r"^(?:(?:double )?cliquez(?: sur)?|utilisez|lisez|consommez|buvez|use|read|consume|drink|double click)\b", instruction):
                instructions.append(f" {instruction} ")
    candidates = []
    for item in state.inventory.get("objects") or ():
        if item.get("position") != 63 or type(item.get("uid")) is not int:
            continue
        name = f" {_key(item.get('name') or '')} "
        criteria = str(item.get("criteria") or "")
        if not any(name in line for line in instructions):
            continue
        if not target_map and "|" in criteria:
            continue
        try:
            branches = criterion_branches(criteria)
        except ValueError:
            continue
        objective_check = f"Qo={objective.get('objective_id')}"
        map_check = f"Pm={state.map_id}"
        for branch in branches:
            if any(atom.startswith(("Qo", "Pm")) and atom not in {objective_check, map_check} for atom in branch):
                continue
            exact_use = bool(target_map) and objective_check in branch and branch <= {objective_check, map_check}
            if target in name or exact_use:
                candidates.append(item)
                break
    return candidates[0] if len(candidates) == 1 else None


def guide_gathering_waypoints(guide: dict, item_id: int) -> list[tuple[int, int]]:
    """Keep guide coordinates tied to the exact gathered item."""
    starts = []
    checkpoints = []
    for row in guide.get("route") or ():
        coords = row.get("coords") or ()
        if len(coords) != 2 or any(type(value) is not int for value in coords):
            continue
        point = tuple(coords)
        for line in row.get("instructions") or ():
            if line.get("phase") != "in_progress" or not any(
                tag.get("kind") == "item" and tag.get("game_id") == item_id
                and type(tag.get("quantity")) is int and tag["quantity"] > 0
                for tag in line.get("tags") or ()
            ):
                continue
            text = _key(line.get("text") or "")
            if re.search(r"\b(?:recoltez|recolter|ramassez|ramasser|sur des|sur les|gather|harvest|pick up)\b", text):
                starts.append(point)
            else:
                checkpoints.append(point)
    return list(dict.fromkeys(starts + checkpoints)) if starts else []


def guide_acquired_item(guide: dict, arrival: str, inventory: dict) -> tuple[dict, str] | None:
    """Resolve an explicitly collected quest item and the following use instruction."""
    if inventory.get("observed") is not True:
        return None
    sections = guide.get("sections") or ()
    rows = guide.get("route") or ()
    for pickup, use in zip(rows, rows[1:]):
        index = pickup.get("section_index")
        if type(index) is not int or index >= len(sections) or sections[index] != arrival:
            continue
        if pickup.get("coords") != use.get("coords"):
            return None
        acquired = {tag["game_id"] for line in pickup["instructions"]
                    if re.match(r"^cliquez sur .+ pour prendre\b", _key(line["text"]))
                    for tag in line["tags"] if tag.get("kind") == "item" and type(tag.get("game_id")) is int}
        used = {tag["game_id"] for line in use["instructions"]
                if re.match(r"^(?:double cliquez|utilisez)\b", _key(line["text"]))
                for tag in line["tags"] if tag.get("kind") == "item" and type(tag.get("game_id")) is int}
        objects = [item for item in inventory.get("objects") or ()
                   if item.get("gid") in acquired & used and item.get("position") == 63
                   and type(item.get("uid")) is int]
        if len(objects) == 1:
            steps = " ".join(line["text"] for line in pickup.get("context") or ())
            return objects[0], steps
        return None
    return None


def guide_equipment_detour(guide: dict, npc: str, replies: list[str]) -> dict | None:
    """Find a guide's explicit exit, object pickup and equipment sequence after a dialogue."""
    answered = {norm(reply).strip(".!? ") for reply in replies}
    if not npc or not answered:
        return None
    rows = guide.get("route") or ()
    for index, row in enumerate(rows):
        matching = [reply for line in row["instructions"] if norm(npc) in norm(line["text"])
                    for reply in line.get("replies") or () if norm(reply).strip(".!? ") in answered]
        if len(set(matching)) != 1:
            continue
        left_building = False
        for following in rows[index + 1:]:
            if following.get("coords") != row.get("coords"):
                break
            lines = following["instructions"]
            if not lines:
                left_building |= any(re.search(r"\b(?:sortez|sortir)\b", norm(line["text"]))
                                     for line in following.get("context") or ())
                continue
            if left_building:
                for pickup, equip in zip(lines, lines[1:]):
                    if not _key(pickup["text"]).startswith("cliquez sur ") or not _key(equip["text"]).startswith("equipez "):
                        continue
                    items = [tag for tag in equip["tags"] if tag.get("kind") == "item" and type(tag.get("game_id")) is int]
                    if len(items) == 1:
                        return {"item_id": items[0]["game_id"], "name": items[0]["name"],
                                "coords": following["coords"], "instructions": [pickup["text"], equip["text"]],
                                "reply": matching[0]}
            break
    return None


def collection_before_turn_in(guide: dict, quest: dict, selected_id: int | None) -> dict | None:
    """Use explicit collection stops that precede the delivery in this walkthrough."""
    objectives = quest.get("objectives") or ()
    delivery = next((o for o in objectives if o.get("objective_id") == selected_id
                     and o.get("type_id") == 3 and o.get("protocol_pending") is True), None)
    if not delivery:
        return None
    name = _key((delivery.get("parameter_labels") or {}).get("parameter0") or "")
    if not name:
        return None
    candidates = {}
    for objective in objectives:
        if objective.get("type_id") == 0 and objective.get("protocol_pending") is True and not objective.get("reached"):
            coords = objective.get("coords") or {}
            candidates.setdefault((coords.get("x"), coords.get("y")), []).append(objective)
    ordered = []
    for stop in guide.get("route") or ():
        instructions = stop.get("instructions") or ()
        if any(line.get("phase") == "end" and _key(line.get("npc") or "") == name for line in instructions):
            return ordered[0] if ordered else None
        nearby = candidates.get(tuple(stop.get("coords") or ()), ())
        if len(nearby) == 1 and any(line.get("phase") == "in_progress"
                and re.match(r"^(?:double[- ]cliquez|cliquez)\s+sur\b", norm(line.get("text") or ""))
                for line in instructions):
            ordered.append(nearby[0])
    return None


def guide_interactive(guide: dict, state: Any, objective: dict, attempted: set[int]) -> int | None:
    """Pick a live map object named by both the objective and a local guide instruction."""
    if state.coords is None or objective.get("map_id") != state.map_id:
        return None
    description = f" {_key(str(objective.get('description') or ''))} "
    instructions = [
        f" {_key(line['text'])} "
        for row in guide.get("route") or () if row["coords"] == list(state.coords)
        for line in row["instructions"] if line["phase"] in {"in_progress", "end"}
        and re.match(r"^(?:double[- ]cliquez|cliquez)\s+sur\b", norm(line["text"]))
    ]
    matches = set()
    for element in state.interactives.values():
        details = element.details or {}
        name = _key(element.name or "")
        if (len(name) >= 3 and element.id not in attempted and element.cell is not None
                and element.available is not False and details.get("resource_id") is None
                and any(skill.get("skill_instance_uid") is not None for skill in details.get("skill_instances") or ())
                and f" {name} " in description and any(f" {name} " in line for line in instructions)):
            matches.add(element.id)
    return next(iter(matches)) if len(matches) == 1 else None


def guide_reply(guide: dict, state: Any, dialog: dict, options: list[dict],
                *, objective: dict | None = None, starter: bool = False) -> dict | None:
    """Resolve a live reply only within the guide stop and NPC for this objective."""
    npc = dialog.get("npc")
    if not npc or state.coords is None:
        return None
    if not starter:
        # A nearby guide NPC can also be involved in earlier or unrelated
        # quest work. Bind the stop to the currently observed objective.
        if (not objective or objective.get("protocol_observed") is False
                or objective.get("reached") or objective.get("map_id") != state.map_id):
            return None
        target = (objective.get("parameter_labels") or {}).get("parameter0")
        target_id = (objective.get("parameters") or {}).get("parameter0")
        if not target or _key(str(target)) != _key(npc):
            return None
        if objective.get("type_id") in {1, 3, 9} and target_id is not None and dialog.get("npc_id") != target_id:
            return None
    matches = {}
    for row in guide.get("route") or ():
        if row["coords"] != list(state.coords):
            continue
        for line in row["instructions"]:
            phase = line["phase"]
            if (starter and phase != "start") or (not starter and phase not in {"in_progress", "end"}):
                continue
            guide_npc, live_npc = _key(line.get("npc") or ""), _key(npc)
            inherited_name = (starter and guide_npc.startswith(live_npc + " et ")
                              and re.match(r"^(?:reparlez lui|parlez lui de nouveau|talk to them again)\b",
                                           _key(line.get("text") or "")))
            if guide_npc != live_npc and not inherited_name:
                continue
            for reply in line["replies"]:
                key = _key(reply)
                truncated = reply.rstrip().endswith(("…", "...")) and len(key.split()) >= 4
                for option in options:
                    value = _key(str(option.get("text") or ""))
                    if key and (value == key or (truncated and value.startswith(key + " "))) and option.get("reply_id") is not None:
                        matches[option["reply_id"]] = option
    return next(iter(matches.values())) if len(matches) == 1 else None
