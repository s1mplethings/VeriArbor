"""Finite goal-driven ProjectSession entry. No implicit budgets or model fallback."""
from pathlib import Path
import argparse,hashlib,json,math,os,signal,sys,time

class ProposalPreflightRejected(ValueError):
    """A known rejection before the local submission can dispatch work."""

def read(path):return json.loads(Path(path).read_text(encoding='utf-8'))
def hash_file(p):return hashlib.sha256(Path(p).read_bytes()).hexdigest()
def execution_deadline(store, rd, max_seconds, *, resume, now=None, inherited_window=None, extension=None, extension_context=None, stage_declaration=None):
    """One frozen wall-clock allowance per run, including restarts and downtime."""
    now=time.time() if now is None else now
    path=rd/'execution-window.json'
    if stage_declaration is not None:
        if extension is not None or inherited_window is not None:
            raise ValueError('EXECUTION_WINDOW_AMBIGUOUS_AUTHORITY')
        context={**(extension_context or {}),'max_seconds':max_seconds}
        auth_path=Path(stage_declaration.get('path',''))
        if (str(auth_path.resolve())!=str(Path(context.get('authorization_reference','')).resolve())
                or not auth_path.is_file() or hash_file(auth_path)!=stage_declaration.get('sha256')):
            raise ValueError('EXECUTION_WINDOW_STAGE_AUTHORITY_MISMATCH')
        binding={'kind':'VeriArborStageExecutionWindow','authority':stage_declaration,'context':context}
        window=stage_window_for_context(context)
        if resume:
            if not path.is_file() or read(path)!=binding:
                raise ValueError('EXECUTION_WINDOW_STAGE_BINDING_MISMATCH')
        else:
            store.immutable_json(path,binding)
        return window.get('deadline')
    if resume:
        if not path.is_file():
            raise ValueError('EXECUTION_WINDOW_MISSING: reconcile original time allowance before resume')
        value=read(path)
        if value.get('kind')=='VeriArborStageExecutionWindow' and extension is not None:
            # The immutable file binds a ledger stage, not numeric timestamps.
            context=value.get('context',{});authority=value.get('authority',{})
            if any(context.get(k)!=(extension_context or {}).get(k) for k in ('project_id','run_id','budget_ledger')):
                raise ValueError('EXECUTION_WINDOW_STAGE_BINDING_SCOPE_MISMATCH')
            if str(Path(context.get('authorization_reference','')).resolve())!=str(Path(authority.get('path','')).resolve()):
                raise ValueError('EXECUTION_WINDOW_STAGE_AUTHORITY_MISMATCH')
            from cgkn.providers.budget import _locked,_read,_stage_window
            ledger_path=Path(context['budget_ledger'])
            with _locked(ledger_path):
                historical=_read(ledger_path,{})
                historical['active_authorization_sha256']=authority.get('sha256')
                value=_stage_window(historical,authority.get('path'),context['project_id'],context['run_id'])
            if not value or value.get('max_seconds')!=context.get('max_seconds'):
                raise ValueError('EXECUTION_WINDOW_STAGE_BINDING_MISMATCH')
    else:
        if inherited_window is not None:
            source=Path(inherited_window['path'])
            if source.is_symlink() or hash_file(source)!=inherited_window['sha256']:
                raise ValueError('INHERITED_EXECUTION_WINDOW_IDENTITY_MISMATCH')
            value=read(source)
        else:
            value={'started_at':now,'max_seconds':max_seconds,'deadline':now+max_seconds}
    original_seconds=value.get('max_seconds') if resume and extension is not None else max_seconds
    if (type(original_seconds) not in {int,float} or not math.isfinite(original_seconds) or original_seconds<=0
        or value.get('max_seconds')!=original_seconds or
        any(type(value.get(k)) not in {int,float} or not math.isfinite(value[k]) for k in ('started_at','deadline')) or
        value['deadline']!=value['started_at']+original_seconds):
        raise ValueError('EXECUTION_WINDOW_INVALID: inspect original immutable run evidence')
    if now < value['started_at']:
        raise ValueError('EXECUTION_CLOCK_REGRESSION: reconcile clock before resume')
    if not resume:store.immutable_json(path,value)
    if extension is not None:
        if not resume:raise ValueError('EXECUTION_EXTENSION_REQUIRES_EXISTING_RUN')
        auth_path=Path(extension.get('authorization_path',''))
        if not auth_path.is_file() or auth_path.is_symlink() or hash_file(auth_path)!=extension.get('authorization_sha256'):
            raise ValueError('EXECUTION_EXTENSION_AUTHORIZATION_IDENTITY_MISMATCH')
        auth=read(auth_path)
        approved=validate_execution_window_extension(value,hash_file(path),extension,auth,extension_context or {})
        if approved.get('anchor')=='FIRST_REQUEST_STARTED':
            window=stage_window_for_context(approved)
            # Publish only the authorization declaration, not a fabricated
            # pre-dispatch start. The original budget ledger owns the anchor.
            store.immutable_json(rd/'execution-window-extensions'/(extension['authorization_sha256']+'.json'),approved)
            return window.get('deadline')
        if now < approved['started_at']:raise ValueError('EXECUTION_EXTENSION_NOT_YET_ACTIVE')
        # Same formal RunStore, immutable linked extension; original time and
        # Provider ledger remain unchanged. Repeated resume cannot restart it.
        store.immutable_json(rd/'execution-window-extensions'/(extension['authorization_sha256']+'.json'),approved)
        return approved['deadline']
    return value['deadline']


def validate_execution_window_extension(original, original_hash, declaration, auth, context):
    """Pure authority/lineage check; loading and immutable publication stay above."""
    if (auth.get('kind')!='VeriArborExecutionWindowExtension' or auth.get('status')!='AUTHORIZED'
        or auth.get('original_window_sha256')!=original_hash
        or declaration.get('original_window_sha256')!=original_hash):
        raise ValueError('EXECUTION_EXTENSION_AUTHORITY_OR_PARENT_MISMATCH')
    for key in ('project_id','run_id','authorization_reference','budget_ledger'):
        if not context.get(key) or auth.get(key)!=context[key]:
            raise ValueError('EXECUTION_EXTENSION_SCOPE_MISMATCH: '+key)
    if auth.get('anchor')=='FIRST_REQUEST_STARTED':
        seconds=auth.get('max_seconds')
        if ('started_at' in auth or 'deadline' in auth or type(seconds) not in (int,float)
                or not math.isfinite(seconds) or not 0<seconds<=86400):
            raise ValueError('EXECUTION_EXTENSION_INVALID_FIRST_DISPATCH_WINDOW')
        return {'kind':'VeriArborExecutionWindowExtension','original_window_sha256':original_hash,
            'authorization_sha256':declaration['authorization_sha256'],'authorization_path':declaration['authorization_path'],
            'anchor':'FIRST_REQUEST_STARTED','max_seconds':seconds,
            **{key:context[key] for key in ('project_id','run_id','authorization_reference','budget_ledger')}}
    start=auth.get('started_at');seconds=auth.get('max_seconds')
    if (type(start) not in (int,float) or not math.isfinite(start)
        or type(seconds) not in (int,float) or not math.isfinite(seconds) or not 0<seconds<=86400
        or start<original['deadline'] or auth.get('deadline')!=start+seconds):
        raise ValueError('EXECUTION_EXTENSION_INVALID_FIXED_WINDOW')
    return {'kind':'VeriArborExecutionWindowExtension','original_window_sha256':original_hash,
            'authorization_sha256':declaration['authorization_sha256'],
            'authorization_path':declaration['authorization_path'],
            'started_at':start,'max_seconds':seconds,'deadline':start+seconds,
            **{key:context[key] for key in ('project_id','run_id','authorization_reference','budget_ledger')}}


def stage_window_for_context(context):
    from cgkn.providers.budget import stage_execution_window
    window=stage_execution_window(context['budget_ledger'],context['authorization_reference'],context['project_id'],context['run_id'])
    if (not window or window.get('anchor')!='FIRST_REQUEST_STARTED'
            or window.get('max_seconds')>context['max_seconds']):
        raise ValueError('EXECUTION_EXTENSION_STAGE_WINDOW_MISMATCH')
    return window


def execution_time_expired(deadline, started_monotonic, started_wall, *, stage_context=None):
    """Session and streaming cancellation use the same immutable clock."""
    current=deadline
    if current is None:
        current=stage_window_for_context(stage_context).get('deadline')
    return current is not None and (time.time()>=current or
        time.monotonic()-started_monotonic>=max(0,current-started_wall))


def validate_source_revision_workspace(workspace, inputs, seed_artifacts, provenance, *, committed_config=None):
    """Only exact original inputs/seeds are pre-materialization bytes."""
    workspace=Path(workspace).resolve()
    expected={str(Path('inputs')/item['name']):item['sha256'] for item in inputs}
    recorded={row['destination']:row for row in provenance.get('seeds',[])} if provenance else {}
    declared={Path(row['destination']).as_posix():row for row in seed_artifacts}
    if set(recorded)!=set(declared):raise ValueError('source revision seed provenance mismatch')
    for destination,row in declared.items():
        path=Path(destination);prior=recorded[destination]
        if (path.is_absolute() or '..' in path.parts or ':' in destination
            or prior.get('sha256')!=row['sha256'] or prior.get('source')!=str(Path(row['source']))):
            raise ValueError('source revision seed identity mismatch')
        if str(path) in expected:raise ValueError('source revision seed/input overlap')
        expected[str(path)]=row['sha256']
    # Only documents already bound by the committed configuration may replace
    # seed bytes. Never admit document claims from the incoming source revision.
    committed=committed_config or {}
    documents=list(committed.get('context_documents',[]))
    from cgkn.application.project_strategy import formal_requirements
    if committed.get('requirements'):
        documents += [row.get('source',{}) for row in formal_requirements(committed).values()]
    for document in documents:
        if not isinstance(document,dict) or not document.get('path') or not document.get('sha256'):continue
        path=Path(document['path']);path=(workspace/path).resolve() if not path.is_absolute() else path.resolve()
        if path.is_relative_to(workspace):
            key=str(path.relative_to(workspace))
            if key.startswith(str(Path('inputs'))+__import__('os').sep) and key in expected and expected[key]!=document['sha256']:
                raise ValueError('source revision cannot replace read-only input identity')
            expected[key]=document['sha256']
    files=list(workspace.rglob('*'))
    if any(p.is_symlink() for p in files):raise ValueError('source revision symbolic link rejected')
    actual={str(p.relative_to(workspace)):hash_file(p) for p in files if p.is_file()
            and not p.relative_to(workspace).is_relative_to(Path('inputs')/'runtime-results')}
    if actual!=expected:raise ValueError('source revision cannot reuse existing product bytes')



def validate_seed_artifacts(config):
    """Validate explicit predecessor artifacts before a new run creates state."""
    seeds=config.get('seed_artifacts',[])
    if seeds is None:seeds=[]
    if not isinstance(seeds,list) or len(seeds)>8:return ['invalid seed_artifacts list (maximum 8)']
    reasons=[]
    for index,row in enumerate(seeds):
        if (not isinstance(row,dict) or not isinstance(row.get('source'),str)
                or not isinstance(row.get('destination'),str) or not isinstance(row.get('sha256'),str)):
            reasons.append('invalid seed '+str(index));continue
        source=Path(row['source']).resolve();dest=Path(row['destination'])
        if (dest.is_absolute() or '..' in dest.parts or ':' in row['destination']
                or any(part.startswith('.') or part=='__pycache__' for part in dest.parts)
                or dest.parts[:1]==('inputs',)):
            reasons.append('seed destination escapes or is read-only inputs: '+row['destination'])
        if not source.is_file() or source.is_symlink() or hash_file(source)!=row['sha256']:
            reasons.append('seed source identity mismatch: '+row['destination'])
    return reasons


def seed_workspace(config, workspace, store, rd):
    """Copy predecessor artifacts by hash; this is not a Provider completion or a new receipt."""
    records=[]
    for row in config.get('seed_artifacts',[]) or []:
        source=Path(row['source']).resolve();dest=Path(row['destination'])
        raw=source.read_bytes()
        if source.is_symlink() or hash_file(source)!=row['sha256']:
            raise ValueError('SEED_IDENTITY_MISMATCH: '+row['destination'])
        target=workspace.joinpath(*dest.parts)
        target.parent.mkdir(parents=True,exist_ok=True)
        if target.exists():
            if target.read_bytes()!=raw:raise ValueError('SEED_DESTINATION_CHANGED: '+row['destination'])
        else:target.write_bytes(raw)
        if hash_file(target)!=row['sha256']:raise ValueError('SEED_COPY_MISMATCH: '+row['destination'])
        records.append({'destination':dest.as_posix(),'sha256':row['sha256'],
                        'source':str(source),'provenance':row.get('provenance','')})
    store.immutable_json(rd/'seed-provenance.json',{'kind':'VeriArborSeedProvenance','schema_version':'1.0',
        'predecessor':config.get('predecessor',{}),
        'authorization_reference':config['resource_and_effect_limits']['authorization_reference'],
        'seeds':records,
        'note':'Pre-existing artifacts copied by source hash; no new Provider completion or execution receipt is created by this copy.'})


def current_goal_config(store, rd):
    from cgkn.application.project_strategy import current_goal_config as select
    return select(store,rd)


def verified_not_applied_history(store, project, run, original):
    """Authenticate an earlier reconciliation even after a later attempt.

    A metadata assertion alone is not proof: bind its append-only event, exact
    checker receipt, committed output packet and provenance to this UNKNOWN.
    """
    from cgkn.state.task_feedback import digest
    from cgkn.state.provenance import ProvenanceGate
    from cgkn.execution import BlockExecutionResult
    from cgkn.runtime.node_authority import ExecutionAuthority
    rd=store.run_dir(project,run)
    if (original.get('project_id'),original.get('run_id'))!=(project,run):return False
    original_hash=digest(original)
    attempts=[read(path) for path in (rd/'attempts').glob('*/*.json')]
    events=store.load_events(project,run)
    authority=ExecutionAuthority(store,project,run)
    for candidate in attempts:
        meta=candidate.get('metadata',{});proof=meta.get('reconciliation',{})
        # `original_attempt_id` is written top-level by the explicit reconcile_effects
        # path and nested inside `reconciliation` by the automatic
        # _recover_blocked_unknown recovery path; both bind this UNKNOWN.
        bound_attempt=meta.get('original_attempt_id') or proof.get('original_attempt_id')
        if (candidate.get('node_id')!=original['node_id'] or candidate.get('project_id')!=project
                or candidate.get('run_id')!=run or bound_attempt!=original['attempt_id']
                or proof.get('source_receipt_hash')!=original_hash or proof.get('disposition')!='NOT_APPLIED'):
            continue
        if not any(e.event_type=='EFFECT_RECONCILED' and e.project_id==project and e.run_id==run
                and e.node_id==original['node_id'] and e.attempt_id==candidate['attempt_id']
                and (e.data.get('original_receipt_hash')==original_hash
                     or e.data.get('source_receipt_hash')==original_hash)
                and e.data.get('disposition')=='NOT_APPLIED'
                for e in events):continue
        # Automatic _recover_blocked_unknown recovery: the DAGRunner itself
        # deterministically proved no staged candidates or publication intent, so
        # the effect is NOT applied. It records no trusted checker receipt; the
        # authoritative empty-staging inspection is the proof.
        pub=meta.get('publication_recovery',{})
        if pub.get('disposition')=='NOT_APPLIED' and 'reason' in pub:
            return True
        # Explicit reconcile_effects recovery: require the trusted checker receipt
        # and its provenance evidence chain.
        checkers=[raw for raw in attempts if digest(raw)==meta.get('checker_receipt_hash')]
        if len(checkers)!=1:continue
        checker=BlockExecutionResult.from_dict(checkers[0])
        if (not checker.succeeded or (checker.project_id,checker.run_id)!=(project,run)
                or checker.as_dict()['outputs'].get('effect_reconciliation')!=proof
                or not proof.get('evidence_refs')):continue
        try:
            # The reconciliation checker is a read-only observation bound by its
            # effect_reconciliation output and provenance evidence, not a standard
            # production commit; it has no commit receipt to validate.
            for ref in proof['evidence_refs']:ProvenanceGate(store,project,run).resolve(ref)
        except (ValueError,RuntimeError,OSError):continue
        return True
    return False


def revoked_planning_unknown(store, project, run, call):
    """Read-only proof of fenced local application, never remote settlement."""
    from cgkn.runtime.node_authority import ExecutionAuthority
    from cgkn.agent.planning_scope import process_definitely_exited
    from datetime import datetime
    if (call.get('status')!='INTERRUPTED_UNKNOWN' or call.get('purpose')!='PLANNING'
        or call.get('case_id')!=project or call.get('run_id')!=run
        or not process_definitely_exited(call.get('owner_pid'))):return False
    authority=ExecutionAuthority(store,project,run);events=authority.events();root=store.run_dir(project,run)
    try:
        for path in (root/'provider_calls').glob('*/request.json'):
            request=read(path);execution=request.get('execution_identity',{})
            if (execution.get('project_id'),execution.get('run_id'),execution.get('node_id'))!=(project,run,'__host_planning_root__'):continue
            if request.get('config',{}).get('model_id')!=call.get('model') or request.get('config',{}).get('model')!=call.get('provider'):continue
            error_path=path.with_name('error.json')
            if not error_path.is_file() or path.with_name('response.json').exists():continue
            error=read(error_path)
            if error.get('identity')!=request.get('identity') or error.get('outcome_unknown') is not True or error.get('completed_response') is not None:continue
            if not request['started_at']<=datetime.fromisoformat(call['request_started_at']).timestamp()<=error['ended_at']:continue
            if abs(datetime.fromisoformat(call['finished_at']).timestamp()-error['ended_at'])>=2:continue
            epoch=int(execution['attempt_id'].removeprefix('planning-'))
            for issued in events:
                if issued['event_type']!='NODE_PERMIT_ISSUED' or issued['node_id']!='__host_planning_root__':continue
                permit=authority.permit(issued['data']['permit_id'])
                if permit.execution_epoch!=epoch or permit.status!='REVOKED' or permit.input_bindings.get('_output_paths'):continue
                revoked=next((e for e in events if e['event_type']=='NODE_PERMIT_REVOKED' and e['data'].get('permit_id')==permit.permit_id),None)
                if not revoked:continue
                span=events[issued['sequence']+1:revoked['sequence']]
                if any(e['event_type']=='TREE_COMMITTED' or (e['data'].get('permit_id')==permit.permit_id and e['event_type'] in {'NODE_RESULT_SUBMITTED','NODE_COMMITTED'}) for e in span):continue
                return True
    except (KeyError,ValueError,TypeError,OSError):return False
    return False


def reconciled_generation_unknown(store, project, run, call):
    """Read-only proof that a GENERATION/REPAIR unknown effect was reconciled.

    Mirrors revoked_planning_unknown for the Worker case. The Provider call stays
    INTERRUPTED_UNKNOWN (no token/cost release, no UNKNOWN reduction); only its
    node effect must have been independently reconciled as NOT_APPLIED before a
    source revision may acknowledge the call. This reuses verified_not_applied_history's
    exact receipt chain (call->provider_calls request->node attempt->EFFECT_RECONCILED
    event + checker receipt), so a missing/wrong/forged/expired reconciliation still
    returns False and keeps the fence closed.
    """
    from cgkn.agent.planning_scope import process_definitely_exited
    from datetime import datetime
    if (call.get('status')!='INTERRUPTED_UNKNOWN' or call.get('purpose') not in {'GENERATION','REPAIR'}
            or call.get('case_id')!=project or call.get('run_id')!=run
            or not process_definitely_exited(call.get('owner_pid'))):return False
    root=store.run_dir(project,run)
    try:
        for path in (root/'provider_calls').glob('*/request.json'):
            request=read(path);execution=request.get('execution_identity',{})
            node_id=execution.get('node_id')
            if (execution.get('project_id'),execution.get('run_id'))!=(project,run) or node_id in (None,'__host_planning_root__'):continue
            if request.get('config',{}).get('model_id')!=call.get('model') or request.get('config',{}).get('model')!=call.get('provider'):continue
            error_path=path.with_name('error.json')
            if not error_path.is_file() or path.with_name('response.json').exists():continue
            error=read(error_path)
            if error.get('identity')!=request.get('identity') or error.get('outcome_unknown') is not True or error.get('completed_response') is not None:continue
            if not request['started_at']<=datetime.fromisoformat(call['request_started_at']).timestamp()<=error['ended_at']:continue
            if abs(datetime.fromisoformat(call['finished_at']).timestamp()-error['ended_at'])>=2:continue
            attempt_id=execution.get('attempt_id')
            if not attempt_id:continue
            attempt_path=root/'attempts'/node_id/(str(attempt_id)+'.json')
            if not attempt_path.is_file():continue
            attempt=read(attempt_path)
            if (attempt.get('error') or {}).get('details',{}).get('outcome_unknown') is not True:continue
            if not verified_not_applied_history(store,project,run,attempt):continue
            return True
    except (KeyError,ValueError,TypeError,OSError):return False
    return False


def bind_goal_config(store, rd, frozen, command, source_revision=None):
    """Version user additions in the existing run; retain limits and source identity."""
    from cgkn.state import EventRecord
    from cgkn.runtime.acceptance import open_goal_acceptance as GoalAcceptance
    from cgkn.state.acceptance import identity
    if command=='start':
        store.immutable_json(rd/'goal-config.json',frozen)
        return
    current=current_goal_config(store,rd)
    project=frozen['config']['project_id'];run=frozen['config']['run_id']
    if command=='revise-sources':
        if frozen==current:return
        proof=source_revision or {}
        if proof.get('parent_config_identity')!=identity(current) or not proof.get('authority_reference') or not proof.get('reason'):
            raise ValueError('source revision requires exact parent identity, authority and observed reason')
        if frozen['config']!=current['config'] or frozen['checker']!=current['checker'] or frozen.get('core_sources')!=current.get('core_sources'):
            raise ValueError('source revision cannot change requirements, budget, inputs, checker or Core')
        old=current['sources'];new=frozen['sources']
        changes={p:{'before':old.get(p),'after':new.get(p)} for p in set(old)|set(new) if old.get(p)!=new.get(p)}
        if not changes or proof.get('changes')!=changes:
            raise ValueError('source revision must bind every changed Host source hash')
        state=store.load_run(project,run) if (rd/'run_state.json').exists() else None
        preserved={}
        if state is not None and state.nodes:
            if any(getattr(row,'status',None) not in {'FAILED','BLOCKED','PENDING','SUCCEEDED'} for row in state.nodes.values()):
                raise ValueError('source revision requires pre-materialization state; successful or unresolved business work needs a qualified successor')
            from cgkn.runtime.node_authority import ExecutionAuthority
            from cgkn.adapters.veriarbor.component_package import ComponentPackages
            authority=ExecutionAuthority(store,project,run);packages=ComponentPackages(store,project,run)
            with authority._lock():
                authority.assert_nodes_stable(set(state.nodes))
                for event in authority.events():
                    if event['event_type']=='NODE_PERMIT_ISSUED' and authority.permit(event['data']['permit_id']).status=='ACTIVE':
                        if (proof.get('isolate_abandoned_planning') is True
                                and event['node_id']=='__host_planning_root__'):
                            continue  # Must pass exact local isolation below, under its lock.
                        raise ValueError('source revision requires inactive Permits')
                for node,row in state.nodes.items():
                    if getattr(row,'status',None)!='SUCCEEDED':continue
                    result=store.load_result(project,run,node);receipt=authority.validate_execution_result(result)
                    artifacts=packages.committed_artifacts(receipt,authority,workspace=frozen['config']['inputs_and_workspace']['workspace'])
                    preserved[node]={'receipt_id':receipt.receipt_id,'artifacts':{k:v['sha256'] for k,v in artifacts.items()}}
            if preserved:
                if proof.get('preserved_candidates')!=preserved:raise ValueError('source revision requires exact receipt-qualified candidates')
                # Read the current acceptance through its evidence-applicability
                # view, not the raw historical checks. A prior VERIFIED PASS made
                # under an older checker version stays authentic but must not
                # satisfy the current checker's completion condition.
                saved=store.load_document(project,run,'goal_acceptance.json') or {}
                from cgkn.application.project_strategy import formal_requirements
                from cgkn.runtime.acceptance import open_goal_acceptance
                acceptance=open_goal_acceptance(store,project,run,formal_requirements(frozen['config']),saved.get('checker_bindings'))
                acceptance.execution_contracts=lambda:frozen['config']['completion'].get('executions',[])
                if any(g.get('verdict')=='VERIFIED' for g in acceptance.view(reload=False).get('goals',[])):
                    raise ValueError('source revision needs explicit observation applicability migration for prior PASS')
        for attempt in (rd/'attempts').glob('*/*.json'):
            saved=read(attempt)
            if saved.get('status')=='SUCCEEDED' and not preserved:
                raise ValueError('source revision cannot treat successful execution history as unmaterialized')
            if (saved.get('error') or {}).get('details',{}).get('outcome_unknown'):
                if not verified_not_applied_history(store,project,run,saved):
                    raise ValueError('source revision requires original UNKNOWN effects reconciliation')
        area=frozen['config'].get('inputs_and_workspace',{})
        workspace=Path(area.get('workspace','')).resolve()
        if not area.get('workspace') or not workspace.is_dir():raise ValueError('source revision requires explicit unmaterialized workspace')
        provenance=read(rd/'seed-provenance.json') if (rd/'seed-provenance.json').is_file() else None
        initial_authority=read(rd/'goal-config.json')['config']['resource_and_effect_limits'].get('authorization_reference')
        if provenance and provenance.get('authorization_reference') not in {initial_authority,frozen['config']['resource_and_effect_limits']['authorization_reference']}:
            raise ValueError('source revision seed authorization mismatch')
        if not preserved:
            validate_source_revision_workspace(workspace,area.get('inputs',[]),
                current['config'].get('seed_artifacts',[]),provenance,committed_config=current['config'])
        else:
            for entry in area.get('inputs',[]):
                if hash_file(workspace/'inputs'/entry['name'])!=entry['sha256']:raise ValueError('source revision input identity mismatch')
        ledger_path=Path(frozen['config'].get('budget_ledger',rd.parents[2]/'provider-budget.json'))
        if not ledger_path.is_file() or hash_file(ledger_path)!=proof.get('ledger_sha256'):
            raise ValueError('source revision requires exact preserved budget ledger')
        ledger=read(ledger_path)
        unsettled=[row for row in ledger.get('calls',[]) if row.get('status') not in {'SUCCEEDED','FAILED','CANCELLED_BEFORE_SEND'}
               and (not row.get('case_id') or not row.get('run_id') or
                    (row['case_id']==project and row['run_id']==run))]
        if proof.get('preserved_unknown_call_ids') is not None:
            ids=proof['preserved_unknown_call_ids']
            if (not isinstance(ids,list) or len(ids)!=len(set(ids))
                or set(ids)!={row['call_id'] for row in unsettled}
                or not all(revoked_planning_unknown(store,project,run,row) or reconciled_generation_unknown(store,project,run,row) for row in unsettled)):
                raise ValueError('SOURCE_REVISION_UNKNOWN_LOCAL_FENCE_NOT_PROVEN')
            # Exact ledger hash already checked above. Keep every UNKNOWN row and
            # reservation; only acknowledge previously revoked local applicability.
            unsettled=[]
        isolate_cold=proof.get('isolate_abandoned_initial_planning') is True
        isolate_existing=proof.get('isolate_abandoned_planning') is True
        if isolate_existing and not any(row["artifacts"] for row in preserved.values()):
            raise ValueError('source revision planning isolation requires receipt-qualified candidates')
        if unsettled and not (isolate_cold and len(unsettled)==1
                and unsettled[0].get('status')=='INTERRUPTED_UNKNOWN'
                and unsettled[0].get('case_id')==project and unsettled[0].get('run_id')==run
                and not preserved and state is None):
            raise ValueError('source revision requires this project/run Provider attempts to be settled; preserve UNKNOWN')
        revision=identity(frozen)
        store.immutable_json(rd/'goal-config-revisions'/(revision+'.json'),frozen)
        # Source revisions select the same committed configuration pointer as
        # requirement changes; no stale pointer may shadow the accepted source.
        from cgkn.runtime.node_authority import ExecutionAuthority
        authority=ExecutionAuthority(store,project,run)
        isolation=None
        with authority._lock():
            if isolate_existing:
                if hash_file(ledger_path)!=proof['ledger_sha256']:
                    raise ValueError('source revision ledger changed before local isolation')
                isolation=authority._isolate_interrupted_proposal_locked(ledger_path=ledger_path,
                    candidates={node:row for node,row in preserved.items() if row['artifacts']},
                    authority_reference=proof['authority_reference'])
            if isolate_cold and unsettled:
                if hash_file(ledger_path)!=proof['ledger_sha256']:
                    raise ValueError('source revision ledger changed before local isolation')
                isolation=authority._isolate_interrupted_proposal_locked(ledger_path=ledger_path,
                    candidates={},authority_reference=proof['authority_reference'],cold_start=True)
                if isolation is None:
                    # Later authorized source revisions may reuse this exact
                    # local fence. They never re-settle the remote UNKNOWN.
                    tree=authority.committed_tree();view=authority.node_view('__host_planning_root__')
                    fences=[e for e in authority.events() if e['event_type']=='NODE_PERMIT_REVOKED'
                        and e['data'].get('reason')=='LOCAL_PROPOSAL_APPLICATION_ISOLATED'
                        and e['data'].get('permit_id')==view.get('permit_id')]
                    candidate=fences[-1]['data'].get('proof',{}) if fences else {}
                    if (view.get('permit_status')=='REVOKED' and candidate.get('cold_start_no_business_nodes') is True
                            and tree and {n['id'] for n in tree['tree']['nodes']}=={'__host_planning_root__'}
                            and tree['tree_version']==candidate.get('tree_commit')
                            and candidate.get('ledger',{}).get('call_id')==unsettled[0]['call_id']
                            and candidate.get('ledger',{}).get('path')==str(ledger_path)
                            and candidate.get('upstream')=='UNKNOWN_UNCHANGED'
                            and candidate.get('resource_reservation')=='UNCHANGED'
                            and all(Path(candidate[k]['path']).is_file() and hash_file(candidate[k]['path'])==candidate[k]['sha256']
                                    for k in ('request','error'))):
                        isolation=candidate
                if not isolation or isolation['ledger']['call_id']!=unsettled[0]['call_id']:
                    raise ValueError('source revision exact initial planning isolation required')
            committed=authority.committed_tree()
            if committed:
                authority.assert_nodes_stable({n['id'] for n in committed['tree']['nodes']})
            if preserved:
                authority.assert_nodes_stable(set(state.nodes))
                for node,expected in preserved.items():
                    receipt=authority.validate_execution_result(store.load_result(project,run,node))
                    actual=packages.committed_artifacts(receipt,authority,workspace=workspace)
                    if receipt.receipt_id!=expected['receipt_id'] or {k:v['sha256'] for k,v in actual.items()}!=expected['artifacts']:
                        raise ValueError('source revision candidate changed before commit')
            saved=store.load_document(project,run,'goal_acceptance.json')
            if saved is not None:
                saved['configuration_commit']={'identity':revision,'parent_identity':identity(current),'operation':'revise-sources'}
                store.save_document(project,run,'goal_acceptance.json',saved)
        store.append_event(EventRecord('source-revision-'+revision,project,run,'GOAL_FRAMEWORK_REVISED',
            data={'identity':revision,'parent_identity':identity(current),'authority_reference':proof['authority_reference'],
                  'reason':proof['reason'],'changes':changes,'ledger_sha256':proof['ledger_sha256'],
                  'preserved_candidates':preserved,
                  'initial_planning_isolation':isolation,
                  'evidence_applicability':'Only authenticated candidate receipts retained; no business PASS inherited across source change; failures and costs retained'}))
        return
    if command in {'revise','extend'}:
        from cgkn.application.project_strategy import register_requirement_change
        return register_requirement_change(store,rd,frozen,command)
    if frozen!=current:raise ValueError('frozen config/source changed; use an authorized requirement change')


def start_prerequisites(config, *, local):
    area=config['inputs_and_workspace']
    workspace=Path(area['workspace'])
    runroot=Path(config['run_root'])
    mode=area.get('workspace_mode','new')
    reasons=[]
    if mode not in ('new','existing'):
        reasons.append('workspace_mode must be new or existing')
    if runroot.exists() or runroot.is_symlink():
        reasons.append('RUN_ROOT_EXISTS: start requires a fresh run_root; use status or resume for an existing Run')
    if mode=='existing':
        if not local:
            reasons.append('EXISTING_WORKSPACE_LOCAL_ONLY: use start --local')
        if not workspace.is_dir() or workspace.is_symlink() or getattr(workspace,'is_junction',lambda:False)():
            reasons.append('EXISTING_WORKSPACE_REQUIRED: workspace must be an existing directory')
        inputs=workspace/'inputs'
        if (inputs.is_symlink() or getattr(inputs,'is_junction',lambda:False)()
                or (inputs.exists() and (area['inputs'] or not inputs.is_dir()))):
            reasons.append('INPUT_DESTINATION_EXISTS: keep existing inputs or use a fresh workspace for managed input copies')
        if config.get('seed_artifacts'):
            reasons.append('SEEDS_REQUIRE_NEW_WORKSPACE: existing adoption retains files in place')
    elif workspace.exists() or workspace.is_symlink():
        reasons.append('WORKSPACE_EXISTS: choose workspace_mode=existing for local adoption, or a fresh seeded workspace')
    return reasons


def preflight(config, *, local=False, starting=True):
    from cgkn.application.goal_driven import relative_files
    limits=config['resource_and_effect_limits'];reasons=[]
    from cgkn.application.project_strategy import checker_input_protocol,working_strategy,evolution_request,objective_weights
    from cgkn.state.goal_config import scoped_checker_specs
    scoped_checkers = []
    try:
        working_strategy(config);evolution_request(config,1);objective_weights(config)
        checker_input_protocol(config['completion'])
        scoped_checkers = scoped_checker_specs(config)
        if 'python_test_subjects' in config.get('completion',{}):
            from cgkn.application.goal_driven import validate_python_test_subjects
            validate_python_test_subjects(config)
    except ValueError as exc:reasons.append(str(exc))
    required=['authorization_reference','billing_mode','currency','pricing_reference','max_api_calls',
              'max_input_tokens','max_output_tokens','max_estimated_cost','input_cost_per_million','output_cost_per_million',
              'max_seconds','max_planning_decisions','max_calls_per_leaf','models','allowed_egress']
    if local:
        required=['authorization_reference','max_seconds','max_planning_decisions','max_calls_per_leaf']
    reasons += ['missing '+k for k in required if limits.get(k) is None or limits.get(k)=='']
    if limits.get('billing_mode') not in {None,'api_estimated_with_frozen_upper_rates'}:reasons.append('billing channel not supported by this adapter')
    provider_counters = {'max_api_calls', 'max_input_tokens', 'max_output_tokens'}
    for name in ['max_api_calls','max_input_tokens','max_output_tokens','max_seconds','max_planning_decisions','max_calls_per_leaf']:
        minimum = 0 if local and name in provider_counters else 1
        if limits.get(name) is not None and (type(limits[name]) is not int or limits[name]<minimum):reasons.append('invalid '+name)
    for name in ['max_estimated_cost','input_cost_per_million','output_cost_per_million']:
        if limits.get(name) is not None and (type(limits[name]) not in {float,int} or not math.isfinite(limits[name]) or limits[name]<0):reasons.append('invalid '+name)
    egress = limits.get('allowed_egress')
    if egress is not None and (not isinstance(egress,list) or (not local and not egress) or any(not isinstance(x,str) or not x.strip() for x in egress)):
        reasons.append('explicit allowed egress data scope required')
    if not isinstance(config.get('requirements'),dict) or not config['requirements']:reasons.append('observable requirements missing')
    else:
        from cgkn.application.project_strategy import formal_requirements
        try:
            formal_requirements(config)
        except (ValueError,TypeError,KeyError) as exc:
            reasons.append('invalid requirements: '+str(exc))
    checker_args=config['completion'].get('checker_args',[])
    if not isinstance(checker_args,list) or any(not isinstance(x,str) for x in checker_args):reasons.append('checker_args must be an explicit string list')
    checker=Path(config['completion']['checker_path'])
    if not checker.is_file() or hash_file(checker)!=config['completion']['checker_sha256']:reasons.append('checker identity mismatch')
    for source,digest in config['completion'].get('checker_sources',{}).items():
        if not Path(source).is_file() or hash_file(source)!=digest:reasons.append('checker supporting source identity mismatch: '+source)
    if starting:
        from cgkn.application.goal_driven import checker_source_mismatches
        for scoped in scoped_checkers:
            for source in checker_source_mismatches(config,completion=scoped):
                reasons.append('scoped checker source identity mismatch: '+source)
    area=config['inputs_and_workspace'];workspace=Path(area['workspace']).resolve();runroot=Path(config['run_root']).resolve()
    if workspace==runroot or workspace.is_relative_to(runroot) or runroot.is_relative_to(workspace):reasons.append('separate product workspace and Host store required')
    if starting:
        reasons.extend(start_prerequisites(config,local=local))
    input_names=set()
    for item in area['inputs']:
        p=Path(item['path']).resolve()
        if not p.is_file() or p.is_symlink() or hash_file(p)!=item['sha256']:reasons.append('input identity mismatch: '+str(p))
        if p==workspace or p.is_relative_to(workspace) or p.is_relative_to(runroot):reasons.append('source input must be outside writable areas')
        if Path(item['name']).name!=item['name'] or ':' in item['name']:reasons.append('input copy name must be a plain filename')
        name=os.path.normcase(item['name'])
        if name in input_names:reasons.append('duplicate input copy name: '+item['name'])
        input_names.add(name)
    reasons+=validate_seed_artifacts(config)
    for row in config.get('seed_artifacts',[]) or []:
        source=Path(row.get('source','')).resolve()
        if source.is_relative_to(workspace) or source.is_relative_to(runroot):
            reasons.append('seed source must be outside writable areas: '+str(row.get('destination')))
    if not local:
        for role in ('planner','worker'):
            model=limits.get('models',{}).get(role,{})
            if model.get('model') not in {'qwen','deepseek','grok'} or not model.get('model_id'):reasons.append('concrete authorized '+role+' route missing')
    return {'status':'BLOCKED_AUTHORIZATION_OR_CONFIG' if reasons else 'CONFIGURED_NOT_QUALIFIED',
            'reasons':reasons,'provider_contacted':False,'cost_basis':'estimate with configured upper rates, not supplier invoice',
            'scope':'one finite product goal; no A/B, no long-run campaign'}

def current_acceptance_view(store, config, workspace, *, authority=None, checker_mismatches=None):
    saved=store.load_document(config['project_id'],config['run_id'],'goal_acceptance.json')
    if saved is None:return None
    from cgkn.runtime.acceptance import open_goal_acceptance
    from cgkn.application.project_strategy import formal_requirements
    from cgkn.application.goal_driven import checker_source_mismatches, subject_identities
    from cgkn.state.goal_config import goal_checker
    acceptance=open_goal_acceptance(store,config['project_id'],config['run_id'],formal_requirements(config),saved['checker_bindings'],authority=authority)
    acceptance.execution_contracts=lambda:config['completion'].get('executions',[])
    names=set(acceptance.data['subjects'])|set(acceptance.execution_subject_refs())
    acceptance.data['subjects'].update(subject_identities(workspace,names))
    if checker_mismatches is None:
        checker_mismatches=checker_source_mismatches(config)
    scoped_mismatches = {}
    if config['completion'].get('scoped_checkers'):
        def checker_applicable(goal):
            effective,version = goal_checker(config,goal)
            paths = checker_source_mismatches(config,completion=effective)
            if paths:
                scoped_mismatches[goal['id']] = paths
            return not paths and version == goal.get('checker_version')
        acceptance.checker_applicable = checker_applicable
    elif checker_mismatches:
        # Projected validity only. The immutable checks remain available as
        # historical evidence and can be re-observed after authorized repair.
        acceptance.data['checks'] = []
    view=acceptance.view(reload=False)
    if scoped_mismatches:
        view['checker_source_mismatches_by_goal']=scoped_mismatches
    elif checker_mismatches and not config['completion'].get('scoped_checkers'):
        view['checker_source_mismatches']=checker_mismatches
    return view


def project_agent_status(store, directory, selected, *, focus=()):
    """Project state for one external Agent turn, sourced from existing authorities."""
    from cgkn.runtime.node_authority import ExecutionAuthority
    from cgkn.state import StateStoreError
    config=selected['config'];project=config['project_id'];origin=config['run_id']
    head=store.project_head(project)
    run=head['run_id'] if head else store.active_campaign_run(project,origin)
    if head:
        directory=store.run_dir(project,run)
        selected=current_goal_config(store,directory)
        config=selected['config']
    elif run!=origin:
        if store.execution_lineage(project,run)[0]!=origin:
            raise StateStoreError('PROJECT_CAMPAIGN_ORIGIN_MISMATCH')
        directory=store.run_dir(project,run)
        config={**config,'run_id':run}
    workspace=Path(config['inputs_and_workspace']['workspace']).resolve()
    authority=ExecutionAuthority(store,project,run)
    with authority.read_snapshot():
        return _project_agent_projection(store, directory, selected, config, head, origin, authority, workspace,
                                         focus=focus)


def _project_agent_projection(store, directory, selected, config, head, origin, authority, workspace, *, focus=()):
    from cgkn.agent.project_loop import ProjectSession
    from cgkn.application.goal_driven import EXECUTOR_INTERFACES, PROJECT_AGENT_USAGE, checker_source_mismatches, subject_identities
    from cgkn.application.project_strategy import objective_priorities, project_intent_constraints
    from cgkn.adapters.veriarbor.component_package import ComponentPackages
    from cgkn.state import StateStoreError
    from cgkn.state.task_feedback import TaskFeedback
    from cgkn.state.acceptance import identity
    from cgkn.state.goal_config import goal_checker
    project, run = authority.project_id, authority.run_id
    packages=ComponentPackages(store,project,run)
    committed=authority.committed_tree()
    tree=committed['tree'] if committed else {'goal':config['root_goal'],'nodes':[]}
    saved_acceptance=store.load_document(project,run,'goal_acceptance.json') or {}
    plans=saved_acceptance.get('plans',[])
    plan = plans[-1] if plans else None
    goals_by_id = {goal['id']:goal for goal in plan['goals']} if plan else {}
    state=store.load_run(project,run) if (directory/'run_state.json').is_file() else None
    archived = state.archived_nodes if state else {}
    selection = None
    if focus:
        from cgkn.application.agent_context import (feedback_nodes, related_requirements,
                                                    scoped_agent_context, select_scope)
        selection = select_scope(tree, plan, focus, archived=archived)
        local_results = selection[0] | selection[1]
        local_feedback = feedback_nodes(selection, focus)
        local_requirements = related_requirements(tree, plan, selection, focus)
    try:
        base=ProjectSession.proposal_base_from_authority(authority,configuration_bound=True) if head or run==origin else None
    except ValueError as exc:
        if str(exc)!='NO_COMMITTED_PROPOSAL_BASE':raise
        base=None
    results={}
    checker_mismatches=checker_source_mismatches(config)
    checker_sources=config['completion'].get('checker_sources',{})
    inherited=(store.succession(project,run) or {}).get('results',{})
    for node in tree['nodes']:
        if selection is not None and node['id'] not in local_results:
            continue
        node_state=state.nodes.get(node['id']) if state else None
        path=directory/'node_results'/(node['id']+'.json')
        if path.is_file():
            reference=store.evidence_reference(path)
        elif node_state and node_state.latest_result_ref and node['id'] in inherited:
            reference=inherited[node['id']]['attempt']
        else:
            if node_state:results[node['id']]={'execution_state':node_state.status}
            continue
        result=store.load_result(project,run,node['id'])
        row={'status':result.status.value,'attempt_id':result.attempt_id,
             'execution_state':node_state.status if node_state else None,
             'error':result.error.as_dict() if result.error else None,'ref':reference}
        if result.run_id!=run:
            row['origin_run_id']=result.run_id
            if not result.succeeded:
                authority.validate_failed_execution(result)
        if result.succeeded:
            try:
                if node_state is None or node_state.status!='SUCCEEDED':
                    raise ValueError('historical result: node is not currently successful')
                receipt=authority.validate_execution_result(result)
                contract=node['config'].get('leaf_contract',{})
                if contract.get('checker_ref')=='observations':
                    if result.executor_ref=='goal.acceptance@1':
                        check = result.outputs.get('goal_check', {})
                        goal = goals_by_id.get(check.get('goal_id'))
                        effective,version = goal_checker(config,goal) if goal else (config['completion'],None)
                        mismatches = (checker_mismatches if effective is config['completion']
                                      else checker_source_mismatches(config,completion=effective))
                        if mismatches:
                            raise ValueError('current checker sources differ from the authorized identity')
                        if config['completion'].get('scoped_checkers') and version is not None and check.get('checker_version') != version:
                            raise ValueError('historical result: current checker identity differs from the receipt')
                    observed=result.as_dict()['metadata']['deliverable_check']['subjects']
                    if subject_identities(workspace,contract['target_scope'],checker_sources=checker_sources)!=observed:
                        raise ValueError('current observation subjects differ from the receipt')
                artifacts=packages.committed_artifacts(receipt,authority,workspace=workspace)
            except (ValueError,OSError,StateStoreError) as exc:
                row['receipt_validation_error']=str(exc)
            else:
                row.update(receipt_id=receipt.receipt_id,
                           committed_artifacts={name:item['sha256'] for name,item in artifacts.items()})
        results[node['id']]=row
    ledger=Path(config.get('budget_ledger',directory.parents[2]/'provider-budget.json'))
    budget=read(ledger) if ledger.is_file() else None
    skills=[]
    if config.get('skill_sources') or (directory/'skills').is_dir():
        from cgkn.adapters.veriarbor.skill_authority import lifecycle_for_run
        skills=[row for row in lifecycle_for_run(config,store,authority).registry.index()
                if row['scope']=='SHARED' or row['project_id']==project]
    acceptance = current_acceptance_view(store,config,workspace,authority=authority,checker_mismatches=checker_mismatches)
    priorities = objective_priorities(config, acceptance) if acceptance else {}
    feedback_store = TaskFeedback(store, project, run, authority=authority)
    feedback = (feedback_store.context(node_ids=local_feedback, navigation=True)
                if selection is not None else feedback_store.context())
    links = [row for row in config.get('context_documents', []) if row.get('feedback_link') is True]
    if selection is not None:
        from cgkn.protocol.adaptive_context import ContextPacker
        links = [row for row in links if ContextPacker.matches_audience(row, local_feedback, local_requirements)]
    if links:
        from cgkn.protocol.adaptive_context import ContextPacker
        diagnostics = []
        try:
            documents = ContextPacker.documents(workspace, links, role='agent')
        except (ValueError, KeyError, TypeError, OSError) as exc:
            diagnostics.append({'reason': str(exc)})
        else:
            diagnostics.extend({'path': row['path'], 'reason': row['reason']} for row in documents['audit']
                               if row['reason'] not in {'SELECTED', 'IRRELEVANT_ROLE', 'DUPLICATE_CONTENT'})
            linked = feedback_store.linked_context(documents['materials'], links, diagnostics=diagnostics,
                                                   navigation=selection is not None)
            if linked:
                feedback['linked_task_feedback'] = linked
        if diagnostics:
            feedback['link_diagnostics'] = diagnostics
    if priorities:
        feedback['objective_gaps'] = TaskFeedback.objective_gaps(acceptance, priorities['requirement_priorities'])
    invocations = config['completion'].get('executions', [])
    if selection is not None:
        from cgkn.executors.local import public_invocation_contract
        invocations = [public_invocation_contract(row) for row in invocations if row['id'] in selection[0]]
    else:
        invocations = [{key: value for key, value in row.items() if key != 'input_content'} for row in invocations]
    view = {'active':False,'usage':PROJECT_AGENT_USAGE,'project_id':project,'run_id':run,
            **({'project_head':head['ref'],'project_revision_identity':identity(base)} if head else {}),
            **({'project_adoption_base': ProjectSession.proposal_base_from_authority(authority,configuration_bound=True)}
               if not head and run!=origin and (directory.parent/origin/'goal-config.json').is_file() else {}),
            **({'campaign_root_run_id':origin,
                'submission_instruction':'Continue through the configured Campaign entry.'} if not head and run!=origin else {}),
            'workspace':str(workspace),'store_root':str(store.root),
            'goal':config['root_goal'],'requirements':config['requirements'],
            'config_identity':identity(selected),'proposal_base':base,'tree':tree,
            'goal_plan':plan,
            'node_results':results,'current_acceptance':acceptance,
            **({'objective_priorities': priorities} if priorities else {}),
            'archived_nodes':archived,
            'feedback':feedback,'skill_index':skills,
            'component_candidates':packages.catalog(config.get('reuse_context',{})),
            'executor_interfaces':EXECUTOR_INTERFACES,
            'framework_source_binding':framework_source_binding(selected) if head else None,
            'declared_invocations':invocations,
            'resource_scope':{'configured':config['resource_and_effect_limits'],
                              'ledger_ref':str(ledger) if budget is not None else None,
                              'totals':budget.get('totals',{}) if budget is not None else {},
                              'execution_window':read(directory/'execution-window.json')
                                  if (directory/'execution-window.json').is_file() else None}}
    if selection is None:
        return view
    view['intent_constraints'] = project_intent_constraints(config, directory)
    return scoped_agent_context(view, focus, selection=selection, requirement_refs=local_requirements)


def framework_source_binding(selected):
    from cgkn.state.goal_config import framework_sources, same_core_sources, source_delta
    from cgkn.artifacts.evidence_identity import identity

    actual = framework_sources()
    change = source_delta(selected['sources'], actual['sources'])
    core_matches = same_core_sources(selected.get('core_sources', {}), actual['core_sources'])
    return {'frozen_identity': identity({key: selected.get(key, {}) for key in actual}),
            'runtime_identity': identity(actual), 'core_matches': core_matches,
            'host_changes': change,
            'versioned_successor': bool(change) and core_matches}


def compact_project_agent_status(view):
    """Derive a navigation view after the ordinary applicability checks."""
    if view.get('active'):
        return view

    def goal_summary(goal):
        row = {k:v for k,v in goal.items() if k not in {'acceptance','evidence'}}
        criterion = goal.get('acceptance')
        if isinstance(criterion, str):
            row['acceptance_excerpt'] = criterion[:240]
        evidence = goal.get('evidence')
        if isinstance(evidence, dict):
            row['evidence'] = {k:v for k,v in evidence.items() if k in {
                'node_id','attempt_id','receipt_hash','node_commit_receipt_id',
                'node_failure_receipt_id','condition_hash','verdict'}}
        return row

    def observation_summary(observation):
        return {k:v for k,v in observation.items() if k in {
            'receipt_hash','node_id','attempt_id','verdict','subjects','evidence_refs'}}

    result = dict(view)
    result['view'] = 'compact; status --agent-context returns full evidence and goal definitions'
    result['tree'] = {**view['tree'],'nodes':[
        {**node, 'config':{k:v for k,v in node['config'].items() if k in {
            'executor_ref','goal','requirement_refs','bindings','output_paths','package_identity',
            'acceptance_goal_id'}}} for node in view['tree']['nodes']]}
    if view['goal_plan']:
        result['goal_plan'] = {**view['goal_plan'],
            'goals':[goal_summary(g) for g in view['goal_plan']['goals']]}
    acceptance = view['current_acceptance']
    if acceptance:
        summary = {**acceptance,'goals':[goal_summary(g) for g in acceptance['goals']]}
        if 'requirement_observations' in acceptance:
            summary['requirement_observations'] = {
                ref:{key:observation_summary(row) for key,row in rows.items()}
                for ref,rows in acceptance['requirement_observations'].items()}
        result['current_acceptance'] = summary
    feedback = dict(view['feedback'])
    if 'items' in feedback:
        feedback['items'] = [
            {**row,
             'implementation_progress': {
                 k:v for k,v in row['implementation_progress'].items()
                 if k in {'verdict','observation_hash','regressions','suggested_actions'}
             }} if isinstance(row.get('implementation_progress'), dict) else row
            for row in feedback['items']]
    if 'objective_gaps' in feedback:
        feedback['objective_gaps'] = [
            {**gap,'observations':[observation_summary(row) for row in gap.get('observations', [])]}
            for gap in feedback['objective_gaps']]
    result['feedback'] = feedback
    return result


def main(argv=None):
    ap=argparse.ArgumentParser(prog='veriarbor');ap.add_argument('command',choices=['record','authorize-budget','observe','prepare','preflight','start','resume','extend','revise','revise-sources','status','stop','report','export-component','import-component','register-skill','export-skill','import-skill','requalify-skill'])
    ap.add_argument('--config',required=True,type=Path);ap.add_argument('--output',type=Path);ap.add_argument('--revision',type=Path);ap.add_argument('--feedback',type=Path);ap.add_argument('--package',type=Path);ap.add_argument('--skill',type=Path)
    ap.add_argument('--observation-entrypoint');ap.add_argument('--observation-checker',type=Path);ap.add_argument('--authority-reference')
    ap.add_argument('--agent-context',action='store_true',help='status: current project handoff and proposal base')
    ap.add_argument('--compact',action='store_true',help='status: navigation view of the same validated Agent context')
    ap.add_argument('--focus', action='append', default=[], metavar='KIND:ID',
                    help='scope to a node, goal, requirement, capability or archive (ordinary status also accepts work); repeat to expand')
    ap.add_argument('--brief', action='store_true', help='status: summarize a focused view; omit for exact details')
    ap.add_argument('--view', choices=('discover', 'use', 'research'),
                    help='ordinary status: navigation, callable interfaces or focused research')
    ap.add_argument('--resources', action='store_true', help='ordinary status: resolve resource references for the selected work and feedback')
    ap.add_argument('--since', type=Path, help='status: compare with the given full scoped snapshot')
    ap.add_argument('--evidence', nargs=2, metavar=('STORE_PATH', 'SHA256'),
                    help='status: read exact bytes of an original cited by the focused view')
    ap.add_argument('--workspace-evidence', action='append', metavar='RELATIVE_FILE',
                    help='ordinary status: calculate an evidence reference for each cited workspace file')
    ap.add_argument('--local',action='store_true',help='preflight/start: initialize for local Project Agent work without a Provider')
    ap.add_argument('--proposal',type=Path,help='resume: submit a local {base, proposal} packet, including bounded Port rebind or optional branch retirement')
    ap.add_argument('--source',help='record the actual author/source of a prepared proposal')
    project_run=ap.add_mutually_exclusive_group()
    project_run.add_argument('--adopt-project',action='store_true',help='select the explicitly approved current Run as the project source')
    project_run.add_argument('--next-run',help='open a fresh local Run from the exact approved current project revision')
    ap.add_argument('--audit', action='store_true', help='use the explicit formal audit workflow')
    ap.add_argument('--full', action='store_true', help='read complete current project context')
    ap.add_argument('--record', type=Path, help='JSON project record for record or register-skill')
    ap.add_argument('--role-inbox', choices=('sunshine', 'capability', 'worm'),
                    help='ordinary status: public messages affecting the selected role')
    ap.add_argument('--role-observed', type=Path,
                    help='ordinary role status: an exact observation receipt to suppress acknowledged messages')
    args=ap.parse_args(argv)
    audit = (args.audit or args.proposal or args.feedback or args.revision
             or args.adopt_project or args.next_run or args.command not in
             {'prepare', 'preflight', 'start', 'resume', 'status', 'report', 'record', 'register-skill'})
    if args.workspace_evidence and audit:
        ap.error('--workspace-evidence requires ordinary status')
    if not audit:
        from cgkn.application.agent_context import project_agent_command
        return project_agent_command(args, ap)
    if args.role_inbox or args.role_observed:
        ap.error('--role-inbox and --role-observed require ordinary status')
    if args.resources or args.view:
        ap.error('--resources and --view require ordinary status')
    if args.full or args.record or args.command == 'record':
        ap.error('--full, --record and record are for ordinary project work')
    if args.agent_context and args.command!='status':ap.error('--agent-context requires status')
    if args.compact and not args.agent_context:ap.error('--compact requires status --agent-context')
    if args.brief and not args.focus:ap.error('--brief requires --focus')
    if (args.focus and (not args.agent_context or args.compact)
            or (args.since or args.evidence) and not args.focus or (args.since and args.evidence)):
        ap.error('--focus requires status --agent-context without --compact; use at most one of --since or --evidence')
    if args.local and args.command not in {'prepare','preflight','start'}:ap.error('--local requires preflight or start')
    if bool(args.source)!=bool(args.proposal) or (args.proposal and (args.command!='resume' or args.feedback)):
        ap.error('--proposal and --source require resume without --feedback')
    submission=read(args.proposal) if args.proposal else None
    if args.proposal and (not isinstance(submission,dict) or set(submission)!={'base','proposal'}
            or not isinstance(submission['base'],dict) or 'configuration_identity' not in submission['base']
            or not isinstance(submission['proposal'],dict)):
        ap.error('--proposal needs {base, proposal} from current status and a prepared proposal')
    local=args.local or submission is not None
    if args.feedback and args.command!='resume':raise ValueError('--feedback requires explicit resume')
    feedback=read(args.feedback) if args.feedback else None
    if feedback is not None and (not isinstance(feedback,dict) or set(feedback)!={'redecision'}):raise ValueError('resume feedback requires explicit redecision evidence')
    from cgkn.state.goal_config import read_goal_config_file
    config=read_goal_config_file(args.config);runroot=Path(config['run_root']).resolve();workspace=Path(config['inputs_and_workspace']['workspace']).resolve()
    if args.adopt_project or args.next_run:
        if args.command!='start' or not args.local or not args.authority_reference or not runroot.is_dir():
            ap.error('project adoption and continuation require start --local and an existing --authority-reference')
        output=args.output
        if output and (output.exists() or not output.parent.is_dir()):
            raise ValueError('project Run config output requires a new file in an existing directory')
        from cgkn.state import FileRunStore
        from cgkn.agent.project_loop import ProjectSession
        store=FileRunStore(runroot/'store');project=config['project_id'];source=config['run_id']
        authorization=Path(args.authority_reference)
        permit=read(authorization)
        if args.next_run:
            source=permit['source_run_id']
        elif not store.project_head(project):
            source=store.active_campaign_run(project,source)
        result=ProjectSession.open_project_run(store,project,source,args.next_run or source,
                                               permit['base'],authorization)
        if output:
            selected=current_goal_config(store,store.run_dir(project,result['run_id']))
            with output.open('x',encoding='utf-8') as handle:
                json.dump(selected['config'],handle,ensure_ascii=False,indent=2)
        print(json.dumps({'status':'PROJECT_RUN_OPEN','provider_dispatched':False,**result},ensure_ascii=False))
        return 0
    if args.command=='authorize-budget':
        if not args.authority_reference:raise ValueError('explicit stage authorization file required')
        from cgkn.providers.budget import authorize_increment
        row=authorize_increment(config['budget_ledger'],args.authority_reference)
        print(json.dumps(row,ensure_ascii=False));return 0
    if args.command=='observe':
        if not args.observation_checker or not args.authority_reference:raise ValueError('observe requires checker and explicit authority reference')
        from cgkn.state import FileRunStore
        from cgkn.application.project_strategy import revise_local_observation
        from cgkn.application.goal_driven import build_session
        from cgkn.orchestration import CapabilityTree
        store=FileRunStore(runroot/'store');project=config['project_id'];run=config['run_id']
        store.require_standalone_run(project,run)
        frozen=revise_local_observation(store,project,run,checker_path=args.observation_checker,authority_reference=args.authority_reference,entrypoint=args.observation_entrypoint)
        config=frozen['config'];session,_=build_session(config,runroot,None)
        tree=CapabilityTree.from_dict(session.runner._authority(project,run).committed_tree()['tree'])
        checks=[n for n in tree.nodes if n.config.get('executor_ref')=='goal.acceptance@1' and n.config.get('acceptance_goal_id','root')=='root']
        if len(checks)!=1:raise ValueError('observe needs one existing Root checker; submit an explicit proposal to select/create it')
        proposal={'summary':'Current independent local observation','reason':args.authority_reference,
            'edits':[{'operation':'retry_node','node_id':checks[0].id,'payload':{}}],
            'decision_audit':{'requirement_refs':list(config['requirements']),'expected_outcome':'Observe qualified candidate; no Provider or business Worker'}}
        result=session.submit_proposal(project_id=project,run_id=run,goal=config['root_goal'],proposal=proposal,
            source=args.authority_reference,base=session.proposal_base(project,run)).as_dict()
        store.immutable_json(store.run_dir(project,run)/('local-observation-invocation-'+str(time.time_ns())+'.json'),result)
        print(json.dumps(result,ensure_ascii=False));return 0 if result['status']=='GOALS_VERIFIED' else 3
    if args.command in {'register-skill','export-skill','import-skill','requalify-skill'}:
        if not args.skill:raise ValueError('--skill JSON manifest or envelope required')
        from cgkn.state import FileRunStore
        from cgkn.runtime.node_authority import ExecutionAuthority
        from cgkn.adapters.veriarbor.skill_authority import lifecycle_for_run
        from veriarbor.skills import SkillManifest
        store=FileRunStore(runroot/'store');authority=ExecutionAuthority(store,config['project_id'],config['run_id'])
        lifecycle=lifecycle_for_run(config,store,authority);row=read(args.skill)
        with store.exclusive_file(store.run_dir(config['project_id'],config['run_id'])/'session.lock'):
            if args.command=='export-skill':
                if not args.output:raise ValueError('--output required for portable Skill export')
                value=lifecycle.export(row['skill_id'],row['version'])
                with args.output.open('x',encoding='utf-8') as handle:json.dump(value,handle,ensure_ascii=False,indent=2)
            elif args.command=='import-skill':
                value=lifecycle.import_candidate(row,project_id=config['project_id'],allow_unverified=config.get('allow_unverified_skill_import',False)).as_dict()
            elif args.command=='register-skill':
                manifest,validations=lifecycle.candidate(SkillManifest(**row['manifest']),row['receipt_ids'])
                if manifest.scope!='PROJECT' or manifest.project_id!=config['project_id']:
                    raise ValueError('initial registration requires current project candidate')
                lifecycle.registry.register(manifest,validations);value=manifest.as_dict()
            else:
                value=lifecycle.requalify(row['skill_id'],row['version'],row['receipt_ids'],project_id=config['project_id']).as_dict()
        print(json.dumps(value,ensure_ascii=False));return 0
    if args.command in {'export-component','import-component'}:
        if not args.package:raise ValueError('--package JSON manifest required')
        from cgkn.state import FileRunStore
        from cgkn.runtime.node_authority import ExecutionAuthority
        from cgkn.adapters.veriarbor.component_package import ComponentPackages
        from veriarbor.block import Block
        store=FileRunStore(runroot/'store');packages=ComponentPackages(store,config['project_id'],config['run_id'])
        row=read(args.package)
        with store.exclusive_file(store.run_dir(config['project_id'],config['run_id'])/'session.lock'):
            if args.command=='export-component':
                authority=ExecutionAuthority(store,config['project_id'],config['run_id'])
                value=packages.export(block=Block.from_dict(row['block']),artifact_paths=row['artifact_paths'],
                    receipt_id=row['receipt_id'],authority=authority,entrypoint=row['entrypoint'],
                    dependencies=row['dependencies'],applicability=row['applicability'],invocation=row.get('invocation'))
                if not args.output:raise ValueError('--output required for portable export')
                with args.output.open('x',encoding='utf-8') as handle:json.dump(value,handle,ensure_ascii=False,indent=2)
            else:
                value=packages.import_candidate(row,context=config.get('reuse_context',{}),dependencies=row['dependencies'])
        print(json.dumps(value,ensure_ascii=False));return 0
    if args.command in {'resume','status','report','prepare','preflight'} and (runroot/'store'/config['project_id']/config['run_id']/'goal-config.json').is_file():
        from cgkn.state import FileRunStore
        selector_store=FileRunStore(runroot/'store')
        project=config['project_id']
        head=selector_store.project_head(project) if submission is not None else None
        selected=head['run_id'] if head else config['run_id']
        config=current_goal_config(selector_store,selector_store.run_dir(project,selected))['config']
        workspace=Path(config['inputs_and_workspace']['workspace']).resolve()
    if args.command in {'prepare','preflight'}:
        from cgkn.state.acceptance import identity
        value=preflight(config,local=local,starting=args.command=='preflight' or 'selector_store' not in locals());value['config_identity']=identity(current_goal_config(selector_store,selector_store.run_dir(config['project_id'],config['run_id']))) if 'selector_store' in locals() else identity(config)
        print(json.dumps(value,ensure_ascii=False));return 0 if not value['reasons'] else 2
    if args.command in {'status','report','stop'}:
        if not runroot.is_dir():raise ValueError('run has not started')
        if args.command=='stop':
            with (runroot/'stop.request').open('a',encoding='utf-8') as f:f.write('operator stop\n')
            print(json.dumps({'status':'STOP_REQUESTED','remote_stop_confirmed':False}));return 0
        from cgkn.state import FileRunStore,StateStoreError
        store=FileRunStore(runroot/'store');rd=store.run_dir(config['project_id'],config['run_id']);active=False
        if args.agent_context:
            locked=False
            try:
                with (store.exclusive_file(store.project_dir(config['project_id'])/'session.lock'),
                        store.exclusive_file(rd/'session.lock')):
                    locked=True
                    value=project_agent_status(store,rd,current_goal_config(store,rd),focus=args.focus)
            except StateStoreError:
                if locked:raise
                value={'active':True,'proposal_base':None,'instruction':'Wait for the current Session owner, then query again.'}
            if args.compact:
                value = compact_project_agent_status(value)
            if args.focus:
                from cgkn.application.agent_context import brief_agent_context, context_delta, context_evidence
                if args.evidence and value.get('active'):
                    raise StateStoreError('CONTEXT_EVIDENCE_STATUS_BUSY')
                if not value.get('active'):
                    if args.brief:
                        value = brief_agent_context(value)
                    if args.since:
                        value = context_delta(value, args.since)
                    if args.evidence:
                        content = context_evidence(store, value, dict(zip(('path', 'sha256'), args.evidence)))
                        if args.output:
                            with args.output.open('xb') as target:
                                target.write(content)
                        else:
                            sys.stdout.buffer.write(content)
                        return 0
                if args.output:
                    with args.output.open('x', encoding='utf-8') as target:
                        json.dump(value, target, ensure_ascii=False)
                        target.write('\n')
                    return 0
            print(json.dumps(value,ensure_ascii=False));return 0
        try:
            with store.exclusive_file(rd/'session.lock'):pass
        except StateStoreError:active=True
        value={'active':active,'run_root':str(runroot),'results':[read(p) for p in sorted(rd.glob('invocation-*.json'))],
               'run_state':read(rd/'run_state.json') if (rd/'run_state.json').exists() else None}
        from cgkn.state.acceptance import identity
        selected=current_goal_config(store,rd)
        value['config_identity']=identity(selected)
        acceptance=current_acceptance_view(store,selected['config'],workspace)
        if acceptance is not None:value['current_acceptance']=acceptance
        if args.command=='report':
            if args.output is None:raise ValueError('--output required')
            with args.output.open('x',encoding='utf-8') as f:json.dump(value,f,ensure_ascii=False,indent=2)
        else:print(json.dumps(value,ensure_ascii=False))
        return 0
    if args.command not in {'revise','extend','revise-sources'}:
        check=preflight(config,local=local,starting=args.command=='start')
        if check['reasons']:print(json.dumps(check,ensure_ascii=False));return 2
    # Live setup is reachable only after the operator supplies this project's
    # explicit scope. An account login or old global budget is never imported.
    from cgkn.state import FileRunStore
    if args.command=='start':
        if config['inputs_and_workspace'].get('workspace_mode','new')=='new':
            workspace.mkdir(parents=True)
        runroot.mkdir(parents=True)
    store=FileRunStore(runroot/'store');rd=store.run_dir(config['project_id'],config['run_id'])
    with store.exclusive_file(rd/'application.lock'):
        managed=store.project_head(config['project_id'])
        store.require_standalone_run(config['project_id'],config['run_id'])
        if managed and not local and args.command in ('start','resume'):
            raise ValueError('PROJECT_LOCAL_RUN_REQUIRES_EXPLICIT_PROPOSAL')
        from cgkn.state.goal_config import framework_sources
        frozen={'config':config,'checker':hash_file(config['completion']['checker_path']),**framework_sources()}
        try:
            bind_goal_config(store,rd,frozen,args.command,read(args.revision) if args.revision else None)
        except ValueError as exc:
            if submission is not None:
                raise ProposalPreflightRejected(str(exc)) from exc
            raise
        if args.command=='revise-sources':
            from cgkn.state.acceptance import identity
            print(json.dumps({'status':'REQUIREMENT_REVISION_RECORDED' if args.command=='revise' else 'SOURCE_REVISION_RECORDED','provider_dispatched':False,'run_id':config['run_id'],'config_identity':identity(current_goal_config(store,rd))}));return 0
    if args.command in {'revise','extend'}:
        from cgkn.state import StateStoreError
        from cgkn.application.project_strategy import apply_pending_requirement_changes
        from cgkn.state.acceptance import identity
        phase='REGISTERED'
        try:
            with store.exclusive_file(rd/'session.lock'):
                store.require_standalone_run(config['project_id'],config['run_id'])
                apply_pending_requirement_changes(store,rd)
                phase='APPLIED' if current_goal_config(store,rd)==frozen else 'REJECTED'
        except StateStoreError:pass  # the original owner will consume the command
        print(json.dumps({'status':'REQUIREMENT_REVISION_RECORDED','phase':phase,'provider_dispatched':False,
            'run_id':config['run_id'],'config_identity':identity(current_goal_config(store,rd))}))
        return 0 if phase!='REJECTED' else 2
    if args.command=='start':
        import shutil
        inputs=workspace/'inputs'
        declared=config['inputs_and_workspace']['inputs']
        if declared or config['inputs_and_workspace'].get('workspace_mode','new')=='new':
            inputs.mkdir()
        for item in declared:
            with Path(item['path']).open('rb') as source, (inputs/item['name']).open('xb') as target:
                shutil.copyfileobj(source,target)
        seed_workspace(config,workspace,store,rd)
    else:
        for item in config['inputs_and_workspace']['inputs']:
            if hash_file(workspace/'inputs'/item['name'])!=item['sha256']:raise ValueError('READ_ONLY_INPUT_CHANGED')
        if not local and (runroot/'stop.request').exists():(runroot/'stop.request').rename(runroot/('stop-consumed-'+str(time.time_ns())))
    if local:
        from cgkn.application.goal_driven import build_session
        from cgkn.agent.project_loop import ProjectSession
        from cgkn.runtime.node_authority import ExecutionAuthority
        project=config['project_id'];run=config['run_id']
        with store.exclusive_file(rd/'session.lock'):
            store.require_standalone_run(project,run)
            if submission is not None:
                authority=ExecutionAuthority(store,project,run)
                if ProjectSession.proposal_base_from_authority(authority,configuration_bound=True)!=submission['base']:
                    raise ProposalPreflightRejected('STALE_PROPOSAL_BASE')
            session,_=build_session(config,runroot,None)
            if submission is not None and (runroot/'stop.request').exists():
                (runroot/'stop.request').rename(runroot/('stop-consumed-'+str(time.time_ns())))
        if submission is None:
            print(json.dumps({'status':'INITIALIZED','project_id':project,'run_id':run,
                              'provider_dispatched':False}));return 0
        class LocalCancel:
            def is_set(self):return (runroot/'stop.request').exists()
        result=session.submit_proposal(project_id=project,run_id=run,goal=config['root_goal'],
            proposal=submission['proposal'],source=args.source,base=submission['base'],cancel=LocalCancel()).as_dict()
        result['provider_dispatched']=False
        store.immutable_json(rd/('invocation-'+str(time.time_ns())+'.json'),result)
        print(json.dumps(result,ensure_ascii=False));return 0 if result['status'] in {'GOALS_VERIFIED','GOAL_PLAN_COMMITTED'} else 3
    limits=config['resource_and_effect_limits']
    deadline=execution_deadline(store,rd,limits['max_seconds'],resume=args.command!='start',
        inherited_window=config.get('inherited_execution_window'),
        stage_declaration=config['completion'].get('stage_execution_window'),
        extension=config['completion'].get('execution_window_extension'),
        extension_context={'project_id':config['project_id'],'run_id':config['run_id'],
            'authorization_reference':limits['authorization_reference'],
            'budget_ledger':str(Path(config.get('budget_ledger',runroot/'provider-budget.json')).resolve())})
    if deadline is not None and time.time()>=deadline:
        raise ValueError('PROVIDER_BUDGET_EXHAUSTED: original execution deadline reached; inspect status, no new dispatch permitted')
    envmap={'max_api_calls':'MAX_API_CALLS','max_input_tokens':'MAX_INPUT_TOKENS','max_output_tokens':'MAX_OUTPUT_TOKENS',
            'max_estimated_cost':'MAX_ESTIMATED_COST','input_cost_per_million':'INPUT_COST_PER_MILLION','output_cost_per_million':'OUTPUT_COST_PER_MILLION'}
    for key,suffix in envmap.items():os.environ['CGKN_PROVIDER_'+suffix]=str(limits[key])
    for family in ('PLANNING', 'GENERATION', 'REPAIR'):
        os.environ['CGKN_PROVIDER_MAX_'+family+'_CALLS']=str(limits.get('max_'+family.lower()+'_calls',limits['max_api_calls']))
    ledger=Path(config.get('budget_ledger',runroot/'provider-budget.json')).resolve()
    if ledger.is_relative_to(workspace):raise ValueError('budget ledger must be outside product workspace')
    os.environ['CGKN_PROVIDER_BUDGET_LEDGER']=str(ledger)
    from cgkn.providers import completion_client_from_environment,GatewayCompletionClient
    from dataclasses import replace
    from cgkn.application.project_strategy import committed_resource_authorization
    resource_authority=committed_resource_authorization(store,rd,config)
    current_call_authorization=(resource_authority['path'] if resource_authority else limits['authorization_reference'])
    # A fresh start has no ledger yet; the active-stage binding only applies once
    # a prior dispatch created it. An existing run (resume/report/observe) must
    # retain its ledger: a missing ledger on a run with execution history must not
    # be re-initialized as a fresh budget.
    if ledger.is_file():
        budget_snapshot=read(ledger)
    elif args.command=='start':
        budget_snapshot={}
    else:
        raise ValueError('BUDGET_LEDGER_MISSING: existing run requires its budget ledger; preserve and reconcile, never reset')
    if budget_snapshot.get('active_authorization_sha256'):
        stage=next(r for r in budget_snapshot['authorization_revisions'] if r['authorization_sha256']==budget_snapshot['active_authorization_sha256'])
        if str(Path(limits['authorization_reference']).resolve())!=stage['authorization_path']:
            raise ValueError('current configuration does not bind active Provider stage')
        current_call_authorization=stage['authorization_path']
    raw=completion_client_from_environment()
    if not isinstance(raw,GatewayCompletionClient):raise ValueError('existing governed Gateway required; no legacy fallback')
    from cgkn.providers.text_wire import MAX_INPUT_TOKEN_CEILING
    raw=replace(raw,run_id=config['run_id'],case_id=config['project_id'],enforce_budget=True,
                authorization_reference=current_call_authorization,input_token_ceiling=min(limits['max_input_tokens'],MAX_INPUT_TOKEN_CEILING),
                purpose_partitions=tuple(config['completion'].get('provider_partitions',())))
    started=time.monotonic();started_wall=time.time();stop=[False]
    stage_clock_context=None
    if deadline is None:
        stage_clock_context={'project_id':config['project_id'],'run_id':config['run_id'],
            'authorization_reference':limits['authorization_reference'],'budget_ledger':str(ledger),
            'max_seconds':limits['max_seconds']}
    signal.signal(signal.SIGINT,lambda *_:stop.__setitem__(0,True));signal.signal(signal.SIGTERM,lambda *_:stop.__setitem__(0,True))
    class Cancel:
        def is_set(self):
            return stop[0] or (runroot/'stop.request').exists() or execution_time_expired(
                deadline,started,started_wall,stage_context=stage_clock_context)
    cancel=Cancel()
    class BoundClient(GatewayCompletionClient):
        def complete(self,**kw):
            if cancel.is_set():
                from cgkn.providers.budget import ProviderBudgetExhausted
                raise ProviderBudgetExhausted('PROVIDER_BUDGET_EXHAUSTED: finite run stopped')
            return super().complete(**kw,cancel=cancel)
    from dataclasses import fields
    bound=BoundClient(**{f.name:getattr(raw,f.name) for f in fields(raw)})
    from cgkn.application.goal_driven import build_session
    session,planning=build_session(config,runroot,bound)
    from cgkn.application.project_strategy import formal_requirements
    intent={'overall_goal':config['root_goal'],'user_visible_outcomes':[r['description'] for r in formal_requirements(config).values()],
        'constraints':['retain original requirements','write only bounded product candidates','explicit sanitized inputs only','no publication'],
        'forbidden_operations':['change budgets, checker or Host control code','read credentials','network outside configured Provider scope'],
        'delivery_expectations':[config['completion']['description'],
            json.dumps(config['completion'].get('public_acceptance_interface',{}),ensure_ascii=False),
            'Read-only supplied copies: '+json.dumps(['inputs/'+x['name'] for x in config['inputs_and_workspace']['inputs']])],
        'major_acceptance_categories':list(config['requirements'])}
    try:
        if (rd/'minimal_project_intent.json').exists():intent=None
        result=session.run(project_id=config['project_id'],run_id=config['run_id'],goal=config['root_goal'],
            resume=args.command!='start',planning=planning,project_intent=intent,cancel=cancel,finish_when_verified=True,continuation_feedback=feedback).as_dict()
    except Exception as exc:
        result={'status':'BLOCKED','error':type(exc).__name__+': '+str(exc),'instruction':'preserve attempts and inspect recorded outcomes; no automatic replay'}
    result.update(elapsed_seconds=time.monotonic()-started,scope='configured goal-driven path; real transport must be established from raw receipts',cost_source=str(ledger))
    store.immutable_json(rd/('invocation-'+str(time.time_ns())+'.json'),result)
    print(json.dumps(result,ensure_ascii=False));return 0 if result['status']=='GOALS_VERIFIED' else 3
def entrypoint():
    try:
        return main()
    except ProposalPreflightRejected as exc:
        print(json.dumps({'status':'BLOCKED','error_type':'ValueError','error':str(exc),'proposal_outcome':{
            'execution':{'state':'REJECTED','run_status':None,'actual_executions':[],
                         'reused_nodes':[],'failed_nodes':[],'blocked_nodes':[]},
            'project_acceptance':None}},ensure_ascii=False))
        return 2
    except (ValueError,KeyError,OSError,RuntimeError) as exc:
        print(json.dumps({'status':'BLOCKED','error_type':type(exc).__name__,'error':str(exc)},ensure_ascii=False))
        return 2
