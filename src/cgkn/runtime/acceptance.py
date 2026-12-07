"""Host composition of existing execution validation and goal acceptance.

No second state owner: this returns the existing GoalAcceptance instance.
"""
from cgkn.state.acceptance import GoalAcceptance
from .node_authority import ExecutionAuthority

def open_goal_acceptance(store, project_id, run_id, requirements, checkers, *, execution_mode='GOVERNED', authority=None):
    if authority is None and execution_mode == 'GOVERNED':
        authority = ExecutionAuthority(store, project_id, run_id)
    if authority is not None and (execution_mode != 'GOVERNED' or authority.store is not store
                                  or (authority.project_id, authority.run_id) != (project_id, run_id)):
        raise ValueError('acceptance authority scope mismatch')
    return GoalAcceptance(store, project_id, run_id, requirements, checkers,
                          execution_mode=execution_mode, execution_authority=authority)
