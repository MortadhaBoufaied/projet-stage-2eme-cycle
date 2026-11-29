"use strict";
(() => {
  const { $, $$, h, clear, api, fmt, badge, table, toast, errorText } = App;
  let task = "";
  const headline = (v) => {
    const m = v.validation_metrics || {};
    return v.task === "payment_risk" ? `PR-AUC ${fmt.num(m["PR-AUC"], 3)} · F1 ${fmt.num(m.F1, 3)}` : `WAPE ${fmt.pct(m.WAPE)} · R² ${fmt.num(m.R2, 3)}`;
  };
  const testLine = (v) => {
    const m = v.test_metrics || {};
    return v.task === "payment_risk" ? `PR-AUC ${fmt.num(m["PR-AUC"], 3)} · F1 ${fmt.num(m.F1, 3)}` : `WAPE ${fmt.pct(m.WAPE)} · R² ${fmt.num(m.R2, 3)}`;
  };

  async function act(path, method, message) {
    try { await api(path, { method }); toast(message, "ok"); load(); } catch (err) { toast(errorText(err), "error"); }
  }

  async function load() {
    try {
      const versions = await api("/api/models", { params: { task } });
      table($("#versions"), [
        { key: "id", label: "Version" }, { key: "task", label: "Agent", render: (v) => fmt.task(v.task) },
        { key: "algorithm", label: "Algorithm" }, { key: "status", label: "Status", render: (v) => badge(v.status) },
        { key: "val", label: "Validation", render: headline }, { key: "test", label: "Test", render: testLine },
        { key: "feature_count", label: "Inputs", class: "num" },
        { key: "created_at", label: "Created", render: (v) => fmt.date(v.created_at) },
        { key: "actions", label: "", render: (v) => h("div", { class: "btn-group" },
          v.status !== "active" ? h("button", { class: "btn small", text: "Activate", onclick: () => act(`/api/models/${v.id}/activate`, "POST", `${v.id} is now active.`) }) : null,
          v.status === "candidate" ? h("button", { class: "btn small", text: "Archive", onclick: () => act(`/api/models/${v.id}/archive`, "POST", `${v.id} archived.`) }) : null,
          v.status !== "active" ? h("button", { class: "btn small danger-quiet", text: "Delete", onclick: () => { if (confirm(`Delete ${v.id}? This removes its model file.`)) act(`/api/models/${v.id}`, "DELETE", `${v.id} deleted.`); } }) : null) },
      ], versions, { onRow: (v) => detail(v.id), empty: "No model versions yet. Train one from Training & evaluation." });
    } catch (err) { toast(errorText(err), "error"); }
  }

  async function detail(id) {
    try {
      const v = await api(`/api/models/${id}`);
      const a = v.assessment || {};
      const metricRows = Object.keys(v.validation_metrics || {}).filter((k) => typeof v.validation_metrics[k] === "number" || v.validation_metrics[k] === null)
        .map((k) => ({ metric: k, validation: v.validation_metrics[k], test: (v.test_metrics || {})[k] }));
      const mt = h("table", { class: "data" });
      table(mt, [{ key: "metric", label: "Metric" }, { key: "validation", label: "Validation", class: "num", render: (r) => fmt.num(r.validation, 4) },
        { key: "test", label: "Test", class: "num", render: (r) => fmt.num(r.test, 4) }], metricRows);
      const ct = h("table", { class: "data" });
      table(ct, [{ key: "order", label: "#" }, { key: "name", label: "Column" }, { key: "dtype", label: "Type" },
        { key: "required", label: "Required", render: (c) => (c.required ? "yes" : "") }, { key: "role", label: "Role" }, { key: "meaning", label: "Meaning" }], v.contract.columns);
      clear($("#detail-body"),
        h("h2", { text: `${v.algorithm} · ${v.id}` }),
        h("dl", { class: "kv" },
          h("dt", { text: "Agent" }), h("dd", { text: fmt.task(v.task) }),
          h("dt", { text: "Status" }), h("dd", null, badge(v.status)),
          h("dt", { text: "Target" }), h("dd", { text: v.target || "—" }),
          h("dt", { text: "Split" }), h("dd", { text: v.split ? `${v.split.method}: ${v.split.train} / ${v.split.validation} / ${v.split.test}` : "—" }),
          h("dt", { text: "Created" }), h("dd", { text: `${fmt.date(v.created_at)} by ${v.created_by}` }),
          h("dt", { text: "Activated" }), h("dd", { text: v.activated_at ? `${fmt.date(v.activated_at)} by ${v.activated_by}` : "—" }),
          h("dt", { text: "SHA-256" }), h("dd", null, h("code", { text: v.sha256 }))),
        a.executive_summary ? h("div", { class: "callout" }, h("strong", { text: `Assessment (${a.health || ""}): ` }), a.executive_summary) : null,
        h("h4", { text: "Metrics" }), h("div", { class: "table-wrap" }, mt),
        h("h4", { text: "Input contract" }), h("div", { class: "table-wrap" }, ct));
      $("#detail").showModal();
    } catch (err) { toast(errorText(err), "error"); }
  }

  $$("#task-filter button").forEach((b) => b.addEventListener("click", () => {
    $$("#task-filter button").forEach((x) => x.classList.toggle("active", x === b)); task = b.dataset.task; load();
  }));
  load();
})();
