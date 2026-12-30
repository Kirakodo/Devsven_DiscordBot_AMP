"""Bezahlte KI je Stelle an/aus (Sven 30.12.), Schalter auf devsven.de › System › KI. Ohne Netz, alle Werte erfunden:
- ohne Eintrag ist alles aus, dann geht keine Anfrage mit eigenem Schlüssel raus, Ollama und Jarvis laufen weiter,
- der Schalter der Stelle entscheidet (Fragen, Ersatz für Jarvis, Support, Frage des Tages),
- Abgleich mit ki_schalter.php: Liste ohne Schlüssel, der spätere Zeitpunkt gewinnt, Fehler ändern nichts.
Aufruf: python tests/ki_schalter_test.py
"""
import asyncio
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
tmp = Path(tempfile.mkdtemp(prefix="dcb-kis-"))
shutil.copy2(ROOT / "server" / "botserver.py", tmp / "botserver.py")
for k in [k for k in os.environ if k.startswith(("DCB_", "JARVIS_"))]:
    os.environ.pop(k)
os.environ["JARVIS_DISCORD_OFF"] = "1"
os.environ["DCB_DATA_DIR"] = str(tmp / "data")
os.chdir(tmp)
sys.path.insert(0, str(tmp))
import botserver as b  # noqa: E402

fehler = []
KEY = "AIza" + "a" * 35


def check(ok, msg):
    print(("OK   " if ok else "FEHL ") + str(msg)[:300])
    if not ok:
        fehler.append(str(msg)[:300])


async def main():
    s = b._secrets_load()
    s["ki"] = [{"provider": "gemini", "url": "https://ki.example/v1", "key": KEY, "model": "gemini-x"}]
    b._secrets_save(s)
    rufe, dsv, seite, jarvis = [], [], {}, {"an": False}

    class Antwort:
        status_code, text = 200, ""

        @staticmethod
        def json():
            return {"choices": [{"message": {"content": "Hallo"}}]}

    class Client:
        def __init__(self, **kw):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def post(self, url, **kw):
            rufe.append(url)
            return Antwort()

    async def jv(art, timeout=0, **kw):
        return {"ok": True, "antwort": {"text": "von Jarvis"}} if jarvis["an"] else None

    async def dsv_call(x, aktion, timeout=0, **kw):
        dsv.append((x["url"], kw))
        if seite.get("kaputt"):
            raise b.DsvError("HTTP 500")
        return {"ok": True, "schalter": seite.get("schalter", {})}
    echt = b.httpx.AsyncClient
    b.httpx.AsyncClient = Client
    b._jv_call, b._dsv_call = jv, dsv_call
    b._dsv_sys = lambda: {"url": "https://dsv.example", "password": "geheim"}
    msgs = [{"role": "user", "content": "Hi"}]
    bot = {"id": "1", "name": "Bot", "jarvis": True}

    check(not any(x["an"] for x in b.kis_liste()) and len(b.kis_liste()) == 4, "am Anfang ist alles aus")
    r = await b.ai_chat(msgs)
    check(not rufe and not r["text"] and "System › KI" in r["error"], "aus: keine Anfrage, Grund steht dabei")
    r = await b._ha_assist_run("Hi", msgs)
    check(not rufe and "Jarvis ist gerade nicht erreichbar" in r["text"], "Jarvis aus und Ersatz aus: klare Antwort")
    r = await b._dcx_ki(bot, None, "Hilfe", "")
    check(not rufe and r.startswith("[TEAM]"), "Support aus: das Team übernimmt")
    jarvis["an"] = True
    check((await b.ai_chat(msgs))["text"] == "von Jarvis" and not rufe, "Jarvis antwortet weiter, dort zählen seine Schalter")
    jarvis["an"] = False

    seite["schalter"] = {"support": {"an": True, "t": 100}, "unbekannt": {"an": True, "t": 5}, "fragen": "quatsch", "tagesfrage": {"an": "ja", "t": 9}}
    check(await b.kis_abgleich(), "Abgleich klappt")
    url, kw = dsv[-1]
    check(url == "https://dsv.example/_scripts/php/interface/ki_schalter.php" and kw["wer"] == "botserver" and len(kw["liste"]) == 4, "richtige Adresse und Liste")
    check(KEY not in json.dumps(dsv, default=str) and kw["liste"][0]["ki"] == "gemini-x", "Modell wird gemeldet, der Schlüssel nie")
    check([x["id"] for x in b.kis_liste() if x["an"]] == ["support"], "nur Support ist an, Unbekanntes und Kaputtes zählt nicht")
    r = await b._dcx_ki(bot, None, "Hilfe", "")
    check(r == "Hallo" and len(rufe) == 1, "Support an: eigene KI antwortet")
    await b.ai_chat(msgs)
    await b._ha_assist_run("Hi", msgs)
    check(len(rufe) == 1, "die anderen Stellen bleiben aus, auch nach dem Support-Aufruf")
    seite["schalter"] = {"support": {"an": False, "t": 50}}
    await b.kis_abgleich()
    check(b.kis_an("support"), "älterer Stand überschreibt nichts")
    seite["schalter"] = {"support": {"an": False, "t": 200}, "fragen": {"an": True, "t": 200}, "jarvis_aus": {"an": True, "t": 200}}
    await b.kis_abgleich()
    check(not b.kis_an("support") and b.kis_an("fragen"), "neuerer Stand gilt")
    r = await b._ha_assist_run("Hi", msgs)
    check("Hallo" in r["text"] and (await b.ai_chat(msgs))["text"] == "Hallo", "Fragen und Ersatz an: eigene KI antwortet")
    seite["kaputt"] = True
    check(not await b.kis_abgleich() and b.kis_an("fragen") and b._kis_sync["fehler"], "Seite nicht erreichbar: Schalter bleiben")
    seite["kaputt"] = False
    b._dsv_sys = lambda: {"url": "https://dsv.example" + b.DSV_PATH, "password": "geheim"}
    await b.kis_abgleich()
    check(dsv[-1][0] == "https://dsv.example/_scripts/php/interface/ki_schalter.php", "Adresse mit .php am Ende geht auch")

    s = b._secrets_load()
    s["ki"] = [{"provider": "ollama", "url": "http://10.0.0.2:11434", "model": "qwen"}]
    b._secrets_save(s)
    n = len(rufe)
    r = await b._dcx_ki(bot, None, "Hilfe", "")
    check(r == "Hallo" and len(rufe) == n + 1, "lokales Modell läuft auch, wenn die Stelle aus ist")
    check(b.kis_liste()[0]["ki"] == "kein eigener Schlüssel", "ohne bezahlten Schlüssel steht das da")

    tf = {"an": True, "uhrzeit": "00:00", "art": "frage", "thema": "", "kanal": "x"}
    b._dca_cfg = lambda _b: {"tagesfrage": tf, "faq": {"eintraege": []}}
    s["ki"] = [{"provider": "gemini", "url": "https://ki.example/v1", "key": KEY, "model": "gemini-x"}]
    b._secrets_save(s)
    n = len(rufe)
    r = await b._dca_tagesfrage(bot, type("C", (), {"guilds": []})(), True)
    check(len(rufe) == n and "System › KI" in r.get("fehler", ""), "Frage des Tages aus: keine Anfrage, klarer Grund")
    b.kis_uebernehmen({"tagesfrage": {"an": True, "t": 300}})
    r = await b._dca_tagesfrage(bot, type("C", (), {"guilds": []})(), True)
    check(len(rufe) == n + 1 and "Kanal" in r.get("fehler", ""), "Frage des Tages an: Text kommt")
    b.httpx.AsyncClient = echt


asyncio.run(main())
print("\n" + ("ALLES OK" if not fehler else f"{len(fehler)} FEHLER"))
sys.exit(1 if fehler else 0)
