import json
import pathlib
import subprocess
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent / "ingester"))

from allure_summary import allure_summary  # noqa: E402


def make_report(tmp_path):
    widgets = tmp_path / "widgets"
    widgets.mkdir(parents=True)
    (widgets / "summary.json").write_text(json.dumps({
        "statistic": {"failed": 1, "broken": 2, "skipped": 3,
                      "passed": 100, "unknown": 0, "total": 106},
        "time": {"duration": 248265},
    }))
    (widgets / "categories.json").write_text(json.dumps({"items": [
        {"name": "Product defects", "children": [{}, {}]},
        {"name": "Test defects", "children": [{}]},
    ]}))
    return tmp_path


def test_allure_summary(tmp_path):
    summary = allure_summary(make_report(tmp_path))
    assert summary["total"] == 106
    assert summary["failed"] == 1 and summary["broken"] == 2
    assert summary["duration_ms"] == 248265
    assert summary["categories"] == {"Product defects": 2, "Test defects": 1}


def test_allure_summary_missing(tmp_path):
    assert allure_summary(tmp_path) is None





def test_publish_adds_allure(tmp_path):
    root = pathlib.Path(__file__).resolve().parent.parent
    report = make_report(tmp_path / "report")
    meta = tmp_path / "meta.json"
    meta.write_text(json.dumps({
        "run_id": "2026-12-02_000000_abc1234", "run_number": 8,
        "timestamp": "2026-12-02T00:00:00Z",
        "sut": "studytools", "sut_sha": "abc1234"}))
    ndjson = tmp_path / "results.ndjson"
    ndjson.write_text(json.dumps({
        "config": "pbe2027", "test_id": "t1", "status": "passed",
        "failure_signature": ""}) + "\n")
    out = tmp_path / "out"
    result = subprocess.run(
        [sys.executable, str(root / "ingester" / "publish.py"),
         "--ndjson", str(ndjson), "--run-meta", str(meta),
         "--allure-report", str(report), "--out", str(out)],
        capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    manifest = json.loads((out / "manifest.json").read_text())
    entry = manifest["runs"][0]
    assert entry["allure_key"] == "allure/2026-12-02_000000_abc1234.html.gz"
    assert entry["allure"]["duration_ms"] == 248265
    assert entry["run_number"] == 8
