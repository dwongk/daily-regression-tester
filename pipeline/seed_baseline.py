#!/usr/bin/env python3
"""Accept an output-repository state as a configuration baseline.

The baseline is a pinned commit of the configuration's public output
repository (e.g. dwongk/pbe2027), not a copy of its files: this script
records the pin (repository, commit SHA, page counts) in
baselines/<sut>/<config>/baseline-meta.json — the only baseline file.
Daily legs check the output repository out at the pinned SHA and derive
baseline snapshots and row counts from it at run time.

Used by the promote-baseline workflow; also runnable locally against a
checkout of the output repository:

  seed_baseline.py --config-file config/studytools.yaml \
      --configuration pbe2027 --baseline-src path/to/pbe2027-checkout
"""

import argparse
import datetime
import json
import pathlib
import subprocess
import sys

TESTER_ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(TESTER_ROOT))
sys.path.insert(0, str(TESTER_ROOT / "ingester"))
from config_loader import get_configuration, load_config  # noqa: E402
from pipeline.sitepages import collect_counts  # noqa: E402


def page_counts_by_mode(baseline_src):
    """Count HTML pages per view, mirroring compare_sites.page_file_key's
    mode split: files under condensed/ are the condensed view."""
    pages = {"expanded": 0, "condensed": 0}
    for path in pathlib.Path(baseline_src).rglob("*.html"):
        rel = path.relative_to(baseline_src).as_posix()
        if rel == "robots.txt.html":
            continue
        condensed = rel == "condensed.html" or rel.startswith("condensed/")
        pages["condensed" if condensed else "expanded"] += 1
    return pages


def checkout_sha(baseline_src):
    try:
        out = subprocess.run(
            ["git", "-C", str(baseline_src), "rev-parse", "HEAD"],
            capture_output=True, text=True, timeout=30)
        return out.stdout.strip() if out.returncode == 0 else ""
    except Exception:
        return ""


def write_baseline(cfg, entry, baseline_src, output_repo_sha="", baseline_root=None):
    baseline_src = pathlib.Path(baseline_src)
    if not baseline_src.is_dir():
        raise RuntimeError(f"baseline source not found: {baseline_src}")
    root = pathlib.Path(baseline_root) if baseline_root else TESTER_ROOT / "baselines"
    baseline_dir = root / cfg["sut"]["name"] / entry["name"]
    baseline_dir.mkdir(parents=True, exist_ok=True)
    counts = collect_counts(baseline_src)
    pin = output_repo_sha or checkout_sha(baseline_src)
    # Re-accepting the already-pinned commit must be a no-op: keep the
    # existing accepted_at so the file is unchanged and the promote
    # workflow's diff check exits cleanly instead of opening a PR that
    # only bumps the timestamp.
    accepted_at = datetime.datetime.now(datetime.timezone.utc).strftime(
        "%Y-%m-%dT%H:%M:%SZ")
    meta_path = baseline_dir / "baseline-meta.json"
    if meta_path.exists():
        try:
            existing = json.loads(meta_path.read_text())
            if existing.get("output_repo_sha") == pin and existing.get("accepted_at"):
                accepted_at = existing["accepted_at"]
        except (ValueError, OSError):
            pass
    meta = {
        "configuration": entry["name"],
        "baseline_source": "output-repository",
        "output_repository": entry.get("output_repository", ""),
        "output_repo_sha": pin,
        "accepted_at": accepted_at,
        "pages": page_counts_by_mode(baseline_src),
        "counted_pages": len(counts),
    }
    meta_path.write_text(json.dumps(meta, indent=2))
    return meta


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--config-file", required=True)
    ap.add_argument("--configuration", required=True)
    ap.add_argument("--baseline-src", required=True,
                    help="checkout of the output repository at the commit to accept")
    ap.add_argument("--output-repo-sha", default="",
                    help="commit SHA being accepted (default: checkout HEAD)")
    args = ap.parse_args()

    cfg = load_config(args.config_file)
    entry = get_configuration(cfg, args.configuration)
    meta = write_baseline(cfg, entry, args.baseline_src, args.output_repo_sha)
    print(f"baseline {entry['name']}: {meta['output_repository']}"
          f"@{meta['output_repo_sha'][:7]} {meta['pages']}, "
          f"{meta['counted_pages']} counted pages")
    return 0


if __name__ == "__main__":
    sys.exit(main())
