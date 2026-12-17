"""Read compact observed resource counters from a Codex rollout or active launcher."""

import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re


_COUNTERS = (
    "input_tokens",
    "cached_input_tokens",
    "cache_write_input_tokens",
    "output_tokens",
    "reasoning_output_tokens",
)
_RECORD_TYPE = re.compile(rb'(?<!\\)"type"\s*:\s*"([^"\\]*)"')
LIVE_EVIDENCE_ENV = "VERIARBOR_NATIVE_EVIDENCE"


def _counter(value):
    return value if type(value) is int and value >= 0 else None


def _tokens(usage):
    counters = {key: _counter(usage.get(key)) for key in _COUNTERS}
    total, cached = counters["input_tokens"], counters["cached_input_tokens"]
    counters["noncached_input_tokens"] = (
        total - cached if total is not None and cached is not None and total >= cached else None
    )
    return counters


def sample_codex_rollout(path: Path, *, turn=None, expected_thread=None, latest=False) -> dict:
    """Observe one thread, or one identified turn, without reading chat payloads."""
    first = last = thread = None
    responses = set()
    previous_response = latest_response = None
    with path.open("rb") as stream:
        for line in stream:
            record_type = _RECORD_TYPE.search(line)
            if not record_type or record_type.group(1) != b"token_usage_record":
                continue
            try:
                row = json.loads(line)
            except (json.JSONDecodeError, UnicodeDecodeError):
                # A live rollout can end in a partially written observation.
                if not line.endswith(b"\n"):
                    break
                raise
            if row.get("type") != "token_usage_record":
                continue
            payload = row["payload"]
            if turn is not None and payload.get("turn_id") != turn:
                continue
            seen_thread = payload.get("thread_id")
            if ((expected_thread is not None and seen_thread != expected_thread)
                    or (last is not None and seen_thread != thread)):
                raise ValueError("selected observations belong to different threads")
            thread = seen_thread
            if last is None:
                first = row.get("timestamp")
            last = row
            if response := payload.get("response_id"):
                if latest and (response not in responses or
                               (latest_response and latest_response["response_id"] == response)):
                    if latest_response is not None and latest_response["response_id"] != response:
                        previous_response = latest_response
                    latest_response = {"response_id": response, "turn_id": payload.get("turn_id"),
                                       "time": row.get("timestamp"), **_tokens(payload.get("usage") or {})}
                responses.add(response)

    fields = "turn_token_usage" if turn is not None else "thread_token_usage"
    usage = (last["payload"].get(fields) or {}) if last else {}
    return {
        "source": {"kind": "codex_rollout", "path": str(path.resolve())},
        "scope": {"thread_id": thread, "turn_id": turn},
        "sampled_at": datetime.now(timezone.utc).isoformat(),
        "first_observed_at": first,
        "observed_through": last.get("timestamp") if last else None,
        "status": "observed" if last else "unavailable",
        "tokens": _tokens(usage),
        "observed_responses": len(responses) if responses else None,
        "provider_requests": None,
        "actual_cost": None,
        **({"latest_request": latest_response, "prior_request": previous_response} if latest else {}),
    }


def _native_tokens(raw):
    return _tokens(dict(zip(_COUNTERS, (raw.get(key) for key in (
        "inputTokens", "cachedInputTokens", "cacheWriteInputTokens", "outputTokens", "reasoningOutputTokens"
    )))))


def compaction_sample(path, thread, turn):
    if path:
        try:
            sample = sample_codex_rollout(Path(path), turn=turn, expected_thread=thread, latest=True)
        except (OSError, ValueError, KeyError, TypeError):
            pass
        else:
            if sample["latest_request"]:
                return {"status": "observed", "tokens": sample["tokens"], "rollout": sample["source"]["path"],
                        "response_id": sample["latest_request"]["response_id"],
                        "observed_responses": sample["observed_responses"]}
    return {"status": "unavailable", "tokens": _tokens({}), "rollout": path,
            "response_id": None, "observed_responses": None}


def sample_native_invocation(path):
    """Read only the current invocation and its App Server-declared rollout."""
    start = active = compact = handoff = None
    rollouts, first, last, previous = {}, {}, {}, {}
    with path.open("rb") as stream:
        for line in stream:
            try:
                row = json.loads(line)
            except (ValueError, UnicodeDecodeError):
                if not line.endswith(b"\n"):
                    break
                raise
            event = row.get("event")
            thread = row.get("thread")
            if event == "started":
                start = row
            elif event == "native_turn_started":
                active = row
            elif event == "native_rollout":
                rollouts[thread] = row["path"]
            elif event == "usage" and not row.get("compaction"):
                previous[thread] = last.get(thread)
                last[thread] = row
                first.setdefault(thread, row)
            elif event == "native_compaction_completed":
                compact = row
            elif event == "native_rebase_started":
                handoff = row
    now = datetime.now(timezone.utc)
    start = start or {}
    active = active or start
    thread = active.get("thread")
    row = last.get(thread, {})
    measured = None
    if rollout := rollouts.get(thread):
        try:
            measured = sample_codex_rollout(Path(rollout), expected_thread=thread, latest=True)
        except (OSError, ValueError, KeyError, TypeError):
            pass
    if measured and measured["status"] == "observed":
        latest, prior = measured["latest_request"], measured["prior_request"]
        totals = measured["tokens"]
        source, count = measured["source"], measured["observed_responses"]
    else:
        def request(event):
            return ({"turn_id": event["turn"], "time": event["time"],
                     **_native_tokens(event["usage"].get("last", {}))} if event else None)

        latest, prior = request(row), request(previous.get(thread))
        # A live cumulative event may be stale or omit compaction. Leave the
        # thread total unknown unless the rollout can identify actual responses.
        totals = _tokens({})
        source, count = {"kind": "codex_app_server", "path": str(path.resolve())}, None
    recent = [entry["input_tokens"] for entry in (prior, latest) if entry]
    remaining = None
    if start.get("deadline"):
        remaining = max(0, int((datetime.fromisoformat(start["deadline"]) - now).total_seconds()))
    result = {
        "status": "observed" if latest else "unavailable", "source": source,
        "sampled_at": now.isoformat(), "thread_id": thread, "active_turn_id": active.get("turn"),
        "latest_request": latest, "recent_input_tokens": recent,
        "thread_tokens": totals, "observed_responses": count,
        "model_context_window": row.get("usage", {}).get("modelContextWindow"),
        "remaining_seconds": remaining, "actual_cost": None, "subscription_usage": None,
    }
    if compact:
        observed = compact.get("observation") or {}
        if observed.get("status") != "observed":
            observed = compaction_sample(rollouts.get(compact["thread"]), compact["thread"], compact["turn"])
        result["last_compaction"] = {"thread_id": compact["thread"], "turn_id": compact["turn"], **observed}
    if handoff:
        before = last.get(handoff["previous_thread"], {}).get("usage", {}).get("last", {})
        after = first.get(handoff["thread"], {}).get("usage", {}).get("last", {})
        result["last_rebase"] = {"previous_thread_id": handoff["previous_thread"], "thread_id": handoff["thread"],
                                 "previous_last_input": _counter(before.get("inputTokens")),
                                 "new_first_input": _counter(after.get("inputTokens"))}
    return result


def _invocation_responses(path, thread, turns):
    """Use per-response records because a resumed thread can carry earlier totals."""
    responses = {}
    without_id = False
    with path.open("rb") as stream:
        for line in stream:
            record_type = _RECORD_TYPE.search(line)
            if not record_type or record_type.group(1) != b"token_usage_record":
                continue
            try:
                row = json.loads(line)
            except (ValueError, UnicodeDecodeError):
                if not line.endswith(b"\n"):
                    break
                raise
            if row.get("type") != "token_usage_record":
                continue
            payload = row["payload"]
            if payload.get("thread_id") != thread:
                raise ValueError("rollout observations belong to a different thread")
            if payload.get("turn_id") not in turns:
                continue
            response = payload.get("response_id")
            if not response:
                without_id = True
                continue
            previous = responses.get(response)
            if previous and previous["turn_id"] != payload["turn_id"]:
                raise ValueError("response ID belongs to different turns")
            responses[response] = payload
    return responses, without_id


def _response_totals(responses):
    observations = [_tokens(row.get("usage") or {}) for row in responses]
    totals = {
        key: sum(row[key] for row in observations)
        if observations and all(row[key] is not None for row in observations) else None
        for key in (*_COUNTERS, "noncached_input_tokens")
    }
    return {"tokens": totals, "observed_responses": len(observations),
            "observed_models": sorted({row["model"] for row in responses if row.get("model")})}


def sample_invocation_ledger(path):
    """Summarize observed response costs for one explicit launcher log."""
    start = last = terminal = None
    binding = {}
    rollouts, started, completed, links = {}, {}, {}, {}
    rebased = set()
    with path.open("rb") as stream:
        for line in stream:
            try:
                row = json.loads(line)
            except (ValueError, UnicodeDecodeError):
                if not line.endswith(b"\n"):
                    break
                raise
            event, thread = row.get("event"), row.get("thread")
            if event == "started":
                if start is not None:
                    raise ValueError("expected one launcher invocation")
                start = row
            elif event == "goal_bound":
                binding = row
            elif event == "native_rollout":
                rollouts[thread] = Path(row["path"])
            elif event in {"native_turn_started", "native_compaction_completed"}:
                started.setdefault(thread, set()).add(row["turn"])
            elif event == "turn_completed":
                completed.setdefault(thread, set()).add(row["turn"])
            elif event == "native_rebase_started":
                links[thread] = {"previous_thread_id": row["previous_thread"], "reason": row.get("reason")}
            elif event == "native_rebase_completed":
                rebased.add(thread)
            elif event == "stopped":
                terminal = {key: row[key] for key in ("outcome", "reason") if key in row}
            last = row
    if start is None:
        raise ValueError("launcher start event not found")
    thread_ids = dict.fromkeys((start["thread"], *links, *started, *completed))
    responses, threads = {}, []
    for thread in thread_ids:
        turns = started.get(thread, set()) | completed.get(thread, set())
        rollout = rollouts.get(thread)
        found, issue = {}, None
        if rollout is None:
            issue = "no rollout"
        else:
            try:
                found, without_id = _invocation_responses(rollout, thread, turns)
            except (OSError, ValueError, KeyError, TypeError) as exc:
                issue = type(exc).__name__
            else:
                if without_id:
                    issue = "usage record without response ID"
                elif turns and not found:
                    issue = "no identified responses for declared turns"
        if responses.keys() & found.keys():
            raise ValueError("response ID belongs to different threads")
        responses.update(found)
        threads.append({
            "thread_id": thread, "rollout": str(rollout) if rollout else None,
            "role": "rebase" if thread in links else "launcher",
            **links.get(thread, {}), "turns_started": len(started.get(thread, ())),
            "turns_completed": len(completed.get(thread, ())), "observation_issue": issue,
            **_response_totals(list(found.values())),
        })
    first_at, last_at = start.get("time"), last.get("time")
    elapsed = (datetime.fromisoformat(last_at) - datetime.fromisoformat(first_at)).total_seconds() \
        if first_at and last_at else None
    return {
        "source": {"kind": "codex_native_invocation", "path": str(path.resolve())},
        "scope": {"project": start.get("project"), "run": binding.get("run"), "goal": binding.get("goal"),
                  "only_launcher_threads": True},
        "configured_model": start.get("model"), "reasoning_effort": start.get("reasoning"),
        "started_at": first_at, "observed_through": last_at, "observed_wall_seconds": elapsed,
        "threads": threads, "turns_started": sum(row["turns_started"] for row in threads),
        "turns_completed": sum(row["turns_completed"] for row in threads),
        "rebases_started": len(links), "rebases_completed": len(rebased), "terminal_disposition": terminal,
        **_response_totals(list(responses.values())),
        "provider_requests": None, "actual_cost": None,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("rollout", type=Path, nargs="?", help="one authorized Codex JSONL rollout")
    parser.add_argument("--turn", help="filter to a specific turn ID; otherwise use thread counters")
    parser.add_argument("--live", action="store_true", help="sample the current bound launcher invocation")
    parser.add_argument("--invocation", type=Path, help="aggregate an explicit native launcher evidence JSONL")
    args = parser.parse_args(argv)
    try:
        if args.live:
            if args.rollout or args.turn or args.invocation:
                parser.error("--live uses only the active launcher invocation")
            source = os.environ.get(LIVE_EVIDENCE_ENV)
            result = (sample_native_invocation(Path(source)) if source else
                      {"status": "unavailable", "reason": "no launcher evidence in this environment"})
        elif args.invocation:
            if args.rollout or args.turn:
                parser.error("--invocation uses only the specified launcher evidence")
            result = sample_invocation_ledger(args.invocation)
        elif args.rollout:
            result = sample_codex_rollout(args.rollout, turn=args.turn)
        else:
            parser.error("provide a rollout path, --invocation or --live")
    except (OSError, ValueError, KeyError, TypeError) as exc:
        parser.exit(2, f"resource sample unavailable: {exc}\n")
    print(json.dumps(result))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
