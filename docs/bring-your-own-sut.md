# Bring your own SUT: run daily-regression-tester on your site

This guide takes you from a fork of **daily-regression-tester** to
your own daily regression run: a generated site is rebuilt every
day, compared page-by-page against an accepted baseline, and the
results are published to a dashboard with failure triage and
alerting. The pilot deployment tests three production sites
(~4,000 page-level tests in about 6 minutes); nothing in the
pipeline is specific to them except the items listed under
[What to replace or delete](#what-to-replace-or-delete).

## Overview: what the tester expects from your SUT

The tester is built for a **generated static website** (or any
service whose output is a tree of HTML pages):

- A **source repository** (the SUT) that can generate the site,
  ideally via Docker Compose: one *generator* service that builds
  the site and exits 0, one *web* service that serves it.
- An **output repository** holding the generated HTML as committed
  files (the GitHub Pages pattern). A baseline is a pinned commit
  of this repository — the tester stores no output copies and
  derives baseline snapshots from that checkout at run time.
- **Deterministic output.** The same source commit must generate
  byte-stable page text; timestamps, random IDs, or rotating
  content in visible text will read as daily regressions. If your
  pages embed volatile markup, ship a custom snapshot adapter
  (see [Snapshot adapter](#snapshot-adapter)).
- One or more **configurations** (variants of the site, e.g.
  locales or editions), each with its own settings file, output
  repository, deployed URL, and baseline pin. Each configuration
  is one parallel CI leg.

Architecture in words:

```
scheduler (Cloudflare Worker cron, or GitHub schedule)
  -> workflow_dispatch
     prepare: resolve SUT HEAD, previous run SHA, changed areas, matrix
     test (one leg per configuration, parallel):
        checkout SUT + output repo at baseline pin + output repo at main
        docker compose up (generator builds, web serves)
        mirror generated site -> snapshots vs baseline snapshots
        suites: unit (optional) / site-pages (optional) / smoke-counts
        leg results -> R2 transfer prefix
     report: aggregate Allure, summarize to NDJSON, publish manifest +
        results + Allure to R2, deploy Pages dashboard,
        push Grafana metrics/logs, regression gate verdict
```

## Minimal local path

Prerequisites: Python 3.12 (the workflows use 3.12), git, and —
for the full leg — Docker with the Compose plugin. The
already-running-site variant needs no Docker.

```sh
git clone https://github.com/<you>/daily-regression-tester.git
cd daily-regression-tester
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt
python3 -m pytest tests/        # tester unit tests; no secrets needed
```

### 1. Write your config

Copy the sample and edit every value:

```sh
cp config/example.yaml config/my-site.yaml
```

Field by field (schema enforced by `ingester/config_loader.py`):

| Field | Meaning |
|---|---|
| `sut.name` | Short SUT id. Names the baselines directory (`baselines/<name>/`) and labels reports. |
| `sut.repo` | `owner/repo` of the SUT source repository. |
| `sut.ref` | Default SUT ref to test (usually `main`). |
| `sut.build.type` | `docker-compose` (the only implemented build type). |
| `sut.build.compose_file` | Compose file name inside the SUT checkout. |
| `sut.build.generator_service` | Compose service that generates the site and exits 0; the leg waits for it (600 s timeout). |
| `sut.build.web_service` / `web_port` / `health_path` | Service serving the generated site; the leg waits for HTTP 200 at the site URL. |
| `sut.build.unit_tests` | Optional list of pytest paths run inside the SUT checkout. `[]` skips the unit suite. |
| `sut.build.site_pages_test` | Optional per-page pytest file in the SUT; receives `SITE_COMPARISON_RUN_DIR` with `local/` and `remote/` snapshot trees. `""` skips it — the comparison report and smoke suite still run. |
| `sut.build.help_page` | Help/about page the smoke suite requires (default `help.html`); `""` disables that check. |
| `configurations[].name` | Leg name; also the baselines subdirectory. |
| `configurations[].settings_file` | Settings file inside the SUT checkout. The leg passes its absolute path to Compose as `SETTINGS_FILE`, plus `WEB_PORT` for the web service's host port — your Compose file should consume both. |
| `configurations[].output_repository` | `owner/repo` holding generated HTML. |
| `configurations[].deployed_url` | Live site URL (used for the informational deployed diff and baseline snapshot URLs). |
| `test_suites` | Descriptive metadata for reports; suite execution is driven by `sut.build` above plus the built-in smoke-counts suite. |
| `reporting.cloudflare.*` | R2 bucket, Pages project, manifest/results keys for the dashboard. Set `enabled: false` until you wire up Cloudflare. |
| `correlation.area_map` | Path-prefix → area rules used to correlate failures with changed files (longest prefix wins; `fallback_area` otherwise). Rewrite for your repo layout. |
| `baselines.dir` / `promotion` | Baseline pin directory (`baselines/<sut.name>`) and promotion mode (`pull-request`). |
| `schedule.cron_utc` | Documentation of your intended daily time; actual scheduling is the Worker cron or a GitHub `schedule:` trigger. |

Extra per-configuration keys (the pilot carries `version` and
`books`) are allowed and ignored by the loader — use them for your
own tooling.

### 2. Pin your first baseline

Check out your output repository at the commit you accept as
correct, then record the pin:

```sh
git clone https://github.com/<you>/<output-repo>.git baseline-src
python3 pipeline/seed_baseline.py \
  --config-file config/my-site.yaml \
  --configuration main \
  --baseline-src baseline-src
```

This writes `baselines/my-site/main/baseline-meta.json` (output
repo, accepted SHA, page counts). Commit it. Re-running against
the same SHA is a no-op.

### 3. Run one leg locally

Full path (Docker Compose builds your site):

```sh
git clone https://github.com/<you>/<sut-repo>.git sut
python3 pipeline/run_leg.py \
  --config-file config/my-site.yaml \
  --configuration main \
  --sut-dir sut \
  --baseline-src baseline-src \
  --results-dir results-main
```

Already-running site (no Docker; `--sut-dir` still points at a
checkout, used for the optional SUT suites and snapshot adapter):

```sh
python3 pipeline/run_leg.py \
  --config-file config/my-site.yaml \
  --configuration main \
  --sut-dir sut \
  --baseline-src baseline-src \
  --results-dir results-main \
  --skip-compose --site-url https://your-site.example/ \
  --skip-deployed
```

Exit code 0 means the harness completed — test failures are data,
not a harness crash. Exit code 2 is a setup/harness failure (see
`harness_error` in the summary). Read the results in
`results-main/`:

- `leg-summary.json` — page counts, baseline SHA, suite exit codes
- `comparison-report.md` — changed / missing pages vs baseline
- `junit-<suite>.xml`, `allure/` — per-suite results
- `counts-actual.json` vs `baseline-counts.json` — table row counts

One smoke test always fails on purpose: the **reporting canary**.
It proves the reporting pipeline is alive, is excluded from the
regression gate and pass-rate KPIs, and should be the only failure
on a clean first run.

### Snapshot adapter

Snapshots are normalized page text plus sorted link targets. If
your SUT ships `scripts/compare_sites.py`, the leg uses it (the
pilot does, for site-specific normalization). Otherwise the
generic adapter in `pipeline/compare_sites.py` is used: visible
text lines, scripts/styles dropped, internal links made
site-relative. A `condensed/` tree plus `condensed.html` is
treated as a second view; single-view sites need nothing special.
Ship your own adapter only if your pages embed volatile content
that must be stripped before comparison; implement the interface
documented at the top of `pipeline/compare_sites.py`.

## Baseline workflow

- **First baseline:** seed as above, commit the pin.
- **Intentional output change:** after the new output merges to
  your output repository, promote it — locally with
  `seed_baseline.py` against a fresh checkout plus a reviewed PR,
  or via Actions → **Promote baseline** (configuration +
  output ref), which pins the commit and opens the PR for you.
  Merging the PR accepts the new baseline. Nothing promotes
  automatically; daily runs keep failing on the difference until
  you do.
- **Reading a red day:** `comparison-report.md` (or the dashboard
  error-distribution table) groups failures by signature; the run
  metadata lists SUT commits and changed areas since the previous
  run, so triage starts from what changed.

## Daily automation path

The two workflows are `workflow_dispatch`-only by design: fork
pull requests can never trigger them or reach secrets. To run
daily in your fork:

1. Point the workflow defaults at your config: change the
   `config_file` input default in
   `.github/workflows/daily-regression.yml` and
   `.github/workflows/promote-baseline.yml` (or pass `config_file`
   on every dispatch — the scheduler Worker sends no inputs, so
   defaults matter for scheduled runs).
2. Create a private Cloudflare R2 bucket for results/transfer and
   set the secrets/variables below. **R2 is not optional in the
   workflow as shipped**: intra-run handoffs (run metadata, leg
   results) go through R2 instead of metered Actions artifacts,
   unconditionally. The `CLOUDFLARE_REPORTING_ENABLED` variable
   gates only publishing/dashboard/progress, not the transfer.
   If you don't want R2, replace those transfer steps with
   `actions/upload-artifact` / `download-artifact`.
3. Dispatch **Daily regression** manually once and watch
   prepare → legs → report before scheduling anything.
4. Schedule it (below), then optionally add the dashboard and
   Grafana layers.

### Secrets and variables

GitHub repo → Settings → Secrets and variables → Actions.

| Name | Kind | Required for |
|---|---|---|
| `SUT_READ_TOKEN` | secret | Prepare (resolve SUT SHA/range via API), SUT checkout, baseline promotion PR. Fine-grained PAT: contents read on the SUT repo; contents + pull-requests write on this tester repo for promotion. |
| `R2_ACCESS_KEY_ID` / `R2_SECRET_ACCESS_KEY` | secret | R2 transfer + publishing (bucket-scoped S3 credentials). |
| `CLOUDFLARE_ACCOUNT_ID` | secret | Builds the R2 endpoint URL; also Pages deploy. |
| `R2_BUCKET` | variable | Bucket name used by every R2 step. |
| `CLOUDFLARE_REPORTING_ENABLED` | variable | `true` enables manifest/results publishing, dashboard deploy, and live progress. |
| `PAGES_PROJECT` | variable | Cloudflare Pages project name for the dashboard deploy. |
| `CLOUDFLARE_API_TOKEN` | secret | Pages deploy via wrangler (reporting only). |
| `GRAFANA_CLOUD_METRICS_URL` / `GRAFANA_CLOUD_METRICS_USER` / `GRAFANA_CLOUD_API_TOKEN` | secret | Optional Grafana metrics push. Absent = skipped, fail-open. |
| `LOKI_URL` / `LOKI_USER` / `LOKI_TOKEN` | secret | Optional container-log shipping/backfill. Absent = skipped. |

No secret values ever go in config files; configs reference
infrastructure by name only.

### Scheduling options

- **Cloudflare Worker (pilot choice):** deploy
  `reporting/scheduler/` with wrangler, set `DISPATCH_URL` in
  `worker.js` to your repo, set the cron in `wrangler.toml`, and
  add Worker secrets `GH_DISPATCH_TOKEN` (fine-grained PAT, Actions
  read/write on this repo only) and `TEST_SECRET` (guards the
  manual `POST /dispatch` test path). GitHub's own scheduler is
  best-effort and can drop slots for hours; the Worker cron
  queues the dispatch immediately.
- **GitHub schedule (simpler):** add a `schedule:` trigger with
  your cron to `daily-regression.yml`. Accept that runs may start
  late. Keep `workflow_dispatch` for manual runs either way.

### Report publishing (R2 + Pages dashboard)

1. Create the R2 bucket (private; public access off) and a
   bucket-scoped API token for the secrets above.
2. Create a Cloudflare Pages project; set `reporting/dashboard/
   wrangler.toml` `name` to the project and the `RESULTS` bucket
   binding to your bucket. The dashboard reads results through
   the Pages worker in `reporting/dashboard/public/_worker.js`;
   the bucket itself is never public.
3. Set `CLOUDFLARE_REPORTING_ENABLED=true` and `PAGES_PROJECT`;
   the report job publishes manifest/results/Allure to R2 and
   deploys the dashboard each run. Preview locally with
   `cd reporting/dashboard && npx wrangler pages dev public`.

### Optional Grafana/Loki observability

Follow `monitoring/README.md`: Grafana Cloud free stack,
access-policy token (`metrics:write`, `logs:write`, `logs:read`),
the six secrets above, dashboard JSON import, and the four alerts
(gate failed, canary count wrong, canary stale, no run in 26 h —
the last two are the dead-man's switch for a dead schedule or
expired token). Everything fail-opens: missing secrets or a
Grafana outage never fail a leg. Adjust the canary-count alert to
your configuration count (one canary per leg).

## What to replace or delete

Honest list — the pipeline is generic, these pilot specifics are
not:

- `config/studytools.yaml` — delete; your `config/<your-sut>.yaml`
  replaces it. Update the `config_file` defaults in both
  workflows to match.
- `baselines/studytools/` — delete; seed your own pins under
  `baselines/<your-sut>/`.
- `reporting/scheduler/worker.js` — `DISPATCH_URL` owner/repo
  placeholder; `wrangler.toml` name/cron.
- `reporting/dashboard/wrangler.toml` — Pages project name and R2
  bucket binding. Dashboard titles/branding in
  `reporting/dashboard/public/index.html` and `report.html`.
- `monitoring/grafana-dashboard-public.json` — import as-is, but
  panel links/branding are the pilot's; `pipeline/backfill_logs.py`
  treats the pilot generator service name (`gen_xref`) as
  backfill-only — change `BACKFILL_ONLY_SERVICES` to your
  generator service if you use Loki backfill.
- `docs/design.md` — pilot design history; keep, trim, or replace
  with your own notes. README live-demo links point at the pilot
  deployment.
- Hardcoded pilot assumptions that remain in code (documented, not
  hidden): smoke suite expects a viewport meta tag and (unless
  disabled) a help page; row counting compares `<tr>` data rows;
  `ingester/summarize.py` parses `expanded:`/`condensed:` view
  labels from site-pages test IDs for area correlation — other
  label shapes still summarize, with coarser correlation.

## Troubleshooting

- **`ConfigError: config requires sut.name and sut.repo`** (or
  `configuration missing ...`, `duplicate configuration name`,
  `unknown configuration ...; known: ...`) — config schema;
  compare against `config/example.yaml`.
- **`GH_TOKEN environment variable is required`** — prepare step;
  `SUT_READ_TOKEN` secret missing or not passed.
- **`generator container (...) not found after compose up`** —
  `sut.build.generator_service` doesn't match a Compose service
  name, or Compose failed earlier (see `logs/compose.log` in the
  results dir).
- **`generator (...) exited with code N`** / **timed out waiting
  for generator (600s)** — your build failed or hung; compose log
  has the output. Check `SETTINGS_FILE` handling in your Compose
  file.
- **`web service did not answer 200 ... (180s)`** — web service
  not serving on `WEB_PORT`, or health path wrong.
- **`mirror seed failed: .../index.html`** — site URL unreachable
  or no index page. An empty mirror (0 pages) usually means the
  site URL path is wrong (missing base path).
- **`baseline source not found`** — `--baseline-src` checkout
  missing; in CI, the baseline pin file or output repo checkout
  failed first.
- **Every page changed on first run** — baseline seeded from a
  different output state than the generator produces (stale
  checkout, different settings file), or volatile page content;
  see the snapshot adapter notes.
- **`row count drift` / `pages with tables missing from
  baseline`** — real output change or unseeded baseline; promote
  if intentional.
- **`no leg results found in R2 transfer prefix`** — R2 secrets,
  `R2_BUCKET`, or account ID wrong; check the prepare/leg upload
  steps in the same run.
- **Promote workflow: "nothing to promote"** — output repo already
  at the pinned SHA.
- **Only the canary fails** — that's a healthy run; the canary is
  intentional and excluded from the gate.

## Security notes

- Workflows are dispatch-only: fork PRs cannot run them or reach
  secrets. Keep it that way; if you add PR triggers, never use
  `pull_request_target` with checkout of PR code, and require
  approval for fork workflows in Actions settings.
- Least-privilege tokens: scheduler token Actions-only on this
  repo; SUT token read-only except promotion writes on this repo;
  R2 credentials bucket-scoped; Grafana token write-only scopes.
  Set expiries and calendar the renewals — the dead-man's-switch
  alerts exist because tokens expire silently.
- The results bucket stays private; only the Pages dashboard
  reads it. Remember run logs and published reports can contain
  generated site text — treat dashboard visibility as publishing
  that text.
- Branch-protect `main` (PR required, no force pushes) so baseline
  pins change only through reviewed promotion PRs.
