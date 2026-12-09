"""Track server-announced out-of-fight life regeneration per live flow."""
from __future__ import annotations

import time
from typing import Any


class HealthRegeneration:
    def __init__(self) -> None:
        self._flows: dict[tuple[Any, ...], dict[str, Any]] = {}

    def apply(self, snapshot: dict[str, Any], *, now: float | None = None) -> dict[str, Any]:
        flow = snapshot.get("flow") or {}
        character = snapshot.get("character") or {}
        key = (snapshot.get("profile_id"), flow.get("client_port"), flow.get("first_seen_order"), character.get("entity_id"))
        if None in key or (snapshot.get("fight") or {}).get("active"):
            self._flows.pop(key, None)
            return snapshot
        events = snapshot.get("protocol_events") or []
        current_build = snapshot.get("protocol_version") == "3.8"
        regen_alias = "kvw" if current_build else "kqw"
        invalidating_aliases = {"kdg"} if current_build else {"kqo", "jwp"}
        relevant = [event for event in events
                    if event.get("alias") in invalidating_aliases or event.get("alias") in {regen_alias, "krg"}]
        if not relevant:
            return snapshot
        regen = next((event for event in reversed(relevant) if event.get("alias") == regen_alias), None)
        stop = next((event for event in reversed(relevant) if event.get("alias") in invalidating_aliases), None)
        if regen is None or (stop is not None and stop.get("offset", -1) > regen.get("offset", -1)):
            self._flows.pop(key, None)
            return snapshot
        last = regen
        rates = (regen.get("scalar_fields") or {}).get("1") or []
        hp, maximum = character.get("hp"), character.get("hp_max")
        if (len(rates) != 1 or not isinstance(rates[0], int) or not 1 <= rates[0] <= 10000
                or isinstance(hp, bool) or not isinstance(hp, int) or not isinstance(maximum, int)
                or not 0 <= hp <= maximum):
            self._flows.pop(key, None)
            return snapshot
        current_time = time.monotonic() if now is None else now
        prior = self._flows.get(key)
        offset = last.get("offset")
        if current_build:
            # Rotation and movement can resend the same kwb health baseline.
            # Treat a changed value, rather than a new packet offset, as a correction.
            reset = (hp, maximum, stop.get("offset") if stop else None)
        else:
            reset = next((event.get("offset") for event in reversed(relevant)
                          if event.get("alias") in {"kqo", "krg", "jwp"}), None)
        if prior is None or prior["offset"] != offset or prior["reset"] != reset:
            # A rate change continues from the previous interpolated value,
            # unless a newer life/characteristics update reset the base.
            base = hp
            if prior is not None and prior["reset"] == reset:
                base = max(base, min(maximum, prior["base"] + int(max(0, current_time - prior["time"]) * 10 / prior["rate"])))
            prior = {"offset": offset, "reset": reset, "base": base, "time": current_time, "rate": rates[0]}
            self._flows[key] = prior
        value = min(maximum, prior["base"] + int(max(0, current_time - prior["time"]) * 10 / prior["rate"]))
        return {**snapshot, "character": {**character, "hp": value, "hp_source": "protocol_regeneration"}}
