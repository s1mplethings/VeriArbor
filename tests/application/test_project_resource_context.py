"""Read only the native resource evidence explicitly linked from project work."""

import hashlib
import json

import pytest

from cgkn.application.agent_context import apply_context_delta
from cgkn.cli import main
from cgkn.providers import budget
from cgkn.state import FileRunStore


def test_scoped_resources_use_existing_provider_ledger_and_original_artifact(tmp_path, capsys, monkeypatch):
    workspace = tmp_path / "product"
    workspace.mkdir()
    ledger = tmp_path / "run" / "provider-budget.json"
    config = {
        "project_id": "example",
        "run_id": "current",
        "run_root": str(tmp_path / "run"),
        "root_goal": "Correct the parser",
        "requirements": {},
        "inputs_and_workspace": {"workspace": str(workspace)},
        "budget_ledger": str(ledger),
    }
    config_path = tmp_path / "project.json"
    config_path.write_text(json.dumps(config), encoding="utf-8")
    store = FileRunStore(tmp_path / "run" / "store")
    store.atomic_json(store.run_dir("example", "current") / "goal-config.json", {"config": config})
    monkeypatch.setenv("CGKN_PROVIDER_BUDGET_LEDGER", str(ledger))
    monkeypatch.setenv("CGKN_PROVIDER_MAX_API_CALLS", "4")
    monkeypatch.setenv("CGKN_PROVIDER_MAX_INPUT_TOKENS", "100")
    monkeypatch.setenv("CGKN_PROVIDER_MAX_OUTPUT_TOKENS", "100")
    monkeypatch.setenv("CGKN_PROVIDER_MAX_ESTIMATED_COST", "1")
    monkeypatch.setenv("CGKN_PROVIDER_INPUT_COST_PER_MILLION", "1")
    monkeypatch.setenv("CGKN_PROVIDER_OUTPUT_COST_PER_MILLION", "1")

    def reserve(project, run, request):
        return budget.reserve_call(case_id=project, run_id=run, purpose="generation", model="test-model",
                                   request_identity=request, estimated_input_tokens=20, requested_output_tokens=10, retry_count=0)

    completed = reserve("example", "prior", "completed")
    budget.mark_request_started(completed)
    budget.finalize_call(completed, usage={"prompt_tokens": 16, "completion_tokens": 4},
                         http_status=200, status="PASS")
    unresolved = reserve("example", "current", "unresolved")
    budget.mark_request_started(unresolved)
    budget.finalize_call(unresolved, usage=None, http_status=None, status="INTERRUPTED_UNKNOWN")
    other = reserve("other-project", "current", "foreign")
    unlinked = reserve("example", "current", "unlinked")

    def call(command, *flags):
        assert main([command, "--config", str(config_path), *flags]) == 0
        return json.loads(capsys.readouterr().out)

    def record(kind, key, **fields):
        packet = tmp_path / "record.json"
        packet.write_text(json.dumps({"kind": kind, "id": key, **({} if kind == "work" else {"summary": key}), **fields}), encoding="utf-8")
        return call("record", "--record", str(packet))

    def provider_ref(reservation):
        return {"kind": "provider_call", "run_id": reservation["run_id"], "call_id": reservation["call_id"]}

    source = workspace / "usage.json"
    source.write_bytes(b'{"input_tokens":9123,"output_tokens":45}')
    external_ref = {"kind": "runtime_artifact", "path": source.name,
                    "sha256": hashlib.sha256(source.read_bytes()).hexdigest()}
    provider_result_ref = provider_ref(completed)
    record("capability", "parser")
    record("work", "production", capability_refs=["parser"])
    record("feedback", "production", capability_refs=["parser"],
           resource_refs=[provider_result_ref, provider_result_ref, provider_ref(unresolved),
                          provider_ref(other), {**provider_result_ref, "run_id": "wrong-run"}, external_ref])
    record("feedback", "parser-observation", capability_refs=["parser"], resource_refs=[provider_result_ref])
    record("feedback", "global", resource_refs=[provider_ref(unlinked)])

    reads = []
    original_read = budget._read

    def count_ledger_read(*args, **kwargs):
        reads.append(args[0])
        return original_read(*args, **kwargs)

    monkeypatch.setattr(budget, "_read", count_ledger_read)
    before = ledger.read_bytes()
    focus = ("--focus", "work:production")
    ordinary = call("status", *focus)
    assert "resources" not in ordinary["state"]
    assert "resource_refs" not in ordinary["state"]["recorded_results"]["production"]
    assert reads == [ledger]
    assert {row["call_id"] for row in ordinary["state"]["unsettled_execution"].values()} == {
        unresolved["call_id"], unlinked["call_id"],
    }

    scoped = call("status", *focus, "--resources")
    facts = list(scoped["state"]["resources"].values())
    assert reads == [ledger, ledger]
    assert len(facts) == 5
    assert not any(row["reference"].get("call_id") == unlinked["call_id"] for row in facts)
    success = next(row for row in facts if row["reference"] == provider_result_ref)
    assert success["status"] == "available"
    assert success["linked_from"] == ["feedback:production", "feedback:parser-observation"]
    assert success["execution"]["status"] == "SUCCEEDED"
    assert success["observed"]["input_tokens"] == 16
    assert success["observed"]["output_tokens"] == 4
    assert success["observed"]["actual_cost"] is None
    missing = [row for row in facts if row["status"] == "call_not_found"]
    assert {row["reference"]["run_id"] for row in missing} == {"current", "wrong-run"}
    unknown = next(row for row in facts if row["reference"] == provider_ref(unresolved))
    assert unknown["execution"]["status"] == "INTERRUPTED_UNKNOWN"
    assert unknown["observed"]["input_tokens"] is None
    assert unknown["reservation"]["reserved_input_tokens"] == 20
    runtime = next(row for row in facts if row["reference"] == external_ref)
    assert runtime == {"reference": external_ref, "linked_from": ["feedback:production"], "status": "digest_verified"}
    assert ledger.read_bytes() == before

    snapshot = tmp_path / "snapshot.json"
    snapshot.write_text(json.dumps(scoped), encoding="utf-8")
    assert call("status", *focus, "--since", str(snapshot))["fallback"] == "BASE_SCOPE_MISMATCH"
    source.write_bytes(b'changed')
    update = call("status", *focus, "--resources", "--since", str(snapshot))
    assert set(update["changes"]) == {"resources"}
    changed = apply_context_delta(scoped, update)
    assert changed == call("status", *focus, "--resources")
    assert any(row["status"] == "digest_mismatch" for row in changed["state"]["resources"].values())
    assert ledger.read_bytes() == before

    with pytest.raises(ValueError, match="workspace resource path"):
        record("feedback", "escaped", resource_refs=[{**external_ref, "path": "../outside"}])
    with pytest.raises(ValueError, match="must identify"):
        record("feedback", "forged", resource_refs=[{**provider_result_ref, "input_tokens": "123"}])
    with pytest.raises(SystemExit, match="2"):
        call("status", *focus, "--resources", "--audit")


def test_ordinary_resource_links_do_not_open_unbound_provider_ledger(tmp_path, capsys):
    ledger = tmp_path / "arbitrary.json"
    ledger.write_text('{"calls": [{"case_id":"plain", "run_id":"first", "call_id":"77", "input_tokens":123}]}',
                      encoding="utf-8")
    config = tmp_path / "config.json"
    config.write_text(json.dumps({
        "project_id": "plain", "run_id": "first", "run_root": "run", "root_goal": "Deliver",
        "inputs_and_workspace": {"workspace": "."}, "budget_ledger": ledger.name,
    }), encoding="utf-8")
    record = tmp_path / "record.json"
    record.write_text(json.dumps({
        "id": "ordinary", "kind": "feedback", "summary": "deliver", "goal_refs": ["root"],
        "resource_refs": [{"kind": "provider_call", "run_id": "first", "call_id": "77"}],
    }), encoding="utf-8")
    assert main(["start", "--config", str(config)]) == 0
    assert main(["record", "--config", str(config), "--record", str(record)]) == 0
    capsys.readouterr()
    assert main(["status", "--config", str(config), "--focus", "goal:root", "--resources"]) == 0
    facts = json.loads(capsys.readouterr().out)["state"]["resources"]
    assert next(iter(facts.values()))["status"] == "ledger_unavailable"
