"""True provider-free native CLI start, local admission, receipt and focused status."""

import hashlib
import json
from pathlib import Path

from cgkn.application.agent_context import apply_context_delta
from cgkn.runtime.node_authority import ExecutionAuthority
from cgkn.state import FileRunStore
from cgkn.state.task_feedback import TaskFeedback
from cgkn.cli import main


def test_governed_checker_stdin_and_context_restart(tmp_path, capsys, monkeypatch):
    workspace = tmp_path / 'workspace'
    workspace.mkdir()
    payload = '地区\\text' * 10000
    digest = hashlib.sha256(payload.encode()).hexdigest()
    (workspace / 'oracle-hash.txt').write_text(digest, encoding='utf-8')
    checker = tmp_path / 'independent.py'
    checker.write_text('''\
import argparse
import hashlib
import json
from pathlib import Path
import sys

p = argparse.ArgumentParser()
p.add_argument('--workspace', required=True)
args = p.parse_args()
data = json.load(sys.stdin)
payload = data['requirements']['R1']['observable_conditions']['exact_text'].encode()
digest = hashlib.sha256(payload).hexdigest()
expected = (Path(args.workspace) / 'oracle-hash.txt').read_text(encoding='utf-8')
print(json.dumps({'requirements': {'R1': data['schema'] == 'GoalCheckerInput@1' and digest == expected},
                  'verified_bytes': len(payload), 'exact_sha256': digest}))
''', encoding='utf-8')
    config = {'project_id': 'native-context-checker', 'run_id': 'first', 'run_root': str(tmp_path / 'run'),
              'root_goal': 'Verify a stored independent checksum against a large structured condition',
              'project_notes': {'current_constraints': ['Do not disclose test input outside this project.']},
              'requirements': {'R1': {'description': 'Independent exact checksum comparison', 'must': True,
                                      'scope': ['oracle-hash.txt'], 'observable_conditions': {'exact_text': payload}}},
              'inputs_and_workspace': {'workspace': str(workspace), 'workspace_mode': 'existing', 'inputs': []},
              'completion': {'checker_path': str(checker), 'checker_sha256': hashlib.sha256(checker.read_bytes()).hexdigest(),
                             'checker_input_protocol': 'stdin-json-v1'},
              'resource_and_effect_limits': {'authorization_reference': 'offline regression', 'max_api_calls': 0,
                                             'allowed_egress': [], 'max_seconds': 120,
                                             'max_planning_decisions': 4, 'max_calls_per_leaf': 2}}
    config_path = tmp_path / 'config.json'
    relative_config = {**config, 'run_root': 'run',
                       'inputs_and_workspace': {**config['inputs_and_workspace'], 'workspace': 'workspace'},
                       'completion': {**config['completion'], 'checker_path': 'independent.py'}}
    config_path.write_text(json.dumps(relative_config), encoding='utf-8')

    def call(command, *args):
        assert main([command, '--audit', '--config', str(config_path), *args]) == 0
        output = capsys.readouterr().out
        return json.loads(output) if output else None

    monkeypatch.chdir(workspace)
    assert call('start', '--local')['status'] == 'INITIALIZED'
    assert not (workspace / 'run').exists()
    monkeypatch.chdir(Path(main.__code__.co_filename).resolve().parent)
    base_path = tmp_path / 'base.json'
    scope = ['--agent-context', '--focus', 'goal:root']
    call('status', *scope, '--output', str(base_path))
    first = json.loads(base_path.read_bytes())
    assert not first['state']['acceptance']['complete']
    assert first['state']['project']['intent_constraints']['constraints'] == [
        'Do not disclose test input outside this project.']
    proposal = {'base': first['revision']['proposal_base'], 'proposal': {
        'summary': 'Verify pinned condition from a separate checksum', 'reason': 'Independent read-only Checker',
        'edits': [{'operation': 'add_node', 'node_id': 'independent-check', 'payload': {
            'capability_ref': 'project.execute-acceptance@1', 'parent_id': '', 'depends_on': [],
            'config': {'executor_ref': 'goal.acceptance@1', 'goal': 'Verify exact evidence bytes',
                       'acceptance_goal_id': 'root', 'requirement_refs': ['R1']}}}],
        'decision_audit': {'requirement_refs': ['R1'], 'expected_outcome': 'Independent checksum comparison'}}}
    proposal_path = tmp_path / 'proposal.json'
    proposal_path.write_text(json.dumps(proposal), encoding='utf-8')
    accepted = call('resume', '--proposal', str(proposal_path), '--source', 'offline regression')
    assert not accepted['provider_dispatched']
    after = call('status', *scope)
    assert after['state']['goal_results']['root']['verdict'] == 'VERIFIED'
    assert after['state']['receipts']['independent-check']['receipt_id']
    update = call('status', *scope, '--since', str(base_path))
    assert apply_context_delta(first, update) == after
    ref = after['state']['receipts']['independent-check']['ref']
    original = tmp_path / 'original.json'
    call('status', *scope, '--evidence', ref['path'], ref['sha256'], '--output', str(original))
    assert hashlib.sha256(original.read_bytes()).hexdigest() == ref['sha256']
    brief_path = tmp_path / 'brief.json'
    call('status', *scope, '--brief', '--output', str(brief_path))
    brief = json.loads(brief_path.read_bytes())
    assert brief['detail'] == 'brief'
    assert brief['state']['global_requirements'] == after['state']['global_requirements']
    brief_delta = call('status', *scope, '--brief', '--since', str(brief_path))
    assert not brief_delta['changes'] and apply_context_delta(brief, brief_delta) == brief
    brief_original = tmp_path / 'brief-original.json'
    call('status', *scope, '--brief', '--evidence', ref['path'], ref['sha256'], '--output', str(brief_original))
    assert brief_original.read_bytes() == original.read_bytes()
    oracle = json.loads(original.read_bytes())['outputs']['goal_check']['observed']['oracle']
    assert oracle['verified_bytes'] == len(payload.encode())
    assert oracle['exact_sha256'] == digest

    def save_snapshot(value):
        base_path.write_text(json.dumps(value), encoding='utf-8')

    # True stored feedback changes through the existing immutable revision path.
    store = FileRunStore(Path(config['run_root']) / 'store')
    project, run = config['project_id'], config['run_id']
    authority = ExecutionAuthority(store, project, run)
    feedback = TaskFeedback(store, project, run, authority=authority)
    fact = feedback.context(node_ids={'independent-check'})['items'][0]
    save_snapshot(after)
    feedback.revise(fact['identity'], 1, {'observations': 'Exact UTF-8 checksum matched',
        'evidence_refs': [fact['receipt_ref']], 'hypothesis': 'Suitable for immutable fixtures',
        'uncertainty': 'Claims only exact bytes', 'required_capabilities': ['checksum'],
        'candidate_lesson': 'Keep the input identity and byte evidence distinct.',
        'recommendation': 'Repeat on different declared fixture input only when needed.', 'model': 'UNKNOWN'})
    with_feedback = call('status', *scope)
    feedback_delta = call('status', *scope, '--since', str(base_path))
    assert after['revision'] == with_feedback['revision']
    assert set(feedback_delta['changes']) == {'feedback'}
    assert apply_context_delta(after, feedback_delta) == with_feedback
    published_fact = with_feedback['state']['feedback']['items'][0]
    assert published_fact['advisory']['revision'] == 1
    assert store.read_reference_bytes(published_fact['receipt_file_ref'])

    # The file-backed subject changes while tree, plan and config stay put.
    save_snapshot(with_feedback)
    (workspace / 'oracle-hash.txt').write_text('changed product subject', encoding='utf-8')
    stale = call('status', *scope)
    stale_delta = call('status', *scope, '--since', str(base_path))
    assert stale['revision'] == with_feedback['revision']
    assert stale['state']['goal_results']['root']['verdict'] == 'INSUFFICIENT_EVIDENCE'
    assert stale['state']['dependency_review']['review_current'] == ['independent-check']
    assert apply_context_delta(with_feedback, stale_delta) == stale
