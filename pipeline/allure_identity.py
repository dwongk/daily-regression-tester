#!/usr/bin/env python3
"""Give Allure results a per-configuration identity.

Allure identifies a test case by fullName + parameters (historyId).
The same test running under several configurations (one leg each)
produces identical fullName/parameters, so when the legs' results
are aggregated Allure collapses them into one test case with
retries — e.g. three configurations failing the same smoke test
show as one failure.

Annotating each result with a `config` parameter (and grouping
suites under the configuration via the parentSuite label) makes
each configuration's test cases distinct. historyId/testCaseId are
dropped so the report generator recomputes identity including the
new parameter. Idempotent: re-annotating with the same config is a
no-op beyond the label/parameter already being present.

Used by run_leg.py after the suites finish.
"""

import json
import pathlib
import sys


def annotate_result(data, config):
    params = [p for p in data.get("parameters") or []
              if p.get("name") != "config"]
    params.append({"name": "config", "value": config})
    data["parameters"] = params
    data.pop("historyId", None)
    data.pop("testCaseId", None)
    labels = [l for l in data.get("labels") or []
              if l.get("name") != "parentSuite"]
    labels.insert(0, {"name": "parentSuite", "value": config})
    data["labels"] = labels
    return data


def annotate_results(results_dir, config):
    count = 0
    for path in sorted(pathlib.Path(results_dir).glob("*-result.json")):
        data = json.loads(path.read_text())
        path.write_text(json.dumps(annotate_result(data, config)))
        count += 1
    return count


def main(argv):
    if len(argv) != 3:
        print("usage: allure_identity.py RESULTS_DIR CONFIG", file=sys.stderr)
        return 2
    count = annotate_results(argv[1], argv[2])
    print(f"annotated {count} Allure result(s) with config={argv[2]}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
