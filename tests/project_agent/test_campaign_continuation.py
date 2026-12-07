"""Actual governed Session/DAG/Worker/Checker continuation, no paid Provider."""
import json
from dataclasses import replace
from pathlib import Path

import pytest

from cgkn.application.goal_driven import build_session
from tests.application.test_goal_driven import Fake, configuration


class FinishingAgent(Fake):
    def __init__(self):
        super().__init__()
        self.contexts = []

    def complete(self, **kw):
        assert len(self.contexts) < 8, 'offline fixture runaway; inspect persisted observations'
        result = super().complete(**kw)
        if kw['config'].role != 'agent':
            return result
        from cgkn.protocol.adaptive_context import ContextPacker
        context = ContextPacker.restore(json.loads(kw['user']))
        self.contexts.append(context)
        if any(n['id'] == 'observe-result' for n in context['tree']['nodes']):
            value = json.loads(result.text)
            value.update(edits=[], request_run=False, finish=True)
            return replace(result, text=json.dumps(value))
        return result


def setup(tmp_path, bound=1):
    config = configuration(tmp_path)
    config['resource_and_effect_limits']['max_planning_decisions'] = bound
    config['resource_and_effect_limits']['max_calls_per_leaf'] = 8
    client = FinishingAgent()
    session, scope = build_session(config, tmp_path / 'runs', client)
    args = dict(project_id=config['project_id'], run_id=config['run_id'], goal=config['root_goal'],
                planning=scope, campaign={'campaign_id': 'long-goal',
                                         'budget_authority_ref': str(tmp_path / 'shared-ledger.json')})
    return config, client, session, args


@pytest.mark.happy_path
@pytest.mark.boundary
def test_three_cycles_cross_decision_bound_with_worker_receipts(tmp_path):
    config, client, session, args = setup(tmp_path)
    result = session.run(**args)
    assert result.status == 'GOALS_VERIFIED', result.as_dict()
    assert len(client.contexts) == 3
    assert [c['task_feedback']['campaign']['active_run_id'] for c in client.contexts] == [
        'long-goal-decision-1', 'long-goal-decision-2', 'long-goal-decision-3']
    assert [c['run_id'] for c in client.contexts] == ['one', 'long-goal-execution-2', 'long-goal-execution-3']
    first = session.store.load_result('goal-test', 'one', 'make-greeting')
    second = session.store.load_result('goal-test', 'long-goal-execution-2', 'observe-result')
    assert first.run_id == 'one' and second.run_id == 'long-goal-execution-2'
    assert session.store.load_run('goal-test', 'long-goal-execution-2').nodes['make-greeting'].attempts == []
    successor = session.runner._authority('goal-test', 'long-goal-execution-2')
    assert successor.validate_execution_result(first).run_id == 'one'
    inherited = {item['node_id']: item for item in client.contexts[1]['task_feedback']['items']}
    assert inherited['make-greeting']['origin_run_id'] == 'one'
    assert inherited['make-greeting']['receipt_ref'] == 'attempts/make-greeting/attempt-0001.json'
    old_permit = session.runner._authority('goal-test', 'one').validate_execution_result(first).permit_id
    with pytest.raises(ValueError):
        successor.validate_permit(old_permit)
    for run_id in ('long-goal-execution-2', 'long-goal-execution-3'):
        record = session.store.succession('goal-test', run_id)
        assert record['campaign_id'] == 'long-goal'
        assert record['budget_authority_ref'] == args['campaign']['budget_authority_ref']
        assert record['open_obligation_refs']
        assert session.store.read_reference(record['root_goal_ref'])['root_goal'] == args['goal']
    observations = [c['task_feedback']['campaign']['latest_observation'] for c in client.contexts]
    assert observations[0] is None
    assert observations[1]['execution_result_refs'][0]['node_id'] == 'make-greeting'
    assert observations[2]['execution_result_refs'][0]['node_id'] == 'observe-result'
    assert [c['role'] for c in client.calls] == ['agent', 'worker', 'worker', 'agent', 'agent']
    state = json.loads((session.store.run_dir('goal-test', 'one') / 'campaign/state.json').read_text())
    assert state['status'] == 'COMPLETE' and state['cycle_index'] == 3
    assert (Path(config['inputs_and_workspace']['workspace']) / 'answer.txt').read_text() == 'hello'
    from cgkn.cli import project_agent_status
    root = session.store.run_dir('goal-test', 'one')
    projected = project_agent_status(session.store, root, {'config': config})
    assert projected['run_id'] == 'long-goal-execution-3'
    assert projected['campaign_root_run_id'] == 'one' and projected['proposal_base'] is None
    assert projected['node_results']['make-greeting']['origin_run_id'] == 'one'
    assert projected['node_results']['make-greeting']['receipt_id'] == first.metadata['node_commit_receipt_id']
    assert projected['current_acceptance']['complete']
    with pytest.raises(ValueError, match='CAMPAIGN_ENTRY_REQUIRED'):
        session.submit_proposal(project_id='goal-test', run_id='one', goal=config['root_goal'],
                                source='offline stale proposal', base={}, proposal={})
    active_root = session.store.run_dir('goal-test', projected['run_id'])
    saved = {path: path.read_bytes() for parent in (root, active_root)
             for path in (parent / 'events.jsonl', parent / 'run_state.json')}
    standalone = {key: value for key, value in args.items() if key != 'campaign'}
    with pytest.raises(ValueError, match='CAMPAIGN_ENTRY_REQUIRED'):
        session.run(**standalone, resume=True)
    with pytest.raises(ValueError, match='CAMPAIGN_ENTRY_REQUIRED'):
        session.run(**{**args, 'run_id': projected['run_id']}, resume=True)
    assert all(path.read_bytes() == content for path, content in saved.items())
    assert project_agent_status(session.store, root, {'config': config}) == projected
    assert len(client.calls) == 5


def test_campaign_cannot_use_controller_completion_shortcut(tmp_path):
    _, client, session, args = setup(tmp_path)
    with pytest.raises(ValueError, match='Agent terminal'):
        session.run(**args, finish_when_verified=True)
    assert not client.calls


@pytest.mark.negative
@pytest.mark.security
def test_campaign_cannot_reset_budget_or_execution_lineage(tmp_path):
    _, _, session, args = setup(tmp_path)
    session.run(**args)
    args['campaign']['budget_authority_ref'] = 'new-money'
    with pytest.raises(ValueError, match='conflicting immutable'):
        session.run(**args)


def test_single_run_bound_is_not_provider_budget_exhaustion(tmp_path):
    from cgkn.agent.planning_scope import PlanningDecisionBound
    _, client, session, args = setup(tmp_path)
    args.pop('campaign')
    # Early Campaign resume rejection can occur before the main loop's finally.
    # The next Session entry must not inherit that stale composer attachment.
    session.composer.campaign_memory = object()
    result = session.run(**args)
    assert session.composer.campaign_memory is None
    assert result.escalation_reason == 'agent decision limit reached'
    with pytest.raises(PlanningDecisionBound, match='PLANNING_DECISION_BOUND'):
        session.run(**args, resume=True)
    assert len([c for c in client.calls if c['role'] == 'agent']) == 1


@pytest.mark.recovery
@pytest.mark.roundtrip
def test_clean_restart_keeps_results_and_resumes_agent(tmp_path):
    import threading
    config, client, session, args = setup(tmp_path)
    stop = threading.Event()
    original = session.runner.run
    def pause(**kw):
        result = original(**kw)
        if len(client.contexts) == 2:
            stop.set()
        return result
    session.runner.run = pause
    partial = session.run(**args, cancel=stop)
    assert partial.status == 'STOPPED'
    worker_calls = len([c for c in client.calls if c['role'] == 'worker'])
    resumed, planning = build_session(config, tmp_path / 'runs', client)
    args['planning'] = planning
    complete = resumed.run(**args, resume=True)
    assert complete.status == 'GOALS_VERIFIED', complete.as_dict()
    assert len(client.contexts) == 3
    assert len([c for c in client.calls if c['role'] == 'worker']) == worker_calls
    again, planning = build_session(config, tmp_path / 'runs', client)
    args['planning'] = planning
    assert again.run(**args, resume=True).status == 'GOALS_VERIFIED'
    assert len(client.contexts) == 3


def test_failed_action_memory_survives_restart_and_precondition_change(tmp_path):
    from cgkn.agent.campaign import CampaignJournal
    from cgkn.orchestration import CapabilityTree
    from cgkn.orchestration.admission import AgentDecision
    from cgkn.state import EventRecord
    _, _, session, args = setup(tmp_path)
    journal = CampaignJournal(session, args['project_id'], args['run_id'], args['goal'], args['campaign'])
    tree = CapabilityTree(args['goal'], ())
    decision = AgentDecision('bad', 'invalid request', '', (), True, False, False, '', {}, '', 0)
    journal.begin(1, tree, {}, {})
    assert journal.action(decision, tree) is None
    session.store.append_event(EventRecord('rejected', args['project_id'], args['run_id'],
        'AGENT_DECISION_REJECTED', data={'error_type': 'ILLEGAL_ACTION', 'error': 'no executable nodes'}))
    journal.observe()
    restarted = CampaignJournal(session, args['project_id'], args['run_id'], args['goal'], args['campaign'])
    restarted.begin(2, tree, {}, {})
    assert restarted.action(decision, tree)['error_type'] == 'KNOWN_FAILED_ACTION'
    restarted.observe()
    session.admission_policy = replace(session.admission_policy, max_new_nodes=99)
    restarted.begin(3, tree, {}, {})
    assert restarted.action(decision, tree) is None


@pytest.mark.security
def test_terminal_reuse_rechecks_current_artifacts(tmp_path):
    config, client, session, args = setup(tmp_path)
    session.run(**args)
    before = len(client.calls)
    (Path(config['inputs_and_workspace']['workspace']) / 'answer.txt').write_text('tampered')
    with pytest.raises(ValueError, match='TERMINAL_EVIDENCE_STALE'):
        session.run(**args, resume=True)
    assert len(client.calls) == before


@pytest.mark.fault_injection
def test_crash_after_committed_worker_never_repeats_effect(tmp_path):
    _check_crash_after_commit(tmp_path, 1)


@pytest.mark.fault_injection
@pytest.mark.recovery
def test_crash_in_successor_does_not_repeat_committed_effect(tmp_path):
    _check_crash_after_commit(tmp_path, 2)


def _check_crash_after_commit(tmp_path,crash_on):
    config, client, session, args = setup(tmp_path)
    original = session.runner.run
    class ProcessLoss(BaseException): pass
    count=0
    def crash(**kw):
        nonlocal count
        result=original(**kw);count+=1
        if count==crash_on:raise ProcessLoss()
        return result
    session.runner.run = crash
    with pytest.raises(ProcessLoss):
        session.run(**args)
    assert (Path(config['inputs_and_workspace']['workspace']) / 'answer.txt').read_text() == 'hello'
    resumed, scope = build_session(config, tmp_path / 'runs', client)
    args['planning'] = scope
    result = resumed.run(**args, resume=True)
    assert result.status == 'GOALS_VERIFIED', result.as_dict()
    assert len([c for c in client.calls if c['role'] == 'worker']) == 2
    observation = client.contexts[1]['task_feedback']['campaign']['latest_observation']
    assert observation['execution_result_refs'][0]['node_id'] == 'make-greeting'
    assert len(list((resumed.store.root/'goal-test').glob('*/attempts/make-greeting/*.json')))==1
    assert len(list((resumed.store.root/'goal-test').glob('*/attempts/observe-result/*.json')))==1


@pytest.mark.negative
def test_rejected_finalization_returns_observation_to_agent(tmp_path):
    _, client, session, args = setup(tmp_path)
    original = client.complete
    def early_finish(**kw):
        result = original(**kw)
        if kw['config'].role == 'agent' and len(client.contexts) == 2:
            value = json.loads(result.text)
            value.update(edits=[], request_run=False, finish=True)
            return replace(result, text=json.dumps(value))
        return result
    client.complete = early_finish
    result = session.run(**args)
    assert result.status == 'GOALS_VERIFIED', result.as_dict()
    assert len(client.contexts) == 4
    failed = client.contexts[2]['task_feedback']['campaign']['latest_observation']
    assert failed['rejections'][0]['event_type'] == 'AGENT_FINISH_REJECTED'
    assert not failed['acceptance']['complete']


def test_finalize_cannot_commit_unexecuted_new_work(tmp_path):
    _, client, session, args = setup(tmp_path)
    original = client.complete
    def finish_with_work(**kw):
        result = original(**kw)
        if kw['config'].role == 'agent' and len(client.contexts) == 3:
            value = json.loads(result.text)
            value['edits'] = [{'operation': 'add_node', 'node_id': 'unexecuted',
                'payload': {'capability_ref': 'project.extra@1', 'parent_id': '', 'depends_on': [],
                    'config': {'executor_ref': 'local.file@1', 'goal': 'Inspect declared files',
                               'action': 'list_files', 'path': '.'}}}]
            value['decision_audit'] = {'expected_outcome': 'inspect files', 'capability_claim': {
                'exploration_reason': 'bounded inspection', 'exploration_budget': 1,
                'exploration_measure': 'file list'}}
            return replace(result, text=json.dumps(value))
        return result
    client.complete = finish_with_work
    result = session.run(**args)
    assert result.status == 'GOALS_VERIFIED', result.as_dict()
    assert len(client.contexts) == 4
    assert 'unexecuted' not in result.tree.by_id
    failure = client.contexts[3]['task_feedback']['campaign']['latest_observation']['rejections']
    assert 'cannot also create or change work' in failure[0]['data']['error']


@pytest.mark.negative
@pytest.mark.recovery
def test_raw_invalid_actions_cross_runs_and_return_known_failure_to_agent(tmp_path):
    _, client, session, args = setup(tmp_path)
    original = client.complete
    def malformed(**kw):
        response = original(**kw)
        if kw['config'].role == 'agent' and len(client.contexts) <= 3:
            return replace(response, text='{malformed action')
        return response
    client.complete = malformed
    result = session.run(**args)
    assert result.status == 'GOALS_VERIFIED', result.as_dict()
    assert len(client.contexts) == 6
    observations = [c['task_feedback']['campaign']['latest_observation'] for c in client.contexts]
    assert observations[1]['action_class'] == 'RAW_INVALID_ACTION'
    assert observations[2]['rejections'][0]['data']['error_type'] == 'KNOWN_FAILED_ACTION'
    assert observations[3]['rejections'][0]['data']['error_type'] == 'KNOWN_FAILED_ACTION'
    assert len({c['run_id'] for c in client.contexts}) == 6
    assert len([c for c in client.calls if c['role'] == 'worker']) == 2


@pytest.mark.security
def test_successor_rejects_changed_source_attempt_and_seals_old_authority(tmp_path):
    _, _, session, args = setup(tmp_path)
    session.run(**args)
    old = session.runner._authority('goal-test', 'one')
    with pytest.raises(ValueError, match='SEALED'):
        old._append('UNAUTHORIZED_NEW_FACT')
    result = session.store.load_result('goal-test', 'long-goal-execution-3', 'make-greeting')
    path = session.store.run_dir('goal-test', 'one')/'attempts'/'make-greeting'/(result.attempt_id+'.json')
    raw = json.loads(path.read_text())
    raw['outputs']['tampered'] = True
    path.write_text(json.dumps(raw))
    from cgkn.state import StateStoreError
    with pytest.raises(StateStoreError, match='EVIDENCE_CHANGED'):
        session.store.load_result('goal-test', 'long-goal-execution-3', 'make-greeting')


@pytest.mark.recovery
@pytest.mark.roundtrip
def test_noncontinuous_run_is_adopted_by_reference_into_new_execution(tmp_path):
    import hashlib
    config, client, session, args = setup(tmp_path)
    short = dict(args);short.pop('campaign')
    assert session.run(**short).escalation_reason == 'agent decision limit reached'
    root = session.store.run_dir('goal-test','one')
    protected = {str(p):hashlib.sha256(p.read_bytes()).hexdigest()
                 for folder in ('attempts','NODE_RUNTIME') for p in (root/folder).rglob('*') if p.is_file() and p.suffix!='.lock'}
    resumed, scope = build_session(config,tmp_path/'runs',client)
    args['planning']=scope
    result=resumed.run(**args,resume=True)
    assert result.status=='GOALS_VERIFIED',result.as_dict()
    assert client.contexts[1]['run_id']!='one'
    assert len([r for r in client.calls if r['role']=='worker'])==2
    assert json.loads((root/'campaign/adoption.json').read_text())['successor_execution_run_id']=='long-goal-execution-2'
    assert {p:hashlib.sha256(Path(p).read_bytes()).hexdigest() for p in protected}==protected


@pytest.mark.negative
@pytest.mark.security
def test_noncontinuous_adoption_rejects_unresolved_permit(tmp_path):
    from veriarbor.capability import CapabilityContract
    _, client, session, args=setup(tmp_path)
    short=dict(args);short.pop('campaign')
    session.run(**short)
    authority=session.runner._authority('goal-test','one')
    committed=authority.committed_tree()
    admitted=authority._find('PROPOSAL_ADMITTED','admission_id',committed['admission_id'])
    contract=CapabilityContract(**admitted['contracts']['project.greeting@1'])
    permit=authority.issue_permit(node_id='make-greeting',contract=contract,input_hashes={})
    calls=len(client.calls)
    with pytest.raises(ValueError,match='UNRESOLVED_PERMIT'):
        session.run(**args,resume=True)
    assert authority.permit(permit.permit_id).status=='ACTIVE'
    assert len(client.calls)==calls
    assert not list((session.store.root/'goal-test').glob('long-goal-execution-*'))


@pytest.mark.recovery
@pytest.mark.fault_injection
def test_campaign_resumes_after_the_original_python_process_exits(tmp_path):
    import os,subprocess,sys,hashlib
    script = r'''
import json,sys,threading
from pathlib import Path
from cgkn.application.goal_driven import build_session
from tests.application.test_goal_driven import configuration
from tests.project_agent.test_campaign_continuation import FinishingAgent
root=Path(sys.argv[1]);phase=sys.argv[2]
if phase=='initial':
 config=configuration(root)
 config['resource_and_effect_limits'].update(max_planning_decisions=1,max_calls_per_leaf=8)
 (root/'config.json').write_text(json.dumps(config))
else:config=json.loads((root/'config.json').read_text())
client=FinishingAgent();session,planning=build_session(config,root/'runs',client)
stop=threading.Event()
if phase=='initial':
 original=session.runner.run
 def pause(**kw):
  result=original(**kw);stop.set();return result
 session.runner.run=pause
result=session.run(project_id=config['project_id'],run_id=config['run_id'],goal=config['root_goal'],
 planning=planning,resume=phase!='initial',cancel=stop,campaign={'campaign_id':'process-campaign',
 'budget_authority_ref':str(root/'shared-ledger.json')})
(root/(phase+'.json')).write_text(json.dumps({'status':result.status,'calls':client.calls,
 'run_ids':[c['run_id'] for c in client.contexts]}))
'''
    def launch(phase):
        completed=subprocess.run([sys.executable,'-c',script,str(tmp_path),phase],
            capture_output=True,text=True,env=dict(os.environ),timeout=120)
        assert completed.returncode==0,completed.stdout+completed.stderr
        return json.loads((tmp_path/(phase+'.json')).read_text())
    initial=launch('initial')
    assert initial['status']=='STOPPED'
    attempts=list((tmp_path/'runs/store/goal-test').glob('*/attempts/make-greeting/*.json'))
    before={str(p):hashlib.sha256(p.read_bytes()).hexdigest() for p in attempts}
    resumed=launch('resumed')
    assert resumed['status']=='GOALS_VERIFIED'
    assert not any(c['role']=='worker' for c in resumed['calls'])
    assert resumed['run_ids'][0]!='one'
    assert {p:hashlib.sha256(Path(p).read_bytes()).hexdigest() for p in before}==before


@pytest.mark.recovery
@pytest.mark.security
def test_cross_run_writer_versions_require_the_original_publication_chain(tmp_path):
    _,client,session,args=setup(tmp_path)
    original=client.complete
    def versions(**kw):
        response=original(**kw)
        value=json.loads(response.text)
        if kw['config'].role=='worker':
            context=json.loads(kw['user'])
            if context['node_id']=='make-greeting':
                for action in value['actions']:
                    if action['action']=='write_file':action['content']='draft'
        elif len(client.contexts)==2:
            value['edits']=[{'operation':'add_node','node_id':'refine-greeting','payload':{
                'capability_ref':'project.refine@1','parent_id':'','depends_on':['make-greeting'],
                'config':{'executor_ref':'llm.cheap@1','goal':'Finish promised hello file',
                    'target_paths':['answer.txt'],'read_paths':[],'expected_delta':'Replace draft with hello'}}}]
        elif len(client.contexts)==3:
            value['edits'][0]['payload']['depends_on']=['refine-greeting']
        return replace(response,text=json.dumps(value))
    client.complete=versions
    result=session.run(**args)
    assert result.status=='GOALS_VERIFIED',result.as_dict()
    assert len([c for c in client.calls if c['role']=='worker'])==4
    active=client.contexts[-1]['run_id']
    session.runner._validate_dependencies('goal-test',active,['make-greeting'])
    source=session.store.load_result('goal-test','one','make-greeting')
    path=session.store.run_dir('goal-test','one')/'publication_intents'/'make-greeting'/(source.attempt_id+'.json')
    document=json.loads(path.read_text());document['before']['answer.txt']='tampered';path.write_text(json.dumps(document))
    with pytest.raises((ValueError,RuntimeError)):
        session.runner._validate_dependencies('goal-test',active,['make-greeting'])


@pytest.mark.recovery
@pytest.mark.security
def test_project_run_switch_is_atomic_and_does_not_admit_existing_nodes(tmp_path, monkeypatch):
    from cgkn.cli import bind_goal_config, project_agent_status
    from cgkn.agent.project_loop import ProjectSession
    from cgkn.runtime.node_authority import ExecutionAuthority
    from cgkn.state import StateStoreError
    from veriarbor.capability import CapabilityContract

    config, client, _, args = setup(tmp_path, bound=8)
    args.pop('campaign')
    config['run_root']=str(tmp_path/'runs')
    session, args['planning']=build_session(config,tmp_path/'runs',client)
    project, first = args['project_id'], args['run_id']
    store=session.store
    source=store.run_dir(project,first)
    bind_goal_config(store,source,{'config':config,'sources':{},'core_sources':{},
        'checker':config['completion']['checker_sha256']},'start')
    result=session.run(**args,finish_when_verified=True)
    assert result.status=='GOALS_VERIFIED',result.as_dict()

    def next_run(target):
        base=session.proposal_base(project,first,configuration_bound=True)
        auth=tmp_path/(target+'.json')
        auth.write_text(json.dumps({'kind':'VeriArborProjectLocalRun','project_id':project,
            'base':base,'source_run_id':first,'run_id':target,'provider_calls':0}),encoding='utf-8')
        return ProjectSession.open_project_run(store,project,first,target,base,auth)

    assert next_run(first)['run_id']==first
    old_base=session.proposal_base(project,first,configuration_bound=True)
    original=store.atomic_json
    with monkeypatch.context() as patch:
        def interrupt(path,value):
            if path==store.project_dir(project)/'head.json':
                raise OSError('before atomic head replacement')
            return original(path,value)
        patch.setattr(store,'atomic_json',interrupt)
        with pytest.raises(OSError,match='before atomic'):
            next_run('two')
    assert store.project_head(project)['run_id']==first
    assert session.proposal_base(project,first,configuration_bound=True)==old_base
    original_files={path:path.read_bytes() for path in
        (source/'run_state.json',source/'events.jsonl',source/'NODE_RUNTIME/events.jsonl')}
    assert next_run('two')['run_id']=='two'
    new=ExecutionAuthority(store,project,'two')
    tree=new.committed_tree()
    assert tree==session.runner._authority(project,first).committed_tree()
    assert not new.events()
    contract=CapabilityContract(**new.structure_contracts(tree)['project.greeting@1'])
    with pytest.raises(ValueError,match='NODE_NOT_ADMITTED'):
        new.issue_permit(node_id='make-greeting',contract=contract,input_hashes={})
    assert not new.events()
    old_result=store.load_result(project,'two','make-greeting')
    assert new.validate_execution_result(old_result).run_id==first
    status=project_agent_status(store,source,{'config':config})
    assert status['run_id']=='two' and status['current_acceptance']['complete']
    assert old_base!=status['proposal_base']
    with pytest.raises(ValueError,match='STALE_PROJECT_RUN'):
        session.run(**args,resume=True)
    with pytest.raises(ValueError,match='STALE_PROPOSAL_BASE'):
        session.submit_proposal(project_id=project,run_id='two',goal=args['goal'],
                                proposal={},source='negative control',base=old_base)
    with pytest.raises(StateStoreError,match='PROJECT_REVISION_SCOPE_MISMATCH'):
        store._project_revision('another-project',store.project_head(project)['ref'])
    assert all(path.read_bytes()==value for path,value in original_files.items())



def test_local_versioned_successor_rechecks_observation_and_reuses_output(tmp_path, monkeypatch):
    from cgkn.state.goal_config import current_goal_config
    from cgkn.cli import bind_goal_config, project_agent_status
    from cgkn.agent.project_loop import ProjectSession

    config = configuration(tmp_path)
    config['run_root'] = str(tmp_path/'runs')
    (Path(config['inputs_and_workspace']['workspace'])/'answer.txt').write_text('hello', encoding='utf-8')
    session, _ = build_session(config, tmp_path/'runs', None)
    store = session.store
    project, first = config['project_id'], config['run_id']
    source = store.run_dir(project, first)
    old_sources = {'host.py': 'before'}
    actual = {'sources': {'host.py': 'after'}, 'core_sources': {'veriarbor/model.py': 'unchanged'}}
    monkeypatch.setattr('cgkn.state.goal_config.framework_sources', lambda: actual)
    initial = {'config': config, 'sources': old_sources, 'core_sources': actual['core_sources'],
               'checker': config['completion']['checker_sha256']}
    bind_goal_config(store, source, initial, 'start')
    setup_proposal = {
        'summary': 'Establish independent baseline', 'reason': 'Read and observe the supplied bytes',
        'decision_audit': {'requirement_refs': ['R1']},
        'edits': [
            {'operation': 'add_node', 'node_id': 'make-greeting', 'payload': {
                'capability_ref': 'project.read@1', 'parent_id': '', 'depends_on': [],
                'config': {'executor_ref': 'local.file@1', 'goal': 'Read existing greeting',
                           'action': 'read_file', 'path': 'answer.txt', 'requirement_refs': ['R1']}}},
            {'operation': 'add_node', 'node_id': 'observe-result', 'payload': {
                'capability_ref': 'project.observe@1', 'parent_id': '', 'depends_on': ['make-greeting'],
                'config': {'executor_ref': 'goal.acceptance@1', 'goal': 'Observe greeting independently',
                           'acceptance_goal_id': 'root', 'requirement_refs': ['R1']}}},
        ],
    }
    result = session.submit_proposal(project_id=project, run_id=first, goal=config['root_goal'],
                                     proposal=setup_proposal, source='offline test',
                                     base=session.proposal_base(project, first, configuration_bound=True))
    assert result.status == 'GOALS_VERIFIED', result.as_dict()

    def open_run(target, source_changes=None):
        base = session.proposal_base(project, first, configuration_bound=True)
        permit = {'kind': 'VeriArborProjectLocalRun', 'project_id': project, 'base': base,
                  'source_run_id': first, 'run_id': target, 'provider_calls': 0}
        if source_changes is not None:
            permit['source_changes'] = source_changes
        approval = tmp_path/(target+'.json')
        approval.write_text(json.dumps(permit), encoding='utf-8')
        return ProjectSession.open_project_run(store, project, first, target, base, approval)

    open_run(first)
    files = [p for p in source.rglob('*') if p.is_file() and p.suffix != '.lock']
    previous = {path: path.read_bytes() for path in files}
    old_head = store.project_head(project)
    with pytest.raises(ValueError, match='PROJECT_SUCCESSOR_SOURCE_IDENTITY_MISMATCH'):
        open_run('wrong', {'host.py': {'before': 'before', 'after': 'wrong'}})
    assert store.project_head(project) == old_head
    assert not (source.parent/'wrong').exists()

    open_run('updated', {'host.py': {'before': 'before', 'after': 'after'}})
    status = project_agent_status(store, source, initial)
    assert status['current_acceptance']['hard_verdict'] == 'INSUFFICIENT_EVIDENCE'
    assert status['node_results']['make-greeting']['origin_run_id'] == first
    updated = current_goal_config(store, store.run_dir(project, 'updated'))
    assert updated['sources'] == actual['sources']
    local, _ = build_session(updated['config'], tmp_path/'runs', None)
    proposal = {'summary': 'Recheck greeting', 'reason': 'New Host reaches original checker',
                'decision_audit': {'requirement_refs': list(config['requirements'])},
                'edits': [{'operation': 'retry_node', 'node_id': 'observe-result', 'payload': {}}]}
    result = local.submit_proposal(project_id=project, run_id='updated', goal=config['root_goal'],
                                   proposal=proposal, source='offline test',
                                   base=status['proposal_base'])
    assert result.status == 'GOALS_VERIFIED', result.as_dict()
    reopened = project_agent_status(store, source, initial)
    assert reopened['current_acceptance']['complete']
    observed = store.load_result(project, 'updated', 'observe-result')
    assert observed.run_id == 'updated' and observed.succeeded
    assert reopened['node_results']['make-greeting']['origin_run_id'] == first
    assert result.agent_calls == 0
    assert all(path.read_bytes() == content for path, content in previous.items())
