import json

import pytest

from veriarbor.resource_sample import main, sample_codex_rollout, sample_invocation_ledger


FIRST = "2026-12-06T14:00:00Z"
SECOND = "2026-12-06T14:01:00Z"
THIRD = "2026-12-06T14:02:00Z"


def usage_record(timestamp, turn, response, turn_usage, thread_usage, *, thread="thread-a"):
    return {
        "timestamp": timestamp,
        "ordinal": 1,
        "type": "token_usage_record",
        "payload": {
            "thread_id": thread,
            "turn_id": turn,
            "response_id": response,
            "turn_token_usage": turn_usage,
            "thread_token_usage": thread_usage,
        },
    }


def write_rollout(path, *records, tail=""):
    path.write_text(
        "".join(json.dumps(record) + "\n" for record in records) + tail,
        encoding="utf-8",
    )


def test_live_rollout_preserves_observed_totals_and_counts_distinct_responses(tmp_path):
    path = tmp_path / "rollout.jsonl"
    write_rollout(
        path,
        usage_record(FIRST, "turn-a", "response-a", {"input_tokens": 10}, {"input_tokens": 10}),
        usage_record(
            SECOND,
            "turn-a",
            "response-a",
            {"input_tokens": 25, "cached_input_tokens": 20, "output_tokens": 0},
            {"input_tokens": 25},
        ),
        usage_record(THIRD, "turn-b", "response-b", {"input_tokens": 12}, {"input_tokens": 37}),
        tail='{"timestamp":"2026-12-06T14:03:00Z","ordinal":4,"type":"token_usage_record","payload":',
    )

    turn = sample_codex_rollout(path, turn="turn-a")
    assert turn["status"] == "observed"
    assert turn["scope"] == {"thread_id": "thread-a", "turn_id": "turn-a"}
    assert turn["first_observed_at"] == FIRST
    assert turn["observed_through"] == SECOND
    assert turn["observed_responses"] == 1
    assert turn["tokens"] == {
        "input_tokens": 25,
        "cached_input_tokens": 20,
        "noncached_input_tokens": 5,
        "cache_write_input_tokens": None,
        "output_tokens": 0,
        "reasoning_output_tokens": None,
    }

    thread = sample_codex_rollout(path)
    assert thread["scope"] == {"thread_id": "thread-a", "turn_id": None}
    assert thread["observed_through"] == THIRD
    assert thread["observed_responses"] == 2
    assert thread["tokens"]["input_tokens"] == 37
    assert thread["tokens"]["cached_input_tokens"] is None
    assert thread["tokens"]["noncached_input_tokens"] is None
    assert thread["provider_requests"] is None
    assert thread["actual_cost"] is None

    missing = sample_codex_rollout(path, turn="missing")
    assert missing["status"] == "unavailable"
    assert missing["first_observed_at"] is None
    assert missing["observed_through"] is None
    assert missing["observed_responses"] is None
    assert all(value is None for value in missing["tokens"].values())


def test_cli_does_not_emit_chat_payload_or_unselected_turn_details(tmp_path, capsys):
    path = tmp_path / "selected.jsonl"
    write_rollout(
        path,
        {
            "timestamp": FIRST,
            "ordinal": 1,
            "type": "response_item",
            "payload": {"type": "token_usage_record", "content": "CHAT-PAYLOAD-SENTINEL"},
        },
        usage_record(SECOND, "selected-turn", "selected-response", {"input_tokens": 5}, {}),
        usage_record(
            THIRD,
            "UNSELECTED-TURN-SENTINEL",
            "UNSELECTED-RESPONSE-SENTINEL",
            {"input_tokens": 100},
            {"input_tokens": 105},
        ),
    )
    write_rollout(
        tmp_path / "other.jsonl",
        usage_record(FIRST, "selected-turn", "other-response", {}, {}, thread="OTHER-THREAD-SENTINEL"),
    )

    assert main([str(path), "--turn", "selected-turn"]) == 0
    captured = capsys.readouterr()
    assert captured.err == ""
    assert "SENTINEL" not in captured.out
    assert "selected-response" not in captured.out
    report = json.loads(captured.out)
    assert report["source"] == {"kind": "codex_rollout", "path": str(path.resolve())}
    assert report["scope"] == {"thread_id": "thread-a", "turn_id": "selected-turn"}
    assert report["observed_responses"] == 1
    assert report["tokens"]["input_tokens"] == 5


def test_usage_record_type_after_long_json_whitespace_is_recognized(tmp_path):
    path = tmp_path / "rollout.jsonl"
    record = usage_record(FIRST, "turn-a", "response-a", {}, {"input_tokens": 15})
    line = json.dumps(record).replace(', "type"', "," + " " * 600 + '"type"', 1)
    path.write_text(line + "\n", encoding="utf-8")

    report = sample_codex_rollout(path)

    assert report["status"] == "observed"
    assert report["tokens"]["input_tokens"] == 15


def test_missing_timestamp_still_enforces_single_thread(tmp_path):
    path = tmp_path / "rollout.jsonl"
    first = usage_record(FIRST, "turn-a", "response-a", {}, {})
    del first["timestamp"]
    write_rollout(path, first, usage_record(SECOND, "turn-b", "response-b", {}, {}))
    assert sample_codex_rollout(path)["first_observed_at"] is None

    write_rollout(
        path,
        first,
        usage_record(SECOND, "turn-b", "response-b", {}, {}, thread="thread-b"),
    )
    with pytest.raises(ValueError, match="different threads"):
        sample_codex_rollout(path)


def test_active_launcher_prefers_rollout_and_recovers_exact_compaction_cost(tmp_path, capsys, monkeypatch):
    from veriarbor.resource_sample import LIVE_EVIDENCE_ENV

    path = tmp_path / "rollout.jsonl"
    compact_use = {"input_tokens": 23086, "cached_input_tokens": 15488, "output_tokens": 633}
    work_use = {"input_tokens": 123, "cached_input_tokens": 100, "output_tokens": 7}
    totals = {key: value + work_use[key] for key, value in compact_use.items()}
    work = usage_record(THIRD, "now", "work-response", work_use, totals)
    compact = usage_record(SECOND, "compact", "compact-response", compact_use, compact_use)
    for row, usage in ((compact, compact_use), (work, work_use)):
        row["payload"]["usage"] = usage
    write_rollout(path, compact, work, work)
    log = tmp_path / "native.jsonl"
    write_rollout(log, {"event": "native_rollout", "thread": "thread-a", "path": str(path)},
                  {"event": "started", "thread": "thread-a", "deadline": "2099-12-01T19:00:00+00:00"},
                  {"event": "usage", "thread": "thread-a", "turn": "compact", "compaction": True,
                   "usage": {"last": {"inputTokens": 0, "outputTokens": 0}}},
                  {"event": "native_compaction_completed", "thread": "thread-a", "turn": "compact"},
                  {"event": "native_turn_started", "thread": "thread-a", "turn": "now"},
                  {"event": "usage", "thread": "thread-a", "turn": "now", "time": THIRD,
                   "usage": {"last": {"inputTokens": 123}, "modelContextWindow": 475000}})
    monkeypatch.setenv(LIVE_EVIDENCE_ENV, str(log))
    assert main(["--live"]) == 0
    view = json.loads(capsys.readouterr().out)
    assert view["active_turn_id"] == "now"
    assert view["remaining_seconds"] > 0
    assert view["model_context_window"] == 475000
    assert view["recent_input_tokens"] == [23086, 123]
    assert view["latest_request"]["noncached_input_tokens"] == 23
    assert view["observed_responses"] == 2 and view["thread_tokens"]["input_tokens"] == 23209
    assert view["last_compaction"]["tokens"]["input_tokens"] == 23086
    assert view["last_compaction"]["response_id"] == "compact-response"

    write_rollout(path, usage_record(SECOND, "compact", "foreign", compact_use, compact_use, thread="foreign"))
    assert main(["--live"]) == 0
    view = json.loads(capsys.readouterr().out)
    assert view["source"]["kind"] == "codex_app_server"
    assert view["latest_request"]["input_tokens"] == 123
    assert view["thread_tokens"]["input_tokens"] is None
    assert view["last_compaction"]["tokens"]["input_tokens"] is None


def test_invocation_uses_declared_turns_and_counts_each_response_once(tmp_path, capsys):
    first = tmp_path / "first.jsonl"
    second = tmp_path / "second.jsonl"
    log = tmp_path / "launcher.jsonl"

    def response(thread, turn, ident, inputs, cached):
        row = usage_record(FIRST, turn, ident, {}, {"input_tokens": 10000}, thread=thread)
        row["payload"].update(model="sol", usage={
            "input_tokens": inputs, "cached_input_tokens": cached, "output_tokens": 5,
            "reasoning_output_tokens": 2,
        })
        return row

    work = response("a", "work", "r1", 30, 25)
    write_rollout(first, response("a", "historical", "prior-work", 1000, 200), work, work)
    write_rollout(second, response("b", "resume", "r2", 20, 15))
    write_rollout(log,
                  {"event": "native_rollout", "thread": "a", "path": str(first)},
                  {"event": "started", "thread": "a", "time": FIRST, "model": "sol", "reasoning": "low"},
                  {"event": "native_turn_started", "thread": "a", "turn": "work"},
                  {"event": "turn_completed", "thread": "a", "turn": "work"},
                  {"event": "native_rollout", "thread": "b", "path": str(second)},
                  {"event": "native_rebase_started", "thread": "b", "previous_thread": "a"},
                  {"event": "native_turn_started", "thread": "b", "turn": "resume", "time": THIRD})

    assert main(["--invocation", str(log)]) == 0
    view = json.loads(capsys.readouterr().out)
    assert view["observed_responses"] == 2
    assert view["tokens"]["input_tokens"] == 50
    assert view["tokens"]["cached_input_tokens"] == 40
    assert view["tokens"]["noncached_input_tokens"] == 10
    assert view["tokens"]["output_tokens"] == 10
    assert view["tokens"]["reasoning_output_tokens"] == 4
    assert view["turns_started"] == 2 and view["turns_completed"] == 1
    assert view["observed_wall_seconds"] == 120
    assert view["threads"][1]["previous_thread_id"] == "a"
    assert view["observed_models"] == ["sol"] and view["reasoning_effort"] == "low"
    assert view["provider_requests"] is None and view["actual_cost"] is None

    write_rollout(second, response("b", "resume", "r1", 20, 15))
    with pytest.raises(ValueError, match="response ID belongs to different threads"):
        sample_invocation_ledger(log)

    second.unlink()
    partial = sample_invocation_ledger(log)
    assert partial["observed_responses"] == 1
    assert partial["threads"][1]["observation_issue"] == "FileNotFoundError"
