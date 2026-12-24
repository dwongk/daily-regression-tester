"""Grafana Phase 1: sampler parsing, metrics payload, log backfill."""

import json
import sys

from pipeline import backfill_logs
from pipeline.backfill_logs import parse_compose_log, service_of
from pipeline.container_sampler import (
    LifetimeTracker, lp, parse_pair, parse_size, parse_stats_line)
from pipeline.push_metrics import build_lines, job_config


# ---- container_sampler -------------------------------------------------

def test_parse_size_units():
    assert parse_size("0B") == 0
    assert parse_size("1.5kB") == 1500
    assert parse_size("123MiB") == 123 * 1024**2
    assert parse_size("1.9GiB") == 1.9 * 1024**3
    assert parse_size("junk") == 0


def test_parse_stats_line():
    s = parse_stats_line({
        "Name": "rt-bb2027-42-web-1", "CPUPerc": "87.50%",
        "MemUsage": "640MiB / 1.9GiB", "NetIO": "1.2kB / 3.4MB",
        "BlockIO": "10MB / 2MB", "PIDs": "14"})
    assert s["cpu_percent"] == 87.5
    assert s["memory_bytes"] == 640 * 1024**2
    assert s["network_tx_bytes"] == 3.4 * 10**6
    assert s["pids"] == 14


def test_parse_stats_line_docker_placeholders():
    # Docker reports unavailable stats as '--' (seen for PIDs on CI
    # runners); the sample must survive with 0s, not be dropped.
    s = parse_stats_line({
        "Name": "rt-bb2027-42-web-1", "CPUPerc": "--%",
        "MemUsage": "640MiB / 1.9GiB", "NetIO": "1.2kB / 3.4MB",
        "BlockIO": "10MB / 2MB", "PIDs": "--"})
    assert s["cpu_percent"] == 0.0
    assert s["pids"] == 0
    assert s["memory_bytes"] == 640 * 1024**2


def test_collect_lines_skips_placeholder_rows(monkeypatch):
    # A container that vanished mid-`docker stats` can appear as a
    # placeholder row with Name '--'; it must not become a series.
    from pipeline import container_sampler
    from pipeline.container_sampler import LifetimeTracker, collect_lines

    def fake_sample(name):
        return {"name": name, "cpu_percent": 1.0, "memory_bytes": 10,
                "memory_limit_bytes": 100, "network_rx_bytes": 0,
                "network_tx_bytes": 0, "block_read_bytes": 0,
                "block_write_bytes": 0, "pids": 1}

    monkeypatch.setattr(container_sampler, "service_map",
                        lambda: {"web-1": "web"})
    monkeypatch.setattr(container_sampler, "docker_stats",
                        lambda: [fake_sample("web-1"), fake_sample("--"),
                                 fake_sample("")])
    monkeypatch.setattr(container_sampler, "runner_metrics",
                        lambda state: ({}, state))
    lines, names, _ = collect_lines("bb2027", "r1", LifetimeTracker(),
                                    set(), {}, 123, build="45")
    assert names == {"web-1"}
    assert len(lines) == 1
    assert "container=web" in lines[0]
    assert "--" not in lines[0]


def test_lp_escapes_tags_and_types():
    line = lp("container", {"config": "bb 2027", "run_id": "r=1"},
              {"up": 1, "cpu_percent": 12.5}, 123)
    assert "config=bb\\ 2027" in line
    assert "run_id=r\\=1" in line
    assert "up=1i" in line
    assert "cpu_percent=12.5" in line
    assert line.endswith(" 123")


def test_lifetime_tracker():
    t = LifetimeTracker()
    t.handle("start", "web-1", 100.0)
    t.handle("restart", "web-1", 130.0)
    t.handle("die", "web-1", 160.0)
    assert t.drain_lifetimes() == [("web-1", 30.0)]
    assert t.restarts["web-1"] == 1
    assert t.drain_lifetimes() == []


# ---- push_metrics ------------------------------------------------------

def _doc(config, test_id, status, canary=False, new=False):
    return {"config": config, "test_id": test_id, "status": status,
            "failure_signature": "sha256:abc" if status != "passed" else "",
            "canary": canary, "is_new_failure": new}


META = {"run_id": "2026-12-04_061700_24b5105", "sut_sha": "24b5105abc",
        "timestamp": "2026-12-04T06:17:00+00:00", "run_number": 19}


def test_build_lines_gate_canary_and_failures():
    docs = [
        _doc("pbe2027", "t#test_a", "passed"),
        _doc("pbe2027", "t#test_reporting_canary", "failed", canary=True),
        _doc("bb2027", "t#test_b", "failed", new=True),
    ]
    lines = build_lines(docs, META, None, {"results-bb2027": 2048},
                        "123456", "schedule")
    text = "\n".join(lines)
    assert "gate_passed=0i" in text          # real failure -> gate red
    assert "canary_failures=1i" in text
    assert "new_failures=1i" in text
    assert "regression_test,build=19,canary=true" in text
    assert "test=t#test_b" in text
    assert "regression_artifact,artifact=results-bb2027,build=19" in text
    assert "bytes=2048i" in text
    assert "sut_sha=24b5105abc" in text
    assert "github_run_id=123456" in text
    # Build number (GITHUB_RUN_NUMBER, as on the Cloudflare
    # dashboard) rides on every per-run series so Grafana can
    # display it instead of the full run_id.
    assert "build=19" in text
    assert all("build=19" in ln.split(" ")[0]
               for ln in lines if not ln.startswith("regression_latest"))


def test_build_lines_green_run():
    docs = [_doc("pbe2027", "t#test_a", "passed"),
            _doc("pbe2027", "t#test_reporting_canary", "failed", canary=True)]
    text = "\n".join(build_lines(docs, META, None, {}, "1", "schedule"))
    assert "gate_passed=1i" in text
    assert "pass_rate=1.0" in text


def test_build_lines_latest_series_have_no_run_id():
    # regression_latest series carry no run_id label so each run
    # overwrites the same series; stats/alerts read "latest run"
    # values without summing across runs in the window.
    docs = [_doc("pbe2027", "t#test_a", "passed"),
            _doc("pbe2027", "t#test_reporting_canary", "failed", canary=True)]
    lines = build_lines(docs, META, None, {}, "1", "schedule")
    latest = [ln for ln in lines if ln.startswith("regression_latest")]
    assert latest
    assert all("run_id=" not in ln.split(" ")[0] for ln in latest)
    joined = "\n".join(latest)
    assert "gate_passed=1i" in joined
    assert "canary_failures=1i" in joined
    assert "regression_latest,config=pbe2027 pass_rate=1.0" in joined


def test_build_lines_jobs_and_queue():
    jobs = {"created_at": "2026-12-04T06:10:00Z", "jobs": [
        {"name": "prepare", "started_at": "2026-12-04T06:17:00Z",
         "completed_at": "2026-12-04T06:18:00Z"},
        {"name": "test (bb2027)", "started_at": "2026-12-04T06:18:10Z",
         "completed_at": "2026-12-04T06:24:10Z"},
    ]}
    text = "\n".join(build_lines([], META, jobs, {}, "9", "schedule"))
    assert "regression_job,build=19,config=bb2027,job=test" in text
    assert "duration_seconds=360.0" in text
    assert "config=total" in text
    assert "queue_seconds=420.0" in text     # 06:10 -> 06:17



def test_job_config_parse():
    assert job_config("test (pbe2027)") == ("test", "pbe2027")
    assert job_config("report") == ("report", "all")


# ---- backfill_logs -----------------------------------------------------

def test_loki_counts_uses_query_range(monkeypatch):
    import pipeline.backfill_logs as bl
    seen = {}

    def fake_request(base, path, user, token, data=None, params=None):
        seen["path"] = path
        seen["params"] = params
        return {"data": {"result": [
            {"metric": {"service": "web"},
             "values": [[1, "3"], [2, "7"]]}]}}

    monkeypatch.setattr(bl, "loki_request", fake_request)
    counts = bl.loki_counts("https://loki.example", "1", "t",
                            "2026-12-03_193412_24b5105", "bb2027")
    assert seen["path"] == "/loki/api/v1/query_range"
    assert counts == {"web": 7}          # last value wins


def test_loki_request_empty_body_is_success(monkeypatch):
    # Loki push success is 204 with an empty body; that must not be
    # treated as a non-JSON failure.
    import io
    import pipeline.backfill_logs as bl

    class FakeResp(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    monkeypatch.setattr(bl.urllib.request, "urlopen",
                        lambda req, timeout=30: FakeResp(b""))
    assert bl.loki_request("https://loki.example", "/loki/api/v1/push",
                           "1", "t", data={"streams": []}) == {}


def test_service_of_short_prefix():
    from pipeline.backfill_logs import service_of
    assert service_of("gen_xref-1") == "gen_xref"
    assert service_of("web-1") == "web"
    assert service_of("rt-bb2026-2834-gen_xref-1") == "gen_xref"
    assert service_of("rt-pbe2027-3318-redis-1") == "redis"


def test_next_wait_compensates_collect_time():
    from pipeline.container_sampler import next_wait
    assert next_wait(10, 2.7) == 7.3
    assert next_wait(10, 0.0) == 10.0
    assert next_wait(10, 12.0) == 0.0     # overrun: poll again now


def test_service_of():
    assert service_of("rt-pbe2027-1234-gen_xref-1") == "gen_xref"
    assert service_of("rt-bb2026-9-web-1") == "web"


def test_parse_compose_log():
    grouped = parse_compose_log(
        "rt-bb2027-9-web-1   | GET /mark 200\n"
        "rt-bb2027-9-redis-1 | DBSIZE keys=8\n"
        "rt-bb2027-9-web-1   | WARN mismatch\n"
        "not a compose line\n")
    assert grouped["web"] == ["GET /mark 200", "WARN mismatch"]
    assert grouped["redis"] == ["DBSIZE keys=8"]


def test_push_metrics_dry_run_smoke(tmp_path, monkeypatch, capsys):
    from pipeline.push_metrics import main
    meta = tmp_path / "run-meta.json"
    meta.write_text(json.dumps(META))
    nd = tmp_path / "r.ndjson"
    nd.write_text(json.dumps(_doc("pbe2027", "t#test_a", "passed")) + "\n")
    monkeypatch.setattr(sys, "argv", [
        "push_metrics.py", "--run-meta", str(meta), "--ndjson", str(nd),
        "--dry-run"])
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    assert main() == 0
    assert "regression_run" in capsys.readouterr().out


def test_backfill_recount_ignores_backfill_only_services():
    grouped = {"web": [1], "redis": [1], "gen_xref": [1]}
    # gen_xref at 0 forever must not hold polling open.
    assert not backfill_logs.needs_recount(
        {"web": 5, "redis": 3, "gen_xref": 0}, grouped)
    assert backfill_logs.needs_recount(
        {"web": 5, "redis": 0, "gen_xref": 0}, grouped)


def test_backfill_stability_requires_every_live_service():
    grouped = {"web": [1], "redis": [1], "gen_xref": [1]}
    stable_partial = {"web": 258, "redis": 0, "gen_xref": 0}
    assert not backfill_logs.counts_stable(
        stable_partial, dict(stable_partial), grouped)
    landed = {"web": 258, "redis": 75, "gen_xref": 0}
    assert backfill_logs.counts_stable(landed, dict(landed), grouped)
    assert not backfill_logs.counts_stable(
        landed, {"web": 200, "redis": 75, "gen_xref": 0}, grouped)
