// Dil tespiti (araştırmanın Dil tespiti adımından açılır; ?research_id= yalnızca o araştırma). 4.2.1 sekmeler: Tarama (özet,
// hızlı modeller, yapay zekâ, desteklenmeyen dil) ve sonuçlar: Taranan eserler, Dahil edilenler, Dışlananlar. Sonuç
// sekmelerinde satırlar eser başına; sütunlar kaynağın bildirdiği dil, fastText, MillID, Lingua ve dil kararının en çok üç
// yapay zekâ modeli (api_languages.py); süzgeç, toplu ve satırda tek tek geçerli dil kararı.
(() => {
  const langNames = (() => { try { return new Intl.DisplayNames([LANG], { type: "language" }); } catch { return null; } })();
  const langName = (c) => { if (!c || c === "und") return "—"; try { return `${langNames?.of(c) || c} (${c})`; } catch { return c; } };
  const pct = (p) => (p == null ? "" : ` %${Math.round(p * 100)}`);

  // kayıt grubu (sonuç sekmelerinde ek koşul; Tarama sekmesinde taranacak liste)
  const LISTS = [["all", "Hepsi"], ["pending", "Karar bekleyenler (kaynakta dili yok)"], ["open", "Karar bekleyen farklılar"],
                 ["differs", "Tüm farklılar"], ["unknown", "Tespit edilemeyenler"], ["corrected", "Otomatik düzeltilenler"],
                 ["manual", "Elle seçilenler"], ["filled", "Dili tamamlananlar"], ["mixed", "Çok dilli"],
                 ["unsupported", "Dışlama adayları (kaynak dili İngilizce değil)"], ["excluded", "Desteklenmeyen dil olarak işaretli"]];
  // 4.2.1 sekmeler: tarama (araçları çalıştırma) ve sonuçlar (taranan, dahil edilen, dışlanan eserler)
  const TABS = [["scan", "Tarama"], ["scanned", "Taranan eserler"], ["included", "Dahil edilenler"], ["excluded", "Dışlananlar"]];
  const TAB_HELP = {
    scanned: "MillID, Lingua ya da bir yapay zekâ modeliyle taranmış eserler. Süzgeçle istediğiniz eserleri seçin; geçerli dili satırdaki menüden tek tek ya da aşağıdaki çubuktan toplu kaydedin.",
    included: "Taranmış eserlerden dahil olanlar: araştırmada havuzda kalanlar, kütüphanede geçerli dili desteklenen (İngilizce) eserler.",
    excluded: "Dil kararıyla dışlananlar (taranmış olsun olmasın): araştırmada bu sayfada geçerli dili İngilizce dışında kaydedilip havuzdan çıkanlar (h. Ön elemede dil ölçütüyle çıkanlar orada), kütüphanede geçerli dili desteklenmeyen ya da desteklenmeyen dil olarak işaretli eserler. Geçerli dili İngilizce kaydedilen eser Dahil edilenler'e geçer.",
  };
  const STATUS = { agree: "uyuşuyor", filled: "tamamlandı", corrected: "otomatik düzeltildi", disagree: "kaynak dili korundu",
                   unknown: "tespit edilemedi", manual: "elle seçildi" };
  const KIND_NOTE = { prob: "olasılık", claim: "model beyanı", none: "" };
  const ls = { tab: null, kind: "all", scanKind: "pending", q: "", page: 1, size: 50, checked: new Set(), data: null,
               filter: { conditions: [] }, all: false, cols: [], unscanned: false, counts: null };
  let judge = null;   // yapay zekâ taraması (ai-judge.js; yalnızca çalıştırma, sonuçlar sekmelerde)
  let excl = null;    // desteklenmeyen dil (yalnızca İngilizce)
  const researchScope = toolBackLink("language");   // başlığın üstüne "← Araştırmaya dön" de koyar
  const colName = (k) => { const c = ls.cols.find((x) => x.key === k); return c ? (c.label && c.label !== c.name ? `${t(c.label)} (${c.name})` : t(c.name)) : k; };
  const tools = () => ls.cols.filter((c) => c.key !== "source" && c.available);
  const setOf = () => (ls.tab === "scanned" && ls.unscanned ? null : ls.tab);
  const resetSel = () => { ls.page = 1; ls.checked.clear(); ls.all = false; };

  async function loadCounts() {
    try { ls.counts = await api("/api/languages/tabs", { research_id: researchScope }); } catch { ls.counts = ls.counts || {}; }
    drawTabs();
  }
  function drawTabs() {
    $("ptTabs").replaceChildren(...TABS.map(([k, label]) => {
      const n = k !== "scan" && ls.counts ? ls.counts[k] : null;
      const b = el("button", { type: "button", role: "tab", "aria-selected": String(k === ls.tab), "aria-pressed": String(k === ls.tab),
        text: t(label) + (n != null ? ` (${nf.format(n)})` : "") });
      b.addEventListener("click", () => { if (k === ls.tab) return; ls.tab = k; resetSel(); drawTabs(); drawPane(); });
      return b;
    }));
  }
  function refresh() { loadCounts(); if (ls.tab !== "scan") loadList(); }

  async function renderLanguage() {
    judge ||= aiJudge("lang", { researchId: researchScope, scanOnly: true, onApplied: () => loadCounts() });
    // desteklenmeyen dil kartının "Listede gör" / "Kayıtları gör"ü: o kayıt grubu, taranmış olsun olmasın
    excl ||= langExclusions({ researchId: researchScope, onApplied: () => refresh(), onShowList: (kind) => {
      ls.tab = "scanned"; ls.unscanned = true; ls.kind = kind;
      resetSel(); drawTabs(); drawPane();
    } });
    $("ptBody").replaceChildren(el("div", { class: "seg pt-tabs", role: "tablist", id: "ptTabs", "aria-label": t("Sekmeler") }),
      el("div", { id: "ptPane" }));
    await loadCounts();
    ls.tab ||= ls.counts?.scanned ? "scanned" : "scan";
    drawTabs();
    drawPane();
  }
  function drawPane() {
    if (ls.tab === "scan") return drawScan();
    $("ptPane").replaceChildren(
      el("p", { class: "hint", text: t(TAB_HELP[ls.tab]) }),
      aiCheckNote(),
      el("details", { class: "card lang-filter", id: "ptFilter" }),
      el("div", { class: "pt-tools", id: "ptTools" }),
      el("div", { class: "pt-tools lang-bulk", id: "ptBulk" }),
      el("div", { class: "lang-table", id: "ptTable" }),
      el("div", { class: "pager plain", id: "ptPager" }));
    const q = el("input", { type: "search", id: "ptQ", placeholder: t("Başlıkta ara"), value: ls.q, "aria-label": t("Başlıkta ara") });
    let qTimer = null;
    q.addEventListener("input", () => { clearTimeout(qTimer); qTimer = setTimeout(() => { ls.q = q.value.trim(); resetSel(); loadList(); }, 350); });
    const kind = el("select", { "aria-label": t("Kayıt grubu") }, ...LISTS.map(([k, l]) => el("option", { value: k, text: t(l), selected: k === ls.kind })));
    kind.addEventListener("change", () => { ls.kind = kind.value; resetSel(); loadList(); });
    const extra = [];
    if (ls.tab === "scanned") {
      const un = el("input", { type: "checkbox", checked: ls.unscanned });
      un.addEventListener("change", () => { ls.unscanned = un.checked; resetSel(); loadList(); });
      extra.push(el("label", { class: "chk", title: t("Kayıt grubundaki bütün eserler (yalnızca fastText ve kaynağın dili olanlar dahil)") }, un, " " + t("Taranmamışları da göster")));
    }
    $("ptTools").replaceChildren(q, el("label", { class: "hint", text: t("Kayıt grubu:") }), kind, ...extra);
    loadList();
  }
  async function drawScan() {
    $("ptPane").replaceChildren(el("p", { class: "hint", text: t("Yükleniyor…") }));
    let r;
    try { r = await api("/api/languages/report"); } catch (err) { return $("ptPane").replaceChildren(el("p", { class: "msg err", text: err.message })); }
    if (ls.tab !== "scan") return;
    const stat = (n, label, sub, kind) => {
      const c = el(kind ? "button" : "div", { class: "pt-stat card" + (kind ? " pt-click" : ""), type: kind ? "button" : null,
        title: kind ? t("Bu eserleri hızlı modellerle taranacak liste olarak seç") : null },
        el("b", { text: nf.format(n) }), el("span", { text: t(label) }), sub ? el("span", { class: "hint", text: sub }) : null);
      if (kind) c.addEventListener("click", () => { ls.scanKind = kind; drawVotes(); $("ptVotes").scrollIntoView({ behavior: "smooth", block: "center" }); });
      return c;
    };
    $("ptPane").replaceChildren(
      el("h2", { text: t("Özet (eser sayısı)") }),
      el("div", { class: "pt-stats" },
        stat(r.differs_works, "Kaynak dili ile tespit edilen dil farklı", t(`${nf.format(r.differs)} kayıt; ${nf.format(r.differs_open)} kayıtta karar bekliyor (kaynakta dili boş olanlar hariç)`), "differs"),
        stat(r.unknown_works, "Dil tespit edilemedi", t(`${nf.format(r.unknown)} kayıt (metin kısa ya da tahmin zayıf)`), "unknown"),
        stat(r.corrected_works + r.manual_works, "Düzeltme yapıldı", t(`otomatik ${nf.format(r.corrected)}, elle ${nf.format(r.manual)} kayıt`), "corrected"),
        stat(r.filled_works, "Dili tamamlandı", t(`${nf.format(r.filled)} kayıt (kaynakta dil yoktu)`), "filled"),
        stat(r.mixed_works, "Çok dilli", t(`${nf.format(r.mixed)} kayıt (özet ya da başlık birden çok dilde; İngilizce kısım çeviri sayılır)`), "mixed"),
        stat(r.unchecked + (r.outdated || 0), "Dil tespiti bekleyen kayıt",
          (r.outdated ? t(`${nf.format(r.outdated)} kayıt eski kuralla değerlendirildi; dil tespiti yeniden çalışınca güncellenir`) + " · " : "")
          + t(`toplam ${nf.format(r.records)} kayıt · model: ${r.model === "fasttext-lid176" ? "fastText lid.176" : "langdetect"}`))),
      el("h2", { text: t("Hızlı modellerle tarama") }),
      el("section", { class: "card lang-votes", id: "ptVotes" }),
      judge.node,
      excl.node);
    judge.load();
    excl.load();
    drawVotes();
  }

  // --- süzgeç: düz metinden (yapay zekâ, sabit şemaya çevrilir) ya da elle koşul ekleyerek; hazır süzgeçler ---
  function describe(c) {
    const ds = (xs) => xs.map(colName).join(", ");
    const lg = (x) => (x === "und" ? t("belirlenemedi") : langName(x));
    switch (c.type) {
      case "agree": return t(`${ds(c.detectors)} aynı dili diyor`);
      case "differ": return t(`${ds(c.detectors)} aynı dili demiyor`);
      case "lang": return c.op === "eq" ? t(`${colName(c.detector)} = ${lg(c.lang)}`) : t(`${colName(c.detector)}: ${lg(c.lang)} dışında belirlenmiş bir dil`);
      case "conf": return t(`${colName(c.detector)} ${c.op === "gte" ? "≥" : "<"} %${Math.round(c.value * 100)}`);
      case "count": return c.op === "eq" ? t(`En az ${c.min} araç ${lg(c.lang)} diyor`) : t(`En az ${c.min} araç ${lg(c.lang)} dışında bir dil diyor`);
      case "missing": return t(`${colName(c.detector)} ile taranmamış`);
      case "abstract": return c.value ? t("Özeti var") : t("Özeti yok");
      case "decided": return c.value ? t("Geçerli dili elle seçilmiş") : t("Geçerli dili seçilmemiş");
      default: return c.type;
    }
  }
  function presets() {
    const ai = ls.cols.filter((c) => c.kind === "claim");
    const have = (k) => ls.cols.some((c) => c.key === k && c.available);
    const out = [];
    if (ai[0]) out.push([`fastText ve ${ai[0].label} aynı, ${ai[0].label} ≥ %50`, [{ type: "agree", detectors: ["fasttext", ai[0].key] }, { type: "conf", detector: ai[0].key, op: "gte", value: 0.5 }]]);
    if (tools().length >= 2) out.push(["Bütün araçlar aynı dili diyor", [{ type: "agree", detectors: tools().map((c) => c.key) }]]);
    out.push(["En az 2 araç İngilizce dışı bir dil diyor", [{ type: "count", op: "ne", lang: "en", min: 2 }]]);
    if (have("millid") && have("lingua")) out.push(["Özeti yok, MillID ve Lingua aynı", [{ type: "abstract", value: false }, { type: "agree", detectors: ["millid", "lingua"] }]]);
    if (ai[0]) out.push([`fastText ile ${ai[0].label} farklı`, [{ type: "differ", detectors: ["fasttext", ai[0].key] }]]);
    if (have("millid")) out.push(["MillID ile taranmamış", [{ type: "missing", detector: "millid" }]]);
    return out;
  }
  function drawFilter() {
    const box = $("ptFilter");
    if (!box) return;
    const text = el("textarea", { id: "ptNl", rows: 2, maxlength: 600, placeholder: t("Örn.: fastText ve Model 1 sonuçları aynı olup Model 1 %50'nin üzerinde olan yayınları getir"), "aria-label": t("Düz metinle süzgeç") });
    const nlBtn = el("button", { type: "button", class: "secondary small", text: t("Süzgece çevir") });
    nlBtn.addEventListener("click", async () => {
      if (text.value.trim().length < 3) return toast("warn", t("Önce hangi yayınların seçileceğini yazın."));
      nlBtn.disabled = true;
      try {
        const r = await api("/api/languages/filter/parse", { text: text.value });
        ls.filter = r.filter; resetSel();
        toast("ok", t(`Süzgeç hazır (${r.model}); koşulları kontrol edin.`));
        loadList();
      } catch (err) { toast("err", err.message); } finally { nlBtn.disabled = false; }
    });
    const chips = ls.filter.conditions.map((c, i) => {
      const x = el("button", { type: "button", class: "ghost small", text: "×", title: t("Koşulu kaldır"), "aria-label": t("Koşulu kaldır") });
      x.addEventListener("click", () => { ls.filter.conditions.splice(i, 1); resetSel(); loadList(); });
      return el("span", { class: "chip lang-chip" }, describe(c), " ", x);
    });
    const pre = el("select", { "aria-label": t("Hazır süzgeç") }, el("option", { value: "", text: t("Hazır süzgeç…") }),
      ...presets().map(([l], i) => el("option", { value: String(i), text: t(l) })));
    pre.addEventListener("change", () => { if (pre.value === "") return; ls.filter = { conditions: structuredClone(presets()[Number(pre.value)][1]) }; resetSel(); loadList(); });
    const clear = el("button", { type: "button", class: "link small", text: t("Süzgeci temizle"), disabled: !ls.filter.conditions.length });
    clear.addEventListener("click", () => { ls.filter = { conditions: [] }; resetSel(); loadList(); });
    box.open ||= ls.filter.conditions.length > 0;
    box.replaceChildren(
      el("summary", { text: t("Süzgeç") + (ls.filter.conditions.length ? ` (${nf.format(ls.filter.conditions.length)})` : "") }),
      el("div", { class: "lang-nl" }, text, nlBtn),
      el("p", { class: "hint", text: t("Düz metin yapay zekâyla sabit bir süzgeç biçimine çevrilir (Görev yönlendirme'de “Dil karşılaştırmasında düz metinden süzgeç”; kayıt verisi gönderilmez). Sorguyu yapay zekâ yazmaz, yalnızca seçim yapılır: silme ya da değiştirme isteği “uygunsuz metin” olarak reddedilir. Çevrilen koşulları aşağıda kontrol edin; isterseniz koşulları elle ekleyin.") }),
      el("div", { class: "lang-chips" }, ...(chips.length ? chips : [el("span", { class: "hint", text: t("Koşul yok: listedeki bütün eserler.") })])),
      condForm(),
      el("div", { class: "rs-gap-edit" }, pre, clear));
  }
  function condForm() {
    const TYPES = [["agree", "Aynı dili diyor"], ["differ", "Aynı dili demiyor"], ["lang_eq", "Dil ="], ["lang_ne", "İngilizce dışı / başka dil"],
                   ["conf_gte", "Olasılık / beyan ≥"], ["conf_lt", "Olasılık / beyan <"], ["count_eq", "En az N araç bu dili diyor"],
                   ["count_ne", "En az N araç başka dil diyor"], ["missing", "Bu araçla taranmamış"], ["abs_y", "Özeti var"], ["abs_n", "Özeti yok"],
                   ["dec_y", "Geçerli dili elle seçilmiş"], ["dec_n", "Geçerli dili seçilmemiş"]];
    const type = el("select", { "aria-label": t("Koşul") }, ...TYPES.map(([v, l]) => el("option", { value: v, text: t(l) })));
    const avail = ls.cols.filter((c) => c.available);
    const det = el("select", { "aria-label": t("Araç") }, ...avail.map((c) => el("option", { value: c.key, text: colName(c.key) })));
    const multi = el("span", { class: "lang-multi" }, ...avail.map((c) => el("label", { class: "chk" },
      el("input", { type: "checkbox", value: c.key, checked: c.key === "fasttext" }), " " + colName(c.key))));
    const code = el("input", { maxlength: 8, value: "en", class: "lang-code", "aria-label": t("Dil kodu") });
    const num = el("input", { type: "number", min: 0, max: 100, value: 50, class: "lang-num", "aria-label": t("Yüzde") });
    const min = el("input", { type: "number", min: 1, max: 6, value: 2, class: "lang-num", "aria-label": t("Araç sayısı") });
    const add = el("button", { type: "button", class: "secondary small", text: t("Koşul ekle") });
    const sync = () => {
      const v = type.value;
      multi.hidden = !["agree", "differ"].includes(v);
      det.hidden = !/^(lang|conf|missing)/.test(v);
      code.hidden = !/^(lang|count)/.test(v);
      num.hidden = !v.startsWith("conf");
      min.hidden = !v.startsWith("count");
      for (const o of det.options) o.disabled = v.startsWith("conf") && o.value === "source";
      if (v.startsWith("conf") && det.value === "source") det.value = "fasttext";
    };
    type.addEventListener("change", sync); sync();
    add.addEventListener("click", () => {
      const v = type.value;
      let c;
      if (v === "agree" || v === "differ") c = { type: v, detectors: [...multi.querySelectorAll("input:checked")].map((x) => x.value) };
      else if (v.startsWith("lang")) c = { type: "lang", detector: det.value, op: v.endsWith("eq") ? "eq" : "ne", lang: code.value.trim() };
      else if (v.startsWith("conf")) c = { type: "conf", detector: det.value, op: v.endsWith("gte") ? "gte" : "lt", value: Number(num.value) / 100 };
      else if (v.startsWith("count")) c = { type: "count", op: v.endsWith("eq") ? "eq" : "ne", lang: code.value.trim(), min: Number(min.value) };
      else if (v === "missing") c = { type: "missing", detector: det.value };
      else if (v.startsWith("abs")) c = { type: "abstract", value: v === "abs_y" };
      else c = { type: "decided", value: v === "dec_y" };
      ls.filter.conditions.push(c); resetSel();
      loadList(true);
    });
    return el("div", { class: "rs-gap-edit lang-cond" }, type, det, multi, code, num, min, add);
  }

  // --- hızlı modellerle tarama (MillID, Lingua): seçilen kayıt grubundaki eserler ---
  async function drawVotes() {
    const box = $("ptVotes");
    if (!box) return;
    const pick = el("select", { "aria-label": t("Taranacak eserler") }, ...LISTS.filter(([k]) => k !== "excluded")
      .map(([k, l]) => el("option", { value: k, text: t(l), selected: k === ls.scanKind })));
    pick.addEventListener("change", () => { ls.scanKind = pick.value; drawVotes(); });
    box.replaceChildren(el("div", { class: "rs-gap-edit" }, el("label", { class: "hint", text: t("Taranacak eserler:") }), pick),
      el("p", { class: "hint", text: t("Sayılıyor…") }));
    let s;
    try { s = await api("/api/languages/votes/status", { kind: ls.scanKind, research_id: researchScope }); }
    catch (err) { box.replaceChildren(el("p", { class: "msg err", text: err.message })); return; }
    if (!box.isConnected) return;
    const names = s.detectors.filter((d) => d.key !== "fasttext").map((d) => d.name).join(", ");
    const go = el("button", { type: "button", class: "small", text: t(`Hızlı modellerle tara (${nf.format(s.missing)} eser)`), disabled: !s.missing || !names });
    const prog = el("div", { class: "msg task-progress", hidden: true });
    const follow = async (job) => { go.disabled = true; await followTaskBox(job, prog); loadCounts(); drawVotes(); };
    go.addEventListener("click", async () => {
      go.disabled = true;
      prog.hidden = false;
      prog.replaceChildren(el("span", { class: "hint", text: t("Görev başlatılıyor…") }));
      try { const r = await api("/api/languages/votes/run", { kind: ls.scanKind, research_id: researchScope }); follow(r.task); }
      catch (err) { toast("err", err.message); go.disabled = false; prog.hidden = true; }
    });
    box.replaceChildren(el("div", { class: "rs-gap-edit" }, el("label", { class: "hint", text: t("Taranacak eserler:") }), pick, go),
      el("p", { class: "hint", text: names ? t(`Bu gruptaki ${nf.format(s.works)} eserden ${nf.format(s.missing)} eser ${names} ile taranmadı (bilgisayarda çalışır, internete bağlanmaz). Sonuçlar Taranan eserler sekmesinde.`) : t("Hızlı dil modelleri bu kurulumda yok.") }), prog);
    if (s.task) follow(s.task);
  }

  // --- toplu karar: seçilen ya da süzgece uyan eserlerin geçerli dili ---
  async function drawBulk(total) {
    const box = $("ptBulk");
    if (!box) return;
    const allChk = el("input", { type: "checkbox", checked: ls.all });
    allChk.addEventListener("change", () => { ls.all = allChk.checked; ls.checked.clear(); loadList(); });
    const n = ls.all ? total : ls.checked.size;
    const src = el("select", { "aria-label": t("Geçerli dilin alınacağı yer") },
      ...ls.cols.filter((c) => c.available).map((c) => el("option", { value: c.key, text: t(`${colName(c.key)} sonucu`) })),
      el("option", { value: "code", text: t("Dil kodu…") }), el("option", { value: "reset", text: t("Otomatik sonuca dön") }));
    const code = el("input", { maxlength: 8, placeholder: t("dil kodu (ör. tr)"), class: "lang-code", hidden: true, "aria-label": t("Dil kodu") });
    src.addEventListener("change", () => { code.hidden = src.value !== "code"; });
    const save = el("button", { type: "button", class: "small", text: t("Kaydet"), disabled: !n });
    save.addEventListener("click", () => decideBulk(src, code, n));
    const undoBox = el("span", { class: "lang-undo" });
    box.replaceChildren(
      el("span", { class: "hint", text: t(`${nf.format(n)} eser seçili`) }),
      el("label", { class: "chk" }, allChk, " " + t(`Süzgece uyan tümünü seç (${nf.format(total)})`)),
      el("label", { class: "hint", text: t("Geçerli dil olarak kaydet:") }), src, code, save, undoBox);
    try {
      const b = (await api(`/api/languages/decide/batches${researchScope ? `?research_id=${researchScope}` : ""}`)).items[0];
      if (b) {
        const u = el("button", { type: "button", class: "link small", text: t(`Son toplu işlemi geri al (${b.label}: ${nf.format(b.works)} eser)`) });
        u.addEventListener("click", async () => {
          if (!(await confirmDialog({ title: t("Toplu işlemi geri al"), confirmText: t("Geri al"),
            message: t(`${new Date(b.at).toLocaleString(LANG)} tarihli toplu işlemden önceki hâle dönülecek: ${nf.format(b.works)} eserin (${nf.format(b.records)} kayıt) dili${b.research_id ? " ve araştırmadaki dil kararları" : ""}.`) }))) return;
          try { const r = await api("/api/languages/decide/undo", { batch: b.id }); toast("ok", t(`Geri alındı: ${nf.format(r.records)} kayıt.`)); refresh(); }
          catch (err) { toast("err", err.message); }
        });
        undoBox.replaceChildren(u);
      }
    } catch { /* geri alma listesi olmadan da çalışır */ }
  }
  // karar isteği; altın setten eser havuzdan çıkacaksa önce onay
  async function sendDecide(body, confirmGold = false) {
    const r = await api("/api/languages/decide", { ...body, confirm_gold: confirmGold });
    if (!r.needs_confirm) return r;
    if (await confirmDialog({ title: t("Altın setten eser havuzdan çıkacak"), confirmText: t("Yine de kaydet"), danger: true,
      message: t(`Altın setten ${nf.format(r.gold)} eser bu kararla havuzdan çıkacak: ${r.titles.join(" · ")}`) })) return sendDecide(body, true);
    return null;
  }
  const doneMsg = (r) => t(`${nf.format(r.works)} eser (${nf.format(r.records)} kayıt) kaydedildi`)
    + (researchScope ? t(`; ${nf.format(r.excluded)} eser havuzdan çıktı, ${nf.format(r.included)} eser havuzda.`) : ".");
  async function decideBulk(src, code, n) {
    const label = src.selectedOptions[0].textContent;
    if (src.value === "code" && !code.value.trim()) return toast("warn", t("Dil kodunu yazın (ör. en, tr, de)."));
    if (!(await confirmDialog({ title: t("Geçerli dili kaydet"), confirmText: t("Kaydet"),
      message: t(`${nf.format(n)} eserin geçerli dili “${label}${src.value === "code" ? ": " + code.value.trim() : ""}” olarak kaydedilecek (eserin bütün kayıtlarına; sonucu olmayan ya da belirlenemeyen eserler atlanır).`)
        + " " + (researchScope ? t("Bu araştırmada geçerli dili İngilizce dışında kaydedilen eserler havuzdan çıkar ve PRISMA'da “Dil uygun değil” satırına eklenir; İngilizce kaydedilenler havuzda kalır ya da havuza döner.") : t("Araştırmalar bu dili Dil tespiti adımında kullanır."))
        + " " + t("İşlem geri alınabilir.") }))) return;
    const body = { kind: ls.kind, q: ls.q || null, filter: ls.filter, set: setOf(), research_id: researchScope,
                   rids: ls.all ? [] : [...ls.checked], all: ls.all, source: src.value, code: src.value === "code" ? code.value.trim() : null };
    try {
      const r = await sendDecide(body);
      if (!r) return;
      toast("ok", doneMsg(r));
      resetSel();
      refresh();
    } catch (err) { toast("err", err.message); }
  }
  // satırda tek eser: araçların verdiği dillerden biri, İngilizce ya da otomatik sonuca dönüş
  function rowPick(x, cols, supported) {
    const langs = new Map();
    const add = (c, who) => { if (!c || c === "und") return; if (!langs.has(c)) langs.set(c, []); if (who && !langs.get(c).includes(who)) langs.get(c).push(who); };
    for (const c of x.cells.source?.list || []) add(c, t("Kaynaktan gelen"));
    for (const c of cols) if (c.key !== "source") add(x.cells[c.key]?.v, c.label || c.name);
    add("en", null);
    const verdict = (c) => (researchScope ? " → " + t(supported.includes(c) ? "dahil" : "dışla") : "");
    const s = el("select", { class: "lang-row-pick", "aria-label": t("Geçerli dili seç") }, el("option", { value: "", text: t("Geçerli dil…") }),
      ...[...langs].map(([c, who]) => el("option", { value: c, text: `${c.toUpperCase()}${who.length ? " · " + who.join(", ") : ""}${verdict(c)}` })),
      x.status === "manual" ? el("option", { value: "reset", text: t("Otomatik sonuca dön") }) : null);
    s.addEventListener("change", async () => {
      if (!s.value) return;
      s.disabled = true;
      try {
        const r = await sendDecide({ kind: "all", research_id: researchScope, rids: [x.rid], source: s.value === "reset" ? "reset" : "code",
                                     code: s.value === "reset" ? null : s.value });
        if (r) { toast("ok", s.value === "reset" ? t("Otomatik sonuca dönüldü.") : doneMsg(r)); ls.checked.delete(x.rid); refresh(); }
        else { s.value = ""; s.disabled = false; }
      } catch (err) { toast("err", err.message); s.value = ""; s.disabled = false; }
    });
    return s;
  }

  // --- tablo ---
  function cell(x, col) {
    const v = x.cells[col.key];
    if (col.key === "source") {
      const list = v?.list || [];
      return el("td", { class: "lang-cell" }, list.length ? list.map((c) => c.toUpperCase()).join(", ") : "—");
    }
    if (!v || v.v == null) return el("td", { class: "lang-cell hint", title: t("taranmadı") }, "·");
    const code = v.v === "und" ? "—" : v.v.toUpperCase();
    const tip = [v.t != null || v.tp != null ? `${t("Başlık")}: ${v.t ? v.t.toUpperCase() : "—"}${pct(v.tp)}` : null,
      v.a != null || v.ap != null ? `${t("Özet")}: ${v.a ? v.a.toUpperCase() : "—"}${pct(v.ap)}` : null,
      col.kind ? t(KIND_NOTE[col.kind] || "") : null, v.why || null].filter(Boolean).join(" · ");
    const cls = v.v === "und" ? "todo" : v.v === "en" ? "ok" : "warn";
    return el("td", { class: "lang-cell", title: tip || null }, el("span", { class: "mini-tag " + cls, text: code }),
      v.c != null ? el("span", { class: "hint", text: pct(v.c) }) : null);
  }
  async function loadList(fromForm = false) {
    const tab = ls.tab;
    let d;
    try {
      d = await api("/api/languages/compare", { kind: ls.kind, q: ls.q || null, filter: ls.filter, set: setOf(), research_id: researchScope,
        page: ls.page, page_size: ls.size });
    } catch (err) {
      if (fromForm) { ls.filter.conditions.pop(); toast("err", err.message); return; }
      return $("ptTable")?.replaceChildren(el("p", { class: "msg err", text: err.message }));
    }
    if (tab !== ls.tab || !$("ptTable")) return;   // bu arada sekme değişti
    ls.data = d; ls.cols = d.columns; ls.filter = d.filter;
    drawFilter();
    drawBulk(d.total);
    const cols = d.columns.filter((c) => c.available);
    const all = el("input", { type: "checkbox", "aria-label": t("Sayfadakileri seç"), disabled: ls.all });
    all.checked = ls.all || (d.items.length > 0 && d.items.every((x) => ls.checked.has(x.rid)));
    all.addEventListener("change", () => { for (const x of d.items) all.checked ? ls.checked.add(x.rid) : ls.checked.delete(x.rid); drawBulk(d.total); loadRows(); });
    const loadRows = () => { for (const cb of $("ptTable").querySelectorAll("input.lang-pick")) cb.checked = ls.all || ls.checked.has(Number(cb.dataset.rid)); };
    const pool = (x) => (x.pool_state === "in" ? el("span", { class: "mini-tag ok", text: t("havuzda") })
      : x.pool_state === "out" ? el("span", { class: "mini-tag warn", text: t("dışlandı") }) : null);
    const rows = d.items.map((x) => {
      const cb = el("input", { type: "checkbox", class: "lang-pick", "data-rid": String(x.rid), "aria-label": t("Seç"), disabled: ls.all });
      cb.checked = ls.all || ls.checked.has(x.rid);
      cb.addEventListener("change", () => { cb.checked ? ls.checked.add(x.rid) : ls.checked.delete(x.rid); drawBulk(d.total); });
      return el("tr", {},
        el("td", {}, cb),
        el("td", { class: "pt-title" }, el("a", { href: `/library?record=${x.rid}`, text: x.title || t("(başlıksız)") }),
          el("span", { class: "hint", text: ` · ${x.year || "—"} · ${x.source}${x.has_abstract ? "" : " · " + t("özet yok")}` }),
          x.mixed ? el("span", { class: "hint", text: " · " + t("çok dilli:") + " " + Object.entries(x.mixed).map(([c, v]) => `${c} %${Math.round(v * 100)}`).join(", ") }) : null),
        ...cols.map((c) => cell(x, c)),
        el("td", { class: "lang-valid" }, el("div", {}, langName(x.language), x.status === "manual"
          ? el("span", { class: "hint", text: ` · ${t("elle")}${x.decided_by ? ` (${colName(x.decided_by)})` : ""}` })
          : el("span", { class: "hint", text: ` · ${t(STATUS[x.status] || x.status)}` }), " ", pool(x)),
          rowPick(x, cols, d.supported || ["en"])));
    });
    const head = (c) => el("th", { title: c.note ? t(c.note) : null }, c.label && c.label !== c.name ? el("div", { text: t(c.label) }) : null,
      el("div", { text: t(c.name) }), KIND_NOTE[c.kind] ? el("div", { class: "hint", text: t(KIND_NOTE[c.kind]) }) : null);
    $("ptTable").replaceChildren(
      el("p", { class: "hint", text: t("Sütunlar: kaynağın bildirdiği dil, fastText, MillID, Lingua ve dil kararı için seçilen yapay zekâ modelleri (Model 1–3). Yerleşik modellerin yüzdesi olasılık, yapay zekânınki modelin kendi beyanıdır; ikisi doğrudan karşılaştırılamaz. Hücrenin üzerine gelince başlığın ve özetin sonucu ayrı görünür.") }),
      d.items.length ? el("div", { class: "lang-scroll" }, el("table", {},
        el("thead", {}, el("tr", {}, el("th", {}, all), el("th", { text: t("Başlık") }), ...cols.map(head), el("th", { text: t("Geçerli dil") }))),
        el("tbody", {}, ...rows))) : el("p", { class: "hint", text: t("Bu sekmede eser yok.") }));
    const pages = Math.max(1, Math.ceil(d.total / ls.size));
    const nav = (label, page, disabled) => {
      const b = el("button", { type: "button", class: "secondary small", text: label, disabled });
      b.addEventListener("click", () => { ls.page = page; loadList(); });
      return b;
    };
    $("ptPager").replaceChildren(nav("‹", ls.page - 1, ls.page <= 1),
      el("span", { class: "hint", text: t(`Sayfa ${nf.format(ls.page)} / ${nf.format(pages)} · ${nf.format(d.total)} eser`) }),
      nav("›", ls.page + 1, ls.page >= pages));
  }

  renderLanguage();
})();
