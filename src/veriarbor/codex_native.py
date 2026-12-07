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
At a useful boundary, first save the current facts, remaining work and evidence in an existing
VeriArbor Work (or create one if needed). End the turn with a final message containing only
{"veriarbor":"compact_continue","work_id":"the-work-id"} to request native compaction and continuation,
or {"veriarbor":"continue","work_id":"the-work-id"} to continue without compaction.
Use a fresh Work revision with an in_progress status for each request. Choose the next work yourself.
An ordinary final message, failure or interruption ends automatic continuation.
No phase signal is needed while working inside an active turn."""


def intent(text):
    try:
        value = json.loads(text)
    except (TypeError, ValueError):
        return None
    if (not isinstance(value, dict) or value.keys() != {"veriarbor", "work_id"}
            or value["veriarbor"] not in ("continue", "compact_continue")
            or not isinstance(value["work_id"], str) or not value["work_id"]
            or any(char in value["work_id"] for char in (":", "\n", "\r"))):
        return None
    return value["veriarbor"], value["work_id"]


class AppServer:
    def __init__(self, process, deadline, evidence):
        self.process = process
        self.deadline = deadline
        self.evidence = evidence
        self.messages = queue.Queue()
        self.pending = deque()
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
        final = None
        compact_item = None
        completed = False
        active = expected
        while True:
            event = self.pending.popleft() if self.pending else self._next()
            method, params = event.get("method"), event.get("params", {})
            if "id" in event and method:
                raise RuntimeError(f"Native server needs client interaction: {method}")
            if params.get("threadId") != thread:
                continue
            if method == "turn/started" and compact and active is None:
                active = params["turn"]["id"]
            if method == "thread/tokenUsage/updated" and params.get("turnId") == active:
                self.log("usage", thread=thread, turn=active, usage=params["tokenUsage"])
            if active is None:
                continue
            if method in ("item/started", "item/completed") and params.get("turnId") == active:
                item = params["item"]
                if compact and item["type"] == "contextCompaction":
                    if method == "item/started":
                        compact_item = item["id"]
                    elif item["id"] == compact_item:
                        completed = True
                        self.log("native_compaction_completed", thread=thread, turn=active, item=compact_item)
                if not compact and method == "item/completed" and item["type"] == "agentMessage":
                    final = item.get("text")
            if method == "turn/completed" and params["turn"]["id"] == active:
                status = params["turn"]["status"]
                self.log("turn_completed", thread=thread, turn=active, status=status)
                if status != "completed" or (compact and not completed):
                    raise RuntimeError(f"Native turn lacked successful completion: {status}")
                return final


def work_reference(config, work_id, deadline):
    remaining = deadline - monotonic()
    if remaining <= 0:
        raise TimeoutError("Authorized runtime window elapsed")
    response = subprocess.run(
        [sys.executable, "-X", "utf8", "-m", "veriarbor", "status", "--config", str(config),
         "--focus", f"work:{work_id}"],
        capture_output=True, text=True, encoding="utf-8", check=True, timeout=remaining,
    )
    view = json.loads(response.stdout)
    work = view["state"]["recorded_results"][work_id]
    if work.get("status") != "in_progress" or not work.get("ref", {}).get("sha256"):
        raise RuntimeError("Continuation requires a current in-progress Work")
    return view["project_id"], view["run_id"], work["ref"]


def continue_task(server, thread, cwd, config, original_task):
    used = set()
    scope = None
    prompt = original_task + "\n\n" + INSTRUCTIONS
    while True:
        result = server.call("turn/start", {"threadId": thread, "cwd": str(cwd),
                              "input": [{"type": "text", "text": prompt}]})
        turn = result["turn"]["id"]
        request = intent(server.turn_end(thread, turn))
        if request is None:
            server.log("stopped", reason="no continuation intent")
            return
        action, work_id = request
        project, run, reference = work_reference(config, work_id, server.deadline)
        if scope is not None and scope != (project, run):
            raise RuntimeError("Project scope changed during continuation")
        scope = project, run
        key = (work_id, reference["sha256"])
        if key in used:
            raise RuntimeError("Continuation already consumed for this Work revision")
        used.add(key)
        server.log("continuation_requested", action=action, work=work_id, reference=reference, turn=turn)
        if action == "compact_continue":
            server.call("thread/compact/start", {"threadId": thread})
            server.turn_end(thread, compact=True)
        prompt = (f"Continue the same authorized task. Read existing VeriArbor Work {work_id!r} "
                  "before deciding your next action. Reuse applicable artifacts and constraints. "
                  f"Original task:\n{original_task}\n\n{INSTRUCTIONS}")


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
                continue_task(server, thread, cwd, config, task)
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
