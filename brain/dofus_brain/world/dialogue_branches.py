"""Use confirmed dialogue edges when retrying the same quest conversation."""
from __future__ import annotations
import time

def turn_key(turn: dict) -> tuple:
    return (turn.get("message_id"), turn["reply_id"], turn.get("next_message_id"))


def stage_evidence(attempts: list[dict], turns: list[dict], message_id: int | None,
                   live_ids: set[int]) -> tuple[dict[int, int], dict[int, str]]:
    """Match the exact prefix and available options before reusing a branch."""
    if message_id is None:
        return {}, {}
    prefix = [turn_key(turn) for turn in turns if turn.get("confirmed")]
    advances = {}
    failures = {}
    for attempt in reversed(attempts):
        path = attempt["turns"]
        if len(path) <= len(prefix) or [turn_key(turn) for turn in path[:len(prefix)]] != prefix:
            continue
        edge = path[len(prefix)]
        if (edge.get("message_id") != message_id
                or {edge["reply_id"], *edge.get("alternatives", ())} != live_ids):
            continue
        if attempt.get("branch") == edge and attempt.get("outcome") in {"dialogue_defeat", "no_quest_progress"}:
            failures[edge["reply_id"]] = attempt["outcome"]
        elif edge.get("next_message_id") is not None and edge.get("confirmed"):
            advances.setdefault(edge["reply_id"], set()).add(edge["next_message_id"])
    return ({reply: next(iter(targets)) for reply, targets in advances.items()
             if len(targets) == 1 and reply not in failures}, failures)


def dialogue_attempt_trace(attempt: dict) -> dict:
    """Describe a path in order and identify only the edge that failed."""
    branch = attempt.get("branch")
    outcome = attempt["outcome"]
    path = []
    for turn in attempt["turns"]:
        if not turn.get("confirmed"):
            continue
        edge = {key: turn[key] for key in ("message_id", "question", "reply_id", "text", "next_message_id")
                if key in turn}
        if turn == branch and outcome in {"no_quest_progress", "dialogue_defeat"}:
            edge["result"] = outcome
        elif turn.get("next_message_id") is not None:
            edge["result"] = "advanced_to_next_question"
        else:
            edge["result"] = outcome
        path.append(edge)
    return {"npc": attempt.get("npc"), "outcome": outcome, "path": path}


def fresh_dialogue_fight(attempt: dict, snapshot: dict) -> dict | None:
    """Require a fresh fight on the captured flow after a confirmed terminal reply."""
    turns = attempt.get("turns") or ()
    if not turns or snapshot.get("dialog") or not (snapshot.get("fight") or {}).get("active"):
        return None
    leaf = turns[-1]
    receipt = leaf.get("terminal_receipt") or {}
    character = receipt.get("character_id")
    port = receipt.get("client_port")
    previous_offset = receipt.get("fight_last_offset")
    if (leaf.get("message_id") is None or leaf.get("next_message_id") is not None
            or character is None or port is None or not leaf.get("confirmed")
            or not leaf.get("alternatives")
            or type(previous_offset) is not int
            or character != (snapshot.get("character") or {}).get("entity_id")
            or port != (snapshot.get("flow") or {}).get("client_port")
            or time.time() - receipt.get("at", 0) > 5):
        return None
    start = next((event["offset"] for event in reversed(snapshot.get("fight_events") or ())
                  if event.get("kind") == "context_creation" and event.get("context") == 1
                  and event.get("offset", -1) > previous_offset), None)
    if start is None:
        return None
    return {"character_id": character, "client_port": port, "previous_offset": start,
            "map_id": attempt["map_id"]}
