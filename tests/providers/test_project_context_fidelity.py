"""Observe fidelity on the ordinary CLI, Store, and final Responses wire."""

from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
import json
from threading import Barrier

import pytest

from cgkn.cli import main
from cgkn.providers import openai_agent as agent
from tests.providers.test_openai_project_responses import completed, project, stub_http


def current_request(args, posts, task='Use the current facts'):
    agent.responses('fixture-credential', args, task)
    return json.loads(json.loads(posts[-1])['input'])['current_context']


def test_exact_duplicates_and_peer_work_prose_are_absent_and_distinct_scopes_remain(project, monkeypatch):
    args, record, _ = project
    config = json.loads(args.config.read_bytes())
    link = {'path': 'proof.md', 'sha256': 'a' * 64, 'feedback_link': True, 'task_refs': ['reader']}
    narrow = {**link, 'requirement_refs': ['R1']}
    config['context_documents'] = [link, link, narrow]
    args.config.write_text(json.dumps(config), encoding='utf-8')
    record('capability', 'source', 'Existing validated reader input', revision='source@2')
    record('capability', 'reader', 'CAPABILITY_SUMMARY_TOKEN', depends_on=['source', 'source'])
    record('capability', 'publisher', 'Another existing capability')
    record('work', 'read', capability_refs=['reader', 'reader'], goal_refs=['root'])
    record('work', 'peer', status='in_progress', capability_refs=['source'])
    record('work', 'later', status='open', capability_refs=['source'])
    record('work', 'proof', status='done', capability_refs=['source'])
    record('work', 'other', status='in_progress', capability_refs=['publisher'])
    record('feedback', 'old-platform', 'Missing entries', capability_refs=['reader'], reason='Windows only')
    record('feedback', 'new-platform', 'Missing entries', capability_refs=['reader'], reason='Linux only')
    posts = stub_http(monkeypatch, lambda body: completed())
    state = current_request(args, posts)
    assert posts[-1].count(b'CAPABILITY_SUMMARY_TOKEN') == 1
    assert posts[-1].count(b'Build a reader') == 1
    assert state['nodes']['reader']['depends_on'] == ['source']
    assert state['recorded_results']['read']['capability_refs'] == ['reader']
    assert 'related_work' not in state
    assert all(marker not in posts[-1] for marker in (b'HISTORICAL_TOOL_TRACE', b'UNRELATED_WORK', b'UNSTARTED_BACKLOG'))
    assert [item.get('requirement_refs') for item in state['linked_materials']] == [None, ['R1']]
    assert {row['reason'] for row in state['feedback'].values()} == {'Windows only', 'Linux only'}


def test_revision_scoped_observation_remains_exact_and_old_failure_is_retrievable(project, monkeypatch, capsys):
    args, record, _ = project
    source = args.config.parent / 'experiment.json'
    source.write_text('{"correct":5,"samples":9,"delay_ms":17.5}', encoding='utf-8')
    evidence = {'path': source.name, 'sha256': sha256(source.read_bytes()).hexdigest()}
    observed = {'kind': 'observed', 'measurements': {'correct': 5, 'samples': 9, 'delay': {'value': 17.5, 'unit': 'ms'}},
                'conditions': ['Windows and UTF-8'], 'limitations': ['4 misses on empty rows'],
                'uncertainty': 'Generalization unverified', 'evidence': [evidence]}
    (source.parent / 'old.py').write_text('def read(): return []\n', encoding='utf-8')
    v1 = record('capability', 'reader', 'Version one', status='ready', revision='v1',
                ports={'old': {'id': 'OLD_PORT'}}, entrypoint='old.py')
    record('work', 'read', capability_refs=['reader'])
    old = record('feedback', 'failure', 'UNRESOLVED_V1', capability_refs=['reader'], applies_to={'reader': 'v1'})
    original = record('feedback', 'learning', 'Observed limits', capability_refs=['reader'], observation=observed)
    record('feedback', 'learning', 'Review this result before release')
    with pytest.raises(ValueError, match='DISTINCT_HYPOTHESIS_ID'):
        record('feedback', 'learning', 'Assume all cases pass', observation={'kind': 'hypothesis'})
    record('feedback', 'theory', 'Could work in other environments', capability_refs=['reader'],
           observation={'kind': 'hypothesis', 'uncertainty': 'No CPU run on Linux'})
    posts = stub_http(monkeypatch, lambda body: completed())
    first = current_request(args, posts)
    assert 'failure' in first['feedback']

    v2 = record('capability', 'reader', 'Candidate v2 is under review', revision='v2', base_ref=v1)
    after = current_request(args, posts)
    assert 'failure' not in after['feedback'] and b'OLD_PORT' not in posts[-1]
    assert 'status' not in after['nodes']['reader']['agent_update']
    tagged = after['feedback']['learning']
    assert tagged['observation'] == observed and tagged['observation_ref'] == original
    assert tagged['observation_summary'] == 'Observed limits'
    assert after['feedback']['theory']['observation']['kind'] == 'hypothesis'
    assert main(['status', '--config', str(args.config), '--full', '--evidence', old['path'], old['sha256']]) == 0
    assert 'UNRESOLVED_V1' in capsys.readouterr().out

    source.write_text('{"correct":8,"samples":9}', encoding='utf-8')
    archived = tagged['evidence_refs'][0]
    assert main(['status', '--config', str(args.config), '--full', '--evidence',
                 archived['path'], archived['sha256']]) == 0
    assert json.loads(capsys.readouterr().out)['correct'] == 5
    revised = {**observed, 'measurements': {'correct': 8, 'samples': 9}, 'limitations': ['1 empty row miss']}
    with pytest.raises(ValueError, match='EVIDENCE_CHANGED'):
        record('feedback', 'learning', 'New test', observation=revised)
    revised['evidence'] = [{**evidence, 'sha256': sha256(source.read_bytes()).hexdigest()}]
    record('feedback', 'learning', 'New test', observation=revised, applies_to={'reader': 'v2'})
    ready = record('capability', 'reader', 'Version two', ports={'rows': {'version': 2}},
                   status='ready', base_ref=v2)
    assert current_request(args, posts)['feedback']['learning']['observation'] == revised
    record('capability', 'reader', 'Compatibility moved to another component', status='retired', base_ref=ready)
    final = current_request(args, posts)
    assert final['nodes']['reader']['agent_update']['status'] == 'retired'
    assert 'ports' not in final['nodes']['reader']['agent_update'] and 'learning' not in final['feedback']
    retired = final['nodes']['reader']['agent_update']['ref']
    record('capability', 'reader', 'Restoration under investigation', base_ref=retired, status='open')
    assert 'ports' not in current_request(args, posts)['nodes']['reader']['agent_update']


def test_cited_revisions_reject_concurrent_stale_writes_and_allow_intentional_return(project, monkeypatch):
    args, record, _ = project
    prior = record('work', 'read', status='ready', base_ref=None)
    barrier = Barrier(2, timeout=10)

    def revise(status):
        barrier.wait()
        try:
            return record('work', 'read', status=status, base_ref=prior)
        except ValueError as error:
            assert 'PROJECT_WORK_BASE_CHANGED' in str(error)
            return None

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(revise, ('blocked', 'in_progress')))
    winners = [ref for ref in results if ref is not None]
    assert len(winners) == 1
    assert record('work', 'read', status=('blocked', 'in_progress')[results.index(winners[0])],
                  base_ref=prior) == winners[0]
    current = record('work', 'read', status='ready', base_ref=winners[0])
    assert current != prior
    assert record('work', 'read', status='ready', base_ref=current) == current
    posts = stub_http(monkeypatch, lambda body: completed())
    assert current_request(args, posts)['recorded_results']['read']['status'] == 'ready'


def test_relationships_and_implementation_revisions_are_committed_under_current_base(project):
    args, record, _ = project
    producer = args.config.parent / 'producer.py'
    producer.write_text('def convert(value): return int(value)\n', encoding='utf-8')
    ports = {'convert': {'input': 'str', 'output': 'int'}}
    a = record('capability', 'producer', 'Convert a reading', revision='v1',
               ports=ports, entrypoint=producer.name, status='ready')
    caller = record('capability', 'consumer', 'Consume the integer interface', depends_on=['producer'])
    with pytest.raises(ValueError, match='PROJECT_UNKNOWN_REFERENCE'):
        record('capability', 'bad', 'Invalid dependency', depends_on=['outside-project'])
    with pytest.raises(ValueError, match='PROJECT_STRUCTURE_CYCLE'):
        record('capability', 'producer', 'Cycle', depends_on=['consumer'], base_ref=a)
    with pytest.raises(ValueError, match='PROJECT_STRUCTURE_STILL_REFERENCED'):
        record('capability', 'producer', 'Retire a provider', status='retired', base_ref=a)
    with pytest.raises(ValueError, match='PROJECT_STRUCTURE_BASE_REQUIRED'):
        record('capability', 'consumer', 'Remove dependency from stale work', depends_on=[])

    from cgkn.application.agent_context import project_decision_context

    marker = record('feedback', 'previous', 'Initial result', applies_to={'producer': 'v1'})
    assert marker
    producer.write_text('def convert(value): return int(value.strip())\n', encoding='utf-8')
    view = project_decision_context(args.config, focus=['node:consumer'])['state']
    assert view['nodes']['producer']['implementation_state'] == 'implementation_changed'
    assert 'previous' not in view['feedback']
    with pytest.raises(ValueError, match='PROJECT_CAPABILITY_NEW_REVISION_REQUIRED'):
        record('capability', 'producer', 'Changed bytes with old revision', entrypoint=producer.name, base_ref=a)
    b = record('capability', 'producer', 'Accept surrounding whitespace', revision='v2',
               ports=ports, entrypoint=producer.name, status='ready', base_ref=a)
    with pytest.raises(ValueError, match='PROJECT_WORK_BASE_CHANGED'):
        record('capability', 'producer', 'Concurrent change', base_ref=a, revision='v3')
    with pytest.raises(ValueError, match='PROJECT_CAPABILITY_REVISION_REUSED'):
        record('capability', 'producer', 'Reuse revision identity', base_ref=b, revision='v1')
    with pytest.raises(ValueError, match='unknown project record fields'):
        record('capability', 'producer', 'Fabricated qualification', certificate={'accepted': True})
    view = project_decision_context(args.config, focus=['node:consumer'])['state']
    abstraction = view['nodes']['producer']['agent_update']
    assert abstraction['ports'] == ports and abstraction['revision'] == 'v2'
    assert abstraction['acceptance_authority'] is False
    assert view['nodes']['consumer']['agent_update']['ref'] == caller
    module = {}
    exec((producer.parent / abstraction['entrypoint']).read_text(encoding='utf-8'), module)
    assert module[next(iter(abstraction['ports']))](' 0 ') == 0
