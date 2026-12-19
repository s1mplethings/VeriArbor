"""Project evidence metadata and projections over FileRunStore, without a runtime.

Human authority comes from the authenticated Host boundary, never Agent payloads.
Technical acceptance remains exclusively with existing Checker/GoalAcceptance.
"""
from copy import deepcopy
from functools import wraps
from veriarbor.model import stable_hash

ROLES = {'OBJECTIVE', 'BUSINESS_OUTCOME', 'PREFERENCE', 'PROXY', 'DIAGNOSTIC'}
SOURCES = {'DETERMINISTIC_CHECKER', 'HUMAN_EXPLICIT', 'HUMAN_PAIRWISE', 'HUMAN_HISTORICAL',
    'REAL_OUTCOME', 'PUBLIC_EVIDENCE', 'MODEL_EVALUATOR', 'HEURISTIC', 'RESEARCH'}
AUTHORITY = {'HUMAN_EXPLICIT': 7, 'HUMAN_PAIRWISE': 6, 'HUMAN_HISTORICAL': 5,
    'REAL_OUTCOME': 4, 'PUBLIC_EVIDENCE': 3, 'RESEARCH': 3,
    'MODEL_EVALUATOR': 2, 'HEURISTIC': 1, 'DETERMINISTIC_CHECKER': 0}
CONFIDENCE = {'HIGH': 1.0, 'MEDIUM': .6, 'LOW': .3, 'UNKNOWN': 0.0}
RELIABILITY = {'PROPOSED', 'VALIDATING', 'TRUSTED', 'WEAK', 'MISALIGNED', 'REJECTED'}
ANSWERS = {'A', 'B', 'BOTH', 'NEITHER', 'NO_PREFERENCE', 'NOT_SURE'}
INPUTS = {'choice', 'multi-choice', 'scale', 'toggle', 'short-text', 'pairwise'}


def _serialized(function):
    @wraps(function)
    def locked(store, project_id, *args, **kwargs):
        with store.exclusive_file(store.project_dir(project_id)/'metadata.lock', wait_seconds=10):
            try:
                return function(store, project_id, *args, **kwargs)
            except (KeyError, TypeError, IndexError) as exc:
                raise ValueError('PROJECT_METADATA_INVALID') from exc
    return locked


def _text(value, maximum=2000):
    if not isinstance(value, str) or not value.strip() or len(value) > maximum:
        raise ValueError('BOUNDED_VISIBLE_TEXT_REQUIRED')
    return value


def scope(value):
    if not isinstance(value, dict) or set(value) - {'kind', 'context_identity', 'object_id'}:
        raise ValueError('PREFERENCE_SCOPE_INVALID')
    kind = value.get('kind')
    required = {'GLOBAL': {'kind'}, 'CONTEXT_SCOPED': {'kind', 'context_identity'},
        'OBJECT_SCOPED': {'kind', 'context_identity', 'object_id'}}.get(kind)
    if required is None or set(value) != required:
        raise ValueError('PREFERENCE_SCOPE_REQUIRED')
    for key in required - {'kind'}:
        _text(value[key], 256)
    return deepcopy(value)


def applicable(value, context=None, object_id=None):
    return value['kind'] == 'GLOBAL' or (value['context_identity'] == context and
        (value['kind'] != 'OBJECT_SCOPED' or value['object_id'] == object_id))


def validate_spec(value, project_id, goal):
    required = {'spec_id', 'project_id', 'version', 'subject_kind', 'claim_kind', 'context_scope',
        'evidence_role', 'preferred_sources', 'proxy_sources', 'minimum_authority', 'acceptance_role',
        'consumer_refs', 'reliability_state', 'validation_refs', 'goal_relation'}
    if not isinstance(value, dict) or set(value) != required or value['project_id'] != project_id:
        raise ValueError('PROJECT_EVIDENCE_SPEC_INVALID')
    for key in ('spec_id', 'version', 'subject_kind', 'claim_kind'):
        _text(value[key], 256)
    scope(value['context_scope'])
    if value['evidence_role'] not in ROLES or value['reliability_state'] != 'PROPOSED':
        raise ValueError('AGENT_SPEC_MUST_START_PROPOSED')
    if value['acceptance_role'] not in {'ADVISORY', 'BLOCKING'}:
        raise ValueError('SPEC_ACCEPTANCE_ROLE_INVALID')
    if value['minimum_authority'] not in SOURCES:
        raise ValueError('SPEC_AUTHORITY_INVALID')
    for key in ('preferred_sources', 'proxy_sources'):
        if not isinstance(value[key], list) or not set(value[key]) <= SOURCES:
            raise ValueError('SPEC_SOURCE_POLICY_INVALID')
    if not value['preferred_sources'] or not value['consumer_refs'] or value['validation_refs']:
        raise ValueError('SPEC_SOURCES_CONSUMERS_OR_INITIAL_VALIDATION_INVALID')
    if not isinstance(value['consumer_refs'], list) or len(value['consumer_refs']) > 8:
        raise ValueError('SPEC_CONSUMERS_BOUND_EXCEEDED')
    for consumer in value['consumer_refs']:
        _text(consumer, 256)
    relation = value['goal_relation']
    if set(relation) != {'goal_identity', 'explanation'} or relation['goal_identity'] != stable_hash(goal):
        raise ValueError('SPEC_GOAL_RELATION_REQUIRED')
    _text(relation['explanation'])
    if set(value['preferred_sources']) & {'MODEL_EVALUATOR', 'HEURISTIC'} and value['evidence_role'] != 'PROXY':
        raise ValueError('MODEL_AND_HEURISTIC_MUST_BE_PROXY')
    if value['evidence_role'] == 'PREFERENCE' and not set(value['preferred_sources']) <= {
            'HUMAN_EXPLICIT', 'HUMAN_PAIRWISE', 'HUMAN_HISTORICAL'}:
        raise ValueError('PREFERENCE_REQUIRES_HUMAN_SOURCE_POLICY')
    canonical = deepcopy(value)
    for key in ('preferred_sources', 'proxy_sources', 'consumer_refs'):
        canonical[key] = sorted(set(canonical[key]))
    return {**canonical, 'identity': stable_hash(canonical)}


def validate_surface(value, specs):
    if set(value) != {'title', 'sections', 'fields', 'questions'}:
        raise ValueError('SURFACE_SPEC_INVALID')
    _text(value['title'], 200)
    if not isinstance(value['sections'], list) or len(value['sections']) > 8:
        raise ValueError('SURFACE_SECTIONS_INVALID')
    for section in value['sections']:
        _text(section, 200)
    if not isinstance(value['fields'], list) or len(value['fields']) > 32:
        raise ValueError('SURFACE_FIELDS_BOUND_EXCEEDED')
    fields = {}
    for field in value['fields']:
        required = {'id', 'label', 'type', 'spec_id', 'scope', 'description', 'options'}
        if set(field) != required or field['type'] not in INPUTS or field['id'] in fields:
            raise ValueError('SURFACE_FIELD_INVALID')
        _text(field['id'], 80); _text(field['label'], 200); _text(field['description'])
        if field['spec_id'] not in specs or specs[field['spec_id']]['evidence_role'] != 'PREFERENCE':
            raise ValueError('OBJECTIVE_SPEC_CANNOT_ASK_PREFERENCE')
        if field['scope'] != specs[field['spec_id']]['context_scope']:
            raise ValueError('SURFACE_SCOPE_MUST_MATCH_SPEC')
        scope(field['scope'])
        if not isinstance(field['options'], list) or len(field['options']) > 8:
            raise ValueError('SURFACE_OPTIONS_BOUND_EXCEEDED')
        for option in field['options']:
            _text(option, 300)
        if field['type'] == 'pairwise' and len(field['options']) != 2:
            raise ValueError('PAIRWISE_NEEDS_TWO_CANDIDATES')
        fields[field['id']] = field
    if not isinstance(value['questions'], list) or len(value['questions']) > 3:
        raise ValueError('AT_MOST_THREE_QUESTIONS_PER_CYCLE')
    for question in value['questions']:
        if set(question) != {'field_id', 'reason', 'decision_impact', 'impact', 'uncertainty', 'relevance', 'irreversible'}:
            raise ValueError('PREFERENCE_QUESTION_INVALID')
        if question['field_id'] not in fields:
            raise ValueError('QUESTION_FIELD_UNDECLARED')
        _text(question['reason']); _text(question['decision_impact'])
        for key in ('impact', 'uncertainty', 'relevance'):
            if type(question[key]) not in (float, int) or not 0 <= question[key] <= 1:
                raise ValueError('QUESTION_PRIORITY_INVALID')
        if type(question['irreversible']) is not bool:
            raise ValueError('QUESTION_IRREVERSIBILITY_INVALID')
    return deepcopy(value)


@_serialized
def initialize(store, project_id, goal='', authority_id='operator', authority_role='OPERATOR'):
    """Operator configuration; never callable from an Agent proposal or UI payload."""
    if any(row["value"]["payload"]["kind"] == "INITIALIZE" for row in store.project_records(project_id)):
        return
    if authority_role not in {'OPERATOR', 'CREATOR'}:
        raise ValueError('PREFERENCE_AUTHORITY_ROLE_INVALID')
    _text(authority_id, 200)
    store.append_project_record(project_id, 'project-initialization', {'kind': 'INITIALIZE',
        'goal': goal, 'authority': {'id': authority_id, 'role': authority_role}})


def projection(store, project_id, context=None, object_id=None):
    from .role_questions import project_role_questions

    records = store.project_records(project_id)
    result = {'project_id': project_id, 'goal': '', 'specs': {}, 'spec_refs': {}, 'routing_decisions': [], 'surface': {'title':'Project preferences',
        'sections': [], 'fields': [], 'questions': []}, 'preferences': [], 'history': [], 'conflicts': [],
        'pending_refs': [], 'reliability': {}, 'interpretations': [], 'goal_identity': None, 'authority': None,
        'technical_verdict': 'OWNED_BY_GOAL_ACCEPTANCE', 'preference_alignment': 'UNKNOWN'}
    consumed = set(); superseded = set()
    for record in records:
        value = record['value']['payload']; kind = value['kind']; ref = record['reference']
        if kind == 'INITIALIZE':
            result['authority'] = value['authority']
            if result['goal_identity'] is None:
                result['goal'] = value['goal']
        elif kind == 'AGENT':
            if 'goal' in value:
                result.update(goal=value['goal'], goal_identity=stable_hash(value['goal']))
            for spec in value.get('specs', []):
                result['specs'][spec['spec_id']] = spec
                result['spec_refs'][spec['spec_id']] = ref
            result['routing_decisions'].extend(value.get('routes', []))
            if 'surface' in value:
                result['surface'] = value['surface']
            for item in value.get('reliability', []):
                result['reliability'][item['spec_identity']] = item
            result['interpretations'].extend(value.get('interpretations', []))
            consumed.update(stable_hash(r) for r in value.get('consume_refs', []))
            for item in value.get('inferences', []):
                result['history'].append({'reference': ref, 'value': item,
                    'timestamp': record['value']['timestamp']})
        elif kind == 'PREFERENCE':
            result['history'].append({'reference': ref, 'value': value,
                'timestamp': record['value']['timestamp']})
            if value.get('supersedes'):
                superseded.add(stable_hash(value['supersedes']))
            result['pending_refs'].append(ref)
        elif kind == 'REEVALUATE':
            result['pending_refs'].append(ref)
    result['pending_refs'] = [r for r in result['pending_refs'] if stable_hash(r) not in consumed]
    for key, spec_value in result['specs'].items():
        calibration = result['reliability'].get(spec_value['identity'], {})
        reliable = calibration.get('state', 'PROPOSED')
        for reference in calibration.get('validation_refs', []):
            try:
                store.verify_reference(reference)
            except (OSError, ValueError, RuntimeError):
                reliable = 'VALIDATING'
                calibration = {**calibration, 'state':reliable, 'revalidation_required':True}
                result['reliability'][spec_value['identity']] = calibration
        result['specs'][key] = {**spec_value, 'effective_reliability':reliable,
            'blocking_eligible':spec_value['acceptance_role']=='BLOCKING' and reliable=='TRUSTED'}
    active = [r for r in result['history'] if stable_hash(r['reference']) not in superseded
        and r['value'].get('status') != 'RETRACTED' and applicable(r['value']['scope'], context, object_id)]
    for item in result['history']:
        item['superseded'] = stable_hash(item['reference']) in superseded
    claims = sorted({r['value']['claim'] for r in active})
    for claim in claims:
        matches = [r for r in active if r['value']['claim'] == claim]
        matches.sort(key=lambda r: (AUTHORITY[r['value']['source_kind']],
            {'GLOBAL':0,'CONTEXT_SCOPED':1,'OBJECT_SCOPED':2}[r['value']['scope']['kind']],
            CONFIDENCE[r['value']['confidence']], r['timestamp']), reverse=True)
        selected = matches[0]
        declared = result['specs'].get(selected['value'].get('spec_id'))
        selected['meets_minimum_authority'] = (not declared or
            AUTHORITY[selected['value']['source_kind']] >= AUTHORITY[declared['minimum_authority']])
        result['preferences'].append(selected)
        if any(r['value']['answer'] != selected['value']['answer'] for r in matches[1:]):
            result['conflicts'].append({'claim': claim, 'evidence_refs': [r['reference'] for r in matches]})
    for calibration in result['reliability'].values():
        if any(not c['agrees'] for c in calibration.get('comparisons', [])):
            result['conflicts'].append({'kind':'PROXY_DISAGREEMENT', 'spec_identity':calibration['spec_identity'],
                'evidence_refs':calibration['validation_refs'], 'observation_only':True})
    answered = {r['value']['field_id'] for r in result['preferences'] if
        r['value']['confidence'] == 'HIGH' and r['value']['answer'] != 'NOT_SURE' and r['meets_minimum_authority']}
    result['questions'] = sorted([q for q in result['surface']['questions'] if q['field_id'] not in answered
        and q['impact'] * q['uncertainty'] * q['relevance'] > .1
        and applicable(next(f['scope'] for f in result['surface']['fields'] if f['id']==q['field_id']), context, object_id)],
        key=lambda q: -(q['impact'] * q['uncertainty'] * q['relevance']))[:3]
    result['role_questions'] = project_role_questions(records)
    unanswered = any(not row['response'] or row['response']['status'] == 'RETRACTED'
                     for row in result['role_questions'])
    result['status'] = 'Pending Re-evaluation' if result['pending_refs'] else 'Needs Input' if (
        result['questions'] or unanswered) else 'Confirmed' if result['preferences'] else 'Unknown'
    result['revision'] = stable_hash([r['reference'] for r in records])
    return result


def _answer(field, answer):
    if isinstance(answer, str) and answer in {'NO_PREFERENCE', 'NOT_SURE'}:
        return answer
    kind = field['type']
    valid = ((kind == 'pairwise' and isinstance(answer, str) and answer in ANSWERS) or
        (kind == 'choice' and answer in field['options']) or
        (kind == 'multi-choice' and isinstance(answer, list) and len(answer)<=8 and all(a in field['options'] for a in answer)) or
        (kind == 'toggle' and type(answer) is bool) or
        (kind == 'scale' and type(answer) in (int,float) and 0 <= answer <= 10) or
        (kind == 'short-text' and isinstance(answer, str) and 0 < len(answer) <= 2000))
    if not valid:
        raise ValueError('PREFERENCE_ANSWER_INVALID')
    return answer


@_serialized
def submit(store, project_id, payload, *, authority):
    """Validated human boundary. Authority is server-bound, never request supplied."""
    from .role_questions import PREFIX, project_role_questions

    allowed = {'request_id', 'field_id', 'answer', 'raw_text', 'scope', 'supersedes', 'retract', 'surface_revision',
               'interprets', 'question_ref'}
    if set(payload) - allowed or not {'request_id','field_id','answer','surface_revision'} <= set(payload):
        raise ValueError('PREFERENCE_PAYLOAD_INVALID')
    if type(payload.get('retract',False)) is not bool:
        raise ValueError('PREFERENCE_RETRACTION_INVALID')
    view = projection(store, project_id)
    if not view['authority'] or authority != view['authority']:
        raise ValueError('PROJECT_PREFERENCE_AUTHORITY_MISMATCH')
    # Exact retries stay valid even when a later event has advanced the projection.
    previous = next((r for r in store.project_records(project_id)
        if r['value']['request_id'] == 'human:' + payload['request_id']), None)
    if previous:
        if previous['value']['payload'].get('submission') != payload:
            raise ValueError('PROJECT_REQUEST_ID_CONFLICT')
        return previous['reference']
    field_id = payload['field_id']
    role_question = isinstance(field_id, str) and field_id.startswith(PREFIX)
    if not role_question and payload['surface_revision'] != view['revision']:
        raise ValueError('PREFERENCE_SURFACE_STALE')
    if not role_question and 'question_ref' in payload:
        raise ValueError('ROLE_QUESTION_REFERENCE_INVALID')
    raw = payload.get('raw_text', '')
    if raw:
        _text(raw)
    def check_question(questions):
        question = next((row for row in questions if row['field_id'] == field_id), None)
        if question is None or payload.get('question_ref') != question['ref']:
            raise ValueError('ROLE_QUESTION_VERSION_CHANGED')
        response = question['response']
        if payload.get('supersedes') != (response['ref'] if response else None):
            raise ValueError('ROLE_QUESTION_ANSWER_CHANGED')

    if role_question:
        check_question(view['role_questions'])
        if 'scope' in payload or 'interprets' in payload:
            raise ValueError('ROLE_QUESTION_SCOPE_IS_BOUND')
        field = {'id': field_id, 'spec_id': field_id, 'type': 'short-text', 'options': [],
                 'scope': {'kind': 'CONTEXT_SCOPED', 'context_identity': field_id}}
        claim = field_id
    elif field_id == '_guidance':
        field = {'id':'_guidance', 'spec_id':'_guidance', 'type':'short-text', 'options':[],
            'scope':scope(payload.get('scope', {'kind':'GLOBAL'}))}
        raw = _text(raw or payload['answer'])
        claim = '_guidance'
    else:
        field = next((f for f in view['surface']['fields'] if f['id']==payload['field_id']), None)
        if field is None:
            raise ValueError('PREFERENCE_FIELD_UNDECLARED')
        if 'scope' in payload and payload['scope'] != field['scope']:
            raise ValueError('PREFERENCE_SCOPE_CANNOT_BE_WIDENED')
        claim = view['specs'][field['spec_id']]['claim_kind']
    answer = _answer(field, payload['answer'])
    interprets = payload.get('interprets')
    if interprets:
        original = next((r for r in view['history'] if r['reference']==interprets and
            r['value']['field_id']=='_guidance'), None)
        if not original or field['id']=='_guidance':
            raise ValueError('INTERPRETATION_REQUIRES_ORIGINAL_PROJECT_TEXT')
        raw = original['value']['raw_text']
    supersedes = payload.get('supersedes')
    if not supersedes:
        prior = [r for r in view['history'] if not r['superseded'] and r['value']['claim']==claim
            and r['value']['scope']==field['scope'] and r['value'].get('authority')==authority]
        if prior:
            supersedes = prior[-1]['reference']
    if supersedes:
        old = next((r for r in view['history'] if r['reference']==supersedes), None)
        if not old or old['superseded'] or old['value']['claim']!=claim or old['value']['scope']!=field['scope']:
            raise ValueError('PREFERENCE_SUPERSESSION_SCOPE_MISMATCH')
    evidence = {'kind':'PREFERENCE', 'field_id':field['id'], 'spec_id':field['spec_id'], 'claim':claim,
        'scope':field['scope'], 'answer':answer, 'raw_text':raw,
        'interpretation':None, 'interpretation_status':'NEEDS_CONFIRMATION' if field['id']=='_guidance' else 'CONFIRMED',
        'source_kind':'HUMAN_PAIRWISE' if field['type']=='pairwise' else 'HUMAN_EXPLICIT',
        'authority':authority, 'confidence':'UNKNOWN' if answer=='NOT_SURE' else 'HIGH',
        'status':'RETRACTED' if payload.get('retract') else 'ACTIVE', 'supersedes':supersedes,
        'submission':deepcopy(payload), 'interprets':interprets}
    if role_question:
        evidence['role_question_ref'] = payload['question_ref']
        return store.append_project_record(project_id, 'human:'+payload['request_id'], evidence,
                                           check=lambda history: check_question(project_role_questions(history)))
    return store.append_project_record(project_id, 'human:'+payload['request_id'], evidence)


@_serialized
def propose(store, project_id, goal, proposal, *, decision_id, commit=False, verify_execution=None, routing_candidates=()):
    """Validate original Agent metadata; proposals cannot mint human authority."""
    allowed = {'specs','surface','inferences','reliability','consume_refs','interpretations','routes'}
    if not isinstance(proposal, dict) or set(proposal)-allowed:
        raise ValueError('PROJECT_EVIDENCE_PROPOSAL_INVALID')
    view = projection(store, project_id)
    specs = [validate_spec(s, project_id, goal) for s in proposal.get('specs', [])]
    merged = {**view['specs'], **{s['spec_id']:s for s in specs}}
    if len(specs)>32 or len(merged)>32 or len({s['spec_id'] for s in specs})!=len(specs):
        raise ValueError('PROJECT_SPEC_BOUND_EXCEEDED')
    for spec in specs:
        old = view['specs'].get(spec['spec_id'])
        if old and old['version']==spec['version'] and old['identity']!=spec['identity']:
            raise ValueError('SPEC_SEMANTIC_CHANGE_REQUIRES_VERSION')
    validate_surface(proposal.get('surface',view['surface']), merged)
    value = {'kind':'AGENT', 'decision_id':decision_id, 'goal':goal, 'specs':specs,
        'consume_refs':proposal.get('consume_refs', [])}
    existing = {stable_hash(r):r for r in view['pending_refs']}
    consumed_before = {stable_hash(r) for event in store.project_records(project_id)
        if event['value']['payload']['kind']=='AGENT' for r in event['value']['payload'].get('consume_refs', [])}
    if any(stable_hash(r) not in existing and stable_hash(r) not in consumed_before for r in value['consume_refs']):
        raise ValueError('OBSERVATION_ACK_MUST_REFERENCE_PROJECT_CHANGE')
    if 'surface' in proposal:
        value['surface'] = validate_surface(proposal['surface'], merged)
    interpretations = []
    for item in proposal.get('interpretations', []):
        if set(item) != {'evidence_ref','field_id','answer','summary'}:
            raise ValueError('INTERPRETATION_INVALID')
        original = next((r for r in view['history'] if r['reference']==item['evidence_ref'] and
            r['value'].get('raw_text')), None)
        field = next((f for f in value.get('surface',view['surface'])['fields'] if f['id']==item['field_id']), None)
        if not original or not field:
            raise ValueError('INTERPRETATION_BINDING_REQUIRED')
        _answer(field, item['answer']); _text(item['summary'])
        interpretations.append({**item, 'status':'NEEDS_CONFIRMATION'})
    if len(interpretations)>3:
        raise ValueError('INTERPRETATION_BOUND_EXCEEDED')
    value['interpretations'] = interpretations
    routes = []
    for route in proposal.get('routes', []):
        if set(route) != {'evidence_ref','consumers','context_identity'}:
            raise ValueError('PROJECT_ROUTE_INVALID')
        candidate = next((r for r in routing_candidates if r['evidence_ref']==route['evidence_ref']),None)
        if (not candidate or route['context_identity']!=candidate.get('context_identity') or
                not route['consumers'] or not set(route['consumers'])<=set(candidate['candidate_consumers'])):
            raise ValueError('PROJECT_ROUTE_REQUIRES_DECLARED_CANDIDATES')
        routes.append(deepcopy(route))
    if len(routes)>8:
        raise ValueError('PROJECT_ROUTING_BOUND_EXCEEDED')
    value['routes'] = routes
    inferences = []
    for inference in proposal.get('inferences', []):
        if set(inference) != {'field_id','claim','scope','answer','evidence_refs','confidence'}:
            raise ValueError('PREFERENCE_INFERENCE_INVALID')
        if inference['confidence'] not in {'LOW','MEDIUM','UNKNOWN'} or not inference['evidence_refs']:
            raise ValueError('INFERENCE_CANNOT_BECOME_EXPLICIT')
        scope(inference['scope'])
        field = next((f for f in value.get('surface',view['surface'])['fields'] if f['id']==inference['field_id']),None)
        if not field or merged[field['spec_id']]['claim_kind']!=inference['claim'] or field['scope']!=inference['scope']:
            raise ValueError('INFERENCE_MUST_BIND_DECLARED_PREFERENCE')
        _answer(field,inference['answer'])
        for ref in inference['evidence_refs']:
            if not any(r['reference']==ref for r in view['history']):
                raise ValueError('INFERENCE_REQUIRES_PROJECT_HISTORY')
        inferences.append({**inference, 'source_kind':'HUMAN_HISTORICAL', 'status':'ACTIVE'})
    if len(inferences)>3:
        raise ValueError('INFERENCE_BOUND_EXCEEDED')
    value['inferences'] = inferences
    reliability = []
    for item in proposal.get('reliability', []):
        if set(item) != {'spec_identity','context_scope','state','validation_refs','summary'}:
            raise ValueError('SPEC_RELIABILITY_INVALID')
        spec = next((s for s in merged.values() if s['identity']==item['spec_identity']), None)
        if not spec or item['state'] not in RELIABILITY or item['context_scope']!=spec['context_scope']:
            raise ValueError('RELIABILITY_SCOPE_MISMATCH')
        _text(item['summary'])
        humans = [r for r in view['history'] if r['reference'] in item['validation_refs'] and
            r['value']['source_kind'] in {'HUMAN_EXPLICIT','HUMAN_PAIRWISE'} and
            r['value']['confidence']=='HIGH' and r['value']['scope']==item['context_scope'] and
            r['value']['claim']==spec['claim_kind']]
        comparisons = []; seen = set()
        for ref in item['validation_refs']:
            document = store.read_reference(ref)
            if any(r['reference']==ref for r in view['history']):
                continue
            if verify_execution is None or not ref['path'].startswith(project_id+'/'):
                raise ValueError('RELIABILITY_REQUIRES_GOVERNED_PROJECT_RESULT')
            verify_execution(document)
            for prediction in document.get('outputs', {}).get('preference_predictions', []):
                if prediction.get('spec_identity')!=item['spec_identity'] or prediction.get('scope')!=item['context_scope']:
                    continue
                human = next((r for r in humans if r['reference']==prediction.get('human_evidence_ref')), None)
                key = stable_hash(ref)
                if human and key not in seen:
                    comparisons.append({'execution_ref':ref, 'human_ref':human['reference'],
                        'agrees':prediction.get('answer')==human['value']['answer']})
                    seen.add(key)
        disagreements = sum(not row['agrees'] for row in comparisons)
        if item['state']=='TRUSTED' and (len(comparisons)<2 or disagreements):
            raise ValueError('SPEC_SELF_TRUST_FORBIDDEN')
        if item['state']=='WEAK' and disagreements<1:
            raise ValueError('PROXY_DOWNGRADE_NEEDS_OBSERVED_DISAGREEMENT')
        if item['state']=='MISALIGNED' and (disagreements<2 or len({stable_hash(r['human_ref']) for r in comparisons})<2):
            raise ValueError('PROXY_MISALIGNMENT_NEEDS_REPEATED_INDEPENDENT_OBSERVATIONS')
        reliability.append({**deepcopy(item), 'comparisons':comparisons})
    value['reliability'] = reliability
    if commit:
        return store.append_project_record(project_id, 'agent:'+decision_id, value)
    return value


def reevaluate(store, project_id, request_id, *, authority, callback=None):
    if not authority or projection(store, project_id)['authority'] != authority:
        raise ValueError('PROJECT_PREFERENCE_AUTHORITY_MISMATCH')
    reference = store.append_project_record(project_id, 'reevaluate:'+request_id,
        {'kind':'REEVALUATE', 'authority':authority})
    completed = any(r['value']['request_id']=='reevaluated:'+request_id for r in store.project_records(project_id))
    if callback is not None and not completed:
        callback(project_id, reference)
        store.append_project_record(project_id, 'reevaluated:'+request_id,
            {'kind':'REEVALUATED','request_ref':reference})
    return reference


def preference_rows(store, project_id, context, object_id=None):
    """Adapt the existing evidence projection to the existing reference router."""
    rows = []
    for item in projection(store, project_id, context, object_id)['preferences']:
        value = item['value']
        if value.get('interpretation_status') == 'NEEDS_CONFIRMATION':
            continue
        rows.append({'reference':item['reference'], 'value':{
            'evidence_type':'PREFERENCE', 'context_scope':context, 'preference_scope':value['scope'],
            'confidence':CONFIDENCE[value['confidence']], 'source':{'class':'HUMAN_FEEDBACK'},
            'source_kind':value['source_kind'], 'topics':[value['claim']], 'claim':value['claim'],
            'answer':value['answer'], 'authority':value.get('authority'),
            'meets_minimum_authority':item['meets_minimum_authority'],
            'inferred':value['source_kind']=='HUMAN_HISTORICAL'}})
    return rows


def preference_binding(strategy_identity, metadata, evidence):
    requirements = metadata.get('required_preferences', [])
    compatibility = metadata.get('preference_compatibility', {})
    selected = {r['value']['claim']:r for r in evidence if r['value']['evidence_type']=='PREFERENCE'}
    if any(claim not in selected or selected[claim]['value']['confidence'] < .6 or
            not selected[claim]['value'].get('meets_minimum_authority',True) for claim in requirements):
        return None
    used = []
    for claim, accepted in compatibility.items():
        row = selected.get(claim)
        if not row:
            continue
        value = row['value']
        if value['answer'] in ('NO_PREFERENCE','NOT_SURE'):
            continue
        if not value.get('inferred') and value['confidence'] >= .9 and value['answer'] not in accepted:
            return None
        used.append(row['reference'])
    used.extend(selected[c]['reference'] for c in requirements)
    refs = {stable_hash(r):r for r in used}
    refs = [refs[k] for k in sorted(refs)]
    return {'preference_refs':refs, 'route_identity':stable_hash([strategy_identity, refs])}


def agent_view(store, project_id, goal, context=None, object_id=None):
    view = projection(store, project_id, context, object_id)
    view['specs'] = {k:v for k,v in view['specs'].items() if applicable(v['context_scope'], context, object_id)
        and v['goal_relation']['goal_identity']==stable_hash(goal)}
    view['needs_evidence_specs'] = view['goal_identity'] != stable_hash(goal) or not view['specs']
    view['history'] = view['history'][-32:]
    view['pending_refs'] = view['pending_refs'][-32:]
    view['routing_decisions'] = view['routing_decisions'][-32:]
    view['proposal_contract'] = {
        'version':1, 'goal_identity':stable_hash(goal), 'project_id':project_id,
        'spec_fields':{'spec_id':'string','project_id':'this project ID','version':'string',
            'subject_kind':'project-defined string','claim_kind':'project-defined string',
            'context_scope':'scope object','evidence_role':sorted(ROLES),
            'preferred_sources':'nonempty source-kind array','proxy_sources':'source-kind array',
            'minimum_authority':'source kind','acceptance_role':['ADVISORY','BLOCKING'],
            'consumer_refs':'1-8 consumer IDs','reliability_state':'PROPOSED','validation_refs':'initially []',
            'goal_relation':{'goal_identity':stable_hash(goal),'explanation':'visible connection to Root Goal'}},
        'source_kinds':sorted(SOURCES),
        'scope_shapes':[{'kind':'GLOBAL'},{'kind':'CONTEXT_SCOPED','context_identity':'declared Context identity'},
            {'kind':'OBJECT_SCOPED','context_identity':'declared Context identity','object_id':'project object ID'}],
        'surface':{'title':'string','sections':'up to 8 strings','fields':'up to 32 field objects','questions':'up to 3 question objects'},
        'field':{'id':'string','spec_id':'declared PREFERENCE spec ID','label':'visible string',
            'type':sorted(INPUTS),'scope':'same as spec.context_scope','description':'visible string','options':'up to 8 strings; exactly 2 for pairwise'},
        'question':{'field_id':'declared field','reason':'visible string','decision_impact':'visible string',
            'impact':'0..1','uncertainty':'0..1','relevance':'0..1','irreversible':'boolean'},
        'inference':{'field_id':'declared field','claim':'matching spec claim','scope':'matching field scope',
            'answer':'valid field answer','evidence_refs':'existing project human history refs','confidence':['LOW','MEDIUM','UNKNOWN']},
        'reliability':{'spec_identity':'version-bound spec identity','context_scope':'same as spec scope',
            'state':sorted(RELIABILITY),'validation_refs':'human evidence and governed execution refs',
            'summary':'visible calibration explanation'},
        'interpretation':{'evidence_ref':'raw guidance ref','field_id':'declared field','answer':'proposed field value','summary':'visible interpretation awaiting confirmation'},
        'route':{'evidence_ref':'candidate evidence ref','consumers':'subset of candidate consumers','context_identity':context},
        'consume_refs':'subset of pending_refs actually observed'}
    view['instruction'] = (
        'You are the original Project Agent. Derive bounded Goal-linked evidence specs when initializing or the Goal changes. '
        'Use decision_audit.project_evidence with specs/surface/inferences/reliability/consume_refs. '
        'For a standalone metadata proposal use no edits or campaign_action and set request_run, finish, needs_escalation false. '
        'proposal_contract describes field types and enums, not literal answers. Routing decisions use routes; uncertain raw-text mappings use interpretations and await human confirmation. '
        'Specs start PROPOSED. Distinguish objective Checker facts, preference, outcome and proxy. '
        'Models never own human preference or technical verification. For high-impact uncertain preference gaps ask '
        '1-3 questions with reason and decision impact, preferably pairwise; reuse explicit scoped answers and NO_PREFERENCE. '
        'Research can supply candidate examples but cannot decide preference. Use normal WORK_ITEM for missing evaluators. '
        'Acknowledge only pending_refs actually seen. UI changes are observations, not strategy actions. '
        'Use relevant preference refs in experiment inputs and preserve context-specific scope. '
        'Unknown non-blocking preference allows safe fallback. Keep technical verdict and preference alignment separate.')
    return view


def workspace_resource_path(workspace, name):
    """Resolve a cited runtime artifact within the current authorized workspace."""
    from pathlib import Path

    relative = Path(name)
    if relative.anchor or '..' in relative.parts or ':' in name or relative == Path('.'):
        raise ValueError(f'invalid workspace resource path: {name}')
    path = (workspace / relative).resolve()
    if not path.is_relative_to(workspace):
        raise ValueError(f'resource reference outside workspace: {name}')
    return path


def _validate_resource_refs(store, workspace, refs):
    if not isinstance(refs, list):
        raise ValueError('resource_refs must be a list of reference objects')
    for ref in refs:
        if not isinstance(ref, dict) or not all(isinstance(value, str) and value.strip() for value in ref.values()):
            raise ValueError('invalid resource reference')
        if ref.get('kind') == 'provider_call' and ref.keys() == {'kind', 'run_id', 'call_id'}:
            store._validate_segment(ref['run_id'])
            store._validate_segment(ref['call_id'])
        elif ref.get('kind') == 'runtime_artifact' and ref.keys() == {'kind', 'path', 'sha256'}:
            digest = ref['sha256']
            if len(digest) != 64 or any(char not in '0123456789abcdef' for char in digest):
                raise ValueError('runtime artifact requires a lowercase SHA-256 digest')
            workspace_resource_path(workspace, ref['path'])
        else:
            raise ValueError('resource reference must identify a Provider call or a runtime artifact')


PROJECT_OBSERVATION_KINDS = ('observed', 'hypothesis')
PROJECT_RECORD_REQUIRED = {'work': ('id',), 'feedback': ('id', 'summary'),
                           'goal': ('id', 'summary'), 'capability': ('id', 'summary'),
                           'skill': ('id', 'summary')}
PROJECT_OBSERVATION_FIELDS = {
    'kind': 'required; observed or hypothesis',
    'conditions': 'array of nonempty strings',
    'limitations': 'array of nonempty strings',
    'measurements': 'object with named values',
    'uncertainty': 'nonempty string',
    'evidence': 'array of workspace-relative {path, sha256} objects; required for observed',
}


def _observation_evidence(observation):
    if not isinstance(observation, dict) or observation.get('kind') not in PROJECT_OBSERVATION_KINDS:
        raise ValueError('invalid project observation: use an object with kind observed or hypothesis')
    allowed = PROJECT_OBSERVATION_FIELDS.keys()
    if extra := observation.keys() - allowed:
        raise ValueError(f'invalid project observation fields: {", ".join(sorted(extra))}. '
                         f'Allowed fields: {", ".join(sorted(allowed))}')
    for field in ('conditions', 'limitations'):
        values = observation.get(field, [])
        if not isinstance(values, list) or not all(isinstance(value, str) and value.strip() for value in values):
            raise ValueError(f'observation {field} must list nonempty text')
    if 'measurements' in observation and not isinstance(observation['measurements'], dict):
        raise ValueError('observation measurements must be an object')
    if 'uncertainty' in observation:
        _text(observation['uncertainty'])
    evidence = observation.get('evidence', [])
    if not isinstance(evidence, list) or observation['kind'] == 'observed' and not evidence:
        raise ValueError('observed results require at least one workspace evidence reference')
    for index, ref in enumerate(evidence, 1):
        if (not isinstance(ref, dict) or set(ref) != {'path', 'sha256'}
                or not isinstance(ref['path'], str) or not isinstance(ref['sha256'], str)
                or len(ref['sha256']) != 64 or any(char not in '0123456789abcdef' for char in ref['sha256'])):
            raise ValueError(f'invalid observation evidence reference at entry {index}; '
                             'use ordinary status --workspace-evidence for the cited file')
    return evidence


def current_project_record(previous, row, reference):
    # Status updates may carry forward a subject, but a new revision does not inherit old artifacts.
    inherited = {} if row['kind'] == 'work' and 'summary' not in row else previous.copy()
    if 'revision' in row and row['revision'] != previous.get('revision'):
        for key in ('entrypoint', 'ports', 'files', 'resource_refs', 'observation', 'observation_ref',
                    'observation_summary', 'reason', 'status', 'limits', 'evidence', 'evidence_refs',
                    'implementation_identities'):
            inherited.pop(key, None)
    if 'reason' not in row and 'summary' in row and row['summary'] != previous.get('summary'):
        inherited.pop('reason', None)
    if 'observation' in row:
        inherited.pop('observation_ref', None)
        inherited.pop('observation_summary', None)
    elif 'observation' in inherited:
        inherited.setdefault('observation_ref', previous['ref'])
        original_summary = previous.get('observation_summary', previous['summary'])
        if row['summary'] != original_summary:
            inherited['observation_summary'] = original_summary
        else:
            inherited.pop('observation_summary', None)
    current = {**inherited, **row, 'ref': reference}
    if 'implementation_identities' in row:
        paths = set(current.get('files', [])) | {current.get('entrypoint')}
        identities = {**inherited.get('implementation_identities', {}), **row['implementation_identities']}
        current['implementation_identities'] = {name: digest for name, digest in identities.items() if name in paths}
    if current['kind'] == 'capability' and current.get('status') == 'retired':
        for key in ('entrypoint', 'ports', 'files', 'implementation_identities'):
            current.pop(key, None)
    for key in ('goal_refs', 'capability_refs', 'depends_on', 'files'):
        if key in current:
            current[key] = list(dict.fromkeys(current[key]))
    return current


def _check_project_structure(store, project_id, run_id, workspace, history, work, reference):
    """Check the proposed effective record against this project's current structure."""
    head = store.project_head(project_id)
    if head and head['run_id'] != run_id:
        raise ValueError('PROJECT_WORK_RUN_CHANGED')
    capabilities, goals = {}, {'root': {}}
    formal_nodes, formal_goals = {}, {}
    if (store.root / project_id / run_id / 'goal-config.json').is_file():
        from cgkn.runtime.node_authority import ExecutionAuthority

        committed = ExecutionAuthority(store, project_id, run_id).committed_tree()
        if committed:
            formal_nodes = {row['id']: row for row in committed['tree']['nodes']}
        saved = store.load_document(project_id, run_id, 'goal_acceptance.json', {}) or {}
        plan = next(reversed(saved.get('plans', [])), {})
        formal_goals = {row['id']: row for row in plan.get('goals', [])}
        goals.update({key: {'parent': row.get('parent_goal_id'), 'capability_refs': row.get('task_refs', [])}
                      for key, row in formal_goals.items()})
        capabilities.update({key: {'parent': row.get('parent_id'), 'depends_on': row.get('depends_on', [])}
                             for key, row in formal_nodes.items()})
    aliases = {row['capability_ref'] for row in formal_nodes.values()}
    groups = {'goal': goals, 'capability': capabilities}
    kind, key = work['kind'], work['id']
    # Use exactly the same revision semantics as the read projection.
    previous = {}
    for entry in history:
        payload = entry['value']['payload']
        if payload['kind'] != 'PROJECT_WORK':
            continue
        row = payload['work']
        if row['kind'] in groups:
            group = groups[row['kind']]
            if row['kind'] == 'capability' and row['id'] in formal_nodes:
                row = {k: v for k, v in row.items() if k not in {'parent', 'depends_on', 'status'}}
            if row['kind'] == 'goal' and row['id'] in formal_goals:
                row = {k: v for k, v in row.items() if k not in {'parent', 'status'}}
            group[row['id']] = current_project_record(group.get(row['id'], {}), row, entry['reference'])
        elif (row['kind'], row['id']) == (kind, key):
            previous = current_project_record(previous, row, entry['reference'])
    group = groups.get(kind)
    if group is not None:
        previous = group.get(key, {})
    candidate = current_project_record(previous, work, reference)

    def changed(field):
        return candidate.get(field) != previous.get(field)

    structural = {'parent', 'depends_on', 'goal_refs', 'capability_refs', 'revision',
                  'entrypoint', 'ports', 'files', 'limits', 'evidence', 'implementation_identities'}
    if kind == 'goal' and 'test_objective' in candidate:
        structural.update({'summary', 'test_objective'})
    retirement = changed('status') and 'retired' in {candidate.get('status'), previous.get('status')}
    if group is not None and previous.get('ref') and (retirement or any(changed(f) for f in structural)):
        if reference != previous['ref']:
            raise ValueError('PROJECT_STRUCTURE_BASE_REQUIRED: cite the current record')
    if ((key in formal_nodes and kind == 'capability' and (retirement or {'parent', 'depends_on'} & work.keys()))
            or (key in formal_goals and kind == 'goal' and (retirement or 'parent' in work))):
        raise ValueError('PROJECT_FORMAL_STRUCTURE_REQUIRES_AUTHORITY')
    if kind == 'goal' and key == 'root' and candidate.get('parent'):
        raise ValueError('PROJECT_ROOT_HAS_NO_PARENT')

    known_goals = {name for name, row in goals.items() if row.get('status') != 'retired'}
    known_caps = {name for name, row in capabilities.items() if row.get('status') != 'retired'}
    for field, known in (('goal_refs', known_goals), ('capability_refs', known_caps | aliases),
                         ('depends_on', known_caps), ('applies_to', known_caps)):
        introduced = set(candidate.get(field, ())) - set(previous.get(field, ()))
        if introduced - known:
            raise ValueError(f'PROJECT_UNKNOWN_REFERENCE: {field}: {sorted(introduced - known)}')
    if changed('applies_to') and kind == 'feedback':
        for cap, rev in candidate.get('applies_to', {}).items():
            if not rev or capabilities.get(cap, {}).get('revision') != rev:
                raise ValueError(f'PROJECT_FEEDBACK_REVISION_NOT_CURRENT: {cap}')
    if ('parent' in work and kind not in groups) or ('depends_on' in work and kind != 'capability'):
        raise ValueError('PROJECT_RELATION_WRONG_RECORD_KIND')
    if group is not None:
        parent = candidate.get('parent')
        if changed('parent') and parent and parent not in (known_goals if kind == 'goal' else known_caps):
            raise ValueError('PROJECT_UNKNOWN_PARENT')
        if retirement and candidate.get('status') == 'retired':
            dependents = [name for name, row in group.items() if name != key and row.get('status') != 'retired'
                          and (row.get('parent') == key or key in row.get('depends_on', []))]
            consumers = goals if kind == 'capability' else capabilities
            field = 'capability_refs' if kind == 'capability' else 'goal_refs'
            dependents.extend(name for name, row in consumers.items()
                              if row.get('status') != 'retired' and key in row.get(field, []))
            if dependents:
                raise ValueError(f'PROJECT_STRUCTURE_STILL_REFERENCED: {sorted(set(dependents))}')
        group[key] = candidate
        for field in ('parent', 'depends_on'):
            if not changed(field):
                continue
            pending, seen = [key], set()
            while pending:
                child = pending.pop()
                if child in seen:
                    continue
                seen.add(child)
                row = group.get(child, {})
                links = ([row['parent']] if row.get('parent') else []) if field == 'parent' else row.get(field, [])
                if key in links:
                    raise ValueError(f'PROJECT_STRUCTURE_CYCLE: {field}')
                pending.extend(links)
    if kind == 'capability':
        old_identity = previous.get('implementation_identities', {})
        new_identity = work.get('implementation_identities', {})
        if (not changed('revision') and previous.get('revision') and any(
                name in old_identity and old_identity[name] != digest for name, digest in new_identity.items())):
            raise ValueError('PROJECT_CAPABILITY_NEW_REVISION_REQUIRED')
        if 'revision' in work and changed('revision') and any(
            old.get('kind') == kind and old.get('id') == key and old.get('revision') == work['revision']
            for old in (entry['value']['payload'].get('work', {}) for entry in history)
        ):
            raise ValueError('PROJECT_CAPABILITY_REVISION_REUSED')
        if 'implementation_identities' in work and work['implementation_identities'] != _implementation(workspace, work):
            raise ValueError('PROJECT_CAPABILITY_IMPLEMENTATION_CHANGED')


def live_implementation_hashes(workspace, expected, cache=None):
    """Read live identities for the already registered paths only."""
    from hashlib import file_digest

    if cache is None:
        cache = {}
    for name in expected:
        if name not in cache:
            try:
                with workspace_resource_path(workspace, name).open('rb') as stream:
                    cache[name] = file_digest(stream, 'sha256').hexdigest()
            except (OSError, ValueError):
                cache[name] = None
    return {name: cache[name] for name in expected}


def _implementation(workspace, record):
    from hashlib import file_digest

    identities = {}
    for name in dict.fromkeys([*record.get('files', []), *([record['entrypoint']] if 'entrypoint' in record else [])]):
        path = workspace_resource_path(workspace, name)
        if not path.exists():
            raise ValueError(f'PROJECT_CAPABILITY_PATH_MISSING: {name}')
        if path.is_file():
            with path.open('rb') as stream:
                identities[name] = file_digest(stream, 'sha256').hexdigest()
    return identities


def record_agent_work(store, project_id, run_id, workspace, record, *, role_signer=None):
    """Record the Agent's work in project history without assigning audit authority."""
    from pathlib import Path
    from .role_authority import validate_test_objective
    from .role_questions import validate_question

    if not isinstance(record, dict):
        raise ValueError('project record must be an object')
    allowed = {'id', 'kind', 'summary', 'reason', 'goal_refs', 'capability_refs', 'files',
               'parent', 'depends_on', 'ports', 'entrypoint', 'status', 'revision', 'resource_refs',
               'base_ref', 'applies_to', 'observation', 'decision_relevant', 'limits', 'evidence', 'question',
               'test_objective'}
    if record.keys() - allowed:
        raise ValueError('unknown project record fields: ' + ', '.join(sorted(record.keys() - allowed)))
    kind = record.get('kind')
    if not isinstance(kind, str) or kind not in PROJECT_RECORD_REQUIRED:
        raise ValueError('project record kind must be work, feedback, goal, capability or skill')
    validate_test_objective(record)
    if kind == 'work':
        pointer_fields = {'id', 'kind', 'goal_refs', 'capability_refs', 'status', 'revision', 'base_ref'}
        if record.keys() - pointer_fields:
            raise ValueError('Work only links goals or capabilities; record project knowledge in the trees or feedback')
        if not (record.get('goal_refs') or record.get('capability_refs')):
            raise ValueError('Work requires a goal or capability reference')
    for key in PROJECT_RECORD_REQUIRED[kind]:
        if not isinstance(record.get(key), str) or not record[key].strip():
            raise ValueError(f'project record requires {key}')
    store._validate_segment(record['id'])
    for key in ('reason', 'parent', 'entrypoint', 'status', 'revision'):
        if key == 'parent' and record.get(key) is None:
            continue
        if key in record and (not isinstance(record[key], str) or not record[key].strip()):
            raise ValueError(f'{key} must be a nonempty string')
    statuses = {'open', 'in_progress', 'ready', 'blocked', 'done'}
    if kind == 'capability' or (kind == 'goal' and record['id'] != 'root'):
        statuses.add('retired')
    if 'status' in record and record['status'] not in statuses:
        raise ValueError('agent work status must be one of ' + ', '.join(sorted(statuses)))
    for key in ('goal_refs', 'capability_refs', 'depends_on', 'files'):
        if key in record and (not isinstance(record[key], list)
                or not all(isinstance(ref, str) and ref.strip() for ref in record[key])):
            raise ValueError(f'{key} must be a list of nonempty strings')
    if 'ports' in record and (not isinstance(record['ports'], dict)
            or not all(name.strip() and isinstance(port, dict) for name, port in record['ports'].items())):
        raise ValueError('ports must map names to interface descriptions')
    for name in [*record.get('files', []), *([record['entrypoint']] if 'entrypoint' in record else [])]:
        path = Path(name)
        if path.anchor or '..' in path.parts or not (workspace / path).resolve().is_relative_to(workspace):
            raise ValueError(f'project reference outside workspace: {name}')
    if 'resource_refs' in record:
        if kind != 'feedback':
            raise ValueError('resource_refs are for feedback')
        _validate_resource_refs(store, workspace, record['resource_refs'])
    base_ref = record.get('base_ref')
    if base_ref is not None and (not isinstance(base_ref, dict) or set(base_ref) != {'path', 'sha256'}
                                 or not all(isinstance(value, str) and value for value in base_ref.values())):
        raise ValueError('invalid project record base_ref')
    if 'applies_to' in record and (kind != 'feedback' or not isinstance(record['applies_to'], dict)
            or not all(isinstance(key, str) and key.strip() and isinstance(value, str) and value.strip()
                       for key, value in record['applies_to'].items())):
        raise ValueError('feedback applies_to must map capability IDs to revisions')
    if 'observation' in record and kind != 'feedback':
        raise ValueError('project observations belong to feedback')
    if 'question' in record:
        if kind != 'feedback' or role_signer is None:
            raise ValueError('ROLE_QUESTION_REQUIRES_SIGNED_FEEDBACK')
        validate_question(record['question'])
        if record['question'] is not None and not (record.get('goal_refs') or record.get('capability_refs')):
            raise ValueError('ROLE_QUESTION_REQUIRES_PROJECT_SCOPE')
    if 'decision_relevant' in record and (kind != 'feedback' or type(record['decision_relevant']) is not bool):
        raise ValueError('decision_relevant must be a feedback boolean')
    if {'limits', 'evidence'} & record.keys() and kind != 'capability':
        raise ValueError('limits and evidence belong to capability records')
    if 'limits' in record and (not isinstance(record['limits'], list)
                               or not all(isinstance(item, str) and item.strip() for item in record['limits'])):
        raise ValueError('capability limits must list nonempty text')

    work = {key: value for key, value in record.items() if key != 'base_ref'}
    evidence = _observation_evidence(record['observation']) if 'observation' in record else []
    if 'evidence' in record:
        evidence = _observation_evidence({'kind': 'observed', 'evidence': record['evidence']})
    archive_refs = [{'path': f"{project_id}/.project/evidence/{ref['sha256']}.blob", 'sha256': ref['sha256']}
                    for ref in evidence]
    if 'observation' in record or 'evidence' in record:
        work['evidence_refs'] = archive_refs
    if kind == 'capability' and {'files', 'entrypoint'} & record.keys():
        work['implementation_identities'] = _implementation(workspace, work)
    work.update(run_id=run_id, source='PROJECT_AGENT', acceptance_authority=False)
    payload = {'kind': 'PROJECT_WORK', 'work': work}
    if 'base_ref' in record:
        payload['base_ref'] = base_ref

    def check(history):
        revisions = (entry for entry in reversed(history)
                     if entry['value']['payload']['kind'] == 'PROJECT_WORK'
                     and entry['value']['payload']['work']['kind'] == kind
                     and entry['value']['payload']['work']['id'] == record['id'])
        current = next(revisions, None)
        if 'base_ref' in record and base_ref != (current['reference'] if current else None):
            raise ValueError('PROJECT_WORK_BASE_CHANGED: read the current record before revising')
        if (current and current['value']['payload']['work'] == work
                and (role_signer is None or current['value'].get('role_proof'))):
            return current['reference']
        _check_project_structure(store, project_id, run_id, workspace, history, work, base_ref)
        if 'observation' in record:
            observation = record['observation']
            if observation['kind'] == 'hypothesis':
                from itertools import chain

                if current and any(entry['value']['payload']['work'].get('observation', {}).get('kind') == 'observed'
                                   for entry in chain([current], revisions)):
                    raise ValueError('PROJECT_OBSERVATION_REQUIRES_DISTINCT_HYPOTHESIS_ID')
        if evidence:
            from hashlib import sha256

            for source_ref, archive_ref in zip(evidence, archive_refs):
                content = workspace_resource_path(workspace, source_ref['path']).read_bytes()
                if sha256(content).hexdigest() != source_ref['sha256']:
                    raise ValueError('OBSERVATION_EVIDENCE_CHANGED')
                store.immutable_blob(store.root / archive_ref['path'], content)
        return None

    # A cited base distinguishes an intentional return to an earlier state from a retry.
    identity = payload if 'base_ref' in payload else work
    if role_signer is not None:
        identity = [role_signer[0], identity]
    request = 'project-work:' + stable_hash(identity)
    return store.append_project_record(project_id, request, payload, check=check, role_signer=role_signer)
