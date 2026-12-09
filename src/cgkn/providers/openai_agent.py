"""Project Agent entry for ordinary, explicitly authorized OpenAI API work."""

import argparse
import hashlib
import json
import math
import os
import re
import sys
import time
from http.client import HTTPException
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import HTTPRedirectHandler, Request, build_opener

from jsonschema import Draft202012Validator

from cgkn.application.agent_context import project_decision_context
from cgkn.providers import budget
from cgkn.providers.model_binding import bind_model


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def api_key():
    key = os.environ.get("OPENAI_API_KEY", "").strip()
    if not key and os.name == "nt":
        import winreg

        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as env:
                key = winreg.QueryValueEx(env, "OPENAI_API_KEY")[0].strip()
        except FileNotFoundError:
            pass
    if not key:
        raise ValueError("OPENAI_API_KEY is unavailable")
    return key


def request(key, path, body=None, beta=None, submission=None):
    headers = {"Authorization": f"Bearer {key}", "Content-Type": "application/json"}
    if beta:
        headers["OpenAI-Beta"] = beta
    if submission:
        headers["Idempotency-Key"] = submission
    wire = body if body is None or isinstance(body, bytes) else _wire(body)
    started = time.monotonic()
    try:
        with build_opener(NoRedirect()).open(
            Request("https://api.openai.com/v1/" + path, wire, headers), timeout=60
        ) as response:
            result = json.load(response)
            return {
                "http_status": response.status,
                "request_id": response.headers.get("x-request-id"),
                "elapsed_seconds": round(time.monotonic() - started, 6),
                "result": result,
            }
    except HTTPError as error:
        with error:
            try:
                code = json.load(error).get("error", {}).get("code")
            except (ValueError, AttributeError):
                code = None
        return {
            "http_status": error.code,
            "request_id": error.headers.get("x-request-id"),
            "error_code": code,
            "elapsed_seconds": round(time.monotonic() - started, 6),
        }


def models(key):
    inventory = request(key, "models")
    if inventory["http_status"] != 200:
        raise ValueError(f"Model inventory HTTP {inventory['http_status']}")
    return sorted(item["id"] for item in inventory["result"]["data"])


def _wire(body):
    return json.dumps(body, ensure_ascii=False, allow_nan=False, separators=(',', ':')).encode('utf-8')


def _goal_binding(state, goal_id):
    goals = state['goals']
    lineage = []
    visited = set()
    current = goal_id
    while current:
        goal = goals.get(current)
        if not goal or current in visited or goal.get('agent_update', {}).get('status') == 'retired':
            raise ValueError(f'--goal requires an active goal with valid ancestry: {goal_id}')
        visited.add(current)
        row = {key: goal[key] for key in ('id', 'goal', 'parent_goal_id', 'requirement_refs') if key in goal}
        if current == 'root':
            row.setdefault('goal', state['project']['goal'])
        update = goal.get('agent_update', {})
        if update:
            row['agent_update'] = {key: update[key] for key in ('summary', 'status', 'ref')
                                   if key in update}
        lineage.append(row)
        current = goal.get('parent_goal_id')
    return {'id': goal_id, 'lineage': lineage}


def prepare_responses(args, prompt, *, instructions=None, tools=()):
    """Prepare one fresh decision. The only history entry point is explicit tool continuation."""
    if not isinstance(prompt, str) or not prompt.strip():
        raise ValueError('Responses requires a nonempty task')
    config = getattr(args, 'config', None)
    goal_id = getattr(args, 'goal', None)
    focus = getattr(args, 'focus', ())
    full = getattr(args, 'full', False)
    resources = getattr(args, 'resources', False)
    if not config and (focus or full or resources or goal_id is not None):
        raise ValueError('Project context options require --config')
    if goal_id is not None and (not isinstance(goal_id, str) or not goal_id.strip() or ':' in goal_id):
        raise ValueError('--goal requires an existing bare goal ID')
    if config:
        from veriarbor.onboarding import PROJECT_WORK_INSTRUCTIONS

        view = project_decision_context(config, focus=focus, full=full, resources=resources,
                                        operational=goal_id is not None)
        if args.project != view['project_id']:
            raise ValueError('--project must match the configured project')
        context = {'task': prompt, 'project': view['project_id'], 'run': view['run_id'],
                   'scope': view['scope'], 'current_context': view['state']}
        if goal_id is not None:
            bound = view
            if goal_id not in bound['state']['goals']:
                bound = project_decision_context(config, focus=(f'goal:{goal_id}',), operational=True)
                if (bound['project_id'], bound['run_id']) != (view['project_id'], view['run_id']):
                    raise ValueError('Goal binding and current context refer to different projects or runs')
            context['goal_binding'] = _goal_binding(bound['state'], goal_id)
        prompt = _wire(context).decode('utf-8')
        instructions = (PROJECT_WORK_INSTRUCTIONS + '\n\n' + instructions
                        if instructions else PROJECT_WORK_INSTRUCTIONS)
    body = {
        "model": args.model, "input": prompt, "max_output_tokens": args.max_output,
        "service_tier": "default", "store": False, "truncation": "disabled",
    }
    if args.reasoning:
        body["reasoning"] = {"effort": args.reasoning}
    if instructions:
        body['instructions'] = instructions
    if tools:
        if any(tool.get('type') != 'function' or not tool.get('name') for tool in tools):
            raise ValueError('Bounded Responses accepts only named local functions')
        if len({tool['name'] for tool in tools}) != len(tools):
            raise ValueError('Duplicate Responses function name')
        body['tools'] = list(tools)
    return body


def response_function_calls(body, receipt):
    """Return the validated pending (call ID, function name, arguments) tuples."""
    if receipt.get('request_sha256') != hashlib.sha256(_wire(body)).hexdigest():
        raise ValueError('Responses continuation does not match the prior input')
    result = receipt.get('result', {})
    if (receipt.get('http_status') != 200 or not receipt['model_binding']['exact_match']
            or result.get('status') != 'completed' or receipt.get('input_exceeded_reservation')):
        raise ValueError('Responses continuation requires a completed, budgeted response')
    functions = {tool['name']: tool for tool in body.get('tools', [])}
    history = body['input'] if isinstance(body['input'], list) else []
    seen = {item['call_id'] for item in history if item.get('type') == 'function_call'}
    calls = []
    for item in result['output']:
        if item['type'] in {'message', 'reasoning'}:
            continue
        if item['type'] != 'function_call':
            raise ValueError('Unexpected Responses output item in local function exchange')
        call_id, name = item['call_id'], item['name']
        if not call_id or call_id in seen or name not in functions or item.get('status') != 'completed':
            raise ValueError('Invalid or unregistered Responses function call')
        arguments = json.loads(item['arguments'])
        if not isinstance(arguments, dict) or not Draft202012Validator(
                functions[name].get('parameters') or {}).is_valid(arguments):
            raise ValueError(f'Invalid arguments for Responses function {name}')
        calls.append((call_id, name, arguments))
        seen.add(call_id)
    return calls


def continue_responses(body, receipt, outputs):
    """Keep the active exchange intact. Outputs come from the caller's authorized tools."""
    calls = response_function_calls(body, receipt)
    if not calls or set(outputs) != {call_id for call_id, _, _ in calls}:
        raise ValueError('Provide exactly one output for each pending Responses call ID')
    prior_input = body['input']
    if isinstance(prior_input, str):
        prior_input = [{'role': 'user', 'content': prior_input}]
    tool_outputs = [{'type': 'function_call_output', 'call_id': call_id,
                     'output': _wire(outputs[call_id]).decode('utf-8')} for call_id, _, _ in calls]
    return {**body, 'input': [*prior_input, *receipt['result']['output'], *tool_outputs]}


def responses(key, args, prompt):
    body = prepare_responses(args, prompt)
    if args.subagents:
        if not args.accept_provider_spend_risk:
            raise ValueError("Hosted Multi-agent requires explicit authorization for variable spend")
        bind_model("openai", args.model, None, models(key), {args.model})
        body["multi_agent"] = {"enabled": True, "max_concurrent_subagents": args.subagents}
        return request(key, "responses", body, beta="responses_multi_agent=v1")
    return send_bounded_response(key, args, body)


def send_bounded_response(key, args, body):
    """Dispatch one prepared decision or continuation through the existing budget ledger."""
    if (body.keys() - {'model', 'input', 'max_output_tokens', 'service_tier', 'store', 'truncation',
                       'reasoning', 'instructions', 'tools'}
            or body['model'] != args.model or body['max_output_tokens'] != args.max_output
            or type(args.max_output) is not int or args.max_output <= 0
            or body['service_tier'] != 'default' or body['store'] is not False
            or body['truncation'] != 'disabled'
            or any(tool.get('type') != 'function' for tool in body.get('tools', []))
            or not _text_responses_input(body['input'])):
        raise ValueError('Unsupported bounded Responses request')
    limits = budget.configured_limits()
    rates = (limits["input_cost_per_million"], limits["output_cost_per_million"])
    cap = limits["max_estimated_cost"]
    if not budget.configured_ledger_path() or not budget.budget_configured() or any(
        value is None or not math.isfinite(value) or value <= 0 for value in (*rates, cap)
    ):
        raise ValueError("Set the existing Provider ledger, limits and verified model rates before dispatch")
    if not args.project:
        raise ValueError("Bounded Responses requires --project")
    wire = _wire(body)
    if key.encode('utf-8') in wire:
        raise ValueError('Responses request contains API credentials')
    binding = bind_model("openai", args.model, None, models(key), {args.model})
    # Budget the exact serialized byte count and protocol framing for messages and functions.
    items = body['input'] if isinstance(body['input'], list) else [body['input']]
    reserved_input = len(wire) + 1024 + 64 * (len(items) + len(body.get('tools', [])))
    digest = hashlib.sha256(wire).hexdigest()
    evidence = getattr(args, 'evidence_dir', None)
    if evidence and not evidence.is_dir():
        raise ValueError('--evidence-dir must be an existing authorized directory')
    reservation = budget.reserve_call(
        case_id=args.project, purpose="generation", provider="openai", model=args.model,
        request_identity=digest, durable_response_required=bool(evidence),
        estimated_input_tokens=reserved_input, requested_output_tokens=args.max_output,
        retry_count=0,
    )
    try:
        if evidence:
            with (evidence / (reservation['call_id'] + '.request.json')).open('xb') as file:
                file.write(wire)
        budget.mark_request_started(reservation)
        receipt = request(key, "responses", wire)
        result = receipt.get("result", {})
        usage = result.get("usage")
        http_status = receipt["http_status"]
        budget.mark_response_received(reservation, response=result, http_status=http_status)
        actual_model = result.get("model")
        matches = actual_model == binding["bound_model"]
        status = "SUCCEEDED" if result.get("status") == "completed" and matches else "FAILED"
        if http_status >= 500 or http_status == 408 or (http_status == 200 and not usage):
            status = "INTERRUPTED_UNKNOWN"
        budget.finalize_call(reservation, usage=usage, http_status=http_status, status=status)
    except (OSError, HTTPException, ValueError, KeyboardInterrupt):
        budget.finalize_call(
            reservation, usage=None, http_status=None, status="INTERRUPTED_UNKNOWN",
        )
        raise
    receipt["ledger_call_id"] = reservation["call_id"]
    receipt['request_sha256'] = digest
    receipt['reserved_input_tokens'] = reserved_input
    receipt["model_binding"] = {**binding, "actual_model": actual_model, "exact_match": matches}
    if usage:
        cached = usage.get("input_tokens_details", {}).get("cached_tokens", 0)
        input_tokens = usage["input_tokens"]
        output_tokens = usage["output_tokens"]
        receipt["estimated_usd"] = (
            (input_tokens - cached) * rates[0] + cached * args.cached_input_rate
            + output_tokens * rates[1]
        ) / 1_000_000 if args.cached_input_rate is not None else (
            input_tokens * rates[0] + output_tokens * rates[1]
        ) / 1_000_000
        receipt["input_exceeded_reservation"] = input_tokens > reserved_input
    if evidence:
        with (evidence / (reservation['call_id'] + '.receipt.json')).open('x', encoding='utf-8') as file:
            file.write(_wire(receipt).decode('utf-8').replace(key, '[redacted]'))
    return receipt


def _text_responses_input(value):
    if isinstance(value, str):
        return bool(value.strip())
    if not isinstance(value, list) or not value:
        return False
    for item in value:
        if not isinstance(item, dict):
            return False
        kind = item.get('type', 'message')
        if kind == 'message':
            content = item.get('content')
            if not isinstance(content, str) and not (isinstance(content, list) and all(
                    isinstance(part, dict) and part.get('type') in {'input_text', 'output_text', 'refusal'}
                    for part in content)):
                return False
        elif kind == 'function_call_output':
            if not isinstance(item.get('output'), str):
                return False
        elif kind not in {'function_call', 'reasoning'}:
            return False
    return True


def positive(value):
    number = int(value)
    if number <= 0:
        raise argparse.ArgumentTypeError("must be positive")
    return number


def nonnegative_rate(value):
    amount = float(value)
    if not math.isfinite(amount) or amount < 0:
        raise argparse.ArgumentTypeError("must be a finite nonnegative rate")
    return amount


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("models")
    respond = commands.add_parser("responses", help="read a plain-text prompt from stdin")
    respond.add_argument("--project")
    respond.add_argument("--max-output", type=positive, required=True)
    respond.add_argument("--cached-input-rate", type=nonnegative_rate)
    respond.add_argument("--reasoning")
    respond.add_argument('--config', type=Path)
    respond.add_argument('--goal', help='Bind this decision to an existing project goal ID')
    respond.add_argument('--focus', action='append', default=[])
    respond.add_argument('--full', action='store_true')
    respond.add_argument('--resources', action='store_true')
    respond.add_argument('--evidence-dir', type=Path)
    start = commands.add_parser("start", help="create an independent session from stdin")
    start.add_argument("--budget-cents", type=positive, required=True)
    start.add_argument("--hosted", action="store_true")
    for command in (respond, start):
        command.add_argument("--model", required=True)
        command.add_argument("--subagents", type=positive)
        command.add_argument("--accept-provider-spend-risk", action="store_true")
    for name in ("status", "items", "turns", "subagents", "send", "cancel"):
        command = commands.add_parser(name)
        command.add_argument("session")
        if name in ("items", "turns", "subagents"):
            command.add_argument("--after")
        if name in ("items", "turns"):
            command.add_argument("--subagent")
        if name == "send":
            command.add_argument("--submission", required=True)
            command.add_argument("--accept-provider-spend-risk", action="store_true")
    args = parser.parse_args()
    try:
        key = api_key()
        receipt = dispatch(key, args)
        print(json.dumps(receipt, ensure_ascii=True).replace(key, "[redacted]"))
        binding = receipt.get("model_binding")
        return int(receipt.get("http_status", 200) >= 300 or (
            binding is not None and (
                not binding["exact_match"] or receipt["result"].get("status") != "completed"
                or receipt.get("input_exceeded_reservation", False)
            )
        ))
    except (OSError, HTTPException, ValueError, budget.ProviderBudgetExhausted) as error:
        # Transport exception messages can contain connection details. Keep them out of logs.
        print(str(error).replace(key, "[redacted]")
              if isinstance(error, (ValueError, budget.ProviderBudgetExhausted))
              and "key" in locals() else type(error).__name__, file=sys.stderr)
        return 1


def dispatch(key, args):
    command = args.command
    if command == "models":
        return {"models": models(key)}
    if command in ("start", "responses", "send"):
        prompt = sys.stdin.buffer.read().decode("utf-8").strip()
        if not prompt or key in prompt:
            raise ValueError("Supply nonempty UTF-8 input without API credentials")
    if command == "responses":
        return responses(key, args, prompt)
    beta = "agents=v1"
    path = "agents/sessions"
    if command == "start":
        if not args.accept_provider_spend_risk:
            raise ValueError("Managed session budgets are best effort; explicit authorization required")
        from veriarbor.onboarding import PROJECT_WORK_INSTRUCTIONS

        bind_model("openai", args.model, None, models(key), {args.model})
        agent = {"model": args.model}
        if args.subagents:
            agent["multi_agent"] = {"enabled": True, "max_concurrent_subagents": args.subagents}
        return request(key, path, {
            "agent": agent, "environment": {"type": "openai_hosted" if args.hosted else "none"},
            "spend_control": {"limit": args.budget_cents},
            "input": PROJECT_WORK_INSTRUCTIONS + "\n\n" + prompt, "stream": False,
        }, beta=beta)
    if not re.fullmatch(r"[A-Za-z0-9_-]+", args.session):
        raise ValueError("Invalid session ID")
    path += f"/{args.session}"
    if command in ("items", "turns", "subagents"):
        subagent = getattr(args, "subagent", None)
        if subagent:
            if not re.fullmatch(r"[A-Za-z0-9_-]+", subagent):
                raise ValueError("Invalid subagent ID")
            path += f"/subagents/{subagent}"
        query = {"limit": 100}
        if args.after:
            query["after"] = args.after
        return request(key, f"{path}/{command}?{urlencode(query)}", beta=beta)
    if command == "status":
        return request(key, path, beta=beta)
    if command == "cancel":
        event = {"type": "agent.session.input.cancel"}
    else:
        if not args.accept_provider_spend_risk:
            raise ValueError("Continuing managed work requires authorization for variable spend")
        event = {
            "type": "agent.session.input.message",
            "input": [{"role": "user", "content": [{"type": "input_text", "text": prompt}]}],
        }
    return request(key, path + "/events", {"events": [event]}, beta=beta,
                   submission=args.submission if command == "send" else None)


if __name__ == "__main__":
    sys.exit(main())
