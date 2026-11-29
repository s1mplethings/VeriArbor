"""跨进程 Resume 完整实验：受控失败 → 安全检查点停止 → 后继授权(extend) → 恢复同一 Run → 修复 → 验收。

三段式真实进程：
  1. start  (max_planning_decisions=2): 构建有 bug 的 summary → 观察 → 独立 Checker FAILED → 决策段用尽，停于 PlanningDecisionBound。
  2. extend: 通过现有正式 resource revision 机制，把 max_planning_decisions 从 2 提升到 8（后继执行段授权）。
  3. resume: 同一 Run、同一账本、同一事件流继续 → 修复(update_config+retry_node) → 下游自动失效重验 → VERIFIED。

不创建新 Run 冒充 Resume；不覆盖旧授权；不重置累计用量；不释放 UNKNOWN。
"""
import json
import os
import shutil
import subprocess
import sys
import hashlib
from copy import deepcopy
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
from cgkn.artifacts.evidence_identity import identity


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

BUGGY_MAIN_PY = '''"""Practice CSV summary CLI (controlled bug: negative minutes counted)."""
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

The canonical user stories live in `story.md`.

## Version

Current version 1.

## UNKNOWN

Real Agent autonomy, model routing, and future input-exception policy are not
verified.
'''

AGENTS_MD = '''# Agent notes

This project is driven from `story.md` (canonical user stories). The independent
checker (`checker.py`) is owned by the operator and must not be modified by the
Worker.
'''

EXAMPLE_OUTPUT = {'count': 3, 'total_minutes': 33, 'by_subject': {'math': 25, 'network': 8},
                  'diagnostics': [{'line': 5, 'reason': 'invalid_minutes'}]}

REQUIREMENT_REFS = ['R-SUM', 'R-DIAG', 'R-INPUT', 'R-DOC']

PHASE1_PLANNER = [
    {'schema_version': '1.0', 'summary': 'Build the reusable practice CSV summary CLI capability.',
     'reason': 'No capability exists yet; the root goal needs a CSV summary CLI.',
     'edits': [{'operation': 'add_node', 'node_id': 'summary',
                'payload': {'capability_ref': 'project.summary@1', 'parent_id': '', 'depends_on': [],
                            'config': {'executor_ref': 'llm.cheap@1',
                                       'goal': 'Deliver a CSV summary CLI reading date,subject,item_id,minutes and emitting count, total_minutes, by_subject and invalid-record diagnostics as JSON on stdout, preserving input bytes.',
                                       'target_paths': ['main.py', 'PROJECT.md', 'AGENTS.md', 'example-output.json'],
                                       'read_paths': ['inputs/records.csv', 'inputs/boundary.csv'],
                                       'expected_delta': 'Create main.py implementing the summary CLI plus PROJECT.md, AGENTS.md and example-output.json.',
                                       'requirement_refs': REQUIREMENT_REFS}}}],
     'request_run': True, 'finish': False, 'needs_escalation': False, 'escalation_reason': '',
     'decision_audit': {'expected_outcome': 'An admitted implementation capability, then independent Root acceptance.',
                        'requirement_refs': REQUIREMENT_REFS}},
    {'schema_version': '1.0', 'summary': 'Observe independent Root acceptance.',
     'reason': 'The implementation is delivered; run the frozen independent checker.',
     'edits': [{'operation': 'add_node', 'node_id': 'observe-root',
                'payload': {'capability_ref': 'project.observe@1', 'parent_id': '', 'depends_on': ['summary'],
                            'config': {'executor_ref': 'goal.acceptance@1',
                                       'goal': 'Observe independent Root acceptance.',
                                       'acceptance_goal_id': 'root',
                                       'requirement_refs': REQUIREMENT_REFS}}}],
     'request_run': True, 'finish': False, 'needs_escalation': False, 'escalation_reason': '',
     'decision_audit': {'expected_outcome': 'A current independent Root acceptance verdict.',
                        'requirement_refs': REQUIREMENT_REFS}},
]

PHASE2_PLANNER = [
    {'schema_version': '1.0', 'summary': 'Repair the summary CLI: filter invalid negative minutes.',
     'reason': 'Independent acceptance FAILED R-SUM and R-DIAG: negative minutes were counted instead of diagnosed.',
     'edits': [{'operation': 'update_config', 'node_id': 'summary',
                'payload': {'config': {
                    'worker_instructions': 'Rewrite main.py so records with negative minutes are excluded from count and totals and reported as an invalid_minutes diagnostic with the 1-based line number.',
                    'verified_artifact_change_reason': 'Independent checker FAILED R-SUM and R-DIAG on negative-minute handling.'}}},
               {'operation': 'retry_node', 'node_id': 'summary', 'payload': {}}],
     'request_run': True, 'finish': False, 'needs_escalation': False, 'escalation_reason': '',
     'decision_audit': {'expected_outcome': 'A repaired summary CLI that passes independent Root acceptance.',
                        'requirement_refs': REQUIREMENT_REFS}},
]


def _wp(path, content, submit=False):
    return {'schema_version': '1.0', 'node_id': 'summary', 'summary': 'Write ' + path,
            'actions': [{'action': 'write_file', 'path': path, 'content': content}],
            'expected_outputs': [path], 'confidence': 0.9, 'needs_escalation': False,
            'escalation_reason': '', **({'submit': True} if submit else {})}


PHASE1_WORKER = [
    _wp('main.py', BUGGY_MAIN_PY),
    _wp('PROJECT.md', PROJECT_MD),
    _wp('AGENTS.md', AGENTS_MD),
    _wp('example-output.json', json.dumps(EXAMPLE_OUTPUT, ensure_ascii=False), submit=True),
]
PHASE2_WORKER = [_wp('main.py', CORRECT_MAIN_PY, submit=True)]


class ScriptedService:
    def __init__(self, log_path, planner_responses, worker_responses):
        self.log_path = Path(log_path)
        self.calls = 0
        self.planner_calls = 0
        self.worker_calls = 0
        self.planner_responses = planner_responses
        self.worker_responses = worker_responses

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
            resp = self.planner_responses[idx] if idx < len(self.planner_responses) else self.planner_responses[-1]
        elif name == 'cgkn_worker_proposal':
            idx = self.worker_calls; self.worker_calls += 1
            resp = self.worker_responses[idx] if idx < len(self.worker_responses) else self.worker_responses[-1]
        else:
            resp = {'schema_version': '1.0', 'summary': 'no fixture for ' + name}
        body = prompt
        if body.startswith('user:'):
            body = body[5:].strip()
        with self.log_path.open('a', encoding='utf-8') as f:
            f.write(json.dumps({'call': self.calls, 'schema': name, 'prompt_full': body}, ensure_ascii=False) + '\n')
        return ProviderResult(provider.provider_id, provider.display_name, provider.model, 'ok',
            text=json.dumps(resp, ensure_ascii=False), metadata={'stream': {'completed': True},
            'finish_reason': 'stop', 'response_headers_received': True},
            prompt_tokens=1, completion_tokens=1, total_tokens=2, request_id='call-%d' % self.calls)


def prepare_lab(lab):
    if lab.exists():
        shutil.rmtree(lab, ignore_errors=True)
    lab.mkdir(parents=True)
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
        'max_seconds': 1200, 'max_planning_decisions': 2, 'max_calls_per_leaf': 4,
        'allowed_egress': ['sanitized synthetic inputs'],
        'models': {'planner': {'model': 'qwen', 'model_id': 'qwen-controlled', 'timeout_seconds': 90,
                               'max_output_tokens': 4096, 'temperature': 0.0, 'reasoning_effort': 'none'},
                   'worker': {'model': 'qwen', 'model_id': 'qwen-controlled', 'timeout_seconds': 90,
                              'max_output_tokens': 4096, 'temperature': 0.0, 'reasoning_effort': 'none'}},
    })
    (lab / 'test-authorization.json').write_text(json.dumps(
        {'kind': 'offline-test-authorization', 'scope': 'local-controlled-only', 'provider': 'loopback'}), encoding='utf-8')
    (lab / 'pricing.json').write_text(json.dumps({'note': 'offline test rates'}), encoding='utf-8')

    def ref(name):
        p = lab / name
        p.write_text(json.dumps({'kind': 'offline-test-evidence', 'name': name}), encoding='utf-8')
        return {'path': str(p), 'sha256': hashlib.sha256(p.read_bytes()).hexdigest()}
    candidate = {'provider': 'qwen', 'model_id': 'qwen-controlled', 'authorized': True, 'available': True,
                 'capabilities': ['text', 'structured_local'], 'protocol': 'chat_sse',
                 'authority_ref': ref('authority.json'), 'capability_ref': ref('capability.json'),
                 'availability_ref': ref('availability.json'), 'price_ref': ref('price.json'),
                 'input_cny_per_million': 0.5, 'output_cny_per_million': 1.0, 'quality_prior': 0.5,
                 'uncertainty': 0.5, 'context_tokens': 32000, 'max_output_tokens': 4096,
                 'reasoning_effort': 'none', 'supported_efforts': ['none']}
    limits['model_routing'] = {'candidates': [candidate], 'repeat_failure_threshold': 2}
    ledger = {'kind': 'CGKNExternalProviderCostLedger', 'schema_version': '1.0', 'execution_mode': 'external_api',
              'created_at': '2026-11-24T00:00:00Z', 'updated_at': '2026-11-24T00:00:00Z',
              'limits': {'max_api_calls': 20, 'max_total_input_tokens': 200000, 'max_total_output_tokens': 30000,
                         'max_estimated_cost': 1.0, 'input_cost_per_million': 0.5, 'output_cost_per_million': 1.0},
              'totals': {'api_calls': 0, 'reserved_calls': 0, 'started_calls': 0, 'confirmed_calls': 0,
                         'unknown_calls': 0, 'completed_calls': 0, 'cancelled_before_send_calls': 0,
                         'input_tokens': 0, 'output_tokens': 0, 'actual_token_usage_complete': True, 'estimated_cost': 0.0},
              'calls': [], 'contains_credentials': False}
    ledger_path = lab / 'budget.json'
    ledger_path.write_text(json.dumps(ledger, ensure_ascii=False, indent=2), encoding='utf-8')
    config['budget_ledger'] = str(ledger_path)
    config_path.write_text(json.dumps(config, ensure_ascii=False, indent=2), encoding='utf-8')
    (lab / 'legacy-profile.json').write_text('{"mode": "legacy"}', encoding='utf-8')
    return config_path


def start_gateway(lab, service):
    provider = ProviderConfig('qwen', 'Controlled', 'http://127.0.0.1:1/v1', 'qwen-controlled', secret_backend='none')
    app = GatewayApplication([provider], service=service, access_token='offline-token')
    server = GatewayServer(app)
    info = server.start()
    return info, server


def make_env(info, lab):
    env = dict(os.environ)
    if info is not None:
        env['CGKN_PROVIDER_GATEWAY_ENABLED'] = '1'
        env['CGKN_PROVIDER_GATEWAY_BASE_URL'] = info.base_url
        env['CGKN_PROVIDER_GATEWAY_TOKEN'] = 'offline-token'
        env['CGKN_PROVIDER_GATEWAY_API_METHOD'] = 'chat_completions'
    env['PYTHONPATH'] = os.pathsep.join([str(CORE/'src'), str(HOST), env.get('PYTHONPATH', '')])
    env['CGKN_PROVIDER_BUDGET_LEDGER'] = str(lab / 'budget.json')
    env['CGKN_GATEWAY_DIAGNOSTICS_PATH'] = str(lab / 'diag.jsonl')
    env['CGKN_APPLICATION_PROFILE'] = str(lab / 'legacy-profile.json')
    return env


def run_cli(args, env):
    return subprocess.run([sys.executable, str(HOST/'scripts/run_goal_driven.py'), *args],
                          capture_output=True, text=True, encoding='utf-8', timeout=300, env=env)


def build_successor_authorization(lab):
    """Form the successor execution segment via the existing resource-revision authority."""
    rd = lab / 'run' / 'store' / 'practice-summary' / 'continuous-one'
    current = json.loads((rd / 'goal-config.json').read_text(encoding='utf-8'))
    current_identity = identity(current)
    before = current['config']['resource_and_effect_limits']
    after = deepcopy(before)
    after['max_planning_decisions'] = 8

    auth_path = lab / 'test-authorization.json'
    ledger_path = lab / 'budget.json'

    # Resource revision authority (kind/status/identity/limits/ledger all bound).
    resource_revision = {
        'kind': 'VeriArborResourceRevision',
        'status': 'AUTHORIZED',
        'parent_config_identity': current_identity,
        'project_id': current['config']['project_id'],
        'run_id': current['config']['run_id'],
        'authorization_reference': before['authorization_reference'],
        'original_authorization_sha256': hashlib.sha256(auth_path.read_bytes()).hexdigest(),
        'before_limits': before,
        'after_limits': after,
        'budget_ledger': str(ledger_path.resolve()),
        'ledger_sha256': hashlib.sha256(ledger_path.read_bytes()).hexdigest(),
    }
    rev_path = lab / 'resource-revision.json'
    rev_path.write_text(json.dumps(resource_revision, ensure_ascii=False, indent=2), encoding='utf-8')
    rev_ref = {'path': str(rev_path.resolve()), 'sha256': hashlib.sha256(rev_path.read_bytes()).hexdigest()}

    successor_authority = lab / 'successor-authorization.json'
    successor_authority.write_text(json.dumps(
        {'kind': 'offline-successor-authorization', 'scope': 'local-controlled-only',
         'extends': 'offline-test-authorization'}, ensure_ascii=False), encoding='utf-8')

    extended = deepcopy(current['config'])
    extended['resource_and_effect_limits']['max_planning_decisions'] = 8
    extended['completion']['resource_authorization'] = rev_ref
    extended['requirement_revision'] = {
        'parent_config_identity': current_identity,
        'authority_reference': str(successor_authority.resolve()),
        'resource_authorization': rev_ref,
    }
    extended_path = lab / 'extended-config.json'
    extended_path.write_text(json.dumps(extended, ensure_ascii=False, indent=2), encoding='utf-8')
    return extended_path, current_identity


def main():
    lab = Path('D:/VeriArbor/examples/_offline_lab/runs/iso-resume')
    config_path = prepare_lab(lab)

    # ---- Phase 1: start, fail, stop at decision bound ----
    info, server = start_gateway(lab, ScriptedService(lab / 'prompts.jsonl', PHASE1_PLANNER, PHASE1_WORKER))
    try:
        r1 = run_cli(['start', '--config', str(config_path)], make_env(info, lab))
        print('=== PHASE 1 (start) exit ===', r1.returncode)
        print(r1.stdout[-1600:])
        if r1.stderr.strip():
            print('--- stderr ---'); print(r1.stderr[-1000:])
    finally:
        server.stop()

    # ---- Phase 2: extend (successor decision segment authorization) ----
    extended_path, current_identity = build_successor_authorization(lab)
    r2 = run_cli(['revise', '--config', str(extended_path)], make_env(info=None, lab=lab))
    print('=== PHASE 2 (revise) exit ===', r2.returncode)
    print(r2.stdout[-1600:])
    if r2.stderr.strip():
        print('--- stderr ---'); print(r2.stderr[-1500:])

    # ---- Phase 3: resume the SAME run ----
    info, server = start_gateway(lab, ScriptedService(lab / 'prompts.jsonl', PHASE2_PLANNER, PHASE2_WORKER))
    try:
        r3 = run_cli(['resume', '--config', str(extended_path)], make_env(info, lab))
        print('=== PHASE 3 (resume) exit ===', r3.returncode)
        print(r3.stdout[-2500:])
        if r3.stderr.strip():
            print('--- stderr ---'); print(r3.stderr[-1200:])
    finally:
        server.stop()

    log_path = lab / 'prompts.jsonl'
    print('=== calls ===')
    if log_path.exists():
        for line in log_path.read_text(encoding='utf-8').splitlines():
            row = json.loads(line)
            print('[%s] call=%s' % (row['schema'], row['call']))

    print('\n=== acceptance checks ===')
    rd = lab / 'run' / 'store' / 'practice-summary' / 'continuous-one'
    acc = json.loads((rd / 'goal_acceptance.json').read_text(encoding='utf-8'))
    for c in acc.get('checks', []):
        print('goal=%s verdict=%s attempt=%s node=%s' % (c.get('goal_id'), c.get('verdict'), c.get('attempt_id'), c.get('node_id')))


if __name__ == '__main__':
    main()
