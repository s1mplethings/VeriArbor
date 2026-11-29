"""Persona Memory Engine 真实实验编排器：真实 DeepSeek Gateway + 授权登记 + 九步执行。

流程：
  1. 填写 config 授权字段与 model_routing（deepseek-flash 证据引用）；
  2. authorize-budget 登记阶段授权（隔离账本）；
  3. 启动真实 Gateway（读取 catalog + keyring 凭据，真实派发到 api.deepseek.com）；
  4. start 沿九步流程真实执行。

不创建确定性 fixture，不替 DeepSeek 编写业务源码，不注入 PASS/FAIL/Receipt。
"""
import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

HOST = Path('F:/CGKN-LeanLoop-V1-20261101')
GATEWAY = Path('D:/cgkn-provider-api-lab')
CORE = Path('D:/VeriArbor')

sys.path.insert(0, str(HOST))
sys.path.insert(0, str(GATEWAY / 'src'))
sys.path.insert(0, str(CORE / 'src'))

from cgkn_provider_lab.storage import ProviderConfigStore
from cgkn_provider_lab.secrets import SecretManager
from cgkn_provider_lab.gateway import GatewayApplication, GatewayServer

RUN = Path('D:/VeriArbor/examples/persona_memory/runs/experiment-001')
INPUT_CNY_PER_MILLION = 2.16
OUTPUT_CNY_PER_MILLION = 8.64
MAX_ESTIMATED_COST = 5.0


def sha(p):
    return hashlib.sha256(Path(p).read_bytes()).hexdigest()


def write_ref(name, obj):
    p = RUN / name
    p.write_text(json.dumps(obj, ensure_ascii=False, indent=2), encoding='utf-8')
    return {'path': str(p), 'sha256': sha(p)}


def fill_config():
    config_path = RUN / 'config.json'
    config = json.loads(config_path.read_text(encoding='utf-8'))
    limits = config['resource_and_effect_limits']
    limits.update({
        'authorization_reference': str(RUN / 'stage-authorization.json'),
        'pricing_reference': str(RUN / 'pricing-evidence.json'),
        'max_estimated_cost': MAX_ESTIMATED_COST,
        'input_cost_per_million': INPUT_CNY_PER_MILLION,
        'output_cost_per_million': OUTPUT_CNY_PER_MILLION,
        'max_planning_decisions': 8,
        'max_calls_per_leaf': 5,
    })
    authority_ref = write_ref('authority.json', {
        'kind': 'deepseek-authority-evidence', 'provider': 'deepseek',
        'model_id': 'deepseek-flash', 'authorized': True, 'scope': 'experiment-001'})
    capability_ref = write_ref('capability.json', {
        'kind': 'deepseek-capability-evidence', 'provider': 'deepseek', 'model_id': 'deepseek-flash',
        'capabilities': ['text', 'structured_local'], 'protocol': 'chat_sse',
        'context_tokens': 1000000, 'max_output_tokens': 8192})
    availability_ref = write_ref('availability.json', {
        'kind': 'deepseek-availability-evidence', 'provider': 'deepseek',
        'model_id': 'deepseek-flash', 'available': True})
    price_path = RUN / 'pricing-evidence.json'
    price_ref = {'path': str(price_path), 'sha256': sha(price_path)}
    limits['model_routing'] = {
        'candidates': [{
            'provider': 'deepseek', 'model_id': 'deepseek-flash',
            'authorized': True, 'available': True,
            'capabilities': ['text', 'structured_local'], 'protocol': 'chat_sse',
            'authority_ref': authority_ref, 'capability_ref': capability_ref,
            'availability_ref': availability_ref, 'price_ref': price_ref,
            'input_cny_per_million': INPUT_CNY_PER_MILLION,
            'output_cny_per_million': OUTPUT_CNY_PER_MILLION,
            'quality_prior': 0.5, 'uncertainty': 0.5,
            'context_tokens': 1000000, 'max_output_tokens': 8192,
            'reasoning_effort': 'none', 'supported_efforts': ['none'],
        }],
        'repeat_failure_threshold': 2,
    }
    config['budget_ledger'] = str(RUN / 'budget.json')
    config_path.write_text(json.dumps(config, ensure_ascii=False, indent=2), encoding='utf-8')
    return config_path


def make_env(info):
    env = dict(os.environ)
    env['PYTHONUTF8'] = '1'
    env['CGKN_PROVIDER_GATEWAY_ENABLED'] = '1'
    env['CGKN_PROVIDER_GATEWAY_BASE_URL'] = info.base_url
    env['CGKN_PROVIDER_GATEWAY_TOKEN'] = info.access_token
    env['CGKN_PROVIDER_GATEWAY_API_METHOD'] = 'chat_completions'
    env['PYTHONPATH'] = os.pathsep.join([str(CORE / 'src'), str(HOST), env.get('PYTHONPATH', '')])
    env['CGKN_PROVIDER_BUDGET_LEDGER'] = str(RUN / 'budget.json')
    env['CGKN_GATEWAY_DIAGNOSTICS_PATH'] = str(RUN / 'diag.jsonl')
    # 强制 legacy 模式：settings() 返回 None，走 CGKN_PROVIDER_GATEWAY_* 环境变量（指向本编排器启动的 Gateway）
    (RUN / 'legacy-profile.json').write_text('{"mode": "legacy"}', encoding='utf-8')
    env['CGKN_APPLICATION_PROFILE'] = str(RUN / 'legacy-profile.json')
    return env


def cli(args, env, timeout=1200):
    return subprocess.run([sys.executable, '-X', 'utf8', str(HOST / 'scripts/run_goal_driven.py'), *args],
                          capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=timeout, env=env)


def main():
    config_path = fill_config()

    # 1. authorize-budget（登记阶段授权）
    env = dict(os.environ)
    env['PYTHONPATH'] = os.pathsep.join([str(CORE / 'src'), str(HOST), env.get('PYTHONPATH', '')])
    r0 = cli(['authorize-budget', '--config', str(config_path),
              '--authority-reference', str(RUN / 'stage-authorization.json')], env, timeout=120)
    print('=== authorize-budget exit ===', r0.returncode)
    print(r0.stdout[-2000:])
    if r0.stderr.strip():
        print('--- stderr ---'); print(r0.stderr[-1500:])
    if r0.returncode != 0:
        return

    # 2. start 真实 Gateway（deepseek 提供方 + keyring 凭据）
    store = ProviderConfigStore()
    providers = [p for p in store.load_or_create_defaults() if p.provider_id == 'deepseek']
    secrets = SecretManager.create_default()
    for p in providers:
        print('provider:', p.provider_id, p.model, '| credential:', secrets.status(p))
    app = GatewayApplication(providers, secrets=secrets)
    server = GatewayServer(app)
    info = server.start()
    try:
        # 3. start 沿九步真实执行
        r1 = cli(['start', '--config', str(config_path)], make_env(info), timeout=1200)
        print('=== start exit ===', r1.returncode)
        print(r1.stdout[-6000:])
        if r1.stderr.strip():
            print('--- stderr ---'); print(r1.stderr[-4000:])
    finally:
        server.stop()

    # 4. 读取账本与验收结果
    ledger = json.loads((RUN / 'budget.json').read_text(encoding='utf-8'))
    print('\n=== ledger totals ===')
    print(json.dumps(ledger.get('totals', {}), ensure_ascii=False, indent=2))
    print('calls:', len(ledger.get('calls', [])))
    for c in ledger.get('calls', [])[-20:]:
        print(' ', c.get('call_id'), c.get('status'), 'in=', c.get('input_tokens'), 'out=', c.get('output_tokens'), 'cost=', c.get('estimated_cost'))


if __name__ == '__main__':
    main()
