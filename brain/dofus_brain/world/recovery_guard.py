"""Protocol-first anti-stuck guard for one account.

A timeout means the server did not acknowledge the action.  Retrying the same
packet blindly is precisely how an agent becomes stuck or noisy.  Instead we
quarantine the account until a materially fresh protocol state arrives; the
planner then recomputes from that state rather than replaying an old intent.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from .state import WorldState


def blocking_context(payload: dict[str, Any], *, intentional_market: bool = False) -> str | None:
    """Identify known input owners using the current protocol snapshot.

    An active fight takes precedence over windows from an older snapshot.
    An intentional market stays owned by the auction runner.
    """
    if (payload.get("fight") or {}).get("active"):
        return "fight"
    if (payload.get("market") or {}).get("house_open"):
        return "auction" if intentional_market else "unexpected_auction"
    if payload.get("dialog"):
        return "dialogue"
    if payload.get("storage"):
        return "storage"
    if payload.get("craft"):
        return "workshop"
    return None


def unexpected_workshop(last_action: dict[str, Any] | None, craft_job: dict[str, Any] | None) -> bool:
    """Keep an intended crafting session; recover an unrelated workshop."""
    if craft_job:
        return False
    action = last_action or {}
    return not (action.get("action") == "use_interactive" and action.get("reason") == "open quest workshop")


def _fingerprint(state: WorldState, transition: dict[str, Any] | None = None) -> tuple[Any, ...]:
    transition = transition or {}
    group_id = transition.get("group_id")
    actor = state.actors.get(int(group_id)) if group_id is not None else None
    return (
        state.map_id, state.character.get("cell"), state.fight_phase,
        state.fight_turn, state.fight_actor_id,
        state.character.get("pa"), state.character.get("pm"), state.character.get("hp"),
        None if state.dialog is None else (state.dialog.get("message_id"), tuple(state.dialog.get("replies", ()))),
        None if group_id is None else (int(group_id), None if actor is None else actor.cell,
                                       None if actor is None else actor.alive),
    )


@dataclass
class RecoveryHold:
    transition: dict[str, Any]
    baseline: tuple[Any, ...]


class RecoveryGuard:
    """Stop a timed-out account from issuing more mutations against stale state."""

    def __init__(self) -> None:
        self._holds: dict[int, RecoveryHold] = {}

    def hold(self, account_id: int, transition: dict[str, Any], state: WorldState) -> dict[str, Any]:
        hold = RecoveryHold(dict(transition), _fingerprint(state, transition))
        self._holds[int(account_id)] = hold
        return self.status(account_id)

    def observe(self, account_id: int, state: WorldState) -> dict[str, Any] | None:
        hold = self._holds.get(int(account_id))
        if hold is None:
            return None
        if _fingerprint(state, hold.transition) == hold.baseline:
            return None
        self._holds.pop(int(account_id), None)
        return {"state": "recovered", "reason": "fresh protocol state observed"}

    def status(self, account_id: int) -> dict[str, Any]:
        hold = self._holds.get(int(account_id))
        if hold is None:
            return {"state": "idle"}
        return {"state": "waiting_for_fresh_state", "kind": hold.transition.get("kind"),
                "reason": "previous action timed out; waiting for a changed protocol state before replanning"}

    def clear(self, account_id: int) -> None:
        self._holds.pop(int(account_id), None)
