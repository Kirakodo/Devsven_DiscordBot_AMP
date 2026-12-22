"""Jarvis und Bot-Server zusammen (echter Code von beiden, ohne Netz): verbinden, umziehen, Fenster/Werkzeug/Sprache in Jarvis
landen beim Bot-Server, der Bot-Server fragt Jarvis über die Brücke (voller Jarvis, Push, Gedächtnis), Jarvis aus → Bot-Server
arbeitet weiter, zurückholen.
Braucht einen Jarvis-Checkout: ../Jarvis_AMP neben diesem Repo oder JARVIS_REPO=<Pfad>. Ohne Checkout wird der Test übersprungen.
Aufruf: python tests/zusammen_test.py
"""
import asyncio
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
JV = Path(os.environ.get("JARVIS_REPO") or ROOT.parent / "Jarvis_AMP")
if not (JV / "server" / "hud" / "hud_server.py").exists():
    print("Übersprungen: kein Jarvis-Checkout (JARVIS_REPO setzen)")
    sys.exit(0)
if "def _dc_extern" not in (JV / "server" / "hud" / "hud_server.py").read_text(encoding="utf-8").split("# Bot-Server für die Discord-Bots", 1)[-1]:
    print("Übersprungen: dieser Jarvis-Stand kennt den Bot-Server noch nicht")
    sys.exit(0)
tmp = Path(tempfile.mkdtemp(prefix="dcb-jv-"))
(tmp / "jv").mkdir()
(tmp / "bs").mkdir()
shutil.copy2(JV / "server" / "hud" / "hud_server.py", tmp / "jv" / "hud_server.py")
(tmp / "jv" / "autoupdate.flag").write_text("0", encoding="ascii")
shutil.copy2(ROOT / "server" / "botserver.py", tmp / "bs" / "botserver.py")
for k in [k for k in os.environ if k.startswith(("JARVIS_", "OPENJARVIS_", "DCB_"))]:
    os.environ.pop(k)
os.environ["JARVIS_DISCORD_OFF"] = "1"
os.environ["JARVIS_DATA_DIR"] = str(tmp / "jv" / "data")
os.environ["DCB_DATA_DIR"] = str(tmp / "bs" / "data")
os.chdir(tmp / "jv")
sys.path[:0] = [str(tmp / "jv"), str(tmp / "bs")]
import hud_server as jv  # noqa: E402
import botserver as bs  # noqa: E402
import httpx  # noqa: E402

fehler = []


def check(ok, msg):
    print(("OK   " if ok else "FEHL ") + str(msg)[:300])
    if not ok:
        fehler.append(str(msg)[:300])


TOKEN = "MTIzNDU2Nzg5MDEyMzQ1Njc4" + "." + "GaBcDe" + "." + "abcdefghijklmnopqrstuvwxyz0123456789AB"  # Attrappe
JARVIS_AN = {"an": True}


# Jarvis → Bot-Server
async def jv_req(method, path, body=None, params=None, timeout=30.0, conf=None):
    c = conf or jv._dcs_conf()
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=bs.app, client=("10.1.1.1", 4000)), base_url="https://bs") as hc:
        r = await hc.request(method, path, json=body, params=params, headers={"X-Bot-Key": str(c.get("key") or "")})
    jv._dcs.update(online=r.status_code != 401, t=jv.time.time(), fehler="")
    return r
jv._dcs_req = jv_req


# Bot-Server → Jarvis (Brücke)
async def bs_call(art, timeout=30.0, **kw):
    if not JARVIS_AN["an"]:
        bs._jv.update(online=False, fehler="aus")
        return None
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=jv.app), base_url="https://jv") as hc:
        r = await hc.post("/j/discord/bruecke", json={"art": art, **kw}, headers={"X-Bot-Key": bs._bot_key()})
    bs._jv.update(online=r.status_code == 200)
    return r.json() if r.status_code == 200 else None
bs._jv_call = bs_call


async def main():
    jv._db_init()
    jv._listen_init()
    c = httpx.AsyncClient(transport=httpx.ASGITransport(app=jv.app), base_url="http://jarvis")
    ctx = {"dev": "t", "origin": "test"}

    # Jarvis hat einen Bot, devsven, Besitzer, Automatik
    s = jv._secrets_load()
    s.update(discord_bots=[{"id": "b1", "name": "DJ Jarvis", "token": TOKEN, "rolle": "beides", "autostart": True, "jarvis": True}],
             systems=[{"id": "d1", "type": "devsven", "url": "https://devsven.de/_scripts/php/interface/apps_jarvis.php", "password": "dsv"}])
    jv._secrets_save(s)
    jv._kv_set("discord_besitzer", [{"id": "42", "name": "Sven"}])
    jv._dca_set("b1", "willkommen", {"an": True, "kanal": "willkommen", "text": "Hallo {user}"})

    # Bot-Server startet keine echten Bots
    gestartet = []

    async def bs_start(bid):
        gestartet.append(bid)
        bs._dc_run[bid] = {"status": "online", "client": type("Cl", (), {"guilds": [], "user": None})()}
        return {"ok": True, "meldung": "startet"}

    async def bs_stop(bid):
        bs._dc_run.pop(bid, None)
        return {"ok": True}
    bs.dc_start, bs.dc_stop = bs_start, bs_stop

    # Verbinden + Umziehen über das Fenster
    r = (await c.post("/j/discord/server", json={"aktion": "verbinden", "url": "bots.example:8790", "schluessel": bs._bot_key()})).json()
    check(r.get("ok"), f"Jarvis verbindet den Bot-Server: {r.get('meldung') or r.get('fehler')}")
    r = (await c.post("/j/discord/server", json={"aktion": "umziehen"})).json()
    await asyncio.sleep(0.1)
    check(r.get("ok") and jv._dc_extern() and gestartet == ["b1"], f"Umgezogen, Bot läuft auf dem Bot-Server: {r.get('meldung') or r.get('fehler')}")
    check(bs._dc_bot("b1")["token"] == TOKEN and bs._dsv_sys()["password"] == "dsv", "Token + devsven-Zugang auf dem Bot-Server")
    check(bs._dca_cfg(bs._dc_bot("b1"))["willkommen"]["an"] and bs._kv_get("discord_besitzer")[0]["id"] == "42", "Automatik + Besitzer mit umgezogen")
    check(bs._secrets_load()["jarvis"]["url"] == f"https://10.1.1.1:{jv.PORT}", "Bot-Server kennt Jarvis' Adresse")

    # Fenster in Jarvis zeigt den Bot-Server
    g = (await c.get("/j/discord")).json()
    check(g["bots"][0]["name"] == "DJ Jarvis" and g["bots"][0]["status"] == "online" and g["botserver"]["extern"], "Fenster: Bot vom Bot-Server, online")
    r = (await c.post("/j/discord", json={"aktion": "speichern", "id": "b1", "werte": {"name": "DJ Sven"}})).json()
    check(bs._dc_bot("b1")["name"] == "DJ Sven", f"Ändern im Jarvis-Fenster ändert den Bot auf dem Bot-Server: {r.get('meldung') or r.get('fehler')}")
    a = (await c.get("/j/discord/auto", params={"bot": "b1"})).json()
    check(a.get("auto", {}).get("willkommen", {}).get("an") is True and a.get("form"), f"Automatik-Reiter kommt vom Bot-Server: {str(a)[:200]}")

    # Werkzeug + Sprache in Jarvis
    r = await jv.tool_run("discord_bots", {}, ctx)
    check("DJ Sven" in str(r), f"Werkzeug discord_bots läuft auf dem Bot-Server: {str(r)[:120]}")
    nl = jv.dc_nl("Discord Willkommen aus")
    r = await jv.tool_run(nl["tool"][0], nl["tool"][1], ctx)
    check(r.get("_needs_ok"), "Ändern per Sprache: Jarvis fragt vorher")
    r = await jv.tool_run(nl["tool"][0], nl["tool"][1], ctx, confirmed=True)
    check(not bs._dca_cfg(bs._dc_bot("b1"))["willkommen"]["an"], f"Nach Ja: auf dem Bot-Server aus ({r.get('meldung') or r.get('fehler')})")

    # Bot-Server fragt Jarvis
    seen_wer = []
    async def assist(text, hist, dev="", ua="", wer=""):
        seen_wer.append(wer)
        return {"text": f"Jarvis erledigt: {text}"}
    jv._ha_assist_run = assist
    ans = await bs.dc_frage(bs._dc_bot("b1"), "Mach das Licht an", "42", "Sven", "k1")
    check(ans == "Jarvis erledigt: Mach das Licht an", f"Besitzer in Discord bekommt vollen Jarvis: {ans}")
    if any(seen_wer):  # älteres Jarvis kennt die Person noch nicht
        check(seen_wer == ["42"], f"Jarvis weiß, wer gefragt hat (Rückfragen nur für diese Person): {seen_wer}")
    pushes, fakten = [], []
    jv.push_app = lambda text, title="", *a, **k: pushes.append(text) or (True, "")
    jv.fact_add = lambda text, *a, **k: fakten.append(text) or 1
    bs.push_app("Neues Ticket von Anna", "Discord · Support", kind="discord")
    bs.fact_add("DJ ist auf Server X", "fakt", "Discord", "discord:b1:1", "ok", unique_ref=True)
    await asyncio.sleep(0.2)
    await bs._jv_flush()
    check(pushes == ["Neues Ticket von Anna"] and fakten == ["DJ ist auf Server X"], "Push + Gelerntes kommen bei Jarvis an")

    # Jarvis aus: Bots laufen weiter, Antworten ohne Jarvis, Push wartet
    JARVIS_AN["an"] = False
    bs._ki_eigen_alt = bs._ki_eigen

    async def ki(msgs, *a, **k):
        return {"text": "eigene KI antwortet"}
    bs._ki_eigen = ki
    ans = await bs.dc_frage(bs._dc_bot("b1"), "Wie spät ist es?", "777", "Gast", "k2")
    check(bs._dc_status("b1") == "online", "Jarvis aus: Bot bleibt online")
    b1 = bs._dc_bot("b1")
    b1.setdefault("gruppen", [])
    ans2 = await bs.dc_frage(b1, "Licht an", "42", "Sven", "k3")
    check("eigene KI antwortet" in ans2 and "ohne Werkzeuge" in ans2, f"Jarvis aus: Besitzer bekommt Antwort ohne Werkzeuge: {ans2[:80]}")
    bs.push_app("Ticket während Jarvis aus", "Discord")
    await asyncio.sleep(0.1)
    check(len(bs._kv_get("jarvis_warteschlange") or []) == 1 and not pushes[1:], "Push wartet, solange Jarvis aus ist")
    JARVIS_AN["an"] = True
    await bs._jv_flush()
    check(pushes[-1] == "Ticket während Jarvis aus", "Jarvis wieder da: Push nachgereicht")

    # Zurückholen
    jv_started = []

    async def jv_start(bid):
        jv_started.append(bid)
        return {"ok": True}
    jv.dc_start = jv_start
    r = (await c.post("/j/discord/server", json={"aktion": "zurueckholen"})).json()
    check(r.get("ok") and not jv._dc_extern() and jv._dc_bots()[0]["name"] == "DJ Sven" and jv_started == ["b1"], f"Zurückgeholt: {r.get('meldung') or r.get('fehler')}")
    check(not bs._dc_run and not bs._dc_bot("b1")["autostart"], "Auf dem Bot-Server aus (nicht doppelt)")
    check(not jv._dca_cfg(jv._dc_bot("b1"))["willkommen"]["an"], "Änderungen vom Bot-Server sind wieder in Jarvis")

    await c.aclose()
    print()
    print("Alles OK" if not fehler else f"{len(fehler)} Fehler:\n- " + "\n- ".join(fehler))
    return 1 if fehler else 0


sys.exit(asyncio.run(main()))
