// 4.4.10 geçerli dil kararı (ortak bileşen): Dil tespiti sayfasının sonuç sekmeleri (language.js) ve araştırmanın
// m. Dil tespiti adımı (research.js) aynı görünümü kullanır. Her eserde araçların (fastText, MillID, Lingua, dil kararının
// yapay zekâ modelleri) güven eşiğini geçen oylarından öneri dili ve uzlaşı düzeyi; düzey kartları, öneri dili çipleri ve
// süzgeç satırıyla süzme; "Öneri dilini kaydet" (işaret yoksa süzgece uyan bütün eserler; önce önizleme); satırda tek
// tıkla kayıt; gelişmiş süzgeç (araç koşulları, düz metin, kayıt grubu). Sunucu: api_languages.py (compare, consensus,
// decide).
//
// langDecide(opts) → { mount(box, head), load(), reset(patch), state }
//   opts.researchId  araştırma (havuz durumu, önizlemede havuzdan çıkacak eser sayısı)
//   opts.scope()     { set, batch, label }: sonuç sekmesi, karar geçmişindeki işlem, seçimin adı (karar geçmişine yazılır)
//   opts.kind        başlangıç kayıt grubu (api_languages.KINDS), opts.decided başlangıç karar süzgeci (null = hepsi)
//   opts.size        sayfada eser, opts.advExtra() gelişmiş süzgece ek alanlar, opts.onDecided() kayıttan sonra
//   opts.heavy()     dağılım hesaplanmasın mı (bütün kütüphane)
//   opts.compact     dar alan (araştırma sihirbazı): Geçerli dil sütunu (✓ düğmesi) öneri dilinin yanında, araçlar sonda
function langDecide(opts = {}) {
  const U = langDecide.util;
  const { langName, shortLang, LEVELS, LEVEL } = U;
  const pct = (p) => (p == null ? "" : ` %${Math.round(p * 100)}`);
  const LISTS = U.LISTS;
  const STATUS = { agree: "uyuşuyor", filled: "tamamlandı", corrected: "otomatik düzeltildi", disagree: "kaynak dili korundu",
                   unknown: "tespit edilemedi", manual: "elle seçildi" };
  const KIND_NOTE = { prob: "olasılık", claim: "model beyanı", none: "" };
  const THRESHOLDS = [0.5, 0.7, 0.8, 0.9, 0.95];
  const SIZES = [25, 50, 100, 200];
  const rid = opts.researchId || null;
  const emptyCons = () => ({ level: [], lang: "", min_agree: 0, text: "", source: "", decided: opts.decided ?? null });
  const ls = { kind: opts.kind || "all", q: "", page: 1, size: opts.size || 50, checked: new Set(), data: null,
               filter: { conditions: [] }, cols: [], cons: emptyCons(), thr: 0.8, sort: "id", summary: null };
  const R = {};        // görünümün öğeleri (sayfada birden çok kez kullanılabilsin diye kimlik yok)
  let seq = 0;         // eski yanıtlar yenisinin üstüne çizilmesin
  const scope = () => (opts.scope ? opts.scope() : {}) || {};
  const colName = (k) => { const c = ls.cols.find((x) => x.key === k); return c ? (c.label && c.label !== c.name ? `${t(c.label)} (${c.name})` : t(c.name)) : k; };
  const tools = () => ls.cols.filter((c) => c.key !== "source" && c.available);
  const resetSel = () => { ls.page = 1; ls.checked.clear(); };
  const heavy = () => !!opts.heavy?.();
  const consBody = () => {
    const c = ls.cons, out = {};
    if (c.level.length) out.level = c.level;
    if (c.lang) out.lang = c.lang;
    if (c.min_agree) out.min_agree = c.min_agree;
    if (c.text) out.text = c.text;
    if (c.source) out.source = c.source;
    if (c.decided !== null) out.decided = c.decided;
    return out;
  };
  const listBody = () => ({ kind: ls.kind, q: ls.q || null, filter: ls.filter, set: scope().set || null, research_id: rid,
                            cons: consBody(), threshold: ls.thr, batch: scope().batch || null });

  function mount(box, head = []) {
    const q = el("input", { type: "search", placeholder: t("Başlıkta ara"), value: ls.q, "aria-label": t("Başlıkta ara") });
    let qTimer = null;
    q.addEventListener("input", () => { clearTimeout(qTimer); qTimer = setTimeout(() => { ls.q = q.value.trim(); resetSel(); load(); }, 350); });
    Object.assign(R, { q, cons: el("section", { class: "card lang-cons" }), filter: el("details", { class: "card lang-filter" }),
      active: el("span", { class: "hint" }), bulk: el("div", { class: "lang-actbar" }), table: el("div", { class: "lang-table" }),
      pager: el("div", { class: "pager plain" }) });
    box.classList.toggle("lang-compact", !!opts.compact);
    box.replaceChildren(...head.filter(Boolean), aiCheckNote(), R.cons, R.filter,
      el("div", { class: "pt-tools lang-search" }, q, R.active), R.bulk, R.table, R.pager);
    load();
  }
  function reset(patch = {}) {
    ls.cons = { ...emptyCons(), ...(patch.cons || {}) };
    ls.filter = patch.filter || { conditions: [] };
    ls.kind = patch.kind || opts.kind || "all";
    ls.q = patch.q || "";
    resetSel();
  }

  // --- uzlaşı süzgeci: düzey kartları, öneri dili çipleri, kanıt / eşik / karar satırı ---
  function setCons(patch) { Object.assign(ls.cons, patch); resetSel(); load(); }
  function drawCons() {
    const box = R.cons;
    if (!box) return;
    const c = ls.cons, s = ls.summary;
    const lvSel = new Set(c.level);
    const cards = LEVELS.map(([k]) => {
      const n = s ? s.levels[k] : null;
      const on = lvSel.has(k);
      const b = el("button", { type: "button", class: `lang-level ${LEVEL[k].cls}`, "aria-pressed": String(on), title: t(LEVEL[k].desc) },
        el("span", { class: "lang-level-n", text: n == null ? "…" : nf.format(n) }), el("span", { class: "lang-level-l", text: t(LEVEL[k].label) }));
      b.addEventListener("click", () => setCons({ level: on ? c.level.filter((x) => x !== k) : [...c.level, k] }));
      return b;
    });
    // öneri dili çipleri: seçili düzeylerdeki dağılım (düzey seçilmediyse hepsi)
    const byLang = {};
    for (const g of s?.grid || []) if (!lvSel.size || lvSel.has(g.level)) byLang[g.lang || "und"] = (byLang[g.lang || "und"] || 0) + g.n;
    const total = Object.values(byLang).reduce((a, b) => a + b, 0);
    const nonEn = Object.entries(byLang).filter(([k]) => k !== "en" && k !== "und").reduce((a, [, n]) => a + n, 0);
    const chip = (val, label, n) => {
      const on = c.lang === val;
      const b = el("button", { type: "button", class: "lang-lchip", "aria-pressed": String(on) }, t(label), n != null ? el("span", { class: "hint", text: ` ${nf.format(n)}` }) : null);
      b.addEventListener("click", () => setCons({ lang: on ? "" : val }));
      return b;
    };
    const langs = Object.entries(byLang).filter(([k]) => k !== "en" && k !== "und").sort((a, b) => b[1] - a[1]);
    const chips = [chip("", "Tümü", s ? total : null), chip("en", shortLang("en"), byLang.en || 0), chip("!en", "İngilizce dışı", nonEn),
      ...langs.slice(0, 10).map(([k, n]) => chip(k, shortLang(k), n))];
    if (c.lang && !["", "en", "!en"].includes(c.lang) && !langs.slice(0, 10).some(([k]) => k === c.lang)) chips.push(chip(c.lang, shortLang(c.lang), byLang[c.lang] || 0));
    const sel = (label, value, opts_, on) => {
      const s_ = el("select", { "aria-label": t(label) }, ...opts_.map(([v, l]) => el("option", { value: String(v), text: t(l), selected: String(v) === String(value) })));
      s_.addEventListener("change", () => on(s_.value));
      return el("label", { class: "lang-fld" }, el("span", { class: "hint", text: t(label) }), s_);
    };
    const nTools = Math.max(1, tools().length);
    const rst = el("button", { type: "button", class: "link small", text: t("Süzgeci sıfırla") });
    rst.addEventListener("click", () => { reset(); R.q.value = ""; load(); });
    const how = el("details", { class: "lang-how" }, el("summary", { text: t("Öneri dili ve uzlaşı nasıl hesaplanır?") }),
      el("p", { class: "hint", text: t("Her araç (fastText, MillID, Lingua ve dil kararı için seçilen yapay zekâ modelleri) eser için bir dil ve güven verir; MillID, Lingua ve yapay zekâ başlığın ve özetin dilini ayrıca söyler. Güveni eşiğin altında kalan oy sayılmaz. Öneri dili, eşiği geçen en çok aracın dediği dildir. Kaç aracın bu dili dediği (✓), kaçının güvenle başka dil dediği (✗) ve başlığın (B) ve özetin (Ö) bu dili destekleyip desteklemediği satırda görünür. Kaynağın bildirdiği dil oya katılmaz; ayrı süzülür. Yerleşik modellerin yüzdesi olasılık, yapay zekânınki modelin kendi beyanıdır.") }),
      el("ul", { class: "hint" }, ...LEVELS.map(([k]) => el("li", {}, el("b", { text: t(LEVEL[k].label) + ": " }), t(LEVEL[k].desc)))));
    box.replaceChildren(
      el("div", { class: "lang-cons-head" }, el("h3", { text: t("Uzlaşı düzeyi") }),
        el("span", { class: "hint", text: heavy() ? t("Dağılım bu görünümde hesaplanmaz (bütün kütüphane); bir kayıt grubu seçin.") : t(`güven eşiği %${Math.round(ls.thr * 100)} · birden çok düzey seçilebilir`) })),
      el("div", { class: "lang-levels" }, ...cards),
      el("div", { class: "lang-lchips" }, el("span", { class: "hint", text: t("Öneri dili:") }), ...chips),
      el("div", { class: "lang-frow" },
        sel("En az aynı dili diyen araç", c.min_agree, [[0, "fark etmez"], ...Array.from({ length: nTools }, (_, i) => [i + 1, `${i + 1} araç`])], (v) => setCons({ min_agree: Number(v) })),
        sel("Güven eşiği", ls.thr, THRESHOLDS.map((x) => [x, `%${Math.round(x * 100)}`]), (v) => { ls.thr = Number(v); resetSel(); load(); }),
        sel("Başlık ve özet", c.text, [["", "fark etmez"], ["same", "ikisi de öneri dilini diyor"], ["split", "başlık ile özet farklı dil"], ["title_only", "özeti yok (yalnızca başlık)"]], (v) => setCons({ text: v })),
        sel("Kaynağın bildirdiği dil", c.source, [["", "fark etmez"], ["none", "kaynakta dil yok"], ["same", "öneri diliyle aynı"], ["diff", "öneri dilinden farklı"]], (v) => setCons({ source: v })),
        sel("Karar", c.decided === null ? "" : String(c.decided), [["", "hepsi"], ["false", "karar bekleyen"], ["true", "kararı verilmiş"]], (v) => setCons({ decided: v === "" ? null : v === "true" })),
        sel("Sıralama", ls.sort, [["id", "eklenme sırası"], ["strong", "en güçlü uzlaşı önce"], ["weak", "en zayıf önce (incelemek için)"]], (v) => { ls.sort = v; ls.page = 1; load(); })),
      el("div", { class: "lang-cons-foot" }, how, rst));
  }
  // etkin süzgecin kısa açıklaması (karar geçmişine de yazılır)
  function describeSel() {
    const c = ls.cons, out = [];
    out.push(scope().label || "");
    if (c.level.length) out.push(c.level.map((k) => t(LEVEL[k].label)).join(" / "));
    if (c.lang) out.push(c.lang === "!en" ? t("öneri dili İngilizce dışı") : t(`öneri dili ${shortLang(c.lang)}`));
    if (c.min_agree) out.push(t(`en az ${c.min_agree} araç`));
    if (c.text) out.push(t({ same: "başlık ve özet öneri dilini diyor", split: "başlık ile özet farklı dil", title_only: "özeti yok" }[c.text]));
    if (c.source) out.push(t({ none: "kaynakta dil yok", same: "kaynağın dili öneriyle aynı", diff: "kaynağın dili öneriden farklı" }[c.source]));
    if (c.decided !== null) out.push(t(c.decided ? "kararı verilmiş" : "karar bekleyen"));
    out.push(t(`güven ≥ %${Math.round(ls.thr * 100)}`));
    if (ls.kind !== (opts.kind || "all")) out.push(t(LISTS.find(([k]) => k === ls.kind)?.[1] || ls.kind));
    for (const x of ls.filter.conditions) out.push(describe(x));
    if (ls.q) out.push(t(`başlıkta “${ls.q}”`));
    return out.filter(Boolean).join(" · ");
  }

  // --- gelişmiş süzgeç: düz metinden (yapay zekâ, sabit şemaya çevrilir) ya da elle koşul; kayıt grubu ---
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
    const box = R.filter;
    if (!box) return;
    const text = el("textarea", { rows: 2, maxlength: 600, placeholder: t("Örn.: fastText ve Model 1 sonuçları aynı olup Model 1 %50'nin üzerinde olan yayınları getir"), "aria-label": t("Düz metinle süzgeç") });
    const nlBtn = el("button", { type: "button", class: "secondary small", text: t("Süzgece çevir") });
    nlBtn.addEventListener("click", async () => {
      if (text.value.trim().length < 3) return toast("warn", t("Önce hangi yayınların seçileceğini yazın."));
      nlBtn.disabled = true;
      try {
        const r = await api("/api/languages/filter/parse", { text: text.value });
        ls.filter = r.filter; resetSel();
        toast("ok", t(`Süzgeç hazır (${r.model}); koşulları kontrol edin.`));
        load();
      } catch (err) { toast("err", err.message); } finally { nlBtn.disabled = false; }
    });
    const chips = ls.filter.conditions.map((c, i) => {
      const x = el("button", { type: "button", class: "ghost small", text: "×", title: t("Koşulu kaldır"), "aria-label": t("Koşulu kaldır") });
      x.addEventListener("click", () => { ls.filter.conditions.splice(i, 1); resetSel(); load(); });
      return el("span", { class: "chip lang-chip" }, describe(c), " ", x);
    });
    const pre = el("select", { "aria-label": t("Hazır süzgeç") }, el("option", { value: "", text: t("Hazır süzgeç…") }),
      ...presets().map(([l], i) => el("option", { value: String(i), text: t(l) })));
    pre.addEventListener("change", () => { if (pre.value === "") return; ls.filter = { conditions: structuredClone(presets()[Number(pre.value)][1]) }; resetSel(); load(); });
    const lists = opts.lists ? LISTS.filter(([k]) => opts.lists.includes(k)) : LISTS;
    const kind = el("select", { "aria-label": t("Kayıt grubu") }, ...lists.map(([k, l]) => el("option", { value: k, text: t(l), selected: k === ls.kind })));
    kind.addEventListener("change", () => { ls.kind = kind.value; resetSel(); load(); });
    const extra = opts.advExtra?.() || [];
    const n = ls.filter.conditions.length + (ls.kind !== (opts.kind || "all") ? 1 : 0) + extra.filter((x) => x.dataset?.on === "1").length;
    box.open ||= n > 0;
    box.replaceChildren(
      el("summary", { text: t("Gelişmiş süzgeç: araç koşulları, düz metin, kayıt grubu") + (n ? ` (${nf.format(n)})` : "") }),
      el("div", { class: "rs-gap-edit lang-adv-row" }, el("label", { class: "hint", text: t("Kayıt grubu:") }), kind, ...extra),
      el("div", { class: "lang-nl" }, text, nlBtn),
      el("p", { class: "hint", text: t("Düz metin yapay zekâyla sabit bir süzgeç biçimine çevrilir (Görev yönlendirme'de “Dil karşılaştırmasında düz metinden süzgeç”; kayıt verisi gönderilmez). Sorguyu yapay zekâ yazmaz, yalnızca seçim yapılır: silme ya da değiştirme isteği “uygunsuz metin” olarak reddedilir. Çevrilen koşulları aşağıda kontrol edin; isterseniz koşulları elle ekleyin. Koşullar uzlaşı süzgeciyle birlikte (VE) uygulanır.") }),
      el("div", { class: "lang-chips" }, ...(chips.length ? chips : [el("span", { class: "hint", text: t("Araç koşulu yok.") })])),
      condForm(),
      el("div", { class: "rs-gap-edit" }, pre));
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
      load(true);
    });
    return el("div", { class: "rs-gap-edit lang-cond" }, type, det, multi, code, num, min, add);
  }

  // --- eylem çubuğu: seçim (işaretlenenler ya da süzgece uyan tümü) ve geçerli dili kaydetme ---
  function drawBulk(total) {
    const box = R.bulk;
    if (!box) return;
    const picked = ls.checked.size;
    const n = picked || total;
    const sc = picked ? t(`İşaretlenen ${nf.format(picked)} eser`) : t(`Süzgece uyan ${nf.format(total)} eserin tümü`);
    const clear = el("button", { type: "button", class: "link small", text: t("İşaretleri kaldır"), hidden: !picked });
    clear.addEventListener("click", () => { ls.checked.clear(); drawBulk(total); syncChecks(); });
    const main = el("button", { type: "button", class: "small", text: t(`Öneri dilini kaydet (${nf.format(n)})`), disabled: !n,
      title: t("Her eserin geçerli dili, araçların uzlaştığı öneri dili olur; öneri dili olmayan eserler atlanır") });
    main.addEventListener("click", () => decideBulk("consensus", null));
    // başka bir dil: görünen öneri dilleri, dil kodu, bir aracın sonucu, otomatik sonuca dön
    const seen = new Set(["en"]);
    for (const g of ls.summary?.grid || []) if (g.lang && g.lang !== "und") seen.add(g.lang);
    const other = el("select", { "aria-label": t("Başka bir seçim") },
      el("option", { value: "", text: t("Başka bir seçim…") }),
      el("optgroup", { label: t("Hepsini bu dil olarak kaydet") }, ...[...seen].slice(0, 15).map((c) => el("option", { value: `code:${c}`, text: langName(c) })),
        el("option", { value: "code:?", text: t("Dil kodu yaz…") })),
      el("optgroup", { label: t("Bir aracın sonucunu kaydet") }, ...ls.cols.filter((c) => c.available).map((c) => el("option", { value: `src:${c.key}`, text: t(`${colName(c.key)} sonucu`) }))),
      el("option", { value: "reset", text: t("Otomatik sonuca dön (elle kararı kaldır)") }));
    other.addEventListener("change", async () => {
      const v = other.value;
      other.value = "";
      if (!v) return;
      if (v === "reset") return decideBulk("reset", null);
      if (v.startsWith("src:")) return decideBulk(v.slice(4), null);
      let code = v.slice(5);
      if (code === "?") {
        const inp = el("input", { maxlength: 8, class: "lang-code", placeholder: "tr", "aria-label": t("Dil kodu") });
        if (!(await confirmDialog({ title: t("Dil kodu"), confirmText: t("Devam et"), extra: inp,
          message: t("Geçerli dil olarak kaydedilecek dilin kodunu yazın (ISO 639-1, ör. tr, de, es).") }))) return;
        code = inp.value.trim();
        if (!code) return toast("warn", t("Dil kodunu yazın (ör. en, tr, de)."));
      }
      decideBulk("code", code);
    });
    box.replaceChildren(
      el("span", { class: "lang-act-scope" }, el("b", { text: t("Seçim:") + " " }), sc, " ", clear),
      el("span", { class: "lang-act-btns" }, main, other));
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
    + (rid ? t(`; ${nf.format(r.excluded)} eser havuzdan çıktı, ${nf.format(r.included)} eser havuzda.`) : ".");
  const SOURCE_TXT = (source, code) => (source === "consensus" ? t("öneri dili (araçların uzlaştığı dil)") : source === "code" ? langName(code)
    : source === "reset" ? t("otomatik sonuç (elle karar kaldırılır)") : t(`${colName(source)} sonucu`));
  const decided = () => { resetSel(); opts.onDecided?.(); load(); };
  async function decideBulk(source, code) {
    const picked = ls.checked.size;
    const body = { ...listBody(), rids: picked ? [...ls.checked] : [], all: !picked, source, code,
                   desc: (picked ? t(`İşaretlenen ${nf.format(picked)} eser`) + " · " : "") + describeSel() };
    let pv;
    try { pv = await api("/api/languages/decide", { ...body, dry_run: true }); }
    catch (err) { return toast("err", err.message); }
    const extra = el("div", {},
      el("p", {}, el("b", { text: t("Kaydedilecek diller: ") }), U.langList(pv.by_lang)),
      rid ? el("p", { class: pv.excluded ? "msg warn" : "hint", text: t(`Bu araştırmada ${nf.format(pv.excluded)} eser havuzdan çıkacak (PRISMA'da “Dil uygun değil”), ${nf.format(pv.included)} eser havuzda kalacak ya da havuza dönecek.`) }) : null,
      el("p", { class: "hint", text: t("Seçim: ") + body.desc }));
    if (!(await confirmDialog({ title: t("Geçerli dili kaydet"), confirmText: t(`${nf.format(pv.works)} eseri kaydet`), danger: !!pv.excluded,
      message: t(`${nf.format(pv.works)} eserin geçerli dili ${SOURCE_TXT(source, code)} olarak kaydedilecek (eserin bütün kayıtlarına). Sonucu olmayan eserler atlanır. İşlem Karar geçmişi sekmesinden geri alınabilir.`), extra }))) return;
    try {
      const r = await sendDecide(body);
      if (!r) return;
      toast("ok", doneMsg(r));
      decided();
    } catch (err) { toast("err", err.message); }
  }
  // satırda tek eser: öneri dilini tek tıkla kaydet ya da başka bir seçim
  async function decideRow(x, source, code) {
    try {
      const r = await sendDecide({ kind: "all", research_id: rid, rids: [x.rid], source, code, threshold: ls.thr,
                                   desc: t(`Tek eser: ${(x.title || "").slice(0, 120)}`) });
      if (r) { toast("ok", source === "reset" ? t("Otomatik sonuca dönüldü.") : doneMsg(r)); ls.checked.delete(x.rid); opts.onDecided?.(); load(); }
      return !!r;
    } catch (err) { toast("err", err.message); return false; }
  }
  function rowActions(x, cols, supported) {
    const c = x.cons || {};
    const verdict = (l) => (rid ? " → " + t(supported.includes(l) ? "dahil" : "dışla") : "");
    const same = x.status === "manual" && x.language === c.lang;
    const ok = el("button", { type: "button", class: "small lang-accept" + (c.lang && c.lang !== "en" ? " warn" : ""),
      text: c.lang ? `✓ ${c.lang.toUpperCase()}` : "✓ —", disabled: !c.lang || !c.agree || same,
      title: same ? t("Geçerli dil zaten bu") : c.lang ? t(`Öneri dilini kaydet: ${langName(c.lang)}${verdict(c.lang)}`) : t("Öneri dili yok") });
    ok.addEventListener("click", async () => { ok.disabled = true; if (!(await decideRow(x, "consensus", null))) ok.disabled = false; });
    const langs = new Map();
    const add = (l, who) => { if (!l || l === "und") return; if (!langs.has(l)) langs.set(l, []); if (who && !langs.get(l).includes(who)) langs.get(l).push(who); };
    for (const l of x.cells.source?.list || []) add(l, t("Kaynaktan gelen"));
    for (const col of cols) if (col.key !== "source") add(x.cells[col.key]?.v, col.label || col.name);
    add("en", null);
    const s = el("select", { class: "lang-row-pick", "aria-label": t("Başka dil seç") }, el("option", { value: "", text: t("Başka…") }),
      ...[...langs].map(([l, who]) => el("option", { value: l, text: `${l.toUpperCase()}${who.length ? " · " + who.join(", ") : ""}${verdict(l)}` })),
      x.status === "manual" ? el("option", { value: "reset", text: t("Otomatik sonuca dön") }) : null);
    s.addEventListener("change", async () => {
      if (!s.value) return;
      s.disabled = true;
      const done = await decideRow(x, s.value === "reset" ? "reset" : "code", s.value === "reset" ? null : s.value);
      if (!done) { s.value = ""; s.disabled = false; }
    });
    return el("div", { class: "lang-row-act" }, ok, s);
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
    const lead = x.cons?.lang;
    const low = v.c != null && v.c < ls.thr;
    const cls = v.v === "und" ? "todo" : lead && v.v !== lead && !low ? "err" : v.v === "en" ? "ok" : "warn";
    return el("td", { class: "lang-cell" + (low ? " lang-low" : ""), title: (low ? t("güven eşiğin altında: oya katılmaz") + " · " : "") + (tip || "") || null },
      el("span", { class: "mini-tag " + cls, text: code }), v.c != null ? el("span", { class: "hint", text: pct(v.c) }) : null);
  }
  function consCell(x) {
    const c = x.cons || {};
    const lv = LEVEL[c.level] || LEVEL.none;
    const part = (label, ok, bad) => (ok || bad ? el("span", { class: "lang-part" + (bad ? " bad" : ""), title: t(`${label}: ${ok} araç öneri dilini, ${bad} araç başka dili diyor`) },
      `${t(label)[0]} ✓${ok}${bad ? ` ✗${bad}` : ""}`) : null);
    return el("td", { class: "lang-cons-cell" },
      el("div", {}, c.lang ? el("span", { class: "mini-tag " + (c.lang === "en" ? "ok" : "warn"), text: c.lang.toUpperCase(), title: langName(c.lang) }) : el("span", { class: "hint", text: "—" }),
        " ", el("span", { class: `lang-lv ${lv.cls}`, text: t(lv.label), title: t(lv.desc) })),
      el("div", { class: "hint" }, t(`${c.agree}/${c.tools} araç`), c.conflict ? el("span", { class: "lang-part bad", text: ` ✗${c.conflict}` }) : null,
        " ", part("Başlık", c.tok, c.tbad), " ", part("Özet", c.aok, c.abad)));
  }
  function syncChecks() {
    for (const cb of R.table?.querySelectorAll("input.lang-pick") || []) cb.checked = ls.checked.has(Number(cb.dataset.rid));
    const all = R.table?.querySelector("input.lang-pick-all");
    if (all && ls.data) all.checked = ls.data.items.length > 0 && ls.data.items.every((x) => ls.checked.has(x.rid));
  }
  async function loadSummary(my) {
    if (heavy()) { ls.summary = null; drawCons(); return; }
    try {
      const s = await api("/api/languages/consensus", listBody());
      if (my !== seq) return;
      ls.summary = s;
    } catch { if (my === seq) ls.summary = null; }
    drawCons();
    if (ls.data) drawBulk(ls.data.total);
  }
  async function load(fromForm = false) {
    if (!R.table) return;
    const my = ++seq;
    R.table.classList.add("loading");
    loadSummary(my);
    let d;
    try { d = await api("/api/languages/compare", { ...listBody(), sort: ls.sort, page: ls.page, page_size: ls.size }); }
    catch (err) {
      if (fromForm) { ls.filter.conditions.pop(); toast("err", err.message); return; }
      R.table.classList.remove("loading");
      return R.table.replaceChildren(el("p", { class: "msg err", text: err.message }));
    }
    if (my !== seq) return;   // bu arada sekme ya da süzgeç değişti (yeni görünüm yeni istek atar)
    R.table.classList.remove("loading");
    ls.data = d; ls.cols = d.columns; ls.filter = d.filter;
    drawCons();
    drawFilter();
    drawBulk(d.total);
    R.active.textContent = t(`${nf.format(d.total)} eser`) + " · " + describeSel();
    // kaynağın dili sütunu sayfadaki hiçbir eserde yoksa gizlenir (taranan eserlerin çoğunda kaynakta dil yok; tablo sığsın)
    const cols = d.columns.filter((c) => c.available && (c.key !== "source" || d.items.some((x) => x.cells.source?.list?.length)));
    const all = el("input", { type: "checkbox", class: "lang-pick-all", "aria-label": t("Sayfadakileri işaretle") });
    all.addEventListener("change", () => { for (const x of d.items) all.checked ? ls.checked.add(x.rid) : ls.checked.delete(x.rid); drawBulk(d.total); syncChecks(); });
    const order = (tools_, valid) => (opts.compact ? [valid, ...tools_] : [...tools_, valid]);
    const pool = (x) => (x.pool_state === "in" ? el("span", { class: "mini-tag ok", text: t("havuzda") })
      : x.pool_state === "out" ? el("span", { class: "mini-tag warn", text: t("dışlandı") }) : null);
    const rows = d.items.map((x) => {
      const cb = el("input", { type: "checkbox", class: "lang-pick", "data-rid": String(x.rid), "aria-label": t("İşaretle") });
      cb.checked = ls.checked.has(x.rid);
      cb.addEventListener("change", () => { cb.checked ? ls.checked.add(x.rid) : ls.checked.delete(x.rid); drawBulk(d.total); syncChecks(); });
      return el("tr", { class: x.status === "manual" ? "lang-done" : null },
        el("td", {}, cb),
        el("td", { class: "pt-title" }, el("a", { href: `/library?record=${x.rid}`, text: x.title || t("(başlıksız)") }),
          el("span", { class: "hint", text: ` · ${x.year || "—"} · ${x.source}${x.has_abstract ? "" : " · " + t("özet yok")}` }),
          x.mixed ? el("span", { class: "hint", text: " · " + t("çok dilli:") + " " + Object.entries(x.mixed).map(([c, v]) => `${c} %${Math.round(v * 100)}`).join(", ") }) : null),
        consCell(x),
        ...order(cols.map((c) => cell(x, c)), el("td", { class: "lang-valid" }, el("div", {}, langName(x.language), x.status === "manual"
          ? el("span", { class: "hint", text: ` · ${t("elle")}${x.decided_by ? ` (${x.decided_by === "consensus" ? t("öneri dili") : colName(x.decided_by)})` : ""}` })
          : el("span", { class: "hint", text: ` · ${t(STATUS[x.status] || x.status)}` }), " ", pool(x)),
          rowActions(x, cols, d.supported || ["en"]))));
    });
    const head = (c) => el("th", { title: c.note ? t(c.note) : null }, c.label && c.label !== c.name ? el("div", { text: t(c.label) }) : null,
      el("div", { text: t(c.name) }), KIND_NOTE[c.kind] ? el("div", { class: "hint", text: t(KIND_NOTE[c.kind]) }) : null);
    R.table.replaceChildren(
      d.items.length ? el("div", { class: "lang-scroll" }, el("table", {},
        el("thead", {}, el("tr", {}, el("th", {}, all), el("th", { text: t("Eser") }),
          el("th", { title: t("Araçların uzlaştığı dil, uzlaşı düzeyi; ✓ öneri dilini, ✗ güvenle başka dil diyen araç sayısı; B başlık, Ö özet") }, el("div", { text: t("Öneri dili") }), el("div", { class: "hint", text: t("uzlaşı") })),
          ...order(cols.map(head), el("th", { text: t("Geçerli dil") })))),
        el("tbody", {}, ...rows))) : el("p", { class: "hint", text: t("Süzgece uyan eser yok.") }),
      el("p", { class: "hint", text: t("Araç hücresinin üzerine gelince başlığın ve özetin sonucu ayrı görünür; soluk hücrenin güveni eşiğin altındadır (oya katılmaz), kırmızı hücre öneri dilinden farklı dil diyor.") }));
    syncChecks();
    const pages = Math.max(1, Math.ceil(d.total / ls.size));
    const nav = (label, page, disabled) => {
      const b = el("button", { type: "button", class: "secondary small", text: label, disabled });
      b.addEventListener("click", () => { ls.page = page; load(); });
      return b;
    };
    const size = el("select", { "aria-label": t("Sayfada eser") }, ...SIZES.map((n) => el("option", { value: String(n), text: t(`${n} / sayfa`), selected: n === ls.size })));
    size.addEventListener("change", () => { ls.size = Number(size.value); ls.page = 1; load(); });
    R.pager.replaceChildren(nav("‹", ls.page - 1, ls.page <= 1),
      el("span", { class: "hint", text: t(`Sayfa ${nf.format(ls.page)} / ${nf.format(pages)} · ${nf.format(d.total)} eser`) }),
      nav("›", ls.page + 1, ls.page >= pages), size);
  }

  return { mount, load, reset, state: ls };
}

// ortak yardımcılar (language.js'nin karar geçmişi de kullanır)
langDecide.util = (() => {
  const names = (() => { try { return new Intl.DisplayNames([LANG], { type: "language" }); } catch { return null; } })();
  const langName = (c) => { if (!c || c === "und") return "—"; try { return `${names?.of(c) || c} (${c})`; } catch { return c; } };
  const shortLang = (c) => { if (!c || c === "und") return "—"; try { return names?.of(c) || c; } catch { return c; } };
  // uzlaşı düzeyleri (lang_filter.LEVELS): ad, kısa açıklama, renk
  const LEVELS = [
    ["strong", "Güçlü uzlaşı", "En az 3 araç aynı dili diyor; hiçbir araç (başlıkta, özette ya da bütünde) başka dil demiyor", "ok"],
    ["majority", "Çoğunluk", "En az 2 araç aynı dili diyor ve başka dil diyenlerden çok", "info"],
    ["single", "Tek araç", "Yalnızca bir araç güvenle bir dil diyor; karşı çıkan yok", "todo"],
    ["conflict", "Çelişkili", "Araçlar güvenle farklı diller diyor; çoğunluk yok", "err"],
    ["none", "Güvenli sonuç yok", "Hiçbir araç eşiği geçen güvenle bir dil demiyor", "todo"]];
  const LEVEL = Object.fromEntries(LEVELS.map(([k, l, d, c]) => [k, { label: l, desc: d, cls: c }]));
  // kayıt grupları (api_languages.KINDS)
  const LISTS = [["all", "Hepsi"], ["nosrc", "Kaynakta dili olmayanlar"], ["pending", "Karar bekleyenler (kaynakta dili yok)"], ["open", "Karar bekleyen farklılar"],
                 ["differs", "Tüm farklılar"], ["unknown", "Tespit edilemeyenler"], ["corrected", "Otomatik düzeltilenler"],
                 ["manual", "Elle seçilenler"], ["filled", "Dili tamamlananlar"], ["mixed", "Çok dilli"],
                 ["unsupported", "Dışlama adayları (kaynak dili İngilizce değil)"], ["excluded", "Desteklenmeyen dil olarak işaretli"]];
  const langList = (by) => Object.entries(by || {}).map(([c, n]) => `${c === "reset" ? t("otomatik sonuca dönüş") : shortLang(c)} ${nf.format(n)}`).join(" · ");
  return { langName, shortLang, LEVELS, LEVEL, LISTS, langList };
})();
