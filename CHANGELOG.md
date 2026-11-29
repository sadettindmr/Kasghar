# Changelog / Sürüm notları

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
