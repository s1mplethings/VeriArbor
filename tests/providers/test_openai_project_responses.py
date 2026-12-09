"""Offline requests through the installed OpenAI adapter and its real ledger."""

from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
import json
from threading import Barrier, Event
from types import SimpleNamespace

import pytest

from cgkn.cli import main
from cgkn.providers import budget, openai_agent as agent
from cgkn.state import FileRunStore
from cgkn.state.project_evidence import record_agent_work


@pytest.fixture
def project(tmp_path, monkeypatch, capsys):
    config = tmp_path / 'project.json'
    config.write_text(json.dumps({
        'project_id': 'sample', 'run_id': 'first', 'run_root': 'run', 'root_goal': 'Build a reader',
        'requirements': {'R1': {'description': 'Preserve empty rows', 'must': True}},
        'inputs_and_workspace': {'workspace': '.'},
        'resource_and_effect_limits': {'max_output_bytes': 4096},
    }), encoding='utf-8')
    assert main(['start', '--config', str(config)]) == 0
    capsys.readouterr()
    ledger = tmp_path / 'budget.json'
    for variable, value in {
        'LEDGER': str(ledger), 'MAX_API_CALLS': '12', 'MAX_INPUT_TOKENS': '100000',
        'MAX_OUTPUT_TOKENS': '10000', 'MAX_ESTIMATED_COST': '0.2',
        'INPUT_COST_PER_MILLION': '0.5', 'OUTPUT_COST_PER_MILLION': '1.8',
    }.items():
        monkeypatch.setenv('CGKN_PROVIDER_BUDGET_' + variable if variable == 'LEDGER'
                           else 'CGKN_PROVIDER_' + variable, value)
    evidence = tmp_path / 'wire'
    evidence.mkdir()
    store = FileRunStore(tmp_path / 'run' / 'store')

    def record(kind, key, summary=None, **fields):
        if kind == 'work':
            fields = {'goal_refs': ['root'], **fields}
        else:
            fields['summary'] = summary
        return record_agent_work(store, 'sample', 'first', tmp_path, {
            'kind': kind, 'id': key, **fields,
        })

    args = SimpleNamespace(project='sample', config=config, focus=['work:read'], full=False,
                           resources=False, model='test-model', max_output=256, reasoning='low',
                           subagents=None, cached_input_rate=None, evidence_dir=evidence)
    return args, record, ledger


def stub_http(monkeypatch, respond):
    posts = []

    def open_request(request, timeout):
        if request.full_url.endswith('/models'):
            result = {'data': [{'id': 'test-model'}]}
        else:
            assert request.full_url.endswith('/responses') and request.get_method() == 'POST'
            posts.append(request.data)
            result = respond(json.loads(request.data))
        response = BytesIO(json.dumps(result).encode('utf-8'))
        response.status = 200
        response.headers = {'x-request-id': 'req-fixture'}
        return response

    monkeypatch.setattr(agent, 'build_opener', lambda _: SimpleNamespace(open=open_request))
    return posts


def completed(*items):
    return {'id': 'resp-fixture', 'status': 'completed', 'model': 'test-model', 'output': list(items),
            'usage': {'input_tokens': 100, 'output_tokens': 25,
                      'input_tokens_details': {'cached_tokens': 20},
                      'output_tokens_details': {'reasoning_tokens': 10}}}


def test_real_wire_replaces_state_and_keeps_original_evidence(project, monkeypatch, capsys):
    args, record, ledger = project
    record('capability', 'reader', 'Read data', ports={'rows': {'version': 2}})
    record('capability', 'publisher', 'PUBLISHER_PRIVATE_MARKER')
    record('feedback', 'published', 'UNRELATED_FAILURE', capability_refs=['publisher'], goal_refs=['root'])
    record('feedback', 'edge', 'Preserve trailing delimiter', capability_refs=['reader'])
    retired = record('feedback', 'reported', 'RESOLVED_PEER_FAILURE', capability_refs=['reader'])
    record('work', 'read', capability_refs=['reader'], goal_refs=['root'])
    prior = record('feedback', 'read-state', 'OLD_STATE', status='blocked', reason='OLD_FAILED_DETAIL',
                   capability_refs=['reader'], goal_refs=['root'])
    record('work', 'other', status='done', capability_refs=['publisher'])
    posts = stub_http(monkeypatch, lambda body: completed())
    first = agent.responses('credential-fixture', args, 'Read current work')
    assert b'OLD_FAILED_DETAIL' in posts[-1]
    assert b'RESOLVED_PEER_FAILURE' in posts[-1]
    assert b'PUBLISHER_PRIVATE_MARKER' not in posts[-1]
    record('work', 'read', status='ready', capability_refs=['reader'])
    record('feedback', 'read-state', 'New parser is ready', status='ready')
    record('feedback', 'reported', 'RESOLVED_PEER_FAILURE', status='done')
    current = agent.responses('credential-fixture', args, 'Check the current parser')
    sent = posts[-1]
    for old in (b'OLD_STATE', b'OLD_FAILED_DETAIL', b'ENDED_WORK', b'UNRELATED_FAILURE',
                b'RESOLVED_PEER_FAILURE', b'previous_response_id'):
        assert old not in sent
    assert b'New parser is ready' in sent and b'Preserve trailing delimiter' in sent
    assert b'Preserve empty rows' in sent and b'max_output_bytes' in sent
    assert first['request_sha256'] != current['request_sha256']
    assert (args.evidence_dir / f"{current['ledger_call_id']}.request.json").read_bytes() == sent
    journal = json.loads(ledger.read_bytes())
    assert journal['calls'][-1]['request_identity'] == current['request_sha256']
    assert journal['calls'][-1]['actual_model'] == 'test-model'

    assert main(['status', '--config', str(args.config), '--full', '--evidence',
                 prior['path'], prior['sha256']]) == 0
    original = capsys.readouterr().out
    assert 'OLD_FAILED_DETAIL' in original
    assert main(['status', '--config', str(args.config), '--full', '--evidence',
                 retired['path'], retired['sha256']]) == 0
    assert 'RESOLVED_PEER_FAILURE' in capsys.readouterr().out
    agent.responses('credential-fixture', args, 'Recheck this counterexample: ' + original)
    assert b'OLD_FAILED_DETAIL' in posts[-1]
    args.focus, args.full = [], True
    agent.responses('credential-fixture', args, 'Inspect cross-capability constraints')
    assert b'PUBLISHER_PRIVATE_MARKER' in posts[-1] and b'ENDED_WORK' not in posts[-1]


def test_tool_items_stay_only_inside_active_decision(project, monkeypatch):
    args, record, _ = project
    record('work', 'read')
    hidden = {'type': 'reasoning', 'id': 'rs_1', 'encrypted_content': 'OPAQUE_CIPHERTEXT', 'summary': []}

    def call(call_id, name):
        return {'type': 'function_call', 'call_id': call_id, 'name': name,
                'arguments': '{"case":"empty"}', 'status': 'completed'}

    output = iter([completed(hidden, call('first', 'read'), call('second', 'read')),
                   completed(call('third', 'read')), completed(), completed()])
    posts = stub_http(monkeypatch, lambda body: next(output))
    tool = {'type': 'function', 'name': 'read', 'parameters': {
        'type': 'object', 'properties': {'case': {'type': 'string'}}, 'required': ['case'],
    }}
    key = 'credential-fixture'
    first = agent.prepare_responses(args, 'Read cases', instructions='Use authorized cases', tools=[tool])
    result = agent.send_bounded_response(key, args, first)
    assert agent.response_function_calls(first, result) == [
        ('first', 'read', {'case': 'empty'}), ('second', 'read', {'case': 'empty'})]
    with pytest.raises(ValueError, match='exactly one output'):
        agent.continue_responses(first, result, {'first': 'value'})
    with pytest.raises(ValueError, match='does not match'):
        agent.continue_responses({**first, 'input': 'Different Work'}, result, {})
    record('feedback', 'source-update', 'New state while tools are active', goal_refs=['root'])
    second = agent.continue_responses(first, result, {'first': 'OLD_TOOL_RESULT', 'second': ['empty']})
    result = agent.send_bounded_response(key, args, second)
    third = agent.continue_responses(second, result, {'third': {'ok': True}})
    terminal = agent.send_bounded_response(key, args, third)
    assert agent.response_function_calls(third, terminal) == []
    wire = json.loads(posts[-1])
    assert wire['input'][0]['content'] == first['input']
    assert wire['instructions'] == first['instructions']
    assert wire['input'][1] == hidden
    assert [row['call_id'] for row in wire['input'] if row.get('type') == 'function_call_output'] == [
        'first', 'second', 'third']
    agent.responses(key, args, 'Decide after recording findings')
    assert b'New state while tools are active' in posts[-1]
    assert not any(marker in posts[-1] for marker in [b'OLD_TOOL_RESULT', b'OPAQUE_CIPHERTEXT',
                                                       b'previous_response_id', b'Investigate'])


def test_response_goal_binding_stays_independent_of_focus(project, monkeypatch):
    args, record, _ = project
    record('capability', 'reader', 'Read records')
    record('capability', 'private', 'OUTSIDE_CURRENT_FOCUS')
    record('work', 'read', capability_refs=['reader'])
    record('goal', 'edge-cases', 'Cover delimiters', parent='root', status='open')
    record('goal', 'empty-rows', 'First gap', parent='edge-cases', status='open')
    record('goal', 'outside', 'AN_UNRELATED_GOAL', parent='edge-cases', capability_refs=['private'])
    args.goal = 'empty-rows'
    posts = stub_http(monkeypatch, lambda body: completed())
    agent.responses('credential-fixture', args, 'Inspect one reader approach')
    first = json.loads(json.loads(posts[-1])['input'])
    assert first['project'] == 'sample' and first['run'] == 'first'
    assert first['scope'] == ['work:read']
    assert set(first['current_context']['goals']) == {'root'}
    assert first['current_context']['requirements']['R1']['must'] is True
    binding = first['goal_binding']
    assert binding['id'] == 'empty-rows'
    assert [row['id'] for row in binding['lineage']] == ['empty-rows', 'edge-cases', 'root']
    assert binding['lineage'][-1]['goal'] == 'Build a reader'
    assert binding['lineage'][0]['agent_update']['summary'] == 'First gap'
    assert b'OUTSIDE_CURRENT_FOCUS' not in posts[-1] and b'AN_UNRELATED_GOAL' not in posts[-1]
    record('goal', 'empty-rows', 'Revised gap', parent='edge-cases', status='blocked')
    args.focus = []
    next_decision = json.loads(agent.prepare_responses(args, 'Inspect revised scope')['input'])
    assert next_decision['scope'] == []
    assert next_decision['goal_binding']['lineage'][0]['agent_update']['summary'] == 'Revised gap'
    assert next_decision['goal_binding']['lineage'][0]['agent_update']['status'] == 'blocked'


def test_bound_responses_sends_current_port_and_counterexample_on_exact_wire(project, monkeypatch):
    from veriarbor.onboarding import PROJECT_WORK_INSTRUCTIONS

    args, record, _ = project
    (args.config.parent / 'reader.py').write_text('def read(rows): return rows\n', encoding='utf-8')
    record('capability', 'reader', 'Read data', revision='v1', entrypoint='reader.py',
           ports={'rows': {'output': 'verbatim'}}, reason='EXTENSIVE_OLD_RESEARCH')
    record('capability', 'unrelated', 'UNRELATED_RESEARCH')
    record('feedback', 'empty', 'Do not remove empty rows', capability_refs=['reader'],
           applies_to={'reader': 'v1'}, decision_relevant=True, status='done')
    record('work', 'read', capability_refs=['reader'])
    args.goal = 'root'
    posts = stub_http(monkeypatch, lambda body: completed())
    agent.responses('credential-fixture', args, 'Read the selected data')
    body = json.loads(posts[-1])
    context = json.loads(body['input'])
    state = context['current_context']
    assert body['instructions'] == PROJECT_WORK_INSTRUCTIONS
    assert state['requirements']['R1']['must']
    assert state['nodes']['reader']['agent_update']['ports'] == {'rows': {'output': 'verbatim'}}
    assert state['nodes']['reader']['implementation_state'] == 'digest_verified'
    assert state['feedback']['empty']['applies_to'] == {'reader': 'v1'}
    assert all(marker not in posts[-1] for marker in (b'EXTENSIVE_OLD_RESEARCH', b'UNRELATED_RESEARCH'))


def test_invalid_response_goal_binding_fails_before_network(project, monkeypatch):
    args, record, ledger = project
    record('work', 'read')
    record('goal', 'retired', 'Obsolete direction', parent='root', status='retired')
    with pytest.raises(ValueError, match='PROJECT_UNKNOWN_PARENT'):
        record('goal', 'descendant', 'Dependent direction', parent='retired', status='open')

    def unexpected_inventory(_key):
        pytest.fail('Invalid binding reached model inventory')

    monkeypatch.setattr(agent, 'models', unexpected_inventory)
    for goal, message in [('missing', 'UNKNOWN_CONTEXT_FOCUS'), ('retired', 'active goal'),
                          ('goal:root', 'bare goal ID')]:
        args.goal = goal
        with pytest.raises(ValueError, match=message):
            agent.responses('credential-fixture', args, 'Invalid delegation')
    assert not ledger.exists()


def test_concurrent_peer_scopes_and_unknown_budget(project, monkeypatch):
    args, record, ledger = project
    record('capability', 'a', 'PEER_A')
    record('capability', 'b', 'PEER_B')
    record('work', 'read', goal_refs=[], capability_refs=['a'])
    record('work', 'check', goal_refs=[], capability_refs=['b'])
    other = SimpleNamespace(**{**vars(args), 'focus': ['work:check']})
    monkeypatch.setenv('CGKN_PROVIDER_MAX_API_CALLS', '2')
    started = Barrier(3, timeout=10)
    release = Event()

    def overlap(body):
        started.wait()
        assert release.wait(10)
        if 'PEER_A' in body['input']:
            raise TimeoutError('unconfirmed')
        return completed()

    posts = stub_http(monkeypatch, overlap)
    with ThreadPoolExecutor(max_workers=2) as pool:
        a = pool.submit(agent.responses, 'credential-fixture', args, 'Read')
        b = pool.submit(agent.responses, 'credential-fixture', other, 'Check')
        try:
            started.wait()
            with pytest.raises(budget.ProviderBudgetExhausted):
                agent.responses('credential-fixture', args, 'Do another action')
        finally:
            release.set()
        with pytest.raises(TimeoutError):
            a.result()
        assert b.result()['http_status'] == 200
    assert len(posts) == 2
    assert all((b'PEER_A' in wire) != (b'PEER_B' in wire) for wire in posts)
    journal = json.loads(ledger.read_bytes())
    unknown = next(row for row in journal['calls'] if row['status'] == 'INTERRUPTED_UNKNOWN')
    assert unknown['estimated_cost'] == 'PRICE_NOT_AVAILABLE'
    assert journal['totals']['input_tokens'] == unknown['reserved_input_tokens'] + 100


def test_failure_and_cancel_are_kept(project, monkeypatch):
    args, record, ledger = project
    record('work', 'read')
    stub_http(monkeypatch, lambda body: {**completed(), 'status': 'incomplete'})
    assert agent.responses('credential-fixture', args, 'Fail with known usage')['result']['status'] == 'incomplete'

    def cancelled(_):
        raise KeyboardInterrupt

    monkeypatch.setattr(budget, 'mark_request_started', cancelled)
    with pytest.raises(KeyboardInterrupt):
        agent.responses('credential-fixture', args, 'Cancelled before sending')
    calls = json.loads(ledger.read_bytes())['calls']
    assert [row['status'] for row in calls] == ['FAILED', 'CANCELLED_BEFORE_SEND']
    assert calls[0]['input_tokens'] == 100
