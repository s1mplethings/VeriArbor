"""Serializable generic inputs; no host imports or concrete persistence.

This module is the dependency floor of the library: the shared immutable-record
primitives and the evidence-scope validation live here so that boundary types
(Port) and governance/authority records do not have to reach up into higher
policy modules. Nothing in this module imports another veriarbor module.
"""
from dataclasses import asdict, dataclass, field, fields
from enum import StrEnum
from hashlib import sha256
from datetime import datetime, timezone
from collections.abc import Mapping
import json


def stable_hash(value):
    raw = value if isinstance(value, bytes) else json.dumps(
        value, sort_keys=True, ensure_ascii=False, separators=(',', ':'), allow_nan=False).encode()
    return sha256(raw).hexdigest()


def utc_now():
    return datetime.now(timezone.utc).isoformat()


class FrozenDict(dict):
    def _blocked(self, *a, **kw):
        raise TypeError('immutable authority data')
    __setitem__ = __delitem__ = clear = pop = popitem = setdefault = update = __ior__ = _blocked
    def __deepcopy__(self, memo):
        return self


def freeze(value):
    if isinstance(value, Mapping):
        return FrozenDict({k: freeze(v) for k, v in value.items()})
    if isinstance(value, (list, tuple)):
        return tuple(freeze(v) for v in value)
    return value


class ImmutableRecord:
    """Frozen-dataclass base for authority/evidence records, not an own store."""
    def __post_init__(self):
        for f in fields(self):
            object.__setattr__(self, f.name, freeze(getattr(self, f.name)))
    def as_dict(self):
        return asdict(self)


class NodeKind(StrEnum):
    OBLIGATION_AND = 'OBLIGATION_AND'
    STRATEGY_OR = 'STRATEGY_OR'
    EXECUTION_LEAF = 'EXECUTION_LEAF'
    CERTIFICATE_REF = 'CERTIFICATE_REF'
    NOGOOD_REF = 'NOGOOD_REF'


class Status(StrEnum):
    UNPROVEN = 'UNPROVEN'
    VERIFIED = 'VERIFIED'
    FAILED = 'FAILED'
    BLOCKED = 'BLOCKED'
    UNKNOWN = 'UNKNOWN'


@dataclass(frozen=True)
class Node:
    id: str
    kind: NodeKind
    children: tuple[str, ...] = ()
    dependencies: tuple[str, ...] = ()
    required: bool = True
    required_handoffs: tuple[str, ...] = ()

    def __post_init__(self):
        object.__setattr__(self, 'kind', NodeKind(self.kind))
        object.__setattr__(self, 'children', tuple(self.children))
        object.__setattr__(self, 'dependencies', tuple(self.dependencies))
        object.__setattr__(self, 'required_handoffs', tuple(self.required_handoffs))
        if not self.id or self.id in self.children or self.id in self.dependencies:
            raise ValueError('invalid node identity or self-reference')
        if len(set(self.children)) != len(self.children):
            raise ValueError('duplicate child')


@dataclass(frozen=True)
class Evidence:
    """Host-qualified receipt binding. The library cannot authenticate receipts."""
    verdict: str
    object_versions: dict[str, str]
    checker_versions: dict[str, str]
    evidence_refs: tuple[str, ...]
    qualified: bool = False
    source_type: str = ''
    confidence: float | None = None
    scope: dict[str, str] = field(default_factory=dict)
    usable_for: tuple[str, ...] = ()
    forbidden_for: tuple[str, ...] = ()
    producer: str = ''
    producer_version: str = ''
    context: dict[str, str] = field(default_factory=dict)

    def current(self, objects, checkers):
        return (self.qualified and bool(self.evidence_refs) and bool(self.object_versions)
                and bool(self.checker_versions)
                and all(objects.get(k) == v and bool(v) for k, v in self.object_versions.items())
                and all(checkers.get(k) == v and bool(v) for k, v in self.checker_versions.items()))


def validate_evidence(evidence, *, consumer, required_scope=None, required_context=None,
                      required_metadata=(), required_context_hash=None):
    """Evidence-scope validation shared by Port policy and capability gates.

    An allow-list is restrictive when present; an explicit deny always wins.
    This is a pure function over the Evidence type, so it lives beside it rather
    than in a gate or boundary module.
    """
    if consumer in evidence.forbidden_for or (evidence.usable_for and consumer not in evidence.usable_for):
        return 'PORT_EVIDENCE_SCOPE_REJECT'
    if any(not getattr(evidence, key, None) for key in required_metadata):
        return 'PORT_EVIDENCE_SCOPE_REJECT'
    if any(evidence.scope.get(k) != v for k, v in (required_scope or {}).items()):
        return 'PORT_EVIDENCE_SCOPE_REJECT'
    if required_context_hash is not None and evidence.context.get('artifact_hash') != required_context_hash:
        return 'CONTEXT_BINDING_REJECT'
    if any(evidence.context.get(k) != v for k, v in (required_context or {}).items()):
        return 'CONTEXT_BINDING_REJECT'
    return 'VALID'


@dataclass(frozen=True)
class Event:
    node_id: str
    event_type: str
    evidence_refs: tuple[str, ...] = ()
    payload: dict = field(default_factory=dict)

    def as_dict(self):
        return asdict(self)

    @property
    def fingerprint(self):
        return stable_hash(self.as_dict())


@dataclass(frozen=True)
class Receipt:
    node_id: str
    operation: str
    payload_hash: str
    evidence_refs: tuple[str, ...]
    provenance_refs: tuple[str, ...]

    def as_dict(self):
        return asdict(self)

    @property
    def fingerprint(self):
        return stable_hash(self.as_dict())
