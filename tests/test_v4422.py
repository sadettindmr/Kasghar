"""4.4.22: z. Makale yazımı — şekiller. Derlemede veriden çizilir (PRISMA 2020 akışı tablo yerine şekil, yayın yılı,
AUC / C-istatistiği, yanlılık riski özeti); araştırma makalesinde PNG / JPEG çalışma dosyası bölüme atanınca şekil olur.
Şekiller belge sırasıyla numaralanır, modele yerleri bildirilir, Word'e gömülür, Markdown figures/ klasörüne bağlanır
(ZIP). Ağ yok."""

from __future__ import annotations

import io
import zipfile

import figures
import writing
from test_v444 import _to_writing_original
from test_v4420 import _to_writing_review

PNG = b"\x89PNG\r\n\x1a\n"


def test_parse_auc_and_rows():
    assert figures.parse_auc("AUC 0.81 (95% CI 0.77–0.85)") == (0.81, 0.77, 0.85)
    assert figures.parse_auc("C-statistic: 0,79 [0,70; 0,88]") == (0.79, 0.70, 0.88)
    assert figures.parse_auc("AUROC 0.92; sensitivity 0.80") == (0.92, None, None)      # aralık kapsamıyor
    assert figures.parse_auc("Accuracy 85%") is None and figures.parse_auc(None) is None
    rows = figures.auc_rows([{"n": 3, "label": "Smith 2020", "values": {"discrimination": "AUC 0.81 (0.77-0.85)"}},
                             {"n": 5, "label": "Lee 2021", "values": {"discrimination": "not reported"}}])
    assert rows == [["Smith 2020 [3]", "0.810", "0.770", "0.850"]]
    assert figures.image_kind(PNG + b"x") == "png" and figures.image_kind(b"\xff\xd8\xff\xe0") == "jpeg"
    assert figures.image_kind(b"GIF89a") is None


def test_render_and_numbering():
    d = figures.prisma_data({"identified": {"total": 1200, "databases": {"PubMed": 700, "Scopus": 500}},
                             "removed_before": {"duplicates": 300, "language": 20}, "records_screened": 880,
                             "screening_excluded": 800, "sought": 80, "not_retrieved": 5, "assessed": 75,
                             "ft_excluded": 60, "ft_reasons": {"Wrong outcome": 40, "Wrong design": 20}, "included": 15})
    assert d["removed"] == {"duplicates": 300, "language": 20} and d["included"] == 15
    tables = {"r_selection": [writing.figure("prisma", "PRISMA flow", d)],
              "r_characteristics": [{"title": "Table 1", "header": ["a"], "rows": [["x"]]},
                                    writing.figure("years", "Years", {"years": [2019, 2021, 2021]})],
              "r_rob": [writing.figure("rob", "RoB", {"parts": [{"label": "Model evaluation: Risk of bias", "rows": [
                  ("Participants and data sources", {"low": 2, "high": 1, "unclear": 0}),
                  ("Overall", {"low": 1, "high": 2, "unclear": 0})]}]})],
              "r_performance": [writing.figure("auc", "AUC", rows=[["A [1]", "0.8", "0.7", "0.9"], ["B [2]", "0.7", "", ""]])]}
    pl = writing.plan("review")
    figs = writing.number_figures(tables, pl.keys)
    assert [(f["n"], f["fig"]) for f in figs] == [(1, "prisma"), (2, "years"), (3, "auc"), (4, "rob")]
    assert figs[0]["title"] == "Figure 1. PRISMA flow" and figs[2]["file"] == "figure-3.png"
    assert "Figure 4. RoB (inserted after section 3g" in writing.figures_fact(figs, pl.by_key)
    for f in figs:
        assert figures.render(f).startswith(PNG), f["fig"]
    assert figures.years_png([]) is None and figures.auc_png([["A [1]", "0.8", "", ""]]) is None
    assert writing.md_table(figs[0]).startswith("![Figure 1. PRISMA flow](figures/figure-1.png)")


def test_review_figures_export(client, db):
    pid = _to_writing_review(client, db)
    wb = f"/api/research/{pid}/writing"
    r = client.get(f"{wb}/figures").json()["figures"]
    assert r[0]["n"] == 1 and r[0]["kind"] == "prisma" and r[0]["section"] == "r_selection"
    img = client.get(f"{wb}/figures/1.png")
    assert img.status_code == 200 and img.content.startswith(PNG)
    assert client.get(f"{wb}/figures/9.png").status_code == 404
    md = client.get(f"{wb}/export", params={"format": "md"}).text
    assert "![Figure 1. PRISMA 2020 flow diagram of study selection](figures/figure-1.png)" in md
    from docx import Document
    doc = Document(io.BytesIO(client.get(f"{wb}/export", params={"format": "docx"}).content))
    assert len(doc.inline_shapes) == len(r)
    z = zipfile.ZipFile(io.BytesIO(client.get(f"{wb}/figures.zip").content))
    assert "figures/figure-1.png" in z.namelist()


def _png_bytes() -> bytes:
    return figures.years_png([2020, 2021])


def test_original_image_figure(client, db, fake):
    pid = _to_writing_original(client, db, fake)
    wb = f"/api/research/{pid}/writing"
    assert client.post(f"{wb}/files", files=[("files", ("bad.png", b"not an image", "image/png"))]).status_code == 422
    up = client.post(f"{wb}/files", files=[("files", ("roc_curve.png", _png_bytes(), "image/png"))])
    assert up.status_code == 200, up.text
    f = next(x for x in client.get(wb).json()["files"] if x["name"] == "roc_curve.png")
    assert f["kind"] == "image"
    assert client.get(f"{wb}/figures").json()["figures"] == []                 # bölüme atanmadı
    client.put(f"{wb}/files/{f['id']}", json={"title": "ROC curve of the model", "section": "r_main"})
    figs = client.get(f"{wb}/figures").json()["figures"]
    assert figs == [{"n": 1, "title": "Figure 1. ROC curve of the model", "section": "r_main", "kind": "image",
                     "file": "figure-1.png"}]
    assert client.get(f"{wb}/figures/1.png").content == _png_bytes()
    with db.connect() as conn:
        conn.execute("INSERT INTO research_writing (project_id, section, text) VALUES (%s, 'r_main', 'See Figure 1.')", (pid,))
    from docx import Document
    doc = Document(io.BytesIO(client.get(f"{wb}/export", params={"format": "docx"}).content))
    assert len(doc.inline_shapes) == 1
    assert any(p.text == "Figure 1. ROC curve of the model" for p in doc.paragraphs)
