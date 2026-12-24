"""Reporting canary: flagged, excluded from gate and pass rate."""

import json
import subprocess
import sys

from ingester.check_regressions import main as gate_main


def _doc(test_id, status, canary=False):
    return {
        "config": "pbe2027", "test_id": test_id, "status": status,
        "failure_message": "Reporting canary: intentional failure" if canary else "",
        "failure_signature": "sha256:canary" if canary else "",
        "is_new_failure": False, "canary": canary,
    }


def _write_ndjson(path, docs):
    path.write_text("\n".join(json.dumps(d) for d in docs) + "\n")
    return path


def test_gate_ignores_canary(tmp_path, monkeypatch):
    nd = _write_ndjson(tmp_path / "r.ndjson", [
        _doc("tests.test_smoke_counts#test_reporting_canary", "failed", canary=True),
        _doc("tests.test_smoke_counts#test_index", "passed"),
    ])
    monkeypatch.setattr(sys, "argv", ["check_regressions.py", "--ndjson", str(nd)])
    assert gate_main() == 0


def test_gate_still_fails_real_failures(tmp_path, monkeypatch):
    nd = _write_ndjson(tmp_path / "r.ndjson", [
        _doc("tests.test_smoke_counts#test_reporting_canary", "failed", canary=True),
        _doc("tests.test_site_pages#test_page", "failed"),
    ])
    monkeypatch.setattr(sys, "argv", ["check_regressions.py", "--ndjson", str(nd)])
    assert gate_main() == 1


def test_publish_excludes_canary_from_totals(tmp_path):
    meta = {"run_id": "2026-12-03_000000_abc1234", "run_number": 99,
            "timestamp": "2026-12-03T00:00:00Z", "sut": "studytools",
            "sut_sha": "abc1234", "prev_sha": "", "compare_url": "",
            "changed_areas": [], "changed_files": []}
    (tmp_path / "meta.json").write_text(json.dumps(meta))
    nd = _write_ndjson(tmp_path / "r.ndjson", [
        _doc("tests.test_smoke_counts#test_reporting_canary", "failed", canary=True),
        _doc("tests.test_smoke_counts#test_reporting_canary", "failed", canary=True),
        _doc("tests.test_smoke_counts#test_index", "passed"),
        _doc("tests.test_smoke_counts#test_help", "passed"),
    ])
    out = subprocess.run(
        [sys.executable, "ingester/publish.py", "--ndjson", str(nd),
         "--run-meta", str(tmp_path / "meta.json"),
         "--out", str(tmp_path / "out")],
        capture_output=True, text=True)
    assert out.returncode == 0, out.stderr
    manifest = json.loads((tmp_path / "out" / "manifest.json").read_text())
    entry = manifest["runs"][-1]
    assert entry["totals"] == {"passed": 2, "failed": 0, "broken": 0, "skipped": 0}
    assert entry["canary_failed"] == 2
    assert entry["pass_rate"] == 100.0
    assert entry["new_failures"] == 0
