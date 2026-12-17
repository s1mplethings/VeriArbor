"""Project questions owned by signed feedback and answered through preferences."""

import unicodedata

from veriarbor.model import stable_hash


PREFIX = "role-question:"
_DECISIONS = {"goal", "feasibility", "authorization"}
_DETAILS = ("question", "goal_refs", "capability_refs", "status")


def _normalize(value):
    return " ".join(unicodedata.normalize("NFKC", value).casefold().split())


def _visible(value, limit):
    return isinstance(value, str) and bool(value.strip()) and len(value) <= limit


def validate_question(question):
    if question is None:
        return
    if not isinstance(question, dict) or set(question) != {
        "kind", "prompt", "decision_impact", "options", "recommendation",
    }:
        raise ValueError("ROLE_QUESTION_FIELDS_INVALID")
    if (not isinstance(question["kind"], str) or question["kind"] not in _DECISIONS
            or not _visible(question["prompt"], 400)
            or not _visible(question["decision_impact"], 1000)):
        raise ValueError("ROLE_QUESTION_DECISION_REQUIRED")
    options = question["options"]
    if (not isinstance(options, list) or not 2 <= len(options) <= 3
            or not all(isinstance(option, dict) and set(option) == {"label", "consequence"}
                       and _visible(option["label"], 80) and _visible(option["consequence"], 500)
                       for option in options)):
        raise ValueError("ROLE_QUESTION_OPTIONS_INVALID")
    labels = {option["label"] for option in options}
    selected = question["recommendation"]
    if (len({_normalize(label) for label in labels}) != len(options)
            or not isinstance(selected, str) or selected not in labels):
        raise ValueError("ROLE_QUESTION_RECOMMENDATION_INVALID")


def _identity(row):
    question = row["question"]
    return stable_hash({
        "kind": question["kind"],
        "prompt": _normalize(question["prompt"]),
        "decision_impact": _normalize(question["decision_impact"]),
        "options": sorted((_normalize(option["label"]), _normalize(option["consequence"]))
                          for option in question["options"]),
        "goal_refs": sorted(set(row.get("goal_refs", ()))),
        "capability_refs": sorted(set(row.get("capability_refs", ()))),
    })


def project_role_questions(records):
    """Fold only signed public requests and their exact human answer revisions."""
    feedback, answers = {}, {}
    for entry in records:
        event, ref = entry["value"], entry["reference"]
        payload = event["payload"]
        if payload["kind"] == "PREFERENCE" and payload.get("role_question_ref"):
            answers[payload["field_id"]] = {
                "answer": payload["answer"], "source_kind": payload["source_kind"],
                "authority": payload["authority"], "status": payload["status"],
                "ref": ref, "question_ref": payload["role_question_ref"],
            }
        proof = event.get("role_proof")
        if payload["kind"] != "PROJECT_WORK" or not proof or payload["work"]["kind"] != "feedback":
            continue
        work = payload["work"]
        record_id = work["id"]
        previous = feedback.get(record_id, {})
        if "question" not in work and not previous:
            continue
        row = {**previous, **{key: work[key] for key in _DETAILS if key in work}}
        if row.get("question"):
            validate_question(row["question"])
            current_id = PREFIX + _identity(row)
            if current_id != previous.get("field_id") or row["question"] != previous.get("question"):
                row["question_ref"] = ref
            row["field_id"] = current_id
        feedback[record_id] = {**row, "author": proof["role"], "feedback_id": record_id}
    distinct = {}
    for row in feedback.values():
        if not row.get("question") or row.get("status") == "done":
            continue
        field_id = row["field_id"]
        question = distinct.setdefault(field_id, {
            **row["question"], "field_id": field_id, "ref": row["question_ref"], "author": row["author"],
            "goal_refs": row.get("goal_refs", []), "capability_refs": row.get("capability_refs", []),
            "origins": [], "response": answers.get(field_id),
        })
        question["origins"].append({
            "author": row["author"], "feedback_id": row["feedback_id"], "ref": row["question_ref"],
            "recommendation": row["question"]["recommendation"],
        })
    return list(distinct.values())
