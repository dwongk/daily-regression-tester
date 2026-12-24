#!/usr/bin/env python3
"""Run one configuration leg: install the SUT, generate its site, test it.

The leg mirrors studytools' proven CI pattern (docker compose up, wait for
the generator, mirror the site) and adds the regression-tester suites:

  unit         studytools offline pytest suites
  site-pages   studytools per-page tests, generated snapshots vs baseline
  smoke-counts tester smoke tests (index, help, links, row counts)

The baseline is the configuration's public output repository checked out
at the SHA pinned in baselines/<sut>/<config>/baseline-meta.json; baseline
snapshots and row counts are derived from those files at run time, so the
tester repo stores no snapshot copies. Snapshots
derived from the output repos at the pinned SHAs are byte-identical to
the snapshots previously seeded from the deployed sites.

Exit code: 0 when the harness completed (test failures are data, recorded
in leg-summary.json and the JUnit files); 2 on a harness/setup failure.

Usage:
  run_leg.py --config-file config/studytools.yaml --configuration pbe2027 \
      --sut-dir sut --baseline-src baseline-src --results-dir results-pbe2027
  # Local dry run against an already-running site (no Docker):
  run_leg.py ... --skip-compose --site-url https://dwongk.github.io/pbe2027/
"""

import argparse
import importlib.util
import json
import os
import pathlib
import subprocess
import sys
import time
import urllib.request

TESTER_ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(TESTER_ROOT))
sys.path.insert(0, str(TESTER_ROOT / "ingester"))
from config_loader import get_configuration, load_config  # noqa: E402
from ingester.progress import reporter_from_env  # noqa: E402
from pipeline.sitepages import collect_counts  # noqa: E402
from pipeline.snapshots import collect_pages_parallel  # noqa: E402


def log(msg):
    print(f"[run_leg] {msg}", flush=True)


def _git_head(repo_dir):
    try:
        out = subprocess.run(["git", "-C", str(repo_dir), "rev-parse", "HEAD"],
                             capture_output=True, text=True, timeout=30)
        return out.stdout.strip() if out.returncode == 0 else ""
    except Exception:
        return ""


def build_baseline_snapshots(compare, baseline_src, site_url, run_dir):
    """Derive baseline snapshots from an output-repository checkout.

    Returns the baseline pages dict ({mode: {key: snapshot}}) and writes
    the comparison run's "remote" side under run_dir.
    """
    baseline_pages = collect_pages_parallel(str(baseline_src), site_url, compare)
    compare.write_snapshots(str(run_dir), {"remote": baseline_pages})
    return baseline_pages


def load_compare_sites(sut_dir):
    """The SUT's own scripts/compare_sites.py if it ships one (the
    pilot does, with site-specific normalization); otherwise the
    generic static-site adapter in pipeline/compare_sites.py."""
    path = pathlib.Path(sut_dir) / "scripts" / "compare_sites.py"
    if not path.is_file():
        from pipeline import compare_sites
        log("SUT has no scripts/compare_sites.py; "
            "using the generic snapshot adapter")
        return compare_sites
    spec = importlib.util.spec_from_file_location("compare_sites", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def run(cmd, cwd=None, env=None, timeout=None):
    log("$ " + " ".join(str(c) for c in cmd))
    return subprocess.run(cmd, cwd=cwd, env=env, timeout=timeout)


def compose(sut_dir, project, *args, env=None, capture=False):
    cmd = ["docker", "compose", "-p", project, *args]
    if capture:
        return subprocess.run(cmd, cwd=sut_dir, env=env, capture_output=True, text=True)
    return run(cmd, cwd=sut_dir, env=env)


def wait_for_generator(sut_dir, project, env, results_dir, service="gen_xref"):
    out = compose(sut_dir, project, "ps", "--all", "--quiet", service,
                  env=env, capture=True)
    gen_id = out.stdout.strip()
    if not gen_id:
        raise RuntimeError(f"generator container ({service}) not found after compose up")
    for _ in range(300):
        out = subprocess.run(
            ["docker", "inspect", "--format", "{{.State.Status}} {{.State.ExitCode}}", gen_id],
            capture_output=True, text=True)
        status, _, code = out.stdout.strip().partition(" ")
        if status == "exited":
            if code != "0":
                raise RuntimeError(f"generator ({service}) exited with code {code}")
            return
        time.sleep(2)
    raise RuntimeError(f"timed out waiting for generator ({service}, 600s)")


def wait_for_web(site_url):
    for _ in range(90):
        try:
            with urllib.request.urlopen(site_url, timeout=5) as resp:
                if resp.status == 200:
                    return
        except Exception:
            pass
        time.sleep(2)
    raise RuntimeError(f"web service did not answer 200 at {site_url} (180s)")


def diff_pages(local_pages, other_pages):
    result = {}
    for mode in sorted(set(local_pages) | set(other_pages)):
        local = local_pages.get(mode, {})
        other = other_pages.get(mode, {})
        result[mode] = {
            "changed": sorted(k for k in local.keys() & other.keys() if local[k] != other[k]),
            "missing_local": sorted(other.keys() - local.keys()),
            "missing_other": sorted(local.keys() - other.keys()),
        }
    return result


def write_comparison_report(path, diff, other_label):
    lines = [f"# Generated site vs {other_label}", ""]
    for mode in ("expanded", "condensed"):
        d = diff[mode]
        lines += [
            f"## {mode.title()}",
            f"- Changed: {len(d['changed'])}",
            f"- Missing locally: {len(d['missing_local'])}",
            f"- Missing in {other_label}: {len(d['missing_other'])}",
            "",
        ]
        for label, keys in (("Changed", d["changed"]),
                            ("Missing locally", d["missing_local"]),
                            (f"Missing in {other_label}", d["missing_other"])):
            if keys:
                lines.append(f"### {label}")
                lines += [f"- {k}" for k in keys[:200]]
                if len(keys) > 200:
                    lines.append(f"- ... and {len(keys) - 200} more")
                lines.append("")
    pathlib.Path(path).write_text("\n".join(lines))


def run_pytest(name, args, cwd, env, results_dir, reporter=None):
    junit = results_dir / f"junit-{name}.xml"
    cmd = [sys.executable, "-m", "pytest", *args,
           f"--junitxml={junit}", f"--alluredir={results_dir / 'allure'}",
           "-p", "no:cacheprovider", "-q"]
    env = dict(env)
    if reporter is not None:
        reporter.suite_started(name)
        state = reporter.state
        pythonpath = str(TESTER_ROOT)
        if env.get("PYTHONPATH"):
            pythonpath += os.pathsep + env["PYTHONPATH"]
        env.update(
            PYTHONPATH=pythonpath,
            PROGRESS_FILE=str(reporter.local_path),
            PROGRESS_SUITE=name,
            PROGRESS_BASE_DONE=str(state["tests_done"]),
            PROGRESS_BASE_TOTAL=str(state["tests_total"]),
            PROGRESS_BASE_PASSED=str(state["passed"]),
            PROGRESS_BASE_FAILED=str(state["failed"]),
            PROGRESS_S3_URI=reporter.s3_uri,
            R2_ENDPOINT=reporter.endpoint,
        )
        cmd += ["-p", "pipeline.progress_plugin"]
    result = run(cmd, cwd=cwd, env=env)
    if reporter is not None:
        reporter.fold_suite(reporter.read_local())
    return result.returncode


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--config-file", required=True)
    ap.add_argument("--configuration", required=True)
    ap.add_argument("--sut-dir", required=True)
    ap.add_argument("--baseline-src", required=True,
                    help="output-repository checkout at the pinned baseline SHA")
    ap.add_argument("--deployed-src", default="",
                    help="output-repository checkout at its deployed state "
                         "(main); when given, the informational deployed "
                         "diff reads it instead of mirroring the deployed "
                         "site over HTTP")
    ap.add_argument("--results-dir", required=True)
    ap.add_argument("--web-port", type=int, default=18080)
    ap.add_argument("--skip-compose", action="store_true",
                    help="site already running at --site-url; do not start Docker")
    ap.add_argument("--site-url", help="generated site URL (default http://127.0.0.1:<web-port>/)")
    ap.add_argument("--skip-deployed", action="store_true",
                    help="skip the informational diff against the deployed site")
    ap.add_argument("--keep-compose", action="store_true")
    args = ap.parse_args()

    cfg = load_config(args.config_file)
    entry = get_configuration(cfg, args.configuration)
    build_cfg = (cfg.get("sut") or {}).get("build") or {}
    generator_service = build_cfg.get("generator_service") or "gen_xref"
    # SUT test suites are optional and config-driven: an empty list /
    # empty path skips that suite (the comparison report and the
    # smoke-counts suite still run). Defaults preserve pilot behavior.
    unit_tests = build_cfg.get(
        "unit_tests",
        ["tests/test_compare_sites.py", "tests/test_sync_site_tree.py"])
    site_pages_test = build_cfg.get(
        "site_pages_test", "tests/test_site_pages.py")
    sut_dir = pathlib.Path(args.sut_dir).resolve()
    results_dir = pathlib.Path(args.results_dir).resolve()
    (results_dir / "allure").mkdir(parents=True, exist_ok=True)
    (results_dir / "logs").mkdir(parents=True, exist_ok=True)
    baseline_dir = TESTER_ROOT / "baselines" / cfg["sut"]["name"] / entry["name"]
    baseline_src = pathlib.Path(args.baseline_src).resolve()
    baseline_meta = {}
    meta_path = baseline_dir / "baseline-meta.json"
    if meta_path.is_file():
        baseline_meta = json.loads(meta_path.read_text(encoding="utf-8"))
    site_url = args.site_url or f"http://127.0.0.1:{args.web_port}/"
    summary = {
        "configuration": entry["name"],
        "sut_sha": os.environ.get("SUT_SHA", ""),
        "harness_error": None,
        "baseline_sha": baseline_meta.get("output_repo_sha", ""),
        "baseline_pages": {},
        "suites": {},
        "pages": {},
        "deployed_diff": None,
        "deployed_sha": "",
    }
    project = f"rt-{entry['name']}-{os.getpid()}"
    reporter = reporter_from_env(entry["name"], results_dir / "progress.json")
    reporter.stage("starting")
    compose_env = dict(os.environ,
                       SETTINGS_FILE=str(sut_dir / entry["settings_file"]),
                       WEB_PORT=str(args.web_port))
    started_compose = False
    try:
        compare = load_compare_sites(sut_dir)
        if not args.skip_compose:
            reporter.stage("generating")
            up = compose(sut_dir, project, "up", "--build", "--detach", env=compose_env)
            started_compose = True
            if up.returncode != 0:
                raise RuntimeError(f"docker compose up failed ({up.returncode})")
            wait_for_generator(sut_dir, project, compose_env, results_dir,
                               service=generator_service)
            wait_for_web(site_url)
            log("SUT generated and web service is up")

        reporter.stage("mirroring")
        mirror_dir = results_dir / "mirror"
        from pipeline.mirror import mirror_site_parallel
        mirror_result = mirror_site_parallel(site_url, mirror_dir, timeout=30)
        log(f"parallel mirror: {mirror_result['fetched']} pages, "
            f"{len(mirror_result['failures'])} failure(s)")
        for failed_url, status in mirror_result["failures"]:
            log(f"mirror fetch failed: {failed_url} -> {status}")
        local_pages = collect_pages_parallel(str(mirror_dir), site_url, compare)
        summary["pages"] = {m: len(local_pages[m]) for m in local_pages}
        log(f"mirrored generated site: {summary['pages']}")

        run_dir = results_dir / "comparison-run"
        compare.write_snapshots(str(run_dir), {"local": local_pages})
        if not baseline_src.is_dir():
            raise RuntimeError(f"baseline source not found: {baseline_src}")
        baseline_pages = build_baseline_snapshots(
            compare, baseline_src, entry["deployed_url"], run_dir)
        summary["baseline_pages"] = {m: len(baseline_pages[m]) for m in baseline_pages}
        log(f"baseline from {entry.get('output_repository', '')}"
            f"@{summary['baseline_sha'][:7]}: {summary['baseline_pages']}")
        write_comparison_report(results_dir / "comparison-report.md",
                                diff_pages(local_pages, baseline_pages), "baseline")

        counts = collect_counts(mirror_dir)
        (results_dir / "counts-actual.json").write_text(json.dumps(counts, indent=2, sort_keys=True))
        baseline_counts = collect_counts(baseline_src)
        (results_dir / "baseline-counts.json").write_text(
            json.dumps(baseline_counts, indent=2, sort_keys=True))

        if not args.skip_deployed:
            try:
                deployed_src = pathlib.Path(args.deployed_src) if args.deployed_src else None
                if deployed_src is not None and deployed_src.is_dir():
                    # GitHub Pages serves the output repository, so a
                    # checkout at main is the deployed state without
                    # an internet mirror. (Pages can lag a merge by
                    # a minute or two; this diff is informational.)
                    summary["deployed_sha"] = _git_head(deployed_src)
                    if summary["deployed_sha"] and \
                            summary["deployed_sha"] == summary["baseline_sha"]:
                        # Deployed state is the accepted baseline:
                        # its snapshots are the baseline snapshots.
                        deployed_pages = baseline_pages
                        log("deployed state == baseline pin; "
                            "reusing baseline snapshots")
                    else:
                        deployed_pages = collect_pages_parallel(
                            str(deployed_src), entry["deployed_url"], compare)
                else:
                    deployed_dir = results_dir / "mirror-deployed"
                    compare.mirror_site("deployed", entry["deployed_url"], str(deployed_dir), timeout=30)
                    deployed_pages = collect_pages_parallel(
                        str(deployed_dir), entry["deployed_url"], compare)
                diff = diff_pages(local_pages, deployed_pages)
                summary["deployed_diff"] = {
                    m: {k: len(v) for k, v in diff[m].items()} for m in diff
                }
                (results_dir / "deployed-diff.json").write_text(json.dumps(diff, indent=2))
            except Exception as exc:  # informational only; never fail the leg
                log(f"deployed diff skipped: {exc}")

        base_env = dict(os.environ)
        if unit_tests:
            summary["suites"]["unit"] = run_pytest(
                "unit", list(unit_tests),
                cwd=sut_dir, env=base_env, results_dir=results_dir,
                reporter=reporter)
        else:
            log("unit suite skipped (sut.build.unit_tests is empty)")
        if site_pages_test:
            summary["suites"]["site-pages"] = run_pytest(
                "site-pages", [site_pages_test],
                cwd=sut_dir,
                env=dict(base_env, SITE_COMPARISON_RUN_DIR=str(run_dir)),
                results_dir=results_dir, reporter=reporter)
        else:
            log("site-pages suite skipped "
                "(sut.build.site_pages_test is empty); "
                "see comparison-report.md")
        summary["suites"]["smoke-counts"] = run_pytest(
            "smoke-counts",
            [str(TESTER_ROOT / "tests" / "test_smoke_counts.py")],
            cwd=TESTER_ROOT,
            env=dict(base_env,
                     MIRROR_DIR=str(mirror_dir),
                     BASELINE_COUNTS=str(results_dir / "baseline-counts.json"),
                     SITE_URL=site_url,
                     CONFIG_NAME=entry["name"],
                     HELP_PAGE=build_cfg.get("help_page", "help.html")),
            results_dir=results_dir, reporter=reporter)
        log(f"suite exit codes: {summary['suites']}")
        # Distinct Allure identity per configuration (see
        # pipeline/allure_identity.py): without it, aggregation
        # collapses the same test across configurations into one
        # test case with retries.
        from pipeline.allure_identity import annotate_results
        annotated = annotate_results(results_dir / "allure", entry["name"])
        log(f"annotated {annotated} Allure result(s) with config={entry['name']}")
        reporter.done(f"{reporter.state['passed']} passed · "
                      f"{reporter.state['failed']} failed")
    except Exception as exc:
        summary["harness_error"] = f"{type(exc).__name__}: {exc}"
        reporter.failed(summary["harness_error"])
        log(f"HARNESS ERROR: {summary['harness_error']}")
        if started_compose:
            out = compose(sut_dir, project, "logs", env=compose_env, capture=True)
            (results_dir / "logs" / "compose.log").write_text(out.stdout + out.stderr)
    finally:
        if started_compose:
            # Always capture compose logs (not only on harness error):
            # the report job's Loki backfill verification compares
            # against logs/compose.log.
            try:
                out = compose(sut_dir, project, "logs", env=compose_env, capture=True)
                (results_dir / "logs" / "compose.log").write_text(out.stdout + out.stderr)
            except Exception:
                pass
        if started_compose and not args.keep_compose:
            compose(sut_dir, project, "down", "--volumes", "--remove-orphans", env=compose_env)
        (results_dir / "leg-summary.json").write_text(json.dumps(summary, indent=2))
    return 2 if summary["harness_error"] else 0


if __name__ == "__main__":
    sys.exit(main())
