// Araştırma sihirbazı (/research): araştırma listesi, adım listesi ve adım formları.
// Adım kuralları sunucuda (research.py): erişilebilirlik, tamamlama, sonraki adımları "güncellenmeli" yapma.
(() => {
  const params = new URLSearchParams(location.search);
  let pid = Number(params.get("p")) || null, stepKey = params.get("step") || null;
  let catalog = null, project = null, dirty = false;
  const fmtDate = (iso) => new Date(iso).toLocaleString(LOCALE, { dateStyle: "short", timeStyle: "short" });

  const STATE = {
    done: ["✓", "Tamamlandı"], draft: ["✎", "Taslak"], stale: ["!", "Güncellenmeli"], pending: ["", "Bekliyor"],
  };
  const DESIGN_INFO = {
    systematic: "Belirli bir soruya yanıt arayan, önceden tanımlı yöntemle yapılan kapsamlı literatür taraması (PRISMA 2020).",
    meta: "Sistematik derlemedeki çalışmaların sonuçlarının istatistiksel olarak birleştirilmesi.",
    prospective: "Katılımcıların bugünden ileriye doğru izlendiği özgün çalışma.",
    retrospective: "Geçmişte toplanmış kayıtların / verilerin incelendiği özgün çalışma.",
  };
  const STEP_HELP = {
    type: "Araştırmanın türü, hangi adımların uygulanacağını belirler: derlemede tarama, eleme ve PRISMA adımları; özgün çalışmada literatür ve referans havuzu adımları.",
    topic: "Araştırmanın konusu ve çalışma başlığı. Başlık sonradan değiştirilebilir; değişirse sonraki adımlar gözden geçirilmek üzere işaretlenir.",
    question: "Araştırma sorusu PICOTS bileşenleriyle yapılandırılır; dahil etme ve hariç tutma ölçütleri aramaların ve elemenin temelidir. Yıl, dil ve yayın türü ölçütleri h. Ön eleme adımında kullanılır.",
    keywords: "Her kavram (ör. popülasyon, müdahale, sonuç) için eş anlamlı terimleri ayrı satırlara yazın: bir grubun terimleri OR, gruplar AND ile birleştirilir. Oluşan sorgu Aramalar adımında Literatür taramasına aktarılacak.",
    search: "Araştırmanın eserleri bağlanan aramalardan gelir. Daha önce yapılmış aramaları, literatür taramalarını ve çalışmaları bağlayabilirsiniz (yeniden arama yapılmaz, kaynak kotası harcanmaz); yalnızca kapsanmayan kaynaklar için yeni literatür taraması başlatın.",
    merge: "Bağlı kümelerin nasıl birleştirileceğini seçin: birleşim (dahil), kesişim (yalnızca bu kümede de olanlar kalır) ya da fark (bu kümedekiler çıkarılır). Aynı yayının kayıtları tek eser sayılır. Tamamlayınca sonuç araştırmanın eserleri olur ve sayılar PRISMA için saklanır.",
  };
  Object.assign(STEP_HELP, {
    relations: "Yayın ilişkileri (B7): kaynakların bildirdiği ilişkiler okunur, düzeltme / geri çekme / endişe bildirimleri başlık kalıbı ve benzerliğiyle makalesine bağlanır. Kesin ilişkiler (çok yüksek benzerlik) otomatik onaylanır; protokole göre geri çekilmiş yayınlar havuzdan otomatik çıkarılır (PRISMA'da ayrı sayılır). Geri çekilmiş yayına bağlı yayınlar (ön baskı, başka sürüm, düzeltme) geri çekilmeden önce yayımlandıysa onunla birlikte çıkarılır; sonra yayımlananlar ve tarihi karşılaştırılamayanlar havuzda kalır, listelenir. Kesin bağlanamayan bildirimler (çözülemeyen kalıntı) listede; yapay zekâ isterseniz yalnızca bunlara sorulur. Ön baskı ↔ yayımlanmış sürüm eşleşmesi k. adımında.",
    ta_screen: "III. aşama: ön eleme ve anahtar kelime taramasından geçen eserleri başlık ve özetlerine göre tarayın. Her eser için Dahil, Belirsiz (tam metinde karar verilecek) ya da Hariç (nedenle) seçin; aramadaki terimler vurgulanır. Kararlar karar geçmişine yazılır ve PRISMA'da kullanılır.",
    fulltext: "Başlık-özet taramasında dahil ya da belirsiz kalan eserlerin tam metinleri: açık erişim kaynaklarından indirin, bulduğunuz PDF'leri klasörden ya da dosya seçerek eserlerle eşleştirip bağlayın (kesin eşleşmeler kendiliğinden), erişilemeyenlerin listesini CSV olarak alın; hiçbir yoldan bulunamayanları “Erişilemedi” işaretleyin (PRISMA: erişilemeyen raporlar). Bağlanan tam metinler tam metin taramasında ve sonraki analiz adımlarında kullanılır.",
    ft_screen: "IV. aşama: tam metni okunarak son karar. Hariç tutulanların nedeni PRISMA akış şemasında listelenir; konuyla ilgili derlemeleri “Konuyla ilgili derleme” nedeniyle ayrı sınıflandırın.",
    prisma: "PRISMA 2020 akış şeması araştırmanın adımlarındaki sayılardan dört aşamada çizilir: Tanımlama (veritabanları, mükerrerler), Tarama (ön eleme, anahtar kelime taraması, başlık-özet), Uygunluk (tam metin) ve Dahil etme. Hangi adımın hangi aşamaya yazıldığı ⓘ simgesinde. SVG ve CSV olarak indirilebilir.",
    sources: "Araştırmanın eserlerinin nereden geleceğini seçin: yeni bir literatür taraması, daha önce yapılmış aramalar ya da Kütüphane'deki araştırma kümeleri. Yeni tarama seçilmezse anahtar kelime adımı atlanır.",
    dedup: "Tam zenginleştirme ve mükerrer kayıtlar (B5 + B6; anahtar kelime taramasından sonra kalan küçük havuzda). 1) Tam zenginleştirme: eksik bilgili eserlere (özet, yazar, yıl, dergi, DOI) bütün kaynaklar sorulur, aynı kimliği taşıyan eserler birleşir ve h. ön elemenin ölçütleri yeni bilgilerle yeniden uygulanır (uymayanlar havuzdan çıkar; altın set korunur). 2) Mükerrer taraması: kesin eşleşenler (aynı başlık, yıl ve ilk yazar; dergi ve kimlik çelişmiyor) otomatik aynı esere bağlanır; kalan öneriler “aynı çalışma” olasılığıyla (Kütüphane'deki kararlarınızdan öğrenilen model) yüksek / orta / düşük bantlara ayrılır. Yüksek bandı topluca bağlayabilir, orta bandı yapay zekâya sorabilirsiniz; her bant için kararı siz onaylarsınız. 3) Ön baskı ↔ yayımlanmış sürüm: kesin eşleşmeler (çok yüksek benzerlik, aynı ilk yazar) otomatik onaylanır ve ön baskı havuzdan çıkar (PRISMA: mükerrer kayıt); diğer öneriler listede, isterseniz yapay zekâya sorulur. 4) Atıf sayıları: havuzdaki eserlerin güncel atıf sayısı OpenCitations Index'ten alınır (eser başına bir istek, dakikada en çok 180; 30 gün içinde sorulanlar atlanır; eserin atıf sayısı kaynakların sayısı ile bunun en büyüğü olur). Uzun sürerse “Atla” ile geçebilir, y. Kaynak puanlarında yalnızca puanlanan eserler için çalıştırabilirsiniz.",
    enrich_light: "Hafif tamamlama: yalnızca özeti olmayan eserlere, DOI / PMID ile toplu sorgularla (istek başına çok eser) özet aranır; ardından PMC ID Converter ile kimlikler tamamlanır ve aynı kimliği taşıyan eserler kendiliğinden birleşir. Anahtar kelime taraması özetsiz ilgili eserleri kaçırmasın diye bu adım taramadan önce gelir. Tekrar kuralları geçerlidir: metadata 24 saat (hiçbir kaynakta bulunamayan eserler 30 gün), kimlik 7 gün içinde denenen eserleri yeniden sormaz.",
    language: "Dil tespiti: yalnızca İngilizce yayınlar kullanılır. Kaynağın bildirdiği dili İngilizce olmayan eserler h. Ön elemede elenmiştir; bu adıma yalnızca kaynakta dili olmayan eserler girer. Önce fastText bu eserlerin dilini başlık ve özetten tespit eder (Taramayı başlat); isterseniz yapay zekâ modeliyle ya da yerleşik modellerle (MillID, Lingua) de taratırsınız. Her aracın sonucu bir oydur: Geçerli dil kararı bölümünde araçların güvenle uzlaştığı dile (öneri dili) ve uzlaşı düzeyine göre süzüp geçerli dili tek tek ya da toplu kaydedersiniz. Geçerli dili İngilizce dışında kaydedilen eserler adım tamamlanınca PRISMA'da Dil kalemine yazılır; karar verilmeyen eserler havuzda kalır.",
    edit: "Taramadan önceki son adım: eksik bilgileri satır içinde düzeltin ve ön elemede yılı / türü kesin olmayan eserler için isterseniz elle karar verin (kaynaktaki veri değişmez, düzeltmeler geri alınabilir). Tamamlayınca havuzun son hâli tarihli bir sürüm olarak dondurulur; başlık-özet taraması bu sürümle başlar.",
    topic_ai: "Konu benzerliği (yapay zekâ): anahtar kelime taramasından geçen her eserin başlığı ve özeti gömme modeliyle (Ollama'da bge-m3) vektöre çevrilir ve araştırma sorusundan kurulan konu metnine benzerliği hesaplanır. Dağılıma, örneklere ve doğrulama örneklemindeki işaretlerinize bakıp her aşama için bir eşik seçersiniz; eşiğe yakın eserleri isterseniz dil modeline PICOS öğeleri ve çalışma tipi için ayrı ayrı sorarsınız. Eşiğin altındakiler adımı tamamlarken onayınızla dışlanır (PRISMA, Tarama: Konu uygun değil); adımı tamamlamak kontrol noktası B'dir. Yapay zekâ karar vermez; adım atlanabilir.",
    topic_screen: "Anahtar kelime taraması (kontrol noktası A): d. adımdaki kavram gruplarının terimleri her eserin başlığında ve anahtar kelime / özetinde aranır. Zorunlu grupların hepsi eşleşen eser kalır; özeti olup bir zorunlu grubu hiç geçmeyen ve özeti olmayıp başlığında hiçbir grup geçmeyen eserler eleme adayıdır. Özeti olmayan kısmi eşleşmeleri ve (isterseniz başlığın konuya benzerliğiyle sıralanan) Bilgisiz eserlerin en benzer dilimini yapay zekâya sorabilirsiniz (öneriyi siz uygularsınız). Eleme adaylarından çekilen örneklemle kaçak denetimi yapılır (örneklem büyük modele de sorulabilir; ilgili eser çıkarsa yapay zekâ o eserlerden terim önerir); onaylayınca dışlananlar çalışma tablosundan çıkarılır ve PRISMA'da otomatik araçla dışlanan olarak sayılır.",
    ref_fulltext: "Eksik tam metinler: referans havuzunda tam metni olmayan kaynaklar listelenir. Bulduğunuz PDF'leri klasör ya da dosya olarak seçin veya araştırmanın tam metin klasörüne koyup tarayın; dosyalar DOI, PMID / PMCID ve başlıkla kaynaklarla eşleşir. Eşleşmeyen dosyalar için yapay zekâ önerisi alınabilir, öneriler onayınızla bağlanır. Bulunamayan kaynakları “Erişilemedi” işaretleyin; adım, her kaynak bulunmuş ya da işaretlenmiş olunca tamamlanır.",
    base_articles: "Base makaleler: makalenin dayandığı temel makalelerin PDF'lerini ekleyin. Makale Kütüphane'de varsa o kayda, yoksa PDF'ten oluşturulan yeni kayda bağlanır ve referans havuzuna “Base makale” rolüyle girer. Makale yazımında öncelikli kaynaktır. İsteğe bağlı.",
    ref_scores: "Kaynak puanları: havuzdaki her kaynağa konuya yakınlık ve önem puanı verilir (0–100). Makale yazımında kullanılacak kaynaklar bu puana göre seçilir; kaynakları “Her zaman kullan” ya da “Kullanma” ile sabitleyebilirsiniz.",
    writing_original: "Makale yazımı (araştırma makalesi): önce raporlama kılavuzunu (STROBE, TRIPOD+AI ya da CONSORT) seçip çalışma verisini kılavuzun maddelerine göre girin; istatistik çıktılarını ve tabloları CSV ya da metin dosyası olarak ekleyip ilgili bölüme atayın. Yöntem ve bulgular yalnızca bu verilerden yazılır, giriş ve tartışma kaynaklardan. Sonra kaynak sayısını ve kaynakça biçimini seçin; her bölüm taslaktır, düzenleyip onaylarsınız. Word (.docx) ya da Markdown olarak indirilir.",
    writing: "Makale yazımı (derleme): yazımdan önce kaynak sayısını ve kaynakça biçimini seçin. Makale belirlenen bölümlerle (Abstract, Introduction, Materials and Methods 2a–2i, Results 3a–3h, Discussion, Conclusions, References) yapay zekâyla bölüm bölüm yazılır; her bölüm taslaktır, düzenleyip onaylarsınız. Word (.docx) ya da Markdown olarak indirilir.",
    refpool: "Referans havuzu: makalede atıf yapılacak kaynaklar. Derlemede s. Tam metin taramasında dahil edilen çalışmalar kendiliğinden havuzdadır. Bunlara araştırmanın eserlerinden (tam metinde ayrılan konuyla ilgili derlemeler, konu benzerliğine göre sıralı eserler) ya da Kütüphane'den kaynak ekleyin ve her kaynağın makaledeki yerini (giriş, yöntem, tartışma) seçin. Havuz BibTeX, RIS gibi biçimlerde ya da APA, Vancouver gibi biçimlendirilmiş kaynakça olarak indirilir; makale yazımında atıflar bu havuzdan yapılır. Kütüphane'de olmayan bir kaynağı önce Kütüphane > İşlemler > İçe aktar ile ekleyin.",
    rob: "Yanlılık riski (PROBAST): dahil edilen her çalışmanın yanlılık riski ve uygulanabilirliği değerlendirilir. Varsayılan araç PROBAST+AI'dır (2025; regresyon ve yapay zekâ ile geliştirilen tahmin modelleri); PROBAST (2019) da seçilebilir. Her çalışma için türü (model geliştirme, değerlendirme ya da ikisi) seçin, dört alanın (katılımcılar ve veri kaynakları, yordayıcılar, sonuç, analiz) sinyal sorularını yanıtlayın, her alanı düşük / yüksek / belirsiz olarak değerlendirin; ilk üç alanda uygulanabilirliği de. Genel yargı kuralla hesaplanır. Sonuçlar tabloda (trafik ışığı) ve CSV'de; makale yazımında yanlılık riski bölümlerine ve Table 3'e girer.",
    charms: "Veri çıkarımı: s. Tam metin taramasında dahil edilen her eserden veri çıkarım formundaki bilgiler toplanır. Varsayılan form CHARMS'tır (tahmin modeli çalışmaları için 11 bölüm); genel forma geçebilir, alan ekleyip çıkarabilirsiniz. Değerleri tabloya elle girersiniz ya da yapay zekâya çıkartırsınız: Görev yönlendirme'deki CHARMS satırının üç modelinden biri seçilip çalıştırılır, her alan için değer ve tam metinden alıntı ister. Modellerin yanıtları ayrı saklanır ve yan yana karşılaştırılır; geçerli değer yalnızca sizin girdiğiniz ya da onayladığınız değerdir.",
    filter: "Ön eleme (aramalar birleştirildikten hemen sonra, en ucuz adım): önce Retraction Watch verisi güncellenir, sonra protokoldeki ölçütler tek kuralla sırayla uygulanır: geri çekilmiş yayınlar ve bildirimler → eserin yılı → kaynağın bildirdiği dil → güvenilir yayın türü → yalnızca ön baskı. Her basamakta kalan eser sayısı PRISMA için tutulur. Bilgisi kesin olmayan eser dışlanmaz. Adımı tamamlamak kontrol noktasıdır: onay penceresinde nedene göre sayılar, örnekler ve altın set gösterilir; onaylayınca dışlananlar çalışma tablosundan çıkarılır (karar geçmişinde kalır, “Dahil et” ile geri getirilebilir). Havuz erken küçülür: sonraki bütün adımlar kalan eserlerle çalışır.",
  });
  const KIND_LABEL = { multi: "Literatür taraması", search: "Arama", tag: "Etiket" };
  // f. Aramalar adımında bağlanabilen küme türleri: [grup, ad, açıklama]
  const GROUPS = [
    ["multi", "Literatür taraması", "Birçok kaynakta tek seferde yapılan arama"],
    ["search", "Tek kaynak araması", "Bir kaynakta yapılan arama"],
    ["import", "Dosyadan içe aktarma", "BibTeX, RIS, CSV… dosyaları"],
    ["collection", "Araştırma kümesi", "Kütüphane'de araştırma için işaretlenen eserler"],
  ];
  // küme türü → e. adımındaki kaynak türü
  const GROUP_TYPE = { multi: ["new", "existing"], search: ["existing"], import: ["existing"], collection: ["collection"], tag: ["existing"] };
  const SOURCE_DESC = {
    new: "Bu araştırma için yeni bir literatür taraması: anahtar kelimeler ve sorgu belirlenir, tarama seçilen kaynaklarda yapılır.",
    existing: "Daha önce yapılmış literatür taramaları (birçok kaynakta tek seferde), tek kaynak aramaları ve dosyadan içe aktarmalar. Yeniden arama yapılmaz.",
    collection: "Kütüphane'de “Araştırma kümesine ekle” ile işaretlediğiniz eser grupları.",
  };
  const GROUP_LABEL = { ...Object.fromEntries(GROUPS.map(([g, l]) => [g, l])), tag: "Kütüphane etiketi" };
  const GROUP_OF = (x) => x.group || (x.kind === "search" && (x.sources || [])[0] === "import" ? "import" : x.kind);
  const GROUP_HELP = {
    multi: "Bir literatür taramasını bağlayınca tüm kaynaklardaki sonuçları birlikte gelir; içindeki tek aramaları ayrıca bağlamayın.",
    search: "Araştırmanın sorgusuna en yakın aramalar üstte.",
    collection: "Kümeler Kütüphane'de oluşturulur: kayıtları işaretleyip (ya da süzüp) Araştırma kümesine ekle.",
  };
  const ROLE_LABEL = { union: "Birleşim (dahil)", intersect: "Kesişim", exclude: "Fark (çıkar)" };
  const years = (a, b) => (a || b ? `${a || "…"}–${b || "…"}` : t("tüm yıllar"));
  const PICOTS_LABELS = {
    population: ["P · Popülasyon / hasta grubu", "e.g. Adult ICU patients with suspected sepsis"],
    intervention: ["I · Müdahale / maruziyet", "e.g. Machine learning based early warning models"],
    comparison: ["C · Karşılaştırma", "e.g. Standard clinical scores (qSOFA, SIRS)"],
    outcome: ["O · Sonuç", "e.g. Early diagnosis of sepsis, mortality"],
    time: ["T · Zaman", "e.g. First 48 hours after admission"],
    setting: ["S · Ortam / çalışma türü", "e.g. Tertiary care hospitals"],
  };

  const LAST = "kasghar.research.last";   // menüden gelince son açılan araştırma açılır

  // --- kayıt ayrıntısı araştırma ekranından çıkmadan ---
  // Kütüphane kaydı bağlantıları (/library?record=…) geniş ekranda sağdan açılan bölmede, dar ekranda pencerede
  // Kütüphane'nin gömülü ayrıntı görünümüyle (/library?record=…&embed=1) açılır; Ctrl / ⌘ / orta tık yeni sekme.
  const REC_PANE_MIN = 1200;   // bu genişlikten itibaren yan bölme (araştırma adımı solda okunur kalır)
  let recView = null;          // { kind: "pane" | "dialog", node, frame, id, link }
  function closeRecord() {
    if (!recView) return;
    recView.link?.classList.remove("rs-rec-open");
    if (recView.kind === "dialog" && recView.node.open) recView.node.close();
    recView.node.remove();
    document.querySelector(".rs-app")?.classList.remove("rec-open");
    recView = null;
  }
  function openRecord(id, link = null) {
    const kind = innerWidth >= REC_PANE_MIN ? "pane" : "dialog";
    const src = `/library?record=${id}&embed=1`;
    recView?.link?.classList.remove("rs-rec-open");
    if (!recView || recView.kind !== kind) {
      closeRecord();
      const frame = el("iframe", { title: t("Kayıt ayrıntısı"), src });
      const title = el("b", { text: t("Kayıt ayrıntısı") });
      const full = el("a", { class: "button-link ghost-link small", href: `/library?record=${id}`, target: "_blank", rel: "noopener", text: t("Kütüphane'de aç ↗") });
      const close = el("button", { type: "button", class: "ghost small", "aria-label": t("Kapat"), text: "✕" });
      close.addEventListener("click", closeRecord);
      const head = el("div", { class: "rs-recpane-head" }, title, full, close);
      const node = kind === "pane" ? el("aside", { class: "rs-recpane", "aria-label": t("Kayıt ayrıntısı") }, head, frame)
        : el("dialog", { class: "rs-recdialog", "aria-label": t("Kayıt ayrıntısı") }, head, frame);
      const app = document.querySelector(".rs-app");
      if (kind === "pane" && app) { app.append(node); app.classList.add("rec-open"); } else document.body.append(node);
      if (kind === "dialog") {
        node.addEventListener("close", () => { if (recView?.node === node) { recView.link?.classList.remove("rs-rec-open"); node.remove(); recView = null; } });
        node.addEventListener("click", (e) => { if (e.target === node) node.close(); });
        node.showModal();
      }
      recView = { kind, node, frame, full, title };
    }
    if (recView.frame.getAttribute("src") !== src) recView.frame.setAttribute("src", src);
    recView.title.textContent = link?.textContent?.trim() || t("Kayıt ayrıntısı");
    recView.full.href = `/library?record=${id}`;
    recView.id = id; recView.link = link;
    link?.classList.add("rs-rec-open");
  }
  document.addEventListener("click", (e) => {
    const a = e.target.closest?.('a[href^="/library?record="]');
    if (!a || e.defaultPrevented || e.button !== 0 || e.ctrlKey || e.metaKey || e.shiftKey || e.altKey) return;
    const id = Number(new URL(a.href, location.href).searchParams.get("record"));
    if (!id || a.closest(".rs-recpane, .rs-recdialog")) return;
    e.preventDefault();
    openRecord(id, a);
  });
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && recView?.kind === "pane" && !document.querySelector("dialog[open]")) closeRecord();
  });
  // ekran daralınca / genişleyince açık kayıt uygun biçime geçer
  window.addEventListener("resize", () => {
    if (recView && (innerWidth >= REC_PANE_MIN) !== (recView.kind === "pane")) openRecord(recView.id, recView.link);
  });
  function setUrl() {
    try { if (pid) localStorage.setItem(LAST, String(pid)); else localStorage.removeItem(LAST); } catch {}
    const q = new URLSearchParams();
    if (pid) q.set("p", pid);
    if (pid && stepKey) q.set("step", stepKey);
    history.replaceState(null, "", "/research" + (q.toString() ? `?${q}` : ""));
  }
  const kindLabel = (p) => {
    const k = catalog?.kinds.find((x) => x.value === p.kind);
    const d = k?.designs.find((x) => x.value === p.design);
    return k ? `${t(k.label)}${d ? " · " + t(d.label) : ""}` : t("Tür seçilmedi");
  };

  // --- araştırma listesi ---
  async function loadList() {
    let list;
    try { list = await api("/api/research"); }
    catch (err) { $("projectList").replaceChildren(el("p", { class: "msg err", text: err.message })); return; }
    if (!list.length) {
      $("projectList").replaceChildren(el("p", { class: "hint", text: t("Henüz araştırma yok. + Yeni araştırma ile başlayın.") }));
      return;
    }
    $("projectList").replaceChildren(...list.map((x) => {
      const a = el("a", { href: `/research?p=${x.id}`, class: "net-item" + (x.id === pid ? " active" : "") },
        el("b", { text: x.name }),
        el("span", { class: "hint", text: `${kindLabel(x)} · ${t(`${x.done} / ${x.total} adım`)}` }),
        el("span", { class: "hint", text: x.current_title ? `${t("Sıradaki:")} ${t(x.current_title)}` : t("Hazır adımların hepsi tamamlandı") }));
      a.addEventListener("click", async (e) => { e.preventDefault(); if (await leaveOk()) openProject(x.id); });
      return a;
    }));
  }
  async function leaveOk() {
    if (!dirty) return true;
    return confirmDialog({ title: t("Kaydedilmemiş değişiklikler"), confirmText: t("Kaydetmeden çık"),
      message: t("Bu adımda kaydedilmemiş değişiklikler var. Kaydetmeden devam edilsin mi?") });
  }
  function openProject(id, step = null) {
    pid = id; stepKey = step; dirty = false;
    setUrl(); loadList(); render();
  }

  // --- araştırma görünümü ---
  async function render(data = null) {
    const view = $("projectView");
    if (!pid) return;
    if (!data && !project) view.replaceChildren(bookLoader(t("Araştırma yükleniyor…")));
    try { project = data || await api(`/api/research/${pid}`); }
    catch (err) {
      if (/bulunamadı/.test(err.message)) { pid = null; setUrl(); view.replaceChildren(el("p", { class: "empty-note", text: t("Soldan bir araştırma seçin.") })); return; }
      view.replaceChildren(el("p", { class: "msg err", text: err.message })); return;
    }
    const steps = project.steps;
    if (!stepKey || !steps.find((s) => s.key === stepKey)) stepKey = project.current || steps.find((s) => s.ready)?.key;
    setUrl();
    const rename = el("button", { type: "button", class: "link", text: t("✎ Adını değiştir") });
    rename.addEventListener("click", renameProject);
    const del = el("button", { type: "button", class: "link danger-link", text: t("Araştırmayı sil") });
    del.addEventListener("click", deleteProject);
    const sum = project.summary;
    const pct = sum.total ? Math.round((sum.done / sum.total) * 100) : 0;
    view.replaceChildren(...[
      el("div", { class: "study-head" },
        el("div", {}, el("h2", { text: project.name }),
          el("p", { class: "hint", text: `${kindLabel(project)} · ${t(`${sum.done} / ${sum.total} hazır adım tamamlandı`)}` })),
        el("div", { class: "study-actions" }, rename, del)),
      el("div", { class: "bar wiz-progress", title: `%${pct}` }, el("div", { style: `width:${pct}%` })),
      sum.stale ? staleNote(steps) : null,
      catchupBox(),
      el("div", { class: "wiz-panel", id: "wizPanel" })].filter(Boolean));
    // protokol özeti ve karar geçmişi her adımda sağ bölmede, "Araştırmanın durumu"nun altında
    sideExtra.replaceChildren(...[protocolCard(steps), historyBox(project.events)].filter(Boolean));
    // adımlar sol bölmede (araştırma listesinin altında), istatistikler sağ bölmede
    $("stepNavBox").replaceChildren(el("h3", { class: "section-title", text: t("Adımlar") }), stepNav(steps));
    renderPanel();
    loadStats();
  }

  // 4.3.4 artımlı işleme: sonradan eklenen aramaların eserleri geride kaldıkları hazırlık adımlarının onaylı
  // ölçütlerinden önizleme ve tek onayla geçer (sunucu: api_catchup)
  function catchupBox() {
    const box = el("div", { class: "rs-catchup" });
    const letter = (k) => project.steps.find((s) => s.key === k)?.letter || "";
    const intro = (st) => el("span", { text: t(`Sonradan eklenen ${nf.format(st.new)} eser hazırlık adımlarında geride kaldı (araştırma ${letter(st.last)}. adıma kadar ilerledi). Önizleme, tamamlanmış adımların onaylı ölçütlerini bu eserlere uygular; tek onayla kararlar yazılır.`) + " " });
    const draw = (st, pv) => {
      const prev = el("button", { type: "button", class: "secondary small", text: t(pv ? "Yeniden önizle" : "Yeni eserleri işle (önizle)") });
      prev.addEventListener("click", async () => {
        prev.disabled = true; prev.textContent = t("Hesaplanıyor…");
        try { draw(st, await api(`/api/research/${pid}/catchup/preview`, {})); }
        catch (err) { prev.disabled = false; prev.textContent = t("Yeni eserleri işle (önizle)"); toast("err", err.message); }
      });
      const parts = [el("p", {}, intro(st), prev)];
      if (pv) {
        const rows = pv.steps.flatMap((x) => {
          const det = [...Object.entries(x.reasons || {}).map(([k, n]) => el("div", { class: "hint", text: `${t(catalog.screen_reasons[k] || k)}: ${nf.format(n)}` })),
            x.gold_kept ? el("div", { class: "hint", text: t(`Altın setten havuzda tutulan: ${nf.format(x.gold_kept)}`) }) : null,
            x.note ? el("div", { class: "hint", text: t(x.note) + (x.pending ? " " + t(`(${nf.format(x.pending)} eser)`) : "") }) : null].filter(Boolean);
          return [el("tr", { class: det.length ? "has-det" : "" },
            el("td", { text: `${x.letter}. ${t(x.title)}` }),
            el("td", { class: "num", text: nf.format(x.before) }),
            el("td", { class: "num", text: x.auto ? nf.format(x.excluded) : "—" }),
            el("td", { class: "num", text: nf.format(x.after) })),
            det.length ? el("tr", { class: "rs-catchup-det" }, el("td", { colspan: 4 }, ...det)) : null].filter(Boolean);
        });
        parts.push(el("div", { class: "table-wrap" }, el("table", { class: "rs-catchup-table" },
          el("thead", {}, el("tr", {}, ...["Adım", "Önce", "Dışlanan", "Kalan"].map((h) => el("th", { text: t(h) })))),
          el("tbody", {}, ...rows))));
        pv.blocked.forEach((b) => parts.push(el("p", { class: "msg err", text: t(b.message) })));
        if (!pv.blocked.length) {
          const go = el("button", { type: "button", class: "primary small", text: t(`${nf.format(pv.new)} yeni esere uygula`) });
          go.addEventListener("click", async () => {
            if (!(await confirmDialog({ title: t("Yeni eserleri işle"), confirmText: t("Uygula"),
              message: t(`${nf.format(pv.new)} yeni eserden ${nf.format(pv.excluded)} eser onaylı ölçütlerle dışlanacak, ${nf.format(pv.kept)} eser havuzda kalacak ve sonraki adımlarda (ör. p. Başlık ve özet taraması) karar bekleyenlere eklenecek. Kontrol noktası olan adımlarda dışlananlar çalışma tablosundan çıkarılır; kararlar otomatik karar olarak yazılır, sizin kararlarınız korunur.`) }))) return;
            go.disabled = true;
            try {
              const res = await api(`/api/research/${pid}/catchup`, { confirm: pv.new });
              toast("ok", t(`${nf.format(res.catchup.new)} yeni eser işlendi: ${nf.format(res.catchup.excluded)} dışlandı, ${nf.format(res.catchup.kept)} havuzda kaldı.`));
              render(res);
            } catch (err) { go.disabled = false; toast("err", err.message); }
          });
          parts.push(el("p", {}, go));
        }
      }
      box.className = "msg warn rs-catchup";
      box.replaceChildren(...parts);
    };
    api(`/api/research/${pid}/catchup`).then((st) => { if (st.available && st.new) draw(st, null); }).catch(() => {});
    return box;
  }

  // 4.4.17 g. birleştirmenin geri alma geçmişi: her tamamlanış bir sürüm; eski sürüme dönmek f. kümelerini, g. rollerini
  // ve araştırmanın eserlerini o hâline getirir (sunucu: api_merge_history)
  function mergeHistoryBox(s) {
    const box = el("details", { class: "rs-refresh rs-merge-hist" });
    const body = el("div", {});
    box.append(el("summary", { text: t("Birleştirme geçmişi (geri al)") }), body);
    const ACTION = { merge: "birleştirildi", initial: "önceki birleştirme", restore: "geri alındı" };
    const label = (k) => {
      const x = (project.steps.find((y) => y.key === "search")?.linked || []).find((y) => `${y.kind}:${y.id}` === k);
      return x ? t(x.label) : k;
    };
    const restoreTo = async (v, btn) => {
      btn.disabled = true;
      let pv;
      try { pv = await api(`/api/research/${pid}/merge/versions/${v.version}`); }
      catch (err) { btn.disabled = false; toast("err", err.message); return; }
      const title = (k) => t(project.steps.find((x) => x.key === k)?.title || k);
      const msg = [t(`Araştırmanın eserleri ${v.version}. sürümdeki hâline döner: ${nf.format(pv.added)} eser eklenir, ${nf.format(pv.removed)} eser çıkar. Aramalar adımının bağlı kümeleri ve bu adımın rolleri de o sürümdeki gibi olur.`),
        pv.missing ? t(`Kütüphane'de artık olmayan ${nf.format(pv.missing)} kayıt atlanır.`) : "",
        pv.stale.length ? t(`Güncellenmeli olacak adımlar: ${pv.stale.map(title).join(", ")}.`)
          : pv.added ? t("Sonraki adımlar geçerli kalır; eklenen eserler “Yeni eserleri işle” ile geride kaldıkları adımlardan geçer.") : "",
        t("Kararlar silinmez; geri dönen eserlerin önceki kararları yeniden geçerli olur.")].filter(Boolean).join(" ");
      if (!(await confirmDialog({ title: t("Birleştirmeyi geri al"), confirmText: t(`${v.version}. sürüme dön`), message: msg }))) { btn.disabled = false; return; }
      try {
        const res = await api(`/api/research/${pid}/merge/versions/${v.version}/restore`, { confirm: pv.removed });
        toast("ok", t(`${v.version}. sürüme dönüldü: +${nf.format(res.restore.added)} / −${nf.format(res.restore.removed)} eser.`));
        if (res.stale?.length) toast("warn", t(`${res.stale.length} sonraki adım güncellenmeli olarak işaretlendi.`));
        render(res);
      } catch (err) { btn.disabled = false; toast("err", err.message); }
    };
    const draw = (st) => {
      if (!st.items.length) { body.replaceChildren(el("p", { class: "hint", text: t("Henüz kayıtlı birleştirme sürümü yok; adım bir sonraki tamamlanışta kaydedilir.") })); return; }
      body.replaceChildren(
        el("p", { class: "field-help", text: t("Adım her tamamlandığında birleştirmenin sonucu bir sürüm olarak saklanır (en çok 10). Eski bir sürüme dönmek bağlı kümeleri, rolleri ve araştırmanın eserlerini o hâline getirir.") }),
        el("div", { class: "rs-pick-list" }, ...st.items.map((v) => {
          const roles = Object.entries(v.roles || {}).map(([k, r]) => `${label(k)} (${t(ROLE_LABEL[r] || r)})`).join(", ");
          const btn = el("button", { type: "button", class: "secondary small", text: t("Bu sürüme dön") });
          btn.addEventListener("click", () => restoreTo(v, btn));
          return el("div", { class: "rs-item" },
            el("div", { class: "rs-item-main" },
              el("b", { text: t(`${v.version}. sürüm`) }),
              el("span", { class: "hint", text: `${fmtDate(v.at)} · ${t(ACTION[v.action] || v.action)}`
                + (v.restored_from ? " " + t(`(${v.restored_from}. sürümden)`) : "") + " · " + t(`${nf.format(v.works)} eser`) }),
              el("span", { class: "hint", text: roles }),
              v.current ? el("span", { class: "mini-tag ok", text: t("güncel") }) : null),
            el("div", { class: "rs-item-act" }, v.current || !s.accessible ? null : btn));
        })));
    };
    box.addEventListener("toggle", async () => {
      if (!box.open || body.dataset.loaded) return;
      body.dataset.loaded = "1";
      body.replaceChildren(bookLoader(t("Hazırlanıyor…")));
      try { draw(await api(`/api/research/${pid}/merge/versions`)); }
      catch (err) { delete body.dataset.loaded; body.replaceChildren(el("p", { class: "msg err", text: err.message })); }
    });
    return box;
  }

  // 4.4.16 bağlı aramaları araştırmadan güncelleme: kaydedilmiş bağlı literatür taramaları ve tek kaynak aramaları aynı
  // arama kaydına yeniden indirilir (kayıt silinmez); yalnızca g. Birleştirme güncellenmeli olur (sunucu: api_research_refresh)
  function refreshBox() {
    const box = el("details", { class: "rs-refresh" });
    const body = el("div", {});
    box.append(el("summary", { text: t("Bağlı aramaları güncelle (yeniden indir)") }), body);
    const chosen = new Set();
    const draw = (st) => {
      const go = el("button", { type: "button", class: "small", text: t(`Seçilenleri yeniden indir (${chosen.size})`), disabled: !chosen.size });
      const upd = () => { go.disabled = !chosen.size; go.textContent = t(`Seçilenleri yeniden indir (${chosen.size})`); };
      const rows = st.items.map((x) => {
        const cb = el("input", { type: "checkbox", checked: chosen.has(x.key), disabled: !x.refreshable || x.running, "aria-label": t(x.label) });
        cb.addEventListener("change", () => { cb.checked ? chosen.add(x.key) : chosen.delete(x.key); upd(); });
        const srcs = x.sources.map((y) => y.ready ? y.name : `${y.name} (${t(y.why || "ayar eksik")})`).join(", ");
        const when = x.refreshed_at ? t(`son güncelleme ${fmtDate(x.refreshed_at)}`) : x.created_at ? t(`ilk indirme ${fmtDate(x.created_at)}`) : "";
        return el("label", { class: "rs-item rs-pick-row" + (x.refreshable ? "" : " missing") }, cb,
          el("div", { class: "rs-item-main" }, el("b", { text: t(x.label) }),
            x.query ? el("code", { class: "rs-q", text: x.query }) : null,
            el("span", { class: "hint", text: [srcs, when].filter(Boolean).join(" · ") || t(x.why || "") }),
            x.queued ? el("span", { class: "mini-tag warn", text: t("sırada") })
              : x.running ? el("span", { class: "mini-tag warn", text: t("sürüyor") }) : null,
            !x.refreshable && x.why && srcs ? el("span", { class: "hint", text: t(x.why) }) : null));
      });
      go.addEventListener("click", async () => {
        if (!(await confirmDialog({ title: t("Bağlı aramaları güncelle"), confirmText: t("Yeniden indir"),
          message: t(`${nf.format(chosen.size)} bağlı küme kaynaklarından baştan yeniden indirilecek (kaynak kotası harcanır). Var olan kayıtlar korunur, yeni kayıtlar aynı aramaya eklenir. İndirme bitince g. Birleştirme adımını yeniden tamamlayın; yeni eserler geride kaldıkları adımlardan “Yeni eserleri işle” ile geçer, sonraki adımların kararları korunur.`) }))) return;
        go.disabled = true;
        try {
          const res = await api(`/api/research/${pid}/refresh`, { keys: [...chosen] });
          const it = res.refresh.items, bad = it.filter((x) => !["started", "queued"].includes(x.status));
          toast(bad.length ? "warn" : "ok", t(`${nf.format(res.refresh.started)} küme yeniden indiriliyor.`)
            + (bad.length ? " " + bad.map((x) => `${t(x.label)}: ${t(x.message || "")}`).join("; ") : ""));
          render(res);
        } catch (err) { go.disabled = false; toast("err", err.message); }
      });
      body.replaceChildren(
        el("p", { class: "field-help", text: t("Bağlı literatür taramaları ve aramalar kaynaklarından yeniden indirilir; araştırma baştan çalışmaz. Dosyadan içe aktarma, araştırma kümesi ve etiket yeniden indirilemez.") }),
        el("div", { class: "rs-pick-list" }, ...rows),
        el("p", {}, go));
    };
    box.addEventListener("toggle", async () => {
      if (!box.open || body.dataset.loaded) return;
      body.dataset.loaded = "1";
      body.replaceChildren(bookLoader(t("Hazırlanıyor…")));
      try { draw(await api(`/api/research/${pid}/refresh`)); }
      catch (err) { delete body.dataset.loaded; body.replaceChildren(el("p", { class: "msg err", text: err.message })); }
    });
    return box;
  }

  // güncellenmeli adımlar adlarıyla, tıklayınca o adıma gider
  function staleNote(steps) {
    const list = steps.filter((s) => s.state === "stale");
    const box = el("div", { class: "msg warn rs-stale" },
      el("span", { text: t(`${list.length} adım güncellenmeli: önceki bir adımdaki karar değişti. Bu adımları gözden geçirip yeniden onaylayın:`) + " " }));
    list.forEach((s, i) => {
      const b = el("button", { type: "button", class: "link", text: `${s.letter}. ${t(s.title)}` });
      b.addEventListener("click", async () => {
        if (s.key === stepKey || !(await leaveOk())) return;
        stepKey = s.key; dirty = false; setUrl(); render(project);
      });
      box.append(b, i < list.length - 1 ? el("span", { text: ", " }) : "");
    });
    return box;
  }

  // Sağ bölme: araştırmanın kapsamındaki güncel sayılar (önbellekli; adım ve karar değişince yenilenir)
  let statsSeq = 0, statsTimer = null;
  const sideExtra = el("div", { class: "rs-side-extra" });
  const queueStats = () => { clearTimeout(statsTimer); statsTimer = setTimeout(loadStats, 1500); };  // kararlardan sonra
  async function loadStats() {
    const pane = $("statsPane");
    if (!pid) { pane.replaceChildren(); return; }
    const my = ++statsSeq;
    if (!pane.firstChild || pane.dataset.pid !== String(pid)) pane.replaceChildren(bookLoader(t("İstatistikler hesaplanıyor…")), sideExtra);
    pane.dataset.pid = String(pid);
    let s;
    try { s = await api(`/api/research/${pid}/stats`); }
    catch (err) { if (my === statsSeq) pane.replaceChildren(el("p", { class: "msg err", text: err.message }), sideExtra); return; }
    if (my !== statsSeq) return;
    const n = (x) => (x == null ? "—" : nf.format(x));
    const p = s.prisma || {};
    const row = (label, value, cls = "", hint = null) => el("div", { class: "rs-st-row " + cls },
      el("span", { class: "rs-st-label", text: t(label) }, hint ? el("span", { class: "hint", text: " " + t(hint) }) : null),
      el("b", { text: n(value) }));
    const sect = (title, ...rows) => el("section", { class: "rs-st-sect" }, el("h3", { class: "section-title", text: t(title) }), ...rows.filter(Boolean));
    const refresh = el("button", { type: "button", class: "link", text: t("↻ Yenile") });
    refresh.addEventListener("click", loadStats);
    const pctRemain = s.works ? Math.round((s.remaining / s.works) * 100) : 0;
    pane.replaceChildren(...[   // boş bölümler (null) "null" yazısına dönüşmesin
      el("div", { class: "rs-st-head" }, el("h2", { text: t("Araştırmanın durumu") }), refresh),
      el("div", { class: "rs-st-big" },
        el("span", { class: "hint", text: t("Kapsamda kalan eserler") }), el("strong", { text: n(s.remaining) }),
        s.works ? el("div", { class: "bar" }, el("div", { style: `width:${pctRemain}%` })) : null,
        s.works ? el("span", { class: "hint", text: t(`${n(s.works)} eserin %${pctRemain}'i`) }) : null),
      sect("Kaynaklar",
        row("Bağlı küme", s.linked),
        p.identified ? row("Tanımlanan kayıtlar", p.identified.total) : null,
        ...(Object.entries(p.identified?.databases || {}).slice(0, 8).map(([k, v]) => row(k, v, "sub")))),
      // PRISMA aşamalarına göre (Tanımlama / Tarama / Uygunluk / Dahil etme)
      // taramadan önce çıkarılanlar kalem kalem; Tarama = anahtar kelime taraması + başlık-özet
      p.identified ? sect("Tanımlama: taramadan önce çıkarılan",
        row("Toplam", p.removed_total ?? p.duplicates_removed),
        ...Object.entries(p.removed_before || {}).map(([k, v]) => row(REMOVED_TXT[k] || k, v, "sub"))) : null,
      p.identified ? sect("Tarama",
        row("Taranan kayıtlar", p.records_screened ?? p.screened),
        row("Dışlanan (toplam)", p.screening_excluded ?? p.screen_excluded),
        row("Anahtar kelime taraması (derlemeler dahil)", p.topic_excluded, "sub"),
        p.sim_excluded ? row("Konu uygun değil", p.sim_topic_excluded ?? p.sim_excluded, "sub") : null,
        p.sim_design_excluded ? row("Çalışma tipi uygun değil", p.sim_design_excluded, "sub") : null,
        row("Başlık-özette dışlanan", p.screen_excluded, "sub"), row("Belirsiz", p.screen_maybe, "sub"),
        p.screen_undecided ? row("Başlık-özette karar bekleyen", p.screen_undecided, "sub warn") : null) : null,
      p.identified ? sect("Uygunluk",
        row("Tam metni aranan", p.sought), row("Erişilemeyen", p.not_retrieved, "sub"),
        row("Tam metinde değerlendirilen", p.assessed), row("Dışlanan", p.ft_excluded, "sub"),
        p.ft_undecided ? row("Karar bekleyen", p.ft_undecided, "sub warn") : null) : null,
      p.identified ? sect("Dahil etme", row("Dahil edilen çalışmalar", p.included, "ok")) : null,
      el("section", { class: "rs-st-sect", id: "rsGoldSect" }, el("h3", { class: "section-title", text: t("Altın set") }),
        el("p", { class: "hint", text: t("Hesaplanıyor…") })),
      el("section", { class: "rs-st-sect", id: "rsDataSect" }, el("h3", { class: "section-title", text: t("Veri durumu") }),
        el("p", { class: "hint", text: t("Hesaplanıyor…") })),
      sect("Bekleyen işler",
        row("Mükerrer öneri grubu", s.duplicates?.groups, s.duplicates?.groups ? "warn" : "", s.duplicates?.certain ? `(kesin: ${n(s.duplicates.certain)})` : null),
        s.duplicates?.groups ? el("p", { class: "hint" }, el("a", { href: `/duplicates?research_id=${pid}`, text: t("Mükerrer önerilerini incele →") })) : null,
        row("Güncellenmeli adım", s.stale, s.stale ? "warn" : ""),
        row("Tamamlanan adım", s.steps_done, "", `/ ${n(s.steps_total)}`)),
      s.works ? el("p", {}, el("a", { href: `/library?research_id=${pid}&research_included=1`, text: s.pool == null ? t("Havuzdaki eserleri Kütüphane'de göster →") : t(`Havuzdaki ${n(s.pool)} eseri Kütüphane'de göster →`) })) : null,
      sideExtra].filter(Boolean));
    // PRISMA akış şeması bağlantısı: "Kaynaklar" başlığının altına
    const flow = el("button", { type: "button", class: "secondary small rs-flow-btn", text: t("PRISMA akış şeması") });
    flow.addEventListener("click", () => openFlow(s.prisma || {}));
    pane.querySelector(".rs-st-big")?.after(el("div", { class: "rs-flow-link" }, flow, prismaInfo(),
      el("span", { class: "hint", text: t("adımlar ilerledikçe dolar") })));
    loadDataStatus(my);
    loadGold(my);
  }

  // 4.1.1 altın set: bilinen, dahil edilmesi gereken eserler; her adımda kaçının elendiği (v4 tasarımı §7.4)
  async function loadGold(my) {
    let g;
    try { g = await api(`/api/research/${pid}/gold`); } catch { g = null; }
    const sect = $("rsGoldSect");
    if (!sect || my !== statsSeq) return;
    const edit = el("button", { type: "button", class: "link", text: g?.total ? t("Düzenle") : t("Altın set ekle") });
    edit.addEventListener("click", () => goldDialog(g));
    const n = (x) => nf.format(x || 0);
    const row = (label, v, cls = "") => el("div", { class: "rs-st-row " + cls }, el("span", { class: "rs-st-label", text: t(label) }), el("b", { text: n(v) }));
    sect.replaceChildren(...[
      el("h3", { class: "section-title", text: t("Altın set") }),
      !g ? el("p", { class: "hint", text: t("Sayılar alınamadı.") })
        : !g.total ? el("p", { class: "hint", text: t("Araştırmaya girmesi gerektiğini bildiğiniz eserlerin DOI / PMID listesi. Her adımda kaçının elendiği gösterilir.") })
        : el("div", {}, row("Eser", g.total), row("Havuzda", g.in_pool, "sub ok"),
          row("Kaybedilen (dışlandı)", g.lost, "sub" + (g.lost ? " warn" : "")),
          row("Aramalarda / kütüphanede yok", g.not_found, "sub" + (g.not_found ? " warn" : ""))),
      el("p", {}, edit)].filter(Boolean));
  }

  function goldDialog(g) {
    const ta = el("textarea", { id: "goldText", rows: 10, placeholder: "10.1000/xyz123\n12345678" });
    ta.value = (g?.items || []).map((x) => x.kind === "pmid" ? `PMID ${x.value}` : x.value).join("\n");
    const list = el("div", { class: "rs-gold-list" });
    const draw = (r) => {
      if (!r?.items?.length) { list.replaceChildren(); return; }
      list.replaceChildren(el("div", { class: "rs-scroll" }, el("table", { class: "about-table" },
        el("thead", {}, el("tr", {}, el("th", { text: t("Kimlik") }), el("th", { text: t("Eser") }), el("th", { text: t("Durum") }))),
        el("tbody", {}, ...r.items.map((x) => el("tr", {},
          el("td", {}, el("code", { text: (x.kind === "pmid" ? "PMID " : "") + x.value })),
          el("td", { text: x.title ? `${x.title}${x.year ? ` (${x.year})` : ""}` : "—" }),
          el("td", {}, el("span", { class: "mini-tag " + ({ in: "ok", out: "err" }[x.state] || "warn"), text: t(r.states?.[x.state] || x.state) }),
            x.line ? el("span", { class: "hint", text: ` ${t(x.line.label)}` }) : null)))))));
    };
    draw(g);
    const msg = el("p", { class: "msg", hidden: true, role: "status" });
    const save = el("button", { type: "button", text: t("Kaydet ve denetle") });
    save.addEventListener("click", async () => {
      save.disabled = true; msg.hidden = true;
      try {
        const r = await api(`/api/research/${pid}/gold`, { text: ta.value }, "PUT");
        draw(r);
        msg.className = "msg " + (r.unrecognized?.length || r.lost ? "warn" : "ok");
        msg.textContent = r.unrecognized?.length ? t(`Tanınmayan satırlar kaydedilmedi: ${r.unrecognized.join(" · ")}`)
          : t(`${nf.format(r.total)} eser kaydedildi; havuzda ${nf.format(r.in_pool)}, kaybedilen ${nf.format(r.lost)}, bulunamayan ${nf.format(r.not_found)}.`);
        msg.hidden = false;
        loadStats();
      } catch (err) { msg.className = "msg err"; msg.textContent = err.message; msg.hidden = false; }
      save.disabled = false;
    });
    confirmDialog({ title: t("Altın set"), message: t("Araştırmaya kesinlikle girmesi gerektiğini bildiğiniz eserler (satır başına bir DOI ya da PMID, en çok 200). Altın seti değiştirmek adımları etkilemez; her adım tamamlanınca kaçının elendiği adımın istatistiğine yazılır."),
      confirmText: t("Kapat"), extra: el("div", { class: "rs-gold" },
        el("div", { class: "field" }, el("label", { for: "goldText", text: t("DOI / PMID listesi") }), ta), el("div", { class: "actions" }, save), msg, list) });
  }

  // Veri durumu: 4.4.14 veri kalitesi raporu (havuz; eksik bilgiler, şüpheli mükerrerler, geri çekilme / düzeltme; satırdan
  // Kütüphane'de süzülür, CSV indirilir) ve ön işlem sayıları (dil tespiti, kimlik, ilişki önerileri, düzeltmeler).
  // Önbellekli ayrı uçlar (2.4.11'de h adımından taşındı)
  const QUALITY_GROUPS = { missing: "Eksik bilgi", dup: "Şüpheli mükerrer", retraction: "Geri çekilme ve düzeltme" };
  async function loadDataStatus(my) {
    const [m, q] = await Promise.all([api(`/api/research/${pid}/prep/metrics`).catch(() => null),
                                      api(`/api/research/${pid}/quality`).catch(() => null)]);
    const sect = $("rsDataSect");
    if (!sect || my !== statsSeq) return;
    const n = (x) => (x == null ? "—" : nf.format(x));
    const out = [el("h3", { class: "section-title", text: t("Veri durumu") })];
    if (q) {
      const pct = (x) => (!q.works ? "" : (100 * x) / q.works < 1 ? " · <%1" : ` · %${Math.round((100 * x) / q.works)}`);
      const href = (k) => (k === "dup" ? `/duplicates?research_id=${pid}`
        : `/library?research_id=${pid}&research_included=1&${k.startsWith("no_") ? "missing" : "rel"}=${k}`);
      // 3.1.4: sayılar araştırmanın havuzundaki (hiçbir adımda dışlanmamış) eserlere göre
      out.push(el("p", { class: "hint", text: t(`Havuzdaki (dışlanmamış) ${nf.format(q.works)} esere göre; ${nf.format(q.problem_works)} eserde en az bir sorun`) }));
      let group = null;
      for (const r of q.rows) {
        if (r.group !== group) { group = r.group; out.push(el("h4", { class: "rs-st-group", text: t(QUALITY_GROUPS[group]) })); }
        const c = q.counts[r.key] || 0;
        out.push(el("div", { class: "rs-st-row" + (c && r.group !== "missing" ? " warn" : "") },
          c ? el("a", { class: "rs-st-label", href: href(r.key), title: t("Eserleri göster"), text: t(r.label) }) : el("span", { class: "rs-st-label", text: t(r.label) }),
          el("b", { text: n(c) + (c ? pct(c) : "") })));
      }
      const sum = el("button", { type: "button", class: "link", text: t("Özet (CSV)") });
      sum.addEventListener("click", () => downloadCsv(`veri_kalitesi_ozet_arastirma_${pid}.csv`,
        [["group", "problem", "works", "percent"], ...q.rows.map((r) => [QUALITY_GROUPS[r.group], r.label, q.counts[r.key] || 0,
          q.works ? ((100 * (q.counts[r.key] || 0)) / q.works).toFixed(1) : ""]), ["", "Havuzdaki eserler", q.works, ""]]));
      out.push(el("p", { class: "rs-st-csv" }, sum, " · ",
        el("a", { href: `/api/research/${pid}/quality.csv`, download: "", text: t("Sorunlu eserler (CSV)") })));
    }
    if (m) {
      out.push(el("h4", { class: "rs-st-group", text: t("Ön işlem") }));
      for (const [k, label] of METRIC_LABELS)
        out.push(el("div", { class: "rs-st-row" + (k === "lang_unchecked" && m[k] ? " warn" : "") },
          el("span", { class: "rs-st-label", text: t(label) }), el("b", { text: n(m[k]) })));
    }
    if (!m && !q) out.push(el("p", { class: "hint", text: t("Sayılar alınamadı.") }));
    sect.replaceChildren(...out);
  }

  function downloadCsv(name, rows) {
    const cell = (v) => (/[",\n]/.test(String(v)) ? `"${String(v).replace(/"/g, '""')}"` : String(v));
    const a = el("a", { href: URL.createObjectURL(new Blob(["\ufeff" + rows.map((r) => r.map(cell).join(",")).join("\r\n")], { type: "text/csv" })), download: name });
    document.body.append(a); a.click(); a.remove();
    setTimeout(() => URL.revokeObjectURL(a.href), 1000);
  }

  // --- PRISMA 2020 akış şeması (canlı): adımlar ilerledikçe sayılar dolar, bilinmeyen kutular kesik çizgili ---
  function openFlow(p) {
    const dlg = el("dialog", { class: "rs-flow-dialog", "aria-label": t("PRISMA akış şeması") });
    const svg = prismaFlow(p, project);
    const wrap = el("div", { class: "rs-prisma-svg" }); wrap.innerHTML = svg;
    const close = el("button", { type: "button", class: "ghost small", "aria-label": t("Kapat"), text: "✕", autofocus: true });
    close.addEventListener("click", () => dlg.close());
    const dl = el("button", { type: "button", class: "secondary small", text: t("SVG indir") });
    dl.addEventListener("click", () => downloadSvg(svg));
    dlg.append(el("div", { class: "rs-flow-head" }, el("h3", { text: t("PRISMA akış şeması") }), prismaInfo(),
      el("span", { class: "hint", text: t("Kesik çizgili kutuların sayıları ilgili adım tamamlanınca belirlenir.") }), dl, close), wrap);
    dlg.addEventListener("close", () => dlg.remove());
    dlg.addEventListener("click", (e) => { if (e.target === dlg) dlg.close(); });
    document.body.append(dlg); dlg.showModal();
  }
  function downloadSvg(svg) {
    const a = el("a", { href: URL.createObjectURL(new Blob([svg], { type: "image/svg+xml" })), download: `prisma-arastirma-${pid}.svg` });
    document.body.append(a); a.click(); a.remove();
  }

  function stepNav(steps) {
    const nav = el("nav", { class: "wiz-steps", "aria-label": t("Adımlar") });
    let phase = null;
    for (const s of steps) {
      if (s.phase !== phase) {
        phase = s.phase;
        nav.append(el("div", { class: "wiz-phase", text: `${phase}. ${t(catalog.phases[phase])}` }));
      }
      const [icon, label] = !s.ready ? ["", "Yakında"] : !s.applicable ? ["–", "Bu türde uygulanmaz"]
        : !s.accessible ? ["🔒", "Önceki adımlar tamamlanmalı"] : s.optional && !s.suggested && s.state !== "done" ? ["○", "İsteğe bağlı"] : STATE[s.state] || STATE.pending;
      const cls = ["wiz-step", `st-${s.state}`, s.key === stepKey ? "active" : "", s.ready ? "" : "soon",
                   s.applicable ? "" : "na", s.accessible ? "" : "locked", s.key === project.current ? "current" : ""].filter(Boolean).join(" ");
      const b = el("button", { type: "button", class: cls, disabled: !s.ready || !s.applicable, title: t(label),
                               "aria-current": s.key === stepKey ? "step" : null },
        el("span", { class: "wiz-letter", text: s.letter }),
        el("span", { class: "wiz-title", text: t(s.title) }),
        el("span", { class: "wiz-state", "aria-label": t(label), text: !s.ready ? t("yakında") : icon }));
      b.addEventListener("click", async () => {
        if (s.key === stepKey || !(await leaveOk())) return;
        stepKey = s.key; dirty = false; setUrl(); render(project);
      });
      nav.append(b);
    }
    return nav;
  }

  function renderPanel() {
    const s = project.steps.find((x) => x.key === stepKey);
    const panel = $("wizPanel");
    if (!s) { panel.replaceChildren(el("p", { class: "hint", text: t("Hazır adımların hepsi tamamlandı.") })); return; }
    const form = FORMS[s.key];
    const head = el("div", { class: "wiz-head" },
      el("h3", {}, el("span", { class: "wiz-letter big", text: s.letter }), t(s.title)),
      el("span", { class: "wiz-head-side" },
        // 4.0.1 adımdan yeniden başlatma (e ve sonrası; adımda sonuç varsa)
        catalog.restart_from.includes(s.key) && s.accessible && s.state !== "pending" ? restartButton(s) : null,
        el("span", { class: `wiz-badge st-${s.state}`, text: t((STATE[s.state] || STATE.pending)[1]) })));
    const notes = [];
    if (s.state === "stale") notes.push(el("p", { class: "msg warn", text: t("Önceki bir adımdaki karar değişti; bu adımı gözden geçirip yeniden onaylayın.") }));
    if (!s.accessible) notes.push(el("p", { class: "msg info", text: t("Önceki adımlar tamamlanmadan bu adım düzenlenemez.") }));
    // 3.1.5: d. Anahtar kelimeler protokolde; kaynak türü (e) henüz seçilmediyse önerilir ama beklemez
    if (s.suggested) notes.push(el("p", { class: "msg info", text: t("Arama stratejisi protokolün parçasıdır: c'deki kavramlardan sorguyu burada kurun. e. Yayın kaynağı seçiminde yeni literatür taraması seçerseniz bu adım zorunlu olur; yalnızca mevcut aramaları bağlayacaksanız atlayabilirsiniz.") }));
    else if (s.optional) notes.push(el("p", { class: "msg info", text: t("Bu araştırmada yeni literatür taraması seçilmediği için bu adım isteğe bağlıdır: sonraki adımları beklemez ve etkilemez. Terimler başlık-özet taramasında vurgulanır; yapay zekâdan kavram ve eş anlamlı önerisi alabilirsiniz.") }));
    if (s.completed_at && s.state === "done") notes.push(el("p", { class: "hint", text: `${t("Tamamlandı:")} ${fmtDate(s.completed_at)}` }));
    // 4.1.1 adım tamamlandığındaki altın set kaybı (anlık istatistik)
    const gs = s.data?.prisma_snapshot?.gold;
    if (gs?.total) notes.push(el("p", { class: "msg " + (gs.lost ? "warn" : "ok"),
      text: t(`Altın setten kaybedilen: ${nf.format(gs.lost)} / ${nf.format(gs.total)}`) + (gs.lost ? ` (${gs.lost_items.map((x) => `${x.value}: ${t(x.line)}`).join(" · ")})` : "") }));
    const body = form ? form(s) : null;
    if (!body) {
      panel.replaceChildren(head, el("p", { class: "hint", text: t("Bu adım henüz hazır değil; sonraki sürümlerde eklenecek.") }));
      return;
    }
    const msg = el("p", { class: "msg", hidden: true, role: "status" });
    const save = el("button", { type: "button", class: "secondary", text: t("Taslak olarak kaydet") });
    const next = el("button", { type: "button", text: s.state === "done" ? t("Değişiklikleri onayla") : t("Tamamla ve devam et →") });
    if (!s.accessible) { save.disabled = next.disabled = true; body.node.querySelectorAll("input, textarea, select, button").forEach((x) => { x.disabled = true; }); }
    body.node.addEventListener("input", () => { dirty = true; });
    body.node.addEventListener("change", () => { dirty = true; msg.hidden = true; });
    // 4.1.6 bekleme göstergesi: onay penceresinin sayıları ve tamamlama büyük havuzda dakikalar sürebilir; butonlar
    // kilitlenir, ne yapıldığı yazılır (eskiden pencere çıkana kadar hiçbir işaret yoktu)
    const wait = el("div", { class: "wiz-wait", hidden: true });
    const busy = (text) => {
      wait.hidden = !text; wait.replaceChildren(...(text ? [bookLoader(text)] : []));
      save.disabled = next.disabled = !!text || !s.accessible;
    };
    const submit = async (complete) => {
      msg.hidden = true;
      busy(complete ? t("Adım tamamlanıyor…") : t("Taslak kaydediliyor…"));
      try {
        const res = await api(`/api/research/${pid}/steps/${s.key}`, { data: body.value(), complete }, "PUT");
        dirty = false;
        if (res.stale?.length) toast("warn", t(`${res.stale.length} sonraki adım güncellenmeli olarak işaretlendi.`));
        else toast("ok", complete ? t("Adım tamamlandı.") : t("Taslak kaydedildi."));
        if (complete) stepKey = res.current || stepKey;
        loadList(); render(res);
      } catch (err) {
        msg.className = "msg err"; msg.textContent = err.message; msg.hidden = false;
        busy(null);
      }
    };
    save.addEventListener("click", () => submit(false));
    // confirm(busy): form, onay penceresinden önceki hesapta busy("…") ile göstergeyi açar, pencereden önce busy(null)
    next.addEventListener("click", async () => {
      if (body.confirm) {
        msg.hidden = true;
        let ok = false;
        try { ok = await body.confirm(busy); } finally { busy(null); }
        if (!ok) return;
      }
      submit(true);
    });
    panel.replaceChildren(head, el("p", { class: "field-help wiz-help", text: t(STEP_HELP[s.key] || "") }), ...notes,
      body.node, msg, wait, el("div", { class: "wiz-actions" }, save, next));
  }

  // --- adım formları: { node, value() } ---
  const field = (label, input, help) => el("div", { class: "field" },
    el("label", { for: input.id, text: t(label) }), input, help ? el("p", { class: "field-help", text: t(help) }) : null);
  const textInput = (id, value, attrs = {}) => el("input", { id, value: value || "", ...attrs });
  const textArea = (id, value, rows = 3, attrs = {}) => { const x = el("textarea", { id, rows, ...attrs }); x.value = value || ""; return x; };

  const FORMS = {
    type(s) {
      const d = s.data || {};
      let kind = d.kind || null, design = d.design || null;
      const node = el("div", { class: "wiz-form" });
      const draw = () => {
        const kinds = el("div", { class: "choice-grid", role: "radiogroup", "aria-label": t("Araştırma türü") },
          ...catalog.kinds.map((k) => choice("kind", k.value, t(k.label), k.value === "review"
            ? t("Sistematik derleme ya da meta-analiz") : t("Prospektif ya da retrospektif özgün çalışma"), kind === k.value,
            () => { kind = k.value; if (!k.designs.some((x) => x.value === design)) design = null; draw(); node.dispatchEvent(new Event("change")); })));
        const k = catalog.kinds.find((x) => x.value === kind);
        node.replaceChildren(el("h4", { class: "wiz-sub", text: t("Tür") }), kinds,
          k ? el("h4", { class: "wiz-sub", text: t("Tasarım") }) : null,
          k ? el("div", { class: "choice-grid", role: "radiogroup", "aria-label": t("Tasarım") },
            ...k.designs.map((x) => choice("design", x.value, t(x.label), t(DESIGN_INFO[x.value] || ""), design === x.value,
              () => { design = x.value; draw(); node.dispatchEvent(new Event("change")); }))) : null);
      };
      draw();
      return { node, value: () => ({ kind, design }) };
    },
    topic(s) {
      const d = s.data || {};
      const topic = textInput("rsTopic", d.topic, { maxlength: 300, placeholder: "e.g. Artificial intelligence for the early diagnosis of sepsis" });
      const title = textInput("rsTitle", d.title ?? "", { maxlength: 300, placeholder: "e.g. Machine learning for early sepsis prediction: a systematic review" });
      const aim = textArea("rsAim", d.aim, 4, { maxlength: 4000, placeholder: "e.g. To evaluate the diagnostic accuracy of machine learning models…" });
      return { node: el("div", { class: "wiz-form" },
                 el("p", { class: "msg info", text: t("Araştırma metinleri İngilizce yazılmalıdır (menüler Türkçe olsa da). Adım tamamlanırken dil denetlenir.") }),
                 field("Araştırma konusu", topic),
                 field("Çalışma başlığı", title, "Makalenin çalışma başlığı (sonradan değiştirilebilir)."),
                 field("Amaç (isteğe bağlı)", aim)),
               value: () => ({ topic: topic.value, title: title.value, aim: aim.value }) };
    },
    question(s) {
      const d = s.data || {};
      const q = textArea("rsQuestion", d.question, 3, { maxlength: 1000, placeholder: "e.g. In adult ICU patients, do machine learning models predict sepsis earlier than standard clinical scores?" });
      const pic = {};
      const original = project.kind === "original";
      const grid = el("div", { class: "row2" }, ...Object.entries(PICOTS_LABELS).map(([k, [label, ph]]) => {
        pic[k] = textArea(`rs_${k}`, d[k], 2, { maxlength: 1000, placeholder: ph });
        const lab = k === "intervention" && original ? "I · Maruziyet / risk faktörü" : label;
        return field(lab, pic[k]);
      }));
      const inc = textArea("rsInc", (d.inclusion || []).join("\n"), 4, { placeholder: "e.g. Adult patients (≥ 18 years)\nPrediction or diagnostic models" });
      const exc = textArea("rsExc", (d.exclusion || []).join("\n"), 4, { placeholder: "e.g. Animal studies\nPaediatric populations" });
      const yf = textInput("rsYf", d.year_from ?? "", { type: "number", min: 1000, max: 2100, inputmode: "numeric" });
      const yt = textInput("rsYt", d.year_to ?? "", { type: "number", min: 1000, max: 2100, inputmode: "numeric" });
      // yalnızca İngilizce yayınlar (seçenek yok)
      const langs = new Set(["en"]);
      // iki eksen: yayın türü (biçim) ve çalışma türü (tasarım); her biri için dahil (boş: hepsi) / hariç
      const sets = { formats_include: new Set(d.formats_include || []), formats_exclude: new Set(d.formats_exclude || []),
                     designs_include: new Set(d.designs_include || []), designs_exclude: new Set(d.designs_exclude || []) };
      const axisBox = (title, help, vocab, groups, incKey, excKey) => axisEditor(sets, title, help, vocab, groups, incKey, excKey);
      const fmtBox = axisBox("Yayın türü (biçim)", "Yayının biçimi: dergi makalesi, editöryal, mektup, bildiri, ön baskı… Ön elemede yalnızca yayın türü güvenilir bilinen eserlere uygulanır; diğerleri son düzeltmelerde ya da taramada elle değerlendirilir.",
        catalog.formats, catalog.format_groups, "formats_include", "formats_exclude");
      const desBox = axisBox("Çalışma türü (tasarım)", "Çalışmanın tasarımı: derleme (anlatı, sistematik, meta-analiz, kapsam) ya da özgün çalışma (RCT, kohort, vaka-kontrol, kesitsel, olgu sunumu…). Yayın türünden ayrı bir sınıflandırmadır. Ön elemede uygulanmaz; başlık-özet ve tam metin taramasında değerlendirilir.",
        catalog.designs, catalog.design_groups, "designs_include", "designs_exclude");
      const flags = { exclude_retracted: d.exclude_retracted !== false, exclude_preprints: !!d.exclude_preprints };
      const flagBox = el("div", { class: "rs-flags" },
        checkbox(t("Geri çekilmiş yayınları ve bildirimleri hariç tut (h. Ön elemede)"), flags.exclude_retracted, (on) => { flags.exclude_retracted = on; }),
        checkbox(t("Yalnızca ön baskısı olan yayınları hariç tut (yayımlanmış sürümü olan ön baskılar her zaman çıkarılır)"), flags.exclude_preprints, (on) => { flags.exclude_preprints = on; }));
      return {
        node: el("div", { class: "wiz-form" },
          el("p", { class: "msg info", text: t("Araştırma metinleri İngilizce yazılmalıdır (menüler Türkçe olsa da): arama, eleme ve yapay zekâ adımları bu metinleri kullanır. Adım tamamlanırken dil denetlenir.") }),
          field("Araştırma sorusu", q),
          el("h4", { class: "wiz-sub", text: "PICOTS" }), grid,
          el("h4", { class: "wiz-sub", text: t("Dahil etme ve hariç tutma ölçütleri") }),
          el("div", { class: "row2" }, field("Başlangıç yılı", yf), field("Bitiş yılı", yt)),
          el("div", { class: "field" }, el("span", { class: "label", text: t("Yayın dili") }), el("p", {}, el("b", { text: t("Yalnızca İngilizce") })),
            el("p", { class: "field-help", text: t("Kaynağın bildirdiği dili İngilizce olmayan eserler h. Ön elemede elenir; kaynakta dili olmayan eserler m. Dil tespiti adımında fastText ve yapay zekâ önerisiyle sizin onayınıza sunulur.") })),
          fmtBox, desBox, flagBox,
          el("div", { class: "row2" },
            field("Diğer dahil etme ölçütleri", inc, "Her satıra bir ölçüt (İngilizce). Başlık-özet ve tam metin taramasında hariç tutma nedeni olarak da seçilebilir."),
            field("Diğer hariç tutma ölçütleri", exc, "Her satıra bir ölçüt (İngilizce)."))),
        value: () => ({ question: q.value, ...Object.fromEntries(Object.entries(pic).map(([k, x]) => [k, x.value])),
                        inclusion: inc.value.split("\n"), exclusion: exc.value.split("\n"),
                        year_from: yf.value || null, year_to: yt.value || null, languages: [...langs],
                        ...Object.fromEntries(Object.entries(sets).map(([k, v]) => [k, [...v]])), ...flags }),
      };
    },
    keywords(s) {
      const d = s.data || {};
      const q = project.steps.find((x) => x.key === "question")?.data || {};
      let groups = (d.groups || []).map((g) => ({ concept: g.concept, terms: (g.terms || []).join("\n") }));
      if (!groups.length) {  // PICOTS'tan başlangıç önerisi: P, I, O kavramları (terimleri kullanıcı yazar)
        groups = [["population", "Popülasyon"], ["intervention", "Müdahale / maruziyet"], ["outcome", "Sonuç"]]
          .filter(([k]) => q[k]).map(([, c]) => ({ concept: t(c), terms: "" }));
        if (!groups.length) groups = [{ concept: "", terms: "" }];
      }
      let manual = !!d.manual;
      const fieldSel = el("select", { id: "rsField" }, ...[["title_abstract", "Başlık ve özet"], ["title", "Yalnızca başlık"], ["all", "Tüm alanlar"]]
        .map(([v, l]) => el("option", { value: v, text: t(l), selected: (d.field || "title_abstract") === v })));
      const list = el("div", { class: "kw-groups" });
      const preview = textArea("rsQuery", d.query || "", 3, { maxlength: catalog.query_max, readonly: !manual, class: "mono" });
      const count = el("span", { class: "hint" });
      const manualBox = checkbox(t("Sorguyu elle düzenle"), manual, (on) => {
        manual = on; preview.readOnly = !on;
        if (!on) refresh();
      });
      const refresh = () => {
        if (!manual) preview.value = buildQuery(groups);
        count.textContent = `${preview.value.length} / ${catalog.query_max}`;
        count.classList.toggle("err-text", preview.value.length > catalog.query_max);
      };
      preview.addEventListener("input", refresh);
      const draw = () => {
        list.replaceChildren(...groups.map((g, i) => {
          const c = el("input", { value: g.concept, maxlength: 120, "aria-label": t("Kavram"), placeholder: t("Kavram (ör. Popülasyon)") });
          const tr = textArea(`kwT${i}`, g.terms, 3, { "aria-label": t("Eş anlamlı terimler"), placeholder: t("Her satıra bir terim (ör. sepsis, septic shock, septicemia)") });
          c.addEventListener("input", () => { g.concept = c.value; });
          tr.addEventListener("input", () => { g.terms = tr.value; refresh(); });
          const rm = el("button", { type: "button", class: "link danger-link", text: t("Kaldır"), disabled: groups.length < 2 });
          rm.addEventListener("click", () => { groups.splice(i, 1); draw(); refresh(); list.dispatchEvent(new Event("change", { bubbles: true })); });
          return el("div", { class: "kw-group" },
            el("div", { class: "kw-group-head" }, el("span", { class: "kw-and", text: i ? "AND" : "" }), c, rm), tr);
        }));
      };
      const add = el("button", { type: "button", class: "secondary small", text: t("+ Kavram grubu ekle"), disabled: groups.length >= 12 });
      add.addEventListener("click", () => { groups.push({ concept: "", terms: "" }); draw(); add.disabled = groups.length >= 12; });
      // yapay zekâ önerisi (b. konu, c. soru / PICOTS / ölçütler ve mevcut taslaktan; tek istek, kayıt verisi yok).
      // öneri doğrudan gruplara yazılır (düzenlenebilir, “Geri al” ile önceki hâline döner); terimi olmayan adım
      // açılınca öneri kendiliğinden alınır.
      const aiOut = el("div", { class: "rs-ai-out" });
      const aiBtn = el("button", { type: "button", class: "secondary small", text: t("Yapay zekâ ile öner") });
      const hasTerms = () => groups.some((g) => g.terms.split("\n").some((x) => x.trim()));
      const applyAI = (sug, mode) => {
        const next = sug.map((g) => ({ concept: g.concept, terms: g.terms.join("\n") }));
        if (mode === "replace") groups = next;
        else {
          groups = groups.filter((g) => g.concept.trim() || g.terms.trim());
          for (const g of next) {
            // aynı adlı kavram ya da ortak terimi olan grup (ör. taslaktaki "sepsis" grubu ↔ önerilen "Sepsis")
            const low = (x) => x.trim().toLocaleLowerCase("tr");
            const mine = new Set(g.terms.split("\n").map(low).filter(Boolean));
            const same = groups.find((x) => low(x.concept) && low(x.concept) === low(g.concept))
              || groups.find((x) => x.terms.split("\n").some((y) => mine.has(low(y))));
            if (same) same.terms = [...new Set([...same.terms.split("\n"), ...g.terms.split("\n")].map((x) => x.trim()).filter(Boolean))].join("\n");
            else groups.push(g);
          }
        }
        groups = groups.slice(0, 12);
        if (!groups.length) groups = [{ concept: "", terms: "" }];
        // birleştirilen sorgu sınırı aşarsa en çok terimli grubun son terimi çıkarılır (sunucudaki fit_groups gibi)
        const dropped = [];
        const split = (g) => g.terms.split("\n").map((x) => x.trim()).filter(Boolean);
        while (!manual && buildQuery(groups).length > catalog.query_max) {
          const g = groups.reduce((a, b) => (split(b).length > split(a).length ? b : a));
          const terms = split(g);
          if (terms.length < 2) break;
          dropped.push(terms.pop()); g.terms = terms.join("\n");
        }
        draw(); refresh(); add.disabled = groups.length >= 12;
        list.dispatchEvent(new Event("change", { bubbles: true }));
        return dropped;
      };
      const runAI = async (auto) => {
        aiBtn.disabled = true;
        aiOut.replaceChildren(bookLoader(t(auto ? "Önceki adımlardaki bilgilerden kavram grupları hazırlanıyor (yapay zekâ)…" : "Yapay zekâ kavram gruplarını hazırlıyor…")));
        const before = groups.map((g) => ({ ...g }));
        const merged = hasTerms();
        try {
          const r = await api(`/api/research/${pid}/ai/keywords`, { groups: groups.map((g) => ({ concept: g.concept, terms: g.terms.split("\n") })) });
          const dropped = [...(r.dropped || []), ...applyAI(r.groups, merged ? "merge" : "replace")];
          const undo = el("button", { type: "button", class: "link", text: t("Geri al") });
          undo.addEventListener("click", () => {
            groups = before.length ? before : [{ concept: "", terms: "" }];
            draw(); refresh(); add.disabled = groups.length >= 12;
            list.dispatchEvent(new Event("change", { bubbles: true }));
            aiOut.replaceChildren(el("p", { class: "hint", text: t("Önceki gruplara dönüldü.") }));
          });
          const mesh = r.groups.filter((g) => g.mesh?.length).map((g) => `${g.concept}: ${g.mesh.join("; ")}`);
          aiOut.replaceChildren(el("div", { class: "rs-ai-box" },
            el("p", { class: "msg ok" }, t(merged ? "Yapay zekâ önerileri mevcut gruplarla birleştirildi; terimleri gözden geçirip düzenleyin, sonra adımı kaydedin."
              : "Kavram grupları önceki adımlardaki bilgilerden (konu, araştırma sorusu, PICOTS) yapay zekâyla dolduruldu; terimleri gözden geçirip düzenleyin, sonra adımı kaydedin."), " ", undo),
            aiCheckNote("Yapay zekâ önerisi hatalı ya da eksik olabilir: terimleri ve MeSH başlıklarını kontrol edin, sonra adımı kaydedin."),
            dropped.length ? el("p", { class: "msg warn", text: t(`Sorgu ${nf.format(catalog.query_max)} karakter sınırına sığsın diye ${dropped.length} terim çıkarıldı: ${dropped.join(", ")}`) }) : null,
            el("p", { class: "hint", text: t(`Öneri: ${r.provider} · ${r.model} · ${r.duration_s} sn.`) }),
            mesh.length ? el("p", { class: "hint", text: `MeSH: ${mesh.join(" · ")}` }) : null,
            r.advice ? el("p", { class: "hint", text: r.advice }) : null));
        } catch (err) {
          aiOut.replaceChildren(el("p", { class: "msg " + (auto ? "info" : "err") }, auto ? t("Kavram grupları yapay zekâyla doldurulamadı:") + " " : "", err.message, " ",
            el("a", { href: "/admin#settings/ai", text: t("Yapay zekâ ayarları") })));
        }
        aiBtn.disabled = false;
      };
      aiBtn.addEventListener("click", () => runAI(false));
      if (s.accessible && !hasTerms()) setTimeout(() => runAI(true));
      draw(); refresh();
      return {
        node: el("div", { class: "wiz-form" },
          el("div", { class: "rs-ai-bar" }, aiBtn, el("span", { class: "hint", text: t("Konu, araştırma sorusu ve PICOTS'tan İngilizce kavram grupları, eş anlamlılar ve MeSH önerir (Admin > Ayarlar > Yapay zekâ > Görev yönlendirme).") })),
          aiOut, list, add,
          el("h4", { class: "wiz-sub", text: t("Arama sorgusu") }),
          el("div", { class: "field" }, preview, el("div", { class: "kw-query-foot" }, manualBox, count)),
          field("Aranacak alan", fieldSel)),
        value: () => ({ groups: groups.map((g) => ({ concept: g.concept, terms: g.terms.split("\n") })),
                        field: fieldSel.value, manual, query: preview.value }),
      };
    },
  };

  Object.assign(FORMS, {
    sources(s) {
      const d = s.data || {};
      const chosen = new Set(d.types || []);
      const grid = el("div", { class: "choice-grid rs-src-grid" });
      const draw = () => grid.replaceChildren(...Object.entries(catalog.source_types).map(([k, label]) => {
        const input = el("input", { type: "checkbox", checked: chosen.has(k) });
        input.addEventListener("change", () => { input.checked ? chosen.add(k) : chosen.delete(k); draw(); grid.dispatchEvent(new Event("change", { bubbles: true })); });
        return el("label", { class: "choice" + (chosen.has(k) ? " on" : "") }, input,
          el("span", {}, el("b", { text: t(label) }), el("span", { class: "hint", text: t(SOURCE_DESC[k]) })));
      }));
      draw();
      return { node: el("div", { class: "wiz-form" },
        el("p", { class: "field-help", text: t("Birden fazlasını seçebilirsiniz. Yalnızca mevcut kaynaklar seçilirse anahtar kelime ve sorgu adımı atlanır.") }),
        grid, d.migrated ? el("p", { class: "hint", text: t("Bu adım önceki sürümde yoktu; bağlı aramalarınızdan dolduruldu.") }) : null),
        value: () => ({ types: [...chosen] }) };
    },
    search(s) {
      const d = s.data || {};
      const info = {};   // anahtar → bilgi (bağlılar + adaylar)
      for (const x of s.linked || []) info[`${x.kind}:${x.id}`] = x;
      let sources = (d.sources || []).map((x) => ({ kind: x.kind, id: x.id }));
      const note = textArea("rsNote", d.note, 2, { maxlength: 1000, placeholder: t("Örn. Scopus araması kurum ağından ayrıca yapıldı") });
      const linkedBox = el("div", { class: "rs-linked" });
      const typeBox = el("div", { class: "rs-types", role: "tablist", "aria-label": t("Bağlanacak küme türü") });
      const pickBox = el("div", { class: "rs-pick" });
      const covBox = el("div", { class: "rs-cover" });
      const node = el("div", { class: "wiz-form" });
      const changed = () => node.dispatchEvent(new Event("change"));
      let group = null, cands = [], counts = {}, plan = null;
      const meta = (x) => [x.kind === "search" || x.kind === "multi" ? years(x.from_year, x.to_year) : null,
        x.records != null ? t(`${nf.format(x.records)} kayıt`) : null, x.works != null ? t(`${nf.format(x.works)} eser`) : null,
        x.created_at ? fmtDate(x.created_at) : null].filter(Boolean).join(" · ");
      const drawLinked = () => {
        if (!sources.length) { linkedBox.replaceChildren(el("p", { class: "empty-note", text: t("Henüz bağlı küme yok. Aşağıdan türünü seçip bağlayın.") })); return; }
        linkedBox.replaceChildren(...sources.map((x, i) => {
          const k = `${x.kind}:${x.id}`, v = info[k] || { ...x, missing: true };
          const rm = el("button", { type: "button", class: "link danger-link", text: t("Kaldır") });
          rm.addEventListener("click", () => { sources.splice(i, 1); drawLinked(); drawPick(); changed(); });
          return el("div", { class: "rs-item" + (v.missing ? " missing" : "") },
            el("div", { class: "rs-item-main" },
              el("span", { class: `rs-kind k-${GROUP_OF(v)}`, text: t(GROUP_LABEL[GROUP_OF(v)] || "") }),
              el("b", { text: v.missing ? t(`${KIND_LABEL[x.kind] || x.kind} #${x.id} (silinmiş)`) : t(v.label) }),
              v.query ? el("code", { class: "rs-q", text: v.query }) : null,
              v.missing ? null : el("span", { class: "hint", text: meta(v) }),
              v.running ? el("span", { class: "mini-tag warn", text: t("sürüyor") }) : null),
            el("div", { class: "rs-item-act" }, v.link && !v.missing ? el("a", { href: v.link, text: t("Göster") }) : null, rm));
        }));
      };
      const types = project.steps.find((x) => x.key === "sources")?.data?.types || ["existing", "collection"];
      // mevcut kümeler: kaynak seçiminde işaretlenen türler (yeni tarama kendiliğinden bağlanır)
      const allowed = GROUPS.filter(([g]) => GROUP_TYPE[g].some((x) => x !== "new" && types.includes(x)));
      const drawTypes = () => {
        typeBox.replaceChildren(...allowed.map(([g, label, desc]) => {
          const b = el("button", { type: "button", role: "tab", class: "rs-type" + (g === group ? " on" : ""), "aria-selected": String(g === group) },
            el("b", { text: t(label) }), el("span", { class: "hint", text: t(desc) }),
            el("span", { class: "rs-type-n", text: counts[g] != null ? nf.format(counts[g]) : "…" }));
          b.disabled = counts[g] === 0;
          b.addEventListener("click", () => { if (group !== g) { group = g; drawTypes(); loadGroup(); } });
          return b;
        }));
      };
      const filter = el("input", { type: "search", placeholder: t("Listede ara…"), "aria-label": t("Listede ara") });
      const chosen = new Set();
      const drawPick = () => {
        if (!group) { pickBox.replaceChildren(el("p", { class: "hint", text: t("Önce yukarıdan bağlanacak küme türünü seçin.") })); return; }
        if (cands === null) return;
        const linked = new Set(sources.map((x) => `${x.kind}:${x.id}`));
        const f = filter.value.trim().toLocaleLowerCase(LOCALE);
        const list = cands.filter((x) => !linked.has(x.key) && (!f || `${x.label} ${x.query || ""} ${x.tag || ""}`.toLocaleLowerCase(LOCALE).includes(f)));
        const addBtn = el("button", { type: "button", class: "small", text: t(`Seçilenleri bağla (${chosen.size})`), disabled: !chosen.size });
        addBtn.addEventListener("click", () => {
          for (const k of chosen) { const x = cands.find((c) => c.key === k); if (x) { info[k] = x; sources.push({ kind: x.kind, id: x.id }); } }
          chosen.clear(); drawLinked(); drawPick(); changed();
        });
        const rows = list.slice(0, 200).map((x) => {
          const cb = el("input", { type: "checkbox", checked: chosen.has(x.key), "aria-label": t(x.label) });
          cb.addEventListener("change", () => { cb.checked ? chosen.add(x.key) : chosen.delete(x.key); addBtn.disabled = !chosen.size; addBtn.textContent = t(`Seçilenleri bağla (${chosen.size})`); });
          const badge = x.same_query ? el("span", { class: "mini-tag ok", text: t("aynı sorgu") })
            : x.similarity ? el("span", { class: "mini-tag", text: t(`%${Math.round(x.similarity * 100)} benzer`) }) : null;
          return el("label", { class: "rs-item rs-pick-row" },
            cb,
            el("div", { class: "rs-item-main" }, el("b", { text: t(x.label) }), badge,
              x.query ? el("code", { class: "rs-q", text: x.query }) : null,
              el("span", { class: "hint", text: meta(x) + (x.part_of ? " · " + t(`Literatür taraması #${x.part_of} içinde`) : "")
                + (x.sources?.length > 1 ? " · " + x.sources.join(", ") : "") }),
              x.running ? el("span", { class: "mini-tag warn", text: t("sürüyor") }) : null));
        });
        pickBox.replaceChildren(...[
          el("div", { class: "rs-pick-head" }, filter, addBtn),
          GROUP_HELP[group] ? el("p", { class: "field-help", text: t(GROUP_HELP[group]) }) : null,
          rows.length ? el("div", { class: "rs-pick-list" }, ...rows) : el("p", { class: "hint", text: t("Bağlanabilecek başka küme yok.") }),
          list.length > 200 ? el("p", { class: "hint", text: t(`İlk 200 gösteriliyor; daraltmak için listede arayın (${nf.format(list.length)}).`) }) : null].filter(Boolean));
      };
      filter.addEventListener("input", drawPick);
      const loadGroup = async () => {
        cands = null; chosen.clear(); filter.value = "";
        pickBox.replaceChildren(bookLoader(t("Liste hazırlanıyor…")));
        try {
          const c = await api(`/api/research/${pid}/candidates?group=${group}`);
          cands = c.items; counts = c.counts; drawTypes(); drawPick();
        } catch (err) { pickBox.replaceChildren(el("p", { class: "msg err", text: err.message })); }
      };
      const drawCover = (c) => {
        const gaps = (g) => g.map(([a, b]) => years(a, b)).join(", ");
        const rows = c.coverage.map((x) => el("tr", {},
          el("td", { text: x.name }),
          el("td", { class: x.covered ? "ok-text" : "" }, x.covered ? t("✓ Kapsandı") : x.same_query
            ? t(`Eksik yıllar: ${gaps(x.missing_years)}`) : x.linked ? t("Bağlı arama farklı sorguyla") : t("Bağlı arama yok"))));
        covBox.replaceChildren(
          el("p", {}, t("Araştırmanın sorgusu:"), " ", el("code", { class: "rs-q", text: c.query || "—" }), " · ", years(c.from_year, c.to_year)),
          el("table", { class: "about-table rs-cover-table" }, el("tbody", {}, ...rows)),
          el("p", { class: "field-help", text: t("Kapsam kaydedilmiş bağlantılara göre hesaplanır. Literatür taraması formu araştırmanın sorgusu ve yıllarıyla, yalnızca kapsanmayan kaynaklar seçili olarak açılır; tarama başlayınca bu araştırmaya kendiliğinden bağlanır.") }),
          el("div", { class: "actions" }, el("a", { class: "button-link", href: `/?research=${pid}`, text: t("Literatür taraması başlat →") })));
      };
      const kwDone = project.steps.find((x) => x.key === "keywords")?.state === "done";
      node.append(el("h4", { class: "wiz-sub", text: t("Bağlı kümeler") }), linkedBox);
      if (s.accessible && (d.sources || []).length) node.append(refreshBox());
      if (types.includes("new")) node.append(el("h4", { class: "wiz-sub", text: t("Yeni literatür taraması") }),
        kwDone ? el("div", { class: "rs-new open" }, covBox)
          : el("p", { class: "msg warn", text: t("Yeni literatür taraması için önce “Anahtar kelimeler ve arama sorgusu” adımını tamamlayın.") }));
      if (allowed.length) node.append(el("h4", { class: "wiz-sub", text: t("Mevcut kümeleri bağla") }),
        el("p", { class: "field-help", text: t("1) Bağlanacak kümenin türünü seçin, 2) listeden işaretleyin, 3) Seçilenleri bağla. Bağlanan aramalar yeniden yapılmaz.") }),
        typeBox, pickBox);
      node.append(field("Not (isteğe bağlı)", note, "Yöntem bölümü için: aramalarla ilgili açıklama."));
      drawLinked(); drawTypes(); drawPick();
      if (s.accessible) {
        covBox.replaceChildren(bookLoader(t("Kapsam hesaplanıyor…")));
        api(`/api/research/${pid}/candidates`).then((c) => { counts = c.counts; plan = c; drawTypes(); drawCover(c); })
          .catch((err) => covBox.replaceChildren(el("p", { class: "msg err", text: err.message })));
      } else { typeBox.hidden = true; pickBox.hidden = true; }
      return { node, value: () => ({ sources, note: note.value }) };
    },
    merge(s) {
      const d = s.data || {};
      const linked = project.steps.find((x) => x.key === "search")?.linked || [];
      const roles = { ...(d.roles || {}) };
      const node = el("div", { class: "wiz-form" });
      const out = el("div", { class: "rs-merge-out" });
      const rows = linked.filter((x) => !x.missing).map((x) => {
        const k = `${x.kind}:${x.id}`;
        const sel = el("select", { "aria-label": t("Rol") }, ...catalog.roles.map((r) =>
          el("option", { value: r, text: t(ROLE_LABEL[r]), selected: (roles[k] || "union") === r })));
        sel.addEventListener("change", () => { roles[k] = sel.value; preview(); });
        return el("div", { class: "rs-item" }, el("div", { class: "rs-item-main" }, el("b", { text: t(x.label) }),
          el("span", { class: "hint", text: t(`${nf.format(x.records || 0)} kayıt · ${nf.format(x.works || 0)} eser`) })),
          el("div", { class: "rs-item-act" }, sel));
      });
      let timer = null, seq = 0;
      // tamamlanmış adımda kayıtlı sonuç hemen görünür, güncel hesap arka planda gelince yerine geçer
      const preview = (quiet) => {
        clearTimeout(timer);
        timer = setTimeout(async () => {
          const my = ++seq;
          if (quiet) out.append(el("p", { class: "hint rs-merge-refresh", text: t("Kayıtlı sonuç gösteriliyor; güncel sayılar hesaplanıyor…") }));
          else out.replaceChildren(bookLoader(t("Hesaplanıyor…")));
          let c;
          try { c = await api(`/api/research/${pid}/merge/preview`, { roles }); }
          catch (err) { out.replaceChildren(el("p", { class: "msg err", text: err.message })); return; }
          if (my === seq) out.replaceChildren(mergeTable(c));
        }, 250);
      };
      node.append(el("h4", { class: "wiz-sub", text: t("Kümeler ve rolleri") }),
        rows.length ? el("div", { class: "rs-linked" }, ...rows) : el("p", { class: "empty-note", text: t("Aramalar adımında bağlı küme yok.") }),
        el("h4", { class: "wiz-sub", text: t("Sonuç") }), out);
      if (s.state === "done" && project.works) node.append(el("p", {}, el("a", { href: `/library?research_id=${pid}`, text: t(`Araştırmanın ${nf.format(project.works)} eserini Kütüphane'de göster →`) })));
      const saved = d.counts?.final_works != null && ["done", "stale"].includes(s.state);
      if (saved || (!s.accessible && d.counts?.final_works != null)) out.replaceChildren(mergeTable(d.counts));
      if (s.accessible && rows.length) preview(saved);
      if (["done", "stale"].includes(s.state)) node.append(mergeHistoryBox(s));
      return { node, value: () => ({ roles }) };
    },
  });
  // --- 4.1.9 öneri listesi (k. mükerrer, l. ilişki): araştırmanın havuzundaki öneriler tek tek, seçilerek ya da hepsi ---
  // opts: title, help, load(page) → {items, total}, key(item), render(item) → {body, actions: [[etiket, sınıf, fn]]},
  // bulk: [[etiket, sınıf, fn(items)]], all: {label, message(total), run(), }, after (sonuçtan sonra)
  function reviewList(opts) {
    const SIZE = 10;
    let page = 1, total = 0;
    const picked = new Map();
    const box = el("details", { class: "card rs-review" }, el("summary", { text: t(opts.title) }));
    const list = el("div", { class: "rs-review-list" });
    const pager = el("div", { class: "pager plain" });
    const pageAll = el("input", { type: "checkbox" });
    const bulkBtns = opts.bulk.map(([label, cls, fn]) => {
      const b = el("button", { type: "button", class: `${cls} small`, disabled: true });
      b.dataset.label = label;
      b.addEventListener("click", async () => {
        const items = [...picked.values()];
        b.disabled = true;
        try { const r = await fn(items); picked.clear(); opts.after?.(r); await reload(); }
        catch (err) { toast("err", err.message); sync(); }
      });
      return b;
    });
    const allBtn = el("button", { type: "button", class: "secondary small" });
    allBtn.addEventListener("click", async () => {
      if (!(await confirmDialog({ title: t(opts.all.label), confirmText: t(opts.all.label), message: opts.all.message(total) }))) return;
      allBtn.disabled = true;
      try { const r = await opts.all.run(); picked.clear(); opts.after?.(r); page = 1; await reload(); }
      catch (err) { toast("err", err.message); allBtn.disabled = false; }
    });
    const sync = () => {
      for (const b of bulkBtns) {
        b.disabled = !picked.size;
        b.textContent = picked.size ? t(`${b.dataset.label} ({})`.replace("{}", nf.format(picked.size))) : t(b.dataset.label);
      }
      allBtn.disabled = !total;
      allBtn.textContent = total ? t(`${opts.all.label} ({})`.replace("{}", nf.format(total))) : t(opts.all.label);
      const boxes = [...list.querySelectorAll(".rs-review-pick")];
      pageAll.checked = boxes.length > 0 && boxes.every((b) => b.checked);
    };
    pageAll.addEventListener("change", () => {
      for (const b of list.querySelectorAll(".rs-review-pick")) {
        b.checked = pageAll.checked;
        b.checked ? picked.set(b.dataset.key, b._item) : picked.delete(b.dataset.key);
      }
      sync();
    });
    const row = (it) => {
      const k = String(opts.key(it));
      const cb = el("input", { type: "checkbox", class: "rs-review-pick", "data-key": k, "aria-label": t("Seç") });
      cb._item = it;
      cb.checked = picked.has(k);
      cb.addEventListener("change", () => { cb.checked ? picked.set(k, it) : picked.delete(k); sync(); });
      const r = opts.render(it);
      const node = el("div", { class: "rs-review-item" }, el("label", { title: t("Toplu işlem için seç") }, cb),
        el("div", { class: "rs-review-body" }, r.body, el("div", { class: "rs-review-act" }, ...r.actions.map(([label, cls, fn]) => {
          const b = el("button", { type: "button", class: `${cls} small`, text: t(label) });
          b.addEventListener("click", async () => {
            node.classList.add("is-busy"); node.querySelectorAll("button").forEach((x) => (x.disabled = true));
            try { const res = await fn(); picked.delete(k); opts.after?.(res); await reload(); }
            catch (err) { toast("err", err.message); node.classList.remove("is-busy"); node.querySelectorAll("button").forEach((x) => (x.disabled = false)); }
          });
          return b;
        }))));
      return node;
    };
    async function reload(reset) {   // reset: süzgeç değişti (ilk sayfa, seçim temizlenir)
      if (reset === true) { page = 1; picked.clear(); }
      let d;
      try { d = await opts.load(page); } catch (err) { list.replaceChildren(el("p", { class: "msg err", text: err.message })); return; }
      total = d.total;
      const pages = Math.max(1, Math.ceil(total / SIZE));
      if (page > pages) { page = pages; return reload(); }
      box.firstChild.textContent = t(opts.title) + (total ? ` (${nf.format(total)})` : "");
      list.replaceChildren(...(d.items.length ? d.items.map(row) : [el("p", { class: "empty-note", text: t(opts.empty) })]));
      const nav = (label, p, dis) => { const b = el("button", { type: "button", class: "secondary small", text: label, disabled: dis }); b.addEventListener("click", () => { page = p; reload(); }); return b; };
      pager.replaceChildren(...(pages > 1 ? [nav("‹", page - 1, page <= 1), el("span", { class: "hint", text: t(`Sayfa ${nf.format(page)} / ${nf.format(pages)}`) }), nav("›", page + 1, page >= pages)] : []));
      sync();
    }
    box.append(el("p", { class: "hint", text: t(opts.help) }),
      el("div", { class: "rs-review-bar" }, el("label", { class: "chk" }, pageAll, " " + t("Sayfadakileri seç")), ...bulkBtns, allBtn, opts.extra || null),
      list, pager);
    reload();   // başlıktaki sayı da buradan
    return { node: box, reload };
  }
  const recLine = (r) => r ? el("div", { class: "rs-review-rec" },
    el("a", { href: `/library?record=${r.id}`, target: "_blank", rel: "noopener", translate: "no", text: r.title || `#${r.id}` }),
    el("span", { class: "hint", translate: "no", text: " · " + [r.year, r.container, r.source].filter(Boolean).join(" · ") })) : null;

  // k. mükerrer önerileri (iki eseri de havuzda olan gruplar): Aynı eser → tek esere bağlanır; Mükerrer değil → kapatılır
  // 4.3.1 (B6): "aynı çalışma" olasılığı (kütüphanedeki kararlarınızdan öğrenilen lojistik model) ve bantları
  const DUP_BAND = { high: ["Yüksek olasılık (≥ %95)", "green"], mid: ["Orta olasılık (%30–95)", "warn"], low: ["Düşük olasılık (< %30)", ""] };
  function dupReview(after) {
    const reps = (g) => g.works.map((w) => w.members[0]?.id).filter(Boolean);
    const dismiss = async (r) => { for (let i = 0; i < r.length - 1; i++) await api("/api/duplicates/dismiss-group", { record_ids: [r[i], ...r.slice(i + 1)] }); };
    const skipWarned = el("input", { type: "checkbox", checked: true });
    const band = el("select", { "aria-label": t("Olasılık bandı") }, el("option", { value: "", text: t("Bütün bantlar") }),
      ...Object.entries(DUP_BAND).map(([k, [label]]) => el("option", { value: k, text: t(label) })));
    const bandTxt = () => band.value ? t(DUP_BAND[band.value][0]).toLocaleLowerCase("tr") + " " + t("bandındaki") + " " : "";
    const rv = reviewList({
      title: "Mükerrer önerilerini incele ve onayla", empty: "Bu araştırmanın havuzunda (bu bantta) bekleyen mükerrer önerisi yok.",
      help: "İki eseri de havuzda olan benzer başlıklı öneri grupları, “aynı çalışma” olasılığına göre sıralı. Olasılık başlık benzerliği, yıl, ilk yazar, dergi, sayfa, DOI, yayın türü ve özetten hesaplanır; katsayılar Kütüphane'de daha önce verdiğiniz kararlardan (aynı esere bağladığınız ve “mükerrer değil” dediğiniz çiftlerden) öğrenildi. Yüksek bant topluca bağlanabilir, orta bandı yapay zekâya sorabilirsiniz, düşük bant büyük olasılıkla ayrı yayınlardır. Aynı eser olarak bağlanan kayıtlar silinmez, tek eser sayılır (bağ Mükerrer kayıtlar sayfasında çözülebilir); Mükerrer değil denen çift bir daha önerilmez.",
      load: (page) => api(`/api/duplicates/suggested?research_id=${pid}&page=${page}&page_size=10${band.value ? `&band=${band.value}` : ""}`),
      key: (g) => reps(g).join("-"),
      render: (g) => ({
        body: el("div", {},
          el("div", { class: "chips" },
            g.prob != null ? el("span", { class: `chip ${DUP_BAND[g.band]?.[1] || ""}`, title: t(DUP_BAND[g.band]?.[0] || ""), text: t(`Aynı çalışma olasılığı %${Math.round(g.prob * 100)}`) }) : null,
            el("span", { class: "chip turq", text: t(`Başlık benzerliği %${Math.round(g.similarity * 100)}`) }),
            g.certain ? el("span", { class: "chip green", text: t("✓ Kesin eşleşme") }) : null,
            el("span", { class: g.same_year ? "chip green" : "chip", text: t(g.same_year ? "Aynı yıl" : "Yıl farklı") }),
            el("span", { class: g.same_author ? "chip green" : "chip", text: t(g.same_author ? "Aynı ilk yazar" : "İlk yazar farklı") }),
            ...g.warnings.map((w) => el("span", { class: "chip warn", text: t({ different_doi: "⚠ DOI'ler farklı", different_journal: "⚠ Dergiler farklı" }[w]) }))),
          ...g.works.map((w) => recLine(w.members[0]))),
        actions: [["Aynı eser olarak bağla", "secondary", () => api("/api/duplicates/link-group", { record_ids: reps(g) })],
                  ["Mükerrer değil", "ghost", () => dismiss(reps(g))]],
      }),
      bulk: [["Seçilenleri bağla", "secondary", (gs) => api("/api/duplicates/bulk", { groups: gs.map(reps), action: "link" })],
             ["Seçilenler mükerrer değil", "ghost", (gs) => api("/api/duplicates/bulk", { groups: gs.map(reps), action: "dismiss" })]],
      all: {
        label: "Tümünü bağla",
        message: (n) => t(`Bu araştırmanın ${bandTxt()}${nf.format(n)} mükerrer öneri grubunun tümü aynı esere bağlanacak`) + (skipWarned.checked ? t(" (DOI'leri ya da dergileri farklı olan uyarılı gruplar atlanır)") : "") + t(". Arka planda çalışır; yanlış bir bağı Mükerrer kayıtlar sayfasının Birleştirilmiş sekmesinden çözebilirsiniz."),
        run: async () => {
          const job = await api("/api/duplicates/link-all", { skip_warned: skipWarned.checked, certain_only: false, research_id: pid, band: band.value || null });
          const tb = el("div", { class: "msg" }); toast("ok", t("Bağlama başladı…"));
          document.querySelector(".rs-review .rs-review-bar")?.after(tb);
          const done = await followTaskBox(job, tb); tb.remove();
          if (done?.result?.summary) toast("ok", done.result.summary);
          return done?.result;
        },
      },
      extra: el("span", { class: "rs-review-extra" }, band, " ",
        el("label", { class: "chk hint", title: t("DOI'leri ya da dergileri farklı olan gruplar aynı yazarın ayrı yayınları olabilir") }, skipWarned, " " + t("Uyarılı grupları atla"))),
      after: () => { after?.(); },
    });
    band.addEventListener("change", () => rv.reload(true));
    return rv;
  }

  // l. ilişki önerileri (araştırmanın havuzuna dokunan): onaylanınca havuz güncellenir
  const REL_KIND = { preprint: "Ön baskı → yayımlanmış sürümü", correction: "Makale → düzeltme bildirimi", retraction: "Makale → geri çekme bildirimi",
                     concern: "Makale → endişe bildirimi", version: "Önceki sürüm → sonraki sürüm" };
  // 4.3.1: group preprint (k. ön baskı ↔ yayımlanmış sürüm) / notice (l. bildirimlerin çözülemeyen kalıntısı)
  function relationReview(after, group) {
    const act = (action, ids, all = false) => api(`/api/research/${pid}/relations/actions`, { action, ids, all, group });
    const pre = group === "preprint";
    return reviewList({
      title: pre ? "Ön baskı ↔ yayımlanmış sürüm önerilerini incele ve onayla" : "İlişki önerilerini incele ve onayla",
      empty: pre ? "Bu araştırmanın havuzunda bekleyen ön baskı önerisi yok." : "Bu araştırmanın havuzunda bekleyen ilişki önerisi yok.",
      help: pre ? "Başlık benzerliğiyle bulunan ön baskı ↔ yayımlanmış sürüm önerileri (iki eser de bu araştırmanın havuzunda), eser başına. Onaylanınca ön baskı havuzdan çıkarılır (PRISMA: mükerrer kayıt), yayımlanmış sürümü kalır; reddedilen öneri bir daha önerilmez."
        : "Kesin olarak bağlanamayan düzeltme, geri çekme ve endişe bildirimleri (çözülemeyen kalıntı), eser başına (aynı iki eserin farklı kaynaklardaki kayıtları tek satır). Onaylanan geri çekme bildirimine göre makale havuzdan çıkarılır; reddedilen öneri bir daha önerilmez.",
      load: (page) => api(`/api/research/${pid}/relations?status=suggested&page=${page}&page_size=10&group=${group}`),
      key: (x) => x.id,
      render: (x) => ({
        body: el("div", {},
          el("div", { class: "chips" }, el("span", { class: "chip turq", text: t(REL_KIND[x.kind] || x.kind) }),
            x.score != null ? el("span", { class: "chip", text: t(`Başlık benzerliği %${Math.round(x.score * 100)}`) }) : null,
            x.ids.length > 1 ? el("span", { class: "chip", title: t("Aynı iki eserin farklı kaynaklardaki kayıtları arasındaki ilişkiler birlikte işlenir"), text: t(`${nf.format(x.ids.length)} kayıt ilişkisi`) }) : null),
          recLine(x.e_id ? { id: x.e_id, title: x.e_title, year: x.e_year, source: x.e_source } : null),
          el("div", { class: "hint", text: "↓" }),
          recLine(x.l_id ? { id: x.l_id, title: x.l_title, year: x.l_year, source: x.l_source } : null)),
        actions: [["Onayla", "secondary", () => act("confirm", x.ids)], ["Reddet", "ghost", () => act("dismiss", x.ids)]],
      }),
      bulk: [["Seçilenleri onayla", "secondary", (xs) => act("confirm", xs.flatMap((x) => x.ids))],
             ["Seçilenleri reddet", "ghost", (xs) => act("dismiss", xs.flatMap((x) => x.ids))]],
      all: {
        label: "Tümünü onayla",
        message: (n) => t(pre ? `Bu araştırmanın ${nf.format(n)} ön baskı önerisinin tümü onaylanacak; yayımlanmış sürümü olan ön baskılar havuzdan çıkarılır. Yanlış olanları İlişkiler sayfasında Reddet ile kaldırabilirsiniz.` : `Bu araştırmanın ${nf.format(n)} ilişki önerisinin tümü onaylanacak; havuz onaylanan ilişkilere göre güncellenir. Yanlış olanları İlişkiler sayfasında Reddet ile kaldırabilirsiniz.`),
        run: () => act("confirm", [], true),
      },
      after: (r) => { if (r?.changed != null) toast("ok", t(`${nf.format(r.changed)} ilişki güncellendi.`)); after?.(r); },
    });
  }

  // onaylanan ilişkilere göre havuz güncellenir (k.: yayımlanmış sürümü olan ön baskı, l.: geri çekilmiş)
  const relPoolNote = (r) => {
    if (r && r.excluded_after != null && r.excluded_after !== r.excluded_before) {
      toast("ok", t(`Havuz güncellendi: ilişkiler nedeniyle dışlanan ${nf.format(r.excluded_after)} eser (önce ${nf.format(r.excluded_before)}).`)
        + (r.stale?.length ? " " + t(`${r.stale.length} adım güncellenmeli.`) : ""));
      if (r.stale?.length) render();
    }
    queueStats();
  };

  // --- h. ön eleme, i. hafif tamamlama, k–m. ön işlem, o. son düzeltmeler ---
  const METRIC_LABELS = [   // Veri durumu > Ön işlem (eksik bilgi ve geri çekilme satırları 4.4.14'ten veri kalitesi raporunda)
    ["lang_unchecked", "Dil tespiti yapılmamış kayıtlar"], ["with_ids", "Kimlik / kurum bilgisi eklenen eserler"],
    ["relations_suggested", "Onay bekleyen ilişki önerileri"], ["edited", "Elle düzeltilmiş eserler"],
  ];
  Object.assign(FORMS, {
    enrich_light: (s) => prepForm(s, "enrich_light"),
    // m. Dil tespiti — fastText (alt adım lang) + desteklenmeyen dil + yapay zekâ (araştırmanın kayıtlarıyla)
    language(s) {
      const f = prepForm(s, "language");
      // dil elemesinin önizlemesi (adım tamamlanınca aşama lang olarak yazılır)
      const pv = el("div", { class: "rs-lang-preview msg info" }, bookLoader(t("Dil elemesi hesaplanıyor…")));
      f.node.append(pv);
      const loadPv = () => api(`/api/research/${pid}/language/preview`).then((c) => {
        const by = Object.entries(c.by_lang || {}).sort((a, b) => b[1] - a[1]).slice(0, 6).map(([k, v]) => `${recLangName(k)} ${nf.format(v)}`).join(" · ");
        // replaceChildren null'u "null" metni olarak yazar: boş parçalar süzülür
        pv.replaceChildren(...[el("b", { text: t("Dil elemesi (adım tamamlanınca uygulanır)") }),
          el("p", { text: t(`Ön elemeden geçen ${nf.format(c.pool)} eser: kaynağa göre İngilizce ${nf.format(c.src_ok)} · kaynakta dili olmayan ve kararı verilen: tutulan ${nf.format(c.kept)}, dışlanan ${nf.format(c.decided_excluded)} · karar bekleyen ${nf.format(c.uncertain)} (karar verilmezse havuzda kalır).`) }),
          c.src_excluded ? el("p", { class: "msg warn", text: t(`Kaynağın bildirdiği dili İngilizce olmayan ${nf.format(c.src_excluded)} eser ön elemede elenmemiş (yayın dili ölçütü kapalı); adım tamamlanınca burada dışlanır.`) }) : null,
          by ? el("p", { class: "hint", text: `${t("Dışlanacakların dilleri")}: ${by}` }) : null].filter((x) => x));
      }).catch((err) => pv.replaceChildren(el("p", { class: "msg err", text: err.message })));
      loadPv();
      if (s.accessible) {
        // 4.4.10 geçerli dil kararı Dil tespiti sayfasındaki uzlaşı görünümüyle (lang-decide.js): kaynakta dili olmayan
        // eserler, araçların (fastText, MillID, Lingua, yapay zekâ) güvenle uzlaştığı dile göre süzülüp toplu kaydedilir
        const dec = langDecide({ researchId: pid, kind: "nosrc", decided: false, size: 25, compact: true,
          scope: () => ({ label: t("m. Dil tespiti") }), onDecided: () => { loadPv(); ex.load(); } });
        const ex = langExclusions({ researchId: pid, rules: false, onApplied: () => { loadPv(); dec.load(); } });
        const jd = aiJudge("lang", { researchId: pid, resultsHint: "Sonuçlar aşağıda, Geçerli dil kararı bölümünde: araçların uzlaşısına göre süzüp geçerli dili tek tek ya da toplu kaydedersiniz.",
          onApplied: () => dec.load() });
        const box = el("div", { class: "rs-lang-decide" });
        f.node.append(ex.node, jd.node, el("h4", { class: "wiz-sub", text: t("Geçerli dil kararı") }), box);
        dec.mount(box, [el("p", { class: "hint", text: t("Kaynakta dili olmayan eserler. Geçerli dili İngilizce dışında kaydedilen eser havuzdan çıkar (PRISMA'da “Dil uygun değil”); İngilizce kaydedilen havuzda kalır; karar verilmeyen eser havuzda kalır.") }),
          el("p", { class: "hint" }, t("Yapılan kararların listesi ve geri alma:") + " ",
            el("a", { href: `/language?research_id=${pid}#history`, target: "_blank", rel: "noopener", text: t("Dil tespiti sayfası, Karar geçmişi ↗") }))]);
      }
      return f;
    },
    // k. Tam zenginleştirme ve mükerrer kayıtlar (4.3.1, B5 + B6) — tam zenginleştirmeden sonra ön eleme ölçütleri
    // yeniden; kesin eşleşenler otomatik bağlanır, kalan öneriler olasılık bandına göre (orta bant yapay zekâya);
    // ön baskı ↔ yayımlanmış sürüm önerileri (onaylanınca ön baskı havuzdan çıkar) ve yapay zekâ önerileri
    dedup(s) {
      const f = prepForm(s, "dedup");
      if (s.accessible) {
        const rv = dupReview(() => { jd.load(); queueStats(); });
        const jd = aiJudge("dup", { researchId: pid, onApplied: () => { rv.reload(); queueStats(); } });
        const prv = relationReview((r) => { relPoolNote(r); pj.load(); }, "preprint");
        const pj = aiJudge("relation", { researchId: pid, group: "preprint", onApplied: async () => {
          try { relPoolNote(await api(`/api/research/${pid}/relations/auto?group=preprint`, {})); } catch (err) { toast("err", err.message); }
          prv.reload();
        } });
        f.node.append(el("h4", { class: "wiz-sub", text: t("Mükerrer kayıtlar") }), rv.node, jd.node,
          el("h4", { class: "wiz-sub", text: t("Ön baskı ↔ yayımlanmış sürüm") }), prv.node, pj.node);
      }
      return f;
    },
    // l. İlişkili kayıtlar — kesin ilişkiler otomatik onaylanır; kalan öneriler yapay zekâya sorulup kullanıcı
    // onayıyla uygulanır; onaylanan ilişkilere göre havuz (geri çekilmiş, yayımlanmış sürümü olan ön baskı) güncellenir
    relations(s) {
      const f = prepForm(s, "relations");
      if (!s.accessible) return f;
      // 4.3.1 (B7): yalnızca bildirimlerin çözülemeyen kalıntısı (ön baskılar k.'da)
      const rv = relationReview((r) => { relPoolNote(r); jd.load(); }, "notice");
      const jd = aiJudge("relation", { researchId: pid, group: "notice", onApplied: async () => {
        try { relPoolNote(await api(`/api/research/${pid}/relations/auto?group=notice`, {})); } catch (err) { toast("err", err.message); }
        rv.reload();
      } });
      f.node.append(rv.node, jd.node);
      return f;
    },
    edit(s) {
      const d = s.data || {};
      const note = textArea("rsEditNote", d.note, 2, { maxlength: 1000 });
      const tabs = el("div", { class: "rs-gap-tabs", role: "tablist" });
      const list = el("div", { class: "rs-linked" });
      const pager = el("div", { class: "rs-pager" });
      let kind = "no_abstract", page = 1, metrics = null;
      const GAP = { no_abstract: ["Özeti yok", "abstract"], no_year: ["Yılı yok", "year"], no_language: ["Dili yok", "language"], no_doi: ["DOI'si yok", "doi"] };
      const drawTabs = () => tabs.replaceChildren(...Object.entries(GAP).map(([k, [label]]) => {
        const b = el("button", { type: "button", role: "tab", "aria-selected": String(k === kind), class: k === kind ? "small" : "secondary small",
                                 text: `${t(label)}${metrics ? ` (${nf.format(metrics[k] || 0)})` : ""}` });
        b.addEventListener("click", () => { kind = k; page = 1; drawTabs(); load(); });
        return b;
      }));
      const editor = (x, field) => {
        if (field === "language") return el("select", { "aria-label": t("Dil") }, el("option", { value: "", text: "—" }),
          ...catalog.languages.map((l) => el("option", { value: l, text: `${l.toUpperCase()} · ${recLangName(l)}` })));
        if (field === "abstract") return el("textarea", { rows: 3, "aria-label": t("Özet"), placeholder: t("Özeti yapıştırın") });
        if (field === "year") return el("input", { type: "number", min: 1000, max: 2100, inputmode: "numeric", "aria-label": t("Yıl") });
        return el("input", { "aria-label": "DOI", placeholder: "10.xxxx/…" });
      };
      const load = async () => {
        list.replaceChildren(bookLoader(t("Eserler yükleniyor…")));
        let r;
        try { r = await api(`/api/research/${pid}/gaps?kind=${kind}&page=${page}&page_size=20`); }
        catch (err) { list.replaceChildren(el("p", { class: "msg err", text: err.message })); return; }
        const field = GAP[kind][1];
        list.replaceChildren(...(r.items.length ? r.items.map((x) => {
          const inp = editor(x, field);
          const save = el("button", { type: "button", class: "small", text: t("Kaydet") });
          const row = el("div", { class: "rs-item rs-gap-row" },
            el("div", { class: "rs-item-main" },
              el("a", { class: "rs-title", href: `/library?record=${x.record_id}&research_id=${pid}&from=edit`, text: x.title || `#${x.record_id}` }),
              el("span", { class: "hint", text: [x.year, x.language?.toUpperCase(), x.container, x.doi].filter(Boolean).join(" · ") })),
            el("div", { class: "rs-gap-edit" }, inp, save));
          save.addEventListener("click", async () => {
            const value = inp.value.trim();
            if (!value) { inp.focus(); return; }
            save.disabled = true;
            try {
              await api("/api/records/edit", { ids: [x.record_id], field, op: "set", value });
              row.replaceWith(el("p", { class: "msg ok", text: t("Düzeltildi:") + " " + (x.title || `#${x.record_id}`) }));
              if (metrics) { metrics[kind] = Math.max(0, (metrics[kind] || 1) - 1); drawTabs(); }
            } catch (err) { toast("err", err.message); save.disabled = false; }
          });
          return row;
        }) : [el("p", { class: "empty-note", text: t("Bu bilgisi eksik eser yok.") })]));
        const pages = Math.max(1, Math.ceil(r.total / r.page_size));
        const prev = el("button", { type: "button", class: "secondary small", text: "‹", disabled: page <= 1 });
        const next = el("button", { type: "button", class: "secondary small", text: "›", disabled: page >= pages });
        prev.addEventListener("click", () => { page--; load(); });
        next.addEventListener("click", () => { page++; load(); });
        pager.replaceChildren(prev, el("span", { class: "hint", text: `${page} / ${pages} · ${t(`${nf.format(r.total)} eser`)}` }), next);
      };
      drawTabs(); load();
      api(`/api/research/${pid}/prep/metrics`).then((m) => { metrics = m; drawTabs(); }).catch(() => {});
      return { node: el("div", { class: "wiz-form" },
        el("p", { class: "field-help", text: t("Eksik bilgisi olan eserler aşağıda; değeri yazıp Kaydet ile düzeltin (kaynaktaki veri değişmez, düzeltme Kütüphane'deki kayıt ayrıntısından geri alınabilir). Başlığa tıklayınca kayıt Kütüphane'de açılır; oradaki şeritteki ← Araştırmaya dön ile buraya dönersiniz.") }),
        tabs, list, pager,
        el("p", {}, el("a", { class: "button-link ghost-link", href: `/library?research_id=${pid}&from=edit`, text: t("Tüm eserleri Kütüphane'de aç (toplu düzeltme) →") })),
        reviewBox(),
        el("h4", { class: "wiz-sub", text: t("Havuzun son hâli") }), poolVersionBox(true),
        field("Not (isteğe bağlı)", note, "Yapılan düzeltmelerle ilgili açıklama.")),
        value: () => ({ note: note.value }) };
    },
    // h. Ön eleme (4.1.2, v4 tasarımı B2): Retraction Watch alt adımı + tek filtre kuralı (geri çekilmiş / bildirim, eserin
    // yılı, kaynağın bildirdiği dil, güvenilir yayın türü, yalnızca ön baskı). Ölçütler burada değiştirilebilir (protokol
    // değişmez). Tamamlamak kontrol noktasıdır: onay penceresinden sonra dışlananlar çalışma tablosundan çıkarılır.
    filter(s) {
      const d = s.data || {};
      const c = { retracted: true, years: true, src_language: true, formats: true, preprints: true, ...(d.criteria || {}) };
      const ov = { ...(c.overrides || {}) };
      const prep = prepForm(s, "filter");
      const crits = el("div", { class: "rs-crits" }, bookLoader(t("Protokol ölçütleri yükleniyor…")));
      const out = el("div", { class: "rs-merge-out" });
      let timer = null, seq = 0, base = null;
      const value = () => ({ ...c, overrides: { ...ov } });
      const preview = () => {
        clearTimeout(timer);
        timer = setTimeout(async () => {
          const my = ++seq;
          out.replaceChildren(bookLoader(t("Eleme hesaplanıyor…")));
          let r;
          try { r = await api(`/api/research/${pid}/screen/preview`, { criteria: value() }); }
          catch (err) { if (my === seq) out.replaceChildren(el("p", { class: "msg err", text: err.message })); return; }
          if (my === seq) out.replaceChildren(screenTable(r, true));
        }, 400);
      };
      const same = (a, b) => JSON.stringify(Array.isArray(a) ? [...a].sort() : a ?? null) === JSON.stringify(Array.isArray(b) ? [...b].sort() : b ?? null);
      const eff = (k) => (k in ov ? ov[k] : base[k]);
      const changed = (keys) => keys.some((k) => k in ov && !same(ov[k], base[k]));
      // değişiklikte kutular yeniden çizilmez (açık tür tablosu kapanıp ilk seçim kayboluyordu); yalnızca
      // "protokolden farklı" işaretleri güncellenir. Tam çizim yalnızca "protokoldeki değere dön"de.
      let marks = [];
      const markRows = () => marks.forEach((m) => {
        const diff = changed(m.keys);
        m.node.classList.toggle("changed", diff); m.badge.hidden = !diff; m.reset.hidden = !diff;
      });
      const drawCrits = () => {
        marks = [];
        const row = (flag, label, keys, editor, desc, bool = false) => {
          // evet / hayır ölçütlerinde (geri çekilmiş, ön baskı) tek kutu: hem uygulanır hem değeri olur
          const on = bool ? checkbox(t(label), !!c[flag] && !!eff(keys[0]), (v) => { c[flag] = v; ov[keys[0]] = v; preview(); markRows(); })
            : checkbox(t(label), !!c[flag], (v) => { c[flag] = v; preview(); });
          const reset = el("button", { type: "button", class: "link", text: t("protokoldeki değere dön") });
          reset.addEventListener("click", () => { keys.forEach((k) => delete ov[k]); dirty = true; drawCrits(); preview(); });
          const badge = el("span", { class: "mini-tag warn", text: t("protokolden farklı") });
          const node = el("div", { class: "rs-crit rs-crit-edit" }, el("div", { class: "rs-crit-head" }, on, badge, reset),
            editor, desc ? el("p", { class: "hint", text: t(desc) }) : null);
          marks.push({ node, badge, reset, keys });
          return node;
        };
        const set = (k, v) => { ov[k] = v; preview(); markRows(); };
        const yf = el("input", { type: "number", min: 1000, max: 2100, inputmode: "numeric", value: eff("year_from") ?? "", "aria-label": t("Başlangıç yılı") });
        const yt = el("input", { type: "number", min: 1000, max: 2100, inputmode: "numeric", value: eff("year_to") ?? "", "aria-label": t("Bitiş yılı") });
        yf.addEventListener("change", () => set("year_from", yf.value ? Number(yf.value) : null));
        yt.addEventListener("change", () => set("year_to", yt.value ? Number(yt.value) : null));
        const sets = Object.fromEntries(["formats_include", "formats_exclude"].map((k) => [k, new Set(eff(k) || [])]));
        const axis = axisEditor(sets, "Yayın türü (biçim)", null, catalog.formats, catalog.format_groups, "formats_include", "formats_exclude", () => {
          ov.formats_include = [...sets.formats_include]; ov.formats_exclude = [...sets.formats_exclude]; preview(); markRows();
        });
        crits.replaceChildren(
          row("retracted", "Geri çekilmiş yayınları ve düzeltme / geri çekme / endişe bildirimlerini dışla", ["exclude_retracted"], null,
            "Kaynağın ya da Retraction Watch'ın geri çekilmiş olarak işaretlediği eserler ve bütün kayıtları bildirim olan eserler.", true),
          row("years", "Yıl aralığı", ["year_from", "year_to"], el("div", { class: "rs-crit-years" }, yf, el("span", { text: "–" }), yt),
            "Eserin yılı: yayımlanmış hâlinin yılı, yoksa kayıtlardaki en geç yıl. Boş: sınır yok. Yılı bilinmeyen eserler dışlanmaz; kayıtlarının yılları 1 yıldan çok farklı olanlar işaretlenir."),
          row("src_language", "Yayın dili: kaynağın bildirdiği dil İngilizce değilse dışla", [], null,
            "Kaynağın bildirdiği (ya da elle düzeltilmiş) dile göre. Kaynakta dili olmayan eserler dışlanmaz; m. Dil tespiti adımında değerlendirilir."),
          row("formats", "Yayın türü (güvenilir)", ["formats_include", "formats_exclude"], axis,
            "Yalnızca yayın türü güvenilir bilinen eserlere uygulanır (PubMed / Europe PMC ya da “dergi makalesi / diğer” dışındaki türler)."),
          row("preprints", "Yalnızca ön baskısı olan eserleri dışla", ["exclude_preprints"], null, null, true));
        markRows();
        if (!s.accessible) crits.querySelectorAll("input, button").forEach((x) => { x.disabled = true; });
      };
      const node = el("div", { class: "wiz-form" },
        el("h4", { class: "wiz-sub", text: t("Geri çekilme verisi") }), prep.node,
        el("h4", { class: "wiz-sub", text: t("Eleme ölçütleri") }),
        el("p", { class: "field-help", text: t("Ölçütler protokolden (c) gelir ve burada değiştirilebilir (protokol değişmez; farklı olanlar işaretlenir ve yöntem bölümü için saklanır). Kutusu işaretli olmayan ölçüt uygulanmaz. Bilgisi kesin olmayan eser dışlanmaz. Çalışma türü burada uygulanmaz.") }),
        crits, s.accessible ? pubtypeBox() : null, el("h4", { class: "wiz-sub", text: t("Sonuç") }), out);
      if (s.state === "done" || s.state === "stale") {
        const open = el("button", { type: "button", class: "secondary small", text: t("Eser kararlarını aç") });
        open.addEventListener("click", () => decisionDialog(t("Ön eleme: eser kararları"), "exclude", "auto"));
        const cp = d.checkpoint ? el("p", { class: "msg ok", text: t(`Kontrol noktası onaylandı: ${nf.format(d.checkpoint.removed || 0)} eser çalışma tablosundan çıkarıldı (karar geçmişinde ve PRISMA'da kalır).`) }) : null;
        node.append(cp, el("div", { class: "actions rs-decision-open" }, open,
          el("a", { href: `/library?research_id=${pid}&research_included=1`, text: t("Havuzdaki eserleri Kütüphane'de göster →") })),
          el("p", { class: "hint", text: t("Dışlanan bir eseri geri getirmek için kararını “Dahil et” yapın: eser havuza döner, sonraki tamamlanmış adımlar güncellenmeli olur.") }));
      }
      // 4.4.12 türü güvenilir bilinmeyen havuz eserleri için yapay zekâ tür önerisi; uygulanan tür eserin türü olarak
      // (elle düzeltme) yazılır ve yayın türü ölçütüne girer (önizleme yeniden hesaplanır)
      function pubtypeBox() {
        const jd = aiJudge("pubtype", { researchId: pid, onApplied: () => preview() });
        return el("div", {}, el("h4", { class: "wiz-sub", text: t("Türü güvenilir bilinmeyen eserler") }),
          el("p", { class: "field-help", text: t("Kaynak yalnızca “dergi makalesi / diğer” dediği için yayın türü ölçütü uygulanamayan havuz eserleri. Yapay zekâya türlerini sorup önerileri onaylarsanız tür eserin türü olarak yazılır ve bu adımın yayın türü ölçütüne girer. Adım tamamlandıysa “Değişiklikleri onayla” ile yeniden onaylayın. Kütüphane genelindeki sayılar: Admin > Ayarlar > Yayın türleri.") }),
          jd.node);
      }
      api(`/api/research/${pid}/screen/protocol`).then((b) => { base = b; drawCrits(); })
        .catch((err) => crits.replaceChildren(el("p", { class: "msg err", text: err.message })));
      // tamamlanmış adımda kayıtlı sayılar gösterilir; ölçüt değişince (ya da istenince) yeniden hesaplanır (gerçek
      // veride hesap dakikalar sürüyordu, adım her açıldığında baştan yapılıyordu)
      if (s.state === "done" && d.counts?.total != null) {
        const again = el("button", { type: "button", class: "btn", text: t("Sayıları yeniden hesapla") });
        again.addEventListener("click", () => preview());
        out.replaceChildren(...[screenTable(d.counts, false), s.accessible ? el("div", { class: "actions" }, again) : null].filter(Boolean));
      } else if (s.accessible) preview(); else if (d.counts?.total != null) out.replaceChildren(screenTable(d.counts, false));
      let confirmN = null, keepGold = false;
      return {
        node,
        value: () => ({ ...prep.value(), criteria: value(), confirm: confirmN, keep_gold: keepGold }),
        // kontrol noktası: onay penceresi (nedene göre sayılar, örnekler, altın set); onaylanınca dışlananlar
        // çalışma tablosundan çıkarılır
        confirm: async (busy) => {
          confirmN = null; keepGold = false;
          const calc = async (data) => {
            busy(t("Onay için eleme sayıları hesaplanıyor; büyük havuzda bir iki dakika sürebilir…"));
            try { return await api(`/api/research/${pid}/screen/preview`, data); } finally { busy(null); }
          };
          let r;
          try { r = await calc({ criteria: value() }); }
          catch (err) { toast("err", err.message); return false; }
          const lost = r.gold_lost_items || [];
          if (!r.excluded && !lost.length) return true;
          if (lost.length) {
            const keep = await confirmDialog({ title: t("Altın setten elenecek eserler"), confirmText: t("Havuzda tutarak devam et"),
              message: t(`Altın setteki ${lost.length} eser bu ölçütlerle elenecek. Ölçütleri gözden geçirin ya da bu eserleri havuzda tutun (kararınız olarak kaydedilir).`),
              extra: el("ul", {}, ...lost.map((x) => el("li", { text: `${x.title || "#" + x.id} · ${t(catalog.screen_reasons[x.reason] || x.reason || "")}` }))) });
            if (!keep) return false;
            keepGold = true;
            try { r = await calc({ criteria: value(), keep_gold: true }); }
            catch (err) { toast("err", err.message); return false; }
            if (!r.excluded) return true;
          }
          const lines = (r.steps || []).filter((x) => x.removed).map((x) => el("li", { text: `${t(catalog.screen_reasons[x.reason] || x.reason)}: ${nf.format(x.removed)}` }));
          const ok = await confirmDialog({ title: t("Kontrol noktası: ön eleme"), confirmText: t(`${nf.format(r.excluded)} eseri çıkar`), danger: true,
            message: t(`Ön elemede ${nf.format(r.excluded)} eser dışlanacak ve çalışma tablosundan çıkarılacak; ${nf.format(r.included)} eser havuzda kalır. Kararlar karar geçmişinde ve PRISMA'da kalır, dışlanan eser sonradan “Dahil et” ile geri getirilebilir.`),
            extra: el("div", {}, el("ul", {}, ...lines),
              r.review_total ? uncertainNote(r) : null,
              r.gold_total ? el("p", { class: "hint", text: t(`Altın set: ${nf.format(r.gold_total)} eserden elenen yok.`) }) : null,
              (r.samples || []).length ? el("details", {}, el("summary", { text: t("Örnek dışlananlar") }),
                el("ul", {}, ...r.samples.map((x) => el("li", { text: `${t(catalog.screen_reasons[x.reason] || x.reason)} · ${x.title || "#" + x.id}${x.year ? ` (${x.year})` : ""}` })))) : null) });
          if (ok) confirmN = r.excluded;
          return ok;
        },
      };
    },
    // j. Anahtar kelime taraması (4.1.4, B4; kontrol noktası A): kavram gruplarının terimleri her eserin başlığında ve
    // anahtar kelime / özetinde aranır; sınıflar (tam / kısmi / yok / bilgisiz), kısmi eşleşmelerde yapay zekâ önerisi,
    // eleme adaylarından kaçak denetimi, onayla çalışma tablosundan çıkarma
    topic_screen(s) {
      const d = s.data || {};
      const kwGroups = project.steps.find((x) => x.key === "keywords")?.data?.groups || [];
      const fromKw = () => kwGroups.filter((g) => (g.terms || []).some((x) => x.trim())).map((g) => ({ concept: g.concept || "", terms: [...g.terms], required: true }));
      const c = { exclude_query: "", partial_ai: false, keep_sparse: false, sparse_rank: false, sparse_top: 20, exclude_reviews: false,
                  review_signals: [...catalog.review_default], ...(d.criteria || {}) };
      if (!Array.isArray(c.groups)) c.groups = fromKw();
      const note = textArea("rsTopicNote", d.note, 2, { maxlength: 1000 });
      const n = (x) => nf.format(x || 0);
      const xq = textArea("rsTopicX", c.exclude_query, 2, { maxlength: catalog.query_max, class: "mono", placeholder: t("Örn. animal* OR mice OR rat*") });
      xq.addEventListener("input", () => { c.exclude_query = xq.value; stale(); });
      // --- kavram grupları
      const groupsBox = el("div", { class: "rs-kw-groups" });
      const termInfo = new Map();   // terim (küçük harf) → /topic/terms sonucu
      const termTag = (term) => {
        const x = termInfo.get(term.toLowerCase());
        if (!x) return null;
        if (!x.searchable) return el("span", { class: "mini-tag err", text: t("aranamıyor") });
        if (!x.any) return el("span", { class: "mini-tag warn", text: t("havuzda yok") });
        return el("span", { class: "mini-tag" + (x.broad ? " warn" : ""), title: t(`başlıkta ${n(x.title)} · anahtar kelime / özette ${n(x.body)}`),
                            text: `${n(x.any)}${x.broad ? " · " + t("çok geniş") : ""}` });
      };
      const drawGroups = () => {
        groupsBox.replaceChildren(...c.groups.map((g, i) => {
          const concept = el("input", { type: "text", value: g.concept || "", maxlength: 120, placeholder: t("Kavram (ör. Sepsis)"), "aria-label": t("Kavram") });
          concept.addEventListener("input", () => { g.concept = concept.value; stale(); });
          const terms = el("textarea", { rows: Math.min(8, Math.max(3, g.terms.length + 1)), class: "mono", "aria-label": t("Terimler (satır başına bir)"),
                                         placeholder: t("Satır başına bir terim; * ile önek (predict*)") });
          terms.value = g.terms.join("\n");
          terms.addEventListener("input", () => { g.terms = terms.value.split("\n").map((x) => x.trim()).filter(Boolean); stale(); });
          const req = checkbox(t("Zorunlu (eserde geçmeli)"), g.required !== false, (on) => { g.required = on; stale(); });
          const del = el("button", { type: "button", class: "link danger-link", text: t("Grubu sil") });
          del.addEventListener("click", () => { c.groups.splice(i, 1); drawGroups(); stale(); });
          const tags = g.terms.map((x) => { const tag = termTag(x); return tag ? el("span", { class: "rs-kw-term" }, el("span", { text: x }), tag) : null; }).filter(Boolean);
          return el("div", { class: "rs-kw-group" }, el("div", { class: "rs-kw-head" }, el("b", { text: `${i + 1}.` }), concept, req, del),
            terms, tags.length ? el("div", { class: "rs-kw-terms" }, ...tags) : null);
        }));
        if (!s.accessible) groupsBox.querySelectorAll("input, textarea, button").forEach((x) => { x.disabled = true; });
      };
      const addBtn = el("button", { type: "button", class: "secondary small", text: t("Kavram grubu ekle") });
      addBtn.addEventListener("click", () => { c.groups.push({ concept: "", terms: [], required: true }); drawGroups(); });
      const resetBtn = el("button", { type: "button", class: "link", text: t("d. adımdaki gruplara dön") });
      resetBtn.addEventListener("click", () => { c.groups = fromKw(); termInfo.clear(); drawGroups(); stale(); });
      const countBtn = el("button", { type: "button", class: "secondary small", text: t("Terimleri say") });
      countBtn.addEventListener("click", async () => {
        countBtn.disabled = true;
        try {
          const r = await api(`/api/research/${pid}/topic/terms`, { criteria: { groups: c.groups } });
          for (const g of r.groups) for (const x of g.terms) termInfo.set(x.term.toLowerCase(), x);
          drawGroups();
        } catch (err) { toast("err", err.message); }
        countBtn.disabled = !s.accessible;
      });
      // yapay zekâdan terim önerisi (d. adımının istemi, mevcut gruplar geliştirilir): yeni terimler sayılarıyla
      // gösterilir, kullanıcı seçtiklerini ekler
      const sugBox = el("div", { class: "rs-kw-sug" });
      // önerilen terimler ([{i: grup sırası, concept, terms}]) sayılarıyla; kullanıcı seçtiklerini ekler
      const showTerms = async (box, fresh, r, intro) => {
          if (!fresh.length) { box.replaceChildren(el("p", { class: "hint", text: t("Yapay zekâ yeni terim önermedi.") })); return; }
          const cnt = await api(`/api/research/${pid}/topic/terms`, { criteria: { groups: fresh.map((g) => ({ concept: g.concept, terms: g.terms })) } }).catch(() => null);
          for (const g of cnt?.groups || []) for (const x of g.terms) termInfo.set(x.term.toLowerCase(), x);
          const picks = [];
          const lists = fresh.map((g) => el("div", { class: "rs-kw-sug-group" },
            el("b", { text: c.groups[g.i] ? `${g.i + 1}. ${c.groups[g.i].concept || ""}` : `${t("Yeni grup")}: ${g.concept}` }),
            el("div", { class: "rs-kw-terms" }, ...g.terms.map((x) => {
              const info = termInfo.get(x.toLowerCase());
              const box = checkbox(x, !!info?.any && !info.broad, () => {});
              picks.push({ i: g.i, concept: g.concept, term: x, box });
              return el("span", { class: "rs-kw-term" }, box, termTag(x));
            }))));
          const add = el("button", { type: "button", class: "small", text: t("Seçilenleri ekle") });
          add.addEventListener("click", () => {
            for (const p of picks) {
              if (!p.box.querySelector("input").checked) continue;
              if (!c.groups[p.i]) c.groups[p.i] = { concept: p.concept, terms: [], required: true };
              if (!c.groups[p.i].terms.some((x) => x.toLowerCase() === p.term.toLowerCase())) c.groups[p.i].terms.push(p.term);
            }
            box.replaceChildren(); drawGroups(); stale();
          });
          box.replaceChildren(el("div", { class: "msg info" },
            el("p", { text: intro }),
            ...lists, r.advice ? el("p", { class: "hint", text: r.advice }) : null, aiCheckNote(), el("div", { class: "actions" }, add)));
      };
      const sugBtn = el("button", { type: "button", class: "secondary small", text: t("Yapay zekâdan terim öner") });
      sugBtn.addEventListener("click", async () => {
        sugBtn.disabled = true;
        sugBox.replaceChildren(bookLoader(t("Yapay zekâ terim öneriyor…")));
        try {
          const r = await api(`/api/research/${pid}/ai/keywords`, { groups: c.groups });
          const fresh = r.groups.map((g, i) => {
            const have = new Set(((c.groups[i] || {}).terms || []).map((x) => x.toLowerCase()));
            return { i, concept: g.concept, terms: g.terms.filter((x) => !have.has(x.toLowerCase())) };
          }).filter((g) => g.terms.length);
          await showTerms(sugBox, fresh, r, t(`Önerilen yeni terimler (${r.provider} · ${r.model}); sayı: taramaya giren eserlerde geçtiği eser. Havuzda hiç geçmeyen ve çok geniş terimler seçili gelmez.`));
        } catch (err) { sugBox.replaceChildren(el("p", { class: "msg err", text: err.message })); }
        finally { sugBtn.disabled = !s.accessible; }
      });
      // --- seçenekler
      const partialAi = checkbox(t("Özeti olan kısmi eşleşmeleri de yapay zekâya / elle karara bırak (varsayılan: eleme adayı)"),
        c.partial_ai, (on) => { c.partial_ai = on; stale(); });
      // Bilgisiz eserler: eleme adayı (hepsi) / benzerliğe göre sırala (en benzer dilim yapay zekâ bandına) / havuzda bırak
      const sparseMode = () => (c.keep_sparse ? "keep" : c.sparse_rank ? "rank" : "cand");
      const topIn = el("input", { type: "number", min: 1, max: 100, value: c.sparse_top || 20, class: "rs-ai-batch", "aria-label": t("En benzer dilim (%)") });
      topIn.addEventListener("input", () => { c.sparse_top = Math.max(1, Math.min(100, Number(topIn.value) || 20)); stale(); });
      const sparse = el("fieldset", { class: "rs-kw-sparse" }, el("legend", { text: t("Bilgisiz eserler (özeti yok, başlıkta hiçbir grup yok)") }),
        ...[["cand", "Eleme adayı (kaçak denetimine girer)"], ["rank", "Başlığı araştırma konusuna benzerliğe göre sırala: en benzer dilim yapay zekâ bandına, kalanı eleme adayı"],
            ["keep", "Dışlama; havuzda bırak"]].map(([v, label]) => {
          const r = el("input", { type: "radio", name: `rsSparse${pid}`, value: v, checked: sparseMode() === v, disabled: !s.accessible });
          r.addEventListener("change", () => { c.keep_sparse = v === "keep"; c.sparse_rank = v === "rank"; stale(); });
          return el("label", { class: "check" }, r, " ", t(label), v === "rank" ? el("span", { class: "hint" }, " · ", t("en benzer"), " %", topIn) : null);
        }),
        el("p", { class: "field-help", text: t("Sıralama gömme modeliyle yapılır (n. Konu benzerliği ile aynı model, Admin > Ayarlar > Yapay zekâ > Görev yönlendirme); konu metni protokolden kurulur. Seçip taslağı kaydedin, sonra Sonuç bölümünde “Bilgisiz eserleri sırala”ya basın.") }));
      const sigBox = el("div", { class: "rs-topic-fields rs-review-signals" + (c.exclude_reviews ? "" : " off") },
        ...Object.entries(catalog.review_signals).map(([k, label]) => checkbox(t(label), c.review_signals.includes(k), (on) => {
          c.review_signals = Object.keys(catalog.review_signals).filter((x) => (x === k ? on : c.review_signals.includes(x)));
          stale();
        })));
      const reviews = checkbox(t("Derlemeleri dışla (anlatı, sistematik, kapsam derlemesi, meta-analiz, bibliyometrik analiz…)"),
        c.exclude_reviews, (on) => { c.exclude_reviews = on; sigBox.classList.toggle("off", !on); stale(); });
      const runBtn = el("button", { type: "button", text: t("Taramayı başlat"), disabled: !s.accessible });
      runBtn.addEventListener("click", () => preview());
      const staleNote = el("span", { class: "hint", hidden: true, text: t("Gruplar ya da seçenekler değişti; sonuçları görmek için “Taramayı başlat”a basın. Kaçak denetimi örneklemi de yenilenmeli.") });
      let shown = false, dirtyCrit = false;
      const stale = () => { dirtyCrit = true; if (shown) { staleNote.hidden = false; out.classList.add("rs-stale"); } };
      const idxBox = el("div", { class: "rs-topic-index" });
      const out = el("div", { class: "rs-merge-out" });
      const leakBox = el("div", { class: "rs-leak" });
      const aiBox = el("details", { class: "rs-new rs-ai-panel" });
      let seq = 0, poll = null, wasRunning = false;
      const criteria = () => ({ ...c, groups: c.groups.map((g) => ({ ...g, terms: g.terms.filter(Boolean) })), exclude_query: xq.value });
      const drawIndex = (idx, task) => {
        if (!idx) return;
        const running = task && task.state === "running";
        const pct = idx.works ? Math.round((idx.indexed / idx.works) * 100) : 0;
        const btn = el("button", { type: "button", class: idx.missing ? "small" : "secondary small",
          text: idx.indexed ? t("Dizini güncelle") : t("Arama dizinini hazırla"), disabled: running || !idx.missing || !s.accessible });
        btn.addEventListener("click", async () => {
          btn.disabled = true;
          try { const r = await api(`/api/research/${pid}/topic/index`, {}); drawIndex(idx, r.task); watch(); }
          catch (err) { toast("err", err.message); btn.disabled = false; }
        });
        idxBox.className = "rs-topic-index msg " + (running ? "info" : idx.missing ? "warn" : "ok");
        idxBox.replaceChildren(...[
          el("div", { class: "rs-topic-index-row" },
            el("span", { text: running ? t("Arama dizini hazırlanıyor")
              : idx.missing ? t(`Arama dizini (${n(idx.works)} aday eser): ${n(idx.indexed)} eser güncel; ${n(idx.missing)} eser eksik ya da eski.`)
              : t(`Arama dizini güncel: ${n(idx.works)} aday eser.`) }), btn),
          el("p", { class: "hint", text: t("Dizine ve taramaya yalnızca önceki adımlardan geçen eserler girer. Bir eserin farklı kaynaklardan (PubMed, Europe PMC, OpenAlex…) gelen tüm kayıtları birlikte aranır; bu yüzden kayıt sayısı eser sayısından büyüktür.") }),
          running ? jobProgress(task, { label: task.stage }) : idx.missing ? el("div", { class: "bar" }, el("div", { style: `width:${pct}%` })) : null].filter(Boolean));
      };
      const watch = () => {
        clearTimeout(poll);
        poll = setTimeout(async () => {
          if (!node.isConnected) return;
          let r;
          try { r = await api(`/api/research/${pid}/topic`); } catch { return; }
          const running = r.task?.state === "running" || r.rank_task?.state === "running";
          drawIndex(r.index, r.task);
          if (r.rank_task || rankTask) { rankTask = r.rank_task; drawRank(); }
          if (running) { wasRunning = true; watch(); }
          else if (wasRunning) { wasRunning = false; const f = await api(`/api/research/${pid}/topic?fresh=true`).catch(() => null); if (f) drawIndex(f.index, null); if (c.groups.length) preview(); }
        }, 2000);
      };
      const reason = (k) => t(catalog.screen_reasons[k] || catalog.kw_classes[k] || k);
      const sample = (title, items) => items?.length ? el("details", { class: "rs-samples" }, el("summary", { text: `${title} (${items.length})` }),
        el("ul", {}, ...items.map((x) => el("li", {}, el("a", { class: "rs-title", href: `/library?record=${x.id}&research_id=${pid}`, text: x.title || `#${x.id}` }),
          x.year ? el("span", { class: "hint", text: ` (${x.year})` }) : null)))) : null;
      const result = (r) => {
        const cn = r.counts || r;
        if (!cn || cn.classes == null) return el("p", { class: "hint", text: t(`Taramaya giren ${n(r.total)} eser. Kavram gruplarına terim ekleyin.`) });
        const cls = el("table", { class: "about-table rs-merge-sum" }, el("caption", { class: "hint", text: t("Eserlerin sınıfı (zorunlu kavram gruplarına göre)") }),
          el("tbody", {}, ...Object.entries(catalog.kw_classes).map(([k, label]) => el("tr", {}, el("th", { text: t(label) }), el("td", { text: n(cn.classes[k]) })))));
        const grp = el("table", { class: "about-table rs-merge-sum" }, el("caption", { class: "hint", text: t("Kavram grubu başına eşleşen eser") }),
          el("thead", {}, el("tr", {}, el("th", { text: t("Grup") }), el("th", { text: t("Başlıkta") }), el("th", { text: t("Anahtar kelime / özette") }), el("th", { text: t("Toplam") }))),
          el("tbody", {}, ...(cn.groups || []).map((g, i) => el("tr", {}, el("th", { text: `${i + 1}. ${g.concept || ""}${g.required ? "" : " (" + t("isteğe bağlı") + ")"}` }),
            el("td", { text: n(g.title) }), el("td", { text: n(g.body) }), el("td", { text: n(g.any) })))));
        const sm = r.samples || {};
        return el("div", {},
          screenTable(cn, false), cls, grp, rankBox(cn.rank),
          cn.reviews ? el("p", { class: "hint" }, t(`Derleme olarak tanınan: ${n(cn.reviews.total)} eser`), " — ",
            ...Object.keys(catalog.review_signals).filter((k) => k in cn.reviews).flatMap((k, i) => [i ? " · " : "",
              el("span", { text: `${t(REVIEW_SIGNAL_SHORT[k])}: ${n(cn.reviews[k])}` })])) : null,
          cn.gold_total ? el("p", { class: cn.gold_lost?.length ? "msg warn" : "hint", text: cn.gold_lost?.length
            ? t(`Altın setteki ${n(cn.gold_lost.length)} eser elenecek: terimleri gözden geçirin.`) : t(`Altın set: ${n(cn.gold_total)} eserden elenen yok.`) }) : null,
          ...Object.keys(catalog.kw_classes).map((k) => sample(t(`Örnek: ${t(catalog.kw_classes[k]).split(":")[0]}`), sm[k])),
          ...["topic_exclude", "topic_review"].map((k) => sample(t(`Örnek dışlanan: ${reason(k)}`), sm[k])));
      };
      // --- Bilgisiz eserlerin sıralaması (gömme benzerliği; görev kw_rank)
      let rankTask = null, lastRank = null;
      const rankEl = el("div", { class: "rs-kw-rank" });
      const rankBox = (rk) => { lastRank = rk; drawRank(); return rankEl; };
      const drawRank = () => {
        const rk = lastRank;
        if (!rk && !rankTask) { rankEl.replaceChildren(); return; }
        const running = rankTask?.state === "running";
        const btn = el("button", { type: "button", class: rk?.missing ? "small" : "secondary small", disabled: running || !s.accessible,
                                   text: rk?.scored ? t("Sıralamayı güncelle") : t("Bilgisiz eserleri sırala") });
        btn.addEventListener("click", async () => {
          btn.disabled = true;
          try { await saveDraft(); const r = await api(`/api/research/${pid}/topic/rank`, {}); rankTask = r.task; wasRunning = true; drawRank(); watch(); }
          catch (err) { toast("err", err.message); btn.disabled = false; }
        });
        rankEl.replaceChildren(el("div", { class: "msg " + (running ? "info" : rk?.missing ? "warn" : "ok") },
          running ? jobProgress(rankTask, { label: rankTask.stage })
            : el("p", { text: !rk ? "" : rk.missing ? t(`Bilgisiz ${n(rk.sparse)} eserden ${n(rk.missing)} tanesi sıralanmadı (${rk.model}); sıralanmayanlar eleme adayı sayılır, tamamlamak için sıralama bitmeli.`)
              : t(`Bilgisiz ${n(rk.sparse)} eser sıralandı (${rk.model}): en benzer ${n(rk.top)} eser (benzerlik ≥ ${rk.cut ?? "–"}) yapay zekâ bandında, kalanı eleme adayı.`) }),
          el("div", { class: "actions" }, btn)));
      };
      // --- kaçak denetimi: eleme adaylarından örneklem, kullanıcı ilgili / ilgisiz işaretler
      let leakState = null, candidates = 0, leakAi = null, leakPoll = null;
      const leakSug = el("div", { class: "rs-kw-sug" });
      const AI_LEAK = { include: "İlgili", exclude: "İlgisiz", maybe: "Belirsiz" };
      const disagree = (x) => !!(x.label && x.ai && x.ai.decision !== "maybe" && (x.label === "relevant") !== (x.ai.decision === "include"));
      // büyük modelin görüşü (ai_screen, aşama leak): karar değildir, işaretleri kullanıcı koyar
      const leakAiBox = (lk) => {
        const st = leakAi;
        if (!lk?.n || !lk.fresh) return null;
        const running = st?.task?.state === "running";
        const parts = [el("p", { class: "hint", text: t("İsterseniz örneklem büyük yerel modele de sorulur (görev yönlendirmede “kaçak denetimi” görevi): her esere İlgili / İlgisiz / Belirsiz görüşü ve gerekçesi yazılır. Görüş karar değildir; işaretleri siz koyarsınız. Görüşü işaretinizle çelişen eserler vurgulanır: o eserlere yeniden bakın.") }), aiCheckNote()];
        if (st && !st.provider) parts.push(el("p", { class: "msg warn" }, st.provider_error || t("Sağlayıcı seçilmemiş."), " ", el("a", { href: "/admin#settings/ai", text: t("Yapay zekâ ayarları") })));
        else if (running) parts.push(el("div", { class: "msg info" }, jobProgress(st.task, { label: st.task.stage })));
        else {
          if (st?.task?.result?.summary) parts.push(el("p", { class: st.task.result.stopped ? "msg warn" : "hint", text: t(st.task.result.summary) }));
          else if (st?.task?.error) parts.push(el("p", { class: "msg err", text: st.task.error }));
          const pending = st ? st.pending : lk.n - (lk.ai_n || 0);
          const ask = el("button", { type: "button", class: "secondary small", disabled: !s.accessible || !pending || st?.task_other,
                                     text: st?.provider ? t(`Büyük modele de sor (${st.provider.name} · ${st.provider.model}; ${n(pending)} eser)`) : t("Büyük modele de sor") });
          ask.addEventListener("click", async () => {
            ask.disabled = true;
            try { const r = await api(`/api/research/${pid}/ai/screen/leak`, { batch: 1 }); leakAi = { ...(leakAi || {}), task: r.task }; drawLeak(leakState); watchLeakAi(); }
            catch (err) { toast("err", err.message); ask.disabled = false; }
          });
          parts.push(el("div", { class: "actions" }, ask));
        }
        return el("div", { class: "rs-leak-ai" }, ...parts);
      };
      const loadLeakAi = async () => { try { leakAi = await api(`/api/research/${pid}/ai/screen/leak`); } catch { leakAi = null; } return leakAi; };
      const watchLeakAi = () => {
        clearTimeout(leakPoll);
        leakPoll = setTimeout(async () => {
          if (!node.isConnected) return;
          const st = await loadLeakAi();
          if (st?.task?.state === "running") { drawLeak(leakState); watchLeakAi(); return; }
          try { drawLeak(await api(`/api/research/${pid}/topic/leak`)); } catch { drawLeak(leakState); }
        }, 2500);
      };
      const drawLeak = (lk) => {
        leakState = lk;
        const items = [el("p", { class: "field-help", text: t("Anahtar kelimeyle elenecek eserlerden (yok ve bilgisiz sınıfları) havuzun büyüklüğüne göre 10–50 eserlik rastgele örneklem çekilir; her eseri başlığına ve özetine bakarak ilgili ya da ilgisiz işaretleyin. İlgili eser çıkarsa terimler eksiktir: o eserin terimlerini gruplara ekleyip yeni örneklem çekin. Kontrol noktası ancak örneklemin hepsi işaretlenip ilgili eser çıkmazsa onaylanır.") })];
        const draw = el("button", { type: "button", class: lk?.n && lk.fresh ? "secondary small" : "small", text: lk?.n ? t("Yeni örneklem çek") : t("Örneklem çek"),
                                    disabled: !s.accessible || !candidates });
        draw.addEventListener("click", async () => {
          if (dirtyCrit) await saveDraft().catch(() => {});
          draw.disabled = true;
          try { drawLeak(await api(`/api/research/${pid}/topic/leak`, { criteria: criteria() })); }
          catch (err) { toast("err", err.message); draw.disabled = false; }
        });
        if (!candidates) items.push(el("p", { class: "hint", text: t("Anahtar kelimeyle elenecek eser yok; kaçak denetimi gerekmez.") }));
        if (lk?.n) {
          items.push(el("p", { class: "msg " + (!lk.fresh ? "warn" : lk.found ? "err" : lk.complete ? "ok" : "info"), text: !lk.fresh
            ? t("Ölçütler örneklem çekildikten sonra değişti: yeni örneklem çekin.")
            : lk.found ? t(`${n(lk.found)} ilgili eser bulundu: terimleri genişletip (aşağıda “Kaçan eserlerden terim öner”) yeni örneklem çekin.`)
            : lk.complete ? t(`Örneklemdeki ${n(lk.n)} eserin hiçbiri ilgili değil. Tahmini kaçak oranı üst sınırı ≈ %${Math.round((lk.upper || 0) * 100)} (3 / n kuralı).`)
            : t(`${n(lk.labeled)} / ${n(lk.n)} eser işaretlendi.`) }));
          items.push(el("ul", { class: "rs-leak-list" }, ...(lk.items || []).map((x) => {
            const mk = (lab, txt, cls) => {
              const b = el("button", { type: "button", class: (x.label === lab ? "" : "secondary ") + "small " + cls, text: t(txt), "aria-pressed": String(x.label === lab), disabled: !s.accessible });
              b.addEventListener("click", async () => {
                try {
                  const r = await api(`/api/research/${pid}/topic/leak/label`, { record_id: x.id, label: x.label === lab ? null : lab });
                  x.label = x.label === lab ? null : lab;
                  x.disagree = disagree(x);
                  drawLeak({ ...leakState, ...r, items: leakState.items, fresh: leakState.fresh, ai_n: leakState.ai_n,
                             disagree: leakState.items.filter((y) => y.disagree).length });
                } catch (err) { toast("err", err.message); }
              });
              return b;
            };
            const a = x.ai;
            return el("li", { class: x.disagree ? "rs-leak-disagree" : "" }, el("div", { class: "rs-leak-item" },
              el("a", { class: "rs-title", href: `/library?record=${x.id}&research_id=${pid}`, target: "_blank", text: x.title || `#${x.id}` }),
              x.year ? el("span", { class: "hint", text: ` (${x.year})` }) : null,
              x.abstract ? el("p", { class: "hint rs-leak-abs", text: x.abstract }) : el("p", { class: "hint", text: t("(özet yok)") }),
              a ? el("p", { class: "hint rs-leak-ai-line" },
                el("span", { class: "mini-tag" + (a.decision === "include" ? " warn" : ""), text: `${t("YZ")}: ${t(AI_LEAK[a.decision] || a.decision)}${a.confidence != null ? ` · %${Math.round(a.confidence * 100)}` : ""}` }),
                " ", a.rationale || "", a.quote ? ` “${a.quote}”` : "", x.disagree ? el("b", { text: " · " + t("işaretinizle çelişiyor") }) : null) : null),
              el("div", { class: "rs-gap-edit" }, mk("relevant", "İlgili", ""), mk("irrelevant", "İlgisiz", "")));
          })));
        }
        if (lk?.n && lk.fresh) items.push(leakAiBox(lk));
        if (lk?.disagree) items.push(el("p", { class: "msg warn", text: t(`Yapay zekânın görüşü ${n(lk.disagree)} eserde işaretinizle çelişiyor (vurgulu); bu eserlere yeniden bakın.`) }));
        const termBtn = lk?.found ? el("button", { type: "button", class: "small", text: t("Kaçan eserlerden terim öner"), disabled: !s.accessible }) : null;
        termBtn?.addEventListener("click", async () => {
          termBtn.disabled = true;
          leakSug.replaceChildren(bookLoader(t("Yapay zekâ terim öneriyor…")));
          try {
            const r = await api(`/api/research/${pid}/topic/leak/terms`, { groups: c.groups });
            await showTerms(leakSug, r.groups, r, t(`İlgili işaretlediğiniz ${n(r.records)} kaçan eserin metninden önerilen terimler (${r.provider} · ${r.model}); yalnızca bu eserlerde geçen terimler gösterilir`)
              + (r.dropped?.length ? t(` (metinde geçmediği için ${n(r.dropped.length)} terim gösterilmedi)`) : "") + ". " + t("Ekledikten sonra yeni örneklem çekin."));
          } catch (err) { leakSug.replaceChildren(el("p", { class: "msg err", text: err.message })); }
          finally { termBtn.disabled = !s.accessible; }
        });
        items.push(el("div", { class: "actions" }, draw, termBtn), leakSug);
        leakBox.replaceChildren(...items.filter(Boolean));
      };
      const saveDraft = () => api(`/api/research/${pid}/steps/topic_screen`, { data: { ...d, criteria: criteria(), note: note.value }, complete: false }, "PUT")
        .then(() => { dirtyCrit = false; });
      const aiP = aiSuggestPanel(aiBox, "topic", s, { alive: () => node.isConnected, onApplied: () => preview(), onDone: () => {},
        intro: "Yapay zekâ bandındaki eserler yapay zekâya sorulur: kısmi eşleşmeler (bazı zorunlu kavramlar terimlerle bulundu, en az biri bulunamadı; çoğunun özeti yok) ve sıralama açıksa konuya en benzer Bilgisiz eserler. Soru: eksik kavram başlıkta / özette başka sözcüklerle geçiyor mu? Hariç önerisi ancak kavramın olmadığını gösteren birebir alıntıyla verilir, alıntı doğrulanmazsa Belirsiz olur. Uyguladığınız Hariç önerileri “Konu uygun değil” nedeniyle dışlanır; uygulanmayan ve Belirsiz öneriler havuzda kalır (başlık-özet taramasında değerlendirilir). Öneriler kaydedilen kavram gruplarıyla istenir (başlatınca taslak kaydedilir).",
        decisions: [["exclude", "Hariç önerileri"], ["include", "Dahil önerileri"]], pendingLabel: "Önerisi olmayan yapay zekâ bandı eseri",
        before: () => saveDraft() });
      const preview = async () => {
        const my = ++seq;
        shown = true; staleNote.hidden = true; out.classList.remove("rs-stale");
        runBtn.disabled = true;
        out.replaceChildren(bookLoader(t("Anahtar kelimeler aranıyor…")));
        let r;
        try { r = await api(`/api/research/${pid}/topic/preview`, { criteria: criteria() }); }
        catch (err) { if (my === seq) { out.replaceChildren(el("p", { class: "msg err", text: err.message })); runBtn.disabled = !s.accessible; } return; }
        if (my !== seq) return;
        runBtn.disabled = !s.accessible;
        drawIndex(r.index, r.task);
        if (r.task?.state === "running") { wasRunning = true; watch(); }
        candidates = r.counts?.candidates || 0;
        out.replaceChildren(result(r));
        drawLeak(r.leak);
      };
      const node = el("div", { class: "wiz-form" },
        idxBox,
        el("h4", { class: "wiz-sub", text: t("Kavram grupları") }),
        el("p", { class: "field-help", text: t("Gruplar d. Anahtar kelimeler adımından gelir; burada değiştirilebilir (d. adımı değişmez). Her grubun terimleri eserin başlığında ve anahtar kelime / MeSH ya da özetinde ayrı ayrı aranır (eserin tüm kayıtları birlikte). Kelimeler İngilizce kökleriyle eşleşir (network = networks); * ile önek (predict*); kısa kısaltmalar kelime olarak aranır (AI; pain, said eşleşmez). Zorunlu grupların hepsi eşleşen eser Tam, bazıları eşleşen ve özeti olmayan Kısmi (yapay zekâ / elle), özeti olup bir zorunlu grubu hiç geçmeyen Yok, özeti olmayıp başlığında hiçbir grup geçmeyen Bilgisiz sınıfındadır; Yok ve Bilgisiz eleme adayıdır.") }),
        groupsBox,
        el("div", { class: "actions" }, addBtn, countBtn, sugBtn, resetBtn), sugBox,
        el("h4", { class: "wiz-sub", text: t("Seçenekler") }), partialAi, sparse,
        field("Eşleşirse dışla (isteğe bağlı)", xq, "Havuzda kalan eserlerden bu sorguya uyanlar dışlanır (başlık, anahtar kelime, özet). AND / OR / NOT, \"ifade\", * kullanılabilir."),
        el("h4", { class: "wiz-sub", text: t("Derlemeler") }), reviews, sigBox,
        el("p", { class: "field-help", text: t("Derleme işaretleri yalnızca havuzda kalan eserlerde aranır; bir işaret yeter. Kaynağın bildirdiği tür ve başlıktaki ifade çoğu derlemeyi yakalar; dergi ve özet işaretleri daha çok derleme bulur ama yanlış pozitif riski daha yüksektir. Dışlananlar PRISMA'da “otomatik araçla dışlanan” (Derleme) olarak sayılır.") }),
        el("div", { class: "rs-prep-run" }, runBtn, staleNote),
        el("h4", { class: "wiz-sub", text: t("Sonuç") }), out,
        el("h4", { class: "wiz-sub", text: t("Yapay zekâ bandı: öneriler") }), aiBox,
        el("h4", { class: "wiz-sub", text: t("Kaçak denetimi") }), leakBox,
        field("Not (isteğe bağlı)", note, "Yöntem bölümü için: kavram grupları ve terimlerle ilgili açıklama."));
      drawGroups();
      if (s.state === "done" || s.state === "stale") {
        const open = el("button", { type: "button", class: "secondary small", text: t("Eser kararlarını aç") });
        open.addEventListener("click", () => decisionDialog(t("Anahtar kelime taraması: eser kararları"), "exclude", "topic"));
        const cp = d.checkpoint ? el("p", { class: "msg ok", text: t(`Kontrol noktası onaylandı: ${nf.format(d.checkpoint.removed || 0)} eser çalışma tablosundan çıkarıldı (karar geçmişinde ve PRISMA'da kalır).`) }) : null;
        node.append(cp, el("div", { class: "actions rs-decision-open" }, open,
          el("a", { href: `/library?research_id=${pid}&research_included=1`, text: t("Havuzdaki eserleri Kütüphane'de göster →") })),
          el("p", { class: "hint", text: t("Dışlanan bir eseri geri getirmek için kararını “Dahil et” yapın: eser havuza döner, sonraki tamamlanmış adımlar güncellenmeli olur.") }));
      }
      if (s.accessible) {
        api(`/api/research/${pid}/topic`).then((r) => {
          drawIndex(r.index, r.task);
          if (r.rank_task) { rankTask = r.rank_task; drawRank(); }
          if (r.task?.state === "running" || r.rank_task?.state === "running") { wasRunning = true; watch(); }
        }).catch(() => {});
        aiP.start();
        loadLeakAi().then((st) => { if (st?.task?.state === "running") watchLeakAi(); else if (leakState) drawLeak(leakState); });
        if (c.groups.length) preview();
        else out.replaceChildren(el("p", { class: "hint", text: t("Kavram gruplarına terim ekleyip “Taramayı başlat”a basın.") }));
      } else if (d.counts?.total != null) out.replaceChildren(result(d.counts));
      let confirmN = null, keepGold = false;
      return {
        node,
        value: () => ({ criteria: criteria(), note: note.value, confirm: confirmN, keep_gold: keepGold }),
        // kontrol noktası A: altın set, sonra nedenlere göre sayılarla onay penceresi
        confirm: async (busy) => {
          confirmN = null; keepGold = false;
          const calc = async (data) => {
            busy(t("Onay için tarama sayıları hesaplanıyor…"));
            try { return await api(`/api/research/${pid}/topic/preview`, data); } finally { busy(null); }
          };
          let r;
          try { r = await calc({ criteria: criteria() }); }
          catch (err) { toast("err", err.message); return false; }
          let cn = r.counts || {};
          const lost = r.gold_lost || [];
          if (lost.length) {
            const keep = await confirmDialog({ title: t("Altın setten elenecek eserler"), confirmText: t("Havuzda tutarak devam et"),
              message: t(`Altın setteki ${lost.length} eser anahtar kelime taramasında elenecek. Terimleri gözden geçirin ya da bu eserleri havuzda tutun (kararınız olarak kaydedilir).`),
              extra: el("ul", {}, ...lost.map((x) => el("li", { text: x.title || "#" + x.id }))) });
            if (!keep) return false;
            keepGold = true;
            try { r = await calc({ criteria: criteria(), keep_gold: true }); cn = r.counts || {}; }
            catch (err) { toast("err", err.message); return false; }
          }
          if (!cn.excluded) return true;
          const lines = (cn.steps || []).filter((x) => x.removed).map((x) => el("li", { text: `${reason(x.reason)}: ${nf.format(x.removed)}` }));
          const lk = r.leak || {};
          const ok = await confirmDialog({ title: t("Kontrol noktası A: anahtar kelime taraması"), confirmText: t(`${nf.format(cn.excluded)} eseri çıkar`), danger: true,
            message: t(`Anahtar kelime taramasında ${nf.format(cn.excluded)} eser dışlanacak ve çalışma tablosundan çıkarılacak; ${nf.format(cn.included)} eser havuzda kalır. Kararlar karar geçmişinde ve PRISMA'da kalır, dışlanan eser sonradan “Dahil et” ile geri getirilebilir.`),
            extra: el("div", {}, el("ul", {}, ...lines),
              cn.review_total ? uncertainNote(cn) : null,
              lk.n ? el("p", { class: "hint", text: t(`Kaçak denetimi: ${nf.format(lk.n)} eserlik örneklemde ilgili eser ${nf.format(lk.found)}.`)
                + (lk.upper != null ? " " + t(`Tahmini kaçak oranı üst sınırı ≈ %${Math.round(lk.upper * 100)}.`) : "") }) : null,
              cn.gold_total ? el("p", { class: "hint", text: t(`Altın set: ${nf.format(cn.gold_total)} eserden elenen yok.`) }) : null) });
          if (ok) confirmN = cn.excluded;
          return ok;
        },
      };
    },
    // r. Tam metinlerin bulunması: başlık-özette dahil / belirsiz kalan eserlerin tam metinleri — açık erişim indirme,
    // klasördeki / seçilen dosyaların eşleştirilmesi, tam metni olmayanların listesi (CSV), "Erişilemedi"
    fulltext(s) {
      const d = s.data || {};
      const note = textArea("rsFtNote", d.note, 2, { maxlength: 1000 });
      const n = (x) => nf.format(x || 0);
      const head = el("div", {}, bookLoader(t("Yükleniyor…")));
      const oaBox = el("div", { class: "rs-access-box" });
      const wizard = el("div", { class: "rs-access-box" });
      const fileTabs = el("div", { class: "rs-gap-tabs", role: "tablist" });
      const fileList = el("div", { class: "rs-linked" });
      const filePager = el("div", { class: "rs-pager" });
      const listTabs = el("div", { class: "rs-gap-tabs", role: "tablist" });
      const search = el("input", { type: "search", placeholder: t("Başlıkta ara ya da DOI"), "aria-label": t("Başlıkta ara ya da DOI") });
      const list = el("div", { class: "rs-linked" });
      const pager = el("div", { class: "rs-pager" });
      let sum = null, filter = "missing", page = 1, fstatus = "matched", fpage = 1, poll = null, busy = false, autoLink = true;
      const pagerFor = (box, total, size, cur, go) => {
        const pages = Math.max(1, Math.ceil(total / size));
        const prev = el("button", { type: "button", class: "secondary small", text: "‹", disabled: cur <= 1 });
        const next = el("button", { type: "button", class: "secondary small", text: "›", disabled: cur >= pages });
        prev.addEventListener("click", () => go(cur - 1));
        next.addEventListener("click", () => go(cur + 1));
        box.replaceChildren(prev, el("span", { class: "hint", text: `${cur} / ${pages}` }), next);
      };
      const tabsFor = (box, items, cur, pick) => box.replaceChildren(...items.map(([k, l, c]) => {
        const b = el("button", { type: "button", role: "tab", "aria-selected": String(k === cur), class: k === cur ? "small" : "secondary small", text: `${t(l)} (${n(c)})` });
        b.addEventListener("click", () => pick(k));
        return b;
      }));
      const upload1 = async (rid, file) => {
        const fd = new FormData(); fd.append("file", file);
        const res = await fetch(`/api/records/${rid}/fulltexts`, { method: "POST", body: fd });
        if (!res.ok) { let m = res.statusText; try { m = (await res.json()).detail || m; } catch {} throw new Error(m); }
      };
      // --- durum ve açık erişim
      const drawHead = () => {
        const job = sum.fetch_job, task = sum.task;
        const pct = sum.candidates ? Math.round((sum.with_fulltext / sum.candidates) * 100) : 0;
        head.replaceChildren(
          el("div", { class: "rs-scr-stats" },
            el("b", { text: t(`${n(sum.candidates)} eserin tam metni aranıyor`) }),
            el("span", { class: "mini-tag ok", text: `${t("Tam metni olan")} ${n(sum.with_fulltext)} (%${pct})` }),
            el("span", { class: "mini-tag err", text: `${t("Erişilemedi")} ${n(sum.not_retrieved)}` }),
            el("span", { class: "mini-tag todo", text: `${t("Eksik")} ${n(sum.missing)}` })),
          el("div", { class: "bar" }, el("div", { style: `width:${pct}%` })));
        const fetchBtn = el("button", { type: "button", text: t("Açık erişim tam metinleri indir"), disabled: !!job || !s.accessible || !sum.missing });
        fetchBtn.addEventListener("click", async () => {
          fetchBtn.disabled = true;
          try { await api("/api/fulltext/fetch", { research_id: pid, research_included: true }); toast("ok", t("Tam metin indirme başladı.")); refresh(); }
          catch (err) { toast("err", err.message); fetchBtn.disabled = false; }
        });
        const markRest = el("button", { type: "button", class: "secondary small", text: t(`Kalan ${nf.format(sum.missing)} eseri “Erişilemedi” işaretle`), disabled: !sum.missing || !!job || !s.accessible });
        markRest.addEventListener("click", async () => {
          if (!(await confirmDialog({ title: t("Erişilemedi"), confirmText: t("İşaretle"),
            message: t(`Tam metni olmayan ${nf.format(sum.missing)} eser “tam metne erişilemedi” olarak işaretlenecek (PRISMA: erişilemeyen raporlar).`) }))) return;
          try { await api(`/api/research/${pid}/screen/retrieval/decide`, { rest: true, decision: "exclude", reason: "not_retrieved" }); refresh(); loadList(); }
          catch (err) { toast("err", err.message); }
        });
        oaBox.replaceChildren(
          el("h4", { class: "wiz-sub", text: t("1. Açık erişim") }),
          el("div", { class: "rs-prep-run" }, fetchBtn,
            el("span", { class: "hint", text: t("PMC, Europe PMC, OpenAlex (ve Ayarlar > Tam metin'de açıksa Unpaywall, Semantic Scholar) sırayla denenir. Büyük kümelerde saatler sürebilir; iş arka planda sürer, sayfadan çıkabilirsiniz. Her PDF tam metin deposunda yer kaplar (ortalama 1–3 MB; depo alanı Ayarlar > Tam metin).") })),
          job ? jobProgress(job, { label: "Açık erişim tam metinleri indiriliyor", note: t(`${n(job.added)} tam metin eklendi`) }) : null,
          task ? jobProgress(task, { label: "Klasör eşleştiriliyor" }) : null);
        drawWizard();
        tabsFor(listTabs, [["missing", "Eksik", sum.missing], ["fulltext", "Tam metni olan", sum.with_fulltext],
          ["not_retrieved", "Erişilemedi", sum.not_retrieved]], filter, (k) => { filter = k; page = 1; loadList(); });
        restBox.replaceChildren(markRest);
        const ib = sum.inbox || {};
        tabsFor(fileTabs, [["matched", "Önerilen eşleşmeler", ib.matched], ["unmatched", "Eşleşmeyen dosyalar", ib.unmatched],
          ["linked", "Bağlananlar", ib.linked], ["error", "Okunamayanlar", ib.error]], fstatus, (k) => { fstatus = k; fpage = 1; loadFiles(); });
        clearTimeout(poll);
        if ((job || task) && node.isConnected) poll = setTimeout(() => { refresh(); if (task) loadFiles(); }, 4000);
      };
      // --- 2. dosyaları eşleştirme sihirbazı
      const pickDir = el("input", { type: "file", multiple: true, hidden: true, webkitdirectory: true });
      const pickFiles = el("input", { type: "file", multiple: true, hidden: true, accept: ".pdf,application/pdf" });
      const progress = el("p", { class: "hint", hidden: true, role: "status" });
      const sendFiles = async (files) => {
        const pdfs = [...files].filter((f) => /\.pdf$/i.test(f.name) || f.type === "application/pdf");
        if (!pdfs.length) { toast("warn", t("Seçilenler arasında PDF yok.")); return; }
        busy = true; drawWizard();
        const tot = { linked: 0, matched: 0, unmatched: 0, duplicate: 0, error: 0 };
        progress.hidden = false;
        for (let i = 0; i < pdfs.length; i += 5) {
          progress.textContent = t(`Gönderiliyor ve eşleştiriliyor: ${n(i)} / ${n(pdfs.length)} dosya`);
          const fd = new FormData();
          for (const f of pdfs.slice(i, i + 5)) fd.append("files", f, f.name);
          fd.append("auto_link", String(autoLink));
          try {
            const res = await fetch(`/api/research/${pid}/access/upload`, { method: "POST", body: fd });
            if (!res.ok) { let m = res.statusText; try { m = (await res.json()).detail || m; } catch {} throw new Error(m); }
            const r = await res.json();
            for (const k of Object.keys(tot)) tot[k] += r[k] || 0;
          } catch (err) { toast("err", err.message); break; }
        }
        progress.textContent = t(`${n(pdfs.length)} dosya: ${n(tot.linked)} bağlandı, ${n(tot.matched)} eşleşme önerildi, ${n(tot.unmatched)} eşleşmedi, ${n(tot.duplicate)} daha önce eklenmiş, ${n(tot.error)} okunamadı.`);
        busy = false;
        fstatus = tot.matched ? "matched" : tot.unmatched ? "unmatched" : fstatus; fpage = 1;
        refresh(); loadFiles(); loadList();
      };
      pickDir.addEventListener("change", () => { sendFiles(pickDir.files); pickDir.value = ""; });
      pickFiles.addEventListener("change", () => { sendFiles(pickFiles.files); pickFiles.value = ""; });
      const drawWizard = () => {
        const f = sum.folder || {};
        const dirBtn = el("button", { type: "button", text: t("Klasör seç…"), disabled: busy || !s.accessible });
        const filesBtn = el("button", { type: "button", class: "secondary", text: t("Dosya seç…"), disabled: busy || !s.accessible });
        dirBtn.addEventListener("click", () => pickDir.click());
        filesBtn.addEventListener("click", () => pickFiles.click());
        const scan = el("button", { type: "button", class: "secondary", text: t("Kayıt klasörünü tara"), disabled: busy || !!sum.task || !s.accessible || !f.available });
        scan.addEventListener("click", async () => {
          scan.disabled = true;
          try { await api(`/api/research/${pid}/access/folder?auto_link=${autoLink}`, {}); toast("ok", t("Klasör taraması başladı.")); refresh(); }
          catch (err) { toast("err", err.message); scan.disabled = false; }
        });
        const drop = el("div", { class: "rs-drop", text: t("PDF dosyalarını buraya sürükleyip bırakın") });
        drop.addEventListener("dragover", (e) => { e.preventDefault(); drop.classList.add("on"); });
        drop.addEventListener("dragleave", () => drop.classList.remove("on"));
        drop.addEventListener("drop", (e) => { e.preventDefault(); drop.classList.remove("on"); if (s.accessible && !busy) sendFiles(e.dataTransfer.files); });
        const auto = checkbox(t("Kesin eşleşmeleri hemen bağla (DOI, PMID, PMCID ya da başlığın ilk sayfada geçmesi)"), autoLink, (v) => { autoLink = v; });
        const linkAll = el("button", { type: "button", class: "small", text: t(`Önerilen ${n(sum.inbox?.matched)} eşleşmeyi bağla`), disabled: !sum.inbox?.matched || !s.accessible });
        linkAll.addEventListener("click", async () => {
          if (!(await confirmDialog({ title: t("Eşleşenleri bağla"), confirmText: t("Bağla"),
            message: t(`Önerilen ${n(sum.inbox.matched)} eşleşme onaylanıp tam metin olarak bağlanacak. Emin olmadıklarınızı önce listeden kontrol edin.`) }))) return;
          try { const r = await api(`/api/research/${pid}/access/files/link`, { all_matched: true }); toast("ok", t(`${n(r.added + r.exists)} dosya bağlandı.`)); refresh(); loadFiles(); loadList(); }
          catch (err) { toast("err", err.message); }
        });
        wizard.replaceChildren(
          el("h4", { class: "wiz-sub", text: t("2. Dosyaları eşleştir") }),
          el("p", { class: "field-help", text: t("Erişemediğiniz makalelerin PDF'lerini (kütüphaneden, yazarlardan…) bir klasörde toplayın ve seçin: her dosya DOI, PMID / PMCID, ilk sayfadaki başlık, PDF'teki başlık bilgisi ve dosya adıyla bu araştırmanın eserleriyle eşleştirilir. Kesin eşleşmeler hemen bağlanabilir; diğerleri öneri olarak listelenir, onaylayın ya da başka kayıt seçin. Bağlanan dosya eserin tam metni olur (Kütüphane, tam metin taraması ve sonraki analiz adımları bunu kullanır).") }),
          el("div", { class: "rs-prep-run" }, dirBtn, filesBtn, pickDir, pickFiles), drop, auto, progress,
          f.available ? el("p", { class: "hint" }, t("Ya da dosyaları bilgisayarınızdaki kayıt klasörüne koyup tarayın: "),
            el("code", { text: f.host_path }), f.exists ? t(` (${n(f.pdfs)} PDF)`) : t(" (klasör ilk taramada oluşturulur)"), " ", scan) : null,
          el("div", { class: "rs-prep-run" }, linkAll), fileTabs, fileList, filePager);
      };
      const methodTag = (x) => x.method ? el("span", { class: "mini-tag " + (["doi", "pmid", "pmcid", "title", "manual"].includes(x.method) ? "ok" : "warn"),
        text: `${t(catalog.match_methods[x.method] || x.method)}${x.score && x.score < 1 ? ` · ${Math.round(x.score * 100)}%` : ""}` }) : null;
      const chooser = (x, row) => {
        // elle eşleştirme: tam metni olmayan eserlerde başlık / DOI araması
        const box = el("div", { class: "rs-choose" });
        const inp = el("input", { type: "search", placeholder: t("Başlıkta ara ya da DOI"), value: (x.pdf_title || x.name || "").replace(/\.pdf$/i, "").replace(/[_-]+/g, " ").slice(0, 80) });
        const res = el("ul", { class: "rs-choose-list" });
        const run = async () => {
          if (inp.value.trim().length < 3) { res.replaceChildren(); return; }
          let r;
          try { r = await api(`/api/research/${pid}/access/items?filter=all&page_size=8&q=${encodeURIComponent(inp.value.trim())}`); }
          catch (err) { res.replaceChildren(el("li", { class: "msg err", text: err.message })); return; }
          res.replaceChildren(...(r.items.length ? r.items.map((y) => {
            const b = el("button", { type: "button", class: "link", text: `${y.title || "#" + y.record_id}${y.year ? ` (${y.year})` : ""}` });
            b.addEventListener("click", () => linkTo(x, y.record_id));
            return el("li", {}, b, y.fulltexts?.length ? el("span", { class: "mini-tag", text: t("tam metni var") }) : null);
          }) : [el("li", { class: "hint", text: t("Eşleşen eser yok.") })]));
        };
        let tm = null;
        inp.addEventListener("input", () => { clearTimeout(tm); tm = setTimeout(run, 350); });
        box.append(inp, res);
        row.append(box);
        inp.focus(); run();
      };
      const linkTo = async (x, rid) => {
        try { await api(`/api/research/${pid}/access/files/${x.id}/link`, { record_id: rid }); toast("ok", t("Tam metin bağlandı.")); refresh(); loadFiles(); loadList(); }
        catch (err) { toast("err", err.message); }
      };
      const loadFiles = async () => {
        let r;
        try { r = await api(`/api/research/${pid}/access/files?status=${fstatus}&page=${fpage}&page_size=20`); }
        catch (err) { fileList.replaceChildren(el("p", { class: "msg err", text: err.message })); return; }
        fileList.replaceChildren(...(r.items.length ? r.items.map((x) => {
          const acts = [];
          if (x.status === "pending" && x.record_id) {
            const ok = el("button", { type: "button", class: "small", text: t("Bağla"), disabled: !s.accessible });
            ok.addEventListener("click", () => linkTo(x, x.record_id));
            acts.push(ok);
          }
          if (x.status === "pending") {
            const other = el("button", { type: "button", class: "secondary small", text: x.record_id ? t("Başka kayıt seç") : t("Kayıt seç"), disabled: !s.accessible });
            other.addEventListener("click", () => { other.disabled = true; chooser(x, main); });
            acts.push(other);
          }
          if (x.status !== "linked") {
            const del = el("button", { type: "button", class: "link", text: t("Listeden çıkar") });
            del.addEventListener("click", async () => {
              try { await api(`/api/research/${pid}/access/files/${x.id}`, null, "DELETE"); refresh(); loadFiles(); }
              catch (err) { toast("err", err.message); }
            });
            acts.push(del);
          }
          const main = el("div", { class: "rs-item-main" },
            el("b", { class: "rs-file", text: x.name }),
            el("span", { class: "hint" }, [x.pages ? t(`${x.pages} sayfa`) : "", x.size_bytes ? `${(x.size_bytes / 1048576).toFixed(1)} MB` : "", x.origin === "folder" ? t("kayıt klasörü") : ""].filter(Boolean).join(" · ")),
            x.record_id ? el("span", {}, methodTag(x), " → ",
              el("a", { class: "rs-title", href: `/library?record=${x.record_id}&research_id=${pid}`, text: x.title || `#${x.record_id}` }),
              x.year ? el("span", { class: "hint", text: ` (${x.year})` }) : null,
              x.has_fulltext && x.status !== "linked" ? el("span", { class: "mini-tag", text: t("eserin tam metni zaten var") }) : null) : null,
            x.status === "pending" && !x.record_id ? el("span", { class: "hint", text: t("Eşleşme bulunamadı: kaydı elle seçin.") }) : null,
            x.alternatives?.length && x.status === "pending" ? el("span", { class: "hint" }, t("Diğer olasılıklar: "),
              ...x.alternatives.flatMap((a, i) => { const b = el("button", { type: "button", class: "link", text: a.title || `#${a.id}` }); b.addEventListener("click", () => linkTo(x, a.id)); return [i ? " · " : "", b]; })) : null,
            x.message ? el("span", { class: "msg err small", text: x.message }) : null);
          return el("div", { class: "rs-item rs-gap-row" }, main, el("div", { class: "rs-gap-edit" }, ...acts));
        }) : [el("p", { class: "empty-note", text: t("Dosya yok.") })]));
        pagerFor(filePager, r.total, r.page_size, fpage, (p2) => { fpage = p2; loadFiles(); });
      };
      // --- 3. eser listesi
      const loadList = async () => {
        list.replaceChildren(bookLoader(t("Eserler yükleniyor…")));
        let r;
        try { r = await api(`/api/research/${pid}/screen/retrieval/items?filter=${filter}&page=${page}&page_size=20&q=${encodeURIComponent(search.value.trim())}`); }
        catch (err) { list.replaceChildren(el("p", { class: "msg err", text: err.message })); return; }
        list.replaceChildren(...(r.items.length ? r.items.map((x) => {
          const acts = [];
          if (filter === "missing") {
            const inp = el("input", { type: "file", accept: ".pdf,application/pdf", hidden: true });
            const up = el("button", { type: "button", class: "small", text: t("PDF yükle"), disabled: !s.accessible });
            up.addEventListener("click", () => inp.click());
            inp.addEventListener("change", async () => {
              if (!inp.files[0]) return;
              up.disabled = true;
              try { await upload1(x.record_id, inp.files[0]); toast("ok", t("Tam metin eklendi.")); refresh(); loadList(); }
              catch (err) { toast("err", err.message); up.disabled = false; }
            });
            const nr = el("button", { type: "button", class: "secondary small", text: t("Erişilemedi"), disabled: !s.accessible });
            nr.addEventListener("click", async () => {
              try { await api(`/api/research/${pid}/screen/retrieval/decide`, { record_ids: [x.record_id], decision: "exclude", reason: "not_retrieved" }); refresh(); loadList(); }
              catch (err) { toast("err", err.message); }
            });
            acts.push(inp, up, nr);
          } else if (filter === "not_retrieved") {
            const back = el("button", { type: "button", class: "link", text: t("Geri al") });
            back.addEventListener("click", async () => {
              try { await api(`/api/research/${pid}/screen/retrieval/decide`, { record_ids: [x.record_id], decision: "reset" }); refresh(); loadList(); }
              catch (err) { toast("err", err.message); }
            });
            acts.push(back);
          }
          return el("div", { class: "rs-item rs-gap-row" },
            el("div", { class: "rs-item-main" }, el("b", { class: "rs-title", text: x.title || `#${x.record_id}` }),
              el("span", { class: "hint" }, [x.authors ? x.authors.split(/;|, (?=[A-ZÇĞİÖŞÜ])/)[0] + (x.authors.length > 40 ? " …" : "") : "", x.year, x.container].filter(Boolean).join(" · "), " ",
                x.doi ? el("a", { href: `https://doi.org/${x.doi}`, target: "_blank", rel: "noopener", text: "DOI ↗" }) : null, " ",
                x.pmid ? el("a", { href: `https://pubmed.ncbi.nlm.nih.gov/${x.pmid}/`, target: "_blank", rel: "noopener", text: "PubMed ↗" }) : null),
              ...(x.fulltexts || []).map((f) => el("a", { href: `/api/fulltexts/${f.id}/file`, target: "_blank", rel: "noopener", text: t(`Tam metin (${f.kind})`) }))),
            el("div", { class: "rs-gap-edit" }, ...acts));
        }) : [el("p", { class: "empty-note", text: t("Kayıt yok.") })]));
        pagerFor(pager, r.total, r.page_size, page, (p2) => { page = p2; loadList(); });
      };
      let st = null;
      search.addEventListener("input", () => { clearTimeout(st); st = setTimeout(() => { page = 1; loadList(); }, 350); });
      const refresh = async () => {
        try { sum = await api(`/api/research/${pid}/access`); } catch (err) { head.replaceChildren(el("p", { class: "msg err", text: err.message })); return; }
        drawHead();
      };
      const csv = el("a", { class: "button secondary small", href: `/api/research/${pid}/access/missing.csv`, download: "", text: t("Tam metni olmayanların listesini indir (CSV)") });
      const restBox = el("span");
      const node = el("div", { class: "wiz-form" }, head, oaBox, wizard,
        el("h4", { class: "wiz-sub", text: t("3. Eserler") }),
        el("div", { class: "rs-prep-run" }, listTabs, search, csv),
        el("p", { class: "hint", text: t("Hiçbir yoldan bulunamayan eserleri “Erişilemedi” işaretleyin (PRISMA: erişilemeyen raporlar). Adımı tamamlamak için her eserin tam metni ya da “erişilemedi” işareti olmalı.") }), restBox,
        list, pager,
        field("Not (isteğe bağlı)", note, "Yöntem bölümü için: tam metinlere nasıl ulaşıldığı."));
      if (s.accessible) { refresh().then(() => { loadFiles(); loadList(); }); }
      else head.replaceChildren(el("p", { class: "hint", text: t("Önceki adımlar tamamlanınca açılır.") }));
      return { node, value: () => ({ note: note.value }) };
    },
  });
  // --- p–t: elle tarama, tam metinler, PRISMA ---
  const REVIEW_SIGNAL_SHORT = { type: "kaynağın türü", title: "başlık", journal: "dergi", abstract: "özet" };
  const REMOVED_TXT = { duplicates: "Mükerrer kayıtlar", retracted: "Geri çekilmiş", language: "Dil (İngilizce dışı)",
    preprints: "Ön baskılar", date: "Tarih (yıl aralığı dışı)", format: "Yayın türü",
    search_sets: "Arama kümesi işlemleri", other: "Diğer" };
  const designName = (k) => (catalog.designs || []).find((d) => d.key === k)?.label || k;
  const reasonLabel = (stage, k) => (k || "").startsWith("crit:") ? k.slice(5)
    : t((stage === "ft" ? catalog.ft_reasons : stage === "retrieval" ? catalog.retrieval_reasons : catalog.ta_reasons)[k] || k || "");
  const DEC_TXT = { include: "Dahil", exclude: "Hariç", maybe: "Belirsiz" };
  // aramada geçen terimler (anahtar kelime grupları ve süzgeç sorgusu) özet ve başlıkta vurgulanır
  function searchTerms() {
    const kw = project.steps.find((x) => x.key === "keywords")?.data || {};
    const sc = project.steps.find((x) => x.key === "topic_screen")?.data?.criteria || {};
    const words = [...(sc.groups || kw.groups || []).flatMap((g) => g.terms || [])]
      .map((x) => x.replace(/["*]/g, "").trim()).filter((x) => x.length > 2);
    return [...new Set(words)].slice(0, 40);
  }
  function highlighted(text, terms) {
    const node = el("span", {});
    if (!text) return node;
    if (!terms.length) { node.textContent = text; return node; }
    const re = new RegExp(`(${terms.map((x) => x.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")).join("|")})`, "gi");
    for (const part of text.split(re)) node.append(re.test(part) ? el("mark", { text: part }) : part), re.lastIndex = 0;
    return node;
  }
  // 4.1.4 yapay zekâ öneri paneli (p. başlık-özet taraması ve j. anahtar kelime taramasının kısmi eşleşmeleri):
  // sağlayıcı, görev (başlat / durdur / sürdür), tahmini süre ve önerilerin toplu uygulanması. opts: alive (panel
  // sayfada mı), onApplied / onDone (kartlar yenilensin), intro (açıklama), decisions (toplu uygulanabilen öneriler),
  // pendingLabel, before (görevden önce: ör. taslağı kaydet).
  // 4.3.2 (B10) havuzun dondurulmuş son hâli: o. adımı tamamlanınca sürüm (havuz değiştiyse yeni sürüm); p. girişi
  function poolVersionBox(atEdit) {
    const box = el("div", { class: "rs-pool-version" }, el("p", { class: "hint", text: t("Yükleniyor…") }));
    const fmt = (iso) => new Date(iso).toLocaleString(nf.resolvedOptions().locale, { dateStyle: "medium", timeStyle: "short" });
    api(`/api/research/${pid}/pool/versions`).then((r) => {
      const v = r.versions?.[0];
      const parts = [];
      if (atEdit) parts.push(el("p", { class: "field-help", text: t("Adımı tamamlayınca havuzdaki eserler tarihli bir sürüm olarak dondurulur; başlık-özet taraması bu sürümle başlar. Sonradan arama eklenir ya da önceki bir adım değişirse havuz değişir: o. adımını yeniden tamamlayınca yeni sürüm açılır (havuz değişmediyse sürüm aynı kalır).") }));
      if (!v) parts.push(el("p", { class: "hint", text: t(`Henüz dondurulmuş sürüm yok. Havuzda şu an ${nf.format(r.current)} eser var.`) }));
      else {
        const changed = r.diff && (r.diff.added || r.diff.removed);
        parts.push(el("p", { class: "msg " + (changed ? "warn" : "ok"), text: t(`Havuzun son hâli: sürüm ${v.version} (${fmt(v.at)}), ${nf.format(v.works)} eser.`)
          + (changed ? " " + t(`Bu sürümden sonra havuz değişti (${nf.format(r.diff.added)} eser eklendi, ${nf.format(r.diff.removed)} eser çıktı): o. Son düzeltmeler ve havuzun son hâli adımını yeniden tamamlayın.`) : "") }));
        if (r.versions.length > 1) parts.push(el("p", { class: "hint", text: t("Önceki sürümler: ") + r.versions.slice(1).map((x) => t(`sürüm ${x.version} (${fmt(x.at)}, ${nf.format(x.works)} eser)`)).join(" · ") }));
      }
      box.replaceChildren(...parts);
    }).catch((err) => box.replaceChildren(el("p", { class: "msg err", text: err.message })));
    return box;
  }

  function aiSuggestPanel(aiBox, stage, s, opts = {}) {
    let aiPoll = null, aiRunning = false;
    let aiPending = null;   // seçim yapılırken yoklama paneli yeniden çizmesin (açılır liste kapanıyordu)
    aiBox?.addEventListener("focusout", () => setTimeout(() => {
      if (aiPending && !aiBox.contains(document.activeElement)) { const x = aiPending; aiPending = null; drawAI(x); }
    }, 0));
    const drawAI = (st) => {
      if (!aiBox) return;
      const ae = document.activeElement;
      if (aiBox.contains(ae) && /^(SELECT|INPUT|TEXTAREA)$/.test(ae.tagName)) { aiPending = st; return; }
      const open = aiBox.open || st.task?.state === "running";
      const p = st.provider;
      const items = [el("summary", { text: t("Yapay zekâ önerileri") + (st.suggested ? ` (${nf.format(st.suggested)})` : "") })];
      items.push(el("p", { class: "hint", text: t(opts.intro || "Yapay zekâ karar vermez, öneri üretir: protokoldeki soru, PICOTS ve ölçütlere göre her esere Dahil / Belirsiz / Hariç önerisi, güven ve kısa gerekçe. Öneriyi kartta “Öneriyi uygula” (A) ile ya da aşağıdan toplu uygularsınız; uygulanan öneri sizin kararınız olarak, notunda model adıyla kaydedilir. Duyarlılık önceliklidir: emin olmayan model Belirsiz der.") }), aiCheckNote());
      if (!p) {
        items.push(el("p", { class: "msg warn" }, st.provider_error || t("Sağlayıcı seçilmemiş."), " ", el("a", { href: "/admin#settings/ai", text: t("Yapay zekâ ayarları") })));
        aiBox.replaceChildren(...items); aiBox.open = open; return;
      }
      items.push(el("p", { class: "hint", text: [t(`Sağlayıcı: ${p.name} · ${p.model}`), p.cloud ? t("bulut") : t("yerel (veri bilgisayardan çıkmaz)"),
        t(`bağlam ${nf.format(p.ctx)} belirteç`), p.rpd != null ? t(`bugün ${nf.format(p.used_today)} / ${nf.format(p.rpd)} istek`) : t(`bugün ${nf.format(p.used_today)} istek`)].join(" · ") }));
      const task = st.task, running = task?.state === "running";
      if (st.task_other) items.push(el("p", { class: "msg info", text: t("Başka bir araştırmada yapay zekâ önerileri hazırlanıyor.") }));
      if (running) {
        const stop = el("button", { type: "button", class: "link danger-link", text: t("Durdur") });
        stop.addEventListener("click", async () => { stop.disabled = true; try { await api(`/api/scans/${task.id}/cancel`, {}); } catch (err) { toast("err", err.message); } });
        items.push(el("div", { class: "msg info" }, jobProgress(task, { label: task.stage }), stop));
      } else {
        if (st.interrupted) items.push(el("p", { class: "msg warn", text: t(st.interrupted.stopped ? `Görev durduruldu (${nf.format(st.interrupted.done || 0)} / ${nf.format(st.interrupted.total || 0)}). Kalanları aynı modelle sürdürmek için “Kaldığı yerden devam et” deyin.` : `Görev yarıda kaldı (${nf.format(st.interrupted.done || 0)} / ${nf.format(st.interrupted.total || 0)}): uygulama ya da bilgisayar yeniden başladı. Yerel model kendiliğinden yüklenmesin diye görev sürdürülmedi; hazır olduğunuzda “Kaldığı yerden devam et” deyin.`) }));
        // yarım kalan görev — aynı görev kaldığı yerden (işlenen sayısı korunur)
        if (st.interrupted) {
          const rb = el("button", { type: "button", class: "small", text: t("Kaldığı yerden devam et"), disabled: st.task_other || !s.accessible });
          rb.addEventListener("click", async () => {
            const left = Math.max(0, (st.interrupted.total || 0) - (st.interrupted.done || 0));
            if (!(await confirmDialog({ title: t("Yarım kalan görevi sürdür"), confirmText: t("Devam et"),
              message: t(`Görev ${nf.format(st.interrupted.done || 0)} / ${nf.format(st.interrupted.total || 0)} noktasından sürecek. Tahmini kalan süre: ~${aiDuration(left * (st.speed?.sec || 0))}.`) }))) return;
            rb.disabled = true;
            try { const r = await api(`/api/research/${pid}/ai/screen/${stage}/resume`, {}); drawAI({ ...st, interrupted: null, task: r.task }); watchAI(); }
            catch (err) { toast("err", err.message); rb.disabled = false; }
          });
          items.push(el("div", { class: "actions" }, rb));
        }
        if (task?.result?.summary) items.push(el("p", { class: task.result.stopped || task.result.cancelled ? "msg warn" : "msg ok", text: t(task.result.summary) }));
        else if (task?.error) items.push(el("p", { class: "msg err", text: task.error }));
        const lim = el("select", { "aria-label": t("Kaç eser") }, ...[[10, "10 eser (deneme)"], [50, "50 eser"], [200, "200 eser"], [1000, "1.000 eser"], ["", "Karar bekleyenlerin hepsi"]]
          .map(([v, l]) => el("option", { value: v, text: t(l) })));
        const batch = el("input", { type: "number", min: 1, max: 10, value: p.cloud && !opts.single ? 5 : 1, class: "rs-ai-batch", "aria-label": t("Bir istekte eser") });
        const est = el("span", { class: "hint" });
        const spi = st.speed?.sec || 0;   // öğe başına süre (ölçülen ya da varsayılan) → tahmini süre
        const count = () => (lim.value ? Math.min(Number(lim.value), st.pending) : st.pending);
        const upd = () => {
          const n = count();
          const req = Math.ceil(n / Math.max(1, Number(batch.value) || 1));
          est.textContent = t(`${nf.format(n)} eser · ~${nf.format(req)} istek`) + (spi ? ` · ${t("tahmini süre")} ~${aiDuration(n * spi)}` : "")
            + (p.rpd != null && req > p.rpd - p.used_today ? " · " + t("günlük sınırı aşar; sınıra gelince durur, ertesi gün kaldığı yerden sürer") : "");
        };
        lim.addEventListener("change", upd); batch.addEventListener("input", upd); upd();
        const resume = st.suggested > 0 && st.pending > 0;
        const go = el("button", { type: "button", class: st.interrupted ? "secondary small" : "small",
          text: t(st.interrupted ? "Yeni görev başlat" : resume ? "Kalanlar için devam et" : "Önerileri hazırla"), disabled: !st.pending || !s.accessible || st.task_other });
        go.addEventListener("click", async () => {
          const n = count();
          if (!(await confirmDialog({ title: t("Yapay zekâ önerilerini hazırla"), confirmText: t("Başlat"),
            message: t(`${nf.format(n)} eser sorulacak (${p.name} · ${p.model}). Tahmini süre: ~${aiDuration(n * spi)} (eser başına ~${spi.toFixed(1)} sn, ${st.speed?.measured ? "bu bilgisayarda ölçülen" : "varsayılan; ilk istekten sonra ölçülür"}). Görev arka planda çalışır ve kaldığı yerden sürer: istediğiniz zaman durdurup sonra devam edebilirsiniz; uygulama ya da bilgisayar yeniden başlarsa görev yarıda kalır, “Kaldığı yerden devam et” ile sürdürülür.`) }))) return;
          go.disabled = true;
          try { if (opts.before) await opts.before();
                const r = await api(`/api/research/${pid}/ai/screen/${stage}`, { limit: lim.value ? Number(lim.value) : null, batch: Number(batch.value) || null }); drawAI({ ...st, task: r.task }); watchAI(); }
          catch (err) { toast("err", err.message); go.disabled = false; }
        });
        items.push(el("div", { class: "rs-gap-edit" }, el("span", { class: "hint", text: t(opts.pendingLabel || "Önerisi olmayan karar bekleyen") + `: ${nf.format(st.pending)}` }), lim,
          opts.single ? null : el("label", { class: "hint" }, t("Bir istekte eser"), " ", batch), go, est));
        items.push(el("p", { class: "hint", text: t(opts.single ? "İlk kez 10 eserle deneyip önerileri kendi kararlarınızla karşılaştırın. Tam metinde her istekte bir eser sorulur." : "İlk kez 10 eserle deneyip önerileri kendi kararlarınızla karşılaştırın. Yerel modelde bir istekte 1 eser en isabetlisidir; bulutta 5 eser günlük istek sınırını korur.") }));
      }
      // toplu uygulama
      const dec = el("select", { "aria-label": t("Öneri") }, ...(opts.decisions || [["exclude", "Hariç önerileri"], ["include", "Dahil önerileri"], ["maybe", "Belirsiz önerileri"]]).map(([v, l]) => el("option", { value: v, text: t(l) })));
      const conf = el("select", { "aria-label": t("En düşük güven") }, ...[[0.9, "güven ≥ %90"], [0, "tüm güven düzeyleri"]].map(([v, l]) => el("option", { value: v, text: t(l) })));
      const cnt = el("span", { class: "hint" });
      const n = () => (Number(conf.value) >= 0.9 ? st.open_high : st.open)[dec.value] || 0;
      const app = el("button", { type: "button", class: "secondary small", text: t("Uygula") });
      const updN = () => { cnt.textContent = t(`${nf.format(n())} eser`); app.disabled = !n() || running || !s.accessible; };
      dec.addEventListener("change", updN); conf.addEventListener("change", updN); updN();
      app.addEventListener("click", async () => {
        if (!(await confirmDialog({ title: t("Yapay zekâ önerilerini uygula"), confirmText: t("Uygula"),
          message: t(`${nf.format(n())} esere yapay zekânın “${t(DEC_TXT[dec.value])}” önerisi sizin kararınız olarak yazılacak (notta model adı ve güven). Toplu uygulamadan önce bir örneği kartlarda denetleyin.`) }))) return;
        try { const r = await api(`/api/research/${pid}/ai/screen/${stage}/apply`, { decision: dec.value, min_confidence: Number(conf.value) }); toast("ok", t(`${nf.format(r.changed)} esere karar yazıldı.`)); opts.onApplied?.(r); loadAI(); }
        catch (err) { toast("err", err.message); }
      });
      // 4.1.9 öneriler tek tek: pencerede öneriye / güvene göre süzülür, seçilenlere uygulanır
      const one = el("button", { type: "button", class: "link small", text: t("Önerileri tek tek incele ve seç") });
      one.addEventListener("click", () => {
        const decs = opts.decisions || [["exclude", "Hariç önerileri"], ["include", "Dahil önerileri"], ["maybe", "Belirsiz önerileri"]];
        aiRecordsDialog(t("Yapay zekâ önerileri (karar bekleyenler)"), `/api/research/${pid}/ai/screen/${stage}/records`,
          (x) => el("div", { class: "rs-ai-sug small" },
            el("span", { class: "mini-tag " + ({ include: "ok", exclude: "err" }[x.judgment.decision] || "todo"), text: `${t("Yapay zekâ")}: ${t(DEC_TXT[x.judgment.decision] || x.judgment.decision)}` }),
            x.judgment.confidence != null ? el("span", { class: "hint", text: ` %${Math.round(x.judgment.confidence * 100)}` }) : null,
            x.judgment.rationale ? el("span", { class: "hint", text: ` · ${x.judgment.rationale}` }) : null,
            x.judgment.quote ? el("span", { class: "hint", text: ` · “${x.judgment.quote}”` }) : null),
          { cat: stage === "topic" || stage === "simai" ? decs[0][0] : "", cats: [["", "Tüm öneriler"], ...decs] },   // j. / n.'de Belirsiz uygulanmaz: uygulanabilir türle açılır
          s.accessible && !running ? {
            can: (x) => !((stage === "topic" || stage === "ft" || stage === "simai") && x.judgment.decision === "maybe"),
            run: (keys) => api(`/api/research/${pid}/ai/screen/${stage}/apply`, { record_ids: keys.map(Number) }),
            onDone: () => { opts.onApplied?.({}); loadAI(); },
          } : null);
      });
      if (st.suggested) items.push(opts.noBulk ? null : el("h4", { class: "wiz-sub", text: t("Önerileri toplu uygula (karar bekleyenlerde)") }),
        opts.noBulk ? null : el("div", { class: "rs-gap-edit" }, dec, conf, cnt, app), el("p", {}, one),
        st.models.length ? el("p", { class: "hint", text: t(`Öneriyi üreten model(ler): ${st.models.join(", ")}`) }) : null);
      aiBox.replaceChildren(...items.filter(Boolean)); aiBox.open = open;
    };
    const loadAI = async () => {
      if (!aiBox) return null;
      try { const st = await api(`/api/research/${pid}/ai/screen/${stage}`); drawAI(st); return st; } catch { return null; }
    };
    const watchAI = () => {
      clearTimeout(aiPoll);
      aiPoll = setTimeout(async () => {
        if (opts.alive && !opts.alive()) return;
        const st = await loadAI();
        const run = st?.task?.state === "running";
        if (run) { aiRunning = true; watchAI(); }
        else if (aiRunning) { aiRunning = false; opts.onDone?.(); }   // yeni öneriler kartlarda görünsün
      }, 2500);
    };
    return { load: loadAI, watch: watchAI, start: () => loadAI().then((st) => { if (st?.task?.state === "running") { aiRunning = true; watchAI(); } }) };
  }

  function screenForm(s, stage) {
    const d = s.data || {};
    const reasons = { ...(stage === "ft" ? catalog.ft_reasons : catalog.ta_reasons) };
    for (const c of project.steps.find((x) => x.key === "question")?.data?.exclusion || []) reasons["crit:" + c] = c;
    const terms = searchTerms();
    const note = textArea(`rsNote_${stage}`, d.note, 2, { maxlength: 1000 });
    const head = el("div", { class: "rs-scr-head" }, bookLoader(t("Yükleniyor…")));
    const tabs = el("div", { class: "rs-gap-tabs", role: "tablist" });
    const body = el("div", { class: "rs-scr-body" });
    const pager = el("div", { class: "rs-pager" });
    const bulk = el("details", { class: "rs-new" });
    const aiBox = el("details", { class: "rs-new rs-ai-panel" });   // 4.2.3 s. adımında da (tam metin)
    const alBox = el("div", { class: "rs-al" });   // 4.3.3 aktif öğrenme (p.)
    const r2Box = el("details", { class: "rs-new rs-r2" });   // 4.4.25 ikinci (bağımsız) değerlendirici
    const node = el("div", { class: "wiz-form" }, stage === "ta" && s.accessible ? poolVersionBox(false) : null, head, r2Box, stage === "ta" ? alBox : null, aiBox, tabs, body, pager, bulk,
      field("Not (isteğe bağlı)", note, "Yöntem bölümü için: tarama yöntemiyle ilgili açıklama (ör. kaç kişi, anlaşmazlıkların çözümü)."));
    const FILTERS = stage === "ta" ? [["undecided", "Karar bekleyen"], ["include", "Dahil"], ["maybe", "Belirsiz"], ["exclude", "Hariç"]]
      : [["undecided", "Karar bekleyen"], ["include", "Dahil"], ["exclude", "Hariç"]];
    let filter = "undecided", page = 1, items = [], pos = 0, sum = null;
    let order = stage === "ta" ? "active" : "id", al = null;   // 4.3.3 p.: aktif öğrenme sırası (her kararla yeniden sıralanır)
    const reasonSel = () => el("select", { class: "rs-reason", "aria-label": t("Dışlama nedeni") }, el("option", { value: "", text: t("Dışlama nedeni…") }),
      ...Object.entries(reasons).filter(([k]) => k !== "stopped").map(([k, v]) => el("option", { value: k, text: k.startsWith("crit:") ? `${t("Ölçüt:")} ${v}` : t(v) })));
    const decide = async (ids, decision, reason, noteText) => {
      if (decision === "exclude" && !reason) { toast("warn", t("Dışlama nedenini seçin.")); return false; }
      try {
        sum = await api(`/api/research/${pid}/screen/${stage}/decide`, { record_ids: ids, decision, reason: reason || null, note: noteText || null });
        drawHead(); queueStats(); return true;
      } catch (err) { toast("err", err.message); return false; }
    };
    const drawHead = () => {
      if (!sum) return;
      const pct = sum.candidates ? Math.round((sum.decided / sum.candidates) * 100) : 0;
      head.replaceChildren(
        el("div", { class: "rs-scr-stats" },
          el("b", { text: t(`${nf.format(sum.decided)} / ${nf.format(sum.candidates)} esere karar verildi`) }),
          el("span", { class: "mini-tag ok", text: `${t("Dahil")} ${nf.format(sum.include)}` }),
          stage === "ta" ? el("span", { class: "mini-tag todo", text: `${t("Belirsiz")} ${nf.format(sum.maybe)}` }) : null,
          el("span", { class: "mini-tag err", text: `${t("Hariç")} ${nf.format(sum.exclude)}` })),
        el("div", { class: "bar" }, el("div", { style: `width:${pct}%` })),
        ...(sum.candidates > 5000 ? [el("p", { class: "msg warn", text: t(`Bu aşamada ${nf.format(sum.candidates)} eser var; tek tek taramak çok uzun sürer. Anahtar kelime taramasının terimlerini ya da ön eleme ölçütlerini (yıl, tür) daraltmayı düşünün.`) })] : []));
      tabs.replaceChildren(...FILTERS.map(([k, label]) => {
        const n = k === "undecided" ? sum.undecided : sum[k];
        const b = el("button", { type: "button", role: "tab", "aria-selected": String(k === filter), class: k === filter ? "small" : "secondary small",
                                 text: `${t(label)} (${nf.format(n || 0)})` });
        b.addEventListener("click", () => { filter = k; page = 1; pos = 0; drawHead(); load(); });
        return b;
      }));
    };
    const meta = (x) => el("p", { class: "hint rs-scr-meta" },
      [x.authors ? String(x.authors).split("; ").slice(0, 3).join(", ") + (String(x.authors).split("; ").length > 3 ? " et al." : "") : null,
       x.year, x.container, x.type_label, x.language?.toUpperCase()].filter(Boolean).join(" · "), " ",
      x.doi ? el("a", { href: `https://doi.org/${x.doi}`, target: "_blank", rel: "noopener", text: "DOI ↗" }) : null, " ",
      x.pmid ? el("a", { href: `https://pubmed.ncbi.nlm.nih.gov/${x.pmid}/`, target: "_blank", rel: "noopener", text: "PubMed ↗" }) : null);
    const ftLinks = (x) => (x.fulltexts || []).length ? el("p", { class: "rs-ft-links" }, ...x.fulltexts.map((f) =>
      el("a", { class: "button-link ghost-link", href: `/api/fulltexts/${f.id}/file`, target: "_blank", rel: "noopener", text: t(`Tam metni aç (${f.kind})`) }))) : null;
    const card = () => {
      const x = items[pos];
      if (!x) { body.replaceChildren(el("p", { class: "empty-note", text: sum?.undecided ? t("Yükleniyor…") : t("Karar bekleyen eser kalmadı.") })); return; }
      const rs = reasonSel();
      const nt = el("input", { placeholder: t("Not (isteğe bağlı)"), "aria-label": t("Not") });
      const go = async (decision, reason, noteText) => {
        if (await decide([x.record_id], decision, decision === "exclude" ? (reason ?? rs.value) : null, noteText ?? nt.value)) {
          if (order === "active") { fetchNext(); loadAL(); return; }   // yeniden eğitilen modelle sıradaki en olası ilgili eser
          items.splice(pos, 1);
          if (!items.length) { load(); return; }
          if (pos >= items.length) pos = items.length - 1;
          card();
        }
      };
      const inc = el("button", { type: "button", class: "small", text: t("Dahil (D)") });
      const may = stage === "ta" ? el("button", { type: "button", class: "secondary small", text: t("Belirsiz (B)") }) : null;
      const exc = el("button", { type: "button", class: "small danger", text: t("Hariç (H)") });
      inc.addEventListener("click", () => go("include"));
      may?.addEventListener("click", () => go("maybe"));
      exc.addEventListener("click", () => go("exclude"));
      const prev = el("button", { type: "button", class: "link", text: t("← Önceki"), disabled: pos === 0 });
      const next = el("button", { type: "button", class: "link", text: t("Sonraki →"), disabled: pos >= items.length - 1 });
      prev.addEventListener("click", () => { pos--; card(); });
      next.addEventListener("click", () => { pos++; card(); });
      const sug = x.ai;
      const takeAI = sug ? () => go(sug.decision, sug.decision === "exclude" ? (reasons[sug.reason] ? sug.reason : "other") : null,
        `AI suggestion accepted (${sug.model}${sug.confidence != null ? `, confidence ${sug.confidence.toFixed(2)}` : ""})${nt.value ? ` — ${nt.value}` : ""}`) : null;
      const aiBtn = sug ? el("button", { type: "button", class: "secondary small", text: t("Öneriyi uygula (A)") }) : null;
      aiBtn?.addEventListener("click", takeAI);
      body.replaceChildren(el("article", { class: "rs-scr-card" },
        el("div", { class: "rs-scr-nav" }, prev, el("span", { class: "hint", text: t(`${nf.format(sum.undecided)} eser karar bekliyor`) }), next),
        el("h4", { class: "rs-scr-title" }, highlighted(x.title || `#${x.record_id}`, terms)),
        meta(x), x.al_prob != null ? el("p", { class: "hint" }, el("span", { class: "mini-tag", text: t(`Tahmini ilgi %${Math.round(x.al_prob * 100)}`) }), " ", t("(aktif öğrenme modeli)")) : null,
        stage === "ft" ? ftLinks(x) : null, designCheck(x),
        sug ? el("div", { class: "rs-ai-sug" }, aiTag(sug), sug.rationale ? el("span", { class: "rs-ai-why", text: sug.rationale }) : null, aiBtn) : null,
        x.abstract ? el("div", { class: "rs-scr-abs" }, highlighted(x.abstract, terms)) : el("p", { class: "hint", text: t("Özet yok.") }),
        el("div", { class: "rs-scr-act" }, inc, may, el("span", { class: "rs-scr-exc" }, rs, exc), nt),
        el("p", { class: "hint", text: t("Kısayollar: D dahil · H hariç (önce neden seçin)" + (stage === "ta" ? " · B belirsiz" : "") + " · ← → gezinme") + (sug ? " · " + t("A yapay zekâ önerisini uygula") : "") })));
      node._keys = { include: () => go("include"), maybe: may ? () => go("maybe") : null, exclude: () => go("exclude"), ai: takeAI,
                     prev: () => pos > 0 && (pos--, card()), next: () => pos < items.length - 1 && (pos++, card()), reason: rs };
    };
    const listView = () => {
      node._keys = null;
      if (!items.length) { body.replaceChildren(el("p", { class: "empty-note", text: t("Kayıt yok.") })); return; }
      body.replaceChildren(el("div", { class: "rs-linked" }, ...items.map((x) => {
        const dec = x.decision || {};
        const acts = [["include", "Dahil"], ...(stage === "ta" ? [["maybe", "Belirsiz"]] : []), ["exclude", "Hariç"]].filter(([k]) => k !== dec.decision);
        const rs = reasonSel();
        const btns = acts.map(([k, label]) => {
          const b = el("button", { type: "button", class: "secondary small", text: t(label) });
          b.addEventListener("click", async () => { if (await decide([x.record_id], k, k === "exclude" ? rs.value : null)) load(); });
          return b;
        });
        const reset = el("button", { type: "button", class: "link", text: t("Kararı geri al") });
        reset.addEventListener("click", async () => { if (await decide([x.record_id], "reset")) load(); });
        return el("div", { class: "rs-item rs-gap-row" },
          el("div", { class: "rs-item-main" },
            el("span", { class: "mini-tag " + ({ include: "ok", exclude: "err", maybe: "todo" }[dec.decision] || ""),
                         text: t(DEC_TXT[dec.decision] || "") + (dec.reason ? ` · ${reasonLabel(stage, dec.reason)}` : "") }),
            el("b", { class: "rs-title", text: x.title || `#${x.record_id}` }), meta(x), stage === "ft" ? ftLinks(x) : null, designCheck(x),
            x.ai ? el("div", { class: "rs-ai-sug small" }, aiTag(x.ai)) : null),
          el("div", { class: "rs-gap-edit" }, acts.some(([k]) => k === "exclude") ? rs : null, ...btns, reset));
      })));
    };
    const aiTag = (g) => el("span", { class: "rs-ai-tag" },
      el("span", { class: "mini-tag " + ({ include: "ok", exclude: "err", maybe: "todo" }[g.decision] || "") ,
                   text: `${t("Yapay zekâ")}: ${t(DEC_TXT[g.decision] || g.decision)}${g.decision === "exclude" && g.reason ? ` · ${reasonLabel(stage, g.reason)}` : ""}` }),
      g.confidence != null ? el("span", { class: "hint", text: ` ${t("güven")} %${Math.round(g.confidence * 100)}` }) : null,
      g.design ? el("span", { class: "hint", text: ` · ${t("çalışma türü")}: ${designName(g.design)}` }) : null,
      el("span", { class: "hint", text: ` · ${g.model}` }),
      // 4.1.1 ortak katman: üst kademe, ikinci hakemle uyuşmazlık, dışlamanın alıntısı
      g.data?.tier === "upper" ? el("span", { class: "mini-tag", text: t("üst kademe") }) : null,
      g.data?.disagree ? el("span", { class: "mini-tag warn", text: t(`ikinci hakem farklı: ${t(DEC_TXT[g.data.second?.decision] || g.data.second?.decision || "")}`) }) : null,
      g.data?.quote && g.data.quote_ok ? el("q", { class: "rs-ai-quote", text: g.data.quote }) : null,
      g.data?.downgraded ? el("span", { class: "hint", text: ` · ${t("dışlama alıntısı doğrulanamadı, belirsize alındı")}` }) : null,
      g.data?.criteria ? critList(g.data.criteria) : null);
    // 4.2.3 s. tam metin: ölçüt başına yargı ve alıntı
    const VERDICT_TXT = { yes: ["ok", "Karşılıyor"], no: ["err", "Karşılamıyor"], unclear: ["todo", "Belirsiz"] };
    const CRIT_TXT = { population: "Popülasyon", intervention: "Müdahale / maruziyet", comparison: "Karşılaştırma", outcome: "Sonuç", design: "Çalışma tasarımı" };
    const critName = (k, c) => (CRIT_TXT[k] ? t(CRIT_TXT[k]) : k.startsWith("ex") ? t("Hariç tutma ölçütüne girmiyor:") + " " + (c.text || "")
      : k.startsWith("in") ? t("Dahil etme ölçütü:") + " " + (c.text || "") : c.label || k);
    const critList = (cr) => el("ul", { class: "rs-ai-crit" }, ...Object.entries(cr).map(([k, c]) => {
      const [cls, txt] = VERDICT_TXT[c.verdict] || ["", c.verdict || "—"];
      return el("li", {}, el("span", { class: "mini-tag " + cls, text: t(txt) }), " ", el("span", { text: critName(k, c) }),
        c.quote && c.quote_ok ? el("q", { class: "rs-ai-quote", text: c.quote }) : null);
    }));
    // çalışma türü son kontrolü (tam metin aşamasında): p'deki yapay zekâ türü ve kaynağın güvenilir türü,
    // protokolün tasarım ölçütleriyle karşılaştırılır
    const proto = project.steps.find((x) => x.key === "question")?.data || {};
    const designCheck = (x) => {
      if (stage !== "ft" || (!x.ai_design && !(x.designs_reliable || []).length)) return null;
      const keyOf = Object.fromEntries((catalog.designs || []).map((d) => [d.label, d.key]));
      const keys = [...new Set([x.ai_design, ...(x.designs_reliable || []).map((l) => keyOf[l])].filter(Boolean))];
      const inc = proto.designs_include || [], exc = proto.designs_exclude || [];
      const bad = keys.filter((k) => exc.includes(k) || (inc.length && !inc.includes(k)));
      return el("p", { class: "msg " + (bad.length ? "warn" : "info") + " rs-design-check" },
        t("Çalışma türü (son kontrol)") + ": ",
        x.ai_design ? `${t("yapay zekâ (p)")}: ${designName(x.ai_design)}` : "", x.ai_design && (x.designs_reliable || []).length ? " · " : "",
        (x.designs_reliable || []).length ? `${t("kaynak (güvenilir)")}: ${x.designs_reliable.join(", ")}` : "",
        bad.length ? ` — ${t("protokolün çalışma türü ölçütüne uymuyor")}: ${bad.map(designName).join(", ")}` : "");
    };
    // yapay zekâ tarama önerileri (yalnızca karar bekleyen eserler; öneri karar değildir): ortak panel
    const aiP = aiSuggestPanel(aiBox, stage, s, { alive: () => node.isConnected, onApplied: () => load(), onDone: () => load(),
      ...(stage === "ta" ? { noBulk: true,
        intro: "Yapay zekâ karar vermez, ikinci gözden geçiren olarak öneri üretir: protokoldeki soru, PICOTS ve ölçütlere göre her esere Dahil / Belirsiz / Hariç önerisi, güven ve kısa gerekçe. Öneri kartta görünür; “Öneriyi uygula” (A) ile ya da “Önerileri tek tek incele ve seç” ile alırsınız. Aktif öğrenmede öneriler toplu uygulanmaz: eserleri siz tararsınız, kararlarınızla önerilerin uyumu (kappa) yukarıda yazar." } : {}),
      ...(stage === "ft" ? {
        single: true, decisions: [["exclude", "Hariç önerileri"], ["include", "Dahil önerileri"]],
        intro: "Yapay zekâ karar vermez, öneri üretir. Her eserin tam metninden protokoldeki ölçütlere en ilgili bölümler seçilir (n. Konu benzerliğinin gömme modeliyle; yoksa kelime örtüşmesiyle; kaynakça atılır) ve özetle birlikte modele sorulur. Model her ölçüt (PICOS öğeleri, çalışma tasarımı, protokoldeki ölçütler) için Karşılıyor / Karşılamıyor / Belirsiz der ve metinden birebir alıntı verir; alıntısı doğrulanmayan yargı Belirsiz sayılır. Öneriyi kod verir: bir ölçüt açıkça karşılanmıyorsa Hariç (nedeni o ölçüt), hepsi karşılanıyorsa Dahil, diğer durumlarda Belirsiz (kararı siz verirsiniz; Belirsiz öneri uygulanmaz). Tam metni olmayan ya da metni çıkarılamayan eser yalnızca özetle sorulur ve çoğunlukla Belirsiz kalır.",
      } : {}) });
    const itemsUrl = (ps) => `/api/research/${pid}/screen/${stage}/items?filter=${filter}&page=${page}&page_size=${ps}` + (filter === "undecided" && order === "active" ? "&order=active" : "");
    const fetchNext = async () => {
      try { const r = await api(itemsUrl(10)); items = r.items; pos = 0; card(); }
      catch (err) { body.replaceChildren(el("p", { class: "msg err", text: err.message })); }
    };
    // 4.3.3 aktif öğrenme: sıralama, durma kuralı, yapay zekâyla uyum (ikinci gözden geçiren)
    const AL_MODE = { active: "aktif öğrenme modeli (kararlarınızla eğitilir)", similarity: "konu benzerliği puanı (model için yeterli karar yok)", order: "eser sırası (puan yok)" };
    const loadAL = async () => {
      if (stage !== "ta" || !s.accessible) return;
      try { al = await api(`/api/research/${pid}/screen/ta/active`); } catch { al = null; }
      drawAL();
    };
    const drawAL = () => {
      if (!al) { alBox.replaceChildren(); return; }
      const st = al.stop || {};
      const ord = el("select", { "aria-label": t("Sıralama") }, el("option", { value: "active", text: t("En olası ilgili önce (aktif öğrenme)") }), el("option", { value: "id", text: t("Eklenme sırası") }));
      ord.value = order;
      ord.addEventListener("change", () => { order = ord.value; page = 1; pos = 0; load(); });
      const parts = [el("div", { class: "rs-gap-edit" }, el("label", { class: "hint" }, t("Sıralama"), " ", ord),
        el("span", { class: "hint", text: t(`Sıra: ${t(AL_MODE[al.mode] || al.mode)}`) + (al.mode === "active" ? " · " + t(`${nf.format(al.n_pos)} ilgili, ${nf.format(al.n_neg)} ilgisiz etiket`) : "") }))];
      if (al.mode !== "active") parts.push(el("p", { class: "hint", text: t("Model en az 3 ilgili (Dahil ya da Belirsiz) ve 3 ilgisiz (Hariç) kararla eğitilmeye başlar; altın set ve n. adımının doğrulama örneklemindeki işaretler de sayılır. O zamana kadar eserler konu benzerliği puanına göre sıralanır.") }));
      if (al.embedded < al.candidates) parts.push(el("p", { class: "hint", text: t(`Gömme vektörü olmayan ${nf.format(al.candidates - al.embedded)} eser yalnızca konu benzerliği puanıyla sıralanır (n. adımında “Benzerliği hesapla”).`) }));
      if (al.mode === "active") {
        const stopTxt = t(`Durma kuralı: son ${nf.format(st.streak)} karar art arda Hariç (gereken ${nf.format(st.needed)})`)
          + (st.gold_total ? " · " + t(`altın setten bulunan ${nf.format(st.gold_found)} / ${nf.format(st.gold_total)}`) : "")
          + (st.est_remaining != null ? " · " + t(`tahmini kalan ilgili eser ~${nf.format(st.est_remaining)}`) : "");
        const stop = st.met ? el("button", { type: "button", class: "secondary small danger", text: t(`Kalan ${nf.format(st.undecided)} eseri durma kuralıyla dışla`) }) : null;
        stop?.addEventListener("click", async () => {
          if (!(await confirmDialog({ title: t("Durma kuralı"), confirmText: t(`${nf.format(st.undecided)} eseri dışla`), danger: true,
            message: t(`Karar bekleyen ${nf.format(st.undecided)} eser taranmadan dışlanacak (neden: “Taranmadı: aktif öğrenmede durma kuralı”; PRISMA'da Tarama kutusunda ayrı satır). Son ${nf.format(st.streak)} kararınız art arda Hariç; modelin tahminine göre kalanlarda ~${nf.format(st.est_remaining ?? 0)} ilgili eser olabilir. Kararlar sonra tek tek geri alınabilir.`) }))) return;
          try { sum = await api(`/api/research/${pid}/screen/ta/active/stop`, { confirm: st.undecided }); toast("ok", t(`${nf.format(sum.changed)} esere karar yazıldı.`)); load(); }
          catch (err) { toast("err", err.message); }
        });
        parts.push(el("p", { class: "msg " + (st.met ? "ok" : "info") }, stopTxt + ". " + (st.met ? t("Kural sağlandı: taramayı burada bitirebilirsiniz.") : t("Kural sağlanınca kalan eserleri taramadan dışlayabilirsiniz.")), stop ? " " : null, stop));
      }
      const ag = al.ai_agreement || {};
      if (ag.n) parts.push(el("p", { class: "hint", text: t(`Yapay zekâ önerisiyle uyum (ikinci gözden geçiren): ${nf.format(ag.n)} eserde %${Math.round((ag.agree || 0) * 100)}`) + (ag.kappa != null ? `, kappa ${ag.kappa}` : "") }));
      alBox.replaceChildren(...parts);
    };
    const load = async () => {
      body.replaceChildren(bookLoader(t("Eserler yükleniyor…")));
      let r;
      try {
        [r, sum] = await Promise.all([api(itemsUrl(filter === "undecided" && order === "active" ? 10 : 20)),
                                      api(`/api/research/${pid}/screen/${stage}/summary`)]);
      } catch (err) { body.replaceChildren(el("p", { class: "msg err", text: err.message })); return; }
      items = r.items; pos = 0; drawHead();
      if (stage === "ta") loadAL();
      if (filter === "undecided") { pager.replaceChildren(); card(); }
      else {
        listView();
        const pages = Math.max(1, Math.ceil(r.total / r.page_size));
        const prev = el("button", { type: "button", class: "secondary small", text: "‹", disabled: page <= 1 });
        const next = el("button", { type: "button", class: "secondary small", text: "›", disabled: page >= pages });
        prev.addEventListener("click", () => { page--; load(); });
        next.addEventListener("click", () => { page++; load(); });
        pager.replaceChildren(prev, el("span", { class: "hint", text: `${page} / ${pages}` }), next);
      }
      drawBulk();
    };
    const drawBulk = () => {
      const decSel = el("select", { "aria-label": t("Karar") }, ...[["include", "Dahil"], ...(stage === "ta" ? [["maybe", "Belirsiz"]] : []), ["exclude", "Hariç"]]
        .map(([k, l]) => el("option", { value: k, text: t(l) })));
      const rs = reasonSel();
      const apply = el("button", { type: "button", class: "secondary small", text: t(`Karar bekleyen ${nf.format(sum?.undecided || 0)} esere uygula`), disabled: !sum?.undecided || !s.accessible });
      apply.addEventListener("click", async () => {
        if (decSel.value === "exclude" && !rs.value) { toast("warn", t("Dışlama nedenini seçin.")); return; }
        if (!(await confirmDialog({ title: t("Toplu karar"), confirmText: t("Uygula"),
          message: t(`Karar bekleyen ${nf.format(sum.undecided)} esere “${t(DEC_TXT[decSel.value])}” kararı verilecek. Bu, karar geçmişine ve yöntem notuna toplu karar olarak yazılır.`) }))) return;
        try { sum = await api(`/api/research/${pid}/screen/${stage}/decide`, { rest: true, decision: decSel.value, reason: rs.value || null }); load(); }
        catch (err) { toast("err", err.message); }
      });
      bulk.replaceChildren(el("summary", { text: t("Toplu karar (karar bekleyen tüm eserler)") }),
        el("div", { class: "rs-gap-edit" }, decSel, rs, apply));
    };
    // 4.4.25 ikinci değerlendirici: kipte birincinin kararları, sayıları ve yapay zekâ önerileri gizlenir (kör tarama);
    // kararlar ayrı saklanır, havuzu değiştirmez. Kip dışında uyum ve uyuşmazlıkların çözümü.
    let r2On = false, r2 = null, r2Filter = "undecided", r2Items = [], r2Pos = 0, r2Page = 1, r2Total = 0;
    const r2Work = el("div", { class: "rs-r2-work" });
    const R2_KEY = "kasghar.reviewer2";
    const r2Name = el("input", { id: `rsR2Name_${stage}`, maxlength: 80, value: localStorage.getItem(R2_KEY) || "", placeholder: t("ör. A.Y."),
      "aria-label": t("İkinci değerlendiricinin adı") });
    r2Name.addEventListener("change", () => localStorage.setItem(R2_KEY, r2Name.value.trim()));
    const r1Parts = () => [head, stage === "ta" ? alBox : null, aiBox, tabs, body, pager, bulk].filter(Boolean);
    const pctTxt = (x) => x == null ? "–" : `%${(x * 100).toFixed(1)}`;
    const r2Line = () => !r2 ? null : el("p", { class: "hint", role: "status", text: [
      t(`İkinci değerlendirici ${nf.format(r2.reviewed)} / ${nf.format(r2.candidates)} esere karar verdi`),
      r2.compared ? t(`iki kararlı ${nf.format(r2.compared)} eserde uyum ${pctTxt(r2.agree)}`) + (r2.kappa != null ? `, kappa ${r2.kappa.toFixed(2)}` : "") : null,
      r2.conflicts ? t(`${nf.format(r2.conflicts)} uyuşmazlık (${nf.format(r2.open)} açık)`) : null].filter(Boolean).join(" · ") });
    const r2Load = async () => {
      try { r2 = await api(`/api/research/${pid}/screen/${stage}/second`); } catch (err) { r2Work.replaceChildren(el("p", { class: "msg err", text: err.message })); return; }
      drawR2();
    };
    const r2Decide = async (x, decision, reason, noteText) => {
      if (decision === "exclude" && !reason) { toast("warn", t("Dışlama nedenini seçin.")); return false; }
      if (decision !== "reset" && !r2Name.value.trim()) { toast("warn", t("İkinci değerlendiricinin adını (ya da kısaltmasını) yazın.")); r2Name.focus(); return false; }
      try { r2 = { ...r2, ...(await api(`/api/research/${pid}/screen/${stage}/second/decide`, { record_ids: [x.record_id], decision, reason: reason || null, note: noteText || null, reviewer: r2Name.value.trim() })) }; return true; }
      catch (err) { toast("err", err.message); return false; }
    };
    const r2Fetch = async () => {
      r2Work.replaceChildren(bookLoader(t("Eserler yükleniyor…")));
      try {
        const r = await api(`/api/research/${pid}/screen/${stage}/second/items?filter=${r2Filter}&page=${r2Page}&page_size=20`);
        r2Items = r.items; r2Total = r.total; r2Pos = 0;
      } catch (err) { r2Work.replaceChildren(el("p", { class: "msg err", text: err.message })); return; }
      drawR2Work();
    };
    const drawR2Work = () => {
      const tabsR2 = el("div", { class: "rs-gap-tabs", role: "tablist" }, ...(r2On ? [["undecided", "Karar bekleyen"], ["decided", "Karar verilen"]] : [["conflict", "Açık uyuşmazlıklar"]]).map(([k, l]) => {
        const b = el("button", { type: "button", role: "tab", "aria-selected": String(k === r2Filter), class: k === r2Filter ? "small" : "secondary small", text: t(l) });
        b.addEventListener("click", () => { r2Filter = k; r2Page = 1; r2Fetch(); });
        return b;
      }));
      const pages = Math.max(1, Math.ceil(r2Total / 20));
      const pg = pages > 1 && r2Filter !== "undecided" ? el("div", { class: "rs-pager" }, ...[["‹", r2Page - 1], ["›", r2Page + 1]].map(([l, p]) => {
        const b = el("button", { type: "button", class: "secondary small", text: l, disabled: p < 1 || p > pages });
        b.addEventListener("click", () => { r2Page = p; r2Fetch(); });
        return b;
      }), el("span", { class: "hint", text: `${r2Page} / ${pages}` })) : null;
      let main;
      if (r2Filter === "undecided") {
        const x = r2Items[r2Pos];
        if (!x) main = el("p", { class: "empty-note", text: r2Total ? t("Yükleniyor…") : t("İkinci değerlendiricinin karar vereceği eser kalmadı.") });
        else {
          const rs = reasonSel(), nt = el("input", { placeholder: t("Not (isteğe bağlı)"), "aria-label": t("Not") });
          const go = async (dec) => { if (await r2Decide(x, dec, dec === "exclude" ? rs.value : null, nt.value)) { r2Items.splice(r2Pos, 1); r2Total -= 1; if (!r2Items.length) { r2Fetch(); return; } r2Pos = Math.min(r2Pos, r2Items.length - 1); drawR2(); drawR2Work(); } };
          const btn = (dec, label, cls) => { const b = el("button", { type: "button", class: cls, text: t(label) }); b.addEventListener("click", () => go(dec)); return b; };
          const prev = el("button", { type: "button", class: "link", text: t("← Önceki"), disabled: r2Pos === 0 });
          const next = el("button", { type: "button", class: "link", text: t("Sonraki →"), disabled: r2Pos >= r2Items.length - 1 });
          prev.addEventListener("click", () => { r2Pos--; drawR2Work(); });
          next.addEventListener("click", () => { r2Pos++; drawR2Work(); });
          main = el("article", { class: "rs-scr-card" },
            el("div", { class: "rs-scr-nav" }, prev, el("span", { class: "hint", text: t(`${nf.format(r2Total)} eser ikinci değerlendiricinin kararını bekliyor`) }), next),
            el("h4", { class: "rs-scr-title" }, highlighted(x.title || `#${x.record_id}`, terms)), meta(x), stage === "ft" ? ftLinks(x) : null,
            x.abstract ? el("div", { class: "rs-scr-abs" }, highlighted(x.abstract, terms)) : el("p", { class: "hint", text: t("Özet yok.") }),
            el("div", { class: "rs-scr-act" }, btn("include", "Dahil", "small"), stage === "ta" ? btn("maybe", "Belirsiz", "secondary small") : null,
              el("span", { class: "rs-scr-exc" }, rs, btn("exclude", "Hariç", "small danger")), nt));
        }
      } else if (!r2Items.length) main = el("p", { class: "empty-note", text: r2Filter === "conflict" ? t("Açık uyuşmazlık yok.") : t("Kayıt yok.") });
      else main = el("div", { class: "rs-linked" }, ...r2Items.map((x) => {
        const s2 = x.second || {}, d1 = x.decision || {};
        const lab = (d) => d?.decision ? t(DEC_TXT[d.decision]) + (d.reason ? ` · ${t(reasons[d.reason] || d.reason)}` : "") : "—";
        const acts = [];
        if (r2Filter === "conflict") {
          for (const [use, label] of [["r1", "Birincinin kararı kalsın"], ["r2", "İkincinin kararını uygula"]]) {
            const b = el("button", { type: "button", class: "secondary small", text: t(label), disabled: !s.accessible });
            b.addEventListener("click", async () => {
              try { r2 = { ...r2, ...(await api(`/api/research/${pid}/screen/${stage}/second/resolve`, { record_id: x.record_id, use })) }; drawR2(); r2Fetch(); if (use === "r2") load(); }
              catch (err) { toast("err", err.message); }
            });
            acts.push(b);
          }
        } else {
          const b = el("button", { type: "button", class: "link small", text: t("Kararı geri al") });
          b.addEventListener("click", async () => { if (await r2Decide(x, "reset")) { drawR2(); r2Fetch(); } });
          acts.push(b);
        }
        return el("div", { class: "rs-linked-row" },
          el("div", {}, el("b", { translate: "no", text: x.title || `#${x.record_id}` }), meta(x),
            r2Filter === "conflict" ? el("p", { class: "hint", text: `${t("Birinci")}: ${lab(d1)} · ${t("İkinci")} (${s2.reviewer || "?"}): ${lab(s2)}` })
              : el("p", { class: "hint", text: `${t("İkinci")} (${s2.reviewer || "?"}): ${lab(s2)}` })),
          el("div", { class: "rs-gap-edit" }, ...acts));
      }));
      r2Work.replaceChildren(tabsR2, main, pg);
    };
    const setR2 = (on) => {
      r2On = on; node._keys = on ? null : node._keys;
      for (const x of r1Parts()) x.hidden = on;
      r2Filter = on ? "undecided" : "conflict"; r2Page = 1;
      drawR2(); r2Fetch();
      if (!on) load();
    };
    const drawR2 = () => {
      const start = el("button", { type: "button", class: r2On ? "secondary small" : "small", disabled: !s.accessible,
        text: r2On ? t("Birinci değerlendiriciye dön") : t("İkinci değerlendirici olarak tara") });
      start.addEventListener("click", () => setR2(!r2On));
      r2Box.replaceChildren(
        el("summary", { text: t("İkinci değerlendirici (bağımsız tarama)") + (r2?.reviewed ? ` · ${nf.format(r2.reviewed)} ${t("eser")}${r2.open ? ` · ${nf.format(r2.open)} ${t("açık uyuşmazlık")}` : ""}` : "") }),
        el("p", { class: "field-help", text: t("Bir başka kişi aynı eserleri bağımsız tarayabilir: adını yazıp “İkinci değerlendirici olarak tara”ya basın. Bu kipte birincinin kararları, sayıları ve yapay zekâ önerileri gizlenir; kararlar ayrı saklanır ve havuzu değiştirmez. Taramadan sonra iki kararın uyumu (yüzde, Cohen kappa) hesaplanır; uyuşmazlıklarda birincinin kararını koruyabilir ya da ikincinin kararını uygulayabilirsiniz. Uyum çözüm öncesi kararlarla hesaplanır ve makalenin yöntem bölümüne yazılır.") }),
        el("div", { class: "rs-gap-edit" }, el("label", { for: `rsR2Name_${stage}`, text: t("İkinci değerlendirici") }), r2Name, start,
          r2?.reviewed ? el("a", { href: `/api/research/${pid}/screen/${stage}/second.csv`, class: "button-link ghost-link small", text: t("İki değerlendirici (CSV)") }) : null),
        r2On ? el("p", { class: "msg info", text: t("Kör tarama: birincinin kararları ve yapay zekâ önerileri gösterilmiyor. Uyuşmazlıkları tarama bitince, bu kipten çıkıp çözün.") }) : null,
        r2Line(), r2On || r2?.open ? r2Work : null);
    };
    // sayılar açılınca yüklenir (büyük havuzda aşama sorgusu pahalı)
    r2Box.addEventListener("toggle", async () => { if (!r2Box.open) return; if (!r2) await r2Load(); if (!r2On && r2?.open) r2Fetch(); });

    const onKey = (e) => {
      if (!node.isConnected) { document.removeEventListener("keydown", onKey); return; }
      if (r2On) return;   // ikinci değerlendirici kipinde birincinin kısayolları çalışmaz
      if (!node._keys || e.ctrlKey || e.metaKey || e.altKey || /INPUT|TEXTAREA|SELECT/.test(document.activeElement?.tagName || "")) return;
      const k = e.key.toLocaleLowerCase("tr");
      if (k === "d") node._keys.include();
      else if (k === "b" && node._keys.maybe) node._keys.maybe();
      else if (k === "a" && node._keys.ai) node._keys.ai();
      else if (k === "h") { if (node._keys.reason.value) node._keys.exclude(); else node._keys.reason.focus(); }
      else if (e.key === "ArrowLeft") node._keys.prev();
      else if (e.key === "ArrowRight") node._keys.next();
      else return;
      e.preventDefault();
    };
    drawR2();
    if (s.accessible) { document.addEventListener("keydown", onKey); load(); aiP?.start(); }
    else head.replaceChildren(el("p", { class: "hint", text: t("Önceki adımlar tamamlanınca açılır.") }));
    return { node, value: () => ({ note: note.value }) };
  }
  // n. Konu benzerliği (yapay zekâ, 3.1.12): eserlerin araştırma sorusuna anlamsal benzerliği; eşiğin altındakiler
  // tamamlarken onay penceresiyle dışlanır
  Object.assign(FORMS, {
    topic_ai(s) {
      const d = s.data || {};
      const saved = d.criteria || {};
      // 4.2.2 iki aşama: 1. başlık ve özeti olanlar (threshold), 2. yalnızca başlığı olanlar (threshold_title)
      const c = { query: "", model: catalog.sim_default_model, threshold: null, keep_gold: true, ...saved };
      if (!("threshold_title" in saved)) c.threshold_title = saved.keep_sparse === false ? (saved.threshold ?? null) : null;
      // 4.2.3 puanlama yöntemi: birleşik (önerilen) ya da yalnızca kosinüs; yöntemi olmayan eski kayıtta eşik kosinüstür
      if (!c.method) c.method = saved.threshold != null || c.threshold_title != null ? "cosine" : "fused";
      delete c.keep_sparse;
      let skipped = !!d.skipped, st = null, poll = null, seq = 0, wasRunning = false;
      const n = (x) => nf.format(x || 0);
      const nf3 = new Intl.NumberFormat(nf.resolvedOptions().locale, { minimumFractionDigits: 3, maximumFractionDigits: 3 });
      const pct = (x) => (x == null ? "—" : nf3.format(x));
      const note = textArea("rsSimNote", d.note, 2, { maxlength: 1000 });
      const qText = textArea("rsSimQ", c.query, 4, { maxlength: 3000 });
      const model = textInput("rsSimModel", c.model, { maxlength: 200, class: "mono" });
      const statusBox = el("div", { class: "rs-topic-index msg info" }, bookLoader(t("Yükleniyor…")));
      const out = el("div", { class: "rs-merge-out" });
      const list = el("div", { class: "rs-decisions" });
      const runBtn = el("button", { type: "button", text: t("Benzerliği hesapla"), disabled: !s.accessible });
      const lim = el("select", { "aria-label": t("Kaç eser") },
        el("option", { value: "", text: t("Tüm eserler") }), el("option", { value: "200", text: t("Önce 200 eserle dene") }));
      const skip = checkbox(t("Bu adımı atla (konu benzerliği kullanılmaz; eser dışlanmaz)"), skipped, (on) => { skipped = on; body.classList.toggle("off", on); });
      const method = el("select", { id: "rsSimMethod" },
        el("option", { value: "fused", text: t("Birleşik puan (önerilen)") }), el("option", { value: "cosine", text: t("Yalnızca konu metninin kosinüs benzerliği") }),
        el("option", { value: "classifier", text: t("Sınıflandırıcı (doğrulama örnekleminde eğitilen)") }));
      method.value = c.method;
      method.addEventListener("change", () => {   // ölçekler farklı: eşikler sıfırlanır
        c.method = method.value;
        for (const g of STAGES) ctl[g.key].set(null, false);
        refresh();
      });
      const signalsBox = el("div", { class: "hint" });
      const keepGold = checkbox(t("Altın setteki eserleri eşiğin altında kalsalar da havuzda tut (kararınız olarak yazılır)"), c.keep_gold,
        (on) => { c.keep_gold = on; refresh(); });
      qText.addEventListener("input", () => { c.query = qText.value; staleNote(); });
      let modelTouched = false;
      model.addEventListener("input", () => { modelTouched = true; c.model = model.value.trim() || catalog.sim_default_model; staleNote(); });
      let qTimer = null;
      const staleNote = () => { clearTimeout(qTimer); qTimer = setTimeout(refresh, 600); };
      // aşama başına eşik denetimleri
      const STAGES = [
        { key: "abstract", field: "threshold", id: "rsSimTh", title: "1. aşama: başlık ve özeti olan eserler",
          help: "Başlık ve özet birlikte vektöre çevrilir; eşiğin altındakiler dışlanmak üzere önerilir." },
        { key: "title", field: "threshold_title", id: "rsSimThT", title: "2. aşama: yalnızca başlığı olan eserler",
          help: "Özeti olmayan eserler yalnızca başlıkla değerlendirilir; puanları daha düşük ve dağınık olduğu için eşik ayrı seçilir. Eşik seçmezseniz bu eserlerin hepsi havuzda kalır." },
      ];
      const ctl = {};
      for (const g of STAGES) {
        const range = el("input", { type: "range", min: 0, max: 1, step: 0.005, class: "rs-sim-range", id: g.id, "aria-label": t("Eşik") });
        const num = el("input", { type: "number", min: 0, max: 1, step: 0.005, class: "rs-sim-num", "aria-label": t("Eşik (sayı)") });
        const clear = el("button", { type: "button", class: "link", text: t("Eşiği kaldır") });
        const set = (v, redraw = true) => {
          c[g.field] = v == null || v === "" || isNaN(+v) ? null : Math.round(+v * 1000) / 1000;
          if (c[g.field] != null) { range.value = String(c[g.field]); num.value = String(c[g.field]); } else num.value = "";
          if (redraw) { clearTimeout(qTimer); qTimer = setTimeout(refresh, 250); }
        };
        range.addEventListener("input", () => { num.value = range.value; set(range.value); });
        num.addEventListener("change", () => set(num.value));
        clear.addEventListener("click", () => set(null));
        ctl[g.key] = { range, num, clear, set };
        if (c[g.field] != null) set(c[g.field], false);
      }
      runBtn.addEventListener("click", async () => {
        runBtn.disabled = true;
        try { await api(`/api/research/${pid}/sim/run`, { criteria: c, limit: lim.value ? +lim.value : null }); wasRunning = true; watch(); refresh(); }
        catch (err) { toast("err", err.message); runBtn.disabled = !s.accessible; }
      });
      const watch = () => {
        clearTimeout(poll);
        poll = setTimeout(async () => { if (!node.isConnected) return; await refresh(); if (st?.task?.state === "running") watch(); }, 2500);
      };
      // örnekte sinyallerin aşama içi yüzdelikleri (birleşik puanda neden yüksek / düşük)
      const partsLine = (x) => (c.method === "fused" && x.parts?.length && st.signals?.length === x.parts.length
        ? el("div", { class: "hint rs-sim-parts", text: st.signals.map((g, i) => `${t(g.label)} ${Math.round(x.parts[i] * 100)}`).join(" · ") }) : null);
      const sample = (title, items) => items?.length ? el("details", { class: "rs-samples" }, el("summary", { text: `${t(title)} (${items.length})` }),
        el("ul", {}, ...items.map((x) => el("li", {}, el("span", { class: "mini-tag", text: pct(x.score) }), x.gold ? el("span", { class: "mini-tag ok", text: t("altın set") }) : null, " ",
          el("a", { class: "rs-title", href: `/library?record=${x.id}&research_id=${pid}`, text: x.title || `#${x.id}` }), x.year ? el("span", { class: "hint", text: ` (${x.year})` }) : null, partsLine(x))))) : null;
      const histo = (h, th, set, golds = []) => {
        if (!h?.length) return null;
        const max = Math.max(...h.map((b) => b.n)) || 1;
        return el("div", { class: "rs-sim-hist", role: "img", "aria-label": t("Benzerlik dağılımı") }, ...h.map((b, i) => {
          const g = golds.filter((v) => v >= b.lo && (v < b.hi || i === h.length - 1)).length;   // altın set eserleri bu bantta
          const bar = el("button", { type: "button", class: "rs-sim-bin" + (th != null && b.hi <= th ? " below" : "") + (g ? " gold" : ""), title: `${pct(b.lo)}–${pct(b.hi)}: ${n(b.n)}` + (g ? ` · ${t("altın set")}: ${n(g)}` : ""),
            style: `height:${Math.max(2, Math.round((b.n / max) * 100))}%`, "aria-label": `${pct(b.lo)}–${pct(b.hi)}: ${n(b.n)}` });
          bar.addEventListener("click", () => set(b.hi));
          return bar;
        }));
      };
      const stageView = (g) => {
        const cs = st.counts?.stages?.[g.key] || {};
        const sv = st.stages?.[g.key] || {};
        const { range, num, clear, set } = ctl[g.key];
        const head = el("h5", { class: "wiz-sub", text: t(g.title) + ` (${n(cs.scored)})` });
        const golds = (sv.samples?.gold || []).map((x) => x.score);
        if (!cs.scored) return el("div", { class: "rs-sim-stage" }, head, el("p", { class: "hint", text: t("Bu aşamada puanı olan eser yok.") }));
        const hs = sv.histogram || [];
        range.min = String(hs.length ? hs[0].lo : 0); range.max = String(hs.length ? hs[hs.length - 1].hi : 1);
        const th = c[g.field];
        if (th == null) range.value = range.min;
        return el("div", { class: "rs-sim-stage" }, head,
          el("p", { class: "hint", text: t(g.help) + " " + t("Çubuğa tıklayınca eşik oraya gelir; koyu çubuklar eşiğin altında.") }),
          histo(hs, th, set, golds),
          el("div", { class: "rs-sim-th" }, el("label", { for: g.id, text: t("Eşik") }), range, num, th != null ? clear : null),
          th == null ? el("p", { class: "msg info", text: t("Eşik seçilmedi: bu aşamadaki eserler dışlanmaz.") })
            : el("div", { class: "rs-scr-stats" }, el("b", { text: t(`Eşiğin altında dışlanacak: ${n(cs.excluded)} eser`) }),
              el("span", { class: "mini-tag ok", text: t(`Kalan: ${n(cs.scored - cs.excluded)}`) }),
              cs.gold ? el("span", { class: "mini-tag " + (cs.gold_below ? "todo" : "ok"), text: t(`Altın set: ${n(cs.gold)} eser, eşiğin altında ${n(cs.gold_below)}`) }) : null),
          golds.length ? el("p", { class: "hint", text: t(`Bu aşamada altın setin en düşük puanı ${pct(Math.min(...golds))}: eşik bunun altında kalırsa altın setten eser kaybedilmez.`) }) : null,
          sample("Eşiğin hemen altındakiler", sv.samples?.below), sample("Eşiğin hemen üstündekiler", sv.samples?.above),
          sample("En düşük benzerlik", sv.samples?.lowest), sample("En yüksek benzerlik", sv.samples?.highest),
          sample("Altın setteki eserler (en düşükten)", sv.samples?.gold));
      };
      const draw = () => {
        const cn = st.counts || {};
        const running = st.task?.state === "running";
        const p = st.provider;
        const spi = st.speed?.sec || 0;
        const todo = Math.max(0, (cn.total || 0) - (st.embedded || 0));
        statusBox.className = "rs-topic-index msg " + (running ? "info" : cn.missing ? "warn" : "ok");
        statusBox.replaceChildren(...[
          el("div", { class: "rs-topic-index-row" },
            el("span", { text: running ? t("Benzerlik hesaplanıyor")
              : cn.missing ? t(`Anahtar kelime taramasından geçen ${n(cn.total)} eser: ${n(cn.scored)} eserin puanı güncel, ${n(cn.missing)} eserin puanı yok ya da eski (puansız eserler dışlanmaz, havuzda kalır).`)
              : t(`Anahtar kelime taramasından geçen ${n(cn.total)} eserin hepsinin puanı güncel.`) }),
            el("span", { class: "rs-prep-run" }, lim, runBtn)),
          p ? el("p", { class: "hint", text: t(`Sağlayıcı: ${p.name} · gömme modeli: ${c.model}`) + (todo && spi && !running ? " · " + t(`vektöre çevrilecek ${n(todo)} eser, tahmini ~${typeof aiDuration === "function" ? aiDuration(todo * spi) : Math.round(todo * spi) + " sn"}`) + (st.speed?.measured ? "" : " " + t("(varsayılan hız; ilk istekten sonra ölçülür)")) : "") })
            : el("p", { class: "msg warn", text: st.provider_error || t("Yapay zekâ sağlayıcısı seçilmemiş.") }),
          running ? jobProgress(st.task, { label: st.task.stage }) : null].filter(Boolean));
        runBtn.disabled = running || !s.accessible || !p;
        const sg = st.signals || [];
        signalsBox.replaceChildren(c.method === "fused" ? t("Birleşik puanın sinyalleri: ") + sg.map((x) => t(x.label) + (x.kind === "lexical" ? ` (${t("kavram grubu, kelime puanı")})` : x.kind === "element" ? ` (${t("PICOS")})` : "")).join(" · ")
          : t("Puan: konu metninin kosinüs benzerliği."));
        drawCal();
        if (c.method === "classifier" && !st.calib?.classifier?.valid) { out.replaceChildren(el("p", { class: "msg warn", text: t("Sınıflandırıcı eğitilmemiş ya da puanlar değiştiği için geçersiz: yukarıdaki doğrulama örnekleminden eğitin ya da başka bir puanlama seçin.") })); return; }
        if (!cn.scored) { out.replaceChildren(el("p", { class: "hint", text: t("Puanlar henüz hesaplanmadı. “Benzerliği hesapla” her eserin başlığını ve özetini gömme modeliyle vektöre çevirir ve konu metnine benzerliğini hesaplar; büyük kümede önce 200 eserle deneyin.") })); return; }
        const any = c.threshold != null || c.threshold_title != null;
        out.replaceChildren(el("div", {}, ...STAGES.map(stageView),
          any ? el("div", { class: "rs-scr-stats" },
            el("b", { text: t(`Toplam dışlanacak: ${n(cn.excluded)} eser`) }),
            el("span", { class: "mini-tag ok", text: t(`Havuzda kalan: ${n(cn.included)}`) }),
            cn.missing ? el("span", { class: "mini-tag", text: t(`Puansız (havuzda kalır): ${n(cn.missing)}`) }) : null,
            cn.band ? el("span", { class: "mini-tag", text: t(`Eşik bandında (kararsız): ${n(cn.band)}`) }) : null,
            cn.gold_kept ? el("span", { class: "mini-tag ok", text: t(`Altın setten havuzda tutulan: ${n(cn.gold_kept)}`) }) : null,
            cn.gold_lost ? el("span", { class: "mini-tag todo", text: t(`Altın setten kaybedilen: ${n(cn.gold_lost)} / ${n(cn.gold_total)}`) }) : null,
            (cn.overridden_include || cn.overridden_exclude) ? el("span", { class: "hint", text: t(`Elle karar: ${n(cn.overridden_include)} dahil, ${n(cn.overridden_exclude)} dışla`) }) : null)
            : el("p", { class: "msg info", text: t("En az bir aşamanın eşiğini seçin: altındaki eserler dışlanmak üzere önerilir. Adımı tamamlarken dışlamayı ayrıca onaylarsınız.") })));
      };
      // 4.4.18 çalıştırma sırası (adımın başında), ⓘ açıklamaları ve eşik bölümünün uyarısı
      const flowBox = el("div", { class: "rs-sim-flow msg info" },
        el("b", { text: t("Çalıştırma sırası") }),
        el("ol", {}, ...[
          "“Benzerliği hesapla”",
          "“Örneklem çek” → eserleri ilgili / ilgisiz işaretle",
          "AUC satırına bak: birleşik puan mı, sınıflandırıcı mı?",
          "Gerekirse “Sınıflandırıcıyı eğit” → Puanlama'da “Sınıflandırıcı”yı seç",
          "Her aşama için hedef duyarlılığı seç, “Önerilen eşiği uygula”",
          "“Taslak olarak kaydet” → eşik bandında yapay zekâ → “Tamamla ve devam et”",
        ].map((x) => el("li", { text: t(x) }))));
      const targetInfo = () => infoTip(t("Hedef duyarlılık nedir?"),
        el("b", { text: t("Hedef duyarlılık") }),
        el("p", { text: t("Gerçekten ilgili eserlerin eşiğin üstünde (havuzda) kalan payı. Hedef yükseldikçe daha az ilgili eser kaybedilir, ama eşik düşer ve p. Başlık ve özet taramasında elle bakılacak eser artar.") }),
        el("ul", {},
          el("li", {}, el("b", { text: "%90: " }), t("ilgili eserlerin ~%10'unun kaybını göze alır; eşik en yüksek, havuz en küçük. Hızlı kapsam taraması ya da ön çalışma için; sistematik derlemede genellikle düşük kabul edilir.")),
          el("li", {}, el("b", { text: "%95: " }), t("~%5 kayıp; otomatik eleme araçlarında yaygın kabul gören değer (varsayılan).")),
          el("li", {}, el("b", { text: "%98: " }), t("~%2 kayıp; hiçbir çalışmanın kaçırılmaması önemliyse. Eşik en düşük, elle taranacak eser en çok."))),
        el("p", { class: "hint", text: t("Örneklemde ilgili işaret azsa güven aralığı geniştir; %98 ya hiç sağlanamaz ya da “en düşük puanlı ilgili eseri de tut” anlamına gelir.") }));
      const suggestInfo = () => infoTip(t("Önerilen eşik nedir?"),
        el("b", { text: t("Önerilen eşik ve hedef duyarlılık") }),
        el("p", { text: t("Hedef girdidir, önerilen eşik çıktıdır: ilgili işaretli eserlerin puanları sırayla denenir, hedefi hâlâ sağlayan en yüksek eşik önerilir. Hedef yükselince önerilen eşik düşer (ya da aynı kalır), hedef düşünce yükselir.") }),
        el("p", { text: t("Öneri her aşama için ayrıdır: “Önerilen eşiği uygula” yalnızca o satırdaki aşamanın eşiğini doldurur, diğerine dokunmaz ve kaydetmez.") }),
        el("p", { text: t("Ters yönde: eşiği elle seçince satırda o eşiğin tahmini duyarlılığı gösterilir; hedefin altındaysa satır uyarı rengine döner. Dışlamayı her zaman eşik alanındaki değer belirler; hedef yalnızca öneriyi ve uyarıyı etkiler.") }));
      const thWarn = el("div", { class: "rs-sim-warn", role: "note" },
        el("span", { class: "rs-sim-warn-icon", "aria-hidden": "true", text: "⚠" }),
        el("div", {}, el("b", { text: t("Eşikleri en son seçin") }), " ",
          t("Önce doğrulama örneklemini işaretleyin ve (gerekirse) sınıflandırıcıyı eğitip Puanlama'da seçin; sonra her aşamanın eşiğini “Önerilen eşiği uygula” ile belirleyin. Puanlama değişince eşikler sıfırlanır; eşik bandındaki yapay zekâ da kaydedilen eşiklerle çalışır.")));
      // --- 4.3.2 doğrulama örneklemi (kullanıcı etiketi) ve sınıflandırıcı
      const calBox = el("div", { class: "rs-leak" });
      const calList = el("div", {});
      let calItems = null;
      const pc = (x) => (x == null ? "—" : `%${Math.round(x * 1000) / 10}`);
      const target = el("select", { id: "rsSimTarget" }, ...[[0.9, "%90"], [0.95, "%95"], [0.98, "%98"]].map(([v, l]) => el("option", { value: v, text: l })));
      target.value = String(c.target_recall ?? 0.95);
      target.addEventListener("change", () => { c.target_recall = +target.value; refresh(); });
      const size = el("select", { "aria-label": t("Örneklem büyüklüğü") }, ...[100, 150, 200].map((v) => el("option", { value: v, text: t(`${v} eser`) })));
      size.value = "150";
      const loadCal = async () => { try { calItems = await api(`/api/research/${pid}/sim/sample`); } catch { calItems = null; } drawCalList(); };
      const drawCalList = () => {
        const items = calItems?.items || [];
        if (!items.length) { calList.replaceChildren(); return; }
        calList.replaceChildren(el("details", { class: "rs-samples" }, el("summary", { text: t(`Örneklemdeki eserler: ${n(calItems.labeled)} / ${n(calItems.size)} işaretlendi`) }),
          el("ul", { class: "rs-leak-list" }, ...items.map((x) => {
            const mk = (lab, txt) => {
              const b = el("button", { type: "button", class: (x.label === lab ? "" : "secondary ") + "small", text: t(txt), "aria-pressed": String(x.label === lab), disabled: !s.accessible });
              b.addEventListener("click", async () => {
                try {
                  const r = await api(`/api/research/${pid}/sim/sample/label`, { record_id: x.id, label: x.label === lab ? null : lab });
                  x.label = x.label === lab ? null : lab;
                  calItems.labeled = r.labeled;
                  drawCalList(); clearTimeout(qTimer); qTimer = setTimeout(refresh, 800);
                } catch (err) { toast("err", err.message); }
              });
              return b;
            };
            return el("li", {}, el("div", { class: "rs-leak-item" },
              el("a", { class: "rs-title", href: `/library?record=${x.id}&research_id=${pid}`, target: "_blank", text: x.title || `#${x.id}` }),
              x.year ? el("span", { class: "hint", text: ` (${x.year})` }) : null,
              x.abstract ? el("p", { class: "hint rs-leak-abs", text: x.abstract }) : el("p", { class: "hint", text: t("(özet yok)") })),
              el("div", { class: "rs-gap-edit" }, mk("relevant", "İlgili"), mk("irrelevant", "İlgisiz")));
          }))));
        const det = calList.querySelector("details");
        if (det && calList.dataset.open === "1") det.open = true;
        det?.addEventListener("toggle", () => { calList.dataset.open = det.open ? "1" : ""; });
      };
      const drawCal = () => {
        const cal = st?.calib || {};
        const parts = [el("p", { class: "field-help", text: t("Eşiği tahmine değil ölçüme dayandırmak için: puanı olan eserlerden katmanlı rastgele örneklem çekilir (iki aşama × beş puan dilimi, her dilimden eşit sayıda eser). Her eseri başlığına ve özetine bakarak ilgili ya da ilgisiz işaretleyin; işaret karar değildir, eser havuzda olduğu gibi kalır. İşaretlerden her aşamada seçili eşiğin tahmini duyarlılığı (ilgili eserlerin havuzda kalan payı, %95 güven aralığıyla) ve hedef duyarlılığı sağlayan en yüksek eşik hesaplanır.") })];
        const draw = el("button", { type: "button", class: cal.size ? "secondary small" : "small", text: cal.size ? t("Yeni örneklem çek") : t("Örneklem çek"), disabled: !s.accessible || !st?.counts?.scored });
        draw.addEventListener("click", async () => {
          if (cal.labeled && !(await confirmDialog({ title: t("Yeni örneklem"), confirmText: t("Yeni örneklem çek"),
            message: t("Yeni örneklem çekilecek. İşaretler yalnızca yeni örneklemde de bulunan eserler için korunur; eğitilmiş sınıflandırıcı silinir.") }))) return;
          draw.disabled = true;
          try { calItems = await api(`/api/research/${pid}/sim/sample`, { criteria: c, size: +size.value }); calList.dataset.open = "1"; drawCalList(); refresh(); }
          catch (err) { toast("err", err.message); draw.disabled = false; }
        });
        parts.push(el("div", { class: "rs-sim-calrow" }, size, draw,
          el("span", { class: "rs-sim-target" }, el("label", { for: target.id, text: t("Hedef duyarlılık") }), target, targetInfo())));
        if (cal.size) {
          parts.push(el("p", { class: "hint", text: t(`Örneklem: ${n(cal.size)} eser, ${n(cal.labeled)} tanesi işaretlendi.`) }));
          for (const g of STAGES) {
            const e = cal.stages?.[g.key];
            if (!e) continue;
            const line = [t(g.title) + ": " + t(`${n(e.labeled)} işaretli (${n(e.relevant)} ilgili, ${n(e.irrelevant)} ilgisiz)`)];
            if (!e.relevant) line.push(t("ilgili eser yok: duyarlılık ölçülemez"));
            else {
              if (e.threshold != null) line.push(t(`eşikte tahmini duyarlılık ${pc(e.recall)}`) + (e.ci ? ` (${t("%95 GA")} ${pc(e.ci[0])}–${pc(e.ci[1])})` : "")
                + (e.lost ? " · " + t(`kaybedilecek ilgili eser ~${n(e.lost)}`) : ""));
              line.push(e.suggested != null ? t(`${pc(cal.target)} duyarlılık için önerilen eşik ${pct(e.suggested)}`) : t("hedef duyarlılığı sağlayan eşik yok"));
            }
            const ok = e.recall == null || e.recall >= cal.target;
            const use = e.suggested != null ? el("button", { type: "button", class: "link small", text: t("Önerilen eşiği uygula") }) : null;
            use?.addEventListener("click", () => ctl[g.key].set(e.suggested));
            parts.push(el("p", { class: "msg " + (e.threshold != null && !ok ? "warn" : "info") }, line.join(" · "), use ? " " : null, use, suggestInfo()));
          }
          if (cal.cv_scores) parts.push(el("p", { class: "hint", text: t("Sınıflandırıcı seçili: duyarlılık ve önerilen eşik, her eserin kendi işaretini görmemiş modelden alınan çapraz doğrulama tahminleriyle ölçülür.") }));
          const cl0 = cal.classifier;
          // 4.4.18 sınıflandırıcının AUC'si yalnızca örneklem işaretleriyle; birleşik puan aynı eserlerde (eski eğitimde: bütün işaretlerde)
          const fusedAuc = cl0?.cv && cl0.auc_fused != null ? cl0.auc_fused : cal.auc?.fused;
          if (cal.auc) parts.push(el("p", { class: "hint", text: t(`Ayırma gücü (AUC, işaretli eserlerde; 1 kusursuz, 0,5 rastgele): birleşik puan ${fusedAuc ?? "—"} · kosinüs ${cal.auc.cosine ?? "—"}`)
            + (cl0?.auc_cv != null ? " · " + t(`sınıflandırıcı ${cl0.auc_cv} (çapraz doğrulama)`) : "") }));
          parts.push(el("div", { class: "rs-sim-clf-help field-help" },
            el("b", { text: t("Sınıflandırıcı ne zaman?") }), " ",
            t("Eşikleri seçmeden önce eğitin: Puanlama'da “Sınıflandırıcı”ya geçince eşikler sıfırlanır (puan olasılığa dönüşür) ve eşik bandı da kaydedilen eşiklerle hesaplanır. Birleşik puanın AUC'si zaten yüksekse (yaklaşık 0,9 ve üstü) kazanç küçüktür, birleşik puanla devam edin. Sınıflandırıcıyı yalnızca çapraz doğrulamalı AUC'si birleşik puanınkinden belirgin şekilde yüksekse seçin. Altın set eserleri eğitime ilgili örnek olarak girer ama AUC'ye ve duyarlılık ölçümüne girmez; sonradan işaret ekler ya da değiştirirseniz yeniden eğitin.")));
          const train = el("button", { type: "button", class: "secondary small", text: cal.classifier ? t("Sınıflandırıcıyı yeniden eğit") : t("Sınıflandırıcıyı eğit"), disabled: !s.accessible || (cal.labeled || 0) < 16 });
          train.addEventListener("click", async () => {
            train.disabled = true;
            try { const r = await api(`/api/research/${pid}/sim/classifier`, { criteria: c }); toast("ok", t(`Sınıflandırıcı eğitildi: AUC ${r.auc_cv ?? "—"} (çapraz doğrulama), birleşik puan ${r.auc_fused ?? "—"}.`)); refresh(); }
            catch (err) { toast("err", err.message); train.disabled = false; }
          });
          const cl = cal.classifier;
          parts.push(el("div", { class: "rs-gap-edit" }, train,
            el("span", { class: "hint", text: cl ? (cl.valid ? t(`Eğitildi: ${n(cl.n_pos)} ilgili, ${n(cl.n_neg)} ilgisiz eserle`) + (cl.gold ? t(` (${n(cl.gold)} altın set eseri dahil)`) : "") + ". " + t("Kullanmak için Puanlama'da “Sınıflandırıcı”yı seçin.")
              : t("Puanlar değişti: sınıflandırıcıyı yeniden eğitin.")) : t("En az 8 ilgili ve 8 ilgisiz işaret gerekir (altın set eserleri ilgili sayılır). Sınıflandırıcı birleşik puanın sinyallerini işaretlerinizle yeniden ağırlıklandırır.") })));
        }
        calBox.replaceChildren(...parts, calList);
      };
      // --- 4.3.2 eşik bandında yapay zekâ önerisi (PICOS öğeleri ve çalışma tipi, ölçüt başına alıntıyla)
      const bandIn = el("input", { type: "number", min: 0.005, max: 0.3, step: 0.005, class: "rs-sim-num", value: String(c.ai_band ?? 0.05), "aria-label": t("Eşik bandı") });
      bandIn.addEventListener("change", () => { c.ai_band = Math.min(0.3, Math.max(0.005, +bandIn.value || 0.05)); bandIn.value = String(c.ai_band); staleNote(); });
      const aiBox = el("details", { class: "rs-new rs-ai-panel" });
      const saveDraft = () => api(`/api/research/${pid}/steps/topic_ai`, { data: { criteria: c, note: note.value }, complete: false }, "PUT");
      const aiP = aiSuggestPanel(aiBox, "simai", s, { alive: () => node.isConnected, onApplied: () => refresh(), onDone: () => {},
        intro: "Eşiğe yakın eserler (eşiğin iki yanında bant genişliği kadar puan farkı olanlar) yapay zekâya sorulur: c. adımındaki her PICOS öğesi ve çalışma tipi için ayrı ayrı “karşılıyor / karşılamıyor / belirsiz”, başlıktan ya da özetten birebir alıntıyla. Kararı kod verir: bir PICOS öğesi açıkça karşılanmıyorsa Hariç (PRISMA: Konu uygun değil), yalnızca çalışma tipi uymuyorsa Hariç (Çalışma tipi uygun değil), hepsi karşılanıyorsa Dahil (eşiğin altında olsa da havuzda kalır), diğer durumlarda Belirsiz (eser eşiğe göre kalır ya da dışlanır). Alıntısı doğrulanmayan yargı Belirsiz sayılır. Öneriler kaydedilen eşiklerle istenir (başlatınca taslak kaydedilir).",
        decisions: [["exclude", "Hariç önerileri"], ["include", "Dahil önerileri"]], pendingLabel: "Önerisi olmayan eşik bandı eseri",
        before: () => saveDraft() });
      const refresh = async () => {
        const my = ++seq;
        try { st = await api(`/api/research/${pid}/sim/status`, { criteria: c }); }
        catch (err) { if (my === seq) out.replaceChildren(el("p", { class: "msg err", text: err.message })); return; }
        if (my !== seq) return;
        if (!qText.value) qText.placeholder = st.query_default || "";
        // model kaydedilmemişse sağlayıcıdaki gömme modeli (ör. bge-m3:latest) kullanılır
        if (!d.criteria?.model && !modelTouched && st.provider?.model && c.model !== st.provider.model) {
          c.model = st.provider.model; model.value = c.model; modelTouched = true; return refresh();
        }
        draw();
        if (st.task?.state === "running") { wasRunning = true; watch(); }
        else if (wasRunning) { wasRunning = false; refresh(); }
      };
      const body = el("div", { class: skipped ? "off" : "" },
        statusBox, aiCheckNote("Benzerlik puanı yapay zekâyla (gömme modeli) hesaplanır ve hatalı olabilir: eşiği seçmeden önce eşiğin iki yanındaki örnekleri kontrol edin."),
        field("Konu metni", qText, "Eserlerin benzerliği bu metne göre ölçülür. Boş bırakılırsa c. Araştırma sorusu adımındaki soru, konu, amaç ve PICOTS'tan kurulur (kutudaki soluk metin). İngilizce yazın."),
        field("Puanlama", method, "Birleşik puan: konu metninin, c. adımındaki PICOS öğelerinin (popülasyon, müdahale, karşılaştırma, sonuç; ayrı ayrı) gömme benzerlikleri ve j. adımının zorunlu kavram gruplarının kelime puanı (başlık, anahtar kelime ve özette terimlerin geçişi). Ölçekleri farklı olduğu için her sinyal aşamanın içinde sıraya çevrilir (0 en düşük, 1 en yüksek) ve ortalaması alınır: gömme sinyalleri yarı, kelime puanı yarı ağırlıkta. Yalnızca konu metniyle benzer görünen ama bir PICOS öğesini ya da kavramı taşımayan eserler daha aşağı iner. Yöntem değişince eşikler sıfırlanır."),
        signalsBox,
        field("Gömme modeli", model, "Ollama'da bge-m3 (çok dilli, 8.192 belirteç; “ollama pull bge-m3” ile kurulur); daha hızlısı nomic-embed-text. Sağlayıcı Admin > Ayarlar > Yapay zekâ > Görev yönlendirme'de “Konu benzerliği” için seçilir. Konu metni ya da model değişirse puanlar yeniden hesaplanmalıdır (önceden vektöre çevrilen eserler yeniden çevrilmez)."),
        el("h4", { class: "wiz-sub", text: t("Doğrulama örneklemi ve sınıflandırıcı") }), calBox,
        el("h4", { class: "wiz-sub", text: t("Sonuç ve eşikler (iki aşama)") }), thWarn, out, keepGold,
        el("h4", { class: "wiz-sub", text: t("Eşik bandında yapay zekâ (PICOS ve çalışma tipi)") }),
        field("Eşik bandı", bandIn, "Eşiğin iki yanında bu kadar puan farkındaki eserler yapay zekâya sorulur (birleşik puanda 0,05 ≈ aşamanın %10'u). Bant, kaydedilen eşiklere göre hesaplanır."),
        aiBox,
        el("p", { class: "field-help", text: t("Puan yüksekse eser araştırma sorusuna yakındır. Eşiğin altındakiler, adımı tamamlarken onayınızla dışlanır ve PRISMA'da Tarama kutusunda “Konu uygun değil” satırında sayılır; eşik bandında yapay zekânın önerisiyle çalışma tipi uymadığı için dışladıklarınız “Çalışma tipi uygun değil” satırındadır. Adımı tamamlamak kontrol noktası B'dir: o ana kadar dışlanan eserler çalışma tablosundan çıkarılır. Kararlar sonra tek tek değiştirilebilir. Benzerlik puanı olmayan ya da değerlendirilemeyen eserler (başlığı ve özeti yok, vektöre çevrilemedi) dışlanmaz, havuzda kalır.") }));
      const node = el("div", { class: "wiz-form" }, flowBox, skip, body,
        field("Not (isteğe bağlı)", note, "Yöntem bölümü için: kullanılan model, konu metni ve iki aşamanın eşikleri."));
      if (s.state === "done" || s.state === "stale") {
        if (d.checkpoint) node.append(el("p", { class: "msg ok", text: t(`Kontrol noktası B onaylandı: ${nf.format(d.checkpoint.removed || 0)} eser çalışma tablosundan çıkarıldı (karar geçmişinde ve PRISMA'da kalır).`) }));
        if (!d.skipped) { node.append(el("h4", { class: "wiz-sub", text: t("Eser kararları") }), list); decisionList(list, "exclude", "sim"); }
      }
      if (s.accessible) { refresh(); loadCal(); aiP.start(); }
      else out.replaceChildren(el("p", { class: "hint", text: t("Önceki adımlar tamamlanınca açılır.") }));
      return {
        node,
        value: () => (skipped ? { skipped: true, note: note.value } : { criteria: c, note: note.value, confirm: confirmN }),
        // tamamlamak dışlamayı onaylamaktır: dışlanacak eser sayısı onay penceresinde gösterilir
        confirm: async () => {
          confirmN = null;
          if (skipped) return true;
          const cn = st?.counts || {};
          const ex = cn.excluded || 0;
          if (!ex) return true;
          const sg = cn.stages || {};
          const parts = [];
          if (c.threshold != null) parts.push(t(`1. aşamada (başlık ve özet, eşik ${pct(c.threshold)}) ${n(sg.abstract?.excluded)} eser`));
          if (c.threshold_title != null) parts.push(t(`2. aşamada (yalnızca başlık, eşik ${pct(c.threshold_title)}) ${n(sg.title?.excluded)} eser`));
          const gl = cn.gold_lost ? " " + t(`Altın setten ${n(cn.gold_lost)} eser de dışlanacak.`) : "";
          const ok = await confirmDialog({ title: t("Konu benzerliğiyle dışlama"), confirmText: t(`${n(ex)} eseri dışla`), danger: true,
            message: t(`Konu benzerliği eşiğin altında kalan ${n(ex)} eser dışlanacak (PRISMA, Tarama: Konu uygun değil): `) + parts.join("; ") + "."
              + (cn.missing ? " " + t(`Puanı olmayan ${n(cn.missing)} eser dışlanmaz, havuzda kalır.`) : "") + gl + " " + t("Kontrol noktası B: bu adıma kadar dışlanan bütün eserler çalışma tablosundan çıkarılır; kararlar sonra tek tek değiştirilebilir (Dahil et ile eser havuza döner).") });
          if (ok) confirmN = ex;
          return ok;
        },
      };
    },
  });
  let confirmN = null;
  Object.assign(FORMS, {
    ta_screen: (s) => screenForm(s, "ta"),
    ft_screen: (s) => screenForm(s, "ft"),
    prisma(s) {
      const d = s.data || {};
      const note = textArea("rsPrismaNote", d.note, 3, { maxlength: 2000 });
      const box = el("div", {}, bookLoader(t("PRISMA sayıları hesaplanıyor…")));
      const node = el("div", { class: "wiz-form" }, box, field("Not (isteğe bağlı)", note, "Akış şemasıyla ilgili açıklama (ör. kayıt dışı kaynaklar, elle eklenen çalışmalar)."));
      if (s.accessible) api(`/api/research/${pid}/prisma`).then((r) => box.replaceChildren(prismaView(r))).catch((err) => box.replaceChildren(el("p", { class: "msg err", text: err.message })));
      else if (d.prisma?.screened != null) box.replaceChildren(prismaView({ prisma: d.prisma }));
      return { node, value: () => ({ note: note.value }) };
    },
  });
  // 4.4.1 u. Veri çıkarımı (CHARMS): form düzenleyici, yapay zekâ çıkarımı (üç model), eser başına karşılaştırma tablosu
  const CHARMS_FLAG = { quote: "alıntı metinde bulunamadı", number: "sayı alıntıda yok", no_answer: "yanıt alınamadı" };
  const CHARMS_FILTER = [["all", "Tüm alanlar"], ["disagree", "Modellerin ayrıştığı alanlar"], ["agree", "Modellerin uyuştuğu alanlar"],
    ["empty", "Değeri boş alanlar"], ["flagged", "Denetim uyarısı olan yanıtlar"]];
  Object.assign(FORMS, {
    charms(s) {
      const d = s.data || {};
      let fields = Array.isArray(d.fields) ? d.fields.map((f) => ({ ...f })) : null;   // null: şablon (sunucudan)
      let template = d.template || "charms";
      let view = null, poll = null, running = false, workIdx = 0;
      const note = textArea("rsCharmsNote", d.note, 2, { maxlength: 1000 });
      const formBox = el("details", { class: "rs-new rs-charms-form" });
      const aiBox = el("details", { class: "rs-new rs-ai-panel" });
      const dataBox = el("div", { class: "rs-charms-data" }, bookLoader(t("Veri çıkarımı yükleniyor…")));
      const node = el("div", { class: "wiz-form" }, formBox, aiBox, dataBox,
        field("Not (isteğe bağlı)", note, "Veri çıkarımıyla ilgili açıklama (ör. yazarlarla iletişim, birden çok model raporlayan çalışmalar)."));
      const alive = () => node.isConnected;
      // tablo içindeki düzenlemeler adım formunu "kaydedilmemiş" saymasın (her değer ayrı kaydedilir)
      dataBox.addEventListener("input", (e) => e.stopPropagation());
      dataBox.addEventListener("change", (e) => e.stopPropagation());
      aiBox.addEventListener("change", (e) => e.stopPropagation());

      const drawForm = () => {
        const open = formBox.open;
        const tpl = el("select", { "aria-label": t("Şablon") }, ...(view?.templates || []).map((x) =>
          el("option", { value: x.key, text: `${t(x.label)} (${x.n} ${t("alan")})`, selected: x.key === template })));
        const apply = el("button", { type: "button", class: "secondary small", text: t("Şablonu uygula"), disabled: !s.accessible });
        apply.addEventListener("click", async () => {
          if (!(await confirmDialog({ title: t("Şablonu uygula"), confirmText: t("Uygula"),
            message: t("Formdaki alanlar seçilen şablonun alanlarıyla değiştirilecek. Girilmiş değerler ve yapay zekâ yanıtları silinmez; aynı anahtarlı alanlarda yeniden görünür. Kaydetmek için “Taslak olarak kaydet” deyin.") }))) return;
          template = tpl.value; fields = null;
          try { const r = await api(`/api/research/${pid}/steps/charms`, { data: { template, fields: null, note: note.value }, complete: false }, "PUT"); render(r); }
          catch (err) { toast("err", err.message); }
        });
        const list = fields || view?.fields || [];
        const rows = list.map((f, i) => {
          const inp = (k, w, ph) => { const x = el("input", { value: f[k] || "", placeholder: t(ph), "aria-label": t(ph), maxlength: k === "help" ? 400 : 160, class: w });
            x.addEventListener("input", () => { ensure(); fields[i][k] = x.value; }); return x; };
          const type = el("select", { "aria-label": t("Tür") }, ...[["text", "Metin"], ["number", "Sayı"]].map(([v, l]) => el("option", { value: v, text: t(l), selected: f.type === v })));
          type.addEventListener("change", () => { ensure(); fields[i].type = type.value; });
          const del = el("button", { type: "button", class: "link danger-link small", text: t("Sil"), "aria-label": t(`Alanı sil: ${f.label}`) });
          del.addEventListener("click", () => { ensure(); fields.splice(i, 1); formBox.dispatchEvent(new Event("change", { bubbles: true })); drawForm(); });
          return el("tr", {}, el("td", {}, inp("domain", "rs-charms-in", "Bölüm")), el("td", {}, inp("label", "rs-charms-in", "Alan")),
            el("td", {}, inp("help", "rs-charms-in wide", "Açıklama (yapay zekâya ne aranacağı)")), el("td", {}, type), el("td", {}, del));
        });
        const add = el("button", { type: "button", class: "secondary small", text: t("Alan ekle"), disabled: !s.accessible });
        add.addEventListener("click", () => { ensure(); fields.push({ domain: fields.at(-1)?.domain || "", label: "", help: "", type: "text" }); drawForm(); });
        formBox.replaceChildren(el("summary", { text: t(`Veri çıkarım formu (${list.length} alan)`) }),
          el("p", { class: "hint", text: t("Alanın anahtarı girilen değerleri ve yapay zekâ yanıtlarını alana bağlar: başlığı değiştirmek değerleri kaybettirmez. Formdaki değişiklikler “Taslak olarak kaydet” ile kaydedilince tabloya ve yapay zekâ çıkarımına yansır.") }),
          el("div", { class: "rs-gap-edit" }, tpl, apply),
          el("div", { class: "table-scroll" }, el("table", { class: "rs-charms-fields" },
            el("thead", {}, el("tr", {}, ...["Bölüm", "Alan", "Açıklama", "Tür", ""].map((h) => el("th", { text: t(h) })))),
            el("tbody", {}, ...rows))), el("p", {}, add));
        formBox.open = open;
        if (!s.accessible) formBox.querySelectorAll("input, select, button").forEach((x) => { x.disabled = true; });
      };
      const ensure = () => { if (!fields) fields = (view?.fields || []).map((f) => ({ ...f })); };

      const modelCols = () => {
        const slots = (view.models || []).map((m) => m.model);
        return [...slots, ...(view.seen_models || []).filter((m) => !slots.includes(m))];
      };
      const drawAI = () => {
        const open = aiBox.open || view.task?.state === "running";
        const items = [el("summary", { text: t("Yapay zekâ ile veri çıkarımı") }),
          el("p", { class: "hint", text: t("Seçilen model her eserin tam metninden formdaki alanlara en ilgili bölümleri okur ve her alan için değer ile metinden birebir alıntı verir. Alıntısı metinde bulunamayan ya da sayısı alıntıda geçmeyen yanıtlar işaretlenir. Yanıtlar karar değildir: geçerli değer olarak yalnızca tek tek “Kullan” dediğiniz ya da aşağıdan toplu kabul ettiğiniz yanıtlar yazılır.") }),
          aiCheckNote()];
        const ms = view.models || [];
        if (!ms.length) {
          items.push(el("p", { class: "msg warn" }, t("Görev yönlendirme'de CHARMS satırına model seçilmemiş."), " ", el("a", { href: "/admin#settings/ai", text: t("Yapay zekâ ayarları") })));
          aiBox.replaceChildren(...items); aiBox.open = open; return;
        }
        const task = view.task, run = task?.state === "running";
        if (view.task_other) items.push(el("p", { class: "msg info", text: t("Başka bir araştırmada veri çıkarımı sürüyor.") }));
        if (run) {
          const stop = el("button", { type: "button", class: "link danger-link", text: t("Durdur") });
          stop.addEventListener("click", async () => { stop.disabled = true; try { await api(`/api/scans/${task.id}/cancel`, {}); } catch (err) { toast("err", err.message); } });
          items.push(el("div", { class: "msg info" }, jobProgress(task, { label: task.stage }), stop));
        } else {
          if (view.interrupted) {
            const rb = el("button", { type: "button", class: "small", text: t("Kaldığı yerden devam et"), disabled: view.task_other || !s.accessible });
            rb.addEventListener("click", async () => {
              rb.disabled = true;
              try { await api(`/api/research/${pid}/charms/ai/resume`, {}); load(); }
              catch (err) { toast("err", err.message); rb.disabled = false; }
            });
            items.push(el("p", { class: "msg warn", text: t(view.interrupted.stopped ? `Görev durduruldu (${nf.format(view.interrupted.done || 0)} / ${nf.format(view.interrupted.total || 0)} eser). Kalanları aynı modelle sürdürmek için “Kaldığı yerden devam et” deyin.` : `Görev yarıda kaldı (${nf.format(view.interrupted.done || 0)} / ${nf.format(view.interrupted.total || 0)} eser): uygulama ya da bilgisayar yeniden başladı. Yerel model kendiliğinden yüklenmesin diye görev sürdürülmedi.`) }), el("div", { class: "actions" }, rb));
          }
          if (task?.result?.summary) items.push(el("p", { class: task.result.stopped || task.result.cancelled ? "msg warn" : "msg ok", text: t(task.result.summary) }));
          else if (task?.error) items.push(el("p", { class: "msg err", text: task.error }));
          const pick = el("select", { "aria-label": t("Model") }, ...ms.map((m) => el("option", { value: m.slot,
            text: m.last_at ? t(`Model ${m.slot}: ${m.name} · ${m.model} — son çıkarım ${fmtDate(m.last_at)}, ${nf.format(m.works)} eser`) : t(`Model ${m.slot}: ${m.name} · ${m.model} — Önceden taranmadı`) })));
          const lim = el("select", { "aria-label": t("Kaç eser") }, ...[[3, "3 eser (deneme)"], [10, "10 eser"], ["", "Yanıtı eksik eserlerin hepsi"]].map(([v, l]) => el("option", { value: v, text: t(l) })));
          const est = el("span", { class: "hint" });
          const cur = () => ms.find((m) => String(m.slot) === pick.value) || ms[0];
          const missing = () => view.works.filter((w) => view.fields.some((f) => !(((view.answers[w.work_id] || {})[f.key] || {})[cur().model]))).length;
          const count = () => (lim.value ? Math.min(Number(lim.value), missing()) : missing());
          const go = el("button", { type: "button", class: "small", text: t("Veriyi çıkar") });
          const upd = () => {
            const m = cur(), n = count();
            est.replaceChildren(el("span", { text: t(`yanıtı eksik ${nf.format(missing())} eser`) }),
              n ? el("span", { text: ` · ${t("tahmini süre")} ~${aiDuration(n * (m.speed?.sec || 0))}` }) : null);
            go.disabled = !n || !s.accessible || view.task_other || (m.cloud && !m.allow_data);
          };
          pick.addEventListener("change", upd); lim.addEventListener("change", upd); upd();
          go.addEventListener("click", async () => {
            const m = cur(), n = count();
            if (!(await confirmDialog({ title: t("Yapay zekâ ile veri çıkarımı"), confirmText: t("Başlat"),
              message: t(`${nf.format(n)} eserin yanıtı eksik alanları Model ${m.slot} (${m.name} · ${m.model}) ile sorulacak. Tahmini süre: ~${aiDuration(n * (m.speed?.sec || 0))} (eser başına ~${Math.round(m.speed?.sec || 0)} sn, ${m.speed?.measured ? "bu bilgisayarda ölçülen" : "varsayılan; ilk eserden sonra ölçülür"}). Görev arka planda çalışır; durdurup sonra kalanlarla sürdürebilirsiniz.`) }))) return;
            go.disabled = true;
            try { await api(`/api/research/${pid}/charms/ai`, { slot: m.slot, limit: lim.value ? Number(lim.value) : null }); load(); }
            catch (err) { toast("err", err.message); go.disabled = false; }
          });
          items.push(el("div", { class: "rs-gap-edit" }, pick, lim, go, est));
          if (cur().cloud && !cur().allow_data) items.push(el("p", { class: "msg warn", text: t("Bu bulut sağlayıcısına kayıt verisi gönderme onayı verilmemiş (Admin > Ayarlar > Yapay zekâ).") }));
          items.push(el("p", { class: "hint", text: t("İlk kez 3 eserle deneyip yanıtları tam metinle karşılaştırın. İki ya da üç modeli ayrı ayrı çalıştırırsanız tabloda modellerin uyuştuğu ve ayrıştığı alanları süzebilirsiniz.") }));
        }
        // toplu kabul (önizleme + onay) ve geri alma
        const cols = modelCols();
        if (cols.length) {
          const am = el("select", { "aria-label": t("Model") }, ...cols.map((m) => el("option", { value: m, text: m })));
          const af = el("select", { "aria-label": t("Hangi yanıtlar") }, ...[["verified", "Denetimi temiz yanıtlar (alıntı bulundu, sayılar tutuyor)"], ["agree", "Modellerin uyuştuğu yanıtlar"], ["all", "Bütün yanıtlar"]].map(([v, l]) => el("option", { value: v, text: t(l) })));
          const sc = el("select", { "aria-label": t("Kapsam") }, ...[["empty", "Yalnızca değeri boş alanlara"], ["all", "Mevcut değerlerin üzerine de"]].map(([v, l]) => el("option", { value: v, text: t(l) })));
          const acc = el("button", { type: "button", class: "secondary small", text: t("Önizle ve kabul et"), disabled: run || !s.accessible });
          acc.addEventListener("click", async () => {
            const body = { model: am.value, filter: af.value, scope: sc.value };
            acc.disabled = true;
            try {
              const pv = await api(`/api/research/${pid}/charms/accept/preview`, body);
              if (!pv.n) { toast("warn", t("Bu seçimle kabul edilecek yanıt yok.")); return; }
              if (!(await confirmDialog({ title: t("Yanıtları geçerli değer olarak kabul et"), confirmText: t("Kabul et"),
                message: pv.overwrite
                  ? t(`${nf.format(pv.n)} değer (${nf.format(pv.works)} eser) ${am.value} modelinin yanıtıyla yazılacak; ${nf.format(pv.overwrite)} mevcut değerin üzerine yazılır. Değerler sizin onayınızla, model adıyla kaydedilir; son toplu kabulü “Geri al” ile geri alabilirsiniz. Kabul etmeden önce bir örneği tam metinle denetleyin.`)
                  : t(`${nf.format(pv.n)} değer (${nf.format(pv.works)} eser) ${am.value} modelinin yanıtıyla yazılacak. Değerler sizin onayınızla, model adıyla kaydedilir; son toplu kabulü “Geri al” ile geri alabilirsiniz. Kabul etmeden önce bir örneği tam metinle denetleyin.`) }))) return;
              const r = await api(`/api/research/${pid}/charms/accept`, { ...body, confirm: pv.n });
              toast("ok", t(`${nf.format(r.changed)} değer yazıldı.`)); load();
            } catch (err) { toast("err", err.message); }
            finally { acc.disabled = false; }
          });
          items.push(el("h4", { class: "wiz-sub", text: t("Yanıtları toplu kabul et") }), el("div", { class: "rs-gap-edit" }, am, af, sc, acc));
        }
        if (view.last_batch) {
          const ub = el("button", { type: "button", class: "link small", text: t("Geri al"), disabled: run || !s.accessible });
          ub.addEventListener("click", async () => {
            if (!(await confirmDialog({ title: t("Son toplu kabulü geri al"), confirmText: t("Geri al"),
              message: t(`Son toplu kabulde yazılan ${nf.format(view.last_batch.n)} değer önceki hâline döner (önceden boş olanlar silinir). Sonradan elle değiştirdiğiniz değerlere dokunulmaz.`) }))) return;
            try { const r = await api(`/api/research/${pid}/charms/undo`, {}); toast("ok", t(`${nf.format(r.restored)} değer geri alındı.`)); load(); }
            catch (err) { toast("err", err.message); }
          });
          items.push(el("p", { class: "hint" }, t(`Son toplu kabul: ${view.last_batch.model} modelinden ${nf.format(view.last_batch.n)} değer.`), " ", ub));
        }
        aiBox.replaceChildren(...items); aiBox.open = open;
      };

      const saveValue = async (w, f, value, model = null) => {
        try {
          const r = await api(`/api/research/${pid}/charms/value`, { work_id: w.work_id, field: f.key, value, model }, "PUT");
          const vals = (view.values[w.work_id] ||= {});
          if (r.value) vals[f.key] = r.value; else delete vals[f.key];
          w.filled = view.fields.filter((x) => vals[x.key]).length;
          return true;
        } catch (err) { toast("err", err.message); return false; }
      };
      let filter = "all";
      const drawData = () => {
        if (!view.works.length) { dataBox.replaceChildren(el("p", { class: "msg info", text: t("s. Tam metin taramasında dahil edilen eser yok.") })); return; }
        workIdx = Math.min(workIdx, view.works.length - 1);
        const total = view.works.length * view.fields.length;
        const filled = view.works.reduce((a, w) => a + (w.filled || 0), 0);
        const sel = el("select", { "aria-label": t("Eser"), class: "rs-charms-work" }, ...view.works.map((w, i) => el("option", { value: i, selected: i === workIdx,
          text: `${w.first_author || "—"} ${w.year || ""} · ${(w.title || "").slice(0, 70)} (${w.filled || 0}/${view.fields.length})` })));
        sel.addEventListener("change", () => { workIdx = Number(sel.value); drawData(); });
        const prev = el("button", { type: "button", class: "secondary small", text: "←", "aria-label": t("Önceki eser"), disabled: workIdx === 0 });
        const next = el("button", { type: "button", class: "secondary small", text: "→", "aria-label": t("Sonraki eser"), disabled: workIdx >= view.works.length - 1 });
        prev.addEventListener("click", () => { workIdx -= 1; drawData(); });
        next.addEventListener("click", () => { workIdx += 1; drawData(); });
        const fsel = el("select", { "aria-label": t("Süzgeç") }, ...CHARMS_FILTER.map(([v, l]) => el("option", { value: v, text: t(l), selected: v === filter })));
        fsel.addEventListener("change", () => { filter = fsel.value; drawData(); });
        const w = view.works[workIdx];
        const vals = view.values[w.work_id] || {}, ans = view.answers[w.work_id] || {}, agr = view.agree[w.work_id] || {};
        const cols = modelCols();
        const keep = (f) => {
          const a = ans[f.key] || {};
          if (filter === "disagree") return agr[f.key] === false;
          if (filter === "agree") return agr[f.key] === true;
          if (filter === "empty") return !vals[f.key];
          if (filter === "flagged") return Object.values(a).some((x) => x.value && (x.flags || []).length);
          return true;
        };
        let domain = null;
        const rows = [];
        for (const f of view.fields.filter(keep)) {
          if (f.domain && f.domain !== domain) { domain = f.domain; rows.push(el("tr", { class: "rs-charms-domain" }, el("th", { colspan: 2 + cols.length, text: f.domain }))); }
          const v = vals[f.key];
          const ta = textArea(null, v?.value || "", 2, { maxlength: 2000, "aria-label": f.label, disabled: !s.accessible });
          ta.addEventListener("change", async () => { if (await saveValue(w, f, ta.value.trim() || null)) drawData(); });
          const src = v?.source === "ai" ? el("span", { class: "mini-tag todo", text: t(`YZ: ${v.model}`) }) : null;
          const cells = cols.map((m) => {
            const a = ans[f.key]?.[m];
            if (!a) return el("td", { class: "hint", text: "—" });
            if (!a.value) return el("td", { class: "hint", text: (a.flags || []).includes("no_answer") ? t("yanıt alınamadı") : t("bildirilmemiş") });
            const use = el("button", { type: "button", class: "link small", text: t("Kullan"), disabled: !s.accessible || v?.value === a.value });
            use.addEventListener("click", async () => { if (await saveValue(w, f, a.value, m)) drawData(); });
            return el("td", {}, el("div", { class: "rs-charms-ans", text: a.value }),
              a.quote ? el("div", { class: "hint rs-charms-quote", text: `“${a.quote}”` }) : null,
              ...(a.flags || []).filter((x) => CHARMS_FLAG[x]).map((x) => el("span", { class: "mini-tag warn", text: t(CHARMS_FLAG[x]) })), use);
          });
          const ag = agr[f.key];
          rows.push(el("tr", {}, el("td", { class: "rs-charms-label" }, el("strong", { text: f.label }), f.type === "number" ? el("span", { class: "hint", text: ` (${t("sayı")})` }) : null,
            ag != null ? el("div", {}, el("span", { class: `mini-tag ${ag ? "ok" : "warn"}`, text: t(ag ? "modeller uyuşuyor" : "modeller ayrışıyor") })) : null),
            el("td", { class: "rs-charms-val" }, ta, src), ...cells));
        }
        dataBox.replaceChildren(
          el("p", { class: "hint", text: t(`${nf.format(view.works.length)} dahil edilen eser · ${nf.format(view.fields.length)} alan · dolu ${nf.format(filled)} / ${nf.format(total)} hücre`) }),
          el("div", { class: "rs-gap-edit rs-charms-nav" }, prev, sel, next, fsel,
            el("a", { href: `/api/research/${pid}/charms.csv`, class: "button-link ghost-link small", text: t("CSV indir") })),
          el("p", { class: "hint" }, w.doi ? el("a", { href: `https://doi.org/${w.doi}`, target: "_blank", rel: "noopener", text: w.doi }) : null,
            w.has_fulltext ? null : el("span", { class: "mini-tag warn", text: t("tam metin yok") })),
          cols.length ? aiCheckNote() : null,
          el("div", { class: "table-scroll" }, el("table", { class: "rs-charms-table" },
            el("thead", {}, el("tr", {}, el("th", { text: t("Alan") }), el("th", { text: t("Geçerli değer") }), ...cols.map((m) => el("th", { text: m })))),
            el("tbody", {}, ...(rows.length ? rows : [el("tr", {}, el("td", { colspan: 2 + cols.length, class: "hint", text: t("Bu süzgeçle alan yok.") }))])))));
      };
      const load = async () => {
        try {
          view = await api(`/api/research/${pid}/charms`);
          if (!alive()) return;
          drawForm(); drawAI(); drawData();
          const r = view.task?.state === "running";
          clearTimeout(poll);
          if (r || running) { running = r; if (r) poll = setTimeout(() => alive() && load(), 3000); }
        } catch (err) { dataBox.replaceChildren(el("p", { class: "msg err", text: err.message })); }
      };
      if (s.accessible || s.state !== "pending") load();
      else dataBox.replaceChildren(el("p", { class: "hint", text: t("Önceki adımlar tamamlanınca açılır.") }));
      return {
        node,
        value: () => ({ template, fields: fields ? fields.filter((f) => (f.label || "").trim()) : null, note: note.value }),
        confirm: async () => {
          if (!view) return true;
          const empty = view.works.filter((w) => !w.filled).length;
          const n = nf.format(view.works.length), f = nf.format(view.works.reduce((a, w) => a + (w.filled || 0), 0)), c = nf.format(view.works.length * view.fields.length);
          return confirmDialog({ title: t("Veri çıkarımını tamamla"), confirmText: t("Tamamla"),
            message: empty
              ? t(`${n} eserin ${f} / ${c} hücresi dolu; ${nf.format(empty)} eserde hiç değer yok. Boş hücreler “bildirilmemiş” sayılır. Değerleri sonra da değiştirebilirsiniz.`)
              : t(`${n} eserin ${f} / ${c} hücresi dolu. Boş hücreler “bildirilmemiş” sayılır. Değerleri sonra da değiştirebilirsiniz.`) });
        },
      };
    },
  });
  // 4.4.5 ü. Yanlılık riski (PROBAST+AI / PROBAST): araç seçimi, özet tablo (trafik ışığı), eser başına değerlendirme.
  // Soru metinleri aracın resmî İngilizce metnidir (sunucudan); alan önerisi yalnızca yanıtlardan, karar kullanıcının.
  const ROB_LEVEL = { low: ["Düşük", "rob-low"], high: ["Yüksek", "rob-high"], unclear: ["Belirsiz", "rob-unclear"] };
  const ROB_ANSWER = [["Y", "Evet"], ["PY", "Muhtemelen evet"], ["PN", "Muhtemelen hayır"], ["N", "Hayır"], ["NI", "Bilgi yok"], ["NA", "Uygulanmaz"]];
  const ROB_DOMAIN = { d1: "Katılımcılar ve veri kaynakları", d2: "Yordayıcılar", d3: "Sonuç", d4: "Analiz" };
  const ROB_TYPE = { probast_ai: { dev: "Yalnızca model geliştirme", eval: "Yalnızca model değerlendirme", both: "Geliştirme ve değerlendirme" },
    probast: { dev: "Model geliştirme", val: "Model doğrulama", both: "Geliştirme ve doğrulama" } };
  const ROB_PART = { dev: "Model geliştirme: kalite kaygısı", eval: "Model değerlendirme: yanlılık riski", rob: "Yanlılık riski ve uygulanabilirlik" };
  const ROB_EVAL = [["apparent", "Görünür performans (aynı veri)"], ["internal", "İç doğrulama"], ["external", "Dış doğrulama"]];
  const robChip = (lv, short = false) => lv ? el("span", { class: `rob-chip ${ROB_LEVEL[lv][1]}`, title: t(ROB_LEVEL[lv][0]), text: short ? t(ROB_LEVEL[lv][0]).slice(0, 1) : t(ROB_LEVEL[lv][0]) })
    : el("span", { class: "rob-chip rob-none", title: t("Değerlendirilmedi"), text: "—" });
  Object.assign(FORMS, {
    rob(s) {
      const d = s.data || {};
      let tool = d.tool || "probast_ai", view = null, workIdx = 0, cur = null, timer = null;
      const note = textArea("rsRobNote", d.note, 2, { maxlength: 1000 });
      const toolBox = el("div", { class: "rs-gap-edit" });
      const sumBox = el("div", { class: "rs-rob-sum" }, bookLoader(t("Değerlendirmeler yükleniyor…")));
      const editBox = el("div", { class: "rs-rob-edit" });
      const aiBox = el("div", { class: "rs-rob-ai" });
      let aiView = null, aiPoll = null;
      const node = el("div", { class: "wiz-form" }, toolBox, aiBox, sumBox, editBox,
        field("Not (isteğe bağlı)", note, "Değerlendirmeyle ilgili açıklama (ör. kaç değerlendirici, anlaşmazlıkların nasıl çözüldüğü)."));
      const alive = () => node.isConnected;
      // değerlendirme düzenlemeleri adım formunu "kaydedilmemiş" saymasın (her eser ayrı kaydedilir)
      for (const b of [sumBox, editBox, toolBox, aiBox]) { b.addEventListener("input", (e) => e.stopPropagation()); b.addEventListener("change", (e) => e.stopPropagation()); }

      const drawTool = () => {
        const sel = el("select", { id: "rsRobTool", "aria-label": t("Değerlendirme aracı"), disabled: !s.accessible },
          ...view.tools.map((x) => el("option", { value: x.key, text: x.label, selected: x.key === tool })));
        sel.addEventListener("change", async () => {
          if (!(await confirmDialog({ title: t("Değerlendirme aracını değiştir"), confirmText: t("Değiştir"),
            message: t("Her aracın değerlendirmeleri ayrı saklanır: bu araçla yaptığınız değerlendirmeler silinmez, araca geri dönünce yeniden görünür. Tabloda ve makale yazımında yalnızca seçili aracın değerlendirmeleri kullanılır.") }))) { sel.value = tool; return; }
          try { const r = await api(`/api/research/${pid}/steps/rob`, { data: { tool: sel.value, note: note.value }, complete: false }, "PUT"); render(r); }
          catch (err) { toast("err", err.message); sel.value = tool; }
        });
        toolBox.replaceChildren(el("label", { for: "rsRobTool", text: t("Değerlendirme aracı") }), sel,
          el("span", { class: "hint", text: tool === "probast_ai" ? t("PROBAST+AI (2025) PROBAST'ın (2019) yerine geçer; regresyon ve yapay zekâ modelleri için.") : t("PROBAST (2019): yalnızca karşılaştırma ya da önceki derlemelerle uyum için.") }));
      };

      // 4.4.21 sinyal sorularına yapay zekâ önerisi: öneri ayrı saklanır, kullanıcı uygular
      const ansLabel = (v) => t((ROB_ANSWER.find(([k]) => k === v) || [v, v])[1]);
      const suggOf = (w) => aiView?.suggestions?.[String(w.work_id)] || null;
      const aiStart = async (body) => {
        try { const r = await api(`/api/research/${pid}/rob/ai`, body); toast("ok", t(`Öneri başladı (${nf.format(r.works || 0)} eser).`)); loadAi(); }
        catch (err) { toast("err", err.message); }
      };
      const aiApply = async (work_ids, ask) => {
        if (ask && !(await confirmDialog({ title: t("Önerileri uygula"), confirmText: t("Uygula"),
          message: t("Yapay zekânın önerileri, önerisi olan bütün eserlerin (birden çok model değerlendirilen eserde her modelin) boş yanıtlarına ve boş çalışma türüne yazılacak; verdiğiniz yanıtlara dokunulmaz. Alan yargılarını yine siz verirsiniz.") }))) return;
        try { const r = await api(`/api/research/${pid}/rob/ai/apply`, { work_ids }); toast("ok", t(`${nf.format(r.changed)} yanıt ${nf.format(r.works)} eserde öneriyle dolduruldu; kontrol edin.`)); load(); }
        catch (err) { toast("err", err.message); }
      };
      const drawAi = () => {
        if (!aiView || !view) return;
        const p = aiView.provider, tk = aiView.task, running = tk?.state === "running";
        const studies = [...new Map(view.works.map((w) => [w.work_id, w])).values()];   // öneri çalışma başına
        const have = studies.filter((w) => suggOf(w)).length, missing = studies.length - have;
        const go = el("button", { type: "button", class: "secondary", text: t(`Önerisi olmayan eserler için öneri al (${nf.format(missing)})`), disabled: !s.accessible || running || !missing || !p?.model });
        go.addEventListener("click", () => aiStart({}));
        const ap = el("button", { type: "button", class: "secondary", text: t("Önerileri bütün eserlerin boş yanıtlarına uygula"), disabled: !s.accessible || running || !have });
        ap.addEventListener("click", () => aiApply(null, true));
        const est = p?.model && missing ? Math.ceil(missing * (p.per_s || 120) / 60) : 0;
        fill(aiBox, el("details", { class: "rs-wr-sec", open: running || !!have },
          el("summary", { text: t(`Yapay zekâ önerisi · ${nf.format(have)} / ${nf.format(studies.length)} eser`) }),
          el("p", { class: "field-help", text: t("Yapay zekâ her eserin başlığını, özetini ve tam metnin sorulara en yakın parçalarını okuyup sinyal sorularını yanıtlar ve çalışma türünü önerir; her yanıt çalışmadan birebir alıntı ve gerekçeyle gelir. Alıntısı tam metinde bulunamayan yanıt “Bilgi yok”a düşer. Öneriler değerlendirmeye kendiliğinden yazılmaz: soru başına “Uygula” ile ya da boş yanıtlara toplu uygularsınız. Alan yargılarını yine siz verirsiniz.") }),
          p ? el("p", { class: "hint", text: est ? t(`Model: ${p.name} · ${p.model || "seçilmemiş"} · tahmini süre ~${nf.format(est)} dk`) : t(`Model: ${p.name} · ${p.model || "seçilmemiş"}`) })
            : el("p", { class: "msg warn", text: t("Admin > Ayarlar > Yapay zekâ > Görev yönlendirme'de “Yanlılık riskinde sinyal sorularına öneri” için sağlayıcı ve model seçin.") }),
          el("div", { class: "rs-prep-run" }, go, ap),
          tk ? el("p", { class: "hint", role: "status", text: running ? t(`Öneriliyor: ${nf.format(tk.done || 0)} / ${nf.format(tk.total || 0)} eser`) : (tk.result?.summary || tk.error || "") }) : null,
          have ? aiCheckNote("Yapay zekânın yanıtları hatalı ya da eksik olabilir: her öneriyi alıntısı ve çalışmanın kendisiyle karşılaştırıp uygulayın.") : null));
      };
      const loadAi = async () => {
        clearTimeout(aiPoll);
        try {
          const was = aiView?.task?.state === "running";
          aiView = await api(`/api/research/${pid}/rob/ai`);
          if (!alive()) return;
          drawAi();
          if (aiView.task?.state === "running") aiPoll = setTimeout(loadAi, 5000);
          else if (was) drawEditor();
        } catch (err) { fill(aiBox, el("p", { class: "msg err", text: err.message })); }
      };
      const partsOf = (a) => view.definition.parts.filter((p) => a?.type && p.for.includes(a.type));
      // 4.4.24 değerlendirme birimi: eser × model (çalışma birden çok model raporluyorsa her model ayrı)
      const unitName = (w) => `${w.first_author || "—"} ${w.year || ""}`.trim() + (w.models > 1 ? ` · ${w.assessment?.model || t(`model ${w.m + 1}`)}` : "");
      const recount = () => {
        view.complete = view.works.filter((x) => x.summary.complete).length;
        const by = new Map();
        for (const x of view.works) by.set(x.work_id, (by.get(x.work_id) ?? true) && x.summary.complete);
        view.studies = by.size; view.studies_complete = [...by.values()].filter(Boolean).length;
      };
      const drawSummary = () => {
        if (!view.works.length) { sumBox.replaceChildren(el("p", { class: "msg info", text: t("s. Tam metin taramasında dahil edilen eser yok.") })); return; }
        const doms = ["d1", "d2", "d3", "d4"];
        const rows = [];
        view.works.forEach((w, i) => {
          const ps = partsOf(w.assessment);
          const name = el("button", { type: "button", class: "link small", text: unitName(w), title: w.title || "" });
          name.addEventListener("click", () => { workIdx = i; drawEditor(); editBox.scrollIntoView({ block: "start", behavior: "smooth" }); });
          const st = w.summary.complete ? null : el("span", { class: "mini-tag warn", text: w.assessment ? t("eksik") : t("değerlendirilmedi") });
          if (!ps.length) { rows.push(el("tr", { class: i === workIdx ? "sel" : null }, el("td", {}, name, " ", st), el("td", { colspan: 11, class: "hint", text: t("Çalışma türü seçilmedi") }))); return; }
          ps.forEach((p, j) => {
            const x = w.summary.parts[p.key] || { domains: {} };
            rows.push(el("tr", { class: i === workIdx ? "sel" : null }, el("td", {}, j ? null : name, j ? null : " ", j ? null : st),
              el("td", { class: "hint", text: t(ROB_PART[p.key]) }),
              ...doms.map((dk) => el("td", {}, robChip(x.domains[dk]?.rob, true))), el("td", { class: "rob-overall" }, robChip(x.rob)),
              ...doms.slice(0, 3).map((dk) => el("td", {}, robChip(x.domains[dk]?.app, true))), el("td", { class: "rob-overall" }, robChip(x.app))));
          });
        });
        const head = el("tr", {}, el("th", { text: t("Çalışma") }), el("th", { text: t("Bölüm") }),
          ...doms.map((dk, i) => el("th", { title: t(ROB_DOMAIN[dk]), text: String(i + 1) })), el("th", { text: t("Genel") }),
          ...doms.slice(0, 3).map((dk, i) => el("th", { title: t(`Uygulanabilirlik: ${ROB_DOMAIN[dk]}`), text: t(`U${i + 1}`) })), el("th", { text: t("Genel uygulanabilirlik") }));
        sumBox.replaceChildren(
          el("p", { class: "hint", text: view.works.length > view.studies
            ? t(`${nf.format(view.studies)} dahil edilen eser, ${nf.format(view.works.length)} model · bütün modelleri değerlendirilen ${nf.format(view.studies_complete)} eser`)
            : t(`${nf.format(view.works.length)} dahil edilen eser · değerlendirmesi tamamlanan ${nf.format(view.complete)}`) }),
          el("div", { class: "rs-gap-edit" }, el("span", { class: "hint", text: t("1 Katılımcılar ve veri kaynakları · 2 Yordayıcılar · 3 Sonuç · 4 Analiz · U1–U3 uygulanabilirlik") }),
            el("a", { href: `/api/research/${pid}/rob.csv`, class: "button-link ghost-link small", text: t("CSV indir") })),
          el("div", { class: "table-scroll" }, el("table", { class: "rs-rob-table" }, el("thead", {}, head), el("tbody", {}, ...rows))));
      };

      const save = () => {
        clearTimeout(timer);
        timer = setTimeout(async () => {
          const w = view.works[workIdx], data = JSON.parse(JSON.stringify(cur));
          // gerekçesi yazılmamış genel yargı değişikliği gönderilmez (gerekçe yazılınca kaydedilir)
          for (const [k, o] of Object.entries(data.override || {})) if (!o.level || !(o.reason || "").trim()) delete data.override[k];
          try {
            const r = await api(`/api/research/${pid}/rob/${w.work_id}?m=${w.m}`, { data }, "PUT");
            if (!alive()) return;
            const removed = !r.assessment && w.assessment;   // boşaltılan model silindi: sıralar kaydı
            w.assessment = r.assessment; w.summary = r.summary;
            for (const x of view.works) if (x.work_id === w.work_id) x.models = r.models;
            if (removed && r.models) { load(); return; }
            recount(); drawSummary(); drawStatus();
          } catch (err) { toast("err", err.message); }
        }, 350);
      };
      let statusBox = null, partBoxes = {};
      const drawStatus = () => {
        const w = view.works[workIdx], sm = w.summary;
        if (statusBox) statusBox.replaceChildren(sm.complete ? el("span", { class: "mini-tag ok", text: t("değerlendirme tamamlandı") })
          : el("span", { class: "mini-tag warn", text: sm.type ? t(`${nf.format(sm.missing)} yargı eksik`) : t("çalışma türünü seçin") }),
          sm.questions ? el("span", { class: "hint", text: ` ${t(`${nf.format(sm.answered)} / ${nf.format(sm.questions)} sinyal sorusu yanıtlandı`)}` }) : null);
        for (const [pk, box] of Object.entries(partBoxes)) {
          const x = sm.parts[pk]; if (!x) continue;
          for (const dk of Object.keys(x.domains)) {
            const sg = box.querySelector(`[data-suggest="${dk}"]`);
            if (sg) sg.replaceChildren(x.domains[dk].suggest ? el("span", {}, t("Yanıtlara göre öneri: "), robChip(x.domains[dk].suggest)) : el("span", { text: t("Öneri için sinyal sorularını yanıtlayın.") }));
          }
          const ov = box.querySelector("[data-overall]");
          if (ov) ov.replaceChildren(el("span", { text: t("Hesaplanan genel yargı: ") }), robChip(x.computed_rob), el("span", { text: ` · ${t("genel uygulanabilirlik: ")}` }), robChip(x.computed_app));
        }
      };
      const levelSelect = (value, label, onChange) => {
        const x = el("select", { "aria-label": label, disabled: !s.accessible }, el("option", { value: "", text: t("— seçin —") }),
          ...Object.entries(ROB_LEVEL).map(([k, [l]]) => el("option", { value: k, text: t(l), selected: value === k })));
        x.addEventListener("change", () => onChange(x.value || null));
        return x;
      };
      const drawEditor = () => {
        if (!view.works.length) { editBox.replaceChildren(); return; }
        workIdx = Math.min(workIdx, view.works.length - 1);
        const w = view.works[workIdx];
        cur = JSON.parse(JSON.stringify(w.assessment || {}));
        for (const k of ["answers", "notes", "judge", "override"]) cur[k] ||= {};
        cur.eval_kinds ||= [];
        const sel = el("select", { "aria-label": t("Eser"), class: "rs-charms-work" }, ...view.works.map((x, i) => el("option", { value: i, selected: i === workIdx,
          text: `${unitName(x)} · ${(x.title || "").slice(0, 70)}${x.summary.complete ? " ✓" : ""}` })));
        sel.addEventListener("change", () => { workIdx = Number(sel.value); drawEditor(); drawSummary(); });
        const prev = el("button", { type: "button", class: "secondary small", text: "←", "aria-label": t("Önceki eser"), disabled: workIdx === 0 });
        const next = el("button", { type: "button", class: "secondary small", text: "→", "aria-label": t("Sonraki eser"), disabled: workIdx >= view.works.length - 1 });
        prev.addEventListener("click", () => { workIdx -= 1; drawEditor(); drawSummary(); });
        next.addEventListener("click", () => { workIdx += 1; drawEditor(); drawSummary(); });
        statusBox = el("p", {});
        const types = ROB_TYPE[view.tool] || {};
        const type = el("select", { id: "rsRobType", disabled: !s.accessible }, el("option", { value: "", text: t("— seçin —") }),
          ...view.definition.types.map((x) => el("option", { value: x.key, text: t(types[x.key] || x.label), selected: cur.type === x.key })));
        type.addEventListener("change", () => { cur.type = type.value || null; save(); drawParts(); });
        const model = el("input", { id: "rsRobModel", value: cur.model || "", maxlength: 200, disabled: !s.accessible,
          placeholder: t("ör. lojistik regresyon modeli (çalışma birden çok model raporluyorsa)") });
        model.addEventListener("change", () => { cur.model = model.value.trim(); save(); });
        const partsBox = el("div", {});
        // 4.4.24 aynı çalışmanın başka modeli: boş birim eklenir, ilk kayıtta sunucuda oluşur
        const addModel = el("button", { type: "button", class: "secondary small", text: t("Bu çalışmaya model ekle"),
          disabled: !s.accessible || !w.models || w.models >= view.models_max || view.works.some((x) => x.work_id === w.work_id && !x.assessment),
          title: t("Çalışma birden çok model raporluyorsa her modeli ayrı değerlendirin (PROBAST model başınadır).") });
        addModel.addEventListener("click", () => {
          const last = view.works.map((x) => x.work_id).lastIndexOf(w.work_id);
          view.works.splice(last + 1, 0, { ...w, m: w.models, assessment: null, updated_at: null,
            summary: { type: null, parts: {}, missing: 0, answered: 0, questions: 0, complete: false } });
          workIdx = last + 1; recount(); drawSummary(); drawEditor();
        });
        const delModel = w.models > 1 || (w.models && !w.assessment) ? el("button", { type: "button", class: "danger-outline small", text: t("Bu modeli sil"), disabled: !s.accessible }) : null;
        delModel?.addEventListener("click", async () => {
          if (w.assessment && !(await confirmDialog({ title: t("Modeli sil"), danger: true, confirmText: t("Evet, sil"),
            message: t(`“${unitName(w)}” değerlendirmesi silinecek; çalışmanın diğer modelleri kalır.`) }))) return;
          if (!w.assessment) { view.works.splice(workIdx, 1); workIdx = Math.max(0, workIdx - 1); recount(); drawSummary(); drawEditor(); return; }
          try { await api(`/api/research/${pid}/rob/${w.work_id}?m=${w.m}`, { data: {} }, "PUT"); workIdx = Math.max(0, workIdx - 1); load(); }
          catch (err) { toast("err", err.message); }
        });
        const sgw = suggOf(w);
        const typeSugg = sgw?.data?.study_type ? el("span", { class: "hint" }, t(`YZ önerisi: ${t(types[sgw.data.study_type] || sgw.data.study_type)}`), " ",
          (() => { const b = el("button", { type: "button", class: "link small", text: t("Uygula"), hidden: cur.type === sgw.data.study_type, disabled: !s.accessible });
            b.addEventListener("click", () => { cur.type = sgw.data.study_type; if (!cur.eval_kinds.length) cur.eval_kinds = [...(sgw.data.eval_kinds || [])]; type.value = cur.type; b.hidden = true; save(); drawParts(); }); return b; })()) : null;
        const oneAi = el("button", { type: "button", class: "secondary small", text: sgw ? t("Bu eser için yeniden öner") : t("Bu eser için öneri al"), disabled: !s.accessible || aiView?.task?.state === "running" || !aiView?.provider?.model });
        oneAi.addEventListener("click", () => aiStart({ work_ids: [w.work_id], overwrite: true }));
        const oneApply = sgw ? el("button", { type: "button", class: "secondary small", text: t("Bu eserin önerilerini boş yanıtlara uygula"), disabled: !s.accessible }) : null;
        oneApply?.addEventListener("click", () => {   // boş yanıtlar ve boş tür (verilen yanıtlara dokunulmaz)
          let n = 0;
          if (!cur.type && sgw.data.study_type) { cur.type = sgw.data.study_type; if (!cur.eval_kinds.length) cur.eval_kinds = [...(sgw.data.eval_kinds || [])]; type.value = cur.type; n += 1; }
          for (const [k, x] of Object.entries(sgw.data.answers || {})) if (!cur.answers[k]) { cur.answers[k] = x.answer; n += 1; }
          if (!n) { toast("warn", t("Önerisi olan boş yanıt yok.")); return; }
          save(); drawParts(); toast("ok", t(`${nf.format(n)} yanıt öneriyle dolduruldu; kontrol edin.`));
        });
        const drawParts = () => {
          partBoxes = {};
          const ps = partsOf(cur);
          const evalBox = view.tool === "probast_ai" && ps.some((p) => p.key === "eval")
            ? el("fieldset", { class: "rs-rob-kinds" }, el("legend", { text: t("Performans değerlendirmesinin türü") }), ...ROB_EVAL.map(([k, l]) => {
              const c = el("input", { type: "checkbox", checked: cur.eval_kinds.includes(k), disabled: !s.accessible });
              c.addEventListener("change", () => { cur.eval_kinds = c.checked ? [...cur.eval_kinds, k] : cur.eval_kinds.filter((x) => x !== k); save(); });
              return el("label", { class: "check" }, c, " ", t(l));
            })) : null;
          const answers = view.tool === "probast_ai" ? ROB_ANSWER : ROB_ANSWER.filter(([k]) => k !== "NA");
          const boxes = ps.map((p) => {
            const doms = p.domains.map((dm) => {
              const dk = `${p.key}.${dm.key}`;
              const qs = dm.questions.filter((q) => !(q.dev_only && cur.type === "val"));
              const rows = qs.map((q) => {
                const k = `${p.key}.${q.id}`;
                const a = el("select", { "aria-label": `${q.id} ${q.text}`, disabled: !s.accessible }, el("option", { value: "", text: "—" }),
                  ...answers.map(([v, l]) => el("option", { value: v, text: t(l), selected: cur.answers[k] === v })));
                a.addEventListener("change", () => { if (a.value) cur.answers[k] = a.value; else delete cur.answers[k]; save(); });
                const sg = suggOf(w)?.data?.answers?.[k];
                let aiCell = null;
                if (sg) {
                  const use = el("button", { type: "button", class: "link small", text: t("Uygula"), hidden: cur.answers[k] === sg.answer, disabled: !s.accessible });
                  use.addEventListener("click", () => { cur.answers[k] = sg.answer; a.value = sg.answer; use.hidden = true; save(); });
                  aiCell = el("div", { class: "rob-ai-sugg" },
                    el("span", { class: "mini-tag", title: sg.reason || "", text: t(`YZ: ${ansLabel(sg.answer)}`) }), " ", use,
                    sg.raw ? el("div", { class: "hint", text: t(`Alıntı doğrulanamadı (model “${ansLabel(sg.raw)}” demişti).`) }) : null,
                    sg.quote && sg.quote_ok ? el("div", { class: "hint rob-ai-quote", text: `“${sg.quote}”` }) : null,
                    sg.reason ? el("div", { class: "hint", text: sg.reason }) : null);
                }
                return el("tr", {}, el("td", { class: "rob-qid", text: q.id }), el("td", { class: "rob-q" }, q.text, aiCell), el("td", {}, a));
              });
              const nt = textArea(null, cur.notes[dk] || "", 2, { maxlength: 2000, "aria-label": t(`Gerekçe: ${ROB_DOMAIN[dm.key]}`), disabled: !s.accessible,
                placeholder: t("Gerekçe ve destekleyen bilgi (çalışmadan alıntı, sayfa)") });
              nt.addEventListener("change", () => { const v = nt.value.trim(); if (v) cur.notes[dk] = v; else delete cur.notes[dk]; save(); });
              const set = (key) => (v) => { if (v) cur.judge[key] = v; else delete cur.judge[key]; save(); };
              return el("div", { class: "rs-rob-domain" },
                el("h5", { text: `${dm.key.slice(1)}. ${t(ROB_DOMAIN[dm.key])}` }),
                el("div", { class: "table-scroll" }, el("table", { class: "rs-rob-q" }, el("tbody", {}, ...rows))),
                el("div", { class: "rs-rob-judge" }, el("span", { class: "rob-jlabel", text: dm.judge }), levelSelect(cur.judge[dk], dm.judge, set(dk)),
                  el("span", { class: "hint", "data-suggest": dm.key })),
                dm.app ? el("div", { class: "rs-rob-judge" }, el("span", { class: "rob-jlabel", text: `${t("Uygulanabilirlik")}: ${dm.app}` }), levelSelect(cur.judge[`${dk}.app`], t("Uygulanabilirlik"), set(`${dk}.app`))) : null,
                nt);
            });
            const ovs = ["rob", "app"].map((kind) => {
              const key = `${p.key}.${kind}`, o = cur.override[key] || {};
              const lv = el("select", { "aria-label": t(kind === "rob" ? "Genel yargıyı değiştir" : "Genel uygulanabilirliği değiştir"), disabled: !s.accessible },
                el("option", { value: "", text: t("Hesaplananı kullan") }), ...Object.entries(ROB_LEVEL).map(([k, [l]]) => el("option", { value: k, text: t(l), selected: o.level === k })));
              const rs = el("input", { value: o.reason || "", maxlength: 2000, disabled: !s.accessible, placeholder: t("Gerekçe (zorunlu)"), "aria-label": t("Gerekçe") });
              const upd = () => { if (lv.value) cur.override[key] = { level: lv.value, reason: rs.value.trim() }; else delete cur.override[key]; rs.hidden = !lv.value; save(); };
              lv.addEventListener("change", upd); rs.addEventListener("change", upd); rs.hidden = !lv.value;
              return el("div", { class: "rs-rob-judge" }, el("span", { class: "rob-jlabel", text: t(kind === "rob" ? "Genel yargıyı elle değiştir" : "Genel uygulanabilirliği elle değiştir") }), lv, rs);
            });
            const box = el("div", { class: "rs-rob-part" }, el("h4", { class: "wiz-sub", text: t(ROB_PART[p.key]) }), ...doms,
              el("p", { class: "rs-rob-overall", "data-overall": "1" }),
              el("p", { class: "hint", text: t("Genel yargı: bütün alanlar düşükse düşük, bir alan yüksekse yüksek, kalanında belirsiz. PROBAST yeniden sınıflandırmaya izin verir (ör. dış doğrulaması olmayan ama büyük veriyle geliştirilip iç doğrulaması yapılmış model, diğer alanlar düşükse düşük sayılabilir); bunun için gerekçe yazın.") }),
              ...ovs);
            partBoxes[p.key] = box;
            return box;
          });
          const fillBtn = ps.length ? el("button", { type: "button", class: "secondary small", text: t("Önerileri boş yargılara uygula"), disabled: !s.accessible }) : null;
          fillBtn?.addEventListener("click", () => {
            const sm = w.summary; let n = 0;
            for (const p of ps) for (const [dk, x] of Object.entries(sm.parts[p.key]?.domains || {})) if (x.suggest && !cur.judge[`${p.key}.${dk}`]) { cur.judge[`${p.key}.${dk}`] = x.suggest; n += 1; }
            if (!n) { toast("warn", t("Önerisi olan boş yargı yok.")); return; }
            save(); drawParts(); toast("ok", t(`${nf.format(n)} alan yargısı öneriyle dolduruldu; kontrol edin.`));
          });
          partsBox.replaceChildren(...[evalBox, ps.length ? el("p", { class: "hint" }, t("Öneri kuraldır, karar değildir: “hayır” ya da “muhtemelen hayır” yanıtı varsa yüksek, “bilgi yok” ya da yanıtsız soru varsa belirsiz, hepsi “evet” ise düşük önerilir. PROBAST'a göre “hayır” yanıtı alanı kendiliğinden yüksek yapmaz; yargı sizindir."), " ", fillBtn) : null, ...boxes].filter(Boolean));
          drawStatus();
        };
        editBox.replaceChildren(
          el("h4", { class: "wiz-sub", text: w.models > 1 ? t(`Eserin değerlendirmesi · model ${w.m + 1} / ${w.models}`) : t("Eserin değerlendirmesi") }),
          el("div", { class: "rs-gap-edit rs-charms-nav" }, prev, sel, next),
          el("div", { class: "rs-gap-edit" }, addModel, delModel),
          el("p", { class: "hint" }, w.doi ? el("a", { href: `https://doi.org/${w.doi}`, target: "_blank", rel: "noopener", text: w.doi }) : null,
            w.has_fulltext ? null : el("span", { class: "mini-tag warn", text: t("tam metin yok") })),
          statusBox,
          el("div", { class: "rs-gap-edit" }, oneAi, oneApply, sgw ? el("span", { class: "hint", text: t(`Öneri: ${sgw.model || "?"}`) }) : null),
          typeSugg,
          field("Çalışma türü", type, view.tool === "probast_ai" ? "Geliştirme çalışmasında kalite, değerlendirme (doğrulama) çalışmasında yanlılık riski sorulur; ikisini de yapan çalışmada iki bölüm de doldurulur." : "Doğrulama çalışmasında yalnızca geliştirmeye ait sorular (4.5, 4.8, 4.9) sorulmaz."),
          field("Değerlendirilen model", model, "Çalışma birden çok model raporluyorsa her modeli ayrı değerlendirin (“Bu çalışmaya model ekle”) ve modelin adını yazın."),
          partsBox);
        drawParts();
      };
      const load = async () => {
        try {
          view = await api(`/api/research/${pid}/rob`);
          if (!alive()) return;
          tool = view.tool;
          drawTool(); drawSummary(); await loadAi(); drawEditor();
        } catch (err) { sumBox.replaceChildren(el("p", { class: "msg err", text: err.message })); }
      };
      if (s.accessible || s.state !== "pending") load();
      else sumBox.replaceChildren(el("p", { class: "hint", text: t("Önceki adımlar tamamlanınca açılır.") }));
      return {
        node,
        value: () => ({ tool, note: note.value }),
        confirm: async () => {
          if (!view) return true;
          return confirmDialog({ title: t("Yanlılık riski değerlendirmesini tamamla"), confirmText: t("Tamamla"),
            message: t(`${nf.format(view.studies)} eserin hepsi ${view.definition.label} ile değerlendirildi. Değerlendirmeleri sonra da değiştirebilirsiniz; değişince makale yazımındaki yanlılık riski bölümlerini yeniden yazdırın.`) });
        },
      };
    },
  });
  // 4.4.2 v. Referans havuzu: dahil edilen çalışmalar + eklenen kaynaklar (rol, not), aday listeleri, dışa aktarma
  // replaceChildren boşları ("null") ayıklamaz: koşullu öğeler için
  const fill = (box, ...xs) => box.replaceChildren(...xs.filter((x) => x != null && x !== false));
  const REF_ROLE = { included: "Dahil edilen çalışma", base: "Base makale", background: "Giriş / arka plan", methods: "Yöntem", discussion: "Tartışma", other: "Diğer" };
  const REF_SOURCES = [["reviews", "Konuyla ilgili derlemeler (tam metin taramasında ayrılanlar)"], ["research", "Araştırmanın eserleri"], ["library", "Kütüphane"]];
  Object.assign(FORMS, {
    refpool(s) {
      const d = s.data || {};
      let view = null, role = "", source = "research", q = "";
      const note = textArea("rsRefNote", d.note, 2, { maxlength: 1000 });
      const poolBox = el("div", { class: "rs-ref-pool" }, bookLoader(t("Referans havuzu yükleniyor…")));
      const addBox = el("details", { class: "rs-new rs-ref-add" });
      const outBox = el("div", { class: "rs-ref-out" });
      const node = el("div", { class: "wiz-form" }, poolBox, addBox, outBox,
        field("Not (isteğe bağlı)", note, "Referans havuzuyla ilgili açıklama (ör. elle eklenecek kaynaklar)."));
      [poolBox, addBox, outBox].forEach((b) => { b.addEventListener("input", (e) => e.stopPropagation()); b.addEventListener("change", (e) => e.stopPropagation()); });
      const ro = !s.accessible;
      const cite = (x) => [x.first_author, x.year].filter(Boolean).join(" ") || "—";
      const line = (x, extra = []) => el("li", { class: "rs-ref-item" },
        el("div", { class: "rs-ref-main" }, el("strong", { text: cite(x) }), " ", el("span", { text: x.title || "—" }),
          el("div", { class: "hint" }, [x.container, x.doi ? `doi:${x.doi}` : null, x.citation_key ? `@${x.citation_key}` : null].filter(Boolean).join(" · "))),
        ...extra);
      const drawPool = () => {
        const c = view.counts;
        const roles = Object.entries(view.roles);
        const rsel = el("select", { "aria-label": t("Rol") }, el("option", { value: "", text: t(`Bütün kaynaklar (${nf.format(c.total)})`) }),
          ...roles.filter(([k]) => c.roles[k]).map(([k, l]) => el("option", { value: k, text: t(`${l} (${nf.format(c.roles[k])})`), selected: k === role })));
        rsel.addEventListener("change", () => { role = rsel.value; drawPool(); });
        const items = [];
        if (!role || role === "included") items.push(...view.included.map((x) => line(x, [el("span", { class: "mini-tag ok", text: t("Dahil edilen çalışma") })])));
        for (const x of view.refs.filter((x) => !role || x.role === role)) {
          const rs = el("select", { "aria-label": t("Rol"), disabled: ro }, ...roles.filter(([k]) => k !== "included").map(([k, l]) => el("option", { value: k, text: t(l), selected: k === x.role })));
          rs.addEventListener("change", async () => {
            try { await api(`/api/research/${pid}/refpool/${x.work_id}`, { role: rs.value }, "PUT"); x.role = rs.value; view.counts = recount(); drawPool(); }
            catch (err) { toast("err", err.message); }
          });
          const nt = el("input", { value: x.note || "", placeholder: t("Not"), "aria-label": t("Not"), maxlength: 1000, disabled: ro, class: "rs-ref-note" });
          nt.addEventListener("change", async () => {
            try { await api(`/api/research/${pid}/refpool/${x.work_id}`, { note: nt.value }, "PUT"); x.note = nt.value; }
            catch (err) { toast("err", err.message); }
          });
          const del = el("button", { type: "button", class: "link danger-link small", text: t("Çıkar"), disabled: ro });
          del.addEventListener("click", async () => {
            try { await api(`/api/research/${pid}/refpool/${x.work_id}`, null, "DELETE"); load(); }
            catch (err) { toast("err", err.message); }
          });
          items.push(line(x, [el("div", { class: "rs-ref-edit" }, rs, nt, del)]));
        }
        fill(poolBox, 
          el("p", { class: "hint", text: t(`Havuzda ${nf.format(c.total)} kaynak: ${nf.format(c.included)} dahil edilen çalışma, ${nf.format(c.refs)} eklenen kaynak.`) }),
          el("div", { class: "rs-gap-edit" }, rsel),
          items.length ? el("ol", { class: "rs-ref-list" }, ...items) : el("p", { class: "msg info", text: t("Havuz boş: aşağıdan kaynak ekleyin.") }));
      };
      const recount = () => {
        const roles = view.included.length ? { included: view.included.length } : {};
        view.refs.forEach((x) => { roles[x.role] = (roles[x.role] || 0) + 1; });
        return { ...view.counts, roles };
      };
      const candBox = el("div", { class: "rs-ref-cands" });
      const loadCands = async () => {
        fill(candBox, bookLoader(t("Aranıyor…")));
        try {
          const r = await api(`/api/research/${pid}/refpool/candidates?source=${source}&q=${encodeURIComponent(q)}`);
          if (r.need_query) { fill(candBox, el("p", { class: "hint", text: t("Kütüphane'de aramak için başlıktan, yazardan en az 3 karakter ya da DOI yazın.") })); return; }
          if (!r.items.length) { fill(candBox, el("p", { class: "hint", text: t("Eklenecek eser bulunamadı.") })); return; }
          const checks = new Map();
          const rsel = el("select", { "aria-label": t("Rol") }, ...Object.entries(view.roles).filter(([k]) => k !== "included").map(([k, l]) => el("option", { value: k, text: t(l) })));
          const addBtn = el("button", { type: "button", class: "small", text: t("Seçilenleri ekle"), disabled: true });
          const upd = () => { const n = [...checks.values()].filter((c) => c.checked).length; addBtn.disabled = !n || ro; addBtn.textContent = n ? t(`Seçilenleri ekle (${nf.format(n)})`) : t("Seçilenleri ekle"); };
          addBtn.addEventListener("click", async () => {
            const ids = [...checks].filter(([, c]) => c.checked).map(([id]) => id);
            addBtn.disabled = true;
            try { const res = await api(`/api/research/${pid}/refpool`, { record_ids: ids, role: rsel.value, origin: source }); toast("ok", t(`${nf.format(res.added)} kaynak eklendi.`)); await load(); loadCands(); }
            catch (err) { toast("err", err.message); upd(); }
          });
          const list = r.items.map((x) => {
            const c = el("input", { type: "checkbox", "aria-label": x.title || "", disabled: ro });
            c.addEventListener("change", upd); checks.set(x.record_id, c);
            return line(x, [el("label", { class: "rs-ref-check" }, c, x.sim != null ? el("span", { class: "hint", text: t(`benzerlik %${Math.round(x.sim * 100)}`) }) : null)]);
          });
          fill(candBox, el("div", { class: "rs-gap-edit" }, rsel, addBtn),
            el("ol", { class: "rs-ref-list" }, ...list),
            r.more ? el("p", { class: "hint", text: t("İlk 50 eser gösteriliyor; aramayı daraltın.") }) : null);
        } catch (err) { fill(candBox, el("p", { class: "msg err", text: err.message })); }
      };
      const drawAdd = () => {
        const src = el("select", { "aria-label": t("Kaynak") }, ...REF_SOURCES.map(([k, l]) => el("option", { value: k, text: t(l), selected: k === source })));
        const qi = el("input", { type: "search", value: q, placeholder: t("Başlık, yazar ya da DOI"), "aria-label": t("Ara"), maxlength: 200 });
        const go = el("button", { type: "button", class: "secondary small", text: t("Ara") });
        src.addEventListener("change", () => { source = src.value; loadCands(); });
        go.addEventListener("click", () => { q = qi.value.trim(); loadCands(); });
        qi.addEventListener("keydown", (e) => { if (e.key === "Enter") { e.preventDefault(); q = qi.value.trim(); loadCands(); } });
        fill(addBox, el("summary", { text: t("Kaynak ekle") }),
          el("p", { class: "hint", text: t(view.has_similarity ? "Araştırmanın eserleri, arama yazmazsanız n. adımındaki konu benzerliğine göre sıralanır." : "Araştırmanın eserlerinde başlığa göre arayabilirsiniz.") }),
          el("div", { class: "rs-gap-edit" }, src, qi, go), candBox);
        addBox.addEventListener("toggle", () => { if (addBox.open && !candBox.childNodes.length) loadCands(); }, { once: true });
      };
      const drawOut = () => {
        const fmt = el("select", { "aria-label": t("Biçim") }, ...Object.entries(view.formats).map(([k, l]) => el("option", { value: k, text: l })));
        const sty = el("select", { "aria-label": t("Kaynakça biçimi") }, ...Object.entries(view.styles).map(([k, l]) => el("option", { value: k, text: t(l) })));
        const bf = el("select", { "aria-label": t("Dosya") }, ...[["rtf", "Word (RTF)"], ["html", "HTML"], ["txt", "Düz metin"]].map(([k, l]) => el("option", { value: k, text: t(l) })));
        const dl = (url) => { const a = el("a", { href: url }); document.body.append(a); a.click(); a.remove(); };
        const b1 = el("button", { type: "button", class: "secondary small", text: t("Dışa aktar"), disabled: !view.counts.total });
        b1.addEventListener("click", () => dl(`/api/research/${pid}/refpool/export?format=${fmt.value}${role ? `&role=${role}` : ""}`));
        const b2 = el("button", { type: "button", class: "secondary small", text: t("Kaynakça indir"), disabled: !view.counts.total });
        b2.addEventListener("click", () => dl(`/api/research/${pid}/refpool/bibliography?style=${sty.value}&format=${bf.value}${role ? `&role=${role}` : ""}`));
        fill(outBox, el("h4", { class: "wiz-sub", text: t("Havuzu indir") }),
          el("div", { class: "rs-gap-edit" }, fmt, b1), el("div", { class: "rs-gap-edit" }, sty, bf, b2),
          el("p", { class: "hint", text: t("Rol süzgeci seçiliyse yalnızca o roldeki kaynaklar indirilir.") }));
      };
      const load = async () => {
        try {
          view = await api(`/api/research/${pid}/refpool`);
          drawPool(); drawOut();
          if (!addBox.childNodes.length) drawAdd();
        } catch (err) { fill(poolBox, el("p", { class: "msg err", text: err.message })); }
      };
      if (s.accessible || s.state !== "pending") load();
      else fill(poolBox, el("p", { class: "hint", text: t("Önceki adımlar tamamlanınca açılır.") }));
      return { node, value: () => ({ note: note.value }) };
    },
    // 4.4.3 w. Eksik tam metinler: referans havuzunda tam metni olmayan kaynaklar; klasör / dosya ile eşleştirme,
    // yapay zekâ önerisi (onayla bağlanır), "Erişilemedi" işareti
    ref_fulltext(s) {
      const d = s.data || {};
      let view = null, poll = null, fstatus = "matched";
      const note = textArea("rsRfNote", d.note, 2, { maxlength: 1000 });
      const top = el("div", { class: "rs-ref-pool" }, bookLoader(t("Eksik tam metinler yükleniyor…")));
      const files = el("div", { class: "rs-ref-out" });
      const node = el("div", { class: "wiz-form" }, top, files,
        field("Not (isteğe bağlı)", note, "Eksik tam metinlerle ilgili açıklama."));
      [top, files].forEach((b) => { b.addEventListener("input", (e) => e.stopPropagation()); b.addEventListener("change", (e) => e.stopPropagation()); });
      const ro = !s.accessible;
      const cite = (x) => [x.first_author, x.year].filter(Boolean).join(" ") || "—";
      const pickDir = el("input", { type: "file", multiple: true, hidden: true, webkitdirectory: true });
      const pickFiles = el("input", { type: "file", multiple: true, hidden: true, accept: ".pdf,application/pdf" });
      const status = el("p", { class: "hint", hidden: true, role: "status" });
      const send = async (list) => {
        const pdfs = [...list].filter((f) => /\.pdf$/i.test(f.name) || f.type === "application/pdf");
        if (!pdfs.length) { toast("warn", t("Seçilenler arasında PDF yok.")); return; }
        const tot = { linked: 0, matched: 0, unmatched: 0, duplicate: 0, error: 0 };
        status.hidden = false;
        for (let i = 0; i < pdfs.length; i += 5) {
          status.textContent = t(`Gönderiliyor ve eşleştiriliyor: ${nf.format(i)} / ${nf.format(pdfs.length)} dosya`);
          const fd = new FormData();
          for (const f of pdfs.slice(i, i + 5)) fd.append("files", f, f.name);
          try {
            const res = await fetch(`/api/research/${pid}/reffiles/upload`, { method: "POST", body: fd });
            if (!res.ok) { let m = res.statusText; try { m = (await res.json()).detail || m; } catch {} throw new Error(m); }
            const r = await res.json();
            for (const k of Object.keys(tot)) tot[k] += r[k] || 0;
          } catch (err) { toast("err", err.message); break; }
        }
        status.textContent = t(`${nf.format(pdfs.length)} dosya: ${nf.format(tot.linked)} bağlandı, ${nf.format(tot.matched)} eşleşme önerildi, ${nf.format(tot.unmatched)} eşleşmedi, ${nf.format(tot.duplicate)} daha önce eklenmiş, ${nf.format(tot.error)} okunamadı.`);
        load();
      };
      pickDir.addEventListener("change", () => { send(pickDir.files); pickDir.value = ""; });
      pickFiles.addEventListener("change", () => { send(pickFiles.files); pickFiles.value = ""; });
      const mark = async (ids, v) => {
        try { await api(`/api/research/${pid}/reffiles/unavailable`, { work_ids: ids, unavailable: v }); load(); }
        catch (err) { toast("err", err.message); }
      };
      const draw = () => {
        const miss = view.missing, open = miss.filter((x) => !x.unavailable), f = view.folder || {}, fc = view.files || {};
        const dirBtn = el("button", { type: "button", text: t("Klasör seç…"), disabled: ro });
        const filesBtn = el("button", { type: "button", class: "secondary", text: t("Dosya seç…"), disabled: ro });
        dirBtn.addEventListener("click", () => pickDir.click());
        filesBtn.addEventListener("click", () => pickFiles.click());
        const scan = el("button", { type: "button", class: "secondary", text: t("Klasörü tara"), disabled: ro || !!view.task?.state?.startsWith?.("run") || !f.available });
        scan.addEventListener("click", async () => {
          scan.disabled = true;
          try { await api(`/api/research/${pid}/reffiles/folder`, {}); toast("ok", t("Klasör taraması başladı.")); load(); }
          catch (err) { toast("err", err.message); scan.disabled = false; }
        });
        const aiBtn = el("button", { type: "button", class: "secondary", text: t(`Eşleşmeyen ${nf.format(fc.unmatched || 0)} dosyayı yapay zekâyla eşleştir`),
          disabled: ro || !fc.unmatched || !view.provider || !open.length });
        aiBtn.addEventListener("click", async () => {
          aiBtn.disabled = true;
          try { await api(`/api/research/${pid}/reffiles/ai`, {}); toast("ok", t("Yapay zekâ eşleştirmesi başladı.")); load(); }
          catch (err) { toast("err", err.message); aiBtn.disabled = false; }
        });
        const allBtn = el("button", { type: "button", class: "link small", text: t(`Kalan ${nf.format(open.length)} kaynağı “Erişilemedi” işaretle`), disabled: ro || !open.length });
        allBtn.addEventListener("click", async () => {
          if (!(await confirmDialog({ title: t("Erişilemedi"), confirmText: t("İşaretle"),
            message: t(`Tam metni bulunamayan ${nf.format(open.length)} kaynak “Erişilemedi” işaretlenecek; makale yazımında yalnızca özetleri kullanılır.`) }))) return;
          mark(open.map((x) => x.work_id), true);
        });
        const rows = miss.map((x) => {
          const b = el("button", { type: "button", class: "link small", text: x.unavailable ? t("İşareti kaldır") : t("Erişilemedi"), disabled: ro });
          b.addEventListener("click", () => mark([x.work_id], !x.unavailable));
          return el("li", { class: "rs-ref-item" },
            el("div", { class: "rs-ref-main" }, el("strong", { text: cite(x) }), " ", el("span", { text: x.title || "—" }),
              el("div", { class: "hint" }, [t(REF_ROLE[x.role] || x.role), x.container, x.doi ? `doi:${x.doi}` : null].filter(Boolean).join(" · "))),
            el("div", { class: "rs-ref-edit" }, x.unavailable ? el("span", { class: "mini-tag warn", text: t("Erişilemedi") }) : null, b));
        });
        const tk = view.task;
        fill(top, 
          el("p", { class: "hint", text: t(`Havuzda ${nf.format(view.total)} kaynak; ${nf.format(miss.length)} kaynağın tam metni yok (${nf.format(miss.length - open.length)} “Erişilemedi”).`) }),
          el("p", { class: "field-help", text: t("Tam metnini bulduğunuz makalelerin PDF'lerini bir klasörde toplayıp seçin ya da araştırmanın tam metin klasörüne koyup tarayın: her dosya DOI, PMID / PMCID ve ilk sayfadaki başlıkla bu listedeki kaynaklarla eşleşir, kesin eşleşmeler hemen bağlanır. Eşleşmeyen dosyalar için yapay zekâdan öneri alabilirsiniz; öneriler siz onaylayınca bağlanır. Bulunamayan kaynakları “Erişilemedi” işaretleyin.") }),
          el("div", { class: "rs-prep-run" }, dirBtn, filesBtn, pickDir, pickFiles),
          f.available ? el("p", { class: "hint" }, t("Tam metin klasörü: "), el("code", { text: f.host_path }), f.exists ? t(` (${nf.format(f.pdfs || 0)} PDF)`) : t(" (klasör ilk taramada oluşturulur)"), " ", scan) : null,
          status,
          tk ? el("p", { class: "hint", role: "status", text: tk.state === "running" ? t(`${tk.stage || "Çalışıyor"}: ${nf.format(tk.done || 0)} / ${nf.format(tk.total || 0)}`) : (tk.result?.summary || "") }) : null,
          el("div", { class: "rs-prep-run" }, aiBtn, allBtn),
          view.provider ? null : el("p", { class: "hint", text: t("Yapay zekâ eşleştirmesi için Admin > Ayarlar > Yapay zekâ > Görev yönlendirme'de sağlayıcı ve model seçin.") }),
          miss.length ? el("ol", { class: "rs-ref-list" }, ...rows) : el("p", { class: "msg ok", text: t("Havuzdaki bütün kaynakların tam metni var.") }));
        drawFiles();
        clearTimeout(poll);
        if (tk?.state === "running" && node.isConnected) poll = setTimeout(load, 4000);
      };
      const drawFiles = async () => {
        const fc = view.files || {};
        const tabs = el("div", { class: "rs-gap-edit" }, ...[["matched", "Önerilen eşleşmeler", fc.matched], ["unmatched", "Eşleşmeyen dosyalar", fc.unmatched], ["linked", "Bağlananlar", fc.linked]].map(([k, l, c]) => {
          const b = el("button", { type: "button", class: k === fstatus ? "small" : "secondary small", text: t(`${l} (${nf.format(c || 0)})`) });
          b.addEventListener("click", () => { fstatus = k; drawFiles(); });
          return b;
        }));
        let r;
        try { r = await api(`/api/research/${pid}/access/files?status=${fstatus}&page_size=50`); }
        catch (err) { fill(files, el("p", { class: "msg err", text: err.message })); return; }
        const choose = (x) => {
          const sel = el("select", { "aria-label": t("Kaynak") }, el("option", { value: "", text: t("Kaynak seç…") }),
            ...view.missing.map((m) => el("option", { value: m.record_id, text: `${cite(m)} · ${(m.title || "").slice(0, 80)}` })));
          sel.addEventListener("change", () => { if (sel.value) link(x, +sel.value); });
          return sel;
        };
        const link = async (x, rid) => {
          try { await api(`/api/research/${pid}/access/files/${x.id}/link`, { record_id: rid }); toast("ok", t("Tam metin bağlandı.")); load(); }
          catch (err) { toast("err", err.message); }
        };
        const items = r.items.map((x) => {
          const acts = [];
          if (x.status === "pending" && x.record_id) {
            const ok = el("button", { type: "button", class: "small", text: t("Bağla"), disabled: ro });
            ok.addEventListener("click", () => link(x, x.record_id));
            acts.push(ok);
          }
          if (x.status === "pending" && !ro) acts.push(choose(x));
          return el("li", { class: "rs-ref-item" },
            el("div", { class: "rs-ref-main" }, el("b", { text: x.name }),
              x.record_id ? el("div", { class: "hint" }, x.method === "ai" ? el("span", { class: "mini-tag warn", text: t("YZ önerisi") }) : el("span", { class: "mini-tag", text: x.method || "" }), " → ", x.title || `#${x.record_id}`) : null),
            el("div", { class: "rs-ref-edit" }, ...acts));
        });
        fill(files, el("h4", { class: "wiz-sub", text: t("Dosyalar") }), tabs,
          fstatus === "matched" && r.items.some((x) => x.method === "ai") ? aiCheckNote("Yapay zekânın eşleştirme önerileri hatalı olabilir: bağlamadan önce dosyanın doğru makale olduğunu kontrol edin.") : null,
          items.length ? el("ol", { class: "rs-ref-list" }, ...items) : el("p", { class: "hint", text: t("Bu listede dosya yok.") }));
      };
      const load = async () => {
        try { view = await api(`/api/research/${pid}/reffiles`); draw(); }
        catch (err) { fill(top, el("p", { class: "msg err", text: err.message })); }
      };
      if (s.accessible || s.state !== "pending") load();
      else fill(top, el("p", { class: "hint", text: t("Önceki adımlar tamamlanınca açılır.") }));
      return { node, value: () => ({ note: note.value }) };
    },
    // 4.4.3 x. Base makaleler (4.4.4: iki türde): makalenin dayandığı temel makalelerin PDF'leri
    base_articles(s) {
      const d = s.data || {};
      let view = null;
      const note = textArea("rsBaseNote", d.note, 2, { maxlength: 1000 });
      const box = el("div", { class: "rs-ref-pool" }, bookLoader(t("Base makaleler yükleniyor…")));
      const node = el("div", { class: "wiz-form" }, box, field("Not (isteğe bağlı)", note, "Base makalelerle ilgili açıklama."));
      box.addEventListener("input", (e) => e.stopPropagation()); box.addEventListener("change", (e) => e.stopPropagation());
      const ro = !s.accessible;
      const pick = el("input", { type: "file", multiple: true, hidden: true, accept: ".pdf,application/pdf" });
      const status = el("p", { class: "hint", hidden: true, role: "status" });
      const report = (r) => {
        status.hidden = false;
        status.textContent = t(`${nf.format(r.added)} base makale eklendi (${nf.format(r.created)} yeni kayıt), ${nf.format(r.error)} dosya okunamadı.`);
        load();
      };
      pick.addEventListener("change", async () => {
        const fd = new FormData();
        for (const f of [...pick.files].slice(0, 20)) fd.append("files", f, f.name);
        pick.value = "";
        status.hidden = false; status.textContent = t("Gönderiliyor…");
        try {
          const res = await fetch(`/api/research/${pid}/base/upload`, { method: "POST", body: fd });
          if (!res.ok) { let m = res.statusText; try { m = (await res.json()).detail || m; } catch {} throw new Error(m); }
          report(await res.json());
        } catch (err) { toast("err", err.message); status.hidden = true; }
      });
      const draw = () => {
        const f = view.folder || {};
        const up = el("button", { type: "button", text: t("PDF seç…"), disabled: ro });
        up.addEventListener("click", () => pick.click());
        const scan = el("button", { type: "button", class: "secondary", text: t("Klasörü tara"), disabled: ro || !f.available });
        scan.addEventListener("click", async () => {
          scan.disabled = true;
          try { report(await api(`/api/research/${pid}/base/folder`, {})); }
          catch (err) { toast("err", err.message); scan.disabled = false; }
        });
        const rows = view.items.map((x) => {
          const del = el("button", { type: "button", class: "link danger-link small", text: t("Çıkar"), disabled: ro });
          del.addEventListener("click", async () => {
            try { await api(`/api/research/${pid}/refpool/${x.work_id}`, null, "DELETE"); load(); }
            catch (err) { toast("err", err.message); }
          });
          return el("li", { class: "rs-ref-item" },
            el("div", { class: "rs-ref-main" }, el("strong", { text: [x.first_author, x.year].filter(Boolean).join(" ") || "—" }), " ", el("span", { text: x.title || "—" }),
              el("div", { class: "hint" }, [x.container, x.doi ? `doi:${x.doi}` : null].filter(Boolean).join(" · "))),
            el("div", { class: "rs-ref-edit" }, x.has_fulltext ? el("span", { class: "mini-tag ok", text: t("tam metni var") }) : el("span", { class: "mini-tag warn", text: t("tam metni yok") }), del));
        });
        fill(box, 
          el("p", { class: "field-help", text: t("Makalenin dayandığı temel makalelerin (literatür taramasının dışındaki kaynaklar dahil) PDF'lerini ekleyin. Makale Kütüphane'de varsa (DOI ile) o kayda, yoksa PDF'ten oluşturulan yeni kayda bağlanır ve referans havuzuna “Base makale” rolüyle girer. Makale yazımında base makaleler öncelikli kaynaktır; tam metinlerinden bölümler kullanılır. Bu adım isteğe bağlıdır.") }),
          el("div", { class: "rs-prep-run" }, up, pick),
          f.available ? el("p", { class: "hint" }, t("Ya da PDF'leri şu klasöre koyup tarayın: "), el("code", { text: f.host_path }), f.pdfs != null ? t(` (${nf.format(f.pdfs)} PDF)`) : "", " ", scan) : null,
          status,
          rows.length ? el("ol", { class: "rs-ref-list" }, ...rows) : el("p", { class: "hint", text: t("Henüz base makale eklenmedi.") }));
      };
      const load = async () => {
        try { view = await api(`/api/research/${pid}/base`); draw(); }
        catch (err) { fill(box, el("p", { class: "msg err", text: err.message })); }
      };
      if (s.accessible || s.state !== "pending") load();
      else fill(box, el("p", { class: "hint", text: t("Önceki adımlar tamamlanınca açılır.") }));
      return { node, value: () => ({ note: note.value }) };
    },
    // 4.4.3 y. Kaynak puanları: konuya yakınlık ve önem; sabitleme (yazımda her zaman / hiç)
    ref_scores(s) {
      const d = s.data || {};
      let view = null, poll = null;
      const note = textArea("rsScNote", d.note, 2, { maxlength: 1000 });
      const box = el("div", { class: "rs-ref-pool" }, bookLoader(t("Kaynak puanları yükleniyor…")));
      const node = el("div", { class: "wiz-form" }, box, field("Not (isteğe bağlı)", note, "Kaynak puanlarıyla ilgili açıklama."));
      box.addEventListener("input", (e) => e.stopPropagation()); box.addEventListener("change", (e) => e.stopPropagation());
      const ro = !s.accessible;
      const num = (v) => (v == null ? "—" : nf.format(Math.round(v)));
      const draw = () => {
        const tk = view.task, running = tk?.state === "running";
        const run = el("button", { type: "button", text: t("Puanları hesapla"), disabled: ro || running || !view.items.length });
        run.addEventListener("click", async () => {
          run.disabled = true;
          try { await api(`/api/research/${pid}/refscores/run`, {}); load(); }
          catch (err) { toast("err", err.message); run.disabled = false; }
        });
        const rows = view.items.map((x, i) => {
          const pin = el("select", { "aria-label": t("Yazımda"), disabled: ro },
            ...[["", "Puana göre"], ["always", "Her zaman kullan"], ["never", "Kullanma"]].map(([k, l]) => el("option", { value: k, text: t(l), selected: (x.pinned || "") === k })));
          pin.addEventListener("change", async () => {
            try { await api(`/api/research/${pid}/refscores/pin`, { work_ids: [x.work_id], pinned: pin.value || null }); x.pinned = pin.value || null; }
            catch (err) { toast("err", err.message); }
          });
          return el("tr", {},
            el("td", { text: String(i + 1) }),
            el("td", {}, el("strong", { text: [x.first_author, x.year].filter(Boolean).join(" ") || "—" }), " ", el("span", { text: (x.title || "").slice(0, 140) })),
            el("td", { text: t(REF_ROLE[x.role] || x.role) }),
            el("td", { class: "num", text: num(x.relevance) }), el("td", { class: "num", text: num(x.importance) }),
            el("td", { class: "num" }, el("strong", { text: num(x.score) })), el("td", {}, pin));
        });
        const scored = view.items.filter((x) => x.score != null).length;
        // 4.4.13 puanlanan eserlerin atıf sayıları OpenCitations Index'ten (önem puanı atıf sayısını kullanır)
        const ocBtn = el("button", { type: "button", class: "secondary", text: t("Atıf sayılarını güncelle (OpenCitations)"), disabled: ro || running || !view.items.length });
        const ocStatus = el("div", { class: "msg task-progress", hidden: true });
        ocBtn.addEventListener("click", async () => {
          ocBtn.disabled = true; ocStatus.hidden = false;
          try {
            const job = await api("/api/enrich-ids", { ids: view.items.map((x) => x.record_id), steps: ["occount"] });
            const done = await followTaskBox(job, ocStatus);
            if (done?.state === "done") toast("ok", t(done.result?.summary || "Tamamlandı.") + " " + t("Önem puanlarının yeni sayılarla hesaplanması için “Puanları hesapla”ya basın."));
          } catch (err) { toast("err", err.message); }
          ocBtn.disabled = false;
        });
        fill(box, 
          el("p", { class: "field-help", text: t("Her kaynağa 0–100 arası puan verilir: konuya yakınlık (başlık ve özetin araştırma konusuna anlamsal benzerliği; n. adımının gömme modeliyle, model yoksa kelime örtüşmesiyle) %60, önem (yıllık atıf sayısı ve yenilik) %40. Base makaleler 100 puan alır, dahil edilen çalışmalara +10 eklenir. Makale yazımında kaynaklar bu puana göre seçilir; bir kaynağı “Her zaman kullan” ya da “Kullanma” ile sabitleyebilirsiniz.") }),
          el("div", { class: "rs-prep-run" }, run, ocBtn,
            el("span", { class: "hint", text: t(`${nf.format(scored)} / ${nf.format(view.items.length)} kaynak puanlı`) })),
          el("p", { class: "hint", text: t("Önem puanı yıllık atıf sayısına dayanır. Atıf sayıları arama anında kaynaklardan gelir; “Atıf sayılarını güncelle” bu kaynakların güncel sayısını OpenCitations Index'ten alır (kaynak başına bir istek, dakikada en çok 180; 30 gün içinde sorulanlar atlanır). Eserin atıf sayısı kaynakların sayısı ile OpenCitations sayısının en büyüğüdür.") }),
          ocStatus,
          tk ? el("p", { class: "hint", role: "status", text: running ? t(`${tk.stage || "Çalışıyor"}: ${nf.format(tk.done || 0)} / ${nf.format(tk.total || 0)}`) : (tk.result?.summary || tk.error || "") }) : null,
          view.items.length ? el("div", { class: "rs-score-wrap" }, el("table", { class: "rs-score-table" },
            el("thead", {}, el("tr", {}, ...["#", "Kaynak", "Rol", "Konuya yakınlık", "Önem", "Puan", "Yazımda"].map((h) => el("th", { text: t(h) })))),
            el("tbody", {}, ...rows))) : el("p", { class: "msg info", text: t("Referans havuzu boş.") }));
        clearTimeout(poll);
        if (running && node.isConnected) poll = setTimeout(load, 4000);
      };
      const load = async () => {
        try { view = await api(`/api/research/${pid}/refscores`); draw(); }
        catch (err) { fill(box, el("p", { class: "msg err", text: err.message })); }
      };
      if (s.accessible || s.state !== "pending") load();
      else fill(box, el("p", { class: "hint", text: t("Önceki adımlar tamamlanınca açılır.") }));
      return { node, value: () => ({ note: note.value }) };
    },
    // 4.4.3 z. Makale yazımı (derleme): kaynak sayısı ve biçim yazımdan önce; bölüm bölüm yapay zekâ taslağı, düzenleme ve onay
    writing(s) {
      const d = s.data || {};
      let view = null, poll = null, refsN = d.refs || 50, style = d.style || "apa";
      const note = textArea("rsWrNote", d.note, 2, { maxlength: 1000 });
      const head = el("div", { class: "rs-ref-pool" }, bookLoader(t("Makale yükleniyor…")));
      const study = el("div", { class: "rs-wr-study" });
      const secs = el("div", { class: "rs-wr-sections" });
      const chk = el("div", { class: "rs-wr-chk" });
      // 4.4.22 şekiller: açılınca listelenir (küçük görüntüler), ZIP olarak indirilir
      const figBody = el("div", {});
      const figBox = el("details", { class: "rs-wr-sec rs-wr-figs" }, el("summary", { text: t("Şekiller") }), figBody);
      figBox.addEventListener("toggle", async () => {
        if (!figBox.open) return;
        fill(figBody, el("p", { class: "hint", text: t("Şekiller hazırlanıyor…") }));
        try {
          const r = await api(`/api/research/${pid}/writing/figures`);
          const zip = el("button", { type: "button", class: "secondary", text: t("Şekilleri indir (ZIP)"), disabled: !r.figures.length });
          zip.addEventListener("click", () => dl(`/api/research/${pid}/writing/figures.zip`));
          const v = Date.now();
          fill(figBody,
            el("p", { class: "field-help", text: view?.kind === "original"
              ? t("Şekiller, Çalışma dosyaları'nda bölüme atadığınız PNG / JPEG dosyalarıdır; belge sırasıyla numaralanır ve Word dosyasında bölümün sonuna girer. Markdown'da şekiller figures/ klasörüne bağlanır: ZIP'i Markdown dosyasının yanına açın.")
              : t("Şekiller araştırmanın verisinden kendiliğinden çizilir (300 dpi PNG): PRISMA 2020 akış şeması, dahil edilen çalışmaların yayın yılı, veri çıkarımındaki AUC / C-istatistiği değerleri (en az iki çalışmada okunabildiyse) ve yanlılık riski özeti (tamamlanmış değerlendirmeler). Word dosyasında bölümün sonuna girer. Markdown'da şekiller figures/ klasörüne bağlanır: ZIP'i Markdown dosyasının yanına açın. AUC değerleri veri çıkarımındaki metinden okunur; şekli çalışmalarla karşılaştırın.") }),
            el("div", { class: "rs-prep-run" }, zip),
            r.figures.length ? el("div", { class: "rs-wr-figlist" }, ...r.figures.map((f) => el("figure", {},
              el("a", { href: `/api/research/${pid}/writing/figures/${f.n}.png?v=${v}`, target: "_blank", rel: "noopener" },
                el("img", { src: `/api/research/${pid}/writing/figures/${f.n}.png?v=${v}`, alt: f.title, loading: "lazy" })),
              el("figcaption", { text: f.title }))))
              : el("p", { class: "hint", text: t("Henüz şekil yok.") }));
        } catch (err) { fill(figBody, el("p", { class: "msg err", text: err.message })); }
      });
      const node = el("div", { class: "wiz-form" }, study, head, secs, figBox, chk, field("Not (isteğe bağlı)", note, "Makale yazımıyla ilgili açıklama."));
      [study, head, secs, chk].forEach((b) => { b.addEventListener("input", (e) => e.stopPropagation()); b.addEventListener("change", (e) => e.stopPropagation()); });
      const ro = !s.accessible;
      const dl = (url) => { const a = el("a", { href: url }); document.body.append(a); a.click(); a.remove(); };
      const start = async (sections, overwrite) => {
        try {
          await api(`/api/research/${pid}/writing/run`, { refs: refsN, style, sections, overwrite });
          toast("ok", t("Yazım başladı.")); load();
        } catch (err) { toast("err", err.message); }
      };
      // 4.4.19 atıf denetimi: atıflı cümle × kaynak çiftleri yapay zekâyla denetlenir; sonuç öneridir
      const citeBusy = () => view.task?.state === "running" || view.cite_task?.state === "running";
      const citeStart = async (sections) => {
        try {
          const r = await api(`/api/research/${pid}/writing/cite-check`, { sections });
          toast("ok", t(`Atıf denetimi başladı (${nf.format(r.pairs)} atıf).`)); load();
        } catch (err) { toast("err", err.message); }
      };
      const drawCiteHead = () => {
        const cp = view.cite_provider, ct = view.cite_task, crun = ct?.state === "running";
        const btn = el("button", { type: "button", class: "secondary", text: t("Atıfları denetle"), disabled: ro || citeBusy() || !cp?.model || !view.cite_pairs });
        btn.addEventListener("click", async () => {
          if (!(await confirmDialog({ title: t("Atıf denetimi"), confirmText: t("Başlat"),
            message: t(`Yazılmış bölümlerdeki ${nf.format(view.cite_pairs)} atıf (cümle ve atıf yapılan kaynak) yapay zekâyla denetlenecek: kaynağın başlığı, özeti, varsa veri çıkarımı değerleri ve tam metni cümleyi destekliyor mu? Metne dokunulmaz; sorunlu atıflar bölümlerin altında listelenir, kaldırıp kaldırmamaya siz karar verirsiniz.`) }))) return;
          citeStart(null);
        });
        const est = cp?.model && view.cite_pairs ? Math.ceil(view.cite_pairs * (cp.per_s || 10) / 60) : 0;
        return el("div", { class: "rs-wr-cite-head" },
          el("h4", { text: t("Atıf denetimi") }),
          el("p", { class: "field-help", text: t("Her atıflı cümle, atıf yapılan her kaynakla ayrı denetlenir: destekliyor, kısmen, desteklemiyor ya da belirsiz (verilen metin yargı için yetmiyor). Destekliyor ve kısmen yargısı kaynaktan birebir alıntıyla verilir; alıntı kaynakta bulunmazsa belirsize düşer. Bölüm metni değişince denetim eskir; değişmeyen atıflar yeniden sorulmaz.") }),
          cp ? el("p", { class: "hint", text: est ? t(`Model: ${cp.name} · ${cp.model || "seçilmemiş"} · ${nf.format(view.cite_pairs)} atıf · tahmini süre ~${nf.format(est)} dk`) : t(`Model: ${cp.name} · ${cp.model || "seçilmemiş"}`) })
            : el("p", { class: "msg warn", text: t("Admin > Ayarlar > Yapay zekâ > Görev yönlendirme'de “Makale yazımında atıf denetimi” için sağlayıcı ve model seçin.") }),
          el("div", { class: "rs-prep-run" }, btn),
          ct ? el("p", { class: "hint", role: "status", text: crun ? t(`Denetleniyor: ${ct.stage || ""} (${nf.format(ct.done || 0)} / ${nf.format(ct.total || 0)})`) : (ct.result?.summary || ct.error || "") }) : null);
      };
      const CITE_V = { supported: ["destekliyor", "ok"], partial: ["kısmen", "warn"], not_supported: ["desteklemiyor", "err"], unclear: ["belirsiz", ""] };
      const refLabel = (n) => { const r = view.refs.find((y) => y.n === n); return r ? `[${n}] ${(r.first_author || "").split(",")[0]} ${r.year || ""}`.trim() : `[${n}]`; };
      const drawCite = (x) => {
        const c = x.cite;
        if (!c) return null;
        const k = c.counts || {};
        const act = async (i, action) => {
          try { await api(`/api/research/${pid}/writing/${x.key}/cite`, { i, action }); load(); }
          catch (err) { toast("err", err.message); }
        };
        const open = c.items.filter((y) => !y.dismissed);
        const rows = c.items.map((y) => {
          const [lab, cls] = CITE_V[y.verdict] || ["yanıt yok", ""];
          const rm = el("button", { type: "button", class: "link small", text: t("Atıfı kaldır"), disabled: ro || citeBusy() || x.status === "approved" || c.stale, title: x.status === "approved" ? t("Onaylı bölüm değiştirilemez: önce onayı kaldırın.") : "" });
          rm.addEventListener("click", async () => {
            if (!(await confirmDialog({ title: t("Atıfı kaldır"), confirmText: t("Kaldır"), danger: true,
              message: t(`${refLabel(y.n)} atıfı bu cümleden kaldırılacak; cümle metinde kalır. Gerekirse cümleyi sonra elle düzenleyin.`) }))) return;
            act(y.i, "remove");
          });
          const ok = el("button", { type: "button", class: "link small", text: y.dismissed ? t("İşareti geri al") : t("Uygun say"), disabled: ro });
          ok.addEventListener("click", () => act(y.i, y.dismissed ? "undismiss" : "dismiss"));
          return el("li", { class: "rs-wr-cite" + (y.dismissed ? " muted" : "") },
            el("div", {}, el("span", { class: `mini-tag ${cls}`, text: t(lab) }), " ", el("strong", { text: refLabel(y.n) }),
              y.dismissed ? el("span", { class: "hint", text: " · " + t("uygun sayıldı") }) : null),
            el("div", { class: "rs-wr-cite-sent", text: y.sentence }),
            y.reason ? el("div", { class: "hint", text: y.reason }) : null,
            y.quote && y.quote_ok ? el("div", { class: "hint", text: `“${y.quote}”` }) : null,
            el("div", { class: "rs-gap-edit" }, rm, ok));
        });
        return el("details", { class: "rs-wr-cite-box", open: !!open.length && !c.stale },
          el("summary", { text: t(`Atıf denetimi: ${nf.format(c.pairs)} atıf · ${nf.format(k.supported || 0)} destekliyor, ${nf.format(k.partial || 0)} kısmen, ${nf.format(k.not_supported || 0)} desteklemiyor, ${nf.format((k.unclear || 0) + (k.error || 0))} belirsiz`) + (k.dismissed ? t(` · ${nf.format(k.dismissed)} uygun sayıldı`) : "") }),
          c.stale ? el("p", { class: "msg warn", text: t("Bölüm denetimden sonra değişti: sonuç eskidi, bölümün atıflarını yeniden denetleyin.") }) : null,
          el("p", { class: "hint", text: t(`Model: ${c.model || "?"}`) }),
          rows.length ? el("ul", { class: "rs-wr-cites" }, ...rows) : el("p", { class: "hint", text: t("Bütün atıflar kaynağıyla destekleniyor.") }),
          aiCheckNote("Yapay zekânın atıf yargısı hatalı olabilir: atıfı kaldırmadan önce kaynağı açıp kontrol edin. Belirsiz, kaynağın özetinin yargı için yetmediğini gösterir; atıfın yanlış olduğunu değil."));
      };
      const drawHead = () => {
        const tk = view.task, running = tk?.state === "running";
        const rn = el("input", { type: "number", min: 5, max: 300, value: refsN, "aria-label": t("Kaynak sayısı"), disabled: ro || running, class: "rs-num" });
        rn.addEventListener("change", () => { refsN = Math.max(5, Math.min(300, +rn.value || 50)); load(); });
        const st = el("select", { "aria-label": t("Kaynakça biçimi"), disabled: ro || running },
          ...Object.entries(view.styles).map(([k, l]) => el("option", { value: k, text: t(l), selected: k === style })));
        st.addEventListener("change", () => { style = st.value; });
        const written = view.sections.filter((x) => x.text).length;
        const changed = !!view.settings.ref_ids.length && view.settings.refs !== refsN;
        const go = el("button", { type: "button", text: written ? t("Yazılmamış bölümleri yaz") : t("Makaleyi yaz"), disabled: ro || running || !view.provider?.model });
        go.addEventListener("click", async () => {
          if (!view.settings.ref_ids.length || changed) {
            if (!(await confirmDialog({ title: t("Makale yazımı"), confirmText: t("Başlat"),
              message: t(`Makale ${nf.format(view.selected.length)} kaynakla (${view.styles[style]}) yazılacak; kaynak sayısı yazım sırasında değiştirilemez. Bölümler taslak olarak kaydedilir, siz onaylayana kadar taslak kalır.`) }))) return;
          }
          start(null, !!changed);
        });
        const re = el("button", { type: "button", class: "secondary", text: t("Bütün taslakları yeniden yaz"), disabled: ro || running || !written || !view.provider?.model });
        re.addEventListener("click", async () => {
          if (!(await confirmDialog({ title: t("Yeniden yaz"), confirmText: t("Yeniden yaz"), danger: true,
            message: t("Onaylanmamış bütün bölümler yeniden yazılacak; bu bölümlerde yaptığınız düzenlemeler kaybolur. Onaylanan bölümlere dokunulmaz.") }))) return;
          start(null, true);
        });
        const docx = el("button", { type: "button", class: "secondary", text: t("Word (.docx) indir"), disabled: !written });
        docx.addEventListener("click", () => dl(`/api/research/${pid}/writing/export?format=docx`));
        const md = el("button", { type: "button", class: "secondary", text: t("Markdown indir"), disabled: !written });
        md.addEventListener("click", () => dl(`/api/research/${pid}/writing/export?format=md`));
        const approved = view.sections.filter((x) => x.status === "approved").length;
        const p = view.provider;
        fill(head, 
          view.kind === "original"
            ? el("p", { class: "field-help", text: t("Araştırma makalesi bölüm bölüm yapay zekâyla yazılır. Yöntem ve bulgular yalnızca yukarıdaki çalışma verisinden ve dosyalardan yazılır; çalışma verisinde olmayan sayılar bölümün altında uyarı olarak gösterilir. Giriş ve tartışma seçilen kaynaklardan yazılır (önce base makaleler); atıflar köşeli parantezde kaynak numarasıyla yapılır, listede olmayan numaralar kodla atılır. Bilinmeyen bilgiler {{to be completed: …}} yer tutucusuyla bırakılır. CSV dosyaları atandıkları bölümün sonuna tablo olarak girer.") })
            : el("p", { class: "field-help", text: t("Derleme makalesi bölüm bölüm yapay zekâyla yazılır. Model yalnızca araştırmanın bilgilerini (protokol ve PICOS, arama, tarama, PRISMA sayıları, veri çıkarımı değerleri) ve seçilen kaynakları kullanır; atıflar köşeli parantezde kaynak numarasıyla yapılır, listede olmayan numaralar kodla atılır. Bilinmeyen bilgiler {{to be completed: …}} yer tutucusuyla bırakılır. Tablolar (PRISMA akışı, çalışmaların özellikleri, model performansı) veri çıkarımı değerlerinden kurulur. İndirilen makalede atıflar ilk geçiş sırasına göre yeniden numaralanır ve kaynakça seçilen biçimde yazılır.") }),
          el("div", { class: "rs-gap-edit" }, el("label", {}, t("Kaynak sayısı "), rn), el("label", {}, t("Kaynakça biçimi "), st)),
          el("p", { class: "hint", text: t(`Havuzda ${nf.format(view.pool)} kaynak (${nf.format(view.scored)} puanlı); yazımda ${nf.format(view.selected.length)} kaynak kullanılacak: önce base makaleler ve “Her zaman kullan” olanlar, sonra puana göre.`) }),
          view.settings.ref_ids.length ? el("p", { class: "hint", text: t(`Kaydedilmiş kaynak listesi: ${nf.format(view.refs.length)} kaynak, ${view.styles[view.settings.style] || view.settings.style}.`) }) : null,
          changed ? el("p", { class: "msg warn", text: t("Kaynak sayısı kaydedilmiş listeden farklı: yazılmış taslakların atıf numaraları eskir, bütün taslaklar yeniden yazılır.") }) : null,
          p ? el("p", { class: "hint", text: view.estimate_s ? t(`Model: ${p.name} · ${p.model || "seçilmemiş"} · tahmini süre ~${nf.format(Math.ceil(view.estimate_s / 60))} dk`) : t(`Model: ${p.name} · ${p.model || "seçilmemiş"}`) })
            : el("p", { class: "msg warn", text: t("Admin > Ayarlar > Yapay zekâ > Görev yönlendirme'de “Makale yazımı” için sağlayıcı ve model seçin.") }),
          el("div", { class: "rs-prep-run" }, go, re, docx, md,
            el("span", { class: "hint", text: t(`${nf.format(written)} / ${nf.format(view.sections.length)} bölüm yazıldı, ${nf.format(approved)} onaylı`) })),
          tk ? el("p", { class: "hint", role: "status", text: running ? t(`Yazılıyor: ${tk.stage || ""} (${nf.format(tk.done || 0)} / ${nf.format(tk.total || 0)})`) : (tk.result?.summary || tk.error || "") }) : null,
          written ? aiCheckNote("Yapay zekânın yazdığı metin hatalı ya da eksik olabilir: her bölümü kaynaklarıyla karşılaştırıp düzenleyin ve onaylayın. Atıfların ilgili kaynağı gerçekten desteklediğini kontrol edin.") : null,
          written ? drawCiteHead() : null);
        clearTimeout(poll);
        if ((running || view.cite_task?.state === "running") && node.isConnected) poll = setTimeout(load, 5000);
      };
      const drawSecs = () => {
        const running = view.task?.state === "running";
        fill(secs, ...view.sections.map((x) => {
          const ta = el("textarea", { rows: x.text ? Math.min(18, 4 + Math.ceil(x.text.length / 110)) : 3, maxlength: 20000, "aria-label": x.title, disabled: ro || x.status === "approved", value: x.text || "" });
          ta.value = x.text || "";
          const save = el("button", { type: "button", class: "small secondary", text: t("Kaydet"), disabled: true });
          ta.addEventListener("input", () => { save.disabled = false; });
          save.addEventListener("click", async () => {
            try { await api(`/api/research/${pid}/writing/${x.key}`, { text: ta.value }, "PUT"); toast("ok", t("Bölüm kaydedildi.")); load(); }
            catch (err) { toast("err", err.message); }
          });
          const ap = el("button", { type: "button", class: "small", text: x.status === "approved" ? t("Onayı kaldır") : t("Onayla"), disabled: ro || (!x.text && x.status !== "approved") });
          ap.addEventListener("click", async () => {
            try { await api(`/api/research/${pid}/writing/${x.key}`, { status: x.status === "approved" ? "draft" : "approved", ...(save.disabled ? {} : { text: ta.value }) }, "PUT"); load(); }
            catch (err) { toast("err", err.message); }
          });
          const one = el("button", { type: "button", class: "link small", text: x.text ? t("Bu bölümü yeniden yaz") : t("Bu bölümü yaz"), disabled: ro || running || x.status === "approved" || !view.provider?.model });
          one.addEventListener("click", () => start([x.key], true));
          const cc = el("button", { type: "button", class: "link small", text: x.cite ? t("Bu bölümün atıflarını yeniden denetle") : t("Bu bölümün atıflarını denetle"), disabled: ro || citeBusy() || !x.text || !view.cite_provider?.model });
          cc.addEventListener("click", () => citeStart([x.key]));
          return el("details", { class: "rs-wr-sec", open: !!x.text && x.status !== "approved" },
            el("summary", {}, el("span", { text: `${x.num === "0" ? "" : x.num + ". "}${x.title}` }), " ",
              x.status === "approved" ? el("span", { class: "mini-tag ok", text: t("onaylı") }) : x.text ? el("span", { class: "mini-tag warn", text: t("taslak") }) : el("span", { class: "mini-tag", text: t("yazılmadı") })),
            (x.issues || []).length ? el("ul", { class: "hint" }, ...x.issues.map((i) => el("li", { text: t(i) }))) : null,
            x.model ? el("p", { class: "hint", text: t(`Taslak: ${x.model}`) }) : null,
            ta, el("div", { class: "rs-gap-edit" }, save, ap, one, x.key === "abstract" ? null : cc), drawCite(x));
        }));
      };
      // 4.4.4 araştırma makalesi: kılavuz, çalışma verisi ve dosyalar (yalnızca imza değişince yeniden çizilir)
      const pickFiles = el("input", { type: "file", accept: ".csv,.tsv,.txt,.md,.png,.jpg,.jpeg", multiple: true, hidden: true });
      pickFiles.addEventListener("change", async () => {
        const fd = new FormData();
        for (const f of [...pickFiles.files].slice(0, 20)) fd.append("files", f, f.name);
        pickFiles.value = "";
        try {
          const res = await fetch(`/api/research/${pid}/writing/files`, { method: "POST", body: fd });
          if (!res.ok) { let m = res.statusText; try { m = (await res.json()).detail || m; } catch {} throw new Error(m); }
          const r = await res.json(); toast("ok", t(`${nf.format(r.added)} dosya eklendi.`)); studySig = ""; load();
        } catch (err) { toast("err", err.message); }
      });
      let studySig = "";
      const drawStudy = () => {
        const sv = view.settings.study || {}, running = view.task?.state === "running";
        const g = el("select", { "aria-label": t("Raporlama kılavuzu"), disabled: ro || running },
          ...Object.entries(view.guidelines).map(([k, l]) => el("option", { value: k, text: l, selected: k === sv.guideline })));
        const inputs = view.study_fields.map((f) => {
          const ta = el("textarea", { rows: 3, maxlength: 6000, "aria-label": f.title, disabled: ro, placeholder: f.item });
          ta.value = (sv.fields || {})[f.key] || "";
          return [f, ta];
        });
        const save = el("button", { type: "button", text: t("Çalışma verisini kaydet"), disabled: ro });
        const doSave = async (guideline) => {
          try {
            await api(`/api/research/${pid}/writing/study`, { guideline, fields: Object.fromEntries(inputs.map(([f, ta]) => [f.key, ta.value])) }, "PUT");
            toast("ok", t("Çalışma verisi kaydedildi.")); studySig = ""; load();
          } catch (err) { toast("err", err.message); g.value = sv.guideline; }
        };
        save.addEventListener("click", () => doSave(sv.guideline));
        g.addEventListener("change", async () => {
          if (!(await confirmDialog({ title: t("Raporlama kılavuzu"), confirmText: t("Değiştir"), danger: true,
            message: t("Kılavuz değişince Methods ve Results alt başlıkları değişir: eski kılavuzun alanları ve bu bölümlerin taslakları silinir (onaylı bölüm varsa değiştirilemez). Diğer alanlar kalır.") }))) { g.value = sv.guideline; return; }
          doSave(g.value);
        });
        const filled = inputs.filter(([, ta]) => ta.value.trim()).length;
        const part = (pref) => inputs.filter(([f]) => pref(f.key)).map(([f, ta]) =>
          el("label", { class: "rs-wr-field" }, el("span", { class: "rs-wr-flabel", text: f.title }), el("span", { class: "hint", text: f.item }), ta));
        const files = (view.files || []).map((x) => {
          const title = el("input", { type: "text", maxlength: 300, value: x.title || "", "aria-label": t("Başlık"), disabled: ro });
          title.value = x.title || "";
          const sec = el("select", { "aria-label": t("Bölüm"), disabled: ro },
            el("option", { value: "", text: t("Bölüme atanmadı"), selected: !x.section }),
            ...Object.entries(view.section_titles).map(([k, l]) => el("option", { value: k, text: l, selected: k === x.section })));
          const put = async () => {
            try { await api(`/api/research/${pid}/writing/files/${x.id}`, { title: title.value, section: sec.value || null }, "PUT"); x.title = title.value; x.section = sec.value || null; }
            catch (err) { toast("err", err.message); }
          };
          title.addEventListener("change", put); sec.addEventListener("change", put);
          const del = el("button", { type: "button", class: "link small", text: t("Sil"), disabled: ro });
          del.addEventListener("click", async () => {
            try { await api(`/api/research/${pid}/writing/files/${x.id}`, null, "DELETE"); studySig = ""; load(); }
            catch (err) { toast("err", err.message); }
          });
          return el("tr", {}, el("td", { text: x.name }), el("td", { text: x.kind === "table" ? t("Tablo") : x.kind === "image" ? t("Şekil") : t("Metin") }),
            el("td", {}, title), el("td", {}, sec), el("td", {}, del));
        });
        const addF = el("button", { type: "button", class: "secondary", text: t("Dosya ekle…"), disabled: ro });
        addF.addEventListener("click", () => pickFiles.click());
        fill(study,
          el("h4", { text: t("Çalışma verisi") }),
          el("p", { class: "field-help", text: t("Makalenin yöntem ve bulguları yalnızca buraya girdiğiniz bilgilerden yazılır (literatürden değil). Alanlar seçtiğiniz raporlama kılavuzunun maddeleridir; İngilizce ya da Türkçe yazabilirsiniz, makale İngilizce yazılır. Boş bırakılan bölüm yer tutucuyla yazılır.") }),
          el("div", { class: "rs-gap-edit" }, el("label", {}, t("Raporlama kılavuzu "), g),
            el("span", { class: "hint", text: t(`${nf.format(filled)} / ${nf.format(inputs.length)} alan dolu`) })),
          el("details", { class: "rs-wr-sec", open: !filled }, el("summary", { text: t("Genel") }), ...part((k) => !k.startsWith("m_") && !k.startsWith("r_"))),
          el("details", { class: "rs-wr-sec" }, el("summary", { text: "Methods" }), ...part((k) => k.startsWith("m_"))),
          el("details", { class: "rs-wr-sec" }, el("summary", { text: "Results" }), ...part((k) => k.startsWith("r_"))),
          el("div", { class: "rs-prep-run" }, save),
          el("h4", { text: t("Çalışma dosyaları") }),
          el("p", { class: "field-help", text: t("İstatistik çıktıları, tablolar, şekiller ya da yöntem / bulgu taslağı: CSV ve TSV dosyaları atandıkları bölümün sonuna tablo olarak, PNG ve JPEG dosyaları şekil olarak girer (başlık şekil yazısı olur); TXT ve MD dosyaları o bölüm yazılırken modele bilgi olarak verilir. Metin dosyası başına en çok 1 MB, şekil başına 5 MB.") }),
          files.length ? el("div", { class: "rs-scroll" }, el("table", { class: "about-table rs-wr-files" },
            el("thead", {}, el("tr", {}, ...["Dosya", "Tür", "Başlık", "Bölüm", ""].map((h) => el("th", { text: h ? t(h) : "" })))),
            el("tbody", {}, ...files))) : el("p", { class: "hint", text: t("Henüz dosya yok.") }),
          el("div", { class: "rs-prep-run" }, addF, pickFiles));
      };
      // 4.4.20 PRISMA 2020 kontrol listesi (derleme): açılınca yüklenir, işaretler değişince kendiliğinden kaydedilir
      const CHK_SUG = { reported: ["raporlanmış görünüyor", "ok"], placeholder: ["yer tutucu var", "warn"], check: ["işareti bulunamadı: kontrol edin", "warn"],
        unwritten: ["bölüm yazılmadı", ""], missing: ["makalede yeri yok", "err"] };
      const CHK_ST = [["", "— işaretsiz —"], ["yes", "Raporlandı"], ["no", "Raporlanmadı"], ["na", "Uygulanmaz"]];
      let chkBody = null;
      const drawChk = (cv) => {
        const c = cv.counts;
        const sumTxt = t(`${nf.format(c.yes)} raporlandı, ${nf.format(c.no)} raporlanmadı, ${nf.format(c.na)} uygulanmaz, ${nf.format(c.open)} işaretsiz (${nf.format(c.total)} madde)`);
        const put = async (r, patch) => {
          try { const nv = await api(`/api/research/${pid}/writing/checklist/${r.id}`, { status: r.status, location: r.location, note: r.note, ...patch }, "PUT"); summary.textContent = t(`${nf.format(nv.counts.yes)} raporlandı, ${nf.format(nv.counts.no)} raporlanmadı, ${nf.format(nv.counts.na)} uygulanmaz, ${nf.format(nv.counts.open)} işaretsiz (${nf.format(nv.counts.total)} madde)`); Object.assign(r, patch); }
          catch (err) { toast("err", err.message); }
        };
        const summary = el("span", { class: "hint", text: sumTxt });
        const apply = el("button", { type: "button", class: "secondary", text: t("Önerileri boş maddelere uygula"), disabled: ro });
        apply.addEventListener("click", async () => {
          try { const nv = await api(`/api/research/${pid}/writing/checklist/apply`, {}); toast("ok", t(`${nf.format(nv.filled)} madde öneriyle işaretlendi; kontrol edin.`)); drawChk(nv); }
          catch (err) { toast("err", err.message); }
        });
        const docx = el("button", { type: "button", class: "secondary", text: t("Kontrol listesi (Word)") });
        docx.addEventListener("click", () => dl(`/api/research/${pid}/writing/checklist/export?format=docx`));
        const csv = el("button", { type: "button", class: "secondary", text: t("Kontrol listesi (CSV)") });
        csv.addEventListener("click", () => dl(`/api/research/${pid}/writing/checklist/export?format=csv`));
        let last = "";
        const trs = cv.rows.map((r) => {
          const [lab, cls] = CHK_SUG[r.suggestion.state] || ["", ""];
          const st = el("select", { "aria-label": t(`Madde ${r.id}`), disabled: ro },
            ...CHK_ST.map(([v, l]) => el("option", { value: v, text: t(l), selected: (r.status || "") === v })));
          st.addEventListener("change", () => put(r, { status: st.value || null }));
          const loc = el("input", { type: "text", maxlength: 200, value: r.location, placeholder: r.suggestion.location || t("ör. Section 2c"), "aria-label": t("Yer"), disabled: ro });
          loc.value = r.location;
          loc.addEventListener("change", () => put(r, { location: loc.value }));
          const nt = el("input", { type: "text", maxlength: 500, value: r.note, placeholder: t("Not"), "aria-label": t("Not"), disabled: ro });
          nt.value = r.note;
          nt.addEventListener("change", () => put(r, { note: nt.value }));
          const topic = r.topic !== last ? r.topic : ""; last = r.topic;
          return el("tr", {}, el("td", { text: r.id }), el("td", { text: topic }), el("td", { class: "rs-chk-text", translate: "no", text: r.text }),
            el("td", {}, lab ? el("span", { class: `mini-tag ${cls}`, text: t(lab) }) : null, r.suggestion.location ? el("div", { class: "hint", text: r.suggestion.location }) : null),
            el("td", {}, st), el("td", {}, loc), el("td", {}, nt));
        });
        fill(chkBody,
          el("p", { class: "field-help", text: t("PRISMA 2020 kontrol listesinin 27 maddesi (alt maddeleriyle 42 satır), kılavuzun özgün İngilizce metniyle. Her madde makalenin ilgili bölümüne eşlenir ve bölümün durumuna göre öneri gösterilir: raporlanmış görünüyor (bölüm yazılmış, yer tutucu yok, maddenin anahtar ifadesi geçiyor), yer tutucu var, işareti bulunamadı, bölüm yazılmadı ya da makalede yeri yok (ör. raporlama yanlılığı, kanıtın kesinliği, finansman). Öneri karar değildir: her maddeyi siz işaretleyin, gerekirse yerini düzeltin. İndirilen liste sizin işaretlerinizle yazılır; dergiye gönderimde ek dosya olarak verilir.") }),
          el("div", { class: "rs-prep-run" }, apply, docx, csv, summary),
          el("div", { class: "rs-scroll" }, el("table", { class: "about-table rs-chk-table" },
            el("thead", {}, el("tr", {}, ...["#", "Konu", "Madde", "Öneri", "İşaret", "Yer", "Not"].map((h) => el("th", { text: t(h) })))),
            el("tbody", {}, ...trs))));
      };
      const initChk = () => {
        if (view.kind !== "review" || chkBody) return;
        chkBody = el("div", {}, el("p", { class: "hint", text: t("Yükleniyor…") }));
        const det = el("details", { class: "rs-wr-sec" }, el("summary", { text: t("PRISMA 2020 kontrol listesi") }), chkBody);
        det.addEventListener("toggle", async () => {
          if (!det.open) return;
          try { drawChk(await api(`/api/research/${pid}/writing/checklist`)); }
          catch (err) { fill(chkBody, el("p", { class: "msg err", text: err.message })); }
        });
        fill(chk, det);
      };
      let sig = "";
      const load = async () => {
        try {
          view = await api(`/api/research/${pid}/writing?refs=${refsN}`); drawHead(); initChk();
          if (view.kind === "original") {
            const ss = JSON.stringify([view.settings.study, (view.files || []).map((x) => x.id), view.task?.state, view.accessible]);
            if (ss !== studySig) { studySig = ss; drawStudy(); }
          }
          // bölümler yalnızca değişince yeniden çizilir (düzenlenen metin yoklamada kaybolmasın)
          const ns = view.sections.map((x) => `${x.key}:${x.status}:${x.updated_at}:${JSON.stringify(x.cite || "")}`).join("|") + (view.task?.state || "") + (view.cite_task?.state || "");
          if (ns !== sig) { sig = ns; drawSecs(); }
        }
        catch (err) { fill(head, el("p", { class: "msg err", text: err.message })); }
      };
      if (s.accessible || s.state !== "pending") load();
      else fill(head, el("p", { class: "hint", text: t("Önceki adımlar tamamlanınca açılır.") }));
      return { node, value: () => ({ note: note.value }) };
    },
  });
  FORMS.writing_original = FORMS.writing;   // 4.4.4 araştırma makalesi: aynı form, türü sunucudaki plan belirler
  // PRISMA 2020 akış şeması (SVG): belirleme → tarama → uygunluk → dahil
  // PRISMA 2020 akış şeması (veritabanı aramaları): sol kenarda aşama bantları (Identification / Screening /
  // Eligibility / Included), sayısı henüz belli olmayan kutular kesik çizgili ve "n = …". Metinler İngilizce (araştırma dili).
  function prismaFlow(p, proj) {
    const esc = (x) => String(x).replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");
    const steps = Object.fromEntries((proj?.steps || []).map((x) => [x.key, x]));
    const done = (k) => steps[k]?.state === "done";
    const known = {
      ident: !!p.identified?.total, removed: done("relations") || done("filter"), screen: done("relations"),
      screenEx: done("ta_screen"), sought: done("ta_screen"), notRet: done("fulltext"), assessed: done("fulltext"), ftEx: done("ft_screen"),
      included: done("ft_screen"),
    };
    // sayı yalnızca ilgili adım tamamlanınca (öncesinde güncel havuz geçici bir sayıdır: "…")
    const n = (v, k) => (known[k] ? `(n = ${nf.format(v || 0)})` : "(n = …)");
    const nr = (v, k) => (known[k] || v ? nf.format(v || 0) : "…");   // çıkarılanlar: kaydedilmiş karar varsa sayısı
    const BAND = 64, GAP = 18, BW = 320, RX = BAND + GAP + BW + 44, RW = 390, W = RX + RW + 16;
    const parts = [], bands = [];
    // uzun satırlar kutunun genişliğine göre kelime kelime kaydırılır (sağdaki sayıyla çakışmasın)
    const charW = (kind) => (kind === "s" ? 6.1 : kind === "h" || kind === "lb" ? 7.2 : 6.7);
    const wrap = (txt, kind, avail) => {
      const max = Math.max(8, Math.floor(avail / charW(kind)));
      if (txt.length <= max) return [txt];
      const lead = (txt.match(/^\s*(•\s*)?/) || [""])[0], out = [];
      let cur = "";
      for (const word of txt.slice(lead.length).split(/\s+/)) {
        const next = cur ? `${cur} ${word}` : word;
        if ((lead + next).length > max && cur) { out.push(cur); cur = word; } else cur = next;
      }
      if (cur) out.push(cur);
      return out.map((x, i) => (i === 0 ? lead + x : " ".repeat(lead.length + 2) + x));
    };
    const box = (x, y, w, lines, k, cls = "") => {
      const rows = [];
      lines.forEach((l, i) => {
        const [txt, kind] = Array.isArray(l) ? l : [l, i === 0 ? "h" : "c"];
        const right = Array.isArray(l) && l[2] != null ? String(l[2]) : null;
        const avail = w - 28 - (right ? right.length * charW(kind) + 12 : 0);
        const parts_ = wrap(String(txt), kind, avail);
        parts_.forEach((p_, j) => rows.push([p_, kind, j === parts_.length - 1 ? right : null]));
      });
      const h = 22 + rows.length * 16;
      const pend = k && !known[k] ? " pend" : "";
      parts.push(`<rect x="${x}" y="${y}" width="${w}" height="${h}" rx="8" class="bx ${cls}${pend}"/>`);
      rows.forEach(([txt, kind, right], i) => {
        const anchor = kind === "h" || kind === "c" ? "middle" : "start";
        const tx = anchor === "middle" ? x + w / 2 : x + 14;
        const r = right != null ? `<text x="${x + w - 14}" y="${y + 20 + i * 16}" class="t ${kind}" text-anchor="end">${esc(right)}</text>` : "";
        parts.push(`<text x="${tx}" y="${y + 20 + i * 16}" class="t ${kind}" text-anchor="${anchor}" xml:space="preserve">${esc(txt)}</text>${r}`);
      });
      return h;
    };
    const arrow = (x1, y1, x2, y2) => parts.push(`<line x1="${x1}" y1="${y1}" x2="${x2}" y2="${y2}" class="ar" marker-end="url(#ah)"/>`);
    const LX = BAND + GAP, MID = LX + BW / 2;
    let y = 16;
    // Identification
    const dbs = Object.entries(p.identified?.databases || {}).slice(0, 8);
    const y0 = y;
    const h1 = box(LX, y, BW, [["Records identified from databases", "h"], ...dbs.map(([k, v]) => [k, "l", `(n = ${nf.format(v)})`]),
      ["Total records identified", "lb", n(p.identified?.total, "ident").replace(/[()]/g, "")]], "ident");
    // aşamalar kullanıcının kurallarıyla (catalog.prisma_stages): taramadan önce yalnızca mükerrerler ve
    // arama kümesi işlemleri; geri çekilmiş, otomatik eleme, konu taraması ve başlık-özet dışlamaları Tarama aşamasında
    // taramadan önce çıkarılanlar kalem kalem (kullanıcının kuralları): mükerrer, geri çekilmiş, dil, ön baskı,
    // tarih, çalışma türü, yayın türü (üst veriyle / otomatik araçla)
    const REM_EN = { duplicates: "Duplicate records", retracted: "Retracted / correction / concern notices",
      language: "Language (not English)",
      preprints: "Preprints (published version available / preprint only)", date: "Outside the publication date range",
      format: "Publication type ineligible",
      search_sets: "Search-set operations (intersection / exclusion)", other: "Other reasons" };
    const remLines = [["Records removed before screening:", "h"], [n(p.removed_total ?? p.duplicates_removed, "removed"), "c"]];
    Object.entries(p.removed_before || { duplicates: p.duplicates_removed }).forEach(([k, v]) =>
      remLines.push([REM_EN[k] || k, "l", `(n = ${nf.format(v)})`]));
    const hr = box(RX, y, RW, remLines, "removed", "side");
    arrow(LX + BW, y + Math.min(h1, hr) / 2, RX, y + Math.min(h1, hr) / 2);
    y += Math.max(h1, hr) + 30;
    bands.push(["IDENTIFICATION", y0 - 6, y - 14, "b1"]);
    // Screening: başlık / özet ve üst veriyle yapılan bütün elemeler
    const y1 = y;
    arrow(MID, y - 30 + 0, MID, y);
    const hs = box(LX, y, BW, ["Records screened", n(p.records_screened ?? p.screened, "screen"),
      ["(title, abstract and metadata)", "c"]], "screen");
    const AUTO_EN = { year: "Outside the publication year range", language: "Language (confirmed)", format: "Publication type (reliable)",
      preprint: "Preprint only", notice: "Correction / retraction / concern notice", kw_include: "Keyword filter: inclusion terms absent",
      kw_exclude: "Keyword filter: exclusion terms present", retracted: "Retracted", types: "Publication type", citations: "Citation count",
    };
    const exLines = [["Records excluded", "h"], [n(p.screening_excluded ?? p.screen_excluded, "screenEx"), "c"]];
    exLines.push(["Topic-specific screening (secondary search)", "l", `(n = ${nr(p.topic_excluded, "screen")})`]);
    // 4.1.12: konu sorgusunun bütün nedenleri (eşleşmeyen, yalnızca başlıklı, hariç terimli, yapay zekâ kararı) tek satır
    const TOPIC_QUERY = new Set(["topic_nomatch", "topic_sparse", "topic_exclude", "topic_ai"]);
    const topicLines = {};
    Object.entries(p.topic_reasons || {}).forEach(([k, v]) => {
      const label = TOPIC_QUERY.has(k) ? "Topic query (title + abstract)" : (AUTO_EN[k] || reasonLabelEn("ta", k));
      topicLines[label] = (topicLines[label] || 0) + v;
    });
    Object.entries(topicLines).sort((a, b) => b[1] - a[1]).forEach(([label, v]) =>
      exLines.push([`   • ${label}`, "s", `(n = ${nf.format(v)})`]));
    // 4.3.2 B9: konu uygun değil / çalışma tipi uygun değil ayrı satırlar (4.1.11: "YZ destekli" eki yok)
    if (p.sim_excluded) exLines.push(["Topic not relevant", "l", `(n = ${nf.format(p.sim_topic_excluded ?? p.sim_excluded)})`]);
    if (p.sim_design_excluded) exLines.push(["Study type not eligible", "l", `(n = ${nf.format(p.sim_design_excluded)})`]);
    exLines.push(["Excluded on title and abstract", "l", `(n = ${nr(p.screen_excluded, "screenEx")})`]);
    Object.entries(p.screen_reasons || {}).slice(0, 5).forEach(([k, v]) =>
      exLines.push([`   • ${reasonLabelEn("ta", k)}`, "s", `(n = ${nf.format(v)})`]));
    const hx = box(RX, y, RW, exLines, "screenEx", "side");
    arrow(LX + BW, y + hs / 2, RX, y + hs / 2);
    y += Math.max(hs, hx) + 30;
    bands.push(["SCREENING", y1 - 6, y - 14, "b2"]);
    // Eligibility
    const y2 = y;
    arrow(MID, y - 30, MID, y);
    const hso = box(LX, y, BW, ["Reports sought for retrieval (full text)", n(p.sought, "sought")], "sought");
    const hnr = box(RX, y, RW, ["Reports not retrieved", n(p.not_retrieved, "notRet")], "notRet", "side");
    arrow(LX + BW, y + hso / 2, RX, y + hso / 2);
    y += Math.max(hso, hnr) + 30;
    arrow(MID, y - 30, MID, y);
    const ha = box(LX, y, BW, ["Full-text reports assessed for eligibility", n(p.assessed, "assessed")], "assessed");
    const ftReasons = Object.entries(p.ft_reasons || {}).slice(0, 7).map(([k, v]) => [`• ${reasonLabelEn("ft", k)}`, "s", `(n = ${nf.format(v)})`]);
    const hfe = box(RX, y, RW, [["Full-text reports excluded", "h"], [n(p.ft_excluded, "ftEx"), "c"], ...ftReasons], "ftEx", "side");
    arrow(LX + BW, y + ha / 2, RX, y + ha / 2);
    y += Math.max(ha, hfe) + 30;
    bands.push(["ELIGIBILITY", y2 - 6, y - 14, "b3"]);
    // Included
    const y3 = y;
    arrow(MID, y - 30, MID, y);
    const hi = box(LX, y, BW, [`Studies included in ${proj?.design === "meta" ? "the meta-analysis" : "the review"}`, n(p.included, "included")], "included", "inc");
    y += hi + 20;
    bands.push(["INCLUDED", y3 - 6, y - 8, "b4"]);
    // dikey bant yazısı bant yüksekliğine sığacak boyutta (kısa bantlarda küçülür)
    const bandSvg = bands.map(([label, a, b, cls]) => {
      const fs = Math.max(9, Math.min(13, (b - a - 14) / (label.length * 0.78)));
      const cx = 8 + (BAND - 8) / 2, cy = (a + b) / 2;
      return `<rect x="8" y="${a}" width="${BAND - 8}" height="${b - a}" rx="10" class="bd ${cls}"/>
<text x="${cx}" y="${cy}" class="bt" font-size="${fs.toFixed(1)}" text-anchor="middle" dominant-baseline="middle" transform="rotate(-90 ${cx} ${cy})">${label}</text>`;
    });
    const H = y + 8;
    return `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 ${W} ${H}" width="${W}" height="${H}" font-family="system-ui, -apple-system, Segoe UI, sans-serif" font-size="12.5">
<style>.bx{fill:#fff;stroke:#2f6f8f;stroke-width:1.3}.bx.ident{fill:#eef5fb}.bx.side{fill:#f7f9fb;stroke:#6b7f95}.bx.inc{fill:#e8f5ec;stroke:#2e7d4f}
.bx.pend{fill:#f4f4f5;stroke:#a1a1aa;stroke-dasharray:5 4}.t{fill:#1f2937}.t.h{font-weight:700}.t.lb{font-weight:700}.t.s{fill:#475569;font-size:11.5px}
.ar{stroke:#334155;stroke-width:1.4}.bd{stroke:none}.b1{fill:#1e5a8a}.b2{fill:#d9902a}.b3{fill:#6a4c93}.b4{fill:#2e7d4f}
.bt{fill:#fff;font-weight:700;letter-spacing:.06em}</style>
<defs><marker id="ah" markerWidth="9" markerHeight="9" refX="8" refY="4.5" orient="auto"><path d="M0,0 L9,4.5 L0,9 z" fill="#334155"/></marker></defs>
${bandSvg.join("\n")}
${parts.join("\n")}</svg>`;
  }
  // ⓘ açıklama simgesi: imleç üzerine gelince ya da odakta açılan kutu (sabit konum: kaydırılan / taşmayı gizleyen
  // bölmelerde kesilmez, ekran içinde kalır). label: ekran okuyucu adı, content: kutunun içeriği (düğüm ya da metin)
  function infoTip(label, ...content) {
    const pop = el("span", { class: "rs-info-pop", role: "tooltip", id: `rsInfo${Math.random().toString(36).slice(2, 9)}` }, ...content);
    const wrap = el("span", { class: "rs-info", tabindex: "0", "aria-describedby": pop.id, "aria-label": label },
      el("span", { class: "rs-info-icon", "aria-hidden": "true", text: "ⓘ" }), pop);
    const place = () => {
      const r = wrap.getBoundingClientRect(), w = Math.min(440, innerWidth - 32);
      pop.style.width = `${w}px`;
      pop.style.left = `${Math.max(16, Math.min(r.left + r.width / 2 - w / 2, innerWidth - w - 16))}px`;
      const below = r.bottom + 6, h = pop.offsetHeight || 320;
      pop.style.top = `${below + h > innerHeight - 8 && r.top - h - 6 > 8 ? r.top - h - 6 : below}px`;
    };
    wrap.addEventListener("mouseenter", place);
    wrap.addEventListener("focus", place);
    return wrap;
  }
  // PRISMA aşamalarının kuralları ve hangi adımın hangi aşamaya yazıldığı
  function prismaInfo() {
    return infoTip(t("PRISMA adımlarının kuralları"), el("b", { text: t("PRISMA adımları") }),
      el("ol", {}, ...(catalog.prisma_stages || []).map((x) => el("li", {},
        el("b", { text: t(x.title) }), ": ", t(x.desc),
        el("span", { class: "rs-info-steps", text: `${t("Bu aşamaya yazılan adımlar")}: ${x.steps.map((y) => t(y)).join(" · ")}` })))));
  }
  // PRISMA şemasında neden adları İngilizce (araştırma dili); bilinmeyen anahtar olduğu gibi
  function reasonLabelEn(stage, k) {
    if (String(k).startsWith("crit:")) return String(k).slice(5);
    const map = { off_topic: "Not relevant to the topic", population: "Wrong population", intervention: "Wrong intervention / exposure",
      comparison: "Wrong comparator", outcome: stage === "ft" ? "Wrong or unreported outcome" : "Wrong outcome", design: "Wrong study design",
      publication: "Wrong publication type", language: "Language", duplicate: "Another report of the same study",
      review_article: "Relevant review (classified separately)", data: "Insufficient data", not_retrieved: "Full text unavailable",
      other: "Other" };
    return map[k] || String(k).replace(/_/g, " ");
  }
  function prismaView(r) {
    const p = r.prisma || {};
    const svg = prismaFlow(p, project);
    const wrap = el("div", { class: "rs-prisma-svg" }); wrap.innerHTML = svg;
    const dl = el("button", { type: "button", class: "secondary small", text: t("SVG indir") });
    dl.addEventListener("click", () => downloadSvg(svg));
    const warn = (p.screen_undecided || p.ft_undecided) ? el("p", { class: "msg warn", text: t("Karar bekleyen eserler var; akış şeması eksik olabilir.") }) : null;
    const bars = (title, rows) => rows?.length ? el("div", { class: "rs-an" }, el("h4", { class: "wiz-sub", text: t(title) }),
      ...rows.map((x) => { const max = Math.max(...rows.map((y) => y.n)); return el("div", { class: "wf-row" },
        el("span", { class: "wf-label", text: String(x.value) }), el("span", { class: "wf-track" }, el("span", { class: "wf-bar", style: `width:${(x.n / max) * 100}%` })),
        el("span", { class: "wf-num", text: nf.format(x.n) })); })) : null;
    // 4.1.4 bilgi (akış şemasında yok): ilgili aşamanın altında
    const unc = p.info?.uncertain_total ? el("div", { class: "msg info rs-prisma-info" },
      el("b", { text: t("Tanımlama · h. Ön eleme (bilgi, akış şemasında yok):") }), " ",
      t(`Bilgisi kesin olmayan ${nf.format(p.info.uncertain_total)} eser dışlanmadı, dahil kaldı`), " (",
      Object.entries(p.info.uncertain).map(([k, v]) => `${t(catalog.screen_reasons[k] || k)}: ${nf.format(v)}`).join(" · "), "). ",
      t("Bu eserler başlık-özet taramasında değerlendirilir.")) : null;
    return el("div", {}, warn,
      el("div", { class: "rs-prep-run" }, prismaInfo(), dl, el("a", { class: "button-link ghost-link", href: `/api/research/${pid}/prisma.csv`, text: t("Sayıları CSV indir") }),
        el("a", { class: "button-link ghost-link", href: `/library?research_id=${pid}&research_included=1&from=prisma`, text: t("Dahil edilenleri Kütüphane'de göster →") })),
      wrap, unc,
      r.by_year ? el("h4", { class: "wiz-sub", text: t("Dahil edilen çalışmaların özeti") }) : null,
      bars("Yıllara göre", r.by_year), bars("Dergiler (ilk 10)", r.by_journal), bars("Yayın türü", r.by_type), bars("Veritabanı", r.by_source));
  }

  function prepForm(s, step) {
      const d = s.data || {};
      const subs = catalog.prep_subs.filter((x) => (catalog.step_subs[step] || []).includes(x.key));
      const skipped = new Set(d.skipped || []);
      const summary = el("p", { class: "rs-prep-sum" });
      const runAll = el("button", { type: "button", text: t("▶ Sırayla çalıştır") });
      const taskBox = el("div", { class: "msg", hidden: true });
      const connBox = el("div", { class: "msg warn", role: "status", hidden: true });
      const top = el("div", {}, bookLoader(t("Sayılar hesaplanıyor (büyük araştırmada birkaç saniye sürebilir)…")));
      const cards = el("div", { class: "rs-prep" }, bookLoader(t("Yükleniyor…")));
      // tek alt adımlı adımlarda (dil, mükerrer, ilişki) sıra düğmesi yok; kartta tek tarama düğmesi
      const single = subs.length === 1;
      const node = el("div", { class: "wiz-form" },
        el("h4", { class: "wiz-sub", text: t(single ? "Tarama" : "Adımlar") }), single ? null : summary,
        single ? null : el("div", { class: "rs-prep-run" }, runAll,
          el("span", { class: "hint", text: t("Tamamlanmamış ve atlanmamış adımları yukarıdan aşağıya sırayla çalıştırır; bir adım bitmeden sonraki başlamaz. Uygulamayı kapatsanız da kaldığı yerden sürer.") })),
        taskBox, connBox, cards,
        // h. ön elemede kartlar formun içinde (sonuç ölçütlerin altında); i. hafif tamamlamada veri durumu sağ bölmede
        step === "filter" ? null : step === "enrich_light" ? el("p", { class: "hint", text: t("Araştırmanın veri durumu (eksik özet, DOI, dil…) sağ bölmede, “Veri durumu” başlığında.") })
          : el("h4", { class: "wiz-sub", text: t("Sonuç") }), step === "filter" || step === "enrich_light" ? null : top);
      const STATE_TXT = { done: ["✓ Tamamlandı", "ok"], running: ["Sürüyor", "warn"], queued: ["Sırada", "todo"],
                          cancelled: ["Durduruldu", "warn"], error: ["Hata ile bitti", "err"], interrupted: ["Yarım kaldı", "warn"],
                          unknown: ["Durumu bilinmiyor", ""] };
      let timer = null, wasBusy = false, last = null;
      const start = async (list) => {
        if (s.state === "done" && !(await confirmDialog({ title: t("Adımı yeniden çalıştır"), confirmText: t("Çalıştır"),
          message: t("Bu adım tamamlanmış. Yeniden çalıştırınca adım taslağa döner ve sonraki tamamlanmış adımlar güncellenmeli olur.") }))) return;
        try {
          const res = await api(`/api/research/${pid}/prep/run`, { subs: list, step });
          toast("ok", t(`Başladı: ${res.subs.length} adım.`)); wasBusy = true;
          if (res.reopened) { render(); return; }
        } catch (err) { toast("err", err.message); }
        refresh();
      };
      runAll.addEventListener("click", () => {
        const todo = subs.map((x) => x.key).filter((k) => !skipped.has(k) && last?.runs?.[k]?.state !== "done");
        // hepsi tamamlanmışsa: atlanmamış tüm alt adımlar baştan (yeniden çalıştırma kuralları geçerli)
        start(todo.length ? todo : subs.map((x) => x.key).filter((k) => !skipped.has(k) || last?.runs?.[k]?.state === "done"));
      });
      const drawCards = (st) => {
        last = st;
        const busy = st.running || {};
        const anyBusy = Object.keys(busy).length > 0 || !!st.task;
        let ok = 0;
        cards.replaceChildren(...subs.map((x, n) => {
          const r = st.runs?.[x.key] || {};
          const run = busy[x.key];
          const state = r.state;
          const isSkipped = skipped.has(x.key) && state !== "done";
          if (state === "done" || isSkipped) ok++;
          const btn = el("button", { type: "button", class: single ? "small" : "secondary small",
                                     text: single ? (state === "done" ? t("Yeniden tara") : t("Taramayı başlat")) : state === "done" ? t("Yeniden çalıştır") : t("Çalıştır"),
                                     disabled: !s.accessible || anyBusy });
          btn.addEventListener("click", () => start([x.key]));
          const skip = el("button", { type: "button", class: "link", text: isSkipped ? t("Atlamayı geri al") : t("Atla"),
                                      hidden: state === "done" || state === "running" || state === "queued", disabled: !s.accessible });
          skip.addEventListener("click", () => { isSkipped ? skipped.delete(x.key) : skipped.add(x.key); drawCards(last); node.dispatchEvent(new Event("change")); });
          const [txt, cls] = isSkipped ? [t("Atlandı"), ""]
            : state === "done" && r.fresh ? [t("✓ Güncel (yapılacak iş yoktu)"), "ok"]
            : state ? [t(STATE_TXT[state]?.[0] || state), STATE_TXT[state]?.[1] || ""] : [t("Çalıştırılmadı"), "todo"];
          return el("div", { class: "rs-item rs-prep-item" + (state === "done" || isSkipped ? " ok" : "") },
            el("div", { class: "rs-item-main" }, el("span", { class: "rs-step-n", text: String(n + 1) }), el("b", { text: t(x.title) }),
              el("span", { class: `mini-tag ${cls}`, text: txt }),
              el("span", { class: "hint", text: [r.at && state !== "queued" && state !== "running" ? `${t("son çalıştırma:")} ${fmtDate(r.at)}` : "",
                                                 r.summary && state !== "running" ? r.summary : ""].filter(Boolean).join(" · ") || t("Yalnızca araştırmanın havuzundaki (dışlanmamış) eserler") }),
              run ? jobProgress(run, { label: run.stage }) : null),
            el("div", { class: "rs-item-act" }, skip, btn));
        }));
        const total = subs.length;
        runAll.disabled = !s.accessible || anyBusy;
        runAll.textContent = ok === total ? t("▶ Tümünü yeniden çalıştır") : t("▶ Sırayla çalıştır");
        summary.className = "rs-prep-sum " + (ok === total ? "ok" : "");
        summary.textContent = ok === total ? t("Tüm adımlar tamamlandı ya da atlandı; adımı tamamlayabilirsiniz.")
          : t(`${total} adımdan ${ok} tanesi tamamlandı ya da atlandı. Adımı tamamlamak için her adımı çalıştırın ya da “Atla” ile geçin. Önerilen sıra yukarıdan aşağıya.`);
        const other = Object.values(busy).find((b) => !st.task || b.task !== st.task.id);
        taskBox.hidden = !other;
        if (other) { taskBox.className = "msg warn"; taskBox.textContent = t(`Başka bir ön işlem işi sürüyor: ${other.label}. Bitince başlatabilirsiniz.`); }
        clearTimeout(timer);
        if (anyBusy) { wasBusy = true; timer = setTimeout(refresh, 2000); }
        else if (wasBusy) { wasBusy = false; timer = setTimeout(() => { refresh(); loadMetrics(); queueStats(); }, 1200); }
        else timer = setTimeout(refresh, 10000);   // boştayken de seyrek yokla (açılışta sürdürülen iş sonradan başlar)
        if (step === "dedup" || step === "relations") top.replaceChildren(resultPanel(step, st));
        else if (step === "language") top.replaceChildren(el("p", { class: "hint", text: t("fastText yalnızca kaynakta dili olmayan eserlere uygulanır; yapay zekâ önerileri ve geçerli dil kararı aşağıda.") }));
      };
      const refresh = () => {
        if (!node.isConnected && timer !== null) return;
        api(`/api/research/${pid}/prep`).then((st) => { connBox.hidden = true; drawCards(st); }).catch((err) => {
          // bağlantı kesildiyse (ör. uygulama yeniden başlıyor) kartlar korunur, birkaç saniyede bir yeniden denenir
          const offline = err instanceof TypeError;
          connBox.hidden = false;
          connBox.className = offline ? "msg warn" : "msg err";
          connBox.textContent = offline ? t("Sunucuya ulaşılamıyor (uygulama yeniden başlıyor olabilir); yeniden deneniyor…") : err.message;
          if (!last) cards.replaceChildren();
          clearTimeout(timer);
          timer = setTimeout(refresh, offline ? 4000 : 15000);
        });
      };
      const loadMetrics = () => null;   // veri durumu sağ bölmede (queueStats yeniler)
      refresh(); loadMetrics();
      return { node, value: () => ({ skipped: [...skipped] }) };
    }

  // k / l: son çalıştırmanın sonucu (otomatik bağlanan / onaylanan / havuzdan çıkarılan; kalan öneriler olduğu gibi)
  function resultPanel(step, st) {
    const n = (x) => nf.format(x || 0);
    const row = (label, v, cls) => el("tr", cls ? { class: cls } : {}, el("th", { text: t(label) }), el("td", { class: "num", text: n(v) }));
    if (step === "dedup") {   // 4.3.1: tam zenginleştirme, mükerrer (olasılık bantları), ön baskı
      const en = st.runs?.enrich_full?.result, d = st.runs?.duplicates?.result, p = st.runs?.preprints?.result;
      const ci = st.runs?.citations?.result;   // 4.4.13 OpenCitations atıf sayıları
      if (!en && !d && !p && !ci) return el("p", { class: "hint", text: t("Henüz çalıştırılmadı.") });
      const BAND_TXT = { high: "yüksek olasılık (≥ %95)", mid: "orta olasılık (%30–95)", low: "düşük olasılık (< %30)" };
      return el("div", {},
        el("table", { class: "about-table rs-metrics" }, el("tbody", {},
          ...(en ? [row("Tam zenginleştirmede denenen eser", en.done), row("Kimlikle birleşen eser", en.merged),
                    row("Yeni bilgilerle ön eleme ölçütlerine uymayan (havuzdan çıkarılan)", en.excluded)] : []),
          ...(d ? [row("Kesin eşleşip otomatik bağlanan mükerrer grup", d.linked), row("İncelenecek mükerrer öneri grubu", d.remaining),
                   ...Object.entries(d.bands || {}).map(([b, v]) => row(`   ${t(BAND_TXT[b] || b)}`, v, "sub"))] : []),
          ...(p ? [row("Kesin ön baskı ↔ yayımlanmış sürüm (otomatik onaylanan)", p.confirmed),
                   row("Havuzdan çıkarılan: yayımlanmış sürümü olan ön baskı", p.excluded?.preprint_published),
                   row("İncelenecek ön baskı önerisi", p.suggested)] : []),
          ...(ci ? [row("Atıf sayısı sorulan eser (OpenCitations)", ci.asked), row("Atıf sayısı güncellenen kayıt", ci.updated),
                    ...(ci.skipped ? [row("İş başına sınır yüzünden sonraki işe kalan eser", ci.skipped, "sub")] : [])] : []))),
        el("p", { class: "field-help", text: t("Kalan mükerrer önerileri karar beklemez: eserler ayrı kalır. Yüksek bandı topluca bağlayabilir, orta bandı yapay zekâya sorabilirsiniz. Ön eleme ölçütleriyle çıkarılanlar PRISMA'da ön elemenin satırlarında, ön baskılar mükerrer kayıt satırında sayılır.") }));
    }
    const r = st.runs?.relations?.result;
    if (!r) return el("p", { class: "hint", text: t("Henüz çalıştırılmadı.") });
    return el("div", {},
      el("table", { class: "about-table rs-metrics" }, el("tbody", {},
        row("Kesin ilişki (otomatik onaylanan)", r.confirmed),
        row("Havuzdan çıkarılan: geri çekilmiş", r.excluded?.retracted),
        row("Havuzdan çıkarılan: geri çekilmeden önce yayımlanmış ilişkili yayın", r.excluded?.retracted_related),
        row("Havuzda kalan: geri çekildikten sonra yayımlanmış ilişkili yayın", r.retracted_related?.kept_after, "sub"),
        row("Havuzda kalan: tarihi karşılaştırılamayan ilişkili yayın", r.retracted_related?.unknown, "sub"),
        row("Çözülemeyen kalıntı (incelenecek öneri)", r.suggested))),
      retractedKept(r.retracted_related),
      el("p", { class: "field-help", text: t("Havuzdan çıkarılanlar PRISMA'da ayrı sayılır. Onaylanmamış öneriler sonraki adımları etkilemez; yapay zekâ yalnızca bu kalıntıya sorulur. Ön baskı ↔ yayımlanmış sürüm eşleşmesi k. adımında.") }),
      el("p", {}, el("a", { href: `/relations?research_id=${pid}`, text: t("İlişkiler sayfasını aç (tüm ilişkiler, Retraction Watch) →") })));
  }

  // 4.4.11 geri çekilmiş yayınla ilişkili olup havuzda kalanlar (sonra yayımlanmış ya da tarihi karşılaştırılamayan)
  function retractedKept(x) {
    const items = x?.kept || [];
    if (!items.length) return null;
    const why = { after: "geri çekildikten sonra yayımlanmış", unknown: "tarih karşılaştırılamıyor" };
    return el("details", { class: "rs-samples" },
      el("summary", { text: t("Geri çekilmiş yayınla ilişkili, havuzda kalan yayınlar") + ` (${nf.format(items.length)})` }),
      el("p", { class: "hint", text: t("Bunlar otomatik çıkarılmaz; gerekirse “Eser kararlarını aç” penceresinden dışlayabilirsiniz.") }),
      el("ul", {}, ...items.map((w) => el("li", {}, el("span", { class: "mini-tag", text: t(why[w.verdict] || w.verdict) }), " ",
        el("span", { class: "rs-title", text: w.title || `#${w.work_id}` }), w.year ? el("span", { class: "hint", text: ` (${w.year})` }) : null,
        w.retracted_on ? el("span", { class: "hint", text: ` · ${t("geri çekilme")}: ${w.retracted_on}` }) : null))));
  }

  function screenTable(r, live) {
    const n = (x) => nf.format(x || 0);
    const rows = Object.entries(r.reasons || {}).map(([k, v]) => el("tr", {}, el("th", { text: t(catalog.screen_reasons[k] || k) }), el("td", { text: n(v) })));
    const sum = el("table", { class: "about-table rs-merge-sum" }, el("tbody", {},
      el("tr", {}, el("th", { text: t("Elemeye giren eserler") }), el("td", { text: n(r.total) })),
      ...rows,
      r.overridden_include ? el("tr", {}, el("th", { text: t("Elle dahil edilen") }), el("td", { text: n(r.overridden_include) })) : null,
      r.overridden_exclude ? el("tr", {}, el("th", { text: t("Elle dışlanan") }), el("td", { text: n(r.overridden_exclude) })) : null,
      el("tr", {}, el("th", { text: t("Dışlanan eserler") }), el("td", { text: n(r.excluded) })),
      el("tr", { class: "rs-final" }, el("th", { text: t("Kalan eserler") }), el("td", { text: n(r.included) }))));
    const warn = (r.running || []).length ? el("p", { class: "msg warn", text: t("Süren ön işlem işi var:") + " " + r.running.join(", ") }) : null;
    const review = r.review_total ? uncertainNote(r) : null;
    const samples = live && (r.samples || []).length ? el("details", { class: "rs-samples" },
      el("summary", { text: t(`Örnek dışlananlar (${r.samples.length})`) }),
      el("ul", {}, ...r.samples.map((x) => el("li", {}, el("span", { class: "mini-tag", text: t(catalog.screen_reasons[x.reason] || x.reason) }), " ",
        el("span", { class: "rs-title", text: x.title || `#${x.id}` }), x.year ? el("span", { class: "hint", text: ` (${x.year})` }) : null)))) : null;
    return el("div", {}, warn, waterfallChart(r), review, sum, samples);
  }
  // 4.1.4 Bilgisi kesin olmayan eserler: dışlanmaz, dahil kalır; karar isteğe bağlıdır (o. Son düzeltmeler ya da Eser
  // kararlarını aç > Bilgisi kesin olmayan); karar verilmezse başlık-özet taramasında değerlendirilir
  function uncertainNote(r) {
    const n = (x) => nf.format(x || 0);
    return el("div", { class: "msg info rs-review-note" },
      el("b", { text: t(`Bilgisi kesin olmayan ${n(r.review_total)} eser havuzda kalır (dahil).`) }), " ",
      Object.entries(r.review || {}).map(([k, v]) => `${t(catalog.screen_reasons[k] || k)}: ${n(v)}`).join(" · "), ". ",
      t("Bu eserler dışlanmaz; karar vermeniz gerekmez. İsterseniz o. Son düzeltmelerde ya da (adım tamamlandıktan sonra) Eser kararlarını aç penceresinin “Bilgisi kesin olmayan” sekmesinde dahil edebilir ya da dışlayabilirsiniz; karar vermezseniz başlık-özet taramasında değerlendirilir."));
  }
  // Şelale: ölçütler sırasıyla uygulanınca her basamakta kalan eser (PRISMA için basamak sayıları)
  function waterfallChart(r) {
    const steps = r.steps || [];
    if (!r.total || !steps.length) return null;
    const pct = (x) => `${Math.max(0, Math.min(100, (x / r.total) * 100))}%`;
    const row = (label, remaining, removed, cls = "") => el("div", { class: "wf-row " + cls },
      el("span", { class: "wf-label", text: label }),
      el("span", { class: "wf-track" }, el("span", { class: "wf-bar", style: `width:${pct(remaining)}` }),
        removed ? el("span", { class: "wf-cut", style: `width:${pct(removed)}` }) : null),
      el("span", { class: "wf-num" }, el("b", { text: nf.format(remaining) }), removed ? el("span", { class: "hint", text: ` −${nf.format(removed)}` }) : ""));
    // 3.1.3: satır adı uygulanan ölçüttür (o ölçüte uymadığı için çıkarılanlar); çubuklar aynı ölçekte (elemeye giren = tam)
    return el("div", {}, el("p", { class: "hint wf-legend", text: t("Her satırda o ölçüt uygulandıktan sonra kalan eser sayısı (çubuk) ve o ölçüt nedeniyle çıkarılanlar (kırmızı, −). Çubuklar aynı ölçektedir: tam çubuk elemeye giren eser sayısıdır.") }),
      el("div", { class: "wf", role: "img", "aria-label": t("Ölçütlere göre sırayla kalan eserler") },
      row(t("Elemeye giren"), r.total, 0, "wf-start"),
      ...steps.map((x) => row(t(catalog.screen_reasons[x.reason] || x.reason), x.remaining, x.removed)),
      (r.overridden_include || r.overridden_exclude) ? row(t("Elle kararlardan sonra"), r.included, 0, "wf-end") : null));
  }
  // o. Son düzeltmeler: ön elemede yılı / türü kesin olmayan (dahil kalan) eserler için elle karar; anahtar kelime
  // taramasında havuzda kalan kısmi / bilgisiz eşleşmeler
  function reviewBox() {
    const auto = project.steps.find((x) => x.key === "filter");
    if (!auto?.applicable || !["done", "stale"].includes(auto.state)) return null;
    const box = el("div", { class: "rs-decisions" });
    decisionList(box, "review");
    const topic = project.steps.find((x) => x.key === "topic_screen");
    let topicBox = null;
    if (["done", "stale"].includes(topic?.state) && topic.data?.counts?.review_total) {
      const tb = el("div", { class: "rs-decisions" });
      decisionList(tb, "review", "topic");
      topicBox = el("div", {}, el("h4", { class: "wiz-sub", text: t("Anahtar kelime taramasında havuzda kalan kısmi eşleşmeler") }),
        el("p", { class: "field-help", text: t("Özeti olmadığı için anahtar kelimelerle kesin değerlendirilemeyen (bazı kavram grupları eşleşen ya da bilgisiz) eserler havuzda kaldı. İsterseniz burada dahil edin ya da dışlayın; karar vermezseniz başlık-özet taramasında değerlendirilir.") }), tb);
    }
    // 4.2.2 öncesi tamamlanan n. adımında yalnızca başlığı olan, eşiğin altındaki eserler elle karara kalıyordu (neden
    // review_sim); adım yeniden tamamlanınca bu liste boşalır (yeni kuralda 2. aşamanın eşiğiyle karar verilir)
    const sim = project.steps.find((x) => x.key === "topic_ai");
    let simBox = null;
    if (["done", "stale"].includes(sim?.state) && sim.data?.counts?.review) {
      const sb = el("div", { class: "rs-decisions" });
      decisionList(sb, "review", "sim");
      simBox = el("div", {}, el("h4", { class: "wiz-sub", text: t("Konu benzerliğinde elle karara bırakılanlar") }),
        el("p", { class: "field-help", text: t("Konu benzerliği eşiğin altında kalan ama yalnızca başlığı olduğu için dışlanmayan eserler havuzda kaldı. İsterseniz burada dahil edin ya da dışlayın; karar vermezseniz başlık-özet taramasında değerlendirilir.") }), sb);
    }
    const rv = auto.data?.counts?.review || {};
    return el("div", {}, topicBox, simBox, el("h4", { class: "wiz-sub", text: t("Ön elemede bilgisi kesin olmayan eserler") }),
      el("p", { class: "field-help", text: [t("Ön elemede yılı ya da yayın türü kesin olmadığı için dışlanmayan eserler havuzda (dahil) kaldı. İsterseniz burada dahil edin ya da dışlayın; karar vermezseniz başlık-özet taramasında değerlendirilir."),
        Object.entries(rv).map(([k, v]) => `${t(catalog.screen_reasons[k] || k)}: ${nf.format(v)}`).join(" · ")].filter(Boolean).join(" ") }),
      box);
  }
  function decisionList(box, initial = "exclude", stage = "auto") {
    let decision = initial, page = 1;
    const tabs = el("div", { class: "chk-row" });
    const body = el("div", { class: "rs-linked" });
    const pager = el("div", { class: "rs-pager" });
    box.replaceChildren(tabs, body, pager);
    const load = async () => {
      tabs.replaceChildren(...[["exclude", "Dışlananlar"], ["review", "Bilgisi kesin olmayan"], ["include", "Dahil edilenler"]].map(([k, l]) => {
        const b = el("button", { type: "button", class: k === decision ? "small" : "secondary small", text: t(l), "aria-pressed": String(k === decision) });
        b.addEventListener("click", () => { decision = k; page = 1; load(); });
        return b;
      }));
      let r;
      const q = decision === "review" ? "review=true" : `decision=${decision}`;
      try { r = await api(`/api/research/${pid}/decisions?stage=${stage}&${q}&page=${page}&page_size=25`); }
      catch (err) { body.replaceChildren(el("p", { class: "msg err", text: err.message })); return; }
      if (!r.items.length) body.replaceChildren(el("p", { class: "empty-note", text: t("Kayıt yok.") }));
      else body.replaceChildren(...r.items.map((x) => {
        const act = async (what) => {
          try { await api(`/api/research/${pid}/decisions`, { record_ids: [x.record_id], stage, decision: what }); toast("ok", t("Karar kaydedildi.")); render(); if (box.closest("dialog")) load(); }
          catch (err) { toast("err", err.message); }
        };
        const flip = el("button", { type: "button", class: "secondary small", text: x.decision === "exclude" ? t("Dahil et") : t("Dışla") });
        flip.addEventListener("click", () => act(x.decision === "exclude" ? "include" : "exclude"));
        const reset = x.by_user ? el("button", { type: "button", class: "link", text: t("Otomatik karara dön") }) : null;
        reset?.addEventListener("click", () => act("reset"));
        return el("div", { class: "rs-item" },
          el("div", { class: "rs-item-main" },
            x.reason ? el("span", { class: "mini-tag" + (x.by_user ? " ok" : ""), text: x.by_user ? t("elle") : t(catalog.screen_reasons[x.reason] || x.reason) }) : null,
            el("a", { class: "rs-title", href: `/library?record=${x.record_id}`, text: x.title || `#${x.record_id}` }),
            el("span", { class: "hint", text: [x.year, x.language?.toUpperCase(), x.type_label, x.doi].filter(Boolean).join(" · ") })),
          el("div", { class: "rs-item-act" }, reset, flip));
      }));
      const pages = Math.ceil(r.total / r.page_size);
      const prev = el("button", { type: "button", class: "secondary small", text: "‹", disabled: page <= 1 });
      const next = el("button", { type: "button", class: "secondary small", text: "›", disabled: page >= pages });
      prev.addEventListener("click", () => { page--; load(); });
      next.addEventListener("click", () => { page++; load(); });
      pager.replaceChildren(...(pages > 1 ? [prev, el("span", { class: "hint", text: `${page} / ${pages} · ${nf.format(r.total)}` }), next]
        : [el("span", { class: "hint", text: t(`${nf.format(r.total)} eser`) })]));
    };
    load();
  }

  // eser kararları açılır pencerede (adım ekranında yer kaplamasın)
  function decisionDialog(title, initial, stage) {
    const box = el("div", { class: "rs-decisions" });
    const close = el("button", { type: "button", class: "ghost small", text: t("Kapat"), autofocus: true });
    const dlg = el("dialog", { class: "ai-rec-dialog rs-decision-dialog", "aria-label": title },
      el("div", { class: "ai-rec-head" }, el("h3", { text: title }), close), box);
    close.addEventListener("click", () => dlg.close());
    dlg.addEventListener("close", () => dlg.remove());
    dlg.addEventListener("click", (e) => { if (e.target === dlg) dlg.close(); });
    document.body.append(dlg); dlg.showModal();
    decisionList(box, initial, stage);
  }

  function mergeTable(c) {
    const n = (x) => (x == null ? "—" : nf.format(x));
    const per = el("table", { class: "about-table an-table rs-merge-table" },
      el("thead", {}, el("tr", {}, ...["Küme", "Rol", "Kayıt", "Eser", "Yalnızca bunda", "Sonuçta"].map((h) => el("th", { text: t(h) })))),
      el("tbody", {}, ...(c.sources || []).map((x) => el("tr", {}, el("td", { text: t(x.label) }), el("td", { text: t(ROLE_LABEL[x.role]) }),
        el("td", { text: n(x.records) }), el("td", { text: n(x.works) }), el("td", { text: n(x.unique) }), el("td", { text: n(x.in_final) })))));
    const db = Object.entries(c.by_database || {}).map(([k, v]) => `${k}: ${nf.format(v)}`).join(" · ");
    const line = (label, v, cls = "") => el("tr", { class: cls }, el("th", { text: t(label) }), el("td", { text: n(v) }));
    const sum = el("table", { class: "about-table rs-merge-sum" }, el("tbody", {},
      line("Tanımlanan kayıtlar (birleşimdeki kümeler)", c.identified),
      db ? el("tr", {}, el("th", { text: t("Veritabanına göre") }), el("td", { text: db })) : null,
      line("Çıkarılan mükerrer kayıtlar", c.duplicates_removed),
      line("Tekil eserler", c.union_works),
      c.removed_by_intersect ? line("Kesişimle çıkarılan", c.removed_by_intersect) : null,
      c.removed_by_exclude ? line("Farkla çıkarılan", c.removed_by_exclude) : null,
      line("Araştırmanın eserleri", c.final_works, "rs-final")));
    const warn = (c.running || []).length ? el("p", { class: "msg warn", text: t("Süren arama var; bitince birleştirin:") + " " + c.running.join(", ") }) : null;
    return el("div", {}, warn, el("div", { class: "rs-scroll" }, per), sum);
  }

  // research.build_query ile aynı: grup içi OR, gruplar AND; çok kelimeli terim tırnağa alınır
  function buildQuery(groups) {
    const quote = (x) => { x = x.trim(); return !x || x.startsWith('"') || !/\s/.test(x) ? x : `"${x}"`; };
    return groups.map((g) => [...new Set(g.terms.split("\n").map(quote).filter(Boolean))])
      .filter((ts) => ts.length).map((ts) => ts.length === 1 ? ts[0] : `(${ts.join(" OR ")})`).join(" AND ");
  }
  function choice(name, value, label, desc, checked, onPick) {
    const input = el("input", { type: "radio", name, value, checked });
    input.addEventListener("change", onPick);
    return el("label", { class: "choice" + (checked ? " on" : "") }, input,
      el("span", {}, el("b", { text: label }), desc ? el("span", { class: "hint", text: desc }) : null));
  }
  // İki eksenli tür seçimi (yayın türü / çalışma türü): sets[incKey] dahil, sets[excKey] hariç (aynı tür ikisinde
  // birden olamaz); c. protokol ve h. ön eleme formlarında
  function axisEditor(sets, title, help, vocab, groups, incKey, excKey, onChange = null) {
    const box = el("details", { class: "wiz-types" + (sets[incKey].size || sets[excKey].size ? " has" : "") });
    const draw = () => {
      const summary = `${t(title)} — ${t("dahil")}: ${sets[incKey].size ? nf.format(sets[incKey].size) : t("hepsi")}, ${t("hariç")}: ${nf.format(sets[excKey].size)}`;
      const byGroup = {};
      for (const x of vocab) (byGroup[x.group] ||= []).push(x);
      box.classList.toggle("has", !!(sets[incKey].size || sets[excKey].size));
      box.replaceChildren(el("summary", { text: summary }), help ? el("p", { class: "field-help", text: t(help) }) : "",
        el("table", { class: "about-table rs-axis" },
          el("thead", {}, el("tr", {}, el("th", { text: "" }), el("th", { text: t("Dahil et") }), el("th", { text: t("Hariç tut") }))),
          el("tbody", {}, ...Object.entries(byGroup).flatMap(([g, xs]) => [
            el("tr", { class: "rs-axis-group" }, el("th", { colspan: 3, text: t(groups[g] || g) })),
            ...xs.map((x) => {
              const mk = (key, other) => {
                const cb = el("input", { type: "checkbox", checked: sets[key].has(x.key), "aria-label": `${t(x.label)}: ${t(key.endsWith("include") ? "Dahil et" : "Hariç tut")}` });
                cb.addEventListener("change", () => {
                  if (cb.checked) { sets[key].add(x.key); sets[other].delete(x.key); } else sets[key].delete(x.key);
                  draw(); box.open = true; box.dispatchEvent(new Event("change", { bubbles: true })); onChange?.();
                });
                return el("td", { class: "num" }, cb);
              };
              return el("tr", {}, el("td", { text: t(x.label) }), mk(incKey, excKey), mk(excKey, incKey));
            })]))));
    };
    draw();
    box.redraw = draw;
    return box;
  }
  function checkbox(label, checked, onChange, title) {
    const input = el("input", { type: "checkbox", checked });
    input.addEventListener("change", () => onChange(input.checked));
    return el("label", { class: "chk", title: title || null }, input, label);
  }
  // İngilizce kutusu işaretli ve kilitli (varsayılan dil)
  const recLangName = (code) => { try { return new Intl.DisplayNames([LOCALE], { type: "language" }).of(code); } catch { return code; } };

  // Protokol özeti (a–d): tamamlanan ya da taslak kararların okunur özeti
  function protocolCard(steps) {
    const get = (k) => steps.find((s) => s.key === k)?.data || {};
    const tp = get("topic"), q = get("question"), kw = get("keywords");
    if (!tp.topic && !q.question && !kw.query) return null;
    const rows = [];
    const row = (label, value) => { if (value) rows.push(el("tr", {}, el("th", { text: t(label) }), el("td", { text: value }))); };
    row("Tür", project.kind ? kindLabel(project) : "");
    row("Konu", tp.topic); row("Başlık", tp.title); row("Amaç", tp.aim); row("Araştırma sorusu", q.question);
    for (const [k, [label]] of Object.entries(PICOTS_LABELS)) row(label, q[k]);
    row("Dahil etme ölçütleri", (q.inclusion || []).join(" · "));
    row("Hariç tutma ölçütleri", (q.exclusion || []).join(" · "));
    if (q.year_from || q.year_to) row("Yıl aralığı", `${q.year_from || "…"}–${q.year_to || "…"}`);
    row("Yayın dili", (q.languages || []).map((x) => x.toUpperCase()).join(", "));
    const nm = (keys, vocab) => (keys || []).map((k) => t(vocab.find((y) => y.key === k)?.label || k)).join(", ");
    row("Yayın türü: dahil", nm(q.formats_include, catalog.formats)); row("Yayın türü: hariç", nm(q.formats_exclude, catalog.formats));
    row("Çalışma türü: dahil", nm(q.designs_include, catalog.designs)); row("Çalışma türü: hariç", nm(q.designs_exclude, catalog.designs));
    row("Ek ölçütler", [q.exclude_retracted !== false ? t("geri çekilmişler hariç") : "", q.exclude_preprints ? t("yalnızca ön baskılar hariç") : ""]
      .filter(Boolean).join(" · "));
    row("Arama sorgusu", kw.query);
    const linked = steps.find((x) => x.key === "search")?.linked || [];
    row("Bağlı aramalar", linked.filter((x) => !x.missing).map((x) => t(x.label)).join(" · "));
    const mc = get("merge").counts;
    if (mc?.final_works != null) row("Araştırmanın eserleri", nf.format(mc.final_works));
    const sc = get("filter").counts;
    if (sc?.total != null) row("Ön elemeden sonra kalan", `${nf.format(sc.included)} / ${nf.format(sc.total)}`);
    return el("details", { class: "card wiz-protocol" }, el("summary", { text: t("Protokol özeti") }),
      el("table", { class: "about-table" }, el("tbody", {}, ...rows)));
  }

  function historyBox(events) {
    if (!events?.length) return null;
    const title = (k) => t(project.steps.find((s) => s.key === k)?.title || k || "");
    const text = (e) => ({
      created: t("Araştırma oluşturuldu"), renamed: t(`Adı değiştirildi: ${e.data?.to || ""}`),
      completed: `${title(e.step)}: ${t("tamamlandı")}`, changed: `${title(e.step)}: ${t("karar değişti")}`,
      stale: `${title(e.step)}: ${t("karar değişti; güncellenmeli:")} ${(Array.isArray(e.data?.steps) ? e.data.steps : []).map(title).join(", ")}`,
      linked: t(`${KIND_LABEL[e.data?.kind] || ""} #${e.data?.id || ""} araştırmaya bağlandı`),
      merge_restore: `${title(e.step)}: ` + t(`${e.data?.version || ""}. sürüme dönüldü (+${e.data?.added || 0} / −${e.data?.removed || 0} eser)`),
      refresh: t(`Bağlı aramalar yeniden indirildi: ${(e.data?.items || []).filter((x) => ["started", "queued"].includes(x.status)).map((x) => x.label).join(", ") || "—"}`),
      reopened: `${title(e.step)}: ${t("yeniden taslağa döndü (sonuçlar değişecek)")}`,
      restarted: `${title(e.step)}: ${t("araştırma bu adımdan yeniden başlatıldı")} (${t(`${e.data?.decisions || 0} karar silindi`)})`,
      migrated: t("Yayın kaynağı seçimi adımı bağlı aramalardan dolduruldu (yeni sürüm)"),
      prep_start: `${t("Adım başlatıldı:")} ${(e.data?.subs || []).map((k) => t(catalog.prep_subs.find((x) => x.key === k)?.title || k)).join(", ")}`,
      prep_done: `${t(catalog.prep_subs.find((x) => x.key === e.data?.sub)?.title || e.data?.sub || "")} · ${t(({ done: "tamamlandı", cancelled: "durduruldu", error: "hata" })[e.data?.status] || e.data?.status || "")}${e.data?.summary ? " (" + e.data.summary + ")" : ""}`,
      prep_run: `${t(catalog.prep_subs.find((x) => x.key === e.data?.sub)?.title || e.data?.sub || "")} ${t("başlatıldı")}`,
      gold: t(`Altın set kaydedildi: ${e.data?.n || 0} eser`),
      leak_sample: `${title(e.step)}: ` + t(`kaçak denetimi örneklemi çekildi (${e.data?.n || 0} / ${e.data?.candidates || 0} eleme adayı)`),
      ai_leak_terms: `${title(e.step)}: ` + t(`kaçan ${e.data?.records || 0} eserden yapay zekâ terim önerisi (${e.data?.terms || 0} terim; ${e.data?.model || ""})`),
      ai_suggest: `${title(e.step)}: ` + t(`yapay zekâ önerileri hazırlandı (${e.data?.n || 0} eser; ${e.data?.model || ""})`),
      relations_confirm: `${title(e.step)}: ` + t(`${e.data?.n || 0} ilişki önerisi onaylandı`),
      relations_dismiss: `${title(e.step)}: ` + t(`${e.data?.n || 0} ilişki önerisi reddedildi`),
      decision: `${title(e.step)}: ` + t(`${e.data?.n || 0} eser için elle karar (${({ include: "dahil", exclude: "dışla", reset: "otomatiğe dön" })[e.data?.decision] || ""})`),
    })[e.action] || e.action;
    return el("details", { class: "study-history" }, el("summary", { text: t("Karar geçmişi") }),
      el("ul", {}, ...events.slice(0, 50).map((e) => el("li", { text: `${fmtDate(e.at)} · ${text(e)}` }))));
  }

  // 4.0.1 araştırmayı bu adımdan yeniden başlat: adım ve sonrakiler ilk hâline döner (sunucu: restart_plan)
  function restartButton(s) {
    const b = el("button", { type: "button", class: "link danger-link", text: t("↺ Bu adımdan yeniden başlat") });
    b.addEventListener("click", async () => {
      if (!(await leaveOk())) return;
      if (!(await confirmDialog({ title: t("Bu adımdan yeniden başlat"), danger: true, confirmText: t("Evet, yeniden başlat"),
        message: t(`${s.letter}. ${t(s.title)} ve sonraki bütün adımlar ilk hâline dönecek: bu adımlardaki seçimler, eleme kararları, araştırmanın eser listesi, konu benzerliği puanları, yapay zekâ önerileri ve yüklenen tam metin dosyaları silinir. Protokol (a–d), Kütüphane'deki kayıtlar ve karar geçmişi korunur. Bu işlem geri alınamaz.`) }))) return;
      b.disabled = true;
      try {
        const res = await api(`/api/research/${pid}/restart`, { step: s.key });
        toast("ok", t(`Araştırma ${s.letter}. adımdan yeniden başlatıldı: ${res.restarted.decisions} karar silindi.`));
        stepKey = s.key; dirty = false; loadList(); render(res);
      } catch (err) { b.disabled = false; toast("err", err.message); }
    });
    return b;
  }

  async function renameProject() {
    const name = el("input", { id: "rpName", maxlength: 200, value: project.name });
    if (!(await confirmDialog({ title: t("Adını değiştir"), message: "", confirmText: t("Kaydet"),
      extra: el("div", { class: "field" }, el("label", { for: "rpName", text: t("Ad") }), name) }))) return;
    if (!name.value.trim()) return;
    try { const res = await api(`/api/research/${pid}`, { name: name.value.trim() }, "PUT"); loadList(); render(res); }
    catch (err) { toast("err", err.message); }
  }
  async function deleteProject() {
    if (!(await confirmDialog({ title: t("Araştırmayı sil"), danger: true, confirmText: t("Evet, sil"),
      message: t(`“${project.name}” araştırması, adım kararları ve geçmişiyle birlikte silinecek. Kütüphane'deki kayıtlar silinmez.`) }))) return;
    try {
      await api(`/api/research/${pid}`, null, "DELETE");
      pid = null; stepKey = null; project = null; setUrl(); loadList();
      $("statsPane").replaceChildren(); $("stepNavBox").replaceChildren(); sideExtra.replaceChildren();
      $("projectView").replaceChildren(el("p", { class: "empty-note", text: t("Araştırma silindi.") }));
    } catch (err) { toast("err", err.message); }
  }
  $("newProject").addEventListener("click", async () => {
    if (!(await leaveOk())) return;
    const name = el("input", { id: "npName", maxlength: 200, placeholder: t("Örn. Sepsiste yapay zekâ derlemesi") });
    if (!(await confirmDialog({ title: t("Yeni araştırma"), confirmText: t("Oluştur"),
      message: t("Araştırmaya bir ad verin; ilk adımda türünü seçeceksiniz."),
      extra: el("div", { class: "field" }, el("label", { for: "npName", text: t("Ad") }), name) }))) return;
    if (!name.value.trim()) return toast("err", t("Araştırmanın adını yazın."));
    try { const r = await api("/api/research", { name: name.value.trim() }); openProject(r.id); }
    catch (err) { toast("err", err.message); }
  });
  window.addEventListener("beforeunload", (e) => { if (dirty) { e.preventDefault(); e.returnValue = ""; } });

  (async () => {
    try { catalog = await api("/api/research/catalog"); }
    catch (err) { $("projectView").replaceChildren(el("p", { class: "msg err", text: err.message })); return; }
    if (!pid) { try { pid = Number(localStorage.getItem(LAST)) || null; } catch {} }
    await loadList();
    if (pid) render();
  })();
})();
