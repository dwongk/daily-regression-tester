#!/usr/bin/env python3
"""Resolve the SUT range for today's run and emit the test matrix.

Reads config/<sut>.yaml, resolves the SUT ref to a commit SHA via the
GitHub API, finds the previous daily SHA from the reporting manifest
(--manifest, downloaded from R2 by the workflow; absent on the first run),
computes the commit/file/area range, and writes run-meta.json plus the
GitHub Actions outputs (run_id, sut_sha, prev_sha, matrix).

Usage:
  prepare.py --config config/studytools.yaml --sut-ref main \
      --manifest publish-in/manifest.json \
      --out run-meta.json --github-output "$GITHUB_OUTPUT"
"""

import argparse
import datetime
import json
import os
import pathlib
import sys
import urllib.request

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))
from common.retrying import with_retry  # noqa: E402
from config_loader import changed_areas, load_config  # noqa: E402


def make_run_id(now, sut_sha):
    """Sortable, unique per run: date + UTC time to the second + SUT SHA.

    Date+SHA alone collides when a second run happens the same day
    against the same SUT commit (e.g. a re-run after a harness fix),
    and publish.py replaces same-run_id manifest entries.
    """
    return f"{now:%Y-%m-%d_%H%M%S}_{sut_sha[:7]}"


@with_retry(label="prepare github api")
def github_api(path, token):
    req = urllib.request.Request(
        f"https://api.github.com{path}",
        headers={
            "Accept": "application/vnd.github+json",
            "Authorization": f"Bearer {token}",
            "X-GitHub-Api-Version": "2022-11-28",
        },
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.loads(resp.read())


def resolve_sha(repo, ref, token):
    data = github_api(f"/repos/{repo}/commits/{ref}", token)
    return data["sha"]


def previous_sha(manifest_path):
    if manifest_path and pathlib.Path(manifest_path).exists():
        manifest = json.loads(pathlib.Path(manifest_path).read_text())
        runs = manifest.get("runs") or []
        if runs:
            return runs[-1].get("sut_sha", "")
    return ""


def compare_range(repo, prev_sha, head_sha, token):
    if not prev_sha or prev_sha == head_sha:
        return [], []
    data = github_api(f"/repos/{repo}/compare/{prev_sha}...{head_sha}", token)
    commits = [
        {
            "sha": c["sha"],
            "author": (c.get("commit", {}).get("author") or {}).get("name", ""),
            "subject": (c.get("commit", {}).get("message") or "").splitlines()[0]
            if c.get("commit", {}).get("message")
            else "",
        }
        for c in data.get("commits", [])
    ]
    files = [f["filename"] for f in data.get("files", [])]
    return commits, files


def build_matrix(cfg):
    return {"include": [{"name": e["name"]} for e in cfg["configurations"]]}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", required=True)
    ap.add_argument("--sut-ref", default="main")
    ap.add_argument("--manifest")
    ap.add_argument("--out", required=True)
    ap.add_argument("--github-output")
    args = ap.parse_args()

    token = os.environ.get("GH_TOKEN", "")
    if not token:
        print("GH_TOKEN environment variable is required", file=sys.stderr)
        return 2

    cfg = load_config(args.config)
    repo = cfg["sut"]["repo"]
    sut_sha = resolve_sha(repo, args.sut_ref, token)
    prev_sha = previous_sha(args.manifest)
    commits, files = compare_range(repo, prev_sha, sut_sha, token)
    now = datetime.datetime.now(datetime.timezone.utc)
    run_id = make_run_id(now, sut_sha)
    compare_url = (
        f"https://github.com/{repo}/compare/{prev_sha}...{sut_sha}"
        if prev_sha and prev_sha != sut_sha
        else ""
    )
    meta = {
        "run_id": run_id,
        # Allure buildOrder convention: the CI run number is the
        # display name for a run (EDT headings, trend points).
        "run_number": int(os.environ["GITHUB_RUN_NUMBER"])
        if os.environ.get("GITHUB_RUN_NUMBER", "").isdigit() else None,
        "timestamp": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "sut": cfg["sut"]["name"],
        "sut_repo": repo,
        "sut_ref": args.sut_ref,
        "sut_sha": sut_sha,
        "prev_sha": prev_sha,
        "compare_url": compare_url,
        "commits": commits,
        "changed_files": files,
        "changed_areas": changed_areas(cfg, files),
    }
    pathlib.Path(args.out).write_text(json.dumps(meta, indent=2))
    if args.github_output:
        with open(args.github_output, "a") as f:
            f.write(f"run_id={run_id}\n")
            f.write(f"sut_sha={sut_sha}\n")
            f.write(f"prev_sha={prev_sha}\n")
            f.write(f"matrix={json.dumps(build_matrix(cfg))}\n")
    print(f"run {run_id}: {repo}@{sut_sha[:7]} prev={prev_sha[:7] or 'none'} "
          f"areas={meta['changed_areas']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
