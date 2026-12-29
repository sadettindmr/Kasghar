// Yapay zekâ karar önerileri paneli (2.6.4: sonuç tablosu — dilde fastText / kaynakla karşılaştırma, karar
// dayanağı yalnızca başlık / başlık ve özet —, başlamadan tahmini süre, kaldığı yerden devam). Dil tespiti,
// İlişkiler, Mükerrer kayıtlar. Sunucu: /api/ai/judge/{kind} (api_ai_judge.py). Öneri karar değildir; kullanıcı uygular.
/* global el, api, t, toast, confirmDialog, nf */
function aiDuration(sec) {
  if (!sec || sec < 60) return t("1 dakikadan az");
  const h = Math.floor(sec / 3600), m = Math.round((sec % 3600) / 60);
  return h ? t(`${nf.format(h)} sa ${m} dk`) : t(`${m} dk`);
}
// güven süzgeci — sayılarda parantez içi güveni %90 ve üstü olanlar; listede ve toplu uygulamada yüksek /
// düşük / hepsi seçilebilir
const AI_CONF = [["high", "güven ≥ %90"], ["low", "güven < %90"], ["all", "tüm güven düzeyleri"]];
function aiConfSelect() {
  return el("select", { "aria-label": t("Güven düzeyi") }, ...AI_CONF.map(([v, l]) => el("option", { value: v, text: t(l) })));
}
const aiConfN = (v, conf) => (conf === "high" ? v.high : conf === "low" ? v.n - v.high : v.n);
// 4.4.8 toplu uygulama: sunucu bir istekte en çok 5.000 öneri uygular ve kalanı "remaining" ile bildirir; kalan
// kalmayana (ya da hiçbir şey değişmeyene) kadar yeniden istenir. Toplam değişen sayısı döner.
async function aiApplyAll(url, body) {
  let changed = 0;
  for (let i = 0; i < 50; i++) {
    const r = await api(url, body);
    changed += r.changed || 0;
    if (!r.remaining || !r.changed) break;
  }
  return { changed };
}
const aiConfBody = (conf) => ({ min_confidence: conf === "high" ? 0.9 : 0, max_confidence: conf === "low" ? 0.9 : null });
// "N (H)" — toplam ve parantezdeki yüksek güvenli sayı ayrı ayrı tıklanır (open(conf): null = hepsi, "high")
function aiCount(v, open) {
  if (!v || !v.n) return [el("span", { text: "—" })];
  const a = el("button", { type: "button", class: "link small", text: nf.format(v.n), title: t("Hepsini listele") });
  a.addEventListener("click", () => open(null));
  if (!v.high) return [a];
  const h = el("button", { type: "button", class: "link small", text: nf.format(v.high), title: t("Yalnızca güveni %90 ve üstü olanları listele") });
  h.addEventListener("click", () => open("high"));
  // tek parça (kırılmaz, parantez bitişik): sütunda sayılar alt alta kaymasın
  return [el("span", { class: "ai-count" }, a, " (", h, ")")];
}
function aiJudge(kind, opts = {}) {
  const rid = opts.researchId || null;
  const grp = opts.group || null;   // 4.3.1 ilişkilerde araştırma adımının grubu (preprint: k., notice: l.)
  // 4.1.11 dilde seçili model: Görev yönlendirme'deki dil satırının üç modelinden biri ya da yerleşik model (MillID,
  // Lingua: builtin, yapay zekâ değil; seçilince onunla tarama alanı gösterilir)
  let sel = null, builtin = false;
  const aiSel = () => (builtin ? null : sel);
  const qs = (extra = {}) => { const p = new URLSearchParams(); if (rid) p.set("research_id", rid); if (grp) p.set("group", grp); if (aiSel() && kind === "lang") p.set("provider", aiSel()); for (const [k, v] of Object.entries(extra)) if (v != null && v !== "") p.set(k, v); const s = String(p); return s ? `?${s}` : ""; };
  const WORD = { confirm: "Onayla", dismiss: "Reddet", same: "Aynı eser", different: "Mükerrer değil", unsure: "Kararsız", und: "Belirlenemedi", undecided: "Belirlenemedi" };
  const CLS = { confirm: "ok", same: "ok", dismiss: "err", different: "err" };
  const BASIS = { title_only: "Yalnızca başlıktan", title_abstract: "Başlık ve özetten" };
  const HELP = {
    lang: "Kaynakta dili olmayan eserler seçilen modelle taranır: yapay zekâ modeli (Görev yönlendirme'deki dil satırı) ya da yerleşik model (MillID, Lingua; bilgisayarda çalışır). Yapay zekâ başlığın ve özetin dilini ayrı söyler. Her modelin sonucu bir oy olarak uzlaşıya katılır; geçerli dili siz kaydedersiniz (öneri dili, tek tek ya da toplu).",
    pubtype: "Kaynakların yalnızca “dergi makalesi” ya da “diğer” dediği (türü güvenilir bilinmeyen) eserler için yapay zekâ başlık, dergi, sayfa, kaynakların bildirdiği türler ve özetten yayın türünü önerir: dergi makalesi, editöryal, mektup, yorum, bildiri özeti… Öneri karar değildir: uyguladığınız tür eserin türü olarak elle düzeltme kaydıyla yazılır (kaynaktaki değer korunur, kayıt ayrıntısından geri alınabilir) ve ön elemede güvenilir tür sayılır. Kullanılan ölçütler aşağıda.",
    relation: "Başlık benzerliğiyle bulunan ilişki önerileri (ön baskı ↔ yayımlanmış sürüm, düzeltme, geri çekme…) için yapay zekâ iki kaydı karşılaştırıp Onayla / Reddet önerir. Kesin ilişkiler (benzerlik ≥ %95; ön baskıda aynı ilk yazar) sorulmaz, otomatik onaylanır. Kullanılan ölçütler aşağıda.",
    dup: "Kesin olmayan mükerrer önerileri (gri bölge) için yapay zekâ iki kaydı karşılaştırıp Aynı eser / Mükerrer değil önerir. Kesin eşleşenler (aynı başlık, yıl, ilk yazar) sorulmaz; onları “Kesin eşleşenleri bağla” ile bağlayın. Aynı eser önerilerini uygulamadan önce bir örneği kartlarda denetleyin.",
  }[kind];
  // 4.4.6 durum gelene kadar iskelet: başlık, açıklama, kontrol notu ve "sayılıyor" (ilk sayım gerçek veride uzun sürebilir)
  const box = el("details", { class: "rs-new rs-ai-panel ai-judge" },
    el("summary", { text: t("Yapay zekâ önerileri") }), el("p", { class: "hint", text: t(HELP) }), aiCheckNote(),
    el("p", { class: "hint", text: t("Öneriler sayılıyor…") }));
  let poll = null, running = false, cats = {};
  const langName = (c) => { try { return new Intl.DisplayNames([document.documentElement.lang || "tr"], { type: "language" }).of(c); } catch { return c; } };
  const catLabel = (c) => t(kind === "lang" || kind === "pubtype" ? (cats[c] || WORD[c] || c) : (WORD[c] || c));

  function tag(j) {
    if (!j) return null;
    const d = j.data || {};
    // dilde eylem (dışla / tut / karar sizin) ve başlık / özet dili ayrı; fastText ve kaynakla birlikte
    const code = (c) => (c && c !== "und" ? c.toUpperCase() : "—");
    const label = kind === "lang"
      ? t({ exclude: "Dışla", keep: "Tut", review: "Karar sizin" }[j.decision] || j.decision) + (j.value && j.decision !== "exclude" ? ` (${langName(j.value)})` : "")
      : kind === "pubtype" ? catLabel(j.decision) : t(WORD[j.decision] || j.decision);
    const cls = CLS[j.decision] || (kind === "lang" ? ({ exclude: "err", keep: "ok" }[j.decision] || "todo") : kind === "pubtype" && j.decision !== "unsure" ? "ok" : "todo");
    return el("span", { class: "rs-ai-tag", title: [d.cat && kind === "lang" ? catLabel(d.cat) : "", j.rationale || ""].filter(Boolean).join(" — ") },
      el("span", { class: "mini-tag " + cls, text: `${t("Yapay zekâ")}: ${label}` }),
      j.confidence != null ? el("span", { class: "hint", text: ` %${Math.round(j.confidence * 100)}` }) : null,
      d.basis ? el("span", { class: "hint", text: ` · ${t(BASIS[d.basis] || d.basis)}` }) : null,
      kind === "lang" && d.cat ? el("span", { class: "hint", text: ` · ${t("YZ başlık")} ${code(d.ai_title)} · ${t("özet")} ${code(d.ai_abs)} · fastText ${code(d.ft)} · ${t("kaynak")} ${code(d.src)}` }) : null,
      kind !== "lang" && j.rationale ? el("span", { class: "hint rs-ai-why", text: ` · ${j.rationale}` }) : null);
  }
  async function tags(keys) {
    if (!keys.length) return {};
    try { return (await api(`/api/ai/judge/${kind}/items${qs({ keys: keys.join(",") })}`)).items; } catch { return {}; }
  }
  async function applyOne(key, action) {
    try { const r = await api(`/api/ai/judge/${kind}/apply`, { keys: [String(key)], research_id: rid, group: grp, action: action || null, provider: aiSel() }); toast("ok", t(`Öneri uygulandı (${nf.format(r.changed)}).`)); load(); opts.onApplied?.(); }
    catch (err) { toast("err", err.message); }
  }
  // sınıf × dayanak sayıları (güven ≥ %90 olanlar parantezde); dilde hücre tıklanınca liste o kayıtlara geçer
  function matrix(st) {
    const order = [...st.applicable, "undecided"];
    const rows = order.filter((c) => st.matrix[c]);
    if (!rows.length) return null;
    const cell = (c, b) => {
      const v = b ? (st.matrix[c][b] || { n: 0, high: 0 }) : Object.values(st.matrix[c]).reduce((a, x) => ({ n: a.n + x.n, high: a.high + x.high }), { n: 0, high: 0 });
      // sayıya tıklayınca kayıtlar açılır pencerede (sınıf + dayanak); parantezdeki sayı yalnızca yüksek güvenliler
      return el("td", {}, ...aiCount(v, (conf) => showRecords(c, b || null, conf)));
    };
    const head = (c) => {
      const a = el("button", { type: "button", class: "link small ai-cat-link", text: catLabel(c) });
      a.addEventListener("click", () => showRecords(c, null));
      return el("th", {}, a);
    };
    return el("div", { class: "ai-matrix-wrap" }, el("table", { class: "about-table ai-matrix" },
      el("thead", {}, el("tr", {}, el("th", { text: t("Öneri") }),
        el("th", { text: t("Yalnızca başlıktan") }), el("th", { text: t("Başlık ve özetten") }), el("th", { text: t("Toplam") }))),
      el("tbody", {}, ...rows.map((c) => el("tr", {}, head(c), cell(c, "title_only"), cell(c, "title_abstract"), cell(c, null))))),
      el("p", { class: "hint", text: t("Parantezde güveni %90 ve üstü olanlar.") + " " + t("Sınıfın adına ya da sayısına tıklayınca kayıtlar açılır pencerede listelenir.") + " " + t("Parantezdeki sayıya tıklayınca yalnızca güveni %90 ve üstü olanlar listelenir; pencerede güveni %90'ın altında kalanları da süzebilirsiniz.") }));
  }
  // 4.3.1 mükerrer önerileri "aynı çalışma" olasılığının bandına göre (yüksek ≥ %95 / orta / düşük < %30); her bant için
  // ayrı toplu karar (araştırmada yalnızca orta bant yapay zekâya sorulur).
  // Uygulama kullanıcının işlemidir: Aynı eser → kayıtlar tek esere bağlanır (mükerrer havuzdan çıkar), Mükerrer değil → öneri kapatılır.
  const BANDS = { high: "Yüksek olasılık (≥ %95)", mid: "Orta olasılık (%30–95)", low: "Düşük olasılık (< %30)" };
  function dupBands(st) {
    const rows = Object.entries(st.bands || {}).map(([key, b]) => {
      if (!b.total) return null;
      const cnt = (d) => b.decisions?.[d] || { n: 0, high: 0 };
      const dec = el("select", { "aria-label": t("Öneri") }, ...["same", "different"].map((v) => el("option", { value: v, text: t(WORD[v]) })));
      const conf = aiConfSelect();
      const num = () => aiConfN(cnt(dec.value), conf.value);
      const cntEl = el("span", { class: "hint" });
      const app = el("button", { type: "button", class: "secondary small", text: t("Uygula") });
      const updN = () => { cntEl.textContent = t(`${nf.format(num())} çift`); app.disabled = !num() || running; };
      dec.addEventListener("change", updN); conf.addEventListener("change", updN); updN();
      app.addEventListener("click", async () => {
        if (!(await confirmDialog({ title: t("Yapay zekâ önerilerini uygula"), confirmText: t("Uygula"), danger: dec.value === "same",
          message: t(`${BANDS[key]} bandında (${conf.selectedOptions[0].textContent}) ${nf.format(num())} çifte “${dec.selectedOptions[0].textContent}” uygulanacak. “Aynı eser” kayıtları tek esere bağlar (mükerrer havuzdan çıkar); “Mükerrer değil” öneriyi kapatır. Önce bir örneği listeden denetleyin.`) }))) return;
        app.disabled = true;
        try { const r = await aiApplyAll("/api/ai/judge/dup/apply", { decision: dec.value, band: key, ...aiConfBody(conf.value), research_id: rid, group: grp }); toast("ok", t(`${nf.format(r.changed)} çifte uygulandı.`)); load(); opts.onApplied?.(); }
        catch (err) { toast("err", err.message); app.disabled = false; }
      });
      const lbl = el("button", { type: "button", class: "link small ai-cat-link", text: t(BANDS[key]) });
      // bant penceresinde öneriye ve güvene göre süzme; sayılar (parantez içi: güven ≥ %90) ayrı ayrı tıklanır
      const openBand = (cat = "", conf = null) => aiRecordsDialog(t("Mükerrer önerileri") + " · " + t(BANDS[key]),
        `/api/ai/judge/dup/records?band=${key}${rid ? `&research_id=${rid}` : ""}`, (x) => tag(x.judgment),
        { conf, cat, cats: [["", "Tüm çiftler"], ["same", WORD.same], ["different", WORD.different], ["unsure", WORD.unsure], ["pending", "Önerisi yok"]] },
        { ...pickApply, all: (c, cf) => !["same", "different"].includes(c) ? null : {
          label: `Tümüne “${WORD[c]}” uygula`, danger: c === "same",
          run: () => aiApplyAll("/api/ai/judge/dup/apply", { decision: c, band: key, ...aiConfBody(cf), research_id: rid, group: grp }) } });
      lbl.addEventListener("click", () => openBand());
      const numTd = (v, cat) => el("td", { class: "num" }, ...aiCount(v, (c) => openBand(cat, c)));
      return el("tr", {}, el("td", {}, lbl),
        numTd({ n: b.total, high: 0 }, ""),
        numTd(cnt("same"), "same"),
        numTd(cnt("different"), "different"),
        numTd({ n: cnt("unsure").n, high: 0 }, "unsure"),
        numTd({ n: b.pending, high: 0 }, "pending"),
        el("td", { class: "ai-band-act" }, dec, " ", conf, " ", cntEl, " ", app));
    }).filter(Boolean);
    if (!rows.length) return null;
    return el("div", { class: "ai-matrix-wrap" }, el("table", { class: "about-table ai-matrix ai-dup-bands" },
      el("thead", {}, el("tr", {}, el("th", { text: t("Olasılık bandı") }), el("th", { text: t("Çift") }),
        el("th", { text: t("Aynı eser") }), el("th", { text: t("Mükerrer değil") }), el("th", { text: t("Kararsız") }),
        el("th", { text: t("Önerisi yok") }), el("th", { text: t("Bant için karar") }))),
      el("tbody", {}, ...rows)),
      el("p", { class: "hint", text: t("Parantezde güveni %90 ve üstü olanlar. Her bant için ayrı karar verebilirsiniz: “Aynı eser” uygulanınca kayıtlar tek esere bağlanır ve mükerrer havuzdan çıkar; “Mükerrer değil” öneriyi kapatır. Banda tıklayınca çiftler listelenir; kararsız ve önerisi olmayan çiftler uygulanmaz.") + " " + t("Sayıya tıklayınca o çiftler, parantezdeki sayıya tıklayınca yalnızca güveni %90 ve üstü olanlar listelenir; pencerede öneriye ve güvene (≥ %90 / < %90) göre süzebilirsiniz. Toplu kararı güveni %90'ın altında kalanlara ayrıca uygulayabilirsiniz.") }));
  }
  // ilişki önerilerinde yapay zekânın ölçütleri (istem: ai_judge.py > system("relation") ve REL_CHECKS)
  function relCriteria() {
    const li = (title, text) => el("li", {}, el("b", { text: t(title) + ": " }), t(text));
    return el("details", { class: "ai-criteria" }, el("summary", { text: t("Yapay zekânın kullandığı ölçütler") }),
      el("p", { class: "hint", text: t("Yapay zekâya her öneri için iki kaydın başlığı, yılı, dergisi, yayın türü (ön baskı işaretiyle), ilk dört yazarı, cilt / sayı / sayfa, DOI / PMID / PMCID, geldiği veritabanı, özeti (en çok ~900 karakter) ve başlık benzerliği gönderilir. Kaynağın bildirdiği ilişkiler ve kesin ilişkiler sorulmaz.") }),
      el("ul", {},
        li("Genel", "Karar çalışmanın kendisine göre verilir: araştırma sorusu, tasarım, örneklem / popülasyon, ortam, örneklem büyüklüğü, yöntem ve sonuçlar. Aynı konudaki iki farklı çalışma reddedilir. Yazar listesinin değişmesi (yazar eklenmesi / çıkarılması, sıra, baş harfler, Çince karakter ↔ pinyin) ve başlığın değişmesi tek başına ret nedeni değildir. Açık kanıt yoksa onaylanmaz."),
        li("Ön baskı → yayımlanmış sürüm", "Önceki kayıt ön baskı (ön baskı sunucusu ya da türü), sonraki dergi / kongre yayını; aynı araştırma sorusu, tasarım, popülasyon ve ortam, benzer örneklem büyüklüğü ve ana sonuçlar; sonraki kayıt öncekinden eski değil. Aynı grubun başka bir çalışması ya da protokol ↔ sonuç makalesi reddedilir."),
        li("Yeni sürüm", "Aynı çalışma ve aynı ana içerik (soru, veri, sonuçlar); yalnızca sürüm, baskı ya da yayın yeri farklı."),
        li("Düzeltme (erratum)", "Sonraki kayıt bir bildirim (başlıkta Correction / Erratum / Corrigendum ya da önceki makalenin başlığı), genellikle aynı dergide ve makaleden sonra yayımlanmış. Tam bir makale düzeltme bildirimi sayılmaz."),
        li("Geri çekme", "Sonraki kayıt tam olarak bu makaleye ait geri çekme bildirimi (başlıkta Retraction / Retracted / Withdrawal ya da makalenin başlığı)."),
        li("Endişe bildirimi", "Sonraki kayıt tam olarak bu makaleyi anan endişe bildirimi / editör notu.")),
      el("p", { class: "hint", text: t("Sonuç: Onayla / Reddet, güven (%0–100) ve kısa gerekçe. Öneri karar değildir; siz uygularsınız (tek tek ya da öneri türü, dayanak ve güvene göre toplu). Araştırmada onaylanan ilişkilere göre geri çekilmişler ve yayımlanmış sürümü olan ön baskılar havuzdan çıkarılır.") }));
  }
  // 4.4.12 yayın türü önerisinde yapay zekânın ölçütleri (istem: ai_judge.py > SYSTEM["pubtype"])
  function pubtypeCriteria() {
    return el("details", { class: "ai-criteria" }, el("summary", { text: t("Yapay zekânın kullandığı ölçütler") }),
      el("p", { class: "hint", text: t("Yapay zekâya her eser için temsilci kaydın başlığı, dergisi, yılı, cilt / sayı / sayfası, eserin kayıtlarında kaynakların bildirdiği türler ve özeti (en çok ~500 karakter) gönderilir. Yazarlar ve kimlikler gönderilmez.") }),
      el("ul", {},
        el("li", { text: t("Çalışma ya da derleme bildiren, yapılandırılmış / içerikli özeti olan kayıt dergi makalesidir.") }),
        el("li", { text: t("Başlıktaki “Editorial”, “Letter”, “Reply”, “In response to”, “Comment on”, “Correction”, “Erratum”, “Retraction”, “Abstracts of the … meeting” gibi ifadeler güçlü kanıttır.") }),
        el("li", { text: t("Özeti olmayan çok kısa (1–2 sayfa) yayınlar çoğunlukla editöryal, mektup ya da yorumdur.") }),
        el("li", { text: t("Kanıt yetmezse “Kararsız” denir; en yaygın tür diye dergi makalesi tahmin edilmez.") })),
      el("p", { class: "hint", text: t("Sonuç: yayın türü, güven (%0–100) ve kısa gerekçe. Siz uygularsınız (tek tek ya da öneri, dayanak ve güvene göre toplu).") }));
  }
  function showRecords(c, b, conf = null) {
    const p = new URLSearchParams({ cat: c });
    if (b) p.set("basis", b);
    if (rid) p.set("research_id", rid);
    if (grp) p.set("group", grp);
    // 4.4.8 pencerede süzgece uyan bütün öneriler tek seferde (yalnızca uygulanabilir öneri türünde)
    const all = (cat, cf) => !(APPLICABLE.includes(c) || (kind === "pubtype" && c in cats)) ? null : {
      label: c === "confirm" ? "Tümünü onayla" : c === "dismiss" ? "Tümünü reddet" : `Tümüne “${catLabel(c)}” uygula`,
      danger: kind === "dup" && c === "same",
      run: () => aiApplyAll(`/api/ai/judge/${kind}/apply`, { decision: c, basis: b || null, ...aiConfBody(cf), research_id: rid, group: grp }) };
    aiRecordsDialog(catLabel(c) + (b ? ` · ${t(BASIS[b])}` : ""), `/api/ai/judge/${kind}/records?${p}`, (x) => tag(x.judgment), { conf }, { ...pickApply, all });
  }
  // 4.1.9 pencerede tek tek seçip uygulama (yalnızca uygulanabilir öneriler: kararsız / belirlenemeyen / "karar sizin" hariç)
  const APPLICABLE = ["confirm", "dismiss", "same", "different"];
  const pickApply = {
    can: (x) => x.judgment && !["unsure", "und", "undecided", "review"].includes(x.judgment.decision),
    run: (keys) => api(`/api/ai/judge/${kind}/apply`, { keys: keys.map(String), research_id: rid, group: grp, provider: aiSel() }),
    onDone: () => { load(); opts.onApplied?.(); },
  };
  // açık bir açılır liste / kutu varken (kullanıcı seçim yaparken) yoklamayla yeniden çizilmez; odak çıkınca çizilir
  let pending = null;
  box.addEventListener("focusout", () => setTimeout(() => {
    if (pending && !box.contains(document.activeElement)) { const x = pending; pending = null; draw(x); }
  }, 0));
  // dilde model seçimi: Görev yönlendirme'deki dil kararı satırının (en çok) üç modeli; seçilen modelle bu kapsamda
  // (araştırma / kütüphane) yapılmış son tarama
  const choiceText = (m) => (m.slot ? `${t(`Model ${m.slot}`)}: ` : "") + m.model
    + (m.builtin ? ` (${t("yerleşik")})` : m.cloud ? ` (${t("bulut")})` : "");
  function modelRow(st) {
    if (!st.model_choices.some((x) => x.id === sel)) sel = st.selected || st.model_choices[0]?.id || null;
    const s = el("select", { id: "aiLangModel", "aria-label": t("Model") }, ...st.model_choices.map((m) =>
      el("option", { value: m.id, text: choiceText(m), selected: m.id === sel })));
    s.disabled = running;
    s.addEventListener("change", () => { sel = s.value; builtin = !!st.model_choices.find((x) => x.id === sel)?.builtin; load(); });
    const m = st.model_choices.find((x) => x.id === sel) || st.model_choices[0];
    const when = m?.last_scan ? new Date(m.last_scan).toLocaleString(LANG) : null;
    const scope = rid ? "Bu araştırmada bu modelle son tarama" : "Kütüphanede bu modelle son tarama";
    return el("div", { class: "rs-gap-edit ai-model-row" }, el("label", { for: "aiLangModel", text: t("Model") }), s,
      el("span", { class: "hint", text: when ? `${t(scope)}: ${when}` : t("Önceden taranmadı") }),
      el("a", { class: "hint", href: "/admin#settings/ai", text: t("Modelleri değiştir") }));
  }
  // yerleşik model (MillID, Lingua) seçiliyse: bu kapsamdaki (araştırmanın havuzu / karar bekleyenler) taranmamış eserler
  // ve tarama düğmesi; sonuçlar Karşılaştırma tablosunda modelin sütununda
  function builtinPanel(m) {
    const wrap = el("div", {}, el("p", { class: "hint", text: t("Yükleniyor…") }));
    const body = { kind: rid ? "all" : "pending", research_id: rid, detectors: [m.id] };
    (async () => {
      let s;
      try { s = await api("/api/languages/votes/status", body); } catch (err) { wrap.replaceChildren(el("p", { class: "msg err", text: err.message })); return; }
      const go = el("button", { type: "button", class: "small", text: t(`${m.name} ile tara (${nf.format(s.missing)} eser)`), disabled: !s.missing });
      const prog = el("div", { class: "msg task-progress", hidden: true });
      // 4.2.0 görev bitince panel yeniden çizilir (sayılar güncellenir); sürerken yoklama paneli silmez (draw)
      const follow = async (job) => { go.disabled = true; await followTaskBox(job, prog); delete box.dataset.builtin; await load(); opts.onApplied?.(); };
      go.addEventListener("click", async () => {
        go.disabled = true;
        prog.hidden = false;
        prog.replaceChildren(el("span", { class: "hint", text: t("Görev başlatılıyor…") }));
        try { const r = await api("/api/languages/votes/run", body); follow(r.task); }
        catch (err) { toast("err", err.message); go.disabled = false; prog.hidden = true; }
      });
      wrap.replaceChildren(el("p", { class: "hint", text: rid
        ? t(`Bu araştırmanın havuzundaki ${nf.format(s.works)} eserden ${nf.format(s.missing)} eser ${m.name} ile taranmadı.`)
        : t(`Karar bekleyen ${nf.format(s.works)} eserden ${nf.format(s.missing)} eser ${m.name} ile taranmadı.`) }),
        el("div", { class: "rs-gap-edit" }, go), prog);
      if (s.task) follow(s.task);
    })();
    return wrap;
  }
  function draw(st) {
    const ae = document.activeElement;
    if (box.contains(ae) && /^(SELECT|INPUT|TEXTAREA)$/.test(ae.tagName)) { pending = st; return; }
    if (kind === "lang" && st.model_choices?.length) {
      if (!st.model_choices.some((x) => x.id === sel)) sel = st.selected || st.model_choices[0].id;
      const m = st.model_choices.find((x) => x.id === sel);
      builtin = !!m?.builtin;
      if (builtin) {
        // aynı yerleşik modelin paneli zaten çiziliyse yeniden çizme: düğme ve ilerleme çubuğu silinmesin
        if (box.dataset.builtin === m.id) return;
        box.dataset.builtin = m.id;
        const open = box.open;
        box.replaceChildren(el("summary", { text: t("Yapay zekâ önerileri") }),
          el("p", { class: "hint", text: t("Yerleşik model bu bilgisayarda çalışır, internete bağlanmaz. Başlığın ve özetin dilini olasılıkla verir; sonuç Dil tespiti sayfasının Taranan eserler sekmesinde kendi sütununda görünür, geçerli dili oradan tek tek ya da toplu kaydedersiniz.") }),
          modelRow(st), builtinPanel(m));
        box.open = open;
        return;
      }
    }
    delete box.dataset.builtin;
    cats = st.cats || {};
    const open = box.open || st.task?.state === "running";
    const p = st.provider;
    const items = [el("summary", { text: t("Yapay zekâ önerileri") + (st.suggested ? ` (${nf.format(st.suggested)})` : "") }),
      el("p", { class: "hint", text: t(HELP) }), aiCheckNote(), kind === "relation" ? relCriteria() : kind === "pubtype" ? pubtypeCriteria() : null];
    if (!p) {
      items.push(el("p", { class: "msg warn" }, st.provider_error || t("Sağlayıcı seçilmemiş."), " ", el("a", { href: "/admin#settings/ai", text: t("Yapay zekâ ayarları") })));
      box.replaceChildren(...items); box.open = open; return;
    }
    items.push(el("p", { class: "hint", text: [t(`Sağlayıcı: ${p.name} · ${p.model}`), p.cloud ? t("bulut") : t("yerel (veri bilgisayardan çıkmaz)"),
      p.rpd != null ? t(`bugün ${nf.format(p.used_today)} / ${nf.format(p.rpd)} istek`) : t(`bugün ${nf.format(p.used_today)} istek`)].join(" · ") }));
    if (kind === "lang" && st.model_choices?.length) items.push(modelRow(st));
    const task = st.task;
    running = task?.state === "running";
    const spi = st.speed?.sec || 0;
    if (st.task_other) items.push(el("p", { class: "msg info", text: t("Başka bir yapay zekâ öneri görevi sürüyor.") }));
    if (running) {
      const left = task.eta || (spi && task.total ? spi * (task.total - task.done) : 0);
      const stop = el("button", { type: "button", class: "link danger-link", text: t("Durdur") });
      stop.addEventListener("click", async () => { stop.disabled = true; try { await api(`/api/scans/${task.id}/cancel`, {}); } catch (err) { toast("err", err.message); } });
      items.push(el("div", { class: "msg info" }, jobProgress({ ...task, eta: left || task.eta }, { label: task.stage }),
        el("p", { class: "hint", text: t("Durdurup sonra kaldığı yerden sürdürebilirsiniz. Uygulama ya da bilgisayar yeniden başlarsa görev yarıda kalır ve kendiliğinden sürmez (yerel model açılışta yüklenmesin); “Kaldığı yerden devam et” ile sürdürülür. Ollama kapanırsa 1 saate kadar bekler.") }), stop));
    } else {
      if (st.interrupted) items.push(el("p", { class: "msg warn", text: t(st.interrupted.stopped ? `Görev durduruldu (${nf.format(st.interrupted.done || 0)} / ${nf.format(st.interrupted.total || 0)}). Kalanları aynı modelle sürdürmek için “Kaldığı yerden devam et” deyin.` : `Görev yarıda kaldı (${nf.format(st.interrupted.done || 0)} / ${nf.format(st.interrupted.total || 0)}): uygulama ya da bilgisayar yeniden başladı. Yerel model kendiliğinden yüklenmesin diye görev sürdürülmedi; hazır olduğunuzda “Kaldığı yerden devam et” deyin.`) }));
      // yarım kalan görev — aynı görev kaldığı yerden (işlenen sayısı korunur)
      if (st.interrupted) {
        const rb = el("button", { type: "button", class: "small", text: t("Kaldığı yerden devam et"), disabled: st.task_other });
        rb.addEventListener("click", async () => {
          const left = Math.max(0, (st.interrupted.total || 0) - (st.interrupted.done || 0));
          if (!(await confirmDialog({ title: t("Yarım kalan görevi sürdür"), confirmText: t("Devam et"),
            message: t(`Görev ${nf.format(st.interrupted.done || 0)} / ${nf.format(st.interrupted.total || 0)} noktasından sürecek. Tahmini kalan süre: ~${aiDuration(left * (st.speed?.sec || 0))}.`) }))) return;
          rb.disabled = true;
          try { const r = await api(`/api/ai/judge/${kind}/resume`, {}); draw({ ...st, interrupted: null, task: r.task }); watch(); }
          catch (err) { toast("err", err.message); rb.disabled = false; }
        });
        items.push(el("div", { class: "actions" }, rb));
      }
      if (task?.result?.summary) items.push(el("p", { class: task.result.stopped || task.result.cancelled ? "msg warn" : "msg ok", text: t(task.result.summary) }));
      else if (task?.error) items.push(el("p", { class: "msg err", text: task.error }));
      // dilde öncelikli grup: fastText'in tespit edemedikleri (önce sorulur)
      const g = st.groups || null;
      const firstN = g ? (g.unknown || 0) : 0;
      const lim = el("select", { "aria-label": t("Kaç öğe") }, ...[...(firstN ? [[firstN, t(`Öncelikliler: fastText'in tespit edemedikleri (${nf.format(firstN)})`)]] : []),
        [200, "200"], [1000, "1.000"], [5000, "5.000"], [20000, "20.000"], ["", "Hepsi"]].map(([v, l]) => el("option", { value: v, text: t(l) })));
      const batch = el("input", { type: "number", min: 1, max: st.batch_max, value: st.batch_default, class: "rs-ai-batch", "aria-label": t("Bir istekte öğe") });
      const est = el("span", { class: "hint" });
      const count = () => (lim.value ? Math.min(Number(lim.value), st.pending) : st.pending);
      const upd = () => {
        const n = count(), req = Math.ceil(n / Math.max(1, Number(batch.value) || 1));
        est.textContent = t(`${nf.format(n)} öğe · ~${nf.format(req)} istek`) + (spi ? ` · ${t("tahmini süre")} ~${aiDuration(n * spi)}` : "")
          + (p.rpd != null && req > p.rpd - p.used_today ? " · " + t("günlük sınırı aşar; sınıra gelince durur, ertesi gün kaldığı yerden sürer") : "");
      };
      lim.addEventListener("change", upd); batch.addEventListener("input", upd); upd();
      const resume = st.suggested > 0 && st.pending > 0;
      const go = el("button", { type: "button", class: st.interrupted ? "secondary small" : "small",
        text: t(st.interrupted ? "Yeni görev başlat" : resume ? "Kalanlar için devam et" : "Önerileri hazırla"), disabled: !st.pending || st.task_other });
      go.addEventListener("click", async () => {
        const n = count();
        if (!(await confirmDialog({ title: t("Yapay zekâ önerilerini hazırla"), confirmText: t("Başlat"),
          message: t(`${nf.format(n)} öğe sorulacak (${p.name} · ${p.model}). Tahmini süre: ~${aiDuration(n * spi)} (öğe başına ~${spi.toFixed(1)} sn, ${st.speed?.measured ? "bu bilgisayarda ölçülen" : "varsayılan; ilk istekten sonra ölçülür"}). Görev arka planda çalışır ve kaldığı yerden sürer: istediğiniz zaman durdurup sonra devam edebilirsiniz; uygulama ya da bilgisayar yeniden başlarsa görev yarıda kalır, “Kaldığı yerden devam et” ile sürdürülür.`) }))) return;
        go.disabled = true;
        try { const r = await api(`/api/ai/judge/${kind}`, { limit: lim.value ? Number(lim.value) : null, batch: Number(batch.value) || null, research_id: rid, group: grp, provider: aiSel() }); draw({ ...st, task: r.task }); watch(); }
        catch (err) { toast("err", err.message); go.disabled = false; }
      });
      if (st.skipped) items.push(el("p", { class: "hint", text: t(`Yapay zekâya gönderilmeyenler: kaynağın bildirdiği dil İngilizce ${nf.format(st.skipped.src_en)} · kaynağın bildirdiği dil İngilizce dışı ${nf.format(st.skipped.src_other)} · elle seçilen ${nf.format(st.skipped.manual)} · desteklenmeyen dil olarak dışlanan ${nf.format(st.skipped.excluded)} eser.`) }));
      items.push(el("div", { class: "rs-gap-edit" }, el("span", { class: "hint", text: t(`Karar bekleyen ${nf.format(st.candidates)} · önerisi olmayan ${nf.format(st.pending)}`) }), lim,
        el("label", { class: "hint" }, t("Bir istekte öğe"), " ", batch), go, est));
      if (g) items.push(el("p", { class: "hint", text: t(`Sorulma sırası (önerisi olmayanlar): fastText'in tespit edemedikleri ${nf.format(g.unknown || 0)} → fastText'in dilini tamamladıkları ${nf.format(g.filled || 0)} (düşük olasılıklılar önce).`) }));
    }
    if (st.suggested && kind === "lang") {   // 4.4.10 dilde kararlar uzlaşı tablosunda (lang-decide.js); burada yalnızca tarama
      items.push(el("p", { class: "hint", text: t(`Bu modelin ${nf.format(st.suggested)} sonucu var.`) + " " + t(opts.resultsHint || "Sonuçları Taranan eserler sekmesinde süzüp geçerli dili tek tek ya da toplu kaydedersiniz.") }));
    } else if (st.suggested) {
      items.push(el("h4", { class: "wiz-sub", text: t("Sonuçlar") }), matrix(st));
      if (kind === "dup" && st.bands) {   // toplu uygulama olasılık bandına göre
        items.push(el("h4", { class: "wiz-sub", text: t("Olasılık bantlarına göre uygula") }), dupBands(st),
          st.models.length ? el("p", { class: "hint", text: t(`Öneriyi üreten model(ler): ${st.models.join(", ")}`) }) : null);
        box.replaceChildren(...items.filter(Boolean)); box.open = open; return;
      }
      // yayın türünde yalnızca önerisi olan türler
      const decs = kind === "pubtype" ? st.applicable.filter((c) => st.matrix[c]) : st.applicable;
      const dec = el("select", { "aria-label": t("Öneri") }, ...decs.map((c) => el("option", { value: c, text: catLabel(c) })));
      const act = null;
      const bas = el("select", { "aria-label": t("Karar dayanağı") }, ...[["", "Başlık ve özetten + yalnızca başlıktan"], ["title_abstract", "Yalnızca başlık ve özetten"], ["title_only", "Yalnızca başlıktan"]]
        .map(([v, l]) => el("option", { value: v, text: t(l) })));
      const conf = aiConfSelect();
      const cnt = el("span", { class: "hint" });
      const n = () => {
        const cs = [dec.value];
        let s = 0;
        for (const c of cs) for (const [b, v] of Object.entries(st.matrix[c] || {})) if (!bas.value || bas.value === b) s += aiConfN(v, conf.value);
        return s;
      };
      const app = el("button", { type: "button", class: "secondary small", text: t("Uygula") });
      const updN = () => { cnt.textContent = t(`${nf.format(n())} öğe`); app.disabled = !n() || running; };
      for (const x of [dec, bas, conf]) x.addEventListener("change", updN);
      updN();
      app.addEventListener("click", async () => {
        if (!(await confirmDialog({ title: t("Yapay zekâ önerilerini uygula"), confirmText: t("Uygula"), danger: (kind === "dup" && dec.value === "same") || act?.value === "exclude",
          message: t(`${nf.format(n())} öğeye “${dec.selectedOptions[0].textContent}${act ? " → " + act.selectedOptions[0].textContent : ""}” uygulanacak. Önce bir örneği listede denetleyin.`) }))) return;
        app.disabled = true;
        try { const r = await aiApplyAll(`/api/ai/judge/${kind}/apply`, { decision: dec.value, basis: bas.value || null, ...aiConfBody(conf.value), research_id: rid, group: grp, action: act?.value || null }); toast("ok", t(`${nf.format(r.changed)} öğeye uygulandı.`)); load(); opts.onApplied?.(); }
        catch (err) { toast("err", err.message); app.disabled = false; }
      });
      items.push(el("h4", { class: "wiz-sub", text: t("Önerileri toplu uygula") }), el("div", { class: "rs-gap-edit" }, dec, bas, conf, cnt, app),
        st.models.length ? el("p", { class: "hint", text: t(`Öneriyi üreten model(ler): ${st.models.join(", ")}`) }) : null);
    }
    box.replaceChildren(...items.filter(Boolean)); box.open = open;
  }
  let shown = false;   // 4.1.13 dilde model menüsü ağır sayımı beklemeden (hafif uç) bir kez önce çizilir
  async function load() {
    let st;
    // 4.2.0 yerleşik model seçiliyse yapay zekâ öneri sayımı (ağır durum ucu) hiç istenmez: panel hafif uçla çizilir
    if (kind === "lang" && (!shown || builtin)) {
      const first = !shown;
      shown = true;
      try {
        const m = await api(`/api/ai/judge/lang/models${qs()}`);
        if (m.model_choices?.length) {
          if (!m.model_choices.some((x) => x.id === sel)) sel = m.selected || m.model_choices[0].id;
          if (m.model_choices.find((x) => x.id === sel)?.builtin) { draw(m); return m; }
          if (first) box.replaceChildren(el("summary", { text: t("Yapay zekâ önerileri") }), el("p", { class: "hint", text: t(HELP) }), aiCheckNote(),
            modelRow(m), el("p", { class: "hint", text: t("Öneriler sayılıyor…") }));
        }
      } catch { /* durum isteği hatayı gösterir */ }
    }
    try { st = await api(`/api/ai/judge/${kind}/status${qs()}`); } catch (err) { box.replaceChildren(el("summary", { text: t("Yapay zekâ önerileri") }), el("p", { class: "msg err", text: err.message })); return null; }
    draw(st);
    return st;
  }
  function watch() {
    clearTimeout(poll);
    poll = setTimeout(async () => {
      if (!box.isConnected) return;
      const was = running;
      const st = await load();
      if (st?.task?.state === "running") watch();
      else if (was) opts.onApplied?.();   // yeni öneriler listede görünsün
    }, 3000);
  }
  load().then((st) => { if (st?.task?.state === "running") watch(); });
  return { node: box, load, tags, tag, applyOne, model: () => aiSel() };
}

// Desteklenmeyen dil (yalnızca İngilizce). Kaynağın bildirdiği dili İngilizce olmayan kayıtlar tek
// onayla dışlanır (araştırmalarda bu otomatik elemede onaysız yapılır; orada opts.rules = false ile yalnızca dışlananlar
// gösterilir). Dışlanan kayıt silinmez; işaretlenir, Kütüphane'de gizlenir, geri alınabilir.
function langExclusions(opts = {}) {
  const rid = opts.researchId || null;
  const q = rid ? `?research_id=${rid}` : "";
  const box = el("section", { class: "card lang-excl" });
  const langName = (c) => { try { return new Intl.DisplayNames([document.documentElement.lang || "tr"], { type: "language" }).of(c); } catch { return c; } };
  const RULES = opts.rules === false ? [] : [
    ["src_other", "Kaynağın bildirdiği dil İngilizce değil (kesin)", "Dışla", "unsupported"],
  ];
  const langs = (by) => Object.entries(by || {}).slice(0, 6).map(([c, n]) => `${langName(c)} ${nf.format(n)}`).join(" · ");
  const code = (c) => (c && c !== "und" ? c.toUpperCase() : "—");
  const exclTag = (x) => el("span", { class: "hint", text: [x.lang ? `${t("dil")}: ${langName(x.lang)}` : "",
    x.data?.ai_title || x.data?.ai_abs ? `${t("YZ başlık")} ${code(x.data.ai_title)} · ${t("özet")} ${code(x.data.ai_abs)}` : "",
    x.data?.ft ? `fastText ${code(x.data.ft)}` : "", x.data?.src ? `${t("kaynak")} ${code(x.data.src)}` : ""].filter(Boolean).join(" · ") });
  async function load() {
    let s;
    try { s = await api(`/api/languages/exclusions${q}`); } catch (err) { box.replaceChildren(el("p", { class: "msg err", text: err.message })); return; }
    const rows = RULES.map(([rule, label, verb, list]) => {
      const r = s[rule] || { n: 0 };
      const go = el("button", { type: "button", class: "small danger", text: t(`${verb} (${nf.format(r.n)})`), disabled: !r.n });
      go.addEventListener("click", async () => {
        if (!(await confirmDialog({ title: t("Desteklenmeyen dil olarak dışla"), confirmText: t(verb), danger: true,
          message: t(`${nf.format(r.n)} kayıt desteklenmeyen dil olarak dışlanacak (${langs(r.by_lang)}). Kayıtlar silinmez; Kütüphane'de gizlenir ve “Geri al” ile geri gelir.`) }))) return;
        go.disabled = true;
        try { const x = await api("/api/languages/exclusions/apply", { rule, research_id: rid }); toast("ok", t(`${nf.format(x.changed)} kayda uygulandı.`)); load(); opts.onApplied?.(); }
        catch (err) { toast("err", err.message); go.disabled = false; }
      });
      const see = opts.onShowList ? el("button", { type: "button", class: "link small", text: t("Listede gör") }) : null;
      see?.addEventListener("click", () => opts.onShowList(list, null));
      const lbl = el("button", { type: "button", class: "link small ai-cat-link", text: t(label), disabled: !r.n });
      lbl.addEventListener("click", () => aiRecordsDialog(t(label), `/api/languages/exclusions/records?rule=${rule}${rid ? `&research_id=${rid}` : ""}`, exclTag));
      return el("tr", {}, el("td", {}, lbl, r.n ? el("div", { class: "hint", text: langs(r.by_lang) }) : null),
        el("td", { class: "num", text: nf.format(r.n) }), el("td", {}, go, " ", see));
    });
    const ex = s.excluded || { n: 0 };
    const undo = el("button", { type: "button", class: "link danger-link", text: t("Tümünü geri al"), disabled: !ex.n });
    undo.addEventListener("click", async () => {
      if (!(await confirmDialog({ title: t("Dışlamayı geri al"), confirmText: t("Geri al"), message: t(`${nf.format(ex.n)} kaydın desteklenmeyen dil işareti kaldırılacak; kayıtlar yeniden görünür.`) }))) return;
      try { const x = await api("/api/languages/exclusions/undo", { all: true, research_id: rid }); toast("ok", t(`${nf.format(x.changed)} kaydın işareti kaldırıldı.`)); load(); opts.onApplied?.(); }
      catch (err) { toast("err", err.message); }
    });
    const seeEx = el("button", { type: "button", class: "link small", text: t("Kayıtları gör") });
    seeEx.addEventListener("click", () => aiRecordsDialog(t("Dışlanmış kayıtlar (desteklenmeyen dil)"), `/api/languages/exclusions/records?rule=excluded${rid ? `&research_id=${rid}` : ""}`, exclTag));
    box.replaceChildren(...[
      el("h2", { text: t("Desteklenmeyen dil") }),
      el("p", { class: "hint", text: t(RULES.length
        ? "Yalnızca İngilizce yayınlar desteklenir. Kaynağın bildirdiği dili İngilizce olmayan kayıtları tek onayla dışlarsınız. Dışlanan kayıt silinmez: işaretlenir, Kütüphane'de gizlenir (Filtreler > İçerik > “Desteklenmeyen dildekileri gizle”) ve geri alınabilir. Kaynakta dili olmayan kayıtların kararı aşağıdaki yapay zekâ sonuçlarında size bırakılır."
        : "Yalnızca İngilizce yayınlar kullanılır. Kaynağın bildirdiği dili İngilizce olmayan eserler h. Ön elemede elendi; burada yapay zekâ önerisiyle dışladığınız (desteklenmeyen dil olarak işaretlenen) kayıtlar görünür. İşaret geri alınabilir.") }),
      rows.length ? el("table", { class: "about-table lang-excl-table" }, el("tbody", {}, ...rows)) : null,
      el("p", {}, el("b", { text: t(`Dışlanmış: ${nf.format(ex.n)} kayıt (${nf.format(ex.works || 0)} eser)`) }), ex.n ? el("span", { class: "hint", text: ` · ${langs(ex.by_lang)}` }) : null, " ", seeEx, " ", undo)].filter(Boolean));
  }
  load();
  return { node: box, load };
}


// sayıların / açıklamaların arkasındaki kayıtlar — açılır pencerede, sayfalı; başlık Kütüphane'de (araştırma
// ekranında yan bölmede) açılır. render(item) satırın altındaki öneri / kural bilgisini çizer.
// f.conf (high / low / null) ve f.cats ([[değer, etiket]], f.cat) verilirse pencerede güven ve öneri süzgeci
// sel (4.1.9): { can(x), run(keys) → {changed}, onDone } verilirse uygulanabilir önerilerin yanında kutu, üstte
// "Sayfadakileri seç" ve "Seçilenlere öneriyi uygula": öneriler tek tek ya da bir kısmı onaylanır
function aiRecordsDialog(title, url, render, f = null, sel = null) {
  const SIZE = 25;
  const picked = new Set();
  const selBar = el("div", { class: "ai-rec-sel" });
  const pageAll = el("input", { type: "checkbox" });
  const applyBtn = el("button", { type: "button", class: "secondary small", disabled: true });
  const allBtn = el("button", { type: "button", class: "small", hidden: true });
  let allTotal = 0;
  const syncSel = () => {
    applyBtn.disabled = !picked.size;
    applyBtn.textContent = picked.size ? t(`Seçilenlere öneriyi uygula (${nf.format(picked.size)})`) : t("Seçilenlere öneriyi uygula");
    const boxes = [...list.querySelectorAll(".ai-rec-pick")];
    pageAll.checked = boxes.length > 0 && boxes.every((b) => b.checked);
  };
  if (sel) {
    selBar.append(el("label", { class: "chk" }, pageAll, " " + t("Sayfadakileri seç")), applyBtn, allBtn);
    // 4.4.8 süzgece uyan bütün öneriler (bütün sayfalar) tek onayla; sunucu bir istekte en çok 5.000 uygular, kalanı yeniden istenir
    allBtn.addEventListener("click", async () => {
      const a = sel.all?.(cat, conf);
      if (!a || !allTotal) return;
      if (!(await confirmDialog({ title: t(a.label), confirmText: t(a.label), danger: !!a.danger,
        message: t(`Bu penceredeki süzgece uyan ${nf.format(allTotal)} öğenin tümüne (bütün sayfalar) yapay zekânın önerisi sizin kararınız olarak uygulanacak. Önce birkaç örneği denetleyin.`) }))) return;
      allBtn.disabled = true; applyBtn.disabled = true;
      try { const r = await a.run(); toast("ok", t(`${nf.format(r.changed)} öğeye uygulandı.`)); }
      catch (err) { toast("err", err.message); }
      picked.clear(); sel.onDone?.(); load(1);
    });
    pageAll.addEventListener("change", () => {
      for (const b of list.querySelectorAll(".ai-rec-pick")) { b.checked = pageAll.checked; b.checked ? picked.add(b.dataset.key) : picked.delete(b.dataset.key); }
      syncSel();
    });
    applyBtn.addEventListener("click", async () => {
      if (!(await confirmDialog({ title: t("Seçilen önerileri uygula"), confirmText: t("Uygula"),
        message: t(`Seçtiğiniz ${nf.format(picked.size)} öğeye yapay zekânın önerisi sizin kararınız olarak uygulanacak.`) }))) return;
      applyBtn.disabled = true;
      try { const r = await sel.run([...picked]); toast("ok", t(`${nf.format(r.changed ?? 0)} öğeye uygulandı.`)); picked.clear(); sel.onDone?.(); load(1); }
      catch (err) { toast("err", err.message); syncSel(); }
    });
  }
  let conf = f?.conf || "", cat = f?.cat || "";
  const filters = el("div", { class: "ai-rec-filters" });
  if (f) {
    const cs = el("select", { "aria-label": t("Güven düzeyi") }, ...[["", "tüm güven düzeyleri"], ["high", "güven ≥ %90"], ["low", "güven < %90"]]
      .map(([v, l]) => el("option", { value: v, text: t(l), selected: v === conf })));
    cs.addEventListener("change", () => { conf = cs.value; load(1); });
    if (f.cats) {
      const ks = el("select", { "aria-label": t("Öneri") }, ...f.cats.map(([v, l]) => el("option", { value: v, text: t(l), selected: v === cat })));
      ks.addEventListener("change", () => { cat = ks.value; load(1); });
      filters.append(ks, " ");
    }
    filters.append(cs);
  }
  const langName = (c) => { try { return new Intl.DisplayNames([document.documentElement.lang || "tr"], { type: "language" }).of(c); } catch { return c; } };
  const list = el("div", { class: "ai-rec-list" });
  const pager = el("div", { class: "pager plain" });
  const close = el("button", { type: "button", class: "ghost small", text: t("Kapat") });
  const dlg = el("dialog", { class: "ai-rec-dialog", "aria-label": title },
    el("div", { class: "ai-rec-head" }, el("h3", { text: title }), close), f ? filters : null, sel ? selBar : null, list, pager);
  close.addEventListener("click", () => { dlg.close(); dlg.remove(); });
  dlg.addEventListener("close", () => dlg.remove());
  const recLine = (r) => r ? el("div", { class: "ai-rec-row" },
    el("a", { href: `/library?record=${r.id}`, target: "_blank", rel: "noopener", text: r.title || `#${r.id}` }),
    el("span", { class: "hint", text: ` · ${[r.year, r.container, r.source, r.declared ? `${t("kaynak dili")} ${langName(r.declared)}` : "",
      r.detected && r.detected !== "und" ? `fastText ${langName(r.detected)}` : ""].filter(Boolean).join(" · ")}` })) : null;
  async function load(page) {
    list.replaceChildren(el("p", { class: "hint", text: t("Yükleniyor…") }));
    let d;
    const extra = (conf ? `&conf=${conf}` : "") + (cat ? `&cat=${encodeURIComponent(cat)}` : "");
    try { d = await api(`${url}${url.includes("?") ? "&" : "?"}page=${page}&page_size=${SIZE}${extra}`); }
    catch (err) { list.replaceChildren(el("p", { class: "msg err", text: err.message })); return; }
    const pick = (x) => {
      if (!sel || !sel.can(x)) return null;
      const cb = el("input", { type: "checkbox", class: "ai-rec-pick", "data-key": String(x.key), "aria-label": t("Seç") });
      cb.checked = picked.has(String(x.key));
      cb.addEventListener("change", () => { cb.checked ? picked.add(String(x.key)) : picked.delete(String(x.key)); syncSel(); });
      return el("label", { class: "ai-rec-pickbox", title: t("Öneriyi uygulamak için seç") }, cb);
    };
    list.replaceChildren(...(d.items.length ? d.items.map((x) => el("div", { class: "ai-rec-item" + (sel ? " selectable" : "") },
      pick(x), el("div", { class: "ai-rec-body" }, ...(x.records || []).map(recLine), render ? render(x) : null))) : [el("p", { class: "hint", text: t("Kayıt yok.") })]));
    if (sel) {
      syncSel();
      const a = sel.all?.(cat, conf);
      allTotal = a ? d.total : 0;
      allBtn.hidden = !allTotal;
      allBtn.disabled = false;
      if (a) allBtn.textContent = t(`${a.label} (${nf.format(d.total)})`);
    }
    const pages = Math.max(1, Math.ceil(d.total / SIZE));
    const nav = (label, p, dis) => { const b = el("button", { type: "button", class: "secondary small", text: label, disabled: dis }); b.addEventListener("click", () => load(p)); return b; };
    pager.replaceChildren(nav("‹", page - 1, page <= 1), el("span", { class: "hint", text: t(`Sayfa ${nf.format(page)} / ${nf.format(pages)} · ${nf.format(d.total)} kayıt`) }), nav("›", page + 1, page >= pages));
  }
  document.body.append(dlg);
  dlg.showModal();
  load(1);
}
