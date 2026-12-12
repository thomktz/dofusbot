"""Evidence-bound model interpretation of walkthroughs for live objectives."""
from __future__ import annotations

import hashlib
import json
import re
from typing import Any
from ..textnorm import norm, tokens


def guide_dungeon_destination(steps: list[str], dungeon_named) -> dict | None:
    """Resolve an explicit dungeon entry instruction against the installed catalog."""
    matches = {}
    for step in steps:
        entry = re.fullmatch(r"(?:entrez dans|enter)\s+(?:(?:le|la|les|the)\s+|l')?(.+?)\s*[.!]?", norm(step))
        if entry and (dungeon := dungeon_named(entry[1])):
            matches[dungeon["id"]] = dungeon
    return next(iter(matches.values())) if len(matches) == 1 else None


def visit_purchase_requirement(npc_name: str, sections: list[str], items_named_in, npc_named_in) -> dict | None:
    """Resolve a priced prerequisite explicitly attached to a visit in the guide."""
    if not npc_name:
        return None
    recipient = re.compile(r"(?<!\w)" + re.escape(norm(npc_name)) + r"(?!\w)")
    matches = {}
    for section in sections:
        prior = ""
        for sentence in re.split(r"(?<=[.!?])\s+", section):
            text = norm(sentence)
            requirement = re.search(r"\b(?:il (?:vous|te) faudra|(?:vous aurez|tu auras) besoin|you (?:must have|will need))\b", text)
            price = re.search(r"\b([1-9]\d*)\s+kamas?\b", text)
            purchase = re.search(r"\b(?:acheter a|acheter aupres de|buy from)\s+(.+)", text)
            coordinates = set(re.findall(r"\[\s*(-?\d+)\s*,\s*(-?\d+)\s*\]", prior + " " + sentence))
            if requirement and price and purchase and len(coordinates) == 1 and recipient.search(norm(prior + " " + sentence)):
                vendor = npc_named_in(purchase[1])
                items = items_named_in(sentence)
                if vendor and norm(vendor) != norm(npc_name) and len(items) == 1:
                    item = items[0]
                    name = norm(item["resource"])
                    quantity_match = re.search(r"(?<!\w)([1-9]\d*|un|une|one)\s+" + re.escape(name) + r"(?!\w)", text)
                    if quantity_match:
                        quantity_text = quantity_match[1]
                        quantity = int(quantity_text) if quantity_text.isdecimal() else 1
                        coords = [int(value) for value in next(iter(coordinates))]
                        key = item["item_id"], quantity, norm(vendor), tuple(coords)
                        matches[key] = {**item, "target_quantity": quantity, "delivery_instruction": sentence,
                                        "purchase": {"coords": coords, "instruction": sentence, "vendor": vendor}}
            prior = sentence
    return next(iter(matches.values())) if len(matches) == 1 else None


def verified_guide_fact_reply(steps: list[str], question: str, options: list[dict], facts: dict) -> dict | None:
    """Apply a walkthrough rule whose input value is already known."""
    body = norm(question)
    rules = [norm(step) for step in steps]
    matches = []
    gender = facts.get("character_gender")
    if (gender in {"male", "female"} and re.search(r"\b(?:sexe|gender|sex)\b", body)
            and any(re.search(r"\b(?:sexe de votre personnage|your character.s (?:gender|sex))\b", rule) for rule in rules)):
        names = {"male": {"masculin", "male"}, "female": {"feminin", "female"}}
        matches.extend(option for option in options
                       if norm(option.get("text") or "").strip("«»\"' .!?") in names[gender])
    pods = facts.get("free_pods")
    if type(pods) is int and pods >= 0 and re.search(r"\b(?:porter|carry)\b", body):
        ranges = [m for rule in rules for m in re.finditer(
            r"\bentre\s+(\d+)\s+et\s+(\d+)\s+pods?\s+libres?\s*,\s*repondez\s+(.+?)[.!?]?$", rule)]
        floors = [m for rule in rules for m in re.finditer(
            r"\b(\d+)\s+pods?\s+(?:de\s+)?libres?\s+ou\s+plus\s*,\s*repondez\s+(.+?)[.!?]?$", rule)]
        answers = {m[3] for m in ranges if int(m[1]) <= pods <= int(m[2])}
        answers.update(m[2] for m in floors if pods >= int(m[1]))
        for answer in answers:
            phrase = answer.rstrip(".!? ")
            if not set(phrase.split()[1:]).intersection(body.split()):
                continue
            matches.extend(option for option in options
                           if re.match(re.escape(phrase) + r"(?:\s|$)", norm(option.get("text") or "").strip("«»\"' .!?")))
    return matches[0] if len(matches) == 1 else None


def numbered_guide_reply(steps: list[str], question: str, options: list[dict]) -> dict | None:
    """Match the literal answer in a numbered guide question to a live reply."""
    def words(text: str) -> list[str]:
        value = norm(text)
        meaningful = tokens(value)
        return [word for word in re.findall(r"\w+", value) if word in meaningful]

    candidates = {}
    for step in steps:
        line = re.fullmatch(r"(?:premiere|[a-z]+ieme|\d+(?:e|er)?) question\s*:\s*(.+)", norm(step))
        if not line:
            continue
        expected = words(line[1])
        if not expected or not set(expected).intersection(words(question)):
            continue
        for option in options:
            if words(option.get("text") or "") == expected:
                candidates[option["reply_id"]] = option
    return next(iter(candidates.values())) if len(candidates) == 1 else None


def conditional_guide_replies(steps: list[str], question: str, options: list[dict]) -> list[int]:
    """Resolve a quoted condition and its two explicitly named answers."""
    def label(text: str) -> str:
        return norm(text).strip("«»\"' .!?")

    pattern = (r'\b(?:si|if)\b[^.!?]*?["«“]([^"»”]+)["»”][^.!?]*?'
               r'\b(?:repondez|repondre|answer|reply)\s+([^.!?]+)[.!?]\s*'
               r'(?:sinon|otherwise)\b\s*[, :]*'
               r'(?:(?:repondez|repondre|answer|reply)\s+)?([^.!?]+)')
    available = {}
    for option in options:
        available.setdefault(label(option.get("text") or ""), []).append(option["reply_id"])
    pairs = set()
    for step in steps:
        for cue, yes, no in re.findall(pattern, norm(step)):
            first, second = available.get(label(yes), ()), available.get(label(no), ())
            if label(cue) in label(question) and len(first) == len(second) == 1 and first != second:
                pairs.add((first[0], second[0]))
    return list(next(iter(pairs))) if len(pairs) == 1 else []


async def choose_reply_for_effect(coordinator: Any, account_id: int, intent: dict, dialog: dict,
                                  alternatives: list[str], *, review_empty: bool = False) -> dict:
    """Assess one live stage against the intended effect, including a different interaction."""
    current = dialog.get("current") or {}
    replies = {item["reply_id"]: item.get("text") for item in current.get("options") or ()
               if type(item.get("reply_id")) is int and item.get("text")}
    if not replies and not review_empty:
        return {"reason": "The current dialogue has no decoded replies.", "decision": "uncertain", "reply_id": None}

    guide_steps = [text for text in intent.get("guide_steps", ()) if text]
    guide_refs = list(range(1, len(guide_steps) + 1))
    facts = {key: value for key, value in (intent.get("confirmed_facts") or {}).items() if value is not None}
    conditional_steps = {index for index, step in enumerate(guide_steps, start=1)
                         if re.search(r"\b(?:if|unless|si|a condition que)\b", norm(step))}

    def validate(data):
        if not isinstance(data, dict):
            raise ValueError("expected an interaction decision")
        reason = data.get("reason")
        if not isinstance(reason, str) or not reason.strip():
            raise ValueError("give a short reason grounded in the current objective and the available evidence")
        kind, ident = data.get("decision"), data.get("reply_id")
        if guide_steps:
            source = data.get("guide_step")
            if source is not None and (type(source) is not int or source not in guide_refs):
                raise ValueError("cite a supplied guide instruction or use null when none applies")
            fact = data.get("condition_fact")
            if fact is not None and (not isinstance(fact, str) or fact not in facts):
                raise ValueError("the deciding fact must come from the supplied observations")
            if kind == "reply" and source in conditional_steps and fact is None:
                raise ValueError("this guide instruction is conditional; cite a confirmed fact or stay uncertain")
            assessments = data.get("options")
            if (not isinstance(assessments, list) or not all(isinstance(item, dict) for item in assessments)
                    or len(assessments) != len(replies)
                    or any(type(item.get("reply_id")) is not int
                           or item.get("verdict") not in ("supports", "contradicts", "unknown") for item in assessments)
                    or {item["reply_id"] for item in assessments} != set(replies)):
                raise ValueError("assess every available reply once before making a decision")
            supported = {item["reply_id"] for item in assessments if item["verdict"] == "supports"}
            if kind == "reply" and ident not in supported:
                raise ValueError("select only a reply supported by your comparison")
            if kind == "different_action" and supported:
                raise ValueError("keep the dialogue open while it has a supported reply")
        if kind == "reply" and type(ident) is int and ident in replies:
            return data
        if kind in {"different_action", "uncertain"} and ident is None:
            return data
        raise ValueError("choose a live reply, a different interaction, or uncertainty")

    properties = {}
    if guide_steps:
        properties = {
            "guide_step": {"enum": [None, *guide_refs], "description": "Number of the guide instruction that applies to this question, or null."},
            "condition_fact": {"enum": [None, *facts], "description": "Confirmed fact that determines the branch of a conditional instruction, or null."},
            "options": {"type": "array", "minItems": len(replies), "maxItems": len(replies), "items": {
                "type": "object", "properties": {"reply_id": {"enum": list(replies)},
                    "verdict": {"enum": ["supports", "contradicts", "unknown"]}},
                "required": ["reply_id", "verdict"], "additionalProperties": False}},
        }
    properties.update({
        "reason": {"type": "string", "minLength": 1,
                   "description": "One sentence naming the current guide step or live evidence that supports the choice."},
        "decision": {"enum": (["reply"] if replies else []) + ["different_action", "uncertain"]},
        "reply_id": {"enum": [None, *replies]},
    })
    schema = {"type": "object", "properties": properties,
              "required": list(properties), "additionalProperties": False}
    prompt = ("Which available reply advances the current objective? Compare the live question and its options "
              "against the applicable walkthrough instruction and confirmed game facts. Use dialogue history to "
              "find the current step. Skip instructions already completed, including acceptance of an active quest. "
              "An answer mentioned after 'except', 'avoid', or a negation is disallowed. If instructions allow a "
              "choice except for a named reply, the other replies fit that instruction. For a conditional answer, "
              "use the live value to evaluate its condition. Mark it unknown if the value is missing. "
              "A reply can advance the goal by opening a relevant next stage. Exclude already attempted replies "
              "from the same failed branch. Prior paths are ordered; a final edge marked as a defeat or no quest "
              "progress failed, while earlier edges marked advanced reached the next question. Compare the current "
              "path with those attempts and reconsider the first unresolved choice. "
              "Only purchase, transfer, fight, accept or travel to serve the objective. "
              "Choose different_action only on positive evidence this dialogue serves another purpose. "
              "If evidence is insufficient, choose uncertain. ")
    if guide_steps:
        prompt += ("First cite the applicable guide_step and the condition_fact if the guide requires a condition. "
                   "The guide's wording does not establish that the character meets the condition. "
                   "A prior reply belongs to its own question. Then classify each available option and write "
                   "one sentence of evidence before choosing the reply. ")
    prompt += "\n" + json.dumps({
        "immediate_objective": intent.get("immediate_objective"),
        "npc": dialog.get("npc"), "stage": current,
        "guide_instructions": [{"number": index, "text": text} for index, text in enumerate(guide_steps, start=1)],
        "confirmed_facts": facts,
        "confirmed_context": {key: value for key, value in intent.items()
                              if key not in {"immediate_objective", "guide_steps", "confirmed_facts"}},
        "other_actions": alternatives,
    }, ensure_ascii=False)
    result = await coordinator.chat_json(account_id, prompt, schema=schema, validate=validate,
                                         max_tokens=260 if guide_steps else 120)
    return validate(result.data)


async def read_visible_purchase(coordinator: Any, account_id: int, image: Any) -> dict | None:
    """Read the fields from a single live confirmation panel, with an explicit unknown result."""
    def validate(data):
        if not isinstance(data, dict) or type(data.get("confirm_visible")) is not bool:
            raise ValueError("expected a confirmation panel observation")
        for field in ("quantity", "unit_price"):
            if data.get(field) is not None and (type(data[field]) is not int or data[field] <= 0):
                raise ValueError("quantity and price must be positive integers or null")
        if data.get("item") is not None and not isinstance(data["item"], str):
            raise ValueError("item must be the visible name or null")
        return data

    schema = {"type": "object", "properties": {
        "confirm_visible": {"type": "boolean"}, "item": {"type": ["string", "null"]},
        "quantity": {"type": ["integer", "null"]}, "unit_price": {"type": ["integer", "null"]}},
        "required": ["confirm_visible", "item", "quantity", "unit_price"], "additionalProperties": False}
    response = await coordinator.chat_json(account_id,
        "Read the live Dofus shop confirmation screenshot. Transcribe the exact product name, the quantity "
        "displayed on the product row, and the unit price (Prix unitaire). Also say whether an enabled "
        "Acheter / Buy button is visible in this confirmation panel. Use null for any field you cannot read. "
        "The quantity and the unit price are different fields. Do not infer either from the other.",
        images=[image], schema=schema, validate=validate, max_tokens=120)
    return validate(response.data)


def confirmed_delivery_variants(inventory: dict, predecessors: list[dict]) -> set[str]:
    """Resolve short handoff names against items obtained in earlier objectives."""
    if inventory.get("observed") is not True:
        return set()
    confirmed = [norm(objective.get("description") or "") for objective in predecessors
                 if objective.get("reached") is True and objective.get("protocol_observed") is True
                 and re.match(r"^(?:recuperer|obtenir|ramasser|collecter|gather|collect|get)\b",
                              norm(objective.get("description") or ""))]
    return {name for item in inventory.get("objects") or () if int(item.get("quantity") or 0) > 0
            and (name := norm(item.get("name") or ""))
            and any(re.search(r"(?<!\w)" + re.escape(name) + r"(?!\w)", text) for text in confirmed)}


async def guide_delivery_requirements(coordinator: Any, account_id: int, objective: dict,
                                      items: list[dict], sections: list[str]) -> list[dict]:
    """Resolve hidden delivery prerequisites from guide evidence and installed item names."""
    catalog = {item["item_id"]: item["resource"] for item in items}
    passages = [sentence for section in sections for sentence in re.split(r"(?<=[.!?])\s+", section) if sentence]
    evidence = {i: [gid for gid, name in catalog.items()
                    if re.search(r"(?<!\w)" + re.escape(norm(name)) + r"(?!\w)", norm(text))]
                for i, text in enumerate(passages)}
    locations = {i: list({(int(x), int(y)) for x, y in re.findall(
        r"\[\s*(-?\d+)\s*,\s*(-?\d+)\s*\]", text)}) for i, text in enumerate(passages)}
    purchase_indices = {i for i, text in enumerate(passages) if len(locations[i]) == 1
                        and re.search(r"\b(?:achet\w*|buy|bought|purchase\w*|vend\w*)\b", norm(text))}

    def decode(data):
        if not isinstance(data, dict) or not isinstance(data.get("requirements"), list):
            raise ValueError("expected delivery requirements")
        result = []
        seen = set()
        for item in data["requirements"]:
            gid, quantity = item["item_id"], item["quantity"]
            delivery, source = item["delivery_index"], item["purchase_index"]
            if (type(gid) is not int or gid not in catalog or gid in seen
                    or type(quantity) is not int or not 1 <= quantity <= 10000
                    or type(delivery) is not int or gid not in evidence.get(delivery, ())):
                raise ValueError("require a unique game item, a positive quantity and a cited delivery instruction")
            purchase = None
            if source is not None:
                if type(source) is not int or source not in purchase_indices:
                    raise ValueError("purchase instructions must cite one exact source location")
                purchase = {"coords": list(locations[source][0]), "instruction": passages[source]}
            result.append({"item_id": gid, "resource": catalog[gid], "target_quantity": quantity,
                           "delivery_instruction": passages[delivery], "purchase": purchase})
            seen.add(gid)
        # A source often uses a pronoun immediately after a list of items.
        # Resolve the reference only where the previous sentence names the
        # items and the purchase sentence has one explicit location.
        named = {item["item_id"]: item for item in result}
        for i in sorted(purchase_indices):
            sentence = passages[i]
            source = norm(sentence)
            explicit = [gid for gid in evidence[i] if gid in named]
            if not explicit and i > 0 and re.match(r"(?:ce dernier|cette derniere|the latter)\b", source):
                prior = norm(passages[i - 1])
                prior_names = [(prior.rfind(norm(catalog[gid])), gid) for gid in evidence[i - 1] if gid in named]
                if len(prior_names) >= 2:
                    explicit = [max(prior_names)[1]]
            if len(explicit) == 1 and named[explicit[0]]["purchase"] is None:
                named[explicit[0]]["purchase"] = {"coords": list(locations[i][0]), "instruction": sentence}
        return result

    schema = {"type": "object", "properties": {"requirements": {"type": "array", "items": {
        "type": "object", "properties": {"item_id": {"enum": list(catalog)},
        "quantity": {"type": "integer", "minimum": 1, "maximum": 10000},
        "delivery_index": {"type": "integer"}, "purchase_index": {"type": ["integer", "null"]}},
        "required": ["item_id", "quantity", "delivery_index", "purchase_index"],
        "additionalProperties": False}}}, "required": ["requirements"], "additionalProperties": False}
    prompt = ("Which installed items must already be in the bag to complete this exact active objective? "
              "Use only quantities required at this step. Exclude rewards, future requirements and flavor text. "
              "For each item cite the delivery sentence that names it. If available, cite a separate sentence "
              "that says where to buy that item and contains exactly one coordinate. Resolve references such "
              "as 'the latter' from the preceding sentence. Do not cite the quest NPC's location as a shop. "
              "Return an empty requirements list if the walkthrough does not explicitly require items here.\n"
              + json.dumps({"objective": objective, "catalog": catalog, "walkthrough": dict(enumerate(passages))},
                           ensure_ascii=False))
    answer = await coordinator.chat_json(account_id, prompt, schema=schema,
                                         validate=lambda data: (decode(data), data)[1], max_tokens=340)
    return decode(answer.data)


def guide_start_location(prepared: dict) -> tuple[str | None, tuple[int, int]] | None:
    """Return the labelled starting coordinate and any explicit region."""
    sections = (prepared.get("guide") or {}).get("sections") or ()
    points = set()
    for section in sections:
        if not isinstance(section, str):
            continue
        for match in re.finditer(r"position\s+de\s+lancement\s*:\s*([^.\[\]]{0,80})\[\s*(-?\d+)\s*,\s*(-?\d+)\s*\]", section, re.IGNORECASE):
            region = match.group(1).strip(" :–—") or None
            points.add((region, (int(match.group(2)), int(match.group(3)))))
    return next(iter(points)) if len(points) == 1 else None


def guide_start_coordinates(prepared: dict) -> tuple[int, int] | None:
    location = guide_start_location(prepared)
    return location[1] if location else None


def validate_starter_interpretation(data: Any, sections: list[str]) -> dict:
    """Keep the model's first starter step tied to an actual guide passage."""
    if not isinstance(data, dict):
        raise ValueError("starter interpretation must be an object")
    index, kind = data.get("section_index"), data.get("kind")
    if type(index) is not int or not 0 <= index < len(sections):
        raise ValueError("starter step must cite a guide section")
    if kind not in {"interactive", "npc", "other", "unknown"}:
        raise ValueError("invalid starter target kind")
    target = data.get("target")
    if not isinstance(target, str) or not target.strip():
        raise ValueError("starter step must describe its target")
    return {"section_index": index, "kind": kind, "target": target.strip(),
            "instruction": sections[index]}


async def interpret_quest_starter(coordinator: Any, account_id: int, sections: list[str]) -> dict:
    """Identify the first action needed to accept an unstarted quest, not later steps."""
    schema = {"type": "object", "properties": {
        "section_index": {"type": "integer"},
        "kind": {"type": "string", "enum": ["interactive", "npc", "other", "unknown"]},
        "target": {"type": "string"}}, "required": ["section_index", "kind", "target"],
        "additionalProperties": False}
    prompt = ("Identify the FIRST in-game action that starts or accepts this quest, after reaching its starting map. "
              "Do not choose later instructions. A sign, poster, object or entrance is interactive, not an NPC. "
              "Cite the index of the actual section containing that action. If unclear choose unknown. "
              "Return target as a short description.\n" + json.dumps(
                  [{"section_index": i, "text": text} for i, text in enumerate(sections)], ensure_ascii=False))
    response = await coordinator.chat_json(account_id, prompt, schema=schema,
        validate=lambda data: validate_starter_interpretation(data, sections), max_tokens=200)
    return response.data


async def identify_guide_object(coordinator: Any, account_id: int, evidence: dict,
                                candidates: list[dict], image: Any) -> int | None:
    """Select a marked live object by its handle, with an explicit unknown choice."""
    identifiers = [candidate["element_id"] for candidate in candidates]

    def validate(value):
        if not isinstance(value, dict):
            raise ValueError("expected an interactive choice")
        ident = value.get("element_id")
        if ident is not None and (type(ident) is not int or ident not in identifiers):
            raise ValueError("use a listed live interactive ID")
        return value

    schema = {"type": "object", "properties": {"element_id": {"enum": [None, *identifiers]}},
              "required": ["element_id"], "additionalProperties": False}
    prompt = ("Find the object for the current quest objective on the live Dofus image. Each numbered marker starts at a live "
              "interactive sprite; use its listed element_id only if the marked object visibly matches the "
              "guide's instructions for the current objective. Steps for another room or already-satisfied "
              "prerequisites are context only. If no visible object matches, return null.\n"
              f"Guide target: {json.dumps(evidence, ensure_ascii=False)}\n"
              f"Marked candidates: {json.dumps(candidates, ensure_ascii=False)}")
    response = await coordinator.chat_json(account_id, prompt, images=[image], schema=schema,
                                           validate=validate, max_tokens=120)
    return validate(response.data).get("element_id")


async def choose_progressed_quest_reply(coordinator: Any, account_id: int, quest: dict, dialog: dict,
                                        guide: dict, inventory: dict, *,
                                        coords: tuple[int, int] | None = None) -> int | None:
    """Choose one live reply for the current phase of a quest already underway."""
    current = dialog.get("current") or {}
    options = [option for option in current.get("options") or () if type(option.get("reply_id")) is int]
    ids = {option["reply_id"] for option in options}
    objectives = [{key: item.get(key) for key in ("description", "reached")}
                  for item in quest.get("objectives") or ()]
    sections = [text for part in ("guide", "supplemental") for text in
                ((guide.get(part) or {}).get("sections") or ()) if isinstance(text, str)]
    local_sections = []
    if coords is not None:
        for index, text in enumerate(sections):
            locations = {(int(x), int(y)) for x, y in re.findall(r"\[\s*(-?\d+)\s*,\s*(-?\d+)\s*\]", text)}
            if coords in locations:
                local_sections.append(text)
                for following in sections[index + 1:index + 4]:
                    if re.search(r"\[\s*-?\d+\s*,\s*-?\d+\s*\]", following):
                        break
                    local_sections.append(following)
    guide_text = " ".join(norm(text) for text in sections)
    held = sorted({item["name"] for item in inventory.get("objects") or ()
                   if item.get("name") and norm(item["name"]) in guide_text})
    evidence = {"quest": quest.get("name"), "objectives": objectives, "map_coordinates": coords,
                "live_npc": dialog.get("npc"), "walkthrough_at_current_location": list(dict.fromkeys(local_sections)),
                "dialogue_history": dialog.get("history"), "current": current,
                "relevant_items_already_held": held, "walkthrough": sections[:24]}

    def validate(value):
        if not isinstance(value, dict) or "reply_id" not in value:
            raise ValueError("expected a reply ID or null")
        ident = value["reply_id"]
        if ident is not None and (type(ident) is not int or ident not in ids):
            raise ValueError("use one of the currently offered reply IDs")
        return value

    schema = {"type": "object", "properties": {"reply_id": {"enum": [None, *sorted(ids)]}},
              "required": ["reply_id"], "additionalProperties": False}
    prompt = ("Select the dialogue reply that advances the current unfinished objective. "
              "Objectives marked reached already happened. Use the same part of the walkthrough as the "
              "unfinished objective. Lead with the walkthrough at your current coordinates. A guide may "
              "misspell the NPC name or paraphrase a reply; reconcile this with the live NPC and "
              "the choices by comparing their meaning and the subject of the quest. Generic shop or "
              "service options are irrelevant unless the walkthrough calls for them at this step. "
              "Do not repeat purchases or preparation for a completed objective. "
              "If there is no suitable option, return null.\n" + json.dumps(evidence, ensure_ascii=False))
    response = await coordinator.chat_json(account_id, prompt, schema=schema, validate=validate, max_tokens=120)
    return validate(response.data)["reply_id"]


def matching_travel_npc(description: str, actors: list[dict]) -> dict | None:
    """Find a unique live NPC whose name identifies a described travel object."""
    words = {word for word in tokens(description) if len(word) >= 4}
    matches = []
    for actor in actors:
        if actor.get("kind") != "npc" or actor.get("alive") is False or actor.get("cell") is None:
            continue
        name_words = {word for word in tokens(str(actor.get("name") or "")) if len(word) >= 4}
        if len(words & name_words) >= 2:
            matches.append(actor)
    return matches[0] if len(matches) == 1 else None


def guide_combat_start(name: str, sections: list[str]) -> dict | None:
    """Bind the encounter instruction to the named game-data monster."""
    target = r"(?<!\w)" + re.escape(norm(name)) + r"(?!\w)"
    matches = {}
    for section in sections:
        sentences = re.split(r"(?<=[.!?])\s+", section)
        for index, sentence in enumerate(sentences):
            previous = sentences[index - 1] if index else ""
            if not re.search(target, norm(sentence + " " + previous)):
                continue
            text = norm(sentence)
            if (re.search(r"\b(?:parlez|parler|talk|speak)\b", text)
                    and re.search(r"\b(?:combat|fight|affrontement)\b", text)):
                method = "dialogue"
            elif (re.search(target, norm(previous))
                  and re.search(r"\b(?:engagez|entamez|ouvrez) la (?:discussion|conversation)\b", norm(previous))
                  and re.search(r"\bun (?:combat|affrontement) (?:se lance|commence|debute)\b", text)):
                method = "dialogue"
            elif re.match(r"^(?:attaquez|combattre|combattez|battez|affrontez|attack|fight|defeat)\b", text):
                method = "attack"
            else:
                continue
            lead = " ".join(sentences[:index + 1])
            stops = list(re.finditer(r"\[\s*(-?\d+)\s*,\s*(-?\d+)\s*\]", lead))
            coords = [int(value) for value in stops[-1].groups()] if stops else None
            passage = lead[stops[-1].end():] if stops else lead
            location = norm(passage)
            indoor = bool(re.search(r"\b(?:entrez|entrer|enter|inside|sous-sol|basement)\b", location))
            corner = next((corner for pattern, corner in (
                (r"\b(?:en bas a gauche|bottom left|lower left)\b", (-1, -1)),
                (r"\b(?:en bas a droite|bottom right|lower right)\b", (1, -1)),
                (r"\b(?:en haut a gauche|top left|upper left)\b", (-1, 1)),
                (r"\b(?:en haut a droite|top right|upper right)\b", (1, 1)),
            ) if re.search(pattern, location)), None)
            key = (method, tuple(coords or ()), indoor, corner)
            matches[key] = {"method": method, "coords": coords, "indoors": indoor,
                            "entrance_corner": list(corner) if corner else None, "instruction": passage.strip()}
    return next(iter(matches.values())) if len(matches) == 1 else None


def discovery_destination_from_following_steps(quest: dict, sections: list[str], current_map: int,
                                               position, route, *, positions_at=None) -> dict | None:
    """Corroborate a discovery or street-level entrance with the guide and the graph.

    Inside a building, derive the corridor again from the guide's street
    address. The current map must lie on its uninterrupted interior path.
    """
    objectives = quest.get("all_objectives") or quest.get("objectives") or []
    current_ids = {item.get("objective_id") for item in quest.get("objectives") or () if not item.get("reached")}
    for index, objective in enumerate(objectives):
        kind = objective.get("type_id")
        street = objective.get("map_id") or None
        if (objective.get("objective_id") not in current_ids or kind not in {0, 4} or objective.get("reached")
                or objective.get("protocol_observed") is not True
                or (street and (kind != 0 or (position(street) or {}).get("world_map") in (None, -1)))):
            continue
        place = None
        if kind == 0:
            place = re.match(r"^(?:explorer|entrer dans|penetrer dans|visiter)\s+(?:le |la |les |l['’])([\w-]{4,})\b",
                             norm(str(objective.get("description") or "")))
            if place is None:
                continue
        later = objectives[index + 1:]
        target = next((o.get("map_id") for o in later if o.get("map_id")), None)
        if target is None or (position(int(target)) or {}).get("world_map") != -1:
            continue
        labels = [str(label) for o in later if o.get("map_id") == target
                  for label in (o.get("parameter_labels") or {}).values()
                  if isinstance(label, str) and len(norm(label)) >= 4]
        if not labels and place is None:
            continue
        entrance_phrase = None
        if place is not None:
            entrance_phrase = re.compile(r"\b(?:entrez|entrer|penetrez)\s+dans\s+(?:le |la |les |l['’])"
                                         + re.escape(place[1]) + r"\b")
        passages = []
        for i, section in enumerate(sections):
            text = norm(section)
            describes_entrance = (entrance_phrase.search(text) if entrance_phrase
                                  else any(norm(label) in text for label in labels))
            if describes_entrance:
                coords = {(int(x), int(y)) for x, y in re.findall(r"\[\s*(-?\d+)\s*,\s*(-?\d+)\s*\]", section)}
                passages.extend((coord, i, section) for coord in sorted(coords))
        if not passages:
            continue
        indoors = (position(current_map) or {}).get("world_map") == -1
        origins = {street or current_map}
        if indoors and not street:
            if positions_at is None:
                continue
            origins = {map_id for coords, _, _ in passages for map_id, data in positions_at(*coords)
                       if data.get("world_map") not in (None, -1)}
        matches = {}
        for origin in sorted(origins):
            try:
                steps = route(int(origin), int(target)).get("steps") or []
            except ValueError:
                continue
            if not steps or steps[-1].get("to_map_id") != int(target):
                continue
            interior = []
            # Keep only the final contiguous indoor segment. A route out
            # through the street cannot count as a continuation inside.
            for edge in reversed(steps):
                if (position(int(edge["to_map_id"])) or {}).get("world_map") != -1:
                    break
                interior.append(int(edge["to_map_id"]))
                entrance_id = int(edge["from_map_id"])
                entrance = position(entrance_id) or {}
                if entrance.get("world_map") not in (None, -1):
                    break
            else:
                continue
            if not interior or entrance.get("world_map") in (None, -1):
                continue
            if street and entrance_id != street:
                continue
            if kind == 4 and len(interior) != 1 and not indoors:
                continue
            interior.reverse()
            street_coords = (entrance.get("x"), entrance.get("y"))
            match = next(((i, text) for coords, i, text in passages if coords == street_coords), None)
            if match is None or (indoors and current_map not in interior):
                continue
            if indoors:
                next_index = min(interior.index(current_map) + 1, len(interior) - 1)
                destination = interior[next_index]
            else:
                destination = street if street and current_map != street else interior[0]
            matches.setdefault(tuple(interior), {
                "objective_id": objective.get("objective_id"), "coords": list(street_coords),
                "section_index": match[0], "instruction": match[1], "destination_map_id": destination,
                "source": "guide target and world-graph entrance for following quest steps",
            })
        if len(matches) == 1:
            return next(iter(matches.values()))
    return None


def local_guide_dialogues(sections: list[str], coords: tuple[int, int], actors: dict[int, str],
                          *, known_replies=None) -> list[tuple[int, str]]:
    """Read ordered, quoted NPC instructions from the guide's current stop."""
    from ..textnorm import norm

    at_stop = False
    result = []
    for section in sections:
        positions = list(re.finditer(r"\[\s*(-?\d+)\s*,\s*(-?\d+)\s*\]", section))
        if positions:
            last = positions[-1]
            if (int(last[1]), int(last[2])) != coords and at_stop:
                break
            at_stop = (int(last[1]), int(last[2])) == coords
            if len(positions) > 1:
                section = section[positions[-2].end():]
        if not at_stop:
            continue
        start = 0
        for quote in re.finditer(r"«\s*(.*?)\s*»", section):
            context = norm(section[start:quote.start()])
            named = [ident for ident, name in actors.items() if name and norm(name) in context]
            label = quote[1].strip()
            if len(named) > 1 and known_replies and len({norm(actors[ident]) for ident in named}) == 1:
                # Identically named actors can share the scripted reply.
                # Only try copies that actually expose it in game data.
                expected = norm(label).rstrip(".!? ")
                named = [ident for ident in named if any(norm(reply).rstrip(".!? ") == expected
                                                         for reply in known_replies(ident))]
                result.extend((ident, label) for ident in named if label)
            elif len(named) == 1 and label:
                result.append((named[0], label))
            start = quote.end()
    return result


def named_guide_location(name: str, objective_id: int, sections: list[str]) -> dict | None:
    """Resolve a named objective when all matching coordinate passages agree."""
    from ..textnorm import norm

    matches = {}
    for index, section in enumerate(sections):
        text = norm(section)
        name_match = re.search(r"(?<!\w)" + re.escape(norm(name)) + r"(?!\w)", text)
        if not name_match:
            continue
        distances = {}
        for location in re.finditer(r"\[\s*(-?\d+)\s*,\s*(-?\d+)\s*\]", text):
            coords = int(location[1]), int(location[2])
            distance = max(location.start() - name_match.end(), name_match.start() - location.end())
            distances[coords] = min(distance, distances.get(coords, distance))
        ranked = sorted((distance, coords) for coords, distance in distances.items())
        if len(ranked) == 1 or (len(ranked) > 1 and ranked[0][0] <= 110 and ranked[1][0] - ranked[0][0] >= 75):
            matches.setdefault(ranked[0][1], (index, section))
    if len(matches) != 1:
        return None
    (x, y), (index, text) = next(iter(matches.items()))
    return {"objective_id": objective_id, "coords": [x, y], "section_index": index,
            "instruction": text, "source": "installed NPC name and exact walkthrough coordinates"}


def matching_guide_location(objective: dict, sections: list[str], *, after_npc: str | None = None) -> dict | None:
    """Find a unique coordinate in a sentence that names the current objective."""
    marker = objective.get("coords") or {}
    if not objective.get("map_id") and type(marker.get("x")) is int and type(marker.get("y")) is int:
        coords = [marker["x"], marker["y"]]
        stops = [(index, section) for index, section in enumerate(sections)
                 if (match := re.match(r"^\s*\[\s*(-?\d+)\s*,\s*(-?\d+)\s*\]", section))
                 and list(map(int, match.groups())) == coords]
        if len(stops) == 1:
            index, section = stops[0]
            return {"objective_id": objective["objective_id"], "coords": coords, "section_index": index,
                    "instruction": section, "source": "quest coordinate and walkthrough stop", "quest_marker": True}

    def words(value):
        return [word.rstrip("s") if len(word) > 4 else word for word in re.findall(r"\b\w+\b", norm(value))]

    description = str(objective.get("description") or "")
    lead, comma, _ = description.partition(",")
    named_area = re.match(r"^(?:sur|dans|in|on)\s+(?:(?:les?|la|the)\s+|l['’])?(.+)$", norm(lead))
    if comma and named_area and len(words(named_area[1])) >= 2:
        # A location-led objective may name only the area. A guide that
        # explicitly sends the player into that area through a building
        # supplies the entrance as the first executable waypoint.
        area = r"(?<!\w)" + re.escape(named_area[1]) + r"(?!\w)"
        traversals = []
        for index, section in enumerate(sections):
            if not re.search(area, norm(section)):
                continue
            start = re.match(r"^\s*\[\s*(-?\d+)\s*,\s*(-?\d+)\s*\]", section)
            if not start:
                continue
            location = {"objective_id": objective["objective_id"], "coords": list(map(int, start.groups())),
                        "section_index": index, "instruction": section,
                        "source": "objective area and explicit walkthrough entrance"}
            passage = guide_location_traversal(location, sections)
            if passage and passage.get("arrival_coords"):
                traversals.append(location)
        if len(traversals) == 1:
            return traversals[0]

    objective_words = words(description)
    if len(objective_words) < 3:
        return None
    verb, *subject = objective_words
    phrase = " " + " ".join(subject) + " "
    partial = " " + " ".join(subject[:2]) + " "
    sentences = [(index, sentence) for index, section in enumerate(sections)
                 for sentence in re.split(r"(?<=[.!?])\s+", section)]
    anchor = None
    if after_npc:
        npc = " " + norm(after_npc) + " "
        stops = [i for i, (_, sentence) in enumerate(sentences)
                 if npc in " " + norm(sentence) + " "]
        if len(stops) == 1:
            anchor = stops[0]
    matches = {}
    for stop, (index, sentence) in enumerate(sentences):
        instruction = words(sentence)
        if not instruction or (anchor is not None and stop <= anchor):
            continue
        text = " " + " ".join(instruction) + " "
        exact = len(subject) >= 3 and sum(len(word) > 3 for word in subject) >= 2 and phrase in text
        continuation = (anchor is not None and len(verb) >= 5 and len(subject[1]) >= 4
                        and partial in text and any(word.startswith(verb[:4]) for word in instruction[:3]))
        if not (exact or continuation):
            continue
        coords = {(int(x), int(y)) for x, y in re.findall(r"\[\s*(-?\d+)\s*,\s*(-?\d+)\s*\]", sentence)}
        if len(coords) == 1:
            position = next(iter(coords))
            matches.setdefault(position, {"objective_id": objective["objective_id"], "coords": list(position),
                                          "section_index": index, "instruction": sentence,
                                          "source": "current objective matches one walkthrough destination"})
    return next(iter(matches.values())) if len(matches) == 1 else None


def guide_location_traversal(location: dict, sections: list[str]) -> dict | None:
    """Extract an explicit entrance, its preceding reply and first underground stop."""
    index = location.get("section_index")
    if type(index) is not int or not 0 <= index < len(sections):
        return None
    pattern = r"\[\s*(-?\d+)\s*,\s*(-?\d+)\s*\]"
    # Ganymède can split "enter" and "continue inside" into separate
    # rows at the same address. Recover the actual entrance for the
    # continuation instead of treating its coordinates as an outdoor stop.
    continuation = re.search(r"\btoujours dans (?:le |la |les |l['’])([\w-]{4,})\b",
                             norm(sections[index]))
    if continuation:
        entry_text = re.compile(r"\b(?:entrez|entrer|penetrez)\s+dans\s+(?:le |la |les |l['’])"
                                + re.escape(continuation[1]) + r"\b")
        for earlier in range(index - 1, -1, -1):
            coordinates = re.findall(pattern, sections[earlier])
            if not coordinates or [int(axis) for axis in coordinates[0]] != list(location["coords"]):
                break
            if entry_text.search(norm(sections[earlier])):
                index = earlier
                break
    passage = " ".join(sections[index:index + 3])
    start = next((match for match in re.finditer(pattern, passage)
                  if [int(v) for v in match.groups()] == list(location["coords"])), None)
    if start is None:
        return None
    following = passage[start.end():]
    stop = re.search(pattern, following)
    before_stop = following[:stop.start()] if stop else following
    entrance = re.search(r"\b(?:entrez|entrer|enter|go inside)\b", before_stop, flags=re.IGNORECASE)
    if entrance is None:
        return None
    lead = before_stop[:entrance.start()]
    replies = re.findall(r"«\s*(.*?)\s*»", lead)
    prior = re.split(r"(?<=[.!?])\s+", sections[index - 1].strip())[-1] if index else ""
    end = following[stop.end():] if stop else ""
    next_stop = re.search(pattern, end)
    if next_stop:
        end = end[:next_stop.start()]
    arrival_evidence = end
    if stop and not next_stop:
        continuation = re.split(pattern, " ".join(sections[index + 3:]), maxsplit=1)[0]
        arrival_evidence = f"{end} {continuation}"
    # The next coordinate belongs to this route only if the guide actually
    # describes traversal inside, rather than simply listing another stop.
    underground = re.search(r"\b(?:descend\w*|sous-sol|souterrain\w*|egout\w*|underground|basement|sewers?)\b",
                            norm(before_stop))
    surface_exit = bool(underground and re.search(r"\b(?:ressortir|sortir a l'exterieur|emerge|come back out)\b",
                                                 norm(before_stop)))
    onward = re.search(r"\bune fois dehors,?\s+allez en\s+" + pattern, norm(following)) if surface_exit else None
    return {"reply": replies[0] if len(replies) == 1 else None,
            "entry_npc_context": f"{prior} {lead}", "arrival_npc_context": end,
            "arrival_evidence": arrival_evidence,
            "arrival_coords": [int(v) for v in stop.groups()] if stop and underground else None,
            **({"surface_exit": True} if surface_exit else {}),
            **({"outdoor_stop_coords": list(map(int, onward.groups()))} if onward else {})}


def guide_graph_traversal(positions: list, arrival_positions: list, outgoing, route, position,
                          *, surface_exit: bool = False) -> list[int]:
    """Resolve coordinates using a unique street-to-interior edge and indoor path."""
    here = {mid: data for mid, data in positions}
    pairs = set()
    for street, street_pos in positions:
        edges = outgoing(street)
        if not any(edge.direction in (0, 2, 4, 6) and edge.skill_id <= 0 for edge in edges):
            continue
        for edge in edges:
            interior = here.get(edge.to_map_id)
            if (interior and edge.id > 0 and edge.skill_id > 0
                    and interior.get("world_map") != street_pos.get("world_map")):
                pairs.add((street, edge.to_map_id))
    if len(pairs) != 1:
        return []
    street, entry = next(iter(pairs))
    world = here[entry].get("world_map")
    if not arrival_positions:
        return [street, entry]
    paths = []
    for target, target_pos in arrival_positions:
        outdoor = any(edge.type in {1, 2} and edge.direction in {0, 2, 4, 6}
                      and edge.skill_id <= 0 for edge in outgoing(target)) if surface_exit else False
        if target == street or (not outdoor if surface_exit else target_pos.get("world_map") != world):
            continue
        try:
            steps = route(entry, target).get("steps") or []
        except ValueError:
            continue
        legs = [step["to_map_id"] for step in steps]
        if surface_exit:
            # Some underground rooms share the exterior world ID. The
            # individual edges, not that ID, prove this stays in the tunnel.
            if legs and all(not step.get("criterion") and (
                    step.get("type") == 8 or step.get("skill_id", 0) > 0) for step in steps):
                paths.append([street, entry, *legs])
        elif all((position(mid) or {}).get("world_map") == world for mid in legs):
            paths.append([street, entry, *legs])
    return paths[0] if len(paths) == 1 else [street, entry]


def walk_guide_indoor(current: int, directions: str, outgoing, position, previous: int | None = None) -> int | None:
    """Resolve an explicit sequence of indoor directions against the map graph."""
    from ..game.grid import Grid

    directions = norm(directions)
    movements = re.findall(r"\b(\d+) maps? (en arriere|en haut|en bas|a droite|a gauche)(?!\s+a\s+(?:droite|gauche))\b",
                           directions)
    if not movements or len(movements) != len(re.findall(r"\b\d+ maps?\b", directions)):
        return None
    grid = Grid()
    for count, heading in movements:
        for _ in range(int(count)):
            candidates = set()
            for edge in outgoing(current):
                if edge.criterion or edge.cell_id is None or not 0 <= edge.cell_id < grid.cols * grid.rows:
                    continue
                if (position(edge.to_map_id) or {}).get("world_map") != -1:
                    continue
                row, col = grid.rc(edge.cell_id)
                matches = {"en arriere": edge.to_map_id == previous,
                           "en haut": row < grid.rows // 3,
                           "en bas": row >= 2 * grid.rows // 3,
                           "a gauche": col < grid.cols // 3,
                           "a droite": col >= 2 * grid.cols // 3}
                if matches[heading]:
                    candidates.add(edge.to_map_id)
            if len(candidates) != 1:
                return None
            previous, current = current, candidates.pop()
    return current


def confirmed_dialogue_route(origin: int, passage: str, attempts: list[dict], entry: int,
                             npc_name, outgoing, route, position) -> int | None:
    """Follow explicit indoor directions anchored to a confirmed guide reply."""
    before, marker, directions = norm(passage).partition("toujours dans ")
    if not marker:
        return None
    labels = {reply.strip(".!? ") for reply in re.findall(r"«\s*(.*?)\s*»", before)}
    anchors = {attempt["map_id"] for attempt in attempts if attempt.get("map_id") and attempt.get("npc_id")
               and (name := norm(npc_name(attempt["npc_id"]) or "")) and name in before
               and any(turn.get("confirmed") and norm(turn.get("text", "")).strip(".!? ") in labels
                       for turn in attempt.get("turns") or ())}
    if len(anchors) != 1:
        return None
    anchor = anchors.pop()
    try:
        approach = route(entry, anchor)["steps"] if entry != anchor else []
    except ValueError:
        return None
    rooms = [entry, *(step["to_map_id"] for step in approach)]
    if rooms[-1] != anchor or any((position(room) or {}).get("world_map") != -1 for room in rooms):
        return None
    current = walk_guide_indoor(anchor, directions, outgoing, position, rooms[-2] if len(rooms) > 1 else None)
    if current is None:
        return None
    try:
        onward = route(origin, current)["steps"] if origin != current else []
    except ValueError:
        return None
    if (position(origin) or {}).get("world_map") == -1:
        if any((position(step["to_map_id"]) or {}).get("world_map") != -1 for step in onward):
            return None
    elif entry not in {step["to_map_id"] for step in onward}:
        return None
    return current


def corroborated_traversal_destination(quest: dict, objective: dict, arrival_context: str,
                                       outgoing, npc_locations) -> int | None:
    """Resolve an unmarked stop from consecutive objectives and the guide's arrival passage."""
    if objective.get("map_id"):
        return None
    objectives = quest.get("all_objectives") or quest.get("objectives") or ()
    index = next((i for i, item in enumerate(objectives)
                  if item.get("objective_id") == objective["objective_id"]), None)
    if index is None:
        return None
    following = objectives[index + 1:index + 3]
    if len(following) != 2:
        return None
    first, second = following
    destination = first.get("map_id")
    if not destination or second.get("map_id") != destination:
        return None
    passage = norm(arrival_context)
    for item in following:
        if item.get("type_id") != 1:
            continue
        name = norm(str((item.get("parameter_labels") or {}).get("parameter0") or ""))
        if name and re.search(r"(?<!\w)" + re.escape(name) + r"(?!\w)", passage):
            npc_id = (item.get("parameters") or {}).get("parameter0")
            if type(npc_id) is int:
                # The objective marker can point at the corridor outside the
                # actual room. Require a recorded sighting of the named NPC
                # on the marker map or one directly connected to it.
                nearby = {destination, *(edge.to_map_id for edge in outgoing(destination))}
                observed = {row["map_id"] for row in npc_locations(npc_id)} & nearby
                if len(observed) == 1:
                    return next(iter(observed))
            return int(destination)
    return None


def guide_entry_prerequisite_reached(quest: dict, objective_id: int, entry_map: int, npc_context: str) -> bool:
    """Skip a guide's entry conversation when the immediately preceding NPC objective is reached."""
    objectives = quest.get("all_objectives") or quest.get("objectives") or ()
    prior = None
    for objective in objectives:
        if objective.get("objective_id") == objective_id:
            break
        if objective.get("protocol_observed") is True:
            prior = objective
    else:
        return False
    if not prior or prior.get("reached") is not True or prior.get("type_id") != 1 or prior.get("map_id") != entry_map:
        return False
    name = norm(str((prior.get("parameter_labels") or {}).get("parameter0") or ""))
    return bool(name and re.search(r"(?<!\w)" + re.escape(name) + r"(?!\w)", norm(npc_context)))


async def guide_requires_post_combat_talk(coordinator: Any, account_id: int, name: str,
                                         objective: str, sections: list[str]) -> bool:
    """Ask whether the guide requires talking to the defeated opponent before leaving."""
    pattern = r"(?<!\w)" + re.escape(norm(name)) + r"(?!\w)"
    indices = [i for i, section in enumerate(sections) if re.search(pattern, norm(section))]
    if not indices:
        return False
    context = {i: sections[i] for index in indices
               for i in range(max(0, index - 1), min(len(sections), index + 2))}

    def validate(data):
        if not isinstance(data, dict) or "section_index" not in data:
            raise ValueError("expected a walkthrough section index or null")
        index = data["section_index"]
        if index is not None and (type(index) is not int or index not in indices):
            raise ValueError("cite a section explicitly naming the defeated opponent")
        return data

    schema = {"type": "object", "properties": {"section_index": {"enum": [None, *indices]}},
              "required": ["section_index"], "additionalProperties": False}
    prompt = ("The game confirms this opponent was defeated. Does the walkthrough explicitly require "
              "speaking to this same opponent again after the victory, before leaving to finish the current objective? "
              "Return the index containing that instruction, or null if absent. Ignore pre-fight dialogue.\n"
              + json.dumps({"opponent": name, "objective": objective, "walkthrough": context}, ensure_ascii=False))
    answer = await coordinator.chat_json(account_id, prompt, schema=schema, validate=validate, max_tokens=120)
    return validate(answer.data)["section_index"] is not None


def explicit_objective_dialogue(description: str, sections: list[str], actors: dict[int, str]) -> tuple[int, str] | None:
    """Bind a named talk or delivery objective to a unique quoted guide reply."""
    objective = norm(description)
    if not re.match(r"^(?:donner|remettre|rapporter|montrer|parler|interroger|talk|give|bring|show)\b", objective):
        return None
    names = [(ident, r"(?<!\w)" + re.escape(norm(name)) + r"(?!\w)")
             for ident, name in actors.items() if name and norm(name)]
    targets = [(ident, pattern) for ident, pattern in names if re.search(pattern, objective)]
    if len(targets) != 1:
        return None
    ident, pattern = targets[0]
    verb = objective.split(maxsplit=1)[0]
    replies = {}
    for section in sections:
        for sentence in re.split(r"(?<=[.!?])\s+", section):
            if not re.search(pattern, norm(sentence)):
                continue
            for match in re.finditer(r"«\s*(.*?)\s*»", sentence):
                reply = match[1].strip()
                if norm(reply).startswith(verb + " "):
                    replies[norm(reply).rstrip(".!? ")] = reply
    if len(replies) == 1:
        return ident, next(iter(replies.values()))
    return None


async def guide_objective_npc(coordinator: Any, account_id: int, description: str,
                              sections: list[str], actors: dict[int, str]) -> int | None:
    """Resolve a live NPC named by a generic objective and its walkthrough."""
    evidence = {}
    for ident, name in actors.items():
        pattern = r"(?<!\w)" + re.escape(norm(name)) + r"(?!\w)"
        if re.search(pattern, norm(description)):
            excerpts = [section for section in sections if re.search(pattern, norm(section))]
            if excerpts:
                evidence[ident] = {"name": name, "walkthrough": excerpts}
    if not evidence:
        return None

    def validate(data):
        if not isinstance(data, dict) or "entity_id" not in data:
            raise ValueError("expected an NPC ID or null")
        ident = data["entity_id"]
        if ident is not None and (type(ident) is not int or ident not in evidence):
            raise ValueError("use a listed live NPC ID")
        return data

    schema = {"type": "object", "properties": {"entity_id": {"enum": [None, *evidence]}},
              "required": ["entity_id"], "additionalProperties": False}
    prompt = ("Select a live NPC only if the walkthrough instructs the player to speak to them or deliver "
              "someone or something to them for this objective. Return null if the objective requires an object, "
              "a different person, or an unfinished prerequisite.\n"
              + json.dumps({"objective": description, "live_npcs": evidence}, ensure_ascii=False))
    answer = await coordinator.chat_json(account_id, prompt, schema=schema, validate=validate, max_tokens=120)
    return validate(answer.data)["entity_id"]


def interpretation_key(quest_id: int, objectives: list[dict], sections: list[str]) -> str:
    facts = [{"objective_id": o.get("objective_id"), "description": o.get("description"),
              "map_id": o.get("map_id"),
              "protocol_observed": o.get("protocol_observed")} for o in objectives]
    raw = json.dumps([quest_id, facts, sections], sort_keys=True, ensure_ascii=False).encode()
    return hashlib.sha256(raw).hexdigest()


async def interpret_npc_search(coordinator: Any, account_id: int, objective: dict, sections: list[str],
                               npc_name) -> dict | None:
    """Identify a guide passage listing alternate locations for one named NPC."""
    candidates = {}
    for index, text in enumerate(sections):
        coords = list(dict.fromkeys((int(x), int(y)) for x, y in re.findall(r"\[\s*(-?\d+)\s*,\s*(-?\d+)\s*\]", text)))
        if len(coords) >= 2 and (name := npc_name(text)):
            candidates[index] = {"name": name, "coords": coords, "instruction": text}
    if not candidates:
        return None
    schema = {"type": "object", "properties": {"section_index": {"enum": [None, *candidates]}},
              "required": ["section_index"], "additionalProperties": False}

    def validate(data):
        index = data.get("section_index")
        if "section_index" not in data or (index is not None and (type(index) is not int or index not in candidates)):
            raise ValueError("cite one of the proposed passages or null")
        return data

    prompt = ("Does the current unfinished objective require searching for a named NPC who can appear at any "
              "of several alternate locations? Select only a passage which says these locations are alternatives "
              "for that same named NPC and which advances this objective. Return null for sequential stops, "
              "completed instructions, or unrelated objectives.\n"
              + json.dumps({"objective": objective.get("description"), "passages": candidates}, ensure_ascii=False))
    answer = await coordinator.chat_json(account_id, prompt, schema=schema, validate=validate, max_tokens=80)
    return candidates.get(validate(answer.data)["section_index"])


async def guide_pickup_reply(coordinator: Any, account_id: int, objective: str, name: str,
                             replies: dict[int, str], sections: list[str]) -> int | None:
    """Find a guide-confirmed dialogue prerequisite with the named NPC."""
    passages = [section for section in sections if norm(name) in norm(section)]
    if not passages or not replies:
        return None
    schema = {"type": "object", "properties": {"reply_id": {"enum": [None, *replies]}},
              "required": ["reply_id"], "additionalProperties": False}

    def validate(data):
        reply = data.get("reply_id")
        if "reply_id" not in data or (reply is not None and (type(reply) is not int or reply not in replies)):
            raise ValueError("use a catalogued reply or null")
        return data

    prompt = ("Does this objective require talking to the named person at their previous quest location before "
              "travelling to the stated destination? Select the reply which recruits, takes custody of, or "
              "otherwise starts escorting that person, if the walkthrough supports it. Use null if no pickup "
              "is needed or the options do not contain a matching reply. Exclude earlier unrelated dialogue "
              "and dialogue meant for after delivery.\n"
              + json.dumps({"objective": objective, "person": name, "guide": passages, "replies": replies},
                           ensure_ascii=False))
    answer = await coordinator.chat_json(account_id, prompt, schema=schema, validate=validate, max_tokens=80)
    return validate(answer.data)["reply_id"]


def validate_interpretation(data: Any, objectives: list[dict], sections: list[str]) -> list[dict]:
    """Validate handles and source coordinates; semantic links remain model inferences."""
    if not isinstance(data, dict) or not isinstance(data.get("locations"), list):
        raise ValueError("guide interpretation must contain a locations array")
    eligible = {o.get("objective_id") for o in objectives if o.get("protocol_observed") is True
                and not o.get("reached") and not o.get("map_id")}
    output = []
    seen = set()
    for item in data["locations"]:
        if not isinstance(item, dict):
            raise ValueError("guide location must be an object")
        oid, index = item.get("objective_id"), item.get("section_index")
        if (isinstance(oid, bool) or oid not in eligible or oid in seen or isinstance(index, bool)
                or not isinstance(index, int) or not 0 <= index < len(sections)):
            raise ValueError("guide location references an invalid objective or section")
        if norm(sections[index]).startswith("position de lancement"):
            raise ValueError("an unfinished objective needs an action waypoint, not the guide's launch location")
        cited = list(dict.fromkeys((int(x), int(y)) for x, y in re.findall(
            r"\[\s*(-?\d+)\s*,\s*(-?\d+)\s*\]", sections[index])))
        chosen = item.get("coords")
        if chosen is None and (len(cited) == 1 or (cited and re.match(r"^\s*\[\s*-?\d+\s*,\s*-?\d+\s*\]", sections[index]))):
            chosen = list(cited[0])
        if (not isinstance(chosen, list) or len(chosen) != 2 or any(type(axis) is not int for axis in chosen)
                or tuple(chosen) not in cited):
            raise ValueError("choose a coordinate cited in the guide section")
        output.append({"objective_id": oid, "coords": chosen, "section_index": index,
                       "instruction": sections[index], "source": "model interpretation of guide"})
        seen.add(oid)
    return output


async def interpret_guide(coordinator: Any, account_id: int, quest: dict, sections: list[str]) -> list[dict]:
    objectives = quest.get("objectives") or []
    candidates = [{"objective_id": o.get("objective_id"), "description": o.get("description")}
                  for o in objectives if o.get("protocol_observed") is True
                  and not o.get("reached") and not o.get("map_id")]
    if not candidates or not sections:
        return []
    # Keep the original indices, so the response can be checked against the
    # actual page rather than trusting a fabricated quotation or map ID.
    excerpts = [{"index": i, "text": text, "coordinates": list(dict.fromkeys(
        (int(x), int(y)) for x, y in re.findall(r"\[\s*(-?\d+)\s*,\s*(-?\d+)\s*\]", text)))}
        for i, text in enumerate(sections)]
    excerpts = [entry for entry in excerpts if entry["coordinates"]]
    if not excerpts:
        return []
    prompt = ("Match unfinished game objectives to the actual relevant walkthrough sections. "
              "An objective may have multiple possible locations: choose one described by the guide. "
              "Return objective_id, section_index and coords from that same section. If a section starts with a coordinate "
              "and then lists onward travel, use the starting coordinate for its current action. Choose a later point only "
              "if the objective itself requires that destination. "
              "Omit any objective you cannot match. Use only the listed objective IDs and section indices. "
              "Each objective may appear at most once. Do not invent information. "
              f"Quest: {quest.get('quest')}\nObjectives: {json.dumps(candidates, ensure_ascii=False)}\n"
              f"Walkthrough sections: {json.dumps(excerpts, ensure_ascii=False)}")
    schema = {"type": "object", "properties": {"locations": {"type": "array", "items": {
        "type": "object", "properties": {"objective_id": {"type": "integer", "enum": [o["objective_id"] for o in candidates]},
        "section_index": {"type": "integer", "enum": [s["index"] for s in excerpts]},
        "coords": {"type": "array", "items": {"type": "integer"}, "minItems": 2, "maxItems": 2}},
        "required": ["objective_id", "section_index", "coords"],
        "additionalProperties": False}}}, "required": ["locations"], "additionalProperties": False}
    def validate(data):
        if not isinstance(data, dict) or not isinstance(data.get("locations"), list):
            raise ValueError("guide interpretation must contain a locations array")
        accepted = []
        seen = set()
        for item in data["locations"]:
            try:
                checked = validate_interpretation({"locations": [item]}, objectives, sections)
            except (TypeError, ValueError):
                continue
            if checked and checked[0]["objective_id"] not in seen:
                accepted.append(item)
                seen.add(checked[0]["objective_id"])
        return {"locations": accepted}
    response = await coordinator.chat_json(account_id, prompt, schema=schema,
        validate=validate, max_tokens=600)
    return validate_interpretation(response.data, objectives, sections)
