"use strict";
(async () => {
  const { $, clear, api, dropzone } = App;
  const model = await Agent.init("forecast");
  if (!model) return;
  const f = model.forecast || {};
  const unit = { D: "days", W: "weeks", M: "months" }[f.freq] || "periods";
  $("#horizon-unit").textContent = unit;
  $("#horizon").value = f.freq === "D" ? 30 : f.horizon || 8;
  $("#needs").textContent = `needs ${[f.date_col, ...(f.series_cols || []), f.target].join(", ")}`;
  $("#forecast-help").textContent = `Upload ${f.frequency} history (at least ${f.min_history} ${unit} per ${(f.series_cols || [])[0] || "series"} recommended). ` +
    `Add rows for future dates with ${f.target} left empty to give planned inputs (${(f.exog || []).join(", ") || "none"}); otherwise last season's pattern is assumed.`;
  dropzone($("#dropzone"), $("#file"), async (file) => {
    const horizon = Math.min(365, Math.max(1, Number($("#horizon").value) || 30));
    const form = new FormData(); form.append("file", file); form.append("horizon", horizon);
    $("#run-status").textContent = `Forecasting ${horizon} days ahead…`; clear($("#validation"));
    try { const analysis = await api("/api/agents/forecast/run", { method: "POST", form }); location.href = `/analyses/${analysis.id}`; }
    catch (err) { Agent.showValidation(err); }
  });
})();
