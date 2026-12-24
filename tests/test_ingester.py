"""Unit tests for the tester's own code (config, prepare, summarize,
publish, sitepages). Run with: python -m pytest tests/test_ingester.py"""

import json
import pathlib

import pytest

from config_loader import area_for_file, changed_areas, get_configuration, load_config
from pipeline.sitepages import broken_links, collect_counts, count_rows_in_html
from prepare import build_matrix, make_run_id, previous_sha
from publish import failure_keys
from summarize import extract_param_id, failure_signature, parse_test_id

ROOT = pathlib.Path(__file__).resolve().parent.parent


@pytest.fixture(scope="module")
def cfg():
    return load_config(ROOT / "config" / "studytools.yaml")


def test_config_loads_three_configurations(cfg):
    assert [c["name"] for c in cfg["configurations"]] == ["pbe2027", "bb2027", "bb2026"]
    assert get_configuration(cfg, "bb2027")["settings_file"] == "settings_BB2027.yaml"


def test_area_mapping_longest_prefix_wins(cfg):
    assert area_for_file(cfg, "gen_xref/config/people.txt") == "category:people"
    assert area_for_file(cfg, "gen_xref/config/config.csv") == "category-config"
    assert area_for_file(cfg, "webpy/templates/help.html") == "templates"
    assert area_for_file(cfg, "settings_PBE_2027.yaml") == "configuration"
    assert area_for_file(cfg, "tests/test_site_pages.py") == "test-harness"
    assert area_for_file(cfg, "some/unmapped/file.py") == "build-config"
    assert changed_areas(cfg, ["webpy/app.py", "webpy/templates/x.html"]) == [
        "templates", "web-app"]


def test_matrix(cfg):
    assert build_matrix(cfg) == {"include": [
        {"name": "pbe2027"}, {"name": "bb2027"}, {"name": "bb2026"}]}


def test_previous_sha(tmp_path):
    assert previous_sha(None) == ""
    manifest = tmp_path / "manifest.json"
    manifest.write_text(json.dumps({"runs": [{"sut_sha": "aaa"}, {"sut_sha": "bbb"}]}))
    assert previous_sha(str(manifest)) == "bbb"


def test_extract_param_id():
    assert extract_param_id("test_site_page_matches[expanded:/Mark/people]") == \
        "expanded:/Mark/people"
    assert extract_param_id("test_row_count[Mark/people]") == "Mark/people"
    assert extract_param_id("test_index_reachable_with_viewport") == \
        "test_index_reachable_with_viewport"


def test_parse_test_id():
    assert parse_test_id("expanded:/Mark/people") == {
        "view": "expanded", "book": "Mark", "category": "people"}
    assert parse_test_id("condensed:/1 John/places") == {
        "view": "condensed", "book": "1 John", "category": "places"}
    assert parse_test_id("Mark/people") == {
        "view": "expanded", "book": "Mark", "category": "people"}
    assert parse_test_id("condensed/Mark/_book") == {
        "view": "condensed", "book": "Mark", "category": "_book"}
    assert parse_test_id("test_index_reachable_with_viewport") == {
        "view": "", "book": "", "category": ""}


def test_failure_signature_ignores_numbers():
    a = failure_signature("row count drift: baseline 411, generated 412")
    b = failure_signature("row count drift: baseline 400, generated 401")
    assert a == b
    assert a != failure_signature("page missing")


def test_failure_keys():
    docs = [
        {"config": "pbe2027", "test_id": "expanded:/Mark/people",
         "failure_signature": "sha256:x", "status": "failed"},
        {"config": "pbe2027", "test_id": "expanded:/Mark/places",
         "failure_signature": "sha256:y", "status": "passed"},
    ]
    assert failure_keys(docs) == {("pbe2027", "expanded:/Mark/people", "sha256:x")}


def test_count_rows():
    html = "<table><tr><th>H</th></tr><tr><td>a</td></tr><tr><td>b</td></tr></table>"
    assert count_rows_in_html(html) == 2
    assert count_rows_in_html("<p>no table</p>") == 0


def test_collect_counts_and_broken_links(tmp_path):
    (tmp_path / "Mark").mkdir()
    (tmp_path / "index.html").write_text(
        '<a href="Mark/people.html">p</a><a href="Mark/gone.html">g</a>'
        '<a href="https://example.com/x.html">ext</a>')
    (tmp_path / "Mark" / "people.html").write_text(
        "<table><tr><td>a</td></tr><tr><td>b</td></tr><tr><td>c</td></tr></table>")
    assert collect_counts(tmp_path) == {"Mark/people": 3}
    assert broken_links(tmp_path) == {"index": ["Mark/gone.html"]}

def test_make_run_id_same_day_runs_do_not_collide():
    import datetime

    sha = "39a515d68f05c200c5bc935ae030e3873a914846"
    t1 = datetime.datetime(2026, 12, 2, 2, 12, 22, tzinfo=datetime.timezone.utc)
    t2 = datetime.datetime(2026, 12, 2, 3, 5, 1, tzinfo=datetime.timezone.utc)
    assert make_run_id(t1, sha) == "2026-12-02_021222_39a515d"
    assert make_run_id(t1, sha) != make_run_id(t2, sha)
