"""Quest completion requirements retained as alternative prerequisite sets."""
from __future__ import annotations

import re


def criterion_branches(criterion: str) -> set[frozenset[str]]:
    """Keep the original predicates together in each conjunction."""
    tokens = [part.strip() for part in re.split(r"([&|()])", criterion) if part.strip()]
    if not tokens:
        return {frozenset()}
    index = 0

    def consume() -> str:
        nonlocal index
        if index == len(tokens):
            raise ValueError("incomplete criterion")
        token = tokens[index]
        index += 1
        return token

    def atom() -> set[frozenset[str]]:
        token = consume()
        if token == "(":
            value = disjunction()
            if consume() != ")":
                raise ValueError("unclosed criterion group")
            return value
        if token in {"&", "|", ")"}:
            raise ValueError("criterion predicate expected")
        return {frozenset({re.sub(r"\s+", "", token)})}

    def conjunction() -> set[frozenset[str]]:
        value = atom()
        while index < len(tokens) and tokens[index] == "&":
            consume()
            other = atom()
            if len(value) * len(other) > 256:
                raise ValueError("too many prerequisite combinations")
            value = {left | right for left in value for right in other}
        return value

    def disjunction() -> set[frozenset[str]]:
        value = conjunction()
        while index < len(tokens) and tokens[index] == "|":
            consume()
            value |= conjunction()
        return value

    branches = disjunction()
    if index != len(tokens):
        raise ValueError("unparsed criterion")
    return branches


def prerequisite_branches(criterion: str) -> list[list[int]]:
    """Project onto completed-quest dependencies for the achievement graph."""
    try:
        branches = {frozenset(int(atom[3:]) for atom in branch if re.fullmatch(r"Qf=\d+", atom))
                    for branch in criterion_branches(criterion)}
    except ValueError:
        # Preserve the old conservative requirement set for unsupported syntax.
        return [sorted({int(value) for value in re.findall(r"Qf=(\d+)", criterion)})]
    minimal = [sorted(branch) for branch in branches if not any(other < branch for other in branches)]
    return sorted(minimal)


def quest_start_requirements(criterion: str, snapshot: dict, breed: int | None,
                             *, starter_map: int | None = None) -> list[set[int]] | None:
    """Return unmet journal dependencies per compatible start branch."""
    try:
        branches = criterion_branches(criterion)
    except ValueError:
        return None
    journal = snapshot.get("quests") or {}
    completed = {quest.get("quest_id") for quest in journal.get("completed") or ()}
    active = {quest.get("quest_id"): quest for quest in journal.get("active") or ()}
    level = (snapshot.get("character") or {}).get("level")
    result = []
    for branch in branches:
        numeric = {(m[1], m[2], int(m[3])) for atom in branch
                   if (m := re.fullmatch(r"(Qf|Qa|Qo|PG|Pm|PL)([=<>])(\d+)", atom))}
        if any((key == "PG" and op == "=" and breed is not None and breed != value)
               or (key == "Pm" and op == "=" and starter_map is not None and starter_map != value)
               or (key == "PL" and type(level) is int and
                   ((op == ">" and level <= value) or (op == "<" and level >= value)
                    or (op == "=" and level != value))) for key, op, value in numeric):
            continue
        needs = {value for key, op, value in numeric if key == "Qf" and op == "=" and value not in completed}
        active_ids = {value for key, op, value in numeric if key == "Qa" and op == "="}
        if active_ids & completed:
            continue
        needs.update(active_ids - active.keys())
        bounds = [(op, value) for key, op, value in numeric if key == "Qo" and op in {"<", ">"}]
        if len(active_ids) == 1 and bounds:
            quest_id = next(iter(active_ids))
            objectives = (active.get(quest_id) or {}).get("objectives") or ()
            current = next((item["objective_id"] for item in objectives
                            if not item.get("reached") and type(item.get("objective_id")) is int), None)
            if current is None or any(current <= value if op == ">" else current >= value for op, value in bounds):
                needs.add(quest_id)
        result.append(needs)
    return result
