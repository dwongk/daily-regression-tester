"use strict";
const $ = (id) => document.getElementById(id);
let manifest = { runs: [] };
let docs = [];

function escapeHtml(s) {
  return String(s ?? "").replace(/[&<>"']/g, (c) =>
    ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}

async function loadManifest() {
  const res = await fetch("api/manifest.json");
  if (!res.ok) {
    $("run-meta").textContent = "No daily runs yet — the first report will appear here after the first scheduled run.";
    return;
  }
  manifest = await res.json();
  const runs = [...manifest.runs].reverse();
  $("f-run").innerHTML = runs.map((r) =>
    `<option value="${escapeHtml(r.run_id)}">${escapeHtml(r.run_id)} (${r.pass_rate}%)</option>`).join("");
  const params = new URLSearchParams(location.search);
  const wanted = params.get("run");
  const initial = runs.some((r) => r.run_id === wanted) ? wanted : runs[0].run_id;
  $("f-run").value = initial;
  const status = params.get("status");
  if (status && [...$("f-status").options].some((o) => o.value === status)) {
    $("f-status").value = status;
  }
  await loadRun(initial);
}

async function loadRun(runId) {
  const run = manifest.runs.find((r) => r.run_id === runId);
  const res = await fetch(`api/${run.results_key}`);
  const text = await res.text();
  docs = text.split("\n").filter(Boolean).map((line) => JSON.parse(line));
  $("run-meta").innerHTML =
    `${escapeHtml(run.sut)} at <code>${escapeHtml(run.sut_sha.slice(0, 7))}</code> · ${escapeHtml(run.timestamp)} · ` +
    (run.compare_url ? `<a href="${escapeHtml(run.compare_url)}">changes since previous run</a> · ` : "") +
    `areas: ${escapeHtml(run.changed_areas.join(", ") || "none")}`;
  const configs = [...new Set(docs.map((d) => d.config))].sort();
  $("f-config").innerHTML = `<option value="">All</option>` + configs.map((c) => `<option>${escapeHtml(c)}</option>`).join("");
  $("f-area").innerHTML = `<option value="">All</option>` + run.changed_areas.map((a) => `<option>${escapeHtml(a)}</option>`).join("");
  render();
  applyAnchor();
}

function filtered() {
  const cfg = $("f-config").value, status = $("f-status").value,
        area = $("f-area").value, q = $("f-search").value.toLowerCase();
  const statusOk = (d) => !status ||
    (status === "new" ? d.is_new_failure :
     status === "errors" ? (d.status === "failed" || d.status === "broken") :
     d.status === status);
  return docs.filter((d) =>
    (!cfg || d.config === cfg) &&
    statusOk(d) &&
    (!area || (d.changed_areas || []).includes(area)) &&
    (!q || `${d.test_id} ${d.book} ${d.category} ${d.failure_message}`.toLowerCase().includes(q)));
}

// Anchor id for a failure signature (matches sigAnchor in app.js).
function sigAnchor(sig) {
  return "sig-" + String(sig || "").replace(/^sha256:/, "");
}

function render() {
  const rows = filtered();
  const count = (s) => docs.filter((d) => d.status === s).length;
  $("kpi-total").textContent = docs.length;
  $("kpi-passed").textContent = count("passed");
  $("kpi-failed").textContent = count("failed") + count("broken");
  $("kpi-new").textContent = docs.filter((d) => d.is_new_failure).length;
  const executed = count("passed") + count("failed") + count("broken");
  $("kpi-rate").textContent = executed ? `${(100 * count("passed") / executed).toFixed(1)}%` : "–";
  $("showing").textContent = `Showing ${rows.length} of ${docs.length} tests`;
  // Render every matching row — no cap. (The previous landing-page table
  // silently truncated at 500 rows; this page is the full report.)
  // The first row carrying each failure signature gets that signature's
  // anchor id, so EDT count links land on the first occurrence.
  const anchored = new Set();
  $("rows").innerHTML = rows.map((d) => {
    let idAttr = "";
    if ((d.status === "failed" || d.status === "broken") && d.failure_signature &&
        !anchored.has(d.failure_signature)) {
      anchored.add(d.failure_signature);
      idAttr = ` id="${sigAnchor(d.failure_signature)}"`;
    }
    return `<tr class="${escapeHtml(d.status)}"${idAttr}>
    <td>${escapeHtml(d.status)}${d.is_new_failure ? ' <span class="badge">new</span>' : ""}</td>
    <td>${escapeHtml(d.config)}</td><td>${escapeHtml(d.suite)}</td><td><code>${escapeHtml(d.test_id)}</code></td>
    <td>${escapeHtml(d.book || "")}</td><td>${escapeHtml(d.category || "")}</td><td>${escapeHtml(d.view || "")}</td>
    <td>${d.duration_ms}</td><td title="${escapeHtml(d.failure_message || "")}">${escapeHtml((d.failure_message || "").split("\n")[0].slice(0, 160))}</td></tr>`;
  }).join("");
}

function applyAnchor() {
  const hash = location.hash || "";
  if (!hash.startsWith("#sig-")) return;
  const el = document.getElementById(hash.slice(1));
  if (!el) return;
  el.className += " highlight";
  if (el.scrollIntoView) el.scrollIntoView({ block: "center" });
}

for (const id of ["f-config", "f-status", "f-area"]) $(id).addEventListener("change", render);
$("f-search").addEventListener("input", render);
$("f-run").addEventListener("change", (e) => loadRun(e.target.value));
loadManifest();
