"use strict";
(() => {
  const { $, api, fmt, table, toast, errorText } = App;
  let rows = [], offset = 0; const limit = 100;
  async function load(reset) {
    if (reset) { rows = []; offset = 0; }
    try {
      const page = await api("/api/admin/audit", { params: { limit, offset, action: $("#action-filter").value } });
      rows = rows.concat(page); offset += page.length;
      $("#more").disabled = page.length < limit;
      table($("#audit"), [{ key: "at", label: "When", render: (r) => fmt.date(r.at) }, { key: "action", label: "Event" },
        { key: "actor", label: "Actor" }, { key: "company_id", label: "Company" }, { key: "target", label: "Target" },
        { key: "ip", label: "IP" }, { key: "detail", label: "Detail", class: "trunc", render: (r) => (r.detail && Object.keys(r.detail).length ? JSON.stringify(r.detail) : "") }], rows);
    } catch (err) { toast(errorText(err), "error"); }
  }
  $("#action-filter").addEventListener("change", () => load(true));
  $("#more").addEventListener("click", () => load(false));
  load(true);
})();
