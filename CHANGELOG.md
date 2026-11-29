# Changelog / Sürüm notları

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
