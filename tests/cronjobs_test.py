"""Eigene Cronjobs (devsven.de › System › Cronjobs): Adress-Schutz, Zeitplan, Abgleich rein/raus, „Jetzt ausführen“ genau einmal,
Discord-Aktionen nur aus der erlaubten Liste. Kein Netz nötig. Aufruf: python tests/cronjobs_test.py
"""
import asyncio
import datetime as dt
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
tmp = Path(tempfile.mkdtemp(prefix="hud-dcc-"))
shutil.copy2(ROOT / "server" / "botserver.py", tmp / "hud_server.py")
(tmp / "autoupdate.flag").write_text("0", encoding="ascii")
for k in [k for k in os.environ if k.startswith(("JARVIS_", "OPENJARVIS_"))]:
    os.environ.pop(k)
os.environ["JARVIS_DISCORD_OFF"] = "1"
os.chdir(tmp)
sys.path.insert(0, str(tmp))
import hud_server as h  # noqa: E402
sys.path.insert(0, str(ROOT / "tests"))
import _jarvis_attrappe  # noqa: E402
_jarvis_attrappe.einbauen(h)

fehler = []


def check(ok, msg):
    print(("OK   " if ok else "FEHL ") + str(msg)[:300])
    if not ok:
        fehler.append(str(msg)[:300])


def fake_dns(host, port, proto=0):
    tab = {"devsven.de": "85.13.1.1", "lokal.test": "127.0.0.1", "intern.test": "192.168.1.20", "amp.test": "10.0.0.5"}
    if host not in tab:
        raise OSError("unbekannt")
    return [(2, 1, 6, "", (tab[host], port))]


h._socket.getaddrinfo = fake_dns


async def main():
    # ---------- Adress-Schutz ----------
    check(h._dcc_adresse_ok("https://devsven.de/x") == "", "https auf öffentliche Adresse erlaubt")
    check("https" in h._dcc_adresse_ok("http://devsven.de/x"), "http abgelehnt")
    for host in ("lokal.test", "intern.test", "amp.test"):
        check("intern" in h._dcc_adresse_ok(f"https://{host}/"), f"{host} (intern) abgelehnt")
    check("DNS" in h._dcc_adresse_ok("https://gibtsnicht.test/"), "unbekannter Name gemeldet")
    r = await h._dcc_url({"url": "https://lokal.test/", "methode": "GET"})
    check(not r["ok"] and "intern" in r["meldung"], f"Aufruf an interne Adresse kommt nie raus: {r}")

    # ---------- Discord-Aktion nur aus erlaubter Liste ----------
    gerufen = []

    async def fake_befehl(c):
        gerufen.append(c)
        return {"ok": True, "meldung": "geschrieben"}
    h._dc_befehl = fake_befehl
    r = await h._dcc_discord({"id": "d1", "name": "Gruß", "befehl": {"aktion": "loeschen", "bot": "b1"}})
    check(not r["ok"] and not gerufen, "Bot löschen als Cronjob gesperrt")
    r = await h._dcc_discord({"id": "d1", "name": "Gruß", "befehl": {"aktion": "nachricht", "bot": "b1", "kanal": "#news", "text": "Hallo"}})
    check(r["ok"] and gerufen and gerufen[-1]["von"] == "Cronjob „Gruß“", f"Nachricht als Cronjob: {r}")

    # ---------- Abgleich rein: Jobs speichern ----------
    jobs = [{"id": "a", "name": "Apps", "an": True, "cron": "*/5 * * * *", "art": "url", "url": "https://devsven.de/c", "geheim": "x"},
            {"id": "b", "name": "Aus", "an": False, "cron": "* * * * *", "art": "url", "url": "https://devsven.de/b"},
            {"id": "c", "name": "Freitag", "an": True, "cron": "0 20 * * 5", "art": "discord", "befehl": {"aktion": "nachricht"}}]
    await h._dca_sync_rein({"cronjobs": jobs}, {})
    gesp = h._dcc_jobs()
    check(len(gesp) == 3 and "geheim" not in gesp[0], "Jobs gespeichert (nur bekannte Felder)")

    # ---------- Zeitplan ----------
    los = []

    async def fake_aus(job, wie="plan"):
        los.append((job["id"], wie))
        return {}
    alt_aus = h.dcc_ausfuehren
    h.dcc_ausfuehren = fake_aus
    tz = h._tz()
    h._dca_now = lambda: dt.datetime(2026, 12, 18, 20, 0, 5, tzinfo=tz)   # Freitag 20:00
    await h._dcc_tick()
    await asyncio.sleep(0)
    check(sorted(x[0] for x in los) == ["a", "c"], f"Fällig um Fr 20:00: a + c, b ist aus → {los}")
    await h._dcc_tick()
    await asyncio.sleep(0)
    check(len(los) == 2, "Gleiche Minute läuft nur einmal")
    h._dca_now = lambda: dt.datetime(2026, 12, 18, 20, 3, 0, tzinfo=tz)
    await h._dcc_tick()
    await asyncio.sleep(0)
    check(len(los) == 2, "20:03 ist nichts fällig")
    h._dca_now = lambda: dt.datetime(2026, 12, 18, 20, 5, 0, tzinfo=tz)
    await h._dcc_tick()
    await asyncio.sleep(0)
    check(los[-1] == ("a", "plan") and len(los) == 3, "20:05 wieder a")

    # ---------- Jetzt ausführen genau einmal ----------
    await h._dca_sync_rein({"cron_jetzt": [{"id": "j1", "job": "b"}]}, {})
    await asyncio.sleep(0)
    await h._dca_sync_rein({"cron_jetzt": [{"id": "j1", "job": "b"}]}, {})
    await asyncio.sleep(0)
    check([x for x in los if x == ("b", "hand")] == [("b", "hand")], "Jetzt ausführen: auch wenn aus, genau einmal")
    h.dcc_ausfuehren = alt_aus

    # ---------- Ergebnisse raus und nach Abgleich weg ----------
    lauf = await h.dcc_ausfuehren({"id": "x", "art": "url", "url": "http://devsven.de/"}, "hand")
    check(not lauf["ok"] and lauf["job"] == "x" and lauf["wie"] == "hand", f"Lauf gespeichert: {lauf}")
    raus = h._dca_sync_raus()
    check(raus.get("cron_kann") == 1 and len(raus.get("cron_laeufe") or []) == 1, "Abgleich raus mit Ergebnis")
    await h._dca_sync_rein({}, raus)
    check(not h._kv_get("dcc_laeufe", []) and len(h._dcc_jobs()) == 3, "Ergebnisse nach Abgleich weg, Jobs bleiben ohne neue Liste")


asyncio.run(main())
print(f"\n{'ALLES OK' if not fehler else str(len(fehler)) + ' FEHLER'}")
sys.exit(1 if fehler else 0)
