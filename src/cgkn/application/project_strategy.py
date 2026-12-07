"""Optional project working preferences; no execution or authorization authority.

Absent fields retain the previous goal-driven defaults. Resource limits always
win over preferences. Project files/checkers remain bound by the normal config.
"""
from copy import deepcopy
import json
from math import isclose, isfinite
from veriarbor.strategy import StrategyDeclaration
from cgkn.state.acceptance import OBJECTIVE_DIMENSIONS
from cgkn.state.goal_config import checker_input_protocol, formal_requirements, framework_sources, goal_checker, root_checker_identity


def project_intent_constraints(config, directory):
    """Return the same project-wide guardrails for both Agent entry paths."""
    original = directory / 'minimal_project_intent.json'
    initial = json.loads(original.read_text(encoding='utf-8')) if original.is_file() else {}
    notes = config.get('project_notes', {})
    constraints = initial.get('constraints', [])
    if isinstance(notes, dict):
        constraints = notes.get('current_constraints', constraints)
    return {'constraints': constraints, 'forbidden_operations': initial.get('forbidden_operations', []),
            'original_intent_ref': str(original) if initial or original.is_file() else None}


def objective_weights(config):
    """Validate optional project and goal decision weights without mutating config."""
    def validate(weights):
        if (not isinstance(weights, dict) or set(weights) != set(OBJECTIVE_DIMENSIONS)
                or any(type(value) not in (int, float) or not 0 <= value <= 1
                       or not isfinite(value) for value in weights.values())
                or not isclose(sum(weights.values()), 1, rel_tol=0, abs_tol=1e-9)):
            raise ValueError('objective weights must specify outcome and process fractions summing to one')
        return dict(weights)

    project = validate(config['objective_weights']) if 'objective_weights' in config else None
    overrides = config.get('goal_objective_weights', {})
    if not isinstance(overrides, dict) or any(not isinstance(key, str) or not key.strip() for key in overrides):
        raise ValueError('goal objective weights must be keyed by goal id')
    return project, {goal: validate(weights) for goal, weights in overrides.items()}


def objective_priorities(config, acceptance):
    """Resolve current goal inheritance and the priority of each open requirement."""
    project, overrides = objective_weights(config)
    requirements = acceptance['requirements']
    if project is None and not overrides and not any('objective' in row for row in requirements.values()):
        return {}
    goals = {goal['id']: goal for goal in acceptance.get('goals', ())}

    def inherited(goal):
        while goal is not None:
            if goal['id'] in overrides:
                return overrides[goal['id']]
            goal = goals.get(goal.get('parent_goal_id'))
        return project

    by_goal = {key: inherited(goal) for key, goal in goals.items()}
    priorities = {}
    for ref, row in requirements.items():
        owners = [goal for goal in goals.values() if ref in goal['requirement_refs']]
        parents = {goal.get('parent_goal_id') for goal in owners}
        weights = [by_goal[goal['id']] for goal in owners if goal['id'] not in parents]
        if not owners:
            weights = [project]
        dimension = row.get('objective')
        priorities[ref] = max((weight[dimension] if weight and dimension else 1 for weight in weights), default=1)
    return {'objective_weights': project, 'effective_goal_weights': by_goal, 'requirement_priorities': priorities}


def growth_constraints(config, workspace):
    """Resolve one project difference file; never infer missing references."""
    from pathlib import Path
    import json
    from veriarbor.capability import GROWTH_RULE_VERSION,GROWTH_DEFAULTS
    reference=config.get('growth_constraints')
    if reference is None:return {}
    if not isinstance(reference,str):raise ValueError('growth_constraints must reference a project JSON file')
    root=Path(workspace).resolve();path=root/reference
    if path.is_symlink() or not path.resolve().is_relative_to(root):raise ValueError('growth constraints outside project')
    data=json.loads(path.read_text(encoding='utf-8'))
    if not isinstance(data,dict) or set(data)-{'shared_rules','requirements_ref','overrides','requirement_overrides','mutable_scope'}:
        raise ValueError('unknown growth constraints field')
    if data.get('shared_rules')!=GROWTH_RULE_VERSION or data.get('requirements_ref')!='requirements':
        raise ValueError('unresolved growth rule or Requirements reference')
    requirements=formal_requirements(config)
    overrides=data.get('overrides',{})
    if not isinstance(overrides,dict) or set(overrides)-set(GROWTH_DEFAULTS):raise ValueError('unknown growth aspect')
    rank={'USER_CONTROL':0,'BOUNDED':1,'EXPLORE':2}
    for aspect,level in overrides.items():
        if level not in rank or rank[level]>rank[GROWTH_DEFAULTS[aspect]]:raise ValueError('illegal growth rule relaxation')
    scoped=data.get('requirement_overrides',{})
    if not isinstance(scoped,dict) or set(scoped)-set(requirements):raise ValueError('unresolved growth requirement override')
    effective={}
    def propagate(ref,levels,visiting=()):
        if ref in visiting or ref not in requirements:raise ValueError('invalid growth requirement hierarchy')
        row=effective.setdefault(ref,{})
        for aspect,level in levels.items():
            row[aspect]=min(row.get(aspect,overrides.get(aspect,GROWTH_DEFAULTS[aspect])),level,key=rank.get)
        for child in requirements[ref].get('children',[]):propagate(child,levels,(*visiting,ref))
    for ref,levels in scoped.items():
        if not isinstance(levels,dict) or set(levels)-set(GROWTH_DEFAULTS):raise ValueError('unknown scoped growth aspect')
        for aspect,level in levels.items():
            if level not in rank or rank[level]>rank[overrides.get(aspect,GROWTH_DEFAULTS[aspect])]:raise ValueError('illegal growth rule relaxation')
        propagate(ref,levels)
    from cgkn.execution.file_actions import relative_files
    scope=relative_files(data.get('mutable_scope',[]))
    if not scope:raise ValueError('growth constraints need explicit local mutable_scope')
    from cgkn.state.acceptance import identity
    return {'levels':{**GROWTH_DEFAULTS,**overrides},'requirement_levels':effective,'mutable_scope':scope,
            'source':str(path.resolve()),'sha256':__import__('hashlib').sha256(path.read_bytes()).hexdigest(),
            'rules_version':GROWTH_RULE_VERSION,'identity':identity(data)}

DEFAULTS = {
    'context_expansions': 3,
    'worker_context_expansions': 3,
    'execution_reserve_base': 1,
    'recent_results': 2,
    'result_fields': ['summary', 'modified_files', 'expected_outputs', 'goal_check',
                      'evidence_summary', 'artifact_path', 'strategy_sha256'],
    'instructions': '',
}

def working_strategy(config):
    supplied=config.get('work_strategy', {})
    if not isinstance(supplied, dict) or set(supplied)-set(DEFAULTS)-{'max_new_nodes_per_decision','execution_reserve_per_requirement'}:
        raise ValueError('unknown project work_strategy field')
    supplied=deepcopy(supplied)
    legacy=supplied.pop('execution_reserve_per_requirement',None)
    if legacy is not None and (type(legacy) is not int or legacy<0):raise ValueError('legacy reserve must be nonnegative')
    result={**deepcopy(DEFAULTS), **supplied}
    for key in ('context_expansions','worker_context_expansions','execution_reserve_base',
                'recent_results'):
        if type(result[key]) is not int or result[key]<0:
            raise ValueError(key+' must be a nonnegative integer')
    if 'max_new_nodes_per_decision' in result:
        if type(result['max_new_nodes_per_decision']) is not int or result['max_new_nodes_per_decision']<1:
            raise ValueError('strategy max_new_nodes_per_decision must be positive')
    if not isinstance(result['instructions'],str):raise ValueError('strategy instructions must be text')
    if not isinstance(result['result_fields'],list) or any(not isinstance(x,str) for x in result['result_fields']):
        raise ValueError('result_fields must be field names; omitted fields remain readable by exact result reference')
    return result


def working_strategy_declaration(config, *, prompt=''):
    """Every accepted working preference and execution limit enters identity."""
    execution_config = deepcopy(config)
    for name in ('project_id','run_id','work_strategy'):
        execution_config.pop(name, None)
    execution_config.get('inputs_and_workspace', {}).pop('workspace', None)
    execution_config.get('completion', {}).pop('checker_path', None)
    return StrategyDeclaration.declare({
        'working_preferences':working_strategy(config),
        'execution_config':execution_config, 'prompt':prompt},
        schema={'version':'goal-driven-working-strategy@1', 'fields':{
            'working_preferences':{'type':'object'}, 'execution_config':{'type':'object'},
            'prompt':{'type':'string'}}})


def evolution_request(config, decision_number):
    """An on-demand recipe for the existing Agent, not another planner/tool.

The resulting proposal still goes through GoalComposer, admission and DAGRunner.
A checker/strategy change is only a candidate artifact; it never updates config.
"""
    request=config.get('project_evolution')
    if request is None:return None
    if not isinstance(request,dict) or set(request)-{'reason','observations','on_decision'}:
        raise ValueError('project_evolution accepts reason, observations and on_decision')
    if not isinstance(request.get('reason'),str) or not request['reason'].strip():
        raise ValueError('project_evolution requires a concrete reason')
    number=request.get('on_decision',1)
    if type(number) is not int or number<1:raise ValueError('on_decision must be positive')
    if not isinstance(request.get('observations',[]),list):raise ValueError('observations must be a list')
    if decision_number!=number:return None
    return {**deepcopy(request), 'recipe':
        'Use current goal, interfaces, capability candidates, observations and resource scope. '
        'Choose reuse, build, compose, replace, archive or no change. Use ordinary TreeEdits '
        'and bounded Worker delegation; use local.component@1 for reusable callable outputs. '
        'Checker or strategy improvements are versioned candidate files, never edits to the '
        'active checker, original requirements, permissions, budget or evidence. '
        'Explain the gap and the next observable check. No extra planning stage is required.'}


def current_goal_config(store, rd):
    """Compatibility entry delegates to the state lineage owner."""
    from cgkn.state.goal_config import current_goal_config as select
    return select(store, rd)


def validate_resource_revision(current, new_config, declaration, *, check_ledger_identity=False):
    """Explicit operator allowance amendment; never resets the existing ledger."""
    import hashlib,json
    from pathlib import Path
    from cgkn.artifacts.evidence_identity import identity
    old=current['config'];before=old['resource_and_effect_limits'];after=new_config['resource_and_effect_limits']
    changed={key for key in set(before)|set(after) if before.get(key)!=after.get(key)}
    before_parts=old.get('completion',{}).get('provider_partitions',[])
    after_parts=new_config.get('completion',{}).get('provider_partitions',[])
    if not changed:
        if before_parts!=after_parts:raise ValueError('partition change requires explicit resource revision')
        return
    execution_fields={'models'}
    if changed<=execution_fields and before_parts==after_parts:
        # Same admitted routes and cumulative allowance. Per-response/runtime
        # settings are execution configuration, not a user-goal replacement.
        from cgkn.providers import ModelRoleConfig
        route_changed=False
        for role in ('planner','worker'):
            previous=before['models'][role];following=after['models'][role]
            if any(previous.get(k)!=following.get(k) for k in ('model','model_id')):
                route_changed=True
            ModelRoleConfig('agent' if role=='planner' else role,**following)
        if not route_changed:return
        # A changed route is authority, not an ordinary execution tweak. It
        # must pass the same exact before/after resource amendment below.
    purpose_fields={'max_planning_calls','max_generation_calls','max_repair_calls'}
    stage_fields={'authorization_reference','pricing_reference','input_cost_per_million','output_cost_per_million','max_estimated_cost','max_api_calls','max_input_tokens','max_output_tokens'}|purpose_fields
    stage_revision=bool(changed & ({'authorization_reference','pricing_reference','input_cost_per_million','output_cost_per_million','max_estimated_cost'}|purpose_fields))
    if not changed <= stage_fields|{'models','model_routing','max_planning_decisions','max_calls_per_leaf','max_seconds'}:
        raise ValueError('resource revision cannot change permissions, routes or other limits')
    for key in changed:
        if key in {'models','model_routing'} or (stage_revision and key in stage_fields):continue
        if type(after.get(key)) is not int or after[key]<before[key]:
            raise ValueError('resource revision requires explicit nondecreasing integer allowances')
    if new_config.get('completion',{}).get('resource_authorization')!=declaration:
        raise ValueError('resource revision must bind identical persistent completion authority')
    if not declaration:
        raise ValueError('resource revision cannot change budget or resource limits without an explicit authorization reference')
    reference=declaration or {};path=Path(reference.get('path',''))
    if not path.is_file() or path.is_symlink():raise ValueError('resource revision authorization file missing')
    raw=path.read_bytes()
    if hashlib.sha256(raw).hexdigest()!=reference.get('sha256'):
        raise ValueError('resource revision authorization hash mismatch')
    auth=json.loads(raw)
    api_delta=after.get('max_api_calls',0)-before.get('max_api_calls',0)
    planner_delta=after.get('max_planning_decisions',0)-before.get('max_planning_decisions',0)
    expected_parts=deepcopy(before_parts)
    names=[row.get('name') for row in expected_parts]
    if len(names)!=len(set(names)):raise ValueError('duplicate resource partition names')
    for row in expected_parts:
        if row.get('name')=='build':row['max_calls']+=api_delta
        elif row.get('name')=='planner':row['max_calls']+=planner_delta
    if auth.get('partition_policy')=='SHARED_WITH_PURPOSE_RECORDS':
        if (after_parts or auth.get('before_provider_partitions')!=before_parts
            or auth.get('after_provider_partitions')!=after_parts):
            raise ValueError('shared resource revision requires exact retired and replacement partitions')
    elif after_parts!=expected_parts or (api_delta and 'build' not in names):
        raise ValueError('resource partition delta must preserve dialog, scopes and allocate only approved build/planner calls')
    if api_delta and (auth.get('before_provider_partitions')!=before_parts or auth.get('after_provider_partitions')!=after_parts):
        raise ValueError('API allowance requires exact authorized before/after provider partitions')
    ledger=Path(old.get('budget_ledger','')).resolve()
    original_authority=Path(before.get('authorization_reference',''))
    if (auth.get('kind')!='VeriArborResourceRevision' or auth.get('status')!='AUTHORIZED'
        or auth.get('parent_config_identity')!=identity(current)
        or auth.get('project_id')!=old['project_id'] or auth.get('run_id')!=old['run_id']
        or auth.get('authorization_reference')!=before.get('authorization_reference')
        or not original_authority.is_file()
        or auth.get('original_authorization_sha256')!=hashlib.sha256(original_authority.read_bytes()).hexdigest()
        or auth.get('before_limits')!=before or auth.get('after_limits')!=after
        or auth.get('budget_ledger')!=str(ledger) or not ledger.is_file()
        or (check_ledger_identity and auth.get('ledger_sha256')!=hashlib.sha256(ledger.read_bytes()).hexdigest())):
        raise ValueError('resource revision authority, scope, exact limits or ledger identity mismatch')
    if stage_revision:
        budget=json.loads(ledger.read_text(encoding='utf8'))
        active=next((r for r in budget.get('authorization_revisions',[]) if r['authorization_path']==str(Path(after['authorization_reference']).resolve())),None)
        if not active or str(Path(after['authorization_reference']).resolve())!=active['authorization_path']:
            raise ValueError('resource revision requires registered active budget stage')
        if check_ledger_identity and active['authorization_sha256']!=budget.get('active_authorization_sha256'):
            raise ValueError('resource revision stage is no longer active')
        stage_path=Path(active['authorization_path'])
        if hashlib.sha256(stage_path.read_bytes()).hexdigest()!=active['authorization_sha256']:
            raise ValueError('stage authorization changed')
        mapping={'max_input_tokens':'max_total_input_tokens','max_output_tokens':'max_total_output_tokens'}
        for key in stage_fields-{'authorization_reference','pricing_reference'}:
            # Historical amendments did not own unchanged purpose ceilings.
            # Validate their change here; final dispatch still compares all caps.
            if key in purpose_fields and key not in changed:continue
            if after[key]!=active['after_limits'][mapping.get(key,key)]:raise ValueError('resource revision stage limits mismatch')
        pricing=json.loads(stage_path.read_text(encoding='utf8')).get('pricing_basis')
        if pricing and after['pricing_reference']!=pricing['source_reference']:raise ValueError('resource revision pricing source mismatch')


def committed_resource_authorization(store, rd, config):
    """Consume a committed amendment, without requiring the ledger to stand still."""
    import json
    from pathlib import Path
    from cgkn.artifacts.evidence_identity import identity
    committed=current_goal_config(store,rd)
    if committed['config']!=config:raise ValueError('resource authority requires committed configuration')
    initial=json.loads((rd/'goal-config.json').read_text(encoding='utf-8'))
    initial_id=identity(initial)
    publications={event.data['identity']:event for event in store.load_events(
        config['project_id'],config['run_id']) if event.event_type in {
            'GOAL_CONFIG_EXTENDED','GOAL_CONFIG_REVISED','GOAL_FRAMEWORK_REVISED'}}
    candidate=committed;seen=set();links=[];latest=None;execution_authority=None
    while True:
        candidate_id=identity(candidate)
        if candidate_id==initial_id:break
        event=publications.get(candidate_id)
        if event is None:raise ValueError('resource authority requires published configuration lineage')
        parent_id=event.data.get('parent_identity')
        field={'GOAL_CONFIG_EXTENDED':'requirement_extension',
               'GOAL_CONFIG_REVISED':'requirement_revision'}.get(event.event_type)
        amendment=candidate['config'].get(field,{}) if field else {}
        if field and amendment.get('parent_config_identity')!=parent_id:
            raise ValueError('resource authority amendment/publication parent mismatch')
        declaration=amendment.get('resource_authorization')
        if not parent_id:raise ValueError('resource authority published parent required')
        if parent_id in seen:raise ValueError('resource authority revision cycle')
        seen.add(parent_id)
        parent_path=rd/'goal-config-revisions'/(str(parent_id)+'.json')
        if not parent_path.is_file():parent_path=rd/'goal-config.json'
        parent=json.loads(parent_path.read_text(encoding='utf-8'))
        if identity(parent)!=parent_id:raise ValueError('resource authority parent identity mismatch')
        if declaration:
            validate_resource_revision(parent,candidate['config'],declaration)
            if latest is None:latest=declaration
            links.append({'before':parent['config']['resource_and_effect_limits'],
                          'after':candidate['config']['resource_and_effect_limits']})
        elif parent['config']['resource_and_effect_limits']!=candidate['config']['resource_and_effect_limits']:
            validate_resource_revision(parent,candidate['config'],None)
            if not amendment.get('authority_reference'):raise ValueError('execution revision needs explicit authority')
            if execution_authority is None:execution_authority=amendment['authority_reference']
            links.append({'before':parent['config']['resource_and_effect_limits'],
                          'after':candidate['config']['resource_and_effect_limits']})
        candidate=parent
    if latest is None and execution_authority is None:return None
    if latest is not None and config.get('completion',{}).get('resource_authorization')!=latest:
        raise ValueError('committed resource authorization reference mismatch')
    if config['resource_and_effect_limits']!=links[0]['after']:
        raise ValueError('committed resource allowance does not match current limits')
    return {'path':latest['path'] if latest else execution_authority,'before_limits':links[-1]['before'],
            'authorized_before_limits':[link['before'] for link in links],
            'after_limits':config['resource_and_effect_limits']}


def requirement_feedback(config):
    return [revision['user_feedback'] for key in ('requirement_revision','requirement_extension')
            if (revision:=config.get(key,{})).get('user_feedback')]


def _validate_requirement_feedback(store, rd, config, row):
    if row is None:
        return
    from hashlib import sha256
    from cgkn.execution import BlockExecutionResult
    from cgkn.runtime.node_authority import ExecutionAuthority
    project,run=config['project_id'],config['run_id']
    evidence=row['evidence']
    node,attempt=evidence['node_id'],evidence['attempt_id']
    for segment in (node,attempt):
        store._validate_segment(segment)
    path=rd/'attempts'/node/(attempt+'.json')
    raw=path.read_bytes()
    if sha256(raw).hexdigest()!=evidence['sha256']:
        raise ValueError('user feedback evidence bytes changed')
    result=BlockExecutionResult.from_dict(__import__('json').loads(raw))
    if (result.project_id,result.run_id,result.node_id,result.attempt_id)!=(project,run,node,attempt):
        raise ValueError('user feedback evidence belongs to another result')
    authority=ExecutionAuthority(store,project,run)
    receipt=authority._validate_historical_execution_result(result)
    if evidence['receipt_id']!=receipt.receipt_id:
        raise ValueError('user feedback evidence receipt mismatch')


def _advisory_feedback_link(row):
    return (row is None or (row.get('feedback_link') is True
        and row.get('mode', 'full') == 'full' and not row.get('required')
        and set(row) <= {'path','sha256','mode','roles','task_refs','requirement_refs','feedback_link','required'}))


def _pure_feedback_link_revision(current, frozen, operation):
    old, new = current['config'], frozen['config']
    return (operation == 'revise' and current.get('checker') == frozen.get('checker')
        and all(old.get(k) == new.get(k) for k in set(old) | set(new)
                if k not in {'requirement_revision', 'context_documents'}))


def _validate_feedback_link_revision(store, current, frozen, operation):
    if not _pure_feedback_link_revision(current, frozen, operation):
        return
    import hashlib
    import json
    from cgkn.execution.file_actions import BoundedFileActions, relative_files
    from cgkn.runtime.node_authority import ExecutionAuthority
    from cgkn.state.task_feedback import TaskFeedback
    old, new = current['config'], frozen['config']
    previous = {row['path']:row for row in old.get('context_documents', [])}
    entries = new.get('context_documents', [])
    if len({row['path'] for row in entries}) != len(entries):
        raise ValueError('duplicate context document path')
    project, run = new['project_id'], new['run_id']
    authority = ExecutionAuthority(store, project, run)
    commit = authority.committed_tree()
    nodes = {node['id'] for node in commit['tree']['nodes']} if commit else set()
    workspace = BoundedFileActions(new['inputs_and_workspace']['workspace'])
    feedback = TaskFeedback(store, project, run, authority=authority)
    for row in entries:
        path = row['path']
        if row == previous.get(path):
            continue
        if not (_advisory_feedback_link(row) and _advisory_feedback_link(previous.get(path))):
            raise ValueError('pure revision requires advisory feedback links')
        reqs, tasks = row.get('requirement_refs', []), row.get('task_refs', [])
        roles = row.get('roles', ['agent', 'worker'])
        if (any(not isinstance(values, list) or any(not isinstance(v, str) for v in values)
                for values in (reqs, tasks, roles)) or not roles or not set(roles) <= {'agent','worker'}
                or not (reqs or tasks) or not set(reqs) <= formal_requirements(new).keys() or not set(tasks) <= nodes):
            raise ValueError('feedback link requires a current requirement or task scope')
        relative_files([path])
        target = workspace._path(path)
        if not target.is_file() or target.stat().st_size > 4096:
            raise ValueError('feedback link must be a bounded project-local pointer')
        with target.open('rb') as stream:
            raw = stream.read(4097)
        if len(raw)>4096 or hashlib.sha256(raw).hexdigest() != row.get('sha256'):
            raise ValueError('feedback link content hash mismatch')
        feedback.resolve_link(json.loads(raw), authenticate=True)


def validate_requirement_change(current, frozen, operation):
    from cgkn.artifacts.evidence_identity import identity
    old=current['config'];new=frozen['config']
    from cgkn.state.goal_config import scoped_checker_specs
    from cgkn.application.goal_driven import checker_source_mismatches
    for scoped in scoped_checker_specs(new):
        if checker_source_mismatches(new,completion=scoped):
            raise ValueError('scoped checker source identity mismatch')
    amendment=new.get('requirement_extension' if operation=='extend' else 'requirement_revision',{})
    if amendment.get('parent_config_identity')!=identity(current) or not amendment.get('authority_reference'):
        raise ValueError('requirement change requires exact parent and explicit user authority')
    if any(current.get(k)!=frozen.get(k) for k in set(current)|set(frozen) if k not in {'config','checker'}):
        raise ValueError('requirement change cannot authorize framework replacement')
    if 'python_test_subjects' in new.get('completion',{}):
        from cgkn.application.goal_driven import validate_python_test_subjects
        validate_python_test_subjects(new)
    mutable={'growth_constraints','root_goal','requirements','completion','requirement_revision','requirement_extension','context_documents','project_notes'}
    if operation == 'revise':
        mutable.update({'objective_weights', 'goal_objective_weights'})
    objective_weights(new)
    prior_resource=old.get('completion',{}).get('resource_authorization')
    if (old.get('resource_and_effect_limits')==new.get('resource_and_effect_limits')
        and prior_resource is not None and new.get('completion',{}).get('resource_authorization')!=prior_resource):
        raise ValueError('unchanged resource limits must retain committed authorization reference')
    if (old.get('resource_and_effect_limits')==new.get('resource_and_effect_limits')
        and old.get('completion',{}).get('provider_partitions',[])!=new.get('completion',{}).get('provider_partitions',[])):
        raise ValueError('partition change requires explicit resource revision')
    if old.get('resource_and_effect_limits')!=new.get('resource_and_effect_limits'):
        validate_resource_revision(current,new,amendment.get('resource_authorization'))
        mutable.add('resource_and_effect_limits')
    for key in set(old)|set(new):
        if key not in mutable and old.get(key)!=new.get(key):raise ValueError('requirement change cannot alter permissions, budget, inputs or lineage: '+key)
    before=formal_requirements(old);after=formal_requirements(new)
    additions={k:v for k,v in after.items() if k not in before}
    replacements={k:after.get(k) for k in before if before[k]!=after.get(k)}
    if operation=='extend' and (replacements or not additions):raise ValueError('extension must contain only new identities')
    if operation=='revise' and additions:raise ValueError('revision must address existing requirement identities')
    changed=set(additions)|set(replacements)
    feedback=amendment.get('user_feedback')
    if feedback is not None:
        from re import fullmatch
        if (not isinstance(feedback,dict) or set(feedback)!={'source','text','requirement_refs','evidence'}
                or feedback['source']!='user' or not isinstance(feedback['text'],str) or not feedback['text'].strip()
                or not isinstance(feedback['requirement_refs'],list)
                or any(not isinstance(ref,str) or ref not in after for ref in feedback['requirement_refs'])
                or not changed.intersection(feedback['requirement_refs'])):
            raise ValueError('user feedback requires text and a changed current requirement')
        evidence=feedback['evidence']
        if (not isinstance(evidence,dict) or set(evidence)!={'node_id','attempt_id','receipt_id','sha256'}
                or any(not isinstance(v,str) or not v for v in evidence.values())
                or not fullmatch('[a-f0-9]{64}',evidence['sha256'])):
            raise ValueError('user feedback requires a committed result identity')
    allowed_paths={row.get('source',{}).get('path') for reqs in (before,after) for key,row in reqs.items() if key in changed}
    previous={r['path']:r for r in old.get('context_documents',[])}
    following={r['path']:r for r in new.get('context_documents',[])}
    for path in set(previous)|set(following):
        if previous.get(path)==following.get(path):continue
        if (_pure_feedback_link_revision(current, frozen, operation)
                and _advisory_feedback_link(previous.get(path)) and _advisory_feedback_link(following.get(path))):
            continue
        refs=set((following.get(path) or previous[path]).get('requirement_refs',()))
        if path not in allowed_paths and (not refs or not refs<=changed):raise ValueError('unrelated context document change: '+path)
    return before,after,additions,replacements,amendment


def register_requirement_change(store, rd, frozen, operation):
    """Caller holds application.lock; registration never dispatches execution."""
    from cgkn.artifacts.evidence_identity import identity
    from cgkn.state import EventRecord
    current=current_goal_config(store,rd)
    if frozen==current:return 'APPLIED'
    *_,amendment=validate_requirement_change(current,frozen,operation)
    validate_resource_revision(current,frozen['config'],amendment.get('resource_authorization'),check_ledger_identity=True)
    _validate_requirement_feedback(store,rd,current['config'],amendment.get('user_feedback'))
    _validate_feedback_link_revision(store,current,frozen,operation)
    revision=identity(frozen);project=frozen['config']['project_id'];run=frozen['config']['run_id']
    store.immutable_json(rd/'goal-config-revisions'/(revision+'.json'),frozen)
    events=store.load_events(project,run) if (rd/'events.jsonl').exists() else ()
    if not any(e.event_id=='requirement-registered-'+revision for e in events):
        store.append_event(EventRecord('requirement-registered-'+revision,project,run,'GOAL_CONFIG_CHANGE_REGISTERED',
            data={'identity':revision,'parent_identity':identity(current),'operation':operation,'authority_reference':amendment['authority_reference']}))
    return 'REGISTERED'


def apply_pending_requirement_changes(store, rd):
    """Original owner (or idle-entry owner) consumes registered commands.

    Acceptance's atomic document publishes config + requirements together. Event
    projection is replayable after interruption and never makes a half-state live.
    """
    import json
    from cgkn.artifacts.evidence_identity import identity
    from cgkn.state import EventRecord
    from cgkn.runtime.acceptance import open_goal_acceptance
    from cgkn.runtime.node_authority import ExecutionAuthority
    with store.exclusive_file(rd/'application.lock',wait_seconds=5):
        current=current_goal_config(store,rd);project=current['config']['project_id'];run=current['config']['run_id']
        events=store.load_events(project,run) if (rd/'events.jsonl').exists() else ()
        finished={e.data.get('identity') for e in events if e.event_type in {'GOAL_CONFIG_EXTENDED','GOAL_CONFIG_REVISED','GOAL_CONFIG_CHANGE_REJECTED'}}
        applied=[]
        for event in events:
            if event.event_type!='GOAL_CONFIG_CHANGE_REGISTERED' or event.data['identity'] in finished:continue
            revision=event.data['identity'];frozen=json.loads((rd/'goal-config-revisions'/(revision+'.json')).read_text(encoding='utf-8'))
            if identity(frozen)!=revision:raise ValueError('registered requirement identity mismatch')
            operation=event.data['operation'];current=current_goal_config(store,rd)
            authority=ExecutionAuthority(store,project,run)
            with authority._lock():
                if identity(current)!=revision:
                    try:
                        before,after,additions,replacements,amendment=validate_requirement_change(current,frozen,operation)
                        _validate_requirement_feedback(store,rd,current['config'],amendment.get('user_feedback'))
                        _validate_feedback_link_revision(store,current,frozen,operation)
                    except (ValueError,OSError) as exc:
                        store.append_event(EventRecord('requirement-rejected-'+revision,project,run,'GOAL_CONFIG_CHANGE_REJECTED',
                            data={**event.data,'reason':str(exc)}));finished.add(revision);continue
                    tree=authority.committed_tree()
                    if tree:
                        changed_refs=set(replacements)
                        broad=current['config'].get('completion')!=frozen['config'].get('completion') or current['config']['resource_and_effect_limits']!=frozen['config']['resource_and_effect_limits']
                        affected={n['id'] for n in tree['tree']['nodes'] if broad or changed_refs & set(n['config'].get('requirement_bindings',{}))}
                        try:authority.assert_nodes_stable(affected)
                        except ValueError as exc:
                            store.append_event(EventRecord('requirement-rejected-'+revision,project,run,'GOAL_CONFIG_CHANGE_REJECTED',data={**event.data,'reason':str(exc)}));finished.add(revision);continue
                    saved=store.load_document(project,run,'goal_acceptance.json')
                    acceptance=open_goal_acceptance(store,project,run,before,saved['checker_bindings'])
                    try:
                        acceptance.change_requirements(additions=additions,replacements=replacements,
                            authority_reference=amendment['authority_reference'],expected_identity=identity(before),
                            checker_version_for=lambda goal: goal_checker(frozen['config'],goal)[1],
                            configuration_commit={'identity':revision,'parent_identity':identity(current),'operation':operation},
                            preserve_goal_conditions=amendment.get('preserve_goal_conditions'))
                    except ValueError as exc:
                        if identity(current_goal_config(store,rd))==revision:raise
                        store.append_event(EventRecord('requirement-rejected-'+revision,project,run,'GOAL_CONFIG_CHANGE_REJECTED',
                            data={**event.data,'reason':str(exc)}));finished.add(revision);continue
                store.append_event(EventRecord('requirement-applied-'+revision,project,run,
                    'GOAL_CONFIG_EXTENDED' if operation=='extend' else 'GOAL_CONFIG_REVISED',
                    data={**event.data,'status':'APPLIED'}))
                applied.append(revision);finished.add(revision)
        return applied


def _observation_publication(store, authority, node_id, binding, workspace):
    """Observe retained publication after proven no-effect repair, not revive PASS."""
    import json
    from cgkn.execution import BlockExecutionResult
    from cgkn.state.provenance import ProvenanceGate
    from cgkn.artifacts.evidence_identity import identity
    from cgkn.adapters.veriarbor.component_package import ComponentPackages
    project_id,run_id=authority.project_id,authority.run_id
    result=store.load_result(project_id,run_id,node_id)
    packages=ComponentPackages(store,project_id,run_id)
    if result.succeeded:
        receipt=authority.validate_execution_result(result)
        return result,receipt,packages.committed_artifacts(receipt,authority,workspace=workspace)
    proof=result.as_dict()['metadata'].get('reconciliation',{})
    outcome_unknown=bool(result.error and result.error.details.get('outcome_unknown'))
    if not binding or outcome_unknown:
        raise ValueError('local observation cannot repair unresolved producer')
    authority.assert_nodes_stable({node_id})
    rd=store.run_dir(project_id,run_id)
    checks=[json.loads(p.read_text(encoding='utf8')) for p in (rd/'attempts').glob('*/*.json')]
    matches=[c for c in checks if c['node_id']==node_id and c['status']=='SUCCEEDED'
              and c.get('metadata',{}).get('node_commit_receipt_id')==binding.get('receipt_id')]
    if len(matches)!=1:raise ValueError('OBSERVATION_RETAINED_RECEIPT_MISSING')
    retained=BlockExecutionResult.from_dict(matches[0])
    receipt,artifacts=packages.observed_artifacts(retained,authority,workspace=workspace)
    if {k:v['sha256'] for k,v in artifacts.items()}!=binding['artifacts']:
        raise ValueError('OBSERVATION_CANDIDATE_RECEIPT_MISMATCH')
    if proof.get('disposition')=='NOT_APPLIED':
        original=result.metadata.get('original_attempt_id','');store._validate_segment(original)
        previous=json.loads((rd/'attempts'/node_id/(original+'.json')).read_text(encoding='utf8'))
        if identity(previous)!=proof.get('source_receipt_hash'):
            raise ValueError('OBSERVATION_RECONCILIATION_SOURCE_MISMATCH')
        if not any(e.event_type=='EFFECT_RECONCILED' and e.node_id==node_id and e.attempt_id==result.attempt_id
                   and e.data.get('disposition')=='NOT_APPLIED' and e.data.get('original_receipt_hash')==identity(previous)
                   for e in store.load_events(project_id,run_id)):
            raise ValueError('OBSERVATION_RECONCILIATION_EVENT_MISSING')
        if not any(identity(c)==result.metadata.get('checker_receipt_hash') and c['status']=='SUCCEEDED'
                   and c['outputs'].get('effect_reconciliation')==proof for c in checks):
            raise ValueError('OBSERVATION_RECONCILIATION_CHECKER_MISSING')
        if not proof.get('evidence_refs'):raise ValueError('OBSERVATION_RECONCILIATION_EVIDENCE_MISSING')
        for ref in proof['evidence_refs']:ProvenanceGate(store,project_id,run_id).resolve(ref)
    elif (result.as_dict().get('outputs') or {}).get('modified_files'):
        raise ValueError('local observation cannot repair unresolved producer')
    return retained,receipt,artifacts


def revise_local_observation(store, project_id, run_id, *, checker_path, authority_reference, entrypoint=None):
    """Authorized local-only source/checker migration of receipt-qualified candidates.

    Uses the existing config revision and acceptance pointer. Does not extend a
    Provider window, change goals/limits, or certify behavior from artifacts.
    """
    from pathlib import Path
    import hashlib,json,datetime
    from cgkn.artifacts.evidence_identity import identity
    from cgkn.runtime.node_authority import ExecutionAuthority
    from cgkn.runtime.acceptance import open_goal_acceptance
    from cgkn.adapters.veriarbor.component_package import ComponentPackages
    from cgkn.state import EventRecord
    if not isinstance(authority_reference,str) or not authority_reference.strip():raise ValueError('explicit local observation authorization required')
    checker=Path(checker_path).resolve()
    if not checker.is_file() or checker.is_symlink():raise ValueError('invalid local checker')
    rd=store.run_dir(project_id,run_id);authority=ExecutionAuthority(store,project_id,run_id)
    with store.exclusive_file(rd/'application.lock',wait_seconds=5),authority._lock():
        store.require_current_project_run(project_id,run_id)
        current=current_goal_config(store,rd);config=current['config']
        if config['project_id']!=project_id or config['run_id']!=run_id:raise ValueError('observation run mismatch')
        if entrypoint is not None and config['completion'].get('scoped_checkers'):
            raise ValueError('receipt-bound production observation does not support scoped checkers')
        state=store.load_run(project_id,run_id)
        if any(n.status in {'RUNNING','UNKNOWN','PENDING'} for n in state.nodes.values()):raise ValueError('local observation requires idle resolved run')
        from cgkn.orchestration import CapabilityTree
        tree=authority.committed_tree();parsed=CapabilityTree.from_dict(tree['tree']);authority.validate_tree(parsed)
        executable={node.id for node in parsed.nodes if node.executable}
        candidates={};producer_results={};packages=ComponentPackages(store,project_id,run_id)
        for node in tree['tree']['nodes']:
            if node['id'] not in executable:continue
            # Code-entry binding below requires Provider production records.
            # General observations also consume receipt-qualified tool outputs.
            code_producer=node['config'].get('executor_ref')=='llm.cheap@1'
            if entrypoint is not None and not code_producer:continue
            result=store.load_result(project_id,run_id,node['id'])
            if not result.succeeded and not code_producer:continue
            if result.succeeded and not result.as_dict()['metadata'].get('deliverable_check',{}).get('verified_artifacts'):continue
            retained=config['completion'].get('candidate_production_binding',{}).get('candidate_receipts',{}).get(node['id'])
            result,receipt,artifacts=_observation_publication(store,authority,node['id'],retained,config['inputs_and_workspace']['workspace'])
            producer_results[node['id']]=result
            candidates[node['id']]={'receipt_id':receipt.receipt_id,'artifacts':{name:item['sha256'] for name,item in artifacts.items()}}
        if not candidates:raise ValueError('receipt-qualified candidates required')
        binding=None
        if entrypoint is not None:
            from pathlib import PurePosixPath
            name=PurePosixPath(entrypoint).as_posix()
            if PurePosixPath(name).is_absolute() or '..' in PurePosixPath(name).parts or '\\' in name:
                raise ValueError('OBSERVATION_ENTRY_OUTSIDE_CANDIDATE')
            if not any(name in row['artifacts'] for row in candidates.values()):
                raise ValueError('OBSERVATION_ENTRY_NOT_COMMITTED')
            proof_refs={}
            for node_id,row in candidates.items():
                result=producer_results[node_id]
                records=[]
                for path in (rd/'provider_calls').glob('*/request.json'):
                    request=json.loads(path.read_text(encoding='utf-8'))
                    if request.get('execution_identity')!=dict(project_id=project_id,run_id=run_id,node_id=node_id,attempt_id=result.attempt_id):continue
                    response=path.with_name('response.json')
                    if not response.is_file():continue
                    answer=json.loads(response.read_text(encoding='utf-8'))
                    if answer.get('identity')!=request.get('identity'):raise ValueError('OBSERVATION_PRODUCTION_IDENTITY_MISMATCH')
                    records.append({'request':str(path),'request_sha256':hashlib.sha256(path.read_bytes()).hexdigest(),
                        'response':str(response),'response_sha256':hashlib.sha256(response.read_bytes()).hexdigest(),
                        'attempt_id':result.attempt_id,'model':answer.get('model'),'routing':answer.get('routing',{}).get('identity_status')})
                if not records:raise ValueError('OBSERVATION_PRODUCTION_RECORD_MISSING: '+node_id)
                proof_refs[node_id]=records
            seeds={}
            for seed in config.get('seed_artifacts',[]):
                file=Path(config['inputs_and_workspace']['workspace'])/seed['destination']
                if not file.is_file() or hashlib.sha256(file.read_bytes()).hexdigest()!=seed['sha256']:
                    raise ValueError('OBSERVATION_SEED_IDENTITY_MISMATCH')
                seeds[seed['destination']]=seed['sha256']
            binding={'kind':'ReceiptBoundObservationEntry','generated_by':'Host deterministic observation registration',
                'entrypoint':name,'candidate_receipts':candidates,'production_records':proof_refs,
                'seed_artifacts':seeds,'requirement_refs':list(config['requirements']),
                'authority_reference':authority_reference}
        isolation=authority._isolate_interrupted_proposal_locked(ledger_path=config.get('budget_ledger'),
            candidates=candidates,authority_reference=authority_reference)
        authority.assert_nodes_stable({e['node_id'] for e in authority.events() if e['event_type']=='NODE_PERMIT_ISSUED'})
        for event in authority.events():
            if event['event_type']=='NODE_PERMIT_ISSUED' and authority.permit(event['data']['permit_id']).status=='ACTIVE':
                raise ValueError('active Permit prevents local source migration')
        frozen=deepcopy(current);new=frozen['config'];new['completion']['checker_path']=str(checker)
        new['completion']['checker_sha256']=hashlib.sha256(checker.read_bytes()).hexdigest()
        new['completion']['local_observation_only']=True
        if binding is not None:
            binding_path=rd/'observation-bindings'/(identity(binding)+'.json')
            store.immutable_json(binding_path,binding)
            new['completion']['public_acceptance_interface']={'binding':str(binding_path),'sha256':hashlib.sha256(binding_path.read_bytes()).hexdigest()}
            new['completion']['checker_args']=['--entry-binding',str(binding_path)]
            new['completion']['checker_sources']={str(binding_path):hashlib.sha256(binding_path.read_bytes()).hexdigest()}
            new['completion']['candidate_production_binding']=binding
        frozen['checker']=new['completion']['checker_sha256']
        frozen.update(framework_sources())
        new['completion']['observation_runtime_identity']=identity({'host':frozen['sources'],'core':frozen['core_sources']})
        parent=identity(current)
        new['local_observation_revision']={'parent_config_identity':parent,'authority_reference':authority_reference,
            'candidate_receipts':candidates,'proposal_isolation':isolation,'provider_dispatch':'FORBIDDEN','old_provider_window':'UNCHANGED'}
        revision=identity(frozen);store.immutable_json(rd/'goal-config-revisions'/(revision+'.json'),frozen)
        saved=store.load_document(project_id,run_id,'goal_acceptance.json')
        acceptance=open_goal_acceptance(store,project_id,run_id,formal_requirements(config),saved['checker_bindings'])
        acceptance.change_requirements(additions={},replacements={},authority_reference=authority_reference,
            expected_identity=identity(formal_requirements(config)),checker_version_for=lambda goal: goal_checker(new,goal)[1],
            configuration_commit={'identity':revision,'parent_identity':parent,'operation':'revise-local-observation'})
        store.append_event(EventRecord('local-observation-'+revision,project_id,run_id,'GOAL_FRAMEWORK_REVISED',
            data={'identity':revision,'parent_identity':parent,'authority_reference':authority_reference,
                  'candidate_receipts':candidates,'provider_dispatch':'FORBIDDEN','evidence_applicability':'checker identity changed; independent observation required'}))
        return frozen


def validate_observation_production(store, project_id, run_id, completion, workspace):
    """Recheck receipt-bound entry and production references at observation time."""
    from pathlib import Path
    from cgkn.runtime.node_authority import ExecutionAuthority
    from cgkn.adapters.veriarbor.component_package import ComponentPackages
    from cgkn.artifacts.evidence_identity import file_hash
    binding=completion.get('candidate_production_binding')
    if binding is None:return None
    authority=ExecutionAuthority(store,project_id,run_id)
    packages=ComponentPackages(store,project_id,run_id)
    with authority._lock():
        for node,row in binding['candidate_receipts'].items():
            result,receipt,actual=_observation_publication(store,authority,node,row,workspace)
            if receipt.receipt_id!=row['receipt_id'] or {k:v['sha256'] for k,v in actual.items()}!=row['artifacts']:
                raise ValueError('OBSERVATION_CANDIDATE_RECEIPT_MISMATCH')
            for record in binding['production_records'][node]:
                for kind in ['request','response']:
                    if file_hash(record[kind])!=record[kind+'_sha256']:
                        raise ValueError('OBSERVATION_PRODUCTION_IDENTITY_MISMATCH')
        for name,digest in binding['seed_artifacts'].items():
            if file_hash(Path(workspace)/name)!=digest:raise ValueError('OBSERVATION_SEED_IDENTITY_MISMATCH')
    return binding


def qualified_production_experience(root):
    """Attribute only an observed entry's exact bytes to its actual writer.

    Other project participants get no credit. All references are revalidated
    through the existing execution and acceptance owners on every projection.
    """
    import hashlib, json, pathlib
    from datetime import datetime
    from cgkn.state import FileRunStore
    from cgkn.runtime.acceptance import open_goal_acceptance
    try:
        store=FileRunStore(root.parents[1]);frozen=current_goal_config(store,root);c=frozen['config']
        completion=c['completion'];binding=completion.get('candidate_production_binding')
        if not binding:return {}
        if hashlib.sha256(pathlib.Path(completion['checker_path']).read_bytes()).hexdigest()!=completion['checker_sha256']:return {}
        for path,sha in completion.get('checker_sources',{}).items():
            if hashlib.sha256(pathlib.Path(path).read_bytes()).hexdigest()!=sha:return {}
        validate_observation_production(store,c['project_id'],c['run_id'],completion,c['inputs_and_workspace']['workspace'])
        saved=json.loads((root/'goal_acceptance.json').read_text(encoding='utf8'))
        acceptance=open_goal_acceptance(store,c['project_id'],c['run_id'],formal_requirements(c),saved['checker_bindings'])
        view=acceptance.view()
        if view['hard_verdict']!='VERIFIED':return {}
        checks=[r for r in saved['checks'] if r['verdict']=='VERIFIED' and r['observation'].get('checker_version')==root_checker_identity(c)]
        if not checks:return {}
        entry=binding['entrypoint'];credit={}
        for node,row in binding['candidate_receipts'].items():
            if entry not in row['artifacts']:continue
            for record in binding['production_records'][node]:
                request=json.loads(pathlib.Path(record['request']).read_text(encoding='utf8'))
                response=json.loads(pathlib.Path(record['response']).read_text(encoding='utf8'))
                value=json.loads(response['text'])
                writes=[a for a in value.get('actions',[]) if a.get('path')==entry and isinstance(a.get('content'),str)]
                # FileActions.write_text uses the platform text newline policy.
                content=writes[0]['content'].replace('\n',__import__('os').linesep).encode() if len(writes)==1 else b''
                if len(writes)!=1 or hashlib.sha256(content).hexdigest()!=row['artifacts'][entry]:continue
                credit[request['identity']]={'status':'VERIFIED_ENTRY_BEHAVIOR','sample_key':row['receipt_id'],
                    'entrypoint':entry,'artifact_sha256':row['artifacts'][entry],
                    'producer_receipt':row['receipt_id'],'observation_receipt':checks[-1]['receipt_hash'],
                    'checker_identity':root_checker_identity(c),'configuration_identity':hashlib.sha256(json.dumps(frozen,ensure_ascii=False,sort_keys=True,separators=(',',':')).encode()).hexdigest(),
                    'acceptance_path':str(root/'goal_acceptance.json'),'scope':'Exact observed entry behavior, not whole project or other producers'}
        return credit
    except (OSError,ValueError,KeyError,TypeError,AttributeError):return {}


def qualified_execution_progress(root):
    """A current committed business artifact breaks a no-progress streak.

    This is execution progress only, never model business-success credit.
    Placeholder observers and mere admitted proposals cannot reset a streak.
    """
    import hashlib, json, pathlib
    from datetime import datetime
    from cgkn.state import FileRunStore
    from cgkn.runtime.node_authority import ExecutionAuthority
    from cgkn.adapters.veriarbor.component_package import ComponentPackages
    progress=[]
    try:
        store=FileRunStore(root.parents[1]);c=current_goal_config(store,root)['config']
        authority=ExecutionAuthority(store,c['project_id'],c['run_id'])
        packages=ComponentPackages(store,c['project_id'],c['run_id'])
        for path in (root/'node_results').glob('*.json'):
            raw=json.loads(path.read_text(encoding='utf8'))
            if not raw.get('metadata',{}).get('implementation_progress',{}).get('business_artifact_delta'):continue
            result=store.load_result(c['project_id'],c['run_id'],raw['node_id'])
            if not result.succeeded:continue
            try:
                receipt=authority.validate_execution_result(result)
                artifacts=packages.committed_artifacts(receipt,authority,workspace=c['inputs_and_workspace']['workspace'])
                if not artifacts:continue
                progress.append({'node_id':raw['node_id'],'at':datetime.fromisoformat(raw['ended_at']).timestamp(),
                    'receipt_id':receipt.receipt_id,'receipt_path':str(path),
                    'artifacts':{k:v['sha256'] for k,v in artifacts.items()}})
            except (ValueError,KeyError,RuntimeError,OSError):continue
    except (ValueError,KeyError,RuntimeError,OSError):pass
    return progress


def qualify_model_history(root):
    """Application-owned authentication; no model or transport supplied credit."""
    return {'positive': qualified_production_experience(root),
            'progress': qualified_execution_progress(root)}


def qualified_model_experience(root):
    from cgkn.providers.routing import model_experience
    return model_experience(root, qualify=qualify_model_history)
