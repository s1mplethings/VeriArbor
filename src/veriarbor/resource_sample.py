"""Read observed resource counters from one explicitly selected Codex rollout."""

import argparse
from datetime import datetime, timezone
import json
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


def _counter(value):
    return value if type(value) is int and value >= 0 else None


def sample_codex_rollout(path: Path, *, turn: str | None = None) -> dict:
    """Observe one thread, or one identified turn, without reading chat payloads."""
    first = last = thread = None
    responses = set()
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
            if last is not None and seen_thread != thread:
                raise ValueError("selected observations belong to different threads")
            thread = seen_thread
            if last is None:
                first = row.get("timestamp")
            last = row
            if response := payload.get("response_id"):
                responses.add(response)

    fields = "turn_token_usage" if turn is not None else "thread_token_usage"
    usage = (last["payload"].get(fields) or {}) if last else {}
    counters = {key: _counter(usage.get(key)) for key in _COUNTERS}
    total_input = counters["input_tokens"]
    cached_input = counters["cached_input_tokens"]
    counters["noncached_input_tokens"] = (
        total_input - cached_input
        if total_input is not None and cached_input is not None and total_input >= cached_input
        else None
    )
    return {
        "source": {"kind": "codex_rollout", "path": str(path.resolve())},
        "scope": {"thread_id": thread, "turn_id": turn},
        "sampled_at": datetime.now(timezone.utc).isoformat(),
        "first_observed_at": first,
        "observed_through": last.get("timestamp") if last else None,
        "status": "observed" if last else "unavailable",
        "tokens": counters,
        "observed_responses": len(responses) if responses else None,
        "provider_requests": None,
        "actual_cost": None,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("rollout", type=Path, help="one authorized Codex JSONL rollout")
    parser.add_argument("--turn", help="filter to a specific turn ID; otherwise use thread counters")
    args = parser.parse_args(argv)
    try:
        result = sample_codex_rollout(args.rollout, turn=args.turn)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        parser.exit(2, f"resource sample unavailable: {exc}\n")
    print(json.dumps(result))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
