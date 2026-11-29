"""Persona Memory Root 独立验收（零付费）：注册 checker + 创建 goal.acceptance@1 节点并运行。"""
import json
import sys
from pathlib import Path

HOST = Path('F:/CGKN-LeanLoop-V1-20261101')
CORE = Path('D:/VeriArbor')
RUN = Path('D:/VeriArbor/examples/persona_memory/runs/experiment-001')

sys.path.insert(0, str(CORE / 'src'))
sys.path.insert(0, str(HOST))

from cgkn.state import FileRunStore
from cgkn.application.project_strategy import revise_local_observation
from cgkn.application.goal_driven import build_session
from cgkn.orchestration import CapabilityTree

PROJECT = 'persona-memory'
RUN_ID = 'continuous-one'
CHECKER = Path('D:/VeriArbor/examples/persona_memory/checker.py')
AUTHORITY = str((RUN / 'authorization-source.json').resolve())
RUN_ROOT = RUN / 'run'


def main():
    store = FileRunStore(RUN_ROOT / 'store')
    # 1) register the independent checker and mark local-observation-only
    frozen = revise_local_observation(store, PROJECT, RUN_ID,
                                      checker_path=CHECKER, authority_reference=AUTHORITY)
    config = frozen['config']
    session, _ = build_session(config, RUN_ROOT, None)
    tree = CapabilityTree.from_dict(session.runner._authority(PROJECT, RUN_ID).committed_tree()['tree'])
    existing = [n for n in tree.nodes if n.config.get('executor_ref') == 'goal.acceptance@1'
                and n.config.get('acceptance_goal_id', 'root') == 'root']
    if len(existing) == 1:
        edits = [{'operation': 'retry_node', 'node_id': existing[0].id, 'payload': {}}]
    else:
        edits = [{'operation': 'add_node', 'node_id': 'root-check', 'payload': {
            'capability_ref': 'project.root-check@1',
            'depends_on': [],
            'config': {'optional_strategy': True, 'executor_ref': 'goal.acceptance@1',
                       'goal': 'Independently verify the delivered memory engine across all 8 requirements',
                       'acceptance_goal_id': 'root',
                       'requirement_refs': list(config['requirements'])}}}]
    proposal = {'summary': 'Run the independent Root checker on committed candidates',
                'reason': AUTHORITY, 'edits': edits,
                'decision_audit': {'requirement_refs': list(config['requirements']),
                                   'expected_outcome': 'Independent checker verifies committed candidates; no Provider dispatch'}}
    result = session.submit_proposal(project_id=PROJECT, run_id=RUN_ID, goal=config['root_goal'],
                                     proposal=proposal, source=AUTHORITY,
                                     base=session.proposal_base(PROJECT, RUN_ID)).as_dict()
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
