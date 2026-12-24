"""Parallel snapshot collection must match collect_pages exactly."""

import sys
import types
import urllib.parse

from pipeline.snapshots import collect_pages_parallel


def _fake_compare():
    """Minimal compare_sites stand-in with the same interface."""
    compare = types.ModuleType("compare_fake")
    compare.MODES = ("expanded", "condensed")

    def _base_url(site_url):
        parts = urllib.parse.urlsplit(site_url)
        path = parts.path.rsplit("/", 1)[0] + "/"
        return urllib.parse.urlunsplit((parts.scheme, parts.netloc, path, "", ""))

    def _site_origin(site_url):
        parts = urllib.parse.urlsplit(site_url)
        return f"{parts.scheme}://{parts.netloc}"

    def page_file_key(relative):
        rel = relative.replace("\\", "/")
        if rel == "index.html":
            return "expanded", "/"
        if rel == "condensed.html":
            return "condensed", "/"
        if rel.startswith("condensed/"):
            return "condensed", "/" + rel[len("condensed/"):-len(".html")]
        return "expanded", "/" + rel[:-len(".html")]

    def page_snapshot(html, page_url, origin, base_path):
        return f"{page_url}|{origin}|{base_path}|{html.strip()}"

    compare._base_url = _base_url
    compare._site_origin = _site_origin
    compare.page_file_key = page_file_key
    compare.page_snapshot = page_snapshot
    return compare


def _sequential(download_dir, site_url, compare):
    import os
    base_url = compare._base_url(site_url)
    origin = compare._site_origin(site_url)
    base_path = urllib.parse.urlsplit(base_url).path.rstrip("/")
    pages = {mode: {} for mode in compare.MODES}
    for root, _, filenames in os.walk(download_dir):
        for filename in filenames:
            if not filename.lower().endswith(".html"):
                continue
            path = os.path.join(root, filename)
            relative = os.path.relpath(path, download_dir)
            if relative.replace(os.sep, "/") == "robots.txt.html":
                continue
            mode, key = compare.page_file_key(relative)
            with open(path, encoding="utf-8", errors="replace") as f:
                html = f.read()
            if key == "/":
                request_path = "index.html" if mode == "expanded" else "condensed.html"
            else:
                request_path = key.lstrip("/") + ".html"
                if mode == "condensed":
                    request_path = "condensed/" + request_path
            page_url = urllib.parse.urljoin(base_url, request_path)
            pages[mode][key] = compare.page_snapshot(html, page_url, origin, base_path)
    return pages


def test_parallel_matches_sequential(tmp_path):
    site = tmp_path / "site"
    (site / "Mark").mkdir(parents=True)
    (site / "condensed" / "Mark").mkdir(parents=True)
    (site / "index.html").write_text("home")
    (site / "condensed.html").write_text("home c")
    (site / "robots.txt.html").write_text("skip me")
    for i in range(12):
        (site / "Mark" / f"page{i}.html").write_text(f"expanded {i}")
        (site / "condensed" / "Mark" / f"page{i}.html").write_text(f"condensed {i}")
    compare = _fake_compare()
    sys.modules["compare_fake"] = compare
    url = "https://example.github.io/site/index.html"
    expected = _sequential(str(site), url, compare)
    got = collect_pages_parallel(str(site), url, compare, workers=2)
    assert got == expected
    assert len(got["expanded"]) == 13
    assert len(got["condensed"]) == 13


def test_empty_dir(tmp_path):
    compare = _fake_compare()
    got = collect_pages_parallel(str(tmp_path), "https://x.test/index.html", compare)
    assert got == {"expanded": {}, "condensed": {}}
