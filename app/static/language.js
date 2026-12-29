// Dil tespiti (araştırmanın Dil tespiti adımından açılır; ?research_id= yalnızca o araştırma). 4.2.1 sekmeler: Tarama (özet,
// hızlı modeller, yapay zekâ, desteklenmeyen dil) ve sonuçlar: Taranan eserler, Dahil edilenler, Dışlananlar. Sonuç
// sekmelerinde satırlar eser başına; sütunlar kaynağın bildirdiği dil, fastText, MillID, Lingua ve dil kararının en çok üç
// yapay zekâ modeli (api_languages.py).
// 4.4.9 uzlaşıya dayalı karar: her eserde araçların güven eşiğini geçen oylarından öneri dili ve uzlaşı düzeyi (güçlü,
// çoğunluk, tek araç, çelişkili, güvenli sonuç yok); düzey kartları ve dil çipleriyle süzme, "Öneri dilini kaydet" (seçim
// yoksa süzgece uyan bütün eserler; önce önizleme), satırda tek tıkla kayıt, Karar geçmişi sekmesi (eserleri göster,
// geri al). Koşullu süzgeç ve düz metinden süzgeç "Gelişmiş süzgeç"te. 4.4.10 sonuç görünümü ortak bileşende
// (lang-decide.js; araştırmanın m. adımı da kullanır); burada sekmeler, tarama ve karar geçmişi.
(() => {
  const { langName, langList, LISTS } = langDecide.util;
  const TABS = [["scan", "Tarama"], ["scanned", "Taranan eserler"], ["included", "Dahil edilenler"], ["excluded", "Dışlananlar"],
                ["history", "Karar geçmişi"]];
  const TAB_HELP = {
    scanned: "MillID, Lingua ya da bir yapay zekâ modeliyle taranmış eserler. Uzlaşı düzeyine ve öneri diline göre süzün; geçerli dili satırda tek tıkla ya da “Öneri dilini kaydet” ile toplu kaydedin.",
    included: "Taranmış eserlerden dahil olanlar: araştırmada havuzda kalanlar, kütüphanede geçerli dili desteklenen (İngilizce) eserler.",
    excluded: "Dil kararıyla dışlananlar (taranmış olsun olmasın): araştırmada bu sayfada geçerli dili İngilizce dışında kaydedilip havuzdan çıkanlar (h. Ön elemede dil ölçütüyle çıkanlar orada), kütüphanede geçerli dili desteklenmeyen ya da desteklenmeyen dil olarak işaretli eserler. Geçerli dili İngilizce kaydedilen eser Dahil edilenler'e geçer.",
  };
  const ls = { tab: null, scanKind: "pending", unscanned: false, counts: null, batch: null, batchMeta: null };
  let judge = null;   // yapay zekâ taraması (ai-judge.js; yalnızca çalıştırma, sonuçlar sekmelerde)
  let excl = null;    // desteklenmeyen dil (yalnızca İngilizce)
  const researchScope = toolBackLink("language");   // başlığın üstüne "← Araştırmaya dön" de koyar
  const setOf = () => (ls.batch || (ls.tab === "scanned" && ls.unscanned) ? null : ls.tab);
  // sonuç sekmelerinin görünümü (lang-decide.js)
  const dec = langDecide({
    researchId: researchScope,
    lists: LISTS.map(([k]) => k).filter((k) => k !== "nosrc"),
    scope: () => ({ set: setOf(), batch: ls.batch,
                    label: ls.batch ? t("karar geçmişindeki işlemin eserleri") : t(TABS.find(([k]) => k === ls.tab)?.[1] || "") }),
    // dağılım (düzey kartları) bütün kütüphanenin taranmamış eserlerinde hesaplanmaz (milyonlarca eser)
    heavy: () => !setOf() && !ls.batch && !researchScope && dec.state.kind === "all",
    advExtra: () => {
      if (ls.tab !== "scanned" || ls.batch) return [];
      const un = el("input", { type: "checkbox", checked: ls.unscanned });
      un.addEventListener("change", () => { ls.unscanned = un.checked; dec.state.page = 1; dec.state.checked.clear(); dec.load(); });
      return [el("label", { class: "chk", "data-on": ls.unscanned ? "1" : "0", title: t("Kayıt grubundaki bütün eserler (yalnızca fastText ve kaynağın dili olanlar dahil)") }, un, " " + t("Taranmamışları da göster"))];
    },
    onDecided: () => loadCounts(),
  });

  async function loadCounts() {
    try { ls.counts = await api("/api/languages/tabs", { research_id: researchScope }); } catch { ls.counts = ls.counts || {}; }
    drawTabs();
  }
  function drawTabs() {
    $("ptTabs").replaceChildren(...TABS.map(([k, label]) => {
      const n = !["scan", "history"].includes(k) && ls.counts ? ls.counts[k] : null;
      const b = el("button", { type: "button", role: "tab", "aria-selected": String(k === ls.tab), "aria-pressed": String(k === ls.tab),
        text: t(label) + (n != null ? ` (${nf.format(n)})` : "") });
      b.addEventListener("click", () => { if (k === ls.tab && !ls.batch) return; openTab(k); });
      return b;
    }));
  }
  // taranan eserlerde varsayılan: kararı verilmemiş eserler (amaç karar vermek); sonuç sekmelerinde hepsi
  function openTab(k, patch = null) {
    ls.tab = k; ls.batch = null;
    dec.reset(patch || { cons: { decided: k === "scanned" ? false : null } });
    drawTabs(); drawPane();
  }
  async function renderLanguage() {
    judge ||= aiJudge("lang", { researchId: researchScope, onApplied: () => loadCounts() });
    // desteklenmeyen dil kartının "Listede gör" / "Kayıtları gör"ü: o kayıt grubu, taranmış olsun olmasın
    excl ||= langExclusions({ researchId: researchScope, onApplied: () => { loadCounts(); if (!["scan", "history"].includes(ls.tab)) dec.load(); }, onShowList: (kind) => {
      ls.unscanned = true; openTab("scanned", { kind, cons: { decided: null } });
    } });
    $("ptBody").replaceChildren(el("div", { class: "seg pt-tabs", role: "tablist", id: "ptTabs", "aria-label": t("Sekmeler") }),
      el("div", { id: "ptPane" }));
    await loadCounts();
    if (!ls.tab) openTab(location.hash === "#history" ? "history" : ls.counts?.scanned ? "scanned" : "scan");
  }
  function drawPane() {
    if (ls.tab === "scan") return drawScan();
    if (ls.tab === "history") return drawHistory();
    dec.mount($("ptPane"), [ls.batch ? batchBanner() : el("p", { class: "hint", text: t(TAB_HELP[ls.tab]) })]);
  }
  function batchBanner() {
    const close = el("button", { type: "button", class: "link small", text: t("Kapat ve sekmeye dön") });
    close.addEventListener("click", () => openTab("history"));
    const b = ls.batchMeta;
    return el("p", { class: "msg info" }, el("b", { text: t("Karar geçmişi") + ": " }),
      t(`${b ? new Date(b.at).toLocaleString(LANG) + " · " + batchWhat(b) : ""} işlemiyle dili kaydedilen ve hâlâ öyle olan eserler.`), " ", close);
  }
  // karar geçmişindeki işlemin adı
  const batchWhat = (b) => (b.source === "consensus" ? t("Öneri dili (uzlaşı)") : b.source === "code" ? (b.code ? `${t("Dil")}: ${langName(b.code)}` : t("Dil kodu"))
    : b.source === "reset" ? t("Otomatik sonuca dönüş") : t(`${b.label} sonucu`));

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

  // --- hızlı modellerle tarama (MillID, Lingua): seçilen kayıt grubundaki eserler ---
  async function drawVotes() {
    const box = $("ptVotes");
    if (!box) return;
    const pick = el("select", { "aria-label": t("Taranacak eserler") }, ...LISTS.filter(([k]) => !["excluded", "nosrc"].includes(k))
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

  // --- karar geçmişi: toplu ve tek eser kararları; eserleri göster, geri al ---
  async function drawHistory() {
    const pane = $("ptPane");
    pane.replaceChildren(el("p", { class: "hint", text: t("Yükleniyor…") }));
    let h;
    try { h = await api(`/api/languages/decide/batches${researchScope ? `?research_id=${researchScope}` : ""}`); }
    catch (err) { return pane.replaceChildren(el("p", { class: "msg err", text: err.message })); }
    if (ls.tab !== "history") return;
    const manualN = Object.values(h.manual || {}).reduce((a, b) => a + b, 0);
    const showManual = el("button", { type: "button", class: "link small", text: t("Listede gör"), disabled: !manualN });
    showManual.addEventListener("click", () => { ls.unscanned = true; openTab("scanned", { cons: { decided: true } }); });
    const scopeTxt = { all: "süzgece uyan tümü", selected: "işaretlenen eserler", row: "tek eser" };
    const rows = h.items.map((b, i) => {
      const show = el("button", { type: "button", class: "link small", text: t("Eserleri göster") });
      show.addEventListener("click", () => { ls.tab = "scanned"; dec.reset({ cons: { decided: null } }); ls.batch = b.id; ls.batchMeta = b; drawTabs(); drawPane(); });
      const undo = el("button", { type: "button", class: "link small", text: t("Geri al"), disabled: !b.undoable,
        title: b.undoable ? null : t(`Yalnızca son ${h.keep} işlem geri alınabilir`) });
      undo.addEventListener("click", async () => {
        const newer = i > 0 ? t(` Bu işlemden sonra ${nf.format(i)} işlem daha yapıldı; aynı eserlere dokunduysa onların kararı da bu işlemden önceki hâle döner.`) : "";
        if (!(await confirmDialog({ title: t("Kararı geri al"), confirmText: t("Geri al"),
          message: t(`${new Date(b.at).toLocaleString(LANG)} tarihli işlemden önceki hâle dönülecek: ${nf.format(b.works)} eserin (${nf.format(b.records)} kayıt) dili${b.research_id ? " ve araştırmadaki dil kararları" : ""}.`) + newer }))) return;
        try { const r = await api("/api/languages/decide/undo", { batch: b.id }); toast("ok", t(`Geri alındı: ${nf.format(r.records)} kayıt.`)); loadCounts(); drawHistory(); }
        catch (err) { toast("err", err.message); }
      });
      const what = batchWhat(b);
      return el("tr", {},
        el("td", { class: "nowrap", text: new Date(b.at).toLocaleString(LANG) }),
        el("td", {}, el("b", { text: what }), b.threshold ? el("div", { class: "hint", text: t(`güven ≥ %${Math.round(b.threshold * 100)}`) }) : null),
        el("td", {}, el("div", { text: t(scopeTxt[b.scope] || "toplu") }), b.desc ? el("div", { class: "hint", text: b.desc }) : null),
        el("td", { class: "num" }, nf.format(b.works), el("div", { class: "hint", text: t(`${nf.format(b.records)} kayıt`) })),
        el("td", {}, b.by_lang ? langList(b.by_lang) : "—"),
        researchScope ? el("td", { class: "num" }, t(`${nf.format(b.excluded || 0)} çıktı · ${nf.format(b.included || 0)} havuzda`)) : null,
        el("td", { class: "nowrap" }, show, " ", undo));
    });
    pane.replaceChildren(
      el("p", { class: "hint", text: t("Geçerli dili kaydeden bütün işlemler (toplu ve tek eser), yeniden eskiye. “Eserleri göster” o işlemle dili kaydedilen ve hâlâ öyle olan eserleri listeler. Önceki hâle dönüş (geri alma) son işlemlerde yapılabilir.") }),
      el("div", { class: "card lang-manual" },
        el("div", {}, el("b", { text: t(`Elle kaydedilmiş geçerli dil: ${nf.format(manualN)} eser`) }), " ", showManual),
        manualN ? el("div", { class: "hint", text: langList(h.manual) }) : null,
        manualN ? el("div", { class: "hint", text: t(`Bu sayfadaki işlemlerle: ${nf.format(h.manual_here || 0)} eser · yapay zekâ önerileri panelinden (sınıflara göre uygulama) ya da önceki sürümlerden: ${nf.format(manualN - (h.manual_here || 0))} eser (bunlar aşağıdaki listede yer almaz).`) }) : null),
      h.items.length ? el("div", { class: "lang-scroll" }, el("table", { class: "about-table lang-hist" },
        el("thead", {}, el("tr", {}, ...["Tarih", "İşlem", "Seçim", "Eser", "Kaydedilen diller", researchScope ? "Araştırmada" : null, ""].filter((x) => x !== null).map((x) => el("th", { text: t(x) })))),
        el("tbody", {}, ...rows))) : el("p", { class: "hint", text: t("Bu sayfadan henüz geçerli dil kaydedilmedi.") }));
  }

  renderLanguage();
})();
