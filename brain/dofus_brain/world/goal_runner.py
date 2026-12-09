"""Durable, account-scoped state for the protocol LLM goal loop."""
from __future__ import annotations

import json
import copy
from dataclasses import dataclass, field
from pathlib import Path
from time import time
from typing import Any, Callable


def success_scope(progress: dict, active_ids: set[int], plan: dict) -> tuple[set[int], dict]:
    """Keep active quests inside the requested achievements' expanded graph."""
    included = {int(action["quest_id"]) for action in progress.get("actions") or ()
                if action.get("quest_id") is not None}
    unfinished = {int(action["quest_id"]) for action in progress.get("actions") or ()
                  if action.get("quest_id") is not None and action.get("status") != "done"
                  and not action.get("deferred_reason")}
    deferred = {int(quest_id) for quest_id in progress.get("deferred_quest_ids") or ()}
    return active_ids & (unfinished - deferred), {**plan, "active_quest_plans": [
        quest for quest in plan.get("active_quest_plans") or ()
        if quest.get("quest_id") in included and quest.get("quest_id") not in deferred]}


def quest_combat_defeat(context: dict, snapshot: dict) -> dict | None:
    """Verify a new defeat of the bound character on the same connection."""
    if not context or (snapshot.get("fight") or {}).get("active"):
        return None
    character = (snapshot.get("character") or {}).get("entity_id")
    port = (snapshot.get("flow") or {}).get("client_port")
    if character is None or port is None or character != context.get("character_id") or port != context.get("client_port"):
        return None
    result = next((event for event in reversed(snapshot.get("fight_events") or ())
                   if event.get("kind") == "fight_result"), None)
    if result is None or int(result.get("offset", -1)) <= context["previous_offset"]:
        return None
    row = next((reward for reward in result.get("rewards") or ()
                if reward.get("actor_id") == character), None)
    if row is None or row.get("outcome") != 0:
        return None
    return {**context, "result_offset": result["offset"], "outcome": "defeat"}


def quest_dialogue_combat_focus(snapshot: dict, progress: dict) -> dict | None:
    """Bind a dialogue-triggered fight to a single live kill objective in that quest."""
    fight = snapshot.get("fight") or {}
    if not fight.get("active") or progress.get("quest_id") is None:
        return None
    own_id = (snapshot.get("character") or {}).get("entity_id")
    fighters = fight.get("fighters") or ()
    team = next((fighter.get("team") for fighter in fighters if fighter.get("id") == own_id), None)
    if team is None:
        return None
    monsters = [fighter.get("monster_id") for fighter in fighters
                if fighter.get("team") is not None and fighter["team"] != team]
    quest = next((entry for entry in (snapshot.get("quests") or {}).get("active") or ()
                  if entry.get("quest_id") == progress["quest_id"] and entry.get("step_id") == progress.get("step_id")), None)
    if quest is None:
        return None
    matches = []
    for objective in quest.get("objectives") or ():
        if objective.get("reached") is not False or objective.get("type_id") not in {6, 14}:
            continue
        params = objective.get("parameters") or {}
        monster, needed = params.get("parameter0"), params.get("parameter1")
        if type(monster) is not int or type(needed) is not int or needed <= 0:
            continue
        if monsters.count(monster) >= (needed if objective["type_id"] == 6 else 1):
            matches.append(objective)
    if len(matches) != 1:
        return None
    return {"quest_id": quest["quest_id"], "step_id": quest.get("step_id"),
            "quest": progress.get("quest"), "objective_id": matches[0]["objective_id"],
            "label": matches[0].get("description")}


def active_quest_deferrals(job_spec: dict, completed: set[int]) -> dict[str, dict]:
    return {key: review for key, review in (job_spec.get("deferred_quests") or {}).items()
            if int(key) not in completed and review["defeated_quest_id"] not in completed}


def achievement_quest_scope(plans: list[dict], active: set[int], completed: set[int],
                            allowed: Callable[[int], bool]) -> set[int]:
    """Keep requirements shared across achievements and choose viable OR branches."""
    included = {int(quest_id) for plan in plans for quest_id in
                plan.get("required_quest_ids", plan.get("quest_ids") or ())}
    for plan in plans:
        for group in plan.get("alternative_quest_groups") or ():
            alternatives = {int(quest_id) for quest_id in group}
            proved = alternatives & completed or alternatives & active
            included.update(proved or {quest_id for quest_id in alternatives if allowed(quest_id)})
    return {quest_id for quest_id in included if quest_id in active or quest_id in completed or allowed(quest_id)}


def quest_prerequisite_options(graph: dict) -> list[set[int]]:
    branches = graph.get("prerequisite_branches")
    if branches is None:
        return [{int(item["quest_id"]) for item in graph.get("prerequisites") or ()}]
    return [set(branch) for branch in branches]


def select_quest_starter(goal: str, resolved: dict[str, Any], success_goal: list,
                         active_ids: set[int], completed_ids: set[int]) -> int | None:
    """Choose a singular starter without overriding live quest progress."""
    if success_goal:
        return None
    if resolved.get("found"):
        quest_id = int(resolved["quest_id"])
        return None if quest_id in completed_ids else quest_id
    # This is only a bootstrap for a character without an active quest. A
    # region-wide request must not route back to the tutorial once any live
    # objective is already in progress, or after the tutorial is finished.
    if "incarnam" in goal.casefold() and not active_ids and 1631 not in completed_ids:
        return 1631
    return None


@dataclass
class AgentGoalRun:
    account_id: int
    goal: str
    job_kind: str = "supervisor"  # questing | farming | combat | supervisor
    # Interpreted high-level contract (resource, region, and optional end
    # time). It is data for the deterministic runner, not a free-form LLM
    # conversation transcript, and survives a backend restart.
    job_spec: dict[str, Any] = field(default_factory=dict)
    state: str = "running"  # running | waiting_confirmation | paused | completed | error
    steps: int = 0
    last_narration: str | None = None
    last_action: dict[str, Any] | None = None
    error: str | None = None
    # The original goal is stable; later chat messages are explicit steering
    # for the next decision rather than silently replacing it.
    guidance: list[str] = field(default_factory=list)
    messages: list[dict[str, Any]] = field(default_factory=list)
    updated_at: int = field(default_factory=lambda: int(time()))
    history: list[dict[str, Any]] = field(default_factory=list)
    confirmed_quest_actions: list[dict[str, Any]] = field(default_factory=list)
    # Some objectives deliberately require several independent map elements
    # (the six Dofus statues are the concrete example).  The server reports
    # one unresolved objective until the complete set is done, so preserve the
    # individual live element IDs instead of retrying the first one forever.
    objective_interactives: dict[str, list[int]] = field(default_factory=dict)
    # Completed delegated jobs are evidence for the supervisor after control
    # returns to the parent. The active job remains in job_spec as before.
    job_results: list[dict[str, Any]] = field(default_factory=list)
    # A local model can finish planning just as the native UI advances the
    # dialogue.  Remember stage signatures already retried so a stale reply
    # never schedules an unbounded replan loop on the same visible question.
    stale_dialogue_stages: list[str] = field(default_factory=list)
    # Quest starts deliberately opened by the global success planner.  This
    # lets the dialogue fallback know which in-scope chain it is accepting,
    # and prevents repeatedly reopening an NPC when it does not offer that
    # quest in the current server state.
    pending_start_quest_id: int | None = None
    # A starter attempt is not a completed dialogue pass.  Track the visible
    # dialogue lifecycle separately so a fast native click, an unrelated
    # existing-quest conversation, or a backend restart can never be counted
    # as proof that a quest starter failed.
    starter_dialogue_open_for: int | None = None
    starter_dialogue_seen_open: bool = False
    starter_dialogue_passes: dict[str, int] = field(default_factory=dict)
    attempted_start_quest_ids: list[int] = field(default_factory=list)
    on_failure: Callable[[AgentGoalRun, str], None] | None = field(default=None, init=False, repr=False, compare=False)

    def set_state(self, state: str, *, error: str | None = None) -> None:
        was_active = self.state in {"running", "waiting_confirmation"}
        self.state, self.error, self.updated_at = state, error, int(time())
        self.history.append({"at": self.updated_at, "kind": "state", "state": state, "error": error})
        del self.history[:-40]
        if was_active and state in {"paused", "error"} and error and self.on_failure is not None:
            self.on_failure(self, error)

    def record(self, action: dict[str, Any], narration: str | None) -> None:
        self.steps += 1
        self.last_action = dict(action)
        self.last_narration = narration or None
        self.updated_at = int(time())
        self.history.append({"at": self.updated_at, "kind": "decision", "action": self.last_action,
                             "narration": self.last_narration})
        del self.history[:-40]

    def say(self, role: str, text: str, *, kind: str = "message") -> None:
        text = text.strip()
        if not text:
            return
        entry = {"at": int(time()), "role": role, "text": text, "kind": kind}
        self.messages.append(entry)
        del self.messages[:-80]
        self.updated_at = entry["at"]

    def steer(self, text: str) -> None:
        self.guidance.append(text)
        del self.guidance[:-8]
        self.say("user", text, kind="steer")

    def reset_starter_dialogue_attempts(self) -> None:
        """Forget UI-lifecycle evidence that cannot survive a restart."""
        self.starter_dialogue_open_for = None
        self.starter_dialogue_seen_open = False
        self.starter_dialogue_passes.clear()
        self.attempted_start_quest_ids.clear()

    def recently_attempted(self, action: str, args: dict[str, Any], *, limit: int = 12,
                           scope: str | None = None) -> bool:
        """Whether this exact live action already failed to change the goal.

        This deliberately looks at the durable action history rather than a
        timer.  A new protocol objective produces different args and remains
        actionable; a stale snapshot cannot make the agent hammer one NPC.
        """
        wanted = {"action": str(action), "args": dict(args)}
        decisions = (entry.get("action") for entry in self.history[-limit:]
                     if entry.get("kind") == "decision" and not entry.get("not_sent"))
        return any(isinstance(item, dict) and item.get("action") == wanted["action"]
                   and item.get("args") == wanted["args"]
                   and (scope is None or item.get("scope") == scope) for item in decisions)

    def mark_last_action_not_sent(self, action: str, args: dict[str, Any]) -> int:
        """Retain the decision for diagnostics and return its recent preflight failure count."""
        decision = next((entry for entry in reversed(self.history)
                         if entry.get("kind") == "decision"), None)
        if decision is None:
            return 0
        last = decision.get("action") or {}
        if last.get("action") != action or last.get("args") != args:
            return 0
        decision["not_sent"] = True
        return sum(1 for entry in self.history[-12:] if entry.get("kind") == "decision"
                   and entry.get("not_sent") and entry.get("action") == last)

    def repeated_error(self, limit: int = 5) -> str | None:
        """Detect consecutive identical failures, not ordinary progress messages."""
        recent = self.messages[-limit:]
        if len(recent) == limit and all(item.get("kind") == "error" and item.get("text") == recent[0].get("text") for item in recent):
            return str(recent[0]["text"])
        return None

    def repeated_dialogue_entities(self, *, limit: int = 30) -> set[int]:
        """Find repeated NPC talks that each proceeded to a dialogue reply."""
        decisions = [entry.get("action") or {} for entry in self.history[-limit:]
                     if entry.get("kind") == "decision"]
        passes: dict[int, int] = {}
        pending = None
        for action in decisions:
            if action.get("action") == "talk_to_npc":
                value = (action.get("args") or {}).get("entity_id")
                try:
                    pending = int(value) if type(value) in (str, int) else None
                except ValueError:
                    pending = None
            elif action.get("action") == "choose_dialogue_reply" and pending is not None:
                passes[pending] = passes.get(pending, 0) + 1
                pending = None
        return {ident for ident, count in passes.items() if count >= 2}

    def used_interactives(self, objective_key: str) -> set[int]:
        return {int(item) for item in self.objective_interactives.get(str(objective_key), [])}

    def mark_interactive_used(self, objective_key: str, element_id: int) -> None:
        key, value = str(objective_key), int(element_id)
        seen = self.objective_interactives.setdefault(key, [])
        if value not in seen:
            seen.append(value)
            self.updated_at = int(time())

    def record_job_result(self, job: dict[str, Any], outcome: str, reason: str) -> None:
        self.job_results.append({"kind": "hunt" if job.get("target_kind") == "monster" else "gather",
            "target": job.get("resource"), "item_id": job.get("item_id"), "region": job.get("region"),
            "target_quantity": job.get("target_quantity"), "have": job.get("have"),
            "requirements": [dict(item) for item in job.get("requirements") or ()],
            "outcome": outcome, "reason": reason, "at": int(time())})
        del self.job_results[:-20]

    def record_interruption(self, reason: str) -> None:
        """Record a pause without claiming that the resumable job ended."""
        job = self.job_contract()
        self.job_results.append({"kind": job["kind"], "target": job.get("target"),
                                 "region": job.get("region"), "outcome": "interrupted",
                                 "reason": reason, "completion": copy.deepcopy(job["completion"]),
                                 "at": int(time())})
        del self.job_results[:-20]

    def complete(self, reason: str, evidence: dict[str, Any] | None = None) -> None:
        """Finish the root job once, preserving the evidence available then."""
        if self.state == "completed":
            return
        job = self.job_contract()
        stats = self.job_spec.get("stats") or {}
        self.job_results.append({"kind": self.job_kind, "target": job.get("target"),
            "region": job.get("region"), "outcome": "completed", "reason": reason,
            "completion": copy.deepcopy(job["completion"]), "evidence": copy.deepcopy(evidence or {}),
            "stats": {key: copy.deepcopy(stats[key]) for key in
                      ("fights", "wins", "fight_xp", "fight_xp_records", "xp_gained", "xp_partial", "kamas", "resource_gains") if key in stats},
            "at": int(time())})
        del self.job_results[:-20]
        self.set_state("completed")

    def job_contract(self) -> dict[str, Any]:
        """Versioned view of the existing durable job, without duplicate state."""
        subgoal = self.job_spec.get("quest_subgoal")
        delegated = isinstance(subgoal, dict) and self.job_spec.get("quest_preparation_active") is not False
        spec = subgoal if delegated else self.job_spec
        kind = ("hunt" if spec.get("target_kind") == "monster" else "gather") if delegated else self.job_kind
        conditions = []
        if delegated and spec.get("target_quantity") is not None:
            conditions.append({"kind": "inventory_total", "item_id": spec.get("item_id"),
                               "target": spec.get("target_quantity"), "current": spec.get("have")})
        if not delegated and spec.get("target_level") is not None:
            conditions.append({"kind": "character_level", "target": spec["target_level"],
                               "current": (spec.get("progression") or {}).get("current_level")})
        if not delegated and spec.get("ends_at") is not None:
            conditions.append({"kind": "deadline", "at": spec["ends_at"]})
        return {"version": 1, "kind": kind, "state": self.state,
                "target": spec.get("resource") or spec.get("monster"), "region": spec.get("region"),
                "completion": conditions, "parent_goal": self.goal if delegated else None,
                "parent_objective": (spec.get("parent_objective") or (self.job_spec.get("quest_preparation_phase") or {}).get("objective")) if delegated else None,
                "requirements": [dict(item) for item in spec.get("requirements") or ()] if delegated else [],
                "latest_result": dict(self.job_results[-1]) if self.job_results else None}

    def payload(self) -> dict[str, Any]:
        job_spec = dict(self.job_spec)
        ends_at = job_spec.get("ends_at")
        if isinstance(ends_at, (int, float)):
            job_spec["remaining_seconds"] = max(0, int(ends_at) - int(time()))
        return {"account_id": self.account_id, "goal": self.goal, "job_kind": self.job_kind, "job_spec": job_spec, "job": self.job_contract(), "job_results": list(self.job_results), "state": self.state,
                "steps": self.steps, "last_narration": self.last_narration,
                "last_action": self.last_action, "error": self.error,
                "updated_at": self.updated_at, "history": list(self.history),
                "confirmed_quest_actions": list(self.confirmed_quest_actions),
                "messages": list(self.messages), "guidance": list(self.guidance),
                "objective_interactives": {key: list(value) for key, value in self.objective_interactives.items()},
                "stale_dialogue_stages": list(self.stale_dialogue_stages),
                "pending_start_quest_id": self.pending_start_quest_id,
                "starter_dialogue_open_for": self.starter_dialogue_open_for,
                "starter_dialogue_seen_open": self.starter_dialogue_seen_open,
                "starter_dialogue_passes": dict(self.starter_dialogue_passes),
                "attempted_start_quest_ids": list(self.attempted_start_quest_ids)}


class AgentGoalStore:
    """Small durable store for the conversation and goal of each game account.

    A backend restart must not turn an interruption into a lost conversation.
    Account ids are the identity supplied by the live game session, so a goal
    is never shared with a different character merely because it is selected
    in the same dashboard.
    """

    def __init__(self, root: str | Path):
        self.root = Path(root)

    def path(self, account_id: int) -> Path:
        return self.root / f"{int(account_id)}.json"

    def load(self, account_id: int) -> AgentGoalRun | None:
        try:
            raw = json.loads(self.path(account_id).read_text(encoding="utf-8"))
            if not isinstance(raw, dict):
                return None
            # Stored records may contain future display-only fields; retain
            # just the stable dataclass contract when restoring.
            fields = AgentGoalRun.__dataclass_fields__
            values = {key: value for key, value in raw.items() if key in fields and fields[key].init}
            run = AgentGoalRun(**values)
            # Quest activation is durable protocol state; dialog open/close
            # edges are not. Never restore a possibly interrupted UI attempt.
            run.reset_starter_dialogue_attempts()
            return run
        except (OSError, ValueError, TypeError):
            return None

    def save(self, run: AgentGoalRun) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        temporary = self.path(run.account_id).with_suffix(".tmp")
        temporary.write_text(json.dumps(run.payload(), ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        temporary.replace(self.path(run.account_id))

    def delete(self, account_id: int) -> None:
        """Forget a character's saved conversation and goal, if any."""
        self.path(account_id).unlink(missing_ok=True)
