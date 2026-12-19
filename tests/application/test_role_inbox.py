import json

import pytest

from cgkn.application.role_inbox import project_role_inbox, role_observation, role_wake
from cgkn.state.store import FileRunStore


def _record(store, request, kind, key, **fields):
    return store.append_project_record("fixture", request, {
        "kind": "PROJECT_WORK", "work": {"kind": kind, "id": key, **fields},
    })


def _inbox(store, role="worm"):
    return project_role_inbox(store.project_records("fixture"), project_id="fixture",
                              role=role, targets=("capability:extract",))


def test_exact_ack_survives_store_reopen_and_unrelated_records(tmp_path):
    store = FileRunStore(tmp_path / "store")
    _record(store, "first", "capability", "extract", summary="Read original frames", revision="a")
    _record(store, "review", "feedback", "review", capability_refs=["extract"],
            summary="Test against actual artifacts", observation={"internal": "irrelevant"})
    first = _inbox(store)
    assert set(role_wake(first)) == {"capability:extract", "feedback:review"}
    assert "observation" not in first["messages"]["feedback:review"]
    selected = {"capability:extract": first["messages"]["capability:extract"]["ref"]}
    receipt = role_observation(first, observed_refs=selected)

    path = tmp_path / "seen.json"
    path.write_text(json.dumps(receipt), encoding="utf8")
    _record(store, "outside", "capability", "unrelated", summary="Investigate separate work")
    reopened = FileRunStore(tmp_path / "store")
    restored = json.loads(path.read_bytes())
    assert _inbox(reopened) == first
    assert set(role_wake(_inbox(reopened), restored)) == {"feedback:review"}

    _record(reopened, "replacement", "capability", "extract", revision="b")
    latest = _inbox(reopened)
    assert set(role_wake(latest, restored)) == {"capability:extract", "feedback:review"}
    with pytest.raises(ValueError, match="exact pending"):
        role_observation(latest, observed_refs=selected, previous=restored)
    exact = {key: row["ref"] for key, row in latest["messages"].items()}
    updated = role_observation(latest, observed_refs=exact, previous=restored)
    assert not role_wake(latest, updated)
    with pytest.raises(ValueError, match="this project and role"):
        role_wake(_inbox(reopened, "sunshine"), updated)


def test_role_inbox_omits_same_role_commit_and_other_targets():
    def row(key, goal, author):
        return {"reference": {"sha256": key}, "value": {
            "project_id": "fixture", "role_proof": {"role": author},
            "payload": {"kind": "PROJECT_WORK",
                        "work": {"kind": "feedback", "id": key, "goal_refs": [goal], "summary": key}},
        }}

    events = [row("same", "root", "worm"), row("different", "root", "sunshine"),
              row("unrelated", "other", "capability")]
    inbox = project_role_inbox(events, project_id="fixture", role="worm", targets=("goal:root",))
    assert list(inbox["messages"]) == ["feedback:different"]
    assert inbox["messages"]["feedback:different"]["from_role"] == "sunshine"
    with pytest.raises(ValueError, match="another project"):
        project_role_inbox(events, project_id="another", role="worm", targets=("goal:root",))
    with pytest.raises(ValueError, match="valid targets"):
        project_role_inbox(events, project_id="fixture", role="worm", targets=())


@pytest.mark.parametrize("target_kind", ["capability", "implementation"])
def test_capability_bytes_wake_and_restore_without_record_revision(tmp_path, target_kind):
    from hashlib import sha256

    store = FileRunStore(tmp_path / "store")
    asset = tmp_path / "port.py"
    asset.write_bytes(b"first")
    _record(store, "bound", "capability", "extract", entrypoint=asset.name,
            implementation_identities={asset.name: sha256(b"first").hexdigest()})

    def checked():
        return project_role_inbox(store.project_records("fixture"), project_id="fixture",
                                  role="worm", targets=(f"{target_kind}:extract",), workspace=tmp_path)

    def acknowledge(view, previous=None):
        return role_observation(view, previous=previous,
                                observed_refs={subject: row["ref"] for subject, row in role_wake(view, previous).items()})

    original = checked()
    if target_kind == "implementation":
        assert list(original["messages"]) == ["implementation:extract"]
    receipt = acknowledge(original)
    if target_kind == "implementation":
        _record(store, "comment", "capability", "extract", summary="Update public summary")
        assert checked() == original
    (tmp_path / "unrelated.py").write_bytes(b"no effect")
    assert not role_wake(checked(), receipt)

    asset.write_bytes(b"changed")
    drift = checked()
    trigger = role_wake(drift, receipt)
    assert list(trigger) == ["implementation:extract"]
    assert trigger["implementation:extract"]["status"] == "implementation_changed"
    drift_receipt = acknowledge(drift, receipt)

    asset.write_bytes(b"first")
    assert role_wake(checked(), drift_receipt)["implementation:extract"]["status"] == "digest_verified"
    assert len(store.project_records("fixture")) == (2 if target_kind == "implementation" else 1)


def test_new_watch_does_not_drop_unobserved_scope(tmp_path):
    store = FileRunStore(tmp_path / "store")
    _record(store, "first", "capability", "extract", summary="Read original frames")
    first = _inbox(store)
    receipt = role_observation(first, observed_refs={}, watch=["goal:other"])
    assert receipt["watch"] == ["capability:extract", "goal:other"]
    reopened = project_role_inbox(store.project_records("fixture"), project_id="fixture",
                                  role="worm", targets=receipt["watch"])
    assert set(role_wake(reopened, receipt)) == {"capability:extract"}
    references = {key: row["ref"] for key, row in role_wake(reopened, receipt).items()}
    settled = role_observation(reopened, observed_refs=references, previous=receipt, watch=["goal:other"])
    assert settled["watch"] == ["goal:other"]


def test_work_watch_discovers_direct_producer_and_consumer_interfaces(tmp_path):
    store = FileRunStore(tmp_path / "store")
    _record(store, "input", "capability", "extract", depends_on=["decode"], ports={"out": "frames"})
    _record(store, "nested", "capability", "decode", entrypoint="decoder.py")
    _record(store, "link", "capability", "locate", depends_on=["extract"])
    _record(store, "output", "capability", "draft", depends_on=["locate"], entrypoint="draft.py")
    _record(store, "unrelated", "capability", "publish", depends_on=["draft"])
    _record(store, "work", "work", "research", capability_refs=["locate"])

    def view():
        return project_role_inbox(store.project_records("fixture"), project_id="fixture",
                                  role="worm", targets=("work:research",))

    first = view()
    assert set(first["messages"]) == {"work:research", "capability:locate", "capability:extract", "capability:draft"}
    assert "ports" not in first["messages"]["capability:extract"]
    assert "entrypoint" not in first["messages"]["capability:draft"]
    assert first["messages"]["capability:locate"]["depends_on"] == ["extract"]
    focused = _inbox(store)
    assert focused["messages"]["capability:extract"]["ports"] == {"out": "frames"}
    receipt = role_observation(first, observed_refs={key: row["ref"] for key, row in first["messages"].items()})
    assert receipt["watch"] == ["work:research"]
    assert not role_wake(view(), receipt)
    _record(store, "nestednew", "capability", "decode", revision="b")
    _record(store, "producernew", "capability", "extract", revision="b")
    assert set(role_wake(view(), receipt)) == {"capability:extract"}


def test_work_watch_routes_only_peer_feedback_on_bound_capabilities():
    def event(kind, key, role=None, **fields):
        value = {"project_id": "fixture", "payload": {
            "kind": "PROJECT_WORK", "work": {"kind": kind, "id": key, **fields},
        }}
        if role:
            value["role_proof"] = {"role": role}
        return {"value": value, "reference": {"sha256": key}}

    records = [
        event("work", "active", capability_refs=["extract"]),
        event("feedback", "own", "capability", applies_to=["extract"]),
        event("feedback", "peer", "worm", applies_to=["extract"]),
        event("feedback", "outside", "worm", applies_to=["other"]),
        event("feedback", "unsigned", applies_to=["extract"]),
    ]
    result = project_role_inbox(records, project_id="fixture", role="capability", targets=("work:active",))
    assert set(result["messages"]) == {"work:active", "feedback:peer"}
    assert result["messages"]["feedback:peer"]["applies_to"] == ["extract"]


def test_work_goal_routes_blocked_fact_and_direct_child_without_broadening_to_other_work():
    def event(kind, name, **fields):
        return {"reference": {"sha256": name}, "value": {
            "project_id": "fixture", "role_proof": {"role": "capability" if kind == "feedback" else "sunshine"},
            "payload": {"kind": "PROJECT_WORK", "work": {"kind": kind, "id": name, **fields}},
        }}

    records = [
        event("work", "active", goal_refs=["root"]),
        event("feedback", "blocked", goal_refs=["root"], status="blocked"),
        event("feedback", "outside", goal_refs=["other"], status="blocked"),
        event("goal", "child", parent="root"),
        event("goal", "grandchild", parent="child"),
    ]
    view = project_role_inbox(records, project_id="fixture", role="worm", targets=("work:active",))
    assert set(view["messages"]) == {"work:active", "feedback:blocked", "goal:child"}


def test_read_summary_does_not_acknowledge_detail_at_same_record_revision(tmp_path):
    store = FileRunStore(tmp_path / "store")
    _record(store, "source", "capability", "extract", ports={"out": "frames"}, limits=["replay only"])
    _record(store, "task", "work", "active", capability_refs=["extract"])
    summary = project_role_inbox(store.project_records("fixture"), project_id="fixture",
                                role="worm", targets=("work:active",))
    key = "capability:extract"
    ref = summary["messages"][key]["ref"]
    receipt = role_observation(summary, observed_refs={key: ref})
    detail = _inbox(store)
    pending = role_wake(detail, receipt)
    assert pending[key]["ref"] == ref
    assert pending[key]["ports"] == {"out": "frames"}
    assert pending[key]["limits"] == ["replay only"]
    expanded = role_observation(detail, previous=receipt, observed_refs={key: ref})
    assert key not in role_wake(detail, expanded)


def test_explicit_feedback_read_expands_peer_summary_and_recovers_own_finding(monkeypatch, capsys):
    from cgkn.application import agent_context
    from cgkn.cli import main
    from veriarbor.codex_native import role_context

    observation = {"kind": "observed", "conditions": ["fixed source clock"],
                   "limitations": ["different clock requires mapping"], "measurements": {"correct": 1}}
    record = {"reference": {"path": "finding.json", "sha256": "r"}, "value": {
        "project_id": "fixture", "role_proof": {"role": "worm"},
        "payload": {"kind": "PROJECT_WORK", "work": {
            "kind": "feedback", "id": "partial", "summary": "One usable local result",
            "applies_to": {"extract": "v1"}, "decision_relevant": True, "observation": observation,
        }},
    }}
    monkeypatch.setattr(agent_context, "_ordinary_project", lambda *_: (
        {"project_id": "fixture"}, None, None, "run", None, None, [record], None,
    ))

    key = "feedback:partial"
    summary = role_context("fixture.json", "capability", ["capability:extract"], None)
    assert "observation" not in summary["messages"][key]
    reference = summary["messages"][key]["ref"]
    receipt = role_observation(summary, observed_refs={key: reference})
    detail = role_context("fixture.json", "capability", [key], receipt)
    assert detail["messages"][key]["ref"] == reference
    assert detail["messages"][key]["observation"] == observation
    assert detail["messages"][key]["decision_relevant"] is True
    assert detail["messages"][key]["applies_to"] == {"extract": "v1"}
    acknowledged = role_observation(detail, observed_refs={key: reference}, previous=receipt)
    assert not role_context("fixture.json", "capability", [key], acknowledged)["messages"]

    assert not role_context("fixture.json", "worm", ["capability:extract"], None)["messages"]
    assert not role_context("fixture.json", "worm", [key], None)["messages"]
    assert main(["status", "--config", "fixture.json", "--role-inbox", "worm",
                 "--focus", key]) == 0
    assert json.loads(capsys.readouterr().out)["messages"][key]["observation"] == observation
    assert main(["status", "--config", "fixture.json", "--role-inbox", "worm",
                 "--focus", "capability:extract"]) == 0
    assert not json.loads(capsys.readouterr().out)["messages"]


def test_widened_native_delivery_preserves_new_feedback_and_historical_reads(tmp_path, monkeypatch):
    from cgkn.application import agent_context
    from veriarbor.codex_native import role_context

    store = FileRunStore(tmp_path / "store")
    _record(store, "source", "capability", "extract", ports={"out": "frames"})
    _record(store, "task", "work", "active", goal_refs=["root"], capability_refs=["extract"])
    for i in range(15):
        _record(store, f"past-{i}", "feedback", f"past-{i}", goal_refs=["root"], reason="History " * 20)
    monkeypatch.setattr(agent_context, "_ordinary_project", lambda *_: (
        {"project_id": "fixture", "root_goal": "Finish"}, tmp_path, store, "run", None, None,
        store.project_records("fixture"), None,
    ))
    first = role_context("fixture.json", "capability", ["capability:extract"], None)
    receipt = role_observation(first, observed_refs={}, watch=["work:active", "goal:root"])
    _record(store, "new", "feedback", "new", goal_refs=["root"], reason="A changed result")
    wider = role_context("fixture.json", "capability", (), receipt)
    assert wider["historical_feedback"]["count"] == 15
    assert wider["messages"]["feedback:new"]["reason"] == "A changed result"
    current = wider["current_state"]["records"].get("capability:extract", {})
    notified = wider["messages"].get("capability:extract", {})
    assert {**current, **notified}["ports"] == {"out": "frames"}
    assert "feedback:past-0" not in wider["messages"]
    unread = role_observation(wider, observed_refs={}, previous=receipt)
    assert "feedback:new" in role_context("fixture.json", "capability", (), unread)["messages"]
    old = role_context("fixture.json", "capability", ["feedback:past-0"], unread)
    assert old["messages"]["feedback:past-0"]["reason"] == "History " * 20
