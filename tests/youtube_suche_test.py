"""YouTube-Suche der Musik-Bots (Sven 20.12.: Suche warf ~1 Min. lang „HTTP Error 403: Forbidden“ auf „API page“,
dann Spiegel-Fehler, erst danach spielte es). Prüft ohne Netz:
- Such-API 403 -> sofort Ergebnis-Seite (ytInitialData), kein Durchprobieren aller Player-Clients,
- Sperre wird gemerkt: nächste Suche fragt die API nicht erneut, yt-dlp-Aktualisierung wird angestoßen,
- danach wird nur noch das Video (watch?v=…) geholt,
- Seite + Spiegel gehen nicht -> klarer Grund, SoundCloud bleibt als Ersatz,
- yt-dlp schreibt keine eigenen ERROR-Zeilen mehr in die Konsole (eigener Logger).
Aufruf: python tests/youtube_suche_test.py
"""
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
QUELLE = ROOT / "server" / "botserver.py"
if not QUELLE.exists():
    QUELLE = ROOT / "server" / "hud" / "hud_server.py"
tmp = Path(tempfile.mkdtemp(prefix="hud-ytsuche-"))
shutil.copy2(QUELLE, tmp / "hud_server.py")
(tmp / "autoupdate.flag").write_text("0", encoding="ascii")
for k in [k for k in os.environ if k.startswith(("JARVIS_", "OPENJARVIS_"))]:
    os.environ.pop(k)
os.environ.update({"JARVIS_DATA_DIR": str(tmp / "data"), "JARVIS_DISCORD_OFF": "1", "JARVIS_DC_POT": "0", "HF_HUB_OFFLINE": "1"})
os.chdir(tmp)
sys.path.insert(0, str(tmp))
import hud_server as h  # noqa: E402
import httpx  # noqa: E402

if hasattr(h, "_db_init"):
    h._db_init()
fehler = []


def check(ok, msg):
    print(("OK   " if ok else "FEHL ") + str(msg)[:300])
    if not ok:
        fehler.append(str(msg)[:300])


SEITE = ("<html><script>var ytInitialData = " + json.dumps({"contents": {"x": [
    {"shelfRenderer": {"title": "egal"}},
    {"videoRenderer": {"videoId": "AbCdEfGhIj1", "title": {"runs": [{"text": "Nicht Vergessen - Pulsedriver Video Edit"}]},
                       "ownerText": {"runs": [{"text": "Christina"}]}, "lengthText": {"simpleText": "3:45"}}},
    {"videoRenderer": {"videoId": "ZZZZZZZZZZZ", "title": {"runs": [{"text": "zweiter"}]}}}]}})
    + ";</script></html>")
seite_code = {"v": 200}
seite_q = []


def _antwort(req: httpx.Request) -> httpx.Response:
    if req.url.host == "www.youtube.com" and req.url.path == "/results":
        seite_q.append(req.url.params.get("search_query"))
        return httpx.Response(seite_code["v"], text=SEITE if seite_code["v"] == 200 else "nein")
    return httpx.Response(503, text="<html>kaputt</html>")  # Spiegel: kein JSON (wie „Expecting value“)


_echt_client = httpx.Client


def _client(*a, **kw):
    kw.pop("transport", None)
    return _echt_client(*a, transport=httpx.MockTransport(_antwort), **kw)


h.httpx.Client = _client
h._dc_inv_instanzen = lambda: ["https://spiegel.example"]
frisch = []
_frisch_echt = h._dc_ytdlp_frisch
h._dc_ytdlp_frisch = lambda grund="Tag": frisch.append(grund) or False

aufrufe = []


def _info(src, flat=False, fehler_ueberspringen=False, clients=None, netz=None):
    aufrufe.append((src, clients))
    if src.startswith("ytsearch"):
        raise RuntimeError(f'ERROR: query "{src[10:]}" page 1: Unable to download API page: HTTP Error 403: Forbidden '
                           "(caused by <HTTPError 403: Forbidden>)")
    if src.startswith("scsearch"):
        return {"entries": [{"url": "https://sc.example/ton.mp3", "title": "SC-Version", "webpage_url": "https://soundcloud.com/x"}]}
    return {"url": "https://ton.example/a.webm", "title": "Nicht Vergessen", "webpage_url": src, "protocol": "https"}


h._dc_ytdlp_info = _info

# --- 1) Such-API 403 -> Ergebnis-Seite, dann nur das Video holen
out = h._dc_stream_sync({"suche": "Christina, Seaside Clubbers - Nicht Vergessen", "titel": "Nicht Vergessen"})
check(out.get("stream") == "https://ton.example/a.webm" and out.get("url") == "https://www.youtube.com/watch?v=AbCdEfGhIj1",
      f"API 403 -> Treffer aus der Ergebnis-Seite, Stream vom Video ({out})")
check(aufrufe == [("ytsearch1:Christina, Seaside Clubbers - Nicht Vergessen", None), ("https://www.youtube.com/watch?v=AbCdEfGhIj1", None)],
      f"Such-API einmal, dann gleich das Video (kein Durchprobieren aller Clients) ({aufrufe})")
check(seite_q == ["Christina, Seaside Clubbers - Nicht Vergessen"], f"Ergebnis-Seite gefragt ({seite_q})")
check(frisch == ["Suche 403"], f"yt-dlp-Aktualisierung angestoßen ({frisch})")
check(h._dc_yt_suche_gesperrt(), "Sperre der Such-API gemerkt")

# --- 2) nächster Titel: Such-API wird 30 Min. übersprungen
aufrufe.clear()
out = h._dc_stream_sync({"suche": "noch ein Lied"})
check(aufrufe == [("https://www.youtube.com/watch?v=AbCdEfGhIj1", None)], f"gesperrte Such-API wird übersprungen ({aufrufe})")

# --- 3) Treffer aus der Seite: Dauer/Titel gelesen
tr = h._dc_yt_finden("x")
check(tr and tr["id"] == "AbCdEfGhIj1" and tr["dauer"] == 225 and "Pulsedriver" in tr["titel"] and tr["kanal"] == "Christina",
      f"Ergebnis-Seite richtig gelesen ({tr})")

# --- 4) Sperre abgelaufen + API frei -> wie früher direkt über yt-dlp
h._dc_yt["suche_sperre_t"] = 0.0
aufrufe.clear()
seite_q.clear()
_alt = h._dc_ytdlp_info
h._dc_ytdlp_info = lambda src, **kw: aufrufe.append((src, None)) or {"url": "https://ton.example/b.webm", "title": "frei", "webpage_url": "https://www.youtube.com/watch?v=Api00000001"}
out = h._dc_stream_sync({"suche": "frei"})
check(out.get("stream") == "https://ton.example/b.webm" and aufrufe == [("ytsearch1:frei", None)] and not seite_q,
      f"API frei -> eine Abfrage, keine Seite ({aufrufe}, {seite_q})")
h._dc_ytdlp_info = _alt

# --- 5) Seite und Spiegel gesperrt -> klarer Grund, SoundCloud übernimmt
seite_code["v"] = 429
try:
    h._dc_yt_finden("gar nichts")
    check(False, "ohne jeden Weg muss die Suche einen Fehler werfen")
except RuntimeError as exc:
    check("gesperrt" in str(exc), f"klarer Grund ({exc})")
heim = []
h._dc_heim = lambda q, t: heim.append(q) or None
out = h._dc_stream_sync({"suche": "gar nichts", "titel": "gar nichts"})
check(out.get("stream") == "https://sc.example/ton.mp3", f"SoundCloud als Ersatz ({out.get('stream')})")
seite_code["v"] = 200

# --- 5b) funktionierender YouTube-Weg gilt auch nach Neustart (kein „Requested format“-Umweg beim ersten Titel)
h._dc_yt_weg_merken(("tv", "web_safari"), "0.0.0.0")
h._dc_yt.update(client=None, netz=None, weg_geladen=False)
h._dc_yt_weg_laden()
check(h._dc_yt.get("client") == ("tv", "web_safari") and h._dc_yt.get("netz") == "0.0.0.0", f"gemerkter Weg nach Neustart ({h._dc_yt.get('client')})")
h._dc_yt.update(client=None, netz=None)

# --- 6) Ton-Suche wiederholt einen Such-API-Fehler nicht mit allen Clients
aufrufe.clear()
check(h._dc_yt_ton_suchen("ytsearch1:x", {}) is None and len(aufrufe) == 1, f"Such-API-Fehler -> sofort aufhören ({len(aufrufe)} Versuche)")

# --- 7) yt-dlp-Fehler landen nicht mehr roh in der Konsole
src = QUELLE.read_text(encoding="utf-8")
check('"logger": _DcYtLog()' in src, "yt-dlp bekommt eigenen Logger (keine roten ERROR-Zeilen je Versuch)")

# --- 8) yt-dlp aktuell halten: höchstens 1x am Tag (bei 403 nach 6 h), neue Version wird ohne Neustart geladen
import types  # noqa: E402
versionen, pip = ["2026.11.01", "2026.12.12"], []
h._fx_ytdlp = lambda: types.SimpleNamespace(version=types.SimpleNamespace(__version__=versionen[0] if not pip else versionen[1]))
h._pip_install = lambda *a, **kw: pip.append(a) or ""
sys.modules["yt_dlp.test_alt"] = types.ModuleType("yt_dlp.test_alt")
h._kv_set("dc_ytdlp_t", 0)
check(_frisch_echt("Tag") is True and pip and "yt-dlp" in pip[0] and "bgutil-ytdlp-pot-provider" not in pip[0] and "yt_dlp.test_alt" not in sys.modules,
      f"Aktualisierung installiert + lädt neu ({pip})")
check(_frisch_echt("Tag") is False and len(pip) == 1, "zweites Mal am selben Tag: nichts")
h._kv_set("dc_ytdlp_t", h.time.time() - 7 * 3600)
check(_frisch_echt("Suche 403") is True or len(pip) == 2, f"bei 403 nach 6 h wieder nachsehen ({len(pip)})")

h.httpx.Client = _echt_client
print("\n" + ("ALLES OK" if not fehler else f"{len(fehler)} FEHLER"))
sys.exit(1 if fehler else 0)
