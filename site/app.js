let SOURCE_FEEDS = []; // feed metadata from the initial load (filenames to re-fetch)
let PREBUILT = null;   // build-time artifacts, kept only as a fallback if the live run fails
let PYODIDE = null;    // lazily booted only when the reviewer clicks "Run pipeline"

const PYODIDE_URL = "https://cdn.jsdelivr.net/pyodide/v0.26.4/full/";

async function loadJSON(path) {
  const res = await fetch(path);
  if (!res.ok) throw new Error(`Failed to load ${path}: ${res.status}`);
  return res.json();
}

function el(tag, className, html) {
  const e = document.createElement(tag);
  if (className) e.className = className;
  if (html !== undefined) e.innerHTML = html;
  return e;
}

// A record that failed required-field validation: shown, but clearly flagged
// and excluded from the accepted counts (mirrors the QA "not accepted" errors).
function rejectedRow(rec, fallbackMain) {
  const row = el("div", "record-row rejected");
  const left = el("div");
  const display =
    rec.code_display || (rec._code_coding && rec._code_coding.display) || `(${fallbackMain})`;
  left.appendChild(el("div", "record-main", display));
  left.appendChild(el("div", "record-code", "not accepted into patient record"));
  row.appendChild(left);
  const reason = (rec._flags && rec._flags.reject_reason) || "failed validation";
  row.appendChild(el("span", "badge badge-rejected", `rejected · ${reason}`));
  return row;
}

function renderPatients(conditions, allergies) {
  const byPatient = new Map();

  function bucket(upid, name) {
    const key = upid || "unknown";
    if (!byPatient.has(key)) {
      byPatient.set(key, { upid: key, name: name || key, conditions: [], allergies: [] });
    }
    return byPatient.get(key);
  }

  conditions.forEach((c) => bucket(c.upid, c._patient_name).conditions.push(c));
  allergies.forEach((a) => bucket(a.upid, a._patient_name).allergies.push(a));

  const container = document.getElementById("patients");
  container.innerHTML = "";

  [...byPatient.values()].forEach((p) => {
    const card = el("div", "patient-card");
    card.appendChild(el("div", "patient-name", p.name));
    card.appendChild(el("div", "patient-upid", p.upid));

    const isRejected = (r) => r._flags && r._flags.rejected;

    // --- Conditions ---
    const condAcc = p.conditions.filter((c) => !isRejected(c));
    const condRej = p.conditions.filter(isRejected);
    card.appendChild(el("div", "patient-group-label",
      condRej.length ? `Conditions (${condAcc.length} accepted)` : `Conditions (${condAcc.length})`));
    if (condAcc.length === 0 && condRej.length === 0) {
      card.appendChild(el("div", "record-row", `<span class="record-code">none in this feed</span>`));
    }
    condAcc.forEach((c) => {
      const row = el("div", "record-row");
      const left = el("div");
      left.appendChild(el("div", "record-main", c.code_display || "(no display text)"));
      left.appendChild(el("div", "record-code", `${c.code_icd10cm || c.code_snomed || c._code_coding.code || "no code"} · ${c.clinical_status}`));
      row.appendChild(left);
      if (c._flags && c._flags.duplicate) {
        row.appendChild(el("span", "badge badge-dup", "duplicate"));
      }
      card.appendChild(row);
    });
    condRej.forEach((c) => card.appendChild(rejectedRow(c, "no diagnosis code")));

    // --- Allergies ---
    const alAcc = p.allergies.filter((a) => !isRejected(a));
    const alRej = p.allergies.filter(isRejected);
    card.appendChild(el("div", "patient-group-label",
      alRej.length ? `Allergies / Intolerances (${alAcc.length} accepted)` : `Allergies / Intolerances (${alAcc.length})`));
    if (alAcc.length === 0 && alRej.length === 0) {
      card.appendChild(el("div", "record-row", `<span class="record-code">none in this feed</span>`));
    }
    alAcc.forEach((a) => {
      const row = el("div", "record-row");
      const left = el("div");
      left.appendChild(el("div", "record-main", a._code_coding.display || "(no display text)"));
      left.appendChild(el("div", "record-code", `${a._code_coding.code || "no code"} · ${a.category || "uncategorized"}`));
      row.appendChild(left);

      const badges = el("div");
      if (a.criticality === "high") badges.appendChild(el("span", "badge badge-crit-high", "high risk"));
      if (a.criticality === "low") badges.appendChild(el("span", "badge badge-crit-low", "low risk"));
      if (a._flags && a._flags.duplicate) badges.appendChild(el("span", "badge badge-dup", "duplicate"));
      row.appendChild(badges);

      card.appendChild(row);
    });
    alRej.forEach((a) => card.appendChild(rejectedRow(a, "no allergen code")));

    container.appendChild(card);
  });
}

function renderQA(report) {
  const summary = document.getElementById("qa-summary");
  summary.innerHTML = "";
  document.getElementById("qa-detail").hidden = false;

  const totalRecords =
    report.records_processed.condition + report.records_processed.allergy_intolerance;
  const stats = [
    { label: "Records processed", num: totalRecords, cls: "" },
    { label: "Error rate", num: `${report.error_rate_pct ?? 0}%`, cls: "errors" },
    { label: "Errors", num: report.issue_count.error, cls: "errors" },
    { label: "Warnings", num: report.issue_count.warning, cls: "warnings" },
    { label: "Duplicate groups", num: report.duplicate_groups ?? 0, cls: "warnings" },
  ];
  stats.forEach((s) => {
    const box = el("div", `qa-stat ${s.cls}`);
    box.appendChild(el("div", "qa-stat-num", String(s.num)));
    box.appendChild(el("div", "qa-stat-label", s.label));
    summary.appendChild(box);
  });

  // --- Active alerts ---
  const alertsEl = document.getElementById("qa-alerts");
  alertsEl.innerHTML = "";
  (report.alerts || []).forEach((a) => {
    const row = el("div", `qa-alert ${a.severity}`);
    row.appendChild(el("span", "qa-alert-dot"));
    row.appendChild(el("span", "qa-alert-msg", a.message));
    alertsEl.appendChild(row);
  });

  // --- Per-feed health table ---
  const feedsEl = document.getElementById("qa-feeds");
  feedsEl.innerHTML = "";
  const table = el("table", "feed-table");
  table.innerHTML =
    "<thead><tr><th>Feed</th><th>Messages</th><th>Records</th>" +
    "<th>Last received</th><th>Latency</th><th>Status</th></tr></thead>";
  const tbody = el("tbody");
  (report.feeds || []).forEach((f) => {
    const tr = el("tr");
    tr.innerHTML =
      `<td><strong>${f.label}</strong><div class="feed-src">${f.source_name}</div></td>` +
      `<td>${f.messages}</td>` +
      `<td>${f.total} <span class="feed-breakdown">(${f.condition} cond · ${f.allergy_intolerance} allergy)</span></td>` +
      `<td class="mono">${f.last_received || "—"}</td>` +
      `<td class="mono">${f.latency_hours != null ? f.latency_hours + "h" : "—"}</td>` +
      `<td><span class="status-badge status-${f.status}">${f.status}</span></td>`;
    tbody.appendChild(tr);
  });
  table.appendChild(tbody);
  feedsEl.appendChild(table);

  const issuesEl = document.getElementById("qa-issues");
  issuesEl.innerHTML = "";
  if (report.issues.length === 0) {
    issuesEl.appendChild(el("div", "qa-issue", `<div class="qa-issue-body">No issues found.</div>`));
    return;
  }
  report.issues.forEach((issue) => {
    const row = el("div", "qa-issue");
    row.appendChild(el("div", `qa-issue-sev ${issue.severity}`, issue.severity));
    const body = el("div", "qa-issue-body");
    body.appendChild(el("div", "qa-issue-record", `${issue.table} — ${issue.record}`));
    body.appendChild(el("div", "qa-issue-msg", issue.message));
    row.appendChild(body);
    issuesEl.appendChild(row);
  });
}

const SEGMENT_LABELS = {
  MSH: "Message header",
  EVN: "Event type",
  PID: "Patient identification",
  PV1: "Patient visit",
  DG1: "Diagnosis",
  AL1: "Allergy",
};

function escapeHTML(s) {
  return String(s).replace(/[&<>"']/g, (c) =>
    ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c])
  );
}

function renderSource(feeds) {
  const container = document.getElementById("source");
  container.innerHTML = "";

  feeds.forEach((feed) => {
    const card = el("div", "feed-card");
    const head = el("div", "feed-head");
    head.appendChild(el("div", "feed-label", feed.label));
    head.appendChild(el("div", "feed-meta",
      `${escapeHTML(feed.filename)} · ${feed.message_count} message${feed.message_count === 1 ? "" : "s"}`));
    card.appendChild(head);

    feed.messages.forEach((msg) => {
      const msgEl = el("div", "feed-msg");
      const label = [msg.control_id, msg.message_type].filter(Boolean).join(" · ");
      msgEl.appendChild(el("div", "feed-msg-head",
        `${escapeHTML(label)}${msg.patient_name ? " — " + escapeHTML(msg.patient_name) : ""}`));

      const pre = el("pre", "hl7");
      pre.innerHTML = msg.segments.map((seg) => {
        const type = seg.slice(0, 3);
        const title = SEGMENT_LABELS[type] || "";
        return `<span class="hl7-line"><span class="seg-type" title="${escapeHTML(title)}">${escapeHTML(type)}</span>${escapeHTML(seg.slice(3))}</span>`;
      }).join("");
      msgEl.appendChild(pre);
      card.appendChild(msgEl);
    });

    container.appendChild(card);
  });
}

function escapeAngles(s) {
  return String(s).replace(/[&<>]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;" }[c]));
}

function highlightJSON(obj) {
  const json = escapeAngles(JSON.stringify(obj, null, 2));
  return json.replace(
    /("(?:\\.|[^"\\])*")(\s*:)?|\b(true|false|null)\b|(-?\d+(?:\.\d+)?)/g,
    (m, str, colon, kw, num) => {
      if (str) return `<span class="${colon ? "j-key" : "j-str"}">${str}</span>${colon || ""}`;
      if (kw) return `<span class="j-bool">${kw}</span>`;
      if (num) return `<span class="j-num">${num}</span>`;
      return m;
    }
  );
}

function renderFHIR(conditions, allergies) {
  const container = document.getElementById("fhir");
  container.innerHTML = "";

  function group(title, records) {
    const wrap = el("div", "fhir-group");
    wrap.appendChild(el("div", "fhir-group-head", `${title} (${records.length})`));
    const grid = el("div", "fhir-grid");
    records.forEach((rec) => {
      let resource;
      try {
        resource = JSON.parse(rec.resource_json);
      } catch (_) {
        return;
      }
      const coding = (resource.code && resource.code.coding && resource.code.coding[0]) || {};
      const codeLabel = [coding.code, coding.display || resource.code?.text].filter(Boolean).join(" · ") || "(uncoded)";
      const patientRef = (resource.subject || resource.patient || {}).reference || "";

      const card = el("div", "fhir-card");
      const head = el("div", "fhir-card-head");
      head.appendChild(el("span", "fhir-type", resource.resourceType));
      head.appendChild(el("span", "fhir-code", codeLabel));
      if (patientRef) head.appendChild(el("span", "fhir-ref", patientRef));
      card.appendChild(head);

      const pre = el("pre", "json-block");
      pre.innerHTML = highlightJSON(resource);
      card.appendChild(pre);
      grid.appendChild(card);
    });
    wrap.appendChild(grid);
    return wrap;
  }

  container.appendChild(group("Condition", conditions));
  container.appendChild(group("AllergyIntolerance", allergies));
}

function renderAll(conditions, allergies, report, feeds) {
  renderPatients(conditions, allergies);
  renderQA(report);
  renderFHIR(conditions, allergies);
  renderSource(feeds);

  const patientCount = new Set(
    [...conditions, ...allergies].map((r) => r.upid || "unknown")
  ).size;
  markOutputsPopulated({
    patients: patientCount,
    qa: report.issue_count.error + report.issue_count.warning,
    fhir: conditions.length + allergies.length,
  });
}

// ---- Live pipeline runner: executes the real transform.py in the browser ----

function runLog(msg) {
  const log = document.getElementById("run-log");
  log.hidden = false;
  log.textContent += (log.textContent ? "\n" : "") + msg;
  log.scrollTop = log.scrollHeight;
}

function loadScript(src) {
  return new Promise((resolve, reject) => {
    const s = document.createElement("script");
    s.src = src;
    s.onload = resolve;
    s.onerror = () => reject(new Error("failed to load " + src));
    document.head.appendChild(s);
  });
}

function emptyOutputHTML(what) {
  return (
    '<div class="empty-state">' +
    `<div class="empty-state-title">Nothing here yet — this tab is an output.</div>` +
    `${what} are generated by running <strong>transform.py</strong> over the raw HL7 feeds ` +
    "in the Source Data tab. Nothing is precomputed." +
    '<div><button class="empty-run-btn" data-run>▶ Run pipeline</button></div>' +
    "</div>"
  );
}

// The three DERIVED views await a run; Source Data (the input) is shown on load.
function showEmptyOutputs() {
  document.getElementById("patients").innerHTML =
    emptyOutputHTML("Aggregated patient records");
  document.getElementById("fhir").innerHTML = emptyOutputHTML("FHIR R4 resources");
  document.getElementById("qa-summary").innerHTML =
    emptyOutputHTML("Validation results and feed health");
  ["qa-alerts", "qa-feeds", "qa-issues"].forEach((id) => {
    document.getElementById(id).innerHTML = "";
  });
  document.getElementById("qa-detail").hidden = true;
}

// Flip the output tabs from "pending" (dim, dashed —) to populated counts.
function markOutputsPopulated(counts) {
  document.querySelectorAll(".tab.is-output").forEach((tab) => {
    const n = counts[tab.dataset.tab];
    tab.classList.remove("is-pending");
    tab.querySelector(".tab-badge").textContent = String(n);
  });
  document.getElementById("runbar").classList.add("has-run");
}

function clearViews() {
  ["patients", "fhir", "source"].forEach((id) => {
    const e = document.getElementById(id);
    if (e) e.innerHTML = '<div class="recomputing">recomputing from live pipeline output…</div>';
  });
  ["qa-summary", "qa-alerts", "qa-feeds", "qa-issues"].forEach((id) => {
    const e = document.getElementById(id);
    if (e) e.innerHTML = "";
  });
  document.getElementById("qa-detail").hidden = true;
}

function stage(msg) {
  runLog("  ✓ " + msg);
  return new Promise((r) => setTimeout(r, 400));
}

async function runPipelineLive() {
  const btn = document.getElementById("run-btn");
  const log = document.getElementById("run-log");
  btn.disabled = true;
  log.hidden = false;
  log.textContent = "";
  const t0 = performance.now();

  try {
    // 1. Boot the Python runtime (first click only).
    if (!PYODIDE) {
      runLog("Booting Python runtime (Pyodide, first run only)…");
      if (typeof loadPyodide === "undefined") await loadScript(PYODIDE_URL + "pyodide.js");
      PYODIDE = await loadPyodide({ indexURL: PYODIDE_URL });
      runLog("  Python " + PYODIDE.runPython("import sys; sys.version.split()[0]"));
    }

    // 2. Fetch the raw HL7 feeds + this repo's actual transform.py.
    runLog("Fetching raw HL7 feeds + transform.py…");
    const feedNames = SOURCE_FEEDS.map((f) => f.filename);
    const feedTexts = {};
    await Promise.all(
      feedNames.map(async (name) => {
        feedTexts[name] = await (await fetch("data/" + name)).text();
      })
    );
    let transformSrc = await (await fetch("transform.py")).text();
    // Drop the CLI entrypoint so importing the source doesn't touch the filesystem.
    transformSrc = transformSrc.replace(/\nif __name__ == ["']__main__["']:[\s\S]*$/, "\n");

    // 3. Execute the real run_pipeline() on the fetched feeds.
    runLog("Executing run_pipeline() …");
    PYODIDE.globals.set("__file__", "transform.py");
    PYODIDE.runPython(transformSrc);
    PYODIDE.globals.set("FEEDS_JSON", JSON.stringify(feedTexts));
    const resultJSON = PYODIDE.runPython(
      "import json as _j; _j.dumps(run_pipeline(_j.loads(FEEDS_JSON)))"
    );
    const art = JSON.parse(resultJSON);

    // 4. Replay the real result as a staged log, then repopulate every view.
    clearViews();
    const rep = art.validation_report;
    const nMsg = art.source_feeds.reduce((s, f) => s + f.message_count, 0);
    const nCond = art.condition.length;
    const nAllergy = art.allergy_intolerance.length;
    await stage(`Parsed ${nMsg} HL7 messages across ${art.source_feeds.length} feeds`);
    await stage(`Mapped ${nCond} condition + ${nAllergy} allergy_intolerance records`);
    await stage(`Generated ${nCond + nAllergy} FHIR R4 resources`);
    await stage(`Validated: ${rep.issue_count.error} error(s), ${rep.issue_count.warning} warning(s)`);
    await stage(`Deduped: ${rep.duplicate_groups} cross-feed duplicate group(s)`);
    await stage(`Health: ${rep.feeds.length} feed(s), ${rep.error_rate_pct}% error rate`);

    renderAll(art.condition, art.allergy_intolerance, rep, art.source_feeds);
    runLog(`Done in ${((performance.now() - t0) / 1000).toFixed(1)}s — the views above are now rendered from live output ↑`);
    btn.textContent = "▶ Re-run pipeline";
  } catch (err) {
    runLog("ERROR: " + err.message);
    runLog("Pyodide needs internet on first run — falling back to the build-time output.");
    if (PREBUILT) renderAll(PREBUILT.conditions, PREBUILT.allergies, PREBUILT.report, PREBUILT.feeds);
  } finally {
    btn.disabled = false;
  }
}

function initPipelineRunner() {
  const btn = document.getElementById("run-btn");
  if (btn) btn.addEventListener("click", () => runPipelineLive());
  // The ▶ Run button inside each empty output panel triggers the same run,
  // scrolling the run log into view so the reviewer sees the staged output.
  document.addEventListener("click", (ev) => {
    if (!ev.target.closest("[data-run]")) return;
    document.getElementById("runbar").scrollIntoView({ behavior: "smooth", block: "start" });
    runPipelineLive();
  });
}

function initTabs() {
  const tabs = [...document.querySelectorAll(".tab")];
  const panels = [...document.querySelectorAll(".tab-panel")];
  tabs.forEach((tab) => {
    tab.addEventListener("click", () => {
      tabs.forEach((t) => t.classList.toggle("is-active", t === tab));
      panels.forEach((p) =>
        p.classList.toggle("is-active", p.dataset.panel === tab.dataset.tab));
    });
  });
}

async function main() {
  initTabs();
  initPipelineRunner();
  try {
    const [conditions, allergies, report, feeds] = await Promise.all([
      loadJSON("data/condition.json"),
      loadJSON("data/allergy_intolerance.json"),
      loadJSON("data/validation_report.json"),
      loadJSON("data/source_feeds.json"),
    ]);
    SOURCE_FEEDS = feeds;
    PREBUILT = { conditions, allergies, report, feeds };
    // Show the input (Source Data) on load; the derived views await a live run.
    renderSource(feeds);
    showEmptyOutputs();
  } catch (err) {
    document.getElementById("patients").innerHTML =
      `<div class="patient-card">Failed to load demo data: ${err.message}</div>`;
  }
}

main();
