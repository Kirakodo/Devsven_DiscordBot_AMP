"""Discord-Steuerung schnell (Sven 20.12.: „nur Play/Pause passiert sofort“, „manchmal kommen Befehle nach 5 Min an“).
Prüft ohne Netz:
- Befehle von devsven.de blockieren den Abgleich nicht (laufen nebenher, der Reihe nach),
- Ergebnisse, die während eines Abgleichs fertig werden, gehen nicht verloren,
- nächster Titel wird vorab aufgelöst; „Nächster Titel“ nimmt ihn sofort (kein zweites Auflösen),
- der ganze Ton der nächsten zwei Titel liegt vorher auf dem Server (Sven 22.12.), startet ohne Netz, wird aufgeräumt;
  Radio/Live wird nicht vorgeladen, Abbruch mitten im Laden setzt genau fort, halbe Dateien werden nie benutzt,
- Überspringen macht den alten Titel sofort still,
- Fehler „fehlt“ pausiert den Abgleich höchstens 60 s (früher 5 Min).
Aufruf: python tests/befehle_tempo_test.py
"""
import asyncio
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
QUELLE = ROOT / "server" / "botserver.py"
if not QUELLE.exists():
    QUELLE = ROOT / "server" / "hud" / "hud_server.py"
tmp = Path(tempfile.mkdtemp(prefix="hud-tempo-"))
shutil.copy2(QUELLE, tmp / "hud_server.py")
(tmp / "autoupdate.flag").write_text("0", encoding="ascii")
for k in [k for k in os.environ if k.startswith(("JARVIS_", "OPENJARVIS_"))]:
    os.environ.pop(k)
os.environ.update({"JARVIS_DATA_DIR": str(tmp / "data"), "JARVIS_DISCORD_OFF": "1", "JARVIS_DC_POT": "0", "HF_HUB_OFFLINE": "1"})
os.chdir(tmp)
sys.path.insert(0, str(tmp))
import hud_server as h  # noqa: E402

fehler = []


def check(ok, msg):
    print(("OK   " if ok else "FEHL ") + str(msg)[:300])
    if not ok:
        fehler.append(str(msg)[:300])


async def befehle():
    reihenfolge = []

    async def langsam(c):
        reihenfolge.append(("start", c["id"]))
        await asyncio.sleep(2.0 if c["id"] == "a" else 0.05)  # langsamer Befehl (Abspielen)
        reihenfolge.append(("ende", c["id"]))
        return {"ok": True, "meldung": c["id"]}
    h._dc_befehl = langsam
    h.DC_BEFEHL_WARTEN = 5.0
    gesendet = []
    runde = {"n": 0}

    async def fake_dsv(aktion, **kw):
        if aktion != "sync":
            return {"ok": True}
        gesendet.append([e.get("id") for e in kw.get("erledigt") or []])
        runde["n"] += 1
        if runde["n"] == 1:
            return {"ok": True, "befehle": [{"id": "a", "aktion": "steuern"}, {"id": "b", "aktion": "steuern"}]}
        await asyncio.sleep(2.5)  # langsamer Abgleich: Befehle werden währenddessen fertig
        return {"ok": True}
    h._dc_dsv = fake_dsv
    h._dc_sync["erledigt"].clear()
    await h._dc_pakete_kurz()  # Paket-Stand einmal vorab (5 Min. zwischengespeichert): kalt dauert er auf Windows-Runnern bis 11 s
    t0 = time.time()
    r = await h.dc_dsv_sync()
    check(time.time() - t0 < 1.5 and r.get("befehle") == 2, f"Abgleich wartet nicht auf die Befehle ({time.time() - t0:.2f} s)")
    await h.dc_dsv_sync()  # läuft 2,5 s, in der Zeit werden a und b fertig
    check(reihenfolge == [("start", "a"), ("ende", "a"), ("start", "b"), ("ende", "b")], f"Befehle der Reihe nach: {reihenfolge}")
    erl = [e.get("id") for e in h._dc_sync["erledigt"]]
    check(erl == ["a", "b"], f"Während des Abgleichs fertig gewordene Ergebnisse bleiben fürs nächste Mal: {erl}")
    await h.dc_dsv_sync()
    check(gesendet[-1] == ["a", "b"] and not h._dc_sync["erledigt"], f"… und gehen dann an devsven.de: {gesendet}")


class FakeVC:
    def __init__(self):
        self.spielt, self.stops, self.plays = True, 0, 0

    def is_connected(self):
        return True

    def is_playing(self):
        return self.spielt

    def is_paused(self):
        return False

    def stop(self):
        self.stops += 1
        self.spielt = False

    def play(self, src, after=None):
        self.plays += 1
        self.spielt = True


async def vorladen():
    vc = FakeVC()

    class G:
        voice_client = vc

    class Cl:
        def get_guild(self, gid):
            return G()
    h._dc_run["b1"] = {"client": Cl(), "status": "online"}
    aufrufe = []

    def stream(t):
        aufrufe.append(t.get("suche"))
        time.sleep(1.0)  # YouTube auflösen dauert
        return {"titel": t.get("suche"), "dauer": 100, "stream": "http://x/" + t.get("suche"), "url": ""}
    h._dc_stream_sync = stream
    gestartet = []

    async def start_source(p, vc_, info, start, versuch=0):
        gestartet.append(info["titel"])
    h._dc_start_source = start_source

    async def nichts(*a, **kw):
        return None
    h._dc_np_msg = nichts
    h._dc_say = nichts
    p = {"bid": "b1", "gid": 1, "queue": [{"suche": "eins"}, {"suche": "zwei"}, {"suche": "drei"}], "cur": None, "gen": 0, "vol": 60, "loop": "aus"}
    await h._dc_play_next(p)
    check(gestartet == ["eins"], f"erster Titel läuft: {gestartet}")
    await asyncio.sleep(1.5)  # Vorab-Holen von „zwei“ ist fertig
    check(aufrufe == ["eins", "zwei"], f"nächster Titel schon vorab aufgelöst: {aufrufe}")
    h._dc_bot = lambda bid: {"id": "b1", "name": "DJ"}
    h._dc_find_player = lambda bid, gid=0: p
    vc.spielt = True
    stops = vc.stops
    t0 = time.time()
    r = await h.dc_control("b1", "skip")
    dauer = time.time() - t0
    check(r.get("ok") and gestartet[-1] == "zwei" and dauer < 0.5, f"Nächster Titel sofort ({dauer:.3f} s): {r}")
    check(aufrufe.count("zwei") == 1, f"„zwei“ nicht doppelt aufgelöst: {aufrufe}")
    check(vc.stops > stops, "alter Titel beim Überspringen sofort still")
    # Überspringen, während das Vorab-Holen noch läuft: darauf warten statt doppelt holen
    p["queue"] = [{"suche": "vier"}]
    h._dc_vorladen(p)
    await h.dc_control("b1", "skip")
    check(aufrufe.count("vier") == 1 and gestartet[-1] == "vier", f"laufendes Vorab-Holen wird abgewartet, nicht doppelt: {aufrufe}")
    # Vorab-Holen schlägt fehl: beim Abspielen normal noch einmal holen
    def kaputt(t):
        aufrufe.append(t.get("suche"))
        if aufrufe.count(t.get("suche")) == 1:
            raise RuntimeError("weg")
        return stream(t)
    h._dc_stream_sync = kaputt
    p["queue"] = [{"suche": "fuenf"}]
    h._dc_vorladen(p)
    await asyncio.sleep(0.1)
    await h.dc_control("b1", "skip")
    check(gestartet[-1] == "fuenf", f"Vorab kaputt -> beim Abspielen neu geholt: {gestartet}")


async def ton_vorladen():
    """Echter Lader gegen einen kleinen Webserver mit Range (wie googlevideo)."""
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    ton = os.urandom(9_000_000)  # 3 Stücke zu 4 MB
    abrufe, st = [], {"abbruch": False, "kaputt": False}

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_GET(self):
            von, bis = self.headers["Range"].split("=")[1].split("-")
            von, bis = int(von), min(int(bis), len(ton) - 1)
            abrufe.append((self.path, von))
            if st["kaputt"] and von > 0:
                self.send_response(500)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            self.send_response(206)
            self.send_header("Content-Range", f"bytes {von}-{bis}/{len(ton)}")
            self.send_header("Content-Length", str(bis + 1 - von))
            self.end_headers()
            if st["abbruch"]:  # Verbindung reißt mitten im Stück ab
                st["abbruch"] = False
                self.wfile.write(ton[von:von + 1_000_000])
                self.close_connection = True
                return
            self.wfile.write(ton[von:bis + 1])
    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    basis = f"http://127.0.0.1:{srv.server_port}/"
    geholt = []

    def stream(t):
        geholt.append(t["suche"])
        return {"titel": t["suche"], "dauer": t.get("d", 200), "stream": basis + t["suche"], "url": "", "laden": True}
    h._dc_stream_sync = stream
    gestartet = []

    async def start_source(p, vc_, info, start, versuch=0):
        gestartet.append((info["titel"], h._dc_datei_da(info)))
    h._dc_start_source = start_source
    h.DC_VORAB_TAKT_S = 0.2
    p = {"bid": "b1", "gid": 1, "queue": [{"suche": x} for x in ("a", "b", "c", "d")], "cur": None, "gen": 0, "vol": 60, "loop": "aus"}
    h._dc_player[("b1", 1)] = p

    async def bis(bed, s=15.0):
        t0 = time.time()
        while not bed() and time.time() - t0 < s:
            await asyncio.sleep(0.05)
        return bed()

    def datei(t):
        f = t.get("_vorab_f")
        i = f.result() if f is not None and f.done() and not f.exception() else {}
        return i.get("datei") if h._dc_datei_da(i) else ""
    st["abbruch"] = True
    await h._dc_play_next(p)
    b, c, d = p["queue"]
    check(await bis(lambda: datei(b) and datei(c)), "Ton der nächsten zwei Titel liegt auf dem Server")
    check(datei(b) and Path(datei(b)).read_bytes() == ton, "Datei stimmt genau, auch nach Abbruch mitten im Laden")
    await asyncio.sleep(0.6)
    check(geholt == ["a", "b", "c"], f"höchstens zwei im Voraus, nichts doppelt: {geholt}")
    n = len(abrufe)
    t0 = time.time()
    await h._dc_play_next(p)
    check(gestartet[-1] == ("b", True) and time.time() - t0 < 0.2 and not any(x[0] == "/b" for x in abrufe[n:]),
          f"nächster Titel startet aus der Datei, ohne Netz ({time.time() - t0:.3f} s)")
    # Liste ändert sich ohne eigenen Aufruf (Playlist nachgeladen): die Wache lädt trotzdem vor
    neu = {"suche": "neu"}
    p["queue"].insert(0, neu)
    check(await bis(lambda: datei(neu)), "geänderte Liste: neuer nächster Titel wird von selbst vorgeladen")
    # Radio (ohne Dauer) nie als Datei, halbe Datei nie benutzen
    halt = threading.Event()
    check(h._dc_ton_laden({"titel": "Radio", "dauer": 0, "stream": basis + "r"}, halt) == "", "Radio wird nicht vorgeladen")
    st["kaputt"] = True
    check(await asyncio.to_thread(h._dc_ton_laden, {"titel": "halb", "dauer": 9, "stream": basis + "halb"}, halt) == "", "halbe Datei wird verworfen")
    st["kaputt"] = False
    # Titel wiederholen: gleiche Datei noch einmal
    p["loop"] = "titel"
    ng = geholt.count("b")
    await h._dc_play_next(p)
    check(gestartet[-1] == ("b", True) and geholt.count("b") == ng, "Titel wiederholen: gleiche Datei, nicht neu geladen")
    # Quelle: ffmpeg liest die Datei direkt, kein Lader
    import subprocess
    ff = h._ffmpeg() or shutil.which("ffmpeg")
    try:
        import discord
    except ImportError:
        discord = None
    if ff and discord:
        wav = tmp / "t.wav"
        subprocess.run([ff, "-loglevel", "error", "-f", "lavfi", "-i", "sine=d=3", str(wav)], check=True)
        src = h._dc_source(discord, {"datei": str(wav), "laden": True, "stream": basis + "x"}, 60)
        n = len(abrufe)
        t0 = time.time()
        ok = bool(src.read())
        check(ok and src.proc is None and len(abrufe) == n, f"Ton kommt aus der Datei ({time.time() - t0:.2f} s)")
        src.cleanup()
    else:
        print("--   ffmpeg/discord.py fehlt, Quelle nicht geprüft")
    # Aufräumen: nach dem Ende bleibt nichts liegen
    p["cur"], p["queue"], p["verlauf"] = None, [], []
    await asyncio.sleep(0.5)
    check(not p.get("_vorab_wache"), "Wache endet mit der Musik")
    for f in (h.DC_DIR / "vorab").iterdir():
        os.utime(f, (1, 1))
    h._dc_vorab_putzen()
    check(not list((h.DC_DIR / "vorab").iterdir()), "vorgeladene Dateien werden aufgeräumt")
    h._dc_player.clear()
    srv.shutdown()


async def backoff():
    from hud_server import DsvError
    calls = {"n": 0}

    async def kaputt():
        calls["n"] += 1
        raise DsvError("Schnittstelle discord_jarvis.php fehlt auf devsven.de (noch nicht hochgeladen?)")
    h.dc_dsv_sync = kaputt
    h._dsv_sys = lambda sid="": {"id": "x"}
    h._dc_extern = lambda: False
    h._dc_sync["naechst"] = 0.0
    h.DC_SYNC_TAKT_S = 0.05
    task = asyncio.ensure_future(h._dc_sync_loop())
    await asyncio.sleep(0.3)
    task.cancel()
    warte = h._dc_sync["naechst"] - time.time()
    check(calls["n"] == 1 and 0 < warte <= 61, f"„fehlt“ pausiert höchstens 60 s (noch {warte:.0f} s)")


async def main():
    h._db_init()
    await befehle()
    await vorladen()
    await ton_vorladen()
    await backoff()


asyncio.run(main())
print("\nALLES OK" if not fehler else f"\n{len(fehler)} FEHLER")
sys.exit(1 if fehler else 0)
