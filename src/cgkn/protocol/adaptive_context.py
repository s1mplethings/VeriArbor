"""Advisory context packing and sourced limits; no planning/state authority."""
from __future__ import annotations
import copy,json,math,os,statistics
from pathlib import Path
from .normalization import ContractError,digest

def encoded(value):return json.dumps(value,ensure_ascii=False,sort_keys=True,separators=(',',':'))
def byte_size(value):return len(encoded(value).encode('utf8'))

def public_context_view(document, *, inline_small=False, small_material_bytes=6000):
    """Reference public observations; retain goal, contracts and failure identity.

    Values come from the current Host snapshot, never model-supplied file paths.
    With inline_small, materials that fit the minimum-necessary budget stay in
    the prompt and are not advertised as fetchable; larger materials remain
    exact, hash-bound fetch entries. A changed input has a new digest, so it is
    still visible and fetchable; unchanged small materials are reused directly.
    """
    view=copy.deepcopy(document);entries={};artifact_refs={}
    def small(value):return inline_small and byte_size(value)<=small_material_bytes
    area=view.get('retrieved_knowledge')
    artifacts=area.get('public_artifacts',{}) if isinstance(area,dict) else {}
    kept={}
    for name,value in artifacts.items():
        ref='artifact:'+digest([name,value])
        if small(value):
            kept[name]=value
            continue
        entries[ref]={'public':True,'kind':'artifact','description':'Authorized input '+name,'value':copy.deepcopy(value)}
        artifact_refs[name]=ref
    if isinstance(area,dict):
        if inline_small:area['public_artifacts']=kept
        else:area.pop('public_artifacts',None)
    governance=view.get('task_feedback',{}).get('capability_governance',{})
    if governance.get('contracts'):
        from veriarbor.capability import CapabilityContract
        for key,contract in list(governance['contracts'].items()):
            compact={name:value for name,value in contract.items() if value not in ('',[],{},())}
            if CapabilityContract(**compact).fingerprint!=CapabilityContract(**contract).fingerprint:
                raise ValueError('CONTRACT_DEFAULT_PROJECTION_CHANGED_MEANING')
            governance['contracts'][key]=compact
    feedback=view.get('task_feedback',{})
    advisory={key:feedback[key] for key in ('capability_observations','progress_receipt','advisory_experience') if feedback.get(key)}
    if advisory and not small(advisory):
        ref='evidence:'+digest(advisory)
        entries[ref]={'public':True,'kind':'evidence','description':'Current advisory capability and progress observations','value':copy.deepcopy(advisory)}
        for key in advisory:feedback[key]={'detail_ref':ref,'field':key,'sha256':digest(advisory[key])}
    catalog=view.get('capability_catalog',{})
    deferred_configs={}
    if inline_small:
        if byte_size(catalog)>small_material_bytes:
            for capability,row in catalog.items():
                config=row.get('config',{})
                fingerprint=digest(config)
                if byte_size(config)<1000:
                    continue
                ref='contract:'+fingerprint
                summary={'executor_ref':config.get('executor_ref'),'goal':config.get('goal'),
                         'configuration_ref':ref,'configuration_sha256':fingerprint}
                entries[ref]={'public':True,'kind':'contract',
                              'description':'Exact admitted defaults for '+capability,
                              'value':copy.deepcopy(config)}
                row['config']=summary
                deferred_configs[fingerprint]=summary
    for node in view.get('tree',{}).get('nodes',[]):
        result=document.get('execution_results',{}).get(node['id'],{})
        config=node.get('config',{})
        shared=deferred_configs.get(digest(config))
        if shared:
            node['config']=copy.deepcopy(shared)
            continue
        if result.get('status')!='SUCCEEDED':continue
        # A registered catalog projection above can be shared. An inline
        # catalog match has no resolver entry, so use the normal node projection.
        if small(config):continue
        ref='contract:'+node['id']+':'+digest(config)
        description='Exact configuration of successful node '+node['id']
        summary={'executor_ref':config.get('executor_ref'),'goal':config.get('goal'),
                 'configuration_ref':ref,'configuration_sha256':digest(config)}
        catalog_row={'ref':ref,'kind':'contract','description':description,'sha256':digest(config)}
        if byte_size(summary)+byte_size(catalog_row)>=byte_size(config):continue
        entries[ref]={'public':True,'kind':'contract','description':description,'value':copy.deepcopy(config)}
        node['config']=summary
    for node,result in view.get('execution_results',{}).items():
        if small(result):continue
        ref='result:'+node+':'+digest(result)
        entries[ref]={'public':True,'kind':'dependency_result','description':'Complete current execution observation for '+node,'value':copy.deepcopy(result)}
        view['execution_results'][node]={key:result[key] for key in ('status','attempt_id','error') if key in result}
        view['execution_results'][node].update(result_ref=ref,result_sha256=digest(result),output_keys=sorted(result.get('outputs',{})))
    items=view.get('task_feedback',{}).get('items',[])
    if items and not small(items):
        ref='evidence:'+digest(items)
        entries[ref]={'public':True,'kind':'evidence','description':'Complete current task feedback observations','value':copy.deepcopy(items)}
        view['task_feedback']['items']=[{**{key:item[key] for key in (
            'identity','node_id','attempt_id','status','goal','error','deliverable_verdict',
            'business_acceptance','receipt_ref','receipt_sha256','origin_run_id','evaluation','implementation_progress',
            'failure_domain','acceptance_result','outcome_unknown') if key in item
                and (key!='implementation_progress' or byte_size(item[key])<=small_material_bytes)},
            'detail_ref':ref} for item in items]
    resolver=ContextReferenceResolver(entries)
    # With inline_small, large authorized materials are projected back as typed,
    # hash-bound pages; small ones stay inline. Without inline_small, public
    # artifacts remain resolver-only fetch entries and are never re-inlined.
    if inline_small and isinstance(area,dict):
        area.setdefault('public_artifacts',{}).update({name:resolver.project(ref) for name,ref in artifact_refs.items()})
    return view,resolver

def public_role_resolver(document):
    """Catalog only already-authorized values in a bounded executor request."""
    entries={}
    values=[('contract',document.get('config',{}).get('leaf_contract')),
            ('evidence',document.get('observations')),('evidence',document.get('receipt'))]
    dependencies=document.get('dependency_results',document.get('relevant_dependency_results',{}))
    values.extend(('dependency_result',value) for value in dependencies.values())
    for kind,value in values:
        if value:
            entries[kind+':'+digest(value)]={'public':True,'kind':kind,'description':'Current bounded '+kind,'value':value}
    resuming=(document.get('config',{}).get('recovered_submission') or {}).get('submit') is False
    history=document.get('project_context',{}).get('handoff',{}).get('important_decisions')
    if resuming and history:
        entries['evidence:'+digest(history)]={'public':True,'kind':'evidence','description':'Exact prior handoff decisions; current goal and contract stay inline','value':history}
    for observation in document.get('observations',[]) or []:
        if (isinstance(observation,dict) and observation.get('action')=='read_file'
                and observation.get('input_origin')!='worker_requested_read'
                and isinstance(observation.get('content'),str) and observation.get('sha256')
                and (byte_size(observation['content'])>6000
                     or resuming and observation.get('input_origin')=='verified_milestone_dependency')):
            ref='artifact:'+digest([observation.get('path'),observation['sha256'],observation['content']])
            entries[ref]={'public':True,'kind':'artifact','description':'Authorized file '+str(observation.get('path')),
                          'value':observation['content']}
    return ContextReferenceResolver(entries)


def prepare_completion(system, user, config):
    """Prepare every Gateway role without switching its response protocol.

    Reuse the existing lossless packer. Plain text and already packed requests
    retain their wire text; schema adaptation and exact wire limits remain with
    the transport serializer. No relevance selection is inferred from business
    fields on this compatibility path.
    """
    try:
        document = json.loads(user)
    except (ValueError, TypeError):
        document = None
    packer = ContextPacker()
    # A wrapper prevents arbitrary business keys named context/context_items
    # from being interpreted as a semantic-protocol selection instruction.
    packed_system, wrapped, receipt = packer.assemble(system, {'request': document if isinstance(document, dict) else user}, config)
    if receipt['dedup']['folded_values']:
        packed = wrapped['request']
        # A whole request is unique; only its descendants can be folded.
        packed['context_values'] = wrapped['context_values']
        wire_user = encoded(packed)
        assert ContextPacker.restore(packed) == document
    else:
        wire_user = user
    receipt['before_bytes'] = len((system + user).encode('utf-8'))
    receipt['after_bytes'] = len((packed_system + wire_user).encode('utf-8'))
    receipt['packer_source_hash'] = __import__('hashlib').sha256(Path(__file__).read_bytes()).hexdigest()
    receipt['protocol_changed'] = False
    return packed_system, wire_user, receipt

def resolve_response_refs(value, packed):
    """Restore only exact aliases exposed in this request, before semantic diff."""
    pool=packed.get('context_values',{})
    resolved=[]
    def walk(item, stack=()):
        if isinstance(item,dict):
            if '$context_ref' in item:
                key=item['$context_ref']
                if set(item)!={'$context_ref'} or not isinstance(key,str) or key not in pool:
                    raise ContractError('CONTEXT_RESPONSE_REF_INVALID',repair_class='R6',
                        details={'instruction':'Use an exact reference from the current context_values, or its original literal value; do not invent or extend references.'})
                if key in stack or len(stack)>=32:
                    raise ContractError('CONTEXT_RESPONSE_REF_CYCLE',repair_class='R6')
                resolved.append(key)
                return walk(copy.deepcopy(pool[key]),(*stack,key))
            return {k:walk(v,stack) for k,v in item.items()}
        if isinstance(item,list):return [walk(v,stack) for v in item]
        return item
    restored=walk(value)
    return restored,{'before_hash':digest(value),'after_hash':digest(restored),
        'resolved_refs':sorted(set(resolved)),'semantics_changed':False,
        'authority':'Exact current request context_values; raw provider response preserved'}

def load_policy():
    path=Path(os.environ.get('CGKN_CONTEXT_POLICY_PATH',Path(__file__).resolve().parents[2]/'config/context_envelope_policy.json'))
    return json.loads(path.read_text(encoding='utf8')) if path.is_file() else {}

def estimate_tokens(text,policy=None,tokenizer=None):
    if tokenizer is not None:
        count=tokenizer(text)
        if type(count) is not int or count<0:raise ValueError('invalid tokenizer result')
        return {'lower':count,'upper':count,'exact':True,'source':'caller supplied model tokenizer'}
    policy=policy or {};ascii_count=sum(ord(x)<128 for x in text);unicode_count=len(text)-ascii_count
    # Character classes, not serialized bytes. This range is advisory, not a
    # vendor token count. Source and configurable assumptions remain explicit.
    low=math.ceil(ascii_count/policy.get('ascii_chars_per_token_low_density',6)+unicode_count/policy.get('unicode_chars_per_token_low_density',2))
    high=math.ceil(ascii_count/policy.get('ascii_chars_per_token_high_density',1)+unicode_count*policy.get('unicode_tokens_per_char_high_density',4))
    return {'lower':low,'upper':high,'exact':False,'source':'configurable character-class estimate; vendor usage remains authoritative'}

def attention_items(candidates, *, required_ids=()):
    """Deterministic producer of the relevance-ranked items consumed by select().

    This is the Harness-level "dynamic attention" producer (see the skeleton
    adaptation principle). It projects already-prepared, *optional* observation/
    result material into the shape ContextPacker.select() ranks. It never runs a
    model, adds a database, or grants authority. Mandatory facts must never be
    passed here: they stay outside ``context_items`` so no weight can drop them.

    Each candidate is a mapping with:
      ``id`` (str) and ``ref`` (str)          — required identity
      ``value`` (JSON)                        — the consumable information
      ``required`` (bool) / ``id`` in ``required_ids`` — forces tier A (never dropped)
      ``tier`` (str, default 'B')             — 'A'..'D'; 'A' is hard-preserved
      ``dependency_distance`` (int)           — smaller means more relevant
      ``goal_relevance`` (also accepts a finite fractional priority in [0, 1]),
      ``error_relevance``, ``contract_relevance``,
      ``experience_applicability``, ``information_value`` — boolean/int relevance
      signals mapped onto the existing, configurable ``relevance_weights`` that
      ``select()`` already consumes (acceptance_links / contract_links /
      target_match / failure_relevance / recency / uniqueness).

    It invents no new weighting: the weights in ContextPacker policy remain the
    single authority. Required candidates always become tier 'A'.
    """
    required_ids = set(required_ids)
    items = []
    for candidate in candidates:
        if not isinstance(candidate, dict):
            raise ValueError('attention candidate must be an object')
        cid = candidate.get('id')
        ref = candidate.get('ref')
        if not isinstance(cid, str) or not cid or not ref:
            raise ValueError('attention candidate needs a nonempty string id and ref')
        required = cid in required_ids or bool(candidate.get('required'))
        tier = 'A' if required else (candidate.get('tier') or 'B')
        if tier not in {'A', 'B', 'C', 'D'}:
            raise ValueError('attention tier must be one of A, B, C, D')

        def signal(name, weight=1):
            value = candidate.get(name)
            return int(value) if type(value) is int else (weight if value is True else 0)

        goal_relevance = candidate.get('goal_relevance')
        items.append({
            'id': cid, 'tier': tier, 'required': required,
            'value': candidate['value'], 'ref': str(ref),
            'dependency_distance': int(candidate.get('dependency_distance', 0)),
            'acceptance_links': (goal_relevance if type(goal_relevance) is float and 0 <= goal_relevance <= 1
                                 else signal('goal_relevance')),
            'contract_links': signal('contract_relevance'),
            'target_match': signal('target_relevance'),
            'failure_relevance': signal('error_relevance'),
            'recency': signal('experience_applicability'),
            'uniqueness': signal('information_value'),
        })
    return items


class AdaptiveContextEnvelope:
    def __init__(self,policy=None):self.policy=copy.deepcopy(policy if policy is not None else load_policy())
    def derive(self,config,*,role=None,task_family='unspecified',contract_size=0,evidence_count=0,estimate=None,recent_successes=(),compression_ratio=1):
        policy=self.policy;role=role or config.role;model=config.model_id
        model_policy=policy.get('models',{}).get(config.model,{}).get(model or '',{})
        role_policy=policy.get('roles',{}).get(role,policy.get('roles',{}).get(config.role,{}))
        role_policy={**role_policy,**policy.get('task_families',{}).get(task_family,{})}
        output=config.max_output_tokens;limits=[]
        for item in model_policy.get('limits',[])+policy.get('transport_limits',[])+policy.get('resource_limits',[]):
            if item.get('kind') not in {'PROVIDER_CONTEXT_LIMIT','PROVIDER_REQUEST_SIZE_LIMIT','GATEWAY_HARD_LIMIT','RUNTIME_MEMORY_LIMIT','USER_RESOURCE_CEILING'} or not item.get('source') or type(item.get('value')) is not int or item['value']<=0:
                raise ValueError('hard limit requires kind, positive value, units and a real source')
            if item.get('unit') not in {'tokens','bytes'}:raise ValueError('hard limit unit must be explicit')
            limits.append(copy.deepcopy(item))
        capacities=[x['value'] for x in limits if x['kind']=='PROVIDER_CONTEXT_LIMIT' and x['unit']=='tokens']
        capacity=min(capacities) if capacities else None
        if capacity is not None and output>=capacity:
            raise ContractError('PROVIDER_CONTEXT_LIMIT',details={'reason':'output reserve leaves no input capacity','source_limits':limits,'provider_dispatched':False,'failure_domain':'RESOURCE_LIMIT','correction_path_terminated':True})
        if model_policy.get('max_output_tokens') and output>model_policy['max_output_tokens']:
            raise ContractError('PROVIDER_CONTEXT_LIMIT',details={'reason':'requested output exceeds documented output maximum','source':model_policy.get('output_source'),'provider_dispatched':False,'failure_domain':'RESOURCE_LIMIT','correction_path_terminated':True})
        available=max(0,capacity-output) if capacity is not None else None
        complexity=1+role_policy.get('complexity_weight',0.2)*math.log1p(evidence_count+math.log1p(contract_size))
        history=[x for x in recent_successes if type(x) is int and x>0]
        history+=model_policy.get('recent_successful_input_tokens',{}).get(config.role,[])
        # Ratios tune a soft working set only. None is used as a universal cap.
        demand=(estimate or {}).get('upper',0)
        if history:base=statistics.median(history)*role_policy.get('history_growth_ratio',1.25)
        elif available is not None:base=available*role_policy.get('context_share',0.05)
        else:base=demand*role_policy.get('unknown_capacity_demand_ratio',0.8)
        recommended=max(1,math.ceil(base*complexity*max(compression_ratio,role_policy.get('minimum_compression_weight',0.25))))
        if available is not None:recommended=min(recommended,math.floor(available*(1-role_policy.get('headroom_ratio',0.1))))
        return {'kind':'AdaptiveContextEnvelope','provider':config.model,'requested_model':model,'bound_model':model,
            'actual_model':'NOT_OBSERVED_BEFORE_CALL','role':role,'task_family':task_family,'policy_hash':digest(policy),
            'recommended_input_envelope':recommended,'soft_budget':recommended,'expandable_range':[recommended,available],
            'output_reserve':output,'context_capacity':capacity,'actual_hard_ceiling':limits,
            'headroom_is_soft':True,'recent_success_sample_count':len(history),'contract_size_bytes':contract_size,
            'evidence_count':evidence_count,'complexity_factor':complexity,'compression_ratio':compression_ratio,
            'fallback_mode':'UNKNOWN_LIMIT_WITH_NATIVE_GATEWAY_GUARD' if capacity is None else 'SOURCE_BOUND_MODEL_CAPACITY',
            'token_estimate':estimate,'hard_limit_uses_byte_token_equivalence':False}

class ContextPacker:
    """Deterministic exact-value folding; protected facts are never truncated."""
    def __init__(self,policy=None):self.policy=copy.deepcopy(policy if policy is not None else load_policy())
    def select(self,items,soft_budget):
        weights=self.policy.get('relevance_weights',{'acceptance_links':5,'contract_links':4,'target_match':4,'failure_relevance':4,'recency':1,'uniqueness':1,'duplication':-2})
        strategy=self.policy.get('selection_algorithm','weighted_greedy')
        if strategy not in {'weighted_greedy','dependency_first'}:raise ValueError('unknown context relevance policy')
        ranked=[]
        for item in items:
            if not all(k in item for k in ('id','tier','value','ref')) or not item['ref']:raise ValueError('context item needs identity, tier, value, raw ref')
            required=item['tier']=='A' or item.get('required') is True
            score=sum(float(item.get(k,0))*v for k,v in weights.items())-float(item.get('dependency_distance',0))
            ranked.append((required,score,item))
        ranked.sort(key=lambda x:(not x[0],float(x[2].get('dependency_distance',0)) if strategy=='dependency_first' else -x[1],str(x[2]['id'])))
        included={};deferred=[];used=0;decisions=[]
        for required,score,item in ranked:
            size=estimate_tokens(encoded(item['value']),self.policy.get('token_estimation'))['upper']
            take=required or (item['tier']!='D' and used+size<=soft_budget)
            if take:included[item['id']]=copy.deepcopy(item['value']);used+=size
            else:deferred.append({'id':item['id'],'ref':item['ref'],'sha256':digest(item['value']),'tier':item['tier']})
            decisions.append({'id':item['id'],'included':take,'required':required,'score':score,'ref':item['ref'],'value_hash':digest(item['value'])})
        return {'included':included,'deferred':deferred}, {'algorithm':strategy,'decisions':decisions,'required_preserved':all(x['included'] for x in decisions if x['required'])}

    @staticmethod
    def _locate_context_items(prompt):
        """Find attention items in any supported location, returning the write-back path.

        The exchange path nests items under ``context.context_items``; the
        goal-driven Agent path can supply them at top-level ``context_items`` or
        under ``task_feedback.context_items``. Absent items return ``(None, None)``
        so packing is byte-for-byte identical to the no-attention baseline.
        """
        if isinstance(prompt, dict):
            if isinstance(prompt.get('context_items'), list):
                return prompt['context_items'], ('context_items',)
            ctx = prompt.get('context')
            if isinstance(ctx, dict) and isinstance(ctx.get('context_items'), list):
                return ctx['context_items'], ('context', 'context_items')
            tf = prompt.get('task_feedback')
            if isinstance(tf, dict) and isinstance(tf.get('context_items'), list):
                return tf['context_items'], ('task_feedback', 'context_items')
        return None, None

    @staticmethod
    def matches_audience(declaration, node_ids, requirement_refs):
        """Select the declared task or requirement audience before role validation."""
        tasks = set(declaration.get('task_refs', ()))
        requirements = set(declaration.get('requirement_refs', ()))
        return bool(not tasks and not requirements or tasks.intersection(node_ids)
                    or requirements.intersection(requirement_refs))

    @staticmethod
    def documents(root, requests, *, role, task_ref=None, max_files=4, max_bytes=12000,
                  max_source_bytes=1048576, already_loaded=()):
        """Select operator-declared advisory files; never expand model read authority.

        Budgets concern UTF-8 material bytes, not tokens. Formal contract inputs
        are supplied separately and cannot be dropped by this selection.
        """
        from pathlib import Path, PureWindowsPath
        import hashlib
        root=Path(root).resolve(); included=[]; audit=[]; seen=set(); hashes=set(); used=0; opened=0; source_bytes_read=0
        merged=[];by_path={}
        for declaration in requests:
            request=copy.deepcopy(declaration)
            if request.get('required') and not request.get('task_refs'):raise ValueError('required document needs explicit dependent task_refs')
            applicable=(role in request.get('roles',['agent','worker']) and
                (role=='agent' or not request.get('task_refs') or task_ref in request['task_refs']))
            if not applicable:merged.append(request);continue
            key=request['path']
            previous=by_path.get(key)
            if previous is None:
                by_path[key]=request;merged.append(request);continue
            fields=('summary','line_ranges')
            if (previous.get('mode','full')!=request.get('mode','full') or
                any(previous.get(field)!=request.get(field) for field in fields)):
                raise ValueError('DOCUMENT_DECLARATION_CONFLICT: '+key)
            if previous.get('sha256') and request.get('sha256') and previous['sha256']!=request['sha256']:
                raise ValueError('DOCUMENT_DECLARATION_CONFLICT: '+key)
            if request.get('sha256'):previous['sha256']=request['sha256']
            if previous.get('revision')!=request.get('revision'):
                if previous.get('revision') is None:
                    # A projection without a revision (e.g. project_document) adopts
                    # the bound declaration's revision rather than conflicting.
                    previous['revision']=request.get('revision')
                elif not previous.get('sha256'):
                    raise ValueError('DOCUMENT_DECLARATION_CONFLICT: unbound revision '+key)
                else:
                    previous['declaration_revisions']=list(dict.fromkeys([*previous.get('declaration_revisions',[previous.get('revision')]),request.get('revision')]))
            previous['required']=bool(previous.get('required') or request.get('required'))
            for field in ('roles','task_refs','requirement_refs'):
                previous[field]=list(dict.fromkeys([*previous.get(field,[]),*request.get(field,[])]))
            previous['roles']=previous.get('roles') or ['agent','worker']
            purposes=list(dict.fromkeys(filter(None,[previous.get('file_purpose'),request.get('file_purpose')])))
            if purposes:previous['file_purpose']='; '.join(purposes)
        requests=merged
        for request in requests:
            name=request['path']; mode=request.get('mode','full')
            row={'path':name,'mode':mode,'requested':True,'loaded_bytes':0,'expected_sha256':request.get('sha256'),
                 'required':request.get('required',False),'task_refs':request.get('task_refs',[])}
            if row['required'] and not row['task_refs']:raise ValueError('required document needs explicit dependent task_refs')
            audit.append(row)
            def omit(reason):row.update(status='OMITTED',reason=reason)
            if role not in request.get('roles',['agent','worker']):omit('IRRELEVANT_ROLE');continue
            if request.get('task_refs') and task_ref not in request['task_refs'] and role!='agent':
                omit('IRRELEVANT_TASK');continue
            # Workers receive only explicitly task-related documents.
            if role=='worker' and not request.get('task_refs') and mode!='reference':
                omit('NO_TASK_BINDING');continue
            if name in seen:omit('DUPLICATE_PATH');continue
            seen.add(name)
            relative=Path(name); target=(root/relative).resolve()
            if relative.is_absolute() or PureWindowsPath(name).drive or '..' in relative.parts or not target.is_relative_to(root):
                omit('OUTSIDE_SCOPE');continue
            if any(x.is_symlink() for x in [root/relative,*(root/relative).parents] if x.is_relative_to(root)):
                omit('SYMLINK');continue
            if not target.is_file():omit('MISSING');continue
            if mode not in {'full','snippet','summary','reference'}:omit('INVALID_MODE');continue
            if opened>=max_files:omit('FILE_BUDGET');continue
            if target.stat().st_size>max_source_bytes:omit('SOURCE_BYTE_BUDGET');continue
            loaded=already_loaded.get(name) if isinstance(already_loaded,dict) else None
            if isinstance(loaded,dict):loaded=loaded.get('sha256')
            # Formal delivery does not consume the advisory material budget, but
            # must still pass bounded source reading and current-byte verification.
            claimed_current=bool(request.get('sha256')) and loaded==request['sha256']
            if mode=='full' and target.stat().st_size>max_bytes-used and not claimed_current:
                omit('BYTE_BUDGET');continue
            # Bound attempted reads, including stale and duplicate files.
            opened+=1
            try:
                with target.open('rb') as handle:raw=handle.read(max_source_bytes+1)
            except OSError:omit('UNREADABLE');continue
            source_bytes_read+=len(raw);row['source_bytes_read']=len(raw)
            if len(raw)>max_source_bytes:omit('SOURCE_BYTE_BUDGET');continue
            sha=hashlib.sha256(raw).hexdigest();row['sha256']=sha;row['source_bytes']=len(raw)
            if request.get('sha256') and request['sha256']!=sha:omit('STALE_VERSION');continue
            if loaded==sha and request.get('sha256')==sha:
                omit('FORMAL_INPUT_ALREADY_LOADED');continue
            if sha in hashes and not row['required']:omit('DUPLICATE_CONTENT');continue
            try:content=raw.decode('utf-8')
            except UnicodeError:omit('NON_TEXT');continue
            if mode=='snippet':
                ranges=request.get('line_ranges',[]);lines=content.splitlines(keepends=True)
                if not ranges or any(len(r)!=2 or not all(type(n) is int for n in r) or r[0]<1 or r[1]<r[0] for r in ranges):
                    omit('INVALID_RANGES');continue
                content=''.join(line for i,line in enumerate(lines,1) if any(a<=i<=b for a,b in ranges))
            elif mode=='summary':
                if not request.get('sha256') or not isinstance(request.get('summary'),str):
                    omit('UNBOUND_SUMMARY');continue
                content=request['summary']
            elif mode=='reference':content=''
            size=len(content.encode('utf-8'))
            if used+size>max_bytes:omit('BYTE_BUDGET');continue
            hashes.add(sha);used+=size
            row.update(status='LOADED' if content else 'REFERENCE',reason='SELECTED',loaded_bytes=size)
            included.append({'path':name,'sha256':sha,'mode':mode,'content':content,
                             'authority':'ADVISORY_ONLY','line_ranges':request.get('line_ranges',[]),
                             **{key:request[key] for key in ('file_purpose','revision','declaration_revisions','requirement_refs') if key in request}})
        missing=[row for row in audit if row['required'] and row['reason'] not in {'IRRELEVANT_ROLE','IRRELEVANT_TASK','FORMAL_INPUT_ALREADY_LOADED'}
                 and row['status']!='LOADED']
        return {'materials':included,'audit':audit,'missing_required':missing,'loaded_bytes':used,'source_bytes_read':source_bytes_read,
                'budget':{'max_files':max_files,'max_bytes':max_bytes},
                'authority':'Documents cannot change goals, contracts, permissions or acceptance.'}

    @staticmethod
    def restore(packed):
        doc=copy.deepcopy(packed);pool=doc.pop('context_values',{})
        def walk(x):
            if isinstance(x,dict):
                if set(x)=={'$context_ref'}:return walk(copy.deepcopy(pool[x['$context_ref']]))
                return {k:walk(v) for k,v in x.items()}
            if isinstance(x,list):return [walk(v) for v in x]
            return x
        return walk(doc)
    def fold(self,prompt):
        doc=copy.deepcopy(prompt);counts={};values={}
        def reserved(x):
            return isinstance(x,dict) and ('$context_ref' in x or 'context_values' in x or any(reserved(v) for v in x.values())) or isinstance(x,list) and any(reserved(v) for v in x)
        if reserved(doc):return doc,{'removed_duplicate_bytes':0,'folded_values':0,'reason':'literal reserved keys preserved; no folding'}
        def visit(x):
            if isinstance(x,(dict,list,str)) and x:
                key=encoded(x);counts[key]=counts.get(key,0)+1;values[key]=x
            if isinstance(x,dict):
                for value in x.values():visit(value)
            elif isinstance(x,list):
                for value in x:visit(value)
        visit(doc);pool={};chosen={}
        # Use net encoding benefit instead of a fixed "large string" threshold.
        for key,count in sorted(counts.items(),key=lambda x:(-len(x[0]),x[0])):
            ident='v'+digest(values[key])[:16];ref={'$context_ref':ident}
            saving=(count-1)*len(key.encode('utf8'))-count*byte_size(ref)-len(ident)-8
            if count>1 and saving>0:chosen[key]=ident
        def walk(x):
            key=encoded(x)
            if key in chosen:
                ident=chosen[key];pool[ident]=copy.deepcopy(values[key]);return {'$context_ref':ident}
            if isinstance(x,dict):return {k:walk(v) for k,v in x.items()}
            if isinstance(x,list):return [walk(v) for v in x]
            return x
        packed=walk(doc)
        if pool:packed['context_values']=pool
        if byte_size(packed)>=byte_size(doc):return doc,{'removed_duplicate_bytes':0,'folded_values':0}
        assert self.restore(packed)==doc
        return packed,{'removed_duplicate_bytes':byte_size(doc)-byte_size(packed),'folded_values':len(pool),
            'folding_rule':'$context_ref resolves to exact value in context_values; no semantic loss'}
    def assemble(self,system,prompt,config,*,recent_successes=(),tokenizer=None):
        policy=self.policy;before=byte_size(prompt)+len(system.encode('utf8'))
        original_estimate=estimate_tokens(system+encoded(prompt),policy.get('token_estimation'),tokenizer)
        context=prompt.get('context',{});role='repair' if context.get('failed_acceptance_ids') or context.get('failures') else config.role
        contracts=context.get('public_contracts') or prompt.get('tables',{}).get('public_contract_registry',{})
        before_envelope=AdaptiveContextEnvelope(policy).derive(config,role=role,task_family=context.get('task_family',context.get('kind','semantic')),
            contract_size=byte_size(contracts),evidence_count=len(context.get('failures',[]))+len(context.get('failed_acceptance_ids',[])),
            estimate=original_estimate,recent_successes=recent_successes)
        selected=copy.deepcopy(prompt);selection=None
        context_items, items_path = self._locate_context_items(prompt)
        if context_items is not None:
            # Dynamic attention: rank optional candidate information under the
            # sourced soft budget, preserving tier-A hard facts. Mandatory facts
            # (goal/contracts/failures/acceptance) live outside context_items and
            # are never dropped. The selection evidence stays in this receipt.
            included, selection = self.select(context_items, before_envelope['soft_budget'])
            node = selected
            for key in items_path[:-1]:
                node = node.setdefault(key, {})
            node[items_path[-1]] = included
        packed,dedup=self.fold(selected)
        added_rule=' Resolve each $context_ref using the exact value in context_values. References are lossless aliases, not missing facts.' if dedup['folded_values'] else ''
        packed_system=system+added_rule
        after=byte_size(packed)+len(packed_system.encode('utf8'))
        if after>byte_size(selected)+len(system.encode('utf8')):
            packed=selected;packed_system=system;after=byte_size(selected)+len(system.encode('utf8'))
            dedup={'removed_duplicate_bytes':0,'folded_values':0,'reason':'alias instruction overhead exceeds savings'}
        estimated=estimate_tokens(packed_system+encoded(packed),policy.get('token_estimation'),tokenizer)
        envelope=AdaptiveContextEnvelope(policy).derive(config,role=role,task_family=before_envelope['task_family'],contract_size=byte_size(contracts),
            evidence_count=before_envelope['evidence_count'],estimate=estimated,recent_successes=recent_successes,compression_ratio=after/max(before,1))
        events=[]
        if original_estimate['upper']>before_envelope['soft_budget']:events+=['SOFT_BUDGET_EXCEEDED','CONTEXT_REPACK_REQUIRED']
        if estimated['upper']>envelope['soft_budget']:
            events.append('CONTEXT_EXPANSION_ALLOWED');envelope['soft_budget']=estimated['upper']
        receipt={'kind':'RequestPackingReceipt','before_bytes':before,'after_bytes':after,'dedup':dedup,
            'old_token_estimate':original_estimate,'token_estimate':estimated,'envelope_before':before_envelope,'envelope':envelope,
            'events':events,'critical_context_preserved':(self.restore(packed) if dedup['folded_values'] else packed)==selected and (selection is None or selection['required_preserved']),
            'relevance_selection':selection,'retained_prompt_hash':digest(selected),
            'context_projection_policy':'typed public artifact fields/pages; original sha256 and refs preserved; required fields untrimmed',
            'serialized_components':{key:{'bytes':byte_size(value),'estimate':estimate_tokens(encoded(value),policy.get('token_estimation'),tokenizer)} for key,value in selected.items()},
            'packing_policy':'exact benefit-based deduplication; current goal/contracts/failures/artifact identities/raw refs are mandatory',
            'transport_metric':'system + user bytes; native gateway validates full serialized HTTP payload',
            'provider_dispatched':False}
        for limit in envelope['actual_hard_ceiling']:
            excess=after>limit['value'] if limit['unit']=='bytes' else (estimated['exact'] and estimated['upper']+config.max_output_tokens>limit['value'])
            if excess:
                raise ContractError(limit['kind'],details={'failure_domain':'RESOURCE_LIMIT','source':limit['source'],'limit':limit,
                    'packing_receipt':receipt,'correction_path_terminated':True,'provider_dispatched':False})
        if envelope['context_capacity'] and estimated['upper']+config.max_output_tokens>envelope['context_capacity'] and not estimated['exact']:
            receipt['events'].append('UNKNOWN_LIMIT');receipt['token_uncertainty']='estimate crosses documented capacity; not a proven token-limit violation; native provider guard remains authoritative'
        return packed_system,packed,receipt

class ContextReferenceResolver:
    """Explicit public, scoped views only. Never opens model-supplied paths."""
    OPERATIONS={'request_more_context','fetch_contract','fetch_artifact','fetch_evidence','fetch_dependency_result'}
    REQUEST_FIELDS=frozenset({'context_operation','ref','reason'})
    REQUEST_METADATA={'schema_version':{'const':'1.0'},
                      'summary':{'type':'string','maxLength':500}}
    def __init__(self,entries):self.entries=copy.deepcopy(entries)
    # These formal/current fields are never silently shortened to make a
    # request fit. Oversized mandatory material must fail normal wire preflight.
    REQUIRED_FIELDS=frozenset({'goal','root_goal','overall_goal','requirements','constraints',
        'hard_constraints','user_stories','user_story','project_intent','goal_acceptance','revisions',
        'source_identity','document_identities','required_documents','active_revision',
        'current_revision','revision','project_id','run_id','source_id','sha256','version',
        'depends_on','dependencies','necessary_preconditions','current_failure','failures',
        'rejection','last_rejection','error','runtime_constraints','protected_inputs'})
    PAGE_ITEMS=8
    PAGE_CHARS=1800
    def _reference(self,value,origin,pointer):
        ref=self.entries[origin]['kind']+':page:'+digest([origin,pointer,value])
        if ref not in self.entries:
            self.entries[ref]={'public':True,'kind':self.entries[origin]['kind'],
                'description':'Typed page '+pointer,'value':copy.deepcopy(value),
                'origin_ref':origin,'pointer':pointer}
        return {'ref':ref,'sha256':digest(value),'value_type':type(value).__name__,
                'bytes':byte_size(value),'source_ref':origin,'field':pointer}
    def _view(self,value,origin,pointer='',depth=0):
        if byte_size(value)<=2400:return copy.deepcopy(value)
        if isinstance(value,dict):
            # Authorized file wrappers retain the original file hash/path; JSON
            # is parsed only for a typed advisory projection, never rewritten.
            if isinstance(value.get('content'),str) and depth==0:
                try:content=json.loads(value['content'])
                except (ValueError,TypeError):content=None
                if isinstance(content,(dict,list)):
                    return {**{k:v for k,v in value.items() if k!='content'},
                        'content_encoding':'JSON_TYPED_PROJECTION',
                        'content':self._view(content,origin,pointer+'/content',depth+1)}
            required={k:copy.deepcopy(v) for k,v in value.items() if k in self.REQUIRED_FIELDS}
            rest=[k for k in value if k not in required]
            fields=dict(required)
            for key in rest[:self.PAGE_ITEMS]:
                item=value[key]
                fields[key]=(copy.deepcopy(item) if byte_size(item)<=600 else
                             {'context_page':self._reference(item,origin,pointer+'/'+key)})
            remaining={k:value[k] for k in rest[self.PAGE_ITEMS:]}
            result={'projection_kind':'object_fields','fields':fields,'total_fields':len(value),
                    'retained_required_fields':sorted(required)}
            if remaining:result['next_page']=self._reference(remaining,origin,pointer+'/remaining')
            return result
        if isinstance(value,(list,tuple)):
            page=[copy.deepcopy(v) if byte_size(v)<=600 else
                  {'context_page':self._reference(v,origin,pointer+'/'+str(i))}
                  for i,v in enumerate(value[:self.PAGE_ITEMS])]
            result={'projection_kind':'array_page','items':page,'total_items':len(value)}
            if len(value)>self.PAGE_ITEMS:result['next_page']=self._reference(value[self.PAGE_ITEMS:],origin,pointer+'/remaining')
            return result
        if isinstance(value,str):
            result={'projection_kind':'text_page','text':value[:self.PAGE_CHARS],
                    'total_chars':len(value),'page_chars':min(len(value),self.PAGE_CHARS)}
            if len(value)>self.PAGE_CHARS:result['next_page']=self._reference(value[self.PAGE_CHARS:],origin,pointer+'/remaining')
            return result
        return copy.deepcopy(value)
    def project(self,ref):
        item=self.entries[ref];value=item['value']
        projected=self._view(value,ref) if item['kind']!='contract' and byte_size(value)>6000 else copy.deepcopy(value)
        return {'ref':ref,'kind':item['kind'],'value':projected,'sha256':digest(value),
                'bytes':byte_size(value),'projected_bytes':byte_size(projected),
                'projection_reason':'typed fields/pages before serialization; original authorized record unchanged',
                'origin_ref':item.get('origin_ref',ref),'pointer':item.get('pointer','')}
    def catalog(self):return [{'ref':k,'kind':v['kind'],'description':v.get('description',''),'sha256':digest(v['value'])} for k,v in sorted(self.entries.items()) if v.get('public') is True]
    def request_schema(self, excluded=()):
        catalog=[row for row in self.catalog() if row['ref'] not in excluded]
        choices=[]
        for operation in sorted(self.OPERATIONS):
            refs=[row['ref'] for row in catalog if operation=='request_more_context' or operation=='fetch_'+row['kind']]
            if refs:
                choices.append({'type':'object','additionalProperties':False,
                    'required':['context_operation','ref','reason'],'properties':{
                    'context_operation':{'const':operation},'ref':{'enum':refs},
                    'reason':{'type':'string','minLength':1},**self.REQUEST_METADATA}})
        return {'anyOf':choices} if choices else None

    def resolve(self,packet):
        fields=set(packet)
        if (not self.REQUEST_FIELDS<=fields<=self.REQUEST_FIELDS|self.REQUEST_METADATA.keys()
                or packet.get('schema_version','1.0')!='1.0'
                or not isinstance(packet.get('summary',''),str) or len(packet.get('summary',''))>500
                or packet['context_operation'] not in self.OPERATIONS
                or not isinstance(packet['reason'],str) or not packet['reason'].strip()):
            raise ContractError('INVALID_CONTEXT_EXPANSION_REQUEST')
        item=self.entries.get(packet['ref'])
        if not item or item.get('public') is not True:raise ContractError('CONTEXT_REF_NOT_AUTHORIZED')
        if packet['context_operation']!='request_more_context' and packet['context_operation']!='fetch_'+item['kind']:
            raise ContractError('CONTEXT_REF_KIND_MISMATCH',fields=('context_operation','ref'),details={'ref':packet['ref'],'actual_operation':packet['context_operation'],'allowed_operations':sorted({'request_more_context','fetch_'+item['kind']} & self.OPERATIONS)})
        return {**self.project(packet['ref']),'reason':packet['reason']}
