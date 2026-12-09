"""Astra-style, exact dialogue turn plans.

The Unity client lists an NPC's possible questions and replies, but does not
contain a quest-aware question-to-correct-reply edge. A plan is consequently
explicit: it matches the live NPC/message/reply IDs and refuses ambiguity.
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any


@dataclass(frozen=True)
class DialogueTurn:
    quest_id: int | None
    npc_id: int
    message_id: int
    reply_id: int
    source: str = "verified"
    note: str = ""

    @classmethod
    def from_json(cls, raw: dict[str, Any]) -> "DialogueTurn | None":
        try:
            return cls(int(raw["quest_id"]) if raw.get("quest_id") is not None else None,
                       int(raw["npc_id"]), int(raw["message_id"]), int(raw["reply_id"]),
                       str(raw.get("source") or "verified"), str(raw.get("note") or ""))
        except (KeyError, TypeError, ValueError):
            return None


class DialoguePlanStore:
    """Persistent local rules, never a broad text/keyword heuristic."""

    # Observed in this installation: Lykhen's question 20781 offers 24899
    # (continue) and 24900 (decline). It fires only when IDs match live.
    BUILTIN = (DialogueTurn(1631, 2892, 20781, 24899, "verified",
                            "Lykhen: begin Le village dans les nuages"),)

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)

    def _rules(self) -> list[DialogueTurn]:
        rules = list(self.BUILTIN)
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            rows = raw.get("rules", raw) if isinstance(raw, dict) else raw
            if isinstance(rows, list):
                rules.extend(turn for row in rows if isinstance(row, dict)
                             if (turn := DialogueTurn.from_json(row)) is not None)
        except (OSError, ValueError):
            pass
        unique: dict[tuple[int | None, int, int], DialogueTurn] = {}
        for rule in rules:
            unique[(rule.quest_id, rule.npc_id, rule.message_id)] = rule
        return list(unique.values())

    def choose(self, *, quest_id: int | None, dialog: dict[str, Any] | None) -> DialogueTurn | None:
        if not isinstance(dialog, dict):
            return None
        current = dialog.get("current") if isinstance(dialog.get("current"), dict) else dialog
        try:
            npc_id, message_id = int(dialog["npc_id"]), int(current["message_id"])
        except (KeyError, TypeError, ValueError):
            return None
        visible = {int(item["reply_id"]) for item in current.get("options", ())
                   if isinstance(item, dict) and item.get("reply_id") is not None}
        matches = [rule for rule in self._rules()
                   if rule.npc_id == npc_id and rule.message_id == message_id
                   and rule.reply_id in visible and (rule.quest_id is None or rule.quest_id == quest_id)]
        return matches[-1] if len(matches) == 1 else None
