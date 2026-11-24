#!/usr/bin/env python3
"""Checker-only fixtures. No Provider, business implementation or Root receipts."""
import copy
import json
from pathlib import Path
import subprocess
import sys
import tempfile

HERE = Path(__file__).resolve().parent
CHECKER = HERE / "check_result.py"
BASELINE = (HERE / "baselines" / "orders.csv").read_bytes()
EXPECTED = {v: json.loads((HERE / "expected" / (v + ".json")).read_text(
    encoding="utf-8")) for v in ("v1", "v2", "v3", "boundary-v2", "changed-input-v2")}
CATALOG = {"skus": ["SKU-A", "SKU-B"]}
AUTO = object()


def main():
    results = []

    def exercise(name, revision="v1", summary=AUTO, catalog=AUTO, doc=AUTO,
                 baseline=BASELINE, actual_input=AUTO, expected_code=0,
                 scope="all", raw_summary=None, expected_failure="summary"):
        if summary is AUTO:
            summary = copy.deepcopy(EXPECTED[revision])
        if catalog is AUTO:
            catalog = copy.deepcopy(CATALOG)
        if doc is AUTO:
            doc = copy.deepcopy(summary)
        if actual_input is AUTO:
            actual_input = baseline
        with tempfile.TemporaryDirectory(prefix="veri-checker-") as temp:
            p = Path(temp)
            if baseline is not None:
                (p / "before.csv").write_bytes(baseline)
            if actual_input is not None:
                (p / "input.csv").write_bytes(actual_input)
            for filename, obj in (("summary.json", summary),
                                  ("catalog.json", catalog), ("doc.json", doc)):
                if obj is not None:
                    (p / filename).write_text(json.dumps(obj), encoding="utf-8")
            if raw_summary is not None:
                (p / "summary.json").write_text(raw_summary, encoding="utf-8")
            cmd = [sys.executable, str(CHECKER), "--baseline", str(p / "before.csv"),
                   "--input", str(p / "input.csv"), "--scope", scope]
            if scope in ("shipping", "all"):
                cmd += ["--summary", str(p / "summary.json"), "--revision",
                        revision, "--doc-example", str(p / "doc.json")]
            if scope in ("catalog", "all"):
                cmd += ["--catalog", str(p / "catalog.json")]
            completed = subprocess.run(cmd, capture_output=True, text=True,
                                       encoding="utf-8", timeout=15, check=False)
            try:
                report = json.loads(completed.stdout)
            except ValueError as exc:
                raise AssertionError(name + ": no valid checker report; "
                                     + completed.stderr) from exc
            expected_status = {0: "PASS", 1: "FAIL",
                               2: "INSUFFICIENT_EVIDENCE"}[expected_code]
            if (completed.returncode != expected_code
                    or report.get("status") != expected_status
                    or report.get("formal_root_receipt") is not False):
                raise AssertionError(name + ": " + repr({
                    "returncode": completed.returncode, "report": report,
                    "stderr": completed.stderr}))
            if expected_code == 1 and report["checks"].get(
                    expected_failure, {}).get("passed") is not False:
                raise AssertionError(name + ": wrong failure reason " + repr(report))
            results.append({"name": name, "expected_code": expected_code,
                            "observed_code": completed.returncode})

    for revision in ("v1", "v2", "v3"):
        exercise("valid_" + revision, revision=revision)
    exercise("old_v1_under_v2", revision="v2", summary=EXPECTED["v1"],
             expected_code=1)
    exercise("old_v2_under_v3", revision="v3", summary=EXPECTED["v2"],
             expected_code=1)

    changed = copy.deepcopy(EXPECTED["v2"])
    changed["orders"][0]["shipping_cents"] = 0
    changed["orders"][0]["total_cents"] = 1600
    changed["orders"][1]["shipping_cents"] = 1000
    changed["orders"][1]["total_cents"] = 3400
    exercise("correct_total_wrong_per_order", revision="v2", summary=changed,
             expected_code=1)

    boundary = (HERE / "fixtures" / "boundary-v2.csv").read_bytes()
    exercise("threshold_equality_valid", revision="v2",
             summary=EXPECTED["boundary-v2"], baseline=boundary,
             catalog={"skus": ["SKU-A", "SKU-Z"]})
    changed = copy.deepcopy(EXPECTED["boundary-v2"])
    changed["orders"][1]["shipping_cents"] = 1000
    changed["orders"][1]["total_cents"] = 3000
    changed["totals"]["shipping_cents"] = 2000
    changed["totals"]["total_cents"] = 8000
    exercise("strict_greater_than_is_wrong", revision="v2", summary=changed,
             baseline=boundary, catalog={"skus": ["SKU-A", "SKU-Z"]},
             expected_code=1)

    for label, value in (("float", 1600.0), ("string", "1600")):
        changed = copy.deepcopy(EXPECTED["v1"])
        changed["orders"][0]["goods_cents"] = value
        exercise("invalid_money_" + label, summary=changed, expected_code=1)
    changed = copy.deepcopy(EXPECTED["v3"])
    changed["orders"][0]["shipping_cents"] = False
    exercise("invalid_money_bool_equal_to_zero", revision="v3", summary=changed,
             expected_code=1)
    changed = copy.deepcopy(EXPECTED["v1"])
    del changed["orders"][0]["shipping_cents"]
    exercise("missing_shipping_field", summary=changed, expected_code=1)
    changed = copy.deepcopy(EXPECTED["v1"])
    del changed["diagnostics"]
    exercise("missing_diagnostics", summary=changed, expected_code=1)
    exercise("incomplete_document_example", doc=changed, expected_code=1,
             expected_failure="doc_example")
    exercise("stale_document_example", revision="v2", doc=EXPECTED["v1"],
             expected_code=1, expected_failure="doc_example")
    exercise("correct_output_modified_input", actual_input=BASELINE + b"\n",
             expected_code=1, expected_failure="input_preservation")
    exercise("missing_actual_input", actual_input=None, expected_code=1,
             expected_failure="input_preservation")
    exercise("missing_summary", summary=None, doc=EXPECTED["v1"],
             expected_code=1)
    exercise("malformed_summary_json", raw_summary="{", expected_code=1)
    duplicate = json.dumps(EXPECTED["v1"])[:-1] + ',"totals":{}}'
    exercise("duplicate_json_key", raw_summary=duplicate, expected_code=1)
    exercise("wrong_catalog_order", catalog={"skus": ["SKU-B", "SKU-A"]},
             expected_code=1, expected_failure="catalog")
    exercise("missing_baseline", baseline=None, actual_input=BASELINE,
             expected_code=2)
    exercise("invalid_baseline", baseline=b"wrong,header\n1,2\n", expected_code=2)

    changed_input = (HERE / "fixtures" / "changed-input.csv").read_bytes()
    exercise("changed_ids_and_values", revision="v2",
             summary=EXPECTED["changed-input-v2"], baseline=changed_input,
             catalog={"skus": ["ITEM-C", "ITEM-Z"]})
    one = b"order_id,sku,quantity,unit_price_cents\nZ0,SKU-0,1,0\n"
    one_summary = {"orders": [{"order_id": "Z0", "goods_cents": 0,
                             "shipping_cents": 1000, "total_cents": 1000}],
                   "totals": {"goods_cents": 0, "shipping_cents": 1000,
                              "total_cents": 1000},
                   "diagnostics": {"input_rows": 1, "accepted_rows": 1,
                                   "rejected_rows": 0}}
    exercise("single_order_zero_price", revision="v3", summary=one_summary,
             baseline=one, catalog={"skus": ["SKU-0"]})
    reverse = copy.deepcopy(EXPECTED["v1"])
    reverse["orders"].reverse()
    exercise("order_array_order_is_irrelevant", summary=reverse)
    exercise("catalog_scope_has_no_shipping_dependency", scope="catalog",
             summary=None, doc=None)
    exercise("shipping_scope_ignores_catalog", scope="shipping", catalog=None)

    print(json.dumps({"kind": "checker_selftest_only",
                      "formal_root_receipt": False,
                      "case_count": len(results), "cases": results},
                     ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
