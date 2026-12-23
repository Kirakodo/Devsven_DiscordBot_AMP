"""Brücke Minecraft → devsven.de: bündeln, jede Abfrage bekommt ihre eigene Antwort, Eiliges sofort, Störung, Einzelweg, Schlüssel.
Die Webseite ist nachgestellt (httpx.MockTransport). Aufruf: python tests/mc_bruecke_test.py
"""
import asyncio
import base64
import json
import sys
import time
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "server"))
import mc_bruecke as m  # noqa: E402

m.WARTEN, m.WARTEN_PROTOKOLL = 0.4, 0.1
KEY = "k" * 48
konsole = []
m.melde = konsole.append
fehler, rufe = [], []
lage = {"art": "gut"}


def check(ok, msg):
    print(("OK   " if ok else "FEHL ") + str(msg)[:300])
    if not ok:
        fehler.append(msg)


def seite(req: httpx.Request) -> httpx.Response:
    name = req.url.path.rsplit("/", 1)[-1]
    rufe.append((name, req.content, dict(req.headers)))
    if lage["art"] == "weg":
        return httpx.Response(500, text="Einen Moment bitte")
    if name != "minecraft_buendel.php":
        return httpx.Response(200, json={"ok": True, "einzeln": name, "karte": req.headers.get("x-karte")})
    if lage["art"] == "alt":
        return httpx.Response(404)
    if req.headers["x-netz-key"] != KEY:
        return httpx.Response(403, json={"ok": False})
    raus = []
    for j in json.loads(req.content)["jobs"]:
        if j["ziel"] == "anders":
            raus.append({"id": j["id"], "code": 0, "direkt": True})
            continue
        if j["ziel"] == "kaputt" and lage["art"] == "abbruch":
            return httpx.Response(200, json={"ok": True, "antworten": raus, "abbruch": "kaputt"})
        roh = base64.b64decode(j["b64"]) if "b64" in j else j["roh"].encode()
        raus.append({"id": j["id"], "code": 200, "text": json.dumps({"ok": True, "ziel": j["ziel"], "laenge": len(roh), "echo": roh.decode("utf-8", "replace")[:80], "karte": j.get("karte")})})
    return httpx.Response(200, json={"ok": True, "antworten": raus, "namen": {"srv-1": "Hub\n\x1b[31m", "SRV-2": "Skyblock"}})


async def main():
    b = m.Bruecke(lambda: "https://seite.test/", lambda: "9.9", httpx.AsyncClient(transport=httpx.MockTransport(seite)))
    app = m.app_bauen(b)
    lauf = asyncio.create_task(b.lauf())
    await asyncio.sleep(0)
    c = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:8791", headers={"X-Netz-Key": KEY})

    async def frage(ziel, d, **kw):
        t = time.monotonic()
        r = await c.post(f"/minecraft_{ziel + '_' if ziel else ''}netz.php", content=d if isinstance(d, bytes) else json.dumps(d).encode(), **kw)
        return r, time.monotonic() - t

    # 30 Abfragen von mehreren Servern: ein Aufruf, jede mit ihrer Antwort
    r = await asyncio.gather(*[frage("" if i % 2 else "anticheat", {"aktion": "sync", "server": f"SRV-{i % 5}", "nr": i}) for i in range(30)])
    check(len(rufe) == 1, f"30 Abfragen → {len(rufe)} Aufruf der Webseite")
    check(all(x.status_code == 200 and f'"nr": {i}}}' in x.json()["echo"] and x.json()["ziel"] == ("" if i % 2 else "anticheat") for i, (x, _) in enumerate(r)), "jede Abfrage bekommt ihre eigene Antwort")
    d = json.loads(rufe[0][1])
    check(sorted(d["bruecke"]["server"]) == [f"srv-{i}" for i in range(5)] and d["bruecke"]["version"] == "9.9", "Stand der Brücke geht mit")
    check(max(z for _, z in r) < 0.8, "Antwort nach der Sammelzeit")

    # Einträge in der Konsole
    b.server_melden()
    b.server_melden()
    check(len(konsole) == 5 and "Skyblock fragt jetzt über die Brücke." in konsole and "Server srv-3 fragt jetzt über die Brücke." in konsole, "jeder neue Server wird einmal gemeldet, mit Namen")
    check(all(x.isprintable() for x in konsole), "Steuerzeichen im Namen kommen nicht in die Konsole")
    check(b.bericht() == "Letzte 5 Min.: 5 Server, 30 Abfragen in 1 Aufruf an devsven.de.", b.bericht())
    b.server["srv-2"] -= 400
    konsole.clear()
    b.server_melden()
    check(len(konsole) == 1 and konsole[0].startswith("Skyblock hat seit 5 Minuten"), "verschwundener Server wird gemeldet")
    konsole.clear()

    # Eiliges wartet nicht
    a = asyncio.create_task(frage("schutz", {"server": "srv-1"}))
    await asyncio.sleep(0.05)
    r, z = await frage("tickets", {"aktion": "ticket_neu", "server": "srv-1"})
    check(z < 0.2 and not a.done(), f"Ticket sofort ({z:.2f} s), Rest wird weiter gesammelt")
    await a
    r, z = await frage("schutz", {"server": "srv-1", "aus": True})
    check(z < 0.2, "Abmeldung beim Stoppen sofort")

    # Kartenkacheln binär
    roh = bytes(range(256)) * 10
    r, _ = await frage("karte", roh, headers={"X-Karte": "srv-2|world|3", "Content-Type": "application/octet-stream"})
    check(r.json()["laenge"] == len(roh) and r.json()["karte"] == "srv-2|world|3", "Kartenkacheln kommen unverändert an")

    # Endpunkt, der nicht ins Bündel passt
    rufe.clear()
    r, _ = await frage("anders", {"server": "srv-1"})
    check(r.json().get("einzeln") == "minecraft_anders_netz.php", "unpassender Endpunkt wird einzeln gefragt")
    rufe.clear()
    x, y = await asyncio.gather(frage("anders", {"server": "a"}), frage("", {"server": "a"}))
    check(sorted(n for n, *_ in rufe) == ["minecraft_anders_netz.php", "minecraft_buendel.php"] and x[0].status_code == y[0].status_code == 200, "merkt sich das, der Rest bleibt gebündelt")

    # PHP steigt bei einem Endpunkt aus: Rest danach getrennt
    lage["art"] = "abbruch"
    x, y = await asyncio.gather(frage("kaputt", {"server": "a"}), frage("team", {"server": "a"}))
    check(x[0].status_code == 503 and "kaputt" in b.solo, "Abbruch: nur Fehlermeldung, Endpunkt gemerkt")
    x, y = await asyncio.gather(frage("kaputt", {"server": "a"}), frage("team", {"server": "a"}))
    check(x[0].status_code == 503 and y[0].status_code == 200, "danach stört der kaputte Endpunkt die anderen nicht")
    lage["art"] = "gut"

    # falscher Schlüssel
    r = await c.post("/minecraft_netz.php", json={"server": "a"}, headers={"X-Netz-Key": "f" * 48})
    check(r.status_code == 403 and not b.pause_bis, "falscher Schlüssel → 403, keine Pause")
    r = await c.post("/minecraft_netz.php", json={}, headers={"X-Netz-Key": "kurz"})
    check(r.status_code == 403, "zu kurzer Schlüssel geht nicht raus")
    check((await c.post("/../../etc/passwd", json={})).status_code == 404, "fremde Adresse → 404")

    # Störung: sofortige Antwort ohne neuen Aufruf, danach wieder normal
    lage["art"] = "weg"
    rufe.clear()
    r, _ = await frage("", {"server": "a"})
    n = len(rufe)
    x = await asyncio.gather(*[frage("", {"server": "a"}) for _ in range(20)])
    check(r.status_code == 503 and n == 1 and len(rufe) == 1 and all(y[0].status_code == 503 and y[1] < 0.2 for y in x), "Störung: 1 Versuch, 20 weitere Abfragen belasten die Seite nicht")
    check(9 <= b.pause <= 10 and b.stand()["fehler"], "Pause 10 s, steht in der Anzeige")
    check(sum("antwortet nicht" in x for x in konsole) == 1 and "antwortet seit" in b.bericht(), "Störung steht einmal in der Konsole")
    lage["art"] = "gut"
    b.pause_bis = 0.0
    r, _ = await frage("", {"server": "a"})
    check(r.status_code == 200 and b.pause == 0, "danach läuft es von selbst weiter")
    check("antwortet wieder" in konsole[-1] and not b.weg_seit, "Ende der Störung steht in der Konsole")

    # Webseite noch ohne Bündel
    lage["art"] = "alt"
    r, _ = await frage("style", {"server": "a"})
    check(r.json().get("einzeln") == "minecraft_style_netz.php", "Webseite ohne Bündel: einzeln weiterreichen")
    lauf.cancel()
    print("\n" + ("ALLES OK" if not fehler else f"{len(fehler)} FEHLER"))
    return 1 if fehler else 0


sys.exit(asyncio.run(main()))
