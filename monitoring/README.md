# Grafana monitoring

Demo observability layer beside the Cloudflare dashboard: run health,
job timing, Docker container lifecycles, and container logs over a
14-day window on Grafana Cloud Free ($0). The Cloudflare dashboard
stays the system of record; Grafana is the operational/debugging view.

Pieces:
- `pipeline/container_sampler.py` — polls `docker stats` + `docker
  events` during each test leg, pushes container/runner metrics.
- `monitoring/alloy-logs.alloy` — Grafana Alloy config tailing
  container logs into Loki (labels: job/config/service/container/
  run_id).
- `pipeline/push_metrics.py` — report-job summary push (gate, pass
  rate, canary count, per-test failures, job timings, queue delay,
  artifact sizes).
- `pipeline/backfill_logs.py` — verifies Loki line counts against
  each leg's compose.log; backfills any service Loki missed.
- `monitoring/grafana-dashboard-public.json` — importable dashboard
  (30 panels; combined container CPU/memory arc gauges, runner
  CPU/memory gauges, Containers up 14-day chart, Failed tests table,
  Loki log panels, data links from charts and tables into
  pre-filtered logs). This is the only dashboard; per-build
  drill-downs live in the Cloudflare dashboard and Loki Explore.

Everything fail-opens: missing secrets or a Grafana outage never
fails a leg or the run.

## One-time setup (about 10 minutes)

1. Create a Grafana Cloud account at grafana.com (free tier, no
   credit card).
2. Create a stack (suggested name: `regression-tester`). Pick the
   region offered by default.
3. In the stack, open **Details** for Prometheus and for Loki and
   note each service's instance ID and URL host:
   - Metrics push URL:
     `https://prometheus-prod-<region>.grafana.net/api/v1/push/influx/write`
   - Loki push URL:
     `https://logs-prod-<region>.grafana.net/loki/api/v1/push`
4. Create an access-policy token (Grafana Cloud → Access Policies)
   with scopes `metrics:write`, `logs:write`, and `logs:read` (the
   report job's Loki backfill verification reads log counts; without
   `logs:read` it fails with HTTP 401 and is skipped). Copy the token to
   the password manager; it is shown once.
5. Add GitHub Actions secrets (repo → Settings → Secrets and
   variables → Actions):
   - `GRAFANA_CLOUD_METRICS_URL` — metrics push URL from step 3
   - `GRAFANA_CLOUD_METRICS_USER` — Prometheus instance ID (numeric)
   - `GRAFANA_CLOUD_API_TOKEN` — the token from step 4
   - `LOKI_URL` — Loki push URL from step 3
   - `LOKI_USER` — Loki instance ID (numeric)
   - `LOKI_TOKEN` — same token as step 4
6. Set usage alerts in Grafana Cloud (Cost Management / usage
   alerts): active series approaching 10,000 and logs approaching
   50 GB. Expected steady state is under 250 series and under
   1 GB logs, so any approach to the caps means something is wrong.

## Dashboard import

Grafana → Dashboards → New → Import → upload
`monitoring/grafana-dashboard-public.json`. When prompted, map
`DS_PROMETHEUS` to the stack's Prometheus datasource and `DS_LOKI`
to the Loki datasource. The dashboard defaults to the last 14 days;
drag on any chart to zoom, or use the time picker.

Visibility: the dashboard is shared publicly for the portfolio
(Share → Public dashboard). Panels show test names, failure output,
and raw container logs, so keep that in mind before adding a panel
with anything more sensitive.

## Alerts (create once in Grafana → Alerting)

Contact point: email to the maintainer (Grafana Cloud sends
alert email itself; no SMTP setup needed). Notification policy:
default route to that contact point.

| Alert | Query (Prometheus) | Fires when |
|---|---|---|
| Regression gate failed | `max(last_over_time(regression_latest_gate_passed[26h]))` | < 1 (evaluate 5m) |
| Canary count wrong | `max(last_over_time(regression_latest_canary_failures[26h]))` | != 3 (evaluate 5m) |
| Canary stale (reporting broken) | `absent_over_time(regression_latest_canary_failures[26h])` | > 0 (evaluate 5m) |
| No run in 26h | `absent_over_time(regression_run_info[26h])` | > 0 (evaluate 5m) |

Series names carry the measurement prefix (`regression_run_*` from
measurement `regression_run`). Gate/canary alerts and the stat panels
read the `regression_latest_*` series, which carry no `run_id` label
and are overwritten by each run — summing the per-run
`regression_run_*` series across a window would double-count when
several runs land the same day. `last_over_time`/`absent_over_time` windows keep
the rules correct between daily runs, where plain instant queries
would go stale after 5 minutes. Note: Grafana Cloud email contact
points can only send to organization members, so the maintainer's
email must be invited to the Grafana organization first.

The stale rules are the dead-man's switch: they catch a dead
schedule or an expired GitHub token, which produce no failing run
to alert on.

## Verification after the first run

1. Dispatch the workflow manually (or wait for 06:17 UTC).
2. In the test-job logs, confirm the sampler/Alloy start step ran
   and the stop step kept `sampler.log`/`alloy.log` in the leg
   artifacts.
3. In the report-job logs, confirm "push_metrics: pushed N lines"
   and per-service `loki=N file=M ok` lines from backfill_logs.
4. Open the dashboard: Containers up shows a blip to 9; zoom into
   it; the container CPU/memory arcs show each container's last-run
   peak with range-max ticks; Failed
   tests lists the 3 canaries; clicking a canary's Logs link lands
   on its log lines. Tests by status shows non-passed statuses only,
   counted once (the `config="all"` total series is excluded).
5. Break a leg on purpose once (dispatch with a bad SUT ref) and
   walk red Gate → Failed tests → error logs in two clicks.
