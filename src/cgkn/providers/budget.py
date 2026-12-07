#!/usr/bin/env python3
"""Process-safe external Provider API budget and privacy-safe call ledger."""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import pathlib
import re
import time
import uuid
from datetime import datetime, timezone
from typing import Any, Iterator


class ProviderBudgetExhausted(RuntimeError):
    """Raised before transport when a configured run-level API budget is exhausted."""

    def __init__(self, message):
        super().__init__(message)
        self.provider_dispatched = False
        # Refusing a replay never resolves the earlier UNKNOWN request.
        self.outcome_unknown = 'IDENTITY_ALREADY_UNKNOWN' in str(message)
        self.category = ('provider_outcome_unknown' if self.outcome_unknown
                         else 'provider_request_rejected_before_send')


TERMINAL_CALL_STATES = frozenset(
    {"SUCCEEDED", "FAILED", "INTERRUPTED_UNKNOWN", "CANCELLED_BEFORE_SEND"}
)
NONTERMINAL_CALL_STATES = frozenset(
    {"RESERVED", "REQUEST_STARTED", "RESPONSE_RECEIVED"}
)
PROCESS_INSTANCE_ID = uuid.uuid4().hex


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _int_env(name: str) -> int | None:
    raw = str(os.environ.get(name, "")).strip()
    if not raw:
        return None
    try:
        value = int(raw)
    except ValueError as exc:
        raise RuntimeError(f"invalid external Provider budget value: {name}") from exc
    return max(0, value)


def _float_env(name: str) -> float | None:
    raw = str(os.environ.get(name, "")).strip()
    if not raw:
        return None
    try:
        value = float(raw)
    except ValueError as exc:
        raise RuntimeError(f"invalid external Provider budget value: {name}") from exc
    return max(0.0, value)


def configured_ledger_path() -> pathlib.Path | None:
    raw = str(os.environ.get("CGKN_PROVIDER_BUDGET_LEDGER", "")).strip()
    return pathlib.Path(raw).resolve() if raw else None


def configured_limits() -> dict[str, int | float | None]:
    return {
        "max_api_calls": _int_env("CGKN_PROVIDER_MAX_API_CALLS"),
        "max_planning_calls": _int_env("CGKN_PROVIDER_MAX_PLANNING_CALLS"),
        "max_generation_calls": _int_env("CGKN_PROVIDER_MAX_GENERATION_CALLS"),
        "max_repair_calls": _int_env("CGKN_PROVIDER_MAX_REPAIR_CALLS"),
        "max_total_input_tokens": _int_env("CGKN_PROVIDER_MAX_INPUT_TOKENS"),
        "max_total_output_tokens": _int_env("CGKN_PROVIDER_MAX_OUTPUT_TOKENS"),
        "max_estimated_cost": _float_env("CGKN_PROVIDER_MAX_ESTIMATED_COST"),
        "input_cost_per_million": _float_env("CGKN_PROVIDER_INPUT_COST_PER_MILLION"),
        "output_cost_per_million": _float_env("CGKN_PROVIDER_OUTPUT_COST_PER_MILLION"),
    }


def budget_configured() -> bool:
    limits = configured_limits()
    return all(limits[name] is not None for name in (
        "max_api_calls",
        "max_total_input_tokens",
        "max_total_output_tokens",
        "max_estimated_cost",
    ))


def _empty_ledger(limits: dict[str, Any]) -> dict[str, Any]:
    return {
        "kind": "CGKNExternalProviderCostLedger",
        "schema_version": "1.0",
        "execution_mode": "external_api",
        "created_at": _now(),
        "updated_at": _now(),
        "limits": limits,
        "totals": {
            "api_calls": 0,
            "reserved_calls": 0,
            "started_calls": 0,
            "confirmed_calls": 0,
            "unknown_calls": 0,
            "completed_calls": 0,
            "cancelled_before_send_calls": 0,
            "input_tokens": 0,
            "output_tokens": 0,
            "actual_token_usage_complete": True,
            "estimated_cost": 0.0,
        },
        "calls": [],
        "contains_credentials": False,
    }


@contextlib.contextmanager
def _locked(path: pathlib.Path) -> Iterator[None]:
    lock_path = path.with_suffix(path.suffix + ".lock")
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    handle = lock_path.open("a+b")
    acquired = False
    try:
        handle.seek(0, 2)
        if handle.tell() == 0:
            handle.write(b"0")
            handle.flush()
        handle.seek(0)
        if os.name == "nt":
            import msvcrt

            # LK_LOCK retries in one-second increments on Windows, amplifying
            # a millisecond ledger transaction into a provider launch delay.
            import errno
            until = time.monotonic() + 10
            while True:
                try:
                    msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                    break
                except OSError as exc:
                    if exc.errno not in (errno.EACCES, errno.EAGAIN, errno.EDEADLK) or time.monotonic() >= until:
                        raise
                    time.sleep(.005)
        else:  # pragma: no cover - exercised on POSIX CI
            import fcntl

            fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        acquired = True
        yield
    finally:
        try:
            handle.seek(0)
            if acquired and os.name == "nt":
                import msvcrt

                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            elif acquired:  # pragma: no cover - exercised on POSIX CI
                import fcntl

                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        finally:
            handle.close()


def _read(path: pathlib.Path, limits: dict[str, Any]) -> dict[str, Any]:
    if not path.is_file():
        return _empty_ledger(limits)
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise RuntimeError('existing Provider ledger unreadable; preserve and reconcile, never reset') from exc
    if not isinstance(value,dict) or not isinstance(value.get('calls'),list):
        raise RuntimeError('existing Provider ledger invalid; preserve and reconcile, never reset')
    return value


def _write(path: pathlib.Path, value: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{os.getpid()}.{uuid.uuid4().hex}.tmp")
    with temporary.open('w', encoding='utf-8') as stream:
        stream.write(json.dumps(value, ensure_ascii=False, indent=2) + "\n")
        stream.flush()
        os.fsync(stream.fileno())
    deadline=time.monotonic()+2
    while True:
        try:
            temporary.replace(path)
            break
        except PermissionError as exc:
            # Read-only ledger observers may briefly deny delete sharing on
            # Windows. Retry the same atomic write, never the Provider request.
            if os.name!='nt' or getattr(exc,'winerror',None) not in {5,32,33} or time.monotonic()>=deadline:
                raise
            time.sleep(.01)


def _estimated_cost(input_tokens: int, output_tokens: int, limits: dict[str, Any]) -> float:
    input_rate = limits.get("input_cost_per_million")
    output_rate = limits.get("output_cost_per_million")
    if input_rate is None or output_rate is None:
        return 0.0
    return round((input_tokens * float(input_rate) + output_tokens * float(output_rate)) / 1_000_000, 8)


def _call_pricing(ledger, call, limits):
    if call.get('pricing_basis'):
        return call['pricing_basis']
    for revision in ledger.get('authorization_revisions', []):
        if call.get('call_id') in revision['baseline_call_ids']:
            return revision['before_limits']
    return limits


from .process_identity import process_is_alive as _process_alive


def _actual_token(value: Any) -> int | None:
    try:
        return max(0, int(value))
    except (TypeError, ValueError):
        return None


def _recompute_totals(ledger: dict[str, Any], limits: dict[str, Any]) -> None:
    calls = [item for item in ledger.get("calls", []) if isinstance(item, dict)]
    active_budget_calls = [
        item for item in calls if str(item.get("status", "")) != "CANCELLED_BEFORE_SEND"
    ]
    actual_inputs = [_actual_token(item.get("input_tokens")) for item in active_budget_calls]
    actual_outputs = [_actual_token(item.get("output_tokens")) for item in active_budget_calls]
    budget_inputs = [
        0 if item.get("reconciled_zero_consumption") else
        (value if value is not None else int(item.get("reserved_input_tokens", 0) or 0))
        for item, value in zip(active_budget_calls, actual_inputs)
    ]
    budget_outputs = [
        0 if item.get("reconciled_zero_consumption") else
        (value if value is not None else int(item.get("reserved_output_tokens", 0) or 0))
        for item, value in zip(active_budget_calls, actual_outputs)
    ]
    completed = [item for item in calls if str(item.get("status", "")) in {"SUCCEEDED", "FAILED"}]
    unknown = [item for item in calls if str(item.get("status", "")) == "INTERRUPTED_UNKNOWN"]
    started = [
        item for item in calls
        if str(item.get("status", "")) in {
            "REQUEST_STARTED", "RESPONSE_RECEIVED", "SUCCEEDED", "FAILED", "INTERRUPTED_UNKNOWN"
        }
    ]
    ledger["totals"] = {
        "api_calls": len(active_budget_calls),
        "reserved_calls": sum(str(item.get("status", "")) == "RESERVED" for item in calls),
        "started_calls": len(started),
        "confirmed_calls": len(completed),
        "unknown_calls": len(unknown),
        "completed_calls": len(completed),
        "cancelled_before_send_calls": sum(
            str(item.get("status", "")) == "CANCELLED_BEFORE_SEND" for item in calls
        ),
        "input_tokens": sum(budget_inputs),
        "output_tokens": sum(budget_outputs),
        "actual_input_tokens": sum(value for value in actual_inputs if value is not None),
        "actual_output_tokens": sum(value for value in actual_outputs if value is not None),
        "actual_token_usage_complete": all(value is not None for value in actual_inputs + actual_outputs),
        "estimated_cost": round(
            sum(
                _estimated_cost(input_tokens, output_tokens, _call_pricing(ledger, call, limits))
                for call, input_tokens, output_tokens in zip(active_budget_calls, budget_inputs, budget_outputs)
            ),
            8,
        ),
    }


def _purpose_family(purpose: str) -> str:
    value = str(purpose or "").strip().upper()
    if value.startswith("PLANNING"):
        return "PLANNING"
    if value.startswith("REPAIR"):
        return "REPAIR"
    return "GENERATION"


def call_purpose(stage: str, fallback: str = "") -> str:
    normalized = str(stage or "").strip().lower()
    if normalized in {"requirements_planning", "requirement_replan"}:
        return "PLANNING"
    if "repair" in normalized:
        configured = str(os.environ.get("CGKN_PROVIDER_CALL_PHASE", "")).strip().upper()
        return configured if configured.startswith("REPAIR_") else "REPAIR"
    return "GENERATION" if normalized else str(fallback or "GENERATION").strip().upper()


def reconcile_incomplete_calls(
    path: pathlib.Path | str | None = None,
    *,
    process_alive: Any = None,
) -> dict[str, Any] | None:
    """Close abandoned non-terminal calls without inventing Provider outcomes."""
    ledger_path = pathlib.Path(path).resolve() if path is not None else configured_ledger_path()
    if ledger_path is None:
        return None
    alive = process_alive or _process_alive
    limits = configured_limits()
    with _locked(ledger_path):
        ledger = _read(ledger_path, limits)
        changed = False
        for call in ledger.get("calls", []):
            if not isinstance(call, dict) or str(call.get("status", "")) not in NONTERMINAL_CALL_STATES:
                continue
            owner_pid = int(call.get("owner_pid", 0) or 0)
            if owner_pid and alive(owner_pid):
                continue
            status = str(call.get("status", ""))
            if status == "RESERVED":
                call["status"] = "CANCELLED_BEFORE_SEND"
                call["cancelled_at"] = _now()
                call["terminal_reason"] = "reservation_owner_ended_before_request_started"
            elif status == "REQUEST_STARTED":
                call["status"] = "INTERRUPTED_UNKNOWN"
                call["interrupted_at"] = _now()
                call["terminal_reason"] = "request_owner_ended_without_terminal_response"
                call["input_tokens"] = "TOKEN_USAGE_UNAVAILABLE"
                call["output_tokens"] = "TOKEN_USAGE_UNAVAILABLE"
                call["total_tokens"] = "TOKEN_USAGE_UNAVAILABLE"
                call["estimated_cost"] = "PRICE_NOT_AVAILABLE"
            else:
                call["status"] = "FAILED"
                call["finished_at"] = _now()
                call["terminal_reason"] = "response_received_but_owner_ended_before_finalization"
            changed = True
        _recompute_totals(ledger, limits)
        if changed:
            ledger["updated_at"] = _now()
            ledger["last_reconciliation"] = {"at": _now(), "process_id": os.getpid()}
            _write(ledger_path, ledger)
        return ledger


def authorize_increment(path, authorization_path):
    """Append an operator stage to the existing ledger; preserve all old calls/limits."""
    import hashlib
    path=pathlib.Path(path).resolve();source=pathlib.Path(authorization_path).resolve()
    raw=source.read_bytes();auth=json.loads(raw);sha=hashlib.sha256(raw).hexdigest()
    if auth.get('kind')!='VeriArborProviderStageAuthorization' or auth.get('status')!='AUTHORIZED':
        raise ValueError('explicit stage authorization required')
    if str(path)!=auth.get('budget_ledger') or not auth.get('source_reference'):
        raise ValueError('stage authority ledger/source mismatch')
    inc=auth['increment'];keys={'max_api_calls','max_total_input_tokens','max_total_output_tokens','max_estimated_cost'}
    if set(inc)!=keys or any(isinstance(v,bool) or not isinstance(v,(int,float)) or not __import__('math').isfinite(v) or v<=0 for v in inc.values()):
        raise ValueError('positive bounded stage resources required')
    if any(type(inc[k]) is not int for k in keys-{'max_estimated_cost'}):raise ValueError('stage token/call units require integers')
    window=auth.get('execution_window')
    if window is not None:_window_project_runs(window)
    with _locked(path):
        ledger=_read(path,{})
        prior=next((r for r in ledger.get('authorization_revisions',[]) if r['authorization_sha256']==sha),None)
        if prior:return prior
        if hashlib.sha256(path.read_bytes()).hexdigest()!=auth.get('ledger_sha256'):
            raise ValueError('stage authorization requires exact current ledger')
        if any(r['status'] not in TERMINAL_CALL_STATES for r in ledger['calls']):
            raise ValueError('stage authorization requires no in-flight calls')
        before=json.loads(json.dumps(ledger['limits']));_recompute_totals(ledger,before)
        after=dict(before);totals=ledger['totals']
        pricing=auth.get('pricing_basis')
        if pricing is not None:
            rates={'input_cost_per_million','output_cost_per_million'}
            if (set(pricing)!=rates|{'source_reference','source_sha256'} or
                any(type(pricing.get(k)) not in (int,float) or not __import__('math').isfinite(pricing[k]) or pricing[k]<0 for k in rates)):
                raise ValueError('invalid stage pricing basis')
            proof=pathlib.Path(pricing['source_reference'])
            if hashlib.sha256(proof.read_bytes()).hexdigest()!=pricing['source_sha256']:
                raise ValueError('stage pricing source identity mismatch')
            after.update({k:pricing[k] for k in rates})
        for limit,used in [('max_api_calls','api_calls'),('max_total_input_tokens','input_tokens'),('max_total_output_tokens','output_tokens'),('max_estimated_cost','estimated_cost')]:
            after[limit]=totals[used]+inc[limit]
        if auth.get('preserve_limits') is True:
            if window is None or pricing is not None or any(
                    after[key]>before[key] for key in keys):
                raise ValueError('continuation stage must preserve cumulative limits')
            after=before
        else:
            for key in ('max_planning_calls','max_generation_calls','max_repair_calls'):after[key]=after['max_api_calls']
        row={'authorization_path':str(source),'authorization_sha256':sha,'before_limits':before,'after_limits':after,
             'baseline_call_ids':[r['call_id'] for r in ledger['calls']],'increment':inc,'source_reference':auth['source_reference'],'registered_at':_now()}
        if window is not None:row['execution_window']=dict(window)
        ledger.setdefault('authorization_revisions',[]).append(row);ledger['limits']=after;ledger['active_authorization_sha256']=sha
        _write(path,ledger);return row


def _window_project_runs(window):
    """Validate explicit project/run pairs; never infer cross-project authority."""
    keys=set(window)
    if keys not in ({'anchor','max_seconds','project_id','run_id'},
                    {'anchor','max_seconds','project_runs'}):
        raise ValueError('invalid first-dispatch stage window')
    if (window['anchor']!='FIRST_REQUEST_STARTED' or type(window['max_seconds']) not in (int,float)
            or not __import__('math').isfinite(window['max_seconds']) or not 0<window['max_seconds']<=86400):
        raise ValueError('invalid first-dispatch stage window')
    pairs=window.get('project_runs',[{k:window.get(k) for k in ('project_id','run_id')}])
    if (not isinstance(pairs,list) or not pairs or any(not isinstance(pair,dict)
            or set(pair)!={'project_id','run_id'}
            or any(not isinstance(pair[k],str) or not pair[k].strip() for k in pair) for pair in pairs)):
        raise ValueError('invalid first-dispatch stage project/run pairs')
    result=[(pair['project_id'],pair['run_id']) for pair in pairs]
    if len(set(result))!=len(result):raise ValueError('duplicate first-dispatch stage project/run pair')
    return result


def _stage_window(ledger, authorization_reference, project_id, run_id):
    """Read the single original-ledger window; never create a clock here."""
    sha=ledger.get('active_authorization_sha256')
    if not sha:return None
    stage=next(r for r in ledger['authorization_revisions'] if r['authorization_sha256']==sha)
    window=stage.get('execution_window')
    if window is None:return None
    source=pathlib.Path(stage['authorization_path'])
    source_raw=source.read_bytes()
    if (str(pathlib.Path(authorization_reference or '').resolve())!=str(source)
            or hashlib.sha256(source_raw).hexdigest()!=sha):
        raise ProviderBudgetExhausted('STAGE_WINDOW_AUTHORIZATION_MISMATCH')
    spec={k:v for k,v in window.items() if k not in {'started_at','deadline','first_call_id'}}
    if spec!=json.loads(source_raw).get('execution_window'):
        raise ProviderBudgetExhausted('STAGE_WINDOW_AUTHORIZATION_MISMATCH')
    if (project_id,run_id) not in _window_project_runs(spec):
        raise ProviderBudgetExhausted('STAGE_WINDOW_PROJECT_SCOPE_MISMATCH')
    if ('started_at' in window) != ('deadline' in window):
        raise ProviderBudgetExhausted('STAGE_WINDOW_INVALID_ANCHOR')
    if 'started_at' in window and (type(window['started_at']) not in (int,float)
            or not __import__('math').isfinite(window['started_at'])
            or window['deadline']!=window['started_at']+window['max_seconds'] or not window.get('first_call_id')):
        raise ProviderBudgetExhausted('STAGE_WINDOW_INVALID_ANCHOR')
    return window


def stage_execution_window(path, authorization_reference, project_id, run_id):
    """Read-only clock projection for the existing Session cancellation path."""
    path=pathlib.Path(path)
    with _locked(path):
        window=_stage_window(_read(path,{}),authorization_reference,project_id,run_id)
        return dict(window) if window is not None else None


def _check_stage_window(window, now):
    if window is not None and 'started_at' in window:
        if now<window['started_at']:raise ProviderBudgetExhausted('STAGE_WINDOW_CLOCK_REGRESSION')
        if now>=window['deadline']:raise ProviderBudgetExhausted('STAGE_WINDOW_EXPIRED')


def _check_stage(ledger, limits, authorization_reference, estimated_input, requested_output):
    sha=ledger.get('active_authorization_sha256')
    if not sha:return
    import hashlib
    stage=next(r for r in ledger['authorization_revisions'] if r['authorization_sha256']==sha)
    source=pathlib.Path(stage['authorization_path'])
    if str(pathlib.Path(authorization_reference or '').resolve())!=str(source) or hashlib.sha256(source.read_bytes()).hexdigest()!=sha:
        raise ProviderBudgetExhausted('STAGE_AUTHORIZATION_MISMATCH')
    if any(limits.get(k)!=v for k,v in stage['after_limits'].items()):
        raise ProviderBudgetExhausted('STAGE_LIMITS_MISMATCH')
    old=set(stage['baseline_call_ids']);part={'calls':[r for r in ledger['calls'] if r['call_id'] not in old]}
    _recompute_totals(part,limits);used=part['totals'];inc=stage['increment']
    next_values={'max_api_calls':used['api_calls']+1,'max_total_input_tokens':used['input_tokens']+estimated_input,
                 'max_total_output_tokens':used['output_tokens']+requested_output,
                 'max_estimated_cost':used['estimated_cost']+_estimated_cost(estimated_input,requested_output,limits)}
    if any(v>inc[k] for k,v in next_values.items()):raise ProviderBudgetExhausted('STAGE_INCREMENT_EXHAUSTED')


def reserve_call(
    *,
    case_id: str,
    purpose: str,
    model: str,
    request_identity: str,
    estimated_input_tokens: int,
    requested_output_tokens: int,
    retry_count: int,
    run_id: str | None = None,
    provider: str | None = None,
    execution_policy: str = "limited",
    authorization_reference: str | None = None,
    prior_request_identities: tuple[str, ...] = (),
    durable_response_required: bool = False,
    purpose_partitions: tuple = (),
) -> dict[str, Any] | None:
    """Reserve one live transport call before it is sent."""
    if execution_policy not in {"limited", "accounting_only"}:
        raise ValueError("unknown execution policy")
    if execution_policy == "accounting_only" and not authorization_reference:
        raise ValueError("accounting-only execution requires explicit authorization")
    path = configured_ledger_path()
    if path is None:
        return None
    limits = configured_limits()
    if execution_policy == "limited" and not budget_configured():
        raise ProviderBudgetExhausted("PROVIDER_BUDGET_EXHAUSTED: complete run-level limits are required")
    with _locked(path):
        ledger = _read(path, limits)
        _check_stage(ledger, limits, authorization_reference, max(0,int(estimated_input_tokens)), max(0,int(requested_output_tokens)))
        effective_run_id=str(run_id if run_id is not None else os.environ.get('CGKN_BENCHMARK_RUN_ID',''))
        _check_stage_window(_stage_window(ledger,authorization_reference,str(case_id or ''),effective_run_id),time.time())
        identities={str(request_identity or ''),*prior_request_identities}
        for existing in ledger.get("calls", []):
            if (isinstance(existing,dict) and existing.get('request_identity') in identities
                    and (existing.get('status')=='INTERRUPTED_UNKNOWN' or existing.get('submission_outcome_unknown'))):
                raise ProviderBudgetExhausted('PROVIDER_CALL_IDENTITY_ALREADY_UNKNOWN: reconcile saved outcome before any new submission')
            if (
                isinstance(existing, dict)
                and existing.get("request_identity") in identities
                and str(existing.get("status", "")) not in TERMINAL_CALL_STATES
            ):
                raise ProviderBudgetExhausted(
                    "PROVIDER_CALL_IDENTITY_ALREADY_NONTERMINAL: reconcile before retry"
                )
        _recompute_totals(ledger, limits)
        totals = dict(ledger.get("totals", {}))
        next_calls = int(totals.get("api_calls", 0)) + 1
        next_input = int(totals.get("input_tokens", 0)) + max(0, int(estimated_input_tokens))
        next_output = int(totals.get("output_tokens", 0)) + max(0, int(requested_output_tokens))
        next_cost = round(float(totals.get("estimated_cost", 0.0)) + _estimated_cost(
            max(0, int(estimated_input_tokens)), max(0, int(requested_output_tokens)), limits
        ), 8)
        checks = (
            ("max_api_calls", next_calls),
            ("max_total_input_tokens", next_input),
            ("max_total_output_tokens", next_output),
            ("max_estimated_cost", next_cost),
        )
        purpose_family = _purpose_family(purpose)
        family_limit_name = {
            "PLANNING": "max_planning_calls",
            "GENERATION": "max_generation_calls",
            "REPAIR": "max_repair_calls",
        }[purpose_family]
        family_calls = sum(
            _purpose_family(str(item.get("purpose", ""))) == purpose_family
            and str(item.get("status", "")) != "CANCELLED_BEFORE_SEND"
            for item in ledger.get("calls", [])
        ) + 1
        checks = (*checks, (family_limit_name, family_calls))
        exceeded = [name for name, value in checks if limits.get(name) is not None and value > limits[name]]
        # Extra purpose reservations narrow the original shared allowance; they
        # never replace its totals. Check under the same lock as reservation.
        for partition in purpose_partitions:
            if (not isinstance(partition, dict) or set(partition) != {'name', 'purposes', 'exclude', 'max_calls'}
                    or type(partition['max_calls']) is not int or partition['max_calls'] < 0
                    or type(partition['exclude']) is not bool
                    or not isinstance(partition['purposes'], list)
                    or not all(isinstance(p, str) for p in partition['purposes'])):
                raise ValueError('INVALID_PURPOSE_PARTITION')
            def selected(value):
                return (value in partition['purposes']) != partition['exclude']
            if selected(purpose):
                count = sum(selected(row.get('purpose', '')) for row in ledger.get('calls', [])
                            if row.get('status') != 'CANCELLED_BEFORE_SEND')
                if count + 1 > partition['max_calls']:
                    exceeded.append('purpose_partition:' + str(partition['name']))
        if exceeded and execution_policy == "limited":
            ledger["updated_at"] = _now()
            ledger["last_block"] = {"at": _now(), "case_id": case_id, "purpose": purpose, "limits": exceeded}
            _write(path, ledger)
            raise ProviderBudgetExhausted("PROVIDER_BUDGET_EXHAUSTED: " + ",".join(exceeded))
        call = {
            "execution_policy": execution_policy,
            "authorization_reference": authorization_reference,
            "observed_historical_limit_excesses": exceeded,
            "call_id": uuid.uuid4().hex,
            "run_id": str(run_id if run_id is not None else os.environ.get("CGKN_BENCHMARK_RUN_ID", "")),
            "job_id": str(os.environ.get("CGKN_MODEL_JOB_ID", "")),
            "attempt_id": str(os.environ.get("CGKN_MODEL_ATTEMPT_ID", "")),
            "case_id": str(case_id or ""),
            "purpose": str(purpose or "provider_call"),
            "provider": str(provider if provider is not None else (os.environ.get("CGKN_PROVIDER_NAME", "qwen") or "qwen")),
            "model": str(model or ""),
            "reserved_at": _now(),
            "request_started_at": None,
            "response_received_at": None,
            "duration_seconds": None,
            "reserved_input_tokens": max(0, int(estimated_input_tokens)),
            "reserved_output_tokens": max(0, int(requested_output_tokens)),
            "input_tokens": "TOKEN_USAGE_UNAVAILABLE",
            "output_tokens": "TOKEN_USAGE_UNAVAILABLE",
            "total_tokens": "TOKEN_USAGE_UNAVAILABLE",
            "http_status": None,
            "retry_count": max(0, int(retry_count)),
            "estimated_cost": _estimated_cost(estimated_input_tokens, requested_output_tokens, limits),
            "pricing_basis": {k:limits[k] for k in ('input_cost_per_million','output_cost_per_million')},
            "request_identity": str(request_identity or ""),
            "call_mode": "LIVE_CALL",
            "durable_response_required": durable_response_required,
            "status": "RESERVED",
            "owner_pid": os.getpid(),
            "owner_process_instance_id": PROCESS_INSTANCE_ID,
        }
        ledger["limits"] = limits
        ledger["calls"].append(call)
        _recompute_totals(ledger, limits)
        ledger["updated_at"] = _now()
        _write(path, ledger)
        return {"path": str(path), "call_id": call["call_id"], "run_id": call["run_id"],
                "job_id": call["job_id"], "attempt_id": call["attempt_id"],
                "started_monotonic": time.monotonic()}


def mark_request_started(reservation: dict[str, Any] | None) -> None:
    if not reservation:
        return
    path = pathlib.Path(str(reservation["path"]))
    with _locked(path):
        limits = configured_limits()
        ledger = _read(path, limits)
        target = next((item for item in ledger["calls"] if item.get("call_id") == reservation["call_id"]), None)
        if target is None or target.get("status") != "RESERVED":
            raise RuntimeError("provider call must be RESERVED before REQUEST_STARTED")
        window=_stage_window(ledger,target.get('authorization_reference'),target['case_id'],target['run_id'])
        now=time.time();_check_stage_window(window,now)
        if window is not None and 'started_at' not in window:
            window.update(started_at=now,deadline=now+window['max_seconds'],first_call_id=target['call_id'])
        target["status"] = "REQUEST_STARTED"
        target["request_started_at"] = datetime.fromtimestamp(now,timezone.utc).isoformat()
        target["owner_pid"] = os.getpid()
        target["owner_process_instance_id"] = PROCESS_INSTANCE_ID
        _recompute_totals(ledger, limits)
        ledger["updated_at"] = _now()
        _write(path, ledger)


def mark_response_received(
    reservation: dict[str, Any] | None,
    *,
    response: dict[str, Any] | None,
    http_status: int | str | None,
) -> None:
    if not reservation:
        return
    path = pathlib.Path(str(reservation["path"]))
    with _locked(path):
        limits = configured_limits()
        ledger = _read(path, limits)
        target = next((item for item in ledger["calls"] if item.get("call_id") == reservation["call_id"]), None)
        if target is None or target.get("status") != "REQUEST_STARTED":
            raise RuntimeError("provider call must be REQUEST_STARTED before RESPONSE_RECEIVED")
        if target.get('durable_response_required'):
            if not isinstance(response, dict):
                raise ValueError('AUTHORITATIVE_RESPONSE_REQUIRED')
            archive = path.parent / (path.stem + '.responses') / (str(target['call_id']) + '.json')
            envelope = {'kind': 'ProviderTerminalResponse', 'call_id': target['call_id'],
                        'request_identity': target['request_identity'], 'response': response}
            if archive.exists():
                if json.loads(archive.read_text(encoding='utf-8')) != envelope:
                    raise ValueError('CONFLICTING_AUTHORITATIVE_RESPONSE')
            else:
                _write(archive, envelope)
            target['authoritative_response_ref'] = str(archive)
            target['authoritative_response_sha256'] = hashlib.sha256(archive.read_bytes()).hexdigest()
            target['actual_model'] = str(response.get('model') or 'UNKNOWN')
            target['terminal_commit_state'] = 'RESPONSE_PENDING_COMMIT'
        target["status"] = "RESPONSE_RECEIVED"
        target["response_received_at"] = _now()
        target["duration_seconds"] = round(time.monotonic() - float(reservation["started_monotonic"]), 6)
        target["http_status"] = http_status
        request_id = str((response or {}).get("id", "")).strip()
        if request_id:
            target["provider_request_id"] = request_id
        actual_input, actual_output = _usage_tokens((response or {}).get("usage", {}))
        if actual_input is not None:
            target["input_tokens"] = actual_input
        if actual_output is not None:
            target["output_tokens"] = actual_output
        if actual_input is not None and actual_output is not None:
            target["total_tokens"] = actual_input + actual_output
        _recompute_totals(ledger, limits)
        ledger["updated_at"] = _now()
        _write(path, ledger)


def _usage_tokens(usage: dict[str, Any] | None) -> tuple[int | None, int | None]:
    doc = usage if isinstance(usage, dict) else {}
    input_value = doc.get("input_tokens", doc.get("prompt_tokens"))
    output_value = doc.get("output_tokens", doc.get("completion_tokens"))
    try:
        input_tokens = int(input_value) if input_value is not None else None
    except (TypeError, ValueError):
        input_tokens = None
    try:
        output_tokens = int(output_value) if output_value is not None else None
    except (TypeError, ValueError):
        output_tokens = None
    return input_tokens, output_tokens


def finalize_call(
    reservation: dict[str, Any] | None,
    *,
    usage: dict[str, Any] | None,
    http_status: int | str | None,
    status: str,
) -> None:
    if not reservation:
        return
    path = pathlib.Path(str(reservation["path"]))
    call_id = str(reservation["call_id"])
    with _locked(path):
        limits = configured_limits()
        ledger = _read(path, limits)
        target = next((item for item in ledger["calls"] if item.get("call_id") == call_id), None)
        if target is None:
            return
        prior_status = str(target.get("status", ""))
        if status == 'SUCCEEDED' and target.get('durable_response_required'):
            archive = pathlib.Path(target.get('authoritative_response_ref', ''))
            if (not archive.is_file() or hashlib.sha256(archive.read_bytes()).hexdigest()
                    != target.get('authoritative_response_sha256')):
                raise ValueError('SUCCEEDED_REQUIRES_DURABLE_RESPONSE')
            envelope = json.loads(archive.read_text(encoding='utf-8'))
            if (envelope.get('call_id') != call_id or envelope.get('request_identity') != target['request_identity']
                    or target.get('actual_model') in (None, '', 'UNKNOWN')):
                raise ValueError('TERMINAL_RESPONSE_IDENTITY_UNBOUND')
            target['terminal_commit_state'] = 'COMMITTED'
        if prior_status == "RESERVED":
            target["status"] = "CANCELLED_BEFORE_SEND"
            target["cancelled_at"] = _now()
            target["terminal_reason"] = "transport_not_started"
            target["input_tokens"] = "TOKEN_USAGE_UNAVAILABLE"
            target["output_tokens"] = "TOKEN_USAGE_UNAVAILABLE"
            target["total_tokens"] = "TOKEN_USAGE_UNAVAILABLE"
            target["estimated_cost"] = "PRICE_NOT_AVAILABLE"
            _recompute_totals(ledger, limits)
            ledger["updated_at"] = _now()
            _write(path, ledger)
            return
        actual_input, actual_output = _usage_tokens(usage)
        # Record uncertainty before idempotent late-usage early returns. Reliable
        # usage settles cost, but does not prove that a lost result was committed.
        if str(status or '').upper()=='INTERRUPTED_UNKNOWN' or prior_status=='INTERRUPTED_UNKNOWN' or target.get('submission_outcome_unknown'):
            target['status']='INTERRUPTED_UNKNOWN'
            target['submission_outcome_unknown']=True
            target['terminal_reason']='request_submission_outcome_requires_explicit_reconciliation'
            _recompute_totals(ledger,limits)
            ledger['updated_at']=_now()
            _write(path,ledger)
        # Late reliable usage must survive a racing unknown/failure finalization.
        # Repeated settlement is idempotent; conflicting usage is not silently applied.
        if prior_status in TERMINAL_CALL_STATES and isinstance(target.get("input_tokens"), int) and isinstance(target.get("output_tokens"), int):
            if actual_input is None or actual_output is None:
                return
            if (actual_input, actual_output) == (target["input_tokens"], target["output_tokens"]):
                return
            raise ValueError("CONFLICTING_PROVIDER_USAGE_SETTLEMENT")
        if actual_input is not None:
            target["input_tokens"] = max(0, actual_input)
        if actual_output is not None:
            target["output_tokens"] = max(0, actual_output)
        if actual_input is not None and actual_output is not None:
            target["total_tokens"] = actual_input + actual_output
            target["estimated_cost"] = _estimated_cost(actual_input, actual_output, _call_pricing(ledger,target,limits))
        else:
            target["input_tokens"] = "TOKEN_USAGE_UNAVAILABLE"
            target["output_tokens"] = "TOKEN_USAGE_UNAVAILABLE"
            target["total_tokens"] = "TOKEN_USAGE_UNAVAILABLE"
            target["estimated_cost"] = "PRICE_NOT_AVAILABLE"
        target["duration_seconds"] = round(time.monotonic() - float(reservation["started_monotonic"]), 6)
        target["http_status"] = http_status
        requested_status = str(status or "FAILED").upper()
        if requested_status=='INTERRUPTED_UNKNOWN' or prior_status=='INTERRUPTED_UNKNOWN' or target.get('submission_outcome_unknown'):
            target['status']='INTERRUPTED_UNKNOWN'
            target['submission_outcome_unknown']=True
            target['terminal_reason']='request_submission_outcome_requires_explicit_reconciliation'
        else:
            target["status"] = "SUCCEEDED" if requested_status in {"PASS", "SUCCEEDED"} else "FAILED"
        target["finished_at"] = _now()
        _recompute_totals(ledger, limits)
        ledger["updated_at"] = _now()
        _write(path, ledger)


def http_status_from_error(error: str) -> int | None:
    match = re.search(r"\bHTTP\s+(\d{3})\b", str(error or ""), flags=re.I)
    return int(match.group(1)) if match else None


def configured_cache_mode() -> str:
    mode = str(os.environ.get("CGKN_PROVIDER_CACHE_MODE", "off")).strip().lower() or "off"
    if mode not in {"off", "read_write", "replay_only"}:
        raise RuntimeError("invalid external Provider cache mode")
    return mode


def _cache_path(request_identity: str) -> pathlib.Path | None:
    root = str(os.environ.get("CGKN_PROVIDER_RESPONSE_CACHE_DIR", "")).strip()
    if not root:
        return None
    identity = str(request_identity or "").strip().lower()
    if not re.fullmatch(r"[0-9a-f]{64}", identity):
        raise RuntimeError("external Provider cache identity must be SHA-256")
    return pathlib.Path(root).resolve() / identity[:2] / f"{identity}.json"


def load_cached_response(request_identity: str) -> dict[str, Any] | None:
    """Load an exact response replay without counting it as a live API call."""
    mode = configured_cache_mode()
    path = _cache_path(request_identity)
    if mode == "off" or path is None or not path.is_file():
        return None
    try:
        envelope = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if envelope.get("request_identity") != request_identity or envelope.get("call_mode") != "CACHE_REPLAY":
        return None
    response = envelope.get("response")
    return dict(response) if isinstance(response, dict) else None


def store_cached_response(request_identity: str, response: dict[str, Any]) -> None:
    """Persist an exact Provider response only when read-write cache is explicit."""
    if configured_cache_mode() != "read_write":
        return
    path = _cache_path(request_identity)
    if path is None:
        return
    with _locked(path):
        _write(path, {
            "kind": "CGKNExternalProviderResponseCacheEntry",
            "schema_version": "1.0",
            "request_identity": request_identity,
            "call_mode": "CACHE_REPLAY",
            "created_at": _now(),
            "response": response,
            "contains_credentials": False,
        })


def load_authoritative_response(request_identity: str) -> dict[str, Any] | None:
    """Read-only exact terminal recovery; never retry or rewrite uncertainty."""
    path=configured_ledger_path()
    if path is None or not path.is_file():return None
    identities={request_identity,request_identity.removeprefix('sha256:'),
                'sha256:'+request_identity.removeprefix('sha256:')}
    with _locked(path):
        rows=_read(path,configured_limits())['calls']
        for row in reversed(rows):
            if row.get('request_identity') not in identities or row.get('status') not in {'SUCCEEDED','RESPONSE_RECEIVED'}:
                continue
            ref=row.get('authoritative_response_ref')
            if not ref:continue
            archive=pathlib.Path(ref)
            if not archive.is_file():continue
            raw=archive.read_bytes()
            if hashlib.sha256(raw).hexdigest()!=row.get('authoritative_response_sha256'):
                raise ValueError('AUTHORITATIVE_RESPONSE_HASH_MISMATCH')
            envelope=json.loads(raw)
            if envelope.get('call_id')!=row['call_id'] or envelope.get('request_identity')!=row['request_identity']:
                raise ValueError('AUTHORITATIVE_RESPONSE_IDENTITY_MISMATCH')
            return envelope['response']
    return None

