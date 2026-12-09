from types import SimpleNamespace

from dofus_brain.perception.interactive_menu import match_skill_menu


def test_menu_matches_only_unique_live_skills_and_ignores_unrelated_text():
    skills = [{"skill_id": 316, "name": "Regarder vers l'île de Moon"},
              {"skill_id": 314, "name": "Regarder vers l'île de Grobe"},
              {"skill_id": 312, "name": "Regarder vers Sufokia"},
              {"skill_id": 311, "name": "Regarder vers Astrub"}]
    lines = [SimpleNamespace(text=text) for text in (
        "Regarder vers l’île de Moon", "Regarder vers l’île de Grobe",
        "Regarder vers Sufokia", "Regarder vers Astrub", "Utiliser la longue-vue")]
    assert [item["skill_id"] for item in match_skill_menu(lines, skills)] == [316, 314, 312, 311]
    assert 316 not in [item["skill_id"] for item in match_skill_menu(lines + [lines[0]], skills)]


def test_menu_does_not_invent_a_skill_for_unrelated_ocr():
    assert not match_skill_menu([SimpleNamespace(text="Bonjour aventurier")],
                                [{"skill_id": 1, "name": "Ouvrir la porte"}])
