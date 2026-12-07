"""Read the committed goal configuration through one lineage selector."""


def read_goal_config_file(path, *, audit=True):
    """Anchor operator configuration paths to the supplied configuration file."""
    import json
    from pathlib import Path

    source = Path(path).resolve(strict=True)
    config = json.loads(source.read_text(encoding='utf-8-sig'))
    if not isinstance(config, dict) or not isinstance(config.get('inputs_and_workspace'), dict):
        raise ValueError('project configuration needs an inputs_and_workspace object')

    def anchored(value):
        raw = Path(value)
        if raw.is_absolute():
            return value  # Preserve existing absolute configuration identities.
        if raw.anchor:
            raise ValueError('ambiguous configuration path: ' + str(value))
        return str((source.parent / raw).resolve())

    def fields(row, names):
        for name in names:
            if name in row:
                row[name] = anchored(row[name])

    fields(config, ('run_root', 'budget_ledger'))
    area = config['inputs_and_workspace']
    fields(area, ('workspace',))
    for row in area.get('inputs', []):
        fields(row, ('path',))
    for row in config.get('seed_artifacts', []):
        fields(row, ('source',))
    if not audit:
        return config
    completion = config['completion']
    fields(completion, ('checker_path',))
    def checker_paths(row):
        fields(row, ('checker_path',))
        if 'checker_sources' not in row:
            return
        sources = row['checker_sources']
        if not isinstance(sources, dict):
            raise ValueError('checker_sources must map paths to digests')
        resolved = {anchored(name): digest for name, digest in sources.items()}
        if len(resolved) != len(sources):
            raise ValueError('duplicate checker source path')
        row['checker_sources'] = resolved
    checker_paths(completion)
    scoped = completion.get('scoped_checkers', [])
    if not isinstance(scoped, list) or any(not isinstance(row, dict) for row in scoped):
        raise ValueError('scoped_checkers must be a list of mappings')
    for row in scoped:
        checker_paths(row)
    return config


def framework_sources():
    """Bind the installed runtime and policy bytes independently of their install path."""
    from pathlib import Path
    from cgkn.artifacts.evidence_identity import file_hash
    import veriarbor

    site = Path(__file__).resolve().parents[2]
    policy = Path(veriarbor.__file__).resolve().parent
    runtime_files = {
        path.relative_to(site).as_posix(): file_hash(path)
        for name in ('cgkn', 'cgnk_knowledge', 'contracts')
        for path in (site / name).rglob('*')
        if path.is_file() and path.suffix in ('.py', '.json')
    }
    adapters = ('__main__.py', 'onboarding.py')
    runtime_files.update({'veriarbor/' + name: file_hash(policy / name) for name in adapters})
    return {
        'sources': runtime_files,
        'core_sources': {
            'veriarbor/' + path.relative_to(policy).as_posix(): file_hash(path)
            for path in policy.rglob('*.py') if path.relative_to(policy).as_posix() not in adapters
        },
    }


def same_core_sources(frozen, current):
    """Recognize relocated historical policy files only when every digest agrees."""
    normalized = {}
    for name, digest in frozen.items():
        key = name.replace('\\', '/')
        if not key.startswith('veriarbor/'):
            prefix, separator, suffix = key.rpartition('/veriarbor/')
            if not (prefix and separator and suffix):
                return False
            key = 'veriarbor/' + suffix
        if key in normalized:
            return False
        normalized[key] = digest
    return normalized == current


def current_framework_matches(frozen):
    """Execution requires the exact frozen runtime and policy identities."""
    return all(frozen.get(key) == value for key, value in framework_sources().items())


def source_delta(previous, current):
    return {path: {'before': previous.get(path), 'after': current.get(path)}
            for path in sorted(previous.keys() | current.keys())
            if previous.get(path) != current.get(path)}


def current_goal_config(store, rd):
    """The committed acceptance snapshot selects configuration and requirements."""
    import json
    from cgkn.state.acceptance import normalize_requirements
    from cgkn.artifacts.evidence_identity import identity
    path=rd/'goal-config.json'
    if not path.is_file():
        record=store.succession(rd.parent.name,rd.name)
        if record and 'campaign_id' in record:
            origin=store.execution_lineage(rd.parent.name,rd.name)[0]
            frozen=current_goal_config(store,store.run_dir(rd.parent.name,origin))
            return {**frozen,'config':{**frozen['config'],'run_id':rd.name}}
    initial=json.loads(path.read_text(encoding='utf-8'))
    saved=store.load_document(initial['config']['project_id'],initial['config']['run_id'],'goal_acceptance.json') or {}
    commit=saved.get('configuration_commit')
    if commit:
        current=json.loads((rd/'goal-config-revisions'/(commit['identity']+'.json')).read_text(encoding='utf-8'))
        if identity(current)!=commit['identity'] or normalize_requirements(current['config']['requirements'])!=saved['requirements']:
            raise ValueError('committed requirement/config snapshot mismatch')
        return current
    current=initial
    events=store.load_events(initial['config']['project_id'],initial['config']['run_id']) if (rd/'events.jsonl').exists() else ()
    for event in events:
        if event.event_type not in {'GOAL_CONFIG_EXTENDED','GOAL_CONFIG_REVISED','GOAL_FRAMEWORK_REVISED'}:continue
        if event.data['parent_identity']!=identity(current):raise ValueError('broken requirement revision lineage')
        successor=json.loads((rd/'goal-config-revisions'/(event.data['identity']+'.json')).read_text(encoding='utf-8'))
        if identity(successor)!=event.data['identity']:raise ValueError('requirement revision identity mismatch')
        current=successor
    return current



def formal_requirements(config):
    """One formal representation, accepting historical description strings."""
    from cgkn.state.acceptance import normalize_requirements
    return normalize_requirements(config['requirements'])


def checker_input_protocol(completion):
    protocol = completion.get('checker_input_protocol', 'argv-v1')
    if protocol not in ('argv-v1', 'stdin-json-v1'):
        raise ValueError('invalid checker_input_protocol')
    return protocol


def root_checker_identity(config):
    from cgkn.artifacts.evidence_identity import identity
    c=config['completion']
    protocol = checker_input_protocol(c)
    return identity({**({'executions':c['executions']} if 'executions' in c else {}),'source':c['checker_sha256'],'supporting_sources':c.get('checker_sources',{}),'args':c.get('checker_args',[]),
                     **({'checker_input_protocol': protocol} if protocol != 'argv-v1' else {}),
                     **({'observation_runtime_identity':c['observation_runtime_identity']} if 'observation_runtime_identity' in c else {}),
                     'valid_exit_codes':c.get('valid_exit_codes',[0]),
                     'timeout_seconds':c.get('timeout_seconds',60),'requirements_argument':c.get('requirements_argument')})


def scoped_checker_specs(config):
    """Validate operator-declared complete, directly invoked checker closures."""
    import re
    from pathlib import Path
    completion = config['completion']
    rows = completion.get('scoped_checkers', [])
    if not isinstance(rows, list):
        raise ValueError('scoped_checkers must be a list')
    if rows and completion.get('candidate_production_binding'):
        raise ValueError('scoped_checkers are unavailable for receipt-bound observation')
    known = formal_requirements(config) if rows else {}
    distinct = set()
    required = {'requirement_refs', 'checker_path', 'checker_sha256', 'checker_sources'}
    for row in rows:
        if not isinstance(row, dict) or not required <= row.keys() or row.keys() - required - {'checker_args'}:
            raise ValueError('scoped checker requires a direct path, source hash and declared source closure')
        refs = row['requirement_refs']
        if (not isinstance(refs, list) or not refs or any(not isinstance(ref, str) or ref not in known for ref in refs)
                or len(set(refs)) != len(refs) or frozenset(refs) in distinct):
            raise ValueError('scoped checker requires a unique set of current requirements')
        distinct.add(frozenset(refs))
        sources = row['checker_sources']
        args = row.get('checker_args', [])
        if (not isinstance(sources, dict) or not isinstance(row['checker_path'], str) or not row['checker_path']
                or row['checker_path'] in sources or not isinstance(args, list)
                or any(not isinstance(arg, str) for arg in args)
                or any(not isinstance(path, str) or not path or not isinstance(digest, str)
                       or not re.fullmatch('[a-f0-9]{64}', digest)
                       for path, digest in (*sources.items(), (row['checker_path'], row['checker_sha256'])))):
            raise ValueError('invalid scoped checker source identity or arguments')
        writable = (Path(config['inputs_and_workspace']['workspace']).resolve(), Path(config['run_root']).resolve())
        for name in (row['checker_path'], *sources):
            path = Path(name)
            if not path.is_absolute() or any(path.resolve().is_relative_to(root) for root in writable):
                raise ValueError('scoped checker and its sources must be outside the workspace and run store')
    return rows


def goal_checker(config, goal):
    """Select the effective command and identity without trusting a dispatcher label."""
    from cgkn.artifacts.evidence_identity import identity
    from cgkn.execution.contracts import required_invocations
    from cgkn.state.acceptance import requirement_closure
    import sys

    completion = config['completion']
    rows = completion.get('scoped_checkers', [])
    if rows:
        refs = set(requirement_closure(formal_requirements(config), goal['requirement_refs']))
        for row in rows:
            if refs != set(row['requirement_refs']):
                continue
            effective = {**completion, **row, 'checker_args': row.get('checker_args', [])}
            if 'executions' in completion:
                effective['executions'] = required_invocations(completion['executions'], refs)
            version = identity({
                'kind': 'ScopedGoalChecker@1', 'requirements': sorted(refs), 'entrypoint': effective['checker_path'],
                'checker': root_checker_identity({'completion': effective}), 'python': sys.version,
                'runtime_limit': config['resource_and_effect_limits'].get('max_seconds', 1200),
            })
            return effective, version
    return completion, root_checker_identity(config)
