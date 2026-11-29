"use strict";
(async () => {
  const { $, $$, h, clear, api, toast, errorText, dropzone } = App;
  const model = await Agent.init("payment_risk");
  if (!model) return;
  const columns = model.history_editor_columns;
  const numeric = new Set((model.columns || []).filter((c) => /int|float|number/.test(c.dtype)).map((c) => c.name));
  const meanings = Object.fromEntries((model.columns || []).map((c) => [c.name, c.meaning]));

  $$("#mode button").forEach((b) => b.addEventListener("click", () => {
    $$("#mode button").forEach((x) => x.classList.toggle("active", x === b));
    $$("[data-pane]").forEach((p) => p.classList.toggle("hidden", p.dataset.pane !== b.dataset.mode));
  }));

  async function run(promise) {
    $("#run-status").textContent = "Scoring invoices and computing explanations…"; clear($("#validation"));
    try { const analysis = await promise; location.href = `/analyses/${analysis.id}`; }
    catch (err) { Agent.showValidation(err); }
  }

  dropzone($("#dropzone"), $("#file"), (file) => {
    const form = new FormData(); form.append("file", file);
    run(api("/api/agents/payment_risk/run", { method: "POST", form }));
  });

  // History editor
  const editor = $("#editor");
  function cell(column, value) {
    if (column === "record_type") {
      return h("select", { name: column }, model.record_types.map((t) => h("option", { value: t, text: t, selected: t === value })));
    }
    return h("input", { name: column, value: value || "", type: numeric.has(column) ? "number" : "text", step: "any",
      placeholder: column === "clear_date" ? "History only" : "", title: meanings[column] || null });
  }
  function addRow(values = {}) {
    const tr = h("tr", null, columns.map((c) => h("td", null, cell(c, values[c]))),
      h("td", null, h("button", { class: "btn small danger-quiet", type: "button", text: "✕", "aria-label": "Remove row", onclick: () => tr.remove() })));
    editor.tBodies[0].append(tr);
  }
  clear(editor, h("thead", null, h("tr", null, columns.map((c) => h("th", { title: meanings[c] || null, text: c })), h("th"))), h("tbody"));
  const customer = columns[1];
  addRow({ record_type: "History", [customer]: "customer_1" });
  addRow({ record_type: "History", [customer]: "customer_1" });
  addRow({ record_type: "Current", [customer]: "customer_1" });
  $("#add-row").addEventListener("click", () => addRow({ record_type: "Current", [customer]: "customer_1" }));
  $("#assess").addEventListener("click", () => {
    const rows = Array.from(editor.tBodies[0].rows).map((tr) => Object.fromEntries($$("input,select", tr).map((i) => [i.name, i.type === "number" && i.value !== "" ? Number(i.value) : i.value])));
    if (!rows.length) { toast("Add at least one row.", "error"); return; }
    run(api("/api/agents/payment_risk/history", { method: "POST", body: { rows } }));
  });
})();
