"""Optional, project-scoped continuation through the native Codex App Server."""

import argparse
import json
import queue
import subprocess
import sys
from collections import deque
from datetime import datetime, timezone
from pathlib import Path
from threading import Thread
from time import monotonic


INSTRUCTIONS = """You own this task until complete, blocked or stopped. Work normally using native tools.
At a useful boundary, record any durable changes in the existing project authorities.
If work should continue, end the turn with a final message containing only
{"veriarbor":"compact_continue","focus":["goal:goal-id","capability:capability-id"]} to request
native compaction and continuation, or use "continue" to continue without compaction.
Use existing goal, node, capability or Work selectors relevant to the next action.
Choose the next work yourself, within the original authorization and deadline.
An ordinary final message, failure or interruption ends automatic continuation.
No phase signal is needed while working inside an active turn."""


def valid_selector(selector):
    if not isinstance(selector, str):
        return False
    kind, _, key = selector.partition(":")
    return (kind in {"goal", "node", "capability", "work"} and bool(key)
            and key == key.strip() and not any(ord(char) < 32 for char in key))


def intent(text):
    try:
        value = json.loads(text)
    except (TypeError, ValueError):
        return None
    if not isinstance(value, dict) or value.get("veriarbor") not in ("continue", "compact_continue"):
        return None
    if value.keys() == {"veriarbor", "focus"}:
        focus = value["focus"]
    elif value.keys() == {"veriarbor", "work_id"} and isinstance(value["work_id"], str):
        focus = [f"work:{value['work_id']}"]
    else:
        return None
    if not isinstance(focus, list) or not focus or not all(map(valid_selector, focus)):
        return None
    return value["veriarbor"], tuple(dict.fromkeys(focus))


class AppServer:
    def __init__(self, process, deadline, evidence):
        self.process = process
        self.deadline = deadline
        self.evidence = evidence
        self.messages = queue.Queue()
        self.pending = deque()
        self.settled = set()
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
                self.log("usage", thread=thread, turn=active, usage=params["tokenUsage"])
            if active is None:
                continue
            if method in ("item/started", "item/completed") and params.get("turnId") == active:
                item = params["item"]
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
                for item in sorted(completed_items):
                    self.log("native_compaction_completed", thread=thread, turn=active, item=item)
                return final


def project_scope(config, focus, deadline):
    remaining = deadline - monotonic()
    if remaining <= 0:
        raise TimeoutError("Authorized runtime window elapsed")
    command = [sys.executable, "-X", "utf8", "-m", "veriarbor", "status", "--config", str(config)]
    for selector in focus:
        command.extend(("--focus", selector))
    response = subprocess.run(
        command,
        capture_output=True, text=True, encoding="utf-8", timeout=remaining,
    )
    view = json.loads(response.stdout)
    if response.returncode:
        error = view.get("error", "Ordinary project status failed")
        if (not focus and view.get("error_type") == "FileNotFoundError" and error in {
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
    return view["project_id"], view["run_id"]


def continue_task(server, thread, cwd, config, original_task, *, until=None):
    issued_turns = set()
    scope = project_scope(config, (), server.deadline)
    instructions = INSTRUCTIONS
    if until is not None:
        instructions += f"\nThe authorized runtime deadline is {until}."
    prompt = original_task + "\n\n" + instructions
    while True:
        result = server.call("turn/start", {"threadId": thread, "cwd": str(cwd),
                              "input": [{"type": "text", "text": prompt}]})
        turn = result["turn"]["id"]
        if turn in issued_turns:
            raise RuntimeError("Native App Server reused an issued turn ID")
        issued_turns.add(turn)
        request = intent(server.turn_end(thread, turn))
        if request is None:
            server.log("stopped", reason="no continuation intent")
            return
        action, focus = request
        project, run = project_scope(config, focus, server.deadline)
        if scope != (project, run):
            raise RuntimeError("Project scope changed during continuation")
        server.log("continuation_requested", action=action, focus=focus, project=project, run=run,
                   thread=thread, turn=turn)
        if action == "compact_continue":
            server.call("thread/compact/start", {"threadId": thread})
            server.turn_end(thread, compact=True)
        prompt = ("Continue the same authorized task using this conversation and its original constraints. "
                  f"Read ordinary VeriArbor status for project {project!r}, run {run!r}, "
                  f"config {str(config)!r}, with these focus selectors: {json.dumps(focus)}. "
                  f"Use current project evidence to decide your next action.\n\n{instructions}")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--task", type=Path, required=True)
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
                                       text=True, encoding="utf-8")
            server = AppServer(process, deadline, evidence)
            try:
                server.call("initialize", {"clientInfo": {"name": "veriarbor-native", "version": "1"}})
                server.send({"method": "initialized"})
                thread = server.call("thread/start", {"cwd": str(cwd)})["thread"]["id"]
                server.log("started", thread=thread, project=project["project_id"], deadline=args.until)
                continue_task(server, thread, cwd, config, task, until=args.until)
            except KeyboardInterrupt:
                server.log("stopped", reason="client interrupted")
                return 130
            except (RuntimeError, TimeoutError, OSError, ValueError, KeyError, subprocess.SubprocessError) as exc:
                server.log("stopped", reason=str(exc))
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
