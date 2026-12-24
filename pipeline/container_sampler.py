#!/usr/bin/env python3
"""Sample Docker container metrics during a test leg and push them to
Grafana Cloud Metrics (Influx line protocol over HTTPS).

Runs in the background beside run_leg.py on the GitHub runner:
  - polls `docker stats` every --interval seconds (CPU, memory,
    network, block I/O, PIDs, up/down per container),
  - listens to `docker events` for exact start/die/restart times
    (container lifetimes),
  - reads runner CPU/memory/disk from /proc,
  - batches line protocol and POSTs it to Grafana Cloud.

Monitoring must never break the tester: every push failure is logged
and dropped, and with no Grafana env set the sampler exits 0 at once
(so the workflow is safe before the secrets exist).

Line protocol note: Grafana Cloud converts `measurement field` into
the Prometheus series `measurement_field`, so measurement "container"
with field "cpu_percent" becomes container_cpu_percent.
"""

import argparse
import base64
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
import urllib.request

SIZE_UNITS = {
    "B": 1, "kB": 10**3, "KB": 10**3, "MB": 10**6, "GB": 10**9, "TB": 10**12,
    "KiB": 1024, "MiB": 1024**2, "GiB": 1024**3, "TiB": 1024**4,
}


def parse_size(text):
    """'123MiB' / '1.2kB' / '0B' -> bytes (float)."""
    m = re.match(r"\s*([\d.]+)\s*([A-Za-z]+)\s*$", text or "")
    if not m:
        return 0.0
    return float(m.group(1)) * SIZE_UNITS.get(m.group(2), 1)


def parse_pair(text):
    """'1.2kB / 3.4MB' -> (rx_bytes, tx_bytes)."""
    parts = (text or "").split("/")
    if len(parts) != 2:
        return 0.0, 0.0
    return parse_size(parts[0]), parse_size(parts[1])


def _safe_float(text):
    """float() that treats docker's '--' placeholders as 0."""
    try:
        return float(str(text).strip().rstrip("%"))
    except (TypeError, ValueError):
        return 0.0


def _safe_int(text):
    try:
        return int(str(text).strip())
    except (TypeError, ValueError):
        return 0


def parse_stats_line(obj):
    """One `docker stats --format '{{json .}}'` object -> sample dict.

    Docker reports unavailable stats as '--' (notably PIDs on some
    runner cgroup setups); those must parse as 0, not drop the sample.
    """
    mem_used, mem_limit = parse_pair(obj.get("MemUsage", ""))
    net_rx, net_tx = parse_pair(obj.get("NetIO", ""))
    blk_r, blk_w = parse_pair(obj.get("BlockIO", ""))
    return {
        "name": obj.get("Name", ""),
        "cpu_percent": _safe_float(obj.get("CPUPerc") or 0),
        "memory_bytes": mem_used,
        "memory_limit_bytes": mem_limit,
        "network_rx_bytes": net_rx,
        "network_tx_bytes": net_tx,
        "block_read_bytes": blk_r,
        "block_write_bytes": blk_w,
        "pids": _safe_int(obj.get("PIDs") or 0),
    }


def escape_tag(value):
    return str(value).replace("\\", "\\\\").replace(",", "\\,") \
        .replace("=", "\\=").replace(" ", "\\ ")


def lp(measurement, tags, fields, ts_ns):
    """Build one Influx line-protocol line."""
    tag_s = ",".join(f"{k}={escape_tag(v)}" for k, v in sorted(tags.items()))
    field_s = ",".join(
        f"{k}={v}i" if isinstance(v, int) else f"{k}={float(v)}"
        for k, v in sorted(fields.items()))
    head = measurement + ("," + tag_s if tag_s else "")
    return f"{head} {field_s} {ts_ns}"


class LifetimeTracker:
    """Tracks container start/die/restart from docker events."""

    def __init__(self):
        self.starts = {}
        self.restarts = {}
        self.pending_lifetimes = []  # (name, lifetime_seconds)

    def handle(self, action, name, ts):
        if action == "start":
            self.starts[name] = ts
        elif action == "die":
            start = self.starts.pop(name, None)
            if start is not None:
                self.pending_lifetimes.append((name, max(0.0, ts - start)))
        elif action == "restart":
            self.restarts[name] = self.restarts.get(name, 0) + 1
            self.starts[name] = ts

    def drain_lifetimes(self):
        out, self.pending_lifetimes = self.pending_lifetimes, []
        return out


def service_map():
    """container name -> compose service, via docker ps labels."""
    try:
        out = subprocess.run(
            ["docker", "ps", "--all", "--format",
             '{{.Names}}\t{{.Label "com.docker.compose.service"}}'],
            capture_output=True, text=True, timeout=15)
        mapping = {}
        for line in out.stdout.splitlines():
            parts = line.split("\t")
            if len(parts) == 2 and parts[1]:
                mapping[parts[0]] = parts[1]
        return mapping
    except Exception:
        return {}


def docker_stats():
    out = subprocess.run(
        ["docker", "stats", "--no-stream", "--format", "{{json .}}"],
        capture_output=True, text=True, timeout=30)
    if out.returncode != 0:
        print(f"sampler: docker stats rc={out.returncode}: "
              f"{out.stderr.strip()[:200]}", file=sys.stderr)
        return []
    samples = []
    skipped = 0
    for line in out.stdout.splitlines():
        line = line.strip()
        if line:
            try:
                samples.append(parse_stats_line(json.loads(line)))
            except (ValueError, TypeError):
                skipped += 1
    if skipped:
        print(f"sampler: skipped {skipped} unparseable stats line(s)",
              file=sys.stderr)
    return samples


def runner_metrics(prev_cpu):
    """Runner CPU% (delta), memory, disk. Returns (fields, cpu_state)."""
    fields = {}
    cpu_state = prev_cpu
    try:
        with open("/proc/stat") as f:
            parts = f.readline().split()[1:]
        vals = [int(v) for v in parts]
        idle = vals[3] + (vals[4] if len(vals) > 4 else 0)
        total = sum(vals)
        if prev_cpu is not None:
            dt, di = total - prev_cpu[0], idle - prev_cpu[1]
            fields["cpu_percent"] = 100.0 * (1 - di / dt) if dt > 0 else 0.0
        cpu_state = (total, idle)
    except Exception:
        pass
    try:
        mem = {}
        with open("/proc/meminfo") as f:
            for line in f:
                k, _, v = line.partition(":")
                mem[k] = int(v.split()[0]) * 1024
        fields["memory_total_bytes"] = mem.get("MemTotal", 0)
        fields["memory_used_bytes"] = mem.get("MemTotal", 0) - mem.get("MemAvailable", 0)
    except Exception:
        pass
    try:
        usage = shutil.disk_usage(".")
        fields["disk_used_bytes"] = usage.used
        fields["disk_total_bytes"] = usage.total
    except Exception:
        pass
    return fields, cpu_state


class Pusher:
    def __init__(self, url, user, token, dry_run=False):
        self.url, self.user, self.token = url, user, token
        self.dry_run = dry_run

    def push(self, lines):
        if not lines:
            return
        if self.dry_run:
            for line in lines:
                print(line)
            return
        try:
            body = ("\n".join(lines) + "\n").encode()
            req = urllib.request.Request(self.url, data=body, method="POST")
            cred = base64.b64encode(f"{self.user}:{self.token}".encode()).decode()
            req.add_header("Authorization", f"Basic {cred}")
            req.add_header("Content-Type", "text/plain")
            with urllib.request.urlopen(req, timeout=15) as resp:
                resp.read()
        except Exception as exc:  # monitoring never breaks the tester
            print(f"sampler: push failed (dropped): {exc}", file=sys.stderr)


def events_thread(tracker, stop):
    proc = None
    try:
        proc = subprocess.Popen(
            ["docker", "events", "--format", "{{json .}}",
             "--filter", "type=container",
             "--filter", "event=start", "--filter", "event=die",
             "--filter", "event=restart"],
            stdout=subprocess.PIPE, text=True)
        for line in proc.stdout:
            if stop.is_set():
                break
            try:
                ev = json.loads(line)
                name = (ev.get("Actor") or {}).get("Attributes", {}).get("name", "")
                ts = ev.get("timeNano", 0) / 1e9 or ev.get("time", 0)
                if name:
                    tracker.handle(ev.get("Action", ""), name, float(ts))
            except (ValueError, TypeError):
                continue
    except Exception as exc:
        print(f"sampler: docker events unavailable: {exc}", file=sys.stderr)
    finally:
        if proc is not None:
            try:
                proc.terminate()
            except Exception:
                pass


def next_wait(interval, elapsed):
    """Sleep remainder so polls start every `interval` seconds.

    Collect+push takes ~2-3s; sleeping the full interval after it
    stretched the effective cadence to ~12.7s at --interval 10.
    """
    return max(0.0, interval - elapsed)


def collect_lines(config, run_id, tracker, prev_names, cpu_state, ts_ns,
                  build=""):
    """One poll -> (lines, current_names, cpu_state)."""
    lines = []
    services = service_map()
    samples = docker_stats()
    names = set()

    def tags_for(service, name):
        tags = {"config": config, "container": service, "service": service,
                "instance_name": name, "run_id": run_id}
        if build:
            # Build number (GITHUB_RUN_NUMBER), as shown on the
            # Cloudflare dashboard; Grafana displays it instead of
            # the full run_id.
            tags["build"] = build
        return tags

    for s in samples:
        name = s["name"]
        if not name or name == "--":
            # A container that vanished mid-call can appear as a
            # placeholder row (Name '--'); it is not a real container
            # and must not become a series (build 45 pushed a
            # container="--" series this way).
            continue
        names.add(name)
        service = services.get(name, name)
        tags = tags_for(service, name)
        fields = {k: s[k] for k in (
            "cpu_percent", "memory_bytes", "memory_limit_bytes",
            "network_rx_bytes", "network_tx_bytes",
            "block_read_bytes", "block_write_bytes", "pids")}
        fields["up"] = 1
        fields["restarts_total"] = tracker.restarts.get(name, 0)
        lines.append(lp("container", tags, fields, ts_ns))
    for gone in prev_names - names:
        service = services.get(gone, gone)
        lines.append(lp("container", tags_for(service, gone),
                        {"up": 0}, ts_ns))
    for name, lifetime in tracker.drain_lifetimes():
        service = services.get(name, name)
        lines.append(lp("container", tags_for(service, name),
                        {"lifetime_seconds": lifetime}, ts_ns))
    rfields, cpu_state = runner_metrics(cpu_state)
    if rfields:
        rtags = {"config": config, "run_id": run_id}
        if build:
            rtags["build"] = build
        lines.append(lp("runner", rtags, rfields, ts_ns))
    return lines, names, cpu_state


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", required=True)
    ap.add_argument("--run-id", required=True)
    ap.add_argument("--build", default="",
                    help="build number label (GITHUB_RUN_NUMBER)")
    ap.add_argument("--interval", type=int, default=10)
    ap.add_argument("--dry-run", action="store_true",
                    help="print line protocol instead of pushing")
    ap.add_argument("--once", action="store_true", help="single poll, then exit")
    args = ap.parse_args()

    url = os.environ.get("GRAFANA_CLOUD_METRICS_URL", "")
    user = os.environ.get("GRAFANA_CLOUD_METRICS_USER", "")
    token = os.environ.get("GRAFANA_CLOUD_METRICS_TOKEN", "")
    if not args.dry_run and not (url and user and token):
        print("sampler: Grafana env not set; exiting (no-op)")
        return 0

    pusher = Pusher(url, user, token, dry_run=args.dry_run)
    tracker = LifetimeTracker()
    stop = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    signal.signal(signal.SIGINT, lambda *_: stop.set())
    thread = threading.Thread(target=events_thread, args=(tracker, stop),
                              daemon=True)
    thread.start()

    prev_names, cpu_state = set(), None
    while True:
        loop_start = time.monotonic()
        ts_ns = time.time_ns()
        try:
            lines, prev_names, cpu_state = collect_lines(
                args.config, args.run_id, tracker, prev_names, cpu_state,
                ts_ns, build=args.build)
            pusher.push(lines)
        except Exception as exc:
            print(f"sampler: poll failed (continuing): {exc}", file=sys.stderr)
        if args.once or stop.wait(next_wait(args.interval,
                                            time.monotonic() - loop_start)):
            break
    # Final flush so lifetimes recorded at compose-down are not lost.
    try:
        lines, _, _ = collect_lines(args.config, args.run_id, tracker,
                                    prev_names, cpu_state, time.time_ns(),
                                    build=args.build)
        pusher.push(lines)
    except Exception:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
