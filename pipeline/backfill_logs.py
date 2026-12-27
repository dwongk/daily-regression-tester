#!/usr/bin/env python3
"""Verify container logs reached Loki; backfill from compose.log if not.

Alloy tails container logs live during each leg. This report-job step
compares Loki's line count per (config, service) for the run against
the compose.log saved in the leg artifacts. Any service with zero
lines in Loki (Alloy failed or the runner died early) gets its
compose.log lines pushed directly with source="file-backfill", so the
dashboard's log links still resolve. Services with partial counts are
reported but not backfilled (live tail + file would duplicate lines;
compose.log remains in the artifacts as ground truth).

Fail-open: errors print a warning and exit 0.
"""

import argparse
import base64
import json
import os
import pathlib
import re
import sys
import urllib.parse
import urllib.request
from datetime import datetime, timezone

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))
from common.retrying import with_retry  # noqa: E402
from push_metrics import parse_ts  # noqa: E402

LINE_RE = re.compile(r"^(\S+)\s*\|\s?(.*)$")


# Services Alloy cannot ship live (short-lived: exits before
# discovery sees it), so their Loki count is always 0 until
# backfilled. They must not hold the recount polling open.
BACKFILL_ONLY_SERVICES = {"gen_xref"}


def live_services(grouped):
    """Services expected to arrive via live shipping."""
    return {s for s, lines in grouped.items()
            if lines and s not in BACKFILL_ONLY_SERVICES}


def needs_recount(counts, grouped):
    """True while any live-shipped service still reads 0."""
    return any(counts.get(s, 0) == 0 for s in live_services(grouped))


def counts_stable(counts, previous, grouped):
    """True when counts stopped changing AND every live-shipped
    service has landed (a stable zero for one service while
    another is nonzero can still be ingestion lag — build 31
    pbe2027 redis backfilled early that way)."""
    return (counts == previous
            and all(counts.get(s, 0) > 0 for s in live_services(grouped)))


def service_of(container_name):
    """Container name -> compose service.

    Handles both compose.log prefix shapes: the full container name
    'rt-pbe2027-1234-gen_xref-1' and the short 'gen_xref-1'. The
    result must match Alloy's `service` label (the compose service
    name) or the Loki count lookup misses and backfill duplicates
    lines that arrived live.
    """
    name = re.sub(r"-\d+$", "", container_name)
    return name.rsplit("-", 1)[-1]


def parse_compose_log(text):
    """compose.log -> {service: [lines]}."""
    grouped = {}
    for raw in text.splitlines():
        m = LINE_RE.match(raw)
        if not m:
            continue
        grouped.setdefault(service_of(m.group(1)), []).append(m.group(2))
    return grouped


def loki_base(push_url):
    return push_url.removesuffix("/loki/api/v1/push")


# Queries are GETs; pushes repeat identical stream/timestamps/lines,
# which Loki dedupes. Both are safe to retry.
@with_retry(label="loki request")
def loki_request(base, path, user, token, data=None, params=None):
    url = base + path
    if params:
        url += "?" + urllib.parse.urlencode(params)
    body = json.dumps(data).encode() if data is not None else None
    req = urllib.request.Request(url, data=body,
                                 method="POST" if data is not None else "GET")
    cred = base64.b64encode(f"{user}:{token}".encode()).decode()
    req.add_header("Authorization", f"Basic {cred}")
    if body is not None:
        req.add_header("Content-Type", "application/json")
    with urllib.request.urlopen(req, timeout=30) as resp:
        raw = resp.read()
    if not raw:
        return {}  # push success is 204 No Content with an empty body
    try:
        return json.loads(raw)
    except ValueError:
        raise RuntimeError(
            f"Loki {path} returned non-JSON "
            f"({len(raw)} bytes): {raw[:200]!r}") from None


def loki_counts(base, user, token, run_id, config):
    """{service: line_count} for this run+config from Loki."""
    query = (f'sum by (service) (count_over_time('
             f'{{job="regression-tester", run_id="{run_id}", '
             f'config="{config}"}}[3h]))')
    # query_range with an explicit window ending now; the instant
    # /query endpoint returned a non-JSON body from Grafana Cloud
    # Loki (observed in production), so use the range API and take each
    # series' last value.
    end_ns = int(datetime.now(timezone.utc).timestamp() * 1e9)
    payload = loki_request(base, "/loki/api/v1/query_range", user, token,
                           params={"query": query,
                                   "start": str(end_ns - 3 * 3600 * 1_000_000_000),
                                   "end": str(end_ns),
                                   "step": "60"})
    counts = {}
    for result in payload.get("data", {}).get("result", []):
        service = result.get("metric", {}).get("service", "")
        try:
            # Max across steps, not the last step: with coarse steps
            # the final aligned step can predate the run's samples
            # and read 0 while lines exist (observed in production).
            counts[service] = max(int(float(v[1]))
                                  for v in result["values"])
        except (KeyError, IndexError, ValueError):
            continue
    return counts


def backfill_stream(base, user, token, run_id, config, service, lines,
                    base_ns, build=""):
    values = [[str(base_ns + i * 1_000_000), line]
              for i, line in enumerate(lines)]
    labels = {"job": "regression-tester", "config": config,
              "service": service, "container": service,
              "run_id": run_id, "source": "file-backfill"}
    if build:
        # Match Alloy's build label (GITHUB_RUN_NUMBER) so the
        # dashboard's Build variable filters backfilled lines too.
        labels["build"] = build
    stream = {"stream": labels, "values": values}
    loki_request(base, "/loki/api/v1/push", user, token,
                 data={"streams": [stream]})


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--run-meta", required=True)
    ap.add_argument("--legs", required=True)
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    url = os.environ.get("LOKI_URL", "")
    user = os.environ.get("LOKI_USER", "")
    token = os.environ.get("LOKI_TOKEN", "")
    if not args.dry_run and not (url and user and token):
        print("backfill_logs: Loki env not set; skipping")
        return 0
    try:
        meta = json.loads(pathlib.Path(args.run_meta).read_text())
        run_id = meta.get("run_id", "")
        build = str(meta["run_number"]) if meta.get("run_number") else ""
        base_ts = parse_ts(meta.get("timestamp", "")) or datetime.now(timezone.utc)
        base_ns = int(base_ts.timestamp() * 1e9)
        base = loki_base(url)
        log_paths = sorted(pathlib.Path(args.legs).rglob("compose.log"))
        if not log_paths:
            print("backfill_logs: no compose.log found under legs; "
                  "nothing to verify")
        for log_path in log_paths:
            config = next((p.removeprefix("results-") for p in log_path.parts
                           if p.startswith("results-")), "")
            grouped = parse_compose_log(log_path.read_text(errors="replace"))
            counts = {} if args.dry_run else loki_counts(
                base, user, token, run_id, config)
            # Ingestion-lag guard: while any service reads 0, keep
            # recounting (Grafana Cloud ingestion can lag the Alloy
            # flush by minutes; a single 20s recount still read 0
            # for builds 26-27 and produced duplicate lines).
            attempts = 0
            previous = None
            while not args.dry_run and attempts < 8 and needs_recount(
                    counts, grouped):
                # Stability break only once every live-shipped
                # service has landed and counts stopped changing:
                # two all-zero reads 30s apart can just mean
                # Grafana Cloud ingestion has not landed yet
                # (build 29 pbe2027 duplicated that way), and one
                # service stable at 0 while another is nonzero is
                # still lag (build 31 pbe2027 redis). Otherwise
                # keep polling the full window.
                if counts_stable(counts, previous, grouped):
                    break
                previous = counts
                import time
                time.sleep(30)
                counts = loki_counts(base, user, token, run_id, config)
                attempts += 1
            for service, lines in sorted(grouped.items()):
                have = counts.get(service, 0)
                if args.dry_run:
                    print(f"{config}/{service}: file={len(lines)} (dry-run)")
                elif have == 0 and lines:
                    try:
                        backfill_stream(base, user, token, run_id, config,
                                        service, lines, base_ns,
                                        build=build)
                        print(f"{config}/{service}: loki=0 "
                              f"file={len(lines)} -> backfilled")
                    except Exception as exc:  # keep going per service
                        print(f"{config}/{service}: loki=0 "
                              f"file={len(lines)} -> backfill failed: {exc}",
                              file=sys.stderr)
                else:
                    print(f"{config}/{service}: loki={have} file={len(lines)} ok")
    except Exception as exc:  # fail-open
        print(f"backfill_logs: failed (ignored): {exc}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
