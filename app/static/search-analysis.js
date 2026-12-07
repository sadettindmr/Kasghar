// Analiz > Arama analizleri: aramalardan ve literatür taramalarından PROSPERO metinleri, sorgu ilerlemesi, PRISMA
// belirleme sayıları, filtre doğrulaması, grafikler ve sorgu günlüğü. analysis.html > searchAnalysis(panel).
/* global $, el, api, t, nf, LOCALE, toast, bookLoader, confirmDialog */

const SA_KEY = "kasghar.searchAnalysis";  // {s: [arama], m: [literatür taraması], group}
const SVG_NS = "http://www.w3.org/2000/svg";


// tabloların sayı sütunlarının açıklamaları (tablonun altında)
const PRISMA_COLS = [
  ["Kaynaktaki sonuç", "Arama yapıldığında kaynağın bildirdiği sonuç sayısı."],
  ["Veritabanına yazılan", "Aramaya bağlı tekil kayıt. Kaynak yeniden indirildiyse önceki indirmenin kayıtları da sayılır; sonuç sayısını aşabilir."],
  ["Mükerrer elenen", "Yazılan − kalan: tablodaki daha önceki bir aramada bulunan eserlerin kayıtları ve aynı aramada aynı eserin tekrar kayıtları."],
  ["Mükerrer elemesinden sonra kalan", "Tablodaki daha önceki aramaların hiçbirinde bulunmayan eserler. Toplamı tekil eser sayısıdır; araştırmanın başlangıç havuzu bu eserlerdir. Aramaların sırası değişirse satırlara dağılımı değişir, toplamı değişmez."],
  ["Yalnızca bu aramada", "Diğer aramaların hiçbirinde bulunmayan eserler: bu arama yapılmasaydı kaybedilecek olanlar. Sıradan etkilenmez. Toplamı tekil eser sayısından küçüktür; aradaki fark en az iki aramada bulunan eserlerdir. Havuza ayrıca eklenmez."],
];
const OVERLAP_COLS = [
  ["Kaynak sütunları", "Satırdaki ve sütundaki kaynağın ikisinde de bulunan eser sayısı. Satır ve sütun aynı kaynaksa (köşegen) o kaynakta bulunan tüm eserler."],
  ["Yalnızca bu kaynakta", "Diğer kaynakların hiçbirinde bulunmayan eserler: kaynağın taramaya tek başına katkısı. DOI ya da PMID'si olmadığı için başka kaynaktaki karşılığına bağlanamayan kayıtlar da burada sayılabilir."],
];
const colHelp = (rows) => el("details", { class: "col-help", open: true }, el("summary", { text: t("Kolon açıklamaları") }),
  el("dl", {}, ...rows.flatMap(([k, v]) => [el("dt", { text: t(k) }), el("dd", { text: t(v) })])));

// PRISMA kaynak tablosu — terim, kaynak, arama zamanı, sonuç, veritabanına yazılan, mükerrer elenen / kalan
function prismaSources(pt) {
  if (!pt?.rows?.length) return null;
  const d = (x) => x ? new Date(x).toLocaleString(LOCALE, { dateStyle: "short", timeStyle: "short" }) : "—";
  const when = (a, b) => !b || a?.slice(0, 10) === b.slice(0, 10) ? d(a) : `${d(a)} – ${d(b)}`;
  const num = (v) => el("td", { class: "num", text: nf.format(v || 0) });
  const heads = ["Sorgu", "Kaynak", "Aranan terim / gönderilen sorgu", "Yayın yılı", "Arama zamanı", "Kaynaktaki sonuç",
    "Veritabanına yazılan", "Mükerrer elenen", "Mükerrer elemesinden sonra kalan", "Yalnızca bu aramada"];
  const tot = pt.total || {};
  return el("div", { class: "prisma-sources" },
    el("h3", { text: t("Kaynaklara göre arama ve mükerrer eleme") }),
    el("div", { class: "table-scroll" }, el("table", { class: "about-table" },
      el("thead", {}, el("tr", {}, ...heads.map((h, i) => el("th", { class: i > 4 ? "num" : null, text: t(h) })))),
      el("tbody", {}, ...pt.rows.map((x) => el("tr", {},
        el("td", { text: x.cell }),
        el("td", {}, el("span", { class: `src-dot src-${x.id}` }, x.name)),
        el("td", {}, el("span", { text: x.keywords || "" }), x.query ? el("div", { class: "hint" }, el("code", { text: x.query })) : null),
        el("td", { text: x.years || t("sınırsız") }), el("td", { text: when(x.started, x.finished) }),
        num(x.results), num(x.saved), num(x.duplicates), num(x.kept), num(x.only_here))),
        el("tr", { class: "sa-total" }, el("th", { colspan: "5", text: t("Toplam") }),
          ...["results", "saved", "duplicates", "kept", "only_here"].map((k) => el("th", { class: "num", text: nf.format(tot[k] || 0) })))))),
    colHelp(PRISMA_COLS),
    el("p", { class: "hint", text: t("Mükerrer elemesinde aramalar tablodaki sırayla değerlendirildi: bir eser ilk bulunduğu aramaya sayılır, sonraki aramalardaki ve aynı aramadaki tekrar kayıtları mükerrer olarak elenir. Kalanların toplamı tekil eser sayısıdır.") }));
}

function svgEl(tag, attrs = {}, ...children) {
  const n = document.createElementNS(SVG_NS, tag);
  for (const [k, v] of Object.entries(attrs)) if (v != null) n.setAttribute(k, v);
  for (const c of children) if (c != null) n.append(c);
  return n;
}

// Yatay yığılmış çubuklar: rows [{label, parts: {kaynak: n}}]
function hBarChart(rows, keys, names, { width = 640, rowH = 22 } = {}) {
  const max = Math.max(1, ...rows.map((r) => keys.reduce((s, k) => s + (r.parts[k] || 0), 0)));
  const labelW = 150, h = rows.length * (rowH + 6) + 6;
  const svg = svgEl("svg", { viewBox: `0 0 ${width} ${h}`, width, class: "an-chart", role: "img" });
  rows.forEach((r, i) => {
    const y = 6 + i * (rowH + 6);
    svg.append(svgEl("text", { x: labelW - 8, y: y + rowH * 0.7, "text-anchor": "end", class: "an-axis" }, r.label));
    let x = labelW;
    const total = keys.reduce((s, k) => s + (r.parts[k] || 0), 0);
    for (const k of keys) {
      const v = r.parts[k] || 0;
      if (!v) continue;
      const w = (v / max) * (width - labelW - 70);
      svg.append(svgEl("rect", { x, y, width: Math.max(w, 1), height: rowH, rx: 3, class: `bar-seg src-${k}` },
        svgEl("title", {}, `${names[k] || k}: ${nf.format(v)}`)));
      x += w;
    }
    svg.append(svgEl("text", { x: x + 6, y: y + rowH * 0.7, class: "an-val" }, nf.format(total)));
  });
  return svg;
}

// Dikey yığılmış çubuklar: cols [{label, parts}]
function vBarChart(cols, keys, names, { height = 220 } = {}) {
  const colW = 34, gap = 10, left = 46, bottom = 26;
  const width = left + cols.length * (colW + gap) + 10;
  const max = Math.max(1, ...cols.map((c) => keys.reduce((s, k) => s + (c.parts[k] || 0), 0)));
  const svg = svgEl("svg", { viewBox: `0 0 ${width} ${height}`, width, class: "an-chart", role: "img" });
  const plotH = height - bottom - 10;
  for (const f of [0, 0.5, 1]) {
    const y = 10 + plotH * (1 - f);
    svg.append(svgEl("line", { x1: left, x2: width - 4, y1: y, y2: y, class: "an-grid" }),
      svgEl("text", { x: left - 6, y: y + 4, "text-anchor": "end", class: "an-axis" }, nf.format(Math.round(max * f))));
  }
  cols.forEach((c, i) => {
    const x = left + 4 + i * (colW + gap);
    let y = 10 + plotH;
    for (const k of keys) {
      const v = c.parts[k] || 0;
      if (!v) continue;
      const hgt = (v / max) * plotH;
      y -= hgt;
      svg.append(svgEl("rect", { x, y, width: colW, height: Math.max(hgt, 1), class: `bar-seg src-${k}` },
        svgEl("title", {}, `${c.label} · ${names[k] || k}: ${nf.format(v)}`)));
    }
    svg.append(svgEl("text", { x: x + colW / 2, y: height - 8, "text-anchor": "middle", class: "an-axis" }, String(c.label)));
  });
  return svg;
}

const CRIT_LABELS = { language: "Dil", types: "Yayın türü", exclude_preprints: "Ön baskıları dışla", exclude_retracted: "Geri çekilenleri dışla",
  require_abstract: "Özeti olanlar", open_access: "Açık erişim", humans: "İnsan çalışmaları", min_citations: "En az atıf" };

function legend(keys, names) {
  return el("div", { class: "an-legend" }, ...keys.map((k) => el("span", { class: `an-leg src-${k}` }, el("i"), names[k] || k)));
}

async function searchAnalysis(panel) {
  let data = null, targets = { searches: [], multi: [] };
  // s / m: seçili arama ve literatür taraması kimlikleri
  let prefs = { s: [], m: [], group: true };
  try { prefs = { ...prefs, ...JSON.parse(localStorage.getItem(SA_KEY) || "{}") }; } catch {}
  prefs.s = Array.isArray(prefs.s) ? prefs.s : []; prefs.m = Array.isArray(prefs.m) ? prefs.m : [];
  // bağlantıyla açılış (/analysis#search/multi/12, #search/search/34): o arama seçilir ve analiz başlar;
  // sayfaya doğrudan girildiğinde analiz kendiliğinden başlamaz
  const hm = /^#search\/(search|multi)\/(\d+)/.exec(location.hash);
  if (hm) {
    prefs.s = hm[1] === "search" ? [Number(hm[2])] : []; prefs.m = hm[1] === "multi" ? [Number(hm[2])] : [];
    history.replaceState(null, "", "#search");
  }
  let filterText = "";
  const savePrefs = () => { try { localStorage.setItem(SA_KEY, JSON.stringify(prefs)); } catch {} };
  const head = el("div", { class: "sa-head" });
  const links = el("span", { class: "sa-links" });
  const body = el("div", { class: "sa-body" });
  panel.replaceChildren(head, body);

  async function loadTargets() {
    targets = await api("/api/analysis/targets");
    prefs.s = prefs.s.filter((id) => targets.searches.some((x) => x.id === id));  // silinmiş aramalar
    prefs.m = prefs.m.filter((id) => targets.multi.some((x) => x.id === id));
  }

  const fmtD = (x) => new Date(x).toLocaleDateString(LOCALE);
  const picker = el("section", { class: "card sa-picker" });
  panel.insertBefore(picker, body);

  function renderHead() {
    const print = el("button", { type: "button", class: "ghost small", text: t("Yazdır / PDF") });
    print.addEventListener("click", () => window.print());
    head.replaceChildren(links, print);
    renderPicker();
  }

  // Arama seçici: literatür taramaları ve aramalar; birden çoğu işaretlenip tek analizde birleştirilir
  function renderPicker() {
    const n = prefs.s.length + prefs.m.length;
    const q = filterText.trim().toLocaleLowerCase(LOCALE);
    const match = (txt) => !q || txt.toLocaleLowerCase(LOCALE).includes(q);
    const row = (kind, x, label, sub) => {
      const list = kind === "m" ? prefs.m : prefs.s;
      const cb = el("input", { type: "checkbox", checked: list.includes(x.id), "aria-label": label });
      cb.addEventListener("change", () => {
        prefs[kind] = cb.checked ? [...new Set([...prefs[kind], x.id])] : prefs[kind].filter((i) => i !== x.id);
        savePrefs(); renderPicker();
      });
      return el("label", { class: `sa-pick${cb.checked ? " on" : ""}` }, cb,
        el("span", { class: "sa-pick-text" },
          el("span", { class: "sa-pick-main" }, el("span", { class: `sa-kind sa-kind-${kind}`, text: t(kind === "m" ? "Literatür taraması" : "Arama") }),
            el("span", { class: "rec-data", text: label })),
          el("span", { class: "hint", text: sub })),
        el("span", { class: "sa-pick-side hint", text: side }));
    };
    let side = "";
    // tek liste: literatür taramaları ve aramalar birlikte, en yeni üstte; tür süzgeci arama kutusunun yanında
    const showM = prefs.showM !== false, showS = prefs.showS !== false;
    const items = [
      ...(showM ? targets.multi.filter((x) => match(`#${x.id} ${x.keywords} ${x.sources.join(" ")} ${x.tag || ""}`))
        .map((x) => ({ at: x.created_at, node: (side = fmtD(x.created_at), row("m", x, `#${x.id} “${x.keywords}”`, `${x.sources.join(", ")}${x.tag ? ` · # ${x.tag}` : ""}`)) })) : []),
      ...(showS ? targets.searches.filter((x) => match(`#${x.id} ${x.name} ${x.keywords} ${x.period}`))
        .map((x) => ({ at: x.created_at, node: (side = `${nf.format(x.retrieved || 0)} ${t("kayıt")} · ${fmtD(x.created_at)}`,
                                                row("s", x, `#${x.id} ${x.name} “${x.keywords}”`, x.period || "")) })) : []),
    ].sort((a, b) => String(b.at).localeCompare(String(a.at))).map((x) => x.node);
    const kindBox = (key, label) => {
      const c = el("input", { type: "checkbox", checked: prefs[key] !== false });
      c.addEventListener("change", () => { prefs[key] = c.checked; savePrefs(); renderPicker(); });
      return el("label", { class: "chk" }, c, " " + t(label));
    };
    const filter = el("input", { type: "search", value: filterText, placeholder: t("Aramalarda süz…"), "aria-label": t("Aramalarda süz") });
    filter.addEventListener("input", () => { filterText = filter.value; renderPicker(); const f = picker.querySelector("input[type=search]"); f.focus(); f.setSelectionRange(f.value.length, f.value.length); });
    const cb = el("input", { type: "checkbox", checked: prefs.group !== false });
    cb.addEventListener("change", () => { prefs.group = cb.checked; savePrefs(); });
    const run = el("button", { type: "button", id: "saRunBtn", text: t("Analizi başlat"), disabled: !n });
    run.addEventListener("click", loadAnalysis);
    const clear = el("button", { type: "button", class: "ghost small", text: t("Seçimi temizle"), disabled: !n });
    clear.addEventListener("click", () => { prefs.s = []; prefs.m = []; savePrefs(); renderPicker(); });
    const empty = !targets.searches.length && !targets.multi.length;
    picker.replaceChildren(...[
      el("div", { class: "card-head sa-pick-head" }, el("div", {}, el("h2", { text: t("Analiz edilecek aramalar") }),
        el("p", { text: t("Bir ya da birden çok arama ve literatür taraması işaretleyin; seçilenler tek analizde birleştirilir (aynı yayın bir kez sayılır). Ardından “Analizi başlat”a basın.") }))),
      empty ? el("p", { class: "msg info", text: t("Henüz analiz edilebilecek arama yok. Kütüphane sayfasında veritabanına kaydedilen her arama ve her literatür taraması burada raporlanır.") }) : null,
      empty ? null : el("div", { class: "sa-pick-tools" }, filter, el("span", { class: "hint", text: t(`${nf.format(n)} seçili`) }), clear),
      empty ? null : el("div", { class: "sa-pick-kinds" }, el("span", { class: "hint", text: t("Göster:") }),
        kindBox("showM", "Literatür taramaları"), kindBox("showS", "Aramalar")),
      empty ? null : el("div", { class: "sa-pick-list" },
        ...(items.length ? items : [el("p", { class: "hint sa-pick-none", text: t(!showM && !showS ? "Gösterilecek tür seçin." : "Süzgece uyan arama yok.") })])),
      empty ? null : el("div", { class: "sa-pick-foot" },
        el("label", { class: "chk sa-group", title: t("Aynı sorgunun diğer kaynak ve yıllardaki aramaları ile onu VE ile daraltan birleşik sorgular da rapora girer.") },
          cb, " " + t("Aynı sorgunun diğer aramalarını da kat")), run)].filter(Boolean));
  }

  // analiz başlatılmadan önceki boş durum
  function idle() {
    links.replaceChildren(); data = null;
    body.replaceChildren(el("p", { class: "hint sa-idle", text: t("Aramaları seçip “Analizi başlat”a basın.") }));
  }

  function renderLinks(d) {
    const q = d.query || "";
    const a = (path, text, primary) => el("a", { class: `button-link ${primary ? "" : "ghost-link "}small`, href: `${d.url}/${path}${q}`, text: t(text) });
    links.replaceChildren(a("report.xlsx", "Rapor (Excel)", true), a("log.csv", "Sorgu günlüğü (CSV)"), a("prospero.txt", "PROSPERO metinleri (.txt)"));
  }

  // --- analiz ---
  async function loadAnalysis() {
    links.replaceChildren();
    if (!prefs.s.length && !prefs.m.length) return idle();
    const q = [...prefs.s.map((i) => `s=${i}`), ...prefs.m.map((i) => `m=${i}`), ...(prefs.group === false ? ["group=false"] : [])];
    const url = `/api/analysis/selection?${q.join("&")}`;
    for (const b of document.querySelectorAll("#saRunBtn")) b.disabled = true;
    body.replaceChildren(bookLoader(t("Analiz hazırlanıyor…")));
    try { data = await api(url); } catch (err) { body.replaceChildren(el("p", { class: "msg err", text: err.message })); return; }
    finally { for (const b of document.querySelectorAll("#saRunBtn")) b.disabled = !(prefs.s.length + prefs.m.length); }
    renderLinks(data);
    render(data);
    body.scrollIntoView({ behavior: "smooth", block: "start" });
  }

  function copyBtn(text) {
    const b = el("button", { type: "button", class: "ghost small", text: t("Kopyala") });
    b.addEventListener("click", async () => { try { await navigator.clipboard.writeText(text); b.textContent = t("Kopyalandı"); } catch {} });
    return b;
  }

  function render(d) {
    const names = d.source_names, keys = d.plan.sources, pr = d.prisma, tot = d.progress[d.progress.length - 1] || {};
    const kpi = (v, label) => el("div", { class: "an-kpi" }, el("b", { text: nf.format(v || 0) }), el("span", { text: t(label) }));
    const card = (title, desc, ...children) => el("section", { class: "card sa-card" },
      el("div", { class: "card-head" }, el("h2", { text: t(title) }), desc ? el("p", { text: t(desc) }) : null), ...children);
    const allText = d.texts.map((x) => `${x.field}\n${x.text}`).join("\n\n");
    // 1) PROSPERO metinleri (en üstte)
    const prospero = card("PROSPERO: arama stratejisi metinleri",
      "Gerçekleşen aramalardan (kaynağa gönderilen sorgular, yıllar, alınan kayıtlar, ölçütler) üretilen, PROSPERO kayıt formunun “Searching and screening” alanlarına uygun İngilizce metinler. Kopyalayıp forma yapıştırabilirsiniz.",
      el("div", { class: "actions" }, copyBtn(allText)),
      ...d.texts.map((x) => el("div", { class: "sa-text" },
        el("div", { class: "sa-text-head" }, el("b", { lang: "en", translate: "no", class: "rec-data", text: x.field }),
          el("span", { class: "hint", text: ` · ${t(x.field_tr)}` }), copyBtn(x.text)),
        el("p", { lang: "en", translate: "no", class: "rec-data", text: x.text }),
        x.hint ? el("p", { class: "hint", text: t(x.hint) }) : null)),
      d.results_text ? el("div", { class: "sa-text" },
        el("div", { class: "sa-text-head" }, el("b", { text: t("Gerçekleşen arama özeti (rapor için)") }), copyBtn(d.results_text)),
        el("p", { lang: "en", translate: "no", class: "rec-data", text: d.results_text })) : null,
      d.deviations.length ? el("div", { class: "sa-text sa-dev" },
        el("div", { class: "sa-text-head" }, el("b", { text: t("Plandan sapmalar (PROSPERO'da tarih ve gerekçesiyle bildirilmeli)") }), copyBtn(d.deviations.join("\n"))),
        el("ul", { lang: "en", translate: "no", class: "rec-data" }, ...d.deviations.map((x) => el("li", { text: x })))) : null);
    // 2) özet
    const kpis = el("div", { class: "an-kpis" }, kpi(tot.base, "Temel sorgu"), kpi(tot.base_run, "Çalıştırılan"),
      kpi(tot.base_limit, "Sınıra ulaşan"), kpi(tot.combined_required, "Gereken birleşik sorgu"), kpi(tot.truncated, "Kesilen sorgu"),
      kpi(pr.identified, "Belirlenen kayıt"), kpi(pr.unique, "Tekil eser"), kpi(pr.retained, "Taramaya kalan"));
    // 3) ilerleme tablosu
    const progTable = card("Kaynaklara göre sorgu ilerlemesi", "Temel sorgular ve sınıra ulaşanlar için gereken birleşik sorgular; alınan kayıtlar tekilleştirmeden öncedir.",
      el("div", { class: "table-scroll" }, el("table", { class: "about-table an-table" },
        el("thead", {}, el("tr", {}, ...["Kaynak", "Temel sorgu", "Çalıştırılan", "Hatalı", "Sınıra ulaşan", "Gereken birleşik", "Çalıştırılan birleşik", "Kesilen", "Alınan kayıt"]
          .map((h, i) => el("th", { class: i ? "num" : null, text: t(h) })))),
        el("tbody", {}, ...d.progress.map((r) => el("tr", { class: r.source === "total" ? "sa-total" : null },
          el("td", {}, r.source === "total" ? el("b", { text: t("Toplam") }) : el("span", { class: `src-dot src-${r.source}` }, r.name)),
          ...["base", "base_run", "failed", "base_limit", "combined_required", "combined_run", "truncated", "retrieved"].map((k) => el("td", { class: "num", text: nf.format(r[k] || 0) }))))))));
    // 4) PRISMA ve filtre doğrulaması
    const box = (label, n, extra) => el("div", { class: "pbox" }, el("span", { class: "hint", text: t(label) }), el("b", { text: nf.format(n || 0) }), extra || null);
    const prisma = card("PRISMA belirleme sayıları", "Rapordaki aramaların kayıtları üzerinden, eser düzeyinde (aynı yayının kayıtları birleşik); literatür taramasında uygunluk ölçütleriyle dışlananlar ayrıca gösterilir.",
      el("div", { class: "prisma-flow" },
        box("Belirlenen kayıtlar (tekilleştirmeden önce)", pr.identified),
        box("Mükerrer olduğu için çıkarılan", pr.duplicates),
        box("Tekilleştirmeden sonra", pr.unique),
        ...Object.entries(pr.removed_criteria || {}).map(([k, n]) => box(t(`Ölçütle dışlanan: ${t(k)}`), n)),
        box("Başlık / özet taramasına kalan", pr.retained, el("p", { class: "hint", text: t(`özeti olmayan: ${nf.format(pr.retained_no_abstract)}`) })),
        box("Kesilen sorgu (sınırlılık)", pr.truncated)),
      prismaSources(d.prisma_table));
    // 5) grafikler
    const srcRows = keys.map((k) => ({ label: names[k], parts: { [k]: (d.progress.find((r) => r.source === k) || {}).retrieved || 0 } }));
    const workRows = keys.map((k) => ({ label: names[k], parts: { [k]: d.per_source[k]?.works || 0 } }));
    const years = Object.keys(d.by_year);
    const charts = card("Grafikler", "Renkler kaynaklara göredir; çubuğun üzerine gelince sayı görünür.",
      legend(keys, names),
      el("div", { class: "sa-charts" },
        el("figure", {}, el("figcaption", { text: t("Kaynaklara göre alınan kayıt") }), hBarChart(srcRows, keys, names)),
        el("figure", {}, el("figcaption", { text: t("Kaynaklara göre tekil eser") }), hBarChart(workRows, keys, names)),
        years.length > 1 ? el("figure", { class: "wide" }, el("figcaption", { text: t("Arama yılına göre alınan kayıt") }),
          vBarChart(years.map((y) => ({ label: y, parts: d.by_year[y] })), keys, names)) : null,
        el("figure", { class: "wide" }, el("figcaption", { text: t("Terimlere göre alınan kayıt") }),
          hBarChart(Object.entries(d.by_term).map(([k, v]) => ({ label: k, parts: v })), keys, names)),
        Object.keys(d.pub_years).length > 1 ? el("figure", { class: "wide" }, el("figcaption", { text: t("Yayın yılına göre tekil eser") }),
          vBarChart(Object.entries(d.pub_years).map(([y, n]) => ({ label: y, parts: { works: n } })), ["works"], { works: t("Eser") })) : null));
    // ısı haritası: kaynak başına terim × yıl
    const status = (c) => c.failed ? "fail" : !c.run ? "none" : c.truncated ? "trunc" : c.limit_reached ? "limit" : "ok";
    const heat = card("Sorgu durumu: terim × yıl", "Her hücre bir temel sorgudur: gri çalıştırılmadı, çizgili hata verdi (yeniden çalıştırılmalı), yeşil tamam, sarı sınıra ulaştı (birleşik sorgular gerekli), kırmızı kesildi. Hücrenin üzerine gelince alınan / toplam görünür.",
      el("div", { class: "an-legend" }, ...[["ok", "Tamam"], ["limit", "Sınıra ulaştı"], ["trunc", "Kesildi"], ["fail", "Hata verdi"], ["none", "Çalıştırılmadı"]]
        .map(([k, l]) => el("span", { class: `an-leg sa-h-${k}` }, el("i"), t(l)))),
      el("div", { class: "sa-heats" }, ...keys.map((k) => {
        const cells = d.base.filter((c) => c.source === k);
        const ys = [...new Set(cells.map((c) => c.period))];
        const terms = d.plan.terms.filter((term) => cells.some((c) => c.term === term));
        return el("div", { class: "sa-heat" }, el("h3", { text: names[k] }),
          el("div", { class: "table-scroll" }, el("table", { class: "sa-heat-t" },
            el("thead", {}, el("tr", {}, el("th"), ...ys.map((y) => el("th", { text: !y ? t("tümü") : /^\d{4}$/.test(y) ? y.slice(2) : y })))),
            el("tbody", {}, ...terms.map((term) => el("tr", {}, el("th", { class: "rec-data", text: term }),
              ...ys.map((y) => { const c = cells.find((x) => x.term === term && x.period === y);
                if (!c) return el("td");
                return el("td", { class: `sa-h-${status(c)}`, title: `${c.id} · ${term} · ${y || t("tümü")}: ${c.run ? `${nf.format(c.retrieved || 0)} / ${nf.format(c.total || 0)}` : c.failed ? t("hata verdi") : t("çalıştırılmadı")}` }); })))))));
      })));
    // örtüşme matrisi
    const maxO = Math.max(1, ...keys.map((k) => d.overlap[k]?.[k] || 0));
    const overlap = card("Kaynaklar arası örtüşme", "Satır ve sütundaki kaynakların ikisinde de bulunan tekil eser sayısı; köşegen kaynaktaki tüm eserler, son sütun yalnızca o kaynakta bulunanlar.",
      el("div", { class: "table-scroll" }, el("table", { class: "about-table sa-overlap" },
        el("thead", {}, el("tr", {}, el("th"), ...keys.map((k) => el("th", { class: "num", text: names[k] })), el("th", { class: "num", text: t("Yalnızca bu kaynakta") }))),
        el("tbody", {}, ...keys.map((a) => el("tr", {}, el("th", { text: names[a] }),
          ...keys.map((b) => { const v = d.overlap[a]?.[b] || 0;
            return el("td", { class: "num", style: `background: color-mix(in srgb, var(--accent) ${Math.round((v / maxO) * 45)}%, transparent)`, text: v ? nf.format(v) : "–" }); }),
          el("td", { class: "num", text: nf.format(d.per_source[a]?.only || 0) })))))),
      colHelp(OVERLAP_COLS));
    // 6) sorgu günlüğü
    const filt = el("select", { "aria-label": t("Süz") }, ...[["all", "Tümü"], ["run", "Çalıştırılan"], ["none", "Çalıştırılmayan"], ["fail", "Hata veren"], ["limit", "Sınıra ulaşan"], ["trunc", "Kesilen"]]
      .map(([v, l]) => el("option", { value: v, text: t(l) })));
    const kind = el("select", { "aria-label": t("Tür") }, ...[["base", "Temel sorgular"], ["combined", "Birleşik sorgular"]].map(([v, l]) => el("option", { value: v, text: t(l) })));
    const logBody = el("tbody");
    const drawLog = () => {
      const rows = (kind.value === "base" ? d.base : d.combined).filter((c) => filt.value === "all" || (filt.value === "run" ? c.run : status(c) === filt.value));
      logBody.replaceChildren(...rows.slice(0, 500).map((c) => el("tr", {},
        el("td", { text: c.id }), el("td", { text: names[c.source] }), el("td", { class: "rec-data", text: c.combo ? `${c.term} + ${c.combo}` : c.term }),
        el("td", { text: c.period || t("tümü") }), el("td", { class: "rec-data sa-q", text: c.query || "–", title: c.options || null }),
        el("td", { text: c.date ? new Date(c.date).toLocaleDateString(LOCALE) : "–" }),
        el("td", { class: "num", text: c.retrieved == null ? "–" : nf.format(c.retrieved) }), el("td", { class: "num", text: c.total == null ? "–" : nf.format(c.total) }),
        el("td", { class: `sa-st sa-h-${status(c)}`, text: t({ ok: "tamam", limit: "sınır", trunc: "kesildi", fail: "hata", none: "—" }[status(c)]) }),
        el("td", {}, c.search_id ? el("a", { href: `/library?search_id=${c.search_id}`, text: t("Göster →") }) : null))),
        ...(rows.length > 500 ? [el("tr", {}, el("td", { colspan: 10, class: "hint", text: t(`İlk 500 gösteriliyor; tamamı CSV dosyasında.`) }))] : []),
        ...(rows.length ? [] : [el("tr", {}, el("td", { colspan: 10, class: "hint", text: t("Bu türde sorgu yok.") }))]));
    };
    filt.addEventListener("change", drawLog); kind.addEventListener("change", drawLog);
    const log = card("Sorgu günlüğü", "Her temel sorgu (kaynak × sorgu × yıl aralığı) ve onu VE ile daraltan birleşik sorgular; aynı hücrede birden çok arama varsa tamamlanmış son arama esas alınır.",
      el("div", { class: "actions" }, kind, filt, el("a", { class: "button-link ghost-link small", href: `${d.url}/log.csv${d.query || ""}`, text: t("CSV indir") })),
      el("div", { class: "table-scroll" }, el("table", { class: "about-table an-table sa-log" },
        el("thead", {}, el("tr", {}, ...["Kimlik", "Kaynak", "Sorgu", "Yıl", "Gönderilen sorgu", "Tarih", "Alınan", "Toplam", "Durum", ""].map((h, i) => el("th", { class: [6, 7].includes(i) ? "num" : null, text: t(h) })))),
        logBody)));
    drawLog();
    const notes = [];
    notes.push(el("h2", { class: "sa-title rec-data", text: d.name }));
    if (Object.keys(d.criteria || {}).length) {
      notes.push(el("p", { class: "hint" }, t("Literatür taraması ölçütleri: ") + Object.keys(d.criteria).filter((k) => k !== "field").map((k) => t(CRIT_LABELS[k] || k)).join(", ")
        + (d.tag ? ` · # ${d.tag}` : ""), " ", el("a", { href: "/", text: t("Literatür taraması sayfası →") })));
    }
    body.replaceChildren(...notes, prospero, kpis, progTable, prisma, charts, heat, overlap, log);
  }

  try { await loadTargets(); } catch (err) { panel.replaceChildren(el("p", { class: "msg err", text: err.message })); return; }
  renderHead();
  if (hm) loadAnalysis(); else idle();
}
