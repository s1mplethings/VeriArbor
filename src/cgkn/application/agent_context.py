"""Navigation over one authenticated project status. This view has no write authority."""

from collections import defaultdict
import json
from pathlib import Path

from cgkn.artifacts.evidence_identity import identity
from cgkn.orchestration.invalidation import relationship_closure
from cgkn.protocol.adaptive_context import ContextPacker
from veriarbor.model import stable_hash


SCHEMA = 'VeriArborScopedAgentContext@1'


def _goal_prose(text):
    if text and text.endswith('。') and len(text) > 1 and text[-2].isalpha():
        return text[:-1]
    return text


def _ordinary_goal_meaning(row):
    objective = row.get('test_objective')
    return {
        'summary': _goal_prose(row.get('summary')),
        'test_objective': (
            {key: _goal_prose(value) for key, value in objective.items()}
            if objective is not None else None
        ),
    }


def select_scope(tree, plan, selectors, *, archived=(), local=False):
    nodes = {row['id']: row for row in tree['nodes']}
    goals = {row['id']: row for row in (plan or {}).get('goals', [])}
    by_capability, goal_nodes, node_goals = defaultdict(set), defaultdict(set), defaultdict(set)
    children, consumers, dependencies = defaultdict(set), defaultdict(set), defaultdict(set)
    parent_goals, child_goals = defaultdict(set), defaultdict(set)
    for key, row in goals.items():
        goal_nodes[key].update(row.get('task_refs', []))
        parent = row.get('parent_goal_id')
        if parent:
            parent_goals[key].add(parent)
            child_goals[parent].add(key)
    for key, row in nodes.items():
        by_capability[row.get('capability_ref')].add(key)
        parent = row.get('parent_id')
        if parent:
            children[parent].add(key)
        # The compiled tree records Port producers as dependencies. Retain
        # both directions without expanding unrelated inputs of consumers.
        dependencies[key].update(row.get('depends_on', []))
        for producer in dependencies[key]:
            consumers[producer].add(key)
        config = row['config']
        goal = config.get('acceptance_goal_id') or (config.get('requirement_intent') or {}).get('goal_id')
        if goal in goals:
            goal_nodes[goal].add(key)
    for goal, members in goal_nodes.items():
        for member in members:
            node_goals[member].add(goal)

    seeds, selected_goals, goal_roots, selected_capabilities = set(), set(), set(), set()
    for selector in selectors:
        kind, _, key = selector.partition(':')
        if kind == 'node' and (key in nodes or key in archived):
            if key in nodes:
                seeds.add(key)
        elif kind == 'goal' and key in goals:
            goal_roots.add(key)
        elif kind == 'requirement' and key:
            seeds.update(node for node, row in nodes.items() if key in _intent(row))
            selected_goals.update(goal for goal, row in goals.items() if key in row.get('requirement_refs', [])
                                  and row.get('parent_goal_id'))
        elif kind == 'capability' and key:
            selected_capabilities.add(key)
            seeds.update(by_capability[key])
        elif kind == 'archive' and key:
            continue
        else:
            raise ValueError(f'UNKNOWN_CONTEXT_FOCUS: {selector}')

    for root in goal_roots:
        descendants = relationship_closure({root}, child_goals)
        selected_goals |= descendants
        if not any(goal_nodes[goal] & nodes.keys() for goal in descendants):
            requirements = {ref for goal in descendants for ref in goals[goal].get('requirement_refs', [])}
            seeds.update(node for node, row in nodes.items() if requirements.intersection(_intent(row)))
    for goal in selected_goals:
        seeds.update(goal_nodes[goal])
    if local:
        detailed = seeds
        downstream = set().union(*(dependencies[key] | consumers[key] | children[key]
                                   for key in detailed)) - detailed
    else:
        branches = relationship_closure(seeds, children)
        detailed = relationship_closure(branches, dependencies)
        downstream = relationship_closure(detailed, consumers) - detailed
    ancestors = {key: {row['parent_id']} for key, row in nodes.items() if row.get('parent_id')}
    parents = relationship_closure(detailed | downstream, ancestors) - detailed - downstream
    detailed_goals = selected_goals | {goal for node in detailed for goal in node_goals[node]}
    related_goals = detailed_goals | {goal for node in downstream for goal in node_goals[node]}
    goal_ids = relationship_closure(related_goals, parent_goals) | {key for key in goals if not parent_goals[key]}
    return detailed, downstream, parents, detailed_goals, goal_ids, selected_capabilities


def feedback_nodes(selection, selectors):
    return set().union(*selection[:3], (ref.partition(':')[2] for ref in selectors
                                       if ref.startswith(('node:', 'archive:'))))


def _intent(node):
    config = node['config']
    return (config.get('requirement_intent') or {}).get('requirement_refs', config.get('requirement_refs', []))


def related_requirements(tree, plan, selection, selectors):
    detailed, _, _, exact_goals, _, _ = selection
    return ({selector.partition(':')[2] for selector in selectors if selector.startswith('requirement:')}
            | {ref for node in tree['nodes'] if node['id'] in detailed for ref in _intent(node)}
            | {ref for row in (plan or {}).get('goals', []) if row['id'] in exact_goals
               for ref in row.get('requirement_refs', [])})


def _contract(node):
    config = node['config']
    row = {key: value for key, value in node.items() if key != 'config'}
    row['config'] = {key: config[key] for key in (
        'executor_ref', 'goal', 'requirement_refs', 'requirement_bindings', 'requirement_binding_audit',
        'acceptance_goal_id', 'bindings', 'port_bindings', 'output_paths', 'package_identity', 'read_paths',
        'portable_boundary_hashes', 'input_paths') if key in config}
    if 'inputs' in config:
        row['config']['input_payload_identity'] = identity(config['inputs'])
    leaf = config.get('leaf_contract', {})
    row['config']['leaf_contract'] = {key: leaf[key] for key in (
        'schema_version', 'subject', 'read_scope', 'read_subjects', 'target_scope', 'expected_observation',
        'pass_fail_rule', 'effect_domains', 'checker_ref', 'output_identity', 'dependencies') if key in leaf}
    return row


def _summary(node):
    config = node['config']
    return {**{key: value for key, value in node.items() if key != 'config'},
            'config': {key: config[key] for key in ('goal', 'executor_ref', 'acceptance_goal_id',
                                                   'requirement_refs') if key in config}}


def _fields(row, *keys):
    return {key: row[key] for key in keys if key in row}


def _exact_unique(rows):
    result = {}
    for row in rows:
        result.setdefault(identity(row), row)
    return list(result.values())


def _citations(value):
    if isinstance(value, dict):
        if set(value) == {'path', 'sha256'}:
            yield value
        for item in value.values():
            yield from _citations(item)
    elif isinstance(value, list):
        for item in value:
            yield from _citations(item)


def _evidence_sources(state):
    return [state.get(key, {}) for key in
            ('receipts', 'goal_results', 'feedback', 'requirement_observations', 'evidence_refs')]


def brief_agent_context(scoped):
    """Project the existing authenticated scope for everyday navigation."""
    state = scoped['state']
    brief = dict(state)
    brief['project'] = {key: row for key, row in state['project'].items() if key != 'usage'}
    brief['nodes'] = {
        key: {**_summary(node), 'config': _fields(node['config'], 'goal', 'executor_ref', 'acceptance_goal_id',
                                                'requirement_refs', 'bindings', 'port_bindings',
                                                'output_paths', 'package_identity')}
        for key, node in state['nodes'].items()
    }
    requirements = {**state['requirements'], **state['global_requirements']}
    brief['goals'] = {}
    for key, goal in state['goals'].items():
        brief_goal = dict(goal)
        reference_rows = {ref: requirements[ref] for ref in goal.get('requirement_refs', []) if ref in requirements}
        try:
            condition = json.loads(goal.get('acceptance', 'null'))
        except (TypeError, ValueError):
            condition = None
        # Keep a separately authored condition verbatim, including root conditions.
        if reference_rows and condition == reference_rows:
            brief_goal.pop('acceptance', None)
        brief['goals'][key] = brief_goal
    brief['goal_results'] = {}
    for key, row in state['goal_results'].items():
        result = _fields(row, 'id', 'verdict', 'must', 'reason')
        if isinstance(row.get('evidence'), dict):
            result['evidence'] = _fields(row['evidence'], 'attempt_id', 'node_id', 'run_id', 'reason',
                                        'verdict', 'provenance', 'node_commit_receipt_id', 'node_failure_receipt_id')
        brief['goal_results'][key] = result
    brief['receipts'] = {
        key: _fields(row, 'status', 'execution_state', 'attempt_id', 'error', 'receipt_validation_error',
                     'receipt_id', 'origin_run_id', 'ref') for key, row in state['receipts'].items()
    }
    feedback = dict(state['feedback'])
    for section in ('items', 'advisory_experience', 'linked_task_feedback'):
        feedback[section] = [_fields(row, 'node_id', 'identity', 'status', 'error', 'deliverable_verdict',
                                     'business_acceptance', 'capability_scope', 'required_capabilities',
                                     'link', 'advisory', 'receipt_file_ref',
                                     'reason', 'uncertainty', 'failed_observation')
                             for row in feedback.get(section, [])]
    for raw, summary in zip(state['feedback'].get('items', []), feedback['items']):
        progress = raw.get('implementation_progress')
        if isinstance(progress, dict) and progress.get('verdict') not in (None, 'NOT_APPLICABLE'):
            summary['implementation_progress'] = _fields(progress, 'verdict', 'regressions', 'suggested_actions')
    observed = {(row.get('identity'), identity(row.get('advisory'))) for row in feedback['items']
                if row.get('identity') and row.get('advisory')}
    feedback['advisory_experience'] = [
        row for row in feedback['advisory_experience']
        if (row.get('identity'), identity(row.get('advisory'))) not in observed
    ]
    brief['feedback'] = feedback
    brief['component_candidates'] = {
        key: {**_fields(row, 'identity', 'status', 'qualification', 'reason', 'applicability'),
              'block': _fields(row.get('block', {}), 'block_id', 'capability')}
        for key, row in state['component_candidates'].items()
    }
    brief['archived_nodes'] = {
        key: {'history_available': True} for key in state['archived_nodes']
    }
    brief.pop('subject_identities', None)
    brief.pop('executor_interfaces', None)
    brief.pop('declared_invocations', None)
    prior_citations = {identity(ref): ref for ref in _citations(_evidence_sources(state))}
    current_citations = {identity(ref) for ref in _citations(_evidence_sources(brief))}
    brief['evidence_refs'] = [prior_citations[key] for key in sorted(prior_citations.keys() - current_citations)]
    revision = dict(scoped['revision'])
    binding = revision.get('framework_source_binding')
    if binding is not None and 'host_changes' in binding:
        revision['framework_source_binding'] = {key: value for key, value in binding.items()
                                                if key != 'host_changes'}
        revision['framework_source_binding']['host_change_count'] = len(binding['host_changes'])
    return {**scoped, 'detail': 'brief', 'details': 'Repeat the same --focus without --brief for full details.',
            'revision': revision, 'state': brief, 'state_identity': identity(brief)}


def scoped_agent_context(view, selectors, *, selection=None, requirement_refs=None):
    """Keep global constraints and project identities visible while navigating one branch."""
    selectors = sorted(set(selectors))
    plan = view['goal_plan']
    archive = view.get('archived_nodes', {})
    if selection is None:
        selection = select_scope(view['tree'], plan, selectors, archived=archive)
    detailed, consumers, parents, _, goals, capabilities = selection
    nodes = {row['id']: row for row in view['tree']['nodes']}
    known = set(nodes)
    requirements = view['requirements']
    candidates = view['component_candidates']
    skills = view['skill_index']
    available = {row.get('capability_ref') for row in nodes.values()}
    available.update(row['block'].get('capability') for row in candidates)
    available.update(ref for row in skills for ref in row.get('capability_contract_refs', []))
    for selector in selectors:
        kind, _, key = selector.partition(':')
        if (kind == 'requirement' and key not in requirements or kind == 'capability' and key not in available
                or kind == 'archive' and key not in archive):
            raise ValueError(f'UNKNOWN_CONTEXT_FOCUS: {selector}')

    if requirement_refs is None:
        requirement_refs = related_requirements(view['tree'], plan, selection, selectors)
    capabilities = capabilities | {nodes[node].get('capability_ref') for node in detailed & known}
    package_ids = {nodes[node]['config'].get('package_identity') for node in detailed & known}
    displayed = (detailed | consumers | parents) & known
    unknown = {key: audit['unresolved_scope'] for key, node in nodes.items()
               if (audit := node['config'].get('requirement_binding_audit', {})).get('unresolved_scope')
               and (key in displayed or set(node['config'].get('requirement_refs', [])) & requirement_refs)}
    result_nodes = detailed | consumers
    feedback = view['feedback']
    feedback_scope = feedback_nodes((detailed, consumers, parents), selectors)
    feedback_keys = ('items', 'advisory_experience', 'progress_signals')
    scoped_feedback = {key: [row for row in feedback.get(key, [])
                             if row.get('node_id') in feedback_scope or row.get('scope') == 'GLOBAL']
                       for key in feedback_keys}
    links = []
    seen = set()
    for row in feedback.get('linked_task_feedback', []):
        if ContextPacker.matches_audience(row['link'], feedback_scope, requirement_refs):
            key = identity(row)  # Only identical observations for the same audience coalesce.
            if key not in seen:
                seen.add(key)
                links.append(row)
    scoped_feedback['linked_task_feedback'] = links
    scoped_feedback['objective_gaps'] = [row for row in feedback.get('objective_gaps', [])
                                         if row.get('requirement') in requirement_refs
                                         or row.get('requirement_ref') in requirement_refs]
    if feedback.get('link_diagnostics'):
        scoped_feedback['link_diagnostics'] = feedback['link_diagnostics']
    if feedback.get('total_nodes', 0) > len(feedback.get('items', [])):
        scoped_feedback['history_note'] = 'TaskFeedback limits earlier observations. Focus a narrower node or consult linked originals.'

    acceptance = view.get('current_acceptance') or {}
    acceptance_goals = {row['id']: {key: value for key, value in row.items() if key != 'acceptance'}
                        for row in acceptance.get('goals', []) if row['id'] in goals}
    phases = {row['id']: row for row in (plan or {}).get('phases', [])}
    phase_ids = relationship_closure({row['phase_id'] for row in (plan or {}).get('goals', [])
                          if row['id'] in goals and 'phase_id' in row},
                         {key: row.get('depends_on', []) for key, row in phases.items()})
    subjects = {subject for row in acceptance_goals.values() for subject in row.get('subject_refs', [])}
    observations = acceptance.get('requirement_observations', {})
    results = {key: value for key, value in view['node_results'].items() if key in result_nodes}
    global_constraints = {key: row for key, row in requirements.items() if row.get('must')}
    executor_refs = {nodes[node]['config'].get('executor_ref') for node in detailed & known}
    state = {
        'project': {key: view[key] for key in ('goal', 'usage', 'workspace', 'store_root', 'resource_scope',
                                                'intent_constraints', 'project_adoption_base',
                                                'submission_instruction') if key in view},
        'global_requirements': global_constraints,
        'requirements': {key: requirements[key] for key in sorted(requirement_refs & requirements.keys())
                         if key not in global_constraints},
        'nodes': {key: _contract(nodes[key]) for key in sorted(detailed & known)},
        'downstream': {key: _summary(nodes[key]) for key in sorted(consumers & known)},
        'parent_nodes': {key: _summary(nodes[key]) for key in sorted(parents & known)},
        'goals': {row['id']: row for row in (plan or {}).get('goals', []) if row['id'] in goals},
        'phases': {key: row for key, row in phases.items() if key in phase_ids},
        'acceptance': {key: acceptance[key] for key in ('hard_verdict', 'complete', 'evidence_mode', 'progress_basis')
                       if key in acceptance},
        'global_obligations': {key: {field: row[field] for field in ('verdict', 'must') if field in row}
                               for key, row in acceptance.get('obligations', {}).items() if key in global_constraints},
        'goal_results': acceptance_goals,
        'subject_identities': {key: row for key, row in acceptance.get('subject_identities', {}).items() if key in subjects},
        'requirement_observations': {key: observations[key] for key in sorted(requirement_refs & observations.keys())},
        'receipts': results,
        'feedback': scoped_feedback,
        'component_candidates': {row['identity']: row for row in candidates if row['identity'] in package_ids
                                 or row['block'].get('capability') in capabilities},
        'skill_index': [row for row in skills if capabilities.intersection(row.get('capability_contract_refs', []))],
        'executor_interfaces': {key: row for key, row in view['executor_interfaces'].items() if key in executor_refs},
        'declared_invocations': {row['id']: row for row in view.get('declared_invocations', []) if row['id'] in detailed},
        'archived_nodes': {key: row for key, row in archive.items() if key in feedback_scope},
        'dependency_review': {'unresolved_scopes': unknown,
                              'missing_nodes': sorted((detailed | consumers | parents) - known),
                              'review_current': sorted(key for key, row in results.items()
                                                       if row.get('receipt_validation_error')
                                                       or row.get('execution_state') != 'SUCCEEDED'),
                              'undispatched': sorted(result_nodes - results.keys()),
                              'authority': 'Navigation only. Native admission and current acceptance govern revalidation.'},
    }
    revision = {key: view[key] for key in ('config_identity', 'proposal_base', 'project_head', 'project_revision_identity',
                                          'framework_source_binding') if key in view}
    return {'schema': SCHEMA, 'view': 'scoped', 'project_id': view['project_id'], 'run_id': view['run_id'],
            'scope': selectors, 'revision': revision, 'state_identity': identity(state), 'state': state}


def context_delta(current, previous_path):
    """Compare caller-held snapshots. The caller must verify the reconstructed state identity."""
    try:
        previous = json.loads(previous_path.read_text(encoding='utf-8-sig'))
    except FileNotFoundError:
        return {**current, 'fallback': 'BASE_UNAVAILABLE'}
    except (ValueError, OSError):
        return {**current, 'fallback': 'BASE_UNREADABLE'}
    if (not isinstance(previous, dict) or previous.get('detail') != current.get('detail')
            or previous.get('resources') != current.get('resources')
            or any(previous.get(key) != current[key] for key in ('schema', 'view', 'project_id', 'run_id', 'scope'))):
        return {**current, 'fallback': 'BASE_SCOPE_MISMATCH'}
    old = previous.get('state')
    if not isinstance(old, dict) or identity(old) != previous.get('state_identity'):
        return {**current, 'fallback': 'BASE_IDENTITY_MISMATCH'}
    state = current['state']
    # Each section is either a keyed map with independently addressable items,
    # or a bounded ordered set of native records. Replace lists atomically.
    changes = {}
    for key, value in state.items():
        before = old.get(key)
        if key in old and (before == value or identity(before) == identity(value)):
            continue
        if isinstance(value, dict) and isinstance(before, dict):
            changes[key] = {'upsert': {name: row for name, row in value.items()
                                       if name not in before or (before[name] != row
                                                                 and identity(before[name]) != identity(row))},
                            'remove': sorted(before.keys() - value.keys())}
        else:
            changes[key] = {'replace': value}
    return {**{key: value for key, value in current.items() if key != 'state'}, 'view': 'delta',
            'base_identity': previous['state_identity'], 'changes': changes,
            'remove_sections': sorted(old.keys() - state.keys())}


def apply_context_delta(base, update):
    """Verify and reconstruct a new reusable base without contacting the store."""
    if (update.get('view') != 'delta' or base.get('view') != 'scoped'
            or base.get('detail') != update.get('detail')
            or base.get('resources') != update.get('resources')
            or any(base[key] != update[key] for key in ('schema', 'project_id', 'run_id', 'scope'))
            or update['base_identity'] != base['state_identity'] or identity(base['state']) != base['state_identity']):
        raise ValueError('CONTEXT_DELTA_BASE_MISMATCH')
    state = {key: value for key, value in base['state'].items() if key not in update['remove_sections']}
    for key, operation in update['changes'].items():
        if 'replace' in operation:
            state[key] = operation['replace']
        else:
            state[key] = {name: row for name, row in state[key].items() if name not in operation['remove']}
            state[key].update(operation['upsert'])
    if identity(state) != update['state_identity']:
        raise ValueError('CONTEXT_DELTA_TARGET_MISMATCH')
    return {**{key: value for key, value in update.items() if key not in ('base_identity', 'changes', 'remove_sections')},
            'view': 'scoped', 'state': state}


def context_evidence(store, view, reference):
    """Read only exact citations emitted by the current status, within its execution lineage."""
    from cgkn.state import StateStoreError

    relative = Path(reference['path'])
    project, run = view['project_id'], view['run_id']
    lineage = store.execution_lineage(project, run)
    if (relative.is_absolute() or relative.anchor or '..' in relative.parts or len(relative.parts) < 4
            or relative.parts[0] != project or relative.parts[1] not in lineage):
        raise StateStoreError('CONTEXT_EVIDENCE_OUTSIDE_LINEAGE')
    area = relative.parts[2]
    if area not in {'node_results', 'attempts', 'evaluations', 'execution_receipts', 'evidence'}:
        raise StateStoreError('CONTEXT_EVIDENCE_AREA_REJECTED')
    for candidate in _citations(_evidence_sources(view['state'])):
        path = Path(candidate['path'])
        if path.is_absolute():
            if not path.is_relative_to(store.root):
                continue
            path = path.relative_to(store.root)
        if path == relative and candidate['sha256'] == reference['sha256']:
            run_dir = store.run_dir(project, relative.parts[1])
            return store.read_reference_bytes({'path': relative.as_posix(), 'sha256': reference['sha256']},
                                              within=run_dir / area)
    raise StateStoreError('CONTEXT_EVIDENCE_NOT_CITED')


def project_agent_command(args, parser):
    """Default installed entry. Its only writes are local project records."""
    import sys

    from cgkn.state.project_evidence import record_agent_work

    if args.role_observed and not args.role_inbox:
        parser.error('--role-observed requires --role-inbox')
    if args.role_inbox and (args.command != 'status' or not args.focus or args.since or args.evidence or
                            args.brief or args.full or args.compact or args.agent_context or args.view or args.resources):
        parser.error('--role-inbox requires ordinary status with explicit --focus and no other view flags')
    if args.resources and (args.command != 'status' or args.evidence):
        parser.error('--resources requires ordinary status without --evidence')
    if (args.full and (args.focus or args.compact or args.brief)
            or args.view and (args.full or args.compact or args.brief or args.agent_context)
            or args.view == 'research' and not args.focus
            or args.brief and not args.focus or args.focus and args.compact
            or args.since and args.evidence):
        parser.error('select one context detail and at most one of --since and --evidence')
    selecting = args.focus or args.since or args.evidence or args.brief or args.full or args.compact or args.agent_context or args.view
    workspace_evidence = getattr(args, 'workspace_evidence', None)
    if workspace_evidence and (args.command != 'status' or selecting or args.role_inbox or args.resources):
        parser.error('--workspace-evidence requires ordinary status without other view flags')
    if selecting and args.command not in {'status', 'resume', 'report'}:
        parser.error('context flags require status, resume or report')
    if args.record and args.command not in {'record', 'register-skill'}:
        parser.error('--record requires record or register-skill')
    if args.skill and args.command != 'register-skill':
        parser.error('--skill requires register-skill')
    if args.command == 'report' and args.output is None:
        parser.error('report requires --output')
    if args.output and (args.output.exists() or not args.output.parent.is_dir()):
        raise ValueError('--output must be a new file in an existing directory')

    config, workspace, store, run, head, selected, records, initialized = _ordinary_project(
        args.config, args.command)
    project = config['project_id']
    if args.command in {'prepare', 'preflight'}:
        value = {'status': 'READY', 'project_id': project, 'workspace': str(workspace),
                 'provider_dispatched': False}
        print(json.dumps(value, ensure_ascii=False))
        return 0
    elif workspace_evidence:
        from hashlib import file_digest
        from cgkn.state.project_evidence import workspace_resource_path

        value = []
        for name in workspace_evidence:
            with workspace_resource_path(workspace, name).open('rb') as stream:
                value.append({'path': name, 'sha256': file_digest(stream, 'sha256').hexdigest()})
    elif args.role_inbox:
        from .role_inbox import project_role_inbox, role_wake

        inbox = project_role_inbox(records, project_id=project, role=args.role_inbox, targets=args.focus,
                                   workspace=workspace, explicit_read=True)
        observed = json.loads(args.role_observed.read_text(encoding='utf-8-sig')) if args.role_observed else None
        value = {**inbox, 'messages': role_wake(inbox, observed)}
    elif args.command == 'start':
        if not selected and not initialized:
            store.append_project_record(project, 'project-work-initialization',
                                        {'kind': 'PROJECT_WORK_INITIALIZED', 'run_id': run,
                                         'workspace': str(workspace), 'goal': config['root_goal']})
        value = {'status': 'INITIALIZED', 'project_id': project, 'run_id': run, 'provider_dispatched': False}
    elif args.command in {'record', 'register-skill'}:
        source = args.record or args.skill
        if source is None:
            parser.error('record requires --record; register-skill accepts --record or --skill')
        record = json.loads(source.read_text(encoding='utf-8-sig'))
        if args.command == 'register-skill' and (not isinstance(record, dict) or record.get('kind') != 'skill'):
            raise ValueError('register-skill requires a project record with kind skill')
        ref = record_agent_work(store, project, run, workspace, record)
        value = {'status': 'RECORDED', 'reference': ref, 'acceptance_authority': False,
                 'provider_dispatched': False}
    else:
        detail = ('full' if args.full or args.agent_context and not (args.compact or args.focus)
                  else 'focused' if args.view == 'research' else args.view if args.view
                  else 'brief' if args.brief else 'focused' if args.focus else 'overview')
        value = project_work_context(store, config, run, records, focus=args.focus, detail=detail,
                                     formal=selected, head=head, resources=args.resources,
                                     historical_work=args.full)
        if args.since:
            value = context_delta(value, args.since)
        if args.evidence:
            ref = dict(zip(('path', 'sha256'), args.evidence))
            historical_record = args.full and any(
                row['reference'] == ref or ref in row['value']['payload'].get('work', {}).get('evidence_refs', [])
                for row in records)
            if not historical_record and ref not in list(_citations(value['state'])):
                raise ValueError('evidence was not cited in this project context')
            content = store.read_reference_bytes(ref, within=store.root / project)
            if args.output:
                with args.output.open('xb') as target:
                    target.write(content)
            else:
                sys.stdout.buffer.write(content)
            return 0
    if args.output:
        with args.output.open('x', encoding='utf-8') as target:
            json.dump(value, target, ensure_ascii=False)
            target.write('\n')
    else:
        print(json.dumps(value, ensure_ascii=False))
    return 0


def _ordinary_project(config_path, command):
    from cgkn.state import FileRunStore
    from cgkn.state.goal_config import current_goal_config, read_goal_config_file

    config = read_goal_config_file(config_path, audit=False)
    project = config['project_id']
    run = config['run_id']
    if not isinstance(project, str) or not isinstance(run, str):
        raise ValueError('project_id and run_id must be strings')
    FileRunStore._validate_segment(project)
    FileRunStore._validate_segment(run)
    if run == '.project':
        raise ValueError('PROJECT_METADATA_IS_NOT_A_RUN')
    workspace = Path(config['inputs_and_workspace']['workspace']).resolve()
    store_root = Path(config['run_root']).resolve() / 'store'
    if not isinstance(config['root_goal'], str) or not config['root_goal'].strip():
        raise ValueError('root_goal must be nonempty text')
    if not isinstance(config.get('requirements', {}), dict):
        raise ValueError('requirements must be an object')
    if command in {'prepare', 'preflight'}:
        if not workspace.is_dir():
            raise ValueError('workspace must be an existing project directory')
        return config, workspace, None, run, None, None, (), None
    if command == 'start' and workspace.is_dir():
        store_root.mkdir(parents=True, exist_ok=True)
    if not store_root.is_dir():
        raise FileNotFoundError('project store has not started; run start with an existing workspace')
    store = FileRunStore(store_root)
    head = store.project_head(project)
    if head:
        run = head['run_id']
    elif (store.root / project / run).is_dir():
        run = store.active_campaign_run(project, run)
    directory = (store.root / project / run).resolve()
    if not directory.is_relative_to(store.root / project) or directory == store.root / project:
        raise ValueError('project Run outside configured store')
    formal = (directory / 'goal-config.json').is_file()
    selected = current_goal_config(store, directory) if formal else None
    if selected:
        config = selected['config']
        workspace = Path(config['inputs_and_workspace']['workspace']).resolve()
    if not workspace.is_dir():
        raise FileNotFoundError(f'project workspace not found: {workspace}')

    records = (store.project_records(project) if not formal
               or command not in {'start', 'record', 'register-skill'} else [])
    initialized = next((row['value']['payload'] for row in records
                        if row['value']['payload']['kind'] == 'PROJECT_WORK_INITIALIZED'), None)
    if initialized and not formal and (initialized['run_id'], Path(initialized['workspace'])) != (run, workspace):
        raise ValueError('configured Run or workspace differs from this initialized project')
    if command != 'start' and not (formal or initialized):
        raise ValueError('project has not started; run start')
    return config, workspace, store, run, head, selected, records, initialized


def project_decision_context(config_path, *, focus=(), full=False, resources=False, operational=False):
    """Read the current ordinary project view for one new Provider decision."""
    if full and focus:
        raise ValueError('Select --focus or --full')
    config, _, store, run, head, selected, records, _ = _ordinary_project(config_path, 'status')
    if full:
        detail = 'full'
    elif operational:
        detail = 'use' if focus else 'discover'
    else:
        detail = 'focused' if focus else 'overview'
    return project_work_context(store, config, run, records, focus=focus,
                                detail=detail, formal=selected, head=head, resources=resources,
                                decision=not full)


def _project_navigation_node(node):
    """Keep discovery data in ordinary brief views; focused details retain the full record."""
    row = _summary(node)
    if update := node.get('agent_update'):
        row['agent_update'] = _fields(update, 'summary', 'status', 'entrypoint', 'ref')
        if row['config'].get('goal') == update['summary']:
            row['config'].pop('goal')
    return row


def _project_interface(node):
    row = _fields(node, 'id', 'kind', 'parent_id', 'depends_on', 'capability_ref', 'input_ports', 'output_ports')
    row['config'] = _fields(node['config'], 'goal', 'entrypoint', 'executor_ref', 'invocation_id',
                            'component_ref', 'output_paths', 'package_identity')
    if update := node.get('agent_update'):
        row['agent_update'] = _fields(update, 'summary', 'status', 'revision', 'ports', 'entrypoint',
                                      'limits', 'ref', 'evidence_refs', 'acceptance_authority')
    return row


def _project_feedback_summary(row):
    """Keep the current finding and its authority reference at use scope."""
    result = _fields(row, 'id', 'summary', 'goal_refs', 'capability_refs', 'applies_to', 'status',
                     'decision_relevant', 'ref', 'evidence_refs')
    if row.get('decision_relevant') is True:
        if observation := row.get('observation'):
            result['observation'] = _fields(observation, 'kind', 'conditions', 'limitations', 'measurements', 'uncertainty')
        elif row.get('reason'):
            # Legacy critical observations can predate the structured record.
            result['reason'] = row['reason']
    return result


def _resource_context(work, feedback, config, workspace, *, ledger_snapshot):
    """Resolve explicit links through the configured Provider ledger or original runtime artifact."""
    import hashlib

    from cgkn.state.project_evidence import workspace_resource_path

    facts = {}
    for kind, rows in (('work', work), ('feedback', feedback)):
        for key, row in rows.items():
            link = f'{kind}:{key}'
            for reference in row.get('resource_refs', []):
                fact = facts.setdefault(identity(reference), {'reference': reference, 'linked_from': []})
                if link not in fact['linked_from']:
                    fact['linked_from'].append(link)

    provider_facts = [fact for fact in facts.values() if fact['reference']['kind'] == 'provider_call']
    calls = {}
    ledger_status = 'ledger_unavailable'
    if provider_facts and ledger_snapshot is not None:
        ledger_status = 'call_not_found'
        project = config['project_id']
        linked_calls = {(fact['reference']['run_id'], fact['reference']['call_id']) for fact in provider_facts}
        for row in ledger_snapshot['calls']:
            if not isinstance(row, dict) or row.get('case_id') != project:
                continue
            run, call_id = row.get('run_id'), row.get('call_id')
            if isinstance(run, str) and isinstance(call_id, str) and (run, call_id) in linked_calls:
                calls[run, call_id] = row
    for fact in provider_facts:
        ref = fact['reference']
        call = calls.get((ref['run_id'], ref['call_id']))
        if call is None:
            fact['status'] = ledger_status
            continue
        actual = {
            name: (call[name] if type(call.get(name)) is int and call[name] >= 0 else None)
            for name in ('input_tokens', 'output_tokens')
        }
        fact.update(status='available', execution=_fields(call, 'status', 'provider', 'model', 'actual_model',
                    'provider_request_id', 'purpose', 'request_started_at', 'finished_at'),
                    observed={**actual, 'duration_seconds': call.get('duration_seconds'), 'actual_cost': None},
                    reservation=_fields(call, 'reserved_input_tokens', 'reserved_output_tokens'))

    for fact in facts.values():
        ref = fact['reference']
        if ref['kind'] != 'runtime_artifact':
            continue
        try:
            path = workspace_resource_path(workspace, ref['path'])
            if not path.is_file():
                raise FileNotFoundError(path)
            with path.open('rb') as source:
                digest = hashlib.file_digest(source, 'sha256').hexdigest()
        except ValueError:
            fact['status'] = 'outside_workspace'
        except OSError:
            fact['status'] = 'artifact_unavailable'
        else:
            fact['status'] = 'digest_verified' if digest == ref['sha256'] else 'digest_mismatch'
    return facts


def project_work_context(store, config, run, records, *, focus, detail, formal, head,
                         resources=False, decision=False, historical_work=False):
    """Project current structure and recorded facts, without calculating acceptance."""

    from cgkn.providers.budget import TERMINAL_CALL_STATES, _read, configured_ledger_path
    from cgkn.state import StateStoreError
    from cgkn.state.project_evidence import current_project_record, live_implementation_hashes
    from cgkn.state.task_feedback import TaskFeedback
    from veriarbor.skills import SkillRegistry

    project = config['project_id']
    tree = {'nodes': []}
    audit = {}
    run_state = {}
    obligations, certificates, pending = {}, {}, {}
    if formal:
        from cgkn.runtime.node_authority import ExecutionAuthority
        from cgkn.adapters.veriarbor.certificate_adapter import certificates as qualified_certificates
        from cgkn.cli import current_acceptance_view

        audit = store.load_document(project, run, 'goal_acceptance.json', {}) or {}
        run_state = store.load_document(project, run, 'run_state.json', {}) or {}
        if "checker_bindings" in audit or (store.run_dir(project, run) / "NODE_RUNTIME").is_dir():
            authority = ExecutionAuthority(store, project, run)
            with authority.read_snapshot():
                commit = authority.committed_tree()
                if commit:
                    tree = commit['tree']
                active = {}
                failed = set()
                for event in authority.events():
                    key, kind = event['node_id'], event['event_type']
                    if kind == 'NODE_PERMIT_ISSUED':
                        active[key] = event['data']['permit']['permit_id']
                    elif kind in {'NODE_COMMITTED', 'NODE_PERMIT_REVOKED'}:
                        if active.get(key) == event['data'].get('permit_id'):
                            active.pop(key, None)
                    if kind == 'NODE_EXECUTION_FAILED':
                        failed.add(key)
                for key in active:
                    node = authority.node_view(key)
                    if node.get('permit_status') == 'ACTIVE':
                        pending[key] = _fields(node, 'state', 'permit_id')
                for key in sorted(failed):
                    try:
                        result = store.load_result(project, run, key)
                    except StateStoreError:
                        pending.setdefault(key, {'status': 'OUTCOME_UNAVAILABLE'})
                        continue
                    if result.status.value == 'UNKNOWN' or (result.error and result.error.details.get('outcome_unknown')):
                        pending.setdefault(key, {'status': 'UNKNOWN', 'attempt_id': result.attempt_id})
                if "checker_bindings" in audit:
                    accepted = current_acceptance_view(
                        store, {**config, 'run_id': run},
                        Path(config['inputs_and_workspace']['workspace']), authority=authority,
                    ) or {}
                    obligations = accepted.get('obligations', {})
                    certificates = {key: {**cert.as_dict(), 'fingerprint': cert.fingerprint}
                                    for key, cert in qualified_certificates(accepted).items()}
        for key, row in run_state.get('nodes', {}).items():
            if row.get('status') in {'RUNNING', 'UNKNOWN', 'INTERRUPTED_UNKNOWN'}:
                pending.setdefault(key, _fields(row, 'status', 'latest_result_ref'))
    plan = next(reversed(audit.get('plans', [])), {})
    goals = {goal['id']: {**goal} for goal in plan.get('goals', [])}
    if 'root' not in goals:
        goals['root'] = {'id': 'root', 'goal': config['root_goal']}
    nodes = {node['id']: {**node} for node in tree['nodes']}
    work = {kind: {} for kind in ('work', 'feedback', 'goal', 'capability', 'skill')}
    goal_changes = defaultdict(lambda: {'semantic_revisions': 0, 'status_changes': 0})
    preferences = {}
    for record in records:
        payload = record['value']['payload']
        if payload['kind'] == 'PROJECT_WORK':
            row = payload['work']
            group = work[row['kind']]
            previous = group.get(row['id'])
            current = current_project_record(previous or {}, row, record['reference'])
            group[row['id']] = current
            if row['kind'] == 'goal' and previous:
                if (previous.get('parent') != current.get('parent')
                        or _ordinary_goal_meaning(previous) != _ordinary_goal_meaning(current)):
                    goal_changes[row['id']]['semantic_revisions'] += 1
                if previous.get('status', 'open') != current.get('status', 'open'):
                    goal_changes[row['id']]['status_changes'] += 1
        elif payload['kind'] == 'PREFERENCE':
            supersedes = payload.get('supersedes')
            if supersedes:
                preferences.pop(supersedes['sha256'], None)
            ref = record['reference']
            preferences[ref['sha256']] = {**_fields(payload, 'claim', 'answer', 'scope', 'status', 'source_kind'),
                                          'ref': ref}
    for key, row in work['goal'].items():
        goal = goals.get(key, {})
        parent = {'parent_goal_id': row['parent']} if key not in goals and 'parent' in row else {}
        goals[key] = {**goal, 'id': key, **parent,
                      'agent_update': row}
        if detail == 'full':
            goals[key]['ordinary_goal_changes'] = dict(goal_changes[key])
        if 'test_objective' in row:
            current = goals[key]
            current['test_semantics_sha256'] = stable_hash({
                'id': key, 'parent': current.get('parent_goal_id'),
                'requirements': current.get('requirement_refs', []),
                **_ordinary_goal_meaning(row),
            })
    for key, row in work['capability'].items():
        node = nodes.get(key, {'id': key, 'capability_ref': key,
                               'config': {} if decision else {'goal': row['summary']}})
        relations = {} if key in nodes else {'depends_on': row.get('depends_on', []),
                                              'parent_id': row.get('parent', '')}
        nodes[key] = {**node, **relations, 'agent_update': row}
    by_capability, linked_nodes = defaultdict(list), defaultdict(list)
    for key, node in nodes.items():
        by_capability[node['capability_ref']].append(key)
        for goal_id in node.get('agent_update', {}).get('goal_refs', []):
            linked_nodes[goal_id].append(key)
    for goal_id, goal in goals.items():
        linked = linked_nodes[goal_id] + [
            key for ref in goal.get('agent_update', {}).get('capability_refs', [])
            for key in by_capability.get(ref, [ref]) if key in nodes]
        if linked:
            goal['task_refs'] = list(dict.fromkeys([*goal.get('task_refs', []), *linked]))

    archives = run_state.get('archived_nodes', {})
    related_nodes, related_goals = set(nodes), set(goals)
    attention_goals = related_goals
    details = related_nodes
    capabilities = {row['capability_ref'] for row in nodes.values()}
    selected_work = {}
    if focus:
        scopes = []
        work_goals = set()
        for selector in focus:
            kind, _, key = selector.partition(':')
            if kind != 'work':
                scopes.append(selector)
                continue
            if key not in work['work']:
                raise ValueError(f'UNKNOWN_CONTEXT_FOCUS: {selector}')
            row = work['work'][key]
            selected_work[key] = row
            goal_refs = set(row.get('goal_refs', [])) & goals.keys()
            if row.get('capability_refs'):
                work_goals.update(goal_refs)
            else:
                scopes.extend(f'goal:{ref}' for ref in sorted(goal_refs))
            for ref in row.get('capability_refs', []):
                scopes.append(f'capability:{ref}')
                if ref in nodes or ref in archives:
                    scopes.append(f'node:{ref}')
        if not scopes:
            raise ValueError('Work focus has no current goal or capability')
        selection = select_scope({'nodes': list(nodes.values())}, {'goals': list(goals.values())},
                                 scopes, archived=archives, local=True)
        details = selection[0]
        attention_goals = selection[3] - {'root'} if 'goal:root' not in scopes else selection[3]
        related_nodes = feedback_nodes(selection, scopes)
        parents = {key: {row['parent_goal_id']} for key, row in goals.items()
                   if row.get('parent_goal_id') in goals}
        related_goals = selection[4] | relationship_closure(work_goals, parents)
        capabilities = selection[5] | {nodes[key]['capability_ref'] for key in related_nodes if key in nodes}
    caps = capabilities | related_nodes
    show_detail = detail in {'full', 'focused'}
    compact_projection = detail in {'discover', 'use'}
    current_only = detail != 'full'

    def relevant(rows):
        if not focus:
            return rows
        return {key: row for key, row in rows.items() if (
            bool(caps.intersection(set(row.get('capability_refs', [])) | row.get('applies_to', {}).keys()))
            if row.get('capability_refs') or row.get('applies_to')
            else not row.get('goal_refs') or bool(attention_goals.intersection(row['goal_refs']))
            or (row['goal_refs'] == ['root'] and row.get('decision_relevant') is True))}

    source = store.root / project / run
    feedback = (TaskFeedback(store, project, run).recorded_context(related_nodes if focus else None)
                if formal and not current_only else {})
    skills = {row['skill_id'] + '@' + row['version']: row for row in SkillRegistry(source / 'skills').index()
              if row['scope'] == 'PROJECT' and row['project_id'] == project
              and (not focus or caps.intersection(row['capability_contract_refs']))}
    checks, failed_checks = {}, {}
    for row in audit.get('checks', []):
        if row['goal_id'] in related_goals:
            fact = _fields(row, 'verdict', 'run_id', 'attempt_id', 'plan_revision', 'condition_hash')
            checks[row['goal_id']] = fact
            if row['verdict'] in {'FAILED', 'BLOCKED', 'REJECTED', 'DISPROVED'}:
                failed_checks[row['goal_id']] = fact
    historical = {'meaning': 'Historical execution and verdicts, no current acceptance claim',
                  'checks': checks, 'recorded_failures': failed_checks}
    if formal:
        historical.update(configuration_identity=identity(formal), execution_status=run_state.get('status'),
                          acceptance_ref=store.evidence_reference(source / 'goal_acceptance.json')
                          if (source / 'goal_acceptance.json').is_file() else None)
    if formal and (source / 'capability_tree.json').is_file():
        historical['tree_ref'] = store.evidence_reference(source / 'capability_tree.json')
    archived_nodes = {}
    archived_source = source / 'run_state.json'
    work_archive_refs = {ref for row in selected_work.values() for ref in row.get('capability_refs', ())}
    for key, entries in archives.items():
        if not entries or (current_only and key not in work_archive_refs and
                           f'node:{key}' not in focus and f'archive:{key}' not in focus):
            continue
        last = entries[-1]
        archived_nodes[key] = {
            'node': (_contract if show_detail else _summary)(last['node']),
            'execution': _fields(last['execution'], 'status'),
            'graph_revision': last['graph_revision'],
            'evidence_applicability': last['evidence_applicability'],
            'archived_revisions': len(entries),
        }
    if archived_nodes and archived_source.is_file():
        reference = store.evidence_reference(archived_source)
        for row in archived_nodes.values():
            row['ref'] = reference
    def describe_goal(goal):
        if detail == 'full':
            return goal
        if show_detail and goal['id'] in attention_goals:
            return {**goal, **({'task_refs': [key for key in goal['task_refs'] if key in related_nodes]}
                               if 'task_refs' in goal else {})}
        row = _fields(goal, 'id', 'goal', 'parent_goal_id', 'requirement_refs', 'test_semantics_sha256')
        if update := goal.get('agent_update'):
            row['agent_update'] = _fields(update, 'summary', 'status', 'ref')
            if row.get('goal') == update['summary']:
                row.pop('goal')
        return row

    workspace = Path(config['inputs_and_workspace']['workspace']).resolve()
    implementation_states, live_hashes = {}, {}
    for key in related_nodes & nodes.keys() if focus and (show_detail or detail == 'use') else ():
        expected = nodes[key].get('agent_update', {}).get('implementation_identities', {})
        if not expected:
            continue
        actual = live_implementation_hashes(workspace, expected, live_hashes)
        implementation_states[key] = 'digest_verified' if actual == expected else 'implementation_changed'


    def describe_node(key, node):
        if compact_projection:
            if detail == 'use':
                row = _project_interface(node)
            else:
                row = _fields(node, 'id', 'kind', 'parent_id', 'depends_on', 'capability_ref')
                row['config'] = _fields(node['config'], 'goal')
                if update := node.get('agent_update'):
                    row['agent_update'] = _fields(update, 'summary', 'status', 'revision', 'ref')
            if row.get('agent_update', {}).get('summary') == row['config'].get('goal'):
                row['config'].pop('goal', None)
            row['execution_status'] = run_state.get('nodes', {}).get(key, {}).get('status')
            if key in implementation_states:
                row['implementation_state'] = implementation_states[key]
            return row
        if detail in {'overview', 'brief'}:
            row = _project_navigation_node(node)
        elif key in details:
            row = _contract(node)
            row['entry'] = _fields(node['config'], 'entrypoint', 'invocation_id', 'pytest_args', 'component_ref')
        else:
            row = _fields(node, 'id', 'capability_ref', 'kind', 'parent_id', 'input_ports', 'output_ports')
            row['config'] = _fields(node['config'], 'goal', 'executor_ref', 'component_ref',
                                    'entrypoint', 'output_paths', 'package_identity')
        row['execution_status'] = run_state.get('nodes', {}).get(key, {}).get('status')
        if update := node.get('agent_update'):
            if detail == 'full' or (show_detail and key in details):
                row['agent_update'] = {field: value for field, value in update.items()
                                       if field not in {'parent', 'depends_on'}}
            else:
                row['agent_update'] = _fields(update, 'summary', 'status', 'revision', 'ports',
                                              'entrypoint', 'files', 'limits', 'evidence', 'ref',
                                              'implementation_identities', 'evidence_refs', 'acceptance_authority')
            if row['config'].get('goal') == update['summary']:
                row['config'].pop('goal')
            if key in implementation_states:
                row['implementation_state'] = implementation_states[key]
        return row

    visible_work = selected_work or relevant(work['work'])
    if current_only and not selected_work:
        visible_work = {key: row for key, row in visible_work.items() if row.get('status') != 'done'}
    visible_feedback = relevant(work['feedback'])
    if current_only:
        revisions = {key: row.get('revision') for key, row in work['capability'].items()
                     if row.get('status') != 'retired' and implementation_states.get(key) != 'implementation_changed'}
        if not focus:
            active_caps = {ref for row in visible_work.values() for ref in row.get('capability_refs', [])}
            active_goals = {ref for row in visible_work.values() for ref in row.get('goal_refs', [])} - {'root'}
            visible_feedback = {key: row for key, row in visible_feedback.items()
                                if row.get('decision_relevant') or
                                (active_caps.intersection(set(row.get('capability_refs', [])) | row.get('applies_to', {}).keys())
                                 if row.get('capability_refs') or row.get('applies_to')
                                 else not row.get('goal_refs') or active_goals.intersection(row['goal_refs']))}
        visible_feedback = {key: row for key, row in visible_feedback.items()
                            if (row.get('status') != 'done' or row.get('decision_relevant') is True) and all(
                                revisions.get(cap) == rev for cap, rev in row.get('applies_to', {}).items())}
    # Read each established ledger once. An ordinary config cannot introduce
    # an arbitrary ledger by naming a path in its JSON.
    formal_ledger = Path(config.get('budget_ledger', source.parents[2] / 'provider-budget.json')) if formal else None
    ledgers = {}
    for path in {formal_ledger, configured_ledger_path()} - {None}:
        if not path.is_file():
            continue
        try:
            ledgers[path] = _read(path, {})
        except RuntimeError:
            pending['provider:ledger'] = {'status': 'ledger_unreadable'}
    for ledger_snapshot in ledgers.values():
        for row in ledger_snapshot['calls']:
            if not isinstance(row, dict) or row.get('case_id') != project:
                continue
            if (row.get('status') not in TERMINAL_CALL_STATES or row.get('status') == 'INTERRUPTED_UNKNOWN'
                    or row.get('submission_outcome_unknown')):
                pending[f"provider:{row.get('run_id')}:{row.get('call_id')}"] = _fields(
                    row, 'status', 'run_id', 'call_id')
    resource_context = {}
    if resources:
        resource_feedback = {key: row for key, row in visible_feedback.items()
                             if not focus or row.get('goal_refs') or row.get('capability_refs')}
        resource_context = _resource_context(visible_work, resource_feedback, config, workspace,
                                             ledger_snapshot=ledgers.get(formal_ledger))

    def without_resource_refs(rows):
        return {key: {name: value for name, value in row.items() if name != 'resource_refs'}
                for key, row in rows.items()}

    state = {
        'project': {'goal': config['root_goal'], 'workspace': config['inputs_and_workspace']['workspace'],
                    'constraints': config.get('resource_and_effect_limits', {}),
                    'head': head['ref'] if head else None},
        'requirements': config.get('requirements', {}),
        **({'obligations': {key: _fields(row, 'verdict', 'goal_id', 'reason')
                           for key, row in obligations.items()}} if obligations else {}),
        **({'capability_certificates': {key: cert for key, cert in certificates.items() if key in related_goals}}
           if certificates else {}),
        **({'unsettled_execution': pending} if pending else {}),
        'recorded_preferences': preferences,
        'linked_materials': _exact_unique([
            _fields(row, 'path', 'sha256', 'task_refs', 'requirement_refs')
            for row in config.get('context_documents', []) if row.get('feedback_link') and (
                not focus or ContextPacker.matches_audience(
                    row, related_nodes, {key for key, req in config.get('requirements', {}).items()
                                         if req.get('must')}))]),
        'goals': {key: describe_goal(row) for key, row in goals.items() if key in related_goals},
        'nodes': {key: describe_node(key, row) for key, row in nodes.items() if key in related_nodes},
        **({'archived_nodes': archived_nodes} if archived_nodes else {}),
        'recorded_results': (without_resource_refs(visible_work) if historical_work else {
            key: _fields(row, 'id', 'kind', 'goal_refs', 'capability_refs', 'status', 'revision', 'ref')
            for key, row in visible_work.items()
        }),
        'feedback': ({key: _project_feedback_summary(row) for key, row in visible_feedback.items()
                      if row.get('decision_relevant') is True
                      or detail == 'use' and (row.get('status') in {'open', 'in_progress', 'blocked'}
                                              or row.get('applies_to'))}
                     if compact_projection else without_resource_refs(visible_feedback)),
        **({'resources': resource_context} if resources else {}),
        'historical_feedback': feedback,
        'skills': {**skills, **{key: (_fields(row, 'id', 'summary', 'status', 'entrypoint', 'revision', 'ref')
                                     if current_only else row) for key, row in relevant(work['skill']).items()}},
        'historical_audit': historical,
    }
    if compact_projection and focus:
        state['discovery'] = {'available_outside_focus': len(nodes.keys() - related_nodes),
                              'command': 'veriarbor status --config <config> --view discover',
                              'additional_feedback': len(visible_feedback) - len(state['feedback']),
                              'details': 'Repeat with --view research and the same focus.'}
    if decision:
        state['project'].pop('workspace')
        root = state['goals'].get('root', {})
        if root.get('goal') == state['project']['goal']:
            root.pop('goal')
        state.pop('historical_feedback')
        state.pop('historical_audit')
        if not any(selector.startswith('archive:') for selector in focus):
            state.pop('archived_nodes', None)
    return {'schema': SCHEMA, 'view': 'scoped', 'mode': 'project_agent', 'project_id': project,
            'run_id': run, 'scope': list(focus), 'detail': detail,
            **({'resources': True} if resources else {}), 'state': state,
            'state_identity': identity(state)}
