import json
import pytest

from cgkn.execution import BlockExecutionResult, BlockStatus
from cgkn.orchestration.capability_tree import CapabilityNode
from cgkn.state import FileRunStore
from cgkn.state.task_feedback import TaskFeedback


def record(tmp_path, *, meta=False):
    store = FileRunStore(tmp_path)
    feedback = TaskFeedback(store, 'p', 'r')
    result = BlockExecutionResult(project_id='p', run_id='r', node_id='work',
        attempt_id='attempt-0001', executor_ref='fixture@1', status=BlockStatus.SUCCEEDED,
        outputs={'ok': True})
    store.save_result(result)
    node = CapabilityNode('work', capability_ref='fixture@1', config={'meta_operation': meta})
    fact = feedback.terminal(result, node)
    return feedback, result, node, fact


def advisory(fact, hypothesis='unknown'):
    return dict(observations='tool completed; business outcome unchecked',
        evidence_refs=[fact['receipt_ref']], hypothesis=hypothesis, uncertainty='high',
        required_capabilities=[], candidate_lesson=None, recommendation=None, model='controlled')


def test_terminal_and_revision_idempotence(tmp_path):
    f, result, node, fact = record(tmp_path)
    assert f.terminal(result, node) == fact
    one = f.revise(fact['identity'], 1, advisory(fact))
    f.revise(fact['identity'], 2, advisory(fact, 'later counterexample'), supersedes=1)
    assert f.revise(fact['identity'], 1, advisory(fact)) == one
    current = f.context()
    assert current['items'][0]['evaluation']['revision'] == 2
    assert current['business_successes'] == 0  # producer ok is not acceptance
    with pytest.raises(ValueError, match='conflicting'):
        f.revise(fact['identity'], 1, advisory(fact, 'different'))


def test_private_reference_and_recursive_meta_rejected(tmp_path):
    f, _, _, fact = record(tmp_path / 'normal')
    value = advisory(fact)
    value['evidence_refs'] = ['../../private/oracle.json']
    with pytest.raises(ValueError, match='exact public'):
        f.revise(fact['identity'], 1, value)
    f, _, _, fact = record(tmp_path / 'meta', meta=True)
    with pytest.raises(ValueError, match='recursively'):
        f.revise(fact['identity'], 1, advisory(fact))


def test_missing_predecessor_rejected(tmp_path):
    f, _, _, fact = record(tmp_path)
    with pytest.raises(ValueError, match='predecessor missing'):
        f.revise(fact['identity'], 2, advisory(fact), supersedes=1)


def test_bounded_context_authenticates_only_emitted_attempts(tmp_path):
    from dataclasses import replace

    feedback, result, _, first = record(tmp_path)
    other = replace(result, node_id='z-omitted')
    feedback.store.save_result(other)
    excluded = feedback.terminal(other, CapabilityNode('z-omitted', capability_ref='fixture@1'))
    receipt = feedback.root / excluded['receipt_ref']
    receipt.write_text('{}', encoding='utf-8')
    assert [row['identity'] for row in feedback.context(limit=1)['items']] == [first['identity']]
    with pytest.raises(ValueError, match='receipt hash mismatch'):
        feedback.context(limit=2)
    with pytest.raises(ValueError, match='receipt hash mismatch'):
        feedback.attempt(excluded['identity'])


def test_older_advisory_survives_retry_restart_and_context_packing(tmp_path):
    from dataclasses import replace
    from cgkn.execution import ExecutionError, ExecutionErrorCode
    from cgkn.orchestration.capability_tree import CapabilityTree
    from cgkn.protocol.adaptive_context import public_context_view

    feedback, result, node, fact = record(tmp_path)
    reviewed = advisory(fact)
    reviewed.update(candidate_lesson='Reuse the recovered region for localization',
                    uncertainty='No identity or result-level acceptance was checked')
    feedback.revise(fact['identity'], 1, reviewed)
    failed = replace(result, attempt_id='attempt-0002', status=BlockStatus.FAILED,
                     outputs={}, error=ExecutionError(ExecutionErrorCode.INVALID_OUTPUT, 'wrong identity'))
    feedback.store.save_result(failed)
    feedback.terminal(failed, node)
    reopened = TaskFeedback(FileRunStore(tmp_path), 'p', 'r')
    view = reopened.context()
    assert view['items'][0]['status'] == 'FAILED'
    assert view['business_successes'] == 0
    older = view['advisory_experience'][0]
    assert older['receipt_sha256'] == fact['receipt_sha256']
    assert older['evaluation'] == reopened.attempt(fact['identity'])['evaluation']
    assert older['evaluation']['acceptance_authority'] is False
    public, resolver = public_context_view({'task_feedback': view}, inline_small=True, small_material_bytes=32)
    reference = public['task_feedback']['advisory_experience']['detail_ref']
    assert resolver.resolve({'context_operation':'fetch_evidence','ref':reference,'reason':'read earlier lesson'})['value']['advisory_experience'] == [older]
    tree = CapabilityTree('goal', (node, CapabilityNode('unrelated', capability_ref='other@1')))
    assert not reopened.localized(tree, 'unrelated')['advisory_experience']
    assert not reopened.context(limit=0)['advisory_experience']

    path = reopened.root / 'evaluations' / fact['identity'] / '000001.json'
    raw = json.loads(path.read_bytes())
    raw['receipt_sha256'] = 'different'
    path.write_text(json.dumps(raw), encoding='utf8')
    with pytest.raises(ValueError, match='advisory evaluation receipt binding mismatch'):
        reopened.context()
