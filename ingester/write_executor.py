#!/usr/bin/env python3
"""Write Allure executor.json linking a report to its CI run.

Used by the daily workflow. Allure
reads executor.json from the results directory at generate time;
history/trend points then carry the build name and link back to
the CI run instead of showing a bare sequence number.
"""

import argparse
import json
import pathlib


def build_executor(run_id, build_order, build_url, report_url,
                   server_url="https://github.com", repository=""):
    return {
        "name": "GitHub Actions",
        "type": "github",
        "url": f"{server_url}/{repository}/actions",
        "buildOrder": int(build_order),
        "buildName": run_id,
        "buildUrl": build_url,
        "reportName": f"Allure report {run_id}",
        "reportUrl": report_url,
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--run-id", required=True)
    ap.add_argument("--build-order", required=True, type=int)
    ap.add_argument("--build-url", required=True)
    ap.add_argument("--report-url", required=True)
    ap.add_argument("--server-url", default="https://github.com")
    ap.add_argument("--repository", default="")
    ap.add_argument("--out", required=True)
    args = ap.parse_args()
    executor = build_executor(args.run_id, args.build_order,
                              args.build_url, args.report_url,
                              args.server_url, args.repository)
    pathlib.Path(args.out).write_text(json.dumps(executor))
    print(f"executor.json written for {args.run_id} (build {args.build_order})")


if __name__ == "__main__":
    main()
