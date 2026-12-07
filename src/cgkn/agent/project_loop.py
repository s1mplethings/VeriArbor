from __future__ import annotations

from cgkn.telemetry.lean import observed

import uuid
import json
import itertools
from copy import deepcopy
from dataclasses import dataclass, replace
from typing import Any

from cgkn.execution import BlockStatus, BlockExecutionResult, ExecutionError, ExecutionErrorCode
from cgkn.orchestration.capability_tree import CapabilityTree
from cgkn.orchestration.execution_dag import compile_tree
from cgkn.orchestration.tree_edits import apply_tree_edits
from cgkn.runtime import DAGRunner, RunSummary
from cgkn.runtime.dag_runner import GraphEditRejected
from cgkn.state import EventRecord, FileRunStore, StateStoreError
from cgkn.state.task_feedback import TaskFeedback
from cgkn.protocol.normalization import ContractError

from .composer import (AgentComposer, AgentDecisionContext, AgentDecisionValidationError,
                       decision_failure_feedback, rejection_identity, AGENT_SCHEMA)
from .project_agent import AdmissionPolicy, ProjectProposal, admit_proposal
from .progress import (ExecutionProgressController, PROJECT_REPLAN, QUARANTINE_STRATEGY,
                       STOP_BUDGET, STOP_INFRA, STOP_UNKNOWN, observe_result)


def _rejection_key(feedback):
    if feedback.get('proposal_fingerprint') and feedback.get('preconditions_fingerprint'):
        return 'BOUND:'+feedback['preconditions_fingerprint']+':'+feedback['proposal_fingerprint']
    protocol=feedback.get('protocol_error',{})
    original=protocol.get('original_error',protocol)
    return json.dumps([original.get('code',feedback.get('error')),original.get('fields',[])],sort_keys=True)


@dataclass(frozen=True)
class ProjectLoopResult:
    status: str
    decision_count: int
    agent_calls: int
    worker_calls: int
    tree: CapabilityTree
    run_summary: RunSummary | None
    escalation_reason: str = ""
    execution_mode: str = 'LEGACY'  # Old serialized summaries have no governed provenance.
    failure: dict[str, Any] | None = None
    proposal_outcome: dict[str, Any] | None = None

    def as_dict(self) -> dict[str, Any]:
        value = {"status": self.status, "execution_mode": self.execution_mode, "decision_count": self.decision_count, "agent_calls": self.agent_calls, "worker_calls": self.worker_calls, "tree": self.tree.as_dict(), "run_summary": self.run_summary.as_dict() if self.run_summary else None, "escalation_reason": self.escalation_reason}
        if self.failure is not None:
            value['failure'] = self.failure
        if self.proposal_outcome is not None:
            value['proposal_outcome'] = self.proposal_outcome
        return value


class ProjectSession:
    """Canonical project coordinator over the existing graph and run store.

    The session owns no separate state database, scheduler or acceptance truth.
    All checkpoints, effects and verification remain with the injected existing
    authorities. ``AgentProjectLoop`` below is an identity alias for callers
    migrating to the canonical public name, not a second lifecycle.
    """
    def __init__(self, composer: AgentComposer, runner: DAGRunner, store: FileRunStore, *, known_capabilities: set[str], worker_model: str, capability_catalog: dict[str, Any] | None = None, max_decisions: int = 4, acceptance=None, continuous: bool = False, subject_snapshot=None, admission_policy: AdmissionPolicy | None = None, progress_controller: ExecutionProgressController | None = None, skill_matcher=None, skill_task=None, execution_mode='GOVERNED'):
        from veriarbor.execution_authority import ExecutionMode
        self.execution_mode=ExecutionMode(execution_mode)
        if self.execution_mode=='IMPORTED_UNMANAGED':raise ValueError('audit imports do not execute a Session')
        if self.execution_mode!=runner.execution_mode:raise ValueError('Session and DAGRunner execution modes must match explicitly')
        if self.execution_mode=='GOVERNED' and admission_policy is None:
            raise ValueError('governed Session requires explicit capability admission policy')
        if self.execution_mode=='LEGACY':
            from veriarbor.governance import require_legacy
            require_legacy()
            import warnings
            warnings.warn('LEGACY ProjectSession: no governed lineage',RuntimeWarning)
        if not isinstance(max_decisions, int) or max_decisions < 1:
            raise ValueError("max_decisions must be a positive resource bound")
        self.composer, self.runner, self.store = composer, runner, store
        self.known_capabilities, self.max_decisions = frozenset(known_capabilities), max_decisions
        self.acceptance, self.continuous = acceptance, continuous
        self.subject_snapshot = subject_snapshot
        self.capability_catalog = dict(capability_catalog or {})
        self.admission_policy = admission_policy
        self.progress_controller = progress_controller
        self.tree_version = 1
        self.skill_matcher, self.skill_task = skill_matcher, skill_task
        if skill_matcher is not None and (admission_policy is None or not admission_policy.capability_contracts):
            raise ValueError('Skill reuse requires capability admission policy')

    def _verify_project_evidence_result(self, project_id, raw):
        from cgkn.execution import BlockExecutionResult
        result = BlockExecutionResult.from_dict(raw)
        if result.project_id != project_id or not result.succeeded:
            raise ValueError('PROJECT_CALIBRATION_REQUIRES_SUCCESSFUL_GOVERNED_RESULT')
        return self.runner._authority(project_id, result.run_id).validate_execution_result(result)

    @staticmethod
    def proposal_base_from_authority(authority, *, configuration_bound=False):
        """Exact authoritative snapshot identity for externally prepared proposals."""
        from cgkn.state.task_feedback import digest
        row=authority.committed_tree()
        if row:
            authority.validate_tree(CapabilityTree.from_dict(row['tree']))
            base={'tree_version':row['tree_version'],'tree_hash':digest(row['tree'])}
        elif configuration_bound and not authority.events():
            base={'tree_version':0,'tree_hash':None}
        else:
            raise ValueError('NO_COMMITTED_PROPOSAL_BASE')
        head=authority.store.project_head(authority.project_id)
        if head and head['run_id']==authority.run_id:
            base['project_revision']=head['ref']
        if configuration_bound:
            from cgkn.state.goal_config import current_goal_config
            directory=authority.store.run_dir(authority.project_id,authority.run_id)
            base['configuration_identity']=digest(current_goal_config(authority.store,directory))
            acceptance=authority.store.load_document(authority.project_id,authority.run_id,'goal_acceptance.json') or {}
            plans=acceptance.get('plans',[])
            base['goal_plan_identity']=digest(plans[-1]) if plans else None
        return base

    @staticmethod
    def open_project_run(store, project_id, source_run, target_run, base, authorization):
        # This boundary performs no business execution and acquires no Provider authority.
        from pathlib import Path
        from cgkn.state.goal_config import current_goal_config
        from cgkn.state.models import RunState, NodeExecutionRecord, EventRecord
        from cgkn.runtime.node_authority import ExecutionAuthority
        from cgkn.state.task_feedback import digest

        store._validate_segment(target_run)
        project_root=store.project_dir(project_id)
        source=store.run_dir(project_id,source_run)
        with (store.exclusive_file(project_root/'session.lock'),
                store.exclusive_file(source/'session.lock'),
                store.exclusive_file(source/'application.lock'),
                store.exclusive_run(project_id,source_run)):
            head=store.require_current_project_run(project_id,source_run)
            if not head:
                origin=store.execution_lineage(project_id,source_run)[0]
                if store.active_campaign_run(project_id,origin)!=source_run:
                    raise ValueError('PROJECT_ADOPTION_REQUIRES_EXACT_CURRENT_SOURCE')
            authority=ExecutionAuthority(store,project_id,source_run)
            if ProjectSession.proposal_base_from_authority(authority,configuration_bound=True)!=base:
                raise ValueError('STALE_PROJECT_REVISION')
            frozen=current_goal_config(store,source)
            config=frozen['config']
            ledger=Path(config.get('budget_ledger',Path(config['run_root'])/'provider-budget.json'))
            if ledger.is_file():
                budget=json.loads(ledger.read_bytes())
                if any(row.get('status') not in {'SUCCEEDED','FAILED','CANCELLED_BEFORE_SEND'}
                       for row in budget.get('calls',())
                       if row.get('case_id') in (None,'',project_id)):
                    raise ValueError('PROJECT_UNRESOLVED_PROVIDER_OUTCOME')
            for event in store.load_events(project_id,source_run):
                if event.data.get('protocol_error',{}).get('outcome_unknown'):
                    raise ValueError('PROJECT_UNRESOLVED_EXECUTION')
            for event in authority.events():
                if event['event_type']=='NODE_PERMIT_ISSUED':
                    permit=authority.permit(event['data']['permit']['permit_id'])
                    if permit.status=='ACTIVE':
                        raise ValueError('PROJECT_ACTIVE_PERMIT')
                    authority.assert_resources_closed(permit.permit_id)
            commit=authority.committed_tree()
            if not commit:
                raise ValueError('PROJECT_ADOPTION_REQUIRES_COMMITTED_STRUCTURE')
            tree=CapabilityTree.from_dict(commit['tree'])
            authority.validate_tree(tree)
            old=store.load_run(project_id,source_run)
            dag=compile_tree(tree)
            if old.execution_dag!=dag.as_dict():
                raise ValueError('PROJECT_PENDING_STRUCTURE_REQUIRES_RECOVERY')
            if any(node.status in {'RUNNING','UNKNOWN'} for node in old.nodes.values()):
                raise ValueError('PROJECT_UNRESOLVED_EXECUTION')

            # Explicit local approval is bound to the project, exact base and requested Run.
            permit=json.loads(Path(authorization).read_bytes())
            expected={'kind':'VeriArborProjectLocalRun','project_id':project_id,
                      'base':base,'source_run_id':source_run,'run_id':target_run,
                      'provider_calls':0}
            requested_sources = permit.get('source_changes')
            if 'source_changes' in permit:
                expected['source_changes'] = requested_sources
            if permit!=expected:
                raise ValueError('PROJECT_LOCAL_RUN_AUTHORIZATION_MISMATCH')
            upgraded = None
            if 'source_changes' in permit:
                from cgkn.state.goal_config import (
                    formal_requirements, framework_sources, goal_checker, same_core_sources, scoped_checker_specs, source_delta,
                )
                from cgkn.artifacts.evidence_identity import file_hash

                actual = framework_sources()
                if (not head or target_run == source_run or not requested_sources
                        or not same_core_sources(frozen.get('core_sources', {}), actual['core_sources'])
                        or requested_sources != source_delta(frozen['sources'], actual['sources'])):
                    raise ValueError('PROJECT_SUCCESSOR_SOURCE_IDENTITY_MISMATCH')
                if any((store.run_dir(project_id, run) / 'provenance_contract.json').exists()
                       for run in store.execution_lineage(project_id, source_run)):
                    raise ValueError('PROJECT_SUCCESSOR_REQUIRES_EXISTING_PROVENANCE_REVISION')
                saved = store.load_document(project_id, source_run, 'goal_acceptance.json')
                completion = config['completion']
                checker_files = {**completion.get('checker_sources', {}),
                                 completion['checker_path']: completion['checker_sha256']}
                scoped_files = [
                    (path, sha) for scoped in scoped_checker_specs(config)
                    for path, sha in {**scoped['checker_sources'], scoped['checker_path']: scoped['checker_sha256']}.items()
                ]
                if (not saved or saved['checker_bindings'] != {'root': 'goal.acceptance@1'}
                        or any(file_hash(Path(path)) != sha for path, sha in (*checker_files.items(), *scoped_files))):
                    raise ValueError('PROJECT_SUCCESSOR_CHECKER_IDENTITY_MISMATCH')
                successor_config = {**config, 'run_id': target_run, 'completion': {
                    **completion, 'observation_runtime_identity': digest(actual),
                }}
                upgraded = {'config': successor_config, 'checker': frozen['checker'], **actual}
            if target_run==source_run:
                if head:
                    raise ValueError('PROJECT_ALREADY_ADOPTED')
                if not (source/'goal-config.json').is_file():
                    store.immutable_json(source/'goal-config.json',frozen)
                    acceptance=store.load_document(project_id,source_run,'goal_acceptance.json')
                    if acceptance and 'configuration_commit' in acceptance:
                        acceptance.pop('configuration_commit')
                        store.save_document(project_id,source_run,'goal_acceptance.json',acceptance)
                return store.publish_project_run(project_id,source_run,previous=None)
            if not head:
                raise ValueError('PROJECT_ADOPTION_REQUIRED')
            parent=store.succession(project_id,source_run) or {}
            target=store.run_dir(project_id,target_run)
            if (target/'events.jsonl').exists() and not (target/'succession.json').exists():
                raise ValueError('PROJECT_RUN_ID_ALREADY_USED')
            if (target/'goal-config.json').exists() and not (target/'succession.json').exists():
                raise ValueError('PROJECT_RUN_ID_ALREADY_USED')
            structure={'commit':commit,'contracts':authority.structure_contracts(commit)}
            lineage=project_root/'successions'/(source_run+'-'+digest(base))
            structure_path=lineage/'structure.json'
            checkpoint=lineage/'authority.json'
            approval=lineage/('approval-'+target_run+'.json')
            store.immutable_json(structure_path,structure)
            store.immutable_json(checkpoint,authority.chain_checkpoint())
            store.immutable_json(approval,permit)
            results={}
            for node in dag.nodes:
                state=old.nodes[node.id]
                if not state.latest_result_ref:
                    continue
                result=store.load_result(project_id,source_run,node.id)
                if result.error and result.error.details.get('outcome_unknown'):
                    raise ValueError('PROJECT_UNRESOLVED_EXECUTION')
                if result.run_id!=source_run:
                    # The existing authenticated reference retains its original source.
                    ref=parent['results'][node.id]
                    if ref['node']!=tree.by_id[node.id].as_dict():
                        raise ValueError('PROJECT_STALE_RESULT')
                    results[node.id]=ref
                else:
                    receipt_id=result.metadata.get('node_commit_receipt_id')
                    failure_id=result.metadata.get('node_failure_receipt_id')
                    if not (receipt_id or failure_id):
                        raise ValueError('PROJECT_UNAUTHENTICATED_RESULT')
                    results[node.id]={'run_id':source_run,'node':tree.by_id[node.id].as_dict(),
                        'attempt':store.evidence_reference(source/'attempts'/node.id/(result.attempt_id+'.json')),
                        'authority':store.evidence_reference(checkpoint),
                        'receipt_id':receipt_id,'failure_id':failure_id}
            documents={}
            for name in ('goal_acceptance.json','capability_governance.json','capability_tree.json'):
                if (source/name).is_file():
                    documents[name]=store.evidence_reference(source/name)
                elif name in parent.get('documents',{}):
                    documents[name]=parent['documents'][name]
            record={'project_id':project_id,'project_parent':head['ref'],
                'parent_execution_run_id':source_run,'successor_execution_run_id':target_run,
                'authority_ref':store.evidence_reference(checkpoint),
                'authorization_ref':store.evidence_reference(approval),
                'structure_ref':store.evidence_reference(structure_path),'documents':documents,
                'event_log_ref':store.evidence_reference(source/'events.jsonl'),
                'inherited_state_refs':[store.evidence_reference(source/'run_state.json')],
                'results':results}
            path=target/'succession.json'
            store.immutable_json(path,record)
            store.immutable_json(target/'goal-config.json',{**frozen,'config':{**config,'run_id':target_run}})
            acceptance=store.load_document(project_id,target_run,'goal_acceptance.json')
            if upgraded is None and acceptance and 'configuration_commit' in acceptance:
                acceptance.pop('configuration_commit')
                store.save_document(project_id,target_run,'goal_acceptance.json',acceptance)
            if not (target/'run_state.json').exists():
                store.save_run(RunState(project_id,target_run,status=old.status,
                    nodes={node.id:NodeExecutionRecord(node.id,status=old.nodes[node.id].status,
                        latest_result_ref='succession.json#results/'+node.id if node.id in results else None)
                        for node in dag.nodes},execution_dag=dag.as_dict(),graph_revision=old.graph_revision,
                    archived_nodes=old.archived_nodes))
            if upgraded is not None:
                from cgkn.runtime.acceptance import open_goal_acceptance

                revision = digest(upgraded)
                store.immutable_json(target/'goal-config-revisions'/(revision+'.json'), upgraded)
                if (acceptance.get('configuration_commit') or {}).get('identity') != revision:
                    requirements = formal_requirements(upgraded['config'])
                    current = open_goal_acceptance(store, project_id, target_run, requirements,
                                                   acceptance['checker_bindings'])
                    current.change_requirements(
                        expected_identity=digest(requirements),
                        authority_reference=str(approval),
                        checker_version_for=lambda goal: goal_checker(upgraded['config'],goal)[1],
                        configuration_commit={
                            'identity': revision,
                            'parent_identity': digest({**frozen, 'config': {**config, 'run_id': target_run}}),
                            'operation': 'next-run-source-revision',
                        },
                        render=False,  # The successor authority is visible only after publication.
                    )
            if not (target/'events.jsonl').exists():
                store.append_event(EventRecord('project-run-created',project_id,target_run,'RUN_CREATED',
                    data={'project_base':head['ref'],'source_run_id':source_run}))
            return store.publish_project_run(project_id,target_run,previous=head['ref'],
                                             succession=store.evidence_reference(path))

    def proposal_base(self, project_id, run_id, *, configuration_bound=False):
        return self.proposal_base_from_authority(self.runner._authority(project_id,run_id),
            configuration_bound=configuration_bound)

    def submit_proposal(self, *, project_id, run_id, goal, proposal, source, base, cancel=None,
                        restore_unexecuted_nodes=()):
        """Thin no-Planner entry. The usual Session compilation/admission/execution owns effects."""
        if not isinstance(source,str) or not source.strip():raise ValueError('proposal source required')
        if not isinstance(base,dict):raise ValueError('proposal base required')
        def check_base():
            self.store.require_standalone_run(project_id, run_id)
            current=self.proposal_base(project_id,run_id,configuration_bound='configuration_identity' in base)
            if current!=base:raise ValueError('STALE_PROPOSAL_BASE')

        check_base()
        if getattr(self.composer,'goal_config',{}).get('completion',{}).get('local_observation_only'):
            tree=CapabilityTree.from_dict(self.runner._authority(project_id,run_id).committed_tree()['tree'])
            for edit in proposal.get('edits',[]):
                if edit['operation']=='add_node' and edit.get('payload',{}).get('config',{}).get('executor_ref')=='goal.acceptance@1':continue
                if edit['operation']=='retry_node' and edit['node_id'] in tree.by_id and tree.by_id[edit['node_id']].config.get('executor_ref')=='goal.acceptance@1':continue
                raise ValueError('LOCAL_OBSERVATION_ONLY: only checker proposals accepted')

        restore_unexecuted_nodes=tuple(dict.fromkeys(restore_unexecuted_nodes))
        if restore_unexecuted_nodes and getattr(self.composer,'goal_config',{}).get('completion',{}).get('local_observation_only'):
            raise ValueError('LOCAL_OBSERVATION_ONLY: tree restoration is outside observation scope')

        session=self
        class Submitted:
            submitted_proposal=True
            execution_summary=None
            goal_plan_only=bool(proposal.get('goal_plan')) and not proposal.get('edits')
            used=False
            reconciliation_only=False
            def prepare_submission(self):
                check_base()
                session.store.immutable_json(path,submission)
            def decide(self, current, context):
                if self.used:raise ValueError('submitted proposal already consumed')
                self.used=True
                check_base()
                kwargs={'inspection_executors':session.runner.reconciliation_executors} if self.reconciliation_only else {}
                value=current.composer.compile_proposal(deepcopy(proposal),context,**kwargs)
                if restore_unexecuted_nodes:
                    current._restore_executed_config(value,context,restore_unexecuted_nodes)
                return current._compiled_decision(value,context,source),context.tree
        inspection=bool(proposal.get('edits'))
        for edit in proposal.get('edits',[]):
            payload=edit.get('payload',{});executor=payload.get('config',{}).get('executor_ref')
            if edit.get('operation')!='add_node' or payload.get('depends_on') or executor not in self.runner.reconciliation_executors:
                inspection=False;break
            descriptor=self.runner.registry.resolve(executor,payload.get('capability_ref')).descriptor
            if set(descriptor.effects)-{'filesystem.read'}:inspection=False;break
        Submitted.reconciliation_only=inspection
        from cgkn.state.task_feedback import digest
        rd=self.store.run_dir(project_id,run_id)
        source_identity={}
        if (rd/'goal-config.json').exists():
            from cgkn.state.goal_config import current_goal_config
            source_identity=current_goal_config(self.store,rd)
        submission={'proposal':proposal,'source':source,'base':base,'configuration_identity':digest(source_identity)}
        if restore_unexecuted_nodes:
            submission['restore_unexecuted_nodes']=list(restore_unexecuted_nodes)
        revision=digest(submission);path=rd/'submitted-proposals'/(revision+'.json')
        return self.run(project_id=project_id,run_id=run_id,goal=goal,resume=True,
            planning=Submitted(),cancel=cancel,finish_when_verified=True,decision_limit=1,
            continuation_feedback={'redecision':{'strategy_revision':revision,'reason':source,'evidence_refs':[str(path)]}})

    def _restore_executed_config(self, value, context, node_ids):
        from cgkn.state.task_feedback import digest
        if not context.failure_details.get('pending_admitted_edit'):
            raise ValueError('RESTORE_REQUIRES_UNEXECUTED_TREE_CHANGE')
        state=self.store.load_run(context.project_id,context.run_id)
        authority=self.runner._authority(context.project_id,context.run_id)
        for event in reversed(authority.events()):
            if event['event_type']!='TREE_COMMITTED':
                continue
            prior=CapabilityTree.from_dict(event['data']['tree'])
            if compile_tree(prior,historical_read_only=True).as_dict()==state.execution_dag:
                break
        else:
            raise ValueError('EXECUTED_DAG_HAS_NO_AUTHENTICATED_TREE')
        if set(node_ids) & {edit['node_id'] for edit in value['edits']}:
            raise ValueError('RESTORE_CANNOT_RETRY_OR_EDIT_SAME_NODE')
        audit=value['decision_audit']
        claim=audit['capability_claim']
        gap_id=claim.get('target_gap_id')
        requirements=set(audit.get('requirement_refs',()))
        gaps=dict(self.admission_policy.goal_gaps)
        if not requirements or not gap_id or gap_id not in gaps:
            raise ValueError('RESTORE_REQUIRES_CURRENT_GOAL_BINDING')
        restored=[]
        for node_id in node_ids:
            old=prior.by_id[node_id].as_dict()
            new=context.tree.by_id[node_id].as_dict()
            if (old['config']==new['config'] or
                    {k:v for k,v in old.items() if k!='config'}!={k:v for k,v in new.items() if k!='config'} or
                    state.nodes[node_id].status!='SUCCEEDED'):
                raise ValueError('RESTORE_REQUIRES_SUCCESSFUL_CONFIG_ONLY_NODE: '+node_id)
            bound=old['config'].get('requirement_bindings',{})
            if not requirements.intersection(bound) or bound!=new['config'].get('requirement_bindings',{}):
                raise ValueError('RESTORED_CONFIG_REQUIREMENT_BINDING_CHANGED: '+node_id)
            self.runner._validate_dependencies(context.project_id,context.run_id,[node_id])
            value['edits'].append({'edit_id':'restore-'+digest([value['decision_id'],node_id])[:24],
                'operation':'replace_node','node_id':node_id,
                'payload':{'capability_ref':old['capability_ref'],'config':old['config']},
                'provenance':{'executed_tree_version':event['data']['tree_version'],
                              'executed_dag_hash':digest(state.execution_dag)}})
            restored.append(old['capability_ref'])
        gap=dict(gaps[gap_id])
        gap['capability_ids']=sorted(set(gap['capability_ids'])|set(restored))
        gaps[gap_id]=gap
        self.admission_policy=replace(self.admission_policy,goal_gaps=gaps)
        claim['strategy_capabilities']=sorted(set(claim.get('strategy_capabilities',()))|set(restored))

    def _compiled_decision(self,value,context,source):
        from cgkn.orchestration.admission import AgentDecision
        from cgkn.agent.composer_contract import parse_tree_edit
        from cgkn.state.task_feedback import digest
        return AgentDecision(value['decision_id'],value.get('summary',source),value.get('reason',source),
            tuple(parse_tree_edit(e) for e in value['edits']),not bool(value.get('goal_plan')),False,False,'',
            {'origin':source,'provider_call':False},digest(context.as_dict()),len(json.dumps(context.as_dict())),
            value.get('goal_plan'),value.get('decision_audit',{}))

    def _execute_allocations(self, *, project_id, run_id, tree, summary, constraints, cancel=None):
        """Continue a settled request through ordinary Compiler/Admission and new Permit."""
        authority=self.runner._authority(project_id,run_id)
        seen=set();executions=list(summary.actual_executions)
        while hasattr(self.composer,'worker_allocation_proposal'):
            pending=[]
            for key in summary.actual_executions:
                result=self.store.load_result(project_id,run_id,key)
                if result.metadata.get('worker_allocation_request') and (key,result.attempt_id) not in seen:pending.append(result)
            if not pending:break
            result=pending[0];seen.add((result.node_id,result.attempt_id))
            # A bounded attempt cannot purchase an unbounded negotiation loop.
            if sum(k==result.node_id for k,a in seen)>2:break
            context=AgentDecisionContext(project_id,run_id,tree.goal,100000+len(self.store.load_events(project_id,run_id)),tree,
                tuple(sorted(self.known_capabilities)),self.capability_catalog,summary.as_dict(),{}, {},self.acceptance.view() if self.acceptance else {})
            try:
                value=self.composer.worker_allocation_proposal(context,result)
                decision=self._compiled_decision(value,context,'authenticated Worker allocation')
                operations=tuple({'operation':e.operation,'node_id':e.node_id,'payload':dict(e.payload),
                    'capability_ref':e.payload.get('capability_ref',''),'config':dict(e.payload.get('config',{}))} for e in decision.edits)
                proposal=ProjectProposal(proposal_id=decision.decision_id,project_id=project_id,
                    base_tree_version=self.tree_version,goal_reference=tree.goal,proposed_operations=operations,observed_evidence_refs=(str(self.store.run_dir(project_id,run_id)/'attempts'/result.node_id/(result.attempt_id+'.json')),),
                    repair_strategy=decision.summary,resource_preference='worker request',expected_progress=decision.summary,
                    reason_summary=decision.reason,**dict(decision.decision_audit.get('capability_claim',{})))
                aid,admitted=authority.admit(tree,self.tree_version,proposal,known_capabilities=self.known_capabilities,
                    catalog=self.capability_catalog,policy=self.admission_policy)
                if not admitted.valid:raise ValueError(admitted.code+': '+admitted.message)
                self.runner.validate_graph_transition(project_id=project_id,run_id=run_id,tree=admitted.preview,
                    dag=compile_tree(admitted.preview),retry_node=result.node_id,accept_edits=True)
                tree=authority.commit_tree(aid);self.tree_version=authority.committed_tree()['tree_version']
                self.store.append_event(EventRecord(uuid.uuid4().hex,project_id,run_id,'WORKER_ALLOCATION_GRANTED',node_id=result.node_id,
                    data={'source_attempt':result.attempt_id,'admission_id':aid,'allocation':tree.by_id[result.node_id].as_dict()['config']['worker_allocation']}))
                summary=self.runner.run(project_id=project_id,run_id=run_id,tree=tree,dag=compile_tree(tree),resume=True,
                    retry_node=result.node_id,accept_edits=True,constraints=constraints,cancel=cancel)
                executions.extend(summary.actual_executions)
            except (ValueError,RuntimeError) as exc:
                self.store.append_event(EventRecord(uuid.uuid4().hex,project_id,run_id,'WORKER_ALLOCATION_REJECTED',node_id=result.node_id,
                    data={'source_attempt':result.attempt_id,'error':str(exc),'business_batch_applied':False}))
                break
        return tree,replace(summary,actual_executions=tuple(dict.fromkeys(executions)))

    @observed("project_agent", lambda a: a["self"].store.run_dir(a["project_id"], a["run_id"]), markdown=False)
    def run(self, *, project_id: str, run_id: str, **kwargs) -> ProjectLoopResult:
        # The DAG lock protects execution, but planning also publishes contexts,
        # admissions and checkpoints. Reuse the store's OS lock for that lifetime.
        # A distinct lock avoids recursively acquiring the DAG coordinator lock.
        with (self.store.exclusive_file(self.store.project_dir(project_id) / 'session.lock'),
                self.store.exclusive_file(self.store.run_dir(project_id, run_id) / 'session.lock')):
            campaign = kwargs.pop('campaign', None)
            head=self.store.project_head(project_id)
            if head:
                from cgkn.providers.gateway_client import GatewayCompletionClient
                client=self.composer.client
                while hasattr(client,'client'):
                    client=client.client
                if isinstance(client,GatewayCompletionClient):
                    raise ValueError('PROJECT_LOCAL_RUN_HAS_NO_PROVIDER_AUTHORIZATION')
            if campaign is None:
                self.store.require_standalone_run(project_id, run_id)
            elif head is not None:
                self.store.require_current_project_run(project_id,self.store.active_campaign_run(project_id,run_id))
            elif self.store.succession(project_id, run_id) is not None:
                raise ValueError('CAMPAIGN_ENTRY_REQUIRED: reopen the original Campaign entry')
            prepare=getattr(kwargs.get('planning'), 'prepare_submission', None)
            if prepare is not None:
                prepare()
            project_config = (kwargs.get('continuation_feedback') or {}).get('project_evidence')
            if project_config is not None:
                from cgkn.state.project_evidence import initialize
                if not isinstance(project_config, dict) or set(project_config)-{'authority_id','authority_role'}:
                    raise ValueError('PROJECT_EVIDENCE_CONFIGURATION_INVALID')
                initialize(self.store, project_id, kwargs['goal'], **project_config)
            self._project_evidence_enabled = (self.store.root/project_id/'.project'/'history.json').exists()
            self._campaign = None
            self.composer.campaign_memory = None
            if campaign is not None:
                if self.execution_mode != 'GOVERNED' or kwargs.get('planning') is None:
                    raise ValueError('Campaign requires governed HostPlanningScope')
                if kwargs.get('finish_when_verified'):
                    raise ValueError('Campaign completion requires an Agent terminal decision')
                if kwargs['planning'].max_decisions != self.max_decisions:
                    raise ValueError('Campaign and Host planning decision bounds must match')
                from .campaign import CampaignJournal
                self._campaign = CampaignJournal(self, project_id, run_id, kwargs['goal'], campaign)
                self._campaign.prepare_adaptation(kwargs.get('continuation_feedback'))
                self.composer.campaign_memory = self._campaign
                run_id = self._campaign.execution_run_id
                self._campaign.bind_execution(run_id)
                if self._campaign.state.get('adoption_pending'):
                    if not kwargs.get('resume'):
                        raise ValueError('CAMPAIGN_ADOPTION_REQUIRES_EXPLICIT_RESUME')
                    run_id = self._campaign.adopt()
                if self._campaign.state['status'] == 'STOPPED':
                    from cgkn.runtime.campaign_terminal import check_agent_stop
                    saved = json.loads((self._campaign.root/'stop-check.json').read_text(encoding='utf-8'))
                    action = saved['decision']['campaign_action']
                    check = check_agent_stop(self.store, self.runner._authority(project_id, run_id),
                        reason=action['reason'], evidence_refs=action['evidence_refs'])
                    if check['status'] != 'PASS':
                        raise ValueError('CAMPAIGN_STOP_EVIDENCE_STALE')
                    terminal = json.loads((self._campaign.root/'terminal-result.json').read_text(encoding='utf-8'))
                    self._campaign = None
                    self.composer.campaign_memory = None
                    return ProjectLoopResult('AGENT_STOP', terminal['decision_count'], 0, 0,
                        CapabilityTree.from_dict(terminal['tree']),
                        RunSummary(**terminal['run_summary']) if terminal['run_summary'] else None,
                        terminal['escalation_reason'], terminal['execution_mode'])
                if self._campaign.state['status'] == 'COMPLETE':
                    terminal = json.loads((self._campaign.root / 'terminal-result.json').read_text(encoding='utf-8'))
                    tree = CapabilityTree.from_dict(terminal['tree'])
                    if self.acceptance and self.acceptance.data['plans']:
                        self._refresh_milestone_subjects(self.acceptance.data['plans'][-1])
                    try:
                        self.runner._validate_dependencies(project_id, run_id,
                            [n.id for n in tree.nodes if n.executable])
                    except (ValueError, StateStoreError) as exc:
                        raise ValueError('CAMPAIGN_TERMINAL_EVIDENCE_STALE: ' + str(exc)) from exc
                    if not self._current_completion(project_id, run_id, tree):
                        raise ValueError('CAMPAIGN_TERMINAL_EVIDENCE_STALE: explicit goal revision required')
                    self._campaign = None
                    self.composer.campaign_memory = None
                    return ProjectLoopResult(terminal['status'], terminal['decision_count'], 0, 0,
                        tree, RunSummary(**terminal['run_summary']) if terminal['run_summary'] else None,
                        terminal['escalation_reason'], terminal['execution_mode'])
            # Campaign selection/adoption resolves the live execution first.
            # Predecessor event logs are immutable succession evidence.
            self.store.append_event(EventRecord('owner-'+uuid.uuid4().hex,project_id,run_id,'SESSION_OWNER_STARTED',data={}))
            continuous = self.continuous
            if self._campaign is not None:
                self.continuous = True
            try:
                result = self._run(project_id=project_id, run_id=run_id, **kwargs)
                planning = kwargs.get('planning')
                if getattr(planning, 'submitted_proposal', False):
                    summary = planning.execution_summary
                    rejected = bool(result.failure and 'error_type' in result.failure)
                    execution = {
                        'state': 'EXECUTED' if summary and summary.actual_executions else
                                 'REJECTED' if rejected else 'NOT_EXECUTED',
                        'run_status': summary.status if summary else None,
                        'actual_executions': list(summary.actual_executions) if summary else [],
                        'reused_nodes': list(summary.reused_nodes) if summary else [],
                        'failed_nodes': list(summary.failed_nodes) if summary else [],
                        'blocked_nodes': list(summary.blocked_nodes) if summary else [],
                    }
                    acceptance = self.acceptance.view() if self.acceptance is not None else None
                    result = replace(result, proposal_outcome={
                        'execution': execution,
                        'project_acceptance': {
                            key: acceptance[key] for key in ('complete', 'hard_verdict', 'obligations')
                        } if acceptance is not None else None,
                    })
                if self._campaign is not None:
                    self._campaign.finish(result)
                return result
            finally:
                self.runner.close(project_id,run_id)
                self.continuous = continuous
                self._campaign = None
                self.composer.campaign_memory = None

    def _run(self, *, project_id: str, run_id: str, goal: str, constraints: tuple[str, ...] = (), continuation_feedback: dict[str, Any] | None = None, resume: bool = False, project_intent: dict[str, Any] | None = None, cancel=None, finish_when_verified: bool = False, planning=None, decision_limit: int | None = None) -> ProjectLoopResult:
        authority=self.runner._authority(project_id,run_id) if self.execution_mode=='GOVERNED' else None
        if self.execution_mode=='LEGACY':
            from veriarbor.governance import require_legacy
            self.store.append_event(EventRecord(str(uuid.uuid4()),project_id,run_id,'LEGACY_EXECUTION_WARNING',
                data=require_legacy(project_id=project_id,run_id=run_id)))
        if resume and hasattr(self.composer,'consume_user_changes'):
            if self.composer.consume_user_changes():
                goal=getattr(self.composer,'goal_config',{}).get('root_goal',goal)
        project_intent = self._bind_intent(project_id, run_id, goal, project_intent, constraints)
        if project_intent:
            declared_constraints = tuple(project_intent['constraints'])
            constraints = declared_constraints
        tree = CapabilityTree(goal, ())
        summary: RunSummary | None = None
        failure_details: dict[str, Any] = {}
        worker_calls = 0
        agent_calls = 0
        execution_results: dict[str, Any] = {}
        checkpoint = self.store.run_dir(project_id, run_id) / 'agent_checkpoint.json'
        # A saved incomplete planning response is also an unknown paid
        # attempt. Re-entering the session must not silently replace it with
        # a new declaration merely because no executable graph was committed.
        event_path = checkpoint.parent / 'events.jsonl'
        if event_path.exists():
            unresolved = [e for e in self.store.load_events(project_id, run_id)
                          if e.event_type == 'AGENT_DECISION_REJECTED'
                          and e.data.get('protocol_error', {}).get('outcome_unknown')]
            if unresolved:
                definition = checkpoint.parent / 'capability_tree.json'
                if definition.exists():
                    tree = CapabilityTree.from_dict(json.loads(definition.read_text(encoding='utf-8')))
                return ProjectLoopResult('BLOCKED', 0, 0, 0, tree, None,
                    'PLANNER_OUTCOME_UNKNOWN: reconcile saved response and accounting before continuation; '
                    + unresolved[-1].event_id, execution_mode=self.execution_mode.value)
        first = 1
        restore_graph = resume
        if resume and not self.continuous:
            root=self.store.run_dir(project_id,run_id)
            # Configuration/intent may be durably registered before the first
            # planning call creates a graph. Only an untouched execution authority
            # can cold-start here; a missing committed graph remains corruption.
            if not (root/'capability_tree.json').exists() and authority is not None:
                events=authority.events()
                if authority.committed_tree() is None and not any(
                        e['event_type']=='NODE_PERMIT_ISSUED' for e in events):
                    restore_graph=False
        if restore_graph and not self.continuous:
            # Continue the canonical graph, never infer executable state from a report.
            root=self.store.run_dir(project_id,run_id)
            tree=CapabilityTree.from_dict(self.store.load_document(project_id,run_id,'capability_tree.json'))
            if tree.goal!=goal and not getattr(self.composer,'accepts_historical_goal',lambda *_:False)(tree.goal,goal):raise ValueError('resume goal changed without committed revision')
            if authority:
                committed=authority.validate_tree(tree)
                self.tree_version=committed['tree_version']
            if (root/'run_state.json').exists():
                state=self.store.load_run(project_id,run_id)
                pending_admitted_edit=compile_tree(tree).as_dict()!=state.execution_dag
                if pending_admitted_edit:
                    # Admission can commit a repair proposal before DAG reuse
                    # validation rejects its missing retry. Keep both records:
                    # a trusted explicit redecision may repair that proposal,
                    # but must not rewrite or execute the older RunState here.
                    committed=authority.committed_tree() if authority else None
                    if (not (continuation_feedback or {}).get('redecision') or not committed or
                            CapabilityTree.from_dict(committed['tree']).as_dict()!=tree.as_dict()):
                        raise ValueError('resume graph mismatch')
                    if any(n.status in {'RUNNING','UNKNOWN'} for n in state.nodes.values()):
                        raise ValueError('resume pending edit has unresolved execution')
                    failure_details={'pending_admitted_edit':'Tree edit was admitted but did not commit to execution DAG. Repair proposal with explicit affected-subgraph retry; do not infer new execution.'}
                    summary=RunSummary(project_id,run_id,'BLOCKED',len(state.nodes),(),(),
                        tuple(k for k,v in state.nodes.items() if v.status=='FAILED'),
                        tuple(k for k,v in state.nodes.items() if v.status=='BLOCKED'),0,
                        execution_mode=self.execution_mode.value)
                else:
                    tree,summary=self._recover_interrupted(project_id,run_id,tree,summary)
                    failure_details=self._failure_details(project_id,run_id,summary)
            elif any(n.executable for n in tree.nodes):
                raise ValueError('resume executable graph has no run state')
        if resume and not self.continuous:
            # Rejected proposals can exist before the first committed graph.
            root=self.store.run_dir(project_id,run_id)
            decisions=list((root/'agent').glob('decision-*.json'))
            first=1+max([int(p.stem.removeprefix('decision-')) for p in decisions] or [0])
        if self.continuous and not checkpoint.exists() and authority and self.store.project_head(project_id):
            if self._campaign:
                first=self._campaign.state['active_execution_first_decision']
            current=authority.committed_tree()
            if current:
                tree=CapabilityTree.from_dict(current['tree'])
                self.tree_version=current['tree_version']
                if (checkpoint.parent/'run_state.json').exists():
                    tree,summary=self._recover_interrupted(project_id,run_id,tree,summary)
                    failure_details=self._failure_details(project_id,run_id,summary)
        if self.continuous and checkpoint.exists():
            prior = json.loads(checkpoint.read_text(encoding='utf-8'))
            if prior['goal'] != goal and not getattr(self.composer,'accepts_historical_goal',lambda *_:False)(prior['goal'],goal): raise ValueError('checkpoint goal changed without committed revision')
            tree = CapabilityTree.from_dict(prior['tree'])
            summary = RunSummary(**prior['summary']) if prior['summary'] else None
            failure_details, execution_results = prior['failure_details'], prior['execution_results']
            worker_calls, first = prior['worker_calls'], prior['next_decision']
            self.tree_version = int(prior.get('tree_version', self.tree_version))
            for key,value in prior.get('composer_state',{}).items():
                if key in {'_previous_action','_blocked_action','_observation_repeats','_alternative_used','_stagnation_count','_stagnation_signature','_artifact_hash','_frontier_fingerprint','_frontier_rounds','_frontier_models'}:setattr(self.composer,key,value)
            # A committed graph can outlive an older Agent checkpoint even
            # when the next decision file does not exist (legacy admission
            # failure or interruption between checkpoints). The run store is
            # execution authority; never silently discard either graph branch.
            committed_graph_recovered = False
            if (checkpoint.parent/'run_state.json').exists():
                committed = self.store.load_run(project_id, run_id)
                planned_ids = {node.id for node in compile_tree(tree, historical_read_only=True).nodes}
                committed_ids = set(committed.nodes)
                if committed_ids - planned_ids:
                    if planned_ids - committed_ids:
                        raise RuntimeError('RECOVERY_GRAPH_DIVERGED: preserve uncommitted intent and reconcile both graph branches')
                    import base64, hashlib
                    original_checkpoint = checkpoint.read_bytes()
                    checkpoint_hash = hashlib.sha256(original_checkpoint).hexdigest()
                    snapshot = checkpoint.parent/'recovery'/('agent-checkpoint-'+checkpoint_hash+'.json')
                    self.store.immutable_json(snapshot, {'encoding':'base64','sha256':checkpoint_hash,
                        'content':base64.b64encode(original_checkpoint).decode('ascii')})
                    tree, summary = self._recover_interrupted(project_id, run_id, tree, summary)
                    committed_graph_recovered = True
                    if summary:
                        failure_details = {**failure_details, **self._failure_details(project_id, run_id, summary)}
                    self.store.append_event(EventRecord(str(uuid.uuid4()), project_id, run_id,
                        'AGENT_COMMITTED_GRAPH_RECONCILED', data={'checkpoint_snapshot_ref':str(snapshot),
                            'original_checkpoint_sha256':checkpoint_hash,
                            'adopted_committed_nodes':sorted(committed_ids-planned_ids),
                            'automatic_replay':False,'authority':'FileRunStore.execution_dag'}))
            if (checkpoint.parent/'agent'/f'decision-{first:02d}.json').exists():
                # A decision may have been persisted immediately before process
                # loss. Never send it again or replay an unknown side effect.
                if not committed_graph_recovered:
                    tree, summary = self._recover_interrupted(project_id, run_id, tree, summary)
                if summary: failure_details = self._failure_details(project_id, run_id, summary)
                failure_details['checkpoint_recovery'] = {'decision_ref': f'agent/decision-{first:02d}.json', 'instruction': 'The saved graph is authoritative. A persisted decision may not have committed. Inspect current graph and results; changing a succeeded node requires retry_node on that node, not only its descendant. Do not replay successful work unnecessarily.'}
                rejection = [e for e in self.store.load_events(project_id, run_id)
                             if e.event_type=='AGENT_DECISION_REJECTED' and e.data.get('decision_number')==first]
                if rejection:
                    failure_details['decision_validation']={k:rejection[-1].data[k] for k in ('error','error_type','protocol_error','raw_evidence','failure_stage','violations','allowed_controls','allowed_operations','next_action_hint','direct_retry_allowed','proposal_fingerprint','preconditions_fingerprint','repeat_count') if k in rejection[-1].data}
                first += 1
        if resume or self.continuous and checkpoint.exists():
            # Old diagnostics remain evidence, not instructions under a newer
            # committed requirement/source contract. Actual execution failures
            # above remain live until their affected artifacts are repaired.
            events=self.store.load_events(project_id,run_id)
            rejected=[i for i,e in enumerate(events) if e.event_type=='AGENT_DECISION_REJECTED']
            revisions=[i for i,e in enumerate(events) if e.event_type in {'GOAL_CONFIG_EXTENDED','GOAL_CONFIG_REVISED','GOAL_FRAMEWORK_REVISED'}]
            if rejected and revisions and max(revisions)>max(rejected) and 'decision_validation' in failure_details:
                old=failure_details.pop('decision_validation')
                failure_details['historical_decision_validation']={'event_id':events[max(rejected)].event_id,
                    'raw_evidence':old.get('raw_evidence'), 'applicability':'superseded planning contract; inspect current schema and requirements, historical rejection is retained'}
        if self.acceptance and (resume or self.continuous and checkpoint.exists()):
            if self.acceptance.data['plans']:
                self._refresh_milestone_subjects(self.acceptance.data['plans'][-1])
                self._reconcile_completed_checks(project_id, run_id)
        if continuation_feedback:
            failure_details["continuation_requirements"] = dict(continuation_feedback)
        root = self.store.run_dir(project_id, run_id)
        if (root/'events.jsonl').exists():
            events = self.store.load_events(project_id, run_id)
        elif (root/'run_state.json').exists() or any((root/'agent').glob('decision-*.json')):
            raise StateStoreError('existing execution history has no event log; reconcile evidence before continuation')
        else:
            events = ()
        previous_progress = next((dict(e.data) for e in reversed(events)
                                  if e.event_type == 'PROJECT_PROGRESS'), {})
        admission_repeats={};admission_limits={};finish_rejections=0;empty_blocked_runs=0
        redecision_boundaries={'AGENT_CONTINUATION_REDECISION','GOAL_CONFIG_EXTENDED','GOAL_CONFIG_REVISED'}
        for event in events:
            if event.event_type in redecision_boundaries or (event.event_type=='PROJECT_PROGRESS' and event.data.get('progress_observed')):
                admission_repeats.clear();finish_rejections=0
                if event.event_type in redecision_boundaries:empty_blocked_runs=0
            elif event.event_type=='PROJECT_EXECUTION_CHECKPOINT':empty_blocked_runs=event.data['consecutive_empty_blocked_runs']
            elif event.event_type=='AGENT_FINISH_REJECTED':finish_rejections+=1
            elif event.event_type=='AGENT_DECISION_REJECTED':
                protocol=event.data.get('protocol_error',{})
                key=_rejection_key(event.data)
                admission_repeats[key]=admission_repeats.get(key,0)+1
                admission_limits[key]=3 if protocol.get('fingerprint') else 2
        unknown_nodes = self._unresolved_execution_nodes(project_id, run_id)
        if unknown_nodes and not getattr(planning,'reconciliation_only',False):
            return ProjectLoopResult('BLOCKED', 0, 0, worker_calls, tree, summary,
                'EXECUTION_OUTCOME_UNKNOWN: reconcile saved receipts before further planning; '
                + ','.join(unknown_nodes), execution_mode=self.execution_mode.value)
        redecision=(continuation_feedback or {}).get('redecision')
        if redecision is not None:
            import re
            if (not resume or not isinstance(redecision,dict) or set(redecision)!={'strategy_revision','reason','evidence_refs'}
                    or not re.fullmatch('[0-9a-f]{64}',str(redecision.get('strategy_revision','')))
                    or not isinstance(redecision.get('reason'),str) or not redecision['reason'].strip()
                    or not isinstance(redecision.get('evidence_refs'),list) or not redecision['evidence_refs']
                    or any(not isinstance(ref,str) or not ref.strip() for ref in redecision['evidence_refs'])):
                raise ValueError('explicit resume redecision requires revision, reason and evidence refs')
            if any(e.event_type=='AGENT_CONTINUATION_REDECISION' and e.data.get('strategy_revision')==redecision['strategy_revision'] for e in events):
                raise ValueError('redecision revision already consumed; do not reset repeated-failure protection')
            self.store.append_event(EventRecord(str(uuid.uuid4()),project_id,run_id,'AGENT_CONTINUATION_REDECISION',data=dict(redecision)))
            admission_repeats.clear();finish_rejections=0;empty_blocked_runs=0
        pending_context = root/'agent'/f'context-{first:02d}.json'
        pending_decision = root/'agent'/f'decision-{first:02d}.json'
        while pending_context.exists() and not pending_decision.exists():
            if not redecision:
                return ProjectLoopResult('BLOCKED', 0, 0, worker_calls, tree, summary,
                    'PLANNER_CONTEXT_INTERRUPTED: inspect original request/accounting and explicitly redecide; '
                    + pending_context.name, execution_mode=self.execution_mode.value)
            import hashlib
            self.store.append_event(EventRecord(str(uuid.uuid4()), project_id, run_id,
                'AGENT_INTERRUPTED_CONTEXT_RETAINED', data={
                    'decision_number': first, 'context_ref': str(pending_context),
                    'context_sha256': hashlib.sha256(pending_context.read_bytes()).hexdigest(),
                    'strategy_revision': redecision['strategy_revision'],
                    'evidence_refs': redecision['evidence_refs'],
                    'disposition': 'New decision identity; original provider outcome/accounting unchanged'}))
            failure_details['interrupted_planning'] = {
                'context_ref': str(pending_context), 'decision_number': first,
                'instruction': 'Previous planning attempt was interrupted. Preserve its evidence; inspect current canonical receipts before this explicitly authorized new decision.'}
            first += 1
            pending_context = root/'agent'/f'context-{first:02d}.json'
            pending_decision = root/'agent'/f'decision-{first:02d}.json'
        if empty_blocked_runs>=2 and self._campaign is None:
            return ProjectLoopResult('BLOCKED',0,0,worker_calls,tree,summary,
                'DAG_NO_EXECUTABLE_PROGRESS: repeated runs execute no nodes because prerequisites remain blocked; explicit redecision required', execution_mode=self.execution_mode.value)
        if self._campaign is None and any(not key.startswith('BOUND:') and count>=admission_limits.get(key,2) for key,count in admission_repeats.items()):
            return ProjectLoopResult('BLOCKED',0,0,worker_calls,tree,summary,
                'ADMISSION_NO_PROGRESS: repeated contract rejection; explicit strategy correction required', execution_mode=self.execution_mode.value)
        if finish_rejections>=2 and self._campaign is None:
            return ProjectLoopResult('BLOCKED',0,0,worker_calls,tree,summary,
                'FINISH_NO_PROGRESS: repeated finish without current independent acceptance', execution_mode=self.execution_mode.value)
        if decision_limit is not None and (isinstance(decision_limit,bool) or not isinstance(decision_limit,int) or not 1 <= decision_limit <= self.max_decisions):
            raise ValueError("invalid bounded decision limit")
        submitted = getattr(planning,'submitted_proposal',False)
        for number in itertools.count(first) if self.continuous and decision_limit is None else range(first, first+(decision_limit or self.max_decisions)):
            if hasattr(self.composer,'consume_user_changes'):self.composer.consume_user_changes()
            if self.acceptance and self.acceptance.data['plans']:
                self._refresh_milestone_subjects(self.acceptance.data['plans'][-1])
            if self.continuous:
                self.store.atomic_json(checkpoint, {'goal': goal, 'tree': tree.as_dict(),
                    'summary': summary.as_dict() if summary else None, 'failure_details': failure_details,
                    'execution_results': execution_results, 'worker_calls': worker_calls, 'next_decision': number,
                    'tree_version': self.tree_version,
                    'composer_state':{k:getattr(self.composer,k) for k in ('_previous_action','_blocked_action','_observation_repeats','_alternative_used','_stagnation_count','_stagnation_signature','_artifact_hash','_frontier_fingerprint','_frontier_rounds','_frontier_models') if hasattr(self.composer,k)}})
                if (self._campaign is not None
                        and number >= self._campaign.state.get('active_execution_first_decision', 1) + self.max_decisions):
                    run_id, summary = self._campaign.successor(tree, summary, number, failure_details, execution_results)
                    root = self.store.run_dir(project_id, run_id)
                    checkpoint = root/'agent_checkpoint.json'
                    authority = self.runner._authority(project_id, run_id)
                if number > first and (number-1) % self.max_decisions == 0:
                    self.store.append_event(EventRecord(str(uuid.uuid4()), project_id, run_id, 'AGENT_CHECKPOINT_CONTINUED', data={'next_decision': number}))
            if cancel is not None and cancel.is_set():
                self.store.append_event(EventRecord(str(uuid.uuid4()), project_id, run_id,
                    'SESSION_STOPPED', data={'next_decision': number, 'boundary': 'before_planner',
                                             'remote_stop_confirmed': False}))
                return ProjectLoopResult('STOPPED', number-1, agent_calls, worker_calls,
                    tree, summary, 'cooperative stop requested', execution_mode=self.execution_mode.value)
            if self._campaign is not None:
                self._campaign.begin(number, tree, failure_details, execution_results)
            # A submitted action needs its own result even if the previous
            # version remains independently verified.
            if finish_when_verified and not submitted and not getattr(planning,'goal_plan_only',False) and self._current_completion(project_id, run_id, tree):
                self.store.append_event(EventRecord(str(uuid.uuid4()), project_id, run_id,
                    'SESSION_GOALS_VERIFIED', data={'planner_called': False,
                                                   'authority': 'GoalAcceptance and current parent projection'}))
                return ProjectLoopResult('GOALS_VERIFIED', number-1, agent_calls, worker_calls,
                    tree, summary, execution_mode=self.execution_mode.value)
            if summary and summary.failed_nodes and not getattr(planning,'submitted_proposal',False):
                state = self.store.load_run(project_id, run_id)
                if not any(row.status in {'PENDING','RUNNING'} for row in state.nodes.values()):
                    reasons = [self.runner.retry_block_reason(project_id,run_id,tree.by_id[node])
                               for node in summary.failed_nodes]
                    if all(reasons):
                        return ProjectLoopResult('BLOCKED', number-1, agent_calls, worker_calls,
                            tree, summary, 'DETERMINISTIC_RETRY_BLOCKED: '+', '.join(reasons),
                            execution_mode=self.execution_mode.value)
            previous_progress, visible_progress = self._record_progress(project_id, run_id, number, tree, previous_progress)
            if previous_progress.get('progress_observed'):
                admission_repeats.clear();finish_rejections=0
            try:
                # Execution refreshes observations, not the user-authorized continuation scope.
                # Reattach the explicit continuation to every decision; current acceptance remains separate.
                if continuation_feedback:
                    failure_details["continuation_requirements"] = dict(continuation_feedback)
                feedback_authority = (self.runner._authority(project_id,run_id)
                                      if self.execution_mode == 'GOVERNED' else None)
                feedback = TaskFeedback(self.store, project_id, run_id, authority=feedback_authority)
                context = AgentDecisionContext(project_id, run_id, goal, number, tree, tuple(sorted(self.known_capabilities)), self.capability_catalog, summary.as_dict() if summary else {}, failure_details, execution_results, self.acceptance.view() if self.acceptance else {}, {**feedback.context(), "capability_observations": feedback.statistics(self.acceptance), 'progress_receipt':visible_progress}, self.runner.knowledge.retrieve(self.known_capabilities) if getattr(self.runner, "knowledge", None) else {}, project_intent)
                if self._campaign is not None:
                    context = replace(context, task_feedback={**context.task_feedback,
                        'campaign': self._campaign.context()})
                    from .context_adaptation import public_materials
                    materials = public_materials(self._campaign.state, self.store)
                    if materials:
                        context = replace(context, retrieved_knowledge={**context.retrieved_knowledge,
                            'public_artifacts':{**context.retrieved_knowledge.get('public_artifacts',{}), **materials}})
                if self._project_evidence_enabled:
                    from cgkn.state.project_evidence import agent_view
                    current_context = context.task_feedback.get('campaign', {}).get('context_adaptation', {}).get('context', {}).get('context_identity')
                    object_id = context.task_feedback.get('campaign', {}).get('context_adaptation', {}).get('context', {}).get('features', {}).get('object_id')
                    project_view = agent_view(self.store, project_id, goal, current_context, object_id)
                    from .context_adaptation import project_routing_view
                    project_view.update(project_routing_view(self.store,project_id,project_view,current_context,object_id))
                    context = replace(context, task_feedback={**context.task_feedback, 'project_evidence':project_view})
                if self.admission_policy and self.admission_policy.capability_contracts:
                    from cgkn.adapters.veriarbor.capability_adapter import load as capability_state
                    from veriarbor.capability import GoalGap
                    gaps = [dict(raw, priority=GoalGap(**raw).priority,
                                 requires_diagnosis=GoalGap(**raw).requires_diagnosis)
                            for raw in previous_progress.get('goal_evidence', {}).get('gaps', {}).values()]
                    context = replace(context, task_feedback={**context.task_feedback, 'capability_governance': {
                        'contracts': dict(self.admission_policy.capability_contracts),
                        'goal_gaps': (sorted((g for g in gaps if g['priority'] is None), key=lambda g:g['gap_id'])
                            + sorted((g for g in gaps if g['priority'] is not None), key=lambda g:(-g['priority'],g['gap_id']))),
                        'diagnostic_gap_ids': [g['gap_id'] for g in gaps if g['requires_diagnosis']],
                        'gates': {key: row.get('gates', {}) for key, row in
                                  capability_state(self.store, project_id, run_id)['nodes'].items()},
                        'proposal_instruction': 'For executable edits supply decision_audit.capability_claim: '
                            'target_capability_id, target_gap_id, strategy_capabilities; '
                            'UNKNOWN gaps require diagnosis with current independent evidence before optimization; '
                            'bounded exploration must name a declared metric/control/check as exploration_measure.'}})
                if self.skill_matcher is not None:
                    index = [row for row in self.skill_matcher.registry.index()
                             if row['scope'] == 'SHARED' or row['project_id'] == project_id]
                    context = replace(context, retrieved_knowledge={**context.retrieved_knowledge,
                                                                  'skill_index': index})
                # Local declarations are provisional until the original Admission
                # and graph transition accept the entire proposal.
                declaration_before = (deepcopy(self.admission_policy), set(self.known_capabilities),
                                      deepcopy(self.capability_catalog))
                current_preconditions=rejection_identity({},context,self.admission_policy.as_dict() if self.admission_policy else None)['preconditions_fingerprint']
                if self._campaign is None and any(key.startswith('BOUND:'+current_preconditions+':') and count>=admission_limits.get(key,2) for key,count in admission_repeats.items()) and not (
                    hasattr(self.composer.client,'can_upgrade_rejected_decision') and
                    self.composer.client.can_upgrade_rejected_decision(self.composer.config)):
                    return ProjectLoopResult('BLOCKED',number-1,agent_calls,worker_calls,tree,summary,
                        'ADMISSION_NO_PROGRESS: unchanged rejected proposal and formal preconditions; inspect actionable feedback',execution_mode=self.execution_mode.value)
                self.store.immutable_json(root/'agent'/f'context-{number:02d}.json', context.as_dict())
                try:
                    decision = None
                    if self.skill_matcher is not None and self.skill_task and not getattr(planning,'submitted_proposal',False):
                        from cgkn.adapters.veriarbor.capability_adapter import skill_decision
                        trial=getattr(self,'skill_trial',None)
                        manifest=self.skill_lifecycle.trial_manifest(trial,project_id=project_id,task=self.skill_task) if trial else None
                        decision = skill_decision(self.skill_matcher,self.skill_task,context,compiler=self.composer,manifest=manifest,trial=bool(trial))
                    if decision is None:
                        agent_calls += int(not getattr(planning,'submitted_proposal',False))
                        if planning is None:
                            decision = self._await_planning(lambda:self.composer.decide(context),context,cancel)
                        else:
                            decision, tree = self._await_planning(lambda:planning.decide(self,context),context,cancel)
                except RuntimeError as exc:
                    if self._campaign is not None and (getattr(exc, 'outcome_unknown', False)
                            or str(exc).startswith('PLANNER_OUTCOME_UNKNOWN')):
                        self.store.append_event(EventRecord(str(uuid.uuid4()), project_id, run_id,
                            'AGENT_DECISION_REJECTED', data={'decision_number':number,
                                'error_type':'PLANNER_OUTCOME_UNKNOWN', 'error':str(exc),
                                'protocol_error':{'outcome_unknown':True}}))
                        return ProjectLoopResult('BLOCKED', number, agent_calls, worker_calls, tree, summary,
                            'PLANNER_OUTCOME_UNKNOWN: existing reservation and Permit require reconciliation',
                            execution_mode=self.execution_mode.value)
                    if str(exc).startswith("PROVIDER_BUDGET_EXHAUSTED"):
                        self.store.append_event(EventRecord(
                            str(uuid.uuid4()), project_id, run_id, "BUDGET_BLOCKED",
                            data={"decision_number": number, "stage": "planner",
                                  "message": str(exc)}))
                        return ProjectLoopResult(
                            'BLOCKED', number, agent_calls, worker_calls, tree, summary,
                            'BUDGET_BLOCKED: provider budget denied; no further planning or worker calls', execution_mode=self.execution_mode.value)
                    raise
            except (AgentDecisionValidationError, ContractError) as exc:
                feedback = exc.feedback if isinstance(exc, AgentDecisionValidationError) else {
                    'error_type':type(exc).__name__, 'error':str(exc), 'protocol_error':exc.as_dict(),
                    'raw_response':getattr(exc,'raw_response',None),
                    'raw_evidence':exc.as_dict()}
                if isinstance(exc,AgentDecisionValidationError):
                    try:raw_value=json.loads(feedback.get('raw_response',''))
                    except (ValueError,TypeError):raw_value=feedback.get('raw_response','')
                    feedback.update(rejection_identity(raw_value,context,declaration_before[0].as_dict() if declaration_before[0] else None))
                key=_rejection_key(feedback)
                feedback['repeat_count']=admission_repeats.get(key,0)+1
                if self._campaign is not None:
                    feedback = self._campaign.raw_action(feedback, tree)
                failure_details = {**failure_details, "decision_validation": feedback}
                self.store.save_agent_decision(project_id, run_id, number, {"rejected": True, **feedback})
                self.store.append_event(EventRecord(str(uuid.uuid4()), project_id, run_id, "AGENT_DECISION_REJECTED", data={"decision_number": number, **feedback}))
                protocol=feedback.get('protocol_error',{})
                key=_rejection_key(feedback)
                admission_repeats[key]=admission_repeats.get(key,0)+1
                if protocol.get('correction_path_terminated') and self._campaign is None:
                    return ProjectLoopResult('BLOCKED',number,agent_calls,worker_calls,tree,summary,
                        (protocol.get('failure_domain','ADMISSION')+': '+protocol.get('code','UNKNOWN'))
                        if protocol.get('failure_domain') else 'ADMISSION_STRATEGY_EXHAUSTED: identical invalid proposal reached bounded correction limit', execution_mode=self.execution_mode.value)
                limit = 3 if protocol.get('fingerprint') else 2
                admission_limits[key] = limit
                if admission_repeats[key]>=limit and self._campaign is None and not (
                    hasattr(self.composer.client,'can_upgrade_rejected_decision') and
                    self.composer.client.can_upgrade_rejected_decision(self.composer.config)):
                    return ProjectLoopResult('BLOCKED',number,agent_calls,worker_calls,tree,summary,
                        'ADMISSION_NO_PROGRESS: repeated contract rejection; explicit strategy correction required', execution_mode=self.execution_mode.value)
                continue
            self.store.save_agent_decision(project_id, run_id, number, decision.as_dict())
            self.store.append_event(EventRecord(str(uuid.uuid4()), project_id, run_id, "AGENT_DECISION", data={"decision_id": decision.decision_id, "decision_number": number, "summary": decision.summary, "request_run": decision.request_run, "finish": decision.finish, "needs_escalation": decision.needs_escalation, "context_hash": decision.context_hash}))
            if decision.needs_escalation:
                self.admission_policy, self.known_capabilities, self.capability_catalog = declaration_before
                if self._project_evidence_enabled:
                    from cgkn.state.project_evidence import propose
                    proposal = decision.decision_audit.get('project_evidence')
                    questions = (proposal or {}).get('surface',{}).get('questions',
                        context.task_feedback['project_evidence']['questions'])
                    try:
                        if questions and not any(q['irreversible'] and q['impact']>=.8 for q in questions):
                            raise ValueError('NONBLOCKING_PREFERENCE_REQUIRES_SAFE_FALLBACK')
                        if proposal is not None:
                            if decision.edits or decision.campaign_action or decision.goal_plan:
                                raise ValueError('PROJECT_METADATA_REQUIRES_EXCLUSIVE_DECISION')
                            if any(ref not in context.task_feedback['project_evidence']['pending_refs']
                                    for ref in proposal.get('consume_refs', [])):
                                raise ValueError('CANNOT_ACK_UNOBSERVED_PREFERENCE')
                            propose(self.store, project_id, goal, proposal,
                                decision_id=run_id+':'+decision.decision_id, commit=True,
                                verify_execution=lambda raw:self._verify_project_evidence_result(project_id, raw),
                                routing_candidates=context.task_feedback['project_evidence']['evidence_routes'])
                    except ValueError as exc:
                        failure_details['decision_validation'] = {'error_type':'PreferenceBoundaryRejected','error':str(exc)}
                        self.store.append_event(EventRecord(str(uuid.uuid4()),project_id,run_id,'AGENT_DECISION_REJECTED',
                            data={'decision_number':number,**failure_details['decision_validation']}))
                        continue
                    if questions:
                        return ProjectLoopResult('WAITING_FOR_PREFERENCE',number,agent_calls,worker_calls,tree,summary,
                            decision.escalation_reason,execution_mode=self.execution_mode.value)
                return ProjectLoopResult('AGENT_INPUT_REQUIRED' if self._campaign is not None else 'BLOCKED', number, agent_calls, worker_calls, tree, summary, decision.escalation_reason, execution_mode=self.execution_mode.value)
            if self._campaign is not None:
                known_failure = self._campaign.action(decision, tree)
                if known_failure:
                    self.admission_policy, self.known_capabilities, self.capability_catalog = declaration_before
                    failure_details['decision_validation'] = known_failure
                    self.store.append_event(EventRecord(str(uuid.uuid4()), project_id, run_id,
                        'AGENT_DECISION_REJECTED', data={'decision_number': number, **known_failure}))
                    continue
            retry_nodes = [edit.node_id for edit in decision.edits if edit.operation == "retry_node"]
            retry_node = tuple(dict.fromkeys(retry_nodes)) if len(retry_nodes)>1 else retry_nodes[0] if retry_nodes else None
            try:
                project_proposal = decision.decision_audit.get('project_evidence')
                if project_proposal is not None:
                    if not self._project_evidence_enabled:
                        raise ValueError('PROJECT_EVIDENCE_NOT_ENABLED')
                    from cgkn.state.project_evidence import propose
                    if set(project_proposal)-{'consume_refs'} and (decision.edits or decision.request_run or decision.finish or decision.campaign_action):
                        raise ValueError('PROJECT_METADATA_REQUIRES_EXCLUSIVE_DECISION')
                    observed = context.task_feedback['project_evidence']['pending_refs']
                    if any(ref not in observed for ref in project_proposal.get('consume_refs', [])):
                        raise ValueError('CANNOT_ACK_UNOBSERVED_PREFERENCE')
                    propose(self.store, project_id, goal, project_proposal,
                        decision_id=run_id+':'+decision.decision_id,
                        verify_execution=lambda raw:self._verify_project_evidence_result(project_id, raw),
                        routing_candidates=context.task_feedback['project_evidence']['evidence_routes'])
                if self._campaign is not None:
                    self._campaign.validate_action(decision)
                if self._campaign is not None and decision.finish and decision.edits:
                    raise ValueError('Campaign finalization cannot also create or change work; execute and observe it first')
                if decision.goal_plan and decision.edits:
                    raise ValueError('commit goal plan and executable edits in separate validated decisions; no half-updated plan/graph')
                if self.acceptance and not self.acceptance.data['plans']:
                    if any(self.capability_catalog.get(edit.payload.get('capability_ref',''),{}).get('produces_artifacts') for edit in decision.edits):
                        raise ValueError('register requirement-linked goal plan before producer work; inspection can proceed')
                if self.admission_policy is not None and decision.edits:
                    operations = []
                    for edit in decision.edits:
                        payload = dict(edit.payload)
                        operations.append({
                            "operation": edit.operation, "node_id": edit.node_id,
                            "capability_ref": payload.get("capability_ref", ""),
                            "parent_id": payload.get("parent_id", ""),
                            "depends_on": list(payload.get("depends_on") or ()),
                            "config": dict(payload.get("config") or {}),
                            "payload": payload,
                        })
                    proposal = ProjectProposal(
                        proposal_id=decision.decision_id, project_id=project_id,
                        base_tree_version=self.tree_version, goal_reference=goal,
                        observed_evidence_refs=tuple(str(x) for x in
                            (failure_details.get("evidence_refs") or ())),
                        proposed_operations=tuple(operations),
                        repair_strategy=decision.summary,
                        resource_preference="embedded-planner",
                        expected_progress=decision.summary,
                        reason_summary=decision.reason or decision.summary,
                        **dict(decision.decision_audit.get('capability_claim', {})),
                    )
                    if authority:
                        admission_id,admitted=authority.admit(tree,self.tree_version,proposal,
                            known_capabilities=self.known_capabilities,catalog=self.capability_catalog,
                            policy=self.admission_policy)
                    else:
                        admitted = admit_proposal(tree, self.tree_version, proposal,
                                                  known_capabilities=self.known_capabilities,
                                                  catalog=self.capability_catalog,
                                                  policy=self.admission_policy)
                    self.store.append_event(EventRecord(
                        str(uuid.uuid4()), project_id, run_id,
                        "PROJECT_PROPOSAL_ADMITTED" if admitted.valid else "PROJECT_PROPOSAL_REJECTED",
                        data={"decision_number": number, "proposal_id": proposal.proposal_id,
                              "base_tree_version": proposal.base_tree_version,
                              "code": admitted.code, "message": admitted.message,
                              "details": dict(admitted.details)}))
                    if not admitted.valid:
                        self.admission_policy, self.known_capabilities, self.capability_catalog = declaration_before
                        feedback = {"error_type": "AdmissionRejected", "error": admitted.message,
                                    "decision_ref": f"agent/decision-{number:02d}.json",
                                    "admission_code": admitted.code,
                                    "admission_details": dict(admitted.details)}
                        feedback.update(decision_failure_feedback(decision.as_dict(),self.composer.decision_schema or AGENT_SCHEMA,'ADMISSION',reason=admitted.code+': '+admitted.message))
                        feedback.update(rejection_identity(decision.as_dict(),context,declaration_before[0].as_dict()))
                        key=_rejection_key(feedback)
                        feedback['repeat_count']=admission_repeats.get(key,0)+1
                        failure_details = {**failure_details, "decision_validation": feedback}
                        self.store.append_event(EventRecord(str(uuid.uuid4()), project_id, run_id,
                            "AGENT_DECISION_REJECTED", data={"decision_number": number, **feedback}))
                        admission_repeats[key] = admission_repeats.get(key, 0) + 1
                        if admission_repeats[key] >= 2 and self._campaign is None:
                            return ProjectLoopResult('BLOCKED', number, agent_calls, worker_calls, tree, summary,
                                'ADMISSION_NO_PROGRESS: repeated admission rejection; ' + admitted.code, execution_mode=self.execution_mode.value)
                        continue
                edits_to_apply = decision.edits
                proposed = admitted.preview if authority and decision.edits else apply_tree_edits(tree, edits_to_apply, known_capabilities=self.known_capabilities)
                dag = compile_tree(proposed)
                if self.acceptance and decision.goal_plan:
                    self._refresh_milestone_subjects(decision.goal_plan)
                proposed_plan = self.acceptance.propose(decision.goal_plan, proposed) if self.acceptance and decision.goal_plan else None
                if decision.request_run and not dag.nodes:
                    raise ValueError("Agent requested a run with no executable nodes")
                if decision.request_run:
                    self.runner.validate_graph_transition(project_id=project_id,run_id=run_id,tree=proposed,dag=dag,
                        retry_node=retry_node,accept_edits=summary is not None)
            except (ValueError, KeyError, TypeError) as exc:
                self.admission_policy, self.known_capabilities, self.capability_catalog = declaration_before
                feedback = {"error_type": type(exc).__name__, "error": str(exc), "decision_ref": f"agent/decision-{number:02d}.json"}
                feedback.update(decision_failure_feedback(decision.as_dict(),self.composer.decision_schema or AGENT_SCHEMA,'TREE_EDIT',reason=str(exc)))
                feedback.update(rejection_identity(decision.as_dict(),context,declaration_before[0].as_dict() if declaration_before[0] else None))
                key=_rejection_key(feedback)
                feedback['repeat_count']=admission_repeats.get(key,0)+1
                failure_details = {**failure_details, "decision_validation": feedback}
                self.store.append_event(EventRecord(str(uuid.uuid4()), project_id, run_id, "AGENT_DECISION_REJECTED", data={"decision_number": number, **feedback}))
                admission_repeats[key]=admission_repeats.get(key,0)+1
                if admission_repeats[key]>=2 and self._campaign is None:
                    return ProjectLoopResult('BLOCKED',number,agent_calls,worker_calls,tree,summary,
                        'ADMISSION_NO_PROGRESS: repeated graph rejection; inspect preserved error before explicit redecision', execution_mode=self.execution_mode.value)
                continue
            if proposed_plan is not None:
                self.acceptance.commit(proposed_plan)
                if getattr(planning,'goal_plan_only',False):
                    return ProjectLoopResult('GOAL_PLAN_COMMITTED',number,agent_calls,worker_calls,tree,summary,
                        execution_mode=self.execution_mode.value)
            if authority and decision.edits:
                proposed=authority.commit_tree(admission_id)
            previous_tree = tree
            tree = proposed
            if self.admission_policy and self.admission_policy.capability_contracts:
                from cgkn.adapters.veriarbor.capability_adapter import record_phase
                for edit in decision.edits:
                    record_phase(self.store, project_id, run_id, edit.node_id, 'ADMITTED')
                    bindings = self.admission_policy.evidence_inputs.get(edit.node_id)
                    if bindings:
                        from cgkn.adapters.veriarbor.capability_adapter import bind_inputs
                        bind_inputs(self.store, project_id, run_id, edit.node_id, bindings)
            if authority and decision.edits:
                self.tree_version=authority.committed_tree()['tree_version']
            elif proposed.as_dict() != previous_tree.as_dict():
                self.tree_version += 1
            failure_details.pop("decision_validation", None)
            if self._campaign is not None:
                self._campaign.apply_action(decision)
                if decision.campaign_action and decision.campaign_action['operation'] == 'STOP':
                    return ProjectLoopResult('AGENT_STOP', number, agent_calls, worker_calls, tree, summary,
                        decision.campaign_action['reason'], execution_mode=self.execution_mode.value)
            if project_proposal is not None:
                from cgkn.state.project_evidence import propose
                propose(self.store, project_id, goal, project_proposal,
                    decision_id=run_id+':'+decision.decision_id, commit=True,
                    verify_execution=lambda raw:self._verify_project_evidence_result(project_id, raw),
                    routing_candidates=context.task_feedback['project_evidence']['evidence_routes'])
            if decision.finish:
                if self.admission_policy and self.admission_policy.capability_contracts:
                    from cgkn.adapters.veriarbor.capability_adapter import completion_ready
                    if not completion_ready(self.store, project_id, run_id, self.admission_policy.capability_contracts, execution_mode=self.execution_mode):
                        if self._campaign is not None:
                            failure_details['goal_acceptance'] = {'error': 'CAPABILITY_OUTCOME_NOT_VERIFIED'}
                            self.store.append_event(EventRecord(str(uuid.uuid4()), project_id, run_id,
                                'AGENT_FINISH_REJECTED', data={'decision_number': number,
                                    'reason': 'CAPABILITY_OUTCOME_NOT_VERIFIED'}))
                            continue
                        return ProjectLoopResult('BLOCKED', number, agent_calls, worker_calls, tree, summary,
                                                 'CAPABILITY_OUTCOME_NOT_VERIFIED', execution_mode=self.execution_mode.value)
                if not self.acceptance:
                    # An explicit terminal decision without a goal checker is a
                    # closed, unqualified run. Do not keep calling the planner
                    # merely because execution-only legacy callers omitted it.
                    return ProjectLoopResult('FAILED',number,agent_calls,worker_calls,tree,summary,
                        'GOAL_ACCEPTANCE_NOT_BOUND: independent goal checker required', execution_mode=self.execution_mode.value)
                from cgkn.execution.deliverables import parent_projection
                receipts = {}
                for leaf in tree.nodes:
                    if not leaf.executable: continue
                    try:
                        receipt = self.store.load_result(project_id,run_id,leaf.id)
                        c = leaf.config['leaf_contract']
                        checker=self.runner.registry.resolve(self.runner.deliverable_checkers[c['checker_ref']], 'deliverable.check@1')
                        if self.execution_mode == 'GOVERNED':
                            self.runner._validate_dependencies(project_id, run_id, [leaf.id])
                            receipts[leaf.id]=receipt
                        elif checker.snapshot(c)==dict(receipt.metadata.get('deliverable_check',{}).get('subjects',{})):
                            receipts[leaf.id]=receipt
                    except (StateStoreError, ValueError): pass
                own = {g['id']:g['verdict'] for g in self.acceptance.view()['goals']}
                parents = parent_projection(tree,receipts,own)
                finish_blocked=False
                if self._campaign is not None:
                    obligations = self._campaign.refresh_obligations()
                    if obligations:
                        failure_details['blocking_obligations'] = obligations
                        finish_blocked = True
                    if self._campaign.refresh_work():
                        failure_details['blocking_work_items'] = self._campaign.refresh_work()
                        finish_blocked = True
                    open_work = [leaf.id for leaf in tree.nodes if leaf.executable
                                 and leaf.config.get('required', True)
                                 and (leaf.id not in receipts or
                                      receipts[leaf.id].status != BlockStatus.SUCCEEDED)]
                    if open_work:
                        failure_details['open_work_items'] = open_work
                        finish_blocked = True
                if any(v['verdict'] != 'VERIFIED' for v in parents.values()):
                    failure_details['parent_acceptance'] = parents
                    finish_blocked=True
                if self.acceptance and not self.acceptance.view()['complete']:
                    failure_details['goal_acceptance'] = {'error': 'MUST goals lack current valid evidence', 'view': self.acceptance.view()}
                    finish_blocked=True
                if finish_blocked:
                    finish_rejections+=1
                    self.store.append_event(EventRecord(str(uuid.uuid4()),project_id,run_id,'AGENT_FINISH_REJECTED',
                        data={'decision_number':number,'consecutive_without_progress':finish_rejections,
                              'reason':'Current parent or goal acceptance is not verified'}))
                    if finish_rejections>=2 and self._campaign is None:
                        return ProjectLoopResult('BLOCKED',number,agent_calls,worker_calls,tree,summary,
                            'FINISH_NO_PROGRESS: repeated finish without current independent acceptance', execution_mode=self.execution_mode.value)
                    continue
                status = "GOALS_VERIFIED" if self.acceptance else "SUCCEEDED" if summary and summary.status == "SUCCEEDED" else "FAILED"
                return ProjectLoopResult(status, number, agent_calls, worker_calls, tree, summary, execution_mode=self.execution_mode.value)
            if decision.request_run:
                try:
                    summary = self.runner.run(project_id=project_id, run_id=run_id, tree=tree, dag=dag, resume=summary is not None, retry_node=retry_node, constraints=constraints, accept_edits=summary is not None, pause_when=getattr(self.composer,'pending_user_changes',None), **({'cancel': cancel} if cancel is not None else {}))
                except GraphEditRejected as exc:
                    # Admission may already be committed; never replace that
                    # authority with the older in-memory planning snapshot.
                    tree = CapabilityTree.from_dict(authority.committed_tree()['tree']) if authority else previous_tree
                    feedback = {"error_type": type(exc).__name__, "error": str(exc), "decision_ref": f"agent/decision-{number:02d}.json"}
                    failure_details["decision_validation"] = feedback
                    self.store.append_event(EventRecord(str(uuid.uuid4()), project_id, run_id, "AGENT_DECISION_REJECTED", data={"decision_number": number, **feedback}))
                    key=json.dumps([feedback['error'],[]],sort_keys=True)
                    admission_repeats[key]=admission_repeats.get(key,0)+1
                    if admission_repeats[key]>=2 and self._campaign is None:
                        return ProjectLoopResult('BLOCKED',number,agent_calls,worker_calls,tree,summary,
                            'ADMISSION_NO_PROGRESS: repeated graph rejection; inspect preserved error before explicit redecision', execution_mode=self.execution_mode.value)
                    continue
                tree,summary=self._execute_allocations(project_id=project_id,run_id=run_id,tree=tree,summary=summary,constraints=constraints,cancel=cancel)
                if submitted:
                    planning.execution_summary = summary
                dag=compile_tree(tree)
                worker_calls += sum(1 for node_id in summary.actual_executions
                    if not tree.by_id[node_id].config.get("meta_operation")
                    and tree.by_id[node_id].config.get("executor_ref") != "task.evaluate@1"
                    and any(e.descriptor.executor_ref == tree.by_id[node_id].config.get("executor_ref") and e.descriptor.kind == "bounded_llm" for e in self.runner.registry.list()))
                for repair_node in retry_nodes:
                    if not tree.by_id[repair_node].config.get('repair_contract'):continue
                    from cgkn.state.repair import record_repair_phase
                    record_repair_phase(self.store,project_id,run_id,repair_node,'REPAIR_ADMITTED',
                        {'decision_id':decision.decision_id,'repair_contract':tree.by_id[repair_node].config['repair_contract'],
                         'graph_committed':True})
                failure_details = self._failure_details(project_id, run_id, summary)
                latest_results = {}
                for node_id in summary.actual_executions:
                    result = self.store.load_result(project_id, run_id, node_id)
                    latest_results[node_id] = result
                    if tree.by_id[node_id].config.get('repair_contract'):
                        from cgkn.state.repair import record_repair_phase
                        record_repair_phase(self.store,project_id,run_id,node_id,
                            'REPAIR_EXECUTED' if result.status.value=='SUCCEEDED' else 'REPAIR_BLOCKED',
                            {'attempt_id':result.attempt_id,'execution_status':result.status.value,
                             'formal_acceptance':'NOT_IMPLIED_BY_EXECUTION'})
                    if self.acceptance and result.executor_ref in self.acceptance.checkers.values():
                        goal_id = result.outputs.get('goal_check', {}).get('goal_id')
                        if goal_id: self.acceptance.record(goal_id, result, executor_ref=result.executor_ref)
                    execution_results.pop(node_id, None)
                    execution_results[node_id] = {"status": result.status.value, "outputs": result.as_dict()['outputs'], "error": result.error.as_dict() if result.error else None, "attempt_id": result.attempt_id, "metadata": {"implementation_progress": result.as_dict().get("metadata", {}).get("implementation_progress", {}), "leaf_contract_hash": result.metadata.get("leaf_contract_hash")}}
                for node_id, result in latest_results.items():
                    details = dict(result.error.details or {}) if result.error else {}
                    if details.get("budget_blocked"):
                        self.store.append_event(EventRecord(
                            str(uuid.uuid4()), project_id, run_id, "BUDGET_BLOCKED",
                            data={"decision_number": number, "node_id": node_id,
                                  "attempt_id": result.attempt_id,
                                  "message": result.error.message if result.error else "budget blocked"}))
                        return ProjectLoopResult(
                            'BLOCKED', number, agent_calls, worker_calls, tree, summary,
                            'BUDGET_BLOCKED: provider budget denied; no further planning or worker calls', execution_mode=self.execution_mode.value)
                if self.progress_controller is not None:
                    for node_id, result in latest_results.items():
                        node = tree.by_id.get(node_id)
                        deliverable = dict((result.metadata or {}).get('deliverable_check') or {})
                        observation = observe_result(
                            result, node, deliverable_verdict=deliverable.get('verdict'))
                        decision = self.progress_controller.observe(observation)
                        self.store.append_event(EventRecord(
                            str(uuid.uuid4()), project_id, run_id, "PROGRESS_OBSERVATION",
                            data={**observation.as_dict(), "decision": decision,
                                  "decision_number": number}))
                        if decision == STOP_BUDGET:
                            return ProjectLoopResult(
                                'BLOCKED', number, agent_calls, worker_calls, tree, summary,
                                'BUDGET_BLOCKED: provider budget denied; no further planning or worker calls', execution_mode=self.execution_mode.value)
                        if decision == STOP_INFRA:
                            return ProjectLoopResult(
                                'BLOCKED', number, agent_calls, worker_calls, tree, summary,
                                'INFRA_BLOCKED: provider/transport failure repeated without new evidence', execution_mode=self.execution_mode.value)
                        if decision == STOP_UNKNOWN:
                            return ProjectLoopResult(
                                'BLOCKED', number, agent_calls, worker_calls, tree, summary,
                                'EXECUTION_OUTCOME_UNKNOWN: reconcile saved receipts before further planning', execution_mode=self.execution_mode.value)
                        if decision == QUARANTINE_STRATEGY and self._campaign is None:
                            return ProjectLoopResult(
                                'BLOCKED', number, agent_calls, worker_calls, tree, summary,
                                'EXECUTION_NO_PROGRESS: same strategy/failure/artifact repeated; strategy quarantined', execution_mode=self.execution_mode.value)
                        if decision == PROJECT_REPLAN:
                            failure_details = {**failure_details,
                                               "progress_replan": observation.as_dict() | {"decision": decision}}
                # Mechanical bounded history. Full per-node results remain in
                # FileRunStore and the route's own result-reference adapter.
                execution_results = dict(list(execution_results.items())[-6:])
                empty_blocked_runs = empty_blocked_runs+1 if not summary.actual_executions and summary.blocked_nodes else 0
                self.store.append_event(EventRecord(str(uuid.uuid4()),project_id,run_id,
                    'PROJECT_EXECUTION_CHECKPOINT',data={'decision_number':number,
                        'actual_executions':list(summary.actual_executions),
                        'blocked_nodes':list(summary.blocked_nodes),
                        'consecutive_empty_blocked_runs':empty_blocked_runs}))
                if empty_blocked_runs>=2 and self._campaign is None:
                    return ProjectLoopResult('BLOCKED',number,agent_calls,worker_calls,tree,summary,
                        'DAG_NO_EXECUTABLE_PROGRESS: repeated runs execute no nodes because prerequisites remain blocked; inspect dependency state before redecision', execution_mode=self.execution_mode.value)
                unknown_nodes = self._unresolved_execution_nodes(project_id, run_id)
                if unknown_nodes:
                    return ProjectLoopResult('BLOCKED', number, agent_calls, worker_calls, tree, summary,
                        'EXECUTION_OUTCOME_UNKNOWN: reconcile saved receipts before further planning; '
                        + ','.join(unknown_nodes), execution_mode=self.execution_mode.value)
        # A verified final execution does not need another paid planning turn.
        if hasattr(self.composer,'consume_user_changes'):self.composer.consume_user_changes()
        rejection = failure_details.get('decision_validation')
        if finish_when_verified and not (submitted and rejection) and self._current_completion(project_id,run_id,tree):
            self.store.append_event(EventRecord(str(uuid.uuid4()),project_id,run_id,'SESSION_GOALS_VERIFIED',
                data={'planner_called':False,'authority':'GoalAcceptance at final decision boundary'}))
            return ProjectLoopResult('GOALS_VERIFIED',number,agent_calls,worker_calls,tree,summary,execution_mode=self.execution_mode.value)
        reason = 'agent decision limit reached'
        failure = None
        if rejection:
            failure = {key: rejection[key] for key in ('error_type', 'error', 'admission_code',
                       'admission_details', 'failure_stage', 'violations', 'protocol_error') if key in rejection}
            failure.update(decision_number=number, tree_version=self.tree_version,
                           decision_ref=f'agent/decision-{number:02d}.json', event_ref='events.jsonl')
            if submitted:
                reason = rejection['error']
        elif submitted:
            reason = 'independent acceptance remains incomplete after the submitted proposal'
            failure = {'decision_number': number, 'tree_version': self.tree_version,
                       'event_ref': 'events.jsonl', 'nodes': {}}
            for node_id in (*summary.failed_nodes, *summary.blocked_nodes) if summary else ():
                result = self.store.load_result(project_id, run_id, node_id)
                failure['nodes'][node_id] = {'status': result.status.value, 'attempt_id': result.attempt_id,
                    'error': result.error.as_dict() if result.error else None,
                    'receipt_ref': f'attempts/{node_id}/{result.attempt_id}.json'}
            if self.acceptance is not None:
                failure['acceptance_ref'] = 'goal_acceptance.json'
        return ProjectLoopResult('BLOCKED', number, agent_calls, worker_calls, tree, summary,
                                 reason, execution_mode=self.execution_mode.value, failure=failure)

    def _await_planning(self, callback, context, cancel):
        """Original owner services commands and completions during model wait."""
        if not hasattr(self.composer,'consume_user_changes'):return callback()
        from concurrent.futures import ThreadPoolExecutor, wait
        from contextvars import copy_context
        from cgkn.orchestration.execution_dag import compile_tree
        with ThreadPoolExecutor(max_workers=1) as pool:
            future=pool.submit(copy_context().run,callback)
            while not future.done():
                self.composer.consume_user_changes()
                if self.runner.active(context.project_id,context.run_id):
                    current=self.runner._authority(context.project_id,context.run_id).committed_tree()
                    tree=CapabilityTree.from_dict(current['tree'])
                    self.runner.run(project_id=context.project_id,run_id=context.run_id,tree=tree,dag=compile_tree(tree),
                        resume=True,accept_edits=True,cancel=cancel,pause_when=lambda:True,report_completed=False)
                wait([future],timeout=.05)
            return future.result()

    def _unresolved_execution_nodes(self, project_id, run_id):
        # Current canonical receipts, not stale checkpoint summaries, decide
        # whether explicit effect reconciliation has released the barrier.
        root = self.store.run_dir(project_id, run_id)
        if not (root / 'run_state.json').exists():
            return []
        state = self.store.load_run(project_id, run_id)
        unresolved = []
        for node_id, record in state.nodes.items():
            if record.latest_result_ref:
                receipt = self.store.load_result(project_id, run_id, node_id)
                if receipt.error and receipt.error.details.get('outcome_unknown'):
                    unresolved.append(node_id)
        return sorted(unresolved)

    def _refresh_milestone_subjects(self, plan):
        paths = {ref for g in plan['goals'] if not g.get('milestone_contract')
                 for ref in g['subject_refs']} if callable(self.subject_snapshot) else set()
        if callable(self.subject_snapshot):paths.update(self.acceptance.execution_subject_refs())
        compiled_paths={a['path'] for g in plan['goals']
                        for a in g.get('milestone_contract',{}).get('design',{}).get('artifacts',[])}
        for goal in plan['goals']:
            contract=goal.get('milestone_contract')
            if not contract: continue
            if 'design' not in contract:
                # Additive observations may bind an existing compiled boundary
                # without declaring a second implementation or artifact layout.
                allowed=set(goal['subject_refs'])
                owners=[g for g in plan['goals'] if g.get('milestone_contract',{}).get('design')]
                scoped_paths={a['path'] for g in owners
                              if set(goal['requirement_refs']) <= set(g['requirement_refs'])
                              for a in g['milestone_contract']['design']['artifacts']}
                scoped_paths.update(p for g in owners
                                    if set(goal['requirement_refs']) <= set(g['requirement_refs'])
                                    for p in g['milestone_contract'].get('dependency_artifacts',[]))
                if not allowed or not allowed <= compiled_paths or not allowed <= scoped_paths:
                    raise ValueError('observation must bind existing compiled artifacts in its requirement scope')
            else:
                allowed={a['path'] for a in contract['design']['artifacts']}
            dependency_paths=set(contract.get('dependency_artifacts',[]))
            if not dependency_paths<=compiled_paths:
                raise ValueError('milestone dependency must bind an existing compiled artifact')
            allowed.update(dependency_paths)
            if not set(goal['subject_refs']) <= allowed:
                raise ValueError('milestone subject must bind a compiled artifact')
            # The planner must see materialization of all declared deliverables,
            # including tests and documentation, before requesting acceptance.
            paths.update(allowed)
        if not paths: return
        if not callable(self.subject_snapshot):
            raise ValueError('milestone requires a registered current-object observer')
        observed=dict(self.subject_snapshot(sorted(paths)))
        if set(observed)!=paths or any(v is not None and (not isinstance(v,str) or not v) for v in observed.values()):
            raise ValueError('milestone observer did not bind exact compiled objects')
        # Only canonical subject metadata is needed here. Verdict consumers
        # still call view(), and record() still authenticates each new witness.
        # Reload validates immutable requirements/checker bindings; no cache or
        # acceptance certificate is trusted merely because metadata was read.
        self.acceptance._reload()
        current_subjects=dict(self.acceptance.data['subjects'])
        subjects={**current_subjects,**observed}
        if subjects!=current_subjects:
            self.acceptance.bind_subjects(subjects)

    def _record_progress(self, project_id, run_id, number, tree, previous):
        """Derived observation in existing events, never another state authority."""
        from cgkn.state.task_feedback import digest
        view = self.acceptance.view() if self.acceptance else {}
        goals = {g['id']:g for g in view.get('goals', ())}
        evidence = self.acceptance.progress_snapshot(
            self.admission_policy.goal_gaps.values() if self.admission_policy else (),
            self.admission_policy.capability_contracts if self.admission_policy else {}) if self.acceptance else {}
        verified = evidence.get('acceptance', [])
        conditions = {k:digest(g['acceptance']) for k,g in goals.items()}
        failures = sum(g.get('verdict') == 'FAILED' for g in goals.values())
        old_attempts = set(previous.get('observed_attempts', ()))
        attempts = set(old_attempts)
        deltas, measurements, unavailable = {}, {}, []
        for node in tree.nodes:
            if not node.executable: continue
            try:
                result = self.store.load_result(project_id, run_id, node.id)
            except StateStoreError: continue
            attempt = node.id + '/' + result.attempt_id
            if attempt in attempts: continue
            attempts.add(attempt)
            proof = result.metadata.get('deliverable_check', {})
            contract = node.config['leaf_contract']
            try:
                checker = self.runner.registry.resolve(self.runner.deliverable_checkers[contract['checker_ref']], 'deliverable.check@1')
                current = checker.snapshot(contract)
            except (AttributeError,KeyError,ValueError,OSError,LookupError) as exc:
                unavailable.append({'node_id':node.id,'error_type':type(exc).__name__})
                continue
            # Authenticated artifact changes are diagnostic information only.
            if self.execution_mode != 'GOVERNED': continue
            try:
                self.runner._authority(project_id, run_id).validate_execution_result(result)
            except (ValueError, KeyError, RuntimeError):
                continue
            if result.metadata.get('deliverable_verdict') == 'VERIFIED' and current == dict(proof.get('subjects',{})):
                changes = dict(proof.get('artifact_delta',{})) | dict(proof.get('non_file_delta',{}))
                if changes: deltas[attempt] = changes
                if proof.get('progress_measurements'): measurements[attempt] = dict(proof['progress_measurements'])
        newly_verified = sorted(set(verified) - set(previous.get('verified_goals', ())))
        regressions = sorted(set(previous.get('verified_goals', ())) - set(verified))
        drift = sorted(k for k,v in conditions.items() if k in previous.get('conditions',{}) and previous['conditions'][k] != v)
        from veriarbor.capability import GoalGap
        from cgkn.protocol.progress import ProgressGuidedBacktracking
        before = dict(previous.get('goal_evidence', {}))
        after = dict(evidence, contract_drift=drift, artifact_delta_validated=bool(deltas))
        before['gaps'] = {k:GoalGap(**v) for k,v in before.get('gaps', {}).items()}
        after['gaps'] = {k:GoalGap(**v) for k,v in after.get('gaps', {}).items()}
        backtracking = ProgressGuidedBacktracking.assess(before, after,
            [previous['progress_backtracking']] if previous.get('progress_backtracking') else ())
        progressed = backtracking['goal_progress']
        row = {'kind':'ProgressReceipt','decision_number':number,
               'goal_evidence':evidence, 'progress_backtracking':backtracking,
               'engineering_change_observed':bool(deltas),'goal_result_changed':bool(newly_verified or regressions),
               'subjective_quality':'NOT_ESTABLISHED_BY_FILE_CHANGES',
               'artifact_delta':deltas,'newly_verified_acceptance':newly_verified,
               'failure_count':failures,'failure_count_delta':failures-previous.get('failure_count',failures),
               'regressions':regressions,'regression_count':len(regressions),'contract_drift':drift,
               'test_delta':measurements or 'UNKNOWN_NOT_MEASURED',
               'remaining_obligations':[k for k,v in view.get('obligations',{}).items() if v['verdict'] != 'VERIFIED'],
               'verified_goals':verified,'conditions':conditions,'observed_attempts':sorted(attempts),
               'unavailable_observations':unavailable,'progress_observed':progressed,
               'consecutive_no_delta':0 if progressed else previous.get('consecutive_no_delta',0)+1,
               'authority':'current independent checker observations and GoalAcceptance; not a completion verdict'}
        event_id = 'progress.' + uuid.uuid4().hex
        from cgkn.component.spec import _thaw
        row = _thaw(row)
        self.store.append_event(EventRecord(event_id,project_id,run_id,'PROJECT_PROGRESS',data=row))
        visible = {k:v for k,v in row.items() if k not in {'conditions','observed_attempts','artifact_delta','test_delta'}}
        visible.update(raw_event_ref=event_id, artifact_delta_attempts=list(deltas),
                       instruction='Follow progress_backtracking advice. UNKNOWN requires diagnosis; file changes and technical PASS do not establish goal progress. Repeated information gain requires affected-subgraph replan. Completion still requires current independent Root acceptance.')
        return row, visible

    def _bind_intent(self, project_id, run_id, goal, proposed, constraints):
        path = self.store.run_dir(project_id, run_id) / 'minimal_project_intent.json'
        if path.exists() and callable(getattr(self.composer,'current_project_intent',None)):
            return self.composer.current_project_intent()
        if proposed is None and path.exists():
            proposed = json.loads(path.read_text(encoding='utf-8'))
        if proposed is None:
            if getattr(self.composer, 'planner_mode', None) == 'MILESTONE_MODE':
                raise ValueError('MILESTONE_MODE requires minimal project intent')
            return {}
        fields = {'overall_goal','user_visible_outcomes','constraints','forbidden_operations',
                  'delivery_expectations','major_acceptance_categories'}
        if not isinstance(proposed, dict) or set(proposed) != fields or proposed['overall_goal'] != goal:
            raise ValueError('minimal intent fields or goal mismatch')
        for key in fields - {'overall_goal'}:
            if not isinstance(proposed[key], list) or not all(isinstance(v,str) and v.strip() for v in proposed[key]):
                raise ValueError('minimal intent requires explicit text lists: ' + key)
        if any(not proposed[k] for k in ('user_visible_outcomes','delivery_expectations','major_acceptance_categories')):
            raise ValueError('minimal intent lacks outcomes, delivery or major acceptance')
        if constraints and constraints != tuple(proposed['constraints']):
            raise ValueError('project constraints differ from frozen minimal intent')
        self.store.immutable_json(path, proposed)
        current=json.loads(json.dumps(proposed))
        if self.acceptance and self.acceptance.data.get('requirement_revisions'):
            # Original intent remains immutable historical input. Current clauses
            # are projected from the existing authorized acceptance revisions.
            current['user_visible_outcomes']=[row['description'] for row in self.acceptance.requirements.values()]
            current['major_acceptance_categories']=list(self.acceptance.requirements)
        if callable(getattr(self.composer,'current_project_intent',None)):
            return self.composer.current_project_intent()
        return current

    def _reconcile_completed_checks(self, project_id, run_id):
        """Replay only the acceptance projection of committed checker receipts.

        Process loss after DAG completion can precede ProjectSession's record
        call. The existing acceptance authority validates current objects and
        provenance; this never dispatches an executor or promotes a model claim.
        """
        if not self.acceptance or not (self.store.run_dir(project_id, run_id)/'run_state.json').exists():
            return
        from cgkn.state.acceptance import identity
        self.acceptance._reload()  # metadata only; record() authenticates every recovered witness
        goals = {g['id']: g for g in self.acceptance.data['plans'][-1]['goals']}
        recorded = {(r['goal_id'], r['receipt_hash']) for r in self.acceptance.data['checks']}
        state = self.store.load_run(project_id, run_id)
        for node_id, node in sorted(state.nodes.items()):
            if node.status not in {'SUCCEEDED', 'FAILED'} or not node.attempts:
                continue
            result = self.store.load_result(project_id, run_id, node_id)
            if result.attempt_id != node.attempts[-1] or result.status.value != node.status:
                raise StateStoreError('RECOVERY_CHECK_RECEIPT_STATE_MISMATCH: '+node_id)
            check = result.as_dict()['outputs'].get('goal_check', {})
            goal_id = check.get('goal_id')
            if goal_id not in goals or result.executor_ref != self.acceptance.checkers[goals[goal_id]['checker']]:
                continue
            receipt_hash = identity(result.as_dict())
            if (goal_id, receipt_hash) in recorded:
                continue
            expected = {p:self.acceptance.data['subjects'].get(p) for p in goals[goal_id]['subject_refs']}
            if check.get('subjects') != expected or check.get('condition_hash') != identity(goals[goal_id]['acceptance']):
                continue  # historical/stale evidence stays immutable, never current
            row = self.acceptance.record(goal_id, result, executor_ref=result.executor_ref)
            recorded.add((goal_id, receipt_hash))
            self.store.append_event(EventRecord(str(uuid.uuid4()), project_id, run_id,
                'ACCEPTANCE_CHECK_RECOVERED', node_id=node_id, attempt_id=result.attempt_id,
                data={'goal_id':goal_id,'receipt_hash':receipt_hash,'verdict':row['verdict'],
                      'authority':'GoalAcceptance.record','executor_replayed':False}))

    def _recover_interrupted(self, project_id, run_id, tree, summary):
        from cgkn.state.store import StateStoreError
        try: state = self.store.load_run(project_id,run_id)
        except StateStoreError: return tree,summary
        recovered=CapabilityTree.from_dict(self.store.load_document(project_id,run_id,'capability_tree.json'))
        if recovered.goal != tree.goal:
            raise RuntimeError('RECOVERY_GOAL_MISMATCH: committed graph cannot change the project goal')
        if compile_tree(recovered, historical_read_only=True).as_dict()!=state.execution_dag:
            raise RuntimeError('RECOVERY_GRAPH_MISMATCH: reconcile committed graph before execution')
        state = self.runner.recover_interrupted(project_id, run_id, recovered)
        recovered_summary=RunSummary(project_id,run_id,'BLOCKED',len(state.nodes),(),
            tuple(n for n,r in state.nodes.items() if r.status=='SUCCEEDED'),
            tuple(n for n,r in state.nodes.items() if r.status in {'FAILED','TIMED_OUT'}),
            tuple(n for n,r in state.nodes.items() if r.status=='BLOCKED'),0,
            execution_mode=self.execution_mode.value)
        self.store.append_event(EventRecord(str(uuid.uuid4()),project_id,run_id,'AGENT_CHECKPOINT_RECOVERED',
            data={'unknown_nodes':list(recovered_summary.blocked_nodes),'automatic_replay':False}))
        return recovered,recovered_summary

    def _current_completion(self, project_id, run_id, tree):
        """Optional idle-service shortcut through existing independent acceptance.

        A task success or a Critical PASS alone is never sufficient. Re-read
        current subjects and preserve the same parent projection used by finish.
        """
        if not self.acceptance or not self.acceptance.view()['complete']:
            return False
        if self.admission_policy and self.admission_policy.capability_contracts:
            from cgkn.adapters.veriarbor.capability_adapter import completion_ready
            if not completion_ready(self.store, project_id, run_id,
                    self.admission_policy.capability_contracts, execution_mode=self.execution_mode):
                return False
        from cgkn.execution.deliverables import parent_projection
        receipts = {}
        for leaf in tree.nodes:
            if not leaf.executable:
                continue
            try:
                receipt = self.store.load_result(project_id, run_id, leaf.id)
                contract = leaf.config['leaf_contract']
                checker = self.runner.registry.resolve(self.runner.deliverable_checkers[contract['checker_ref']], 'deliverable.check@1')
                if self.execution_mode == 'GOVERNED':
                    self.runner._validate_dependencies(project_id, run_id, [leaf.id])
                    receipts[leaf.id] = receipt
                elif checker.snapshot(contract) == dict(receipt.metadata.get('deliverable_check', {}).get('subjects', {})):
                    receipts[leaf.id] = receipt
            except (StateStoreError, ValueError):
                return False
        own = {g['id']: g['verdict'] for g in self.acceptance.view()['goals']}
        return all(v['verdict'] == 'VERIFIED' for v in parent_projection(tree, receipts, own).values())

    def _failure_details(self, project_id: str, run_id: str, summary: RunSummary) -> dict[str, Any]:
        details: dict[str, Any] = {}
        for node_id in (*summary.failed_nodes, *summary.blocked_nodes):
            result = self.store.load_result(project_id, run_id, node_id)
            details[node_id] = {"status": result.status.value, "error": result.error.as_dict() if result.error else None, "outputs": result.as_dict()['outputs']}
            # Reconciliation describes local effects, not the original cause or
            # upstream settlement. Follow the immutable attempt it identifies.
            reconciliation = result.as_dict()['metadata'].get('reconciliation')
            original_id = result.metadata.get('original_attempt_id')
            if reconciliation and original_id:
                self.store._validate_segment(original_id)
                original_path = self.store.run_dir(project_id,run_id)/'attempts'/node_id/(original_id+'.json')
                original = json.loads(original_path.read_text(encoding='utf-8'))
                from cgkn.state.task_feedback import digest
                if digest(original) != reconciliation.get('source_receipt_hash'):
                    raise StateStoreError('reconciliation original receipt identity mismatch')
                details[node_id]['original_failure'] = {
                    'attempt_id':original_id, 'error':original.get('error'),
                    'status':original.get('status'), 'receipt_ref':str(original_path),
                    'receipt_hash':reconciliation['source_receipt_hash']}
                details[node_id]['recovery'] = {
                    'local_effects':reconciliation['disposition'],
                    'upstream_outcome_unknown':bool((original.get('error') or {}).get('details',{}).get('outcome_unknown')),
                    'evidence_refs':reconciliation.get('evidence_refs',[]),
                    'next_action':'explicit retry through current admission after effective change' if reconciliation['disposition']=='NOT_APPLIED' else 'inspect committed effects',
                    'automatic_replay':False}
        return details


# Compatibility names resolve to the exact same coordinator and run method.
AgentProjectLoop = ProjectSession
