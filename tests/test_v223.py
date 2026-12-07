"""Kütüphane dil tespiti süzgecinde "doğrulananlar"."""

from __future__ import annotations

from fake_source import article
from helpers import run_search



def test_lang_check_agree_filter(client, db, fake, wait):
    en = ("We trained a recurrent neural network on electronic health records of forty thousand adult patients "
          "admitted to intensive care units to predict the onset of sepsis several hours earlier than clinical criteria.")
    fake.reset([article(1, title="Deep learning for sepsis prediction in adults", abstract=en, language="en"),
                article(2, title="Yoğun bakımda sepsis hastalarında mortaliteyi öngören biyobelirteçler", abstract=None,
                        language=None)])
    run_search(client)
    job = client.post("/api/languages/detect", json={}).json()
    wait(lambda: client.get(f"/api/scans/{job['id']}").json()["state"] != "running")
    r = client.get("/api/records", params={"lang_check": "agree"}).json()
    assert r["total"] == 1 and r["items"][0]["title"].startswith("Deep")
    assert client.get("/api/records", params={"lang_check": "agree", "lang": "en"}).json()["total"] == 1
    assert client.get("/api/records", params={"lang_check": "filled"}).json()["total"] == 1
