"use strict";
(async () => {
  const { $, h, clear, api, fmt, table, toast, errorText } = App;
  for (const task of ["payment_risk", "forecast"]) {
    api(`/api/agents/${task}/model`).then((m) => {
      const node = $(`#status-${task}`);
      node.textContent = m.available ? `● Ready · model ${m.version_id}` : "● Waiting for the administrator to activate a model";
      node.className = "status-line " + (m.available ? "ok" : "off");
    }).catch(() => {});
  }
  try {
    const latest = await api("/api/analyses", { params: { limit: 8 } });
    const tbl = h("table", { class: "data" }); clear($("#latest"), h("div", { class: "table-wrap" }, tbl));
    table(tbl, [{ key: "created_at", label: "Date", render: (r) => fmt.date(r.created_at) },
      { key: "task", label: "Agent", render: (r) => fmt.task(r.task) }, { key: "source_filename", label: "Source" },
      { key: "records", label: "Records", class: "num", render: (r) => fmt.int(r.records) },
      { key: "headline", label: "Headline", render: (r) => (r.advice && r.advice.headline) || "" }], latest.items,
      { onRow: (r) => (location.href = `/analyses/${r.id}`), empty: "No analyses yet. Start with one of the agents above." });
  } catch (err) { toast(errorText(err), "error"); }
})();
