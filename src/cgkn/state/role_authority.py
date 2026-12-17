"""Project-local role verification for a Host that holds signing keys separately."""

import json

ROLE_KINDS = {"sunshine": {"goal", "feedback"}, "capability": {"capability", "skill", "work", "feedback"},
              "worm": {"feedback"}}

_TEST_FIELDS = {"behavior", "conditions", "supports", "refutes"}


def validate_test_objective(work):
    if "test_objective" not in work:
        return
    objective = work["test_objective"]
    if (work.get("kind") != "goal" or work.get("id") == "root"
            or not isinstance(objective, dict) or set(objective) != _TEST_FIELDS
            or any(not isinstance(value, str) or not value.strip() or len(value) > 1200
                   for value in objective.values())):
        raise ValueError("PROJECT_TEST_OBJECTIVE_INVALID")


def _wire(project_id, policy, request_id, payload, role):
    value = ["VeriArborProjectRole/1", project_id, policy, request_id, payload, role]
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
                      allow_nan=False).encode("utf-8")


def role_proof(project_id, policy, request_id, payload, role, sign):
    """Build a proof using a Host-held Ed25519 signing operation."""
    return {"role": role, "signature": sign(_wire(project_id, policy, request_id, payload, role)).hex()}


def verify_role(project_id, policy, request_id, payload, proof, feedback_owners):
    work = payload.get("work", {})
    kind = work.get("kind")
    if payload.get("kind") != "PROJECT_WORK":
        if proof is not None:
            raise ValueError("PROJECT_ROLE_PROOF_OUTSIDE_ORDINARY_WORK")
        return
    role = proof.get("role") if isinstance(proof, dict) else None
    if (role not in ROLE_KINDS or kind not in ROLE_KINDS[role]
            or set(proof) != {"role", "signature"}
            or work.get("acceptance_authority") is not False
            or work.get("source") != "PROJECT_AGENT"
            or (kind == "goal" and work.get("id") == "root")):
        raise ValueError("PROJECT_ROLE_WRITE_DENIED")
    validate_test_objective(work)
    try:
        from cryptography.exceptions import InvalidSignature
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
    except ImportError as exc:
        raise ValueError("PROJECT_ROLE_VERIFIER_UNAVAILABLE") from exc
    try:
        key = Ed25519PublicKey.from_public_bytes(bytes.fromhex(policy["keys"][role]))
        key.verify(bytes.fromhex(proof["signature"]), _wire(project_id, policy, request_id, payload, role))
    except (InvalidSignature, TypeError, ValueError) as exc:
        raise ValueError("PROJECT_ROLE_SIGNATURE_INVALID") from exc
    if kind == "feedback":
        owner = feedback_owners.get(work["id"])
        if owner is not None and owner != role:
            raise ValueError("PROJECT_ROLE_FEEDBACK_OWNED")


def index_feedback_owner(index, payload, proof):
    work = payload.get("work", {})
    if proof is not None and payload["kind"] == "PROJECT_WORK" and work.get("kind") == "feedback":
        index[work["id"]] = proof["role"]


def role_key_map(keys):
    if (not isinstance(keys, dict) or set(keys) != set(ROLE_KINDS)
            or any(not isinstance(key, str) for key in keys.values())):
        raise ValueError("PROJECT_ROLE_KEYS_INVALID")
    canonical = {role: bytes.fromhex(key).hex() for role, key in keys.items()}
    if any(len(key) != 64 for key in canonical.values()) or len(set(canonical.values())) != 3:
        raise ValueError("PROJECT_ROLE_KEYS_INVALID")
    return canonical

