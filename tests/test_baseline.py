"""Baseline derivation from output-repository files (no stored copies)."""

import json
import pathlib

from pipeline.run_leg import build_baseline_snapshots
from pipeline.seed_baseline import page_counts_by_mode, write_baseline

PAGE = "<html><head><title>{}</title></head><body>{}</body></html>"
ROWS = "<table><tr><td>a</td></tr><tr><td>b</td></tr></table>"


def make_output_tree(root):
    root.mkdir(parents=True, exist_ok=True)
    (root / "index.html").write_text(PAGE.format("Home", "welcome"))
    (root / "condensed.html").write_text(PAGE.format("Home", "welcome"))
    (root / "Mark").mkdir()
    (root / "Mark" / "people.html").write_text(PAGE.format("People", ROWS))
    (root / "condensed" / "Mark").mkdir(parents=True)
    (root / "condensed" / "Mark" / "people.html").write_text(
        PAGE.format("People", ROWS))
    return root


def test_page_counts_by_mode(tmp_path):
    make_output_tree(tmp_path)
    assert page_counts_by_mode(tmp_path) == {"expanded": 2, "condensed": 2}


def test_write_baseline(tmp_path):
    src = make_output_tree(tmp_path / "src")
    cfg = {"sut": {"name": "studytools"}}
    entry = {"name": "pbe2027", "output_repository": "dwongk/pbe2027"}
    meta = write_baseline(cfg, entry, src, "abc1234" + "0" * 33,
                          baseline_root=tmp_path / "baselines")
    assert meta["baseline_source"] == "output-repository"
    assert meta["output_repo_sha"].startswith("abc1234")
    assert meta["pages"] == {"expanded": 2, "condensed": 2}
    dest = tmp_path / "baselines" / "studytools" / "pbe2027"
    assert meta["counted_pages"] == 2  # Mark/people in both views
    assert not (dest / "counts.json").exists()  # counts are runtime-derived
    assert json.loads((dest / "baseline-meta.json").read_text()) == meta


def test_write_baseline_same_pin_is_noop(tmp_path):
    """Re-accepting the pinned commit must not change the file (the
    promote workflow relies on an empty diff to skip PR creation)."""
    src = make_output_tree(tmp_path / "src")
    cfg = {"sut": {"name": "studytools"}}
    entry = {"name": "pbe2027", "output_repository": "dwongk/pbe2027"}
    pin = "abc1234" + "0" * 33
    first = write_baseline(cfg, entry, src, pin, baseline_root=tmp_path / "baselines")
    meta_path = tmp_path / "baselines" / "studytools" / "pbe2027" / "baseline-meta.json"
    before = meta_path.read_text()
    second = write_baseline(cfg, entry, src, pin, baseline_root=tmp_path / "baselines")
    assert second == first
    assert meta_path.read_text() == before
    # A different pin still updates accepted_at semantics (new pin recorded).
    third = write_baseline(cfg, entry, src, "def5678" + "0" * 33,
                           baseline_root=tmp_path / "baselines")
    assert third["output_repo_sha"].startswith("def5678")


class FakeCompare:
    """compare_sites interface used by snapshot building."""

    MODES = ("expanded", "condensed")

    def _base_url(self, site_url):
        import urllib.parse
        parsed = urllib.parse.urlsplit(site_url)
        path = parsed.path
        if path.endswith(".html"):
            path = path.rsplit("/", 1)[0]
        if not path.endswith("/"):
            path += "/"
        return urllib.parse.urlunsplit((parsed.scheme, parsed.netloc, path, "", ""))

    def _site_origin(self, site_url):
        import urllib.parse
        parsed = urllib.parse.urlsplit(site_url)
        return parsed.scheme.lower(), parsed.netloc.lower()

    def page_file_key(self, relative_path):
        normalized = relative_path.replace("\\", "/")
        if normalized == "index.html":
            normalized = "/"
        elif normalized.endswith(".html"):
            normalized = normalized[:-len(".html")]
        if not normalized.startswith("/"):
            normalized = "/" + normalized
        if normalized == "/condensed":
            return "condensed", "/"
        if normalized.startswith("/condensed/"):
            return "condensed", normalized[len("/condensed"):]
        return "expanded", normalized.rstrip("/") or "/"

    def page_snapshot(self, html, page_url, origin, base_path):
        return f"snap:{page_url}"

    def write_snapshots(self, run_dir, site_pages):
        self.written = (run_dir, site_pages)


def test_build_baseline_snapshots(tmp_path):
    compare = FakeCompare()
    make_output_tree(tmp_path)
    pages = build_baseline_snapshots(compare, tmp_path, "https://x/", tmp_path / "run")
    assert pages["expanded"]["/Mark/people"] == "snap:https://x/Mark/people.html"
    assert pages["condensed"]["/Mark/people"] == "snap:https://x/condensed/Mark/people.html"
    run_dir, site_pages = compare.written
    assert set(site_pages) == {"remote"}
