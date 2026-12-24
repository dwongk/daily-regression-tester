"""Extract a compact Allure summary for the run manifest.

The dashboard keeps long-term trend data in manifest.json (one entry
per run, never pruned), so each run's Allure headline numbers are
copied there at publish time: test totals, wall-clock duration, and
category counts. The full single-file Allure report is stored
separately in R2 (see docs/design.md for the storage budget).
"""

import json
import pathlib


def _read_json(path):
    try:
        return json.loads(pathlib.Path(path).read_text())
    except (OSError, ValueError):
        return None


def allure_summary(report_dir):
    """Return the manifest-ready Allure summary for a generated report
    directory, or None when the report widgets are unavailable."""
    report_dir = pathlib.Path(report_dir)
    summary = _read_json(report_dir / "widgets" / "summary.json")
    if not summary:
        return None
    stats = summary.get("statistic") or {}
    time_info = summary.get("time") or {}
    result = {
        "total": stats.get("total", 0),
        "passed": stats.get("passed", 0),
        "failed": stats.get("failed", 0),
        "broken": stats.get("broken", 0),
        "skipped": stats.get("skipped", 0),
        "duration_ms": time_info.get("duration", 0),
    }
    categories = _read_json(report_dir / "widgets" / "categories.json")
    if categories:
        counts = {}
        for entry in categories.get("items", []):
            name = entry.get("name") or "(unnamed)"
            # widgets/categories.json carries statistic totals;
            # children live only in data/categories.json.
            total = (entry.get("statistic") or {}).get("total")
            if total is None:
                total = len(entry.get("children", []))
            counts[name] = counts.get(name, 0) + total
        if counts:
            result["categories"] = counts
    return result
