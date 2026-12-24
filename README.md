# daily-regression-tester

Daily, containerized regression testing for generated websites — built
to catch content regressions across three production sites (nearly
4,000 page-level tests per run, about 6 minutes, $0/month serverless
reporting).

**Live demos**

- [Case study](https://dwongk.github.io/regression-tester.html) —
  architecture, design decisions, and what the system has caught
- [Live regression reports](https://regression-reports.pages.dev) —
  daily run KPIs, failure triage by error signature, Allure history
- [Grafana dashboard](https://azurecatamaran3596.grafana.net/public-dashboards/bef3914ede7047e4a25df591efe9b669) —
  run, job, and container observability with alerting

Design background: [docs/design.md](docs/design.md).

## How a daily run works

1. **Prepare** resolves the SUT (software under test) HEAD SHA, the
   previous daily SHA from the results manifest, the commit range and
   its changed areas, and the configuration matrix.
2. **One leg per configuration** runs in parallel: Docker Compose
   installs the SUT with that configuration's settings, the generated
   site is mirrored and snapshotted, and three suites run — `unit`,
   `site-pages` (one case per page per view, snapshots vs. the accepted
   baseline), and `smoke-counts` (index, help page, broken links, row
   counts).
3. **Report** aggregates a single Allure report, publishes normalized
   results to Cloudflare R2 for the public dashboard, pushes metrics
   and logs to Grafana Cloud, and fails the workflow if any test failed
   or broke — after publishing, so a red day still has full evidence.

Baselines are **pinned commits of the public output repositories**
(`baselines/<sut>/<config>/baseline-meta.json`); legs derive baseline
snapshots and counts from those files at run time, so this repo stores
no output copies. Baselines change only through a reviewed
"Promote baseline" pull request. Runs are read-only: they never push
to the output website repositories.

Scheduling is external: a Cloudflare Worker cron
(`reporting/scheduler/`) dispatches the workflow daily at 06:17 UTC,
because GitHub's own `schedule:` trigger is best-effort and can drop
slots for hours. Both workflows are `workflow_dispatch`-only.

## Design trade-offs

- **Pinned-commit baselines over live-only checks** — failures
  correlate to the source changes since the baseline, so triage starts
  from what changed, not from scratch.
- **Failure triage by error signature over raw failure lists** —
  recurring failures group together across recent runs (an error
  distribution table), so new breakage stands out from known noise. A
  reporting canary — one deliberate failure per configuration — proves
  the reporting path itself is alive.
- **Push-based metrics and R2 handoffs over scraping ephemeral
  runners** — observability survives runner teardown, intra-run
  handoffs avoid metered Actions artifact storage, and the whole
  reporting stack (R2 + Pages + Workers + Grafana Cloud free tiers)
  runs at $0/month with no server to maintain.
- **Fail-open observability** — missing secrets or a Grafana outage
  never fail a leg; the regression gate is the only verdict.

## Tech stack

- **Testing:** Python, pytest, allure-pytest, Allure Report
- **CI/CD:** GitHub Actions (matrix legs), Docker Compose, external
  Cloudflare Worker scheduler
- **Reporting:** Cloudflare R2 + Pages (public dashboard, private
  bucket), NDJSON results + manifest trends
- **Observability:** Grafana Cloud (Prometheus metrics, Loki logs via
  Alloy, container sampler), dead-man's-switch alerts

## Use it with your own SUT

Fork it, point it at your generated site, and run your own daily
regression tester. The full path — config, first baseline, local
leg, GitHub Actions, scheduling, dashboard, optional Grafana — is
in [docs/bring-your-own-sut.md](docs/bring-your-own-sut.md). The
short version:

```sh
pip install -r requirements.txt
python3 -m pytest tests/          # tester unit tests, no secrets needed
cp config/example.yaml config/my-site.yaml   # then edit every value
python3 pipeline/seed_baseline.py \
  --config-file config/my-site.yaml --configuration main \
  --baseline-src /path/to/output-repo-checkout
python3 pipeline/run_leg.py \
  --config-file config/my-site.yaml --configuration main \
  --sut-dir /path/to/your-sut \
  --baseline-src /path/to/output-repo-checkout \
  --results-dir results-main
```

Your SUT needs a Docker Compose build (generator service that
exits 0, web service that serves the site) or an already-running
site (`--skip-compose --site-url ...`), plus an output repository
holding the generated HTML to pin baselines against. A generic
snapshot adapter is built in; SUT-specific test suites are
optional and config-driven.

Honest scope: the pilot SUT is a private repository and its daily
workflow needs the maintainer's Cloudflare/Grafana infrastructure
and secrets, so the workflows here will not run end-to-end from a
fork until you wire up your own (the guide lists every secret and
which are optional).

This repository is the sanitized public architecture; the daily runner itself stays private, keeping credentials and operational detail out of the public code.

Optional local reporting stack (OpenSearch + Dashboards):

```sh
docker compose up -d          # OpenSearch :9200, Dashboards :5601
```

Local dashboard preview with sample data:

```sh
cd reporting/dashboard && npx wrangler pages dev public
```

## Layout

- `config/` — one YAML per SUT (configurations, suites, area map);
  `example.yaml` is the sanitized starting point
- `docs/bring-your-own-sut.md` — fork-to-daily-run guide
- `pipeline/` — leg runner, mirroring/snapshots, container sampler,
  metrics push, baseline seeding
- `ingester/` — prepare (SUT range + matrix), summarize
  (JUnit → NDJSON), publish (R2), regression gate
- `tests/` — tester unit tests + the smoke-counts suite run in legs
- `reporting/dashboard/` — Cloudflare Pages dashboard + R2 worker
- `reporting/scheduler/` — Cloudflare Worker cron dispatcher
- `monitoring/` — Grafana dashboard JSON, Alloy log config, setup
- `baselines/` — output-repository pins per SUT and configuration
- `.github/workflows/` — daily matrix run + baseline promotion
  (dispatch-only; require maintainer secrets to execute)

## Adding software

Follow [docs/bring-your-own-sut.md](docs/bring-your-own-sut.md):
copy `config/example.yaml`, change the SUT repo/build,
configurations, test suites, and area map, pin a baseline with
`pipeline/seed_baseline.py`, and point the workflow `config_file`
defaults at your config. No pipeline changes for docker-compose
builds.

Writing: [Amusing Muse](https://amusingmuseai.wordpress.com/) — notes on AI-assisted engineering and building with an agent.
