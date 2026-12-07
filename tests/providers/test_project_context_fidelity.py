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


def test_exact_duplicates_drop_but_peer_work_and_distinct_scopes_remain(project, monkeypatch):
    args, record, _ = project
    config = json.loads(args.config.read_bytes())
    link = {'path': 'proof.md', 'sha256': 'a' * 64, 'feedback_link': True, 'task_refs': ['reader']}
    narrow = {**link, 'requirement_refs': ['R1']}
    config['context_documents'] = [link, link, narrow]
    args.config.write_text(json.dumps(config), encoding='utf-8')
    record('capability', 'reader', 'CAPABILITY_SUMMARY_TOKEN', depends_on=['source', 'source'])
    record('capability', 'source', 'Existing validated reader input', revision='source@2')
    record('work', 'read', 'Consume data', capability_refs=['reader', 'reader'], goal_refs=['root'])
    record('work', 'peer', 'Already checking portability', status='in_progress', capability_refs=['source'])
    record('work', 'later', 'UNSTARTED_BACKLOG', status='open', capability_refs=['source'])
    record('work', 'proof', 'Previous work has an artifact', status='done', capability_refs=['source'],
           reason='HISTORICAL_TOOL_TRACE')
    record('work', 'other', 'UNRELATED_WORK', status='in_progress', capability_refs=['publisher'])
    record('feedback', 'old-platform', 'Missing entries', capability_refs=['reader'], reason='Windows only')
    record('feedback', 'new-platform', 'Missing entries', capability_refs=['reader'], reason='Linux only')
    posts = stub_http(monkeypatch, lambda body: completed())
    state = current_request(args, posts)
    assert posts[-1].count(b'CAPABILITY_SUMMARY_TOKEN') == 1
    assert posts[-1].count(b'Build a reader') == 1
    assert state['nodes']['reader']['depends_on'] == ['source']
    assert state['recorded_results']['read']['capability_refs'] == ['reader']
    assert state['related_work']['peer']['status'] == 'in_progress'
    assert state['related_work']['proof']['status'] == 'done'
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
    record('capability', 'reader', 'Version one', status='ready', revision='v1', ports={'old': {'id': 'OLD_PORT'}},
           entrypoint='old.py')
    record('work', 'read', 'Use the latest reader', capability_refs=['reader'])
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

    record('capability', 'reader', 'Candidate v2 is under review', revision='v2')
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
    revised = {**observed, 'measurements': {'correct': 8, 'samples': 9}, 'limitations': ['1 empty row miss']}
    with pytest.raises(ValueError, match='EVIDENCE_CHANGED'):
        record('feedback', 'learning', 'New test', observation=revised)
    revised['evidence'] = [{**evidence, 'sha256': sha256(source.read_bytes()).hexdigest()}]
    record('feedback', 'learning', 'New test', observation=revised, applies_to={'reader': 'v2'})
    record('capability', 'reader', 'Version two', ports={'rows': {'version': 2}}, status='ready')
    assert current_request(args, posts)['feedback']['learning']['observation'] == revised
    record('capability', 'reader', 'Compatibility moved to another component', status='retired')
    final = current_request(args, posts)
    assert final['nodes']['reader']['agent_update']['status'] == 'retired'
    assert 'ports' not in final['nodes']['reader']['agent_update'] and 'learning' not in final['feedback']
    retired = final['nodes']['reader']['agent_update']['ref']
    record('capability', 'reader', 'Restoration under investigation', base_ref=retired, status='open')
    assert 'ports' not in current_request(args, posts)['nodes']['reader']['agent_update']


def test_cited_revisions_reject_concurrent_stale_writes_and_allow_intentional_return(project, monkeypatch):
    args, record, _ = project
    prior = record('work', 'read', 'Run tests', status='ready', base_ref=None)
    barrier = Barrier(2, timeout=10)

    def revise(status):
        barrier.wait()
        try:
            return record('work', 'read', 'Run tests', status=status, base_ref=prior)
        except ValueError as error:
            assert 'PROJECT_WORK_BASE_CHANGED' in str(error)
            return None

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(revise, ('blocked', 'in_progress')))
    winners = [ref for ref in results if ref is not None]
    assert len(winners) == 1
    assert record('work', 'read', 'Run tests', status=('blocked', 'in_progress')[results.index(winners[0])],
                  base_ref=prior) == winners[0]
    current = record('work', 'read', 'Run tests', status='ready', base_ref=winners[0])
    assert current != prior
    assert record('work', 'read', 'Run tests', status='ready', base_ref=current) == current
    posts = stub_http(monkeypatch, lambda body: completed())
    assert current_request(args, posts)['recorded_results']['read']['status'] == 'ready'
