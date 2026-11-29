"""Deterministic offline fixture: local Gateway + scripted Planner/Worker responses.

Runs the real goal-driven Host entry (scripts/run_goal_driven.py start) against the
real Core (D:/VeriArbor) and real Host (F:/CGKN-LeanLoop-V1-20261101), but with a
local loopback Gateway whose service returns canned, schema-valid responses.

This exercises the real admission, leaf-contract compilation, DAGRunner, Worker
file effects, independent checker and acceptance path WITHOUT any paid Provider.
"""
import json
import os
import shutil
import subprocess
import sys
import hashlib
from pathlib import Path

HOST = Path('F:/CGKN-LeanLoop-V1-20261101')
GATEWAY = Path('D:/cgkn-provider-api-lab')
CORE = Path('D:/VeriArbor')

sys.path.insert(0, str(HOST))
sys.path.insert(0, str(GATEWAY / 'src'))
sys.path.insert(0, str(CORE / 'src'))

from cgkn_provider_lab.models import ProviderConfig, ProviderResult
from cgkn_provider_lab.gateway import GatewayApplication, GatewayServer
from cgkn.providers.network_transport import REQUEST_CONTEXT


# ---------------------------------------------------------------------------
# Business artifacts (the actual deliverable the Worker must produce)
# ---------------------------------------------------------------------------
MAIN_PY = '''"""Practice CSV summary CLI. Reads date,subject,item_id,minutes and emits JSON."""
import csv
import json
import sys


def summarize(path):
    with open(path, newline='', encoding='utf-8') as handle:
        rows = list(csv.reader(handle))
    count = 0
    total_minutes = 0
    by_subject = {}
    diagnostics = []
    for line_number, row in enumerate(rows, start=1):
        if line_number == 1:
            continue  # header line
        try:
            minutes = int(row[3])
        except (IndexError, ValueError):
            minutes = None
        if minutes is None or minutes < 0 or minutes > 1440:
            diagnostics.append({'line': line_number, 'reason': 'invalid_minutes'})
            continue
        count += 1
        total_minutes += minutes
        subject = row[1]
        by_subject[subject] = by_subject.get(subject, 0) + minutes
    return {
        'count': count,
        'total_minutes': total_minutes,
        'by_subject': by_subject,
        'diagnostics': diagnostics,
    }


if __name__ == '__main__':
    if len(sys.argv) != 2:
        print(json.dumps({'error': 'usage: python main.py <csv-path>'}), file=sys.stderr)
        sys.exit(2)
    print(json.dumps(summarize(sys.argv[1]), ensure_ascii=False))
'''

PROJECT_MD = '''# Practice summary CLI

Deliverable for the reusable practice CSV summary CLI.

## Usage

```
python main.py <csv-path>
```

stdout is a JSON object with `count`, `total_minutes`, `by_subject`, and
`diagnostics` (an array of `{line, reason}` objects).

## Source

The canonical user stories live in `story.md`. This document is derived and must
not be treated as a second story source.

## Version

Current version 1.

## UNKNOWN

Real Agent autonomy, model routing, and future input-exception policy are not
verified.
'''

AGENTS_MD = '''# Agent notes

This project is driven from `story.md` (canonical user stories). The independent
checker (`checker.py`) is owned by the operator and must not be modified by the
Worker. Implementation is generated through Proposal / Admission / DAGRunner.
'''

EXAMPLE_OUTPUT = {
    'count': 3,
    'total_minutes': 33,
    'by_subject': {'math': 25, 'network': 8},
    'diagnostics': [{'line': 5, 'reason': 'invalid_minutes'}],
}

# ---------------------------------------------------------------------------
# Scripted model responses
# ---------------------------------------------------------------------------
REQUIREMENT_REFS = ['R-SUM', 'R-DIAG', 'R-INPUT', 'R-DOC']

PLANNER_RESPONSES = [
    # Decision 1: build the summary capability (llm.cheap@1 writing the deliverable)
    {
        'schema_version': '1.0',
        'summary': 'Build the reusable practice CSV summary CLI capability.',
        'reason': 'No capability exists yet; the root goal needs a CSV summary CLI with independently checkable outcomes and retained inputs.',
        'edits': [{
            'operation': 'add_node',
            'node_id': 'summary',
            'payload': {
                'capability_ref': 'project.summary@1',
                'parent_id': '',
                'depends_on': [],
                'config': {
                    'executor_ref': 'llm.cheap@1',
                    'goal': 'Deliver a CSV summary CLI reading date,subject,item_id,minutes and emitting count, total_minutes, by_subject and invalid-record diagnostics as JSON on stdout, preserving input bytes.',
                    'target_paths': ['main.py', 'PROJECT.md', 'AGENTS.md', 'example-output.json'],
                    'read_paths': ['inputs/records.csv', 'inputs/boundary.csv'],
                    'expected_delta': 'Create main.py implementing the summary CLI plus PROJECT.md, AGENTS.md and example-output.json.',
                    'requirement_refs': REQUIREMENT_REFS,
                },
            },
        }],
        'request_run': True,
        'finish': False,
        'needs_escalation': False,
        'escalation_reason': '',
        'decision_audit': {
            'expected_outcome': 'An admitted implementation capability writing main.py and delivery docs, then independent Root acceptance.',
            'requirement_refs': REQUIREMENT_REFS,
        },
    },
    # Decision 2: observe independent Root acceptance (runs the frozen checker)
    {
        'schema_version': '1.0',
        'summary': 'Observe independent Root acceptance for the delivered summary CLI.',
        'reason': 'The implementation is delivered; run the frozen independent checker to establish the Root acceptance verdict.',
        'edits': [{
            'operation': 'add_node',
            'node_id': 'observe-root',
            'payload': {
                'capability_ref': 'project.observe@1',
                'parent_id': '',
                'depends_on': ['summary'],
                'config': {
                    'executor_ref': 'goal.acceptance@1',
                    'goal': 'Observe independent Root acceptance of the summary CLI deliverables.',
                    'acceptance_goal_id': 'root',
                    'requirement_refs': REQUIREMENT_REFS,
                },
            },
        }],
        'request_run': True,
        'finish': False,
        'needs_escalation': False,
        'escalation_reason': '',
        'decision_audit': {
            'expected_outcome': 'A current independent Root acceptance verdict from the frozen checker.',
            'requirement_refs': REQUIREMENT_REFS,
        },
    },
    # Decision 3: finish (only reached if Root acceptance is VERIFIED)
    {
        'schema_version': '1.0',
        'summary': 'Finish: Root acceptance is satisfied.',
        'reason': 'The frozen independent checker verified the delivered summary CLI.',
        'edits': [],
        'request_run': False,
        'finish': True,
        'needs_escalation': False,
        'escalation_reason': '',
        'decision_audit': {
            'expected_outcome': 'Close the run with current independent Root acceptance.',
            'requirement_refs': REQUIREMENT_REFS,
        },
    },
]

WORKER_RESPONSES = [
    # Round 1: write main.py
    {
        'schema_version': '1.0',
        'node_id': 'summary',
        'summary': 'Write the summary CLI entrypoint.',
        'actions': [{'action': 'write_file', 'path': 'main.py', 'content': MAIN_PY}],
        'expected_outputs': ['main.py'],
        'confidence': 0.9,
        'needs_escalation': False,
        'escalation_reason': '',
    },
    # Round 2: write PROJECT.md
    {
        'schema_version': '1.0',
        'node_id': 'summary',
        'summary': 'Write the delivery PROJECT.md.',
        'actions': [{'action': 'write_file', 'path': 'PROJECT.md', 'content': PROJECT_MD}],
        'expected_outputs': ['PROJECT.md'],
        'confidence': 0.9,
        'needs_escalation': False,
        'escalation_reason': '',
    },
    # Round 3: write AGENTS.md
    {
        'schema_version': '1.0',
        'node_id': 'summary',
        'summary': 'Write the delivery AGENTS.md.',
        'actions': [{'action': 'write_file', 'path': 'AGENTS.md', 'content': AGENTS_MD}],
        'expected_outputs': ['AGENTS.md'],
        'confidence': 0.9,
        'needs_escalation': False,
        'escalation_reason': '',
    },
    # Round 4: write example-output.json and submit
    {
        'schema_version': '1.0',
        'node_id': 'summary',
        'summary': 'Write the example output and submit.',
        'actions': [{'action': 'write_file', 'path': 'example-output.json',
                     'content': json.dumps(EXAMPLE_OUTPUT, ensure_ascii=False)}],
        'expected_outputs': ['example-output.json'],
        'confidence': 0.9,
        'needs_escalation': False,
        'escalation_reason': '',
        'submit': True,
    },
]


class ScriptedService:
    """Returns canned responses keyed by the structured-output schema name."""

    def __init__(self, log_path):
        self.log_path = Path(log_path)
        self.calls = 0
        self.planner_calls = 0
        self.worker_calls = 0

    def _name(self, options):
        fmt = getattr(options, 'response_format', {}) or {}
        return (fmt.get('json_schema') or {}).get('name', '')

    def invoke_one(self, provider, prompt, options):
        self.calls += 1
        ctx = REQUEST_CONTEXT.get() or {}
        progress = ctx.get('stream_progress')
        if progress:
            progress({'phase': 'submitted', 'initial_timeout': 180, 'idle_timeout': 120, 'age': 0})
        name = self._name(options)
        if name == 'cgkn_agent_decision':
            idx = self.planner_calls
            self.planner_calls += 1
            resp = PLANNER_RESPONSES[idx] if idx < len(PLANNER_RESPONSES) else PLANNER_RESPONSES[-1]
        elif name == 'cgkn_worker_proposal':
            idx = self.worker_calls
            self.worker_calls += 1
            resp = WORKER_RESPONSES[idx] if idx < len(WORKER_RESPONSES) else WORKER_RESPONSES[-1]
        else:
            resp = {'schema_version': '1.0', 'summary': 'no fixture for ' + name}
        body = prompt
        if body.startswith('user:'):
            body = body[5:].strip()
        with self.log_path.open('a', encoding='utf-8') as f:
            f.write(json.dumps({'call': self.calls, 'schema': name,
                                'prompt_full': body}, ensure_ascii=False) + '\n')
        return ProviderResult(provider.provider_id, provider.display_name, provider.model, 'ok',
            text=json.dumps(resp, ensure_ascii=False), metadata={'stream': {'completed': True},
            'finish_reason': 'stop', 'response_headers_received': True},
            prompt_tokens=1, completion_tokens=1, total_tokens=2, request_id='call-%d' % self.calls)


def main():
    lab = Path('D:/VeriArbor/examples/_offline_lab/runs/iso')
    if lab.exists():
        shutil.rmtree(lab, ignore_errors=True)
    lab.mkdir(parents=True)
    log_path = lab / 'prompts.jsonl'
    provider = ProviderConfig('qwen', 'Controlled', 'http://127.0.0.1:1/v1', 'qwen-controlled',
                              secret_backend='none')
    app = GatewayApplication([provider], service=ScriptedService(log_path), access_token='offline-token')
    server = GatewayServer(app)
    info = server.start()
    try:
        dest = lab
        subprocess.run([sys.executable, str(CORE/'examples/practice_summary/prepare.py'),
                        '--destination', str(dest)], check=True, capture_output=True, text=True)
        config_path = dest / 'config.json'
        config = json.loads(config_path.read_text(encoding='utf-8'))
        limits = config['resource_and_effect_limits']
        limits.update({
            'authorization_reference': str(lab / 'test-authorization.json'),
            'billing_mode': 'api_estimated_with_frozen_upper_rates',
            'currency': 'CNY', 'pricing_reference': str(lab / 'pricing.json'),
            'max_api_calls': 20, 'max_input_tokens': 200000, 'max_output_tokens': 30000,
            'max_estimated_cost': 1.0, 'input_cost_per_million': 0.5, 'output_cost_per_million': 1.0,
            'max_seconds': 1200, 'max_planning_decisions': 8, 'max_calls_per_leaf': 4,
            'allowed_egress': ['sanitized synthetic inputs'],
            'models': {'planner': {'model': 'qwen', 'model_id': 'qwen-controlled',
                                   'timeout_seconds': 90, 'max_output_tokens': 4096,
                                   'temperature': 0.0, 'reasoning_effort': 'none'},
                       'worker': {'model': 'qwen', 'model_id': 'qwen-controlled',
                                  'timeout_seconds': 90, 'max_output_tokens': 4096,
                                  'temperature': 0.0, 'reasoning_effort': 'none'}},
        })
        (lab / 'test-authorization.json').write_text(json.dumps(
            {'kind': 'offline-test-authorization', 'scope': 'local-controlled-only',
             'provider': 'loopback'}), encoding='utf-8')
        (lab / 'pricing.json').write_text(json.dumps({'note': 'offline test rates'}), encoding='utf-8')

        def ref(name):
            p = lab / name
            p.write_text(json.dumps({'kind': 'offline-test-evidence', 'name': name}), encoding='utf-8')
            return {'path': str(p), 'sha256': hashlib.sha256(p.read_bytes()).hexdigest()}
        candidate = {
            'provider': 'qwen', 'model_id': 'qwen-controlled',
            'authorized': True, 'available': True,
            'capabilities': ['text', 'structured_local'], 'protocol': 'chat_sse',
            'authority_ref': ref('authority.json'), 'capability_ref': ref('capability.json'),
            'availability_ref': ref('availability.json'), 'price_ref': ref('price.json'),
            'input_cny_per_million': 0.5, 'output_cny_per_million': 1.0,
            'quality_prior': 0.5, 'uncertainty': 0.5,
            'context_tokens': 32000, 'max_output_tokens': 4096,
            'reasoning_effort': 'none', 'supported_efforts': ['none'],
        }
        limits['model_routing'] = {'candidates': [candidate], 'repeat_failure_threshold': 2}
        ledger = {
            'kind': 'CGKNExternalProviderCostLedger', 'schema_version': '1.0',
            'execution_mode': 'external_api', 'created_at': '2026-11-24T00:00:00Z',
            'updated_at': '2026-11-24T00:00:00Z',
            'limits': {'max_api_calls': 20, 'max_total_input_tokens': 200000,
                       'max_total_output_tokens': 30000, 'max_estimated_cost': 1.0,
                       'input_cost_per_million': 0.5, 'output_cost_per_million': 1.0},
            'totals': {'api_calls': 0, 'reserved_calls': 0, 'started_calls': 0,
                       'confirmed_calls': 0, 'unknown_calls': 0, 'completed_calls': 0,
                       'cancelled_before_send_calls': 0, 'input_tokens': 0, 'output_tokens': 0,
                       'actual_token_usage_complete': True, 'estimated_cost': 0.0},
            'calls': [], 'contains_credentials': False,
        }
        ledger_path = lab / 'budget.json'
        ledger_path.write_text(json.dumps(ledger, ensure_ascii=False, indent=2), encoding='utf-8')
        config['budget_ledger'] = str(ledger_path)
        config_path.write_text(json.dumps(config, ensure_ascii=False, indent=2), encoding='utf-8')

        env = dict(os.environ)
        env['CGKN_PROVIDER_GATEWAY_ENABLED'] = '1'
        env['CGKN_PROVIDER_GATEWAY_BASE_URL'] = info.base_url
        env['CGKN_PROVIDER_GATEWAY_TOKEN'] = 'offline-token'
        env['CGKN_PROVIDER_GATEWAY_API_METHOD'] = 'chat_completions'
        env['PYTHONPATH'] = os.pathsep.join([str(CORE/'src'), str(HOST), env.get('PYTHONPATH', '')])
        env['CGKN_PROVIDER_BUDGET_LEDGER'] = str(lab / 'budget.json')
        env['CGKN_GATEWAY_DIAGNOSTICS_PATH'] = str(lab / 'diag.jsonl')
        (lab / 'legacy-profile.json').write_text('{"mode": "legacy"}', encoding='utf-8')
        env['CGKN_APPLICATION_PROFILE'] = str(lab / 'legacy-profile.json')

        result = subprocess.run(
            [sys.executable, str(HOST/'scripts/run_goal_driven.py'), 'start', '--config', str(config_path)],
            capture_output=True, text=True, encoding='utf-8', timeout=240, env=env)
        print('=== start exit ===', result.returncode)
        print('=== start stdout ===')
        print(result.stdout[-6000:])
        print('=== start stderr ===')
        print(result.stderr[-6000:])
        print('=== planner/worker calls ===')
        if log_path.exists():
            for line in log_path.read_text(encoding='utf-8').splitlines():
                row = json.loads(line)
                print('[%s] call=%s' % (row['schema'], row['call']))
        print('=== lab dir ===', str(lab))
    finally:
        server.stop()


if __name__ == '__main__':
    main()
