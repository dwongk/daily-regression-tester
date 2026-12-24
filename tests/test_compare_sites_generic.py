"""Generic snapshot adapter (pipeline/compare_sites.py) tests."""

from pipeline import compare_sites as cs
from pipeline.run_leg import diff_pages, load_compare_sites


def test_page_file_key():
    assert cs.page_file_key("index.html") == ("expanded", "/")
    assert cs.page_file_key("guide/intro.html") == ("expanded", "/guide/intro")
    assert cs.page_file_key("guide/index.html") == ("expanded", "/guide")
    assert cs.page_file_key("condensed.html") == ("condensed", "/")
    assert cs.page_file_key("condensed/guide.html") == ("condensed", "/guide")


def test_snapshot_normalizes_and_keeps_links():
    html = """<html><head><style>.x{}</style><script>var a=1;</script></head>
    <body><h1> Hello   world </h1><a href="/guide/">Guide</a>
    <a href="https://other.example/x">Ext</a></body></html>"""
    snap = cs.page_snapshot(html, "https://site.example/index.html",
                            "https://site.example", "")
    assert "Hello world" in snap
    assert "var a" not in snap
    assert "/guide/" in snap
    assert "https://other.example/x" in snap
    # Deterministic: same input, same snapshot.
    assert snap == cs.page_snapshot(
        html, "https://site.example/index.html", "https://site.example", "")


def test_collect_and_write(tmp_path):
    (tmp_path / "index.html").write_text("<h1>Home</h1>")
    (tmp_path / "guide").mkdir()
    (tmp_path / "guide" / "intro.html").write_text("<p>Intro</p>")
    pages = cs.collect_pages(str(tmp_path), "https://site.example/")
    assert set(pages["expanded"]) == {"/", "/guide/intro"}
    assert pages["condensed"] == {}
    cs.write_snapshots(tmp_path / "run", {"local": pages})
    assert (tmp_path / "run" / "local" / "expanded" / "index.txt").is_file()
    assert (tmp_path / "run" / "local" / "expanded" / "guide"
            / "intro.txt").is_file()


def test_diff_pages_single_mode():
    local = {"expanded": {"/": "a", "/x": "b"}}
    other = {"expanded": {"/": "a", "/y": "c"}}
    diff = diff_pages(local, other)
    assert diff["expanded"]["changed"] == []
    assert diff["expanded"]["missing_local"] == ["/y"]
    assert diff["expanded"]["missing_other"] == ["/x"]


def test_load_compare_falls_back_to_generic(tmp_path):
    assert load_compare_sites(tmp_path) is cs
