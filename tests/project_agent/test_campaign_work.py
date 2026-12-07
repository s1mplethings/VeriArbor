import json
from dataclasses import asdict, replace
import pytest

from veriarbor.capability import CapabilityContract
from cgkn.orchestration.work_resolution import resolve_work
from tests.project_agent.test_campaign_continuation import setup


def declaration():
    contract = CapabilityContract('project.greeting@1', 'Create promised hello file', critical=False,
        positive_controls=('bound-local-check',), evidence_requirements={'allow_imported_unmanaged':True})
    item = dict(work_item_id='make-greeting', outcome=contract.semantic_goal,
        capability_ref=contract.capability_id, required_contract=contract.fingerprint,
        input_ports={}, output_ports={}, effects=['filesystem','external_network','local_process'],
        mutation_scope=['answer.txt'], source_refs=[], acceptance_goals=['root'], budget={'calls':2}, blocking=True)
    return contract, item


@pytest.mark.negative
@pytest.mark.security
def test_worker_plan_cannot_expand_its_declared_effects(tmp_path):
    from types import SimpleNamespace
    from cgkn.orchestration import CapabilityTree
    _, _, session, args = setup(tmp_path)
    contract, item = declaration()
    item['effects'] = ['filesystem']
    session.admission_policy = replace(session.admission_policy,
        capability_contracts={contract.capability_id:asdict(contract)})
    context = SimpleNamespace(project_id=args['project_id'], run_id=args['run_id'],
        tree=CapabilityTree(args['goal'], ()), goal_acceptance={'goals':[{'id':'root'}]},
        task_feedback={'campaign':{'campaign_id':'long-goal'}})
    session.composer.campaign_memory = SimpleNamespace(state={})
    with pytest.raises(ValueError, match='WORKER_EFFECTS_UNDECLARED'):
        session.composer._compile_campaign_action(
            {'campaign_action':{'operation':'WORK_ITEM','item':item}}, context)


@pytest.mark.negative
@pytest.mark.security
def test_campaign_restart_cannot_expand_operator_authorization(tmp_path):
    from cgkn.agent.campaign import CampaignJournal
    _, _, session, args = setup(tmp_path)
    CampaignJournal(session,args['project_id'],args['run_id'],args['goal'],args['campaign'])
    session.admission_policy = replace(session.admission_policy, execution_budget={'calls':999})
    with pytest.raises(ValueError, match='conflicting immutable'):
        CampaignJournal(session,args['project_id'],args['run_id'],args['goal'],args['campaign'])


@pytest.mark.happy_path
@pytest.mark.boundary
def test_plan_build_dispatches_existing_worker_and_returns_checked_observation(tmp_path):
    _, client, session, args = setup(tmp_path)
    contract, item = declaration()
    session.admission_policy = replace(session.admission_policy,
        capability_contracts={**session.admission_policy.capability_contracts, contract.capability_id:asdict(contract)})
    session.known_capabilities = frozenset({*session.known_capabilities, contract.capability_id})
    original = client.complete
    def plan(**kw):
        response = original(**kw)
        if kw['config'].role == 'agent' and len(client.contexts) == 1:
            value = json.loads(response.text)
            value.update(edits=[], request_run=False, campaign_action={'operation':'WORK_ITEM','item':item})
            return replace(response, text=json.dumps(value))
        return response
    client.complete = plan
    result = session.run(**args)
    assert result.status == 'GOALS_VERIFIED', result.as_dict()
    state = json.loads((session.store.run_dir('goal-test','one')/'campaign/state.json').read_text())
    work = state['work_items']['make-greeting']
    declared = session.store.read_reference(work['work_item_ref'])
    assert declared['resolution']['kind'] == 'BUILD'
    assert work['status'] == 'DONE' and work['satisfied_by'][0]['receipt_id']
    assert {'PLANNED','RESOLVED','READY','EXECUTING','WAITING_WORKER','VERIFYING','DONE'} <= set(work['history'])
    observation = client.contexts[1]['task_feedback']['campaign']['latest_observation']
    assert observation['execution_result_refs'][0]['commit_receipt_id']
    assert observation['work_items']['make-greeting']['status'] == 'VERIFYING'
    saved = session.store.load_result('goal-test','one','make-greeting')
    authority = session.runner._authority('goal-test','one')
    receipt = authority.validate_execution_result(saved)
    assert authority.permit(receipt.permit_id).budget_scope == {'calls':2}


@pytest.mark.happy_path
@pytest.mark.negative
@pytest.mark.parametrize('kind', ['REUSE','COMPOSE','BUILD','CAPABILITY_GROWTH','BLOCKED','STRATEGY_CHANGE','REPLACE'])
def test_resolution_uses_contract_ports_and_explicit_choices(kind):
    contract, item = declaration()
    contracts = {contract.capability_id:asdict(contract)}
    row = dict(node_id='existing', capability_ref=contract.capability_id, input_ports={},
               output_ports={}, effects=item['effects'], available=True)
    rows, variants = [row], {}
    if kind == 'BUILD': rows = []
    if kind == 'CAPABILITY_GROWTH': contracts = {}
    if kind == 'BLOCKED': item['required_contract'] = 'changed'
    if kind == 'COMPOSE':
        row['output_ports'] = {'middle':'schema-a'}
        rows.append(dict(row, node_id='second', input_ports={'middle':'schema-a'}, output_ports={'answer':'schema-b'}))
        item.update(composition=['existing','second'], output_ports={'answer':'schema-b'})
    if kind == 'STRATEGY_CHANGE':
        item['variant_ref'] = 'declared-variant'
        variants['declared-variant'] = {'capability_ref':contract.capability_id}
    if kind == 'REPLACE': item['replace_node'] = 'existing'
    resolved = resolve_work(item, contracts=contracts, implementations=rows, variants=variants)
    assert resolved['kind'] == kind
    if kind == 'COMPOSE':
        rows[1]['input_ports']['middle'] = 'incompatible'
        assert resolve_work(item, contracts=contracts, implementations=rows)['kind'] == 'BLOCKED'


@pytest.mark.negative
@pytest.mark.recovery
@pytest.mark.happy_path
@pytest.mark.boundary
def test_worker_failure_returns_agent_and_explicit_stop_is_not_system_block(tmp_path):
    _, client, session, args = setup(tmp_path)
    original = client.complete
    def fail_then_stop(**kw):
        response = original(**kw)
        value = json.loads(response.text)
        if kw['config'].role == 'worker':
            value.update(actions=[], expected_outputs=[], needs_escalation=True, escalation_reason='Source unavailable')
        elif len(client.contexts) == 2:
            context = client.contexts[-1]
            assert context['failure_details']
            value.update(edits=[], request_run=False, finish=False, campaign_action={
                'operation':'STOP', 'reason':'Missing source prevents useful further work',
                'evidence_refs':[context['task_feedback']['campaign']['latest_observation_ref']]})
        return replace(response, text=json.dumps(value))
    client.complete = fail_then_stop
    result = session.run(**args)
    assert result.status == 'AGENT_STOP', result.as_dict()
    assert len(client.contexts) == 2
    assert len([r for r in client.calls if r['role']=='worker']) == 1
    state = json.loads((session.store.run_dir('goal-test','one')/'campaign/state.json').read_text())
    assert state['terminal_outcome'] == 'AGENT_STOP'
    assert state['obligations']['requirement:R1']['status'] != 'SATISFIED'
    calls = len(client.calls)
    assert session.run(**args, resume=True).status == 'AGENT_STOP'
    assert len(client.calls) == calls


@pytest.mark.happy_path
@pytest.mark.negative
def test_obligation_supersession_preserves_checker_binding(tmp_path):
    _, client, session, args = setup(tmp_path)
    original = client.complete
    def declare(**kw):
        response = original(**kw)
        if kw['config'].role != 'agent' or len(client.contexts)>3:
            return response
        number = len(client.contexts)
        action = ({'operation':'OBLIGATION','change':'DECLARE','obligation':{
            'obligation_id':'extra-'+str(number),'blocking':True,'subject_ref':'goal:root'}} if number<3 else
            {'operation':'OBLIGATION','change':'SUPERSEDE','obligation_id':'extra-1','replacement':'extra-2'})
        value=json.loads(response.text)
        value.update(edits=[],request_run=False,finish=False,campaign_action=action)
        return replace(response,text=json.dumps(value))
    client.complete=declare
    result=session.run(**args)
    assert result.status=='GOALS_VERIFIED', result.as_dict()
    rows=json.loads((session.store.run_dir('goal-test','one')/'campaign/state.json').read_text())['obligations']
    assert rows['extra-1']['status']=='SUPERSEDED'
    assert rows['extra-2']['status']=='SATISFIED' and rows['extra-2']['satisfied_by']['receipt_hash']
    assert rows['requirement:R1']['status']=='SATISFIED'
    assert client.contexts[3]['task_feedback']['campaign']['obligations']['extra-2']['status']=='OPEN'


@pytest.mark.happy_path
@pytest.mark.security
def test_executed_experiment_binding_and_agent_only_candidate_selection(tmp_path):
    from veriarbor.strategy import StrategyDeclaration, ExperimentBinding, input_set_identity
    _, client, session, args = setup(tmp_path)
    contract, item = declaration()
    item['experiment_id']='trial-1'
    session.admission_policy=replace(session.admission_policy,
        capability_contracts={**session.admission_policy.capability_contracts,contract.capability_id:asdict(contract)})
    session.known_capabilities=frozenset({*session.known_capabilities,contract.capability_id})
    source=session.store.root/'input-fixture.json'
    session.store.immutable_json(source,{'requirement':'hello'})
    refs=[session.store.evidence_reference(source)]
    schema={'version':'strategy@1','fields':{'max_items':{'type':'integer','default':1}}}
    strategy=StrategyDeclaration.declare({},schema=schema)
    original=client.complete
    def decide(**kw):
        response=original(**kw)
        if kw['config'].role!='agent':return response
        number=len(client.contexts);context=client.contexts[-1]
        action=None
        if number==1:action={'operation':'STRATEGY','schema':schema,'parameters':{}}
        if number==2:action={'operation':'EXPERIMENT','experiment_id':'trial-1',
            'strategy_identity':strategy.fingerprint,'input_refs':refs,**session.campaign_checker_identities}
        if number==3:action={'operation':'WORK_ITEM','item':item}
        if number in (5,6):
            campaign=context['task_feedback']['campaign']
            if number==5:assert not campaign['candidate_selections']
            action={'operation':'PROMOTE' if number==5 else 'ROLLBACK','experiment_id':'trial-1',
                    'candidate_ref':campaign['experiment_results']['trial-1'][0]}
        if action:
            value=json.loads(response.text)
            value.update(edits=[],request_run=False,finish=False,campaign_action=action)
            return replace(response,text=json.dumps(value))
        return response
    client.complete=decide
    result=session.run(**args)
    assert result.status=='GOALS_VERIFIED',result.as_dict()
    state=json.loads((session.store.run_dir('goal-test','one')/'campaign/state.json').read_text())
    assert [r['operation'] for r in state['candidate_selections']]==['PROMOTE','ROLLBACK']
    document=session.store.read_reference(state['experiment_refs']['trial-1'])
    binding=ExperimentBinding(**{key:document[key] for key in ExperimentBinding.__dataclass_fields__})
    with pytest.raises(ValueError,match='conflicting immutable'):
        session.store.bind_experiment('goal-test','one',replace(binding,strategy_identity='another-strategy'),refs)
    extra=session.store.root/'extra-input.json';session.store.immutable_json(extra,{'extra':True})
    enlarged=refs+[session.store.evidence_reference(extra)]
    with pytest.raises(ValueError,match='conflicting immutable'):
        session.store.bind_experiment('goal-test','one',replace(binding,input_set_identity=input_set_identity(enlarged)),enlarged)
    assert session.store.read_reference(state['experiment_refs']['trial-1'])==document


@pytest.mark.happy_path
@pytest.mark.parametrize('compose',[False,True])
def test_agent_work_plan_reuses_or_composes_existing_committed_nodes(tmp_path,compose):
    _,client,session,args=setup(tmp_path)
    original=client.complete
    def reuse(**kw):
        response=original(**kw)
        if kw['config'].role=='agent' and len(client.contexts)==3:
            _,item=declaration();item['work_item_id']='reuse-plan'
            if compose:item['composition']=['make-greeting','observe-result']
            value=json.loads(response.text)
            value.update(edits=[],request_run=False,finish=False,campaign_action={'operation':'WORK_ITEM','item':item})
            return replace(response,text=json.dumps(value))
        return response
    client.complete=reuse
    result=session.run(**args)
    assert result.status=='GOALS_VERIFIED',result.as_dict()
    state=json.loads((session.store.run_dir('goal-test','one')/'campaign/state.json').read_text())
    row=state['work_items']['reuse-plan']
    assert row['status']=='DONE'
    assert session.store.read_reference(row['work_item_ref'])['resolution']['kind']==('COMPOSE' if compose else 'REUSE')
    assert len([c for c in client.calls if c['role']=='worker'])==2
    assert all(p['run_id']!='long-goal-execution-3' for p in row['satisfied_by'])


@pytest.mark.boundary
def test_nonblocking_capability_backlog_does_not_prevent_complete(tmp_path):
    _,client,session,args=setup(tmp_path)
    original=client.complete
    def backlog(**kw):
        response=original(**kw)
        if kw['config'].role=='agent' and len(client.contexts)==1:
            _,item=declaration();item.update(work_item_id='future',capability_ref='project.future@1',blocking=False)
            value=json.loads(response.text)
            value.update(edits=[],request_run=False,finish=False,campaign_action={'operation':'WORK_ITEM','item':item})
            return replace(response,text=json.dumps(value))
        return response
    client.complete=backlog
    result=session.run(**args)
    assert result.status=='GOALS_VERIFIED',result.as_dict()
    state=json.loads((session.store.run_dir('goal-test','one')/'campaign/state.json').read_text())
    assert state['work_items']['future']['status']=='RESOLVED'
    assert state['terminal_outcome']=='AGENT_COMPLETE'


@pytest.mark.negative
@pytest.mark.security
@pytest.mark.fault_injection
def test_stop_checker_rejects_active_permit_and_corrupt_observation(tmp_path):
    from cgkn.runtime.campaign_terminal import check_agent_stop
    _,client,session,args=setup(tmp_path)
    short=dict(args);short.pop('campaign')
    session.run(**short)
    authority=session.runner._authority('goal-test','one')
    current=authority.committed_tree()
    admitted=authority._find('PROPOSAL_ADMITTED','admission_id',current['admission_id'])
    permit=authority.issue_permit(node_id='make-greeting',
        contract=CapabilityContract(**admitted['contracts']['project.greeting@1']),input_hashes={})
    path=session.store.root/'observation.json'
    session.store.immutable_json(path,{'project_id':'goal-test','observation_id':'independent-test-observation'})
    refs=[session.store.evidence_reference(path)]
    check=check_agent_stop(session.store,authority,reason='Agent chooses stop',evidence_refs=refs)
    assert check['status']=='FAIL' and 'UNRESOLVED_PERMIT' in check['failures']
    path.write_text('{}')
    check=check_agent_stop(session.store,authority,reason='Agent chooses stop',evidence_refs=refs)
    assert check['status']=='FAIL' and 'STOP_EVIDENCE_INVALID' in check['failures']
    assert authority.permit(permit.permit_id).status=='ACTIVE'


@pytest.mark.negative
@pytest.mark.security
def test_agent_cannot_supersede_original_goal_obligation(tmp_path):
    from types import SimpleNamespace
    from cgkn.agent.campaign import CampaignJournal
    _,_,session,args=setup(tmp_path)
    journal=CampaignJournal(session,args['project_id'],args['run_id'],args['goal'],args['campaign'])
    journal.refresh_obligations()
    decision=SimpleNamespace(campaign_action={'operation':'OBLIGATION','change':'SUPERSEDE',
        'obligation_id':'requirement:R1','replacement':'requirement:R1'},
        edits=(),request_run=False,finish=False,needs_escalation=False)
    with pytest.raises(ValueError,match='SUPERSESSION'):
        journal.validate_action(decision)
    assert journal.state['obligations']['requirement:R1']['status']=='OPEN'
