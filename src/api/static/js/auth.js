"use strict";
(() => {
  const { $, api, errorText } = App;
  const form = $("#auth-form");
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    const error = $("#form-error");
    error.textContent = "";
    const data = Object.fromEntries(new FormData(form).entries());
    const button = form.querySelector("button[type=submit]");
    button.disabled = true;
    try {
      const out = await api(form.dataset.mode === "login" ? "/api/auth/login" : "/api/auth/signup", { method: "POST", body: data });
      const next = new URLSearchParams(location.search).get("next");
      const safeNext = next && next.startsWith("/") && !next.startsWith("//") ? next : null;
      location.href = safeNext || (out.user.role === "admin" ? "/admin" : "/app");
    } catch (err) {
      error.textContent = errorText(err);
      button.disabled = false;
    }
  });
})();
