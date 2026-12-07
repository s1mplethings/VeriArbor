"""Exercise real direct Checkers and receipt retention through the local CLI."""

from hashlib import sha256
import json

import pytest

from cgkn.cli import main


@pytest.mark.parametrize('scoped', [False, True], ids=['legacy-dispatcher', 'direct-checkers'])
def test_new_checker_does_not_replace_independent_receipts(tmp_path, capsys, scoped):
    workspace = tmp_path / 'product'
    workspace.mkdir()
    for token in 'ABC':
        (workspace / f'{token}.txt').write_text('ok', encoding='utf-8')
    shared = tmp_path / 'policy.txt'
    shared.write_text('ok', encoding='utf-8')
    legacy = tmp_path / 'legacy.py'
    def digest(path):
        return sha256(path.read_bytes()).hexdigest()

    def direct(token, dependencies):
        checker = tmp_path / f'{token}.py'
        expected = "pathlib.Path(__file__).with_name('policy.txt').read_text(encoding='utf-8')" if dependencies else "'ok'"
        checker.write_text(
            "import argparse,json,pathlib\n"
            "parser=argparse.ArgumentParser()\n"
            "parser.add_argument('--workspace',type=pathlib.Path,required=True)\n"
            "parser.add_argument('--requirements-json',type=json.loads,required=True)\n"
            "args=parser.parse_args()\n"
            f"assert list(args.requirements_json)==[{token!r}]\n"
            f"data=(args.workspace / '{token}.txt').read_text(encoding='utf-8')\n"
            f"expected={expected}\n"
            f"print(json.dumps({{'requirements':{{{token!r}:data==expected}}}}))\n",
            encoding='utf-8')
        return {'requirement_refs': [token], 'checker_path': checker.name, 'checker_sha256': digest(checker),
                'checker_sources': {path.name: digest(path) for path in dependencies}}

    def requirement(token):
        return {'description': f'Independently verify {token}', 'must': True, 'scope': [f'{token}.txt']}

    direct_a = direct('A', [shared])
    if scoped:
        legacy.write_text("raise AssertionError('scoped checkers must not use this dispatcher')\n", encoding='utf-8')
    else:
        legacy.write_bytes((tmp_path / direct_a['checker_path']).read_bytes())
    config = {'project_id': 'checker-proof', 'run_id': 'first', 'run_root': 'run',
              'root_goal': 'Progressively verify independent product outcomes', 'requirements': {'A':requirement('A')},
              'inputs_and_workspace': {'workspace': 'product', 'workspace_mode': 'existing', 'inputs': []},
              'completion': {'checker_path': legacy.name, 'checker_sha256': digest(legacy),
                             'requirements_argument': '--requirements-json'},
              'resource_and_effect_limits': {'authorization_reference': 'offline test', 'max_api_calls': 0,
                 'allowed_egress': [], 'max_seconds': 120, 'max_planning_decisions': 4, 'max_calls_per_leaf': 2}}
    if scoped:
        config['completion']['scoped_checkers'] = [direct_a]
    else:
        config['completion']['checker_sources'] = direct_a['checker_sources']
    config_path = tmp_path / 'config.json'

    def write(path, value):
        path.write_text(json.dumps(value), encoding='utf-8')

    def call(command, *args, path=config_path, expected=0):
        assert main([command, '--audit', '--config', str(path), *args]) == expected
        return json.loads(capsys.readouterr().out)

    def state():
        return call('status', '--agent-context')

    def goals(snapshot):
        return {row['requirement_refs'][0]: row for row in snapshot['current_acceptance']['goals']}

    def execute(token, snapshot):
        goal_id = goals(snapshot)[token]['id']
        packet = tmp_path/'proposal.json'
        write(packet, {'base':snapshot['proposal_base'], 'proposal':{
            'summary': f'Observe {token}', 'reason': 'Independent read-only Checker',
            'decision_audit': {'requirement_refs':[token], 'expected_outcome': 'Trusted local evidence'},
            'edits':[{'operation':'add_node','node_id':token.lower(),'payload':{
                'capability_ref': f'project.observe-{token.lower()}@1', 'parent_id':'', 'depends_on':[],
                'config':{'executor_ref':'goal.acceptance@1','goal':f'Observe {token}',
                          'acceptance_goal_id':goal_id,'requirement_refs':[token]}}}]}})
        return call('resume','--proposal',str(packet),'--source','offline regression')

    write(config_path, config)
    call('start','--local')
    execute('A', state())
    first=state()
    first_receipt=goals(first)['A']['evidence']['node_commit_receipt_id']
    a_raw=tmp_path/'run/store/checker-proof/first/attempts/a/attempt-0001.json'
    first_hash=digest(a_raw)
    assert first['current_acceptance']['complete']

    config['requirements']['B']=requirement('B')
    if scoped:
        config['completion']['scoped_checkers'].append(direct('B', [shared]))
        legacy.write_text("raise AssertionError('replacement dispatcher also must not run')\n", encoding='utf-8')
    else:
        legacy.write_bytes(legacy.read_bytes() + b'# Dispatcher identity changed\n')
    config['completion']['checker_sha256']=digest(legacy)
    config['requirement_extension']={'parent_config_identity':first['config_identity'],'authority_reference':'add B'}
    extension=tmp_path/'extension.json'
    write(extension,config)
    assert call('extend',path=extension)['phase']=='APPLIED'
    expanded=state()
    if not scoped:
        assert goals(expanded)['A']['verdict']=='INSUFFICIENT_EVIDENCE'
        assert goals(expanded)['B']['verdict']=='INSUFFICIENT_EVIDENCE'
        assert digest(a_raw)==first_hash
        write(tmp_path/'checker-experiment.json', {
            'configuration': 'legacy-dispatcher', 'before': goals(first), 'after_extension': goals(expanded),
            'first_attempt_sha256': first_hash, 'after_extension_attempt_sha256': digest(a_raw),
        })
        return
    assert goals(expanded)['A']['evidence']['node_commit_receipt_id']==first_receipt
    assert expanded['node_results']['a']['receipt_id']==first_receipt
    assert goals(expanded)['B']['verdict']=='INSUFFICIENT_EVIDENCE'
    assert not expanded['current_acceptance']['complete']
    observed=execute('B',expanded)
    assert observed['run_summary']['actual_executions']==['b']
    assert 'a' in observed['run_summary']['reused_nodes']
    assert digest(a_raw)==first_hash

    accepted=state()
    assert accepted['current_acceptance']['complete']
    checker_b=tmp_path/'B.py'
    previous=checker_b.read_bytes()
    checker_b.write_bytes(previous+b'\n')
    changed=state()
    assert goals(changed)['A']['verdict']=='VERIFIED'
    assert goals(changed)['B']['verdict']=='INSUFFICIENT_EVIDENCE'
    checker_b.write_bytes(previous)
    shared.write_text('changed', encoding='utf-8')
    shared_changed=goals(state())
    assert all(row['verdict']=='INSUFFICIENT_EVIDENCE' for row in shared_changed.values())
    shared.write_text('ok', encoding='utf-8')
    (workspace/'B.txt').write_text('changed', encoding='utf-8')
    product_changed=goals(state())
    assert product_changed['A']['verdict']=='VERIFIED'
    assert product_changed['B']['verdict']=='INSUFFICIENT_EVIDENCE'
    (workspace/'B.txt').write_text('ok', encoding='utf-8')

    config['requirement_revision']={'parent_config_identity':accepted['config_identity'],'authority_reference':'revise B'}
    config['requirements']['B']['description']='New business condition for B'
    revision=tmp_path/'revision.json'
    write(revision,config)
    assert call('revise',path=revision)['phase']=='APPLIED'
    revised=state()
    assert goals(revised)['A']['evidence']['node_commit_receipt_id']==first_receipt
    assert goals(revised)['B']['verdict']=='INSUFFICIENT_EVIDENCE'
    config['requirement_revision']['parent_config_identity']=revised['config_identity']
    config['completion']['scoped_checkers']=config['completion']['scoped_checkers'][1:]
    write(revision,config)
    assert call('revise',path=revision)['phase']=='APPLIED'
    removed=state()
    assert goals(removed)['A']['verdict']=='INSUFFICIENT_EVIDENCE'
    assert digest(a_raw)==first_hash
    write(tmp_path/'checker-experiment.json', {
        'configuration': 'direct-checkers', 'before': goals(first), 'after_extension': goals(expanded),
        'actual_executions': observed['run_summary']['actual_executions'], 'reused_nodes': observed['run_summary']['reused_nodes'],
        'accepted': goals(accepted), 'one_checker_changed': goals(changed), 'shared_source_changed': shared_changed,
        'product_subject_changed': product_changed, 'requirement_revised': goals(revised),
        'route_removed': goals(removed), 'first_attempt_sha256': first_hash, 'final_attempt_sha256': digest(a_raw),
    })
