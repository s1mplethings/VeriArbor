"""Verify stream_peer_* diagnostics persist on client cancellation."""
import json, os, sys, tempfile, time, socket, hashlib
from pathlib import Path

for p in ('F:/CGKN-LeanLoop-V1-20261101', 'D:/cgkn-provider-api-lab/src'):
    if p not in sys.path:
        sys.path.insert(0, p)

from cgkn_provider_lab.models import ProviderConfig, ProviderResult
from cgkn_provider_lab.gateway import GatewayApplication, GatewayServer
from cgkn.providers.network_transport import REQUEST_CONTEXT

class SlowService:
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
        i = 0
        while True:
            time.sleep(1.0)
            i += 1
            emit({'phase': 'model_progress', 'meaningful_events': i, 'age': 0})
            if i >= 60:
                break
        return ProviderResult(provider.provider_id, provider.display_name, provider.model, 'ok',
            text='done', metadata={'stream': {'completed': True}, 'finish_reason': 'stop'},
            prompt_tokens=1, completion_tokens=1, total_tokens=2, request_id='r')

diag = Path(tempfile.mkdtemp(prefix='gw-diag-')) / 'stream.jsonl'
os.environ['CGKN_GATEWAY_DIAGNOSTICS_PATH'] = str(diag)

provider = ProviderConfig('qwen', 'C', 'http://127.0.0.1:1/v1', 'm', secret_backend='none')
app = GatewayApplication([provider], service=SlowService(), access_token='t')
server = GatewayServer(app)
info = server.start()
try:
    payload = {'stream': True, 'model': 'qwen', 'cgkn_model_id': 'm',
               'messages': [{'role': 'user', 'content': 'stream'}]}
    identity = 'sha256:' + hashlib.sha256(json.dumps(payload, ensure_ascii=False, separators=(',', ':')).encode()).hexdigest()
    s = socket.create_connection((info.host, info.port), timeout=10)
    body = json.dumps(payload).encode()
    req = (f"POST /v1/chat/completions HTTP/1.1\r\nHost: {info.host}:{info.port}\r\n"
           f"Authorization: Bearer t\r\nContent-Type: application/json\r\nAccept: text/event-stream\r\n"
           f"Content-Length: {len(body)}\r\n\r\n").encode() + body
    s.sendall(req)
    # read until started + a couple progress events, then cancel
    buf = b''; started = time.monotonic()
    while time.monotonic() - started < 12 and b'cgkn.progress' not in buf:
        try:
            chunk = s.recv(4096)
        except socket.timeout:
            break
        if not chunk:
            break
        buf += chunk
    s.close()  # client cancels
    time.sleep(2.0)  # let watch_peer detect and emit
finally:
    server.stop()

records = [json.loads(l) for l in diag.read_text().splitlines()] if diag.exists() else []
peer = [r for r in records if str(r.get('phase', '')).startswith('stream_peer_')]
print(json.dumps({'diagnostic_path': str(diag), 'total_records': len(records),
                  'peer_records': peer}, ensure_ascii=False, indent=2))
