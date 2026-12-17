import json
from threading import Thread
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from cgkn.application.preference_surface import make_server
from cgkn.application.role_inbox import project_role_inbox, role_observation, role_wake
from cgkn.state.project_evidence import initialize, projection, record_agent_work, submit
from cgkn.state.store import FileRunStore


QUESTION = {
    "kind": "authorization",
    "prompt": "May this project use a different isolated host?",
    "decision_impact": "The current host cannot preserve enough free memory to complete the experiment.",
    "options": [
        {"label": "Keep current host", "consequence": "Continue only the checks that fit available memory."},
        {"label": "Use another host", "consequence": "The user will need to provide another approved machine."},
    ],
    "recommendation": "Use another host",
}


@pytest.fixture
def established_project(tmp_path):
    store = FileRunStore(tmp_path / "state")
    keys = {role: Ed25519PrivateKey.generate() for role in ("sunshine", "capability", "worm")}

    def record(body, role=None):
        signer = (role, keys[role].sign) if role else None
        return record_agent_work(store, "p", "r", tmp_path, body, role_signer=signer)

    for key in ("delivery", "outside"):
        record({"kind": "goal", "id": key, "summary": key, "parent": "root"})
    record({"kind": "work", "id": "active", "goal_refs": ["delivery"]})
    store.bind_project_roles("p", {role: key.public_key().public_bytes_raw().hex()
                                   for role, key in keys.items()})
    inherited = store.project_records("p")
    initialize(store, "p", "Deliver a reliable result", authority_id="test-operator")
    assert store.project_records("p")[:len(inherited)] == inherited
    initialize(store, "p", authority_id="foreign")
    assert projection(store, "p")["authority"]["id"] == "test-operator"
    return store, record


def feedback(record_id, question=QUESTION):
    return {"kind": "feedback", "id": record_id, "summary": "A decision is needed",
            "goal_refs": ["delivery"], "question": question}


def submission(view, question, request_id, answer="Keep current host", **extra):
    return {"request_id": request_id, "field_id": question["field_id"], "answer": answer,
            "question_ref": question["ref"], "surface_revision": view["revision"], **extra}


def test_signed_question_through_authenticated_http_and_exact_role_wake(established_project):
    store, record = established_project
    first = record(feedback("memory"), "capability")
    record(feedback("memory-independent", {**QUESTION, "recommendation": "Keep current host"}), "worm")
    view = projection(store, "p")
    question, = view["role_questions"]
    assert question["author"] == "capability"
    assert question["ref"] == first
    assert [origin["author"] for origin in question["origins"]] == ["capability", "worm"]
    assert view["status"] == "Needs Input"
    payload = submission(view, question, "first")
    with pytest.raises(ValueError, match="AUTHORITY_MISMATCH"):
        submit(store, "p", payload, authority={"id": "invented", "role": "OPERATOR"})

    token = "operator-token-established-only-for-tests"
    server = make_server(store, {"p": token})
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    address = f"http://127.0.0.1:{server.server_port}/projects/p/preferences"
    try:
        body = json.dumps(payload).encode()
        unauthorized = Request(address + "/evidence", data=body, headers={"Content-Type": "application/json"})
        with pytest.raises(HTTPError) as denied:
            urlopen(unauthorized, timeout=3)
        assert denied.value.code == 403
        assert projection(store, "p")["role_questions"][0]["response"] is None
        authenticated = {"Authorization": "Bearer " + token}
        with urlopen(Request(address + "/state", headers=authenticated), timeout=3) as response:
            assert json.load(response)["role_questions"][0]["ref"] == first
        request = Request(address + "/evidence", data=body,
                          headers={**authenticated, "Content-Type": "application/json"})
        with urlopen(request, timeout=3) as response:
            answer_ref = json.load(response)["evidence_ref"]
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)

    def inbox(role, target):
        return project_role_inbox(store.project_records("p"), project_id="p", role=role, targets=(target,))

    who = inbox("sunshine", "work:active")
    key, = [key for key in who["messages"] if key.startswith("answer:")]
    answer = who["messages"][key]
    assert answer["ref"] == answer_ref
    assert answer["question_ref"] == first
    assert answer["authority"]["id"] == "test-operator"
    assert answer["source_kind"] == "HUMAN_EXPLICIT"
    assert key not in inbox("sunshine", "goal:outside")["messages"]
    assert key in inbox("capability", "goal:outside")["messages"]
    observed = role_observation(who, observed_refs={subject: row["ref"] for subject, row in who["messages"].items()})
    assert role_wake(inbox("sunshine", "work:active"), observed) == {}

    assert submit(store, "p", payload, authority=view["authority"]) == answer_ref
    with pytest.raises(ValueError, match="ROLE_QUESTION_ANSWER_CHANGED"):
        submit(store, "p", submission(view, question, "stale"), authority=view["authority"])
    replaced = submit(store, "p", submission(view, question, "edit", "Use another host", supersedes=answer_ref),
                      authority=view["authority"])
    update = role_wake(inbox("sunshine", "work:active"), observed)
    assert set(update) == {key}
    assert update[key]["ref"] == replaced
    assert update[key]["answer"] == "Use another host"
    revoked = submit(store, "p", submission(view, question, "withdraw", supersedes=replaced, retract=True),
                     authority=view["authority"])
    assert inbox("sunshine", "work:active")["messages"][key]["ref"] == revoked
    assert inbox("sunshine", "work:active")["messages"][key]["status"] == "RETRACTED"


def test_questions_require_signed_relevant_decisions_and_bind_exact_revision(established_project):
    store, record = established_project
    with pytest.raises(ValueError, match="SIGNED_FEEDBACK"):
        record(feedback("unsigned"))
    with pytest.raises(ValueError, match="DECISION_REQUIRED"):
        record(feedback("minor", {**QUESTION, "kind": "implementation_detail"}), "capability")
    with pytest.raises(ValueError, match="PROJECT_SCOPE"):
        record({**feedback("none"), "goal_refs": []}, "capability")
    with pytest.raises(ValueError, match="OPTIONS_INVALID"):
        record(feedback("option", {**QUESTION, "options": QUESTION["options"][:1]}), "capability")
    first = record(feedback("one"), "capability")
    view = projection(store, "p")
    question, = view["role_questions"]
    payload = submission(view, question, "wrong-scope", scope={"kind": "GLOBAL"})
    with pytest.raises(ValueError, match="SCOPE_IS_BOUND"):
        submit(store, "p", payload, authority=view["authority"])
    updated = {**QUESTION, "decision_impact": "The isolated host has a new limitation."}
    record({**feedback("one", updated), "base_ref": first}, "capability")
    with pytest.raises(ValueError, match="VERSION_CHANGED"):
        submit(store, "p", submission(view, question, "old"), authority=view["authority"])
    new_question, = projection(store, "p")["role_questions"]
    assert new_question["ref"] != first


def test_late_initialization_does_not_rewrite_a_prior_goal(tmp_path):
    store = FileRunStore(tmp_path / "store")
    record = store.append_project_record("p", "prior", {"kind": "AGENT", "goal": "Current project goal"})
    prior_goal = projection(store, "p")["goal_identity"]
    initialize(store, "p", goal="Original settings", authority_id="operator")
    state = projection(store, "p")
    assert state["goal"] == "Current project goal"
    assert state["goal_identity"] == prior_goal
    assert state["authority"]["id"] == "operator"
    assert store.project_records("p")[0]["reference"] == record
