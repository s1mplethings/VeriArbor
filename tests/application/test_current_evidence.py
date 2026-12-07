"""Current evidence mechanisms. All model responses here are OFFLINE fixtures."""
import json
from copy import deepcopy
from pathlib import Path
from dataclasses import replace
import pytest
from cgkn.application.goal_driven import build_session, digest_file
from cgkn.state.acceptance import identity, requirement_closure
from tests.application.test_goal_driven import configuration, Fake

pytestmark=pytest.mark.boundary

@pytest.mark.parametrize('loaded',[('story.md',),{'story.md':'old'},{'story.md':{'sha256':'old'}}])
def test_old_loaded_document_cannot_mask_current_required(tmp_path,loaded):
    from cgkn.protocol.adaptive_context import ContextPacker
    p=tmp_path/'story.md';p.write_text('current rule',encoding='utf-8')
    request={'path':'story.md','sha256':digest_file(p),'required':True,'task_refs':['a']}
    packed=ContextPacker.documents(tmp_path,[request],role='worker',task_ref='a',already_loaded=loaded)
    assert packed['materials'][0]['content']=='current rule' and not packed['missing_required']
    request['sha256']='required-next'
    packed=ContextPacker.documents(tmp_path,[request],role='worker',task_ref='a',already_loaded=loaded)
    assert packed['missing_required'][0]['reason']=='STALE_VERSION'
    assert not ContextPacker.documents(tmp_path,[request],role='worker',task_ref='b',already_loaded=loaded)['missing_required']


def test_semantic_dependency_closure_is_not_task_order():
    req={'A':{},'B':{'depends_on':['A']},'C':{'depends_on':['B']},'D':{}}
    assert requirement_closure(req,['C'])==['A','B','C']
    assert requirement_closure(req,['D'])==['D']


def test_two_semantic_only_revisions_remove_old_pass(tmp_path):
    config=configuration(tmp_path)
    config['requirements']['R1']={'must':True,'description':'stable business purpose','scope':['answer.txt'],
        'observable_conditions':{'shipping_threshold':3000},'story_ref':'ST-SHIPPING'}
    session,scope=build_session(config,tmp_path/'run',Fake())
    session.run(project_id=config['project_id'],run_id=config['run_id'],goal=config['root_goal'],planning=scope,finish_when_verified=True)
    assert session.acceptance.view()['complete']
    saved=deepcopy(session.acceptance.data['checks']);subjects=deepcopy(session.acceptance.data['subjects'])
    for threshold in (2000,1500):
        row=deepcopy(session.acceptance.requirements['R1']);row['observable_conditions']['shipping_threshold']=threshold
        session.acceptance.revise_requirements({'R1':row},authority_reference='OFFLINE_USER_EVENT',expected_identity=identity(session.acceptance.requirements))
        assert session.acceptance.data['subjects']==subjects
        assert session.acceptance.data['checks']==saved
        assert not session.acceptance.view()['complete']
        assert not session._current_completion(config['project_id'],config['run_id'],session.store.load_document(config['project_id'],config['run_id'],'capability_tree.json'))
        assert json.loads(session.acceptance.data['plans'][-1]['goals'][0]['acceptance'])['R1']['observable_conditions']['shipping_threshold']==threshold
        config['requirements']['R1']=row
        session,_=build_session(config,tmp_path/'run',Fake())
        assert not session.acceptance.view()['complete']


def test_revise_cli_only_records_and_all_readers_select_current(tmp_path,monkeypatch,capsys):
    from cgkn import cli
    import cgkn.providers
    from cgkn.state.goal_config import framework_sources
    config=configuration(tmp_path);config['run_root']=str(tmp_path/'run')
    session,_=build_session(config,tmp_path/'run',Fake());rd=session.store.run_dir(config['project_id'],config['run_id'])
    frozen={'config':deepcopy(config),'checker':config['completion']['checker_sha256'], **framework_sources()}
    cli.bind_goal_config(session.store,rd,frozen,'start')
    original=tmp_path/'original.json';original.write_text(json.dumps(config),encoding='utf-8')
    stop=tmp_path/'run'/'stop.request';stop.write_text('retain stop')
    def forbidden():raise AssertionError('revise must not create Provider')
    monkeypatch.setattr(cgkn.providers,'completion_client_from_environment',forbidden)
    for version in (2,3):
        config['requirements']['R1']={'must':True,'description':'stable purpose','observable_conditions':{'version':version}}
        config['requirement_revision']={'parent_config_identity':identity(cli.current_goal_config(session.store,rd)),'authority_reference':'OFFLINE_USER_EVENT'}
        path=tmp_path/('v'+str(version)+'.json');path.write_text(json.dumps(config),encoding='utf-8')
        assert cli.main(['revise','--config',str(path)])==0
        assert cli.main(['revise','--config',str(path)])==0
        assert stop.read_text()=='retain stop' and not (rd/'execution-window.json').exists()
        capsys.readouterr()
        assert cli.main(['status', '--audit','--config',str(original)])==0
        assert json.loads(capsys.readouterr().out)['config_identity']==identity(cli.current_goal_config(session.store,rd))
    assert len(session.store.load_document(config['project_id'],config['run_id'],'goal_acceptance.json')['requirement_revisions'])==2


class CheckOnly(Fake):
    """Prewritten checker dispatch control, never an autonomous planner."""
    def complete(self,**kw):
        assert kw['config'].role=='agent', 'no Worker in acceptance mechanism control'
        response=super().complete(**kw);value=json.loads(response.text)
        context=json.loads(kw['user']);exists=bool(context['tree']['nodes'])
        value['edits']=([{'edit_id':'refresh','operation':'update_config','node_id':'observe','payload':{'config':{'goal':'Observe current business result'}},'provenance':{'offline_fixture':True}},
                         {'edit_id':'retry','operation':'retry_node','node_id':'observe','payload':{},'provenance':{'offline_fixture':True}}] if exists else
                        [{'edit_id':'check','operation':'add_node','node_id':'observe','payload':{'capability_ref':'project.check@1','config':{'executor_ref':'goal.acceptance@1','goal':'Observe current business result'}},'provenance':{'offline_fixture':True}}])
        root = next(goal for goal in context['goal_acceptance']['goals'] if goal['id'] == 'root')
        value['decision_audit']['requirement_refs']=root['requirement_refs']
        value['decision_audit']['capability_claim']={'target_gap_id':value['decision_audit']['requirement_refs'][0]}
        return replace(response,text=json.dumps(value))


def test_current_structured_conditions_through_root_and_actual_resume(tmp_path):
    config=configuration(tmp_path);workspace=Path(config['inputs_and_workspace']['workspace'])
    checker=Path(config['completion']['checker_path'])
    checker.write_text("import argparse,json,pathlib\np=argparse.ArgumentParser();p.add_argument('--workspace');p.add_argument('--requirements-json');a=p.parse_args();r=json.loads(a.requirements_json);actual=int((pathlib.Path(a.workspace)/'amount.txt').read_text());expected=r['R1']['observable_conditions']['total'];print(json.dumps({'requirements':{'R1':actual==expected},'actual':actual,'expected':expected}))",encoding='utf-8')
    config['completion'].update(checker_sha256=digest_file(checker),requirements_argument='--requirements-json')
    config['requirements']['R1']={'must':True,'description':'stable shipping outcome','scope':['amount.txt'],'observable_conditions':{'total':11000}}
    config['resource_and_effect_limits']['max_planning_decisions']=12
    client=CheckOnly();root=tmp_path/'run';session=None
    for total in (11000,10000,9000):
        if session is not None:
            old_subjects=deepcopy(session.acceptance.data['subjects']);old_checks=deepcopy(session.acceptance.data['checks'])
            row=deepcopy(config['requirements']['R1']);row['observable_conditions']['total']=total
            session.acceptance.revise_requirements({'R1':row},authority_reference='OFFLINE_USER_EVENT',expected_identity=identity(session.acceptance.requirements))
            config['requirements']['R1']=row
            assert session.acceptance.data['subjects']==old_subjects and session.acceptance.data['checks']==old_checks
            assert not session.acceptance.view()['complete']
            session,scope=build_session(config,root,client);session.max_decisions=1
            result=session.run(project_id=config['project_id'],run_id=config['run_id'],goal=config['root_goal'],resume=True,planning=scope,finish_when_verified=True)
            assert session.acceptance.data['checks'][-1]['verdict']=='FAILED',result.as_dict()
            assert not session.acceptance.view()['complete']
        (workspace/'amount.txt').write_text(str(total))  # controlled artifact, not product implementation
        resume=session is not None
        session,scope=build_session(config,root,client);session.max_decisions=1
        result=session.run(project_id=config['project_id'],run_id=config['run_id'],goal=config['root_goal'],resume=resume,planning=scope,finish_when_verified=True)
        assert session.acceptance.view()['complete'],result.as_dict()
        assert session.acceptance.data['checks'][-1]['node_commit_receipt_id']
    assert all(c['role']=='agent' for c in client.calls)
    assert [r['verdict'] for r in session.acceptance.data['checks']]==['VERIFIED','FAILED','VERIFIED','FAILED','VERIFIED']


def test_refinement_history_survives_restore_and_rejects_renaming(tmp_path):
    from cgkn.orchestration import CapabilityTree
    config=configuration(tmp_path);session,_=build_session(config,tmp_path/'run',Fake());a=session.acceptance
    plan=deepcopy(a.data['plans'][-1]);plan.pop('revision')
    near={**deepcopy(plan['goals'][0]),'id':'near','parent_goal_id':'root',
          'refinement':{'cases':[{'fact':'empty input must have explicit error','source':'user-story'}]}}
    plan['goals'].append(near);tree=CapabilityTree(config['root_goal'],())
    a.commit(a.propose(plan,tree))
    session,_=build_session(config,tmp_path/'run',Fake());a=session.acceptance
    plan=deepcopy(a.data['plans'][-1]);plan.pop('revision');plan['goals'].append({**deepcopy(near),'id':'renamed'})
    with pytest.raises(ValueError,match='NO_NEW_FACTS'):a.propose(plan,tree)


@pytest.mark.parametrize('level,allowed',[('BOUNDED',False),('EXPLORE',True)])
def test_optional_candidate_fixation_changes_real_admission(tmp_path,level,allowed):
    config=configuration(tmp_path);workspace=Path(config['inputs_and_workspace']['workspace'])
    rules={'shared_rules':'veriarbor.growth@1','requirements_ref':'requirements','mutable_scope':['answer.txt'],'overrides':{'implementation':level}}
    (workspace/'growth.json').write_text(json.dumps(rules));config['growth_constraints']='growth.json'
    config['resource_and_effect_limits']['max_planning_decisions']=1
    class Candidate(Fake):
        def complete(self,**kw):
            response=super().complete(**kw)
            if kw['config'].role=='agent':
                value=json.loads(response.text);value['edits'][0]['payload']['config']['optional_strategy']=True
                return replace(response,text=json.dumps(value))
            return response
    session,scope=build_session(config,tmp_path/'run',Candidate())
    session.run(project_id=config['project_id'],run_id=config['run_id'],goal=config['root_goal'],planning=scope)
    assert (workspace/'answer.txt').exists() is allowed
    if not allowed:assert any('GROWTH_USER_CONTROL' in json.dumps(e.as_dict()) for e in session.store.load_events(config['project_id'],config['run_id']))


def test_document_revision_actual_resume_first_worker_has_exclusive_rule(tmp_path):
    from cgkn.providers import ProviderCompletion
    from cgkn.execution.node_effects import perform_scoped_effect
    config=configuration(tmp_path);workspace=Path(config['inputs_and_workspace']['workspace'])
    story=workspace/'story.md';story.write_text('Emit exactly amber73.',encoding='utf-8')
    checker=Path(config['completion']['checker_path'])
    checker.write_text("import argparse,json,pathlib\np=argparse.ArgumentParser();p.add_argument('--workspace');a=p.parse_args();w=pathlib.Path(a.workspace);expected=(w/'story.md').read_text().split('exactly ')[1].rstrip('.');print(json.dumps({'requirements':{'R1':(w/'answer.txt').is_file() and (w/'answer.txt').read_text()==expected}}))",encoding='utf-8')
    config['completion']['checker_sha256']=digest_file(checker)
    config['requirements']['R1']={'must':True,'description':'Satisfy current ST-ONE document','story_ref':'ST-ONE','revision':'1','source':{'path':'story.md','sha256':digest_file(story)},'unknowns':['other languages unspecified']}
    config['context_documents']=[{'path':'story.md','roles':['worker'],'requirement_refs':['R1'],'required':True,'sha256':digest_file(story),'revision':'1'}]
    config['resource_and_effect_limits']['max_planning_decisions']=10
    class Document(Fake):
        revised=False;repair_sent=False
        def __init__(self):super().__init__();self.requests=[]
        def complete(self,**kw):
            if kw['config'].role=='agent':
                response=super().complete(**kw);v=json.loads(response.text)
                if self.revised and not self.repair_sent:
                    self.repair_sent=True
                    v['edits']=[{'operation':'update_config','node_id':n,'payload':{'config':cfg},'provenance':{'offline_fixture':True},'edit_id':'repair-'+n} for n,cfg in [
                        ('make-greeting',{'goal':'Follow current ST-ONE','read_paths':['story.md'],'verified_artifact_change_reason':'Explicit current story revision'}),
                        ('observe-result',{'goal':'Check current ST-ONE'})]]
                    v['edits'].append({'operation':'retry_node','node_id':'make-greeting','payload':{},'provenance':{'offline_fixture':True},'edit_id':'retry'})
                else:
                    cfg=v['edits'][0]['payload']['config'];cfg['goal']='Follow current ST-ONE' if cfg['executor_ref']=='llm.cheap@1' else 'Check current ST-ONE'
                    if cfg['executor_ref']=='llm.cheap@1':cfg['read_paths']=['story.md']
                return replace(response,text=json.dumps(v))
            self.requests.append(kw['user']);c=json.loads(kw['user'])
            source=next(o['content'] for o in c['observations'] if o.get('path')=='story.md')
            word=source.split('exactly ')[1].rstrip('.')
            actions=[] if any(o.get('action')=='write_file' for o in c['observations']) else [{'action':'write_file','path':'answer.txt','content':word}]
            value={'schema_version':'1.0','node_id':c['node_id'],'summary':'offline document fixture','actions':actions,'expected_outputs':['answer.txt'],'confidence':1,'needs_escalation':False,'escalation_reason':''}
            return perform_scoped_effect('PROVIDER_CALL',lambda:ProviderCompletion(json.dumps(value),kw['config'].model_id,'offline-document',{},1),resource_usage={'calls':1})
    client=Document();session,scope=build_session(config,tmp_path/'run',client)
    result=session.run(project_id=config['project_id'],run_id=config['run_id'],goal=config['root_goal'],planning=scope,finish_when_verified=True)
    assert result.status=='GOALS_VERIFIED',result.as_dict()
    old_request_count=len(client.requests);story.write_text('Emit exactly cobalt94.',encoding='utf-8')
    row=deepcopy(config['requirements']['R1']);row.update(revision='2',source={'path':'story.md','sha256':digest_file(story)})
    session.acceptance.revise_requirements({'R1':row},authority_reference='OFFLINE_USER_EVENT',expected_identity=identity(session.acceptance.requirements))
    config['requirements']['R1']=row;config['context_documents'][0].update(revision='2',sha256=digest_file(story));client.revised=True
    session,scope=build_session(config,tmp_path/'run',client)
    result=session.run(project_id=config['project_id'],run_id=config['run_id'],goal=config['root_goal'],resume=True,planning=scope,finish_when_verified=True)
    assert result.status=='GOALS_VERIFIED',result.as_dict()
    assert (workspace/'answer.txt').read_text()=='cobalt94'
    from cgkn.protocol.adaptive_context import ContextPacker
    first=ContextPacker.restore(json.loads(client.requests[old_request_count]));source=next(o for o in first['observations'] if o.get('path')=='story.md')
    assert source['sha256']==digest_file(story) and 'cobalt94' in source.pop('content')
    assert 'cobalt94' not in json.dumps(first), 'new rule leaked through another input channel'
    assert session.composer.project_context(role='agent')['handoff']['unknowns']=={'R1':['other languages unspecified']}


@pytest.mark.parametrize('changed',['R1','R2'])
def test_running_permit_semantic_transitive_dependency(tmp_path,changed):
    from dataclasses import asdict
    from threading import Event,Thread
    from tests.runtime.test_node_execution_authority import setup_authority
    from cgkn.orchestration.admission import AdmissionPolicy,ProjectProposal
    from cgkn.runtime.acceptance import open_goal_acceptance
    a,contract,tree,_=setup_authority(tmp_path)
    requirements={key:{'must':True,'description':'original '+key} for key in ('R1','R2')}
    requirements['R1']['scope']=['quote.txt']
    requirements['R3']={'must':True,'description':'dependent result','depends_on':['R1']}
    acceptance=open_goal_acceptance(a.store,'p','r',requirements,{})
    acceptance.save()
    p=ProjectProposal('bind','p',a.committed_tree()['tree_version'],'root',(),(
        {'operation':'update_config','node_id':'child','config':{'requirement_intent':{'requirement_refs':['R3'],'workspace':str(tmp_path)},'requirement_bindings':{r:identity(requirements[r]) for r in requirement_closure(requirements,['R3'])}}},),
        reason_summary='Bind declared dependency',target_capability_id=contract.capability_id,
        strategy_capabilities=(contract.capability_id,),exploration_reason='offline revision test',exploration_budget=1,exploration_measure='gameplay')
    aid,result=a.admit(tree,a.committed_tree()['tree_version'],p,known_capabilities={contract.capability_id},catalog={},
        policy=AdmissionPolicy(project_id='p',capability_contracts={contract.capability_id:asdict(contract)},execution_budget={'calls':1}))
    assert result.valid,result.message
    a.commit_tree(aid)
    permit=a.issue_permit(node_id='child',contract=contract);a.begin_node_execution(permit.permit_id)
    arrived=Event();release=Event();observed=[]
    def in_flight():
        arrived.set();assert release.wait(10)
        try:a.validate_permit(permit.permit_id);observed.append('CURRENT')
        except ValueError as exc:observed.append(str(exc))
    thread=Thread(target=in_flight);thread.start();assert arrived.wait(10)
    acceptance.revise_requirements({changed:{'must':True,'description':'revised '+changed}},
        authority_reference='SIMULATED_USER_REVISION',expected_identity=identity(requirements))
    release.set();thread.join(10);assert not thread.is_alive()
    assert observed==['CURRENT'] if changed=='R2' else 'REQUIREMENT_VERSION_REJECT' in observed[0]



@pytest.mark.parametrize('revision,artifact,damage,passed',[
    ('v1','v1',None,True),('v2','v1',None,False),('v2','v2',None,True),('v3','v2',None,False),('v3','v3',None,True),
    ('v2','v2','offsetting',False),('v2','v2','bool',False),('v2','v2','float',False),('v2','v2','string',False),
    ('v2','v2','diagnostics',False),('v2','v2','input',False),('v2','v2','old-doc',False),('v2','v2','doc-diagnostics',False)])
def test_order_artifact_subgoal_controls_get_formal_receipts(tmp_path,revision,artifact,damage,passed):
    import importlib.util
    root=Path('D:/VeriArbor/examples/order_summary')
    spec=importlib.util.spec_from_file_location('order_prepare',root/'prepare.py');module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
    config=module.configuration(tmp_path)
    # This controller explicitly tests the artifact subgoal, never the CLI product root.
    config['root_goal']='Validate only supplied order artifacts; CLI delivery is outside this subgoal'
    config['completion'].pop('executions')
    for row in config['requirements'].values():row.pop('observable_conditions',None)
    config['requirements']['ST-SHIPPING']['revision']=revision
    workspace=Path(config['inputs_and_workspace']['workspace']);(workspace/'inputs').mkdir(parents=True);(workspace/'examples').mkdir()
    (workspace/'inputs/orders.csv').write_bytes((root/'project/inputs/orders.csv').read_bytes())
    # Controller-only data. No business program or autonomous generation claimed.
    summary=json.loads((root/'controller/expected'/(artifact+'.json')).read_text())
    doc=json.loads((root/'controller/expected'/(revision+'.json')).read_text())
    if damage=='offsetting':
        for i,delta in [(0,-1000),(1,1000)]:summary['orders'][i]['shipping_cents']+=delta;summary['orders'][i]['total_cents']+=delta
    if damage in {'bool','float','string'}:summary['totals']['shipping_cents']={'bool':True,'float':1000.0,'string':'1000'}[damage]
    if damage=='diagnostics':summary.pop('diagnostics')
    if damage=='input':(workspace/'inputs/orders.csv').write_text('tampered input')
    if damage=='old-doc':doc=json.loads((root/'controller/expected/v1.json').read_text())
    if damage=='doc-diagnostics':doc.pop('diagnostics')
    (workspace/'summary.json').write_text(json.dumps(summary));(workspace/'examples/current-summary.json').write_text(json.dumps(doc))
    (workspace/'USAGE.md').write_text('Offline control, no executable delivered.\n```\npython candidate.py inputs/orders.csv\n```\nSee examples/current-summary.json')
    # Explicitly omit document dispatch in this artifact-only check; no Worker runs.
    config.pop('context_documents');config.pop('project_document');config['completion']['checker_args'][1]=revision
    config['inputs_and_workspace']['inputs']=[]  # checker-only subject observation; live preparation retains immutable input bindings
    config['resource_and_effect_limits']['models']={'planner':{'model':'qwen','model_id':'offline-planner'},'worker':{'model':'qwen','model_id':'offline-worker'}}
    config['resource_and_effect_limits']['max_planning_decisions']=1
    session,scope=build_session(config,tmp_path/'run',CheckOnly())
    result=session.run(project_id=config['project_id'],run_id=config['run_id'],goal=config['root_goal'],planning=scope,finish_when_verified=True)
    assert session.acceptance.data['checks'],result.as_dict()
    check=session.acceptance.data['checks'][-1]
    assert check['node_commit_receipt_id'] and check['verdict']==('VERIFIED' if passed else 'FAILED')
    assert session.acceptance.view()['complete'] is passed


@pytest.mark.parametrize('declared_owner',[True,False])
def test_nonempty_refs_do_not_hide_unowned_reads(tmp_path,declared_owner):
    from cgkn.agent.composer import AgentDecisionContext
    from cgkn.orchestration import CapabilityTree
    config=configuration(tmp_path);workspace=Path(config['inputs_and_workspace']['workspace'])
    (workspace/'input.txt').write_text('supplied material')
    config['requirements']={'R1':{'must':True,'description':'first result','scope':['input.txt'] if declared_owner else []},
                            'R2':{'must':True,'description':'independent result','scope':['other.txt']}}
    session,_=build_session(config,tmp_path/'run',Fake())
    context=AgentDecisionContext('goal-test','one',config['root_goal'],1,CapabilityTree(config['root_goal'],()),(),{},{},{})
    value={'edits':[{'operation':'add_node','node_id':'n','payload':{'capability_ref':'project.n@1','config':{
        'executor_ref':'llm.cheap@1','goal':'implement first result','target_paths':['answer.txt'],'read_paths':['input.txt']}}}],
        'decision_audit':{'requirement_refs':['R1']}}
    normalized=session.composer._normalize_decision(value,context)
    assert set(normalized['edits'][0]['payload']['config']['requirement_bindings'])==({'R1'} if declared_owner else {'R1','R2'})
