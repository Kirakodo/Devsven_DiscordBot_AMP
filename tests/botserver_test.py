"""Botserver selbst: Schlüssel, Umzug aus Jarvis und zurück, Werkzeuge für Jarvis, Brücke (Jarvis an/aus: KI, voller Jarvis,
Push/Gedächtnis in der Warteschlange), App-Alarme, Konsole, Selbst-Update-Anfrage. Kein Netz nötig.
Aufruf: python tests/botserver_test.py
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
tmp = Path(tempfile.mkdtemp(prefix="dcb-"))
shutil.copy2(ROOT / "server" / "botserver.py", tmp / "botserver.py")
for k in [k for k in os.environ if k.startswith(("DCB_", "JARVIS_"))]:
    os.environ.pop(k)
os.environ["JARVIS_DISCORD_OFF"] = "1"     # keine Hintergrund-Schleifen im Test
os.environ["DCB_DATA_DIR"] = str(tmp / "data")
os.chdir(tmp)
sys.path.insert(0, str(tmp))
import botserver as b  # noqa: E402
_beenden_echt = b._dcb_beenden
import httpx  # noqa: E402

fehler = []


def check(ok, msg):
    print(("OK   " if ok else "FEHL ") + str(msg)[:300])
    if not ok:
        fehler.append(str(msg)[:300])


TOKEN = "MTIzNDU2Nzg5MDEyMzQ1Njc4" + "." + "GaBcDe" + "." + "abcdefghijklmnopqrstuvwxyz0123456789AB"  # Attrappe


async def main():
    c = httpx.AsyncClient(transport=httpx.ASGITransport(app=b.app, client=("10.0.0.5", 5555)), base_url="http://test")
    key = b._bot_key()
    check(key.startswith("dcb_") and len(key) > 20 and (tmp / "data" / "schluessel.txt").exists(), "Schlüssel einmal erzeugt und gespeichert")
    check(b._bot_key() == key, "Schlüssel bleibt gleich")
    os.environ["DCB_KEY"] = "kurz"
    check(b._bot_key() == key, "Zu kurzer Schlüssel aus AMP wird ignoriert")
    os.environ.pop("DCB_KEY")
    H = {"X-Bot-Key": key}

    # Zugang
    r = await c.get("/health")
    check(r.status_code == 200 and r.json().get("dienst") == "discord-bot-server", "/health ohne Schlüssel")
    r = await c.get("/api/status")
    check(r.status_code == 401, "Ohne Schlüssel: 401")
    r = await c.get("/j/discord", headers={"X-Bot-Key": "falsch"})
    check(r.status_code == 401, "Falscher Schlüssel: 401")
    import base64
    r = await c.get("/api/status", headers={"Authorization": "Basic " + base64.b64encode(f"x:{key}".encode()).decode()})
    check(r.status_code == 200 and r.json().get("ok"), "Browser-Anmeldung mit Schlüssel als Passwort")
    r = await c.get("/", headers=H)
    check(r.status_code == 200 and "Devsven Botserver" in r.text, "Startseite")

    # Umzug aus Jarvis
    started = []

    async def fake_start(bid):
        started.append(bid)
        b._dc_run[bid] = {"status": "online"}
        return {"ok": True, "meldung": "startet"}

    async def fake_stop(bid):
        b._dc_run.pop(bid, None)
        return {"ok": True}
    b.dc_start, b.dc_stop = fake_start, fake_stop
    daten = {"secrets": {"discord_bots": [{"id": "b1", "name": "DJ Jarvis", "token": TOKEN, "rolle": "beides", "autostart": True},
                                          {"id": "b2", "name": "Ruhig", "token": TOKEN, "rolle": "fragen", "autostart": False}],
                         "spotify_client_id": "cid", "spotify_refresh_token": "rt1", "github_token": "ght",
                         "systems": [{"id": "d1", "type": "devsven", "url": "https://devsven.de/_scripts/php/interface/apps_jarvis.php", "password": "k"}],
                         "ki": [{"provider": "openai", "url": "https://ki.example/v1", "key": "sk", "model": "m1"}], "fremd": "nein"},
             "kv": {"discord_besitzer": [{"id": "42", "name": "Sven"}], "dca_xp": {"b1:1:2": {"xp": 7}}, "dcx_offen": [], "user_name": "Sven", "tool_policy": {"x": 1}},
             "jarvis": {"port": 8765}}
    r = (await c.post("/api/umzug", json=daten, headers=H)).json()
    await asyncio.sleep(0.1)
    s = b._secrets_load()
    check(r.get("ok") and r["bots"] == 2 and len(b._dc_bots()) == 2 and "fremd" not in s, f"Umzug: {r}")
    check(s["jarvis"]["url"] == "https://10.0.0.5:8765", f"Jarvis-Adresse aus der Anfrage + Port: {s['jarvis']['url']}")
    check(b._kv_get("discord_besitzer")[0]["id"] == "42" and b._kv_get("user_name") == "Sven" and b._kv_get("tool_policy") is None, "Nur Discord-Daten übernommen")
    check(b._dsv_sys() and b._dsv_sys()["password"] == "k", "devsven-Zugang da (Abgleich läuft von hier)")
    check(b._sp_ready() and b._ki_confs()[0]["model"] == "m1", "Spotify + KI da")
    check(started == ["b1"], f"Nur Bots mit Autostart gestartet: {started}")
    r = (await c.get("/api/status", headers=H)).json()
    check(len(r["bots"]) == 2 and r["devsven"]["verbunden"] and r["spotify"], "Status zeigt Bots, devsven, Spotify")
    r = (await c.get("/j/discord", headers=H)).json()
    check(len(r["bots"]) == 2 and TOKEN not in str(r), "Fenster-Daten wie in Jarvis, ohne Token")
    r = (await c.get("/api/export", headers=H)).json()
    check(r["secrets"]["discord_bots"][0]["token"] == TOKEN and "dca_xp" in r["kv"] and "jarvis_warteschlange" not in r["kv"], "Export für Zurückholen")

    # Werkzeuge für Jarvis
    r = (await c.get("/api/werkzeuge", headers=H)).json()
    namen = {t["name"] for t in r["werkzeuge"]}
    check({"discord_abspielen", "discord_steuern", "discord_status", "discord_regel", "discord_kick_ban"} <= namen and "fn" not in str(r)[:2000], f"{len(namen)} Werkzeuge")
    r = (await c.post("/api/werkzeug", json={"name": "discord_bots", "args": {}, "ctx": {"dev": "t"}}, headers=H)).json()
    check("DJ Jarvis" in str(r.get("ergebnis")), f"Werkzeug läuft hier: {str(r)[:120]}")
    r = (await c.post("/api/werkzeug", json={"name": "gibtsnicht", "args": {}}, headers=H)).json()
    check("gibt es auf dem Botserver nicht" in (r.get("fehler") or ""), "Unbekanntes Werkzeug")

    # Brücke: Jarvis an
    calls = []

    async def jarvis_an(art, timeout=30.0, **kw):
        calls.append((art, kw))
        b._jv.update(online=True)
        if art == "ki":
            return {"ok": True, "antwort": {"text": "von Jarvis-KI"}}
        if art == "assist":
            return {"ok": True, "antwort": {"text": "voller Jarvis: " + kw["text"]}}
        return {"ok": True}
    b._jv_call = jarvis_an
    a = await b.ai_chat([{"role": "user", "content": "Hi"}], 100, 0.5)
    check(a["text"] == "von Jarvis-KI", "KI über Jarvis, wenn Jarvis an ist")
    r = await b._ha_assist_run("Licht an", [{"role": "user", "content": "Licht an"}], dev="discord", wer="42")
    check(calls[-1][1].get("wer") == "42", "Botserver schickt mit, wer fragt (Rückfragen nur für diese Person)")
    check(r["text"] == "voller Jarvis: Licht an", "Besitzer bekommen den vollen Jarvis")
    b.push_app("Neues Ticket", "Discord · Support", kind="discord")
    b.fact_add("Bot ist auf Server X", "fakt", "Discord", "discord:b1:1", "ok", unique_ref=True)
    await asyncio.sleep(0.05)
    await b._jv_flush()
    pk = [kw for art, kw in calls if art == "paket"]
    alle = [e for p in pk for e in p["eintraege"]]
    check({e["art"] for e in alle} == {"push", "fakt"} and not b._kv_get("jarvis_warteschlange"), f"Push + Gelerntes an Jarvis geschickt ({len(alle)})")

    # Brücke: Jarvis aus → eigene KI, Warteschlange
    async def jarvis_aus(art, timeout=30.0, **kw):
        b._jv.update(online=False, fehler="weg")
        return None
    b._jv_call = jarvis_aus

    class FakeKI:
        def __init__(self, *a, **k):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def post(self, url, json=None, headers=None):
            FakeKI.last = (url, json, headers)
            return httpx.Response(200, json={"choices": [{"message": {"content": "<think>x</think>eigene KI"}}]})
    real_client = b.httpx.AsyncClient
    b.httpx.AsyncClient = FakeKI
    b.kis_uebernehmen({"fragen": {"an": True, "t": 1}, "jarvis_aus": {"an": True, "t": 1}})   # bezahlte KI ist am Anfang aus (ki_schalter_test.py)
    a = await b.ai_chat([{"role": "user", "content": "Hi"}], 100, 0.5)
    check(a["text"] == "eigene KI" and FakeKI.last[0] == "https://ki.example/v1/chat/completions" and "Bearer sk" in FakeKI.last[2]["Authorization"],
          "Jarvis aus: eigene KI (aus Jarvis übernommen)")
    r = await b._ha_assist_run("Licht an", [{"role": "user", "content": "Licht an"}])
    check("eigene KI" in r["text"] and "ohne Werkzeuge" in r["text"], "Jarvis aus: Besitzer bekommt Antwort mit Hinweis")
    b.httpx.AsyncClient = real_client
    b.push_app("Ticket 2", "Discord")
    await asyncio.sleep(0.05)
    check(len(b._kv_get("jarvis_warteschlange") or []) == 1, "Jarvis aus: Push wartet")
    b._jv_call = jarvis_an
    await b._jv_flush()
    check(not b._kv_get("jarvis_warteschlange"), "Jarvis wieder da: nachgereicht")
    b._jv_call = jarvis_aus
    for i in range(b.JV_QUEUE_MAX + 20):
        b._jv_queue("push", text=str(i))
    await asyncio.sleep(0.05)
    check(len(b._kv_get("jarvis_warteschlange")) <= b.JV_QUEUE_MAX, "Warteschlange begrenzt")

    # Jarvis meldet sich / Spotify
    r = (await c.post("/api/spotify", json={"spotify_refresh_token": "rt9"}, headers=H)).json()
    check(r.get("ok") and b._secrets_load()["spotify_refresh_token"] == "rt9" and b._kv_get("sp_rt_gemeldet") == "rt9", "Neuer Spotify-Schlüssel von Jarvis")

    # App-Alarm
    seen = []
    b._dca_task = lambda coro: (seen.append(coro.cr_code.co_name), coro.close())
    r = (await c.post("/api/alarm", json={"art": "raise", "key": "site:shop", "level": "rot", "source": "Apps", "text": "Shop ist nicht erreichbar"}, headers=H)).json()
    r = (await c.post("/api/alarm", json={"art": "clear", "key": "site:shop"}, headers=H)).json()
    check(r.get("ok") and seen == ["_dca_app_alarm", "_dca_app_alarm"], f"Alarm + Entwarnung gehen an Discord: {seen}")

    # Zurückholen: hier aus
    r = (await c.post("/api/bots/aus", headers=H)).json()
    check(r.get("ok") and not b._dc_run and all(not x.get("autostart") for x in b._dc_bots()), "Bots aus und ohne Autostart")

    # Konsole
    import io
    import contextlib
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        await b._konsole("status")
        await b._konsole("bots")
        await b._konsole("schluessel")
        await b._konsole("start Ruhig")
        await b._konsole("start gibtsnicht")
        await b._konsole("quatsch")
    o = out.getvalue()
    check("0 von 2 online" in o and "DJ Jarvis" in o and key in o and "Ruhig: startet" in o and "nicht gefunden" in o and "„quatsch“ gibt es nicht" in o, o[:400])

    # Konsole: eine kurze Meldung statt zwei langen (Sven 23.12.)
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        g = ("Dem Bot fehlt im Sprachkanal „___hidden___“ das Recht „Kanal ansehen“. In Discord: Kanal bearbeiten → Berechtigungen → Rolle des Bots → "
             "„Kanal ansehen“, „Verbinden“ und „Sprechen“ erlauben.")
        b.print(f"[Discord] 24/7-Kanal Bot_System › ___hidden___: {g}", flush=True)
        b.event(f"Discord: Bot_System kommt nicht in den 24/7-Kanal ___hidden___: {g[:160]}")
        b.print("[Discord] 24/7-Kanal DJ › Musik: Zeitüberschreitung (Versuch 5, nächster in 15 min)")
        b.event("Discord: DJ ist im 24/7-Kanal Musik")
        b.event("Jarvis: verbunden")
    z = out.getvalue().splitlines()
    check(z == ["[Discord] Bot_System kommt nicht in seinen 24/7-Kanal: Recht „Kanal ansehen“ fehlt. In Discord der Bot-Rolle in diesem Kanal „Kanal ansehen“, „Verbinden“ und „Sprechen“ erlauben.",
                "[Discord] DJ kommt nicht in den 24/7-Kanal „Musik“: Zeitüberschreitung (Versuch 5, nächster in 15 min)",
                "[Discord] DJ ist im 24/7-Kanal Musik", "[Bots] Jarvis: verbunden"], f"Konsole ohne doppelte Meldungen: {z}")

    # Selbst-Update: Anfrage für start.sh, Dienst endet mit 42
    ende = []
    b._dcb_beenden = lambda code: ende.append(code)
    b.dcb_update_anfordern("a" * 40, "test")
    req = (tmp / "data" / "selfupdate.req").read_text(encoding="utf-8").split("\n")
    check(req[0] == "a" * 40 and ende == [42], "Update-Anfrage + Code 42")

    # AMP-Vorlage passt zum Dienst
    import json as _json
    kvp = (ROOT / "discordbots.kvp").read_text(encoding="utf-8")
    cfg = _json.loads((ROOT / "discordbotsconfig.json").read_text(encoding="utf-8"))
    felder = {f["FieldName"] for f in cfg}
    env = _json.loads(kvp.split("App.EnvironmentVariables=", 1)[1].split("\n", 1)[0])
    used = {v.strip("{}") for v in env.values() if not v.startswith("{{$")}
    check(used <= felder, f"Alle AMP-Felder vorhanden: {used - felder}")
    import re as _re
    src = (ROOT / "server" / "botserver.py").read_text(encoding="utf-8")
    envs = set(_re.findall(r'_env\("(DCB_[A-Z_]+)"', src)) | set(_re.findall(r'os\.environ\.get\("(DCB_[A-Z_]+)"', src))
    check(set(env) <= envs | {"DCB_DATA_DIR"}, f"Jede AMP-Variable wird gelesen: {set(env) - envs}")
    rx = kvp.split("Console.AppReadyRegex=", 1)[1].split("\n", 1)[0]
    check(_re.match(rx.replace("(?<", "(?P<"), "Discord-Bot-Server bereit: https://1.2.3.4:8790"), "Bereit-Meldung passt zur AMP-Regel")
    check("App.ExitString=stop" in kvp and "App.HasWriteableConsole=True" in kvp, "Stopp über Konsole")

    # devsven.de sieht beim Abgleich, dass der Botserver die Bots betreibt
    gesendet = []

    async def _fake_dsv(aktion, **kw):
        gesendet.append((aktion, kw))
        return {"bots": [], "befehle": []}
    alt = b._dc_dsv_jarvis
    b._dc_dsv_jarvis = _fake_dsv
    b._jv["online"] = False
    try:
        await b.dc_dsv_sync()
    except Exception as exc:  # Rest des Abgleichs ist nicht Thema dieses Tests
        print("     (Abgleich danach:", type(exc).__name__, exc, ")")
    b._dc_dsv_jarvis = alt
    kw = gesendet[0][1] if gesendet else {}
    check(gesendet and gesendet[0][0] == "sync" and kw.get("quelle") == "botserver" and kw.get("version") == b.bot_version()
          and kw.get("jarvis", {}).get("online") is False, f"Abgleich meldet Botserver + Jarvis-Zustand: {kw.get('quelle')}, {kw.get('jarvis')}")
    gesendet.clear()

    # YouTube-Cookies von Jarvis (auch nach Neuaufsetzen), Kopie bleibt bei Ausfall
    s = b._secrets_load()
    s["jarvis"] = {"url": "https://jarvis.example:8765", "insecure": True}
    b._secrets_save(s)
    pings = []
    CK = "# Netscape HTTP Cookie File\n.youtube.com\tTRUE\t/\tTRUE\t1999999999\tSID\tabc\n"

    async def jarvis_ping(art, timeout=30.0, **kw):
        pings.append((art, kw))
        b._jv.update(online=True)
        if art == "ping":
            return {"ok": True, **({} if kw.get("yt_hash") == "h1" else {"yt_cookies": CK, "yt_hash": "h1"})}
        return {"ok": True}

    async def eine_runde():
        b._jv_call = jarvis_ping
        alt_sleep, n = b.asyncio.sleep, [0]

        async def sleep(t, *a, **k):
            n[0] += 1
            if n[0] > 1:
                raise asyncio.CancelledError
            await alt_sleep(0)

        b.asyncio.sleep = sleep
        try:
            await b._jv_loop()
        except asyncio.CancelledError:
            pass
        finally:
            b.asyncio.sleep = alt_sleep

    ck = b.DC_DIR / "cookies.txt"
    ck.unlink(missing_ok=True)
    await eine_runde()
    check(ck.exists() and ck.read_text(encoding="utf-8") == CK and b._kv_get("yt_hash") == "h1" and pings[0][1]["status"].get("yt") is not None,
          "Botserver ohne Cookies holt sie beim Ping von Jarvis und meldet seinen YouTube-Stand")
    pings.clear()
    await eine_runde()
    check(pings[0][1].get("yt_hash") == "h1", "nächster Ping schickt den Stand mit (keine Cookies nochmal)")
    check(ck.exists(), "Jarvis aus: Cookies bleiben auf dem Botserver")
    b._yt_cookies_schreiben("kaputt", "x")
    check(ck.read_text(encoding="utf-8") == CK, "kaputte Cookies werden nicht übernommen")

    # Heimweg über Jarvis (Home Assistant zuhause)
    def heim_mock(req):
        q = json.loads(req.content)
        if q.get("quelle") == "ytsearch1:weg":
            return httpx.Response(200, json={"fehler": "Home Assistant ist nicht mit Jarvis verbunden"})
        return httpx.Response(200, json={"ok": True, "pfad": "/j/heim/strom/abc", "titel": "Sweet Dreams"})

    real_sync = b.httpx.Client
    b.httpx.Client = lambda **kw: real_sync(transport=httpx.MockTransport(heim_mock), **{k: v for k, v in kw.items() if k != "verify"})
    try:
        b._jv["online"] = True
        r = b._dc_heim_fn("ytsearch1:Sweet Dreams")
        check(r["stream"] == "https://jarvis.example:8765/j/heim/strom/abc" and r["titel"] == "Sweet Dreams", f"Heimweg: Ton kommt über Jarvis ({r.get('stream')})")
        check(r.get("tls_aus") is True, "Heimweg: Jarvis-Zertifikat wird (wie bei der Brücke) nicht geprüft, sonst bricht ffmpeg ab")
        info = b._dc_heim("ytsearch1:Sweet Dreams", {})
        check(info and info.get("tls_aus") and info.get("ueber") == "Home Assistant", "Player bekommt den Hinweis für ffmpeg (-tls_verify 0)")
        try:
            b._dc_heim_fn("ytsearch1:weg")
            check(False, "HA weg -> Fehler")
        except RuntimeError as exc:
            check("nicht mit Jarvis verbunden" in str(exc), "HA weg -> Fehler (dann Spiegel/SoundCloud)")
        b._jv["online"] = False
        check(b._dc_heim_fn("ytsearch1:x") is None, "Jarvis aus -> Heimweg wird übersprungen")
    finally:
        b.httpx.Client = real_sync

    # Beenden hängt nie länger als DCB_STOP_MAX
    beendet = []
    alt_exit, alt_max = b.os._exit, b.DCB_STOP_MAX
    b.os._exit = lambda code: beendet.append(code)
    b.DCB_STOP_MAX = 0.2

    class Srv:
        should_exit = False

    b._server_ref["srv"] = Srv()
    helfer = b._subprocess.Popen(["sleep", "600"])  # steht für den Token-Helfer (Deno)
    b._dc_pot_st["proc"] = helfer
    try:
        _beenden_echt(0)
        await asyncio.sleep(0.6)
        check(Srv.should_exit is False and b._server_ref["srv"].should_exit and beendet == [0], "Stop: sauber beenden, sonst nach kurzer Zeit hart")
        check(helfer.poll() is not None, "Stop beendet den Token-Helfer gleich mit (sonst hängt AMP bei „Stopping“)")
        sr = Path(os.environ["DCB_DATA_DIR"]) / "stop.req"
        check(sr.exists(), "Stop hinterlässt stop.req: start.sh startet dann nicht neu")
        sr.unlink(missing_ok=True)
        check(alt_max <= 10, f"Notaus spätestens nach 10 s ({alt_max})")
    finally:
        b.os._exit, b.DCB_STOP_MAX = alt_exit, alt_max
        b._server_ref.pop("srv", None)

    await c.aclose()

    # Versionsnummer X.Y.N über die Tags (Attrappe als Platten-Zwischenspeicher), ohne Tag das Kürzel
    s1, s2 = "ab" * 20, "cd" * 20
    b.VTAGS_CACHE.parent.mkdir(parents=True, exist_ok=True)
    b.VTAGS_CACHE.write_text(json.dumps({"map": {s1: "1.0.3"}}), encoding="utf-8")
    b._vtags.update(map=None, t=__import__("time").time())
    check(b._vname(s1) == "1.0.3" and b._vname(s1[:12]) == "1.0.3", "Stand -> Version 1.0.3 (auch gekürzt)")
    check(b._vname(s2) == s2[:7] and b._vname("dev") == "dev", "ohne Tag: Kürzel, lokal: dev")
    print()
    print("Alles OK" if not fehler else f"{len(fehler)} Fehler:\n- " + "\n- ".join(fehler))
    return 1 if fehler else 0


sys.exit(asyncio.run(main()))
