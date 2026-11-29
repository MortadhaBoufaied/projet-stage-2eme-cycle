"use strict";
(async () => {
  const { $, clear, api, dropzone } = App;
  const model = await Agent.init("forecast");
  if (!model) return;
  dropzone($("#dropzone"), $("#file"), async (file) => {
    const horizon = Math.min(365, Math.max(1, Number($("#horizon").value) || 30));
    const form = new FormData(); form.append("file", file); form.append("horizon", horizon);
    $("#run-status").textContent = `Forecasting ${horizon} days ahead…`; clear($("#validation"));
    try { const analysis = await api("/api/agents/forecast/run", { method: "POST", form }); location.href = `/analyses/${analysis.id}`; }
    catch (err) { Agent.showValidation(err); }
  });
})();
