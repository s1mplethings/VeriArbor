import json
import time
from collections import deque
from io import StringIO
from pathlib import Path
from subprocess import CompletedProcess

import pytest

from veriarbor import codex_native as native


def msg(method, thread="ours", **data):
    return {"method":method, "params":{"threadId":thread, **data}}


def test_signed_role_rejects_unknown_focus_before_starting_codex(tmp_path, monkeypatch):
    from datetime import datetime, timedelta, timezone

    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    from cgkn.state.store import FileRunStore

    config = tmp_path / "project.json"
    config.write_text(json.dumps({"project_id": "project", "run_id": "run",
                                  "run_root": str(tmp_path), "root_goal": "Unfinished",
                                  "inputs_and_workspace": {"workspace": str(tmp_path)}}))
    store = FileRunStore(tmp_path / "store")
    store.append_project_record("project", "initialize", {
        "kind": "PROJECT_WORK_INITIALIZED", "run_id": "run",
        "workspace": str(tmp_path), "goal": "Unfinished",
    })
    keys = {role: Ed25519PrivateKey.generate() for role in ("sunshine", "capability", "worm")}
    store.bind_project_roles("project", {role: key.public_key().public_bytes_raw().hex()
                                         for role, key in keys.items()})
    key = tmp_path / "role.key"
    key.write_bytes(keys["capability"].private_bytes_raw())
    task = tmp_path / "task.txt"
    task.write_text("Continue this project")
    monkeypatch.setattr(native.subprocess, "Popen", lambda *a, **kw: pytest.fail("Unbound Codex thread"))
    deadline = (datetime.now(timezone.utc) + timedelta(seconds=60)).isoformat()
    assert native.main(["--config", str(config), "--task", str(task), "--role-inbox", "capability",
                        "--role-key", str(key), "--focus", "work:missing", "--role-turns", "2",
                        "--until", deadline, "--evidence", str(tmp_path / "events.jsonl"),
                        "--role-proposal", str(tmp_path / "proposal.json"),
                        "--role-observed-output", str(tmp_path / "received.json")]) == 1


def test_role_record_links_to_bound_direction():
    anchors = ["goal:inventory", "work:trial"]
    current = {"goal:shortfall": {"parent": "inventory"},
               "work:trial": {"goal_refs": ["inventory"]}}
    native._validate_role_work_record(current, anchors,
                                      {"kind": "goal", "id": "shortfall", "summary": "Refined goal"})
    native._validate_role_work_record(current, anchors,
                                      {"kind": "work", "id": "trial", "status": "done"})
    with pytest.raises(ValueError, match="bound before the turn"):
        native._validate_role_work_record(current, anchors,
                                          {"kind": "feedback", "id": "detached", "goal_refs": ["other"]})


def test_role_turn_gives_tools_the_host_store_configuration(tmp_path):
    calls = []

    class Client:
        def call(self, method, params):
            calls.append((method, params))
            return {"turn": {"id": "trial"}}

        def turn_end(self, thread, turn):
            return "{}"

        def log(self, event, **detail):
            pass

    config = tmp_path / "isolated.json"
    assert native.role_turn(Client(), "role-thread", tmp_path, "Read project state",
                            {"role": "worm", "messages": {}}, tmp_path / "proposal.json", config=config,
                            development=True, standing_task="Use local inputs only") == 0
    prompt = calls[0][1]["input"][0]["text"]
    assert json.dumps(str(config), ensure_ascii=False) in prompt
    assert json.dumps(native.sys.executable, ensure_ascii=False) in prompt
    assert "Use local inputs only" in prompt
    assert json.loads((tmp_path / "proposal.json").read_bytes())["standing_task"] == "Use local inputs only"


def test_role_repairs_rejected_proposal_in_thread_without_redelivering_history(tmp_path):
    calls = []
    evidence = []

    class Client:
        role_instructions = "Bound role"
        deadline = native.monotonic() + 120

        def call(self, method, params):
            calls.append(params)
            return {"turn": {"id": str(len(calls))}}

        def turn_end(self, thread, turn):
            return {"1": "invalid observation", "2": "valid observation"}[turn]

        def log(self, event, **detail):
            evidence.append(event)

    def apply(proposal, inbox):
        if proposal == "invalid observation":
            raise ValueError("observation conditions must list nonempty text")
        assert proposal == "valid observation"
        assert "feedback:current" in inbox["messages"]
        return {"has_next_action": True}

    scope = {"role": "capability", "messages": {"feedback:current": {"summary": "Observation"}},
             "work_binding": {"run": "run"}, "current_state": {"root_requirement": "Known goal"}}
    output = tmp_path / "proposal.json"
    assert native.role_turn(Client(), "existing-thread", tmp_path, "Research", scope, output,
                            proposal_owner=apply) == 0
    assert [call["threadId"] for call in calls] == ["existing-thread"] * 2
    assert "array of nonempty strings" in calls[0]["input"][0]["text"]
    repair = calls[1]["input"][0]["text"]
    assert "observation conditions must list nonempty text" in repair
    assert "Known goal" not in repair
    assert json.loads(output.read_bytes())["proposal"] == "invalid observation"
    assert json.loads((tmp_path / "proposal.repair.json").read_bytes())["proposal"] == "valid observation"
    assert "native_role_proposal_rejected" in evidence


def test_role_lookup_is_not_acknowledged_and_diagnostic_names_only_mistaken_subject(tmp_path):
    scope = {"messages": {"feedback:current": {}}}
    result = json.dumps({"decision": "Cite an older finding", "record": None,
                         "observed_subjects": ["feedback:current", "feedback:looked-up"]})
    path = tmp_path / "receipt.json"
    with pytest.raises(ValueError, match=r'Remove these exact keys.*\["feedback:looked-up"\]') as error:
        native.commit_role_turn(None, result, scope, None, signer=None, observed_output=path)
    assert "feedback:current" not in str(error.value)
    assert not path.exists()


def test_role_wait_rechecks_scope_until_update_without_model(monkeypatch):
    scopes = iter(({"messages": {}}, {"messages": {"feedback:peer": {}}}))
    clock = []
    monkeypatch.setattr(native, "role_context", lambda *args: next(scopes))
    monkeypatch.setattr(native, "monotonic", lambda: 0)
    monkeypatch.setattr(native, "sleep", clock.append)
    result = native.wait_for_role_context(None, "worm", [], None, deadline=12, wait=True)
    assert list(result["messages"]) == ["feedback:peer"]
    assert clock == [4]


def test_role_wait_ignores_an_unchanged_unacknowledged_delivery(monkeypatch):
    old = {"sha256": "old"}
    updated = {"sha256": "new"}
    scopes = iter([{"messages": {"feedback:peer": {"ref": ref}}} for ref in (old, old, updated)])
    pauses = []
    monkeypatch.setattr(native, "role_context", lambda *args: next(scopes))
    monkeypatch.setattr(native, "monotonic", lambda: 0)
    monkeypatch.setattr(native, "sleep", pauses.append)
    result = native.wait_for_role_context(None, "worm", [], None, deadline=12, wait=True,
                                          delivered={"feedback:peer": old})
    assert result["messages"]["feedback:peer"]["ref"] == updated
    assert pauses == [4, 4]


def test_immediate_role_action_can_set_the_next_periodic_review(tmp_path, monkeypatch):
    from cgkn.application import agent_context

    monkeypatch.setattr(agent_context, "_ordinary_project",
                        lambda *args: ({"project_id": "project"}, tmp_path, None, "run", None, None, None, None))
    final = json.dumps({"decision": "Run the local check", "observed_subjects": [], "record": None,
                        "next_action": "Read captured diagnostics", "review_after_s": 180})
    inbox = {"project_id": "project", "role": "sunshine", "targets": ["goal:root"], "messages": {}}
    path = tmp_path / "observed.json"
    native.commit_role_turn(None, final, inbox, None, signer=None, observed_output=path, allow_review=True)
    value = json.loads(path.read_bytes())
    assert value["review_after_s"] == 180
    assert value["next_action"] == "Read captured diagnostics"


def test_role_clock_waits_until_due_and_merges_new_message(tmp_path, monkeypatch):
    from cgkn.state.store import FileRunStore

    elapsed = [0]
    monkeypatch.setattr(native, "monotonic", lambda: elapsed[0])
    monkeypatch.setattr(native, "sleep", lambda duration: elapsed.__setitem__(0, elapsed[0] + duration))
    clock = native.RoleClock(FileRunStore(tmp_path), "project", "run", "worm", 7)
    clock.load()
    calls = []

    def context(config, role, focus, previous, *, clock_check):
        assert clock_check == clock.identity
        calls.append(elapsed[0])
        rows = {"feedback:peer": {"ref": {"sha256": "new"}}} if elapsed[0] >= 7 else {}
        return {"role": role, "targets": ["work:active"], "messages": rows}

    monkeypatch.setattr(native, "role_context", context)
    result = native.wait_for_role_context(None, "worm", ["work:active"], None,
                                          deadline=20, wait=True, clock=clock)
    assert calls == pytest.approx([0, 4, 7])
    assert result["trigger"] == "periodic_review"
    assert list(result["messages"]) == ["feedback:peer"]


def test_role_clock_preserves_a_rejected_proposal_without_replaying_it(tmp_path, monkeypatch):
    from cgkn.state.store import FileRunStore

    clock = native.RoleClock(FileRunStore(tmp_path / "store"), "project", "run", "worm", 12)
    proposal, receipt = tmp_path / "proposal.json", tmp_path / "receipt.json"
    final = json.dumps({"decision": "wait", "observed_subjects": ["unknown"], "record": None})
    proposal.write_text(json.dumps({
        "role": "worm", "inbox": {"role": "worm", "messages": {}},
        "proposal": final, "previous": None,
    }), encoding="utf8")
    with clock.lock():
        clock.load()
        clock.claim(proposal, receipt)
        assert clock.recover(None, None, ()) is None
        assert "delivered subjects" in clock.state["attempt"]["settlement_error"]
        monkeypatch.setattr(native, "commit_role_turn", lambda *a, **kw: pytest.fail("Replayed"))
        assert clock.recover(None, None, ()) is None
        assert clock.due() == "recovery"
        assert proposal.is_file()
        assert not receipt.exists()


def test_role_clock_coalesces_missed_ticks_and_recovers_receipt(tmp_path, monkeypatch):
    from cgkn.state.store import FileRunStore

    now = [100]
    monkeypatch.setattr(native.RoleClock, "now", lambda self: now[0])
    store = FileRunStore(tmp_path / "store")
    clock = native.RoleClock(store, "project", "run", "capability", 12)
    receipt = tmp_path / "role-seen.json"
    proposal = tmp_path / "role-proposal.json"
    with clock.lock():
        clock.load()
        with pytest.raises(RuntimeError):
            with clock.lock():
                pytest.fail("A second launcher acquired the same role clock")
        now[0] = 240
        assert clock.due() == "periodic_review"
        clock.claim(proposal, receipt)

    other = native.RoleClock(store, "project", "run", "capability", 12)
    with other.lock():
        other.load()
        assert other.due() == "recovery"
        assert other.recover(None, None, ()) is None
        value = {"project_id": "project", "role": "capability", "review_after_s": 25}
        receipt.write_text(json.dumps(value), encoding="utf8")
        assert other.recover(None, None, ()) == value
        assert other.due() is None
        assert other.state["next_due"] == 265
        assert other.state["last_receipt"] == str(receipt)
    with pytest.raises(ValueError, match="different project, run or role"):
        native.RoleClock(store, "project", "another-run", "capability", 12).load()


def test_role_clock_suppresses_timers_when_waiting_on_dependency_or_paused(tmp_path, monkeypatch):
    from cgkn.state.store import FileRunStore

    clock = native.RoleClock(FileRunStore(tmp_path / "store"), "project", "run", "capability", 12)
    clock.load()
    clock.claim(tmp_path / "proposal.json", tmp_path / "receipt.json")
    clock.settle({"project_id": "project", "role": "capability",
                  "wait_for_updates": {"feedback:peer": {"sha256": "old"}}})
    monkeypatch.setattr(native.RoleClock, "now", lambda self: 10**10)
    assert clock.due() is None
    clock.path.with_suffix(".paused").touch()

    def no_read(*args, **kwargs):
        pytest.fail("A paused clock read project work")

    monkeypatch.setattr(native, "role_context", no_read)
    result = native.wait_for_role_context(None, "capability", (), None, deadline=time.monotonic() + 10,
                                          wait=True, clock=clock)
    assert result["trigger"] == "paused" and result["closed"]


def test_settled_role_clock_survives_store_relocation_without_external_receipt(tmp_path, monkeypatch):
    from shutil import copytree
    from cgkn.state.store import FileRunStore

    original = tmp_path / "store"
    receipt = tmp_path / "temporary-evidence.json"
    clock = native.RoleClock(FileRunStore(original), "project", "run", "worm", 60)
    previous = {"project_id": "project", "role": "worm", "next_action": "Inspect the existing evidence"}
    with clock.lock():
        clock.load()
        clock.claim(tmp_path / "proposal.json", receipt)
        receipt.write_text(json.dumps(previous), encoding="utf-8")
        clock.settle(previous)

    copytree(original, tmp_path / "restored-store")
    receipt.unlink()
    monkeypatch.setattr(native, "commit_role_turn", lambda *a, **kw: pytest.fail("Replayed settled actions"))
    recovered = native.RoleClock(FileRunStore(tmp_path / "restored-store"), "project", "run", "worm", 60)
    with recovered.lock():
        recovered.load()
        due = recovered.state["next_due"]
        assert recovered.recover(None, None, ()) == previous
        assert recovered.state["next_due"] == due


def test_corrupt_role_clock_archive_fails_even_with_external_receipt(tmp_path):
    from cgkn.state.store import FileRunStore, StateStoreError

    store = FileRunStore(tmp_path / "store")
    clock = native.RoleClock(store, "project", "run", "worm", 60)
    receipt = tmp_path / "external.json"
    previous = {"project_id": "project", "role": "worm", "seen": {}}
    with clock.lock():
        clock.load()
        clock.claim(tmp_path / "proposal.json", receipt)
        receipt.write_text(json.dumps(previous), encoding="utf-8")
        clock.settle(previous)
        (store.root / clock.state["settled_receipt_ref"]["path"]).write_text("{}", encoding="utf-8")
        with pytest.raises(StateStoreError, match="SUCCESSION_EVIDENCE_CHANGED"):
            clock.recover(None, None, ())


def test_existing_role_clock_migrates_readable_receipt_without_rescheduling(tmp_path):
    from cgkn.state.store import FileRunStore

    clock = native.RoleClock(FileRunStore(tmp_path / "store"), "project", "run", "worm", 60)
    receipt = tmp_path / "external.json"
    with clock.lock():
        clock.load()
        clock.state.update(last_receipt=str(receipt), next_due=12345)
        clock.save()
        with pytest.raises(ValueError, match="Restore the original receipt"):
            clock.recover(None, None, ())
        observation = {"project_id": "project", "role": "worm", "seen": {}}
        receipt.write_text(json.dumps(observation), encoding="utf-8")
        assert clock.recover(None, None, ()) == observation
        assert clock.state["next_due"] == 12345
        assert clock.state["settled_receipt_ref"]
        receipt.unlink()
        assert clock.recover(None, None, ()) == observation


def test_malformed_role_clock_archive_reference_does_not_migrate_external_receipt(tmp_path):
    from cgkn.state.store import FileRunStore

    clock = native.RoleClock(FileRunStore(tmp_path / "store"), "project", "run", "worm", 60)
    receipt = tmp_path / "external.json"
    receipt.write_text(json.dumps({"project_id": "project", "role": "worm"}), encoding="utf-8")
    with clock.lock():
        clock.load()
        clock.state.update(last_receipt=str(receipt), settled_receipt_ref=None)
        clock.save()
        with pytest.raises(ValueError, match="Archived role receipt reference"):
            clock.recover(None, None, ())


def test_role_clock_does_not_settle_other_roles_receipt(tmp_path):
    from cgkn.state.store import FileRunStore

    clock = native.RoleClock(FileRunStore(tmp_path / "store"), "project", "run", "worm", 60)
    with clock.lock():
        clock.load()
        clock.claim(tmp_path / "proposal.json", tmp_path / "receipt.json")
        with pytest.raises(ValueError, match="another project or role"):
            clock.settle({"project_id": "project", "role": "sunshine"})
        assert clock.due() == "recovery"
        assert "settled_receipt_ref" not in clock.state


@pytest.mark.parametrize("rejected", [
    None, "acknowledgement", "observation", "new_assignment", "first_interrupted", "initial_review", "unbound_review",
])
def test_role_main_with_read_inbox_starts_at_clock_review(tmp_path, monkeypatch, rejected):
    from datetime import datetime, timedelta, timezone
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    from cgkn.application.role_inbox import project_role_inbox, role_observation
    from cgkn.state.store import FileRunStore

    config = tmp_path / "project.json"
    config.write_text(json.dumps({"project_id": "project", "run_id": "run", "run_root": str(tmp_path),
                                  "root_goal": "Unfinished",
                                  "inputs_and_workspace": {"workspace": str(tmp_path.resolve())}}))
    store = FileRunStore(tmp_path / "store")
    store.append_project_record("project", "initialize", {
        "kind": "PROJECT_WORK_INITIALIZED", "run_id": "run", "workspace": str(tmp_path.resolve()),
        "goal": "Unfinished",
    })
    store.append_project_record("project", "work", {"kind": "PROJECT_WORK",
                                                       "work": {"kind": "work", "id": "pending", "status": "open",
                                                                "goal_refs": ["root"]}})
    keys = {role: Ed25519PrivateKey.generate() for role in ("sunshine", "capability", "worm")}
    store.bind_project_roles("project", {role: key.public_key().public_bytes_raw().hex() for role, key in keys.items()})
    key_file = tmp_path / "role.key"
    key_file.write_bytes(keys["worm"].private_bytes_raw())
    inbox = project_role_inbox(store.project_records("project"), project_id="project",
                               role="worm", targets=("work:pending",))
    read = role_observation(inbox, observed_refs={key: row["ref"] for key, row in inbox["messages"].items()})
    changed_assignment = rejected == "new_assignment"
    first_interrupted = rejected == "first_interrupted"
    initial_review = rejected == "initial_review"
    unbound_review = rejected == "unbound_review"
    if first_interrupted or initial_review or unbound_review:
        rejected = None
    read["standing_task"] = "Authorized study"
    if changed_assignment:
        rejected = None
        read.update(standing_task="Earlier study", next_action="Continue the earlier study",
                    next_resource="previous-device")
    previous = tmp_path / "previous.json"
    previous.write_text(json.dumps(read))
    task = tmp_path / "task.txt"
    task.write_text("Authorized study")
    if first_interrupted:
        clock = native.RoleClock(store, "project", "run", "worm", 7)
        clock.state["attempt"] = {"proposal": str(tmp_path / "interrupted.json"),
                                  "receipt": str(tmp_path / "missing.json"),
                                  "standing_task": "Authorized study", "targets": ["work:pending"]}
        clock.save()

    elapsed = [0]
    process_starts = []
    unsupported_record = {"kind": "feedback", "id": "missing-evidence", "summary": "Claim",
                          "goal_refs": ["root"], "observation": {"kind": "observed"}}
    responses = iter([
        {"decision": "Review again shortly",
         "observed_subjects": (["undelivered"] if rejected == "acknowledgement" else
                               ["work:pending"] if initial_review else []),
         "record": unsupported_record if rejected == "observation" else None, "review_after_s": 8},
        {"decision": "Await a dependency update", "observed_subjects": [], "record": None,
         "wait_for_updates": True},
    ])
    prompts = []
    monkeypatch.setattr(native, "monotonic", lambda: elapsed[0])
    monkeypatch.setattr(native, "sleep", lambda duration: elapsed.__setitem__(0, elapsed[0] + duration))

    class Process:
        def poll(self):
            return 0

    def start(*args, **kwargs):
        process_starts.append(elapsed[0])
        return Process()

    class Server:
        thread_settings = {}

        def __init__(self, process, deadline, evidence, *, context_threshold):
            self.deadline = deadline
            self.context_threshold = context_threshold
            self.evidence = evidence

        def call(self, method, params):
            if method == "turn/start":
                prompts.append(params["input"][0]["text"])
                return {"turn": {"id": str(len(prompts))}}
            return {}

        def send(self, message):
            pass

        def start_thread(self, cwd):
            return "thread"

        def log(self, event, **fields):
            self.evidence.write(json.dumps({"event": event, **fields}) + "\n")

        def turn_end(self, thread, turn):
            return json.dumps(next(responses))

    monkeypatch.setattr(native.subprocess, "Popen", start)
    monkeypatch.setattr(native, "AppServer", Server)
    deadline = (datetime.now(timezone.utc) + timedelta(seconds=60)).isoformat()
    resume = [] if first_interrupted else ["--task", str(task), "--role-observed", str(previous)]
    if initial_review or unbound_review:
        resume = ["--focus", "work:unknown" if unbound_review else "work:pending"]
    assert native.main(["--config", str(config), *resume, "--role-inbox", "worm",
                        "--role-key", str(key_file), "--role-wait",
                        "--role-cycle", "7", "--role-turns", "2", "--until", deadline,
                        "--evidence", str(tmp_path / "events.jsonl"),
                        "--role-proposal", str(tmp_path / "proposal.json"),
                        "--role-observed-output", str(tmp_path / "received.json")]) == 0
    if unbound_review:
        assert process_starts == []
        return
    assert process_starts == pytest.approx([0 if changed_assignment or first_interrupted or initial_review else 7])
    if first_interrupted:
        assert '"trigger":"recovery"' in prompts[0]
        assert '"targets":["work:pending"]' in prompts[0]
        assert "Authorized study" in prompts[0]
    elif changed_assignment:
        assert '"trigger":"new_assignment"' in prompts[0]
        assert "Authorized study" in prompts[0]
        assert "Continue the earlier study" not in prompts[0]
    elif initial_review:
        assert '"trigger":"initial_review"' in prompts[0]
        assert '"root_requirement":"Unfinished"' in prompts[0]
        assert '"messages":{}' in prompts[1]
        assert '"root_requirement":"Unfinished"' in prompts[1]
    else:
        assert '"trigger":"periodic_review"' in prompts[0]
    if rejected:
        assert '"trigger":"recovery"' in prompts[1]
        assert "Correct the rejected proposal" in prompts[1]
        assert not (tmp_path / "received.json").exists()
        assert (tmp_path / "received.2.json").is_file()
        assert all(row["value"]["payload"].get("work", {}).get("id") != "missing-evidence"
                   for row in store.project_records("project"))
    else:
        assert '"trigger":"periodic_review"' in prompts[1]
    if not first_interrupted and not initial_review:
        assert all('"messages":{}' in prompt for prompt in prompts)
    assert len(prompts) == 2
    waiting = json.loads((tmp_path / "received.2.json").read_bytes())["wait_for_updates"]
    assert set(waiting) == ({"work:pending"} if first_interrupted else set())


def test_role_development_waits_for_peer_then_uses_new_scope(tmp_path, monkeypatch):
    old = {"sha256": "old"}
    new = {"sha256": "new"}
    turns = []

    def turn(server, thread, cwd, task, scope, output, **options):
        turns.append(scope["messages"]["feedback:peer"]["ref"])
        options["proposal_owner"](task, scope)

    def commit(config, final, inbox, previous, *, signer, observed_output, allow_wait):
        assert allow_wait
        value = {"wait_for_updates": {"feedback:peer": old}} if len(turns) == 1 else {}
        observed_output.write_text(json.dumps(value), encoding="utf8")
        return value

    def wake(config, role, focus, previous, *, deadline, wait, delivered):
        assert wait and delivered == {"feedback:peer": old}
        return {"role": "worm", "messages": {"feedback:peer": {"ref": new}}}

    class Client:
        def log(self, event, **details):
            assert event == "role_waiting_after_turn"

    monkeypatch.setattr(native, "role_turn", turn)
    monkeypatch.setattr(native, "commit_role_turn", commit)
    monkeypatch.setattr(native, "wait_for_role_context", wake)
    scope = {"role": "worm", "messages": {"feedback:peer": {"ref": old}}}
    native.develop_role(Client(), "thread", tmp_path, None, "Initial", scope, None,
                        proposal=tmp_path / "proposal.json", receipt=tmp_path / "seen.json",
                        signer=None, turns=3, deadline=time.monotonic() + 10, allow_wait=True)
    assert turns == [old, new]


@pytest.mark.parametrize(("fresh", "pressure"), [(False, False), (True, False), (False, True)])
def test_role_development_uses_own_continuation_and_stops(tmp_path, monkeypatch, fresh, pressure):
    tasks = []
    calls = []

    def turn(server, thread, cwd, task, scope, output, **kwargs):
        tasks.append((thread, task, scope["messages"]))
        kwargs["proposal_owner"](task, scope)

    def commit(config, final, inbox, previous, *, signer, observed_output):
        calls.append(observed_output.name)
        receipt = {"watch": ["goal:root"]}
        if len(calls) == 1:
            receipt["next_action"] = "Choose and run a second local check"
            if fresh:
                receipt["next_context"] = "fresh"
        observed_output.write_text(json.dumps(receipt), encoding="utf-8")
        return receipt

    monkeypatch.setattr(native, "role_turn", turn)
    monkeypatch.setattr(native, "commit_role_turn", commit)
    monkeypatch.setattr(native, "role_context", lambda *args: {"role": "worm", "messages": {}})
    monkeypatch.setattr(native, "monotonic", lambda: 0)
    class Client:
        context_episode = {"pending": True, "actions": []} if pressure else None

        def start_thread(self, cwd):
            return "fresh-thread"

        def log(self, event, **details):
            assert event == "native_role_rebased"

    assert native.develop_role(Client(), "role-thread", tmp_path, None, "Initial independent scope",
                               {"role": "worm", "messages": {"feedback:peer": {}}}, None,
                               proposal=tmp_path / "proposal.json", receipt=tmp_path / "seen.json",
                               signer=None, turns=3, deadline=10) == 0
    assert tasks == [("role-thread", "Initial independent scope", {"feedback:peer": {}}),
                     ("fresh-thread" if fresh or pressure else "role-thread", "Choose and run a second local check", {})]
    assert calls == ["seen.json", "seen.2.json"]


def test_role_development_does_not_continue_after_failed_commit(tmp_path, monkeypatch):
    turns = []

    def turn(server, thread, cwd, task, scope, output, **kwargs):
        turns.append(task)
        kwargs["proposal_owner"](task, scope)

    def commit(*args, **kwargs):
        raise ValueError("PROJECT_ROLE_WRITE_DENIED")

    monkeypatch.setattr(native, "role_turn", turn)
    monkeypatch.setattr(native, "commit_role_turn", commit)
    with pytest.raises(ValueError, match="PROJECT_ROLE_WRITE_DENIED"):
        native.develop_role(None, "role-thread", tmp_path, None, "Initial",
                            {"role": "worm", "messages": {}}, None,
                            proposal=tmp_path / "proposal.json", receipt=tmp_path / "seen.json",
                            signer=None, turns=3, deadline=native.monotonic() + 10)
    assert turns == ["Initial"]


def test_role_development_cannot_inherit_an_unavailable_resource(tmp_path):
    with pytest.raises(ValueError, match="not authorized"):
        native.develop_role(None, "role-thread", tmp_path, None, "Continue",
                            {"role": "capability", "messages": {}},
                            {"next_action": "Continue", "next_resource": "device"},
                            proposal=tmp_path / "proposal.json", receipt=tmp_path / "seen.json",
                            signer=None, turns=3, deadline=native.monotonic() + 30)


@pytest.mark.parametrize("lock", ["writer.lock", "other.lock"])
def test_saved_role_settlement_retries_only_the_project_writer(tmp_path, monkeypatch, lock):
    from cgkn.artifacts.locking import LockBusy

    attempts = []
    elapsed = [0]

    def commit(config, proposal):
        attempts.append((config, proposal))
        if len(attempts) == 1:
            raise LockBusy(tmp_path / lock)
        return {"reference": "same proposal"}

    monkeypatch.setattr(native, "commit_role_turn", commit)
    monkeypatch.setattr(native, "monotonic", lambda: elapsed[0])
    monkeypatch.setattr(native, "sleep", lambda seconds: elapsed.__setitem__(0, elapsed[0] + seconds))
    if lock == "writer.lock":
        assert native.settle_role_proposal("config", "saved", deadline=30) == {"reference": "same proposal"}
        assert attempts == [("config", "saved")] * 2
    else:
        with pytest.raises(LockBusy):
            native.settle_role_proposal("config", "saved", deadline=30)
        assert attempts == [("config", "saved")]
    with pytest.raises(TimeoutError):
        native.settle_role_proposal("config", "saved", deadline=elapsed[0])


def test_native_requires_matching_started_and_completed_item():
    client = native.AppServer.__new__(native.AppServer)
    client.settled = {("ours", "previous")}
    client.pending = deque([
        msg("turn/started", "someone", turn={"id":"other"}),
        msg("turn/started", turn={"id":"previous"}),
        msg("turn/completed", turn={"id":"previous", "status":"completed"}),
        msg("turn/started", turn={"id":"compact"}),
        msg("item/started", turnId="compact", item={"type":"contextCompaction","id":"item"}),
        msg("item/completed", turnId="wrong", item={"type":"contextCompaction","id":"item"}),
        msg("item/completed", turnId="compact", item={"type":"contextCompaction","id":"item"}),
        msg("item/completed", turnId="compact", item={"type":"contextCompaction","id":"item"}),
        msg("turn/completed", turn={"id":"compact","status":"completed"}),
    ])
    client.evidence = StringIO()
    assert client.turn_end("ours", compact=True) is None
    evidence = [json.loads(row) for row in client.evidence.getvalue().splitlines()]
    assert [(row["event"], row["turn"]) for row in evidence] == [
        ("turn_completed", "compact"), ("native_compaction_completed", "compact")]


@pytest.mark.parametrize("status,with_item", [("completed",False),("failed",True),("interrupted",True)])
def test_no_resume_on_uncertain_or_unsuccessful_compaction(status, with_item):
    client = native.AppServer.__new__(native.AppServer)
    client.settled = set()
    rows = [msg("turn/started", turn={"id":"compact"})]
    if with_item:
        for method in ["item/started","item/completed"]:
            rows.append(msg(method,turnId="compact",item={"type":"contextCompaction","id":"item"}))
    rows.append(msg("turn/completed",turn={"id":"compact","status":status}))
    client.pending = deque(rows)
    client.evidence = StringIO()
    with pytest.raises(RuntimeError,match="lacked successful completion"):
        client.turn_end("ours",compact=True)
    assert "native_compaction_completed" not in client.evidence.getvalue()


def test_turn_uses_only_issued_final_message():
    client = native.AppServer.__new__(native.AppServer)
    client.settled = set()
    client.evidence = StringIO()
    client.pending = deque([
        msg("item/completed", turnId="past", item={"type":"agentMessage", "id":"1",
                                                    "text":signal("continue")}),
        msg("item/completed", turnId="current", item={"type":"agentMessage", "id":"2",
                                                       "phase":"final_answer", "text":"ordinary done"}),
        msg("item/completed", turnId="current", item={"type":"agentMessage", "id":"3",
                                                       "phase":"commentary", "text":signal("continue")}),
        msg("turn/completed", turn={"id":"current", "status":"completed"}),
    ])
    assert client.turn_end("ours", "current") == "ordinary done"
    with pytest.raises(RuntimeError, match="reused a settled turn"):
        client.turn_end("ours", "current")


def threshold_client():
    client = native.AppServer.__new__(native.AppServer)
    client.context_threshold = 64_000
    client.context_episode = None
    client.rollouts = {}
    client.settled = set()
    client.open_items = set()
    client.open_processes = set()
    client.uncertain_calls = set()
    client.agents = {}
    client.evidence = StringIO()
    return client


def usage(current, total=100_000):
    return {"last": {"inputTokens": current, "cachedInputTokens": min(50_000, current)},
            "total": {"inputTokens": total}}


@pytest.mark.parametrize("crossing,rejected", [(64_000, False), (65_000, True)])
def test_threshold_steers_once_while_tool_remains_active(crossing, rejected):
    client = threshold_client()
    item = {"type": "commandExecution", "id": "tool"}
    client.pending = deque([
        msg("thread/tokenUsage/updated", turnId="current", tokenUsage=usage(63_999)),
        msg("thread/tokenUsage/updated", turnId="current", tokenUsage={}),
        msg("item/started", turnId="current", item=item),
        msg("thread/tokenUsage/updated", turnId="current", tokenUsage=usage(crossing)),
        msg("thread/tokenUsage/updated", turnId="current", tokenUsage=usage(crossing)),
        msg("item/completed", turnId="current", item=item),
        msg("turn/completed", turn={"id": "current", "status": "completed"}),
    ])

    def steer(method, params):
        assert method == "turn/steer" and params["expectedTurnId"] == "current"
        with pytest.raises(RuntimeError, match="unsettled"):
            client.assert_rebase_ready()
        if rejected:
            raise native.NativeRequestError("turn no longer active")
        return {"turnId": "current"}

    client.call = steer
    client.turn_end("ours", "current")
    client.assert_rebase_ready()
    events = [row["event"] for row in map(json.loads, client.evidence.getvalue().splitlines())]
    assert events.count("context_threshold_detected") == 1
    assert events.index("context_steer_rejected" if rejected else "context_steer_acknowledged") < events.index("turn_completed")


def test_threshold_falls_back_to_actual_same_turn_response(tmp_path):
    client = threshold_client()
    rollout = tmp_path / "rollout.jsonl"
    rollout.write_text(json.dumps({"type": "token_usage_record", "payload": {
        "thread_id": "ours", "turn_id": "current", "response_id": "r1",
        "usage": {"input_tokens": 64_001, "cached_input_tokens": 60_000}}}) + "\n")
    client.rollouts["ours"] = str(rollout)
    assert not client.observe_context("ours", "old", usage(0), active=False)
    assert client.observe_context("ours", "current", usage(64_001, total=10), active=False)
    event = json.loads(client.evidence.getvalue())
    assert event["request"]["response_id"] == "r1" and event["request"]["source"] == "codex_rollout"


def test_recovery_stays_debounced_and_only_measured_drop_rearms():
    client = threshold_client()
    client.observe_context("ours", "first", usage(65_000), active=False)
    episode = client.context_episode
    for turn, action in [("second", "compact_continue"), ("third", "rebase_continue")]:
        episode["actions"].append(action)
        episode.update(pending=False, awaiting=True)
        assert not client.observe_context("ours", turn, usage(0), active=False)
        assert episode["awaiting"]
        client.observe_context("ours", turn, usage(66_000), active=False)
    assert episode["exhausted"] and not episode["pending"]
    client.observe_context("ours", "third", usage(67_000), active=False)
    client.observe_context("ours", "third", usage(63_999), active=False)
    assert client.context_episode is None
    client.observe_context("ours", "third", usage(64_000), active=False)
    events = [row["event"] for row in map(json.loads, client.evidence.getvalue().splitlines())]
    assert events.count("context_recovery_exhausted") == 1
    assert events.count("context_threshold_rearmed") == 1
    assert events.count("context_threshold_detected") == 3


def test_low_yield_compaction_informs_next_trigger_without_forcing_rebase():
    client = threshold_client()
    client.observe_context("ours", "first", usage(65_000), active=False)
    client.context_episode["actions"].append("compact_continue")
    client.context_episode.update(pending=False, awaiting=True)
    client.observe_context("ours", "recovered", usage(63_000), active=True)
    assert client.context_episode is None
    steers = []
    client.call = lambda method, params: steers.append(params["input"][0]["text"]) or {"turnId": "next"}
    client.observe_context("ours", "next", usage(64_000), active=True)
    assert len(steers) == 1 and "65,000 to 63,000" in steers[0]
    assert client.context_episode["actions"] == []
    events = list(map(json.loads, client.evidence.getvalue().splitlines()))
    assert next(row for row in events if row["event"] == "context_recovery_measured")["input_tokens_released"] == 2_000


class Server:
    def __init__(self, *finals, turns=None):
        self.deadline = time.monotonic() + 30
        self.methods=[]
        self.finals=iter(finals)
        self.prompts=[]
        self.turns = iter(turns if turns is not None else range(len(finals)))

    def call(self, method, params):
        self.methods.append(method)
        if method == "turn/start":
            self.prompts.append(params["input"][0]["text"])
            return {"turn":{"id":next(self.turns)}}
        return {}

    def turn_end(self, thread, expected=None, *, compact=False):
        assert thread=="ours"
        return None if compact else next(self.finals)

    def log(self,*args,**kwargs):
        pass


def signal(action):
    return json.dumps({"veriarbor":action,"work_id":"job"})


@pytest.mark.parametrize("final,outcome", [
    (signal("continue"), "compact"), ("plain intermediate result", "compact"),
    (None, "terminal"), (signal("continue"), "unsettled"),
])
def test_threshold_honors_bound_disposition_and_settlement(monkeypatch, tmp_path, final, outcome):
    binding = {"workspace": str(tmp_path), "project_goal": "deliver", "constraints": {},
               "requirements": {}, "goal": {"goal": "deliver"}}
    monkeypatch.setattr(native, "goal_binding", lambda *args: (("project", "run"), binding))
    monkeypatch.setattr(native, "project_scope", lambda *args: ("project", "run"))
    monkeypatch.setattr(native, "rebase_context", lambda *args: None)
    (tmp_path / "result.txt").write_text("delivered")
    terminal = json.dumps({"veriarbor": "stop", "outcome": "complete", "reason": "done",
                           "requirements": [], "evidence": ["result.txt"]})
    client = Server(terminal if final is None else final, terminal)
    client.context_episode = {"pending": True, "actions": []}

    def check():
        if outcome == "unsettled":
            raise RuntimeError("Native handoff has unsettled tool calls")

    client.assert_rebase_ready = check
    if outcome == "unsettled":
        with pytest.raises(RuntimeError, match="unsettled"):
            native.continue_task(client, "ours", tmp_path, Path("config.json"), "original", goal="root")
    else:
        assert native.continue_task(client, "ours", tmp_path, Path("config.json"), "original", goal="root") == 0
    assert client.methods.count("thread/compact/start") == (outcome == "compact")


def test_continuation_allows_optional_bounded_agent_reason():
    request = {"veriarbor": "continue", "focus": ["goal:root"], "reason": "One test remains"}
    assert native.intent(json.dumps(request), with_reason=True) == (
        "continue", ("goal:root",), "One test remains", None)
    assert native.intent(json.dumps({**request, "reason": "x" * 601})) is None


def test_direct_focus_and_repeated_work_pointer(monkeypatch):
    scopes = []

    def resolve(config, focus, deadline):
        scopes.append(focus)
        return "project", "run"

    monkeypatch.setattr(native, "project_scope", resolve)
    direct = json.dumps({"veriarbor":"compact_continue", "focus":["goal:root", "capability:demo@1"]})
    client = Server(direct, signal("continue"), signal("continue"), "ordinary done")
    deadline = "2026-12-08T18:00:00+08:00"
    native.continue_task(client, "ours", Path("."), Path("config.json"), "FULL ORIGINAL TASK", until=deadline)
    assert client.methods == ["turn/start", "thread/compact/start", "turn/start", "turn/start", "turn/start"]
    assert scopes == [(), ("goal:root", "capability:demo@1"), ("work:job",), ("work:job",)]
    assert all("FULL ORIGINAL TASK" not in prompt for prompt in client.prompts[1:])
    assert all(deadline in prompt for prompt in client.prompts)
    assert "goal:root" in client.prompts[1] and "work:job" in client.prompts[2]
    assert all(native.PROJECT_WORK_INSTRUCTIONS in prompt for prompt in client.prompts[:2])
    assert all(native.PROJECT_WORK_INSTRUCTIONS not in prompt for prompt in client.prompts[2:])


def test_duplicate_native_turn_is_not_replayed(monkeypatch):
    monkeypatch.setattr(native, "project_scope", lambda *args: ("project", "run"))
    client = Server(signal("compact_continue"), signal("compact_continue"), turns=["turn-a", "turn-a"])
    with pytest.raises(RuntimeError,match="reused an issued turn"):
        native.continue_task(client,"ours",Path("."),Path("config.json"),"original")
    assert client.methods.count("thread/compact/start")==1


def test_plain_message_never_triggers_continuation(monkeypatch):
    monkeypatch.setattr(native, "project_scope", lambda *args: ("project", "run"))
    client=Server('Please continue, stage done.')
    native.continue_task(client,"ours",Path("."),Path("config.json"),"original")
    assert client.methods==["turn/start"]


@pytest.mark.parametrize("outcome,expected", [("complete", 0), ("blocked", 1), ("unsupported", 1)])
def test_bound_local_final_is_reassessed_once(monkeypatch, tmp_path, outcome, expected):
    binding = {"workspace": str(tmp_path), "project_goal": "whole result", "constraints": {},
               "requirements": {"R1": {"must": True}}, "goal": {"goal": "whole result"}}
    monkeypatch.setattr(native, "goal_binding", lambda *args: (("project", "run"), binding))
    (tmp_path / "result.txt").write_text("verified evidence")
    assessment = {"veriarbor": "stop", "outcome": outcome, "reason": "checked",
                  "evidence": ["result.txt"]}
    if outcome == "complete":
        assessment["requirements"] = ["R1"]
    client = Server("local experiment complete", json.dumps(assessment))
    assert native.continue_task(client, "ours", tmp_path, Path("config.json"), "original", goal="root") == expected
    assert client.methods == ["turn/start", "turn/start"]
    assert "whole result" in client.prompts[1] and "Reassess" in client.prompts[1]


def test_bound_goal_remains_after_attention_moves_and_compaction_refreshes(monkeypatch, tmp_path):
    original = {"workspace": str(tmp_path), "project_goal": "whole result", "constraints": {},
                "requirements": {}, "goal": {"goal": "original branch"}}
    current = {**original, "goal": {"goal": "revised branch", "agent_update": {"status": "open"}}}
    bindings = iter([original, original, current, current, current])
    monkeypatch.setattr(native, "goal_binding", lambda *args: (("project", "run"), next(bindings)))
    monkeypatch.setattr(native, "project_scope", lambda *args: ("project", "run"))
    (tmp_path / "result.txt").write_text("local result")
    move = json.dumps({"veriarbor": "compact_continue", "focus": ["goal:other"]})
    stop = json.dumps({"veriarbor": "stop", "outcome": "complete", "reason": "local",
                       "evidence": ["result.txt"], "requirements": []})
    client = Server(move, stop, stop)
    assert native.continue_task(client, "ours", tmp_path, Path("config.json"), "original", goal="branch") == 1
    assert client.methods == ["turn/start", "thread/compact/start", "turn/start", "turn/start"]
    assert all(value in client.prompts[1] for value in ("original branch", "revised branch", "goal:other"))


def test_bound_necessary_obligations_cannot_be_replaced(monkeypatch, tmp_path):
    original = {"workspace": str(tmp_path), "project_goal": "whole result", "constraints": {},
                "requirements": {"R1": {"must": True}}, "goal": {"goal": "whole result"}}
    bindings = iter([original, {**original, "requirements": {}}])
    monkeypatch.setattr(native, "goal_binding", lambda *args: (("project", "run"), next(bindings)))
    client = Server("local experiment complete")
    with pytest.raises(RuntimeError, match="obligations changed"):
        native.continue_task(client, "ours", tmp_path, Path("config.json"), "original", goal="root")
    assert client.methods == ["turn/start"]


def test_cross_scope_focus_stops_before_compaction(monkeypatch):
    scopes = iter([("project", "run"), ("project", "other")])
    monkeypatch.setattr(native, "project_scope", lambda *args: next(scopes))
    client = Server(signal("compact_continue"))
    with pytest.raises(RuntimeError, match="scope changed"):
        native.continue_task(client, "ours", Path("."), Path("config.json"), "original")
    assert client.methods == ["turn/start"]


@pytest.mark.parametrize("focus", [[], "goal:root", ["bogus:root"], ["goal:"], [None], ["goal:hi\n"]])
def test_invalid_focus_cannot_request_continuation(focus):
    assert native.intent(json.dumps({"veriarbor":"continue", "focus":focus})) is None


def test_only_initial_scope_can_use_explicitly_uninitialized_config(monkeypatch, tmp_path):
    source = Path(__file__).resolve().parents[1] / "examples" / "local-project.json"
    config = tmp_path / "project.json"
    config.write_bytes(source.read_bytes())
    error = "project store has not started; run start with an existing workspace"

    def uninitialized(command, **kwargs):
        return CompletedProcess(command, 2, json.dumps({
            "status": "BLOCKED", "error_type": "FileNotFoundError", "error": error,
        }))

    monkeypatch.setattr(native.subprocess, "run", uninitialized)
    deadline = time.monotonic() + 30
    assert native.project_scope(config, (), deadline) == ("local-example", "first")
    with pytest.raises(RuntimeError, match="project store has not started"):
        native.project_scope(config, ("goal:root",), deadline)


@pytest.mark.parametrize("new_thread,pending", [("new", {}), ("ours", {}), ("new", {"provider:one": {}})])
def test_rebase_uses_settled_goal_and_fresh_thread(monkeypatch, tmp_path, new_thread, pending):
    binding = {"workspace": str(tmp_path), "project_goal": "Deliver both stages", "constraints": {},
               "requirements": {"R1": {"must": True}}, "goal": {}, "head": {"sha256": "authorized-head"}}
    monkeypatch.setattr(native, "goal_binding", lambda *args: (("project", "run"), binding))
    view = {"project_id": "project", "run_id": "run", "detail": "use", "state_identity": "current-state",
            "state": {"project": binding, "feedback": {"limit": "preserve zero"},
                      "unsettled_execution": pending}}
    monkeypatch.setattr(native, "project_scope", lambda *args, **kwargs: view)
    (tmp_path / "result.txt").write_text("result", encoding="utf-8")
    stop = json.dumps({"veriarbor": "stop", "outcome": "complete", "reason": "Both stages passed",
                       "evidence": ["result.txt"], "requirements": ["R1"]})

    class RebaseServer(Server):
        def turn_end(self, thread, expected=None, *, compact=False):
            assert thread == ("ours" if len(self.prompts) == 1 else "new")
            return next(self.finals)

        def start_thread(self, cwd):
            self.methods.append("thread/start")
            return new_thread

        def assert_rebase_ready(self):
            assert len(self.prompts) == 1

    client = RebaseServer(signal("rebase_continue"), stop)
    deadline = "2026-12-08T18:00:00+08:00"
    call = lambda: native.continue_task(client, "ours", tmp_path, Path("config.json"),
                                       "original task", until=deadline, goal="root")
    if pending or new_thread == "ours":
        with pytest.raises(RuntimeError, match="settled project execution" if pending else "reused an issued thread"):
            call()
        assert client.methods == (["turn/start"] if pending else ["turn/start", "thread/start"])
    else:
        assert call() == 0
        assert client.methods == ["turn/start", "thread/start", "turn/start"]
        assert all(value in client.prompts[1] for value in
                   ("original task", "preserve zero", "authorized-head", "R1", deadline))


def test_initial_projection_separates_root_binding_from_active_focus(monkeypatch, tmp_path):
    binding = {"workspace": str(tmp_path), "project_goal": "Deliver all requirements", "constraints": {},
               "requirements": {"R1": {"must": True}}, "goal": {}, "head": None}
    monkeypatch.setattr(native, "goal_binding", lambda *args: (("project", "run"), binding))
    calls = []

    def view(config, focus, deadline, *, return_view, projection):
        calls.append((focus, projection))
        return {"project_id": "project", "run_id": "run", "detail": projection,
                "state_identity": "verified", "state": {"project": binding, "nodes": {"report": "callable"}}}

    monkeypatch.setattr(native, "project_scope", view)
    (tmp_path / "evidence.txt").write_text("verified")
    terminal = json.dumps({"veriarbor": "stop", "outcome": "complete", "reason": "fulfilled",
                           "evidence": ["evidence.txt"], "requirements": ["R1"]})
    client = Server(terminal)
    assert native.continue_task(client, "ours", tmp_path, tmp_path / "config.json", "Original",
                                goal="root", initial_focus=("capability:report",)) == 0
    assert calls == [(('capability:report',), 'use')]
    assert all(value in client.prompts[0] for value in ('Original', 'Deliver all requirements', 'R1', 'callable'))


def test_native_feedback_index_preserves_exact_pointer_and_selected_limits():
    feedback = {
        "other": {"summary": "Historical finding", "ref": {"path": "other", "sha256": "old"},
                  "applies_to": {"cap": "v1"}, "reason": "Full historical text"},
        "current": {"ref": {"path": "current", "sha256": "live"},
                    "observation": {"limitations": ["Identity after full occlusion is unknown"]}},
    }
    view = {"state_identity": "original", "state": {"feedback": feedback, "requirements": {"R1": "yes"}}}
    wire = native.native_project_view(view, ("current",))
    assert wire["state"]["requirements"] == view["state"]["requirements"]
    assert wire["state"]["feedback"] == {"current": feedback["current"]}
    assert wire["state"]["feedback_index"]["other"] == {
        key: feedback["other"][key] for key in ("summary", "ref", "applies_to")}
    assert "other" in view["state"]["feedback"]
    with pytest.raises(ValueError, match="unavailable.*outside"):
        native.native_project_view(view, ("outside",))


def test_native_assignment_locks_only_identical_active_task(tmp_path):
    from cgkn.artifacts.locking import LockBusy

    project = {"run_root": str(tmp_path), "project_id": "project", "run_id": "run"}
    identity, first = native.native_assignment_lock(project, "root", "same task")
    with first:
        duplicate, duplicate_lock = native.native_assignment_lock(project, "root", "same task")
        assert duplicate == identity
        with pytest.raises(LockBusy):
            with duplicate_lock:
                pytest.fail("duplicate active assignment entered")
        _, independent = native.native_assignment_lock(project, "root", "independent verification")
        with independent:
            pass
    _, resume = native.native_assignment_lock(project, "root", "same task")
    with resume:
        pass


@pytest.mark.parametrize("change", ["none", "artifact", "fresh"])
def test_rebase_reuses_only_delivered_checkpoint(monkeypatch, tmp_path, change):
    binding = {"workspace": str(tmp_path), "project_goal": "Deliver", "constraints": {},
               "requirements": {}, "goal": {}, "head": None}
    monkeypatch.setattr(native, "goal_binding", lambda *args: (("project", "run"), binding))
    reads = []

    def current_view(*args):
        reads.append(args[1])
        return {"detail": "use", "state_identity": "same", "state": {"project": binding}}

    monkeypatch.setattr(native, "rebase_context", current_view)

    class RebaseServer(Server):
        def turn_end(self, thread, expected=None, *, compact=False):
            return next(self.finals)

        def start_thread(self, cwd):
            self.methods.append("thread/start")
            return f"fresh-{self.methods.count('thread/start')}"

        def assert_rebase_ready(self):
            pass

    checkpoint = tmp_path / "checkpoint.txt"
    checkpoint.write_bytes(b"first")
    ref = {"path": str(checkpoint), "sha256": native.hashlib.sha256(b"first").hexdigest()}
    request = {"veriarbor": "rebase_continue", "focus": ["work:task"],
               "reason": "read settled result", "replay_handoff": ref}
    next_request = dict(request)
    if change == "artifact":
        replacement = tmp_path / "updated.txt"
        replacement.write_bytes(b"second")
        next_request["replay_handoff"] = {
            "path": str(replacement), "sha256": native.hashlib.sha256(b"second").hexdigest()}
    if change == "fresh":
        next_request.pop("replay_handoff")
    terminal = '{"veriarbor":"stop","outcome":"blocked","reason":"Waiting","evidence":["checkpoint.txt"]}'
    client = RebaseServer(json.dumps(request), json.dumps(next_request), terminal)
    assert native.continue_task(client, "ours", tmp_path, Path("config.json"), "original", goal="root") == 1
    assert client.methods.count("thread/start") == (1 if change == "none" else 2)
    assert reads == [("work:task",)] * 2
    assert ("Continue in this thread" in client.prompts[-1]) == (change == "none")


@pytest.mark.parametrize("accepted", [False, True])
def test_assignment_can_finish_only_with_caller_acceptance(monkeypatch, tmp_path, accepted):
    binding = {"workspace": str(tmp_path), "project_goal": "Deliver", "constraints": {},
               "requirements": {"R1": {}}, "goal_id": "root", "goal": {"agent_update": {"status": "open"}}}
    monkeypatch.setattr(native, "goal_binding", lambda *args: (("project", "run"), binding))
    proof = tmp_path / "consumer.json"
    proof.write_bytes(b"independent receipt")
    refs = [{"path": str(proof), "sha256": native.hashlib.sha256(proof.read_bytes()).hexdigest()}]
    manifest = {"id": "local", "inputs": refs, "acceptance": refs if accepted else []}
    client = Server('{"veriarbor":"finish_assignment"}')
    client.assert_rebase_ready = lambda: None
    path, record = native.assignment_record(manifest, "lock", tmp_path, "task", (),
                                            ("project", "run"), binding, float("inf"))
    assert native.continue_task(client, "ours", tmp_path, Path("config.json"), "task",
                                goal="root", settlement=(path, record)) == (0 if accepted else 1)
    assert path.exists() == accepted
    if accepted:
        assert json.loads(path.read_bytes())["next_action"] == "end_assignment"
        assert binding["goal"]["agent_update"]["status"] == "open"
        proof.write_bytes(b"changed")
        with pytest.raises(ValueError, match="artifact changed"):
            native.assignment_record(manifest, "lock", tmp_path, "task", (),
                                     ("project", "run"), binding, float("inf"))


def test_rebase_waits_for_observed_native_delegate_and_process():
    client = native.AppServer.__new__(native.AppServer)
    client.open_items, client.open_processes, client.uncertain_calls, client.agents = set(), set(), set(), {}
    command = {"type": "commandExecution", "id": "exec", "processId": "pty", "status": "completed"}
    delegate = {"type": "collabAgentToolCall", "id": "spawn", "status": "completed",
                "receiverThreadIds": ["child"], "agentsStates": {"child": {"status": "running"}}}
    for item in (command, delegate):
        client._observe_item("item/completed", "ours", "one", item)
    with pytest.raises(RuntimeError, match="unsettled"):
        client.assert_rebase_ready()
    client._observe_item("item/completed", "ours", "two", {**command, "exitCode": 0})
    with pytest.raises(RuntimeError, match="unsettled"):
        client.assert_rebase_ready()
    client._observe_item("item/completed", "ours", "two",
                         {**delegate, "agentsStates": {"child": {"status": "completed"}}})
    client.assert_rebase_ready()


def test_implementation_only_clock_respects_bound_goal_status():
    from veriarbor.codex_native import _role_clock_eligible

    capability = {"kind": "capability", "id": "extract", "goal_refs": ["source"]}
    goal = {"kind": "goal", "id": "source", "status": "active"}
    rows = {"capability:extract": capability, "goal:source": goal}

    assert _role_clock_eligible(rows, ("implementation:extract",))
    assert not _role_clock_eligible(rows, ("implementation:missing",))
    goal["status"] = "completed"
    assert not _role_clock_eligible(rows, ("implementation:extract",))
