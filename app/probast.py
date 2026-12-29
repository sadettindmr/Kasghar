"""ü. Yanlılık riski (PROBAST) (4.4.5): araçların sinyal soruları, değerlendirmenin doğrulanması, alan önerisi ve genel
yargı.

Araçlar:
  - PROBAST+AI (Moons ve ark., BMJ 2025;388:e082505; varsayılan, PROBAST-2019'un yerine geçer): iki bölüm, model
    geliştirme (kalite kaygısı; 16 soru) ve model değerlendirme (yanlılık riski; 18 soru); dört alan (katılımcılar ve
    veri kaynakları, yordayıcılar, sonuç, analiz); ilk üç alanda uygulanabilirlik. Soru metinleri makalenin Tablo 2'sinden
    birebir.
  - PROBAST (Wolff ve ark., Ann Intern Med 2019): tek bölüm, 20 soru; 4.5, 4.8, 4.9 yalnızca model geliştirmede.

Yanıtlar: Y (evet), PY (muhtemelen evet), PN (muhtemelen hayır), N (hayır), NI (bilgi yok), NA (uygulanmaz). Alan yargısı
(düşük / yüksek / belirsiz) değerlendirenindir: "hayır" yanıtı alanı kendiliğinden yüksek yapmaz; kod yalnızca öneri
verir. Genel yargı kuralla hesaplanır (bütün alanlar düşükse düşük, biri yüksekse yüksek, kalanı belirsiz); PROBAST'ın
izin verdiği yeniden sınıflandırma (ör. büyük veri + iç doğrulama) gerekçeyle elle yapılır.
"""

from __future__ import annotations

DEFAULT_TOOL = "probast_ai"
ANSWERS = ("Y", "PY", "PN", "N", "NI", "NA")
LEVELS = ("low", "high", "unclear")
EVAL_KINDS = ("apparent", "internal", "external")
TEXT_MAX = 2000
MODEL_MAX = 200
MODELS_MAX = 20   # çalışma başına en çok model değerlendirmesi (4.4.24)

DOMAINS = [("d1", "Participants and data sources"), ("d2", "Predictors"), ("d3", "Outcome"), ("d4", "Analysis")]

_SHARED = {   # PROBAST+AI: ilk üç alanın soruları iki bölümde aynı
    "d1": [("1.1", "Were appropriate data sources used?"),
           ("1.2", "Was an appropriate study design used?"),
           ("1.3", "Did the inclusions and exclusions of study participants result in a representative dataset?")],
    "d2": [("2.1", "Were predictors defined and assessed in a similar way for all participants?"),
           ("2.2", "Was any preprocessing of predictors similar for all participants?"),
           ("2.3", "Were predictor assessments made without knowledge of outcome data?"),
           ("2.4", "Were the predictors included in the model available at the time the model was intended to be used?")],
    "d3": [("3.1", "Were outcomes defined and assessed appropriately?"),
           ("3.2", "Were outcomes defined and assessed in a similar way for all participants?"),
           ("3.3", "Were outcome assessments made without use or knowledge of predictor data?"),
           ("3.4", "Was the time interval between predictor assessment and outcome assessment appropriate?")],
}
_APP_AI = {
    "d1": "Concern that the data of the included participants do not match the review question or the assessor’s "
          "intended use of the prediction model",
    "d2": "Concern that the definition, preprocessing, assessment, or timing of assessment of the predictors in the "
          "model do not match the review question or the assessor’s intended use",
    "d3": "Concern that the outcome, its definition, assessment, or timing of assessment do not match the review "
          "question or the assessor’s intended use",
}
_Q = lambda pairs, dev_only=(): [{"id": i, "text": x, "dev_only": i in dev_only} for i, x in pairs]

TOOLS = {
    "probast_ai": {
        "label": "PROBAST+AI (2025)",
        "types": [("dev", "Model development only"), ("eval", "Model evaluation only"),
                  ("both", "Development and evaluation")],
        "parts": [
            {"key": "dev", "label": "Model development", "judge": "Quality concern", "for": ("dev", "both"),
             "domains": [
                 {"key": "d1", "questions": _Q(_SHARED["d1"]), "app": _APP_AI["d1"],
                  "judge": "Concern regarding quality of selection of participants and data sources"},
                 {"key": "d2", "questions": _Q(_SHARED["d2"]), "app": _APP_AI["d2"],
                  "judge": "Concern regarding the quality of the predictors or their assessment"},
                 {"key": "d3", "questions": _Q(_SHARED["d3"]), "app": _APP_AI["d3"],
                  "judge": "Concern regarding quality of the outcome or its determination"},
                 {"key": "d4", "app": None, "judge": "Concern regarding quality of the analysis", "questions": _Q([
                     ("4.1", "Was there evidence that the sample size was reasonable?"),
                     ("4.2", "Were continuous and categorical predictors handled appropriately?"),
                     ("4.3", "Were participants with missing or censored data handled appropriately in the analysis?"),
                     ("4.4", "If methods to address class imbalance were used, was the model or the model predictions "
                             "recalibrated?"),
                     ("4.5", "Were methods used to address potential model overfitting?")])}]},
            {"key": "eval", "label": "Model evaluation", "judge": "Risk of bias", "for": ("eval", "both"),
             "domains": [
                 {"key": "d1", "questions": _Q(_SHARED["d1"]), "app": _APP_AI["d1"],
                  "judge": "Risk of bias introduced by the selection of participants and data sources"},
                 {"key": "d2", "questions": _Q(_SHARED["d2"]), "app": _APP_AI["d2"],
                  "judge": "Risk of bias introduced by the predictors or their assessment"},
                 {"key": "d3", "questions": _Q(_SHARED["d3"]), "app": _APP_AI["d3"],
                  "judge": "Risk of bias introduced by the outcome or its determination"},
                 {"key": "d4", "app": None, "judge": "Risk of bias introduced by the analysis", "questions": _Q([
                     ("4.1", "Was model evaluation based on only apparent performance avoided?"),
                     ("4.2", "Was there evidence that the sample size was reasonable?"),
                     ("4.3", "Were participants with missing or censored data handled appropriately in the analysis?"),
                     ("4.4", "If methods to address class imbalance were used, was the evaluation done in a dataset "
                             "without correction for imbalance?"),
                     ("4.5", "If data splitting was done to create training and test datasets, was there evidence that "
                             "data leakage was avoided?"),
                     ("4.6", "If resampling methods were used to evaluate model performance, were all model development "
                             "steps replicated in the resampling process?"),
                     ("4.7", "Was the predictive performance of the model evaluated appropriately—for example, "
                             "calibration, discrimination, and net benefit?")])}]},
        ],
    },
    "probast": {
        "label": "PROBAST (2019)",
        "types": [("dev", "Development"), ("val", "Validation"), ("both", "Development and validation")],
        "parts": [
            {"key": "rob", "label": "Risk of bias and applicability", "judge": "Risk of bias", "for": ("dev", "val", "both"),
             "domains": [
                 {"key": "d1", "judge": "Risk of bias introduced by selection of participants",
                  "app": "Is there concern that the included participants or setting do not match the review question?",
                  "questions": _Q([
                      ("1.1", "Were appropriate data sources used, e.g. cohort, RCT or nested case-control study data?"),
                      ("1.2", "Were all inclusions and exclusions of participants appropriate?")])},
                 {"key": "d2", "judge": "Risk of bias introduced by predictors or their assessment",
                  "app": "Is there concern that the definition, assessment or timing of predictors in the model do not "
                         "match the review question?",
                  "questions": _Q([
                      ("2.1", "Were predictors defined and assessed in a similar way for all participants?"),
                      ("2.2", "Were predictor assessments made without knowledge of outcome data?"),
                      ("2.3", "Are all predictors available at the time the model is intended to be used?")])},
                 {"key": "d3", "judge": "Risk of bias introduced by the outcome or its determination",
                  "app": "Is there concern that the outcome, its definition, timing or determination do not match the "
                         "review question?",
                  "questions": _Q([
                      ("3.1", "Was the outcome determined appropriately?"),
                      ("3.2", "Was a pre-specified or standard outcome definition used?"),
                      ("3.3", "Were predictors excluded from the outcome definition?"),
                      ("3.4", "Was the outcome defined and determined in a similar way for all participants?"),
                      ("3.5", "Was the outcome determined without knowledge of predictor information?"),
                      ("3.6", "Was the time interval between predictor assessment and outcome determination "
                              "appropriate?")])},
                 {"key": "d4", "judge": "Risk of bias introduced by the analysis", "app": None, "questions": _Q([
                     ("4.1", "Were there a reasonable number of participants with the outcome?"),
                     ("4.2", "Were continuous and categorical predictors handled appropriately?"),
                     ("4.3", "Were all enrolled participants included in the analysis?"),
                     ("4.4", "Were participants with missing data handled appropriately?"),
                     ("4.5", "Was selection of predictors based on univariable analysis avoided?"),
                     ("4.6", "Were complexities in the data (e.g. censoring, competing risks, sampling of control "
                             "participants) accounted for appropriately?"),
                     ("4.7", "Were relevant model performance measures evaluated appropriately?"),
                     ("4.8", "Were model overfitting and optimism in model performance accounted for?"),
                     ("4.9", "Do predictors and their assigned weights in the final model correspond to the results "
                             "from the reported multivariable analysis?")], dev_only=("4.5", "4.8", "4.9"))}]},
        ],
    },
}
DOMAIN_LABEL = dict(DOMAINS)


class RobError(ValueError):
    pass


def tool_key(tool) -> str:
    return tool if tool in TOOLS else DEFAULT_TOOL


def definition(tool: str) -> dict:
    """Arayüz için: aracın türleri, bölümleri, alanları ve soruları."""
    t = TOOLS[tool_key(tool)]
    return {"key": tool_key(tool), "label": t["label"], "types": [{"key": k, "label": v} for k, v in t["types"]],
            "parts": [{**{k: v for k, v in p.items() if k != "domains"}, "for": list(p["for"]),
                       "domains": [{**d, "label": DOMAIN_LABEL[d["key"]]} for d in p["domains"]]}
                      for p in t["parts"]]}


def parts(tool: str, type_: str | None) -> list[dict]:
    """Çalışma türüne uygulanan bölümler (tür seçilmediyse yok)."""
    return [p for p in TOOLS[tool_key(tool)]["parts"] if type_ and type_ in p["for"]]


def questions(tool: str, type_: str | None, domain: dict) -> list[dict]:
    """Alanın bu çalışma türüne uygulanan soruları (PROBAST-2019'da yalnızca geliştirme soruları doğrulamada yok)."""
    return [q for q in domain["questions"] if not (q["dev_only"] and type_ == "val")]


def _text(v, n: int = TEXT_MAX) -> str:
    return " ".join(str(v or "").split())[:n] if v is not None else ""


def clean(tool: str, data: dict | None) -> dict:
    """Bir eserin değerlendirmesi: {type, eval_kinds, model, answers, notes, judge, override}. Anahtarlar
    "<bölüm>.<soru>" (yanıt), "<bölüm>.<alan>" (not, yargı) ve "<bölüm>.<alan>.app" (uygulanabilirlik yargısı);
    override: {"<bölüm>.rob" | "<bölüm>.app": {"level", "reason"}}. Bilinmeyen anahtarlar atılır."""
    t = TOOLS[tool_key(tool)]
    d = data or {}
    types = {k for k, _ in t["types"]}
    type_ = d.get("type") if d.get("type") in types else None
    out = {"type": type_, "model": _text(d.get("model"), MODEL_MAX),
           "eval_kinds": [k for k in EVAL_KINDS if k in (d.get("eval_kinds") or [])] if tool_key(tool) == "probast_ai" else [],
           "answers": {}, "notes": {}, "judge": {}, "override": {}}
    ans, notes, judge, over = (d.get(k) or {} for k in ("answers", "notes", "judge", "override"))
    for p in t["parts"]:
        for dom in p["domains"]:
            dk = f"{p['key']}.{dom['key']}"
            for q in dom["questions"]:
                a = ans.get(f"{p['key']}.{q['id']}")
                if a in ANSWERS:
                    out["answers"][f"{p['key']}.{q['id']}"] = a
            if (n := _text(notes.get(dk))):
                out["notes"][dk] = n
            if judge.get(dk) in LEVELS:
                out["judge"][dk] = judge[dk]
            if dom["app"] and judge.get(f"{dk}.app") in LEVELS:
                out["judge"][f"{dk}.app"] = judge[f"{dk}.app"]
        for kind in ("rob", "app"):
            o = over.get(f"{p['key']}.{kind}") or {}
            if o.get("level") in LEVELS:
                reason = _text(o.get("reason"))
                if not reason:
                    raise RobError("Genel yargıyı değiştirmek için gerekçe yazın.")
                out["override"][f"{p['key']}.{kind}"] = {"level": o["level"], "reason": reason}
    return out


def models(data: dict | None) -> list[dict]:
    """research_rob.data → eserin model değerlendirmeleri (4.4.24: çalışma birden çok model raporlayabilir;
    data = {"models": [değerlendirme, …]}; önceki sürümlerde data tek değerlendirmedir)."""
    d = data or {}
    if isinstance(d.get("models"), list):
        return [x for x in d["models"] if isinstance(x, dict)]
    return [d] if d else []


def is_empty(a: dict) -> bool:
    return not (a.get("type") or a.get("model") or a.get("answers") or a.get("notes") or a.get("judge"))


def suggest(answers: list[str | None]) -> str | None:
    """Sinyal sorularının yanıtlarından alan önerisi (karar değil): hayır / muhtemelen hayır varsa yüksek; yoksa bilgi
    yok ya da yanıtsız soru varsa belirsiz; hepsi evet / muhtemelen evet / uygulanmaz ise düşük. Hiç yanıt yoksa None."""
    if not any(answers):
        return None
    if any(a in ("N", "PN") for a in answers):
        return "high"
    if any(a in (None, "NI") for a in answers):
        return "unclear"
    return "low"


def combine(levels: list[str | None]) -> str | None:
    """PROBAST genel yargısı: bütün alanlar düşükse düşük, biri yüksekse yüksek, kalanında belirsiz; eksik alan varsa
    None."""
    if not levels or any(x is None for x in levels):
        return None
    if "high" in levels:
        return "high"
    if "unclear" in levels:
        return "unclear"
    return "low"


def summarize(tool: str, data: dict | None) -> dict:
    """Değerlendirmenin özeti: bölüm başına alan yargıları ve önerileri, hesaplanan ve son genel yargılar, eksik
    yargı sayısı; complete: tür seçilmiş ve uygulanan bölümlerin bütün alan ve uygulanabilirlik yargıları verilmiş."""
    d = data or {}
    type_ = d.get("type")
    ans, judge, over = d.get("answers") or {}, d.get("judge") or {}, d.get("override") or {}
    out = {"type": type_, "parts": {}, "missing": 0, "answered": 0, "questions": 0}
    if not type_:
        return {**out, "complete": False}
    for p in parts(tool, type_):
        doms, rob, app = {}, [], []
        for dom in p["domains"]:
            dk = f"{p['key']}.{dom['key']}"
            qa = [ans.get(f"{p['key']}.{q['id']}") for q in questions(tool, type_, dom)]
            out["questions"] += len(qa)
            out["answered"] += sum(1 for a in qa if a)
            doms[dom["key"]] = {"rob": judge.get(dk), "app": judge.get(f"{dk}.app") if dom["app"] else None,
                                "suggest": suggest(qa)}
            rob.append(judge.get(dk))
            if dom["app"]:
                app.append(judge.get(f"{dk}.app"))
        out["missing"] += sum(1 for x in rob + app if x is None)
        c_rob, c_app = combine(rob), combine(app)
        o_rob, o_app = over.get(f"{p['key']}.rob"), over.get(f"{p['key']}.app")
        out["parts"][p["key"]] = {"domains": doms, "computed_rob": c_rob, "computed_app": c_app,
                                  "rob": (o_rob or {}).get("level") or c_rob, "app": (o_app or {}).get("level") or c_app,
                                  "override_rob": bool(o_rob), "override_app": bool(o_app)}
    out["complete"] = bool(out["parts"]) and out["missing"] == 0
    return out


def counts(tool: str, summaries: list[dict]) -> dict:
    """Bölüm → alan (ve overall) → {low, high, unclear} sayıları; yalnızca tamamlanmış değerlendirmeler."""
    out: dict = {}
    for s in summaries:
        if not s.get("complete"):
            continue
        for pk, p in s["parts"].items():
            c = out.setdefault(pk, {})
            for dk, x in p["domains"].items():
                for kind in ("rob", "app"):
                    if x[kind]:
                        c.setdefault(f"{dk}.{kind}", {lv: 0 for lv in LEVELS})[x[kind]] += 1
            for kind in ("rob", "app"):
                if p[kind]:
                    c.setdefault(f"overall.{kind}", {lv: 0 for lv in LEVELS})[p[kind]] += 1
    return out
