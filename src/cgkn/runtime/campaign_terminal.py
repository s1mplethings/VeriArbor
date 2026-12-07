"""Independent mechanical stop check; project value remains an Agent decision."""
import json


def check_agent_stop(store, authority, *, reason, evidence_refs):
    failures = []
    if not isinstance(reason, str) or not reason.strip() or not evidence_refs:
        failures.append('STOP_REASON_AND_EVIDENCE_REQUIRED')
    for reference in evidence_refs:
        try:
            observation = store.read_reference(reference)
            succession = store.succession(authority.project_id, authority.run_id)
            campaign_root = (store.verify_reference(succession['root_goal_ref']).parent if succession else
                             store.run_dir(authority.project_id, authority.run_id) / 'campaign')
            binding = json.loads((campaign_root / 'binding.json').read_text(encoding='utf-8'))
            path = store.verify_reference(reference)
            legal_path = path.parent == campaign_root / 'cycles' and path.name.endswith('-observation.json')
            legal_path = legal_path or path == campaign_root / 'adoption-observation.json'
            if (not legal_path or not observation.get('observation_id')
                    or observation.get('campaign_id') != binding['campaign_id']
                    or observation.get('project_id') != authority.project_id):
                failures.append('STOP_OBSERVATION_REQUIRED')
        except (OSError, ValueError, RuntimeError, TypeError):
            failures.append('STOP_EVIDENCE_INVALID')
    for event in authority.events():
        if event['event_type'] != 'NODE_PERMIT_ISSUED':
            continue
        permit = authority.permit(event['data']['permit']['permit_id'])
        if permit.status == 'ACTIVE':
            failures.append('UNRESOLVED_PERMIT')
        else:
            try:
                authority.assert_resources_closed(permit.permit_id)
            except ValueError:
                failures.append('UNRESOLVED_EFFECT')
    root = store.run_dir(authority.project_id, authority.run_id)
    if (root/'run_state.json').exists():
        state = store.load_run(authority.project_id, authority.run_id)
        if any(row.status in {'RUNNING','UNKNOWN'} for row in state.nodes.values()):
            failures.append('UNRESOLVED_EXECUTION')
    return {'checker_id':'campaign-stop@1', 'status':'FAIL' if failures else 'PASS',
            'failures':failures, 'evidence_refs':evidence_refs,
            'authority':'closed execution and exact observations; no assessment of project value'}
