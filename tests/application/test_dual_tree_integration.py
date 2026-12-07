"""Offline boundary tests; no claim of autonomous Agent growth."""
import json
from copy import deepcopy
from dataclasses import replace
from pathlib import Path

import pytest
from cgkn.application.goal_driven import build_session,digest_file,checker_verdict
from cgkn.application.project_strategy import growth_constraints
from cgkn.state.acceptance import identity
from tests.application.test_goal_driven import configuration,Fake

pytestmark = pytest.mark.boundary


@pytest.mark.parametrize('measurement,code,valid,verdict',[
    ({'R1':True},0,[0],'VERIFIED'),
    ({'R1':False},0,[0],'FAILED'),
    ({'R1':False},1,[0,1],'FAILED'),
    ({'R1':False},1,[0],'INSUFFICIENT_EVIDENCE'),
    ({},0,[0],'INSUFFICIENT_EVIDENCE'),
    ({'R1':'NOT_EVALUATED'},0,[0],'INSUFFICIENT_EVIDENCE'),
])
def test_checker_protocol_through_real_root_executor(tmp_path,measurement,code,valid,verdict):
    config=configuration(tmp_path)
    checker=Path(config['completion']['checker_path'])
    checker.write_text('import json,sys\nprint(json.dumps('+repr({'requirements':measurement})+'))\nsys.exit('+str(code)+')',encoding='utf-8')
    config['completion'].update(checker_sha256=digest_file(checker),valid_exit_codes=valid)
    config['resource_and_effect_limits']['max_planning_decisions']=3
    session,scope=build_session(config,tmp_path/'run',Fake())
    session.run(project_id=config['project_id'],run_id=config['run_id'],goal=config['root_goal'],planning=scope,finish_when_verified=True)
    assert session.acceptance.data['checks'][0]['verdict']==verdict
    assert session.acceptance.view()['complete'] is (verdict=='VERIFIED')


def test_user_revision_retains_history_and_resume_current_story(tmp_path):
    config=configuration(tmp_path);session,scope=build_session(config,tmp_path/'run',Fake())
    session.run(project_id=config['project_id'],run_id=config['run_id'],goal=config['root_goal'],planning=scope,finish_when_verified=True)
    old=deepcopy(session.acceptance.data)
    revised={'must':True,'description':'answer.txt contains exactly world'}
    session.acceptance.revise_requirements({'R1':revised},authority_reference='SIMULATED_USER_REVISION',expected_identity=identity(session.acceptance.requirements))
    assert session.acceptance.data['checks']==old['checks']
    assert session.acceptance.data['plans'][0]==old['plans'][0]
    assert not session.acceptance.view()['complete']
    config['requirements']['R1']=revised
    resumed,_=build_session(config,tmp_path/'run',Fake())
    context=resumed.composer.project_context(role='worker',node_id='future')
    assert context['handoff']['must_preserve']['requirements']['R1']==revised['description']
    assert context['handoff']['recent_requirement_changes'][-1]['authority_reference']=='SIMULATED_USER_REVISION'
    with pytest.raises(ValueError,match='stale'):
        resumed.acceptance.revise_requirements({'R1':revised},authority_reference='same',expected_identity=identity(old['requirements']))


def test_active_acceptance_refreshes_authorized_revision_only(tmp_path):
    config=configuration(tmp_path);first,_=build_session(config,tmp_path/'run',Fake())
    second,_=build_session(config,tmp_path/'run',Fake())
    second.acceptance.revise_requirements({'R1':{'must':True,'description':'current user result'}},
        authority_reference='SIMULATED_USER_REVISION',expected_identity=identity(second.acceptance.requirements))
    assert first.acceptance.view()['requirements']['R1']['description']=='current user result'
    checker=first.runner.registry.resolve('goal.acceptance@1','project.check@1')
    with pytest.raises(ValueError,match='CHECKER_REQUIREMENT_BINDING_STALE'):checker.execute(None)
    data=deepcopy(second.acceptance.data);data['requirements']['R1']['description']='unversioned tampering'
    second.store.save_document(config['project_id'],config['run_id'],'goal_acceptance.json',data)
    with pytest.raises(ValueError,match='bindings changed'):first.acceptance.view()


def test_growth_file_is_read_by_admission_and_project_isolated(tmp_path):
    config=configuration(tmp_path);workspace=Path(config['inputs_and_workspace']['workspace'])
    rule={'shared_rules':'veriarbor.growth@1','requirements_ref':'requirements','mutable_scope':['allowed']}
    path=workspace/'growth.json';path.write_text(json.dumps(rule),encoding='utf-8');config['growth_constraints']='growth.json'
    session,scope=build_session(config,tmp_path/'run',Fake())
    result=session.run(project_id=config['project_id'],run_id=config['run_id'],goal=config['root_goal'],planning=scope,finish_when_verified=True)
    assert result.status=='BLOCKED'
    assert not (workspace/'answer.txt').exists()
    assert any(e.event_type=='PROJECT_PROPOSAL_REJECTED' and 'GROWTH_SCOPE_REJECT' in json.dumps(e.as_dict())
               for e in session.store.load_events(config['project_id'],config['run_id']))
    other=deepcopy(config);other.pop('growth_constraints')
    assert growth_constraints(other,workspace)=={}
    rule['overrides']={'meaning':'EXPLORE'};path.write_text(json.dumps(rule),encoding='utf-8')
    with pytest.raises(ValueError,match='relaxation'):growth_constraints(config,workspace)
    rule.pop('overrides');rule['typo']=True;path.write_text(json.dumps(rule),encoding='utf-8')
    with pytest.raises(ValueError,match='unknown'):growth_constraints(config,workspace)


def test_normal_entry_uses_bounded_parallel_configuration(tmp_path):
    config=configuration(tmp_path);config['resource_and_effect_limits']['max_parallel']=2
    session,_=build_session(config,tmp_path/'run',Fake())
    assert session.runner.max_parallel==2
    config['resource_and_effect_limits']['max_parallel']=True
    with pytest.raises(ValueError,match='parallelism'):build_session(config,tmp_path/'bad',Fake())


def test_rejection_identity_ignores_only_compiler_feedback_hash():
    from cgkn.agent.composer import AgentDecisionContext,rejection_identity
    from cgkn.orchestration import CapabilityTree
    context=AgentDecisionContext('p','r','g',1,CapabilityTree('g',()),(),{},{},{})
    proposal={'request_run':True,'edits':[{'operation':'add_node','node_id':'n',
        'payload':{'config':{'goal':'preserve the input','semantic_table_hash':'first','input_sha256':'a'}}}]}
    another=deepcopy(proposal);another['edits'][0]['payload']['config']['semantic_table_hash']='feedback-changed'
    assert rejection_identity(proposal,context)==rejection_identity(another,context)
    assert proposal['edits'][0]['payload']['config']['semantic_table_hash']=='first'
    another['edits'][0]['payload']['config']['input_sha256']='b'
    assert rejection_identity(proposal,context)!=rejection_identity(another,context)


def test_normal_entry_parallel_workers_have_isolated_outputs(tmp_path):
    from threading import Barrier,Lock
    from cgkn.providers import ProviderCompletion
    from cgkn.execution.node_effects import perform_scoped_effect
    config=configuration(tmp_path);config['resource_and_effect_limits']['max_parallel']=2
    barrier=Barrier(2,timeout=15);seen=set();lock=Lock()
    class ParallelFixture(Fake):
        def complete(self,**kw):
            if kw['config'].role=='agent':
                result=super().complete(**kw);packet=json.loads(result.text)
                if packet['edits'][0]['node_id']=='make-greeting':
                    second=deepcopy(packet['edits'][0]);second['node_id']='independent';second['payload']['capability_ref']='project.second@1'
                    second['payload']['config'].update(goal='Create independent note',target_paths=['note.txt'])
                    packet['edits'].append(second)
                return ProviderCompletion(json.dumps(packet),result.model,result.request_id,result.usage,result.attempts)
            c=json.loads(kw['user']);node=c['node_id'];target=c['config']['target_paths'][0]
            with lock:first=node not in seen;seen.add(node)
            if first:barrier.wait()
            packet={'schema_version':'1.0','node_id':node,'summary':'isolated parallel fixture',
                'actions':[{'action':'write_file','path':target,'content':'hello' if target=='answer.txt' else 'independent'}] if first else [],
                'expected_outputs':[target],'confidence':1,'needs_escalation':False,'escalation_reason':''}
            return perform_scoped_effect('PROVIDER_CALL',lambda:ProviderCompletion(json.dumps(packet),kw['config'].model_id,'parallel-'+node,{},1),resource_usage={'calls':1})
    session,scope=build_session(config,tmp_path/'run',ParallelFixture())
    result=session.run(project_id=config['project_id'],run_id=config['run_id'],goal=config['root_goal'],planning=scope,finish_when_verified=True)
    assert result.status=='GOALS_VERIFIED',result.as_dict()
    root=Path(config['inputs_and_workspace']['workspace'])
    assert (root/'answer.txt').read_text()=='hello' and (root/'note.txt').read_text()=='independent'


def test_current_completion_retains_critical_capability_gate(tmp_path):
    from dataclasses import asdict
    from veriarbor.capability import CapabilityContract
    config=configuration(tmp_path);session,scope=build_session(config,tmp_path/'run',Fake())
    result=session.run(project_id=config['project_id'],run_id=config['run_id'],goal=config['root_goal'],planning=scope,finish_when_verified=True)
    assert session.acceptance.view()['complete']
    contract=CapabilityContract('missing@1','required business quality',positive_controls=('business',))
    session.admission_policy=replace(session.admission_policy,capability_contracts={**session.admission_policy.capability_contracts,'missing@1':asdict(contract)})
    assert not session._current_completion(config['project_id'],config['run_id'],result.tree)


@pytest.mark.parametrize('changed',['R1','R2'])
def test_running_permit_checks_only_relevant_revision(tmp_path,changed):
    from dataclasses import asdict
    from threading import Event,Thread
    from tests.runtime.test_node_execution_authority import setup_authority
    from cgkn.orchestration.admission import AdmissionPolicy,ProjectProposal
    from cgkn.runtime.acceptance import open_goal_acceptance
    a,contract,tree,_=setup_authority(tmp_path)
    requirements={key:{'must':True,'description':'original '+key,'scope':['quote.txt' if key=='R1' else 'other.txt']} for key in ('R1','R2')}
    acceptance=open_goal_acceptance(a.store,'p','r',requirements,{})
    acceptance.save()
    p=ProjectProposal('bind','p',a.committed_tree()['tree_version'],'root',(),(
        {'operation':'update_config','node_id':'child','config':{'requirement_bindings':{'R1':identity(requirements['R1'])},
            'requirement_intent':{'requirement_refs':['R1'],'workspace':str(tmp_path)}}},),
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
    acceptance.revise_requirements({changed:{**requirements[changed],'description':'revised '+changed}},
        authority_reference='SIMULATED_USER_REVISION',expected_identity=identity(requirements))
    release.set();thread.join(10);assert not thread.is_alive()
    assert observed==['CURRENT'] if changed=='R2' else 'REQUIREMENT_VERSION_REJECT' in observed[0]


def test_document_only_clause_reaches_actual_worker_request(tmp_path):
    from cgkn.providers import ProviderCompletion
    from cgkn.execution.node_effects import perform_scoped_effect
    config=configuration(tmp_path);workspace=Path(config['inputs_and_workspace']['workspace'])
    (workspace/'story.md').write_text('ST-01 version 2: The delivered greeting is exactly bonjour.',encoding='utf-8')
    config['project_document']='story.md'
    config['requirements']={'R1':{'must':True,'description':'Deliver the exact greeting specified by ST-01 in story.md',
        'story_ref':'story.md#ST-01','revision':'2','unknowns':['future locales unspecified']}}
    config['context_documents']=[{'path':'story.md','requirement_refs':['R1'],'required':True,
        'roles':['worker'],'file_purpose':'canonical user story','revision':'2'}]
    checker=Path(config['completion']['checker_path'])
    checker.write_text("import argparse,json,pathlib\np=argparse.ArgumentParser();p.add_argument('--workspace');a=p.parse_args();f=pathlib.Path(a.workspace)/'answer.txt';print(json.dumps({'requirements':{'R1':f.is_file() and f.read_text()=='bonjour'}}))",encoding='utf-8')
    config['completion']['checker_sha256']=digest_file(checker)
    class DocumentFixture(Fake):
        def __init__(self):super().__init__();self.requests=[]
        def complete(self,**kw):
            if kw['config'].role!='worker':return super().complete(**kw)
            self.requests.append(kw['user']);c=json.loads(kw['user'])
            materials=c['project_context']['documents']['materials']
            assert len(materials)==1 and materials[0]['revision']=='2'
            # Extract from actual packed document, never inject the expected word
            # in this fixture's prompt or response template.
            greeting=materials[0]['content'].split('exactly ',1)[1].rstrip('.')
            actions=[] if c.get('observations') else [{'action':'write_file','path':'answer.txt','content':greeting}]
            response={'schema_version':'1.0','node_id':c['node_id'],'summary':'offline document consumption fixture',
                'actions':actions,'expected_outputs':['answer.txt'],'confidence':1,'needs_escalation':False,'escalation_reason':''}
            return perform_scoped_effect('PROVIDER_CALL',lambda:ProviderCompletion(json.dumps(response),kw['config'].model_id,'offline-document',{},1),resource_usage={'calls':1})
    client=DocumentFixture();session,scope=build_session(config,tmp_path/'run',client)
    result=session.run(project_id=config['project_id'],run_id=config['run_id'],goal=config['root_goal'],planning=scope,finish_when_verified=True)
    assert result.status=='GOALS_VERIFIED',result.as_dict()
    c=json.loads(client.requests[0]);materials=c['project_context']['documents']['materials'];text=materials[0].pop('content')
    assert 'bonjour' in text and 'bonjour' not in json.dumps(c)
    resumed,_=build_session(config,tmp_path/'run',client)
    assert resumed.composer.project_context(role='agent')['handoff']['unknowns']=={'R1':['future locales unspecified']}


def test_revision_normal_config_path_cannot_expand_budget(tmp_path):
    from cgkn.cli import bind_goal_config
    config=configuration(tmp_path);session,_=build_session(config,tmp_path/'run',Fake())
    root=session.store.run_dir(config['project_id'],config['run_id'])
    frozen={'config':deepcopy(config),'sources':{'host':'fixed'},'core_sources':{'core':'fixed'},'checker':config['completion']['checker_sha256']}
    bind_goal_config(session.store,root,frozen,'start')
    revised=deepcopy(frozen);revised['config']['requirements']['R1']='new explicitly authorized result'
    revised['config']['requirement_revision']={'parent_config_identity':identity(frozen),'authority_reference':'SIMULATED_USER_REVISION'}
    widened=deepcopy(revised);widened['config']['resource_and_effect_limits']['max_calls_per_leaf']=999
    with pytest.raises(ValueError,match='budget'):bind_goal_config(session.store,root,widened,'revise')
    bind_goal_config(session.store,root,revised,'revise')
    from cgkn.application.project_strategy import apply_pending_requirement_changes
    apply_pending_requirement_changes(session.store,root)
    bind_goal_config(session.store,root,revised,'resume')
    resumed,_=build_session(revised['config'],tmp_path/'run',Fake())
    assert resumed.acceptance.requirements['R1']['description']=='new explicitly authorized result'
    assert len(resumed.acceptance.data['requirement_revisions'])==1


def test_near_goal_cannot_replace_root_or_rewrite_required_result(tmp_path):
    from cgkn.orchestration import CapabilityTree
    config=configuration(tmp_path);session,_=build_session(config,tmp_path/'run',Fake())
    original=deepcopy(session.acceptance.data['plans'][-1]);tree=CapabilityTree(config['root_goal'],())
    plan=deepcopy(original);near={**deepcopy(plan['goals'][0]),'id':'near','parent_goal_id':'root',
        'refinement':{'cases':[{'fact':'Exact hello bytes are observable','source':'R1'}]}}
    plan['goals'].append(near)
    session.acceptance.commit(session.acceptance.propose(plan,tree))
    assert not session.acceptance.view()['complete']
    assert session.composer.requirement_gap_bindings()['R1']['goal_id']=='root'
    plan['goals']=plan['goals'][1:]
    with pytest.raises(ValueError,match='disappear'):session.acceptance.propose(plan,tree)


@pytest.mark.parametrize('revision,wrong',[(1,False),(1,True),(2,False),(2,True)])
def test_practice_checker_controls_through_root_receipt(tmp_path,revision,wrong):
    """Manually authored checker controls, NOT a generated business product.

    Fixed outputs deliberately prove only positive/negative checker wiring.
    They cannot be counted as generalization or autonomous capability growth.
    """
    from cgkn.providers import ProviderCompletion
    root=Path(__file__).resolve().parents[2]/'examples/practice_summary'
    config=configuration(tmp_path);workspace=Path(config['inputs_and_workspace']['workspace'])
    results={
        'records.csv':{'count':3 if revision==1 else 2,'total_minutes':33 if revision==1 else 23,
            'by_subject':{'math':25 if revision==1 else 15,'network':8},
            'diagnostics':[{'line':5,'reason':'invalid_minutes'}]+([{'line':2,'reason':'superseded'}] if revision==2 else [])},
        'boundary.csv':{'count':3 if revision==1 else 2,'total_minutes':10,'by_subject':{'math':4,'network':6},
            'diagnostics':[{'line':5,'reason':'invalid_minutes'},{'line':6,'reason':'invalid_minutes'}]+([{'line':2,'reason':'superseded'}] if revision==2 else [])}}
    if wrong:
        results['records.csv']['total_minutes']-=10
        results['records.csv']['by_subject']['math']-=10
    (workspace/'main.py').write_text('import json,sys,pathlib\noutputs='+repr(results)+'\nprint(json.dumps(outputs[pathlib.Path(sys.argv[1]).name]))\n',encoding='utf-8')
    (workspace/'PROJECT.md').write_text('python main.py input.csv; stories: story.md; UNKNOWN: generalization',encoding='utf-8')
    (workspace/'AGENTS.md').write_text('Read story.md; do not edit checker',encoding='utf-8')
    example=deepcopy(results['records.csv'])
    if wrong:example['total_minutes']+=10;example['by_subject']['math']+=10
    (workspace/'example-output.json').write_text(json.dumps(example),encoding='utf-8')
    config['requirements']={key:'Independent '+key for key in ('R-SUM','R-DIAG','R-INPUT','R-DOC')}
    config['completion']={'checker_path':str(root/'checker.py'),'checker_sha256':digest_file(root/'checker.py'),
        'checker_args':['--revision',str(revision)],'valid_exit_codes':[0,1]}
    config['resource_and_effect_limits']['max_planning_decisions']=1
    class CheckerOnly(Fake):
        def complete(self,**kw):
            response=super().complete(**kw);value=json.loads(response.text)
            edit=value['edits'][0];edit['payload']['config']={'executor_ref':'goal.acceptance@1','goal':'Independently inspect existing oracle control'}
            value['decision_audit']['requirement_refs']=['R-SUM']
            return ProviderCompletion(json.dumps(value),response.model,response.request_id,response.usage,response.attempts)
    session,scope=build_session(config,tmp_path/'run',CheckerOnly())
    session.run(project_id=config['project_id'],run_id=config['run_id'],goal=config['root_goal'],planning=scope,finish_when_verified=True)
    row=session.acceptance.data['checks'][0]
    assert row['node_commit_receipt_id']
    assert row['verdict']==('FAILED' if wrong else 'VERIFIED')
    oracle=row['observation']['observed']['oracle']
    assert oracle['requirements']['R-SUM'] is (not wrong)
    assert all(oracle['requirements'][key] for key in ('R-DIAG','R-INPUT','R-DOC'))
