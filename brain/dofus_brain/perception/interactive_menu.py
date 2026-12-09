"""Match visible object-menu text to the object's live protocol skills."""
from __future__ import annotations

from difflib import SequenceMatcher
from typing import Any

from ..textnorm import norm


def match_skill_menu(lines: list[Any], skills: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Return unambiguous OCR/skill pairs; ignore unrelated screen text."""
    named = [(int(skill["skill_id"]), str(skill["name"])) for skill in skills
             if type(skill.get("skill_id")) is int and skill.get("name") and norm(str(skill["name"]))]
    matches = []
    for line in lines:
        text = norm(str(line.text))
        if len(text) < 3:
            continue
        scores = sorted(((SequenceMatcher(None, text, norm(name)).ratio(), ident, name)
                         for ident, name in named), reverse=True)
        if not scores or scores[0][0] < .82 or (len(scores) > 1 and scores[0][0] - scores[1][0] < .04):
            continue
        matches.append({"skill_id": scores[0][1], "skill_name": scores[0][2], "line": line})
    counts = {item["skill_id"]: sum(other["skill_id"] == item["skill_id"] for other in matches) for item in matches}
    return [item for item in matches if counts[item["skill_id"]] == 1]
