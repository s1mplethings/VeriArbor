"""Persona Memory 实验 001 有界续行（本次授权：6 调用/100K 输入/16K 输出/¥2/60min）。"""
import json
import os
import subprocess
import sys
from pathlib import Path

HOST = Path('F:/CGKN-LeanLoop-V1-20261101')
GATEWAY = Path('D:/cgkn-provider-api-lab')
CORE = Path('D:/VeriArbor')
RUN = Path('D:/VeriArbor/examples/persona_memory/runs/experiment-001')

sys.path.insert(0, str(GATEWAY / 'src'))
sys.path.insert(0, str(CORE / 'src'))
sys.path.insert(0, str(HOST))

from cgkn_provider_lab.storage import ProviderConfigStore
from cgkn_provider_lab.secrets import SecretManager
from cgkn_provider_lab.gateway import GatewayApplication, GatewayServer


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
    (RUN / 'legacy-profile.json').write_text('{"mode": "legacy"}', encoding='utf-8')
    env['CGKN_APPLICATION_PROFILE'] = str(RUN / 'legacy-profile.json')
    return env


def cli(args, env, timeout=1800):
    return subprocess.run(
        [sys.executable, '-X', 'utf8', str(HOST / 'scripts/run_goal_driven.py'), *args],
        capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=timeout, env=env)


def main():
    store = ProviderConfigStore()
    providers = [p for p in store.load_or_create_defaults() if p.provider_id == 'deepseek']
    app = GatewayApplication(providers, secrets=SecretManager.create_default())
    server = GatewayServer(app)
    info = server.start()
    try:
        r = cli(['resume', '--config', str(RUN / 'config.json'),
                 '--feedback', str(RUN / 'resume-feedback.json')], make_env(info), timeout=1800)
        print('=== resume exit ===', r.returncode)
        print(r.stdout[-6000:] if r.stdout else '(no stdout)')
        if r.stderr:
            print('--- stderr ---')
            print(r.stderr[-4000:])
    finally:
        server.stop()

    ledger = json.loads((RUN / 'budget.json').read_text(encoding='utf-8'))
    print('\n=== ledger totals ===')
    print(json.dumps(ledger.get('totals', {}), ensure_ascii=False, indent=2))
    print('calls:', len(ledger.get('calls', [])))


if __name__ == '__main__':
    main()
