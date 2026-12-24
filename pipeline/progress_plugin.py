"""Pytest plugin streaming test counts into the leg progress file.

Loaded by run_leg.py via `-p pipeline.progress_plugin` (TESTER_ROOT is
on PYTHONPATH for the pytest subprocess). Environment:

  PROGRESS_FILE        leg progress JSON written by ingester.progress
  PROGRESS_SUITE       suite name (unit | site-pages | smoke-counts)
  PROGRESS_BASE_DONE / _TOTAL / _PASSED / _FAILED
                       cumulative counts from earlier suites
  PROGRESS_S3_URI      upload target for the progress file (optional)
  R2_ENDPOINT          S3 endpoint for the upload (optional)

Counts merge into the progress file with
ingester.progress.apply_suite_counts and upload at most every few
seconds. Without PROGRESS_FILE the plugin is inert.
"""

import json
import os
import pathlib
import time

from ingester.progress import apply_suite_counts, write_progress_file

_state = None


class _Counts:
    def __init__(self):
        self.file = os.environ.get("PROGRESS_FILE", "")
        self.suite = os.environ.get("PROGRESS_SUITE", "")
        self.s3_uri = os.environ.get("PROGRESS_S3_URI", "")
        self.endpoint = os.environ.get("R2_ENDPOINT", "")
        self.base = {
            "done": int(os.environ.get("PROGRESS_BASE_DONE", "0")),
            "total": int(os.environ.get("PROGRESS_BASE_TOTAL", "0")),
            "passed": int(os.environ.get("PROGRESS_BASE_PASSED", "0")),
            "failed": int(os.environ.get("PROGRESS_BASE_FAILED", "0")),
        }
        self.done = 0
        self.total = 0
        self.passed = 0
        self.failed = 0
        self._last_write = 0.0

    def _flush(self, force=False):
        if not self.file:
            return
        now = time.monotonic()
        if not force and now - self._last_write < 3.0:
            return
        self._last_write = now
        path = pathlib.Path(self.file)
        try:
            state = json.loads(path.read_text())
        except (OSError, ValueError):
            state = {}
        state = apply_suite_counts(state, self.base, {
            "suite": self.suite, "done": self.done, "total": self.total,
            "passed": self.passed, "failed": self.failed,
        })
        try:
            write_progress_file(path, state, self.s3_uri, self.endpoint)
        except OSError:
            return


def pytest_configure(config):
    global _state
    _state = _Counts()


def pytest_collection_finish(session):
    if _state is not None:
        _state.total = len(session.items)
        _state._flush(force=True)


def pytest_runtest_logreport(report):
    if _state is None:
        return
    if report.when == "call" or (report.when == "setup" and report.failed):
        _state.done += 1
        if report.passed:
            _state.passed += 1
        elif report.failed:
            _state.failed += 1
        _state._flush()


def pytest_sessionfinish(session, exitstatus):
    if _state is not None:
        _state._flush(force=True)
