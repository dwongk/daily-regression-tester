import json
import pathlib
import subprocess
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent / "ingester"))

from ingester.progress import Reporter, apply_suite_counts, s3_uri_for  # noqa: E402


class FakeClock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


def make_reporter(tmp_path, uploads, clock):
    return Reporter(
        "pbe2027", "run-1", tmp_path / "progress.json",
        s3_uri="s3://bucket/progress/run-1/pbe2027.json",
        uploader=lambda p, uri, ep: uploads.append(uri) or True,
        min_interval=5.0, clock=clock)


def test_reporter_stages_and_upload_throttle(tmp_path):
    uploads = []
    clock = FakeClock()
    r = make_reporter(tmp_path, uploads, clock)
    r.stage("starting")
    assert len(uploads) == 1  # stage changes force an upload
    r.stage("generating")
    assert len(uploads) == 2
    state = json.loads((tmp_path / "progress.json").read_text())
    assert state["stage"] == "generating"
    assert state["stage_index"] == 1
    r.done("778 passed · 0 failed")
    state = json.loads((tmp_path / "progress.json").read_text())
    assert state["stage"] == "done"
    assert state["message"] == "778 passed · 0 failed"


def test_reporter_failed(tmp_path):
    r = make_reporter(tmp_path, [], FakeClock())
    r.failed("RuntimeError: gen_xref exited with code 1")
    state = json.loads((tmp_path / "progress.json").read_text())
    assert state["stage"] == "failed"
    assert "gen_xref" in state["message"]


def test_apply_suite_counts_cumulative():
    state = {"stage": "site-pages"}
    base = {"done": 41, "total": 41, "passed": 41, "failed": 0}
    merged = apply_suite_counts(state, base, {
        "suite": "site-pages", "done": 100, "total": 255,
        "passed": 99, "failed": 1})
    assert merged["tests_done"] == 141
    assert merged["tests_total"] == 296
    assert merged["passed"] == 140
    assert merged["failed"] == 1
    assert merged["suite"] == "site-pages"


def test_progress_plugin_streams_counts(tmp_path):
    """Run a tiny pytest session with the plugin and check the merged
    progress file: collection total, per-test counts, base folding."""
    root = pathlib.Path(__file__).resolve().parent.parent
    progress_file = tmp_path / "progress.json"
    progress_file.write_text(json.dumps({"stage": "unit", "tests_done": 0}))
    test_file = tmp_path / "test_tiny.py"
    test_file.write_text(
        "def test_a():\n    assert True\n\n"
        "def test_b():\n    assert True\n\n"
        "def test_c():\n    assert False\n")
    env = {
        "PYTHONPATH": str(root),
        "PROGRESS_FILE": str(progress_file),
        "PROGRESS_SUITE": "unit",
        "PROGRESS_BASE_DONE": "10",
        "PROGRESS_BASE_TOTAL": "10",
        "PROGRESS_BASE_PASSED": "10",
        "PROGRESS_BASE_FAILED": "0",
        "PATH": "/usr/bin:/bin",
    }
    result = subprocess.run(
        [sys.executable, "-m", "pytest", str(test_file), "-q",
         "-p", "pipeline.progress_plugin", "-p", "no:cacheprovider"],
        capture_output=True, text=True, env=env, cwd=tmp_path)
    assert result.returncode == 1  # one failing test
    state = json.loads(progress_file.read_text())
    assert state["tests_done"] == 13
    assert state["tests_total"] == 13
    assert state["passed"] == 12
    assert state["failed"] == 1
    assert state["suite"] == "unit"


def test_s3_uri_for():
    assert s3_uri_for("", "current.json") == ""
    assert s3_uri_for("s3://b/progress/", "current.json") == "s3://b/progress/current.json"
    assert s3_uri_for("s3://b/progress", "r1", "pbe2027.json") == "s3://b/progress/r1/pbe2027.json"


def test_cli_env_defaults(tmp_path):
    """CLI picks up PROGRESS_RUN_ID from the environment (workflow job
    env), so call sites need no --run-id/--s3-prefix/--endpoint flags."""
    root = pathlib.Path(__file__).resolve().parent.parent
    env = {"PROGRESS_RUN_ID": "env-run-1", "PATH": "/usr/bin:/bin"}
    result = subprocess.run(
        [sys.executable, str(root / "ingester" / "progress.py"), "init",
         "--config", str(root / "config" / "studytools.yaml"),
         "--out-dir", str(tmp_path)],
        capture_output=True, text=True, env=env, cwd=root)
    assert result.returncode == 0, result.stderr
    current = json.loads((tmp_path / "current.json").read_text())
    assert current["run_id"] == "env-run-1"
    assert current["configs"] == ["pbe2027", "bb2027", "bb2026"]
    prepare = json.loads((tmp_path / "prepare.json").read_text())
    assert prepare["stage"] == "done"
    result = subprocess.run(
        [sys.executable, str(root / "ingester" / "progress.py"), "finish",
         "--state", "done", "--out-dir", str(tmp_path)],
        capture_output=True, text=True, env=env, cwd=root)
    assert result.returncode == 0, result.stderr
    assert json.loads((tmp_path / "current.json").read_text())["state"] == "done"
