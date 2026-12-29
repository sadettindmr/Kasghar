"""4.4.23: atıf ağında OpenCitations Index. DOI'si olan düğümde kaynakça / atıf alanlar Index'ten de alınır;
OpenAlex'te olmayanlar DOI ile OpenAlex'te aranır, orada da yoksa "doi:…" düğümü olur (bilgiler OpenCitations
Meta'dan). Bağın kaynağı, adımın OpenCitations sayıları ve hatası kaydedilir. Ağ yok: OpenAlex ve OpenCitations
istekleri sahte."""

from __future__ import annotations

import citations
from common import SourceError
from fake_source import article
from helpers import run_search
from sources import SOURCES

ROOT_DOI = "10.9999/fake.1"


def _w(n: int, doi: str | None = None) -> dict:
    return {"id": f"https://openalex.org/W{n}", "doi": f"https://doi.org/{doi}" if doi else None,
            "display_name": f"Work {n}", "title": f"Work {n}", "publication_year": 2020, "type": "article",
            "authorships": [], "cited_by_count": n, "referenced_works_count": 0}


OA = {0: _w(0, ROOT_DOI), 1: _w(1, "10.1/a"), 2: _w(2, "10.1/b"), 3: _w(3, "10.1/c"), 4: _w(4, "10.1/d")}
OA_REFS = {"W0": ["W1", "W2"]}


def _fake_oa(calls: list):
    def request(params):
        calls.append(params["filter"])
        f = params["filter"]
        kind, _, val = f.partition(":")
        if kind == "ids.openalex":
            if params.get("select") == "id,referenced_works":
                return {"results": [{"id": f"https://openalex.org/{val}",
                                     "referenced_works": [f"https://openalex.org/{x}" for x in OA_REFS.get(val, [])]}]}, {}
            return {"results": [OA[int(x[1:])] for x in val.split("|") if int(x[1:]) in OA]}, {}
        if kind == "doi":
            want = set(val.split("|"))
            return {"results": [w for w in OA.values() if w["doi"] and w["doi"].split("doi.org/")[1] in want]}, {}
        if kind == "cites":
            return {"results": [], "meta": {"count": 0, "next_cursor": None}}, {}
        return {"results": []}, {}
    return lambda settings, progress: request


OC_REFS = [  # W0'ın kaynakçası OpenCitations'ta
    {"citing": f"omid:br/1 doi:{ROOT_DOI} openalex:W0", "cited": "omid:br/2 doi:10.1/b openalex:W2"},       # ikisinde de
    {"citing": f"omid:br/1 doi:{ROOT_DOI} openalex:W0", "cited": "omid:br/3 doi:10.1/c openalex:W3"},       # OpenAlex kimliğiyle
    {"citing": f"omid:br/1 doi:{ROOT_DOI} openalex:W0", "cited": "omid:br/4 doi:10.1/D"},                    # DOI ile OpenAlex'te
    {"citing": f"omid:br/1 doi:{ROOT_DOI} openalex:W0", "cited": "omid:br/5 doi:10.1/e pmid:5"},            # yalnızca Meta'da
    {"citing": f"omid:br/1 doi:{ROOT_DOI} openalex:W0", "cited": "omid:br/6 doi:10.1/f"},                    # hiçbir yerde
    {"citing": f"omid:br/1 doi:{ROOT_DOI} openalex:W0", "cited": "omid:br/6 doi:10.1/f"},                    # tekrar
]
META = {"10.1/e": {"id": "doi:10.1/e pmid:5 omid:br/5", "title": "Only in OpenCitations", "author": "Doe, Jane",
                   "pub_date": "2019-03", "venue": "Journal X [issn:1234-5678]", "type": "journal article"},
        "10.9999/fake.9": {"id": "doi:10.9999/fake.9 omid:br/9", "title": "OC root", "pub_date": "2018",
                           "type": "journal article"}}


def _setup(monkeypatch, oa_calls, oc_calls, oc_rows=None, oc_fail=False):
    monkeypatch.setattr(citations, "_requester", _fake_oa(oa_calls))

    def oc_get(url, headers, progress):
        oc_calls.append(url)
        if oc_fail:
            raise SourceError("OpenCitations: HTTP 503")
        if "/references/" in url:
            return OC_REFS if url.endswith(ROOT_DOI) else []
        return oc_rows or []
    monkeypatch.setattr(citations, "_oc_get", oc_get)
    monkeypatch.setattr(SOURCES["opencitations"], "lookup",
                        lambda ids, settings, progress: [META[i[4:]] for i in ids if i[4:] in META])


def _root_record(db):
    with db.connect() as conn:
        return conn.execute("SELECT id FROM records WHERE doi = %s", (ROOT_DOI,)).fetchone()["id"]


def test_oc_links_parse(monkeypatch):
    monkeypatch.setattr(citations, "_oc_get", lambda url, headers, progress: OC_REFS)
    p = citations._Progress(lambda *a: None, lambda: False)
    links = citations._oc_links({"access_token": "x"}, ROOT_DOI, "backward", p)
    assert links == [{"openalex": "W2", "doi": "10.1/b"}, {"openalex": "W3", "doi": "10.1/c"},
                     {"openalex": None, "doi": "10.1/d"}, {"openalex": None, "doi": "10.1/e"},
                     {"openalex": None, "doi": "10.1/f"}]
    # ileriye: karşı uç "citing"; merkezin kendisi bağ olmaz
    monkeypatch.setattr(citations, "_oc_get", lambda url, headers, progress: [
        {"citing": "doi:10.1/z openalex:W9", "cited": f"doi:{ROOT_DOI}"}, {"citing": f"doi:{ROOT_DOI}", "cited": "x"}])
    assert citations._oc_links({}, ROOT_DOI, "forward", p) == [{"openalex": "W9", "doi": "10.1/z"}]


def test_network_with_opencitations(client, db, fake, monkeypatch):
    fake.reset([article(1)])
    run_search(client)
    oa_calls, oc_calls = [], []
    _setup(monkeypatch, oa_calls, oc_calls)
    rid = _root_record(db)
    r = citations.create(db, rid, "backward", {}, lambda *a: None, lambda: False, {})
    nid = r["network_id"]
    assert r["found"] == 6 and any("references/doi:10.9999/fake.1" in u for u in oc_calls)
    assert "ids.openalex:W3" in oa_calls and "doi:10.1/d|10.1/e|10.1/f" in oa_calls
    net = citations.get_network(db, nid)
    nodes = {n["node"]: n for n in net["nodes"]}
    assert set(nodes) == {"W0", "W1", "W2", "W3", "W4", "doi:10.1/e", "doi:10.1/f"}
    assert nodes["doi:10.1/e"]["title"] == "Only in OpenCitations" and nodes["doi:10.1/e"]["source"] == "opencitations"
    assert nodes["doi:10.1/f"]["title"] is None and nodes["W4"]["source"] is None
    via = {(a, b): v for a, b, v in net["edges"]}
    assert via[("W0", "W1")] is None and via[("W0", "W2")] is None           # OpenAlex'te (ikisinde de)
    assert all(via[("W0", x)] == "oc" for x in ("W3", "W4", "doi:10.1/e", "doi:10.1/f"))
    st = net["steps"][-1]
    assert (st["found"], st["oc_found"], st["oc_only"], st["oc_error"]) == (6, 5, 4, None)

    # API: doi düğümü genişletilebilir (yalnızca OpenCitations; OpenAlex'e kaynakça sorulmaz)
    oa_calls.clear()
    rows = [{"citing": "omid:br/1 doi:10.9999/fake.1 openalex:W0", "cited": "doi:10.1/e"}]
    _setup(monkeypatch, oa_calls, oc_calls, oc_rows=rows)
    e = citations.expand(db, nid, "doi:10.1/e", "forward", {}, lambda *a: None, lambda: False, {})
    assert e["found"] == 1 and e["new"] == 0 and oa_calls == [] and e["oc_only"] == 1
    assert client.post(f"/api/citations/networks/{nid}/expand", json={"node": "doi:10.1/e x"}).status_code == 422
    got = client.get(f"/api/citations/networks/{nid}").json()
    assert ["W0", "doi:10.1/e", "oc"] in got["edges"]          # iki adımda da yalnızca OpenCitations
    csv = client.get(f"/api/citations/networks/{nid}/report").content.decode("utf-8-sig")
    assert "OpenAlex + OpenCitations Index" in csv and "Yalnızca OpenCitations'ta" in csv and ",OpenCitations\r\n" in csv

    # veritabanına ekleme: OpenCitations düğümü OpenCitations kaydı olur, bilgisi olmayan eklenmez
    imp = citations.import_nodes(db, nid, ["doi:10.1/e", "doi:10.1/f"], lambda *a: None, lambda: False)
    assert imp["saved"] == 1
    with db.connect() as conn:
        rec = conn.execute("SELECT source, title FROM records WHERE doi = '10.1/e'").fetchone()
    assert rec["source"] == "opencitations" and rec["title"].lower() == "only in opencitations"
    nodes = {n["node"]: n for n in citations.get_network(db, nid)["nodes"]}
    assert nodes["doi:10.1/e"]["record_id"] and not nodes["doi:10.1/f"]["record_id"]


def test_opencitations_error_does_not_stop_step(client, db, fake, monkeypatch):
    fake.reset([article(1)])
    run_search(client)
    oa_calls, oc_calls = [], []
    _setup(monkeypatch, oa_calls, oc_calls, oc_fail=True)
    r = citations.create(db, _root_record(db), "backward", {}, lambda *a: None, lambda: False, {})
    st = citations.get_network(db, r["network_id"])["steps"][-1]
    assert r["found"] == 2 and st["status"] == "done" and st["oc_found"] is None and "503" in st["oc_error"]
    # OpenCitations ayarı verilmezse sorulmaz
    oc_calls.clear()
    citations.expand(db, r["network_id"], "W0", "backward", {}, lambda *a: None, lambda: False, None)
    assert oc_calls == []


def test_root_only_in_opencitations(client, db, fake, monkeypatch):
    fake.reset([article(9)])
    run_search(client)
    oa_calls, oc_calls = [], []
    _setup(monkeypatch, oa_calls, oc_calls, oc_rows=[{"citing": "doi:10.1/a openalex:W1", "cited": "doi:10.9999/fake.9"}])
    with db.connect() as conn:
        rid = conn.execute("SELECT id FROM records WHERE doi = '10.9999/fake.9'").fetchone()["id"]
    r = citations.create(db, rid, "forward", {}, lambda *a: None, lambda: False, {})
    net = citations.get_network(db, r["network_id"])
    assert net["network"]["root_node"] == "doi:10.9999/fake.9" and net["network"]["title"] == "OC root"
    assert [e[:2] for e in net["edges"]] == [["W1", "doi:10.9999/fake.9"]]
    # OpenCitations ayarı yoksa eski hata
    try:
        citations.create(db, rid, "forward", {}, lambda *a: None, lambda: False, None)
        raise AssertionError("hata beklenirdi")
    except SourceError as e:
        assert "OpenAlex'te bulunamadı" in str(e)
