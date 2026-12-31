"""KI-Schlüssel prüfen und ersetzen über devsven.de (Sven 30.12.: „das dort alles geprüft werden kann“). Ohne Netz, alle Werte erfunden:
- ki_pruefen im Abgleich → neuer Schlüssel übernommen, alle KIs getestet, Ergebnis ohne Schlüssel gemeldet, Jarvis angestoßen,
- dieselbe Prüfzeit nur einmal, derselbe Schlüssel nur einmal, nach einem Fehler noch einmal, alte Seite ohne Feld = nichts,
- eigener Schlüssel je App: bleibt, auch wenn Jarvis seine Liste schickt,
- /api/ki: nur mit Schlüssel, leere Liste ändert nichts, kein Neustart der Bots.
Aufruf: python tests/ki_pruefen_test.py
"""
import asyncio
import hashlib
import json
import os
import shutil
import sys
import tempfile
from pathlib import Path

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

ROOT = Path(__file__).resolve().parent.parent
tmp = Path(tempfile.mkdtemp(prefix="dcb-ki-"))
shutil.copy2(ROOT / "server" / "botserver.py", tmp / "botserver.py")
for k in [k for k in os.environ if k.startswith(("DCB_", "JARVIS_"))]:
    os.environ.pop(k)
os.environ["JARVIS_DISCORD_OFF"] = "1"
os.environ["DCB_DATA_DIR"] = str(tmp / "data")
os.chdir(tmp)
sys.path.insert(0, str(tmp))
import botserver as b  # noqa: E402
import httpx  # noqa: E402

fehler = []
ALT, NEU = "AIza" + "a" * 35, "AQ." + "b" * 40


def check(ok, msg):
    print(("OK   " if ok else "FEHL ") + str(msg)[:300])
    if not ok:
        fehler.append(str(msg)[:300])


async def warten():
    for _ in range(200):
        await asyncio.sleep(0.01)
        if not b._ki_pr["laeuft"]:
            return


async def main():
    s = b._secrets_load()
    s["ki"] = [{"provider": "gemini", "url": "https://ki.example/v1", "key": ALT, "model": "gemini-x"},
               {"provider": "openai", "url": "https://oa.example/v1", "key": "sk-" + "c" * 30, "model": "gpt-x"}]
    b._secrets_save(s)
    rufe, jarvis, seite = [], [], {"sync": {"ok": True}, "keys": {}}

    async def dsv(x, aktion, timeout=0, **kw):
        if aktion == "sync":
            return seite["sync"]
        if seite.get("kaputt"):
            raise b.DsvError("HTTP 500")
        rufe.append(kw)
        return {"ok": True, "pruefen": 1, "keys": seite["keys"]}

    async def jv(art, timeout=0, **kw):
        jarvis.append((art, kw))
        return {"ok": True}
    b._dsv_call, b._jv_call, b._dsv_sys = dsv, jv, lambda: {"url": "https://dsv.example", "password": "x"}
    neustart = []

    async def neu_starten():
        neustart.append(1)
    b._bots_neu_starten = neu_starten

    def ki(req):
        k = req.headers.get("authorization", "")
        if req.url.host == "oa.example":
            return httpx.Response(429, json={})
        if k == "Bearer " + NEU:
            return httpx.Response(200, json={"choices": []})
        return httpx.Response(400, json=[{"error": {"message": "API key not valid. Please pass a valid API key."}}])
    echt = httpx.AsyncClient

    class Client(echt):
        def __init__(self, *a, **kw):
            kw.setdefault("transport", httpx.MockTransport(ki))
            super().__init__(*a, **kw)
    b.httpx.AsyncClient = Client

    await b._dc_dsv("sync")
    await asyncio.sleep(0.02)
    check(not rufe and not jarvis, "alte Seite ohne ki_pruefen: nichts")

    seite["sync"] = {"ok": True, "ki_pruefen": 100.5}
    await b._dc_dsv("sync")
    await b._dc_dsv("sync")
    await warten()
    check(jarvis == [("ki_pruefen", {"zeit": 100.5})], f"Jarvis einmal angestoßen {jarvis}")
    st = {x["anbieter"]: x for x in rufe[-1]["stand"]}
    check(len(rufe) == 2 and rufe[-1]["zeit"] == 100.5 and rufe[-1]["wer"] == "botserver", "einmal geprüft und mit der Prüfzeit gemeldet")
    check(not st["gemini"]["ok"] and "ungültig" in st["gemini"]["text"], f"toter Schlüssel erkannt: {st['gemini']['text']}")
    check(st["openai"]["ok"] and "Schlüssel gilt" in st["openai"]["text"], f"Limit oder leeres Guthaben: Test besteht mit Hinweis (Sven 31.12.2026): {st['openai']['text']}")
    check(ALT not in json.dumps(rufe) and "cccc" not in json.dumps(rufe), "nie ein Schlüssel in der Meldung (nur die letzten 3 Zeichen)")

    seite.update(sync={"ok": True, "ki_pruefen": 200.0}, keys={"gemini": {"key": NEU, "t": 150.0}, "mistral": {"key": NEU, "t": 151.0}})
    await b._dc_dsv("sync")
    await warten()
    k = b._ki_confs()
    check(k[0]["key"] == NEU and k[1]["key"].startswith("sk-") and len(k) == 2, "neuer Schlüssel nur beim passenden Anbieter")
    fp = {x["anbieter"]: x["fp"] for x in rufe[-1]["stand"]}
    check(fp["gemini"] == hashlib.sha256(NEU.encode()).hexdigest()[:12] and rufe[-1]["eigen"] is True, "Kurzcode zum Vergleichen dabei")
    check({x["anbieter"]: x["ende"] for x in rufe[-1]["stand"]}["gemini"] == NEU[-3:], "letzte 3 Zeichen für die Anzeige dabei")
    check(rufe[-1]["habe"] == {"gemini": 150.0, "mistral": 151.0}, "Quittung auch für nicht eingetragene Anbieter")
    check({x["anbieter"]: x["ok"] for x in rufe[-1]["stand"]} == {"gemini": True, "openai": True}, "Gemini geht wieder, OpenAI am Limit gilt als bestanden")

    s = b._secrets_load()
    s["ki_eigen"]["gemini"] = ALT
    b._secrets_save(s)
    seite.update(sync={"ok": True, "ki_pruefen": 300.0}, kaputt=True)
    await b._dc_dsv("sync")
    await warten()
    n = len(rufe)
    seite["kaputt"] = False
    await b._dc_dsv("sync")
    await warten()
    check(len(rufe) == n + 2, "nach einem Fehler beim nächsten Abgleich noch einmal")
    check(b._ki_confs()[0]["key"] == ALT, "schon übernommener Schlüssel überschreibt keine spätere Änderung")

    os.environ.update(DCB_KI_KEY=ALT, DCB_KI_URL="https://ki.example/v1", DCB_KI_ANBIETER="gemini", DCB_KI_MODELL="gemini-x")
    r = await b._ki_test(b._ki_confs()[0])
    check("AMP-Feld" in r["text"], "Schlüssel im AMP-Feld: Hinweis")
    for x in ("DCB_KI_KEY", "DCB_KI_URL"):
        os.environ.pop(x)

    c = echt(transport=httpx.ASGITransport(app=b.app, client=("10.0.0.9", 5555)), base_url="http://test")
    liste = [{"provider": "gemini", "url": "https://ki.example/v1", "key": NEU, "model": "gemini-y"}]
    r = await c.post("/api/ki", json={"ki": liste})
    check(r.status_code == 401, "/api/ki ohne Schlüssel: 401")
    kopf = {"X-Bot-Key": b._bot_key()}
    r = await c.post("/api/ki", json={"ki": []}, headers=kopf)
    check(not r.json()["ok"] and len(b._secrets_load()["ki"]) == 2, "leere Liste ändert nichts")
    r = await c.post("/api/ki", json={"ki": liste}, headers=kopf)
    check(r.json()["ok"] and b._secrets_load()["ki"] == liste and not neustart, "Liste von Jarvis übernommen, Bots laufen weiter")
    liste[0]["key"] = "AIza" + "j" * 35
    s = b._secrets_load()
    s["ki_eigen"]["gemini"] = NEU
    b._secrets_save(s)
    await c.post("/api/ki", json={"ki": liste}, headers=kopf)
    check(b._ki_confs()[0]["key"] == NEU, "eigener Schlüssel bleibt, auch wenn Jarvis seinen schickt")
    await c.aclose()


asyncio.run(main())
print("\n" + ("ALLES OK" if not fehler else f"{len(fehler)} FEHLER"))
sys.exit(1 if fehler else 0)
