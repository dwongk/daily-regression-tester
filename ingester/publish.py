#!/usr/bin/env python3
"""Publish one daily run to the serverless (Cloudflare R2) reporting store.

Runs in the report job after summarize.py. Pure file transforms so the same
code works locally and in CI; the workflow moves files to/from R2 with the
S3-compatible API.

Inputs:
  --ndjson       today's normalized results (from summarize.py)
  --prev-ndjson  previous run's results, if any (downloaded from R2)
  --manifest     existing manifest.json, if any (downloaded from R2)
  --run-meta     run metadata JSON (run_id, timestamp, sut_sha, ...)

Outputs (in --out dir):
  results/<run_id>.ndjson   today's docs with is_new_failure computed
  manifest.json             run index with per-run totals and trend data
"""
import argparse
import json
import pathlib
import sys
from collections import Counter

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from allure_summary import allure_summary  # noqa: E402


def load_ndjson(path):
    if not path or not pathlib.Path(path).exists():
        return []
    return [json.loads(line) for line in pathlib.Path(path).read_text().splitlines() if line.strip()]


def failure_keys(docs):
    return {(d["config"], d["test_id"], d["failure_signature"]) for d in docs if d["status"] in ("failed", "broken")}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--ndjson", required=True)
    ap.add_argument("--prev-ndjson")
    ap.add_argument("--manifest")
    ap.add_argument("--run-meta", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--allure-report",
                    help="generated Allure report dir; adds the Allure "
                         "summary + report key to the manifest entry")
    args = ap.parse_args()

    meta = json.loads(pathlib.Path(args.run_meta).read_text())
    docs = load_ndjson(args.ndjson)
    prev_failures = failure_keys(load_ndjson(args.prev_ndjson))

    for d in docs:
        key = (d["config"], d["test_id"], d["failure_signature"])
        d["is_new_failure"] = d["status"] in ("failed", "broken") and key not in prev_failures

    # The reporting canary fails by design; keep it out of the
    # regression totals and pass rate (it stays in the NDJSON and
    # the EDT as proof the pipeline works).
    real_docs = [d for d in docs if not d.get("canary")]
    canary_failed = sum(1 for d in docs
                        if d.get("canary") and d["status"] in ("failed", "broken"))
    totals = Counter(d["status"] for d in real_docs)
    per_config = {}
    for d in real_docs:
        per_config.setdefault(d["config"], Counter())[d["status"]] += 1
    executed = totals["passed"] + totals["failed"] + totals["broken"]
    entry = {
        "run_id": meta["run_id"],
        "run_number": meta.get("run_number"),
        "timestamp": meta["timestamp"],
        "sut": meta["sut"],
        "sut_sha": meta["sut_sha"],
        "prev_sha": meta.get("prev_sha", ""),
        "compare_url": meta.get("compare_url", ""),
        "changed_areas": meta.get("changed_areas", []),
        "changed_files": meta.get("changed_files", []),
        "results_key": f"results/{meta['run_id']}.ndjson",
        "totals": {k: totals.get(k, 0) for k in ("passed", "failed", "broken", "skipped")},
        "canary_failed": canary_failed,
        "new_failures": sum(1 for d in real_docs if d["is_new_failure"]),
        "pass_rate": round(100.0 * totals["passed"] / executed, 2) if executed else 100.0,
        "per_config": {c: {k: v.get(k, 0) for k in ("passed", "failed", "broken", "skipped")}
                       for c, v in sorted(per_config.items())},
    }
    if args.allure_report:
        summary = allure_summary(args.allure_report)
        if summary:
            entry["allure"] = summary
            entry["allure_key"] = f"allure/{meta['run_id']}.html.gz"

    manifest = {"runs": []}
    if args.manifest and pathlib.Path(args.manifest).exists():
        manifest = json.loads(pathlib.Path(args.manifest).read_text())
    manifest["runs"] = [r for r in manifest["runs"] if r["run_id"] != entry["run_id"]]
    manifest["runs"].append(entry)
    manifest["runs"].sort(key=lambda r: r["timestamp"])

    out = pathlib.Path(args.out)
    (out / "results").mkdir(parents=True, exist_ok=True)
    (out / entry["results_key"]).write_text("\n".join(json.dumps(d) for d in docs) + "\n")
    (out / "manifest.json").write_text(json.dumps(manifest, indent=2))
    print(f"published {entry['run_id']}: {entry['totals']} new_failures={entry['new_failures']}")


if __name__ == "__main__":
    main()
