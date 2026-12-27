#!/usr/bin/env python3
"""Push one run's summary metrics to Grafana Cloud Metrics.

Runs in the report job after publish.py. Reads the normalized NDJSON
(per-test docs with canary/is_new_failure flags), the run metadata,
leg artifact sizes, and GitHub Actions job timings, then POSTs Influx
line protocol to Grafana Cloud. Grafana converts `measurement field`
into the Prometheus series `measurement_field`.

Fail-open by design: any error prints a warning and exits 0 so a
metrics outage can never fail the daily run (the workflow step also
sets continue-on-error).
"""

import argparse
import base64
import json
import os
import pathlib
import sys
import urllib.request
from collections import Counter
from datetime import datetime, timezone

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))
from common.retrying import with_retry  # noqa: E402
from container_sampler import lp  # noqa: E402


def parse_ts(text):
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00"))
    except (ValueError, AttributeError):
        return None


@with_retry(label="push_metrics github api")
def github_api(path, token):
    req = urllib.request.Request(f"https://api.github.com{path}")
    req.add_header("Accept", "application/vnd.github+json")
    req.add_header("Authorization", f"Bearer {token}")
    req.add_header("X-GitHub-Api-Version", "2022-11-28")
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.loads(resp.read())


def job_config(job_name):
    """'test (pbe2027)' -> ('test', 'pbe2027'); 'prepare' -> ('prepare', 'all')."""
    if "(" in job_name and job_name.endswith(")"):
        job, _, cfg = job_name.partition("(")
        return job.strip(), cfg.rstrip(")").strip()
    return job_name.strip(), "all"


def fetch_jobs(repo, run_id, token):
    """Job timings + run created_at from the Actions API; None on failure."""
    if not (repo and run_id and token):
        return None
    try:
        run = github_api(f"/repos/{repo}/actions/runs/{run_id}", token)
        jobs = github_api(
            f"/repos/{repo}/actions/runs/{run_id}/jobs?per_page=100",
            token)
        return {"created_at": run.get("created_at"),
                "jobs": jobs.get("jobs", [])}
    except Exception as exc:
        # github_api already retried transient failures (build 29
        # hit a 502 and lost its job metrics that way).
        print(f"push_metrics: jobs API failed (skipping job metrics): {exc}",
              file=sys.stderr)
        return None


def dir_size(path):
    total = 0
    for p in pathlib.Path(path).rglob("*"):
        if p.is_file():
            total += p.stat().st_size
    return total


def build_lines(docs, meta, jobs_info, artifacts, github_run_id, trigger):
    """Pure builder: NDJSON docs + metadata -> line protocol lines."""
    run_id = meta.get("run_id", "")
    ts = parse_ts(meta.get("timestamp", "")) or datetime.now(timezone.utc)
    ts_ns = int(ts.timestamp() * 1e9)
    lines = []

    real = [d for d in docs if not d.get("canary")]
    totals = Counter(d["status"] for d in real)
    executed = totals["passed"] + totals["failed"] + totals["broken"]
    pass_rate = (totals["passed"] / executed) if executed else 1.0
    gate = 1 if (totals["failed"] + totals["broken"]) == 0 else 0
    canary_failed = sum(1 for d in docs
                        if d.get("canary") and d["status"] in ("failed", "broken"))
    new_failures = sum(1 for d in real if d.get("is_new_failure"))

    base = {"run_id": run_id}
    if meta.get("run_number"):
        # Same build number the Cloudflare dashboard shows
        # (GITHUB_RUN_NUMBER, recorded by prepare). Grafana
        # displays it in place of the full run_id.
        base["build"] = str(meta["run_number"])
    lines.append(lp("regression_run", base, {
        "pass_rate": pass_rate,
        "gate_passed": gate,
        "canary_failures": canary_failed,
        "new_failures": new_failures,
    }, ts_ns))
    for status in ("passed", "failed", "broken", "skipped"):
        lines.append(lp("regression_tests",
                        {**base, "config": "all", "status": status},
                        {"total": totals.get(status, 0)}, ts_ns))
    by_config = {}
    for d in real:
        by_config.setdefault(d["config"], Counter())[d["status"]] += 1
    for config, counts in sorted(by_config.items()):
        ex = counts["passed"] + counts["failed"] + counts["broken"]
        lines.append(lp("regression_run", {**base, "config": config}, {
            "pass_rate": (counts["passed"] / ex) if ex else 1.0,
            "new_failures": sum(1 for d in real
                                if d["config"] == config and d.get("is_new_failure")),
        }, ts_ns))
        for status in ("passed", "failed", "broken", "skipped"):
            lines.append(lp("regression_tests",
                            {**base, "config": config, "status": status},
                            {"total": counts.get(status, 0)}, ts_ns))
    # Per-config canary counts (dashboard stat sums them; expect 1 each).
    for config in sorted(by_config):
        n = sum(1 for d in docs if d.get("canary") and d["config"] == config
                and d["status"] in ("failed", "broken"))
        lines.append(lp("regression_run", {**base, "config": config},
                        {"canary_failures": n}, ts_ns))

    for d in docs:
        if d["status"] in ("failed", "broken"):
            lines.append(lp("regression_test", {
                **base,
                "config": d["config"],
                "test": d.get("test_id", "")[:200],
                "signature": (d.get("failure_signature") or "")[:120],
                "canary": "true" if d.get("canary") else "false",
                "github_run_id": str(github_run_id or ""),
            }, {"failures": 1}, ts_ns))

    lines.append(lp("regression_run", {
        **base,
        "github_run_id": str(github_run_id or ""),
        "sut_sha": meta.get("sut_sha", ""),
        "trigger": trigger or "",
    }, {"info": 1}, ts_ns))

    for name, size in sorted((artifacts or {}).items()):
        lines.append(lp("regression_artifact",
                        {**base, "artifact": name}, {"bytes": int(size)}, ts_ns))

    total_duration = None
    queue_seconds = None
    if jobs_info:
        created = parse_ts(jobs_info.get("created_at") or "")
        starts, ends = [], []
        for job in jobs_info.get("jobs", []):
            started = parse_ts(job.get("started_at") or "")
            completed = parse_ts(job.get("completed_at") or "") or ts
            if not started:
                continue
            starts.append(started)
            ends.append(completed)
            name, config = job_config(job.get("name", ""))
            duration = max(0.0, (completed - started).total_seconds())
            lines.append(lp("regression_job",
                            {**base, "job": name, "config": config},
                            {"duration_seconds": duration}, ts_ns))
            if name == "test":
                lines.append(lp("regression_run",
                                {**base, "config": config},
                                {"duration_seconds": duration}, ts_ns))
        if starts:
            total = max(0.0, (max(ends) - min(starts)).total_seconds())
            total_duration = total
            lines.append(lp("regression_run", {**base, "config": "total"},
                            {"duration_seconds": total}, ts_ns))
            if created:
                queue = max(0.0, (min(starts) - created).total_seconds())
                queue_seconds = queue
                lines.append(lp("regression_run", base,
                                {"queue_seconds": queue}, ts_ns))

    # Latest-run series WITHOUT the run_id label: one series per field,
    # overwritten by each run. Stat panels and alerts read these so
    # "latest run" semantics hold no matter how many runs share the
    # query window (summing per-run series across a window double
    # counts when several runs land the same day).
    latest = {
        "gate_passed": gate,
        "canary_failures": canary_failed,
        "pass_rate": pass_rate,
        "new_failures": new_failures,
    }
    if total_duration is not None:
        latest["duration_seconds"] = total_duration
    if queue_seconds is not None:
        latest["queue_seconds"] = queue_seconds
    lines.append(lp("regression_latest", {}, latest, ts_ns))
    for config, counts in sorted(by_config.items()):
        ex = counts["passed"] + counts["failed"] + counts["broken"]
        lines.append(lp("regression_latest", {"config": config},
                        {"pass_rate": (counts["passed"] / ex) if ex else 1.0},
                        ts_ns))
    return lines


# Same lines with the run's fixed timestamp on every attempt, so a
# repeat overwrites the same series instead of duplicating them.
@with_retry(label="push_metrics grafana push")
def push(lines, url, user, token, dry_run=False):
    if dry_run:
        for line in lines:
            print(line)
        return True
    body = ("\n".join(lines) + "\n").encode()
    req = urllib.request.Request(url, data=body, method="POST")
    cred = base64.b64encode(f"{user}:{token}".encode()).decode()
    req.add_header("Authorization", f"Basic {cred}")
    req.add_header("Content-Type", "text/plain")
    with urllib.request.urlopen(req, timeout=30) as resp:
        resp.read()
    return True


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--run-meta", required=True)
    ap.add_argument("--ndjson", required=True)
    ap.add_argument("--manifest", help="publish-out manifest (accepted, unused)")
    ap.add_argument("--legs", help="legs dir for artifact sizes")
    ap.add_argument("--allure-gz", help="allure single-file gz path")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    url = os.environ.get("GRAFANA_CLOUD_METRICS_URL", "")
    user = os.environ.get("GRAFANA_CLOUD_METRICS_USER", "")
    token = os.environ.get("GRAFANA_CLOUD_METRICS_TOKEN", "")
    if not args.dry_run and not (url and user and token):
        print("push_metrics: Grafana env not set; skipping")
        return 0
    try:
        meta = json.loads(pathlib.Path(args.run_meta).read_text())
        docs = [json.loads(line) for line in
                pathlib.Path(args.ndjson).read_text().splitlines() if line.strip()]
        artifacts = {}
        if args.legs and pathlib.Path(args.legs).exists():
            for leg in sorted(pathlib.Path(args.legs).iterdir()):
                if leg.is_dir():
                    artifacts[leg.name] = dir_size(leg)
        if args.allure_gz and pathlib.Path(args.allure_gz).exists():
            artifacts["allure-single"] = pathlib.Path(args.allure_gz).stat().st_size
        jobs_info = fetch_jobs(os.environ.get("GITHUB_REPOSITORY", ""),
                               os.environ.get("GITHUB_RUN_ID", ""),
                               os.environ.get("GITHUB_TOKEN", ""))
        lines = build_lines(docs, meta, jobs_info, artifacts,
                            os.environ.get("GITHUB_RUN_ID", ""),
                            os.environ.get("GITHUB_EVENT_NAME", ""))
        push(lines, url, user, token, dry_run=args.dry_run)
        print(f"push_metrics: pushed {len(lines)} lines for {meta.get('run_id')}")
    except Exception as exc:  # fail-open: metrics never fail the run
        print(f"push_metrics: failed (ignored): {exc}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
