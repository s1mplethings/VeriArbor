"""Shared bounded candidate file actions; Host publication remains separate."""
import pathlib
from typing import Any, Mapping

ALLOWED_ACTIONS = {"read_file", "list_files", "write_file", "patch_file", "run_tests"}
PROTECTED_PARTS = {".git", ".hg", ".svn", ".cgkn-publication.lock"}

# The Worker authors only the actions array and explicit intent. Every other
# envelope field is deterministic mechanical metadata and is program-filled by
# the Host: schema_version, node_id, summary, expected_outputs (derived from
# write/patch paths) and confidence. The model must not regenerate this
# mechanical information or the whole project in one JSON response.
WORKER_ENVELOPE_FIELDS = ("schema_version", "node_id", "summary",
                          "expected_outputs", "confidence", "needs_escalation",
                          "escalation_reason")
WORKER_MODEL_FIELDS = frozenset({"actions", "submit", "local_proposal"})

class ProposalError(ValueError):
    pass


class BoundedFileActions:
    def __init__(self, root: pathlib.Path | str):
        self.root = pathlib.Path(root).resolve()

    def _path(self, value: object) -> pathlib.Path:
        raw = str(value or ".")
        lexical = self.root / raw
        for item in (lexical, *lexical.parents):
            if item == self.root: break
            if item.is_symlink() or getattr(item, 'is_junction', lambda: False)():
                raise PermissionError("linked candidate paths are forbidden")
        candidate = lexical.resolve()
        if candidate != self.root and self.root not in candidate.parents:
            raise PermissionError("path escapes project root")
        relative = candidate.relative_to(self.root)
        if any(part.lower() in PROTECTED_PARTS for part in relative.parts):
            raise PermissionError("protected path rejected")
        return candidate

    def apply(self, action: Mapping[str, Any]) -> dict[str, Any]:
        kind = str(action.get("action", ""))
        allowed_fields = {
            "read_file": {"action", "path"}, "list_files": {"action", "path"},
            "write_file": {"action", "path", "content"}, "patch_file": {"action", "path", "find", "replace"},
        }
        if kind not in ALLOWED_ACTIONS or set(action) != allowed_fields.get(kind):
            raise ProposalError(f"invalid or over-broad worker action: {kind}")
        path = self._path(action["path"])
        if kind == "read_file":
            import hashlib
            raw = path.read_bytes()
            content = raw.decode('utf-8').replace('\r\n', '\n').replace('\r', '\n')
            return {"action": kind, "path": str(path.relative_to(self.root)).replace("\\", "/"),
                    "content": content, "sha256": hashlib.sha256(raw).hexdigest(),
                    "content_sha256": hashlib.sha256(content.encode('utf-8')).hexdigest()}
        if kind == "list_files":
            return {"action": kind, "files": sorted(str(item.relative_to(self.root)).replace("\\", "/") for item in path.rglob("*") if item.is_file())}
        path.parent.mkdir(parents=True, exist_ok=True)
        if kind == "write_file":
            content = action["content"]
            if isinstance(content, list):
                content = "\n".join(str(line) for line in content)
            else:
                content = str(content)
        else:
            before = path.read_text(encoding="utf-8")
            find = str(action["find"])
            if not find or before.count(find) != 1:
                raise ProposalError("patch find text must occur exactly once")
            content = before.replace(find, str(action["replace"]), 1)
        path.write_text(content, encoding="utf-8")
        return {"action": kind, "path": str(path.relative_to(self.root)).replace("\\", "/"), "bytes": len(content.encode("utf-8"))}




WORKER_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["actions"],
    "properties": {
        "schema_version": {"const": "1.0"}, "node_id": {"type": "string"}, "summary": {"type": "string"},
        "actions": {"type": "array", "items": {"oneOf": [
            {"type":"object","additionalProperties":False,"required":["action","path"],"properties":{"action":{"const":"run_tests"},"path":{"type":"string","description":"Relative candidate test file or directory; no options or commands"}}},
            {"type": "object", "additionalProperties": False, "required": ["action", "path"], "properties": {"action": {"const": "read_file"}, "path": {"type": "string"}}},
            {"type": "object", "additionalProperties": False, "required": ["action", "path"], "properties": {"action": {"const": "list_files"}, "path": {"type": "string"}}},
            {"type": "object", "additionalProperties": False, "required": ["action", "path", "content"], "properties": {"action": {"const": "write_file"}, "path": {"type": "string"}, "content": {"oneOf": [{"type": "string"}, {"type": "array", "items": {"type": "string"}, "description": "Lines joined with newline by the Host; use this for multi-line text to avoid embedding control characters in a single JSON string"}]}}},
            {"type": "object", "additionalProperties": False, "required": ["action", "path", "find", "replace"], "properties": {"action": {"const": "patch_file"}, "path": {"type": "string"}, "find": {"type": "string"}, "replace": {"type": "string"}}},
        ]}}, "expected_outputs": {"type": "array", "items": {"type": "string"}},
        "confidence": {"type": "number", "minimum": 0, "maximum": 1}, "needs_escalation": {"type": "boolean"}, "escalation_reason": {"type": "string"},
        "submit": {"type": "boolean", "description": "Explicit final submission intent. It may accompany the last action batch; it never bypasses candidate or deliverable checks."},
        "local_proposal": {"type":"object", "properties":{"request":{"type":"object","additionalProperties":False,"properties":{"write_paths":{"type":"array","uniqueItems":True,"items":{"type":"string"}},"max_output_tokens":{"type":"integer","minimum":0}}}}, "description":"Optional concise result, method/dependencies, read/write/effect scope, resource estimate with units and uncertainty. Estimates are advisory. Optional request={write_paths:[relative files],max_output_tokens:positive integer} asks the Host for a new allocation before any actions in this response are applied. No declaration grants permission by itself."},
    },
}


def scoped_worker_schema(contract, node_id):
    """Public write choices derive from the same admitted target_scope as execution."""
    from copy import deepcopy
    schema=deepcopy(WORKER_SCHEMA)
    # node_id is program-filled, never authored by the model. Only the action
    # branches are advertised; the model returns `actions` (and optional intent).
    schema['properties']['node_id']={'type':'string','description':'Host-filled node identity; do not emit'}
    if 'local_process' not in contract.get('effect_domains',()):
        schema['properties']['actions']['items']['oneOf']=[b for b in schema['properties']['actions']['items']['oneOf'] if b['properties']['action']['const']!='run_tests']
    paths=sorted({str(pathlib.PurePosixPath(p.replace('\\','/'))) for p in contract['target_scope']})
    for branch in schema['properties']['actions']['items']['oneOf']:
        if branch['properties']['action']['const'] in {'write_file','patch_file'}:
            # The public write schema must constrain the path to the admitted
            # target_scope (matching writable_path at execution). Without
            # component_roots only exact targets are legal; with them, files
            # beneath those roots are also legal. A new path requires
            # local_proposal.request and Host re-admission.
            branch['properties']['path'] = (
                {'type': 'string',
                 'description': 'An exact target or a file beneath admitted component_roots; no links or protected paths. A new path requires local_proposal.request and Host re-admission.'}
                if contract.get('component_roots')
                else {'enum': paths,
                      'description': 'Exact admitted target path only. A new path requires local_proposal.request and Host re-admission.'}
            )
    return schema


def validate_worker_proposal(value: Mapping[str, Any], node_id: str) -> dict[str, Any]:
    if not isinstance(value, Mapping):
        raise ProposalError("worker proposal must be an object")
    allowed = {"schema_version", "node_id", "summary", "actions", "expected_outputs",
               "confidence", "needs_escalation", "escalation_reason", "submit", "local_proposal"}
    if set(value) - allowed:
        raise ProposalError("worker proposal has invalid envelope")
    if "actions" not in value:
        raise ProposalError("worker proposal requires an actions array")
    if "schema_version" in value and value["schema_version"] != "1.0":
        raise ProposalError("worker proposal schema_version is invalid")
    if "node_id" in value and value["node_id"] != node_id:
        raise ProposalError("worker proposal node_id mismatch")
    if "submit" in value and type(value["submit"]) is not bool:
        raise ProposalError("worker submit intent is invalid")
    if "local_proposal" in value and not isinstance(value["local_proposal"], dict):
        raise ProposalError("local proposal must be a concise object")
    actions = value.get("actions")
    if not isinstance(actions, list):
        raise ProposalError("worker proposal actions must be an array")
    if "expected_outputs" in value and not isinstance(value["expected_outputs"], list):
        raise ProposalError("worker proposal expected_outputs must be an array")
    confidence = value.get("confidence", 0.5)
    if not isinstance(confidence, (int, float)) or isinstance(confidence, bool) or not 0 <= confidence <= 1:
        raise ProposalError("worker confidence is invalid")
    needs_escalation = bool(value.get("needs_escalation", False))
    escalation_reason = str(value.get("escalation_reason") or "")
    if value.get("submit") and needs_escalation:
        raise ProposalError("submission cannot be an escalation")
    if needs_escalation and actions:
        raise ProposalError("escalation proposal cannot contain actions")
    seen_test=False
    for action in actions:
        if not isinstance(action, dict) or action.get("action") not in ALLOWED_ACTIONS:
            raise ProposalError("worker proposal contains a forbidden action")
        if seen_test and action['action']!='run_tests':raise ProposalError('file actions must precede local test observations in a batch')
        seen_test=seen_test or action['action']=='run_tests'
        fields = {"run_tests": {"action", "path"}, "read_file": {"action", "path"}, "list_files": {"action", "path"}, "write_file": {"action", "path", "content"}, "patch_file": {"action", "path", "find", "replace"}}
        if set(action) != fields[action["action"]]:
            raise ProposalError("worker action fields are invalid; no actions applied")
        for key, item in action.items():
            if key == "content" and action["action"] == "write_file":
                if not isinstance(item, str) and not (isinstance(item, list) and all(isinstance(x, str) for x in item)):
                    raise ProposalError("worker write_file content must be a string or an array of lines")
            elif not isinstance(item, str):
                raise ProposalError("worker action fields are invalid; no actions applied")
    # Deterministic envelope metadata is program-filled. The model authors only
    # actions and explicit intent; it never regenerates mechanical information.
    result = dict(value)
    result["schema_version"] = "1.0"
    result["node_id"] = node_id
    result.setdefault("summary", "worker proposal")
    result.setdefault("confidence", 0.5)
    result["needs_escalation"] = needs_escalation
    result["escalation_reason"] = escalation_reason
    result.setdefault("expected_outputs", sorted({a["path"] for a in actions
        if a["action"] in {"write_file", "patch_file"}}))
    return result





def _write_name(name):
    p = pathlib.PurePosixPath(name)
    if p.is_absolute() or '..' in p.parts or any(x in name for x in ('\\', ':')):
        return None
    if any(part.startswith('.') or part in {'__pycache__', 'inputs'} for part in p.parts):
        return None
    normalized = p.as_posix()
    return normalized.casefold() if __import__('os').name == 'nt' else normalized


def writable_path(contract, name):
    """One admission-derived rule for candidate writes and publication."""
    value = _write_name(name)
    if value is None:return False
    return value in {_write_name(p) for p in contract['target_scope']} or any(
        value.startswith(_write_name(root).rstrip('/') + '/')
        for root in contract.get('component_roots', ()) if _write_name(root) is not None)


def write_scopes_overlap(left, right):
    """Intersection of actual file grants, including all component-root descendants."""
    return (any(writable_path(left, p) for p in right['target_scope'])
            or any(writable_path(right, p) for p in left['target_scope'])
            or any(writable_path(left, root.rstrip('/')+'/scope-probe') for root in right.get('component_roots', ()))
            or any(writable_path(right, root.rstrip('/')+'/scope-probe') for root in left.get('component_roots', ())))


def candidate_files(root, contract):
    actions = BoundedFileActions(root)
    names = set(contract['target_scope'])
    limit = contract.get('max_candidate_files', 128)
    for directory in contract.get('component_roots', ()):
        path = actions._path(directory)
        for item in path.rglob('*'):
            name = item.relative_to(actions.root).as_posix()
            actions._path(name)
            if item.is_file() and writable_path(contract, name): names.add(name)
            if len(names) > limit:
                raise PermissionError(f'candidate file bound exceeded at inventory: observed at least {len(names)}, limit {limit}')
    if len(names) > limit:
        raise PermissionError(f'candidate file bound exceeded at inventory: observed {len(names)}, limit {limit}')
    return sorted(names)


def relative_files(values):
    if not isinstance(values,list) or len(values)>16:raise ValueError('bounded explicit file paths required')
    for name in values:
        p=pathlib.Path(name)
        if not isinstance(name,str) or not name or p.is_absolute() or '..' in p.parts or ':' in name or name.startswith(('.','inputs/')):
            raise ValueError('path outside candidate write scope')
    return values
