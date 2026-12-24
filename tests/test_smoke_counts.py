"""Smoke suite for a generated site: index, help page, links, row counts.

Driven by environment variables set by pipeline/run_leg.py:
  MIRROR_DIR       directory of mirrored .html files for the generated site
  BASELINE_COUNTS  baseline counts JSON derived by run_leg.py from the
                   pinned output-repository checkout
  SITE_URL         live URL of the generated site (index reachability check)
  CONFIG_NAME      configuration name, for messages

Row counts are compared per page against the accepted baseline; a drift
means the generator's output changed and needs a baseline promotion PR.
"""

import json
import os
import pathlib
import urllib.request

import pytest

from pipeline.sitepages import broken_links, collect_counts, iter_pages


def test_reporting_canary():
    """Intentional failure proving the reporting pipeline works.

    This test always fails so the dashboard's Error Distribution
    Table always has a live row: if the canary row ever disappears
    or stops updating, reporting itself is broken. The canary is
    flagged in summarize.py, excluded from the regression gate
    and from pass-rate KPIs, and labeled in the EDT — it is not
    a regression.
    """
    if not os.environ.get("MIRROR_DIR"):
        pytest.skip("reporting canary runs only in test legs")
    raise AssertionError(
        "Reporting canary: intentional failure verifying the "
        "dashboard and reporting pipeline (not a regression)")


def _mirror_dir():
    return os.environ.get("MIRROR_DIR", "")


def _baseline_counts():
    path = os.environ.get("BASELINE_COUNTS", "")
    if path and pathlib.Path(path).exists():
        return json.loads(pathlib.Path(path).read_text())
    return {}


def pytest_generate_tests(metafunc):
    if "counted_page" in metafunc.fixturenames:
        counts = _baseline_counts()
        params = [pytest.param(key, id=key) for key in sorted(counts)]
        metafunc.parametrize("counted_page", params or [pytest.param(None, id="no-baseline")])
    if "linked_page" in metafunc.fixturenames:
        mirror = _mirror_dir()
        keys = [key for key, _ in iter_pages(mirror)] if mirror else []
        params = [pytest.param(key, id=key) for key in keys]
        metafunc.parametrize("linked_page", params or [pytest.param(None, id="no-mirror")])


@pytest.fixture(scope="module")
def mirror():
    mirror = _mirror_dir()
    if not mirror or not pathlib.Path(mirror).is_dir():
        pytest.skip("MIRROR_DIR not set; run via pipeline/run_leg.py")
    return pathlib.Path(mirror)


@pytest.fixture(scope="module")
def actual_counts(mirror):
    return collect_counts(mirror)


@pytest.fixture(scope="module")
def broken(mirror):
    return broken_links(mirror)


def test_index_reachable_with_viewport(mirror):
    site_url = os.environ.get("SITE_URL", "")
    if site_url:
        with urllib.request.urlopen(site_url, timeout=10) as resp:
            assert resp.status == 200, f"index returned {resp.status}"
            body = resp.read().decode("utf-8", errors="replace")
    else:
        body = (mirror / "index.html").read_text(encoding="utf-8", errors="replace")
    assert 'name="viewport"' in body, "index page is missing the viewport meta tag"


def test_help_page_present(mirror):
    # HELP_PAGE names the SUT's help/about page (default help.html);
    # set it empty in config (sut.build.help_page: "") for sites
    # without one.
    help_name = os.environ.get("HELP_PAGE", "help.html")
    if not help_name:
        pytest.skip("HELP_PAGE empty; site has no help page")
    help_page = mirror / help_name
    assert help_page.is_file(), f"{help_name} missing from generated site"
    assert len(help_page.read_text(encoding="utf-8", errors="replace")) > 1000, \
        f"{help_name} looks truncated"


def test_no_broken_links(linked_page, broken):
    if linked_page is None:
        pytest.skip("no mirror available")
    missing = broken.get(linked_page, [])
    assert not missing, f"broken link target(s) from {linked_page}: {', '.join(missing)}"


def test_row_count(counted_page, actual_counts):
    if counted_page is None:
        pytest.skip("no baseline counts; seed or promote a baseline first")
    expected = _baseline_counts()[counted_page]
    assert counted_page in actual_counts, f"page missing from generated site: {counted_page}"
    actual = actual_counts[counted_page]
    assert actual == expected, (
        f"row count drift on {counted_page}: baseline {expected}, generated {actual}"
    )


def test_no_unbaselined_counted_pages(actual_counts):
    baseline = _baseline_counts()
    if not baseline:
        pytest.skip("no baseline counts; seed or promote a baseline first")
    extra = sorted(set(actual_counts) - set(baseline))
    assert not extra, f"pages with tables missing from baseline: {', '.join(extra)}"
