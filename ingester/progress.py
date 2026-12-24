#!/usr/bin/env python3
"""Live run-progress reporting to R2 for the dashboard progress card.

The daily workflow publishes small JSON progress objects to R2 while a
run is in flight; the dashboard polls them and renders a live progress
card (per-configuration stage + streaming test counts). Objects:

  progress/current.json            pointer written by the prepare job:
                                   run_id, started_at, sut_sha,
                                   github_run_url, configs, state
                                   (running | done | failed)
  progress/<run_id>/<name>.json    one per job: prepare, each test leg
                                   (named by configuration), report

A leg object carries its current stage (starting, generating,
mirroring, unit, site-pages, smoke-counts, done, failed), cumulative
test counts streamed by the pytest progress plugin, and timestamps the
dashboard uses for elapsed/staleness display.

Uploads go through the aws CLI (preinstalled on GitHub runners) when
PROGRESS_S3_PREFIX / --s3-prefix is set; without it the reporter only
writes local files, which is how tests and local dry runs exercise it.
Upload failures never fail the run: progress is observability, not
part of the result.
"""

import argparse
import datetime
import json
import os
import pathlib
import subprocess
import sys
import time

TESTER_ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(TESTER_ROOT))
sys.path.insert(0, str(TESTER_ROOT / "ingester"))

LEG_STAGES = ["starting", "generating", "mirroring",
              "unit", "site-pages", "smoke-counts", "done"]


def now_iso():
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def aws_upload(local_path, s3_uri, endpoint=""):
    cmd = ["aws", "s3", "cp", str(local_path), s3_uri,
           "--content-type", "application/json", "--cache-control", "no-store"]
    if endpoint:
        # R2's S3 API requires region "auto"; without an explicit
        # region the CLI can sign with an invalid derived region
        # and R2 rejects the PUT (InvalidRegionName).
        cmd += ["--endpoint-url", endpoint, "--region", "auto"]
    try:
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
        if result.returncode != 0:
            print(f"[progress] upload failed {s3_uri}: {result.stderr.strip()[:500]}",
                  flush=True)
            return False
        return True
    except Exception as exc:  # never fail the run over progress
        print(f"[progress] upload error {s3_uri}: {exc}", flush=True)
        return False


def s3_uri_for(prefix, *parts):
    """Join an s3:// prefix and key parts; empty prefix means local-only."""
    if not prefix:
        return ""
    return prefix.rstrip("/") + "/" + "/".join(parts)


def write_progress_file(local_path, state, s3_uri="", endpoint="", uploader=None):
    """Write a progress JSON locally and upload it when a URI is set.

    Shared by Reporter, the pytest plugin, and the CLI commands so the
    write+upload path exists exactly once.
    """
    local_path = pathlib.Path(local_path)
    local_path.parent.mkdir(parents=True, exist_ok=True)
    local_path.write_text(json.dumps(state, indent=2))
    if s3_uri:
        return (uploader or aws_upload)(local_path, s3_uri, endpoint)
    return True


class Reporter:
    """Writes one job's progress JSON locally and uploads it throttled."""

    def __init__(self, name, run_id, local_path, s3_uri="", endpoint="",
                 uploader=None, min_interval=5.0, clock=time.monotonic):
        self.name = name
        self.run_id = run_id
        self.local_path = pathlib.Path(local_path)
        self.s3_uri = s3_uri
        self.endpoint = endpoint
        self.uploader = uploader or aws_upload
        self.min_interval = min_interval
        self.clock = clock
        self._last_upload = None
        self.state = {
            "name": name,
            "run_id": run_id,
            "stage": "starting",
            "stage_index": 0,
            "stage_total": len(LEG_STAGES),
            "suite": "",
            "tests_done": 0,
            "tests_total": 0,
            "passed": 0,
            "failed": 0,
            "message": "",
            "started_at": now_iso(),
            "updated_at": now_iso(),
        }

    def _write(self, force=False):
        self.state["updated_at"] = now_iso()
        if not self.s3_uri:
            write_progress_file(self.local_path, self.state)
            return
        now = self.clock()
        if (force or self._last_upload is None
                or now - self._last_upload >= self.min_interval):
            if write_progress_file(self.local_path, self.state,
                                   self.s3_uri, self.endpoint, self.uploader):
                self._last_upload = now
        else:
            write_progress_file(self.local_path, self.state)

    def stage(self, stage, message=""):
        self.state["stage"] = stage
        if stage in LEG_STAGES:
            self.state["stage_index"] = LEG_STAGES.index(stage)
        if message:
            self.state["message"] = message
        self._write(force=True)

    def suite_started(self, suite):
        self.state["suite"] = suite
        self.stage(suite)

    def fold_suite(self, suite_state):
        """Fold a finished suite's plugin counts into the cumulative totals."""
        self.state["tests_done"] = suite_state.get("tests_done", self.state["tests_done"])
        self.state["tests_total"] = suite_state.get("tests_total", self.state["tests_total"])
        self.state["passed"] = suite_state.get("passed", self.state["passed"])
        self.state["failed"] = suite_state.get("failed", self.state["failed"])
        self._write(force=True)

    def read_local(self):
        try:
            return json.loads(self.local_path.read_text())
        except (OSError, ValueError):
            return dict(self.state)

    def done(self, message=""):
        self.state["stage"] = "done"
        self.state["stage_index"] = len(LEG_STAGES) - 1
        if message:
            self.state["message"] = message
        self._write(force=True)

    def failed(self, message):
        self.state["stage"] = "failed"
        self.state["message"] = message
        self._write(force=True)


def reporter_from_env(name, local_path):
    prefix = os.environ.get("PROGRESS_S3_PREFIX", "")
    run_id = os.environ.get("PROGRESS_RUN_ID", "")
    s3_uri = f"{prefix}{name}.json" if prefix else ""
    return Reporter(name, run_id, local_path, s3_uri=s3_uri,
                    endpoint=os.environ.get("R2_ENDPOINT", ""))


def apply_suite_counts(state, base, suite_counts):
    """Merge one suite's streaming counts into a leg progress state.

    base holds the cumulative counts from earlier suites; suite_counts
    holds this suite's done/total/passed/failed so far. Cumulative
    total grows by the suite's total once collection has reported it.
    """
    state = dict(state)
    state["suite"] = suite_counts.get("suite", state.get("suite", ""))
    state["tests_done"] = base.get("done", 0) + suite_counts.get("done", 0)
    state["tests_total"] = base.get("total", 0) + suite_counts.get("total", 0)
    state["passed"] = base.get("passed", 0) + suite_counts.get("passed", 0)
    state["failed"] = base.get("failed", 0) + suite_counts.get("failed", 0)
    state["updated_at"] = now_iso()
    return state


def cmd_init(args):
    from config_loader import load_config
    cfg = load_config(args.config)
    configs = [c["name"] for c in cfg["configurations"]]
    current = {
        "run_id": args.run_id,
        "state": "running",
        "started_at": now_iso(),
        "sut_sha": args.sut_sha,
        "github_run_url": args.github_run_url,
        "configs": configs,
        "changed_areas": [a for a in args.changed_areas.split(",") if a],
        "updated_at": now_iso(),
    }
    out_dir = pathlib.Path(args.out_dir)
    write_progress_file(out_dir / "current.json", current,
                        s3_uri_for(args.s3_prefix, "current.json"), args.endpoint)
    prepare = Reporter("prepare", args.run_id, out_dir / "prepare.json",
                       s3_uri=s3_uri_for(args.s3_prefix, args.run_id, "prepare.json"),
                       endpoint=args.endpoint)
    prepare.done()
    print(f"[progress] initialized run {args.run_id} configs={configs}")
    return 0


def cmd_stage(args):
    out_dir = pathlib.Path(args.out_dir)
    local = out_dir / f"{args.name}.json"
    state = {}
    if local.exists():
        try:
            state = json.loads(local.read_text())
        except ValueError:
            state = {}
    state.update({
        "name": args.name, "run_id": args.run_id, "stage": args.stage,
        "message": args.message, "updated_at": now_iso(),
    })
    state.setdefault("started_at", now_iso())
    write_progress_file(local, state,
                        s3_uri_for(args.s3_prefix, args.run_id, f"{args.name}.json"),
                        args.endpoint)
    print(f"[progress] {args.name} -> {args.stage}")
    return 0


def cmd_finish(args):
    out_dir = pathlib.Path(args.out_dir)
    current = {}
    local_current = out_dir / "current.json"
    if local_current.exists():
        try:
            current = json.loads(local_current.read_text())
        except ValueError:
            current = {}
    current.update({
        "run_id": args.run_id, "state": args.state,
        "finished_at": now_iso(), "updated_at": now_iso(),
    })
    write_progress_file(local_current, current,
                        s3_uri_for(args.s3_prefix, "current.json"), args.endpoint)
    print(f"[progress] run {args.run_id} -> {args.state}")
    return 0


def add_common_args(p):
    """Shared CLI options; defaults come from the workflow's job env so
    call sites stay one-liners."""
    p.add_argument("--run-id", default=os.environ.get("PROGRESS_RUN_ID", ""))
    p.add_argument("--s3-prefix", default=os.environ.get("PROGRESS_S3_ROOT", ""),
                   help="s3://bucket/progress/ (current.json goes here)")
    p.add_argument("--endpoint", default=os.environ.get("R2_ENDPOINT", ""))
    p.add_argument("--out-dir", default="progress-out")


def main():
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("init")
    add_common_args(p)
    p.add_argument("--sut-sha", default="")
    p.add_argument("--github-run-url", default="")
    p.add_argument("--config", required=True)
    p.add_argument("--changed-areas", default="")
    p.set_defaults(fn=cmd_init)

    p = sub.add_parser("stage")
    add_common_args(p)
    p.add_argument("--name", required=True)
    p.add_argument("--stage", required=True)
    p.add_argument("--message", default="")
    p.set_defaults(fn=cmd_stage)

    p = sub.add_parser("finish")
    add_common_args(p)
    p.add_argument("--state", choices=["done", "failed"], required=True)
    p.set_defaults(fn=cmd_finish)

    args = ap.parse_args()
    if not args.run_id:
        ap.error("--run-id is required (or set PROGRESS_RUN_ID)")
    return args.fn(args)


if __name__ == "__main__":
    sys.exit(main())
