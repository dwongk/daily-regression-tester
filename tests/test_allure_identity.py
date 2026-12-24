import json
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

from pipeline.allure_identity import annotate_result, annotate_results  # noqa: E402


def sample():
    return {
        "name": "test_no_unbaselined_counted_pages",
        "fullName": "tests.test_smoke_counts#test_no_unbaselined_counted_pages",
        "historyId": "b5fe39facedd4edb919a5ca9dfa0944b",
        "testCaseId": "b5fe39facedd4edb919a5ca9dfa0944b",
        "status": "failed",
        "labels": [{"name": "parentSuite", "value": "tests"},
                   {"name": "suite", "value": "test_smoke_counts"}],
    }


def test_annotate_adds_config_identity():
    out = annotate_result(sample(), "pbe2027")
    assert {"name": "config", "value": "pbe2027"} in out["parameters"]
    assert "historyId" not in out and "testCaseId" not in out
    assert out["labels"][0] == {"name": "parentSuite", "value": "pbe2027"}
    assert {"name": "suite", "value": "test_smoke_counts"} in out["labels"]


def test_annotate_is_idempotent_and_replaces_config():
    once = annotate_result(sample(), "pbe2027")
    twice = annotate_result(json.loads(json.dumps(once)), "pbe2027")
    assert twice == once
    other = annotate_result(json.loads(json.dumps(once)), "bb2026")
    configs = [p for p in other["parameters"] if p["name"] == "config"]
    assert configs == [{"name": "config", "value": "bb2026"}]


def test_annotate_results_dir(tmp_path):
    (tmp_path / "a-result.json").write_text(json.dumps(sample()))
    (tmp_path / "b-container.json").write_text(json.dumps({"name": "x"}))
    assert annotate_results(tmp_path, "bb2027") == 1
    data = json.loads((tmp_path / "a-result.json").read_text())
    assert {"name": "config", "value": "bb2027"} in data["parameters"]
    assert json.loads((tmp_path / "b-container.json").read_text()) == {"name": "x"}
