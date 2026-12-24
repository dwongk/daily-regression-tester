"""Generic snapshot adapter for a generated static site.

The pilot SUT ships its own ``scripts/compare_sites.py`` with
site-specific normalization; ``pipeline/run_leg.py`` prefers that
module when present. This adapter is the fallback for any other
static site, implementing the same interface:

- ``MODES`` — view names snapshots are grouped by. A site with a
  ``condensed/`` tree (plus ``condensed.html``) gets two modes;
  every other page is ``expanded``.
- ``page_file_key(relative_path)`` -> ``(mode, key)``
- ``page_snapshot(html, page_url, origin, base_path)`` -> normalized
  text snapshot (visible text lines plus sorted link targets;
  scripts, styles, and whitespace churn are normalized away)
- ``write_snapshots(run_dir, {side: pages})`` — persist snapshots
  for the SUT's own per-page tests to consume
- ``mirror_site(label, site_url, download_dir, timeout)`` — crawl a
  served site into a local .html tree
- ``_base_url`` / ``_site_origin`` — URL helpers used by
  ``pipeline/snapshots.py``

Normalization is deliberately simple and deterministic: the same
HTML always produces the same snapshot, and content changes change
it. Sites that embed timestamps, random IDs, or other volatile
markup in visible text should ship their own compare module that
strips those before comparison.
"""

import html.parser
import pathlib
import posixpath
import urllib.parse

MODES = ("expanded", "condensed")


def _base_url(site_url):
    parsed = urllib.parse.urlsplit(site_url)
    path = parsed.path
    if not path.endswith("/"):
        path = path.rsplit("/", 1)[0] + "/"
    return urllib.parse.urlunsplit((parsed.scheme, parsed.netloc, path, "", ""))


def _site_origin(site_url):
    parsed = urllib.parse.urlsplit(site_url)
    return f"{parsed.scheme}://{parsed.netloc}"


def page_file_key(relative_path):
    """Mirror-relative .html path -> (mode, key).

    index.html -> (expanded, /); guide/intro.html -> (expanded,
    /guide/intro); guide/index.html -> (expanded, /guide);
    condensed.html -> (condensed, /); condensed/guide.html ->
    (condensed, /guide).
    """
    rel = relative_path.replace("\\", "/")
    if rel.endswith(".html"):
        rel = rel[: -len(".html")]
    mode = "expanded"
    if rel == "condensed":
        return "condensed", "/"
    if rel.startswith("condensed/"):
        mode = "condensed"
        rel = rel[len("condensed/"):]
    if rel == "index":
        return mode, "/"
    if rel.endswith("/index"):
        rel = rel[: -len("/index")]
    return mode, "/" + rel


class _SnapshotParser(html.parser.HTMLParser):
    """Visible text lines + link targets, scripts/styles dropped."""

    _SKIP = {"script", "style", "noscript", "svg"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.lines = []
        self.links = []
        self._skip_depth = 0

    def handle_starttag(self, tag, attrs):
        if tag in self._SKIP:
            self._skip_depth += 1
        if tag == "a":
            href = dict(attrs).get("href")
            if href:
                self.links.append(href.strip())

    def handle_endtag(self, tag):
        if tag in self._SKIP and self._skip_depth:
            self._skip_depth -= 1

    def handle_data(self, data):
        if self._skip_depth:
            return
        text = " ".join(data.split())
        if text:
            self.lines.append(text)


def _normalize_link(href, page_url, origin, base_path):
    """Internal links become site-relative paths; others stay as-is."""
    absolute = urllib.parse.urljoin(page_url, href)
    absolute = urllib.parse.urldefrag(absolute)[0]
    parsed = urllib.parse.urlsplit(absolute)
    if f"{parsed.scheme}://{parsed.netloc}" == origin:
        path = parsed.path
        if base_path and path.startswith(base_path):
            path = path[len(base_path):] or "/"
        return path
    return absolute


def page_snapshot(html_text, page_url, origin, base_path):
    parser = _SnapshotParser()
    parser.feed(html_text)
    links = sorted(
        {_normalize_link(h, page_url, origin, base_path) for h in parser.links}
    )
    lines = list(parser.lines)
    if links:
        lines.append("LINKS:")
        lines.extend(f"  {link}" for link in links)
    return "\n".join(lines) + "\n"


def write_snapshots(run_dir, sides):
    """Persist {side: {mode: {key: snapshot}}} under run_dir.

    Layout: run_dir/<side>/<mode>/<key>.txt, with the root key "/"
    written as index.txt. Returns the run_dir path.
    """
    root = pathlib.Path(run_dir)
    for side, pages in sides.items():
        for mode, snapshots in pages.items():
            for key, snapshot in snapshots.items():
                rel = "index" if key == "/" else key.lstrip("/")
                target = root / side / mode / f"{rel}.txt"
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(snapshot, encoding="utf-8")
    return root


def mirror_site(label, site_url, download_dir, timeout=30):
    """Crawl a served site into download_dir (see pipeline/mirror.py)."""
    from pipeline.mirror import mirror_site_parallel

    return mirror_site_parallel(site_url, download_dir, timeout=timeout)


def collect_pages(download_dir, site_url):
    """Sequential {mode: {key: snapshot}} for a mirrored tree.

    pipeline/snapshots.collect_pages_parallel is the parallel
    equivalent the leg runner uses; this exists so the adapter is
    usable standalone.
    """
    base_url = _base_url(site_url)
    origin = _site_origin(site_url)
    base_path = urllib.parse.urlsplit(base_url).path.rstrip("/")
    pages = {mode: {} for mode in MODES}
    root = pathlib.Path(download_dir)
    for path in sorted(root.rglob("*.html")):
        rel = path.relative_to(root).as_posix()
        if rel == "robots.txt.html":
            continue
        mode, key = page_file_key(rel)
        request = "index.html" if key == "/" else key.lstrip("/") + ".html"
        if mode == "condensed" and key != "/":
            request = "condensed/" + request
        elif mode == "condensed":
            request = "condensed.html"
        page_url = urllib.parse.urljoin(base_url, request)
        pages[mode][key] = page_snapshot(
            path.read_text(encoding="utf-8", errors="replace"),
            page_url, origin, base_path)
    return pages
