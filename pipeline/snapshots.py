"""Parallel snapshot building.

compare_sites.collect_pages parses every page sequentially; on a
500-page site that is ~60 s of single-core CPU per leg (baseline
build, local mirror, deployed checkout). Snapshot parsing is
embarrassingly parallel, so this module fans page_snapshot calls
out over a process pool and assembles the same {mode: {key:
snapshot}} structure in the same order collect_pages produces.
Output is identical; only the wall time changes.
"""

import os
import sys
import time
import urllib.parse
from concurrent.futures import ProcessPoolExecutor

_COMPARE = None


def _init_worker(compare):
    global _COMPARE
    _COMPARE = compare


def _snapshot_one(task):
    path, page_url, origin, base_path = task
    with open(path, encoding="utf-8", errors="replace") as page_file:
        html = page_file.read()
    return _COMPARE.page_snapshot(html, page_url, origin, base_path)


def _enumerate_tasks(download_dir, site_url, compare):
    base_url = compare._base_url(site_url)
    origin = compare._site_origin(site_url)
    base_path = urllib.parse.urlsplit(base_url).path.rstrip("/")
    tasks = []
    for root, _, filenames in os.walk(download_dir):
        for filename in filenames:
            if not filename.lower().endswith(".html"):
                continue
            path = os.path.join(root, filename)
            relative = os.path.relpath(path, download_dir)
            if relative.replace(os.sep, "/") == "robots.txt.html":
                continue
            mode, key = compare.page_file_key(relative)
            if key == "/":
                request_path = "index.html" if mode == "expanded" else "condensed.html"
            else:
                request_path = key.lstrip("/") + ".html"
                if mode == "condensed":
                    request_path = "condensed/" + request_path
            page_url = urllib.parse.urljoin(base_url, request_path)
            tasks.append((mode, key, (path, page_url, origin, base_path)))
    return tasks


def collect_pages_parallel(download_dir, site_url, compare, workers=None):
    """Drop-in parallel replacement for compare.collect_pages."""
    tasks = _enumerate_tasks(download_dir, site_url, compare)
    pages = {mode: {} for mode in compare.MODES}
    if not tasks:
        return pages
    if workers is None:
        # Oversubscribe 2x: workers also block on file reads, and
        # CI runners report fewer CPUs than they can usefully run.
        workers = min(8, 2 * (os.cpu_count() or 1))
    snapshots = None
    started = time.monotonic()
    if workers > 1 and len(tasks) > 8:
        try:
            with ProcessPoolExecutor(max_workers=workers,
                                     initializer=_init_worker,
                                     initargs=(compare,)) as pool:
                snapshots = list(pool.map(_snapshot_one,
                                          [t[2] for t in tasks],
                                          chunksize=16))
        except Exception as exc:  # fall through to sequential
            print(f"[snapshots] parallel pool failed ({exc!r}); "
                  "falling back to sequential", file=sys.stderr)
            snapshots = None
    if snapshots is None:
        _init_worker(compare)
        snapshots = [_snapshot_one(t[2]) for t in tasks]
        mode = "sequential"
    else:
        mode = f"parallel x{workers}"
    print(f"[snapshots] {len(tasks)} pages in "
          f"{time.monotonic() - started:.1f}s ({mode})", file=sys.stderr)
    for (mode, key, _), snapshot in zip(tasks, snapshots):
        pages[mode][key] = snapshot
    return pages
