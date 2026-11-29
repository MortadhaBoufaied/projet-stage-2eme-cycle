"use strict";
(() => {
  const { $, api, toast, errorText } = App;
  const form = $("#password-form");
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    $("#form-error").textContent = "";
    try {
      await api("/api/auth/password", { method: "POST", body: Object.fromEntries(new FormData(form).entries()) });
      form.reset();
      toast("Password updated. Other sessions keep working until they expire.", "ok");
    } catch (err) { $("#form-error").textContent = errorText(err); }
  });
})();
