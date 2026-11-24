#!/usr/bin/env python3
"""Read-only business artifact checker. Never creates a formal Root receipt."""
import argparse
import csv
import hashlib
import io
import json
from pathlib import Path

MONEY = ("goods_cents", "shipping_cents", "total_cents")
THRESHOLDS = {"v1": 3000, "v2": 2000, "v3": 1500}


class InvalidArtifact(ValueError):
    pass


def require(condition, message):
    if not condition:
        raise InvalidArtifact(message)


def unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise InvalidArtifact("duplicate JSON key: " + key)
        result[key] = value
    return result


def invalid_constant(value):
    raise InvalidArtifact("invalid JSON constant: " + value)


def read_json(path):
    try:
        return json.loads(path.read_text(encoding="utf-8"),
                          object_pairs_hook=unique_object,
                          parse_constant=invalid_constant)
    except (ValueError, RecursionError) as exc:
        raise InvalidArtifact("invalid JSON: " + str(exc)) from exc


def read_oracle(raw):
    reader = csv.DictReader(
        io.StringIO(raw.decode("utf-8-sig"), newline=""), strict=True)
    columns = ["order_id", "sku", "quantity", "unit_price_cents"]
    if reader.fieldnames != columns:
        raise ValueError("oracle CSV header violates the declared contract")
    rows, seen = [], set()
    for line, row in enumerate(reader, start=2):
        if set(row) != set(columns) or any(v is None for v in row.values()):
            raise ValueError("oracle CSV row shape invalid at line " + str(line))
        for field in ("order_id", "sku"):
            if not row[field] or row[field] != row[field].strip():
                raise ValueError("oracle identifier is empty or has outer whitespace")
        if row["order_id"] in seen:
            raise ValueError("oracle CSV contains duplicate order_id")
        for field in ("quantity", "unit_price_cents"):
            value = row[field]
            if not value or any(c not in "0123456789" for c in value):
                raise ValueError("oracle CSV contains a non-decimal integer")
            row[field] = int(value)
        if row["quantity"] <= 0:
            raise ValueError("oracle CSV quantity must be positive")
        seen.add(row["order_id"])
        rows.append(row)
    if not rows:
        raise ValueError("oracle CSV has no orders")
    return rows


def expected_summary(rows, revision):
    orders = []
    for row in rows:
        goods = row["quantity"] * row["unit_price_cents"]
        shipping = 0 if goods >= THRESHOLDS[revision] else 1000
        orders.append({
            "order_id": row["order_id"], "goods_cents": goods,
            "shipping_cents": shipping, "total_cents": goods + shipping})
    return {
        "orders": orders,
        "totals": {k: sum(row[k] for row in orders) for k in MONEY},
        "diagnostics": {"input_rows": len(rows), "accepted_rows": len(rows),
                        "rejected_rows": 0}}


def integer_fields(value, keys, label):
    require(isinstance(value, dict) and set(value) == set(keys),
            label + ": incorrect object fields")
    for key in keys:
        require(type(value[key]) is int and value[key] >= 0,
                label + "." + key + ": nonnegative JSON integer required")


def validate_summary(actual, expected):
    require(isinstance(actual, dict)
            and set(actual) == {"orders", "totals", "diagnostics"},
            "summary: exact fields orders, totals, diagnostics required")
    require(isinstance(actual["orders"], list), "orders: array required")
    observed = {}
    for row in actual["orders"]:
        require(isinstance(row, dict) and set(row) == {"order_id", *MONEY},
                "order: incorrect object fields")
        order_id = row["order_id"]
        require(isinstance(order_id, str) and order_id not in observed,
                "order_id: string and uniqueness required")
        integer_fields({k: row[k] for k in MONEY}, MONEY, order_id)
        observed[order_id] = row
    wanted = {row["order_id"]: row for row in expected["orders"]}
    require(set(observed) == set(wanted), "orders: missing or unexpected order_id")
    for order_id in wanted:
        for key in MONEY:
            require(observed[order_id][key] == wanted[order_id][key],
                    f"{order_id}.{key}: expected {wanted[order_id][key]}, "
                    f"observed {observed[order_id][key]}")
    integer_fields(actual["totals"], MONEY, "totals")
    require(actual["totals"] == expected["totals"], "totals: values differ")
    integer_fields(actual["diagnostics"], expected["diagnostics"], "diagnostics")
    require(actual["diagnostics"] == expected["diagnostics"],
            "diagnostics: values differ")


def validate_catalog(actual, expected):
    require(isinstance(actual, dict) and set(actual) == {"skus"},
            "catalog: exact field skus required")
    require(isinstance(actual["skus"], list)
            and all(isinstance(v, str) for v in actual["skus"]),
            "catalog.skus: string array required")
    require(actual["skus"] == expected,
            "catalog.skus: exact unique sorted SKUs required")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("baseline", "input"):
        parser.add_argument("--" + name, type=Path, required=True)
    for name in ("summary", "catalog", "doc-example"):
        parser.add_argument("--" + name, type=Path)
    parser.add_argument("--revision", choices=THRESHOLDS)
    parser.add_argument("--scope", choices=("shipping", "catalog", "all"),
                        default="all")
    args = parser.parse_args()
    if args.scope in ("shipping", "all") and (
            args.summary is None or args.revision is None):
        parser.error("shipping/all scope requires --summary and --revision")
    if args.scope in ("catalog", "all") and args.catalog is None:
        parser.error("catalog/all scope requires --catalog")
    if args.scope == "catalog" and any(
            v is not None for v in (args.summary, args.revision, args.doc_example)):
        parser.error("catalog scope must omit shipping arguments")
    report = {"scope": args.scope, "formal_root_receipt": False, "checks": {}}

    def check(name, action):
        try:
            action()
            report["checks"][name] = {"passed": True}
        except (InvalidArtifact, FileNotFoundError, IsADirectoryError,
                UnicodeError) as exc:
            report["checks"][name] = {"passed": False, "reason": str(exc)}

    try:
        baseline = args.baseline.read_bytes()
        rows = read_oracle(baseline)
        report["baseline_sha256"] = hashlib.sha256(baseline).hexdigest()

        def preserved_input():
            actual = args.input.read_bytes()
            report["input_sha256"] = hashlib.sha256(actual).hexdigest()
            require(actual == baseline, "input bytes differ from frozen baseline")

        check("input_preservation", preserved_input)
        if args.scope in ("shipping", "all"):
            expected = expected_summary(rows, args.revision)
            report["oracle_revision"] = args.revision
            check("summary", lambda: validate_summary(
                read_json(args.summary), expected))
            if args.doc_example is not None:
                check("doc_example", lambda: validate_summary(
                    read_json(args.doc_example), expected))
        if args.scope in ("catalog", "all"):
            check("catalog", lambda: validate_catalog(
                read_json(args.catalog), sorted({row["sku"] for row in rows})))
        passed = all(row["passed"] for row in report["checks"].values())
        report["status"] = "PASS" if passed else "FAIL"
        code = 0 if passed else 1
    except Exception as exc:
        report["status"] = "INSUFFICIENT_EVIDENCE"
        report["error"] = type(exc).__name__ + ": " + str(exc)
        code = 2
    print(json.dumps(report, ensure_ascii=False, sort_keys=True))
    return code


if __name__ == "__main__":
    raise SystemExit(main())
