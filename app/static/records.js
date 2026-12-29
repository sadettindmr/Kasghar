// Arama (veri görüntüleme) sayfası: soldaki filtreler, ortadaki kayıt listesi (kart veya
// tablo görünümü; ilişkili yayınlar iç içe), seçim, dışa aktarma ve sağda seçilen kaydın
// ayrıntıları. Yeni kayıtlar Literatür taraması ile eklenir.

const Records = (() => {
  const EMBED = document.documentElement.classList.contains("embed");   // ?embed=1 (yalnızca ayrıntı)
  const PREFS_KEY = "kasghar.records";
  const PAGE_SIZES = [10, 20, 50, 100];
  const STATUS = { running: "sürüyor", cancelled: "iptal edildi", error: "hata" };

  // Tablo görünümünün kolonları; "fixed" olan kaldırılamaz
  const COLUMNS = [
    { key: "title", label: "Başlık", sort: "title", fixed: true },
    { key: "authors", label: "Yazarlar", sort: "authors", width: 150 },
    { key: "year", label: "Yıl", sort: "year", width: 58, num: true },
    { key: "container", label: "Yayın", sort: "container", width: 170 },
    { key: "type", label: "Tür", sort: "type", width: 120 },
    { key: "language", label: "Dil", sort: "language", width: 90 },
    { key: "publisher", label: "Yayıncı", sort: "publisher", width: 160 },
    { key: "doi", label: "DOI", sort: "doi", width: 180 },
    { key: "cited", label: "Atıf", sort: "cited", width: 62, num: true },
    { key: "created", label: "Eklenme", sort: "created", width: 96 },
    { key: "source", label: "Kaynak", sort: "source", width: 90 },
  ];
  const TITLE_MIN = 220;  // başlık kolonunun en az genişliği; sığmazsa tablo yatay kayar
  const DEFAULT_COLUMNS = ["title", "authors", "year", "container"];
  const DESC_FIRST = new Set(["created", "year", "cited"]);  // ilk tıklamada büyükten küçüğe

  const SORT_OPTIONS = [
    ["created:desc", "Eklenme: en yeni"], ["created:asc", "Eklenme: en eski"],
    ["year:desc", "Yıl: yeniden eskiye"], ["year:asc", "Yıl: eskiden yeniye"],
    ["title:asc", "Başlık: A → Z"], ["authors:asc", "Yazar: A → Z"],
    ["cited:desc", "Atıf: çoktan aza"],
  ];

  const EXPORT_FORMATS = [
    { id: "bibtex", name: "BibTeX", ext: ".bib", hint: "Zotero, JabRef, LaTeX" },
    { id: "ris", name: "Zotero / RIS", ext: ".ris", hint: "Zotero, Mendeley, EndNote" },
    { id: "csv", name: "CSV", ext: ".csv", hint: "Excel, Google E-Tablolar" },
    { id: "csljson", name: "CSL JSON", ext: ".json", hint: "Zotero, Pandoc" },
    { id: "endnote", name: "EndNote XML", ext: ".xml", hint: "EndNote" },
    { id: "enw", name: "EndNote", ext: ".enw", hint: "EndNote, RefWorks" },
  ];

  const prefs = loadPrefs();
  const state = {
    available: false, page: 1, total: 0, grand: 0, items: [], selected: null,
    q: "", searchId: "", researchId: "", researchIncluded: false, collectionId: "", yearFrom: "", yearTo: "", types: new Set(), designs: new Set(), langs: new Set(), sources: new Set(),
    relations: new Set(),  // ilişki filtresi: geri çekilmiş, düzeltilmiş, ön baskı…
    tags: new Set(),       // kullanıcı etiketleri
    exclude: new Set(["lang_excluded"]),    // hariç tutulan ilişki kümeleri (preprint, retracted); desteklenmeyen dil varsayılan gizli
    hasAbstract: false, minCited: "",  // özeti olanlar, en az atıf
    missing: "",         // 4.4.14 eksik bilgi (db.MISSING_FILTERS; veri kalitesi raporundan)
    langCheck: "",       // dil doğrulaması durumu (db.LANG_CHECKS: agree | disagree | filled | corrected | unknown | unchecked)
    checked: new Set(),  // dışa aktarma vb. için işaretlenen kayıtlar
    scope: "all",        // "all": tüm kayıtlar, "fulltext": yalnızca tam metni olan eserler
  };
  let detailTab = "info", loadToken = 0, qTimer = null, yearTimer = null, typeMs = null, designMs = null, langMs = null, sourceMs = null, relMs = null, tagMs = null, typeVocab = [];
  // İlişki filtresi seçenekleri (db.RELATION_FILTERS) ve listedeki işaretleri
  const REL_OPTIONS = [
    ["retracted", "Geri çekilmiş"], ["corrected", "Düzeltme / endişe bildirimi olan"],
    ["has_published", "Yayımlanmış sürümü olan ön baskı"], ["has_preprint", "Ön baskısı olan"],
    ["preprint", "Ön baskı"], ["notice", "Bildirim (geri çekme, düzeltme…)"],
    ["lang_excluded", "Desteklenmeyen dil (dışlanan)"],
  ];
  const REL_TAGS = [  // [işaret, sınıf, liste etiketi (özgün İngilizce), açıklama]
    ["retracted", "rel-retracted", "Retracted", "Geri çekilmiş yayın"],
    ["corrected", "rel-corrected", "Corrected", "Düzeltme veya endişe bildirimi var"],
    ["has_published", "rel-published", "Published version", "Yayımlanmış sürümü var"],
    // yayımlanmış eserin ön baskı sürümü var (eserin kendisi ön baskı değil; "Ön baskıları hariç tut" onu gizlemez).
    // 2.4.6'ya kadar "Preprint" yazıyordu ve eser ön baskı sanılıyordu
    ["has_preprint", "rel-has-preprint", "Has preprint", "Ön baskı sürümü var (bu eser yayımlanmış sürüm)"],
  ];
  const relTags = (rel) => REL_TAGS.filter(([k]) => rel?.[k]).map(([, cls, label, title]) =>
    el("span", { class: `mini-tag ${cls}`, title: t(title), text: label }));
  let sourceNames = {}, sourceAbbr = {};  // kaynak kimliği -> görünen ad (ör. pubmed -> PubMed), kısaltma (PM)
  const sourceName = (id) => t(sourceNames[id] || (id ? id[0].toUpperCase() + id.slice(1) : ""));

  // --- yardımcılar ---
  const fmtDate = (iso) => new Date(iso).toLocaleString(LOCALE, { dateStyle: "short", timeStyle: "short" });
  const fmtDay = (iso) => new Date(iso).toLocaleDateString(LOCALE);
  const fmtBytes = (n) => n < 1024 ** 2 ? `${nf.format(Math.max(1, Math.round(n / 1024)))} KB`
                                      : `${(n / 1024 ** 2).toLocaleString(LOCALE, { maximumFractionDigits: 1 })} MB`;
  const yearRange = (s) => (s.from_year || s.to_year) ? ` · ${s.from_year ?? "…"}–${s.to_year ?? "…"}` : "";
  const langNames = (() => { try { return new Intl.DisplayNames([LANG], { type: "language" }); } catch { return null; } })();
  const langName = (code) => {
    if (!code) return "Belirlenemedi";
    let name = code;
    try { name = langNames?.of(code) || code; } catch {}
    return name.charAt(0).toLocaleUpperCase(LOCALE) + name.slice(1);
  };
  // Liste satırlarında kayıt bilgileri (tür, dil, "et al.") arayüz dilinden bağımsız
  // olarak özgün İngilizce biçimiyle gösterilir; arayüz öğeleri seçilen dilde kalır.
  const recType = (label) => I18N.en(label || "");
  // Yayın türü etiketinin renk kategorisi (style.css > .t-*)
  const typeClass = (label) => {
    const l = (label || "").toLocaleLowerCase("tr");
    if (/ön baskı|preprint|posted/.test(l)) return " t-preprint";
    if (/derleme|meta-analiz|review/.test(l)) return " t-review";
    if (/düzeltme|geri çek|erratum|retraction|yorum|mektup|editör/.test(l)) return " t-notice";
    if (/çalışma|olgu|trial|kılavuz/.test(l)) return " t-study";
    if (/kitap|bölüm|book|tez|rapor|bildiri/.test(l)) return " t-book";
    return "";
  };
  const recLangNames = (() => { try { return new Intl.DisplayNames(["en"], { type: "language" }); } catch { return null; } })();
  const recLang = (code) => { try { return recLangNames?.of(code) || code; } catch { return code; } };
  const recAuthors = (authors) => {
    const list = (authors || "").split("; ").filter(Boolean);
    return list.length ? list[0] + (list.length > 1 ? " et al." : "") : "";
  };

  function loadPrefs() {
    let p = {};
    try { p = JSON.parse(localStorage.getItem(PREFS_KEY)) || {}; } catch {}
    const valid = new Set(COLUMNS.map((c) => c.key));
    const columns = Array.isArray(p.columns) ? p.columns.filter((k) => valid.has(k)) : DEFAULT_COLUMNS;
    return {
      view: p.view === "table" ? "table" : "cards",
      columns: columns.includes("title") ? columns : ["title", ...columns],
      pageSize: PAGE_SIZES.includes(p.pageSize) ? p.pageSize : 20,
      sort: COLUMNS.some((c) => c.sort === p.sort) ? p.sort : "created",
      desc: p.desc !== false,
      nest: p.nest !== false,  // ilişkili yayınlar ana yayının altında (deneme; kapatılabilir)
      // Kullanıcının sürükleyerek ayarladığı kolon genişlikleri (piksel)
      widths: p.widths && typeof p.widths === "object" ? Object.fromEntries(
        Object.entries(p.widths).filter(([k, v]) => valid.has(k) && Number.isFinite(v) && v >= 40)) : {},
    };
  }
  const savePrefs = () => { try { localStorage.setItem(PREFS_KEY, JSON.stringify(prefs)); } catch {} };

  const hasFilter = () => !!(state.q || state.searchId || state.researchId || state.collectionId || state.yearFrom || state.yearTo ||
                             state.types.size || state.designs.size || state.langs.size || state.sources.size || state.relations.size || state.tags.size ||
                             [...state.exclude].some((x) => x !== "lang_excluded") || !state.exclude.has("lang_excluded")
                             || state.hasAbstract || state.minCited || state.langCheck || state.missing);

  // yalnızca dışlananlar istendiyse (İlişki süzgeci) varsayılan gizleme uygulanmaz
  const excludeList = () => [...state.exclude].filter((x) => !(x === "lang_excluded" && state.relations.has("lang_excluded")));
  function filterParams() {
    const p = new URLSearchParams();
    if (state.q) p.set("q", state.q);
    if (state.searchId) p.set("search_id", state.searchId);
    if (state.researchId) p.set("research_id", state.researchId);
    if (state.researchId && state.researchIncluded) p.set("research_included", "true");
    if (state.collectionId) p.set("collection_id", state.collectionId);
    if (state.yearFrom) p.set("year_from", state.yearFrom);
    if (state.yearTo) p.set("year_to", state.yearTo);
    for (const t of state.types) p.append("type", t);
    for (const d of state.designs) p.append("design", d);
    for (const l of state.langs) p.append("lang", l);
    for (const s of state.sources) p.append("source", s);
    for (const r of state.relations) p.append("rel", r);
    for (const g of state.tags) p.append("tag", g);
    for (const x of excludeList()) p.append("exclude", x);
    if (state.hasAbstract) p.set("has_abstract", "true");
    if (state.minCited) p.set("min_cited", state.minCited);
    if (state.langCheck) p.set("lang_check", state.langCheck);
    if (state.missing) p.set("missing", state.missing);
    if (state.scope === "fulltext") p.set("fulltext", "true");
    return p;
  }

  // --- açılır menüler (popover) ---
  let openPop = null;
  function openPopover(btn, pop, onOpen) {
    closePopover();
    onOpen?.();
    pop.style.transform = "";
    pop.hidden = false;
    // Dar ekranda menü pencereden taşmasın
    // (bölme taşan içeriği kırptığı için menü bulunduğu bölmenin içinde tutulur)
    const r = pop.getBoundingClientRect(), vw = document.documentElement.clientWidth;
    const pane = btn.closest(".pane")?.getBoundingClientRect();
    const lo = Math.max(8, (pane?.left ?? 0) + 8), hi = Math.min(vw, pane?.right ?? vw) - 8;
    const dx = r.left < lo ? lo - r.left : r.right > hi ? hi - r.right : 0;
    if (dx) pop.style.transform = `translateX(${dx}px)`;
    btn.setAttribute("aria-expanded", "true");
    openPop = { btn, pop };
  }
  function closePopover() {
    if (!openPop) return;
    openPop.pop.hidden = true;
    openPop.btn.setAttribute("aria-expanded", "false");
    openPop = null;
  }
  function bindPopover(btn, pop, onOpen) {
    btn.addEventListener("click", () => (pop.hidden ? openPopover(btn, pop, onOpen) : closePopover()));
  }
  document.addEventListener("mousedown", (e) => {
    if (openPop && !openPop.pop.contains(e.target) && !openPop.btn.contains(e.target)) closePopover();
  });
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && openPop) { const b = openPop.btn; closePopover(); b.focus(); }
  });

  /** Çoktan seçmeli filtre (onay kutulu açılır liste). */
  function multiSelect(root, label, onChange) {
    const btn = el("button", { type: "button", class: "tool ms-btn", "aria-haspopup": "true", "aria-expanded": "false" });
    const pop = el("div", { class: "popover", hidden: true });
    root.replaceChildren(btn, pop);
    let options = [], selected = new Set();
    const labelOf = (v) => (options.find((o) => o.value === v) || { label: v || "—" }).label;

    function refreshBtn() {
      const n = selected.size;
      btn.replaceChildren(el("span", { class: "flabel", text: label }),
        el("span", { class: "ms-val", text: n === 0 ? "Tümü" : n === 1 ? labelOf([...selected][0]) : `${n} seçili` }),
        el("span", { class: "caret", "aria-hidden": "true", text: "▾" }));
      btn.classList.toggle("active", n > 0);
    }
    function emit() { refreshBtn(); onChange(new Set(selected)); }
    function renderPop() {
      const clear = el("button", { type: "button", class: "link", text: "Temizle", disabled: !selected.size });
      clear.addEventListener("click", () => { selected.clear(); renderPop(); emit(); });
      const list = el("div", { class: "ms-list" });
      let group = null;
      for (const o of options) {
        if (o.group && o.group !== group) {  // gruplu seçenekler (yayın türleri: Kasghar sözlüğü)
          group = o.group;
          list.append(el("div", { class: "ms-group", text: o.group }));
        }
        const cb = el("input", { type: "checkbox" });
        cb.checked = selected.has(o.value);
        cb.addEventListener("change", () => {
          cb.checked ? selected.add(o.value) : selected.delete(o.value);
          clear.disabled = !selected.size;
          emit();
        });
        list.append(el("label", { class: "ms-opt" }, cb, el("span", { text: o.label }),
                       el("span", { class: "ms-count", text: nf.format(o.count) })));
      }
      pop.replaceChildren(el("div", { class: "pop-head" }, el("span", { text: label }), clear),
        options.length ? list : el("p", { class: "pop-empty", text: "Seçenek yok" }));
    }
    bindPopover(btn, pop, renderPop);
    refreshBtn();
    return {
      setOptions(opts) {
        options = opts;
        // Artık bulunmayan seçimleri koru: kullanıcı bilerek seçmişti
        for (const v of selected) if (!options.some((o) => o.value === v)) options.push({ value: v, label: v || "—", count: 0 });
        refreshBtn();
        if (!pop.hidden) renderPop();
      },
      clear() { selected.clear(); refreshBtn(); },
      setSelected(values) { selected = new Set(values); refreshBtn(); },
      options: () => options,
    };
  }

  /** Kaynak filtresi: onay kutulu liste (birden çok); kaynağın rengi ve kısaltmasıyla. Sayı gösterilmez: liste
   *  sayımları beklemeden /api/records/sources'tan gelir (kayıtları olan kaynaklar). */
  function sourceBoxes(root, onChange) {
    let options = [], selected = new Set(), loaded = false;
    function draw() {
      root.replaceChildren(...options.map((o, i) => {
        const cb = el("input", { type: "checkbox", value: o.value });
        cb.checked = selected.has(o.value);
        cb.addEventListener("change", () => {
          cb.checked ? selected.add(o.value) : selected.delete(o.value);
          onChange(new Set(selected));
        });
        return el("label", { class: "src-filter" }, cb,
          el("span", { class: `src-badge c${i % 3} src-${o.value}`, "aria-hidden": "true", text: sourceAbbr[o.value] || o.label.slice(0, 2) }),
          el("span", { class: "src-box-name", text: o.label }));
      }));
      if (!options.length) root.append(el("p", { class: "hint", text: t(loaded ? "Henüz kayıt yok." : "Yükleniyor…") }));
    }
    draw();
    return {
      setOptions(opts) {
        options = opts; loaded = true;
        for (const v of selected) if (!options.some((o) => o.value === v)) options.push({ value: v, label: sourceName(v) });
        draw();
      },
      clear() { selected.clear(); draw(); },
      setSelected(values) { selected = new Set(values); draw(); },
    };
  }

  /** Etiket filtresi: yazdıkça mevcut etiketler önerilir; seçilenler çip olarak (birden çok). Altında en çok
   *  kullanılan etiketler; tümü aranabilir bir listede (etiket sayısı çok olabilir). */
  const TOP_TAGS = 8;
  function tagFilter(root, onChange) {
    let options = [], selected = new Set(), active = -1;
    const input = el("input", { type: "search", id: "fTagInput", placeholder: t("Etiket yazın…"), autocomplete: "off",
                                role: "combobox", "aria-expanded": "false", "aria-autocomplete": "list", "aria-controls": "fTagSuggest" });
    const suggest = el("ul", { class: "tag-suggest", id: "fTagSuggest", role: "listbox", hidden: true });
    const chips = el("div", { class: "tag-chips" });
    const top = el("div", { class: "tag-top" });
    const allBtn = el("button", { type: "button", class: "link small" });
    const allPop = el("div", { class: "popover tag-all", hidden: true });
    root.replaceChildren(el("div", { class: "tag-input" }, input, suggest), chips, top,
                         el("div", { class: "menu-wrap" }, allBtn, allPop));
    const emit = () => { draw(); onChange(new Set(selected)); };
    const toggle = (v) => { selected.has(v) ? selected.delete(v) : selected.add(v); emit(); };
    const count = (v) => (options.find((o) => o.value === v) || { count: 0 }).count;
    const matches = () => {
      const q = input.value.trim().toLocaleLowerCase(LOCALE);
      return q ? options.filter((o) => !selected.has(o.value) && o.value.toLocaleLowerCase(LOCALE).includes(q)).slice(0, 12) : [];
    };
    function drawSuggest() {
      const list = matches();
      active = Math.min(active, list.length - 1);
      suggest.replaceChildren(...list.map((o, i) => {
        const li = el("li", { role: "option", "aria-selected": String(i === active), translate: "no" },
          el("span", { text: `# ${o.value}` }), el("span", { class: "ms-count", text: nf.format(o.count) }));
        li.addEventListener("mousedown", (e) => { e.preventDefault(); pick(o.value); });
        return li;
      }));
      if (input.value.trim() && !list.length) suggest.append(el("li", { class: "pop-empty", text: t("Eşleşen etiket yok") }));
      suggest.hidden = !input.value.trim();
      input.setAttribute("aria-expanded", String(!suggest.hidden));
    }
    function pick(v) { selected.add(v); input.value = ""; active = -1; drawSuggest(); emit(); input.focus(); }
    input.addEventListener("input", () => { active = 0; drawSuggest(); });
    input.addEventListener("keydown", (e) => {
      const list = matches();
      if (e.key === "ArrowDown") { e.preventDefault(); active = Math.min(list.length - 1, active + 1); drawSuggest(); }
      else if (e.key === "ArrowUp") { e.preventDefault(); active = Math.max(0, active - 1); drawSuggest(); }
      else if (e.key === "Enter") { e.preventDefault(); if (list[Math.max(0, active)]) pick(list[Math.max(0, active)].value); }
      else if (e.key === "Escape") { input.value = ""; drawSuggest(); }
      else if (e.key === "Backspace" && !input.value && selected.size) { selected.delete([...selected].pop()); emit(); }
    });
    input.addEventListener("blur", () => setTimeout(() => { suggest.hidden = true; input.setAttribute("aria-expanded", "false"); }, 120));
    function renderAll() {  // tüm etiketler: aranabilir, onay kutulu liste
      const find = el("input", { type: "search", placeholder: t("Etiketlerde ara…"), "aria-label": t("Etiketlerde ara") });
      const list = el("div", { class: "ms-list" });
      const fill = () => {
        const q = find.value.trim().toLocaleLowerCase(LOCALE);
        list.replaceChildren(...options.filter((o) => !q || o.value.toLocaleLowerCase(LOCALE).includes(q)).map((o) => {
          const cb = el("input", { type: "checkbox" });
          cb.checked = selected.has(o.value);
          cb.addEventListener("change", () => toggle(o.value));
          return el("label", { class: "ms-opt", translate: "no" }, cb, el("span", { text: `# ${o.value}` }),
                    el("span", { class: "ms-count", text: nf.format(o.count) }));
        }));
      };
      find.addEventListener("input", fill);
      fill();
      allPop.replaceChildren(el("div", { class: "pop-head" }, el("span", { text: t("Tüm etiketler") })), find, list);
      setTimeout(() => find.focus(), 0);
    }
    bindPopover(allBtn, allPop, renderAll);
    function draw() {
      chips.replaceChildren(...[...selected].map((v) => {
        const x = el("button", { type: "button", class: "tag-chip on", translate: "no", title: t("Kaldır") },
          `# ${v}`, el("span", { "aria-hidden": "true", text: " ×" }));
        x.addEventListener("click", () => toggle(v));
        return x;
      }));
      chips.hidden = !selected.size;
      const popular = options.filter((o) => !selected.has(o.value)).slice(0, TOP_TAGS);
      top.replaceChildren(...popular.map((o) => {
        const b = el("button", { type: "button", class: "tag-chip", translate: "no", title: t(`${nf.format(o.count)} eser`) },
          `# ${o.value}`, el("span", { class: "ms-count", text: ` ${nf.format(o.count)}` }));
        b.addEventListener("click", () => toggle(o.value));
        return b;
      }));
      top.hidden = !popular.length;
      allBtn.textContent = t(`Tüm etiketler (${nf.format(options.length)})`);
      allBtn.parentElement.hidden = options.length <= TOP_TAGS;
      input.hidden = false;
      input.placeholder = options.length ? t("Etiket yazın…") : t("Henüz etiket yok");
      input.disabled = !options.length && !selected.size;
      if (!allPop.hidden) renderAll();
    }
    draw();
    return {
      setOptions(opts) {
        options = [...opts].sort((a, b) => b.count - a.count || a.value.localeCompare(b.value, LOCALE));
        for (const v of selected) if (!options.some((o) => o.value === v)) options.push({ value: v, count: 0 });
        draw();
      },
      clear() { selected.clear(); draw(); },
      setSelected(values) { selected = new Set(values); draw(); },
    };
  }

  // --- başlatma ---
  async function init() {
    let status;
    try { status = await api("/api/db/status"); }
    catch (err) { status = { available: false, message: err.message }; }
    state.available = status.available;
    if (!status.available) {
      $("dbMsg").textContent = `${status.message} Veritabanına kaydetme ve kayıt listesi kullanılamıyor.`;
      $("dbMsg").hidden = false;
      document.body.classList.add("no-db");
      return;
    }
    try {
      for (const s of await api("/api/sources")) { sourceNames[s.id] = s.name; sourceAbbr[s.id] = s.abbr; }
    } catch {}
    bind();
    applyView();
    bindTools();
    // Başka sayfalardan bağlantılar (?search_id=, ?research_id=, ?tag=): süzgeç ilk yüklemeden önce
    // kurulur (eskiden önce tüm kütüphane listeleniyor, süzgeç sonra uygulanıyordu)
    const qs = new URLSearchParams(location.search);
    const deep = Number(qs.get("record"));  // İlişkiler sayfasından / Araştırmalar'dan
    // gömülü görünüm (Araştırmalar'daki yan bölme / pencere): yalnızca kaydın ayrıntısı; liste ve süzgeç
    // sayımları yüklenmez (1 milyon kayıtta gereksiz yük)
    if (document.documentElement.classList.contains("embed")) {
      // ayrıntıdaki başka kayıt bağlantıları (aynı eserin kayıtları, ilişkiler) gömülü görünümde kalır; Kütüphane'nin
      // diğer bağlantıları (süzgeçler) üst pencerede açılır
      document.addEventListener("click", (e) => {
        const a = e.target.closest?.('a[href^="/library"]');
        if (!a || e.defaultPrevented || e.button !== 0 || e.ctrlKey || e.metaKey) return;
        const u = new URL(a.href, location.href);
        e.preventDefault();
        if (u.searchParams.get("record")) { u.searchParams.set("embed", "1"); location.href = u.pathname + u.search; }
        else window.top.location.href = u.pathname + u.search;
      });
      if (deep) select(deep);
      return;
    }
    if (qs.get("research_id")) showResearch(qs.get("research_id"), !!qs.get("research_included"), qs.get("from"));
    if (qs.get("search_id")) state.searchId = qs.get("search_id");
    if (qs.get("collection_id")) state.collectionId = qs.get("collection_id");
    if (qs.get("tag")) state.tags = new Set([qs.get("tag")]);
    if (qs.get("missing")) showMissing(qs.get("missing"), false);   // 4.4.14 veri kalitesi raporundan
    if (qs.get("rel")) state.relations = new Set(qs.getAll("rel"));
    if ([...qs.keys()].length) history.replaceState(null, "", "/library");
    // Liste, filtre sayımlarını beklemeden yüklenir (sayımlar arkadan gelir)
    await Promise.all([loadSearches(), loadCollections(), loadPools(), loadSources(), loadFacets(), loadList()]);
    if (state.searchId) $("recSearch").value = state.searchId;
    if (qs.get("tag")) tagMs.setSelected?.([qs.get("tag")]);
    if (qs.get("rel")) relMs.setSelected?.(qs.getAll("rel"));
    attachActiveFetch();
    if (deep) select(deep);
  }

  function bind() {
    $("recQuery").addEventListener("input", () => {
      clearTimeout(qTimer);
      qTimer = setTimeout(() => { state.q = $("recQuery").value.trim(); reload(); }, 300);
    });
    $("recSearch").addEventListener("change", () => { state.searchId = $("recSearch").value; reload(); });
    $("recCollection").addEventListener("change", () => { state.collectionId = $("recCollection").value; reload(); });
    $("recPool").addEventListener("change", () => {
      const v = $("recPool").value;
      if (v) { showResearch(v, true); reload(); } else offResearch();
    });
    $("toCollectionBtn").addEventListener("click", toCollectionDialog);
    for (const id of ["fYearFrom", "fYearTo"]) {
      $(id).addEventListener("input", () => {
        clearTimeout(yearTimer);
        yearTimer = setTimeout(() => {
          const y = (v) => /^\d{1,4}$/.test(v) ? v : "";
          state.yearFrom = y($("fYearFrom").value.trim());
          state.yearTo = y($("fYearTo").value.trim());
          reload();
        }, 400);
      });
    }
    typeMs = multiSelect($("fType"), "Yayın türü", (set) => { state.types = set; reload(); });
    designMs = multiSelect($("fDesign"), "Çalışma türü", (set) => { state.designs = set; reload(); });
    langMs = multiSelect($("fLang"), "Dil", (set) => { state.langs = set; reload(); });
    sourceMs = sourceBoxes($("fSource"), (set) => { state.sources = set; reload(); });
    relMs = multiSelect($("fRel"), "İlişki", (set) => { state.relations = set; reload(); });
    tagMs = tagFilter($("fTag"), (set) => { state.tags = set; reload(); });
    // İçerik: literatür taramasının eski uygunluk ölçütleri (özet, ön baskı / geri çekilmiş hariç, atıf)
    $("fAbstract").addEventListener("change", (e) => { state.hasAbstract = e.target.checked; reload(); });
    for (const [id, key] of [["fNoPreprint", "preprint"], ["fNoRetracted", "retracted"], ["fNoUnsupported", "lang_excluded"]]) {
      $(id).addEventListener("change", (e) => { e.target.checked ? state.exclude.add(key) : state.exclude.delete(key); reload(); });
    }
    $("fLangCheck").addEventListener("change", (e) => { state.langCheck = e.target.value; langCheckHint(); reload(); });
    let citedTimer = null;
    $("fMinCited").addEventListener("input", () => {
      clearTimeout(citedTimer);
      citedTimer = setTimeout(() => {
        const v = $("fMinCited").value.trim();
        state.minCited = /^\d{1,8}$/.test(v) && Number(v) > 0 ? v : "";
        reload();
      }, 400);
    });
    // İlişkili yayınları iç içe göster (deneme): aç / kapat
    const nestBtn = $("nestBtn");
    nestBtn.setAttribute("aria-pressed", String(prefs.nest));
    nestBtn.addEventListener("click", () => {
      prefs.nest = !prefs.nest; savePrefs();
      nestBtn.setAttribute("aria-pressed", String(prefs.nest));
      renderItems();
    });

    const sortSel = $("recSort");
    for (const [v, t] of SORT_OPTIONS) sortSel.append(el("option", { value: v, text: t }));
    syncSortSelect();
    sortSel.addEventListener("change", () => {
      const [key, dir] = sortSel.value.split(":");
      setSort(key, dir === "desc");
    });

    $("fClear").addEventListener("click", clearFilters);
    for (const b of document.querySelectorAll("#scopeTabs [data-scope]")) {
      b.addEventListener("click", () => setScope(b.dataset.scope));
    }
    $("recRefresh").addEventListener("click", async () => {
      await Promise.all([loadSearches(), loadSources(), loadFacets()]);
      await loadList();
    });

    // Sayfalama
    $("recPrev").addEventListener("click", () => goPage(state.page - 1));
    $("recNext").addEventListener("click", () => goPage(state.page + 1));
    $("recPageInput").addEventListener("change", () => goPage(Number($("recPageInput").value) || 1));
    $("recPageInput").addEventListener("keydown", (e) => { if (e.key === "Enter") goPage(Number(e.target.value) || 1); });
    $("recPageSize").value = String(prefs.pageSize);
    $("recPageSize").addEventListener("change", () => {
      // Görünen ilk kayıt yeni sayfada da görünsün
      const first = (state.page - 1) * prefs.pageSize;
      prefs.pageSize = Number($("recPageSize").value);
      savePrefs();
      state.page = Math.floor(first / prefs.pageSize) + 1;
      loadList();
    });

    // Seçim
    $("selPage").addEventListener("change", (e) => checkPage(e.target.checked));
    $("selAll").addEventListener("click", checkAll);
    $("selNone").addEventListener("click", () => { state.checked.clear(); updateSelectionUi(); });


    // İşaretli kayıtları (eserleri) veritabanından sil
    $("delBtn").addEventListener("click", async () => {
      const ids = [...state.checked];
      if (!ids.length) return;
      const ok = await confirmDialog({
        title: t("Seçilen kayıtları sil"), danger: true, confirmText: t(`Evet, ${nf.format(ids.length)} kaydı sil`),
        message: t(`${nf.format(ids.length)} kayıt veritabanından kalıcı olarak silinecek. Birleştirilmiş eserlerde eserin tüm kaynak kayıtları (ör. Crossref + PubMed) ve ekli tam metin dosyaları da silinir. Bu işlem geri alınamaz; kayıtlar ancak yeniden arama yapılarak tekrar eklenebilir.`) });
      if (!ok) return;
      const box = $("oaStatus");
      try {
        const r = await api("/api/records/delete", { ids });
        state.checked.clear();
        if (ids.includes(state.selected)) {
          state.selected = null;
          $("recDetail").replaceChildren(el("p", { class: "placeholder", text: t("Ayrıntıları görmek için listeden bir kayıt seçin.") }));
        }
        box.className = "oa-status ok";
        box.textContent = t(`${nf.format(r.works)} eser (${nf.format(r.records)} kaynak kaydı) silindi` +
                            (r.files ? `; ${nf.format(r.files)} tam metin dosyası da silindi.` : "."));
        box.hidden = false;
        await Promise.all([loadSearches(), loadFacets()]);
        await loadList();
      } catch (err) {
        box.className = "oa-status err"; box.textContent = err.message; box.hidden = false;
      }
    });

    // Görünüm
    for (const b of $("viewSeg").querySelectorAll("button")) {
      b.addEventListener("click", () => { prefs.view = b.dataset.view; savePrefs(); applyView(); renderItems(); });
    }
    bindPopover($("colBtn"), $("colMenu"), renderColumnMenu);

    // Klavyeyle gezinme (her iki görünümde)
    const nav = (selector) => (e) => {
      if (e.key !== "ArrowDown" && e.key !== "ArrowUp") return;
      const items = [...$("listBody").querySelectorAll(selector)];
      const next = items[items.indexOf(document.activeElement) + (e.key === "ArrowDown" ? 1 : -1)];
      if (next) { e.preventDefault(); next.focus(); select(Number(next.dataset.id)); }
    };
    $("recList").addEventListener("keydown", nav(".rec-item"));
    $("recTable").addEventListener("keydown", nav("tbody tr[data-id]"));
  }

  function reload() { state.page = 1; loadList(); }

  // Her sekmenin (Kayıtlar / Tam metinler) arama kutusu ayrı tutulur: sekme değişince
  // diğerinin sorgusu taşınmaz, dönüldüğünde o sekmenin sorgusu ve sonuçları geri gelir.
  const queryByScope = {};
  function setScope(scope) {
    if (state.scope === scope) return;
    queryByScope[state.scope] = $("recQuery").value;
    state.scope = scope;
    $("recQuery").value = queryByScope[scope] || "";
    state.q = $("recQuery").value.trim();
    for (const b of document.querySelectorAll("#scopeTabs [data-scope]")) {
      b.setAttribute("aria-selected", String(b.dataset.scope === scope));
    }
    // Tam metinler sekmesinde her satırın tam metni var: yeşil vurgu kapatılır, seçim belirgin kalır
    $("records").classList.toggle("scope-ft", scope === "fulltext");
    $("recQuery").placeholder = scope === "fulltext"
      ? "Tam metinlerde ve başlık, yazar, dergi, DOI'de ara…"
      : "Başlık, yazar, dergi veya DOI ara…";
    reload();
  }

  // Araştırmalar'dan bağlantı (?research_id=): araştırmanın eserleri; kaldırılabilir bir süzgeç olarak gösterilir
  function offResearch() {
    state.researchId = ""; state.researchIncluded = false;
    $("recResearch").hidden = true; $("researchBar").hidden = true; $("recPool").value = "";
    reload();
  }
  async function showResearch(id, included = false, from = null) {
    state.researchId = id; state.researchIncluded = included;
    const box = $("recResearch"), bar = $("researchBar");
    const off = offResearch;
    if (included) {
      // araştırma havuzu: listelenen eser sayısı araştırmanın havuzundakiyle aynı olsun (varsayılan "desteklenmeyen
      // dildekileri gizle" süzgeci havuzdan eser düşürmesin)
      state.exclude.delete("lang_excluded"); $("fNoUnsupported").checked = false;
      if ([...$("recPool").options].some((o) => o.value === String(id))) $("recPool").value = String(id);
      else $("recPool").dataset.want = String(id);
    }
    const rm = el("button", { type: "button", class: "link", text: "✕", "aria-label": t("Araştırma süzgecini kaldır") });
    rm.addEventListener("click", off);
    const name = el("a", { href: `/research?p=${id}`, text: `#${id}` });
    box.replaceChildren(el("span", { text: (included ? t("Araştırma havuzu:") : t("Araştırma:")) + " " }), name, " ", rm);
    box.hidden = false;
    // liste üstünde belirgin şerit: hangi araştırmanın eserleri ve araştırmaya dönüş
    const back = el("a", { class: "button-link", href: `/research?p=${id}${from ? `&step=${encodeURIComponent(from)}` : ""}`, text: t("← Araştırmaya dön") });
    const title = el("b", { text: `#${id}` });
    const clear = el("button", { type: "button", class: "link", text: t("Süzgeci kaldır") });
    clear.addEventListener("click", off);
    bar.replaceChildren(back, el("span", {}, t(included ? "Araştırma havuzundaki eserler:" : "Araştırmanın eserleri:"), " ", title), clear);
    bar.hidden = false;
    try { const r = await api(`/api/research/${id}`); name.textContent = r.name; title.textContent = r.name; } catch {}
  }

  // 4.4.14 eksik bilgi süzgeci (veri kalitesi raporundan; db.MISSING_FILTERS): kaldırılabilir not olarak gösterilir
  const MISSING_LABELS = { no_abstract: "Özeti yok", no_authors: "Yazarı yok", no_year: "Yayın yılı yok", no_container: "Dergi / yayın yeri yok",
                           no_doi: "DOI'si yok", no_language: "Dili belirlenmemiş", no_type: "Yayın türü belirsiz" };
  function showMissing(key, load = true) {
    state.missing = MISSING_LABELS[key] ? key : "";
    const box = $("recMissing");
    if (state.missing) {
      const rm = el("button", { type: "button", class: "link", text: "✕", "aria-label": t("Eksik bilgi süzgecini kaldır") });
      rm.addEventListener("click", () => showMissing(""));
      box.replaceChildren(el("span", { text: t("Eksik bilgi:") + " " }), el("b", { text: t(MISSING_LABELS[key]) }), " ", rm);
    }
    box.hidden = !state.missing;
    if (load) reload();
  }

  function clearFilters() {
    state.q = state.searchId = state.researchId = state.collectionId = state.yearFrom = state.yearTo = "";
    $("recCollection").value = ""; $("recPool").value = "";
    state.researchIncluded = false;
    $("recResearch").hidden = true; $("researchBar").hidden = true;
    state.types = new Set(); state.designs = new Set(); state.langs = new Set(); state.sources = new Set();
    $("recQuery").value = $("recSearch").value = $("fYearFrom").value = $("fYearTo").value = "";
    typeMs.clear(); designMs.clear(); langMs.clear(); sourceMs.clear(); relMs.clear(); tagMs.clear(); state.relations = new Set(); state.tags = new Set();
    state.exclude = new Set(["lang_excluded"]); state.hasAbstract = false; state.minCited = "";
    $("fAbstract").checked = $("fNoPreprint").checked = $("fNoRetracted").checked = false;
    $("fNoUnsupported").checked = true;
    $("fMinCited").value = "";
    state.langCheck = ""; $("fLangCheck").value = ""; langCheckHint();
    showMissing("", false);
    reload();
  }

  function setSort(key, desc) {
    prefs.sort = key; prefs.desc = desc;
    savePrefs();
    syncSortSelect();
    reload();
  }

  function syncSortSelect() {
    const sel = $("recSort");
    const value = `${prefs.sort}:${prefs.desc ? "desc" : "asc"}`;
    sel.querySelector("option[data-custom]")?.remove();
    if (!SORT_OPTIONS.some(([v]) => v === value)) {
      const col = COLUMNS.find((c) => c.sort === prefs.sort);
      sel.append(el("option", { value, "data-custom": true,
                                text: `${col ? col.label : prefs.sort}: ${prefs.desc ? "azalan" : "artan"}` }));
    }
    sel.value = value;
  }

  function goPage(n) {
    const pages = Math.max(1, Math.ceil(state.total / prefs.pageSize));
    n = Math.min(Math.max(1, Math.floor(n)), pages);
    $("recPageInput").value = n;
    if (n !== state.page) { state.page = n; loadList(); }
  }

  // --- veri ---
  async function loadSearches() {
    let list = [];
    try { list = await api("/api/searches"); } catch { return; }
    const sel = $("recSearch");
    sel.replaceChildren(
      el("option", { value: "", text: "Tüm aramalar" }),
      ...list.map((s) => el("option", { value: s.id, text:
        `#${s.id} ${sourceName(s.source)} “${s.keywords}”${yearRange(s)} · ${nf.format(s.record_count)} kayıt · ${fmtDate(s.created_at)}` +
        (STATUS[s.status] ? ` (${STATUS[s.status]})` : "") })));
    if (!list.some((s) => String(s.id) === String(state.searchId))) state.searchId = "";
    sel.value = state.searchId;
  }

  // Kaynak filtresi sayımlardan bağımsız ve anında (kayıtları olan kaynaklar, kaynak sırasıyla)
  async function loadSources() {
    let list;
    try { list = await api("/api/records/sources"); } catch { return; }
    const order = Object.keys(sourceNames);
    list.sort((a, b) => (order.indexOf(a) + 1 || 99) - (order.indexOf(b) + 1 || 99));
    sourceMs.setOptions(list.map((v) => ({ value: v, label: sourceName(v) })));
  }

  async function loadFacets() {
    if (EMBED) return;   // gömülü ayrıntı görünümünde liste / sayım yok
    let f;
    try { f = await api("/api/records/facets"); } catch { return; }
    typeMs.setOptions(f.types.map((t) => ({ value: t.value, label: t.value || "Belirtilmemiş", count: t.count, group: t.group_label })));
    typeVocab = f.types.map((t) => t.value).filter(Boolean);
    designMs.setOptions((f.designs || []).map((t) => ({ value: t.value, label: t.value || "Belirtilmemiş", count: t.count, group: t.group_label })));
    langMs.setOptions(f.languages.map((l) => ({ value: l.value, label: langName(l.value), count: l.count })));
    relMs.setOptions(REL_OPTIONS.map(([value, label]) => ({ value, label, count: f.relations?.[value] ?? 0 })));
    tagMs.setOptions((f.tags || []).map((g) => ({ value: g.value, label: g.value, count: g.count })));
    $("ftCount").textContent = nf.format(f.fulltext_works || 0);
    $("fYearFrom").placeholder = f.years.min ?? "ilk";
    $("fYearTo").placeholder = f.years.max ?? "son";
  }

  // Liste yüklenirken (kısa sürmezse) liste alanında kitap animasyonu
  let loaderTimer = null;
  function showLoading(on) {
    clearTimeout(loaderTimer);
    const body = $("listBody");
    if (!on) { body.classList.remove("is-loading"); body.querySelector(".book-loader")?.remove(); return; }
    loaderTimer = setTimeout(() => {
      if (!body.querySelector(".book-loader")) body.append(bookLoader(t("Kayıtlar yükleniyor…")));
      body.classList.add("is-loading");
    }, 180);
  }

  async function loadList() {
    if (EMBED) return;   // gömülü ayrıntı görünümünde liste / sayım yok
    const token = ++loadToken;
    showLoading(true);
    const p = filterParams();
    p.set("page", state.page);
    p.set("page_size", prefs.pageSize);
    p.set("sort", prefs.sort);
    p.set("desc", prefs.desc);
    $("fClear").hidden = !hasFilter();
    let data;
    try { data = await api(`/api/records?${p}`); }
    catch (err) {
      if (token !== loadToken) return;
      showLoading(false);
      state.items = [];
      state.total = 0;
      const msg = el("li", { class: "rec-empty err", text: err.message });
      $("recList").replaceChildren(msg);
      $("recTable").replaceChildren(el("tbody", {}, el("tr", {}, el("td", { class: "rec-empty err", text: t(err.message) }))));
      $("recTotal").textContent = "";
      return;
    }
    if (token !== loadToken) return;  // daha yeni bir istek var
    showLoading(false);
    state.total = data.total;
    state.grand = data.grand_total;
    state.grandRecords = data.grand_records;
    const pages = Math.max(1, Math.ceil(data.total / prefs.pageSize));
    if (state.page > pages) { state.page = pages; return loadList(); }
    state.items = data.items;
    state.hlTerms = data.highlight_terms || [];
    renderItems();
    renderSummary();
    $("recPages").textContent = nf.format(pages);
    $("recPageInput").value = state.page;
    $("recPageInput").max = pages;
    $("recPrev").disabled = state.page <= 1;
    $("recNext").disabled = state.page >= pages;
  }

  function renderSummary() {
    const { total, grand, page } = state;
    // liste eser başınadır: aynı yayının farklı kaynaklardan gelen kayıtları tek satırda (mükerrer kayıt taraması ve
    // Mükerrer kayıtlar sayfası ise tek tek kayıtları sayar); toplam kayıt sayısı ayrıca gösterilir
    const recs = state.grandRecords && state.grandRecords !== grand ? ` (${nf.format(state.grandRecords)} kayıt)` : "";
    let text;
    if (!total) {
      text = hasFilter() ? `Filtreyle eşleşen eser yok · toplam ${nf.format(grand)} eser` + recs : "Henüz kayıt yok";
    } else {
      const from = (page - 1) * prefs.pageSize + 1;
      const to = Math.min(total, page * prefs.pageSize);
      const range = `${nf.format(from)}–${nf.format(to)}`;
      text = hasFilter() && total !== grand
        ? `${nf.format(total)} eşleşen eserden ${range} gösteriliyor · toplam ${nf.format(grand)} eser` + recs
        : `${nf.format(total)} eserden ${range} gösteriliyor` + recs;
    }
    $("recTotal").textContent = text;
    $("recTotal").title = t("Aynı yayının farklı kaynaklardan (veya aramalardan) gelen kayıtları tek eser olarak listelenir.");
  }

  // --- görünümler ---
  function applyView() {
    const table = prefs.view === "table";
    for (const b of $("viewSeg").querySelectorAll("button")) {
      b.setAttribute("aria-pressed", String(b.dataset.view === prefs.view));
    }
    $("recList").hidden = table;
    $("tableWrap").hidden = !table;
    $("colWrap").hidden = !table;
    if (!table && openPop?.pop === $("colMenu")) closePopover();
  }

  function renderItems() {
    if (prefs.view === "table") renderTable(); else renderCards();
    updateSelectionUi();
  }

  function emptyText() {
    if (state.scope === "fulltext" && !hasFilter()) {
      return "Henüz tam metni olan kayıt yok. Bir kaydın ayrıntısından veya İşlemler > İçe aktar menüsünden PDF ekleyebilirsiniz.";
    }
    return hasFilter() ? "Filtreyle eşleşen kayıt yok."
                       : "Henüz kayıt yok. Literatür taraması ile kaynaklarda arayıp kayıtları veritabanına ekleyin.";
  }

  function rowCheckbox(id) {
    const cb = el("input", { type: "checkbox", class: "row-check", "data-id": id, "aria-label": t("Kaydı seç") });
    cb.checked = state.checked.has(id);
    cb.addEventListener("click", (e) => e.stopPropagation());
    cb.addEventListener("change", () => {
      cb.checked ? state.checked.add(id) : state.checked.delete(id);
      updateSelectionUi();
    });
    return cb;
  }

  function onPick(id, e) {
    select(id);
    // Dar ekranda ayrıntı listenin altında kalır; fareyle/dokunarak seçince oraya kaydır
    if (e.detail > 0 && matchMedia("(max-width: 1180px)").matches) {
      $("recDetail").scrollIntoView({ behavior: "smooth", block: "start" });
    }
  }

  // İlk kurulum / boş veritabanı: "Başlarken" kartı
  function startCard() {
    const step = (n, title, text, link) => el("li", {}, el("span", { class: "gs-no", text: n }),
      el("div", {}, el("b", { text: t(title) }), el("p", { text: t(text) }), link || null));
    return el("li", { class: "rec-empty getting-started" },
      el("h3", { text: t("Başlarken") }),
      el("p", { class: "hint", text: t("Veritabanında henüz kayıt yok. Üç adımda başlayabilirsiniz:") }),
      el("ol", {},
        step("1", "Kaynakları ayarlayın (isteğe bağlı)", "Crossref ve PubMed için iletişim e-postası, OpenAlex için ücretsiz API anahtarı daha yüksek hız ve kota sağlar.",
             el("a", { href: "/admin#settings/sources", text: t("Admin > Ayarlar > Kaynaklar →") })),
        step("2", "İlk aramanızı yapın", "Literatür taraması sayfasında kaynakları seçin, anahtar kelimeleri ve yıl aralığını yazıp aramayı başlatın; sonuçlar veritabanına kaydedilir.",
             el("a", { href: "/", text: t("Literatür taraması →") })),
        step("3", "Kayıtlarla çalışın", "Kaydedilen kayıtlar burada listelenir: filtreleyin, etiketleyin, düzeltin; İşlemler menüsünden dışa aktarın, başka uygulamalardan içe aktarın veya açık erişim tam metinlerini indirin.")),
      el("p", {}, el("a", { href: "/help", text: t("Kullanım kılavuzunu açın →") })));
  }

  // --- ilişkili yayınlar iç içe (deneme): ana yayın (yayımlanmış / yeni sürüm / özgün makale) altında ön baskı,
  // eski sürüm ve bildirimler. Alt yayın sayfada ayrıca listeleniyorsa yalnızca ana yayının altında gösterilir.
  const FAMILY_LABEL = { preprint: "Preprint", version: "Earlier version", correction: "Correction",
                         retraction: "Retraction notice", concern: "Expression of concern" };
  const FAMILY_CLASS = { preprint: "t-preprint", version: "t-preprint", correction: "t-notice", retraction: "t-notice", concern: "t-notice" };
  const nestOn = () => prefs.nest !== false && state.scope === "all";
  function visibleItems() {
    if (!nestOn()) return state.items;
    const onPage = new Set(state.items.map((r) => r.work_id));
    return state.items.filter((r) => !(r.parents || []).some((p) => onPage.has(p) && p !== r.work_id));
  }
  const familyOf = (r) => (nestOn() && r.children?.length ? r.children : []);
  function familyBlock(r) {
    const kids = familyOf(r);
    if (!kids.length) return null;
    return el("ul", { class: "rec-family", "aria-label": t("İlişkili yayınlar") }, ...kids.map((c) => {
      if (!c.id) return el("li", {}, externalChild(c));
      const b = el("button", { type: "button", class: "fam-item", "data-id": c.id, "aria-current": String(c.id === state.selected) },
        el("span", { class: `mini-tag ${FAMILY_CLASS[c.kind] || ""}`, text: FAMILY_LABEL[c.kind] || c.kind }),
        el("span", { class: "fam-title", text: c.title || t("(başlıksız)") }),
        el("span", { class: "fam-meta", text: [c.year, sourceName(c.source)].filter(Boolean).join(" · ") }));
      b.addEventListener("click", (e) => onPick(c.id, e));
      return el("li", {}, b);
    }));
  }

  // Veritabanında olmayan alt yayın: DOI / PMID bağlantısı (kayıt açılmaz)
  const extLink = (x) => x?.doi ? ["https://doi.org/" + x.doi, "DOI " + x.doi]
    : x?.pmid ? ["https://pubmed.ncbi.nlm.nih.gov/" + x.pmid + "/", "PMID " + x.pmid] : null;
  function externalChild(c) {
    const link = extLink(c.external);
    return el(link ? "a" : "span", { class: "fam-item ext", href: link?.[0], target: link ? "_blank" : null, rel: link ? "noopener" : null,
                                     title: t("Veritabanında yok") },
      el("span", { class: `mini-tag ${FAMILY_CLASS[c.kind] || ""}`, text: FAMILY_LABEL[c.kind] || c.kind }),
      el("span", { class: "fam-title", translate: "no", text: link ? link[1] : "—" }),
      el("span", { class: "fam-meta", text: t("veritabanında yok") + (link ? " ↗" : "") }));
  }

  function renderCards() {
    const ul = $("recList");
    if (!state.items.length) {
      ul.replaceChildren(!hasFilter() && !state.grand && state.scope !== "fulltext" ? startCard()
        : el("li", { class: "rec-empty", text: emptyText() }));
      return;
    }
    ul.replaceChildren(...visibleItems().map((r) => {
      // E-posta kutusu düzeni: gönderen yerine yazar, tarih yerine yıl, konu yerine başlık
      const btn = el("button", { type: "button", class: "rec-item", "data-id": r.id,
                                 "aria-current": String(r.id === state.selected) },
        el("div", { class: "rec-top" },
          el("span", { class: "rec-who", text: recAuthors(r.authors) || t("Yazar bilgisi yok") }),
          el("span", { class: "rec-year", text: r.year ?? "" })),
        el("div", { class: "rec-title" }, markTerms(r.title || t("(başlıksız)"), state.hlTerms)),
        matchBlock(r),
        snippetBlock(r),
        el("div", { class: "rec-sub" },
          el("span", { class: "rec-container", text: r.container || r.doi || "" }),
          r.has_fulltext ? el("span", { class: "mini-tag ft", title: t("Tam metni var"), text: "Full text" }) : null,
          ...relTags(r.rel),
          r.type_label ? el("span", { class: "mini-tag" + typeClass(r.type_label), text: recType(r.type_label) }) : null,
          r.design_label ? el("span", { class: "mini-tag" + typeClass(r.design_label) + (r.design_reliable ? "" : " unsure"),
                                        title: r.design_reliable ? t("Çalışma türü (MEDLINE)") : t("Çalışma türü (kaynağın bildirdiği; güvenilir değil)"),
                                        text: recType(r.design_label) }) : null,
          r.work_size > 1
            ? el("span", { class: "mini-tag src merged", title: t(`Aynı eser ${r.work_size} kayıtla birleştirildi`),
                           text: `⧉ ${(r.work_sources || [r.source]).map(sourceName).join(" + ")}` })
            : el("span", { class: `mini-tag src src-${r.source}`, text: sourceName(r.source) }),
          r.language ? el("span", { class: "mini-tag lang", text: r.language.toUpperCase(), title: recLang(r.language) }) : null,
          ...(r.tags || []).map((g) => el("span", { class: "mini-tag user", translate: "no", title: t("Etiket"), text: `# ${g}` }))));
      btn.addEventListener("click", (e) => onPick(r.id, e));
      const fam = familyBlock(r);
      return el("li", { class: "rec-row" + (r.has_fulltext ? " has-ft" : "") + (r.rel?.retracted ? " is-retracted" : "") + (fam ? " has-family" : ""), "data-id": r.id },
        el("label", { class: "rec-check", title: "Seç" }, rowCheckbox(r.id)), btn, fam);
    }));
  }

  // Tam metin aramasında eşleşen parçalar: aranan kelimeler <mark> ile işaretlenir
  function markTerms(text, terms) {
    const frag = document.createDocumentFragment();
    const words = (terms || []).filter(Boolean).map((w) => w.replace(/[.*+?^${}()|[\]\\]/g, "\\$&"));
    if (!words.length) { frag.append(text); return frag; }
    const re = new RegExp(`(${words.sort((a, b) => b.length - a.length).join("|")})`, "giu");
    text.split(re).forEach((part, i) => frag.append(i % 2 ? el("mark", { text: part }) : part));
    return frag;
  }
  // Aramada sonucun nerede eşleştiği: Başlık · Yazar · Dergi · Özet · Konular · DOI · Tam metin
  const MATCH_LABELS = { title: "Başlık", author: "Yazar", journal: "Dergi", abstract: "Özet", keyword: "Konular",
                         doi: "DOI", fulltext: "Tam metin" };
  function matchChips(r) {
    const f = r.match?.fields || [];
    if (!f.length) return null;
    const total = Object.values(r.hit_counts || {}).reduce((a, b) => a + b, 0);
    return el("span", { class: "match-chips", title: t("Aranan kelimelerin bulunduğu alanlar") },
      el("span", { class: "match-label", text: t("Eşleşme:") }),
      ...f.map((k) => el("span", { class: `match-chip m-${k}`,
        text: t(MATCH_LABELS[k] || k) + (k === "fulltext" && total ? ` ×${nf.format(total)}` : "") })));
  }
  function matchBlock(r) {
    const chips = matchChips(r);
    if (!chips) return null;
    const abs = r.match.abstract && !(r.snippets || []).length
      ? el("div", { class: "rec-snippet abs" }, el("p", {}, el("b", { text: t("Özet") + ": " }), markTerms(r.match.abstract, state.hlTerms)))
      : null;
    return el("div", { class: "rec-match" }, chips, abs);
  }

  function snippetBlock(r) {
    const passages = r.snippets || (r.snippet ? [r.snippet] : []);
    if (!passages.length) return null;
    const counts = Object.entries(r.hit_counts || {}).filter(([, n]) => n > 0);
    return el("div", { class: "rec-snippet" },
      el("p", { class: "snip-head", text: t("Tam metinden") }),
      ...passages.map((p) => el("p", {}, markTerms(p, state.hlTerms))),
      counts.length ? el("p", { class: "snip-counts", text: t("Tam metinde geçiş: ") +
        counts.map(([w, n]) => `${w} ×${nf.format(n)}`).join(" · ") }) : null);
  }

  function cellValue(col, r) {
    switch (col.key) {
      case "title": return r.title || t("(başlıksız)");
      case "authors": return recAuthors(r.authors);
      case "year": return r.year ?? "";
      case "container": return r.container || "";
      case "type": return recType(r.type_label);
      case "language": return r.language ? recLang(r.language) : "";
      case "publisher": return r.publisher || "";
      case "doi": return r.doi || "";
      case "cited": return r.cited_by != null ? nf.format(r.cited_by) : "";
      case "created": return fmtDay(r.created_at);
      case "source": return (r.work_sources || [r.source]).map(sourceName).join(" + ");
    }
    return "";
  }

  function renderTable() {
    const cols = COLUMNS.filter((c) => prefs.columns.includes(c.key));
    const table = $("recTable");
    // Başlık kolonu kalan genişliği alır (en az TITLE_MIN); diğerleri sabit genişlikte.
    // table-layout: fixed tablolarda min-width işlemediği için max() kullanılır.
    const colW = (c) => prefs.widths[c.key] || c.width;
    const fitTable = () => {
      table.style.width = `max(100%, ${cols.reduce((n, c) => n + (colW(c) || TITLE_MIN), 40)}px)`;
    };
    fitTable();

    const headCb = el("input", { type: "checkbox", id: "selPageHead", "aria-label": "Sayfadakileri seç" });
    headCb.addEventListener("change", () => checkPage(headCb.checked));
    const headRow = el("tr", {}, el("th", { class: "c-chk" }, headCb));
    for (const c of cols) {
      const active = prefs.sort === c.sort;
      const btn = el("button", { type: "button", class: "th-sort" },
        el("span", { text: c.label }),
        el("span", { class: "arrow", "aria-hidden": "true", text: active ? (prefs.desc ? "▼" : "▲") : "" }));
      btn.addEventListener("click", () => setSort(c.sort, active ? !prefs.desc : DESC_FIRST.has(c.sort)));
      // Sağ kenardaki tutamak: sürükleyerek genişlik, çift tıklama varsayılan genişlik
      const grip = el("span", { class: "col-resizer", role: "separator", "aria-orientation": "vertical",
                                title: t("Sürükleyerek kolon genişliğini ayarlayın · çift tıklama: varsayılan") });
      const th = el("th", { class: c.num ? "num" : null, style: colW(c) ? `width:${colW(c)}px` : null,
                            "aria-sort": active ? (prefs.desc ? "descending" : "ascending") : null }, btn, grip);
      grip.addEventListener("click", (e) => e.stopPropagation());
      grip.addEventListener("pointerdown", (e) => {
        e.preventDefault();
        grip.setPointerCapture(e.pointerId);
        const startX = e.clientX, startW = th.getBoundingClientRect().width;
        document.body.classList.add("resizing");
        const move = (ev) => {
          prefs.widths[c.key] = Math.round(Math.max(c.key === "title" ? 160 : 48, Math.min(900, startW + ev.clientX - startX)));
          th.style.width = `${prefs.widths[c.key]}px`;
          fitTable();
        };
        grip.addEventListener("pointermove", move);
        grip.addEventListener("pointerup", () => {
          grip.removeEventListener("pointermove", move);
          document.body.classList.remove("resizing");
          savePrefs();
        }, { once: true });
      });
      grip.addEventListener("dblclick", () => {
        delete prefs.widths[c.key];
        th.style.width = c.width ? `${c.width}px` : "";
        fitTable(); savePrefs();
      });
      headRow.append(th);
    }

    const tbody = el("tbody");
    if (!state.items.length) {
      tbody.append(el("tr", {}, el("td", { colspan: cols.length + 1, class: "rec-empty", text: t(emptyText()) })));
    }
    for (const r of visibleItems()) {
      const tr = el("tr", { tabindex: "0", "data-id": r.id, "aria-selected": String(r.id === state.selected),
                            class: [r.has_fulltext ? "has-ft" : "", r.rel?.retracted ? "is-retracted" : ""].join(" ").trim() || null,
                            title: r.rel?.retracted ? t("Geri çekilmiş yayın") : r.has_fulltext ? t("Tam metni var") : null },
        el("td", { class: "c-chk" }, rowCheckbox(r.id)),
        ...cols.map((c) => {
          const v = String(cellValue(c, r));
          const cls = [c.num ? "num" : "", c.key === "title" ? "c-title" : ""].join(" ").trim() || null;
          if (c.key === "title" && ((r.rel && Object.keys(r.rel).length) || r.match)) {
            return el("td", { class: cls, title: v || null }, ...relTags(r.rel), " ",
                      markTerms(v, state.hlTerms), r.match ? " " : null, matchChips(r));
          }
          return el("td", { class: cls, title: v || null, text: v });
        }));
      tr.addEventListener("click", (e) => onPick(r.id, e));
      tr.addEventListener("keydown", (e) => { if (e.key === "Enter") { e.preventDefault(); select(r.id); } });
      tbody.append(tr);
      for (const c of familyOf(r)) {  // ilişkili yayınlar ana satırın altında, girintili
        if (!c.id) {
          tbody.append(el("tr", { class: "fam-row ext" }, el("td", { class: "c-chk" }),
            el("td", { colspan: cols.length, class: "c-title" }, el("span", { class: "fam-branch", "aria-hidden": "true", text: "↳ " }), externalChild(c))));
          continue;
        }
        const ftr = el("tr", { tabindex: "0", class: "fam-row", "data-id": c.id, "aria-selected": String(c.id === state.selected) },
          el("td", { class: "c-chk" }),
          el("td", { colspan: cols.length, class: "c-title" },
            el("span", { class: "fam-branch", "aria-hidden": "true", text: "↳ " }),
            el("span", { class: `mini-tag ${FAMILY_CLASS[c.kind] || ""}`, text: FAMILY_LABEL[c.kind] || c.kind }), " ",
            el("span", { text: c.title || t("(başlıksız)") }),
            el("span", { class: "fam-meta", text: " · " + [c.year, sourceName(c.source)].filter(Boolean).join(" · ") })));
        ftr.addEventListener("click", (e) => onPick(c.id, e));
        ftr.addEventListener("keydown", (e) => { if (e.key === "Enter") { e.preventDefault(); select(c.id); } });
        tbody.append(ftr);
      }
    }
    table.replaceChildren(el("thead", {}, headRow), tbody);
  }

  function renderColumnMenu() {
    const list = el("div", { class: "ms-list" });
    for (const c of COLUMNS) {
      const cb = el("input", { type: "checkbox", disabled: !!c.fixed });
      cb.checked = prefs.columns.includes(c.key);
      cb.addEventListener("change", () => {
        // Kolon sırası her zaman COLUMNS sırasıdır
        const on = new Set(prefs.columns);
        cb.checked ? on.add(c.key) : on.delete(c.key);
        prefs.columns = COLUMNS.filter((x) => on.has(x.key)).map((x) => x.key);
        savePrefs();
        renderItems();
      });
      list.append(el("label", { class: "ms-opt" }, cb, el("span", { text: c.label })));
    }
    const reset = el("button", { type: "button", class: "link", text: "Varsayılan" });
    reset.addEventListener("click", () => {
      prefs.columns = [...DEFAULT_COLUMNS]; savePrefs(); renderItems(); renderColumnMenu();
    });
    $("colMenu").replaceChildren(el("div", { class: "pop-head" }, el("span", { text: "Gösterilen kolonlar" }), reset), list);
  }

  // --- seçim ---
  function updateSelectionUi() {
    const n = state.checked.size;
    $("delBtn").disabled = !n;
    $("delBtn").textContent = n ? t(`🗑 Seçilenleri sil (${nf.format(n)})`) : t("🗑 Seçilenleri sil");
    $("selCount").hidden = !n;
    $("selCount").textContent = `${nf.format(n)} seçili`;
    $("selNone").hidden = !n;
    $("selAll").textContent = hasFilter() ? `Eşleşen tümünü seç (${nf.format(state.total)})`
                                          : `Tümünü seç (${nf.format(state.total)})`;
    $("selAll").disabled = !state.total;

    const ids = state.items.map((r) => r.id);
    const onPage = ids.filter((id) => state.checked.has(id)).length;
    for (const cb of [$("selPage"), $("selPageHead")]) {
      if (!cb) continue;
      cb.checked = ids.length > 0 && onPage === ids.length;
      cb.indeterminate = onPage > 0 && onPage < ids.length;
      cb.disabled = !ids.length;
    }
    for (const cb of $("listBody").querySelectorAll(".row-check")) {
      const on = state.checked.has(Number(cb.dataset.id));
      cb.checked = on;
      cb.closest(".rec-row, tr")?.classList.toggle("checked", on);
    }
  }

  function checkPage(on) {
    for (const r of state.items) on ? state.checked.add(r.id) : state.checked.delete(r.id);
    updateSelectionUi();
  }

  async function checkAll() {
    $("selAll").disabled = true;
    try {
      const ids = await api(`/api/records/ids?${filterParams()}`);
      for (const id of ids) state.checked.add(id);
    } catch (err) {
      alert(t(`Kayıtlar seçilemedi: ${err.message}`));
    }
    updateSelectionUi();
  }

  // --- dışa / içe aktarma (metaveri ve tam metin PDF'leri) ---
  function exportBody(fmt, scope) {
    const body = { format: fmt, sort: prefs.sort, desc: prefs.desc };
    if (scope === "selected") {
      body.ids = [...state.checked];
      body.label = "secili";
    } else {
      Object.assign(body, {
        q: state.q || null, search_id: state.searchId ? Number(state.searchId) : null,
        research_id: state.researchId ? Number(state.researchId) : null,
        research_included: !!(state.researchId && state.researchIncluded),
        collection_id: state.collectionId ? Number(state.collectionId) : null,
        year_from: state.yearFrom ? Number(state.yearFrom) : null,
        year_to: state.yearTo ? Number(state.yearTo) : null,
        types: [...state.types], designs: [...state.designs], languages: [...state.langs], sources: [...state.sources],
        relations: [...state.relations], tags: [...state.tags], fulltext: state.scope === "fulltext",
        exclude: excludeList(), has_abstract: state.hasAbstract, min_cited: state.minCited ? Number(state.minCited) : null,
        lang_check: state.langCheck || null, missing: state.missing || null,
        label: state.searchId ? `arama_${state.searchId}` : (hasFilter() ? "filtre" : "tumu"),
      });
    }
    return body;
  }

  // Dışa / içe aktarma bölümleri (☰ Araçlar menüsünün sekmeleri)
  function exportPanel(show, busy) {
    const n = state.checked.size;
    let scope = n ? "selected" : "filter";
    const radio = (value, text, disabled) => {
      const r = el("input", { type: "radio", name: "ioScope", value, disabled });
      if (disabled) r.dataset.keepDisabled = "1";
      r.checked = scope === value;
      r.addEventListener("change", () => { scope = value; });
      return el("label", { class: "io-scope" + (disabled ? " disabled" : "") }, r, el("span", { text }));
    };
    const filterText = hasFilter() || state.scope === "fulltext"
      ? `Filtreye uyan tüm kayıtlar (${nf.format(state.total)})` : `Tüm kayıtlar (${nf.format(state.total)})`;
    const formats = el("div", { class: "io-grid" });
    for (const f of EXPORT_FORMATS) {
      const b = el("button", { type: "button", class: "io-item" },
        el("b", { text: f.name }), el("span", { text: `${f.ext} · ${f.hint}` }));
      b.addEventListener("click", () => doExport(f.id, f.ext, scope, show, busy));
      formats.append(b);
    }
    const pdfBtn = el("button", { type: "button", class: "io-item wide pdf" },
      el("b", { text: "Tam metinler (PDF)" }), el("span", { text: ".zip · kayıtların ekli PDF dosyaları" }));
    pdfBtn.addEventListener("click", () => doExport("pdf", ".zip", scope, show, busy));
    const bibBtn = el("button", { type: "button", class: "io-item wide" },
      el("b", { text: t("Kaynakça oluştur…") }), el("span", { text: t("APA, Vancouver, AMA, Harvard, IEEE, Chicago · Word / EndNote için RTF") }));
    bibBtn.addEventListener("click", () => { closePopover(); bibliographyDialog(); });
    return [
      el("div", { class: "io-scopes" },
        radio("selected", `Seçili kayıtlar (${nf.format(n)})`, !n),
        radio("filter", filterText, !state.total)),
      el("p", { class: "io-sub", text: "Metaveri" }), formats,
      el("p", { class: "io-note", text: "Zotero, Mendeley ve EndNote'a aktarmak için RIS, BibTeX veya CSL JSON; EndNote için EndNote XML / .enw. Kendi etiketleriniz Zotero'da etiket (tag) olarak görünür." }),
      el("p", { class: "io-sub", text: "Makaleler ve kaynakça" }), pdfBtn, bibBtn];
  }

  function importPanel(show, busy) {
    const oaBtn = el("button", { type: "button", class: "io-item wide" },
      el("b", { text: "Açık erişim tam metinlerini indir" }),
      el("span", { text: "PMC, Europe PMC, OpenAlex, Unpaywall…; kayıtlara eklenir" }));
    oaBtn.addEventListener("click", () => fetchOpenAccess(state.checked.size ? "selected" : "filter", show, busy));
    const metaInput = el("input", { type: "file", accept: ".bib,.bibtex,.ris,.json,.nbib,.txt,.medline,.xml,.enw,.csv,.tsv", hidden: true });
    const pdfInput = el("input", { type: "file", accept: "application/pdf,.pdf", multiple: true, hidden: true });
    const metaBtn = el("button", { type: "button", class: "io-item" },
      el("b", { text: "Metaveri dosyası" }), el("span", { text: "BibTeX, RIS, PubMed, EndNote, WoS, Scopus CSV…" }));
    const pdfImportBtn = el("button", { type: "button", class: "io-item" },
      el("b", { text: "PDF dosyaları" }), el("span", { text: "DOI'ye göre kayıtlarla eşleştirilir" }));
    metaBtn.addEventListener("click", () => metaInput.click());
    pdfImportBtn.addEventListener("click", () => pdfInput.click());
    metaInput.addEventListener("change", () => metaInput.files[0] && importMetadata(metaInput.files[0], show, busy));
    pdfInput.addEventListener("change", () => pdfInput.files.length && importPdfs([...pdfInput.files], show, busy));
    const n = state.checked.size;
    return [
      el("p", { class: "io-sub", text: "Dosyadan" }),
      el("div", { class: "io-grid" }, metaBtn, pdfImportBtn),
      el("p", { class: "io-sub", text: "Açık erişim" }), oaBtn,
      el("p", { class: "io-note", text: n ? t(`Kapsam: işaretli ${nf.format(n)} kayıt.`) : t("Kapsam: listedeki (filtreye uyan) kayıtlar.") }),
      el("p", { class: "io-note", text: "Tek bir kayda PDF eklemek için kaydın ayrıntısındaki Tam metin bölümünü de kullanabilirsiniz." }),
      metaInput, pdfInput];
  }

  async function doExport(fmt, ext, scope, show, busy) {
    busy(true);
    show("", "Hazırlanıyor…");
    try {
      const res = await fetch("/api/export", {
        method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(exportBody(fmt, scope)) });
      if (!res.ok) {
        const data = await res.json().catch(() => ({}));
        throw new Error(typeof data.detail === "string" ? data.detail : `Sunucu hatası (${res.status})`);
      }
      const count = Number(res.headers.get("X-Record-Count")) || 0;
      if ((res.headers.get("Content-Type") || "").startsWith("application/json")) {  // yalnızca kayıt klasörü
        const r = await res.json();
        show("ok", fmt === "pdf" ? `${nf.format(count)} PDF dosyası kayıt klasörüne kaydedildi: ${r.saved_to}`
                                 : `${nf.format(count)} kayıt kayıt klasörüne kaydedildi: ${r.saved_to}`);
        return;
      }
      const savedTo = res.headers.get("X-Saved-To");
      const name = /filename="([^"]+)"/.exec(res.headers.get("Content-Disposition") || "")?.[1] || `kasghar${ext}`;
      const url = URL.createObjectURL(await res.blob());
      const a = el("a", { href: url, download: name });
      document.body.append(a);
      a.click();
      a.remove();
      setTimeout(() => URL.revokeObjectURL(url), 10_000);
      show("ok", t(fmt === "pdf" ? `${nf.format(count)} PDF dosyası “${name}” olarak indirildi.`
                                 : `${nf.format(count)} kayıt “${name}” olarak indirildi.`) +
                 (savedTo ? ` ${t("Ayrıca kayıt klasörüne kaydedildi:")} ${decodeURIComponent(savedTo)}` : ""));
    } catch (err) {
      show("err", err.message);
    } finally {
      busy(false);
    }
  }

  /** Açık erişim tam metinlerini indirme işini başlatır; ilerleme pencerede gösterilir. */
  async function fetchOpenAccess(scope, show, busy) {
    const body = exportBody("pdf", scope);
    delete body.format; delete body.sort; delete body.desc; delete body.label;
    busy(true);
    let job;
    try {
      job = await api("/api/fulltext/fetch", body);
    } catch (err) {
      busy(false);
      return show("err", err.message);
    }
    if (!job.total) {
      busy(false);
      return show("warn", "İndirilecek açık erişim tam metni yok: kapsamdaki eserlerin ya tam metni zaten var ya da PMCID'si, DOI'si veya OpenAlex kaydı yok.");
    }
    show("", t(`Açık erişim tam metinleri aranıyor: ${nf.format(job.done)} / ${nf.format(job.total)} eser`));
    await openFetchDialog(job, async (final, summary) => {
      show(final.added ? "ok" : "warn", summary);
      busy(false);
      await loadFacets();
      await loadList();
      if (state.selected) select(state.selected);
    });
  }

  /** Sayfa açıldığında süren bir tam metin işi varsa (ör. yeniden başlatmadan sonra) pencereyi açar. */
  // Sayfa yeniden yüklendiğinde süren tam metin / metadata işi için pencere açılmaz; iş logodaki
  // işaretle ve Hakkında penceresinde görünür, ilerleme penceresi oradaki çubuğa tıklanınca açılır.
  // Pencere oradan açılıp iş biterse liste yenilenir.
  function attachActiveFetch() {
    window.addEventListener("kasghar:job-done", async () => { await loadFacets(); await loadList(); });
  }

  async function upload(url, files, field) {
    const fd = new FormData();
    for (const f of files) fd.append(field, f);
    const res = await fetch(url, { method: "POST", body: fd });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(typeof data.detail === "string" ? data.detail : `Sunucu hatası (${res.status})`);
    return data;
  }

  // Arka plan görevini (içe aktarma) izler: ilerleme çubuğu liste üstündeki durum kutusunda;
  // görev Hakkında penceresindeki arka plan işleri listesinde de görünür.
  async function followTask(job, show) {
    BG.quiet(job.id);
    const box = $("toolsStatus");
    const bar = el("div", {});
    const text = el("span", {});
    box.className = "msg task-progress"; box.hidden = false;
    clearTimeout(box._t);
    box.replaceChildren(text, el("div", { class: "bar" }, bar));
    while (job.state === "running") {
      const pct = job.total ? Math.min(100, (job.done / job.total) * 100) : 0;
      bar.style.width = `${pct}%`;
      const line = `${t(job.label)} · ${job.total ? `${nf.format(job.done)} / ${nf.format(job.total)} · ` : ""}${t(job.stage)}`;
      text.textContent = line;
      show("", line);
      await new Promise((r) => setTimeout(r, 700));
      try { job = await api(`/api/scans/${job.id}`); } catch { break; }
    }
    box.hidden = true; box.className = "msg";
    if (job.state === "error") throw new Error(job.error || t("İçe aktarma başarısız."));
    return job.result || {};
  }

  async function importMetadata(file, show, busy) {
    busy(true);
    show("", `“${file.name}” içe aktarılıyor…`);
    try {
      const r = await followTask(await upload("/api/import/metadata", [file], "file"), show);
      const msg = t(`${nf.format(r.total)} kayıt içe aktarıldı (${nf.format(r.new)} yeni, ${nf.format(r.existing)} zaten vardı ve güncellendi). Aynı DOI'li kayıtlar mevcut eserlere bağlandı.`);
      show("ok", msg);
      await showSearch(r.search_id);
    } catch (err) {
      show("err", err.message);
    } finally {
      busy(false);
    }
  }

  async function importPdfs(files, show, busy) {
    busy(true);
    show("", `${nf.format(files.length)} PDF işleniyor…`);
    try {
      const r = await followTask(await upload("/api/import/pdfs", files, "files"), show);
      // Mesaj parçaları ayrı ayrı çevrilir (birleşik metin sözlükte bulunamaz)
      const parts = [t(`${nf.format(r.added)} PDF kayıtlara eklendi`)];
      if (r.exists) parts.push(t(`${nf.format(r.exists)} zaten ekliydi`));
      if (r.unmatched) parts.push(t(`${nf.format(r.unmatched)} eşleşmedi`));
      if (r.error) parts.push(t(`${nf.format(r.error)} okunamadı`));
      const unmatched = r.results.filter((x) => x.status === "unmatched" || x.status === "error")
        .map((x) => `${x.file}: ${x.status === "error" ? t(x.message) : x.doi ? t(`DOI ${x.doi} veritabanında yok`) : t("DOI bulunamadı")}`);
      const msg = parts.join(", ") + "." +
        (unmatched.length ? ` ${t("Eşleşmeyenler (kaydın ayrıntısından elle ekleyebilirsiniz):")} ${unmatched.slice(0, 5).join("; ")}${unmatched.length > 5 ? "…" : ""}` : "");
      show(r.added ? "ok" : "warn", msg);
      await loadFacets();
      await loadList();
      if (state.selected) select(state.selected);
    } catch (err) {
      show("err", err.message);
    } finally {
      busy(false);
    }
  }

  // --- ayrıntı: tam metin bölümü ---
  function fulltextSection(rec) {
    const files = rec.fulltexts || [];
    const msg = el("p", { class: "ft-msg", hidden: true, "aria-live": "polite" });
    const input = el("input", { type: "file", accept: "application/pdf,.pdf", hidden: true });
    const addBtn = el("button", { type: "button", class: "secondary small", text: files.length ? "Başka PDF ekle" : "PDF ekle" });
    addBtn.addEventListener("click", () => input.click());
    input.addEventListener("change", async () => {
      if (!input.files[0]) return;
      addBtn.disabled = true;
      msg.className = "ft-msg"; msg.textContent = "Yükleniyor…"; msg.hidden = false;
      try {
        const r = await upload(`/api/records/${rec.id}/fulltexts`, [input.files[0]], "file");
        if (r.status === "exists") {
          msg.textContent = "Bu dosya bu esere zaten ekli.";
        } else {
          await loadFacets();
          await loadList();
          return select(rec.id);
        }
      } catch (err) {
        msg.className = "ft-msg err"; msg.textContent = err.message;
      }
      addBtn.disabled = false;
    });

    const list = el("ul", { class: "ft-files" });
    for (const f of files) {
      const open = el("a", { href: `/api/fulltexts/${f.id}/file`, target: "_blank", rel: "noopener",
                             text: f.original_name || "PDF" });
      const dl = el("a", { href: `/api/fulltexts/${f.id}/file?download=true`, class: "ghost-link", text: "İndir" });
      const del = el("button", { type: "button", class: "ghost small", text: "Kaldır" });
      del.addEventListener("click", async () => {
        if (!(await confirmDialog({ title: t("Tam metni sil"), danger: true, confirmText: t("Evet, sil"),
                                    message: t(`“${f.original_name || "dosya"}” depodan kalıcı olarak silinecek. Bu işlem geri alınamaz.`) }))) return;
        del.disabled = true;
        try {
          await api(`/api/fulltexts/${f.id}`, undefined, "DELETE");
          await loadFacets();
          await loadList();
          select(rec.id);
        } catch (err) {
          msg.className = "ft-msg err"; msg.textContent = err.message; msg.hidden = false;
          del.disabled = false;
        }
      });
      const origin = { import: "DOI ile eşleştirildi", "pmc-bioc": "PMC açık erişim", europepmc: "Europe PMC açık erişim",
                       "oa-pdf": "Açık erişim PDF", "openalex-pdf": "OpenAlex açık erişim PDF", "unpaywall-pdf": "Unpaywall açık erişim PDF",
                       "semanticscholar-pdf": "Semantic Scholar açık erişim PDF" }[f.origin];
      const info = [f.pages ? `${nf.format(f.pages)} sayfa` : null, fmtBytes(f.size_bytes || 0),
                    origin, fmtDay(f.created_at)].filter(Boolean).join(" · ");
      const kind = (f.kind || "pdf").toUpperCase();
      list.append(el("li", { title: f.license || null }, el("span", { class: "mini-tag ft", text: kind }),
        el("div", { class: "ft-file-body" }, open, el("span", { class: "hint", text: info })), dl, del));
    }
    return el("section", { class: "ft-section" },
      el("p", { class: "section-title", text: "Tam metin" }),
      files.length ? list : el("p", { class: "hint", style: "margin:0 0 8px", text: "Bu kaydın tam metni yok." }),
      el("div", { class: "actions" }, addBtn), input, msg);
  }

  // --- ayrıntı ---
  async function select(id) {
    state.selected = id;
    for (const b of $("listBody").querySelectorAll(".rec-item, .fam-item")) {
      b.setAttribute("aria-current", String(Number(b.dataset.id) === id));
    }
    for (const tr of $("recTable").querySelectorAll("tbody tr[data-id]")) {
      tr.setAttribute("aria-selected", String(Number(tr.dataset.id) === id));
    }
    const box = $("recDetail");
    box.replaceChildren(el("p", { class: "placeholder", text: "Yükleniyor…" }));
    try {
      const rec = await api(`/api/records/${id}`);
      if (state.selected === id) renderDetail(rec);
    } catch (err) {
      box.replaceChildren(el("p", { class: "msg err", text: err.message }));
    }
  }

  function renderDetail(rec) {
    // Aynı eserin diğer kayıtlarıyla tamamlanmış özet
    const m = rec.merged_meta || rec.meta || {};
    const members = rec.work?.members || [];
    const box = $("recDetail");
    const tags = el("div", { class: "tags" });
    const sources = [...new Set(members.map((x) => x.source))];
    const tagList = [[m.type_label, typeClass(m.type_label)], [rec.language ? langName(rec.language) : null, ""],
                     [(sources.length ? sources : [rec.source]).map(sourceName).join(" + "), ""]];
    for (const [t, cls] of tagList) {
      if (t) tags.append(el("span", { class: "tag" + cls, text: t }));
    }

    const dl = el("dl", { class: "meta" });
    const row = (label, value) => {
      if (value == null || value === "" || (Array.isArray(value) && !value.length)) return;
      const dd = value instanceof Node ? el("dd", {}, value)
               : el("dd", { text: Array.isArray(value) ? value.join(", ") : String(value) });
      dl.append(el("dt", { text: label }), dd);
    };
    row("Yazarlar", (m.authors || []).join("; "));
    // Kimlik ve kurum tamamlama (ORCID, ROR, PMC ID Converter) ve kaynağın verdiği ORCID'ler (DOAJ)
    const ann = rec.annotations || [];
    const link = (href, text) => el("a", { href, target: "_blank", rel: "noopener", text });
    const orcids = [...ann.filter((a) => a.kind === "orcid").map((a) => [a.value, a.label]),
                    ...(m.orcids || []).map((o) => [o.orcid, o.name])].filter(([v], i, xs) => xs.findIndex(([w]) => w === v) === i);
    row("ORCID", orcids.length ? el("span", { class: "ann-list" }, ...orcids.map(([v, name]) =>
      el("span", {}, link(`https://orcid.org/${v}`, name || v), name ? el("span", { class: "hint", text: ` ${v}` }) : null))) : null);
    const orgs = ann.filter((a) => a.kind === "ror");
    row("Kurumlar (ROR)", orgs.length ? el("span", { class: "ann-list" }, ...orgs.map((a) =>
      el("span", { title: a.data?.affiliation || "" }, link(a.value, a.label || a.value.replace("https://ror.org/", "")),
         a.data?.country ? el("span", { class: "hint", text: ` · ${a.data.country}` }) : null))) : null);
    row("Yayın", m.container);
    row("Yayın tarihi", m.published);
    row("Cilt / Sayı", [m.volume, m.issue].filter(Boolean).join(" / "));
    row("Sayfa", m.pages);
    row("Yayıncı", m.publisher);
    row("DOI", m.doi ? el("a", { href: `https://doi.org/${m.doi}`, target: "_blank", rel: "noopener", text: m.doi }) : null);
    row("PMID", m.pmid ? el("a", { href: `https://pubmed.ncbi.nlm.nih.gov/${m.pmid}/`, target: "_blank", rel: "noopener", text: m.pmid }) : null);
    row("OpenAlex", m.openalex ? el("a", { href: `https://openalex.org/${m.openalex}`, target: "_blank", rel: "noopener", text: m.openalex }) : null);
    row("Açık erişim", m.oa_url ? el("a", { href: m.oa_url, target: "_blank", rel: "noopener", text: "Tam metne git ↗" }) : null);
    const added = Object.fromEntries(ann.filter((a) => ["doi", "pmid", "pmcid"].includes(a.kind)).map((a) => [a.kind, a.value]));
    if (!m.pmid && added.pmid) row("PMID", el("span", {}, link(`https://pubmed.ncbi.nlm.nih.gov/${added.pmid}/`, added.pmid), el("span", { class: "hint", text: t(" · PMC ID Converter") })));
    if (!m.pmcid && added.pmcid) row("PMCID", el("span", {}, link(`https://pmc.ncbi.nlm.nih.gov/articles/${added.pmcid}/`, added.pmcid), el("span", { class: "hint", text: t(" · PMC ID Converter") })));
    if (!m.doi && added.doi) row("DOI", el("span", {}, link(`https://doi.org/${added.doi}`, added.doi), el("span", { class: "hint", text: t(" · PMC ID Converter") })));
    if (m.nct) {  // ClinicalTrials.gov kaydı
      row("NCT", link(`https://clinicaltrials.gov/study/${m.nct}`, m.nct));
      row("Durum", [m.trial_status, m.trial_phase, m.study_type].filter(Boolean).join(" · "));
      row("Katılımcı", m.enrollment != null ? nf.format(m.enrollment) : null);
      row("Başlangıç / bitiş", [m.start_date, m.completion_date].filter(Boolean).join(" – "));
      row("Kayda bağlı yayınlar", (m.references_pmid || []).length ? el("span", { class: "ann-list" },
        ...m.references_pmid.map((x) => link(`https://pubmed.ncbi.nlm.nih.gov/${x}/`, `PMID ${x}`))) : null);
    }
    row("PMCID", m.pmcid ? el("a", { href: `https://pmc.ncbi.nlm.nih.gov/articles/${m.pmcid}/`, target: "_blank", rel: "noopener", text: m.pmcid }) : null);
    row("Dil", rec.language ? `${langName(rec.language)} (${rec.language})` : null);
    // Dil tespiti ve doğrulaması (yerleşik model): bu kaydın sonucu (yoksa eserin başka bir kaydının)
    const lc = ann.find((a) => a.kind === "lang" && a.record_id === rec.id) || ann.find((a) => a.kind === "lang");
    if (lc) {
      const LC = { agree: "kaynak diliyle uyuşuyor", filled: "kaynakta dil yoktu, tespit edilen dil yazıldı",
                   corrected: "kaynağın dili düzeltildi", disagree: "kaynak diliyle uyuşmuyor (kaynak dili korundu)",
                   unknown: "belirlenemedi (metin kısa ya da tahmin zayıf)", manual: "elle seçildi" };
      const d = lc.data || {};
      const det = d.auto_value || lc.value;  // elle seçilmişse otomatik tespit data.auto_value'da
      const guess = det && det !== "und" ? `${langName(det)} (${det}, %${Math.round((d.confidence || 0) * 100)})` : "—";
      row("Dil tespiti", el("span", { class: lc.label === "disagree" ? "lang-warn" : "" },
        el("span", { text: `${guess} · ${t(LC[lc.label] || lc.label)}` }),
        d.declared ? el("span", { class: "hint", text: ` · ${t("kaynak:")} ${langName(d.declared)} (${d.declared})` } ) : null,
        d.mixed ? el("span", { class: "hint", text: ` · ${t("çok dilli:")} ` + Object.entries(d.mixed).map(([c, v]) => `${langName(c)} %${Math.round(v * 100)}`).join(", ") }) : null));
    }
    row("ISSN", m.issn);
    row("ISBN", m.isbn);
    row("Konular", m.subjects);
    row("Etiketler", tagEditor(rec, m.tags || []));
    // 4.4.13 eserin atıf sayısı: kaynakların sayısı ile OpenCitations Index sayısının en büyüğü; OpenCitations ayrıca
    const oc = (rec.oc_citations || []).filter((x) => x.count != null);
    const ocMax = oc.length ? Math.max(...oc.map((x) => x.count)) : null;
    const cited = [m.cited_by, ocMax].filter((x) => x != null);
    row("Atıf sayısı", cited.length ? el("span", {}, el("span", { text: nf.format(Math.max(...cited)) }),
      oc.length ? el("span", { class: "hint", text: ` · ${t("OpenCitations")}: ${nf.format(ocMax)} (${fmtDate(oc[0].fetched_at)})`
        + (m.cited_by != null ? ` · ${t("kaynaklar")}: ${nf.format(m.cited_by)}` : "") }) : null) : null);
    row("Atıf anahtarı", rec.citation_key);
    row("Eklenme", fmtDate(rec.created_at) +
        (rec.updated_at && rec.updated_at !== rec.created_at ? ` (güncelleme: ${fmtDate(rec.updated_at)})` : ""));

    const editBtn = el("button", { type: "button", class: "ghost small", title: t("Bu kaydın bilgilerini elle düzelt"), text: "✎ Düzelt" });
    editBtn.addEventListener("click", () => editDialog(rec));
    const parts = [];
    if (rec.rel?.retracted) {
      parts.push(el("div", { class: "retracted-banner", role: "note" },
        el("b", { text: "⚠ Geri çekilmiş yayın" }),
        el("span", { text: " Bu yayın geri çekilmiş (retracted) olarak işaretli. Atıf yapmadan önce geri çekme bildirimini inceleyin." })));
    }
    const netBtn = el("button", { type: "button", class: "ghost small", title: t("Bu makaleyi merkeze alan atıf ağı oluştur (kaynakçası ve atıf alanlar)"), text: "⌘ Atıf ağı" });
    netBtn.addEventListener("click", () => citationNetwork(rec));
    parts.push(el("div", { class: "detail-head" }, el("h3", { text: m.title || "(başlıksız)" }),
      el("div", { class: "detail-actions" }, netBtn, editBtn)), tags);

    // Sekmeler: Bilgiler · Tam metin · İlişkiler · Aramalar (seçilen sekme kayıtlar arasında korunur)
    const info = [dl];
    const edits = Object.entries(rec.edits || {}).filter(([f]) => f !== "tags");
    if (edits.length) info.push(editsSection(rec, edits));
    if (m.abstract) info.push(...(typeof LibraryAI !== "undefined" ? [LibraryAI.abstractSection(rec, m.abstract)]
      : [el("p", { class: "section-title", text: "Özet" }), el("p", { class: "abstract", text: m.abstract })]));

    const rel = [];
    if (rec.relations?.length) rel.push(relationsSection(rec));
    if (members.length > 1) {
      const reasons = [...(rec.work.shared || []).map((k) => t(`aynı ${k === "openalex" ? "OpenAlex kimliği" : k.toUpperCase()}`)),
                       ...(rec.work.manual ? [t("elle bağlandı")] : [])];
      const ul = el("ul", { class: "work-members" });
      for (const x of members) {
        const ids = [x.doi && `DOI ${x.doi}`, x.pmid && `PMID ${x.pmid}`].filter(Boolean).join(" · ");
        ul.append(el("li", { class: x.id === rec.id ? "current" : null },
          el("span", { class: `mini-tag src src-${x.source}`, text: sourceName(x.source) }),
          el("span", { text: ` ${x.title || "(başlıksız)"}${x.year ? ` (${x.year})` : ""}` }),
          ids ? el("span", { class: "hint", text: ` — ${ids}` }) : null));
      }
      rel.push(
        el("p", { class: "section-title", text: `Bu eserin kayıtları (${members.length})` }),
        el("p", { class: "hint", style: "margin:0 0 6px",
                  text: `Aynı yayın birden fazla kaynakta kayıtlı (${reasons.join(", ") || "eşleşme"}); yukarıdaki bilgiler birleştirildi.` }),
        ul,
        el("a", { href: "/duplicates#merged", text: "Mükerrer kayıtlar sayfasında yönet →" }));
    }
    if (!rel.length) rel.push(el("p", { class: "hint", text: t("Bu kaydın bilinen bir ilişkisi (ön baskı, düzeltme, geri çekme) yok ve başka kaynakta kaydı bulunmuyor.") }));

    const srch = [];
    if (rec.searches?.length) {
      const ul = el("ul", { class: "search-links" });
      for (const s of rec.searches) {
        const a = el("a", { href: "#", text: `#${s.id} ${sourceName(s.source)} “${s.keywords}”${yearRange(s)} · ${fmtDate(s.created_at)}` });
        a.addEventListener("click", (e) => { e.preventDefault(); showSearch(s.id); });
        ul.append(el("li", {}, a));
      }
      srch.push(el("p", { class: "section-title", text: "Geldiği aramalar" }), ul);
    } else srch.push(el("p", { class: "hint", text: t("Bu kayıt bir aramaya bağlı değil.") }));

    const nRel = (rec.relations?.length || 0) + (members.length > 1 ? members.length : 0);
    const TABS = [["info", t("Bilgiler"), info], ["fulltext", t("Tam metin") + (rec.fulltexts?.length ? ` (${rec.fulltexts.length})` : ""), [fulltextSection(rec)]],
                  ["rel", t("İlişkiler") + (nRel ? ` (${nRel})` : ""), rel], ["searches", t("Aramalar") + (rec.searches?.length ? ` (${rec.searches.length})` : ""), srch]];
    // 4.5.1 tam metinden özet (4.5.2: benzer eserler de): sekme açılınca kurulur (her kayıt seçiminde istek gitmesin)
    const aiBox = el("div", { class: "lai-tab" });
    if (typeof LibraryAI !== "undefined") TABS.push(["ai", t("Yapay zekâ"), [aiBox]]);
    const bar = el("div", { class: "detail-tabs", role: "tablist", "aria-label": t("Kayıt ayrıntısı") });
    const panel = el("div", { class: "detail-panel", role: "tabpanel" });
    const draw = () => {
      if (!TABS.some(([k]) => k === detailTab)) detailTab = "info";
      for (const b of bar.children) b.setAttribute("aria-selected", String(b.dataset.tab === detailTab));
      if (detailTab === "ai" && !aiBox.firstChild) aiBox.append(LibraryAI.summarySection(rec), LibraryAI.similarSection(rec, select));
      panel.replaceChildren(...TABS.find(([k]) => k === detailTab)[2]);
    };
    for (const [key, label] of TABS) {
      const b = el("button", { type: "button", role: "tab", "data-tab": key, text: label });
      b.addEventListener("click", () => { detailTab = key; draw(); });
      bar.append(b);
    }
    draw();
    parts.push(bar, panel);

    box.replaceChildren(...parts);
    box.scrollTop = 0;
  }

  // --- Elle düzeltme ---
  const FIELD_LABELS = { title: "Başlık", authors: "Yazarlar", year: "Yıl", container: "Yayın (dergi)", volume: "Cilt",
    issue: "Sayı", pages: "Sayfa", publisher: "Yayıncı", doi: "DOI", language: "Dil", type_label: "Yayın türü",
    abstract: "Özet", subjects: "Konular", url: "URL", tags: "Etiketler" };
  const LIST_FIELDS = new Set(["authors", "subjects", "tags"]);
  const show = (v) => Array.isArray(v) ? v.join("; ") : (v ?? "");

  function editsSection(rec, edits) {
    const ul = el("ul", { class: "edit-list" });
    for (const [field, e] of edits) {
      const reset = el("button", { type: "button", class: "link", text: "Kaynaktakine dön" });
      reset.addEventListener("click", async () => {
        await api("/api/records/edit", { ids: [rec.id], field, op: "reset" });
        select(rec.id); loadList();
      });
      ul.append(el("li", {},
        el("b", { text: t(FIELD_LABELS[field] || field) }), " ",
        e.source_changed ? el("span", { class: "mini-tag rel-corrected", title: t("Düzeltmeden sonra kaynaktaki değer değişti"), text: t("kaynakta değişti") }) : null,
        el("span", { class: "hint", text: ` ${t("kaynakta:")} ${show(rec.source_meta?.[field]) || "—"}` }), " ", reset));
    }
    return el("div", { class: "edits-box" },
      el("p", { class: "section-title", text: "Elle düzeltilen alanlar" }),
      el("p", { class: "hint", text: "Düzeltmeler kaynaktan gelen verinin üstüne uygulanır; kaynak güncellense de korunur." }), ul);
  }

  function formDialog(title, nodes, okText) {
    return new Promise((resolve) => {
      const dlg = el("dialog", { class: "confirm-dialog form-dialog" });
      const ok = el("button", { type: "button", text: okText || t("Kaydet") });
      const no = el("button", { type: "button", class: "secondary", text: "Vazgeç" });
      const done = (v) => { dlg.close(); dlg.remove(); resolve(v); };
      ok.addEventListener("click", () => done(true));
      no.addEventListener("click", () => done(false));
      dlg.addEventListener("cancel", (e) => { e.preventDefault(); done(false); });
      dlg.append(el("h3", { text: title }), ...nodes, el("div", { class: "actions" }, no, ok));
      document.body.append(dlg);
      dlg.showModal();
    });
  }

  // Kullanıcı etiketleri: ayrıntıda çip olarak gösterilir; × ile kaldırılır, kutuya yazıp Enter ile eklenir
  function tagEditor(rec, tags) {
    const box = el("div", { class: "tag-editor" });
    const save = async (next) => {
      try {
        await api("/api/records/edit", { ids: [rec.id], field: "tags", op: next.length ? "set" : "reset", value: next });
        toast("ok", t("Etiketler kaydedildi."));
        select(rec.id); loadFacets(); loadList();
      } catch (err) { toast("err", err.message); }
    };
    for (const g of tags) {
      const x = el("button", { type: "button", class: "tag-x", "aria-label": t("Etiketi kaldır"), text: "×" });
      x.addEventListener("click", () => save(tags.filter((v) => v !== g)));
      box.append(el("span", { class: "user-tag", translate: "no" }, el("span", { text: g }), x));
    }
    const input = el("input", { type: "text", class: "tag-input", placeholder: t("Etiket ekle…"), "aria-label": t("Etiket ekle"), list: "tagOptions" });
    input.addEventListener("keydown", (e) => {
      if (e.key !== "Enter") return;
      e.preventDefault();
      const add = input.value.split(/[;,]/).map((v) => v.trim()).filter((v) => v && !tags.includes(v));
      if (add.length) save([...tags, ...add]);
    });
    const opts = el("datalist", { id: "tagOptions" }, ...(tagMs?.options?.() || []).map((o) => el("option", { value: o.value })));
    box.append(input, opts);
    return box;
  }

  // Seçili kayıttan atıf ağı oluşturur ve Atıf ağı sayfasında açar
  async function citationNetwork(rec) {
    const dir = el("select", { id: "cnDir" },
      el("option", { value: "backward", text: t("Kaynakçası (atıf yaptığı makaleler)") }),
      el("option", { value: "forward", text: t("Atıf alanlar (bu makaleye atıf yapanlar)") }),
      el("option", { value: "both", text: t("İkisi birden") }));
    if (!(await formDialog(t("Atıf ağı oluştur"), [
      el("p", { class: "hint", text: t("Bu makale merkeze alınır; seçilen yöndeki makaleler OpenAlex'ten alınıp ağa eklenir. Her makaleden daha alta inilebilir. Ağ ve her genişletme adımı (tarih, yön, bulunan sayısı) atıf taraması kaydı olarak saklanır.") }),
      el("div", { class: "field" }, el("label", { for: "cnDir", text: t("Yön") }), dir)], t("Oluştur")))) return;
    try {
      const r = await api("/api/citations/networks", { record_id: rec.id, direction: dir.value });
      location.href = `/citations?id=${r.network_id}`;
    } catch (err) { toast("err", err.message); }
  }

  async function editDialog(rec) {
    const m = rec.merged_meta || {};
    const inputs = {};
    const fields = Object.keys(FIELD_LABELS).map((f) => {
      const long = f === "abstract" || LIST_FIELDS.has(f) || f === "title";
      const value = LIST_FIELDS.has(f) ? (m[f] || []).join("\n") : show(m[f]);
      const input = el(long ? "textarea" : "input", { id: `ed-${f}`, rows: f === "abstract" ? 6 : 3,
                                                      list: f === "type_label" ? "typeVocab" : null });
      input.value = value;
      inputs[f] = { input, initial: value };
      return el("div", { class: "field" }, el("label", { for: `ed-${f}`,
        text: t(FIELD_LABELS[f]) + (LIST_FIELDS.has(f) ? ` (${t("her satıra bir tane")})` : "") }), input);
    });
    if (!(await formDialog(t("Kaydı düzelt"), [
      el("p", { class: "hint", text: "Değiştirdiğiniz alanlar bu eser için kaydedilir; kaynaktaki veri değişmez ve sonraki güncellemeler düzeltmenizi ezmez. Alanı boşaltmak değeri siler; kaynaktakine dönmek için ayrıntıdaki 'Kaynaktakine dön'ü kullanın." }),
      ...fields, el("datalist", { id: "typeVocab" }, ...typeVocab.map((v) => el("option", { value: v })))], t("Kaydet")))) return;
    let n = 0;
    for (const [f, { input, initial }] of Object.entries(inputs)) {
      if (input.value === initial) continue;
      const value = LIST_FIELDS.has(f) ? input.value.split("\n").map((x) => x.trim()).filter(Boolean) : input.value.trim();
      await api("/api/records/edit", { ids: [rec.id], field: f, op: "set", value });
      n++;
    }
    if (n) { select(rec.id); loadList(); }
  }

  // --- İlişkiler (ayrıntı bölmesi) ---
  const REL_CHILD = { preprint: "Yayımlanmış sürümü", correction: "Düzeltme bildirimi", retraction: "Geri çekme bildirimi",
                      concern: "Endişe bildirimi", version: "Sonraki sürümü" };
  const REL_PARENT = { preprint: "Ön baskısı", correction: "Düzelttiği yayın", retraction: "Geri çektiği yayın",
                       concern: "İlgili olduğu yayın", version: "Önceki sürümü" };
  function relationsSection(rec) {
    const ul = el("ul", { class: "rel-list" });
    for (const r of rec.relations) {
      const label = t((r.side === "earlier" ? REL_CHILD : REL_PARENT)[r.kind]);
      let target;
      if (r.other_id) {
        target = el("a", { href: "#", translate: "no", text: `${r.other_title || t("(başlıksız)")}${r.other_year ? ` (${r.other_year})` : ""}` });
        target.addEventListener("click", (e) => { e.preventDefault(); select(r.other_id); });
      } else {
        const ext = r.external || {};
        target = el("a", { href: ext.doi ? `https://doi.org/${ext.doi}` : `https://pubmed.ncbi.nlm.nih.gov/${ext.pmid}/`,
                           target: "_blank", rel: "noopener", text: ext.doi ? `DOI ${ext.doi}` : `PMID ${ext.pmid}` });
      }
      ul.append(el("li", {}, el("b", { text: label + ": " }), target,
        r.status === "suggested" ? el("span", { class: "hint", text: ` (${t("öneri")})` }) : null));
    }
    return el("div", {}, el("p", { class: "section-title", text: "İlişkiler" }), ul,
      el("a", { href: "/relations", text: "İlişkiler sayfasında yönet →" }));
  }

  // --- ☰ Araçlar menüsü (sekmeli): dışa aktar, içe aktar, düzenleme ve aramalar ---
  let toolsTab = "tools";
  function bindTools() {
    // menü her açılışta Araçlar sekmesiyle açılır
    bindPopover($("toolsBtn"), $("toolsMenu"), () => { toolsTab = "tools"; renderTools(); });
  }
  function renderTools() {
    const menu = $("toolsMenu");
    const status = el("p", { class: "io-status", hidden: true, "aria-live": "polite" });
    const show = (cls, text) => {
      status.className = `io-status ${cls}`; status.textContent = text; status.hidden = false;
      if (cls) toast(cls, text);
    };
    const busy = (on) => menu.querySelectorAll(".tools-panel button, .tools-panel input").forEach((b) => {
      if (!b.dataset.keepDisabled) b.disabled = on;
    });
    const item = (title, hint, fn, disabled) => {
      const b = el("button", { type: "button", class: "io-item wide", disabled: !!disabled },
        el("b", { text: title }), el("span", { text: hint }));
      b.addEventListener("click", () => { closePopover(); fn(); });
      return b;
    };
    const n = state.checked.size;
    const panels = {
      export: () => exportPanel(show, busy),
      import: () => importPanel(show, busy),
      tools: () => [
        el("p", { class: "io-sub", text: "Düzenleme" }),
        item(t(`Seçilenleri toplu düzelt… (${nf.format(n)})`), t("Alan değiştir, bul–değiştir, listeye ekle, etiket ekle, kaynaktakine dön"), bulkEditDialog, !n),
        item(t("Kimlik ve kurum bilgilerini tamamla…"), t("PMC ID Converter ile eksik DOI / PMID / PMCID (aynı kimlikli eserler birleşir), ORCID ile yazar kimlikleri, ROR ile kurumlar, isteğe bağlı OpenCitations ile güncel atıf sayıları (işaretliler ya da listedekiler)"), idsDialog),
        item(t("Dil tespiti ve doğrulaması…"), t("Başlık ve özetten dili yerleşik modelle (fastText, çevrimdışı) tespit eder, kaynağın diliyle karşılaştırır; eksik dili tamamlar, uyuşmazlıkları işaretler (işaretliler ya da listedekiler)"), langDialog),
        item(t("Eksik metadata ve özetleri tamamla…"), t("Özeti, yazarı, yılı, dergisi veya DOI'si eksik kayıtları PubMed, Crossref, Europe PMC, DOAJ, DataCite ve diğer kaynaklarda arar (işaretliler ya da listedekiler)"), enrichDialog),
        el("p", { class: "io-sub", text: "Yapay zekâ" }),
        item(t(`Seçilenlerden veri çıkar… (${nf.format(n)})`), t("İşaretli eserlerin tam metinlerinden tanımladığınız alanlar, birebir alıntıyla; tablo ve CSV"), () => LibraryAI.extractDialog([...state.checked]), !n),
        item(t(`Seçilenlerden rapor yaz… (${nf.format(n)})`), t("İşaretli eserlerin özetlerinden numaralı kaynaklı rapor metni; Markdown"), () => LibraryAI.reportDialog([...state.checked]), !n),
        item(t(`Seçilenleri Türkçeye çevir… (${nf.format(n)})`), t("İşaretli eserlerin başlık ve özetini Türkçeye çevirir; özgün metin korunur, ayrıntıda Özgün / Türkçe arasında geçilir"), () => LibraryAI.translateDialog([...state.checked]), !n),
        item(t("Anlamsal arama…"), t("Anlam benzerliğiyle arama: aradığınızı kendi cümlelerinizle yazın; dizine işaretli ya da listedeki eserleri ekleyin"), () => LibraryAI.semanticDialog({ ids: [...state.checked], filter: exportBody("json", "filter"), total: state.total, onOpen: select })),
        item(t("Yapay zekâ çıktıları…"), t("Hazırlanan özetler, veri çıkarımları ve raporlar: göster, indir, sil"), () => LibraryAI.resultsDialog()),
        el("p", { class: "io-sub", text: "Aramalar" }),
        item(t("Kayıtlı aramaları güncelle…"), t("Tamamlanmış aramaları yalnızca yeni kayıtlar için yeniden çalıştırır"), refreshSearchesDialog),
        el("a", { class: "io-item wide", href: "/admin#data/history" }, el("b", { text: t("Aramaları yönet") }), el("span", { text: t("Arama geçmişi ve silme (Admin > Veri > Arama geçmişi)") })),
        el("p", { class: "io-sub", text: "Taramalar" }),
        el("a", { class: "io-item wide", href: "/duplicates" }, el("b", { text: t("Mükerrer kayıtları tara") }), el("span", { text: t("Benzer başlıklı kayıtları bul (Mükerrer kayıtlar sayfası)") })),
        el("a", { class: "io-item wide", href: "/relations" }, el("b", { text: t("İlişkileri tara") }), el("span", { text: t("Ön baskı, düzeltme, geri çekme bağları (İlişkiler sayfası)") })),
        el("a", { class: "io-item wide", href: "/relations#retraction" }, el("b", { text: t("Retraction Watch'u güncelle") }), el("span", { text: t("Geri çekilmiş yayınların dökümünü indirip kayıtlarla eşleştirir (İlişkiler sayfası)") })),
        item(t("Veri kalitesi raporu…"), t("Eksik bilgiler (özet, yazar, yıl, dergi, DOI, dil, yayın türü), şüpheli mükerrerler, geri çekilmiş ve düzeltilmiş eserler; sayılar, listede süzme ve CSV (işaretliler ya da listedekiler)"), qualityDialog),
        el("a", { class: "io-item wide", href: "/language" }, el("b", { text: t("Dil tespiti raporu") }), el("span", { text: t("Kaynağın diliyle uyuşmayan, tespit edilemeyen kayıtlar; elle düzeltme ve yapay zekâ dil önerileri (Dil tespiti sayfası)") })),
        el("a", { class: "io-item wide", href: "/citations" }, el("b", { text: t("Atıf ağları") }), el("span", { text: t("Bir makalenin kaynakçasından ve atıf alanlardan ağ kur (Atıf ağı)") }))],
    };
    const tabs = el("div", { class: "seg tools-tabs", role: "tablist" });
    const panel = el("div", { class: "tools-panel" });
    const draw = () => {
      for (const b of tabs.children) b.setAttribute("aria-selected", String(b.dataset.tab === toolsTab));
      panel.replaceChildren(...panels[toolsTab]());
      status.hidden = true;
    };
    for (const [key, label] of [["export", "Dışa aktar"], ["import", "İçe aktar"], ["tools", "Araçlar"]]) {
      const b = el("button", { type: "button", role: "tab", "data-tab": key, text: label });
      b.addEventListener("click", () => { toolsTab = key; draw(); });
      tabs.append(b);
    }
    menu.replaceChildren(tabs, panel, status);
    draw();
  }

  async function downloadResponse(res, fallback) {
    if (!res.ok) throw new Error((await res.json().catch(() => ({}))).detail || `Sunucu hatası (${res.status})`);
    if ((res.headers.get("Content-Type") || "").startsWith("application/json")) {
      return t(`Kayıt klasörüne kaydedildi: ${(await res.json()).saved_to}`);
    }
    const name = /filename="?([^";]+)"?/.exec(res.headers.get("Content-Disposition") || "")?.[1] || fallback;
    const url = URL.createObjectURL(await res.blob());
    const a = el("a", { href: url, download: name }); document.body.append(a); a.click(); a.remove();
    setTimeout(() => URL.revokeObjectURL(url), 10000);
    return t(`“${name}” indirildi.`);
  }

  async function bibliographyDialog() {
    const styles = (await api("/api/bibliography/styles")).styles;
    const style = el("select", { id: "bbStyle" }, ...Object.entries(styles).map(([k, v]) => el("option", { value: k, text: v })));
    const fmt = el("select", { id: "bbFmt" },
      el("option", { value: "rtf", text: t("RTF (Word, EndNote, LibreOffice)") }),
      el("option", { value: "html", text: "HTML" }), el("option", { value: "txt", text: t("Düz metin") }));
    const n = state.checked.size;
    const scope = n ? t(`işaretli ${nf.format(n)} kayıt`) : (hasFilter() ? t(`filtreye uyan ${nf.format(state.total)} kayıt`) : t(`tüm ${nf.format(state.total)} kayıt`));
    const msg = el("p", { class: "hint", text: t(`Kapsam: ${scope}. Numaralı stillerde (Vancouver, AMA, IEEE) listedeki sıra, diğerlerinde ilk yazara göre alfabetik sıra kullanılır. EndNote'a kayıt olarak aktarmak için Araçlar > Dışa aktar'daki EndNote XML / .enw biçimlerini kullanın.`) });
    if (!(await formDialog(t("Kaynakça oluştur"), [
      el("div", { class: "field" }, el("label", { for: "bbStyle", text: t("Stil") }), style),
      el("div", { class: "field" }, el("label", { for: "bbFmt", text: t("Dosya biçimi") }), fmt), msg], t("Oluştur")))) return;
    const body = { ...exportBody("bibtex", n ? "selected" : "filter"), format: fmt.value, style: style.value };
    try {
      const res = await fetch("/api/bibliography", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
      toastMsg("ok", await downloadResponse(res, `kaynakca.${fmt.value}`));
    } catch (err) { toastMsg("err", err.message); }
  }

  async function bulkEditDialog() {
    const ids = [...state.checked];
    const field = el("select", { id: "beField" }, ...Object.entries(FIELD_LABELS).map(([k, v]) => el("option", { value: k, text: t(v) })));
    const op = el("select", { id: "beOp" },
      ...[["set", "Değeri yaz"], ["replace", "Bul ve değiştir"], ["append", "Listeye ekle (yazar, konu, etiket)"], ["clear", "Boşalt"],
          ["reset", "Düzeltmeyi kaldır (kaynaktakine dön)"]].map(([v, l]) => el("option", { value: v, text: t(l) })));
    const find = el("input", { id: "beFind", placeholder: t("Aranacak metin") });
    const value = el("input", { id: "beValue", placeholder: t("Yeni değer (listelerde ; ile ayırın)") });
    const regex = el("input", { type: "checkbox", id: "beRegex" });
    const findRow = el("div", { class: "field" }, el("label", { for: "beFind", text: t("Bul") }), find,
      el("label", { class: "check" }, regex, " ", el("span", { text: t("Düzenli ifade (regex)") })));
    const valueRow = el("div", { class: "field" }, el("label", { for: "beValue", text: t("Değer") }), value);
    const sync = () => { findRow.hidden = op.value !== "replace"; valueRow.hidden = ["clear", "reset"].includes(op.value); };
    op.addEventListener("change", sync); sync();
    if (!(await formDialog(t(`Toplu düzelt (${nf.format(ids.length)} kayıt)`), [
      el("p", { class: "hint", text: "Zotero'daki gibi seçili kayıtların bir alanını tek seferde değiştirir. Her eser bir kez düzeltilir; kaynaktaki veri değişmez, sonraki güncellemeler düzeltmeyi ezmez ve 'Düzeltmeyi kaldır' ile geri alınabilir." }),
      el("div", { class: "field" }, el("label", { for: "beField", text: t("Alan") }), field),
      el("div", { class: "field" }, el("label", { for: "beOp", text: t("İşlem") }), op), findRow, valueRow], t("Uygula")))) return;
    try {
      const r = await api("/api/records/edit", { ids, field: field.value, op: op.value, value: value.value,
                                                 find: find.value || null, regex: regex.checked });
      toastMsg("ok", t(`${nf.format(r.changed)} eser düzeltildi (${nf.format(r.works)} eser incelendi).`));
      loadList();
      if (state.selected) select(state.selected);
    } catch (err) { toastMsg("err", err.message); }
  }

  // Kimlik ve kurum bilgilerini tamamla (kalıcı görev; PMC ID Converter, ORCID, ROR)
  async function idsDialog() {
    const n = state.checked.size;
    const what = n ? t(`işaretli ${nf.format(n)} eser`) : (hasFilter() || state.scope === "fulltext" ? t(`filtreye uyan ${nf.format(state.total)} eser`) : t(`tüm ${nf.format(state.total)} eser`));
    const steps = [["idconv", "Eksik DOI / PMID / PMCID (NCBI PMC ID Converter)", "Yalnızca PMC'deki makaleleri tanır. Eklenen kimlik aynı kimliği taşıyan eserlerle otomatik birleştirilir (mükerrer tespiti)."],
                   ["orcid", "Yazar ORCID'leri (ORCID)", "Yayını ORCID kaydına eklemiş yazarlar; DOI'si olan eserler, eser başına bir istek."],
                   ["ror", "Kurumlar (ROR)", "Kayıtlardaki kurum adresleri ROR kimliklerine bağlanır; OpenAlex kayıtlarındaki ROR kimlikleri doğrudan alınır."],
                   // 4.4.13 varsayılan kapalı: DOI başına bir istek (dakikada en çok 180), iş başına en çok 20.000 eser
                   ["occount", "Atıf sayıları (OpenCitations Index)", "DOI'si olan eserlerin güncel atıf sayısı; eser başına bir istek, dakikada en çok 180 (1.000 eser ≈ 6 dk), bir işte en çok 20.000 eser, 30 gün içinde sorulanlar atlanır. Eserin atıf sayısı kaynakların sayısı ile bunun en büyüğü olur."]];
    const boxes = steps.map(([k, label, hint]) => {
      const cb = el("input", { type: "checkbox", value: k, checked: k !== "occount" });
      return [cb, el("label", { class: "chk ids-step" }, cb, el("span", {}, el("b", { text: t(label) }), el("br"), el("span", { class: "hint", text: t(hint) })))];
    });
    if (!(await formDialog(t("Kimlik ve kurum bilgilerini tamamla"), [
      el("p", { class: "hint", text: t(`Kapsam: ${what}. Kayıt eklenmez; bilgiler eserlere eklenir ve ayrıntı bölmesinde görünür. Uzun sürebilir; arka planda çalışır, kesilirse kaldığı yerden sürer.`) }),
      ...boxes.map(([, l]) => l)], t("Başlat")))) return;
    const body = exportBody("bibtex", n ? "selected" : "filter");
    delete body.format; delete body.sort; delete body.desc; delete body.label;
    body.steps = boxes.filter(([cb]) => cb.checked).map(([cb]) => cb.value);
    if (!body.steps.length) return toastMsg("err", t("En az bir adım seçin."));
    try {
      const job = await api("/api/enrich-ids", body);
      const done = await followTaskBox(job, $("oaStatus"));
      if (done?.state === "done") toast("ok", done.result?.summary || t("Tamamlandı."));
      if (state.selected) select(state.selected);
      loadList();
    } catch (err) { toastMsg("err", err.message); }
  }

  // 4.4.14 Veri kalitesi raporu (kalıcı görev, veri yazmaz): son rapor gösterilir; satırdan listede süzülür, CSV indirilir
  const QUALITY_GROUPS = { missing: "Eksik bilgi", dup: "Şüpheli mükerrer", retraction: "Geri çekilme ve düzeltme" };
  async function qualityDialog() {
    const n = state.checked.size;
    const what = n ? t(`işaretli ${nf.format(n)} eser`) : (hasFilter() || state.scope === "fulltext" ? t(`filtreye uyan ${nf.format(state.total)} eser`) : t("bütün kütüphane"));
    const dlg = el("dialog", { class: "confirm-dialog form-dialog quality-dialog", "aria-labelledby": "qdTitle" });
    const body = el("div", { class: "quality-body" });
    const status = el("p", { class: "msg", hidden: true, "aria-live": "polite" });
    const run = el("button", { type: "button", text: t("Raporu hazırla") });
    const close = el("button", { type: "button", class: "secondary", text: t("Kapat") });
    const done = () => { dlg.close(); dlg.remove(); };
    close.addEventListener("click", done);
    dlg.addEventListener("cancel", (e) => { e.preventDefault(); done(); });
    const draw = (d) => {
      const r = d?.report;
      if (!r) { body.replaceChildren(el("p", { class: "hint", text: t("Henüz rapor hazırlanmadı.") })); return; }
      const pct = (x) => (!r.works ? "" : (100 * x) / r.works < 0.1 ? "<%0,1" : `%${((100 * x) / r.works).toFixed(1).replace(".", ",")}`);
      const rows = [];
      let group = null;
      for (const q of d.rows) {
        if (q.group !== group) { group = q.group; rows.push(el("tr", { class: "group" }, el("th", { colspan: 4, text: t(QUALITY_GROUPS[group]) }))); }
        const c = r.counts[q.key] || 0;
        let act = null;
        if (c && q.key === "dup") act = el("a", { href: "/duplicates", text: t("Mükerrer kayıtlar →") });
        else if (c) {
          act = el("button", { type: "button", class: "link", text: t("Listede göster") });
          act.addEventListener("click", () => {
            done();
            if (q.group === "missing") showMissing(q.key);
            else { state.relations = new Set([q.key]); relMs.setSelected?.([q.key]); reload(); }
          });
        }
        rows.push(el("tr", {}, el("td", { text: t(q.label) }), el("td", { class: "num", text: nf.format(c) }), el("td", { class: "num", text: c ? pct(c) : "" }), el("td", {}, act)));
      }
      const when = r.at ? new Date(r.at).toLocaleString() : "";
      body.replaceChildren(
        el("p", { class: "hint", text: t(`Son rapor: ${when} · kapsam: ${r.scope || "—"} · ${nf.format(r.works)} eser, ${nf.format(r.problem_works)} eserde en az bir sorun.`) }),
        el("div", { class: "rs-scroll" }, el("table", { class: "quality-table" },
          el("thead", {}, el("tr", {}, el("th", { text: t("Sorun") }), el("th", { class: "num", text: t("Eser") }), el("th", { class: "num", text: "%" }), el("th", {}))),
          el("tbody", {}, ...rows))),
        el("p", { class: "hint", text: t("Listede göster, raporun kapsamını değil Kütüphane'deki güncel süzgeçleri kullanır; seçilen sorun süzgeçlere eklenir.") }),
        r.csv ? el("p", {}, el("a", { href: "/api/quality/report.csv", download: "", text: t("Sorunlu eserler (CSV)") })) : null);
    };
    dlg.append(el("h3", { id: "qdTitle", text: t("Veri kalitesi raporu") }),
      el("p", { class: "hint", text: t(`Eser düzeyinde: eserin hiçbir kaydında (elle düzeltmeler dahil) bulunmayan bilgiler, karar bekleyen mükerrer önerileri (son mükerrer taramasına göre), geri çekilmiş ve düzeltilmiş eserler. Veri değiştirilmez. Yeni raporun kapsamı: ${what}. Bütün kütüphanede birkaç dakika sürebilir; arka planda çalışır.`) }),
      body, status, el("div", { class: "actions" }, close, run));
    document.body.append(dlg);
    dlg.showModal();
    body.replaceChildren(bookLoader(t("Son rapor yükleniyor…")));
    try { draw(await api("/api/quality")); } catch (err) { body.replaceChildren(el("p", { class: "msg err", text: err.message })); }
    run.addEventListener("click", async () => {
      const req = exportBody("bibtex", n ? "selected" : "filter");
      delete req.format; delete req.sort; delete req.desc; delete req.label;
      req.scope_label = what;
      run.disabled = true;
      try {
        const job = await api("/api/quality", req);
        const fin = await followTaskBox(job, status);
        if (fin?.state === "done") { status.hidden = true; draw(await api("/api/quality")); }
      } catch (err) { status.hidden = false; status.className = "msg err"; status.textContent = err.message; }
      run.disabled = false;
    });
  }

  // Dil tespiti ve doğrulaması (kalıcı görev; yerleşik fastText modeli, ağ isteği yok)
  async function langDialog() {
    const n = state.checked.size;
    const what = n ? t(`işaretli ${nf.format(n)} eser`) : (hasFilter() || state.scope === "fulltext" ? t(`filtreye uyan ${nf.format(state.total)} eser`) : t(`tüm ${nf.format(state.total)} eser`));
    let info = null;
    try { info = await api("/api/languages/summary"); } catch {}
    const c = info?.counts || {};
    if (!(await formDialog(t("Dil tespiti ve doğrulaması"), [
      el("p", { class: "hint", text: t(`Kapsam: ${what} (eserlerin tüm kayıtları). Her kaydın başlığı ve özeti yerleşik dil modeliyle değerlendirilir ve kaynağın bildirdiği dille karşılaştırılır:`) }),
      el("ul", { class: "hint" },
        el("li", { text: t("Kaynakta dil yoksa tespit edilen dil yazılır.") }),
        el("li", { text: t("PubMed ve Europe PMC'nin yayın dili korunur; uyuşmazlık yalnızca işaretlenir (ör. İngilizce başlık ve özetli Almanca makale).") }),
        el("li", { text: t("Diğer kaynaklarda dil açıkça farklıysa (uzun metin, yüksek güven) düzeltilir.") }),
        el("li", { text: t("Sonuç kalıcıdır: eksik metadata tamamlama, kaynaktan güncelleme ya da yeniden üretim tespit edilen dili sıfırlamaz.") })),
      info ? el("p", { class: "hint", text: t(`Model: ${info.model === "fasttext-lid176" ? "fastText lid.176 (176 dil)" : "langdetect (yedek)"} · daha önce bakılan ${nf.format(info.checked)} / ${nf.format(info.records)} kayıt: ${nf.format(c.agree || 0)} uyuşuyor, ${nf.format(c.filled || 0)} tamamlandı, ${nf.format(c.corrected || 0)} düzeltildi, ${nf.format(c.disagree || 0)} uyuşmuyor, ${nf.format(c.unknown || 0)} belirlenemedi.`) }) : null,
      el("p", { class: "hint", text: t("Dil tespiti yapılmış kayıtlara bir daha bakılmaz; yalnızca yeni ve henüz bakılmamış kayıtlar işlenir. Rapor ve elle düzeltme: Dil tespiti sayfası.") })], t("Başlat")))) return;
    const body = exportBody("bibtex", n ? "selected" : "filter");
    delete body.format; delete body.sort; delete body.desc; delete body.label;
    try {
      const job = await api("/api/languages/detect", body);
      const done = await followTaskBox(job, $("oaStatus"));
      if (done?.state === "done") toast("ok", done.result?.summary || t("Tamamlandı."));
      if (state.selected) select(state.selected);
      loadList();
    } catch (err) { toastMsg("err", err.message); }
  }

  // --- Araştırma kümeleri: filtre seçimi ve Kütüphane'den kümeye ekleme ---
  // Araştırma havuzu süzgeci: araştırmanın o anki havuzundaki eserler (research_pool, durum in)
  async function loadPools() {
    let pools;
    try { pools = await api("/api/research/pools"); } catch { return; }
    const sel = $("recPool"), keep = sel.dataset.want || (state.researchIncluded ? String(state.researchId) : "");
    sel.replaceChildren(el("option", { value: "", text: t("Tüm kütüphane") }),
      ...pools.map((x) => el("option", { value: String(x.id), text: x.works == null ? x.name : `${x.name} (${nf.format(x.works)})` })));
    sel.value = pools.some((x) => String(x.id) === keep) ? keep : "";
    delete sel.dataset.want;
  }
  let collections = [];
  async function loadCollections() {
    try { collections = await api("/api/collections"); } catch { return; }
    const sel = $("recCollection"), keep = state.collectionId;
    sel.replaceChildren(el("option", { value: "", text: t("Tüm kütüphane") }),
      ...collections.map((x) => el("option", { value: String(x.id), text: `${x.name} (${nf.format(x.works)})` })));
    sel.value = collections.some((x) => String(x.id) === String(keep)) ? String(keep) : "";
  }
  // Araştırma kümesine ekle / çıkar (işaretli eserler ya da filtreye uyanlar; eser düzeyinde)
  async function toCollectionDialog() {
    await loadCollections();
    const n = state.checked.size;
    const what = n ? t(`işaretli ${nf.format(n)} eser`)
      : (hasFilter() || state.scope === "fulltext" ? t(`filtreye uyan ${nf.format(state.total)} eser`) : t(`kütüphanedeki tüm ${nf.format(state.total)} eser`));
    const mode = el("select", { id: "tcMode" }, el("option", { value: "add", text: t("Kümeye ekle") }), el("option", { value: "remove", text: t("Kümeden çıkar") }));
    const pick = el("select", { id: "tcPick" }, el("option", { value: "", text: t("Yeni küme…") }),
      ...collections.map((x) => el("option", { value: String(x.id), text: `${x.name} (${nf.format(x.works)} eser)`, selected: String(x.id) === String(state.collectionId) })));
    const name = el("input", { id: "tcName", maxlength: 200, placeholder: t("ör. Sepsis derlemesi — seçilenler") });
    const nameRow = el("div", { class: "field" }, el("label", { for: "tcName", text: t("Yeni kümenin adı") }), name);
    const sync = () => { nameRow.hidden = !!pick.value || mode.value === "remove"; };
    pick.addEventListener("change", sync); mode.addEventListener("change", sync); sync();
    if (!(await formDialog(t("Araştırma kümesi"), [
      el("p", { class: "hint", text: t(`Kapsam: ${what}. Kümeler Araştırmalar'da yayın kaynağı olarak seçilir; kayıtlar Kütüphane'de kalır.`) }),
      el("div", { class: "field" }, el("label", { for: "tcMode", text: t("İşlem") }), mode),
      el("div", { class: "field" }, el("label", { for: "tcPick", text: t("Küme") }), pick), nameRow], t("Uygula")))) return;
    if (!pick.value && (mode.value === "remove" || !name.value.trim())) return toastMsg("err", t("Küme seçin ya da yeni kümenin adını yazın."));
    const body = exportBody("bibtex", n ? "selected" : "filter");
    delete body.format; delete body.sort; delete body.desc;
    body.source_collection_id = body.collection_id || null;   // Kütüphane'de seçili küme süzgeci (kaynak)
    body.collection_id = pick.value ? Number(pick.value) : null;
    body.name = pick.value ? null : name.value.trim();
    body.remove = mode.value === "remove";
    try {
      const r = await api("/api/collections/add", body);
      toast("ok", t(body.remove ? `${nf.format(r.changed)} eser “${r.collection.name}” kümesinden çıkarıldı (kalan ${nf.format(r.collection.works)} eser).`
                                : `${nf.format(r.changed)} eser “${r.collection.name}” kümesine eklendi (toplam ${nf.format(r.collection.works)} eser).`));
      await loadCollections();
      if (state.collectionId) reload();
    } catch (err) { toastMsg("err", err.message); }
  }

  // Dil tespiti süzgecinde seçilen seçeneğin açıklaması (seçeneğin title'ı) süzgecin altında
  function langCheckHint() {
    const sel = $("fLangCheck"), hint = $("fLangCheckHint");
    if (!sel || !hint) return;
    const opt = sel.selectedOptions[0];
    hint.textContent = opt && opt.value ? t(opt.title) : "";
    hint.hidden = !hint.textContent;
  }

  // Eksik metadata ve özetleri tamamla: işaretliler varsa onlar, yoksa listedeki filtreye uyanlar (İşlemler > Araçlar)
  async function enrichDialog() {
      const scope = state.checked.size ? "selected" : "filter";
      const what = scope === "selected" ? t(`işaretli ${nf.format(state.checked.size)} kayıt`)
        : (hasFilter() || state.scope === "fulltext" ? t(`filtreye uyan ${nf.format(state.total)} kayıt`) : t(`tüm ${nf.format(state.total)} kayıt`));
      const ok = await confirmDialog({ title: t("Eksik metadata ve özetleri tamamla"), confirmText: t("Başlat"),
        message: t(`Kapsam: ${what}. Özeti, yazarı, yılı, dergisi veya DOI'si eksik olanların karşılıkları DOI/PMID ile PubMed, Crossref, Europe PMC, DOAJ, DataCite, OpenCitations, CORE ve OpenAlex'te aranır; bulunan kayıtlar aynı esere bağlanır ve eksik alanlar (özetler dahil) tamamlanır. Kapsamdaki tüm eserler işlenir (5.000 sınırı kaldırıldı); kesilirse kaldığı yerden sürer.`) });
      if (!ok) return;
      const body = exportBody("bibtex", scope);
      delete body.format; delete body.sort; delete body.desc; delete body.label;
      const box = $("oaStatus");
      let job;
      try { job = await api("/api/enrich", body); }
      catch (err) { box.className = "oa-status err"; box.textContent = err.message; box.hidden = false; return; }
      if (!job.total) {
        box.className = "oa-status warn"; box.hidden = false;
        box.textContent = t("Kapsamda metadatası eksik ve DOI/PMID ile aranabilecek kayıt yok.");
        return;
      }
      await openFetchDialog(job, async (final, summary) => {
        box.className = `oa-status ${final.added ? "ok" : "warn"}`; box.textContent = summary; box.hidden = false;
        await Promise.all([loadSearches(), loadFacets()]);
        await loadList();
        if (state.selected) select(state.selected);
      }, "enrich");
  }

  // Kayıtlı aramaları güncelle: seçilen tamamlanmış aramalar sırayla yeniden çalışır (arka plan görevi)
  async function refreshSearchesDialog() {
    let list;
    try { list = await api("/api/searches/refreshable"); } catch (err) { return toastMsg("err", err.message); }
    if (!list.length) return toastMsg("warn", t("Güncellenebilecek tamamlanmış arama yok."));
    const boxes = list.map((s) => {
      const cb = el("input", { type: "checkbox", checked: s.incremental, value: s.id });
      return el("label", { class: "check search-pick" }, cb, " ",
        el("span", { translate: "no", text: `#${s.id} ${s.source_name} “${s.keywords}”${yearRange(s)}` }),
        el("span", { class: "hint", text: ` · ${nf.format(s.record_count)} ${t("kayıt")} · ${fmtDate(s.created_at)} · `
          + (s.incremental ? t("yalnızca yeniler") : t("tamamı yeniden (yalnızca yeniler desteklenmiyor)")) }));
    });
    if (!(await formDialog(t("Kayıtlı aramaları güncelle"), [
      el("p", { class: "hint", text: "Seçilen aramalar sırayla yeniden çalışır ve yeni kayıtlar veritabanına eklenir. Crossref, PubMed ve Europe PMC'de yalnızca son çalıştırmadan sonra eklenen/güncellenen kayıtlar alınır; OpenAlex bunu desteklemediği için arama baştan çalışır (günlük bütçeden düşer). İlerleme listenin üstünde ve Hakkında > arka plan işlerinde görünür." }),
      el("div", { class: "search-admin" }, ...boxes)], t("Güncelle")))) return;
    const ids = boxes.map((b) => b.querySelector("input")).filter((c) => c.checked).map((c) => Number(c.value));
    if (!ids.length) return;
    try {
      const job = await followTaskBox(await api("/api/searches/refresh", { search_ids: ids }), $("toolsStatus"));
      const r = job.result || {};
      if (job.state === "error") toastMsg("err", job.error || "");
      else toastMsg(r.errors?.length ? "warn" : "ok", t(`${nf.format(r.done || 0)} arama güncellendi, ${nf.format(r.new || 0)} yeni kayıt.`)
        + (r.errors?.length ? ` ${r.errors.slice(0, 3).join("; ")}` : ""));
      await Promise.all([loadSearches(), loadFacets()]); reload();
    } catch (err) { toastMsg("err", err.message); }
  }

  // İşlem sonucu: kısa bildirim (toast)
  function toastMsg(cls, text) { toast(cls, text); }

  /** Bir veritabanı işinden sonra listeyi o aramaya göre filtreleyip gösterir. */
  async function showSearch(searchId) {
    if (!state.available) return;
    state.searchId = searchId ? String(searchId) : "";
    state.q = "";
    $("recQuery").value = "";
    await Promise.all([loadSearches(), loadFacets()]);
    reload();
  }

  init();
  return { showSearch };
})();
