"""Ordinary maintenance uses the existing store and never dispatches an audit."""

import json
from pathlib import Path

import pytest

from cgkn.application.agent_context import apply_context_delta
from cgkn.cli import main
from cgkn.state import FileRunStore


def test_agent_work_reopens_with_full_context_and_no_audit(tmp_path, capsys, monkeypatch):
    from cgkn import cli
    from cgkn.application import goal_driven

    calls = []
    def disallowed(*args, **kwargs):
        calls.append("audit")
        raise AssertionError("ordinary maintenance invoked the formal runtime")

    monkeypatch.setattr(cli, "preflight", disallowed)
    monkeypatch.setattr(cli, "current_acceptance_view", disallowed)
    monkeypatch.setattr(goal_driven, "build_session", disallowed)
    (tmp_path / "product").mkdir()
    (tmp_path / "product" / "result.txt").write_text("result", encoding="utf-8")
    config = tmp_path / "project.json"
    config.write_text(json.dumps({
        "project_id": "ordinary", "run_id": "first", "run_root": "run",
        "root_goal": "Deliver a result",
        "requirements": {"R1": {"description": "Keep the source reference", "must": True}},
        "inputs_and_workspace": {"workspace": "product"},
        "resource_and_effect_limits": {"max_api_calls": 0},
    }), encoding="utf-8")

    def call(command, *args):
        assert main([command, "--config", str(config), *args]) == 0
        return json.loads(capsys.readouterr().out)

    def record(kind, key, **fields):
        packet = tmp_path / "record.json"
        packet.write_text(json.dumps({"id": key, "kind": kind, **({} if kind == "work" else {"summary": key}), **fields}), encoding="utf-8")
        command = "register-skill" if kind == "skill" else "record"
        return call(command, "--record", str(packet))

    assert call("preflight")["status"] == "READY"
    assert not (tmp_path / "run").exists()
    assert call("start")["provider_dispatched"] is False
    assert call("start")["status"] == "INITIALIZED"
    from hashlib import sha256

    assert call("status", "--workspace-evidence", "result.txt") == [
        {"path": "result.txt", "sha256": sha256(b"result").hexdigest()},
    ]
    with pytest.raises(ValueError, match="invalid workspace resource path"):
        main(["status", "--config", str(config), "--workspace-evidence", "../project.json"])
    record("capability", "read", entrypoint="result.txt", ports={"records": {"type": "array"}})
    objective = {"behavior": "Inspect all required records", "conditions": "Use one complete input",
                 "supports": "Every required record is present", "refutes": "A record is omitted"}
    record("goal", "inspect", parent="root", capability_refs=["read"], test_objective=objective)
    initial_goal = call("status", "--full")["state"]["goals"]["inspect"]
    record("goal", "inspect", status="blocked")
    first_inspect = record("capability", "inspect", depends_on=["read"], goal_refs=["inspect"],
                           ports={"result": {"type": "object", "version": 2}}, revision="v1")
    record("feedback", "retained", capability_refs=["inspect"], decision_relevant=True, reason="The old importer drops empty rows")
    record("skill", "review", files=["result.txt"], capability_refs=["inspect"])
    result = record("work", "result", status="ready", capability_refs=["read"], revision="worktree-2")
    assert result == record("work", "result", status="ready", capability_refs=["read"], revision="worktree-2")

    full = call("status", "--full")
    state = full["state"]
    assert state["goals"]["inspect"]["test_semantics_sha256"] == initial_goal["test_semantics_sha256"]
    assert state["goals"]["inspect"]["ordinary_goal_changes"] == {
        "semantic_revisions": 0, "status_changes": 1,
    }
    assert state["nodes"]["inspect"]["depends_on"] == ["read"]
    assert state["nodes"]["inspect"]["agent_update"]["ports"]["result"]["version"] == 2
    assert state["nodes"]["read"]["agent_update"]["entrypoint"] == "result.txt"
    assert set(state["goals"]["inspect"]["task_refs"]) == {"read", "inspect"}
    assert state["requirements"]["R1"]["must"]
    assert state["skills"]["review"]["acceptance_authority"] is False
    assert state["feedback"]["retained"]["reason"] == "The old importer drops empty rows"
    assert state["recorded_results"]["result"]["source"] == "PROJECT_AGENT"
    assert state["recorded_results"]["result"]["status"] == "ready"
    assert call("resume", "--focus", "goal:inspect")["state"]["nodes"].keys() == {"inspect", "read"}
    snapshot = tmp_path / "base.json"
    snapshot.write_text(json.dumps(full), encoding="utf-8")
    delta = call("status", "--full", "--since", str(snapshot))
    assert delta["changes"] == {}
    assert apply_context_delta(full, delta) == full
    assert not calls

    record("capability", "publish")
    record("goal", "unrelated", parent="root", capability_refs=["publish"])
    record("feedback", "publishing", capability_refs=["publish"], decision_relevant=True)
    record("work", "inspect-again", status="open", goal_refs=["inspect"])
    links = {"goal_refs": ["inspect"], "capability_refs": ["inspect"]}
    record("work", "paused", status="in_progress", **links)
    recorded = record("work", "paused", status="blocked", **links)
    focus = ("--focus", "work:paused")
    paused = call("resume", *focus)
    assert paused["scope"] == ["work:paused"]
    scoped = paused["state"]
    assert set(scoped["recorded_results"]) == {"paused"}
    assert "reason" not in scoped["recorded_results"]["paused"]
    assert scoped["recorded_results"]["paused"]["status"] == "blocked"
    assert scoped["recorded_results"]["paused"]["capability_refs"] == ["inspect"]
    assert scoped["recorded_results"]["paused"]["ref"] == recorded["reference"]
    assert set(scoped["goals"]) == {"root", "inspect"}
    assert set(scoped["nodes"]) == {"inspect", "read"}
    assert set(scoped["feedback"]) == {"retained"}
    reference = recorded["reference"]
    evidence = call("status", *focus, "--evidence", reference["path"], reference["sha256"])
    assert evidence["payload"]["work"]["status"] == "blocked"

    both = call("status", *focus, "--focus", "work:result", "--focus", "goal:unrelated")["state"]
    assert set(both["recorded_results"]) == {"paused", "result"}
    assert set(both["nodes"]) == {"inspect", "read", "publish"}
    assert set(both["feedback"]) == {"retained", "publishing"}
    with pytest.raises(ValueError, match="UNKNOWN_CONTEXT_FOCUS: work:missing"):
        main(["status", "--config", str(config), "--focus", "work:missing"])

    snapshot.write_text(json.dumps(paused), encoding="utf-8")
    record("work", "paused", status="done", **links)
    update = call("status", *focus, "--since", str(snapshot))
    assert set(update["changes"]) == {"recorded_results"}
    assert apply_context_delta(paused, update) == call("status", *focus)
    record("feedback", "old", status="open", capability_refs=["inspect"], applies_to={"inspect": "v1"})
    record("capability", "inspect", revision="v2", base_ref=first_inspect["reference"])
    record("feedback", "resolved", status="done", capability_refs=["inspect"])
    record("feedback", "current", status="open", capability_refs=["inspect"], decision_relevant=True, applies_to={"inspect": "v2"})
    overview = call("status")["state"]
    assert set(overview["recorded_results"]) == {"result", "inspect-again"}
    assert set(overview["feedback"]) == {"retained", "publishing", "current"}
    historical = call("status", "--full")["state"]
    assert historical["recorded_results"]["paused"]["status"] == "done"
    assert {"resolved", "old"} <= historical["feedback"].keys()
    assert call("status", *focus)["state"]["recorded_results"]["paused"]["status"] == "done"
    assert not calls

    before = set((tmp_path / "run").rglob("*"))
    call("status", "--full")
    assert set((tmp_path / "run").rglob("*")) == before
    packet = tmp_path / "record.json"
    packet.write_text('{"id":"escape","kind":"capability","summary":"escape","files":["../outside"]}')
    with pytest.raises(ValueError, match="outside workspace"):
        main(["record", "--config", str(config), "--record", str(packet)])
    packet.write_text('{"id":"forged","kind":"work","goal_refs":["root"],"status":"VERIFIED"}')
    with pytest.raises(ValueError, match="agent work status"):
        main(["record", "--config", str(config), "--record", str(packet)])
    assert not (tmp_path / "run" / "store" / "ordinary" / "first").exists()

    meanings = []
    for behavior, count in (
        ("核对操作对象", 1),
        ("核对操作对象。", 1),
        ("核对操作对象", 1),
        ("不得核对操作对象", 2),
        ("达到 2 mm 后核对操作对象", 3),
        ("达到 2 cm 后核对操作对象", 4),
    ):
        previous = call("status", "--full")["state"]["goals"]["inspect"]
        record("goal", "inspect", base_ref=previous["agent_update"]["ref"],
               test_objective={**objective, "behavior": behavior})
        revised = call("status", "--full")["state"]["goals"]["inspect"]
        assert revised["agent_update"]["test_objective"]["behavior"] == behavior
        assert revised["ordinary_goal_changes"]["semantic_revisions"] == count
        meanings.append(revised["test_semantics_sha256"])
    assert len(set(meanings[:3])) == 1
    assert len(set(meanings)) == 4


def test_existing_blocked_audit_is_read_and_preserved(tmp_path, capsys):
    (tmp_path / "product").mkdir()
    config = {
        "project_id": "old", "run_id": "previous", "run_root": str(tmp_path / "run"),
        "root_goal": "Old goal", "requirements": {},
        "inputs_and_workspace": {"workspace": str(tmp_path / "product")},
        "completion": {"checker_path": str(tmp_path / "missing-checker.py")},
    }
    path = tmp_path / "legacy.json"
    path.write_text(json.dumps(config), encoding="utf-8")
    store = FileRunStore(tmp_path / "run" / "store")
    run = store.run_dir("old", "previous")
    store.atomic_json(run / "goal-config.json", {"config": config})
    audit = run / "goal_acceptance.json"
    store.atomic_json(audit, {"checks": [{"goal_id": "root", "verdict": "BLOCKED", "attempt_id": "old"}]})
    original = audit.read_bytes()

    assert main(["status", "--config", str(path), "--full"]) == 0
    view = json.loads(capsys.readouterr().out)["state"]
    assert view["historical_audit"]["checks"]["root"]["verdict"] == "BLOCKED"
    assert not (run / "NODE_RUNTIME").exists()
    assert not (store.root / "old" / ".project").exists()
    packet = tmp_path / "record.json"
    packet.write_text('{"id":"continuation","kind":"feedback","summary":"Try the new parser directly"}')
    assert main(["record", "--config", str(path), "--record", str(packet)]) == 0
    capsys.readouterr()
    assert main(["resume", "--config", str(path), "--full"]) == 0
    view = json.loads(capsys.readouterr().out)["state"]
    assert view["feedback"]["continuation"]["acceptance_authority"] is False
    assert view["historical_audit"]["checks"]["root"]["verdict"] == "BLOCKED"
    assert audit.read_bytes() == original
    retired = {"node": {"id": "old-parser", "capability_ref": "parser@1", "config": {"goal": "Original parser"}},
               "execution": {"status": "FAILED", "attempts": ["attempt-1"]},
               "graph_revision": 3, "evidence_applicability": "HISTORICAL_ONLY"}
    run_state = run / "run_state.json"
    store.atomic_json(run_state, {"status": "BLOCKED", "nodes": {}, "archived_nodes": {"old-parser": [retired]}})
    run_state_bytes = run_state.read_bytes()
    assert main(["status", "--config", str(path), "--focus", "archive:old-parser"]) == 0
    scoped = json.loads(capsys.readouterr().out)["state"]
    archived = scoped["archived_nodes"]["old-parser"]
    assert archived["node"]["capability_ref"] == "parser@1"
    assert archived["execution"]["status"] == "FAILED"
    assert archived["evidence_applicability"] == "HISTORICAL_ONLY"
    assert store.verify_reference(archived["ref"]) == run_state
    assert "old-parser" not in scoped["nodes"]
    assert main(["status", "--config", str(path), "--full"]) == 0
    assert json.loads(capsys.readouterr().out)["state"]["archived_nodes"]["old-parser"] == archived
    old_work = {"id": "historical-work", "kind": "work", "summary": "Recover the old approach",
                "capability_refs": ["old-parser"], "goal_refs": ["retired-goal"]}
    ref = store.append_project_record("old", "historical-work-fixture", {"kind": "PROJECT_WORK", "work": old_work})
    assert main(["status", "--config", str(path), "--focus", "work:historical-work"]) == 0
    history = json.loads(capsys.readouterr().out)["state"]
    assert history["recorded_results"]["historical-work"]["goal_refs"] == ["retired-goal"]
    assert "summary" not in history["recorded_results"]["historical-work"]
    assert main(["status", "--config", str(path), "--full", "--evidence", ref["path"], ref["sha256"]]) == 0
    assert "Recover the old approach" in capsys.readouterr().out
    assert history["archived_nodes"]["old-parser"] == archived
    assert "old-parser" not in history["nodes"]
    assert run_state.read_bytes() == run_state_bytes

