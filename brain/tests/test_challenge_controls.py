import numpy as np

from dofus_brain.ocr.backends import OcrLine
from dofus_brain.perception.challenge_controls import choice_controls, choose_card, reward_control


def test_challenge_selection_prefers_statue_when_the_opener_can_shoot_from_placement():
    controls = {"cards": [{"bonus": 95}, {"bonus": 100}]}
    proposals = [{"id": 17, "name": "Intouchable", "drop_bonus": 95},
                 {"id": 2, "name": "Statue", "drop_bonus": 100}]
    assert choose_card(controls, proposals, "drop", standing_coverage=4, enemy_count=5,
                       enemy_can_reach=True) == (1, 2)
    assert choose_card(controls, proposals, "drop", standing_coverage=0, enemy_count=5) == (0, 17)


def test_random_challenge_control_uses_panel_label():
    from dofus_brain.perception.challenge_controls import random_challenge_control
    from dofus_brain.ocr.backends import OcrLine

    lines = [OcrLine("CHALLENGES", (20, 20, 150, 40)),
             OcrLine("Aléatoire", (65, 100, 145, 122))]
    assert random_challenge_control(lines) == (105, 111)
    assert random_challenge_control(lines[1:]) is None


def test_live_challenge_cards_are_sorted_and_matched_to_protocol_bonuses():
    lines = [OcrLine("CHOISIR UN CHALLENGE", (130, 318, 385, 339)),
             OcrLine("Bonus 170%", (274, 414, 402, 440)),
             OcrLine("Bonus 135%", (110, 415, 238, 436)),
             OcrLine("VALIDER", (211, 479, 298, 496))]
    controls = choice_controls(lines)
    assert [c["bonus"] for c in controls["cards"]] == [135, 170]
    proposals = [{"id": 8, "name": "Nomade", "drop_bonus": 135},
                 {"id": 974, "name": "Doume", "drop_bonus": 170}]
    assert choose_card(controls, proposals, "drop") == (0, 8)
    proposals[1]["name"] = "Prudent"
    assert choose_card(controls, proposals, "drop") == (1, 974)
    proposals[1]["drop_bonus"] = 171
    assert choose_card(controls, proposals, "drop") is None


def test_reward_toggle_uses_observed_gold_highlight():
    image = np.zeros((500, 500, 3), dtype=np.uint8)
    line = OcrLine("RÉCOMPENSES", (87, 318, 241, 339))
    image[345:370, 200:230] = (230, 210, 30)
    assert reward_control([line], image)["selected"] == "drop"
    image[:] = 0
    image[345:370, 90:125] = (230, 210, 30)
    assert reward_control([line], image)["selected"] == "xp"
    image[:] = 0
    assert reward_control([line], image) is None
