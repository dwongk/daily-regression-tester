# Regression Tester — Design

Status: implemented and running daily. Cloudflare reporting is live
(R2 bucket + public dashboard); Grafana observability runs beside it.

## Implementation notes

- **Legs run Docker Compose, not Dagger (yet).** studytools' own CI already
  proves the compose pattern (up → wait for generator → mirror → compare),
  and no Docker was available in the development environment to validate a
  Dagger module. `pipeline/run_leg.py` therefore drives Compose directly and
  reuses studytools' `scripts/compare_sites.py` as a library for mirroring
  and snapshots. The Dagger wrapper (section 3) remains a Phase 2 option
  around the same scripts; local parity is preserved because `run_leg.py`
  runs anywhere Docker Compose does, plus a `--skip-compose` mode against
  an already-running site.
- **Baseline comparison reuses studytools' page tests.** The leg builds a
  comparison run directory whose `local` side is the generated snapshots
  and whose `remote` side is the accepted baseline snapshots, then runs
  studytools' `tests/test_site_pages.py` unchanged — one case per page per
  view, ids like `expanded:/Mark/people`. The deployed-site diff is
  computed the same way and reported as information (`deployed-diff.json`),
  never as a failure.
- **Baselines are pinned commits of the public output repositories**
  (replacing git-stored snapshot copies). `baselines/studytools/<config>/baseline-meta.json` pins the
  accepted output commit; each leg checks that repository out at the pin
  and derives baseline snapshots and row counts from its files at run
  time; nothing derived is stored. Snapshots derived from the
  output repos at the seeded SHAs are byte-identical to the snapshots
  previously seeded from the deployed sites, counts equal — so the
  switch changes storage, not test semantics, and drops ~160 MB of
  snapshot copies from this repo. Promotion accepts a state of the
  output repository (typically `main` after output PRs merge) via the
  `promote-baseline` workflow PR; the acceptance point is exactly the project owner
  merging SUT output PRs. Intra-run handoffs exclude mirrors and
  comparison snapshots (bulky, reproducible).
- **Failure signaling:** legs exit 0 when the harness completes (test
  failures are data); a harness failure exits 2 and is surfaced by
  `summarize.py` as a broken `harness:<config>` result. The report job
  publishes everything, then `ingester/check_regressions.py` fails the
  workflow if any test failed or broke, so a regression day shows red.
- **Previous-run correlation** comes from the R2 manifest: `prepare.py`
  reads the last published run's `sut_sha` as `prev_sha`.

## 1. Verdict

This is the standard nightly-regression pattern, composed from existing open-source tools. The only new code is a thin glue layer: a declarative config, a Dagger pipeline, a result normalizer/ingester, area-mapping rules, and baseline promotion. Estimated split: 80–90% existing tools, 10–20% glue.

Recommended composition:

| Layer | Tool | License | Role |
|---|---|---|---|
| Scheduling + parallel fan-out | GitHub Actions (schedule + matrix) | hosted service | Daily trigger, one job per configuration, aggregator job |
| Portable container pipeline | Dagger (Python SDK) | Apache 2.0 | Same pipeline locally and in CI; every step in a container; DAG parallelism and caching |
| Software under test (pilot) | studytools Docker Compose (gen_xref + web + Redis 8) | Project owner's code | Installs each configuration from its settings file |
| Test execution | pytest + pytest-xdist + allure-pytest; Playwright/lychee later | MIT / Apache 2.0 | Runs suites in a test container; emits JUnit XML, Allure results, CTRF JSON |
| Single daily report | Allure Report (aggregated) | Apache 2.0 | One filterable HTML report per daily run; history via preserved history |
| Filterable history + trends | OpenSearch + OpenSearch Dashboards | Apache 2.0 | Elasticsearch/Kibana-equivalent analytics without Elastic License/SSPL terms; one document per test per run |
| Artifact storage | GitHub Actions artifacts + gh-pages history; MinIO optional | — / AGPL | Raw results, snapshots, Allure history |
| Optional phase 2 | ReportPortal | Apache 2.0 | ML failure clustering/triage if volume grows; heavier (Postgres, RabbitMQ, OpenSearch, microservices) |

Alternatives considered and set aside for the pilot: Testkube (excellent test orchestration, but Kubernetes-only and centralized analytics are commercial), Argo Workflows/Tekton (Kubernetes workflow engines, no test semantics), Jenkins/Buildbot (self-hosted servers to maintain), Elasticsearch+Kibana (works, but default distribution is Elastic License 2.0 / SSPL / AGPL rather than plain Apache 2.0; OpenSearch is the Apache 2.0 fork of the same 7.10 codebase).

## 2. Requirements trace

| Requirement | Design answer |
|---|---|
| Takes software to be tested + test suites | `config/<sut>.yaml` declares SUT repo/ref/build and named test suites with container image + command + result formats |
| Install multiple configurations | Matrix leg per configuration; Dagger builds/starts the SUT stack per leg with that configuration's settings/env |
| Run tests in parallel using containers | Matrix legs run concurrently (`fail-fast: false`); each leg is isolated (own runner, own Redis, own Dagger cache namespace) |
| Single report per daily run | Aggregator job merges all legs into one Allure report under one `run_id` (date + short SUT SHA) and one OpenSearch dashboard view filtered by `run_id` |
| Filterable by failure source/area | Every test result carries labels/fields: config, suite, book, category, view, status, failure signature, changed areas. Allure filters by epic/feature/story/suite; OpenSearch filters by any field |
| Correlate to latest source update | Each run records SUT HEAD SHA, previous daily SHA, commit list, changed files, and GitHub compare URL; failures are joined to changed areas |
| Initial test case: studytools, 3 outputs in parallel | Pilot config maps pbe2027 / bb2027 / bb2026 from studytools `sites.yaml` + `settings_*.yaml` |
| Own repository, flexible | Adding software = one new config file (+ optional baseline) |
| Prefer existing OSS, incl. reporting | See table in section 1 |
| Everything in containers | SUT, test runner, Dagger engine, OpenSearch, Dashboards, ingester all run as containers; host needs only Docker (and optionally the Dagger CLI) |

## 3. Architecture

```
Cloudflare Cron Worker (regression-scheduler, daily 06:17 UTC)
  -> workflow_dispatch API (GitHub schedule trigger removed
     best-effort scheduling can drop slots for hours)
        |
  prepare job
    - resolve SUT HEAD SHA + previous daily SHA
    - git log prev..HEAD -> commits, changed files, changed areas, compare URL
    - emit matrix JSON from config/<sut>.yaml
        |
  test matrix (parallel, fail-fast: false)
    leg pbe2027 | leg bb2027 | leg bb2026        (one runner each)
      Dagger: build SUT containers -> start Redis -> generate site
              -> mirror -> pytest suites in test container
      outputs: junit.xml, allure-results/, ctrf.json, counts-actual.json, logs
        |
  report job (needs: test, if: always())
    - download all leg artifacts
    - Allure generate (aggregated, with history) -> reports/<run_id>/
    - ingester: normalize to OpenSearch docs -> bulk index (if endpoint configured)
    - GitHub Job Summary: pass/fail by config, new failures, compare link
    - publish report (artifact always; gh-pages only if repo visibility allows)
```

Local parity: `dagger call daily --config config/studytools.yaml` runs the same legs on a workstation with Docker. The reporting stack runs locally with `docker compose up` (OpenSearch + Dashboards).

Persistent-history note (serverless-first): no always-on server is required. Normalized results (NDJSON, roughly 1 MB/day at pilot scale) are stored in Cloudflare R2 (10 GB free, no egress fees) and served by a static filterable dashboard on Cloudflare Pages. The dashboard is public; the bucket is not — the Pages worker reads it through a binding, so report data is exposed only through the dashboard's own routes. Self-hosted OpenSearch remains an optional alternative for teams that specifically want OpenSearch Dashboards; managed OpenSearch Serverless Classic has a ~$350/month floor and is not recommended at this scale.

## 4. Studytools pilot

The pilot SUT (a static-site generator) provides:

- Three configurations, each with its own settings file and public output repository.
- Each configuration selects a content subset and translation; the generated sites are published as public output repositories.
- Install: Docker Compose with a generator service (settings mounted read-only), a web service, and Redis with a healthcheck.
- Existing tests: offline unit tests, one pytest case per page per view (expanded/condensed), and a mirror/snapshot comparison script (exit 0 pass, 1 differences, 2 setup failure).
- The regression tester adds a read-only daily check that never pushes to output repos; publishing stays with the SUT's own workflow.

Pilot suites:

1. `unit` — offline pytest (`test_compare_sites.py`, `test_sync_site_tree.py`). Fast, runs once per leg (or once in prepare; per-leg keeps isolation simple).
2. `site-pages` — generate, mirror with compare_sites, run `test_site_pages.py` against the accepted baseline snapshots for that config. Each case is labeled book/category/view parsed from the page key (e.g. `expanded:/Mark/people`).
3. `smoke-counts` — index returns 200, viewport meta present, Help page present, no broken internal links (lychee container), row counts extracted per book/category and compared with counts derived from the pinned baseline output (e.g. Mark/people 411 rows at pilot start; counts are baselined, not hard-coded in tests).

Baseline rule: a diff against the deployed site is information; a diff against the accepted baseline is a regression failure. Intentional changes are accepted by promoting the baseline through a reviewed PR in the tester repo (workflow_dispatch `promote-baseline` opens the PR; a human merges).

Content note: generated snapshots can contain licensed text from the SUT's content sources, so snapshot copies are never stored in this repo — baselines are pins into the already-public output repositories, and derived snapshots exist only inside a run.

## 5. Correlation to source changes

Each run stores: `run_id`, timestamp, SUT repo, `sut_sha`, `prev_sha`, commit list (SHA, author, subject), changed files with add/delete counts, compare URL `https://github.com/dwongk/studytools/compare/<prev>...<head>`.

Area mapping (config-driven, longest prefix wins), illustrative examples:

- `templates/` -> templates; `static/` -> static-assets; `app.py` -> web-app
- `config/people.txt` -> category:people (likewise each config file -> its category)
- `postprocess*` -> postprocess; `parser/` -> parser; `data/` -> source-data
- `settings_*.yaml` -> configuration; `.github/workflows/` -> build-config (fallback: run everything, flag all areas)
- `tests/` -> test-harness (failures here are harness failures, reported separately)

Report views built on this:

- **New failures since prev_sha**: tests failing today that passed on the previous daily run, grouped by changed area.
- **Failures by area**: config x book x category heat table for the run.
- **Suspect changes**: changed areas that intersect failing tests' areas, with commit links. This is correlation, not proof; the report says so.
- Phase 2 (test impact analysis): per-test coverage/call-tree map (a coverage recorder) intersected with changed functions gives a stronger suspect list and enables selective re-runs. Daily runs always run the full suite; selection is for PR-speed feedback only.
- Live run progress (R2 progress-events design): the workflow publishes small JSON progress objects to R2 while a run is in flight — `progress/current.json` (pointer: run_id, started_at, sut_sha, github_run_url, configs, state running/done/failed) written by prepare, and `progress/<run_id>/<job>.json` per job. Each leg reports stages (starting → generating → mirroring → unit → site-pages → smoke-counts → done/failed) via `ingester/progress.py`'s Reporter, and a pytest plugin (`pipeline/progress_plugin.py`) streams cumulative test counts (done/total/passed/failed) into the same object during suites. Uploads use the aws CLI with the workflow's existing R2 credentials, throttled to ~5s, and never fail the run. The report job marks aggregating/publishing/deploying/done, with a failure marker if it dies before publishing. The dashboard worker combines the objects at `/api/progress.json` (no-store); the landing page polls every 10s while a run is active and renders a progress card (overall test bar, per-job stage bars, elapsed time, GitHub run link, staleness warning after 180s without updates), then refreshes results when the run finishes. A failed run's card lingers 30 minutes. Rejected alternatives: GitHub API polling from the Worker (needs a GitHub token in Cloudflare, step-level granularity only) and GitHub webhooks (more moving parts, same granularity).
- Alerting options (researched, not adopted in this form; Grafana alerts cover the dead-man's switch today): GitHub built-ins cover run progress (visualization graph, history, logs, job timing, badges, notifications for triggered runs) but have no test-level alerting and no dead-man's switch for runs that never happen. Cloudflare Monitors (beta) are scheduled SQL queries over Cloudflare datasets (threshold / anomaly / SLO; email, webhook, chat, PagerDuty, coding-agent destinations) — no GitHub dataset and no URL checks, so they cannot see test runs directly. Bridge if adopted later: publish step writes one Workers Analytics Engine data point per run (pass rate, failed, new failures) via a small Worker endpoint; Monitors then alert on new_failures > 0, pass_rate < 100, and freshness (no data point in ~25h catches silent non-runs such as token expiry). $0 at pilot scale (Analytics Engine free tier 100k writes/day; 3-month retention is fine for alerting since R2 keeps history). Classic Cloudflare notifications also include a Pages deployment alert for dashboard deploys.
- Allure reports on the dashboard: each run's Allure report is stored long-term in R2 as ONE gzipped single-file report (`allure/<run_id>.html.gz`, generated with `allure generate --single-file`), served by the worker at `/allure/<run_id>.html` (worker decompresses via DecompressionStream — a `content-encoding` response header did not survive to the browser and rendered raw gzip). Measured at pilot scale: multi-file report = 12.5 MB / 3,677 files; single-file = 17.5 MB raw, **2.79 MB gzipped**. The rolling Allure history directory (0.7 MB) is stored at `allure/history/` and restored from R2 each run, so Allure's native history/duration/category trends survive artifact expiry. Per-run Allure headline numbers (totals, duration, categories) are copied into manifest.json at publish time (`ingester/allure_summary.py`) — manifest trend data is never pruned, and the dashboard renders an all-runs duration trend from it. Free-tier budget (R2: 10 GB storage, 1M Class A writes/mo, 10M Class B reads/mo, no egress fees): storage 2.79 MB/day ≈ 1.02 GB/year, with reports older than 5 years pruned in the publish step → steady state ≤ ~5.1 GB (51% of free tier); writes ≈ 8/day (≈240/mo); reads trivial. R2 is the long-term store; Actions artifacts are not used for report retention.
- Aggregated Allure history: an artifact-based history restore cannot accumulate (`actions/download-artifact` only fetches artifacts from the current run), so history is restored from R2 each run and each generation writes `executor.json` (buildOrder = GitHub run number, buildName = run_id, buildUrl = CI run, reportUrl = dashboard report) so trend points link back to their CI runs. Allure 2 keeps a bounded per-test history window, so the manifest-backed dashboard trends are the unbounded long-term record.
- Intra-run handoffs via R2: prepare/test/report do not use Actions artifacts at all. `run-meta.json` and per-leg `results-<config>.tar.gz` (mirrors/comparison snapshots excluded) pass through `transfer/<run_id>/` in the R2 bucket, pruned by the report job after 7 days, because R2 already holds the long-term Allure/NDJSON/manifest copies. Reason: Actions artifact storage is metered hourly against a small included allowance and uploads are blocked once it is used up — object storage the pipeline already depends on is the cheaper, more predictable handoff channel.

## 6. Data model (OpenSearch)

Index: `regression-tests` (data stream or monthly indices). One document per test case per run:

```json
{
  "@timestamp": "2026-01-02T12:04:31Z",
  "run_id": "2026-01-02_a6f860d",
  "sut": "studytools",
  "sut_sha": "a6f860d...",
  "prev_sha": "39a515d...",
  "config": "pbe2027",
  "suite": "site-pages",
  "test_id": "expanded:/Mark/people",
  "book": "Mark",
  "category": "people",
  "view": "expanded",
  "status": "failed",
  "duration_ms": 1234,
  "failure_signature": "sha256:...",
  "failure_message": "Page content differs ...",
  "changed_areas": ["category:people", "templates"],
  "changed_files": ["config/people.txt"],
  "is_new_failure": true,
  "report_url": "..."
}
```

Plus one `regression-runs` document per daily run with totals and the commit list. Dashboards: Daily Run, Failures by Area, New Failures, Flaky Tests (status transitions in last 10 runs), Pass-Rate Trend.

Allure labels mirror the same taxonomy: epic = SUT, feature = config, story = book/category, suite = suite name, plus custom labels for run_id and sut_sha. Failure categories (`categories.json`) classify by message/trace regex: content-diff, missing-page, count-drift, harness-error, infrastructure.

## 7. Repository layout

```
config/<sut>.yaml               # SUT + configurations + suites + area map
dagger/                         # Python Dagger module (pipeline as code)
ingester/                       # JUnit/Allure/CTRF -> OpenSearch NDJSON
reporting/opensearch/           # index templates, ingest pipeline
reporting/dashboards/           # saved objects (NDJSON export)
baselines/<sut>/<config>/       # baseline-meta.json only (output-repo pin)
.github/workflows/daily-regression.yml
.github/workflows/promote-baseline.yml
docker-compose.yml              # OpenSearch + Dashboards (+ optional MinIO)
docs/design.md                  # this document
tests/                          # tests for the ingester and config loader
```

Adding another SUT: copy the sample config (`config/example.yaml`), change repo/build/configurations/suites/area map, add a baseline. No pipeline code changes if it fits the docker-compose build type.

## 8. Phases

- **Phase 0 (pilot, ~1–2 days of work):** repo scaffold, daily workflow, Dagger legs for the 3 studytools configs, unit + site-pages + smoke-counts suites, aggregated Allure report as artifact + Job Summary, SHA-range correlation in the summary. Baseline seeded from current deployed sites.
- **Phase 1 (serverless, $0 at pilot scale):** report job writes NDJSON results to Cloudflare R2; static public dashboard on Cloudflare Pages. Dashboard layout: the landing page shows latest-run KPIs, the pass-rate trend, and an Error Distribution Table — failed/broken tests from the 10 most recent runs pivoted by failure signature (digit-normalized failure string), runs as columns (most recent leftmost), rows ordered by recency of last occurrence so newest errors sit top-left and older errors drop off toward the bottom-right (ties by count in that run, then 10-run total), cells counting tests per failure per run with new-failure markers and totals at the top-left; run headings link to that run's full report and each count links to the first occurrence of that failure there. The full per-test report (all rows rendered, filterable by run/config/status/area/search) lives on its own page (`report.html`), reached through those table links (no separate landing-page link). Reporting canary: one smoke test per configuration fails by design so the EDT always displays a live row proving the reporting pipeline works; canary results are flagged in the NDJSON, excluded from the regression gate and pass-rate KPIs, badged in the EDT, and categorized in Allure. Optional D1 indexing remains possible. Alternatives if a managed UI is preferred: Grafana Cloud Free (50 GB logs but only 14-day retention; Pro $19/month extends metrics to 13 months) or Allure TestOps Cloud ($39/user/month, from 1 user, no free plan).
- **Phase 2:** test impact analysis using per-test coverage/call-tree data; selective PR runs in studytools; self-hosted OpenSearch/ReportPortal evaluation only if query/triage volume outgrows the serverless dashboard.
