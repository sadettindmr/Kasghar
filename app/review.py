"""Literatür taraması raporu: PRISMA 2020 akışı, PRISMA-S arama stratejisi, PROSPERO protokolü (api_multi)."""

from __future__ import annotations

# --------------------------------------------------------------------------- #
# Literatür taraması raporu: PRISMA 2020 akışı, PRISMA-S arama stratejisi, PROSPERO protokolü
# --------------------------------------------------------------------------- #
LANG_NAMES = {"en": "İngilizce", "tr": "Türkçe", "de": "Almanca", "fr": "Fransızca", "es": "İspanyolca"}
REVIEW_KINDS = {"systematic": "Sistematik derleme", "scoping": "Kapsam derlemesi", "narrative": "Anlatı derlemesi",
                "prediction": "Tahmin modeli derlemesi"}
FIELDS = {"title_abstract": "Başlık ve özet", "title": "Yalnızca başlık", "all": "Tüm alanlar"}


def _criteria_lines(crit: dict, labels: dict) -> list[str]:
    import pubtypes
    out = [f"Aranan alan: {FIELDS.get(crit.get('field'), crit.get('field') or '—')}"]
    if crit.get("language"):
        out.append(f"{labels['language']}: {LANG_NAMES.get(crit['language'], crit['language'])}")
    if crit.get("types"):
        out.append(f"{labels['types']}: " + ", ".join(pubtypes.TYPES.get(k, (k,))[0] for k in crit["types"]))
    for k in ("exclude_preprints", "exclude_retracted", "require_abstract", "open_access", "humans"):
        if crit.get(k):
            out.append(labels[k])
    if crit.get("min_citations"):
        out.append(f"{labels['min_citations']}: {crit['min_citations']}")
    return out


ID_KINDS = "DOI, PMID, PMCID, OpenAlex kimliği, ClinicalTrials.gov NCT numarası"
_num = lambda x: f"{int(x or 0):,}".replace(",", ".")


def multi_prisma(row: dict, labels: dict, merge: dict | None) -> dict:
    """3.1.3 Literatür taramasının PRISMA 2020 aşamaları, taramada gerçekten uygulanan işlemlerden: Belirleme =
    kaynak aramaları; taramadan önce çıkarılan = kimlikle birleştirilen mükerrer kayıtlar (aynı kaynakta tekrar /
    birden çok kaynakta bulunan) ve (ölçüt seçildiyse) otomasyonla uygun değil olarak işaretlenen eserler; Tarama =
    kalan tekil eserler. Benzer başlıklı olası mükerrerler çıkarılmaz (elle incelenir). Sonraki aşamalar (başlık /
    özet, tam metin, dahil etme) literatür taramasında yapılmaz."""
    body, s = row["params"], row.get("summary") or {}
    p, m = s.get("prisma") or {}, merge or {}
    dup, auto = int(p.get("duplicates_removed") or 0), int(p.get("excluded_automation") or 0)
    post = sorted({k for x in s.get("sources") or [] for k in ((x.get("plan") or {}).get("post") or [])})
    strat = s.get("strategy") or []
    dates = sorted(str(x.get("searched_at"))[:10] for x in strat if x.get("searched_at"))
    multi = sum(n for k, n in (m.get("by_sources") or {}).items() if int(k) > 1)
    return {
        "query": body.get("keywords"), "field": FIELDS.get((body.get("criteria") or {}).get("field"), "Başlık ve özet"),
        "years": f"{body.get('from_year') or '…'}–{body.get('to_year') or '…'}" if body.get("from_year") or body.get("to_year") else "sınırsız",
        "search_dates": [dates[0], dates[-1]] if dates else [str(row.get("created_at"))[:10]] * 2,
        "databases": [x["name"] for x in s.get("sources") or []],
        "identified": int(p.get("identified") or 0), "by_source": p.get("by_source") or {},
        "results_by_source": {x["name"]: x.get("total") for x in s.get("sources") or []},
        "incomplete_sources": [x["name"] for x in s.get("sources") or []
                               if x.get("state") not in (None, "done") or x.get("truncated")
                               or ((x.get("total") or 0) - (x.get("fetched") or 0)) > max(1, (x.get("total") or 0) * 0.01)],
        "duplicates": dup, "within_source": m.get("within_source"), "cross_source": m.get("cross_source"),
        # 3.1.3 öncesi taramalarda birleştirme istatistikleri bugünkü kayıtlardan: toplam özetteki sayıdan farklı olabilir
        "merge_current": bool(m) and (m.get("within_source") or 0) + (m.get("cross_source") or 0) != dup,
        "unique_works": int(p.get("unique_works") if p.get("unique_works") is not None else p.get("identified", 0) - dup),
        "in_multiple_sources": multi, "by_sources": m.get("by_sources") or {},
        "possible_duplicates": int(p.get("duplicate_suggestions") or 0),
        "automation_applied": bool(post), "automation_criteria": [labels.get(k, k) for k in post],
        "automation": auto, "automation_reasons": {labels.get(k, k): v for k, v in (p.get("excluded_by_reason") or {}).items()},
        "removed_total": dup + auto, "screened": int(p.get("screened") or 0),
        "manually_included": int(p.get("manually_included") or 0),
        "tag": s.get("tag"), "tagged": s.get("tagged"), "research_linked": bool(body.get("research_id")),
    }


def multi_report_text(f: dict) -> str:
    """Kasghar'ın sayılardan hazırladığı rapor metni (Türkçe; yöntem ve bulgular, PRISMA 2020 belirleme aşaması)."""
    n = _num
    a, b = f["search_dates"]
    when = f"{a} tarihinde" if a == b else f"{a} ile {b} arasında"
    per = "; ".join(f"{k} {n(v)}" for k, v in f["by_source"].items())
    out = [f"Arama {when} {len(f['databases'])} veritabanında ({', '.join(f['databases'])}) aynı sorguyla yapıldı: "
           f"“{f['query']}” (aranan alan: {f['field'].lower()}; yayın yılı: {f['years']}). Sorgu her veritabanının "
           "söz dizimine çevrildi; gönderilen sorgular arama stratejisi tablosundadır."]
    s = f"Aramalar toplam {n(f['identified'])} kayıt belirledi ({per})."
    if f["incomplete_sources"]:
        s += f" Şu veritabanlarında sonuçların tamamı alınamadı: {', '.join(f['incomplete_sources'])}."
    out.append(s)
    s = (f"Aynı yayını tanımlayan kimliği ({ID_KINDS}) taşıyan kayıtlar tek esere bağlandı; böylece {n(f['duplicates'])} "
         f"mükerrer kayıt çıkarıldı ve {n(f['unique_works'])} tekil eser kaldı.")
    if f.get("within_source") is not None and not f["merge_current"]:
        s += (f" Çıkarılan mükerrerlerin {n(f['cross_source'])} kaydı birden çok veritabanında bulunan eserlerin, "
              f"{n(f['within_source'])} kaydı aynı veritabanındaki tekrar kayıtlardır; {n(f['in_multiple_sources'])} eser "
              "en az iki veritabanında bulundu.")
    out.append(s)
    if f["possible_duplicates"]:
        out.append(f"Benzer başlık, ilk yazar ve yıl karşılaştırmasıyla {n(f['possible_duplicates'])} olası mükerrer çift "
                   "bulundu; bunlar otomatik çıkarılmadı, elle incelenmeleri gerekir.")
    if f["automation_applied"]:
        r = "; ".join(f"{k}: {n(v)}" for k, v in f["automation_reasons"].items())
        out.append(f"Veritabanlarının kendi aramalarında uygulayamadığı ölçütler ({', '.join(f['automation_criteria'])}) "
                   f"eser düzeyinde uygulandı ve {n(f['automation'])} eser otomasyonla uygun değil olarak işaretlendi"
                   + (f" ({r})" if r else "") + ".")
    out.append(f"Taramadan önce toplam {n(f['removed_total'])} kayıt çıkarıldı; {n(f['screened'])} kayıt başlık ve özet "
               "taramasına alındı" + (f" (elle dahil edilen {n(f['manually_included'])} eser dahil)" if f["manually_included"] else "")
               + ". Başlık / özet ve tam metin taraması ile dahil etme aşamaları bu raporun kapsamı dışındadır"
               + (" (bağlı araştırmanın adımlarında yapılır)." if f["research_linked"] else "."))
    return "\n\n".join(out)


def _paras(text: str) -> str:
    from html import escape as e
    return "".join(f"<p>{e(x.strip())}</p>" for x in (text or "").split("\n\n") if x.strip())


def multi_report_html(row: dict, labels: dict, version: str, merge: dict | None = None) -> str:
    from html import escape as e
    body, s = row["params"], row["summary"] or {}
    p, pros = s.get("prisma") or {}, body.get("prospero")
    f = multi_prisma(row, labels, merge)
    crit = body.get("criteria") or {}
    n = lambda x: f"{int(x or 0):,}".replace(",", ".")
    years = f"{body.get('from_year') or '…'}–{body.get('to_year') or '…'}" if body.get("from_year") or body.get("to_year") else "sınırsız"
    title = (pros or {}).get("title") or f"Literatür taraması #{row['id']}"
    date = lambda d: str(d)[:16].replace("T", " ") if d else "—"
    li = lambda items: "".join(f"<li>{e(str(x))}</li>" for x in items)
    dup_items = ""
    if f.get("within_source") is not None and not f["merge_current"]:
        dup_items = (f"<ul><li>birden çok veritabanında bulunan: {n(f['cross_source'])}</li>"
                     f"<li>aynı veritabanında tekrar: {n(f['within_source'])}</li></ul>")
    auto = (f"""<li>Otomasyonla uygun değil olarak işaretlenen (n = {n(f['automation'])})
      <ul>{li(f"{k}: {n(v)}" for k, v in f['automation_reasons'].items())}</ul></li>""" if f["automation_applied"]
            else "<li>Otomasyonla uygun değil olarak işaretlenen (n = 0) <small>· ölçüt uygulanmadı</small></li>")
    later = "bağlı araştırmanın adımlarında" if f["research_linked"] else "Araştırmalar sayfasında"
    flow = f"""
<div class="flow">
  <div class="lane">Belirleme<br><small>Identification</small></div>
  <div class="box">Veritabanlarından belirlenen kayıtlar<br><b>(n = {n(f['identified'])})</b>
    <ul>{li(f"{k}: {n(v)}" for k, v in f['by_source'].items())}</ul></div>
  <div class="box">Taramadan önce çıkarılan kayıtlar <b>(n = {n(f['removed_total'])})</b>:<ul>
    <li>Mükerrer kayıtlar (n = {n(f['duplicates'])}) <small>· aynı kimlikle tek esere bağlanan</small>{dup_items}</li>
    {auto}
    <li>Başka nedenlerle çıkarılan (n = 0)</li></ul>
    {f"<p><small>Benzer başlıklı olası mükerrer çift: {n(f['possible_duplicates'])} (çıkarılmadı; elle incelenir)</small></p>" if f['possible_duplicates'] else ""}</div>
  <div class="lane">Tarama<br><small>Screening</small></div>
  <div class="box">Taranacak kayıtlar (tekil eser)<br><b>(n = {n(f['screened'])})</b>
    {f"<p><small>Elle dahil edilen: {n(f['manually_included'])}</small></p>" if f['manually_included'] else ""}</div>
  <div class="box todo">Dışlanan kayıtlar (n = …)<br><small>başlık / özet taraması {later}</small></div>
  <div class="lane"></div>
  <div class="box todo">Tam metni istenen raporlar (n = …)</div>
  <div class="box todo">Erişilemeyen raporlar (n = …)</div>
  <div class="lane"></div>
  <div class="box todo">Uygunluğu değerlendirilen raporlar (n = …)</div>
  <div class="box todo">Dışlanan raporlar ve gerekçeleri (n = …)</div>
  <div class="lane">Dahil edilen<br><small>Included</small></div>
  <div class="box todo">Derlemeye dahil edilen çalışmalar (n = …)</div>
  <div></div>
</div>
<p class="note">Düz çizgili kutular bu literatür taramasında uygulanan işlemlerin sonuçlarıdır; kesikli kutular eleme (başlık/özet
ve tam metin) sırasında doldurulur. Akış, PRISMA 2020 şablonunun "yalnızca veritabanları ve kayıtlar" sürümünü izler
(Page ve ark., BMJ 2021;372:n71).</p>"""
    steps = [("Sonuç sayıları", "Sorgu her veritabanının söz dizimine çevrildi ve sonuç sayıları paralel alındı.",
              "; ".join(f"{k}: {n(v)}" for k, v in f["results_by_source"].items())),
             ("Veritabanlarından alma", "Her veritabanı için ayrı arama; tüm sonuçlar Kasghar veritabanına yazıldı.",
              f"{n(f['identified'])} kayıt" + (f"; tamamı alınamayan: {', '.join(f['incomplete_sources'])}" if f["incomplete_sources"] else "")),
             ("Eserlerin eşitlenmesi (birleştirme)", f"Aynı kimliği ({ID_KINDS}) taşıyan kayıtlar tek esere bağlandı.",
              f"{n(f['identified'])} kayıt → {n(f['unique_works'])} tekil eser ({n(f['duplicates'])} mükerrer)"),
             ("Mükerrer kayıt taraması", "Yeni kayıtlar tüm veritabanıyla normalleştirilmiş başlık, ilk yazar ve yıl üzerinden karşılaştırıldı; bulunan çiftler öneridir, çıkarılmaz.",
              f"{n(f['possible_duplicates'])} olası mükerrer çift"),
             ("Ölçütlere göre eleme", "Veritabanında uygulanamayan ölçütler eser düzeyinde uygulandı.",
              f"{n(f['automation'])} eser dışlandı" if f["automation_applied"] else "uygulanmadı (eser düzeyinde uygulanacak ölçüt yok)"),
             ("Etiketleme", "Taranacak eserlere çalışma etiketi eklendi.",
              f"“{f['tag']}”: {n(f['tagged'])} eser" if f["tag"] else "uygulanmadı (etiket girilmedi)"),
             ("Özet", "PRISMA sayıları, kaynak tablosu ve birleştirme istatistikleri hesaplandı.", f"{n(f['screened'])} kayıt taramaya")]
    ops = "<ol class='ops'>" + "".join(f"<li><b>{e(a)}</b> · {e(c)}<br><small>{e(b)}</small></li>" for a, b, c in steps) + "</ol>"
    merge_html = ""
    if f.get("within_source") is not None:
        dist = "".join(f"<tr><td>{e(k)} veritabanında</td><td class='num'>{n(v)}</td></tr>"
                       for k, v in sorted(f["by_sources"].items(), key=lambda x: int(x[0])))
        names = {x["id"]: x["name"] for x in s.get("sources") or []}
        pairs = "".join(f"<tr><td>{e(names.get(x['a'], x['a']))} ∩ {e(names.get(x['b'], x['b']))}</td><td class='num'>{n(x['n'])}</td></tr>"
                        for x in sorted((merge or {}).get("pairs") or [], key=lambda x: -x["n"]))
        merge_html = f"""<h3>Kaynakların birleştirilmesi</h3>
<table class="kv"><tbody>
<tr><th>Veritabanlarından belirlenen kayıt</th><td class="num">{n((merge or {}).get('records'))}</td></tr>
<tr><th>Tekil eser (birleştirmeden sonra)</th><td class="num">{n((merge or {}).get('unique_works'))}</td></tr>
<tr><th>Mükerrer: birden çok veritabanında bulunan eserlerin fazla kayıtları</th><td class="num">{n(f['cross_source'])}</td></tr>
<tr><th>Mükerrer: aynı veritabanında aynı eserin tekrar kayıtları</th><td class="num">{n(f['within_source'])}</td></tr>
<tr><th>En az iki veritabanında bulunan eser</th><td class="num">{n(f['in_multiple_sources'])}</td></tr>
</tbody></table>
<div class="cols"><div><h4>Eserin bulunduğu veritabanı sayısı</h4><table><tbody>{dist}</tbody></table></div>
<div><h4>İki veritabanında ortak eser</h4><div class="scroll-y"><table><tbody>{pairs or '<tr><td>—</td></tr>'}</tbody></table></div></div></div>
{"<p class='note'>Bu tarama 3.1.3'ten önce yapıldı: birleştirme istatistikleri bugünkü kayıtlardan hesaplandı, akış şemasındaki sayılardan farklı olabilir.</p>" if f['merge_current'] else ""}"""
    ai = s.get("ai_report") or {}
    ai_html = (f"""<h2>Rapor metni (yapay zekâ)</h2>{_paras(ai['text'])}
<p class="note">{e(ai.get('provider') or '')} · {e(ai.get('model') or '')} · {date(ai.get('at'))}. Yapay zekâ metni yalnızca bu raporun
sayılarından yazdı (kayıt verisi gönderilmedi); yayımlamadan önce sayıları akış şemasıyla karşılaştırın.</p>""" if ai.get("text") else "")
    text_html = f"<h2>Rapor metni (Kasghar)</h2>{_paras(multi_report_text(f))}"
    strat = "".join(f"""<tr><td><b>{e(x['name'])}</b><br><small>{e(x.get('interface') or '')}</small></td>
      <td>{date(x.get('searched_at'))}{('<br><small>yeniden indirildi: ' + date(x['refetched_at']) + '</small>') if x.get('refetched_at') else ''}</td><td><code>{e(x.get('query') or '')}</code></td>
      <td>{e(x.get('years') or 'sınırsız')}{('; ' + e(', '.join(x['native']))) if x.get('native') else ''}</td>
      <td>{e(', '.join(x.get('post') or [])) or '—'}</td><td>{e(', '.join(x.get('unsupported') or [])) or '—'}</td>
      <td class="num">{n(x.get('results'))}</td><td class="num">{n(x.get('retrieved'))}</td></tr>""" for x in s.get("strategy") or [])
    strategy = f"""<div class="scroll"><table><thead><tr><th>Veritabanı / arayüz</th><th>Arama tarihi</th><th>Gönderilen sorgu</th>
      <th>Kaynakta uygulanan sınırlamalar</th><th>Kasghar'da eser düzeyinde uygulanan</th><th>Uygulanamayan</th>
      <th>Sonuç</th><th>Alınan</th></tr></thead><tbody>{strat or '<tr><td colspan="8">Strateji kaydı yok (1.6.0 öncesi arama).</td></tr>'}</tbody></table></div>"""
    pt = s.get("prisma_table") or {}
    sources_table = ""
    if pt.get("rows"):
        span = lambda a, b: date(a) if not b or str(a)[:10] == str(b)[:10] else f"{date(a)} – {date(b)}"
        trs = "".join(f"""<tr><td><b>{e(x['name'])}</b></td><td>{e(x.get('keywords') or '')}<br><code>{e(x.get('query') or '')}</code></td>
      <td>{e(x.get('years') or 'sınırsız')}</td><td>{span(x.get('started'), x.get('finished'))}</td>
      <td class="num">{n(x.get('results'))}</td><td class="num">{n(x.get('saved'))}{('<br><small>' + n(x['extra']) + ' kayıt önceki indirmeden</small>') if x.get('extra') else ''}</td><td class="num">{n(x.get('duplicates'))}</td>
      <td class="num">{n(x.get('kept'))}</td><td class="num">{n(x.get('only_here'))}</td></tr>""" for x in pt["rows"])
        t = pt.get("total") or {}
        sources_table = f"""<h3>Kaynaklara göre arama ve mükerrer eleme</h3>
<div class="scroll"><table><thead><tr><th>Kaynak</th><th>Aranan terim / gönderilen sorgu</th><th>Yayın yılı</th><th>Arama zamanı</th>
  <th>Kaynaktaki sonuç</th><th>Veritabanına yazılan</th><th>Mükerrer elenen</th><th>Mükerrer elemesinden sonra kalan</th>
  <th>Yalnızca bu kaynakta</th></tr></thead><tbody>{trs}
<tr><th colspan="4">Toplam</th><th class="num">{n(t.get('results'))}</th><th class="num">{n(t.get('saved'))}</th>
  <th class="num">{n(t.get('duplicates'))}</th><th class="num">{n(t.get('kept'))}</th><th class="num">{n(t.get('only_here'))}</th></tr>
</tbody></table></div>
<p class="note">Mükerrer elemesinde kaynaklar tablodaki sırayla değerlendirildi: bir eser (aynı yayının farklı kayıtları) ilk
bulunduğu kaynağa sayılır, sonraki kaynaklardaki kayıtları ve aynı kaynaktaki tekrarları mükerrer olarak elenir. Kalanların
toplamı tekil eser sayısıdır.</p>
<p class="note"><b>Kolon açıklamaları</b></p>
<ul class="note">
  <li><b>Kaynaktaki sonuç:</b> Arama yapıldığında kaynağın bildirdiği sonuç sayısı.</li>
  <li><b>Veritabanına yazılan:</b> Aramaya bağlı tekil kayıt. Kaynak yeniden indirildiyse önceki indirmenin kayıtları da sayılır; sonuç sayısını aşabilir.</li>
  <li><b>Mükerrer elenen:</b> Yazılan − kalan: tablodaki daha önceki bir kaynakta bulunan eserlerin kayıtları ve aynı kaynakta aynı eserin tekrar kayıtları.</li>
  <li><b>Mükerrer elemesinden sonra kalan:</b> Tablodaki daha önceki kaynakların hiçbirinde bulunmayan eserler. Toplamı tekil eser sayısıdır. Kaynakların sırası değişirse satırlara dağılımı değişir, toplamı değişmez.</li>
  <li><b>Yalnızca bu kaynakta:</b> Diğer kaynakların hiçbirinde bulunmayan eserler: bu kaynak taranmasaydı kaybedilecek olanlar. Sıradan etkilenmez. Toplamı tekil eser sayısından küçüktür; aradaki fark en az iki kaynakta bulunan eserlerdir.</li>
</ul>"""
    prospero = ""
    if pros:
        rows = [("Derleme başlığı (Review title)", pros.get("title")),
                ("Derleme türü (Type of review)", REVIEW_KINDS.get(pros.get("review_type"), pros.get("review_type"))),
                ("PROSPERO kayıt numarası", pros.get("registration") or "henüz kayıtlı değil"),
                ("Araştırma sorusu / amaçlar (Review objectives)", pros.get("question")),
                ("Popülasyon — dahil (Population — Included)", pros.get("population")),
                ("Popülasyon — hariç (Population — Excluded)", pros.get("population_excluded")),
                ("Girişim / maruziyet — dahil (Intervention(s) or exposure(s) — Included)", pros.get("intervention")),
                ("Girişim / maruziyet — hariç (Intervention(s) or exposure(s) — Excluded)", pros.get("intervention_excluded")),
                ("Karşılaştırma — dahil (Comparator(s) or control(s) — Included)", pros.get("comparison")),
                ("Karşılaştırma — hariç (Comparator(s) or control(s) — Excluded)", pros.get("comparison_excluded")),
                ("Çalışma tasarımı — dahil (Study design — Included)", pros.get("study_design")),
                ("Çalışma tasarımı — hariç (Study design — Excluded)", pros.get("study_design_excluded")),
                ("Ana sonuçlar (Main outcomes)", pros.get("outcome")),
                ("Ek sonuçlar (Additional outcomes)", pros.get("outcome_additional")),
                ("Aranacak veritabanları ve tarihler (Searches)",
                 "; ".join(f"{x['name']} ({date(x.get('searched_at'))}"
                           + (f", yeniden indirildi {date(x['refetched_at'])}" if x.get("refetched_at") else "") + ")"
                           for x in s.get("strategy") or [])
                 + f"; yayın yılı: {years}"),
                ("Uygunluk ölçütleri (Eligibility criteria)", "; ".join(_criteria_lines(crit, labels)))]
        prospero = "<h2>PROSPERO protokol bilgileri</h2><table class='kv'>" + "".join(
            f"<tr><th>{e(k)}</th><td>{e(v or '—')}</td></tr>" for k, v in rows) + "</table>" \
            + f"<p class='note'>Protokolün anlık görüntüsü arama başlarken alındı ({date(row['created_at'])}); " \
              "sonradan yapılacak değişiklikler PROSPERO'da değişiklik (amendment) olarak bildirilmelidir.</p>"
    return f"""<!doctype html><html lang="tr"><head><meta charset="utf-8"><title>{e(title)} · PRISMA raporu</title>
<meta name="viewport" content="width=device-width, initial-scale=1">
<style>
body {{ font: 14px/1.5 system-ui, sans-serif; color: #1c2b29; margin: 24px auto; max-width: 1100px; padding: 0 16px; }}
h1 {{ font-size: 1.5rem; margin: 0 0 4px; }} h3 {{ font-size: 1rem; margin: 20px 0 8px; }} h2 {{ font-size: 1.15rem; margin: 28px 0 8px; border-bottom: 2px solid #0e7c66; padding-bottom: 4px; }}
.meta {{ color: #555; margin: 0 0 8px; }} code {{ font-size: .82rem; overflow-wrap: anywhere; }}
table {{ border-collapse: collapse; width: 100%; font-size: .86rem; }} th, td {{ border: 1px solid #c9d6d3; padding: 6px 8px; vertical-align: top; text-align: left; }}
.scroll {{ overflow-x: auto; }} .scroll table {{ min-width: 720px; }}
th {{ background: #eef5f3; }} td.num {{ text-align: right; white-space: nowrap; }} .kv th {{ width: 34%; }}
.flow {{ display: grid; grid-template-columns: minmax(70px, 110px) minmax(0, 1fr) minmax(0, 1fr); gap: 10px; align-items: stretch; }}
.lane {{ background: #0e7c66; color: #fff; border-radius: 8px; display: grid; place-items: center; text-align: center; font-weight: 700; padding: 6px; }}
.lane:empty {{ background: none; }}
.box {{ border: 1.5px solid #0e7c66; border-radius: 8px; padding: 8px 10px; }} .box ul {{ margin: 4px 0 0; padding-left: 18px; }}
.box.todo {{ border-style: dashed; color: #777; }} .note {{ color: #666; font-size: .8rem; }}
.ops {{ padding-left: 22px; display: grid; gap: 4px; }} h4 {{ font-size: .9rem; margin: 12px 0 6px; }}
.cols {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(260px, 1fr)); gap: 16px; }}
.scroll-y {{ max-height: 320px; overflow-y: auto; }}
@media print {{ body {{ margin: 0; }} h2 {{ break-after: avoid; }} .flow, table {{ break-inside: avoid; }} }}
</style></head><body>
<h1>{e(title)}</h1>
<p class="meta">Sorgu: <b>{e(body['keywords'])}</b> · yayın yılı {e(years)} · oluşturma {date(row['created_at'])} ·
tamamlanma {date(row.get('finished_at'))}{(' · etiket: ' + e(row['tag'])) if row.get('tag') else ''} · Kasghar {e(version)}</p>
{prospero}
<h2>PRISMA 2020 akış şeması</h2>{flow}
<h3>Uygulanan işlemler (sırasıyla)</h3>{ops}
{merge_html}
{sources_table}
<h2>Arama stratejisi (PRISMA-S)</h2>{strategy}
<h2>Uygunluk ölçütleri</h2><ul>{li(_criteria_lines(crit, labels))}</ul>
<p class="note">Kaynağın kendi aramasında uygulayamadığı ölçütler, tüm kayıtlar alınıp mükerrer kayıtlar birleştirildikten sonra
eser düzeyinde (eserin tüm kaynaklardaki bilgisi birleştirilerek) uygulandı; bilgisi olmayan eserler dışlanmadı.
Dışlanan eserler silinmedi; listesi Kasghar'da Literatür taraması sayfasından CSV olarak indirilebilir.</p>
{ai_html}
{text_html}
</body></html>"""
