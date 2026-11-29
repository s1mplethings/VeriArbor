"""Deterministic offline fixture for Experiment B: controlled business failure + recovery.

First Worker run writes a buggy main.py (negative minutes counted, not diagnosed).
The frozen independent checker FAILS R-SUM/R-DIAG. The next Planner decision repairs
via update_config + retry_node; the retried Worker writes the correct main.py. The
final observation re-runs the checker to VERIFIED.

Same loopback Gateway / real Host / real Core as orchestrate_fixture.py. No paid calls.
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


# Correct implementation (filters negative minutes)
CORRECT_MAIN_PY = '''"""Practice CSV summary CLI. Reads date,subject,item_id,minutes and emits JSON."""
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
            continue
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
    return {'count': count, 'total_minutes': total_minutes,
            'by_subject': by_subject, 'diagnostics': diagnostics}


if __name__ == '__main__':
    if len(sys.argv) != 2:
        print(json.dumps({'error': 'usage: python main.py <csv-path>'}), file=sys.stderr)
        sys.exit(2)
    print(json.dumps(summarize(sys.argv[1]), ensure_ascii=False))
'''

# Buggy implementation: negative minutes are counted instead of diagnosed
BUGGY_MAIN_PY = '''"""Practice CSV summary CLI (has a controlled bug)."""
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
            continue
        try:
            minutes = int(row[3])
        except (IndexError, ValueError):
            minutes = None
        if minutes is None:
            diagnostics.append({'line': line_number, 'reason': 'invalid_minutes'})
            continue
        count += 1
        total_minutes += minutes
        subject = row[1]
        by_subject[subject] = by_subject.get(subject, 0) + minutes
    return {'count': count, 'total_minutes': total_minutes,
            'by_subject': by_subject, 'diagnostics': diagnostics}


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
    'count': 3, 'total_minutes': 33, 'by_subject': {'math': 25, 'network': 8},
    'diagnostics': [{'line': 5, 'reason': 'invalid_minutes'}],
}

REQUIREMENT_REFS = ['R-SUM', 'R-DIAG', 'R-INPUT', 'R-DOC']


PLANNER_RESPONSES = [
    # Decision 1: build the summary capability (llm.cheap@1)
    {
        'schema_version': '1.0',
        'summary': 'Build the reusable practice CSV summary CLI capability.',
        'reason': 'No capability exists yet; the root goal needs a CSV summary CLI.',
        'edits': [{
            'operation': 'add_node', 'node_id': 'summary',
            'payload': {
                'capability_ref': 'project.summary@1', 'parent_id': '', 'depends_on': [],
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
        'request_run': True, 'finish': False, 'needs_escalation': False, 'escalation_reason': '',
        'decision_audit': {'expected_outcome': 'An admitted implementation capability, then independent Root acceptance.',
                           'requirement_refs': REQUIREMENT_REFS},
    },
    # Decision 2: observe Root acceptance (the checker FAILS here)
    {
        'schema_version': '1.0',
        'summary': 'Observe independent Root acceptance for the delivered summary CLI.',
        'reason': 'The implementation is delivered; run the frozen independent checker.',
        'edits': [{
            'operation': 'add_node', 'node_id': 'observe-root',
            'payload': {
                'capability_ref': 'project.observe@1', 'parent_id': '', 'depends_on': ['summary'],
                'config': {
                    'executor_ref': 'goal.acceptance@1',
                    'goal': 'Observe independent Root acceptance of the summary CLI deliverables.',
                    'acceptance_goal_id': 'root',
                    'requirement_refs': REQUIREMENT_REFS,
                },
            },
        }],
        'request_run': True, 'finish': False, 'needs_escalation': False, 'escalation_reason': '',
        'decision_audit': {'expected_outcome': 'A current independent Root acceptance verdict.',
                           'requirement_refs': REQUIREMENT_REFS},
    },
    # Decision 3: repair the failing summary capability and retry it
    {
        'schema_version': '1.0',
        'summary': 'Repair the summary CLI: filter invalid negative minutes.',
        'reason': 'Independent acceptance FAILED R-SUM and R-DIAG: negative minutes were counted instead of diagnosed with invalid_minutes and excluded.',
        'edits': [
            {'operation': 'update_config', 'node_id': 'summary',
             'payload': {'config': {
                 'worker_instructions': 'Rewrite main.py so records with negative minutes are excluded from count and totals and reported as an invalid_minutes diagnostic with the 1-based line number.',
                 'verified_artifact_change_reason': 'Independent checker FAILED R-SUM and R-DIAG on negative-minute handling.',
             }}},
            {'operation': 'retry_node', 'node_id': 'summary', 'payload': {}},
        ],
        'request_run': True, 'finish': False, 'needs_escalation': False, 'escalation_reason': '',
        'decision_audit': {'expected_outcome': 'A repaired summary CLI that passes independent Root acceptance.',
                           'requirement_refs': REQUIREMENT_REFS},
    },
    # Decision 4: observe Root acceptance again (should VERIFY after the fix)
    {
        'schema_version': '1.0',
        'summary': 'Re-observe independent Root acceptance after the repair.',
        'reason': 'The repaired implementation must be independently re-verified.',
        'edits': [{
            'operation': 'add_node', 'node_id': 'observe-root-2',
            'payload': {
                'capability_ref': 'project.observe@2', 'parent_id': '', 'depends_on': ['summary'],
                'config': {
                    'executor_ref': 'goal.acceptance@1',
                    'goal': 'Re-observe independent Root acceptance of the repaired summary CLI.',
                    'acceptance_goal_id': 'root',
                    'requirement_refs': REQUIREMENT_REFS,
                },
            },
        }],
        'request_run': True, 'finish': False, 'needs_escalation': False, 'escalation_reason': '',
        'decision_audit': {'expected_outcome': 'A VERIFIED Root acceptance verdict after the repair.',
                           'requirement_refs': REQUIREMENT_REFS},
    },
    # Decision 5: finish
    {
        'schema_version': '1.0',
        'summary': 'Finish: Root acceptance is satisfied.',
        'reason': 'The frozen independent checker verified the repaired summary CLI.',
        'edits': [],
        'request_run': False, 'finish': True, 'needs_escalation': False, 'escalation_reason': '',
        'decision_audit': {'expected_outcome': 'Close the run with current independent Root acceptance.',
                           'requirement_refs': REQUIREMENT_REFS},
    },
]


def _worker_proposal(path, content, submit=False):
    return {
        'schema_version': '1.0', 'node_id': 'summary',
        'summary': 'Write ' + path,
        'actions': [{'action': 'write_file', 'path': path, 'content': content}],
        'expected_outputs': [path], 'confidence': 0.9,
        'needs_escalation': False, 'escalation_reason': '',
        **({'submit': True} if submit else {}),
    }


# First run (buggy), then retry run (correct). The retry rewrites main.py only.
WORKER_RESPONSES = [
    _worker_proposal('main.py', BUGGY_MAIN_PY),
    _worker_proposal('PROJECT.md', PROJECT_MD),
    _worker_proposal('AGENTS.md', AGENTS_MD),
    _worker_proposal('example-output.json', json.dumps(EXAMPLE_OUTPUT, ensure_ascii=False), submit=True),
    # Retry run after repair: correct main.py and submit
    _worker_proposal('main.py', CORRECT_MAIN_PY, submit=True),
]


class ScriptedService:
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
            idx = self.planner_calls; self.planner_calls += 1
            resp = PLANNER_RESPONSES[idx] if idx < len(PLANNER_RESPONSES) else PLANNER_RESPONSES[-1]
        elif name == 'cgkn_worker_proposal':
            idx = self.worker_calls; self.worker_calls += 1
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


def _prepare_lab(lab, service_cls):
    """Mirrors orchestrate_fixture configuration; returns (config_path, gateway_info)."""
    if lab.exists():
        shutil.rmtree(lab, ignore_errors=True)
    lab.mkdir(parents=True)
    provider = ProviderConfig('qwen', 'Controlled', 'http://127.0.0.1:1/v1', 'qwen-controlled',
                              secret_backend='none')
    app = GatewayApplication([provider], service=service_cls(lab / 'prompts.jsonl'), access_token='offline-token')
    server = GatewayServer(app)
    info = server.start()
    subprocess.run([sys.executable, str(CORE/'examples/practice_summary/prepare.py'),
                    '--destination', str(lab)], check=True, capture_output=True, text=True)
    config_path = lab / 'config.json'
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
    return config_path, info, server


def _env(info, lab):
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
    return env


def main():
    lab = Path('D:/VeriArbor/examples/_offline_lab/runs/iso-failure')
    config_path, info, server = _prepare_lab(lab, ScriptedService)
    try:
        result = subprocess.run(
            [sys.executable, str(HOST/'scripts/run_goal_driven.py'), 'start', '--config', str(config_path)],
            capture_output=True, text=True, encoding='utf-8', timeout=300, env=_env(info, lab))
        print('=== start exit ===', result.returncode)
        print('=== start stdout (tail) ===')
        print(result.stdout[-5000:])
        print('=== start stderr (tail) ===')
        print(result.stderr[-4000:])
        log_path = lab / 'prompts.jsonl'
        print('=== calls ===')
        if log_path.exists():
            for line in log_path.read_text(encoding='utf-8').splitlines():
                row = json.loads(line)
                print('[%s] call=%s' % (row['schema'], row['call']))
    finally:
        server.stop()


if __name__ == '__main__':
    main()
