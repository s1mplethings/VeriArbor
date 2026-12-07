"""Evidence-reactive offline Provider; no controller edits after Session starts.

The fixture implements a small rule policy, NOT real LLM reasoning. Repair
selection uses public goal, checker evidence, dependency graph and write scope.
"""
import json
from dataclasses import asdict,replace
from pathlib import Path
import pytest
from cgkn.application.goal_driven import build_session,digest_file
from cgkn.providers import ProviderCompletion
from cgkn.execution.node_effects import require_provider_context,perform_scoped_effect
from veriarbor.capability import CapabilityContract
from tests.application.test_goal_driven import configuration


class ReactiveProvider:
    def __init__(self, producer='aggregate', stubborn=False):
        self.producer=producer; self.stubborn=stubborn; self.contexts=[]; self.actions=[]; self.worker_contexts=[]

    def plan(self,c):
        nodes={n['id']:n for n in c['tree']['nodes']}
        packet=dict(schema_version='1.0',summary='inspect current frontier',reason='current goal and evidence',
            edits=[],request_run=False,finish=False,needs_escalation=False,escalation_reason='',
            decision_audit={'requirement_refs':['R1'],'expected_outcome':'independently verified root outcome'})
        if c['failure_details'].get('decision_validation'):
            packet.update(needs_escalation=True,escalation_reason='Valid repair not admitted; inspect original rejection')
        elif any((r.get('metadata',{}).get('implementation_progress',{}).get('verdict')=='NO_IMPLEMENTATION_PROGRESS'
                  or (r.get('error') or {}).get('details',{}).get('progress',{}).get('verdict')=='NO_IMPLEMENTATION_PROGRESS')
                 for r in c['execution_results'].values()):
            packet.update(needs_escalation=True,escalation_reason='Repair produced no substantive change; no unchanged retry')
        elif c['goal_acceptance']['complete']:
            packet['finish']=True
        elif any(g['verdict']=='FAILED' for g in c['goal_acceptance']['goals']):
            witnesses=[(n,r['outputs']['goal_check']) for n,r in c['execution_results'].items()
                       if isinstance(r.get('outputs'),dict) and r['outputs'].get('goal_check',{}).get('verdict')=='FAILED']
            if len(witnesses)!=1:raise ValueError('diagnosis needs one current independent counterexample')
            checker,witness=witnesses[0]
            observation=witness['observed']['oracle']['observation']
            ancestors=set(); pending=list(nodes[checker]['depends_on'])
            while pending:
                n=pending.pop()
                if n not in ancestors:ancestors.add(n);pending.extend(nodes[n]['depends_on'])
            writers=[n for n in ancestors if observation['artifact'] in nodes[n]['config'].get('target_paths',[])]
            operators=[op for op in ('sum','maximum') if op in c['goal'].lower()]
            if len(writers)!=1 or len(operators)!=1:
                packet.update(needs_escalation=True,escalation_reason='Ambiguous evidence or capability boundary')
            else:
                target=writers[0]; strategy='Apply '+operators[0]+' to values from '+observation['input']
                if nodes[target]['config']['goal']==strategy:
                    packet.update(needs_escalation=True,escalation_reason='Changed strategy still failed independent acceptance; no unchanged retry')
                else:
                    packet.update(request_run=True,reason='Root counterexample contradicts producer output, despite downstream local success',
                        edits=[{'operation':'update_config','node_id':target,'payload':{'config':{'goal':strategy,
                            'verified_artifact_change_reason':json.dumps(observation,sort_keys=True)}}},
                               {'operation':'retry_node','node_id':target,'payload':{}}])
        elif not any(n['config'].get('target_paths') for n in nodes.values() if n.get('config')):
            contracts=c['task_feedback']['capability_governance']['contracts']
            cap=next(k for k,v in contracts.items() if v['semantic_goal']=='Aggregate input values')
            contract=CapabilityContract(**contracts[cap])
            item=dict(work_item_id=self.producer,outcome=contract.semantic_goal,capability_ref=cap,
                required_contract=contract.fingerprint,input_ports={},output_ports={},
                effects=['filesystem','external_network','local_process'],mutation_scope=['answer.json'],
                source_refs=['inputs/numbers.json'],acceptance_goals=['root'],budget={'calls':3},blocking=True)
            packet['campaign_action']={'operation':'WORK_ITEM','item':item}
        elif not any(n.get('config',{}).get('executor_ref')=='local.file@1' for n in nodes.values()):
            producer=next(k for k,n in nodes.items() if 'answer.json' in n.get('config',{}).get('target_paths',[]))
            packet.update(request_run=True,edits=[{'operation':'add_node','node_id':'consume',
                'payload':{'capability_ref':'project.consume@1','parent_id':'','depends_on':[producer],
                    'config':{'executor_ref':'local.file@1','goal':'Read the generated numeric artifact',
                              'action':'read_file','path':'answer.json'}}}])
        else:
            consumer=next(k for k,n in nodes.items() if n.get('config',{}).get('executor_ref')=='local.file@1')
            packet.update(request_run=True,edits=[{'operation':'add_node','node_id':'check-root',
                'payload':{'capability_ref':'project.check@1','parent_id':'','depends_on':[consumer],
                    'config':{'executor_ref':'goal.acceptance@1','goal':'Independently check required aggregate'}}}])
        return packet

    def complete(self,**kw):
        require_provider_context()
        def response():
            from cgkn.protocol.adaptive_context import ContextPacker
            c=ContextPacker.restore(json.loads(kw['user']))
            if kw['config'].role=='agent':
                self.contexts.append(c);value=self.plan(c);self.actions.append(value)
            else:
                self.worker_contexts.append(c)
                reads=[o for o in c.get('observations',[]) if o.get('action')=='read_file' and o.get('path')=='inputs/numbers.json']
                writes=[o for o in c.get('observations',[]) if o.get('action')=='write_file']
                if writes:actions=[]
                elif not reads:actions=[{'action':'read_file','path':'inputs/numbers.json'}]
                else:
                    numbers=json.loads(reads[-1]['content'])['values']
                    operation=sum if 'Apply sum' in c['goal'] and not self.stubborn else max
                    actions=[{'action':'write_file','path':'answer.json','content':json.dumps({'value':operation(numbers)})}]
                value=dict(schema_version='1.0',node_id=c['node_id'],summary='bounded arithmetic implementation',actions=actions,
                    expected_outputs=['answer.json'],confidence=1,needs_escalation=False,escalation_reason='')
            return ProviderCompletion(json.dumps(value),kw['config'].model_id,'offline-reactive',{},1)
        return perform_scoped_effect('PROVIDER_CALL',response,resource_usage={'calls':1})


def run_case(tmp_path,values=(2,5),producer='aggregate',stubborn=False):
    config=configuration(tmp_path);workspace=Path(config['inputs_and_workspace']['workspace'])
    (workspace/'inputs').mkdir();(workspace/'inputs/numbers.json').write_text(json.dumps({'values':list(values)}))
    config['root_goal']='Produce the sum of input values in answer.json'
    config['requirements']={'R1':'answer.json value equals the sum of values in inputs/numbers.json'}
    checker=Path(config['completion']['checker_path'])
    checker.write_text("import argparse,json,pathlib\np=argparse.ArgumentParser();p.add_argument('--workspace');a=p.parse_args();w=pathlib.Path(a.workspace);expected=sum(json.loads((w/'inputs/numbers.json').read_text())['values']);observed=json.loads((w/'answer.json').read_text())['value'];print(json.dumps({'requirements':{'R1':observed==expected},'observation':{'artifact':'answer.json','input':'inputs/numbers.json','expected':expected,'actual':observed}}))",encoding='utf-8')
    config['completion']['checker_sha256']=digest_file(checker)
    config['resource_and_effect_limits'].update(max_calls_per_leaf=3,max_planning_decisions=8)
    client=ReactiveProvider(producer,stubborn);session,planning=build_session(config,tmp_path/'run',client)
    contract=CapabilityContract('project.aggregate@1','Aggregate input values',critical=False,
        positive_controls=('bound-local-check',),evidence_requirements={'allow_imported_unmanaged':True})
    session.admission_policy=replace(session.admission_policy,
        capability_contracts={**session.admission_policy.capability_contracts,contract.capability_id:asdict(contract)})
    session.known_capabilities=frozenset({*session.known_capabilities,contract.capability_id})
    args=dict(project_id=config['project_id'],run_id=config['run_id'],goal=config['root_goal'],planning=planning,
        campaign={'campaign_id':'bounded-repair','budget_authority_ref':str(tmp_path/'ledger.json')})
    try:
        result=session.run(**args)
    except Exception:
        (tmp_path/'exception-trace.json').write_text(json.dumps({'contexts':client.contexts,'actions':client.actions,'worker_contexts':client.worker_contexts},ensure_ascii=False,indent=2),encoding='utf-8')
        raise
    (tmp_path/'trace.json').write_text(json.dumps({'result':result.as_dict(),'contexts':client.contexts,'actions':client.actions,
        'worker_contexts':client.worker_contexts,'acceptance':session.acceptance.view()},ensure_ascii=False,indent=2),encoding='utf-8')
    return result,session,client,workspace,config


@pytest.mark.parametrize('values,producer', [((2,5),'aggregate'), ((9,-3,2),'upstream-other')])
def test_evidence_driven_positive_repair(tmp_path,values,producer):
    result,session,client,workspace,config=run_case(tmp_path,values,producer)
    assert result.status=='GOALS_VERIFIED',result.as_dict()
    assert json.loads((workspace/'answer.json').read_text())['value']==sum(values)
    failures=[c for c in client.contexts if c['goal_acceptance']['goals'][0]['verdict']=='FAILED']
    assert failures and failures[0]['execution_results']['consume']['status']=='SUCCEEDED'
    assert failures[0]['goal_acceptance']['goals'][0]['evidence']['node_commit_receipt_id']
    repairs=[a for a in client.actions if any(e['operation']=='update_config' for e in a['edits'])]
    assert len(repairs)==1 and {e['node_id'] for e in repairs[0]['edits']}=={producer}
    state=session.store.load_run('goal-test','one')
    assert all(len(state.nodes[n].attempts)==2 for n in [producer,'consume','check-root'])
    assert session.acceptance.view()['complete']
    assert digest_file(config['completion']['checker_path'])==config['completion']['checker_sha256']

    first=client.worker_contexts[0]['config']['leaf_contract']
    last=client.worker_contexts[-1]['config']['leaf_contract']
    assert first['leaf_goal']!=last['leaf_goal']
    assert {k:v for k,v in first.items() if k!='leaf_goal'}=={k:v for k,v in last.items() if k!='leaf_goal'}
    assert client.worker_contexts[-1]['goal']==last['leaf_goal']
    assert [c['verdict'] for c in session.acceptance.data['checks']]==['FAILED','VERIFIED']
    before,after=session.acceptance.data['checks']
    assert before['node_commit_receipt_id']!=after['node_commit_receipt_id']
    assert before['subjects']!=after['subjects']
    assert json.loads((workspace/'inputs/numbers.json').read_text())['values']==list(values)
    authority=session.runner._authority('goal-test','one')
    for n in [producer,'consume','check-root']:
        receipt=authority.validate_execution_result(session.store.load_result('goal-test','one',n))
        assert authority.permit(receipt.permit_id).admission_id
    # Counterfactual requests exercise fixture choice, without running edits.
    from copy import deepcopy
    failed=deepcopy(failures[0]);failed['decision_number']=97
    assert client.plan(failed)['edits']==repairs[0]['edits']
    different=deepcopy(failed);different['goal']='Produce the maximum of input values in answer.json'
    assert 'Apply maximum' in client.plan(different)['edits'][0]['payload']['config']['goal']
    missing=deepcopy(failed);missing['execution_results']={}
    with pytest.raises(ValueError,match='counterexample'):client.plan(missing)
    ambiguous=deepcopy(failed)
    writer=next(n for n in ambiguous['tree']['nodes'] if n['id']==producer)
    consumer=next(n for n in ambiguous['tree']['nodes'] if n['id']=='consume')
    duplicate=deepcopy(writer);duplicate['id']='ambiguous-owner';ambiguous['tree']['nodes'].append(duplicate)
    consumer['depends_on'].append('ambiguous-owner')
    assert client.plan(ambiguous)['needs_escalation']


def test_no_substantive_repair_stops_without_false_completion(tmp_path):
    result,session,client,workspace,config=run_case(tmp_path,stubborn=True)
    assert result.status in {'BLOCKED','AGENT_INPUT_REQUIRED'} and not session.acceptance.view()['complete']
    assert len(client.contexts)<=6
    repairs=[a for a in client.actions if any(e['operation']=='update_config' for e in a['edits'])]
    assert len(repairs)==1
    assert json.loads((workspace/'answer.json').read_text())['value']==5
    assert any(c['goal_acceptance']['goals'][0]['verdict']=='FAILED' for c in client.contexts)
    assert 'no unchanged retry' in result.escalation_reason


@pytest.mark.parametrize('source,mutation', [('../checker.py','answer.txt'), ('inputs/missing.json','answer.txt'), ('inputs/source.json','inputs/overwrite.json')])
def test_build_read_routing_preserves_existing_path_authority(tmp_path,source,mutation):
    from cgkn.agent.composer import AgentDecisionContext
    from cgkn.orchestration import CapabilityTree
    from tests.project_agent.test_campaign_work import declaration
    config=configuration(tmp_path);workspace=Path(config['inputs_and_workspace']['workspace'])
    (workspace/'inputs').mkdir();(workspace/'inputs/source.json').write_text('{}')
    session,_=build_session(config,tmp_path/'run',ReactiveProvider())
    contract,item=declaration();item.update(source_refs=[source],mutation_scope=[mutation])
    session.admission_policy=replace(session.admission_policy,
        capability_contracts={**session.admission_policy.capability_contracts,contract.capability_id:asdict(contract)})
    context=AgentDecisionContext('goal-test','one',config['root_goal'],1,CapabilityTree(config['root_goal'],()),(),{}, {},{},
        goal_acceptance=session.acceptance.view(),task_feedback={'campaign':{'campaign_id':'bounded'}})
    value={'edits':[],'campaign_action':{'operation':'WORK_ITEM','item':item},
        'decision_audit':{'requirement_refs':['R1']}}
    with pytest.raises(ValueError,match='read scope escape|input missing|candidate write scope'):
        session.composer._normalize_decision(value,context)
    assert not (workspace/'answer.txt').exists() and (workspace/'inputs/source.json').read_text()=='{}'

