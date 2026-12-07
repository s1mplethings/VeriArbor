"""Offline normal Session commits, then explicit operator restoration. No transport."""
import hashlib, json, socket
from pathlib import Path
import pytest
from cgkn.application.goal_driven import build_session
from tests.application.test_goal_driven import configuration, Fake


def digest(p): return hashlib.sha256(p.read_bytes()).hexdigest()

def fixture(tmp_path, monkeypatch):
    monkeypatch.setattr(socket.socket, 'connect', lambda *a, **k: (_ for _ in ()).throw(AssertionError('OFFLINE')))
    config=configuration(tmp_path)
    auth=tmp_path/'authorization.json';auth.write_text('{"source":"explicit offline operator restore authority"}')
    config['resource_and_effect_limits']['authorization_reference']=str(auth)
    session,scope=build_session(config,tmp_path/'run',Fake());session.max_decisions=1
    session.run(project_id='goal-test',run_id='one',goal=config['root_goal'],planning=scope)
    runner=session.runner;store=session.store;rd=store.run_dir('goal-test','one')
    from cgkn.cli import bind_goal_config
    bind_goal_config(store,rd,{'config':config},'start')
    target=Path(config['inputs_and_workspace']['workspace'])/'answer.txt'
    assert target.read_text()=='hello'
    prior=store.load_result('goal-test','one','make-greeting')
    assert prior.metadata['node_commit_receipt_id']
    target.write_text('operator proven metadata-only drift fixture')
    evidence=tmp_path/'comparison.json';evidence.write_text('{"fixture":true,"equivalent_business_content":true}')
    args=dict(project_id='goal-test',run_id='one',node_id='make-greeting',artifact='answer.txt',expected_live_sha256=digest(target),authorization_ref={'path':str(auth),'sha256':digest(auth)},evidence_refs=[{'path':str(evidence),'sha256':digest(evidence)}],reason='Explicit operator compensation of independently checked bytes')
    return runner,store,rd,target,args


def test_restore_committed_bytes_preserves_attempt_and_history(tmp_path,monkeypatch):
    runner,store,rd,target,args=fixture(tmp_path,monkeypatch)
    before={str(p.relative_to(rd)):p.read_bytes() for p in (rd/'attempts').rglob('*.json')}
    row=runner.restore_committed_artifact(**args)
    assert target.read_text()=='hello'
    assert row['disposition']=='RESTORED_COMMITTED_BYTES'
    assert Path(row['backup']).read_text()=='operator proven metadata-only drift fixture'
    assert before=={str(p.relative_to(rd)):p.read_bytes() for p in (rd/'attempts').rglob('*.json')}
    assert store.load_result('goal-test','one','make-greeting').attempt_id=='attempt-0001'
    assert any(e.event_type=='COMMITTED_ARTIFACT_RESTORED' for e in store.load_events('goal-test','one'))


def test_restore_rejects_changed_live_bytes_and_unqualified_artifact(tmp_path,monkeypatch):
    runner,store,rd,target,args=fixture(tmp_path,monkeypatch)
    target.write_text('business content changed after inspection')
    with pytest.raises(ValueError,match='OBJECT_VERSION_MISMATCH'):
        runner.restore_committed_artifact(**args)
    assert target.read_text()=='business content changed after inspection'
    args['expected_live_sha256']=digest(target);args['artifact']='ungranted.txt'
    with pytest.raises(ValueError,match='ARTIFACT_NOT_COMMITTED|RESTORE_OUTSIDE'):
        runner.restore_committed_artifact(**args)
    assert not (target.parent/'ungranted.txt').exists()


def test_restore_rejects_active_run_and_wrong_authorization(tmp_path,monkeypatch):
    runner,store,rd,target,args=fixture(tmp_path,monkeypatch)
    args['authorization_ref']['sha256']='0'*64
    with pytest.raises(ValueError,match='AUTHORIZATION_IDENTITY'):
        runner.restore_committed_artifact(**args)
    args['authorization_ref']['sha256']=digest(Path(args['authorization_ref']['path']))
    runner._active_runs[('goal-test','one')]={}
    with pytest.raises(ValueError,match='RESTORE_ACTIVE'):
        runner.restore_committed_artifact(**args)
    assert target.read_text()=='operator proven metadata-only drift fixture'
