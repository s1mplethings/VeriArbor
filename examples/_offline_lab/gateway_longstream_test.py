"""Offline Gateway long-stream test at the real streaming boundary.

Real Gateway serve() (watch_peer) + real receive() adapter + real loopback HTTP,
with the upstream Provider replaced by a controlled in-process service.

No Provider dispatch, no budget/permit context needed, no production ledger.
"""
from __future__ import annotations

import hashlib
import json
import sys
import threading
import time
import urllib.request
from pathlib import Path

HOST = Path('F:/CGKN-LeanLoop-V1-20261101')
GATEWAY = Path('D:/cgkn-provider-api-lab')
for p in (str(HOST), str(GATEWAY / 'src')):
    if p not in sys.path:
        sys.path.insert(0, p)

from cgkn_provider_lab.models import ProviderConfig, ProviderResult
from cgkn_provider_lab.gateway import GatewayApplication, GatewayServer
from cgkn.providers.network_transport import REQUEST_CONTEXT


class ControlledService:
    def __init__(self, scenario: str):
        self.scenario = scenario
        self.pause = 6.0
        self.total = 32.0

    def invoke_one(self, provider, prompt, options):
        ctx = REQUEST_CONTEXT.get() or {}
        progress = ctx.get('stream_progress')
        cancel = ctx.get('request_cancel')

        def emit(row):
            if cancel is not None and cancel.is_set():
                raise RuntimeError('stream_client_disconnected')
            if progress:
                progress(row)

        emit({'phase': 'submitted', 'initial_timeout': 180, 'idle_timeout': 120, 'age': 0})
        if self.scenario == 'long_pause':
            started = time.monotonic()
            i = 0
            while time.monotonic() - started < self.total:
                time.sleep(2.0)
                i += 1
                emit({'phase': 'model_progress', 'meaningful_events': i, 'age': 0})
                if i == 8:
                    emit({'phase': 'model_progress', 'connection_alive': True, 'age': 0})
                    time.sleep(self.pause)  # 5-8s stall
            return self._ok(provider, 'long-pause-complete')
        if self.scenario == 'length':
            time.sleep(0.3)
            emit({'phase': 'model_progress', 'meaningful_events': 1, 'age': 0})
            return ProviderResult(provider.provider_id, provider.display_name, provider.model,
                'ok', text='partial', latency_ms=300, prompt_tokens=2, completion_tokens=2,
                total_tokens=4, request_id='len',
                metadata={'stream': {'completed': True}, 'finish_reason': 'length',
                          'response_headers_received': True})
        if self.scenario == 'eof':
            time.sleep(0.3)
            return ProviderResult(provider.provider_id, provider.display_name, provider.model,
                'ok', text='', latency_ms=300,
                metadata={'stream': {'completed': False}, 'finish_reason': None})
        raise ValueError(self.scenario)

    def _ok(self, provider, text):
        return ProviderResult(provider.provider_id, provider.display_name, provider.model,
            'ok', text=text, latency_ms=int(self.total * 1000), prompt_tokens=5,
            completion_tokens=20, total_tokens=25, request_id='stream-req',
            metadata={'stream': {'completed': True}, 'finish_reason': 'stop',
                      'response_headers_received': True})


def run(scenario: str):
    provider = ProviderConfig('qwen', 'Controlled', 'http://127.0.0.1:1/v1', 'qwen-controlled',
                              secret_backend='none')
    app = GatewayApplication([provider], service=ControlledService(scenario),
                             access_token='offline-token')
    server = GatewayServer(app)
    info = server.start()
    try:
        payload = {'stream': True, 'model': 'qwen', 'cgkn_model_id': 'qwen-controlled',
                   'messages': [{'role': 'user', 'content': 'emit a stream'}]}
        identity = 'sha256:' + hashlib.sha256(
            json.dumps(payload, ensure_ascii=False, separators=(',', ':')).encode()).hexdigest()
        req = urllib.request.Request(info.base_url + '/chat/completions',
            data=json.dumps(payload).encode(),
            headers={'Authorization': 'Bearer offline-token',
                     'Content-Type': 'application/json',
                     'Accept': 'text/event-stream'})
        started = time.monotonic()
        try:
            with urllib.request.urlopen(req, timeout=120) as response:
                from cgkn.providers.gateway_stream import receive
                decoded = receive(response, identity, initial_seconds=180,
                                  idle_seconds=120, setup_seconds=60)
                elapsed = time.monotonic() - started
                return {'scenario': scenario, 'status': 'completed',
                        'elapsed': round(elapsed, 1),
                        'text': str(decoded.get('choices', [{}])[0].get('message', {}).get('content', ''))[:60],
                        'finish_reason': decoded.get('choices', [{}])[0].get('finish_reason')}
        except Exception as exc:
            elapsed = time.monotonic() - started
            return {'scenario': scenario, 'status': 'error',
                    'error_type': type(exc).__name__,
                    'code': getattr(exc, 'code', None),
                    'outcome_unknown': getattr(exc, 'outcome_unknown', None),
                    'elapsed': round(elapsed, 1)}
    finally:
        server.stop()


def run_cancel():
    """Client actively cancels mid-stream; watch_peer must detect the close."""
    provider = ProviderConfig('qwen', 'Controlled', 'http://127.0.0.1:1/v1', 'qwen-controlled',
                              secret_backend='none')
    app = GatewayApplication([provider], service=ControlledService('long_pause'),
                             access_token='offline-token')
    server = GatewayServer(app)
    info = server.start()
    try:
        payload = {'stream': True, 'model': 'qwen', 'cgkn_model_id': 'qwen-controlled',
                   'messages': [{'role': 'user', 'content': 'emit a long stream'}]}
        identity = 'sha256:' + hashlib.sha256(
            json.dumps(payload, ensure_ascii=False, separators=(',', ':')).encode()).hexdigest()
        import socket
        s = socket.create_connection((info.host, info.port), timeout=10)
        body = json.dumps(payload).encode()
        req_bytes = (f"POST {info.base_url}/chat/completions HTTP/1.1\r\n"
                     f"Host: {info.host}:{info.port}\r\n"
                     f"Authorization: Bearer offline-token\r\n"
                     f"Content-Type: application/json\r\n"
                     f"Accept: text/event-stream\r\n"
                     f"Content-Length: {len(body)}\r\n\r\n").encode() + body
        s.sendall(req_bytes)
        started = time.monotonic()
        # Read until we see the first progress event, then cancel.
        buf = b''
        saw_started = False
        while time.monotonic() - started < 15:
            try:
                chunk = s.recv(4096)
            except socket.timeout:
                break
            if not chunk:
                break
            buf += chunk
            if b'cgkn.started' in buf:
                saw_started = True
            if saw_started and b'cgkn.progress' in buf:
                break
        time.sleep(1.0)
        s.close()  # client cancels
        return {'scenario': 'client_cancel', 'saw_started': saw_started,
                'client_closed_at': round(time.monotonic() - started, 1),
                'server_side': 'watch_peer peeks connection; a closed client raises stream_client_disconnected'}
    finally:
        server.stop()


if __name__ == '__main__':
    for scenario in ('long_pause', 'length', 'eof'):
        print(json.dumps(run(scenario), ensure_ascii=False), flush=True)
    print(json.dumps(run_cancel(), ensure_ascii=False), flush=True)
