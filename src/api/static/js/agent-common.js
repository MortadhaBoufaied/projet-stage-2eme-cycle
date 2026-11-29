"use strict";
/* Shared by the two agent pages: load the active model and render its contract. */
const Agent = (() => {
  const { $, h, clear, api, fmt, table, toast, errorText } = App;
  async function init(task) {
    let model;
    try { model = await api(`/api/agents/${task}/model`); } catch (err) { toast(errorText(err), "error"); return null; }
    if (!model.available) { $("#no-model").classList.remove("hidden"); return null; }
    $("#agent").classList.remove("hidden");
    $("#template").href = `/api/agents/${task}/template`;
    $("#template").setAttribute("download", "");
    const v = model.validation_metrics || {};
    const quality = task === "payment_risk" ? `validation PR-AUC ${fmt.num(v["PR-AUC"], 3)}, ROC-AUC ${fmt.num(v["ROC-AUC"], 3)}`
      : `validation WAPE ${fmt.pct(v.WAPE)}, R² ${fmt.num(v.R2, 3)}`;
    $("#model-line").textContent = `${model.algorithm} · version ${model.version_id} · ${model.prediction_columns.length || model.features.length} input columns · ${quality}`;
    table($("#contract"), [{ key: "order", label: "#" }, { key: "name", label: "Column" }, { key: "dtype", label: "Type" },
      { key: "required", label: "Required", render: (c) => (c.required ? "yes" : "no") }, { key: "role", label: "Role" },
      { key: "meaning", label: "Meaning" }, { key: "example", label: "Example" }], model.columns);
    return model;
  }
  function showValidation(err) {
    const body = err && err.body && err.body.detail;
    if (body && typeof body === "object" && body.validation) { App.issues($("#validation"), body.validation); $("#run-status").textContent = body.message; }
    else { clear($("#validation")); $("#run-status").textContent = ""; toast(errorText(err), "error"); }
  }
  return { init, showValidation };
})();
