"use strict";
(() => {
  const { $, h, api, fmt, badge, table, toast, errorText } = App;
  async function load() {
    try {
      const rows = await api("/api/admin/companies");
      table($("#companies"), [
        { key: "name", label: "Company" }, { key: "id", label: "ID" }, { key: "status", label: "Status", render: (r) => badge(r.status) },
        { key: "users", label: "Users", class: "num" }, { key: "analyses", label: "Analyses", class: "num" },
        { key: "last_analysis_at", label: "Last analysis", render: (r) => fmt.date(r.last_analysis_at) },
        { key: "created_at", label: "Created", render: (r) => fmt.day(r.created_at) },
        { key: "act", label: "", render: (r) => h("button", { class: "btn small", text: r.status === "active" ? "Suspend" : "Reactivate", onclick: async () => {
          const next = r.status === "active" ? "suspended" : "active";
          if (next === "suspended" && !confirm(`Suspend ${r.name}? Its users will be signed out.`)) return;
          try { await api(`/api/admin/companies/${r.id}`, { method: "PATCH", body: { status: next } }); toast(`${r.name} ${next}.`, "ok"); load(); }
          catch (err) { toast(errorText(err), "error"); } } }) },
      ], rows, { empty: "No companies have signed up yet." });
    } catch (err) { toast(errorText(err), "error"); }
  }
  load();
})();
