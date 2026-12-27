"""Webradio: Senderliste, /radio mit Knöpfen, Autostart (Bot-Start, Beitritt, leere Warteschlange), Pause im leeren Kanal,
neu verbinden, laufender Titel, Update trotz Dauerradio, Abgleich mit devsven.de.
Braucht discord.py und ffmpeg. Ein kleiner Radiosender läuft lokal, kein Netz, kein echtes Discord. Aufruf: python tests/radio_test.py
"""
import asyncio
import math
import os
import shutil
import struct
import sys
import tempfile
import threading
import time
import types
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

ROOT = Path(__file__).resolve().parent.parent
tmp = Path(tempfile.mkdtemp(prefix="hud-radio-"))
shutil.copy2(ROOT / "server" / "botserver.py", tmp / "hud_server.py")
(tmp / "autoupdate.flag").write_text("0", encoding="ascii")
for k in [k for k in os.environ if k.startswith(("JARVIS_", "OPENJARVIS_"))]:
    os.environ.pop(k)
for k in ("http_proxy", "HTTP_PROXY", "all_proxy", "ALL_PROXY"):
    os.environ.pop(k, None)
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


if not h._ffmpeg():
    h._pip_install("imageio-ffmpeg")
discord = h._dc_lib()


# ---------- kleiner Radiosender: MP3 gibt es ohne ffmpeg nicht, darum endloses WAV; Titel kommen per ICY ----------
class Sender(BaseHTTPRequestHandler):
    titel, zustand, anfragen = "Erster Künstler - Lied Eins", "an", 0
    protocol_version = "HTTP/1.0"

    def log_message(self, *a):
        pass

    def do_GET(self):
        Sender.anfragen += 1
        if Sender.zustand == "aus":
            return self.send_error(503)
        icy = self.headers.get("Icy-MetaData") == "1"
        self.send_response(200)
        self.send_header("Content-Type", "audio/x-wav")
        if icy:
            self.send_header("icy-metaint", "8000")
        self.end_headers()
        kopf = b"RIFF\xff\xff\xff\xffWAVEfmt " + struct.pack("<IHHIIHH", 16, 1, 1, 48000, 96000, 2, 16) + b"data\xff\xff\xff\xff"
        ton = b"".join(struct.pack("<h", int(8000 * math.sin(i / 20))) for i in range(48000))
        puffer, voll, letzt, t0, raus = kopf, 0, None, time.time(), 0
        try:
            while Sender.zustand == "an":
                while len(puffer) < 8000:
                    puffer += ton
                self.wfile.write(puffer[:8000])
                puffer, raus = puffer[8000:], raus + 8000
                if icy:
                    if Sender.titel != letzt:
                        letzt = Sender.titel
                        m = f"StreamTitle='{letzt}';".encode()
                        n = (len(m) + 15) // 16
                        self.wfile.write(bytes([n]) + m.ljust(n * 16, b"\0"))
                    else:
                        self.wfile.write(b"\0")
                time.sleep(max(0, raus / 96000 / 4 - (time.time() - t0)))  # viermal so schnell wie echt
            while Sender.zustand == "haengt":
                time.sleep(0.05)
        except OSError:
            pass


srv = ThreadingHTTPServer(("127.0.0.1", 0), Sender)
srv.daemon_threads = True
threading.Thread(target=srv.serve_forever, daemon=True).start()
URL = f"http://127.0.0.1:{srv.server_port}/"


# ---------- nachgebautes Discord ----------
class Mensch:
    def __init__(self, uid, bot=False):
        self.id, self.bot, self.display_name, self.guild, self.voice = uid, bot, f"Person{uid}", None, None
        self.mention = f"<@{uid}>"


class Kanal:
    def __init__(self, g, kid, name):
        self.guild, self.id, self.name, self.leute = g, kid, name, {}

    voice_states = property(lambda s: s.leute)
    members = property(lambda s: list(s.leute.values()))

    def permissions_for(self, me):
        return types.SimpleNamespace(speak=True, connect=True, view_channel=True, move_members=True, send_messages=True)

    async def connect(self, **kw):
        self.guild.voice_client = VC(self.guild, self)
        self.leute[1] = self.guild.ich
        return self.guild.voice_client


class VC:
    """Spielt wie discord.py in einem eigenen Faden, nur schneller."""
    def __init__(self, g, ch):
        self.guild, self.channel, self.source, self._t, self._p, self._ende = g, ch, None, None, False, None

    def is_connected(self):
        return True

    def is_playing(self):
        return self._t is not None and not self._p

    def is_paused(self):
        return self._t is not None and self._p

    def pause(self):
        self._p = True

    def resume(self):
        self._p = False

    def stop(self):
        if self._ende:
            self._ende.set()
        self._t = None

    def play(self, src, after=None):
        assert self._t is None, "Already playing audio."
        ende, self.source, self._p = threading.Event(), src, False

        def lauf():
            while not ende.is_set():
                if self._p:
                    time.sleep(0.01)
                    continue
                if not src.read():
                    break
                time.sleep(0.004)
            if self._ende is ende:
                self._t = None
            src.cleanup()
            if after:
                after(None)
        self._ende = ende
        self._t = threading.Thread(target=lauf, daemon=True)
        self._t.start()

    async def move_to(self, ch):
        self.channel.leute.pop(1, None)
        self.channel = ch
        ch.leute[1] = self.guild.ich

    async def disconnect(self, force=False):
        self.stop()
        self.channel.leute.pop(1, None)
        self.guild.voice_client = None


nachrichten = []


class Nachricht:
    def __init__(self, kw):
        self.id, self.kw, self.edits = len(nachrichten) + 100, kw, []

    async def edit(self, **kw):
        self.edits.append(kw)


class Text:
    id, name = 50, "chat"

    def permissions_for(self, me):
        return types.SimpleNamespace(send_messages=True)

    async def send(self, content=None, **kw):
        m = Nachricht(dict(kw, content=content))
        nachrichten.append(m)
        return m


class Guild:
    def __init__(self):
        self.id, self.name, self.voice_client, self.owner_id = 9, "Testserver", None, 0
        self.ich = Mensch(1, True)
        self.me, self.text, self.system_channel = self.ich, Text(), None
        self.voice_channels = [Kanal(self, 11, "Party"), Kanal(self, 12, "Leise")]
        self.text_channels, self.roles = [self.text], []

    def get_channel(self, i):
        return next((c for c in [*self.voice_channels, self.text] if c.id == i), None)

    def get_member(self, i):
        return None


class Client:
    def __init__(self, g):
        self.guilds, self.user, self.rufe = [g], types.SimpleNamespace(id=1), []

    def get_guild(self, i):
        return self.guilds[0]

    def get_channel(self, i):
        return self.guilds[0].get_channel(i)

    async def change_presence(self, **kw):
        pass

    async def on_voice_state_update(self, *a):
        self.rufe.append(a)


async def bis(fn, s=12.0):
    t = time.time()
    while time.time() - t < s:
        if fn():
            return True
        await asyncio.sleep(0.05)
    return False


BID = "dcradio1"
VZ = lambda ch: types.SimpleNamespace(channel=ch)  # noqa: E731


def bot(**radio):
    bl = [{"id": BID, "name": "DJ", "token": "x", "app_id": "1", "user_id": "1", "rolle": "musik", "prefix": "!", "lautstaerke": 60,
           "gruppen": [dict(g, rechte=dict(g["rechte"])) for g in h.DC_STD_GRUPPEN], "standard_gruppe": "mitglied", "radio": radio}]
    h._dc_save_bots(bl)
    return bl[0]


def neu(**radio):
    """Frischer Bot, frischer Server, niemand im Kanal."""
    for p in h._dc_player.values():
        p["gen"] += 1
        vc = h._rad_vc(p)
        if vc:
            vc.stop()
    h._dc_player.clear()
    h._rad_halt.clear()
    h._rad_sperre.clear()
    nachrichten.clear()
    Sender.zustand = "an"
    g = Guild()
    cl = Client(g)
    h._dc_run.clear()
    h._dc_run[BID] = {"client": cl, "status": "online", "fehler": ""}
    return bot(**radio), cl, g


async def rein(b, cl, ch, m):
    m.guild, m.voice, ch.leute[m.id] = ch.guild, VZ(ch), m
    await h._DCA_EV["voice"](b, cl, m, VZ(None), VZ(ch))


async def raus(b, cl, ch, m):
    ch.leute.pop(m.id, None)
    m.voice = None
    await h._DCA_EV["voice"](b, cl, m, VZ(ch), VZ(None))


def player():
    return h._dc_player.get((BID, 9)) or {}


def laeuft(sid=None):
    p = player()
    c, vc = p.get("cur") or {}, h._rad_vc(p) if p else None
    return bool(c.get("radio") and (sid is None or c["radio"] == sid) and vc and vc.is_playing() and p["_src"].frames > 5)


async def main():
    li = h._rad_liste()
    check(len(li) == 16 and len({s["id"] for s in li}) == 16 and li == h._rad_sauber(li), f"16 Standard-Sender, alle gültig ({len(li)})")
    check({"TechnoBase.FM", "HouseTime.FM"} <= {s["name"] for s in li}, "TechnoBase.FM und HouseTime.FM sind dabei")
    f = lambda t, k=True: (h._rad_finden(t, k) or {}).get("id")  # noqa: E731
    check((f("housetime"), f("House Time FM"), f("radio bob"), f("bob"), f("1live"), f("80s80s")) == ("housetime", "housetime", "radiobob", "radiobob", "1live", "80s80s"), "Sender am Namen erkannt")
    check(f("sunshine", False) is None and f("house") is None and f("") is None, "Lied-Wünsche wie „Sunshine“ werden kein Radio")
    check(h._rad_sauber([{"id": "a", "name": "A", "url": "file:///etc/passwd"}, {"id": "b", "name": "B", "url": 'http://x/" -i y'}, {"id": "c", "name": "", "url": "http://x/"}]) == [], "nur echte http-Adressen und nur mit Name")

    # Senderliste kommt von devsven.de, hier zeigen alle auf den lokalen Sender
    eigene = [dict(s, url=URL + s["id"]) for s in h.RAD_STD]
    await h._dca_sync_rein({"radio_sender": eigene}, {})
    check(h._rad_liste() == eigene, "Senderliste von devsven.de übernommen")
    await h._dca_sync_rein({"radio_sender": []}, {})
    check(h._rad_liste() == eigene, "leere Liste löscht nichts")

    async def kein_netz(name, von=""):
        return []
    h._dc_radio = kein_netz

    async def nichts(*a):  # übrige Automatik (Level, Protokoll …) hat eigene Tests
        pass
    h._rad_prev_voice = nichts
    lieder = []

    async def kein_lied(p, vc, info, start, versuch=0):  # Musik ohne YouTube
        p["gen"] += 1
        gen, loop = p["gen"], asyncio.get_running_loop()
        vc.stop()
        lieder.append((p["cur"] or {}).get("titel"))
        still = types.SimpleNamespace(read=lambda: b"x" * 10, cleanup=lambda: None, frames=1)
        p["_src"], p["_src_gen"] = still, gen
        vc.play(still, after=lambda e: loop.call_soon_threadsafe(lambda: asyncio.ensure_future(h._dc_play_next(p)) if p["gen"] == gen else None))
    h._rad_prev_start = kein_lied
    echt_resolve = h._rad_prev_resolve

    async def lied(q, von="", quelle=""):
        return [{"url": "", "suche": q, "titel": q, "von": von, "dauer": 100}], q
    h._rad_prev_resolve = lied
    echt_sync = h._dc_stream_sync
    h._dc_stream_sync = lambda t: echt_sync(t) if t.get("direkt") else {"stream": "x", "titel": t["titel"], "dauer": 100}
    h.RAD_TAKT_S, h.RAD_STILL_S, h.RAD_LEER_S, h.RAD_WARTEN, h.RAD_WARTEN_MAX = 0.1, 1.5, 0.2, (0.2, 0.2, 0.2), 0.3
    h.RAD_ANZEIGE_S = 0.5

    # --- Sender starten, Titel, nächster Sender ---
    b, cl, g = neu()
    party, leise = g.voice_channels
    sven = Mensch(77)
    sven.guild, sven.voice, party.leute[77] = g, VZ(party), sven
    r = await h.dc_play("housetime", BID, von="Sven", quelle="sender", member=sven, text_ch=50)
    check(r.get("ok") and "HouseTime.FM" in r["meldung"], f"Sender startet: {r}")
    check(await bis(lambda: laeuft("housetime")), "echter Ton vom Sender kommt an")
    check(await bis(lambda: player().get("rad_titel") == "Erster Künstler - Lied Eins"), f"laufender Titel: {player().get('rad_titel')!r}")
    Sender.titel = "Zweite - Lied Zwei"
    check(await bis(lambda: player().get("rad_titel") == "Zweite - Lied Zwei"), "neuer Titel wird erkannt")
    Sender.titel = "HOUSETIME.FM - Digital Web"
    check(await bis(lambda: player().get("rad_titel") == ""), "nur der eigene Name des Senders: kein Titel")
    Sender.titel = "Zweite - Lied Zwei"
    await bis(lambda: player().get("rad_titel") == "Zweite - Lied Zwei")
    v = h._dc_np_view(player())
    check(v["radio"] == "housetime" and v["radio_titel"] == "Zweite - Lied Zwei", "Stand für devsven.de: Sender + Titel")
    check("Zweite - Lied Zwei" in h._dc_queue_text(b, 9) and "Lied Zwei" in h._dc_embed(discord, player()).description, "/queue und „Jetzt läuft“ zeigen den Titel")
    await h.dc_control(BID, "skip")
    check(await bis(lambda: laeuft("hardbase")), "„Nächster“ springt zum nächsten Sender")
    player()["loop"] = "liste"
    await h.dc_control(BID, "skip")
    check(await bis(lambda: laeuft("trancebase")) and not player()["queue"], "Wiederholen stellt keinen Sender in die Warteschlange")
    player()["loop"] = "aus"

    # --- Pause / weiter ist live ---
    n = Sender.anfragen
    await h.dc_control(BID, "pause")
    check(h._rad_vc(player()).is_paused(), "Pause geht")
    await h.dc_control(BID, "pause_weiter")
    check(await bis(lambda: laeuft("trancebase")) and Sender.anfragen > n, "Weiter verbindet neu (live, kein alter Ton)")

    # --- Musikwunsch geht vor ---
    r = await h.dc_play("Mein Lied", BID, von="Sven", member=sven, text_ch=50)
    check(r.get("ok") and lieder[-1:] == ["Mein Lied"] and player()["cur"]["titel"] == "Mein Lied", f"Wunsch unterbricht das Radio sofort: {r}")
    r = await h.dc_play("Lied B", BID, member=sven)
    check("Warteschlange" in r["meldung"] and len(player()["queue"]) == 1, "weitere Wünsche kommen normal in die Warteschlange")
    r = await h.dc_play("TechnoBase.FM", BID, member=sven)
    check(await bis(lambda: laeuft("technobase")) and [t["titel"] for t in player()["queue"]] == ["Lied B"], "Sender per /play sofort, Warteschlange bleibt")
    await h.dc_control(BID, "skip")
    check(player()["cur"]["titel"] == "Lied B", "„Nächster“ spielt die Warteschlange weiter")
    await h.dc_control(BID, "skip")
    await asyncio.sleep(0.2)
    check(not player().get("cur"), "Schalter aus: nach der Warteschlange ist Ruhe")

    # --- an_leer ---
    b, cl, g = neu(sender="bigfm", kanal="11", an_leer=True)
    party, leise = g.voice_channels
    await rein(b, cl, party, sven)
    await asyncio.sleep(0.2)
    check(not player().get("cur"), "ohne „Wenn jemand den Kanal betritt“ startet nichts")
    await h.dc_play("Mein Lied", BID, member=sven, text_ch=50)
    await h.dc_control(BID, "skip")
    check(await bis(lambda: laeuft("bigfm")), "Warteschlange leer: eingestellter Sender läuft")
    check(not any("leer" in (m.kw.get("content") or "") for m in nachrichten), "dabei keine Meldung „Warteschlange ist leer“")
    await h.dc_play("swr3", BID, member=sven, quelle="radio")
    await h.dc_play("Lied C", BID, member=sven)
    await h.dc_control(BID, "skip")
    check(await bis(lambda: laeuft("swr3")), "danach geht der zuletzt gewählte Sender weiter")
    await h.dc_control(BID, "stop")
    await asyncio.sleep(0.4)
    check(not player().get("cur") and not g.voice_client.is_playing(), "Stopp ist Stopp")

    # --- Wunsch lässt sich nicht abspielen: Radio läuft weiter ---
    b, cl, g = neu()
    party = g.voice_channels[0]
    await rein(b, cl, party, sven)
    await h.dc_play("bigfm", BID, member=sven, quelle="radio")
    gut = h._dc_stream_sync
    h._dc_stream_sync = lambda t: echt_sync(t) if t.get("direkt") else (_ for _ in ()).throw(RuntimeError("gesperrt"))
    await h.dc_play("Geht nicht", BID, member=sven)
    check(await bis(lambda: laeuft("bigfm")), "Wunsch geht nicht: das Radio läuft weiter statt Stille")
    h._dc_stream_sync = gut

    # --- Beitritt, Pause im leeren Kanal ---
    b, cl, g = neu(sender="1live", kanal="11", an_beitritt=True)
    party, leise = g.voice_channels
    await rein(b, cl, leise, sven)
    await asyncio.sleep(0.2)
    check(g.voice_client is None, "anderer Kanal: kein Autostart")
    await raus(b, cl, leise, sven)
    await rein(b, cl, party, Mensch(5, True))
    await asyncio.sleep(0.2)
    check(g.voice_client is None, "ein Bot im Kanal startet nichts")
    await rein(b, cl, party, sven)
    check(await bis(lambda: laeuft("1live")), "jemand betritt den Kanal: Sender startet")
    check(not nachrichten, "Autostart schreibt nichts in den Chat")
    await raus(b, cl, party, sven)
    check(await bis(lambda: player().get("rad_pause") and not player().get("cur")) and not g.voice_client.is_playing(), "Kanal leer (nur Bots): Pause")
    check(h._dc_np_view(player())["radio_wartet"]["id"] == "1live", "Stand für devsven.de: wartet")
    await rein(b, cl, party, sven)
    check(await bis(lambda: laeuft("1live")), "jemand kommt wieder: Radio läuft weiter")
    await h.dc_control(BID, "stop")
    await raus(b, cl, party, sven)
    anna = Mensch(78)
    party.leute[79] = Mensch(79)
    await rein(b, cl, party, anna)
    await asyncio.sleep(0.4)
    check(not player().get("cur"), "nach Stopp kein Autostart, solange noch jemand da ist")
    await raus(b, cl, party, anna)
    party.leute.pop(79)
    await raus(b, cl, party, sven)
    await asyncio.sleep(0.4)
    await rein(b, cl, party, sven)
    check(await bis(lambda: laeuft("1live")), "alle waren weg: der nächste Besucher bekommt wieder Radio")

    # --- ohne Pause ---
    b, cl, g = neu(pause_leer=False)
    party = g.voice_channels[0]
    await rein(b, cl, party, sven)
    await h.dc_play("bigfm", BID, member=sven, quelle="radio")
    await bis(lambda: laeuft("bigfm"))
    await raus(b, cl, party, sven)
    await asyncio.sleep(0.5)
    check(laeuft("bigfm") and h._rad_bleibt(BID, g), "Schalter „Bei leerem Kanal Pause“ aus: läuft weiter und bleibt")

    # --- Sender im leeren Kanal gewählt (von der Seite) ---
    b, cl, g = neu()
    r = await h.dc_play("bigfm", BID, quelle="sender", kanal="Party")
    check(r.get("ok") and "sobald jemand kommt" in r["meldung"] and not player().get("cur"), f"leerer Kanal: {r}")
    sven.guild = g
    await rein(b, cl, g.voice_channels[0], sven)
    check(await bis(lambda: laeuft("bigfm")), "… und startet dann wirklich")

    # --- Klick auf der Seite: Kanal-Nummer, sonst Autostart-Kanal ---
    b, cl, g = neu(kanal="10012")
    g.voice_channels[1].id = 10012
    sven.guild, sven.voice, g.voice_channels[1].leute[77] = g, VZ(g.voice_channels[1]), sven
    r = await h.dc_play("bigfm", BID, quelle="sender")
    check(r.get("ok") and g.voice_client.channel.name == "Leise", f"ohne Kanal: Autostart-Kanal {r}")
    g.voice_channels[0].id = 10011
    r = await h.dc_play("swr3", BID, quelle="radio", kanal="10011")
    check(r.get("ok") and g.voice_client.channel.name == "Party", "gewählter Kanal (Nummer von devsven.de) gilt")
    g.voice_channels[0].id = 11

    # --- 27.12.: „… ließ sich nicht abspielen.“ bei allen Sendern: leerer Kanal, während der Abgleich läuft ---
    b, cl, g = neu(kanal="11")
    senden, an = Text.send, True

    async def langsam(self, *a, **k):  # Discord braucht für jede Nachricht einen Moment
        await asyncio.sleep(0.4)
        return await senden(self, *a, **k)

    async def takt():
        while an:
            await asyncio.sleep(0.05)
            await h._rad_takt(BID)
    Text.send, tk = langsam, asyncio.ensure_future(takt())
    for sid in ("technobase", "housetime"):
        r = await h.dc_play(sid, BID, quelle="sender", text_ch=50)
        check(r.get("ok") and "sobald jemand kommt" in r["meldung"] and player()["rad_pause"]["track"]["radio"] == sid, f"leerer Kanal: wartet statt Fehler ({r})")
    await rein(b, cl, g.voice_channels[0], sven)
    check(await bis(lambda: laeuft("housetime")), "sobald jemand kommt, läuft der gewählte Sender")

    # --- Sprachverbindung war tot, das Protokoll zum alten Verlassen ist langsam ---
    an = False
    await tk
    verbinden, trennen, ev = Kanal.connect, VC.disconnect, h._DCA_EV["voice"]
    VC.is_connected = lambda s: getattr(s, "an", True)
    for dauer in (2.2, 3.0):
        b, cl, g = neu()
        echt = h._dc_make_client(b, discord, False)
        echt._connection.user, g.ich.guild = types.SimpleNamespace(id=1), g

        async def protokoll(*a):
            await asyncio.sleep(dauer)

        async def verbinde(self, **kw):
            await asyncio.sleep(0.8)
            return await verbinden(self, **kw)

        async def trenne(self, force=False):
            ch = self.channel
            await trennen(self, force)
            asyncio.ensure_future(echt.on_voice_state_update(g.ich, VZ(ch), VZ(None)))
        await rein(b, cl, g.voice_channels[0], sven)
        await h.dc_play("technobase", BID, quelle="sender", member=sven, text_ch=50)
        await h.dc_control(BID, "pause")
        g.voice_client.an = False
        h._DCA_EV["voice"], Kanal.connect, VC.disconnect = protokoll, verbinde, trenne
        r = await h.dc_play("housetime", BID, quelle="sender", member=sven, text_ch=50)
        await asyncio.sleep(1.5)
        check(r.get("ok") and laeuft("housetime"), f"tote Verbindung: neuer Sender läuft und bleibt (Protokoll {dauer} s) {r}")
        h._DCA_EV["voice"], Kanal.connect, VC.disconnect = ev, verbinden, trennen
    p = player()
    await echt.on_voice_state_update(g.ich, VZ(g.voice_channels[0]), VZ(None))
    check(not p.get("cur"), "wirklich rausgeworfen: Musik ist weiterhin beendet")

    # --- Fehler ohne bekannten Grund ---
    kern, n = h._rad_prev_kern, []

    async def kaputt(*a, **k):
        n.append(1)
        return {"fehler": "„X“ ließ sich nicht abspielen."} if len(n) < 2 or len(n) > 2 else {"ok": True, "titel": "X"}
    h._rad_prev_kern = kaputt
    r = await h.dc_play("swr3", BID, quelle="sender", member=sven)
    check(r.get("ok") and len(n) == 2, "Start ohne Grund gescheitert: zweiter Versuch von selbst")
    r = await h.dc_play("swr3", BID, quelle="sender", member=sven)
    check("Grund: Die Sprachverbindung" in str(r.get("fehler")) and not h._rad_startet[BID], f"Fehler nennt den Grund: {r}")
    h._rad_prev_kern, Text.send = kern, senden

    # --- Bot-Start ---
    b, cl, g = neu(sender="swr3", kanal="11", an_start=True)
    party = g.voice_channels[0]
    await h._dc_bleiben(BID)
    check(g.voice_client and g.voice_client.channel is party and player().get("rad_pause"), "Bot-Start: Bot ist im Kanal und wartet (leer)")
    check(h._rad_bleibt(BID, g), "er bleibt auch allein im Autostart-Kanal")
    await rein(b, cl, party, sven)
    check(await bis(lambda: laeuft("swr3")), "der Erste, der kommt, hört den Sender")
    # Rauswurf / Verbindung verloren: zurück
    p = player()
    p["cur"], p["gen"] = None, p["gen"] + 1
    await g.voice_client.disconnect()
    await h._dc_bleiben(BID)
    h._dc_run[BID]["rad_soll"][0].pop("bis")
    await h._dc_bleiben(BID)
    check(await bis(lambda: laeuft("swr3")), "Verbindung verloren: Bot kommt zurück")
    await h.dc_verlassen(BID)
    await h._dc_bleiben(BID)
    check(not h._dc_run[BID]["rad_soll"] and g.voice_client is None, "„Verlassen“ von Hand: Bot bleibt weg")

    # --- 24/7-Leave-Logik: Originalereignis nur, wenn der Bot nicht bleiben soll ---
    h._rad_prev_client = lambda *a: Client(g)
    c2 = h._dc_make_client(b, discord, True)
    h._rad_halt.clear()
    g.voice_client = VC(g, party)
    await c2.on_voice_state_update(sven, VZ(party), VZ(None))
    a1 = len(c2.rufe)
    bot(sender="swr3", kanal="12", an_start=True)
    await c2.on_voice_state_update(sven, VZ(party), VZ(None))
    check((a1, len(c2.rufe)) == (0, 1), "allein: im Autostart-Kanal bleiben, sonst wie bisher gehen")

    # --- Aussetzer ---
    b, cl, g = neu()
    party = g.voice_channels[0]
    await rein(b, cl, party, sven)
    await h.dc_play("housetime", BID, member=sven, quelle="radio", text_ch=50)
    await bis(lambda: laeuft("housetime"))
    src = player()["_src"]
    Sender.zustand = "aus"
    check(await bis(lambda: int(player().get("rad_n") or 0) >= 4, 25), f"Sender weg: neue Versuche ({player().get('rad_n')})")
    n_msg = sum("antwortet gerade nicht" in (m.kw.get("content") or "") for m in nachrichten)
    check(n_msg == 1 and "antwortet" in player()["fehler"], f"genau eine Meldung im Chat ({n_msg})")
    Sender.zustand = "an"
    check(await bis(lambda: laeuft("housetime") and player()["_src"] is not src, 25), "Sender wieder da: läuft von selbst weiter")
    src = player()["_src"]
    Sender.zustand = "haengt"
    await bis(lambda: player()["_src"] is not src, 20)
    Sender.zustand = "an"
    check(await bis(lambda: laeuft("housetime") and player()["_src"] is not src, 20), "Sender hängt (kein Ton): neu verbunden")

    # --- Update trotz Radio, danach weiter ---
    check(not any(p.get("cur") and not p["cur"].get("radio") for p in h._dc_player.values()), "Radio zählt beim Update nicht als Musik")
    enden = []
    h._dcb_beenden = enden.append
    h.dcb_update_anfordern("a" * 40, "Test")
    check(enden == [42] and len(h._kv_get("discord_radio_weiter", {})["liste"]) == 1, "Update merkt sich das laufende Radio")
    b, cl, g = neu()
    sven.guild = g
    await rein(b, cl, g.voice_channels[0], sven)
    await h._dc_bleiben(BID)
    check(await bis(lambda: laeuft("housetime")), "nach dem Update läuft derselbe Sender weiter")
    h._dc_run[BID].pop("rad_soll")
    h._kv_set("discord_radio_weiter", {"t": time.time() - 1000, "liste": [{"bot": BID, "kanal": "12", "track": {}}]})
    await h._dc_bleiben(BID)
    check(h._dc_run[BID]["rad_soll"] == [], "alte Merker (> 15 Min.) gelten nicht")

    # --- Einstellungen ---
    x = {"id": BID, "gruppen": []}
    h._dc_apply(x, {"radio": {"sender": "swr3", "kanal": "11", "an_start": "1", "boese": 1}})
    check(x["radio"] == {"sender": "swr3", "kanal": "11", "an_start": True, "an_beitritt": False, "an_leer": False, "pause_leer": True}, f"Einstellungen geprüft übernommen: {x['radio']}")
    h._dc_apply(x, {"radio": {"pause_leer": 0}})
    check(x["radio"]["pause_leer"] is False and x["radio"]["sender"] == "swr3", "Teiländerung behält den Rest")
    check("radio" in h.DC_FELDER and h._rad_cfg({})["an_start"] is False and not h._rad_cfg({})["an_beitritt"], "Autostart ist ohne Einstellung aus")

    # --- Discord: /radio, Knöpfe ---
    e, vw = h._rad_tafel(discord, b, 9)
    kn = vw.children
    check(len(kn) == 17 and [k.style for k in kn].count(discord.ButtonStyle.success) == 1 and "HouseTime" in e.description, "Tafel: 16 Sender + Stopp, laufender ist grün")
    check(vw.to_components() and all(k.custom_id.startswith("rad:") for k in kn), "Knöpfe gehen auch nach einem Neustart")
    antworten = []

    class Resp:
        async def defer(self, **kw):
            pass

        async def send_message(self, *a, **kw):
            antworten.append((a, kw))

    async def edit(**kw):
        antworten.append(("edit", kw))

    async def followup(*a, **kw):
        antworten.append(("folge", a))
    tafel = Nachricht({})
    inter = types.SimpleNamespace(type=discord.InteractionType.component, data={"custom_id": "rad:bigfm"}, user=sven, guild=g, guild_id=9, channel_id=50,
                                  response=Resp(), message=tafel, edit_original_response=edit, original_response=lambda: asyncio.sleep(0, tafel), followup=types.SimpleNamespace(send=followup), channel=g.text)
    stufe = [0]
    h._dc_stufe = lambda b_, u, recht: stufe[0]
    await h._dca_ev(BID, "interaction", cl, inter)
    check(len(antworten) == 1 and antworten[0][1].get("ephemeral") and laeuft("housetime"), "Knopf ohne Recht: nur ein Hinweis")
    stufe[0] = 1
    nachrichten.clear()
    await h._dca_ev(BID, "interaction", cl, inter)
    check(await bis(lambda: laeuft("bigfm")) and antworten[-1][0] == "edit" and not nachrichten, f"Knopf startet den Sender, ohne Extra-Nachricht {antworten[-1][:1]}")
    Sender.titel = "Dritte - Lied Drei"
    check(await bis(lambda: any("Lied Drei" in (x["embed"].description or "") for x in tafel.edits), 5), "Tafel zeigt den laufenden Titel")
    inter.data = {"custom_id": "rad:!stop"}
    await h._dca_ev(BID, "interaction", cl, inter)
    check(laeuft("bigfm"), "Stopp braucht das Recht „Musik steuern“")
    stufe[0] = 2
    await h._dca_ev(BID, "interaction", cl, inter)
    check(not player().get("cur") and antworten[-1][1]["view"].children[-1].disabled, "Stopp-Knopf geht")

    from discord import app_commands
    echt = discord.Client(intents=discord.Intents.none())
    echt.tree = app_commands.CommandTree(echt)
    h._dc_commands(echt, BID, discord, app_commands)
    cmd = echt.tree.get_command("radio")
    check(cmd and not cmd.parameters[0].required and cmd.parameters[0].autocomplete, "/radio geht auch ohne Namen, mit Vorschlägen")
    v = await cmd._params["sender"].autocomplete(None, "base")
    check([x.value for x in v] == ["TechnoBase.FM", "HardBase.FM", "TranceBase.FM"], f"Vorschläge: {[x.value for x in v]}")
    await cmd.callback(inter)
    check(len(antworten[-1][1]["view"].children) == 17, "/radio zeigt die Tafel")
    msg = types.SimpleNamespace(author=sven, guild=g, channel=g.text)
    nachrichten.clear()
    a = await h._dc_message_cmd(b, msg, "!radio")
    check(a is None and len(nachrichten) == 1, "!radio schickt die Tafel")
    a = await h._dc_message_cmd(b, msg, "!radio chillhouse")
    check("Chillhouse" in a and await bis(lambda: laeuft("chillhouse")), f"!radio Name: {a}")
    a = await h._dc_message_cmd(b, msg, "!radio gibtsnicht")
    check("nicht gefunden" in a and laeuft("chillhouse"), f"unbekannter Sender: {a}")
    check("zum Antippen" in h._dc_help(b), "Hilfe erklärt /radio")
    r = await h.dc_play(URL + "eigener", BID, quelle="radio", member=sven)
    check(r.get("ok") and await bis(lambda: laeuft("x")), f"eigene Stream-Adresse: {r.get('meldung')}")
    h._rad_prev_resolve = echt_resolve
    neu()
    await asyncio.sleep(0.3)


asyncio.run(asyncio.wait_for(main(), 240))
srv.shutdown()
print(f"\n{'ALLES OK' if not fehler else str(len(fehler)) + ' FEHLER'}")
os.chdir(ROOT)
shutil.rmtree(tmp, ignore_errors=True)
os._exit(1 if fehler else 0)
