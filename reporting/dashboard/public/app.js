"use strict";
const $ = (id) => document.getElementById(id);
const EDT_RUNS = 10;

function escapeHtml(s) {
  return String(s ?? "").replace(/[&<>"']/g, (c) =>
    ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}

// Pivot failed/broken docs into an error distribution table.
// runsDesc: [{ run_id, timestamp, sut_sha, pass_rate, failures: [doc] }]
// ordered most recent first. Returns { columns, rows, totals } where each
// row is one failure (grouped by failure_signature, the digit-normalized
// failure string identity) with per-run counts aligned to columns.
function buildEDT(runsDesc) {
  const bySig = new Map();
  runsDesc.forEach((run, col) => {
    for (const d of run.failures) {
      const sig = d.failure_signature || d.failure_message || "(no message)";
      let row = bySig.get(sig);
      if (!row) {
        row = {
          signature: sig,
          message: d.failure_message || "",
          counts: runsDesc.map(() => 0),
          newFlags: runsDesc.map(() => false),
          canary: true,
          tests: new Set(),
          configs: new Set(),
          total: 0,
        };
        bySig.set(sig, row);
      }
      row.counts[col] += 1;
      row.total += 1;
      if (!d.canary) row.canary = false;
      if (d.is_new_failure) row.newFlags[col] = true;
      row.tests.add(d.test_id);
      row.configs.add(d.config);
      if (!row.message && d.failure_message) row.message = d.failure_message;
    }
  });
  // Newest errors top-left, older errors dropping off bottom-right:
  // order rows by recency of last occurrence (column 0 is the latest
  // run), then by count in that run, then by 10-run total. A failure
  // still occurring today sits at the top; one that stopped occurring
  // sinks below everything seen more recently.
  for (const row of bySig.values()) {
    row.lastSeen = row.counts.findIndex((n) => n > 0);
  }
  const rows = [...bySig.values()].sort((a, b) =>
    a.lastSeen - b.lastSeen ||
    b.counts[a.lastSeen] - a.counts[b.lastSeen] ||
    b.total - a.total ||
    a.signature.localeCompare(b.signature));
  const totals = runsDesc.map((_, col) =>
    rows.reduce((sum, r) => sum + r.counts[col], 0));
  return { columns: runsDesc, rows, totals };
}

function firstLine(s) {
  return String(s || "").split("\n")[0].trim();
}

// Anchor id for a failure signature on the report page (first occurrence).
function sigAnchor(sig) {
  return "sig-" + String(sig || "").replace(/^sha256:/, "");
}

function renderEDT(edt) {
  const el = $("edt");
  // The table always renders (headers + totals), even with no
  // failures: an empty-looking dashboard must still prove the
  // reporting pipeline is alive. The canary row normally fills it.
  const maxCount = Math.max(...edt.rows.flatMap((r) => r.counts), 1);
  const head = edt.columns.map((r) => {
    // Header shows just the build number and pass rate so columns
    // stay narrow; it links to that run's row in the Allure
    // reports table on this page. Tooltip keeps run_id + time.
    const label = r.run_number ? `${r.run_number}` : r.timestamp.slice(5, 16).replace("T", " ");
    const href = r.allure_key
      ? `#allure-run-${r.run_id}`
      : `report.html?run=${encodeURIComponent(r.run_id)}`;
    return `<th class="edt-col" title="${escapeHtml(r.run_id)} · ${escapeHtml(r.timestamp)}">` +
      `<a href="${href}">${escapeHtml(label)}` +
      `<span class="edt-sha">${r.pass_rate}%</span></a></th>`;
  }).join("");
  const body = edt.rows.map((r, idx) => {
    const cells = r.counts.map((n, i) => {
      if (!n) return `<td class="edt-cell zero">·</td>`;
      const alpha = (0.12 + 0.5 * (n / maxCount)).toFixed(2);
      const badge = r.newFlags[i] ? ` <span class="badge">new</span>` : "";
      const href = `report.html?run=${encodeURIComponent(edt.columns[i].run_id)}` +
        `&status=errors#${sigAnchor(r.signature)}`;
      return `<td class="edt-cell" style="background:rgba(207,34,46,${alpha})">` +
        `<a href="${href}">${n}</a>${badge}</td>`;
    }).join("");
    const sub = `${r.tests.size} test${r.tests.size === 1 ? "" : "s"} · ${[...r.configs].sort().join(", ")}`;
    const canaryBadge = r.canary ? ` <span class="badge canary">canary</span>` : "";
    return `<tr><td class="edt-num">${idx + 1}</td><th class="edt-rowhead" title="${escapeHtml(r.message)}">` +
      `<span class="edt-msg">${escapeHtml(firstLine(r.message) || "(no message)")}</span>${canaryBadge}` +
      `<span class="edt-sub">${escapeHtml(sub)}</span></th>` +
      `<td class="edt-total">${r.total}</td>${cells}</tr>`;
  }).join("");
  const emptyRow = edt.rows.length ? "" :
    `<tr><td class="edt-num">–</td><th class="edt-rowhead"><span class="edt-msg">No failures in the last ${edt.columns.length} run(s)</span></th>` +
    `<td class="edt-total">0</td>` +
    edt.columns.map(() => `<td class="edt-cell zero">·</td>`).join("") + `</tr>`;
  const foot = edt.totals.map((n) => `<td class="edt-cell edt-foot">${n || "·"}</td>`).join("");
  // Totals sit top and left, with the newest data: the per-failure
  // Total column follows the row header, and the per-run totals row
  // sits directly under the column headings.
  el.innerHTML =
    `<table class="edt"><thead><tr><th class="edt-num">#</th><th class="edt-rowhead">Failure</th>` +
    `<th class="edt-col">Total</th>${head}</tr>` +
    `<tr class="edt-totals"><td class="edt-num"></td><th class="edt-rowhead">All failures</th>` +
    `<td class="edt-total">${edt.totals.reduce((a, b) => a + b, 0)}</td>${foot}</tr></thead>` +
    `<tbody>${body}${emptyRow}</tbody></table>`;
}

async function fetchFailures(run) {
  const res = await fetch(`api/${run.results_key}`);
  if (!res.ok) return { ...run, failures: [] };
  const text = await res.text();
  const failures = [];
  for (const line of text.split("\n")) {
    if (!line.trim()) continue;
    const d = JSON.parse(line);
    if (d.status === "failed" || d.status === "broken") failures.push(d);
  }
  return { ...run, failures };
}

// ---- Live run progress -------------------------------------------------
// The workflow publishes progress objects to R2 while a run is in flight;
// /api/progress.json combines them. buildProgressView is pure (payload +
// now -> view model) so it can be unit-tested; renderProgress paints it.

const STAGE_LABELS = {
  starting: "starting",
  generating: "generating site",
  mirroring: "mirroring site",
  unit: "unit suite",
  "site-pages": "site-pages suite",
  "smoke-counts": "smoke-counts suite",
  aggregating: "aggregating report",
  publishing: "publishing results",
  deploying: "deploying dashboard",
  done: "done",
  failed: "failed",
  waiting: "waiting",
};
const STALE_SECONDS = 180;

function fmtElapsed(seconds) {
  seconds = Math.max(0, Math.floor(seconds));
  const m = Math.floor(seconds / 60), s = seconds % 60;
  if (m < 60) return `${m}:${String(s).padStart(2, "0")}`;
  return `${Math.floor(m / 60)}:${String(m % 60).padStart(2, "0")}:${String(s).padStart(2, "0")}`;
}

function buildProgressView(payload, nowMs) {
  if (!payload || !payload.current) return { show: false };
  const cur = payload.current;
  const jobs = payload.jobs || {};
  const startedMs = Date.parse(cur.started_at || "");
  const finishedMs = Date.parse(cur.finished_at || "");
  if (cur.state === "done") return { show: false };
  if (cur.state === "failed" && finishedMs && nowMs - finishedMs > 30 * 60 * 1000) {
    return { show: false };
  }
  const rows = [];
  const addRow = (name, job) => {
    const j = job || { stage: "waiting" };
    const updatedMs = Date.parse(j.updated_at || "");
    const stale = cur.state === "running" && j.stage !== "done" && j.stage !== "failed" &&
      updatedMs && nowMs - updatedMs > STALE_SECONDS * 1000;
    let pct = null;
    if (j.stage === "done") pct = 100;
    else if (j.tests_total > 0) pct = Math.min(100, Math.round(100 * j.tests_done / j.tests_total));
    else if (j.stage_total > 1) pct = Math.round(100 * (j.stage_index || 0) / (j.stage_total - 1));
    rows.push({
      name,
      stage: j.stage || "waiting",
      label: STAGE_LABELS[j.stage] || j.stage || "waiting",
      pct,
      tests_done: j.tests_done || 0,
      tests_total: j.tests_total || 0,
      passed: j.passed || 0,
      failed: j.failed || 0,
      message: j.message || "",
      stale,
      staleSeconds: stale ? Math.floor((nowMs - updatedMs) / 1000) : 0,
    });
  };
  addRow("prepare", jobs.prepare);
  for (const cfg of cur.configs || []) addRow(cfg, jobs[cfg]);
  addRow("report", jobs.report);
  const legs = rows.filter((r) => (cur.configs || []).includes(r.name));
  const testsDone = legs.reduce((a, r) => a + r.tests_done, 0);
  const testsTotal = legs.reduce((a, r) => a + r.tests_total, 0);
  const legsDone = legs.filter((r) => r.stage === "done").length;
  return {
    show: true,
    state: cur.state,
    run_id: cur.run_id,
    sut_sha: (cur.sut_sha || "").slice(0, 7),
    github_run_url: cur.github_run_url || "",
    changed_areas: cur.changed_areas || [],
    elapsedSeconds: startedMs ? (nowMs - startedMs) / 1000 : 0,
    rows,
    testsDone,
    testsTotal,
    legsDone,
    legsTotal: legs.length,
    overallPct: testsTotal > 0 ? Math.min(100, Math.round(100 * testsDone / testsTotal)) : null,
  };
}

function renderProgress(view) {
  const el = $("progress-card");
  if (!el) return;
  if (!view.show) {
    el.innerHTML = "";
    return;
  }
  const failedBanner = view.state === "failed"
    ? `<p class="progress-failed">This run failed before publishing results — see the GitHub run for details.</p>` : "";
  const rows = view.rows.map((r) => {
    const bar = r.pct === null ? "" :
      `<div class="pbar${r.stage === "done" ? " green" : ""}"><div style="width:${r.pct}%"></div></div>`;
    const spin = (r.stage !== "done" && r.stage !== "failed" && r.stage !== "waiting" && view.state === "running")
      ? `<span class="spin"></span>` : "";
    const check = r.stage === "done" ? `<span class="done">✓ </span>` :
      r.stage === "failed" ? `<span class="failed-mark">✗ </span>` : "";
    const counts = r.tests_total > 0
      ? `${r.tests_done} / ${r.tests_total} tests${r.failed ? ` · ${r.failed} failed` : ""}`
      : (r.stage === "done" && r.message ? escapeHtml(r.message) : "—");
    const stale = r.stale
      ? `<div class="stale">no updates for ${fmtElapsed(r.staleSeconds)} — check the GitHub run</div>` : "";
    const msg = r.stage === "failed" && r.message
      ? `<div class="stale">${escapeHtml(r.message)}</div>` : "";
    return `<div class="pjob"><div class="pname">${escapeHtml(r.name)}</div>` +
      `<div><div class="pstage">${spin}${check}${escapeHtml(r.label)}</div>${bar}${stale}${msg}</div>` +
      `<div class="pcounts">${counts}</div></div>`;
  }).join("");
  el.innerHTML =
    `<div class="pcard"><h2><span>Run in progress — <code>${escapeHtml(view.run_id)}</code></span>` +
    `<span class="live">● Live</span></h2>` +
    `<div class="muted">Elapsed <strong>${fmtElapsed(view.elapsedSeconds)}</strong> · SUT at ` +
    `<code>${escapeHtml(view.sut_sha)}</code>` +
    (view.changed_areas.length ? ` · areas: ${escapeHtml(view.changed_areas.join(", "))}` : "") +
    (view.github_run_url ? ` · <a href="${escapeHtml(view.github_run_url)}">View on GitHub ↗</a>` : "") +
    `</div>` +
    (view.overallPct !== null
      ? `<div class="pbar big"><div style="width:${view.overallPct}%"></div></div>` +
        `<div class="small">${view.testsDone} of ${view.testsTotal} tests · ${view.legsDone} of ${view.legsTotal} configurations finished</div>`
      : "") +
    failedBanner + rows + `</div>`;
}

let progressTimer = null;
let progressWasActive = false;

async function pollProgress() {
  let payload = null;
  try {
    const res = await fetch("api/progress.json");
    if (res.ok) payload = await res.json();
  } catch { /* progress is best-effort */ }
  const view = buildProgressView(payload, Date.now());
  renderProgress(view);
  runActive = !!(view.show && view.state === "running");
  renderRunTimes();
  if (view.show && view.state === "running") {
    progressWasActive = true;
    if (!progressTimer) progressTimer = setInterval(pollProgress, 10000);
  } else {
    if (progressTimer) { clearInterval(progressTimer); progressTimer = null; }
    if (progressWasActive) {
      progressWasActive = false;
      load();  // run finished: refresh KPIs/EDT with the new results
    }
  }
}

// Allure report links: full single-file reports live in R2 long-term
// (allure/<run_id>.html.gz, served at /allure/<run_id>.html); the
// manifest carries each run's Allure summary for trend display.
function buildAllureList(runsDesc) {
  return runsDesc.filter((r) => r.allure_key).map((r) => ({
    run_id: r.run_id,
    run_number: r.run_number ?? null,
    timestamp: r.timestamp,
    href: `allure/${encodeURIComponent(r.run_id)}.html`,
    report_href: `report.html?run=${encodeURIComponent(r.run_id)}`,
    duration_s: r.allure ? Math.round((r.allure.duration_ms || 0) / 1000) : null,
    total: r.allure ? r.allure.total : null,
    failed: r.allure ? (r.allure.failed + r.allure.broken) : null,
  }));
}

function renderAllureList(items) {
  const el = $("allure-list");
  if (!el) return;
  if (!items.length) {
    el.innerHTML = `<p class="muted">No Allure reports stored yet.</p>`;
    return;
  }
  el.innerHTML = `<table class="edt allure"><thead><tr><th class="edt-col edt-build">Build</th>` +
    `<th class="edt-rowhead">Run</th>` +
    `<th class="edt-col">Allure tests</th><th class="edt-col">Failed</th>` +
    `<th class="edt-col">Duration</th><th class="edt-col">Allure report</th>` +
    `<th class="edt-col">Full report</th></tr></thead><tbody>` +
    items.map((i) => `<tr id="allure-run-${escapeHtml(i.run_id)}"><td class="edt-cell edt-build">${i.run_number ?? "—"}</td>` +
      `<th class="edt-rowhead">${escapeHtml(i.timestamp.replace("T", " ").replace("Z", ""))}` +
      `<span class="edt-sub">${escapeHtml(i.run_id)}</span></th>` +
      `<td class="edt-cell">${i.total ?? "—"}</td>` +
      `<td class="edt-cell">${i.failed ?? "—"}</td>` +
      `<td class="edt-cell">${i.duration_s !== null ? i.duration_s + "s" : "—"}</td>` +
      `<td class="edt-cell"><a href="${i.href}">Open ↗</a></td>` +
      `<td class="edt-cell"><a href="${i.report_href}">Open ↗</a></td></tr>`).join("") +
    `</tbody></table>`;
}

// Duration trend over ALL runs from the manifest's Allure summaries.
// Unlike Allure's native trend charts (which keep a bounded history
// window), manifest data is never pruned, so this covers every run.
function buildDurationTrend(runs) {
  const withDuration = runs.filter((r) => r.allure && r.allure.duration_ms);
  const max = Math.max(...withDuration.map((r) => r.allure.duration_ms), 1);
  return withDuration.map((r) => ({
    run_id: r.run_id,
    seconds: Math.round(r.allure.duration_ms / 1000),
    height_pct: Math.max(4, Math.round(100 * r.allure.duration_ms / max)),
  }));
}

function renderDurationTrend(items) {
  const el = $("duration-trend");
  if (!el) return;
  el.innerHTML = items.length
    ? items.map((i) =>
      `<div style="height:${i.height_pct}%" title="${escapeHtml(i.run_id)}: ${i.seconds}s"></div>`).join("")
    : `<p class="muted">No duration data yet.</p>`;
}

// --- Run times box: relative last/next run times -------------------
// Daily schedule: 06:17 UTC (see .github/workflows/daily-regression.yml).
const SCHEDULE_UTC = { hour: 6, minute: 17 };

function fmtRelative(diffMs) {
  const past = diffMs >= 0;
  const mins = Math.round(Math.abs(diffMs) / 60000);
  let text;
  if (Math.abs(diffMs) < 60000) text = "less than a minute";
  else if (mins < 60) text = `${mins} minute${mins === 1 ? "" : "s"}`;
  else if (mins < 60 * 24) {
    const h = Math.round(mins / 60);
    text = `${h} hour${h === 1 ? "" : "s"}`;
  } else {
    const d = Math.round(mins / (60 * 24));
    text = `${d} day${d === 1 ? "" : "s"}`;
  }
  return past ? `${text} ago` : `in ${text}`;
}

function nextScheduledRun(nowMs) {
  const now = new Date(nowMs);
  const next = Date.UTC(now.getUTCFullYear(), now.getUTCMonth(), now.getUTCDate(),
    SCHEDULE_UTC.hour, SCHEDULE_UTC.minute);
  return next > nowMs ? next : next + 24 * 3600 * 1000;
}

function buildRunTimes(latest, nowMs, running) {
  if (!latest) return null;
  const lastMs = Date.parse(latest.timestamp);
  const build = latest.run_number ? `Build ${latest.run_number}` : latest.run_id;
  return {
    last: fmtRelative(nowMs - lastMs),
    lastSub: `${build} · ${latest.pass_rate}% pass`,
    next: running ? "Running now" : fmtRelative(nowMs - nextScheduledRun(nowMs)),
    nextSub: running ? "a run is in progress" : "06:17 UTC daily",
  };
}

let latestRun = null;
let runActive = false;

function renderRunTimes() {
  const view = buildRunTimes(latestRun, Date.now(), runActive);
  if (!view) return;
  $("rt-last").textContent = view.last;
  $("rt-last-sub").textContent = view.lastSub;
  $("rt-next").textContent = view.next;
  $("rt-next-sub").textContent = view.nextSub;
}

async function load() {
  const res = await fetch("api/manifest.json");
  if (!res.ok) {
    $("run-meta").textContent = "No daily runs yet — the first report will appear here after the first scheduled run.";
    $("edt").innerHTML = "";
    return;
  }
  const manifest = await res.json();
  const runs = manifest.runs;
  if (!runs.length) return;
  const latest = runs[runs.length - 1];
  latestRun = latest;
  renderRunTimes();
  $("run-meta").innerHTML =
    `Latest run <code>${escapeHtml(latest.run_id)}</code> · ${escapeHtml(latest.sut)} at ` +
    `<code>${escapeHtml(latest.sut_sha.slice(0, 7))}</code> · ${escapeHtml(latest.timestamp)} · ` +
    (latest.compare_url ? `<a href="${escapeHtml(latest.compare_url)}">changes since previous run</a> · ` : "") +
    `areas: ${escapeHtml(latest.changed_areas.join(", ") || "none")}` +
    (latest.canary_failed ? ` · ${latest.canary_failed} reporting canar${latest.canary_failed === 1 ? "y" : "ies"} (intentional)` : "") +
    "";
  const allurePill = $("allure-pill");
  if (latest.allure_key) {
    allurePill.href = `allure/${encodeURIComponent(latest.run_id)}.html`;
    allurePill.hidden = false;
  }
  const t = latest.totals;
  $("kpi-total").textContent = t.passed + t.failed + t.broken + t.skipped;
  $("kpi-passed").textContent = t.passed;
  $("kpi-failed").textContent = t.failed + t.broken;
  $("kpi-new").textContent = latest.new_failures;
  $("kpi-rate").textContent = `${latest.pass_rate}%`;
  $("trend").innerHTML = runs.map((r) =>
    `<div class="${r.pass_rate < 95 ? "low" : ""}" style="height:${Math.max(4, r.pass_rate)}%" title="${escapeHtml(r.run_id)}: ${r.pass_rate}%"></div>`).join("");
  renderDurationTrend(buildDurationTrend(runs));
  const lastTen = [...runs].reverse().slice(0, EDT_RUNS);
  const withFailures = await Promise.all(lastTen.map(fetchFailures));
  renderEDT(buildEDT(withFailures));
  renderAllureList(buildAllureList(lastTen));
}

load();
pollProgress();
setInterval(renderRunTimes, 60000);
