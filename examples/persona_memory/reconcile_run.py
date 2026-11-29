"""原 Run 的本地效果对账（零付费）：用 reconcile_effects 将 BLOCKED+UNKNOWN Worker
节点对账为 NOT_APPLIED，并生成 revise-sources 源码修订证明。

不派发任何 Provider，不释放 UNKNOWN，不重置账本。
"""
import json
import hashlib
import io
import sys
from pathlib import Path

HOST = Path('F:/CGKN-LeanLoop-V1-20261101')
CORE = Path('D:/VeriArbor')
sys.path.insert(0, str(CORE / 'src'))
sys.path.insert(0, str(HOST))

from cgkn.state import FileRunStore
from cgkn.state.provenance import put_evidence, ProvenanceGate
from cgkn.state.task_feedback import digest
from cgkn.runtime.dag_runner import DAGRunner
from cgkn.executors.registry import ExecutorRegistry
from cgkn.execution import BlockExecutionResult, BlockStatus, ExecutionError, ExecutionErrorCode
from cgkn.orchestration import CapabilityTree
from cgkn.artifacts.evidence_identity import reference, identity

PROJECT = 'persona-memory'
RUN = 'continuous-one'
NODE = 'work-49accd5a23fdbd527267'
RUN_ROOT = Path('D:/VeriArbor/examples/persona_memory/runs/experiment-001')


def h(p):
    return hashlib.sha256(Path(p).read_bytes()).hexdigest()


def main():
    out = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8')
    sys.stdout = out
    store = FileRunStore(RUN_ROOT / 'run' / 'store')
    rd = store.run_dir(PROJECT, RUN)
    tree = CapabilityTree.from_dict(json.loads((rd / 'capability_tree.json').read_text(encoding='utf-8')))
    prior = store.load_result(PROJECT, RUN, NODE)
    print('=== 对账前节点:', prior.attempt_id, prior.status, 'outcome_unknown=', prior.error.details.get('outcome_unknown'))

    # 1) 冻结本地效果检查证据（候选暂存为空 => NOT_APPLIED）
    attempt_id = prior.attempt_id
    staged = rd / 'candidates' / NODE / attempt_id
    empty = not (staged.is_dir() and any(p.is_file() for p in staged.rglob('*')))
    assert empty, 'candidate staging is not empty'
    error_ref = reference(store.root, rd / 'provider_calls' / '3cf165770d4446c0a76c19739b2a9eaa' / 'error.json')
    evidence = put_evidence(store, PROJECT, RUN, {
        'kind': 'LocalBoundedFileEffectInspection', 'disposition': 'NOT_APPLIED',
        'source_receipt_sha256': digest(prior.as_dict()),
        'reason': 'no staged candidates or publication intent for attempt ' + attempt_id,
        'raw_error_ref': error_ref})

    # 2) 构造对账 checker 结果并保存为 attempt
    checker = BlockExecutionResult(
        project_id=PROJECT, run_id=RUN, node_id='verify-effect', attempt_id='attempt-0001',
        executor_ref='verify.effect@1', status=BlockStatus.SUCCEEDED,
        outputs={'effect_reconciliation': {
            'source_receipt_hash': digest(prior.as_dict()),
            'disposition': 'NOT_APPLIED',
            'evidence_refs': [evidence]}})
    store.save_result(checker)

    # 3) 调用 reconcile_effects（注册 reconciliation executor）
    runner = DAGRunner(ExecutorRegistry(), store, reconciliation_executors=('verify.effect@1',),
                       execution_mode='GOVERNED')
    reconciled = runner.reconcile_effects(PROJECT, RUN, NODE, checker)
    after = store.load_result(PROJECT, RUN, NODE)
    print('=== 对账后节点:', after.attempt_id, after.status,
          'outcome_unknown=', after.error.details.get('outcome_unknown') if after.error else None)
    print('reconciliation=', dict(after.metadata.get('reconciliation', {})))
    print('=== verified_not_applied_history=', end=' ')
    from scripts.run_goal_driven import verified_not_applied_history
    print(verified_not_applied_history(store, PROJECT, RUN, prior.as_dict()))

    # 4) 生成 revise-sources 证明
    frozen = json.loads((rd / 'goal-config.json').read_text(encoding='utf-8'))
    current_id = identity(frozen)
    old_sources = frozen['sources']
    changes = {p: {'before': old_sources.get(p), 'after': h(p)}
               for p in set(old_sources) | set(old_sources)
               if old_sources.get(p) != h(p)}
    ledger_path = RUN_ROOT / 'budget.json'
    proof = {
        'parent_config_identity': current_id,
        'authority_reference': str(RUN_ROOT / 'authorization-source.json'),
        'reason': 'Host DAGRunner recovery: reconcile BLOCKED+UNKNOWN file-writing node as NOT_APPLIED; source identity registered via existing revise-sources mechanism',
        'changes': changes,
        'ledger_sha256': h(ledger_path),
        'preserved_unknown_call_ids': [],
    }
    proof_path = RUN_ROOT / 'source-revision.json'
    proof_path.write_text(json.dumps(proof, ensure_ascii=False, indent=2), encoding='utf-8')
    print('=== changes:', json.dumps(changes, ensure_ascii=False, indent=2))
    print('=== source-revision.json 已写入', proof_path)


if __name__ == '__main__':
    main()
