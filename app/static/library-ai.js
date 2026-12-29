// 4.5.1 Kütüphane'de yapay zekâ: kayıt ayrıntısında tam metinden özet (Yapay zekâ sekmesi), Araçlar menüsünden işaretli
// eserlerden veri çıkarımı ve rapor, geçmiş çıktılar. 4.5.2: başlık ve özet çevirisi (Özgün / Türkçe), anlamsal arama
// ve benzer eserler. Sunucu: api_library_ai.py. Çıktılar kayda yazılmaz; her
// görünümde kontrol notu (aiCheckNote) bulunur.
const LibraryAI = (() => {
  const NOTE = "Yapay zekâ çıktısıdır: hatalı ya da eksik olabilir. Kullanmadan önce alıntıları ve sayıları kaynakla karşılaştırın.";
  const FLAG = { quote: "Alıntı metinde bulunamadı", number: "Sayı alıntıda yok" };
  const KIND = { summary: "Özet", extract: "Veri çıkarımı", report: "Rapor" };
  const when = (s) => (s ? new Date(s).toLocaleString(LOCALE, { dateStyle: "short", timeStyle: "short" }) : "");
  const flags = (fs) => (fs || []).map((f) => el("span", { class: "mini-tag warn", title: t(FLAG[f] || f), text: "⚠ " + t(FLAG[f] || f) }));

  function dialog(title, ...body) {
    const dlg = el("dialog", { class: "confirm-dialog form-dialog lai-dialog", "aria-label": t(title) });
    const close = el("button", { type: "button", class: "secondary", text: t("Kapat") });
    const done = () => { dlg.close(); dlg.remove(); };
    close.addEventListener("click", done);
    dlg.addEventListener("cancel", (e) => { e.preventDefault(); done(); });
    const foot = el("div", { class: "actions" }, close);
    dlg.append(el("h3", { text: t(title) }), ...body, foot);
    document.body.append(dlg);
    dlg.showModal();
    return { dlg, foot, done };
  }

  async function follow(task, status) {
    const fin = await followTaskBox(task, status);
    if (fin?.state === "done" && fin.result?.result_id) return fin.result.result_id;
    status.hidden = false;
    status.className = `msg ${fin?.state === "cancelled" || fin?.result?.cancelled ? "" : "err"}`;
    status.textContent = t(fin?.error || fin?.result?.summary || "İşlem tamamlanamadı.");
    return null;
  }

  // Basit Markdown (rapor): başlık, paragraf, madde; kalın. HTML çevrilmez (metin düğümleri).
  function markdown(text) {
    const out = el("div", { class: "lai-md" });
    let list = null, para = [];
    const inline = (s) => s.split(/(\*\*[^*]+\*\*)/).map((x) => (x.startsWith("**") && x.endsWith("**") ? el("b", { text: x.slice(2, -2) }) : x));
    const flush = () => { if (para.length) out.append(el("p", {}, ...inline(para.join(" ")))); para = []; };
    for (const raw of (text || "").split("\n")) {
      const line = raw.trimEnd();
      const h = line.match(/^(#{1,4})\s+(.*)/), li = line.match(/^\s*(?:[-*]|\d+[.)])\s+(.*)/);
      if (h) { flush(); list = null; out.append(el(h[1].length === 1 ? "h3" : "h4", { text: h[2] })); }
      else if (li) { flush(); if (!list) out.append(list = el("ul")); list.append(el("li", {}, ...inline(li[1]))); }
      else if (!line.trim()) { flush(); list = null; }
      else { list = null; para.push(line.trim()); }
    }
    flush();
    return out;
  }

  // --- tek eserin özeti (kayıt ayrıntısı > Yapay zekâ) ---
  function summaryView(s) {
    const r = s.result || {};
    const got = (r.sections || []).filter((x) => x.text), miss = (r.sections || []).filter((x) => !x.text);
    return el("div", { class: "lai-sum" },
      el("p", { class: "hint", text: t(`${s.provider || ""} · ${s.model || ""} · ${when(s.created_at)}`) + (r.fulltext ? "" : " · " + t("tam metin yok: yalnızca başlık ve özetten")) }),
      r.one_line ? el("p", { class: "lai-one", text: r.one_line }) : null,
      el("dl", { class: "lai-secs" }, ...got.flatMap((x) => [
        el("dt", { text: t(x.label) }),
        el("dd", {}, el("span", { text: x.text }), " ", ...flags(x.flags),
          x.quote ? el("details", { class: "lai-quote" }, el("summary", { text: t("Alıntı") }), el("q", { text: x.quote })) : null)])),
      miss.length ? el("p", { class: "hint", text: t("Metinde bulunamayanlar: ") + miss.map((x) => t(x.label)).join(", ") }) : null,
      el("p", {}, el("a", { href: `/api/library/ai/results/${s.id}/md`, download: "", text: t("Markdown olarak indir") })),
      aiCheckNote(NOTE));
  }

  function summarySection(rec) {
    const box = el("div", { class: "lai-box" }, el("p", { class: "hint", text: t("Yükleniyor…") }));
    const status = el("div", { hidden: true, role: "status" });
    const lang = el("select", { "aria-label": t("Özetin dili") }, el("option", { value: "tr", text: "Türkçe" }), el("option", { value: "en", text: "English" }));
    const go = el("button", { type: "button", class: "small", text: t("Özet hazırla") });
    const hasFt = !!rec.fulltexts?.length;
    const intro = el("p", { class: "hint", text: hasFt
      ? t("Başlık, özet ve tam metinden seçilen bölümlerle yapılandırılmış özet: amaç, tasarım, örneklem, yöntem, bulgular, sonuç, sınırlılıklar. Her bölüm makaleden birebir alıntıyla verilir; alıntılar ve sayılar kodla denetlenir.")
      : t("Bu kaydın tam metni yok: özet yalnızca başlık ve özetten hazırlanır. Daha ayrıntılı özet için önce Tam metin sekmesinden PDF ekleyin.") });
    const load = async () => {
      let r;
      try { r = await api(`/api/library/ai/summary?record_id=${rec.id}`); } catch (err) { box.replaceChildren(el("p", { class: "msg err", text: err.message })); return; }
      go.textContent = t(r.summary ? "Yeniden hazırla" : "Özet hazırla");
      box.replaceChildren(...(r.summary ? [summaryView(r.summary)] : [el("p", { class: "empty-note", text: t("Henüz özet hazırlanmadı.") })]));
    };
    go.addEventListener("click", async () => {
      go.disabled = true; status.hidden = true;
      try {
        const r = await api("/api/library/ai/summary", { record_id: rec.id, lang: lang.value });
        if (await follow(r.task, status)) await load();
      } catch (err) { status.hidden = false; status.className = "msg err"; status.textContent = err.message; }
      go.disabled = false;
    });
    load();
    return el("div", { class: "lai-panel" }, intro, el("div", { class: "lai-bar" }, lang, go), status, box);
  }

  // --- veri çıkarımı: sonuç tablosu ---
  function extractView(row) {
    const r = row.result || {};
    const fields = r.fields || [];
    const head = el("tr", {}, el("th", { text: t("Eser") }), ...fields.map((f) => el("th", { text: f.label })));
    const body = (r.works || []).map((w) => {
      const v = Object.fromEntries((w.values || []).map((a) => [a.field, a]));
      return el("tr", {}, el("td", { class: "lai-work" }, el("b", { text: w.title || "—" }), el("span", { class: "hint", text: [w.year, w.fulltext ? "" : t("tam metin yok")].filter(Boolean).join(" · ") })),
        ...fields.map((f) => {
          const a = v[f.key] || {};
          return el("td", { title: a.quote ? `“${a.quote}”` : null, class: a.value ? null : "lai-empty" },
            a.value ? el("span", { text: a.value }) : el("span", { class: "hint", text: "—" }), " ", ...flags(a.flags));
        }));
    });
    return el("div", {},
      el("p", { class: "hint", text: t(`${(r.works || []).length} eser · ${fields.length} alan · ${row.provider || ""} · ${row.model || ""} · ${when(row.created_at)}`) + (r.partial ? " · " + t("yarım (durduruldu)") : "") }),
      el("p", { class: "hint", text: t("Değerin üzerine gelince dayandığı alıntı görünür. ⚠ işaretli değerleri tam metinle karşılaştırın.") }),
      el("div", { class: "rs-scroll lai-table-wrap" }, el("table", { class: "about-table lai-table" }, el("thead", {}, head), el("tbody", {}, ...body))),
      el("p", {}, el("a", { href: `/api/library/ai/results/${row.id}/csv`, download: "", text: t("CSV olarak indir (alıntılar ve denetim sütunlarıyla)") })),
      aiCheckNote(NOTE));
  }

  function reportView(row) {
    const r = row.result || {};
    return el("div", {},
      el("p", { class: "hint", text: t(`${(r.works || []).length} eser · ${row.provider || ""} · ${row.model || ""} · ${when(row.created_at)}`) }),
      r.goal ? el("p", { class: "hint", text: t("Amaç: ") + r.goal }) : null,
      (r.issues || []).length ? el("ul", { class: "msg warn lai-issues" }, ...r.issues.map((x) => el("li", { text: t(x) }))) : null,
      el("div", { class: "lai-report" }, markdown(r.text),
        el("h4", { text: t(r.lang === "en" ? "References" : "Kaynaklar") }),
        el("ol", { class: "lai-refs" }, ...(r.references || []).map((x) => el("li", { text: x.replace(/^\[\d+\]\s*/, "") })))),
      el("p", {}, el("a", { href: `/api/library/ai/results/${row.id}/md`, download: "", text: t("Markdown olarak indir") })),
      aiCheckNote(NOTE));
  }

  async function showResult(id, into) {
    into.replaceChildren(bookLoader(t("Yükleniyor…")));
    try {
      const row = await api(`/api/library/ai/results/${id}`);
      into.replaceChildren(row.kind === "extract" ? extractView(row) : row.kind === "report" ? reportView(row)
        : summaryView(row));
    } catch (err) { into.replaceChildren(el("p", { class: "msg err", text: err.message })); }
  }

  const scope = (ids) => el("p", { class: "hint", text: t(`Kapsam: işaretli ${nf.format(ids.length)} kayıt (aynı eserin kayıtları bir kez sayılır; eserin metni kayıtlarının birleşimidir).`) });

  // --- veri çıkarımı penceresi ---
  const fieldLine = (f) => f.label + (f.help ? ` — ${f.help}` : "") + (f.type === "number" ? " (sayı)" : "");
  function parseFields(text) {
    return text.split("\n").map((l) => l.trim()).filter(Boolean).map((l) => {
      const number = /\((?:sayı|number)\)\s*$/i.test(l);
      const s = l.replace(/\((?:sayı|number)\)\s*$/i, "").trim();
      const [label, ...rest] = s.split(/\s+—\s+|\s*:\s+/);
      return { label: label.trim(), help: rest.join(" — ").trim(), type: number ? "number" : "text" };
    });
  }

  async function extractDialog(ids) {
    let st = {};
    try { st = await api("/api/library/ai/state"); } catch {}
    const tpl = el("select", { id: "laiTpl" }, el("option", { value: "", text: t("Boş form") }),
      ...(st.templates || []).map((x) => el("option", { value: x.key, text: t(x.name) })));
    const fields = el("textarea", { id: "laiFields", rows: 10, placeholder: t("Her satıra bir alan: Etiket — açıklama (sayı)") });
    const context = el("input", { id: "laiCtx", maxlength: 1000, placeholder: t("ör. Sepsiste mortalite tahmin modelleri") });
    const title = el("input", { id: "laiTitle", maxlength: 200, placeholder: t("ör. Sepsis modelleri — veri tablosu") });
    tpl.addEventListener("change", () => {
      const x = (st.templates || []).find((y) => y.key === tpl.value);
      fields.value = x ? x.fields.map(fieldLine).join("\n") : "";
    });
    tpl.value = "general"; tpl.dispatchEvent(new Event("change"));
    const status = el("div", { hidden: true, role: "status" });
    const out = el("div", { class: "lai-out" });
    const run = el("button", { type: "button", text: t("Veri çıkarımını başlat") });
    const form = el("div", { class: "lai-form" },
      scope(ids),
      el("p", { class: "hint", text: t(`Yapay zekâ her eserin başlığından, özetinden ve tam metninden alanlara yakın bölümleri okuyarak değerleri birebir alıntıyla verir; alıntının metinde geçtiği ve sayıların alıntıda bulunduğu kodla denetlenir. Kayıtlar değişmez. En çok ${st.max_extract || 200} eser.`) }),
      el("div", { class: "field" }, el("label", { for: "laiTpl", text: t("Başlangıç formu") }), tpl),
      el("div", { class: "field" }, el("label", { for: "laiFields", text: t("Alanlar") }), fields,
        el("p", { class: "field-help", text: t("Her satır bir alan: “Etiket — ne çıkarılacağı”. Yalnızca sayı istenen alanların sonuna (sayı) yazın.") })),
      el("div", { class: "field" }, el("label", { for: "laiCtx", text: t("Çıkarımın amacı (isteğe bağlı)") }), context),
      el("div", { class: "field" }, el("label", { for: "laiTitle", text: t("Başlık (isteğe bağlı)") }), title));
    const d = dialog("Seçilenlerden veri çıkar", form, status, out);
    d.foot.append(run);
    run.addEventListener("click", async () => {
      const fs = parseFields(fields.value);
      if (!fs.length) { status.hidden = false; status.className = "msg err"; status.textContent = t("En az bir alan tanımlayın."); return; }
      run.disabled = true; status.hidden = true;
      try {
        const r = await api("/api/library/ai/extract", { ids, fields: fs, context: context.value.trim(), title: title.value.trim() || null });
        const id = await follow(r.task, status);
        if (id) { form.hidden = true; run.hidden = true; await showResult(id, out); }
      } catch (err) { status.hidden = false; status.className = "msg err"; status.textContent = err.message; }
      run.disabled = false;
    });
  }

  // --- rapor penceresi ---
  const GOALS = ["Bulguları karşılaştırarak özetle; çalışmaların uyuştuğu ve ayrıştığı noktaları göster.",
                 "Çalışma tasarımlarını, örneklemleri ve yöntemleri karşılaştır.",
                 "Sınırlılıkları ve araştırma boşluklarını çıkar; sonraki çalışmalar için öneriler yaz."];
  async function reportDialog(ids) {
    let st = {};
    try { st = await api("/api/library/ai/state"); } catch {}
    const goal = el("textarea", { id: "laiGoal", rows: 3, maxlength: 1500, placeholder: t("Raporda ne istediğinizi yazın") });
    const presets = el("div", { class: "lai-chips" }, ...GOALS.map((g) => {
      const b = el("button", { type: "button", class: "link", text: t(g) });
      b.addEventListener("click", () => { goal.value = t(g); goal.focus(); });
      return b;
    }));
    const lang = el("select", { id: "laiLang" }, el("option", { value: "tr", text: "Türkçe" }), el("option", { value: "en", text: "English" }));
    const len = el("select", { id: "laiLen" }, el("option", { value: "short", text: t("Kısa (~400 kelime)") }),
      el("option", { value: "medium", text: t("Orta (~800 kelime)"), selected: true }), el("option", { value: "long", text: t("Uzun (~1500 kelime)") }));
    const status = el("div", { hidden: true, role: "status" });
    const out = el("div", { class: "lai-out" });
    const run = el("button", { type: "button", text: t("Raporu yaz") });
    const form = el("div", { class: "lai-form" },
      scope(ids),
      el("p", { class: "hint", text: t(`Önce her eserin tam metninden yapılandırılmış özeti hazırlanır (daha önce hazırlanmışsa yeniden sorulmaz), sonra rapor yalnızca bu özetlerden numaralı kaynaklarla yazılır. Listede olmayan atıf numaraları silinir, özetlerde geçmeyen sayılar işaretlenir; kaynakça kodla eklenir. En çok ${st.max_report || 30} eser.`) }),
      el("div", { class: "field" }, el("label", { for: "laiGoal", text: t("Raporun amacı") }), goal, presets),
      el("div", { class: "row3" },
        el("div", { class: "field" }, el("label", { for: "laiLang", text: t("Dil") }), lang),
        el("div", { class: "field" }, el("label", { for: "laiLen", text: t("Uzunluk") }), len)));
    const d = dialog("Seçilenlerden rapor yaz", form, status, out);
    d.foot.append(run);
    run.addEventListener("click", async () => {
      run.disabled = true; status.hidden = true;
      try {
        const r = await api("/api/library/ai/report", { ids, goal: goal.value.trim(), lang: lang.value, length: len.value });
        const id = await follow(r.task, status);
        if (id) { form.hidden = true; run.hidden = true; await showResult(id, out); }
      } catch (err) { status.hidden = false; status.className = "msg err"; status.textContent = err.message; }
      run.disabled = false;
    });
  }

  // --- geçmiş çıktılar ---
  async function resultsDialog() {
    const list = el("div", { class: "lai-list" }, bookLoader(t("Yükleniyor…")));
    const view = el("div", { class: "lai-out" });
    const back = el("button", { type: "button", class: "secondary", text: t("← Listeye dön"), hidden: true });
    const d = dialog("Yapay zekâ çıktıları", list, view);
    d.foot.prepend(back);
    back.addEventListener("click", () => { view.replaceChildren(); list.hidden = false; back.hidden = true; });
    const load = async () => {
      let r;
      try { r = await api("/api/library/ai/results"); } catch (err) { list.replaceChildren(el("p", { class: "msg err", text: err.message })); return; }
      if (!r.items.length) { list.replaceChildren(el("p", { class: "empty-note", text: t("Henüz yapay zekâ çıktısı yok. Kayıt ayrıntısındaki Yapay zekâ sekmesinden ya da Araçlar menüsünden başlatın.") })); return; }
      list.replaceChildren(el("div", { class: "rs-scroll" }, el("table", { class: "about-table lai-results" },
        el("thead", {}, el("tr", {}, ...["Tür", "Başlık", "Eser", "Model", "Tarih", ""].map((h) => el("th", { text: t(h) })))),
        el("tbody", {}, ...r.items.map((x) => {
          const open = el("button", { type: "button", class: "link", text: x.title || "—" });
          open.addEventListener("click", () => { list.hidden = true; back.hidden = false; showResult(x.id, view); });
          const del = el("button", { type: "button", class: "link", text: t("Sil") });
          del.addEventListener("click", async () => {
            if (!(await confirmDialog({ title: t("Çıktıyı sil"), danger: true, confirmText: t("Sil"), message: t(`“${x.title || "—"}” silinecek. Kayıtlar etkilenmez.`) }))) return;
            try { await api(`/api/library/ai/results/${x.id}`, null, "DELETE"); load(); } catch (err) { toast("err", err.message); }
          });
          return el("tr", {}, el("td", { text: t(KIND[x.kind]) + (x.partial ? " · " + t("yarım") : "") }), el("td", {}, open),
            el("td", { class: "num", text: nf.format(x.works) }), el("td", { text: x.model || "" }), el("td", { text: when(x.created_at) }), el("td", {}, del));
        })))));
    };
    load();
  }

  // --- 4.5.2 başlık ve özet çevirisi (kayıt ayrıntısı > Bilgiler > Özet) ---
  const TR_NOTE = "Yapay zekâ çevirisidir: özgün metnin yerine geçmez. Alıntı yapmadan ya da kullanmadan önce özgün metinle karşılaştırın.";
  const TR_FLAG = { number: "Sayılar özgün metinle uyuşmuyor", length: "Çeviri özgün metinden çok kısa ya da uzun: eksik olabilir", same: "Çevrilmemiş görünüyor" };
  function abstractSection(rec, abstract) {
    const body = el("div", {}, el("p", { class: "abstract", text: abstract }));
    const seg = el("div", { class: "seg lai-seg", role: "group", "aria-label": t("Özetin gösterilen dili"), hidden: true });
    const tools = el("div", { class: "lai-bar lai-tr-bar" });
    const status = el("div", { hidden: true, role: "status" });
    let tr = null, mode = "orig";
    const draw = () => {
      for (const b of seg.children) b.setAttribute("aria-pressed", String(b.dataset.mode === mode));
      if (mode === "orig" || !tr?.translation) { body.replaceChildren(el("p", { class: "abstract", text: abstract })); return; }
      const x = tr.translation;
      body.replaceChildren(el("div", { class: "lai-tr" },
        x.title ? el("p", { class: "lai-tr-title", text: x.title }) : null,
        el("p", { class: "abstract", text: x.abstract || t("(özet çevrilmedi)") }),
        (x.flags || []).length ? el("p", {}, ...x.flags.map((f) => el("span", { class: "mini-tag warn", text: "⚠ " + t(TR_FLAG[f] || f) }))) : null,
        tr.stale ? el("p", { class: "msg warn", text: t("Özgün başlık ya da özet çeviriden sonra değişti: yeniden çevirin.") }) : null,
        el("p", { class: "hint", text: t(`${x.provider || ""} · ${x.model || ""} · ${when(x.created_at)}`) }),
        aiCheckNote(TR_NOTE)));
    };
    for (const [m, label] of [["orig", "Özgün"], ["tr", "Türkçe"]]) {
      const b = el("button", { type: "button", "data-mode": m, text: t(label) });
      b.addEventListener("click", () => { mode = m; draw(); });
      seg.append(b);
    }
    const go = el("button", { type: "button", class: "ghost small", text: t("Türkçeye çevir") });
    const del = el("button", { type: "button", class: "link small", text: t("Çeviriyi sil"), hidden: true });
    const load = async () => {
      try { tr = await api(`/api/library/translation?record_id=${rec.id}`); } catch { tr = null; }
      const has = !!tr?.translation;
      seg.hidden = !has; del.hidden = !has;
      go.hidden = !!tr?.turkish || (has && !tr.stale);
      go.textContent = t(has ? "Yeniden çevir" : "Türkçeye çevir");
      if (!has) mode = "orig";
      draw();
    };
    go.addEventListener("click", async () => {
      go.disabled = true; status.hidden = true;
      try {
        const r = await api("/api/library/ai/translate", { ids: [rec.id] });
        const fin = await followTaskBox(r.task, status);
        if (fin?.state === "done" && fin.result?.translated) { mode = "tr"; status.hidden = true; }
        else { status.hidden = false; status.className = `msg ${fin?.state === "done" ? "" : "err"}`; status.textContent = t(fin?.error || fin?.result?.summary || "İşlem tamamlanamadı."); }
        await load();
      } catch (err) { status.hidden = false; status.className = "msg err"; status.textContent = err.message; }
      go.disabled = false;
    });
    del.addEventListener("click", async () => {
      if (!(await confirmDialog({ title: t("Çeviriyi sil"), danger: true, confirmText: t("Sil"), message: t("Bu eserin Türkçe çevirisi silinecek. Özgün başlık ve özet etkilenmez.") }))) return;
      try { await api(`/api/library/translation?record_id=${rec.id}`, null, "DELETE"); await load(); } catch (err) { toast("err", err.message); }
    });
    tools.append(seg, go, del);
    load();
    return el("div", { class: "lai-abstract" },
      el("div", { class: "lai-abs-head" }, el("p", { class: "section-title", text: t("Özet") }), tools), status, body);
  }

  async function translateDialog(ids) {
    const status = el("div", { hidden: true, role: "status" });
    const run = el("button", { type: "button", text: t("Çeviriyi başlat") });
    const d = dialog("Seçilenleri Türkçeye çevir", scope(ids),
      el("p", { class: "hint", text: t("İşaretli eserlerin başlığı ve özeti (en uzun özetli kaydından, düzeltmeler dahil) Türkçeye çevrilir. Çeviri özgün metnin yerine geçmez, ayrı saklanır; kayıt ayrıntısında Özgün / Türkçe arasında geçilir. Dili zaten Türkçe olan ve çevirisi güncel olan eserler atlanır. Sayılar ve uzunluk kodla denetlenir. En çok 500 eser.") }),
      status);
    d.foot.append(run);
    run.addEventListener("click", async () => {
      run.disabled = true; status.hidden = true;
      try {
        const r = await api("/api/library/ai/translate", { ids });
        const fin = await followTaskBox(r.task, status);
        status.hidden = false;
        status.className = `msg ${fin?.state === "done" ? "ok" : "err"}`;
        status.textContent = t(fin?.error || fin?.result?.summary || "İşlem tamamlanamadı.");
        if (fin?.state === "done") run.hidden = true;
      } catch (err) { status.hidden = false; status.className = "msg err"; status.textContent = err.message; }
      run.disabled = false;
    });
  }

  // --- 4.5.2 anlamsal arama ve benzer eserler ---
  const SEM_NOTE = "Yapay zekâ sıralamasıdır: benzerlik puanı anlam yakınlığının tahminidir, ilgililik kararı değildir. Sonuçları başlık ve özetinden kontrol edin.";
  const pct = (x) => new Intl.NumberFormat(LOCALE, { style: "percent", maximumFractionDigits: 0 }).format(x);
  function hitList(items, onOpen) {
    if (!items.length) return el("p", { class: "empty-note", text: t("Sonuç yok.") });
    return el("ol", { class: "lai-hits" }, ...items.map((x) => {
      const a = el("button", { type: "button", class: "link", text: x.title || t("(başlıksız)") });
      a.addEventListener("click", () => onOpen(x.record_id));
      return el("li", {},
        el("span", { class: "lai-score", title: t("Benzerlik (kosinüs)"), text: pct(x.score) }),
        el("div", {}, a, el("span", { class: "hint", text: [x.year, x.container, x.sparse ? t("yalnızca başlık") : ""].filter(Boolean).join(" · ") })));
    }));
  }

  function similarSection(rec, onOpen) {
    const box = el("div", { class: "lai-sim" });
    const go = el("button", { type: "button", class: "ghost small", text: t("Benzer eserleri bul") });
    const status = el("div", { hidden: true, role: "status" });
    go.addEventListener("click", async () => {
      go.disabled = true; status.hidden = true;
      box.replaceChildren(bookLoader(t("Aranıyor…")));
      try {
        const r = await api(`/api/library/semantic/similar?record_id=${rec.id}&limit=10`);
        box.replaceChildren(
          el("p", { class: "hint", text: t(`Anlamsal dizindeki ${nf.format(r.indexed)} eser arasında · ${r.provider} · ${r.model}`) }),
          hitList(r.items, onOpen), r.items.length ? aiCheckNote(SEM_NOTE) : null);
      } catch (err) { box.replaceChildren(); status.hidden = false; status.className = "msg err"; status.textContent = err.message; }
      go.disabled = false;
    });
    return el("div", { class: "lai-panel" },
      el("p", { class: "section-title", text: t("Benzer eserler") }),
      el("p", { class: "hint", text: t("Bu esere anlam bakımından en yakın eserler (başlık, konular, özet ve tam metnin başı gömme modeliyle karşılaştırılır). Yalnızca anlamsal dizine eklenmiş eserler arasında aranır: Araçlar > Anlamsal arama.") }),
      el("div", { class: "lai-bar" }, go), status, box);
  }

  async function semanticDialog({ ids, filter, total, onOpen }) {
    const q = el("input", { id: "laiSemQ", type: "search", maxlength: 1000, placeholder: t("ör. erken uyarı skorlarıyla sepsis mortalitesinin tahmini") });
    const go = el("button", { type: "button", text: t("Ara") });
    const info = el("p", { class: "hint", text: t("Yükleniyor…") });
    const status = el("div", { hidden: true, role: "status" });
    const out = el("div", { class: "lai-out" });
    const idxStatus = el("div", { hidden: true, role: "status" });
    const addSel = el("button", { type: "button", class: "secondary small", text: t(`İşaretlileri dizine ekle (${nf.format(ids.length)})`), disabled: !ids.length });
    const addList = el("button", { type: "button", class: "secondary small", text: t(`Listedekileri dizine ekle (${nf.format(total)})`), disabled: !total });
    let st = {};
    const refresh = async () => {
      try { st = await api("/api/library/semantic/state"); } catch (err) { info.textContent = err.message; return; }
      info.textContent = st.model
        ? t(`Dizinde ${nf.format(st.indexed)} eser · ${st.provider} · ${st.model}`)
        : t("Gömme modeli seçilmemiş: Admin > Ayarlar > Yapay zekâ > Görev yönlendirme'de “Kütüphane: anlamsal arama” satırına bir gömme modeli (Ollama: bge-m3) seçin.");
      addList.disabled = !total || total > (st.max_index || 50000);
      addList.title = total > (st.max_index || 50000) ? t(`Bir seferde en çok ${nf.format(st.max_index || 50000)} eser: süzgeci daraltın.`) : "";
    };
    const index = async (body) => {
      addSel.disabled = addList.disabled = true; idxStatus.hidden = true;
      try {
        const r = await api("/api/library/semantic/index", body);
        const fin = await followTaskBox(r.task, idxStatus);
        idxStatus.hidden = false;
        idxStatus.className = `msg ${fin?.state === "done" ? "ok" : "err"}`;
        idxStatus.textContent = t(fin?.error || fin?.result?.summary || "İşlem tamamlanamadı.");
      } catch (err) { idxStatus.hidden = false; idxStatus.className = "msg err"; idxStatus.textContent = err.message; }
      addSel.disabled = !ids.length;
      await refresh();
    };
    addSel.addEventListener("click", () => index({ ids }));
    addList.addEventListener("click", () => index({ filter }));
    const search = async () => {
      if (q.value.trim().length < 3) { status.hidden = false; status.className = "msg err"; status.textContent = t("Ne aradığınızı birkaç kelimeyle yazın."); return; }
      go.disabled = true; status.hidden = true;
      out.replaceChildren(bookLoader(t("Aranıyor…")));
      try {
        const r = await api(`/api/library/semantic?q=${encodeURIComponent(q.value.trim())}&limit=50`);
        out.replaceChildren(
          el("p", { class: "hint", text: t(`En yakın ${nf.format(r.items.length)} eser (dizindeki ${nf.format(r.indexed)} eser arasında). Başlığa tıklayınca ayrıntısı açılır.`) }),
          hitList(r.items, (id) => { d.done(); onOpen(id); }), aiCheckNote(SEM_NOTE));
      } catch (err) { out.replaceChildren(); status.hidden = false; status.className = "msg err"; status.textContent = err.message; }
      go.disabled = false;
    };
    go.addEventListener("click", search);
    q.addEventListener("keydown", (e) => { if (e.key === "Enter") { e.preventDefault(); search(); } });
    const d = dialog("Anlamsal arama",
      el("p", { class: "hint", text: t("Kelime eşleşmesi yerine anlam benzerliğiyle arar: aradığınızı kendi cümlelerinizle (Türkçe ya da İngilizce) yazın. Eserlerin başlığı, konu terimleri, özeti ve tam metninin başı gömme modeliyle vektöre çevrilir; arama yalnızca dizine eklediğiniz eserler arasında yapılır. Arama metni dışında sağlayıcıya veri gitmez (dizine eklerken eserlerin metni gider).") }),
      el("div", { class: "lai-bar lai-sem-bar" }, q, go), status,
      el("details", { class: "lai-index" }, el("summary", {}, info),
        el("p", { class: "hint", text: t("Dizin, eser metni değişmedikçe yeniden hesaplanmaz; aynı eser yeniden eklenirse atlanır. Bütün veritabanı yerine çalıştığınız konuyu ekleyin (bir arama, araştırma ya da süzgeç).") }),
        el("div", { class: "lai-bar" }, addSel, addList), idxStatus),
      out);
    await refresh();
    q.focus();
  }

  return { summarySection, extractDialog, reportDialog, resultsDialog, abstractSection, translateDialog, similarSection, semanticDialog };
})();
