// Arama ve Ayarlar sayfalarının ortak yardımcıları.

const $ = (id) => document.getElementById(id);
const nf = new Intl.NumberFormat(LOCALE);

/** JSON API çağrısı. body verilirse POST (veya method), hata mesajını Türkçe döndürür. */
async function api(path, body, method) {
  const opts = method ? { method } : {};
  if (body !== undefined) {
    opts.method = method || "POST";
    opts.headers = { "Content-Type": "application/json" };
    opts.body = JSON.stringify(body ?? {});
  }
  const res = await fetch(path, opts);
  const data = await res.json().catch(() => ({}));
  // 4.5.3 erişim parolası: oturum düştüyse giriş sayfasına (döndükten sonra aynı sayfa açılır)
  if (res.status === 401 && !location.pathname.startsWith("/login")) {
    location.href = "/login?next=" + encodeURIComponent(location.pathname + location.search + location.hash);
  }
  if (!res.ok) {
    let detail = data.detail;
    if (Array.isArray(detail)) detail = detail.map((d) => d.msg.replace(/^Value error, /, "")).join("; ");
    throw new Error(detail || `Sunucu hatası (${res.status})`);
  }
  return data;
}

/** İndirilen dosyaların nereye kaydedileceği (Ayarlar > Genel): browser | folder | both */
let saveTargetCache = null;
async function getSaveTarget() {
  if (!saveTargetCache) {
    saveTargetCache = api("/api/save-target").catch(() => ({ mode: "browser", available: false }));
  }
  return saveTargetCache;
}

function el(tag, attrs = {}, ...children) {
  const node = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (v == null || v === false) continue;
    if (k === "text") node.textContent = v;
    else node.setAttribute(k, v === true ? "" : v);
  }
  node.append(...children.filter((c) => c != null));
  return node;
}

/**
 * Sunucudan gelen alan şemasından (sources/base.py: Field) form alanı oluşturur.
 * Dönen nesne: { wrap, input, key }
 */
function buildField(f, idPrefix, value) {
  const id = `${idPrefix}-${f.key}`;
  let input;
  if (f.type === "select") {
    input = el("select", { id, name: f.key });
    for (const o of f.options) input.append(el("option", { value: o.value, text: o.label }));
    input.value = value ?? f.default ?? "";
  } else {
    const type = { email: "email", secret: "password", number: "number" }[f.type] || "text";
    input = el("input", { id, name: f.key, type, placeholder: f.placeholder || null,
                          autocomplete: f.type === "secret" ? "new-password" : f.type === "email" ? "email" : "off" });
    if (value != null) input.value = value;
  }
  const wrap = el("div", { class: "field" },
    el("label", { for: id, text: f.label }),
    input,
    f.help ? el("p", { class: "field-help", text: f.help }) : null);
  return { wrap, input, key: f.key };
}

/**
 * Kısa bildirim (sağ altta açılır, birkaç saniye sonra kaybolur): hızlı biten işlemlerin
 * tamamlandığını ve arka plan işlerinin bittiğini bildirir. kind: ok | err | warn | info
 */
function toast(kind, text, opts = {}) {
  let stack = document.getElementById("toastStack");
  if (!stack) {
    stack = el("div", { id: "toastStack", class: "toast-stack", role: "status", "aria-live": "polite" });
    document.body.append(stack);
  }
  const icon = { ok: "✓", err: "!", warn: "!", info: "i" }[kind] || "i";
  const close = el("button", { type: "button", class: "toast-x", "aria-label": "Kapat", text: "✕" });
  const box = el("div", { class: `toast toast-${kind}` }, el("span", { class: "toast-icon", "aria-hidden": "true", text: icon }),
    el("div", { class: "toast-body" }, opts.title ? el("b", { text: opts.title }) : null, el("span", { text })), close);
  if (opts.href) {
    box.classList.add("toast-link");
    box.addEventListener("click", (e) => { if (e.target !== close) location.href = opts.href; });
  }
  const remove = () => { box.classList.add("toast-out"); setTimeout(() => box.remove(), 200); };
  close.addEventListener("click", remove);
  stack.append(box);
  while (stack.children.length > 4) stack.firstChild.remove();
  const ms = opts.ms ?? (kind === "err" ? 9000 : 4500);
  let timer = setTimeout(remove, ms);
  box.addEventListener("mouseenter", () => clearTimeout(timer));
  box.addEventListener("mouseleave", () => { timer = setTimeout(remove, 2500); });
  return box;
}

/**
 * Yükleme göstergesi: sayfaları çevrilen, satırları yazılan küçük bir kitap (Kasghar bir literatür
 * uygulaması). Hareket azaltma tercihinde durağan gösterilir.
 */
function bookLoader(text) {
  const lines = (n) => Array.from({ length: n }, () => el("i", {}));
  return el("div", { class: "book-loader", role: "status", "aria-live": "polite" },
    el("div", { class: "book", "aria-hidden": "true" },
      el("div", { class: "book-page left" }, ...lines(5)),
      el("div", { class: "book-page right" }, ...lines(5)),
      el("div", { class: "book-leaf" }), el("div", { class: "book-leaf l2" }), el("div", { class: "book-leaf l3" })),
    el("span", { class: "book-text", text: text || t("Yükleniyor…") }));
}

/** Veritabanına yazma animasyonu: kayıt sayfaları bir veritabanı silindirine akar. */
function dbWriteAnim(text) {
  // Buluttan (kaynak) veritabanına kablo üzerinden akan veri: kesikli akış + kablo boyunca ilerleyen ışık noktaları
  const art = el("div", { class: "db-anim", "aria-hidden": "true" });
  const cable = "M40 24 C 62 24, 64 40, 86 40 S 104 34, 112 34";
  art.innerHTML = `<svg viewBox="0 0 150 60" width="150" height="60">
    <path class="cloud" d="M14 30 a9 9 0 0 1 3-17 a12 12 0 0 1 22-2 a8 8 0 0 1 6 15 a6 6 0 0 1-3 4 z"/>
    <path class="cable" d="${cable}"/><path class="cable-flow" d="${cable}"/>
    <circle class="pulse" r="3.2"><animateMotion dur="2.4s" begin="0s" repeatCount="indefinite" path="${cable}" keyPoints="0;1" keyTimes="0;1" calcMode="linear"/></circle>
    <g class="cyl"><path d="M112 16 v32 a17 6 0 0 0 34 0 v-32"/><ellipse cx="129" cy="16" rx="17" ry="6" class="top"/>
      <path class="ring" d="M112 27 a17 6 0 0 0 34 0 M112 38 a17 6 0 0 0 34 0"/></g>
    <circle class="glow" cx="129" cy="31" r="15"/></svg>`;
  return el("div", { class: "book-loader db-anim-wrap", role: "status", "aria-live": "polite" },
    art, el("span", { class: "book-text", text: text || t("Veritabanına yazılıyor…") }));
}

/** Mükerrer kayıt taraması animasyonu: büyüteç üst üste binen iki kaydın üzerinde gezinir. */
function dupScanAnim(text) {
  return el("div", { class: "book-loader dup-anim-wrap", role: "status", "aria-live": "polite" },
    el("div", { class: "dup-anim", "aria-hidden": "true" },
      el("span", { class: "rec r1" }, el("i"), el("i"), el("i")), el("span", { class: "rec r2" }, el("i"), el("i"), el("i")),
      el("span", { class: "lens" })),
    el("span", { class: "book-text", text: text || t("Mükerrer kayıtlar taranıyor…") }));
}

/** Sayfa açıklaması: başlığın yanındaki "i" düğmesiyle açılır (ekran alanı için varsayılan kapalı). */
(() => {
  const h1 = document.querySelector("main > h1");
  const lead = h1?.nextElementSibling;
  if (!h1 || !lead?.classList.contains("lead")) return;
  const btn = el("button", { type: "button", class: "info-btn", "aria-expanded": "false", "aria-label": "Bu sayfa hakkında", title: "Bu sayfa hakkında", text: "i" });
  h1.append(btn);
  lead.hidden = true;
  lead.classList.add("lead-pop");
  btn.addEventListener("click", () => {
    lead.hidden = !lead.hidden;
    btn.setAttribute("aria-expanded", String(!lead.hidden));
  });
})();

/** Üst çubukta Yardım (kullanım kılavuzu) bağlantısı. */
(() => {
  const tools = document.getElementById("topTools");
  if (!tools || tools.querySelector(".help-link")) return;
  const a = el("a", { href: "/help", class: "help-link", title: "Kullanım kılavuzu", "aria-label": "Kullanım kılavuzu",
    "aria-current": location.pathname === "/help" ? "page" : null, text: "?" });
  tools.prepend(a);
})();

/** Üst çubukta Yapılacaklar düğmesi (yalnızca geliştirme kurulumunda: /api/about > next_version doluysa). */
(() => {
  const tools = document.getElementById("topTools");
  if (!tools || tools.querySelector(".todo-link")) return;
  const btn = el("button", { type: "button", class: "help-link todo-link", title: "Yapılacaklar", "aria-label": "Yapılacaklar",
    "aria-haspopup": "dialog", text: "☑", hidden: true });
  tools.prepend(btn);
  api("/api/about").then((x) => { btn.hidden = !x.next_version?.length; }).catch(() => {});
  let dialog = null;
  btn.addEventListener("click", async () => {
    if (!dialog) {
      dialog = el("dialog", { class: "about todo-dialog", "aria-labelledby": "todoTitle" });
      dialog.addEventListener("click", (e) => { if (e.target === dialog) dialog.close(); });
      document.body.append(dialog);
    }
    dialog.replaceChildren(el("p", { class: "placeholder", text: "Yükleniyor…" }));
    dialog.showModal();
    let info;
    try { info = await api("/api/about"); }
    catch (err) { dialog.replaceChildren(el("p", { class: "msg err", text: `Bilgiler yüklenemedi: ${err.message}` })); return; }
    const close = el("button", { type: "button", class: "ghost small about-close", "aria-label": "Kapat", text: "✕" });
    close.addEventListener("click", () => dialog.close());
    dialog.replaceChildren(
      el("header", { class: "about-head" },
        el("span", { class: "brand-mark", "aria-hidden": "true", text: "☑" }),
        el("div", {}, el("h2", { id: "todoTitle", text: "Yapılacaklar" }),
          el("span", { class: "version-pill", text: `Sürüm ${info.version}` })),
        close),
      el("div", { class: "about-body" },
        el("section", { class: "next-version" },
          el("p", { class: "hint", text: "Bir sonraki sürümlerde eklenecek özellikler: sonraya bırakılmasına karar verilen istekler." }),
          ...info.next_version_groups.map((g) => {
            const items = info.next_version.filter((n) => n.group === g.id);
            return items.length ? el("div", { class: "nv-group" },
              g.title ? el("h4", { text: g.title }) : null,
              el("ol", {}, ...items.map((n) =>
                el("li", { class: n.status === "done" ? "done" : null },
                  el("b", {}, n.title, n.status === "done" ? el("span", { class: "soon", text: "tamamlandı · onay bekliyor" }) : null),
                  el("span", { text: n.detail }),
                  n.steps?.length ? el("ul", { class: "nv-steps" }, ...n.steps.map((x) => el("li", { text: x }))) : null)))) : null;
          }))));
    close.focus();
  });
})();

/** Dar ekran (telefon): üst menü etiketli bir açılır menüye (☰) dönüşür. */
(() => {
  const top = document.querySelector(".topbar"), nav = document.querySelector(".tb-nav");
  if (!top || !nav) return;
  const cur = nav.querySelector('[aria-current="page"]');
  const btn = el("button", { type: "button", class: "tb-menu", "aria-expanded": "false", "aria-controls": "tbNav", "aria-label": "Menü" },
    el("span", { class: "tb-menu-icon", "aria-hidden": "true", text: "☰" }), el("span", { text: cur?.querySelector(".tb-label")?.textContent || "Menü" }));
  nav.id = "tbNav";
  nav.before(btn);
  const set = (open) => { top.classList.toggle("menu-open", open); btn.setAttribute("aria-expanded", String(open)); };
  btn.addEventListener("click", () => set(!top.classList.contains("menu-open")));
  document.addEventListener("click", (e) => { if (!top.contains(e.target)) set(false); });
  document.addEventListener("keydown", (e) => { if (e.key === "Escape") set(false); });
})();

// --- Arka plan işleri: logo işareti (her sayfada birkaç saniyede bir yoklanır) ---
const BG = (() => {
  const state = { last: [], listeners: [] };
  const seen = new Set(), told = new Set();   // bu sayfada süren görülen / bildirilen işler
  const brand = document.querySelector(".topbar .brand");
  const dot = brand ? el("span", { class: "brand-busy", hidden: true, "aria-hidden": "true" }) : null;
  if (dot) brand.append(dot);
  async function poll() {
    try {
      const r = await api("/api/jobs/active");
      state.last = r.background || [];
      // Bu sayfa açıkken süren bir iş bittiyse bildir
      for (const f of r.finished || []) {
        if (!seen.has(f.id) || told.has(f.id)) continue;
        told.add(f.id);
        const kind = f.state === "done" ? "ok" : f.state === "cancelled" ? "warn" : "err";
        const what = { done: "tamamlandı", cancelled: "durduruldu", error: "hata ile bitti", interrupted: "kesildi" }[f.state] || f.state;
        toast(kind, `${t(f.label)} ${t(what)}.` + (f.summary ? ` ${t(f.summary)}` : ""),
              { title: t("Arka plan işi"), href: f.link || null });
        window.dispatchEvent(new CustomEvent("kasghar:bg-finished", { detail: f }));
      }
      state.last.forEach((j) => seen.add(j.id));
    } catch { state.last = []; }
    maintStrip(state.last.find((j) => j.maintenance));
    if (dot) {
      dot.hidden = !state.last.length;
      brand.title = state.last.length ? t(`Kasghar hakkında · arka planda ${state.last.length} işlem sürüyor`) : t("Kasghar hakkında");
    }
    state.listeners.forEach((fn) => fn(state.last));
    setTimeout(poll, state.last.length ? 2000 : 6000);
  }
  // Açılış bakımı (ör. kayıtların yeniden üretimi) sürerken her sayfada üst çubuğun altında ilerleme şeridi
  let strip = null;
  function maintStrip(j) {
    if (!j) { strip?.remove(); strip = null; return; }
    if (!strip) {
      strip = el("div", { class: "maint-strip", role: "status" });
      (document.querySelector(".topbar") || document.body.firstElementChild)?.after(strip);
    }
    const pct = j.total ? Math.min(100, (j.done / j.total) * 100) : 0;
    strip.replaceChildren(
      el("span", { class: "maint-text", text: `${t(j.label)}${j.detail ? " (" + t(j.detail) + ")" : ""}: ${nf.format(j.done)} / ${nf.format(j.total)} (%${pct.toFixed(1)}) · ${progressTimes({ ...j, elapsed: null })}` }),
      el("div", { class: "bar" }, el("div", { style: `width:${pct.toFixed(1)}%` })),
      el("span", { class: "maint-note", text: t("Bu sürede listeler ve sayımlar yavaş olabilir; uygulamayı kapatsanız da kaldığı yerden sürer.") }));
  }
  if (!document.documentElement.classList.contains("embed")) setTimeout(poll, 300);   // gömülü sayfada üst sayfa yoklar
  state.quiet = (id) => told.add(id);  // sonucunu sayfanın kendisi bildiren işler
  return state;
})();

// --- Hakkında penceresi: sol üstteki Kasghar düğmesi ---
(() => {
  const btn = document.querySelector(".brand");
  if (!btn) return;
  let dialog = null;

  async function open() {
    if (!dialog) {
      dialog = el("dialog", { class: "about", "aria-labelledby": "aboutTitle" });
      dialog.addEventListener("click", (e) => { if (e.target === dialog) dialog.close(); });  // dışına tıklayınca kapan
      document.body.append(dialog);
    }
    dialog.replaceChildren(el("p", { class: "placeholder", text: "Yükleniyor…" }));
    dialog.showModal();
    let info;
    try {
      info = await api("/api/about");   // arama kaynakları Hakkında'dan kaldırıldı (Literatür taraması sayfasında)
    } catch (err) {
      dialog.replaceChildren(el("p", { class: "msg err", text: `Bilgiler yüklenemedi: ${err.message}` }));
      return;
    }
    const close = el("button", { type: "button", class: "ghost small about-close", "aria-label": "Kapat", text: "✕" });
    close.addEventListener("click", () => dialog.close());
    const section = (title, ...children) => el("section", {}, el("h3", { text: title }), ...children);
    const list = (items) => el("ul", {}, ...items.map((t) => el("li", { text: t })));

    dialog.replaceChildren(
      el("header", { class: "about-head" },
        el("span", { class: "brand-mark", "aria-hidden": "true", text: "K" }),
        el("div", {},
          el("h2", { id: "aboutTitle", text: info.name }),
          el("span", { class: "version-pill", text: `Sürüm ${info.version}` })),
        close),
      el("div", { class: "about-body" },
        el("p", { class: "about-lead", text: info.summary }),
        info.citation ? citationBox(info.citation) : null,
        el("p", {}, el("a", { href: "/help", text: "Kullanım kılavuzu →" })),
        list(info.details),
        section("Lisans",
          el("p", {}, el("b", { translate: "no", text: info.copyright }), " · ",
            el("a", { href: info.license_url, target: "_blank", rel: "noopener", translate: "no", text: info.license_name }), " · ",
            el("a", { href: "/LICENSE.txt", target: "_blank", rel: "noopener", text: t("Lisans metni") })),
          el("p", { text: info.license }),
          el("p", { class: "hint", text: info.license_notice }),
          el("p", { text: info.credits }),
          info.citation_terms ? el("p", { class: "cite-terms", text: info.citation_terms }) : null,
          el("table", { class: "about-table" },
            el("thead", {}, el("tr", {}, el("th", { text: "Bileşen" }), el("th", { text: "Lisans" }))),
            el("tbody", {}, ...info.components.map(([n, l]) => el("tr", {}, el("td", { text: n }), el("td", { text: l })))))),
        legendSection(),
        section("Veri kaynaklarının kullanım koşulları", list(info.data_terms)),
        el("section", { class: "bg-jobs" }, el("h3", { text: "Arka planda süren işlemler" }), bgList)));
    close.focus();
    renderBackground(BG.last);
  }

  function citationBox(text) {
    const copy = el("button", { type: "button", class: "ghost small", text: "Kopyala" });
    copy.addEventListener("click", async () => {
      try { await navigator.clipboard.writeText(text); copy.textContent = t("Kopyalandı"); } catch {}
    });
    return el("section", { class: "about-cite" },
      el("h3", { text: "Atıf" }),
      el("p", { class: "hint", text: "Kasghar'ı akademik bir çalışmada kullandıysanız lütfen şu şekilde atıf verin:" }),
      el("div", { class: "cite-row" }, el("code", { translate: "no", text }), copy));
  }

  // Kayıt listesindeki renklerin ve etiketlerin anlamı
  function legendSection() {
    const tag = (cls, text) => el("span", { class: `mini-tag ${cls}`, text });
    const row = (sample, label) => el("li", {}, el("span", { class: "lg-sample" }, sample), el("span", { text: t(label) }));
    const swatch = (cls) => el("span", { class: `lg-row ${cls}` });
    return el("section", { class: "legend" },
      el("h3", { text: "Kayıt listesindeki renkler" }),
      el("ul", { class: "legend-list" },
        row(swatch("has-ft"), "Yeşil zemin ve sol çizgi: tam metni olan kayıt"),
        row(swatch("is-retracted"), "Kırmızı zemin ve sol çizgi: geri çekilmiş yayın"),
        row(tag("rel-retracted", "Retracted"), "Geri çekilmiş yayın"),
        row(tag("rel-corrected", "Corrected"), "Düzeltme (erratum) veya endişe bildirimi var"),
        row(tag("rel-published", "Published version"), "Ön baskının yayımlanmış sürümü var"),
        row(tag("rel-has-preprint", "Has preprint"), "Yayımlanmış eserin ön baskı sürümü var (eser ön baskı değildir)"),
        row(tag("ft", "Full text"), "Tam metin dosyası var"),
        row(el("span", {}, tag("src src-crossref", "Crossref"), tag("src src-pubmed", "PubMed"), tag("src src-openalex", "OpenAlex"),
                         tag("src src-europepmc", "Europe PMC"), tag("src src-import", "İçe aktarma")), "Kaynak (çerçeve rengi kaynağa göre)"),
        row(tag("src merged", "⧉ Crossref + PubMed"), "Birden çok kaynaktan birleştirilmiş eser"),
        row(el("span", {}, tag("t-review", "Review"), tag("t-study", "Clinical trial"), tag("t-preprint", "Preprint"),
                         tag("t-notice", "Erratum"), tag("t-book", "Book"), tag("", "Journal article")),
            "Yayın türü: derleme · klinik/gözlemsel çalışma · ön baskı · düzeltme/geri çekme/yorum · kitap/bildiri · diğer"),
        row(tag("lang", "EN"), "Yayın dili")));
  }

  // Hakkında penceresindeki arka plan işleri listesi (BG her güncellendiğinde yenilenir)
  const bgList = el("div", { class: "bg-list" });
  function renderBackground(list) {
    if (!dialog?.open) return;
    if (!list?.length) {
      bgList.replaceChildren(el("p", { class: "hint", text: "Şu an arka planda süren işlem yok." }));
      return;
    }
    bgList.replaceChildren(...list.map(function item(j, _i, _a, child = false) {
      const pct = j.total ? Math.min(100, (j.done / j.total) * 100) : 0;
      const title = j.label ? t(j.label) + (j.detail ? ` · ${j.detail}` : "") + (j.stage ? ` · ${t(j.stage)}` : "")
        : j.kind === "fulltext" ? t("Açık erişim tam metinleri") : j.kind === "enrich" ? t("Eksik metadata ve özet tamamlama")
        : child ? j.source
        : t(j.kind === "search_db" ? `${j.source}: “${j.keywords}” → veritabanı` : `${j.source}: “${j.keywords}” → .bib dosyası`);
      if (child) {  // literatür taramasının kaynak araması: çerçeve içinde küçük alt satır
        return el("div", { class: "bg-sub" },
          el("div", { class: "bg-job-head" }, el("b", { text: title }),
            el("span", { text: `${nf.format(j.done)} / ${nf.format(j.total)} · ${progressTimes({ ...j, elapsed: null })}` })),
          el("div", { class: "bar" }, el("div", { style: `width:${pct.toFixed(1)}%` })));
      }
      // Tam metin ve metadata işlerinin ilerleme penceresi yalnızca buradan (çubuğa tıklayınca) açılır;
      // taramalar ve içe aktarmalar ilgili sayfaya götürür
      const openable = j.kind in JOB_KINDS || !!j.link;
      const box = el(openable ? "button" : "div", { class: "bg-job" + (openable ? " openable" : ""),
                                                    type: openable ? "button" : null,
                                                    title: openable ? t("Ayrıntılı ilerleme penceresini aç") : null },
        el("div", { class: "bg-job-head" }, el("b", { text: title }),
          el("span", { text: `${nf.format(j.done)} / ${nf.format(j.total)} (%${Math.round(pct)})` })),
        el("div", { class: "bar" }, el("div", { style: `width:${pct.toFixed(1)}%` })),
        el("p", { class: "hint", text: progressTimes(j) }),
        j.children?.length ? el("div", { class: "bg-subs" }, ...j.children.map((c) => item(c, 0, null, true))) : null);
      if (openable && !(j.kind in JOB_KINDS)) box.addEventListener("click", () => {
        if (location.pathname !== j.link) location.href = j.link; else dialog.close();
      });
      else if (openable) box.addEventListener("click", async () => {
        let snap;
        try { snap = await api(`${JOB_KINDS[j.kind].base}/${j.id}`); } catch { return; }
        dialog.close();
        openFetchDialog(snap, (job) => window.dispatchEvent(new CustomEvent("kasghar:job-done", { detail: job })), j.kind);
      });
      return box;
    }));
  }
  BG.listeners.push(renderBackground);

  btn.addEventListener("click", (e) => { e.preventDefault(); open(); });
})();

// --- Onay penceresi (silme gibi geri alınamayan işlemler) ---
/** confirmDialog({title, message, confirmText, danger}) -> Promise<boolean> */
// Kural (4.0.3): yapay zekânın verdiği karar / öneri / metin gösterilen her yerde bu not bulunur.
function aiCheckNote(text) {
  return el("p", { class: "msg warn ai-check", role: "note", text: t(text || "Yapay zekâ kararları hatalı olabilir: uygulamadan önce kontrol edin. Uyguladığınız karar sizin kararınız olarak kaydedilir.") });
}

function confirmDialog({ title, message, confirmText = "Evet, devam et", danger = false, extra = null }) {
  return new Promise((resolve) => {
    const dlg = el("dialog", { class: `confirm-dialog${danger ? " danger" : ""}`, "aria-labelledby": "cdTitle" });
    const ok = el("button", { type: "button", class: danger ? "danger" : "", text: confirmText });
    const no = el("button", { type: "button", class: "secondary", text: "Vazgeç" });
    const done = (v) => { dlg.close(); dlg.remove(); resolve(v); };
    ok.addEventListener("click", () => done(true));
    no.addEventListener("click", () => done(false));
    dlg.addEventListener("cancel", (e) => { e.preventDefault(); done(false); });
    dlg.append(...[
      el("h3", { id: "cdTitle" }, danger ? el("span", { class: "danger-icon", "aria-hidden": "true", text: "!" }) : null, title),
      el("p", { text: message }),
      extra ? el("div", { class: "cd-extra" }, extra) : null,
      el("div", { class: "actions" }, no, ok)].filter(Boolean));  // null düğümü "null" yazısı olur
    document.body.append(dlg);
    dlg.showModal();
    no.focus();  // varsayılan güvenli seçenek
  });
}

// 3.1.4 Menüsüz araç sayfaları (Mükerrer kayıtlar, İlişkiler, Dil tespiti; eski Ön işlem menüsünün sekmeleri):
// Kütüphane'den açıldıysa Kütüphane > İşlemler > Araçlar'a, araştırmadan açıldıysa (?research_id=) adımına dönüş
function toolBackLink(step) {
  const rid = Number(new URLSearchParams(location.search).get("research_id")) || null;
  const h1 = document.querySelector("main > h1");
  if (!h1) return rid;
  const a = rid ? el("a", { href: `/research?p=${rid}&step=${step}`, text: t("← Araştırmaya dön") })
    : el("a", { href: "/library", text: t("← Kütüphane") });
  h1.before(el("p", { class: "hint tool-back" }, a, rid ? "" : " · " + t("Bu sayfa Kütüphane > İşlemler > Araçlar'dan ve araştırma adımlarından açılır.")));
  return rid;
}

// 3.1.4 Süren işin ilerleme çubuğu: yüzde, geçen ve tahmini kalan süre (iş anlık görüntüsü: done, total, elapsed, eta)
function durText(sec) {
  if (sec == null || !isFinite(sec)) return "";
  sec = Math.max(0, Math.round(sec));
  if (sec < 60) return t(`${sec} sn`);
  const h = Math.floor(sec / 3600), m = Math.floor((sec % 3600) / 60);
  return h ? t(`${nf.format(h)} sa ${m} dk`) : t(`${m} dk`);
}
// 4.1.3 Bütün işlerde tek yazım: "geçen 2 dk · kalan ~5 dk" (kalan süre sunucuda common.EtaMeter ile hesaplanır)
function progressTimes(job) {
  const pct = job?.total ? Math.min(100, ((job.done || 0) / job.total) * 100) : null;
  const running = !job?.state || job.state === "running";
  return [job?.elapsed != null ? t(`geçen ${durText(job.elapsed)}`) : null,
    !running ? null : job?.eta != null ? t(`kalan ~${durText(job.eta)}`) : pct == null || pct < 100 ? t("kalan süre hesaplanıyor") : null]
    .filter(Boolean).join(" · ");
}
// 4.1.3 Bütün işlerde aynı ilerleme yapısı: üst satır (etiket · sayaç · not, sağda yüzde), çubuk, alt satır (süreler).
// Kapsayıcının tam genişliğini alır (esnek satırda da: .job-prog flex-basis 100%).
function jobProgress(job, { label = null, note = null } = {}) {
  const total = job?.total || 0, done = job?.done || 0;
  const pct = total ? Math.min(100, (done / total) * 100) : null;
  const head = [label ? t(label) : null, total ? `${nf.format(done)} / ${nf.format(total)}` : null, note].filter(Boolean).join(" · ");
  const times = progressTimes(job);
  return el("div", { class: "job-prog" },
    head || pct != null ? el("div", { class: "job-prog-head" }, el("span", { text: head }),
      pct == null ? null : el("b", { text: `%${pct < 10 && pct > 0 ? pct.toFixed(1) : Math.floor(pct)}` })) : null,
    el("div", { class: "bar" + (pct == null ? " indeterminate" : ""), role: "progressbar", "aria-valuemin": "0", "aria-valuemax": "100",
                "aria-valuenow": pct == null ? null : String(Math.floor(pct)) }, el("div", { style: `width:${pct == null ? 100 : pct}%` })),
    times ? el("span", { class: "hint job-prog-meta", text: times }) : null);
}

// --- Açık erişim tam metin indirme: ilerleme penceresi ---
const fmtClock = (s) => {
  if (s == null || !isFinite(s)) return "--:--";
  s = Math.max(0, Math.round(s));
  const h = Math.floor(s / 3600), m = Math.floor((s % 3600) / 60), sec = s % 60;
  const pad = (n) => String(n).padStart(2, "0");
  return h ? `${h}:${pad(m)}:${pad(sec)}` : `${pad(m)}:${pad(sec)}`;
};

/**
 * Tam metin işini (POST /api/fulltext/fetch yanıtı veya etkin iş) pencerede izler.
 * Pencere kapatılırsa iş arka planda sürer. İş bitince onDone(job) çağrılır.
 */
const JOB_KINDS = {
  fulltext: { base: "/api/fulltext/fetch", title: "Açık erişim tam metinleri",
              doneText: (j) => `${nf.format(j.added)} eserin tam metni eklendi; ${nf.format(j.counts.none)} eser için açık erişim tam metni bulunamadı.`,
              addedLabel: (n) => `${nf.format(n)} tam metin eklendi` },
  enrich: { base: "/api/enrich", title: "Eksik metadata ve özet tamamlama",
            doneText: (j) => `${nf.format(j.added)} yeni kaynak kaydı eklendi ve eserlerine bağlandı; ${nf.format(j.counts.none)} eser için başka kaynakta kayıt bulunamadı.`,
            addedLabel: (n) => `${nf.format(n)} kaynak kaydı eklendi` },
};

async function openFetchDialog(job, onDone, kind = "fulltext") {
  const K = JOB_KINDS[kind];
  const dlg = el("dialog", { class: "progress-dialog", "aria-labelledby": "fdTitle" });
  const bar = el("div", {});
  const head = el("p", { class: "pd-count" });
  const current = el("p", { class: "pd-current" });
  const times = el("p", { class: "pd-times" });
  const counts = el("ul", { class: "pd-counts" });
  const result = el("div", { class: "msg", hidden: true });
  const stop = el("button", { type: "button", class: "secondary", text: "Durdur" });
  const bg = el("button", { type: "button", class: "secondary", text: "Arka planda sürdür" });
  const close = el("button", { type: "button", text: "Kapat", hidden: true });
  dlg.append(
    el("h3", { id: "fdTitle", text: K.title }),
    el("div", { class: "bar", role: "progressbar", "aria-valuemin": "0", "aria-valuemax": "100" }, bar),
    head, current, times, counts, result,
    el("div", { class: "actions" }, stop, bg, close));
  document.body.append(dlg);
  dlg.showModal();
  let open = true;
  const shut = () => { if (open) { open = false; dlg.close(); dlg.remove(); } };
  bg.addEventListener("click", shut);
  close.addEventListener("click", shut);
  dlg.addEventListener("cancel", shut);
  stop.addEventListener("click", async () => {
    stop.disabled = true;
    try { await api(`${K.base}/${job.id}/cancel`, {}); } catch {}
  });

  const render = (j) => {
    const pct = j.total ? Math.min(100, (j.done / j.total) * 100) : 0;
    bar.style.width = `${pct}%`;
    bar.parentElement.setAttribute("aria-valuenow", String(Math.round(pct)));
    head.textContent = t(`${nf.format(j.done)} / ${nf.format(j.total)} eser işlendi (%${Math.round(pct)})`) + " · " + t(K.addedLabel(j.added));
    current.textContent = j.current ? `${t("Şu an:")} ${j.current}` : "";
    current.hidden = !j.current;
    times.textContent = progressTimes(j);
    const rows = Object.entries(j.labels).map(([k, label]) => [label, j.counts[k] || 0])
      .concat([[t("Bulunamadı"), j.counts.none], [t("Geçici olarak yanıt yok"), j.counts.busy], [t("Hata"), j.counts.error]]);
    counts.replaceChildren(...rows.filter(([, n]) => n).map(([label, n]) =>
      el("li", {}, el("span", { text: label }), el("b", { text: nf.format(n) }))));
  };

  render(job);
  while (job.state === "running") {
    await new Promise((r) => setTimeout(r, 1000));
    try { job = await api(`${K.base}/${job.id}`); } catch { break; }
    if (open) render(job);
  }
  const c = job.counts;
  const added = job.added ?? 0;
  const parts = [t(K.doneText(job))];
  if (c.busy) parts.push(t(`${nf.format(c.busy)} eser için kaynak geçici olarak yanıt vermedi; biraz sonra tekrar deneyin.`));
  if (job.state === "cancelled") parts.push(t("İşlem durduruldu."));
  if (job.errors?.length) parts.push(job.errors.map(t).join(" "));
  if (open) {
    render(job);
    result.className = `msg ${added ? "ok" : "warn"}`;
    result.textContent = parts.join(" ");
    result.hidden = false;
    stop.hidden = bg.hidden = true;
    close.hidden = false;
    close.focus();
  }
  onDone?.(job, parts.join(" "));
}

// --- Tarama düğmesi + satır içi ilerleme çubuğu (Mükerrer kayıtlar, İlişkiler) ---
/** scanWidget({kind, url, button, describe(last), onDone}) -> {node, setLast(last)} */
function scanWidget({ kind, url, button, describe, onDone, body, alt }) {
  // alt (4.5.4): ikinci düğme { button, body, show(last) } — aynı uca başka kapsamla (ör. artımlı mükerrer tarama)
  const btn = el("button", { type: "button", class: "secondary small", text: button });
  const altBtn = alt ? el("button", { type: "button", class: "ghost small", text: alt.button, hidden: true }) : null;
  const stop = el("button", { type: "button", class: "ghost small", text: "Durdur", hidden: true });
  const barBox = el("div", { class: "scan-prog", hidden: true });   // 4.1.3 ortak ilerleme yapısı (jobProgress)
  const status = el("p", { class: "hint scan-status" });
  const info = el("p", { class: "hint scan-last" });
  let job = null;
  const render = (j) => {
    barBox.replaceChildren(jobProgress(j, { label: j.stage }));
    status.textContent = "";
  };
  async function follow(j) {
    job = j;
    btn.disabled = true; if (altBtn) altBtn.disabled = true; stop.hidden = false; barBox.hidden = false;
    info.hidden = true;  // tarama sürerken önceki taramanın bilgisi ("Henüz tarama yapılmadı" / "Son tarama") gösterilmez
    while (job.state === "running") {
      render(job);
      await new Promise((r) => setTimeout(r, 800));
      try { job = await api(`/api/scans/${job.id}`); } catch { break; }
    }
    btn.disabled = false; if (altBtn) altBtn.disabled = false; stop.hidden = true; stop.disabled = false; barBox.hidden = true; info.hidden = false;
    status.textContent = job.state === "done" ? t(`Tarama tamamlandı (${fmtClock(job.elapsed)}).`)
      : job.state === "cancelled" ? t("Tarama durduruldu; önceki sonuçlar korunuyor.") : `${t("Tarama hatası:")} ${job.error || ""}`;
    onDone?.(job);
  }
  btn.addEventListener("click", async () => {
    try { follow(await api(url, typeof body === "function" ? body() : (body || {}))); } catch (err) { status.textContent = err.message; }
  });
  altBtn?.addEventListener("click", async () => {
    try { follow(await api(url, typeof alt.body === "function" ? alt.body() : (alt.body || {}))); } catch (err) { status.textContent = err.message; }
  });
  stop.addEventListener("click", async () => {
    stop.disabled = true;
    try { await api(`/api/scans/${job.id}/cancel`, {}); } catch {}
  });
  api("/api/scans/active").then((a) => a[kind] && follow(a[kind])).catch(() => {});
  const node = el("div", { class: "scan-box" }, el("div", { class: "scan-row" }, btn, altBtn, stop, info), barBox, status);
  return { node, setLast: (last) => { info.textContent = describe(last); if (altBtn) altBtn.hidden = !alt.show?.(last); } };
}

/**
 * Arka plan görevini (/api/scans/{id}) izler: verilen kutuda ilerleme çubuğu, aşama, sayaç ve
 * Durdur düğmesi gösterir; görev bitince son durumu döndürür. Görev Hakkında penceresindeki arka
 * plan işleri listesinde de görünür.
 */
async function followTaskBox(job, box) {
  BG.quiet(job.id);
  const prog = el("div", { class: "task-prog" });
  const stop = el("button", { type: "button", class: "ghost small", text: "Durdur" });
  stop.addEventListener("click", async () => { stop.disabled = true; try { await api(`/api/scans/${job.id}/cancel`, {}); } catch {} });
  box.hidden = false;
  box.className = "msg task-progress";
  box.replaceChildren(el("div", { class: "task-row" }, prog, stop));
  while (job.state === "running") {   // 4.1.3 ortak ilerleme yapısı
    prog.replaceChildren(jobProgress(job, { label: `${t(job.label)} · ${t(job.stage)}` }));
    await new Promise((r) => setTimeout(r, 700));
    try { job = await api(`/api/scans/${job.id}`); } catch { break; }
  }
  box.hidden = true;
  box.replaceChildren();
  return job;
}

// --- Üst menü: Alt/⌥ + 1…6 kısayolları (ipucunda gösterilir) ---
(() => {
  const nav = document.querySelector(".tb-nav");
  if (!nav) return;
  const mac = /Mac|iPhone|iPad/.test(navigator.platform);
  for (const a of nav.querySelectorAll("a[data-key]")) a.title = `${t(a.title)} (${mac ? "⌥" : "Alt+"}${a.dataset.key})`;
  nav.querySelector('[aria-current="page"]')?.scrollIntoView({ block: "nearest", inline: "nearest" });
  document.addEventListener("keydown", (e) => {
    if (!e.altKey || e.ctrlKey || e.metaKey) return;
    const n = /^Digit([1-9])$/.exec(e.code)?.[1];
    const a = n && nav.querySelector(`a[data-key="${n}"]`);
    if (a) { e.preventDefault(); location.href = a.getAttribute("href"); }
  });
})();
