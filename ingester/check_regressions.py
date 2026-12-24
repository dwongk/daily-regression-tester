#!/usr/bin/env python3
"""Fail the workflow when the daily run found regressions.

Reads the normalized NDJSON from summarize.py; exits 1 if any test is
failed or broken, so the scheduled run shows red in GitHub and the
notification reaches the maintainer. The report and publishing steps run before
this check, so a red run still produces its full report.
"""

import argparse
import json
import pathlib
import sys
from collections import Counter


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--ndjson", required=True)
    args = ap.parse_args()
    docs = [json.loads(line) for line in pathlib.Path(args.ndjson).read_text().splitlines() if line.strip()]
    # The reporting canary fails by design; it proves the pipeline
    # works and must never turn the run red.
    docs = [d for d in docs if not d.get("canary")]
    totals = Counter(d["status"] for d in docs)
    bad = totals["failed"] + totals["broken"]
    print(f"passed={totals['passed']} failed={totals['failed']} "
          f"broken={totals['broken']} skipped={totals['skipped']}")
    if bad:
        print(f"{bad} failing/broken test(s); see the daily report", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
