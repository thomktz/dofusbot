"""Editable dashboard todos, shared by every browser connected to the backend."""
from __future__ import annotations

import json
from pathlib import Path
from threading import Lock
from uuid import uuid4


class DashboardTodos:
    def __init__(self, path: Path):
        self.path = path
        self._lock = Lock()

    def _read(self) -> list[dict]:
        try:
            return json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return [{
                "id": "quest-tracker",
                "title": "Keep the quest tracker collapsed during bot runs",
                "notes": "Check for an in-game shortcut. Otherwise collapse the tracker through its UI and verify it is hidden. Recalibrate the click area with the tracker collapsed so the bot can reach gates and NPCs on the left.",
                "done": False,
            }]

    def list(self) -> list[dict]:
        with self._lock:
            return self._read()

    def save(self, payload: dict, item_id: str | None = None) -> list[dict]:
        title, notes, done = payload.get("title"), payload.get("notes", ""), payload.get("done", False)
        if (not isinstance(title, str) or not 1 <= len(title.strip()) <= 200
                or not isinstance(notes, str) or len(notes) > 4000 or type(done) is not bool):
            raise ValueError("Enter a title of 1–200 characters and up to 4,000 characters of notes.")
        with self._lock:
            items = self._read()
            item = {"id": item_id or uuid4().hex, "title": title.strip(), "notes": notes.strip(), "done": done}
            if item_id is None:
                items.insert(0, item)
            else:
                index = next((index for index, existing in enumerate(items) if existing["id"] == item_id), None)
                if index is None:
                    raise KeyError(item_id)
                items[index] = item
            self.path.parent.mkdir(parents=True, exist_ok=True)
            temporary = self.path.with_suffix(".tmp")
            temporary.write_text(json.dumps(items, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            temporary.replace(self.path)
            return items
