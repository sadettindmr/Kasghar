# Kasghar

**Literature search and record management for systematic reviews, running entirely on your own computer.**
[Türkçe](#türkçe) · [English](#english)

## English

Kasghar searches Crossref, PubMed, OpenAlex, Europe PMC, Scopus, Semantic Scholar, CORE, ClinicalTrials.gov and DOAJ with one query, stores the results in a local database, links duplicate records into single works, and guides you through a systematic review with a PRISMA record at every step. Export to Zotero, Mendeley and EndNote (BibTeX, RIS, CSL JSON, EndNote XML, CSV). The interface is available in Turkish and English.

### Install and run

You need [Docker](https://docs.docker.com/get-docker/). One command downloads and starts everything; the database is inside the image.

```bash
docker run -d --name kasghar --restart unless-stopped --stop-timeout 60 -p 127.0.0.1:8787:8000 -v kasghar-data:/data ghcr.io/sadettindmr/kasghar:latest
```

Then open **http://localhost:8787**. Images are provided for `linux/amd64` and `linux/arm64` (Windows, macOS including Apple silicon, Linux). What each literature-scan step does (linking records, which fields the duplicate scan compares and in which order, screening, PRISMA counts) is described in the Turkish user guide: [İşlem adımları nasıl çalışır](KILAVUZ.md#işlem-adımları-nasıl-çalışır).

| Task | Command |
|---|---|
| Stop / start | `docker stop kasghar` / `docker start kasghar` |
| Update | Back up first (Admin > Data > Backup / restore), then `docker pull ghcr.io/sadettindmr/kasghar:latest`, `docker rm -f kasghar`, and run the install command again |
| Use another port | Replace `8787` in the command |
| Save files to a folder | Add `-v ~/Kasghar:/exports -e EXPORT_DIR_CONTAINER=/exports -e EXPORT_DIR_HOST=~/Kasghar` |
| Use local AI models (Ollama) on Linux | Add `--add-host=host.docker.internal:host-gateway` |
| Save files to a folder on Windows (PowerShell) | Add `-v "$env:USERPROFILE\Kasghar:/exports" -e EXPORT_DIR_CONTAINER=/exports -e EXPORT_DIR_HOST="$env:USERPROFILE\Kasghar"` |

Your data stays in the `kasghar-data` Docker volume. `docker volume rm kasghar-data` deletes it permanently. There are no user accounts: keep `127.0.0.1` in the port option so that only your computer can reach the application. The application also checks this itself: requests that use another host name (e.g. from your local network) are refused, and so are writing requests sent by other websites. An optional access password can be set in Admin > Settings > Access and security. To open the application under another name, start the container with `-e KASGHAR_ALLOWED_HOSTS=name1,name2` and set a password. Forgot the password: start the container once with `-e KASGHAR_RESET_PASSWORD=1`.

### Source code

From version 4.0 the source code is published in this repository (one commit per release). To build and run from source instead of the image (the application and PostgreSQL run in separate containers):

```bash
docker compose up -d --build                     # http://localhost:8787
docker compose --profile test run --rm tests     # tests (temporary test database, no network)
```

The source code and the image are open source under the MIT License. Bug reports and suggestions: [issues](https://github.com/sadettindmr/Kasghar/issues).

### License

Copyright © 2026 Sadettin Demir. Licensed under the [MIT License](LICENSE).

- Anyone may use, copy, modify and distribute Kasghar, including for commercial purposes; keep the copyright line and the license text in copies.
- If you use Kasghar in academic work, please cite: Demir, S. (2026). *Kasghar* [Computer software]. https://github.com/sadettindmr/Kasghar
- Third-party components in the image (PostgreSQL, Python, FastAPI and others) keep their own licenses; see the About window. Data from each source is subject to that source's terms.

## Türkçe

Kasghar; Crossref, PubMed, OpenAlex, Europe PMC, Scopus, Semantic Scholar, CORE, ClinicalTrials.gov ve DOAJ'da tek sorguyla arama yapar, sonuçları bilgisayarınızdaki veritabanında toplar, mükerrer kayıtları tek esere bağlar ve sistematik derlemeyi adım adım, PRISMA kaydıyla yürütür. Zotero, Mendeley ve EndNote'a aktarılabilir (BibTeX, RIS, CSL JSON, EndNote XML, CSV). Arayüz Türkçe ve İngilizcedir.

### Kurulum

[Docker](https://docs.docker.com/get-docker/) gerekir. Tek komut her şeyi indirip başlatır; veritabanı imajın içindedir.

```bash
docker run -d --name kasghar --restart unless-stopped --stop-timeout 60 -p 127.0.0.1:8787:8000 -v kasghar-data:/data ghcr.io/sadettindmr/kasghar:latest
```

Ardından **http://localhost:8787** adresini açın. Windows, macOS (Apple silicon dahil) ve Linux'ta çalışır. Windows'ta önce Docker Desktop'ı kurup açın (WSL 2 ile), komutu PowerShell'de çalıştırın; yerel yapay zekâ için Windows'a Ollama kurulabilir (uygulama ona `host.docker.internal` üzerinden ulaşır). Ayrıntılı anlatım: [kullanım kılavuzu](KILAVUZ.md). Literatür taramasının her adımında ne yapıldığı (kayıtların eşitlenmesi, mükerrer kayıt taramasında hangi alanların hangi sırayla karşılaştırıldığı, eleme, PRISMA sayıları): [İşlem adımları nasıl çalışır](KILAVUZ.md#işlem-adımları-nasıl-çalışır).

| İşlem | Komut |
|---|---|
| Durdur / başlat | `docker stop kasghar` / `docker start kasghar` |
| Güncelle | Önce yedek alın (Admin > Veri > Yedekle / geri yükle); sonra `docker pull ghcr.io/sadettindmr/kasghar:latest`, `docker rm -f kasghar` ve yeniden kurulum komutu |
| Başka port | Komuttaki `8787`'yi değiştirin |
| Dosyaları klasöre kaydet | `-v ~/Kasghar:/exports -e EXPORT_DIR_CONTAINER=/exports -e EXPORT_DIR_HOST=~/Kasghar` ekleyin |
| Windows'ta dosyaları klasöre kaydet (PowerShell) | `-v "$env:USERPROFILE\Kasghar:/exports" -e EXPORT_DIR_CONTAINER=/exports -e EXPORT_DIR_HOST="$env:USERPROFILE\Kasghar"` ekleyin |

Veriler `kasghar-data` adlı Docker volume'ündedir; `docker volume rm kasghar-data` kalıcı olarak siler. Kullanıcı hesabı yoktur: yalnızca kendi bilgisayarınızdan erişilsin diye `127.0.0.1`'i değiştirmeyin. Uygulama bunu kendisi de denetler: başka bir adla (ör. yerel ağdan) gelen istekler ve başka web sitelerinin gönderdiği yazan istekler reddedilir. İsteğe bağlı erişim parolası Admin > Ayarlar > Erişim ve güvenlik'ten ayarlanır. Uygulamayı başka bir adla açmak için kapsayıcıyı `-e KASGHAR_ALLOWED_HOSTS=ad1,ad2` ile başlatın ve parola ayarlayın. Parolayı unuttuysanız kapsayıcıyı bir kez `-e KASGHAR_RESET_PASSWORD=1` ile başlatın.

### Kaynak kod

4.0 sürümünden itibaren kaynak kod bu depoda yayımlanır (her sürüm bir commit). İmaj yerine kaynaktan derleyip çalıştırmak için (uygulama ve PostgreSQL ayrı konteynerlerde):

```bash
docker compose up -d --build                     # http://localhost:8787
docker compose --profile test run --rm tests     # testler (geçici test veritabanı, ağ yok)
```

Kaynak kod ve imaj MIT Lisansı ile açık kaynaktır. Hata bildirimi ve öneriler: [issues](https://github.com/sadettindmr/Kasghar/issues).

### Lisans

Copyright © 2026 Sadettin Demir. [MIT Lisansı](LICENSE).

- Ticari kullanım dahil herkes Kasghar'ı kullanabilir, kopyalayabilir, değiştirebilir ve dağıtabilir; kopyalarda telif hakkı satırı ve lisans metni korunur.
- Akademik çalışmada kullandıysanız lütfen atıf verin: Demir, S. (2026). *Kasghar* [Bilgisayar yazılımı]. https://github.com/sadettindmr/Kasghar
- İmajdaki üçüncü taraf bileşenler kendi lisanslarına, kaynaklardan gelen veriler ilgili kaynağın koşullarına tabidir.

[Sürüm notları](CHANGELOG.md)
