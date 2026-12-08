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


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("rollout", type=Path, nargs="?", help="one authorized Codex JSONL rollout")
    parser.add_argument("--turn", help="filter to a specific turn ID; otherwise use thread counters")
    parser.add_argument("--live", action="store_true", help="sample the current bound launcher invocation")
    args = parser.parse_args(argv)
    try:
        if args.live:
            if args.rollout or args.turn:
                parser.error("--live uses only the active launcher invocation")
            source = os.environ.get(LIVE_EVIDENCE_ENV)
            result = (sample_native_invocation(Path(source)) if source else
                      {"status": "unavailable", "reason": "no launcher evidence in this environment"})
        elif args.rollout:
            result = sample_codex_rollout(args.rollout, turn=args.turn)
        else:
            parser.error("provide a rollout path or --live")
    except (OSError, ValueError, KeyError, TypeError) as exc:
        parser.exit(2, f"resource sample unavailable: {exc}\n")
    print(json.dumps(result))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
