// 4.5.3 giriş sayfası (erişim parolası ayarlıysa). common.js yüklenmez: oturum açılmadan API'ler 401 döner.
(async () => {
  const $ = (id) => document.getElementById(id);
  const safe = (v) => (v && v.startsWith("/") && !v.startsWith("//") && !v.includes("\\") ? v : "/");
  const next = safe(new URLSearchParams(location.search).get("next"));
  let st = {};
  try { st = await (await fetch("/api/auth/state")).json(); } catch {}
  if (!st.enabled || st.authenticated) { location.replace(next); return; }
  $("loginPw").focus();
  $("loginForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    $("loginBtn").disabled = true; $("loginMsg").hidden = true;
    try {
      const res = await fetch("/api/auth/login", { method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ password: $("loginPw").value, next }) });
      const data = await res.json().catch(() => ({}));
      if (res.ok) { location.replace(safe(data.next)); return; }
      $("loginMsg").textContent = t(data.detail || "Giriş yapılamadı.");
      $("loginMsg").hidden = false;
      $("loginPw").select();
    } catch (err) { $("loginMsg").textContent = err.message; $("loginMsg").hidden = false; }
    $("loginBtn").disabled = false;
  });
})();
