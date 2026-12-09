import asyncio

from dofus_brain.llm.base import LLMClient, LLMResponse
from dofus_brain.llm.coordinator import SharedLLMCoordinator
from dofus_brain.world.orchestrator import LocalWorldOrchestrator
from dofus_brain.world.state import WorldState


class RecordingLLM(LLMClient):
    backend = "recording"

    def __init__(self):
        super().__init__("one-model")
        self.prompts = []

    async def _chat(self, messages, images, json_mode, schema, max_tokens):
        self.prompts.append(messages[-1]["content"])
        await asyncio.sleep(0)
        return LLMResponse('{"action":"observe_world","args":{}}')


def test_one_shared_model_scopes_each_queued_account_prompt() -> None:
    async def run():
        llm = RecordingLLM()
        coordinator = SharedLLMCoordinator(llm)
        await asyncio.gather(
            coordinator.chat_json(101, "State: first", schema={"type": "object"}),
            coordinator.chat_json(202, "State: second", schema={"type": "object"}),
        )
        return coordinator, llm

    coordinator, llm = asyncio.run(run())
    assert len(llm.prompts) == 2
    assert "scope: 101" in llm.prompts[0]
    assert "scope: 202" in llm.prompts[1]
    assert coordinator.status.to_json()["completed"] == 2
    assert coordinator.status.to_json()["active_account_id"] is None


def test_model_activity_stays_with_active_account_when_queued_request_is_cancelled() -> None:
    async def run():
        started = asyncio.Event()
        finish = asyncio.Event()
        updates = []

        class HeldLLM(RecordingLLM):
            async def _chat(self, messages, images, json_mode, schema, max_tokens):
                started.set()
                await finish.wait()
                return await super()._chat(messages, images, json_mode, schema, max_tokens)

        coordinator = SharedLLMCoordinator(HeldLLM(), lambda account: updates.append(
            (account, coordinator.status.active_account_id)))
        first = asyncio.create_task(coordinator.chat_json(101, "first"))
        await started.wait()
        queued = asyncio.create_task(coordinator.chat_json(202, "second"))
        await asyncio.sleep(0)
        assert coordinator.status.queued == 1
        queued.cancel()
        await asyncio.gather(queued, return_exceptions=True)
        assert coordinator.status.active_account_id == 101
        assert coordinator.status.queued == 0
        finish.set()
        await first
        assert updates == [(101, 101), (101, None)]

    asyncio.run(run())


def test_world_planner_uses_shared_model_with_its_own_account_scope() -> None:
    async def run():
        llm = RecordingLLM()
        coordinator = SharedLLMCoordinator(llm)
        state = WorldState.empty()
        await LocalWorldOrchestrator(coordinator, account_id=77).propose(state, "observe")
        return llm

    llm = asyncio.run(run())
    assert "scope: 77" in llm.prompts[0]


def test_planner_retries_invalid_actions_with_compact_live_context_and_guide():
    from dofus_brain.world.state import Actor

    class MalformedThenValid(RecordingLLM):
        def __init__(self):
            super().__init__()
            self.retries = 1

        async def _chat(self, messages, images, json_mode, schema, max_tokens):
            self.prompts.append(messages[-1]['content'])
            if len(self.prompts) <= 2:
                return LLMResponse('{}', raw={'done_reason': 'stop'})
            return LLMResponse('{"action":"talk_to_npc","args":{"entity_id":-7}}')

    async def run():
        llm = MalformedThenValid()
        state = WorldState.empty()
        state.map_id = 42
        state.actors[-7] = Actor(-7, 'npc', name='Lykhen Lesurviven', cell=329, metadata={'npc_id': 123})
        state.quests = {'active': [{'quest_id': 1634, 'name': 'Espoirs et tragédies', 'objectives': [
            {'objective_id': 1, 'reached': True, 'description': 'Return to Fécaline'},
            {'objective_id': 2, 'reached': False, 'description': 'Find Lykhen', 'map_id': 42}]}]}
        guide = {'loaded_quest_guide': {'guide': {'sections': ['Lykhen Lesurviven: challenge his story.']}}}
        intent, _, _ = await LocalWorldOrchestrator(llm).propose(state, 'Complete quests', guide)
        assert intent.action == 'talk_to_npc' and intent.args['entity_id'] == -7
        assert len(llm.prompts) == 3
        assert 'challenge his story' in llm.prompts[-1]
        assert 'Return to Fécaline' not in llm.prompts[-1]
    asyncio.run(run())


def test_preparation_prompt_includes_guide_named_equipment_beyond_inventory_limit():
    async def run():
        llm = RecordingLLM()
        state = WorldState.empty()
        state.inventory = {"observed": True, "objects": [
            {"uid": n, "gid": n, "name": f"A item {n:02}", "position": 63, "quantity": 1}
            for n in range(1, 31)
        ] + [{"uid": 99, "gid": 30832, "name": "Couteau de chasse de Berb Nhin", "position": 63, "quantity": 1}]}
        guide = {"loaded_quest_guide": {"guide": {"sections": [
            "Équiper le Couteau de chasse de Berb Nhin pour obtenir la Viande Intangible."]}}}
        await LocalWorldOrchestrator(llm).propose(state, "Prepare the recipe", guide)
        assert 'Couteau de chasse de Berb Nhin' in llm.prompts[0]
        assert '99' in llm.prompts[0]
    asyncio.run(run())


def test_compact_preparation_prompt_explains_delegated_hunt_and_keeps_sources():
    async def run():
        model = RecordingLLM()
        knowledge = {"loaded_quest_guide": {"guide": {"sections": ["Long guide " * 1000]}},
                     "quest_preparation_phase": {"requirements": [{"resource": "Meat"}]},
                     "observed_ingredient_sources": [{"resource": "Meat", "monster_count": 2}]}
        await LocalWorldOrchestrator(model).propose(WorldState.empty(), "Prepare recipe", knowledge)
        prompt = model.prompts[0]
        assert "Fight monsters until a required item drops" in prompt
        assert '"monster"' in prompt and '"required"' in prompt
        assert '"monster_count":2' in prompt
    asyncio.run(run())


def test_planner_retries_if_model_uses_equipped_sword_uid_for_knife():
    class WrongThenRight(RecordingLLM):
        async def _chat(self, messages, images, json_mode, schema, max_tokens):
            self.prompts.append(messages[-1]['content'])
            uid = 1 if len(self.prompts) == 1 else 2
            return LLMResponse('{"action":"equip_inventory_item","args":{"object_uid":%d,"position":"Weapon"}}' % uid)
    async def run():
        model = WrongThenRight()
        state = WorldState.empty()
        state.inventory = {"objects": [{"uid": 1, "gid": 10, "name": "Sword", "position": 1, "container": "equipped"},
                                       {"uid": 2, "gid": 11, "name": "Knife", "position": 63, "container": "bag"}]}
        intent, _, _ = await LocalWorldOrchestrator(model).propose(state, "Equip Knife", {})
        assert intent.args == {"object_uid": 2, "position": 1}
        assert "not an item in the live bag" in model.prompts[-1]
    asyncio.run(run())
