from hashlib import sha256

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from cgkn.runtime.acceptance import open_goal_acceptance
from cgkn.state.project_evidence import record_agent_work
from cgkn.state.store import FileRunStore


@pytest.mark.parametrize("author", ["worm", "capability", "sunshine"])
@pytest.mark.parametrize("observed", [False, True])
def test_role_feedback_is_advisory_and_keeps_its_author(tmp_path, author, observed):
    store = FileRunStore(tmp_path / "store")
    workspace = tmp_path.resolve()
    keys = {role: Ed25519PrivateKey.generate() for role in ("sunshine", "capability", "worm")}
    public = {role: key.public_key().public_bytes_raw().hex() for role, key in keys.items()}

    def record(body, role=None):
        signer = (role, keys[role].sign) if role else None
        return record_agent_work(store, "project", "initial", workspace, body, role_signer=signer)

    goal = {"kind": "goal", "id": "delivery", "summary": "Deliver usable result",
            "parent": "root", "status": "open"}
    inherited = record(goal)
    policy = store.bind_project_roles("project", public)
    assert policy["inherited_head"] == inherited
    with pytest.raises(ValueError, match="PROJECT_ROLE_WRITE_DENIED"):
        record(goal)
    with pytest.raises(ValueError, match="PROJECT_ROLE_WRITE_DENIED"):
        record(goal, "capability")
    with pytest.raises(ValueError, match="PROJECT_ROLE_WRITE_DENIED"):
        record(goal, "worm")
    authored = record({**goal, "base_ref": inherited}, "sunshine")
    assert authored != inherited
    assert authored == record({**goal, "base_ref": inherited}, "sunshine")
    formal = open_goal_acceptance(store, "project", "initial",
                                  {"required-part": {"must": True, "description": "Include the required part"}}, {})
    before = formal.view()
    assert before["complete"] is False
    evidence = workspace / "observation.txt"
    evidence.write_bytes(b"Required part is absent from the actual generated output")
    feedback = {"kind": "feedback", "id": "missing-part", "summary": "Required part missing",
                "goal_refs": ["delivery"], "status": "open", "decision_relevant": True}
    if observed:
        feedback["observation"] = {"kind": "observed", "evidence": [
            {"path": evidence.name, "sha256": sha256(evidence.read_bytes()).hexdigest()}]}
    ref = record(feedback, author)
    other = next(role for role in keys if role != author)
    with pytest.raises(ValueError, match="PROJECT_ROLE_FEEDBACK_OWNED"):
        record({**feedback, "status": "done", "base_ref": ref}, other)
    record({"kind": "feedback", "id": feedback["id"], "summary": "Wording update",
            "base_ref": ref}, author)
    record({**goal, "status": "done", "base_ref": authored}, "sunshine")
    records = store.project_records("project")
    assert [entry["value"].get("role_proof", {}).get("role") for entry in records] == [
        None, "sunshine", author, author, "sunshine"
    ]
    assert all(not entry["value"]["payload"]["work"]["acceptance_authority"] for entry in records)
    assert records[-1]["value"]["payload"]["work"]["status"] == "done"
    assert formal.view() == before

    # Timestamp bytes are part of the inherited reference. Restore the exact legacy
    # prefix into a clean store before provisioning its existing public binding.
    legacy = FileRunStore(tmp_path / "legacy")
    legacy.restore_project_metadata("project", {"kind": "ProjectEvidenceArchive", "version": 1,
                                                "project_id": "project", "records": records[:1]})
    assert legacy.bind_project_roles("project", public) == policy
    legacy.restore_project_metadata("project", store.export_project_metadata("project"))
    assert legacy.project_records("project") == records

    forged = {"kind": "PROJECT_WORK", "work": {"kind": "goal", "id": "delivery", "status": "done",
              "source": "PROJECT_AGENT", "acceptance_authority": True}}
    with pytest.raises(ValueError, match="PROJECT_ROLE_WRITE_DENIED"):
        legacy.append_project_record("project", "self-accept", forged,
                                     role_signer=("sunshine", keys["sunshine"].sign))


def test_direct_append_and_restore_check_role_proofs(tmp_path):
    source = FileRunStore(tmp_path / "source")
    destination = FileRunStore(tmp_path / "destination")
    keys = {role: Ed25519PrivateKey.generate() for role in ("sunshine", "capability", "worm")}
    public = {role: key.public_key().public_bytes_raw().hex() for role, key in keys.items()}
    source.bind_project_roles("p", public)
    payload = {"kind": "PROJECT_WORK", "work": {"kind": "feedback", "source": "PROJECT_AGENT",
                "acceptance_authority": False, "id": "example"}}
    with pytest.raises(ValueError, match="PROJECT_ROLE_WRITE_DENIED"):
        source.append_project_record("p", "own", payload)
    with pytest.raises(ValueError, match="PROJECT_ROLE_SIGNATURE_INVALID"):
        source.append_project_record("p", "own", payload,
                                     role_signer=("worm", keys["sunshine"].sign))
    signed = source.append_project_record("p", "own", payload, role_signer=("worm", keys["worm"].sign))
    with pytest.raises(ValueError, match="PROJECT_ROLE_WRITE_DENIED"):
        source.append_project_record("p", "own", payload)
    archive = source.export_project_metadata("p")
    destination.bind_project_roles("p", public)
    destination.restore_project_metadata("p", archive)
    assert destination.project_records("p")[0]["reference"] == signed
    unbound = FileRunStore(tmp_path / "unbound")
    with pytest.raises(Exception, match="PROJECT_ROLE_AUTHORITY_REQUIRED"):
        unbound.restore_project_metadata("p", archive)


def test_test_objective_uses_goal_role_and_preserves_ordinary_status(tmp_path):
    from cgkn.state.project_evidence import current_project_record

    store = FileRunStore(tmp_path / "store")
    keys = {name: Ed25519PrivateKey.generate() for name in ("sunshine", "capability", "worm")}
    store.bind_project_roles("p", {name: key.public_key().public_bytes_raw().hex()
                                   for name, key in keys.items()})

    def record(body, role):
        return record_agent_work(store, "p", "initial", tmp_path, body,
                                 role_signer=(role, keys[role].sign))

    spec = {"behavior": "Track the same item", "conditions": "Before and after occlusion",
            "supports": "Continuity supported by observable evidence",
            "refutes": "Unverified identity claimed as certain"}
    goal = {"kind": "goal", "id": "identity", "summary": "Maintain verifiable identity",
            "parent": "root", "test_objective": spec}
    for role in ("capability", "worm"):
        with pytest.raises(ValueError, match="PROJECT_ROLE_WRITE_DENIED"):
            record(goal, role)
    ref = record(goal, "sunshine")
    update = {"kind": "goal", "id": "identity", "summary": goal["summary"], "status": "blocked"}
    current = record(update, "sunshine")
    with pytest.raises(ValueError, match="PROJECT_STRUCTURE_BASE_REQUIRED"):
        record({**goal, "test_objective": {**spec, "supports": "Different evidence"}}, "sunshine")
    next_ref = record({**goal, "test_objective": {**spec, "supports": "Different evidence"},
                       "base_ref": current}, "sunshine")
    assert ref != next_ref
    records = store.project_records("p")
    projected = current_project_record({}, records[0]["value"]["payload"]["work"], ref)
    projected = current_project_record(projected, records[1]["value"]["payload"]["work"], current)
    assert projected["test_objective"] == spec
    assert projected["status"] == "blocked"
    with pytest.raises(ValueError, match="PROJECT_TEST_OBJECTIVE_INVALID"):
        record({**goal, "test_objective": {**spec, "score": "pass"}}, "sunshine")
