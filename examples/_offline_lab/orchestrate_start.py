"""Orchestrate the offline goal-driven start: local Gateway + logging fixture.

Captures the actual Planner/Worker request (prompt) to build the fixture.
No real Provider, no production ledger.
"""
import json, os, sys, subprocess, tempfile, threading, time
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


class LoggingService:
    """Captures prompts, returns a placeholder that will fail compile (to see the loop)."""
    def __init__(self, log_path):
        self.log_path = Path(log_path)
        self.calls = 0

    def invoke_one(self, provider, prompt, options):
        self.calls += 1
        ctx = REQUEST_CONTEXT.get() or {}
        progress = ctx.get('stream_progress')
        if progress:
            progress({'phase': 'submitted', 'initial_timeout': 180, 'idle_timeout': 120, 'age': 0})
        with self.log_path.open('a', encoding='utf-8') as f:
            # prompt is "user: <json>"; extract the JSON for full inspection
            body = prompt
            if body.startswith('user:'):
                body = body[5:].strip()
            f.write(json.dumps({'call': self.calls, 'prompt_full': body}, ensure_ascii=False) + '\n')
        return ProviderResult(provider.provider_id, provider.display_name, provider.model, 'ok',
            text='{}', metadata={'stream': {'completed': True}, 'finish_reason': 'stop',
            'response_headers_received': True}, prompt_tokens=1, completion_tokens=1, total_tokens=2,
            request_id=f'call-{self.calls}')


def main():
    lab = Path('D:/VeriArbor/examples/_offline_lab/runs/iso')
    import shutil
    if lab.exists():
        shutil.rmtree(lab, ignore_errors=True)
    lab.mkdir(parents=True)
    log_path = lab / 'prompts.jsonl'
    provider = ProviderConfig('qwen', 'Controlled', 'http://127.0.0.1:1/v1', 'qwen-controlled',
                              secret_backend='none')
    app = GatewayApplication([provider], service=LoggingService(log_path), access_token='offline-token')
    server = GatewayServer(app)
    info = server.start()
    try:
        # prepare config with a test authorization (prepare.py sets run_root=dest/'run')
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
        # sourced model_routing policy: offline test candidates with evidence refs
        def ref(name):
            p = lab / name
            p.write_text(json.dumps({'kind': 'offline-test-evidence', 'name': name}), encoding='utf-8')
            import hashlib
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
        # isolated test ledger (outside the product workspace)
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
        env['PYTHONPATH'] = os.pathsep.join([str(CORE/'src'), str(HOST), env.get('PYTHONPATH','')])
        env['CGKN_PROVIDER_BUDGET_LEDGER'] = str(lab / 'budget.json')
        env['CGKN_GATEWAY_DIAGNOSTICS_PATH'] = str(lab / 'diag.jsonl')
        # settings() returns None for legacy mode, so from_environment() (our env vars) is used
        (lab / 'legacy-profile.json').write_text('{"mode": "legacy"}', encoding='utf-8')
        env['CGKN_APPLICATION_PROFILE'] = str(lab / 'legacy-profile.json')

        result = subprocess.run(
            [sys.executable, str(HOST/'scripts/run_goal_driven.py'), 'start', '--config', str(config_path)],
            capture_output=True, text=True, encoding='utf-8', timeout=180, env=env)
        print('=== start stdout ===', result.stdout[-3000:])
        print('=== start stderr ===', result.stderr[-2000:])
        print('=== captured prompts ===')
        if log_path.exists():
            for line in log_path.read_text(encoding='utf-8').splitlines():
                print(line[:1200])
        diag = lab / 'diag.jsonl'
        print('=== diagnostics ===')
        if diag.exists():
            for line in diag.read_text(encoding='utf-8').splitlines():
                print(line[:800])
        print('=== lab dir ===', str(lab))
    finally:
        server.stop()


if __name__ == '__main__':
    main()
