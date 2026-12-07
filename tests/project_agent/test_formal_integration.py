"""Formal Host qualification: rule fixtures are not real LLM autonomy."""
import json
from dataclasses import replace
from pathlib import Path
import pytest
from cgkn.application.goal_driven import build_session,digest_file
from cgkn.agent.composer import AgentDecisionContext
from cgkn.orchestration import CapabilityTree,CapabilityNode
from cgkn.orchestration.admission import ProjectProposal,admit_proposal
from cgkn.providers import ProviderCompletion
from cgkn.execution.node_effects import require_provider_context,perform_scoped_effect
from tests.application.test_goal_driven import configuration,Fake


def test_config_identity_cannot_authorize_a_structural_scope(tmp_path):
    from cgkn.agent.planning_scope import HostPlanningScope
    from cgkn.orchestration.leaf_contract import build_leaf_contract
    config=configuration(tmp_path);session,_=build_session(config,tmp_path/'run',Fake())
    cap=HostPlanningScope.capability_id
    contract=session.admission_policy.capability_contracts[cap]
    leaf=build_leaf_contract(goal=contract['semantic_goal'],kind='INSPECTION',scope=['public-proposal'],
        acceptance=['proposal-envelope'],checker='host-proposal',output_identity='public-proposal',
        effect_domains=['external_network'],executor=HostPlanningScope.executor_id,subject='authorized-root',
        expected_observation='public proposal',pass_fail_rule='capture proposal')
    operation={'operation':'add_node','node_id':'forged','capability_ref':'',
        'config':{'capability_contract_id':cap,'executor_ref':HostPlanningScope.executor_id,'leaf_contract':leaf}}
    proposal=ProjectProposal('forged','goal-test',1,config['root_goal'],(),(operation,),reason_summary='forged config',
        target_capability_id=cap,strategy_capabilities=(cap,),exploration_reason='inspect',exploration_budget=1,
        exploration_measure='public-proposal-captured')
    authority=session.runner._authority('goal-test','one')
    aid,result=authority.admit(CapabilityTree(config['root_goal'],()),1,proposal,
        known_capabilities=session.known_capabilities,catalog=session.capability_catalog,policy=session.admission_policy)
    assert not result.valid and result.code=='STRATEGY_IDENTITY_MISMATCH'
    with pytest.raises(ValueError,match='ADMISSION_REQUIRED'):authority.commit_tree(aid)


def test_repair_schema_shares_field_definitions_for_500_nodes(tmp_path):
    from tests.project_agent.test_action_interface_consistency import parameter_session
    s,c=parameter_session(tmp_path);template=c.tree.nodes[0]
    c=replace(c,tree=CapabilityTree(c.goal,tuple(replace(template,id=f'n-{n}') for n in range(500))))
    prepared=s.composer.prepare_context(c)
    assert len(prepared.task_feedback['repair_interface']['node_groups'])==1
    assert len(json.dumps(s.composer.decision_schema))<25000
    assert len(prepared.task_feedback['repair_interface']['node_groups'][0]['node_ids'])==500


class VariantProvider:
    def __init__(self):self.contexts=[];self.actions=[];self.workers=[]
    def plan(self,c):
        nodes={n['id']:n for n in c['tree']['nodes']}
        result=dict(schema_version='1.0',summary='inspect current dependency frontier',reason='current Root and observations',
            edits=[],request_run=True,finish=False,needs_escalation=False,escalation_reason='',
            decision_audit={'requirement_refs':['R1'],'expected_outcome':'independent sum verification'})
        def add(node,goal,targets,reads=(),deps=(),executor='llm.cheap@1'):
            cfg={'executor_ref':executor,'goal':goal}
            if executor=='llm.cheap@1':cfg.update(target_paths=targets,read_paths=list(reads))
            result['edits']=[{'operation':'add_node','node_id':node,'payload':{'parent_id':'',
                'capability_ref':'project.'+node+'@1','depends_on':list(deps),'config':cfg}}]
        if c['failure_details'].get('decision_validation'):
            result.update(request_run=False,needs_escalation=True,escalation_reason=json.dumps(c['failure_details']['decision_validation']))
        elif c['goal_acceptance']['complete']:
            result.update(request_run=False,finish=True)
        elif 'upstream' not in nodes:
            add('upstream','Compute maximum of the input values',['intermediate-old.json'],['inputs/numbers.json'])
        elif 'consumer' not in nodes:
            add('consumer','Copy the supplied observation value to answer.json',['answer.json'],['intermediate-old.json'],['upstream'])
        elif 'check-root' not in nodes:
            add('check-root','Independently check Root',[],deps=['consumer'],executor='goal.acceptance@1')
        elif (any(g['verdict']=='FAILED' for g in c['goal_acceptance']['goals']) or
              ('variant' in nodes and nodes['consumer']['depends_on']==['upstream'])):
            if 'variant' not in nodes:
                # Current Root evidence plus dependency inputs identify the
                # upstream transform, rather than mistaking consumer PASS for success.
                assert nodes['consumer']['depends_on']==['upstream']
                assert c['execution_results']['consumer']['status']=='SUCCEEDED'
                assert c['execution_results']['check-root']['outputs']['goal_check']['verdict']=='FAILED'
                add('variant','Compute sum of the input values',['intermediate-new.json'],['inputs/numbers.json'])
            else:
                assert c['execution_results']['variant']['status']=='SUCCEEDED'
                if not any(g['verdict']=='FAILED' for g in c['goal_acceptance']['goals']):
                    # A new node invalidates acceptance. Obtain current Root
                    # evidence before changing an already checked consumer.
                    result['edits']=[{'operation':'retry_node','node_id':'check-root','payload':{}}]
                    return result
                result['edits']=[
                    {'operation':'update_config','node_id':'consumer','payload':{'config':{
                        'read_paths':['intermediate-new.json'],'verified_artifact_change_reason':'Current Root failure and newly executed variant input'}}},
                    {'operation':'remove_dependency','node_id':'consumer','payload':{'dependency':'upstream'}},
                    {'operation':'add_dependency','node_id':'consumer','payload':{'dependency':'variant'}},
                    {'operation':'retry_node','node_id':'consumer','payload':{}}]
        else:raise AssertionError('unexpected public frontier')
        return result
    def complete(self,**kw):
        require_provider_context()
        def response():
            from cgkn.protocol.adaptive_context import ContextPacker
            c=ContextPacker.restore(json.loads(kw['user']))
            if kw['config'].role=='agent':
                self.contexts.append(c);v=self.plan(c);self.actions.append(v)
            else:
                self.workers.append(c)
                reads=[o for o in c.get('observations',[]) if o.get('action')=='read_file'
                       and o.get('path') in c['config']['read_paths']]
                writes=[o for o in c.get('observations',[]) if o.get('action')=='write_file']
                if writes:actions=[]
                elif not reads:actions=[{'action':'read_file','path':c['config']['read_paths'][0]}]
                else:
                    data=json.loads(reads[-1]['content'])
                    value=data['value'] if 'Copy' in c['goal'] else (sum(data['values']) if 'sum' in c['goal'] else max(data['values']))
                    actions=[{'action':'write_file','path':c['config']['target_paths'][0],'content':json.dumps({'value':value})}]
                v=dict(schema_version='1.0',node_id=c['node_id'],summary='bounded deterministic fixture computation',actions=actions,
                    expected_outputs=c['config']['target_paths'],confidence=1,needs_escalation=False,escalation_reason='')
            return ProviderCompletion(json.dumps(v),kw['config'].model_id,'offline-variant',{},1)
        return perform_scoped_effect('PROVIDER_CALL',response,resource_usage={'calls':1})


def test_variant_explicit_rewire_executes_only_affected_subgraph(tmp_path):
    config=configuration(tmp_path);workspace=Path(config['inputs_and_workspace']['workspace'])
    (workspace/'inputs').mkdir();(workspace/'inputs/numbers.json').write_text('{"values":[2,5]}')
    config['root_goal']='Produce the sum of input values in answer.json'
    config['requirements']={'R1':'answer.json equals independent sum of inputs/numbers.json'}
    checker=Path(config['completion']['checker_path'])
    checker.write_text("import argparse,json,pathlib\np=argparse.ArgumentParser();p.add_argument('--workspace');a=p.parse_args();w=pathlib.Path(a.workspace);expected=sum(json.loads((w/'inputs/numbers.json').read_text())['values']);actual=json.loads((w/'answer.json').read_text())['value'];print(json.dumps({'requirements':{'R1':actual==expected},'observation':{'expected':expected,'actual':actual}}))")
    config['completion']['checker_sha256']=digest_file(checker)
    config['resource_and_effect_limits'].update(max_calls_per_leaf=3,max_planning_decisions=10)
    client=VariantProvider();session,scope=build_session(config,tmp_path/'run',client)
    try:
        result=session.run(project_id=config['project_id'],run_id=config['run_id'],goal=config['root_goal'],planning=scope)
    finally:
        (tmp_path/'variant-contexts.json').write_text(json.dumps({'contexts':client.contexts,'actions':client.actions,'workers':client.workers},indent=2))
    (tmp_path/'variant-trace.json').write_text(json.dumps({'result':result.as_dict(),'contexts':client.contexts,'actions':client.actions,'workers':client.workers},indent=2))
    assert result.status=='GOALS_VERIFIED',result.as_dict()
    assert result.tree.by_id['consumer'].depends_on==('variant',)
    assert result.tree.by_id['upstream'].capability_ref=='project.upstream@1'
    assert json.loads((workspace/'intermediate-old.json').read_text())['value']==5
    assert json.loads((workspace/'answer.json').read_text())['value']==7
    state=session.store.load_run(config['project_id'],config['run_id'])
    assert {n:len(r.attempts) for n,r in state.nodes.items()}=={'upstream':1,'consumer':2,'check-root':3,'variant':1}
    assert [x['verdict'] for x in session.acceptance.data['checks']]==['FAILED','FAILED','VERIFIED']
    authority=session.runner._authority(config['project_id'],config['run_id'])
    for node in state.nodes:assert authority.validate_execution_result(session.store.load_result(config['project_id'],config['run_id'],node))
    assert digest_file(checker)==config['completion']['checker_sha256']
    # A valid artifact is insufficient without an explicit producer dependency.
    context=AgentDecisionContext(config['project_id'],config['run_id'],config['root_goal'],10,
        result.tree,tuple(session.known_capabilities),session.capability_catalog,{},
        failure_details={'negative_control':'input scope'},goal_acceptance=session.acceptance.view())
    repair={'reason':'negative input-binding control','edits':[{'operation':'update_config','node_id':'consumer',
        'payload':{'config':{'read_paths':['intermediate-old.json'],'verified_artifact_change_reason':'test'}}}],
        'decision_audit':{'requirement_refs':[],'capability_claim':{
            'exploration_reason':'check bound local artifact identity','exploration_budget':1,
            'exploration_measure':'bound-local-check'}}}
    with pytest.raises(ValueError,match='authorized inputs'):
        session.composer._compile_decision(repair,context)
    # Current receipt identity must still match the staged output it certifies.
    receipt=authority.validate_execution_result(session.store.load_result(config['project_id'],config['run_id'],'variant'))
    staged=next(Path(p) for p in receipt.output_hashes if p.endswith('.artifact'))
    original=staged.read_bytes()
    try:
        staged.write_bytes(b'tampered')
        with pytest.raises(ValueError,match='OUTPUT_BINDING_REJECT'):
            session.composer._compile_decision(repair,context)
    finally:staged.write_bytes(original)
