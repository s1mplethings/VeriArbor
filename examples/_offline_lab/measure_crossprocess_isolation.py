"""跨进程恢复的隔离度 + 完整隔离度收口（补充 Experiment C）。

对跨进程 Resume 场景（start→FAIL→决策界→revise→resume→修复→VERIFIED）：
  - 变更：修复 summary（内部实现变更，Port 不变），跨两个进程。
  - E(c) = {summary, observe-root}（修复节点 + 直接依赖者）
  - A(c) = {summary, observe-root}（resume 进程中 SUBGRAPH_INVALIDATED 精确覆盖）
  - Universe = {summary, observe-root, host.project-agent@1}
  - 不必要重启：0（resume 是决策界后的必要延续）；总重启：1（跨进程 resume）
  - 不必要交接：0；总交接：4（2 个决策 + 1 revise + 1 决策）
"""
import json
import sys
from pathlib import Path

CORE = Path('D:/VeriArbor')
sys.path.insert(0, str(CORE / 'src'))

from veriarbor.isolation import compute_isolation, summarize

UNIVERSE = {'summary', 'observe-root', 'host.project-agent@1'}

cross_process_repair = compute_isolation(
    'cross-process-resume-repair',
    expected={'summary', 'observe-root'},
    actual={'summary', 'observe-root'},
    universe=UNIVERSE,
    unnecessary_handoffs=0, total_handoffs=4,   # 2 decisions + 1 revise + 1 resume decision
    unnecessary_restarts=0, total_restarts=1,   # one necessary cross-process resume
)

successor_authorization = compute_isolation(
    'successor-authorization-resource-revision',
    expected=set(),           # authorization change alone re-executes nothing
    actual=set(),             # revise command dispatched zero nodes
    universe=UNIVERSE,
    unnecessary_handoffs=0, total_handoffs=1,   # revise registration
    unnecessary_restarts=0, total_restarts=0,
)

results = [cross_process_repair, successor_authorization]
print(json.dumps({'runtime_isolation_cross_process': [r.as_dict() for r in results],
                  'summary': summarize(results)}, indent=2, ensure_ascii=False))

# Merge into the existing evidence file.
ev_path = Path('D:/VeriArbor/examples/_offline_lab/evidence_runtime_isolation.json')
ev = json.loads(ev_path.read_text(encoding='utf-8'))
existing = ev.get('runtime_isolation', [])
ev['runtime_isolation'] = existing + [r.as_dict() for r in results]
ev['cross_process_resume'] = {
    'processes': 3,
    'phase1': 'start (max_planning_decisions=2): build buggy -> observe -> FAILED -> PlanningDecisionBound stop',
    'phase2': 'revise: successor resource revision (max_planning_decisions 2->8)',
    'phase3': 'resume: repair -> downstream auto-invalidation -> VERIFIED',
    'run_id': 'continuous-one',
    'ledger_preserved': '8 cumulative calls, not reset',
    'old_authorization_preserved': True,
    'subgraph_invalidated': ['summary', 'observe-root'],
    'unrelated_anchor_reused': 'host.project-agent@1 not re-executed',
}
ev_path.write_text(json.dumps(ev, indent=2, ensure_ascii=False), encoding='utf-8')
print('\nsaved merged evidence to', ev_path)
