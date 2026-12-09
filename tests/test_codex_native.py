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
        "continue", ("goal:root",), "One test remains")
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
