from dofus_brain.ocr.backends import OcrLine
from dofus_brain.world.reconnect_prompt import fight_rejoin_yes


def line(text, box=(0, 0, 20, 10)):
    return OcrLine(text, box)


def test_rejoin_requires_dialogue_and_unique_yes_button():
    lines = [line("Reprendre le combat"), line("Vous avez été déconnecté."), line("OUI", (20, 40, 60, 60))]
    assert fight_rejoin_yes(lines) == (40, 50)
    assert fight_rejoin_yes(lines[1:]) is None
    assert fight_rejoin_yes(lines + [line("Oui")]) is None
    assert fight_rejoin_yes([line("Reprendre le combat"), line("OUI")]) is None
