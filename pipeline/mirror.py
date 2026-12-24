#!/usr/bin/env python3
"""Parallel site mirror: BFS crawl with a thread pool.

Replaces the sequential `wget --recursive` mirror (compare_sites.
mirror_site) in the leg pipeline. Semantics preserved:

- Seeds are index.html and condensed.html under the site base URL.
- Internal <a href> page links are followed breadth-first, same
  host and under the base path (wget --no-parent equivalent).
- Pages are written to the same relative .html layout wget
  produces (--no-host-directories + cut-dirs + --html-extension),
  so collect_pages / broken_links / row counting see the same tree.
- Individual 404s simply produce no file (the broken-links test
  reports them); failure to fetch a seed page raises, matching
  the old harness-error behavior for an unreachable site.

The crawl discovers pages the site actually serves (like wget),
rather than trusting a precomputed page list.
"""

import concurrent.futures
import html
import pathlib
import re
import sys
import urllib.parse
import urllib.request

USER_AGENT = "regression-tester-mirror/1.0"

_HREF_RE = re.compile(rb"""href\s*=\s*(?:"([^"]*)"|'([^']*)')""", re.IGNORECASE)


def _extract_hrefs(body):
    hrefs = []
    for double, single in _HREF_RE.findall(body):
        href = (double or single).decode("utf-8", errors="replace")
        # Decode entities generally: an undecoded &#39; in a name
        # ("Peter&#39;s Letters/...") would split the URL at '#',
        # truncating the path to "Peter&" and hiding every page
        # under that division from the crawl.
        hrefs.append(html.unescape(href))
    return hrefs


def _base_url(site_url):
    parsed = urllib.parse.urlsplit(site_url)
    path = parsed.path
    if not path.endswith("/"):
        path = path.rsplit("/", 1)[0] + "/"
    return urllib.parse.urlunsplit((parsed.scheme, parsed.netloc, path, "", ""))


def _fetch(url, timeout):
    # Canonicalize the path (decode then re-quote) so literal
    # spaces from entity-decoded hrefs ("1 Peter/...") work
    # without double-encoding existing %XX sequences.
    parts = urllib.parse.urlsplit(url)
    url = urllib.parse.urlunsplit(
        (parts.scheme, parts.netloc,
         urllib.parse.quote(urllib.parse.unquote(parts.path)),
         parts.query, ""))
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return response.status, response.read()


def _rel_path(url, base_url):
    """Mirror-relative file path for a page URL, or None if the URL
    is outside the mirrored tree.

    Page URLs may be extensionless (the generated site links
    /Mark/people, /help); like wget --html-extension, those map to
    <path>.html. URLs with a non-page extension (assets) are not
    pages and return None.
    """
    parsed = urllib.parse.urlsplit(url)
    base = urllib.parse.urlsplit(base_url)
    if parsed.netloc != base.netloc or not parsed.path.startswith(base.path):
        return None
    rel = parsed.path[len(base.path):]
    if not rel or rel.endswith("/"):
        rel += "index.html"
    rel = urllib.parse.unquote(rel)
    parts = rel.split("/")
    if ".." in parts or "" in parts[:-1]:
        return None
    last = parts[-1]
    if "." in last:
        return rel if last.endswith(".html") else None
    return rel + ".html"


def mirror_site_parallel(site_url, download_dir, timeout=30, workers=16):
    base_url = _base_url(site_url)
    root = pathlib.Path(download_dir)
    root.mkdir(parents=True, exist_ok=True)
    index_seed = urllib.parse.urljoin(base_url, "index.html")
    # condensed.html is the pilot site's second view; sites without
    # one simply have no condensed seed page, which is not an error.
    seeds = [index_seed,
             urllib.parse.urljoin(base_url, "condensed.html")]
    seen = set(seeds)
    frontier = list(seeds)
    fetched = 0
    failures = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
        while frontier:
            results = list(pool.map(
                lambda u: (u, *_fetch_safe(u, timeout)), frontier))
            frontier = []
            for url, status, body in results:
                if status != 200 or body is None:
                    if url != index_seed and status == 404 and url in seeds:
                        continue  # optional condensed view absent
                    failures.append((url, status))
                    if url == index_seed:
                        raise RuntimeError(
                            f"mirror seed failed: {url} -> {status}")
                    continue
                rel = _rel_path(url, base_url)
                if rel is None:
                    continue
                target = root / rel
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(body)
                fetched += 1
                for href in _extract_hrefs(body):
                    absolute = urllib.parse.urljoin(url, href)
                    absolute = urllib.parse.urldefrag(absolute)[0]
                    if absolute in seen:
                        continue
                    if _rel_path(absolute, base_url) is None:
                        continue
                    seen.add(absolute)
                    frontier.append(absolute)
    return {"fetched": fetched, "failures": failures}


def _fetch_safe(url, timeout, retries=2):
    last = (0, None)
    for attempt in range(retries + 1):
        try:
            return _fetch(url, timeout)
        except Exception as exc:  # HTTPError carries .code; others -> 0
            last = (getattr(exc, "code", 0), None)
            if last[0] in (404, 410):
                return last  # genuinely missing; retrying will not help
    return last


def main(argv):
    if len(argv) < 3:
        print("usage: mirror.py SITE_URL DOWNLOAD_DIR [WORKERS]",
              file=sys.stderr)
        return 2
    workers = int(argv[3]) if len(argv) > 3 else 16
    result = mirror_site_parallel(argv[1], argv[2], workers=workers)
    print(f"mirrored {result['fetched']} pages, "
          f"{len(result['failures'])} failure(s)")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
