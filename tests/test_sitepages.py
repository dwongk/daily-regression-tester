"""Page iteration over a mirrored site (pipeline/sitepages.py)."""

from pipeline.sitepages import collect_counts, iter_pages

PAGE = "<html><body>{}</body></html>"
ROWS = "<table><tr><td>a</td></tr></table>"


def test_robots_txt_html_is_not_a_page(tmp_path):
    # wget saves the generated site's /robots.txt response (an HTML
    # fallback page) as robots.txt.html; it is a crawler artifact, not
    # a study page, and must not enter counts or page comparisons.
    (tmp_path / "robots.txt.html").write_text(PAGE.format(ROWS))
    (tmp_path / "index.html").write_text(PAGE.format("welcome"))
    (tmp_path / "Mark").mkdir()
    (tmp_path / "Mark" / "people.html").write_text(PAGE.format(ROWS))
    keys = [key for key, _ in iter_pages(tmp_path)]
    assert keys == ["Mark/people", "index"]
    assert collect_counts(tmp_path) == {"Mark/people": 1}
