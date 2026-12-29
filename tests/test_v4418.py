"""4.4.18 n. Konu benzerliği: sınıflandırıcının duyarlılığı ve önerilen eşiği çapraz doğrulama tahminleriyle ölçülür
(eğitildiği işaretlerle ölçmek iyimserdir); AUC karşılaştırması yalnızca örneklem işaretleriyle (altın set eğitimde
kalır, ölçüme girmez). Ağ yok: gömme sahte."""

from __future__ import annotations

import random

import research
import sim_calib
import test_v432
from test_v432 import Q, _scored, _status

fake_llm = test_v432.fake_llm   # fikstür (adıyla kullanılır)


def _rows(seed=5):
    rng = random.Random(seed)
    rows = []
    for i in range(40):                       # örneklem: sinyal zayıf ayırıyor
        rel = i % 2 == 0
        rows.append((sim_calib.features([rng.random() * 0.8 + (0.2 if rel else 0), rng.random()], False), rel, "sample"))
    rows.append((None, True, "sample"))       # sinyali olmayan eser
    for _ in range(20):                       # altın set: hep en üstte (ölçüme girerse AUC'yi şişirir)
        rows.append((sim_calib.features([0.99, rng.random()], False), True, "gold"))
    return rows


def test_train_out_of_fold_and_sample_only_auc():
    rows = _rows()
    res = sim_calib.train(rows)
    oof = res["oof"]
    assert len(oof) == len(rows) and oof[40] is None and all(v is not None for i, v in enumerate(oof) if i != 40)
    smp = [i for i in range(40)]
    assert res["auc_cv"] == sim_calib.auc([oof[i] for i in smp], [rows[i][1] for i in smp])
    # altın set de ölçülseydi AUC daha yüksek çıkardı
    keep = [i for i in range(len(rows)) if oof[i] is not None]
    assert sim_calib.auc([oof[i] for i in keep], [rows[i][1] for i in keep]) > res["auc_cv"]
    # tahminler katlar dışında: tam modelin tahminiyle aynı değil
    assert any(abs(oof[i] - sim_calib.predict(res["coef"], rows[i][0])) > 1e-6 for i in smp)
    assert sim_calib.cv_predict([[1.0]] * 3, [True, True, False]) is None   # katlara bölünemez


def test_classifier_recall_uses_out_of_fold_scores(client, db, fake, fake_llm):
    """Sınıflandırıcı seçiliyken örneklem eserlerinin duyarlılığı kayıtlı çapraz doğrulama tahminleriyle ölçülür; tahmini
    olmayan (eğitimden sonra işaretlenen) eser sınıflandırıcının puanıyla."""
    import api_topic_sim
    pid = _scored(client, db, fake)
    crit = {"query": Q, "method": "fused"}
    smp = client.post(f"/api/research/{pid}/sim/sample", json={"criteria": crit, "size": 20}).json()
    for x in smp["items"]:
        assert client.post(f"/api/research/{pid}/sim/sample/label", json={"record_id": x["id"], "label": "relevant"}).status_code == 200
    nsig = len(_status(client, pid, method="fused")["signals"])
    with db.connect() as conn:
        _, rows = api_topic_sim._load(conn, pid)
        cal = api_topic_sim.calib_data(rows)
        qh = api_topic_sim._effective(rows, research.sim_criteria({"query": Q, "method": "classifier"}))[1]
        works = [x["work"] for x in cal["sample"] if x["stratum"].startswith("abstract")]
        oof = {str(w): 0.123 for w in works[:-1]}          # 1. aşamada sonuncunun tahmini yok
        cal["classifier"] = {"coef": [0.0] + [1.0] * nsig + [0.0], "qhash": qh, "n_pos": 9, "n_neg": 9, "oof": oof}
        api_topic_sim._calib_save(conn, pid, cal)
    st = _status(client, pid, method="classifier", threshold=0.2, target_recall=0.8)
    c = st["calib"]
    assert c["cv_scores"] is True and c["classifier"]["cv"] is True and c["classifier"]["valid"]
    e = c["stages"]["abstract"]
    n = e["relevant"]
    assert n == len(works)
    # 0,123 < eşik 0,2: tahmini olan eserler kaybedilmiş sayılır; yalnızca tahmini olmayan (puanı ≥ 0,5) kalır
    assert e["recall"] == round(1 / n, 4)
    # birleşik puanla ölçümde tahminler kullanılmaz
    assert _status(client, pid, method="fused", threshold=0.0)["calib"]["cv_scores"] is False
