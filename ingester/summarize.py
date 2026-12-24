#!/usr/bin/env python3
"""Normalize per-leg JUnit results into NDJSON + a Job Summary.

JUnit XML in, NDJSON (one document per test case, the reporting data
model) + Markdown summary out. publish.py adds new-failure detection
against the previous run; the NDJSON feeds the Cloudflare dashboard and,
optionally, OpenSearch.

Usage:
  summarize.py --run-meta run-meta.json --legs legs \
      --summary summary.md --ndjson results.ndjson
"""

import argparse
import hashlib
import json
import re
import sys
import xml.etree.ElementTree as ET
from collections import Counter, defaultdict
from pathlib import Path


def failure_signature(message: str) -> str:
    normalized = re.sub(r"\d+", "N", message or "")
    normalized = re.sub(r"\s+", " ", normalized).strip().lower()
    return "sha256:" + hashlib.sha256(normalized.encode()).hexdigest()[:16]


def extract_param_id(name: str) -> str:
    """JUnit names carry the parametrize id in brackets:
    'test_site_page_matches[expanded:/Mark/people]' -> 'expanded:/Mark/people'.
    Unparametrized tests keep their plain name."""
    m = re.search(r"\[(.*)\]\s*$", name or "")
    return m.group(1) if m else (name or "")


def parse_test_id(test_id: str) -> dict:
    """Parse book/category/view from a test id.

    site-pages ids: 'expanded:/Mark/people' (view:/book/category).
    smoke-counts ids: 'Mark/people' or 'Mark/_book' (book/category),
    sometimes with a condensed/ prefix."""
    out = {"view": "", "book": "", "category": ""}
    m = re.match(r"^(expanded|condensed):/([^/]+)(?:/(.+))?$", test_id or "")
    if m:
        out["view"] = m.group(1)
        out["book"] = m.group(2)
        out["category"] = m.group(3) or ""
        return out
    m = re.match(r"^(?:(condensed)/)?([^/]+)/([^/]+)$", test_id or "")
    if m:
        out["view"] = m.group(1) or "expanded"
        out["book"] = m.group(2)
        out["category"] = m.group(3)
    return out


def iter_junit(path: Path):
    tree = ET.parse(path)
    for case in tree.getroot().iter("testcase"):
        failure = case.find("failure")
        error = case.find("error")
        skipped = case.find("skipped")
        if failure is not None:
            status, message = "failed", failure.get("message", "")
        elif error is not None:
            status, message = "broken", error.get("message", "")
        elif skipped is not None:
            status, message = "skipped", skipped.get("message", "")
        else:
            status, message = "passed", ""
        yield {
            "test_id": extract_param_id(case.get("name", "")),
            "classname": case.get("classname", ""),
            "status": status,
            "duration_ms": int(float(case.get("time", "0") or 0) * 1000),
            "failure_message": message,
        }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--run-meta", required=True)
    ap.add_argument("--legs", required=True)
    ap.add_argument("--summary", required=True)
    ap.add_argument("--ndjson", required=True)
    args = ap.parse_args()

    meta = json.loads(Path(args.run_meta).read_text())
    docs = []

    def config_of(path: Path) -> str:
        for part in path.parts:
            if part.startswith("results-"):
                return part.removeprefix("results-")
        return path.parent.name.removeprefix("results-")

    for junit in sorted(Path(args.legs).rglob("junit*.xml")):
        config = config_of(junit)
        suite = junit.stem.replace("junit-", "").replace("junit", "default")
        for case in iter_junit(junit):
            parsed = parse_test_id(case["test_id"])
            docs.append(
                {
                    "@timestamp": meta.get("timestamp", ""),
                    "run_id": meta.get("run_id", ""),
                    "sut": meta.get("sut", ""),
                    "sut_sha": meta.get("sut_sha", ""),
                    "prev_sha": meta.get("prev_sha", ""),
                    "config": config,
                    "suite": suite,
                    **parsed,
                    **case,
                    "failure_signature": failure_signature(case["failure_message"]),
                    "changed_areas": meta.get("changed_areas", []),
                    "changed_files": meta.get("changed_files", []),
                    "is_new_failure": False,
                    # The reporting canary always fails by design; flag
                    # it so the gate and KPIs can exclude it while the
                    # EDT keeps showing it as pipeline proof.
                    "canary": "reporting_canary" in case["test_id"],
                }
            )

    # A leg that died in the harness produces no JUnit; surface it as a
    # broken "harness" result so the daily report cannot look green.
    for leg_summary in sorted(Path(args.legs).rglob("leg-summary.json")):
        leg = json.loads(leg_summary.read_text())
        if leg.get("harness_error"):
            docs.append(
                {
                    "@timestamp": meta.get("timestamp", ""),
                    "run_id": meta.get("run_id", ""),
                    "sut": meta.get("sut", ""),
                    "sut_sha": meta.get("sut_sha", ""),
                    "prev_sha": meta.get("prev_sha", ""),
                    "config": leg.get("configuration", config_of(leg_summary)),
                    "suite": "harness",
                    "view": "",
                    "book": "",
                    "category": "",
                    "test_id": f"harness:{leg.get('configuration', '')}",
                    "classname": "run_leg",
                    "status": "broken",
                    "duration_ms": 0,
                    "failure_message": leg["harness_error"],
                    "failure_signature": failure_signature(leg["harness_error"]),
                    "changed_areas": meta.get("changed_areas", []),
                    "changed_files": meta.get("changed_files", []),
                    "is_new_failure": False,
                }
            )

    with open(args.ndjson, "w") as f:
        for doc in docs:
            f.write(json.dumps(doc) + "\n")

    totals = Counter(d["status"] for d in docs)
    by_config = defaultdict(Counter)
    for d in docs:
        by_config[d["config"]][d["status"]] += 1
    lines = [
        f"## Daily regression {meta.get('run_id', '')}",
        "",
        f"SUT {meta.get('sut', '')} at `{meta.get('sut_sha', '')[:7]}` "
        f"(previous daily `{meta.get('prev_sha', '')[:7]}`)",
        "",
        f"Passed {totals['passed']} · Failed {totals['failed']} · "
        f"Broken {totals['broken']} · Skipped {totals['skipped']}",
        "",
        "| Config | Passed | Failed | Broken | Skipped |",
        "|---|---|---|---|---|",
    ]
    for config in sorted(by_config):
        c = by_config[config]
        lines.append(
            f"| {config} | {c['passed']} | {c['failed']} | {c['broken']} | {c['skipped']} |"
        )
    if meta.get("compare_url"):
        lines += ["", f"Changes since previous daily run: {meta['compare_url']}"]
    if meta.get("changed_areas"):
        lines += ["", "Changed areas: " + ", ".join(meta["changed_areas"])]
    Path(args.summary).write_text("\n".join(lines) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
