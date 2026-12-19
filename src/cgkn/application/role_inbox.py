"""Project public role inboxes and track exact observed revisions."""

from cgkn.state.project_evidence import current_project_record, live_implementation_hashes
from cgkn.state.role_questions import PREFIX, project_role_questions
from veriarbor.model import stable_hash

_ROLES = frozenset({"sunshine", "capability", "worm"})
_TARGET_KINDS = frozenset({"goal", "capability", "work", "feedback", "answer"})
_PUBLIC_FIELDS = ("summary", "status", "reason", "revision", "goal_refs", "capability_refs", "applies_to",
                  "test_objective")
_CAPABILITY_DETAILS = ("ports", "entrypoint", "limits", "depends_on")
_FEEDBACK_DETAILS = ("decision_relevant", "observation", "observation_ref", "observation_summary")
_SCHEMA = "VeriArborRoleObservation@1"


def _valid_target(value):
    if not isinstance(value, str):
        return False
    kind, _, key = value.partition(":")
    return (kind in _TARGET_KINDS or kind == "implementation") and bool(key) and key.strip() == key


def _current_work(records, project_id):
    current = {}
    senders = {}
    for entry in records:
        event = entry["value"]
        if event["project_id"] != project_id:
            raise ValueError("role inbox records belong to another project")
        payload = event["payload"]
        if payload["kind"] != "PROJECT_WORK":
            continue
        row = payload["work"]
        if row["kind"] not in _TARGET_KINDS:
            continue
        key = f"{row['kind']}:{row['id']}"
        current[key] = current_project_record(current.get(key, {}), row, entry["reference"])
        senders[key] = (event.get("role_proof") or {}).get("role")
    return current, senders


def _target_refs(subject, row):
    goals = list(row.get("goal_refs", ()))
    if row.get("parent"):
        goals.append(row["parent"])
    return {
        subject,
        *(f"goal:{key}" for key in goals),
        *(f"capability:{key}" for key in (*row.get("capability_refs", ()), *row.get("applies_to", ()))),
    }


def _work_links(current, selected, kind):
    return {
        f"{kind}:{key}"
        for subject in selected if subject.startswith("work:")
        for key in current.get(subject, {}).get(f"{kind}_refs", ())
    }


def _related_capabilities(current, anchors):
    """Find interfaces one step from an explicitly watched capability or Work."""
    producers = {
        f"capability:{key}"
        for subject in anchors
        for key in current.get(subject, {}).get("depends_on", ())
    }
    consumers = {
        subject for subject, row in current.items()
        if subject.startswith("capability:")
        and any(f"capability:{key}" in anchors for key in row.get("depends_on", ()))
    }
    return anchors | producers | consumers


def project_role_state(current, targets, root_goal, workspace, pending):
    """Describe current Work and interfaces without creating delivery revisions."""
    selected = set(targets)
    work = {subject for subject in selected if subject.startswith("work:")}
    goals = _work_links(current, work, "goal") | {subject for subject in selected if subject.startswith("goal:")}
    capabilities = _work_links(current, work, "capability") | {
        "capability:" + subject.split(":", 1)[1] for subject in selected
        if subject.startswith(("capability:", "implementation:"))
    }
    direct = work | goals | capabilities
    goals.update(
        f"goal:{key}" for subject in capabilities for key in current.get(subject, {}).get("goal_refs", ())
    )
    direct_goals = goals.copy()
    goals.update(
        subject for subject, row in current.items()
        if subject.startswith("goal:") and f"goal:{row.get('parent')}" in direct_goals
    )
    parents = list(goals)
    while parents:
        parent = current.get(parents.pop(), {}).get("parent")
        if parent and (subject := f"goal:{parent}") not in goals:
            goals.add(subject)
            parents.append(subject)
    capabilities.update(
        f"capability:{key}" for subject in goals for key in current.get(subject, {}).get("capability_refs", ())
    )
    capabilities = _related_capabilities(current, capabilities)
    snapshots = {}
    live_cache = {}
    for subject in sorted(work | goals | capabilities):
        if subject not in current:
            continue
        row = current[subject]
        fields = ("summary", "status", "revision", "goal_refs", "capability_refs", "ref", "parent")
        if subject in direct:
            fields = (*_PUBLIC_FIELDS, "ref", "parent", "evidence_refs")
        if subject in capabilities and subject in direct:
            fields = (*fields, *_CAPABILITY_DETAILS)
        snapshots[subject] = {
            field: row[field] for field in fields
            if field in row and row[field] != pending.get(subject, {}).get(field)
        }
        expected = row.get("implementation_identities", {})
        if subject in capabilities and subject in direct and expected and workspace is not None:
            actual = live_implementation_hashes(workspace, expected, live_cache)
            snapshots[subject]["implementation"] = {
                "registered": expected, "current": actual,
                "status": "digest_verified" if expected == actual else "implementation_changed",
            }
    linked = [
        (subject, row) for subject, row in reversed(current.items())
        if subject.startswith("feedback:") and row.get("decision_relevant")
        and subject not in pending and (goals | capabilities) & _target_refs(subject, row)
    ]
    for subject, row in linked[:3]:
        snapshots[subject] = {
            field: row[field] for field in ("ref", "summary", "status", "goal_refs", "capability_refs", "evidence_refs")
            if field in row
        }
    return {"root_requirement": root_goal, "records": {key: row for key, row in snapshots.items() if row}}


def project_role_inbox(records, *, project_id, role, targets, workspace=None, explicit_read=False, projection=None):
    """Project public records and bind directly watched capabilities to their live source bytes."""
    if not project_id or role not in _ROLES:
        raise ValueError("role inbox requires an existing project and supported role")
    targets = tuple(targets)
    if not targets or not all(map(_valid_target, targets)):
        raise ValueError("role inbox requires explicit valid targets")
    selected = set(targets)
    current, senders = _current_work(records, project_id) if projection is None else projection
    work_capabilities = _work_links(current, selected, "capability")
    work_goals = _work_links(current, selected, "goal")
    work_links = work_capabilities | work_goals
    anchors = work_capabilities | {subject for subject in selected if subject.startswith("capability:")}
    related = _related_capabilities(current, anchors)
    messages = {}
    live_cache = {}
    for subject, row in sorted(current.items()):
        refs = _target_refs(subject, row)
        peer_feedback = subject.startswith("feedback:") and senders[subject] and bool(work_links & refs)
        work_goal = subject.startswith("goal:") and bool(work_goals & refs)
        is_capability = subject.startswith("capability:")
        identifier = "implementation:" + subject.split(":", 1)[1]
        watch_implementation = is_capability and identifier in selected
        publish_record = subject in related or bool(selected.intersection(refs)) or peer_feedback or work_goal
        if not publish_record and not watch_implementation:
            continue
        direct_capability = subject in selected and is_capability
        direct_feedback = subject in selected and subject.startswith("feedback:")
        if publish_record and (senders[subject] != role or (explicit_read and direct_feedback)):
            fields = _PUBLIC_FIELDS
            if direct_capability:
                fields = (*fields, *_CAPABILITY_DETAILS)
            elif direct_feedback:
                fields = (*fields, *_FEEDBACK_DETAILS)
            elif subject in related:
                fields = ("summary", "status", "revision", "depends_on")
            message = {field: row[field] for field in fields if field in row}
            messages[subject] = {**message, "ref": row["ref"], "from_role": senders[subject],
                                 "evidence_refs": row.get("evidence_refs", [])}
            if direct_capability and any(field in row for field in _CAPABILITY_DETAILS):
                messages[subject]["detail_ref"] = stable_hash({"record": row["ref"], "view": "capability-detail"})
            elif direct_feedback and any(field in row for field in _FEEDBACK_DETAILS):
                messages[subject]["detail_ref"] = stable_hash({"record": row["ref"], "view": "feedback-detail"})
        expected = row.get("implementation_identities", {})
        if workspace is not None and (direct_capability or watch_implementation) and expected:
            actual = live_implementation_hashes(workspace, expected, live_cache)
            observation = {"expected": expected, "actual": actual,
                           "status": "digest_verified" if expected == actual else "implementation_changed"}
            if direct_capability:
                observation = {"registered_ref": row["ref"], **observation}
            messages[identifier] = {**observation, "from_role": None,
                "ref": {"kind": "implementation_snapshot", "sha256": stable_hash(observation)}}
    for question in project_role_questions(records):
        response = question["response"]
        if response is None:
            continue
        subject = "answer:" + question["field_id"][len(PREFIX):]
        refs = _target_refs(subject, question) | {f"feedback:{origin['feedback_id']}" for origin in question["origins"]}
        if role in {origin["author"] for origin in question["origins"]} or (selected | work_links) & refs:
            messages[subject] = {**response, "summary": question["prompt"], "from_role": None,
                                 "goal_refs": question["goal_refs"], "capability_refs": question["capability_refs"]}
    return {"project_id": project_id, "role": role, "targets": sorted(selected), "messages": messages}


def _previous(inbox, observed):
    if observed is None:
        return {}
    if (observed.get("schema") != _SCHEMA
            or observed.get("project_id") != inbox["project_id"]
            or observed.get("role") != inbox["role"]):
        raise ValueError("role observation does not belong to this project and role")
    return observed["seen"]


def delivery_revision(message):
    """Identify a delivery level without replacing the verified record reference."""
    return message.get("detail_ref", message["ref"])


def role_wake(inbox, observed=None):
    """Return public updates whose exact evidence record has yet to be observed."""
    previous = _previous(inbox, observed)
    detailed = (observed or {}).get("seen_details", {})
    return {
        key: row for key, row in inbox["messages"].items()
        if previous.get(key) != row["ref"] or ("detail_ref" in row and detailed.get(key) != row["detail_ref"])
    }


def role_delivery(inbox, current, records, previous):
    """Deliver changes and direct reads while keeping scoped history discoverable."""
    pending = role_wake(inbox, previous)
    positions = {entry["reference"]["path"]: index for index, entry in enumerate(records)}
    last = len(records) - 1
    receipt = previous or {}
    seen = receipt.get("seen", {})
    cursor = receipt.get("delivery_cursor")
    if cursor is None:
        # Older receipts only recorded explicit acknowledgements. An unknown
        # boundary starts from current history instead of replaying it all.
        cursor = max((positions.get(ref.get("path"), -1) for ref in seen.values()), default=-1)
        if cursor < 0:
            cursor = last
    carry = receipt.get("undelivered_feedback", ())
    history = sorted(
        ((subject, positions.get(row["ref"].get("path"), -1)) for subject, row in pending.items()
         if subject.startswith("feedback:") and subject not in inbox["targets"]),
        key=lambda item: item[1], reverse=True,
    )
    decision_refs = {subject for subject, _ in history if current[subject].get("decision_relevant")}
    featured = [subject for subject, _ in history if subject in decision_refs][:3]
    deferred = {subject for subject, index in history
                if index <= cursor and subject not in carry and subject not in featured}
    return {
        **inbox,
        "messages": {key: row for key, row in pending.items() if key not in deferred},
        "delivery_cursor": last,
        **({"historical_feedback": {"count": len(deferred), "targets": inbox["targets"]}} if deferred else {}),
    }


def role_observation(inbox, *, observed_refs, previous=None, watch=None):
    """Produce a serializable receipt for a caller's explicitly observed subset."""
    pending = role_wake(inbox, previous)
    if any(subject not in pending or pending[subject]["ref"] != reference
           for subject, reference in observed_refs.items()):
        raise ValueError("role may only acknowledge exact pending records from its inbox")
    targets = inbox["targets"] if watch is None else watch
    if not isinstance(targets, (list, tuple)) or not targets or not all(map(_valid_target, targets)):
        raise ValueError("Role must watch valid project targets")
    if pending.keys() - observed_refs.keys():
        targets = (*targets, *inbox["targets"])
    details = {**(previous or {}).get("seen_details", {}), **{
        subject: pending[subject]["detail_ref"] for subject in observed_refs if "detail_ref" in pending[subject]
    }}
    cursor = inbox.get("delivery_cursor")
    return {"schema": _SCHEMA, "project_id": inbox["project_id"], "role": inbox["role"],
            "watch": sorted(set(targets)), "seen": {**_previous(inbox, previous), **observed_refs},
            **({"seen_details": details} if details else {}),
            **({"delivery_cursor": cursor, "undelivered_feedback": sorted(
                key for key in pending.keys() - observed_refs.keys() if key.startswith("feedback:"))}
               if cursor is not None else {})}
