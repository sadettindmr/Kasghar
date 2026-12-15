// Admin > Ayarlar > Yapay zekâ: sağlayıcılar (bulut API'leri, yeni API, yerel Ollama / LM Studio), model seçimi,
// hız sınırları, bağlantı testi ve görev yönlendirme. Sunucu: /api/ai (api_ai.py, ai.py). sağlayıcı ekleme
// ayrı alt bölümde (Yapay zekâ > Sağlayıcı ekle; nav: goAdd / goMain), sağlayıcı başına bağlam penceresi.
/* global el, api, t, toast, confirmDialog, nf */
function aiPanel(nav = {}) {
  const root = el("div", { class: "ai-panel" });
  const addRoot = el("div", { class: "ai-panel" });
  let view = null;
  const fmt = (x) => (x == null ? "—" : new Intl.NumberFormat().format(x));

  const load = async () => {
    try { view = await api("/api/ai"); } catch (err) { root.replaceChildren(el("p", { class: "msg err", text: err.message })); return; }
    draw();
  };
  const loadAdd = async () => {
    try { view = await api("/api/ai"); } catch (err) { addRoot.replaceChildren(el("p", { class: "msg err", text: err.message })); return; }
    addRoot.replaceChildren(addCard());
  };

  function draw() {
    const intro = el("section", { class: "card" }, el("div", { class: "card-head" },
      el("h2", { text: "Yapay zekâ" }),
      el("p", { text: "Yapay zekâ görevleri (anahtar kelime önerisi, konu sınıflandırması, tarama önerileri, veri çıkarımı, çeviri) burada tanımlanan sağlayıcılarla çalışır. Birden çok sağlayıcı ekleyebilirsiniz: hazır bulut API'leri (Google Gemini ücretsiz katman, OpenAI, Anthropic, OpenRouter, Groq, Mistral), alanlarını girerek yeni bir API ya da bilgisayarınızdaki yerel bir model (Ollama, LM Studio; veri bilgisayardan çıkmaz). Her sağlayıcıda model, sağlayıcının listesinden seçilir." }),
      el("p", { class: "hint", text: "Gizlilik: e-posta adresiniz hiçbir sağlayıcıya gönderilmez. Kayıt verisi (başlık, özet, tam metin) bir bulut sağlayıcıya yalnızca o sağlayıcıda “Kayıt verisi gönderilebilir” işaretliyse gönderilir. Her çağrı Günlük'e içeriği olmadan (sağlayıcı, model, görev, süre, belirteç sayısı) yazılır. Dakikalık ve günlük istek sınırları uygulama tarafında uygulanır; sınıra gelince istek gönderilmez." })));
    const list = el("section", { class: "card" }, el("div", { class: "card-head" }, el("h2", { text: "Sağlayıcılar" })));
    if (!view.providers.length) list.append(el("p", { class: "empty-note", text: "Henüz sağlayıcı yok. “Sağlayıcı ekle” ile ekleyin; internetsiz ve ücretsiz kullanım için Ollama (bu bilgisayarda), ilk bulut denemesi için Google Gemini (ücretsiz katman) önerilir." }));
    for (const p of view.providers) list.append(providerRow(p));
    const addBtn = el("button", { type: "button", class: "secondary small", text: t("+ Sağlayıcı ekle") });
    addBtn.addEventListener("click", () => nav.goAdd?.());
    list.append(el("div", { class: "actions" }, addBtn));
    root.replaceChildren(intro, list, routingCard());
  }

  function providerRow(p) {
    const preset = view.presets[p.preset] || {};
    const isDefault = view.default === p.id;
    const tags = [
      el("span", { class: "mini-tag " + (p.cloud ? "warn" : "ok"), text: p.cloud ? t("bulut") : t("yerel") }),
      el("span", { class: "mini-tag", text: view.kinds[p.kind] || p.kind }),
      isDefault ? el("span", { class: "mini-tag ok", text: t("varsayılan") }) : null,
      p.enabled ? null : el("span", { class: "mini-tag err", text: t("kapalı") }),
    ];
    const limit = [p.rpm != null ? t(`${fmt(p.rpm)} istek / dk`) : null, p.rpd != null ? t(`${fmt(p.rpd)} istek / gün`) : null].filter(Boolean).join(" · ") || t("sınır yok");
    const usage = p.rpd != null ? t(`Bugün ${fmt(p.used_today)} / ${fmt(p.rpd)} istek`) : t(`Bugün ${fmt(p.used_today)} istek`);
    const out = el("p", { class: "msg", hidden: true, role: "status" });
    const test = el("button", { type: "button", class: "secondary small", text: t("Bağlantıyı test et") });
    test.addEventListener("click", async () => {
      test.disabled = true; out.hidden = false; out.className = "msg info"; out.textContent = t("Deneniyor…");
      try {
        const r = await api("/api/ai/test", { id: p.id, values: {} });
        out.className = "msg ok"; out.textContent = t(`Bağlantı başarılı (${r.model}, ${r.duration_s} sn): “${r.text}”`);
        load();
      } catch (err) { out.className = "msg err"; out.textContent = err.message; test.disabled = false; }
    });
    const edit = el("button", { type: "button", class: "secondary small", text: t("Düzenle") });
    const box = el("div", { class: "ai-provider" });
    edit.addEventListener("click", () => box.replaceChildren(providerForm(p.preset, p, () => load(), () => box.replaceWith(providerRow(p)))));
    const def = el("button", { type: "button", class: "link", text: t("Varsayılan yap"), hidden: isDefault });
    def.addEventListener("click", async () => { try { view = await api("/api/ai/routing", { default: p.id, tasks: view.routing }, "PUT"); draw(); } catch (err) { toast("err", err.message); } });
    const del = el("button", { type: "button", class: "link danger-link", text: t("Sil") });
    del.addEventListener("click", async () => {
      if (!(await confirmDialog({ title: t("Sağlayıcıyı sil"), danger: true, confirmText: t("Evet, sil"), message: t(`“${p.name}” ve kayıtlı API anahtarı silinecek.`) }))) return;
      try { view = await api(`/api/ai/providers/${p.id}`, null, "DELETE"); draw(); } catch (err) { toast("err", err.message); }
    });
    const loadInfo = !p.cloud ? [p.cooldown ? t(`istekler arası ${p.cooldown} sn`) : null, p.threads ? t(`${p.threads} çekirdek`) : null,
      p.hours ? t(`yalnızca ${p.hours} saatlerinde`) : null].filter(Boolean).join(" · ") : "";
    box.append(
      el("div", { class: "ai-provider-head" }, el("b", { text: p.name }), ...tags.filter(Boolean)),
      ...(loadInfo ? [el("div", { class: "hint", text: `${t("Yük sınırı")}: ${loadInfo}` })] : []),
      el("div", { class: "hint" }, [t("Model") + ": " + (p.model || t("seçilmemiş")), p.base_url,
        p.key_set ? t(`anahtar kayıtlı${p.key_hint ? ` (…${p.key_hint})` : ""}`) : null].filter(Boolean).join(" · ")),
      el("div", { class: "hint" }, `${limit} · ${usage} · ${t("bağlam")} ${p.ctx ? fmt(p.ctx) : t("varsayılan")} ${t("belirteç")}`, p.cloud ? ` · ${p.allow_data ? t("kayıt verisi gönderilebilir") : t("kayıt verisi gönderilmez")}` : ""),
      ...(preset.note ? [el("p", { class: "hint", text: t(preset.note) })] : []),
      el("div", { class: "actions" }, test, edit, def, del), out);
    return box;
  }

  function addCard() {
    const card = el("section", { class: "card" }, el("div", { class: "card-head" }, el("h2", { text: "Sağlayıcı ekle" }),
      el("p", { text: "Türü seçin; hazır API'lerde adres ve istek biçimi doludur, yalnızca anahtarı girip modeli seçmeniz yeterli. Listede olmayan bir servis için “Yeni API”." })));
    const slot = el("div", {});
    const pick = el("div", { class: "ai-presets" }, ...Object.entries(view.presets).map(([k, p]) => {
      const b = el("button", { type: "button", class: "secondary small", text: t(p.name) });
      b.addEventListener("click", () => {
        pick.querySelectorAll("button").forEach((x) => x.setAttribute("aria-pressed", String(x === b)));
        slot.replaceChildren(providerForm(k, null, () => { slot.replaceChildren(); pick.querySelectorAll("button").forEach((x) => x.setAttribute("aria-pressed", "false")); nav.goMain ? nav.goMain() : load(); },
          () => slot.replaceChildren()));
      });
      return b;
    }));
    card.append(pick, slot);
    return card;
  }

  // Sağlayıcı formu (ekleme / düzenleme)
  function providerForm(presetKey, old, onSaved, onCancel) {
    const p = view.presets[presetKey];
    const v = old || {};
    const id = `ai-${Math.random().toString(36).slice(2, 7)}`;
    const fld = (label, input, help) => el("div", { class: "field" }, el("label", { for: input.id, text: t(label) }), input,
      help ? (typeof help === "string" ? el("p", { class: "field-help", text: t(help) }) : help) : null);
    const name = el("input", { id: `${id}-name`, value: v.name || t(p.name), maxlength: 80 });
    const base = el("input", { id: `${id}-base`, value: v.base_url || p.base_url, placeholder: "https://…/v1" });
    const kind = el("select", { id: `${id}-kind` }, ...Object.entries(view.kinds).map(([k, l]) => el("option", { value: k, text: t(l), selected: (v.kind || p.kind) === k })));
    const key = el("input", { id: `${id}-key`, type: "password", autocomplete: "off",
      placeholder: v.key_set ? t(`kayıtlı (…${v.key_hint || "****"}); değiştirmek için yazın`) : (p.key === "none" ? t("gerekmez") : "") });
    // yeni sağlayıcıda model kutusu boş gelir; önerilen model ipucu olarak görünür. tek kutu — model
    // listesi alınınca yazı kutusu seçim kutusuna dönüşür ("Listede yok, elle yaz…" ile yazı kutusuna geri dönülür).
    const MANUAL = "__manual__";
    const model = el("input", { id: `${id}-model`, value: v.model || "",
      placeholder: p.model ? t(`model adını yazın ya da “Modelleri getir” (öneri: ${p.model})`) : t("model adını yazın ya da “Modelleri getir”") });
    const modelPick = el("select", { id: `${id}-model-pick`, hidden: true, "aria-label": t("Model") });
    const useList = (on) => { modelPick.hidden = !on; model.hidden = on; (on ? modelPick : model).focus(); };
    modelPick.addEventListener("change", () => {
      if (modelPick.value === MANUAL) { useList(false); return; }
      model.value = modelPick.value; suggest();
    });
    const rpm = el("input", { id: `${id}-rpm`, type: "number", min: 0, value: v.rpm ?? "", placeholder: t("sınırsız") });
    const rpd = el("input", { id: `${id}-rpd`, type: "number", min: 0, value: v.rpd ?? "", placeholder: t("sınırsız") });
    // bağlam penceresi (belirteç). Ollama'ya num_ctx olarak gönderilir; diğerlerinde girdi bütçesi.
    const kindNow = () => (presetKey === "custom" ? kind.value : p.kind);
    const ctxDefault = () => ({ ollama: 8192, gemini: 1000000, anthropic: 200000 }[kindNow()] || (p.cloud ? 32768 : 8192));
    const ctx = el("input", { id: `${id}-ctx`, type: "number", min: 2048, step: 1024, value: old ? (v.ctx ?? "") : (p.ctx ?? ""), placeholder: t(`varsayılan: ${nf.format(ctxDefault())}`) });
    let limits = {}, touchedLimits = old != null && (old.rpm != null || old.rpd != null);
    rpm.addEventListener("input", () => { touchedLimits = true; });
    rpd.addEventListener("input", () => { touchedLimits = true; });
    const suggest = () => {
      const m = model.value || p.model || "";   // model seçilmeden önce önerilen modelin sınırları
      const [a, b] = limits[m] || defaultsFor(m);
      if (!touchedLimits && (a != null || b != null)) { rpm.value = a ?? ""; rpd.value = b ?? ""; }
    };
    const defaultsFor = (m) => {
      for (const [part, a, b] of p.limits || []) if ((m || "").toLowerCase().includes(part)) return [a, b];
      return [null, null];
    };
    model.addEventListener("change", suggest);
    if (!old) setTimeout(suggest);   // varsayılan modelin sınırları (ör. Gemini Flash-Lite) açılışta dolsun
    // yerel modelde yük sınırı (toplu görevler): istekler arası bekleme, işlemci çekirdeği, çalışma saatleri
    const cooldown = el("input", { id: `${id}-cool`, type: "number", min: 0, max: 600, value: old ? (v.cooldown ?? "") : (p.cloud ? "" : 2), placeholder: p.cloud ? "0" : t("boş: 2 sn") });
    const threads = el("input", { id: `${id}-thr`, type: "number", min: 1, max: 64, value: v.threads ?? "", placeholder: t("sınırsız") });
    const hours = el("input", { id: `${id}-hrs`, value: v.hours || "", placeholder: t("ör. 23-07 (boş: her zaman)"), maxlength: 11 });
    const cloud = el("input", { type: "checkbox", checked: v.cloud ?? p.cloud });
    const allow = el("input", { type: "checkbox", checked: v.allow_data ?? !p.cloud });
    const enabled = el("input", { type: "checkbox", checked: v.enabled ?? true });
    const msg = el("p", { class: "msg", hidden: true, role: "status" });
    const show = (k, text) => { msg.className = `msg ${k}`; msg.textContent = text; msg.hidden = false; };
    const values = () => {
      const out = { preset: presetKey, name: name.value.trim(), base_url: base.value.trim(), model: model.value.trim(),
        rpm: rpm.value === "" ? null : Number(rpm.value), rpd: rpd.value === "" ? null : Number(rpd.value),
        ctx: ctx.value === "" ? null : Number(ctx.value),
        cooldown: cooldown.value === "" ? null : Number(cooldown.value), threads: threads.value === "" ? null : Number(threads.value),
        hours: hours.value.trim() || null,
        cloud: cloud.checked, allow_data: allow.checked, enabled: enabled.checked };
      if (presetKey === "custom") out.kind = kind.value;
      if (key.value.trim()) out.api_key = key.value.trim();
      return out;
    };
    const fetchBtn = el("button", { type: "button", class: "secondary", text: t("Modelleri getir") });
    const modelInfo = el("span", { class: "hint" });
    fetchBtn.addEventListener("click", async () => {
      fetchBtn.disabled = true; modelInfo.textContent = t("Model listesi alınıyor…");
      try {
        const r = await api("/api/ai/models", { id: old?.id || null, values: values() });
        limits = r.limits || {};
        const cur = model.value.trim();
        const list = cur && !r.models.some((m) => m.id === cur) ? [{ id: cur, name: cur }, ...r.models] : r.models;
        modelPick.replaceChildren(el("option", { value: "", text: t("— model seçin —"), selected: !cur }),
          ...list.map((m) => el("option", { value: m.id, text: m.name && m.name !== m.id ? `${m.name} (${m.id})` : m.id, selected: m.id === cur })),
          el("option", { value: MANUAL, text: t("Listede yok, elle yaz…") }));
        if (r.models.length) useList(true);
        modelInfo.textContent = t(`${r.models.length} model bulundu; listeden seçin.`);
        suggest();
      } catch (err) { modelInfo.textContent = ""; show("err", err.message); }
      fetchBtn.disabled = false;
    });
    const testBtn = el("button", { type: "button", class: "secondary", text: t("Bağlantıyı test et") });
    testBtn.addEventListener("click", async () => {
      testBtn.disabled = true; show("info", t("Deneniyor…"));
      try { const r = await api("/api/ai/test", { id: old?.id || null, values: values() }); show("ok", t(`Bağlantı başarılı (${r.model}, ${r.duration_s} sn): “${r.text}”`)); }
      catch (err) { show("err", err.message); }
      testBtn.disabled = false;
    });
    const save = el("button", { type: "button", text: t("Kaydet") });
    save.addEventListener("click", async () => {
      save.disabled = true;
      try {
        view = old ? await api(`/api/ai/providers/${old.id}`, { values: values() }, "PUT") : await api("/api/ai/providers", { values: values() });
        toast("ok", t("Sağlayıcı kaydedildi.")); onSaved();
      } catch (err) { show("err", err.message); save.disabled = false; }
    });
    const cancel = el("button", { type: "button", class: "ghost", text: t("Vazgeç") });
    cancel.addEventListener("click", onCancel);
    const links = [p.key_url ? el("a", { href: p.key_url, target: "_blank", rel: "noopener", text: t("API anahtarı al ↗") }) : null,
      p.limits_url ? el("a", { href: p.limits_url, target: "_blank", rel: "noopener", text: t("Güncel ücretsiz sınırlar ↗") }) : null].filter(Boolean);
    return el("div", { class: "ai-form" },
      el("h3", { text: old ? t(`Düzenle: ${old.name}`) : t(p.name) }),
      p.note ? el("p", { class: "msg info", text: t(p.note) }) : null,
      el("div", { class: "row2" }, fld("Ad", name), fld("Adres (API kök adresi)", base)),
      presetKey === "custom" ? fld("İstek biçimi", kind, "Çoğu servis ve yerel uygulama OpenAI uyumludur (/chat/completions, /models).") : null,
      p.key !== "none" ? fld("API anahtarı", key, el("p", { class: "field-help" }, t(p.key === "required" ? "Zorunlu. Ayarlar dosyasında yalnızca sahibinin okuyabileceği izinlerle saklanır; arayüze geri gönderilmez." : "İsteğe bağlı."), " ", ...links.flatMap((a) => [a, " "]))) : null,
      el("div", { class: "field" }, el("label", { for: model.id, text: t("Model") }), model, modelPick,
        el("div", { class: "field-help" }, el("div", { class: "actions" }, fetchBtn, modelInfo))),
      el("div", { class: "row2" }, fld("Dakikalık istek sınırı (RPM)", rpm), fld("Günlük istek sınırı (RPD)", rpd)),
      fld("Bağlam penceresi (belirteç)", ctx, el("p", { class: "field-help", text: t(kindNow() === "ollama"
        ? "Modelin bir istekte okuyabildiği metin (girdi + yanıt). Ollama'ya num_ctx olarak gönderilir; büyüdükçe bellek ve süre artar. 16 GB bellekte 8.192 (tarama, anahtar kelime) önerilir; tam metin görevlerinde 16.384–32.768. Boş: 8.192."
        : presetKey === "lmstudio" ? "LM Studio'da model yüklenirken ayarlanan bağlam uzunluğunu yazın; uygulama metni buna göre kısaltır."
        : "Uygulama gönderdiği metni buna göre kısaltır. Boş: sağlayıcının varsayılanı (bulut modellerinde genellikle çok büyük).") })),
      !p.cloud || presetKey === "custom" ? el("fieldset", { class: "ai-load" }, el("legend", { text: t("Yük sınırı (bu bilgisayardaki model, toplu görevler)") }),
        el("p", { class: "field-help", text: t("Toplu görevler (tarama, dil, ilişki, mükerrer önerileri) bilgisayarı uzun süre tam yükte çalıştırır. 16 GB'lık Mac'te bellek dolarsa bilgisayar kilitlenip yeniden başlayabilir. Bu sınırlar yükü hafifletir; görev biraz uzar.") }),
        el("div", { class: "row2" },
          fld("İstekler arası bekleme (sn)", cooldown, "Her istekten sonra bu kadar beklenir (bilgisayar soğur, diğer uygulamalar nefes alır). Öneri: 2–5."),
          kindNow() === "ollama" ? fld("İşlemci çekirdeği sınırı", threads, "Ollama'nın kullanacağı çekirdek sayısı (num_thread). Boş: Ollama karar verir (tüm performans çekirdekleri). Öneri: 4.") : null),
        fld("Çalışma saatleri", hours, "Toplu görevler yalnızca bu saatlerde istek gönderir (ör. 23-07: gece 23.00 – sabah 07.00); pencere dışında görev bekler, pencere açılınca kendiliğinden sürer. Boş: her zaman.")) : null,
      p.limits?.length ? el("p", { class: "field-help", text: t("Model seçilince ücretsiz katman için temkinli varsayılanlar doldurulur (Flash-Lite 10 / dk, 500 / gün; Flash 5 / dk, 20 / gün; Pro ücretsiz değil). Google sınırları sık değiştirir; güncel değeri AI Studio'da görüp buraya yazın. Sınıra gelince uygulama istek göndermez.") }) : null,
      el("div", { class: "ai-checks" },
        presetKey === "custom" ? el("label", { class: "chk" }, cloud, t("Bulut servisi (veri bilgisayardan çıkar)")) : null,
        el("label", { class: "chk" }, allow, t("Kayıt verisi gönderilebilir (başlık, özet, tam metin)")),
        el("label", { class: "chk" }, enabled, t("Açık"))),
      el("div", { class: "actions" }, save, testBtn, cancel), msg);
  }

  function routingCard() {
    // dil satırında (4.1.11) yerleşik dil modelleri de seçilebilir: üç sütun dil kararının Model 1, 2, 3'üdür
    const opts = (sel, allowDefault, task = null) => [
      allowDefault ? el("option", { value: "", text: t("Varsayılan sağlayıcı"), selected: !sel }) : el("option", { value: "", text: t("Yok"), selected: !sel }),
      ...view.providers.map((p) => el("option", { value: p.id, text: `${p.name}${p.model ? ` · ${p.model}` : ""}`, selected: sel === p.id })),
      ...(task && task === view.lang_task && (view.lang_builtins || []).length
        ? [el("optgroup", { label: t("Yerleşik dil modelleri") }, ...view.lang_builtins.map((b) =>
            el("option", { value: b.id, text: `${b.name} (${t("yerleşik")})`, selected: sel === b.id })))] : [])];
    const def = el("select", { id: "aiDefault" }, ...opts(view.default, false));
    const sels = Object.fromEntries(Object.keys(view.tasks).map((k) => [k, el("select", { id: `aiTask-${k}`, "aria-label": t(view.tasks[k]) }, ...opts(view.routing[k], true, k))]));
    // 4.1.1 ortak katman: belirsiz kalan öğeler üst kademeye (daha büyük model) ve ikinci hakeme (başka model)
    const layered = new Set(view.layered || []);
    const extra = (key) => Object.fromEntries([...layered].map((k) => [k, el("select", { id: `aiTask-${key}-${k}`, "aria-label": t(`${view.tasks[k]}: ${key === "upper" ? "üst kademe" : "ikinci hakem"}`) },
      ...opts((view[key] || {})[k], false, k))]));
    const uppers = extra("upper"), seconds = extra("second");
    const pick = (m) => Object.fromEntries(Object.entries(m).map(([k, s]) => [k, s.value || null]));
    const ready = new Set(view.ready || []);
    const save = el("button", { type: "button", text: t("Kaydet") });
    save.addEventListener("click", async () => {
      save.disabled = true;
      try {
        view = await api("/api/ai/routing", { default: def.value || null, tasks: pick(sels), upper: pick(uppers), second: pick(seconds) }, "PUT");
        toast("ok", t("Görev yönlendirmesi kaydedildi.")); draw();
      } catch (err) { toast("err", err.message); save.disabled = false; }
    });
    // model önerisi (4.0.3): donanım (kendiliğinden) ve yüklü Ollama modellerine göre görev başına yerel model
    const hwBox = el("div", { class: "ai-hw", role: "status" }, el("p", { class: "hint", text: t("Donanım okunuyor…") }));
    const recCells = Object.fromEntries(Object.keys(view.tasks).map((k) => [k, el("td", { class: "ai-rec" })]));
    loadAdvice(hwBox, recCells);
    return el("section", { class: "card" }, el("div", { class: "card-head" }, el("h2", { text: "Görev yönlendirme" }),
      el("p", { text: "Her görev hangi sağlayıcıyla çalışsın? Seçilmeyen görevler varsayılan sağlayıcıyı kullanır. “Çalışıyor” işaretli görevler araştırma sihirbazında kullanılabilir, diğerleri sırayla gelecek. “Önerilen yerel model” sütunu her görev için bu bilgisayara uygun Ollama modelini gösterir. Aynı modeli farklı bağlam penceresiyle kullanmak için aynı sağlayıcıyı ikinci kez ekleyip görevlere ayrı ayrı yönlendirebilirsiniz. Dil kararı satırında üç sütun dil kararının üç modelidir (Sağlayıcı · model = Model 1, Üst kademe = Model 2, İkinci hakem = Model 3); burada yerleşik MillID ve Lingua da seçilebilir. Dil tespiti sayfasında bunlardan biri seçilip çalıştırılır, sonuçlar model başına ayrı tutulup yan yana karşılaştırılır. Veri çıkarımı (CHARMS) satırında da üç sütun Model 1, 2, 3'tür: u. adımında biri seçilip çalıştırılır." })),
      hwBox,
      el("div", { class: "field" }, el("label", { for: "aiDefault", text: t("Varsayılan sağlayıcı") }), def),
      el("div", { class: "rs-scroll" }, el("table", { class: "about-table ai-routing" },
        el("thead", {}, el("tr", {}, el("th", { text: t("Görev") }), el("th", { text: t("Sağlayıcı · model") }),
          el("th", { text: t("Üst kademe") }), el("th", { text: t("İkinci hakem") }), el("th", { text: t("Önerilen yerel model") }))),
        el("tbody", {}, ...Object.entries(view.tasks).map(([k, label]) =>
          el("tr", {}, el("th", {}, t(label), " ", el("span", { class: "mini-tag " + (ready.has(k) ? "ok" : ""), text: ready.has(k) ? t("çalışıyor") : t("yakında") })), el("td", {}, sels[k]),
            el("td", {}, uppers[k] || null), el("td", {}, seconds[k] || null), recCells[k]))))),
      el("p", { class: "field-help", text: t("Üst kademe ve ikinci hakem isteğe bağlıdır: ana modelin yanıt vermediği, düşük güvenle (< %70) ya da “belirsiz” yanıtladığı öğeler üst kademedeki daha büyük modele sorulur; ikinci hakem aynı öğeleri ayrıca yanıtlar, kararı farklı olanlar sizin kararınıza bırakılır ve iki modelin uyumu (kappa) görev sonucunda gösterilir. Aynı yanıt bir daha sorulmaz (önbellek).") }),
      el("div", { class: "actions" }, save));
  }

  async function loadAdvice(hwBox, cells, body = null) {
    let a;
    try { a = await (body ? api("/api/ai/hardware", body, "PUT") : api("/api/ai/advice")); }
    catch (err) { hwBox.replaceChildren(el("p", { class: "msg err", text: err.message })); return; }
    const h = a.hardware, gb = (x) => (x == null ? "—" : `${nf.format(x)} GB`);
    const parts = [
      h.apple ? t("Apple Silicon (arm64)") : h.arch,
      t(`Docker'a ayrılan: ${h.cpus} çekirdek, ${gb(h.mem_gb)} bellek`),
      h.host_gb ? t(`bilgisayarın belleği ${gb(h.host_gb)}`) + (h.host_source === "estimate" ? " " + t("(tahmin)") : h.host_source === "user" ? " " + t("(elle girildi)") : "") : null,
      a.budget_gb ? t(`modellere ayrılabilecek ~${gb(a.budget_gb)}`) : null,
    ].filter(Boolean);
    const ol = a.ollama ? t(`Ollama ${a.ollama.version || ""}: ${a.ollama.models.length} model yüklü`) + (a.ollama.loaded?.length
      ? " · " + a.ollama.loaded.map((m) => `${m.name}${m.gpu != null ? ` (${t("GPU")} %${m.gpu})` : ""}`).join(", ") : "")
      : t("Ollama'ya ulaşılamadı: öneriler yalnızca Ollama kütüphanesinden (yüklü modeller bilinmiyor).");
    const mem = el("input", { id: "aiHostMem", type: "number", min: 2, max: 2048, step: 1, value: h.host_source === "user" ? h.host_gb : "",
      placeholder: h.host_gb ? t(`kendiliğinden: ${nf.format(h.host_gb)}`) : "", "aria-label": t("Bilgisayarın belleği (GB)") });
    const saveMem = el("button", { type: "button", class: "secondary small", text: t("Uygula") });
    saveMem.addEventListener("click", () => loadAdvice(hwBox, cells, { host_mem_gb: mem.value === "" ? null : Number(mem.value) }));
    hwBox.replaceChildren(
      el("p", {}, el("b", { text: t("Bu bilgisayar (otomatik): ") }), parts.join(" · ")),
      el("p", { class: "hint", text: ol }),
      el("p", { class: "hint", text: t("Önerilen modeller bu yapılandırmaya göre verilir (yerel model, Ollama). Bulut sağlayıcı da seçilebilir; o zaman kayıt verisi bilgisayardan çıkar. Docker Desktop bilgisayarın belleğini göstermez: tahmin yanlışsa düzeltin.") }),
      el("div", { class: "ai-hw-mem" }, el("label", { for: "aiHostMem", text: t("Bilgisayarın belleği (GB)") }), mem, saveMem));
    for (const [k, td] of Object.entries(cells)) {
      const r = a.tasks[k];
      if (!r) { td.replaceChildren(); continue; }
      if (!r.model) { td.replaceChildren(el("span", { class: "hint", text: t("Bellek bilinmiyor; bilgisayarın belleğini girin.") })); continue; }
      td.replaceChildren(...[
        el("div", {}, el("code", { text: r.model }), " ",
          el("span", { class: "mini-tag " + (r.installed ? "ok" : "warn"), text: r.installed ? t("yüklü") : t("yüklü değil") }),
          r.tight ? el("span", { class: "mini-tag err", text: t("bellek dar") }) : null),
        el("div", { class: "hint", text: t(r.why) + (r.ctx ? " " + t(`Bağlam: ${nf.format(r.ctx)} belirteç.`) : "") }),
        r.pull ? el("div", { class: "hint" }, t("İndirmek için Terminal'de:") + " ", el("code", { text: r.pull })) : null,
        r.better ? el("div", { class: "hint", text: t(`Daha iyi sonuç için indirilebilir: ${r.better}`) }) : null,
        r.current === "cloud" ? el("div", { class: "hint", text: t("Şu an bulut sağlayıcı seçili: kayıt verisi bilgisayardan çıkar.") }) : null,
        r.current === "too_big" ? el("div", { class: "msg warn small", text: t("Seçili model bu bilgisayarın belleği için büyük: bilgisayar yavaşlayabilir ya da donabilir.") }) : null].filter(Boolean));
    }
  }

  return { node: root, load, addNode: addRoot, loadAdd };
}
