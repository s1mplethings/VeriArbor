"""EA-2 authority over FileRunStore. Events are truth; views are disposable.

This is a trusted host service, not an OS sandbox. Workers receive permit data,
never this service or its store handle. No worker-supplied receipt is trusted.
"""
from contextlib import contextmanager
from copy import deepcopy
from dataclasses import asdict, replace
from pathlib import Path
import hashlib
import json
import math
import os
import uuid

from veriarbor.capability import CapabilityContract, CapabilityGateState
from veriarbor.model import stable_hash
from veriarbor.governance import (GovernanceError, InputBinding, EvaluationScope,
    independence_summary, ClaimEvidenceRelation)
from veriarbor.execution_authority import (
    NodeExecutionPermit, NodeExecutionResult, NodeCommitReceipt, DecisionRecord,
    CriticalCheckRegistry, NodeRuntimeRecord, EFFECT_OPERATIONS, utc_now)


from cgkn.artifacts.hash import file_hash


def _validate_event_chain_row(row, sequence, previous):
    if row['sequence'] != sequence or row['previous_hash'] != previous:
        raise ValueError('AUTHORITY_EVENT_CHAIN_REJECT')
    if stable_hash({k:v for k,v in row.items() if k != 'event_hash'}) != row['event_hash']:
        raise ValueError('AUTHORITY_EVENT_HASH_REJECT')
    if row.get('schema_version') == '2' and (not row.get('event_id')
            or row.get('payload_hash') != stable_hash(row['data'])
            or row.get('previous_event_hash') != row['previous_hash']):
        raise ValueError('AUTHORITY_PAYLOAD_REJECT')
    return row['event_hash']


class ExecutionAuthority:
    def __init__(self, store, project_id, run_id, *, registry=None):
        self.store, self.project_id, self.run_id = store, project_id, run_id
        self.root = store.run_dir(project_id, run_id) / 'NODE_RUNTIME'
        self.root.mkdir(parents=True, exist_ok=True)
        self.registry = registry or CriticalCheckRegistry()
        self.authority_id = 'host:' + stable_hash(str(store.root.resolve()))
        self._verified_events = 0, b'', False, ()
        self._read_events = None

    def _lock(self):
        return self.store.exclusive_file(self.root / 'authority.lock', wait_seconds=5)

    def events(self):
        # Callers own their projection and can mutate it.
        return deepcopy(list(self._event_snapshot()))

    @contextmanager
    def read_snapshot(self):
        """Use one verified event view for a single read-only operation."""
        if self._read_events is not None:
            raise ValueError('AUTHORITY_SNAPSHOT_ALREADY_OPEN')
        rows = self._event_snapshot()
        self._read_events = rows
        try:
            yield
        finally:
            self._read_events = None
        if self._event_snapshot() is not rows:
            # An empty log may be represented by more than one empty tuple.
            if rows or self._verified_events[3]:
                raise ValueError('AUTHORITY_SNAPSHOT_CHANGED: retry the query')

    def _event_snapshot(self):
        """Validate the log in bounded reads and reuse only a verified byte prefix."""
        if self._read_events is not None:
            return self._read_events
        path = self.root / 'events.jsonl'
        try:
            stream = path.open('rb')
        except FileNotFoundError:
            return ()
        try:
            with stream:
                size, fingerprint, terminated, previous_rows = self._verified_events
                digest = hashlib.sha256()
                remaining = size
                while remaining:
                    chunk = stream.read(min(1024 * 1024, remaining))
                    if not chunk:
                        break
                    digest.update(chunk)
                    remaining -= len(chunk)
                rows = []
                if not remaining and size and digest.digest() == fingerprint:
                    if not stream.peek(1):
                        return previous_rows
                    if terminated:
                        rows = list(previous_rows)
                if not rows:
                    stream.seek(0)
                    digest = hashlib.sha256()
                previous = rows[-1]['event_hash'] if rows else ''
                for line in stream:
                    digest.update(line)
                    row = json.loads(line.decode('utf-8'))
                    previous = _validate_event_chain_row(row, len(rows), previous)
                    rows.append(row)
                    terminated = line.endswith(b'\n')
                result = tuple(rows)
                self._verified_events = stream.tell(), digest.digest(), terminated, result
                return result
        except (ValueError, KeyError, TypeError) as exc:
            raise GovernanceError('AUTHORITY_INTEGRITY_FAILURE', str(exc)) from exc

    def _append(self, kind, node_id='', **data):
        if self._read_events is not None:
            raise ValueError('AUTHORITY_SNAPSHOT_READ_ONLY')
        self.store.require_current_project_run(self.project_id, self.run_id)
        if (self.root.parent/'successor_binding.json').exists():
            raise ValueError('EXECUTION_RUN_SEALED_BY_SUCCESSOR')
        events = self._event_snapshot()
        row = dict(sequence=len(events), previous_hash=events[-1]['event_hash'] if events else '',
                   event_type=kind, node_id=node_id, project_id=self.project_id,
                   run_id=self.run_id, timestamp=utc_now(), data=data)
        row.update(schema_version='2',event_id='event-'+uuid.uuid4().hex,
                   previous_event_hash=row['previous_hash'],payload_hash=stable_hash(data))
        row['event_hash'] = stable_hash(row)
        with (self.root/'events.jsonl').open('a', encoding='utf-8') as f:
            f.write(json.dumps(row, ensure_ascii=False) + '\n'); f.flush(); os.fsync(f.fileno())
        if node_id:
            self.store._validate_segment(node_id)
            self.store.atomic_json(self.root/'nodes'/(node_id+'.json'), self.node_view(node_id))
        return row

    def _find(self, kind, key, value):
        return deepcopy(next((e['data'] for e in reversed(self._event_snapshot())
                             if e['event_type'] == kind and e['data'].get(key) == value), None))

    def committed_tree(self):
        local=next((e['data'] for e in reversed(self._event_snapshot())
                    if e['event_type']=='TREE_COMMITTED'), None)
        if local is not None:
            return deepcopy(local)
        record=self.store.succession(self.project_id,self.run_id)
        if record and 'structure_ref' in record:
            return self._inherited_structure(record)['commit']
        return None

    def structure_contracts(self, commit):
        # Structural contracts are readable across Runs; permits remain local.
        admitted=self._find('PROPOSAL_ADMITTED','admission_id',commit['admission_id'])
        if admitted:
            return admitted['contracts']
        record=self.store.succession(self.project_id,self.run_id)
        if record and 'structure_ref' in record:
            source=self._inherited_structure(record)
            if source['commit'] == commit:
                return source['contracts']
        raise ValueError('STRUCTURE_ADMISSION_REQUIRED')

    def _inherited_structure(self, record):
        if 'project_parent' in record:
            self.store.verify_project_successor(self.project_id,self.run_id,record)
        else:
            self.store.execution_lineage(self.project_id,self.run_id)
        source=self.store.verify_reference(record['structure_ref'])
        if not source.is_relative_to(self.store.root/self.project_id):
            raise ValueError('PROJECT_STRUCTURE_SCOPE_MISMATCH')
        return self.store.read_reference(record['structure_ref'])

    def chain_checkpoint(self):
        events=self._event_snapshot()
        return dict(kind='AuthorityChainCheckpoint',schema_version='1',scope='node_authority_checkpoint',
            project_id=self.project_id,run_id=self.run_id,authority_id=self.authority_id,
            sequence=len(events)-1,event_hash=events[-1]['event_hash'] if events else '')

    def verify_checkpoint(self,document,*,anchor=None,require_signature=False):
        if require_signature or 'signature' in document:
            from cgkn.state.release_authorization import verify_authority_checkpoint_signature
            try:verify_authority_checkpoint_signature(document,anchor or {})
            except ValueError as exc:raise GovernanceError('AUTHORITY_INTEGRITY_FAILURE',str(exc)) from exc
        if any(document.get(k)!=v for k,v in self.chain_checkpoint().items() if k not in {'sequence','event_hash'}):
            raise GovernanceError('AUTHORITY_INTEGRITY_FAILURE','checkpoint identity')
        events=self._event_snapshot();position=document.get('sequence')
        if (not isinstance(position,int) or position<0 or position>=len(events)
                or events[position]['event_hash']!=document.get('event_hash')):
            raise GovernanceError('AUTHORITY_INTEGRITY_FAILURE','checkpoint chain prefix')
        return True

    def admit(self, tree, version, proposal, *, known_capabilities, catalog, policy):
        """Call real Admission, persist its result, never accept an admitted=True claim."""
        from cgkn.orchestration.admission import admit_proposal
        with self._lock():
            if proposal.project_id != self.project_id:
                raise ValueError('PROJECT_SCOPE_REJECT')
            current = self.committed_tree()
            from cgkn.orchestration.capability_tree import _thaw,_freeze
            original_proposal=_thaw(_freeze(proposal.as_dict()));rebase=None
            if current and (current['tree'] != tree.as_dict() or current['tree_version'] != version):
                tree,version,proposal,rebase=self._rebase_proposal(tree,version,proposal,current)
            if not current and any(n.executable for n in tree.nodes):
                raise ValueError('UNMANAGED_TREE_MUTATION: initial executable tree needs import, not adoption')
            result = admit_proposal(tree, version, proposal, known_capabilities=known_capabilities,
                                    catalog=catalog, policy=policy)
            if result.valid:
                from cgkn.orchestration.admission import REMOTE_EFFECTS, AdmissionResult
                for n in result.preview.nodes:
                    if not n.executable:continue
                    if n.config.get('capability_contract_id',n.capability_ref) != n.capability_ref:
                        result=AdmissionResult(False,'CAPABILITY_IDENTITY_MISMATCH','config cannot replace the registered node identity');break
                    domains=set(n.config.get('leaf_contract',{}).get('effect_domains',()))
                    allowed=(set(policy.allowed_effect_domains)-set(REMOTE_EFFECTS)) | (set(REMOTE_EFFECTS) if policy.allow_remote_effects else set())
                    if not domains<=allowed:
                        result=AdmissionResult(False,'UNAUTHORIZED_EFFECT','updated node exceeds policy');break
            if result.valid:
                from cgkn.orchestration.tree_edits import GraphEditRejected
                try:
                    self.validate_preview_transition(tree, result.preview,
                        checks=policy.compatibility_checks,
                        retries={op['node_id'] for op in proposal.proposed_operations
                                 if op['operation']=='retry_node'})
                    self.validate_write_order(result.preview)
                    self.validate_recovery_tree(result.preview, retry_nodes={op['node_id']
                        for op in proposal.proposed_operations if op['operation'] in {'retry_node','update_config'}})
                except GraphEditRejected as exc:
                    result=AdmissionResult(False,str(exc).split(':',1)[0],str(exc))
            if result.valid:
                try:
                    resolved=self._resolved_requirements(result.preview.as_dict())
                    touched={op['node_id'] for op in proposal.proposed_operations}
                    for node in result.preview.nodes:
                        if node.id not in resolved:continue
                        expected=resolved[node.id]['bindings'];actual=dict(node.config.get('requirement_bindings',{}))
                        if set(expected)!=set(actual) or (node.id in touched and expected!=actual):
                            raise ValueError('REQUIREMENT_DEPENDENCY_BINDING_MISSING: '+node.id)
                except ValueError as exc:
                    result=AdmissionResult(False,'REQUIREMENT_BINDING_REJECT',str(exc))
            aid = 'admission-' + uuid.uuid4().hex
            authorized_nodes={op['node_id'] for op in proposal.proposed_operations}
            if result.valid:
                from cgkn.orchestration.execution_dag import compile_tree
                from cgkn.orchestration.invalidation import downstream_closure
                invalidated={op['node_id'] for op in proposal.proposed_operations
                             if op['operation'] in {'retry_node','update_config'}}
                if invalidated:
                    authorized_nodes.update(downstream_closure(compile_tree(result.preview),invalidated))
            self._append('PROPOSAL_ADMITTED' if result.valid else 'PROPOSAL_REJECTED',
                         admission_id=aid, proposal_id=proposal.proposal_id,
                         original_proposal=original_proposal,rebase_preconditions=rebase,
                         valid=result.valid, code=result.code, base_version=version,
                         base_tree=tree.as_dict(), tree=result.preview.as_dict() if result.preview else None,
                         contracts=dict(policy.capability_contracts),
                         growth_constraints=dict(policy.growth_constraints),compatibility_checks=list(policy.compatibility_checks),
                         budget_scope=dict(policy.execution_budget) if policy.budget_state=='OK' else {},
                         authorized_nodes=sorted(authorized_nodes))
            return aid, result

    def validate_component_switch(self,old,new,tree,checks,workspace):
        """Existing authority authenticates an operator-bound finite compatibility test."""
        from cgkn.artifacts.evidence_identity import identity
        from cgkn.execution.file_actions import BoundedFileActions
        checker_id=new.get('compatibility_node')
        if not checker_id or checker_id not in tree.by_id:raise ValueError('independent compatibility node required')
        check_node=tree.by_id[checker_id]
        if check_node.config.get('executor_ref')!='local.python-test@1':raise ValueError('registered independent test execution required')
        result=self.store.load_result(self.project_id,self.run_id,checker_id)
        receipt=self.validate_execution_result(result)
        observation=result.as_dict()['outputs'].get('test_observation',{})
        if observation.get('status')!='PASS':raise ValueError('compatibility tests did not pass')
        source_files={r['path']:r['sha256'] for r in observation.get('files',[])}
        spec=next((dict(r) for r in checks if source_files.get(r['test_path'])==r['sha256']),None)
        if not spec:raise ValueError('compatibility test source is not operator-authorized')
        if set(check_node.config.get('pytest_args',()))-{spec['test_path'],'-q','-v'}:raise ValueError('compatibility test selection must run the complete declared module')
        if check_node.config.get('compatibility_test_source',{}).get('sha256')!=spec['sha256']:raise ValueError('isolated operator test mode required')
        before=old.get('bindings',{});after=new.get('bindings',{})
        if set(before)!=set(after) or old.get('portable_boundary_hashes')!=new.get('portable_boundary_hashes'):
            raise ValueError('consumer Port boundary changed; explicit adapter/new capability required')
        producers=set();paths=set();producer_receipts={}
        for port in before:
            if before[port]==after[port]:continue
            for binding in (before[port],after[port]):
                producer=binding['node_id'];producers.add(producer)
                if producer not in tree.by_id:raise ValueError('compatibility producer missing')
                node=tree.by_id[producer]
                path=node.config['output_paths'][binding['port_id']];paths.add(path)
                outcome=self.store.load_result(self.project_id,self.run_id,producer)
                self.validate_execution_result(outcome)
                producer_receipts[producer]=outcome.metadata['node_commit_receipt_id']
        if not producers or not producers<=set(check_node.depends_on) or not paths<=set(spec['subjects']):
            raise ValueError('compatibility check does not bind both actual producer outputs')
        actions=BoundedFileActions(workspace)
        subjects={'subject/'+name:file_hash(actions._path(name)) for name in [spec['test_path'],*spec['subjects']]}
        if subjects!=result.as_dict()['metadata'].get('deliverable_check',{}).get('subjects'):
            raise ValueError('compatibility observation subjects changed')
        if file_hash(actions._path(spec['test_path']))!=spec['sha256']:raise ValueError('compatibility checker changed')
        return {'checker_node':checker_id,'receipt_id':receipt.receipt_id,'checker_specification':identity(spec),
            'subjects':subjects,'producer_receipts':producer_receipts,'old_bindings':before,'new_bindings':after,
            'scope':'operator-declared finite compatibility cases; no universal behavioral claim'}

    def _rebase_proposal(self,tree,version,proposal,current):
        """Prove unchanged local premises, then use the ordinary Admission again.

        Only a recorded base is eligible. The original proposal remains in the
        admission event; the derived proposal has its own identity and base.
        """
        from cgkn.orchestration.capability_tree import CapabilityTree
        from cgkn.artifacts.evidence_identity import identity
        events=self.events()
        base=next((e for e in events if e['event_type']=='TREE_COMMITTED'
            and e['data']['tree_version']==version and e['data']['tree']==tree.as_dict()),None)
        if base is None or proposal.base_tree_version!=version:raise ValueError('UNMANAGED_TREE_MUTATION')
        old={n['id']:n for n in tree.as_dict()['nodes']};new={n['id']:n for n in current['tree']['nodes']}
        scope=set();added=set();writes=set();reads=set()
        for operation in proposal.proposed_operations:
            key=operation['node_id'];payload=operation.get('payload') or operation
            if operation['operation']=='add_node':added.add(key)
            else:scope.add(key)
            scope.update(payload.get('depends_on',()))
            scope.update(x for x in (payload.get('parent_id'),payload.get('dependency')) if x)
            cfg=payload.get('config',{});leaf=cfg.get('leaf_contract',{})
            writes.update(leaf.get('target_scope',()))
            reads.update(leaf.get('read_scope',()))
            reads.update(leaf.get('read_subjects',{}))
        pending=list(scope)
        while pending:
            key=pending.pop()
            if key not in old:
                if key in added:scope.discard(key);continue
                raise ValueError('LOCAL_PROPOSAL_CONFLICT: missing base dependency')
            for dep in (*old[key].get('depends_on',()),old[key].get('parent_id')):
                if dep and dep not in scope:scope.add(dep);pending.append(dep)
            writes.update(old[key].get('config',{}).get('leaf_contract',{}).get('target_scope',()))
            reads.update(old[key].get('config',{}).get('leaf_contract',{}).get('read_scope',()))
        if added & set(new):raise ValueError('LOCAL_PROPOSAL_CONFLICT: new identity already exists')
        if any(old[key]!=new.get(key) for key in scope):raise ValueError('LOCAL_PROPOSAL_CONFLICT: related node changed')
        # Equal final bytes cannot conceal a removed and recreated node.
        for event in events[base['sequence']+1:]:
            if event['event_type']=='TREE_COMMITTED' and not scope<={n['id'] for n in event['data']['tree']['nodes']}:
                raise ValueError('LOCAL_PROPOSAL_CONFLICT: node incarnation changed')
        def overlaps(a,b):return a=='workspace' or b=='workspace' or a==b or a.startswith(b+'/') or b.startswith(a+'/')
        changed={key for key in set(old)|set(new) if old.get(key)!=new.get(key)}
        for key in changed:
            for node in (old.get(key),new.get(key)):
                if node is None:continue
                leaf=node.get('config',{}).get('leaf_contract',{})
                if any(overlaps(a,b) for a in writes|reads for b in leaf.get('target_scope',())):
                    raise ValueError('LOCAL_PROPOSAL_CONFLICT: producer or output scope changed')
                if any(overlaps(a,b) for a in writes for b in leaf.get('read_scope',())):
                    raise ValueError('LOCAL_PROPOSAL_CONFLICT: consumer scope changed')
        proof={'base_version':version,'current_version':current['tree_version'],
            'local_nodes':{key:identity(old[key]) for key in sorted(scope)},
            'absent_nodes':sorted(added),'changed_unrelated_nodes':sorted(changed)}
        derived=replace(proposal,proposal_id=proposal.proposal_id+'-rebase-'+identity(proof)[:16],
            base_tree_version=current['tree_version'])
        return CapabilityTree.from_dict(current['tree']),current['tree_version'],derived,proof

    def _isolate_interrupted_proposal_locked(self, *, ledger_path, candidates, authority_reference, cold_start=False):
        """Fence local proposal application, without settling its remote call or resources.

        Only an abandoned, non-executable proposal with no published/submitted
        output and no graph consumers can be isolated. Caller authenticates the
        frozen candidates; this method rechecks their receipts under the lock.
        """
        from datetime import datetime
        tree = self.committed_tree()
        nodes = {n['id']: n for n in tree['tree']['nodes']}
        key = PLANNING_ROOT_ID
        view = self.node_view(key)
        if view.get('permit_status') != 'ACTIVE': return None
        permit = self._permit(view['permit_id'])
        node = nodes[key]
        if (permit.executor_identity != PLANNING_EXECUTOR_ID
                or set(permit.allowed_effects) != {'external_network'}
                or permit.input_bindings.get('_output_paths')
                or node.get('executable', False)
                or any(key in n.get('depends_on', []) for n in nodes.values())):
            raise ValueError('LOCAL_OBSERVATION_RELATED_EFFECT: proposal can affect candidates')
        events = self.events()
        issued = next(e for e in events if e['event_type']=='NODE_PERMIT_ISSUED' and e['data']['permit_id']==permit.permit_id)
        if any(e['event_type']=='TREE_COMMITTED' for e in events[issued['sequence']+1:]):
            raise ValueError('LOCAL_OBSERVATION_GRAPH_CHANGED: reconcile proposal application')
        effects = [e for e in events if e['data'].get('permit_id')==permit.permit_id]
        if any(e['event_type'] in {'NODE_RESULT_SUBMITTED','NODE_COMMITTED'} or
               (e['event_type'] in {'NODE_EFFECT_USED','NODE_EFFECT_STARTED','NODE_EFFECT_FINISHED'}
                and e['data'].get('operation') != 'PROVIDER_CALL') for e in effects):
            raise ValueError('LOCAL_OBSERVATION_RELATED_EFFECT: submitted or non-provider effect')
        # A source revision may fence abandoned initial planning when no
        # business node exists at all. This is an exact empty-business-tree
        # proof, never an empty candidate assertion for an existing product.
        if cold_start and (candidates or set(nodes)!={key}):
            raise ValueError('COLD_PLANNING_BUSINESS_TREE_PRESENT')
        if not candidates and not cold_start: raise ValueError('LOCAL_OBSERVATION_CANDIDATES_REQUIRED')
        for producer, row in candidates.items():
            receipt = self.validate_execution_result(self.store.load_result(self.project_id,self.run_id,producer))
            if receipt.receipt_id != row['receipt_id'] or not row['artifacts']:
                raise ValueError('LOCAL_OBSERVATION_CANDIDATE_MISMATCH')
        records=[]
        for request_path in (self.store.run_dir(self.project_id,self.run_id)/'provider_calls').glob('*/request.json'):
            request=json.loads(request_path.read_text(encoding='utf-8'))
            if request.get('execution_identity') != dict(project_id=self.project_id,run_id=self.run_id,node_id=key,attempt_id='planning-'+str(permit.execution_epoch)):continue
            error_path=request_path.with_name('error.json')
            if not error_path.is_file() or request_path.with_name('response.json').exists():
                raise ValueError('LOCAL_OBSERVATION_RESPONSE_UNRESOLVED')
            error=json.loads(error_path.read_text(encoding='utf-8'))
            diagnostic=error.get('gateway_diagnostic') or {}
            queued_unknown=(error.get('category')=='provider_queue_deadline'
                and diagnostic.get('error_code')=='provider_queue_deadline'
                and diagnostic.get('upstream_submission')=='UNKNOWN'
                and diagnostic.get('upstream_first_event') is False
                and diagnostic.get('upstream_complete') is False
                and error.get('provider_dispatched') is None
                and diagnostic.get('client_call_key')==request.get('identity')
                and diagnostic.get('client_run_id')==self.run_id)
            if (error.get('identity')!=request.get('identity') or error.get('completed_response')
                    or not (error.get('outcome_unknown') is True or queued_unknown)):
                raise ValueError('LOCAL_OBSERVATION_UNKNOWN_PROOF_REQUIRED')
            records.append((request_path,request,error_path,error))
        if len(records)!=1:raise ValueError('LOCAL_OBSERVATION_EXACT_REQUEST_REQUIRED')
        path,request,error_path,error=records[0]
        ledger_path=Path(ledger_path)
        ledger=json.loads(ledger_path.read_text(encoding='utf-8'))
        diagnostic=error.get('gateway_diagnostic') or {}
        def retained_remote_state(c):
            if c.get('status')=='INTERRUPTED_UNKNOWN' and error.get('outcome_unknown') is True:return True
            return (queued_unknown and c.get('status')=='FAILED'
                and c.get('call_id')==diagnostic.get('client_call_id')
                and c.get('request_identity')==diagnostic.get('request_identity')
                and c.get('input_tokens')=='TOKEN_USAGE_UNAVAILABLE'
                and c.get('output_tokens')=='TOKEN_USAGE_UNAVAILABLE'
                and not c.get('response_received_at') and not c.get('authoritative_response_ref'))
        calls=[c for c in ledger['calls'] if c.get('run_id')==self.run_id and
               c.get('case_id')==self.project_id and
               c.get('purpose')=='PLANNING' and retained_remote_state(c) and
               c.get('provider')==request['config']['model'] and c.get('model')==request['config']['model_id'] and
               c.get('request_started_at') and c.get('finished_at') and
               request['started_at'] <= datetime.fromisoformat(c['request_started_at']).timestamp() <= error['ended_at'] and
               abs(datetime.fromisoformat(c['finished_at']).timestamp()-error['ended_at'])<2]
        if len(calls)!=1 or not process_definitely_exited(calls[0].get('owner_pid')):
            raise ValueError('LOCAL_OBSERVATION_OWNER_NOT_PROVEN_EXITED')
        proof={'authority_reference':authority_reference,'request':{'path':str(path),'sha256':file_hash(path)},
            'error':{'path':str(error_path),'sha256':file_hash(error_path)},
            'ledger':{'path':str(ledger_path),'sha256':file_hash(ledger_path),'call_id':calls[0]['call_id']},
            'candidates':candidates,'tree_commit':tree['tree_version'],
            'cold_start_no_business_nodes':cold_start,'provider_status_preserved':calls[0]['status'],
            'local_application':'FENCED_NOT_APPLIED','upstream':'UNKNOWN_UNCHANGED','resource_reservation':'UNCHANGED'}
        # Revoke stops staging/submission/commit even if a late response arrives.
        # Deliberately do NOT call revoke_permit's resource settlement here.
        self._append('NODE_PERMIT_REVOKED',key,permit_id=permit.permit_id,
            reason='LOCAL_PROPOSAL_APPLICATION_ISOLATED',proof=proof)
        return proof

    def assert_nodes_stable(self, node_ids):
        """Called under authority lock, shared with Permit issue and graph commit."""
        from cgkn.orchestration.tree_edits import GraphEditRejected
        events = self._event_snapshot()
        for key in node_ids:
            view = self._node_view(key,events)
            if view.get('permit_status') == 'ACTIVE':
                permit=self.permit(view['permit_id'])
                if key==PLANNING_ROOT_ID and _definitely_unsubmitted(
                        self.store.run_dir(self.project_id,self.run_id)/'provider_calls',permit,self.project_id,self.run_id):
                    if any(e['data'].get('permit_id')==permit.permit_id and e['event_type'] in {'NODE_EFFECT_USED','NODE_EFFECT_STARTED'} for e in events):
                        raise GraphEditRejected('V01_RELATED_EFFECT_UNKNOWN: recorded effects require explicit reconciliation')
                    self._append('NODE_PERMIT_REVOKED',key,permit_id=permit.permit_id,reason='RECORDED_PLANNING_NOT_SUBMITTED')
                    self._resource_update(permit,'BLOCKED',{'failure_category':'RECORDED_PLANNING_NOT_SUBMITTED'})
                    events = self._event_snapshot()
                else:raise GraphEditRejected('V01_RELATED_WORK_ACTIVE: wait for '+key+' to settle, then revise from current base')
            rows = [e for e in events if e['node_id']==key and e['event_type']=='NODE_EXECUTION_FAILED']
            if rows:
                result = self.store.load_result(self.project_id,self.run_id,key)
                if result.error and result.error.details.get('outcome_unknown'):
                    raise GraphEditRejected('V01_RELATED_EFFECT_UNKNOWN: reconcile '+key+' before revision')

    def validate_preview_transition(self, previous, proposed, *, checks=(), retries=()):
        """Revalidate structural edits against settled effects and current evidence."""
        from cgkn.orchestration.tree_edits import GraphEditRejected
        from cgkn.orchestration.execution_dag import compile_tree
        from cgkn.orchestration.invalidation import downstream_closure
        old=previous.by_id;new=proposed.by_id
        removed=set(old)-set(new)
        changed={k for k in old if k in new and old[k].as_dict()!=new[k].as_dict()}
        old_dag=compile_tree(previous)
        new_dag=compile_tree(proposed)
        if removed:
            from cgkn.state import StateStoreError
            if not removed<=set(old_dag.by_id) or changed or set(new)-set(old):
                raise GraphEditRejected('ARCHIVE_REQUIRES_SETTLED_LEAVES: retire after other graph edits settle')
            try:
                state=self.store.load_run(self.project_id,self.run_id)
            except StateStoreError as exc:
                raise GraphEditRejected('ARCHIVE_REQUIRES_SETTLED_LEAVES: no executed graph') from exc
            if state.execution_dag!=old_dag.as_dict():
                raise GraphEditRejected('ARCHIVE_REQUIRES_SETTLED_LEAVES: execution graph is out of date')
            self.validate_archive_transition(state,old_dag,new_dag)
        switched=set()
        for key in changed:
            if not old[key].executable:
                continue  # A structural declaration has no settled consumer binding to replace.
            if old[key].config.get('bindings') == new[key].config.get('bindings'):
                continue
            try:
                self._validate_consumer_transition(old[key],new[key],previous,proposed,checks,retries)
            except (ValueError,KeyError,OSError) as exc:
                raise GraphEditRejected('COMPATIBILITY_EVIDENCE_REQUIRED: '+str(exc)) from exc
            switched.add(key)
        affected=set(changed)|removed
        invalidated=set(removed)
        for dag in (old_dag,new_dag):
            affected.update(downstream_closure(dag,changed & set(dag.by_id)))
            invalidated.update(downstream_closure(dag,switched & set(dag.by_id)))
        self.assert_nodes_stable(affected)
        return sorted(invalidated)

    def _validate_consumer_transition(self, old, new, previous_tree, tree, checks, retries):
        from veriarbor.compatibility import PortCompatibility, connect_ports
        from veriarbor.contract import Contract
        from veriarbor.port import Port

        def port(raw):
            return Port(**{**raw,'contract':Contract(**raw['contract'])})

        before=old.as_dict()['config'];after=new.as_dict()['config']
        if before.get('executor_ref')!='local.component@1' or new.id not in retries:
            raise ValueError('only local.component rebind with explicit consumer retry is supported')
        mutable={'bindings','port_bindings','compatibility_node','compatibility_evidence',
                 'leaf_contract','requirement_bindings','requirement_binding_audit'}
        if (old.capability_ref!=new.capability_ref or old.parent_id!=new.parent_id
                or any(before.get(k)!=after.get(k) for k in (before.keys()|after.keys())-mutable)):
            raise ValueError('consumer scope or implementation changed')
        if ({k:v for k,v in before['leaf_contract'].items() if k!='dependencies'} !=
                {k:v for k,v in after['leaf_contract'].items() if k!='dependencies'}
                or after['leaf_contract']['dependencies']!=list(new.depends_on)):
            raise ValueError('consumer execution contract changed')
        check=after['compatibility_node']
        if check not in new.depends_on:
            raise ValueError('compatibility node must be a consumer dependency')
        old_bindings=before['bindings'];new_bindings=after['bindings']
        old_producers={b['node_id'] for b in old_bindings.values()}
        new_producers={b['node_id'] for b in new_bindings.values()}
        evidence_nodes=old_producers|new_producers|{check}
        for node_id in evidence_nodes:
            previous=previous_tree.by_id.get(node_id)
            proposed=tree.by_id.get(node_id)
            if previous is None or proposed is None or previous.as_dict()!=proposed.as_dict() or node_id in retries:
                raise ValueError('settle producer and compatibility observations before rebinding')
        self.assert_nodes_stable(evidence_nodes)
        allowed_dependencies=(set(old.depends_on)-old_producers)|new_producers|{check}
        if set(new.depends_on)!=allowed_dependencies:
            raise ValueError('unrelated consumer dependencies changed')
        if set(old_bindings)!=set(new_bindings) or set(after['port_bindings'])!=set(old_bindings):
            raise ValueError('consumer input bindings changed shape')
        for key,binding in new_bindings.items():
            original=before['port_bindings'][key]
            declared=after['port_bindings'][key]
            if binding==old_bindings[key]:
                if declared!=original:
                    raise ValueError('unchanged Port binding was modified')
                continue
            if binding.get('adapter_id') or declared.get('adapter_rule') or declared['target']!=original['target']:
                raise ValueError('explicit incompatible migration requires a new consumer')
            prior=tree.by_id[old_bindings[key]['node_id']].config.get('portable_boundary_hashes',())
            producer=tree.by_id[binding['node_id']].as_dict()['config']
            current=producer.get('portable_boundary_hashes',())
            if len(prior)!=3 or len(current)!=3 or (prior[0],prior[2])!=(current[0],current[2]):
                raise ValueError('producer input or effect contract changed; use an explicit migration')
            name=producer['output_paths'][binding['port_id']]
            source=producer['leaf_contract']['portable_output_contracts'][name]
            if (declared['source']!=source or declared['source_fingerprint']!=port(source).fingerprint
                    or connect_ports(port(source),port(original['target'])) not in
                    {PortCompatibility.IDENTICAL,PortCompatibility.COMPATIBLE}):
                raise ValueError('producer Port is incompatible with the consumer')
        workspace=before.get('requirement_intent',{}).get('workspace')
        proof=self.validate_component_switch(before,after,tree,checks,workspace)
        if proof!=after.get('compatibility_evidence'):
            raise ValueError('compatibility evidence binding differs')

    def validate_write_order(self, tree):
        """Unordered filesystem writers cannot silently replace each other's output."""
        from cgkn.orchestration.tree_edits import GraphEditRejected
        from cgkn.orchestration.leaf_contract import WRITING
        nodes = tree.by_id
        def ancestors(key, seen=None):
            seen = set() if seen is None else seen
            for dependency in nodes[key].depends_on:
                if dependency not in seen:
                    seen.add(dependency); ancestors(dependency, seen)
            return seen
        writers = [n for n in tree.nodes if n.config.get('leaf_contract',{}).get('task_kind') in WRITING
                   and 'filesystem' in n.config.get('leaf_contract',{}).get('effect_domains',())]
        for index, left in enumerate(writers):
            for right in writers[index+1:]:
                if left.id in ancestors(right.id) or right.id in ancestors(left.id):continue
                from cgkn.execution.file_actions import write_scopes_overlap
                if write_scopes_overlap(left.config['leaf_contract'],right.config['leaf_contract']):
                    raise GraphEditRejected('UNORDERED_WRITE_CONFLICT: '+left.id+' / '+right.id)

    def validate_archive_transition(self,state,previous,proposed):
        from cgkn.orchestration.tree_edits import GraphEditRejected
        old={n['id']:n for n in previous.as_dict()['nodes']}
        removed=set(old)-set(proposed.by_id)
        for key in removed:
            record=state.nodes[key]
            if old[key]['config'].get('optional_strategy') is not True:
                raise GraphEditRejected('goal/removal: only explicitly optional strategies may be archived')
            if self.node_view(key).get('permit_status') == 'ACTIVE':
                raise GraphEditRejected('ARCHIVE_BUSY: active Permit '+key)
            if record.status in {'RUNNING','PENDING'}:
                raise GraphEditRejected('ARCHIVE_BUSY: retain running or pending strategy '+key)
            if record.latest_result_ref:
                result=self.store.load_result(state.project_id,state.run_id,key)
                if result.status.value=='UNKNOWN' or (result.error and result.error.details.get('outcome_unknown')):
                    raise GraphEditRejected('ARCHIVE_UNKNOWN: reconcile original effect '+key)
            if record.status not in {'SUCCEEDED','FAILED','BLOCKED'} or not record.latest_result_ref:
                raise GraphEditRejected('ARCHIVE_BUSY: optional node has no settled attempt '+key)
            cfg=old[key]['config']
            # A settled optional consumer retired with its producer has no
            # live read. Validate every retired node above and guard retained inputs here.
            if any(key in node.depends_on or any(binding.get('node_id')==key
                    for binding in node.config.get('bindings',{}).values())
                    for node in proposed.nodes):
                raise GraphEditRejected('ARCHIVE_CONSUMED: retain producer referenced by a live consumer '+key)
            from cgkn.execution.file_actions import writable_path
            leaf=cfg['leaf_contract']
            for node in proposed.nodes:
                scope=node.config.get('leaf_contract',{})
                reads=set(scope.get('read_scope',()))|set(scope.get('read_subjects',{}))
                workspace=node.config.get('requirement_intent',{}).get('workspace')
                if workspace:
                    root=Path(workspace).resolve()
                    for name in node.config.get('input_paths',()):
                        path=Path(name).resolve()
                        if path.is_relative_to(root):
                            reads.add(path.relative_to(root).as_posix())
                if any(writable_path(leaf,path) for path in reads):
                    raise GraphEditRejected('ARCHIVE_CONSUMED: live input uses output of '+key)
            acceptance_path=self.store.run_dir(self.project_id,self.run_id)/'goal_acceptance.json'
            if acceptance_path.exists():
                acceptance=self.store.load_document(self.project_id,self.run_id,'goal_acceptance.json')
                goals=[g for plan in acceptance.get('plans',[])[-1:] for g in plan.get('goals',[])]
                subjects={ref.removeprefix('subject/') for g in goals for ref in g.get('subject_refs',[])}
                for requirement in acceptance.get('requirements',{}).values():
                    if requirement.get('must',True):
                        subjects.update(requirement.get('scope',[]))
                outputs=set(cfg.get('output_paths',{}).values())
                if (cfg.get('executor_ref')=='goal.acceptance@1'
                        or any(key in goal.get('task_refs',[]) for goal in goals)
                        or any(p in outputs or writable_path(cfg['leaf_contract'],p) for p in subjects)):
                    raise GraphEditRejected('ARCHIVE_REQUIRED: retained goal references strategy '+key)

    def validate_recovery_tree(self, tree, *, retry_nodes=()):
        """Reject unresolved reexecution before committing a proposed graph.

        Inspect the canonical run's outcomes and declared resources. A new
        node name or a config edit cannot authorize replay of an UNKNOWN effect.
        """
        from cgkn.state import StateStoreError
        from cgkn.orchestration.execution_dag import ExecutionDAG, compile_tree
        from cgkn.orchestration.invalidation import downstream_closure
        from cgkn.orchestration.tree_edits import GraphEditRejected
        from cgkn.orchestration.leaf_contract import WRITING
        try:state=self.store.load_run(self.project_id,self.run_id)
        except StateStoreError:return
        if not state.execution_dag:return
        proposed=compile_tree(tree);original=ExecutionDAG.from_dict(state.execution_dag)
        self.validate_archive_transition(state,original,proposed)
        retries={n for root in retry_nodes for n in downstream_closure(proposed,{root})}
        for old in original.nodes:
            record=state.nodes[old.id]
            if not record.latest_result_ref:continue
            result=self.store.load_result(self.project_id,self.run_id,old.id)
            if not (result.error and result.error.details.get('outcome_unknown')):continue
            if old.id not in proposed.by_id:
                raise GraphEditRejected('ARCHIVE_UNKNOWN: reconcile unknown effect before archiving '+old.id)
            if old.id in retries:
                raise GraphEditRejected('UNRESOLVED_OUTCOME: reconcile original attempt before retrying '+old.id)
            operation=old.config.get('operation_id')
            old_resources=old.config.get('resources',{})
            for node in proposed.nodes:
                if node.id in state.nodes:continue
                new_resources=node.config.get('resources',{})
                shared_write=any(old_resources[k]=='write' or new_resources[k]=='write'
                    for k in old_resources.keys() & new_resources.keys())
                old_leaf=old.config['leaf_contract'];new_leaf=node.config['leaf_contract']
                from cgkn.execution.file_actions import writable_path
                overlaps=(any(writable_path(old_leaf,n) for n in new_leaf['target_scope']) or any(writable_path(new_leaf,n) for n in old_leaf['target_scope'])
                    or any(a==b or a.startswith(b+'/') or b.startswith(a+'/') for a in old_leaf.get('component_roots',()) for b in new_leaf.get('component_roots',())))
                shared_write=shared_write or (overlaps
                    and (old_leaf['task_kind'] in WRITING or new_leaf['task_kind'] in WRITING))
                if (shared_write or (operation and node.config.get('operation_id')==operation)
                        or (not operation and node.capability_ref==old.capability_ref)):
                    raise GraphEditRejected('UNRESOLVED_OPERATION: reconcile unknown effect before replacement node '+node.id)

    def commit_tree(self, admission_id):
        from cgkn.orchestration.capability_tree import CapabilityTree
        with self._lock():
            admitted = self._find('PROPOSAL_ADMITTED', 'admission_id', admission_id)
            if not admitted:
                raise ValueError('ADMISSION_REQUIRED')
            growth=admitted.get('growth_constraints')
            if growth and file_hash(growth['source'])!=growth['sha256']:
                raise ValueError('GROWTH_RULE_VERSION_CHANGED')
            current = self.committed_tree()
            if current and (current['tree_version'] != admitted['base_version'] or current['tree'] != admitted['base_tree']):
                raise ValueError('STALE_BASE_TREE_VERSION')
            tree = admitted['tree']
            from cgkn.orchestration.capability_tree import CapabilityTree
            invalidated=[]
            if current:
                invalidated=self.validate_preview_transition(CapabilityTree.from_dict(current['tree']),
                    CapabilityTree.from_dict(tree), checks=admitted.get('compatibility_checks',()),
                    retries={op['node_id'] for op in admitted['original_proposal']['proposed_operations']
                             if op['operation']=='retry_node'})
            self._append('TREE_COMMITTED', admission_id=admission_id,
                         tree_version=admitted['base_version']+1, tree=tree,
                         invalidated_receipt_nodes=invalidated)
            self.store.save_definition(self.project_id, self.run_id, 'capability_tree.json', tree)
            for node in tree['nodes']:
                if node['id'] in admitted['authorized_nodes']:
                    self._append('NODE_ADMITTED',node['id'],admission_id=admission_id,
                                 tree_version=admitted['base_version']+1,
                                 capability_id=node['config'].get('capability_contract_id',node['capability_ref']))
            return CapabilityTree.from_dict(tree)

    def validate_tree(self, tree):
        current = self.committed_tree()
        if not current or current['tree'] != tree.as_dict():
            raise ValueError('UNMANAGED_TREE_MUTATION')
        path = self.store.run_dir(self.project_id,self.run_id)/'capability_tree.json'
        # Canonical store layout is checked through committed data as well as by callers.
        if path.exists() and self.store.load_document(self.project_id,self.run_id,'capability_tree.json') != current['tree']:
            raise ValueError('UNMANAGED_TREE_MUTATION')
        return current

    def issue_permit(self, *, node_id, contract, input_bindings=None, input_hashes=None,
                     allowed_effects=None, budget_scope=None, executor_identity=None,
                     parent_permit_id=None, expires_at=None, output_paths=(), input_manifest=None,
                     resource_decision_id=None, previous_permit_id=None):
        with self._lock():
            current = self.committed_tree()
            if not current:
                raise ValueError('TREE_COMMIT_REQUIRED')
            from cgkn.orchestration.capability_tree import CapabilityTree
            self.validate_tree(CapabilityTree.from_dict(current['tree']))
            admitted = self._find('PROPOSAL_ADMITTED','admission_id',current['admission_id'])
            node = next((n for n in current['tree']['nodes'] if n['id']==node_id), None)
            if not node or not admitted or node_id not in admitted['authorized_nodes']:
                raise ValueError('NODE_NOT_ADMITTED')
            raw = admitted['contracts'].get(contract.capability_id)
            if not raw or CapabilityContract(**raw).fingerprint != contract.fingerprint:
                raise ValueError('CONTRACT_BINDING_REJECT')
            cfg = node['config']
            bound = cfg.get('capability_contract_id', node['capability_ref'])
            if bound != contract.capability_id:
                raise ValueError('CAPABILITY_BINDING_REJECT')
            effects = tuple(cfg.get('leaf_contract',{}).get('effect_domains', ()))
            allowed_effects = effects if allowed_effects is None else tuple(allowed_effects)
            if not set(allowed_effects) <= set(effects):
                raise ValueError('UNAUTHORIZED_EFFECT')
            budget_scope = admitted['budget_scope'] if budget_scope is None else budget_scope
            self._budget(budget_scope, admitted['budget_scope'])
            executor = cfg.get('executor_ref')
            if executor_identity is not None and executor_identity != executor:
                raise ValueError('EXECUTOR_BINDING_REJECT')
            if parent_permit_id:
                parent = self.validate_permit(parent_permit_id)
                if not set(allowed_effects)<=set(parent.allowed_effects):raise ValueError('UNAUTHORIZED_EFFECT')
                self._budget(budget_scope,parent.budget_scope)
            previous = [e['data']['permit'] for e in self.events() if e['event_type']=='NODE_PERMIT_ISSUED' and e['node_id']==node_id]
            if previous and self._permit(previous[-1]['permit_id']).status=='ACTIVE':
                raise ValueError('ACTIVE_ATTEMPT_EXISTS')
            bindings = dict(input_bindings or {})
            bindings['_local_preconditions']=self._local_preconditions(node_id,current)

            growth=admitted.get('growth_constraints',{})
            if growth:
                bindings['growth_constraints']={'source':growth['source'],'sha256':growth['sha256']}
            resolved=self._resolved_requirements(current['tree'])
            if node_id in resolved and resolved[node_id]['bindings']!=dict(cfg.get('requirement_bindings',{})):
                raise ValueError('REQUIREMENT_DEPENDENCY_BINDING_MISSING: '+node_id)
            if cfg.get('requirement_bindings'):
                bindings['requirement_bindings']=dict(cfg['requirement_bindings'])
                self._validate_requirement_bindings(bindings['requirement_bindings'])
            if cfg.get('skill_binding'):
                from veriarbor.skills import SkillRegistry
                binding=cfg['skill_binding']
                registry=SkillRegistry(self.store.run_dir(self.project_id,self.run_id)/'skills')
                manifest=registry.lookup(binding['skill_id'],binding['version'])
                if manifest.strategy_hash!=binding['strategy_hash']:
                    raise ValueError('SKILL_STRATEGY_IDENTITY_REJECT')
                if manifest.scope=='PROJECT' and manifest.project_id!=self.project_id:
                    raise ValueError('SKILL_PROJECT_BINDING_REJECT')
                if binding.get('qualification_trial'):
                    if manifest.status not in {'CANDIDATE','NEEDS_REVALIDATION'}:
                        raise ValueError('SKILL_TRIAL_STATE_REJECT')
                elif manifest.status!='VERIFIED':
                    raise ValueError('UNQUALIFIED_SKILL_REUSE')
                steps=[step for step in manifest.strategy_steps if step['operation']=='add_node' and step['node_id']==node_id]
                if len(steps)!=1:raise ValueError('SKILL_STEP_BINDING_REJECT')
                proposed=steps[0]['payload']
                if (proposed['capability_ref']!=node['capability_ref'] or
                    list(proposed.get('depends_on',()))!=list(node.get('depends_on',())) or
                    any(cfg.get(k)!=v for k,v in proposed.get('config',{}).items())):
                    raise ValueError('SKILL_STEP_BINDING_REJECT')
                bindings['strategy_hash']=manifest.strategy_hash

            bindings['_output_paths'] = [str(Path(path).resolve()) for path in output_paths]
            bindings['_output_baseline'] = {path:file_hash(path) if Path(path).exists() else None
                                            for path in bindings['_output_paths']}
            hashes = dict(input_hashes or {})
            if input_manifest is not None:
                entries=[InputBinding(**r) if isinstance(r,dict) else r for r in input_manifest]
                manifest_hashes={r.path:r.sha256 for r in entries}
                if hashes and hashes!=manifest_hashes:raise ValueError('INPUT_BINDING_REJECT')
                hashes=manifest_hashes
                bindings['producer_receipts']={r.path:r.producer_receipt_id for r in entries if r.producer_receipt_id}
            else:
                # Compatibility normalization of an explicit hash manifest. No
                # undeclared filesystem inputs are discovered or silently adopted.
                entries=[InputBinding(path,path,h,node_id,
                    context=dict(bindings.get('contexts',{}).get(path,{})),
                    producer_receipt_id=bindings.get('producer_receipts',{}).get(path),
                    execution_mode='GOVERNED' if bindings.get('producer_receipts',{}).get(path) else 'IMPORTED_UNMANAGED')
                    for path,h in hashes.items()]
            if len({r.artifact_ref for r in entries})!=len(entries):raise ValueError('INPUT_BINDING_REJECT: duplicate artifact')
            producer_receipts = {}
            for entry in entries:
                if entry.consumer!=node_id:raise ValueError('INPUT_BINDING_REJECT: consumer')
                if any(entry.context.get(k)!=v for k,v in entry.requirements.get('context',{}).items()):
                    raise ValueError('INPUT_BINDING_REJECT: context')
                if entry.producer_receipt_id:
                    self._validate_producer_input(producer_receipts, entry.producer_receipt_id,
                        entry.path, entry.sha256, entry.requirements.get('producer',{}))
            bindings['manifest']=[r.as_dict() for r in entries]
            imported=[]
            for path,h in hashes.items():
                if file_hash(path)!=h:raise ValueError('INPUT_BINDING_REJECT')
                rid=bindings.get('producer_receipts',{}).get(path)
                if rid:
                    self._validate_producer_input(producer_receipts, rid, path, h)
                elif contract.evidence_requirements.get('allow_imported_unmanaged') is True:
                    imported.append(path)
                else:raise ValueError('COMMIT_RECEIPT_REQUIRED: input '+path)
            bindings['imported_unmanaged_inputs']=imported
            checker_ids={check.checker_id:self.registry.identity(check.checker_id).as_dict()
                         for check in contract.critical_checks if check.checker_id in self.registry.identities()}
            resource_decision_id=resource_decision_id or 'resource-'+uuid.uuid4().hex
            if self._find('NODE_RESOURCE_DECISION','resource_decision_id',resource_decision_id):
                raise ValueError('PERMIT_MISMATCH: resource identity reused')
            if previous_permit_id:
                prior=self._permit(previous_permit_id)
                if prior.status not in {'REVOKED','EXPIRED'} or prior.node_id!=node_id:
                    raise ValueError('PERMIT_MISMATCH: repair predecessor must be failed attempt of same node')
                if prior.admission_id==current['admission_id']:
                    raise ValueError('ADMISSION_REQUIRED: repair requires a new admitted proposal')
            permit = NodeExecutionPermit('permit-'+uuid.uuid4().hex,self.run_id,self.project_id,node_id,
                contract.capability_id,current['admission_id'],current['tree_version'],contract.fingerprint,
                bindings,hashes,allowed_effects,dict(budget_scope),executor,len(previous)+1,
                parent_permit_id=parent_permit_id,expires_at=expires_at,
                resource_decision_id=resource_decision_id,previous_permit_id=previous_permit_id,
                checker_identities=checker_ids)
            self._append('NODE_PERMIT_ISSUED', node_id, permit=permit.as_dict(), permit_id=permit.permit_id,
                         contract=asdict(contract), goal=contract.semantic_goal)
            self._resource_update(permit,'OPEN',{})
            return permit

    @staticmethod
    def _budget(usage, limits):
        for k,v in usage.items():
            if (isinstance(v,bool) or not isinstance(v,(int,float)) or not math.isfinite(v)
                    or v<0 or k not in limits or v>limits[k]):
                raise ValueError('BUDGET_SCOPE_REJECT: '+json.dumps({'resource':k,'requested_cumulative':v,'allowed':limits.get(k),'action':'stop before effect; revise the authorized resource allocation or reduce requested work'},sort_keys=True))

    def _permit(self, permit_id, *, events=None):
        events = self._event_snapshot() if events is None else events
        event = next((e['data'] for e in reversed(events) if e['event_type']=='NODE_PERMIT_ISSUED'
                      and e['data'].get('permit_id')==permit_id), None)
        if event is None:raise ValueError('PERMIT_NOT_ISSUED')
        p = NodeExecutionPermit(**deepcopy(event['permit']))
        for e in events:
            if e['data'].get('permit_id')!=permit_id:continue
            if e['event_type']=='NODE_COMMITTED':p=replace(p,status='CONSUMED')
            if e['event_type']=='NODE_PERMIT_REVOKED':p=replace(p,status='REVOKED')
        if p.status=='ACTIVE' and p.expires_at and utc_now()>=p.expires_at:p=replace(p,status='EXPIRED')
        return p

    def validate_permit(self, permit_id, **expected):
        if not isinstance(permit_id,str):raise ValueError('PERMIT_ID_REQUIRED')
        p = self._permit(permit_id)
        if p.status!='ACTIVE':raise ValueError('PERMIT_'+p.status)
        current = self.committed_tree()
        if not current:raise ValueError('TREE_VERSION_REJECT')
        local=p.input_bindings.get('_local_preconditions')
        if local is None:
            raise ValueError('LOCAL_PRECONDITION_REJECT: historical permit needs reissue')
        elif local!=self._local_preconditions(p.node_id,current):
            raise ValueError('LOCAL_PRECONDITION_REJECT: node, dependency, contract or owner changed')
        from cgkn.orchestration.capability_tree import CapabilityTree
        self.validate_tree(CapabilityTree.from_dict(current['tree']))
        resolved=self._resolved_requirements(current['tree'])
        if p.node_id in resolved and resolved[p.node_id]['bindings']!=dict(p.input_bindings.get('requirement_bindings',{})):
            raise ValueError('REQUIREMENT_VERSION_REJECT: final configuration binding incomplete or stale')
        self._validate_requirement_bindings(p.input_bindings.get('requirement_bindings',{}))
        growth=p.input_bindings.get('growth_constraints')
        if growth and file_hash(growth['source'])!=growth['sha256']:
            raise ValueError('GROWTH_RULE_VERSION_CHANGED')
        for k,v in expected.items():
            if getattr(p,k)!=v:raise ValueError('PERMIT_BINDING_REJECT:'+k)
        producer_receipts = {}
        for path,h in p.input_hashes.items():
            if file_hash(path)!=h:raise ValueError('INPUT_BINDING_REJECT')
            rid=p.input_bindings.get('producer_receipts',{}).get(path)
            if rid:self._validate_producer_input(producer_receipts, rid, path, h)
        return p

    def _validate_producer_input(self, receipts, receipt_id, path, sha256, requirements=None):
        # A receipt validates all its output files. Do that once within this
        # authority operation while retaining every per-file binding.
        if receipt_id not in receipts:
            receipts[receipt_id] = self.validate_receipt(receipt_id)
        receipt = receipts[receipt_id]
        for key, value in (requirements or {}).items():
            if getattr(receipt, key) != value:
                raise ValueError('RECEIPT_BINDING_REJECT:'+key)
        if receipt.output_hashes.get(path) != sha256:
            raise ValueError('OUTPUT_BINDING_REJECT')

    def _local_preconditions(self,node_id,current):
        from cgkn.artifacts.evidence_identity import identity
        nodes={n['id']:n for n in current['tree']['nodes']}
        if node_id not in nodes:raise ValueError('NODE_IDENTITY_REJECT')
        scope=set();pending=[node_id]
        while pending:
            key=pending.pop()
            if key in scope:continue
            if key not in nodes:raise ValueError('DEPENDENCY_NODE_MISSING')
            scope.add(key);pending.extend(nodes[key].get('depends_on',()))
            parent=nodes[key].get('parent_id')
            if parent:pending.append(parent)
        incarnation={};present=set();events=self.events()
        for event in events:
            if event['event_type']!='TREE_COMMITTED':continue
            available={n['id'] for n in event['data']['tree']['nodes']}
            for key in available-present:incarnation[key]=event['data']['admission_id']
            present=available
        authority_bindings={}
        admissions={e['data']['admission_id']:e['data'] for e in events if e['event_type']=='PROPOSAL_ADMITTED'}
        for key in sorted(scope):
            admitted=next((e['data'] for e in reversed(events) if e['event_type']=='NODE_ADMITTED' and e['node_id']==key),None)
            if admitted:
                proposal=admissions[admitted['admission_id']]
                cid=admitted['capability_id']
                authority_bindings[key]=identity({'contract':proposal['contracts'].get(cid),
                    'growth':proposal.get('growth_constraints'),'budget':proposal.get('budget_scope')})
        owners=[e.event_id for e in self.store.load_events(self.project_id,self.run_id)
                if e.event_type=='SESSION_OWNER_STARTED'] if (self.root.parent/'events.jsonl').exists() else []
        # Configuration includes exact leaf contract, effects, inputs and derived
        # bindings. Incarnation prevents deletion followed by identical ID reuse.
        return {'nodes':{key:{'identity':identity(nodes[key]),'incarnation':incarnation.get(key)} for key in sorted(scope)},
                'authority_bindings':authority_bindings,'owner':owners[-1] if owners else None}

    def _resolved_requirements(self, tree):
        from cgkn.orchestration.leaf_contract import resolve_requirement_bindings
        current=self.store.load_document(self.project_id,self.run_id,'goal_acceptance.json') or {}
        requirements=current.get('requirements',{})
        if not requirements:return {}
        previous=self.committed_tree()
        admitted=previous['tree']['nodes'] if previous else ()
        directory=self.store.run_dir(self.project_id,self.run_id)
        if not (directory/'goal-config.json').is_file():
            return resolve_requirement_bindings(requirements,tree['nodes'],admitted_nodes=admitted)

        from cgkn.state.goal_config import current_goal_config
        config=current_goal_config(self.store,directory)['config']
        area=config.get('inputs_and_workspace',{})
        authenticated_inputs={'inputs/'+row['name']:row['sha256'] for row in area.get('inputs',[])}
        package_ids={node['config']['package_identity'] for node in tree['nodes']
                     if node['config'].get('executor_ref')=='local.component@1' and node['config'].get('package_identity')}
        if package_ids:
            from cgkn.adapters.veriarbor.component_package import ComponentPackages
            packages=ComponentPackages(self.store,self.project_id,self.run_id)
            for package_id in sorted(package_ids):
                for member,(_,_,contents) in packages.resolve(package_id,config.get('reuse_context',{})).items():
                    authenticated_inputs.update({
                        'inputs/components/'+member+'/'+name:hashlib.sha256(raw).hexdigest()
                        for name,raw in contents.items()})
        return resolve_requirement_bindings(requirements,tree['nodes'],area.get('workspace'),
                                            authenticated_inputs=authenticated_inputs,admitted_nodes=admitted)

    def _validate_requirement_bindings(self, bindings):
        if not bindings:return
        from cgkn.state.acceptance import identity
        current=self.store.load_document(self.project_id,self.run_id,'goal_acceptance.json') or {}
        requirements=current.get('requirements',{})
        from cgkn.state.acceptance import requirement_closure
        if set(requirement_closure(requirements,bindings))-set(bindings):
            raise ValueError('REQUIREMENT_DEPENDENCY_BINDING_MISSING')
        if any(ref not in requirements or identity(requirements[ref])!=digest for ref,digest in bindings.items()):
            raise ValueError('REQUIREMENT_VERSION_REJECT: relevant user clause changed')

    def permit(self, permit_id):
        """Public immutable lifecycle view, including consumed/revoked permits."""
        return self._permit(permit_id)

    def audit_receipt(self, receipt_id):
        row=self._find('NODE_COMMITTED','receipt_id',receipt_id)
        if not row:raise ValueError('COMMIT_RECEIPT_REQUIRED')
        r=NodeCommitReceipt(**row['receipt'])
        return dict(schema_status=r.schema_status,receipt=r.as_dict(),
            checker_audit=self.registry.audit_identities(r.checker_identities),integrity='VALID')

    def begin_node_execution(self, permit_id):
        with self._lock():
            p=self.validate_permit(permit_id)
            if self._find('NODE_EXECUTION_STARTED','permit_id',permit_id):raise ValueError('PERMIT_ALREADY_STARTED')
            self._append('NODE_EXECUTION_STARTED',p.node_id,permit_id=permit_id)
        return p

    def staging_dir(self, permit_id):
        p=self.validate_permit(permit_id)
        path=self.root/'staging'/p.permit_id
        path.mkdir(parents=True,exist_ok=True)
        return path

    def use_effect(self, permit_id, operation, *, domain=None, resource_usage=None):
        """Call BEFORE transport/write/export. READ and COMPUTE need no operation call."""
        with self._lock():
            p=self.validate_permit(permit_id)
            if not self._find('NODE_EXECUTION_STARTED','permit_id',permit_id):raise ValueError('EXECUTION_NOT_STARTED')
            required=EFFECT_OPERATIONS.get(operation)
            if required is None or required=='receipt_authority' or (domain is not None and domain!=required) or required not in p.allowed_effects:
                self._append('NODE_BLOCKED',p.node_id,permit_id=permit_id,violation='UNAUTHORIZED_EFFECT')
                self._append('NODE_PERMIT_REVOKED',p.node_id,permit_id=permit_id,reason='UNAUTHORIZED_EFFECT')
                self._resource_update(p,'BLOCKED',{'failure_category':'UNAUTHORIZED_EFFECT'})
                raise ValueError('UNAUTHORIZED_EFFECT')
            used={}
            for e in self.events():
                if e['event_type']=='NODE_EFFECT_USED' and e['data'].get('permit_id')==permit_id:
                    for k,v in e['data']['resource_usage'].items():used[k]=used.get(k,0)+v
            for k,v in (resource_usage or {}).items():used[k]=used.get(k,0)+v
            try:self._budget(used,p.budget_scope)
            except ValueError:
                self._append('NODE_BLOCKED',p.node_id,permit_id=permit_id,violation='BUDGET_EXCEEDED',requested_usage=used)
                self._append('NODE_PERMIT_REVOKED',p.node_id,permit_id=permit_id,reason='BUDGET_EXCEEDED')
                self._resource_update(p,'BLOCKED',{'failure_category':'BUDGET_EXCEEDED'})
                raise
            self._append('NODE_EFFECT_USED',p.node_id,permit_id=permit_id,operation=operation,
                         domain=required,resource_usage=dict(resource_usage or {}))

    def perform_effect(self, permit_id, operation, callback, *, resource_usage=None):
        import time
        self.use_effect(permit_id,operation,resource_usage=resource_usage)
        started=time.monotonic()
        try:
            value=callback();outcome='SUCCEEDED';return value
        except Exception:
            outcome='FAILED';raise
        finally:
            self.finish_effect(permit_id,operation,duration_seconds=time.monotonic()-started,
                               cost=(resource_usage or {}).get('cost'),outcome=outcome)

    def finish_effect(self,permit_id,operation,*,duration_seconds,cost,outcome):
        with self._lock():
            p=self._permit(permit_id)
            self._append('NODE_EFFECT_FINISHED',p.node_id,permit_id=permit_id,operation=str(operation),
                         duration_seconds=duration_seconds,cost=cost,outcome=outcome)

    def run_subprocess(self, permit_id, argv, *, timeout=30, cwd=None):
        """Bounded local transport. Child receives data, Host alone can commit.

        Child writes NodeExecutionResult JSON to NODE_EXECUTION_RESULT. All child
        outputs must be in the permit staging directory or predeclared paths.
        """
        import subprocess
        p=self.begin_node_execution(permit_id)
        directory=self.staging_dir(permit_id)
        permit_path=directory/'permit.json';result_path=directory/'result.json'
        self.store.immutable_json(permit_path,p.as_dict())
        from cgkn.execution.node_effects import child_environment
        env={**child_environment(),'NODE_EXECUTION_PERMIT':str(permit_path),
             'NODE_EXECUTION_RESULT':str(result_path)}
        try:
            self.perform_effect(permit_id,'EXTERNAL_SUBPROCESS',
                lambda:subprocess.run(list(argv),cwd=cwd,env=env,timeout=timeout,check=True,capture_output=True))
            result=NodeExecutionResult(**json.loads(result_path.read_text(encoding='utf-8')))
            if result.permit_id!=permit_id:raise ValueError('PERMIT_BINDING_REJECT')
            self.submit_node_result(result)
            return result
        except Exception:
            if self._permit(permit_id).status=='ACTIVE':self.revoke_permit(permit_id,'SUBPROCESS_FAILED')
            raise

    def validate_skill_lineage(self, validation):
        """Host callback for existing Skill promotion; claimed gates aren't enough."""
        if (validation.project_id,validation.run_id)!=(self.project_id,self.run_id):return False
        receipt=self.validate_receipt(validation.commit_receipt_id)
        if (validation.contract_hash!=receipt.contract_hash or
                validation.checker_identities!=receipt.checker_identities):return False
        permit=self._permit(receipt.permit_id)
        if permit.input_bindings.get('strategy_hash')!=validation.strategy_hash:return False
        from cgkn.state.capability_ledger import load
        row=load(self.store,self.project_id,self.run_id)['nodes'].get(receipt.node_id,{})
        accepted=self._find('NODE_ACCEPTANCE_RECORDED','receipt_id',receipt.receipt_id)
        return (row.get('commit_receipt_id')==receipt.receipt_id and row.get('execution_mode')=='GOVERNED'
                and row.get('gates')==validation.gates.as_dict() and accepted is not None
                and accepted['gate_status']==validation.gates.as_dict())

    def _resource_update(self, permit, outcome, details):
        from cgkn.state.capability_ledger import load
        path=self.store.run_dir(self.project_id,self.run_id)/'capability_governance.json'
        with self.store.exclusive_file(path.with_suffix('.lock'),wait_seconds=5):
            state=load(self.store,self.project_id,self.run_id)
            row=next((r for r in state['resource_decisions'] if r['id']==permit.resource_decision_id),None)
            if row is None:
                row=dict(id=permit.resource_decision_id,capability_id=permit.capability_id,
                    node_id=permit.node_id,permit_id=permit.permit_id,budget_scope=dict(permit.budget_scope),
                    expected_executor=permit.executor_identity,status='PLANNED',schema_version='2')
                state['resource_decisions'].append(row)
            if row['permit_id']!=permit.permit_id:raise ValueError('PERMIT_MISMATCH: resource decision reused')
            duration=sum(e['data'].get('duration_seconds',0) for e in self.events()
                         if e['event_type']=='NODE_EFFECT_FINISHED' and e['data'].get('permit_id')==permit.permit_id)
            costs=[e['data'].get('cost') for e in self.events()
                   if e['event_type']=='NODE_EFFECT_FINISHED' and e['data'].get('permit_id')==permit.permit_id
                   and e['data']['operation'] in {'PROVIDER_CALL','EXTERNAL_SUBPROCESS','EXTERNAL_SUBPROCESS_EFFECT'}]
            cost=None if any(c is None for c in costs) else sum(costs)
            usage=dict(details.get('usage',row.get('actual_usage',{})))
            measured={}
            for event in self.events():
                if event['event_type']=='NODE_EFFECT_USED' and event['data'].get('permit_id')==permit.permit_id:
                    for key,value in event['data']['resource_usage'].items():measured[key]=measured.get(key,0)+value
            for key,value in measured.items():usage[key]=max(usage.get(key,0),value)
            row.update(closure_state='OPEN' if outcome=='OPEN' else 'CLOSED',actual_outcome=outcome,
                actual_usage=usage,actual_duration=duration,actual_cost=cost,
                acceptance_status=details.get('gates',{}).get('semantic_status','NOT_TESTED'),
                utility_status=details.get('gates',{}).get('utility_status','NOT_TESTED'),
                failure_category=details.get('failure_category'),repair_link=permit.previous_permit_id)
            if outcome=='BLOCKED':row['status']='FAILED'
            elif outcome=='COMMITTED':
                row['status']='ACCEPTED' if row['acceptance_status']==row['utility_status']=='PASS' else 'EXECUTED_PENDING_ACCEPTANCE'
            if permit.previous_permit_id:
                trace=next((r for r in state['failure_repair_traces'] if r['id']=='repair-'+permit.permit_id),None)
                if trace is None:
                    trace=dict(id='repair-'+permit.permit_id,capability_id=permit.capability_id,
                        failed_permit=permit.previous_permit_id,failed_receipt_state='NO_COMMIT_RECEIPT',
                        repair_proposal=self._find('PROPOSAL_ADMITTED','admission_id',permit.admission_id)['proposal_id'],
                        new_permit=permit.permit_id,status='OPEN')
                    state['failure_repair_traces'].append(trace)
                previous=next((r for r in state['resource_decisions'] if r.get('permit_id')==permit.previous_permit_id),{})
                delta=details.get('acceptance_delta') or {'semantic_before':previous.get('acceptance_status','NOT_RECORDED'),
                    'semantic_after':row['acceptance_status'],'utility_before':previous.get('utility_status','NOT_RECORDED'),
                    'utility_after':row['utility_status']}
                trace.update(artifact_after=details.get('artifact_after',trace.get('artifact_after')),acceptance_delta=delta,
                             closure_state=row['closure_state'],actual_outcome=outcome,status=row['closure_state'])
            self.store.save_document(self.project_id,self.run_id,'capability_governance.json',state)
        self._append('NODE_RESOURCE_DECISION',permit.node_id,permit_id=permit.permit_id,resource_decision=dict(row),
                     resource_decision_id=permit.resource_decision_id,repair_lineage=dict(trace) if permit.previous_permit_id else {})

    def assert_resources_closed(self, permit_id):
        events = self._event_snapshot()
        return self._assert_resources_closed(self._permit(permit_id,events=events),events)

    def _assert_resources_closed(self, p, events):
        if p.resource_decision_id is None:return  # Explicit old receipt schema, not fabricated history.
        from cgkn.state.capability_ledger import load
        row=next((r for r in load(self.store,self.project_id,self.run_id)['resource_decisions']
                  if r['id']==p.resource_decision_id),None)
        event=next((e['data'] for e in reversed(events) if e['event_type']=='NODE_RESOURCE_DECISION'
                    and e['data'].get('permit_id')==p.permit_id), None)
        if not row or row.get('closure_state')!='CLOSED' or not event or event['resource_decision'].get('closure_state')!='CLOSED':
            raise GovernanceError('RESOURCE_DECISION_UNCLOSED')
        return row

    def evaluate_outcome(self, receipt_id, checker_id, *, evaluation_scope, context=None):
        """Execute an independent registered evaluator; never qualify Worker booleans."""
        receipt=self.validate_receipt(receipt_id)
        identity=self.registry.identity(checker_id).as_dict()
        if checker_id==self._permit(receipt.permit_id).executor_identity:
            raise ValueError('CHECKER_IDENTITY_MISMATCH: executor cannot qualify its outcome')
        scope=EvaluationScope(**{**evaluation_scope,'evaluator_identity':identity})
        if file_hash(scope.sample_ref)!=scope.sample_hash:raise ValueError('EVALUATION_SCOPE_VIOLATION: sample hash')
        if scope.population_hash and file_hash(scope.population_ref)!=scope.population_hash:
            raise ValueError('EVALUATION_SCOPE_VIOLATION: population hash')
        result=self.registry.invoke(checker_id,(),dict(receipt=receipt.as_dict(),evaluation_scope=scope.as_dict(),
                                                     context=context or {}),role='OUTCOME')
        if not isinstance(result,dict) or not isinstance(result.get('observations'),dict):
            raise ValueError('invalid outcome evaluator result')
        with self._lock():
            oid='outcome-'+uuid.uuid4().hex
            self._append('NODE_OUTCOME_EVALUATED',receipt.node_id,permit_id=receipt.permit_id,
                receipt_id=receipt_id,outcome_id=oid,checker_identity=identity,
                evaluation_scope=scope.as_dict(),observations=result['observations'])
        return oid

    def acceptance_observations(self, receipt_id, outcome_ids):
        from veriarbor.capability import Observation
        from veriarbor.model import Evidence
        receipt=self.validate_receipt(receipt_id);observations={};versions={};checkers={};scopes={}
        def observation(key,value,identity,evidence_refs,context=None):
            version=stable_hash(identity);checkers[identity['checker_id']]=version
            versions[receipt.receipt_id]=stable_hash(receipt.as_dict())
            return Observation(value,Evidence('VERIFIED',dict(versions),{identity['checker_id']:version},tuple(evidence_refs),qualified=True,
                scope={'PROJECT':self.project_id,'CAPABILITY':receipt.capability_id},
                context={'contract_hash':receipt.contract_hash,**(context or {})}))
        host={'checker_id':'host.node.commit','implementation_hash':'receipt-validation-v2','policy_hash':'commit'}
        for key in ('implemented','executed'):observations[key]=observation(key,True,host,(receipt_id,))
        for oid in outcome_ids:
            event=self._find('NODE_OUTCOME_EVALUATED','outcome_id',oid)
            if not event or event['receipt_id']!=receipt_id:raise ValueError('RECEIPT_INVALID: outcome')
            scope=EvaluationScope(**event['evaluation_scope'])
            if file_hash(scope.sample_ref)!=scope.sample_hash:raise ValueError('EVALUATION_SCOPE_VIOLATION: changed sample')
            if scope.population_hash and file_hash(scope.population_ref)!=scope.population_hash:
                raise ValueError('EVALUATION_SCOPE_VIOLATION: changed population')
            for key,row in event['observations'].items():
                if not isinstance(row,dict) or 'actual' not in row or 'conclusion_scope' not in row:
                    raise ValueError('EVALUATION_SCOPE_VIOLATION: observation scope missing')
                observations[key]=observation(key,row['actual'],event['checker_identity'],(scope.sample_ref,oid),
                    {'evaluation_id':scope.evaluation_id,'sample_hash':scope.sample_hash,
                     'population_hash':scope.population_hash,'generalization_target':scope.generalization_target})
                scopes[key]=(scope,row['conclusion_scope'])
        return observations,versions,checkers,scopes

    def record_acceptance_event(self, receipt_id, gates, *, acceptance_delta=None):
        receipt=self.validate_receipt(receipt_id)
        with self._lock():
            self._append('NODE_ACCEPTANCE_RECORDED',receipt.node_id,permit_id=receipt.permit_id,
                         receipt_id=receipt_id,operation='ACCEPTANCE_WRITE',gate_status=gates.as_dict())
            self._resource_update(self._permit(receipt.permit_id),'COMMITTED',
                dict(gates=gates.as_dict(),artifact_after=dict(receipt.output_hashes),acceptance_delta=acceptance_delta))

    def record_skill_lineage(self, receipt_id, manifest):
        receipt=self.validate_receipt(receipt_id)
        if receipt_id not in manifest.source_receipts or manifest.source_capability!=receipt.capability_id:
            raise ValueError('RECEIPT_INVALID: skill source')
        with self._lock():
            self._append('NODE_SKILL_LINEAGE',receipt.node_id,permit_id=receipt.permit_id,
                receipt_id=receipt_id,operation='SKILL_PROMOTION',skill_state=manifest.as_dict())

    def submit_node_result(self, result):
        if not isinstance(result,NodeExecutionResult):raise ValueError('NODE_RESULT_REQUIRED')
        with self._lock():
            p=self._permit(result.permit_id)
            if p.status!='ACTIVE':raise ValueError('PERMIT_'+p.status)
            if not self._find('NODE_EXECUTION_STARTED','permit_id',p.permit_id):raise ValueError('EXECUTION_NOT_STARTED')
            if self._find('NODE_RESULT_SUBMITTED','permit_id',p.permit_id):raise ValueError('RESULT_ALREADY_SUBMITTED')
            self._append('NODE_RESULT_SUBMITTED',p.node_id,permit_id=p.permit_id,result=result.as_dict())
            for raw in result.decision_records:
                d=DecisionRecord(**raw) if isinstance(raw,dict) else raw
                self._append('NODE_DECISION_RECORDED',p.node_id,permit_id=p.permit_id,decision=d.as_dict())

    def commit_node_execution(self, permit_id):
        with self._lock():
            p=self._permit(permit_id)
            if p.status!='ACTIVE':raise ValueError('PERMIT_'+p.status)
            event=self._find('NODE_RESULT_SUBMITTED','permit_id',permit_id)
            if not event:raise ValueError('RESULT_REQUIRED')
            result=NodeExecutionResult(**event['result'])
            spec=self._find('NODE_PERMIT_ISSUED','permit_id',permit_id)
            contract=CapabilityContract(**spec['contract'])
            checks=[]; violations=[]
            relations=[];derivations=[];independence={}
            effects=set(result.effects_used)
            used=dict(result.resource_usage)
            reservations={}
            for e in self.events():
                if e['event_type']=='NODE_EFFECT_USED' and e['data'].get('permit_id')==permit_id:
                    effects.add(e['data']['domain'])
                    for k,v in e['data']['resource_usage'].items():reservations[k]=reservations.get(k,0)+v
            try:
                self.validate_permit(permit_id)
                observed=list(result.consumed_inputs) if result.consumed_inputs else list(p.input_bindings.get('manifest',()))
                if observed!=list(p.input_bindings.get('manifest',())):
                    raise ValueError('INPUT_BINDING_REJECT: consumed input manifest differs')
                if result.input_hashes!=p.input_hashes:raise ValueError('INPUT_BINDING_REJECT')
                if not effects<=set(p.allowed_effects):raise ValueError('UNAUTHORIZED_EFFECT')
                self._budget(result.resource_usage,p.budget_scope)
                used={k:max(used.get(k,0),v) for k,v in reservations.items()} | {k:v for k,v in used.items() if k not in reservations}
                self._budget(used,p.budget_scope)
                for path,h in result.output_hashes.items():
                    resolved=Path(path).resolve()
                    staging=(self.root/'staging'/permit_id).resolve()
                    declared=p.input_bindings.get('_output_paths',())
                    if not resolved.is_relative_to(staging) and str(resolved) not in declared:
                        raise ValueError('OUTPUT_SCOPE_REJECT')
                    if p.input_bindings.get('_output_baseline',{}).get(str(resolved))==h:
                        raise ValueError('POST_HOC_OUTPUT_REJECT')
                    if file_hash(path)!=h:raise ValueError('OUTPUT_BINDING_REJECT')
            except ValueError as exc:violations.append(str(exc))
            decisions=tuple(DecisionRecord(**d) if isinstance(d,dict) else d for d in result.decision_records)
            for check in contract.critical_checks:
                checked=self.registry.evaluate(check,decisions,dict(permit=p.as_dict(),result=result.as_dict()))
                if checked.checker_identity and checked.checker_identity!=p.checker_identities.get(check.checker_id):
                    checked=replace(checked,status='UNKNOWN',reason='CHECKER_IDENTITY_MISMATCH')
                checks.append(checked.as_dict())
                relations.extend(checked.claim_relations);derivations.extend(checked.derivations)
                self._append('NODE_CRITICAL_CHECK_RESULT',p.node_id,permit_id=permit_id,check=checked.as_dict())
                if check.required and (checked.status=='FAIL' or checked.reason in {'CHECKER_MISSING','CHECKER_IDENTITY_MISMATCH'}
                        or (checked.status=='UNKNOWN' and check.unknown_policy=='BLOCK')):
                    violations.append('CRITICAL_CHECK_BLOCKED:'+check.check_id)
                elif checked.status=='UNKNOWN':
                    self._append('NODE_WARNING',p.node_id,permit_id=permit_id,
                                 warning='SEMANTIC_UNKNOWN_ALLOWED:'+check.check_id)
            required_claims=set(result.claim_refs) or {d.claim_ref or d.decision_id for d in decisions if d.output_claim}
            if not contract.conflict_collection and any(r['relation']=='CONTRADICTS' for r in relations):
                violations.append('CLAIM_CONTRADICTED')
            if contract.requires_claim_support:
                if not required_claims:violations.append('CLAIM_SUPPORT_REQUIRED')
                for claim in required_claims:
                    matching=[r for r in relations if r['claim_ref']==claim
                              and r['scope'].get('node_id')==p.node_id
                              and r['scope'].get('project_id')==p.project_id
                              and r['scope'].get('run_id')==p.run_id
                              and r['evidence_refs'] and set(r['evidence_refs'])<=set(p.input_hashes)]
                    if any(r['relation']=='CONTRADICTS' for r in matching) and not contract.conflict_collection:
                        violations.append('CLAIM_CONTRADICTED')
                    elif not any(r['relation']=='SUPPORTS' or (contract.conflict_collection and r['relation']=='CONTRADICTS') for r in matching):
                        if contract.claim_unknown_policy=='BLOCK':violations.append('CLAIM_SUPPORT_REQUIRED')
                        else:
                            checks.append(dict(check_id='claim-support',checker_id='host.relation.policy',status='UNKNOWN'))
                            self._append('NODE_WARNING',p.node_id,permit_id=permit_id,warning='CLAIM_SUPPORT_REQUIRED')
            if contract.independence_policy:
                try:
                    independence=independence_summary(derivations,dict(contract.independence_policy))
                    if independence['independent_count']<contract.independence_policy.get('minimum_count',0):
                        raise ValueError('INDEPENDENCE_POLICY_VIOLATION: insufficient independent events')
                except ValueError as exc:violations.append(str(exc))
            self._append('NODE_SEMANTICS_RECORDED',p.node_id,permit_id=permit_id,
                         claim_relations=relations,derivation_summary=independence)
            semantic=('FAIL' if any(c['status']=='FAIL' for c in checks) else
                      'UNKNOWN' if any(c['status']=='UNKNOWN' for c in checks) else
                      'PASS' if checks else 'NOT_TESTED')
            if semantic=='PASS' and (contract.semantic_invariants or contract.positive_controls
                    or contract.negative_controls or contract.failure_conditions or contract.forbidden_substitutes
                    or any(m.stage=='SEMANTIC_VERIFIED' for m in contract.acceptance_metrics)):
                semantic='NOT_TESTED'  # Existing semantic obligations still need their observations.
            if violations and semantic=='PASS':semantic='BLOCKED'
            gates=CapabilityGateState('PASS','PASS',semantic).as_dict()
            if violations:
                self._append('NODE_QUARANTINED',p.node_id,permit_id=permit_id,
                             output_hashes=dict(result.output_hashes),violations=violations,gate_status=gates)
                self._append('NODE_BLOCKED',p.node_id,permit_id=permit_id,violations=violations,gate_status=gates)
                self._append('NODE_PERMIT_REVOKED',p.node_id,permit_id=permit_id,reason='COMMIT_REJECTED')
                self._resource_update(p,'BLOCKED',dict(usage=used,gates=gates,failure_category=violations[0]))
                raise ValueError(';'.join(violations))
            self._resource_update(p,'COMMITTED',dict(usage=used,gates=gates,artifact_after=dict(result.output_hashes)))
            self.assert_resources_closed(p.permit_id)
            events=self.events()
            receipt=NodeCommitReceipt('receipt-'+uuid.uuid4().hex,permit_id,self.run_id,self.project_id,
                p.node_id,p.capability_id,p.tree_version,p.contract_hash,dict(p.input_hashes),
                dict(result.output_hashes),tuple(sorted(effects)),tuple(checks),result.evidence_refs,gates,
                p.execution_epoch,self.authority_id,checker_identities=dict(p.checker_identities),
                claim_relations=tuple(relations),derivation_summary=independence,
                input_manifest=tuple(p.input_bindings.get('manifest',())),resource_decision_id=p.resource_decision_id,
                authority_checkpoint={'sequence':len(events),'previous_event_hash':events[-1]['event_hash'] if events else ''},schema_version='2')
            # One durable event atomically consumes the permit AND creates the receipt.
            self._append('NODE_COMMITTED',p.node_id,permit_id=permit_id,receipt_id=receipt.receipt_id,
                         receipt=receipt.as_dict(),budget_used=used)
            return receipt

    def consume_permit(self, permit_id):
        return self.commit_node_execution(permit_id)

    def revoke_permit(self, permit_id, reason='HOST_REVOKED'):
        with self._lock():
            p=self._permit(permit_id)
            if p.status=='CONSUMED':raise ValueError('PERMIT_CONSUMED')
            self._append('NODE_PERMIT_REVOKED',p.node_id,permit_id=permit_id,reason=reason)
            self._resource_update(p,'BLOCKED',{'failure_category':reason})

    def validate_receipt(self, receipt_id, *, output_path=None, output_hash=None, **expected):
        return self._validate_receipt(receipt_id,output_path=output_path,output_hash=output_hash,
                                      require_current_epoch=True,**expected)

    def _inherited_authority(self, receipt_id):
        """Resolve only explicitly inherited evidence, never a foreign Permit."""
        record = self.store.succession(self.project_id, self.run_id)
        matches = [row for row in (record or {}).get('results', {}).values()
                   if receipt_id and receipt_id in {row.get('receipt_id'), row.get('failure_id')}]
        if not matches:
            raise ValueError('COMMIT_RECEIPT_REQUIRED')
        if len(matches) != 1:
            raise ValueError('AMBIGUOUS_SUCCESSION_RECEIPT')
        row = matches[0]
        if row['run_id'] not in self.store.execution_lineage(self.project_id, self.run_id)[:-1]:
            raise ValueError('SUCCESSION_SOURCE_NOT_IN_LINEAGE')
        # The reference authenticates the exact attempt and its original event
        # chain. Admission in this run cannot silently change its contract.
        self.store.read_reference(row['attempt'])
        checkpoint = self.store.read_reference(row['authority'])
        current = self.committed_tree()
        node = next((n for n in (current or {}).get('tree', {}).get('nodes', [])
                     if n['id'] == row['node']['id']), None)
        if node != row['node']:
            raise ValueError('SUCCESSION_CONTRACT_CHANGED')
        if 'project_parent' in record and any(
                (event['event_type']=='NODE_PERMIT_ISSUED' and event['node_id']==node['id'])
                or (event['event_type']=='TREE_COMMITTED' and node['id'] in event['data'].get('invalidated_receipt_nodes',()))
                for event in self._event_snapshot()):
            raise ValueError('STALE_STRUCTURAL_RECEIPT')
        source = ExecutionAuthority(self.store, self.project_id, row['run_id'], registry=self.registry)
        source.verify_checkpoint(checkpoint)
        if source.chain_checkpoint() != checkpoint:
            raise ValueError('SUCCESSION_AUTHORITY_CHANGED')
        return source

    def _validate_receipt(self, receipt_id, *, output_path=None, output_hash=None, require_current_epoch=True, **expected):
        if not isinstance(receipt_id,str):raise ValueError('RECEIPT_ID_REQUIRED')
        events = self._event_snapshot()
        event=next((e for e in reversed(events) if e['event_type']=='NODE_COMMITTED'
                    and e['data'].get('receipt_id')==receipt_id), None)
        if event is None:
            source = self._inherited_authority(receipt_id)
            return source._validate_receipt(receipt_id, output_path=output_path,
                output_hash=output_hash, require_current_epoch=require_current_epoch, **expected)
        r=NodeCommitReceipt(**deepcopy(event['data']['receipt']))
        p=self._permit(r.permit_id,events=events)
        if r.schema_version=='2':
            if r.authority_checkpoint!={'sequence':event['sequence'],'previous_event_hash':event['previous_hash']}:
                raise GovernanceError('AUTHORITY_INTEGRITY_FAILURE','receipt checkpoint mismatch')
            self._assert_resources_closed(p,events)
        if p.status!='CONSUMED' or r.authority_id!=self.authority_id:raise ValueError('RECEIPT_AUTHORITY_REJECT')
        latest=next(e['data']['permit'] for e in reversed(events)
                    if e['event_type']=='NODE_PERMIT_ISSUED' and e['node_id']==r.node_id)
        if require_current_epoch and latest['execution_epoch']!=r.execution_epoch:raise ValueError('STALE_EXECUTION_EPOCH')
        if require_current_epoch:
            self._require_current_structure(r.node_id,r.tree_version,events)
        for k in ('project_id','run_id','node_id','capability_id','tree_version','contract_hash','input_hashes','execution_epoch'):
            if getattr(r,k)!=getattr(p,k):raise ValueError('RECEIPT_BINDING_REJECT:'+k)
        for k,v in expected.items():
            if getattr(r,k)!=v:raise ValueError('RECEIPT_BINDING_REJECT:'+k)
        if not set(r.effects_used)<=set(p.allowed_effects):raise ValueError('UNAUTHORIZED_EFFECT')
        contract=CapabilityContract(**deepcopy(next(e['data']['contract'] for e in reversed(events)
            if e['event_type']=='NODE_PERMIT_ISSUED' and e['data'].get('permit_id')==r.permit_id)))
        checks={c['check_id']:c for c in r.critical_check_results}
        for spec in contract.critical_checks:
            c=checks.get(spec.check_id)
            if spec.required and (not c or c['checker_id']!=spec.checker_id or c['status']=='FAIL'
                    or c['reason']=='CHECKER_MISSING' or (c['status']!='PASS' and spec.unknown_policy=='BLOCK')):
                raise ValueError('CRITICAL_CHECK_BLOCKED')
        for path,h in r.output_hashes.items():
            if file_hash(path)!=h:raise ValueError('OUTPUT_BINDING_REJECT')
        if output_path is not None and (output_path not in r.output_hashes or r.output_hashes[output_path]!=output_hash):
            raise ValueError('OUTPUT_BINDING_REJECT')
        return r

    @staticmethod
    def _require_current_structure(node_id, tree_version, events):
        if any(e['event_type']=='TREE_COMMITTED'
               and e['data']['tree_version']>tree_version
               and node_id in e['data'].get('invalidated_receipt_nodes',()) for e in events):
            raise ValueError('STALE_STRUCTURAL_RECEIPT')

    def historical_authority(self, run_id):
        if run_id not in self.store.execution_lineage(self.project_id, self.run_id):
            raise ValueError('historical authority outside project execution lineage')
        return ExecutionAuthority(self.store, self.project_id, run_id)

    def validate_execution_result(self,result):
        """Bind legacy-shaped BlockExecutionResult to its committed output packet."""
        return self._validate_execution_result(result,require_current_epoch=True)

    def record_failed_execution(self,permit_id,result):
        """Seal a failed attempt as failure evidence, never an artifact commit."""
        from cgkn.state.task_feedback import digest
        p=self._permit(permit_id)
        if p.status not in {'REVOKED','EXPIRED'} or result.succeeded:
            raise ValueError('FAILED_EXECUTION_REQUIRED')
        if (result.project_id,result.run_id,result.node_id,result.executor_ref)!=(p.project_id,p.run_id,p.node_id,p.executor_identity):
            raise ValueError('RESULT_BINDING_REJECT')
        failure_id='failure-'+uuid.uuid4().hex
        with self._lock():
            self._append('NODE_EXECUTION_FAILED',p.node_id,failure_id=failure_id,permit_id=permit_id,
                execution_epoch=p.execution_epoch,result_hash=digest(result.as_dict()))
        return replace(result,metadata={**result.metadata,'node_failure_receipt_id':failure_id})

    def validate_failed_execution(self,result,*,require_current_epoch=True):
        from cgkn.state.task_feedback import digest
        fid=result.metadata.get('node_failure_receipt_id')
        if result.run_id != self.run_id:
            return self._inherited_authority(fid).validate_failed_execution(result,require_current_epoch=require_current_epoch)
        event=self._find('NODE_EXECUTION_FAILED','failure_id',fid) if isinstance(fid,str) else None
        if not event or result.succeeded:raise ValueError('FAILED_EXECUTION_RECEIPT_REQUIRED')
        p=self._permit(event['permit_id'])
        events=self._event_snapshot()
        if require_current_epoch:
            latest=[e['data']['permit'] for e in events if e['event_type']=='NODE_PERMIT_ISSUED' and e['node_id']==p.node_id][-1]
            if latest['execution_epoch']!=p.execution_epoch:raise ValueError('STALE_EXECUTION_EPOCH')
            self._require_current_structure(p.node_id,p.tree_version,events)
        original=replace(result,metadata={k:v for k,v in result.metadata.items() if k!='node_failure_receipt_id'})
        if (p.status not in {'REVOKED','EXPIRED'} or digest(original.as_dict())!=event['result_hash']
            or (result.project_id,result.run_id,result.node_id,result.executor_ref)!=(p.project_id,p.run_id,p.node_id,p.executor_identity)):
            raise ValueError('RESULT_BINDING_REJECT')
        self.assert_resources_closed(p.permit_id)
        return fid

    def _validate_historical_execution_result(self,result):
        """Authenticate a past publication, never grant current artifact reuse.

        The runner's complete successor-chain check and read-only historical
        metric snapshots use this evidence.
        Public receipt/result validation still requires the latest epoch.
        """
        return self._validate_execution_result(result,require_current_epoch=False)

    def _validate_execution_result(self,result,*,require_current_epoch):
        if result.run_id != self.run_id:
            source = self._inherited_authority(result.metadata.get('node_commit_receipt_id'))
            return source._validate_execution_result(result, require_current_epoch=require_current_epoch)
        r=self._validate_receipt(result.metadata.get('node_commit_receipt_id'),node_id=result.node_id,
                                 require_current_epoch=require_current_epoch)
        p=self._permit(r.permit_id)
        if (result.project_id,result.run_id,result.executor_ref)!=(p.project_id,p.run_id,p.executor_identity):
            raise ValueError('RESULT_BINDING_REJECT')
        packet=result.metadata.get('node_output_packet')
        if not packet or packet not in r.output_hashes:
            raise ValueError('OUTPUT_BINDING_REJECT: missing committed packet')
        if json.loads(Path(packet).read_text(encoding='utf-8'))!=result.as_dict()['outputs']:
            raise ValueError('OUTPUT_BINDING_REJECT: result differs from committed packet')
        return r

    def import_unmanaged(self,node_id,output_hashes,evidence_refs=()):
        with self._lock():
            self._append('NODE_IMPORTED_UNMANAGED',node_id,execution_mode='IMPORTED_UNMANAGED',
                         governed_execution=False,output_hashes=output_hashes,evidence_refs=list(evidence_refs))

    def node_view(self,node_id):
        return deepcopy(self._node_view(node_id,self._event_snapshot()))

    def _node_view(self,node_id,events):
        v=dict(project_id=self.project_id,run_id=self.run_id,node_id=node_id,capability_id=None,
               tree_version=None,execution_mode='GOVERNED',admission_id=None,permit_id=None,state='ADMITTED',
               inputs={},input_hashes={},executor=None,effects_authorized=[],effects_used=[],
               budget_authorized={},budget_used={},decision_records=[],critical_check_results=[],
               evidence_refs=[],gate_status=CapabilityGateState().as_dict(),violations=[],output_refs={},
               commit_receipt_id=None,started_at=None,finished_at=None,output_state='UNCOMMITTED',warnings=[],
               checker_identities={},claim_relations=[],input_manifest=[],derivation_summary={},
               evaluation_scope_refs=[],resource_decision={},repair_lineage={},skill_state={},authority_integrity_state='VALID',effect_operations=[])
        for e in events:
            if e['node_id']!=node_id:continue
            d=e['data'];kind=e['event_type']
            if kind=='NODE_ADMITTED':v.update(state='ADMITTED',admission_id=d['admission_id'],
                tree_version=d['tree_version'],capability_id=d['capability_id'])
            elif kind=='NODE_PERMIT_ISSUED':
                p=d['permit'];v.update(capability_id=p['capability_id'],tree_version=p['tree_version'],
                    admission_id=p['admission_id'],permit_id=p['permit_id'],state='PERMITTED',goal=d['goal'],
                    inputs=p['input_bindings'],input_hashes=p['input_hashes'],executor=p['executor_identity'],
                    effects_authorized=p['allowed_effects'],budget_authorized=p['budget_scope'],
                    decision_records=[],critical_check_results=[],violations=[],effects_used=[],warnings=[],
                    output_refs={},commit_receipt_id=None,gate_status=CapabilityGateState().as_dict(),
                    output_state='UNCOMMITTED',execution_epoch=p['execution_epoch'],execution_mode='GOVERNED',
                    started_at=None,finished_at=None,budget_used={},evidence_refs=[],governed_execution=True,permit_status='ACTIVE')
                v.update(checker_identities=p.get('checker_identities',{}),input_manifest=p['input_bindings'].get('manifest',[]),
                         claim_relations=[],derivation_summary={},evaluation_scope_refs=[],effect_operations=[])
            elif kind=='NODE_EXECUTION_STARTED':v.update(state='EXECUTING',started_at=e['timestamp'])
            elif kind=='NODE_EFFECT_USED':
                v['effects_used'].append(d['domain'])
                v['effect_operations'].append({'operation':d['operation'],'domain':d['domain'],
                    'resource_usage':d['resource_usage'],'event_id':e.get('event_id'),'timestamp':e['timestamp']})
            elif kind=='NODE_DECISION_RECORDED':v['decision_records'].append(d['decision'])
            elif kind=='NODE_CRITICAL_CHECK_RESULT':v['critical_check_results'].append(d['check'])
            elif kind=='NODE_WARNING':v['warnings'].append(d['warning'])
            elif kind=='NODE_ACCEPTANCE_RECORDED':v['gate_status']=d['gate_status']
            elif kind=='NODE_SEMANTICS_RECORDED':v.update(claim_relations=d['claim_relations'],derivation_summary=d['derivation_summary'])
            elif kind=='NODE_RESOURCE_DECISION':v.update(resource_decision=d['resource_decision'],repair_lineage=d['repair_lineage'])
            elif kind=='NODE_OUTCOME_EVALUATED':v['evaluation_scope_refs'].append(d['evaluation_scope'])
            elif kind=='NODE_SKILL_LINEAGE':v['skill_state']=d['skill_state']
            elif kind=='NODE_RESULT_SUBMITTED':
                r=d['result'];v.update(state='CHECKING',output_refs=r['output_hashes'],
                    evidence_refs=r['evidence_refs'],budget_used=r['resource_usage'],
                    effects_used=sorted(set(v['effects_used'])|set(r['effects_used'])))
            elif kind in {'NODE_BLOCKED','NODE_QUARANTINED'}:
                v.update(state='BLOCKED' if kind=='NODE_BLOCKED' else 'QUARANTINED',output_state='QUARANTINED',finished_at=e['timestamp'])
                for item in d.get('violations',[d['violation']] if 'violation' in d else []):
                    if item not in v['violations']:
                        v['violations'].append(item)
                v['gate_status']=d.get('gate_status',v['gate_status'])
            elif kind=='NODE_COMMITTED':v.update(state='COMMITTED',commit_receipt_id=d['receipt_id'],
                gate_status=d['receipt']['gate_snapshot'],finished_at=e['timestamp'],output_state='COMMITTED',
                budget_used=d.get('budget_used',v['budget_used']),effects_used=d['receipt']['effects_used'],permit_status='CONSUMED')
            elif kind=='NODE_IMPORTED_UNMANAGED':v.update(execution_mode='IMPORTED_UNMANAGED',state='QUARANTINED',
                governed_execution=False,output_refs=d['output_hashes'],evidence_refs=d['evidence_refs'],output_state='AUDIT_ONLY')
            elif kind=='NODE_PERMIT_REVOKED':
                v['permit_status']='REVOKED'
        return v

    def node_runtime_record(self,node_id):
        return NodeRuntimeRecord(**self.node_view(node_id))


PLANNING_ROOT_ID = '__host_planning_root__'
PLANNING_EXECUTOR_ID = 'host.project-agent@1'


def process_definitely_exited(pid):
    """Fail closed on live/reused PID or inaccessible process inspection."""
    import os
    if type(pid) is not int or pid <= 0: return False
    if os.name == 'nt':
        import ctypes
        from ctypes import wintypes
        kernel=ctypes.WinDLL('kernel32',use_last_error=True)
        kernel.OpenProcess.argtypes=[wintypes.DWORD,wintypes.BOOL,wintypes.DWORD]
        kernel.OpenProcess.restype=wintypes.HANDLE
        kernel.CloseHandle.argtypes=[wintypes.HANDLE]
        handle=kernel.OpenProcess(0x1000,False,pid)
        if not handle:return ctypes.get_last_error()==87  # invalid PID, not access denied
        kernel.CloseHandle(handle)
        return False
    try:os.kill(pid,0)
    except ProcessLookupError:return True
    except (PermissionError,OSError):return False
    return False


def _definitely_unsubmitted(call_root, permit, project_id, run_id):
    """Only exact, complete recorded before-send proof can release a decision slot."""
    import json
    identity=dict(project_id=project_id,run_id=run_id,
                  node_id=PLANNING_ROOT_ID,attempt_id='planning-'+str(permit.execution_epoch))
    matched=[]
    try:
        for path in call_root.glob('*/request.json'):
            request=json.loads(path.read_text(encoding='utf-8'))
            if request.get('execution_identity')!=identity:continue
            error_path=path.with_name('error.json')
            if path.with_name('response.json').exists() or not error_path.is_file():return False
            error=json.loads(error_path.read_text(encoding='utf-8'))
            legacy_local_stop = (error.get('error_type')=='RuntimeError'
                and error.get('error')=='PROVIDER_BUDGET_EXHAUSTED: finite run stopped'
                and error.get('category') is None and error.get('outcome_unknown') is None
                and error.get('provider_dispatched') is None and not error.get('gateway_diagnostic')
                and error.get('local_http_status') is None)
            rejected = (error.get('category')=='provider_request_rejected_before_send'
                and error.get('outcome_unknown') is False and error.get('provider_dispatched') is False)
            # GatewayCompletionClient emits this exact cancellation before
            # resolving the application's gateway or opening any transport.
            preflight_cancel = (error.get('error_type')=='GatewayCompletionError'
                and error.get('category')=='USER_CANCELLED'
                and error.get('error')=='USER_CANCELLED: Request cancelled before submission'
                and error.get('outcome_unknown') is False
                and error.get('provider_dispatched') in (None,False)
                and not error.get('gateway_diagnostic') and error.get('local_http_status') is None)
            # Exact authenticated local model rejection: the old stream diagnostic
            # retained UNKNOWN even though this specific guard precedes dispatch.
            # Bind to the implementation that produced it; never generalize a code
            # string or outcome_unknown=False into evidence of non-submission.
            diagnostic = error.get('gateway_diagnostic') or {}
            from pathlib import Path
            provider_root = Path(__file__).resolve().parents[1] / 'providers'
            runtime = diagnostic.get('runtime_identity') or {}
            model_rejected = (
                error.get('category') == 'concrete_model_not_admitted'
                and error.get('outcome_unknown') is False
                and error.get('provider_dispatched') is None
                and diagnostic.get('error_code') == 'concrete_model_not_admitted'
                and diagnostic.get('failure_stage') == 'route_model_validation'
                and diagnostic.get('exception_type') == 'GatewayError'
                and diagnostic.get('gateway_http_status') == 400
                and diagnostic.get('client_call_key') == request.get('identity')
                and diagnostic.get('client_run_id') == run_id
                and diagnostic.get('requested_model') == request.get('config', {}).get('model_id')
                and diagnostic.get('provider') == request.get('config', {}).get('model')
                and diagnostic.get('upstream_submission') == 'UNKNOWN'
                and diagnostic.get('upstream_first_event') is False
                and diagnostic.get('upstream_complete') is False
                and diagnostic.get('upstream_http_status') is None
                and all(runtime.get(name) == file_hash(provider_root / name)
                        for name in ('domestic_gateway.py', 'gateway_stream.py')))
            rejected = rejected or model_rejected
            if (not request.get('identity') or error.get('identity')!=request['identity'] or
                not (rejected or legacy_local_stop or preflight_cancel) or error.get('completed_response') is not None):return False
            matched.append(error_path)
    except (OSError,ValueError,TypeError):
        return False
    return bool(matched)
