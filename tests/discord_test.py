"""Discord-Bots: Einladungs-Link, Spotify-Wünsche (Link, Playlist, Lieblingssongs, „was gerade läuft“ mit Rest der Playlist),
Rechte-Gruppen wie im devsven-Dashboard (Standard-Gruppe, Discord-Rolle, devsven-Verknüpfung, Besitzer, Jarvis aus),
Fragen (Besitzer/Aktionen = voller Jarvis, sonst nur KI, Jarvis aus = keine KI), Warteschlange/Steuerung mit einem
nachgebauten Sprachkanal, HTTP (anlegen ohne Token im Ergebnis, Rechte speichern, löschen), Koppeln, Abgleich mit
devsven.de (neuer Bot mit Token, Änderungen, Befehle, Verknüpfungen) und die Sprache ohne Fenster.
Kein Netz, kein echtes Discord nötig. Aufruf: python tests/discord_test.py
"""
import asyncio
import re as _re
import base64
import os
import shutil
import sys
import tempfile
import time
from pathlib import Path

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

ROOT = Path(__file__).resolve().parent.parent
tmp = Path(tempfile.mkdtemp(prefix="hud-dc-"))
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
import httpx  # noqa: E402

def _jarvis_html() -> str:
    """Jarvis-Fenster (index.html) aus einem Jarvis-Checkout daneben oder JARVIS_HTML, sonst leer (Prüfung entfällt)."""
    for p in (os.environ.get("JARVIS_HTML", ""), str(ROOT.parent / "Jarvis_AMP" / "server" / "hud" / "index.html")):
        if p and Path(p).is_file():
            return Path(p).read_text(encoding="utf-8")
    print("HINWEIS Jarvis-index.html nicht gefunden, Fenster-Abgleich entfällt")
    return ""


fehler = []


def check(ok, msg):
    print(("OK   " if ok else "FEHL ") + str(msg)[:300])
    if not ok:
        fehler.append(str(msg)[:300])


TOKEN = "MTIzNDU2Nzg5MDEyMzQ1Njc4" + "." + "GaBcDe" + "." + "abcdefghijklmnopqrstuvwxyz0123456789AB"  # Attrappe, zusammengesetzt (kein echter Token)


# ---------- nachgebautes Discord (nur was Jarvis anfasst) ----------
class FakeVC:
    def __init__(self, ch):
        self.channel, self.source, self._play, self._pause = ch, None, False, False

    def is_connected(self):
        return True

    def is_playing(self):
        return self._play and not self._pause

    def is_paused(self):
        return self._pause

    def pause(self):
        self._pause = True

    def resume(self):
        self._pause = False

    def stop(self):
        self._play = False

    async def move_to(self, ch):
        self.channel = ch

    async def disconnect(self, force=False):
        self.channel.guild.voice_client = None


class FakeChan:
    def __init__(self, cid, name, guild, states=None):
        self.id, self.name, self.guild, self.voice_states, self.members = cid, name, guild, states or {}, []

    async def connect(self, self_deaf=True, timeout=20.0):
        self.guild.voice_client = FakeVC(self)
        return self.guild.voice_client


class FakeGuild:
    def __init__(self, gid, name):
        self.id, self.name, self.voice_client, self.icon, self.roles, self.me, self.system_channel = gid, name, None, None, [], None, None
        self.voice_channels = [FakeChan(gid * 10 + 1, "Lobby", self), FakeChan(gid * 10 + 2, "Musik", self, {555: object()})]
        self.text_channels = []


class FakeClient:
    def __init__(self):
        self.guilds = [FakeGuild(7, "Svens Server")]

    def get_guild(self, gid):
        return next((g for g in self.guilds if g.id == gid), None)

    def get_channel(self, cid):
        return next((c for g in self.guilds for c in g.voice_channels if c.id == cid), None)

    async def change_presence(self, activity=None):
        self.presence = getattr(activity, "name", activity)


async def main():
    h._db_init()
    h._listen_init()
    tr = httpx.ASGITransport(app=h.app)
    c = httpx.AsyncClient(transport=tr, base_url="http://test")
    ctx = {"dev": "t", "origin": "test"}

    # ---------- Grundlagen ----------
    inv = h._dc_invite("123")
    check("client_id=123" in inv and "scope=bot+applications.commands" in inv and f"permissions={h.DC_PERMS}" in inv, f"Einladungs-Link {inv}")
    check(h.DC_PERMS & (1 << 21) and h.DC_PERMS & (1 << 20) and h.DC_PERMS & (1 << 28), "Rechte: Verbinden, Sprechen, Rollen verwalten")
    parts = h._dc_split("Satz. " * 800)
    check(len(parts) > 1 and all(len(p) <= 1900 for p in parts), f"Lange Antwort in {len(parts)} Teile geteilt")
    check(h._dc_fmt_t(65) == "1:05" and h._dc_fmt_t(3725) == "1:02:05" and h._dc_fmt_t(0) == "", "Zeitformat")
    try:
        await h._dc_check_token("kein-token")
        check(False, "kaputter Token wird abgelehnt")
    except RuntimeError as exc:
        check("Token" in str(exc), "kaputter Token wird ohne Netz abgelehnt")

    # ---------- Spotify-Wünsche (gemocktes Spotify) ----------
    def tr_(n, art="Daft Punk", ms=200000):
        return {"name": n, "artists": [{"name": art}], "duration_ms": ms, "album": {"images": [{"url": "http://bild"}]}, "type": "track"}
    calls = []

    async def fake_sp(method, path, params=None, body=None):
        calls.append((method, path))
        if path == "/tracks/AAAAAAAAAA":
            return tr_("One More Time")
        if path == "/albums/BBBBBBBBBB":
            return {"name": "Discovery", "images": [], "tracks": {"items": [tr_("One More Time"), tr_("Aerodynamic")]}}
        if path == "/playlists/CCCCCCCCCC":
            return {"name": "Chill"}
        if path == "/playlists/CCCCCCCCCC/items":
            raise h.SpotifyError("weg", "", 404)
        if path == "/playlists/CCCCCCCCCC/tracks":
            return {"items": [{"track": tr_("A")}, {"track": tr_("B")}, {"track": tr_("C")}]}
        if path == "/playlists/DDDDDDDDDD":
            return {"name": "Phonk"}
        if path == "/playlists/DDDDDDDDDD/items":  # Spotify liefert nur 2 je Seite, obwohl 50 angefragt
            off = (params or {}).get("offset", 0)
            names = ["P1", None, "P2", "P3", "P4", "P5"][off:off + 2]  # None = nicht mehr verfügbarer Titel
            return {"items": [{"item": tr_(n) if n else None} for n in names], "total": 6}
        if path == "/playlists/FFFFFFFFFF":
            return {"name": "Lang"}
        if path == "/playlists/FFFFFFFFFF/items":  # 120 Titel, Seiten zu 50, etwas langsam
            off = (params or {}).get("offset", 0)
            if off:
                await asyncio.sleep(0.05)
            return {"items": [{"item": tr_(f"L{i}")} for i in range(off, min(120, off + 50))], "total": 120}
        if path == "/playlists/EEEEEEEEEE":
            return {"name": "Fremd"}
        if path == "/playlists/EEEEEEEEEE/items":
            return {"items": [], "total": 0}
        if path == "/playlists/EEEEEEEEEE/tracks":
            raise h.SpotifyError("Spotify: Forbidden", "", 403)
        if path == "/me/tracks":
            return {"items": [{"track": tr_("Lieblingslied")}]}
        if path == "/me/player":
            return {"item": tr_("B"), "context": {"uri": "spotify:playlist:CCCCCCCCCC"}}
        if path == "/me/playlists":
            return {"items": [{"id": "CCCCCCCCCC", "name": "Chill", "tracks": {"total": 3}}]}
        if path == "/search":
            return {"tracks": {"items": [tr_("Get Lucky")]}}
        if path == "/me/player/pause":
            return {}
        raise h.SpotifyError(f"unerwartet {path}", "", 400)
    h._sp = fake_sp
    h._sp_ready = lambda: True
    t, was = await h._dc_spotify("https://open.spotify.com/intl-de/track/AAAAAAAAAA?si=x")
    check(len(t) == 1 and t[0]["suche"] == "Daft Punk - One More Time" and t[0]["spotify"] and t[0]["dauer"] == 200, f"Spotify-Link Lied -> Suche {t}")
    t, was = await h._dc_spotify("spotify:album:BBBBBBBBBB")
    check(len(t) == 2 and "Discovery" in was, f"Album -> 2 Titel ({was})")
    t, was = await h._dc_spotify("https://open.spotify.com/playlist/CCCCCCCCCC")
    check([x["titel"].split(" –")[0] for x in t] == ["A", "B", "C"], f"Playlist (Ersatz /tracks wenn /items fehlt): {[x['titel'] for x in t]}")
    t, was = await h._dc_spotify("spotify:playlist:DDDDDDDDDD")
    check([x["titel"].split(" –")[0] for x in t] == ["P1", "P2", "P3", "P4", "P5"], f"Playlist ganz geladen, auch bei kleinen Seiten: {[x['titel'] for x in t]}")
    try:
        await h._dc_spotify("spotify:playlist:EEEEEEEEEE")
        check(False, "Fremde Playlist ohne Titel meldet Fehler")
    except h.SpotifyError as exc:
        check("eigene Playlists" in str(exc), f"Fremde Playlist: verständlicher Grund ({exc})")
    t, was = await h._dc_spotify("lieblingssongs")
    check(len(t) == 1 and "Lieblingssongs" in was, "Lieblingssongs")
    t, was = await h._dc_spotify("jetzt")
    check([x["titel"].split(" –")[0] for x in t] == ["B", "C", "A"], f"„Was gerade läuft“ + Rest der Playlist, dann der Anfang: {[x['titel'] for x in t]}")
    t, was = await h._dc_spotify("playlist chill")
    check(len(t) == 3 and "Chill" in was, f"Eigene Playlist per Name ({was})")
    t, was = await h._dc_resolve("spotify playlist chill")
    check(len(t) == 3, f"„spotify playlist chill“ geht an Spotify ({len(t)})")
    t, was = await h._dc_resolve("Get Lucky")
    check(t == [{"suche": "Get Lucky", "titel": "Get Lucky", "von": ""}], f"Text = Suche {t}")
    t, was = await h._dc_resolve("https://www.youtube.com/watch?v=abc")
    check(t[0]["url"].endswith("v=abc"), "YouTube-Link bleibt Link")
    info = h._dc_stream_sync({"url": "https://stream.radio.de/live.mp3"})
    check(info["stream"].endswith("live.mp3"), "Radio-Stream ohne yt-dlp")

    # ---------- Bot anlegen (Token-Prüfung gemockt) ----------
    async def fake_check(tok):
        if tok != TOKEN:
            raise RuntimeError("Discord kennt diesen Token nicht")
        return {"token": tok, "user_id": "900", "name": "JarvisBot", "avatar": "", "app_id": "900", "nachrichten_intent": True}
    h._dc_check_token = fake_check
    started = []

    async def fake_start(bid):
        started.append(bid)
        h._dc_run[bid] = {"status": "online", "client": FakeClient(), "fehler": ""}
        return {"ok": True, "meldung": "startet"}

    async def fake_stop(bid):
        h._dc_run[bid] = {"status": "aus"}
        return {"ok": True, "meldung": "aus"}
    h.dc_start, h.dc_stop = fake_start, fake_stop
    r = (await c.post("/j/discord", json={"aktion": "anlegen", "token": TOKEN, "name": "DJ Jarvis", "rolle": "beides", "persoenlichkeit": "locker"})).json()
    check(r.get("ok") and "permissions=" in r.get("einladen", "") and started, f"Bot angelegt + gestartet: {r.get('meldung')}")
    bid = r["bot"]["id"]
    g = (await c.get("/j/discord")).json()
    check(len(g["bots"]) == 1 and TOKEN not in str(g) and g["bots"][0]["token_ende"].endswith(TOKEN[-4:]), "GET zeigt Bot ohne Token")
    check(g["bots"][0]["jarvis"] is True and [x["id"] for x in g["bots"][0]["gruppen"]] == ["admin", "mitglied", "gast"], "Standard: Jarvis an, Gruppen Admin/Mitglied/Gast")
    r = (await c.post("/j/discord", json={"aktion": "anlegen", "token": "falsch"})).json()
    check(r.get("fehler"), "falscher Token -> Fehler")

    # ---------- Rechte-Gruppen ----------
    b = h._dc_bot(bid)
    check(h._dc_stufe(b, 111, "musik") == 2 and h._dc_stufe(b, 111, "aktionen") == 0, "Unbekannter = Standard-Gruppe Mitglied")
    gr = h._dc_gruppen(b)
    gr[0]["discord_rollen"] = ["42"]
    gr[2]["devsven_gruppen"] = ["Kunden"]
    gr.append({"id": "vertraut", "name": "Vertraut", "rechte": {"musik": 2, "fragen": 1, "aktionen": 1, "verwalten": 0}, "discord_nutzer": ["333"]})
    r = (await c.post("/j/discord", json={"aktion": "speichern", "id": bid, "werte": {"gruppen": gr, "standard_gruppe": "gast"}})).json()
    check(r.get("ok"), "Rechte gespeichert")
    b = h._dc_bot(bid)

    class Mem:
        def __init__(self, uid, roles=()):
            self.id, self.roles, self.display_name = uid, [type("R", (), {"id": x})() for x in roles], f"u{uid}"
    check(h._dc_stufe(b, Mem(111), "musik") == 1, "Standard-Gruppe jetzt Gast: nur wünschen")
    check(h._dc_stufe(b, Mem(112, [42]), "verwalten") == 2, "Discord-Rolle 42 -> Admin")
    check(h._dc_stufe(b, Mem(333), "aktionen") == 1, "Nutzer 333 -> Vertraut (Jarvis-Aktionen)")
    h._kv_set("discord_dsv_links", [{"discord_id": "444", "benutzer": "kunde1", "gruppe_id": "5", "gruppe": "Kunden"}])
    check(h._dc_stufe(b, Mem(444), "musik") == 1 and h._dc_user_gruppen(b, 444)[0]["id"] == "gast", "devsven-Verknüpfung: Gruppe Kunden -> Gast")
    h._kv_set("discord_besitzer", [{"id": "999", "name": "Sven"}])
    check(all(h._dc_stufe(b, 999, k) == h.DC_RECHTE[k][1] for k in h.DC_RECHTE), "Besitzer darf alles")

    # ---------- Fragen ----------
    seen = {}

    async def fake_assist(text, hist, dev="", ua="", wer=""):
        seen["assist"] = (text, dev)
        return {"text": "Voller Jarvis: Licht ist an."}

    async def fake_ai(msgs, *a, **k):
        seen["ai"] = msgs[0]["content"]
        return {"text": "Nur KI."}
    h._ha_assist_run, h.ai_chat = fake_assist, fake_ai
    a = await h.dc_frage(b, "Mach das Licht an", 999, "Sven", "k1", "Server")
    check(a.startswith("Voller Jarvis") and seen["assist"][1] == "discord", "Besitzer -> voller Jarvis")
    a = await h.dc_frage(b, "Wie spät ist es?", 333, "Tom", "k1", "Server", Mem(333))
    check(a.startswith("Voller Jarvis") and "(Discord, Tom)" in seen["assist"][0], "Gruppe mit Jarvis-Aktionen -> voller Jarvis (mit Namen)")
    seen.clear()
    a = await h.dc_frage(b, "Was ist ein Wal?", 111, "Gast", "k1", "Server", Mem(111))
    check(a == "Nur KI." and "assist" not in seen and "keine privaten" in seen["ai"], "Normale Gruppe -> nur KI ohne Privates")
    log = h._kv_get("discord_log", [])
    check(len(log) == 3 and log[-1]["wer"] == "Gast" and log[0]["besitzer"], "Fragen-Protokoll")
    gr = h._dc_gruppen(b)
    for x in gr:
        x["rechte"]["fragen"] = 0
    h._dc_update(bid, {"gruppen": gr})
    a = await h.dc_frage(h._dc_bot(bid), "Hallo?", 111, "Gast", "k1", "Server", Mem(111))
    check("darf deine Gruppe" in a, "Ohne Recht Fragen -> abgelehnt")
    r = await h.tool_run("discord_einstellen", {"jarvis": "aus"}, ctx)
    check(r.get("_needs_ok"), "Bot einstellen fragt vorher (Svens Regel: vor Änderungen Ja/Nein)")
    r = await h.tool_run("discord_einstellen", {"jarvis": "aus"}, ctx, confirmed=True)
    check("Jarvis aus" in r.get("meldung", "") and h._dc_bot(bid)["jarvis"] is False, f"Werkzeug: Jarvis im Bot aus ({r.get('meldung')})")
    a = await h.dc_frage(h._dc_bot(bid), "Hallo?", 999, "Sven", "k1", "Server")
    check("ausgeschaltet" in a, "Jarvis aus -> auch Besitzer bekommt keine KI")
    check(h._dc_stufe(h._dc_bot(bid), Mem(333), "aktionen") == 0, "Jarvis aus -> keine Aktionen")
    h._dc_update(bid, {"jarvis": True})

    # ---------- Musik mit nachgebautem Sprachkanal ----------
    played = []

    def fake_stream(t):
        return {"stream": "http://x/" + (t.get("suche") or t.get("url")), "headers": {}, "titel": t.get("suche") or "Titel", "dauer": 180, "url": "http://yt"}

    async def fake_src(p, vc, info, start):
        played.append((info["stream"], start))
        vc._play, vc._pause = True, False

    async def nothing(*a, **k):
        return None
    stream_echt = h._dc_stream_sync
    h._dc_stream_sync, h._dc_start_source, h._dc_say, h._dc_np_msg = fake_stream, fake_src, nothing, nothing
    h._kv_set("discord_besitzer", [{"id": "555", "name": "Sven"}])  # Besitzer sitzt im Kanal „Musik“
    r = await h.dc_play("Get Lucky", bid)
    cl = h._dc_run[bid]["client"]
    g7 = cl.guilds[0]
    check(r.get("ok") and g7.voice_client and g7.voice_client.channel.name == "Musik" and played[-1][0].endswith("Get Lucky"),
          f"Spielt im Kanal des Besitzers: {r.get('meldung') or r.get('fehler')}")
    r = await h.dc_play("Around the World", bid)
    p = h._dc_find_player(bid)
    check("Warteschlange" in r.get("meldung", "") and len(p["queue"]) == 1, "Zweiter Wunsch kommt in die Warteschlange")
    r = await h.dc_play("spotify playlist chill", bid)
    check(len(p["queue"]) == 4, f"Spotify-Playlist angestellt ({len(p['queue'])})")
    r = await h.dc_control(bid, "entfernen", 2)
    check(r.get("ok") and len(p["queue"]) == 3, "Titel 2 entfernt")
    r = await h.dc_control(bid, "skip")
    check(r.get("ok") and played[-1][0].endswith("Around the World"), f"Skip: {r.get('meldung')}")
    r = await h.dc_control(bid, "wiederholen", "titel")
    await h.dc_control(bid, "skip")
    check(p["loop"] == "titel" and played[-1][0].endswith("Daft Punk - B"), "Skip bei Wiederholen Titel geht trotzdem weiter")
    r = await h.dc_control(bid, "pause")
    check(g7.voice_client.is_paused() and h._dc_np_view(p)["pause"], "Pause")
    r = await h.dc_control(bid, "weiter")
    check(not g7.voice_client.is_paused(), "Weiter")
    n_before = len(played)
    r = await h.dc_control(bid, "lauter")
    check(p["vol"] == 75 and len(played) == n_before + 1 and played[-1][1] >= 0, "Lauter ohne libopus: startet an gleicher Stelle neu")
    r = await h.dc_control(bid, "lautstaerke", 300)
    check(p["vol"] == 150, "Lautstärke begrenzt auf 150")
    alt_q = list(p["queue"])
    p["queue"][:] = [{"titel": "Q1", "suche": "Q1"}, {"titel": "Q2", "suche": "Q2"}, {"titel": "Q3", "suche": "Q3"}]
    r = await h.dc_control(bid, "vorziehen", 3)
    check(r.get("ok") and [t["titel"] for t in p["queue"]] == ["Q3", "Q1", "Q2"], f"Vorziehen: {r}")
    r = await h.dc_control(bid, "liste_leeren")
    check(r.get("ok") and not p["queue"] and p.get("cur"), f"Warteschlange leeren, aktueller Titel bleibt: {r}")
    p["queue"][:] = alt_q
    if p.get("verlauf"):
        vor = p["verlauf"][-1].get("titel")
        cur_alt = (p.get("cur") or {}).get("titel")
        r = await h.dc_control(bid, "zurueck")
        check(r.get("ok") and p["cur"].get("titel") == vor and p["queue"] and p["queue"][0].get("titel") == cur_alt, f"Zurück: {r}")
        await h.dc_control(bid, "skip")
    r = await h.dc_control(bid, "spulen", 30)
    check(r.get("ok") or "spulen" in r.get("fehler", ""), f"Spulen: {r}")
    r = await h.tool_run("discord_laeuft", {}, ctx)
    check("Daft Punk - B" in r.get("meldung", "") or "B –" in r.get("meldung", ""), f"Werkzeug discord_laeuft: {r.get('meldung')}")
    r = await h.tool_run("discord_spotify_uebernehmen", {}, ctx)
    check(r.get("ok") and ("/me/player/pause" in [x[1] for x in calls]), f"Spotify übernehmen + Spotify pausiert: {r.get('meldung') or r.get('fehler')}")
    r = await h.dc_control(bid, "stop")
    check(not p["queue"] and not p["cur"], "Stopp leert alles")
    r = await h.dc_control(bid, "verlassen")
    check(g7.voice_client is None, "Verlassen")

    # ---------- Playlist geht nicht: Grund wird gemeldet, nicht die ganze Playlist durchprobiert ----------
    versuche = []

    def bot_check(t):
        versuche.append(t.get("suche"))
        raise h._DcNichtAbspielbar(t.get("titel") or "", h._dc_grund("ERROR: [youtube] abc: Sign in to confirm you\u2019re not a bot. Use --cookies"))
    h._dc_stream_sync = bot_check
    gesagt = []

    async def say(p_, text):
        gesagt.append(text)
    h._dc_say = say
    r = await h.dc_play("spotify playlist chill", bid)
    check(r.get("fehler") and "Grund:" in r["fehler"] and "Bot-Prüfung" in r["fehler"] and "YouTube anmelden" in r["fehler"],
          f"Grund steht in der Meldung: {r.get('fehler')}")
    check(len(versuche) == 3, f"Nach 3 Fehlschlägen hintereinander Schluss ({len(versuche)} versucht)")
    pf = h._dc_find_player(bid)
    check(pf["queue"] and not pf["cur"], f"Liste bleibt erhalten, Wiedergabe angehalten (Sven 18.12.: Titel nicht verlieren, {len(pf['queue'])} Titel)")
    check(any("Bot-Prüfung" in x for x in gesagt) and not any("Warteschlange ist leer" in x for x in gesagt), "Discord-Kanal bekommt den Grund")
    r = await h._dc_befehl({"aktion": "play", "bot": bid, "suche": "spotify playlist chill"})
    check(not r["ok"] and "Bot-Prüfung" in r["meldung"], f"Protokoll (devsven.de) zeigt den Grund: {r['meldung'][:160]}")
    check("Tonspur" in h._dc_grund("ERROR: [youtube] x: Requested format is not available. Use --list-formats"), "Grund: fehlendes Format/JS-Laufzeit")
    check("ffmpeg fehlt" in h._dc_grund("ffmpeg was not found."), "Grund: ffmpeg fehlt")
    check(h._dc_grund("ERROR: [soundcloud] 123: Irgendwas anderes") == "Irgendwas anderes", "Grund: sonst Originaltext ohne Präfix")

    async def src_kaputt(p_, vc, info, start):
        raise RuntimeError("ffmpeg was not found.")
    h._dc_stream_sync, h._dc_start_source = fake_stream, src_kaputt
    r = await h.dc_play("Get Lucky", bid)
    check(r.get("fehler") and "ffmpeg fehlt" in r["fehler"], f"Fehler beim Starten wird gemeldet statt abzustürzen: {r.get('fehler')}")
    h._dc_start_source, h._dc_say = fake_src, nothing
    await h.dc_control(bid, "verlassen")

    # ---------- weitere Musikquellen (Deezer, Apple Music, Tidal, Webradio, SoundCloud) ohne Netz ----------
    qa = h._dc_quelle_aus_text
    check(qa("lofi auf soundcloud") == ("soundcloud", "lofi"), f"„… auf soundcloud“: {qa('lofi auf soundcloud')}")
    check(qa("Bayern 3 im Radio") == ("radio", "Bayern 3"), "„… im Radio“ -> Webradio")
    check(qa("radio 1live") == ("radio?", "1live"), "„radio X“ -> erst Sender, sonst Lied")
    check(qa("Radio Ga Ga") == ("", "Radio Ga Ga"), "„Radio Ga Ga“ bleibt ein Lied")
    check(qa("youtube Daft Punk") == ("youtube", "Daft Punk") and qa("x", "deezer") == ("deezer", "x"), "Quelle vorn / als Angabe")
    web = {}

    class Resp:
        def __init__(self, url, text=""):
            self.url, self.text = url, text

    async def fake_get(url, params=None, json_=True):
        web.setdefault("urls", []).append(url)
        if "radio-browser" in url:
            n = (params or {}).get("name", "")
            return [{"name": "BAYERN 3", "url_resolved": "https://dispatcher.rndfnk.com/br/br3/live/mp3/mid", "clickcount": 900, "favicon": "f.png"},
                    {"name": "Bayern 3 Xmas", "url": "https://x/xmas.mp3", "clickcount": 5}] if "bayern" in n.lower() else []
        if url == "https://api.deezer.com/playlist/908622995":
            return {"title": "Chillmix", "cover_medium": "c.jpg"}
        if url == "https://api.deezer.com/playlist/908622995/tracks":
            return {"data": [{"title": "Sunset", "duration": 200, "artist": {"name": "Kygo"}, "album": {"cover_medium": "a.jpg"}},
                             {"title": "Ocean", "duration": 180, "artist": {"name": "Lane"}, "album": {}}]}
        if url == "https://api.deezer.com/track/3135556":
            return {"title": "Harder Better Faster Stronger", "duration": 224, "artist": {"name": "Daft Punk"}, "album": {"cover_medium": "d.jpg"}}
        if url == "https://api.deezer.com/search":
            return {"data": [{"id": 3135556, "link": "https://www.deezer.com/track/3135556"}]}
        if url == "https://itunes.apple.com/lookup":
            if (params or {}).get("entity") == "song":
                return {"results": [{"wrapperType": "collection", "collectionName": "Discovery"},
                                    {"wrapperType": "track", "trackName": "One More Time", "artistName": "Daft Punk", "trackTimeMillis": 320000},
                                    {"wrapperType": "track", "trackName": "Aerodynamic", "artistName": "Daft Punk", "trackTimeMillis": 212000}]}
            return {"results": [{"wrapperType": "track", "trackName": "Song " + i, "artistName": "X", "trackTimeMillis": 1000} for i in params["id"].split(",")]}
        if "music.apple.com" in url:
            return Resp(url, '<meta property="og:title" content="Chill &amp; Co"><a href="https://music.apple.com/de/song/a/1111111">'
                             '<a href="https://music.apple.com/de/song/b/2222222">')
        if "tidal.com" in url:
            return Resp(url, '<meta property="og:title" content="Blinding Lights by The Weeknd | TIDAL">')
        raise AssertionError(url)
    h._dc_get = fake_get
    tr, was = await h._dc_resolve("https://www.deezer.com/de/playlist/908622995", "Sven")
    check(len(tr) == 2 and tr[0]["suche"] == "Kygo - Sunset" and tr[0]["meta"] == "deezer" and "Chillmix" in was, f"Deezer-Playlist: {was} {len(tr)}")
    tr, was = await h._dc_resolve("https://www.deezer.com/track/3135556")
    check(tr[0]["suche"] == "Daft Punk - Harder Better Faster Stronger", f"Deezer-Titel: {tr[0]['suche']}")
    tr, was = await h._dc_resolve("Harder Better auf Deezer")
    check(tr and tr[0]["meta"] == "deezer", "Deezer-Suche per Text")
    tr, was = await h._dc_resolve("https://music.apple.com/de/album/discovery/697194953")
    check(len(tr) == 2 and tr[0]["suche"] == "Daft Punk - One More Time" and "Discovery" in was, f"Apple-Music-Album: {was}")
    tr, was = await h._dc_resolve("https://music.apple.com/de/album/discovery/697194953?i=697195462")
    check(len(tr) == 1 and tr[0]["titel"].startswith("Song 697195462"), "Apple-Music-Einzeltitel (?i=)")
    tr, was = await h._dc_resolve("https://music.apple.com/de/playlist/chill/pl.u-abc123")
    check(len(tr) == 2 and "Chill & Co" in was, f"Apple-Music-Playlist über Song-Links: {was}")
    tr, was = await h._dc_resolve("https://tidal.com/browse/track/123")
    check(tr[0]["suche"] == "Blinding Lights by The Weeknd", f"Tidal-Link über Seitentitel: {tr[0]['suche']}")
    tr, was = await h._dc_resolve("radio Bayern 3")
    check(tr[0].get("direkt") and "BAYERN 3" in was and tr[0]["url"].startswith("https://dispatcher"), f"Webradio per Name: {was}")
    info = stream_echt(tr[0])
    check(info["stream"] == tr[0]["url"] and info["live"], "Webradio ohne yt-dlp direkt abgespielt")
    tr, was = await h._dc_resolve("radio unbekannt xyz")
    check(tr[0].get("suche") == "radio unbekannt xyz", "Kein Sender gefunden -> als Lied suchen")
    try:
        await h._dc_resolve("xyz", quelle="radio")
        check(False, "Unbekannter Sender mit quelle=radio meldet Fehler")
    except RuntimeError as exc:
        check("Radiosender" in str(exc), f"Unbekannter Sender: {exc}")
    tr, was = await h._dc_resolve("lofi beats auf soundcloud")
    check(tr[0].get("nur") == "soundcloud" and tr[0]["suche"] == "lofi beats", "SoundCloud-Suche gewählt")
    gesucht = []
    alt_info = h._dc_ytdlp_info
    h._dc_ytdlp_info = lambda src, flat=False, **kw: gesucht.append(src) or {"url": "http://sc/1", "title": "lofi"}
    h._dc_stream_sync = stream_echt
    h._dc_stream_sync(tr[0])
    check(gesucht == ["scsearch5:lofi beats"], f"Nur auf SoundCloud gesucht: {gesucht}")
    # DRM-geschützte SoundCloud-Treffer (None) überspringen, erster freier Treffer spielt
    h._dc_ytdlp_info = lambda src, flat=False, **kw: {"entries": [None, {"url": "http://sc/2", "title": "frei"}]} if kw.get("fehler_ueberspringen") else {}
    check(h._dc_stream_sync(tr[0])["stream"] == "http://sc/2", "DRM-Treffer übersprungen, freier SoundCloud-Treffer spielt")
    h._dc_ytdlp_info = lambda src, flat=False, **kw: {"entries": [None, None]}
    try:
        h._dc_stream_sync(tr[0])
        check(False, "nur DRM-Treffer -> Fehler")
    except h._DcNichtAbspielbar as exc:
        check("DRM" in exc.grund, f"nur DRM-Treffer -> Grund: {exc.grund}")
    h._dc_ytdlp_info, h._dc_stream_sync = alt_info, fake_stream
    r = await h.tool_run("discord_abspielen", {"suche": "Bayern 3", "quelle": "radio"}, ctx)
    check(r.get("meldung") and "BAYERN 3" in r["meldung"], f"Werkzeug mit quelle=radio: {r.get('meldung') or r.get('fehler')}")
    await h.dc_control(bid, "verlassen")
    check("radio" in h._dc_help(h._dc_bot(bid)).lower() and "Deezer" in h._dc_help(h._dc_bot(bid)), "Hilfe nennt die Quellen")

    # ---------- Pakete im Server-venv ohne pip (uv) ----------
    aufrufe = []

    class R:
        def __init__(self, code, err=b""):
            self.returncode, self.stderr = code, err

    def fake_run(cmd, **k):
        aufrufe.append(cmd)
        if cmd[1:3] == ["-m", "ensurepip"]:
            aufrufe.append("ensurepip")
            return R(0)
        if cmd[1:3] == ["-m", "pip"] and "ensurepip" not in aufrufe:
            return R(1, b"/AMP/jarvis/openjarvis/.venv/bin/python: No module named pip")
        return R(0)
    alt_run, alt_uv = h._subprocess.run, h._esp_uv
    h._subprocess.run, h._esp_uv = fake_run, lambda: ""
    check(h._pip_install("yt-dlp", upgrade=True) == "" and "ensurepip" in aufrufe, "venv ohne pip: ensurepip, dann klappt die Installation")
    aufrufe.clear()
    h._esp_uv = lambda: "/AMP/tools/bin/uv"
    check(h._pip_install("yt-dlp") == "" and aufrufe[0][:3] == ["/AMP/tools/bin/uv", "pip", "install"], "uv wird zuerst genommen")
    h._subprocess.run, h._esp_uv = alt_run, alt_uv

    # ---------- lange Playlist: sofort los, Rest im Hintergrund mit Fortschritt ----------
    h._dc_stream_sync, h._dc_start_source = fake_stream, fake_src
    await h.dc_control(bid, "verlassen")
    r = await h.dc_play("spotify:playlist:FFFFFFFFFF", bid)
    pl = h._dc_find_player(bid)
    v = h._dc_np_view(pl)
    check(r.get("ok") and "noch 70 Titel" in r["meldung"], f"Lange Playlist startet sofort: {r.get('meldung') or r.get('fehler')}")
    check(v["laden"] and v["laden"]["n"] == 50 and v["laden"]["gesamt"] == 120, f"Fortschritt in der Ansicht: {v['laden']}")
    await h.dc_play("Get Lucky", bid, sofort=True)  # dazwischen sofort etwas anderes
    for _ in range(100):
        if not pl.get("laden"):
            break
        await asyncio.sleep(0.05)
    titel = [t["titel"].split(" –")[0] for t in pl["queue"]]
    check(not pl.get("laden") and titel[-1] == "L119" and len([x for x in titel if x.startswith("L")]) == 119,
          f"Rest nachgeladen, Reihenfolge stimmt ({len(titel)} in der Warteschlange, letzter {titel[-1] if titel else '-'})")
    check(titel.index("L49") + 1 == titel.index("L50"), "Nachgeladene Titel kommen direkt hinter die erste Seite")
    r = await h.dc_play("spotify:playlist:FFFFFFFFFF", bid)
    await h.dc_control(bid, "stop")
    await asyncio.sleep(0.3)
    check(not pl["queue"] and not pl.get("laden"), "Stopp beendet auch das Nachladen")
    await h.dc_control(bid, "verlassen")

    # ---------- Abgleich: jede Aktion, die irgendwo gesendet wird, kennt der Bot ----------
    import re as _re2
    src = (tmp / "hud_server.py").read_text(encoding="utf-8")
    html = _jarvis_html()
    quellen = {
        "Jarvis-Fenster": set(_re2.findall(r'data-act="dcb-ctl" data-was="([a-z_]+)"', html))
                          | set(_re2.findall(r'\["([a-z_]+)", "(?:shuffle|stop|prev|next|repeat|leave)"', html))
                          | ({"pause_weiter"} if '["pause_weiter", np.pause' in html else set()) | {"entfernen", "lautstaerke"},
        "Discord-Knöpfe": set(_re2.findall(r'\("[^"]+", "([a-z_]+)"\)', src[src.index("def _dc_buttons"):src.index("def _dc_buttons") + 400])),
        "Slash-Befehle": set(_re2.findall(r'await _ctl\(inter, "([a-z_]+)"', src)),
        "Text-Befehle": set(h._re.findall(r'"[a-zäöü]+": "([a-z_]+)"', src[src.index("    amap = {"):src.index("    if cmd in amap:")])),
        # devsven.de (Website-Knöpfe laut Svens Seite, auch die neuen der Fernbedienung)
        "devsven.de": {"pause", "weiter", "skip", "stop", "verlassen", "lauter", "leiser", "zufall", "wiederholen", "lautstaerke",
                       "zurueck", "vorziehen", "liste_leeren", "spulen", "entfernen"},
        "Werkzeug": set(h.DC_AKTIONEN),
    }
    if not html:
        quellen.pop("Jarvis-Fenster")
    sprache = {"Discord zurück": "zurueck", "Discord nächstes Lied": "skip", "Discord Pause": "pause", "Discord wiederholen": "wiederholen",
               "Spul 30 Sekunden vor im Discord": "spulen", "Spul 1 Minute zurück im Discord": "spulen",
               "Leere die Warteschlange im Discord": "liste_leeren", "Discord mischen": "zufall", "Musikbot verlassen": "verlassen"}
    quellen["Sprache"] = set()
    for satz, soll in sprache.items():
        r = h.dc_nl(satz)
        ist = ((r or {}).get("tool") or ("", {}))[1].get("aktion")
        check(ist == soll, f"Sprache „{satz}“ -> {ist}")
        quellen["Sprache"].add(ist or "?")
    w = h.dc_nl("Spul 1 Minute zurück im Discord")["tool"][1]["wert"]
    check(w == "-60", f"„1 Minute zurück“ = -60 s ({w})")
    for q, namen in quellen.items():
        check(namen, f"{q}: Aktionen gefunden ({sorted(namen)})")
        fremd = [n for n in namen if n not in h.DC_AKTIONEN]
        check(not fremd, f"{q}: alle Aktionen in DC_AKTIONEN (fehlt: {fremd})")
    alle = set().union(*quellen.values())
    beispiel = {"lautstaerke": "70", "wiederholen": "titel", "entfernen": "2", "vorziehen": "2", "spulen": "+15"}
    for akt in sorted(alle - {"verlassen", "stop"}) + ["stop", "verlassen"]:
        h._dc_stream_sync, h._dc_start_source = fake_stream, fake_src
        pf = h._dc_find_player(bid)
        if not pf or not pf.get("cur") or len(pf["queue"]) < 3:
            await h.dc_play("spotify playlist chill", bid)
            await h.dc_play("Get Lucky", bid)
            pf = h._dc_find_player(bid)
            pf.setdefault("verlauf", []).append({"suche": "Vorher", "titel": "Vorher"})
        pf["cur"]["_info"] = {"stream": "http://x", "live": False}
        r1 = await h._dc_befehl({"aktion": "steuern", "bot": bid, "was": akt, "wert": beispiel.get(akt, "")})
        check("Unbekannt" not in r1["meldung"] and "could not convert" not in r1["meldung"], f"devsven-Befehl „{akt}“: {r1['meldung'][:90]}")
    r = await h._dc_befehl({"aktion": "steuern", "bot": bid, "was": "spulen", "wert": "abc"})
    check("could not convert" not in r["meldung"], f"Unsinniger Wert stürzt nicht ab: {r['meldung'][:80]}")
    check(h._dc_wert("1:30") == 90 and h._dc_wert("-15") == -15 and h._dc_wert("liste") == "liste" and h._dc_wert("x") is None, "Werte: 1:30, -15, liste, Unsinn")

    # ---------- 24/7-Kanal + Steuern von devsven.de ----------
    h._dc_update(bid, {"bleiben_kanal": "71", "status_text": "Lofi rund um die Uhr"})
    v = h._dc_view(h._dc_bot(bid))
    check(v["bleiben_kanal"] == "71" and v["status_text"] == "Lofi rund um die Uhr", "Bleiben-Kanal + Status-Text gespeichert und in der Ansicht")
    await h._dc_bleiben(bid)
    check(g7.voice_client and g7.voice_client.channel.name == "Lobby" and getattr(cl, "presence", "") == "Lofi rund um die Uhr", "24/7: geht in den Bleiben-Kanal, Status gesetzt")
    r = await h._dc_befehl({"aktion": "beitreten", "bot": bid, "kanal": "72"})
    check(r["ok"] and g7.voice_client.channel.name == "Musik", f"Beitreten von devsven.de: {r['meldung']}")
    await h._dc_bleiben(bid)
    check(g7.voice_client.channel.name == "Lobby", "24/7: ohne Musik zurück in den Bleiben-Kanal")
    r = await h._dc_befehl({"aktion": "verlassen", "bot": bid})
    check(r["ok"] and g7.voice_client is None, f"Verlassen von devsven.de: {r['meldung']}")
    r = await h._dc_befehl({"aktion": "beitreten", "bot": bid, "kanal": "999"})
    check(not r["ok"] and "nicht gefunden" in r["meldung"], "Unbekannter Kanal wird gemeldet")
    h._dc_update(bid, {"verifiziert_rolle": "<@&123456789012345678>"})
    check(h._dc_bot(bid)["verifiziert_rolle"] == "123456789012345678" and h._dc_view(h._dc_bot(bid))["verifiziert_rolle"] == "123456789012345678",
          "Verifiziert-Rolle gespeichert (nur Ziffern)")
    alt_sys = h._dsv_sys
    h._dsv_sys = lambda sid="": {"url": "https://devsven.example/_scripts/php/interface/apps_jarvis.php"}
    check(h._dc_verify_url() == "https://devsven.example/_scripts/php/Auth/discord.php?start=1&auto=1", f"Verifizieren-Link: {h._dc_verify_url()}")
    h._dsv_sys = lambda sid="": None
    check(h._dc_verify_url() == "", "Ohne devsven-Verbindung kein Verifizieren-Link")
    h._dsv_sys = alt_sys
    h._dc_update(bid, {"bleiben_kanal": "", "status_text": ""})
    await h._dc_bleiben(bid)
    check(g7.voice_client is None and h._dc_bot(bid)["bleiben_kanal"] == "", "24/7 aus: Bot bleibt draußen")
    h._dc_update(bid, {"rolle": "fragen"})
    r = await h.dc_play("x", bid)
    check("spielt keine Musik" in r.get("fehler", ""), "Text-Bot spielt keine Musik")
    h._dc_update(bid, {"rolle": "system"})
    r = await h.dc_play("x", bid)
    check("spielt keine Musik" in r.get("fehler", "") and "System" in h._dc_view(h._dc_bot(bid))["rolle_text"], f"System-Bot spielt keine Musik: {r.get('fehler')}")
    check(not h._dc_kann_fragen(h._dc_bot(bid)) and "/frage" not in h._dc_help(h._dc_bot(bid)), "System-Bot beantwortet keine KI-Fragen")
    h._dc_update(bid, {"rolle": "musik"})
    check(h._dc_kann_musik(h._dc_bot(bid)) and not h._dc_kann_fragen(h._dc_bot(bid)), "Musik-Bot: nur Musik")
    h._dc_update(bid, {"rolle": "beides"})

    # ---------- Gruppen/Rollen-Sync devsven.de → Discord ----------
    class FRolle:
        def __init__(self, rid, name):
            self.id, self.name, self.managed = rid, name, False

        def is_default(self):
            return False

    class FMem:
        def __init__(self, uid, rollen):
            self.id, self.roles, self.display_name, self.bot = uid, list(rollen), f"u{uid}", False

        async def add_roles(self, *rs, reason=""):
            self.roles += [r for r in rs if r not in self.roles]

        async def remove_roles(self, *rs, reason=""):
            self.roles = [r for r in self.roles if r not in rs]

    alt_rollen = g7.roles
    r_dj = FRolle(901, "DJ")
    g7.roles = [r_dj]
    mems = {111111111111111111: FMem(111111111111111111, []), 222222222222222222: FMem(222222222222222222, []), 333333333333333333: FMem(333333333333333333, [])}
    g7.get_role = lambda i: next((x for x in g7.roles if x.id == i), None)
    g7.get_member = lambda i: mems.get(i)

    async def _fetch(i):
        raise RuntimeError("nicht da")
    g7.fetch_member = _fetch
    angelegt = []

    async def _create(name="", **kw):
        rr = FRolle(950 + len(angelegt), name)
        angelegt.append(name)
        g7.roles.append(rr)
        return rr
    g7.create_role = _create
    alt_gr = h._dc_bot(bid)["gruppen"]
    h._dc_update(bid, {"gruppen": [
        {"id": "dj", "name": "DJ", "rechte": {"musik": 2}, "devsven_gruppen": ["12"]},
        {"id": "kunde", "name": "Kunde", "rechte": {"musik": 1}, "devsven_gruppen": ["9"]},
        {"id": "mitglied", "name": "Mitglied", "rechte": {"musik": 2}}]})
    alt_links = h._kv_get("discord_dsv_links")
    h._kv_set("discord_dsv_links", [{"discord_id": "111111111111111111", "gruppe_id": "12", "gruppe": "DJ"},
                                    {"discord_id": "222222222222222222", "gruppe_id": "9", "gruppe": "Kunde"}])
    mems[222222222222222222].roles.append(r_dj)  # hat noch die DJ-Rolle, ist aber jetzt Kunde
    r = await h._dc_befehl({"aktion": "rollen_sync", "bot": bid, "von": "sven"})
    gr = {g["id"]: g for g in h._dc_gruppen(h._dc_bot(bid))}
    r_kunde = next((x for x in g7.roles if x.name == "Kunde"), None)
    check(r["ok"] and angelegt == ["Kunde"] and gr["dj"]["rolle_geben"] == "901" and r_kunde and gr["kunde"]["rolle_geben"] == str(r_kunde.id),
          f"Sync: DJ vorhanden übernommen, Kunde angelegt, IDs gemerkt: {r['meldung']}")
    check(r_dj in mems[111111111111111111].roles and r_kunde in mems[222222222222222222].roles and r_dj not in mems[222222222222222222].roles and not mems[333333333333333333].roles,
          "Sync: richtige Rollen vergeben, alte Gruppen-Rolle entfernt, Fremde unberührt")
    check(h._dc_bot(bid).get("rollen_sync") and h._dc_view(h._dc_bot(bid))["rollen_sync"], "Sync: ab jetzt automatisch")
    h._kv_set("discord_dsv_links", [{"discord_id": "111111111111111111", "gruppe_id": "9", "gruppe": "Kunde"}])
    mems[333333333333333333].roles.append(r_dj)
    await h._dc_auto_rollen()
    check(r_kunde in mems[111111111111111111].roles and r_dj not in mems[111111111111111111].roles, "Auto-Sync: Gruppe auf devsven.de geändert → Rollen getauscht")
    check(r_kunde not in mems[222222222222222222].roles, "Auto-Sync: Konto getrennt → Sync-Rolle entfernt")
    check(r_dj in mems[333333333333333333].roles, "Auto-Sync: nie verknüpfte Nutzer behalten ihre Rollen")
    check(len(angelegt) == 1, "Auto-Sync legt vorhandene Rollen nicht doppelt an")
    h._dc_update(bid, {"gruppen": [{"id": "mitglied", "name": "Mitglied", "rechte": {"musik": 2}}]})
    r = await h._dc_befehl({"aktion": "rollen_sync", "bot": bid})
    check(not r["ok"] and "gekoppelt" in r["meldung"], f"Sync ohne gekoppelte Gruppe wird gemeldet: {r['meldung']}")
    h._dc_update(bid, {"gruppen": alt_gr, "rollen_sync": False})
    h._kv_set("discord_dsv_links", alt_links or [])
    g7.roles = alt_rollen

    # ---------- Koppeln ----------
    r = (await c.post("/j/discord", json={"aktion": "koppeln"})).json()
    ok, msg = h._dc_pair("FALSCH", 1, "x")
    check(not ok, "falscher Code abgelehnt")
    ok, msg = h._dc_pair(r["code"].lower(), 777, "Sven2")
    check(ok and h._dc_is_owner(777) and not (h._kv_get("discord_koppel", {}) or {}).get("code"), "Koppeln mit Code (einmalig)")

    # ---------- Abgleich mit devsven.de ----------
    sent = {}
    T2 = TOKEN[:-2] + "ZZ"

    async def fake_dsv(aktion, **kw):
        sent[aktion] = kw
        if aktion == "sync":
            return {"ok": True, "bots": [
                {"id": bid, "name": "DJ Neu", "geaendert": time.time() + 5, "jarvis": False, "persoenlichkeit": "frech"},
                {"id": "dsvbot1", "token": T2, "name": "Von devsven", "rolle": "musik", "geaendert": time.time()},
            ], "geloescht": [], "befehle": [{"id": 17, "aktion": "play", "bot": bid, "suche": "Song X"}],
                "verknuepfungen": [{"discord_id": "888", "benutzer": "anna", "gruppe_id": "3", "gruppe": "Admin"}],
                "gruppen": [{"id": 3, "name": "Admin"}, {"id": 5, "name": "Kunden"}]}
        if aktion == "verknuepfen":
            return {"ok": True, "benutzer": "tom", "gruppe_id": "5", "gruppe": "Kunden"}
        return {"ok": True}

    async def fake_check2(tok):
        return {"token": tok, "user_id": "901" if tok == T2 else "900", "name": "X", "avatar": "", "app_id": "901" if tok == T2 else "900", "nachrichten_intent": False}
    h._dc_dsv, h._dc_check_token = fake_dsv, fake_check2
    r = await h.dc_dsv_sync()
    b = h._dc_bot(bid)
    check(b["name"] == "DJ Neu" and b["jarvis"] is False and b["quelle"] == "devsven", "Änderung von devsven übernommen (neuer als Jarvis)")
    nb = h._dc_bot("dsvbot1")
    check(nb and nb["id"] == "dsvbot1" and nb["rolle"] == "musik" and nb["token"] == T2, "Neuer Bot von devsven mit Token angelegt")
    check(TOKEN not in str(sent["sync"]) and "token" not in str(sent["sync"].get("bots")).lower().replace("token_", ""), "Jarvis schickt keine Tokens an devsven")
    for _ in range(40):  # Befehle laufen seit 20.12. neben dem Abgleich (blockieren ihn nicht mehr)
        if any(e.get("id") == 17 for e in h._dc_sync["erledigt"]):
            break
        await asyncio.sleep(0.05)
    check("dsvbot1" in h._dc_sync["token_ok"] and any(e.get("id") == 17 for e in h._dc_sync["erledigt"]), "Token-Bestätigung + Befehl erledigt fürs nächste Mal")
    check(h._dc_links().get("888", {}).get("gruppe") == "Admin" and len(h._kv_get("discord_dsv_gruppen")) == 2, "Verknüpfungen + devsven-Gruppen übernommen")
    r = await h.dc_dsv_sync()
    check(sent["sync"]["token_ok"] == ["dsvbot1"] and h._dc_sync["token_ok"] == [] or "dsvbot1" in sent["sync"]["token_ok"], "Token-Bestätigung wird mitgeschickt")
    msg = await h._dc_verknuepfen("abc123", 1234, "Tom")
    check("tom" in msg and h._dc_links()["1234"]["gruppe"] == "Kunden", f"/verknuepfen: {msg}")
    r = (await c.post("/j/discord", json={"aktion": "loeschen", "id": "dsvbot1"})).json()
    check(r.get("ok") and "dsvbot1" in h._kv_get("discord_geloescht", []), "Löschen wird an devsven gemeldet")

    # ---------- Sprache ohne Fenster ----------
    nl = h.dc_nl
    cases = [
        ("Spiel Daft Punk im Discord", "discord_abspielen", {"suche": "Daft Punk"}),
        ("Spiel meine Spotify-Playlist Chill im Discord", "discord_abspielen", {"quelle": "spotify"}),
        ("Übernimm Spotify im Discord", "discord_spotify_uebernehmen", {}),
        ("Discord nächstes Lied", "discord_steuern", {"aktion": "skip"}),
        ("Pausiere den Discord-Bot", "discord_steuern", {"aktion": "pause"}),
        ("Was läuft im Discord?", "discord_laeuft", {}),
        ("Schreib in Discord: Bin gleich da", "discord_nachricht", {"text": "Bin gleich da"}),
        ("Schalte Jarvis im Discord-Bot aus", "discord_einstellen", {"jarvis": "aus"}),
        ("Gib Tom die Rolle VIP im Discord", "discord_rolle", {"nutzer": "Tom", "rolle": "VIP", "aktion": "geben"}),
    ]
    for text, tool, want in cases:
        r = nl(text)
        got = (r or {}).get("tool") or (None, {})
        check(got[0] == tool and all(str(got[1].get(k, "")).lower().startswith(str(v).lower()) for k, v in want.items()), f"Sprache „{text}“ -> {got}")
    r = nl("Spiel meine Spotify-Playlist Chill im Discord")
    check(r["tool"][1]["suche"].lower().startswith("meine playlist chill") or "chill" in r["tool"][1]["suche"].lower(), f"Playlist-Wunsch ohne „Spotify“ {r}")
    check(nl("Öffne die Discord-Bots") == {"discord": {"tab": ""}}, "Sprache: Fenster öffnen")
    check(nl("Spiel Daft Punk") is None and nl("Wie wird das Wetter?") is None, "Ohne „Discord“ nichts gefangen")
    got = {}

    async def fake_play(q, bot="", server="", kanal="", von="", quelle="", member=None, text_ch=0, sofort=False):
        got.update(q=q, quelle=quelle)
        return {"ok": True, "meldung": f"Spiele {q}."}
    h.dc_play = fake_play
    j = await h.phase2_intent("Spiel Get Lucky im Discord", "pc") or {}
    check(got.get("q") == "Get Lucky" and "Spiele" in str(j.get("say", "")), f"Sprach-Kette: per Sprache ohne Fenster {j}")

    # ---------- Registrierung ----------
    check(any(x[0] == "discord" for x in h.TOOL_BEREICHE) and "discord" in h._CLIENT_KEYS, "Werkzeug-Bereich + Fenster-Schlüssel")
    check(all(n in h.TOOLS for n in ("discord_abspielen", "discord_steuern", "discord_rolle", "discord_einstellen", "discord_nachricht", "discord_zeigen")), "Werkzeuge registriert")

    # ---------- Bot-Start mit echtem discord.py: Slash-Befehle registrieren ----------
    # 17.12.: Start brach mit "name 'app_commands' is not defined" ab (Annotationen als Text, discord.py liest Modul-Globals).
    try:
        import discord  # noqa: PLC0415
    except ImportError:
        discord = None
        check(not os.environ.get("CI"), "discord.py fehlt (in CI nötig)")
    if discord is not None:
        try:
            cl = h._dc_make_client({"id": "start", "name": "Start-Test"}, discord, False)
            await cl.setup_hook()
            namen = {x.name for x in cl.tree.get_commands()}
            check({"play", "wiederholen", "lautstaerke", "rolle", "aufraeumen", "frage"} <= namen, f"Bot-Start: Slash-Befehle registriert {sorted(namen)}")
            await cl.close()
        except Exception as e:  # noqa: BLE001
            check(False, f"Bot-Start: {type(e).__name__}: {e}")

    # Bot-Profil + Verknüpfte Rollen (von devsven.de)
    png = base64.b64encode(b"\x89PNG\r\n\x1a\n" + b"0" * 20).decode()
    check(h._dc_bild("data:image/png;base64," + png) is not None, "Profilbild: PNG als data:-URL erkannt")
    check(h._dc_bild(base64.b64encode(b"<html>").decode()) is None, "Profilbild: Nicht-Bild abgelehnt")
    check(all(_re.fullmatch(r"[a-z0-9_]{1,50}", x["key"]) and 1 <= x["type"] <= 8 for x in h.DC_ROLLEN_DATEN) and len(h.DC_ROLLEN_DATEN) <= 5,
          "Verknüpfte Rollen: Schlüssel/Typen gültig")
    await h._dc_profil_lesen("gibtsnicht")  # offline: still, ohne Fehler
    check(callable(h._dc_profil_lesen), "Profil lesen: vorhanden")
    r = await h._dc_befehl({"aktion": "profil", "bot": "gibtsnicht", "name": "X"})
    check(not r["ok"] and "online" in r["meldung"], f"Profil: Bot offline sauber gemeldet {r}")

    await c.aclose()
    print("\nFEHLER:" if fehler else "\nAlles OK")
    for x in fehler:
        print(" -", x)
    return 1 if fehler else 0


sys.exit(asyncio.run(main()))
