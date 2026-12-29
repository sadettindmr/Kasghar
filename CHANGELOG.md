# Changelog / Sürüm notları

## 4.6.0 — 2026-12-29

- **Access change / Erişim değişikliği:** the application now answers only to `localhost` / `127.0.0.1`; requests under another name (e.g. your computer's IP address from another device) get a 403 error. If you use it that way, start the container with `-e KASGHAR_ALLOWED_HOSTS=name1,name2` and set an access password. / Uygulama artık yalnızca `localhost` / `127.0.0.1` adıyla açılır; başka bir adla (ör. başka bir cihazdan bilgisayarın IP adresiyle) gelen istekler 403 alır. Böyle kullanıyorsanız kapsayıcıyı `-e KASGHAR_ALLOWED_HOSTS=ad1,ad2` ile başlatın ve erişim parolası ayarlayın.
- **Security / Güvenlik:** optional access password (Admin > Settings > Access and security), protection against writing requests sent by other websites, security headers, upgraded dependencies. / İsteğe bağlı erişim parolası (Admin > Ayarlar > Erişim ve güvenlik), başka web sitelerinin gönderdiği yazan isteklere karşı koruma, güvenlik başlıkları, yükseltilmiş bağımlılıklar.
- **AI in the Library / Kütüphane'de yapay zekâ:** structured summary of a work with verbatim quotes, data extraction from selected works (CSV), a short report with numbered citations; quotes and numbers are checked by code. / Eserin birebir alıntılı yapılandırılmış özeti, seçilen eserlerden veri çıkarımı (CSV), numaralı atıflı kısa rapor; alıntılar ve sayılar kodla denetlenir.
- **Search in your own words / Sohbetle arama:** describe what you are looking for and AI fills in the literature scan form; you review it and start the search. / Ne aradığınızı yazın, yapay zekâ literatür taraması formunu doldursun; siz denetleyip aramayı başlatırsınız.
- **Translation / Çeviri:** titles and abstracts can be translated into Turkish; the original is kept and you can switch between the two. / Başlık ve özetler Türkçeye çevrilebilir; özgün metin korunur, ikisi arasında geçiş yapılır.
- **Semantic search / Anlamsal arama:** find works by meaning and list similar works, within an index you build from the works you choose. / Anlam benzerliğiyle arama ve benzer eserler; seçtiğiniz eserlerle kurduğunuz dizin içinde.
- **Speed / Hız:** Library text searches are much faster in large databases; `abstract:` and `keyword:` searches use a search index built once in Admin > Maintenance > Search index, and match whole words (English stems) instead of parts of words. / Büyük veritabanlarında Kütüphane'de metin araması çok daha hızlı; `abstract:` ve `keyword:` aramaları Admin > Bakım > Arama dizini'nde bir kez kurulan dizini kullanır ve kelime parçası yerine kelimeyle (İngilizce kök) eşleşir.
- **Duplicate records / Mükerrer kayıtlar:** after one full scan, only new and changed records can be scanned; faster scanning for common surnames. / Bir tam taramadan sonra yalnızca yeni ve değişen kayıtlar taranabilir; yaygın soyadlarında daha hızlı tarama.
- **Reliability / Güvenilirlik:** a background task that fails while starting ends with an error instead of staying "running". / Başlarken hata veren arka plan görevi "çalışıyor" durumunda kalmaz, hata ile biter.

## 4.5.0 — 2026-12-25

- **4.5 line / 4.5 hattı:** includes all 4.4.x changes since 4.4.4. / 4.4.4'ten sonraki bütün 4.4.x değişikliklerini içerir.
- **Risk of bias (step ü) / Yanlılık riski (ü. adımı):** PROBAST and PROBAST+AI assessment per study; AI suggests answers to the signalling questions with verbatim quotes, up to several models per study, applied only by you. / Çalışma başına PROBAST ve PROBAST+AI değerlendirmesi; yapay zekâ sinyal sorularına birebir alıntıyla cevap önerir, çalışma başına birden çok model, yalnızca siz uygularsınız.
- **Second reviewer / İkinci değerlendirici:** blind, independent second screening in title-abstract (p) and full-text (s) screening, agreement (kappa) and a list of disagreements to resolve. / Başlık-özet (p) ve tam metin (s) taramasında kör, bağımsız ikinci değerlendirme; uyum (kappa) ve çözülecek uyuşmazlıklar listesi.
- **Article writing (step z) / Makale yazımı (z. adımı):** citation check (does the source support the sentence?), PRISMA 2020 checklist, figures for reviews and research articles. / Atıf denetimi (kaynak cümleyi destekliyor mu?), PRISMA 2020 kontrol listesi, derleme ve araştırma makalesi için şekiller.
- **Research workflow / Araştırma akışı:** linked searches can be refreshed from the research (f), merge history with undo (g), guidance and fairer classifier metrics in topic similarity (n), retraction-related publications rule (l), language decision in step m with the Language detection consensus view. / Bağlı aramalar araştırmadan güncellenir (f), geri alınabilir birleştirme geçmişi (g), konu benzerliğinde (n) yol gösterme ve daha adil sınıflandırıcı ölçümü, geri çekilen yayınla ilişkili yayınlar kuralı (l), m. adımında Dil tespiti uzlaşı görünümüyle dil kararı.
- **Citations / Atıflar:** OpenCitations Index as a second source in the citation network and for updating citation counts. / Atıf ağında ve atıf sayılarının güncellenmesinde ikinci kaynak olarak OpenCitations Index.
- **Data quality / Veri kalitesi:** data quality report (Library > Tools, Research > Data status); review of publication type mapping with AI type suggestions for uncertain works. / Veri kalitesi raporu (Kütüphane > Araçlar, Araştırmalar > Veri durumu); yayın türü eşlemesinin gözden geçirilmesi, türü belirsiz eserlere yapay zekâ tür önerisi.
- **Language detection / Dil tespiti:** result tabs redesigned to filter by tool consensus and decide in bulk with one or two clicks; decision history. / Sonuç sekmeleri araçların uzlaşısına göre süzüp bir–iki tıkla toplu karar verecek biçimde yeniden tasarlandı; karar geçmişi.
- **AI suggestions / Yapay zekâ önerileri:** all suggestions matching a filter can be approved or rejected at once; a stopped AI task can be resumed. / Süzgece uyan bütün öneriler tek onayla onaylanır ya da reddedilir; durdurulan yapay zekâ görevi sürdürülebilir.
- **Speed / Hız:** much faster Library list (index-friendly sorting, deep pages), persistent and exact caches for duplicates, relations, filter counts and preprocessing, faster title-abstract screening, automatic table maintenance after research checkpoints; source wait times survive reinstalls. / Kütüphane listesi çok daha hızlı (dizine uygun sıralama, derin sayfalar); mükerrer kayıtlar, ilişkiler, filtre sayımları ve ön işlem için kalıcı ve kesin önbellekler; daha hızlı başlık-özet taraması; araştırma kontrol noktalarından sonra kendiliğinden tablo bakımı; kaynakların bekleme bilgisi yeniden kurulumda kaybolmaz.
- **Admin:** the menu has three groups (Settings, Data, Maintenance), a breadcrumb and more readable pages. / Menü üç başlıkta (Ayarlar, Veri, Bakım), konum satırı ve daha okunur sayfalar.

## 4.4.4 — 2026-12-15

- **Research article writing (step z, original studies) / Araştırma makalesi yazımı (z. adımı, özgün çalışmalar):** you choose a reporting guideline (STROBE, TRIPOD+AI or CONSORT); its items are both the study data form and the Methods / Results subsections. Statistical outputs and tables are added as CSV / TSV or text files and assigned to a subsection: CSV files go into the article as tables, text files are given to the model as information. AI writes methods and results only from your study data and the introduction and discussion from the selected sources (base articles first); numbers not in the study data are flagged under the section. Every section is a draft you edit and approve; Word (.docx) and Markdown export as in review writing. / Bir raporlama kılavuzu seçersiniz (STROBE, TRIPOD+AI ya da CONSORT); maddeleri hem çalışma verisi formu hem de Methods / Results alt başlıklarıdır. İstatistik çıktıları ve tablolar CSV / TSV ya da metin dosyası olarak eklenip bir alt başlığa atanır: CSV makaleye tablo olarak girer, metin dosyası modele bilgi olarak verilir. Yapay zekâ yöntem ve bulguları yalnızca çalışma verinizden, giriş ve tartışmayı seçilen kaynaklardan (önce base makaleler) yazar; çalışma verisinde olmayan sayılar bölümün altında işaretlenir. Her bölüm taslaktır, düzenler ve onaylarsınız; Word (.docx) ve Markdown çıktısı derlemedeki gibidir.
- **Base articles (step x) / Base makaleler (x. adımı):** now available for original studies too. / Artık özgün çalışmalarda da açık.

## 4.4.3 — 2026-12-15

Includes 4.4.1 and 4.4.2. / 4.4.1 ve 4.4.2'yi içerir.

- **Data extraction (step u) / Veri çıkarımı (u. adımı):** an editable CHARMS form (or a general form) for each included study; values are entered manually or extracted by up to three AI models from the full text with verbatim quotes, checked by code (quote in the text, numbers in the quote), compared side by side and accepted in bulk with undo; CSV export. / Dahil edilen her çalışma için düzenlenebilir CHARMS formu (ya da genel form); değerler elle girilir ya da en çok üç yapay zekâ modeliyle tam metinden birebir alıntıyla çıkarılır, kodla denetlenir (alıntı metinde, sayılar alıntıda), yan yana karşılaştırılır ve geri alınabilir toplu kabulle alınır; CSV.
- **Reference pool (step v) / Referans havuzu (v. adımı):** included studies plus sources added from topic-related reviews, research works ranked by topic similarity or the Library, each with a role and a note; export (BibTeX, RIS…) and formatted bibliography (APA, Vancouver…). / Dahil edilen çalışmalar ile konuyla ilgili derlemelerden, konu benzerliğine göre sıralı araştırma eserlerinden ya da Kütüphane'den eklenen kaynaklar, rol ve notla; dışa aktarma (BibTeX, RIS…) ve biçimlendirilmiş kaynakça (APA, Vancouver…).
- **Missing full texts (step w) / Eksik tam metinler (w. adımı):** sources in the reference pool without a full text are listed; PDFs chosen as a folder or files (or a scanned folder) are matched by DOI, PMID / PMCID and title; unmatched files can get an AI suggestion, linked only on your approval; sources that cannot be found are marked "Not accessible". / Referans havuzunda tam metni olmayan kaynaklar listelenir; klasör ya da dosya olarak seçilen (ya da taranan klasördeki) PDF'ler DOI, PMID / PMCID ve başlıkla eşleşir; eşleşmeyen dosyalara yapay zekâ önerisi alınabilir, yalnızca onayınızla bağlanır; bulunamayan kaynaklar "Erişilemedi" işaretlenir.
- **Base articles (step x) / Base makaleler (x. adımı):** PDFs of the key articles a review is based on are added (existing record by DOI or a new record from the PDF) and become priority sources for writing. / Derlemenin dayandığı temel makalelerin PDF'leri eklenir (DOI ile mevcut kayıt ya da PDF'ten yeni kayıt) ve yazımda öncelikli kaynak olur.
- **Source scores (step y) / Kaynak puanları (y. adımı):** each source gets a 0–100 score from topic relevance (embedding similarity) and importance (citations per year, recency); sources can be pinned as "Always use" or "Do not use". / Her kaynak konuya yakınlık (gömme benzerliği) ve önemden (yıllık atıf, yenilik) 0–100 puan alır; kaynaklar "Her zaman kullan" ya da "Kullanma" olarak sabitlenebilir.
- **Review article writing (step z) / Derleme makalesi yazımı (z. adımı):** you choose the number of references and the citation style before writing; AI drafts the sections (Abstract, Introduction, Methods 2a–2i, Results 3a–3h, Discussion, Conclusions) only from the research data and the numbered reference list; citation numbers not in the list are removed by code and unknown facts are left as placeholders. Every section is a draft you edit and approve. Tables (PRISMA flow, study characteristics, model performance) are built from the extracted data; Word (.docx) and Markdown export renumbers citations by first appearance. Research article writing is planned. / Yazımdan önce kaynak sayısını ve kaynakça biçimini seçersiniz; yapay zekâ bölümleri (Abstract, Introduction, Methods 2a–2i, Results 3a–3h, Discussion, Conclusions) yalnızca araştırmanın verileri ve numaralı kaynak listesinden taslak olarak yazar; listede olmayan atıf numaraları kodla silinir, bilinmeyen bilgiler yer tutucuyla bırakılır. Her bölüm taslaktır; düzenler ve onaylarsınız. Tablolar (PRISMA akışı, çalışmaların özellikleri, model performansı) çıkarılan verilerden kurulur; Word (.docx) ve Markdown çıktısında atıflar ilk geçişe göre yeniden numaralanır. Araştırma makalesi yazımı sonra gelecek.

## 4.4.0 — 2026-12-14

- **4.4 line / 4.4 hattı:** includes all 4.3.x changes; all phases of the v4 review workflow are complete. / Bütün 4.3.x değişikliklerini içerir; v4 araştırma akışının bütün fazları tamamlandı.
- **Full enrichment and duplicates (step k) / Tam zenginleştirme ve mükerrer kayıtlar (k. adımı):** works still missing data are queried in all sources and the pre-screening criteria are re-applied; duplicate suggestions come in probability bands, and preprint ↔ published version matching moved here. / Eksik bilgili eserler bütün kaynaklarda sorgulanır ve ön eleme ölçütleri yeniden uygulanır; mükerrer önerileri olasılık bantlarında gelir, ön baskı ↔ yayımlanmış sürüm eşleşmesi bu adıma taşındı.
- **Related records (step l) / İlişkili kayıtlar (l. adımı):** only correction, retraction and concern notices; AI is asked only about the unresolved residue. / Yalnızca düzeltme, geri çekme ve endişe bildirimleri; yapay zekâ yalnızca çözülemeyen kalıntıya sorulur.
- **Topic similarity (step n) / Konu benzerliği (n. adımı):** works near the threshold are judged by a language model per PICOS element and study type with verbatim quotes; a validation sample estimates recall with a confidence interval and suggests a threshold; an optional classifier is trained on your labels. Excluded works leave the working table (checkpoint B); PRISMA has separate "Topic not relevant" and "Study type not eligible" lines. / Eşiğe yakın eserler PICOS öğesi ve çalışma tipi başına, birebir alıntıyla dil modeline sorulur; doğrulama örneklemi duyarlılığı güven aralığıyla tahmin edip eşik önerir; isteğe bağlı sınıflandırıcı işaretlerinizle eğitilir. Dışlananlar çalışma tablosundan çıkar (kontrol noktası B); PRISMA'da "Konu uygun değil" ve "Çalışma tipi uygun değil" ayrı satırlar.
- **Frozen pool versions (step o) / Havuzun dondurulmuş sürümleri (o. adımı):** completing the step saves the pool as a dated version; title-abstract screening shows it and warns if the pool changed later. / Adım tamamlanınca havuz tarihli sürüm olarak saklanır; başlık-özet taraması bunu gösterir, havuz sonradan değiştiyse uyarır.
- **Active learning in title-abstract screening (step p) / Başlık-özet taramasında aktif öğrenme (p. adımı):** works are ordered most-likely-relevant first by a model retrained after each decision; a stopping rule (consecutive exclusions, gold set found) lets you exclude the rest with confirmation. AI suggestions act as a second reviewer (agreement and kappa shown) and are no longer applied in bulk. / Eserler her kararla yeniden eğitilen bir modelle en olası ilgili önce sıralanır; durma kuralı (ardışık Hariç kararları, altın setin bulunması) sağlanınca kalanlar onayla dışlanabilir. Yapay zekâ önerileri ikinci gözden geçirendir (uyum ve kappa gösterilir), artık toplu uygulanmaz.
- **Incremental processing / Artımlı işleme:** adding a search later no longer restarts the later steps; new works go only through the steps they are behind on, with a preview and a single confirmation. / Sonradan arama eklemek sonraki adımları yeniden başlatmaz; yeni eserler önizleme ve tek onayla yalnızca geride kaldıkları adımlardan geçer.

## 4.3.0 — 2026-12-13

- **4.3 line / 4.3 hattı:** includes all 4.2.x changes. / Bütün 4.2.x değişikliklerini içerir.
- **Language detection page / Dil tespiti sayfası:** tabs for scanning, scanned, included and excluded works, each with search, filter and bulk or single decisions. / Tarama, taranan, dahil edilen ve dışlanan eserler için sekmeler; her birinde arama, süzgeç ve toplu ya da tek tek karar.
- **Topic similarity in two stages / Konu benzerliği iki aşamada:** works with an abstract (title + abstract) and works with a title only are scored and thresholded separately. Works without a score or that cannot be assessed stay in the pool. / Özeti olan (başlık + özet) ve yalnızca başlığı olan eserler ayrı puanlanır, eşikleri ayrı seçilir. Puanı olmayan ya da değerlendirilemeyen eserler havuzda kalır.
- **Combined similarity score / Birleşik benzerlik puanı:** the topic text, each PICOS element and the keyword score of the concept groups are ranked within the stage and averaged; cosine-only scoring remains an option. Scores must be recomputed once (stored vectors are reused). / Konu metni, her PICOS öğesi ve kavram gruplarının kelime puanı aşama içinde sıraya çevrilip ortalanır; yalnızca kosinüs seçeneği duruyor. Puanlar bir kez yeniden hesaplanmalı (saklı vektörler kullanılır).
- **Gold set in topic similarity / Konu benzerliğinde altın set:** gold set works below the threshold are shown and kept in the pool by default. / Eşiğin altında kalan altın set eserleri gösterilir ve varsayılan olarak havuzda tutulur.
- **AI suggestions in full-text screening / Tam metin taramasında yapay zekâ önerisi:** the most relevant full-text passages are judged per criterion with verbatim quotes; the suggestion is made by code and applied only by the user. / Tam metnin en ilgili bölümleri ölçüt başına, birebir alıntıyla değerlendirilir; öneriyi kod verir, yalnızca kullanıcı uygular.
- **Embedding robustness / Gömmede dayanıklılık:** a text the provider rejects no longer stops the job; it is skipped and left unscored. / Sağlayıcının reddettiği bir metin artık işi durdurmaz; atlanır ve puansız kalır.

## 4.2.0 — 2026-12-11

- **4.2 line / 4.2 hattı:** includes all 4.1.x changes. / Bütün 4.1.x değişikliklerini içerir.
- **Built-in language models / Yerleşik dil modelleri:** scanning with MillID or Lingua now shows a progress bar; the scan button no longer flickers. / MillID ya da Lingua ile taramada ilerleme çubuğu görünür; tarama düğmesi artık belirip kaybolmuyor.

## 4.1.13 — 2026-12-11

- **PRISMA by criterion / PRISMA ölçüte göre:** each exclusion criterion is a single line in the diagram; later-stage exclusions for the same criterion (publication type, language, duplicates) are added to that line and leave the later boxes. / Her eleme ölçütü şemada tek satır; sonraki aşamalarda aynı ölçütle yapılan dışlamalar (yayın türü, dil, mükerrer) o satıra eklenir ve sonraki kutulara girmez.
- **Faster / Daha hızlı:** the language detection page and the PRISMA diagram open much faster; PRISMA counts are refreshed when the counting rule changes. / Dil tespiti sayfası ve PRISMA şeması çok daha hızlı açılır; sayım kuralı değişince PRISMA sayıları yenilenir.

## 4.1.12 — 2026-12-11

- **Language models / Dil modelleri (Admin > Settings > AI > Task routing):** the three columns of the language decision row are Model 1, 2, 3; built-in MillID and Lingua can also be chosen there and run from the language detection page. / Dil kararı satırının üç sütunu Model 1, 2, 3'tür; yerleşik MillID ve Lingua da burada seçilebilir ve Dil tespiti sayfasından çalıştırılabilir.
- **PRISMA:** works with only preprint records are counted on the preprint line (not publication type); the topic query lines are merged into "Topic query (title + abstract)". / Yalnızca ön baskı kaydı olan eserler ön baskı satırında sayılır (yayın türünde değil); konu sorgusu satırları "Topic query (title + abstract)" satırında birleşti.

## 4.1.11 — 2026-12-11

- **Language detection / Dil tespiti:** source language, fastText, MillID, Lingua and up to three AI models side by side per work, each with its own score (probability or model statement). / Kaynaktan gelen dil, fastText, MillID, Lingua ve en çok üç yapay zekâ modeli eser başına yan yana, her biri kendi yüzdesiyle (olasılık ya da model beyanı).
- **New offline models / Yeni çevrimdışı modeller:** MillID and Lingua are included in the image (no internet needed); the image is about 250 MB larger. / MillID ve Lingua imaja eklendi (internet gerekmez); imaj ~250 MB büyüdü.
- **Filter and bulk decision / Süzgeç ve toplu karar:** a fixed-schema filter (plain text can be turned into it by AI, selection only), select all matching, save as the valid language for all records of the work, undo the last bulk action. In a research, works saved with a non-English language leave the pool and appear on the PRISMA language line. / Sabit şemalı süzgeç (düz metin yapay zekâyla buna çevrilir, yalnızca seçim), süzgece uyan tümünü seçme, eserin bütün kayıtlarına geçerli dil olarak kaydetme, son toplu işlemi geri alma. Araştırmada İngilizce dışı kaydedilen eserler havuzdan çıkar, PRISMA'da dil satırına eklenir.

## 4.1.10 — 2026-12-10

- **Relation scan / İlişki taraması:** each pair of works is suggested in one direction only (preprint → published, otherwise the earlier one first); existing two-way title suggestions are reduced to one on the next scan. Confirmed, dismissed and source relations are kept. / Her eser çifti için tek yön önerilir (ön baskı → yayımlanmış, değilse önce yayımlanan); var olan iki yönlü başlık önerileri sonraki taramada teke indirilir. Onaylanan, reddedilen ve kaynak ilişkileri korunur.
- **Research wizard / Araştırma sihirbazı:** *k. Duplicate records* and *l. Related records* have review lists for the suggestions in the research pool: act on each one, on selected ones or on all of them (with a confirmation). / *k. Mükerrer kayıtlar* ve *l. İlişkili kayıtlar* adımlarında araştırma havuzundaki öneriler için inceleme listesi: öneriler tek tek, seçilerek ya da hepsi birden (onay penceresiyle) işlenir.
- **AI suggestions / YZ önerileri:** in the AI panels, suggestions can be selected and applied one by one; *j. Keyword screening* and *p. Title and abstract screening* have a window to review suggestions filtered by decision and confidence. Nothing is applied without the user's confirmation. / YZ panellerinde öneriler seçilip tek tek uygulanabilir; *j. Anahtar kelime taraması* ve *p. Başlık ve özet taraması*nda önerileri karara ve güvene göre süzülmüş incelemek için pencere. Kullanıcı onaylamadan hiçbir şey uygulanmaz.

## 4.1.9 — 2026-12-10

- **Relations page / İlişkiler sayfası:** confirming or dismissing a suggestion is much faster; new **Confirm all** button (respects the search box). Two-way suggestions between the same works no longer show as empty groups. / Öneri onaylama / reddetme çok hızlandı; yeni **Tümünü onayla** düğmesi (arama kutusuna uyar). Aynı eserler arasındaki iki yönlü öneriler artık boş grup olarak görünmüyor.

## 4.1.8 — 2026-12-07

- **License / Lisans:** Kasghar is now open source under the MIT License (previously PolyForm Noncommercial 1.0.0); commercial use is allowed. / Kasghar artık MIT Lisansı ile açık kaynak (önce PolyForm Noncommercial 1.0.0); ticari kullanım serbest.

## 4.1.7 — 2026-12-07

- **Background jobs / Arka plan işleri:** during abstract completion in step *i.* the About window no longer shows the same job twice. / *i.* adımındaki özet tamamlama sürerken Hakkında penceresinde aynı iş iki kez görünmüyor.

## 4.1.6 — 2026-12-06

- **Research wizard / Araştırma sihirbazı:** a busy indicator appears while the confirmation counts of *h. Pre-screening* and *j. Keyword screening* are computed, and the same computation is not run twice. / *h. Ön eleme* ve *j. Anahtar kelime taraması*nda onay sayıları hesaplanırken bekleme göstergesi çıkar; aynı hesap iki kez yapılmaz.

## 4.1.5 — 2026-12-06

- **j. Keyword screening / Anahtar kelime taraması:** works without abstract and without any concept in the title can be ranked by similarity to the research topic (embedding model); the leak check sample can be sent to a large local model for a second opinion; new terms can be suggested from relevant works the screening missed (only terms that really occur in them). AI opinions are not decisions; the user confirms. / Özeti olmayan ve başlığında kavram geçmeyen eserler konuya benzerliğe göre sıralanabilir; kaçak denetimi örneklemi ikinci görüş için büyük yerel modele sorulabilir; kaçan ilgili eserlerden yeni terim önerilir (yalnızca bu eserlerde geçen terimler). YZ görüşü karar değildir, onay kullanıcıdadır.

## 4.1.4 — 2026-12-06

- **j. Keyword screening (AI assisted) / Anahtar kelime taraması (YZ destekli):** replaces the old topic search: concept groups from *d. Keywords* are searched in each work's title and abstract; works are classed as full / partial / none / uninformative. Term counts, AI term suggestions, AI suggestions for partial matches (exclusion needs a verbatim quote), a leak check sample and checkpoint A with gold set control. / Eski konu taramasının yerini alır: *d. Anahtar kelimeler*deki kavram grupları başlık ve özette aranır; eserler tam / kısmi / yok / bilgisiz sınıflanır. Terim sayıları, YZ terim önerisi, kısmi eşleşmelere YZ önerisi (dışlama birebir alıntı ister), kaçak denetimi örneklemi ve altın set denetimli kontrol noktası A.
- **Faster / Daha hızlı:** opening a large research and its side panel is much faster. / Büyük bir araştırmanın ve sağ bölmenin açılması çok hızlandı.

## 4.1.3 — 2026-12-06

- **Progress / İlerleme:** all running jobs use one progress bar with elapsed and remaining time; the remaining time is estimated the same way everywhere and is more stable. / Bütün işler geçen ve kalan süreli tek ilerleme çubuğunu kullanır; kalan süre her yerde aynı ve daha kararlı hesaplanır.

## 4.1.2 — 2026-12-06

- **Research wizard / Araştırma sihirbazı:** new step order with **h. Pre-screening** (retractions, year, language, publication type, preprints; uncertain works are not excluded; a confirmation with counts and gold set control) and **i. Light completion** (abstracts for works without one, identifiers, merging works with the same identifier). Later steps work on the smaller pool. / Yeni adım sırası: **h. Ön eleme** (geri çekilenler, yıl, dil, yayın türü, ön baskılar; bilgisi kesin olmayan eser dışlanmaz; sayılı ve altın set denetimli onay) ve **i. Hafif tamamlama** (özeti olmayan eserlere özet, kimlikler, aynı kimlikli eserlerin birleşmesi). Sonraki adımlar küçülmüş havuzla çalışır.

## 4.1.1 — 2026-12-06

- **Gold set / Altın set:** a list of DOIs / PMIDs that must be in the research; their status (in pool, excluded at which step, missing) is shown and checked at each step. / Araştırmaya girmesi gereken eserlerin DOI / PMID listesi; durumları (havuzda, hangi adımda dışlandı, yok) gösterilir ve adımlarda denetlenir.
- **AI layer / YZ katmanı:** AI answers follow a fixed schema with per-criterion judgements and quotes, confidence bands, a cache, and an optional higher-tier model and second reviewer. / YZ yanıtları sabit şemaya, ölçüt başına yargı ve alıntıya uyar; güven bandı, önbellek, isteğe bağlı üst kademe model ve ikinci hakem.

## 4.1.0 — 2026-12-06

- **Research pool / Araştırma havuzu:** the pool of each research (works not excluded at any step) is now kept up to date as decisions are made; the *Research pool* filter in the Library and the pool count no longer need to recalculate. / Her araştırmanın havuzu kararlar verildikçe güncel tutulur; Kütüphane'deki *Araştırma havuzu* süzgeci ve havuz sayısı yeniden hesaplama beklemez.

## 4.0.3 — 2026-12-06

- **AI model suggestions / YZ model önerisi (Admin > Settings > AI > Task routing):** each task shows a recommended local Ollama model for this computer; the detected hardware and installed models are shown above the table, and the computer's memory can be corrected. / Her görevin yanında bu bilgisayara uygun yerel Ollama modeli önerilir; okunan donanım ve yüklü modeller tablonun üstünde gösterilir, bilgisayarın belleği düzeltilebilir.
- **Check AI decisions / YZ kararlarını kontrol edin:** a note appears wherever AI produces suggestions, decisions or text. / YZ'nin öneri, karar ya da metin ürettiği her yerde kontrol notu çıkar.
- **Research wizard / Araştırma sihirbazı:** the search query limit is now 1,000 characters and AI keyword suggestions are fitted to it; the note field in *e. Source selection* was removed; the research status panel no longer shows "null". / Arama sorgusu sınırı 1.000 karakter, YZ önerisi sınıra sığdırılır; *e. Yayın kaynağı seçimi*'ndeki not alanı kaldırıldı; araştırma durumu panelinde "null" yazısı düzeltildi.

## 4.0.2 — 2026-12-05

- **Maintenance / Bakım:** the old backup and restore API endpoints that the interface no longer used were removed; use Admin > Backup. / Arayüzün artık kullanmadığı eski yedekleme ve geri yükleme API uçları kaldırıldı; Admin > Yedekleme kullanılır.

## 4.0.1 — 2026-12-05

- **Source code / Kaynak kod:** the source code is now published in this repository, one commit per release (see README > Source code). / Kaynak kod artık bu depoda, her sürüm bir commit olarak yayımlanıyor (README > Kaynak kod).
- **Research wizard / Araştırma sihirbazı:** *↺ Restart from this step* returns a step and all later steps to their initial state (choices, screening decisions, the research's list of works, scores, AI suggestions, uploaded files); the protocol, the Library and the decision history are kept. / *↺ Bu adımdan yeniden başlat* bir adımı ve sonraki bütün adımları ilk hâline döndürür (seçimler, eleme kararları, araştırmanın eser listesi, puanlar, yapay zekâ önerileri, yüklenen dosyalar); protokol, Kütüphane ve karar geçmişi korunur.

## 3.2.2 — 2026-11-29

- **Backups / Yedekleme (Admin > Backup):** backups of large libraries can now be downloaded: the backup runs in the background with progress, appears in a list on the server and is downloaded by the browser directly to disk. Restoring uploads the file once and runs in the background with progress; no safety backup is taken on an empty (new) installation. / Büyük kütüphanelerin yedeği artık indirilebiliyor: yedek arka planda ilerlemeyle alınır, sunucudaki listede görünür ve tarayıcı doğrudan diske indirir. Geri yükleme dosyayı bir kez yükler, arka planda ilerlemeyle çalışır; boş (yeni) kurulumda güvenlik yedeği alınmaz.

## 3.2.1 — 2026-11-29

- **Faster export / Hızlı dışa aktarma:** exports are written in chunks with bounded memory; the whole library of ~1.3 million works now exports in minutes. Output is unchanged. / Dışa aktarma parça parça ve sınırlı bellekle yapılır; ~1,3 milyon eserlik kütüphane dakikalar içinde çıkar. Çıktı değişmedi.
- **Large backups / Büyük yedekler:** restoring a backup no longer loads whole tables into memory, so large libraries can be moved to another computer (Admin > Backup). / Geri yükleme tabloları belleğe almaz; büyük kütüphaneler başka bilgisayara taşınabilir (Admin > Yedekleme).
- The Library hides works excluded as unsupported language by default; this is why its count can be slightly lower than the literature search. / Kütüphane desteklenmeyen dil olarak dışlanan eserleri varsayılan olarak gizler; sayısı bu yüzden literatür taramasındakinden biraz az görünebilir.

## 3.2.0 — 2026-11-29

- **Research wizard / Araştırma sihirbazı:** new step *n. Topic similarity (AI)*: works are compared with the research question using an embedding model (e.g. bge-m3 in Ollama); works below a threshold you choose are excluded only after your confirmation and counted in PRISMA. / Yeni *n. Konu benzerliği (yapay zekâ)* adımı: eserler gömme modeliyle (ör. Ollama'da bge-m3) araştırma sorusuyla karşılaştırılır; seçtiğiniz eşiğin altındakiler yalnızca onayınızla dışlanır ve PRISMA'da sayılır.
- **Works, not records / Eser başına çalışma:** excluded works never enter later steps; the topic search index, language detection and AI language suggestions work once per work (fewer AI requests, faster index). / Dışlanan eser sonraki adımlara girmez; konu arama dizini, dil tespiti ve dilde yapay zekâ önerileri eser başına çalışır (daha az istek, daha hızlı dizin).
- **Research pool filter / Araştırma havuzu süzgeci:** the Library can show and export exactly the works in a research's current pool. / Kütüphane bir araştırmanın o anki havuzundaki eserleri gösterip dışa aktarabilir.
- **Faster on large libraries / Büyük kütüphanelerde hız:** duplicate and relation scans, language step, AI suggestion panels (minutes instead of tens of minutes on ~2 million records); preparation stages shown in progress bars. / Mükerrer ve ilişki taraması, dil adımı ve yapay zekâ panelleri hızlandı; hazırlık aşamaları ilerleme çubuklarında yazar.
- **Literature search / Literatür taraması:** keywords and search query moved into the protocol; PRISMA report improvements and AI-written report text; OpenAlex budget handling. / Anahtar kelimeler protokole taşındı; PRISMA raporu ve yapay zekâyla rapor metni; OpenAlex bütçe yönetimi.
- Update: back up first (Admin > Backup). After the first start, some indexes are built in the background for a few minutes. / Güncellemeden önce yedek alın; ilk açılışta bazı dizinler birkaç dakika arka planda kurulur.

## 3.0.0 — 2026-11-24

First public release. / İlk herkese açık sürüm.

- Single image with embedded PostgreSQL, `linux/amd64` and `linux/arm64`. / Gömülü PostgreSQL'li tek imaj.
- Literature search across nine sources, library, research wizard (PRISMA), citation network, search analysis. / Dokuz kaynakta literatür taraması, kütüphane, araştırma sihirbazı (PRISMA), atıf ağı, arama analizi.
- License: PolyForm Noncommercial 1.0.0. / Lisans: PolyForm Noncommercial 1.0.0.
