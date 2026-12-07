import json
import time
from io import StringIO
from pathlib import Path

import pytest

from veriarbor import codex_native as native


def msg(method, thread="ours", **data):
    return {"method":method, "params":{"threadId":thread, **data}}


def test_native_requires_matching_started_and_completed_item():
    client = native.AppServer.__new__(native.AppServer)
    client.pending = __import__("collections").deque([
        msg("turn/started", "someone", turn={"id":"other"}),
        msg("turn/started", turn={"id":"compact"}),
        msg("item/started", turnId="compact", item={"type":"contextCompaction","id":"item"}),
        msg("item/completed", turnId="wrong", item={"type":"contextCompaction","id":"item"}),
        msg("item/completed", turnId="compact", item={"type":"contextCompaction","id":"item"}),
        msg("turn/completed", turn={"id":"compact","status":"completed"}),
    ])
    client.evidence = StringIO()
    assert client.turn_end("ours", compact=True) is None
    assert "native_compaction_completed" in client.evidence.getvalue()


@pytest.mark.parametrize("status,with_item", [("completed",False),("failed",True),("interrupted",True)])
def test_no_resume_on_uncertain_or_unsuccessful_compaction(status, with_item):
    client = native.AppServer.__new__(native.AppServer)
    rows = [msg("turn/started", turn={"id":"compact"})]
    if with_item:
        for method in ["item/started","item/completed"]:
            rows.append(msg(method,turnId="compact",item={"type":"contextCompaction","id":"item"}))
    rows.append(msg("turn/completed",turn={"id":"compact","status":status}))
    client.pending = __import__("collections").deque(rows)
    client.evidence = StringIO()
    with pytest.raises(RuntimeError,match="lacked successful completion"):
        client.turn_end("ours",compact=True)


class Server:
    deadline = time.monotonic()+30

    def __init__(self, *finals):
        self.methods=[]
        self.finals=iter(finals)
        self.prompts=[]

    def call(self, method, params):
        self.methods.append(method)
        if method == "turn/start":
            self.prompts.append(params["input"][0]["text"])
        return {"turn":{"id":"next"}}

    def turn_end(self, thread, expected=None, *, compact=False):
        assert thread=="ours"
        return None if compact else next(self.finals)

    def log(self,*args,**kwargs):
        pass


def signal(action):
    return json.dumps({"veriarbor":action,"work_id":"job"})


def test_explicit_signal_and_work_delegation(monkeypatch):
    refs=iter(["a","b"])
    monkeypatch.setattr(native,"work_reference",lambda *args:("project","run",{"sha256":next(refs)}))
    client=Server(signal("compact_continue"),signal("continue"),"ordinary done")
    native.continue_task(client,"ours",Path("."),Path("config.json"),"original")
    assert client.methods == ["turn/start","thread/compact/start","turn/start","turn/start"]
    assert "Work 'job'" in client.prompts[1] and "original" in client.prompts[1]


def test_duplicate_work_revision_is_not_replayed(monkeypatch):
    monkeypatch.setattr(native,"work_reference",lambda *args:("project","run",{"sha256":"a"}))
    client=Server(signal("compact_continue"),signal("compact_continue"))
    with pytest.raises(RuntimeError,match="already consumed"):
        native.continue_task(client,"ours",Path("."),Path("config.json"),"original")
    assert client.methods.count("thread/compact/start")==1


def test_plain_message_never_triggers_continuation(monkeypatch):
    client=Server('Please continue, stage done.')
    native.continue_task(client,"ours",Path("."),Path("config.json"),"original")
    assert client.methods==["turn/start"]
