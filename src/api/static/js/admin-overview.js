"use strict";
(async () => {
  const { $, h, clear, api, fmt, kpi, badge, table, toast, errorText } = App;
  try {
    const [o, latest] = await Promise.all([api("/api/admin/overview"), api("/api/analyses", { params: { limit: 8 } })]);
    const total = (o.analyses.payment_risk || 0) + (o.analyses.forecast || 0);
    const recent = (o.analyses_30d.payment_risk || 0) + (o.analyses_30d.forecast || 0);
    clear($("#kpis"),
      kpi("Companies", fmt.int(o.companies), `${fmt.int(o.active_companies)} active`, "brand"),
      kpi("Users", fmt.int(o.users)),
      kpi("Analyses", fmt.int(total), `${fmt.int(recent)} in the last 30 days`),
      kpi("Model versions", fmt.int(o.model_versions)));
    clear($("#active-models"), ["payment_risk", "forecast"].map((task) => {
      const m = o.active_models[task];
      if (!m) return h("div", { class: "callout" }, h("strong", { text: fmt.task(task) + ": " }), "no active model. ", h("a", { href: "/admin/training", text: "Train one" }));
      const v = m.validation_metrics || {};
      const metric = task === "payment_risk" ? `PR-AUC ${fmt.num(v["PR-AUC"], 3)} · ROC-AUC ${fmt.num(v["ROC-AUC"], 3)}` : `WAPE ${fmt.pct(v.WAPE)} · R² ${fmt.num(v.R2, 3)}`;
      return h("div", { class: "kpi" }, h("div", { class: "label", text: fmt.task(task) }), h("div", { class: "value", text: m.algorithm }),
        h("div", { class: "sub", text: `${m.id} · ${metric} (validation)` }));
    }));
    const jobs = $("#recent-jobs");
    if (!o.recent_jobs.length) clear(jobs, h("p", { class: "muted", text: "No training jobs yet." }));
    else { const t = h("table", { class: "data" }); clear(jobs, h("div", { class: "table-wrap" }, t));
      table(t, [{ key: "task", label: "Agent", render: (r) => fmt.task(r.task) }, { key: "status", label: "Status", render: (r) => badge(r.status) },
        { key: "message", label: "Message" }, { key: "created_at", label: "Started", render: (r) => fmt.date(r.created_at) }], o.recent_jobs); }
    const tbl = h("table", { class: "data" }); clear($("#latest"), h("div", { class: "table-wrap" }, tbl));
    table(tbl, [{ key: "created_at", label: "Date", render: (r) => fmt.date(r.created_at) }, { key: "company_name", label: "Company" },
      { key: "task", label: "Agent", render: (r) => fmt.task(r.task) }, { key: "records", label: "Records", class: "num", render: (r) => fmt.int(r.records) },
      { key: "headline", label: "Headline", render: (r) => (r.advice && r.advice.headline) || "" }], latest.items,
      { onRow: (r) => (location.href = `/analyses/${r.id}`), empty: "No analyses yet." });
  } catch (err) { toast(errorText(err), "error"); }
})();
