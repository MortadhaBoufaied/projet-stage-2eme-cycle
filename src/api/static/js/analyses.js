"use strict";
(() => {
  const { $, $$, h, clear, api, fmt, table, toast, errorText } = App;
  const isAdmin = location.pathname.startsWith("/admin");
  let task = "", offset = 0; const limit = 25;
  async function load() {
    try {
      const data = await api("/api/analyses", { params: { task, limit, offset } });
      const cols = [{ key: "created_at", label: "Date", render: (r) => fmt.date(r.created_at) }];
      if (isAdmin) cols.push({ key: "company_name", label: "Company" });
      cols.push({ key: "task", label: "Agent", render: (r) => fmt.task(r.task) }, { key: "source_filename", label: "Source" },
        { key: "records", label: "Records", class: "num", render: (r) => fmt.int(r.records) },
        { key: "headline", label: "Headline", render: (r) => (r.advice && r.advice.headline) || "" },
        { key: "model_version_id", label: "Model" }, { key: "created_by", label: "By" });
      table($("#analyses"), cols, data.items, { onRow: (r) => (location.href = `/analyses/${r.id}`), empty: "No analyses yet." });
      const pager = $("#pager");
      const prev = h("button", { class: "btn small", disabled: offset === 0, text: "Previous", onclick: () => { offset = Math.max(0, offset - limit); load(); } });
      const next = h("button", { class: "btn small", disabled: offset + limit >= data.total, text: "Next", onclick: () => { offset += limit; load(); } });
      clear(pager, h("span", { text: data.total ? `${offset + 1}–${Math.min(offset + limit, data.total)} of ${data.total}` : "" }), prev, next);
    } catch (err) { toast(errorText(err), "error"); }
  }
  $$("#task-filter button").forEach((b) => b.addEventListener("click", () => {
    $$("#task-filter button").forEach((x) => x.classList.toggle("active", x === b)); task = b.dataset.task; offset = 0; load();
  }));
  load();
})();
