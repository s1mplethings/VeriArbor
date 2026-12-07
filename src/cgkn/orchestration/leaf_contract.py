"""Versioned, deterministic admission for executable leaves.

This validates proposals; it never decomposes a business goal for the Agent.
Historical graphs can still be deserialized without executing them.
"""
from collections.abc import Mapping
from pathlib import PurePosixPath

KINDS = frozenset({'RESEARCH', 'READ_ONLY_ANALYSIS', 'IMPLEMENTATION', 'REPAIR',
                   'TEST', 'INSPECTION', 'INTEGRATION', 'DELIVERY'})
from cgkn.execution.contracts import WRITING
CONTRACT_SCHEMA = {
    'type':'object',
    'required':['schema_version','leaf_goal','task_kind','target_scope','acceptance','checker_ref',
                'output_identity','effect_domains','executor_ref','dependencies'],
    'properties':{
        'schema_version':{'const':'1.0'},'leaf_goal':{'type':'string','minLength':1},
        'task_kind':{'enum':sorted(KINDS),'description':'IMPLEMENTATION/REPAIR create or change artifacts, including test source. TEST/INSPECTION measure existing subjects; RESEARCH/READ_ONLY_ANALYSIS cite sources.'},
        **{key:{'type':'array','items':{'type':'string','minLength':1},'minItems':1}
           for key in ('target_scope','acceptance','effect_domains')},
        'dependencies':{'type':'array','items':{'type':'string'},'description':'Exact ordered node IDs from the enclosing node depends_on; never filenames or output identities.'},
        **{key:{'type':'string','minLength':1} for key in ('checker_ref','output_identity','executor_ref')},
        'component_roots':{'type':'array','items':{'type':'string','minLength':1}},
        'max_candidate_files':{'type':'integer','minimum':1,'maximum':1024},
        'expected_delta':{'type':'string','minLength':1},
        'source_refs':{'type':'array','items':{'type':'string'},'minItems':1},
        'completion_criterion':{'type':'string','minLength':1},
        'subject':{'type':'string','minLength':1},'expected_observation':{'type':'string','minLength':1},
        'pass_fail_rule':{'type':'string','minLength':1}
    },
    'allOf':[
        {'if':{'properties':{'task_kind':{'enum':sorted(WRITING)}}},
         'then':{'required':['expected_delta']}},
        {'if':{'properties':{'task_kind':{'enum':['RESEARCH','READ_ONLY_ANALYSIS']}}},
         'then':{'required':['source_refs','completion_criterion']}},
        {'if':{'properties':{'task_kind':{'enum':['TEST','INSPECTION']}}},
         'then':{'required':['subject','expected_observation','pass_fail_rule']}}
    ]
}


def build_leaf_contract(*, goal, kind, scope, acceptance, checker, output_identity,
                        effect_domains, executor, dependencies=(), **details):
    """Explicit constructor for new proposals, never a historical-data upgrade.

    Callers supply business semantics. Validation is identical to model proposals;
    this helper does not infer a checker, goal, decomposition or acceptance rule.
    """
    from .capability_tree import CapabilityNode
    contract = dict(details, schema_version='1.0', leaf_goal=goal, task_kind=kind,
                    target_scope=list(scope), acceptance=list(acceptance),
                    checker_ref=checker, output_identity=output_identity,
                    effect_domains=list(effect_domains), executor_ref=executor,
                    dependencies=list(dependencies))
    validate_leaf(CapabilityNode('contract-preview', capability_ref='contract.preview@1',
        depends_on=tuple(dependencies), config={'executor_ref':executor, 'leaf_contract':contract}))
    return contract


class LeafContractError(ValueError):
    def __init__(self, node_id, verdict, reasons):
        self.details = {'node_id': node_id, 'verdict': verdict, 'reasons': reasons,
                        'suggested_actions': ['inspect', 'split', 'revise_contract']}
        super().__init__(f'{verdict}:{node_id}:' + ';'.join(reasons))


def validate_leaf(node, *, has_children=False, max_artifacts=None):
    if not node.executable:
        return 'COMPOSITE'
    if has_children:
        raise LeafContractError(node.id, 'NEEDS_DECOMPOSITION', ['composite nodes cannot execute'])
    c = node.config.get('leaf_contract')
    errors = []
    if not isinstance(c, Mapping):
        raise LeafContractError(node.id, 'INVALID_CONTRACT', ['ExecutionLeafContract required'])
    from .capability_tree import _thaw
    from jsonschema import Draft202012Validator
    schema_errors = sorted(Draft202012Validator(CONTRACT_SCHEMA).iter_errors(_thaw(c)),key=lambda e:str(e.path))
    if schema_errors:
        raise LeafContractError(node.id,'INVALID_CONTRACT',[e.message for e in schema_errors])
    for key in ('leaf_goal', 'task_kind', 'target_scope', 'acceptance', 'checker_ref',
                'output_identity', 'effect_domains', 'executor_ref'):
        if not c.get(key): errors.append('missing ' + key)
    if c.get('schema_version') != '1.0': errors.append('unsupported contract version')
    if c.get('task_kind') not in KINDS: errors.append('unknown task kind')
    if c.get('executor_ref') != node.config.get('executor_ref'): errors.append('executor identity mismatch')
    if 'goal' in node.config and node.config.get('worker_instructions',node.config['goal']) != c.get('leaf_goal'):
        errors.append('goal differs from compiled leaf_goal')
    if tuple(c.get('dependencies', ())) != node.depends_on: errors.append('dependency identity mismatch')
    scope = c.get('target_scope', ())
    roots = c.get('component_roots', ())
    if not isinstance(roots, (list, tuple)):
        errors.append('bounded component roots required')
        roots=()
    for name in roots:
        p=PurePosixPath(str(name))
        if not isinstance(name,str) or not p.parts or p.is_absolute() or '..' in p.parts or any(x in name for x in '*?\\:') or any(x.startswith('.') or x=='inputs' for x in p.parts):
            errors.append('unsafe component root')
    from cgkn.execution.file_actions import writable_path
    if c.get('task_kind') in WRITING and any(writable_path(c, name) for name in c.get('read_scope',())):
        errors.append('read-only input overlaps write authorization')
    if not isinstance(scope, (list, tuple)) or not scope: errors.append('scope must name artifacts')
    else:
        for path in scope:
            p = PurePosixPath(str(path))
            if not isinstance(path, str) or not path or path in {'.','/'} or p.is_absolute() or '..' in p.parts or any(x in path for x in '*?\\:'):
                errors.append('unbounded or unsafe scope')
        if len(set(scope)) != len(scope): errors.append('duplicate scope')
    if not isinstance(c.get('acceptance'), (list, tuple)) or not all(isinstance(x,str) and x.strip() for x in c.get('acceptance',())):
        errors.append('acceptance must name independent observable checks')
    if c.get('task_kind') in WRITING and not c.get('expected_delta'): errors.append('expected delta required')
    if c.get('task_kind') in {'RESEARCH','READ_ONLY_ANALYSIS'}:
        if not c.get('source_refs') or not c.get('completion_criterion'): errors.append('research sources and criterion required')
    if c.get('task_kind') in {'TEST','INSPECTION'}:
        if not c.get('subject') or not c.get('expected_observation') or not c.get('pass_fail_rule'): errors.append('test subject and observation rule required')
    if errors: raise LeafContractError(node.id, 'INVALID_CONTRACT', errors)
    domains = c['effect_domains']
    if not isinstance(domains,(tuple,list)) or not all(isinstance(d,str) and d.strip() for d in domains):
        raise LeafContractError(node.id,'INVALID_CONTRACT',['invalid effect domains'])
    # Effects are authorized individually by Admission/Permit, not by forcing a method split.
    if max_artifacts is not None and len(scope)>max_artifacts:
        raise LeafContractError(node.id,'RESOURCE_LIMIT',['explicit artifact capacity exceeded'])
    return 'BOUNDED'


def validate_tree_leaves(tree):
    parents = {n.parent_id for n in tree.nodes if n.parent_id}
    validated = {}
    for node in tree.nodes:
        # An admitted component boundary may own children before its final
        # compatible rebind. The portable compiler still checks real input
        # bindings, and the DAG still gets edges exclusively from depends_on.
        portable_boundary = (node.config.get('executor_ref') == 'local.component@1'
            and len(node.config.get('portable_boundary_hashes', ())) == 3
            and node.config.get('leaf_contract', {}).get('portable_output_contracts'))
        validated[node.id] = validate_leaf(node, has_children=node.id in parents and not portable_boundary)
    return validated


def resolve_requirement_bindings(requirements, nodes, workspace=None, *, authenticated_inputs=None,
                                 admitted_nodes=()):
    """Pure closure over final admitted intent, read scope and producer graph.

    This derives evidence dependencies, never filesystem permissions or goals.
    Missing legacy intent is conservative and is reported, not silently trusted.
    """
    from pathlib import Path, PurePosixPath
    from cgkn.artifacts.evidence_identity import identity
    authenticated_inputs=authenticated_inputs or {}
    rows={n['id']:n for n in nodes}
    admitted={n['id']:n for n in admitted_nodes}
    refs={}; reasons={}; unknown={}; edges={}; fallback={}

    def read_boundary(node):
        cfg=node.get('config',{})
        leaf=cfg.get('leaf_contract',{})
        return (node.get('capability_ref'),cfg.get('executor_ref'),cfg.get('requirement_intent'),
                cfg.get('input_paths',()),cfg.get('inputs'),cfg.get('bindings'),cfg.get('read_bindings'),
                leaf.get('read_scope',()),leaf.get('read_subjects',{}),leaf.get('read_bindings'),
                node.get('depends_on',()))

    def conservative_scope(key, node):
        prior=admitted.get(key)
        # An unchanged admitted reader carries its original uncertainty and
        # commitment. Only affirmative current relationships can extend it.
        if prior is not None and read_boundary(prior)==read_boundary(node):
            bindings=prior.get('config',{}).get('requirement_bindings')
            if bindings:
                return bindings.keys()
        return requirements

    def overlap(a,b):
        a=PurePosixPath(a);b=PurePosixPath(b)
        return a.is_relative_to(b) or b.is_relative_to(a)
    def add(node, required, reason):
        for ref in required:
            if ref not in requirements:raise ValueError('REQUIREMENT_REFERENCE_MISSING: '+ref)
            refs[node].add(ref);reasons[node].setdefault(ref,set()).add(reason)
    for key,node in rows.items():
        cfg=node.get('config',{});leaf=cfg.get('leaf_contract',{})
        if 'requirement_intent' not in cfg and 'requirement_bindings' not in cfg:continue
        refs[key]=set();reasons[key]={};unknown[key]=[];edges[key]=set(node.get('depends_on',()))
        fallback[key]=conservative_scope(key,node)
        intent=cfg.get('requirement_intent')
        if intent is None:
            unknown[key].append('historical intent unavailable')
            add(key,fallback[key],'conservative historical intent')
        else:add(key,intent.get('requirement_refs') or fallback[key],'formal goal binding')
        reads=set(leaf.get('read_scope',()))|set(leaf.get('read_subjects',{}))
        for path in cfg.get('input_paths',()):
            target=Path(path).resolve()
            try:reads.add(target.relative_to(Path(workspace or (intent or {}).get('workspace','')).resolve()).as_posix())
            except ValueError:unknown[key].append('input outside declared workspace');add(key,fallback[key],'unknown input scope')
        for read in sorted(reads):
            owners={ref for ref,row in requirements.items() if any(overlap(read,path) for path in row.get('scope',()) if isinstance(path,str))
                    or row.get('source',{}).get('path')==read}
            producers={other for other,value in rows.items() if other!=key and any(overlap(read,path)
                for path in value.get('config',{}).get('leaf_contract',{}).get('target_scope',()) if path!='workspace')}
            add(key,owners,'read:'+read);edges[key].update(producers)
            authenticated=read in authenticated_inputs and leaf.get('read_subjects',{}).get(read)==authenticated_inputs[read]
            if not owners and not producers and not authenticated:
                unknown[key].append(read);add(key,fallback[key],'unknown read:'+read)
    changed=True
    while changed:
        changed=False
        for key in refs:
            before=set(refs[key])
            for dep in edges[key]:
                if dep not in rows:raise ValueError('DEPENDENCY_NODE_MISSING: '+dep)
                add(key,refs.get(dep,conservative_scope(dep,rows[dep])),'producer:'+dep)
            for ref in tuple(refs[key]):
                add(key,(*requirements[ref].get('children',()),*requirements[ref].get('depends_on',())),'semantic:'+ref)
            changed |= before!=refs[key]
    return {key:{'bindings':{ref:identity(requirements[ref]) for ref in sorted(refs[key])},
        'reasons':{ref:sorted(values) for ref,values in sorted(reasons[key].items())},
        'unresolved_scope':sorted(set(unknown[key]))} for key in refs}
