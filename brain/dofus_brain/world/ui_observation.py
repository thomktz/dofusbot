"""Client UI observations: model interpretations anchored to one captured frame."""
from __future__ import annotations

import hashlib
import json
import re
from difflib import SequenceMatcher
from typing import Any

from ..textnorm import norm


def snapshot_id(profile: str | None, map_id: int | None, lines: list[dict]) -> str:
    payload = json.dumps([profile, map_id, lines], sort_keys=True, ensure_ascii=False).encode()
    return hashlib.sha256(payload).hexdigest()


def main_menu_visible(lines: list[dict]) -> bool:
    labels = [norm(str(line.get("text") or "")) for line in lines]
    if not {"menu principal", "main menu"}.intersection(labels):
        return False
    return (sum(label in {"revenir au jeu", "return to game"} for label in labels) == 1
            or {"changer de personnage", "changer de serveur", "options"} <= set(labels)
            or {"change character", "change server", "settings"} <= set(labels))


def settings_panel_visible(lines: list[dict]) -> bool:
    labels = [(norm(str(line.get("text") or "")), line["box"]) for line in lines
              if len(line.get("box") or ()) == 4]
    for label, title in labels:
        if label not in {"options", "settings"}:
            continue
        height = max(1, title[3] - title[1])
        tabs = {text for text, box in labels if 0 < box[1] - title[3] < 4 * height
                and abs(box[0] - title[0]) < 8 * height}
        if {"general", "raccourcis"} <= tabs or {"general", "shortcuts"} <= tabs:
            return True
    return False


def escape_dismissible_overlay(lines: list[dict]) -> str | None:
    if main_menu_visible(lines):
        return "main menu"
    if settings_panel_visible(lines):
        return "Options window"
    if professions_panel(lines):
        return "Professions window"
    if player_context_menu(lines):
        return "player menu"
    return None


def release_notice_button_region(lines: list[dict], width: float, height: float) -> tuple[float, ...] | None:
    """Localize the controls of a centered, informational patch announcement."""
    titles = [line["box"] for line in lines if len(line.get("box") or ()) == 4 and re.fullmatch(
        r"(?:la mise a jour \d+(?:\.\d+)+ est en ligne|update \d+(?:\.\d+)+ is (?:now )?live)\s*!?",
        norm(str(line.get("text") or "")))]
    if len(titles) != 1:
        return None
    title = titles[0]
    center = (title[0] + title[2]) / 2
    line_height = max(1, title[3] - title[1])
    if abs(center - width / 2) > width * .08 or not .25 * height < title[1] < .65 * height:
        return None
    body = [line["box"] for line in lines if len(line.get("box") or ()) == 4
            and len(str(line.get("text") or "")) > 8 and (box := line["box"])
            and title[3] < box[1] < title[3] + 8 * line_height and box[0] <= center <= box[2]]
    if len(body) < 2:
        return None
    bottom = max(box[3] for box in body)
    return (center - width * .12, bottom, center + width * .12,
            min(height, bottom + 4 * line_height))


def information_dialog_dismiss_button(lines: list[dict], width: float, height: float) -> tuple[float, float] | None:
    """Find a centered Information dialog with one acknowledgment and no choices."""
    labels = [(norm(str(line.get("text") or "")), line["box"]) for line in lines
              if len(line.get("box") or ()) == 4]
    titles = [box for label, box in labels if label in {"information", "informations"}]
    if not titles and (idle := roleplay_inactivity_region(lines, width, height)) is not None:
        buttons = [box for label, box in labels if label.translate(str.maketrans("ок", "ok")) == "ok"
                   and idle[0] <= (box[0] + box[2]) / 2 <= idle[2] and idle[1] <= box[1] < idle[3]]
        if len(buttons) == 1:
            x1, y1, x2, y2 = buttons[0]
            return (x1 + x2) / 2, (y1 + y2) / 2
    if len(titles) != 1:
        return None
    title = titles[0]
    center = (title[0] + title[2]) / 2
    if abs(center - width / 2) > .10 * width or not .20 * height < title[1] < .65 * height:
        return None
    panel_lines = [(label, box) for label, box in labels if box[1] > title[3]
                   and box[3] < .85 * height and abs((box[0] + box[2]) / 2 - center) < .24 * width]
    dismiss_labels = {"ok", "fermer", "close", "d'accord"}
    if any(label in {"annuler", "cancel", "oui", "yes", "non", "no", "accepter", "accept", "refuser", "decline",
                     "confirmer", "confirm", "valider"} for label, _ in panel_lines):
        return None
    buttons = [box for label, box in panel_lines if label in dismiss_labels
               and abs((box[0] + box[2]) / 2 - center) < .10 * width
               and any(len(body) > 8 and body_box[3] < box[1] for body, body_box in panel_lines)]
    if len(buttons) == 1:
        x1, y1, x2, y2 = buttons[0]
        return (x1 + x2) / 2, (y1 + y2) / 2
    return None


def roleplay_inactivity_region(lines: list[dict], width: float, height: float) -> tuple[float, float, float, float] | None:
    """Localize the button below the confirmed idle-client closure warning."""
    labels = [(norm(str(line.get("text") or "")), line["box"]) for line in lines if len(line.get("box") or ()) == 4]
    matches = [box for label, box in labels if label in {"inactivite", "inactivity"} and
               abs((box[0] + box[2]) / 2 - width / 2) < .10 * width and .25 * height < box[1] < .65 * height]
    if len(matches) != 1:
        return None
    title = matches[0]
    center, line_height = (title[0] + title[2]) / 2, max(1, title[3] - title[1])
    body = [(label, box) for label, box in labels if title[3] < box[1] < title[3] + 8 * line_height
            and box[0] < center < box[2]]
    text = " ".join(label for label, _ in body)
    if (("reste inactif" in text and "jeu va se fermer" in text)
            or ("inactive" in text and "automatically close" in text)):
        bottom = max(box[3] for label, box in body if len(label) > 12)
        return center - width * .09, bottom, center + width * .09, min(height, bottom + 5 * line_height)
    return None


def forgemage_workshop_visible(lines: list[dict]) -> bool:
    """Recognize the personal rune workshop when it has no craft packet."""
    labels = [norm(str(line.get("text") or "")).strip() for line in lines]
    return ({"inventaire", "fusionner", "fusionner tout"}.issubset(labels)
            and any(label.startswith(("reliquat", "deposez un objet a forgemager")) for label in labels))


def scene_view_exit(lines: list[dict]) -> tuple[float, float] | None:
    """Localize the explicit exit control in the viewport's top toolbar."""
    buttons = [line["box"] for line in lines if len(line.get("box") or ()) == 4
               and line["box"][0] < 100 and line["box"][1] < 34
               and re.fullmatch(r"(?:[a-z] )?(?:s'eloigner du telescope|step away from the telescope)",
                                norm(str(line.get("text") or "")).replace("’", "'"))]
    if len(buttons) == 1:
        x1, y1, x2, y2 = buttons[0]
        return (x1 + x2) / 2, (y1 + y2) / 2
    return None


def fight_inactivity_title(lines: list[dict]) -> list[float] | None:
    """Identify the turn-skipping warning independently of its small button."""
    labels = [(norm(str(line.get("text") or "")), line["box"]) for line in lines
              if len(line.get("box") or ()) == 4]
    titles = [box for label, box in labels if label in {"inactivite", "inactivity"}]
    if len(titles) != 1:
        return None
    title = titles[0]
    x = (title[0] + title[2]) / 2
    height = max(1, title[3] - title[1])
    proof = " ".join(label for label, box in labels if title[3] < box[1] < title[3] + 8 * height
                     and box[0] < x < box[2])
    if not any(marker in proof for marker in ("automatiquement passer vos tours", "automatically skip your turns",
                                               "automatically pass your turns")):
        return None
    return title


def fight_inactivity_confirmation(lines: list[dict], title: list[float] | None = None) -> tuple[float, float] | None:
    """Find the acknowledgement of a confirmed inactivity prompt."""
    title = title or fight_inactivity_title(lines)
    if title is None:
        return None
    x = (title[0] + title[2]) / 2
    height = max(1, title[3] - title[1])
    buttons = [line["box"] for line in lines if len(line.get("box") or ()) == 4
               and re.fullmatch(r"(?:\W|v )*ok", norm(str(line.get("text") or "")).translate(str.maketrans("ок", "ok")))
               and (box := line["box"])
               and title[3] < box[1] < title[3] + 12 * height
               and abs((box[0] + box[2]) / 2 - x) < 3 * height]
    if len(buttons) == 1:
        x1, y1, x2, y2 = buttons[0]
        return (x1 + x2) / 2, (y1 + y2) / 2
    return None


def inventory_panel_visible(lines: list[dict]) -> bool:
    labels = [(norm(str(line.get("text") or "")), line["box"]) for line in lines
              if len(line.get("box") or ()) == 4]
    headers = [box for label, box in labels if label in {"inventaire", "inventory"}]
    controls = [box for label, box in labels if any(word in label for word in
                ("recherche", "aucun tri", "toutes catego", "search", "no sort", "all categor"))]
    return any(sum(title[3] < box[1] < title[3] + 8 * (title[3] - title[1]) and box[0] > title[0]
                   for box in controls) >= 2 for title in headers)


def action_rejected_notice(lines: list[dict], width: float) -> bool:
    """Recognize the game's nonmodal rejection notice on the left HUD."""
    for line in lines:
        box = line.get("box") or ()
        label = norm(str(line.get("text") or ""))
        if (len(box) == 4 and box[2] <= width * .25
                and label.removesuffix("x").strip() in {"action impossible", "action not possible"}):
            return True
    return False


def clear_roleplay_hud(lines: list[dict], width: float, height: float, coords: tuple[int, int]) -> bool:
    """Confirm the expected map HUD and leave unfamiliar centered panels for recovery."""
    location = False
    for line in lines:
        box = line.get("box") or ()
        if len(box) != 4:
            continue
        text = norm(str(line.get("text") or ""))
        match = re.match(r"^\s*\[?(-?\d+)\s*[,;]\s*(-?\d+)\]?(?:\s|$)", text)
        if match and box[0] < .15 * width and box[1] < .17 * height:
            location |= tuple(map(int, match.groups())) == coords
        if box[0] < .75 * width and box[2] > .25 * width and .22 * height < box[1] < .76 * height:
            return False
    return location


def player_context_menu(lines: list[dict]) -> bool:
    """Recognize the player action menu from its aligned command labels."""
    labels = [(norm(str(line.get("text") or "")), line["box"]) for line in lines
              if len(line.get("box") or ()) == 4]
    for markers in (("defier", "inviter dans mon groupe", "bloquer ce joueur"),
                    ("baffer", "orienter mon personnage", "zoom")):
        rows = [[box for text, box in labels if marker in text or (
            marker == "orienter mon personnage"
            and SequenceMatcher(None, marker, text).ratio() >= 0.94
        )] for marker in markers]
        if all(len(row) == 1 for row in rows):
            first, second, third = (row[0] for row in rows)
            if (first[1] < second[1] < third[1]
                    and max(first[0], second[0], third[0]) - min(first[0], second[0], third[0]) <= 24):
                return True
    return False


def professions_panel(lines: list[dict]) -> bool:
    """Recognize the read-only profession window, including on the first frame."""
    labels = [(norm(str(line.get("text") or "")).split(), line["box"]) for line in lines
              if len(line.get("box") or ()) == 4]
    titles = [box for words, box in labels if {"metiers", "professions"}.intersection(words) and len(words) <= 3]
    columns = [box for words, box in labels if words in (["metier"], ["profession"])]
    levels = [box for words, box in labels if words in (["niveau"], ["level"])]
    tabs = [box for words, box in labels if words and words[0] in {"recettes", "recipes"}]
    for title in titles:
        height = max(1, title[3] - title[1])
        for column in columns:
            if not (title[0] - column[0] > height and 1.2 * height <= column[1] - title[1] <= 5 * height):
                continue
            if (any(column[2] < level[0] < title[2] and abs(level[1] - column[1]) <= height for level in levels)
                    and any(tab[0] > title[0] and abs(tab[1] - column[1]) <= height for tab in tabs)):
                return True
    return False


def initial_document_evidence(lines: list[dict], width: float) -> bool:
    """Find a group of wide text lines, without cropping or naming a UI.

    Persistent chat and quest trackers typically contain narrow lines. A
    foreground document can be present before a temporal baseline exists.
    This is evidence to inspect, not evidence of quest completion.
    """
    if width <= 0:
        return False
    wide = [line for line in lines if len(str(line.get("text") or "")) >= 35
            and len(line.get("box") or ()) == 4
            and line["box"][2] - line["box"][0] >= width * .27]
    for line in wide:
        x1, y1, x2, _ = line["box"]
        neighbours = [item for item in wide if abs(item["box"][0] - x1) <= width * .08
                      and abs(item["box"][1] - y1) <= 200
                      and min(x2, item["box"][2]) > max(x1, item["box"][0])]
        if len(neighbours) >= 3:
            return True
    return False


def without_quest_tracker(lines: list[dict], quests: dict, width: float) -> list[dict]:
    """Keep live quest labels in the anchored HUD out of modal choice detection."""
    header = next((line["box"] for line in lines if line["box"][0] < width * .30
                   and any(label in norm(line["text"]) for label in ("quetes suivies", "tracked quests"))), None)
    labels = set()
    for quest in quests.get("active") or ():
        labels.add(norm(str(quest.get("name") or "")))
        labels.update(norm(str(item.get("description") or "")) for item in quest.get("objectives") or ())
    labels.discard("")
    height = max(1, header[3] - header[1]) if header is not None else 0

    def tracker_line(line: dict) -> bool:
        x1, y1, x2, _ = line["box"]
        if x1 > width * .20 or x2 > width * .34:
            return False
        if header is not None and (y1 < header[1] or abs(x1 - header[0]) > height * 4):
            return False
        text = norm(line["text"])
        words = text.split()
        if len(words) >= 3 and len(words[0]) == 1:
            text = " ".join(words[1:])  # OCR sometimes reads a tracker icon as Q or O.
        if "quetes suivies" in text or "tracked quests" in text or text in labels:
            return True
        # A long objective may wrap at the edge of the tracker.
        return len(text.split()) >= 3 and any(
            f" {text} " in f" {label} " or SequenceMatcher(None, text, label).ratio() >= .90 for label in labels)

    tracked = {index for index, line in enumerate(lines) if tracker_line(line)}
    if header is None and len(tracked) < 2:
        return lines
    return [line for index, line in enumerate(lines) if index not in tracked]


def screen_change(before: list[dict], after: list[dict], visual_delta: float | None) -> str:
    """Use cheap OCR/pixel differences to decide whether interpretation is needed."""
    # Even a single short button or a disappearing panel can change which
    # input is safe. Similar OCR readings at the same position are filtered
    # by new_text_indices so minor recognition jitter does not trigger work.
    if visual_delta is not None and visual_delta >= .20:
        return "visual_changed"
    if new_text_indices(before, after) or new_text_indices(after, before):
        return "text_changed"
    return "unchanged"


def recovery_returned_to_world(before, after, baseline) -> bool:
    """Require a real screen change toward the previously observed world."""
    if baseline is None:
        return False
    import numpy as np
    before = np.asarray(before, dtype=np.int16)
    after = np.asarray(after, dtype=np.int16)
    baseline = np.asarray(baseline, dtype=np.int16)
    if before.shape != after.shape or before.shape != baseline.shape:
        return False
    change = float(np.abs(after - before).mean()) / 255
    old_distance = float(np.abs(before - baseline).mean()) / 255
    new_distance = float(np.abs(after - baseline).mean()) / 255
    return change >= .03 and new_distance < .10 and old_distance - new_distance >= .03


def same_action_on_unchanged_screen(previous: dict, action: str, lines: list[dict]) -> bool:
    """Don't repeatedly send a UI action before observing a screen transition."""
    attempt = previous.get("last_ui_action") or {}
    return (attempt.get("action") == action and bool(attempt.get("lines"))
            and screen_change(attempt["lines"], lines, None) == "unchanged")


def resolve_information_action(decision: dict, observation: dict, *, same_context: bool, change: str,
                               initial_document: bool = False) -> dict:
    """Finish a newly opened read-only document after it has been interpreted."""
    if (decision.get("action") == "observe" and (initial_document or (same_context
            and change in {"text_changed", "visual_changed"}))
            and observation.get("kind") == "information" and not observation.get("choice_indices")):
        return {"action": "close", "line_index": -1,
                "reason": "newly observed read-only document has no choices"}
    return decision


def normalize_observation(value: dict, *, same_context: bool, change: str,
                          previous_world: bool = False, document_evidence: bool = True) -> dict:
    """Treat a model's explicitly nonblocking HUD description as world state.

    An observed transition is different: some models describe a newly opened
    document as nonblocking even though it obscures inputs. Keep that as an
    information observation so the action supervisor can inspect it.
    """
    if (not same_context and value.get("kind") in {"world", "information"}):
        # A stationary HUD may be mistaken for a document or its links for
        # choices. A single initial frame cannot prove anything just opened.
        return {**value, "kind": "world", "blocking": False, "choice_indices": [],
                "source": "initial screen baseline; foreground state unconfirmed"}
    if value.get("kind") == "information" and not value.get("choice_indices"):
        ungrounded = previous_world and not document_evidence and change != "visual_changed"
        if ungrounded or (value.get("blocking") is False and change == "unchanged"):
            return {**value, "kind": "world", "blocking": False}
    return value


def new_text_indices(before: list[dict], after: list[dict]) -> list[int]:
    """Separate changed foreground text from persistent text at the same position."""
    def center(line):
        x1, y1, x2, y2 = line["box"]
        return ((x1 + x2) / 2, (y1 + y2) / 2)
    indices = []
    for index, line in enumerate(after):
        text = norm(str(line.get("text") or ""))
        if len(text) < 2 or not any(char.isalpha() for char in text):
            continue
        x, y = center(line)
        old = any(abs(center(item)[0] - x) < 35 and abs(center(item)[1] - y) < 20
                  and SequenceMatcher(None, text, norm(str(item.get("text") or ""))).ratio() >= .85
                  for item in before)
        if not old:
            indices.append(index)
    return indices


def chat_only_update(before: list[dict], after: list[dict], width: float, height: float) -> bool:
    """Keep transient chat notifications from being treated as a foreground window."""
    changed = [after[i] for i in new_text_indices(before, after)]
    changed.extend(before[i] for i in new_text_indices(after, before))
    return bool(changed) and all(line["box"][2] <= width * .32 and line["box"][1] >= height * .68
                                 for line in changed)


def returned_to_baseline(baseline: list[dict], current: list[dict]) -> bool:
    """Recognize the prior screen after an overlay closes, allowing OCR jitter."""
    if not baseline or not current:
        return False
    added = new_text_indices(baseline, current)
    return len(added) <= max(2, int(len(current) * .2))


def validate_ui_interpretation(value: Any, lines: list[dict], allowed_indices: set[int] | None = None) -> dict:
    if not isinstance(value, dict) or value.get("kind") not in {"world", "information", "choice", "unknown"}:
        raise ValueError("UI observation needs a valid kind")
    if not isinstance(value.get("summary"), str) or not isinstance(value.get("blocking"), bool):
        raise ValueError("UI observation needs a summary and blocking flag")
    indices = value.get("choice_indices")
    if (not isinstance(indices, list) or any(isinstance(i, bool) or not isinstance(i, int)
                                             or not 0 <= i < len(lines) for i in indices)
            or len(set(indices)) != len(indices)):
        raise ValueError("UI choices must be unique observed OCR line indices")
    if allowed_indices is not None and any(index not in allowed_indices for index in indices):
        raise ValueError("UI choices must be newly visible, not persistent background text")
    if value["kind"] == "world" and (value["blocking"] or indices):
        raise ValueError("world screen cannot simultaneously be a blocking choice")
    # Story paragraphs are often mistaken for reply choices. Only an
    # explicitly classified choice screen may supply clickable options.
    if value["kind"] != "choice":
        indices = []
    return {"kind": value["kind"], "summary": value["summary"], "blocking": value["blocking"],
            "choice_indices": indices, "source": "model interpretation of OCR"}


async def interpret_ui(coordinator: Any, account_id: int, goal: str, before: list[dict],
                       after: list[dict], image: Any = None) -> dict:
    """Classify current OCR while retaining every line and its pixel bounds."""
    schema = {"type": "object", "properties": {"kind": {"type": "string", "enum": ["world", "information", "choice", "unknown"]},
              "summary": {"type": "string"}, "blocking": {"type": "boolean"},
              "choice_indices": {"type": "array", "items": {"type": "integer"}}},
              "required": ["kind", "summary", "blocking", "choice_indices"], "additionalProperties": False}
    novel = new_text_indices(before, after) if before else list(range(len(after)))
    # Short lines usually contain window titles and controls; retain the
    # original indices, but put them before long body text so a limited
    # context window does not truncate the foreground controls.
    ordered = sorted(novel, key=lambda i: (len(after[i].get("text") or "") > 80, i))
    visible_new = [{"index": i, **after[i]} for i in ordered]
    prompt = ("Determine whether a NEW foreground game window, menu, book, or question is open over the world. "
              "Persistent HUD such as the quest tracker, chat, health bar and minimap is part of the world, "
              "not a blocking menu; quest tracker entries and 'view more' are not modal choices. "
              "A foreground document, inventory, confirmation or menu that covers the map is blocking even "
              "if the game continues running. A world with only persistent HUD is kind world, blocking false. "
              "Compare BEFORE and AFTER to identify newly appeared UI. "
              "Use the screenshot when supplied and the observed text and positions; do not infer server events or invent options. "
              "Return indices only for actual actionable choices in NEW TEXT. "
              "If uncertain use kind unknown. The result is an interpretation, not proof of quest progress.\n"
              f"Goal: {goal}\nNEW TEXT: {json.dumps(visible_new, ensure_ascii=False)}")
    allowed = set(novel)
    def validate(value):
        return validate_ui_interpretation(value, after, allowed)
    response = await coordinator.chat_json(account_id, prompt, images=[image] if image is not None else None, schema=schema,
        validate=validate, max_tokens=250)
    result = validate_ui_interpretation(response.data, after, allowed)
    if image is not None:
        result["source"] = "model interpretation of screenshot and OCR"
    return result


async def choose_ui_action(coordinator: Any, account_id: int, goal: str, observation: dict,
                           lines: list[dict], evidence: dict, image: Any = None) -> dict:
    """Choose from observed UI, returning an index rather than invented pixels."""
    available = ["observe"]
    if observation.get("choice_indices"):
        available.append("click")
    if observation.get("kind") == "information":
        available.append("close")
    schema = {"type": "object", "properties": {"action": {"type": "string", "enum": available},
              "line_index": {"type": "integer", "enum": [-1, *observation.get("choice_indices", [])]}, "reason": {"type": "string"}},
              "required": ["action", "line_index", "reason"], "additionalProperties": False}
    def validate(value: Any) -> dict:
        if not isinstance(value, dict) or value.get("action") not in available:
            raise ValueError("invalid UI action")
        index = value.get("line_index")
        if isinstance(index, bool) or not isinstance(index, int):
            raise ValueError("UI action needs an integer line index")
        if value["action"] == "click" and index not in observation.get("choice_indices", []):
            raise ValueError("UI click must reference a currently observed choice")
        if value["action"] == "close" and observation.get("kind") != "information":
            raise ValueError("only a read-only informational panel may be closed without a visible button")
        return value
    prompt = ("Choose the next action for the visible game UI, using the objective and guide. "
              f"The only permitted actions are {', '.join(available)}. "
              "Click only an indexed observed choice. Close only read-only information when finished reading. "
              "If the UI is unclear, choose observe instead of inventing a choice.\n"
              f"Goal: {goal}\nUI: {json.dumps(observation, ensure_ascii=False)}\n"
              f"Observed text: {json.dumps([{'index': i, **line} for i, line in enumerate(lines)], ensure_ascii=False)}\n"
              f"Quest evidence: {json.dumps(evidence, ensure_ascii=False)}")
    response = await coordinator.chat_json(account_id, prompt, images=[image] if image is not None else None,
                                           schema=schema, validate=validate, max_tokens=200)
    return validate(response.data)
