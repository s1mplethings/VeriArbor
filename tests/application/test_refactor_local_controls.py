"""Additional local-premise and projection controls; no Provider transport."""
from copy import deepcopy
from dataclasses import asdict
import json
import pytest
from cgkn.orchestration.leaf_contract import resolve_requirement_bindings
from cgkn.orchestration.admission import AdmissionPolicy, ProjectProposal
from cgkn.state.models import EventRecord
from tests.runtime.test_node_execution_authority import setup_authority
from tests.application.test_goal_driven import configuration, Fake
from cgkn.application.goal_driven import build_session

pytestmark = pytest.mark.boundary

@pytest.mark.negative
def test_final_resolver_order_removal_and_unknown_scope():
    requirements={k:{'description':k,'scope':[k+'.txt']} for k in ('R1','R2','R3')}
    producer={'id':'producer','config':{'requirement_intent':{'requirement_refs':['R2']},'leaf_contract':{'target_scope':['made.txt']}}}
    consumer={'id':'consumer','depends_on':['producer'],'config':{'requirement_intent':{'requirement_refs':['R1']},'leaf_contract':{'read_scope':['made.txt']}}}
    original=deepcopy([producer,consumer])
    a=resolve_requirement_bindings(requirements,[producer,consumer])
    assert a==resolve_requirement_bindings(requirements,[consumer,producer])
    assert set(a['consumer']['bindings'])=={'R1','R2'}
    assert [producer,consumer]==original
    consumer['config']['requirement_bindings']=a['consumer']['bindings']
    consumer['depends_on']=[];consumer['config']['leaf_contract']['read_scope']=[]
    assert set(resolve_requirement_bindings(requirements,[producer,consumer])['consumer']['bindings'])=={'R1'}
    consumer['config']['leaf_contract']['read_scope']=['unknown.txt']
    derived=resolve_requirement_bindings(requirements,[producer,consumer])['consumer']
    assert set(derived['bindings'])==set(requirements) and derived['unresolved_scope']==['unknown.txt']
    assert consumer['config']['leaf_contract']['read_scope']==['unknown.txt']

    digest = 'a' * 64
    consumer['config']['leaf_contract']['read_subjects'] = {'unknown.txt': digest}
    authenticated = resolve_requirement_bindings(requirements, [producer, consumer],
        authenticated_inputs={'unknown.txt': digest})['consumer']
    assert set(authenticated['bindings']) == {'R1'}
    assert authenticated['unresolved_scope'] == []
    mismatch = resolve_requirement_bindings(requirements, [producer, consumer],
        authenticated_inputs={'unknown.txt': 'b' * 64})['consumer']
    assert set(mismatch['bindings']) == set(requirements)
    assert mismatch['unresolved_scope'] == ['unknown.txt']

@pytest.mark.parametrize('change',['owner','incarnation'])
@pytest.mark.negative
@pytest.mark.security
def test_old_permit_rejects_owner_and_recreated_identity(tmp_path,change):
    authority,contract,tree,_=setup_authority(tmp_path)
    permit=authority.issue_permit(node_id='child',contract=contract)
    if change=='owner':
        authority.store.append_event(EventRecord('new-owner','p','r','SESSION_OWNER_STARTED',data={}))
        with pytest.raises(ValueError, match='LOCAL_PRECONDITION_REJECT'):
            authority.validate_permit(permit.permit_id)
    else:
        policy=AdmissionPolicy(project_id='p',capability_contracts={contract.capability_id:asdict(contract)},execution_budget={'calls':1},incremental_mode=False)
        before=authority.committed_tree()
        version=before['tree_version']
        proposal=ProjectProposal('incarnation-'+str(version),'p',version,'root',(),
            ({'operation':'remove_node','node_id':'child'},),reason_summary='attempt deletion with an active permit',
            target_capability_id=contract.capability_id,strategy_capabilities=(contract.capability_id,),
            exploration_reason='offline lifecycle',exploration_budget=1,exploration_measure='gameplay')
        aid,result=authority.admit(tree,version,proposal,known_capabilities={contract.capability_id},catalog={},policy=policy)
        assert not result.valid and result.code=='ARCHIVE_REQUIRES_SETTLED_LEAVES'
        with pytest.raises(ValueError, match='ADMISSION_REQUIRED'):
            authority.commit_tree(aid)
        assert authority.committed_tree()==before

def test_owned_project_projection_refreshes_and_preserves_manual_content(tmp_path):
    from cgkn.state.acceptance import identity
    from cgkn.application.goal_driven import digest_file

    config=configuration(tmp_path);session,_=build_session(config,tmp_path/'run',Fake())
    directory=session.store.run_dir(config['project_id'],config['run_id'])
    session.composer.project_context(role='agent')
    assert not (directory/'project-projection.json').exists()
    relative='inputs/runtime-results/project-'+identity([config['project_id'],config['run_id']])[:16]+'/PROJECT.md'
    path=session.composer.workspace/relative
    assert not path.exists()
    path.parent.mkdir(parents=True)
    path.write_text('Legacy generated copy',encoding='utf-8')
    directory.mkdir(parents=True, exist_ok=True)
    (directory/'project-projection.json').write_text(json.dumps({'path':relative,'sha256':digest_file(path)}),encoding='utf-8')
    session.composer.project_context(role='agent')
    before=path.read_text(encoding='utf-8')
    session.composer.goal_config['project_notes']={'decision':'current owned design note'}
    session.composer.project_context(role='agent')
    assert path.read_text(encoding='utf-8')!=before
    assert 'current owned design note' in path.read_text(encoding='utf-8')
    path.write_text('Human-authored content must survive.',encoding='utf-8')
    session.composer.goal_config['project_notes']={'decision':'next design note'}
    session.composer.project_context(role='agent')
    assert path.read_text(encoding='utf-8')=='Human-authored content must survive.'

@pytest.mark.parametrize('changed',['R2','R3'])
def test_completed_read_repair_then_fresh_resume(tmp_path,changed):
    from dataclasses import replace
    from threading import Event,Thread
    from pathlib import Path
    from cgkn.state.acceptance import identity
    config=configuration(tmp_path);workspace=Path(config['inputs_and_workspace']['workspace'])
    (workspace/'inputs').mkdir()
    for name in ('a','b'):(workspace/'inputs'/f'{name}.txt').write_text('immutable '+name)
    config['requirements']={key:{'must':True,'description':key,'scope':paths} for key,paths in
        [('R1',['inputs/a.txt','answer.txt']),('R2',['inputs/b.txt']),('R3',['unrelated.txt'])]}
    started=Event();release=Event();phase=0;errors=[]
    class Scripted(Fake):
        def complete(self,**kw):
            response=super().complete(**kw);value=json.loads(response.text)
            if kw['config'].role=='agent':
                value['decision_audit']={'requirement_refs':['R1'],'expected_outcome':'current result'}
                reads=['inputs/a.txt'] if phase==0 else ['inputs/a.txt','inputs/b.txt']
                if phase==0:value['edits'][0]['payload']['config']['read_paths']=reads
                else:value['edits']=[{'operation':'update_config','node_id':'make-greeting','payload':{'config':{
                    'read_paths':reads,'verified_artifact_change_reason':'Apply formal current revision'}}},
                    {'operation':'retry_node','node_id':'make-greeting','payload':{}}]
            else:
                if phase==2:started.set();assert release.wait(20)
                for action in value.get('actions',[]):
                    if action.get('action')=='write_file':action['content']='result phase '+str(phase)
            return replace(response,text=json.dumps(value))
    client=Scripted();session=None
    for phase in (0,1):
        if session:
            row=deepcopy(session.acceptance.requirements['R1']);row['revision']=2
            session.acceptance.revise_requirements({'R1':row},authority_reference='OFFLINE_REPAIR',expected_identity=identity(session.acceptance.requirements))
            config['requirements']['R1']=row
        session,scope=build_session(config,tmp_path/'run',client);session.max_decisions=1
        outcome=session.run(project_id='goal-test',run_id='one',goal=config['root_goal'],planning=scope,resume=phase>0)
        assert session.store.load_result('goal-test','one','make-greeting').metadata.get('node_commit_receipt_id'),outcome.as_dict()
    assert set(outcome.tree.by_id['make-greeting'].config['requirement_bindings'])=={'R1','R2'}
    phase=2
    row=deepcopy(session.acceptance.requirements['R1']);row['revision']=3
    session.acceptance.revise_requirements({'R1':row},authority_reference='OFFLINE_RECHECK',expected_identity=identity(session.acceptance.requirements))
    config['requirements']['R1']=row
    session,scope=build_session(config,tmp_path/'run',client);session.max_decisions=1
    def amend():
        try:
            assert started.wait(20)
            row=deepcopy(session.acceptance.requirements[changed]);row['revision']=2
            session.acceptance.revise_requirements({changed:row},authority_reference='OFFLINE_SEMANTIC_ONLY',expected_identity=identity(session.acceptance.requirements))
        except BaseException as exc:errors.append(repr(exc))
        finally:release.set()
    thread=Thread(target=amend);thread.start()
    try:outcome=session.run(project_id='goal-test',run_id='one',goal=config['root_goal'],planning=scope,resume=True)
    finally:release.set();thread.join(25)
    assert not errors,errors
    result=session.store.load_result('goal-test','one','make-greeting')
    assert bool(result.metadata.get('node_commit_receipt_id')) is (changed=='R3'),result.as_dict()
    assert (workspace/'inputs/b.txt').read_text()=='immutable b'

def test_shared_code_change_invalidates_observation_without_regenerating_artifact(tmp_path):
    from pathlib import Path
    from tests.application.test_current_evidence import CheckOnly
    from cgkn.application.goal_driven import digest_file
    config=configuration(tmp_path);workspace=Path(config['inputs_and_workspace']['workspace'])
    artifact=workspace/'answer.txt';artifact.write_text('hello')
    shared=workspace/'shared_parser.py';shared.write_text('VERSION=1')
    config['requirements']={'R1':{'must':True,'description':'Observed catalog','scope':['answer.txt','shared_parser.py']}}
    session,scope=build_session(config,tmp_path/'run',CheckOnly());session.max_decisions=1
    outcome=session.run(project_id='goal-test',run_id='one',goal=config['root_goal'],planning=scope,finish_when_verified=True)
    assert session.acceptance.view()['complete'],outcome.as_dict()
    first=session.acceptance.data['checks'][-1]['node_commit_receipt_id'];artifact_hash=digest_file(artifact)
    shared.write_text('VERSION=2')
    session._refresh_milestone_subjects(session.acceptance.data['plans'][-1])
    assert not session.acceptance.view()['complete']
    session,scope=build_session(config,tmp_path/'run',CheckOnly());session.max_decisions=1
    outcome=session.run(project_id='goal-test',run_id='one',goal=config['root_goal'],planning=scope,resume=True,finish_when_verified=True)
    assert session.acceptance.view()['complete'],outcome.as_dict()
    assert session.acceptance.data['checks'][-1]['node_commit_receipt_id']!=first
    assert digest_file(artifact)==artifact_hash

@pytest.mark.parametrize('field',['subjects','requirement_bindings','specification'])
def test_forged_cli_execution_identity_cannot_complete(tmp_path,field):
    from pathlib import Path
    from dataclasses import replace
    from cgkn.execution import BlockExecutionResult
    config=configuration(tmp_path);workspace=Path(config['inputs_and_workspace']['workspace'])
    (workspace/'input.txt').write_text('bounded input')
    (workspace/'candidate.py').write_text("import pathlib,sys\npathlib.Path(sys.argv[-1]).write_text('hello')\n")
    (workspace/'answer.txt').write_text('hello')
    (workspace/'execution.json').write_text('{"success":true}')
    config['completion']['executions']=[{'id':'call','requirement_refs':['R1'],'input_path':'input.txt',
        'output_name':'answer.txt','argv':['{input}','--output','{output}'],'expected_exit_codes':[0]}]
    tampered=[]
    class Scripted(Fake):
        def complete(self,**kw):
            response=super().complete(**kw);value=json.loads(response.text);ctx=json.loads(kw['user'])
            assert kw['config'].role=='agent'
            invoked=any(n['id']=='invoke' for n in ctx['tree']['nodes'])
            if invoked and not tampered:
                result=session.store.load_result('goal-test','one','invoke');raw=result.as_dict()
                (tmp_path/'original-execution.json').write_text(json.dumps(raw),encoding='utf-8')
                record=raw['outputs']['product_execution']
                if field=='subjects':record[field]['candidate.py']='0'*64
                elif field=='requirement_bindings':record[field]['R1']='0'*64
                else:record[field]['input_path']='other-input.txt'
                # Simulate external cache corruption, retaining the immutable
                # attempt and its original signed receipt for comparison.
                latest=session.store.run_dir('goal-test','one')/'node_results/invoke.json'
                latest.write_text(json.dumps(raw),encoding='utf-8');tampered.append(True)
            cfg={'executor_ref':'goal.acceptance@1','goal':'Check current product'} if invoked else {
                'executor_ref':'local.command@1','goal':'Call current program','invocation_id':'call','entrypoint':'candidate.py','read_paths':[]}
            value.update(edits=[{'operation':'add_node','node_id':'observe' if invoked else 'invoke','payload':{
                'capability_ref':'project.observe@1' if invoked else 'project.invoke@1','config':cfg,'depends_on':['invoke'] if invoked else []}}],
                decision_audit={'requirement_refs':['R1'],'expected_outcome':'authenticated current execution'})
            return replace(response,text=json.dumps(value))
    session,scope=build_session(config,tmp_path/'run',Scripted());session.max_decisions=2
    with pytest.raises(ValueError,match='OUTPUT_BINDING_REJECT'):
        session.run(project_id='goal-test',run_id='one',goal=config['root_goal'],planning=scope,finish_when_verified=True)
    assert tampered
    assert not session.acceptance.view()['complete']
    result=session.store.load_result('goal-test','one','invoke')
    with pytest.raises(ValueError):session.runner._authority('goal-test','one').validate_execution_result(result)

def test_semantic_only_versions_reobserve_same_subject_without_worker(tmp_path):
    from pathlib import Path
    from tests.application.test_current_evidence import CheckOnly
    from cgkn.application.goal_driven import digest_file
    from cgkn.state.acceptance import identity
    config=configuration(tmp_path);workspace=Path(config['inputs_and_workspace']['workspace'])
    artifact=workspace/'answer.txt';artifact.write_text('hello')
    checker=Path(config['completion']['checker_path'])
    checker.write_text("import argparse,json,pathlib\np=argparse.ArgumentParser();p.add_argument('--workspace');p.add_argument('--requirements-json');a=p.parse_args();r=json.loads(a.requirements_json);v=(pathlib.Path(a.workspace)/'answer.txt').read_text();print(json.dumps({'requirements':{'R1':len(v)>=r['R1']['observable_conditions']['minimum_length']}}))",encoding='utf-8')
    config['completion'].update(checker_sha256=digest_file(checker),requirements_argument='--requirements-json')
    config['requirements']={'R1':{'must':True,'description':'Stable text outcome','story_ref':'ST-TEXT','scope':['answer.txt'],'observable_conditions':{'minimum_length':1}}}
    session=None;receipts=[];subject_hash=digest_file(artifact)
    for limit in (1,2,3):
        if session:
            saved=deepcopy(session.acceptance.data['checks']);subjects=deepcopy(session.acceptance.data['subjects'])
            row=deepcopy(session.acceptance.requirements['R1']);row['observable_conditions']['minimum_length']=limit
            session.acceptance.revise_requirements({'R1':row},authority_reference='OFFLINE_SEMANTIC_REVISION',expected_identity=identity(session.acceptance.requirements))
            config['requirements']['R1']=row
            assert session.acceptance.data['subjects']==subjects and session.acceptance.data['checks']==saved
            assert not session.acceptance.view()['complete']
        session,scope=build_session(config,tmp_path/'run',CheckOnly());session.max_decisions=1
        outcome=session.run(project_id='goal-test',run_id='one',goal=config['root_goal'],planning=scope,resume=limit>1,finish_when_verified=True)
        assert session.acceptance.view()['complete'],outcome.as_dict()
        assert digest_file(artifact)==subject_hash
        receipts.append(session.acceptance.data['checks'][-1]['node_commit_receipt_id'])
    assert len(set(receipts))==3 and len(session.acceptance.data['checks'])==3

def test_actual_shared_parser_change_requires_fresh_catalog_invocation(tmp_path):
    """Separate L3 control: same project/workspace, two explicit observation runs."""
    from pathlib import Path
    from dataclasses import replace
    from cgkn.application.goal_driven import digest_file
    config=configuration(tmp_path);workspace=Path(config['inputs_and_workspace']['workspace'])
    (workspace/'programs').mkdir();(workspace/'orders.csv').write_text('sku\nB\nA\n')
    parser=workspace/'programs/shared.py'
    parser.write_text('import csv\ndef read(path):\n return sorted({r["sku"] for r in csv.DictReader(open(path))})\n')
    (workspace/'programs/cli.py').write_text('import json,sys,shared\nopen(sys.argv[-1],"w").write(json.dumps({"skus":shared.read(sys.argv[1])}))\n')
    artifact=workspace/'catalog.json';artifact.write_text('{"skus": ["A", "B"]}')
    config['requirements']={'R1':{'must':True,'description':'Current catalog invocation','scope':['orders.csv','programs','catalog.json']}}
    config['completion']['executions']=[{'id':'catalog','requirement_refs':['R1'],'input_path':'orders.csv',
        'output_name':'catalog.json','argv':['{input}','--output','{output}'],'expected_exit_codes':[0]}]
    checker=Path(config['completion']['checker_path'])
    checker.write_text("import json,argparse\np=argparse.ArgumentParser();p.add_argument('--workspace');p.add_argument('--executions-json');a=p.parse_args();r=json.loads(a.executions_json).get('catalog',{});ok=r.get('returncode')==0 and r.get('fresh_output') and json.loads(r.get('output_text','{}'))=={'skus':['A','B']};print(json.dumps({'requirements':{'R1':bool(ok)}}))",encoding='utf-8')
    config['completion']['checker_sha256']=digest_file(checker)
    class Scripted(Fake):
        def complete(self,**kw):
            response=super().complete(**kw);value=json.loads(response.text);ctx=json.loads(kw['user']);assert kw['config'].role=='agent'
            invoked=any(n['id']=='invoke' for n in ctx['tree']['nodes'])
            cfg={'executor_ref':'goal.acceptance@1','goal':'Observe actual catalog'} if invoked else {
                'executor_ref':'local.command@1','goal':'Invoke actual shared parser','invocation_id':'catalog','entrypoint':'programs/cli.py','read_paths':['programs/shared.py']}
            value.update(edits=[{'operation':'add_node','node_id':'observe' if invoked else 'invoke','payload':{
                'capability_ref':'project.observe@1' if invoked else 'project.invoke@1','config':cfg,'depends_on':['invoke'] if invoked else []}}],
                decision_audit={'requirement_refs':['R1'],'expected_outcome':'current catalog from actual code'})
            return replace(response,text=json.dumps(value))
    session,scope=build_session(config,tmp_path/'run',Scripted());session.max_decisions=2
    outcome=session.run(project_id='goal-test',run_id='one',goal=config['root_goal'],planning=scope,finish_when_verified=True)
    assert session.acceptance.view()['complete'],outcome.as_dict()
    first=session.store.load_result('goal-test','one','invoke');original_hash=digest_file(artifact)
    parser.write_text('import csv\ndef read(path):\n rows=list(csv.DictReader(open(path)))\n return sorted(set(row["sku"] for row in rows))\n')
    session._refresh_milestone_subjects(session.acceptance.data['plans'][-1])
    assert not session.acceptance.view()['complete']
    assert first.outputs['product_execution']['subjects']['programs/shared.py']!=digest_file(parser)
    config['run_id']='two'
    next_session,scope=build_session(config,tmp_path/'run',Scripted());next_session.max_decisions=2
    outcome=next_session.run(project_id='goal-test',run_id='two',goal=config['root_goal'],planning=scope,finish_when_verified=True)
    assert next_session.acceptance.view()['complete'],outcome.as_dict()
    current=next_session.store.load_result('goal-test','two','invoke')
    assert current.outputs['product_execution']['subjects']['programs/shared.py']==digest_file(parser)
    assert current.metadata['node_commit_receipt_id']!=first.metadata['node_commit_receipt_id']
    assert current.outputs['product_execution']['output_text']==first.outputs['product_execution']['output_text']
    assert digest_file(artifact)==original_hash
