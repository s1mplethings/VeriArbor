"""Load operator-selected application executors into the existing Session."""
from pathlib import Path
import hashlib
import types
import sys


def install_application_adapter(session, config, client):
    declaration = config.get('completion', {}).get('application_adapter')
    if declaration is None:
        return
    if not isinstance(declaration, dict) or set(declaration) != {'path', 'sha256'}:
        raise ValueError('APPLICATION_ADAPTER_DECLARATION_INVALID')
    path = Path(declaration['path']).resolve()
    workspace = Path(config['inputs_and_workspace']['workspace']).resolve()
    if path.is_relative_to(workspace):
        raise ValueError('APPLICATION_ADAPTER_MUST_BE_OPERATOR_OWNED')
    raw = path.read_bytes()
    digest = hashlib.sha256(raw).hexdigest()
    sources = config['completion'].get('checker_sources', {})
    if digest != declaration['sha256'] or sources.get(str(path), sources.get(path.as_posix())) != digest:
        raise ValueError('APPLICATION_ADAPTER_IDENTITY_MISMATCH')
    # Execute the exact bytes checked above, not a stale import-cache/pyc entry.
    module = types.ModuleType('cgkn_application_adapter_' + digest)
    module.__file__ = str(path)
    sys.modules[module.__name__] = module
    try:
        exec(compile(raw, str(path), 'exec'), module.__dict__)
    except BaseException:
        sys.modules.pop(module.__name__, None)
        raise
    install = getattr(module, 'install', None)
    if not callable(install):
        raise ValueError('APPLICATION_ADAPTER_INSTALL_REQUIRED')
    install(session, config, client)


def committed_adapter_prompt_revision(store, rd, frozen, before_config):
    """Exact applied adapter revision, not a generic permission to edit prompts."""
    from cgkn.state.acceptance import identity
    config=frozen['config'];project=config['project_id'];run=config['run_id']
    declaration=config.get('completion',{}).get('application_adapter')
    if not declaration or declaration==before_config.get('completion',{}).get('application_adapter'):
        return False
    if set(declaration)!={'path','sha256'}:return False
    path=Path(declaration['path']).resolve()
    sources=config.get('completion',{}).get('checker_sources',{})
    if (not path.is_file() or hashlib.sha256(path.read_bytes()).hexdigest()!=declaration['sha256']
            or sources.get(str(path),sources.get(path.as_posix()))!=declaration['sha256']):return False
    revision=identity(frozen)
    acceptance=store.load_document(project,run,'goal_acceptance.json') or {}
    commit=acceptance.get('configuration_commit',{})
    if commit.get('identity')!=revision or commit.get('operation')!='revise':return False
    return any(e.event_type=='GOAL_CONFIG_REVISED' and e.data.get('identity')==revision
        and e.data.get('parent_identity')==commit.get('parent_identity') and e.data.get('status')=='APPLIED'
        for e in store.load_events(project,run))
