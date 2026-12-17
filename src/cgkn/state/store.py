from __future__ import annotations

import json
import errno
import os
import pathlib
import tempfile
import threading
import time
from contextlib import contextmanager

_EVENT_LOCK = threading.RLock()
from typing import Any, Mapping

from cgkn.execution import BlockExecutionResult

from .models import EventRecord, ProjectState, RunState


from cgkn.artifacts.locking import StateStoreError, exclusive_file


def _document_delta(base, value):
    if base == value:
        return {'keep': True}
    if isinstance(base, dict) and isinstance(value, dict):
        return {'fields': {k: _document_delta(base[k], v) if k in base else {'value': v}
                           for k, v in value.items() if k not in base or base[k] != v},
                'remove': sorted(set(base) - set(value))}
    if isinstance(base, list) and isinstance(value, list) and value[:len(base)] == base:
        return {'append': value[len(base):]}
    return {'value': value}


def _apply_document_delta(base, delta):
    from copy import deepcopy
    if 'keep' in delta:
        return deepcopy(base)
    if 'value' in delta:
        return deepcopy(delta['value'])
    if 'append' in delta:
        return deepcopy(base + delta['append'])
    result = deepcopy(base)
    for key in delta['remove']:
        del result[key]
    for key, change in delta['fields'].items():
        result[key] = _apply_document_delta(base.get(key), change)
    return result


def _read_snapshot(path: pathlib.Path):
    """Read a complete snapshot despite a transient Windows replace/share race.

    Only explicitly identified Windows sharing/access errors are retried. Missing
    files, malformed JSON and persistent denial still fail closed. No fallback to
    an older snapshot, state mutation or task replay occurs.
    """
    deadline=time.monotonic()+2
    while True:
        try:
            return json.loads(path.read_text(encoding='utf-8'))
        except PermissionError as exc:
            # CRT-backed file open may expose EACCES without a winerror value.
            windows_denial=(getattr(exc,'winerror',None) in {5,32,33}
                            or (os.name=='nt' and exc.errno==errno.EACCES))
            if not windows_denial or time.monotonic()>=deadline:
                raise
            time.sleep(.01)


class FileRunStore:
    def project_dir(self, project_id, *, create=True):
        """Project lifetime metadata, owned by this same store rather than a run."""
        self._validate_segment(project_id)
        path = (self.root / project_id / '.project').resolve()
        if not path.is_relative_to(self.root) or path.is_symlink():
            raise StateStoreError('PROJECT_PATH_REJECTED')
        if create:
            path.mkdir(parents=True, exist_ok=True)
        return path

    def project_authority(self, project_id):
        path = self.project_dir(project_id, create=False) / 'role-authority.json'
        return _read_snapshot(path) if path.is_file() else None

    def bind_project_roles(self, project_id, public_keys):
        """Trusted Host provisioning. Record the exact inherited history boundary."""
        from .role_authority import role_key_map

        keys = role_key_map(public_keys)
        root = self.project_dir(project_id)
        with self.exclusive_file(root / 'writer.lock', wait_seconds=10):
            existing = self.project_authority(project_id)
            if existing:
                if existing['keys'] != keys:
                    raise ValueError('PROJECT_ROLE_AUTHORITY_ALREADY_BOUND')
                return existing
            history = self.project_records(project_id)
            policy = {'keys': keys, 'activation_sequence': len(history),
                      'inherited_head': history[-1]['reference'] if history else None}
            self.immutable_json(root / 'role-authority.json', policy)
            return policy

    @staticmethod
    def _validate_project_role_history(project_id, policy, records):
        if policy is None:
            if any('role_proof' in entry['value'] for entry in records):
                raise StateStoreError('PROJECT_ROLE_AUTHORITY_REQUIRED')
            return
        from .role_authority import index_feedback_owner, verify_role

        activation = policy['activation_sequence']
        if (type(activation) is not int or not 0 <= activation <= len(records)
                or (records[activation - 1]['reference'] if activation else None) != policy['inherited_head']):
            raise StateStoreError('PROJECT_ROLE_LEGACY_HEAD_MISMATCH')
        feedback_owners = {}
        for index, entry in enumerate(records):
            value = entry['value']
            proof = value.get('role_proof')
            if index < activation:
                if proof is not None:
                    raise StateStoreError('PROJECT_ROLE_PROOF_BEFORE_BINDING')
                continue
            verify_role(project_id, policy, value['request_id'], value['payload'], proof, feedback_owners)
            index_feedback_owner(feedback_owners, value['payload'], proof)

    def project_records(self, project_id):
        root = self.project_dir(project_id, create=False)
        path = root / 'history.json'
        refs = _read_snapshot(path).get('records', []) if path.exists() else []
        if len(refs) > 10000:
            raise StateStoreError('PROJECT_HISTORY_BOUND_EXCEEDED')
        result = []
        previous = None
        for number, reference in enumerate(refs):
            resolved = (self.root / reference['path']).resolve()
            if not resolved.is_relative_to(root / 'evidence'):
                raise StateStoreError('PROJECT_EVIDENCE_SCOPE_MISMATCH')
            value = self.read_reference(reference)
            if (value['project_id'] != project_id or value['sequence'] != number
                    or value['previous_ref'] != previous):
                raise StateStoreError('PROJECT_EVIDENCE_LINEAGE_MISMATCH')
            result.append({'reference': reference, 'value': value})
            previous = reference
        self._validate_project_role_history(project_id, self.project_authority(project_id), result)
        return result

    def append_project_record(self, project_id, request_id, payload, *, check=None, role_signer=None):
        """Single atomic history commit; retries reuse the same immutable event."""
        from datetime import datetime, timezone
        from veriarbor.model import stable_hash
        if not isinstance(request_id, str) or not request_id or len(request_id) > 256:
            raise ValueError('PROJECT_REQUEST_ID_REQUIRED')
        if len(json.dumps(payload, allow_nan=False).encode()) > 131072:
            raise ValueError('PROJECT_RECORD_TOO_LARGE')
        root = self.project_dir(project_id)
        with self.exclusive_file(root / 'writer.lock', wait_seconds=10):
            history = self.project_records(project_id)
            prior = next((r for r in history if r['value']['request_id'] == request_id), None)
            policy = self.project_authority(project_id)
            proof = None
            if policy is not None:
                from .role_authority import index_feedback_owner, role_proof, verify_role

                if role_signer is not None:
                    role, sign = role_signer
                    proof = role_proof(project_id, policy, request_id, payload, role, sign)
                before = prior['value']['sequence'] if prior else len(history)
                feedback_owners = {}
                for entry in history[policy['activation_sequence']:before]:
                    event = entry['value']
                    index_feedback_owner(feedback_owners, event['payload'], event.get('role_proof'))
                verify_role(project_id, policy, request_id, payload, proof, feedback_owners)
            elif role_signer is not None:
                raise ValueError('PROJECT_ROLE_AUTHORITY_REQUIRED')
            if prior:
                if prior['value']['payload'] != payload or proof != prior['value'].get('role_proof'):
                    raise ValueError('PROJECT_REQUEST_ID_CONFLICT')
                return prior['reference']
            if check is not None:
                unchanged = check(history)
                if unchanged is not None:
                    return unchanged
            path = root / 'evidence' / (stable_hash([project_id, request_id]) + '.json')
            value = {'project_id': project_id, 'request_id': request_id,
                'sequence': len(history), 'previous_ref': history[-1]['reference'] if history else None,
                'timestamp': datetime.now(timezone.utc).isoformat(), 'payload': payload}
            if proof is not None:
                value['role_proof'] = proof
            if path.exists():
                orphan = _read_snapshot(path)
                if any(orphan[k] != value[k] for k in value if k != 'timestamp'):
                    raise ValueError('PROJECT_INTERRUPTED_WRITE_CONFLICT')
                value = orphan
            self.immutable_json(path, value)
            reference = self.evidence_reference(path)
            self.atomic_json(root / 'history.json', {'records': [r['reference'] for r in history] + [reference]})
            return reference

    def export_project_metadata(self, project_id):
        """Export project history and its public binding, excluding credentials."""
        policy = self.project_authority(project_id)
        archive = {'kind': 'ProjectEvidenceArchive', 'version': 2 if policy else 1, 'project_id': project_id,
                   'records': self.project_records(project_id)}
        if policy:
            archive['role_authority'] = policy
        return archive

    def restore_project_metadata(self, project_id, archive):
        import hashlib

        base = {'kind', 'version', 'project_id', 'records'}
        version = archive.get('version')
        if (version not in (1, 2) or set(archive) != (base | {'role_authority'} if version == 2 else base)
                or archive['kind'] != 'ProjectEvidenceArchive' or archive['project_id'] != project_id
                or len(archive['records']) > 10000):
            raise ValueError('PROJECT_ARCHIVE_LINEAGE_MISMATCH')
        root = self.project_dir(project_id)
        with self.exclusive_file(root / 'metadata.lock', wait_seconds=10):
            with self.exclusive_file(root / 'writer.lock', wait_seconds=10):
                policy = self.project_authority(project_id)
                if archive.get('role_authority') != policy:
                    raise ValueError('PROJECT_ROLE_AUTHORITY_REQUIRED' if policy is None
                                     else 'PROJECT_ROLE_ARCHIVE_BINDING_MISMATCH')
                current = self.project_records(project_id)
                records = archive['records']
                permitted_prefix = version == 2 and current == records[:len(current)]
                if current and current != records and not permitted_prefix:
                    raise ValueError('PROJECT_RESTORE_CANNOT_REPLACE_HISTORY')
                previous = None
                for number, record in enumerate(records):
                    value, reference = record['value'], record['reference']
                    path = (self.root / reference['path']).resolve()
                    raw = (json.dumps(value, indent=2, sort_keys=True, ensure_ascii=False) + '\n').encode()
                    if (not path.is_relative_to(root / 'evidence') or value['project_id'] != project_id
                            or value['sequence'] != number or value['previous_ref'] != previous
                            or hashlib.sha256(raw).hexdigest() != reference['sha256']):
                        raise ValueError('PROJECT_ARCHIVE_CONTENT_MISMATCH')
                    previous = reference
                self._validate_project_role_history(project_id, policy, records)
                for record in records:
                    self.immutable_json(self.root / record['reference']['path'], record['value'])
                self.atomic_json(root / 'history.json', {'records': [r['reference'] for r in records]})

    def bind_experiment(self, project_id, run_id, binding, input_refs):
        from veriarbor.strategy import input_set_identity
        self._validate_segment(binding.experiment_id)
        if input_set_identity(input_refs) != binding.input_set_identity:
            raise ValueError('EXPERIMENT_INPUT_SET_MISMATCH')
        for reference in input_refs:
            self.verify_reference(reference)
        path = self.run_dir(project_id, run_id)/'campaign'/'experiments'/(binding.experiment_id+'.json')
        self.immutable_json(path, {**binding.as_dict(), 'input_refs':sorted(input_refs,key=lambda r:r['path'])})
        return self.evidence_reference(path)

    def evidence_reference(self, path):
        """Content-bound reference inside this store; never an execution claim."""
        import hashlib
        path = pathlib.Path(path).resolve()
        if not path.is_relative_to(self.root) or not path.is_file():
            raise StateStoreError('SUCCESSION_EVIDENCE_PATH_REJECTED')
        return {'path': path.relative_to(self.root).as_posix(),
                'sha256': hashlib.sha256(path.read_bytes()).hexdigest()}

    def verify_reference(self, reference):
        path, _ = self._reference_content(reference)
        return path

    def read_reference_bytes(self, reference, *, within=None):
        """Return the same bytes checked against the cited identity."""
        _, raw = self._reference_content(reference, within=within)
        return raw

    def _reference_content(self, reference, *, within=None):
        import hashlib
        if set(reference) != {'path', 'sha256'}:
            raise StateStoreError('SUCCESSION_REFERENCE_INVALID')
        path = (self.root / reference['path']).resolve()
        if not path.is_relative_to(self.root) or path.is_symlink():
            raise StateStoreError('SUCCESSION_EVIDENCE_PATH_REJECTED')
        if within is not None and not path.is_relative_to(pathlib.Path(within)):
            raise StateStoreError('SUCCESSION_EVIDENCE_PATH_REJECTED')
        raw = path.read_bytes()
        if hashlib.sha256(raw).hexdigest() != reference['sha256']:
            raise StateStoreError('SUCCESSION_EVIDENCE_CHANGED')
        return path, raw

    def read_reference(self, reference):
        return _read_snapshot(self.verify_reference(reference))

    def succession(self, project_id, run_id):
        path = self.run_dir(project_id, run_id) / 'succession.json'
        if not path.exists():
            return None
        record = _read_snapshot(path)
        if (record['project_id'], record['successor_execution_run_id']) != (project_id, run_id):
            raise StateStoreError('SUCCESSION_SCOPE_MISMATCH')
        return record

    def active_campaign_run(self, project_id, root_run_id):
        root = self.run_dir(project_id, root_run_id)/'campaign'
        if not (root/'binding.json').exists():
            return root_run_id
        binding = _read_snapshot(root/'binding.json')
        state = _read_snapshot(root/'state.json')
        if any(state.get(k) != v for k, v in binding.items()):
            raise StateStoreError('CAMPAIGN_IDENTITY_MISMATCH')
        run_id = state.get('active_execution_run_id', root_run_id)
        head=self.project_head(project_id)
        if head and head['run_id']!=run_id and head['previous']:
            adopted=self.succession(project_id,head['run_id'])
            if (adopted and adopted.get('parent_execution_run_id')==run_id
                    and adopted.get('campaign_id')==binding['campaign_id']
                    and adopted.get('root_goal_ref')==self.evidence_reference(root/'binding.json')):
                self.verify_project_successor(project_id,head['run_id'],adopted)
                run_id=head['run_id']
        if run_id != root_run_id:
            record = self.succession(project_id, run_id)
            if not record or record['campaign_id'] != binding['campaign_id']:
                raise StateStoreError('CAMPAIGN_SUCCESSION_MISSING')
        return run_id

    def project_head(self, project_id):
        """Select the explicitly published Project revision, never infer from timestamps."""
        self._validate_segment(project_id)
        root = self.root / project_id / '.project'
        if not (root / 'head.json').is_file():
            return None
        ref = _read_snapshot(root / 'head.json')
        return self._project_revision(project_id, ref)

    def _project_revision(self, project_id, ref):
        self._validate_segment(project_id)
        root = (self.root / project_id / '.project' / 'revisions').resolve()
        path = self.verify_reference(ref)
        if path.parent != root:
            raise StateStoreError('PROJECT_REVISION_SCOPE_MISMATCH')
        row = _read_snapshot(path)
        if row['project_id'] != project_id or path.name != row['run_id'] + '.json':
            raise StateStoreError('PROJECT_REVISION_SCOPE_MISMATCH')
        self._validate_segment(row['run_id'])
        return {**row, 'ref': ref}

    def publish_project_run(self, project_id, run_id, *, previous, succession=None):
        """Publish a complete working Run under the caller's project session lock."""
        current = self.project_head(project_id)
        if (current and current['ref']) != previous:
            raise ValueError('STALE_PROJECT_REVISION')
        if succession is not None:
            path = self.run_dir(project_id, run_id) / 'succession.json'
            if self.verify_reference(succession) != path or not current:
                raise StateStoreError('PROJECT_SUCCESSION_SCOPE_MISMATCH')
        root = self.project_dir(project_id)
        revision = root / 'revisions' / (run_id + '.json')
        self.immutable_json(revision, {'project_id': project_id, 'run_id': run_id,
            'previous': previous, 'succession_ref': succession})
        ref = self.evidence_reference(revision)
        self.atomic_json(root / 'head.json', ref)
        return self._project_revision(project_id, ref)

    def require_current_project_run(self, project_id, run_id):
        head = self.project_head(project_id)
        if head is not None and head['run_id'] != run_id:
            raise ValueError('STALE_PROJECT_RUN: use the current project revision')
        return head

    def require_standalone_run(self, project_id, run_id):
        """Keep normal Run writers away from an existing successor lineage."""
        if self.require_current_project_run(project_id, run_id):
            return
        if (self.succession(project_id, run_id) is not None
                or self.active_campaign_run(project_id, run_id) != run_id):
            raise ValueError('CAMPAIGN_ENTRY_REQUIRED: use the configured Campaign entry')

    def verify_project_successor(self, project_id, run_id, record, *, reference=None):
        revision_path=self.root/project_id/'.project'/'revisions'/(run_id+'.json')
        revision=self._project_revision(project_id,self.evidence_reference(revision_path))
        previous=self._project_revision(project_id,revision['previous'])
        reference=reference or self.evidence_reference(self.run_dir(project_id,run_id)/'succession.json')
        if (revision['succession_ref'] != reference or revision['previous'] != record['project_parent']
                or previous['run_id'] != record['parent_execution_run_id']):
            raise StateStoreError('PROJECT_SUCCESSION_SCOPE_MISMATCH')

    def execution_lineage(self, project_id, run_id):
        """Authenticate successor links, returning oldest-to-current run IDs."""
        lineage=[]
        while True:
            if run_id in lineage:
                raise StateStoreError('SUCCESSION_REFERENCE_CYCLE')
            lineage.append(run_id)
            record=self.succession(project_id,run_id)
            if record is None:
                break
            parent=record['parent_execution_run_id']
            reference=self.evidence_reference(self.run_dir(project_id,run_id)/'succession.json')
            if 'project_parent' in record:
                self.verify_project_successor(project_id,run_id,record,reference=reference)
            else:
                reverse=_read_snapshot(self.run_dir(project_id,parent)/'successor_binding.json')
                if reverse != {'successor_ref':reference}:
                    raise StateStoreError('SUCCESSION_BINDING_CHANGED')
                binding=self.read_reference(record['root_goal_ref'])
                if binding['campaign_id']!=record['campaign_id'] or binding['project_id']!=project_id:
                    raise StateStoreError('SUCCESSION_CAMPAIGN_MISMATCH')
            self.verify_reference(record['authorization_ref'])
            for reference in record['inherited_state_refs']:
                self.verify_reference(reference)
            if record.get('event_log_ref'):
                self.verify_reference(record['event_log_ref'])
            for reference in record.get('publication_refs', []):
                self.verify_reference(reference)
            run_id=parent
        return list(reversed(lineage))

    def load_document(self, project_id, run_id, name, default=None):
        """Project a referenced predecessor document plus this run's delta."""
        self._validate_segment(name)
        path = self.run_dir(project_id, run_id) / name
        if path.exists():
            return self._project_document(_read_snapshot(path), set())
        record = self.succession(project_id, run_id)
        ref = (record or {}).get('documents', {}).get(name)
        return self._project_document(self.read_reference(ref), {ref['path']}) if ref else default

    def _project_document(self, value, visited):
        if not isinstance(value, dict) or '__run_overlay__' not in value:
            return value
        reference = value['__run_overlay__']
        if reference['path'] in visited:
            raise StateStoreError('SUCCESSION_REFERENCE_CYCLE')
        base = self._project_document(self.read_reference(reference), visited | {reference['path']})
        return _apply_document_delta(base, value['delta'])

    def save_document(self, project_id, run_id, name, value):
        self._validate_segment(name)
        record = self.succession(project_id, run_id)
        ref = (record or {}).get('documents', {}).get(name)
        if ref:
            base = self._project_document(self.read_reference(ref), {ref['path']})
            value = {'__run_overlay__': ref, 'delta': _document_delta(base, value)}
        self.atomic_json(self.run_dir(project_id, run_id) / name, value)

    def publish_business_json(self, authority, permit_id, name, value, *, operation='PERSISTENT_ARTIFACT_WRITE'):
        """Stage declared business effects; receipt commit alone makes them official."""
        if authority.store is not self:raise ValueError('PERMIT_MISMATCH')
        allowed={'PERSISTENT_ARTIFACT_WRITE','PERSISTENT_LIBRARY_WRITE','KNOWLEDGE_PROMOTION','PROFILE_PROMOTION','PRODUCT_EXPORT'}
        if operation not in allowed:raise ValueError('UNAUTHORIZED_EFFECT')
        directory=authority.staging_dir(permit_id)
        path=(directory/name).resolve()
        if not path.is_relative_to(directory.resolve()):raise ValueError('OUTPUT_BINDING_REJECT')
        authority.perform_effect(permit_id,operation,lambda:self.immutable_json(path,value))
        return path

    def __init__(self, run_root: pathlib.Path | str):
        self.root = pathlib.Path(run_root).resolve()
        self.root.mkdir(parents=True, exist_ok=True)

    @contextmanager
    def exclusive_run(self, project_id, run_id):
        """One state coordinator per run, including across OS processes."""
        path = self.run_dir(project_id, run_id) / 'coordinator.lock'
        with self.exclusive_file(path):
            yield

    def exclusive_file(self, path, *, wait_seconds=0):
        return exclusive_file(self.root, path, wait_seconds=wait_seconds)

    def run_dir(self, project_id: str, run_id: str) -> pathlib.Path:
        self._validate_segment(project_id)
        self._validate_segment(run_id)
        if run_id == '.project':
            raise StateStoreError('PROJECT_METADATA_IS_NOT_A_RUN')
        path = (self.root / project_id / run_id).resolve()
        if self.root != path and self.root not in path.parents:
            raise StateStoreError("run path escapes configured root")
        path.mkdir(parents=True, exist_ok=True)
        return path

    @staticmethod
    def _validate_segment(value: str) -> None:
        if not value or value in {".", ".."} or pathlib.Path(value).name != value or any(sep in value for sep in ("/", "\\", ":", "\x00")) or value.endswith((".", " ")) or pathlib.PureWindowsPath(value).is_reserved():
            raise StateStoreError("invalid state identity path segment")

    def atomic_json(self, path: pathlib.Path, value: Mapping[str, Any]) -> None:
        path = pathlib.Path(path)
        try:
            path.resolve().relative_to(self.root)
        except ValueError as exc:
            raise StateStoreError("state write path escapes configured root") from exc
        if path.is_symlink():
            raise StateStoreError("state write target must not be a symlink")
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, temporary = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
                json.dump(value, handle, indent=2, sort_keys=True, ensure_ascii=False)
                handle.write("\n")
                handle.flush()
                os.fsync(handle.fileno())
            # Windows readers can briefly deny delete-sharing while reading an
            # otherwise valid snapshot. Retry only that transient OS condition;
            # retain atomic replacement and never truncate the live authority.
            deadline = time.monotonic() + 2
            while True:
                try:
                    os.replace(temporary, path)
                    break
                except PermissionError as exc:
                    if os.name != 'nt' or getattr(exc,'winerror',None) not in {5,32,33} or time.monotonic() >= deadline:
                        raise
                    time.sleep(.01)
        finally:
            if os.path.exists(temporary):
                os.unlink(temporary)

    def immutable_json(self, path: pathlib.Path, value: Mapping[str, Any]) -> None:
        """Idempotent immutable record with an OS lock, not check-then-overwrite."""
        path = pathlib.Path(path)
        with self.exclusive_file(path.with_name(path.name + '.lock'), wait_seconds=10):
            if path.exists():
                if json.loads(path.read_text(encoding='utf-8')) != value:
                    raise ValueError('conflicting immutable record: ' + path.name)
                return
            self.atomic_json(path, value)

    def immutable_blob(self, path, content):
        path=pathlib.Path(path)
        if not path.resolve().is_relative_to(self.root) or path.is_symlink():
            raise StateStoreError('evidence path escapes state root')
        with self.exclusive_file(path.with_name(path.name+'.lock'),wait_seconds=10):
            if path.exists():
                if path.read_bytes()!=content:raise StateStoreError('conflicting evidence blob')
                return
            path.parent.mkdir(parents=True,exist_ok=True)
            fd,tmp=tempfile.mkstemp(dir=path.parent)
            try:
                with os.fdopen(fd,'wb') as stream:
                    stream.write(content);stream.flush();os.fsync(stream.fileno())
                os.replace(tmp,path)
            finally:
                if os.path.exists(tmp):os.unlink(tmp)

    def save_project(self, value: ProjectState) -> pathlib.Path:
        path = self.run_dir(value.project_id, value.latest_run_id) / "project_state.json"
        self.atomic_json(path, value.as_dict())
        return path

    def save_run(self, value: RunState) -> pathlib.Path:
        path = self.run_dir(value.project_id, value.run_id) / "run_state.json"
        self.atomic_json(path, value.as_dict())
        return path

    def load_run(self, project_id: str, run_id: str) -> RunState:
        path = self.run_dir(project_id, run_id) / "run_state.json"
        try:
            return RunState.from_dict(_read_snapshot(path))
        except (OSError, KeyError, TypeError, ValueError, json.JSONDecodeError) as exc:
            raise StateStoreError(f"cannot load run state: {exc}") from exc

    def save_definition(self, project_id: str, run_id: str, name: str, value: Mapping[str, Any]) -> pathlib.Path:
        if name not in {"capability_tree.json", "execution_dag.json"}:
            raise StateStoreError("unsupported definition name")
        path = self.run_dir(project_id, run_id) / name
        self.atomic_json(path, value)
        return path

    def save_result(self, result: BlockExecutionResult) -> pathlib.Path:
        self._validate_segment(result.node_id)
        self._validate_segment(result.attempt_id)
        run_dir = self.run_dir(result.project_id, result.run_id)
        attempt_path = run_dir / "attempts" / result.node_id / f"{result.attempt_id}.json"
        latest_path = run_dir / "node_results" / f"{result.node_id}.json"
        with self.exclusive_file(run_dir / 'attempts' / result.node_id / 'record.lock', wait_seconds=10):
            if attempt_path.exists():
                raise StateStoreError(f"attempt result already exists: {result.attempt_id}")
            self.atomic_json(attempt_path, result.as_dict())
            previous = _read_snapshot(latest_path) if latest_path.exists() else None
            if previous is None or previous['attempt_id'] < result.attempt_id:
                self.atomic_json(latest_path, result.as_dict())
        return attempt_path

    def save_agent_decision(self, project_id: str, run_id: str, number: int, value: Mapping[str, Any]) -> pathlib.Path:
        if number < 1:
            raise StateStoreError("agent decision number must be positive")
        path = self.run_dir(project_id, run_id) / "agent" / f"decision-{number:02d}.json"
        if path.exists():
            raise StateStoreError(f"agent decision already exists: {number}")
        self.atomic_json(path, value)
        return path

    def save_run_summary(self, project_id: str, run_id: str, value: Mapping[str, Any]) -> pathlib.Path:
        path = self.run_dir(project_id, run_id) / "run_summary.json"
        self.atomic_json(path, value)
        return path

    def load_result(self, project_id: str, run_id: str, node_id: str) -> BlockExecutionResult:
        self._validate_segment(node_id)
        path = self.run_dir(project_id, run_id) / "node_results" / f"{node_id}.json"
        try:
            if path.exists():
                return BlockExecutionResult.from_dict(_read_snapshot(path))
            record = self.succession(project_id, run_id)
            ref = (record or {}).get('results', {}).get(node_id)
            if not ref:
                raise StateStoreError('node result missing')
            result = BlockExecutionResult.from_dict(self.read_reference(ref['attempt']))
            if result.project_id != project_id or result.node_id != node_id or result.run_id != ref['run_id']:
                raise StateStoreError('SUCCESSION_RESULT_SCOPE_MISMATCH')
            return result
        except (OSError, KeyError, TypeError, ValueError, json.JSONDecodeError) as exc:
            raise StateStoreError(f"cannot load node result: {exc}") from exc

    def append_event(self, event: EventRecord) -> pathlib.Path:
        path = self.run_dir(event.project_id, event.run_id) / "events.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        with _EVENT_LOCK, self.exclusive_file(path.with_suffix(".lock"),wait_seconds=10), path.open("a", encoding="utf-8", newline="\n") as handle:
            handle.write(json.dumps(event.as_dict(), sort_keys=True, ensure_ascii=False) + "\n")
            handle.flush()
            os.fsync(handle.fileno())
        return path

    def load_events(self, project_id: str, run_id: str) -> tuple[EventRecord, ...]:
        path = self.run_dir(project_id, run_id) / "events.jsonl"
        if not path.exists():
            # A fresh run legitimately has no events yet; never treat that as
            # a corrupt or missing store.
            return ()
        try:
            with _EVENT_LOCK, self.exclusive_file(path.with_suffix(".lock"),wait_seconds=10):
                return tuple(EventRecord.from_dict(json.loads(line)) for line in path.read_text(encoding="utf-8").splitlines() if line.strip())
        except (OSError, KeyError, TypeError, ValueError, json.JSONDecodeError) as exc:
            raise StateStoreError(f"cannot load event log: {exc}") from exc
