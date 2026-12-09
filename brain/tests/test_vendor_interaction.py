import asyncio
from types import SimpleNamespace

import pytest

from dofus_brain.perception.npc_menu import MenuOption, NpcMenuReader
from dofus_brain.server import Hub
from dofus_brain.world import Actor
from dofus_brain.world.goal_runner import AgentGoalRun
from dofus_brain.world.vendor_interaction import eligible_vendor_replies, initial_vendor_mode


def test_vendor_uses_parler_unless_the_item_is_known_at_that_shop():
    item = {"sources": [{"kind": "observed_shop", "offers": [
        {"observed_locations": [{"npc_id": 5, "map_id": 99}]}]}]}
    assert initial_vendor_mode(item, 5, 99, "", True) == "shop"
    assert initial_vendor_mode(item, 5, 100, "Acheter du lait", True) == "talk"
    assert initial_vendor_mode(item, 6, 99, "Acheter du lait", True) == "talk"
    assert initial_vendor_mode({}, 6, 99, "Choisir Acheter/Vendre", True) == "shop"


def test_vendor_reply_candidates_drop_retries_and_unrelated_or_unpriced_purchases():
    options = [
        {"reply_id": 1, "text": "Commander une bière"},
        {"reply_id": 2, "text": "Acheter du lait"},
        {"reply_id": 3, "text": "Demander quels produits sont disponibles"},
        {"reply_id": 4, "text": "Acheter du lait pour 5 kamas"},
        {"reply_id": 5, "text": "Acheter du lait pour 10 kamas"},
    ]
    assert [row["reply_id"] for row in eligible_vendor_replies(options, [3], "lait", 1, 5)] == [4]


@pytest.mark.parametrize("review", [False, True])
def test_vendor_menu_uses_exact_ocr_row_and_reviews_only_the_fallback(monkeypatch, review):
    async def scenario():
        hub = object.__new__(Hub)
        run = AgentGoalRun(0, "Obtain milk")
        vendor = {"resource": "Milk", "item_id": 82, "npc_id": 5, "npc_name": "Merchant",
                  "target_quantity": 1, "talk_failure": "Parler offered beer"}
        run.job_spec["vendor_acquisition"] = vendor
        hub._agent_goals = {0: run}
        hub._active_profile_id = "cra1"
        hub.account_manager = SimpleNamespace(active_account_id=0)
        hub._selected_result = lambda: {"map_id": 30}
        hub._profile_processes = {}
        hub.agent = SimpleNamespace(ctl=SimpleNamespace(capture=lambda: SimpleNamespace(image=None, scale=1)),
                                    perceiver=SimpleNamespace(ocr=None))
        hub._allowed_ocr_image = lambda frame: frame.image
        hub._agent_llm_busy = set()
        hub.broadcast = lambda *args: None
        hub.agent_goal_payload = lambda account: {}
        calls = []

        def menu(*args):
            calls.append("ocr")
            return [MenuOption("Merchant", 75, 35), MenuOption("Parler", 81, 60),
                    MenuOption("Acheter/Vendre", 90, 85)]

        async def decide(account, prompt, **kwargs):
            calls.append("model")
            assert "Parler offered beer" in prompt and "Acheter/Vendre" in prompt
            return SimpleNamespace(data={"action": "replan", "alternative_index": 0,
                                         "observation": "The shop is visible", "next_step": "Open it"})

        async def click(x, y, reason):
            calls.append((x, y))

        monkeypatch.setattr(NpcMenuReader, "read", menu)
        hub._llm_coordinator = SimpleNamespace(chat_json=decide)
        hub.click_point = click
        await hub._select_native_npc_talk(Actor(-8, "npc", "Merchant"), 30, (70, 30),
                                          shop=True, vendor_review=vendor if review else None)
        assert calls == (["ocr", "model", "ocr", (90, 85)] if review else ["ocr", (90, 85)])

    asyncio.run(scenario())
