from __future__ import annotations

import hashlib
import json
import pathlib
from dataclasses import dataclass, field
from datetime import datetime, timezone
from types import MappingProxyType
from typing import Any, Mapping

from .client import ModelRoleConfig


def checked_reference(reference):
    """Operator-bound source reference; never supplied by the model response."""
    path=pathlib.Path(reference['path'])
    raw=path.read_bytes()
    if hashlib.sha256(raw).hexdigest()!=reference.get('sha256'):
        raise ModelEscalationDenied('ROUTING_EVIDENCE_IDENTITY_CHANGED: '+str(path))
    return raw




def repeated_semantic_failure(request, rejection, prior):
    """Only a repeated decision violating an actually transmitted schema qualifies.

    Historical missing tool constraints never qualifies by retrospective rules.
    Prose edits cannot hide equivalent edits; prior feedback must be present.
    """
    import jsonschema
    try:
        value=json.loads(rejection['raw_response']);schema=request['request']['schema']
        errors=list(jsonschema.Draft202012Validator(schema).iter_errors(value))
        if not errors:return None
        strategy=hashlib.sha256(_canonical(value.get('edits',value)).encode()).hexdigest()
        contract=hashlib.sha256(_canonical({'system':request['request']['system'],'schema':schema}).encode()).hexdigest()
        failure=hashlib.sha256(_canonical(sorted(str(e.schema_path) for e in errors)).encode()).hexdigest()
        key=(strategy,contract,failure)
        old=prior.get(key);prior[key]={**rejection,'strategy_fingerprint':strategy,'failure_fingerprint':failure,
            'failure_evidence_hashes':[contract,failure],'status':'REPAIR_NO_PROGRESS'}
        # Feedback is normally JSON encoded; compare decoded strings rather
        # than requiring quotes/newlines to survive wire escaping literally.
        def contains_feedback(value, text):
            if isinstance(value,str):return text in value
            if isinstance(value,dict):return any(contains_feedback(v,text) for v in value.values())
            if isinstance(value,list):return any(contains_feedback(v,text) for v in value)
            return False
        try:feedback=json.loads(request['request']['user'])
        except ValueError:feedback=request['request']['user']
        if not old or not old.get('error') or not contains_feedback(feedback,old['error']):return None
        from veriarbor.learning import repeated_no_progress
        refs=[contract,failure]
        if not repeated_no_progress(strategy,failure,refs,[old]):return None
        return {'strategy_fingerprint':strategy,'contract_identity':contract,'failure_fingerprint':failure,
                'previous_decision':old['decision_number'],'reason':'Same invalid edits after explicit feedback under unchanged transmitted schema'}
    except (KeyError,TypeError,ValueError,jsonschema.SchemaError):return None


def request_contract_identity(request):
    # Lossless adaptive-context aliases change transport representation, not the
    # response contract. Strip only the exact Host-generated trailing rule.
    alias_rule=' Resolve each $context_ref using the exact value in context_values. References are lossless aliases, not missing facts.'
    system=request.get('system')
    if isinstance(system,str):system=system.removesuffix(alias_rule)
    # Only the exact Host-generated context-control envelope is normalized.
    # Wire validation and provenance still use the original schema and refs.
    from copy import deepcopy
    schema=deepcopy(request.get('schema'))
    if isinstance(schema,dict) and set(schema)=={'anyOf'} and len(schema['anyOf'])==2:
        control=schema['anyOf'][1]
        if isinstance(control,dict) and set(control)=={'anyOf'}:
            from cgkn.protocol.adaptive_context import ContextReferenceResolver
            for branch in control['anyOf']:
                if not isinstance(branch,dict):continue
                properties=branch.get('properties',{})
                if (set(branch)=={'type','additionalProperties','required','properties'}
                        and branch['type']=='object' and branch['additionalProperties'] is False
                        and set(branch['required'])=={'context_operation','ref','reason'}
                        and set(properties)=={'context_operation','ref','reason'}
                        and properties['context_operation'].get('const') in ContextReferenceResolver.OPERATIONS
                        and properties['reason']=={'type':'string','minLength':1}
                        and set(properties['ref'])=={'enum'}):
                    properties['ref']={'type':'string','description':'Host-resolved current context reference'}
    return hashlib.sha256(_canonical({'system':system,'schema':schema}).encode()).hexdigest()




def request_task_type(request, role):
    """Same admitted task projection for raw and semantic Worker requests."""
    if role == 'agent':
        return 'goal_organization'
    try:
        current = json.loads(request.get('user', '{}'))
    except (ValueError, TypeError):
        return 'local_work'
    if not isinstance(current, dict):
        return 'local_work'
    # Gateway packing uses exact aliases, never model-authored task inference.
    if 'context_values' in current:
        from cgkn.protocol.adaptive_context import ContextPacker
        current = ContextPacker.restore(current)
    kind = (current.get('config') or {}).get('leaf_contract', {}).get('task_kind')
    if kind is None:
        kind = (current.get('context') or {}).get('task_kind')
    return kind.lower() if isinstance(kind, str) and kind else 'local_work'


def model_experience(run_root, *, qualify=None):
    """Read-through projection of existing receipts, not a new evidence ledger.

    Compiler and tool failures are not model quality labels. Missing business
    observation stays unknown even when the upstream API returned successfully.
    """
    root=pathlib.Path(run_root)
    event_path=root/'events.jsonl'
    events=[json.loads(line) for line in event_path.read_text(encoding='utf8').splitlines()] if event_path.exists() else []
    qualified=qualify(root) if qualify is not None else {}
    rows=[];positive=qualified.get('positive',{});semantic_history={}
    progress=qualified.get('progress',[]);semantic_progress=0
    def ref(path):return {'path':str(path),'sha256':hashlib.sha256(path.read_bytes()).hexdigest()}
    ledger_path=None;ledger_rows=[]
    frozen=root/'goal-config.json'
    if frozen.exists():
        location=json.loads(frozen.read_text(encoding='utf8')).get('config',{}).get('budget_ledger')
        if location and pathlib.Path(location).is_file():
            ledger_path=pathlib.Path(location);ledger_rows=json.loads(ledger_path.read_text(encoding='utf8')).get('calls',[])
    for request_path in sorted((root/'provider_calls').glob('*/request.json'),key=lambda p:json.loads(p.read_text(encoding='utf8'))['started_at']):
        request=json.loads(request_path.read_text(encoding='utf8'));config=request['config']
        response_path=request_path.with_name('response.json');error_path=request_path.with_name('error.json')
        response=json.loads(response_path.read_text(encoding='utf8')) if response_path.exists() else {}
        error=json.loads(error_path.read_text(encoding='utf8')) if error_path.exists() else {}
        try:context=json.loads(request['request']['user'])
        except (ValueError,TypeError):context={}
        if not isinstance(context,dict):context={}
        execution=request.get('execution_identity') or {}
        applicable_progress=[p for p in progress if config['role']=='agent' or p['node_id']==execution.get('node_id')]
        preceding_progress=max((p['at'] for p in applicable_progress if p['at']<request['started_at']),default=0)
        if config['role']=='agent' and preceding_progress>semantic_progress:
            semantic_history.clear();semantic_progress=preceding_progress
        decision=context.get('decision_number')
        matched=[e for e in events if (decision is not None and e.get('data',{}).get('decision_number')==decision
            and e['event_type']=='AGENT_DECISION_REJECTED')]
        failure='INSUFFICIENT_EVIDENCE';uncertainty='No independent outcome linked to this call.'
        if error:
            category=str(error.get('category',''))
            failure=('RESOURCE_OR_AUTHORITY_FAILURE' if any(x in category.lower() for x in ('budget','authority','admission'))
                     else 'TRANSPORT_OR_PROVIDER_FAILURE')
            if category in {'provider_request_rejected_before_send','unsupported_reasoning_contract','unsupported_tool_contract','invalid_model','request_too_large'}:
                failure='HOST_COMPILATION_FAILURE'
            uncertainty='Upstream outcome may be unknown; no model quality penalty.'
        elif matched:
            failure='HOST_COMPILATION_FAILURE';uncertainty='Rejected proposal; contract completeness/model culpability not established.'
        semantic=repeated_semantic_failure(request,matched[-1]['data'],semantic_history) if matched else None
        if semantic:
            failure='MODEL_FAILURE';uncertainty='Repeated violation of the actual unchanged transmitted schema after explicit feedback; task scoped.'
        source_refs=[ref(request_path)]
        if response_path.exists():source_refs.append(ref(response_path))
        if error_path.exists():source_refs.append(ref(error_path))
        results=[];observations=[]
        if execution.get('node_id') and execution.get('attempt_id'):
            attempt=root/'attempts'/execution['node_id']/(execution['attempt_id']+'.json')
            if attempt.exists():
                receipt=json.loads(attempt.read_text(encoding='utf8'));results.append(ref(attempt));source_refs.append(ref(attempt))
                if receipt.get('error'):
                    failure='TOOL_CONTRACT_FAILURE';uncertainty='Executor failure; not automatically attributable to model.'
        # A complete normal finish with invalid JSON contradicts the actual
        # transmitted object schema. Length/transport/unknown never qualifies.
        # A single object envelope is a clear contract the model can be held
        # accountable for. An anyOf of multiple competing envelopes (for
        # example the former worker-proposal vs context-fetch dual protocol)
        # is an ambiguous contract: a mixed rejection then does not establish
        # model culpability, so it is not counted as MODEL_FAILURE.
        def object_contract(schema):
            return isinstance(schema,dict) and schema.get('type')=='object'
        contract_complete=object_contract(request['request'].get('schema'))
        completed=error.get('completed_response') or {}
        deferred=completed.get('cgkn_raw_defer') or {}
        if (error.get('category')=='schema_validation_failed' and error.get('outcome_unknown') is False
                and deferred.get('finish_reason')=='stop' and contract_complete
                and (completed.get('output_text') or deferred.get('raw_text'))):
            failure='MODEL_FAILURE'
            uncertainty='Complete response failed the transmitted schema; only structured-response competence is measured.'
        if response.get('raw_finish_reason')=='stop' and contract_complete and not error:
            try:
                from .client import parse_json_object
                parse_json_object(response.get('text',''))
            except (ValueError,TypeError):
                failure='MODEL_FAILURE'
                uncertainty='Confirmed structured-response failure only; business quality remains unobserved.'
        acceptance_path=root/'goal_acceptance.json'
        if acceptance_path.exists():
            observations.append({'acceptance_ref':ref(acceptance_path),
                'applicability':'Run-level independent evidence; no automatic credit to this call.'})
        if matched or observations:source_refs.append(ref(event_path))
        billing=[r for r in ledger_rows if response.get('request_id') and r.get('provider_request_id')==response['request_id']]
        billing_record={'status':'UNLINKED'}
        if len(billing)==1:
            source_refs.append(ref(ledger_path));billing_record={k:billing[0].get(k) for k in
                ('call_id','status','provider','model','actual_model','input_tokens','output_tokens','estimated_cost','authorization_reference','request_identity','authoritative_response_ref','authoritative_response_sha256')}
        task_config=context.get('config') or {}
        rows.append({'provider_identity':request['identity'],'provider':config['model'],
            'started_at':request['started_at'],
            'task_key':execution.get('node_id') or context.get('node_id') or context.get('goal') or context.get('task') or 'UNSCOPED',
            'model_id':config.get('model_id'),'actual_model':response.get('model'),
            'role':config['role'],'task_type':request_task_type(request['request'],config['role']),
            'languages':context.get('task_feedback',{}).get('languages',{'natural':'UNKNOWN','programming':'UNKNOWN','output':'UNKNOWN'}),
            'request_identity':ref(request_path),'tool_contract_identity':hashlib.sha256(_canonical(request['request'].get('schema') or {}).encode()).hexdigest(),
            'request_contract_identity':request_contract_identity(request['request']),
            'run_identity':{'project_id':execution.get('project_id',root.parent.name),'run_id':execution.get('run_id',root.name)},
            'current_execution_progress':applicable_progress,
            'api_config':config,'usage':response.get('usage',completed.get('usage',{})),
            'cost':billing_record,'task_features':{'schema_name':request['request'].get('schema_name'),
                'task_kind':task_config.get('leaf_contract',{}).get('task_kind','UNKNOWN'),
                'target_paths':task_config.get('target_paths',[]),'user_characters':len(request['request'].get('user',''))},
            'latency_seconds':response.get('ended_at',error.get('ended_at',request['started_at']))-request['started_at'],
            'finish_reason':response.get('raw_finish_reason'),'execution_identity':execution,
            'execution_receipts':results,'observations':observations,'failure_domain':failure,
            'contract_complete':contract_complete,
            'semantic_failure':semantic,'business_credit':positive.get(request['identity'],{'status':'UNATTRIBUTED'}),
            'uncertainty':uncertainty,'source_refs':source_refs,
            'intervention':'REFER_SOURCE_REVISION_AND_REDECISION_EVENTS',
            'routing_ref':ref(request_path.with_name('routing.json')) if request_path.with_name('routing.json').exists() else None})
    return sorted(rows,key=lambda row:row['started_at'])


def choose_recorded_model(policy, config, public_request, experiences, *, execution_identity=None):
    """Select within frozen operator authority; no reservation, retries or IO effects.

    Priors are sourced estimates, not fabricated task successes. Independent
    model failures alone trigger capability escalation; transport errors do not.
    """
    import dataclasses
    import math
    if policy is None:
        return config,{'policy':'EXPLICIT_ROLE_NO_CAPABILITY_CLAIM','high_capability_status':'HIGH_CAPABILITY_GOAL_AGENT_NOT_CONFIGURED'}
    candidates=[];rejected=[]
    needed={'text','structured_local'}
    try:current=json.loads(public_request.get('user','{}'))
    except (ValueError,TypeError):current={}
    if not isinstance(current,dict):current={}
    task=request_task_type(public_request, config.role)
    applicable=[r for r in experiences if r['role']==config.role and r['task_type']==task]
    execution_identity=execution_identity or {}
    task_key=execution_identity.get('node_id') or current.get('node_id') or ('__host_planning_root__' if config.role=='agent' else None) or current.get('goal') or current.get('task') or 'UNSCOPED'
    scoped=[r for r in applicable if r.get('task_key')==task_key]
    run_identity={k:execution_identity.get(k,current.get(k)) for k in ('project_id','run_id')}
    if all(run_identity.values()):scoped=[r for r in scoped if r.get('run_identity')==run_identity]
    contract=request_contract_identity(public_request)
    scoped=sorted(scoped,key=lambda row:row['started_at'])
    previous=scoped[-1]['model_id'] if scoped else config.model_id
    progress_cutoff=max((p['at'] for r in scoped for p in r.get('current_execution_progress',[])),default=0)
    failures=[]
    for row in sorted(scoped,key=lambda r:r['started_at'],reverse=True):
        if (row['model_id']!=previous or row.get('request_contract_identity')!=contract
                or row['started_at']<=progress_cutoff):break
        if row['failure_domain']!='MODEL_FAILURE' or row.get('contract_complete') is not True:break
        failures.append(row)
    upgrade=len(failures)>=policy.get('repeat_failure_threshold',2) or any(r.get('semantic_failure') for r in failures)
    for item in policy.get('candidates',[]):
        reasons=[];name=item.get('model_id')
        if item.get('provider') not in ALLOWED_PROVIDER_IDS:reasons.append('PROVIDER_UNSUPPORTED')
        if item.get('authorized') is not True:reasons.append('MODEL_NOT_AUTHORIZED')
        if item.get('available') is not True:reasons.append('MODEL_AVAILABILITY_NOT_CONFIRMED')
        if not needed<=set(item.get('capabilities',[])):reasons.append('API_CAPABILITY_UNSUPPORTED')
        if item.get('protocol')!='chat_sse':reasons.append('API_PROTOCOL_UNSUPPORTED')
        for key in ('authority_ref','capability_ref','availability_ref','price_ref'):
            try:checked_reference(item[key])
            except (OSError,KeyError,ValueError):reasons.append('MISSING_OR_STALE_'+key.upper())
        for key in ('input_cny_per_million','output_cny_per_million','quality_prior','uncertainty'):
            number=item.get(key)
            if type(number) not in (int,float) or not math.isfinite(number) or number<0:reasons.append('INVALID_'+key.upper())
        if type(item.get('context_tokens')) is not int or type(item.get('max_output_tokens')) is not int:reasons.append('UNKNOWN_MODEL_LIMIT')
        elif not 0<config.max_output_tokens<=item['max_output_tokens'] or item['context_tokens']<1:reasons.append('OUTPUT_LIMIT_UNSUPPORTED')
        if item.get('reasoning_effort','none') not in item.get('supported_efforts',[]):reasons.append('REASONING_UNSUPPORTED')
        try:
            from .text_wire import reasoning_parameters,ADAPTER_MAX_OUTPUT_TOKENS
            reasoning_parameters(item.get('provider'),str(name),item.get('reasoning_effort','none'))
            if config.max_output_tokens>ADAPTER_MAX_OUTPUT_TOKENS:reasons.append('ADAPTER_OUTPUT_LIMIT_UNSUPPORTED')
        except ValueError:reasons.append('ADAPTER_REASONING_UNSUPPORTED')
        capacity=None
        if not reasons:
            from cgkn.protocol.adaptive_context import prepare_completion
            from .text_wire import completion_preflight,MAX_INPUT_TOKEN_CEILING
            selected=dataclasses.replace(config,model=item['provider'],model_id=name,
                reasoning_effort=item.get('reasoning_effort','none'))
            try:
                system,user,_=prepare_completion(public_request.get('system',''),public_request.get('user',''),selected)
                capacity=completion_preflight(system=system,user=user,
                    schema_name=public_request.get('schema_name','cgkn'),schema=public_request.get('schema'),
                    config=selected,ceiling=min(MAX_INPUT_TOKEN_CEILING,item['context_tokens']-selected.max_output_tokens))
                capacity={**capacity,'reserved_output_tokens':selected.max_output_tokens,'model_context_tokens':item['context_tokens']}
                if not capacity['within_ceiling']:reasons.append('CONSERVATIVE_INPUT_PLUS_OUTPUT_EXCEEDS_CONTEXT')
            except (ValueError,TypeError):reasons.append('ADAPTER_REQUEST_UNSUPPORTED')
        if upgrade and name==previous:reasons.append('REPEATED_CONFIRMED_MODEL_FAILURE')
        if reasons:rejected.append({'model_id':name,'reasons':reasons});continue
        successes={r['business_credit']['sample_key'] for r in applicable if r['model_id']==name and
            r.get('business_credit',{}).get('status')=='VERIFIED_ENTRY_BEHAVIOR'}
        bad=[r for r in applicable if r['model_id']==name and r['failure_domain']=='MODEL_FAILURE' and r.get('contract_complete')
             and r.get('request_contract_identity')==contract]
        # Small sourced prior plus task evidence; never treat API success as PASS.
        quality=(item['quality_prior']+len(successes))/(1+len(successes)+len(bad))
        expense=capacity['conservative_input_upper']*item['input_cny_per_million']/1e6+config.max_output_tokens*item['output_cny_per_million']/1e6
        latencies=[r['latency_seconds'] for r in applicable if r['model_id']==name and r['latency_seconds']>=0]
        latency=sum(latencies)/len(latencies) if latencies else item.get('latency_prior_seconds',config.timeout_seconds)
        candidates.append((quality,-item['uncertainty']/(1+len(successes)+len(bad)),-expense,-latency,{**item,'request_capacity':capacity}))
    if not candidates:
        reason='HIGH_CAPABILITY_GOAL_AGENT_NOT_CONFIGURED' if config.role=='agent' else 'NO_COMPATIBLE_AUTHORIZED_MODEL'
        raise ModelEscalationDenied(reason+': '+json.dumps(rejected,ensure_ascii=False))
    chosen=max(candidates,key=(lambda row:(row[0],row[1],row[2],row[3],row[-1]['model_id'])) if config.role=='agent' or upgrade
        else (lambda row:(row[2],row[1],row[3],row[0],row[-1]['model_id'])))[-1]
    selected=dataclasses.replace(config,model=chosen['provider'],model_id=chosen['model_id'],reasoning_effort=chosen.get('reasoning_effort','none'))
    last_model=scoped[-1]['model_id'] if scoped else previous
    return selected,{'policy':'EVIDENCE_BOUND_SELECTION','policy_identity':hashlib.sha256(_canonical(policy).encode()).hexdigest(),
        'selected_model':selected.model_id,'previous_model':last_model,'escalated':upgrade and last_model!=selected.model_id,
        'price_basis':{k:chosen[k] for k in ('input_cny_per_million','output_cny_per_million')},
        'reason':'REPEATED_CONFIRMED_MODEL_FAILURE' if upgrade else 'SOURCED_CAPABILITY_AND_APPLICABLE_EXPERIENCE',
        'failure_applicability':{'request_contract_identity':contract,'consecutive_failures':len(failures),
            'verified_execution_progress_cutoff':progress_cutoff,
            'historical_model_failure_count':sum(r['failure_domain']=='MODEL_FAILURE' for r in applicable),
            'scope':'No-progress streak requires the same transmitted contract; historical records retained. Execution progress is not business PASS.'},
        'transport_failover':False,'candidates':[{'model_id':r[-1]['model_id'],'quality_estimate':r[0],'uncertainty_estimate':-r[1],'estimated_request_cny':-r[2],'latency_seconds_estimate':-r[3],'request_capacity':r[-1]['request_capacity']} for r in candidates],
        'rejected':rejected,'evidence_refs':[ref for r in applicable for ref in r['source_refs']],
        'authority_refs':[chosen[k] for k in ('authority_ref','capability_ref','availability_ref','price_ref')],
        'high_capability_status':'CONFIGURED_NOT_BUSINESS_VERIFIED' if config.role=='agent' else 'NOT_APPLICABLE'}


ALLOWED_PROVIDER_IDS = frozenset({"qwen", "deepseek", "grok"})

MAX_ESCALATION_REASONS = frozenset({
    'HIGH_IMPACT_ARCHITECTURE_CONFLICT',
    'MULTI_MILESTONE_REPLAN_WITH_CONFLICTING_CONSTRAINTS',
    'REPEATED_CHEAP_SEMANTIC_FAILURE_WITH_VALID_CONTEXT',
    'CRITICAL_IRREVERSIBLE_DECISION', 'COMPLEX_CROSS_DOMAIN_TRADEOFF',
})
ESCALATION_CHECKS = frozenset({'context_complete','evidence_complete','contract_complete',
                             'deterministic_correction_exhausted','cheap_semantic_failure'})


class ModelEscalationDenied(ValueError):
    category = 'model_escalation_denied'
    outcome_unknown = False
    provider_dispatched = False


def admit_recorded_model(store, root, config, public_request, *, evidence_producers=()):
    """Admit Max only against an exact request and protected checked evidence.

    This consumes existing run-store evidence, not a separate routing ledger.
    Evidence producers are controller registrations; model output cannot add
    producers, choose another purpose, or authorize its own escalation.
    """
    import dataclasses
    import re
    if config.model in ALLOWED_PROVIDER_IDS and config.model_id is None:
        raise ModelEscalationDenied('CONCRETE_MODEL_BINDING_REQUIRED: provider alias cannot establish cheap or escalation route')
    model = config.model_id or config.model
    if not re.search(r'(^|[.\-_])max($|[.\-_])', model.lower()):
        return {'policy':'MAX_ESCALATION_ONLY','escalated':False,'requested_model':model}
    key = hashlib.sha256(_canonical({'config':dataclasses.asdict(config),'request':public_request}).encode()).hexdigest()
    path = root / 'model_escalations' / (key + '.json')
    try:
        path.resolve().relative_to(root.resolve())
        receipt_raw = path.read_bytes()
        receipt = json.loads(receipt_raw)
        if (config.role != 'agent' or receipt['request_hash'] != key
                or receipt['reason'] not in MAX_ESCALATION_REASONS
                or receipt['operation'] != 'project_semantic_decision'
                or set(receipt['checks']) != ESCALATION_CHECKS):
            raise ValueError('scope, reason or checks do not authorize this operation')
        # A schema/declaration correction remains forbidden even if somebody
        # reuses a valid semantic escalation reason in its surrounding prompt.
        request_kind = json.loads(public_request['user']).get('call_kind','')
        if request_kind and request_kind != 'semantic_decision_attempt':
            raise ValueError('correction and routine operations cannot escalate')
        for name, reference in receipt['checks'].items():
            evidence = (root / reference['path']).resolve()
            evidence.relative_to(root.resolve())
            raw = evidence.read_bytes()
            if hashlib.sha256(raw).hexdigest() != reference['sha256']:
                raise ValueError('changed escalation evidence')
            check = json.loads(raw)
            if (check.get('producer') not in evidence_producers
                    or check.get('request_hash') != key or check.get('check') != name
                    or check.get('passed') is not True or not check.get('source_refs')):
                raise ValueError('unregistered, incomplete or wrong-object escalation evidence')
            if check.get('failure_domain') != 'SEMANTIC':
                raise ValueError('parser/schema/evidence/transport/contract/harness/unknown cannot escalate')
            for source in check['source_refs']:
                source_path = (root / source['path']).resolve()
                source_path.relative_to(root.resolve())
                if hashlib.sha256(source_path.read_bytes()).hexdigest() != source['sha256']:
                    raise ValueError('changed source evidence')
        # Exactly one dispatch per grant. Even an interrupted use is preserved;
        # a fresh model attempt requires a new explicit, evidence-bound grant.
        with store.exclusive_file(root/'model_escalations'/'admission.lock',wait_seconds=10):
            used = path.with_suffix('.used.json')
            if used.exists(): raise ValueError('escalation grant already consumed; reconcile original call')
            if path.read_bytes() != receipt_raw: raise ValueError('escalation receipt changed during admission')
            store.immutable_json(used, {'request_hash':key,'receipt_hash':hashlib.sha256(receipt_raw).hexdigest()})
        return {'policy':'MAX_ESCALATION_ONLY','escalated':True,'requested_model':model,
                'reason':receipt['reason'],'receipt_ref':str(path.relative_to(root)), 'request_hash':key}
    except (OSError, ValueError, TypeError, KeyError) as exc:
        raise ModelEscalationDenied('MAX_ESCALATION_NOT_ADMITTED: '+str(exc)) from exc


def _canonical(value: Mapping[str, Any]) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


@dataclass(frozen=True)
class CGKNModelRouting:
    agent: ModelRoleConfig
    worker: ModelRoleConfig
    allowed_providers: frozenset[str]
    fallback: str = "deny"
    schema_version: str = "1.0"

    @classmethod
    def load(cls, path: pathlib.Path | str) -> "CGKNModelRouting":
        raw = json.loads(pathlib.Path(path).read_text(encoding="utf-8"))
        if not isinstance(raw, dict) or raw.get("kind") != "CGKNModelRouting" or raw.get("schema_version") != "1.0":
            raise ValueError("unsupported CGKN model routing configuration")
        if set(raw) != {"kind", "schema_version", "roles", "allowed_providers", "fallback"}:
            raise ValueError("model routing configuration has unknown or missing fields")
        roles = raw.get("roles")
        if not isinstance(roles, dict) or set(roles) != {"agent", "worker"}:
            raise ValueError("model routing must define exactly agent and worker roles")
        allowed = frozenset(str(item).strip().lower() for item in raw.get("allowed_providers", ()))
        if not allowed or not allowed <= ALLOWED_PROVIDER_IDS:
            raise ValueError("model routing contains an unsupported Provider ID")
        fallback = str(raw.get("fallback", "")).strip().lower()
        if fallback != "deny":
            raise ValueError("automatic Provider fallback is forbidden")
        configs: dict[str, ModelRoleConfig] = {}
        for role in ("agent", "worker"):
            value = roles[role]
            if not isinstance(value, dict) or set(value) - {"provider_id", "model_id", "timeout_seconds", "max_output_tokens", "temperature", "reasoning_effort"}:
                raise ValueError(f"invalid {role} routing fields")
            provider_id = str(value.get("provider_id", "")).strip().lower()
            if provider_id not in allowed:
                raise ValueError(f"{role} Provider ID is not allowed")
            configs[role] = ModelRoleConfig(
                role,
                provider_id,
                int(value.get("timeout_seconds", 90)),
                int(value.get("max_output_tokens", 6000)),
                float(value.get("temperature", 0.0)),
                str(value.get("reasoning_effort", "none")),
                value.get("model_id"),
            )
        return cls(configs["agent"], configs["worker"], allowed, fallback)

    def as_dict(self) -> dict[str, Any]:
        def role(config: ModelRoleConfig) -> dict[str, Any]:
            return {
                "provider_id": config.model,
                **({"model_id": config.model_id} if config.model_id else {}),
                "timeout_seconds": config.timeout_seconds,
                "max_output_tokens": config.max_output_tokens,
                "temperature": config.temperature,
                "reasoning_effort": config.reasoning_effort,
            }

        return {
            "kind": "CGKNModelRouting",
            "schema_version": self.schema_version,
            "roles": {"agent": role(self.agent), "worker": role(self.worker)},
            "allowed_providers": sorted(self.allowed_providers),
            "fallback": self.fallback,
        }

    @property
    def config_hash(self) -> str:
        return "sha256:" + hashlib.sha256(_canonical(self.as_dict()).encode("utf-8")).hexdigest()

    def snapshot(self, run_id: str, *, gateway_protocol: str = "openai-compatible-local-v1") -> "ModelRoutingSnapshot":
        roles = MappingProxyType({"agent": self.agent.model, "worker": self.worker.model})
        limits = MappingProxyType({
            "agent": MappingProxyType({"max_output_tokens": self.agent.max_output_tokens, "timeout_seconds": self.agent.timeout_seconds}),
            "worker": MappingProxyType({"max_output_tokens": self.worker.max_output_tokens, "timeout_seconds": self.worker.timeout_seconds}),
        })
        return ModelRoutingSnapshot(
            run_id=str(run_id),
            roles=roles,
            actual_models=MappingProxyType({"agent": "", "worker": ""}),
            requested_models=MappingProxyType({"agent": self.agent.model_id or "DEFAULT_BINDING", "worker": self.worker.model_id or "DEFAULT_BINDING"}),
            gateway_protocol=gateway_protocol,
            routing_config_hash=self.config_hash,
            limits=limits,
            fallback="deny",
            created_at=datetime.now(timezone.utc).isoformat(),
        )


@dataclass(frozen=True)
class ModelRoutingSnapshot:
    run_id: str
    roles: Mapping[str, str]
    actual_models: Mapping[str, str]
    gateway_protocol: str
    routing_config_hash: str
    limits: Mapping[str, Mapping[str, int]]
    fallback: str
    created_at: str
    requested_models: Mapping[str, str] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        return {
            "kind": "ModelRoutingSnapshot",
            "schema_version": "1.0",
            "run_id": self.run_id,
            "roles": dict(self.roles),
            "actual_models": dict(self.actual_models),
            "requested_models": dict(self.requested_models),
            "bound_models": {k:(v if v!='DEFAULT_BINDING' else 'UNRESOLVED') for k,v in self.requested_models.items()},
            "binding_policy": {"kind":"exact","aliases":[]},
            "gateway_protocol": self.gateway_protocol,
            "routing_config_hash": self.routing_config_hash,
            "limits": {key: dict(value) for key, value in self.limits.items()},
            "fallback": self.fallback,
            "created_at": self.created_at,
            "contains_credentials": False,
        }

    def write_once(self, path: pathlib.Path | str) -> pathlib.Path:
        target = pathlib.Path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("x", encoding="utf-8") as handle:
            json.dump(self.as_dict(), handle, ensure_ascii=False, indent=2, sort_keys=True)
            handle.write("\n")
        return target
