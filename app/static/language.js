// Dil tespiti: rapor ve elle düzeltme (araştırmanın Dil tespiti adımından açılır; ?research_id= yalnızca o araştırma).
(() => {
  const langNames = (() => { try { return new Intl.DisplayNames([LANG], { type: "language" }); } catch { return null; } })();
  const langName = (c) => { if (!c || c === "und") return "—"; try { return `${langNames?.of(c) || c} (${c})`; } catch { return c; } };

  const LISTS = [["open", "Karar bekleyen farklılar"], ["differs", "Tüm farklılar"], ["unknown", "Tespit edilemeyenler"],
                 ["corrected", "Otomatik düzeltilenler"], ["manual", "Elle seçilenler"], ["filled", "Dili tamamlananlar"], ["mixed", "Çok dilli"], ["ai", "Yapay zekâ önerileri"],
                 ["unsupported", "Dışlama adayları (kaynak dili İngilizce değil)"], ["excluded", "Dışlananlar (desteklenmeyen dil)"]];
  const STATUS = { agree: "uyuşuyor", filled: "tamamlandı", corrected: "otomatik düzeltildi", disagree: "kaynak dili korundu",
                   unknown: "tespit edilemedi", manual: "elle seçildi" };
  const ls = { kind: "open", q: "", page: 1, size: 50, checked: new Set(), data: null, aiCat: null, aiBasis: null };
  let judge = null;   // yapay zekâ dil önerileri (ai-judge.js); sonuç tablosundan listeye geçiş
  let excl = null;    // desteklenmeyen dil (yalnızca İngilizce)
  const researchScope = toolBackLink("language");
  if (researchScope) {
    $("scopeNote").replaceChildren(el("a", { href: `/research?p=${researchScope}&step=language`, text: t("Araştırmaya dön") }));
    $("scopeNote").hidden = false;
  }
  async function renderLanguage() {
    judge ||= aiJudge("lang", { researchId: researchScope, onApplied: () => renderLanguage(), onPick: (cat, basis) => {
      ls.kind = "ai"; ls.aiCat = cat; ls.aiBasis = basis; ls.page = 1; ls.checked.clear(); loadList();
      $("ptList").scrollIntoView({ behavior: "smooth" });
    } });
    judge.load();
    excl ||= langExclusions({ researchId: researchScope, onApplied: () => renderLanguage(), onShowList: (kind, cat) => {
      ls.kind = kind; ls.aiCat = cat; ls.aiBasis = null; ls.page = 1; ls.checked.clear(); loadList();
      $("ptList").scrollIntoView({ behavior: "smooth" });
    } });
    excl.load();
    let r;
    try { r = await api("/api/languages/report"); } catch (err) { return $("ptBody").replaceChildren(el("p", { class: "msg err", text: err.message })); }
    const stat = (n, label, sub, kind) => {
      const c = el(kind ? "button" : "div", { class: "pt-stat card" + (kind ? " pt-click" : ""), type: kind ? "button" : null },
        el("b", { text: nf.format(n) }), el("span", { text: t(label) }), sub ? el("span", { class: "hint", text: sub }) : null);
      if (kind) c.addEventListener("click", () => { ls.kind = kind; ls.page = 1; ls.checked.clear(); loadList(); $("ptList").scrollIntoView({ behavior: "smooth" }); });
      return c;
    };
    $("ptBody").replaceChildren(
      el("h2", { text: t("Rapor (eser sayısı)") }),
      el("div", { class: "pt-stats" },
        stat(r.differs_works, "Kaynak dili ile tespit edilen dil farklı", t(`${nf.format(r.differs)} kayıt; ${nf.format(r.differs_open)} kayıtta karar bekliyor (kaynakta dili boş olanlar hariç)`), "differs"),
        stat(r.unknown_works, "Dil tespit edilemedi", t(`${nf.format(r.unknown)} kayıt (metin kısa ya da tahmin zayıf)`), "unknown"),
        stat(r.corrected_works + r.manual_works, "Düzeltme yapıldı", t(`otomatik ${nf.format(r.corrected)}, elle ${nf.format(r.manual)} kayıt`), "corrected"),
        stat(r.filled_works, "Dili tamamlandı", t(`${nf.format(r.filled)} kayıt (kaynakta dil yoktu)`), "filled"),
        stat(r.mixed_works, "Çok dilli", t(`${nf.format(r.mixed)} kayıt (özet ya da başlık birden çok dilde; İngilizce kısım çeviri sayılır)`), "mixed"),
        stat(r.unchecked + (r.outdated || 0), "Dil tespiti bekleyen kayıt",
          (r.outdated ? t(`${nf.format(r.outdated)} kayıt eski kuralla değerlendirildi; dil tespiti yeniden çalışınca güncellenir`) + " · " : "")
          + t(`toplam ${nf.format(r.records)} kayıt · model: ${r.model === "fasttext-lid176" ? "fastText lid.176" : "langdetect"}`))),
      excl.node,
      judge.node,
      el("h2", { id: "ptList", text: t("Kayıtlar ve elle düzeltme") }),
      el("div", { class: "seg pt-kinds", role: "group", id: "ptKinds" }),
      el("div", { class: "pt-tools" },
        el("input", { type: "search", id: "ptQ", placeholder: t("Başlıkta ara"), value: ls.q }),
        el("span", { class: "hint", id: "ptSel" }),
        el("button", { type: "button", class: "secondary small", id: "ptSource", text: t("Kaynak dilini kullan") }),
        el("button", { type: "button", class: "secondary small", id: "ptDetected", text: t("Tespit edileni kullan") }),
        el("input", { id: "ptCode", maxlength: 8, placeholder: t("dil kodu (ör. tr)"), "aria-label": t("Dil kodu") }),
        el("button", { type: "button", class: "secondary small", id: "ptCodeBtn", text: t("Uygula") }),
        el("button", { type: "button", class: "ghost small", id: "ptReset", text: t("Otomatik sonuca dön") })),
      el("div", { class: "lang-table", id: "ptTable" }),
      el("div", { class: "pager plain", id: "ptPager" }));
    let qTimer = null;
    $("ptQ").addEventListener("input", () => { clearTimeout(qTimer); qTimer = setTimeout(() => { ls.q = $("ptQ").value.trim(); ls.page = 1; loadList(); }, 350); });
    const bulk = (choice) => async () => {
      const ids = [...ls.checked];
      if (!ids.length) return toast("warn", t("Önce kayıt işaretleyin."));
      const code = choice === "code" ? $("ptCode").value.trim() : null;
      if (choice === "code" && !code) return toast("warn", t("Dil kodunu yazın (ör. en, tr, de)."));
      await setLang(ids, choice, code);
    };
    $("ptSource").addEventListener("click", bulk("source"));
    $("ptDetected").addEventListener("click", bulk("detected"));
    $("ptCodeBtn").addEventListener("click", bulk("code"));
    $("ptReset").addEventListener("click", bulk("reset"));
    loadList();
  }
  // satırda yapay zekâ önerisine göre tut / dışla; dışlananlar listesinde geri al
  function aiActs(x, j) {
    const btn = (label, fn) => { const b = el("button", { type: "button", class: "link small", text: t(label) }); b.addEventListener("click", fn); return b; };
    if (ls.kind === "excluded") return [btn("Geri al", async () => {
      try { await api("/api/languages/exclusions/undo", { record_ids: [x.id] }); toast("ok", t("Dışlama geri alındı.")); renderLanguage(); } catch (err) { toast("err", err.message); }
    })];
    if (!j || !j.data?.action) return [];
    const out = [];
    if (j.value && j.value !== x.language) out.push(btn(`Tut (${j.value.toUpperCase()})`, () => judge.applyOne(x.id, "keep")));
    out.push(btn("Dışla", () => judge.applyOne(x.id, "exclude")));
    return out;
  }
  async function setLang(ids, choice, code) {
    try {
      const r = await api("/api/languages/set", { record_ids: ids, choice, code });
      toast("ok", t(`${nf.format(ids.length)} kayıt güncellendi; ${nf.format(r.changed)} kaydın dili değişti.`));
      ls.checked.clear();
      renderLanguage();
    } catch (err) { toast("err", err.message); }
  }
  async function loadList() {
    $("ptKinds").replaceChildren(...LISTS.map(([k, label]) => {
      const b = el("button", { type: "button", "aria-pressed": String(k === ls.kind), text: t(label) });
      b.addEventListener("click", () => { ls.kind = k; ls.page = 1; ls.checked.clear(); ls.aiCat = ls.aiBasis = null; loadList(); });
      return b;
    }));
    const p = new URLSearchParams({ kind: ls.kind, page: ls.page, page_size: ls.size });
    if (ls.kind === "ai" && ls.aiCat) p.set("ai_cat", ls.aiCat);
    if (ls.kind === "ai" && ls.aiBasis) p.set("ai_basis", ls.aiBasis);
    if (ls.q) p.set("q", ls.q);
    let d;
    try { d = await api(`/api/languages/list?${p}`); } catch (err) { return $("ptTable").replaceChildren(el("p", { class: "msg err", text: err.message })); }
    ls.data = d;
    const tg = await judge.tags(d.items.map((x) => String(x.id)));
    const syncSel = () => { $("ptSel").textContent = t(`${nf.format(ls.checked.size)} kayıt işaretli`); };
    const all = el("input", { type: "checkbox", "aria-label": t("Sayfadakileri seç") });
    all.checked = d.items.length > 0 && d.items.every((x) => ls.checked.has(x.id));
    all.addEventListener("change", () => { for (const x of d.items) all.checked ? ls.checked.add(x.id) : ls.checked.delete(x.id); loadList(); });
    const rows = d.items.map((x) => {
      const cb = el("input", { type: "checkbox", "aria-label": t("Seç") });
      cb.checked = ls.checked.has(x.id);
      cb.addEventListener("change", () => { cb.checked ? ls.checked.add(x.id) : ls.checked.delete(x.id); syncSel(); });
      const act = (label, choice, disabled) => {
        const b = el("button", { type: "button", class: "link small", text: t(label), disabled: !!disabled });
        b.addEventListener("click", () => setLang([x.id], choice));
        return b;
      };
      return el("tr", {},
        el("td", {}, cb),
        el("td", { class: "pt-title" }, el("a", { href: `/library?record=${x.id}`, text: x.title || t("(başlıksız)") }),
          el("span", { class: "hint", text: ` · ${x.year || "—"} · ${x.source}${x.has_abstract ? "" : " · " + t("özet yok")}` })),
        el("td", { text: langName(x.declared) }),
        el("td", {}, x.detected === "und" ? "—" : `${langName(x.detected)} %${Math.round((x.confidence || 0) * 100)}`,
          x.mixed ? el("span", { class: "hint", text: " · " + t("çok dilli:") + " " + Object.entries(x.mixed).map(([c, v]) => `${c} %${Math.round(v * 100)}`).join(", ") }) : null),
        el("td", { text: langName(x.language) }),
        el("td", { text: t(STATUS[x.status] || x.status) }),
        el("td", { class: "pt-ai" }, judge.tag(tg[x.id]), ...aiActs(x, tg[x.id])),
        el("td", { class: "pt-acts" }, act("Kaynak dili", "source", !x.declared), act("Tespit edilen", "detected", x.detected === "und"),
          x.status === "manual" ? act("Otomatiğe dön", "reset") : null));
    });
    $("ptTable").replaceChildren(d.items.length ? el("table", {},
      el("thead", {}, el("tr", {}, el("th", {}, all), ...["Başlık", "Kaynak dili", "Tespit edilen", "Kaydın dili", "Durum", "Yapay zekâ", ""].map((h) => el("th", { text: t(h) })))),
      el("tbody", {}, ...rows)) : el("p", { class: "hint", text: t("Bu listede kayıt yok.") }));
    syncSel();
    const pages = Math.max(1, Math.ceil(d.total / ls.size));
    const nav = (label, page, disabled) => {
      const b = el("button", { type: "button", class: "secondary small", text: label, disabled });
      b.addEventListener("click", () => { ls.page = page; loadList(); });
      return b;
    };
    $("ptPager").replaceChildren(nav("‹", ls.page - 1, ls.page <= 1),
      el("span", { class: "hint", text: t(`Sayfa ${nf.format(ls.page)} / ${nf.format(pages)} · ${nf.format(d.total)} kayıt`) }),
      nav("›", ls.page + 1, ls.page >= pages));
  }

  renderLanguage();
})();
