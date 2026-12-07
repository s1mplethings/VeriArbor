"""Drive the public VeriArbor CLI through a complete local stock example."""
import argparse
import csv
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

from veriarbor.block import Block
from veriarbor.component_package import pack
from veriarbor.contract import Contract
from veriarbor.effects import EffectContract
from veriarbor.port import Port
from veriarbor.variant import Variant

HERE = Path(__file__).resolve().parent
CORE = HERE.parents[1]


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def save(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding='utf-8')
    return path


def package(name, input_port, output_port, *, implementation=None):
    filename = (implementation or name) + '.py'
    raw = (HERE / filename).read_bytes()
    block = Block(name, f'project.{name}@1', (input_port,), (output_port,),
                  EffectContract(external_effects=('local_process',)),
                  (Variant('v1', ((filename, sha(raw)),)),), 'v1')
    return pack(block, {filename: raw}, entrypoint=filename, dependencies={},
                applicability={}, invocation={'protocol': 'python-json-stdio@1',
                'input_semantics': input_port.contract.semantic,
                'error_semantics': 'Nonzero exit or invalid output rejects the node.'})


def add(node, config, dependencies=()):
    return {'operation': 'add_node', 'node_id': node,
            'payload': {'capability_ref': f'project.{node}@1', 'depends_on': list(dependencies),
                        'config': config}}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--host', type=Path, help=argparse.SUPPRESS)
    parser.add_argument('--output', required=True, type=Path)
    parser.add_argument('--lifecycle', action='store_true', help='verify finite rebind, optional retirement and fresh restore')
    args = parser.parse_args()
    out = args.output.resolve()
    out.mkdir(parents=True)
    workspace = out / 'project'
    workspace.mkdir()
    catalog = workspace / 'catalog.csv'
    catalog.write_bytes(b'bin,quantity\n b2 ,4\nA1,3\n')
    config_file = out / 'approved.json'
    run = out / 'run'
    checker = HERE / 'checker.py'
    config = {
        'project_id': 'stock-example', 'run_id': 'first', 'run_root': str(run),
        'root_goal': 'Provide reusable stock records and a readable list of quantities.',
        'requirements': {
            'R1': {'description': 'Persist exact quantities by canonical bin', 'must': True,
                   'scope': ['stock.json'], 'source': {'path': 'catalog.csv', 'sha256': sha(catalog.read_bytes())},
                   'revision': 1},
            'R2': {'description': 'List each bin and quantity as readable lines', 'must': True,
                   'scope': ['lines.json']},
        },
        'inputs_and_workspace': {'workspace': str(workspace), 'workspace_mode': 'existing', 'inputs': []},
        'completion': {'checker_path': str(checker), 'checker_sha256': sha(checker.read_bytes()),
                       'requirements_argument': '--requirements-json'},
        'resource_and_effect_limits': {'authorization_reference': 'Local example owner, independent checker and no paid calls',
                                       'max_seconds': 60, 'max_planning_decisions': 1, 'max_calls_per_leaf': 1},
    }
    if args.lifecycle:
        for name in ('compatibility_check.py','normalize.py','normalize_alt.py'):
            shutil.copyfile(HERE/name,workspace/name)
        config['component_compatibility_checks']=[{'test_path':'compatibility_check.py',
            'sha256':sha((workspace/'compatibility_check.py').read_bytes()),
            'subjects':['stock.json','alternative-stock.json','normalize.py','normalize_alt.py']}]
    save(config_file, config)
    guard = CORE / 'tools/offline_guard'
    env = {key: value for key, value in os.environ.items() if not key.upper().startswith(
        ('PYTHON', 'CGKN', 'VERIARBOR', 'OPENAI', 'ANTHROPIC', 'HTTP_PROXY', 'HTTPS_PROXY', 'ALL_PROXY')
    )}
    env['CGKN_OFFLINE_GUARD_PATH'] = str(guard)
    entry = [sys.executable, '-I', '-X', 'utf8', '-m', 'veriarbor']
    if args.host:  # Historical comparison only.
        env['PYTHONPATH'] = os.pathsep.join(map(str, (guard, CORE / 'src', args.host)))
        entry = [sys.executable, '-X', 'utf8', str(args.host.resolve() / 'scripts/run_goal_driven.py')]

    def cli(label, command, *extra, expected=0):
        audit = [] if args.host else ['--audit']
        completed = subprocess.run([*entry, command, *audit, '--config', str(config_file), *map(str, extra)],
            cwd=workspace, capture_output=True, encoding='utf-8', env=env)
        if completed.stderr:
            (out / (label + '.stderr')).write_text(completed.stderr, encoding='utf-8')
        value = json.loads(completed.stdout)
        save(out / (label + '.json'), value)
        print(label, completed.returncode, value.get('status', ''), flush=True)
        assert completed.returncode == expected and not value.get('provider_dispatched'), value
        return value

    def submit(label, state, edits, refs, *, plan=None, expected=0):
        proposal = {'summary': label, 'reason': 'Keep the stock records usable by actual consumers',
                    'edits': edits, 'decision_audit': {'requirement_refs': refs,
                    'expected_outcome': 'Independent evidence for the currently authorized requirements'}}
        if plan is not None:
            proposal['goal_plan'] = plan
        packet = save(out / (label + '-packet.json'), {'base': state['proposal_base'], 'proposal': proposal})
        return cli(label, 'resume', '--proposal', packet, '--source', 'Local example Project Agent', expected=expected)

    def status(label):
        return cli(label, 'status', '--agent-context')

    def rows():
        with catalog.open(encoding='utf-8', newline='') as source:
            return list(csv.DictReader(source))

    def check(id, dependencies, goal='root'):
        return add(id, {'executor_ref': 'goal.acceptance@1', 'goal': f'Independently observe {goal}',
                       'acceptance_goal_id': goal}, dependencies)

    def retry(node):
        return {'operation': 'retry_node', 'node_id': node, 'payload': {}}

    stock = Contract.create({'type': 'object', 'additionalProperties': {'type': 'integer'}},
                            'Canonical bin ID to on-hand quantity in units')
    rows_contract = Contract.create({'$schema': 'https://json-schema.org/draft/2020-12/schema',
        'type': 'array', 'items': {'type': 'object',
        'required': ['bin', 'quantity'], 'properties': {'bin': {'type': 'string'}, 'quantity': {'type': 'string'}}}},
        'Unmodified bin and quantity columns from the current catalog CSV')
    lines = Contract.create({'type': 'array', 'items': {'type': 'string'}}, 'Readable bin quantity lines')
    total = Contract.create({'type': 'integer'}, 'Total on-hand units across all bins')
    producer = package('normalize', Port('rows', '1', 'input', rows_contract), Port('stock', '1', 'output', stock))
    reporter = package('report', Port('stock', '1', 'input', stock), Port('lines', '1', 'output', lines))
    consumer = package('total', Port('stock', '1', 'input', stock), Port('total', '1', 'output', total))
    incompatible = package('total', Port('stock', '1', 'input', Contract.create(
        {'type': 'array'}, 'A list of unrelated warehouse records')), Port('total', '1', 'output', total))

    assert cli('01-preflight', 'preflight', '--local')['reasons'] == []
    assert cli('02-start', 'start', '--local')['status'] == 'INITIALIZED'
    initial = status('03-empty')
    assert not initial['tree']['nodes'] and not initial['current_acceptance']['complete']
    plan = initial['goal_plan']
    root = plan['goals'][0]
    plan['goals'].append({**root, 'id': 'stable-stock-records', 'parent_goal_id': root['id'],
                          'requirement_refs': ['R1'], 'subject_refs': ['subject/stock.json'],
                          'acceptance': json.dumps({'R1': initial['requirements']['R1']}, sort_keys=True)})
    assert submit('04-plan', initial, [], ['R1'], plan=plan)['status'] == 'GOAL_PLAN_COMMITTED'
    for label, packet in [('producer', producer), ('reporter', reporter), ('consumer', consumer), ('incompatible', incompatible)]:
        path = save(out / f'package-{label}.json', packet)
        assert cli(f'import-{label}', 'import-component', '--package', path)['qualification'] == 'NEEDS_REVALIDATION'

    def node(name, packet, output_port, refs, *, inputs=None, binding=None):
        output = {'stock': 'stock.json', 'lines': 'lines.json', 'total': 'total.json'}[output_port]
        cfg = {'executor_ref': 'local.component@1', 'goal': f'Produce {output_port}',
               'package_identity': packet['identity'], 'output_paths': {output_port: output},
               'requirement_refs': refs}
        if binding:
            cfg['bindings'] = {'stock': {'node_id': binding, 'port_id': 'stock'}}
        if inputs is not None:
            cfg['inputs'] = inputs
        return add(name, cfg, [binding] if binding else [])

    initial = status('05-ready')
    delivery = submit('06-produce-and-consume', initial, [
        node('normalize', producer, 'stock', ['R1'], inputs={'rows': rows()}),
        node('report', reporter, 'lines', ['R2'], binding='normalize'),
        check('records-check', ['normalize'], 'stable-stock-records'),
        check('root-check', ['report']),
    ], ['R1','R2'])
    assert delivery['status'] == 'GOALS_VERIFIED', delivery
    first = status('07-first')
    produced_receipt = first['node_results']['normalize']['receipt_id']

    config['requirements']['R3'] = {'description': 'Publish total stock across bins', 'must': True,
                                   'scope': ['total.json']}
    config['requirement_extension'] = {'parent_config_identity': first['config_identity'],
                                       'authority_reference': 'Owner approves a second consumer and total criterion'}
    save(config_file, config)
    assert cli('08-extend', 'extend')['phase'] == 'APPLIED'
    extended = status('09-extended')
    denied = submit('10-incompatible-port', extended, [
        node('total', incompatible, 'total', ['R3'], binding='normalize'),
    ], ['R3'], expected=2)
    assert 'incompatible port schema or semantics' in denied['error'], denied
    if args.lifecycle:
        extended = exercise_lifecycle(first, stock, rows_contract, total, rows(),
                                      workspace, cli, status, submit, out)
    extension_goal = next(goal['id'] for goal in extended['goal_plan']['goals']
                          if goal['requirement_refs'] == ['R3'])
    expanded = submit('11-add-consumer', extended, [
        node('total', consumer, 'total', ['R3'], binding='normalize'),
        check('total-check', ['total'], extension_goal),
    ], ['R3'])
    assert expanded['status'] == 'GOALS_VERIFIED'
    assert 'normalize' in expanded['run_summary']['reused_nodes']
    assert 'normalize' not in expanded['run_summary']['actual_executions']
    second = status('12-second')
    assert second['node_results']['normalize']['receipt_id'] == produced_receipt
    if args.lifecycle:
        assert second['current_acceptance']['complete']
        assert 'spare' in second['archived_nodes']
        assert not list(run.rglob('provider_calls'))
        return

    new_source = b'bin,quantity\n b2 ,4\nA1,5\n'
    snapshot = out / 'catalog-v2.csv'
    snapshot.write_bytes(new_source)
    config['requirements']['R1'].update(revision=2, source={'path': 'catalog.csv', 'sha256': sha(new_source)})
    config['context_documents'] = [{'path': 'catalog.csv', 'sha256': sha(new_source), 'required': True,
                                    'mode': 'full', 'roles': ['agent','worker'], 'requirement_refs': ['R1']}]
    config['requirement_revision'] = {'parent_config_identity': second['config_identity'],
                                     'authority_reference': 'Owner approved new inventory snapshot'}
    save(config_file, config)
    assert cli('13-revise', 'revise')['phase'] == 'APPLIED'
    catalog.write_bytes(new_source)
    changed = status('14-revised')
    assert not changed['current_acceptance']['complete']
    repair = {'operation': 'update_config', 'node_id': 'normalize',
              'payload': {'config': {'inputs': {'rows': rows()}}}}
    refreshed = submit('15-current-production', changed, [repair, retry('normalize')], ['R1'])
    assert refreshed['status'] == 'GOALS_VERIFIED'
    latest = status('16-resumed')
    assert latest['current_acceptance']['complete']
    assert latest['node_results']['normalize']['receipt_id'] != produced_receipt
    assert json.loads((workspace / 'total.json').read_text(encoding='utf-8')) == 9
    assert not (run / 'provider-budget.json').exists()
    assert not list(run.rglob('provider_calls'))


def exercise_lifecycle(first, stock, rows_contract, total, rows, workspace, cli, status, submit, out):
    refs = ['R2','R3']
    alternate = package('normalize_alt', Port('rows','1','input',rows_contract), Port('stock','1','output',stock))
    spare = package('spare', Port('stock','1','input',stock), Port('total','1','output',total), implementation='total')
    for label, manifest in [('alternate',alternate),('spare',spare)]:
        path = save(out/f'{label}-package.json',manifest)
        assert cli(f'import-{label}','import-component','--package',path)['qualification']=='NEEDS_REVALIDATION'
    candidate = add('normalize_alt', {'executor_ref':'local.component@1','goal':'Normalize with an independent implementation',
        'package_identity':alternate['identity'],'output_paths':{'stock':'alternative-stock.json'},
        'inputs':{'rows':rows},'optional_strategy':True,'requirement_refs':refs})
    optional = add('spare', {'executor_ref':'local.component@1','goal':'Produce a disposable control total',
        'package_identity':spare['identity'],'output_paths':{'total':'spare-total.json'},
        'bindings':{'stock':{'node_id':'normalize','port_id':'stock'}},
        'optional_strategy':True,'requirement_refs':refs}, ['normalize'])
    produced = submit('10a-produce-candidates', status('10a-base'), [candidate, optional], refs, expected=3)
    assert set(produced['run_summary']['actual_executions'])=={'normalize_alt','spare'}
    observation = add('compatibility', {'executor_ref':'local.python-test@1',
        'goal':'Independently exercise both versions against the declared stock cases',
        'pytest_args':['compatibility_check.py','-q'],'requirement_refs':refs}, ['normalize','normalize_alt'])
    checked = submit('10b-verify-compatibility',status('10b-base'),[observation],refs,expected=3)
    assert checked['run_summary']['actual_executions']==['compatibility']

    def edit(operation, node_id, **payload):
        return {'operation':operation,'node_id':node_id,'payload':payload}

    switch = [
        edit('update_config','report',config={'bindings':{'stock':{'node_id':'normalize_alt','port_id':'stock'}},
                                            'compatibility_node':'compatibility'}),
        edit('remove_dependency','report',dependency='normalize'),
        edit('add_dependency','report',dependency='normalize_alt'),
        edit('add_dependency','report',dependency='compatibility'),
        edit('retry_node','report'),
    ]
    without_proof = [edit('update_config','report',config={'bindings':{
        'stock':{'node_id':'normalize_alt','port_id':'stock'}}}), *switch[1:3], switch[-1]]
    rejected = submit('10c-no-proof',status('10c-before-proof'),without_proof,refs,expected=2)
    assert 'compatib' in json.dumps(rejected).lower()
    migrated = submit('10c-rebind-consumer',status('10c-base'),switch,refs,expected=3)
    assert set(migrated['run_summary']['actual_executions'])=={'report','root-check'}
    current = status('10c-current')
    assert current['node_results']['normalize']['receipt_id']==first['node_results']['normalize']['receipt_id']
    assert current['node_results']['report']['receipt_id']!=first['node_results']['report']['receipt_id']
    assert current['node_results']['records-check']['receipt_id']==first['node_results']['records-check']['receipt_id']
    manifest = next(node['config'] for node in current['tree']['nodes'] if node['id']=='report')
    assert manifest['bindings']['stock']['node_id']=='normalize_alt'
    assert manifest['compatibility_evidence']['producer_receipts']['normalize_alt']==current['node_results']['normalize_alt']['receipt_id']
    old_spare = current['node_results']['spare']

    rejected = submit('10d-retain-consumed',current,[edit('remove_node','normalize_alt')],refs,expected=2)
    assert 'depend' in json.dumps(rejected).lower() or 'consum' in json.dumps(rejected).lower()
    current = status('10d-after-rejection')
    retired = submit('10d-retire-optional', current,[edit('remove_node','spare')],refs,expected=3)
    assert 'spare' not in {node['id'] for node in retired['tree']['nodes']}
    archived = status('10d-current')
    assert archived['archived_nodes']['spare'][-1]['evidence_applicability']=='HISTORICAL_ONLY'
    assert 'spare' not in archived['node_results'] and (workspace/'spare-total.json').is_file()
    restored = submit('10e-restore-by-addition',archived,[optional],refs,expected=3)
    assert restored['run_summary']['actual_executions']==['spare']
    current = status('10e-current')
    assert current['node_results']['spare']['receipt_id']!=old_spare['receipt_id']
    return current


if __name__ == '__main__':
    main()
