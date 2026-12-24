import http.server
import pathlib
import sys
import threading

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

from pipeline.mirror import _extract_hrefs, _rel_path, mirror_site_parallel  # noqa: E402


def test_extract_hrefs_quotes_and_entities():
    body = (b'<a href="Mark/people.html">x</a>'
            b"<a href='1&#32;Peter/_book.html'>y</a>"
            b'<a href="Peter&#39;s Letters/people">z</a>'
            b'<link href="static/w3.css">')
    assert _extract_hrefs(body) == ["Mark/people.html",
                                    "1 Peter/_book.html",
                                    "Peter's Letters/people",
                                    "static/w3.css"]


def test_rel_path_rules():
    base = "http://127.0.0.1:18080/"
    assert _rel_path("http://127.0.0.1:18080/Mark/people.html", base) == "Mark/people.html"
    assert _rel_path("http://127.0.0.1:18080/1%20Peter/_book.html", base) == "1 Peter/_book.html"
    assert _rel_path("http://127.0.0.1:18080/", base) == "index.html"
    # Extensionless page URLs (the generated site links /Mark/people)
    assert _rel_path("http://127.0.0.1:18080/Mark/people", base) == "Mark/people.html"
    assert _rel_path("http://127.0.0.1:18080/help", base) == "help.html"
    assert _rel_path("http://127.0.0.1:18080/1%20Peter/_book", base) == "1 Peter/_book.html"
    # Apostrophe divisions, percent-encoded and literal
    assert _rel_path("http://127.0.0.1:18080/Peter%27s%20Letters/people", base) == "Peter's Letters/people.html"
    assert _rel_path("http://127.0.0.1:18080/Peter's Letters/people", base) == "Peter's Letters/people.html"
    assert _rel_path("http://127.0.0.1:18080/static/w3.css", base) is None
    assert _rel_path("http://127.0.0.1:18080/static/study-tips.pdf", base) is None
    assert _rel_path("https://example.com/Mark/people.html", base) is None
    assert _rel_path("http://127.0.0.1:18080/../secret.html", base) is None


@pytest.fixture()
def site(tmp_path):
    root = tmp_path / "site"
    (root / "Mark").mkdir(parents=True)
    (root / "1 Peter").mkdir()
    (root / "Peter's Letters").mkdir()
    # Extensionless links, like the generated site's web layer.
    (root / "index.html").write_text(
        '<a href="Mark/people">p</a><a href="1%20Peter/_book">b</a>'
        '<a href="Peter&#39;s Letters/people">pl</a>'
        '<a href="help">h</a><a href="missing">m</a>')
    (root / "condensed.html").write_text('<a href="Mark/people">p</a>')
    (root / "help.html").write_text("help")
    (root / "Mark" / "people.html").write_text("people")
    (root / "1 Peter" / "_book.html").write_text("book")
    (root / "Peter's Letters" / "people.html").write_text("peter-people")

    class Handler(http.server.SimpleHTTPRequestHandler):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, directory=str(root), **kwargs)

        def do_GET(self):
            # Extensionless route serves the .html file, like web.py.
            if "." not in self.path.rsplit("/", 1)[-1]:
                self.path += ".html"
            super().do_GET()

        def log_message(self, *args):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_address[1]}/index.html"
    server.shutdown()


def test_mirror_crawls_and_tolerates_404(site, tmp_path):
    dest = tmp_path / "mirror"
    result = mirror_site_parallel(site, dest, workers=4)
    assert result["fetched"] == 6
    assert [s for _, s in result["failures"]] == [404]
    assert (dest / "Mark" / "people.html").read_text() == "people"
    assert (dest / "1 Peter" / "_book.html").read_text() == "book"
    # The &#39; href must crawl to the apostrophe division page,
    # not truncate at '#' into a "Peter&" page.
    assert (dest / "Peter's Letters" / "people.html").read_text() == "peter-people"
    assert not (dest / "Peter&.html").exists()
    assert (dest / "help.html").read_text() == "help"
    assert (dest / "condensed.html").exists()


def test_mirror_seed_failure_raises(tmp_path):
    with pytest.raises(RuntimeError):
        mirror_site_parallel("http://127.0.0.1:1/index.html",
                             tmp_path / "m", timeout=2, workers=2)
