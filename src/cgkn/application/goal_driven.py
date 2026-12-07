"""Goal-only application wiring over ProjectSession, not a business scheduler."""
from dataclasses import asdict,replace
from copy import deepcopy
from pathlib import Path
import hashlib,json,os,re,subprocess,sys
from cgkn.agent import ProjectSession
from cgkn.agent.composer import AgentComposer,AGENT_SCHEMA,normalize_root_parent,action_interface
from cgkn.agent.planning_scope import HostPlanningScope
from cgkn.agent.project_agent import AdmissionPolicy
from cgkn.executors import ExecutorRegistry,FileExecutor,LLMExecutor,PythonTestExecutor
from cgkn.executors.protocol import ExecutorDescriptor
from cgkn.execution import BlockExecutionResult,BlockStatus
from cgkn.execution.deliverables import FileDeliverableChecker,SubjectDeliverableChecker
from cgkn.orchestration import CapabilityTree
from cgkn.orchestration.leaf_contract import build_leaf_contract
from cgkn.providers import ModelRoleConfig
from cgkn.providers.recording import RecordedCompletionClient
from cgkn.runtime import DAGRunner
from cgkn.runtime.node_authority import ExecutionAuthority
from cgkn.state import FileRunStore
from cgkn.runtime.acceptance import open_goal_acceptance as GoalAcceptance
from cgkn.state.acceptance import identity,requirement_gap_id,requirement_subject_refs
from cgkn.state.task_feedback import TaskFeedback
from veriarbor.capability import CapabilityContract,GoalGap
from .project_strategy import working_strategy,evolution_request,working_strategy_declaration,formal_requirements,growth_constraints
from .project_strategy import objective_priorities, objective_weights
from .project_strategy import checker_input_protocol, project_intent_constraints

# One definition feeds the public interface and the compiler's allowed fields.
def response_capacity(config, fallback):
    """Actual sourced Worker capacity, separate from the requested default size."""
    from cgkn.providers.text_wire import ADAPTER_MAX_OUTPUT_TOKENS
    rows=config.get('resource_and_effect_limits',{}).get('model_routing',{}).get('candidates',[])
    capacities=[row['max_output_tokens'] for row in rows if row.get('authorized') is True
                and row.get('available') is True and type(row.get('max_output_tokens')) is int
                and row['max_output_tokens']>0]
    return min(ADAPTER_MAX_OUTPUT_TOKENS,max(capacities)) if capacities else fallback


REPAIR_CONFIG_FIELDS = ('goal','worker_instructions','read_paths','verified_artifact_change_reason','recovered_submission')
UNSUPPORTED_EDIT_OPERATIONS = {'replace_executor','replace_node'}

BUSINESS_BINDING_INSTRUCTION = ('目标工作：把每个新增节点自己的 requirement_refs 声明在 edits[].payload.config.requirement_refs 中；允许多个需求与独立节点。 '
    'decision_audit.requirement_refs 只概括提案本身，不把绑定广播到其节点。 '
    'Host 推导完整的已注册目标链接与策略身份，而不选择主需求。 '
    '探索是可选的：以正的有界预算、理由与可观测度量显式请求。 '
    '省略或零探索预算即不请求探索资源。')
BUSINESS_BINDING_AUDIT_SCHEMA = {'description':BUSINESS_BINDING_INSTRUCTION}
BUSINESS_BINDING_CONSTRAINT = {}

PROJECT_AGENT_USAGE = (
    'VeriArbor keeps goals, capability contracts, results and independent acceptance across sessions. '
    'Choose and perform ordinary work with your runtime. Start with current requirements and failures, '
    'then inspect existing capabilities, dependency Ports and current receipts before rebuilding. '
    'Preserve compatible Port behavior and repair the affected branch. Submit formal changes through '
    'the current proposal interface. Only an independent check of current evidence verifies a goal.'
)
WORKER_USAGE = (
    'Read the admitted task, applicable requirements, dependency evidence and previous failures. '
    'Choose your implementation and tests within scope, preserve declared Ports, and submit candidate '
    'outputs for independent acceptance. Use declared reads for needed details.'
)

EXECUTOR_INTERFACES = {
    'llm.cheap@1': {'parameter_schema': {'type':'object','required':['target_paths'], 'properties': {
        'response_output_tokens': {'type':'integer','minimum':1,'description':'Host-bounded per-response allocation; not the project total.'},
        'target_paths': {'type':'array','minItems':1,'uniqueItems':True,
            'description':'Exact public output files, not directories. Observer-owned outputs are forbidden.',
            'items':{'type':'string','minLength':1,'pattern':r'[^/\\]$'}},
        'component_roots': {'type':'array','uniqueItems':True,
            'description':'Relative subdirectories for internal implementation/tests; never workspace root (.) or parent (..). Omit component_roots when exact public target_paths suffice.',
            'items':{'type':'string','minLength':1,'pattern':r'^(?![./\\]+$)(?!.*(?:^|[/\\])\.\.(?:[/\\]|$)).+$'}},
        'read_paths': {'type':'array','uniqueItems':True,
            'description':'Static authorized read-only inputs must exist. A future input may be absent only with read_bindings referencing a declared dependency producer output Port; receipt and identity are resolved before execution. Disjoint from every write scope.',
            'items':{'type':'string','minLength':1}},
        'output_ports': {'type':'object','additionalProperties':{'type':'object',
            'required':['path','meaning'], 'additionalProperties':False,
            'properties':{'path':{'type':'string'},'meaning':{'type':'string','minLength':1}}}},
        'read_bindings': {'type':'object','description':'Read path to declared producer output Port; requires a real depends_on edge. Host includes bound paths in read_paths; do not duplicate them. A read_path uniquely matched by a dependency Port can omit its binding.',
            'additionalProperties':{'type':'object','required':['node','port'], 'additionalProperties':False,
                'properties':{'node':{'type':'string'},'port':{'type':'string'}}}},
        'expected_delta': {'type':'string','minLength':1},
        'recovered_submission': {'type':['object','null'],'description':'Omit or use null for no recovery; existing recovery objects retain source identity and candidate hash checks at execution.'}}},
        'runtime_constraints': ['Static read paths must exist and remain read-only. Ordinary Worker future reads may be absent only when read_bindings names a declared dependency producer Port; resolve committed receipt and content identity before consumer execution.',
            'Public targets must not be existing directories; component roots must not be existing files.',
            'Observer-owned artifacts are reserved to their declared executor, including enclosing component roots.'],
        'target_paths':'Exact public output files; component_roots authorize internal implementation and test files',
        'recovered_submission':'Optional explicit recovery of an existing candidate attempt: source_node, source_attempt, candidate_hashes and explicit submit: true submits without Provider; false resumes the bounded Worker from those exact bytes'},
    'local.file@1': {'config_fields':['action','path','offset_chars','limit_chars'],
        'actions':['read_file','list_files'],
        'read_file':'UTF-8 page: default 6000, maximum 12000 characters; follow next_offset_chars'},
    'local.python-test@1': {'config_fields':['pytest_args']},
    'local.command@1': {'config_fields':['invocation_id','entrypoint','read_paths'],
        'description':'Observe a declared completion execution by invocation_id. Supply Python entrypoint and complete program read_paths; Host runs isolated fresh outputs and records authenticated process evidence.'},
    'goal.acceptance@1': {'config_fields':['acceptance_goal_id']},
    'local.component@1': {'config_fields':['package_identity','implementation_node','entrypoint','interface','inputs','bindings','output_paths','compatibility_node'],
            'description':'Does not generate source code. Invoke an existing imported package_identity OR implementation_node plus entrypoint and interface (input_ports, output_ports, effect_contract). The implementation dependency may be planned; actual committed bytes are resolved at execution. Bind inputs to declared dependency output ports; use only operator-declared adapters. Host registers content-bound candidate packages, never inherited PASS.'},
}


def executor_parameter_schema(row):
    """One declaration supplies the public schema and compiler validation."""
    declared=deepcopy(row.get('parameter_schema',{}))
    props={'executor_ref':{'type':'string','minLength':1},'goal':{'type':'string','minLength':1},
           'worker_instructions':{'type':'string','minLength':1,'description':'Current method/instructions; goal retains external capability semantics.'},
           'requirement_refs':{'type':'array','minItems':1,'uniqueItems':True,'items':{'type':'string'},
               'description':"This node's goal links at edits[].payload.config.requirement_refs; proposal-wide audit refs do not bind multiple goals to nodes."},
           'optional_strategy':{'type':'boolean','description':'Optional strategy flag; omit it or provide true/false, never null.'}}
    props.update({name:{} for name in row.get('config_fields',())})
    props.update(declared.get('properties',{}))
    return {'type':'object','properties':props,'additionalProperties':False,
            'required':list(dict.fromkeys(['executor_ref','goal',*declared.get('required',[])]))}


def executor_config_error(field, actual, rule, message):
    exc=ValueError(f'{field}: {message}; actual={actual!r}; rule={rule}')
    exc.field_path=['payload','config',*(field.split('.') if field!='config' else [])]
    exc.actual=actual;exc.rule=rule
    return exc


def resolve_requirement_refs(node, cfg, parent, declarations, proposal_refs):
    """Resolve exact declared relationships, never guess from prose or broadcast."""
    if cfg.get('requirement_refs'):
        return list(cfg['requirement_refs'])
    if len(proposal_refs)==1:
        return list(proposal_refs)
    inherited=declarations.get(parent,{}) if parent else {}
    linked=inherited.get('requirement_refs') or inherited.get('requirement_intent',{}).get('requirement_refs',[])
    if not proposal_refs and not linked:
        return []  # Unbound inspection is not business coverage.
    if len(linked)==1 and (not proposal_refs or linked[0] in proposal_refs):
        return list(linked)
    raise executor_config_error('requirement_refs',node,
        {'candidates':list(proposal_refs),'parent':parent,'parent_refs':list(linked)},
        'AMBIGUOUS_REQUIREMENT_BINDING: choose the requirements this work serves; no global broadcast')


def validate_executor_config(cfg, row):
    from jsonschema import Draft202012Validator
    schema=executor_parameter_schema(row)
    errors=sorted(Draft202012Validator(schema).iter_errors(cfg),
                  key=lambda e:tuple(str(x) for x in e.path))
    if errors:
        error=errors[0];field='.'.join(str(x) for x in error.path) or 'config'
        if error.validator=='required':
            field=next((name for name in error.validator_value if name not in cfg),'config')
        actual=('<MISSING>' if error.validator=='required' else
                len(error.instance) if error.validator in {'minItems','maxItems'} else error.instance)
        if error.validator=='additionalProperties':
            # A read-only tool cannot be silently promoted to a writer: name the
            # exact undeclared configuration fields against this executor's
            # declared fields, instead of the opaque jsonschema message.
            extras=sorted(k for k in cfg if isinstance(cfg,dict) and k not in schema.get('properties',{}))
            message=("unexpected configuration fields "+', '.join(repr(k) for k in extras)
                     +" are not declared for this executor; allowed configuration fields: "
                     +', '.join(sorted(schema.get('properties',{}))))
            field='config';actual=extras
        else:
            message=error.message
        raise executor_config_error(field,actual,{error.validator:error.validator_value},message)

def digest_file(p):
    digest = hashlib.sha256()
    with Path(p).open("rb") as stream:
        while chunk := stream.read(1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest()

def checker_facts(observed, returncode, known, *, unchanged, valid_exit_codes=(0,)):
    """Interpret the registered checker protocol, independently of task success.

    A missing measurement is UNKNOWN. Only an explicit boolean counterexample
    from a valid execution is a business failure. Nonzero codes are valid only
    when the operator's frozen checker contract explicitly declares them.
    """
    if isinstance(observed,dict) and observed.get('observation_error'):
        return {}
    if not unchanged or returncode not in valid_exit_codes or not isinstance(observed, dict):
        return {}
    checks = observed.get('requirements')
    if not isinstance(checks, dict) or set(checks)-set(known):
        return {}
    return {key: passed for key, passed in checks.items() if type(passed) is bool}


def checker_verdict(observed, returncode, required, known, *, unchanged, valid_exit_codes=(0,)):
    checks = checker_facts(observed, returncode, known, unchanged=unchanged, valid_exit_codes=valid_exit_codes)
    if not checks:
        return 'INSUFFICIENT_EVIDENCE'
    if any(checks.get(key) is False for key in required):
        return 'FAILED'
    if not all(checks.get(key) is True for key in required):
        return 'INSUFFICIENT_EVIDENCE'
    return 'VERIFIED'

def subject_identities(workspace, names, *, checker_sources=()):
    from cgkn.execution.file_actions import BoundedFileActions
    paths = BoundedFileActions(workspace)
    file_hashes = {}

    def subject_file_hash(path):
        key = str(path)
        if key not in file_hashes:
            file_hashes[key] = digest_file(path)
        return file_hashes[key]

    result = {}
    external = {'checker-source/'+identity(name): Path(name) for name in checker_sources}
    for name in names:
        if name == 'workspace':
            result[name] = _workspace_identity(workspace, subject_file_hash)
            continue
        if name in external:
            path = external[name]
            result[name] = subject_file_hash(path) if path.is_file() else identity({'missing': name})
            continue
        if not name.startswith('subject/'):
            raise ValueError('unknown application subject: ' + name)
        path = paths._path(name[8:])
        if path.is_file():
            result[name] = subject_file_hash(path)
        elif path.is_dir():
            result[name] = _workspace_identity(path, subject_file_hash)
        else:
            result[name] = identity({'missing': name})
    return result


def checker_source_mismatches(config, *, completion=None):
    if completion is None:
        completion = config['completion']
    sources = {**completion.get('checker_sources', {}),
               completion['checker_path']: completion['checker_sha256']}
    mismatches = []
    for path, expected in sources.items():
        try:
            matches = Path(path).is_file() and digest_file(Path(path)) == expected
        except OSError:
            matches = False
        if not matches:
            mismatches.append(path)
    return mismatches


def registered_test_scope(config, args):
    # A single explicitly named test may use an operator-defined observation.
    targets = [arg for arg in args if arg not in {'-q', '-v', '-x'}]
    if len(targets) != 1:
        return None
    test_path = targets[0]
    declaration = config['completion'].get('python_test_subjects', {}).get(test_path)
    if declaration is None:
        return None
    return ['subject/'+name for name in [test_path, *declaration['workspace']]] + [
        'checker-source/'+identity(path) for path in declaration.get('checker_sources', [])]


def validate_python_test_subjects(config):
    cases = config['completion'].get('python_test_subjects', {})
    if not isinstance(cases, dict):
        raise ValueError('python_test_subjects must map a test path to its observed inputs')
    compatibility_paths = {row['test_path'] for row in config.get('component_compatibility_checks', [])}
    if cases.keys() & compatibility_paths:
        raise ValueError('a compatibility test already has an independent observation scope')
    for test_path, declaration in cases.items():
        if (not isinstance(declaration, dict) or set(declaration)-{'workspace', 'checker_sources'}
                or not isinstance(declaration.get('workspace'), list)
                or not isinstance(declaration.get('checker_sources', []), list)):
            raise ValueError('test scope requires workspace paths and optional registered checker sources')
        relative_files([test_path, *declaration['workspace']])
        if not test_path.endswith('.py'):
            raise ValueError('test scope requires an explicit Python test path')
        sources = declaration.get('checker_sources', [])
        if (any(not isinstance(path, str) for path in sources)
                or not set(sources) <= config['completion'].get('checker_sources', {}).keys()):
            raise ValueError('test scope references an undeclared external checker source')
        scope = registered_test_scope(config, [test_path])
        if len(scope)>64 or len(scope)!=len(set(scope)):
            raise ValueError('test scope must name at most 64 distinct subjects')


def workspace_identity(root):
    return _workspace_identity(root, digest_file)


def _workspace_identity(root, hash_file):
    paths = sorted(root.rglob('*'))
    if any(path.is_symlink() for path in paths):
        raise ValueError('workspace symlinks are outside this bounded file adapter')
    files = {}
    for path in paths:
        relative = path.relative_to(root)
        if (relative.parts[:2] != ('inputs', 'runtime-results')
                and not {'__pycache__', '.pytest_cache'}.intersection(path.parts)
                and path.is_file()):
            files[relative.as_posix()] = hash_file(path)
    return identity(files)
from cgkn.execution.node_effects import child_environment

from cgkn.execution.file_actions import relative_files

def deduplicate_gap_view(gaps,acceptance,results,feedback):
    """Lossless references into existing one-copy context objects, not state."""
    return [{'requirement_ref':g['requirement_ref'],
             'requirement_ref_path':'goal_acceptance.requirements.'+g['requirement_ref'],
             'acceptance_goal_ids':[x['id'] for x in g['acceptance']],
             'user_feedback_ref':'task_feedback.user_feedback',
             'observation_node_ids':[x['node_id'] for x in g['observations']],
             **{k:v for k,v in g.items() if k not in {'requirement_ref','requirement','acceptance','user_feedback','observations'}}} for g in gaps]

class GoalComposer(AgentComposer):
    public_binding_constraint = BUSINESS_BINDING_CONSTRAINT
    """Mechanical contract compiler; Agent retains decomposition and selection."""
    host_compiled_interface=True

    def execution_interface_instructions(self):
        return ('Host 编译内部契约、身份与权限。只提供以下公开 config 字段。 '
                '不要提供 leaf_contract、input_paths、edit_id 或 provenance。 '
                '新的独立节点可以省略 node_id，由 Host 推导；被引用的工作使用描述性的 node_id 标签，而非 hash。 '
                'Host 仅从唯一声明的父节点/单一目标推导 requirement_refs；歧义工作必须指定自己的 refs，绝不全局广播。 '
                '通过 available_context 调查，而不创建业务节点；具体问题使用 needs_escalation。 '
                '执行器字段与描述见 task_feedback.executor_interfaces；响应 schema 强制相同定义。')

    def requirement_gap_bindings(self, *, acceptance_view=None, priorities=None):
        # Objective missing verification evidence, NOT an invented failed test or
        # a numeric judgement of subjective product quality. Existing acceptance
        # and immutable requirements are the only source of this derived view.
        view=self.session.acceptance.view() if acceptance_view is None else acceptance_view
        if priorities is None:
            priorities = objective_priorities(self.goal_config, view).get('requirement_priorities', {})
        registered=dict(self.session.admission_policy.goal_gaps);bindings={}
        for ref,description in self.goal_config['requirements'].items():
            goals=[g for g in view.get('goals',[]) if ref in g.get('requirement_refs',[])]
            # A near goal (parent_goal_id) is a refinement of its parent, not an
            # independent local obligation: the root condition stays the binding
            # evidence owner. Only parent-less non-root goals are independent locals.
            local=[g for g in goals if g['id']!='root' and g['requirement_refs']==[ref] and not g.get('parent_goal_id')]
            root=next((g for g in goals if g['id']=='root'),None)
            if local:
                # All independent local obligations remain required; a Root
                # failure cannot erase already applicable local observations.
                goal=next((g for g in local if g.get('verdict')!='VERIFIED'),local[0])
                goals=local;root=None
            else:goal=None
            if goal is None and root is None and len(goals)!=1:continue
            goal=goal or root or goals[0]
            gid=requirement_gap_id(self.goal_config['project_id'],ref,description,goal['id'])
            classified = 'objective' in view['requirements'][ref]
            verdict = view['obligations'][ref]['verdict'] if classified else goal.get('verdict')
            verified=verdict=='VERIFIED'
            old=registered.get(gid,{})
            registered[gid]=asdict(GoalGap(gap_id=gid,goal_id=goal['id'],metric_id='verified_acceptance_evidence',
                target=1,current=1 if verified else 0 if verdict=='FAILED' else None,status='CLOSED' if verified else 'OPEN',
                root_impact=(priorities or {}).get(ref,1.0),
                capability_ids=tuple(old.get('capability_ids',()))))
            bindings[ref]={'gap_id':gid,'goal_id':goal['id'],'requirement_ref':ref,
                'basis':'current GoalAcceptance verification evidence; not an executed failure or a product quality judgement',
                'acceptance_verdict':verdict,'status':registered[gid]['status']}
        self.session.admission_policy=replace(self.session.admission_policy,goal_gaps=registered)
        return bindings
    def _prepare_public_schema(self):
        self.decision_schema=deepcopy(AGENT_SCHEMA)
        self.decision_schema['required'].remove('decision_id')
        self.decision_schema['properties'].pop('decision_id',None)
        edit_schema=self.decision_schema['properties']['edits']['items']
        edit_schema['required']=[k for k in edit_schema['required'] if k not in {'edit_id','provenance','node_id'}]
        edit_schema['allOf'].append({'if':{'properties':{'operation':{'not':{'const':'add_node'}}}},'then':{'required':['node_id']}})
        for field in ('edit_id','provenance'):edit_schema['properties'].pop(field,None)
        edit_schema['properties']['operation']['enum']=[op for op in edit_schema['properties']['operation']['enum'] if op not in UNSUPPORTED_EDIT_OPERATIONS]
        nodes=getattr(self,'_public_tree',None)
        groups=self.repair_groups(nodes) if nodes else []
        node_ids=[node for group in groups for node in group['node_ids']]
        for group in [*groups,{'node_ids':None,'config_fields':('goal','verified_artifact_change_reason')}]:
            fields=group['config_fields'];ids=group['node_ids']
            parameter_properties=group.get('parameter_properties',{})
            condition={'operation':{'const':'update_config'},'node_id':{'enum':ids} if ids is not None else {'not':{'enum':node_ids}}}
            properties={key:(deepcopy(parameter_properties[key]) if key in parameter_properties else
                            {'type':'array','items':{'type':'string'}} if key=='read_paths' else
                            {'type':'string','minLength':1} if key in REPAIR_CONFIG_FIELDS else deepcopy(parameter_properties.get(key,{}))) for key in fields}
            edit_schema['allOf'].append({'if':{'required':['operation'],'properties':condition},
                'then':{'properties':{'payload':{'properties':{'config':{'type':'object','properties':properties,'additionalProperties':False}}}}}})
        interfaces=self.executor_interfaces()
        config_schema={'type':'object','required':['executor_ref','goal'],
            'properties':{'executor_ref':{'enum':sorted(interfaces)},'goal':{'type':'string','minLength':1}},
            'allOf':[{'if':{'required':['executor_ref'],'properties':{'executor_ref':{'const':ref}}},
                'then':{'properties':executor_parameter_schema(row)['properties'],
                        'required':executor_parameter_schema(row)['required'], 'additionalProperties':False}} for ref,row in interfaces.items()]}
        edit_schema['allOf'].append({'if':{'required':['operation'],'properties':{'operation':{'const':'add_node'}}},
            'then':{'properties':{'payload':{'if':{'required':['capability_ref','config'],'properties':{
                'capability_ref':{'const':''},'config':{'not':{'required':['executor_ref']}}}},
                'then':{'properties':{'config':{'type':'object','required':['goal'],'properties':{
                    'goal':{'type':'string','minLength':1},'requirement_refs':{'type':'array','items':{'type':'string'}}},'additionalProperties':False}}},
                'else':{'properties':{'config':config_schema}}}}}})
        descriptors={e.descriptor.executor_ref:e.descriptor for e in self.session.runner.registry.list()}
        for ref in interfaces:
            supported_refs=list(descriptors[ref].supported_refs)
            if '*' not in supported_refs:
                edit_schema['allOf'].append({'if':{'properties':{'operation':{'const':'add_node'},
                    'payload':{'properties':{'config':{'required':['executor_ref'],'properties':{'executor_ref':{'const':ref}}}}}}},
                    'then':{'properties':{'payload':{'properties':{'capability_ref':{'enum':[*supported_refs,'']}}}}}})

    def pending_user_changes(self):
        store=self.session.store;config=self.goal_config
        rd=store.run_dir(config['project_id'],config['run_id'])
        if not (rd/'goal-config.json').exists() or not (rd/'events.jsonl').exists():return False
        events=store.load_events(config['project_id'],config['run_id'])
        registered={e.data['identity'] for e in events if e.event_type=='GOAL_CONFIG_CHANGE_REGISTERED'}
        done={e.data.get('identity') for e in events if e.event_type in {'GOAL_CONFIG_EXTENDED','GOAL_CONFIG_REVISED','GOAL_CONFIG_CHANGE_REJECTED'}}
        return bool(registered-done)

    def consume_user_changes(self):
        if not self.pending_user_changes():return []
        from cgkn.application.project_strategy import apply_pending_requirement_changes,current_goal_config
        config=self.goal_config;rd=self.session.store.run_dir(config['project_id'],config['run_id'])
        applied=apply_pending_requirement_changes(self.session.store,rd)
        if applied:
            current=current_goal_config(self.session.store,rd)['config']
            config.clear();config.update(deepcopy(current))
            self.session.acceptance._reload()
            self.session.admission_policy=replace(self.session.admission_policy,growth_constraints=growth_constraints(config,self.workspace))
            roles=config['resource_and_effect_limits']['models']
            self.client.routing_policy=config['resource_and_effect_limits'].get('model_routing')
            self.config=ModelRoleConfig('agent',**roles['planner'])
            self.session.runner.registry.resolve('llm.cheap@1','*').config=ModelRoleConfig('worker',**roles['worker'])
            self.working_strategy=working_strategy_declaration(config,
                prompt=self.additional_instructions+self.execution_interface_instructions())
        return applied

    def accepts_historical_goal(self, previous, current):
        # Only a committed user revision can change the display goal. The graph
        # retains its historical identity; this does not refresh any receipt.
        from cgkn.application.project_strategy import current_goal_config
        rd=self.session.store.run_dir(self.goal_config['project_id'],self.goal_config['run_id'])
        if not (rd/'goal-config.json').exists():return False
        frozen=current_goal_config(self.session.store,rd)
        if frozen['config']!=self.goal_config or current!=self.goal_config['root_goal']:return False
        seen=set()
        while True:
            config=frozen['config']
            if config['root_goal']==previous:return True
            amendment=config.get('requirement_revision',config.get('requirement_extension',{}))
            parent=amendment.get('parent_config_identity')
            if not parent or parent in seen:return False
            seen.add(parent)
            path=rd/'goal-config-revisions'/(parent+'.json')
            if not path.exists():path=rd/'goal-config.json'
            frozen=json.loads(path.read_text(encoding='utf-8'))
            if identity(frozen)!=parent:raise ValueError('goal revision lineage mismatch')

    def current_project_intent(self, *, acceptance_view=None):
        # One view of the currently committed requirements, not a second store.
        config=self.goal_config
        view=self.session.acceptance.view() if acceptance_view is None else acceptance_view
        directory = self.session.store.run_dir(config['project_id'], config['run_id'])
        return {'overall_goal':config['root_goal'],
            'user_visible_outcomes':[row['description'] for row in view['requirements'].values()],
            'major_acceptance_categories':list(view['requirements']),
            'delivery_expectations':[config['completion'].get('description',config['root_goal'])],
            **project_intent_constraints(config, directory),
            'resource_and_effect_limits':deepcopy(config['resource_and_effect_limits']),
            'requirement_revision':identity(view['requirements'])}

    def project_context(self, *, role, node_id=None, node_config=None, acceptance_view=None, execution_run_id=None):
        """Read-only handoff from current authority and existing decision records."""
        from cgkn.protocol.adaptive_context import ContextPacker
        config=self.goal_config; store=self.session.store
        run_id=execution_run_id or config['run_id']
        directory=store.run_dir(config['project_id'],run_id)
        view=self.session.acceptance.view() if acceptance_view is None else acceptance_view
        intent=self.current_project_intent(acceptance_view=view)
        requirements={ref:row['description'] for ref,row in view.get('requirements',{}).items()} or dict(config['requirements'])
        contract=(node_config or {}).get('leaf_contract',{})
        authority=self.session.runner._authority(config['project_id'],run_id)
        committed=authority.committed_tree()
        decisions=[]
        if (directory/'events.jsonl').exists():
            admitted=[e for e in store.load_events(config['project_id'],run_id)
                      if e.event_type=='PROJECT_PROPOSAL_ADMITTED']
            for event in admitted[-3:]:
                path=directory/'agent'/('decision-%02d.json'%event.data['decision_number'])
                if not path.exists():continue
                decision=json.loads(path.read_text(encoding='utf-8'))
                edits=decision.get('edits',[])
                if node_id and not any(e.get('node_id')==node_id for e in edits):continue
                decisions.append({'ref':store.evidence_reference(path),'summary':decision.get('summary',''),
                    'reason':decision.get('reason',''),'affected_contracts':[e.get('node_id') for e in edits],
                    'replaced_decisions':[{'node_id':e.get('node_id'),'changed_fields':[k for k in e.get('payload',{}).get('config',{}) if k!='leaf_contract'],
                        'replacement_goal':e.get('payload',{}).get('config',{}).get('goal'),'reason_for_change':decision.get('reason','')} for e in edits if e.get('operation')=='update_config']})
        handoff={'goal_ref':{'project_id':config['project_id'],'root_goal':config['root_goal'],
                           'leaf_goal':contract.get('leaf_goal')},
            'contract_ref':{'tree_version':(committed or {}).get('tree_version'),
                            'leaf_contract_sha256':identity(contract) if contract else None},
            'important_decisions':decisions,'decision_reasons':[d['reason'] for d in decisions],
            'must_preserve':{'requirements':requirements,'intent':intent if role=='agent' else {k:v for k,v in intent.items() if k in {'constraints','forbidden_operations'}},
                             'effects':contract.get('effect_domains',[]),'target_scope':contract.get('target_scope',[])},
            'may_change':['Internal algorithm and implementation within current admitted contract; propose contract changes through Admission.'],
            'open_questions':[{'goal_id':g['id'],'verdict':g['verdict']} for g in view.get('goals',[]) if g['verdict']!='VERIFIED'],
            'needed_context_refs':[r['path'] for r in config.get('context_documents',[])],
            'acceptance_refs':{'complete':view.get('complete',False),
                'obligations':view.get('obligations',{}),'goals':[
                {k:g.get(k) for k in ('id','verdict','evidence','requirement_refs',
                    'task_refs','subject_refs','checker','checker_version')} for g in view.get('goals',[])]},
            'retained_requirements':list(requirements),
            'verification_needed':'Current independent acceptance after any admitted implementation change'}
        handoff['requirement_details']=view.get('requirements',{})
        handoff['requirement_revision']=identity(view.get('requirements',{}))
        if role=='worker' and node_config:
            relevant=set(node_config.get('requirement_bindings',{})) or set(requirements)
            handoff['must_preserve']['requirements']={k:v for k,v in requirements.items() if k in relevant}
            handoff['requirement_details']={k:v for k,v in view.get('requirements',{}).items() if k in relevant}
            handoff['retained_requirements']=sorted(relevant)
            handoff['global_obligation_refs']=sorted(requirements)
            result_path=directory/'node_results'/(node_id+'.json')
            if result_path.exists():
                from types import SimpleNamespace
                handoff['execution_feedback']=self.session._failure_details(config['project_id'],run_id,
                    SimpleNamespace(failed_nodes=(node_id,),blocked_nodes=()))
            if committed:
                tree = CapabilityTree.from_dict(committed['tree'])
                if node_id in tree.by_id:
                    feedback = TaskFeedback(store, config['project_id'], run_id, authority=authority)
                    localized = feedback.localized(tree, node_id, limit=3)
                    observations = [feedback.observation(row)
                                    for row in localized['items'] + localized['advisory_experience']]
                    if observations:
                        handoff['related_task_feedback'] = observations
        # Public discovery, not the controller's private input fixture or oracle.
        handoff['declared_invocations']=[{key:row[key] for key in ('id','requirement_refs','expected_exit_codes')}
            for row in config['completion'].get('executions',[])]
        handoff['invocation_rule']='All operator-declared observations for a goal are required dependencies of its goal.acceptance node. Choose an available executor compatible with the actual entrypoint; absent independent observations cannot establish completion.'
        history=self.session.acceptance.data.get('requirement_revisions',[])
        handoff['recent_requirement_changes']=[{
            'previous_identity':row.get('previous_identity'),'current_identity':row.get('current_identity'),
            'added_requirements':sorted(row.get('additions',{})),
            'replaced_requirements':sorted(row.get('replacements',{})),
            'authority_reference':row.get('authority_reference'),
            'history_ref':str(directory/'goal_acceptance.json')+'#/requirement_revisions/'+str(index),
            'record_sha256':identity(row),
            'applicability':'Historical replacement record; current obligations are requirement_details.'}
            for index,row in enumerate(history) if index>=len(history)-3]
        handoff['unknowns']={key:row['unknowns'] for key,row in view.get('requirements',{}).items() if row.get('unknowns')}
        handoff['growth_constraints']=dict(self.session.admission_policy.growth_constraints)
        notes=config.get('project_notes',{})
        handoff['working_notes']={'authority':'Advisory only; formal requirements, evidence and permits prevail.','notes':notes}
        existing=config.get('project_document')
        relative=existing or 'inputs/runtime-results/project-'+identity([config['project_id'],config['run_id']])[:16]+'/PROJECT.md'
        projection_file=directory/'project-projection.json'
        legacy = not existing and projection_file.is_file()
        expected = None
        if legacy:
            document='# Project intent (derived, non-authoritative)\n\n'+json.dumps({
            'root_goal':config['root_goal'],'confirmed_requirements':requirements,
            'user_stories':intent.get('user_visible_outcomes',list(requirements.values())),
            'story_source':'current committed GoalAcceptance requirements; original intent retained by reference',
            'constraints':intent.get('constraints',[]),'forbidden_operations':intent.get('forbidden_operations',[]),
            'acceptance':config['completion'].get('description',requirements),
            'acceptance_state':'UNKNOWN until current independent checks verify the goal',
            'mutable_assumptions_and_design':notes,
            'may_change':handoff['may_change'],
            'authority':'Formal GoalAcceptance, admitted contracts and execution permits prevail. Markdown grants no authority.'},ensure_ascii=False,indent=2)+'\n'
            path=self.workspace/relative
            if not path.resolve().is_relative_to(self.workspace.resolve()) or any(p.is_symlink() for p in [path,*path.parents] if p.is_relative_to(self.workspace)):
                raise ValueError('project document projection outside workspace')
            path.parent.mkdir(parents=True,exist_ok=True)
            with store.exclusive_file(directory/'project-projection.lock',wait_seconds=5):
                prior=json.loads(projection_file.read_text(encoding='utf-8')) if projection_file.exists() else None
                expected_projection=hashlib.sha256(document.encode('utf-8')).hexdigest()
                actual=digest_file(path) if path.is_file() else None
                if actual is None or actual==expected_projection or (prior and prior['path']==relative and actual==prior['sha256']):
                    if actual!=expected_projection:
                        temporary=path.with_suffix('.pending')
                        temporary.write_text(document,encoding='utf-8',newline='\n');os.replace(temporary,path)
                    store.atomic_json(projection_file,{'path':relative,'sha256':expected_projection})
                # An unknown or manually edited document is never overwritten.
                # ContextPacker reports its stale identity as a visible conflict.
                expected=expected_projection
        authorized_inputs={'inputs/'+r['name']:r['sha256'] for r in config.get('inputs_and_workspace',{}).get('inputs',[])}
        declared=[{**r,**({'sha256':authorized_inputs[r['path']]} if r['path'] in authorized_inputs else {})} for r in config.get('context_documents',[])]
        for document_ref in declared:
            # Role labels cannot hide current required business semantics from the Planner.
            if document_ref.get('required') and document_ref.get('requirement_refs'):
                document_ref['roles']=list(dict.fromkeys([*document_ref.get('roles',[]),'agent','worker']))
            refs=document_ref.get('requirement_refs',[])
            if not isinstance(refs,list) or any(ref not in self.session.acceptance.requirements for ref in refs):
                raise ValueError('context document has unresolved requirement_refs')
            relevant=set((node_config or {}).get('requirement_bindings',{}))
            if node_id and refs and ContextPacker.matches_audience(document_ref, {node_id}, relevant):
                document_ref['task_refs']=list(dict.fromkeys([*document_ref.get('task_refs',[]),node_id]))
            elif refs and not document_ref.get('task_refs'):
                # Agent can select a future task without preassigned node names.
                # Required omission is attributed to requirements until dispatch.
                document_ref['task_refs']=['requirement:'+ref for ref in refs]
        # New projects already have these facts in the handoff. Keep custom
        # documents and the existing reader contract for legacy projections.
        requests = declared
        if existing:
            requests = [{'path': relative, 'roles': ['agent'], 'mode': 'full'}, *declared]
        elif legacy:
            requests = [{'path': relative, 'roles': ['agent'], 'sha256': expected, 'mode': 'summary', 'summary':
                'Derived project document; current Root Goal and complete Requirements are in handoff.goal_ref and handoff.must_preserve. '
                'This document grants no authority. Current notes: '+json.dumps(notes,ensure_ascii=False)}, *declared]
        documents=ContextPacker.documents(self.workspace,requests,role=role,task_ref=node_id,
                                          already_loaded=contract.get('read_subjects',{}))
        feedback = TaskFeedback(store, config['project_id'], run_id, authority=authority)
        diagnostics = []
        linked = feedback.linked_context(documents['materials'], declared, diagnostics=diagnostics, strict_required=True)
        if linked:
            handoff['linked_task_feedback'] = linked
        if diagnostics:
            handoff['link_diagnostics'] = diagnostics
        documents['conflicts']=[{'path':r['path'],'reason':'PROJECT_DOCUMENT_DIFFERS_FROM_FORMAL_INTENT'} for r in documents['audit'] if legacy and r['path']==relative and r['reason']=='STALE_VERSION']
        if existing:documents['conflicts'].append({'path':existing,'reason':'SEMANTIC_AGREEMENT_NOT_VERIFIED; formal intent remains authoritative'})
        return {'usage':PROJECT_AGENT_USAGE if role=='agent' else WORKER_USAGE,
                'handoff':handoff,'documents':documents}

    def prepare_context(self,context):
        if hasattr(self,'component_packages'):
            context=replace(context,retrieved_knowledge={**context.retrieved_knowledge,
                'component_candidates':self.component_packages.catalog(self.goal_config.get('reuse_context',{}))})
        self._public_tree=context.tree
        interface_identity=identity([self.executor_interfaces(),context.tree.as_dict(),
            [asdict(e.descriptor) for e in self.session.runner.registry.list()]])
        if getattr(self,'_interface_identity',None)!=interface_identity:
            self._prepare_public_schema()
            self._interface_identity=interface_identity
        acceptance_view=self.session.acceptance.view()
        objectives = objective_priorities(self.goal_config, acceptance_view)
        objective_gaps = (TaskFeedback.objective_gaps(acceptance_view, objectives['requirement_priorities'])
                          if objectives else [])
        bindings=self.requirement_gap_bindings(acceptance_view=acceptance_view,
                                               priorities=objectives.get('requirement_priorities'))
        path=Path(self.goal_config.get('budget_ledger',self.run_root/'provider-budget.json'));limits=self.goal_config['resource_and_effect_limits']
        ledger=json.loads(path.read_text(encoding='utf-8')) if path.exists() else None
        totals=ledger.get('totals',{}) if ledger else {}
        remaining={}
        for cap,key in [('max_api_calls','api_calls'),('max_input_tokens','input_tokens'),('max_output_tokens','output_tokens'),('max_estimated_cost','estimated_cost')]:
            remaining[key]=max(0,limits[cap]-totals.get(key,0)) if limits.get(cap) is not None else None
        obligations=acceptance_view.get('obligations',{})
        unfinished=[key for key,row in obligations.items() if row.get('verdict')!='VERIFIED']
        if not unfinished:unfinished=list(self.goal_config['requirements'])
        if objectives:
            unfinished = [gap['requirement_ref'] for gap in objective_gaps]
        remaining_calls=remaining.get('api_calls')
        if remaining_calls is None:remaining_calls=limits.get('max_api_calls')
        strategy=working_strategy(self.goal_config)
        # The recursive strategy-adjustment loop may set an adjusted context
        # expansion value inside the admitted bounds; it overrides the static
        # declared preference and is consumed here by the actual context limit.
        requested_expansions=getattr(self, 'adjusted_context_expansions', None) or strategy['context_expansions']
        if remaining_calls is None:
            # Configurations without a provider call cap retain the existing
            # protocol bound; no fictional remaining budget is reported.
            execution_reserve=None
            context_expansion_limit=requested_expansions
        else:
            # Count already declared unfinished Provider work, not user clauses.
            # This is an advisory lower bound plus a configurable safety margin;
            # exact shared-ledger reservations still guard every dispatch.
            pending_provider_nodes=[node.id for node in context.tree.nodes if node.executable
                and 'external_network' in node.config.get('leaf_contract',{}).get('effect_domains',[])
                and context.execution_results.get(node.id,{}).get('status')!='SUCCEEDED'
                and node.config.get('executor_ref')!='host.project-agent@1']
            execution_reserve=max(strategy['execution_reserve_base'],len(pending_provider_nodes))
            context_expansion_limit=min(requested_expansions,max(0,remaining_calls-execution_reserve))
        self.max_context_expansions=context_expansion_limit
        project_context=self.project_context(role='agent',acceptance_view=acceptance_view,
                                             execution_run_id=context.run_id)
        document_paths={r['path'] for r in self.goal_config.get('context_documents',[])}
        public_artifacts=dict(context.retrieved_knowledge.get('public_artifacts', {}))
        for item in self.goal_config.get('inputs_and_workspace',{}).get('inputs',[]):
            if 'inputs/'+item['name'] in document_paths:continue  # selected once by ContextPacker
            source=(self.workspace/'inputs'/item['name']).resolve()
            if not source.is_relative_to(self.workspace/'inputs') or source.is_symlink():raise ValueError('authorized input scope changed')
            if digest_file(source)!=item['sha256']:raise ValueError('authorized input identity changed')
            try:content=source.read_text(encoding='utf-8')
            except UnicodeError:continue  # binary inputs remain explicit file references, not guessed text
            public_artifacts[item['name']]={'path':'inputs/'+item['name'],'sha256':item['sha256'],'content':content}
        compact={}
        for node,result in context.execution_results.items():
            outputs=result.get('outputs',{});metadata=result.get('metadata',{})
            usage = result.get('usage', {})
            measured = {
                key: usage[key]
                for key in ('provider_attempts', 'input_tokens', 'output_tokens')
                if type(usage.get(key)) is int and usage[key] >= 0
            }
            if type(result.get('duration_ms')) is int and result['duration_ms'] > 0:
                measured['duration_ms'] = result['duration_ms']
                measured['duration_basis'] = 'execution_result'
            else:
                summary = outputs.get('summary')
                stage = summary.get('stage_elapsed_seconds') if isinstance(summary, dict) else None
                if type(stage) in (int, float) and 0 < stage < float('inf'):
                    measured['duration_ms'] = round(stage * 1000)
                    measured['duration_basis'] = 'executor_stage_elapsed_seconds'
            # Small required facts (checker verdict, summary, ...) stay in the
            # always-present execution_results projection. The large body
            # (read content, file lists) is attention-selected in context_items.
            small_outputs={k:outputs[k] for k in strategy['result_fields'] if k in outputs}
            body={}
            if isinstance(outputs.get('content'),str):
                body.update({k:outputs[k] for k in ['path','content','offset_chars','next_offset_chars','total_chars'] if k in outputs})
            if isinstance(outputs.get('files'),(list,tuple)):body['files']=list(outputs['files'])[:80]
            compact[node]={**{k:result.get(k) for k in ['attempt_id','status','error']},
                'outputs':small_outputs,
                **({'last_attempt_cost': measured} if measured else {}),
                'body':body,
                'metadata':{k:metadata[k] for k in ['node_commit_receipt_id','raw_execution_receipt_ref','deliverable_check',
                    'candidate_ref','candidate_hashes','submission_intent','recovery_source'] if k in metadata},
                'full_result_ref':str(self.session.store.run_dir(context.project_id,context.run_id)/'node_results'/(node+'.json'))}
        archive_view=[]
        state_path=self.session.store.run_dir(context.project_id,context.run_id)/'run_state.json'
        if state_path.exists():
            state=self.session.store.load_run(context.project_id,context.run_id)
            for node, row in compact.items():
                record = state.nodes.get(node)
                if record is not None:
                    row['recorded_attempts'] = len(record.attempts)
            for node,versions in state.archived_nodes.items():
                raw=json.dumps(versions,ensure_ascii=False,sort_keys=True,indent=2).encode('utf-8')
                name='inputs/runtime-results/archive-'+hashlib.sha256(raw).hexdigest()+'.json'
                target=self.workspace/name;target.parent.mkdir(parents=True,exist_ok=True)
                if target.exists() and target.read_bytes()!=raw:raise ValueError('archive projection identity mismatch')
                if not target.exists():target.write_bytes(raw)
                archive_view.append({'node_id':node,'versions':len(versions),
                    'historical_status':versions[-1]['execution']['status'],
                    'evidence_applicability':'HISTORICAL_ONLY',
                    'readable_ref':{'path':name,'sha256':hashlib.sha256(raw).hexdigest(),'tool':'local.file@1 read_file'}})
        # Immutable readable projections; authority remains in FileRunStore.
        recent=set(list(compact)[-strategy['recent_results']:]) if strategy['recent_results'] else set()
        for node,row in compact.items():
            raw=json.dumps(context.execution_results[node],ensure_ascii=False,sort_keys=True,indent=2).encode('utf-8')
            name='inputs/runtime-results/'+hashlib.sha256(raw).hexdigest()+'.json'
            target=self.workspace/name;target.parent.mkdir(parents=True,exist_ok=True)
            if target.exists() and target.read_bytes()!=raw:raise ValueError('result projection identity mismatch')
            if not target.exists():target.write_bytes(raw)
            row['readable_result_ref']={'path':name,'sha256':hashlib.sha256(raw).hexdigest(),'tool':'local.file@1 read_file with pagination'}
            if node not in recent or len(json.dumps(row['body'],ensure_ascii=False))>14000:
                row['body']={'status':'full output available by readable_result_ref; no facts inferred or discarded from authority'}
        from cgkn.application.project_strategy import requirement_feedback
        feedback=[*self.goal_config.get('feedback',[]),*requirement_feedback(self.goal_config)]
        checks={row['receipt_hash']:row for row in self.session.acceptance.data['checks']}
        business_failures=[]
        for goal in acceptance_view.get('goals',[]):
            if goal['verdict']!='FAILED' or not goal.get('evidence'):
                continue
            row=checks.get(goal['evidence']['receipt_hash'])
            if not row:
                continue
            oracle=row.get('observation',{}).get('observed',{}).get('oracle',{})
            failed = [key for key, passed in oracle.get('requirements', {}).items()
                      if passed is False and key in goal['requirement_refs']]
            observations = oracle.get('observations') or {}
            reasons = {}
            for key in failed:
                observation = observations.get(key)
                detail = observation.get('observed') if isinstance(observation, dict) else None
                if isinstance(detail, dict) and isinstance(detail.get('reason'), str):
                    reasons[key] = detail['reason'][:500]
            history = []
            for earlier in reversed(checks.values()):
                if (earlier['receipt_hash'] == row['receipt_hash']
                        or earlier['goal_id'] != row['goal_id']
                        or not row.get('applicability')
                        or earlier.get('applicability') != row['applicability']
                        or earlier.get('condition_hash') != row.get('condition_hash')
                        or earlier.get('verdict') not in {'FAILED', 'VERIFIED'}):
                    continue
                observed = earlier.get('observation', {}).get('observed', {}).get('oracle', {})
                facts = observed.get('requirements', {})
                history.append({
                    'receipt_hash': earlier['receipt_hash'], 'node_id': earlier['node_id'],
                    'attempt_id': earlier['attempt_id'], 'verdict': earlier['verdict'],
                    'same_subjects': earlier.get('subjects') == row.get('subjects'),
                    'requirements': {key: facts[key] for key in goal['requirement_refs'] if type(facts.get(key)) is bool},
                })
                if len(history) == 3:
                    break
            business_failures.append({'goal_id':goal['id'],'requirement_refs':goal['requirement_refs'],
                'failed_requirements':failed,'requirement_reasons':reasons,
                'reason':str(oracle.get('reason') or next(iter(reasons.values()), ''))[:500],
                'receipt_hash':row['receipt_hash'],'node_id':row['node_id'],'attempt_id':row['attempt_id'],
                'prior_observations':history,
                'readable_result_ref':compact.get(row['node_id'], {}).get('readable_result_ref')})
        gaps=[{'requirement_ref':k,'requirement':v,'acceptance':[g for g in acceptance_view.get('goals',[]) if k in g.get('requirement_refs',[])],
               'user_feedback':[row for row in feedback if k in row.get('requirement_refs',[k])][-8:],
               'observations':[{'node_id':n,'status':r.get('status'),'attempt_id':r.get('attempt_id'),
                                'error':r.get('error'),'full_result_ref':r.get('full_result_ref')} for n,r in compact.items()][-6:],
               'cause_status':'unverified unless supported by referenced observation'} for k,v in self.goal_config['requirements'].items()]
        gaps=deduplicate_gap_view(gaps,acceptance_view,compact,feedback)
        current_gaps = self.session.acceptance.progress_snapshot(
            self.session.admission_policy.goal_gaps.values(), self.session.admission_policy.capability_contracts)['gaps']
        gap_view = [dict(raw, priority=GoalGap(**raw).priority,
                         requires_diagnosis=GoalGap(**raw).requires_diagnosis) for raw in current_gaps.values()]
        gap_view = (sorted((g for g in gap_view if g['priority'] is None), key=lambda g:g['gap_id'])
                    + sorted((g for g in gap_view if g['priority'] is not None), key=lambda g:(-g['priority'],g['gap_id'])))
        # Dynamic attention producer (skeleton adaptation principle). Rank optional
        # observation summaries under the sourced soft budget; mandatory facts stay
        # outside context_items so no weight can drop them. Each deferred item keeps
        # its hash-bound full_result_ref and remains fetchable through the existing
        # resolver. This grants no authority and changes no verdict.
        from cgkn.protocol.adaptive_context import attention_items
        attention_candidates = []
        # Query-side relevance: a node that serves a still-open requirement is
        # goal-relevant; a currently-failed node is error-relevant. These signals
        # come from the current state, not static labels, so the same candidate
        # information ranks differently across goal/error/dependency conditions.
        open_refs = {ref for g in (context.goal_acceptance or {}).get('goals', [])
                     if g.get('verdict') != 'VERIFIED' for ref in g.get('requirement_refs', [])}
        if objectives:
            open_refs = set(unfinished)
        node_refs = {n.id: set(n.config.get('requirement_bindings', {})) for n in context.tree.nodes}
        for node, result in context.execution_results.items():
            if not isinstance(result, dict):
                continue
            status = result.get('status', 'UNKNOWN')
            failed = status in {'FAILED', 'BLOCKED', 'TIMED_OUT'}
            relevant_refs = node_refs.get(node, set()) & open_refs
            goal_relevant = (max((objectives['requirement_priorities'][ref] for ref in relevant_refs), default=0)
                             if objectives else bool(relevant_refs))
            attention_candidates.append({
                'id': node,
                # The attention value is the optional body (read content, file
                # lists), not a summary. The selection therefore controls the real
                # body that reaches the model request; required facts (status,
                # error, checker verdict) stay in execution_results.
                'value': {'node_id': node, **compact.get(node, {}).get('body', {})},
                'ref': compact.get(node, {}).get('full_result_ref') or ('result:' + node),
                'tier': 'B' if failed else 'C',
                'dependency_distance': 0 if failed else 1,
                'error_relevance': bool(failed),
                'goal_relevance': goal_relevant,
            })
        attention_list = attention_items(attention_candidates) if attention_candidates else []
        # execution_results keeps the required navigation facts plus the small
        # checker-verdict fields; the large optional body is attention-selected in
        # context_items, so a deferred body never re-enters through this field.
        # Full records stay in FileRunStore / node_results.
        minimal_results = {node: {k: row[k] for k in ('attempt_id', 'status', 'error', 'full_result_ref', 'readable_result_ref',
                                                     'outputs', 'last_attempt_cost', 'recorded_attempts') if k in row}
                           for node, row in compact.items()}
        prepared=replace(context,goal=self.goal_config['root_goal'],project_intent=self.current_project_intent(acceptance_view=acceptance_view),goal_acceptance=acceptance_view,execution_results=minimal_results,retrieved_knowledge={**context.retrieved_knowledge,'public_artifacts':public_artifacts},task_feedback={**context.task_feedback,
            'context_items':attention_list,
            'project_context':project_context,
            'user_feedback':feedback,
            'business_failures':business_failures,
            **({'objective_priorities': objectives, 'objective_gaps': objective_gaps} if objectives else {}),
            'strategy_decision_guidance': (
                'Choose the best expected remaining cost to meet the current goal. Consider the change, its execution '
                'and tests, and work still likely to follow, including adoption, repeated runs, maintenance and human '
                'effort. Keep time, tokens, money and compute in their own units. Use current acceptance, failures, '
                'observed gains and execution_results together. last_attempt_cost measures one recorded attempt; '
                'missing measurements and future costs are uncertain. Past spending is sunk; retain compatible results '
                'when useful. Continue while observed progress warrants it. A persistent gap, declining gains or '
                'regressions can justify widening search beyond the current model, evidence source, sequence or division '
                'of work. Reconstruct the solution from the unchanged goal and constraints when that would expose '
                'alternatives. A bounded trial can justify a higher initial cost when it resolves a consequential '
                'uncertainty. Use prior observations as history: check the subject and comparable quality evidence before '
                'inferring improvement or decline. Retry a rejected hypothesis only if a relevant condition changed. '
                'Earlier advisory_experience can contain a useful part of a failed or superseded method. '
                'Check its source, conditions and limitations, and compare the cost of composing it with compatible '
                'capabilities against the remaining work. Verify the combined result at the actual consumer. '
                'Narrow the search after a productive trial and adopt useful changes through normal admission. '
                'No fixed comparison, trigger or quota applies. All authorization and independent acceptance still apply.'
                + (' Use objective_gaps in priority order to compare the cost of a local fix with repeat work, '
                   'maintenance, or improving applicable reusable capability. Keep verified results when possible. '
                   'Use each checker observation within its tested scope and treat missing evidence as an open question. '
                   'Priority weights never waive a required condition.' if objectives else '')
            ),
            'archived_strategies':archive_view,
            'archive_instruction':'Use remove_node for a settled optional leaf with no live consumer or goal reference. Keep historical attempts. A local.component Port switch needs a committed independent compatibility observation, dependency edits and retry_node for the consumer. Related active or UNKNOWN effects must settle first.',
            'requirement_gap_bindings':bindings,
            'action_interface':action_interface(self.decision_schema),
            'repair_interface':{'available':'update_config' in self.decision_schema['properties']['edits']['items']['properties']['operation']['enum'],
                'config_fields':list(REPAIR_CONFIG_FIELDS) if 'update_config' in self.decision_schema['properties']['edits']['items']['properties']['operation']['enum'] else [],
                'node_groups':self.repair_groups(context.tree)
                    if 'update_config' in self.decision_schema['properties']['edits']['items']['properties']['operation']['enum'] else [],
                'condition':'existing compiler must preserve bound input identities, write scope, effects, ports and checker',
                'operation':'Use update_config for admitted repairs within existing effects/consumer contracts; retry an affected branch. Independent branches may be proposed together. Permission or bound-consumer changes require explicit authorized migration.'},
            'proposal_compile_limits':{'max_candidate_files':limits.get('max_candidate_files',128),'max_new_nodes':self.session.admission_policy.max_new_nodes,
                'inputs':'Static read_paths require existing authorized files. Ordinary Worker read_bindings and local.component Port bindings may reference declared depends_on producer Ports before files exist; runtime resolves current receipt-bound artifacts before consumption.'},
            'executor_interfaces':{k:{**v,'config_fields':['executor_ref','goal','requirement_refs','optional_strategy',*v['config_fields']]} for k,v in self.executor_interfaces().items()},
            'capability_governance':{**context.task_feedback.get('capability_governance',{}),'goal_gaps':gap_view,
                'diagnostic_gap_ids':[g['gap_id'] for g in gap_view if g['requires_diagnosis']],
                'proposal_instruction':BUSINESS_BINDING_INSTRUCTION+' Host 编译身份。UNKNOWN 需要用当前独立证据诊断，而不是在假设为零时优化。 '},
            'goal_gap_view':gaps,'evidence_catalog':self.goal_config.get('evidence_catalog',[]),
            'component_adapters':deepcopy(self.goal_config.get('component_adapters',{})),
            'resource_scope':{
            'remaining_including_reservations':remaining,'totals':totals,'ledger_ref':str(path) if ledger else None,
            'amount_basis':'configured estimate, not bill','models':limits.get('models',{}),
            'historical_model_quality':'UNKNOWN; no fabricated rankings',
            'remaining_calls':remaining_calls,'unfinished_requirements':unfinished,
            'execution_reserve':execution_reserve,'reserve_basis':'declared pending Provider nodes, at least configured safety margin; unknown future work is not a fixed chain per requirement','estimate_status':'LOWER_BOUND_NOT_DELIVERY_COST','context_expansion_limit':context_expansion_limit,
            'context_policy':'Small authorized inputs, small current results and small feedback are already inline at their exact sha256; do not fetch them again. A changed material has a new digest and remains fetchable. Each fetch is a provider call; keep the execution reserve for implementation, repair and independent acceptance.'}})
        evolution=evolution_request(self.goal_config,context.decision_number)
        if evolution:
            prepared=replace(prepared,task_feedback={**prepared.task_feedback,'project_evolution':evolution})
        declaration = working_strategy_declaration(self.goal_config,
            prompt=self.additional_instructions+self.execution_interface_instructions())
        if declaration.fingerprint != self.working_strategy.fingerprint:
            raise ValueError('WORKING_STRATEGY_CHANGED: declare a new configuration version')
        strategy_path = self.session.store.run_dir(context.project_id, context.run_id)/'working-strategy.json'
        if strategy_path.exists() and json.loads(strategy_path.read_text(encoding='utf-8'))!=declaration.as_dict():
            original=json.loads(strategy_path.read_text(encoding='utf-8'))
            before=deepcopy(original['parameters']);after=deepcopy(declaration.as_dict()['parameters'])
            if before['execution_config'].get('resource_and_effect_limits')!=after['execution_config'].get('resource_and_effect_limits'):
                from cgkn.application.project_strategy import committed_resource_authorization
                authority=committed_resource_authorization(self.session.store,strategy_path.parent,self.goal_config)
                if (authority is None or before['execution_config']['resource_and_effect_limits'] not in authority['authorized_before_limits']
                    or after['execution_config']['resource_and_effect_limits']!=authority['after_limits']):
                    raise ValueError('WORKING_STRATEGY_CHANGED: resource limits lack exact committed authority')
                after['execution_config']['resource_and_effect_limits']=deepcopy(before['execution_config']['resource_and_effect_limits'])
            if before.get('prompt')!=after.get('prompt') or before.get('working_preferences')!=after.get('working_preferences'):
                from cgkn.application.project_strategy import current_goal_config
                from cgkn.application.application_adapter import committed_adapter_prompt_revision
                from cgkn.state.goal_config import current_framework_matches
                frozen=current_goal_config(self.session.store,strategy_path.parent)
                events=self.session.store.load_events(context.project_id,context.run_id)
                # A source-derived prompt may change only after explicit source
                # registration, on the exact currently bound source bytes.
                if (frozen['config']!=self.goal_config or not frozen.get('sources')
                    or not (any(e.event_type=='GOAL_FRAMEWORK_REVISED' for e in events)
                        or committed_adapter_prompt_revision(self.session.store,strategy_path.parent,frozen,before['execution_config']))
                    or not current_framework_matches(frozen)):
                    raise ValueError('WORKING_STRATEGY_CHANGED: prompt lacks exact committed source revision')
                before['prompt']=after['prompt']
                if before['execution_config'].get('work_strategy')==after['execution_config'].get('work_strategy'):
                    before['working_preferences']=deepcopy(after['working_preferences'])
            for params in (before,after):
                for key in ('growth_constraints','root_goal','requirements','completion','requirement_revision','requirement_extension','context_documents','project_notes','local_observation_revision','objective_weights','goal_objective_weights'):
                    params['execution_config'].pop(key,None)
            if before!=after or not (self.session.acceptance.data.get('requirement_revisions') or self.session.acceptance.data.get('configuration_commit')):
                raise ValueError('WORKING_STRATEGY_CHANGED: requires authorized configuration revision')
            strategy_path=strategy_path.parent/'working-strategies'/(declaration.fingerprint+'.json')
        self.session.store.immutable_json(strategy_path, declaration.as_dict())
        prepared = replace(prepared, task_feedback={**prepared.task_feedback,
            'working_strategy':{'strategy_identity':declaration.fingerprint,
                'declaration_ref':self.session.store.evidence_reference(strategy_path)}})
        self._prepared_context_hash=identity(prepared.as_dict())
        return prepared

    def decide(self,context):
        if getattr(self,'_prepared_context_hash',None)!=identity(context.as_dict()):
            context=self.prepare_context(context)
        policy, known, catalog = self.session.admission_policy, self.session.known_capabilities, deepcopy(self.session.capability_catalog)
        try:
            return super().decide(context)
        except Exception:
            self.session.admission_policy, self.session.known_capabilities, self.session.capability_catalog = policy, known, catalog
            raise

    def executor_interfaces(self):
        declared={**deepcopy(EXECUTOR_INTERFACES), **{k:{f:deepcopy(v[f]) for f in ('config_fields','description','parameter_schema','runtime_constraints','protected_outputs') if f in v} for k,v in getattr(self,'application_executors',{}).items()}}
        session=getattr(self,'session',None)
        registry=getattr(getattr(session,'runner',None),'registry',None)
        if registry is None:return {}  # declarations alone are not executable authority
        registered={e.descriptor.executor_ref:e.descriptor for e in registry.list() if e.descriptor.enabled}
        available={ref:row for ref,row in declared.items() if ref in registered}
        protected={path:ref for ref,row in available.items() for path in row.get('protected_outputs',[])}
        for ref,row in available.items():
            if 'config_fields' not in row:
                row['config_fields']=list(row.get('parameter_schema',{}).get('properties',{}))
            if ref=='llm.cheap@1':
                row['runtime_constraints']=[*row.get('runtime_constraints',[]),{'protected_output_owners':protected}]
        return available

    def _acceptance_goal(self, config):
        goal_id = config.get('acceptance_goal_id', 'root')
        goals = self.session.acceptance.data['plans'][-1]['goals']
        goal = next((row for row in goals if row['id'] == goal_id), None)
        if goal is None:
            raise ValueError('unknown acceptance goal')
        return goal

    def repair_fields(self,node):
        ref=node.config.get('executor_ref');fields={'goal','worker_instructions','verified_artifact_change_reason'}
        if getattr(self,'application_executors',{}).get(ref,{}).get('fixed_implementation'):
            fields-= {'goal','worker_instructions'}
        if ref=='llm.cheap@1':fields.add('recovered_submission')
        if ref in {'llm.cheap@1','local.command@1'}:fields.add('read_paths')
        elif ref in getattr(self,'application_executors',{}) and ref in self.executor_interfaces():
            fields.update(self.executor_interfaces()[ref]['config_fields'])
        # These are Host authority, not mutable executor arguments.
        fields-=set(node.config.get('leaf_contract',{}))-{'read_paths'}
        fields-={'executor_ref','input_paths','leaf_contract','capability_contract_id','work_item','optional_strategy'}
        return tuple(sorted(fields))

    def repair_groups(self,tree):
        # Share one field definition for nodes with the same repair interface;
        # node IDs retain exact selection without duplicating schema/contracts.
        groups={}
        interfaces=self.executor_interfaces()
        for node in tree.nodes:
            if not node.executable:continue
            fields=self.repair_fields(node)
            properties=interfaces.get(node.config.get('executor_ref'),{}).get('parameter_schema',{}).get('properties',{})
            selected={k:properties[k] for k in fields if k in properties}
            key=(fields,json.dumps(selected,sort_keys=True))
            groups.setdefault(key,[]).append(node.id)
        return [{'node_ids':ids,'config_fields':list(fields),'parameter_properties':json.loads(schema)}
                for (fields,schema),ids in groups.items()]

    def _compile_application(self,executor,cfg,node,deps,declarations):
        options={'declarations':declarations} if executor=='local.component@1' else {}
        declaration=self.application_executors[executor]
        compiled,leaf=declaration['compile'](cfg,node,deps,self.workspace,**options)
        limit=self._application_candidate_limit(executor)
        if limit is not None:
            leaf={**leaf,'max_candidate_files':limit}
            compiled={**compiled,'leaf_contract':leaf}
        return compiled,leaf

    def _application_candidate_limit(self, executor):
        if not getattr(self,'application_executors',{}).get(executor,{}).get('inherit_candidate_file_limit'):
            return None
        return self.goal_config['resource_and_effect_limits'].get('max_candidate_files',128)

    def compile_proposal(self,value,context,*,inspection_executors=()):
        """Public proposal compilation; never admission or an authority grant."""
        if inspection_executors:
            if value.get('goal_plan') or not value.get('edits') or any(
                e.get('operation')!='add_node' or e.get('payload',{}).get('depends_on') or
                e.get('payload',{}).get('config',{}).get('executor_ref') not in inspection_executors for e in value['edits']):
                raise ValueError('RECONCILIATION_INSPECTION_ONLY')
            # No model prompt is prepared. Original normalization, Compiler,
            # effect admission and Permit validation still govern the checker.
            return self._normalize_decision(value,context)
        return self._normalize_decision(value,self.prepare_context(context))

    def worker_allocation_proposal(self,context,result):
        """Translate authenticated pending Worker scope into the SAME compiler."""
        from cgkn.execution.file_actions import relative_files, writable_path
        from cgkn.state.task_feedback import digest
        node=context.tree.by_id[result.node_id];cfg=node.as_dict()['config']
        authority=self.session.runner._authority(context.project_id,context.run_id)
        authority.validate_failed_execution(result)
        request=result.as_dict()['metadata']['worker_allocation_request']
        ceiling=self.goal_config.get('worker_allocation',{})
        allowed=relative_files(ceiling.get('write_roots',[]))
        paths=relative_files(request.get('write_paths',[]))
        for name in paths:
            if not writable_path(cfg['leaf_contract'],name) and not any(name.startswith(root+'/') for root in allowed):
                raise ValueError('WORKER_REQUEST_OUTSIDE_USER_AUTHORIZATION: '+name)
        output=request.get('max_output_tokens') or cfg.get('response_output_tokens') or self.session.runner.registry.resolve('llm.cheap@1',node.capability_ref).config.max_output_tokens
        cap=ceiling.get('max_response_output_tokens',response_capacity(self.goal_config,self.session.runner.registry.resolve('llm.cheap@1',node.capability_ref).config.max_output_tokens))
        if type(cap) is not int or cap<1:raise ValueError('invalid authorized response ceiling')
        output=min(output,cap)
        ledger_path=self.goal_config.get('budget_ledger')
        if ledger_path:
            # The same ledger lock as dispatch; UNKNOWN stays included. This is
            # a request ceiling, not a second reservation. reserve_call atomically
            # reserves the final complete wire request before the next dispatch.
            from cgkn.providers import budget
            with budget._locked(Path(ledger_path)):
                ledger=json.loads(Path(ledger_path).read_text(encoding='utf-8'))
                limits=ledger['limits'];totals=ledger['totals']
                if limits.get('max_api_calls') is not None and totals['api_calls']>=limits['max_api_calls']:
                    raise ValueError('WORKER_ALLOCATION_BUDGET_EXHAUSTED')
                if limits.get('max_output_tokens') is not None:output=min(output,limits['max_output_tokens']-totals['output_tokens'])
                if output<=0:raise ValueError('WORKER_ALLOCATION_BUDGET_EXHAUSTED')
        public={'executor_ref','goal','worker_instructions','requirement_refs',*self.executor_interfaces()['llm.cheap@1']['config_fields']}
        candidate={k:v for k,v in cfg.items() if k in public}
        candidate['target_paths']=list(dict.fromkeys([*cfg['target_paths'],*paths]));candidate['response_output_tokens']=output
        # Compile a replacement with the standard add compiler, retaining identity,
        # dependencies and the external semantic contract; normal Admission follows.
        reduced=replace(context,tree=CapabilityTree(context.tree.goal,tuple(n for n in context.tree.nodes if n.id!=node.id)))
        raw={'decision_id':'worker-allocation','summary':'Worker requested allocation','reason':'Authenticated pending Worker response',
            'request_run':True,'finish':False,'needs_escalation':False,'escalation_reason':'',
            'decision_audit':{'requirement_refs':list(cfg.get('requirement_intent',{}).get('requirement_refs',[])),
                'expected_outcome':'Apply only after ordinary Admission and a new execution Permit'},
            'edits':[{'operation':'add_node','node_id':node.id,'payload':{'capability_ref':node.capability_ref,
                'parent_id':node.parent_id,'depends_on':list(node.depends_on),'config':candidate}}]}
        value=self.compile_proposal(raw,reduced)
        added=next(e for e in value['edits'] if e['node_id']==node.id and e['operation']=='add_node')
        added['operation']='replace_node';added['payload'].pop('parent_id',None);added['payload'].pop('depends_on',None)
        added['payload']['config']['worker_allocation']={'request_attempt':result.attempt_id,
            'request_receipt_hash':digest(result.as_dict()),'source_permit':result.metadata['requested_from_permit'],
            'requested':request,'granted_write_paths':candidate['target_paths'],'granted_output_tokens':output}
        value['edits'].append({'edit_id':'allocation-retry-'+node.id,'operation':'retry_node','node_id':node.id,'payload':{},'provenance':{'source':'authenticated-worker-request'}})
        return value

    def _normalize_decision(self,value,context):
        # Compilation may discover local declarations, but a rejected batch must
        # not leave partial declarations for the next proposal to reuse.
        policy=self.session.admission_policy
        known=self.session.known_capabilities
        catalog=deepcopy(self.session.capability_catalog)
        try:
            prepared=deepcopy(value)
            if isinstance(prepared.get('edits'),list):
                prepared['edits']=[normalize_root_parent(edit) if isinstance(edit,dict) else edit
                                   for edit in prepared['edits']]
                for edit in prepared['edits']:
                    # The planning Permit anchor is not a business-tree parent.
                    # Root placement is purely mechanical; requirements,
                    # dependencies and effects are still admitted normally.
                    if edit.get('operation')=='add_node' and edit.get('payload',{}).get('parent_id')=='__host_planning_root__':
                        edit['payload']['parent_id']=''
                    if edit.get('operation')=='add_node' and not edit.get('node_id'):
                        edit['node_id']='work-'+identity([context.project_id,edit.get('payload',{})])[:20]
            return self._compile_decision(prepared,context)
        except Exception as exc:
            exc.edit_index=None if getattr(exc,'absolute_field_path',False) else getattr(self,'_compiling_edit_index',None)
            self.session.admission_policy=policy
            self.session.known_capabilities=known
            self.session.capability_catalog=catalog
            raise
        finally:
            self._compiling_edit_index=None

    def _compile_campaign_action(self, value, context):
        if not context.task_feedback.get('campaign'):
            raise ValueError('CAMPAIGN_ACTION_REQUIRES_CAMPAIGN')
        action = value['campaign_action']
        if not isinstance(action, dict) or not isinstance(action.get('operation'), str):
            raise ValueError('CAMPAIGN_ACTION_INVALID')
        if action['operation'] != 'WORK_ITEM':
            return value
        if set(action) != {'operation', 'item'} or value.get('edits') or any(
                value.get(k) for k in ('finish', 'needs_escalation')):
            raise ValueError('WORK_ITEM_REQUIRES_EXCLUSIVE_DECLARATION')
        from cgkn.orchestration.work_resolution import work_item, resolve_work
        item = work_item(action['item'])
        self.session.store._validate_segment(item['work_item_id'])
        if not set(item['acceptance_goals']) <= {g['id'] for g in context.goal_acceptance['goals']}:
            raise ValueError('WORK_ITEM_UNREGISTERED_ACCEPTANCE')
        if not set(item['effects']) <= self.session.admission_policy.allowed_effect_domains:
            raise ValueError('WORK_ITEM_EFFECT_SCOPE_EXCEEDED')
        for key, limit in item['budget'].items():
            if (type(limit) not in (int, float) or limit < 0 or
                    key not in self.session.admission_policy.execution_budget or
                    limit > self.session.admission_policy.execution_budget[key]):
                raise ValueError('WORK_ITEM_BUDGET_EXCEEDED')
        facts = []
        authority = self.session.runner._authority(context.project_id, context.run_id)
        for node in context.tree.nodes:
            if not node.executable:
                continue
            available = False
            try:
                result = self.session.store.load_result(context.project_id, context.run_id, node.id)
                if result.succeeded:
                    authority.validate_execution_result(result)
                    self.session.runner._validate_dependencies(context.project_id, context.run_id, [node.id])
                    available = True
            except (ValueError, RuntimeError):
                pass
            declared = node.config.get('work_item', {})
            facts.append({'node_id': node.id, 'capability_ref': node.capability_ref,
                'input_ports': dict(declared.get('input_ports', {})),
                'output_ports': dict(declared.get('output_ports', {})),
                'effects': list(node.config['leaf_contract']['effect_domains']), 'available': available})
        variants = {}
        campaign = getattr(self, 'campaign_memory', None)
        if campaign:
            for key, reference in campaign.state.get('strategy_refs', {}).items():
                declaration = self.session.store.read_reference(reference)
                variants[key] = {'capability_ref':declaration['parameters'].get('capability_ref')}
        resolution = resolve_work(item, contracts=self.session.admission_policy.capability_contracts,
                                  implementations=facts, variants=variants)
        if campaign and item.get('research'):
            from cgkn.agent.context_adaptation import research_reuse, validate_evidence
            research = item['research']
            evidence = [{'reference':r, 'value':validate_evidence(self.session.store.read_reference(r))}
                for r in campaign.state.get('context_adaptation', {}).get('evidence_refs', [])]
            reused = research_reuse(research['question'], research['context_ref'], research['source_scope'], evidence)
            if reused:
                from cgkn.execution import BlockExecutionResult
                for row in evidence:
                    if row['reference'] not in reused: continue
                    for reference in row['value'].get('execution_refs', []):
                        result = BlockExecutionResult.from_dict(self.session.store.read_reference(reference))
                        self.session.runner._authority(context.project_id, result.run_id).validate_execution_result(result)
                        self.session.runner._validate_dependencies(context.project_id,result.run_id,[result.node_id])
                resolution = {**resolution, 'kind':'EVIDENCE_REUSE', 'reason':'Fresh context-scoped research evidence',
                    'node_ids':[], 'evidence_refs':reused}
        action['resolution'] = resolution
        kind = resolution['kind']
        if kind == 'BUILD':
            # The existing delegated Worker uses these effect domains. A plan
            # must explicitly cover them; operator permission alone is not the
            # Agent's declaration of this work item's effects.
            if not {'filesystem', 'external_network', 'local_process'} <= set(item['effects']):
                raise ValueError('WORK_ITEM_WORKER_EFFECTS_UNDECLARED')
            if item['work_item_id'] in context.tree.by_id:
                raise ValueError('WORK_ITEM_EXISTS: repair requires an explicit Agent repair decision')
            paths = relative_files(item['mutation_scope'])
            # Source refs use the common leaf read-scope validation below;
            # candidate write restrictions deliberately forbid the inputs directory.
            reads = list(item['source_refs'])
            if not paths:
                raise ValueError('WORK_ITEM_BUILD_REQUIRES_MUTATION_SCOPE')
            contract = CapabilityContract(**self.session.admission_policy.capability_contracts[item['capability_ref']])
            if item['outcome'] != contract.semantic_goal:
                raise ValueError('WORK_ITEM_SEMANTIC_CONTRACT_MISMATCH')
            value['edits'] = [{'operation':'add_node', 'node_id':item['work_item_id'], 'payload':{
                'capability_ref':item['capability_ref'], 'parent_id':'', 'depends_on':[],
                'config':{'executor_ref':'llm.cheap@1', 'goal':item['outcome'], 'target_paths':paths,
                          'read_paths':reads, 'expected_delta':json.dumps(item, sort_keys=True)}}}]
        value['request_run'] = kind in {'BUILD', 'REUSE', 'COMPOSE'}
        return value

    def _compile_decision(self,value,context):
        # Additive near-goal planning uses GoalAcceptance.propose: existing
        # outcome conditions remain mandatory, independent of method branches.
        if value.get('campaign_action'):
            value = self._compile_campaign_action(value, context)
        seen=context.task_feedback.get('project_context',{}).get('handoff',{}).get('requirement_revision')
        if seen and seen!=identity(self.session.acceptance.view()['requirements']):
            raise ValueError('STALE_GOAL_SNAPSHOT: proposal saw a different committed requirement version')
        missing=context.task_feedback.get('project_context',{}).get('documents',{}).get('missing_required',[])
        affected={task for row in missing for task in row['task_refs']}
        if any(edit.get('node_id') in affected and edit.get('operation')!='remove_node' for edit in value.get('edits',[])):
            raise ValueError('REQUIRED_CONTEXT_MISSING: '+json.dumps(missing,ensure_ascii=False))
        value['decision_id']='host-decision-'+identity([context.project_id,context.run_id,context.decision_number])[:24]
        audit=dict(value.get('decision_audit',{}))
        claim=dict(audit.get('capability_claim',{}))
        bindings=self.requirement_gap_bindings()
        gap_id=claim.get('target_gap_id')
        refs=audit.get('requirement_refs',[])
        if not isinstance(refs,list) or any(not isinstance(r,str) for r in refs) or not set(refs)<=set(self.goal_config['requirements']):
            raise executor_config_error('requirement_refs',refs,
                {'allowed':sorted(self.goal_config['requirements'])},'unknown requirement_refs')
        if gap_id is not None and not isinstance(gap_id,str):raise ValueError('target_gap_id must be a registered string identifier')
        requested_gap=gap_id
        exploration=claim.get('exploration_budget')
        if exploration is not None and (type(exploration) not in (int,float) or not __import__('math').isfinite(exploration) or exploration<0):
            raise ValueError('exploration budget must be finite and nonnegative')
        if exploration is not None and exploration>self.goal_config['resource_and_effect_limits']['max_calls_per_leaf']:
            raise ValueError('EXPLORATION_RESOURCE_LIMIT: request exceeds existing per-leaf call authority')
        if exploration in (None,0) and not claim.get('exploration_reason') and not claim.get('exploration_measure'):
            for field in ('exploration_budget','exploration_reason','exploration_measure'):claim.pop(field,None)
        selected_requirement=None
        if gap_id in self.goal_config['requirements']:
            selected_requirement=gap_id
            if refs and gap_id not in refs:raise ValueError('conflicting requirement and gap references')
        elif not gap_id and len(refs)==1:selected_requirement=refs[0]
        if not gap_id and len(refs)>1:
            if any(ref not in bindings for ref in refs):raise ValueError('requirement has no current acceptance goal')
            goals={bindings[ref]['goal_id'] for ref in refs}
            gap_id='requirements-evidence-'+identity([context.project_id,sorted(refs),context.goal_acceptance.get('requirements',self.session.acceptance.requirements)])[:24]
            registered=dict(self.session.admission_policy.goal_gaps)
            registered[gap_id]=asdict(GoalGap(gap_id=gap_id,goal_id='root' if len(goals)!=1 else next(iter(goals)),metric_id='verified_acceptance_evidence',
                target=1,current=None,status='OPEN' if any(bindings[r]['status']=='OPEN' for r in refs) else 'CLOSED',capability_ids=()))
            self.session.admission_policy=replace(self.session.admission_policy,goal_gaps=registered)
            claim['target_gap_id']=gap_id
        if selected_requirement:
            if selected_requirement not in bindings:raise ValueError('requirement has no unambiguous acceptance goal; cannot compile gap')
            gap_id=bindings[selected_requirement]['gap_id'];claim['target_gap_id']=gap_id
            if not refs:refs=[selected_requirement];audit['requirement_refs']=refs
        observing=bool(value.get('edits')) and all(
            (e['operation']=='add_node' and e.get('payload',{}).get('config',{}).get('executor_ref')=='goal.acceptance@1')
            or (e['operation']=='retry_node' and e['node_id'] in context.tree.by_id and context.tree.by_id[e['node_id']].config.get('executor_ref')=='goal.acceptance@1')
            for e in value.get('edits',[]))
        if observing and not self.session.acceptance.view()['complete']:
            gap_id='final-independent-observation';claim['target_gap_id']=gap_id
            gaps=dict(self.session.admission_policy.goal_gaps)
            gaps[gap_id]=asdict(GoalGap(gap_id=gap_id,goal_id='root',metric_id='verified_acceptance_evidence',target=1,current=0,status='OPEN',capability_ids=()))
            self.session.admission_policy=replace(self.session.admission_policy,goal_gaps=gaps)
        if gap_id and gap_id not in self.session.admission_policy.goal_gaps:
            raise ValueError('unknown or cross-project target_gap_id; use requirement_refs from '+str(list(bindings))+' or exact registered gap IDs')
        bound_ref=next((r for r,b in bindings.items() if b['gap_id']==gap_id),None)
        if bound_ref and refs and bound_ref not in refs:raise ValueError('conflicting requirement and gap references')
        if value.get('edits') and gap_id and self.session.admission_policy.goal_gaps[gap_id].get('status','OPEN')!='OPEN':raise ValueError('target gap is not open')
        declarations={n.id:n.as_dict()['config'] for n in context.tree.nodes}
        declarations.update({e['node_id']:e.get('payload',{}).get('config',{}) for e in value.get('edits',[]) if e['operation']=='add_node'})
        edits=[]
        for raw in value.get('edits',[]):
            self._compiling_edit_index=len(edits)
            edit=dict(raw);payload=dict(edit.get('payload',{}));node=edit['node_id']
            edit['edit_id']='host-edit-'+identity([value['decision_id'],len(edits),node,edit['operation'],payload])[:24]
            edit['provenance']={'host_context':identity(context.as_dict()),'project_id':context.project_id,
                                'run_id':context.run_id,'model_proposal_id':value.get('decision_id','unspecified'),
                                'goal_binding':{'requested':requested_gap,'requirement_refs':refs,'compiled_gap_id':gap_id,'basis':bindings.get(bound_ref)}}
            if node==HostPlanningScope.root_id:raise ValueError('Host planning scope is protected')
            if edit['operation']=='add_node':
                cap=payload['capability_ref'];cfg=dict(payload.get('config',{}));executor=cfg.get('executor_ref')
                if cap=='' and executor is not None:
                    if executor not in self.executor_interfaces():
                        raise ValueError('CAPABILITY_REF_REQUIRED: executor is not in the current interface')
                    descriptor=next(item.descriptor for item in self.session.runner.registry.list()
                                    if item.descriptor.executor_ref==executor)
                    matches={ref for ref in descriptor.supported_refs if ref!='*'}
                    if '*' in descriptor.supported_refs:
                        matches.update(ref for ref,row in context.capability_catalog.items()
                                       if ref in context.known_capabilities
                                       and row.get('config',{}).get('executor_ref')==executor)
                    if len(matches)!=1:
                        raise ValueError(f'CAPABILITY_REF_REQUIRED for {executor}; current matches: {sorted(matches)}')
                    cap=payload['capability_ref']=next(iter(matches))
                invocation_spec=None
                if executor=='local.command@1':
                    invocation_spec=next((row for row in self.goal_config['completion'].get('executions',[])
                                          if row['id']==cfg.get('invocation_id')),None)
                    if invocation_spec is None:
                        raise ValueError('operator-declared invocation_id required')
                    if not cfg.get('requirement_refs'):
                        cfg['requirement_refs']=list(invocation_spec['requirement_refs'])
                if executor=='goal.acceptance@1' and not cfg.get('requirement_refs'):
                    cfg['requirement_refs']=list(self._acceptance_goal(cfg)['requirement_refs'])
                inferred_refs=resolve_requirement_refs(node,cfg,payload.get('parent_id',''),declarations,refs)
                if not set(inferred_refs)<=set(self.goal_config['requirements']):
                    raise executor_config_error('requirement_refs',inferred_refs,
                        {'allowed':sorted(self.goal_config['requirements'])},'unknown requirement_refs')
                if inferred_refs:cfg['requirement_refs']=inferred_refs
                if cap=='':
                    if (set(cfg)-{'goal','requirement_refs'} or not isinstance(cfg.get('goal'),str)
                            or not cfg['goal'].strip() or not set(inferred_refs)<=set(self.goal_config['requirements'])):
                        raise ValueError('structural node requires only goal and valid requirement_refs')
                    payload.update(config=cfg,parent_id=payload.get('parent_id',''),depends_on=list(payload.get('depends_on',[])))
                    edit['payload']=payload
                    edits.append(edit)
                    continue
                if executor=='llm.cheap@1' and 'input_paths' in cfg:
                    declared=[str((self.workspace/n).resolve()) for n in cfg.get('read_paths',[])]
                    if cfg['input_paths']!=declared:raise ValueError('input_paths must exactly repeat Host-resolved read_paths')
                    cfg.pop('input_paths')
                extensions=getattr(self,'application_executors',{})
                interfaces=self.executor_interfaces()
                if executor not in interfaces:
                    raise ValueError('executor is not in current registered interface; allowed='+str(sorted(interfaces)))
                validate_executor_config(cfg,interfaces[executor])
                if executor=='local.python-test@1':
                    args=cfg.get('pytest_args',['-q'])
                    if not isinstance(args,list) or any(not isinstance(arg,str) for arg in args):
                        raise ValueError('pytest_args must be a list of strings')
                    index=0
                    while index<len(args):
                        arg=args[index]
                        if arg in {'-q','-v','-x'}:
                            index+=1;continue
                        if arg=='-k':
                            if (index+1>=len(args) or not args[index+1].strip() or len(args[index+1])>200
                                    or any(ch in args[index+1] for ch in '\r\n')):
                                raise ValueError('bounded pytest -k expression required')
                            index+=2;continue
                        relative_files([arg])
                        if not arg.endswith('.py'):raise ValueError('only bounded pytest file targets or basic flags')
                        index+=1
                local_capability=re.fullmatch(r'project\.[a-zA-Z0-9_.-]+@([1-9][0-9]{0,7})',cap)
                if local_capability is None:raise ValueError('new capabilities must be project-local')
                try:registered_executor=self.session.runner.registry.resolve(executor,cap)
                except LookupError as exc:raise ValueError(str(exc)) from exc
                if local_capability[1]!='1':
                    package_identity=cfg.get('package_identity')
                    if executor!='local.component@1' or not package_identity:
                        raise ValueError('a higher project capability revision requires a matching imported portable package')
                    _,block,_=registered_executor.packages.resolve(package_identity,registered_executor.context)[package_identity]
                    if block.capability!=cap:
                        raise ValueError('imported package declares a different project capability revision')
                goal=cfg.get('goal','')
                if not isinstance(goal,str) or not goal.strip():raise ValueError('bounded semantic goal required')
                deps=list(payload.get('depends_on',[]))
                if executor in extensions:
                    # Goal links belong to Host, not the application compiler's
                    # executable configuration projection. Preserve exact node
                    # declarations; never replace them with proposal-wide refs.
                    declared_node_refs=tuple(inferred_refs)
                    cfg,leaf=self._compile_application(executor,cfg,node,deps,declarations)
                    if 'requirement_refs' in cfg and tuple(cfg['requirement_refs'])!=declared_node_refs:
                        raise ValueError('application compiler changed node requirement_refs')
                    if declared_node_refs:cfg['requirement_refs']=list(declared_node_refs)
                    # Application compilation owns the executable capability semantics.
                    # Keep its catalog and top-level Contract bound to that same goal.
                    goal=leaf['leaf_goal']
                    if not isinstance(goal,str) or not goal.strip() or cfg.get('goal')!=goal:
                        raise ValueError('compiled application goal must match leaf contract')
                elif executor=='local.command@1':
                    spec=deepcopy(invocation_spec)
                    entry=cfg.get('entrypoint','');relative_files([entry])
                    if not entry.endswith('.py'):raise ValueError('declared Python entrypoint required')
                    reads=list(dict.fromkeys([entry,spec['input_path'],*cfg.get('read_paths',[])]))
                    from cgkn.execution.file_actions import BoundedFileActions
                    subjects={name:digest_file(BoundedFileActions(self.workspace)._path(name)) for name in reads}
                    from cgkn.executors.local import public_invocation_contract
                    cfg['invocation']=public_invocation_contract({**spec,'entrypoint':entry})
                    cfg['input_paths']=[str(self.workspace/name) for name in reads]
                    leaf=build_leaf_contract(goal=goal,kind='TEST',scope=['subject/'+name for name in reads],acceptance=['observation'],
                        checker='observations',output_identity=node,effect_domains=['local_process'],executor=executor,
                        dependencies=deps,subject='workspace',expected_observation=goal,pass_fail_rule='Authenticated process observation; independent Root oracle decides business validity',
                        read_scope=reads,read_subjects=subjects)
                elif executor=='llm.cheap@1':
                    targets=relative_files(cfg.get('target_paths',[]))
                    response=cfg.get('response_output_tokens')
                    ceiling=self.goal_config.get('worker_allocation',{}).get('max_response_output_tokens',response_capacity(self.goal_config,self.session.runner.registry.resolve('llm.cheap@1',cap).config.max_output_tokens))
                    if response is not None and (type(response) is not int or not 0<response<=ceiling):raise ValueError('RESPONSE_ALLOCATION_EXCEEDS_AUTHORIZATION')
                    roots=relative_files(cfg.get('component_roots',[]))
                    for field,paths,wrong_kind in (('target_paths',targets,'directory'),('component_roots',roots,'file')):
                        for name in paths:
                            path=self.workspace/name
                            if Path(name).parts[:1]==('inputs',):
                                raise executor_config_error(field,name,{'read_only_root':'inputs'},'protected input cannot be a write scope')
                            if (path.is_dir() if field=='target_paths' else path.is_file()):
                                raise executor_config_error(field,name,{'path_kind':'file' if field=='target_paths' else 'directory'},'existing '+wrong_kind+' has the wrong output role')
                    protected={name:ref for ref,row in interfaces.items() for name in row.get('protected_outputs',[]) if ref!=executor}
                    for field,paths in (('target_paths',targets),('component_roots',roots)):
                        for name in paths:
                            for reserved,owner in protected.items():
                                candidate=Path(name);owned=Path(reserved)
                                if candidate==owned or owned.is_relative_to(candidate) or candidate.is_relative_to(owned):
                                    raise executor_config_error(field,name,{'protected_output':reserved,'owner_executor':owner},'artifact belongs to another executor')
                    reads=list(cfg.get('read_paths',[]))
                    ports=cfg.get('output_ports',{})
                    for port,spec in ports.items():
                        if spec['path'] not in targets:raise ValueError('output Port must name an exact declared target: '+port)
                    future=deepcopy(cfg.get('read_bindings',{}))
                    # A declared Port is semantic authority; copying its path is
                    # mechanical. Never invent a producer, Port meaning or edge.
                    for name in reads:
                        if name in future:continue
                        matches=[{'node':dep,'port':port} for dep in deps
                            for port,spec in declarations.get(dep,{}).get('output_ports',{}).items()
                            if spec.get('path')==name]
                        if len(matches)>1:
                            raise executor_config_error('read_bindings',name,{'candidates':matches},'AMBIGUOUS_PRODUCER_PORT')
                        if matches:future[name]=matches[0]
                    reads=list(dict.fromkeys([*reads,*future]))
                    cfg['read_paths']=reads;cfg['read_bindings']=future
                    cfg['input_port_contracts']={}
                    for name,binding in future.items():
                        producer=declarations.get(binding['node'],{})
                        supplied=producer.get('output_ports',{}).get(binding['port'])
                        if binding['node'] not in deps or not supplied or supplied['path']!=name:
                            raise ValueError('future input requires declared producer Port and dependency: '+name)
                        if name not in producer.get('target_paths',producer.get('leaf_contract',{}).get('target_scope',())):
                            raise ValueError('producer Port is outside its output contract')
                        cfg['input_port_contracts'][name]=identity(supplied)
                    # Static types/counts were checked against the public declaration above.
                    for name in reads:
                        if Path(name).is_absolute() or '..' in Path(name).parts or ':' in name:raise executor_config_error('read_paths',name,{'scope':'workspace-relative file'},'read scope escape')
                    for name in reads:
                        if name in targets or any(Path(name).is_relative_to(Path(root)) for root in roots):
                            raise executor_config_error('read_paths',name,{'disjoint_from':['target_paths','component_roots']},'read-only input overlaps write scope')
                    read_subjects={}
                    for name in reads:
                        p=(self.workspace/name).resolve()
                        if name in future:
                            if not p.is_relative_to(self.workspace) or (self.workspace/name).is_symlink():raise ValueError('future input escapes workspace')
                            continue  # Existing coincidental bytes are never bound.
                        if not p.is_relative_to(self.workspace) or not p.is_file() or p.is_symlink():raise executor_config_error('read_paths',name,{'existing_file':True,'symlink':False},'input missing or outside workspace')
                        read_subjects[name]=digest_file(p)
                    cfg['input_paths']=[str(self.workspace/name) for name in reads]
                    leaf=build_leaf_contract(goal=cfg.get('worker_instructions',goal),kind='IMPLEMENTATION',scope=targets,acceptance=['local-artifacts'],
                        checker='files',output_identity=node,effect_domains=['filesystem','external_network','local_process'],executor=executor,
                        dependencies=deps,expected_delta=cfg.get('expected_delta',goal),read_scope=reads,read_subjects=read_subjects,component_roots=roots,max_candidate_files=self.goal_config['resource_and_effect_limits'].get('max_candidate_files',128))
                else:
                    observation_scope=['workspace']
                    if executor=='local.file@1' and cfg.get('action') not in {'read_file','list_files'}:
                        raise ValueError('local file executor is read-only in this application')
                    if executor=='local.file@1':
                        if type(cfg.get('offset_chars',0)) is not int or cfg.get('offset_chars',0)<0 or type(cfg.get('limit_chars',6000)) is not int or not 1<=cfg.get('limit_chars',6000)<=12000:raise ValueError('bounded file page required')
                        cfg.setdefault('limit_chars',6000)
                        source=(self.workspace/str(cfg.get('path','.'))).resolve()
                        if source!=self.workspace and not source.is_relative_to(self.workspace):raise ValueError('read scope escape')
                        if cfg['action']=='read_file':
                            if not source.is_file():raise ValueError('read input missing')
                            cfg['input_paths']=[str(source)]
                            observation_scope=['subject/'+source.relative_to(self.workspace).as_posix()]
                    if executor=='local.python-test@1':
                        for check_spec in self.goal_config.get('component_compatibility_checks',[]):
                            if check_spec['test_path'] in cfg.get('pytest_args',[]):
                                if digest_file(self.workspace/check_spec['test_path'])!=check_spec['sha256']:raise ValueError('compatibility checker identity changed')
                                cfg['compatibility_test_source']={'path':check_spec['test_path'],'sha256':check_spec['sha256']}
                                reads=[check_spec['test_path'],*check_spec['subjects']]
                                observation_scope=['subject/'+name for name in reads]
                                cfg['input_paths']=[str(self.workspace/name) for name in reads]
                        declared=registered_test_scope(self.goal_config,cfg.get('pytest_args',[]))
                        if declared is not None:
                            observation_scope=declared
                            cfg['isolated_test_configuration']=True
                    if executor=='goal.acceptance@1':
                        observation_scope=list(self._acceptance_goal(cfg)['subject_refs'])
                    leaf=build_leaf_contract(goal=goal,kind='TEST' if executor!='local.file@1' else 'INSPECTION',scope=observation_scope,
                        acceptance=['observation'],checker='observations',output_identity=node,effect_domains=['filesystem' if executor=='local.file@1' else 'local_process'],
                        executor=executor,dependencies=deps,subject='workspace',expected_observation=goal,
                        pass_fail_rule='bound local observation; final independent product oracle decides Root')
                cfg['leaf_contract']=leaf
                # Bounded file Workers stage their own candidate and publish
                # through existing effects. DAGRunner derives exact read/write
                # claims; external subprocess/portable actions remain serialized.
                cfg['parallel_safe']=executor in {'llm.cheap@1','local.file@1'}
                action = value.get('campaign_action', {})
                if action.get('operation') == 'WORK_ITEM' and node == action['item']['work_item_id']:
                    cfg['work_item'] = deepcopy(action['item'])
                    adaptation = context.task_feedback.get('campaign', {}).get('context_adaptation', {})
                    routed = adaptation.get('consumer_evidence', {}).get(action['item']['capability_ref'], [])
                    project_evidence = context.task_feedback.get('project_evidence', {})
                    routed = list(routed)
                    for reference in project_evidence.get('consumer_evidence',{}).get(action['item']['capability_ref'],[]):
                        if reference not in routed:routed.append(reference)
                    if routed:
                        for reference in routed: self.session.store.verify_reference(reference)
                        cfg['evidence_refs'] = deepcopy(routed)
                    specifications = {key:spec for key,spec in project_evidence.get('specs',{}).items()
                        if action['item']['capability_ref'] in spec['consumer_refs']}
                    if specifications:
                        cfg['evidence_specifications'] = deepcopy(specifications)
                        cfg['evidence_spec_refs'] = [project_evidence['spec_refs'][key] for key in specifications]
                        for reference in cfg['evidence_spec_refs']:self.session.store.verify_reference(reference)
                    if action['item'].get('experiment_id'):
                        journal = self.session._campaign
                        experiment = journal.experiment(action['item']['experiment_id'])
                        for reference in experiment['input_refs']:
                            self.session.store.verify_reference(reference)
                        cfg['experiment_binding'] = experiment
                        cfg['experiment_strategy'] = self.session.store.read_reference(
                            journal.state['strategy_refs'][experiment['strategy_identity']])
                declarations[node]=cfg
                node_refs=resolve_requirement_refs(node,cfg,payload.get('parent_id',''),declarations,refs)
                if not set(node_refs)<=set(self.goal_config['requirements']):raise ValueError('unknown node requirement_refs')
                cfg['requirement_refs']=list(node_refs)
                cfg['requirement_intent']={'requirement_refs':list(node_refs), 'goal_id':gap_id,'workspace':str(self.workspace)}
                payload.update(config=cfg,parent_id=payload.get('parent_id',''),depends_on=deps)
                contract=CapabilityContract(cap,goal,critical=False,positive_controls=('bound-local-check',),
                    evidence_requirements={'allow_imported_unmanaged':True})
                contracts=dict(self.session.admission_policy.capability_contracts)
                if cap in contracts and CapabilityContract(**contracts[cap]).fingerprint!=contract.fingerprint:
                    raise ValueError('existing local capability contract changed')
                contracts[cap]=asdict(contract)
                self.session.admission_policy=replace(self.session.admission_policy,capability_contracts=contracts)
                self.session.known_capabilities=frozenset({*self.session.known_capabilities,cap})
                self.session.capability_catalog[cap]={'executor_ref':executor,'config':cfg,'description':goal,'project_local':True}
            elif edit['operation']=='retry_node' and node in context.tree.by_id:
                current=context.tree.by_id[node].as_dict()['config']
                if getattr(self,'application_executors',{}).get(current.get('executor_ref'),{}).get('fixed_implementation'):
                    reason=self.session.runner.retry_block_reason(context.project_id,context.run_id,context.tree.by_id[node])
                    if reason:
                        raise ValueError('DETERMINISTIC_RETRY_BLOCKED: '+reason)
                leaf=current.get('leaf_contract',{})
                observation_update={}
                if current.get('executor_ref')=='goal.acceptance@1' and leaf.get('checker_ref')=='observations':
                    scope=list(self._acceptance_goal(current)['subject_refs'])
                    if scope!=leaf['target_scope']:
                        # A committed goal can now name more precise subjects
                        # than the historical leaf. Change only this explicitly
                        # retried observation, using the same authority as add.
                        observation_update['leaf_contract']={**leaf,'target_scope':scope}
                if (current.get('executor_ref')=='local.python-test@1'
                        and leaf.get('checker_ref')=='observations'
                        and not current.get('compatibility_test_source')):
                    declared=registered_test_scope(self.goal_config,current.get('pytest_args',[]))
                    if declared is not None or current.get('isolated_test_configuration'):
                        scope=declared or ['workspace']
                        if scope!=leaf['target_scope'] or bool(declared)!=bool(current.get('isolated_test_configuration')):
                            observation_update={'leaf_contract':{**leaf,'target_scope':scope},
                                                'isolated_test_configuration':bool(declared)}
                if observation_update:
                    edits.append({**edit,'edit_id':edit['edit_id']+'-observation-scope',
                        'operation':'update_config','payload':{'config':observation_update}})
                limit=self._application_candidate_limit(current.get('executor_ref'))
                if limit is not None and 'max_candidate_files' not in leaf and limit!=128:
                    # Recompile only the missing project limit. Existing explicit
                    # limits, effects, scopes and output identities stay bound.
                    edits.append({**edit,'edit_id':edit['edit_id']+'-limit',
                        'operation':'update_config','payload':{'config':{
                            'leaf_contract':{**leaf,'max_candidate_files':limit}}}})
            elif edit['operation'] in UNSUPPORTED_EDIT_OPERATIONS:
                raise ValueError('use a newly admitted bounded local capability; do not mutate executor permissions')
            elif edit['operation']=='update_config':
                switching=False
                changed=dict(payload.get('config',{}))
                for key in set(changed).intersection(REPAIR_CONFIG_FIELDS)-{'read_paths','recovered_submission'}:
                    if not isinstance(changed[key],str) or not changed[key].strip():raise ValueError('repair '+key+' must be a nonempty string')
                current=context.tree.by_id[node].as_dict()['config']
                if 'recovered_submission' in changed:
                    recovery=changed['recovered_submission']
                    if current.get('executor_ref')!='llm.cheap@1' or not isinstance(recovery,dict) or type(recovery.get('submit')) is not bool or not recovery.get('candidate_hashes'):
                        raise ValueError('recovered_submission requires bounded Worker, explicit submit boolean and candidate hashes')
                allowed=set(self.repair_fields(context.tree.by_id[node]))
                if set(changed)-allowed:
                    raise ValueError('permission/interface change requires new bounded capability; update_config fields='+str(sorted(allowed)))
                parameters=set(changed)-set(REPAIR_CONFIG_FIELDS)
                if parameters:
                    executor=current['executor_ref']
                    public={'executor_ref','goal',*self.executor_interfaces()[executor]['config_fields']}
                    candidate={key:deepcopy(value) for key,value in current.items() if key in public}
                    candidate.update({key:changed[key] for key in parameters})
                    dependencies=list(context.tree.by_id[node].depends_on)
                    for action in value.get('edits',[]):
                        if action.get('node_id')!=node:continue
                        dep=action.get('payload',{}).get('dependency')
                        if action['operation']=='remove_dependency' and dep in dependencies:dependencies.remove(dep)
                        elif action['operation']=='add_dependency' and dep not in dependencies:dependencies.append(dep)
                    compiled,leaf=self._compile_application(executor,candidate,node,dependencies,declarations)
                    switching=executor=='local.component@1' and current.get('bindings')!=compiled.get('bindings')
                    if switching:
                        if parameters-{'bindings','compatibility_node'}:raise ValueError('consumer switch cannot change other interface fields')
                        before={k:v for k,v in current['leaf_contract'].items() if k!='dependencies'}
                        after={k:v for k,v in leaf.items() if k!='dependencies'}
                        if before!=after:raise ValueError('consumer switch changes protected contract')
                        authority=self.session.runner._authority(context.project_id,context.run_id)
                        proof=authority.validate_component_switch(current,compiled,context.tree,
                            self.session.admission_policy.compatibility_checks,self.workspace)
                        if compiled['compatibility_node'] not in dependencies:raise ValueError('compatibility observation must be an explicit consumer dependency')
                        changed.update(compiled);changed['leaf_contract']=leaf;changed['compatibility_evidence']=proof
                    else:
                        if leaf!=current['leaf_contract']:
                            raise ValueError('parameter change alters bound inputs, effects, ports or checker; propose a new bounded capability')
                        if any(compiled.get(key)!=current.get(key) for key in set(compiled)|set(candidate) if key not in parameters):
                            raise ValueError('parameter compiler changed unrelated config; propose a new bounded capability')
                        changed.update({key:compiled[key] for key in parameters})
                # A newly supplied local observation is a bound read input, not
                # a new write permission or executor. Recompile its hashes and
                # let ordinary Admission invalidate dependent evidence.
                if 'read_paths' in changed and current.get('executor_ref') in {'llm.cheap@1','local.command@1'}:
                    reads=changed.pop('read_paths')
                    # Static types/counts were checked against the public declaration above.
                    # Only explicit dependency edits can introduce a replacement
                    # producer. Its current receipt must certify the actual file.
                    dependencies=set(context.tree.by_id[node].depends_on)
                    for action in value.get('edits',[]):
                        if action.get('node_id')!=node:continue
                        dependency=action.get('payload',{}).get('dependency')
                        if action['operation']=='remove_dependency':dependencies.discard(dependency)
                        elif action['operation']=='add_dependency':dependencies.add(dependency)
                    certified={}
                    authority=self.session.runner._authority(context.project_id,context.run_id)
                    for dependency in dependencies:
                        if dependency not in context.tree.by_id:continue
                        result=self.session.store.load_result(context.project_id,context.run_id,dependency)
                        if not result.succeeded:continue
                        receipt=authority.validate_execution_result(result)
                        self.session.runner._validate_dependencies(context.project_id,context.run_id,[dependency])
                        certified.update(receipt.output_hashes)
                        for artifact in receipt.evidence_refs:
                            if (isinstance(artifact,dict) and isinstance(artifact.get('path'),str)
                                    and artifact.get('sha256') in receipt.output_hashes.values()):
                                certified[str((self.workspace/artifact['path']).resolve())]=artifact['sha256']
                    subjects={}
                    for name in reads:
                        from cgkn.execution.file_actions import BoundedFileActions
                        if not isinstance(name,str):raise ValueError('read path must be a relative string')
                        try:p=BoundedFileActions(self.workspace)._path(name)
                        except PermissionError as exc:raise ValueError('repair evidence must be bound within workspace inputs') from exc
                        existing=name in current['leaf_contract'].get('read_subjects',{})
                        produced=certified.get(str(p))==digest_file(p) if p.is_file() else False
                        if not p.is_file() or (not existing and not p.is_relative_to(self.workspace/'inputs') and not produced):
                            raise ValueError('new repair evidence must be an existing authorized inputs file; retain still-valid bound inputs')
                        subjects[name]=digest_file(p)
                        if existing and subjects[name]!=current['leaf_contract']['read_subjects'][name]:
                            authorized_document=any(doc.get('path')==name and doc.get('sha256')==subjects[name]
                                and any(self.session.acceptance.requirements.get(ref,{}).get('source')=={'path':name,'sha256':subjects[name]}
                                        for ref in doc.get('requirement_refs',()))
                                for doc in self.goal_config.get('context_documents',()))
                            if not produced and (not authorized_document or not self.session.acceptance.data.get('requirement_revisions')):
                                raise ValueError('bound input identity changed; declare a new capability/interface or restore the authorized input')
                    if not changed.get('verified_artifact_change_reason'):raise ValueError('read binding change needs observed failure reason')
                    leaf={**current['leaf_contract'],'read_scope':reads,'read_subjects':subjects}
                    if current.get('executor_ref')=='local.command@1':
                        leaf['target_scope']=['subject/'+name for name in reads]
                    compiled_inputs={'read_paths':reads,'input_paths':[str((self.workspace/n).resolve()) for n in reads],'leaf_contract':leaf}
                    if 'input_paths' in changed:
                        if changed['input_paths']!=compiled_inputs['input_paths']:raise ValueError('input_paths mismatch declared repair observations')
                        changed.pop('input_paths')
                else:compiled_inputs={'leaf_contract':changed['leaf_contract']} if switching else {}
                payload['config']=changed
                if set(changed)-set(REPAIR_CONFIG_FIELDS)-parameters and not switching:
                    raise ValueError('permission/interface change requires new bounded capability')
                if 'verified_artifact_change_reason' in changed:
                    if not isinstance(changed['verified_artifact_change_reason'],str) or not changed['verified_artifact_change_reason'].strip():
                        raise ValueError('explicit change reason required')
                    revisions=self.session.acceptance.data.get('requirement_revisions',[])
                    authorized_extension=bool(revisions and (set(current.get('requirement_bindings',{}))|set(refs)).intersection(
                        {**revisions[-1].get('additions',{}),**revisions[-1].get('replacements',{})})
                        and revisions[-1].get('authority_reference'))
                    if not authorized_extension and not context.failure_details and not any(g.get('verdict')=='FAILED' for g in context.goal_acceptance.get('goals',[])):
                        raise ValueError('accepted artifact change requires observed failure evidence or an explicit unmet requirement revision')
                if 'goal' in changed or 'worker_instructions' in changed:
                    # DAGRunner dispatches leaf_goal, not the public goal alias.
                    # Compile the explicit Agent instruction without changing authority.
                    compiled_inputs['leaf_contract'] = {**compiled_inputs.get('leaf_contract', current['leaf_contract']),
                                                       'leaf_goal':changed.get('worker_instructions',changed.get('goal'))}
                changed.update(compiled_inputs)
                # A repair retains its own semantic links; whole-proposal refs
                # describe coordination and must not overwrite node ownership.
                if 'requirement_intent' not in current and refs:
                    changed['requirement_intent']={'requirement_refs':list(refs),'goal_id':gap_id,'workspace':str(self.workspace)}
            edit['payload']=payload;edits.append(edit)
        # Normalize every route against one final candidate graph, after all
        # read repairs and dependency edits. Model-supplied hashes are not used.
        if edits:
            from cgkn.orchestration.tree_edits import apply_tree_edits, TreeEdit
            final=apply_tree_edits(context.tree,tuple(TreeEdit(**e) for e in edits),known_capabilities=self.session.known_capabilities)
            resolved = {}
            if any('requirement_intent' in node.config or 'requirement_bindings' in node.config
                   for node in final.nodes):
                authority = self.session.runner._authority(context.project_id, context.run_id)
                resolved = authority._resolved_requirements(final.as_dict())
            touched={e['node_id'] for e in edits}
            retries={e['node_id'] for e in edits if e['operation']=='retry_node'}
            if retries and resolved:
                from cgkn.orchestration.execution_dag import compile_tree
                from cgkn.orchestration.invalidation import downstream_closure
                touched.update(downstream_closure(compile_tree(final),retries))
            for key,row in resolved.items():
                previous=context.tree.by_id.get(key)
                if key not in touched and previous and set(previous.config.get('requirement_bindings',{}))==set(row['bindings']):continue
                derived={'requirement_bindings':row['bindings'],'requirement_binding_audit':{
                    'reasons':row['reasons'],'unresolved_scope':row['unresolved_scope']}}
                # Resolving an unchanged retry must not synthesize a config edit:
                # that would discard its existing pure-retry authorization.
                candidate_config=final.by_id[key].as_dict()['config']
                if all(candidate_config.get(field)==value for field,value in derived.items()):continue
                target=next((e for e in reversed(edits) if e['node_id']==key and e['operation'] in {'add_node','update_config'}),None)
                if target:target['payload']['config'].update(derived)
                else:edits.append({'edit_id':'derived-'+identity([value['decision_id'],key])[:24],
                    'operation':'update_config','node_id':key,'payload':{'config':derived},
                    'provenance':{'host_context':identity(context.as_dict()),'derived_requirement_bindings':True}})
        result={**value,'edits':edits}
        if edits:
            caps=sorted({e['payload'].get('capability_ref') or context.tree.by_id[e['node_id']].capability_ref for e in edits
                if e['payload'].get('capability_ref') or e['node_id'] in context.tree.by_id})
            caps=[cap for cap in caps if cap]
            if not caps:raise ValueError('executable edits have no capability identity')
            if claim.get('target_capability_id') and claim['target_capability_id'] not in caps:
                raise ValueError('capability claim does not match edited capabilities')
            if gap_id:
                registered=dict(self.session.admission_policy.goal_gaps);g=dict(registered[gap_id])
                if refs:g['capability_ids']=sorted(set(g['capability_ids'])|set(caps))
                registered[gap_id]=g;self.session.admission_policy=replace(self.session.admission_policy,goal_gaps=registered)
                if not set(caps)<=set(g['capability_ids']):raise ValueError('target gap is unrelated to edited capabilities')
            # This scalar is the legacy envelope anchor, not a chosen primary business gap.
            claim.setdefault('target_capability_id',caps[0])
            if all(edit['operation'] == 'retry_node' for edit in edits):
                # Admission proves that pure retries inherit registered work.
                claim.setdefault('strategy_capabilities', [])
            else:
                claim['strategy_capabilities']=caps
            if not gap_id and any(e['operation']=='add_node' for e in edits):
                if (not isinstance(claim.get('exploration_reason'),str) or not claim['exploration_reason'].strip()
                    or type(claim.get('exploration_budget')) not in {int,float} or claim['exploration_budget']<=0
                    or not isinstance(claim.get('exploration_measure'),str) or not claim['exploration_measure'].strip()):
                    exc=ValueError('missing business binding: '+BUSINESS_BINDING_INSTRUCTION)
                    exc.absolute_field_path=True;exc.field_path=['decision_audit']
                    exc.actual=audit;exc.rule=deepcopy(BUSINESS_BINDING_AUDIT_SCHEMA)
                    raise exc
            result['decision_audit']={**audit,'capability_claim':claim}
        return result

def invoke_root_checker(checker, completion, workspace, requirements, executions, *, expect_executions, max_seconds):
    """Transport only the values already resolved and checked by RootCheck."""
    from cgkn.execution.node_effects import perform_scoped_effect

    command = [sys.executable, '-X', 'utf8', str(checker), *completion.get('checker_args', [])]
    options = {}
    if checker_input_protocol(completion) == 'stdin-json-v1':
        options['input'] = json.dumps({'schema': 'GoalCheckerInput@1', 'requirements': requirements,
                                       'executions': executions}, ensure_ascii=False, sort_keys=True)
    else:
        if completion.get('requirements_argument'):
            command += [completion['requirements_argument'], json.dumps(requirements, ensure_ascii=False, sort_keys=True)]
        if expect_executions:
            command += ['--executions-json', json.dumps(executions, ensure_ascii=False)]
    command += ['--workspace', str(workspace)]
    return perform_scoped_effect('EXTERNAL_SUBPROCESS', lambda: subprocess.run(
        command, **options, capture_output=True, text=True, encoding='utf-8',
        timeout=min(completion.get('timeout_seconds', 60), max_seconds), env=child_environment(),
        creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0)))


def build_session(config,run_root,client):
    objective_weights(config)
    local_only=client is None or config.get('completion',{}).get('local_observation_only',False)
    if local_only:
        class NoProviderCalls:
            def complete(self,**kwargs):raise RuntimeError('LOCAL_SESSION: Provider dispatch forbidden')
        client=NoProviderCalls()
    strategy=working_strategy(config)
    evolution_request(config,1)  # reject invalid optional configuration before constructing authority
    workspace=Path(config['inputs_and_workspace']['workspace']).resolve()
    growth=growth_constraints(config,workspace)
    store=FileRunStore(Path(run_root)/'store');project=config['project_id'];run=config['run_id']
    campaign_bound = (store.run_dir(project, run)/'campaign'/'binding.json').exists()
    run = store.active_campaign_run(project, run)
    requirements=formal_requirements(config);condition=json.dumps(requirements,ensure_ascii=False,sort_keys=True)
    from cgkn.state.goal_config import goal_checker, root_checker_identity, scoped_checker_specs
    checker_version=root_checker_identity(config)
    scoped = scoped_checker_specs(config)
    for spec in config.get('component_compatibility_checks',[]):
        if set(spec)!={'test_path','sha256','subjects'} or not isinstance(spec['subjects'],list) or not 1<=len(spec['subjects'])<=7:
            raise ValueError('bounded operator compatibility check requires test_path, sha256 and subjects')
        relative_files([spec['test_path'],*spec['subjects']])
        if len(set([spec['test_path'],*spec['subjects']]))!=1+len(spec['subjects']):raise ValueError('distinct compatibility subjects required')
        if digest_file(workspace/spec['test_path'])!=spec['sha256']:raise ValueError('operator compatibility source changed')
    validate_python_test_subjects(config)
    declared_executions=config['completion'].get('executions',[])
    if not isinstance(declared_executions,list):raise ValueError('executions must be an explicit list')
    execution_ids=set()
    for spec in declared_executions:
        if not isinstance(spec,dict) or set(spec)-{'input_content','interface_id','contract_version'}!={'id','requirement_refs','input_path','output_name','argv','expected_exit_codes'}:
            raise ValueError('invalid declared invocation contract')
        if any(not isinstance(spec[k],str) or not spec[k] for k in ('interface_id','contract_version') if k in spec):raise ValueError('stable interface and contract version required')
        if 'input_content' in spec and (not isinstance(spec['input_content'],str) or len(spec['input_content'].encode('utf-8'))>65536):
            raise ValueError('operator invocation input must be bounded UTF-8 text')
        if not isinstance(spec['id'],str) or not spec['id'] or spec['id'] in execution_ids:raise ValueError('distinct invocation ids required')
        execution_ids.add(spec['id']);relative_files([spec['output_name']])
        from cgkn.execution.file_actions import BoundedFileActions
        BoundedFileActions(workspace)._path(spec['input_path'])
        if not spec['requirement_refs'] or set(spec['requirement_refs'])-set(requirements):raise ValueError('invocation requires current formal requirements')
        if (not isinstance(spec['argv'],list) or not all(isinstance(a,str) for a in spec['argv'])
                or '{input}' not in spec['argv'] or '{output}' not in spec['argv']):raise ValueError('invocation argv requires explicit input and output placeholders')
        if not spec['expected_exit_codes'] or any(type(c) is not int or not 0<=c<=255 for c in spec['expected_exit_codes']):raise ValueError('invocation exit contract required')
    check_seconds=config['completion'].get('timeout_seconds',60)
    if type(check_seconds) not in (int,float) or not 0<check_seconds<=86400:raise ValueError('checker timeout must be bounded positive seconds')
    checker=Path(config['completion']['checker_path']).resolve()
    valid_exit_codes=config['completion'].get('valid_exit_codes',[0])
    if (not isinstance(valid_exit_codes,list) or not valid_exit_codes
            or any(type(code) is not int or not 0<=code<=255 for code in valid_exit_codes)):
        raise ValueError('checker valid_exit_codes must explicitly declare bounded integer protocol codes')
    if not scoped and digest_file(checker)!=config['completion']['checker_sha256']:raise ValueError('CHECKER_IDENTITY_MISMATCH')
    acceptance=GoalAcceptance(store,project,run,formal_requirements(config), {'root':'goal.acceptance@1'})
    acceptance.execution_contracts=lambda:config['completion'].get('executions',[])
    if scoped:
        acceptance.checker_version_for=lambda goal:goal_checker(config,goal)[1]
        def checker_applicable(goal):
            completion, version = goal_checker(config,goal)
            return version == goal.get('checker_version') and not checker_source_mismatches(config,completion=completion)
        acceptance.checker_applicable=checker_applicable
    if not campaign_bound:
        plans=acceptance.data['plans']
        goals=plans[-1]['goals'] if plans else ()
        names={name for goal in goals for name in goal['subject_refs']}
        covered={ref for goal in goals for ref in goal['requirement_refs']}
        if remaining:=set(requirements)-covered:
            names.update(requirement_subject_refs(requirements,remaining))
        names.update(acceptance.execution_subject_refs())
        refreshed=subject_identities(workspace,sorted(names))
        if refreshed!=acceptance.data['subjects']:
            acceptance.bind_subjects(refreshed)
    if not acceptance.data['plans']:
        acceptance.commit(acceptance.propose({'phases':[{'id':'delivery','depends_on':[]}],'goals':[{'id':'root',
            'phase_id':'delivery','requirement_refs':list(requirements),'acceptance':condition,'subject_refs':requirement_subject_refs(requirements),
            'checker':'root','checker_version':checker_version,'task_refs':[]}]},CapabilityTree(config['root_goal'],())))
    covered={r for g in acceptance.data['plans'][-1]['goals'] for r in g['requirement_refs']}
    uncovered=set(requirements)-covered
    if uncovered:
        if not acceptance.data.get('requirement_revisions'):raise ValueError('unversioned requirement extension')
        plan=deepcopy(acceptance.data['plans'][-1]);plan.pop('revision',None)
        extra={k:requirements[k] for k in sorted(uncovered)}
        plan['goals'].append({'id':'extension-'+identity(extra)[:16],'phase_id':'delivery',
            'requirement_refs':sorted(uncovered),'acceptance':json.dumps(extra,ensure_ascii=False,sort_keys=True),
            'subject_refs':requirement_subject_refs(requirements,extra),'checker':'root','checker_version':checker_version,'task_refs':[]})
        acceptance.commit(acceptance.propose(plan,CapabilityTree(config['root_goal'],())))
    class RootCheck:
        descriptor=ExecutorDescriptor('goal.acceptance@1','deterministic_checker',('*',))
        def execute(self,request):
            acceptance._reload()
            current_config=deepcopy(config)
            requirements=formal_requirements(current_config)
            if acceptance.requirements!=formal_requirements(current_config):
                raise ValueError('CHECKER_REQUIREMENT_BINDING_STALE: rebuild from the authorized current configuration')
            goal_id=request.task_context.node_config.get('acceptance_goal_id','root')
            goal=next((g for g in acceptance.data['plans'][-1]['goals'] if g['id']==goal_id),None)
            if goal is None:raise ValueError('unknown acceptance_goal_id')
            completion,checker_version=goal_checker(current_config,goal)
            checker=Path(completion['checker_path']).resolve()
            valid_exit_codes=completion.get('valid_exit_codes',[0])
            if checker_source_mismatches(current_config,completion=completion):raise ValueError('CHECKER_SOURCE_IDENTITY_MISMATCH')
            if goal.get('checker_version')!=checker_version:raise ValueError('CHECKER_SEMANTICS_STALE: authorize current checker definition before execution')
            from cgkn.state.acceptance import requirement_closure
            checked_requirements={k:requirements[k] for k in requirement_closure(requirements,goal['requirement_refs'])}
            from cgkn.execution.contracts import required_invocations,invocation_candidate
            executions={};missing=[];execution_errors=[];candidates={}
            required_executions=required_invocations(current_config['completion'].get('executions',[]),checked_requirements)
            # The executor can be reused by a governed successor execution.
            # Resolve inherited observations from the active request's lineage.
            authority=ExecutionAuthority(store,request.project_id,request.run_id)
            for dependency in request.task_context.dependency_results:
                result=store.load_result(request.project_id,request.run_id,dependency)
                record=result.as_dict()['outputs'].get('product_execution')
                if record is None:continue
                try:
                    authority.validate_execution_result(result)
                    if result.executor_ref!='local.command@1':raise ValueError('wrong execution authority')
                    spec=next((r for r in required_executions if r['id']==record.get('invocation_id')),None)
                    if spec is None:continue
                    from cgkn.executors.local import public_invocation_contract
                    if {k:v for k,v in record['specification'].items() if k!='entrypoint'}!=public_invocation_contract(spec):raise ValueError('invocation specification changed')
                    if 'input_content' in spec and record.get('invocation_input_sha256')!=public_invocation_contract(spec)['input_content_sha256']:
                        raise ValueError('invocation test input changed')
                    candidate=invocation_candidate(record['specification'],record['subjects'],current_config['completion'].get('executions',[]))
                    if record.get('candidate')!=candidate:raise ValueError('CANDIDATE_IDENTITY_UNBOUND')
                    group=candidate['binding']['interface_id']
                    if group in candidates and candidates[group]!=candidate['identity']:raise ValueError('CANDIDATE_IDENTITY_CONFLICT')
                    candidates[group]=candidate['identity']
                    if spec['id'] in executions:raise ValueError('DUPLICATE_CASE_OBSERVATION')
                    if any(record['requirement_bindings'].get(k)!=identity(requirements[k]) for k in spec['requirement_refs']):raise ValueError('execution requirement changed')
                    if any(digest_file(workspace/name)!=digest for name,digest in record['subjects'].items()):raise ValueError('execution inputs changed')
                    executions[spec['id']]={**dict(record),'receipt_id':result.metadata['node_commit_receipt_id']}
                except (ValueError,OSError,KeyError) as exc:execution_errors.append(str(exc));continue
            missing=[r['id'] for r in required_executions if r['id'] not in executions]
            from cgkn.application.project_strategy import validate_observation_production
            production_binding=validate_observation_production(store,request.project_id,request.run_id,current_config['completion'],workspace)
            before=workspace_identity(workspace)
            completed = invoke_root_checker(checker, completion, workspace, checked_requirements,
                                            executions, expect_executions=bool(required_executions),
                                            max_seconds=current_config['resource_and_effect_limits'].get('max_seconds', 1200))
            try:observed=json.loads(completed.stdout)
            except ValueError:observed={'error':'invalid checker response','stdout':completed.stdout[-4000:]}
            validate_observation_production(store,request.project_id,request.run_id,current_config['completion'],workspace)
            if checker_source_mismatches(current_config,completion=completion):raise ValueError('CHECKER_SOURCE_IDENTITY_MISMATCH')
            after=workspace_identity(workspace)
            subjects=subject_identities(workspace,goal['subject_refs'])
            execution_dependencies={'subject/'+name:digest for record in executions.values() for name,digest in record['subjects'].items()}
            if subject_identities(workspace,execution_dependencies)!=execution_dependencies:
                execution_errors.append('EXECUTION_DEPENDENCY_CHANGED')
            unchanged = before==after and not missing and not execution_errors
            verdict=checker_verdict(observed,completed.returncode,checked_requirements,requirements,
                unchanged=unchanged,valid_exit_codes=valid_exit_codes)
            classified = [ref for ref, req in checked_requirements.items() if 'objective' in req]
            requirement_verdicts = {}
            if classified:
                facts = checker_facts(observed, completed.returncode, requirements,
                                      unchanged=unchanged, valid_exit_codes=valid_exit_codes)
                for ref in classified:
                    requirement_verdicts[ref] = {True:'VERIFIED', False:'FAILED'}.get(
                        facts.get(ref), 'INSUFFICIENT_EVIDENCE')
            observed={**observed,'candidate_production_binding':production_binding,'missing_execution_observations':missing,'execution_binding_errors':execution_errors,
                'execution_candidates':candidates,'execution_receipts':{k:r['receipt_id'] for k,r in executions.items()}}
            acceptance.bind_subjects({**acceptance.data['subjects'],**subjects,**execution_dependencies})
            return BlockExecutionResult(project_id=request.project_id,run_id=request.run_id,node_id=request.node_id,
                attempt_id=request.attempt_id,executor_ref=request.executor_ref,status=BlockStatus.SUCCEEDED,
                outputs={'goal_check':{'goal_id':goal_id,'condition_hash':identity(goal['acceptance']),'checker_version':checker_version,'subjects':subjects,'execution':'VALID',
                    'verdict':verdict,**({'requirement_verdicts':requirement_verdicts} if classified else {}),
                    'execution_dependencies':execution_dependencies,'execution_contract_identity':identity(required_executions),
                    'observed':{'oracle':observed,'exit_code':completed.returncode,
                    'stderr':completed.stderr[-4000:],'checker_sha256':digest_file(checker)},'evidence_refs':[str(checker)]}})
    def local_artifacts(root,c):
        outcomes={}
        from cgkn.execution.file_actions import candidate_files
        for name in candidate_files(root,c):
            p=root/name
            try:
                if not p.is_file() or (name in c['target_scope'] and not p.stat().st_size):raise ValueError('absent or empty required deliverable')
                if p.suffix=='.py':compile(p.read_text(encoding='utf-8'),name,'exec')
                if name in c.get('portable_output_contracts',{}):
                    from jsonschema import Draft202012Validator
                    schema=json.loads(c['portable_output_contracts'][name]['contract']['schema_json'])
                    if list(Draft202012Validator(schema).iter_errors(json.loads(p.read_text(encoding='utf-8')))):
                        raise ValueError('component output violates declared Port contract')
                outcomes[name]=True
            except (ValueError,SyntaxError,UnicodeError):outcomes[name]=False
        return {'passed':all(outcomes.values()),'observed':{'required_outputs_and_compilable_sources':outcomes,'utility':'NOT_EVALUATED'},
                'artifacts':[n for n,v in outcomes.items() if v]}
    def observation(request,c):
        raw=request.input_values['execution_receipt']
        return {'passed':raw['status']=='SUCCEEDED','observed':raw['outputs'] or {'empty_observation':True},
                'evidence_refs':[dict(request.input_values['execution_receipt_ref'])]}
    roles=config['resource_and_effect_limits'].get('models')
    if roles is None and local_only:
        roles={role:{'model':'local-no-provider'} for role in ('planner','worker')}
    from cgkn.providers import GatewayCompletionClient
    if isinstance(client,GatewayCompletionClient):
        if config['resource_and_effect_limits'].get('model_routing') is None:
            raise ValueError('HIGH_CAPABILITY_GOAL_AGENT_NOT_CONFIGURED: live goal organization requires a sourced, authorized model_routing policy; fixed role name is not capability evidence')
        for role in ('planner','worker'):
            if 'max_output_tokens' not in roles[role]:
                raise ValueError('EXPLICIT_RESPONSE_LIMIT_REQUIRED: models.'+role+'.max_output_tokens; cumulative output is not a response allocation')
    from .project_strategy import qualify_model_history
    recorded=RecordedCompletionClient(client,store,project,run,
        experience_qualifier=qualify_model_history,
        routing_policy=config['resource_and_effect_limits'].get('model_routing'))
    planner=ModelRoleConfig('agent',**roles['planner']);worker=ModelRoleConfig('worker',**roles['worker'])
    registry=ExecutorRegistry();registry.register(FileExecutor(workspace))
    from cgkn.executors.local import CommandExecutor
    registry.register(CommandExecutor(workspace,invocation_specs=lambda:config['completion'].get('executions',[])))
    tests=PythonTestExecutor(workspace);tests.environment_base=child_environment();registry.register(tests)
    worker_limits=config['resource_and_effect_limits']
    delegated=LLMExecutor(workspace,recorded,worker,max_rounds=worker_limits['max_calls_per_leaf'])
    delegation_seconds=worker_limits.get('worker_delegation_timeout_seconds',worker.timeout_seconds*worker_limits['max_calls_per_leaf']+60)
    local_seconds=worker_limits.get('local_test_timeout_seconds',60)
    project_seconds=worker_limits.get('max_seconds',1200)
    for label,value in [('delegation',delegation_seconds),('local test',local_seconds),('project',project_seconds)]:
        if type(value) not in (int,float) or not 0<value<=86400:raise ValueError(label+' timeout must be bounded positive seconds')
    tests.descriptor=replace(tests.descriptor,default_timeout_seconds=min(local_seconds,project_seconds))
    delegated.descriptor=replace(delegated.descriptor,default_timeout_seconds=min(delegation_seconds,project_seconds))
    delegated.local_test_timeout_seconds=min(local_seconds,delegation_seconds,project_seconds)
    delegated.requestable_allocation=deepcopy(config.get('worker_allocation',{}))
    delegated.max_context_expansions=strategy['worker_context_expansions']
    registry.register(delegated);registry.register(RootCheck())
    registry.register(FileDeliverableChecker(workspace,{'local-artifacts':local_artifacts}))
    def current_subjects(names):
        if digest_file(checker)!=config['completion']['checker_sha256']:
            raise ValueError('CHECKER_IDENTITY_MISMATCH')
        return subject_identities(workspace,names,checker_sources=config['completion'].get('checker_sources',{}))
    registry.register(SubjectDeliverableChecker(lambda c:current_subjects(c['target_scope']), {'observation':observation}))
    planning_contract=CapabilityContract('host.planning@1','Produce a bounded public proposal for the authorized root goal',
        critical=False,positive_controls=('public-proposal-captured',),evidence_requirements={'allow_imported_unmanaged':True})
    limits=config['resource_and_effect_limits']
    node_limit=limits.get('max_new_nodes_per_decision')
    if node_limit is not None and (type(node_limit) is not int or node_limit<1):raise ValueError('max_new_nodes_per_decision must be a positive integer')
    policy=AdmissionPolicy(project_id=project,compatibility_checks=tuple(deepcopy(config.get('component_compatibility_checks',[]))),capability_contracts={'host.planning@1':asdict(planning_contract)},
        allowed_effect_domains=frozenset({'filesystem','measurement','local_process','external_network'}),
        allow_remote_effects=not local_only,execution_budget={'calls':limits['max_calls_per_leaf']},
        incremental_mode=node_limit is not None,max_new_nodes=node_limit,max_tree_edits=limits.get('max_tree_edits'),growth_constraints=growth)
    composer=GoalComposer(recorded,planner,require_decision_audit=True,allow_goal_plan=True)
    composer.workspace=workspace;composer.run_root=Path(run_root);composer.goal_config=config
    composer.additional_instructions="""保留当前用户结果。自主选择实现与分解；整体方案或多个独立节点都允许。
你可以通过 goal_plan 追加近期目标，同时保留每个当前目标、
条件与需求绑定。细化意味着有用的范围、观察与
用例，绝不是耗时或节点数。Root 验收仍然独立要求。
新能力使用 project.<meaningful-name>@1。Worker 控制其 component roots 内的内部文件与
自测；本地检查不是目标验收。
把每个新增节点自己的 requirement_refs 放在 edits[].payload.config.requirement_refs。提案级 requirement_refs 与当前证据放在 decision_audit 并带 expected_outcome；audit refs 绝不广播链接到所有节点。
不要修改 __host_planning_root__；它是内部规划 Permit 锚点，
不是业务父节点或依赖。根工作使用空 parent_id。
以该内部锚点为父节点的 add_node 会被规范化为空 parent_id。
修复使用 update_config 然后 retry_node
作用于受影响分支；下游失效是自动的。独立工作可在资源与效果约束内重叠。
修改已检查工件需要 verified_artifact_change_reason，并得到已观察
失败或已授权需求修订的支持。修改权限或活动消费者契约需要已授权修订；内部方法由你选择。
Checker 与策略候选不能替代当前裁判或用户需求。
仅在获得当前 root 验收后结束。不秘密检查，不越权联网。
"""+strategy['instructions']
    runner=DAGRunner(registry,store,max_parallel=limits.get('max_parallel',1),deliverable_checkers={'files':'deliverable.files@1','observations':'deliverable.subjects@1'})
    session=ProjectSession(composer,runner,store,known_capabilities=set(),worker_model=worker.model,
        capability_catalog={},admission_policy=policy,acceptance=acceptance,max_decisions=limits['max_planning_decisions'],
        continuous=False,subject_snapshot=current_subjects)
    composer.session=session
    delegated.project_context=lambda request: composer.project_context(role='worker',node_id=request.node_id,
        node_config=request.task_context.as_dict()['node_config'],execution_run_id=request.run_id)
    composer.working_strategy=working_strategy_declaration(config,
        prompt=composer.additional_instructions+composer.execution_interface_instructions())
    session.campaign_checker_identities = {'checker_identity':config['completion']['checker_sha256'],
        'evaluator_identity':identity({'application':digest_file(__file__),
            'deliverable_checks':digest_file(__import__('inspect').getfile(FileDeliverableChecker))})}
    if config.get('skill_task') or config.get('skill_trial') or config.get('skill_sources') or config.get('enable_skills') or (store.run_dir(project,run)/'skills').is_dir():
        from cgkn.adapters.veriarbor.skill_authority import lifecycle_for_run
        from veriarbor.skills import SkillMatcher
        skill_lifecycle=lifecycle_for_run(config,store,runner._authority(project,run))
        session.skill_lifecycle=skill_lifecycle
        session.skill_trial=config.get('skill_trial')
        session.skill_matcher=SkillMatcher(skill_lifecycle.registry)
        session.skill_task=config.get('skill_task')
    from cgkn.adapters.veriarbor.component_package import ComponentPackages
    composer.component_packages=ComponentPackages(store,project,run)
    composer.component_packages.materialize_inputs(workspace,config.get('reuse_context',{}))
    from cgkn.executors.portable import PortableComponentExecutor
    portable=PortableComponentExecutor(workspace,composer.component_packages,config.get('reuse_context',{}),config.get('component_adapters',{}))
    registry.register(portable)
    composer.application_executors={**getattr(composer,'application_executors',{}),
        'local.component@1':{**deepcopy(EXECUTOR_INTERFACES['local.component@1']), 'compile':portable.compile}}

    # Resume restores admissible local contract metadata from the authoritative
    # committed admission, not from a second catalog database or chat history.
    authority=runner._authority(project,run);committed=authority.committed_tree()
    if committed:
        tree=CapabilityTree.from_dict(committed['tree'])
        session.admission_policy=replace(policy,capability_contracts=authority.structure_contracts(committed))
        session.known_capabilities=frozenset(n.capability_ref for n in tree.nodes if n.executable)
        session.capability_catalog={n.capability_ref:{'executor_ref':n.config['executor_ref'],'config':n.as_dict()['config']} for n in tree.nodes if n.executable}
    scope = None
    composer.max_context_expansions = 0
    if not local_only:
        planning_calls = strategy['context_expansions'] + 1
        if 'max_api_calls' in limits:
            planning_calls = min(planning_calls, limits['max_api_calls'])
        composer.max_context_expansions = planning_calls - 1
        planning_policy = replace(policy, execution_budget={'calls': planning_calls})
        scope = HostPlanningScope(planning_policy, max_decisions=limits['max_planning_decisions'],
                                  calls_per_decision=planning_calls)
    from .application_adapter import install_application_adapter
    install_application_adapter(session, config, client)
    composer.requirement_gap_bindings()  # First progress assessment must see UNKNOWN obligations.
    return session,scope
