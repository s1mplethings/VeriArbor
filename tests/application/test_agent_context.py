"""Offline regressions for formal status navigation with an independently declared graph."""

from copy import deepcopy
from hashlib import sha256
import json

import pytest

from cgkn.application.agent_context import (
    apply_context_delta, brief_agent_context, context_delta, context_evidence, scoped_agent_context,
)
from cgkn.state import FileRunStore, StateStoreError


def node(key, *, dependencies=(), parent='', goal=None, requirement='LOCAL'):
    config = {'executor_ref': 'local.component@1', 'goal': 'Produce ' + key,
              'requirement_refs': [requirement], 'leaf_contract': {'read_scope': ['input/' + key]},
              'port_bindings': [{'producer': producer, 'port': 'table@1'} for producer in dependencies],
              'inputs': {'raw_trace': 'data kept outside the navigation view'}}
    if goal:
        config['acceptance_goal_id'] = goal
    return {'id': key, 'capability_ref': 'fixture.' + key + '@1', 'parent_id': parent,
            'depends_on': list(dependencies), 'config': config}


def fixture_context():
    nodes = [node('owner'), node('common'), node('upstream', dependencies=['common']),
             node('focus', parent='owner', goal='near', dependencies=['upstream', 'common']),
             node('consumer', goal='down', dependencies=['focus', 'side-input']),
             node('end', dependencies=['consumer']), node('side-input', requirement='OPTIONAL'),
             node('unrelated', requirement='OPTIONAL')]
    goals = [{'id': 'root', 'acceptance': 'Keep offline and preserve source evidence.', 'requirement_refs': ['HARD']},
             {'id': 'milestone', 'parent_goal_id': 'root', 'acceptance': 'Match reference', 'requirement_refs': ['LOCAL']},
             {'id': 'near', 'parent_goal_id': 'milestone', 'task_refs': ['focus'], 'requirement_refs': ['LOCAL']},
             {'id': 'down', 'parent_goal_id': 'other-parent', 'task_refs': ['consumer'], 'requirement_refs': ['LOCAL']},
             {'id': 'other-parent', 'parent_goal_id': 'root', 'task_refs': [], 'requirement_refs': ['OPTIONAL']},
             {'id': 'other-leaf', 'parent_goal_id': 'other-parent', 'task_refs': ['unrelated'],
              'requirement_refs': ['OPTIONAL']}]
    rows = [{'node_id': key, 'identity': key, 'status': 'FAILED', 'error': 'retained experiment'}
            for key in ('focus', 'unrelated', 'consumer')]
    local = {'node_id': 'prior-run', 'receipt_sha256': '1' * 64, 'link': {'task_refs': ['upstream']},
             'advisory': {'revision': 1, 'candidate_lesson_excerpt': 'source goes before interpretation'}}
    another = {**local, 'receipt_sha256': '2' * 64,
               'advisory': {'revision': 1, 'uncertainty_excerpt': 'counterexample under partial output'}}
    requirements = {'HARD': {'must': True, 'description': 'No egress'},
                    'LOCAL': {'must': False, 'description': 'Match independent oracle'},
                    'OPTIONAL': {'must': False, 'description': 'Optional feature'}}
    return {'project_id': 'fixture', 'run_id': 'current', 'goal': 'Build dataset checking capability',
            'tree': {'nodes': nodes}, 'goal_plan': {'goals': goals, 'phases': []},
            'requirements': requirements, 'config_identity': 'cfg', 'proposal_base': {'tree_version': 1},
            'resource_scope': {'configured': {'allowed_egress': [], 'max_api_calls': 0}},
            'current_acceptance': {'goals': [{**row, 'verdict': 'VERIFIED'} for row in goals],
                                   'hard_verdict': 'INSUFFICIENT_EVIDENCE', 'obligations': {}},
            'node_results': {row['id']: {'attempt_id': 'attempt-0001', 'execution_state': 'SUCCEEDED'} for row in nodes},
            'feedback': {'items': rows, 'linked_task_feedback': [local, local, another,
                          {'node_id': 'unrelated', 'link': {'requirement_refs': ['OPTIONAL']}},
                          {'node_id': 'focus', 'link': {'task_refs': ['unrelated']}},
                          {'node_id': 'risk', 'link': {}, 'advisory': {'recommendation_excerpt': 'Stop egress'}}]},
            'component_candidates': [], 'skill_index': [], 'executor_interfaces': {'local.component@1': {}},
            'declared_invocations': [], 'archived_nodes': {}}


def local(view):
    return scoped_agent_context(view, ['node:focus'])


def write_base(tmp_path, snapshot):
    path = tmp_path / 'previous.json'
    path.write_text(json.dumps(snapshot), encoding='utf-8')
    return path


def test_scope_relationships_and_feedback_audiences():
    view = fixture_context()
    state = local(view)['state']
    assert set(state['nodes']) == {'focus', 'upstream', 'common'}
    assert set(state['downstream']) == {'consumer', 'end'}
    assert set(state['parent_nodes']) == {'owner'}
    assert set(state['goals']) == {'root', 'milestone', 'near', 'down', 'other-parent'}
    assert state['nodes']['focus']['config']['port_bindings'] == [
        {'producer': 'upstream', 'port': 'table@1'}, {'producer': 'common', 'port': 'table@1'}]
    assert 'inputs' not in state['nodes']['focus']['config']
    assert set(state['global_requirements']) == {'HARD'}
    assert state['project']['resource_scope']['configured']['max_api_calls'] == 0
    assert [r['node_id'] for r in state['feedback']['items']] == ['focus', 'consumer']
    assert [r['node_id'] for r in state['feedback']['linked_task_feedback']] == ['prior-run', 'prior-run', 'risk']
    wider = scoped_agent_context(view, ['node:focus', 'node:consumer'])['state']
    assert set(wider['nodes']) == {'focus', 'upstream', 'common', 'consumer', 'side-input'}
    assert set(scoped_agent_context(view, ['goal:other-parent'])['state']['nodes']) == {
        'unrelated', 'consumer', 'side-input', 'focus', 'upstream', 'common'}
    view['goal_plan']['goals'].append({'id': 'unlinked-goal', 'parent_goal_id': 'root',
                                      'requirement_refs': ['OPTIONAL']})
    assert set(scoped_agent_context(view, ['goal:unlinked-goal'])['state']['nodes']) == {'unrelated', 'side-input'}


def test_brief_preserves_risks_and_cited_artifacts_without_full_execution_details(tmp_path):
    source = fixture_context()
    source['tree']['nodes'][3]['config']['requirement_binding_audit'] = {'unresolved_scope': ['search root']}
    source['node_results']['consumer'].update(execution_state='FAILED', receipt_validation_error='stale output')
    store = FileRunStore(tmp_path / 'store')
    path = store.run_dir('fixture', 'current') / 'attempts' / 'consumer' / 'attempt-0001.json'
    path.parent.mkdir(parents=True)
    path.write_bytes(b'{"payload":"exact original"}\n')
    ref = store.evidence_reference(path)
    source['feedback']['items'][0]['implementation_progress'] = {'evidence_refs': [ref], 'raw_log': 'x' * 4096}
    scoped = local(source)
    brief = brief_agent_context(scoped)
    state = brief['state']
    assert brief['scope'] == scoped['scope'] and brief['detail'] == 'brief'
    assert state['global_requirements'] == scoped['state']['global_requirements']
    assert state['project']['resource_scope'] == scoped['state']['project']['resource_scope']
    assert state['dependency_review'] == scoped['state']['dependency_review']
    assert state['goals']['root']['acceptance'] == 'Keep offline and preserve source evidence.'
    assert set(state['downstream']) == {'consumer', 'end'}
    assert state['receipts']['consumer']['receipt_validation_error'] == 'stale output'
    assert state['evidence_refs'] == [ref]
    assert context_evidence(store, brief, ref) == path.read_bytes()
    with pytest.raises(StateStoreError, match='CONTEXT_EVIDENCE_NOT_CITED'):
        context_evidence(store, brief, {**ref, 'sha256': 'f' * 64})
    assert len(json.dumps(brief)) < len(json.dumps(scoped))
    assert context_delta(brief, write_base(tmp_path, scoped))['fallback'] == 'BASE_SCOPE_MISMATCH'
    delta = context_delta(brief, write_base(tmp_path, brief))
    assert delta['changes'] == {}
    assert apply_context_delta(brief, delta) == brief
    with pytest.raises(ValueError, match='CONTEXT_DELTA_BASE_MISMATCH'):
        apply_context_delta(scoped, delta)


def test_unrelated_changes_and_unknown_dependencies():
    view = fixture_context()
    before = local(view)
    view['proposal_base']['tree_version'] += 1
    view['tree']['nodes'].append(node('new-unrelated', requirement='OPTIONAL'))
    view['feedback']['items'].append({'node_id': 'new-unrelated', 'status': 'FAILED', 'log': 'x' * 4096})
    view['archived_nodes']['old-unrelated'] = {'version': 1}
    assert local(view)['state_identity'] == before['state_identity']
    cfg = view['tree']['nodes'][-1]['config']
    cfg['requirement_refs'].append('LOCAL')
    cfg['requirement_binding_audit'] = {'unresolved_scope': ['shared/unknown']}
    assert local(view)['state']['dependency_review']['unresolved_scopes'] == {'new-unrelated': ['shared/unknown']}
    view['tree']['nodes'][1]['depends_on'] = ['focus', 'missing']
    state = local(view)['state']
    assert state['dependency_review']['missing_nodes'] == ['missing']
    assert set(state['nodes']) == {'focus', 'upstream', 'common'}


def test_delta_roundtrip_changes_without_tree_mutation_and_archive(tmp_path):
    view = fixture_context()
    base = deepcopy(local(view))
    path = write_base(tmp_path, base)
    repeat = context_delta(base, path)
    assert repeat['changes'] == {} and apply_context_delta(base, repeat) == base
    view['feedback']['linked_task_feedback'][0]['advisory']['revision'] = 2
    view['node_results']['focus']['receipt_validation_error'] = 'input hash changed'
    view['current_acceptance']['goals'][2]['verdict'] = 'INSUFFICIENT_EVIDENCE'
    assert view['proposal_base']['tree_version'] == 1
    current = local(view)
    update = context_delta(current, path)
    assert 'nodes' not in update['changes']
    assert set(update['changes']) == {'feedback', 'receipts', 'goal_results', 'dependency_review'}
    assert apply_context_delta(base, update) == current

    base = deepcopy(current)
    path = write_base(tmp_path, base)
    view['tree']['nodes'][2]['capability_ref'] = 'fixture.upstream@2'
    view['tree']['nodes'][3]['depends_on'] = ['upstream', 'common', 'new']
    view['tree']['nodes'].append(node('new'))
    view['requirements']['HARD']['description'] = 'Opt into explicit evidence hash guard'
    view['resource_scope']['configured']['max_planning_decisions'] = 10
    view['tree']['nodes'] = [node for node in view['tree']['nodes'] if node['id'] != 'end']
    view['archived_nodes']['end'] = {'version': 2}
    current = local(view)
    update = context_delta(current, path)
    assert set(update['changes']['nodes']['upsert']) == {'upstream', 'focus', 'new'}
    assert update['changes']['downstream']['remove'] == ['end']
    assert apply_context_delta(base, update) == current
    historical = scoped_agent_context(view, ['archive:end'])['state']
    assert historical['archived_nodes'] == {'end': {'version': 2}}

    base = deepcopy(current)
    path = write_base(tmp_path, base)
    view['tree']['nodes'] = [node for node in view['tree']['nodes'] if node['id'] != 'focus']
    view['archived_nodes']['focus'] = {'version': 3}
    current = local(view)
    update = context_delta(current, path)
    assert 'focus' in update['changes']['nodes']['remove']
    assert apply_context_delta(base, update) == current
    untrustworthy = deepcopy(update)
    untrustworthy['changes']['archived_nodes']['upsert']['focus'] = None
    with pytest.raises(ValueError, match='CONTEXT_DELTA_TARGET_MISMATCH'):
        apply_context_delta(base, untrustworthy)


def test_invalid_base_and_explicit_scope_expansion(tmp_path):
    current = local(fixture_context())
    assert context_delta(current, tmp_path / 'missing.json')['fallback'] == 'BASE_UNAVAILABLE'
    different = scoped_agent_context(fixture_context(), ['node:focus', 'node:consumer'])
    assert context_delta(different, write_base(tmp_path, current))['fallback'] == 'BASE_SCOPE_MISMATCH'
    wrong = deepcopy(current)
    wrong['state']['nodes'].clear()
    assert context_delta(current, write_base(tmp_path, wrong))['fallback'] == 'BASE_IDENTITY_MISMATCH'
    path = tmp_path / 'broken.json'
    path.write_text('{ malformed', encoding='utf-8')
    assert context_delta(current, path)['fallback'] == 'BASE_UNREADABLE'
    with pytest.raises(ValueError, match='UNKNOWN_CONTEXT_FOCUS'):
        scoped_agent_context(fixture_context(), ['node:absent'])


def test_raw_reference_checks_original_bytes_and_scope(tmp_path):
    store = FileRunStore(tmp_path)
    path = store.run_dir('fixture', 'current') / 'evidence' / 'evaluation.json'
    path.parent.mkdir(parents=True, exist_ok=True)
    original = b'{"result":"exact"}\r\n'
    path.write_bytes(original)
    ref = store.evidence_reference(path)
    view = fixture_context()
    view['node_results']['focus']['ref'] = ref
    snapshot = local(view)
    assert context_evidence(store, snapshot, ref) == original
    assert ref['sha256'] == sha256(original).hexdigest()
    with pytest.raises(StateStoreError, match='NOT_CITED'):
        context_evidence(store, snapshot, {**ref, 'sha256': 'f' * 64})
    for wrong in ('../outside.json', 'another/current/evidence/x', 'fixture/other/evidence/x'):
        with pytest.raises(StateStoreError, match='OUTSIDE_LINEAGE'):
            context_evidence(store, snapshot, {**ref, 'path': wrong})
    with pytest.raises(StateStoreError, match='AREA_REJECTED'):
        context_evidence(store, snapshot, {**ref, 'path': 'fixture/current/budget/ledger.json'})
    path.write_bytes(original + b' ')
    with pytest.raises(StateStoreError, match='EVIDENCE_CHANGED'):
        context_evidence(store, snapshot, ref)
    path.unlink()
    with pytest.raises(FileNotFoundError):
        context_evidence(store, snapshot, ref)


def test_ordinary_navigation_reuses_current_records_without_repeating_capability_text(tmp_path):
    from cgkn.application.agent_context import project_work_context
    from cgkn.state.project_evidence import record_agent_work

    store = FileRunStore(tmp_path / 'store')
    workspace = tmp_path / 'workspace'
    workspace.mkdir()
    (workspace / 'reader.py').write_text('def read(): return 1\n', encoding='utf-8')
    config = {'project_id': 'fixture', 'root_goal': 'Keep source evidence',
              'inputs_and_workspace': {'workspace': str(workspace)}}
    capability = {'id': 'source-reader', 'kind': 'capability', 'summary': 'Read source evidence',
                  'entrypoint': 'reader.py', 'status': 'ready', 'reason': 'Only for visible input',
                  'files': ['reader.py'], 'goal_refs': ['root']}
    checkpoint = {'id': 'read-next', 'kind': 'work', 'status': 'in_progress',
                  'capability_refs': ['source-reader']}
    import pytest
    with pytest.raises(ValueError, match='Work only links'):
        record_agent_work(store, 'fixture', 'current', workspace, {**checkpoint, 'summary': 'Resume validation'})
    ref = record_agent_work(store, 'fixture', 'current', workspace, capability)
    record_agent_work(store, 'fixture', 'current', workspace, checkpoint)

    def view(detail, focus=()):
        return project_work_context(store, config, 'current', store.project_records('fixture'),
                                    focus=focus, detail=detail, formal=None, head=None)

    base = view('overview')
    assert base['state']['goals']['root']['goal'] == config['root_goal']
    node = base['state']['nodes']['source-reader']
    assert node['config'] == {}
    assert node['agent_update'] == {
        'summary': capability['summary'], 'entrypoint': capability['entrypoint'],
        'status': capability['status'], 'files': capability['files'], 'ref': ref,
        'acceptance_authority': False, 'implementation_identities': node['agent_update']['implementation_identities'],
    }
    assert base['state']['recorded_results']['read-next']['capability_refs'] == ['source-reader']
    focused = view('focused', ['node:source-reader'])
    assert focused['state']['nodes']['source-reader']['implementation_state'] == 'digest_verified'
    assert focused['state']['nodes']['source-reader']['agent_update']['reason'] == capability['reason']
    assert view('full')['state']['nodes']['source-reader']['agent_update']['files'] == capability['files']
    assert b'Only for visible input' in store.read_reference_bytes(ref, within=store.root / 'fixture')

    previous = tmp_path / 'overview.json'
    previous.write_text(json.dumps(base), encoding='utf-8')
    record_agent_work(store, 'fixture', 'current', workspace,
                      {**checkpoint, 'status': 'ready'})
    current = view('overview')
    assert apply_context_delta(base, context_delta(current, previous)) == current


def test_mechanical_views_keep_contract_and_applicable_counterexamples_without_history(tmp_path):
    from hashlib import sha256

    from cgkn.application.agent_context import project_work_context
    from cgkn.state.project_evidence import record_agent_work

    store = FileRunStore(tmp_path / 'store')
    config = {'project_id': 'fixture', 'root_goal': 'Deliver the verified data',
              'inputs_and_workspace': {'workspace': str(tmp_path)},
              'requirements': {'trace': {'must': True}},
              'resource_and_effect_limits': {'max_api_calls': 0}}
    source = tmp_path / 'reader.py'
    source.write_text('results = [1]\n', encoding='utf-8')
    node = {'id': 'reader', 'kind': 'capability', 'summary': 'Read data', 'entrypoint': 'reader.py',
            'status': 'ready', 'revision': 'v1', 'ports': {'read': {'input': 'original'}},
            'limits': ['Use original files only'], 'files': ['reader.py'], 'goal_refs': ['root']}

    def record(row):
        return record_agent_work(store, 'fixture', 'local', tmp_path, row)

    def view(detail, focus=()):
        return project_work_context(store, config, 'local', store.project_records('fixture'),
                                    focus=focus, detail=detail, formal=None, head=None)['state']

    record(node)
    record({'id': 'ready-work', 'kind': 'work', 'capability_refs': ['reader']})
    selectors = ['work:ready-work']
    initial = view('use', selectors)
    for number in range(10):
        record({'id': f'old-run-{number}', 'kind': 'feedback', 'summary': 'Historical same-capability experiment',
                'reason': f'raw experiment {number} ' * 500, 'capability_refs': ['reader']})
    record({'id': 'unrelated', 'kind': 'capability', 'summary': 'Unrelated', 'status': 'ready'})
    assert initial['nodes'] == view('use', selectors)['nodes']
    assert view('use', selectors)['feedback'] == {}
    assert view('use', selectors)['discovery']['additional_feedback'] == 10
    evidence = record({'id': 'bad-source', 'kind': 'feedback', 'summary': 'Reject alternate input',
                       'capability_refs': ['reader'], 'applies_to': {'reader': 'v1'}, 'decision_relevant': True,
                       'observation': {'kind': 'observed', 'conditions': ['Alternate encoding'],
                                       'limitations': ['No ASCII coverage'], 'uncertainty': 'Non-ASCII only',
                                       'evidence': [{'path': 'reader.py', 'sha256': sha256(source.read_bytes()).hexdigest()}]}})
    index = view('discover')
    assert 'unrelated' in index['nodes'] and 'ports' not in index['nodes']['reader']['agent_update']
    use = view('use', selectors)
    reader = use['nodes']['reader']
    assert use['requirements'] == config['requirements'] and use['project']['constraints'] == {'max_api_calls': 0}
    assert reader['implementation_state'] == 'digest_verified'
    assert reader['agent_update']['limits'] == node['limits'] and reader['agent_update']['ports'] == node['ports']
    assert {'files', 'implementation_identities'}.isdisjoint(reader['agent_update'])
    assert use['feedback']['bad-source']['ref'] == evidence
    assert use['feedback']['bad-source']['observation']['uncertainty'] == 'Non-ASCII only'
    assert len(view('focused', selectors)['feedback']) == 11
    source.write_text('changed = True\n', encoding='utf-8')
    assert 'bad-source' not in view('use', selectors)['feedback']
