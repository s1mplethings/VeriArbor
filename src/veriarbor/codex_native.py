"""Optional, project-scoped continuation through the native Codex App Server."""

import argparse
import hashlib
import json
import os
import queue
import subprocess
import sys
from collections import deque
from datetime import datetime, timezone
from pathlib import Path
from threading import Thread
from time import monotonic

from .resource_sample import LIVE_EVIDENCE_ENV, compaction_sample


INSTRUCTIONS = """You own this task until complete, blocked or stopped. Work normally using native tools.
At a useful boundary, record any durable changes in the existing project authorities.
If work should continue, end the turn with a final message containing only
{"veriarbor":"compact_continue","focus":["goal:goal-id","capability:capability-id"]} to request
native compaction and continuation, or use "continue" to continue without compaction.
At a settled work boundary you can run `python -m veriarbor.resource_sample --live`
for measured usage before choosing. Optionally add a short "reason" to the same JSON
with the remaining work and any observations that affected your choice.
Use existing goal, node, capability or Work selectors relevant to the next action.
Choose the next work yourself, within the original authorization and deadline.
An ordinary final message, failure or interruption ends automatic continuation.
No phase signal is needed while working inside an active turn."""

BOUND_INSTRUCTIONS = """The caller's bound goal is your ongoing objective. The focus is your current attention.
Choose research, tools and delegation yourself within existing permissions and the original deadline.
Keep the original obligations visible when goals evolve. A local result does not close the bound goal.
Delegate a named related goal and its evidence to each independent Agent as appropriate.
Use "rebase_continue" with the same focus format to start a fresh thread from the
project's current trees and original task. At a useful work boundary, save relevant
capabilities, applicable counterexamples and unfinished work. Settle active tools,
background processes, delegated Agents and external calls before requesting rebase.
For a terminal assessment, return only JSON:
{"veriarbor":"stop","outcome":"complete","reason":"How the goal and its necessary requirements are met","evidence":["workspace-relative-file"],"requirements":["necessary-requirement-id"]}
Use an empty requirements list when there are no applicable necessary identifiers. For "blocked"
or "no_viable_path", omit requirements and explain the remaining goal gaps and evidence.
A plain or unsupported final answer causes at most one automatic reassessment without an explicit
continue. Completion here is your own assessment. Formal acceptance has its existing authority."""


def valid_selector(selector):
    if not isinstance(selector, str):
        return False
    kind, _, key = selector.partition(":")
    return (kind in {"goal", "node", "capability", "work"} and bool(key)
            and key == key.strip() and not any(ord(char) < 32 for char in key))


def intent(text, *, with_reason=False):
    try:
        value = json.loads(text)
    except (TypeError, ValueError):
        return None
    if not isinstance(value, dict) or value.get("veriarbor") not in (
            "continue", "compact_continue", "rebase_continue"):
        return None
    reason = value.pop("reason", "")
    if not isinstance(reason, str) or len(reason) > 600:
        return None
    if value.keys() == {"veriarbor", "focus"}:
        focus = value["focus"]
    elif value.keys() == {"veriarbor", "work_id"} and isinstance(value["work_id"], str):
        focus = [f"work:{value['work_id']}"]
    else:
        return None
    if not isinstance(focus, list) or not focus or not all(map(valid_selector, focus)):
        return None
    request = value["veriarbor"], tuple(dict.fromkeys(focus))
    return (*request, reason.strip()) if with_reason else request


class AppServer:
    def __init__(self, process, deadline, evidence):
        self.process = process
        self.deadline = deadline
        self.evidence = evidence
        self.messages = queue.Queue()
        self.pending = deque()
        self.settled = set()
        self.open_items = set()
        self.open_processes = set()
        self.uncertain_calls = set()
        self.agents = {}
        self.thread_settings = None
        self.rollouts = {}
        self.number = 0
        Thread(target=self._read, daemon=True).start()

    def _read(self):
        try:
            for line in self.process.stdout:
                self.messages.put(json.loads(line))
        except (ValueError, OSError) as exc:
            self.messages.put(exc)
        finally:
            self.messages.put(EOFError("Native App Server closed"))

    def send(self, packet):
        if monotonic() >= self.deadline:
            raise TimeoutError("Authorized runtime window elapsed")
        self.process.stdin.write(json.dumps(packet) + "\n")
        self.process.stdin.flush()

    def _next(self):
        remaining = self.deadline - monotonic()
        if remaining <= 0:
            raise TimeoutError("Authorized runtime window elapsed")
        try:
            item = self.messages.get(timeout=remaining)
        except queue.Empty:
            raise TimeoutError("Authorized runtime window elapsed") from None
        if isinstance(item, Exception):
            raise RuntimeError(str(item))
        return item

    def call(self, method, params):
        self.number += 1
        index = self.number
        self.send({"id": index, "method": method, "params": params})
        while True:
            event = self._next()
            if "id" in event and event.get("method"):
                raise RuntimeError(f"Native server needs client interaction: {event['method']}")
            if event.get("id") == index and "method" not in event:
                if "error" in event:
                    raise RuntimeError(f"{method}: {event['error']}")
                return event.get("result", {})
            self.pending.append(event)

    def log(self, name, **info):
        row = {"time": datetime.now(timezone.utc).isoformat(), "event": name, **info}
        self.evidence.write(json.dumps(row, ensure_ascii=False) + "\n")
        self.evidence.flush()
        print(json.dumps(row, ensure_ascii=False), flush=True)

    def start_thread(self, cwd):
        response = self.call("thread/start", {"cwd": str(cwd)})
        thread = response["thread"]
        if thread.get("turns"):
            raise RuntimeError("Native thread/start returned existing history")
        settings = {key: response[key] for key in (
            "cwd", "sandbox", "activePermissionProfile", "approvalPolicy", "approvalsReviewer",
            "model", "modelProvider", "reasoningEffort", "serviceTier") if key in response}
        if self.thread_settings is not None and (settings != self.thread_settings or
                not {"cwd", "sandbox", "approvalPolicy"} <= settings.keys()):
            raise RuntimeError("Native Runtime settings could not be preserved during rebase")
        self.thread_settings = settings
        thread_id = thread["id"]
        if isinstance(thread.get("path"), str) and Path(thread["path"]).is_absolute():
            self.rollouts[thread_id] = thread["path"]
            self.log("native_rollout", thread=thread_id, path=thread["path"])
        return thread_id

    def assert_rebase_ready(self):
        unsettled = {key: status for key, status in self.agents.items()
                     if status not in {"completed", "shutdown"}}
        if self.open_items or self.open_processes or self.uncertain_calls or unsettled:
            raise RuntimeError("Native handoff has unsettled tool calls or delegated Agents")

    def _observe_item(self, method, thread, turn, item):
        kind = item["type"]
        if kind not in {"commandExecution", "mcpToolCall", "dynamicToolCall", "collabAgentToolCall"}:
            return
        key = thread, turn, item["id"]
        if method == "item/started":
            self.open_items.add(key)
            return
        self.open_items.discard(key)
        if kind == "commandExecution" and (process := item.get("processId")):
            if item.get("exitCode") is None and item.get("status") != "declined":
                self.open_processes.add((thread, process))
            else:
                self.open_processes.discard((thread, process))
        if kind in {"mcpToolCall", "dynamicToolCall", "collabAgentToolCall"} and item.get("status") != "completed":
            self.uncertain_calls.add(key)
        if kind == "collabAgentToolCall":
            states = item.get("agentsStates", {})
            for child in item.get("receiverThreadIds", ()):
                self.agents[child] = states.get(child, {}).get("status", "unknown")
            for child, state in states.items():
                self.agents[child] = state.get("status", "unknown")

    def turn_end(self, thread, expected=None, *, compact=False):
        if (thread, expected) in self.settled:
            raise RuntimeError("Native App Server reused a settled turn ID")
        final = None
        started_items = set()
        completed_items = set()
        received_messages = set()
        active = expected
        while True:
            event = self.pending.popleft() if self.pending else self._next()
            method, params = event.get("method"), event.get("params", {})
            if "id" in event and method:
                raise RuntimeError(f"Native server needs client interaction: {method}")
            if params.get("threadId") != thread:
                continue
            if method == "turn/started" and compact and active is None:
                candidate = params["turn"]["id"]
                if (thread, candidate) not in self.settled:
                    active = candidate
            if method == "thread/tokenUsage/updated" and params.get("turnId") == active:
                self.log("usage", thread=thread, turn=active, usage=params["tokenUsage"], compaction=compact)
            if active is None:
                continue
            if method in ("item/started", "item/completed") and params.get("turnId") == active:
                item = params["item"]
                self._observe_item(method, thread, active, item)
                if compact and item["type"] == "contextCompaction":
                    if method == "item/started":
                        started_items.add(item["id"])
                    elif item["id"] in started_items:
                        completed_items.add(item["id"])
                if not compact and method == "item/completed" and item["type"] == "agentMessage":
                    message_id = item["id"]
                    if message_id not in received_messages and item.get("phase") in (None, "final_answer"):
                        final = item.get("text")
                        received_messages.add(message_id)
            if method == "turn/completed" and params["turn"]["id"] == active:
                status = params["turn"]["status"]
                self.settled.add((thread, active))
                self.log("turn_completed", thread=thread, turn=active, status=status)
                if status != "completed" or (compact and not completed_items):
                    raise RuntimeError(f"Native turn lacked successful completion: {status}")
                if completed_items:
                    observation = compaction_sample(getattr(self, "rollouts", {}).get(thread), thread, active)
                    for item in sorted(completed_items):
                        self.log("native_compaction_completed", thread=thread, turn=active,
                                 item=item, observation=observation)
                return final


def project_scope(config, focus, deadline, *, return_view=False, resources=False):
    remaining = deadline - monotonic()
    if remaining <= 0:
        raise TimeoutError("Authorized runtime window elapsed")
    command = [sys.executable, "-X", "utf8", "-m", "veriarbor", "status", "--config", str(config)]
    for selector in focus:
        command.extend(("--focus", selector))
    if resources:
        command.append("--resources")
    response = subprocess.run(
        command,
        capture_output=True, text=True, encoding="utf-8", timeout=remaining,
    )
    view = json.loads(response.stdout)
    if response.returncode:
        error = view.get("error", "Ordinary project status failed")
        if (not return_view and not focus and view.get("error_type") == "FileNotFoundError" and error in {
                "project store has not started; run start with an existing workspace",
                "project has not started; run start",
        }):
            # The initial turn can initialize the configured project. A continuation
            # still requires an initialized status view with matching focus and scope.
            from cgkn.state.goal_config import read_goal_config_file

            initial = read_goal_config_file(config, audit=False)
            return initial["project_id"], initial["run_id"]
        raise RuntimeError(error)
    if view["scope"] != list(focus):
        raise RuntimeError("Project status did not resolve the requested focus")
    if return_view:
        return view
    return view["project_id"], view["run_id"]


def goal_binding(config, goal, deadline):
    view = project_scope(config, (f"goal:{goal}",), deadline, return_view=True)
    state = view["state"]
    target = state["goals"][goal]
    requirements = {key: row for key, row in state["requirements"].items()
                    if row.get("must") and (goal == "root" or key in target.get("requirement_refs", []))}
    parents = []
    seen = {goal}
    parent = target.get("parent_goal_id")
    while parent and parent not in seen and parent in state["goals"]:
        ancestor = state["goals"][parent]
        if ancestor.get("agent_update", {}).get("status") == "retired":
            raise RuntimeError("Bound goal has a retired ancestor")
        parents.append({key: ancestor[key] for key in ("id", "goal", "requirement_refs") if key in ancestor})
        seen.add(parent)
        parent = ancestor.get("parent_goal_id")
    if parent:
        raise RuntimeError("Bound goal has invalid ancestry")
    description = {key: target[key] for key in ("goal", "requirement_refs", "parent_goal_id") if key in target}
    if update := target.get("agent_update"):
        description["agent_update"] = {key: update[key] for key in ("summary", "reason", "status", "ref")
                                       if key in update}
    return (view["project_id"], view["run_id"]), {
        "goal_id": goal, "project_goal": state["project"]["goal"],
        "goal": description,
        "ancestors": parents, "requirements": requirements,
        "constraints": state["project"]["constraints"], "workspace": state["project"]["workspace"],
        "head": state["project"]["head"],
    }


def disposition(text, cwd, binding, original, deadline):
    """Validate the settled turn's self-assessment and identify its local evidence."""
    try:
        value = json.loads(text)
    except (TypeError, ValueError):
        return None
    if not isinstance(value, dict) or value.get("veriarbor") != "stop":
        return None
    outcome = value.get("outcome")
    keys = {"veriarbor", "outcome", "reason", "evidence"}
    if outcome == "complete":
        keys.add("requirements")
    if (value.keys() != keys or outcome not in ("complete", "blocked", "no_viable_path")
            or not isinstance(value["reason"], str) or not value["reason"].strip()
            or not isinstance(value["evidence"], list) or not value["evidence"]):
        return None
    if outcome == "complete":
        requirements = value["requirements"]
        status = binding["goal"].get("agent_update", {}).get("status")
        if (status in {"open", "in_progress", "blocked", "retired"}
                or not isinstance(requirements, list) or not all(isinstance(key, str) for key in requirements)
                or set(requirements) != original["requirements"].keys()):
            return None
    evidence = []
    workspace = cwd.resolve()
    for name in value["evidence"]:
        if not isinstance(name, str) or not name.strip():
            return None
        relative = Path(name)
        path = (workspace / relative).resolve()
        if relative.anchor or not path.is_relative_to(workspace) or not path.is_file():
            return None
        with path.open("rb") as stream:
            digest = hashlib.sha256()
            for block in iter(lambda: stream.read(65536), b""):
                if monotonic() >= deadline:
                    raise TimeoutError("Authorized runtime window elapsed")
                digest.update(block)
        evidence.append({"path": path.relative_to(workspace).as_posix(), "sha256": digest.hexdigest()})
    return {"outcome": outcome, "reason": value["reason"], "evidence": evidence}


def refresh_binding(config, goal, deadline, scope, original):
    current_scope, binding = goal_binding(config, goal, deadline)
    if current_scope != scope or any(binding[key] != original[key]
                                      for key in ("workspace", "project_goal", "requirements", "constraints")):
        raise RuntimeError("Bound project identity or obligations changed during continuation")
    if binding.get("head") != original.get("head"):
        raise RuntimeError("Bound Project Head changed during continuation")
    if binding["goal"].get("agent_update", {}).get("status") == "retired":
        raise RuntimeError("Bound goal was retired during continuation")
    return binding


def rebase_context(config, focus, deadline, scope, binding):
    view = project_scope(config, focus, deadline, return_view=True, resources=True)
    if (view["project_id"], view["run_id"]) != scope:
        raise RuntimeError("Project scope changed during rebase")
    state = view["state"]
    project = state["project"]
    if (project["workspace"], project["head"], project["constraints"]) != (
            binding["workspace"], binding["head"], binding["constraints"]):
        raise RuntimeError("Project authorization or Head changed during rebase")
    if state.get("unsettled_execution"):
        raise RuntimeError("Rebase requires settled project execution and Provider effects")
    return view


def continue_task(server, thread, cwd, config, original_task, *, until=None, goal=None):
    issued_turns = set()
    issued_threads = {thread}
    rebase_from = None
    original = None
    binding = None
    reassessed = False
    if goal is None:
        scope = project_scope(config, (), server.deadline)
    else:
        scope, original = goal_binding(config, goal, server.deadline)
        if Path(original["workspace"]).resolve() != cwd.resolve():
            raise RuntimeError("Bound goal workspace differs from the configured Runtime workspace")
        if original["goal"].get("agent_update", {}).get("status") == "retired":
            raise RuntimeError("Cannot launch against a retired goal")
        binding = original
        server.log("goal_bound", thread=thread, project=scope[0], run=scope[1], goal=goal)
    instructions = INSTRUCTIONS
    if original is not None:
        instructions = instructions.replace(
            "An ordinary final message, failure or interruption ends automatic continuation.\n", "")
        instructions += "\n\n" + BOUND_INSTRUCTIONS
    if until is not None:
        instructions += f"\nThe authorized runtime deadline is {until}."
    prompt = original_task + "\n\n" + instructions
    focus = (f"goal:{goal}",) if goal else ()
    while True:
        if binding is not None:
            goal_context = {"original": original, "current": binding} if binding != original else {"current": binding}
            prompt += "\n\nBound goal and obligations: " + json.dumps(goal_context, ensure_ascii=False)
        result = server.call("turn/start", {"threadId": thread, "cwd": str(cwd),
                              "input": [{"type": "text", "text": prompt}]})
        turn = result["turn"]["id"]
        if turn in issued_turns:
            raise RuntimeError("Native App Server reused an issued turn ID")
        issued_turns.add(turn)
        server.log("native_turn_started", thread=thread, turn=turn, goal=goal, focus=focus)
        final = server.turn_end(thread, turn)
        if rebase_from is not None:
            server.log("native_rebase_completed", thread=thread, previous_thread=rebase_from,
                       turn=turn, project=scope[0], run=scope[1], goal=goal)
            rebase_from = None
        request = intent(final, with_reason=True)
        if goal is not None:
            binding = refresh_binding(config, goal, server.deadline, scope, original)
        if request is None:
            if goal is None:
                server.log("stopped", reason="no continuation intent")
                return 0
            stopped = disposition(final, cwd, binding, original, server.deadline)
            if stopped:
                server.log("stopped", goal=goal, turn=turn, acceptance_authority=False, **stopped)
                return 0 if stopped["outcome"] == "complete" else 1
            if reassessed:
                server.log("stopped", goal=goal, turn=turn, outcome="incomplete", acceptance_authority=False,
                           reason="No supported goal disposition after reassessment")
                return 1
            reassessed = True
            server.log("goal_reassessment_requested", goal=goal, thread=thread, turn=turn)
            prompt = ("The previous turn settled without a supported disposition. Reassess the current "
                      "bound goal and its remaining obligations, then do useful work or report an evidenced "
                      "disposition. Select your own next focus.\n\n" + instructions)
            continue
        reassessed = False
        action, focus, reason = request
        if action == "rebase_continue":
            if binding is None:
                raise RuntimeError("rebase_continue requires an authorized bound goal")
            server.assert_rebase_ready()
            rebase_context(config, focus, server.deadline, scope, binding)
            previous = thread
            thread = server.start_thread(cwd)
            if thread in issued_threads:
                raise RuntimeError("Native App Server reused an issued thread ID")
            issued_threads.add(thread)
            binding = refresh_binding(config, goal, server.deadline, scope, original)
            view = rebase_context(config, focus, server.deadline, scope, binding)
            rebase_from = previous
            server.log("native_rebase_started", thread=thread, previous_thread=previous, previous_turn=turn,
                       project=scope[0], run=scope[1], goal=goal, focus=focus, head=binding["head"],
                       deadline=until, context_identity=view["state_identity"], reason=reason,
                       task_sha256=hashlib.sha256(original_task.encode("utf-8")).hexdigest())
            prompt = ("Resume this authorized task at the settled phase boundary. Use the current focused "
                      "project state below to identify remaining work and reuse the existing results. "
                      "The original task describes the whole assignment.\n\n"
                      f"{original_task}\n\n{instructions}\n\nProject config: {config}\n\n"
                      f"Current project context: {json.dumps(view, ensure_ascii=False)}")
            continue
        project, run = project_scope(config, focus, server.deadline)
        if scope != (project, run):
            raise RuntimeError("Project scope changed during continuation")
        server.log("continuation_requested", action=action, focus=focus, project=project, run=run,
                   thread=thread, turn=turn, goal=goal, reason=reason)
        if action == "compact_continue":
            server.log("native_compaction_requested", thread=thread, previous_turn=turn, goal=goal, focus=focus)
            server.call("thread/compact/start", {"threadId": thread})
            server.turn_end(thread, compact=True)
            if goal is not None:
                binding = refresh_binding(config, goal, server.deadline, scope, original)
        prompt = ("Continue the same authorized task using this conversation and its original constraints. "
                  f"Read ordinary VeriArbor status for project {project!r}, run {run!r}, "
                  f"config {str(config)!r}, with these focus selectors: {json.dumps(focus)}. "
                  f"Use current project evidence to decide your next action.\n\n{instructions}")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--task", type=Path, required=True)
    parser.add_argument("--goal", help="existing goal ID bound for the authorized task")
    parser.add_argument("--evidence", type=Path, required=True)
    parser.add_argument("--until", required=True, help="unchanged ISO-8601 deadline with offset")
    args = parser.parse_args(argv)
    process = None
    try:
        end = datetime.fromisoformat(args.until)
        if end.tzinfo is None or end <= datetime.now(timezone.utc):
            raise ValueError("Provide a future deadline with timezone")
        deadline = monotonic() + (end - datetime.now(timezone.utc)).total_seconds()
        config = args.config.resolve(strict=True)
        from cgkn.state.goal_config import read_goal_config_file

        project = read_goal_config_file(config, audit=False)
        cwd = Path(project["inputs_and_workspace"]["workspace"])
        task = args.task.read_text(encoding="utf-8-sig")
        with args.evidence.open("x", encoding="utf-8") as evidence:
            process = subprocess.Popen(["codex", "app-server", "--stdio"], cwd=cwd,
                                       stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                       text=True, encoding="utf-8",
                                       env={**os.environ, LIVE_EVIDENCE_ENV: str(args.evidence.resolve())})
            server = AppServer(process, deadline, evidence)
            try:
                server.call("initialize", {"clientInfo": {"name": "veriarbor-native", "version": "1"}})
                server.send({"method": "initialized"})
                thread = server.start_thread(cwd)
                server.log("started", thread=thread, project=project["project_id"], deadline=args.until,
                           model=server.thread_settings.get("model"),
                           reasoning=server.thread_settings.get("reasoningEffort"))
                return continue_task(server, thread, cwd, config, task, until=args.until, goal=args.goal)
            except KeyboardInterrupt:
                server.log("stopped", reason="client interrupted", goal=args.goal, outcome="interrupted")
                return 130
            except (RuntimeError, TimeoutError, OSError, ValueError, KeyError, subprocess.SubprocessError) as exc:
                server.log("stopped", reason=str(exc), goal=args.goal, outcome="incomplete")
                return 1
    except (OSError, ValueError, KeyError) as exc:
        print(str(exc), file=sys.stderr)
        return 1
    finally:
        if process is not None and process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
