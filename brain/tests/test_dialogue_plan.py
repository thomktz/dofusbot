from dofus_brain.world.dialogue_plan import DialoguePlanStore


def test_declared_turn_requires_exact_quest_npc_question_and_visible_reply(tmp_path):
    store = DialoguePlanStore(tmp_path / "dialogue-turns.json")
    dialog = {
        "npc_id": 2892,
        "current": {"message_id": 20781, "options": [
            {"reply_id": 24899, "text": "Demander où trouver Ternette."},
            {"reply_id": 24900, "text": "Partir."},
        ]},
    }
    assert store.choose(quest_id=1631, dialog=dialog).reply_id == 24899
    assert store.choose(quest_id=9999, dialog=dialog) is None
    dialog["current"]["options"] = [{"reply_id": 24900, "text": "Partir."}]
    assert store.choose(quest_id=1631, dialog=dialog) is None
