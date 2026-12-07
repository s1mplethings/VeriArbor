"""Prepared, not executed in the slimming round. No Provider/fake Provider.

Engineering-authored declarations test mechanisms, not autonomous decisions.
Run with selected existing graph/port boundary tests listed in the report.
"""
import json
from dataclasses import asdict,replace
from pathlib import Path
import pytest
from cgkn.application.goal_driven import build_session,digest_file,relative_files
from cgkn.application.project_strategy import working_strategy,evolution_request
from cgkn.agent.composer import AgentDecisionContext
from cgkn.orchestration import CapabilityTree,CapabilityNode,compile_tree
from cgkn.orchestration.leaf_contract import build_leaf_contract
from cgkn.executors import FileExecutor
from cgkn.executors.protocol import ExecutorDescriptor
from cgkn.runtime.governed import admit_declared_tree
from veriarbor.port import Port
from veriarbor.contract import Contract

class NoProvider:
    def complete(self,**kwargs):raise AssertionError('this test must never call a Provider')


def project(tmp_path,name,expected):
    root=tmp_path/name;root.mkdir();workspace=root/'workspace';workspace.mkdir()
    checker=root/'checker.py'
    checker.write_text('import argparse,json,pathlib\np=argparse.ArgumentParser();p.add_argument("--workspace");a=p.parse_args()\nv=json.loads((pathlib.Path(a.workspace)/"answer.json").read_text())\nprint(json.dumps({"requirements":{"R1":v=='+repr(expected)+'}}))\n',encoding='utf-8')
    config={'project_id':name,'run_id':'one','root_goal':'Produce project-specific checked output',
        'requirements':{'R1':{'description':'answer.json equals '+str(expected),'must':True,'scope':['answer.json']}},
        'inputs_and_workspace':{'workspace':str(workspace),'inputs':[]},
        'completion':{'checker_path':str(checker),'checker_sha256':digest_file(checker)},
        'resource_and_effect_limits':{'max_calls_per_leaf':2,'max_planning_decisions':8,
            'models':{'planner':{'model':'qwen','model_id':'unused'},'worker':{'model':'qwen','model_id':'unused'}}},
        'work_strategy':{'context_expansions':0,'max_new_nodes_per_decision':8},
        'project_evolution':{'reason':'Need a reusable project calculation','observations':['No implementation yet']}}
    return config,build_session(config,root/'run',NoProvider())[0]


def context(session):
    c=session.composer.goal_config
    return AgentDecisionContext(c['project_id'],c['run_id'],c['root_goal'],1,CapabilityTree(c['root_goal'],()),(),{}, {},{})


def add(name,config,deps=()):
    return {'operation':'add_node','node_id':name,'payload':{'capability_ref':'project.'+name+'@1','depends_on':list(deps),'config':{'optional_strategy':True,**config}}}


class SourceFixture(FileExecutor):
    # An explicitly installed deterministic fixture, not a second production generator.
    descriptor=ExecutorDescriptor('fixture.source@1','file',('*',))


def compile_source(cfg,node,deps,workspace):
    relative_files([cfg['path']])
    leaf=build_leaf_contract(goal=cfg['goal'],kind='IMPLEMENTATION',scope=[cfg['path']],
        acceptance=['local-artifacts'],checker='files',output_identity=node,
        effect_domains=['filesystem'],executor='fixture.source@1',dependencies=deps,expected_delta=cfg['goal'])
    return {**cfg,'action':'write_file'},leaf


def execute_edit(s,tree):
    from cgkn.agent.project_agent import ProjectProposal
    from cgkn.orchestration.admission import capability_goal_link
    c=s.composer.goal_config;a=s.runner._authority(c['project_id'],c['run_id']);current=a.committed_tree()
    base=CapabilityTree.from_dict(current['tree']);operations=[]
    for node in tree.nodes:
        if node.id not in base.by_id:
            operations.append({'operation':'add_node','node_id':node.id,'parent_id':node.parent_id,
                'capability_ref':node.capability_ref,'depends_on':list(node.depends_on),'config':node.as_dict()['config']})
    operations.extend({'operation':'remove_node','node_id':n.id} for n in reversed(base.nodes) if n.id not in tree.by_id)
    # A prepared edit declares the strategies of its operations. Unchanged
    # producers and consumers remain known capabilities of the current tree.
    caps = tuple(dict.fromkeys(operation.get('capability_ref') or base.by_id[operation['node_id']].capability_ref
                              for operation in operations))
    policy = replace(s.admission_policy, incremental_mode=False, max_new_nodes=len(tree.nodes))
    link = capability_goal_link(policy, caps[0])
    assert all(capability_goal_link(policy, cap) == link for cap in caps)
    proposal=ProjectProposal('fixture-edit-'+str(current['tree_version']),c['project_id'],current['tree_version'],tree.goal,(),tuple(operations),
        reason_summary='Explicit candidate switch/archive/restore',target_capability_id=caps[0],strategy_capabilities=caps,
        exploration_reason='Observe actual consumer and history',exploration_budget=1,**link)
    known = set(s.known_capabilities)
    retained = next(node.capability_ref for node in tree.nodes if node.capability_ref not in caps)
    overstated = replace(proposal, proposal_id=proposal.proposal_id + '-overstated', strategy_capabilities=(*caps, retained))
    _, rejected = a.admit(base, current['tree_version'], overstated, known_capabilities=known, catalog={}, policy=policy)
    assert rejected.code == 'STRATEGY_IDENTITY_MISMATCH', rejected
    aid,admitted=a.admit(base,current['tree_version'],proposal,known_capabilities=known,catalog={},policy=policy)
    assert admitted.valid,(admitted.code,admitted.message)
    a.commit_tree(aid)
    return s.runner.run(project_id=c['project_id'],run_id=c['run_id'],tree=tree,dag=compile_tree(tree),resume=True,accept_edits=True)


def test_two_projects_keep_checkers_separate_and_consume_new_component(tmp_path):
    sessions=[]
    for name,factor,expected in [('double',2,12),('triple',3,27)]:
        config,s=project(tmp_path,name,expected);sessions.append(s)
        s.runner.registry.register(SourceFixture(s.composer.workspace))
        s.composer.application_executors['fixture.source@1']={
            'config_fields':['path','content'],'description':'Bounded engineering fixture source', 'compile':compile_source}
        port=lambda n,d:asdict(Port(n,'1',d,Contract.create({'type':'number'},'fixture:count')))
        interface={'input_ports':[port('value','input')],'output_ports':[port('result','output')],
                   'effect_contract':{'external_effects':['local_process']}}
        source='import json,sys\nx=json.load(sys.stdin)["inputs"]["value"]\nprint(json.dumps({"result":x*'+str(factor)+'}))\n'
        base={'executor_ref':'local.component@1','goal':'Scale declared count','implementation_node':'source',
              'entrypoint':'component/main.py','interface':interface}
        edits=[add('source',{'executor_ref':'fixture.source@1','goal':'Create bounded callable',
                    'path':'component/main.py','content':source}),
               add('producer',{**base,'inputs':{'value':3},'output_paths':{'result':'intermediate.json'}},['source']),
               add('consumer',{**base,'bindings':{'value':{'node_id':'producer','port_id':'result'}},
                   'output_paths':{'result':'answer.json'}},['source','producer']),
               add('check',{'executor_ref':'goal.acceptance@1','goal':'Check this project requirement'},['consumer'])]
        prepared=s.composer.prepare_context(context(s))
        assert 'project_evolution' in prepared.task_feedback
        assert 'available_application_executors' not in prepared.task_feedback
        schema=s.composer.decision_schema
        s.composer.prepare_context(context(s));assert s.composer.decision_schema is schema
        normalized=s.composer._normalize_decision({'edits':edits,'decision_audit':{'requirement_refs':['R1']}},context(s))
        tree=CapabilityTree(config['root_goal'],tuple(CapabilityNode(e['node_id'],capability_ref=e['payload']['capability_ref'],
            depends_on=e['payload']['depends_on'],config=e['payload']['config']) for e in normalized['edits']))
        assert not (s.composer.workspace/'component/main.py').exists()
        authority=s.runner._authority(name,'one')
        admit_declared_tree(authority,tree,policy=s.admission_policy,proposal_id='fixture',reason='Bounded deterministic mechanism check')
        result=s.runner.run(project_id=name,run_id='one',tree=tree,dag=compile_tree(tree))
        assert result.status=='SUCCEEDED',result.as_dict()
        assert json.loads((s.composer.workspace/'answer.json').read_text())==expected
        assert s.store.load_result(name,'one','consumer').metadata['node_commit_receipt_id']
        assert s.store.load_result(name,'one','check').outputs['goal_check']['verdict']=='VERIFIED'
        assert s.composer.component_packages.catalog({})
        assert s.skill_matcher is None
        if name=='double':
            # Equivalent new implementation, new immutable identity, new consumer receipts.
            newer=json.loads(json.dumps(edits))
            names={e['node_id']:e['node_id']+'-v2' for e in newer}
            for e in newer:
                e['node_id']=names[e['node_id']]
                payload=e['payload'];payload['capability_ref']='project.'+e['node_id']+'@1'
                payload['depends_on']=[names[n] for n in payload['depends_on']]
                cfg=payload['config']
                if 'implementation_node' in cfg:cfg['implementation_node']=names[cfg['implementation_node']]
                for binding in cfg.get('bindings',{}).values():binding['node_id']=names[binding['node_id']]
                if 'entrypoint' in cfg:cfg['entrypoint']='component-v2/main.py'
                if 'path' in cfg:
                    cfg['path']='component-v2/main.py';cfg['content']=source.replace('x*2','x+x')
                if 'output_paths' in cfg:
                    cfg['output_paths']={k:'v2-'+v for k,v in cfg['output_paths'].items()}
            # Checker v1 is immutable and still checks original answer; verify v2 separately
            # using exact consumer assertions, without claiming a new goal acceptance.
            newer=[e for e in newer if e['node_id']!='check-v2']
            ctx=replace(context(s),tree=tree,decision_number=2)
            compiled=s.composer._normalize_decision({'edits':newer,'decision_audit':{'requirement_refs':['R1']}},ctx)
            new_nodes=tuple(CapabilityNode(e['node_id'],capability_ref=e['payload']['capability_ref'],
                depends_on=e['payload']['depends_on'],config=e['payload']['config']) for e in compiled['edits'])
            expanded=replace(tree,nodes=tree.nodes+new_nodes)
            assert execute_edit(s,expanded).status=='SUCCEEDED'
            assert json.loads((s.composer.workspace/'v2-answer.json').read_text())==expected
            assert s.store.load_result(name,'one','producer-v2').outputs['package_identity']!=s.store.load_result(name,'one','producer').outputs['package_identity']
            # Retain original required goal checker and its branch; retire optional v2 branch.
            assert execute_edit(s,tree).status=='SUCCEEDED'
            history=s.store.load_run(name,'one').archived_nodes
            assert history['consumer-v2'][-1]['evidence_applicability']=='HISTORICAL_ONLY'
            before=s.store.load_result(name,'one','consumer-v2').metadata['node_commit_receipt_id']
            # Model a later missing working copy. Archival retained it and the
            # governed restore must actually recreate the artifact, not certify a no-op write.
            working_copies = ('component-v2/main.py', 'v2-intermediate.json', 'v2-answer.json')
            old_bytes = {path: (s.composer.workspace / path).read_bytes() for path in working_copies}
            for path in working_copies:
                (s.composer.workspace / path).unlink()
            retained_result = s.store.load_result(name, 'one', 'consumer-v2')
            assert authority._validate_historical_execution_result(retained_result).receipt_id == before
            with pytest.raises(ValueError, match='STALE_STRUCTURAL_RECEIPT'):
                authority.validate_receipt(before)
            assert execute_edit(s,expanded).status=='SUCCEEDED'
            assert s.store.load_result(name,'one','consumer-v2').metadata['node_commit_receipt_id']!=before
            assert json.loads((s.composer.workspace/'v2-answer.json').read_text())==expected
            assert all((s.composer.workspace / path).read_bytes() == data for path, data in old_bytes.items())
    assert sessions[0].composer.workspace!=sessions[1].composer.workspace
    assert sessions[0].acceptance.view()['requirements']!=sessions[1].acceptance.view()['requirements']


def test_strategy_and_evolution_do_not_mutate_authorization(tmp_path):
    config,s=project(tmp_path,'bounded',12)
    original=json.loads(json.dumps(config))
    assert evolution_request(config,2) is None
    assert working_strategy({})['context_expansions']==3
    assert working_strategy({'work_strategy':{'context_expansions':7}})['context_expansions']==7
    assert config==original
    with pytest.raises(ValueError):working_strategy({'work_strategy':{'permissions':['all']}})
    with pytest.raises(ValueError):evolution_request({'project_evolution':{'reason':'change','budget':999}},1)
    proposal={'edits':[add('escape',{'executor_ref':'llm.cheap@1','goal':'bad',
        'target_paths':['../checker.py'],'component_roots':[],'read_paths':[]})]}
    with pytest.raises(ValueError):s.composer._normalize_decision(proposal,context(s))


def test_skill_strategy_counts_do_not_replace_receipt_authority(tmp_path):
    from cgkn.adapters.veriarbor.skill_authority import GovernedSkillLifecycle
    from veriarbor.skills import SkillManifest
    lifecycle=GovernedSkillLifecycle(tmp_path/'skills',[],qualification_policy={'minimum_success_count':1})
    assert lifecycle.registry.authority_options['minimum_success_count']==1
    assert lifecycle.registry.authority_options['minimum_context_count']==2
    unproven=SkillManifest('unproven','1','fixture','Declared success only','project',status='VERIFIED')
    with pytest.raises(ValueError,match='SKILL_PROMOTION_REJECT'):
        lifecycle.registry.register(unproven,())
    with pytest.raises(ValueError):GovernedSkillLifecycle(tmp_path/'invalid',[],qualification_policy={'minimum_success_count':0})
