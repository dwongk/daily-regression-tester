"""Shared helpers for inspecting a mirrored static site.

Used by pipeline/run_leg.py, pipeline/seed_baseline.py, and
tests/test_smoke_counts.py so row counting and link checking are defined
once. A "mirror" is a directory of .html files as produced by wget
(compare_sites.mirror_site) with index.html at the root.
"""

import html.parser
import pathlib
import posixpath
import re
import urllib.parse

_ROW_RE = re.compile(r"<tr\b[^>]*>(.*?)</tr>", re.S | re.I)


def count_rows_in_html(html):
    """Data rows in a page: <tr> elements that contain at least one <td>."""
    return sum(1 for row in _ROW_RE.findall(html) if "<td" in row.lower())


def page_key(relative_path):
    """Mirror-relative path -> page key, e.g. Mark/people.html -> Mark/people."""
    p = relative_path.replace("\\", "/")
    if p.endswith(".html"):
        p = p[: -len(".html")]
    return p


# wget saves the generated site's /robots.txt response as robots.txt.html
# (the web app answers it with an HTML fallback page). It is a crawler
# artifact, not a study page, and the output repositories have no such
# file, so it must never enter page or row-count comparisons.
_NON_PAGE_KEYS = {"robots.txt"}


def iter_pages(mirror_dir):
    root = pathlib.Path(mirror_dir)
    for path in sorted(root.rglob("*.html")):
        key = page_key(str(path.relative_to(root)))
        if key in _NON_PAGE_KEYS:
            continue
        yield key, path


def collect_counts(mirror_dir):
    """{page_key: row_count} for every page that contains a data table."""
    counts = {}
    for key, path in iter_pages(mirror_dir):
        rows = count_rows_in_html(path.read_text(encoding="utf-8", errors="replace"))
        if rows:
            counts[key] = rows
    return counts


class _LinkParser(html.parser.HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.hrefs = []

    def handle_starttag(self, tag, attrs):
        if tag == "a":
            href = dict(attrs).get("href")
            if href:
                self.hrefs.append(href)


def internal_link_target(href, page_rel_dir):
    """Resolve an href to a mirror-relative .html path, or None if external.

    Returns the target path (e.g. Mark/people.html) for internal page
    links; None for external URLs, fragments, and non-page assets.
    """
    href = href.strip()
    if not href or href.startswith(("#", "mailto:", "tel:", "javascript:")):
        return None
    parsed = urllib.parse.urlsplit(href)
    if parsed.scheme in ("http", "https") or parsed.netloc:
        return None
    path = urllib.parse.unquote(parsed.path)
    if not path:
        return None
    if path.endswith("/"):
        path += "index.html"
    if not path.endswith(".html"):
        return None
    if path.startswith("/"):
        resolved = path.lstrip("/")
    else:
        resolved = posixpath.normpath(posixpath.join(page_rel_dir, path))
    if resolved.startswith("../"):
        return None
    return resolved


def broken_links(mirror_dir):
    """{page_key: [missing target, ...]} for internal links with no file."""
    root = pathlib.Path(mirror_dir)
    broken = {}
    for key, path in iter_pages(mirror_dir):
        parser = _LinkParser()
        parser.feed(path.read_text(encoding="utf-8", errors="replace"))
        rel_dir = str(path.relative_to(root).parent).replace("\\", "/")
        if rel_dir == ".":
            rel_dir = ""
        missing = []
        for href in parser.hrefs:
            target = internal_link_target(href, rel_dir)
            if target is not None and not (root / target).is_file():
                missing.append(target)
        if missing:
            broken[key] = sorted(set(missing))
    return broken
