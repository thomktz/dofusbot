"""Durable intent/state owned by a named launcher profile, not an account slot."""
from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from pathlib import Path
from time import time
from typing import Any


@dataclass
class ProfileGoal:
    profile_id: str
    goal: str
    state: str = "queued"  # queued | active | waiting_confirmation | paused | completed | error
    subgoals: list[dict[str, Any]] = field(default_factory=list)
    current_subgoal: int = 0
    last_action: dict[str, Any] | None = None
    narration: str | None = None
    history: list[dict[str, Any]] = field(default_factory=list)
    updated_at: int = field(default_factory=lambda: int(time()))
    error: str | None = None

    def payload(self) -> dict[str, Any]:
        value = asdict(self)
        value["current"] = self.subgoals[self.current_subgoal] if 0 <= self.current_subgoal < len(self.subgoals) else None
        return value

    def set_state(self, state: str, *, error: str | None = None) -> None:
        self.state = state
        self.error = error

    def record(self, proposal: dict[str, Any], narration: str | None = None) -> None:
        self.last_action = dict(proposal)
        self.narration = narration
        self.history.append({"at": int(time()), "proposal": dict(proposal), "narration": narration})
        # Keep the durable profile file bounded even for a long farming run.
        self.history = self.history[-50:]


def draft_subgoals(goal: str) -> list[dict[str, str]]:
    """Explicit draft stages until live quest/resource state can refine them."""
    text = goal.casefold()
    stages: list[dict[str, str]] = [{"kind": "observe", "label": "Read live quest, map, inventory and fight state"}]
    if "incarnam" in text:
        stages.append({"kind": "quest_region", "label": "Complete verified Incarnam quest objectives"})
    if "astrub" in text:
        stages.append({"kind": "quest_region", "label": "Complete verified Astrub quest objectives"})
    if "wheat" in text or "blé" in text:
        stages.append({"kind": "farm", "label": "Harvest available wheat in the configured area"})
    if any(word in text for word in ("mob", "monster", "fight", "pack")):
        stages.append({"kind": "combat", "label": "Fight only protocol-confirmed eligible monster packs"})
    stages.append({"kind": "verify", "label": "Verify goal completion from fresh game state"})
    return stages


class ProfileSessionStore:
    def __init__(self, root: str | Path):
        self.root = Path(root)

    def path(self, profile_id: str) -> Path:
        return self.root / f"{profile_id}.json"

    def load(self, profile_id: str) -> ProfileGoal | None:
        try:
            raw = json.loads(self.path(profile_id).read_text())
            return ProfileGoal(**raw)
        except (OSError, ValueError, TypeError):
            return None

    def save(self, goal: ProfileGoal) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        goal.updated_at = int(time())
        self.path(goal.profile_id).write_text(json.dumps(asdict(goal), indent=2) + "\n")

    def start(self, profile_id: str, goal: str) -> ProfileGoal:
        text = str(goal).strip()
        if not text:
            raise ValueError("goal is required")
        record = ProfileGoal(str(profile_id), text, subgoals=draft_subgoals(text))
        self.save(record)
        return record
