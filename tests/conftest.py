import pytest
from pathlib import Path
from veriarbor.governance import LegacyPolicy, legacy_scope


@pytest.fixture(autouse=True)
def explicit_historical_skill_policy(request):
    if request.path.name!='test_capability_skills.py':
        yield
        return
    events=[]
    with legacy_scope(LegacyPolicy(True,('unit.test_capability_skills',)),
            caller='unit.test_capability_skills',reason='Replay pre-authority Skill policy fixtures',event_sink=events.append):
        yield


@pytest.fixture(autouse=True)
def explicit_historical_runtime_policy(request):
    relative = request.path.relative_to(Path(__file__).parent).as_posix()
    historical = relative in {
        'project_agent/test_capability_gates_skills.py',
        'project_agent/test_project_agent.py',
    } or (relative == 'runtime/test_node_execution_authority.py'
          and request.node.name == 'test_goal_acceptance_rejects_receiptless_and_legacy_reopen')
    if historical:
        with legacy_scope(LegacyPolicy(True, (relative,)), caller=relative,
                          reason='Replay the explicitly historical fixture', event_sink=lambda _: None):
            yield
    else:
        yield
