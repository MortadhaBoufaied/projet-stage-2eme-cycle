"use strict";
(() => {
  const { $, $$, h, clear, api, fmt, badge, table, toast, errorText, dropzone } = App;
  const HINTS = {
    payment_risk: "Invoice history with a late-payment outcome (e.g. is_late, or clear_date with due_in_date). Customer-history features are built automatically without leakage.",
    forecast: "Revenue, cash-flow or demand history: a date column, optional series identifiers (store, product, business unit) and a numeric target. Daily, weekly or monthly data. Past values, calendar and the inputs you mark as known in advance become the model's features.",
  };
  const KEY_METRICS = {
    payment_risk: ["PR-AUC", "ROC-AUC", "Brier", "Baseline PR-AUC", "F1", "Recall", "Precision"],
    forecast: ["WAPE", "Naive WAPE", "Skill vs naive", "Bias", "One-step WAPE", "RMSE", "R2"],
  };
  const state = { task: "payment_risk", upload: null, job: null, selected: 0, algorithms: {}, meanings: {} };

  function goto(step) {
    $$(".step").forEach((s) => s.classList.toggle("hidden", Number(s.dataset.step) !== step));
    $$("#stepper li").forEach((li) => {
      const n = Number(li.dataset.step);
      li.classList.toggle("current", n === step); li.classList.toggle("done", n < step);
    });
    window.scrollTo({ top: 0, behavior: "smooth" });
  }
  $$("[data-goto]").forEach((b) => b.addEventListener("click", () => goto(Number(b.dataset.goto))));

  // ── Step 1 ──
  function setTask(task) {
    state.task = task;
    $$("#task-select button").forEach((b) => { const on = b.dataset.task === task; b.classList.toggle("active", on); b.setAttribute("aria-checked", on); });
    $("#task-hint").textContent = HINTS[task];
    loadRecent();
  }
  $$("#task-select button").forEach((b) => b.addEventListener("click", () => setTask(b.dataset.task)));

  async function loadRecent() {
    const node = $("#recent-uploads");
    try {
      const uploads = await api("/api/training/uploads", { params: { task: state.task } });
      if (!uploads.length) { clear(node); return; }
      const t = h("table", { class: "data" });
      clear(node, h("h4", { text: "Or reuse a previous upload" }), h("div", { class: "table-wrap" }, t));
      table(t, [{ key: "filename", label: "File" }, { key: "rows", label: "Rows", class: "num", render: (r) => fmt.int(r.rows) },
        { key: "columns", label: "Columns", class: "num" }, { key: "created_at", label: "Uploaded", render: (r) => fmt.date(r.created_at) },
        { key: "use", label: "", render: (r) => h("button", { class: "btn small", text: "Use", onclick: () => useUpload(r.id) }) },
        { key: "del", label: "", render: (r) => h("button", { class: "btn small danger-quiet", text: "Delete", onclick: async () => {
          if (!confirm(`Delete upload ${r.filename}?`)) return;
          try { await api(`/api/training/uploads/${r.id}`, { method: "DELETE" }); loadRecent(); } catch (err) { toast(errorText(err), "error"); } } }) }],
      uploads.slice(0, 6));
    } catch (err) { clear(node); }
  }

  async function useUpload(id) {
    try { showSchema(await api(`/api/training/uploads/${id}`)); } catch (err) { toast(errorText(err), "error"); }
  }

  dropzone($("#dropzone"), $("#file"), async (file) => {
    const zone = $("#dropzone"); zone.classList.add("busy");
    const label = zone.querySelector("strong"); const before = label.textContent;
    label.textContent = `Uploading and analysing ${file.name}…`;
    try {
      const form = new FormData(); form.append("task", state.task); form.append("file", file);
      showSchema(await api("/api/training/uploads", { method: "POST", form }));
    } catch (err) { toast(errorText(err), "error"); }
    finally { zone.classList.remove("busy"); label.textContent = before; }
  });

  // ── Step 2 ──
  function showSchema(upload) {
    state.upload = upload; state.meanings = {};
    $("#upload-meta").textContent = `${upload.filename} · ${fmt.int(upload.rows)} rows · ${upload.columns} columns`;
    const q = upload.quality || {};
    clear($("#quality"), h("span", { class: "chip", text: `${fmt.int(q.rows)} rows` }), h("span", { class: "chip", text: `${fmt.int(q.duplicates)} duplicates` }),
      h("span", { class: "chip", text: `${fmt.int(q.missing_cells)} missing cells` }));
    renderSchema(upload.schema);
    if (upload.preview) {
      const p = upload.preview;
      table($("#preview"), p.columns.map((c, i) => ({ key: i, label: c, render: (r) => r[i] })), p.rows);
    }
    goto(2);
  }

  function renderSchema(schema) {
    const columns = schema.columns || [];
    const target = $("#target");
    clear(target, h("option", { value: "", text: "Select the target column…" }),
      columns.map((c) => h("option", { value: c.name, text: c.name, selected: c.name === schema.suggested_target })));
    $("#schema-generator").textContent = `Roles suggested by the ${schema.generator || "analyzer"}. Review before training.`;
    $("#target-help").textContent = state.upload.task === "payment_risk"
      ? "Binary outcome (0/1). If due and clearing dates exist, lateness is derived from them."
      : "Numeric value to forecast (revenue, cash inflow, net cash-flow, units…).";
    const features = new Set(schema.suggested_features || []);
    const forecast = state.upload.task === "forecast";
    const roles = $("#forecast-roles");
    roles.classList.toggle("hidden", !forecast);
    $("#feature-head").textContent = forecast ? "Known in advance" : "Use";
    if (forecast) {
      const dateSel = $("#date-column");
      clear(dateSel, columns.map((c) => h("option", { value: c.name, text: c.name, selected: c.name === schema.date_column })));
      const series = new Set(schema.series_columns || []);
      const candidates = schema.series_candidates || columns.map((c) => c.name);
      clear($("#series-columns"), candidates.map((name) => h("label", null,
        h("input", { type: "checkbox", value: name, checked: series.has(name), class: "series-col" }), name)));
      $("#forecast-note").textContent = `Detected ${schema.frequency || "unknown"} data. Tick only inputs you will also know for future periods ` +
        "(planned promotions, opening days, holidays, store attributes)." +
        ((schema.not_known_in_advance || []).length ? ` Left unticked because they are usually not known in advance: ${schema.not_known_in_advance.join(", ")}.` : "");
      $$(".series-col").forEach((b) => b.addEventListener("change", syncTarget));
      dateSel.onchange = syncTarget;
    }
    const body = $("#columns-table tbody");
    clear(body, columns.map((c) => h("tr", { dataset: { column: c.name } },
      h("td", null, h("input", { type: "checkbox", class: "feature", checked: features.has(c.name), "aria-label": `Use ${c.name} as feature` })),
      h("td", null, h("strong", { text: c.name })), h("td", { text: c.dtype }),
      h("td", { class: c.suggested_role === "target" ? "role-target" : /not known/.test(c.suggested_role) ? "faint" : "", text: c.suggested_role }),
      h("td", { class: "num", text: fmt.int(c.missing_count) }),
      h("td", { class: "trunc", text: (c.sample_values || []).slice(0, 3).join(", ") }),
      h("td", null, h("input", { class: "meaning", placeholder: "e.g. invoice amount in EUR", value: state.meanings[c.name] || "" })))));
    syncTarget();
  }

  function reservedColumns() {
    const out = new Set([$("#target").value]);
    if (state.upload && state.upload.task === "forecast") {
      out.add($("#date-column").value);
      $$(".series-col:checked").forEach((b) => out.add(b.value));
    }
    return out;
  }
  function syncTarget() {
    const reserved = reservedColumns();
    $$("#columns-table tbody tr").forEach((tr) => {
      const box = tr.querySelector(".feature");
      const taken = reserved.has(tr.dataset.column);
      box.disabled = taken; if (taken) box.checked = false;
    });
  }
  $("#target").addEventListener("change", syncTarget);
  $("#all-features").addEventListener("change", (e) => $$("#columns-table .feature:not(:disabled)").forEach((b) => (b.checked = e.target.checked)));

  function collectMeanings() {
    const out = {};
    $$("#columns-table tbody tr").forEach((tr) => { const v = tr.querySelector(".meaning").value.trim(); if (v) out[tr.dataset.column] = v; });
    state.meanings = out; return out;
  }

  $("#reanalyse").addEventListener("click", async () => {
    const meanings = collectMeanings();
    try {
      state.upload.schema = await api(`/api/training/uploads/${state.upload.id}/schema`, { method: "POST", body: { column_meanings: meanings } });
      renderSchema(state.upload.schema); toast("Column roles re-detected.", "ok");
    } catch (err) { toast(errorText(err), "error"); }
  });

  $("#to-train").addEventListener("click", () => {
    if (!$("#target").value) { toast("Select a target column.", "error"); return; }
    if (state.upload.task !== "forecast" && !$$("#columns-table .feature:checked").length) { toast("Select at least one feature.", "error"); return; }
    collectMeanings(); renderAlgorithms(); goto(3);
  });

  // ── Step 3 ──
  function renderAlgorithms() {
    const list = state.algorithms[state.upload.task] || [];
    clear($("#algorithms"), list.map((name) => h("label", null, h("input", { type: "checkbox", value: name, checked: true }), name)));
    $("#job").classList.add("hidden"); $("#start").disabled = false;
  }

  $("#start").addEventListener("click", async () => {
    const algorithms = $$("#algorithms input:checked").map((b) => b.value);
    if (!algorithms.length) { toast("Select at least one algorithm.", "error"); return; }
    const body = { upload_id: state.upload.id, target: $("#target").value, algorithms, column_meanings: state.meanings,
      features: $$("#columns-table tbody tr").filter((tr) => tr.querySelector(".feature").checked).map((tr) => tr.dataset.column) };
    if (state.upload.task === "forecast") {
      body.date_column = $("#date-column").value;
      body.series_columns = $$(".series-col:checked").map((b) => b.value);
    }
    try {
      $("#start").disabled = true;
      const job = await api("/api/training/jobs", { method: "POST", body });
      poll(job.id);
    } catch (err) { $("#start").disabled = false; toast(errorText(err), "error"); }
  });

  async function poll(id) {
    $("#job").classList.remove("hidden");
    try {
      const job = await api(`/api/training/jobs/${id}`);
      state.job = job;
      $("#bar").style.width = `${Math.round(job.progress * 100)}%`;
      $("#job-message").textContent = `${job.status === "failed" ? "Failed: " : ""}${job.message}`;
      if (job.status === "queued" || job.status === "running") { setTimeout(() => poll(id), 1000); return; }
      if (job.status === "failed") { $("#start").disabled = false; toast("Training failed. See the message above.", "error"); return; }
      showResults(job);
    } catch (err) { toast(errorText(err), "error"); setTimeout(() => poll(id), 3000); }
  }

  // ── Step 4 ──
  function showResults(job) {
    const result = job.result; const task = job.task;
    state.selected = result.recommended_index || 0;
    const rec = result.recommendation || {};
    $("#recommendation").textContent = `Suggested model: ${rec.recommended_algorithm}. ${rec.reasoning || ""}`;
    $("#rec-generator").textContent = `Ranking by ${rec.generator || "composite validation score"}`;
    const best = result.runs[state.selected].validation || {};
    const suspicious = task === "forecast" ? (best.WAPE != null && best.WAPE < 0.01) || (best.R2 != null && best.R2 > 0.995)
      : (best["ROC-AUC"] != null && best["ROC-AUC"] > 0.995);
    const warn = $("#leak-warning") || h("p", { id: "leak-warning", class: "callout warn" });
    warn.textContent = "Validation scores are almost perfect. This usually means a feature leaks the target (for example a column " +
      "computed from it). Check the selected features before activating this model.";
    warn.hidden = !suspicious;
    if (!warn.isConnected) $("#recommendation").after(warn);
    renderComparison(job);
    goto(4);
  }

  function renderComparison(job) {
    const task = job.task; const runs = job.result.runs; const keys = KEY_METRICS[task];
    const fmtMetric = (k, v) => (/WAPE|MAPE|Skill|Bias/.test(k) ? fmt.pct(v) : fmt.num(v, 3));
    table($("#comparison"), [
      { key: "pick", label: "", render: (r) => h("input", { type: "radio", name: "run", checked: r.index === state.selected, "aria-label": `Select ${r.algorithm}`,
        onchange: () => { state.selected = r.index; renderComparison(job); } }) },
      { key: "algorithm", label: "Algorithm", render: (r) => h("span", null, r.algorithm, r.index === job.result.recommended_index ? h("span", { class: "badge info", text: " suggested", style: { marginLeft: "6px" } }) : null) },
      ...keys.map((k) => ({ key: k, label: `${k} (val)`, class: "num", render: (r) => fmtMetric(k, r.validation[k]) })),
    ], runs, { rowClass: (r) => (r.index === state.selected ? "recommended" : ""), onRow: (r) => { state.selected = r.index; renderComparison(job); } });
    const run = runs[state.selected];
    clear($("#test-metrics"), keys.map((k) => App.kpi(k, fmtMetric(k, run.test[k]))));
    const removed = Object.entries(run.removed_features || {});
    clear($("#feature-info"),
      h("p", null, h("strong", { text: `${(run.features || []).length} model inputs: ` }), (run.features || []).join(", ")),
      removed.length ? h("p", { class: "muted" }, h("strong", { text: "Excluded automatically: " }), removed.map(([c, why]) => `${c} (${why})`).join(", ")) : null,
      run.split ? h("p", { class: "muted", text: `Split (${run.split.method}): ${fmt.int(run.split.train)} train · ${fmt.int(run.split.validation)} validation · ${fmt.int(run.split.test)} test` +
        (run.split.train_end ? ` (train to ${run.split.train_end}, validation to ${run.split.validation_end}, test to ${run.split.test_end})` : "") }) : null,
      run.target_source ? h("p", { class: "muted", text: `Target: ${run.target} — ${run.target_source}` }) : null,
      run.forecast_spec ? h("p", { class: "muted", text: `Forecast horizon evaluated: ${run.forecast_spec.horizon} periods; lags used: ${run.forecast_spec.lags.join(", ")}. Production model refitted on all history.` }) : null);
  }

  $("#save").addEventListener("click", async () => {
    const button = $("#save"); button.disabled = true;
    try {
      const version = await api(`/api/training/jobs/${state.job.id}/save`, { method: "POST", body: { run_index: state.selected, activate: $("#activate").checked } });
      toast(`Saved ${version.algorithm} as ${version.id}${version.status === "active" ? " and activated it" : ""}.`, "ok");
      setTimeout(() => (location.href = "/admin/models"), 900);
    } catch (err) { button.disabled = false; toast(errorText(err), "error"); }
  });
  $("#restart").addEventListener("click", () => { state.upload = null; state.job = null; goto(1); loadRecent(); });

  // ── Init ──
  (async () => {
    try { state.algorithms = await api("/api/training/algorithms"); } catch (err) { toast(errorText(err), "error"); }
    setTask("payment_risk");
    try {
      const jobs = await api("/api/training/jobs");
      const live = jobs.find((j) => j.status === "running" || j.status === "queued");
      if (live) {
        state.upload = await api(`/api/training/uploads/${live.upload_id}`);
        setTask(live.task); renderSchema(state.upload.schema); renderAlgorithms(); goto(3); $("#start").disabled = true; poll(live.id);
        toast("Resumed a training job that is still running.");
      }
    } catch (err) { /* nothing to resume */ }
  })();
})();
