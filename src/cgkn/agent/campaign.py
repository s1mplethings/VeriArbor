"""Durable decision-run continuation over an existing execution lineage.

This is a ProjectSession journal, not an execution or acceptance authority.
Immutable receipts retain their original execution_run_id. Decision-run segments
have their own identities and refer to those receipts rather than copying them.
"""
from dataclasses import asdict, replace
import json
from pathlib import Path

from veriarbor.model import stable_hash
from cgkn.orchestration.capability_tree import _thaw


class CampaignJournal:
    def __init__(self, session, project_id, execution_run_id, goal, config):
        self.session, self.store = session, session.store
        self.project_id, self.execution_run_id = project_id, execution_run_id
        if set(config) != {'campaign_id', 'budget_authority_ref'}:
            raise ValueError('campaign requires campaign_id and budget_authority_ref')
        self.store._validate_segment(config['campaign_id'])
        if not isinstance(config['budget_authority_ref'], str) or not config['budget_authority_ref']:
            raise ValueError('campaign budget authority reference required')
        self.root = self.store.run_dir(project_id, execution_run_id) / 'campaign'
        self.binding = dict(config, project_id=project_id, execution_run_id=execution_run_id,
                            root_goal_id=stable_hash(goal), root_goal=goal,
                            decisions_per_run=session.max_decisions)
        self.budget_binding = self._budget_binding()
        self.binding['provider_budget_binding'] = self.budget_binding
        policy = session.admission_policy.as_dict()
        authorization = {key: policy[key] for key in (
            'allowed_effect_domains', 'allow_remote_effects', 'require_leaf_contract',
            'require_capability_contract', 'execution_budget', 'evidence_inputs')}
        authorization['checkers'] = getattr(session, 'campaign_checker_identities', {})
        strategy = getattr(session.composer, 'working_strategy', None)
        authorization['working_strategy_identity'] = strategy.fingerprint if strategy else None
        # Dynamic admitted contracts may grow, but operator permissions and the
        # configured behavior/checkers cannot expand silently on restart.
        self.store.immutable_json(self.root / 'authorization.json', authorization)
        # Project-wide identity prevents reopening the same campaign with a new
        # execution lineage (and accidentally replaying all successful work).
        self.store.immutable_json(self.store.root / project_id / 'campaign-bindings' /
                                  (config['campaign_id'] + '.json'), self.binding)
        self.store.immutable_json(self.root / 'binding.json', self.binding)
        path = self.root / 'state.json'
        self.state = json.loads(path.read_text(encoding='utf-8')) if path.exists() else {
            **self.binding, 'status': 'WAITING_AGENT', 'cycle_index': 0,
            'active_run_id': None, 'last_observation_ref': None,
            'failed_actions': {}, 'terminal_reason': None}
        if not path.exists():
            head=self.store.project_head(project_id)
            self.state['adoption_pending'] = ((self.root.parent/'capability_tree.json').exists() and not head)
            if head:
                contexts=list((self.root.parent/'agent').glob('context-*.json'))
                number=max((int(path.stem.removeprefix('context-')) for path in contexts),default=0)
                self.state['cycle_index']=number
                self.state['active_execution_first_decision']=number+1
            self.save()
        if any(self.state.get(k) != v for k, v in self.binding.items()):
            raise ValueError('CAMPAIGN_IDENTITY_MISMATCH')
        pending = [p for p in sorted((self.root / 'cycles').glob('*-start.json'))
                   if not p.with_name(p.name.removesuffix('-start.json') + '-observation.json').exists()]
        if len(pending) > 1:
            raise ValueError('CAMPAIGN_MULTIPLE_INCOMPLETE_CYCLES')
        self.current = json.loads(pending[0].read_text(encoding='utf-8')) if pending else None
        if self.current:
            action_path = pending[0].with_name(pending[0].name.removesuffix('-start.json') + '-action.json')
            if action_path.exists():
                self.current = json.loads(action_path.read_text(encoding='utf-8'))
        self.execution_run_id = self.store.active_campaign_run(project_id,execution_run_id)
        if self.execution_run_id != self.state.get('active_execution_run_id',execution_run_id):
            # Atomic Project publication happened before the optional Campaign journal advanced.
            root=self.store.run_dir(project_id,self.execution_run_id)
            checkpoint=json.loads((root/'agent_checkpoint.json').read_bytes())
            self.state.setdefault('succession_refs',[]).append(str(root/'succession.json'))
            self.state['active_execution_run_id']=self.execution_run_id
            self.state['active_execution_first_decision']=checkpoint['next_decision']
            self.save()

    def bind_execution(self, run_id):
        self.execution_run_id = run_id
        authority = self.session.runner._authority(self.project_id, run_id)
        if run_id != self.binding['execution_run_id'] and self.session.acceptance:
            self.session.acceptance.bind_successor(run_id, authority)
        committed = authority.committed_tree()
        if committed:
            from cgkn.orchestration.capability_tree import CapabilityTree
            tree = CapabilityTree.from_dict(committed['tree'])
            self.session.admission_policy = replace(self.session.admission_policy,
                capability_contracts=authority.structure_contracts(committed))
            self.session.known_capabilities = frozenset(n.capability_ref for n in tree.nodes if n.executable)
            self.session.capability_catalog = {n.capability_ref: {'executor_ref': n.config['executor_ref'],
                'config': n.as_dict()['config']} for n in tree.nodes if n.executable}
            self.session.tree_version = committed['tree_version']
        from cgkn.providers.recording import RecordedCompletionClient
        client = self.session.composer.client
        if isinstance(client, RecordedCompletionClient):
            client.run_id = run_id
            client.root = self.store.run_dir(self.project_id, run_id) / 'provider_calls'
            from cgkn.providers.gateway_client import GatewayCompletionClient
            if isinstance(client.client, GatewayCompletionClient):
                client.client = client.client.bind_run(run_id, self.project_id)

    def adopt(self):
        from cgkn.orchestration.capability_tree import CapabilityTree
        from cgkn.runtime import RunSummary
        parent = self.execution_run_id
        root = self.store.run_dir(self.project_id, parent)
        tree = CapabilityTree.from_dict(json.loads((root/'capability_tree.json').read_text(encoding='utf-8')))
        if tree.goal != self.binding['root_goal']:
            raise ValueError('ADOPTION_ROOT_GOAL_MISMATCH')
        self.session.runner._authority(self.project_id, parent).validate_tree(tree)
        state = self.store.load_run(self.project_id, parent) if (root/'run_state.json').exists() else None
        summary = RunSummary(self.project_id, parent, state.status, len(state.nodes), (), (),
            tuple(k for k,v in state.nodes.items() if v.status=='FAILED'),
            tuple(k for k,v in state.nodes.items() if v.status=='BLOCKED'), 0,
            execution_mode='GOVERNED') if state else None
        decisions = sorted((root/'agent').glob('decision-*.json'))
        number = 1 + max([int(p.stem.removeprefix('decision-')) for p in decisions] or [0])
        observation = {'observation_id':self.binding['campaign_id']+':adoption', 'project_id':self.project_id,
            'campaign_id':self.binding['campaign_id'],
            'source_execution_run_id':parent, 'root_goal_ref':self.store.evidence_reference(self.root/'binding.json'),
            'state_ref':self.store.evidence_reference(root/'run_state.json') if state else None,
            'decision_refs':[self.store.evidence_reference(p) for p in decisions],
            'authority':'read-only adoption observation; no new execution or acceptance'}
        path = self.root/'adoption-observation.json'
        self.store.immutable_json(path, observation)
        self.state['last_observation_ref'] = str(path)
        self.state['cycle_index'] = number-1
        run_id, _ = self.successor(tree, summary, number, {}, {}, reason='LEGACY_ADOPTION')
        self.store.immutable_json(self.root/'adoption.json', {'campaign_id':self.binding['campaign_id'],
            'parent_execution_run_id':parent, 'successor_execution_run_id':run_id,
            'observation_ref':self.store.evidence_reference(path),
            'succession_ref':self.store.evidence_reference(self.store.run_dir(self.project_id, run_id)/'succession.json')})
        self.state['adoption_pending'] = False
        self.save()
        return run_id

    def successor(self, tree, summary, number, failures, results, *, reason='DECISION_BOUND'):
        """Prepare a fresh admitted run referencing closed predecessor facts."""
        from cgkn.orchestration.capability_tree import CapabilityTree
        from cgkn.orchestration.execution_dag import compile_tree
        from cgkn.state.models import RunState, NodeExecutionRecord, EventRecord
        from veriarbor.execution_authority import utc_now
        parent = self.execution_run_id
        authority = self.session.runner._authority(self.project_id, parent)
        if tree.goal != self.binding['root_goal']:
            raise ValueError('SUCCESSION_GOAL_IDENTITY_MISMATCH')
        # A rejected planner response does not return its Host-only planning
        # scope to Session. Recover that scope from committed authority, while
        # requiring every business node to match exactly.
        current=authority.committed_tree()
        if current:
            from cgkn.agent.planning_scope import HostPlanningScope
            committed=CapabilityTree.from_dict(current['tree'])
            public=lambda value:[n.as_dict() for n in value.nodes if n.id!=HostPlanningScope.root_id]
            if public(tree)!=public(committed):raise ValueError('UNMANAGED_TREE_MUTATION')
            tree=committed
        authority.validate_tree(tree)
        issued = [e['data']['permit']['permit_id'] for e in authority.events()
                  if e['event_type'] == 'NODE_PERMIT_ISSUED']
        if any(authority.permit(pid).status == 'ACTIVE' for pid in issued):
            raise ValueError('SUCCESSION_UNRESOLVED_PERMIT')
        for pid in issued:
            authority.assert_resources_closed(pid)
        parent_root = self.store.run_dir(self.project_id, parent)
        old = self.store.load_run(self.project_id, parent) if (parent_root/'run_state.json').exists() else None
        if old and any(n.status in {'RUNNING', 'UNKNOWN'} for n in old.nodes.values()):
            raise ValueError('SUCCESSION_UNKNOWN_EXECUTION')
        if self.session._unresolved_execution_nodes(self.project_id, parent):
            raise ValueError('SUCCESSION_UNKNOWN_EXECUTION')
        self.observe(failures, results)
        ordinal = len(self.state.get('succession_refs', [])) + 2
        run_id = self.binding['campaign_id'] + '-execution-' + str(ordinal)
        root = self.store.run_dir(self.project_id, run_id)
        predecessor = self.store.succession(self.project_id, parent)
        inherited = {}
        checkpoint_path = self.root/'authorities'/(parent+'.json')
        self.store.immutable_json(checkpoint_path, authority.chain_checkpoint())
        structure_path = self.root/'structures'/(parent+'.json')
        self.store.immutable_json(structure_path,{'commit':current,
            'contracts':authority.structure_contracts(current)})
        head=self.store.require_current_project_run(self.project_id,parent)
        for node_id, node in (old.nodes.items() if old else ()):
            if not node.latest_result_ref or node_id not in tree.by_id:
                continue
            result = self.store.load_result(self.project_id, parent, node_id)
            if result.succeeded:
                authority.validate_execution_result(result)
                self.session.runner._validate_dependencies(self.project_id, parent, [node_id])
            elif result.metadata.get('node_failure_receipt_id'):
                authority.validate_failed_execution(result)
            else:
                raise ValueError('SUCCESSION_UNAUTHENTICATED_RESULT')
            if result.run_id != parent:
                inherited[node_id] = predecessor['results'][node_id]
            else:
                inherited[node_id] = {'run_id': parent, 'node': tree.by_id[node_id].as_dict(),
                    'attempt': self.store.evidence_reference(parent_root/'attempts'/node_id/(result.attempt_id+'.json')),
                    'authority': self.store.evidence_reference(checkpoint_path),
                    'receipt_id': result.metadata.get('node_commit_receipt_id'),
                    'failure_id': result.metadata.get('node_failure_receipt_id')}
        documents = {}
        for name in ('goal_acceptance.json', 'capability_governance.json','capability_tree.json'):
            if (parent_root/name).exists():
                documents[name] = self.store.evidence_reference(parent_root/name)
            elif predecessor and name in predecessor['documents']:
                documents[name] = predecessor['documents'][name]
        record = {'campaign_id': self.binding['campaign_id'], 'project_id': self.project_id,
            'parent_execution_run_id': parent, 'successor_execution_run_id': run_id,
            'reason': reason, 'root_goal_ref': self.store.evidence_reference(self.root/'binding.json'),
            'budget_authority_ref': self.binding['budget_authority_ref'],
            'authorization_ref': self.store.evidence_reference(self.root/'authorization.json'),
            'inherited_state_refs': [self.store.evidence_reference(parent_root/'run_state.json')] if old else [],
            'event_log_ref':self.store.evidence_reference(parent_root/'events.jsonl'),
            'authority_ref':self.store.evidence_reference(checkpoint_path),
            'structure_ref':self.store.evidence_reference(structure_path),
            **({'project_parent':head['ref']} if head else {}),
            'publication_refs':[self.store.evidence_reference(p)
                for p in sorted((parent_root/'publication_intents').glob('*/*.json'))],
            'open_obligation_refs': [documents['goal_acceptance.json']] if 'goal_acceptance.json' in documents else [],
            'active_candidate_refs': self.state.get('active_candidate_refs', []),
            'observation_ref': self.state['last_observation_ref'],
            'failed_action_memory_ref': self.store.evidence_reference(self.root/'state.json'),
            'results': inherited, 'documents': documents, 'created_at': utc_now()}
        # The journal state evolves; preserve its exact snapshot as evidence.
        snapshot = self.root/'succession-memory'/(run_id+'.json')
        self.store.immutable_json(snapshot, self.state)
        record['failed_action_memory_ref'] = self.store.evidence_reference(snapshot)
        if self.state.get('obligations') or self.state.get('work_items'):
            record['open_obligation_refs'].append(self.store.evidence_reference(snapshot))
        if (root/'succession.json').exists():
            previous = self.store.succession(self.project_id, run_id)
            record['created_at'] = previous['created_at']
        self.store.immutable_json(root/'succession.json', record)
        if old and not (root/'run_state.json').exists():
            state = RunState(self.project_id, run_id, status=old.status,
                nodes={n.id: NodeExecutionRecord(n.id,
                    status=old.nodes[n.id].status if n.id in old.nodes else 'PENDING',
                    latest_result_ref='succession.json#results/'+n.id if n.id in inherited else None)
                    for n in compile_tree(tree).nodes}, execution_dag=compile_tree(tree).as_dict(), graph_revision=1)
            self.store.save_run(state)
            self.store.append_event(EventRecord('succession-created', self.project_id, run_id,
                'RUN_CREATED', data={'succession_ref': str(root/'succession.json')}))
        projected = replace(summary, run_id=run_id) if summary else None
        prior_checkpoint = parent_root/'agent_checkpoint.json'
        checkpoint = json.loads(prior_checkpoint.read_text(encoding='utf-8')) if prior_checkpoint.exists() else {}
        checkpoint.update(goal=tree.goal, tree=tree.as_dict(), summary=projected.as_dict() if projected else None,
            failure_details=failures, execution_results=results, next_decision=number,
            worker_calls=checkpoint.get('worker_calls', 0),
            tree_version=current['tree_version'])
        self.store.immutable_json(root/'agent_checkpoint.json', checkpoint)
        successor_ref=self.store.evidence_reference(root/'succession.json')
        if head:
            from cgkn.state.goal_config import current_goal_config
            frozen=current_goal_config(self.store,parent_root)
            successor_config={**frozen,'config':{**frozen['config'],'run_id':run_id}}
            self.store.immutable_json(root/'goal-config.json',successor_config)
            acceptance=self.store.load_document(self.project_id,run_id,'goal_acceptance.json')
            if acceptance and 'configuration_commit' in acceptance:
                acceptance.pop('configuration_commit')
                self.store.save_document(self.project_id,run_id,'goal_acceptance.json',acceptance)
            self.store.publish_project_run(self.project_id,run_id,previous=head['ref'],succession=successor_ref)
        else:
            self.store.immutable_json(parent_root/'successor_binding.json',{'successor_ref':successor_ref})
        self.state.setdefault('succession_refs', []).append(str(root/'succession.json'))
        self.state['active_execution_run_id'] = run_id
        self.state['active_execution_first_decision'] = number
        self.save()
        self.bind_execution(run_id)
        return run_id, projected

    def save(self):
        self.store.atomic_json(self.root / 'state.json', self.state)

    def prepare_adaptation(self, feedback):
        """Project feedback enters the same journal under the session writer lock."""
        from copy import deepcopy
        from veriarbor.context import ContextDescriptor
        from .context_adaptation import validate_evidence, prepare_view
        incoming = (feedback or {}).get('context_adaptation')
        if incoming is None:
            return
        if set(incoming)-{'context','policy','information_needs','evidence_refs'}:
            raise ValueError('CONTEXT_ADAPTATION_FIELDS_INVALID')
        adaptation = deepcopy(self.state.get('context_adaptation', {'context_refs':[], 'evidence_refs':[]}))
        if 'context' in incoming:
            context = ContextDescriptor.from_dict(incoming['context']).as_dict()
            path = self.root/'contexts'/(context['context_identity']+'.json')
            self.store.immutable_json(path, context)
            reference = self.store.evidence_reference(path)
            previous = adaptation.get('current_context')
            if previous != reference:
                adaptation.pop('agent_assessment', None)
            if previous and previous != reference and previous not in adaptation['context_refs']:
                adaptation['context_refs'].append(previous)
            adaptation['current_context'] = reference
        if not adaptation.get('current_context'):
            raise ValueError('CURRENT_CONTEXT_REQUIRED')
        for key in ('policy','information_needs'):
            if key in incoming: adaptation[key] = deepcopy(incoming[key])
        for reference in incoming.get('evidence_refs', []):
            evidence = validate_evidence(self.store.read_reference(reference))
            if evidence.get('execution_refs') and evidence['evidence_type'] in {'PERFORMANCE','FAILURE','APPLICABILITY','EVALUATOR_RELIABILITY'}:
                if evidence.get('strategy_ref') not in self.state.get('strategy_refs',{}):
                    raise ValueError('OUTCOME_DECLARED_STRATEGY_REQUIRED')
            for result_ref in evidence.get('execution_refs', []):
                from cgkn.execution import BlockExecutionResult
                result = BlockExecutionResult.from_dict(self.store.read_reference(result_ref))
                authority = self.session.runner._authority(self.project_id, result.run_id)
                if result.succeeded:
                    authority.validate_execution_result(result)
                elif evidence['evidence_type']=='FAILURE':
                    authority.validate_failed_execution(result)
                else:
                    raise ValueError('OUTCOME_FAILED_RECEIPT_KIND_MISMATCH')
            if reference not in adaptation['evidence_refs']:
                adaptation['evidence_refs'].append(reference)
        # Preserve both sides and add a derived advisory disagreement, never an acceptance verdict.
        values = [(r, self.store.read_reference(r)) for r in adaptation['evidence_refs'][-32:]]
        for human_ref, human in values:
            if human['evidence_type'] not in {'HUMAN_FEEDBACK','PREFERENCE'}: continue
            for machine_ref, machine in values:
                if (machine['evidence_type']=='PERFORMANCE' and human.get('strategy_ref')
                        and all(human.get(k)==machine.get(k) for k in ('context_scope','strategy_ref','object_ref'))
                        and human.get('metrics',{}).get('score',0)<0<machine.get('metrics',{}).get('score',0)):
                    disagreement = {'evidence_type':'PROXY_DISAGREEMENT','context_scope':human['context_scope'],
                        'strategy_ref':human['strategy_ref'],'confidence':min(human['confidence'],machine['confidence']),
                        'source':{'class':'PROJECT_HISTORY'},'source_refs':[human_ref,machine_ref],
                        'topics':human.get('topics',[])}
                    path = self.root/'evidence'/(stable_hash(disagreement)+'.json')
                    self.store.immutable_json(path, disagreement)
                    reference = self.store.evidence_reference(path)
                    if reference not in adaptation['evidence_refs']: adaptation['evidence_refs'].append(reference)
        candidate = {**self.state, 'context_adaptation':adaptation}
        # Validate before publishing mutable state; the view is advisory only.
        view = prepare_view(candidate, self.store, self.session.known_capabilities)
        adaptation['latest_view'] = view
        self.state['context_adaptation'] = adaptation
        self.save()

    def adaptation_assessment(self, decision, *, persist=False):
        assessment = (getattr(decision, 'decision_audit', None) or {}).get('context_adaptation')
        if assessment is None: return
        from .context_adaptation import prepare_view, IMPORTANCE
        from copy import deepcopy
        factual_state = deepcopy(self.state)
        factual_state.get('context_adaptation', {}).pop('agent_assessment', None)
        view = prepare_view(factual_state, self.store, self.session.known_capabilities)
        if not view or set(assessment)-{'importance','confidence','nearest_context','routes','selected_strategy','alternatives'}:
            raise ValueError('AGENT_CONTEXT_ASSESSMENT_INVALID')
        if assessment.get('importance', 'UNKNOWN') not in IMPORTANCE:
            raise ValueError('AGENT_CONTEXT_IMPORTANCE_INVALID')
        if 'nearest_context' in assessment and assessment['nearest_context'] not in view['delta']['nearest_candidates']:
            raise ValueError('AGENT_NEAREST_CONTEXT_NOT_OFFERED')
        if 'selected_strategy' in assessment and assessment['selected_strategy'] not in {
                r['strategy_ref'] for r in view['strategy_shortlist']}:
            raise ValueError('AGENT_STRATEGY_NOT_ELIGIBLE')
        from .context_adaptation import validate_portfolio
        for alternative in assessment.get('alternatives', []): validate_portfolio(alternative)
        if 'confidence' in assessment and (type(assessment['confidence']) not in (int,float) or not 0<=assessment['confidence']<=1):
            raise ValueError('AGENT_CONFIDENCE_INVALID')
        for route in assessment.get('routes', []):
            proposed = next((r for r in view['evidence_routes'] if r['evidence_ref']==route['evidence_ref']), None)
            if proposed is None or not set(route['consumers']) <= set(proposed['candidate_consumers']):
                raise ValueError('AGENT_ROUTE_NOT_OFFERED')
        if persist:
            path = self.root/'context-assessments'/(decision.decision_id+'.json')
            self.store.immutable_json(path, assessment)
            self.state['context_adaptation']['agent_assessment'] = assessment
            self.state['context_adaptation']['assessment_ref'] = self.store.evidence_reference(path)
            self.save()

    def _budget_binding(self):
        from cgkn.providers.gateway_client import GatewayCompletionClient
        client = self.session.composer.client
        while hasattr(client, 'client'):
            client = client.client
        if not isinstance(client, GatewayCompletionClient):
            return {'mode': 'injected_client', 'budget_enforcement': 'caller-owned'}
        from cgkn.providers import budget as provider_api_budget
        ledger = provider_api_budget.configured_ledger_path()
        if not client.enforce_budget or ledger is None or Path(ledger).resolve() != Path(self.binding['budget_authority_ref']).resolve():
            raise ValueError('CAMPAIGN_PROVIDER_BUDGET_BINDING_MISMATCH')
        return {'mode': 'gateway', 'ledger': str(Path(ledger).resolve()),
                'limits': provider_api_budget.configured_limits()}

    def budget_view(self):
        if self.budget_binding['mode'] != 'gateway':
            return dict(self.budget_binding)
        path = Path(self.budget_binding['ledger'])
        ledger = json.loads(path.read_text(encoding='utf-8')) if path.exists() else {}
        totals = ledger.get('totals', {})
        limits = self.budget_binding['limits']
        return {'authority_ref':str(path), 'authorized':limits, 'totals':totals,
            'spent':{'calls':totals.get('confirmed_calls', 0)},
            'reserved':{'calls':totals.get('reserved_calls', 0)+max(0, totals.get('started_calls', 0)
                -totals.get('confirmed_calls', 0)-totals.get('unknown_calls', 0))},
            'unknown_reserved':{'calls':totals.get('unknown_calls', 0)},
            'remaining':{'calls':max(0, limits['max_api_calls']-totals.get('api_calls', 0))
                         if limits.get('max_api_calls') is not None else None},
            'basis':'projection of the existing provider ledger; no new budget authorization'}

    def begin(self, number, tree, failure_details, execution_results):
        if self._budget_binding() != self.budget_binding:
            raise ValueError('CAMPAIGN_PROVIDER_BUDGET_CHANGED')
        if self.current is not None and self.current['cycle_index'] == number:
            # Process loss before context/dispatch: retain exactly the same
            # cycle identity rather than closing and inventing another action.
            return
        self.observe(failure_details, execution_results)
        segment = (number - 1) // self.session.max_decisions + 1
        run_id = self.binding['campaign_id'] + '-decision-' + str(segment)
        run = {**self.binding, 'execution_run_id': self.execution_run_id, 'run_id': run_id, 'segment_index': segment,
               'first_decision': (segment - 1) * self.session.max_decisions + 1,
               'predecessor_run_id': self.binding['campaign_id'] + '-decision-' + str(segment-1) if segment > 1 else None,
               'reason': 'INITIAL' if segment == 1 else 'DECISION_BOUND',
               'execution_authority': 'ExecutionAuthority:'+self.execution_run_id}
        run_root = self.store.run_dir(self.project_id, run_id)
        if not (run_root / 'campaign-run.json').exists() and any(run_root.iterdir()):
            raise ValueError('CAMPAIGN_SUCCESSOR_RUN_ID_COLLISION')
        self.store.immutable_json(run_root / 'campaign-run.json', run)
        self.state.update(status='WAITING_AGENT', active_run_id=run_id)
        event_path = self.store.run_dir(self.project_id, self.execution_run_id) / 'events.jsonl'
        events = self.store.load_events(self.project_id, self.execution_run_id) if event_path.exists() else ()
        self.current = {'cycle_index': number, 'decision_run_id': run_id, 'execution_run_id': self.execution_run_id,
                        'event_offset': len(events)}
        self.store.immutable_json(self.root / 'cycles' / f'{number:06d}-start.json', self.current)
        self.save()

    def preconditions(self, tree):
        policy = asdict(self.session.admission_policy)
        # The Host planning root changes its epoch each call; it is not an
        # action precondition. Contract, permission and public tree changes are.
        public = tree.as_dict()
        public['nodes'] = [n for n in public['nodes'] if n['id'] != '__host_planning_root__']
        def plain(value):
            if isinstance(value, dict): return {k: plain(v) for k, v in value.items()}
            if isinstance(value, (set, frozenset)): return sorted(plain(v) for v in value)
            if isinstance(value, (list, tuple)): return [plain(v) for v in value]
            return value
        conditions = {'tree': public, 'policy': plain(policy),
                      'acceptance': _thaw(self.session.acceptance.view()) if self.session.acceptance else {}}
        adaptation = self.state.get('context_adaptation')
        if adaptation:
            conditions['context_adaptation'] = {
                'current_context': adaptation['current_context'],
                'evidence_refs': sorted(adaptation['evidence_refs'], key=stable_hash)}
        if (self.store.root/self.project_id/'.project'/'history.json').exists():
            from cgkn.state.project_evidence import projection
            context_identity = self.store.read_reference(adaptation['current_context'])['context_identity'] if adaptation else None
            project = projection(self.store,self.project_id,context_identity)
            conditions['project_evidence'] = {
                'preferences':[row['reference'] for row in project['preferences']],
                'specs':{key:spec['identity'] for key,spec in project['specs'].items()},
                'reliability':project['reliability']}
        return stable_hash(conditions)

    def action(self, decision, tree):
        action = {'edits': [{'operation': e.operation, 'node_id': e.node_id,
                             'payload': _thaw(e.payload)} for e in decision.edits],
                  'request_run': decision.request_run, 'finish': decision.finish,
                  'goal_plan': decision.goal_plan, 'campaign_action': decision.campaign_action}
        signature, preconditions = stable_hash(action), self.preconditions(tree)
        key = signature + ':' + preconditions
        self.current.update(action_signature=signature, preconditions_hash=preconditions,
                            failure_key=key)
        self.store.immutable_json(self.root / 'cycles' / f"{self.current['cycle_index']:06d}-action.json",
                                  self.current)
        previous = self.state['failed_actions'].get(key)
        return None if previous is None else {
            'error_type': 'KNOWN_FAILED_ACTION', 'error': previous['reason'],
            'action_signature': signature, 'preconditions_hash': preconditions,
            'retry_allowed_when': 'declared contract, permission, public tree, context or evidence changes'}

    def validate_action(self, decision):
        self.adaptation_assessment(decision)
        action = decision.campaign_action
        if not action:
            return
        if action.get('operation') in {'STRATEGY','EXPERIMENT','PROMOTE','ROLLBACK'}:
            if decision.edits or decision.request_run or decision.finish or decision.needs_escalation:
                raise ValueError('CAMPAIGN_IDENTITY_ACTION_REQUIRES_EXCLUSIVE_DECISION')
            self._identity_action(action, persist=False, decision_id=decision.decision_id)
            return
        if action.get('operation') == 'STOP':
            if (set(action) != {'operation','reason','evidence_refs'} or decision.edits
                    or decision.request_run or decision.finish or decision.needs_escalation):
                raise ValueError('STOP_REQUIRES_EXCLUSIVE_AGENT_DECISION')
            from cgkn.runtime.campaign_terminal import check_agent_stop
            check = check_agent_stop(self.store, self.session.runner._authority(self.project_id, self.execution_run_id),
                reason=action['reason'], evidence_refs=action['evidence_refs'])
            if check['status'] != 'PASS':
                raise ValueError('STOP_CHECK_FAILED: '+','.join(check['failures']))
            return
        if action.get('operation') == 'OBLIGATION':
            self._validate_obligation(action)
            if decision.edits or decision.request_run or decision.finish or decision.needs_escalation:
                raise ValueError('OBLIGATION_REQUIRES_EXCLUSIVE_DECISION')
            return
        if action.get('operation') != 'WORK_ITEM':
            raise ValueError('UNKNOWN_CAMPAIGN_ACTION')
        if set(action) != {'operation', 'item', 'resolution'}:
            raise ValueError('WORK_RESOLUTION_REQUIRED')
        item, resolution = action['item'], action['resolution']
        key = item['work_item_id']
        if key in self.state.get('work_items', {}):
            raise ValueError('WORK_ITEM_ALREADY_DECLARED')

    def apply_action(self, decision):
        self.validate_action(decision)
        self.adaptation_assessment(decision, persist=True)
        action = decision.campaign_action
        if not action:
            return
        if action['operation'] in {'STRATEGY','EXPERIMENT','PROMOTE','ROLLBACK'}:
            self._identity_action(action, persist=True, decision_id=decision.decision_id)
            self.save()
            return
        if action['operation'] == 'STOP':
            from cgkn.runtime.campaign_terminal import check_agent_stop
            check = check_agent_stop(self.store, self.session.runner._authority(self.project_id, self.execution_run_id),
                reason=action['reason'], evidence_refs=action['evidence_refs'])
            self.store.immutable_json(self.root/'stop-check.json', {'decision':decision.as_dict(), 'check':check})
            return
        if action['operation'] == 'OBLIGATION':
            if action['change'] == 'DECLARE':
                declared = action['obligation']
                self.state.setdefault('obligations', {})[declared['obligation_id']] = {
                    **declared, 'campaign_id':self.binding['campaign_id'], 'source':'AGENT', 'status':'OPEN',
                    'created_by_decision':decision.decision_id, 'satisfied_by':None,
                    'superseded_by':None, 'blocked_reason':None}
            else:
                self.state['obligations'][action['obligation_id']].update(status='SUPERSEDED',
                    superseded_by={'obligation_id':action['replacement'], 'decision_id':decision.decision_id})
            self.save()
            return
        item, resolution = action['item'], action['resolution']
        key = item['work_item_id']
        path = self.root/'work-items'/(key+'.json')
        self.store.immutable_json(path, {'item': item, 'resolution': resolution,
            'created_by_decision': decision.decision_id, 'execution_run_id': self.execution_run_id})
        self.state.setdefault('work_items', {})[key] = {'work_item_ref':self.store.evidence_reference(path),
            'status':'READY' if resolution['kind'] in {'BUILD','REUSE','COMPOSE'} else
                     'BLOCKED' if resolution['kind'] == 'BLOCKED' else 'RESOLVED',
            'blocking':item['blocking'], 'node_ids':[key] if resolution['kind']=='BUILD' else resolution['node_ids'],
            'acceptance_goals':item['acceptance_goals'], 'history':['PLANNED','RESOLVED'],
            'created_by_decision':decision.decision_id, 'satisfied_by':[]}
        row = self.state['work_items'][key]
        if self.state.get('context_adaptation'):
            row['context_ref'] = self.state['context_adaptation']['current_context']
        if resolution['kind'] == 'EVIDENCE_REUSE':
            row.update(status='DONE', satisfied_by=resolution['evidence_refs'])
        row['history'].append(row['status'])
        if row['status'] == 'READY':
            row['status'] = 'EXECUTING'
            row['history'].extend(['EXECUTING','WAITING_WORKER'])
        self.save()

    def _identity_action(self, action, *, persist, decision_id):
        from veriarbor.strategy import StrategyDeclaration, ExperimentBinding, input_set_identity
        operation = action['operation']
        if operation == 'STRATEGY':
            if set(action)-{'operation','schema','parameters','metadata','portfolio'} or not {'schema','parameters'}<=set(action):
                raise ValueError('STRATEGY_ACTION_SCHEMA_INVALID')
            declaration = StrategyDeclaration.declare(action['parameters'], schema=action['schema'], metadata=action.get('metadata'))
            if 'portfolio' in action:
                from .context_adaptation import validate_portfolio
                validate_portfolio(action['portfolio'])
            if persist:
                path = self.root/'strategies'/(declaration.fingerprint+'.json')
                self.store.immutable_json(path, declaration.as_dict())
                self.state.setdefault('strategy_refs', {})[declaration.fingerprint] = self.store.evidence_reference(path)
                if 'portfolio' in action:
                    self.state.setdefault('strategy_metadata', {})[declaration.fingerprint] = action['portfolio']
            return
        if operation == 'EXPERIMENT':
            keys = {'operation','experiment_id','strategy_identity','input_refs','evaluator_identity','checker_identity'}
            if set(action) != keys or action['strategy_identity'] not in self.state.get('strategy_refs', {}):
                raise ValueError('EXPERIMENT_DECLARED_STRATEGY_REQUIRED')
            self.store.read_reference(self.state['strategy_refs'][action['strategy_identity']])
            self.store._validate_segment(action['experiment_id'])
            expected = getattr(self.session, 'campaign_checker_identities', {})
            if any(action.get(k) != expected.get(k) for k in ('checker_identity','evaluator_identity')):
                raise ValueError('EXPERIMENT_CHECKER_BINDING_MISMATCH')
            if self.state.get('context_adaptation'):
                from cgkn.state.project_evidence import preference_rows, preference_binding
                context = self.store.read_reference(self.state['context_adaptation']['current_context'])
                if (self.store.root/self.project_id/'.project'/'history.json').exists():
                    preferences = preference_rows(self.store, self.project_id, context['context_identity'], context['features'].get('object_id'))
                    route = preference_binding(action['strategy_identity'],
                        self.state.get('strategy_metadata', {}).get(action['strategy_identity'], {}), preferences)
                    if route is None:
                        raise ValueError('STRATEGY_CONFLICTS_WITH_EXPLICIT_PREFERENCE')
                    if any(ref not in action['input_refs'] for ref in route['preference_refs']):
                        raise ValueError('EXPERIMENT_PREFERENCE_INPUT_IDENTITY_REQUIRED')
            binding = ExperimentBinding(action['experiment_id'], action['strategy_identity'],
                input_set_identity(action['input_refs']), action['evaluator_identity'],
                action['checker_identity'], self.binding['campaign_id'])
            for reference in action['input_refs']:
                self.store.verify_reference(reference)
            old = self.state.get('experiment_refs', {}).get(binding.experiment_id)
            if old:
                document = self.store.read_reference(old)
                if document['experiment_identity'] != binding.fingerprint:
                    raise ValueError('EXPERIMENT_IMMUTABLE_BINDING')
            if persist:
                ref = self.store.bind_experiment(self.project_id, self.binding['execution_run_id'], binding, action['input_refs'])
                self.state.setdefault('experiment_refs', {})[binding.experiment_id] = ref
            return
        if set(action)-{'context_scope'} != {'operation','experiment_id','candidate_ref'}:
            raise ValueError('CANDIDATE_EXACT_EVIDENCE_REQUIRED')
        scope = action.get('context_scope')
        if 'context_scope' in action:
            adaptation = self.state.get('context_adaptation', {})
            references = adaptation.get('context_refs', []) + ([adaptation['current_context']] if adaptation.get('current_context') else [])
            if not scope or scope not in {self.store.read_reference(r)['context_identity'] for r in references}:
                raise ValueError('PROMOTION_DECLARED_CONTEXT_REQUIRED')
        reference = action['candidate_ref']
        allowed = self.state.get('experiment_results', {}).get(action['experiment_id'], [])
        if reference not in allowed:
            raise ValueError('CANDIDATE_NOT_AN_EXACT_EXPERIMENT_RESULT')
        candidate = self.store.read_reference(reference)
        experiment = self.store.read_reference(self.state['experiment_refs'][action['experiment_id']])
        if candidate['experiment_identity'] != experiment['experiment_identity']:
            raise ValueError('CANDIDATE_EXPERIMENT_MISMATCH')
        from cgkn.execution import BlockExecutionResult
        result = BlockExecutionResult.from_dict(self.store.read_reference(candidate['result_ref']))
        source = self.session.runner._authority(self.project_id, result.run_id)
        source.validate_execution_result(result)
        for check_ref in candidate['checker_result_refs']:
            checked = BlockExecutionResult.from_dict(self.store.read_reference(check_ref))
            self.session.runner._authority(self.project_id, checked.run_id).validate_execution_result(checked)
        if not candidate['checker_result_refs']:
            raise ValueError('CANDIDATE_INDEPENDENT_ACCEPTANCE_REQUIRED')
        history = self.state.get('candidate_selections', [])
        if operation == 'ROLLBACK' and not any(row['candidate_ref']==reference and row.get('context_scope')==scope for row in history):
            raise ValueError('ROLLBACK_REQUIRES_PREVIOUS_SELECTION')
        if persist:
            row = {'operation':operation, 'candidate_ref':reference, 'decision_id':decision_id}
            if scope: row['context_scope'] = scope
            self.store.immutable_json(self.root/'candidate-selections'/(decision_id+'.json'), row)
            self.state.setdefault('candidate_selections', []).append(row)
            if scope:
                self.state.setdefault('contextual_preferences', {})[scope] = {
                    'candidate_ref':reference, 'strategy_ref':self.state['strategy_refs'][experiment['strategy_identity']]}
            else:
                self.state['active_candidate_refs'] = [reference]
                self.state['active_strategy_ref'] = self.state['strategy_refs'][experiment['strategy_identity']]
                if self.state.get('context_adaptation'):
                    self.state['default_strategy_identity'] = experiment['strategy_identity']

    def experiment(self, experiment_id):
        reference = self.state.get('experiment_refs', {}).get(experiment_id)
        if not reference:
            raise ValueError('EXPERIMENT_NOT_DECLARED')
        return self.store.read_reference(reference)

    def _validate_obligation(self, action):
        self.refresh_obligations()
        rows = self.state['obligations']
        if action.get('change') == 'DECLARE':
            if set(action) != {'operation','change','obligation'}:
                raise ValueError('OBLIGATION_SCHEMA_INVALID')
            value = action['obligation']
            if (not isinstance(value, dict) or set(value) != {'obligation_id','blocking','subject_ref'}
                    or type(value['blocking']) is not bool or value['obligation_id'] in rows):
                raise ValueError('OBLIGATION_DECLARATION_INVALID')
            self.store._validate_segment(value['obligation_id'])
            goals = self.session.acceptance.view()['goals'] if self.session.acceptance else []
            allowed = {'goal:'+g['id'] for g in goals} | {'work:'+key for key in self.state.get('work_items', {})}
            if value['subject_ref'] not in allowed:
                raise ValueError('OBLIGATION_UNBOUND_SUBJECT')
        elif action.get('change') == 'SUPERSEDE':
            if set(action) != {'operation','change','obligation_id','replacement'}:
                raise ValueError('OBLIGATION_SCHEMA_INVALID')
            old, new = rows.get(action['obligation_id']), rows.get(action['replacement'])
            if (not old or not new or old['source'] != 'AGENT' or old is new
                    or old['subject_ref'] != new['subject_ref'] or (old['blocking'] and not new['blocking'])
                    or new['status'] == 'SUPERSEDED' or old['status'] == 'SUPERSEDED'):
                raise ValueError('OBLIGATION_SUPERSESSION_WEAKENS_OR_CYCLES')
        else:
            raise ValueError('OBLIGATION_TRANSITION_FORBIDDEN')

    def refresh_obligations(self):
        rows = self.state.setdefault('obligations', {})
        view = self.session.acceptance.view() if self.session.acceptance else {'obligations':{},'goals':[]}
        for ref, value in view['obligations'].items():
            key = 'requirement:'+ref
            rows.setdefault(key, {'obligation_id':key, 'campaign_id':self.binding['campaign_id'],
                'source':'GoalAcceptance', 'blocking':value['must'], 'status':'OPEN',
                'subject_ref':key, 'created_by_decision':None, 'satisfied_by':None,
                'superseded_by':None, 'blocked_reason':None})
        goals = {g['id']:g for g in view['goals']}
        for row in rows.values():
            if row['status'] == 'SUPERSEDED':
                continue
            kind, ref = row['subject_ref'].split(':', 1)
            if kind == 'requirement':
                verdict = view['obligations'][ref]['verdict']
                evidence = [g['evidence'] for g in view['goals'] if ref in g['requirement_refs'] and g.get('evidence')]
            elif kind == 'goal':
                verdict = goals[ref]['verdict']
                evidence = goals[ref].get('evidence')
            else:
                work = self.state['work_items'][ref]
                verdict = 'VERIFIED' if work['status']=='DONE' else 'FAILED' if work['status']=='REJECTED' else 'INSUFFICIENT_EVIDENCE'
                evidence = work['satisfied_by']
            row['status'] = 'SATISFIED' if verdict=='VERIFIED' else 'BLOCKED' if verdict=='FAILED' else (
                'IN_PROGRESS' if any(w['status'] in {'EXECUTING','WAITING_WORKER','VERIFYING'}
                                     for w in self.state.get('work_items', {}).values()) else 'OPEN')
            row['satisfied_by'] = evidence if verdict=='VERIFIED' else None
            row['blocked_reason'] = 'Independent acceptance failed' if verdict=='FAILED' else None
        return [k for k,v in rows.items() if v['blocking'] and v['status'] not in {'SATISFIED','SUPERSEDED'}]

    def refresh_work(self):
        goals = {g['id']:g for g in self.session.acceptance.view()['goals']} if self.session.acceptance else {}
        authority = self.session.runner._authority(self.project_id, self.execution_run_id)
        for row in self.state.get('work_items', {}).values():
            if row['status'] in {'SUPERSEDED','BLOCKED','RESOLVED'}:
                continue
            proofs = []
            for node_id in row['node_ids']:
                try:
                    result = self.store.load_result(self.project_id, self.execution_run_id, node_id)
                except RuntimeError:
                    continue
                if not result.succeeded:
                    authority.validate_failed_execution(result)
                    row['status'] = 'REJECTED'
                    break
                receipt = authority.validate_execution_result(result)
                self.session.runner._validate_dependencies(self.project_id, self.execution_run_id, [node_id])
                proofs.append({'run_id':receipt.run_id, 'node_id':node_id, 'receipt_id':receipt.receipt_id})
                item = self.store.read_reference(row['work_item_ref'])['item']
                if item.get('research'):
                    try:
                        reference = self._record_research_result(item, result)
                    except ValueError as exc:
                        row.update(status='REJECTED', research_error=str(exc))
                        break
                    if reference and reference not in row.setdefault('research_evidence_refs', []):
                        row['research_evidence_refs'].append(reference)
            else:
                if proofs and len(proofs) == len(row['node_ids']):
                    row['status'] = 'VERIFYING'
                    item = self.store.read_reference(row['work_item_ref'])['item']
                    if item.get('research') and not row.get('research_evidence_refs'):
                        row.update(status='REJECTED', research_error='RESEARCH_EVIDENCE_MISSING')
                        if row['history'][-1]!='REJECTED': row['history'].append('REJECTED')
                        continue
                    if all(goals.get(g, {}).get('verdict') == 'VERIFIED' for g in row['acceptance_goals']):
                        row['status'] = 'DONE'
                        row['satisfied_by'] = proofs
                        item = self.store.read_reference(row['work_item_ref'])['item']
                        if item.get('experiment_id'):
                            experiment = self.experiment(item['experiment_id'])
                            result = self.store.load_result(self.project_id, self.execution_run_id, row['node_ids'][0])
                            definition = self.session.runner._authority(self.project_id, result.run_id).committed_tree()['tree']
                            node = next(n for n in definition['nodes'] if n['id']==result.node_id)
                            if node['config'].get('experiment_binding') != experiment:
                                raise ValueError('EXPERIMENT_EXECUTION_BINDING_MISMATCH')
                            check_refs = []
                            for goal in row['acceptance_goals']:
                                evidence = goals[goal]['evidence']
                                check_refs.append(self.store.evidence_reference(self.store.run_dir(self.project_id, evidence['run_id'])/
                                    'attempts'/evidence['node_id']/(evidence['attempt_id']+'.json')))
                            candidate = {'experiment_identity':experiment['experiment_identity'],
                                'result_ref':self.store.evidence_reference(self.store.run_dir(self.project_id, result.run_id)/
                                    'attempts'/result.node_id/(result.attempt_id+'.json')), 'checker_result_refs':check_refs}
                            path = self.root/'experiment-results'/(stable_hash(candidate)+'.json')
                            self.store.immutable_json(path, candidate)
                            refs = self.state.setdefault('experiment_results', {}).setdefault(item['experiment_id'], [])
                            reference = self.store.evidence_reference(path)
                            if reference not in refs:
                                refs.append(reference)
                            if row.get('context_ref'):
                                context = self.store.read_reference(row['context_ref'])
                                outcome = {'evidence_type':'PERFORMANCE','context_scope':context['context_identity'],
                                    'strategy_ref':experiment['strategy_identity'], 'execution_refs':[candidate['result_ref'],*check_refs],
                                    'metrics':{'score':1},'uncertainty':'Independent acceptance in this execution only',
                                    'confidence':1.0,'source':{'class':'PROJECT_HISTORY'}, 'human_feedback_refs':[]}
                                project_refs = [r['reference'] for r in self.store.project_records(self.project_id)
                                    if r['value']['payload']['kind']=='PREFERENCE'] if (self.store.root/self.project_id/'.project'/'history.json').exists() else []
                                preferences = [r for r in experiment['input_refs'] if r in project_refs]
                                if preferences:
                                    outcome['human_feedback_refs'] = preferences
                                    outcome['preference_refs'] = preferences
                                    outcome['route_identity'] = stable_hash([experiment['strategy_identity'],
                                        sorted(preferences, key=stable_hash)])
                                path = self.root/'evidence'/(stable_hash(outcome)+'.json')
                                self.store.immutable_json(path, outcome)
                                ref = self.store.evidence_reference(path)
                                evidence_refs = self.state['context_adaptation']['evidence_refs']
                                if ref not in evidence_refs: evidence_refs.append(ref)
            if row['history'][-1] != row['status']:
                row['history'].append(row['status'])
        return [key for key,row in self.state.get('work_items', {}).items()
                if row['blocking'] and row['status'] not in {'DONE','SUPERSEDED'}]

    def _record_research_result(self, item, result):
        from .context_adaptation import validate_evidence, research_key
        payload = result.as_dict()['outputs'].get('research_evidence')
        if payload is None:
            return
        validate_evidence(payload)
        request = item['research']
        brief = payload.get('brief', {})
        if (payload['evidence_type']!='RESEARCH' or research_key(request['question'],
                request['context_ref'],request['source_scope']) != research_key(
                brief.get('research_question'),payload['context_scope'],brief.get('source_scope'))):
            raise ValueError('RESEARCH_RESULT_SCOPE_MISMATCH')
        payload['execution_refs'] = [self.store.evidence_reference(self.store.run_dir(self.project_id,result.run_id)/
            'attempts'/result.node_id/(result.attempt_id+'.json'))]
        path = self.root/'evidence'/(stable_hash(payload)+'.json')
        self.store.immutable_json(path, payload)
        reference = self.store.evidence_reference(path)
        refs = self.state['context_adaptation']['evidence_refs']
        if reference not in refs: refs.append(reference)
        return reference

    def known_raw(self, text, tree):
        raw_hash, preconditions = stable_hash(text), self.preconditions(tree)
        return next((row for row in self.state['failed_actions'].values()
                     if row.get('raw_payload_hash') == raw_hash
                     and row['preconditions_hash'] == preconditions), None)

    def raw_action(self, feedback, tree):
        raw = feedback.get('raw_response')
        if raw is None:
            raw = feedback.get('raw_evidence', feedback.get('protocol_error', {}))
        previous = self.known_raw(raw, tree)
        failure_class = previous['failure_class'] if previous else feedback.get('error_type', 'INVALID_PROTOCOL')
        signature = stable_hash({'action_class': 'RAW_INVALID_ACTION', 'payload_hash': stable_hash(raw),
            'failure_class': failure_class, 'target': feedback.get('protocol_error', {}).get('fields', [])})
        preconditions = self.preconditions(tree)
        self.current.update(action_class='RAW_INVALID_ACTION', raw_payload_hash=stable_hash(raw),
            action_signature=signature, preconditions_hash=preconditions, failure_key=signature+':'+preconditions)
        self.store.immutable_json(self.root/'cycles'/f"{self.current['cycle_index']:06d}-action.json", self.current)
        if previous:
            return {**feedback, 'error_type': 'KNOWN_FAILED_ACTION', 'original_failure_class': failure_class,
                    'error': previous['reason'], 'retry_allowed_when': 'preconditions change'}
        return feedback

    def observe(self, failures=None, results=None):
        if self.current is None:
            return
        number = self.current['cycle_index']
        self.refresh_work()
        self.refresh_obligations()
        execution_run_id = self.current.get('execution_run_id', self.execution_run_id)
        root = self.store.run_dir(self.project_id, execution_run_id)
        events = self.store.load_events(self.project_id, execution_run_id)[self.current['event_offset']:]
        rejected = [e.as_dict() for e in events if e.event_type in {
            'AGENT_DECISION_REJECTED', 'AGENT_FINISH_REJECTED'}]
        receipts = []
        for event in events:
            if event.event_type != 'NODE_FINISHED': continue
            path = root / 'attempts' / event.node_id / (event.attempt_id + '.json')
            if not path.is_file(): raise ValueError('CAMPAIGN_RECEIPT_MISSING')
            result = json.loads(path.read_text(encoding='utf-8'))
            receipts.append({'path': str(path), 'sha256': stable_hash(path.read_bytes()),
                             'node_id': event.node_id, 'attempt_id': event.attempt_id,
                             'status': result['status'], 'error': result.get('error'),
                             'checker_result': result.get('metadata', {}).get('deliverable_check', {}),
                             'commit_receipt_id': result.get('metadata', {}).get('node_commit_receipt_id')})
        decision = root / 'agent' / f'decision-{number:02d}.json'
        observation = {**self.binding, **self.current,
            'observation_id': self.binding['campaign_id'] + ':' + str(number),
            'decision_ref': str(decision) if decision.exists() else None,
            'execution_result_refs': receipts, 'rejections': rejected,
            'failures': failures or {}, 'recent_results': results or {},
            'acceptance': self.session.acceptance.view() if self.session.acceptance else {},
            'work_items': self.state.get('work_items', {}),
            'obligations': self.state.get('obligations', {}),
            'authority': 'visible evidence only; not a completion or promotion verdict'}
        path = self.root / 'cycles' / f'{number:06d}-observation.json'
        self.store.immutable_json(path, observation)
        if rejected and self.current.get('failure_key'):
            key = self.current['failure_key']
            previous = self.state['failed_actions'].get(key, {})
            self.state['failed_actions'][key] = {
                'action_class': self.current.get('action_class', 'PARSED_ACTION'),
                'raw_payload_hash': self.current.get('raw_payload_hash'),
                'action_signature': self.current['action_signature'],
                'preconditions_hash': self.current['preconditions_hash'],
                'failure_class': rejected[-1]['data'].get('original_failure_class',
                    rejected[-1]['data'].get('error_type', 'FINALIZATION_REJECTED')),
                'reason': rejected[-1]['data'].get('error', rejected[-1]['data'].get('reason')),
                'first_seen': previous.get('first_seen', number), 'last_seen': number,
                'attempt_count': previous.get('attempt_count', 0) + 1,
                'retry_allowed_when': 'preconditions change'}
        self.state.update(cycle_index=number, last_observation_ref=str(path), status='WAITING_AGENT')
        self.current = None
        self.save()

    def context(self):
        from .context_adaptation import prepare_view
        latest = self.state['last_observation_ref']
        return {**self.binding, 'active_run_id': self.state['active_run_id'],
                **({'context_adaptation':prepare_view(self.state, self.store, self.session.known_capabilities)}
                   if self.state.get('context_adaptation') else {}),
                'budget':self.budget_view(),
                'active_execution_run_id': self.execution_run_id,
                'cycle_index': self.state['cycle_index'],
                'latest_observation': json.loads(Path(latest).read_text(encoding='utf-8')) if latest else None,
                'latest_observation_ref': self.store.evidence_reference(Path(latest)) if latest else None,
                'failed_actions': list(self.state['failed_actions'].values())[-20:],
                'work_items': self.state.get('work_items', {}),
                'obligations': self.state.get('obligations', {}),
                'strategy_refs': self.state.get('strategy_refs', {}),
                'experiment_refs': self.state.get('experiment_refs', {}),
                'experiment_results': self.state.get('experiment_results', {}),
                'candidate_selections': self.state.get('candidate_selections', []),
                'history_ref': str(self.root / 'cycles'),
                'instruction': 'Execution results require your next decision. Only explicit finish with current independent acceptance can complete the campaign.'}

    def finish(self, result):
        self.observe()
        # ProjectSession GOALS_VERIFIED is reachable only through Agent finish
        # because the idle-service shortcut is prohibited for campaigns.
        status = ('COMPLETE' if result.status == 'GOALS_VERIFIED' else 'STOPPED' if result.status=='AGENT_STOP'
                  else 'WAITING_AGENT' if result.status in {'STOPPED','AGENT_INPUT_REQUIRED','WAITING_FOR_PREFERENCE'} else 'BLOCKED')
        outcome = 'AGENT_COMPLETE' if status=='COMPLETE' else 'AGENT_STOP' if status=='STOPPED' else 'SYSTEM_BLOCKED' if status=='BLOCKED' else None
        self.state.update(status=status, terminal_outcome=outcome, terminal_reason=result.escalation_reason or None)
        if status in {'COMPLETE','STOPPED'}:
            self.store.immutable_json(self.root / 'terminal-result.json', result.as_dict())
        self.save()
