// 4.5.3 tarayıcıyla arayüz denetimi: bütün sayfalar (Admin bölümleri dahil) 1440 / 1100 / 390 px genişlikte yatay
// taşmasız (scrollWidth) ve konsol / sayfa hatasız açılıyor mu? Yalnızca gezinir: düğmeye basmaz, veri yazmaz.
//
// Kullanım (çalışan bir kurulumda; boş ya da test veritabanı önerilir):
//   cd tests/ui && npm install && KASGHAR_UI_URL=http://localhost:8787 node smoke.mjs
// Tarayıcı: CHROME_PATH verilirse o (ör. /Applications/Google Chrome.app/Contents/MacOS/Google Chrome), yoksa
// Playwright'ın indirdiği Chromium (npx playwright install chromium). pytest'te: KASGHAR_UI_URL verilince
// tests/test_v453.py::test_ui_smoke bu betiği çalıştırır. CI: .github/workflows/ci.yml > ui.
import { chromium } from "playwright-core";

const BASE = (process.env.KASGHAR_UI_URL || "http://localhost:8787").replace(/\/$/, "");
const WIDTHS = [1440, 1100, 390];
const PAGES = ["/", "/library", "/research", "/citations", "/analysis", "/logs", "/help", "/language", "/duplicates",
  "/relations", "/login",
  "/admin#settings/general", "/admin#settings/sources", "/admin#settings/ai", "/admin#settings/types",
  "/admin#settings/fulltext", "/admin#settings/performance", "/admin#settings/security", "/admin#data/history",
  "/admin#data/backup", "/admin#maintenance/tables", "/admin#maintenance/search-index", "/admin#maintenance/trash", "/admin#maintenance/tests"];
// Gövdeli okuma istekleri (POST ile sorgu; veri yazmaz): engellenmez
const READ_POSTS = [/\/api\/languages\/tabs$/, /\/api\/languages\/votes\/status$/];
// Ağ kaynaklı, uygulamanın dışındaki hatalar (ör. yerel model kapalı) sayfa hatası sayılmaz
const IGNORE = [/favicon/i, /net::ERR_ABORTED/];

const browser = await chromium.launch(process.env.CHROME_PATH ? { executablePath: process.env.CHROME_PATH } : {});
const problems = [];
for (const width of WIDTHS) {
  const ctx = await browser.newContext({ viewport: { width, height: 900 } });
  const page = await ctx.newPage();
  // güvenlik: yazan istek gönderilmez (gezinme dışında bir şey yapılmadığını garanti eder)
  await page.route("**/api/**", (r) => (r.request().method() === "GET" || READ_POSTS.some((x) => x.test(new URL(r.request().url()).pathname)) ? r.fallback()
    : r.fulfill({ status: 409, contentType: "application/json", body: '{"detail":"ui smoke: yazma engellendi"}' })));
  for (const path of PAGES) {
    const errors = [];
    const onConsole = (m) => { if (m.type() === "error" && !IGNORE.some((x) => x.test(m.text()))) errors.push(m.text()); };
    const onError = (e) => errors.push(String(e));
    page.on("console", onConsole);
    page.on("pageerror", onError);
    const res = await page.goto(BASE + path, { waitUntil: "domcontentloaded", timeout: 60000 });
    await page.waitForLoadState("networkidle", { timeout: 20000 }).catch(() => {});
    await page.waitForTimeout(400);
    const sw = await page.evaluate(() => document.documentElement.scrollWidth);
    page.off("console", onConsole);
    page.off("pageerror", onError);
    const status = res ? res.status() : 0;
    const bad = [];
    if (status >= 400) bad.push(`HTTP ${status}`);
    if (sw > width + 1) bad.push(`yatay taşma: ${sw} > ${width}`);
    if (errors.length) bad.push(`konsol: ${errors.slice(0, 3).join(" | ")}`);
    console.log(`${bad.length ? "HATA" : "tamam"}  ${width}px  ${path}${bad.length ? "  " + bad.join("; ") : ""}`);
    if (bad.length) problems.push(`${width}px ${path}: ${bad.join("; ")}`);
  }
  await ctx.close();
}
await browser.close();
if (problems.length) {
  console.error(`\n${problems.length} sorun:\n` + problems.join("\n"));
  process.exit(1);
}
console.log(`\n${WIDTHS.length * PAGES.length} sayfa görünümü sorunsuz.`);
