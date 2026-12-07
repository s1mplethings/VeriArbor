"""Captured trial proposals plus explicit domain-neutral controls; no media/Provider run."""
import json
from copy import deepcopy
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
import pytest
from jsonschema import Draft202012Validator
from cgkn.agent import composer as composer_module
from cgkn.agent.composer import AgentDecisionContext
from cgkn.application.goal_driven import GoalComposer, build_session
from cgkn.orchestration import CapabilityTree
from cgkn.orchestration.admission import AdmissionPolicy, ProjectProposal, admit_proposal
from cgkn.providers import ModelRoleConfig
from tests.application.test_goal_driven import configuration, Fake


def historical(case):
    return json.loads((Path(__file__).parents[1]/'fixtures/host_action_replay'/(case+'.json')).read_text(encoding='utf-8'))


def replay_retry(tmp_path):
    row=historical('F2');raw=row['context'];gov=raw['task_feedback']['capability_governance']
    context=AgentDecisionContext(**{**raw,'tree':CapabilityTree.from_dict(raw['tree'])})
    gaps={g['gap_id']:{k:v for k,v in g.items() if k not in {'priority','requires_diagnosis'}} for g in gov['goal_gaps']}
    policy=AdmissionPolicy(project_id=raw['project_id'],capability_contracts=gov['contracts'],goal_gaps=gaps,
        require_capability_contract=True,allow_remote_effects=True,allowed_effect_domains=frozenset({'filesystem','local_process'}))
    session=SimpleNamespace(admission_policy=policy,known_capabilities=frozenset(raw['known_capabilities']),
        capability_catalog=raw['capability_catalog'])
    composer=GoalComposer(None,ModelRoleConfig('agent','qwen',model_id='offline'))
    composer.session=session;composer.workspace=tmp_path
    composer.goal_config={'requirements':raw['goal_acceptance']['requirements']}
    composer.requirement_gap_bindings=lambda:deepcopy(raw['task_feedback']['requirement_gap_bindings'])
    return row,context,session,composer


def proposal(value, context, *, version=3):
    return ProjectProposal('replay',context.project_id,version,context.goal,(),tuple(value['edits']),
        reason_summary=value['reason'],**value['decision_audit']['capability_claim'])


def test_real_scc_retry_compiles_without_new_strategy_grant(tmp_path):
    row,c,s,composer=replay_retry(tmp_path)
    assert Draft202012Validator(row['schema']).is_valid(row['decision'])
    before=c.tree.as_dict()
    normalized=composer._normalize_decision(row['decision'],c)
    admitted=admit_proposal(c.tree,3,proposal(normalized,c),known_capabilities=s.known_capabilities,
                            catalog=s.capability_catalog,policy=s.admission_policy)
    assert admitted.valid,admitted.as_dict()
    assert admitted.preview.as_dict()==before
    assert not normalized['decision_audit']['capability_claim']['strategy_capabilities']


@pytest.mark.parametrize('case',['F1','F3','F4'])
def test_real_schema_rejection_explains_operation_and_legal_next_step(case):
    row=historical(case)
    errors=list(Draft202012Validator(row['schema']).iter_errors(row['decision']))
    assert errors
    feedback=composer_module.decision_failure_feedback(row['decision'],row['schema'],'SCHEMA',errors=errors)
    assert feedback['failure_stage']=='SCHEMA'
    assert feedback['violations'] and feedback['next_action_hint']
    assert feedback['direct_retry_allowed'] is False
    for item in feedback['violations']:
        assert item['operation'] and item['node_id'] and item['field_path']
        assert item['allowed_operations']
    if case=='F1':
        assert {v['operation'] for v in feedback['violations']}=={'update_config'}
        assert Draft202012Validator(row['schema']).is_valid({**row['decision'],'edits':[row['decision']['edits'][0]]})
    if case=='F3':assert 'update_config' not in feedback['violations'][0]['allowed_operations']
    if case=='F4':
        assert feedback['violations'][0]['executor_ref']=='local.python-test@1'
        assert 'campaign_action:STOP' not in feedback['allowed_controls']
        assert 'needs_escalation' in feedback['allowed_controls']


def test_catalog_tracks_actual_registry_and_stage_repair_description(tmp_path):
    config=configuration(tmp_path);session,_=build_session(config,tmp_path/'state',Fake())
    session.runner.registry.unregister('local.file@1')
    assert 'local.file@1' not in session.composer.executor_interfaces()
    original=session.composer._prepare_public_schema
    def narrowed():
        original()
        session.composer.decision_schema['properties']['edits']['items']['properties']['operation']['enum'].remove('update_config')
    session.composer._prepare_public_schema=narrowed
    c=AgentDecisionContext(config['project_id'],config['run_id'],config['root_goal'],1,CapabilityTree('g',()),(),{}, {},{})
    prepared=session.composer.prepare_context(c)
    assert 'update_config' not in prepared.task_feedback['action_interface']['allowed_operations']
    assert prepared.task_feedback['repair_interface']['available'] is False


def test_rejection_identity_ignores_prose_but_reconsiders_changed_facts(tmp_path):
    row,c,s,composer=replay_retry(tmp_path)
    value=row['decision'];other=deepcopy(value);other['summary']='different explanation';other['reason']='different prose'
    key=composer_module.rejection_identity(value,c,s.admission_policy.as_dict())
    assert key==composer_module.rejection_identity(other,c,s.admission_policy.as_dict())
    changed=replace(c,execution_results={**c.execution_results,'new_observation':{'status':'FAILED','attempt_id':'new'}})
    assert key!=composer_module.rejection_identity(value,changed,s.admission_policy.as_dict())
    assert key!=composer_module.rejection_identity(value,c,{**s.admission_policy.as_dict(),'budget_state':'BLOCKED'})


def parameter_session(tmp_path):
    from cgkn.executors import ExecutorDescriptor
    from cgkn.orchestration.leaf_contract import build_leaf_contract
    from cgkn.application.goal_driven import digest_file
    config=configuration(tmp_path);s,_=build_session(config,tmp_path/'state',Fake())
    workspace=Path(config['inputs_and_workspace']['workspace']);(workspace/'inputs').mkdir(exist_ok=True)
    for name in ('first','second'):(workspace/'inputs'/f'{name}.txt').write_text(name)
    def compile_config(cfg,node,deps,root):
        cfg=dict(cfg)
        if not isinstance(cfg['scale'],int) or cfg['scale']<1:raise ValueError('scale must be a positive integer')
        source=cfg['source'];target=cfg['destination']
        leaf=build_leaf_contract(goal=cfg['goal'],kind='IMPLEMENTATION',scope=[target],acceptance=['local-artifacts'],
            checker='files',output_identity=node,effect_domains=['filesystem'],executor='fixture.transform@1',
            dependencies=deps,expected_delta='transformed bounded file',read_scope=[source],read_subjects={source:digest_file(root/source)})
        return cfg,leaf
    executor=SimpleNamespace(descriptor=ExecutorDescriptor('fixture.transform@1','local',('*',),effects=('filesystem',)))
    s.runner.registry.register(executor)
    s.composer.application_executors['fixture.transform@1']={'config_fields':['scale','source','destination'],'compile':compile_config}
    context=AgentDecisionContext(config['project_id'],config['run_id'],config['root_goal'],1,CapabilityTree('g',()),(),{}, {},{})
    value={'reason':'bounded transformation','edits':[{'operation':'add_node','node_id':'transform','payload':{'capability_ref':'project.transform@1','depends_on':[],
        'config':{'executor_ref':'fixture.transform@1','goal':'transform input','scale':1,'source':'inputs/first.txt','destination':'result.txt'}}}],
        'decision_audit':{'requirement_refs':['R1'],'capability_claim':{}}}
    compiled=s.composer._normalize_decision(value,context)
    admitted=admit_proposal(context.tree,3,proposal(compiled,context),known_capabilities=s.known_capabilities,catalog=s.capability_catalog,policy=s.admission_policy)
    assert admitted.valid,admitted.as_dict()
    context=replace(context,tree=admitted.preview,known_capabilities=tuple(s.known_capabilities),capability_catalog=s.capability_catalog)
    return s,context


def test_declared_algorithm_parameter_repair_recompiles_same_authority(tmp_path):
    s,c=parameter_session(tmp_path)
    raw={'reason':'observed wrong transform','edits':[{'operation':'update_config','node_id':'transform','payload':{'config':{'scale':2,'goal':'correct transformation'}}}],
         'decision_audit':{'requirement_refs':['R1'],'capability_claim':{}}}
    before=c.tree.by_id['transform'].as_dict()['config']['leaf_contract']
    prepared=s.composer.prepare_context(c)
    wire={**raw,'schema_version':'1.0','summary':'repair','request_run':True,'finish':False,'needs_escalation':False,'escalation_reason':''}
    wire.pop('decision_audit')  # AgentComposer adds the audit schema at dispatch.
    assert Draft202012Validator(s.composer.decision_schema).is_valid(wire)
    compiled=s.composer._normalize_decision(raw,prepared)
    admitted=admit_proposal(c.tree,3,proposal(compiled,c),known_capabilities=s.known_capabilities,catalog=s.capability_catalog,policy=s.admission_policy)
    assert admitted.valid,admitted.as_dict()
    cfg=admitted.preview.by_id['transform'].as_dict()['config']
    assert cfg['scale']==2 and cfg['leaf_contract']['leaf_goal']=='correct transformation'
    assert {k:v for k,v in before.items() if k!='leaf_goal'}=={k:v for k,v in cfg['leaf_contract'].items() if k!='leaf_goal'}


@pytest.mark.parametrize('change',[{'source':'inputs/second.txt'},{'destination':'outside.txt'},{'executor_ref':'local.file@1'},
    {'leaf_contract':{'effect_domains':['external_network']}},{'scale':0},{'unregistered':1}])
def test_parameter_repair_cannot_change_bound_authority(tmp_path,change):
    s,c=parameter_session(tmp_path)
    raw={'reason':'invalid change','edits':[{'operation':'update_config','node_id':'transform','payload':{'config':change}}],
         'decision_audit':{'requirement_refs':['R1'],'capability_claim':{}}}
    before=c.tree.as_dict()
    with pytest.raises(ValueError):s.composer._normalize_decision(raw,c)
    assert c.tree.as_dict()==before


@pytest.mark.parametrize('persistent',[False,True])
def test_pure_retry_reaches_new_attempt_and_independent_root(tmp_path,persistent):
    """Synthetic transient Worker fault; Agent chooses retry from public failure.

    This proves Host wiring, not autonomous reasoning by a real LLM.
    """
    from cgkn.providers import ProviderCompletion
    class Transient(Fake):
        failed=False
        contexts=[]
        actions=[]
        def complete(self,**kw):
            response=super().complete(**kw)
            from cgkn.protocol.adaptive_context import ContextPacker
            value=json.loads(response.text);context=ContextPacker.restore(json.loads(kw['user']))
            if kw['config'].role=='worker' and (persistent or not self.failed):
                self.failed=True
                value.update(actions=[],needs_escalation=True,escalation_reason='fixture transient service unavailable')
            elif kw['config'].role=='agent':
                self.contexts.append(context)
                failed=context['execution_results'].get('make-greeting',{})
                if failed.get('status') in {'FAILED','BLOCKED'} and failed.get('error',{}).get('message')=='fixture transient service unavailable':
                    value.update(edits=[{'operation':'retry_node','node_id':'make-greeting','payload':{}}],
                        reason='Retry current failed execution without changing implementation or authority')
                    value['decision_audit']['capability_claim']={'target_capability_id':'project.greeting@1','strategy_capabilities':[]}
                self.actions.append(value)
            return ProviderCompletion(json.dumps(value),response.model,response.request_id,response.usage,response.attempts)
    config=configuration(tmp_path);client=Transient();session,scope=build_session(config,tmp_path/'run',client)
    result=session.run(project_id=config['project_id'],run_id=config['run_id'],goal=config['root_goal'],planning=scope,finish_when_verified=True)
    if persistent:
        assert result.status=='BLOCKED' and not session.acceptance.view()['complete']
        assert len(client.contexts)<=8 and not (Path(config['inputs_and_workspace']['workspace'])/'answer.txt').exists()
        return
    assert result.status=='GOALS_VERIFIED',result.as_dict()
    retries=[a for a in client.actions if any(e['operation']=='retry_node' for e in a['edits'])]
    assert len(retries)==1 and retries[0]['decision_audit']['capability_claim']['strategy_capabilities']==[]
    state=session.store.load_run(config['project_id'],config['run_id'])
    assert len(state.nodes['make-greeting'].attempts)==2
    authority=session.runner._authority(config['project_id'],config['run_id'])
    receipt=authority.validate_execution_result(session.store.load_result(config['project_id'],config['run_id'],'make-greeting'))
    assert receipt and session.acceptance.view()['complete']
    assert (Path(config['inputs_and_workspace']['workspace'])/'answer.txt').read_text()=='hello'
    (tmp_path/'retry-trace.json').write_text(json.dumps({'contexts':client.contexts,'actions':client.actions,'result':result.as_dict()},indent=2))


@pytest.mark.parametrize('mutation',['unregistered','forged_strategy','foreign_project','old_version','payload_authority','no_goal'])
def test_captured_retry_still_rejects_illegal_claims(tmp_path,mutation):
    row,c,s,composer=replay_retry(tmp_path)
    value=composer._normalize_decision(row['decision'],c)
    p=proposal(value,c)
    if mutation=='unregistered':s.known_capabilities=frozenset()
    elif mutation=='forged_strategy':p=replace(p,strategy_capabilities=('invented@1',))
    elif mutation=='foreign_project':p=replace(p,project_id='foreign')
    elif mutation=='old_version':p=replace(p,base_tree_version=2)
    elif mutation=='payload_authority':p=replace(p,proposed_operations=({'operation':'retry_node','node_id':value['edits'][0]['node_id'],'payload':{'config':{'executor_ref':'other@1'}}},))
    else:p=replace(p,target_gap_id='',exploration_reason='',exploration_measure='',exploration_budget=0)
    result=admit_proposal(c.tree,3,p,known_capabilities=s.known_capabilities,catalog=s.capability_catalog,policy=s.admission_policy)
    assert not result.valid,result.as_dict()


@pytest.mark.parametrize('value',[{'edits':None},{'edits':[None]},{'edits':[{'payload':None}]},{'decision_audit':None}])
def test_malformed_decision_diagnostics_do_not_mask_original_failure(tmp_path,value):
    row,c,s,composer=replay_retry(tmp_path)
    feedback=composer_module.decision_failure_feedback(value,row['schema'],'COMPILE',reason='invalid original response')
    assert feedback['failure_stage']=='COMPILE'
    assert composer_module.rejection_identity(value,c,s.admission_policy.as_dict())['proposal_fingerprint']


def test_registered_variant_uses_normal_add_admission_and_preserves_original(tmp_path):
    s,c=parameter_session(tmp_path)
    before=c.tree.by_id['transform'].as_dict()
    value={'reason':'evaluate a distinct bounded transform','edits':[{'operation':'add_node','node_id':'variant',
        'payload':{'parent_id':'','depends_on':[],'capability_ref':'project.variant@1','config':{
            'executor_ref':'fixture.transform@1','goal':'alternative transform','scale':2,
            'source':'inputs/first.txt','destination':'variant.txt'}}}],
        'decision_audit':{'requirement_refs':['R1'],'capability_claim':{}}}
    prepared=s.composer.prepare_context(c)
    wire={**value,'schema_version':'1.0','summary':'variant','request_run':True,'finish':False,'needs_escalation':False,'escalation_reason':''}
    wire.pop('decision_audit')
    assert Draft202012Validator(s.composer.decision_schema).is_valid(wire)
    compiled=s.composer._normalize_decision(value,prepared)
    result=admit_proposal(c.tree,3,proposal(compiled,c),known_capabilities=s.known_capabilities,catalog=s.capability_catalog,policy=s.admission_policy)
    assert result.valid,result.as_dict()
    assert result.preview.by_id['transform'].as_dict()==before
    assert result.preview.by_id['variant'].config['scale']==2


def test_actual_f4_gateway_rejection_retains_actionable_feedback(tmp_path):
    from cgkn.providers.gateway_client import GatewayCompletionError
    from cgkn.orchestration.admission import AgentDecisionValidationError
    row=historical('F4');_,c,_,_=replay_retry(tmp_path)
    class Recorded:
        def complete(self,**kw):
            error=GatewayCompletionError('schema_validation_failed','captured invalid stop proposal',outcome_unknown=False)
            error.completed_response={'output_text':json.dumps(row['decision']),'model':'offline-recorded','id':'captured-f4','usage':{}}
            raise error
    agent=composer_module.AgentComposer(Recorded(),ModelRoleConfig('agent','qwen',model_id='offline'))
    agent.decision_schema=row['schema']
    with pytest.raises(AgentDecisionValidationError) as caught:agent.decide(c)
    feedback=caught.value.feedback
    assert feedback['failure_stage']=='SCHEMA' and feedback['violations'][0]['operation']=='add_node'
    assert 'needs_escalation' in feedback['allowed_controls']
    assert 'campaign_action:STOP' not in feedback['allowed_controls']
    assert json.loads(feedback['raw_response'])==row['decision']


def test_stop_uses_current_session_control_without_claiming_root_success(tmp_path):
    class StopOnFailure(Fake):
        def complete(self,**kw):
            response=super().complete(**kw);value=json.loads(response.text);context=json.loads(kw['user'])
            if kw['config'].role=='worker':
                value.update(actions=[],expected_outputs=[],needs_escalation=True,escalation_reason='Source unavailable')
            elif context['execution_results'].get('make-greeting',{}).get('status')=='BLOCKED':
                assert 'campaign_action:STOP' in context['task_feedback']['action_interface']['allowed_controls']
                value.update(edits=[],request_run=False,finish=False,campaign_action={'operation':'STOP',
                    'reason':'Current failed source prevents useful work',
                    'evidence_refs':[context['task_feedback']['campaign']['latest_observation_ref']]})
            return replace(response,text=json.dumps(value))
    config=configuration(tmp_path);client=StopOnFailure();session,scope=build_session(config,tmp_path/'run',client)
    result=session.run(project_id=config['project_id'],run_id=config['run_id'],goal=config['root_goal'],planning=scope,
        campaign={'campaign_id':'stop-control','budget_authority_ref':str(tmp_path/'ledger.json')})
    assert result.status=='AGENT_STOP',result.as_dict()
    assert not session.acceptance.view()['complete']
    assert len([c for c in client.calls if c['role']=='agent'])==2
