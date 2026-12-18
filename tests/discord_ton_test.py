"""Discord-Musik: „spielt angeblich, aber man hört nichts“. Ton-Wächter zählt echte Ton-Frames (Position im Fenster kommt
daraus), meldet nach ein paar Sekunden ohne Ton den Grund aus dem ffmpeg-Protokoll, versucht einmal den Ersatzweg über
yt-dlp und erkennt Discord-Gründe (Recht „Sprechen“ fehlt, Server-Stumm, Stage-Zuhörer).
Braucht discord.py und ffmpeg (sonst imageio-ffmpeg). Kein Netz, kein echtes Discord. Aufruf: python tests/discord_ton_test.py
"""
import asyncio
import math
import os
import shutil
import struct
import sys
import tempfile
import wave
from pathlib import Path

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

ROOT = Path(__file__).resolve().parent.parent
tmp = Path(tempfile.mkdtemp(prefix="hud-dcton-"))
shutil.copy2(ROOT / "server" / "botserver.py", tmp / "hud_server.py")
(tmp / "autoupdate.flag").write_text("0", encoding="ascii")
for k in [k for k in os.environ if k.startswith(("JARVIS_", "OPENJARVIS_"))]:
    os.environ.pop(k)
os.environ["JARVIS_DISCORD_OFF"] = "1"
os.environ["JARVIS_DC_POT"] = "0"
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
check(bool(h._ffmpeg()), f"ffmpeg da: {h._ffmpeg()}")

# 3 s Ton als WAV (ohne ffmpeg erzeugt)
wav = tmp / "ton.wav"
with wave.open(str(wav), "wb") as w:
    w.setnchannels(1)
    w.setsampwidth(2)
    w.setframerate(48000)
    w.writeframes(b"".join(struct.pack("<h", int(8000 * math.sin(i / 20))) for i in range(48000 * 3)))


def lies(src, n=10_000):
    k = 0
    while k < n and src.read():
        k += 1
    return k


# --- Quelle mit Zähler: echte Frames, Position daraus, Lautstärke durchgereicht ---
src = h._dc_source(discord, {"stream": str(wav)}, 60, 0.0, key="b1-1")
check(isinstance(src, discord.AudioSource), "Quelle ist eine discord.AudioSource (vc.play nimmt sie)")
n = lies(src)
src.cleanup()
check(140 <= n <= 160 and src.frames == n, f"3 s Ton = ~150 Frames gezählt ({n})")
p = {"gen": 5, "_src": src, "_src_gen": 5, "t0": 1.0, "pause_t": 0.0}
check(abs(h._dc_pos(p) - n * 0.02) < 0.01, f"Position aus den Frames ({h._dc_pos(p):.2f} s), nicht aus der Uhr")
p["gen"] = 6
check(h._dc_pos(p) > 1000, "alter Zähler gilt nach Titelwechsel nicht mehr (Uhr als Ersatz)")
src2 = h._dc_source(discord, {"stream": str(wav)}, 80, 1.5, key="b1-1")
check(src2.start == 1.5, "Startstelle beim Spulen gemerkt")
if discord.opus.is_loaded():
    check(abs(src2.volume - 0.8) < 1e-6, "Lautstärke live änderbar (libopus da)")
    src2.volume = 0.3
    check(abs(src2.inner.volume - 0.3) < 1e-6, "Lautstärke geht an die innere Quelle")
else:
    check(not hasattr(src2, "volume"), "ohne libopus: keine Live-Lautstärke (Neustart an gleicher Stelle)")
src2.cleanup()

# --- nachgebautes Discord ---
class Perms:
    def __init__(self, speak=True):
        self.speak = speak


class VS:
    def __init__(self, mute=False, suppress=False):
        self.mute, self.suppress = mute, suppress


class Me:
    def __init__(self, vs=None):
        self.voice = vs or VS()
        self.edits = []

    async def edit(self, **kw):
        self.edits.append(kw)
        self.voice.suppress = kw.get("suppress", self.voice.suppress)


class Chan:
    def __init__(self, name="Stammtisch", speak=True):
        self.name, self.id, self._speak = name, 7, speak

    def permissions_for(self, me):
        return Perms(self._speak)


class VC:
    def __init__(self, ch):
        self.channel, self.stopped, self.played = ch, 0, []

    def is_connected(self):
        return True

    def is_paused(self):
        return False

    def is_playing(self):
        return True

    def stop(self):
        self.stopped += 1

    def play(self, src, after=None):
        self.played.append(src)


class G:
    def __init__(self, ch, me):
        self.me, self.voice_client, self.id = me, VC(ch), 1


class Cl:
    def __init__(self, g):
        self.g = g

    def get_guild(self, gid):
        return self.g


gesagt = []


async def say(p, text):
    gesagt.append(text)


h._dc_say = say
h.DC_TON_PRUEF_S = 1.5
h.DC_TON_PRUEF_PIPE_S = 1.5


def setup(speak=True, vs=None):
    ch = Chan(speak=speak)
    g = G(ch, Me(vs))
    h._dc_run["b1"] = {"client": Cl(g), "status": "online"}
    p = {"bid": "b1", "gid": 1, "gen": 1, "queue": [], "cur": {"titel": "Sweet Dreams", "url": "https://www.youtube.com/watch?v=x"},
         "pause_t": 0.0, "t0": 0.0, "vol": 60, "fehler": ""}
    return p, g


async def main():
    # Hinweise aus Discord
    g = G(Chan(speak=False), Me())
    check("Sprechen" in h._dc_sprech_hinweis(g, g.voice_client.channel), "fehlendes Recht „Sprechen“ erkannt")
    g = G(Chan(), Me(VS(mute=True)))
    check("stummgeschaltet" in h._dc_sprech_hinweis(g, g.voice_client.channel), "Server-Stumm erkannt")
    g = G(Chan(), Me(VS(suppress=True)))
    check("Stage" in h._dc_sprech_hinweis(g, g.voice_client.channel), "Stage-Zuhörer erkannt")
    await h._dc_sprechen_lassen(g, g.voice_client.channel)
    check(g.me.edits == [{"suppress": False}] and not h._dc_sprech_hinweis(g, g.voice_client.channel), "Stage: Bot macht sich selbst zum Sprecher")
    check(h._dc_sprech_hinweis(G(Chan(), Me()), Chan()) == "", "alles gut = kein Hinweis")

    # 1) Quelle liefert nichts (Server antwortet nicht) -> erst Ersatzweg über yt-dlp, dann Grund + nächster Titel
    p, g = setup()
    leer = h._dc_source(discord, {"stream": "http://127.0.0.1:9/nichts.mp3"}, 60, 0.0, key="b1-1")
    lies(leer)  # ffmpeg bricht ab, 0 Frames
    starts = []

    async def fake_start(p_, vc, info, start, versuch=0):
        starts.append((info.get("pipe"), start, versuch))

    orig_start = h._dc_start_source
    h._dc_start_source = fake_start
    await h._dc_ton_waechter(p, 1, leer, {"stream": "http://127.0.0.1:9/nichts.mp3"}, 0)
    check(starts == [("https://www.youtube.com/watch?v=x", 0.0, 1)], f"kein Ton -> Ersatzweg über yt-dlp mit der Seiten-Adresse ({starts})")
    check(any("anderen Weg" in t for t in gesagt), "Discord bekommt Bescheid, dass ein zweiter Weg probiert wird")
    await h._dc_ton_waechter(p, 1, leer, {"pipe": "https://www.youtube.com/watch?v=x"}, 1)
    check(g.voice_client.stopped == 1 and p.get("_skip"), "zweiter Versuch ohne Ton -> nächster Titel")
    check(p["fehler"] == "Kein Ton: Keine Verbindung zur Quelle (Zeitüberschreitung/Netz).", f"Grund im Fenster: {p['fehler']}")
    check(any(t.startswith("🔇 Kein Ton") for t in gesagt), "Grund steht im Discord-Textkanal")
    # 1b) Heimweg über Home Assistant liefert nichts -> Server versucht es selbst (yt-dlp mit Cookies), nicht gleich überspringen
    starts.clear()
    await h._dc_ton_waechter(p, 1, leer, {"stream": "http://x/j/heim/strom/t", "ueber": "Home Assistant", "heim": "s"}, 0)
    check(starts == [("https://www.youtube.com/watch?v=x", 0.0, 1)], f"Heimweg ohne Ton -> Ersatzweg auf dem Server ({starts})")
    check("Home Assistant" in (h._dc_yt.get("heim_fehler") or ""), "Heimweg-Störung wird gemerkt")
    h._dc_yt["heim_fehler"] = ""
    # 1a) Sven 18.12. 17:43: googlevideo gibt dem Server 403. Sven: autark -> erst eigene Wege (yt-dlp, SoundCloud), HA zuletzt
    starts.clear()
    h._dc_yt.pop("sperre", None)
    alt_log, alt_sync = h._dc_ff_log, h._dc_stream_sync
    h._dc_ff_log = lambda s_: "[https @ 0x1] HTTP error 403 Forbidden | Error opening input file https://rr2---sn-x.googlevideo.com/videoplayback?x=1"
    heim_q, sc_q = [], []
    h._dc_heim_fn = lambda q: heim_q.append(q) or {"stream": "https://1.2.3.4:8765/j/heim/strom/t", "titel": "Sweet Dreams", "tls_aus": True}
    h._dc_stream_sync = lambda t: sc_q.append(t) or {"stream": "https://cf-media.sndcdn.com/x.mp3", "titel": "Sweet Dreams", "url": "https://soundcloud.com/x"}
    try:
        gv = {"stream": "https://rr2---sn-x.googlevideo.com/videoplayback?x=1", "laden": True}
        await h._dc_ton_waechter(p, 1, leer, gv, 0)
        check(starts and starts[0][0] == "https://www.youtube.com/watch?v=x" and not heim_q,
              f"403 -> erst yt-dlp auf dem Server, nicht HA ({starts}, HA {heim_q})")
        check(h._dc_yt_frisch_gesperrt(), "Sperre gemerkt -> nächste Titel suchen gleich einen Weg mit Ton-Probe")
        # yt-dlp brachte auch nichts -> gleicher Titel von SoundCloud (nur bei Suche/Spotify, nicht bei festem Link)
        starts.clear()
        p["cur"]["suche"] = "Eurythmics Sweet Dreams"
        await h._dc_ton_waechter(p, 1, leer, {**gv, "pipe": "https://www.youtube.com/watch?v=x", "laden": False}, 1)
        check(sc_q and sc_q[0].get("nur") == "soundcloud" and not heim_q and starts and starts[0][2] == 2,
              f"dann SoundCloud mit gleichem Titel ({[x.get('suche') for x in sc_q]}, HA {heim_q})")
        check(any("SoundCloud" in t for t in gesagt), "Discord bekommt Bescheid: Ton kommt von SoundCloud")
        # SoundCloud auch nicht -> Notfall HA
        starts.clear()
        await h._dc_ton_waechter(p, 1, leer, {"stream": "https://cf-media.sndcdn.com/x.mp3", "ueber": "SoundCloud",
                                               "_pipe_versucht": True, "_sc_versucht": True}, 2)
        check(heim_q == ["https://www.youtube.com/watch?v=x"] and starts and starts[0][2] == 3, f"zuletzt Notfall über HA ({heim_q})")
        check(any("Notfall" in t and "Home Assistant" in t for t in gesagt), "Discord: HA nur als Notfall")
        p["cur"].pop("suche", None)
    finally:
        h._dc_heim_fn, h._dc_ff_log, h._dc_stream_sync = None, alt_log, alt_sync
        h._dc_yt.pop("sperre", None)
    leer.cleanup()
    h._dc_start_source = orig_start

    # 1c) Quelle endet sofort ohne einen Ton (z. B. Heimweg liefert nichts): nicht still zum nächsten Titel, sondern Ersatzweg
    gesagt.clear()
    p, g = setup()
    quellen, nach = [], []

    class LeerSrc:
        frames, start = 0, 0.0

    alt_source, alt_next = h._dc_source, h._dc_play_next
    h._dc_source = lambda discord_, info, vol, start=0.0, key="x": quellen.append(dict(info)) or LeerSrc()
    h._dc_play_next = lambda p_, nachricht=True: nach.append(1) or asyncio.sleep(0)
    alt_play = VC.play
    VC.play = lambda self, src, after=None: self.played.append((src, after))
    try:
        await h._dc_start_source(p, g.voice_client, {"stream": "http://jarvis/j/heim/strom/t", "ueber": "Home Assistant", "heim": "s"}, 0.0)
        g.voice_client.played[-1][1](None)  # ffmpeg endet sofort (Code 251), after() kommt
        await asyncio.sleep(0.3)
        check(len(quellen) == 2 and quellen[1].get("pipe") == "https://www.youtube.com/watch?v=x" and not nach,
              f"sofort zu Ende ohne Ton -> Ersatzweg statt still weiter ({[q.get('pipe') or q.get('ueber') for q in quellen]}, weiter={len(nach)})")
        g.voice_client.played[-1][1](None)  # Ersatzweg endet auch ohne Ton
        await asyncio.sleep(0.3)
        check(nach and p.get("fehler", "").startswith("Kein Ton") and any(t.startswith("🔇 Kein Ton") for t in gesagt),
              f"zweimal kein Ton -> Grund + nächster Titel ({p.get('fehler')})")
    finally:
        p["gen"] += 1  # noch schlafende Wächter dieses Tests ohne Wirkung
        h._dc_source, h._dc_play_next, VC.play = alt_source, alt_next, alt_play

    # 1d) Heimweg über Jarvis mit eigenem Zertifikat / IP statt Hostname: ffmpeg darf das Zertifikat nicht prüfen
    #     (Sven 18.12.: „certificate verify failed“ -> Code 251, kein Ton). Echter https-Server mit selbst signiertem Zertifikat.
    import ssl, subprocess, threading, http.server, functools
    tmp = Path(tempfile.mkdtemp(prefix="hud-dctls-"))
    if subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-keyout", str(tmp / "k.pem"), "-out", str(tmp / "c.pem"),
                       "-days", "1", "-subj", "/CN=jarvis.example"], capture_output=True).returncode == 0:
        (tmp / "t.wav").write_bytes(wav.read_bytes())
        srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(tmp)))
        kx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        kx.load_cert_chain(str(tmp / "c.pem"), str(tmp / "k.pem"))
        srv.socket = kx.wrap_socket(srv.socket, server_side=True)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        url = f"https://127.0.0.1:{srv.server_address[1]}/t.wav"
        h._dc_heim_fn = lambda s_: {"stream": url, "titel": "Heim", "tls_aus": True}
        try:
            info = h._dc_heim("ytsearch1:x", {})
        finally:
            h._dc_heim_fn = None
        check(info and info.get("tls_aus") and info.get("ueber") == "Home Assistant", "Heimweg reicht „Zertifikat nicht prüfen“ an den Player weiter")
        heim = h._dc_source(discord, info, 60, 0.0, key="b1-1")
        lies(heim, 20)
        args = " ".join(map(str, getattr(getattr(heim.inner, "original", heim.inner), "_process").args))
        heim.cleanup()
        check("-tls_verify 0" in args, "ffmpeg bekommt -tls_verify 0 beim Heimweg")
        check(heim.frames > 0, f"Ton kommt über https mit selbst signiertem Zertifikat an ({heim.frames} Frames)")
        streng = h._dc_source(discord, {"stream": url}, 60, 0.0, key="b1-1")
        args = " ".join(map(str, getattr(getattr(streng.inner, "original", streng.inner), "_process").args))
        streng.cleanup()
        check("-tls_verify" not in args, "andere Quellen (YouTube, Radio) prüfen das Zertifikat weiter")
        srv.shutdown()
    else:
        print("  (openssl fehlt: Zertifikats-Test übersprungen)")

    # 1d2) Eigener Lader wie Lavalink: Ton in Stücken (Range), 403 mitten im Titel -> neue Adresse, Ton geht weiter
    import http.server as _hs, threading as _th
    daten = wav.read_bytes()
    gesehen, sperre_ab = [], {"n": 1}

    class RangeH(_hs.BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_GET(self):
            m = __import__("re").match(r"bytes=(\d+)-(\d*)", self.headers.get("Range", ""))
            a_, b_ = int(m.group(1)), int(m.group(2) or len(daten) - 1)
            gesehen.append((self.path, a_))
            if a_ >= 16384 and "neu" not in self.path and sperre_ab["n"]:
                sperre_ab["n"] -= 1
                self.send_response(403)
                self.end_headers()
                return
            b_ = min(b_, len(daten) - 1)
            self.send_response(206)
            self.send_header("Content-Range", f"bytes {a_}-{b_}/{len(daten)}")
            self.send_header("Content-Length", str(b_ - a_ + 1))
            self.end_headers()
            self.wfile.write(daten[a_:b_ + 1])

    rs = _hs.ThreadingHTTPServer(("127.0.0.1", 0), RangeH)
    _th.Thread(target=rs.serve_forever, daemon=True).start()
    gurl = f"http://127.0.0.1:{rs.server_address[1]}/videoplayback"
    alt_stueck, alt_neu = h.DC_LADE_STUECK, h._dc_yt_neue_url
    h.DC_LADE_STUECK = 8192
    h._dc_yt_neue_url = lambda info: gurl + "?neu=1"
    try:
        logf = open(tmp / "lader.log", "wb")
        ld = h._DcLader({"stream": gurl, "headers": {"User-Agent": "x"}, "url": "https://www.youtube.com/watch?v=x"}, logf)
        got = ld.stdout.read()
        logf.close()
        check(got == daten, f"Lader: ganzer Ton kommt an, trotz 403 mitten drin ({len(got)}/{len(daten)} Bytes)")
        check(any("neu" in x[0] for x in gesehen) and all(x[1] % 8192 == 0 for x in gesehen),
              f"Lader: Stücke per Range, nach 403 neue Adresse ({len(gesehen)} Anfragen)")
        sperre_ab["n"] = 0
        src = h._dc_source(discord, {"stream": gurl, "headers": {}, "laden": True, "url": "https://www.youtube.com/watch?v=x"}, 60, 0.0, key="b1-1")
        lies(src, 20)
        src.cleanup()
        check(src.frames > 0, f"Wiedergabe über den eigenen Lader liefert Ton ({src.frames} Frames)")
    finally:
        h.DC_LADE_STUECK, h._dc_yt_neue_url = alt_stueck, alt_neu
        rs.shutdown()

    # Sven 18.12. 18:23: web_embedded gab eine HLS-Liste statt Ton -> ffmpeg „Invalid data“. HLS nicht über den Lader
    o = h._dc_info_aus({"url": "https://manifest.googlevideo.com/api/manifest/hls_playlist/x/index.m3u8", "protocol": "m3u8_native",
                        "title": "T"}, "s", {})
    check(o["hls"] and not h._dc_ist_gv(o), "HLS-Liste wird erkannt und geht direkt an ffmpeg, nicht an den Lader")
    o = h._dc_info_aus({"url": "https://rr1---sn-x.googlevideo.com/videoplayback?itag=251", "protocol": "https", "title": "T"}, "s", {})
    check(not o["hls"] and h._dc_ist_gv(o), "direkte Ton-Datei geht an den Lader")

    class M3uH(_hs.BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_GET(self):
            body = b"#EXTM3U\n#EXT-X-VERSION:3\n"
            self.send_response(206)
            self.send_header("Content-Range", f"bytes 0-{len(body) - 1}/{len(body)}")
            self.end_headers()
            self.wfile.write(body)
    ms = _hs.ThreadingHTTPServer(("127.0.0.1", 0), M3uH)
    _th.Thread(target=ms.serve_forever, daemon=True).start()
    try:
        logf = open(tmp / "lader2.log", "wb")
        ld = h._DcLader({"stream": f"http://127.0.0.1:{ms.server_address[1]}/x", "headers": {}}, logf)
        got = ld.stdout.read()
        logf.close()
        check(got == b"" and "keinen Ton" in (tmp / "lader2.log").read_text(encoding="utf-8"),
              "Lader reicht keine HLS-Liste/HTML an ffmpeg weiter, sondern meldet es")
    finally:
        ms.shutdown()

    # Ton-Probe: 403 -> anderer Client/anderes Netz wird gesucht und gemerkt
    alt_info, alt_probe = h._dc_ytdlp_info, h._dc_ton_probe
    versucht = []

    def info_f(src_, clients=None, netz=None, **kw):
        versucht.append((tuple(clients or ()), netz))
        return {"url": f"https://rr1.googlevideo.com/videoplayback?c={'-'.join(clients or ['std'])}&n={netz}", "title": "T",
                "webpage_url": "https://www.youtube.com/watch?v=x"}
    h._dc_ytdlp_info = info_f
    h._dc_ton_probe = lambda out, netz=None: 206 if ("c=tv-web_safari" in out["stream"] and netz == "0.0.0.0") else 403
    h._dc_yt.update(client=None, netz=None)
    try:
        r = h._dc_yt_pruefen({"stream": "https://rr1.googlevideo.com/videoplayback?c=std&n=None", "headers": {}}, "https://www.youtube.com/watch?v=x", {})
        check(r and r.get("laden") and h._dc_yt.get("client") == ("tv", "web_safari") and h._dc_yt.get("netz") == "0.0.0.0",
              f"403 -> Client × Netz durchprobiert, Weg mit Ton gemerkt ({h._dc_yt.get('client')}, {h._dc_yt.get('netz')}, {len(versucht)} Versuche)")
        versucht.clear()
        h._dc_stream_sync({"suche": "Jolene"})
        check(versucht and versucht[0] == (("tv", "web_safari"), "0.0.0.0"), f"nächster Titel nimmt gleich den gemerkten Weg ({versucht[:1]})")
    finally:
        h._dc_ytdlp_info, h._dc_ton_probe = alt_info, alt_probe
        h._dc_yt.update(client=None, netz=None)
        h._dc_yt.pop("sperre", None)

    # 1e) Sven (18.12.): Titel ohne Ton dürfen nicht aus der Playlist verschwinden
    gesagt.clear()
    p, g = setup()
    alt_sync, alt_start, alt_np = h._dc_stream_sync, h._dc_start_source, h._dc_np_msg
    gestartet = []

    async def start_ok(p_, vc, info, start, versuch=0):
        gestartet.append(info["titel"])

    async def np_leer(p_):
        return None

    try:
        h._dc_start_source, h._dc_np_msg = start_ok, np_leer
        h._dc_stream_sync = lambda t: {"stream": "x", "titel": t.get("titel"), "url": "https://www.youtube.com/watch?v=" + t["titel"]}
        p["cur"] = {"titel": "A", "url": "https://www.youtube.com/watch?v=A"}
        p["queue"] = [{"titel": "B"}, {"titel": "C"}]
        p["_hinten"], p["_skip"], p["_fehl_folge"] = True, True, 1  # so hinterlässt der Ton-Wächter einen Titel ohne Ton
        await h._dc_play_next(p)
        check(p["cur"]["titel"] == "B" and [t["titel"] for t in p["queue"]] == ["C", "A"] and p["queue"][-1].get("fehl") == 1,
              f"kein Ton -> Titel hinten wieder angestellt, nicht weg ({[t['titel'] for t in p['queue']]})")

        def nie(t):
            raise h._DcNichtAbspielbar(t.get("titel"), "YouTube: gesperrt")
        h._dc_stream_sync = nie
        p["cur"], p["_fehl_folge"] = None, 0
        p["queue"] = [{"titel": x} for x in "DEFGH"]
        gestartet.clear()
        await h._dc_play_next(p)
        check(len(p["queue"]) == 5 and sorted(t["titel"] for t in p["queue"]) == list("DEFGH"),
              f"nicht abspielbar -> alle Titel bleiben in der Liste ({[t['titel'] for t in p['queue']]})")
        check(p["cur"] is None and any(t.startswith("⏸️") and "Liste bleibt (5 Titel)" in t for t in gesagt) and p["fehler"].startswith("Angehalten"),
              f"nach 3 Fehlern hintereinander anhalten statt die Liste leer zu spielen ({p['fehler'][:80]})")
        check(p.get("_fehl_folge") == 0, "„Nächster“ startet danach wieder neue Versuche")
        p["_fehl_folge"] = 3
        p["cur"] = {"titel": "X"}
        p["_hinten"] = True
        await h._dc_play_next(p)
        check(p["cur"] is None and len(p["queue"]) == 6, "dritter Titel ohne Ton -> Anhalten, auch dieser bleibt in der Liste")
    finally:
        h._dc_stream_sync, h._dc_start_source, h._dc_np_msg = alt_sync, alt_start, alt_np

    # 2) Ton fließt, aber der Bot darf nicht sprechen
    gesagt.clear()
    p, g = setup(speak=False)
    ok = h._dc_source(discord, {"stream": str(wav)}, 60, 0.0, key="b1-1")
    lies(ok, 20)
    await h._dc_ton_waechter(p, 1, ok, {}, 0)
    ok.cleanup()
    check("Sprechen" in p["fehler"] and g.voice_client.stopped == 0, f"Ton fließt, Recht fehlt -> Hinweis, Titel läuft weiter ({p['fehler']!r}, {g.voice_client.stopped}, {ok.frames})")

    # 3) alles gut -> kein Hinweis, nichts gestoppt
    gesagt.clear()
    p, g = setup()
    ok = h._dc_source(discord, {"stream": str(wav)}, 60, 0.0, key="b1-1")
    lies(ok, 20)
    await h._dc_ton_waechter(p, 1, ok, {}, 0)
    ok.cleanup()
    check(not p["fehler"] and not gesagt and g.voice_client.stopped == 0, "Ton ok -> keine Meldung")

    # 4) Titel gewechselt / pausiert -> Wächter schweigt
    p, g = setup()
    p["gen"] = 2
    leer = h._dc_source(discord, {"stream": "http://127.0.0.1:9/x.mp3"}, 60, 0.0, key="b1-1")
    await h._dc_ton_waechter(p, 1, leer, {}, 0)
    leer.cleanup()
    check(g.voice_client.stopped == 0 and not p["fehler"], "alter Wächter nach Titelwechsel ohne Wirkung")

    # 4b) halbe Verbindung (Kanal gesetzt, aber nicht verbunden) -> erst trennen, dann neu verbinden statt move_to bis Timeout
    class HalbVC:
        def __init__(self, ch, ok):
            self.channel, self.ok, self.log = ch, ok, []

        def is_connected(self):
            return self.ok

        async def move_to(self, ch):
            self.log.append("move")

        async def disconnect(self, force=False):
            self.log.append("trennen")
            gilde.voice_client = None

    class Gilde:
        voice_client = None

    gilde = Gilde()

    class VKanal:
        id, name, guild = 9, "Stammtisch", gilde

        async def connect(self, **kw):
            gilde.voice_client = HalbVC(self, True)
            return gilde.voice_client

    k = VKanal()
    halb = HalbVC(k, False)
    gilde.voice_client = halb
    neu = await h._dc_verbinden(k)
    check(halb.log == ["trennen"] and neu.is_connected(), f"halbe Verbindung wird getrennt und neu aufgebaut ({halb.log})")
    gleich = await h._dc_verbinden(k)
    check(gleich is neu and neu.log == [], "verbunden im selben Kanal -> nichts tun (kein move_to)")
    check("UDP" in h._dc_vgrund(h.asyncio.TimeoutError()), "TimeoutError bekommt einen verständlichen Grund")

    # 4b2) Discord bestätigt den Beitritt nicht (Bot_System im 24/7-Kanal): Rechte prüfen, Geister-Eintrag abmelden, klarer Grund
    class P2:
        def __init__(self, connect=True, view=True):
            self.connect, self.view_channel, self.move_members, self.speak = connect, view, False, True

    class Ich:
        def __init__(self, im_kanal=False):
            self.voice = type("V", (), {"channel": object()})() if im_kanal else None

        def is_timed_out(self):
            return False

    class Gilde2:
        def __init__(self, me):
            self.me, self.voice_client, self.vs = me, None, []

        async def change_voice_state(self, channel=None):
            self.vs.append(channel)

    class K2:
        id, name, user_limit, members = 11, "24/7", 0, []

        def __init__(self, g, perms, haengt=False):
            self.guild, self._p, self.haengt = g, perms, haengt

        def permissions_for(self, me):
            return self._p

        async def connect(self, **kw):
            if self.haengt:
                raise h.asyncio.TimeoutError()
            return "vc"

    g2 = Gilde2(Ich())
    try:
        await h._dc_verbinden(K2(g2, P2(connect=False)))
        check(False, "ohne Recht Verbinden -> Fehler")
    except h._DcKeinZutritt as exc:
        check("Verbinden" in str(exc) and "Berechtigungen" in str(exc), f"fehlendes Recht „Verbinden“ wird genannt ({exc})")
    k3 = K2(g2, P2())
    k3.user_limit, k3.members = 2, [1, 2]
    try:
        await h._dc_verbinden(k3)
        check(False, "voller Kanal -> Fehler")
    except h._DcKeinZutritt as exc:
        check("voll" in str(exc), "voller Kanal wird genannt")
    g3 = Gilde2(Ich(im_kanal=True))
    alt_sleep = h.asyncio.sleep

    async def schnell(t, *a, **k):
        return await alt_sleep(0)

    h.asyncio.sleep = schnell
    try:
        check(await h._dc_verbinden(K2(g3, P2())) == "vc" and g3.vs == [None], "Discord führt den Bot noch im Kanal -> erst abmelden, dann rein")
        g4 = Gilde2(Ich())
        try:
            await h._dc_verbinden(K2(g4, P2(), haengt=True))
            check(False, "keine Bestätigung -> Fehler")
        except h._DcKeinZutritt as exc:
            check("nicht bestätigt" in str(exc) and "Rechte" in str(exc) and g4.vs == [None], f"keine Bestätigung von Discord -> klarer Grund, abgemeldet ({exc})")
        h._dc_js["v_ok"] = h.time.time() + 5
        try:
            await h._dc_verbinden(K2(Gilde2(Ich()), P2(), haengt=True))
        except h._DcKeinZutritt:
            check(False, "nach Bestätigung hängt der Sprachserver -> TimeoutError (UDP)")
        except h.asyncio.TimeoutError:
            check(True, "nach Bestätigung hängt der Sprachserver -> TimeoutError (UDP)")
        h._dc_js["v_ok"] = 0
    finally:
        h.asyncio.sleep = alt_sleep

    # 4c) langsamer Befehl von devsven.de blockiert den Abgleich nicht
    alt_bef, alt_w = h._dc_befehl, h.DC_BEFEHL_WARTEN
    fertig = []

    async def langsam(c):
        await asyncio.sleep(1.0)
        fertig.append(c["id"])
        return {"ok": True}

    h._dc_befehl, h.DC_BEFEHL_WARTEN = langsam, 0.2
    t0 = h.time.time()
    r = await h._dc_befehl_kurz({"id": 7})
    check(h.time.time() - t0 < 0.6 and r.get("ok") and "Moment" in r.get("meldung", ""), "langsamer Befehl: Abgleich wartet nur kurz")
    await asyncio.sleep(1.1)
    check(fertig == [7], "Befehl läuft im Hintergrund zu Ende")
    h._dc_befehl, h.DC_BEFEHL_WARTEN = alt_bef, alt_w

    # 5) echter Start: Zähler + Wächter hängen an der Wiedergabe, Ansicht zeigt ton/fehler
    p, g = setup()
    p["cur"] = {"titel": "T", "url": ""}
    await h._dc_start_source(p, g.voice_client, {"stream": str(wav)}, 0.0)
    src = g.voice_client.played[-1]
    check(p["_src"] is src and p["_src_gen"] == p["gen"], "Wiedergabe merkt sich den Zähler")
    lies(src, 50)
    v = h._dc_np_view(p)
    check(v["ton"] is True and v["pos"] == 1, f"Fenster: Ton fließt, Position {v['pos']} s aus 50 Frames")
    src.cleanup()
    p["gen"] += 1  # Wächter beenden



# --- YouTube sperrt die Server-IP: andere Clients, dann Invidious-Spiegel, ohne Handarbeit ---
import httpx  # noqa: E402

SPERRE = "ERROR: [youtube] abc: Sign in to confirm you're not a bot. Use --cookies-from-browser or --cookies"
aufrufe = []


def yt_nur(client_ok):
    def f(src, flat=False, fehler_ueberspringen=False, clients=None, netz=None):
        aufrufe.append((src, tuple(clients or ())))
        if src.startswith("scsearch"):
            return {"entries": [None]}
        if clients and tuple(clients) == client_ok:
            return {"entries": [{"url": "https://rr1.googlevideo.com/x", "title": "Sweet Dreams", "duration": 179, "webpage_url": "https://www.youtube.com/watch?v=abcdefghijk"}]}
        raise RuntimeError(SPERRE)
    return f


alt_info, alt_probe = h._dc_ytdlp_info, h._dc_ton_probe
h._dc_ton_probe = lambda out, netz=None: 206  # googlevideo liefert hier Ton (eigener Test für 403 weiter unten)
h._dc_ytdlp_info = yt_nur(("mweb",))
r = h._dc_stream_sync({"suche": "Sweet Dreams"})
check(r["stream"].startswith("https://rr1") and h._dc_yt["client"] == ("mweb",), f"Sperre -> anderer Client (mweb) spielt und wird gemerkt ({aufrufe})")
aufrufe.clear()
h._dc_stream_sync({"suche": "Jolene"})
check(aufrufe == [("ytsearch1:Jolene", ("mweb",))], f"nächster Titel nimmt gleich den gemerkten Client ({aufrufe})")

# alle Clients gesperrt -> Spiegel
h._dc_yt["client"] = None
h._dc_ytdlp_info = yt_nur(("gibt-es-nicht",))
spiegel = []


def mock(req):
    u = str(req.url)
    spiegel.append(u)
    if "instances.json" in u:
        return httpx.Response(200, json=[["kaputt.example", {"api": True, "type": "https", "uri": "https://kaputt.example"}],
                                         ["gut.example", {"api": True, "type": "https", "uri": "https://gut.example"}],
                                         ["onion", {"api": True, "type": "onion", "uri": "http://x.onion"}]])
    if u.startswith("https://kaputt.example"):
        return httpx.Response(502)
    if "/api/v1/search" in u:
        return httpx.Response(200, json=[{"type": "channel"}, {"type": "video", "videoId": "abcdefghijk", "title": "Sweet Dreams"}])
    if "/api/v1/videos/abcdefghijk" in u:
        return httpx.Response(200, json={"title": "Sweet Dreams", "lengthSeconds": 179, "videoThumbnails": [{"quality": "high", "url": "/vi/abc/hq.jpg"}],
                                         "adaptiveFormats": [{"type": "video/mp4", "url": "/v"}, {"type": "audio/webm; codecs=\"opus\"", "bitrate": "130000", "url": "/videoplayback?id=1&local=true"},
                                                             {"type": "audio/mp4", "bitrate": "64000", "url": "/videoplayback?id=2"}]})
    if "/videoplayback" in u:
        return httpx.Response(206, content=b"ab")
    return httpx.Response(404)


tr = httpx.MockTransport(mock)
alt_client, alt_get = h.httpx.Client, h.httpx.get
h.httpx.Client = lambda **kw: alt_client(transport=tr, **kw)
h.httpx.get = lambda url, **kw: alt_client(transport=tr).get(url, **{k: v for k, v in kw.items() if k != "timeout"})
try:
    r = h._dc_stream_sync({"suche": "Sweet Dreams"})
    check(r["stream"] == "https://gut.example/videoplayback?id=1&local=true" and r.get("ueber") == "https://gut.example",
          f"alle Clients gesperrt -> Ton über Invidious-Spiegel, bester Opus-Ton ({r['stream']})")
    check(r["url"] == "https://www.youtube.com/watch?v=abcdefghijk" and r["bild"] == "https://gut.example/vi/abc/hq.jpg" and r["dauer"] == 179,
          "Titel-Adresse, Bild und Dauer vom Spiegel")
    check(not any(".onion" in u for u in spiegel), "nur https-Spiegel")
    spiegel.clear()
    h._dc_stream_sync({"url": "https://youtu.be/abcdefghijk", "titel": "Sweet Dreams"})
    check(spiegel and spiegel[0].startswith("https://gut.example/api/v1/videos/abcdefghijk"), f"YouTube-Link: Video-ID direkt, guter Spiegel zuerst ({spiegel[:1]})")
    h.httpx.Client = lambda **kw: alt_client(transport=httpx.MockTransport(lambda r: httpx.Response(503)), **kw)
    try:
        h._dc_stream_sync({"suche": "Sweet Dreams"})
        check(False, "alles gesperrt -> Fehler")
    except h._DcNichtAbspielbar as exc:
        check("Spiegel" in exc.grund and "DRM" in exc.grund, f"alles gesperrt -> klarer Grund: {exc.grund[:160]}")
finally:
    h.httpx.Client, h.httpx.get, h._dc_ytdlp_info, h._dc_ton_probe = alt_client, alt_get, alt_info, alt_probe

asyncio.run(main())
print("\n" + ("ALLES OK" if not fehler else f"{len(fehler)} FEHLER"))
sys.exit(1 if fehler else 0)
