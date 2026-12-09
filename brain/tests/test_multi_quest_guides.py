import asyncio
from types import SimpleNamespace
from dofus_brain.server import Hub
from dofus_brain.world.goal_runner import AgentGoalRun
from dofus_brain.world.orchestrator import LocalWorldOrchestrator


def test_combined_success_prepares_all_quests_once_and_preserves_current_guide():
    async def scenario():
        hub = object.__new__(Hub)
        hub.loop = asyncio.get_running_loop()
        hub._multi_quest_guide_tasks = {}
        hub.account_manager = SimpleNamespace(active_account_id=0)
        run = AgentGoalRun(0, 'two successes', job_kind='questing')
        run.job_spec['guide_context'] = {'quest_id': 99}
        hub._agent_goals = {0: run}
        hub._agent_goal_store = SimpleNamespace(save=lambda run: None)
        hub.agent_goal_payload = lambda account_id: {}
        hub.broadcast = lambda *args: None
        seen = []
        async def prepare(account, goal, quest_id, name, *, select):
            seen.append((quest_id, select))
            goal.job_spec['prepared_quest_guides'][str(quest_id)] = {'preparation_version': 1}
            return True
        hub._prepare_quest_guide = prepare
        progress = {'quests': [{'nodes': [
            {'id': 'quest:11', 'label': 'First', 'kind': 'quest', 'status': 'planned'},
            {'id': 'quest:12', 'label': 'Second', 'kind': 'quest', 'status': 'doing'},
            {'id': 'quest:11', 'label': 'First', 'kind': 'quest', 'status': 'planned'},
            {'id': 'quest:13', 'label': 'Done', 'kind': 'quest', 'status': 'done'}]}],
            'actions': [{'quest_id': 12, 'route_rank': 1}, {'quest_id': 11, 'route_rank': 2}]}
        hub._schedule_multi_quest_guide_preparation(0, run, progress)
        await hub._multi_quest_guide_tasks[0]
        assert seen == [(12, False), (11, False)]
        assert run.job_spec['guide_context'] == {'quest_id': 99}
        prep = run.job_spec['multi_quest_guide_preparation']
        assert (prep['state'], prep['total'], prep['prepared'], prep['current']) == ('ready', 2, 2, None)
        assert all(item['checked'] for item in prep['quests'])
        hub._schedule_multi_quest_guide_preparation(0, run, progress)
        assert seen == [(12, False), (11, False)]
    asyncio.run(scenario())


def test_compact_model_context_keeps_combined_guide_preparation():
    context = LocalWorldOrchestrator._compact_retry_context({}, {
        'planned_quest_guides': [
            {'quest_id': 1, 'name': 'First', 'available': True, 'preparation': {'items': ['wheat']}},
            {'quest_id': 2, 'name': 'Second', 'available': False},
        ],
        'guide_preparation': {'state': 'preparing', 'prepared': 1, 'total': 2},
    })
    assert [item['quest_id'] for item in context['planned_quest_guides']] == [1, 2]
    assert context['planned_quest_guides'][0]['preparation'] == {'items': ['wheat']}
    assert context['guide_preparation']['prepared'] == 1
