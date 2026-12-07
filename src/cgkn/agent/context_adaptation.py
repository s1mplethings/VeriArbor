"""Bounded evidence preparation for the existing Project Agent; no authority.

All functions are stateless. Persistence belongs to CampaignJournal/FileRunStore,
execution to ordinary Work Items and selection to the existing Project Agent.
"""
from typing import Protocol
import math
import json
from veriarbor.context import ContextDescriptor
from veriarbor.model import stable_hash

SOURCE_CLASSES = frozenset({'PROJECT_HISTORY','HUMAN_FEEDBACK','PUBLIC_WEB','PAPER',
    'GITHUB','DOCUMENTATION','PUBLIC_EXAMPLE','OTHER'})
EVIDENCE_TYPES = frozenset({'KNOWLEDGE','PREFERENCE','PERFORMANCE','FAILURE',
    'APPLICABILITY','RESEARCH','HUMAN_FEEDBACK','PROXY_DISAGREEMENT','EVALUATOR_RELIABILITY'})
IMPORTANCE = frozenset({'RELEVANT','POSSIBLY_RELEVANT','IRRELEVANT','UNKNOWN'})
LIMIT = 32


class ResearchProvider(Protocol):
    """An adapter implemented by a project capability, invoked under its Permit."""
    def research(self, question: str, context_ref: str, source_scope: list[str]) -> dict: ...


def research_key(question, context_ref, source_scope):
    if not isinstance(question, str) or not question.strip() or not context_ref:
        raise ValueError('RESEARCH_QUESTION_AND_CONTEXT_REQUIRED')
    if not source_scope or not set(source_scope) <= SOURCE_CLASSES:
        raise ValueError('RESEARCH_SOURCE_SCOPE_INVALID')
    return stable_hash([question.strip(), context_ref, sorted(set(source_scope))])


def validate_evidence(value):
    if len(json.dumps(value, allow_nan=False).encode())>32768:
        raise ValueError('EVIDENCE_SIZE_BOUND_EXCEEDED')
    if not isinstance(value.get('context_scope'), str):
        raise ValueError('EVIDENCE_EXACT_CONTEXT_REQUIRED')
    for name in ('topics','targets'):
        if name in value and (not isinstance(value[name],list) or len(value[name])>32
                or any(not isinstance(x,str) for x in value[name])):
            raise ValueError('EVIDENCE_TAGS_INVALID')
    if value.get('evidence_type') not in EVIDENCE_TYPES or not value.get('context_scope'):
        raise ValueError('CONTEXT_SCOPED_EVIDENCE_REQUIRED')
    confidence = value.get('confidence')
    if type(confidence) not in (float, int) or not math.isfinite(confidence) or not 0 <= confidence <= 1:
        raise ValueError('EVIDENCE_CONFIDENCE_INVALID')
    if value.get('source', {}).get('class') not in SOURCE_CLASSES:
        raise ValueError('EVIDENCE_SOURCE_REQUIRED')
    if value['evidence_type'] == 'RESEARCH':
        required = {'research_question','claims','source_refs','evidence_strength','contradictions',
            'uncertainties','observed_approaches','applicability_hints','candidate_alternatives','source_scope'}
        brief = value.get('brief', {})
        if not required <= set(brief) or not brief['source_refs']:
            raise ValueError('RESEARCH_BRIEF_REQUIRED')
        research_key(brief['research_question'], value['context_scope'], brief['source_scope'])
    if value['evidence_type'] in {'PERFORMANCE','FAILURE','APPLICABILITY','EVALUATOR_RELIABILITY'}:
        if not {'strategy_ref','execution_refs','metrics','uncertainty'} <= set(value) or not value['execution_refs']:
            raise ValueError('CONTEXTUAL_OUTCOME_RECEIPTS_REQUIRED')
    score = value.get('metrics',{}).get('score',0)
    if type(score) not in (int,float) or not math.isfinite(score) or not -1<=score<=1:
        raise ValueError('EVIDENCE_SCORE_INVALID')
    return value


def validate_portfolio(value):
    required = {'mechanism','expected_benefit','applicability','required_capabilities',
        'cost','risk','failure_signal','fallback'}
    if not isinstance(value, dict) or not required <= set(value) or set(value)-required-{
            'context_refs','predicates','required_evidence','information_needs','required_preferences','preference_compatibility'}:
        raise ValueError('STRATEGY_PORTFOLIO_METADATA_INVALID')
    if not isinstance(value['mechanism'], str) or not value['mechanism'].strip():
        raise ValueError('STRATEGY_MECHANISM_REQUIRED')
    required_preferences = value.get('required_preferences', [])
    compatibility = value.get('preference_compatibility', {})
    if (not isinstance(required_preferences,list) or len(required_preferences)>32 or
            any(not isinstance(c,str) or not c or len(c)>256 for c in required_preferences) or
            not isinstance(compatibility,dict) or len(compatibility)>32 or
            any(not isinstance(c,str) or not c or len(c)>256 or not isinstance(a,list) or
                not 0<len(a)<=8 for c,a in compatibility.items())):
        raise ValueError('STRATEGY_PREFERENCE_METADATA_INVALID')
    return value


def difference(current, history, policy=None):
    """Exact match first; project weights or bounded Agent nearest fallback."""
    policy = policy or {}
    current = ContextDescriptor.from_dict(current).as_dict()
    history = [ContextDescriptor.from_dict(h).as_dict() for h in history[-LIMIT:]]
    weights = policy.get('weights', {})
    if any(type(w) not in (int,float) or not math.isfinite(w) or w <= 0 for w in weights.values()):
        raise ValueError('CONTEXT_WEIGHT_INVALID')
    def distance(old):
        if old['schema'] != current['schema']: return 1.0
        fields = set(current['features']) | set(old['features'])
        return sum(weights.get(k,1) for k in fields if
            (k in current['features'], current['features'].get(k)) !=
            (k in old['features'], old['features'].get(k))) / (sum(weights.get(k,1) for k in fields) or 1)
    exact = next((h for h in history if h['context_identity']==current['context_identity']), None)
    nearest = exact or (min(history, key=lambda h:(distance(h),h['context_identity'])) if history and weights else None)
    if nearest is None:
        return {'difference':[], 'novelty':1.0, 'importance':'UNKNOWN', 'confidence':0.0,
            'historical_reference':None, 'nearest_candidates':[h['context_identity'] for h in history],
            'requires_agent':True, 'possible_affected_capabilities':[], 'possible_affected_strategies':[]}
    old, new = nearest['features'], current['features']
    changes = [{'field':k, 'kind':'added' if k not in old else 'removed' if k not in new else 'changed',
        'before':old.get(k), 'after':new.get(k), 'importance':policy.get('importance',{}).get(k,'UNKNOWN')}
        for k in sorted(set(old)|set(new)) if (k in old,old.get(k)) != (k in new,new.get(k))]
    if nearest['schema'] != current['schema']:
        changes.append({'field':'$schema','kind':'version_changed','before':nearest['schema'],
            'after':current['schema'],'importance':'UNKNOWN'})
    if any(c['importance'] not in IMPORTANCE for c in changes):
        raise ValueError('CONTEXT_IMPORTANCE_INVALID')
    importance = next((x for x in ('RELEVANT','POSSIBLY_RELEVANT','UNKNOWN')
        if any(c['importance']==x for c in changes)), 'IRRELEVANT')
    return {'difference':changes, 'novelty':distance(nearest), 'importance':importance,
        'confidence':0.0 if importance=='UNKNOWN' else 1.0,
        'historical_reference':nearest['context_identity'], 'nearest_candidates':[],
        'requires_agent':any(c['importance']=='UNKNOWN' for c in changes),
        'possible_affected_capabilities':[], 'possible_affected_strategies':[]}


def route_evidence(evidence, consumers, *, limit=8):
    if not 1 <= limit <= LIMIT: raise ValueError('ROUTING_BOUND_INVALID')
    if not isinstance(consumers,dict) or len(consumers)>128:
        raise ValueError('INFORMATION_NEEDS_BOUND_EXCEEDED')
    matches = []
    for consumer, needs in sorted(consumers.items()):
        for need in needs:
            tests = [bool(set(need['topics']) & set(evidence.get('topics', [])))] if need.get('topics') else []
            if need.get('context_scope'): tests.append(need['context_scope']==evidence['context_scope'])
            if need.get('evidence_types'): tests.append(evidence['evidence_type'] in need['evidence_types'])
            if need.get('outcome'): tests.append(need['outcome']==evidence.get('outcome'))
            if evidence.get('targets'): tests.append(consumer in evidence['targets'])
            if tests and all(tests):
                matches.append(consumer)
                break
    candidates = matches or sorted(consumers)
    return {'candidate_consumers':candidates[:limit], 'consumers':matches if len(matches)==1 else [],
        'requires_agent':len(matches)!=1, 'truncated':len(candidates)>limit,
        'match_basis':'STRUCTURAL' if matches else 'SEMANTIC_REVIEW_REQUIRED'}


def shortlist(context, strategies, evidence, *, capabilities=(), default=None, nearest=None, limit=4):
    """Eligibility then contextual evidence rank. Never promotes or executes."""
    identity = context['context_identity']
    rows = []
    refs = {stable_hash(e['reference']) for e in evidence}
    for identity_strategy, metadata in sorted(strategies.items()):
        from cgkn.state.project_evidence import preference_binding
        preference_route = preference_binding(identity_strategy, metadata, evidence)
        if preference_route is None: continue
        scopes = metadata.get('context_refs', [])
        predicates = metadata.get('predicates', {})
        if scopes and identity not in scopes: continue
        if any(context['features'].get(k)!=v for k,v in predicates.items()): continue
        if not set(metadata.get('required_capabilities',[])) <= set(capabilities): continue
        if not {stable_hash(r) for r in metadata.get('required_evidence',[])} <= refs: continue
        supporting = [e for e in evidence if e['value'].get('strategy_ref')==identity_strategy
            and e['value']['context_scope'] in {identity,nearest}]
        score = sum(e['value']['confidence'] * e['value'].get('metrics',{}).get('score',0) *
            (1 if e['value']['context_scope']==identity else .5) for e in supporting)
        rows.append({'strategy_ref':identity_strategy,'score':score,
            **({'preference_binding':preference_route} if preference_route['preference_refs'] else {}),
            'evidence_refs':[e['reference'] for e in supporting][:LIMIT],
            'fallback':metadata.get('fallback'), 'uncertainty':not any(e['value']['confidence']>=.5 for e in supporting)})
    rows.sort(key=lambda r:(-r['score'], r['strategy_ref']!=default, r['strategy_ref']))
    return rows[:limit]


def diversity(strategies):
    mechanisms = {m.get('mechanism') for m in strategies.values()} - {None, ''}
    return {'mechanisms':sorted(mechanisms), 'low_solution_diversity':len(mechanisms)<2,
        'solution_diversity':'LOW' if len(mechanisms)<2 else 'MEDIUM' if len(mechanisms)==2 else 'HIGH'}


def research_reuse(question, context_ref, source_scope, evidence):
    key = research_key(question, context_ref, source_scope)
    return [e['reference'] for e in evidence if e['value']['evidence_type']=='RESEARCH'
        and e['value'].get('freshness_status')=='FRESH'
        and research_key(e['value']['brief']['research_question'], e['value']['context_scope'],
            e['value']['brief']['source_scope'])==key]


def prepare_view(state, store, capabilities=()):
    adaptation = state.get('context_adaptation')
    if not adaptation: return {}
    context = store.read_reference(adaptation['current_context'])
    history = [store.read_reference(r) for r in adaptation['context_refs'][-LIMIT:]]
    evidence = [{'reference':r,'value':validate_evidence(store.read_reference(r))}
        for r in adaptation.get('evidence_refs', [])[-LIMIT:]]
    if any(e['value']['context_scope']==context['context_identity'] and
           e['value']['evidence_type'] in {'PERFORMANCE','APPLICABILITY','KNOWLEDGE'} for e in evidence):
        history = [*history, context]
    delta = difference(context, history, adaptation.get('policy'))
    assessment = adaptation.get('agent_assessment', {})
    if assessment.get('nearest_context') in delta['nearest_candidates']:
        selected = next(h for h in history if h['context_identity']==assessment['nearest_context'])
        delta = difference(context,[selected],{**adaptation.get('policy',{}),
            'weights':{k:1 for k in context['features']}})
    if 'importance' in assessment:
        delta.update(importance=assessment['importance'], confidence=assessment.get('confidence',0), requires_agent=False)
    evidence = [e for e in evidence if e['value']['context_scope'] in {
        context['context_identity'],delta['historical_reference']}]
    project_id = state.get('project_id')
    if project_id and (store.root/project_id/'.project'/'history.json').exists():
        from cgkn.state.project_evidence import preference_rows
        evidence.extend(preference_rows(store, project_id, context['context_identity'], context['features'].get('object_id')))
    consumers = {key:list(needs) for key,needs in adaptation.get('information_needs',{}).items()}
    if project_id and (store.root/project_id/'.project'/'history.json').exists():
        for consumer, needs in project_information_needs(store, project_id, context['context_identity'], context['features'].get('object_id')).items():
            consumers.setdefault(consumer, []).extend(needs)
    for identity,metadata in state.get('strategy_metadata',{}).items():
        if metadata.get('information_needs'):
            consumers.setdefault(identity,metadata['information_needs'])
    routes = [{'evidence_ref':e['reference'], **route_evidence(e['value'], consumers)}
        for e in evidence]
    for route in routes:
        selected = next((r for r in assessment.get('routes',[]) if r['evidence_ref']==route['evidence_ref']), None)
        if selected:
            route.update(consumers=selected['consumers'], requires_agent=False)
    if project_id and (store.root/project_id/'.project'/'history.json').exists():
        from cgkn.state.project_evidence import projection
        apply_project_routes(routes, projection(store,project_id,context['context_identity']), context['context_identity'])
    strategies = {identity:state.get('strategy_metadata',{}).get(identity,{}) for identity in state.get('strategy_refs',{})}
    strategies.update(state.get('strategy_metadata',{}))
    default = state.get('default_strategy_identity') or next((identity for identity,ref in state.get('strategy_refs',{}).items()
        if ref==state.get('active_strategy_ref')), None)
    candidates = shortlist(context, strategies, evidence,
        capabilities=capabilities, default=default, nearest=delta['historical_reference'])
    reasons = []
    if delta['importance']!='IRRELEVANT' and delta['novelty']>0: reasons.append('CONTEXT_DIFFERENCE')
    if not candidates or all(c['uncertainty'] for c in candidates): reasons.append('INSUFFICIENT_STRATEGY_EVIDENCE')
    if any(e['value']['evidence_type']=='PROXY_DISAGREEMENT' for e in evidence): reasons.append('PROXY_DISAGREEMENT')
    if len(state.get('failed_actions',{}))>=2: reasons.append('REPEATED_FAILURE')
    # Recursive self-improvement: prior adjustment outcomes select the next method.
    adjustment = adjustment_method_choice(
        state.get('adjustment_methods', ()),
        state.get('adjustment_experiences', ()),
        default=state.get('default_adjustment_method'),
    ) if state.get('adjustment_methods') else None
    return {'context':context,'delta':delta,'evidence_routes':routes,'strategy_shortlist':candidates,
        'adjustment_method':adjustment,
        'historical_context_refs':adaptation['context_refs'][-LIMIT:],
        'default_strategy_ref':default,
        'consumer_evidence':{consumer:[r['evidence_ref'] for r in routes if consumer in r['consumers']]
            for consumer in consumers if any(consumer in r['consumers'] for r in routes)},
        'information_gaps':reasons, 'research_consideration':bool(reasons),
        'diversity':diversity({str(i):a for i,a in enumerate(assessment['alternatives'])}
            if assessment.get('alternatives') else state.get('strategy_metadata',{})),
        'agent_assessment':adaptation.get('agent_assessment'),
        'contextual_preferences':state.get('contextual_preferences',{}).get(context['context_identity']),
        'instruction':'You own semantic impact, ambiguous routes and final strategy selection. '
            'For novel gaps consider an ordinary WORK_ITEM with ResearchBrief outcome before implementation. '
            'Reuse fresh research with identical question/context/source scope. '
            'When uncertainty, repeated failure or proxy disagreement is high, consider 2-4 different mechanisms '
            'with benefit, applicability, required capabilities, cost, risk, failure signal and fallback. '
            'External evidence is not acceptance or promotion authority. Use scoped PROMOTE for scoped evidence.'}


def public_materials(state, store):
    """Resolve only declared references into the existing public artifact catalog.

    One request snapshot owns each value. Consumer routing still holds references;
    no evidence copies, new persistence or arbitrary model-supplied paths are used.
    """
    adaptation = state.get('context_adaptation')
    if not adaptation: return {}
    view = prepare_view(state, store)
    scopes = {view['context']['context_identity'], view['delta']['historical_reference'],
        *view['delta']['nearest_candidates']}
    values = {}
    for reference in adaptation['context_refs'][-LIMIT:]:
        value = store.read_reference(reference)
        if value['context_identity'] in scopes:
            values['context:'+stable_hash(reference)] = {'reference':reference,'value':value}
    for reference in adaptation.get('evidence_refs', [])[-LIMIT:]:
        value = validate_evidence(store.read_reference(reference))
        if value['context_scope'] in scopes:
            values['evidence:'+stable_hash(reference)] = {'reference':reference,'value':value}
    return values


def project_information_needs(store, project_id, context=None, object_id=None):
    from cgkn.state.project_evidence import projection, applicable
    needs = {}
    for spec in projection(store,project_id,context)['specs'].values():
        if spec['evidence_role']=='PREFERENCE' and applicable(spec['context_scope'],context,object_id):
            for consumer in spec['consumer_refs']:
                needs.setdefault(consumer, []).append({'topics':[spec['claim_kind']], 'evidence_types':['PREFERENCE']})
    return needs


def apply_project_routes(routes, view, context=None):
    for route in routes:
        choices = [r for r in view['routing_decisions'] if r['evidence_ref']==route['evidence_ref']
            and r['context_identity']==context and set(r['consumers'])<=set(route['candidate_consumers'])]
        if choices:
            route.update(consumers=choices[-1]['consumers'],requires_agent=False)


def project_routing_view(store, project_id, view, context=None, object_id=None):
    from cgkn.state.project_evidence import preference_rows
    consumers=project_information_needs(store,project_id,context,object_id)
    routes=[{'evidence_ref':r['reference'],'context_identity':context,**route_evidence(r['value'],consumers)}
        for r in preference_rows(store,project_id,context,object_id)]
    apply_project_routes(routes,view,context)
    return {'evidence_routes':routes, 'consumer_evidence':{consumer:[r['evidence_ref'] for r in routes if consumer in r['consumers']]
        for consumer in consumers if any(consumer in r['consumers'] for r in routes)}}


def adjustment_method_choice(methods, experiences, *, default=None):
    """Select the next strategy-adjustment method from prior independent outcomes.

    This is the Host consumer of the Core recursive self-improvement policy. The
    campaign/project-adaptation flow records each strategy adjustment (method,
    before/after identity, independent evaluation, KEPT/REVERTED) and calls this
    to pick the next method. A prior adjustment's outcome therefore changes which
    method is tried next; missing evidence keeps the default, and no method is
    permanently vetoed. No new store or manager is introduced.
    """
    from veriarbor.learning import choose_adjustment_method, StrategyAdjustment
    normalized = [e if isinstance(e, StrategyAdjustment) else StrategyAdjustment(**e)
                  for e in experiences]
    return choose_adjustment_method(methods, normalized, default=default)


def context_adjustment_cycle(experiences, methods, current_expansions, *,
                             default_method, evaluation=None, last_method=None,
                             before_expansions=None):
    """One recursive strategy-adjustment cycle over the context-expansion strategy.

    When `evaluation` and `last_method` are supplied, the prior adjustment outcome
    (KEPT/REVERTED) is first recorded against the independent evidence. Then the
    next method is selected from prior outcomes and applied to the bounded
    parameter, producing the new working strategy. The caller owns execution,
    independent evaluation and persistence of `experiences`.
    """
    from veriarbor.learning import (choose_adjustment_method, apply_context_adjustment,
                                    evaluate_adjustment, StrategyAdjustment)
    if evaluation is not None and last_method is not None:
        outcome = evaluate_adjustment(evaluation)
        if outcome is not None:
            experiences.append(StrategyAdjustment(
                method=last_method,
                before_strategy=str(before_expansions),
                after_strategy=str(current_expansions),
                evaluation=evaluation,
                outcome=outcome,
            ))
    choice = choose_adjustment_method(methods, experiences, default=default_method)
    method = choice['method']
    new_expansions = apply_context_adjustment(current_expansions, method)
    return {'method': method, 'expansions': new_expansions,
            'selection': choice, 'experiences': list(experiences)}


