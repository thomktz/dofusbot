"""Locate placement controls from text anchors in the current game window."""
from __future__ import annotations

import re
import unicodedata


def _fold(text: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFKD", text.upper()) if not unicodedata.combining(c))


def choice_controls(lines) -> dict | None:
    """Return card centres, displayed bonuses and Valider, in capture pixels.

    Card text anchors are sorted visually rather than trusting OCR order.
    The two icons sit immediately above their bonus labels in the client.
    """
    titles = [line for line in lines if "CHOISIR UN CHALLENGE" in _fold(line.text)]
    if len(titles) != 1:
        return None
    title = titles[0]
    cards = []
    for line in lines:
        match = re.search(r"BONUS\s*(\d+)\s*%", _fold(line.text))
        if not match:
            continue
        x0, y0, x1, y1 = line.box
        if not title.box[1] < y0 < title.box[1] + 200:
            continue
        cards.append({"bonus": int(match.group(1)), "x": (x0 + x1) / 2,
                      "y": y0 - 1.8 * (y1 - y0)})
    validates = [line for line in lines if _fold(line.text).strip() == "VALIDER"
                 and title.box[1] < line.box[1] < title.box[1] + 300]
    if len(cards) != 2 or len(validates) != 1:
        return None
    v = validates[0].box
    return {"cards": sorted(cards, key=lambda card: card["x"]),
            "validate": ((v[0] + v[2]) / 2, (v[1] + v[3]) / 2)}


def reward_control(lines, image) -> dict | None:
    """Locate the XP/drop toggle and infer its gold-highlighted side."""
    anchors = [line for line in lines if "RECOMPENSES" in _fold(line.text)]
    if len(anchors) != 1:
        return None
    x0, y0, x1, y1 = anchors[0].box
    w, h = x1 - x0, y1 - y0
    if w <= 0 or h <= 0:
        return None
    H, W = image.shape[:2]
    def yellow(a, b):
        patch = image[max(0, int(y1 + .2*h)):min(H, int(y1 + 2.2*h)),
                      max(0, int(x0 + a*w)):min(W, int(x0 + b*w)), :3]
        if not patch.size:
            return 0
        return int(((patch[:, :, 0] > 155) & (patch[:, :, 1] > 135) & (patch[:, :, 2] < 120)).sum())
    xp, drop = yellow(0, .32), yellow(.7, 1.0)
    if max(xp, drop) < 6 or max(xp, drop) < 1.5 * max(1, min(xp, drop)):
        return None
    return {"selected": "xp" if xp > drop else "drop", "x": x0 + .50*w, "y": y1 + 1.1*h}


def random_challenge_control(lines) -> tuple[float, float] | None:
    """Find the random challenge radio label within the challenges panel."""
    anchors = [line for line in lines if _fold(line.text).strip() in {"CHALLENGES", "CHALLENGE"}]
    options = [line for line in lines if _fold(line.text).strip() == "ALEATOIRE"]
    if len(anchors) != 1 or len(options) != 1:
        return None
    anchor, option = anchors[0], options[0]
    x0, y0, x1, y1 = option.box
    if y0 <= anchor.box[3] or y0 - anchor.box[3] > 500 or abs(x0 - anchor.box[0]) > 300:
        return None
    return ((x0 + x1) / 2, (y0 + y1) / 2)


def choose_card(controls: dict, proposals: list[dict], reward: str, *,
                standing_coverage: int = 0, enemy_count: int = 0,
                enemy_can_reach: bool = False, can_reach_enemy_cell: bool = True) -> tuple[int, int] | None:
    """Match visible percentages to protocol proposals; prefer playable bonuses.

    Equal percentages are ambiguous, so preserve the proposal order observed
    in the client. The eventual selected event remains authoritative.
    """
    cards = controls.get("cards") or []
    if len(cards) != 2 or len(proposals) != 2:
        return None
    field = "drop_bonus" if reward == "drop" else "xp_bonus"
    remaining = list(enumerate(proposals))
    mapped = []
    for card in cards:
        matches = [(i, p) for i, p in remaining if p.get(field) == card.get("bonus")]
        if not matches:
            return None
        selected = matches[0]
        remaining.remove(selected)
        mapped.append(selected[1])
    # Empirical simulator handicaps are merely a preference, not a safety
    # guarantee. Unknown rules are ranked conservatively.
    # ScoredHeuristic's simulator estimates; these are starting estimates,
    # not measured loss rates for this character or live game.
    handicaps = {"prudent": .08, "hardi": .42, "statue": 2.33, "zombie": 1.67,
                 "nomade": .42, "pas vu pas pris": .42, "en ligne de mire": .08,
                 "raser les murs": 0.0, "conquérant": .08, "versatile": 1.42,
                 "élémentaire": .08, "tueur à vue": .08, "légitime défense": 5.0,
                 "infatigable": .43, "mains propres": 4.36, "j'en ai fait un pin's": 3.58,
                 "intouchable": 0.0, "économe": 6.14, "premier": 4.42, "dernier": 4.28,
                 "tueur à gages": 7.0, "élitiste": 4.5, "imprévisible": 4.83,
                 "focus": 1.33, "blitzkrieg": 0.0, "cruel": 6.14, "ordonné": 6.0,
                 "deux pour le prix d'un": 1.5, "doume": 2.29,
                 "suis-moi je te fuis, fuis-moi je te suis": .33}
    def value(proposal):
        name = str(proposal.get("name") or "").casefold()
        handicap = handicaps.get(name, 3.0)
        if enemy_count:
            if name == "statue" and standing_coverage >= (enemy_count + 1) // 2:
                handicap = .15
            elif name == "intouchable" and enemy_can_reach:
                handicap = 1.5
            elif name in {"conquérant", "conquerant"} and not can_reach_enemy_cell:
                handicap = 2.0
        return (100 + int(proposal.get(field) or 0)) / (1 + handicap)
    index = max(range(2), key=lambda i: value(mapped[i]))
    return index, int(mapped[index]["id"])
