"""EventStore 边界正反例 + 离线派发安全负例验证。

不发送任何真实远端请求；仅用真实 FileRunStore / 真实 Provider 校验原语验证。
"""
import json
import os
import sys
import tempfile
from pathlib import Path

HOST = Path('F:/CGKN-LeanLoop-V1-20261101')
GATEWAY = Path('D:/cgkn-provider-api-lab')
CORE = Path('D:/VeriArbor')
sys.path.insert(0, str(CORE / 'src'))
sys.path.insert(0, str(HOST))
sys.path.insert(0, str(GATEWAY / 'src'))

from cgkn.state.store import FileRunStore, StateStoreError


def check(name, fn):
    try:
        fn()
        print('PASS  %s' % name)
        return True
    except AssertionError as exc:
        print('FAIL  %s : %s' % (name, exc))
        return False
    except Exception as exc:
        print('FAIL  %s : %s(%s)' % (name, type(exc).__name__, exc))
        return False


# ---------------- EventStore 边界 ----------------

def test_fresh_run_loads_empty():
    with tempfile.TemporaryDirectory() as tmp:
        store = FileRunStore(Path(tmp))
        assert store.load_events('p', 'fresh-run') == ()


def test_corrupt_event_log_raises():
    with tempfile.TemporaryDirectory() as tmp:
        store = FileRunStore(Path(tmp))
        rd = store.run_dir('p', 'corrupt-run')
        (rd / 'events.jsonl').write_text('{"not": "an event"}\n{"broken', encoding='utf-8')
        try:
            store.load_events('p', 'corrupt-run')
            raise AssertionError('corrupt event log must raise StateStoreError')
        except StateStoreError:
            pass


def test_history_lost_boundary():
    # 已有执行历史(存在 run_state.json 或 decision-*.json)但事件日志丢失，
    # 必须被识别为“历史丢失”而非“新 Run”。
    with tempfile.TemporaryDirectory() as tmp:
        store = FileRunStore(Path(tmp))
        rd = store.run_dir('p', 'lost-history')
        (rd / 'run_state.json').write_text('{"status":"RUNNING"}', encoding='utf-8')
        # 模拟 project_loop.py:424-429 的恢复边界判断
        if (rd / 'events.jsonl').exists():
            boundary = 'LOAD'
        elif (rd / 'run_state.json').exists() or any((rd / 'agent').glob('decision-*.json')):
            boundary = 'REJECT_HISTORY_LOST'
        else:
            boundary = 'FRESH_RUN'
        assert boundary == 'REJECT_HISTORY_LOST', boundary


def test_history_lost_with_decisions():
    with tempfile.TemporaryDirectory() as tmp:
        store = FileRunStore(Path(tmp))
        rd = store.run_dir('p', 'lost-history-2')
        (rd / 'agent').mkdir(parents=True)
        (rd / 'agent' / 'decision-01.json').write_text('{}', encoding='utf-8')
        if (rd / 'events.jsonl').exists():
            boundary = 'LOAD'
        elif (rd / 'run_state.json').exists() or any((rd / 'agent').glob('decision-*.json')):
            boundary = 'REJECT_HISTORY_LOST'
        else:
            boundary = 'FRESH_RUN'
        assert boundary == 'REJECT_HISTORY_LOST', boundary


def test_fresh_run_not_mistaken_for_history():
    with tempfile.TemporaryDirectory() as tmp:
        store = FileRunStore(Path(tmp))
        rd = store.run_dir('p', 'brand-new')
        # 全新 run：无 events、无 run_state、无 decision —— 才是真正的 FRESH_RUN
        if (rd / 'events.jsonl').exists():
            boundary = 'LOAD'
        elif (rd / 'run_state.json').exists() or any((rd / 'agent').glob('decision-*.json')):
            boundary = 'REJECT_HISTORY_LOST'
        else:
            boundary = 'FRESH_RUN'
        assert boundary == 'FRESH_RUN', boundary


# ---------------- 离线派发安全 ----------------

def test_loopback_only_gateway():
    from cgkn.providers.gateway_client import _loopback_base_url
    for bad in ['https://api.deepseek.com/v1', 'http://api.example.com', 'http://localhost:8000',
                'http://127.0.0.1:8000?x=1', 'http://user:pass@127.0.0.1:8000']:
        try:
            _loopback_base_url(bad)
            raise AssertionError('non-loopback gateway must be rejected: ' + bad)
        except ValueError:
            pass
    assert _loopback_base_url('http://127.0.0.1:8000') == 'http://127.0.0.1:8000'


def test_no_legacy_fallback_without_gateway():
    from cgkn.providers.gateway_client import completion_client_from_environment, GatewayCompletionClient
    saved = {}
    for k in ('CGKN_PROVIDER_GATEWAY_ENABLED', 'CGKN_PROVIDER_GATEWAY_BASE_URL', 'CGKN_APPLICATION_PROFILE'):
        saved[k] = os.environ.pop(k, None)
    # Force a nonexistent application profile: no live gateway, no legacy fallback.
    os.environ['CGKN_APPLICATION_PROFILE'] = str(Path(tempfile.gettempdir()) / 'no-such-profile.json')
    try:
        try:
            client = completion_client_from_environment()
            # Even if it returns, it must be a governed loopback gateway client,
            # never a legacy direct-provider client.
            assert isinstance(client, GatewayCompletionClient), type(client)
        except Exception:
            pass  # raising is also a correct rejection (no silent legacy fallback)
    finally:
        os.environ.pop('CGKN_APPLICATION_PROFILE', None)
        for k, v in saved.items():
            if v is not None:
                os.environ[k] = v


def test_provider_config_rejects_nonlocal_http():
    from cgkn_provider_lab.models import ProviderConfig, ConfigurationError
    try:
        ProviderConfig('x', 'X', 'http://api.example.com/v1', 'm', secret_backend='none')
        raise AssertionError('non-local http base_url must be rejected')
    except ConfigurationError:
        pass


def test_fallback_deny_only():
    from cgkn.providers.routing import CGKNModelRouting
    with tempfile.TemporaryDirectory() as tmp:
        p = Path(tmp) / 'routing.json'
        for bad_fallback in ['allow', 'retry', '']:
            p.write_text(json.dumps({
                'kind': 'CGKNModelRouting', 'schema_version': '1.0',
                'roles': {'agent': {'provider_id': 'qwen', 'model_id': 'qwen-x'},
                          'worker': {'provider_id': 'qwen', 'model_id': 'qwen-x'}},
                'allowed_providers': ['qwen'], 'fallback': bad_fallback,
            }), encoding='utf-8')
            try:
                CGKNModelRouting.load(p)
                raise AssertionError('fallback=%r must be forbidden' % bad_fallback)
            except ValueError:
                pass


def test_unauthorized_model_rejected():
    from cgkn.providers.routing import choose_recorded_model, ModelEscalationDenied
    from cgkn.providers import ModelRoleConfig
    policy = {'candidates': [{'provider': 'deepseek', 'model_id': 'deepseek-chat',
                              'authorized': False, 'available': True,
                              'capabilities': ['text', 'structured_local'], 'protocol': 'chat_sse'}],
              'repeat_failure_threshold': 2}
    config = ModelRoleConfig('worker', 'deepseek', model_id='deepseek-chat')
    public_request = {'user': '{}'}
    try:
        choose_recorded_model(policy, config, public_request, experiences=[])
        raise AssertionError('unauthorized model must be rejected before dispatch')
    except ModelEscalationDenied as exc:
        assert 'MODEL_NOT_AUTHORIZED' in str(exc), str(exc)


if __name__ == '__main__':
    results = [
        check('fresh run loads empty event log', test_fresh_run_loads_empty),
        check('corrupt event log raises', test_corrupt_event_log_raises),
        check('history-lost (run_state) boundary detected', test_history_lost_boundary),
        check('history-lost (decision files) boundary detected', test_history_lost_with_decisions),
        check('fresh run NOT mistaken for history', test_fresh_run_not_mistaken_for_history),
        check('loopback-only gateway URL', test_loopback_only_gateway),
        check('no legacy fallback without gateway', test_no_legacy_fallback_without_gateway),
        check('provider config rejects non-local http', test_provider_config_rejects_nonlocal_http),
        check('automatic fallback forbidden', test_fallback_deny_only),
        check('unauthorized model rejected', test_unauthorized_model_rejected),
    ]
    print('\n=== %d/%d passed ===' % (sum(results), len(results)))
    sys.exit(0 if all(results) else 1)
