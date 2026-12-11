// Dil tespiti: rapor, araçların karşılaştırması, süzgeç ve toplu geçerli dil kararı (araştırmanın Dil tespiti adımından
// açılır; ?research_id= yalnızca o araştırma). 4.1.11: satırlar eser başına; sütunlar kaynağın bildirdiği dil, fastText,
// MillID, Lingua ve dil kararının en çok üç yapay zekâ modeli (api_languages.py).
(() => {
  const langNames = (() => { try { return new Intl.DisplayNames([LANG], { type: "language" }); } catch { return null; } })();
  const langName = (c) => { if (!c || c === "und") return "—"; try { return `${langNames?.of(c) || c} (${c})`; } catch { return c; } };
  const pct = (p) => (p == null ? "" : ` %${Math.round(p * 100)}`);

  const LISTS = [["pending", "Karar bekleyenler (kaynakta dili yok)"], ["open", "Karar bekleyen farklılar"], ["differs", "Tüm farklılar"],
                 ["unknown", "Tespit edilemeyenler"], ["corrected", "Otomatik düzeltilenler"], ["manual", "Elle seçilenler"],
                 ["filled", "Dili tamamlananlar"], ["mixed", "Çok dilli"], ["ai", "Yapay zekâ önerileri"],
                 ["unsupported", "Dışlama adayları (kaynak dili İngilizce değil)"], ["excluded", "Dışlananlar (desteklenmeyen dil)"], ["all", "Hepsi"]];
  const STATUS = { agree: "uyuşuyor", filled: "tamamlandı", corrected: "otomatik düzeltildi", disagree: "kaynak dili korundu",
                   unknown: "tespit edilemedi", manual: "elle seçildi" };
  const KIND_NOTE = { prob: "olasılık", claim: "model beyanı", none: "" };
  const ls = { kind: "pending", q: "", page: 1, size: 50, checked: new Set(), data: null,
               filter: { conditions: [] }, all: false, cols: [] };
  let judge = null;   // yapay zekâ dil önerileri (ai-judge.js)
  let excl = null;    // desteklenmeyen dil (yalnızca İngilizce)
  const researchScope = toolBackLink("language");
  if (researchScope) {
    $("scopeNote").replaceChildren(el("a", { href: `/research?p=${researchScope}&step=language`, text: t("Araştırmaya dön") }));
    $("scopeNote").hidden = false;
  }
  const colName = (k) => { const c = ls.cols.find((x) => x.key === k); return c ? (c.label && c.label !== c.name ? `${t(c.label)} (${c.name})` : t(c.name)) : k; };
  const tools = () => ls.cols.filter((c) => c.key !== "source" && c.available);

  async function renderLanguage() {
    judge ||= aiJudge("lang", { researchId: researchScope, onApplied: () => renderLanguage(), onModel: () => { if (ls.kind === "ai") loadList(); } });
    judge.load();
    excl ||= langExclusions({ researchId: researchScope, onApplied: () => renderLanguage(), onShowList: (kind) => {
      ls.kind = kind; ls.page = 1; ls.checked.clear(); loadList();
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
      el("h2", { id: "ptList", text: t("Karşılaştırma ve toplu karar") }),
      el("p", { class: "hint", text: t("Her satır bir eserdir. Sütunlar: kaynağın bildirdiği dil, fastText (dil tespitinin sonucu), MillID ve Lingua (kısa metinde güçlü yerleşik modeller; internete bağlanmaz) ve Admin > Ayarlar > Yapay zekâ > Görev yönlendirme'de dil kararı için seçilen en çok üç yapay zekâ modeli. Yerleşik modellerin yüzdesi olasılıktır, yapay zekânınki modelin kendi beyanıdır (ölçülmüş bir olasılık değildir); ikisi doğrudan karşılaştırılamaz. Hücrede eserin tek sonucu yazar (yerleşik modellerde özetin dili, özet yoksa başlığın; yapay zekâda başlık ya da özetten İngilizce olmayan dil, yoksa İngilizce); üzerine gelince başlığın ve özetin sonucu ayrı görünür.") }),
      aiCheckNote(),
      el("div", { id: "ptVotes", class: "lang-votes" }),
      el("section", { class: "card lang-filter", id: "ptFilter" }),
      el("div", { class: "seg pt-kinds", role: "group", id: "ptKinds" }),
      el("div", { class: "pt-tools" },
        el("input", { type: "search", id: "ptQ", placeholder: t("Başlıkta ara"), value: ls.q })),
      el("div", { class: "pt-tools lang-bulk", id: "ptBulk" }),
      el("div", { class: "lang-table", id: "ptTable" }),
      el("div", { class: "pager plain", id: "ptPager" }));
    let qTimer = null;
    $("ptQ").addEventListener("input", () => { clearTimeout(qTimer); qTimer = setTimeout(() => { ls.q = $("ptQ").value.trim(); ls.page = 1; ls.checked.clear(); ls.all = false; loadList(); }, 350); });
    loadList();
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
        ls.filter = r.filter; ls.page = 1; ls.checked.clear(); ls.all = false;
        toast("ok", t(`Süzgeç hazır (${r.model}); koşulları kontrol edin.`));
        loadList();
      } catch (err) { toast("err", err.message); } finally { nlBtn.disabled = false; }
    });
    const chips = ls.filter.conditions.map((c, i) => {
      const x = el("button", { type: "button", class: "ghost small", text: "×", title: t("Koşulu kaldır"), "aria-label": t("Koşulu kaldır") });
      x.addEventListener("click", () => { ls.filter.conditions.splice(i, 1); ls.page = 1; ls.checked.clear(); ls.all = false; loadList(); });
      return el("span", { class: "chip lang-chip" }, describe(c), " ", x);
    });
    const pre = el("select", { "aria-label": t("Hazır süzgeç") }, el("option", { value: "", text: t("Hazır süzgeç…") }),
      ...presets().map(([l], i) => el("option", { value: String(i), text: t(l) })));
    pre.addEventListener("change", () => { if (pre.value === "") return; ls.filter = { conditions: structuredClone(presets()[Number(pre.value)][1]) }; ls.page = 1; ls.checked.clear(); ls.all = false; loadList(); });
    const clear = el("button", { type: "button", class: "link small", text: t("Süzgeci temizle"), disabled: !ls.filter.conditions.length });
    clear.addEventListener("click", () => { ls.filter = { conditions: [] }; ls.page = 1; ls.checked.clear(); ls.all = false; loadList(); });
    box.replaceChildren(
      el("h3", { text: t("Süzgeç") }),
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
      ls.filter.conditions.push(c); ls.page = 1; ls.checked.clear(); ls.all = false;
      loadList(true);
    });
    return el("div", { class: "rs-gap-edit lang-cond" }, type, det, multi, code, num, min, add);
  }

  // --- hızlı modellerle tarama (MillID, Lingua): listedeki eserler ---
  async function drawVotes() {
    const box = $("ptVotes");
    if (!box) return;
    let s;
    try { s = await api("/api/languages/votes/status", { kind: ls.kind === "ai" ? "pending" : ls.kind, q: ls.q || null, research_id: researchScope }); }
    catch (err) { box.replaceChildren(el("p", { class: "msg err", text: err.message })); return; }
    const names = s.detectors.filter((d) => d.key !== "fasttext").map((d) => d.name).join(", ");
    const go = el("button", { type: "button", class: "secondary small", text: t(`Hızlı modellerle tara (${nf.format(s.missing)} eser)`), disabled: !s.missing || !names });
    const prog = el("div", { class: "msg task-progress", hidden: true });
    const follow = async (job) => { go.disabled = true; await followTaskBox(job, prog); drawVotes(); loadList(); };
    go.addEventListener("click", async () => {
      go.disabled = true;
      prog.hidden = false;
      prog.replaceChildren(el("span", { class: "hint", text: t("Görev başlatılıyor…") }));
      try { const r = await api("/api/languages/votes/run", { kind: ls.kind === "ai" ? "pending" : ls.kind, q: ls.q || null, research_id: researchScope }); follow(r.task); }
      catch (err) { toast("err", err.message); go.disabled = false; prog.hidden = true; }
    });
    box.replaceChildren(el("div", { class: "rs-gap-edit" },
      el("span", { class: "hint", text: names ? t(`Bu listedeki ${nf.format(s.works)} eserden ${nf.format(s.missing)} eser ${names} ile taranmadı (bilgisayarda çalışır, internete bağlanmaz).`) : t("Hızlı dil modelleri bu kurulumda yok.") }), go), prog);
    if (s.task) follow(s.task);
  }

  // --- toplu karar: seçilen ya da süzgece uyan eserlerin geçerli dili ---
  async function drawBulk(total) {
    const box = $("ptBulk");
    const allChk = el("input", { type: "checkbox", checked: ls.all });
    allChk.addEventListener("change", () => { ls.all = allChk.checked; ls.checked.clear(); loadList(); });
    const n = ls.all ? total : ls.checked.size;
    const src = el("select", { "aria-label": t("Geçerli dilin alınacağı yer") },
      ...ls.cols.filter((c) => c.available).map((c) => el("option", { value: c.key, text: t(`${colName(c.key)} sonucu`) })),
      el("option", { value: "code", text: t("Dil kodu…") }), el("option", { value: "reset", text: t("Otomatik sonuca dön") }));
    const code = el("input", { maxlength: 8, placeholder: t("dil kodu (ör. tr)"), class: "lang-code", hidden: true, "aria-label": t("Dil kodu") });
    src.addEventListener("change", () => { code.hidden = src.value !== "code"; });
    const save = el("button", { type: "button", class: "small", text: t("Kaydet"), disabled: !n });
    save.addEventListener("click", () => decide(src, code, n));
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
          try { const r = await api("/api/languages/decide/undo", { batch: b.id }); toast("ok", t(`Geri alındı: ${nf.format(r.records)} kayıt.`)); renderLanguage(); }
          catch (err) { toast("err", err.message); }
        });
        undoBox.replaceChildren(u);
      }
    } catch { /* geri alma listesi olmadan da çalışır */ }
  }
  async function decide(src, code, n, confirmGold = false) {
    const label = src.selectedOptions[0].textContent;
    if (src.value === "code" && !code.value.trim()) return toast("warn", t("Dil kodunu yazın (ör. en, tr, de)."));
    if (!confirmGold && !(await confirmDialog({ title: t("Geçerli dili kaydet"), confirmText: t("Kaydet"),
      message: t(`${nf.format(n)} eserin geçerli dili “${label}${src.value === "code" ? ": " + code.value.trim() : ""}” olarak kaydedilecek (eserin bütün kayıtlarına; sonucu olmayan ya da belirlenemeyen eserler atlanır).`)
        + " " + (researchScope ? t("Bu araştırmada geçerli dili İngilizce dışında kaydedilen eserler havuzdan çıkar ve PRISMA'da “Dil uygun değil” satırına eklenir; İngilizce kaydedilenler havuzda kalır ya da havuza döner.") : t("Araştırmalar bu dili Dil tespiti adımında kullanır."))
        + " " + t("İşlem geri alınabilir.") }))) return;
    const body = { kind: ls.kind, q: ls.q || null, filter: ls.filter, research_id: researchScope, ai_provider: judge?.model() || null,
                   rids: ls.all ? [] : [...ls.checked], all: ls.all,
                   source: src.value, code: src.value === "code" ? code.value.trim() : null, confirm_gold: confirmGold };
    try {
      const r = await api("/api/languages/decide", body);
      if (r.needs_confirm) {
        if (await confirmDialog({ title: t("Altın setten eser havuzdan çıkacak"), confirmText: t("Yine de kaydet"), danger: true,
          message: t(`Altın setten ${nf.format(r.gold)} eser bu kararla havuzdan çıkacak: ${r.titles.join(" · ")}`) })) return decide(src, code, n, true);
        return;
      }
      toast("ok", t(`${nf.format(r.works)} eser (${nf.format(r.records)} kayıt) kaydedildi`) + (researchScope ? t(`; ${nf.format(r.excluded)} eser havuzdan çıktı, ${nf.format(r.included)} eser havuzda.`) : "."));
      ls.checked.clear(); ls.all = false;
      renderLanguage();
    } catch (err) { toast("err", err.message); }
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
    $("ptKinds").replaceChildren(...LISTS.map(([k, label]) => {
      const b = el("button", { type: "button", "aria-pressed": String(k === ls.kind), text: t(label) });
      b.addEventListener("click", () => { ls.kind = k; ls.page = 1; ls.checked.clear(); ls.all = false; loadList(); drawVotes(); });
      return b;
    }));
    let d;
    try {
      d = await api("/api/languages/compare", { kind: ls.kind, q: ls.q || null, filter: ls.filter, research_id: researchScope,
        ai_provider: judge?.model() || null, page: ls.page, page_size: ls.size });
    } catch (err) {
      if (fromForm) { ls.filter.conditions.pop(); toast("err", err.message); return; }
      return $("ptTable").replaceChildren(el("p", { class: "msg err", text: err.message }));
    }
    const first = !ls.cols.length;
    ls.data = d; ls.cols = d.columns; ls.filter = d.filter;
    drawFilter();
    if (first) drawVotes();
    drawBulk(d.total);
    const cols = d.columns.filter((c) => c.available);
    const all = el("input", { type: "checkbox", "aria-label": t("Sayfadakileri seç"), disabled: ls.all });
    all.checked = ls.all || (d.items.length > 0 && d.items.every((x) => ls.checked.has(x.rid)));
    all.addEventListener("change", () => { for (const x of d.items) all.checked ? ls.checked.add(x.rid) : ls.checked.delete(x.rid); drawBulk(d.total); loadRows(); });
    const loadRows = () => { for (const cb of $("ptTable").querySelectorAll("input.lang-pick")) cb.checked = ls.all || ls.checked.has(Number(cb.dataset.rid)); };
    const rows = d.items.map((x) => {
      const cb = el("input", { type: "checkbox", class: "lang-pick", "data-rid": String(x.rid), "aria-label": t("Seç"), disabled: ls.all });
      cb.checked = ls.all || ls.checked.has(x.rid);
      cb.addEventListener("change", () => { cb.checked ? ls.checked.add(x.rid) : ls.checked.delete(x.rid); drawBulk(d.total); });
      const reset = x.status === "manual" ? el("button", { type: "button", class: "link small", text: t("Otomatiğe dön") }) : null;
      reset?.addEventListener("click", async () => {
        try { await api("/api/languages/decide", { kind: "all", research_id: researchScope, rids: [x.rid], source: "reset" }); toast("ok", t("Otomatik sonuca dönüldü.")); renderLanguage(); }
        catch (err) { toast("err", err.message); }
      });
      return el("tr", {},
        el("td", {}, cb),
        el("td", { class: "pt-title" }, el("a", { href: `/library?record=${x.rid}`, text: x.title || t("(başlıksız)") }),
          el("span", { class: "hint", text: ` · ${x.year || "—"} · ${x.source}${x.has_abstract ? "" : " · " + t("özet yok")}` }),
          x.mixed ? el("span", { class: "hint", text: " · " + t("çok dilli:") + " " + Object.entries(x.mixed).map(([c, v]) => `${c} %${Math.round(v * 100)}`).join(", ") }) : null),
        ...cols.map((c) => cell(x, c)),
        el("td", {}, langName(x.language), x.status === "manual"
          ? el("span", { class: "hint", text: ` · ${t("elle")}${x.decided_by ? ` (${colName(x.decided_by)})` : ""}` })
          : el("span", { class: "hint", text: ` · ${t(STATUS[x.status] || x.status)}` }), reset ? " " : null, reset));
    });
    const head = (c) => el("th", { title: c.note ? t(c.note) : null }, c.label && c.label !== c.name ? el("div", { text: t(c.label) }) : null,
      el("div", { text: t(c.name) }), KIND_NOTE[c.kind] ? el("div", { class: "hint", text: t(KIND_NOTE[c.kind]) }) : null);
    $("ptTable").replaceChildren(d.items.length ? el("div", { class: "lang-scroll" }, el("table", {},
      el("thead", {}, el("tr", {}, el("th", {}, all), el("th", { text: t("Başlık") }), ...cols.map(head), el("th", { text: t("Geçerli dil") }))),
      el("tbody", {}, ...rows))) : el("p", { class: "hint", text: t("Bu listede eser yok.") }));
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
