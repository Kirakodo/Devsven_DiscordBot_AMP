# Devsven Botserver (Kirakodo/Devsven_DiscordBot_AMP)
# =====================================================================================================================
# Die Discord-Bots aus Jarvis als eigener Dienst (eigene AMP-Instanz). Die Bots laufen weiter, auch wenn Jarvis aus ist.
# Jarvis und devsven.de steuern sie wie bisher:
#   - Jarvis: Fenster „Discord-Bots“, Sprache und Werkzeuge discord_* leiten an diesen Server weiter (/j/discord…, /api/werkzeug).
#   - devsven.de: Inhalte → Discord-Bots. Der Abgleich (discord_jarvis.php) läuft von hier aus, mit demselben Schlüssel wie bisher.
# Der Discord-Teil ist 1:1 aus Jarvis übernommen (server/hud/hud_server.py, Abschnitte „Discord-…“), damit die Bots genau so
# bleiben, wie sie sind. Neu holen: python tools/aus_jarvis_holen.py <Pfad zu hud_server.py>.
# Diese Datei wird gebaut aus server/teile/vorspann.py + Jarvis-Teil + server/teile/nachspann.py. Nicht direkt ändern,
# sondern die Teile ändern und neu bauen.
# =====================================================================================================================
from __future__ import annotations

import asyncio
import base64
import builtins as _builtins
import contextvars
import datetime as _dt
import difflib as _difflib
import functools
import hmac
import html as _html
import io
import json as _json
import os
import random as _random
import re as _re
import secrets as _secrets
import shutil as _shutil
import sqlite3
import subprocess as _subprocess
import sys as _sys
import threading
import time
import warnings
from pathlib import Path
from urllib.parse import parse_qs, quote as _quote, urlparse

# start.sh startet mit „python -I“, dann sucht Python nicht im eigenen Ordner. Hinten anhängen, damit alle Dateien neben dieser gefunden werden.
_sys.path.append(str(Path(__file__).resolve().parent))

import httpx
from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse, Response

try:
    from zoneinfo import ZoneInfo as _ZoneInfo
except Exception:  # pragma: no cover
    _ZoneInfo = None

warnings.filterwarnings("ignore", category=DeprecationWarning)   # FastAPI on_event (wie in Jarvis)
HERE = Path(__file__).resolve().parent
APP_DIR = HERE.parent                                   # Repo-Stand (discordbots/app)
DATA_DIR = Path(os.environ.get("DCB_DATA_DIR", HERE / "data"))
ASSETS = APP_DIR / "assets"
SECRETS_FILE = DATA_DIR / "secrets.json"
DB_FILE = DATA_DIR / "botserver.db"
EVENT_LOG = ""
IS_PC = False            # Jarvis-Begriff: hier ist immer „Server“
PREFS_UPSTREAM = ""
BOT_VERSION = (APP_DIR / "VERSION").read_text(encoding="utf-8").strip()[:12] if (APP_DIR / "VERSION").exists() else "dev"


def _env(name: str, default: str) -> str:
    v = os.environ.get(name, "")
    return default if not v or v.startswith("{{") else v


TIMEZONE = _env("DCB_TIMEZONE", "Europe/Berlin")
USER_TITLE = _env("DCB_USER_TITLE", "Sir")

app = FastAPI(title="Devsven Botserver", docs_url=None, redoc_url=None, openapi_url=None)


# ---------------- Ausgabe in der AMP-Konsole ----------------
# Der Discord-Teil kommt unverändert aus Jarvis. Dort gehen event() (Ereignisliste) und print() (Log) an zwei Orte, hier landen beide in der Konsole.
# Deshalb wird die Ausgabe hier zentral geordnet: eine Meldung statt zwei, kurz, ohne Discords Platzhalter für unsichtbare Kanäle.
_KON_DOPPELT = _re.compile(r"^Discord: .+ (?:kommt nicht in den 24/7-Kanal|hat jetzt „Verbinden“ im Kanal) ")
_KON_247 = _re.compile(r"^\[Discord\] 24/7-Kanal (.+?) › (.*?): (.*?)( \(Versuch \d+, nächster in \d+ min\))?$", _re.S)
_KON_RECHT = _re.compile(r"^Dem Bot fehlt im Sprachkanal „.*?“ das Recht „(.+?)“\.", _re.S)
_KON_HIDDEN = "___hidden___"   # so nennt Discord einen Kanal, den der Bot nicht sehen darf


def _konsole_text(t: str) -> str:
    m = _KON_247.match(t)
    if m:
        bot, kanal, grund, versuch = m[1], m[2], m[3], m[4] or ""
        wo = "seinen 24/7-Kanal" if kanal == _KON_HIDDEN else f"den 24/7-Kanal „{kanal}“"
        r = _KON_RECHT.match(grund)
        if r:
            grund = f"Recht „{r[1]}“ fehlt. In Discord der Bot-Rolle in diesem Kanal „Kanal ansehen“, „Verbinden“ und „Sprechen“ erlauben."
        t = f"[Discord] {bot} kommt nicht in {wo}: {grund}{versuch}"
    return t.replace(f"„{_KON_HIDDEN}“", "(für den Bot unsichtbar)").replace(_KON_HIDDEN, "(für den Bot unsichtbar)")


def print(*a, **k) -> None:  # noqa: A001 - gilt nur in dieser Datei
    _builtins.print(*(_konsole_text(x) if isinstance(x, str) else x for x in a), **k)


def event(msg: str) -> None:
    if _KON_DOPPELT.match(msg):   # steht schon als [Discord]-Zeile da
        return
    print(f"[Discord] {msg[9:]}" if msg.startswith("Discord: ") else f"[Bots] {msg}", flush=True)


def _tz(name: str = ""):
    if _ZoneInfo:
        for n in (name, TIMEZONE, "UTC"):
            if not n:
                continue
            try:
                return _ZoneInfo(n)
            except Exception:
                continue
    return _dt.timezone.utc


# ---------------- Speicher (wie in Jarvis: secrets.json + kv in SQLite) ----------------
_db_lock = threading.Lock()


def _db():
    DB_FILE.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(DB_FILE, timeout=10, check_same_thread=False)
    con.row_factory = sqlite3.Row
    return con


def _db_init() -> None:
    with _db_lock, _db() as con:
        con.execute("CREATE TABLE IF NOT EXISTS kv (k TEXT PRIMARY KEY, v TEXT)")


_db_init()


# ---------------- Werkzeuge (gleiche Form wie in Jarvis; Jarvis ruft sie über /api/werkzeug auf) ----------------
TOOLS: dict[str, dict] = {}
_CLIENT_KEYS: tuple = ()


def _tool(name: str, desc: str, params: dict | None = None, risk: str = "normal", where: str = "server", group: str = "Jarvis"):
    def deco(fn):
        TOOLS[name] = {"name": name, "desc": desc, "params": params or {}, "risk": risk, "where": where, "fn": fn, "group": group}
        return fn
    return deco


async def tool_run(name: str, args, ctx: dict, confirmed: bool = False) -> dict:
    t = TOOLS.get(str(name))
    if not t:
        return {"fehler": f"Unbekanntes Werkzeug „{name}“."}
    try:
        return await t["fn"](args if isinstance(args, dict) else {}, ctx or {})
    except Exception as exc:  # noqa: BLE001
        return {"fehler": str(exc)[:300]}


def _ask_tool(dev: str, name: str, args: dict, ctx: dict, meldung: str = "") -> dict:
    return {"handled": True, "say": "Das bestätigst du bitte in Jarvis.", "display": "Das bestätigst du bitte in Jarvis."}


def _person_of(dev: str) -> str:
    return ""


def _dc_extern() -> bool:   # in Jarvis: laufen die Bots auf dem Botserver? Hier ist der Botserver selbst.
    return False


def _listen_active(dev: str) -> bool:
    return False


async def phase2_intent(text: str, dev: str):  # Sprache macht Jarvis selbst, hier nur der Anfang der Kette
    return None


TOOL_BEREICHE: list = []   # Werkzeug-Bereiche (in Jarvis für die KI, hier nur damit der übernommene Code läuft)
_TB_NAME: dict = {}


def alarm_raise(key: str, level: str, source: str, text: str) -> None:  # Alarme der App-Überwachung kommen von Jarvis (/api/alarm)
    return None


def alarm_clear(key: str) -> None:
    return None


# ---------------- devsven.de (Zugang aus Jarvis übernommen: secrets "systems", Art devsven) ----------------
def _sys_list(s: dict | None = None) -> list[dict]:
    raw = (s if s is not None else _secrets_load()).get("systems") or []
    return [x for x in raw if isinstance(x, dict) and x.get("id") and x.get("type") and str(x.get("url") or "").strip()][:20]


def _dsv_sys(sid: str = "") -> dict | None:
    for x in _sys_list():
        if x["type"] == "devsven" and (not sid or x["id"] == sid):
            return x
    return None


def _sys_client(x: dict, timeout: float = 15.0) -> httpx.AsyncClient:
    return httpx.AsyncClient(timeout=timeout, follow_redirects=True, verify=not x.get("insecure"),
                             headers={"User-Agent": "DiscordBotServer/1.0"})


# ---------------- Brücke zu Jarvis ----------------
# Was nur Jarvis kann (voller Jarvis mit Werkzeugen, Push an Svens Handy, Gedächtnis), geht über die Brücke
# /j/discord/bruecke. Ist Jarvis aus, laufen die Bots trotzdem: Antworten kommen dann von der eigenen KI (aus Jarvis
# übernommen), Push und Gelerntes warten in einer Warteschlange und gehen an Jarvis, sobald er wieder da ist.
_jv: dict = {"online": False, "t": 0.0, "fehler": "", "url": ""}
JV_QUEUE_MAX = 300


def _jv_conf() -> dict:
    j = _secrets_load().get("jarvis") or {}
    url = _env("DCB_JARVIS_URL", "") or j.get("url") or ""
    return {"url": url.rstrip("/"), "key": _bot_key(), "insecure": j.get("insecure", True)}


async def _jv_call(art: str, timeout: float = 30.0, **kw) -> dict | None:
    c = _jv_conf()
    if not c["url"]:
        return None
    try:
        async with httpx.AsyncClient(timeout=timeout, verify=not c["insecure"], follow_redirects=True) as hc:
            r = await hc.post(c["url"] + "/j/discord/bruecke", json={"art": art, **kw},
                              headers={"X-Bot-Key": c["key"], "User-Agent": "DiscordBotServer/1.0"})
        if r.status_code != 200:
            _jv.update(online=False, fehler=f"HTTP {r.status_code}", t=time.time())
            return None
        _jv.update(online=True, fehler="", t=time.time())
        j = r.json()
        return j if isinstance(j, dict) else None
    except Exception as exc:  # noqa: BLE001
        _jv.update(online=False, fehler=str(exc)[:200] or type(exc).__name__, t=time.time())
        return None


def _jv_queue(art: str, **kw) -> None:
    q = (_kv_get("jarvis_warteschlange", []) or [])[-(JV_QUEUE_MAX - 1):]
    q.append({"art": art, "t": time.time(), **kw})
    _kv_set("jarvis_warteschlange", q)
    _jv_kick()


def _jv_kick() -> None:
    try:
        asyncio.get_running_loop().create_task(_jv_flush())
    except RuntimeError:
        pass


_jv_flush_lock = asyncio.Lock()


async def _jv_flush() -> None:
    if _jv_flush_lock.locked():
        return
    async with _jv_flush_lock:
        q = _kv_get("jarvis_warteschlange", []) or []
        if not q:
            return
        r = await _jv_call("paket", eintraege=q[:50])
        if r and r.get("ok"):
            rest = (_kv_get("jarvis_warteschlange", []) or [])[len(q[:50]):]
            _kv_set("jarvis_warteschlange", rest)


def push_app(text: str, title: str = "Jarvis", kind: str = "info", **kw) -> None:
    _jv_queue("push", text=str(text)[:500], title=str(title)[:120], kind=kind)


def fact_add(text: str, kind: str = "fakt", source: str = "", ref: str = "", status: str = "ok", **kw) -> None:
    _jv_queue("fakt", text=str(text)[:1000], kind=kind, source=source, ref=ref, status=status, unique_ref=bool(kw.get("unique_ref")))


async def _ha_assist_run(text: str, hist: list[dict], dev: str = "discord", ua: str = "Discord", wer: str = "") -> dict:
    """Voller Jarvis (mit Werkzeugen) für gekoppelte Besitzer. wer = Discord-ID: Rückfragen gelten nur für diese Person. Jarvis aus: Antwort von der eigenen KI, ohne Werkzeuge."""
    r = await _jv_call("assist", timeout=180.0, text=text, hist=hist[-14:], dev=dev, ua=ua, wer=wer)
    if r and r.get("ok"):
        return r.get("antwort") or {"text": "Erledigt."}
    msgs = [{"role": "system", "content": "Du bist Jarvis, der persönliche KI-Assistent. Gerade bist du nur über den Discord-Bot "
                                          "erreichbar (Jarvis selbst ist aus): du kannst nichts ausführen und siehst keine privaten Daten. "
                                          "Antworte knapp, in der Sprache der Frage."}] + [
        {"role": m.get("role", "user"), "content": str(m.get("content", ""))} for m in hist[-10:]]
    a = await _ki_eigen(msgs, 700, 0.6)
    txt = (a or {}).get("text") or "Jarvis ist gerade nicht erreichbar und keine KI antwortet."
    return {"text": txt + "\n\n-# Jarvis ist gerade aus: Antwort ohne Werkzeuge.", "via": "botserver"}


async def ai_chat(messages: list, max_tokens: int = 300, temperature: float = 0.8, external: bool = True,
                  timeout: float = 45.0, json_mode: bool = False) -> dict:
    """KI-Antwort: zuerst über Jarvis (Svens KI-Reihenfolge, auch lokale Modelle), ist Jarvis aus, eigene KI-Zugänge."""
    r = await _jv_call("ki", timeout=timeout + 15, messages=messages, max_tokens=max_tokens, temperature=temperature)
    if r and r.get("ok") and (r.get("antwort") or {}).get("text"):
        return r["antwort"]
    return await _ki_eigen(messages, max_tokens, temperature, timeout)


# Anbieter, die der Botserver auch ohne Jarvis kennt: Schlüssel von devsven.de › System › Zugänge reicht. Standard = günstigstes Modell
KI_EIGEN_ANBIETER = {
    "openrouter": ("OpenRouter", "https://openrouter.ai/api/v1", "openrouter/free"),
    "apinex": ("APInex", "https://api.apinex.bond/v1", "free/gpt-6-luna"),
    "ionos": ("IONOS", "https://openai.inference.de-txl.ionos.com/v1", "mistralai/Mistral-Small-24B-Instruct"),
}
KI_NAMEN = {"anthropic": "Claude", "gemini": "Gemini", "openai": "ChatGPT", "custom": "Eigene Adresse", **{p: x[0] for p, x in KI_EIGEN_ANBIETER.items()}}


def _ki_confs() -> list[dict]:
    s, out = _secrets_load(), []
    eigen = s.get("ki_eigen") or {}   # eigene Schlüssel des Botservers (devsven.de › System › Zugänge) gehen vor denen von Jarvis
    for c in s.get("ki") or []:
        if isinstance(c, dict) and eigen.get(c.get("provider")):
            c = {**c, "key": eigen[c["provider"]]}
        if isinstance(c, dict) and c.get("url") and c.get("model") and (c.get("key") or c.get("provider") in ("ollama", "custom")):
            out.append(c)
    for p, (_n, url, modell) in KI_EIGEN_ANBIETER.items():   # nur mit eigenem Schlüssel und wenn Jarvis den Anbieter nicht schon schickt
        if eigen.get(p) and not any(c.get("provider") == p for c in out):
            out.append({"provider": p, "url": url, "key": eigen[p], "model": modell})
    k = _env("DCB_KI_KEY", "")
    if k and _env("DCB_KI_URL", ""):
        out.insert(0, {"provider": _env("DCB_KI_ANBIETER", "custom"), "url": _env("DCB_KI_URL", "").rstrip("/"), "key": k,
                       "model": _env("DCB_KI_MODELL", "")})
    return out


async def _ki_eigen(messages: list, max_tokens: int = 300, temperature: float = 0.8, timeout: float = 45.0) -> dict:
    aus = False
    for conf in kis_reihe(_ki_confs(), _KIS.get()):   # Svens Haupt- und Ausfall-KIs zuerst (nachspann.py)
        if conf.get("provider") != "ollama" and not kis_an(_KIS.get()):   # Schalter auf devsven.de, System › KI (nachspann.py)
            aus = True
            continue
        url = conf["url"].rstrip("/")
        if conf.get("provider") == "ollama" and not url.endswith("/v1"):
            url = _re.sub(r"/api$", "", url) + "/v1"
        body = {"model": conf["model"], "messages": messages, "max_tokens": max_tokens, "temperature": temperature}
        try:
            async with httpx.AsyncClient(timeout=timeout) as c:
                r = await c.post(url + "/chat/completions", json=body, headers=_ai_headers({**conf, "key": conf.get("key") or "x"}))
            if r.status_code == 200:
                txt = r.json()["choices"][0]["message"]["content"] or ""
                if isinstance(txt, list):
                    txt = "".join(p.get("text", "") for p in txt if isinstance(p, dict))
                txt = _strip_think(txt)
                if txt:
                    return {"text": txt, "source": "extern", "provider": conf.get("provider"), "model": conf["model"]}
            print(f"[KI] {conf.get('provider')} ({conf['model']}): HTTP {r.status_code} {r.text[:200]}", flush=True)
        except Exception as exc:  # noqa: BLE001
            print(f"[KI] {conf.get('provider')} nicht erreichbar: {exc!r}", flush=True)
    return {"text": "", "source": "", "error": KIS_AUS if aus else "keine KI erreichbar"}


# ---------------- Schlüssel für Jarvis (AMP-Feld, sonst einmal erzeugt) ----------------
def _bot_key() -> str:
    k = _env("DCB_KEY", "").strip()
    if len(k) >= 16:
        return k
    f = DATA_DIR / "schluessel.txt"
    try:
        k = f.read_text(encoding="utf-8").strip()
    except OSError:
        k = ""
    if len(k) < 16:
        k = "dcb_" + _secrets.token_urlsafe(24)
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(k, encoding="utf-8")
        try:
            os.chmod(f, 0o600)
        except OSError:
            pass
    return k


# =====================================================================================================================
# Aus Jarvis übernommene Hilfsfunktionen (unverändert)
# =====================================================================================================================
# >>> JARVIS-HILFSFUNKTIONEN >>>
def _secrets_load() -> dict:
    try:
        d = _json.loads(SECRETS_FILE.read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def _secrets_save(d: dict) -> None:
    SECRETS_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = SECRETS_FILE.with_suffix(".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(_json.dumps(d, ensure_ascii=False, indent=1))
    tmp.replace(SECRETS_FILE)
    try:
        os.chmod(SECRETS_FILE, 0o600)
    except OSError:
        pass


def _q(sql: str, args=(), one=False):
    with _db_lock, _db() as con:
        cur = con.execute(sql, args)
        rows = cur.fetchall()
        if sql.lstrip().upper().startswith("INSERT"):
            return cur.lastrowid
    rows = [dict(r) for r in rows]
    return (rows[0] if rows else None) if one else rows


def _kv_get(k: str, default=None):
    r = _q("SELECT v FROM kv WHERE k=?", (k,), one=True)
    if not r:
        return default
    try:
        return _json.loads(r["v"])
    except Exception:
        return default


def _kv_set(k: str, v) -> None:
    _q("INSERT INTO kv(k, v) VALUES(?, ?) ON CONFLICT(k) DO UPDATE SET v=excluded.v", (k, _json.dumps(v, ensure_ascii=False)))


def _norm_de(s: str) -> str:
    return s.lower().replace("ä", "ae").replace("ö", "oe").replace("ü", "ue").replace("ß", "ss").replace("_", " ").replace(".", " ")


def _pc_norm(s: str) -> str:
    return " ".join(_re.findall(r"[a-z0-9]+", _norm_de(str(s or "")).lower()))


def _pc_best(q: str, names: list[tuple[str, object]]) -> object | None:
    qn = _pc_norm(q)
    if not qn:
        return None
    best, score = None, 0.0
    for n, obj in names:
        nn = _pc_norm(n)
        if not nn:
            continue
        if nn == qn:
            sc = 1.0
        elif qn in nn.split() or nn.startswith(qn):
            sc = 0.9 - min(0.3, (len(nn) - len(qn)) / 100)
        elif qn in nn:
            sc = 0.75
        else:
            sc = _difflib.SequenceMatcher(None, qn, nn).ratio() * 0.8
        if sc > score:
            best, score = obj, sc
    return best if score >= 0.6 else None


def _sys_http_url(u: str) -> str:
    return u if _re.match(r"^https?://", u, _re.I) else "https://" + u


DSV_PATH = "/_scripts/php/interface/apps_jarvis.php"


class DsvError(Exception):
    pass


async def _dsv_call(x: dict, aktion: str, timeout: float = 150.0, **kw) -> dict:
    url = _sys_http_url(x["url"]).rstrip("/")
    if not url.endswith(".php"):
        url += DSV_PATH
    async with _sys_client(x, timeout=timeout) as c:
        r = await c.post(url, json={"aktion": aktion, **kw}, headers={"X-Jarvis-Token": x.get("password", ""), "Accept": "application/json"})
    if r.status_code == 403:
        raise DsvError("Schlüssel abgelehnt (devsven: Interface → Apps → Jarvis-Verbindung)")
    if r.status_code == 404 and "json" not in r.headers.get("content-type", ""):
        raise DsvError("Schnittstelle apps_jarvis.php fehlt auf devsven.de (noch nicht hochgeladen?)")
    try:
        j = r.json()
    except Exception:
        raise DsvError(f"HTTP {r.status_code}, keine JSON-Antwort")
    if not isinstance(j, dict):
        raise DsvError("unerwartete Antwort")
    if not j.get("ok"):
        raise DsvError(str(j.get("fehler") or f"HTTP {r.status_code}")[:200])
    return j


def _ffmpeg() -> str:
    p = _shutil.which("ffmpeg")
    if p:
        return p
    try:
        import imageio_ffmpeg  # type: ignore
        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:  # noqa: BLE001
        return ""


def _esp_uv() -> str:
    """uv des Jarvis-Servers (tools/bin/uv neben openjarvis/.venv) oder aus dem PATH."""
    exe = Path(_sys.executable)  # nicht auflösen: venv-python zeigt per Link auf den uv-Interpreter
    for p in [*(par / "tools" / "bin" / ("uv.exe" if os.name == "nt" else "uv") for par in list(exe.parents)[:5]),
              Path(_shutil.which("uv") or "/nonexistent")]:
        if p.is_file():
            return str(p)
    return ""


def _pip_install(*pkgs: str, upgrade: bool = False, timeout: int = 300) -> str:
    """Pakete ins laufende Python installieren. Das Server-venv (uv) hat kein pip: dann uv, sonst ensurepip + pip.
    Gibt "" zurück, wenn es geklappt hat, sonst den Fehlertext."""
    import importlib  # noqa: PLC0415
    flags = 0x08000000 if os.name == "nt" else 0
    up = ["--upgrade"] if upgrade else []
    tries, errs = [], []
    uv = _esp_uv()
    if uv:
        tries.append([uv, "pip", "install", "--python", _sys.executable, "--quiet", *up, *pkgs])
    tries.append([_sys.executable, "-m", "pip", "install", "--quiet", *up, *pkgs])
    for cmd in tries:
        try:
            r = _subprocess.run(cmd, capture_output=True, timeout=timeout, creationflags=flags)
        except (OSError, _subprocess.TimeoutExpired) as exc:
            errs.append(str(exc)[-200:])
            continue
        err = r.stderr.decode("utf-8", "replace")
        if r.returncode != 0 and "No module named pip" in err:  # venv ohne pip: pip nachrüsten, dann nochmal
            _subprocess.run([_sys.executable, "-m", "ensurepip", "--upgrade"], capture_output=True, timeout=180, creationflags=flags)
            r = _subprocess.run(cmd, capture_output=True, timeout=timeout, creationflags=flags)
            err = r.stderr.decode("utf-8", "replace")
        if r.returncode == 0:
            importlib.invalidate_caches()
            return ""
        errs.append(err.strip()[-200:])
    return errs[-1] if errs else "unbekannter Fehler"


def _fx_ytdlp():
    try:
        import yt_dlp  # noqa: PLC0415
        return yt_dlp
    except ImportError:
        pass
    err = _pip_install("yt-dlp", upgrade=True, timeout=180)
    if err:
        raise RuntimeError("yt-dlp ließ sich nicht installieren: " + err)
    import yt_dlp  # noqa: PLC0415
    return yt_dlp


def _strip_think(t: str) -> str:
    return _re.sub(r"<think>[\s\S]*?(</think>|$)", "", t or "").strip()


def _ai_headers(conf: dict) -> dict:
    h = {"Authorization": f"Bearer {conf['key']}", "Content-Type": "application/json"}
    if conf["provider"] == "anthropic":
        h.update({"x-api-key": conf["key"], "anthropic-version": "2023-06-01"})
    if conf["provider"] == "openrouter":
        h.update({"X-Title": "Jarvis HUD"})
    return h


SPOTIFY_TOKEN = "https://accounts.spotify.com/api/token"


SPOTIFY_API = "https://api.spotify.com/v1"


_sptok: dict = {}


def _sp_ready() -> bool:
    s = _secrets_load()
    return bool(s.get("spotify_client_id") and s.get("spotify_refresh_token"))


async def _sp_token() -> str:
    if _sptok.get("token") and _sptok.get("exp", 0) > time.time():
        return _sptok["token"]
    s = _secrets_load()
    if not s.get("spotify_refresh_token"):
        raise RuntimeError("Spotify ist nicht verbunden. Einstellungen → Zugangsdaten → Spotify")
    async with httpx.AsyncClient(timeout=20.0) as c:
        r = await c.post(SPOTIFY_TOKEN, data={"grant_type": "refresh_token", "refresh_token": s["spotify_refresh_token"],
                                              "client_id": s.get("spotify_client_id", "").strip()})
    j = r.json() if r.content else {}
    if r.status_code != 200:
        raise RuntimeError("Spotify-Anmeldung abgelaufen, bitte neu verbinden" if j.get("error") == "invalid_grant"
                           else f"Spotify: {j.get('error_description') or j.get('error') or r.status_code}")
    if j.get("refresh_token") and j["refresh_token"] != s["spotify_refresh_token"]:
        s["spotify_refresh_token"] = j["refresh_token"]  # Spotify tauscht den Schlüssel manchmal aus
        _secrets_save(s)
    _sptok.update(token=j["access_token"], exp=time.time() + int(j.get("expires_in", 3600)) - 60)
    return _sptok["token"]


class SpotifyError(RuntimeError):
    def __init__(self, msg: str, reason: str = "", status: int = 0):
        super().__init__(msg)
        self.reason, self.status = reason, status


_SP_REASONS = {"PREMIUM_REQUIRED": "Abspielen über Jarvis geht nur mit Spotify Premium.",
               "NO_ACTIVE_DEVICE": "Gerade ist kein Spotify-Gerät aktiv.",
               "UNKNOWN": "Spotify hat den Befehl abgelehnt."}


async def _sp(method: str, path: str, params: dict | None = None, body: dict | None = None):
    for attempt in (0, 1):
        tok = await _sp_token()
        async with httpx.AsyncClient(timeout=20.0) as c:
            r = await c.request(method, SPOTIFY_API + path, params=params, json=body, headers={"Authorization": f"Bearer {tok}"})
        if r.status_code == 401 and attempt == 0:
            _sptok.clear()
            continue
        if r.status_code == 429 and attempt == 0:
            await asyncio.sleep(min(5.0, float(r.headers.get("Retry-After", "2") or 2)))
            continue
        break
    if r.status_code in (200, 201, 202, 204):
        try:
            return r.json() if r.content else {}
        except ValueError:
            return {}
    try:
        err = (r.json() or {}).get("error") or {}
    except ValueError:
        err = {}
    reason = str(err.get("reason") or "") if isinstance(err, dict) else ""
    msg = err.get("message") if isinstance(err, dict) else str(err)
    if r.status_code == 404 and not reason and "device" in str(msg).lower():
        reason = "NO_ACTIVE_DEVICE"
    raise SpotifyError(_SP_REASONS.get(reason) or f"Spotify: {msg or r.status_code}", reason, r.status_code)


def _sp_artists(it: dict) -> str:
    return ", ".join(a.get("name", "") for a in (it.get("artists") or [])[:2] if a.get("name"))


_SP_KIND = _re.compile(r"^(?:die\s+|das\s+|den\s+|meine?n?\s+)?(playlist|wiedergabeliste|album|künstler|kuenstler|interpret|band|podcast)\s+", _re.I)


_SP_LIKED = _re.compile(r"^(?:meine\s+)?(lieblings(?:songs|lieder|musik)|gespeicherten?\s+(?:songs|lieder)|likes|geliketen?\s+songs)$", _re.I)


_SP_BY = _re.compile(r"^(?:musik|lieder|songs|etwas|was)\s+(?:von|vom)\s+(.+)$", _re.I)
# <<< JARVIS-HILFSFUNKTIONEN <<<


# >>> JARVIS-DISCORD (aus Jarvis_AMP server/hud/hud_server.py) >>>
# ============================================================================
# Discord-Bots (Sven, 17.12.2026): mehrere eigene Discord-Bots direkt in Jarvis (statt fremdem Bot wie
# Red-DiscordBot). Jeder Bot hat eigenen Token, Namen, Persönlichkeit und Aufgabe (Musik, Fragen oder beides).
# - Musik im Sprachkanal: Suche/YouTube-Link/Radio-Stream, Spotify-Links (Lied/Album/Playlist) und Svens eigene
#   Spotify-Daten (Playlists, Lieblingssongs, "was gerade auf Spotify läuft"). Spotify selbst lässt sich nicht in
#   Discord streamen (DRM): Jarvis liest die Titel über die Spotify-Verbindung und spielt sie über yt-dlp
#   (YouTube, Ersatz SoundCloud). Warteschlange, Pause, Skip, Lautstärke, Wiederholen, Zufall, Knöpfe.
# - Fragen: /frage, @Bot, Direktnachricht oder Frage-Kanal. Gekoppelte Besitzer (Sven) bekommen den vollen Jarvis
#   (mit Werkzeugen, wie Telefon/HA-Assist), alle anderen nur eine KI-Antwort ohne Werkzeuge und ohne Privates.
# - Jarvis steuert die Bots per Sprache/Chat ohne Fenster (Werkzeuge discord_*), Fenster "Discord-Bots", Kachel.
# Bot-Tokens stehen in secrets "discord_bots" (wie Root-Server). Läuft nur auf dem Server (nicht im PC-HUD).
# Braucht discord.py >= 2.7 (Sprach-Verschlüsselung DAVE, Paket davey, Pflicht seit März 2026) + ffmpeg.
# ============================================================================
DC_DIR = DATA_DIR / "discord"
_DCG = "Discord"
DC_API = "https://discord.com/api/v10"
DC_ROLLEN = {"beides": "Alles", "musik": "Musik", "fragen": "Text", "system": "System"}  # Bot-Typ (fragen = Text: KI-Fragen)


def _dc_kann_musik(b: dict) -> bool:
    return (b.get("rolle") or "beides") in ("beides", "musik")


def _dc_kann_fragen(b: dict) -> bool:
    return (b.get("rolle") or "beides") in ("beides", "fragen")


def _dc_typ_text(b: dict) -> str:
    return {"musik": "nur für Musik", "fragen": "nur für Text und Fragen", "system": "der System-Bot (Rollen, Automatik, Verwaltung)"}.get(b.get("rolle") or "", "für alles")
# Rechte für den Einladungs-Link: Kanäle sehen, schreiben, Links/Dateien, Verlauf, Reaktionen, Threads,
# Slash-Befehle, Sprachkanal verbinden + sprechen + Sprachaktivität.
DC_PERMS = sum(1 << b for b in (6, 10, 11, 13, 14, 15, 16, 18, 20, 21, 22, 23, 24, 25, 26, 28, 31, 38))  # + Nachrichten/Rollen verwalten, Mitglieder verschieben, Spitzname
# Automatik (17.12.): + Kicken (1), Bannen (2), Kanäle verwalten (4), Server verwalten für AutoMod (5), Audit-Log (7),
# Events verwalten (33), Threads verwalten (34), Timeout (40), Events erstellen (44), Umfragen (49)
DC_PERMS |= sum(1 << b for b in (1, 2, 4, 5, 7, 33, 34, 40, 44, 49))
DC_PORTAL = "https://discord.com/developers/applications"
_DC_FLAG_MSG = (1 << 18) | (1 << 19)  # Application-Flags: Message Content Intent (eingeschränkt/an)
_DC_FLAG_MEM = (1 << 14) | (1 << 15)  # Application-Flags: Server Members Intent (eingeschränkt/an)
_dc_run: dict[str, dict] = {}       # bot-id -> {"client", "task", "status", "fehler", "start"}
_dc_player: dict[tuple, dict] = {}  # (bot-id, guild-id) -> Wiedergabe
_dc_hist: dict[str, list] = {}      # Fragen-Verlauf je Kanal (kurz)
_dc_inst: dict = {"status": "", "text": ""}
_dc_lock = asyncio.Lock()
_dc_named: set[str] = set()     # Bots, deren Name/Bild schon gesetzt wurde (Discord erlaubt das selten)


def _dc_bots(s: dict | None = None) -> list[dict]:
    raw = (s if s is not None else _secrets_load()).get("discord_bots") or []
    return [b for b in raw if isinstance(b, dict) and b.get("id") and b.get("token")]


def _dc_save_bots(lst: list[dict]) -> None:
    s = _secrets_load()
    s["discord_bots"] = lst
    _secrets_save(s)


def _dc_bot(key: str = "") -> dict | None:
    """Bot nach id oder Name (Teilwort) finden. Leer = der erste laufende, sonst der erste."""
    bl = _dc_bots()
    if not bl:
        return None
    k = _pc_norm(key or "")
    if k:
        for b in bl:
            if b["id"] == key or _pc_norm(b.get("name", "")) == k:
                return b
        hit = _pc_best(k, [(b.get("name", ""), b) for b in bl])
        if hit:
            return hit
        return None
    for b in bl:
        if _dc_status(b["id"]) == "online":
            return b
    return bl[0]


def _dc_status(bid: str) -> str:
    return (_dc_run.get(bid) or {}).get("status") or "aus"


def _dc_owners() -> list[dict]:
    return [o for o in (_kv_get("discord_besitzer", []) or []) if isinstance(o, dict) and o.get("id")]


def _dc_is_owner(uid) -> bool:
    return str(uid) in {str(o["id"]) for o in _dc_owners()}


# ---------------- Rechte-Gruppen (wie im devsven-Dashboard: Recht je Gruppe mit Stufe 0 aus · 1 · 2) ----------------
# Mitglied einer Bot-Gruppe ist, wer einen der Discord-Nutzer/-Rollen hat oder über devsven.de verknüpft ist und dort in
# einer der genannten devsven-Gruppen steht. Sonst gilt die Standard-Gruppe. Gekoppelte Besitzer haben immer alles.
DC_RECHTE = {
    "musik": ("Musik", 2, "1 = Musik wünschen und Warteschlange sehen · 2 = auch steuern (Skip, Stopp, Lautstärke, Verlassen)"),
    "fragen": ("Fragen an die KI", 1, "Fragen stellen (KI-Antwort ohne Zugriff auf Jarvis' Daten)"),
    "aktionen": ("Jarvis-Aktionen", 1, "Voller Jarvis mit Werkzeugen (Smart Home, Termine, Mails …) – nur für Vertraute"),
    "verwalten": ("Discord verwalten", 2, "1 = Rollen vergeben/nehmen, Timeout, Verwarnen, Umfragen · 2 = auch Kick, Bann, Nachrichten aufräumen"),
}
DC_STD_GRUPPEN = [
    {"id": "admin", "name": "Admin", "rechte": {"musik": 2, "fragen": 1, "aktionen": 0, "verwalten": 2}, "discord_nutzer": [], "discord_rollen": [], "devsven_gruppen": [], "rolle_geben": ""},
    {"id": "mitglied", "name": "Mitglied", "rechte": {"musik": 2, "fragen": 1, "aktionen": 0, "verwalten": 0}, "discord_nutzer": [], "discord_rollen": [], "devsven_gruppen": [], "rolle_geben": ""},
    {"id": "gast", "name": "Gast", "rechte": {"musik": 1, "fragen": 1, "aktionen": 0, "verwalten": 0}, "discord_nutzer": [], "discord_rollen": [], "devsven_gruppen": [], "rolle_geben": ""},
]


def _dc_gruppen(b: dict) -> list[dict]:
    gl = b.get("gruppen")
    if not isinstance(gl, list) or not gl:
        gl = [dict(g, rechte=dict(g["rechte"])) for g in DC_STD_GRUPPEN]
    out = []
    for g in gl:
        if not isinstance(g, dict) or not g.get("id"):
            continue
        r = g.get("rechte") or {}
        out.append({"id": str(g["id"])[:40], "name": str(g.get("name") or g["id"])[:40],
                    "rechte": {k: max(0, min(DC_RECHTE[k][1], int(r.get(k) or 0))) for k in DC_RECHTE},
                    **{k: [str(x) for x in (g.get(k) or []) if str(x).strip()][:200] for k in ("discord_nutzer", "discord_rollen", "devsven_gruppen")},
                    "rolle_geben": str(g.get("rolle_geben") or "")})
    return out


def _dc_links() -> dict:
    """devsven-Verknüpfungen: Discord-ID -> {benutzer, gruppe_id, gruppe} (kommt beim Abgleich von devsven.de)."""
    return {str(x.get("discord_id")): x for x in (_kv_get("discord_dsv_links", []) or []) if isinstance(x, dict) and x.get("discord_id")}


def _dc_user_gruppen(b: dict, uid, rollen=()) -> list[dict]:
    uid = str(uid)
    rs = {str(r) for r in rollen}
    link = _dc_links().get(uid) or {}
    dg = {str(link.get("gruppe_id") or ""), _pc_norm(str(link.get("gruppe") or ""))} - {""}
    gl = _dc_gruppen(b)
    hit = [g for g in gl if uid in g["discord_nutzer"] or rs & set(g["discord_rollen"])
           or (dg and (dg & ({str(x) for x in g["devsven_gruppen"]} | {_pc_norm(x) for x in g["devsven_gruppen"]})))]
    if not hit:
        std = next((g for g in gl if g["id"] == (b.get("standard_gruppe") or "mitglied")), None)
        hit = [std] if std else []
    return hit


def _dc_stufe(b: dict, user, recht: str) -> int:
    """Stufe eines Discord-Nutzers (Member oder User oder ID) für ein Recht. Besitzer: immer volle Stufe."""
    uid = getattr(user, "id", user)
    if _dc_is_owner(uid):
        return DC_RECHTE[recht][1]
    if recht in ("fragen", "aktionen") and not b.get("jarvis", True):
        return 0
    rollen = [r.id for r in (getattr(user, "roles", None) or [])]
    return max([g["rechte"].get(recht, 0) for g in _dc_user_gruppen(b, uid, rollen)] or [0])


def _dc_invite(app_id: str) -> str:
    return f"https://discord.com/oauth2/authorize?client_id={app_id}&permissions={DC_PERMS}&integration_type=0&scope=bot+applications.commands"


def _dc_view(b: dict) -> dict:
    """Bot fürs Fenster: ohne Token, mit Laufzeit-Infos."""
    r = _dc_run.get(b["id"]) or {}
    cl = r.get("client")
    guilds = []
    try:
        for g in (cl.guilds if cl and r.get("status") == "online" else []):
            p = _dc_player.get((b["id"], g.id)) or {}
            guilds.append({"id": str(g.id), "name": g.name, "icon": str(g.icon.url) if g.icon else "",
                           "sprach": [{"id": str(c.id), "name": c.name, "leute": len(getattr(c, "voice_states", {}) or {}),
                                       "mitglieder": [{"id": str(m.id), "name": m.display_name} for m in c.members if not m.bot][:25]} for c in g.voice_channels],
                           "text": [{"id": str(c.id), "name": c.name} for c in g.text_channels],
                           "kategorien": [{"id": str(c.id), "name": c.name} for c in getattr(g, "categories", [])],
                           "rollen": [{"id": str(r.id), "name": r.name} for r in reversed(g.roles) if not r.is_default() and not r.managed],
                           "verbunden": str(g.voice_client.channel.name) if g.voice_client and g.voice_client.channel else "",
                           "laeuft": _dc_np_view(p)})
    except Exception as exc:  # noqa: BLE001
        print(f"[Discord] Ansicht: {exc!r}", flush=True)
    return {"id": b["id"], "name": b.get("name") or "Bot", "rolle": b.get("rolle") or "beides", "rolle_text": DC_ROLLEN.get(b.get("rolle") or "beides"),
            "persoenlichkeit": b.get("persoenlichkeit") or "", "prefix": b.get("prefix") or "!", "autostart": b.get("autostart", True),
            "jarvis": b.get("jarvis", True), "gruppen": _dc_gruppen(b), "standard_gruppe": b.get("standard_gruppe") or "mitglied",
            "geaendert": b.get("geaendert") or b.get("created") or 0, "quelle": b.get("quelle") or "jarvis",
            "frage_kanaele": b.get("frage_kanaele") or [], "standard_kanal": b.get("standard_kanal") or "",
            "bleiben_kanal": b.get("bleiben_kanal") or "", "status_text": b.get("status_text") or "",
            "verifiziert_rolle": b.get("verifiziert_rolle") or "", "rollen_sync": bool(b.get("rollen_sync")),
            "lautstaerke": int(b.get("lautstaerke") or 60), "app_id": b.get("app_id") or "", "avatar": b.get("avatar") or "",
            "nachrichten_intent": bool(b.get("nachrichten_intent")), "token_ende": "…" + str(b.get("token", ""))[-3:],
            "mitglieder_intent": bool(b.get("mitglieder_intent")) and not r.get("ohne_mitglieder"), "auto": _dca_cfg(b), "auto_hinweise": _dca_hinweise(b),
            "einladen": _dc_invite(b["app_id"]) if b.get("app_id") else "", "status": _dc_status(b["id"]), "fehler": r.get("fehler") or "",
            "server": guilds, "created": b.get("created") or 0,
            **({k: r[k] for k in ("banner", "profil_info") if k in r})}  # nur wenn bei Discord gelesen


def _dc_np_view(p: dict) -> dict:
    if not p:
        return {}
    cur = p.get("cur") or {}
    pos = _dc_pos(p) if cur else 0.0
    src = p.get("_src")
    return {"titel": cur.get("titel") or "", "url": cur.get("url") or "", "dauer": cur.get("dauer") or 0, "bild": cur.get("bild") or "",
            "von": cur.get("von") or "", "spotify": bool(cur.get("spotify")), "pos": round(max(0.0, pos)), "pause": bool(p.get("pause_t")),
            "lautstaerke": p.get("vol", 60), "wiederholen": p.get("loop") or "aus", "kanal": p.get("kanal_name") or "",
            "warteschlange": [{"titel": t.get("titel") or t.get("suche") or "", "dauer": t.get("dauer") or 0, "von": t.get("von") or "",
                               "spotify": bool(t.get("spotify")), "fehl": int(t.get("fehl") or 0)} for t in (p.get("queue") or [])[:100]],
            "anzahl": len(p.get("queue") or []), "laden": p.get("laden") or None,
            "ton": bool(src and src.frames), "fehler": p.get("fehler") or ""}


def _dc_split(text: str, n: int = 1900) -> list[str]:
    """Discord erlaubt 2000 Zeichen je Nachricht: an Absätzen/Sätzen teilen."""
    text = (text or "").strip()
    out = []
    while len(text) > n:
        cut = max(text.rfind("\n", 0, n), text.rfind(". ", 0, n) + 1)
        if cut < n // 3:
            cut = n
        out.append(text[:cut].strip())
        text = text[cut:].strip()
    if text:
        out.append(text)
    return out or ["…"]


def _dc_fmt_t(sec) -> str:
    try:
        s = int(sec or 0)
    except (TypeError, ValueError):
        return ""
    if s <= 0:
        return ""
    return f"{s // 3600}:{s % 3600 // 60:02d}:{s % 60:02d}" if s >= 3600 else f"{s // 60}:{s % 60:02d}"


# ---------------- Pakete ----------------
# davey 0.2 (Nov. 2026) hat die DAVE-Schnittstelle geändert: neue Schlüssel gelten erst nach prepare_transition/
# execute_transition. discord.py 2.7.1 ruft das nicht auf -> Sitzung wird nie „bereit“, discord.py schickt den Ton dann
# unverschlüsselt, und Discord verwirft ihn (Bot sitzt im Kanal, „spielt“, aber man hört nichts, kein grüner Ring).
DC_DAVEY = "davey>=0.1.4,<0.2"
_dc_davey_st: dict = {}


def _dc_davey_passend() -> None:
    """Vor dem ersten „import discord“: passt davey zu discord.py? Sonst die passende davey-Version installieren."""
    if _dc_davey_st.get("ok") is not None:
        return
    _dc_davey_st["ok"] = True
    try:
        import importlib.metadata as _md  # noqa: PLC0415
        import importlib.util as _iu  # noqa: PLC0415
        try:
            ver = _md.version("davey")
        except _md.PackageNotFoundError:
            return  # wird mit discord.py installiert (mit DC_DAVEY)
        teile = [int(x) if x.isdigit() else 0 for x in ver.split(".")[:2]]
        if tuple(teile) < (0, 2):
            return
        spec = _iu.find_spec("discord")
        gw = Path(spec.origin).parent / "gateway.py" if spec and spec.origin else None
        if gw and gw.exists() and "prepare_transition" in gw.read_text(encoding="utf-8", errors="replace"):
            return  # neues discord.py kann davey 0.2
        print(f"[Discord-Ton] davey {ver} passt nicht zu diesem discord.py (Ton würde unverschlüsselt verworfen). "
              f"Installiere {DC_DAVEY} …", flush=True)
        err = _pip_install(DC_DAVEY, timeout=180)
        if err:
            _dc_davey_st.update(ok=False, fehler=err[:200])
            print(f"[Discord-Ton] davey ließ sich nicht wechseln: {err[:200]}", flush=True)
            return
        if "davey" in _sys.modules:  # schon geladen (Binärmodul): gilt erst nach Neustart
            _dc_davey_st.update(ok=False, fehler="neustart")
            print("[Discord-Ton] Passende davey-Version installiert, wirkt nach einem Neustart des Botservers.", flush=True)
        else:
            print(f"[Discord-Ton] {DC_DAVEY} installiert.", flush=True)
    except Exception as exc:  # noqa: BLE001
        print(f"[Discord-Ton] davey prüfen: {exc!r}", flush=True)


def _dc_lib():
    """discord.py (mit Sprache + DAVE) bei Bedarf nachladen."""
    _dc_davey_passend()
    try:
        import discord  # noqa: PLC0415
        if tuple(int(x) for x in discord.__version__.split(".")[:2]) >= (2, 7):
            return discord
    except (ImportError, ValueError):
        pass
    err = _pip_install("discord.py[voice]>=2.7", DC_DAVEY, "PyNaCl", upgrade=True)
    if err:
        raise RuntimeError("discord.py ließ sich nicht installieren: " + err)
    for m in [m for m in _sys.modules if m == "discord" or m.startswith("discord.")]:
        _sys.modules.pop(m, None)
    import discord  # noqa: PLC0415
    return discord


def _dc_pakete() -> dict:
    out = {"discord": "", "davey": False, "ffmpeg": bool(_ffmpeg()), "opus": False, "ytdlp": False}
    try:
        import discord  # noqa: PLC0415
        out["discord"] = discord.__version__
        try:
            if not discord.opus.is_loaded():
                discord.opus._load_default()
            out["opus"] = discord.opus.is_loaded()
        except Exception:  # noqa: BLE001
            pass
    except ImportError:
        pass
    import importlib.util as _iu  # noqa: PLC0415
    for mod, key in (("davey", "davey"), ("yt_dlp", "ytdlp")):
        try:  # nur nachsehen, nicht laden (davey erst nach der Versionsprüfung in _dc_lib laden)
            out[key] = _iu.find_spec(mod) is not None
        except (ImportError, ValueError):
            pass
    ver = out["discord"].split(".")
    out["bereit"] = bool(out["discord"] and len(ver) > 1 and ver[0].isdigit() and (int(ver[0]), int(ver[1] if ver[1].isdigit() else 0)) >= (2, 7)
                         and out["davey"] and out["ffmpeg"])
    return out


async def _dc_install() -> dict:
    if _dc_inst.get("status") == "läuft":
        return {"meldung": "Läuft schon."}
    _dc_inst.update(status="läuft", text="Lade discord.py, davey, yt-dlp …")
    try:
        await asyncio.to_thread(_dc_lib)
        await asyncio.to_thread(_fx_ytdlp)
        if not _ffmpeg():
            await asyncio.to_thread(_pip_install, "imageio-ffmpeg")
        _dc_inst.update(status="fertig", text="Pakete sind da.")
        return {"meldung": "Discord-Pakete installiert."}
    except Exception as exc:  # noqa: BLE001
        _dc_inst.update(status="fehler", text=str(exc)[:300])
        return {"fehler": str(exc)[:300]}


# ---------------- Token prüfen (REST, ohne discord.py) ----------------
async def _dc_check_token(token: str) -> dict:
    """Token prüfen: Bot-Name, Bild, Anwendungs-ID und ob der Message-Content-Intent an ist."""
    token = (token or "").strip().removeprefix("Bot ").strip()
    if len(token) < 50 or token.count(".") != 2:
        raise RuntimeError("Das sieht nicht wie ein Bot-Token aus. Developer Portal → dein Bot → Bot → „Reset Token“ → kopieren.")
    h = {"Authorization": f"Bot {token}", "User-Agent": "DiscordBot (jarvis, 1.0)"}
    async with httpx.AsyncClient(timeout=15.0) as c:
        r = await c.get(DC_API + "/users/@me", headers=h)
        if r.status_code == 401:
            raise RuntimeError("Discord kennt diesen Token nicht (falsch oder neu erzeugt). Bitte den aktuellen Token einfügen.")
        if r.status_code != 200:
            raise RuntimeError(f"Discord antwortet mit {r.status_code}: {r.text[:150]}")
        me = r.json()
        a = await c.get(DC_API + "/oauth2/applications/@me", headers=h)
        app_ = a.json() if a.status_code == 200 else {}
    av = f"https://cdn.discordapp.com/avatars/{me['id']}/{me['avatar']}.png?size=128" if me.get("avatar") else ""
    return {"token": token, "user_id": str(me.get("id")), "name": me.get("username") or "Bot", "avatar": av,
            "app_id": str(app_.get("id") or me.get("id")), "nachrichten_intent": bool(int(app_.get("flags") or 0) & _DC_FLAG_MSG),
            "mitglieder_intent": bool(int(app_.get("flags") or 0) & _DC_FLAG_MEM)}


# ---------------- Musik: was soll laufen? ----------------
_DC_SP_URL = _re.compile(r"(?:open\.spotify\.com/(?:intl-[a-z]{2}/)?(track|album|playlist|artist)/|spotify:(track|album|playlist|artist):)([A-Za-z0-9]{10,})", _re.I)


def _dc_track_sp(t: dict, von: str = "") -> dict | None:
    if not t or not t.get("name") or t.get("is_local"):
        return None
    art = _sp_artists(t)
    img = ((t.get("album") or {}).get("images") or [{}])
    return {"suche": f"{art} - {t['name']}" if art else t["name"], "titel": f"{t['name']} – {art}" if art else t["name"],
            "dauer": round((t.get("duration_ms") or 0) / 1000), "spotify": True, "von": von, "bild": (img[0] or {}).get("url", "") if img else ""}


# Lange Playlists: dc_play setzt hier einen Merker; dann kommt nur die erste Seite sofort, der Rest lädt im Hintergrund
_DC_NACHLADEN: contextvars.ContextVar = contextvars.ContextVar("dc_nachladen", default=None)
DC_PL_MAX = 2000


async def _dc_sp_playlist(pid: str, limit: int = DC_PL_MAX) -> list[dict]:
    """Titel einer Playlist (Spotify hat 2026 /tracks in /items umbenannt: beides probieren)."""
    out, off, first = [], 0, None
    merker = _DC_NACHLADEN.get()
    for path in (f"/playlists/{pid}/items", f"/playlists/{pid}/tracks"):
        try:
            while off < limit:
                j = await _sp("GET", path, params={"limit": 50, "offset": off}) or {}
                its = j.get("items") or []
                for x in its:
                    t = (x or {}).get("item") or (x or {}).get("track")
                    if isinstance(t, dict) and t.get("type", "track") == "track":
                        out.append(t)
                off += len(its)
                total = int(j.get("total") or 0)
                # Seiten nach „total“/„next“ weiterblättern (Spotify liefert je Seite auch mal weniger als angefragt)
                if not its or (off >= total if total else not j.get("next")):
                    break
                if merker is not None and out and "rest" not in merker:  # Rest im Hintergrund, damit es sofort losgeht
                    merker["rest"] = {"path": path, "off": off, "total": min(total or limit, limit)}
                    return out
            if not out and path.endswith("/items"):
                raise SpotifyError("Spotify gibt die Titel dieser Playlist nicht heraus (seit 2026 nur für eigene Playlists). "
                                   "Abhilfe: Playlist in Spotify kopieren („Zu anderer Playlist hinzufügen“) und die Kopie spielen.", "", 403)
            return out
        except SpotifyError as exc:
            if exc.status not in (403, 404):
                raise
            if path.endswith("/tracks"):
                raise first or exc
            first = exc if "eigene Playlists" in str(exc) else None
            out, off = [], 0
    return out


async def _dc_spotify(q: str, von: str = "") -> tuple[list[dict], str]:
    """Spotify-Wunsch -> Titelliste. q: Link/URI, 'lieblingssongs', 'playlist X', 'album X', 'jetzt' (was gerade läuft), sonst Suche."""
    if not _sp_ready():
        raise RuntimeError("Spotify ist nicht verbunden (Einstellungen → Zugangsdaten → Spotify).")
    q = (q or "").strip()
    m = _DC_SP_URL.search(q)
    if m:
        kind, sid = (m.group(1) or m.group(2)).lower(), m.group(3)
        if kind == "track":
            t = await _sp("GET", f"/tracks/{sid}")
            return [x for x in [_dc_track_sp(t, von)] if x], (t or {}).get("name", "Spotify-Titel")
        if kind == "album":
            al = await _sp("GET", f"/albums/{sid}")
            its = ((al or {}).get("tracks") or {}).get("items") or []
            for t in its:
                t.setdefault("album", {"images": (al or {}).get("images") or []})
            return [x for x in (_dc_track_sp(t, von) for t in its) if x], f"das Album {(al or {}).get('name', '')}"
        if kind == "playlist":
            pl = await _sp("GET", f"/playlists/{sid}", params={"fields": "name"})
            return [x for x in (_dc_track_sp(t, von) for t in await _dc_sp_playlist(sid)) if x], f"die Playlist {(pl or {}).get('name', '')}"
        ar = await _sp("GET", f"/artists/{sid}")
        q = "künstler " + (ar or {}).get("name", "")
    low = _pc_norm(q)
    if low in ("", "jetzt", "aktuell", "was laeuft", "was gerade laeuft", "uebernehmen", "spotify"):
        st = await _sp("GET", "/me/player", params={"additional_types": "track"})
        if not st or not st.get("item"):
            raise RuntimeError("Auf Spotify läuft gerade nichts.")
        it = st["item"]
        out = [x for x in [_dc_track_sp(it, von)] if x]
        ctx = st.get("context") or {}
        cm = _DC_SP_URL.search(str(ctx.get("uri") or ""))
        if cm and (cm.group(1) or cm.group(2)).lower() in ("playlist", "album"):  # Rest der Playlist/des Albums danach
            tok = _DC_NACHLADEN.set(None)
            try:
                rest, _n = await _dc_spotify(ctx["uri"], von)
                idx = next((i for i, t in enumerate(rest) if t["suche"] == out[0]["suche"]), -1) if out else -1
                # ab dem laufenden Titel weiter, danach der Anfang der Playlist: so kommt die ganze Playlist
                out += rest[idx + 1:] + rest[:idx] if idx >= 0 else rest
            except Exception as exc:  # noqa: BLE001
                print(f"[Discord] Spotify-Kontext: {exc}", flush=True)
            finally:
                _DC_NACHLADEN.reset(tok)
        return out, f"was auf Spotify läuft ({it.get('name')})"
    if _SP_LIKED.match(q) or low in ("lieblingssongs", "meine lieblingssongs", "likes"):
        its = ((await _sp("GET", "/me/tracks", params={"limit": 50})) or {}).get("items", [])
        out = [x for x in (_dc_track_sp((i or {}).get("track"), von) for i in its) if x]
        if not out:
            raise RuntimeError("In deinen Lieblingssongs ist noch nichts.")
        return out, "deine Lieblingssongs"
    kind, mk = "", _SP_KIND.match(q)
    if mk:
        kind = {"wiedergabeliste": "playlist", "kuenstler": "artist", "künstler": "artist", "interpret": "artist", "band": "artist"}.get(mk.group(1).lower(), mk.group(1).lower())
        q = q[mk.end():].strip()
    mb = _SP_BY.match(q)
    if mb and not kind:
        kind, q = "artist", mb.group(1).strip()
    if kind in ("playlist", ""):
        own = ((await _sp("GET", "/me/playlists", params={"limit": 50})) or {}).get("items", [])
        hit = _pc_best(q, [(p.get("name", ""), p) for p in own if p])
        if hit and (kind == "playlist" or _pc_norm(hit.get("name", "")) == _pc_norm(q)):
            return [x for x in (_dc_track_sp(t, von) for t in await _dc_sp_playlist(hit["id"])) if x], f"deine Playlist {hit.get('name')}"
    types = {"artist": "track", "album": "album", "playlist": "playlist"}.get(kind, "track")
    sq = f"artist:{q}" if kind == "artist" else q
    res = await _sp("GET", "/search", params={"q": sq, "type": types, "limit": 10 if kind == "artist" else 5, "market": "from_token"})
    if kind == "album":
        al = [a for a in ((res.get("albums") or {}).get("items") or []) if a]
        if al:
            return await _dc_spotify(f"spotify:album:{al[0]['id']}", von)
    elif kind == "playlist":
        pl = [p for p in ((res.get("playlists") or {}).get("items") or []) if p]
        if pl:
            return await _dc_spotify(f"spotify:playlist:{pl[0]['id']}", von)
    tr = [t for t in ((res.get("tracks") or {}).get("items") or []) if t]
    if kind == "artist":
        return [x for x in (_dc_track_sp(t, von) for t in tr) if x], f"Musik von {q}"
    if tr:
        return [x for x in [_dc_track_sp(tr[0], von)] if x], tr[0].get("name", q)
    raise RuntimeError(f"Auf Spotify habe ich nichts zu „{q}“ gefunden.")


_dc_js: dict = {}


def _dc_js_runtimes() -> dict:
    """YouTube braucht seit yt-dlp 2025.11 eine JS-Laufzeit (Deno/Node) + yt-dlp-ejs, sonst fehlen die Tonspuren.
    Einmal je Start: yt-dlp-ejs und Deno (pip-Paket „deno“) nachinstallieren, Node nehmen, wenn vorhanden."""
    if "rt" in _dc_js:
        return _dc_js["rt"]
    rt: dict = {}
    try:
        import importlib.util as _iu  # noqa: PLC0415
        need = [p for p, m in (("yt-dlp-ejs", "yt_dlp_ejs"), ("deno", "deno")) if not _iu.find_spec(m)]
        if _shutil.which("deno") and "deno" in need:
            need.remove("deno")
        try:
            pot_da = bool(_iu.find_spec("yt_dlp_plugins.extractor.getpot_bgutil_http"))
        except (ImportError, ValueError):
            pot_da = False
        if os.environ.get("JARVIS_DC_POT", "1") != "0" and not pot_da:
            need.append(DC_POT_PAKET)  # PO-Token-Plugin (holt Tokens vom Token-Helfer, siehe _dc_pot_lauf)
        if need:
            err = _pip_install(*need, timeout=180)
            if err:
                print(f"[Discord] JS-Laufzeit/PO-Token für YouTube: {err}", flush=True)
            else:
                try:  # neu installierte yt-dlp-Plugins beim nächsten YoutubeDL laden
                    from yt_dlp.globals import all_plugins_loaded as _apl  # noqa: PLC0415
                    _apl.value = False
                except Exception:  # noqa: BLE001
                    pass
        deno = _shutil.which("deno")
        if not deno:
            try:
                import deno as _deno  # noqa: PLC0415
                deno = _deno.find_deno_bin()
            except Exception:  # noqa: BLE001
                deno = ""
        if deno:
            rt["deno"] = {"path": str(deno)}
        node = _shutil.which("node")
        if node:
            rt["node"] = {"path": node}
    except Exception as exc:  # noqa: BLE001
        print(f"[Discord] JS-Laufzeit für YouTube: {exc!r}", flush=True)
    _dc_js["rt"] = rt
    _dc_pot_starten()
    threading.Thread(target=_dc_ytdlp_frisch, daemon=True, name="dc-ytdlp-frisch").start()
    return rt


# PO-Token-Helfer (bgutil, so machen es andere Musik-Bots auf Servern): erzeugt „Proof of Origin“-Tokens, damit YouTube
# die Rechenzentrums-IP nicht als Bot abweist. Läuft als eigener kleiner Dienst mit Deno auf 127.0.0.1:4416, das
# yt-dlp-Plugin holt sich dort die Tokens. Alles automatisch: Quellcode laden, Pakete holen, starten, bei Absturz neu starten.
DC_POT_PAKET = "bgutil-ytdlp-pot-provider"
DC_POT_PORT = 4416
DC_POT_QUELLE = "https://codeload.github.com/Brainicism/bgutil-ytdlp-pot-provider/tar.gz/refs/tags/{v}"
_dc_pot_st: dict = {"gestartet": False, "an": False, "fehler": "", "version": "", "proc": None, "t": 0.0, "schritt": "noch nicht gestartet"}


def _dc_pot_ok() -> bool:
    try:
        return httpx.get(f"http://127.0.0.1:{DC_POT_PORT}/ping", timeout=3.0).status_code == 200
    except Exception:  # noqa: BLE001
        return False


def _dc_pot_starten() -> None:
    if _dc_pot_st["gestartet"] or os.environ.get("JARVIS_DC_POT", "1") == "0":
        return
    _dc_pot_st["gestartet"] = True
    threading.Thread(target=_dc_pot_lauf, daemon=True, name="dc-pot").start()


def _dc_pot_einrichten(deno: str) -> Path:
    """Quellcode des Token-Helfers (passend zur Plugin-Version) laden und die Pakete mit Deno holen. Gibt den Ordner zurück."""
    import importlib.metadata as _md  # noqa: PLC0415
    import tarfile  # noqa: PLC0415
    ver = _md.version(DC_POT_PAKET)
    _dc_pot_st["version"] = ver
    basis = DC_DIR / "pot" / ver
    srv = basis / "server"
    if (srv / "node_modules" / "bgutils-js").is_dir():
        return srv
    _dc_pot_st["schritt"] = "wird eingerichtet (lädt einmalig Pakete, ein paar Minuten)"
    basis.mkdir(parents=True, exist_ok=True)
    r = httpx.get(DC_POT_QUELLE.format(v=ver), timeout=120.0, follow_redirects=True)
    r.raise_for_status()
    tgz = basis / "quelle.tar.gz"
    tgz.write_bytes(r.content)
    with tarfile.open(tgz, "r:gz") as tar:
        for m in tar.getmembers():
            teile = m.name.split("/", 1)
            if len(teile) < 2 or not teile[1].startswith("server/") or ".." in teile[1] or not (m.isfile() or m.isdir()):
                continue
            ziel = basis / teile[1]
            if m.isdir():
                ziel.mkdir(parents=True, exist_ok=True)
                continue
            ziel.parent.mkdir(parents=True, exist_ok=True)
            f = tar.extractfile(m)
            if f:
                ziel.write_bytes(f.read())
    tgz.unlink(missing_ok=True)
    env = {**os.environ, "DENO_DIR": str(DC_DIR / "pot" / "deno-cache"), "NO_COLOR": "1"}
    x = _subprocess.run([deno, "install", "--allow-scripts=npm:canvas", "--frozen"], cwd=srv, env=env,
                        capture_output=True, timeout=900)
    if not (srv / "node_modules" / "bgutils-js").is_dir():
        raise RuntimeError("Pakete fehlen: " + x.stderr.decode("utf-8", "replace").strip()[-300:])
    return srv


def _dc_pot_lauf() -> None:
    fehl = 0
    while True:
        try:
            if _dc_pot_ok():
                _dc_pot_st.update(an=True, fehler="", t=time.time())
                fehl = 0
            else:
                _dc_pot_st["an"] = False
                deno = ((_dc_js.get("rt") or {}).get("deno") or {}).get("path") or _shutil.which("deno") or ""
                if not deno:
                    raise RuntimeError("Deno fehlt (wird mit yt-dlp nachinstalliert)")
                srv = _dc_pot_einrichten(deno)
                _dc_pot_st["schritt"] = "startet"
                pr = _dc_pot_st.get("proc")
                if pr is not None and pr.poll() is None:
                    pr.kill()
                log = open(DC_DIR / "pot" / "token-helfer.log", "ab")  # noqa: SIM115 (bleibt offen, solange der Dienst läuft)
                env = {**os.environ, "DENO_DIR": str(DC_DIR / "pot" / "deno-cache"), "NO_COLOR": "1"}
                _dc_pot_st["proc"] = _subprocess.Popen(
                    [deno, "run", "--allow-env", "--allow-net", "--allow-ffi=.", "--allow-read=.", "../src/main.ts",
                     "--port", str(DC_POT_PORT), "--host", "127.0.0.1"],
                    cwd=srv / "node_modules", env=env, stdout=log, stderr=_subprocess.STDOUT, stdin=_subprocess.DEVNULL)
                __import__("atexit").register(lambda pr=_dc_pot_st["proc"]: pr.poll() is None and pr.kill())  # nie als Rest übrig lassen (AMP „Stopping“)
                for _ in range(90):
                    time.sleep(1)
                    if _dc_pot_ok():
                        break
                if not _dc_pot_ok():
                    raise RuntimeError("startet nicht (siehe pot/token-helfer.log)")
                _dc_pot_st.update(an=True, fehler="", t=time.time())
                print(f"[Discord] YouTube-Token-Helfer läuft (bgutil {_dc_pot_st['version']}, Port {DC_POT_PORT})", flush=True)
                fehl = 0
        except Exception as exc:  # noqa: BLE001
            fehl += 1
            _dc_pot_st.update(an=False, fehler=str(exc)[:300] or type(exc).__name__)
            if fehl in (1, 5):
                print(f"[Discord] YouTube-Token-Helfer: {_dc_pot_st['fehler']}", flush=True)
        time.sleep(60 if fehl == 0 else min(1800, 60 * fehl))


def _dc_grund(exc: BaseException | str) -> str:
    """Technische Fehler von yt-dlp/ffmpeg in einen verständlichen Grund übersetzen."""
    t = _re.sub(r"\x1b\[[0-9;]*m", "", str(exc or "")).strip()
    lo = t.lower()
    if "confirm you" in lo and "bot" in lo or "sign in to confirm" in lo:
        return ("YouTube blockt den Server (Bot-Prüfung „Sign in to confirm you're not a bot“). Abhilfe: in Jarvis am PC einmal bei "
                "YouTube anmelden (Discord-Bots → Botserver → YouTube → „Bei YouTube anmelden“), Jarvis holt die Cookies selbst.")
    if "requested format is not available" in lo or "javascript runtime" in lo or "n challenge" in lo or "only images are available" in lo:
        return "YouTube liefert keine Tonspur (JS-Laufzeit Deno/yt-dlp-ejs fehlt oder yt-dlp ist veraltet)."
    if "ffmpeg" in lo and ("not found" in lo or "no such file" in lo or "fehlt" in lo):
        return "ffmpeg fehlt auf dem Server."
    if "http error 403" in lo or "403: forbidden" in lo:
        return "Zugriff verweigert (HTTP 403), die Quelle sperrt den Server."
    if "http error 429" in lo or "too many requests" in lo:
        return "Zu viele Anfragen (HTTP 429), die Quelle bremst den Server aus."
    if "private video" in lo or "video unavailable" in lo or "not available in your country" in lo:
        return "Video nicht verfügbar (privat, gelöscht oder im Land gesperrt)."
    if "yt-dlp ließ sich nicht installieren" in lo:
        return t[:200]
    if "timed out" in lo or "timeout" in lo or "name resolution" in lo or "getaddrinfo" in lo or "connection refused" in lo \
            or "connection reset" in lo or "network is unreachable" in lo or ("connection to tcp://" in lo and "failed" in lo):
        return "Keine Verbindung zur Quelle (Zeitüberschreitung/Netz)."
    t = _re.sub(r"^(?:ERROR:\s*)?(?:\[[^\]]+\]\s*(?:[\w-]+:\s*)?)?", "", t)
    return t[:200] or "unbekannter Fehler"


class _DcNichtAbspielbar(RuntimeError):
    def __init__(self, titel: str, grund: str):
        super().__init__(f"Nicht abspielbar: {titel} – Grund: {grund}")
        self.grund = grund


class _DcYtLog:
    """yt-dlp schreibt Fehler sonst selbst rot in die Konsole (jeder Versuch eine Zeile). Wir melden selbst, kurz."""

    def debug(self, msg) -> None:
        pass

    info = warning = error = debug


DC_YTDLP_TAG_S = 86400.0  # yt-dlp einmal am Tag aktualisieren (YouTube ändert ständig etwas, yt-dlp zieht schnell nach)
DC_YTDLP_SPERRE_S = 6 * 3600.0  # bei 403 früher nachsehen, ob es schon eine neue Version gibt
_dc_ytdlp_lauf = threading.Lock()


def _dc_ytdlp_frisch(grund: str = "Tag") -> bool:
    """yt-dlp (+ PO-Token-Plugin, yt-dlp-ejs) aktualisieren und ohne Neustart neu laden. True = neue Version aktiv."""
    if not _dc_ytdlp_lauf.acquire(blocking=False):
        return False
    try:
        frist = DC_YTDLP_SPERRE_S if grund != "Tag" else DC_YTDLP_TAG_S
        if time.time() - float(_kv_get("dc_ytdlp_t", 0) or 0) < frist:
            return False
        _kv_set("dc_ytdlp_t", time.time())
        try:
            alt = _fx_ytdlp().version.__version__
        except Exception:  # noqa: BLE001
            alt = ""
        pakete = ["yt-dlp", "yt-dlp-ejs"] + ([DC_POT_PAKET] if os.environ.get("JARVIS_DC_POT", "1") != "0" else [])
        err = _pip_install(*pakete, upgrade=True, timeout=180)
        if err:
            print(f"[Discord] yt-dlp aktualisieren: {err[:200]}", flush=True)
            return False
        for m in [m for m in list(_sys.modules) if m == "yt_dlp" or m.startswith(("yt_dlp.", "yt_dlp_plugins"))]:
            _sys.modules.pop(m, None)  # beim nächsten Aufruf frisch laden (neue Version ohne Neustart)
        try:
            neu = _fx_ytdlp().version.__version__
        except Exception:  # noqa: BLE001
            neu = ""
        if neu and neu != alt:
            print(f"[Discord] yt-dlp aktualisiert: {alt or '?'} -> {neu} ({grund})", flush=True)
            _dc_yt["suche_sperre_t"] = 0.0  # neue Version: Suche wieder direkt probieren
        return bool(neu and neu != alt)
    except Exception as exc:  # noqa: BLE001
        print(f"[Discord] yt-dlp aktualisieren: {exc!r}", flush=True)
        return False
    finally:
        _dc_ytdlp_lauf.release()


def _dc_ytdlp_info(src: str, flat: bool = False, fehler_ueberspringen: bool = False, clients: list | None = None,
                   netz: str | None = None) -> dict:
    yt = _fx_ytdlp()
    # Direkte Ton-Dateien bevorzugen: manche YouTube-Clients (web_embedded, tv) geben sonst nur HLS-Listen (m3u8) heraus
    opts = {"format": "bestaudio[protocol^=http][protocol!*=m3u8]/bestaudio/best", "quiet": True, "no_warnings": True,
            "noprogress": True, "socket_timeout": 20, "logger": _DcYtLog(),
            "noplaylist": not flat, "default_search": "ytsearch", "ignoreerrors": fehler_ueberspringen}
    if netz:  # „0.0.0.0“ = über IPv4, „::“ = über IPv6 (YouTube bindet die Ton-Adresse an die IP, die sie abgefragt hat)
        opts["source_address"] = netz
    if clients:
        opts["extractor_args"] = {"youtube": {"player_client": list(clients)}}
    rt = _dc_js_runtimes()
    if rt:
        opts["js_runtimes"] = rt
    if flat:
        opts.update(extract_flat="in_playlist", playlistend=DC_PL_MAX)
    ck = DC_DIR / "cookies.txt"
    if ck.exists():
        opts["cookiefile"] = str(ck)
    with yt.YoutubeDL(opts) as ydl:
        return ydl.extract_info(src, download=False) or {}


# ---------------- weitere Musikquellen ----------------
# Spielbar über yt-dlp: YouTube (+ Music), SoundCloud, Bandcamp, Mixcloud, Vimeo, Twitch, Audiomack u. v. m. (Links).
# Nur Titelangaben, Ton dann über YouTube/SoundCloud: Spotify, Deezer, Apple Music, Tidal, Amazon Music.
# Webradio: Sendername über radio-browser.info oder direkte Stream-Adresse.
_DC_META_NAME = {"deezer": "Deezer", "apple": "Apple-Music", "link": "Link"}
DC_QUELLEN = ("youtube", "soundcloud", "radio", "spotify", "deezer", "apple music", "tidal", "amazon music", "bandcamp", "mixcloud",
              "vimeo", "twitch", "audiomack", "stream-link")
_DC_Q_ALIAS = {"youtube": "youtube", "yt": "youtube", "youtube music": "youtube", "soundcloud": "soundcloud", "sc": "soundcloud",
               "radio": "radio", "webradio": "radio", "internetradio": "radio", "sender": "radio", "radiosender": "radio",
               "spotify": "spotify", "deezer": "deezer", "apple music": "apple", "apple": "apple", "itunes": "apple"}
_DC_Q_PRE = _re.compile(r"^(?:(?:auf|von|bei|über|ueber|aus)\s+)?(youtube music|youtube|yt|soundcloud|webradio|internetradio|radiosender|sender|deezer|apple music|itunes)\b[\s:,-]*", _re.I)
_DC_Q_RADIO = _re.compile(r"^(?:das\s+)?(?:radio|webradio|internetradio|radiosender|sender)\s+(?!ga\b)(.+)$", _re.I)
_DC_Q_POST = _re.compile(r"\s+(?:auf|von|bei|über|ueber|aus|im|als)\s+(youtube music|youtube|soundcloud|webradio|internetradio|radio|deezer|apple music|itunes)\s*$", _re.I)
_DC_DEEZER = _re.compile(r"deezer\.com/(?:[a-z]{2}/)?(track|album|playlist|artist)/(\d+)", _re.I)
_DC_APPLE = _re.compile(r"music\.apple\.com/", _re.I)
_DC_META_LINK = _re.compile(r"(?:tidal\.com|music\.amazon\.|amazon\.[a-z.]+/music|music\.youtube\.com/browse|qobuz\.com|napster\.com|music\.apple\.com)", _re.I)


def _dc_quelle_aus_text(q: str, quelle: str = "") -> tuple[str, str]:
    """„Bayern 3 im Radio“, „auf SoundCloud lofi“, „radio 1live“ -> (quelle, rest)."""
    if quelle:
        return _DC_Q_ALIAS.get(quelle.lower(), quelle.lower()), q
    m = _DC_Q_POST.search(q)
    if m and m.start() > 0:
        return _DC_Q_ALIAS.get(m.group(1).lower(), "radio"), q[:m.start()].strip()
    m = _DC_Q_PRE.match(q)
    if m and q[m.end():].strip():
        return _DC_Q_ALIAS.get(m.group(1).lower(), "radio"), q[m.end():].strip()
    m = _DC_Q_RADIO.match(q)
    if m:
        return "radio?", m.group(1).strip()  # „?“: ohne Sender-Treffer als Lied suchen (z. B. „Radio Ga Ga“)
    return "", q


async def _dc_get(url: str, params: dict | None = None, json_: bool = True):
    async with httpx.AsyncClient(timeout=15, follow_redirects=True, headers={"User-Agent": "Mozilla/5.0 (Jarvis Discord-Bot)"}) as c:
        r = await c.get(url, params=params)
        r.raise_for_status()
        return r.json() if json_ else r


async def _dc_radio(name: str, von: str = "") -> list[dict]:
    """Webradio-Sender per Name (radio-browser.info, frei, ohne Schlüssel)."""
    for host in ("de1.api.radio-browser.info", "de2.api.radio-browser.info", "all.api.radio-browser.info"):
        try:
            js = await _dc_get(f"https://{host}/json/stations/search", {"name": name, "limit": 8, "hidebroken": "true",
                                                                       "order": "clickcount", "reverse": "true"})
            break
        except Exception as exc:  # noqa: BLE001
            print(f"[Discord] Radio-Suche {host}: {exc!r}", flush=True)
            js = None
    if not js:
        return []
    st = sorted([x for x in js if x.get("url_resolved") or x.get("url")],
                key=lambda x: (_pc_norm(x.get("name", "")) != _pc_norm(name), -(x.get("clickcount") or 0)))
    if not st:
        return []
    x = st[0]
    return [{"url": x.get("url_resolved") or x["url"], "titel": f"📻 {x.get('name', name).strip()}", "dauer": 0, "von": von,
             "bild": x.get("favicon") or "", "direkt": True, "live": True}]


def _dc_meta_track(titel: str, kuenstler: str, dauer: float = 0, bild: str = "", von: str = "", quelle: str = "") -> dict | None:
    titel, kuenstler = (titel or "").strip(), (kuenstler or "").strip()
    if not titel:
        return None
    return {"suche": f"{kuenstler} - {titel}" if kuenstler else titel, "titel": f"{titel} – {kuenstler}" if kuenstler else titel,
            "dauer": round(dauer or 0), "von": von, "bild": bild or "", "meta": quelle}


async def _dc_deezer(url: str, von: str = "") -> tuple[list[dict], str]:
    if "deezer.page.link" in url or "link.deezer.com" in url:
        url = str((await _dc_get(url, json_=False)).url)
    m = _DC_DEEZER.search(url)
    if not m:
        raise RuntimeError("Den Deezer-Link verstehe ich nicht.")
    kind, did = m.group(1).lower(), m.group(2)
    api = "https://api.deezer.com"
    if kind == "track":
        t = await _dc_get(f"{api}/track/{did}")
        x = _dc_meta_track(t.get("title"), (t.get("artist") or {}).get("name"), t.get("duration"), (t.get("album") or {}).get("cover_medium"), von, "deezer")
        return [x] if x else [], t.get("title") or "der Deezer-Titel"
    if kind == "artist":
        a = await _dc_get(f"{api}/artist/{did}")
        js = await _dc_get(f"{api}/artist/{did}/top", {"limit": 25})
        name = a.get("name", "")
    else:
        a = await _dc_get(f"{api}/{kind}/{did}")
        js = await _dc_get(f"{api}/{kind}/{did}/tracks", {"limit": DC_PL_MAX})
        name = a.get("title", "")
    if a.get("error"):
        raise RuntimeError(f"Deezer: {(a['error'] or {}).get('message', 'nicht gefunden')}")
    cover = a.get("cover_medium") or a.get("picture_medium") or ""
    out = [x for x in (_dc_meta_track(t.get("title"), (t.get("artist") or {}).get("name"), t.get("duration"),
                                      (t.get("album") or {}).get("cover_medium") or cover, von, "deezer") for t in (js.get("data") or [])) if x]
    return out, {"album": f"das Album {name}", "playlist": f"die Deezer-Playlist {name}", "artist": f"Musik von {name}"}[kind]


async def _dc_apple(url: str, von: str = "") -> tuple[list[dict], str]:
    """Apple Music: Titel/Album über die freie iTunes-Suche, Playlists über die Song-Links der Seite."""
    from urllib.parse import parse_qs, urlparse  # noqa: PLC0415
    u = urlparse(url)
    land = (u.path.strip("/").split("/") or ["de"])[0][:2] or "de"
    ids, name = [], ""
    i = (parse_qs(u.query).get("i") or [""])[0]
    m = _re.search(r"/(song|album|playlist|artist)/(?:[^/]+/)?((?:pl\.)?[\w.-]+)$", u.path)
    kind = m.group(1) if m else ""
    if i or kind == "song":
        ids = [i or m.group(2)]
    elif kind == "album":
        js = await _dc_get("https://itunes.apple.com/lookup", {"id": m.group(2), "entity": "song", "country": land, "limit": 200})
        res = js.get("results") or []
        name = next((r.get("collectionName") for r in res if r.get("wrapperType") == "collection"), "")
        out = [x for x in (_dc_meta_track(r.get("trackName"), r.get("artistName"), (r.get("trackTimeMillis") or 0) / 1000,
                                          r.get("artworkUrl100"), von, "apple") for r in res if r.get("wrapperType") == "track") if x]
        return out, f"das Album {name}".strip()
    elif kind == "artist":
        js = await _dc_get("https://itunes.apple.com/lookup", {"id": m.group(2), "entity": "song", "country": land, "limit": 25})
        res = js.get("results") or []
        name = next((r.get("artistName") for r in res), "")
        return [x for x in (_dc_meta_track(r.get("trackName"), r.get("artistName"), (r.get("trackTimeMillis") or 0) / 1000,
                                           r.get("artworkUrl100"), von, "apple") for r in res if r.get("wrapperType") == "track") if x], f"Musik von {name}"
    else:  # Playlist: Seite lesen, Song-IDs einsammeln
        html = (await _dc_get(url, json_=False)).text
        ids = list(dict.fromkeys(_re.findall(r"music\.apple\.com/[a-z]{2}/song/[^\"'/]*/?(\d{5,})", html)))[:200]
        mt = _re.search(r'<meta[^>]+property="og:title"[^>]+content="([^"]+)"', html)
        name = _html.unescape(mt.group(1)) if mt else ""
        if not ids:
            return await _dc_meta_link(url, von)
    out = []
    for k in range(0, len(ids), 150):
        js = await _dc_get("https://itunes.apple.com/lookup", {"id": ",".join(ids[k:k + 150]), "country": land})
        out += [x for x in (_dc_meta_track(r.get("trackName"), r.get("artistName"), (r.get("trackTimeMillis") or 0) / 1000,
                                           r.get("artworkUrl100"), von, "apple") for r in (js.get("results") or [])) if x]
    if not out:
        raise RuntimeError("Zu dem Apple-Music-Link habe ich keine Titel gefunden.")
    return out, (f"die Apple-Music-Playlist {name}" if kind == "playlist" or len(out) > 1 else out[0]["titel"])


async def _dc_meta_link(url: str, von: str = "") -> tuple[list[dict], str]:
    """Tidal, Amazon Music & Co.: Titel und Künstler aus der Seite (og:title), Ton dann über YouTube/SoundCloud."""
    html = (await _dc_get(url, json_=False)).text
    t = ""
    for pat in (r'<meta[^>]+property="og:title"[^>]+content="([^"]+)"', r'<meta[^>]+content="([^"]+)"[^>]+property="og:title"', r"<title>([^<]+)</title>"):
        mm = _re.search(pat, html, _re.I)
        if mm:
            t = _html.unescape(mm.group(1)).strip()
            break
    t = _re.sub(r"\s*[|·–-]\s*(?:TIDAL|Amazon Music|Apple Music|Qobuz|Napster).*$", "", t, flags=_re.I)
    t = _re.sub(r"^(?:Listen to|Hör dir|Höre)\s+", "", t, flags=_re.I).strip()
    if not t:
        raise RuntimeError("Zu dem Link finde ich keinen Titel. Schick mir den Liednamen.")
    x = _dc_meta_track(t, "", 0, "", von, "link")
    return [x], t


async def _dc_resolve(query: str, von: str = "", quelle: str = "") -> tuple[list[dict], str]:
    """Wunsch -> Titelliste (noch ohne Stream-Adresse; die holt _dc_stream kurz vor dem Abspielen)."""
    q = (query or "").strip().strip("<>")
    if not q:
        raise RuntimeError("Was soll ich spielen?")
    quelle = (quelle or "").lower()
    low = q.lower()
    if quelle == "spotify" or _DC_SP_URL.search(q) or _re.match(r"^(?:meine\s+)?spotify\b", low):
        q2 = _re.sub(r"^(?:meine\s+|von\s+|auf\s+)?spotify[\s:-]*(?:playlist\b)?", lambda mm: "playlist " if "playlist" in mm.group(0).lower() else "", q, flags=_re.I).strip()
        return await _dc_spotify(q2 if quelle == "spotify" or not _DC_SP_URL.search(q) else q, von)
    if _re.match(r"^https?://", q, _re.I):
        if _DC_DEEZER.search(q) or _re.search(r"deezer\.page\.link|link\.deezer\.com", q, _re.I):
            return await _dc_deezer(q, von)
        if _DC_APPLE.search(q):
            return await _dc_apple(q, von)
        if _DC_META_LINK.search(q):
            return await _dc_meta_link(q, von)
        if _re.search(r"[?&]list=|/playlist\b|/sets/|bandcamp\.com/album/|mixcloud\.com/[^/]+/playlists/", q):
            info = await asyncio.to_thread(_dc_ytdlp_info, q, True)
            ents = [e for e in (info.get("entries") or []) if e]
            out = [{"url": e.get("url") or e.get("webpage_url") or "", "titel": e.get("title") or "", "dauer": e.get("duration") or 0, "von": von} for e in ents]
            out = [t for t in out if t["url"]]
            if out:
                return out, info.get("title") or "die Playlist"
        return [{"url": q, "titel": "", "von": von}], q
    wo, q = _dc_quelle_aus_text(q, quelle)
    if wo in ("radio", "radio?"):
        st = await _dc_radio(q, von)
        if st:
            return st, st[0]["titel"]
        if wo == "radio":
            raise RuntimeError(f"Einen Radiosender „{q}“ habe ich nicht gefunden.")
        q = query.strip()
        wo = ""
    if wo == "deezer":
        js = await _dc_get("https://api.deezer.com/search", {"q": q, "limit": 1})
        t = (js.get("data") or [None])[0]
        if not t:
            raise RuntimeError(f"Auf Deezer habe ich nichts zu „{q}“ gefunden.")
        return await _dc_deezer(t.get("link") or f"https://www.deezer.com/track/{t['id']}", von)
    if wo == "apple":
        js = await _dc_get("https://itunes.apple.com/search", {"term": q, "entity": "song", "limit": 1, "country": "de"})
        r = (js.get("results") or [None])[0]
        if not r:
            raise RuntimeError(f"Auf Apple Music habe ich nichts zu „{q}“ gefunden.")
        x = _dc_meta_track(r.get("trackName"), r.get("artistName"), (r.get("trackTimeMillis") or 0) / 1000, r.get("artworkUrl100"), von, "apple")
        return [x], x["titel"]
    t = {"suche": q, "titel": q, "von": von}
    if wo in ("youtube", "soundcloud"):
        t["nur"] = wo
    return [t], q


# YouTube sperrt Rechenzentrums-IPs („Sign in to confirm you're not a bot“). Dann ohne Handarbeit weiter:
# 1) andere YouTube-Clients (der zuletzt erfolgreiche zuerst), 2) Invidious-Spiegel, die den Ton selbst weiterreichen
# (local=true, die Server-IP spricht nie mit YouTube), 3) SoundCloud (ohne DRM-Treffer).
DC_YT_CLIENTS = (("tv", "web_safari"), ("mweb",), ("android_vr",), ("tv_simply",), ("web_embedded",))
DC_INV_LISTE = "https://api.invidious.io/instances.json?sort_by=health"
DC_INV_FEST = ("https://inv.nadeko.net", "https://invidious.nerdvpn.de", "https://yewtu.be", "https://invidious.f5.si")  # Ersatz, falls die Liste fehlt
_dc_yt: dict = {"client": None, "inv": [], "inv_t": 0.0, "inv_gut": ""}
_DC_YT_ID = _re.compile(r"(?:youtube\.com/(?:watch\?(?:.*&)?v=|shorts/|live/|embed/)|youtu\.be/|music\.youtube\.com/watch\?(?:.*&)?v=)([\w-]{11})")


def _dc_yt_gesperrt(exc) -> bool:
    lo = str(exc or "").lower()
    return ("confirm you" in lo or "not a bot" in lo or "sign in" in lo or "http error 403" in lo or "http error 429" in lo
            or "requested format is not available" in lo or "po token" in lo or "unavailable" in lo and "youtube" in lo)


def _dc_info_aus(info: dict, s: str, t: dict) -> dict | None:
    if info.get("entries"):
        info = next((e for e in info["entries"] if e), None) or {}
    if not info.get("url"):
        return None
    return {"stream": info["url"], "headers": info.get("http_headers") or {}, "titel": info.get("title") or t.get("titel") or "",
            "dauer": info.get("duration") or t.get("dauer") or 0, "url": info.get("webpage_url") or s,
            "bild": info.get("thumbnail") or t.get("bild") or "", "live": bool(info.get("is_live")),
            "hls": "m3u8" in str(info.get("protocol") or "") or "/manifest/" in str(info["url"]) or ".m3u8" in str(info["url"])}


def _dc_inv_instanzen() -> list:
    if _dc_yt["inv"] and time.time() - _dc_yt["inv_t"] < 3600:
        liste = list(_dc_yt["inv"])
    else:
        liste = []
        try:
            rows = httpx.get(DC_INV_LISTE, timeout=10.0, headers={"User-Agent": "Mozilla/5.0"}).json()
            for row in rows if isinstance(rows, list) else []:
                d = row[1] if isinstance(row, list) and len(row) > 1 and isinstance(row[1], dict) else {}
                if d.get("api") and d.get("type") == "https" and d.get("uri"):
                    liste.append(str(d["uri"]).rstrip("/"))
        except Exception as exc:  # noqa: BLE001
            print(f"[Discord] Invidious-Liste: {exc!r}", flush=True)
        liste = liste or list(DC_INV_FEST)
        _dc_yt.update(inv=liste, inv_t=time.time())
    gut = _dc_yt.get("inv_gut")
    if gut in liste:
        liste.remove(gut)
        liste.insert(0, gut)
    return liste


def _dc_invidious(s: str, t: dict) -> dict | None:
    m = _DC_YT_ID.search(s or "")
    vid, q = (m.group(1) if m else ""), ("" if m else (t.get("suche") or t.get("titel") or ""))
    if not vid and not q:
        return None
    for inst in _dc_inv_instanzen()[:6]:
        try:
            with httpx.Client(timeout=8.0, follow_redirects=True, headers={"User-Agent": "Mozilla/5.0"}) as c:
                v = vid
                if not v:
                    items = [x for x in (c.get(inst + "/api/v1/search", params={"q": q, "type": "video"}).json() or [])
                             if isinstance(x, dict) and x.get("videoId")]
                    if not items:
                        continue
                    v = items[0]["videoId"]
                j = c.get(f"{inst}/api/v1/videos/{v}", params={"local": "true"}).json()
                fm = [f for f in (j.get("adaptiveFormats") or []) if str(f.get("type", "")).startswith("audio/") and f.get("url")]
                if not fm:
                    continue
                fm.sort(key=lambda f: int(f.get("bitrate") or 0), reverse=True)
                u = str(fm[0]["url"])
                if u.startswith("/"):
                    u = inst + u
                if c.get(u, headers={"Range": "bytes=0-1"}).status_code >= 400:  # liefert der Spiegel wirklich Ton?
                    continue
                _dc_yt["inv_gut"] = inst
                print(f"[Discord] YouTube über Spiegel {inst}: {j.get('title') or v}", flush=True)
                bild = next((b.get("url") for b in (j.get("videoThumbnails") or []) if b.get("quality") in ("high", "medium")), "") or ""
                return {"stream": u, "headers": {}, "titel": j.get("title") or t.get("titel") or "", "dauer": j.get("lengthSeconds") or t.get("dauer") or 0,
                        "url": f"https://www.youtube.com/watch?v={v}", "bild": (inst + bild) if bild.startswith("/") else bild or t.get("bild") or "",
                        "live": bool(j.get("liveNow")), "ueber": inst}
        except Exception as exc:  # noqa: BLE001
            print(f"[Discord] Spiegel {inst}: {str(exc)[:150]}", flush=True)
    return None


# ---- YouTube-Suche (Sven 20.12.: Suche warf 1 Min. lang „HTTP Error 403“ auf „API page“) ----
# Die Suche läuft bei yt-dlp über die YouTube-API (youtubei/v1/search). Die sperrt YouTube für Server-IPs gern eigens,
# Videos selbst gehen oft trotzdem. Ein anderer Player-Client hilft bei der Suche nicht (die Suche ist immer „web“),
# darum früher 8 sinnlose Versuche à 6 s. Jetzt: erst die Video-ID finden (API, sonst normale Ergebnis-Seite wie im
# Browser, sonst Invidious), dann nur noch das Video selbst über die gewohnten Wege holen. Gesperrte Suche wird
# 30 Min. gemerkt (gleich die Webseite) und yt-dlp sieht nach, ob es schon eine neue Version gibt.
DC_YT_SUCHE_SPERRE_S = 1800.0
_DC_YT_WEB_HEADER = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
                                   "Chrome/131.0.0.0 Safari/537.36",
                     "Accept-Language": "de-DE,de;q=0.9,en;q=0.8", "Cookie": "SOCS=CAI; CONSENT=YES+cb"}


def _dc_dauer_text(x: str) -> int:
    try:
        teile = [int(v) for v in str(x or "").strip().split(":")]
    except ValueError:
        return 0
    n = 0
    for v in teile:
        n = n * 60 + v
    return n


def _dc_yt_seite_suchen(q: str, netz: str | None = None) -> dict | None:
    """Normale Ergebnis-Seite (www.youtube.com/results) lesen, wie ein Browser: anderer Weg als die Such-API."""
    tr = httpx.HTTPTransport(local_address=netz) if netz else None
    with httpx.Client(transport=tr, timeout=10.0, follow_redirects=True, headers=_DC_YT_WEB_HEADER) as c:
        r = c.get("https://www.youtube.com/results", params={"search_query": q, "sp": "EgIQAQ=="})  # sp = nur Videos
    if r.status_code >= 400:
        raise RuntimeError(f"Ergebnis-Seite HTTP {r.status_code}")
    m = _re.search(r"(?:var ytInitialData|window\[\"ytInitialData\"\])\s*=\s*(\{.+?\});\s*</script>", r.text, _re.S)
    if not m:
        raise RuntimeError("Ergebnis-Seite ohne Treffer-Daten (Einwilligung/Bot-Seite?)")
    daten = _json.loads(m.group(1))
    stapel = [daten]
    while stapel:
        x = stapel.pop(0)
        if isinstance(x, dict):
            vr = x.get("videoRenderer")
            if isinstance(vr, dict) and vr.get("videoId"):
                titel = "".join(str(t.get("text") or "") for t in ((vr.get("title") or {}).get("runs") or []) if isinstance(t, dict))
                kanal = "".join(str(t.get("text") or "") for t in ((vr.get("ownerText") or {}).get("runs") or []) if isinstance(t, dict))
                return {"id": vr["videoId"], "titel": titel, "kanal": kanal,
                        "dauer": _dc_dauer_text((vr.get("lengthText") or {}).get("simpleText") or "")}
            stapel.extend(x.values())
        elif isinstance(x, list):
            stapel.extend(x)
    return None


def _dc_yt_inv_suchen(q: str) -> dict | None:
    for inst in _dc_inv_instanzen()[:4]:
        try:
            with httpx.Client(timeout=5.0, follow_redirects=True, headers={"User-Agent": "Mozilla/5.0"}) as c:
                r = c.get(inst + "/api/v1/search", params={"q": q, "type": "video"})
            items = [x for x in (r.json() if r.status_code < 400 else []) or [] if isinstance(x, dict) and x.get("videoId")]
            if items:
                return {"id": items[0]["videoId"], "titel": items[0].get("title") or "", "dauer": int(items[0].get("lengthSeconds") or 0)}
        except Exception as exc:  # noqa: BLE001
            print(f"[Discord] Suche über Spiegel {inst}: {str(exc)[:120]}", flush=True)
    return None


def _dc_yt_suchfehler(exc) -> bool:
    """Fehler der Such-API selbst („query … page 1: Unable to download API page“), nicht des Videos."""
    lo = str(exc or "").lower()
    return "api page" in lo and "query" in lo


def _dc_yt_suche_gesperrt() -> bool:
    return time.time() - float(_dc_yt.get("suche_sperre_t") or 0) < DC_YT_SUCHE_SPERRE_S


def _dc_yt_suche_sperren() -> None:
    if not _dc_yt_suche_gesperrt():
        print("[Discord] YouTube-Such-API sperrt diesen Server (HTTP 403). Suche 30 Min. über die Ergebnis-Seite, "
              "Videos weiter direkt.", flush=True)
    _dc_yt["suche_sperre_t"] = time.time()
    threading.Thread(target=_dc_ytdlp_frisch, args=("Suche 403",), daemon=True, name="dc-ytdlp-frisch").start()


def _dc_yt_finden(q: str) -> dict | None:
    """YouTube-Treffer ohne Such-API: Ergebnis-Seite (IPv4/IPv6), sonst Invidious. {id, titel, dauer, wie}."""
    q = (q or "").strip()
    if not q:
        return None
    gruende = []
    for netz in [_dc_yt.get("netz")] + [n for n in DC_YT_NETZE if n != _dc_yt.get("netz")]:
        try:
            tr = _dc_yt_seite_suchen(q, netz)
            return {**tr, "wie": "Ergebnis-Seite"} if tr else None
        except Exception as exc:  # noqa: BLE001
            gruende.append(f"Seite ({netz or 'Standard'}): {str(exc)[:120]}")
            if "local_address" in str(exc) or "Cannot assign" in str(exc) or "Address family" in str(exc):
                continue
            break
    tr = _dc_yt_inv_suchen(q)
    if tr:
        return {**tr, "wie": "Spiegel"}
    print(f"[Discord] YouTube-Suche ging auf keinem Weg: {' | '.join(gruende)[:300]}", flush=True)
    raise RuntimeError("YouTube-Suche ist für diesen Server gesperrt (Such-API und Ergebnis-Seite).")


def _dc_yt_suche_ersatz(t: dict) -> str:
    """Such-API gesperrt: Treffer anders finden, Video-Adresse zurück ("" = nichts gefunden). Wirft bei ganz gesperrt."""
    tr = _dc_yt_finden(t.get("suche") or t.get("titel") or "")
    if not tr:
        return ""
    print(f"[Discord] YouTube-Treffer über {tr['wie']}: {tr.get('titel') or tr['id']}", flush=True)
    return f"https://www.youtube.com/watch?v={tr['id']}"


# Heimweg: Home Assistant zuhause holt den Ton über die Heim-IP (die YouTube nicht sperrt) und reicht ihn über Jarvis
# weiter. Jarvis setzt _dc_heim_fn auf die HA-Brücke, der Botserver auf die Brücke zu Jarvis. Fällt HA aus, geht es
# ohne weiter (Spiegel, SoundCloud).
_dc_heim_fn = None


def _dc_heim(s: str, t: dict) -> dict | None:
    if not _dc_heim_fn:
        return None
    try:
        r = _dc_heim_fn(s)
    except Exception as exc:  # noqa: BLE001
        print(f"[Discord] Heimweg über Home Assistant: {str(exc)[:200]}", flush=True)
        _dc_yt["heim_fehler"] = str(exc)[:200]
        return None
    if not r or not r.get("stream"):
        return None
    _dc_yt["heim_fehler"] = ""
    print(f"[Discord] YouTube über Home Assistant zuhause: {r.get('titel') or s}", flush=True)
    return {"stream": r["stream"], "headers": {}, "titel": r.get("titel") or t.get("titel") or "", "dauer": r.get("dauer") or t.get("dauer") or 0,
            "url": r.get("url") or s, "bild": r.get("bild") or t.get("bild") or "", "live": bool(r.get("live")),
            "ueber": "Home Assistant", "heim": s, "tls_aus": bool(r.get("tls_aus"))}


# ---- YouTube autark (Sven 18.12.: Bots sollen ohne Home Assistant laufen) ----
# So machen es Lavalink/youtube-source und yt-dlp: Adresse mit Cookies + PO-Token holen, Client wechseln, bis YouTube
# den Ton wirklich liefert (kleine Probe statt blind an ffmpeg), Ton selbst in Stücken (Range) über dieselbe IP laden
# und bei 403 mitten im Titel die Adresse erneuern. IPv4/IPv6 werden beide probiert, was geht, wird gemerkt.
DC_YT_NETZE = (None, "0.0.0.0", "::")
DC_YT_SUCH_S = 45.0  # so lange darf die Suche nach einem Weg mit Ton dauern
DC_LADE_STUECK = 4 << 20  # 4 MB je Anfrage (wie yt-dlp http_chunk_size)


def _dc_ist_gv(out: dict | None) -> bool:
    """Direkte Ton-Datei bei googlevideo (nicht live, keine HLS-Liste): die lädt der eigene Lader in Stücken."""
    return bool(out) and not out.get("live") and not out.get("hls") and bool(_re.search(r"googlevideo\.com/", str(out.get("stream") or "")))


def _dc_ton_probe(out: dict, netz: str | None = None) -> int:
    """Kleine Anfrage auf die Ton-Adresse (wie ffmpeg/der Lader sie stellen): HTTP-Code, 0 = Netzfehler."""
    try:
        tr = httpx.HTTPTransport(local_address=netz) if netz else None
        with httpx.Client(transport=tr, timeout=10.0, follow_redirects=True, headers=out.get("headers") or {}) as c:
            with c.stream("GET", out["stream"], headers={"Range": "bytes=0-2047"}) as r:
                return r.status_code
    except Exception as exc:  # noqa: BLE001
        print(f"[Discord] Ton-Probe ({netz or 'Standard'}): {str(exc)[:120]}", flush=True)
        return 0


def _dc_yt_weg_laden() -> None:
    """Der zuletzt funktionierende YouTube-Weg (Client + Netz) gilt auch nach einem Neustart: sonst scheitert der erste
    Titel erst am Standard-Client („Requested format is not available“) und sucht dann bis zu einer Minute neu."""
    if _dc_yt.get("weg_geladen"):
        return
    _dc_yt["weg_geladen"] = True
    try:
        w = _kv_get("dc_yt_weg", None) or {}
        if w.get("client") and not _dc_yt.get("client"):
            _dc_yt.update(client=tuple(w["client"]), netz=w.get("netz"))
    except Exception:  # noqa: BLE001
        pass


def _dc_yt_weg_merken(cl, netz) -> None:
    _dc_yt.update(client=tuple(cl) if cl else None, netz=netz, gut_t=time.time())
    try:
        _kv_set("dc_yt_weg", {"client": list(cl) if cl else None, "netz": netz})
    except Exception:  # noqa: BLE001
        pass


def _dc_yt_ton_suchen(s: str, t: dict, ohne: tuple = ()) -> dict | None:
    """Client × Netz durchprobieren, bis YouTube dem Server echten Ton liefert. Erfolg wird gemerkt (zuerst probiert)."""
    ende = time.time() + DC_YT_SUCH_S
    netze = [_dc_yt.get("netz", None)] + [n for n in DC_YT_NETZE if n != _dc_yt.get("netz", None)]
    clients = [_dc_yt.get("client")] + [None] + [c for c in DC_YT_CLIENTS if c != _dc_yt.get("client")]
    gesehen = set(ohne)
    for netz in netze:
        for cl in clients:
            key = (netz, tuple(cl) if cl else None)
            if key in gesehen or time.time() > ende:
                continue
            gesehen.add(key)
            try:
                out = _dc_info_aus(_dc_ytdlp_info(s, clients=list(cl) if cl else None, netz=netz), s, t)
            except Exception as exc:  # noqa: BLE001
                if "source_address" in str(exc) or "Cannot assign" in str(exc) or "Address family" in str(exc):
                    break  # dieses Netz gibt es auf dem Server nicht
                if "api page" in str(exc).lower() and "query" in str(exc).lower():
                    return None  # Such-API gesperrt: anderer Player-Client ändert daran nichts
                continue
            if not out:
                continue
            if not _dc_ist_gv(out):
                return out
            code = _dc_ton_probe(out, netz)
            print(f"[Discord] YouTube-Weg {'/'.join(cl) if cl else 'Standard'} über {netz or 'Standard-Netz'}: Ton {code or 'Netzfehler'}", flush=True)
            if 200 <= code < 300:
                _dc_yt_weg_merken(cl, netz)
                return {**out, "laden": True, "netz": netz, "client": list(cl) if cl else None}
    return None


def _dc_yt_pruefen(out: dict, s: str, t: dict, client=None) -> dict | None:
    """Liefert YouTube dem Server wirklich Ton? Sonst anderen Client/anderes Netz suchen. None = auf diesem Server nicht."""
    if not _dc_ist_gv(out):
        return out
    netz = _dc_yt.get("netz", None)
    code = _dc_ton_probe(out, netz)
    if 200 <= code < 300:
        return {**out, "laden": True, "netz": netz, "client": list(client) if client else None}
    print(f"[Discord] YouTube gibt die Ton-Adresse heraus, liefert aber keinen Ton (HTTP {code or 'Netzfehler'}). Suche anderen Weg …", flush=True)
    _dc_yt_sperre(f"Ton-Adresse liefert HTTP {code or 'Netzfehler'}")
    return _dc_yt_ton_suchen(s, t, ohne=((netz, tuple(client) if client else None),))


def _dc_yt_neue_url(info: dict) -> str:
    """Für den Lader: Ton-Adresse ist abgelaufen/gesperrt (403 mitten im Titel) -> mit gleichem Client und Netz neu holen."""
    seite = info.get("url") or ""
    if not seite:
        return ""
    try:
        neu = _dc_info_aus(_dc_ytdlp_info(seite, clients=info.get("client"), netz=info.get("netz")), seite, {})
        return (neu or {}).get("stream") or ""
    except Exception as exc:  # noqa: BLE001
        print(f"[Discord] Ton-Adresse erneuern: {str(exc)[:150]}", flush=True)
        return ""


class _DcLader:
    """Lädt den Ton selbst in Stücken (Range) und reicht ihn an ffmpeg weiter, wie Lavalink. Gleiche IP wie die Abfrage,
    bei 403/410 mitten im Titel neue Adresse. Hat poll()/kill()/stdout wie ein Prozess (für den Zähler)."""

    def __init__(self, info: dict, logf):
        self.info, self.logf, self._halt, self.rc = info, logf, threading.Event(), None
        self.fertig = False  # True = Datei ist ganz angekommen (nur dann taugt sie zum Vorladen)
        r, w = os.pipe()
        self.stdout, self._w = os.fdopen(r, "rb"), os.fdopen(w, "wb", buffering=0)
        threading.Thread(target=self._lauf, daemon=True, name="dc-lader").start()

    def poll(self):
        return self.rc

    def kill(self) -> None:
        self._halt.set()

    def _log(self, text: str) -> None:
        try:
            self.logf.write((text + "\n").encode("utf-8", "replace"))
            self.logf.flush()
        except Exception:  # noqa: BLE001
            pass

    def _lauf(self) -> None:
        url, pos, gesamt, neu, fehler = self.info["stream"], 0, None, 0, 0
        try:
            pruefen = not self.info.get("tls_aus")  # Heimweg über Jarvis: eigenes Zertifikat (wie -tls_verify 0 bei ffmpeg)
            tr = httpx.HTTPTransport(local_address=self.info["netz"], verify=pruefen) if self.info.get("netz") else None
            with httpx.Client(transport=tr, verify=pruefen, timeout=60.0 if self.info.get("heim") else 20.0, follow_redirects=True, headers=self.info.get("headers") or {}) as c:
                while not self._halt.is_set() and (gesamt is None or pos < gesamt):
                    bis = pos + DC_LADE_STUECK - 1 if gesamt is None else min(pos + DC_LADE_STUECK, gesamt) - 1
                    try:
                        with c.stream("GET", url, headers={"Range": f"bytes={pos}-{bis}"}) as r:
                            if r.status_code in (401, 403, 410) and neu < 3:
                                neu += 1
                                self._log(f"Lader: HTTP {r.status_code} bei Byte {pos}, hole neue Ton-Adresse ({neu}/3)")
                                url = _dc_yt_neue_url(self.info) or url
                                continue
                            if r.status_code == 416:
                                self.fertig = pos > 0
                                break
                            if r.status_code == 200 and pos > 0:
                                self._log(f"Lader: Quelle kann nach Abbruch bei Byte {pos} nicht fortsetzen")
                                break
                            if r.status_code >= 400:
                                self._log(f"Lader: HTTP {r.status_code} bei Byte {pos} (YouTube liefert keinen Ton)")
                                break
                            m = _re.search(r"/(\d+)", r.headers.get("content-range", ""))
                            if m:
                                gesamt = int(m.group(1))
                            n = 0
                            for teil in r.iter_bytes(65536):
                                if self._halt.is_set():
                                    break
                                if pos == 0 and teil[:7] in (b"#EXTM3U", b"<!DOCTY", b"<html>\n", b"<?xml v"):
                                    self._log(f"Lader: YouTube schickt keinen Ton, sondern {teil[:7].decode('ascii', 'replace')}… ({r.headers.get('content-type', '')})")
                                    raise ValueError("kein Ton")
                                if pos == 0:  # Befund für die Konsole: was liefert YouTube wirklich?
                                    print(f"[Discord] Lader: HTTP {r.status_code}, {r.headers.get('content-type', '?')}, "
                                          f"{gesamt or '?'} Bytes, Anfang {teil[:12]!r}", flush=True)
                                self._w.write(teil)
                                n += len(teil)
                                pos += len(teil)  # sofort zählen: nach einem Abbruch mitten im Stück genau hier weiter
                            fehler = 0
                            if r.status_code == 200 and n and not self._halt.is_set():
                                self.fertig = True
                            if r.status_code == 200 or n == 0:
                                break  # ganze Datei auf einmal bekommen bzw. nichts mehr da
                    except (BrokenPipeError, ValueError):
                        break  # ffmpeg/Wiedergabe beendet
                    except httpx.HTTPError as exc:
                        fehler += 1
                        if fehler > 3:
                            self._log(f"Lader: {str(exc)[:150]}")
                            break
            if gesamt is not None and pos >= gesamt:
                self.fertig = True
        except Exception as exc:  # noqa: BLE001
            self._log(f"Lader: {str(exc)[:200]}")
        finally:
            try:
                self._w.close()
            except Exception:  # noqa: BLE001
                pass
            self.rc = 0


def _dc_yt_sperre(grund: str) -> None:
    """YouTube hat geblockt: merken (Anzeige, Hinweis „Cookies abgelaufen?“)."""
    _dc_yt["sperre"] = {"t": time.time(), "grund": str(grund)[:200], "cookies": (DC_DIR / "cookies.txt").exists(),
                        "token": bool(_dc_pot_st.get("an"))}


def _dc_yt_status() -> dict:
    ck = DC_DIR / "cookies.txt"
    sp = _dc_yt.get("sperre") or {}
    return {"cookies": ck.exists(), "cookies_t": int(ck.stat().st_mtime) if ck.exists() else 0,
            "token": bool(_dc_pot_st.get("an")), "token_fehler": _dc_pot_st.get("fehler") or "",
            "token_schritt": _dc_pot_st.get("schritt") or "",
            "client": "/".join(_dc_yt.get("client") or ()), "heim_fehler": _dc_yt.get("heim_fehler") or "",
            "sperre_t": int(sp.get("t") or 0), "sperre_mit_cookies": bool(sp.get("cookies")), "gut_t": int(_dc_yt.get("gut_t") or 0)}


def _dc_yt_frisch_gesperrt() -> bool:
    sp = _dc_yt.get("sperre") or {}
    return bool(sp.get("t")) and time.time() - float(sp["t"]) < 1800 and float(sp["t"]) > float(_dc_yt.get("gut_t") or 0)


def _dc_yt_umweg(s: str, t: dict) -> dict | None:
    """YouTube blockt: andere Clients und Netze (mit Ton-Probe), dann Invidious-Spiegel. Home Assistant erst ganz am Ende
    (Sven 18.12.: die Bots sollen autark sein, HA nur als Notfall)."""
    return _dc_yt_ton_suchen(s, t) or _dc_invidious(s, t)


def _dc_stream_sync(t: dict) -> dict:
    """Stream-Adresse holen. Suche: YouTube (bei Sperre andere Wege), sonst SoundCloud. Direkte Audio-Adressen (Radio) gehen ohne yt-dlp."""
    src = t.get("url") or ""
    if src and t.get("direkt"):
        return {"stream": src, "headers": {}, "titel": t.get("titel") or src, "dauer": 0, "url": src, "bild": t.get("bild") or "", "live": True}
    if src and _re.search(r"\.(mp3|aac|ogg|opus|m3u8?|pls|flac|wav)(\?|$)|/(stream|listen|live)\b|icecast|shoutcast|radio", src, _re.I) \
            and not _re.search(r"youtu|soundcloud|bandcamp|twitch|vimeo", src, _re.I):
        return {"stream": src, "headers": {}, "titel": t.get("titel") or src.rsplit("/", 1)[-1], "dauer": 0, "url": src}
    tries = [("", src)] if src else [("YouTube", f"ytsearch1:{t.get('suche')}"), ("SoundCloud", f"scsearch5:{t.get('suche')}")]
    if not src and t.get("nur"):
        tries = [x for x in tries if x[0].lower() == t["nur"]]
    gruende, yt_quelle = [], ""
    _dc_yt_weg_laden()
    for wo, s in tries:
        ist_yt = wo == "YouTube" or bool(_re.search(r"youtu\.?be", s, _re.I))
        yt_quelle = yt_quelle or (s if ist_yt else "")
        g = ""
        if s.startswith("ytsearch") and _dc_yt_suche_gesperrt():  # Such-API gesperrt: gar nicht erst fragen
            try:
                s = _dc_yt_suche_ersatz(t) or s
            except Exception as exc:  # noqa: BLE001
                gruende.append(f"{wo}: {str(exc)[:200]}")
                continue
        try:
            for _runde in range(2):  # 2. Runde nur, wenn die Such-API sperrt und der Treffer anders gefunden wurde
                try:
                    # SoundCloud: viele Treffer sind DRM-geschützt (Go+) -> bis zu 5 Treffer, gesperrte überspringen
                    cl = _dc_yt.get("client") if ist_yt else None
                    info = _dc_ytdlp_info(s, fehler_ueberspringen=s.startswith("scsearch"), clients=list(cl) if cl else None,
                                          netz=_dc_yt.get("netz") if ist_yt else None)
                    if s.startswith("scsearch") and "entries" in info and not any(info["entries"] or []):
                        raise RuntimeError("keine frei abspielbare Version (Treffer sind DRM-geschützt oder fehlen)")
                    out = _dc_info_aus(info, s, t)
                    if out and ist_yt:  # Adresse allein heißt nichts: liefert YouTube diesem Server auch den Ton?
                        seite = out.get("url") or s
                        out = _dc_yt_pruefen(out, seite, t, client=cl) or _dc_invidious(seite, t)
                        if out:
                            if not out.get("ueber"):
                                _dc_yt["gut_t"] = time.time()
                            return out
                        g = "YouTube findet den Titel, liefert diesem Server aber keinen Ton (alle Clients/Netze probiert)."
                    elif out:
                        return out
                    else:
                        g = "nichts gefunden" if not info else "keine Stream-Adresse"
                except Exception as exc:  # noqa: BLE001
                    if _runde == 0 and s.startswith("ytsearch") and _dc_yt_suchfehler(exc):
                        _dc_yt_suche_sperren()  # Such-API gesperrt: anderer Player-Client hilft hier nicht
                        neu = _dc_yt_suche_ersatz(t)
                        if neu:
                            s = neu
                            continue
                        g = "nichts gefunden"
                        break
                    raise
        except Exception as exc:  # noqa: BLE001
            kurz = _re.sub(r"^(ERROR:\s*)+", "", str(exc)).strip()
            if ist_yt and _dc_yt_gesperrt(exc):  # erwartet: anderer Weg folgt, nicht rot als Fehler melden
                print(f"[Discord] YouTube-Weg {'/'.join(_dc_yt.get('client') or ()) or 'Standard'} geht für diesen Titel nicht "
                      f"({kurz[:160]}). Suche anderen Weg …", flush=True)
            else:
                print(f"[Discord] yt-dlp {wo or 'Link'}: {kurz[:300]}", flush=True)
            g = _dc_grund(exc)
            if ist_yt and _dc_yt_gesperrt(exc):
                _dc_yt_sperre(g)
                out = _dc_yt_umweg(s, t)
                if out:
                    return out
                g += " Andere YouTube-Zugänge und Spiegel gingen auch nicht."
        gruende.append(f"{wo}: {g}" if wo else g)
    if yt_quelle:  # Notfall: Home Assistant zuhause (nur wenn der Server selbst gar keinen Weg findet)
        out = _dc_heim(yt_quelle, t)
        if out:
            return out
    raise _DcNichtAbspielbar(t.get("titel") or t.get("suche") or src, "; ".join(gruende))


# ---------------- Wiedergabe ----------------
def _dc_p(bid: str, gid: int) -> dict:
    p = _dc_player.get((bid, gid))
    if p is None:
        b = _dc_bot(bid) or {}
        p = {"bid": bid, "gid": gid, "queue": [], "cur": None, "loop": "aus", "vol": int(b.get("lautstaerke") or 60),
             "t0": 0.0, "pause_t": 0.0, "text_ch": 0, "kanal_name": "", "msg": None, "gen": 0}
        _dc_player[(bid, gid)] = p
    return p


# Ton-Wächter: Der Player zählt die Ton-Frames, die wirklich an Discord gehen (20 ms je Frame). Die Position im Fenster
# kommt daraus (nicht aus der Uhr), und nach DC_TON_PRUEF_S Sekunden ohne Frame gibt es einen Grund statt Stille.
DC_TON_PRUEF_S = 8.0
_DC_ZKL: dict = {}


def _dc_zaehler_kl(discord):
    kl = _DC_ZKL.get("k")
    if kl is None:
        class _DcZaehler(discord.AudioSource):
            def __init__(self, inner, start: float, log_pfad, logf, proc=None):
                self.inner, self.start, self.frames, self.log_pfad, self.logf, self.proc = inner, start, 0, log_pfad, logf, proc

            def read(self) -> bytes:
                d = self.inner.read()
                if d:
                    self.frames += 1
                return d

            def is_opus(self) -> bool:
                return self.inner.is_opus()

            @property
            def volume(self):  # nur wenn die innere Quelle Lautstärke kann (PCMVolumeTransformer)
                return self.inner.volume

            @volume.setter
            def volume(self, v):
                self.inner.volume = v

            def cleanup(self) -> None:
                # Ersatzweg (yt-dlp -> ffmpeg): erst yt-dlp beenden und den Schreib-Faden von discord.py auslaufen lassen.
                # Sonst schreibt er nach cleanup() weiter und stirbt mit „'_MissingSentinel' object has no attribute 'write'“.
                if self.proc and self.proc.poll() is None:
                    try:
                        self.proc.kill()
                    except Exception:  # noqa: BLE001
                        pass
                if self.proc:
                    th = getattr(getattr(self.inner, "original", self.inner), "_pipe_writer_thread", None)
                    if th is not None and th.is_alive():
                        th.join(2.0)
                try:
                    self.inner.cleanup()
                finally:
                    try:
                        self.logf.close()
                    except Exception:  # noqa: BLE001
                        pass
        kl = _DC_ZKL["k"] = _DcZaehler
    return kl


def _dc_pos(p: dict) -> float:
    """Wiedergabe-Position in Sekunden: aus den gesendeten Ton-Frames, sonst aus der Uhr."""
    src = p.get("_src")
    if src is not None and p.get("_src_gen") == p.get("gen"):
        return src.start + src.frames * 0.02
    if p.get("t0"):
        return max(0.0, (p.get("pause_t") or time.time()) - p["t0"])
    return 0.0


def _dc_ff_log(src) -> str:
    """Letzte Zeilen, die ffmpeg/yt-dlp für diese Wiedergabe geschrieben haben."""
    try:
        src.logf.flush()
        t = Path(src.log_pfad).read_text(encoding="utf-8", errors="replace")
    except Exception:  # noqa: BLE001
        return ""
    zeilen = [z.strip() for z in t.splitlines() if z.strip()]
    return " | ".join(zeilen[-4:])[:600]


def _dc_source(discord, info: dict, vol: int, start: float = 0.0, key: str = "x"):
    ff = _ffmpeg() or "ffmpeg"
    DC_DIR.mkdir(parents=True, exist_ok=True)
    log_pfad = DC_DIR / f"ton-{_re.sub(r'[^0-9A-Za-z_-]', '', key)[:60] or 'x'}.log"
    logf = open(log_pfad, "wb")  # noqa: SIM115 (schließt der Zähler)
    v = max(0, min(200, int(vol))) / 100
    try:
        if not discord.opus.is_loaded():
            discord.opus._load_default()
    except Exception:  # noqa: BLE001
        pass
    proc = None
    if _dc_datei_da(info) and not info.get("pipe"):  # vorgeladen: liegt schon ganz auf dem Server, startet sofort
        before = "-nostdin -hide_banner -loglevel warning" + (f" -ss {start:.1f}" if start > 1 else "")
        quelle, pipe, ss = info["datei"], False, ""
    elif info.get("laden") and not info.get("pipe"):  # YouTube: Ton selbst laden (gleiche IP, Stücke, neue Adresse bei 403)
        proc = _DcLader(info, logf)
        quelle, pipe = proc.stdout, True
        before = "-hide_banner -loglevel warning"
        ss = f" -ss {start:.1f}" if start > 1 else ""
    elif info.get("pipe"):  # Ersatzweg: yt-dlp lädt selbst (Header, Cookies, JS-Laufzeit) und reicht den Ton an ffmpeg weiter
        cmd = [_sys.executable, "-m", "yt_dlp", "-q", "--no-warnings", "--no-playlist", "-f", "bestaudio/best", "-o", "-"]
        ck = DC_DIR / "cookies.txt"
        if ck.exists():
            cmd += ["--cookies", str(ck)]
        for name, o in (_dc_js_runtimes() or {}).items():
            cmd += ["--js-runtimes", f"{name}:{o.get('path')}" if o.get("path") else name]
        proc = _subprocess.Popen(cmd + [info["pipe"]], stdout=_subprocess.PIPE, stderr=logf)
        quelle, pipe = proc.stdout, True
        before = "-hide_banner -loglevel warning"
        ss = f" -ss {start:.1f}" if start > 1 else ""
    else:
        hdr = "".join(f"{k}: {v_}\r\n" for k, v_ in (info.get("headers") or {}).items() if k.lower() in ("user-agent", "referer", "cookie", "origin"))
        before = "-nostdin -hide_banner -loglevel warning"
        if str(info["stream"]).lower().startswith("http"):
            before += " -reconnect 1 -reconnect_streamed 1 -reconnect_delay_max 5"
        if info.get("tls_aus") and str(info["stream"]).lower().startswith("https"):
            # Heimweg über Jarvis: eigenes Zertifikat bzw. IP statt Hostname -> ffmpeg würde abbrechen
            # („certificate verify failed“, Code 251). Die Brücke zu Jarvis prüft das Zertifikat genauso wenig.
            before += " -tls_verify 0"
        if start > 1:
            before += f" -ss {start:.1f}"
        if hdr:
            before += ' -headers "' + hdr.replace('"', "") + '"'
        quelle, pipe, ss = info["stream"], False, ""
    if discord.opus.is_loaded():  # Lautstärke live ändern
        inner = discord.PCMVolumeTransformer(discord.FFmpegPCMAudio(quelle, executable=ff, pipe=pipe, before_options=before,
                                                                    options="-vn" + ss, stderr=logf), volume=v)
    else:  # Ohne libopus: ffmpeg kodiert selbst (Lautstärke per Filter, Änderung startet an gleicher Stelle neu)
        inner = discord.FFmpegOpusAudio(quelle, executable=ff, pipe=pipe, before_options=before,
                                        options=f"-vn{ss} -af volume={v:.2f}", bitrate=128, stderr=logf)
    return _dc_zaehler_kl(discord)(inner, start, log_pfad, logf, proc)


class _DcKeinZutritt(RuntimeError):
    """Discord lässt den Bot nicht in den Sprachkanal (Rechte, voll, Timeout, keine Bestätigung). Nicht sofort neu versuchen."""


def _dc_kanal_hindernis(ch) -> str:
    """Gründe, aus denen Discord den Beitritt stillschweigend ignoriert (dann kommt nur eine Zeitüberschreitung)."""
    me = getattr(ch.guild, "me", None)
    if not me:
        return ""
    try:
        perms = ch.permissions_for(me)
        if not perms.view_channel or not perms.connect:
            fehlt = "Kanal ansehen" if not perms.view_channel else "Verbinden"
            return (f"Dem Bot fehlt im Sprachkanal „{ch.name}“ das Recht „{fehlt}“. In Discord: Kanal bearbeiten → Berechtigungen → "
                    f"Rolle des Bots → „Kanal ansehen“, „Verbinden“ und „Sprechen“ erlauben.")
        lim = int(getattr(ch, "user_limit", 0) or 0)
        if lim and len(getattr(ch, "members", []) or []) >= lim and not perms.move_members:
            return f"Der Sprachkanal „{ch.name}“ ist voll ({lim} Plätze). Platz frei machen oder das Limit erhöhen."
        if callable(getattr(me, "is_timed_out", None)) and me.is_timed_out():
            return "Der Bot ist auf diesem Server gerade stummgeschaltet (Timeout). In Discord den Timeout aufheben."
    except Exception:  # noqa: BLE001
        return ""
    return ""


async def _dc_rechte_reparieren(ch) -> bool:
    """Sven (18.12.): „Mach das selbst“. Fehlt dem Bot im Sprachkanal „Kanal ansehen“/„Verbinden“, gibt er sie sich selbst
    (wenn er Rechte verwalten darf), sonst ein anderer eigener Bot im selben Server, der das darf. Nur Lese-/Sprechrechte
    für genau diesen Bot in genau diesem Kanal."""
    me = getattr(getattr(ch, "guild", None), "me", None)
    me_id = getattr(me, "id", None)
    if me is None or me_id is None:
        return False
    helfer = [ch]
    for r in list(_dc_run.values()):
        cl = r.get("client")
        if not cl or getattr(getattr(cl, "user", None), "id", None) == me_id:
            continue
        try:
            c2 = cl.get_channel(ch.id)
        except Exception:  # noqa: BLE001
            c2 = None
        if c2 is not None:
            helfer.append(c2)
    for c in helfer:
        try:
            p = c.permissions_for(c.guild.me)
            if not (p.manage_roles or p.administrator):
                continue
            ziel = c.guild.get_member(me_id) or await c.guild.fetch_member(me_id)
            await c.set_permissions(ziel, view_channel=True, connect=True, speak=True,
                                    reason="Jarvis: Bot braucht Zugang zu seinem Sprachkanal")
            wer = "selbst" if c is ch else f"über {getattr(c.guild.me, 'display_name', 'anderen Bot')}"
            print(f"[Discord] Rechte im Sprachkanal „{ch.name}“ für {getattr(me, 'display_name', 'Bot')} gesetzt ({wer}).", flush=True)
            event(f"Discord: {getattr(me, 'display_name', 'Bot')} hat jetzt „Verbinden“ im Kanal {ch.name} ({wer})")
            await asyncio.sleep(1.0)
            return True
        except Exception as exc:  # noqa: BLE001
            print(f"[Discord] Rechte setzen in „{ch.name}“: {str(exc)[:150]}", flush=True)
    return False


async def _dc_verbinden(ch):
    """In den Sprachkanal: Verbindung, die nur noch halb da ist (Kanal gesetzt, aber nicht verbunden), erst ganz trennen.
    Sonst hängt move_to() in denselben Kanal bis zur Zeitüberschreitung (TimeoutError im 24/7-Kanal)."""
    _dc_voice_log()
    vc = ch.guild.voice_client
    if vc and vc.is_connected():
        if vc.channel and vc.channel.id != ch.id:
            await vc.move_to(ch)
        return vc
    grund = _dc_kanal_hindernis(ch)
    if grund and "Recht" in grund and await _dc_rechte_reparieren(ch):
        grund = _dc_kanal_hindernis(ch)
    if grund:
        raise _DcKeinZutritt(grund)
    me = getattr(ch.guild, "me", None)
    if vc:
        try:
            await vc.disconnect(force=True)
        except Exception:  # noqa: BLE001
            pass
        await asyncio.sleep(1.0)
    elif me is not None and getattr(getattr(me, "voice", None), "channel", None) is not None:
        # Discord führt den Bot noch im Kanal (alter Prozess, Neustart, Update): erst abmelden, sonst bestätigt Discord den Beitritt nicht
        try:
            await ch.guild.change_voice_state(channel=None)
        except Exception:  # noqa: BLE001
            pass
        await asyncio.sleep(1.5)
    t0 = time.time()
    try:
        return await ch.connect(self_deaf=True, timeout=30.0)
    except asyncio.TimeoutError:
        if float(_dc_js.get("v_ok") or 0) >= t0:
            raise  # Discord hat bestätigt, danach hing es (Sprachserver/UDP)
        try:
            await ch.guild.change_voice_state(channel=None)
        except Exception:  # noqa: BLE001
            pass
        lat = ""
        try:
            l_ = float(ch.guild._state._get_client().latency)
            lat = " Die Verbindung des Bots zu Discord ist gestört (keine Herzschläge)." if l_ != l_ or l_ > 5 else ""
        except Exception:  # noqa: BLE001
            pass
        raise _DcKeinZutritt(f"Discord hat den Beitritt in „{ch.name}“ nicht bestätigt.{lat} Meist fehlen dem Bot dort Rechte "
                             "(„Kanal ansehen“, „Verbinden“) oder der Kanal ist gesperrt.") from None


def _dc_vgrund(exc: BaseException) -> str:
    if isinstance(exc, _DcKeinZutritt):
        return str(exc)
    if isinstance(exc, asyncio.TimeoutError):
        return ("Zeitüberschreitung beim Sprachserver: Discord hat den Beitritt bestätigt, aber der Sprachserver antwortet nicht "
                "(UDP gesperrt? Firewall des Servers muss ausgehendes UDP erlauben). Genaueres in den Zeilen [Discord-Ton].")
    return str(exc)[:200] or repr(exc)


def _dc_voice_log() -> None:
    """Meldungen der Sprachverbindung von discord.py (Schließ-Codes, Wiederverbinden) in der Konsole zeigen."""
    if _dc_js.get("vlog"):
        return
    _dc_js["vlog"] = True
    import logging as _logging  # noqa: PLC0415
    hd = _logging.StreamHandler(_sys.stdout)
    hd.setFormatter(_logging.Formatter("[Discord-Ton] %(message)s"))

    def _merken(rec) -> bool:  # „Voice handshake complete“: Discord hat den Beitritt bestätigt (sonst: Rechte/Gateway)
        if "handshake complete" in str(getattr(rec, "msg", "")):
            _dc_js["v_ok"] = time.time()
        return True

    hd.addFilter(_merken)
    for name in ("discord.voice_state", "discord.voice_client", "discord.player"):
        lg = _logging.getLogger(name)
        lg.setLevel(_logging.INFO)
        lg.addHandler(hd)
        lg.propagate = False


def _dc_sprech_hinweis(g, ch) -> str:
    """Discord-seitige Gründe, warum man den Bot nicht hört (Recht „Sprechen“, Server-Stumm, Stage-Zuhörer)."""
    me = getattr(g, "me", None)
    if not me or not ch:
        return ""
    try:
        perms = ch.permissions_for(me)
        if not perms.speak:
            return (f"Mir fehlt im Sprachkanal „{ch.name}“ das Recht „Sprechen“. In Discord: Kanal → Kanal bearbeiten → "
                    "Berechtigungen → Rolle des Bots → „Sprechen“ erlauben.")
    except Exception:  # noqa: BLE001
        pass
    vs = getattr(me, "voice", None)
    if vs and getattr(vs, "mute", False):
        return "Ich bin auf dem Server stummgeschaltet. In Discord: Rechtsklick auf den Bot → „Server-Stummschaltung“ aufheben."
    if vs and getattr(vs, "suppress", False):
        return f"„{ch.name}“ ist eine Stage und ich bin nur Zuhörer. In Discord: den Bot zum Sprecher machen."
    return ""


async def _dc_sprechen_lassen(g, ch) -> None:
    """In einer Stage selbst Sprecher werden (geht, wenn der Bot „Mitglieder stummschalten“ darf)."""
    me = getattr(g, "me", None)
    vs = getattr(me, "voice", None) if me else None
    if vs and getattr(vs, "suppress", False):
        try:
            await me.edit(suppress=False)
        except Exception:  # noqa: BLE001
            try:
                await me.request_to_speak()
            except Exception:  # noqa: BLE001
                pass


DC_TON_PRUEF_PIPE_S = 25.0  # yt-dlp fragt selbst noch einmal ab (JS-Prüfung, PO-Token): mehr Zeit als ffmpeg direkt
DC_TON_PRUEF_HEIM_S = 40.0  # Heimweg: HA lädt den Titel erst zuhause (notfalls ganz), dann kommt der Ton


async def _dc_ton_waechter(p: dict, gen: int, src, info: dict, versuch: int, sofort: bool = False) -> None:
    warte = 0.0 if sofort else DC_TON_PRUEF_HEIM_S if info.get("ueber") == "Home Assistant" \
        else DC_TON_PRUEF_PIPE_S if info.get("pipe") or info.get("laden") else DC_TON_PRUEF_S
    for _ in range(int(warte / 2)):  # früher fertig, sobald Ton fließt
        await asyncio.sleep(min(2.0, warte))
        if src.frames or p.get("gen") != gen:
            break
    else:
        await asyncio.sleep(max(0.0, warte - 2.0 * int(warte / 2)))
    if p.get("gen") != gen or p.get("pause_t"):
        return
    cl = (_dc_run.get(p["bid"]) or {}).get("client")
    g = cl.get_guild(p["gid"]) if cl else None
    vc = g.voice_client if g else None
    if not vc or not vc.is_connected() or vc.is_paused():
        return
    if src.frames:
        p["_fehl_folge"] = 0  # Ton fließt: Fehlerserie vorbei
    if sofort and src.frames:
        return
    if sofort and getattr(src, "_gemeldet", False):
        return
    cur = p.get("cur") or {}
    titel = cur.get("titel") or cur.get("suche") or "dieser Titel"
    if not src.frames:
        src._gemeldet = True
        log = _dc_ff_log(src)
        print(f"[Discord] Kein Ton nach {warte:.0f} s ({titel}, {info.get('ueber') or ('yt-dlp direkt' if info.get('pipe') else 'eigener Lader' if info.get('laden') else 'direkt')}): "
              f"{log or 'ffmpeg meldet nichts'}", flush=True)
        seite = cur.get("url") or ""
        weg = info.get("ueber") or ("yt-dlp direkt" if info.get("pipe") else "YouTube (eigener Lader)" if info.get("laden") else "YouTube direkt" if _re.search(r"googlevideo", str(info.get("stream") or "")) else "")
        if info.get("ueber") == "Home Assistant":
            _dc_yt["heim_fehler"] = "Home Assistant hat keinen Ton geliefert"
        ist_yt = bool(_re.search(r"youtu\.?be", seite, _re.I))
        if ist_yt and _re.search(r"googlevideo|\b403\b", log or "") and info.get("ueber") != "Home Assistant":
            _dc_yt_sperre("YouTube liefert dem Server keinen Ton (HTTP 403)")  # nächste Titel: Weg mit Ton-Probe suchen
        if seite.startswith("http") and not info.get("live") and not cur.get("direkt"):
            basis = {k: v for k, v in info.items() if k not in ("ueber", "heim", "_benutzt", "pipe", "tls_aus", "laden", "datei")}
            basis["_heim_versucht"] = bool(info.get("_heim_versucht") or info.get("ueber") == "Home Assistant")
            basis["_pipe_versucht"] = bool(info.get("_pipe_versucht") or info.get("pipe"))
            basis["_sc_versucht"] = bool(info.get("_sc_versucht") or "soundcloud" in seite)
            # Reihenfolge (Sven 18.12.: autark, HA nur Notfall): 1. yt-dlp lädt selbst, 2. gleicher Titel von SoundCloud,
            # 3. Home Assistant zuhause
            if not basis["_pipe_versucht"]:
                basis["_pipe_versucht"] = True
                await _dc_say(p, f"🔇 Bei „{titel}“ kommt kein Ton an{' über ' + weg if weg else ''}, ich versuche es auf einem anderen Weg …")
                await _dc_start_source(p, vc, {**basis, "pipe": seite}, src.start, versuch=versuch + 1)
                return
            such = cur.get("suche") or (f"{cur.get('titel')}" if cur.get("spotify") or cur.get("meta") else "")
            if ist_yt and such and not basis["_sc_versucht"]:
                basis["_sc_versucht"] = True
                try:
                    sc = await asyncio.to_thread(_dc_stream_sync, {"suche": such, "nur": "soundcloud", "titel": titel})
                except Exception as exc:  # noqa: BLE001
                    print(f"[Discord] SoundCloud statt YouTube: {str(exc)[:150]}", flush=True)
                    sc = None
                if p.get("gen") != gen:
                    return
                if sc:
                    await _dc_say(p, f"🔁 YouTube liefert „{titel}“ gerade nicht, ich spiele ihn von SoundCloud.")
                    await _dc_start_source(p, vc, {**basis, **sc, "ueber": "SoundCloud"}, 0.0, versuch=versuch + 1)
                    return
            if ist_yt and not basis["_heim_versucht"]:
                heim = await asyncio.to_thread(_dc_heim, seite, cur)
                basis["_heim_versucht"] = True
                if p.get("gen") != gen:  # inzwischen übersprungen/gestoppt
                    return
                if heim:
                    await _dc_say(p, f"🔇 Bei „{titel}“ kommt {'über ' + weg + ' ' if weg else ''}kein Ton an, Notfall: ich hole ihn über Home Assistant zuhause …")
                    await _dc_start_source(p, vc, {**basis, **heim}, src.start, versuch=versuch + 1)
                    return
        grund = _dc_grund(log) if log else (f"Über {weg} kam kein Ton an." if weg else "ffmpeg bekommt keine Daten von der Quelle.")
        p["fehler"] = f"Kein Ton: {grund}"
        await _dc_say(p, f"🔇 Kein Ton bei „{titel}“ – Grund: {grund} Der Titel bleibt in der Liste (hinten), ich nehme den nächsten.")
        p["_skip"] = True
        p["_hinten"] = True  # Sven (18.12.): Titel ohne Ton nicht aus der Playlist verlieren
        p["_fehl_folge"] = int(p.get("_fehl_folge") or 0) + 1
        if sofort or not (vc.is_playing() or vc.is_paused()):
            await _dc_play_next(p)  # Quelle ist schon zu Ende: after() kommt nicht mehr
        else:
            vc.stop()  # after() startet den nächsten Titel
        return
    hin = _dc_sprech_hinweis(g, vc.channel)
    if hin:
        p["fehler"] = hin
        print(f"[Discord] Ton läuft, aber: {hin}", flush=True)
        await _dc_say(p, f"🔇 {hin}")


DC_FEHL_STOPP = 3  # so viele Titel hintereinander ohne Ton: anhalten, Liste behalten


async def _dc_pause_fehler(p: dict, vc) -> None:
    """Mehrere Titel hintereinander ohne Ton: anhalten statt die Liste leer zu spielen. Die Warteschlange bleibt ganz."""
    p["cur"] = None
    p["_fehl_folge"] = 0  # „Nächster“ oder /play startet wieder 3 Versuche
    grund = p.get("fehler") or "unbekannt"
    p["fehler"] = f"Angehalten: {DC_FEHL_STOPP} Titel hintereinander ohne Ton. Letzter Grund: {grund}"
    try:
        if vc and (vc.is_playing() or vc.is_paused()):
            p["gen"] += 1
            vc.stop()
    except Exception:  # noqa: BLE001
        pass
    print(f"[Discord] {p['fehler']} ({len(p['queue'])} Titel bleiben in der Liste)", flush=True)
    await _dc_say(p, f"⏸️ {DC_FEHL_STOPP} Titel hintereinander ohne Ton, ich halte an. Die Liste bleibt ({len(p['queue'])} Titel). "
                     f"Letzter Grund: {str(grund)[:300]} Mit ⏭️ oder /play geht es weiter.")


DC_VORAB_MAX_S = 1200.0  # vorab geholte YouTube-Adressen gelten Stunden, sicherheitshalber nach 20 Min neu holen
DC_VORAB_ANZAHL = 2  # so viele Titel im Voraus
DC_VORAB_MB = 200  # größere Dateien nicht vorladen (nur die Adresse)
DC_VORAB_DAUER = 3 * 3600  # längere Titel nicht vorladen; ohne Dauer (Radio, Live) nie
DC_VORAB_TAKT_S = 5.0
_dc_vorab_aktiv: set = set()  # Dateien, die gerade geladen werden


def _dc_datei_da(info: dict | None) -> bool:
    d = (info or {}).get("datei")
    return bool(d) and os.path.exists(d)


def _dc_ton_laden(info: dict, halt: threading.Event) -> str:
    """Ganzen Titel auf den Server laden (Sven 22.12.: nächster Titel lädt sonst erst, wenn er dran ist). "" = nicht möglich."""
    dauer = float(info.get("dauer") or 0)
    if info.get("live") or info.get("hls") or not 0 < dauer <= DC_VORAB_DAUER or not str(info.get("stream") or "").startswith("http"):
        return ""
    ordner = DC_DIR / "vorab"
    ordner.mkdir(parents=True, exist_ok=True)
    ziel = ordner / f"{_secrets.token_hex(8)}.ton"
    _dc_vorab_aktiv.add(ziel.name)
    if info.get("heim"):
        info["_benutzt"] = True  # Adresse gilt nur einmal: ohne fertige Datei holt der Start eine neue
    lader, n, ok = None, 0, False
    try:
        with open(str(ziel) + ".log", "wb") as logf, open(ziel, "wb") as f:
            lader = _DcLader(info, logf)
            while not halt.is_set() and n <= DC_VORAB_MB << 20:
                teil = lader.stdout.read1(65536)
                if not teil:
                    break
                f.write(teil)
                n += len(teil)
            ok = lader.fertig and n > 0
            lader.kill()
            lader.stdout.close()
        if ok:
            print(f"[Discord] Vorgeladen: {info.get('titel') or '?'} ({n / 1048576:.1f} MB)", flush=True)
        elif not halt.is_set():
            grund = Path(str(ziel) + ".log").read_text(encoding="utf-8", errors="replace").strip()[-200:]
            print(f"[Discord] Vorladen ging nicht ganz ({info.get('titel') or '?'}): {grund or f'nach {n} Bytes beendet'}", flush=True)
    except Exception as exc:  # noqa: BLE001
        ok = False
        print(f"[Discord] Vorladen: {str(exc)[:200]}", flush=True)
    finally:
        for d in [str(ziel) + ".log"] + ([] if ok else [str(ziel)]):
            try:
                os.unlink(d)
            except OSError:
                pass
        _dc_vorab_aktiv.discard(ziel.name)
    return str(ziel) if ok else ""


async def _dc_vorab_datei(f, halt: threading.Event) -> None:
    """Nach der Adresse gleich den Ton holen. Eigener Daemon-Faden: hält das Beenden des Servers nicht auf."""
    try:
        info = await asyncio.shield(f)
    except Exception:  # noqa: BLE001
        return
    if not isinstance(info, dict) or halt.is_set():
        return
    erg: dict = {}
    th = threading.Thread(target=lambda: erg.update(d=_dc_ton_laden(info, halt)), daemon=True, name="dc-vorladen")
    th.start()
    while th.is_alive():
        await asyncio.sleep(0.1)
    if erg.get("d"):
        info["datei"] = erg["d"]


def _dc_vorab_titel(p: dict) -> list:
    """Titel, die als Nächstes drankommen (auch bei Wiederholen)."""
    q, cur, loop = list((p.get("queue") or [])[:DC_VORAB_ANZAHL]), p.get("cur"), p.get("loop")
    if cur and loop == "titel":
        q = [cur] + q
    elif cur and loop == "liste":
        q.append(cur)
    return [t for i, t in enumerate(q[:DC_VORAB_ANZAHL]) if not any(t is x for x in q[:i])]


def _dc_vorladen(p: dict) -> None:
    """Nächste Titel laden, während der aktuelle läuft: erst die Adresse, dann den ganzen Ton. Immer einer nach dem anderen."""
    if p.get("cur") and not p.get("_vorab_wache"):
        p["_vorab_wache"] = asyncio.ensure_future(_dc_vorab_wache(p))
    for t in _dc_vorab_titel(p):
        if t.get("direkt") or _dc_datei_da(t.get("_info")):
            continue
        f, d = t.get("_vorab_f"), t.get("_vorab_d")
        if f is not None:
            if not f.done() or (d is not None and not d.done()):
                return  # erst diesen fertig laden
            if not f.cancelled() and not f.exception():
                if _dc_datei_da(f.result()) or time.time() - float(t.get("_vorab_t") or 0) < DC_VORAB_MAX_S - 60:
                    continue
            elif time.time() - float(t.get("_vorab_t") or 0) < 60:  # fehlgeschlagen: nach einer Minute noch einmal
                continue
        if time.time() - float(t.get("_vorab_fehl") or 0) < 60:
            continue
        t["_vorab_t"], t["_vorab_halt"] = time.time(), threading.Event()
        f = t["_vorab_f"] = asyncio.ensure_future(asyncio.to_thread(_dc_stream_sync, t))
        f.add_done_callback(lambda x: x.cancelled() or x.exception())  # nie abgeholt (Titel entfernt): Fehler nicht als Warnung melden
        t["_vorab_d"] = asyncio.ensure_future(_dc_vorab_datei(f, t["_vorab_halt"]))
        return


async def _dc_vorab_wache(p: dict) -> None:
    """Solange Musik läuft: Liste geändert, Playlist nachgeladen, Adresse abgelaufen, Vorladen gescheitert -> nachholen."""
    try:
        while p.get("cur") and any(x is p for x in _dc_player.values()):
            await asyncio.sleep(DC_VORAB_TAKT_S)
            try:
                _dc_vorladen(p)
                await asyncio.to_thread(_dc_vorab_putzen)
            except Exception as exc:  # noqa: BLE001
                print(f"[Discord] Vorladen: {exc!r}", flush=True)
    finally:
        p["_vorab_wache"] = None


def _dc_vorab_putzen() -> None:
    """Vorgeladene Dateien löschen, die kein Player bald braucht (auch Reste vom letzten Lauf)."""
    ordner = DC_DIR / "vorab"
    if not ordner.is_dir():
        return
    behalten = set(_dc_vorab_aktiv)
    for p in list(_dc_player.values()):
        for t in [p.get("cur") or {}, *(p.get("queue") or [])[:DC_VORAB_ANZAHL + 2], *(p.get("verlauf") or [])[-2:]]:
            f = t.get("_vorab_f")
            erg = f.result() if f is not None and f.done() and not f.cancelled() and not f.exception() else None
            for info in (t.get("_info"), erg):
                if isinstance(info, dict) and info.get("datei"):
                    behalten.add(os.path.basename(info["datei"]))
    for d in ordner.iterdir():
        try:
            if d.name not in behalten and d.name.removesuffix(".log") not in behalten and time.time() - d.stat().st_mtime > 60:
                d.unlink()
        except OSError:  # noch offen (Windows) oder schon weg
            pass


async def _dc_vorab_holen(t: dict):
    """Vorgeladenen Titel nehmen (läuft das Holen der Adresse noch: darauf warten statt doppelt holen). None = selbst holen."""
    f, d, halt = t.pop("_vorab_f", None), t.pop("_vorab_d", None), t.pop("_vorab_halt", None)
    ts = float(t.pop("_vorab_t", 0) or 0)
    if _dc_datei_da(t.get("_info")):  # Wiederholen/Zurück: liegt noch auf dem Server
        if halt:
            halt.set()
        return t["_info"]
    if f is None:
        return None
    try:
        info = await f
    except Exception:  # noqa: BLE001
        t["_vorab_fehl"] = time.time()
        return None
    if not isinstance(info, dict):
        return None
    if info.get("heim") and d is not None and not d.done():  # Heimweg ist langsam: laufendes Laden abwarten statt neu anfangen
        await asyncio.wait([d], timeout=30.0)
    if _dc_datei_da(info):
        return info
    if halt:
        halt.set()  # noch nicht ganz da: direkt abspielen, nicht doppelt laden
    if time.time() - ts > DC_VORAB_MAX_S or info.get("heim") or info.get("live"):
        return None
    return info


async def _dc_play_next(p: dict, nachricht: bool = True) -> None:
    """Nächsten Titel der Warteschlange starten (oder denselben bei 'titel', hinten anstellen bei 'liste')."""
    r = _dc_run.get(p["bid"]) or {}
    cl = r.get("client")
    g = cl.get_guild(p["gid"]) if cl else None
    vc = g.voice_client if g else None
    if not vc or not vc.is_connected():
        p["cur"] = None
        return
    prev = p.get("cur")
    hinten = p.pop("_hinten", False)
    if p.pop("_zurueck", False):  # „Zurück“: aktueller Titel steht schon wieder vorne in der Warteschlange
        prev = None
    elif prev:
        p.setdefault("verlauf", []).append(prev)
        del p["verlauf"][:-20]
    if prev and p.get("loop") == "titel" and not p.get("_skip"):
        p["queue"].insert(0, prev)
    elif prev and p.get("loop") == "liste":
        p["queue"].append(prev)
    elif prev and hinten:  # kein Ton: Titel nicht verlieren, hinten wieder anstellen
        prev["fehl"] = int(prev.get("fehl") or 0) + 1
        p["queue"].append(prev)
    p["_skip"] = False
    fehlversuche = int(p.get("_fehl_folge") or 0)
    if fehlversuche >= DC_FEHL_STOPP and p["queue"]:
        await _dc_pause_fehler(p, vc)
        return
    p["fehler"] = ""
    while p["queue"]:
        t = p["queue"].pop(0)
        try:
            info = await _dc_vorab_holen(t) or await asyncio.to_thread(_dc_stream_sync, t)
            t.update(titel=t.get("titel") if (t.get("spotify") or t.get("meta") or t.get("direkt")) else (info.get("titel") or t.get("titel")), dauer=info.get("dauer") or t.get("dauer"),
                     url=info.get("url") or t.get("url"), bild=t.get("bild") or info.get("bild") or "")
            t["_info"] = info
            p["cur"], p["t0"], p["pause_t"] = t, time.time(), 0.0
            await _dc_start_source(p, vc, info, 0.0)
        except Exception as exc:  # noqa: BLE001
            p["cur"] = None
            grund = exc.grund if isinstance(exc, _DcNichtAbspielbar) else _dc_grund(exc)
            msg = str(exc) if isinstance(exc, _DcNichtAbspielbar) else f"Nicht abspielbar: {t.get('titel') or t.get('suche') or ''} – Grund: {grund}"
            p["fehler"] = grund
            print(f"[Discord] {msg}", flush=True)
            fehlversuche += 1
            p["_fehl_folge"] = fehlversuche
            t["fehl"] = int(t.get("fehl") or 0) + 1
            t.pop("_info", None)
            p["queue"].append(t)  # Sven (18.12.): nicht abspielbare Titel bleiben in der Playlist (hinten)
            await _dc_say(p, f"⚠️ {msg[:400]}")
            if fehlversuche >= DC_FEHL_STOPP:  # Ursache liegt am Server (z. B. YouTube blockt): nicht endlos im Kreis probieren
                await _dc_pause_fehler(p, vc)
                return
            continue
        _dc_vorladen(p)
        if nachricht:
            await _dc_np_msg(p)
        event(f"Discord: {t.get('titel')} auf {(_dc_bot(p['bid']) or {}).get('name', 'Bot')}")
        return
    p["cur"] = None
    if not p.get("fehler"):
        await _dc_say(p, "Warteschlange ist leer. Sag `/play` für mehr Musik.")


async def _dc_start_source(p: dict, vc, info: dict, start: float, versuch: int = 0) -> None:
    discord = _dc_lib()
    p["gen"] += 1
    gen = p["gen"]
    loop = asyncio.get_running_loop()

    def _after(err):
        if err:
            print(f"[Discord] Wiedergabe: {err!r}", flush=True)
        if p["gen"] != gen:  # schon ein anderer Titel/Neustart dran
            return
        if not src.frames and not getattr(src, "_gemeldet", False):  # sofort zu Ende, ohne Ton: nicht still weiter, sondern Ersatzweg/Grund
            loop.call_soon_threadsafe(lambda: asyncio.ensure_future(_dc_ton_waechter(p, gen, src, info, versuch, sofort=True)))
            return
        loop.call_soon_threadsafe(lambda: asyncio.ensure_future(_dc_play_next(p)))

    if vc.is_playing() or vc.is_paused():
        p["gen"] += 1  # altes after() soll nichts mehr starten
        gen = p["gen"]
        vc.stop()
    if info.get("heim") and not _dc_datei_da(info):
        if info.get("_benutzt"):
            neu = await asyncio.to_thread(_dc_heim, info["heim"], {})
            if neu:
                info["stream"] = neu["stream"]
        info["_benutzt"] = True
    src = _dc_source(discord, info, p["vol"], start, key=f"{p['bid']}-{p['gid']}")
    p["_src"], p["_src_gen"] = src, gen
    vc.play(src, after=_after)
    asyncio.ensure_future(_dc_ton_waechter(p, gen, src, info, versuch))
    asyncio.ensure_future(_dc_dave_pruefen(vc))


DC_DAVE_PRUEF_S = 6.0


def _dc_dave_stand(vc) -> dict:
    """Stand der Ende-zu-Ende-Verschlüsselung (DAVE) dieser Sprachverbindung."""
    c = getattr(vc, "_connection", None)
    v = int(getattr(c, "dave_protocol_version", 0) or 0)
    return {"version": v, "bereit": (not v) or bool(getattr(c, "can_encrypt", False)),
            "verbunden": bool(getattr(vc, "is_connected", lambda: False)())}


async def _dc_dave_pruefen(vc) -> None:
    """Ein paar Sekunden nach dem Start: kann discord.py den Ton verschlüsseln? Sonst verwirft Discord ihn still."""
    await asyncio.sleep(DC_DAVE_PRUEF_S)
    try:
        st = _dc_dave_stand(vc)
        if not st["verbunden"] or st["bereit"]:
            return
        try:
            import importlib.metadata as _md  # noqa: PLC0415
            dv = _md.version("davey")
        except Exception:  # noqa: BLE001
            dv = "?"
        print(f"[Discord-Ton] Verschlüsselung (DAVE v{st['version']}) ist nach {DC_DAVE_PRUEF_S:.0f} s nicht bereit: Discord verwirft "
              f"den Ton (davey {dv}). Der Botserver stellt davey beim nächsten Start auf {DC_DAVEY} um.", flush=True)
        _dc_davey_st.pop("ok", None)
        await asyncio.to_thread(_dc_davey_passend)
    except Exception as exc:  # noqa: BLE001
        print(f"[Discord-Ton] DAVE prüfen: {exc!r}", flush=True)


async def _dc_say(p: dict, text: str):
    try:
        cl = (_dc_run.get(p["bid"]) or {}).get("client")
        ch = cl.get_channel(p.get("text_ch")) if cl and p.get("text_ch") else None
        if ch:
            return await ch.send(text[:1990])
    except Exception as exc:  # noqa: BLE001
        print(f"[Discord] Senden: {exc!r}", flush=True)
    return None


def _dc_embed(discord, p: dict):
    cur = p.get("cur") or {}
    e = discord.Embed(title=(cur.get("titel") or "—")[:250], url=cur.get("url") or None, color=0x3FB6FF,
                      description=("🟢 Spotify-Titel (über YouTube gespielt)\n" if cur.get("spotify") else
                                   f"🎧 {_DC_META_NAME.get(cur.get('meta'), 'Link')}-Titel (über YouTube gespielt)\n" if cur.get("meta") else
                                   "📻 Webradio\n" if cur.get("direkt") else "") + (f"Länge {_dc_fmt_t(cur.get('dauer'))}" if cur.get("dauer") else "Live"))
    if cur.get("bild"):
        e.set_thumbnail(url=cur["bild"])
    q = p.get("queue") or []
    if q:
        e.add_field(name=f"Als Nächstes ({len(q)})", value="\n".join(f"{i + 1}. {(t.get('titel') or t.get('suche') or '')[:60]}" for i, t in enumerate(q[:5]))[:1000], inline=False)
    e.set_footer(text=f"🔊 {p.get('vol')} %  ·  🔁 {p.get('loop')}" + (f"  ·  gewünscht von {cur.get('von')}" if cur.get("von") else ""))
    return e


def _dc_buttons(discord, p: dict):
    v = discord.ui.View(timeout=None)
    for emoji, aktion in (("⏮️", "zurueck"), ("⏯️", "pause_weiter"), ("⏭️", "skip"), ("⏹️", "stop"), ("🔀", "zufall"), ("🔁", "wiederholen")):
        b = discord.ui.Button(emoji=emoji, style=discord.ButtonStyle.secondary)

        async def cb(inter, _a=aktion):
            b_ = _dc_bot(p["bid"]) or {}
            if _dc_stufe(b_, inter.user, "musik") < 2:
                return await inter.response.send_message("Musik steuern darf deine Gruppe nicht.", ephemeral=True)
            await inter.response.defer()
            r = await dc_control(p["bid"], _a, gid=p["gid"], von=inter.user.display_name)
            try:
                if _a in ("skip", "stop"):
                    await inter.message.edit(view=None)
                else:
                    await inter.message.edit(embed=_dc_embed(discord, p), view=_dc_buttons(discord, p))
            except Exception:  # noqa: BLE001
                pass
            if r.get("fehler"):
                await inter.followup.send(r["fehler"], ephemeral=True)
        b.callback = cb
        v.add_item(b)
    return v


async def _dc_np_msg(p: dict) -> None:
    try:
        discord = _dc_lib()
        cl = (_dc_run.get(p["bid"]) or {}).get("client")
        ch = cl.get_channel(p.get("text_ch")) if cl and p.get("text_ch") else None
        if not ch:
            return
        old = p.get("msg")
        p["msg"] = await ch.send(content="🎶 **Jetzt läuft**", embed=_dc_embed(discord, p), view=_dc_buttons(discord, p))
        if old:
            try:
                await old.edit(view=None)
            except Exception:  # noqa: BLE001
                pass
    except Exception as exc:  # noqa: BLE001
        print(f"[Discord] Jetzt-läuft: {exc!r}", flush=True)


def _dc_owner_voice(cl) -> tuple | None:
    """Sprachkanal, in dem ein Besitzer gerade ist: (guild, channel)."""
    ids = {int(o["id"]) for o in _dc_owners() if str(o["id"]).isdigit()}
    for g in cl.guilds:
        for ch in g.voice_channels:
            if ids & set((getattr(ch, "voice_states", {}) or {}).keys()):
                return g, ch
    return None


def _dc_pick_channel(b: dict, cl, server: str = "", kanal: str = "", member=None) -> tuple:
    """Wohin spielen? Wer fragt (Discord) > genannter Kanal > Kanal des Besitzers > Standard > schon verbunden > Kanal mit Leuten."""
    if member is not None and getattr(member, "voice", None) and member.voice.channel:
        return member.guild, member.voice.channel
    guilds = list(cl.guilds)
    if server:
        gs = [g for g in guilds if _pc_norm(server) in _pc_norm(g.name)] or [_pc_best(server, [(g.name, g) for g in guilds])]
        guilds = [g for g in gs if g] or guilds
    if kanal:
        chs = [(c.name, c) for g in guilds for c in g.voice_channels]
        c = _pc_best(kanal, chs) if chs else None
        if c:
            return c.guild, c
    ow = _dc_owner_voice(cl)
    if ow and (not server or ow[0] in guilds):
        return ow
    std = str(b.get("standard_kanal") or "")
    for g in guilds:
        for c in g.voice_channels:
            if str(c.id) == std:
                return g, c
    for g in guilds:
        if g.voice_client and g.voice_client.channel:
            return g, g.voice_client.channel
    for g in guilds:
        for c in g.voice_channels:
            if any(not (getattr(m, "bot", False)) for m in c.members) or (getattr(c, "voice_states", {}) or {}):
                return g, c
    for g in guilds:
        if g.voice_channels:
            return g, g.voice_channels[0]
    return None, None


def _dc_text_for(g, vc_channel=None, prefer: int = 0):
    """Textkanal für Meldungen: gewünschter > Sprachkanal-Chat > Systemkanal > erster beschreibbarer."""
    if prefer:
        c = g.get_channel(prefer)
        if c:
            return c
    if vc_channel is not None and hasattr(vc_channel, "send"):
        return vc_channel
    me = g.me
    for c in [g.system_channel, *g.text_channels]:
        if c and (me is None or c.permissions_for(me).send_messages):
            return c
    return None


async def _dc_nachladen(p: dict, lid: str, rest: dict, von: str, anker: dict | None, was: str) -> None:
    """Restliche Seiten einer langen Spotify-Playlist laden und hinter dem letzten schon geladenen Titel einreihen."""
    path, off, total = rest["path"], int(rest["off"]), int(rest["total"])
    neu_n = 0
    try:
        while off < total and p.get("laden_id") == lid:
            j = await _sp("GET", path, params={"limit": 50, "offset": off}) or {}
            its = j.get("items") or []
            if not its:
                break
            off += len(its)
            neu = [x for x in (_dc_track_sp((i or {}).get("item") or (i or {}).get("track"), von) for i in its
                               if isinstance((i or {}).get("item") or (i or {}).get("track"), dict)) if x]
            if p.get("laden_id") != lid:
                return
            q = p["queue"]
            at = next((k + 1 for k in range(len(q) - 1, -1, -1) if q[k] is anker), len(q))
            q[at:at] = neu
            if neu:
                anker = neu[-1]
            neu_n += len(neu)
            p["laden"] = {"was": was, "n": p["laden"]["n"] + len(neu), "gesamt": total}
    except Exception as exc:  # noqa: BLE001
        print(f"[Discord] Playlist nachladen: {exc!r}", flush=True)
        if p.get("laden_id") == lid:
            await _dc_say(p, f"⚠️ Den Rest von {was} konnte ich nicht laden: {str(exc)[:200]}")
    finally:
        if p.get("laden_id") == lid:
            p["laden"], p["laden_id"] = None, None
            if neu_n:
                await _dc_say(p, f"📃 {was[:1].upper() + was[1:]} ist ganz geladen ({len(p['queue'])} Titel in der Warteschlange).")
                if p.get("msg"):
                    try:
                        await p["msg"].edit(embed=_dc_embed(_dc_lib(), p), view=_dc_buttons(_dc_lib(), p))
                    except Exception:  # noqa: BLE001
                        pass


# Sven (18.12.): „Ich sehe nicht, ob der Bot was tut“ -> jeder Musikwunsch hat einen sichtbaren Stand im Fenster.
_dc_auftrag: dict = {}


def _dc_schritt(bid: str, text: str) -> None:
    a = _dc_auftrag.get(bid)
    if a and a.get("laeuft"):
        a.update(schritt=text, t=time.time())


async def dc_play(query: str, bot: str = "", server: str = "", kanal: str = "", von: str = "Jarvis", quelle: str = "",
                  member=None, text_ch: int = 0, sofort: bool = False) -> dict:
    """Musik auf einem Discord-Bot abspielen, mit Stand fürs Fenster (angenommen, lädt, läuft, Fehler mit Grund)."""
    b = _dc_bot(bot)
    bid = b["id"] if b else str(bot or "")
    was = query if not query.startswith("spotify:playlist:") else "deine Spotify-Playlist"
    _dc_auftrag[bid] = {"was": was[:120], "von": von, "laeuft": True, "schritt": "angenommen", "t0": time.time(), "t": time.time()}
    try:
        r = await _dc_play_kern(query, bot, server, kanal, von, quelle, member, text_ch, sofort)
    except Exception as exc:  # noqa: BLE001
        r = {"fehler": f"Abspielen ging schief: {str(exc)[:200]}"}
    a = _dc_auftrag.get(bid) or {}
    a.update(laeuft=False, t=time.time(), ok=bool(r.get("ok")), meldung=r.get("meldung") or "", fehler=r.get("fehler") or "",
             schritt="läuft" if r.get("ok") else "Fehler")
    if r.get("titel"):
        a["was"] = str(r["titel"])[:120]
    return r


async def _dc_play_kern(query: str, bot: str = "", server: str = "", kanal: str = "", von: str = "Jarvis", quelle: str = "",
                        member=None, text_ch: int = 0, sofort: bool = False) -> dict:
    """Musik auf einem Discord-Bot abspielen (oder anstellen, wenn schon etwas läuft)."""
    b = _dc_bot(bot)
    if not b:
        return {"fehler": "Es gibt noch keinen Discord-Bot. Leg einen an: „Öffne Discord-Bots“."}
    if not _dc_kann_musik(b):
        return {"fehler": f"„{b.get('name')}“ ist ein {DC_ROLLEN.get(b.get('rolle') or '', 'Text')}-Bot und spielt keine Musik. Nimm einen Musik-Bot oder stell den Typ um (Discord-Bots → Einstellungen)."}
    r = _dc_run.get(b["id"]) or {}
    cl = r.get("client")
    if r.get("status") != "online" or not cl:
        _dc_schritt(b["id"], "Bot startet")
        await dc_start(b["id"])
        for _ in range(40):
            await asyncio.sleep(0.5)
            r = _dc_run.get(b["id"]) or {}
            if r.get("status") in ("online", "fehler"):
                break
        cl = r.get("client")
        if r.get("status") != "online":
            return {"fehler": f"„{b.get('name')}“ ist nicht online: {r.get('fehler') or 'startet noch'}"}
    if not cl.guilds:
        return {"fehler": f"„{b.get('name')}“ ist noch auf keinem Server. Lade ihn ein: {_dc_invite(b.get('app_id', ''))}"}
    g, ch = _dc_pick_channel(b, cl, server, kanal, member)
    if not ch:
        return {"fehler": "Ich finde keinen Sprachkanal. Geh in einen Sprachkanal oder nenne den Kanal."}
    merker: dict = {}
    tok = _DC_NACHLADEN.set(merker)
    _dc_schritt(b["id"], "lädt die Liste" if _re.search(r"playlist|album|spotify:|list=", query, _re.I) else "sucht den Titel")
    try:
        tracks, was = await _dc_resolve(query, von, quelle)
    except (SpotifyError, RuntimeError) as exc:
        return {"fehler": str(exc)[:300]}
    finally:
        _DC_NACHLADEN.reset(tok)
    if not tracks:
        return {"fehler": f"Zu „{query}“ habe ich nichts gefunden."}
    _dc_schritt(b["id"], f"{len(tracks)} Titel gefunden, geht in den Sprachkanal „{ch.name}“")
    try:
        vc = await _dc_verbinden(ch)
    except Exception as exc:  # noqa: BLE001
        return {"fehler": f"Ich komme nicht in den Sprachkanal „{ch.name}“: {_dc_vgrund(exc)}"}
    await _dc_sprechen_lassen(g, ch)
    hin = _dc_sprech_hinweis(g, ch)
    if hin:
        return {"fehler": hin}
    p = _dc_p(b["id"], g.id)
    p["kanal_name"] = ch.name
    rest = merker.get("rest")
    if rest:  # lange Playlist: Rest lädt im Hintergrund nach (Fortschritt im Fenster)
        lid = _secrets.token_hex(4)
        p["laden_id"] = lid
        p["laden"] = {"was": was, "n": len(tracks), "gesamt": rest["total"]}
        asyncio.ensure_future(_dc_nachladen(p, lid, rest, von, tracks[-1] if tracks else None, was))
    tc = _dc_text_for(g, ch, text_ch or p.get("text_ch") or 0)
    p["text_ch"] = tc.id if tc else 0
    vc = g.voice_client
    busy = bool(p.get("cur")) and vc and (vc.is_playing() or vc.is_paused())
    if sofort and busy:
        p["queue"][0:0] = tracks
        p["_skip"] = True
        await _dc_play_next(p)
        return {"ok": True, "meldung": f"Spiele jetzt {was} auf „{b.get('name')}“ in {g.name} › {ch.name}.", "titel": was}
    p["queue"].extend(tracks)
    _dc_schritt(b["id"], "holt den Ton (YouTube)")
    if busy:
        _dc_vorladen(p)
        n = len(tracks)
        return {"ok": True, "meldung": f"{'%d Titel' % n if n > 1 else was} in die Warteschlange von „{b.get('name')}“ gestellt.", "titel": was, "warteschlange": len(p["queue"])}
    await _dc_play_next(p)
    cur = p.get("cur") or {}
    if not cur:
        grund = str(p.get("fehler") or "")
        return {"fehler": f"„{was}“ ließ sich nicht abspielen" + (f". Grund: {grund}"[:400] if grund else ".")}
    extra = f" (+{len(p['queue'])} weitere)" if p["queue"] else ""
    nach = ""
    if p.get("laden"):
        nach = f" Die Liste wird weiter geladen, noch {max(0, p['laden']['gesamt'] - p['laden']['n'])} Titel."
    return {"ok": True, "meldung": f"Spiele {cur.get('titel') or was}{extra} auf „{b.get('name')}“ in {g.name} › {ch.name}.{nach}", "titel": cur.get("titel") or was}


def _dc_find_player(bid: str, gid: int = 0) -> dict | None:
    if gid:
        return _dc_player.get((bid, gid))
    cands = [p for (b, _g), p in _dc_player.items() if b == bid]
    return next((p for p in cands if p.get("cur")), cands[0] if cands else None)


# Alle Musik-Aktionen, die Jarvis-Fenster, devsven.de, Sprache, Discord-Knöpfe/-Befehle und Werkzeuge schicken dürfen
DC_AKTIONEN = ("pause", "weiter", "pause_weiter", "skip", "zurueck", "stop", "lauter", "leiser", "lautstaerke", "zufall",
               "wiederholen", "entfernen", "vorziehen", "liste_leeren", "spulen", "verlassen")


def _dc_wert(w):
    """Wert von Fenster/Website/Sprache: aus|titel|liste bleibt Text, „+15“, „-10“, „75“, „1:30“ werden Zahl, sonst None."""
    if w is None or isinstance(w, (int, float)):
        return w
    t = str(w).strip().lower().replace(",", ".")
    if t in ("aus", "titel", "liste"):
        return t
    m = _re.match(r"^([+-]?)(\d+):(\d{1,2})$", t)
    if m:
        v = int(m.group(2)) * 60 + int(m.group(3))
        return -v if m.group(1) == "-" else float(v)
    m = _re.match(r"^[+-]?\d+(?:\.\d+)?", t)
    return float(m.group(0)) if m else None


async def dc_control(bot: str, aktion: str, wert: float | None = None, gid: int = 0, von: str = "") -> dict:
    b = _dc_bot(bot)
    if not b:
        return {"fehler": "Kein Discord-Bot gefunden."}
    p = _dc_find_player(b["id"], gid)
    cl = (_dc_run.get(b["id"]) or {}).get("client")
    g = cl.get_guild(p["gid"]) if (cl and p) else None
    vc = g.voice_client if g else None
    a = _pc_norm(aktion).replace(" ", "")
    wert = _dc_wert(wert)
    if not p or not vc:
        if a in ("verlassen", "leave", "stop", "stopp"):
            return {"ok": True, "meldung": "Da läuft gerade nichts."}
        return {"fehler": f"„{b.get('name')}“ spielt gerade nichts."}
    if a in ("pauseweiter", "playpause"):
        a = "weiter" if vc.is_paused() or not vc.is_playing() else "pause"
    if a in ("pause", "anhalten"):
        vc.pause()
        p["pause_t"] = time.time()
        return {"ok": True, "meldung": "Pausiert."}
    if a in ("weiter", "fortsetzen", "resume", "play"):
        if not p.get("cur") and p.get("queue") and not vc.is_playing():  # nach „angehalten (kein Ton)“: Liste wieder starten
            p["_fehl_folge"] = 0
            await _dc_play_next(p)
            return {"ok": True, "meldung": f"Weiter mit {(p.get('cur') or {}).get('titel') or 'der Liste'}."}
        if p.get("pause_t"):
            p["t0"] += time.time() - p["pause_t"]
        p["pause_t"] = 0.0
        vc.resume()
        return {"ok": True, "meldung": "Weiter geht's."}
    if a in ("skip", "next", "naechstes", "nachstes", "ueberspringen", "naechster"):
        n = max(1, int(wert or 1))
        del p["queue"][:n - 1]
        p["_skip"] = True
        if p.get("queue") and (vc.is_playing() or vc.is_paused()):  # alten Titel sofort still, nicht erst wenn der neue geladen ist
            p["gen"] += 1
            vc.stop()
        await _dc_play_next(p)
        return {"ok": True, "meldung": f"Übersprungen. Jetzt: {(p.get('cur') or {}).get('titel') or 'nichts mehr'}"}
    if a in ("stop", "stopp", "leeren", "clear"):
        p["laden"] = p["laden_id"] = None
        p["queue"].clear()
        p["gen"] += 1
        p["cur"] = None
        vc.stop()
        return {"ok": True, "meldung": "Gestoppt und Warteschlange geleert."}
    if a in ("verlassen", "leave", "raus", "trennen"):
        p["laden"] = p["laden_id"] = None
        p["queue"].clear()
        p["gen"] += 1
        p["cur"] = None
        await vc.disconnect(force=True)
        return {"ok": True, "meldung": "Sprachkanal verlassen."}
    if a in ("lauter", "leiser", "lautstaerke", "volume"):
        if a in ("lauter", "leiser"):
            step = wert if wert is not None else 15
            v = p["vol"] + step if a == "lauter" else p["vol"] - step
        else:
            v = wert if wert is not None else p["vol"]
        p["vol"] = max(0, min(150, int(v)))
        src = vc.source
        if hasattr(src, "volume"):
            src.volume = p["vol"] / 100
        elif p.get("cur") and p["cur"].get("_info") and not p["cur"]["_info"].get("live"):
            pos = _dc_pos(p)
            await _dc_start_source(p, vc, p["cur"]["_info"], pos)
        return {"ok": True, "meldung": f"Lautstärke {p['vol']} %.", "lautstaerke": p["vol"]}
    if a in ("zufall", "shuffle", "mischen"):
        import random as _rnd  # noqa: PLC0415
        _rnd.shuffle(p["queue"])
        _dc_vorladen(p)
        return {"ok": True, "meldung": f"Warteschlange gemischt ({len(p['queue'])} Titel)."}
    if a in ("wiederholen", "repeat", "loop"):
        order = ["aus", "titel", "liste"]
        if isinstance(wert, str) and wert in order:
            p["loop"] = wert
        elif wert in (0, 1, 2):
            p["loop"] = order[int(wert)]
        else:
            p["loop"] = order[(order.index(p.get("loop") or "aus") + 1) % 3]
        return {"ok": True, "meldung": {"aus": "Wiederholen aus.", "titel": "Wiederhole diesen Titel.", "liste": "Wiederhole die Warteschlange."}[p["loop"]]}
    if a in ("zurueck", "zuruck", "vorher", "previous", "prev"):
        if not p.get("verlauf"):
            return {"fehler": "Es gibt keinen vorherigen Titel."}
        last = p["verlauf"].pop()
        if p.get("cur"):
            p["queue"].insert(0, p["cur"])
        p["queue"].insert(0, last)
        p["_zurueck"] = True
        p["_skip"] = True
        await _dc_play_next(p)
        return {"ok": True, "meldung": f"Zurück: {(p.get('cur') or {}).get('titel') or 'nichts'}"}
    if a in ("vorziehen", "nachoben", "alsnaechstes"):
        i = int(wert or 0) - 1
        if 0 <= i < len(p["queue"]):
            t = p["queue"].pop(i)
            p["queue"].insert(0, t)
            _dc_vorladen(p)
            return {"ok": True, "meldung": f"„{t.get('titel') or t.get('suche')}“ kommt als Nächstes."}
        return {"fehler": "Diese Nummer gibt es in der Warteschlange nicht."}
    if a in ("listeleeren", "warteschlangeleeren"):
        p["laden"] = p["laden_id"] = None
        n = len(p["queue"])
        p["queue"].clear()
        return {"ok": True, "meldung": f"Warteschlange geleert ({n} Titel), der aktuelle Titel läuft weiter."}
    if a in ("spulen", "seek"):
        cur = p.get("cur") or {}
        info = cur.get("_info") or {}
        if not cur or info.get("live"):
            return {"fehler": "Bei diesem Titel kann ich nicht spulen."}
        pos = _dc_pos(p)
        neu = max(0.0, pos + float(wert or 0))
        if cur.get("dauer"):
            neu = min(neu, max(0.0, float(cur["dauer"]) - 2))
        p["t0"], p["pause_t"] = time.time() - neu, 0.0
        await _dc_start_source(p, vc, info, neu)
        return {"ok": True, "meldung": f"Gespult auf {_dc_fmt_t(neu) or '0:00'}."}
    if a in ("entfernen", "remove"):
        i = int(wert or 0) - 1
        if 0 <= i < len(p["queue"]):
            t = p["queue"].pop(i)
            _dc_vorladen(p)
            return {"ok": True, "meldung": f"„{t.get('titel') or t.get('suche')}“ entfernt."}
        return {"fehler": "Diese Nummer gibt es in der Warteschlange nicht."}
    return {"fehler": f"Unbekannte Aktion „{aktion}“ (pause, weiter, skip, zurueck, stop, lauter, leiser, lautstaerke, zufall, wiederholen, entfernen, vorziehen, liste_leeren, spulen, verlassen)."}


def dc_now(bot: str = "") -> dict:
    out = []
    for b in ([_dc_bot(bot)] if bot else _dc_bots()):
        if not b:
            continue
        for (bid, _gid), p in _dc_player.items():
            if bid == b["id"] and p.get("cur"):
                out.append({"bot": b.get("name"), **_dc_np_view(p)})
    return {"laeuft": out}


# ---------------- Fragen ----------------
def _dc_system(b: dict, guild: str = "") -> str:
    pers = (b.get("persoenlichkeit") or "").strip()
    return (f"Du bist „{b.get('name') or 'Jarvis'}“, ein Discord-Bot, gebaut von Jarvis (dem persönlichen KI-Assistenten von {_kv_get('user_name', '') or 'deinem Besitzer'})."
            + (f" Server: {guild}." if guild else "")
            + (f" Deine Persönlichkeit: {pers}" if pers else " Du bist freundlich, hilfsbereit und locker.")
            + " Antworte in der Sprache der Frage, knapp (meist unter 120 Wörtern), Discord-Markdown ist erlaubt."
            + " Du gibst keine privaten Daten deines Besitzers preis (Termine, Mails, Zuhause, Gesundheit, Passwörter) und führst keine Aktionen aus."
            + " Für Musik gibt es /play, /skip, /pause, /queue.")


async def dc_frage(b: dict, text: str, uid, name: str, ch_key: str, guild: str = "", member=None) -> str:
    """Frage aus Discord beantworten. Besitzer und Gruppen mit „Jarvis-Aktionen“: voller Jarvis (Werkzeuge).
    Gruppen mit „Fragen“: nur KI ohne Werkzeuge und ohne Privates. Jarvis im Bot aus: keine KI."""
    text = (text or "").strip()[:2000]
    if not text:
        return "Frag mich einfach etwas. 🙂"
    if not b.get("jarvis", True):
        return "Jarvis ist bei mir ausgeschaltet – ich mache hier nur Musik. 🎵"
    owner = _dc_is_owner(uid)
    user = member if member is not None else uid
    voll = owner or _dc_stufe(b, user, "aktionen") >= 1
    if not voll and _dc_stufe(b, user, "fragen") < 1:
        return "Fragen an mich darf deine Gruppe hier nicht stellen."
    # Voller Jarvis (Werkzeuge) und reine KI-Antworten bekommen getrennte Verläufe: nichts Privates in fremde Antworten
    # und voller Jarvis je Person einen eigenen: ein „Ja“ darf nie auf die Rückfrage an jemand anderen passen
    hist = _dc_hist.setdefault(ch_key + (f":voll:{uid}" if voll else ""), [])
    hist.append({"role": "user", "content": text if owner else f"{name}: {text}"})
    del hist[:-14]
    try:
        if voll:
            res = await _ha_assist_run(text if owner else f"(Discord, {name}) {text}", [dict(m) for m in hist], dev="discord",
                                       ua=f"Discord ({b.get('name')}, {name})", wer=str(uid))
            ans = res.get("text") or "Erledigt."
            if res.get("confirm"):
                ans += "\n\n*Antworte mit „Ja“ oder „Nein“.*"
        else:
            msgs = [{"role": "system", "content": _dc_system(b, guild)}] + hist[-10:]
            a = await ai_chat(msgs, 700, 0.6)
            ans = (a or {}).get("text") or "Dazu fällt mir gerade nichts ein."
    except Exception as exc:  # noqa: BLE001
        print(f"[Discord] Frage: {exc!r}", flush=True)
        ans = "Da ist etwas schiefgegangen, versuch es gleich nochmal."
    hist.append({"role": "assistant", "content": ans})
    log = (_kv_get("discord_log", []) or [])[-79:]
    log.append({"t": time.time(), "bot": b.get("name"), "server": guild, "wer": name, "besitzer": owner, "voll": voll, "frage": text[:400], "antwort": ans[:600]})
    _kv_set("discord_log", log)
    return ans


_DC_PLAY_NL = _re.compile(r"^\s*(?:bitte\s+)?(?:spiel\w*|play|leg\s+.+?\s+auf)\s+(.+)$", _re.I)


async def _dc_message_cmd(b: dict, msg, text: str) -> str | None:
    """Text-Befehle im Chat (Präfix oder Sprache): !play X, spiel X, skip, pause … Gibt Antwort oder None."""
    t = text.strip()
    pre = b.get("prefix") or "!"
    cmd = ""
    if t.startswith(pre):
        cmd, _x, rest = t[len(pre):].partition(" ")
        cmd = cmd.lower()
        rest = rest.strip()
    else:
        m = _DC_PLAY_NL.match(t)
        if m and _dc_kann_musik(b):
            cmd, rest = "play", m.group(1)
        else:
            low = _pc_norm(t).strip(" !.")
            if low in ("skip", "naechstes", "weiter", "pause", "stop", "stopp", "lauter", "leiser"):
                cmd, rest = low, ""
            else:
                return None
    if not _dc_kann_musik(b) and cmd in ("play", "p", "spotify", "skip", "pause", "stop", "queue"):
        return f"Ich bin {_dc_typ_text(b)} da. 🙂"
    mus = _dc_stufe(b, msg.author, "musik")
    if cmd in ("play", "p", "spiel", "spiele", "spotify", "sp", "queue", "q", "np", "jetzt") and mus < 1:
        return "Musik darf deine Gruppe hier nicht."
    if cmd in ("skip", "s", "naechstes", "pause", "weiter", "resume", "stop", "stopp", "leave", "raus", "shuffle", "zufall", "loop",
               "lauter", "leiser", "remove", "vol", "volume", "lautstaerke", "entfernen", "zurueck", "zurück", "back", "prev", "clear", "leeren",
               "seek", "spulen", "move", "vorziehen", "wiederholen", "repeat") and mus < 2:
        return "Musik steuern darf deine Gruppe nicht (nur wünschen)."
    who = msg.author.display_name
    if cmd in ("play", "p", "spiel", "spiele"):
        r = await dc_play(rest, b["id"], von=who, member=msg.author if getattr(msg, "guild", None) else None, text_ch=msg.channel.id)
        return r.get("meldung") or r.get("fehler")
    if cmd in ("spotify", "sp"):
        r = await dc_play(rest or "jetzt", b["id"], von=who, quelle="spotify", member=msg.author if getattr(msg, "guild", None) else None, text_ch=msg.channel.id)
        return r.get("meldung") or r.get("fehler")
    if cmd in ("queue", "q", "np", "jetzt"):
        return _dc_queue_text(b, getattr(getattr(msg, "guild", None), "id", 0))
    if cmd in ("frage", "f", "ask"):
        return await dc_frage(b, rest, msg.author.id, who, f"{b['id']}:{msg.channel.id}", getattr(getattr(msg, "guild", None), "name", ""), msg.author)
    if cmd in ("hilfe", "help"):
        return _dc_help(b)
    if cmd in ("vol", "volume", "lautstaerke"):
        try:
            return (await dc_control(b["id"], "lautstaerke", float(rest), getattr(msg.guild, "id", 0))).get("meldung")
        except ValueError:
            return "Bitte eine Zahl 0–150."
    amap = {"skip": "skip", "s": "skip", "naechstes": "skip", "pause": "pause", "weiter": "weiter", "resume": "weiter", "stop": "stop",
            "stopp": "stop", "leave": "verlassen", "raus": "verlassen", "shuffle": "zufall", "zufall": "zufall", "loop": "wiederholen",
            "lauter": "lauter", "leiser": "leiser", "remove": "entfernen", "entfernen": "entfernen", "zurueck": "zurueck", "zurück": "zurueck",
            "back": "zurueck", "prev": "zurueck", "clear": "liste_leeren", "leeren": "liste_leeren", "seek": "spulen", "spulen": "spulen",
            "move": "vorziehen", "vorziehen": "vorziehen", "wiederholen": "wiederholen", "repeat": "wiederholen"}
    if cmd in amap:
        r = await dc_control(b["id"], amap[cmd], _dc_wert(rest) if rest else None, getattr(getattr(msg, "guild", None), "id", 0), who)
        return r.get("meldung") or r.get("fehler")
    return None


def _dc_queue_text(b: dict, gid: int) -> str:
    p = _dc_find_player(b["id"], gid)
    if not p or not p.get("cur"):
        return "Gerade läuft nichts. `/play <Lied, Link oder Spotify-Link>`"
    v = _dc_np_view(p)
    lines = [f"🎶 **{v['titel']}** ({_dc_fmt_t(v['pos'])}/{_dc_fmt_t(v['dauer']) or 'live'})" + (" ⏸️" if v["pause"] else "")]
    lines += [f"`{i + 1}.` {t['titel'][:70]}" for i, t in enumerate(v["warteschlange"][:15])]
    if v["anzahl"] > 15:
        lines.append(f"… und {v['anzahl'] - 15} weitere")
    lines.append(f"🔊 {v['lautstaerke']} %  ·  🔁 {v['wiederholen']}")
    return "\n".join(lines)


def _dc_help(b: dict) -> str:
    pre = b.get("prefix") or "!"
    mus = _dc_kann_musik(b)
    fr = _dc_kann_fragen(b) and b.get("jarvis", True)
    out = [f"**{b.get('name')}** – gebaut von Jarvis"]
    if mus:
        out += ["🎵 `/play <Lied | Link>` – Links von YouTube, Spotify, SoundCloud, Deezer, Apple Music, Tidal, Bandcamp, Mixcloud, Twitch, Webradio",
                "📻 `/radio <Sender>` (z. B. Bayern 3, 1LIVE) · „lofi auf soundcloud“, „Radio Bayern 3“, „deezer …“ wählen die Quelle",
                "🟢 `/spotify [playlist X | lieblingssongs | album X]` – leer = was gerade auf Spotify läuft",
                "⏭️ `/skip` ⏸️ `/pause` ▶️ `/weiter` ⏹️ `/stop` 📜 `/queue` 🔊 `/lautstaerke` 🔁 `/wiederholen` 🔀 `/zufall` 🚪 `/verlassen`",
                f"Auch als Text: `{pre}play …`, `{pre}skip` oder einfach „spiel …“ (an mich gerichtet)."]
    if fr:
        out += ["❓ `/frage <Text>`, mich erwähnen (@" + str(b.get("name")) + ") oder per Direktnachricht."]
    out += ["🛡️ `/rolle geben|nehmen @Nutzer @Rolle`, `/aufraeumen <Anzahl>` – wenn deine Gruppe es darf · `/rechte` zeigt, was du darfst.",
            "✅ `/verifizieren` – mit deinem devsven.de-Konto verbinden (Link, einloggen oder registrieren) · `/verknuepfen <Code>` geht weiter."]
    return "\n".join(out)


# ---------------- Der Bot selbst (discord.py) ----------------
def _dc_make_client(b: dict, discord, intents_msg: bool, intents_mem: bool = False):
    from discord import app_commands  # noqa: PLC0415
    # Wegen "from __future__ import annotations" liest discord.py die Typen der Slash-Befehle
    # (app_commands.Choice, discord.Member ...) aus den Modul-Globals: dort muessen beide Namen stehen.
    globals()["discord"] = discord
    globals()["app_commands"] = app_commands
    intents = discord.Intents.default()
    intents.message_content = intents_msg
    intents.members = intents_mem  # Server Members Intent: Willkommen, Auto-Rolle, Beitritte/Austritte, Rollen-Sync
    bid = b["id"]

    class JarvisBot(discord.Client):
        def __init__(self):
            super().__init__(intents=intents, activity=discord.Activity(type=discord.ActivityType.listening, name=(b.get("status_text") or "/hilfe · Jarvis")[:120]))
            self.tree = app_commands.CommandTree(self)

        async def setup_hook(self):
            _dc_commands(self, bid, discord, app_commands)
            _dca_commands(self, bid, discord, app_commands)

        # Automatik: Ereignisse weiterreichen (Willkommen, Protokoll, Rollen, Tickets, Starboard, Level …)
        async def on_member_join(self, m):
            await _dca_ev(bid, "member_join", self, m)

        async def on_member_remove(self, m):
            await _dca_ev(bid, "member_remove", self, m)

        async def on_member_update(self, before, after):
            await _dca_ev(bid, "member_update", self, before, after)

        async def on_member_ban(self, g, user):
            await _dca_ev(bid, "ban", self, g, user)

        async def on_member_unban(self, g, user):
            await _dca_ev(bid, "unban", self, g, user)

        async def on_raw_message_delete(self, payload):
            await _dca_ev(bid, "msg_delete", self, payload)

        async def on_message_edit(self, before, after):
            await _dca_ev(bid, "msg_edit", self, before, after)

        async def on_raw_reaction_add(self, payload):
            await _dca_ev(bid, "reaction", self, payload)

        async def on_raw_reaction_remove(self, payload):
            await _dca_ev(bid, "reaction_weg", self, payload)

        async def on_automod_action(self, execution):
            await _dca_ev(bid, "automod", self, execution)

        async def on_interaction(self, inter):
            await _dca_ev(bid, "interaction", self, inter)

        async def on_scheduled_event_user_add(self, e, user):
            await _dca_ev(bid, "event_user", self, e, user)

        async def on_ready(self):
            r = _dc_run.setdefault(bid, {})
            r.update(status="online", fehler="", user=str(self.user))
            print(f"[Discord] {self.user} online auf {len(self.guilds)} Server(n)", flush=True)
            for g in self.guilds:
                await self._sync(g)
            asyncio.create_task(_dc_bleiben(bid))
            asyncio.create_task(_dc_profil_lesen(bid))  # Banner + Info für die Vorschau auf devsven.de
            bb = _dc_bot(bid) or {}
            want = (bb.get("name") or "").strip()
            if self.user and bid not in _dc_named:
                _dc_named.add(bid)
                kw = {}
                if want and self.user.name != want:
                    kw["username"] = want[:32]
                if not self.user.avatar and (ASSETS / "icon-512.png").exists():
                    kw["avatar"] = (ASSETS / "icon-512.png").read_bytes()  # ohne eigenes Bild: Jarvis-Logo
                if kw:
                    try:
                        await self.user.edit(**kw)
                    except Exception as exc:  # noqa: BLE001
                        print(f"[Discord] Name/Bild ändern: {exc}", flush=True)

        async def _sync(self, g):
            try:
                self.tree.copy_global_to(guild=g)
                await self.tree.sync(guild=g)  # sofort da (global dauert bis zu 1 Std.)
            except Exception as exc:  # noqa: BLE001
                print(f"[Discord] Befehle für {g.name}: {exc}", flush=True)

        async def on_guild_join(self, g):
            await self._sync(g)
            event(f"Discord: {(_dc_bot(bid) or {}).get('name')} ist jetzt auf {g.name}")
            try:
                fact_add(f"Discord-Bot „{(_dc_bot(bid) or {}).get('name')}“ ist auf dem Discord-Server „{g.name}“.", "fakt", _DCG, f"discord:{bid}:{g.id}", "ok", unique_ref=True)
            except Exception:  # noqa: BLE001
                pass
            ch = _dc_text_for(g)
            if ch:
                try:
                    await ch.send(_dc_help(_dc_bot(bid) or b))
                except Exception:  # noqa: BLE001
                    pass

        async def on_voice_state_update(self, member, before, after):
            await _dca_ev(bid, "voice", self, member, before, after)
            g = member.guild
            if member.id == self.user.id and after.channel is None and (_dc_bot(bid) or {}).get("bleiben_kanal"):
                asyncio.create_task(_dc_bleiben(bid, warten=5.0))  # 24/7: nach Rauswurf/Verbindungsabbruch zurück
            vc = g.voice_client
            if not vc or not vc.channel:
                return
            if member.id == self.user.id and after.channel is None:  # rausgeworfen
                p = _dc_player.get((bid, g.id))
                if p:
                    p["queue"].clear()
                    p["cur"] = None
                    p["gen"] += 1
                return
            if str(vc.channel.id) == str((_dc_bot(bid) or {}).get("bleiben_kanal") or ""):
                return  # 24/7-Kanal: auch allein bleiben
            humans = [m for m in vc.channel.members if not m.bot]
            if not humans and len(getattr(vc.channel, "voice_states", {}) or {}) <= 1:
                await asyncio.sleep(_dca_leave_s(bid))  # allein -> gehen (Standard 2 Min., bei Auto-Join einstellbar)
                if g.voice_client and g.voice_client.channel and not [m for m in g.voice_client.channel.members if not m.bot] \
                        and len(getattr(g.voice_client.channel, "voice_states", {}) or {}) <= 1 \
                        and str(g.voice_client.channel.id) != str((_dc_bot(bid) or {}).get("bleiben_kanal") or ""):
                    p = _dc_player.get((bid, g.id))
                    if p:
                        p["queue"].clear()
                        p["cur"] = None
                        p["gen"] += 1
                    await g.voice_client.disconnect(force=True)

        async def on_message(self, msg):
            if await _dca_ev(bid, "message", self, msg) is True:
                return   # eine Automatik (FAQ, Support, eigene Regel …) hat schon geantwortet
            if msg.author.bot:
                return
            bb = _dc_bot(bid) or b
            dm = msg.guild is None
            mention = self.user in (msg.mentions or [])
            text = _re.sub(rf"<@!?{self.user.id}>", "", msg.content or "").strip()
            pre = bb.get("prefix") or "!"
            frage_kanal = str(msg.channel.id) in [str(x) for x in (bb.get("frage_kanaele") or [])]
            if not (dm or mention or frage_kanal or (msg.content or "").startswith(pre)):
                return
            if (msg.content or "").startswith(pre) or dm or mention:
                ans = await _dc_message_cmd(bb, msg, text if (dm or mention) and not text.startswith(pre) else (msg.content or ""))
                if ans:
                    return await msg.reply(ans[:1990], mention_author=False)
                if (msg.content or "").startswith(pre):
                    return
            if not _dc_kann_fragen(bb):
                if dm or mention:
                    await msg.reply("Ich bin für Musik da: `/play <Lied>` oder `/hilfe`." if _dc_kann_musik(bb) else f"Ich bin {_dc_typ_text(bb)} da: `/hilfe`.", mention_author=False)
                return
            async with msg.channel.typing():
                ans = await dc_frage(bb, text, msg.author.id, msg.author.display_name, f"{bid}:{msg.channel.id}", msg.guild.name if msg.guild else "Direktnachricht", msg.author)
            parts = _dc_split(ans)
            await msg.reply(parts[0], mention_author=False)
            for part in parts[1:]:
                await msg.channel.send(part)

    return JarvisBot()


def _dc_commands(cl, bid: str, discord, app_commands) -> None:
    # discord.py liest die Befehls-Annotationen (wegen "from __future__ import annotations" nur Text) aus den
    # Modul-Globals – ohne das: "name 'app_commands' is not defined" beim Bot-Start.
    globals().update(discord=discord, app_commands=app_commands)
    tree = cl.tree

    def bot_():
        return _dc_bot(bid) or {}

    async def _musik_ok(inter, stufe: int = 1) -> bool:
        b = bot_()
        if not _dc_kann_musik(b):
            await inter.response.send_message(f"Ich bin {_dc_typ_text(b)} da. 🙂", ephemeral=True)
            return False
        if _dc_stufe(b, inter.user, "musik") < stufe:
            await inter.response.send_message("Musik steuern darf deine Gruppe nicht." if stufe > 1 else "Musik darf deine Gruppe hier nicht.", ephemeral=True)
            return False
        return True

    async def _play(inter, suche: str, quelle: str = ""):
        if not await _musik_ok(inter):
            return
        await inter.response.defer(thinking=True)
        member = inter.user if inter.guild else None
        r = await dc_play(suche, bid, von=inter.user.display_name, quelle=quelle, member=member, text_ch=inter.channel_id or 0)
        await inter.followup.send((r.get("meldung") or r.get("fehler") or "?")[:1990])

    @tree.command(name="play", description="Musik: Lied oder Link (YouTube, Spotify, SoundCloud, Deezer, Apple Music, Tidal, Bandcamp, Radio)")
    @app_commands.describe(suche="Lied, Künstler oder Link; „… auf soundcloud“, „radio Bayern 3“ wählt die Quelle")
    async def play(inter, suche: str):
        await _play(inter, suche)

    @tree.command(name="radio", description="Webradio-Sender abspielen (Name wie 'Bayern 3' oder Stream-Adresse)")
    @app_commands.describe(sender="Sendername oder Stream-Adresse")
    async def radio(inter, sender: str):
        await _play(inter, sender, "" if _re.match(r"^https?://", sender.strip(), _re.I) else "radio")

    @tree.command(name="spotify", description="Von Spotify: leer = was gerade läuft, sonst 'playlist X', 'lieblingssongs', 'album X' oder Link")
    @app_commands.describe(was="leer = was gerade auf Spotify läuft")
    async def spotify(inter, was: str = ""):
        await _play(inter, was or "jetzt", "spotify")

    async def _ctl(inter, aktion, wert=None):
        if not await _musik_ok(inter, 2):
            return
        await inter.response.defer()
        r = await dc_control(bid, aktion, wert, inter.guild_id or 0, inter.user.display_name)
        await inter.followup.send((r.get("meldung") or r.get("fehler") or "ok")[:1990])

    @tree.command(name="skip", description="Nächster Titel")
    async def skip(inter):
        await _ctl(inter, "skip")

    @tree.command(name="pause", description="Pausieren")
    async def pause(inter):
        await _ctl(inter, "pause")

    @tree.command(name="weiter", description="Weiterspielen")
    async def weiter(inter):
        await _ctl(inter, "weiter")

    @tree.command(name="stop", description="Stoppen und Warteschlange leeren")
    async def stop(inter):
        await _ctl(inter, "stop")

    @tree.command(name="verlassen", description="Sprachkanal verlassen")
    async def verlassen(inter):
        await _ctl(inter, "verlassen")

    @tree.command(name="zufall", description="Warteschlange mischen")
    async def zufall(inter):
        await _ctl(inter, "zufall")

    @tree.command(name="wiederholen", description="Wiederholen: aus, titel oder liste")
    @app_commands.choices(modus=[app_commands.Choice(name=n, value=n) for n in ("aus", "titel", "liste")])
    async def wiederholen(inter, modus: app_commands.Choice[str]):
        await _ctl(inter, "wiederholen", modus.value)

    @tree.command(name="lautstaerke", description="Lautstärke 0–150")
    async def lautstaerke(inter, wert: app_commands.Range[int, 0, 150]):
        await _ctl(inter, "lautstaerke", float(wert))

    @tree.command(name="entfernen", description="Titel aus der Warteschlange nehmen")
    async def entfernen(inter, nummer: app_commands.Range[int, 1, 500]):
        await _ctl(inter, "entfernen", float(nummer))

    @tree.command(name="zurueck", description="Vorheriger Titel")
    async def zurueck(inter):
        await _ctl(inter, "zurueck")

    @tree.command(name="spulen", description="Im Titel spulen: Sekunden vor (+) oder zurück (-)")
    async def spulen(inter, sekunden: app_commands.Range[int, -3600, 3600]):
        await _ctl(inter, "spulen", float(sekunden))

    @tree.command(name="leeren", description="Warteschlange leeren, der aktuelle Titel läuft weiter")
    async def leeren(inter):
        await _ctl(inter, "liste_leeren")

    @tree.command(name="vorziehen", description="Titel aus der Warteschlange als Nächstes spielen")
    async def vorziehen(inter, nummer: app_commands.Range[int, 1, 500]):
        await _ctl(inter, "vorziehen", float(nummer))

    @tree.command(name="queue", description="Was läuft und was kommt")
    async def queue(inter):
        await inter.response.send_message(_dc_queue_text(bot_(), inter.guild_id or 0)[:1990])

    @tree.command(name="frage", description="Frag Jarvis etwas")
    async def frage(inter, text: str):
        b = bot_()
        if not _dc_kann_fragen(b):
            return await inter.response.send_message(f"Ich bin {_dc_typ_text(b)} da. 🙂", ephemeral=True)
        await inter.response.defer(thinking=True)
        ans = await dc_frage(b, text, inter.user.id, inter.user.display_name, f"{bid}:{inter.channel_id}", inter.guild.name if inter.guild else "Direktnachricht", inter.user)
        parts = _dc_split(f"> {text[:300]}\n{ans}")
        await inter.followup.send(parts[0])
        for part in parts[1:]:
            await inter.followup.send(part)

    @tree.command(name="koppeln", description="Dein Discord-Konto mit Jarvis verbinden (Code aus dem Jarvis-Fenster)")
    async def koppeln(inter, code: str):
        ok, msg = _dc_pair(code, inter.user.id, inter.user.display_name)
        await inter.response.send_message(msg, ephemeral=True)

    @tree.command(name="verknuepfen", description="Discord-Konto mit deinem devsven.de-Konto verknüpfen (Code von devsven.de → Discord-Bots)")
    async def verknuepfen(inter, code: str):
        await inter.response.defer(ephemeral=True)
        await inter.followup.send(await _dc_verknuepfen(code, inter.user.id, inter.user.display_name), ephemeral=True)

    @tree.command(name="verifizieren", description="Discord mit deinem devsven.de-Konto verbinden (Link zum Einloggen oder Registrieren)")
    async def verifizieren(inter):
        link = _dc_links().get(str(inter.user.id))
        if link:
            _dc_rolle_done.clear()
            asyncio.create_task(_dc_auto_rollen())
            return await inter.response.send_message(f"✅ Du bist schon verifiziert: devsven.de-Konto **{link.get('benutzer')}** ({link.get('gruppe') or '–'}).", ephemeral=True)
        url = _dc_verify_url()
        if not url:
            return await inter.response.send_message("devsven.de ist gerade nicht verbunden. Versuch es später nochmal.", ephemeral=True)
        await inter.response.send_message("Klick auf den Knopf, log dich auf devsven.de mit Discord ein (oder registrier dich). "
                                          "Danach bist du hier automatisch verifiziert und bekommst die Rechte deiner Gruppe.",
                                          view=_dc_verify_view(discord, url), ephemeral=True)

    @tree.command(name="rolle", description="Rolle geben oder nehmen")
    @app_commands.choices(aktion=[app_commands.Choice(name="geben", value="geben"), app_commands.Choice(name="nehmen", value="nehmen")])
    async def rolle(inter, aktion: app_commands.Choice[str], nutzer: discord.Member, rolle: discord.Role):
        if not inter.guild or _dc_stufe(bot_(), inter.user, "verwalten") < 1:
            return await inter.response.send_message("Rollen vergeben darf deine Gruppe nicht.", ephemeral=True)
        await inter.response.defer(ephemeral=True)
        r = await dc_rolle(bid, str(nutzer.id), str(rolle.id), aktion.value, inter.guild.name, f"{inter.user.display_name} per /rolle")
        await inter.followup.send(r.get("meldung") or r.get("fehler"), ephemeral=True)

    @tree.command(name="aufraeumen", description="Die letzten Nachrichten in diesem Kanal löschen")
    async def aufraeumen(inter, anzahl: app_commands.Range[int, 1, 100]):
        if not inter.guild or _dc_stufe(bot_(), inter.user, "verwalten") < 2:
            return await inter.response.send_message("Aufräumen darf deine Gruppe nicht.", ephemeral=True)
        await inter.response.defer(ephemeral=True)
        try:
            weg = await inter.channel.purge(limit=anzahl, reason=f"{inter.user.display_name} per /aufraeumen")
            await inter.followup.send(f"🧹 {len(weg)} Nachrichten gelöscht.", ephemeral=True)
        except Exception as exc:  # noqa: BLE001
            await inter.followup.send(f"Ging nicht: {str(exc)[:150]} (Recht „Nachrichten verwalten“?)", ephemeral=True)

    @tree.command(name="rechte", description="Was darf ich hier? (deine Gruppe und Rechte bei diesem Bot)")
    async def rechte(inter):
        b = bot_()
        gs = ["Besitzer"] if _dc_is_owner(inter.user.id) else [g["name"] for g in _dc_user_gruppen(b, inter.user.id, [r.id for r in (getattr(inter.user, "roles", None) or [])])]
        st = {k: _dc_stufe(b, inter.user, k) for k in DC_RECHTE}
        txt = f"Gruppe: **{', '.join(gs) or '–'}**\n" + "\n".join(f"{'✅' if st[k] else '⛔'} {DC_RECHTE[k][0]}: Stufe {st[k]}" for k in DC_RECHTE)
        link = _dc_links().get(str(inter.user.id))
        if link:
            txt += f"\n🔗 devsven.de: {link.get('benutzer')} ({link.get('gruppe') or '–'})"
        await inter.response.send_message(txt, ephemeral=True)

    @tree.command(name="hilfe", description="Was ich kann")
    async def hilfe(inter):
        await inter.response.send_message(_dc_help(bot_()), ephemeral=True)


def _dc_pair(code: str, uid, name: str) -> tuple[bool, str]:
    k = _kv_get("discord_koppel", {}) or {}
    if not k.get("code") or time.time() - float(k.get("t") or 0) > 900:
        return False, "Kein gültiger Code. Öffne in Jarvis „Discord-Bots → Fragen → Koppeln“ und nimm den neuen Code."
    if str(code).strip().upper() != str(k["code"]).upper():
        return False, "Der Code stimmt nicht."
    owners = [o for o in _dc_owners() if str(o["id"]) != str(uid)]
    owners.append({"id": str(uid), "name": name, "t": time.time()})
    _kv_set("discord_besitzer", owners)
    _kv_set("discord_koppel", {})
    event(f"Discord: {name} ist jetzt als Besitzer gekoppelt")
    return True, f"✅ Verbunden, {name}. Ab jetzt bekommst du von mir den vollen Jarvis (mit Werkzeugen)."


# ---------------- Discord-Aktionen: Rollen vergeben, Nachrichten aufräumen ----------------
async def _dc_member(g, nutzer: str):
    n = str(nutzer or "").strip().lstrip("@")
    m = _re.match(r"^<@!?(\d+)>$", n) or _re.match(r"^(\d{15,22})$", n)
    if m:
        uid = int(m.group(1))
        mem = g.get_member(uid)
        if mem is None:
            try:
                mem = await g.fetch_member(uid)
            except Exception:  # noqa: BLE001
                mem = None
        return mem
    if not n:
        return None
    try:
        found = await g.query_members(query=n[:32], limit=10)
    except Exception:  # noqa: BLE001
        found = [x for x in g.members if n.lower() in (x.display_name.lower() + " " + x.name.lower())]
    return _pc_best(n, [(f"{x.display_name}", x) for x in found] + [(x.name, x) for x in found]) or (found[0] if found else None)


def _dc_role(g, rolle: str):
    r = str(rolle or "").strip().lstrip("@")
    m = _re.match(r"^<@&(\d+)>$", r) or _re.match(r"^(\d{15,22})$", r)
    if m:
        return g.get_role(int(m.group(1)))
    return _pc_best(r, [(x.name, x) for x in g.roles if not x.is_default() and not x.managed])


async def dc_rolle(bot: str, nutzer: str, rolle: str, aktion: str = "geben", server: str = "", grund: str = "Jarvis") -> dict:
    b = _dc_bot(bot)
    cl = (_dc_run.get(b["id"]) or {}).get("client") if b else None
    if not b or not cl or _dc_status(b["id"]) != "online":
        return {"fehler": "Kein Discord-Bot online."}
    guilds = [g for g in cl.guilds if not server or _pc_norm(server) in _pc_norm(g.name)] or list(cl.guilds)
    nehmen = _pc_norm(aktion).startswith(("nehm", "entzieh", "weg", "entfern", "remove"))
    for g in guilds:
        role = _dc_role(g, rolle)
        if not role:
            continue
        mem = await _dc_member(g, nutzer)
        if not mem:
            return {"fehler": f"„{nutzer}“ finde ich auf {g.name} nicht."}
        try:
            if nehmen:
                await mem.remove_roles(role, reason=grund[:200])
            else:
                await mem.add_roles(role, reason=grund[:200])
        except Exception as exc:  # noqa: BLE001
            return {"fehler": f"Ging nicht ({str(exc)[:120]}). Die Bot-Rolle muss in den Server-Einstellungen über „{role.name}“ stehen und „Rollen verwalten“ haben."}
        event(f"Discord: {mem.display_name} {'verliert' if nehmen else 'bekommt'} Rolle {role.name} ({g.name})")
        return {"ok": True, "meldung": f"{mem.display_name} hat die Rolle „{role.name}“ auf {g.name} {'nicht mehr' if nehmen else 'jetzt'}."}
    return {"fehler": f"Die Rolle „{rolle}“ gibt es auf {', '.join(g.name for g in guilds) or 'keinem Server'} nicht."}


# ---------------- Steuern von devsven.de: Kanal, 24/7, Status, Spitzname, Aufräumen, Verschieben (17.12.2026) ----------------
def _dc_client(bid: str):
    b = _dc_bot(bid)
    cl = (_dc_run.get(b["id"]) or {}).get("client") if b else None
    return (b, cl) if b and cl and _dc_status(b["id"]) == "online" else (b, None)


def _dc_voice_by_id(cl, kanal: str):
    k = _re.sub(r"\D", "", str(kanal or ""))
    c = cl.get_channel(int(k)) if k else None
    return c if c is not None and hasattr(c, "connect") else None


_dc_bleiben_lock: dict = {}
DC_VERIFY_PATH = "/_scripts/php/Auth/discord.php?start=1&auto=1"  # devsven.de: eingeloggt → Discord verbinden, sonst Login/Registrierung mit Discord


def _dc_verify_url() -> str:
    x = _dsv_sys()
    if not x:
        return ""
    return _re.sub(r"/_scripts/.*$", "", _sys_http_url(x["url"]).rstrip("/")) + DC_VERIFY_PATH


def _dc_verify_view(discord, url: str):
    v = discord.ui.View(timeout=None)
    v.add_item(discord.ui.Button(label="Mit devsven.de verifizieren", url=url, emoji="✅"))
    return v


async def dc_verify_post(bot: str, kanal: str, text: str = "") -> dict:
    """Verifizieren-Nachricht mit Link-Knopf in einen Textkanal schreiben (und anpinnen, wenn erlaubt)."""
    b, cl = _dc_client(bot)
    if not cl:
        return {"fehler": "Bot ist nicht online."}
    k = _re.sub(r"\D", "", str(kanal or ""))
    ch = cl.get_channel(int(k)) if k else None
    if ch is None or not hasattr(ch, "send"):
        return {"fehler": "Textkanal nicht gefunden."}
    url = _dc_verify_url()
    if not url:
        return {"fehler": "devsven.de ist nicht verbunden."}
    text = (text or "").strip()[:1500] or ("👋 **Willkommen!** Verbinde dein Discord mit deinem devsven.de-Konto, "
                                           "dann bekommst du hier automatisch deine Rolle und Rechte. Neu? Einfach mit Discord registrieren.")
    try:
        msg = await ch.send(text, view=_dc_verify_view(_dc_lib(), url))
    except Exception as exc:  # noqa: BLE001
        return {"fehler": f"Senden ging nicht: {str(exc)[:150]}"}
    try:
        await msg.pin(reason="Verifizieren")
    except Exception:  # noqa: BLE001
        pass
    return {"ok": True, "meldung": f"Verifizieren-Nachricht in #{ch.name} geschrieben."}


async def _dc_bleiben(bid: str, warten: float = 0.0) -> None:
    """24/7: Bot in seinen Bleiben-Kanal bringen, falls er woanders oder gar nicht ist (nicht mitten in der Musik woanders)."""
    if warten:
        await asyncio.sleep(warten)
    b, cl = _dc_client(bid)
    if not cl:
        return
    st = (b.get("status_text") or "/hilfe · Jarvis")[:120]
    if _dc_run[b["id"]].get("status_gesetzt") != st:
        try:
            discord = _dc_lib()
            await cl.change_presence(activity=discord.Activity(type=discord.ActivityType.listening, name=st))
            _dc_run[b["id"]]["status_gesetzt"] = st
        except Exception as exc:  # noqa: BLE001
            print(f"[Discord] Status: {exc!r}", flush=True)
    ch = _dc_voice_by_id(cl, b.get("bleiben_kanal") or "")
    if not ch:
        return
    lock = _dc_bleiben_lock.setdefault(b["id"], asyncio.Lock())
    if lock.locked():
        return
    rz = _dc_run[b["id"]]
    fz = rz.get("bleiben_fehler") or {}
    if fz and time.time() < fz.get("bis", 0):
        return  # nach Fehlschlag warten (wird länger: 1, 2, 4 … bis 15 Minuten)
    async with lock:
        vc = ch.guild.voice_client
        try:
            if vc and vc.channel and vc.channel.id == ch.id and vc.is_connected():
                return
            if vc and vc.channel and vc.is_connected():
                p = _dc_player.get((b["id"], ch.guild.id)) or {}
                if p.get("cur") and (vc.is_playing() or vc.is_paused()):
                    return  # spielt gerade woanders: nach der Musik zurück
            await _dc_verbinden(ch)
            rz.pop("bleiben_fehler", None)
            event(f"Discord: {b.get('name')} ist im 24/7-Kanal {ch.name}")
        except Exception as exc:  # noqa: BLE001
            g = _dc_vgrund(exc)
            n = int(fz.get("n") or 0) + 1
            rz["bleiben_fehler"] = {"n": n, "grund": g, "t": time.time(), "bis": time.time() + min(900, 60 * 2 ** (n - 1))}
            if g != fz.get("grund") or n in (1, 5) or n % 10 == 0:
                print(f"[Discord] 24/7-Kanal {b.get('name')} › {ch.name}: {g}"
                      + (f" (Versuch {n}, nächster in {int(min(900, 60 * 2 ** (n - 1)) / 60)} min)" if n > 1 else ""), flush=True)
                if g != fz.get("grund"):
                    event(f"Discord: {b.get('name')} kommt nicht in den 24/7-Kanal {ch.name}: {g[:160]}")


async def dc_beitreten(bot: str, kanal: str) -> dict:
    b, cl = _dc_client(bot)
    if not cl:
        return {"fehler": "Bot ist nicht online."}
    ch = _dc_voice_by_id(cl, kanal)
    if not ch:
        return {"fehler": "Sprachkanal nicht gefunden."}
    try:
        await _dc_verbinden(ch)
    except Exception as exc:  # noqa: BLE001
        return {"fehler": f"Ich komme nicht in „{ch.name}“: {_dc_vgrund(exc)}"}
    p = _dc_player.get((b["id"], ch.guild.id))
    if p:
        p["kanal_name"] = ch.name
    return {"ok": True, "meldung": f"„{b.get('name')}“ ist jetzt in {ch.guild.name} › {ch.name}."}


async def dc_verlassen(bot: str, server: str = "") -> dict:
    b, cl = _dc_client(bot)
    if not cl:
        return {"fehler": "Bot ist nicht online."}
    n = 0
    for g in cl.guilds:
        if server and str(g.id) != server:
            continue
        if g.voice_client:
            p = _dc_player.get((b["id"], g.id))
            if p:
                p["queue"].clear()
                p["cur"] = None
                p["gen"] += 1
            await g.voice_client.disconnect(force=True)
            n += 1
    return {"ok": True, "meldung": "Sprachkanal verlassen." if n else "War in keinem Sprachkanal."}


async def dc_spitzname(bot: str, name: str, server: str = "") -> dict:
    b, cl = _dc_client(bot)
    if not cl:
        return {"fehler": "Bot ist nicht online."}
    name = (name or "").strip()[:32] or None
    fertig = []
    for g in cl.guilds:
        if server and str(g.id) != server:
            continue
        try:
            await g.me.edit(nick=name)
            fertig.append(g.name)
        except Exception as exc:  # noqa: BLE001
            return {"fehler": f"Spitzname auf {g.name} ging nicht ({str(exc)[:120]}). Der Bot braucht „Spitznamen ändern“."}
    return {"ok": True, "meldung": (f"Spitzname „{name}“" if name else "Spitzname entfernt") + f" auf {', '.join(fertig) or 'keinem Server'}."}


def _dc_bild(b64: str) -> bytes | None:
    """Bild von devsven.de (Base64, auch data:-URL) → Bytes; nur PNG/JPG/GIF/WEBP bis 8 MB."""
    x = str(b64 or "").strip()
    if "," in x[:80] and x.startswith("data:"):
        x = x.split(",", 1)[1]
    try:
        raw = base64.b64decode(x, validate=False)
    except Exception:  # noqa: BLE001
        return None
    if not raw or len(raw) > 8 * 1024 * 1024:
        return None
    if raw[:8] == b"\x89PNG\r\n\x1a\n" or raw[:3] == b"\xff\xd8\xff" or raw[:6] in (b"GIF87a", b"GIF89a") or (raw[:4] == b"RIFF" and raw[8:12] == b"WEBP"):
        return raw
    return None


async def _dc_profil_lesen(bid: str) -> None:
    """Banner-URL und Info-Text („Über mich“) bei Discord lesen und für den Abgleich mit devsven.de merken."""
    b, cl = _dc_client(bid)
    if not cl or not cl.user:
        return
    r = _dc_run.setdefault(bid, {})
    r["profil_t"] = time.time()
    try:
        u = await cl.fetch_user(cl.user.id)  # Banner steht nur im vollen Benutzer
        r["banner"] = str(u.banner.url) if getattr(u, "banner", None) else ""
    except Exception as exc:  # noqa: BLE001
        print(f"[Discord] Banner lesen: {exc!r}", flush=True)
    try:
        app = await cl.application_info()
        r["profil_info"] = str(app.description or "")
    except Exception as exc:  # noqa: BLE001
        print(f"[Discord] Info lesen: {exc!r}", flush=True)


async def dc_profil(bot: str, name: str = "", avatar: str = "", banner: str = "", info: str | None = None,
                    avatar_weg: bool = False, banner_weg: bool = False) -> dict:
    """Profil des Bots bei Discord ändern: Name, Profilbild, Banner, Info-Text („Über mich“ = App-Beschreibung)."""
    b, cl = _dc_client(bot)
    if not cl:
        return {"fehler": "Bot ist nicht online."}
    kw, teile = {}, []
    name = (name or "").strip()[:32]
    if name and name != cl.user.name:
        if len(name) < 2:
            return {"fehler": "Name: mindestens 2 Zeichen."}
        kw["username"] = name
        teile.append(f"Name „{name}“")
    for feld, wert, weg, txt in (("avatar", avatar, avatar_weg, "Profilbild"), ("banner", banner, banner_weg, "Banner")):
        if weg:
            kw[feld] = None
            teile.append(f"{txt} entfernt")
        elif wert:
            raw = _dc_bild(wert)
            if raw is None:
                return {"fehler": f"{txt}: nur PNG, JPG, GIF oder WEBP bis 8 MB."}
            kw[feld] = raw
            teile.append(txt)
    if kw:
        try:
            await cl.user.edit(**kw)
        except Exception as exc:  # noqa: BLE001
            t = str(exc)
            if "429" in t or "rate" in t.lower() or "too fast" in t.lower():
                return {"fehler": "Discord bremst: Name/Bild nur etwa 2-mal pro Stunde änderbar. Bitte später nochmal."}
            return {"fehler": f"Profil ging nicht ({t[:150]})."}
    if info is not None:
        try:
            from discord.http import Route
            await cl.http.request(Route("PATCH", "/applications/@me"), json={"description": str(info)[:400]})
            teile.append("Info-Text")
        except Exception as exc:  # noqa: BLE001
            return {"fehler": f"Info-Text ging nicht ({str(exc)[:150]})."}
    if not teile:
        return {"ok": True, "meldung": "Nichts geändert."}
    if kw.get("username"):
        b["name"] = name
        b["geaendert"] = time.time()
        _dc_save_bots([b if x["id"] == b["id"] else x for x in _dc_bots()])
    if "avatar" in kw:
        b["avatar"] = str(cl.user.display_avatar.url) if cl.user.avatar else ""
        _dc_save_bots([b if x["id"] == b["id"] else x for x in _dc_bots()])
    await _dc_profil_lesen(b["id"])
    return {"ok": True, "meldung": "Profil geändert: " + ", ".join(teile) + "."}


DC_ROLLEN_DATEN = [  # Verknüpfte Rollen (Linked Roles): Bedingungen, die Server-Rollen verlangen können
    {"type": 7, "key": "verifiziert", "name": "Verifiziert", "description": "Mit devsven.de verifiziert",
     "name_localizations": {"de": "Verifiziert"}, "description_localizations": {"de": "Mit devsven.de verifiziert"}},
    {"type": 3, "key": "gruppe", "name": "devsven group", "description": "devsven.de group ID equals",
     "name_localizations": {"de": "devsven-Gruppe"}, "description_localizations": {"de": "devsven.de-Gruppe (ID) ist gleich"}},
    {"type": 6, "key": "konto_seit", "name": "Account age (days)", "description": "devsven.de account for at least … days",
     "name_localizations": {"de": "Konto seit (Tage)"}, "description_localizations": {"de": "devsven.de-Konto seit mindestens … Tagen"}},
]


async def dc_rollen_daten(bot: str) -> dict:
    """Bedingungen für Verknüpfte Rollen bei Discord anmelden (einmalig je Bot, mit Bot-Token)."""
    b, cl = _dc_client(bot)
    if not cl:
        return {"fehler": "Bot ist nicht online."}
    try:
        from discord.http import Route
        app = cl.application_id or b.get("app_id")
        await cl.http.request(Route("PUT", "/applications/{a}/role-connections/metadata", a=app), json=DC_ROLLEN_DATEN)
    except Exception as exc:  # noqa: BLE001
        return {"fehler": f"Verknüpfte Rollen ging nicht ({str(exc)[:150]})."}
    return {"ok": True, "meldung": "Verknüpfte Rollen angemeldet: Verifiziert, devsven-Gruppe, Konto seit. Jetzt in Discord unter Servereinstellungen › Rollen › Links eintragen."}


async def dc_sprache(bot: str, nutzer: str, was: str, von: str = "devsven.de") -> dict:
    """Moderation im Sprachkanal: stumm/laut (Mikro), taub/hoeren (Ton), trennen (aus dem Sprachkanal werfen)."""
    b, cl = _dc_client(bot)
    if not cl:
        return {"fehler": "Bot ist nicht online."}
    was = _pc_norm(was).replace(" ", "")
    kw = {"stumm": {"mute": True}, "laut": {"mute": False}, "taub": {"deafen": True}, "hoeren": {"deafen": False}, "trennen": {"voice_channel": None}}.get(was)
    if kw is None:
        return {"fehler": "Aktion: stumm, laut, taub, hoeren oder trennen."}
    for g in cl.guilds:
        mem = await _dc_member(g, nutzer)
        if not mem:
            continue
        if not getattr(mem, "voice", None) or not mem.voice.channel:
            return {"fehler": f"{mem.display_name} ist in keinem Sprachkanal."}
        try:
            await mem.edit(reason=f"devsven.de ({von})", **kw)
        except Exception as exc:  # noqa: BLE001
            return {"fehler": f"Ging nicht ({str(exc)[:120]}). Der Bot braucht „Mitglieder stummschalten/taub schalten/verschieben“ – einmal neu einladen."}
        return {"ok": True, "meldung": {"stumm": f"{mem.display_name} ist stumm.", "laut": f"{mem.display_name} darf wieder sprechen.",
                                        "taub": f"{mem.display_name} hört nichts mehr.", "hoeren": f"{mem.display_name} hört wieder.",
                                        "trennen": f"{mem.display_name} aus dem Sprachkanal genommen."}[was]}
    return {"fehler": "Person nicht gefunden."}


async def dc_aufraeumen(bot: str, kanal: str, anzahl: int, von: str = "devsven.de") -> dict:
    b, cl = _dc_client(bot)
    if not cl:
        return {"fehler": "Bot ist nicht online."}
    k = _re.sub(r"\D", "", str(kanal or ""))
    ch = cl.get_channel(int(k)) if k else None
    if ch is None or not hasattr(ch, "purge"):
        return {"fehler": "Textkanal nicht gefunden."}
    anzahl = max(1, min(100, int(anzahl or 10)))
    try:
        weg = await ch.purge(limit=anzahl, reason=f"{von} über devsven.de")
    except Exception as exc:  # noqa: BLE001
        return {"fehler": f"Aufräumen ging nicht ({str(exc)[:120]}). Der Bot braucht „Nachrichten verwalten“."}
    event(f"Discord: {len(weg)} Nachrichten in #{ch.name} gelöscht ({von})")
    return {"ok": True, "meldung": f"{len(weg)} Nachrichten in #{ch.name} gelöscht."}


async def dc_verschieben(bot: str, nutzer: str, kanal: str, von: str = "devsven.de") -> dict:
    b, cl = _dc_client(bot)
    if not cl:
        return {"fehler": "Bot ist nicht online."}
    ch = _dc_voice_by_id(cl, kanal)
    if not ch:
        return {"fehler": "Ziel-Sprachkanal nicht gefunden."}
    mem = await _dc_member(ch.guild, nutzer)
    if not mem:
        return {"fehler": f"„{nutzer}“ finde ich auf {ch.guild.name} nicht."}
    if not mem.voice or not mem.voice.channel:
        return {"fehler": f"{mem.display_name} ist in keinem Sprachkanal."}
    try:
        await mem.move_to(ch, reason=f"{von} über devsven.de")
    except Exception as exc:  # noqa: BLE001
        return {"fehler": f"Verschieben ging nicht ({str(exc)[:120]}). Der Bot braucht „Mitglieder verschieben“."}
    return {"ok": True, "meldung": f"{mem.display_name} ist jetzt in {ch.name}."}


# ---------------- devsven.de: Seite Inhalte → Discord-Bots (Abgleich, Befehle, Konten verknüpfen) ----------------
# Schnittstelle auf devsven: /_scripts/php/interface/discord_jarvis.php, gleicher Schlüssel wie die App-Überwachung.
# Jarvis gleicht alle 10 s ab: schickt Bots (ohne Token) + Status, holt Änderungen/neue Bots (Token nur einmal, danach
# löscht devsven ihn), Befehle (Start/Stopp/Abspielen …), Konto-Verknüpfungen (Discord-ID ↔ devsven-Benutzer + Gruppe).
DC_DSV_PATH = "/_scripts/php/interface/discord_jarvis.php"
_dc_sync: dict = {"t": 0.0, "ok": None, "fehler": "", "erledigt": [], "token_ok": [], "naechst": 0.0}
_dc_rolle_done: set = set()


async def _dc_dsv(aktion: str, **kw) -> dict:
    x = _dsv_sys()
    if not x:
        raise DsvError("devsven.de ist nicht verbunden (Zugangsdaten → Apps von devsven.de).")
    base = _re.sub(r"/_scripts/.*$", "", _sys_http_url(x["url"]).rstrip("/"))
    try:
        return await _dsv_call({**x, "url": base + DC_DSV_PATH}, aktion, timeout=30.0, **kw)
    except DsvError as exc:
        raise DsvError(str(exc).replace("apps_jarvis.php", "discord_jarvis.php"))


def _dc_sync_bot(b: dict) -> dict:
    v = _dc_view(b)
    v.pop("token_ende", None)
    v["server"] = [{k: g[k] for k in ("id", "name", "sprach", "text", "rollen", "verbunden", "laeuft")} for g in v["server"]]
    v["hinweis"] = (_dc_run.get(b["id"]) or {}).get("hinweis", "")
    return v


_dc_pakete_cache: dict = {}


async def _dc_pakete_kurz() -> dict:
    """Paket-Stand für den Abgleich, höchstens alle 5 Min. neu (sonst wartet jeder Abgleich auf einen freien Hilfs-Thread)."""
    if _dc_pakete_cache.get("t", 0) > time.time() - 300 and _dc_pakete_cache.get("v"):
        return _dc_pakete_cache["v"]
    v = await asyncio.to_thread(_dc_pakete)
    _dc_pakete_cache.update(t=time.time(), v=v)
    return v


def dc_sync_anstossen() -> None:
    """Sofort abgleichen (z. B. weil devsven.de gerade einen Befehl gespeichert hat), nicht erst nach 10 s."""
    _dc_sync["naechst"] = 0.0
    ev = _dc_sync.get("wecker")
    if ev is not None:
        ev.set()


async def dc_dsv_sync() -> dict:
    """Ein Abgleich mit devsven.de."""
    gone = list(_kv_get("discord_geloescht", []) or [])
    raus = _dca_sync_raus()
    n_erl = len(_dc_sync["erledigt"])  # Befehle laufen nebenher: was während des Abgleichs fertig wird, geht beim nächsten mit
    j = await _dc_dsv("sync", bots=[_dc_sync_bot(b) for b in _dc_bots()], geloescht=gone, erledigt=_dc_sync["erledigt"][:n_erl][-50:],
                      token_ok=_dc_sync["token_ok"], besitzer=_dc_owners(),
                      log=[dict(x, antwort="(privat – nur in Jarvis)") if x.get("voll") else x for x in (_kv_get("discord_log", []) or [])[-30:]],
                      pakete=await _dc_pakete_kurz(), rechte={k: list(v) for k, v in DC_RECHTE.items()},
                      **{k: v for k, v in raus.items() if not k.startswith("_")})
    del _dc_sync["erledigt"][:n_erl]
    _dc_sync.update(t=time.time(), ok=True, fehler="", token_ok=[])
    if gone:
        _kv_set("discord_geloescht", [x for x in (_kv_get("discord_geloescht", []) or []) if x not in gone])
    _kv_set("discord_dsv_links", [x for x in (j.get("verknuepfungen") or []) if isinstance(x, dict)])
    _kv_set("discord_dsv_gruppen", [x for x in (j.get("gruppen") or []) if isinstance(x, dict)])
    neu_start = []
    for rb in j.get("bots") or []:
        if not isinstance(rb, dict) or not rb.get("id"):
            continue
        bl = _dc_bots()
        loc = next((x for x in bl if x["id"] == rb["id"]), None)
        tok = str(rb.get("token") or "").strip()
        if not loc:
            if not tok:
                continue
            try:
                info = await _dc_check_token(tok)
            except RuntimeError as exc:
                _dc_sync["erledigt"].append({"id": "token:" + rb["id"], "ok": False, "meldung": str(exc)})
                continue
            if any(x.get("app_id") == info["app_id"] for x in bl):
                _dc_sync["token_ok"].append(rb["id"])
                continue
            loc = {"id": str(rb["id"])[:40], "token": info["token"], "app_id": info["app_id"], "user_id": info["user_id"], "avatar": info["avatar"],
                   "name": info["name"], "rolle": "beides", "prefix": "!", "autostart": True, "jarvis": True, "lautstaerke": 60,
                   "gruppen": [dict(g, rechte=dict(g["rechte"])) for g in DC_STD_GRUPPEN], "standard_gruppe": "mitglied",
                   "nachrichten_intent": bool(info.get("nachrichten_intent")), "mitglieder_intent": bool(info.get("mitglieder_intent")), "created": time.time()}
            _dc_apply(loc, rb)
            loc.update(geaendert=float(rb.get("geaendert") or time.time()), quelle="devsven")
            bl.append(loc)
            _dc_save_bots(bl)
            _dc_sync["token_ok"].append(rb["id"])
            event(f"Discord: Bot „{loc['name']}“ von devsven.de angelegt")
            if loc.get("autostart", True):
                neu_start.append(loc["id"])
            continue
        if tok and tok != loc.get("token"):
            try:
                info = await _dc_check_token(tok)
                loc.update(token=info["token"], app_id=info["app_id"], avatar=info["avatar"], nachrichten_intent=bool(info.get("nachrichten_intent")),
                           mitglieder_intent=bool(info.get("mitglieder_intent")))
                neu_start.append(loc["id"])
            except RuntimeError as exc:
                _dc_sync["erledigt"].append({"id": "token:" + rb["id"], "ok": False, "meldung": str(exc)})
            _dc_sync["token_ok"].append(rb["id"])
        if float(rb.get("geaendert") or 0) > float(loc.get("geaendert") or 0):
            alt_name = loc.get("name")
            _dc_apply(loc, rb)
            loc.update(geaendert=float(rb["geaendert"]), quelle="devsven")
            if loc.get("name") != alt_name and _dc_status(loc["id"]) == "online":
                cl = _dc_run[loc["id"]].get("client")
                try:
                    await cl.user.edit(username=loc["name"][:32])
                except Exception as exc:  # noqa: BLE001
                    print(f"[Discord] Name: {exc}", flush=True)
        _dc_save_bots(bl)
    for bid in j.get("geloescht") or []:
        if _dc_bot(str(bid)) and _dc_bot(str(bid))["id"] == str(bid):
            await dc_stop(str(bid))
            _dc_save_bots([x for x in _dc_bots() if x["id"] != str(bid)])
            _dc_run.pop(str(bid), None)
    for bid in neu_start:
        await dc_stop(bid)
        await dc_start(bid)
    befehle = [c for c in (j.get("befehle") or []) if isinstance(c, dict)]
    if befehle:  # Sven 20.12.: „manchmal kommen Befehle nach 5 Min an“ -> Befehle blockieren den Abgleich nicht mehr
        asyncio.ensure_future(_dc_befehle_kette(befehle))
    if not _dc_rollen_lauf.get("an"):  # Rollen vergeben kann bei vielen Mitgliedern dauern: nebenher, nie doppelt
        asyncio.ensure_future(_dc_auto_rollen_nebenher())
    for b in _dc_bots():
        if _dc_status(b["id"]) == "online":
            asyncio.create_task(_dc_bleiben(b["id"]))  # nicht warten: Sprachverbindung darf den Abgleich nicht aufhalten
            if time.time() - float((_dc_run.get(b["id"]) or {}).get("profil_t") or 0) > 300:  # Banner/Info alle 5 Min neu lesen
                asyncio.create_task(_dc_profil_lesen(b["id"]))
    await _dca_sync_rein(j, raus)
    return {"ok": True, "bots": len(_dc_bots()), "befehle": len(j.get("befehle") or [])}


DC_BEFEHL_WARTEN = 8.0
_dc_befehl_sperre: dict = {}
_dc_rollen_lauf: dict = {"an": False}


async def _dc_auto_rollen_nebenher() -> None:
    _dc_rollen_lauf["an"] = True
    try:
        await _dc_auto_rollen()
    except Exception as exc:  # noqa: BLE001
        print(f"[Discord] Rollen: {exc!r}", flush=True)
    finally:
        _dc_rollen_lauf["an"] = False


async def _dc_befehle_kette(befehle: list) -> None:
    """Befehle von devsven.de der Reihe nach ausführen, neben dem Abgleich. Ergebnisse gehen gleich mit dem nächsten
    (sofort angestoßenen) Abgleich zurück. Ein langsamer Befehl (Abspielen) hält die nächsten höchstens 8 s auf."""
    sperre = _dc_befehl_sperre.get("l")
    if sperre is None:
        sperre = _dc_befehl_sperre["l"] = asyncio.Lock()
    async with sperre:
        for c in befehle:
            try:
                r = await _dc_befehl_kurz(c)
            except Exception as exc:  # noqa: BLE001
                r = {"ok": False, "meldung": str(exc)[:300]}
            _dc_sync["erledigt"].append({"id": c.get("id"), **r})
            dc_sync_anstossen()


async def _dc_befehl_kurz(c: dict) -> dict:
    """Befehl von devsven.de: höchstens DC_BEFEHL_WARTEN Sekunden warten, dann im Hintergrund weiterlaufen lassen.
    Abspielen kann dauern (YouTube-Umwege, Sprachverbindung) und darf den Abgleich nicht blockieren."""
    task = asyncio.ensure_future(_dc_befehl(c))
    try:
        return await asyncio.wait_for(asyncio.shield(task), timeout=DC_BEFEHL_WARTEN)
    except asyncio.TimeoutError:
        def _fertig(t):
            try:
                r = t.result()
                if isinstance(r, dict) and r.get("fehler"):
                    print(f"[Discord] Befehl {c.get('aktion') or c.get('was') or ''}: {r['fehler']}", flush=True)
            except Exception as exc:  # noqa: BLE001
                print(f"[Discord] Befehl im Hintergrund: {exc!r}", flush=True)
        task.add_done_callback(_fertig)
        return {"ok": True, "meldung": "Läuft, das dauert einen Moment."}


async def _dc_befehl(c: dict) -> dict:
    a, bid = str(c.get("aktion") or ""), str(c.get("bot") or "")
    try:
        if a == "start":
            r = await dc_start(bid)
        elif a == "stop":
            r = await dc_stop(bid)
        elif a == "neustart":
            await dc_stop(bid)
            r = await dc_start(bid)
        elif a == "play":
            r = await dc_play(str(c.get("suche") or ""), bid, str(c.get("server") or ""), str(c.get("kanal") or ""), str(c.get("von") or "devsven.de"),
                              str(c.get("quelle") or ""), sofort=bool(c.get("sofort")))
        elif a == "steuern":
            w = c.get("wert")
            r = await dc_control(bid, str(c.get("was") or ""), _dc_wert(w), int(c.get("gid") or 0) if str(c.get("gid") or "").isdigit() else 0)
        elif a == "nachricht":
            r = await dc_send(str(c.get("text") or ""), bid, str(c.get("server") or ""), str(c.get("kanal") or ""))
        elif a == "rolle":
            r = await dc_rolle(bid, str(c.get("nutzer") or ""), str(c.get("rolle") or ""), str(c.get("was") or "geben"), str(c.get("server") or ""),
                               f"devsven.de ({c.get('von') or 'Website'})")
        elif a == "beitreten":
            r = await dc_beitreten(bid, str(c.get("kanal") or ""))
        elif a == "verlassen":
            r = await dc_verlassen(bid, str(c.get("server") or ""))
        elif a == "spitzname":
            r = await dc_spitzname(bid, str(c.get("name") or ""), str(c.get("server") or ""))
        elif a == "aufraeumen":
            r = await dc_aufraeumen(bid, str(c.get("kanal") or ""), int(c.get("anzahl") or 0), str(c.get("von") or "devsven.de"))
        elif a == "verifizieren_nachricht":
            r = await dc_verify_post(bid, str(c.get("kanal") or ""), str(c.get("text") or ""))
        elif a == "profil":
            r = await dc_profil(bid, str(c.get("name") or ""), str(c.get("avatar") or ""), str(c.get("banner") or ""),
                                c.get("info") if isinstance(c.get("info"), str) else None, bool(c.get("avatar_weg")), bool(c.get("banner_weg")))
        elif a == "rollen_daten":
            r = await dc_rollen_daten(bid)
        elif a == "sprache":
            r = await dc_sprache(bid, str(c.get("nutzer") or ""), str(c.get("was") or ""), str(c.get("von") or "devsven.de"))
        elif a == "rollen_sync":
            r = await dc_rollen_sync(bid, von=str(c.get("von") or "devsven.de"))
        elif a == "verschieben":
            r = await dc_verschieben(bid, str(c.get("nutzer") or ""), str(c.get("kanal") or ""), str(c.get("von") or "devsven.de"))
        elif a == "loeschen":
            await dc_stop(bid)
            _dc_save_bots([x for x in _dc_bots() if x["id"] != bid])
            r = {"ok": True, "meldung": "Bot entfernt."}
        elif a == "pruefen":  # „Danach neu prüfen“ (Intents) von devsven.de
            r = await dca_pruefen_neustart(bid)
        elif a == "auto":  # Automatik-Aktion von devsven.de (Rollen-Knöpfe, Umfrage, Event, AutoMod, Moderieren, Planen …)
            w = c.get("werte") if isinstance(c.get("werte"), dict) else {}
            r = await dca_aktion(bid, str(c.get("was") or ""), w, "devsven.de · " + str(c.get("von") or ""))
        else:
            r = {"fehler": "Unbekannter Befehl."}
    except Exception as exc:  # noqa: BLE001
        r = {"fehler": str(exc)[:200]}
    return {"ok": not r.get("fehler"), "meldung": str(r.get("meldung") or r.get("fehler") or "")[:500]}


async def _dc_auto_rollen() -> None:
    """devsven-Gruppe → Bot-Gruppe → Discord-Rolle automatisch vergeben (für verknüpfte Konten), dazu die Rolle „verifiziert“."""
    links = list(_dc_links().values())
    if not links and not any(b.get("rollen_sync") for b in _dc_bots()):
        return
    for b in _dc_bots():
        cl = (_dc_run.get(b["id"]) or {}).get("client")
        if not cl or _dc_status(b["id"]) != "online":
            continue
        vr = str(b.get("verifiziert_rolle") or "")
        if vr.isdigit():
            for gu in cl.guilds:
                role = gu.get_role(int(vr))
                if not role:
                    continue
                for ln in links:
                    key = (gu.id, str(ln.get("discord_id")), vr)
                    if not str(ln.get("discord_id") or "").isdigit() or key in _dc_rolle_done:
                        continue
                    _dc_rolle_done.add(key)
                    mem = await _dc_member(gu, ln["discord_id"])
                    if mem and role not in mem.roles:
                        try:
                            await mem.add_roles(role, reason="mit devsven.de verifiziert")
                            event(f"Discord: {mem.display_name} ist verifiziert ({role.name})")
                        except Exception as exc:  # noqa: BLE001
                            print(f"[Discord] Verifiziert-Rolle: {exc}", flush=True)
        for g in _dc_gruppen(b):
            if not g["rolle_geben"] or not g["devsven_gruppen"]:
                continue
            dg = {str(x) for x in g["devsven_gruppen"]} | {_pc_norm(x) for x in g["devsven_gruppen"]}
            for ln in links:
                if not ({str(ln.get("gruppe_id") or ""), _pc_norm(str(ln.get("gruppe") or ""))} & dg) or not str(ln.get("discord_id") or "").isdigit():
                    continue
                for gu in cl.guilds:
                    key = (gu.id, ln["discord_id"], g["rolle_geben"])
                    role = gu.get_role(int(g["rolle_geben"])) if g["rolle_geben"].isdigit() else _dc_role(gu, g["rolle_geben"])
                    if not role or key in _dc_rolle_done:
                        continue
                    _dc_rolle_done.add(key)
                    mem = await _dc_member(gu, ln["discord_id"])
                    if mem and role not in mem.roles:
                        try:
                            await mem.add_roles(role, reason=f"devsven-Gruppe {ln.get('gruppe')}")
                            event(f"Discord: {mem.display_name} bekommt {role.name} (devsven-Gruppe {ln.get('gruppe')})")
                        except Exception as exc:  # noqa: BLE001
                            print(f"[Discord] Auto-Rolle: {exc}", flush=True)
        if b.get("rollen_sync"):
            try:
                await _dc_rollen_abgleich(b, cl)
            except Exception as exc:  # noqa: BLE001
                print(f"[Discord] Rollen-Sync: {exc!r}", flush=True)


# --- Gruppen/Rollen-Sync (devsven.de → Discord) -------------------------------------------------------------------
# Jede Bot-Gruppe, die an devsven-Gruppen gekoppelt ist, bekommt eine Discord-Rolle (vorhandene „Rolle geben“, sonst
# gleichnamige Rolle, sonst wird sie ohne Rechte angelegt). Verknüpfte Konten bekommen genau die Rollen ihrer
# devsven-Gruppe; Sync-Rollen anderer Gruppen und von getrennten Konten werden wieder entfernt. Andere Rollen bleiben.
_dc_sync_stand: dict = {}


def _dc_sync_gruppen(b: dict) -> list[dict]:
    return [g for g in _dc_gruppen(b) if g["devsven_gruppen"]]


async def _dc_sync_rolle(gu, g: dict, anlegen: bool):
    """Discord-Rolle einer Bot-Gruppe auf einem Server: (Rolle, neu angelegt?)."""
    rid = g["rolle_geben"]
    role = gu.get_role(int(rid)) if rid.isdigit() else (_dc_role(gu, rid) if rid else None)
    if not role:
        role = next((r for r in gu.roles if not r.is_default() and not r.managed and _pc_norm(r.name) == _pc_norm(g["name"])), None)
    if role or not anlegen:
        return role, False
    role = await gu.create_role(name=g["name"][:100], mentionable=False, hoist=False, reason="devsven.de: Gruppen-Sync")
    return role, True


async def _dc_rollen_abgleich(b: dict, cl, anlegen: bool = True) -> dict:
    gl = _dc_sync_gruppen(b)
    links = {str(x.get("discord_id")): x for x in _dc_links().values() if str(x.get("discord_id") or "").isdigit()}
    gesehen = {str(x) for x in (_kv_get("discord_sync_gesehen", []) or [])}
    st = {"neu": [], "gegeben": 0, "genommen": 0, "fehler": []}
    neue_ids = {}
    for gu in cl.guilds:
        rollen = {}
        for g in gl:
            try:
                role, neu = await _dc_sync_rolle(gu, g, anlegen)
            except Exception as exc:  # noqa: BLE001
                st["fehler"].append(f"{g['name']}: {str(exc)[:80]}")
                continue
            if role:
                rollen[g["id"]] = role
                if neu:
                    st["neu"].append(role.name)
                    event(f"Discord: Rolle „{role.name}“ für devsven-Gruppe angelegt ({gu.name})")
                if g["rolle_geben"] != str(role.id) and g["id"] not in neue_ids:
                    neue_ids[g["id"]] = str(role.id)
        sync_ids = {r.id for r in rollen.values()}
        for uid in set(links) | gesehen:
            ln = links.get(uid)
            dg = {str(ln.get("gruppe_id") or ""), _pc_norm(str(ln.get("gruppe") or ""))} - {""} if ln else set()
            soll = {rollen[g["id"]].id for g in gl if g["id"] in rollen
                    and dg & ({str(x) for x in g["devsven_gruppen"]} | {_pc_norm(x) for x in g["devsven_gruppen"]})}
            key = (gu.id, uid)
            if _dc_sync_stand.get(key) == (frozenset(soll), frozenset(sync_ids)):
                continue
            mem = gu.get_member(int(uid))
            if mem is None:
                try:
                    mem = await gu.fetch_member(int(uid))
                except Exception:  # noqa: BLE001 – nicht (mehr) auf dem Server
                    mem = None
            if not mem:
                _dc_sync_stand[key] = (frozenset(soll), frozenset(sync_ids))
                continue
            hat = {r.id for r in mem.roles}
            dazu = [gu.get_role(i) for i in soll - hat]
            weg = [gu.get_role(i) for i in (sync_ids & hat) - soll]
            if any(str(w.get("discord_id")) == uid for w in (_kv_get("dca_gruppen_wunsch", []) or [])):
                weg = []  # Discord → devsven läuft gerade (Rolle in Discord bekommen): erst die neue Gruppe abwarten
            try:
                if dazu:
                    await mem.add_roles(*[r for r in dazu if r], reason=f"devsven-Gruppe {ln.get('gruppe') if ln else '–'}")
                    st["gegeben"] += len(dazu)
                if weg:
                    await mem.remove_roles(*[r for r in weg if r], reason="devsven.de: Gruppe geändert/Konto getrennt")
                    st["genommen"] += len(weg)
                if dazu or weg:
                    event(f"Discord: {mem.display_name} Rollen abgeglichen (+{len(dazu)} −{len(weg)})")
                _dc_sync_stand[key] = (frozenset(soll), frozenset(sync_ids))
            except Exception as exc:  # noqa: BLE001
                st["fehler"].append(f"{mem.display_name}: {str(exc)[:80]}")
    _kv_set("discord_sync_gesehen", sorted(links))
    if neue_ids:  # Rollen-ID in der Bot-Gruppe merken → geht beim nächsten Abgleich an devsven.de zurück
        bl = _dc_bots()
        lb = next((x for x in bl if x["id"] == b["id"]), None)
        if lb:
            lb["gruppen"] = [dict(g, rolle_geben=neue_ids.get(g["id"], g["rolle_geben"])) for g in _dc_gruppen(lb)]
            lb["geaendert"] = time.time()
            _dc_save_bots(bl)
            b["gruppen"] = lb["gruppen"]
    return st


async def dc_rollen_sync(bot: str, von: str = "devsven.de") -> dict:
    """Knopf „Gruppen synchronisieren“: einmal alles abgleichen und ab jetzt automatisch."""
    b = _dc_bot(bot)
    cl = (_dc_run.get(b["id"]) or {}).get("client") if b else None
    if not b or not cl or _dc_status(b["id"]) != "online":
        return {"fehler": "Bot ist nicht online."}
    if not _dc_sync_gruppen(b):
        return {"fehler": "Keine Bot-Gruppe ist mit einer devsven-Gruppe gekoppelt."}
    if not b.get("rollen_sync"):
        bl = _dc_bots()
        lb = next((x for x in bl if x["id"] == b["id"]), None)
        if lb:
            lb.update(rollen_sync=True, geaendert=time.time())
            _dc_save_bots(bl)
            b = lb
    _dc_sync_stand.clear()
    st = await _dc_rollen_abgleich(b, cl)
    t = f"Synchronisiert: {len(_dc_sync_gruppen(b))} Gruppen"
    if st["neu"]:
        t += ", neue Rollen: " + ", ".join(st["neu"][:10])
    t += f", {st['gegeben']} vergeben, {st['genommen']} entfernt. Ab jetzt automatisch."
    if st["fehler"]:
        t += " Probleme: " + "; ".join(st["fehler"][:3]) + " (Bot-Rolle in Discord über die Gruppen-Rollen ziehen, Recht „Rollen verwalten“)."
    event(f"Discord: Gruppen-Sync von {von}")
    if st["fehler"] and not (st["gegeben"] or st["neu"] or st["genommen"]):
        return {"fehler": t}
    return {"ok": True, "meldung": t}


async def _dc_verknuepfen(code: str, uid, name: str) -> str:
    try:
        j = await _dc_dsv("verknuepfen", code=str(code).strip().upper()[:12], discord_id=str(uid), discord_name=name[:80])
    except DsvError as exc:
        return f"Das ging nicht: {exc}"
    links = [x for x in (_kv_get("discord_dsv_links", []) or []) if str(x.get("discord_id")) != str(uid)]
    links.append({"discord_id": str(uid), "discord_name": name, "benutzer": j.get("benutzer"), "gruppe_id": j.get("gruppe_id"), "gruppe": j.get("gruppe")})
    _kv_set("discord_dsv_links", links)
    _dc_rolle_done.clear()
    try:
        await _dc_auto_rollen()
    except Exception:  # noqa: BLE001
        pass
    return f"✅ Verknüpft mit devsven.de-Konto **{j.get('benutzer')}** (Gruppe {j.get('gruppe') or '–'})."


DC_SYNC_TAKT_S = 10.0  # normaler Abgleich mit devsven.de
DC_SYNC_FEHLER_S = 15.0  # nach Fehler wieder probieren (früher 60 s: dann zeigte devsven.de „antwortet nicht“ und sperrte die Knöpfe)
DC_SYNC_NACH_BEFEHL_S = 3.0  # nach Befehlen (z. B. nächster Titel) den neuen Stand noch einmal melden


async def _dc_sync_loop() -> None:
    ev = _dc_sync["wecker"] = asyncio.Event()
    letzter_fehler = ""
    while True:
        try:
            await asyncio.wait_for(ev.wait(), timeout=DC_SYNC_TAKT_S)
        except asyncio.TimeoutError:
            pass
        ev.clear()
        if time.time() < _dc_sync["naechst"] or not _dsv_sys() or _dc_extern():
            continue
        t0 = time.time()
        try:
            r = await dc_dsv_sync()
            if letzter_fehler:
                print("[Discord] Abgleich mit devsven.de geht wieder.", flush=True)
                letzter_fehler = ""
            dauer = time.time() - t0
            if dauer > 20:
                print(f"[Discord] Abgleich mit devsven.de dauerte {dauer:.0f} s (devsven.de oder der Server ist gerade langsam).", flush=True)
            if (r or {}).get("befehle"):  # Ergebnisse der Befehle gleich zurückmelden, nicht erst in 10 s
                ev.set()
                # nächster Titel lädt ein paar Sekunden: dann den neuen Stand noch einmal melden
                asyncio.get_running_loop().call_later(DC_SYNC_NACH_BEFEHL_S, ev.set)
        except Exception as exc:  # noqa: BLE001
            fehlt = isinstance(exc, DsvError) and "fehlt" in str(exc)
            _dc_sync.update(ok=False, fehler=str(exc)[:200], naechst=time.time() + (60 if fehlt else DC_SYNC_FEHLER_S))
            if str(exc)[:120] != letzter_fehler:
                letzter_fehler = str(exc)[:120]
                print(f"[Discord] Abgleich mit devsven.de: {str(exc)[:200]}", flush=True)


# ---------------- Starten / Stoppen ----------------
async def dc_start(bid: str) -> dict:
    b = _dc_bot(bid)
    if not b:
        return {"fehler": "Bot nicht gefunden."}
    if IS_PC:
        return {"fehler": "Discord-Bots laufen auf dem Server."}
    if _dc_extern():
        return {"fehler": "Die Discord-Bots laufen auf dem Botserver (Discord-Bots → Botserver)."}
    r = _dc_run.get(b["id"]) or {}
    if r.get("status") in ("online", "startet"):
        return {"ok": True, "meldung": f"„{b.get('name')}“ läuft schon."}
    try:
        discord = await asyncio.to_thread(_dc_lib)
    except Exception as exc:  # noqa: BLE001
        _dc_run[b["id"]] = {"status": "fehler", "fehler": str(exc)[:300]}
        return {"fehler": str(exc)[:300]}
    try:  # Intents im Portal könnten inzwischen an sein (Sven schaltet sie nach der Anleitung ein)
        info = await _dc_check_token(b["token"])
        if (bool(info.get("mitglieder_intent")), bool(info.get("nachrichten_intent"))) != (bool(b.get("mitglieder_intent")), bool(b.get("nachrichten_intent"))):
            bl = _dc_bots()
            for x in bl:
                if x["id"] == b["id"]:
                    x.update(mitglieder_intent=bool(info.get("mitglieder_intent")), nachrichten_intent=bool(info.get("nachrichten_intent")))
            _dc_save_bots(bl)
            b = _dc_bot(b["id"]) or b
    except Exception:  # noqa: BLE001
        pass
    intents_msg = bool(b.get("nachrichten_intent"))
    intents_mem = bool(b.get("mitglieder_intent"))
    cl = _dc_make_client(b, discord, intents_msg, intents_mem)
    _dc_run[b["id"]] = {"client": cl, "status": "startet", "fehler": "", "start": time.time()}

    async def _go():
        nonlocal cl
        try:
            await cl.start(b["token"])
        except discord.PrivilegedIntentsRequired:
            # Ein Intent im Portal aus: ohne neu starten (Fragen dann nur per /frage, @Bot oder DM; Willkommen & Co. ohne Members-Intent aus)
            print("[Discord] Privilegierter Intent fehlt, starte ohne", flush=True)
            try:
                await cl.close()
            except Exception:  # noqa: BLE001
                pass
            cl = _dc_make_client(b, discord, False, False)
            _dc_run[b["id"]].update(client=cl, ohne_mitglieder=intents_mem,
                                    hinweis="Ein Intent ist im Developer Portal aus (Message Content / Server Members): Frage-Kanäle, !-Befehle, Willkommen, Auto-Rolle und Beitritts-Protokoll gehen erst, wenn du ihn einschaltest.")
            try:
                await cl.start(b["token"])
            except Exception as exc:  # noqa: BLE001
                _dc_run[b["id"]].update(status="fehler", fehler=str(exc)[:300])
        except discord.LoginFailure:
            _dc_run[b["id"]].update(status="fehler", fehler="Token ungültig (im Developer Portal neu erzeugt?). Bitte neuen Token eintragen.")
        except asyncio.CancelledError:
            pass
        except Exception as exc:  # noqa: BLE001
            print(f"[Discord] {b.get('name')}: {exc!r}", flush=True)
            _dc_run[b["id"]].update(status="fehler", fehler=str(exc)[:300])
        else:
            if _dc_run.get(b["id"], {}).get("status") != "fehler":
                _dc_run[b["id"]]["status"] = "aus"

    _dc_run[b["id"]]["task"] = asyncio.create_task(_go())
    return {"ok": True, "meldung": f"„{b.get('name')}“ startet."}


async def dc_stop(bid: str) -> dict:
    b = _dc_bot(bid)
    if not b:
        return {"fehler": "Bot nicht gefunden."}
    r = _dc_run.get(b["id"]) or {}
    cl = r.get("client")
    for k in [k for k in _dc_player if k[0] == b["id"]]:
        _dc_player.pop(k, None)
    if cl:
        try:
            await cl.close()
        except Exception as exc:  # noqa: BLE001
            print(f"[Discord] Stopp: {exc!r}", flush=True)
    t = r.get("task")
    if t and not t.done():
        t.cancel()
    _dc_run[b["id"]] = {"status": "aus", "fehler": ""}
    return {"ok": True, "meldung": f"„{b.get('name')}“ ist aus."}


async def dc_add(token: str, name: str = "", rolle: str = "beides", persoenlichkeit: str = "", starten: bool = True) -> dict:
    info = await _dc_check_token(token)
    bl = _dc_bots()
    if any(x.get("app_id") == info["app_id"] for x in bl):
        old = next(x for x in bl if x.get("app_id") == info["app_id"])
        old.update(token=info["token"], avatar=info["avatar"], nachrichten_intent=bool(info.get("nachrichten_intent")), mitglieder_intent=bool(info.get("mitglieder_intent")))
        _dc_save_bots(bl)
        return {"ok": True, "bot": _dc_view(old), "meldung": f"Token von „{old.get('name')}“ erneuert."}
    b = {"id": "dc" + _secrets.token_hex(4), "token": info["token"], "app_id": info["app_id"], "user_id": info["user_id"],
         "name": (name or info["name"]).strip()[:32], "avatar": info["avatar"], "rolle": rolle if rolle in DC_ROLLEN else "beides",
         "persoenlichkeit": persoenlichkeit.strip()[:800], "prefix": "!", "autostart": True, "jarvis": True,
         "gruppen": [dict(g, rechte=dict(g["rechte"])) for g in DC_STD_GRUPPEN], "standard_gruppe": "mitglied", "geaendert": time.time(),
         "nachrichten_intent": bool(info.get("nachrichten_intent")), "mitglieder_intent": bool(info.get("mitglieder_intent")), "lautstaerke": 60, "created": time.time()}
    bl.append(b)
    _dc_save_bots(bl)
    try:
        fact_add(f"Sven hat einen Discord-Bot „{b['name']}“ ({DC_ROLLEN[b['rolle']]}) in Jarvis angelegt.", "fakt", _DCG, f"discord:{b['id']}", "ok", unique_ref=True)
    except Exception:  # noqa: BLE001
        pass
    if starten:
        await dc_start(b["id"])
    return {"ok": True, "bot": _dc_view(b), "einladen": _dc_invite(b["app_id"]),
            "meldung": f"Bot „{b['name']}“ angelegt. Jetzt mit „Auf meinen Discord schicken“ auf deinen Server holen."}


DC_FELDER = ("name", "persoenlichkeit", "prefix", "standard_kanal", "rolle", "autostart", "jarvis", "lautstaerke", "frage_kanaele",
             "gruppen", "standard_gruppe", "bleiben_kanal", "status_text", "verifiziert_rolle",
             "rollen_sync", "auto")


def _dc_apply(b: dict, d: dict) -> None:
    """Einstellungen übernehmen (aus dem Fenster, per Sprache oder von devsven.de)."""
    for k in ("name", "persoenlichkeit", "prefix", "standard_kanal", "standard_gruppe"):
        if k in d:
            v = str(d[k] or "").strip()[:800 if k == "persoenlichkeit" else 64]
            if k == "name" and v != b.get("name"):
                _dc_named.discard(b["id"])
            if k == "name" and not v:
                continue
            b[k] = v if k != "prefix" else (v[:3] or "!")
    if d.get("rolle") in DC_ROLLEN:
        b["rolle"] = d["rolle"]
    for k in ("autostart", "jarvis", "rollen_sync"):  # rollen_sync: devsven-Gruppen → Discord-Rollen automatisch abgleichen
        if k in d:
            b[k] = bool(d[k]) if not isinstance(d[k], str) else d[k].lower() in ("1", "true", "ja", "an", "on")
    if "lautstaerke" in d:
        try:
            b["lautstaerke"] = max(0, min(150, int(float(d["lautstaerke"] or 60))))
        except (TypeError, ValueError):
            pass
    if "frage_kanaele" in d:
        b["frage_kanaele"] = [str(x) for x in (d["frage_kanaele"] or []) if str(x).isdigit()][:20]
    if "bleiben_kanal" in d:  # 24/7: Bot bleibt immer in diesem Sprachkanal ("" = aus)
        b["bleiben_kanal"] = _re.sub(r"\D", "", str(d["bleiben_kanal"] or ""))[:22]
    if "verifiziert_rolle" in d:  # Rolle für alle, die ihr Discord mit devsven.de verbunden haben ("" = keine)
        b["verifiziert_rolle"] = _re.sub(r"\D", "", str(d["verifiziert_rolle"] or ""))[:22]
    if "status_text" in d:  # Text unter dem Bot-Namen ("hört …")
        b["status_text"] = str(d["status_text"] or "").strip()[:120]
    if "gruppen" in d and isinstance(d["gruppen"], list):
        b["gruppen"] = _dc_gruppen({"gruppen": d["gruppen"]}) or _dc_gruppen({})
    if isinstance(d.get("auto"), dict):  # Automatik (geprüft, unbekannte Felder fallen weg)
        raw = dict(b.get("auto") or {}) if isinstance(b.get("auto"), dict) else {}
        for _k, _v in d["auto"].items():
            if isinstance(_v, dict):
                raw[_k] = {**(raw.get(_k) if isinstance(raw.get(_k), dict) else {}), **_v}
        b["auto"] = _dca_cfg({"auto": raw})  # je Bereich zusammenführen, nichts geht verloren
    if b.get("standard_gruppe") and b["standard_gruppe"] not in {g["id"] for g in _dc_gruppen(b)}:
        b["standard_gruppe"] = _dc_gruppen(b)[0]["id"]


def _dc_update(bid: str, d: dict, quelle: str = "jarvis") -> dict:
    bl = _dc_bots()
    b = next((x for x in bl if x["id"] == bid), None)
    if not b:
        raise RuntimeError("Bot nicht gefunden.")
    _dc_apply(b, d)
    b["geaendert"] = time.time()
    b["quelle"] = quelle
    _dc_save_bots(bl)
    return b


# ---------------- HTTP ----------------
@app.get("/j/discord")
async def dc_get():
    k = _kv_get("discord_koppel", {}) or {}
    return JSONResponse({"bots": [_dc_view(b) for b in _dc_bots()], "pakete": await asyncio.to_thread(_dc_pakete), "install": _dc_inst,
                         "besitzer": _dc_owners(), "koppel": k.get("code") if k.get("code") and time.time() - float(k.get("t") or 0) < 900 else "",
                         "spotify": _sp_ready(), "rollen": DC_ROLLEN, "portal": DC_PORTAL, "log": (_kv_get("discord_log", []) or [])[-30:][::-1],
                         "hinweise": {b["id"]: (_dc_run.get(b["id"]) or {}).get("hinweis", "") for b in _dc_bots()},
                         "auftrag": _dc_auftrag,
                         "rechte": {k: {"name": v[0], "max": v[1], "text": v[2]} for k, v in DC_RECHTE.items()},
                         "devsven": {"verbunden": bool(_dsv_sys()), "ok": _dc_sync.get("ok"), "fehler": _dc_sync.get("fehler"), "t": _dc_sync.get("t"),
                                     "gruppen": _kv_get("discord_dsv_gruppen", []) or [], "links": list(_dc_links().values())}},
                        headers={"Cache-Control": "no-store"})


@app.get("/j/discord/spotify")
async def dc_sp_lists():
    if not _sp_ready():
        return JSONResponse({"playlists": [], "fehler": "Spotify ist nicht verbunden."})
    try:
        own = ((await _sp("GET", "/me/playlists", params={"limit": 50})) or {}).get("items", [])
        now = {}
        try:
            st = await _sp("GET", "/me/player")
            if st and st.get("item"):
                now = {"titel": st["item"].get("name"), "kuenstler": _sp_artists(st["item"])}
        except Exception:  # noqa: BLE001
            pass
        return JSONResponse({"playlists": [{"id": p["id"], "name": p.get("name"), "n": ((p.get("tracks") or p.get("items") or {}).get("total") or 0)} for p in own if p],
                             "jetzt": now})
    except Exception as exc:  # noqa: BLE001
        return JSONResponse({"playlists": [], "fehler": str(exc)[:200]})


@app.post("/j/discord")
async def dc_post(request: Request):
    try:
        d = await request.json()
    except Exception:  # noqa: BLE001
        d = {}
    a = str(d.get("aktion") or "")
    bid = str(d.get("id") or d.get("bot") or "")
    try:
        if a == "anlegen":
            return JSONResponse(await dc_add(str(d.get("token") or ""), str(d.get("name") or ""), str(d.get("rolle") or "beides"),
                                             str(d.get("persoenlichkeit") or ""), bool(d.get("starten", True))))
        if a == "token":
            b = _dc_bot(bid)
            if not b:
                return JSONResponse({"fehler": "Bot nicht gefunden."})
            info = await _dc_check_token(str(d.get("token") or ""))
            bl = _dc_bots()
            for x in bl:
                if x["id"] == b["id"]:
                    x.update(token=info["token"], app_id=info["app_id"], avatar=info["avatar"], nachrichten_intent=bool(info.get("nachrichten_intent")),
                             mitglieder_intent=bool(info.get("mitglieder_intent")))
            _dc_save_bots(bl)
            await dc_stop(b["id"])
            await dc_start(b["id"])
            return JSONResponse({"ok": True, "meldung": "Token gespeichert, Bot startet neu."})
        if a == "pruefen":
            b = _dc_bot(bid)
            if not b:
                return JSONResponse({"fehler": "Bot nicht gefunden."})
            info = await _dc_check_token(b["token"])
            bl = _dc_bots()
            for x in bl:
                if x["id"] == b["id"]:
                    x.update(avatar=info["avatar"], nachrichten_intent=bool(info.get("nachrichten_intent")), mitglieder_intent=bool(info.get("mitglieder_intent")))
            _dc_save_bots(bl)
            return JSONResponse({"ok": True, "meldung": "Token ok" + ("" if bool(info.get("nachrichten_intent")) else " – Message Content Intent ist aus (Frage-Kanäle/!-Befehle gehen dann nicht).")
                                 + ("" if bool(info.get("mitglieder_intent")) else " – Server Members Intent ist aus (Willkommen, Auto-Rolle, Beitritte gehen dann nicht).")})
        if a == "speichern":
            b = _dc_update(bid, d.get("werte") or {})
            return JSONResponse({"ok": True, "bot": _dc_view(b), "meldung": "Gespeichert."})
        if a == "start":
            return JSONResponse(await dc_start(bid))
        if a == "stop":
            return JSONResponse(await dc_stop(bid))
        if a == "neustart":
            await dc_stop(bid)
            return JSONResponse(await dc_start(bid))
        if a == "loeschen":
            await dc_stop(bid)
            _dc_save_bots([x for x in _dc_bots() if x["id"] != bid])
            _kv_set("discord_geloescht", [*(_kv_get("discord_geloescht", []) or []), bid][-50:])
            _dc_run.pop(bid, None)
            return JSONResponse({"ok": True, "meldung": "Bot aus Jarvis entfernt (im Developer Portal bleibt er, bis du ihn dort löschst)."})
        if a == "play":
            return JSONResponse(await dc_play(str(d.get("suche") or ""), bid, str(d.get("server") or ""), str(d.get("kanal") or ""),
                                              "Jarvis", str(d.get("quelle") or ""), sofort=bool(d.get("sofort"))))
        if a == "steuern":
            w = d.get("wert")
            return JSONResponse(await dc_control(bid, str(d.get("was") or ""), _dc_wert(w),
                                                 int(d.get("gid") or 0)))
        if a == "nachricht":
            return JSONResponse(await dc_send(str(d.get("text") or ""), bid, str(d.get("server") or ""), str(d.get("kanal") or "")))
        if a == "koppeln":
            code = "".join(_secrets.choice("ABCDEFGHJKLMNPQRSTUVWXYZ23456789") for _ in range(6))
            _kv_set("discord_koppel", {"code": code, "t": time.time()})
            return JSONResponse({"ok": True, "code": code, "meldung": f"Schreib in Discord: /koppeln {code}"})
        if a == "besitzer_weg":
            _kv_set("discord_besitzer", [o for o in _dc_owners() if str(o["id"]) != str(d.get("uid"))])
            return JSONResponse({"ok": True})
        if a == "pakete":
            return JSONResponse(await _dc_install())
        if a == "abgleich":
            try:
                r = await dc_dsv_sync()
                return JSONResponse({"ok": True, "meldung": f"Mit devsven.de abgeglichen ({r['bots']} Bots, {r['befehle']} Befehle)."})
            except DsvError as exc:
                _dc_sync.update(ok=False, fehler=str(exc)[:200])
                return JSONResponse({"fehler": str(exc)[:300]})
        if a == "rolle":
            return JSONResponse(await dc_rolle(bid, str(d.get("nutzer") or ""), str(d.get("rolle") or ""), str(d.get("was") or "geben"), str(d.get("server") or "")))
        if a == "log_leeren":
            _kv_set("discord_log", [])
            return JSONResponse({"ok": True})
        return JSONResponse({"fehler": "Unbekannte Aktion."})
    except (RuntimeError, SpotifyError) as exc:
        return JSONResponse({"fehler": str(exc)[:300]})
    except Exception as exc:  # noqa: BLE001
        print(f"[Discord] POST {a}: {exc!r}", flush=True)
        return JSONResponse({"fehler": f"Hat nicht geklappt: {str(exc)[:200]}"})


async def dc_send(text: str, bot: str = "", server: str = "", kanal: str = "") -> dict:
    b = _dc_bot(bot)
    if not b:
        return {"fehler": "Kein Discord-Bot da."}
    cl = (_dc_run.get(b["id"]) or {}).get("client")
    if _dc_status(b["id"]) != "online" or not cl:
        return {"fehler": f"„{b.get('name')}“ ist nicht online."}
    text = (text or "").strip()
    if not text:
        return {"fehler": "Was soll ich schreiben?"}
    guilds = list(cl.guilds)
    if server:
        guilds = [g for g in guilds if _pc_norm(server) in _pc_norm(g.name)] or guilds
    ch = None
    if kanal:
        chs = [(c.name, c) for g in guilds for c in g.text_channels]
        ch = _pc_best(kanal.lstrip("#"), chs) if chs else None
    if not ch:
        p = _dc_find_player(b["id"])
        ch = cl.get_channel(p["text_ch"]) if p and p.get("text_ch") else None
    if not ch and guilds:
        ch = _dc_text_for(guilds[0])
    if not ch:
        return {"fehler": "Ich finde keinen Textkanal."}
    for part in _dc_split(text):
        await ch.send(part)
    return {"ok": True, "meldung": f"In {ch.guild.name} › #{ch.name} geschrieben."}


# ---------------- Werkzeuge ----------------
@_tool("discord_abspielen", "Musik auf einem Discord-Bot im Sprachkanal abspielen (Lied, Künstler, Links von YouTube, Spotify, SoundCloud, "
       "Deezer, Apple Music, Tidal, Amazon Music, Bandcamp, Mixcloud, Twitch, Webradio-Stream). quelle=radio spielt einen Webradio-Sender per Name, "
       "quelle=soundcloud/youtube/deezer/apple sucht nur dort. "
       "quelle=spotify nutzt Svens Spotify (suche: 'jetzt' = was gerade läuft, 'lieblingssongs', 'playlist X', 'album X'). "
       "Ohne kanal: Kanal, in dem Sven gerade ist, sonst Standardkanal. sofort=ja spielt sofort statt anzustellen.",
       {"suche": ("text", True, ""), "quelle": ("text", False, "auto|spotify|youtube|soundcloud|radio|deezer|apple"), "bot": ("text", False, "Name des Bots"),
        "server": ("text", False, ""), "kanal": ("text", False, "Sprachkanal"), "sofort": ("text", False, "ja/nein")}, "normal", group=_DCG)
async def _t_dc_play(a, ctx):
    r = await dc_play(str(a.get("suche") or ""), str(a.get("bot") or ""), str(a.get("server") or ""), str(a.get("kanal") or ""),
                      "Jarvis", "" if str(a.get("quelle") or "").lower() in ("", "auto") else str(a.get("quelle") or ""),
                      sofort=str(a.get("sofort") or "").lower() in ("ja", "true", "1"))
    return r if r.get("fehler") else {"meldung": r["meldung"], "_client": {"discord": {"tab": "musik", "quiet": True}}}


@_tool("discord_spotify_uebernehmen", "Was gerade auf Spotify läuft (mit Rest der Playlist/des Albums) auf dem Discord-Bot weiterspielen und Spotify pausieren.",
       {"bot": ("text", False, ""), "kanal": ("text", False, "")}, "normal", group=_DCG)
async def _t_dc_sp_take(a, ctx):
    r = await dc_play("jetzt", str(a.get("bot") or ""), "", str(a.get("kanal") or ""), "Jarvis", "spotify", sofort=True)
    if r.get("ok"):
        try:
            await _sp("PUT", "/me/player/pause")
        except Exception:  # noqa: BLE001
            pass
    return r


@_tool("discord_steuern", "Discord-Bot-Musik steuern: pause, weiter, skip, zurueck, stop, lauter, leiser, lautstaerke (wert 0-150), zufall, "
       "wiederholen (wert aus|titel|liste), entfernen (wert Nr.), vorziehen (wert Nr.), liste_leeren, spulen (wert Sekunden, +vor/-zurück), verlassen",
       {"aktion": ("text", True, ""), "wert": ("text", False, ""), "bot": ("text", False, "")}, "normal", group=_DCG)
async def _t_dc_ctl(a, ctx):
    w = str(a.get("wert") or "").strip()
    return await dc_control(str(a.get("bot") or ""), str(a.get("aktion") or ""), _dc_wert(w))


@_tool("discord_laeuft", "Was laufen die Discord-Bots gerade (Titel, Warteschlange, Lautstärke, Kanal)", {"bot": ("text", False, "")}, "lesen", group=_DCG)
async def _t_dc_now(a, ctx):
    n = dc_now(str(a.get("bot") or ""))["laeuft"]
    if not n:
        return {"meldung": "Auf Discord läuft gerade nichts."}
    return {"meldung": "\n".join(f"{x['bot']} ({x['kanal']}): {x['titel']}" + (f", danach {x['anzahl']} Titel" if x["anzahl"] else "") for x in n), "laeuft": n}


@_tool("discord_bots", "Discord-Bots auflisten: Name, Aufgabe, online?, Server, Sprachkanäle, Einladungs-Link", {}, "lesen", group=_DCG)
async def _t_dc_list(a, ctx):
    bl = [_dc_view(b) for b in _dc_bots()]
    if not bl:
        return {"meldung": "Noch kein Discord-Bot angelegt. Sag „Öffne Discord-Bots“ und ich zeige dir, wie es geht."}
    lines = [f"{b['name']} ({b['rolle_text']}): {b['status']}" + (f", auf {', '.join(g['name'] for g in b['server'])}" if b["server"] else "") for b in bl]
    return {"meldung": "\n".join(lines), "bots": [{k: b[k] for k in ("name", "rolle", "status", "einladen")} | {"server": [g["name"] for g in b["server"]]} for b in bl]}


@_tool("discord_nachricht", "Mit einem Discord-Bot eine Nachricht in einen Textkanal schreiben. kanal = Kanalname (ohne #), server optional.",
       {"text": ("text", True, ""), "kanal": ("text", False, ""), "server": ("text", False, ""), "bot": ("text", False, "")}, "normal", group=_DCG)
async def _t_dc_send(a, ctx):
    return await dc_send(str(a.get("text") or ""), str(a.get("bot") or ""), str(a.get("server") or ""), str(a.get("kanal") or ""))


@_tool("discord_bot_schalten", "Discord-Bot starten, stoppen oder neu starten. aktion: start|stop|neustart",
       {"aktion": ("text", True, ""), "bot": ("text", False, "")}, "normal", group=_DCG)
async def _t_dc_sw(a, ctx):
    b = _dc_bot(str(a.get("bot") or ""))
    if not b:
        return {"fehler": "Kein Discord-Bot gefunden."}
    act = _pc_norm(str(a.get("aktion") or ""))
    if act.startswith("stop") or act in ("aus", "beenden"):
        return await dc_stop(b["id"])
    if act.startswith("neu"):
        await dc_stop(b["id"])
    return await dc_start(b["id"])


@_tool("discord_einladen", "Einladungs-Link eines Discord-Bots für den eigenen Server", {"bot": ("text", False, "")}, "lesen", group=_DCG)
async def _t_dc_inv(a, ctx):
    b = _dc_bot(str(a.get("bot") or ""))
    if not b:
        return {"fehler": "Kein Discord-Bot gefunden."}
    return {"meldung": f"Hier holst du „{b.get('name')}“ auf deinen Server: {_dc_invite(b.get('app_id', ''))}", "link": _dc_invite(b.get("app_id", ""))}


@_tool("discord_rolle", "Auf Discord einem Mitglied eine Rolle geben oder nehmen. nutzer = Name oder ID, rolle = Rollenname, aktion = geben|nehmen, "
       "dauer (optional, z. B. 2h, 3d: temporäre Rolle, Jarvis nimmt sie danach wieder weg)",
       {"dauer": ("text", False, ""), "nutzer": ("text", True, ""), "rolle": ("text", True, ""), "aktion": ("text", False, "geben|nehmen"), "server": ("text", False, ""), "bot": ("text", False, "")},
       "normal", group=_DCG)
async def _t_dc_rolle(a, ctx):
    if str(a.get("dauer") or "").strip() and not _pc_norm(a.get("aktion") or "geben").startswith("nehm"):
        return await dca_aktion(str(a.get("bot") or ""), "rolle_temp", a)
    return await dc_rolle(str(a.get("bot") or ""), str(a.get("nutzer") or ""), str(a.get("rolle") or ""), str(a.get("aktion") or "geben"), str(a.get("server") or ""))


@_tool("discord_einstellen", "Einen Discord-Bot einstellen: jarvis (an/aus: KI im Bot), rolle (beides|musik|fragen), name, persoenlichkeit, lautstaerke, prefix",
       {"bot": ("text", False, ""), "jarvis": ("text", False, "an|aus"), "rolle": ("text", False, ""), "name": ("text", False, ""),
        "persoenlichkeit": ("text", False, ""), "lautstaerke": ("text", False, ""), "prefix": ("text", False, "")}, "normal", group=_DCG)
async def _t_dc_set(a, ctx):
    b = _dc_bot(str(a.get("bot") or ""))
    if not b:
        return {"fehler": "Kein Discord-Bot gefunden."}
    w = {k: v for k, v in a.items() if k in DC_FELDER and v not in (None, "")}
    if "jarvis" in w:
        w["jarvis"] = _pc_norm(str(w["jarvis"])) in ("an", "ja", "ein", "true", "1", "on")
    if not w:
        return {"fehler": "Was soll ich einstellen?"}
    _dc_update(b["id"], w)
    teile = [f"Jarvis {'an' if w['jarvis'] else 'aus'}" if "jarvis" in w else "", *(f"{k} = {v}" for k, v in w.items() if k != "jarvis")]
    return {"meldung": f"„{b.get('name')}“: " + ", ".join(t for t in teile if t) + "."}


@_tool("discord_zeigen", "Das Fenster Discord-Bots öffnen. tab: bots|neu|musik|fragen|einstellungen", {"tab": ("text", False, "")}, "lesen", group=_DCG)
async def _t_dc_show(a, ctx):
    return {"meldung": "Ich öffne die Discord-Bots.", "_client": {"discord": {"tab": str(a.get("tab") or "")}}}


_CLIENT_KEYS = (*_CLIENT_KEYS, "discord")
TOOL_BEREICHE.append(("discord", "Discord-Bots", ("discord_",),
                      ("discord", "dc-bot", "discord-bot", "musikbot", "musik-bot", "sprachkanal", "server-bot"),
                      "Eigene Discord-Bots: Musik im Sprachkanal (auch Spotify), Fragen beantworten, Nachrichten schreiben, Bots starten/einladen."))
_TB_NAME["discord"] = "Discord-Bots"


# ---------------- Per Sprache ohne Fenster ----------------
_DC_W = r"(?:discord|discord[-\s]?bot|dc[-\s]?bot|musik[-\s]?bot)"
_DC_ON = rf"(?:\s+(?:im|in|auf|über|ueber|bei|mit)\s+(?:dem\s+|den\s+|meinem\s+)?{_DC_W}\w*(?:\s+(?P<bot>[\w-]+))?)"
_DC_PLAY = _re.compile(rf"^\s*(?:jarvis[\s,]*)?(?:bitte\s+)?(?:spiel\w*|play|leg\w*|starte?)\s+(?P<was>.+?){_DC_ON}\s*(?:ab|auf)?\s*[.!?]?\s*$", _re.I)
_DC_PLAY2 = _re.compile(rf"^\s*(?:jarvis[\s,]*)?{_DC_W}\w*\s*[,:]?\s*(?:spiel\w*|play)\s+(?P<was>.+?)\s*[.!?]?\s*$", _re.I)
_DC_SPTAKE = _re.compile(rf"\b(?:übernimm|uebernimm|übernehme|nimm|schieb\w*|verschieb\w*|spiel\w*|bring\w*)\b.*\bspotify\b.*{_DC_W}|{_DC_W}.*\bspotify\b.*\b(?:übernehm\w*|weiterspiel\w*)\b", _re.I)
_DC_CTL = _re.compile(rf"^\s*(?:jarvis[\s,]*)?(?:{_DC_W}\w*\s*[,:]?\s*(?P<a1>pause|pausier\w*|stopp?|weiter|skip\w*|überspring\w*|nächst\w*|lauter|leiser|mischen|zufall|raus|verlass\w*|zurück|vorherig\w*|wiederhol\w*)"
                     rf"|(?P<a2>pause|pausier\w*|stopp?|weiter|skip\w*|überspring\w*|nächst\w*|lauter|leiser|misch\w*|zurück|vorherig\w*|wiederhol\w*)\b.*{_DC_W})\b", _re.I)
_DC_LEER = _re.compile(rf"\b(?:leer\w*|lösch\w*)\b.*\b(?:warteschlange|liste|queue)\b.*{_DC_W}|{_DC_W}.*\b(?:warteschlange|liste|queue)\b.*\b(?:leer\w*|lösch\w*)\b", _re.I)
_DC_SPUL = _re.compile(rf"\bspul\w*\s+(?:(?P<n>\d+)\s*(?P<e>sek\w*|s|min\w*)?\s*)?(?P<r>vor\w*|zurück)?\b.*{_DC_W}"
                       rf"|{_DC_W}\w*\s*[,:]?\s*spul\w*\s+(?:(?P<n2>\d+)\s*(?P<e2>sek\w*|s|min\w*)?\s*)?(?P<r2>vor\w*|zurück)?", _re.I)
_DC_NOW = _re.compile(rf"\bwas\s+läuft\b.*{_DC_W}|{_DC_W}.*\bwas\s+läuft\b", _re.I)
_DC_SEND = _re.compile(rf"\b(?:schreib\w*|schick\w*|poste?)\b\s+(?:(?:in|im|auf)\s+(?:den\s+)?(?:kanal\s+)?#?(?P<kanal>[\w-]+)\s+)?(?:in|im|auf|über|ueber)\s+(?:dem\s+)?discord\w*\s*[,:]?\s*(?P<text>.+)$", _re.I)
_DC_OPEN = _re.compile(r"\b(?:öffne|zeig\w*)\b.*\bdiscord[-\s]?bots?\b|^\s*(?:jarvis[\s,]*)?discord[-\s]?bots?\s*$|\b(?:neuen|einen)\s+discord[-\s]?bot\b", _re.I)
_DC_INV = _re.compile(rf"\b(?:einlad\w*|einladungs?[-\s]?link|auf\s+meinen\s+(?:discord|server)\s+(?:schick|hol)\w*)\b.*{_DC_W}|{_DC_W}.*\b(?:einlad\w*|einladungs?[-\s]?link)\b", _re.I)


_DC_JSW = _re.compile(rf"\b(?:schalte?|mach\w*|stell\w*)?\s*(?:den\s+)?jarvis\b.*?\b(?:im|in|beim|auf\s+dem|vom)\s+{_DC_W}\w*\b.*?\b(?P<an>aus|ab|an|ein)\s*(?:schalten)?\s*[.!]?\s*$", _re.I)
_DC_ROLLE = _re.compile(r"\bgib\s+(?P<nutzer>.+?)\s+(?:die\s+)?rolle\s+(?P<rolle>.+?)\s+(?:im|in|auf)\s+(?:dem\s+)?discord\w*|\bnimm\s+(?P<n2>.+?)\s+(?:die\s+)?rolle\s+(?P<r2>.+?)\s+(?:im|in|auf)\s+(?:dem\s+)?discord\w*(?:\s+weg)?", _re.I)


def dc_nl(text: str) -> dict | None:
    t = (text or "").strip()
    if not t or not _re.search(r"discord|dc[-\s]?bot|musik[-\s]?bot", t, _re.I):
        return None
    m = _DC_JSW.search(t)
    if m:
        return {"tool": ("discord_einstellen", {"jarvis": "aus" if m.group("an").lower() in ("aus", "ab") else "an"})}
    m = _DC_ROLLE.search(t)
    if m:
        if m.group("nutzer"):
            return {"tool": ("discord_rolle", {"nutzer": m.group("nutzer").strip(), "rolle": m.group("rolle").strip(), "aktion": "geben"})}
        return {"tool": ("discord_rolle", {"nutzer": m.group("n2").strip(), "rolle": m.group("r2").strip(), "aktion": "nehmen"})}
    if _DC_SPTAKE.search(t) and not _re.search(r"playlist|album|lieblings|song|lied", t, _re.I):
        return {"tool": ("discord_spotify_uebernehmen", {})}
    m = _DC_SEND.search(t)
    if m:
        return {"tool": ("discord_nachricht", {"text": m.group("text").strip(), **({"kanal": m.group("kanal")} if m.group("kanal") else {})})}
    m = _DC_PLAY.match(t) or _DC_PLAY2.match(t)
    if m:
        was = m.group("was").strip().strip(".,")
        args = {"suche": was}
        if _re.search(r"\bspotify\b|lieblings(?:songs|lieder)|meine\s+playlist", was, _re.I):
            args = {"suche": _re.sub(r"\b(?:von|auf|aus|bei)\s+spotify\b|\bspotify[-\s]?", "", was, flags=_re.I).strip() or "jetzt", "quelle": "spotify"}
        try:
            bot = m.group("bot")
        except IndexError:
            bot = None
        if bot and _dc_bot(bot) and _pc_norm(bot) not in ("ab", "auf", "bitte"):
            args["bot"] = bot
        return {"tool": ("discord_abspielen", args)}
    if _DC_NOW.search(t):
        return {"tool": ("discord_laeuft", {})}
    m = _DC_SPUL.search(t)
    if m:
        n = int(m.group("n") or m.group("n2") or 15)
        if (m.group("e") or m.group("e2") or "").lower().startswith("min"):
            n *= 60
        rueck = (m.group("r") or m.group("r2") or "").lower().startswith("zur")
        return {"tool": ("discord_steuern", {"aktion": "spulen", "wert": str(-n if rueck else n)})}
    if _DC_LEER.search(t):
        return {"tool": ("discord_steuern", {"aktion": "liste_leeren"})}
    m = _DC_CTL.search(t)
    if m:
        a = _pc_norm(m.group("a1") or m.group("a2") or "")
        akt = ("pause" if a.startswith("paus") else "stop" if a.startswith("stop") else "weiter" if a == "weiter" else
               "skip" if a.startswith(("skip", "ueberspring", "uberspring", "naechst", "nachst")) else "lauter" if a == "lauter" else
               "leiser" if a == "leiser" else "zufall" if a.startswith(("misch", "zufall")) else
               "zurueck" if a.startswith(("zurueck", "zuruck", "vorherig")) else "wiederholen" if a.startswith("wiederhol") else "verlassen")
        return {"tool": ("discord_steuern", {"aktion": akt})}
    if _DC_INV.search(t):
        return {"tool": ("discord_einladen", {})}
    if _DC_OPEN.search(t):
        return {"discord": {"tab": "neu" if _re.search(r"neuen|einen\s+discord", t, _re.I) else ""}}
    return None


_dc_prev_phase2 = phase2_intent


async def phase2_intent(text: str, dev: str):  # noqa: F811 - Discord-Bots per Sprache ohne Fenster
    if PREFS_UPSTREAM or _listen_active(dev) or dev == "discord":
        return await _dc_prev_phase2(text, dev)
    t = (text or "").strip()
    if len(t) < 400:
        try:
            r = dc_nl(t)
            if r:
                if r.get("tool"):
                    name, args = r["tool"]
                    ctx = {"dev": dev, "person": _person_of(dev), "origin": "sprachbefehl"}
                    res = await tool_run(name, args, ctx)
                    if res.get("_needs_ok"):
                        return _ask_tool(dev, name, args, ctx, "{meldung}")
                    if res.get("fehler"):
                        return {"handled": True, "say": str(res["fehler"]), "display": str(res["fehler"])}
                    say = str(res.get("meldung") or "Erledigt.")
                    out = {"handled": True, "say": say, "display": say}
                    cl = res.get("_client") or {}
                    if cl.get("discord") is not None and not cl["discord"].get("quiet"):
                        out["discord"] = cl["discord"]
                    return out
                return {"handled": True, "say": "Ich öffne die Discord-Bots.", "display": "Ich öffne die Discord-Bots.", "discord": r.get("discord")}
        except RuntimeError as exc:
            return {"handled": True, "say": str(exc)[:300], "display": str(exc)[:300]}
        except Exception as exc:  # noqa: BLE001
            print(f"Discord per Sprache: {exc!r}", flush=True)
    return await _dc_prev_phase2(text, dev)


@app.on_event("startup")
async def _dc_startup() -> None:
    if IS_PC or os.environ.get("JARVIS_DISCORD_OFF") or _dc_extern():
        return
    DC_DIR.mkdir(parents=True, exist_ok=True)

    async def _later():
        await asyncio.sleep(8)  # Server erst fertig starten lassen
        for b in _dc_bots():
            if b.get("autostart", True):
                try:
                    await dc_start(b["id"])
                except Exception as exc:  # noqa: BLE001
                    print(f"[Discord] Autostart {b.get('name')}: {exc!r}", flush=True)
        # YouTube-Zugang (JS-Laufzeit + Token-Helfer) gleich beim Start einrichten, nicht erst beim ersten Titel
        if _dc_bots():
            try:
                await asyncio.to_thread(_dc_js_runtimes)
            except Exception as exc:  # noqa: BLE001
                print(f"[Discord] YouTube-Zugang einrichten: {exc!r}", flush=True)
    asyncio.create_task(_later())
    asyncio.create_task(_dc_sync_loop())


@app.on_event("shutdown")
async def _dc_shutdown() -> None:
    pr = _dc_pot_st.get("proc")
    if pr is not None and pr.poll() is None:  # Token-Helfer mit beenden
        pr.kill()

    async def _eins(bid):
        try:
            await asyncio.wait_for(dc_stop(bid), 3)
        except Exception:  # noqa: BLE001
            pass

    await asyncio.gather(*(_eins(bid) for bid in list(_dc_run)))  # alle Bots gleichzeitig, nicht nacheinander


# ============================================================================
# Discord-Automatisierungen (17.12.2026, Paket „Komplett“): Willkommen/Abschied, Auto-Rolle, Rollen-Knöpfe, AutoMod,
# Moderation (/timeout /kick /ban /warn + Verwarn-Stufen), Server-Protokoll (Kanal + devsven.de), Ankündigungen
# (Blog, GitHub-Releases, App-Überwachung), geplante Nachrichten, Server-Events mit Erinnerung, Umfragen,
# Zähler-Kanäle, Musik-Auto-Join, „Join to create“-Sprachkanäle, Tickets (Knopf, devsven-Fehlermeldungen, Transkript,
# Bewertung), Rollen-Sync mit devsven.de, Erfolge, /jarvis (nur Besitzer), Level/XP, Frage des Tages, Starboard.
# Einstellungen je Bot in b["auto"] (gleicht mit devsven.de ab wie die anderen Bot-Felder). Was zur Laufzeit entsteht
# (Protokoll, Verwarnungen, Tickets, XP, Zustände) liegt in kv dca_*. Die Formulare kommen aus DCA_FORM: das Jarvis-Fenster
# und devsven.de zeigen damit dieselben Felder. Einmal-Aktionen (Rollen-Knöpfe posten, Umfrage, Event …) aus DCA_AKTIONEN.
# ============================================================================
import io as _dca_io
import random as _dca_rnd

DCA_LOG_ARTEN = {"beitritt": "Beitritt", "austritt": "Austritt", "geloescht": "Nachricht gelöscht", "bearbeitet": "Nachricht bearbeitet",
                 "rollen": "Rollen geändert", "bans": "Bann/Entbann", "sprache": "Sprachkanal rein/raus", "moderation": "Moderation",
                 "automod": "AutoMod", "tickets": "Tickets"}
DCA_LOG_FARBE = {"beitritt": 0x3BA55D, "austritt": 0x9AA0A6, "geloescht": 0xED4245, "bearbeitet": 0xFAA61A, "rollen": 0x5865F2,
                 "bans": 0xED4245, "sprache": 0x3FB6FF, "moderation": 0xFF7A00, "automod": 0xED4245, "tickets": 0x57F287}

# Formulare: typ an|text|textarea|zahl|zeit|auswahl|kanal|kanaele|sprachkanal|kategorie|rolle|rollen|liste
# braucht: mitglieder (Server Members Intent) · nachrichten (Message Content Intent) · rechte: Discord-Rechte des Bots
DCA_FORM = [
    {"id": "willkommen", "name": "Willkommen", "icon": "👋", "paket": "1A", "braucht": ["mitglieder"], "rechte": ["send_messages"],
     "text": "Begrüßt neue Mitglieder im Kanal. Platzhalter: {name}, {erwaehnung}, {server}, {anzahl}.",
     "felder": [{"k": "an", "typ": "an", "name": "An"}, {"k": "kanal", "typ": "kanal", "name": "Kanal"},
                {"k": "text", "typ": "textarea", "name": "Text", "std": "Willkommen {erwaehnung} auf **{server}**! Du bist Mitglied Nr. {anzahl}. 🎉"}]},
    {"id": "abschied", "name": "Abschied", "icon": "🚪", "paket": "1A", "braucht": ["mitglieder"], "rechte": ["send_messages"],
     "text": "Schreibt, wenn jemand den Server verlässt.",
     "felder": [{"k": "an", "typ": "an", "name": "An"}, {"k": "kanal", "typ": "kanal", "name": "Kanal"},
                {"k": "text", "typ": "textarea", "name": "Text", "std": "**{name}** hat {server} verlassen. 👋"}]},
    {"id": "auto_rolle", "name": "Auto-Rolle", "icon": "🏷️", "paket": "2A", "braucht": ["mitglieder"], "rechte": ["manage_roles"],
     "text": "Gibt neuen Mitgliedern sofort eine Rolle, getrennt für Menschen und Bots.",
     "felder": [{"k": "an", "typ": "an", "name": "An"}, {"k": "menschen", "typ": "rolle", "name": "Rolle für Menschen"},
                {"k": "bots", "typ": "rolle", "name": "Rolle für Bots"}]},
    {"id": "log", "name": "Server-Protokoll", "icon": "📜", "paket": "5A/5B", "braucht": ["mitglieder"], "rechte": ["send_messages", "embed_links"],
     "text": "Schreibt Ereignisse in einen privaten Kanal. Alles steht auch in Jarvis und auf devsven.de.",
     "felder": [{"k": "an", "typ": "an", "name": "In Kanal posten"}, {"k": "kanal", "typ": "kanal", "name": "Protokoll-Kanal"},
                *({"k": "art_" + k, "typ": "an", "name": v, "std": True} for k, v in DCA_LOG_ARTEN.items())]},
    {"id": "moderation", "name": "Moderation", "icon": "🛡️", "paket": "4A", "braucht": [], "rechte": ["moderate_members", "kick_members", "ban_members"],
     "text": "/timeout, /kick, /ban, /warn mit Grund. Darf, wer im Recht „Discord verwalten“ Stufe 1 (Timeout, Verwarnen) oder 2 (Kick, Bann) hat.",
     "felder": [{"k": "an", "typ": "an", "name": "Befehle an", "std": True}, {"k": "dm", "typ": "an", "name": "Betroffene per DM informieren", "std": True},
                {"k": "stufen", "typ": "liste", "name": "Verwarn-Stufen (Anzahl = Folge)", "std": ["3 = timeout 60", "5 = kick"],
                 "hilfe": "Je Zeile: Anzahl Verwarnungen = timeout Minuten | kick | ban"},
                {"k": "verfall_tage", "typ": "zahl", "name": "Verwarnungen verfallen nach (Tagen)", "std": 30, "min": 1, "max": 365}]},
    {"id": "ankuendigungen", "name": "Ankündigungen", "icon": "📣", "paket": "13A/B/C", "braucht": [], "rechte": ["send_messages", "embed_links"],
     "text": "Neuer Blog-Beitrag, neue GitHub-Releases und App-Überwachung (down/wieder da) automatisch posten.",
     "felder": [{"k": "blog", "typ": "an", "name": "Blog-Beiträge posten"}, {"k": "blog_kanal", "typ": "kanal", "name": "Kanal Blog (Deutsch)"},
                {"k": "blog_kanal_en", "typ": "kanal", "name": "Kanal Blog (Englisch, optional)"},
                {"k": "rss", "typ": "text", "name": "Feed-Adresse (optional, sonst von devsven.de)"},
                {"k": "releases", "typ": "an", "name": "GitHub-Releases posten"}, {"k": "releases_kanal", "typ": "kanal", "name": "Kanal Releases"},
                {"k": "repos", "typ": "liste", "name": "Repos (owner/name)", "std": ["Kirakodo/ThinkKiraSX", "Kirakodo/ThinkKiraM5", "Kirakodo/ThinkKiraGAT", "Kirakodo/Jarvis_AMP"]},
                {"k": "apps", "typ": "an", "name": "App-Überwachung melden"}, {"k": "apps_kanal", "typ": "kanal", "name": "Mod-Kanal für Alarme"},
                {"k": "veroeffentlichen", "typ": "an", "name": "In Ankündigungs-Kanälen automatisch veröffentlichen (Follow)", "std": True}]},
    {"id": "geplant", "name": "Geplante Nachrichten", "icon": "⏰", "paket": "6A", "braucht": [], "rechte": ["send_messages", "embed_links"],
     "text": "Einmalig oder wiederkehrend (täglich, wöchentlich, monatlich, Cron). Neue Einträge über „Geplante Nachricht“ unten.",
     "felder": [{"k": "an", "typ": "an", "name": "An", "std": True}]},
    {"id": "events", "name": "Server-Events", "icon": "📅", "paket": "7A", "braucht": [], "rechte": ["manage_events"],
     "text": "Events legst du über „Event anlegen“ an. Interessierte bekommen vorher eine Erinnerung per DM.",
     "felder": [{"k": "an", "typ": "an", "name": "Erinnerungen an", "std": True},
                {"k": "vorher_min", "typ": "zahl", "name": "Minuten vorher", "std": 60, "min": 5, "max": 1440},
                {"k": "kanal", "typ": "kanal", "name": "Zusätzlich im Kanal erinnern (optional)"}]},
    {"id": "umfragen", "name": "Umfragen", "icon": "📊", "paket": "8A", "braucht": [], "rechte": ["send_messages", "send_polls"],
     "text": "Discord-Umfragen über „Umfrage“ unten oder /umfrage. Das Ergebnis postet der Bot danach.",
     "felder": [{"k": "ergebnis", "typ": "an", "name": "Ergebnis automatisch posten", "std": True},
                {"k": "wer", "typ": "auswahl", "name": "/umfrage dürfen", "std": "verwalten", "optionen": {"alle": "alle", "verwalten": "Recht „Discord verwalten“"}}]},
    {"id": "zaehler", "name": "Zähler-Kanäle", "icon": "🔢", "paket": "10A", "braucht": [], "rechte": ["manage_channels"],
     "text": "Gesperrte Sprachkanäle oben zeigen Mitglieder und Online. Discord erlaubt nur 2 Umbenennungen je 10 Minuten.",
     "felder": [{"k": "an", "typ": "an", "name": "An"}, {"k": "mitglieder", "typ": "text", "name": "Name Mitglieder", "std": "👥 Mitglieder: {anzahl}"},
                {"k": "online", "typ": "text", "name": "Name Online", "std": "🟢 Online: {anzahl}"}]},
    {"id": "auto_join", "name": "Musik Auto-Join", "icon": "🎶", "paket": "11A", "braucht": [], "rechte": ["connect", "speak"],
     "text": "Betritt jemand den Musik-Kanal, kommt der Bot und spielt die Playlist. Ist er allein, geht er nach X Minuten.",
     "felder": [{"k": "an", "typ": "an", "name": "An"}, {"k": "kanal", "typ": "sprachkanal", "name": "Musik-Kanal"},
                {"k": "playlist", "typ": "text", "name": "Playlist / Suche", "std": "lofi hip hop radio"},
                {"k": "verlassen_min", "typ": "zahl", "name": "Allein → gehen nach (Min.)", "std": 2, "min": 1, "max": 120}]},
    {"id": "jtc", "name": "Join to create", "icon": "➕", "paket": "12A", "braucht": [], "rechte": ["manage_channels", "move_members"],
     "text": "Wer den Erstell-Kanal betritt, bekommt einen eigenen Sprachkanal. Leer = gelöscht. /kanal name|limit für den Besitzer.",
     "felder": [{"k": "an", "typ": "an", "name": "An"}, {"k": "kanal", "typ": "sprachkanal", "name": "Erstell-Kanal"},
                {"k": "kategorie", "typ": "kategorie", "name": "Kategorie (ohne Erstell-Kanal legt Jarvis ihn hier an)"},
                {"k": "name", "typ": "text", "name": "Name neuer Kanäle", "std": "🔊 {name}s Kanal"},
                {"k": "limit", "typ": "zahl", "name": "Personen-Limit (0 = keins)", "std": 0, "min": 0, "max": 99}]},
    {"id": "tickets", "name": "Tickets", "icon": "🎫", "paket": "9A/B/C", "braucht": [], "rechte": ["manage_channels", "send_messages", "attach_files"],
     "text": "Ticket-Knopf → privater Kanal für Person + Team. Schließen → Transkript + Bewertung 1–5 ⭐. Fehlermeldungen von devsven.de werden Tickets.",
     "felder": [{"k": "an", "typ": "an", "name": "An"}, {"k": "kategorie", "typ": "kategorie", "name": "Kategorie für Ticket-Kanäle (leer = neu anlegen)"},
                {"k": "team", "typ": "rolle", "name": "Team-Rolle"}, {"k": "kategorien", "typ": "liste", "name": "Ticket-Arten", "std": ["App-Fehler", "Firmware", "Frage"]},
                {"k": "log_kanal", "typ": "kanal", "name": "Transkripte in Kanal"}, {"k": "web", "typ": "an", "name": "Fehlermeldungen von devsven.de als Ticket", "std": True},
                {"k": "web_kanal", "typ": "kanal", "name": "Wo neue Web-Tickets melden (optional)"}]},
    {"id": "rollen_sync", "name": "Rollen-Sync devsven.de", "icon": "🔄", "paket": "14A", "braucht": ["mitglieder"], "rechte": ["manage_roles"],
     "text": "devsven-Gruppe ↔ Discord-Rolle für verknüpfte Konten. Zuordnung hier (je Zeile) und/oder im Reiter Rechte & Gruppen („Diese Rolle automatisch geben“). „Jetzt synchronisieren“ gleicht sofort ab. Rückrichtung nie für Admin-Gruppen.",
     "felder": [{"k": "an", "typ": "an", "name": "devsven → Discord (geben und wieder nehmen)", "std": True},
                {"k": "zurueck", "typ": "an", "name": "Discord → devsven (Rolle bekommen = Gruppe auf devsven.de)"},
                {"k": "zuordnung", "typ": "liste", "name": "Zuordnung devsven-Gruppe = Discord-Rolle", "std": [],
                 "hilfe": "Je Zeile: devsven-Gruppe (Name oder ID) = Discord-Rolle (Name oder ID), z. B. Kunden = Kunde"},
                {"k": "alle_min", "typ": "zahl", "name": "Automatisch abgleichen alle (Min.)", "std": 5, "min": 1, "max": 1440}]},
    {"id": "erfolge", "name": "Erfolge", "icon": "🏆", "paket": "14B", "braucht": [], "rechte": ["send_messages"],
     "text": "Nachrichten, Musik und Events zählen für die Interface-Erfolge auf devsven.de. Neue Erfolge verkündet der Bot.",
     "felder": [{"k": "an", "typ": "an", "name": "An"}, {"k": "kanal", "typ": "kanal", "name": "Kanal für Erfolge"}]},
    {"id": "jarvis_befehl", "name": "/jarvis", "icon": "🤖", "paket": "14C", "braucht": [], "rechte": [],
     "text": "/jarvis <Befehl> – nur für gekoppelte Besitzer: voller Jarvis (z. B. „Status Server“, App-Überwachung). Antwort nur für dich sichtbar.",
     "felder": [{"k": "an", "typ": "an", "name": "An", "std": True}]},
    {"id": "level", "name": "Level & XP", "icon": "⭐", "paket": "15A", "braucht": [], "rechte": ["send_messages", "manage_roles"],
     "text": "XP für Nachrichten (1× je Minute) und Zeit im Sprachkanal. /rang, /rangliste. Rollen ab Level X.",
     "felder": [{"k": "an", "typ": "an", "name": "An"}, {"k": "kanal", "typ": "kanal", "name": "Level-Ups melden in (leer = gleicher Kanal)"},
                {"k": "xp_min", "typ": "zahl", "name": "XP je Nachricht min", "std": 15, "min": 1, "max": 100},
                {"k": "xp_max", "typ": "zahl", "name": "XP je Nachricht max", "std": 25, "min": 1, "max": 200},
                {"k": "sprache_xp", "typ": "zahl", "name": "XP je Minute im Sprachkanal", "std": 3, "min": 0, "max": 50},
                {"k": "rollen", "typ": "liste", "name": "Rollen ab Level", "std": [], "hilfe": "Je Zeile: Level = Rollenname, z. B. 5 = Stammgast"}]},
    {"id": "tagesfrage", "name": "Frage des Tages", "icon": "💡", "paket": "15B", "braucht": [], "rechte": ["send_messages"],
     "text": "Jeden Tag eine Frage oder einen Fakt von der KI.",
     "felder": [{"k": "an", "typ": "an", "name": "An"}, {"k": "kanal", "typ": "kanal", "name": "Kanal"},
                {"k": "uhrzeit", "typ": "zeit", "name": "Uhrzeit", "std": "09:00"},
                {"k": "art", "typ": "auswahl", "name": "Art", "std": "frage", "optionen": {"frage": "Frage des Tages", "fakt": "Fakt des Tages", "beides": "abwechselnd"}},
                {"k": "thema", "typ": "text", "name": "Thema (optional)", "std": ""}]},
    {"id": "starboard", "name": "Starboard", "icon": "🌟", "paket": "15D", "braucht": ["nachrichten"], "rechte": ["send_messages", "embed_links"],
     "text": "Nachrichten mit vielen ⭐ landen im Highlight-Kanal.",
     "felder": [{"k": "an", "typ": "an", "name": "An"}, {"k": "kanal", "typ": "kanal", "name": "Highlight-Kanal"},
                {"k": "anzahl", "typ": "zahl", "name": "Ab wie vielen ⭐", "std": 3, "min": 1, "max": 50},
                {"k": "emoji", "typ": "text", "name": "Emoji", "std": "⭐"}]},
]
DCA_BEREICHE = {f["id"]: f for f in DCA_FORM}

# Einmal-Aktionen (Fenster, devsven.de, Sprache): Felder wie oben, dazu server
DCA_AKTIONEN = [
    {"id": "rollen_knoepfe", "name": "Rollen-Knöpfe posten", "icon": "🎛️", "paket": "2B", "rechte": ["manage_roles", "send_messages"],
     "felder": [{"k": "kanal", "typ": "kanal", "name": "Kanal", "pflicht": True},
                {"k": "text", "typ": "textarea", "name": "Text", "std": "Hol dir deine Rollen: tippe auf einen Knopf (nochmal tippen = weg)."},
                {"k": "rollen", "typ": "rollen", "name": "Rollen", "pflicht": True},
                {"k": "art", "typ": "auswahl", "name": "Art", "std": "knoepfe", "optionen": {"knoepfe": "Knöpfe", "menue": "Auswahlmenü"}}]},
    {"id": "ticket_knopf", "name": "Ticket-Knopf posten", "icon": "🎫", "paket": "9A", "rechte": ["send_messages"],
     "felder": [{"k": "kanal", "typ": "kanal", "name": "Kanal (z. B. #support)", "pflicht": True},
                {"k": "text", "typ": "textarea", "name": "Text", "std": "Brauchst du Hilfe? Wähle die Art und es öffnet sich ein privates Ticket nur für dich und das Team."}]},
    {"id": "umfrage", "name": "Umfrage", "icon": "📊", "paket": "8A", "rechte": ["send_polls"],
     "felder": [{"k": "kanal", "typ": "kanal", "name": "Kanal", "pflicht": True}, {"k": "frage", "typ": "text", "name": "Frage", "pflicht": True},
                {"k": "antworten", "typ": "liste", "name": "Antworten (je Zeile, 2–10)", "pflicht": True},
                {"k": "dauer_std", "typ": "zahl", "name": "Dauer (Stunden)", "std": 24, "min": 1, "max": 768},
                {"k": "mehrfach", "typ": "an", "name": "Mehrfachauswahl"}]},
    {"id": "event", "name": "Event anlegen", "icon": "📅", "paket": "7A", "rechte": ["manage_events"],
     "felder": [{"k": "titel", "typ": "text", "name": "Titel", "pflicht": True}, {"k": "start", "typ": "datumzeit", "name": "Beginn", "pflicht": True},
                {"k": "dauer_min", "typ": "zahl", "name": "Dauer (Min.)", "std": 120, "min": 5, "max": 10080},
                {"k": "kanal", "typ": "sprachkanal", "name": "Sprachkanal (oder Ort)"}, {"k": "ort", "typ": "text", "name": "Ort (wenn kein Sprachkanal)"},
                {"k": "beschreibung", "typ": "textarea", "name": "Beschreibung"}, {"k": "bild", "typ": "text", "name": "Bild-Adresse (optional)"},
                {"k": "wiederholen", "typ": "auswahl", "name": "Wiederholen", "std": "", "optionen": {"": "nein", "taeglich": "täglich", "woechentlich": "wöchentlich", "monatlich": "monatlich"}}]},
    {"id": "automod", "name": "AutoMod-Regel", "icon": "🧱", "paket": "3A/3B", "rechte": ["manage_guild"],
     "felder": [{"k": "art", "typ": "auswahl", "name": "Art", "std": "woerter",
                 "optionen": {"woerter": "Wortliste", "spam": "Spam", "erwaehnungen": "Zu viele Erwähnungen", "einladungen": "Einladungen fremder Server",
                              "schimpfwoerter": "Schimpfwort-Listen von Discord"}},
                {"k": "woerter", "typ": "liste", "name": "Wörter (je Zeile, * = Platzhalter)"},
                {"k": "grenze", "typ": "zahl", "name": "Erwähnungen ab", "std": 5, "min": 2, "max": 50},
                {"k": "aktion", "typ": "auswahl", "name": "Aktion", "std": "blocken", "optionen": {"blocken": "blocken", "timeout": "blocken + Timeout", "melden": "nur melden"}},
                {"k": "timeout_min", "typ": "zahl", "name": "Timeout (Min.)", "std": 10, "min": 1, "max": 40320},
                {"k": "meldekanal", "typ": "kanal", "name": "Meldungen in Kanal (optional, sonst Protokoll-Kanal)"},
                {"k": "ausnahme_rollen", "typ": "rollen", "name": "Ausnahmen: Rollen"}, {"k": "ausnahme_kanaele", "typ": "kanaele", "name": "Ausnahmen: Kanäle"}]},
    {"id": "geplant_neu", "name": "Geplante Nachricht", "icon": "⏰", "paket": "6A", "rechte": ["send_messages"],
     "felder": [{"k": "art", "typ": "auswahl", "name": "Art", "std": "nachricht",
                 "optionen": {"nachricht": "Nachricht in Kanal", "erinnerung": "Erinnerung per DM (Kanal = @Person oder mich)", "musik": "Musik starten (Text = Playlist, Kanal = Sprachkanal)"}},
                {"k": "kanal", "typ": "text", "name": "Kanal / @Person / Sprachkanal", "pflicht": True}, {"k": "text", "typ": "textarea", "name": "Text", "pflicht": True},
                {"k": "titel", "typ": "text", "name": "Titel (macht eine Karte/Embed)"}, {"k": "bild", "typ": "text", "name": "Bild-Adresse (optional)"},
                {"k": "wann", "typ": "datumzeit", "name": "Wann (erstes Mal)", "pflicht": True},
                {"k": "wiederholen", "typ": "auswahl", "name": "Wiederholen", "std": "nie",
                 "optionen": {"nie": "einmalig", "taeglich": "täglich", "woechentlich": "wöchentlich", "monatlich": "monatlich", "cron": "Cron"}},
                {"k": "cron", "typ": "text", "name": "Cron (Min Std Tag Monat Wochentag)", "hilfe": "z. B. 0 20 * * 5 = freitags 20 Uhr"}]},
    {"id": "gewinnspiel", "name": "Gewinnspiel", "icon": "🎉", "paket": "15C", "rechte": ["send_messages", "embed_links"],
     "felder": [{"k": "kanal", "typ": "kanal", "name": "Kanal", "pflicht": True}, {"k": "preis", "typ": "text", "name": "Preis", "pflicht": True},
                {"k": "ende", "typ": "datumzeit", "name": "Ende", "pflicht": True}, {"k": "gewinner", "typ": "zahl", "name": "Gewinner", "std": 1, "min": 1, "max": 20},
                {"k": "text", "typ": "textarea", "name": "Text (optional)"}]},
    {"id": "moderieren", "name": "Moderieren", "icon": "🛡️", "paket": "4A", "rechte": ["moderate_members"],
     "felder": [{"k": "nutzer", "typ": "text", "name": "Nutzer (Name oder ID)", "pflicht": True},
                {"k": "aktion", "typ": "auswahl", "name": "Aktion", "std": "timeout",
                 "optionen": {"timeout": "Timeout", "timeout_weg": "Timeout aufheben", "warn": "Verwarnen", "kick": "Kick", "ban": "Bann", "unban": "Entbannen"}},
                {"k": "dauer", "typ": "text", "name": "Dauer (z. B. 10m, 2h, 1d)", "std": "10m"}, {"k": "grund", "typ": "text", "name": "Grund"}]},
]
DCA_AKT = {a["id"]: a for a in DCA_AKTIONEN}
# Rechte, die der Bot für die neuen Funktionen braucht (für den Hinweis „neu einladen“)
DCA_RECHT_NAMEN = {"send_messages": "Nachrichten senden", "embed_links": "Links einbetten", "manage_roles": "Rollen verwalten",
                   "moderate_members": "Mitglieder im Timeout", "kick_members": "Mitglieder kicken", "ban_members": "Mitglieder bannen",
                   "manage_channels": "Kanäle verwalten", "move_members": "Mitglieder verschieben", "manage_events": "Events verwalten",
                   "manage_guild": "Server verwalten (AutoMod)", "send_polls": "Umfragen erstellen", "attach_files": "Dateien anhängen",
                   "connect": "Verbinden", "speak": "Sprechen"}


def _dca_std() -> dict:
    out = {}
    for f in DCA_FORM:
        out[f["id"]] = {x["k"]: (list(x["std"]) if isinstance(x.get("std"), list) else x.get("std", False if x["typ"] == "an" else ([] if x["typ"] in ("liste", "rollen", "kanaele") else 0 if x["typ"] == "zahl" else "")))
                        for x in f["felder"]}
    out["geplant"]["liste"] = []
    return out


def _dca_wert(x: dict, v):
    """Ein Formularwert in den richtigen Typ (gleiche Regeln für Fenster, Sprache und devsven.de)."""
    t = x["typ"]
    if t == "an":
        return v.strip().lower() in ("1", "true", "ja", "an", "on", "ein") if isinstance(v, str) else bool(v)
    if t == "zahl":
        try:
            n = int(float(v))
        except (TypeError, ValueError):
            n = int(x.get("std") or 0)
        return max(int(x.get("min", -10 ** 9)), min(int(x.get("max", 10 ** 9)), n))
    if t in ("liste", "rollen", "kanaele"):
        items = v if isinstance(v, list) else str(v or "").replace("\r", "").split("\n")
        return [str(i).strip()[:300] for i in items if str(i).strip()][:50]
    if t == "auswahl":
        v = str(v or "")
        return v if v in (x.get("optionen") or {}) else x.get("std", "")
    if t == "zeit":
        m = _re.match(r"^\s*(\d{1,2})[:.](\d{2})", str(v or ""))
        return f"{min(23, int(m.group(1))):02d}:{min(59, int(m.group(2))):02d}" if m else (x.get("std") or "09:00")
    return str(v if v is not None else "").strip()[:1800 if t == "textarea" else 300]


def _dca_cfg(b: dict) -> dict:
    """Automatik-Einstellungen eines Bots, mit Standardwerten aufgefüllt und geprüft."""
    raw = b.get("auto") if isinstance(b.get("auto"), dict) else {}
    out = _dca_std()
    for f in DCA_FORM:
        r = raw.get(f["id"]) if isinstance(raw.get(f["id"]), dict) else {}
        for x in f["felder"]:
            if x["k"] in r:
                out[f["id"]][x["k"]] = _dca_wert(x, r[x["k"]])
    gl = ((raw.get("geplant") or {}).get("liste") if isinstance(raw.get("geplant"), dict) else None) or []
    out["geplant"]["liste"] = [_dca_geplant_clean(g) for g in gl if isinstance(g, dict) and g.get("id")][:60]
    return out


def _dca_geplant_clean(g: dict) -> dict:
    w = str(g.get("wiederholen") or "nie")
    return {"id": str(g["id"])[:20], "an": g.get("an", True) not in (False, 0, "0", "aus", "false"), "kanal": str(g.get("kanal") or "")[:100],
            "text": str(g.get("text") or "")[:1900], "titel": str(g.get("titel") or "")[:200], "bild": str(g.get("bild") or "")[:500],
            "wann": str(g.get("wann") or "")[:16], "wiederholen": w if w in ("nie", "taeglich", "woechentlich", "monatlich", "cron") else "nie",
            "cron": str(g.get("cron") or "")[:60], "von": str(g.get("von") or "")[:64],
            "art": str(g.get("art") or "nachricht") if str(g.get("art") or "nachricht") in ("nachricht", "musik", "erinnerung") else "nachricht"}


def _dca_set(bid: str, bereich: str, werte: dict, quelle: str = "jarvis") -> dict:
    """Einen Bereich speichern (Teilwerte reichen). Gibt die neuen Einstellungen des Bereichs zurück."""
    if bereich not in DCA_BEREICHE:
        raise RuntimeError(f"Unbekannter Bereich „{bereich}“ ({', '.join(DCA_BEREICHE)}).")
    bl = _dc_bots()
    b = next((x for x in bl if x["id"] == bid), None)
    if not b:
        raise RuntimeError("Bot nicht gefunden.")
    cfg = _dca_cfg(b)
    felder = {x["k"]: x for x in DCA_BEREICHE[bereich]["felder"]}
    for k, v in (werte or {}).items():
        if k in felder:
            cfg[bereich][k] = _dca_wert(felder[k], v)
    b["auto"] = cfg
    b["geaendert"] = time.time()
    b["quelle"] = quelle
    _dc_save_bots(bl)
    return cfg[bereich]


def _dca_bot_by_any(bot: str = "") -> dict:
    b = _dc_bot(bot)
    if not b:
        raise RuntimeError("Es gibt noch keinen Discord-Bot. Sag „Öffne Discord-Bots“." if not _dc_bots() else f"Den Bot „{bot}“ finde ich nicht.")
    return b


def _dca_client(b: dict):
    cl = (_dc_run.get(b["id"]) or {}).get("client")
    if not cl or _dc_status(b["id"]) != "online":
        raise RuntimeError(f"„{b.get('name')}“ ist nicht online. Sag „Starte {b.get('name')}“.")
    return cl


def _dca_guilds(cl, server: str = "") -> list:
    gs = list(cl.guilds)
    if not gs:
        raise RuntimeError("Der Bot ist noch auf keinem Server.")
    if server:
        sel = [g for g in gs if str(g.id) == str(server) or _pc_norm(server) in _pc_norm(g.name)]
        if not sel:
            hit = _pc_best(server, [(g.name, g) for g in gs])
            sel = [hit] if hit else []
        if not sel:
            raise RuntimeError(f"Den Server „{server}“ kennt der Bot nicht ({', '.join(g.name for g in gs)}).")
        return sel
    return gs


def _dca_ch(g, ref, art: str = "text"):
    """Kanal auf einem Server aus ID, <#ID>, #name oder Name. art: text|sprache|kategorie"""
    if g is None or not ref:
        return None
    r = str(ref).strip()
    m = _re.match(r"^<#(\d+)>$", r) or _re.match(r"^(\d{15,22})$", r)
    if m:
        c = g.get_channel(int(m.group(1)))
        return c
    pool = {"text": g.text_channels, "sprache": g.voice_channels, "kategorie": g.categories}.get(art, g.text_channels)
    return _pc_best(r.lstrip("#").split("›")[-1].strip(), [(c.name, c) for c in pool])


def _dca_rolle(g, ref):
    if g is None or not ref:
        return None
    r = str(ref).strip()
    m = _re.match(r"^<@&(\d+)>$", r) or _re.match(r"^(\d{15,22})$", r)
    if m:
        return g.get_role(int(m.group(1)))
    return _dc_role(g, r.split("›")[-1].strip())


def _dca_fmt(text: str, **kw) -> str:
    out = str(text or "")
    for k, v in kw.items():
        out = out.replace("{" + k + "}", str(v))
    return out[:1990]


def _dca_sek(s, std: int = 600) -> int:
    """Dauer aus „10m“, „2 Std“, „1d“, „30 Minuten“, „1h30m“ in Sekunden."""
    t = _pc_norm(str(s or ""))
    if not t:
        return std
    if t.isdigit():
        return int(t) * 60
    mult = {"s": 1, "sek": 1, "sekunde": 1, "sekunden": 1, "m": 60, "min": 60, "minute": 60, "minuten": 60, "h": 3600, "std": 3600,
            "stunde": 3600, "stunden": 3600, "d": 86400, "t": 86400, "tag": 86400, "tage": 86400, "tagen": 86400, "w": 604800, "woche": 604800, "wochen": 604800}
    tot = 0
    for n, u in _re.findall(r"(\d+)\s*([a-z]+)", t):
        tot += int(n) * mult.get(u, 60 if u.startswith("m") else 3600 if u.startswith(("h", "st")) else 86400 if u.startswith(("d", "t")) else 60)
    return tot or std


def _dca_dauer_text(sec: int) -> str:
    sec = int(sec)
    if sec % 86400 == 0:
        return f"{sec // 86400} Tag" + ("e" if sec // 86400 != 1 else "")
    if sec % 3600 == 0:
        return f"{sec // 3600} Std."
    return f"{max(1, sec // 60)} Min."


def _dca_now() -> _dt.datetime:
    return _dt.datetime.now(_tz())


def _dca_state() -> dict:
    s = _kv_get("dca_state", {}) or {}
    return s if isinstance(s, dict) else {}


def _dca_state_set(**kw) -> dict:
    s = _dca_state()
    s.update(kw)
    _kv_set("dca_state", s)
    return s


def _dca_task(coro) -> None:
    try:
        asyncio.get_running_loop().create_task(coro)
    except RuntimeError:
        coro.close()


# ---------------- Protokoll ----------------
def _dca_klar(g, text: str) -> str:
    """<@123>, <#123>, <@&123> → lesbare Namen (für Jarvis, devsven.de und Sprache)."""
    def nm(m):
        art, i = m.group(1).replace("!", ""), int(m.group(2))
        try:
            if art == "#":
                c = g.get_channel(i) if g is not None else None
                return "#" + c.name if c else "#Kanal"
            if art == "@&":
                r = g.get_role(i) if g is not None else None
                return "@" + r.name if r else "@Rolle"
            x = g.get_member(i) if g is not None else None
            return "@" + x.display_name if x else "@Nutzer"
        except Exception:  # noqa: BLE001
            return "@?"
    return _re.sub(r"<(@&|@!?|#)(\d+)>", nm, str(text))


def _dca_log(b: dict, g, art: str, text: str, wer: str = "", wer_id="", posten: bool = True, felder: dict | None = None) -> dict:
    e = {"t": round(time.time(), 1), "bid": b["id"], "bot": b.get("name") or "", "gid": str(getattr(g, "id", "") or ""), "server": getattr(g, "name", "") or "",
         "art": art, "text": _dca_klar(g, text)[:600], "wer": str(wer or "")[:80], "wer_id": str(wer_id or "")}
    lst = _kv_get("dca_log", []) or []
    lst.append(e)
    _kv_set("dca_log", lst[-1500:])
    if posten and g is not None:
        _dca_task(_dca_log_post(b, g, dict(e, text=str(text)[:600]), felder or {}))
    return e


async def _dca_log_post(b: dict, g, e: dict, felder: dict) -> None:
    c = _dca_cfg(b)["log"]
    if not c["an"] or not c.get("art_" + e["art"], True) or not c["kanal"]:
        return
    ch = _dca_ch(g, c["kanal"])
    if not ch:
        return
    try:
        discord = _dc_lib()
        em = discord.Embed(title=DCA_LOG_ARTEN.get(e["art"], e["art"]), description=e["text"][:3900], color=DCA_LOG_FARBE.get(e["art"], 0x5865F2),
                           timestamp=_dt.datetime.now(_dt.timezone.utc))
        if e["wer"]:
            em.set_footer(text=f"{e['wer']} · {e['wer_id']}" if e["wer_id"] else e["wer"])
        for k, v in felder.items():
            if v:
                em.add_field(name=str(k)[:250], value=str(v)[:1000], inline=False)
        await ch.send(embed=em)
    except Exception as exc:  # noqa: BLE001
        print(f"[Discord] Protokoll-Kanal: {exc!r}", flush=True)


def dca_protokoll(bot: str = "", art: str = "", stunden: float = 24, server: str = "", limit: int = 200) -> list[dict]:
    t0 = time.time() - float(stunden or 24) * 3600
    b = _dc_bot(bot) if bot else None
    out = [e for e in (_kv_get("dca_log", []) or []) if e.get("t", 0) >= t0 and (not b or e.get("bid") == b["id"])
           and (not art or e.get("art") == art) and (not server or _pc_norm(server) in _pc_norm(e.get("server", "")))]
    return out[-limit:]


# ---------------- Ereignisse aus Discord (vom Bot weitergereicht) ----------------
_dca_voice_t: dict = {}   # (bid, gid, uid) -> seit wann im Sprachkanal (Level-XP)
_dca_xp_cd: dict = {}     # (bid, gid, uid) -> letzte XP-Nachricht
_dca_alone: dict = {}     # (bid, gid) -> Aufgabe „allein, gleich gehen“


async def _dca_ev(bid: str, art: str, cl, *args) -> None:
    """Ein Ereignis an die Automatisierungen geben. Fehler dürfen den Bot nie stören."""
    b = _dc_bot(bid)
    if not b or IS_PC:
        return
    try:
        fn = _DCA_EV.get(art)
        if fn:
            await fn(b, cl, *args)
    except Exception as exc:  # noqa: BLE001
        print(f"[Discord] Automatik {art}: {exc!r}", flush=True)


async def _dca_member_join(b, cl, m) -> None:
    c = _dca_cfg(b)
    g = m.guild
    _dca_log(b, g, "beitritt", f"{m.mention} ({m}) ist beigetreten. Konto erstellt {m.created_at.astimezone(_tz()).strftime('%d.%m.%Y')}.", m.display_name, m.id)
    if c["auto_rolle"]["an"]:
        r = _dca_rolle(g, c["auto_rolle"]["bots" if m.bot else "menschen"])
        if r:
            try:
                await m.add_roles(r, reason="Jarvis Auto-Rolle")
            except Exception as exc:  # noqa: BLE001
                _dca_log(b, g, "rollen", f"Auto-Rolle {r.name} ging nicht: {str(exc)[:150]}", posten=False)
    w = c["willkommen"]
    if w["an"] and not m.bot:
        ch = _dca_ch(g, w["kanal"]) or g.system_channel
        if ch:
            await ch.send(_dca_fmt(w["text"], name=m.display_name, erwaehnung=m.mention, server=g.name, anzahl=g.member_count or ""))


async def _dca_member_remove(b, cl, m) -> None:
    c = _dca_cfg(b)
    g = m.guild
    _dca_log(b, g, "austritt", f"{m} hat den Server verlassen.", m.display_name, m.id)
    a = c["abschied"]
    if a["an"] and not m.bot:
        ch = _dca_ch(g, a["kanal"]) or g.system_channel
        if ch:
            await ch.send(_dca_fmt(a["text"], name=m.display_name, erwaehnung=m.mention, server=g.name, anzahl=g.member_count or ""))


async def _dca_member_update(b, cl, before, after) -> None:
    alt, neu = {r.id for r in before.roles}, {r.id for r in after.roles}
    if alt == neu:
        return
    g = after.guild
    plus = [g.get_role(i) for i in neu - alt]
    minus = [g.get_role(i) for i in alt - neu]
    txt = " · ".join([*(f"+ {r.name}" for r in plus if r), *(f"− {r.name}" for r in minus if r)])
    _dca_log(b, g, "rollen", f"{after.mention}: {txt}", after.display_name, after.id)
    # Discord → devsven: Rolle aus der Zuordnung bekommen = devsven-Gruppe (nur wenn eingeschaltet, nie für Admin-Gruppen)
    c = _dca_cfg(b)["rollen_sync"]
    link = _dc_links().get(str(after.id))
    if not c["zurueck"] or not link:
        return
    for p in _dca_zuordnung(b):
        if p["admin"] or _dca_in_gruppe(link, p["dsv"]):
            continue
        r0 = _dca_rolle(g, p["rolle"])
        if r0 and any(r and r.id == r0.id for r in plus):
            q = _kv_get("dca_gruppen_wunsch", []) or []
            q.append({"discord_id": str(after.id), "benutzer": link.get("benutzer"), "gruppe_id": str(p["dsv"][0]), "t": time.time()})
            _kv_set("dca_gruppen_wunsch", q[-50:])
            _dca_log(b, g, "rollen", f"{after.display_name} bekommt auf devsven.de die Gruppe {p['dsv'][0]} (Rollen-Sync).", posten=False)


async def _dca_ban(b, cl, g, user) -> None:
    _dca_log(b, g, "bans", f"{user} wurde gebannt.", getattr(user, "display_name", str(user)), user.id)


async def _dca_unban(b, cl, g, user) -> None:
    _dca_log(b, g, "bans", f"{user} wurde entbannt.", str(user), user.id)


async def _dca_msg_delete(b, cl, payload) -> None:
    if not payload.guild_id:
        return
    g = cl.get_guild(payload.guild_id)
    m = payload.cached_message
    if m and m.author.bot:
        return
    ch = g.get_channel(payload.channel_id) if g else None
    if m:
        _dca_log(b, g, "geloescht", f"In #{getattr(ch, 'name', '?')} von {m.author.mention}:\n{(m.content or '(ohne Text)')[:1500]}", m.author.display_name, m.author.id)
    else:
        _dca_log(b, g, "geloescht", f"Eine ältere Nachricht in #{getattr(ch, 'name', '?')} wurde gelöscht (Inhalt nicht mehr im Speicher).")


async def _dca_msg_edit(b, cl, before, after) -> None:
    if not after.guild or after.author.bot or (before.content or "") == (after.content or ""):
        return
    _dca_log(b, after.guild, "bearbeitet", f"In #{after.channel.name} von {after.author.mention} ([zur Nachricht]({after.jump_url}))",
             after.author.display_name, after.author.id, felder={"Vorher": (before.content or "–")[:1000], "Nachher": (after.content or "–")[:1000]})


async def _dca_voice(b, cl, member, before, after) -> None:
    g = member.guild
    if member.bot:
        return
    c = _dca_cfg(b)
    key = (b["id"], g.id, member.id)
    if before.channel != after.channel:
        if before.channel and not after.channel:
            _dca_log(b, g, "sprache", f"{member.mention} hat 🔊 {before.channel.name} verlassen.", member.display_name, member.id)
        elif after.channel and not before.channel:
            _dca_log(b, g, "sprache", f"{member.mention} ist in 🔊 {after.channel.name}.", member.display_name, member.id)
        else:
            _dca_log(b, g, "sprache", f"{member.mention}: 🔊 {before.channel.name} → {after.channel.name}", member.display_name, member.id)
        # Level-XP für Zeit im Sprachkanal
        if before.channel and key in _dca_voice_t:
            _dca_xp_voice(b, g, member, time.time() - _dca_voice_t.pop(key))
        if after.channel and after.channel != g.afk_channel:
            _dca_voice_t[key] = time.time()
    # Join to create
    j = c["jtc"]
    if j["an"] and after.channel and before.channel != after.channel and _dca_ch(g, j["kanal"], "sprache") == after.channel:
        await _dca_jtc_create(b, g, member, after.channel, j)
    if before.channel and before.channel != after.channel:
        await _dca_jtc_cleanup(b, before.channel)
    # Musik Auto-Join
    a = c["auto_join"]
    if a["an"] and after.channel and before.channel != after.channel and _dca_ch(g, a["kanal"], "sprache") == after.channel:
        vc = g.voice_client
        if not vc or not vc.is_connected() or not (vc.is_playing() or vc.is_paused()):
            await dc_play(a["playlist"] or "lofi hip hop radio", b["id"], member=member, von="Auto-Join")


def _dca_leave_s(bid: str) -> int:
    b = _dc_bot(bid)
    return int(_dca_cfg(b)["auto_join"]["verlassen_min"] * 60) if b and _dca_cfg(b)["auto_join"]["an"] else 120


# ---------------- Join to create ----------------
async def _dca_jtc_create(b, g, member, hub, j) -> None:
    discord = _dc_lib()
    ow = dict(hub.category.overwrites) if hub.category else {}
    ow[member] = discord.PermissionOverwrite(manage_channels=True, move_members=True, connect=True, view_channel=True)
    ch = await g.create_voice_channel(_dca_fmt(j["name"], name=member.display_name)[:95], category=hub.category,
                                      user_limit=int(j["limit"] or 0), overwrites=ow, reason="Jarvis Join to create")
    st = _dca_state()
    jt = st.get("jtc", {})
    jt[str(ch.id)] = {"owner": str(member.id), "bid": b["id"], "gid": str(g.id), "t": time.time()}
    _dca_state_set(jtc=jt)
    try:
        await member.move_to(ch)
    except Exception:  # noqa: BLE001
        await ch.delete(reason="Besitzer nicht verschiebbar")
        jt.pop(str(ch.id), None)
        _dca_state_set(jtc=jt)


async def _dca_jtc_cleanup(b, ch) -> None:
    jt = _dca_state().get("jtc", {})
    if str(ch.id) not in jt or [m for m in ch.members if not m.bot]:
        return
    try:
        await ch.delete(reason="Jarvis Join to create: leer")
    except Exception as exc:  # noqa: BLE001
        print(f"[Discord] JTC löschen: {exc!r}", flush=True)
    jt.pop(str(ch.id), None)
    _dca_state_set(jtc=jt)


async def dca_kanal(b, member, name: str = "", limit: int | None = None) -> str:
    vc = getattr(getattr(member, "voice", None), "channel", None)
    info = _dca_state().get("jtc", {}).get(str(getattr(vc, "id", "")))
    if not vc or not info:
        return "Du bist in keinem eigenen Sprachkanal (Join to create)."
    if info["owner"] != str(member.id) and not _dc_is_owner(member.id):
        return "Nur der Besitzer des Kanals darf das."
    kw = {}
    if name:
        kw["name"] = name[:95]
    if limit is not None:
        kw["user_limit"] = max(0, min(99, int(limit)))
    if not kw:
        return "Was soll ich ändern? `/kanal name:…` oder `/kanal limit:…`"
    await vc.edit(**kw, reason=f"{member.display_name} per /kanal")
    return "✅ Kanal geändert."


# ---------------- Nachrichten: Level, Aktivität, Antworten in Web-Tickets ----------------
def _dca_lvl(xp: int) -> int:
    n = 0
    while xp >= 5 * n * n + 50 * n + 100:
        xp -= 5 * n * n + 50 * n + 100
        n += 1
    return n


def _dca_lvl_rest(xp: int) -> tuple[int, int, int]:
    n = 0
    while xp >= 5 * n * n + 50 * n + 100:
        xp -= 5 * n * n + 50 * n + 100
        n += 1
    return n, xp, 5 * n * n + 50 * n + 100


def _dca_aktiv(uid, art: str, n: int = 1) -> None:
    a = _kv_get("dca_aktiv", {}) or {}
    x = a.setdefault(str(uid), {"nachrichten": 0, "musik": 0, "events": 0, "sprache_min": 0})
    x[art] = x.get(art, 0) + n
    x["t"] = time.time()
    _kv_set("dca_aktiv", a)


async def _dca_xp_add(b, g, member, n: int, ch=None) -> None:
    c = _dca_cfg(b)["level"]
    if not c["an"] or n <= 0:
        return
    xs = _kv_get("dca_xp", {}) or {}
    k = f"{b['id']}:{g.id}:{member.id}"
    x = xs.setdefault(k, {"xp": 0, "name": member.display_name})
    alt = _dca_lvl(x["xp"])
    x["xp"] += int(n)
    x["name"] = member.display_name
    neu = _dca_lvl(x["xp"])
    _kv_set("dca_xp", xs)
    if neu <= alt:
        return
    zch = _dca_ch(g, c["kanal"]) or ch
    if zch:
        try:
            await zch.send(f"🎉 {member.mention} ist jetzt **Level {neu}**!")
        except Exception:  # noqa: BLE001
            pass
    for line in c["rollen"]:
        m = _re.match(r"^\s*(\d+)\s*[=:>-]+\s*(.+)$", line)
        if m and int(m.group(1)) <= neu:
            r = _dca_rolle(g, m.group(2))
            if r and r not in getattr(member, "roles", []):
                try:
                    await member.add_roles(r, reason=f"Level {neu}")
                except Exception as exc:  # noqa: BLE001
                    print(f"[Discord] Level-Rolle: {exc!r}", flush=True)


def _dca_xp_voice(b, g, member, sec: float) -> None:
    mins = int(sec // 60)
    if mins <= 0:
        return
    _dca_aktiv(member.id, "sprache_min", mins)
    c = _dca_cfg(b)["level"]
    if c["an"] and c["sprache_xp"]:
        _dca_task(_dca_xp_add(b, g, member, mins * c["sprache_xp"]))


async def _dca_message(b, cl, msg) -> None:
    if msg.author.bot or not msg.guild:
        return
    _dca_aktiv(msg.author.id, "nachrichten")
    c = _dca_cfg(b)
    if c["level"]["an"]:
        k = (b["id"], msg.guild.id, msg.author.id)
        if time.time() - _dca_xp_cd.get(k, 0) >= 60:
            _dca_xp_cd[k] = time.time()
            await _dca_xp_add(b, msg.guild, msg.author, _dca_rnd.randint(min(c["level"]["xp_min"], c["level"]["xp_max"]), max(c["level"]["xp_min"], c["level"]["xp_max"])), msg.channel)
    # Antworten des Teams in einem Web-Ticket gehen an devsven.de zurück
    t = _dca_ticket_by_ch(msg.channel.id)
    if t and t.get("web_id") and t.get("offen") and (msg.content or "").strip() and not (msg.content or "").startswith("/"):
        _dca_web_antwort(t, msg.author.display_name, msg.content)


def _dca_web_antwort(t: dict, von: str, text: str) -> None:
    q = _kv_get("dca_ticket_antworten", []) or []
    q.append({"web_id": t["web_id"], "nr": t["nr"], "von": von[:80], "text": text[:1900], "t": time.time()})
    _kv_set("dca_ticket_antworten", q[-200:])


# ---------------- Starboard ----------------
async def _dca_reaction(b, cl, p) -> None:
    c = _dca_cfg(b)["starboard"]
    if not c["an"] or not p.guild_id or str(p.emoji) != (c["emoji"] or "⭐"):
        return
    g = cl.get_guild(p.guild_id)
    zch = _dca_ch(g, c["kanal"])
    if not zch or p.channel_id == zch.id:
        return
    star = _kv_get("dca_star", {}) or {}
    if str(p.message_id) in star:
        return
    ch = g.get_channel(p.channel_id) or await g.fetch_channel(p.channel_id)
    msg = await ch.fetch_message(p.message_id)
    n = next((r.count for r in msg.reactions if str(r.emoji) == str(p.emoji)), 0)
    if n < c["anzahl"] or msg.author.bot:
        return
    discord = _dc_lib()
    em = discord.Embed(description=(msg.content or "")[:3900], color=0xFFD700, timestamp=msg.created_at)
    em.set_author(name=msg.author.display_name, icon_url=getattr(msg.author.display_avatar, "url", None))
    em.add_field(name="Original", value=f"[Zur Nachricht]({msg.jump_url}) in #{ch.name}", inline=False)
    img = next((a.url for a in msg.attachments if (a.content_type or "").startswith("image")), None)
    if img:
        em.set_image(url=img)
    s = await zch.send(content=f"{c['emoji'] or '⭐'} **{n}**", embed=em)
    star[str(p.message_id)] = str(s.id)
    _kv_set("dca_star", dict(list(star.items())[-2000:]))


# ---------------- AutoMod-Meldungen ----------------
async def _dca_automod_action(b, cl, ex) -> None:
    g = ex.guild
    who = ex.member or g.get_member(ex.user_id)
    _dca_log(b, g, "automod", f"AutoMod hat eine Nachricht von {getattr(who, 'mention', ex.user_id)} in <#{ex.channel_id}> angehalten.",
             getattr(who, "display_name", ""), ex.user_id,
             felder={"Treffer": ex.matched_keyword or ex.matched_content or "", "Inhalt": (ex.content or "")[:900]})


_dca_am_seen: dict = {}


async def _dca_automod_action_once(b, cl, ex) -> None:
    # Discord schickt je ausgelöster Aktion ein Ereignis (blocken + melden + Timeout = 3): nur einmal protokollieren
    k = (ex.guild_id, ex.user_id, ex.rule_id, ex.message_id or ex.content)
    if time.time() - _dca_am_seen.get(k, 0) < 30:
        return
    _dca_am_seen[k] = time.time()
    if len(_dca_am_seen) > 500:
        for kk in list(_dca_am_seen)[:250]:
            _dca_am_seen.pop(kk, None)
    await _dca_automod_action(b, cl, ex)


# ---------------- Knöpfe/Menüs (Rollen, Tickets, Bewertung): custom_id „dca:…“, gehen auch nach Neustart ----------------
async def _dca_interaction(b, cl, inter) -> None:
    discord = _dc_lib()
    if inter.type != discord.InteractionType.component:
        return
    cid = str((inter.data or {}).get("custom_id") or "")
    if not cid.startswith("dca:"):
        return
    teil = cid.split(":")
    try:
        if teil[1] == "rr":       # Rollen-Knopf: an/aus
            await _dca_rr_toggle(b, inter, int(teil[2]))
        elif teil[1] == "rs":     # Rollen-Menü: genau die gewählten (aus diesem Menü)
            await _dca_rr_select(b, inter)
        elif teil[1] == "tk" and teil[2] == "auf":
            vals = (inter.data or {}).get("values") or []
            await _dca_ticket_open(b, inter, vals[0] if vals else (teil[3] if len(teil) > 3 else "Frage"))
        elif teil[1] == "tk" and teil[2] == "zu":
            await inter.response.defer(ephemeral=True)
            r = await dca_ticket_close(b, int(teil[3]), inter.user)
            await inter.followup.send(r.get("meldung") or r.get("fehler"), ephemeral=True)
        elif teil[1] == "tk" and teil[2] == "st":
            await _dca_ticket_rate(b, inter, int(teil[3]), int(teil[4]))
        elif teil[1] == "gw":     # Gewinnspiel: mitmachen / austreten
            await _dca_gw_klick(b, inter, teil[2])
    except Exception as exc:  # noqa: BLE001
        print(f"[Discord] Knopf {cid}: {exc!r}", flush=True)
        try:
            if not inter.response.is_done():
                await inter.response.send_message(f"Ging nicht: {str(exc)[:150]}", ephemeral=True)
        except Exception:  # noqa: BLE001
            pass


def _dca_rolle_sicher(g, r) -> str:
    if r is None:
        return "Diese Rolle gibt es nicht mehr."
    p = r.permissions
    if p.administrator or p.manage_guild or p.manage_roles or p.ban_members or p.kick_members:
        return f"„{r.name}“ hat Verwaltungsrechte und kann nicht per Knopf vergeben werden."
    if g.me and r >= g.me.top_role:
        return f"„{r.name}“ steht über der Bot-Rolle. Server-Einstellungen → Rollen → Bot-Rolle nach oben ziehen."
    return ""


async def _dca_rr_toggle(b, inter, rid: int) -> None:
    g = inter.guild
    r = g.get_role(rid)
    err = _dca_rolle_sicher(g, r)
    if err:
        return await inter.response.send_message(err, ephemeral=True)
    m = inter.user
    if r in m.roles:
        await m.remove_roles(r, reason="Rollen-Knopf")
        await inter.response.send_message(f"➖ Rolle **{r.name}** entfernt.", ephemeral=True)
    else:
        await m.add_roles(r, reason="Rollen-Knopf")
        await inter.response.send_message(f"➕ Rolle **{r.name}** bekommen.", ephemeral=True)


async def _dca_rr_select(b, inter) -> None:
    g, m = inter.guild, inter.user
    want = {int(v) for v in (inter.data or {}).get("values") or [] if str(v).isdigit()}
    menu_ids = set()
    for row in getattr(inter.message, "components", []) or []:
        for it in getattr(row, "children", []) or []:
            for o in getattr(it, "options", []) or []:
                if str(o.value).isdigit():
                    menu_ids.add(int(o.value))
    plus = [g.get_role(i) for i in want if g.get_role(i) and g.get_role(i) not in m.roles]
    minus = [r for r in m.roles if r.id in menu_ids and r.id not in want]
    for r in plus:
        if _dca_rolle_sicher(g, r):
            return await inter.response.send_message(_dca_rolle_sicher(g, r), ephemeral=True)
    if plus:
        await m.add_roles(*plus, reason="Rollen-Menü")
    if minus:
        await m.remove_roles(*minus, reason="Rollen-Menü")
    await inter.response.send_message("✅ Rollen aktualisiert: " + (", ".join(r.name for r in [r for r in m.roles if r.id in want]) or "keine"), ephemeral=True)


async def dca_rollen_knoepfe(b, g, kanal: str, text: str, rollen: list, art: str = "knoepfe") -> dict:
    discord = _dc_lib()
    ch = _dca_ch(g, kanal)
    if not ch:
        return {"fehler": f"Kanal „{kanal}“ gibt es auf {g.name} nicht."}
    rl = []
    for x in rollen:
        r = _dca_rolle(g, x)
        if not r:
            return {"fehler": f"Rolle „{x}“ gibt es auf {g.name} nicht."}
        err = _dca_rolle_sicher(g, r)
        if err:
            return {"fehler": err}
        rl.append(r)
    if not rl:
        return {"fehler": "Welche Rollen?"}
    v = discord.ui.View(timeout=None)
    if art == "menue":
        v.add_item(discord.ui.Select(custom_id="dca:rs", placeholder="Rollen wählen …", min_values=0, max_values=len(rl[:25]),
                                     options=[discord.SelectOption(label=r.name[:100], value=str(r.id)) for r in rl[:25]]))
    else:
        for r in rl[:25]:
            v.add_item(discord.ui.Button(custom_id=f"dca:rr:{r.id}", label=r.name[:80], style=discord.ButtonStyle.secondary))
    await ch.send(text or "Hol dir deine Rollen:", view=v)
    _dca_log(b, g, "rollen", f"Rollen-Knöpfe in #{ch.name}: {', '.join(r.name for r in rl)}", posten=False)
    return {"ok": True, "meldung": f"Rollen-{'Menü' if art == 'menue' else 'Knöpfe'} mit {len(rl)} Rollen in {g.name} › #{ch.name} gepostet."}


# ---------------- Moderation ----------------
def _dca_warns(gid, uid) -> list:
    return [w for w in (_kv_get("dca_warn", {}) or {}).get(f"{gid}:{uid}", []) if isinstance(w, dict)]


async def _dca_dm(user, text: str) -> None:
    try:
        await user.send(text[:1990])
    except Exception:  # noqa: BLE001
        pass


async def dca_mod(b: dict, g, aktion: str, nutzer: str, dauer: str = "", grund: str = "", von: str = "Jarvis") -> dict:
    """timeout, timeout_weg, warn, verwarnungen, verwarnungen_loeschen, kick, ban, unban"""
    discord = _dc_lib()
    c = _dca_cfg(b)["moderation"]
    a = _pc_norm(aktion).replace(" ", "_")
    a = {"stumm": "timeout", "mute": "timeout", "verwarnen": "warn", "verwarne": "warn", "verwarnung": "warn", "bann": "ban", "bannen": "ban",
         "kicken": "kick", "rauswerfen": "kick", "entbannen": "unban", "timeout_aufheben": "timeout_weg", "untimeout": "timeout_weg"}.get(a, a)
    grund = (grund or "").strip()[:400] or "kein Grund angegeben"
    if a == "unban":
        uid = _re.sub(r"\D", "", str(nutzer))
        if not uid:
            bans = [x async for x in g.bans(limit=1000)]
            hit = _pc_best(nutzer, [(x.user.name, x.user) for x in bans])
            if not hit:
                return {"fehler": f"„{nutzer}“ ist auf {g.name} nicht gebannt."}
            uid = str(hit.id)
        await g.unban(discord.Object(int(uid)), reason=f"{von}: {grund}")
        _dca_log(b, g, "moderation", f"Entbannt: <@{uid}> · {grund}", von)
        return {"ok": True, "meldung": f"Entbannt auf {g.name}."}
    mem = await _dc_member(g, nutzer)
    if not mem:
        return {"fehler": f"„{nutzer}“ finde ich auf {g.name} nicht."}
    if _dc_is_owner(mem.id) or mem.id == g.me.id or mem.id == g.owner_id:
        return {"fehler": f"{mem.display_name} kann ich nicht moderieren."}
    name = mem.display_name
    key = f"{g.id}:{mem.id}"
    if a in ("verwarnungen", "warns"):
        ws = _dca_warns(g.id, mem.id)
        return {"ok": True, "meldung": f"{name} hat {len(ws)} Verwarnung(en)" + (": " + "; ".join(f"{_dt.datetime.fromtimestamp(w['t'], _tz()).strftime('%d.%m.')} {w['grund']}" for w in ws[-5:]) if ws else "."), "anzahl": len(ws)}
    if a in ("verwarnungen_loeschen", "warns_loeschen"):
        allw = _kv_get("dca_warn", {}) or {}
        allw.pop(key, None)
        _kv_set("dca_warn", allw)
        _dca_log(b, g, "moderation", f"Verwarnungen von {mem.mention} gelöscht.", von)
        return {"ok": True, "meldung": f"Verwarnungen von {name} gelöscht."}
    if a == "timeout":
        sec = min(28 * 86400, _dca_sek(dauer, 600))
        await mem.timeout(_dt.timedelta(seconds=sec), reason=f"{von}: {grund}")
        txt = f"⏳ Timeout für {mem.mention}: {_dca_dauer_text(sec)} · Grund: {grund}"
        if c["dm"]:
            await _dca_dm(mem, f"Du bist auf **{g.name}** für {_dca_dauer_text(sec)} im Timeout. Grund: {grund}")
    elif a == "timeout_weg":
        await mem.timeout(None, reason=f"{von}: {grund}")
        txt = f"Timeout von {mem.mention} aufgehoben."
    elif a == "kick":
        if c["dm"]:
            await _dca_dm(mem, f"Du wurdest von **{g.name}** gekickt. Grund: {grund}")
        await mem.kick(reason=f"{von}: {grund}")
        txt = f"👢 {mem} gekickt · Grund: {grund}"
    elif a == "ban":
        if c["dm"]:
            await _dca_dm(mem, f"Du wurdest von **{g.name}** gebannt. Grund: {grund}")
        await g.ban(mem, reason=f"{von}: {grund}", delete_message_seconds=0)
        txt = f"🔨 {mem} gebannt · Grund: {grund}"
    elif a == "warn":
        allw = _kv_get("dca_warn", {}) or {}
        verfall = time.time() - c["verfall_tage"] * 86400
        ws = [w for w in allw.get(key, []) if w.get("t", 0) >= verfall]
        ws.append({"t": time.time(), "grund": grund, "von": von, "name": name})
        allw[key] = ws
        _kv_set("dca_warn", allw)
        txt = f"⚠️ Verwarnung {len(ws)} für {mem.mention} · Grund: {grund}"
        if c["dm"]:
            await _dca_dm(mem, f"⚠️ Verwarnung {len(ws)} auf **{g.name}**. Grund: {grund}")
        _dca_log(b, g, "moderation", txt, von)
        folge = ""
        for line in c["stufen"]:
            m = _re.match(r"^\s*(\d+)\s*[=:]\s*(timeout|kick|ban)\s*(\d+)?", line, _re.I)
            if m and int(m.group(1)) == len(ws):
                st = m.group(2).lower()
                r = await dca_mod(b, g, st, f"<@{mem.id}>", f"{m.group(3) or 60}m", f"{len(ws)} Verwarnungen", "Verwarn-Stufe")
                folge = " " + (r.get("meldung") or r.get("fehler") or "")
        return {"ok": True, "meldung": f"{name} verwarnt ({len(ws)}).{folge}", "anzahl": len(ws)}
    else:
        return {"fehler": f"Unbekannte Aktion „{aktion}“ (timeout, timeout_weg, warn, verwarnungen, kick, ban, unban)."}
    _dca_log(b, g, "moderation", txt, von)
    return {"ok": True, "meldung": _re.sub(r"<@!?\d+>", name, txt)}


async def dca_slowmode(b, g, kanal: str, sek: int) -> dict:
    ch = _dca_ch(g, kanal)
    if not ch:
        return {"fehler": f"Kanal „{kanal}“ gibt es auf {g.name} nicht."}
    await ch.edit(slowmode_delay=max(0, min(21600, int(sek))), reason="Jarvis Slowmode")
    _dca_log(b, g, "moderation", f"Slowmode in #{ch.name}: {int(sek)} s", "Jarvis")
    return {"ok": True, "meldung": f"Slowmode in #{ch.name}: {int(sek)} Sekunden." if sek else f"Slowmode in #{ch.name} aus."}


async def dca_aufraeumen(b, g, kanal: str, anzahl: int) -> dict:
    ch = _dca_ch(g, kanal)
    if not ch:
        return {"fehler": f"Kanal „{kanal}“ gibt es auf {g.name} nicht."}
    weg = await ch.purge(limit=max(1, min(500, int(anzahl))), reason="Jarvis aufräumen")
    _dca_log(b, g, "moderation", f"{len(weg)} Nachrichten in #{ch.name} gelöscht.", "Jarvis")
    return {"ok": True, "meldung": f"{len(weg)} Nachrichten in #{ch.name} gelöscht."}


# ---------------- AutoMod-Regeln ----------------
_DCA_INVITE_RE = r"(?:discord(?:app)?\.com/invite|discord\.gg)/[A-Za-z0-9-]+"


async def dca_automod_liste(g) -> list[dict]:
    out = []
    for r in await g.fetch_automod_rules():
        t = r.trigger
        out.append({"id": str(r.id), "name": r.name, "an": r.enabled, "art": str(r.trigger.type.name),
                    "woerter": list(getattr(t, "keyword_filter", None) or [])[:50], "aktionen": [a.type.name for a in r.actions],
                    "ausnahmen": len(r.exempt_role_ids) + len(r.exempt_channel_ids), "von_jarvis": r.name.startswith("Jarvis")})
    return out


async def dca_automod(b, g, w: dict) -> dict:
    """AutoMod-Regel anlegen (Wortliste, Spam, Erwähnungen, Einladungen, Schimpfwort-Listen) mit Ausnahmen."""
    discord = _dc_lib()
    art = str(w.get("art") or "woerter")
    T, A = discord.AutoModRuleTriggerType, discord.AutoModRuleActionType
    if art == "woerter":
        ws = [x for x in _dca_wert({"typ": "liste"}, w.get("woerter")) if x][:1000]
        if not ws:
            return {"fehler": "Welche Wörter soll AutoMod blocken?"}
        trig, name = discord.AutoModTrigger(type=T.keyword, keyword_filter=ws), "Jarvis: Wortliste"
    elif art == "spam":
        trig, name = discord.AutoModTrigger(type=T.spam), "Jarvis: Spam"
    elif art == "erwaehnungen":
        trig, name = discord.AutoModTrigger(type=T.mention_spam, mention_limit=max(2, min(50, int(w.get("grenze") or 5))), mention_raid_protection=True), "Jarvis: Erwähnungen"
    elif art == "einladungen":
        trig, name = discord.AutoModTrigger(type=T.keyword, regex_patterns=[_DCA_INVITE_RE]), "Jarvis: Einladungen fremder Server"
    elif art == "schimpfwoerter":
        trig, name = discord.AutoModTrigger(type=T.keyword_preset, presets=discord.AutoModPresets(profanity=True, sexual_content=True, slurs=True)), "Jarvis: Schimpfwörter"
    else:
        return {"fehler": f"Unbekannte Art „{art}“."}
    akt = str(w.get("aktion") or "blocken")
    c = _dca_cfg(b)
    melde = _dca_ch(g, w.get("meldekanal")) or _dca_ch(g, c["log"]["kanal"])
    actions = []
    if akt != "melden":
        actions.append(discord.AutoModRuleAction(type=A.block_message, custom_message="Diese Nachricht passt nicht zu den Server-Regeln."))
    if melde:
        actions.append(discord.AutoModRuleAction(type=A.send_alert_message, channel_id=melde.id))
    if akt == "timeout" and art in ("woerter", "einladungen", "erwaehnungen"):
        actions.append(discord.AutoModRuleAction(type=A.timeout, duration=_dt.timedelta(minutes=max(1, min(40320, int(w.get("timeout_min") or 10))))))
    if not actions:
        return {"fehler": "„Nur melden“ braucht einen Meldekanal (oder den Protokoll-Kanal)."}
    roles = [r for r in (_dca_rolle(g, x) for x in _dca_wert({"typ": "liste"}, w.get("ausnahme_rollen"))) if r]
    chans = [c_ for c_ in (_dca_ch(g, x) for x in _dca_wert({"typ": "liste"}, w.get("ausnahme_kanaele"))) if c_]
    try:
        r = await g.create_automod_rule(name=name, event_type=discord.AutoModRuleEventType.message_send, trigger=trig, actions=actions,
                                        enabled=True, exempt_roles=roles, exempt_channels=chans, reason="Jarvis")
    except discord.Forbidden:
        return {"fehler": "Dem Bot fehlt das Recht „Server verwalten“ (für AutoMod). Bot mit dem neuen Einladungs-Link neu einladen."}
    except discord.HTTPException as exc:
        return {"fehler": f"Discord lehnt ab: {str(exc.text or exc)[:200]} (Grenzen: je Server 1× Spam, 1× Erwähnungen, 1× Schimpfwort-Listen, 6× Wortliste)."}
    _dca_log(b, g, "automod", f"AutoMod-Regel „{r.name}“ angelegt.", "Jarvis", posten=False)
    return {"ok": True, "meldung": f"AutoMod-Regel „{r.name}“ auf {g.name} aktiv" + (f", Ausnahmen: {', '.join([x.name for x in roles] + ['#' + x.name for x in chans])}" if roles or chans else "") + ".", "id": str(r.id)}


async def dca_automod_loeschen(b, g, regel: str) -> dict:
    rules = await g.fetch_automod_rules()
    r = next((x for x in rules if str(x.id) == str(regel)), None) or _pc_best(regel, [(x.name, x) for x in rules])
    if not r:
        return {"fehler": f"Die AutoMod-Regel „{regel}“ gibt es auf {g.name} nicht."}
    await r.delete(reason="Jarvis")
    return {"ok": True, "meldung": f"AutoMod-Regel „{r.name}“ gelöscht."}


# ---------------- Server-Events ----------------
def _dca_zeit(s: str) -> _dt.datetime | None:
    """„2026-12-20T18:00“, „20.12.2026 18:00“, „20.12. 18 Uhr“, „morgen 18 Uhr“, „freitag 20:00“ → Zeit (lokal)."""
    t = str(s or "").strip().lower()
    if not t:
        return None
    now = _dca_now()
    try:
        d = _dt.datetime.fromisoformat(t[:10] + "T" + t[11:] if _re.match(r"^\d{4}-\d{2}-\d{2}[ t]\d", t) else t)
        return d if d.tzinfo else d.replace(tzinfo=_tz())
    except ValueError:
        pass
    hh = _re.search(r"(\d{1,2})(?:[:.](\d{2}))?\s*(?:uhr|h)?\s*$", t)
    h, mi = (int(hh.group(1)), int(hh.group(2) or 0)) if hh else (18, 0)
    day = None
    m = _re.search(r"(\d{1,2})\.(\d{1,2})\.(\d{2,4})?", t)
    if m:
        y = int(m.group(3)) if m.group(3) else now.year
        y = y + 2000 if y < 100 else y
        day = _dt.date(y, int(m.group(2)), int(m.group(1)))
        if not m.group(3) and day < now.date():
            day = day.replace(year=y + 1)
    elif "übermorgen" in t or "uebermorgen" in t:
        day = now.date() + _dt.timedelta(days=2)
    elif "morgen" in t:
        day = now.date() + _dt.timedelta(days=1)
    elif "heute" in t:
        day = now.date()
    else:
        wt = ["montag", "dienstag", "mittwoch", "donnerstag", "freitag", "samstag", "sonntag"]
        for i, n in enumerate(wt):
            if n in t:
                diff = (i - now.weekday()) % 7
                day = now.date() + _dt.timedelta(days=diff or (7 if (h, mi) <= (now.hour, now.minute) else 0))
                break
    if day is None:
        if not hh:
            return None
        day = now.date()
    return _dt.datetime(day.year, day.month, day.day, min(23, h), min(59, mi), tzinfo=_tz())


async def dca_event(b, g, w: dict) -> dict:
    discord = _dc_lib()
    start = _dca_zeit(w.get("start") or "")
    if not start:
        return {"fehler": "Wann soll das Event sein? (z. B. „20.12. 18:00“)"}
    if start <= _dca_now():
        return {"fehler": "Der Beginn liegt in der Vergangenheit."}
    ende = start + _dt.timedelta(minutes=int(w.get("dauer_min") or 120))
    vc = _dca_ch(g, w.get("kanal"), "sprache") if w.get("kanal") else None
    kw = {"name": str(w.get("titel") or "Event")[:100], "start_time": start, "description": str(w.get("beschreibung") or "")[:1000],
          "privacy_level": discord.PrivacyLevel.guild_only}
    if vc:
        kw.update(entity_type=discord.EntityType.voice, channel=vc)
    else:
        kw.update(entity_type=discord.EntityType.external, location=str(w.get("ort") or "Discord")[:100], end_time=ende)
    if w.get("bild"):
        try:
            async with httpx.AsyncClient(timeout=15.0, follow_redirects=True) as c:
                r = await c.get(str(w["bild"]))
                if r.status_code == 200 and len(r.content) < 8_000_000:
                    kw["image"] = r.content
        except Exception:  # noqa: BLE001
            pass
    try:
        ev = await g.create_scheduled_event(**kw, reason="Jarvis")
    except discord.Forbidden:
        return {"fehler": "Dem Bot fehlt das Recht „Events verwalten“. Bot mit dem neuen Einladungs-Link neu einladen."}
    wdh = {"woechentlich": "woechentlich", "jede woche": "woechentlich", "taeglich": "taeglich", "monatlich": "monatlich"}.get(_pc_norm(str(w.get("wiederholen") or "")), "")
    if wdh:
        lst = _kv_get("dca_event_wdh", []) or []
        lst.append({"bid": b["id"], "gid": str(g.id), "start": start.timestamp(), "wdh": wdh,
                    "w": {k: w.get(k) for k in ("titel", "dauer_min", "kanal", "ort", "beschreibung", "bild")}})
        _kv_set("dca_event_wdh", lst[-30:])
    return {"ok": True, "meldung": f"Event „{ev.name}“ am {start.strftime('%d.%m. %H:%M')} auf {g.name} angelegt" + (f" (🔊 {vc.name})" if vc else "")
            + (f", wiederholt sich {wdh.replace('oe', 'ö').replace('ae', 'ä')}." if wdh else "."), "url": ev.url}


async def dca_event_liste(b) -> list[dict]:
    cl = _dca_client(b)
    out = []
    for g in cl.guilds:
        for e in g.scheduled_events:
            out.append({"server": g.name, "gid": str(g.id), "id": str(e.id), "name": e.name, "start": e.start_time.timestamp(), "status": e.status.name,
                        "interessiert": e.user_count or 0, "kanal": getattr(e.channel, "name", "") or e.location or ""})
    return sorted(out, key=lambda x: x["start"])


# ---------------- Umfragen ----------------
async def dca_umfrage(b, g, kanal: str, frage: str, antworten: list, dauer_std: int = 24, mehrfach: bool = False, von: str = "Jarvis") -> dict:
    discord = _dc_lib()
    ch = _dca_ch(g, kanal)
    if not ch:
        return {"fehler": f"Kanal „{kanal}“ gibt es auf {g.name} nicht."}
    ans = [a for a in _dca_wert({"typ": "liste"}, antworten) if a][:10]
    if len(ans) == 1 and _re.search(r"[,/;|]", ans[0]):
        ans = [a.strip() for a in _re.split(r"\s*[,/;|]\s*", ans[0]) if a.strip()][:10]
    if len(ans) < 2 or not (frage or "").strip():
        return {"fehler": "Eine Umfrage braucht eine Frage und mindestens 2 Antworten."}
    std = max(1, min(768, int(dauer_std or 24)))
    p = discord.Poll(question=frage.strip()[:300], duration=_dt.timedelta(hours=std), multiple=bool(mehrfach))
    for a in ans:
        p.add_answer(text=a[:55])
    msg = await ch.send(poll=p)
    lst = _kv_get("dca_umfragen", []) or []
    lst.append({"bid": b["id"], "gid": str(g.id), "ch": str(ch.id), "msg": str(msg.id), "frage": frage.strip()[:300], "antworten": ans,
                "ende": time.time() + std * 3600, "gepostet": False, "von": von, "server": g.name, "kanal": ch.name})
    _kv_set("dca_umfragen", lst[-100:])
    return {"ok": True, "meldung": f"Umfrage in {g.name} › #{ch.name} gestartet ({std} Std.)."}


async def _dca_umfrage_ergebnis(b, u: dict, posten: bool = True) -> dict | None:
    cl = _dca_client(b)
    ch = cl.get_channel(int(u["ch"]))
    if not ch:
        return None
    msg = await ch.fetch_message(int(u["msg"]))
    p = msg.poll
    if not p:
        return None
    res = [{"text": a.text, "stimmen": a.vote_count} for a in p.answers]
    u["ergebnis"] = res
    u["gesamt"] = sum(x["stimmen"] for x in res)
    if posten:
        top = max((x["stimmen"] for x in res), default=0)
        lines = [f"{'🏆 ' if x['stimmen'] == top and top else ''}**{x['text']}**: {x['stimmen']} ({round(100 * x['stimmen'] / u['gesamt']) if u['gesamt'] else 0} %)" for x in res]
        await ch.send(f"📊 **Ergebnis:** {u['frage']}\n" + "\n".join(lines) + f"\n{u['gesamt']} Stimme(n)", reference=msg, mention_author=False)
    return u


# ---------------- Tickets ----------------
def _dca_tickets() -> list[dict]:
    return [t for t in (_kv_get("dca_tickets", []) or []) if isinstance(t, dict)]


def _dca_ticket_save(t: dict) -> None:
    lst = [x for x in _dca_tickets() if x.get("nr") != t.get("nr")]
    lst.append(t)
    lst.sort(key=lambda x: x.get("nr", 0))
    _kv_set("dca_tickets", lst[-500:])


def _dca_ticket_by_ch(cid) -> dict | None:
    return next((t for t in _dca_tickets() if str(t.get("ch")) == str(cid)), None)


async def dca_ticket_panel(b, g, kanal: str, text: str = "") -> dict:
    discord = _dc_lib()
    c = _dca_cfg(b)["tickets"]
    ch = _dca_ch(g, kanal)
    if not ch:
        return {"fehler": f"Kanal „{kanal}“ gibt es auf {g.name} nicht."}
    if not c["an"]:
        _dca_set(b["id"], "tickets", {"an": True})
    kats = c["kategorien"] or ["Frage"]
    v = discord.ui.View(timeout=None)
    v.add_item(discord.ui.Select(custom_id="dca:tk:auf", placeholder="🎫 Ticket öffnen: Art wählen …",
                                 options=[discord.SelectOption(label=k[:100], value=k[:100]) for k in kats[:25]]))
    em = discord.Embed(title="🎫 Support", description=text or DCA_AKT["ticket_knopf"]["felder"][1]["std"], color=0x57F287)
    await ch.send(embed=em, view=v)
    return {"ok": True, "meldung": f"Ticket-Knopf in {g.name} › #{ch.name} gepostet."}


async def _dca_ticket_kanal(b, g, name: str, member=None, kat: str = ""):
    discord = _dc_lib()
    c = _dca_cfg(b)["tickets"]
    cat = _dca_ch(g, c["kategorie"], "kategorie")
    if not cat:
        cat = next((x for x in g.categories if _pc_norm(x.name) == "tickets"), None) or await g.create_category("Tickets", reason="Jarvis Tickets")
    ow = {g.default_role: discord.PermissionOverwrite(view_channel=False),
          g.me: discord.PermissionOverwrite(view_channel=True, send_messages=True, read_message_history=True, manage_channels=True, attach_files=True, embed_links=True)}
    team = _dca_rolle(g, c["team"])
    if team:
        ow[team] = discord.PermissionOverwrite(view_channel=True, send_messages=True, read_message_history=True, attach_files=True)
    if member is not None:
        ow[member] = discord.PermissionOverwrite(view_channel=True, send_messages=True, read_message_history=True, attach_files=True)
    ch = await g.create_text_channel(_re.sub(r"[^a-z0-9-]", "", _pc_norm(name).replace(" ", "-"))[:90] or "ticket", category=cat, overwrites=ow,
                                     topic=f"Ticket · {kat}"[:1000], reason="Jarvis Ticket")
    return ch, team


async def _dca_ticket_open(b, inter, kat: str) -> None:
    discord = _dc_lib()
    g, m = inter.guild, inter.user
    offen = next((t for t in _dca_tickets() if t.get("gid") == str(g.id) and t.get("uid") == str(m.id) and t.get("offen")), None)
    if offen and g.get_channel(int(offen["ch"])):
        return await inter.response.send_message(f"Du hast schon ein offenes Ticket: <#{offen['ch']}>", ephemeral=True)
    await inter.response.defer(ephemeral=True)
    nr = max([t.get("nr", 0) for t in _dca_tickets()] + [0]) + 1
    ch, team = await _dca_ticket_kanal(b, g, f"ticket-{nr:04d}-{m.name}", m, kat)
    t = {"nr": nr, "bid": b["id"], "gid": str(g.id), "server": g.name, "ch": str(ch.id), "uid": str(m.id), "name": m.display_name, "kat": kat,
         "offen": True, "t": time.time(), "quelle": "discord"}
    _dca_ticket_save(t)
    v = discord.ui.View(timeout=None)
    v.add_item(discord.ui.Button(custom_id=f"dca:tk:zu:{nr}", label="Ticket schließen", emoji="🔒", style=discord.ButtonStyle.danger))
    await ch.send(f"{m.mention}{(' ' + team.mention) if team else ''}\n🎫 **Ticket #{nr} · {kat}**\nBeschreib bitte kurz dein Anliegen. Das Team meldet sich hier.",
                  view=v, allowed_mentions=discord.AllowedMentions(users=True, roles=True))
    _dca_log(b, g, "tickets", f"Ticket #{nr} ({kat}) von {m.mention} geöffnet: {ch.mention}", m.display_name, m.id)
    await inter.followup.send(f"✅ Dein Ticket: {ch.mention}", ephemeral=True)


async def dca_ticket_web(b, w: dict) -> dict | None:
    """Fehlermeldung von devsven.de → Ticket-Kanal (Antworten des Teams gehen zurück an devsven.de)."""
    discord = _dc_lib()
    c = _dca_cfg(b)["tickets"]
    if not c["an"] or not c["web"]:
        return None
    cl = _dca_client(b)
    if not cl.guilds:
        return None
    wid = str(w.get("web_id") or w.get("id") or "")
    if not wid or any(t.get("web_id") == wid for t in _dca_tickets()):
        return None
    g = cl.guilds[0]
    if c["web_kanal"]:
        g = next((x for x in cl.guilds if _dca_ch(x, c["web_kanal"])), g)
    nr = max([t.get("nr", 0) for t in _dca_tickets()] + [0]) + 1
    kat = str(w.get("kategorie") or "App-Fehler")[:60]
    ch, team = await _dca_ticket_kanal(b, g, f"web-{nr:04d}-{w.get('name') or 'meldung'}", None, kat)
    t = {"nr": nr, "bid": b["id"], "gid": str(g.id), "server": g.name, "ch": str(ch.id), "uid": "", "name": str(w.get("name") or "devsven.de")[:80],
         "kat": kat, "offen": True, "t": time.time(), "quelle": "devsven", "web_id": wid}
    _dca_ticket_save(t)
    anfrage = kat == "Kunden-Anfrage"   # Frage aus dem Kunden-Bereich von devsven.de (kein Fehler)
    spiel = kat == "Minecraft-Ticket"   # /ticket im Spiel (Plugin Devsven_System)
    art = "🎫 Minecraft-Ticket" if spiel else "🎫 Kunden-Anfrage" if anfrage else "🌐 Fehlermeldung"
    em = discord.Embed(title=f"{art} #{nr}: {str(w.get('betreff') or kat)[:200]}", description=str(w.get("text") or "")[:3900],
                       color=0x3FB6FF if anfrage or spiel else 0xFAA61A)
    for k, n in (("app", "App"), ("seite", "Seite"), ("version", "Version"), ("name", "Von")):
        if w.get(k):
            em.add_field(name=n, value=str(w[k])[:200])
    v = discord.ui.View(timeout=None)
    v.add_item(discord.ui.Button(custom_id=f"dca:tk:zu:{nr}", label="Ticket schließen", emoji="🔒", style=discord.ButtonStyle.danger))
    await ch.send(content=(team.mention if team else None), embed=em, view=v)
    ziel = "an den Spieler ins Spiel" if spiel else "an die Person auf devsven.de zurück"
    await ch.send(f"💬 Alles, was ihr hier schreibt, geht als Antwort {ziel} (`/antwort` geht auch ohne Message Content Intent).")
    hin = _dca_ch(g, c["web_kanal"])
    if hin:
        await hin.send(f"{art.split(' ', 1)[0]} {'Neues' if spiel else 'Neue'} {art.split(' ', 1)[1]} {'aus dem Spiel' if spiel else 'von devsven.de'}: {ch.mention}")
    _dca_log(b, g, "tickets", f"Web-Ticket #{nr} von devsven.de: {ch.mention}", t["name"])
    return t


async def dca_ticket_close(b, nr: int, wer=None, grund: str = "") -> dict:
    discord = _dc_lib()
    t = next((x for x in _dca_tickets() if x.get("nr") == int(nr)), None)
    if not t or not t.get("offen"):
        return {"fehler": f"Ticket #{nr} ist nicht offen."}
    cl = _dca_client(b)
    g = cl.get_guild(int(t["gid"]))
    ch = g.get_channel(int(t["ch"])) if g else None
    if wer is not None:
        c = _dca_cfg(b)["tickets"]
        team = _dca_rolle(g, c["team"]) if g else None
        if str(wer.id) != t.get("uid") and not _dc_is_owner(wer.id) and not (team and team in getattr(wer, "roles", [])) and _dc_stufe(b, wer, "verwalten") < 1:
            return {"fehler": "Schließen dürfen die Person selbst und das Team."}
    lines = []
    if ch:
        async for m in ch.history(limit=1000, oldest_first=True):
            ts = m.created_at.astimezone(_tz()).strftime("%d.%m.%Y %H:%M")
            body = m.content or ""
            if m.embeds:
                body += " ".join(f"[{e.title or ''}] {e.description or ''}" for e in m.embeds)
            if m.attachments:
                body += " " + " ".join(a.url for a in m.attachments)
            lines.append(f"[{ts}] {m.author.display_name}: {body}")
    txt = f"Ticket #{t['nr']} · {t.get('kat')} · {t.get('server')}\nGeöffnet von {t.get('name')} am {_dt.datetime.fromtimestamp(t['t'], _tz()).strftime('%d.%m.%Y %H:%M')}\n" \
          f"Geschlossen von {getattr(wer, 'display_name', 'Jarvis')} am {_dca_now().strftime('%d.%m.%Y %H:%M')}" + (f" · Grund: {grund}" if grund else "") + "\n\n" + "\n".join(lines)
    (DC_DIR / "tickets").mkdir(parents=True, exist_ok=True)
    f = DC_DIR / "tickets" / f"ticket-{t['nr']:04d}.txt"
    f.write_text(txt, encoding="utf-8")
    t.update(offen=False, zu=time.time(), zu_von=getattr(wer, "display_name", "Jarvis"), nachrichten=len(lines))
    _dca_ticket_save(t)
    c = _dca_cfg(b)["tickets"]
    lk = _dca_ch(g, c["log_kanal"]) if g else None
    if lk:
        await lk.send(f"🔒 Ticket #{t['nr']} ({t.get('kat')}) von {t.get('name')} geschlossen · {len(lines)} Nachrichten",
                      file=discord.File(_dca_io.BytesIO(txt.encode("utf-8")), filename=f.name))
    if t.get("uid") and g:
        u = g.get_member(int(t["uid"])) or await cl.fetch_user(int(t["uid"]))
        v = discord.ui.View(timeout=None)
        for n in range(1, 6):
            v.add_item(discord.ui.Button(custom_id=f"dca:tk:st:{t['nr']}:{n}", label="⭐" * n, style=discord.ButtonStyle.secondary))
        try:
            await u.send(f"🔒 Dein Ticket #{t['nr']} auf **{t.get('server')}** ist geschlossen. Hier der Verlauf. Wie zufrieden warst du?",
                         file=discord.File(_dca_io.BytesIO(txt.encode("utf-8")), filename=f.name), view=v)
        except Exception:  # noqa: BLE001
            pass
    if t.get("web_id"):
        _dca_web_antwort(t, "System", "Das Ticket wurde geschlossen.")
    if g:
        _dca_log(b, g, "tickets", f"Ticket #{t['nr']} geschlossen ({len(lines)} Nachrichten).", getattr(wer, "display_name", "Jarvis"))
    if ch:
        await ch.send("🔒 Ticket wird geschlossen. Der Kanal verschwindet in 10 Sekunden.")

        async def _weg():
            await asyncio.sleep(10)
            try:
                await ch.delete(reason=f"Ticket #{t['nr']} geschlossen")
            except Exception:  # noqa: BLE001
                pass
        _dca_task(_weg())
    return {"ok": True, "meldung": f"Ticket #{t['nr']} geschlossen, Transkript gesichert."}


async def _dca_ticket_rate(b, inter, nr: int, n: int) -> None:
    t = next((x for x in _dca_tickets() if x.get("nr") == nr), None)
    if not t or str(inter.user.id) != t.get("uid"):
        return await inter.response.send_message("Das ist nicht dein Ticket.", ephemeral=True)
    t["bewertung"] = max(1, min(5, n))
    _dca_ticket_save(t)
    await inter.response.edit_message(content=f"Danke für deine Bewertung: {'⭐' * t['bewertung']}", view=None)
    cl = _dca_client(b)
    g = cl.get_guild(int(t["gid"]))
    if g:
        _dca_log(b, g, "tickets", f"Ticket #{nr} bewertet: {'⭐' * t['bewertung']}", t.get("name"))


# ---------------- Zähler-Kanäle ----------------
async def _dca_zaehler(b, cl) -> None:
    discord = _dc_lib()
    c = _dca_cfg(b)["zaehler"]
    if not c["an"]:
        return
    st = _dca_state()
    z = st.setdefault("zaehler", {}).setdefault(b["id"], {})
    for g in cl.guilds:
        try:
            full = await cl.fetch_guild(g.id, with_counts=True)
        except Exception as exc:  # noqa: BLE001
            print(f"[Discord] Zähler {g.name}: {exc!r}", flush=True)
            continue
        werte = {"mitglieder": full.approximate_member_count or g.member_count or 0, "online": full.approximate_presence_count or 0}
        zg = z.setdefault(str(g.id), {})
        for k, n in werte.items():
            name = _dca_fmt(c[k], anzahl=n)[:95]
            ch = g.get_channel(int(zg[k])) if str(zg.get(k) or "").isdigit() else None
            try:
                if not ch:
                    ch = await g.create_voice_channel(name, position=0, reason="Jarvis Zähler",
                                                      overwrites={g.default_role: discord.PermissionOverwrite(connect=False, view_channel=True)})
                    zg[k] = str(ch.id)
                elif ch.name != name:
                    await ch.edit(name=name, reason="Jarvis Zähler")
            except Exception as exc:  # noqa: BLE001
                print(f"[Discord] Zähler-Kanal: {exc!r}", flush=True)
    _dca_state_set(zaehler=st["zaehler"])


# ---------------- Geplante Nachrichten ----------------
def _dca_cron_ok(expr: str, d: _dt.datetime) -> bool:
    f = str(expr or "").split()
    if len(f) != 5:
        return False

    def ok(feld: str, v: int, lo: int, hi: int) -> bool:
        for teil in feld.split(","):
            step = 1
            if "/" in teil:
                teil, s = teil.split("/", 1)
                step = int(s) if s.isdigit() and int(s) > 0 else 1
            if teil in ("*", ""):
                a, z = lo, hi
            elif "-" in teil:
                a, z = (int(x) for x in teil.split("-", 1))
            else:
                a = z = int(teil)
            if a <= v <= z and (v - a) % step == 0:
                return True
        return False
    try:
        return (ok(f[0], d.minute, 0, 59) and ok(f[1], d.hour, 0, 23) and ok(f[2], d.day, 1, 31) and ok(f[3], d.month, 1, 12)
                and ok(f[4].replace("7", "0"), (d.weekday() + 1) % 7, 0, 6))
    except ValueError:
        return False


def _dca_geplant_faellig(g: dict, now: _dt.datetime, zuletzt: float) -> bool:
    if not g.get("an", True):
        return False
    w = g.get("wiederholen") or "nie"
    if w == "cron":
        slot = now.replace(second=0, microsecond=0)
        return _dca_cron_ok(g.get("cron"), slot) and zuletzt < slot.timestamp()
    start = _dca_zeit(g.get("wann") or "")
    if not start or now < start:
        return False
    if w == "nie":
        return not zuletzt
    slot = now.replace(hour=start.hour, minute=start.minute, second=0, microsecond=0)
    if w == "woechentlich" and now.weekday() != start.weekday():
        return False
    if w == "monatlich" and now.day != start.day:
        return False
    return now >= slot and zuletzt < slot.timestamp() and (now - slot).total_seconds() < 6 * 3600


async def _dca_geplant(b, cl) -> None:
    c = _dca_cfg(b)["geplant"]
    if not c["an"] or not c["liste"]:
        return
    now = _dca_now()
    st = _dca_state()
    zl = st.setdefault("geplant", {})
    for e in c["liste"]:
        if not _dca_geplant_faellig(e, now, float(zl.get(e["id"]) or 0)):
            continue
        zl[e["id"]] = now.timestamp()
        _dca_state_set(geplant=zl)
        try:
            if e.get("art") == "musik":   # z. B. „Ab 20 Uhr Lo-Fi-Playlist“
                r = await dc_play(e["text"], b["id"], "", e["kanal"], e.get("von") or "Planer")
                _dca_log(b, cl.guilds[0] if cl.guilds else None, "moderation", f"Geplante Musik: {e['text'][:80]} → {e['kanal']} ({r.get('meldung') or r.get('fehler')})",
                         e.get("von") or "Planer", posten=False)
                continue
            if e.get("art") == "erinnerung" or str(e["kanal"]).startswith(("@", "<@", "dm:")) or _pc_norm(e["kanal"]) in ("mich", "mir"):
                ziel = str(e["kanal"]).removeprefix("dm:").strip()
                uid = None
                if _pc_norm(ziel) in ("mich", "mir", "") and _dc_owners():
                    uid = int(_dc_owners()[0]["id"])
                mem = None
                for g in cl.guilds:
                    mem = g.get_member(uid) if uid else await _dc_member(g, ziel)
                    if mem:
                        break
                if mem is None and uid:
                    mem = await cl.fetch_user(uid)
                if mem is None:
                    print(f"[Discord] Erinnerung {e['id']}: {ziel} nicht gefunden", flush=True)
                    continue
                await mem.send(f"⏰ Erinnerung: {e['text']}")
                _dca_log(b, getattr(mem, "guild", None), "moderation", f"Erinnerung an {mem.display_name} gesendet.", e.get("von") or "Planer", posten=False)
                continue
        except Exception as exc:  # noqa: BLE001
            print(f"[Discord] Geplant {e['id']}: {exc!r}", flush=True)
            continue
        ch = next((x for x in (_dca_ch(g, e["kanal"]) for g in cl.guilds) if x), None)
        if not ch:
            print(f"[Discord] Geplant {e['id']}: Kanal {e['kanal']} fehlt", flush=True)
            continue
        try:
            await _dca_post(ch, e["text"], e.get("titel"), e.get("bild"))
            _dca_log(b, ch.guild, "moderation", f"Geplante Nachricht in #{ch.name} gesendet.", e.get("von") or "Planer", posten=False)
        except Exception as exc:  # noqa: BLE001
            print(f"[Discord] Geplant senden: {exc!r}", flush=True)


async def _dca_post(ch, text: str, titel: str = "", bild: str = "", url: str = "", farbe: int = 0x3FB6FF, veroeffentlichen: bool = False):
    discord = _dc_lib()
    if titel or bild:
        em = discord.Embed(title=(titel or "")[:250] or None, description=(text or "")[:3900], url=url or None, color=farbe)
        if bild:
            em.set_image(url=bild)
        msg = await ch.send(embed=em)
    else:
        msg = None
        for part in _dc_split(text):
            msg = await ch.send(part)
    if veroeffentlichen and msg is not None and getattr(ch, "is_news", lambda: False)():
        try:
            await msg.publish()
        except Exception:  # noqa: BLE001
            pass
    return msg


def dca_geplant_neu(b: dict, w: dict, von: str = "Jarvis") -> dict:
    if not str(w.get("text") or "").strip() or not str(w.get("kanal") or "").strip():
        return {"fehler": "Kanal und Text fehlen."}
    wann = _dca_zeit(w.get("wann") or "")
    wied = str(w.get("wiederholen") or "nie")
    if wied == "cron" and len(str(w.get("cron") or "").split()) != 5:
        return {"fehler": "Cron braucht 5 Teile: Minute Stunde Tag Monat Wochentag (z. B. 0 20 * * 5)."}
    if not wann and wied != "cron":
        return {"fehler": "Wann? z. B. „20.12. 18:00“ oder „freitag 20 Uhr“."}
    bl = _dc_bots()
    bb = next(x for x in bl if x["id"] == b["id"])
    cfg = _dca_cfg(bb)
    e = _dca_geplant_clean({"id": "p" + _secrets.token_hex(3), "an": True, "kanal": w.get("kanal"), "text": w.get("text"), "titel": w.get("titel"),
                            "bild": w.get("bild"), "wann": wann.strftime("%Y-%m-%dT%H:%M") if wann else "", "wiederholen": wied, "cron": w.get("cron"), "von": von})
    cfg["geplant"]["liste"].append(e)
    cfg["geplant"]["an"] = True
    bb["auto"], bb["geaendert"] = cfg, time.time()
    _dc_save_bots(bl)
    wt = {"nie": "einmalig", "taeglich": "täglich", "woechentlich": "wöchentlich", "monatlich": "monatlich", "cron": f"nach Cron {e['cron']}"}[wied]
    return {"ok": True, "id": e["id"], "meldung": f"Geplant ({wt}) in #{str(e['kanal']).lstrip('#')}" + (f" ab {wann.strftime('%d.%m. %H:%M')}" if wann else "") + "."}


def dca_geplant_loeschen(b: dict, gid: str) -> dict:
    bl = _dc_bots()
    bb = next(x for x in bl if x["id"] == b["id"])
    cfg = _dca_cfg(bb)
    vor = len(cfg["geplant"]["liste"])
    cfg["geplant"]["liste"] = [x for x in cfg["geplant"]["liste"] if x["id"] != gid and _pc_norm(x["text"])[:40] != _pc_norm(gid)[:40]]
    if len(cfg["geplant"]["liste"]) == vor:
        return {"fehler": "Diese geplante Nachricht gibt es nicht."}
    bb["auto"], bb["geaendert"] = cfg, time.time()
    _dc_save_bots(bl)
    return {"ok": True, "meldung": "Geplante Nachricht gelöscht."}


# ---------------- Event-Erinnerungen, Umfrage-Ergebnisse ----------------
async def _dca_event_erinnern(b, cl) -> None:
    c = _dca_cfg(b)["events"]
    if not c["an"]:
        return
    st = _dca_state()
    done = st.setdefault("event_erinnert", {})
    now = _dt.datetime.now(_dt.timezone.utc)
    for g in cl.guilds:
        for e in g.scheduled_events:
            if str(e.id) in done or e.status.name != "scheduled":
                continue
            rest = (e.start_time - now).total_seconds()
            if not 0 < rest <= c["vorher_min"] * 60:
                continue
            done[str(e.id)] = time.time()
            _dca_state_set(event_erinnert=dict(list(done.items())[-300:]))
            n = 0
            async for u in e.users(limit=500):
                _dca_aktiv(u.id, "events")
                try:
                    await u.send(f"⏰ Gleich geht's los: **{e.name}** auf {g.name} um {e.start_time.astimezone(_tz()).strftime('%H:%M')} Uhr. {e.url}")
                    n += 1
                except Exception:  # noqa: BLE001
                    pass
            ch = _dca_ch(g, c["kanal"])
            if ch:
                await ch.send(f"⏰ In {int(rest // 60)} Minuten: **{e.name}** {e.url}")
            _dca_log(b, g, "moderation", f"Erinnerung an Event „{e.name}“ an {n} Interessierte geschickt.", posten=False)


async def _dca_umfragen_check(b) -> None:
    lst = _kv_get("dca_umfragen", []) or []
    ch = False
    for u in lst:
        if u.get("bid") != b["id"] or u.get("gepostet") or time.time() < u.get("ende", 0) + 30:
            continue
        u["gepostet"] = True
        ch = True
        try:
            await _dca_umfrage_ergebnis(b, u, _dca_cfg(b)["umfragen"]["ergebnis"])
        except Exception as exc:  # noqa: BLE001
            print(f"[Discord] Umfrage-Ergebnis: {exc!r}", flush=True)
    if ch:
        _kv_set("dca_umfragen", lst)


# ---------------- Frage des Tages ----------------
async def _dca_tagesfrage(b, cl, jetzt: bool = False) -> dict:
    c = _dca_cfg(b)["tagesfrage"]
    if not c["an"] and not jetzt:
        return {}
    now = _dca_now()
    st = _dca_state()
    tf = st.setdefault("tagesfrage", {})
    heute = now.strftime("%Y-%m-%d")
    hh, mm = (int(x) for x in c["uhrzeit"].split(":"))
    if not jetzt and (tf.get(b["id"]) == heute or (now.hour, now.minute) < (hh, mm)):
        return {}
    tf[b["id"]] = heute
    _dca_state_set(tagesfrage=tf)
    art = c["art"] if c["art"] != "beides" else ("frage" if now.toordinal() % 2 else "fakt")
    alt = (st.get("tagesfrage_alt") or [])[-30:]
    prompt = ("Schreib eine kurze, lockere Frage des Tages für eine deutschsprachige Discord-Community (Technik, Apps, Gaming, Alltag), die zum Antworten einlädt."
              if art == "frage" else "Schreib einen überraschenden, wahren, kurzen Fakt des Tages (1–2 Sätze) für eine deutschsprachige Discord-Community.")
    if c["thema"]:
        prompt += f" Thema: {c['thema']}."
    if alt:
        prompt += " Nicht wiederholen: " + " | ".join(alt[-15:])
    try:
        a = await ai_chat([{"role": "system", "content": "Antworte nur mit dem Text, ohne Einleitung."}, {"role": "user", "content": prompt}], 200, 0.9)
        text = ((a or {}).get("text") or "").strip().strip('"')
    except Exception as exc:  # noqa: BLE001
        return {"fehler": str(exc)[:200]}
    if not text:
        return {"fehler": "Die KI hat nichts geliefert."}
    _dca_state_set(tagesfrage_alt=(alt + [text[:200]])[-30:])
    ch = next((x for x in (_dca_ch(g, c["kanal"]) for g in cl.guilds) if x), None)
    if not ch:
        return {"fehler": "Kein Kanal für die Frage des Tages eingestellt."}
    await _dca_post(ch, text, "💡 Frage des Tages" if art == "frage" else "🧠 Fakt des Tages", farbe=0xFFD166)
    return {"ok": True, "meldung": f"In #{ch.name} gepostet: {text}"}


# ---------------- Ankündigungen: GitHub-Releases, Blog/Feed, App-Überwachung ----------------
async def _dca_releases(b, cl) -> None:
    c = _dca_cfg(b)["ankuendigungen"]
    if not c["releases"] or not c["repos"]:
        return
    st = _dca_state()
    rel = st.setdefault("releases", {})
    h = {"Accept": "application/vnd.github+json", "User-Agent": "Jarvis"}
    tok = _secrets_load().get("github_token")
    if tok:
        h["Authorization"] = f"Bearer {tok}"
    async with httpx.AsyncClient(timeout=20.0) as hc:
        for repo in c["repos"][:20]:
            if not _re.match(r"^[\w.-]+/[\w.-]+$", repo):
                continue
            try:
                r = await hc.get(f"https://api.github.com/repos/{repo}/releases?per_page=3", headers=h)
                if r.status_code != 200:
                    continue
                its = [x for x in r.json() if not x.get("draft")]
            except Exception:  # noqa: BLE001
                continue
            if not its:
                continue
            top = its[0]
            k = f"{b['id']}:{repo}"
            if k not in rel:  # zum ersten Mal: merken, nicht posten
                rel[k] = top["tag_name"]
                continue
            if rel[k] == top["tag_name"]:
                continue
            rel[k] = top["tag_name"]
            body = _re.sub(r"\n{3,}", "\n\n", str(top.get("body") or ""))[:1500]
            for g in cl.guilds:
                ch = _dca_ch(g, c["releases_kanal"])
                if ch:
                    await _dca_post(ch, body or "Neue Version ist da.", f"🚀 {repo.split('/')[-1]} {top['tag_name']}" + (f" – {top['name']}" if top.get("name") and top["name"] != top["tag_name"] else ""),
                                    url=top.get("html_url") or "", farbe=0x57F287, veroeffentlichen=c["veroeffentlichen"])
                    _dca_log(b, g, "moderation", f"Release {repo} {top['tag_name']} angekündigt.", posten=False)
    _dca_state_set(releases=rel)


def _dca_rss_parse(xml: str) -> list[dict]:
    import xml.etree.ElementTree as _ET  # noqa: PLC0415
    out = []
    try:
        root = _ET.fromstring(xml)
    except _ET.ParseError:
        return out
    for it in root.iter():
        tag = it.tag.split("}")[-1]
        if tag not in ("item", "entry"):
            continue
        d = {c.tag.split("}")[-1]: c for c in it}
        link = d.get("link")
        url = (link.get("href") if link is not None and link.get("href") else (link.text if link is not None else "")) or ""
        gid = (d.get("guid").text if d.get("guid") is not None else "") or (d.get("id").text if d.get("id") is not None else "") or url
        desc = d.get("description") if d.get("description") is not None else d.get("summary")
        bild = ""
        for c in it:
            if c.tag.split("}")[-1] in ("enclosure", "content", "thumbnail") and (c.get("url") or "").strip():
                bild = c.get("url")
                break
        out.append({"id": gid, "titel": (d.get("title").text if d.get("title") is not None else "") or "", "url": url,
                    "text": _re.sub(r"<[^>]+>", "", (desc.text if desc is not None else "") or "")[:600], "bild": bild, "art": "blog"})
    return out[:20]


async def _dca_neuigkeiten(b, cl, items: list[dict]) -> None:
    """Blog-Beiträge (devsven.de oder Feed) posten, jeden nur einmal."""
    c = _dca_cfg(b)["ankuendigungen"]
    if not c["blog"] or not items:
        return
    st = _dca_state()
    seen = st.setdefault("blog", {}).setdefault(b["id"], None)
    ids = [str(x.get("id") or x.get("url")) for x in items if x.get("id") or x.get("url")]
    if seen is None:  # zum ersten Mal: nur merken
        st["blog"][b["id"]] = ids[-300:]
        _dca_state_set(blog=st["blog"])
        return
    for it in items:
        iid = str(it.get("id") or it.get("url") or "")
        if not iid or iid in seen:
            continue
        seen.append(iid)
        en = str(it.get("sprache") or "de").lower().startswith("en")
        for g in cl.guilds:
            ch = _dca_ch(g, c["blog_kanal_en"] if en and c["blog_kanal_en"] else c["blog_kanal"])
            if ch:
                await _dca_post(ch, (str(it.get("text") or "")[:600] + (f"\n\n➡️ {it['url']}" if it.get("url") else "")).strip(),
                                ("📝 " if (it.get("art") or "blog") == "blog" else "🖼️ ") + str(it.get("titel") or "Neu auf devsven.de")[:240],
                                str(it.get("bild") or ""), str(it.get("url") or ""), 0xF0B232, c["veroeffentlichen"])
    st["blog"][b["id"]] = seen[-300:]
    _dca_state_set(blog=st["blog"])


async def _dca_feed(b, cl) -> None:
    c = _dca_cfg(b)["ankuendigungen"]
    if not c["blog"] or not c["rss"].startswith("http"):
        return
    try:
        async with httpx.AsyncClient(timeout=20.0, follow_redirects=True) as hc:
            r = await hc.get(c["rss"], headers={"User-Agent": "Jarvis"})
        items = _dca_rss_parse(r.text) if r.status_code == 200 else []
    except Exception:  # noqa: BLE001
        return
    await _dca_neuigkeiten(b, cl, list(reversed(items)))


_dca_alarm_an: dict = {}


async def _dca_app_alarm(text: str, down: bool) -> None:
    for b in _dc_bots():
        c = _dca_cfg(b)["ankuendigungen"]
        if not c["apps"] or _dc_status(b["id"]) != "online":
            continue
        cl = (_dc_run.get(b["id"]) or {}).get("client")
        for g in cl.guilds:
            ch = _dca_ch(g, c["apps_kanal"])
            if ch:
                try:
                    await ch.send(("🔴 **Störung:** " if down else "🟢 **Wieder da:** ") + text[:1800])
                except Exception as exc:  # noqa: BLE001
                    print(f"[Discord] App-Alarm: {exc!r}", flush=True)


_dca_prev_alarm_raise = alarm_raise
_dca_prev_alarm_clear = alarm_clear


def alarm_raise(key: str, level: str, source: str, text: str) -> None:  # noqa: F811 - App-Überwachung → Discord-Mod-Kanal
    _dca_prev_alarm_raise(key, level, source, text)
    if level == "rot" and key.startswith(("site:", "sys:")) and key not in _dca_alarm_an:
        _dca_alarm_an[key] = text
        _dca_task(_dca_app_alarm(text, True))


def alarm_clear(key: str) -> None:  # noqa: F811
    _dca_prev_alarm_clear(key)
    if key in _dca_alarm_an:
        text = _re.sub(r"\s*\(.*\)\s*$", "", _dca_alarm_an.pop(key)).replace("ist nicht erreichbar", "ist wieder erreichbar").replace(" gestört", " funktioniert wieder")
        _dca_task(_dca_app_alarm(text, False))


# ---------------- Rollen-Sync devsven → Discord (geben UND wieder nehmen), Erfolge ----------------
def _dca_zuordnung(b: dict) -> list[dict]:
    """Alle Paare devsven-Gruppe ↔ Discord-Rolle eines Bots: aus „Rollen-Sync → Zuordnung“ und aus den Rechte-Gruppen."""
    out = []
    for line in _dca_cfg(b)["rollen_sync"]["zuordnung"]:
        m = _re.match(r"^\s*(.+?)\s*(?:=|->|→|↔)\s*(.+?)\s*$", line)
        if m:
            out.append({"dsv": [m.group(1)], "rolle": m.group(2).lstrip("@"), "admin": False})
    for gr in _dc_gruppen(b):
        if gr["rolle_geben"] and gr["devsven_gruppen"]:
            out.append({"dsv": [str(x) for x in gr["devsven_gruppen"]], "rolle": gr["rolle_geben"], "admin": gr["rechte"].get("verwalten", 0) >= 2})
    return out


def _dca_in_gruppe(ln: dict, dsv: list) -> bool:
    dg = {str(x) for x in dsv} | {_pc_norm(str(x)) for x in dsv}
    return bool({str(ln.get("gruppe_id") or ""), _pc_norm(str(ln.get("gruppe") or ""))} & dg)


_dca_sync_t: dict = {}


async def dca_rollen_sync_jetzt(b: dict, von: str = "Rollen-Sync") -> dict:
    """devsven-Gruppen → Discord-Rollen für alle verknüpften Konten: fehlende Rolle geben, Rolle nehmen, wenn nicht (mehr) in der Gruppe.
    Nur verknüpfte Konten und nur Rollen aus der Zuordnung werden angefasst."""
    cl = _dca_client(b)
    links = _dc_links()
    paare = _dca_zuordnung(b)
    if not paare:
        return {"fehler": f"Für {b.get('name')} ist keine Zuordnung eingestellt. Sag z. B. „Discord Rollen-Sync Zuordnung Kunden = Kunde“ oder trag sie unter Automatik → Rollen-Sync ein."}
    if not links:
        return {"fehler": "Noch niemand hat sein devsven-Konto mit Discord verknüpft (devsven.de → Discord-Bots → Mein Discord-Konto verknüpfen)."}
    plus = minus = 0
    fehlt, fehler = set(), []
    _dca_sync_t[b["id"]] = time.time()
    for gu in cl.guilds:
        for p in paare:
            role = _dca_rolle(gu, p["rolle"])
            if not role:
                fehlt.add(p["rolle"])
                continue
            for did, ln in links.items():
                mem = gu.get_member(int(did)) if str(did).isdigit() else None
                if mem is None:
                    continue
                soll = _dca_in_gruppe(ln, p["dsv"])
                try:
                    if soll and role not in mem.roles:
                        await mem.add_roles(role, reason=f"{von}: devsven-Gruppe {ln.get('gruppe') or ln.get('gruppe_id')}")
                        plus += 1
                        _dca_log(b, gu, "rollen", f"{mem.display_name} bekommt {role.name} (devsven-Gruppe {ln.get('gruppe') or ln.get('gruppe_id')}).", von, posten=False)
                    elif not soll and role in mem.roles and not any(_dca_in_gruppe(ln, q["dsv"]) for q in paare if _dca_rolle(gu, q["rolle"]) == role):
                        await mem.remove_roles(role, reason=f"{von}: nicht (mehr) in der devsven-Gruppe")
                        minus += 1
                        _dca_log(b, gu, "rollen", f"{mem.display_name} verliert {role.name} (nicht mehr in der devsven-Gruppe).", von, posten=False)
                except Exception as exc:  # noqa: BLE001
                    fehler.append(f"{mem.display_name}/{role.name}: {str(exc)[:80]}")
    txt = f"Rollen-Sync {b.get('name')}: {plus} Rolle(n) gegeben, {minus} genommen ({len(links)} verknüpfte Konten, {len(paare)} Zuordnung(en))."
    if fehlt:
        txt += f" Rolle nicht gefunden: {', '.join(sorted(fehlt))}."
    if fehler:
        txt += f" {len(fehler)} ging nicht (Bot-Rolle muss in Discord über diesen Rollen stehen): {fehler[0]}"
    return {"ok": True, "meldung": txt, "gegeben": plus, "genommen": minus}


async def _dca_rollen_sync() -> None:
    """Automatisch (nach jedem devsven-Abgleich, höchstens alle X Minuten je Bot)."""
    for b in _dc_bots():
        c = _dca_cfg(b)["rollen_sync"]
        if not c["an"] or _dc_status(b["id"]) != "online" or time.time() - _dca_sync_t.get(b["id"], 0) < c["alle_min"] * 60:
            continue
        try:
            await dca_rollen_sync_jetzt(b)
        except Exception as exc:  # noqa: BLE001
            _dca_sync_t[b["id"]] = time.time()
            print(f"[Discord] Rollen-Sync {b.get('name')}: {exc!r}", flush=True)


async def _dca_erfolge(items: list[dict]) -> None:
    for e in items or []:
        if not isinstance(e, dict) or not str(e.get("discord_id") or "").isdigit():
            continue
        for b in _dc_bots():
            c = _dca_cfg(b)["erfolge"]
            if not c["an"] or _dc_status(b["id"]) != "online":
                continue
            cl = (_dc_run.get(b["id"]) or {}).get("client")
            for g in cl.guilds:
                ch = _dca_ch(g, c["kanal"])
                if ch and g.get_member(int(e["discord_id"])):
                    await ch.send(f"🏆 <@{e['discord_id']}> hat den Erfolg **{str(e.get('titel') or 'Erfolg')[:100]}** freigeschaltet!"
                                  + (f"\n{str(e.get('text'))[:300]}" if e.get("text") else ""))


# ---------------- Abgleich mit devsven.de (Ergänzung zu dc_dsv_sync) ----------------
def _dca_sync_raus() -> dict:
    """Was zusätzlich an devsven.de geht: neue Ereignisse, Formulare (selten), Tickets, Aktivität, Gruppen-Wünsche, Antworten."""
    out = {}
    last = float(_dc_sync.get("dca_t") or 0)
    ev = [e for e in (_kv_get("dca_log", []) or []) if e.get("t", 0) > last][-300:]
    out["ereignisse"] = ev
    out["_dca_t"] = max([last] + [e["t"] for e in ev])
    if time.time() - float(_dc_sync.get("dca_form_t") or 0) > 600:
        out["auto_form"] = DCA_FORM
        out["auto_aktionen"] = DCA_AKTIONEN
        out["log_arten"] = DCA_LOG_ARTEN
    if time.time() - float(_dc_sync.get("dca_info_t") or 0) > 60:
        out["tickets"] = [{k: t.get(k) for k in ("nr", "server", "name", "kat", "offen", "t", "zu", "bewertung", "quelle", "web_id")} for t in _dca_tickets()[-60:]]
        out["umfragen"] = [{k: u.get(k) for k in ("server", "kanal", "frage", "ende", "ergebnis", "gesamt")} for u in (_kv_get("dca_umfragen", []) or [])[-20:]]
        xs = _kv_get("dca_xp", {}) or {}
        out["rangliste"] = sorted([{"bid": k.split(":")[0], "gid": k.split(":")[1], "uid": k.split(":")[2], "name": v.get("name"), "xp": v.get("xp", 0),
                                    "level": _dca_lvl(v.get("xp", 0))} for k, v in xs.items() if k.count(":") == 2], key=lambda x: -x["xp"])[:50]
        allw = _kv_get("dca_warn", {}) or {}
        out["verwarnungen"] = [{"key": k, "name": (w[-1] or {}).get("name", ""), "anzahl": len(w), "letzte": (w[-1] or {}).get("grund", ""), "t": (w[-1] or {}).get("t", 0)}
                               for k, w in allw.items() if w][-100:]
        links = _dc_links()
        akt = _kv_get("dca_aktiv", {}) or {}
        out["aktivitaet"] = [dict(akt[d], discord_id=d, benutzer=links[d].get("benutzer")) for d in links if d in akt]
    out["ticket_antworten"] = (_kv_get("dca_ticket_antworten", []) or [])[-100:]
    out["gruppen_wunsch"] = (_kv_get("dca_gruppen_wunsch", []) or [])[-50:]
    return out


async def _dca_sync_rein(j: dict, raus: dict) -> None:
    """Antwort von devsven.de verarbeiten (nach erfolgreichem Abgleich)."""
    _dc_sync["dca_t"] = raus.get("_dca_t", _dc_sync.get("dca_t") or 0)
    if "auto_form" in raus:
        _dc_sync["dca_form_t"] = time.time()
    if "tickets" in raus:
        _dc_sync["dca_info_t"] = time.time()
    if raus.get("ticket_antworten"):
        n = len(raus["ticket_antworten"])
        _kv_set("dca_ticket_antworten", (_kv_get("dca_ticket_antworten", []) or [])[n:])
    if raus.get("gruppen_wunsch"):
        n = len(raus["gruppen_wunsch"])
        _kv_set("dca_gruppen_wunsch", (_kv_get("dca_gruppen_wunsch", []) or [])[n:])
    for b in _dc_bots():
        if _dc_status(b["id"]) != "online":
            continue
        cl = (_dc_run.get(b["id"]) or {}).get("client")
        try:
            await _dca_neuigkeiten(b, cl, [x for x in (j.get("neuigkeiten") or []) if isinstance(x, dict)])
        except Exception as exc:  # noqa: BLE001
            print(f"[Discord] Neuigkeiten: {exc!r}", flush=True)
    for w in j.get("tickets_neu") or []:
        if not isinstance(w, dict):
            continue
        for b in _dc_bots():
            if _dc_status(b["id"]) == "online" and _dca_cfg(b)["tickets"]["an"] and _dca_cfg(b)["tickets"]["web"]:
                try:
                    if await dca_ticket_web(b, w):
                        break
                except Exception as exc:  # noqa: BLE001
                    print(f"[Discord] Web-Ticket: {exc!r}", flush=True)
    try:
        await _dca_erfolge(j.get("erfolge_neu") or [])
        await _dca_rollen_sync()
    except Exception as exc:  # noqa: BLE001
        print(f"[Discord] Sync Automatik: {exc!r}", flush=True)


# ---------------- Hinweise mit „Beheben“ ----------------
def _dca_hinweise(b: dict) -> list[dict]:
    """Was fehlt für die eingeschalteten Funktionen (Intents, Discord-Rechte) – jeweils mit Aktion zum Beheben."""
    out = []
    c = _dca_cfg(b)
    an = [f for f in DCA_FORM if any(c[f["id"]].get(k) for k in ("an", "blog", "releases", "apps"))]
    portal = f"{DC_PORTAL}/{b.get('app_id')}/bot" if b.get("app_id") else DC_PORTAL
    r = _dc_run.get(b["id"]) or {}
    if not b.get("mitglieder_intent") or r.get("ohne_mitglieder"):
        brauch = [f["name"] for f in an if "mitglieder" in f["braucht"]]
        if brauch:
            out.append({"art": "intent", "text": f"„Server Members Intent“ ist aus. Ohne ihn gehen nicht: {', '.join(brauch)}.",
                        "knoepfe": [{"name": "Im Developer Portal einschalten", "link": portal}, {"name": "Danach neu prüfen", "aktion": "pruefen"}]})
    if not b.get("nachrichten_intent"):
        brauch = [f["name"] for f in an if "nachrichten" in f["braucht"]]
        if c["tickets"]["an"] and c["tickets"]["web"]:
            brauch.append("Web-Ticket-Antworten ohne /antwort")
        if brauch:
            out.append({"art": "intent", "text": f"„Message Content Intent“ ist aus. Eingeschränkt: {', '.join(brauch)}.",
                        "knoepfe": [{"name": "Im Developer Portal einschalten", "link": portal}, {"name": "Danach neu prüfen", "aktion": "pruefen"}]})
    cl = r.get("client")
    if cl and r.get("status") == "online":
        for g in cl.guilds:
            me = g.me
            if me is None:
                continue
            p = me.guild_permissions
            if p.administrator:
                continue
            fehlt = sorted({DCA_RECHT_NAMEN.get(x, x) for f in an for x in f.get("rechte", []) if not getattr(p, x, True)})
            if fehlt:
                out.append({"art": "rechte", "text": f"Auf {g.name} fehlen dem Bot Rechte: {', '.join(fehlt)}.",
                            "knoepfe": [{"name": "Bot neu einladen (Rechte ergänzen)", "link": _dc_invite(b.get("app_id", ""))}]})
    return out


# ---------------- Slash-Befehle der Automatik ----------------
def _dca_commands(cl, bid: str, discord, app_commands) -> None:
    tree = cl.tree

    def bot_():
        return _dc_bot(bid) or {}

    async def _mod(inter, aktion, nutzer, dauer="", grund="", stufe=1):
        b = bot_()
        if not inter.guild or _dc_stufe(b, inter.user, "verwalten") < stufe:
            return await inter.response.send_message("Das darf deine Gruppe nicht (Recht „Discord verwalten“).", ephemeral=True)
        if not _dca_cfg(b)["moderation"]["an"]:
            return await inter.response.send_message("Moderations-Befehle sind bei diesem Bot aus.", ephemeral=True)
        await inter.response.defer(ephemeral=True)
        try:
            r = await dca_mod(b, inter.guild, aktion, str(getattr(nutzer, "id", nutzer)), dauer, grund, inter.user.display_name)
        except discord.Forbidden:
            r = {"fehler": "Dafür fehlen dem Bot Rechte (oder die Person steht über der Bot-Rolle)."}
        await inter.followup.send(r.get("meldung") or r.get("fehler"), ephemeral=True)

    @tree.command(name="timeout", description="Mitglied in den Timeout schicken")
    @app_commands.describe(dauer="z. B. 10m, 2h, 1d", grund="Grund")
    async def timeout(inter, nutzer: discord.Member, dauer: str = "10m", grund: str = ""):
        await _mod(inter, "timeout", nutzer, dauer, grund)

    @tree.command(name="warn", description="Mitglied verwarnen (Stufen: z. B. 3 = Timeout, 5 = Kick)")
    async def warn(inter, nutzer: discord.Member, grund: str):
        await _mod(inter, "warn", nutzer, "", grund)

    @tree.command(name="verwarnungen", description="Verwarnungen eines Mitglieds")
    async def verwarnungen(inter, nutzer: discord.Member):
        await _mod(inter, "verwarnungen", nutzer)

    @tree.command(name="kick", description="Mitglied vom Server werfen")
    async def kick(inter, nutzer: discord.Member, grund: str = ""):
        await _mod(inter, "kick", nutzer, "", grund, 2)

    @tree.command(name="ban", description="Mitglied bannen")
    async def ban(inter, nutzer: discord.Member, grund: str = ""):
        await _mod(inter, "ban", nutzer, "", grund, 2)

    @tree.command(name="umfrage", description="Umfrage starten (Antworten mit Komma trennen)")
    @app_commands.describe(antworten="z. B. Pizza, Burger, Sushi", stunden="Dauer in Stunden")
    async def umfrage(inter, frage: str, antworten: str, stunden: app_commands.Range[int, 1, 768] = 24, mehrfach: bool = False):
        b = bot_()
        if not inter.guild or (_dca_cfg(b)["umfragen"]["wer"] == "verwalten" and _dc_stufe(b, inter.user, "verwalten") < 1):
            return await inter.response.send_message("Umfragen starten darf deine Gruppe nicht.", ephemeral=True)
        await inter.response.defer(ephemeral=True)
        r = await dca_umfrage(b, inter.guild, str(inter.channel_id), frage, [antworten], stunden, mehrfach, inter.user.display_name)
        await inter.followup.send(r.get("meldung") or r.get("fehler"), ephemeral=True)

    @tree.command(name="rang", description="Dein Level und deine XP")
    async def rang(inter, nutzer: discord.Member | None = None):
        b = bot_()
        u = nutzer or inter.user
        x = (_kv_get("dca_xp", {}) or {}).get(f"{bid}:{inter.guild_id}:{u.id}") or {"xp": 0}
        lv, rest, need = _dca_lvl_rest(x["xp"])
        platz = 1 + sum(1 for k, v in (_kv_get("dca_xp", {}) or {}).items() if k.startswith(f"{bid}:{inter.guild_id}:") and v.get("xp", 0) > x["xp"])
        await inter.response.send_message(f"⭐ **{u.display_name}**: Level {lv} · {rest}/{need} XP bis Level {lv + 1} · Platz {platz}"
                                          + ("" if _dca_cfg(b)["level"]["an"] else "\n(Level-System ist gerade aus)"))

    @tree.command(name="rangliste", description="Die Top 10 nach XP")
    async def rangliste(inter):
        await inter.response.send_message(dca_rangliste_text(bid, inter.guild_id or 0))

    @tree.command(name="kanal", description="Deinen eigenen Sprachkanal ändern (Join to create)")
    @app_commands.describe(name="neuer Name", limit="Personen-Limit, 0 = keins")
    async def kanal(inter, name: str = "", limit: app_commands.Range[int, 0, 99] | None = None):
        await inter.response.send_message(await dca_kanal(bot_(), inter.user, name, limit), ephemeral=True)

    @tree.command(name="schliessen", description="Dieses Ticket schließen")
    async def schliessen(inter, grund: str = ""):
        t = _dca_ticket_by_ch(inter.channel_id)
        if not t:
            return await inter.response.send_message("Das hier ist kein Ticket.", ephemeral=True)
        await inter.response.defer(ephemeral=True)
        r = await dca_ticket_close(bot_(), t["nr"], inter.user, grund)
        await inter.followup.send(r.get("meldung") or r.get("fehler"), ephemeral=True)

    @tree.command(name="antwort", description="Antwort an die Person auf devsven.de (in einem Web-Ticket)")
    async def antwort(inter, text: str):
        t = _dca_ticket_by_ch(inter.channel_id)
        if not t or not t.get("web_id"):
            return await inter.response.send_message("Das geht nur in einem Ticket von devsven.de.", ephemeral=True)
        _dca_web_antwort(t, inter.user.display_name, text)
        await inter.response.send_message(f"📨 **{inter.user.display_name}** an devsven.de: {text[:1800]}")

    @tree.command(name="jarvis", description="Jarvis-Befehl (nur für gekoppelte Besitzer)")
    async def jarvis(inter, befehl: str):
        b = bot_()
        if not _dc_is_owner(inter.user.id):
            return await inter.response.send_message("Das dürfen nur gekoppelte Besitzer.", ephemeral=True)
        if not _dca_cfg(b)["jarvis_befehl"]["an"]:
            return await inter.response.send_message("/jarvis ist bei diesem Bot aus.", ephemeral=True)
        await inter.response.defer(ephemeral=True, thinking=True)
        try:
            res = await _ha_assist_run(befehl, [{"role": "user", "content": befehl}], dev="discord", ua=f"Discord /jarvis ({inter.user.display_name})",
                                       wer=str(inter.user.id))
            ans = res.get("text") or "Erledigt."
        except Exception as exc:  # noqa: BLE001
            ans = f"Ging nicht: {str(exc)[:200]}"
        for part in _dc_split(ans):
            await inter.followup.send(part, ephemeral=True)


def dca_rangliste_text(bid: str, gid) -> str:
    xs = [(v.get("xp", 0), v.get("name") or "?") for k, v in (_kv_get("dca_xp", {}) or {}).items() if k.startswith(f"{bid}:{gid}:")]
    xs.sort(reverse=True)
    if not xs:
        return "Noch keine XP gesammelt."
    medal = ["🥇", "🥈", "🥉"]
    return "🏆 **Rangliste**\n" + "\n".join(f"{medal[i] if i < 3 else f'`{i + 1}.`'} {n} · Level {_dca_lvl(x)} · {x} XP" for i, (x, n) in enumerate(xs[:10]))


# ---------------- Planer (alle 30 s) ----------------
# ---------------- Temporäre Rollen ----------------
async def dca_rolle_temp(b: dict, server: str, nutzer: str, rolle: str, dauer: str, von: str = "Jarvis") -> dict:
    r = await dc_rolle(b["id"], nutzer, rolle, "geben", server, von)
    if r.get("fehler"):
        return r
    sec = min(366 * 86400, _dca_sek(dauer, 3600))
    cl = _dca_client(b)
    for g in _dca_guilds(cl, server):
        mem, ro = await _dc_member(g, nutzer), _dca_rolle(g, rolle)
        if mem and ro:
            q = _kv_get("dca_temp_rollen", []) or []
            q = [x for x in q if not (x["gid"] == str(g.id) and x["uid"] == str(mem.id) and x["rid"] == str(ro.id))]
            q.append({"bid": b["id"], "gid": str(g.id), "uid": str(mem.id), "rid": str(ro.id), "bis": time.time() + sec, "name": mem.display_name, "rolle": ro.name})
            _kv_set("dca_temp_rollen", q)
            _dca_log(b, g, "rollen", f"{mem.display_name} hat {ro.name} für {_dca_dauer_text(sec)} (temporär).", von, posten=False)
            return {"ok": True, "meldung": f"{b.get('name')} · {g.name}: {mem.display_name} hat „{ro.name}“ für {_dca_dauer_text(sec)}. Danach nehme ich sie wieder weg."}
    return r


async def _dca_temp_rollen(b, cl) -> None:
    q = _kv_get("dca_temp_rollen", []) or []
    rest = []
    for x in q:
        if x["bid"] != b["id"] or x["bis"] > time.time():
            rest.append(x)
            continue
        g = cl.get_guild(int(x["gid"]))
        mem = g.get_member(int(x["uid"])) if g else None
        ro = g.get_role(int(x["rid"])) if g else None
        if mem and ro and ro in mem.roles:
            try:
                await mem.remove_roles(ro, reason="Jarvis: temporäre Rolle abgelaufen")
                _dca_log(b, g, "rollen", f"{mem.display_name}: temporäre Rolle {ro.name} abgelaufen.", "Jarvis", posten=False)
            except Exception as exc:  # noqa: BLE001
                print(f"[Discord] Temp-Rolle: {exc!r}", flush=True)
    if len(rest) != len(q):
        _kv_set("dca_temp_rollen", rest)


# ---------------- AutoMod-Ausnahmen nachträglich ----------------
async def dca_automod_ausnahme(b, g, w: dict) -> dict:
    rules = await g.fetch_automod_rules()
    regel = str(w.get("regel") or "")
    rl = [x for x in rules if str(x.id) == regel] or ([_pc_best(regel, [(x.name, x) for x in rules])] if regel else rules)
    rl = [x for x in rl if x]
    if not rl:
        return {"fehler": f"Auf {g.name} gibt es keine passende AutoMod-Regel."}
    roles = [r for r in (_dca_rolle(g, x) for x in _dca_wert({"typ": "liste"}, w.get("ausnahme_rollen"))) if r]
    chans = [c for c in (_dca_ch(g, x) for x in _dca_wert({"typ": "liste"}, w.get("ausnahme_kanaele"))) if c]
    if not roles and not chans:
        return {"fehler": "Welche Rolle oder welcher Kanal soll Ausnahme sein?"}
    for r in rl:
        await r.edit(exempt_roles=list({x.id: x for x in [*r.exempt_roles, *roles]}.values()),
                     exempt_channels=list({x.id: x for x in [*r.exempt_channels, *chans]}.values()), reason="Jarvis")
    nm = ", ".join([x.name for x in roles] + ["#" + x.name for x in chans])
    _dca_log(b, g, "automod", f"AutoMod-Ausnahme {nm} für {', '.join(r.name for r in rl)}.", "Jarvis", posten=False)
    return {"ok": True, "meldung": f"{g.name}: Ausnahme {nm} gilt jetzt für {', '.join(r.name for r in rl)}."}


# ---------------- Wiederkehrende Events ----------------
def _dca_wdh_naechst(t: _dt.datetime, wdh: str) -> _dt.datetime:
    if wdh == "taeglich":
        return t + _dt.timedelta(days=1)
    if wdh == "monatlich":
        y, m = (t.year + 1, 1) if t.month == 12 else (t.year, t.month + 1)
        return t.replace(year=y, month=m, day=min(t.day, 28))
    return t + _dt.timedelta(days=7)


async def _dca_events_wdh(b, cl) -> None:
    lst = _kv_get("dca_event_wdh", []) or []
    neu = False
    for e in lst:
        if e["bid"] != b["id"]:
            continue
        g = cl.get_guild(int(e["gid"]))
        if not g:
            continue
        last = _dt.datetime.fromtimestamp(e["start"], _tz())
        if last > _dca_now():
            continue
        nxt = last
        while nxt <= _dca_now():
            nxt = _dca_wdh_naechst(nxt, e["wdh"])
        r = await dca_event(b, g, {**e["w"], "start": nxt.isoformat(), "wiederholen": ""})
        e["start"] = nxt.timestamp()
        neu = True
        _dca_log(b, g, "moderation", f"Wiederkehrendes Event „{e['w'].get('titel')}“ für {nxt.strftime('%d.%m. %H:%M')} angelegt ({r.get('meldung') or r.get('fehler')}).", "Planer", posten=False)
    if neu:
        _kv_set("dca_event_wdh", lst)


# ---------------- Join to create: Erstell-Kanal in Kategorie anlegen ----------------
async def _dca_jtc_hub(b, cl) -> None:
    c = _dca_cfg(b)["jtc"]
    if not c["an"] or c["kanal"] or not c["kategorie"]:
        return
    for g in cl.guilds:
        cat = _dca_ch(g, c["kategorie"], "kategorie")
        if cat:
            ch = next((x for x in cat.voice_channels if x.name.startswith("➕")), None) or await g.create_voice_channel("➕ Kanal erstellen", category=cat, reason="Jarvis Join to create")
            _dca_set(b["id"], "jtc", {"kanal": str(ch.id)})
            _dca_log(b, g, "kanaele", f"Join-to-create: Erstell-Kanal 🔊 {ch.name} in {cat.name} bereit.", "Jarvis", posten=False)
            return


# ---------------- Gewinnspiele ----------------
async def dca_gewinnspiel(b, g, w: dict, von: str = "Jarvis") -> dict:
    discord = _dc_lib()
    ch = _dca_ch(g, w.get("kanal"))
    if not ch:
        return {"fehler": f"Kanal „{w.get('kanal')}“ gibt es auf {g.name} nicht."}
    ende = _dca_zeit(str(w.get("ende") or ""))
    if not ende or ende <= _dca_now():
        return {"fehler": "Wann endet das Gewinnspiel? (z. B. „24.12. 18:00“)"}
    preis = str(w.get("preis") or "").strip()[:200]
    if not preis:
        return {"fehler": "Was gibt es zu gewinnen?"}
    import secrets as _sec  # noqa: PLC0415
    gid_ = _sec.token_hex(4)
    n = max(1, min(20, int(w.get("gewinner") or 1)))
    em = discord.Embed(title=f"🎉 Gewinnspiel: {preis}", description=(str(w.get("text") or "").strip() + "\n\n" if w.get("text") else "")
                       + f"Mitmachen: unten auf 🎉 tippen.\nEnde: **{ende.strftime('%d.%m. %H:%M')}** · {n} Gewinner", color=0xF0B232)
    v = discord.ui.View(timeout=None)
    v.add_item(discord.ui.Button(custom_id=f"dca:gw:{gid_}", label="Mitmachen", emoji="🎉", style=discord.ButtonStyle.success))
    msg = await ch.send(embed=em, view=v)
    lst = _kv_get("dca_gewinnspiele", []) or []
    lst.append({"id": gid_, "bid": b["id"], "gid": str(g.id), "ch": str(ch.id), "msg": str(msg.id), "preis": preis, "ende": ende.timestamp(), "n": n,
                "teilnehmer": [], "offen": True, "von": von})
    _kv_set("dca_gewinnspiele", lst[-50:])
    _dca_log(b, g, "moderation", f"Gewinnspiel „{preis}“ in #{ch.name} bis {ende.strftime('%d.%m. %H:%M')}.", von, posten=False)
    return {"ok": True, "meldung": f"{b.get('name')} · {g.name} · #{ch.name}: Gewinnspiel „{preis}“ läuft bis {ende.strftime('%d.%m. %H:%M')}."}


async def _dca_gw_klick(b, inter, gid_: str) -> None:
    lst = _kv_get("dca_gewinnspiele", []) or []
    gw = next((x for x in lst if x["id"] == gid_), None)
    if not gw or not gw["offen"]:
        await inter.response.send_message("Dieses Gewinnspiel ist vorbei.", ephemeral=True)
        return
    uid = str(inter.user.id)
    if uid in gw["teilnehmer"]:
        gw["teilnehmer"].remove(uid)
        txt = "Du bist raus aus dem Gewinnspiel."
    else:
        gw["teilnehmer"].append(uid)
        txt = f"Du bist dabei! 🎉 ({len(gw['teilnehmer'])} Teilnehmer)"
    _kv_set("dca_gewinnspiele", lst)
    await inter.response.send_message(txt, ephemeral=True)


async def _dca_gewinnspiele(b, cl) -> None:
    import random as _rnd  # noqa: PLC0415
    lst = _kv_get("dca_gewinnspiele", []) or []
    ch_ = False
    for gw in lst:
        if gw["bid"] != b["id"] or not gw["offen"] or gw["ende"] > time.time():
            continue
        gw["offen"] = False
        ch_ = True
        g = cl.get_guild(int(gw["gid"]))
        ch = g.get_channel(int(gw["ch"])) if g else None
        win = _rnd.sample(gw["teilnehmer"], min(gw["n"], len(gw["teilnehmer"])))
        gw["gewinner_ids"] = win
        if ch:
            await ch.send(f"🎉 **Gewinnspiel „{gw['preis']}“ ist vorbei!** " + (f"Gewonnen: {', '.join(f'<@{u}>' for u in win)} – Glückwunsch!" if win else "Leider hat niemand mitgemacht."))
        _dca_log(b, g, "moderation", f"Gewinnspiel „{gw['preis']}“ beendet: {len(win)} Gewinner aus {len(gw['teilnehmer'])}.", "Jarvis", posten=False)
    if ch_:
        _kv_set("dca_gewinnspiele", lst)


async def _dca_loop() -> None:
    n = 0
    while True:
        await asyncio.sleep(30)
        n += 1
        for b in _dc_bots():
            cl = (_dc_run.get(b["id"]) or {}).get("client")
            if not cl or _dc_status(b["id"]) != "online":
                continue
            for name, fn, every in (("geplant", lambda: _dca_geplant(b, cl), 1), ("umfragen", lambda: _dca_umfragen_check(b), 2),
                                    ("events", lambda: _dca_event_erinnern(b, cl), 2), ("tagesfrage", lambda: _dca_tagesfrage(b, cl), 2),
                                    ("zaehler", lambda: _dca_zaehler(b, cl), 20), ("releases", lambda: _dca_releases(b, cl), 30),
                                    ("feed", lambda: _dca_feed(b, cl), 30), ("sprach-xp", lambda: _dca_voice_tick(b, cl), 4),
                                    ("temp-rollen", lambda: _dca_temp_rollen(b, cl), 2), ("events-wdh", lambda: _dca_events_wdh(b, cl), 10),
                                    ("jtc-hub", lambda: _dca_jtc_hub(b, cl), 4), ("gewinnspiele", lambda: _dca_gewinnspiele(b, cl), 2)):
                if n % every:
                    continue
                try:
                    await fn()
                except Exception as exc:  # noqa: BLE001
                    print(f"[Discord] Planer {name}: {exc!r}", flush=True)


async def _dca_voice_tick(b, cl) -> None:
    """Alle 2 Minuten Sprach-XP gutschreiben (nur wer nicht allein ist)."""
    now = time.time()
    for g in cl.guilds:
        for ch in g.voice_channels:
            if ch == g.afk_channel:
                continue
            humans = [m for m in ch.members if not m.bot]
            for m in humans:
                k = (b["id"], g.id, m.id)
                t0 = _dca_voice_t.get(k)
                if t0 is None:
                    _dca_voice_t[k] = now
                elif now - t0 >= 120:
                    _dca_voice_t[k] = now
                    if len(humans) >= 2:
                        _dca_xp_voice(b, g, m, now - t0)


async def _dca_event_user(b, cl, e, user) -> None:
    _dca_aktiv(user.id, "events")


_DCA_EV = {"member_join": _dca_member_join, "member_remove": _dca_member_remove, "member_update": _dca_member_update, "ban": _dca_ban,
           "unban": _dca_unban, "msg_delete": _dca_msg_delete, "msg_edit": _dca_msg_edit, "voice": _dca_voice, "message": _dca_message,
           "reaction": _dca_reaction, "automod": _dca_automod_action_once, "interaction": _dca_interaction, "event_user": _dca_event_user}


_dca_prev_play = dc_play


async def dc_play(*a, **kw):  # noqa: F811 - Musikwünsche zählen für die Erfolge (14B)
    m = kw.get("member")
    if m is not None and getattr(m, "id", None):
        _dca_aktiv(m.id, "musik")
    return await _dca_prev_play(*a, **kw)


# ---------------- Einmal-Aktionen (Fenster, devsven.de, Werkzeuge) ----------------
def _dca_g_for(cl, w: dict):
    gs = _dca_guilds(cl, str(w.get("server") or ""))
    if len(gs) == 1:
        return gs[0]
    for k, art in (("kanal", "text"), ("kanal", "sprache")):
        ref = str(w.get(k) or "")
        if ref:
            for g in gs:
                c = _dca_ch(g, ref, art)
                if c and (not ref.isdigit() or str(c.id) == ref):
                    return g
    for x in _dca_wert({"typ": "liste"}, w.get("rollen")):
        for g in gs:
            if _dca_rolle(g, x) and (not str(x).isdigit() or g.get_role(int(x))):
                return g
    return gs[0]


async def dca_aktion(bot: str, was: str, w: dict, von: str = "Jarvis") -> dict:
    """Wie _dca_aktion, die Meldung sagt immer welcher Bot, welcher Server, welcher Kanal."""
    r = await _dca_aktion(bot, was, w, von)
    try:
        b = _dca_bot_by_any(bot)
        k = str((w or {}).get("kanal") or "").strip()
        wo = [b.get("name") or "Bot"]
        cl = (_dc_run.get(b["id"]) or {}).get("client")
        if cl and _dc_status(b["id"]) == "online" and cl.guilds and was not in ("einstellen", "geplant_neu", "geplant_loeschen"):
            g = _dca_g_for(cl, w or {})
            wo.append(g.name)
            c = _dca_ch(g, k) if k else None
            if c:
                wo.append("#" + c.name)
        elif k:
            wo.append(k if k.startswith(("#", "@")) else "#" + k)
        m = r.get("meldung") or r.get("fehler")
        if m and not str(m).startswith(wo[0]):
            r["fehler" if r.get("fehler") else "meldung"] = f"[{' · '.join(wo)}] {m}"
    except Exception:  # noqa: BLE001
        pass
    return r


async def _dca_aktion(bot: str, was: str, w: dict, von: str = "Jarvis") -> dict:
    b = _dca_bot_by_any(bot)
    w = dict(w or {})
    try:
        if was == "geplant_neu":
            return dca_geplant_neu(b, w, von)
        if was == "geplant_loeschen":
            return dca_geplant_loeschen(b, str(w.get("id") or ""))
        if was == "einstellen":
            bereich = str(w.pop("bereich", "") or "")
            cfg = _dca_set(b["id"], bereich, w, "devsven" if von.startswith("devsven") else "jarvis")
            return {"ok": True, "meldung": f"{DCA_BEREICHE[bereich]['name']}: gespeichert ({'an' if cfg.get('an') else 'aus'})." if "an" in cfg else f"{DCA_BEREICHE[bereich]['name']}: gespeichert."}
        cl = _dca_client(b)
        if was == "rollen_sync_jetzt":
            return await dca_rollen_sync_jetzt(b, "Rollen-Sync (" + von + ")")
        if was == "tagesfrage_jetzt":
            return await _dca_tagesfrage(b, cl, True)
        if was == "zaehler_jetzt":
            await _dca_zaehler(b, cl)
            return {"ok": True, "meldung": "Zähler aktualisiert."}
        g = _dca_g_for(cl, w)
        if was == "rollen_knoepfe":
            return await dca_rollen_knoepfe(b, g, str(w.get("kanal") or ""), str(w.get("text") or DCA_AKT[was]["felder"][1]["std"]),
                                            _dca_wert({"typ": "liste"}, w.get("rollen")), str(w.get("art") or "knoepfe"))
        if was == "ticket_knopf":
            return await dca_ticket_panel(b, g, str(w.get("kanal") or ""), str(w.get("text") or ""))
        if was == "ticket_schliessen":
            return await dca_ticket_close(b, int(_re.sub(r"\D", "", str(w.get("nr") or "0")) or 0), None, str(w.get("grund") or ""))
        if was == "umfrage":
            return await dca_umfrage(b, g, str(w.get("kanal") or ""), str(w.get("frage") or ""), w.get("antworten") or [],
                                     int(float(w.get("dauer_std") or 24)), _dca_wert({"typ": "an"}, w.get("mehrfach", False)), von)
        if was == "event":
            return await dca_event(b, g, w)
        if was == "automod":
            return await dca_automod(b, g, w)
        if was == "automod_ausnahme":
            return await dca_automod_ausnahme(b, g, w)
        if was == "gewinnspiel":
            return await dca_gewinnspiel(b, g, w, von)
        if was == "rolle_temp":
            return await dca_rolle_temp(b, str(w.get("server") or g.name), str(w.get("nutzer") or ""), str(w.get("rolle") or ""), str(w.get("dauer") or "1h"), von)
        if was == "automod_loeschen":
            return await dca_automod_loeschen(b, g, str(w.get("regel") or w.get("id") or ""))
        if was == "automod_liste":
            rl = await dca_automod_liste(g)
            return {"ok": True, "regeln": rl, "meldung": (f"AutoMod auf {g.name}: " + "; ".join(f"{r['name']} ({'an' if r['an'] else 'aus'})" for r in rl)) if rl else f"Auf {g.name} gibt es keine AutoMod-Regeln."}
        if was == "moderieren":
            return await dca_mod(b, g, str(w.get("aktion") or "timeout"), str(w.get("nutzer") or ""), str(w.get("dauer") or ""), str(w.get("grund") or ""), von)
        if was == "slowmode":
            return await dca_slowmode(b, g, str(w.get("kanal") or ""), int(float(w.get("sekunden") or 0)))
        if was == "aufraeumen":
            return await dca_aufraeumen(b, g, str(w.get("kanal") or ""), int(float(w.get("anzahl") or 10)))
        return {"fehler": f"Unbekannte Aktion „{was}“."}
    except RuntimeError as exc:
        return {"fehler": str(exc)[:300]}
    except Exception as exc:  # noqa: BLE001
        discord = _dc_lib()
        if isinstance(exc, discord.Forbidden):
            return {"fehler": "Dafür fehlen dem Bot Rechte auf dem Server. Lösung: Bot mit dem neuen Einladungs-Link neu einladen (Discord-Bots → Automatik → Hinweise)."}
        print(f"[Discord] Aktion {was}: {exc!r}", flush=True)
        return {"fehler": f"Ging nicht: {str(exc)[:200]}"}


def dca_status(bot: str = "") -> dict:
    """„Discord Status“: Bots, aktive Automatisierungen, was seit gestern passiert ist."""
    bl = [_dc_bot(bot)] if bot else _dc_bots()
    bl = [b for b in bl if b]
    if not bl:
        return {"meldung": "Noch kein Discord-Bot angelegt."}
    lines = []
    for b in bl:
        v = _dc_view(b)
        c = _dca_cfg(b)
        aktiv = [f["name"] for f in DCA_FORM if c[f["id"]].get("an") or (f["id"] == "ankuendigungen" and (c[f["id"]]["blog"] or c[f["id"]]["releases"] or c[f["id"]]["apps"]))]
        lines.append(f"{'🟢' if v['status'] == 'online' else '🔴'} {b.get('name')} ({v['status']})" + (f" auf {', '.join(g['name'] for g in v['server'])}" if v["server"] else "")
                     + (f" · Automatik: {', '.join(aktiv)}" if aktiv else " · keine Automatik an"))
        for h in _dca_hinweise(b):
            lines.append(f"  ⚠️ {h['text']}")
    ev = dca_protokoll(bot, stunden=24)
    zahl = {}
    for e in ev:
        zahl[e["art"]] = zahl.get(e["art"], 0) + 1
    if zahl:
        lines.append("Seit gestern: " + ", ".join(f"{n}× {DCA_LOG_ARTEN.get(k, k)}" for k, n in sorted(zahl.items(), key=lambda x: -x[1])))
    offen = [t for t in _dca_tickets() if t.get("offen")]
    if offen:
        lines.append(f"Offene Tickets: {len(offen)}")
    return {"meldung": "\n".join(lines), "ereignisse": len(ev)}


async def dca_pruefen_neustart(bot: str) -> dict:
    """Intents neu prüfen (nach dem Einschalten im Developer Portal) und den Bot neu starten – „Beheben“-Knopf."""
    b = _dca_bot_by_any(bot)
    info = await _dc_check_token(b["token"])
    bl = _dc_bots()
    for x in bl:
        if x["id"] == b["id"]:
            x.update(nachrichten_intent=bool(info.get("nachrichten_intent")), mitglieder_intent=bool(info.get("mitglieder_intent")))
    _dc_save_bots(bl)
    await dc_stop(b["id"])
    await dc_start(b["id"])
    return {"ok": True, "meldung": "Geprüft und neu gestartet: Server Members Intent " + ("an ✓" if info.get("mitglieder_intent") else "noch aus")
            + ", Message Content Intent " + ("an ✓" if info.get("nachrichten_intent") else "aus") + "."}


# ---------------- HTTP ----------------
@app.get("/j/discord/auto")
async def dca_get(bot: str = "", stunden: float = 72):
    b = _dc_bot(bot)
    if not b:
        return JSONResponse({"fehler": "Kein Bot."})
    am, events = {}, []
    if _dc_status(b["id"]) == "online":
        cl = (_dc_run.get(b["id"]) or {}).get("client")
        for g in cl.guilds:
            try:
                am[str(g.id)] = await asyncio.wait_for(dca_automod_liste(g), 8)
            except Exception as exc:  # noqa: BLE001
                am[str(g.id)] = {"fehler": str(exc)[:120]}
        try:
            events = await dca_event_liste(b)
        except Exception:  # noqa: BLE001
            pass
    xs = sorted([{"gid": k.split(":")[1], "name": v.get("name"), "xp": v.get("xp", 0), "level": _dca_lvl(v.get("xp", 0))}
                 for k, v in (_kv_get("dca_xp", {}) or {}).items() if k.startswith(b["id"] + ":")], key=lambda x: -x["xp"])[:25]
    allw = _kv_get("dca_warn", {}) or {}
    d = {"auto": _dca_cfg(b), "form": DCA_FORM, "aktionen": DCA_AKTIONEN, "log_arten": DCA_LOG_ARTEN, "hinweise": _dca_hinweise(b),
                         "protokoll": dca_protokoll(b["id"], stunden=stunden, limit=300)[::-1], "automod": am, "events": events,
                         "tickets": [t for t in _dca_tickets() if t.get("bid") == b["id"]][-40:][::-1],
                         "umfragen": [u for u in (_kv_get("dca_umfragen", []) or []) if u.get("bid") == b["id"]][-15:][::-1],
                         "wuensche": (_kv_get("discord_wuensche", []) or [])[::-1], "rangliste": xs, "verwarnungen": [{"key": k, "anzahl": len(w), "name": w[-1].get("name"), "letzte": w[-1].get("grund"), "t": w[-1].get("t")} for k, w in allw.items() if w][-50:]}
    if "_dca_get_extra" in globals():
        _dca_get_extra(b, d)   # eigene Automatisierungen + Support (weiter unten)
    return JSONResponse(d, headers={"Cache-Control": "no-store"})


@app.post("/j/discord/auto")
async def dca_post(request: Request):
    try:
        d = await request.json()
    except Exception:  # noqa: BLE001
        d = {}
    bot = str(d.get("bot") or d.get("id") or "")
    a = str(d.get("aktion") or "")
    try:
        if a == "speichern":
            b = _dca_bot_by_any(bot)
            _dca_set(b["id"], str(d.get("bereich") or ""), d.get("werte") or {})
            return JSONResponse({"ok": True, "meldung": "Gespeichert.", "auto": _dca_cfg(_dc_bot(b["id"]))})
        if a == "protokoll_leeren":
            _kv_set("dca_log", [])
            return JSONResponse({"ok": True, "meldung": "Protokoll geleert."})
        if a == "pruefen_neustart":
            return JSONResponse(await dca_pruefen_neustart(bot))
        return JSONResponse(await dca_aktion(bot, a, d.get("werte") or {}, "Jarvis"))
    except (RuntimeError, DsvError) as exc:
        return JSONResponse({"fehler": str(exc)[:300]})
    except Exception as exc:  # noqa: BLE001
        print(f"[Discord] Automatik POST {a}: {exc!r}", flush=True)
        return JSONResponse({"fehler": f"Hat nicht geklappt: {str(exc)[:200]}"})


# ---------------- Werkzeuge (per Sprache/Chat ohne Fenster) ----------------
_DCA_BER_TEXT = ", ".join(f"{f['id']} ({f['name']})" for f in DCA_FORM)


@_tool("discord_status", "Discord Status: alle Bots (an/aus), aktive Automatisierungen, Hinweise und was seit gestern passiert ist", {"bot": ("text", False, "")}, "lesen", group=_DCG)
async def _t_dca_status(a, ctx):
    return dca_status(str(a.get("bot") or ""))


@_tool("discord_automatik", "Discord-Automatisierung ein-/ausschalten oder einstellen. bereich: " + _DCA_BER_TEXT
       + ". werte = Objekt mit Feldern des Bereichs, z. B. {\"an\": true, \"kanal\": \"willkommen\", \"text\": \"Hallo {erwaehnung}!\"}. "
       "Felder: willkommen/abschied: an,kanal,text · auto_rolle: an,menschen,bots · log: an,kanal,art_<art> · zaehler: an · auto_join: an,kanal,playlist,verlassen_min · "
       "jtc: an,kanal,kategorie,name,limit · tickets: an,kategorie,team,kategorien,log_kanal,web · level: an,kanal,rollen · tagesfrage: an,kanal,uhrzeit,art · "
       "starboard: an,kanal,anzahl · ankuendigungen: blog,blog_kanal,releases,releases_kanal,repos,apps,apps_kanal · rollen_sync: an,zurueck,zuordnung (Liste „Gruppe = Rolle“),alle_min · erfolge: an,kanal · events: an,vorher_min,kanal",
       {"bereich": ("text", True, ""), "werte": ("objekt", False, ""), "an": ("text", False, "an|aus"), "kanal": ("text", False, ""), "bot": ("text", False, "")},
       "normal", group=_DCG)
async def _t_dca_auto(a, ctx):
    w = dict(a.get("werte") or {})
    if a.get("an"):
        w["an"] = _pc_norm(a["an"]) in ("an", "ja", "ein", "true", "1", "on")
    if a.get("kanal"):
        w["kanal"] = a["kanal"]
    ber = _pc_norm(a.get("bereich") or "").replace(" ", "_")
    ber = next((f["id"] for f in DCA_FORM if f["id"] == ber or _pc_norm(f["name"]) == ber.replace("_", " ")), ber)
    if not w:
        b = _dca_bot_by_any(str(a.get("bot") or ""))
        return {"meldung": f"{DCA_BEREICHE.get(ber, {}).get('name', ber)}: " + ", ".join(f"{k}={v}" for k, v in _dca_cfg(b).get(ber, {}).items())}
    return await dca_aktion(str(a.get("bot") or ""), "einstellen", {"bereich": ber, **w})


@_tool("discord_moderieren", "Discord moderieren: aktion timeout|timeout_weg|warn|verwarnungen|verwarnungen_loeschen|unban, slowmode (kanal, sekunden), "
       "aufraeumen (kanal, anzahl = letzte N Nachrichten löschen). dauer z. B. 10m, 2h, 1d",
       {"aktion": ("text", True, ""), "nutzer": ("text", False, ""), "dauer": ("text", False, ""), "grund": ("text", False, ""), "kanal": ("text", False, ""),
        "sekunden": ("ganz", False, ""), "anzahl": ("ganz", False, ""), "server": ("text", False, ""), "bot": ("text", False, "")}, "normal", group=_DCG)
async def _t_dca_mod(a, ctx):
    akt = _pc_norm(a.get("aktion") or "")
    if akt in ("kick", "ban", "bann", "kicken", "bannen"):
        return {"fehler": "Kick/Bann geht über discord_kick_ban (mit Rückfrage)."}
    if akt.startswith("slow"):
        return await dca_aktion(str(a.get("bot") or ""), "slowmode", a)
    if akt.startswith(("aufraeum", "loesch", "purge")):
        return await dca_aktion(str(a.get("bot") or ""), "aufraeumen", a)
    return await dca_aktion(str(a.get("bot") or ""), "moderieren", a)


@_tool("discord_kick_ban", "Discord: Mitglied kicken oder bannen (fragt vorher nach). aktion kick|ban",
       {"aktion": ("text", True, "kick|ban"), "nutzer": ("text", True, ""), "grund": ("text", False, ""), "server": ("text", False, ""), "bot": ("text", False, "")},
       "kritisch", group=_DCG)
async def _t_dca_kb(a, ctx):
    return await dca_aktion(str(a.get("bot") or ""), "moderieren", {**a, "aktion": "ban" if _pc_norm(a.get("aktion") or "").startswith("ban") else "kick"})


@_tool("discord_automod", "Discord-AutoMod: was = anlegen|liste|loeschen|ausnahme (Rolle/Kanal zu bestehender Regel, regel leer = alle). art woerter|spam|erwaehnungen|einladungen|schimpfwoerter, woerter (Liste), "
       "aktion blocken|timeout|melden, ausnahme_rollen, ausnahme_kanaele (Listen), regel (Name/ID zum Löschen)",
       {"was": ("text", False, "anlegen|liste|loeschen"), "art": ("text", False, ""), "woerter": ("liste", False, ""), "aktion": ("text", False, ""),
        "timeout_min": ("ganz", False, ""), "ausnahme_rollen": ("liste", False, ""), "ausnahme_kanaele": ("liste", False, ""), "regel": ("text", False, ""),
        "server": ("text", False, ""), "bot": ("text", False, "")}, "normal", group=_DCG)
async def _t_dca_am(a, ctx):
    was = _pc_norm(a.get("was") or "anlegen")
    if was.startswith("ausnahm"):
        return await dca_aktion(str(a.get("bot") or ""), "automod_ausnahme", a)
    return await dca_aktion(str(a.get("bot") or ""), "automod_liste" if was.startswith(("list", "zeig")) else "automod_loeschen" if was.startswith(("loesch", "weg", "entfern")) else "automod", a)


_DCA_MENTION = _re.compile(r"<[@#&!]+\d+>")


@_tool("discord_protokoll", "Was ist auf dem Discord-Server passiert (Beitritte, Austritte, gelöschte Nachrichten, Moderation …). stunden = Zeitraum, art optional: "
       + ", ".join(DCA_LOG_ARTEN), {"stunden": ("zahl", False, "24"), "art": ("text", False, ""), "server": ("text", False, ""), "bot": ("text", False, "")}, "lesen", group=_DCG)
async def _t_dca_log(a, ctx):
    art = _pc_norm(a.get("art") or "")
    art = next((k for k, v in DCA_LOG_ARTEN.items() if art and (art == k or art in _pc_norm(v))), "")
    ev = dca_protokoll(str(a.get("bot") or ""), art, float(a.get("stunden") or 24), str(a.get("server") or ""))
    if not ev:
        return {"meldung": "In dem Zeitraum ist nichts protokolliert."}
    txt = [f"{_dt.datetime.fromtimestamp(e['t'], _tz()).strftime('%d.%m. %H:%M')} {DCA_LOG_ARTEN.get(e['art'], e['art'])}: {_DCA_MENTION.sub('', e['text'])[:140]}" for e in ev[-25:]]
    return {"meldung": f"{len(ev)} Ereignisse:\n" + "\n".join(txt), "anzahl": len(ev)}


@_tool("discord_planen", "Discord: Nachricht planen (einmalig oder wiederkehrend) oder geplante zeigen/löschen. was = neu|liste|loeschen. "
       "wann z. B. '20.12. 18:00', 'freitag 20 Uhr'; wiederholen nie|taeglich|woechentlich|monatlich|cron. "
       "art: nachricht (in kanal) | erinnerung (DM, kanal = @Person oder 'mich') | musik (text = Playlist/Suche, kanal = Sprachkanal, z. B. ab 20 Uhr Lo-Fi)",
       {"was": ("text", False, "neu"), "art": ("text", False, "nachricht|erinnerung|musik"), "kanal": ("text", False, ""), "text": ("text", False, ""), "titel": ("text", False, ""), "wann": ("text", False, ""),
        "wiederholen": ("text", False, ""), "cron": ("text", False, ""), "id": ("text", False, ""), "bot": ("text", False, "")}, "normal", group=_DCG)
async def _t_dca_plan(a, ctx):
    was = _pc_norm(a.get("was") or "neu")
    b = _dca_bot_by_any(str(a.get("bot") or ""))
    if was.startswith(("list", "zeig")):
        gl = _dca_cfg(b)["geplant"]["liste"]
        return {"meldung": "\n".join(f"[{g['id']}] #{g['kanal'].lstrip('#')} · {g['wiederholen']} · {g['wann'] or g['cron']}: {g['text'][:60]}" for g in gl) or "Nichts geplant.", "liste": gl}
    if was.startswith(("loesch", "weg", "entfern")):
        return dca_geplant_loeschen(b, str(a.get("id") or a.get("text") or ""))
    w = dict(a)
    w["wiederholen"] = {"taeglich": "taeglich", "jeden tag": "taeglich", "woechentlich": "woechentlich", "jede woche": "woechentlich", "monatlich": "monatlich",
                        "cron": "cron"}.get(_pc_norm(a.get("wiederholen") or ""), "nie")
    return dca_geplant_neu(b, w, "Jarvis")


@_tool("discord_event", "Discord-Server-Event anlegen oder auflisten. was = neu|liste. titel, start (z. B. '20.12. 20:00'), dauer_min, kanal (Sprachkanal) oder ort, "
       "beschreibung, bild, wiederholen (taeglich|woechentlich|monatlich: Jarvis legt das nächste automatisch an). Erinnerung an Interessierte: discord_automatik bereich events (vorher_min)",
       {"was": ("text", False, "neu"), "wiederholen": ("text", False, ""), "titel": ("text", False, ""), "start": ("text", False, ""), "dauer_min": ("ganz", False, ""), "kanal": ("text", False, ""),
        "ort": ("text", False, ""), "beschreibung": ("text", False, ""), "bild": ("text", False, ""), "server": ("text", False, ""), "bot": ("text", False, "")},
       "normal", group=_DCG)
async def _t_dca_event(a, ctx):
    if _pc_norm(a.get("was") or "").startswith(("list", "zeig")):
        ev = await dca_event_liste(_dca_bot_by_any(str(a.get("bot") or "")))
        return {"meldung": "\n".join(f"{_dt.datetime.fromtimestamp(e['start'], _tz()).strftime('%d.%m. %H:%M')} {e['name']} ({e['server']}, {e['interessiert']} interessiert)" for e in ev) or "Keine Events geplant.", "events": ev}
    return await dca_aktion(str(a.get("bot") or ""), "event", a)


@_tool("discord_umfrage", "Discord-Umfrage starten oder letztes Ergebnis zeigen. was = neu|ergebnis. kanal, frage, antworten (Liste), dauer_std, mehrfach",
       {"was": ("text", False, "neu"), "kanal": ("text", False, ""), "frage": ("text", False, ""), "antworten": ("liste", False, ""), "dauer_std": ("ganz", False, ""),
        "mehrfach": ("text", False, ""), "server": ("text", False, ""), "bot": ("text", False, "")}, "normal", group=_DCG)
async def _t_dca_poll(a, ctx):
    if _pc_norm(a.get("was") or "").startswith("ergeb"):
        b = _dca_bot_by_any(str(a.get("bot") or ""))
        lst = [u for u in (_kv_get("dca_umfragen", []) or []) if u.get("bid") == b["id"]]
        if not lst:
            return {"meldung": "Es gab noch keine Umfrage."}
        u = await _dca_umfrage_ergebnis(b, lst[-1], False) or lst[-1]
        res = u.get("ergebnis") or []
        return {"meldung": f"„{u['frage']}“: " + (", ".join(f"{x['text']} {x['stimmen']}" for x in res) if res else "noch keine Stimmen") + (" (läuft noch)" if time.time() < u.get("ende", 0) else "")}
    return await dca_aktion(str(a.get("bot") or ""), "umfrage", a)


@_tool("discord_tickets", "Discord-Tickets: was = knopf (Ticket-Knopf in kanal posten) | offen (offene Tickets) | schliessen (nr)",
       {"was": ("text", True, ""), "kanal": ("text", False, ""), "nr": ("text", False, ""), "server": ("text", False, ""), "bot": ("text", False, "")}, "normal", group=_DCG)
async def _t_dca_tk(a, ctx):
    was = _pc_norm(a.get("was") or "")
    if was.startswith(("knopf", "post", "panel")):
        return await dca_aktion(str(a.get("bot") or ""), "ticket_knopf", a)
    if was.startswith(("schliess", "zu")):
        return await dca_aktion(str(a.get("bot") or ""), "ticket_schliessen", a)
    offen = [t for t in _dca_tickets() if t.get("offen")]
    return {"meldung": "\n".join(f"#{t['nr']} {t.get('kat')} von {t.get('name')} ({t.get('server')}, seit {_dt.datetime.fromtimestamp(t['t'], _tz()).strftime('%d.%m. %H:%M')})" for t in offen) or "Keine offenen Tickets.",
            "offen": len(offen)}


@_tool("discord_rollen_knoepfe", "Discord: Nachricht mit Rollen-Knöpfen (oder Auswahlmenü) posten. kanal, rollen (Liste), text, art knoepfe|menue",
       {"kanal": ("text", True, ""), "rollen": ("liste", True, ""), "text": ("text", False, ""), "art": ("text", False, ""), "server": ("text", False, ""), "bot": ("text", False, "")},
       "normal", group=_DCG)
async def _t_dca_rr(a, ctx):
    return await dca_aktion(str(a.get("bot") or ""), "rollen_knoepfe", a)


@_tool("discord_rollen_sync", "devsven-Gruppen und Discord-Rollen synchronisieren (z. B. mit dem Systembot): jetzt abgleichen, Zuordnung zeigen/setzen, Auto-Sync an/aus. "
       "zuordnung: Zeilen „devsven-Gruppe = Discord-Rolle“ (ersetzt die Liste); an: an|aus",
       {"bot": ("text", False, "Name des Bots, z. B. System"), "zuordnung": ("text", False, ""), "an": ("text", False, ""), "zurueck": ("text", False, "an|aus: Discord → devsven")},
       "normal", group=_DCG)
async def _t_dca_rsync(a, ctx):
    b = _dca_bot_by_any(str(a.get("bot") or ""))
    w = {}
    if a.get("zuordnung"):
        w["zuordnung"] = [x.strip() for x in _re.split(r"[\n;]+", str(a["zuordnung"])) if "=" in x]
    for k in ("an", "zurueck"):
        if str(a.get(k) or "").strip():
            w[k] = str(a[k]).strip().lower() in ("an", "ein", "ja", "true", "1")
    if w:
        _dca_set(b["id"], "rollen_sync", w)
    z = _dca_zuordnung(_dc_bot(b["id"]))
    r = await dca_rollen_sync_jetzt(_dc_bot(b["id"]), "Rollen-Sync (Sprache)") if _dc_status(b["id"]) == "online" else {"meldung": f"{b.get('name')} ist aus, Abgleich beim nächsten Start."}
    zt = "; ".join(f"{'/'.join(p['dsv'])} = {p['rolle']}" for p in z) or "keine"
    return {"meldung": (("Gespeichert. " if w else "") + (r.get("meldung") or r.get("fehler") or "") + f" Zuordnung: {zt}.").strip()}


@_tool("discord_gewinnspiel", "Discord-Gewinnspiel starten: kanal, preis, ende (z. B. '24.12. 18:00'), gewinner (Anzahl), text. Teilnahme per Knopf, Jarvis lost am Ende aus.",
       {"kanal": ("text", True, ""), "preis": ("text", True, ""), "ende": ("text", True, ""), "gewinner": ("ganz", False, "1"), "text": ("text", False, ""),
        "server": ("text", False, ""), "bot": ("text", False, "")}, "normal", group=_DCG)
async def _t_dca_gw(a, ctx):
    return await dca_aktion(str(a.get("bot") or ""), "gewinnspiel", a)


@_tool("discord_wunsch", "Etwas, das die Discord-Werkzeuge noch nicht können, auf die Liste „Discord-Wünsche“ setzen (oder was = liste: Liste zeigen)",
       {"text": ("text", False, ""), "was": ("text", False, "neu|liste")}, "lesen", group=_DCG)
async def _t_dca_wunsch(a, ctx):
    lst = _kv_get("discord_wuensche", []) or []
    if _pc_norm(a.get("was") or "").startswith(("list", "zeig")) or not str(a.get("text") or "").strip():
        return {"meldung": "Discord-Wünsche:\n" + "\n".join(f"- {w['text']} ({_dt.datetime.fromtimestamp(w['t'], _tz()).strftime('%d.%m.')})" for w in lst) if lst else "Die Liste „Discord-Wünsche“ ist leer."}
    lst.append({"text": str(a["text"]).strip()[:300], "t": time.time()})
    _kv_set("discord_wuensche", lst[-100:])
    return {"meldung": f"Kann ich noch nicht. Steht jetzt auf der Liste „Discord-Wünsche“ ({len(lst)})."}


@_tool("discord_rangliste", "Discord Level-Rangliste (Top 10 nach XP)", {"server": ("text", False, ""), "bot": ("text", False, "")}, "lesen", group=_DCG)
async def _t_dca_rank(a, ctx):
    b = _dca_bot_by_any(str(a.get("bot") or ""))
    cl = _dca_client(b)
    g = _dca_guilds(cl, str(a.get("server") or ""))[0]
    return {"meldung": _re.sub(r"[*`]", "", dca_rangliste_text(b["id"], g.id))}


@_tool("discord_mitglieder", "Discord: wie viele Mitglieder / online, wer ist mit devsven.de verknüpft", {"server": ("text", False, ""), "bot": ("text", False, "")}, "lesen", group=_DCG)
async def _t_dca_mem(a, ctx):
    b = _dca_bot_by_any(str(a.get("bot") or ""))
    cl = _dca_client(b)
    out = []
    for g in _dca_guilds(cl, str(a.get("server") or "")):
        try:
            f = await cl.fetch_guild(g.id, with_counts=True)
            out.append(f"{g.name}: {f.approximate_member_count} Mitglieder, {f.approximate_presence_count} online")
        except Exception:  # noqa: BLE001
            out.append(f"{g.name}: {g.member_count} Mitglieder")
    links = list(_dc_links().values())
    if links:
        out.append("Mit devsven.de verknüpft: " + ", ".join(f"{x.get('discord_name') or x.get('discord_id')} = {x.get('benutzer')}" for x in links))
    return {"meldung": "\n".join(out)}


@_tool("discord_tagesfrage", "Discord: Frage/Fakt des Tages jetzt posten", {"bot": ("text", False, "")}, "normal", group=_DCG)
async def _t_dca_tf(a, ctx):
    return await dca_aktion(str(a.get("bot") or ""), "tagesfrage_jetzt", {})


TOOL_BEREICHE[:] = [x if x[0] != "discord" else (x[0], x[1], x[2], (*x[3], "automod", "willkommen", "ticket", "umfrage", "rangliste", "timeout", "verwarn",
                                                                       "starboard", "join to create", "zähler", "rollen-knöpfe"),
                                                  x[4] + " Automatik: Willkommen, Auto-Rolle, Rollen-Knöpfe, AutoMod, Moderation, Protokoll, geplante Nachrichten, "
                                                  "Events, Umfragen, Tickets, Level, Frage des Tages, Starboard, Ankündigungen, Status.") for x in TOOL_BEREICHE]


# ---------------- Per Sprache ohne Fenster ----------------
_DCA_AN = r"(?P<an>an|ein|aus|ab)(?:schalten|stellen)?"
_DCA_NL_SW = [(k, _re.compile(rf"\b(?:{pat})\b.*?\b{_DCA_AN}\s*[.!]?\s*$", _re.I)) for k, pat in (
    ("willkommen", r"willkommen\w*"), ("abschied", r"abschied\w*"), ("auto_rolle", r"auto[-\s]?rolle\w*"), ("log", r"(?:server[-\s]?)?(?:protokoll|log)\w*"),
    ("zaehler", r"z(?:ä|ae)hler(?:[-\s]?kan(?:ä|ae)le?)?"), ("auto_join", r"auto[-\s]?join"), ("jtc", r"join[-\s]?to[-\s]?create|eigene\s+sprachkan(?:ä|ae)le"),
    ("tickets", r"tickets?"), ("level", r"level(?:[-\s]?system)?|xp"), ("tagesfrage", r"(?:frage|fakt)\s+des\s+tages|tagesfrage"), ("starboard", r"starboard"),
    ("rollen_sync", r"rollen[-\s]?sync"), ("erfolge", r"erfolge"))]
_DCA_NL_STATUS = _re.compile(r"^\s*(?:jarvis[\s,]*)?(?:zeig\w*\s+)?(?:den\s+)?discord[-\s]?status\s*[.!?]?\s*$|\bwie\s+steht'?s?\s+(?:um|im)\s+discord\b", _re.I)
_DCA_NL_LOG = _re.compile(r"\bwas\s+(?:ist|war)\b.*\b(?:heute|gestern|diese\s+woche)?\b.*\b(?:auf\s+dem\s+)?(?:discord|server)\b.*\bpassiert|\bwer\s+ist\b.*\b(?:beigetreten|gejoint)", _re.I)
_DCA_NL_TIMEOUT = _re.compile(r"^\s*(?:jarvis[\s,]*)?(?:gib\s+)?(?P<n>.+?)\s+(?:einen\s+)?timeout\s+(?:f(?:ü|ue)r\s+)?(?P<d>\d+\s*\w+)(?:\s*,?\s+(?:grund|wegen)[:\s]+(?P<g>.+))?\s*$|"
                             r"^\s*(?:jarvis[\s,]*)?timeout\s+(?:f(?:ü|ue)r\s+)?(?P<n2>\S+(?:\s\S+)?)\s+(?P<d2>\d+\s*\w+)(?:\s*,?\s+(?:grund|wegen)[:\s]+(?P<g2>.+))?\s*$", _re.I)
_DCA_NL_WARN = _re.compile(r"^\s*(?:jarvis[\s,]*)?verwarne\s+(?P<n>.+?)(?:\s+(?:im\s+discord))?(?:\s*[,:]?\s*(?:grund|wegen)[:\s]+(?P<g>.+))?\s*$", _re.I)
_DCA_NL_KB = _re.compile(r"^\s*(?:jarvis[\s,]*)?(?P<a>kick\w*|bann?\w*)\s+(?P<n>.+?)(?:\s+(?:im|auf\s+dem)\s+discord\w*)?(?:\s*[,:]?\s*(?:grund|wegen)[:\s]+(?P<g>.+))?\s*$", _re.I)
_DCA_NL_SLOW = _re.compile(r"\bslow[-\s]?mode\s+(?:in\s+)?#?(?P<k>[\w-]+)\s+(?P<s>\d+|aus)", _re.I)
_DCA_NL_PURGE = _re.compile(r"\bl(?:ö|oe)sch\w*\s+(?:die\s+)?letzten\s+(?P<n>\d+)\s+nachrichten\s+in\s+#?(?P<k>[\w-]+)", _re.I)
_DCA_NL_POLL = _re.compile(r"^\s*(?:jarvis[\s,]*)?umfrage\s+in\s+#?(?P<k>[\w-]+)\s*[:,]\s*(?P<f>.+?\?)\s*(?:antworten\s*:?)?\s*(?P<a>.+?)(?:\s*[,;]?\s*dauer\s+(?P<d>\d+)\s*(?:std|stunden|h))?\s*$", _re.I)
_DCA_NL_RANK = _re.compile(r"\b(?:rangliste|leaderboard)\b.*\b(?:discord|zeig)|\bzeig\w*\b.*\brangliste\b", _re.I)
_DCA_NL_RSYNC = _re.compile(r"^(?=.*\b(?:synchronisier\w*|sync\w*|abgleich\w*|gleich\w*\b.*\bab)\b)(?=.*\b(?:gruppen|rollen)\b)(?!.*\b(?:an|aus)\s*[.!]?\s*$)", _re.I)
_DCA_NL_RSYNC_BOT = _re.compile(r"\b(?:mit|beim|vom|über|ueber|per)\s+(?:dem\s+|der\s+|meinem\s+)?([\w-]+?)[-\s]?bot\b", _re.I)
# Svens Regel: vor jeder Änderung, Löschung, Kick/Bann und Nachricht an viele mit Ja/Nein fragen – mit Bot, Server, Kanal in der Frage.
def _dca_ask(name: str):
    def ask(a: dict) -> str:
        b = _dc_bot(str(a.get("bot") or "")) or {}
        wo = " · ".join(x for x in (b.get("name") or "", str(a.get("server") or ""), ("#" + str(a.get("kanal")).lstrip("#")) if a.get("kanal") else "") if x)
        det = ", ".join(f"{k}: {str(v)[:60]}" for k, v in a.items() if k not in ("bot", "server", "kanal") and v not in (None, "", [], {}))
        return f"auf Discord {name}{' (' + det + ')' if det else ''}{' – ' + wo if wo else ''}"
    return ask


for _n, _t in (("discord_automatik", "etwas einstellen"), ("discord_moderieren", "moderieren"), ("discord_kick_ban", "jemanden kicken/bannen"),
               ("discord_automod", "AutoMod ändern"), ("discord_planen", "eine geplante Nachricht anlegen/löschen"), ("discord_event", "ein Event anlegen"),
               ("discord_umfrage", "eine Umfrage starten"), ("discord_tickets", "ein Ticket posten/schließen"), ("discord_rollen_knoepfe", "Rollen-Knöpfe posten"),
               ("discord_rollen_sync", "Gruppen und Rollen synchronisieren"), ("discord_tagesfrage", "die Frage des Tages posten"), ("discord_gewinnspiel", "ein Gewinnspiel starten"),
               ("discord_rolle", "eine Rolle geben/nehmen"), ("discord_nachricht", "eine Nachricht schreiben"), ("discord_einstellen", "einen Bot einstellen")):
    if _n in TOOLS:
        TOOLS[_n]["risk"] = "kritisch"
        TOOLS[_n]["ask"] = _dca_ask(_t)
for _n in ("discord_planen", "discord_event", "discord_umfrage", "discord_tickets", "discord_automod"):   # nur Lesen ohne Rückfrage
    if _n in TOOLS:
        TOOLS[_n]["lesen_wenn"] = lambda a: _pc_norm(a.get("was") or "").startswith(("list", "zeig", "ergeb", "offen"))
TOOLS["discord_automatik"]["lesen_wenn"] = lambda a: not (a.get("werte") or a.get("an") or a.get("kanal"))
TOOLS["discord_moderieren"]["lesen_wenn"] = lambda a: _pc_norm(a.get("aktion") or "") in ("verwarnungen", "warns")
TOOL_BEREICHE[:] = [x if x[0] != "discord" else (x[0], x[1], x[2], (*x[3], "gewinnspiel", "rollen-sync", "systembot", "discord-wünsche"),
                                                  x[4] + " REGELN: kurz auf Deutsch. Vor Ändern, Löschen, Kick/Bann oder Nachricht an viele mit Ja/Nein fragen. "
                                                  "Nur echte discord_*-Werkzeuge; fehlt eins: „Kann ich noch nicht“ sagen und discord_wunsch aufrufen. "
                                                  "Bei jeder Aktion Bot, Server und Kanal nennen. „Discord Status“ = discord_status.") for x in TOOL_BEREICHE]
_DCA_NL_TICKETS = _re.compile(r"\boffene\s+tickets\b|\bwelche\s+tickets\b", _re.I)
_DCA_NL_TF = _re.compile(r"\b(?:frage|fakt)\s+des\s+tages\b.*\b(?:jetzt|posten|schick)", _re.I)
_DCA_NL_MEM = _re.compile(r"\bwie\s+viele\b.*\b(?:mitglieder|leute|online)\b.*\b(?:discord|server)\b|\bwer\s+ist\s+mit\s+devsven\b", _re.I)


def _dca_nl(text: str) -> dict | None:
    t = (text or "").strip()
    if not t:
        return None
    if _DCA_NL_STATUS.search(t):
        return {"tool": ("discord_status", {})}
    if _DCA_NL_RSYNC.search(t) and _re.search(r"discord|bot\b|devsven", t, _re.I):
        mb = _DCA_NL_RSYNC_BOT.search(t)
        bot = mb.group(1).strip() if mb else ""
        return {"tool": ("discord_rollen_sync", {"bot": bot} if bot and _pc_norm(bot) not in ("discord", "devsven", "dem", "den") else {})}
    if not _re.search(r"discord|dc[-\s]?bot|musik[-\s]?bot", t, _re.I):
        return None
    if _DCA_NL_TICKETS.search(t):
        return {"tool": ("discord_tickets", {"was": "offen"})}
    if _DCA_NL_LOG.search(t):
        h = 24 * 7 if _re.search(r"woche", t, _re.I) else 48 if _re.search(r"gestern", t, _re.I) else 24
        return {"tool": ("discord_protokoll", {"stunden": h, **({"art": "beitritt"} if _re.search(r"beigetreten|gejoint", t, _re.I) else {})})}
    if _DCA_NL_MEM.search(t):
        return {"tool": ("discord_mitglieder", {})}
    if _DCA_NL_RANK.search(t):
        return {"tool": ("discord_rangliste", {})}
    if _DCA_NL_TF.search(t):
        return {"tool": ("discord_tagesfrage", {})}
    m = _DCA_NL_SLOW.search(t)
    if m:
        return {"tool": ("discord_moderieren", {"aktion": "slowmode", "kanal": m.group("k"), "sekunden": 0 if m.group("s").lower() == "aus" else int(m.group("s"))})}
    m = _DCA_NL_PURGE.search(t)
    if m:
        return {"tool": ("discord_moderieren", {"aktion": "aufraeumen", "kanal": m.group("k"), "anzahl": int(m.group("n"))})}
    tt = _re.sub(r"\s+(?:im|auf\s+dem|bei)\s+discord\w*", "", t, flags=_re.I)
    m = _DCA_NL_POLL.match(tt)
    if m:
        return {"tool": ("discord_umfrage", {"kanal": m.group("k"), "frage": m.group("f"), "antworten": [x.strip() for x in _re.split(r"\s*[,/;|]\s*|\s+oder\s+", m.group("a")) if x.strip()],
                                             **({"dauer_std": int(m.group("d"))} if m.group("d") else {})})}
    m = _DCA_NL_TIMEOUT.match(tt)
    if m:
        return {"tool": ("discord_moderieren", {"aktion": "timeout", "nutzer": (m.group("n") or m.group("n2")).strip(), "dauer": m.group("d") or m.group("d2"),
                                                "grund": (m.group("g") or m.group("g2") or "").strip()})}
    m = _DCA_NL_WARN.match(tt)
    if m:
        return {"tool": ("discord_moderieren", {"aktion": "warn", "nutzer": m.group("n").strip(), "grund": (m.group("g") or "").strip()})}
    m = _DCA_NL_KB.match(tt)
    if m and _re.search(r"discord", t, _re.I):
        return {"tool": ("discord_kick_ban", {"aktion": "ban" if m.group("a").lower().startswith("ban") else "kick", "nutzer": m.group("n").strip(), "grund": (m.group("g") or "").strip()})}
    for k, rx in _DCA_NL_SW:
        m = rx.search(t)
        if m:
            return {"tool": ("discord_automatik", {"bereich": k, "an": "aus" if m.group("an").lower() in ("aus", "ab") else "an"})}
    return None


_dca_prev_nl = dc_nl


def dc_nl(text: str) -> dict | None:  # noqa: F811 - Automatik-Sätze zuerst, dann Musik & Co.
    return _dca_nl(text) or _dca_prev_nl(text)


@app.on_event("startup")
async def _dca_startup() -> None:
    if IS_PC or os.environ.get("JARVIS_DISCORD_OFF") or _dc_extern():
        return
    asyncio.create_task(_dca_loop())


# ============================================================================
# Discord: eigene Automatisierungen („Wenn … und … dann …“ wie Alexa-Routinen) + mehr Automatik (17.12.2026, Sven)
# Support (Text): FAQ-Auto-Antworten, KI-Support mit Threads und Knöpfen (Gelöst / Mensch bitte / Bewertung),
# Erinnerung + Eskalation bei offenen Fragen, Öffnungszeiten, Sticky-Nachrichten.
# Allgemein: Regeln akzeptieren (Verifizierung), Willkommens-DM, Geburtstage, Boost-Danke, Auto-Reaktion,
# Nur-Medien-Kanäle, Auto-Löschen, Inaktiv-Rolle.
# Eigene Regeln liegen je Bot in b["auto"]["regeln"]["liste"] (gleicht mit devsven.de ab wie alles in b["auto"]).
# Zähler/Zustände in kv dcx_*.
# ============================================================================
_DCX_TAGE = {"mo": 0, "di": 1, "mi": 2, "do": 3, "fr": 4, "sa": 5, "so": 6}

DCA_FORM.extend([
    {"id": "regeln", "name": "Eigene Automatisierungen", "icon": "🧩", "paket": "Eigene", "braucht": [], "rechte": ["send_messages"],
     "text": "Wie Alexa-Routinen: Wenn (Auslöser) … und (Bedingungen) … dann (Aktionen). Unten „Neue Automatisierung“.",
     "felder": [{"k": "an", "typ": "an", "name": "Eigene Automatisierungen an", "std": True}]},
    {"id": "faq", "name": "FAQ-Auto-Antworten", "icon": "❔", "paket": "Support", "braucht": ["nachrichten"], "rechte": ["send_messages"],
     "text": "Erkennt Stichwörter und antwortet sofort mit der passenden Antwort.",
     "felder": [{"k": "an", "typ": "an", "name": "An"}, {"k": "kanaele", "typ": "kanaele", "name": "Nur in diesen Kanälen (leer = überall)"},
                {"k": "eintraege", "typ": "liste", "name": "Einträge", "std": ["passwort, login = Passwort vergessen? Auf devsven.de → Anmelden → „Passwort vergessen“."],
                 "hilfe": "Je Zeile: Stichwort, Stichwort = Antwort"},
                {"k": "abklingzeit_min", "typ": "zahl", "name": "Gleiche Antwort je Person höchstens alle (Min.)", "std": 10, "min": 0, "max": 1440}]},
    {"id": "support", "name": "Support-Kanäle", "icon": "🛟", "paket": "Support", "braucht": ["nachrichten"], "rechte": ["send_messages", "create_public_threads", "manage_threads"],
     "text": "Jede Frage im Support-Kanal bekommt einen eigenen Thread. Die KI antwortet mit eurem Wissen; Knöpfe „Gelöst“ und „Mensch bitte“. "
             "Dringendes und unbeantwortete Fragen rufen das Team.",
     "felder": [{"k": "an", "typ": "an", "name": "An"}, {"k": "kanaele", "typ": "kanaele", "name": "Support-Kanäle"},
                {"k": "team", "typ": "rolle", "name": "Team-Rolle"},
                {"k": "thread", "typ": "an", "name": "Jede Frage bekommt einen Thread", "std": True},
                {"k": "thread_name", "typ": "text", "name": "Thread-Name", "std": "❓ {name}: {titel}"},
                {"k": "ki", "typ": "an", "name": "KI beantwortet die Frage zuerst", "std": True},
                {"k": "wissen", "typ": "textarea", "name": "Wissen für die KI (Produkte, Preise, Links, Regeln)", "std": ""},
                {"k": "knoepfe", "typ": "an", "name": "Knöpfe „Gelöst“ / „Mensch bitte“", "std": True},
                {"k": "bewertung", "typ": "an", "name": "Nach „Gelöst“ um Bewertung bitten (1–5 ⭐)", "std": True},
                {"k": "erinnern_min", "typ": "zahl", "name": "Team erinnern, wenn nach X Min. kein Mensch geantwortet hat (0 = aus)", "std": 30, "min": 0, "max": 10080},
                {"k": "dringend", "typ": "liste", "name": "Dringend-Wörter (rufen sofort das Team)", "std": ["dringend", "notfall", "geht gar nicht", "alles kaputt"]},
                {"k": "meldekanal", "typ": "kanal", "name": "Erinnerungen/Eskalationen zusätzlich in Kanal"}]},
    {"id": "oeffnungszeiten", "name": "Öffnungszeiten", "icon": "🕘", "paket": "Support", "braucht": ["nachrichten"], "rechte": ["send_messages"],
     "text": "Außerhalb der Zeiten bekommt jede Person (1× je 12 Std.) einen Hinweis.",
     "felder": [{"k": "an", "typ": "an", "name": "An"}, {"k": "kanaele", "typ": "kanaele", "name": "Kanäle (leer = Support-Kanäle)"},
                {"k": "zeiten", "typ": "text", "name": "Zeiten", "std": "Mo-Fr 09:00-18:00", "hilfe": "z. B. Mo-Fr 09:00-18:00; Sa 10:00-14:00"},
                {"k": "text", "typ": "textarea", "name": "Hinweis", "std": "Danke {erwaehnung}! Wir sind gerade nicht da ({zeiten}). Wir melden uns so bald wie möglich. 🕘"}]},
    {"id": "sticky", "name": "Sticky-Nachrichten", "icon": "📌", "paket": "Support/Allgemein", "braucht": [], "rechte": ["send_messages", "manage_messages"],
     "text": "Eine Nachricht bleibt immer ganz unten im Kanal (wird nach neuen Nachrichten neu gepostet).",
     "felder": [{"k": "an", "typ": "an", "name": "An"},
                {"k": "liste", "typ": "liste", "name": "Kanal = Text", "std": [], "hilfe": "Je Zeile: #kanal = Text, z. B. #support = Bitte Version und Gerät angeben 🙏"}]},
    {"id": "verifizierung", "name": "Regeln akzeptieren", "icon": "✅", "paket": "Allgemein", "braucht": [], "rechte": ["manage_roles", "send_messages"],
     "text": "Knopf „Regeln akzeptieren“ gibt eine Rolle (z. B. Zugang zum Server). Posten über die Einmal-Aktion „Regeln-Knopf posten“.",
     "felder": [{"k": "an", "typ": "an", "name": "An"}, {"k": "rolle", "typ": "rolle", "name": "Rolle nach dem Akzeptieren"},
                {"k": "rolle_weg", "typ": "rolle", "name": "Rolle dabei wegnehmen (optional, z. B. „Neu“)"},
                {"k": "antwort", "typ": "text", "name": "Antwort an die Person", "std": "Danke! Du hast jetzt Zugang. 🎉"}]},
    {"id": "willkommen_dm", "name": "Willkommens-DM", "icon": "✉️", "paket": "Allgemein", "braucht": ["mitglieder"], "rechte": [],
     "text": "Neue Mitglieder bekommen eine persönliche Nachricht.",
     "felder": [{"k": "an", "typ": "an", "name": "An"},
                {"k": "text", "typ": "textarea", "name": "Text", "std": "Hi {name}, willkommen auf **{server}**! Schau zuerst in die Regeln. Bei Fragen hilft dir der Support. 🙂"}]},
    {"id": "geburtstage", "name": "Geburtstage", "icon": "🎂", "paket": "Allgemein", "braucht": [], "rechte": ["send_messages", "manage_roles"],
     "text": "/geburtstag TT.MM speichert den Geburtstag. Am Tag gratuliert der Bot und gibt (optional) eine Rolle für den Tag.",
     "felder": [{"k": "an", "typ": "an", "name": "An"}, {"k": "kanal", "typ": "kanal", "name": "Kanal"},
                {"k": "text", "typ": "textarea", "name": "Text", "std": "🎂 Alles Gute zum Geburtstag, {erwaehnung}! 🎉"},
                {"k": "rolle", "typ": "rolle", "name": "Geburtstags-Rolle (für den Tag)"}, {"k": "uhrzeit", "typ": "zeit", "name": "Uhrzeit", "std": "09:00"}]},
    {"id": "boost", "name": "Boost-Danke", "icon": "💎", "paket": "Allgemein", "braucht": ["mitglieder"], "rechte": ["send_messages"],
     "text": "Bedankt sich, wenn jemand den Server boostet.",
     "felder": [{"k": "an", "typ": "an", "name": "An"}, {"k": "kanal", "typ": "kanal", "name": "Kanal"},
                {"k": "text", "typ": "textarea", "name": "Text", "std": "💎 Danke fürs Boosten, {erwaehnung}! Ihr seid super."}]},
    {"id": "auto_reaktion", "name": "Auto-Reaktion", "icon": "👍", "paket": "Allgemein", "braucht": [], "rechte": ["add_reactions"],
     "text": "Reagiert automatisch auf jede Nachricht in bestimmten Kanälen (z. B. Vorschläge 👍 👎).",
     "felder": [{"k": "an", "typ": "an", "name": "An"},
                {"k": "liste", "typ": "liste", "name": "Kanal = Emojis", "std": [], "hilfe": "Je Zeile: #vorschlaege = 👍 👎"}]},
    {"id": "nur_medien", "name": "Nur-Medien-Kanäle", "icon": "🖼️", "paket": "Allgemein", "braucht": ["nachrichten"], "rechte": ["manage_messages"],
     "text": "In diesen Kanälen bleiben nur Bilder/Videos (und optional Links). Reiner Text wird gelöscht, die Person bekommt einen Hinweis.",
     "felder": [{"k": "an", "typ": "an", "name": "An"}, {"k": "kanaele", "typ": "kanaele", "name": "Kanäle"},
                {"k": "links", "typ": "an", "name": "Links sind auch ok", "std": True},
                {"k": "hinweis", "typ": "text", "name": "Hinweis (DM)", "std": "In #{kanal} bitte nur Bilder oder Videos posten. 🙂"}]},
    {"id": "auto_loeschen", "name": "Auto-Löschen", "icon": "🧹", "paket": "Allgemein", "braucht": [], "rechte": ["manage_messages", "read_message_history"],
     "text": "Löscht Nachrichten in Kanälen nach X Stunden (angepinnte bleiben).",
     "felder": [{"k": "an", "typ": "an", "name": "An"},
                {"k": "liste", "typ": "liste", "name": "Kanal = Stunden", "std": [], "hilfe": "Je Zeile: #bot-befehle = 24"}]},
    {"id": "inaktiv", "name": "Inaktiv-Rolle", "icon": "💤", "paket": "Allgemein", "braucht": ["mitglieder"], "rechte": ["manage_roles"],
     "text": "Wer X Tage nichts geschrieben hat und in keinem Sprachkanal war, bekommt eine Rolle. Wieder aktiv = Rolle weg.",
     "felder": [{"k": "an", "typ": "an", "name": "An"}, {"k": "rolle", "typ": "rolle", "name": "Rolle"},
                {"k": "tage", "typ": "zahl", "name": "Tage", "std": 30, "min": 1, "max": 365}]},
])
DCA_BEREICHE.update({f["id"]: f for f in DCA_FORM})
DCA_AKTIONEN.extend([
    {"id": "verifizierung_knopf", "name": "Regeln-Knopf posten", "icon": "✅", "paket": "Allgemein", "rechte": ["send_messages"],
     "felder": [{"k": "kanal", "typ": "kanal", "name": "Kanal (z. B. #regeln)", "pflicht": True},
                {"k": "text", "typ": "textarea", "name": "Regeln / Text", "std": "📜 **Regeln**\n1. Seid nett zueinander.\n2. Kein Spam.\n\nTippe auf den Knopf, wenn du einverstanden bist."}]},
    {"id": "regel_knopf", "name": "Knopf für eigene Automatisierung", "icon": "🧩", "paket": "Eigene", "rechte": ["send_messages"],
     "felder": [{"k": "kanal", "typ": "kanal", "name": "Kanal", "pflicht": True}, {"k": "regel", "typ": "text", "name": "Automatisierung (Name)", "pflicht": True},
                {"k": "text", "typ": "textarea", "name": "Text über dem Knopf", "std": "Tippe auf den Knopf:"},
                {"k": "knopf", "typ": "text", "name": "Knopf-Beschriftung", "std": "Los"}]},
])
DCA_AKT.update({a["id"]: a for a in DCA_AKTIONEN})
DCA_RECHT_NAMEN.update({"create_public_threads": "Öffentliche Threads erstellen", "manage_threads": "Threads verwalten", "manage_messages": "Nachrichten verwalten",
                        "add_reactions": "Reaktionen hinzufügen", "read_message_history": "Nachrichtenverlauf lesen"})
DC_PERMS |= sum(1 << x for x in (6, 13, 16, 34, 35))  # Reaktionen, Nachrichten verwalten, Verlauf, Threads verwalten/erstellen

# ---------------- Baukasten: Auslöser (wenn), Bedingungen (und), Aktionen (dann) ----------------
DCR_WENN = [
    {"id": "nachricht", "name": "Jemand schreibt …", "icon": "💬", "braucht": ["nachrichten"],
     "felder": [{"k": "modus", "typ": "auswahl", "name": "Wie", "std": "enthaelt",
                 "optionen": {"enthaelt": "enthält eines der Wörter", "beginnt": "beginnt mit", "genau": "ist genau", "regex": "Muster (Regex)", "immer": "jede Nachricht"}},
                {"k": "muster", "typ": "text", "name": "Wörter / Text (mit Komma trennen)"},
                {"k": "kanaele", "typ": "kanaele", "name": "Nur in Kanälen (leer = überall)"}]},
    {"id": "befehl", "name": "Befehl !…", "icon": "❗", "braucht": [],
     "felder": [{"k": "wort", "typ": "text", "name": "Befehl ohne Zeichen (z. B. regeln → !regeln)", "pflicht": True}]},
    {"id": "beitritt", "name": "Jemand tritt dem Server bei", "icon": "👋", "braucht": ["mitglieder"], "felder": []},
    {"id": "austritt", "name": "Jemand verlässt den Server", "icon": "🚪", "braucht": ["mitglieder"], "felder": []},
    {"id": "reaktion", "name": "Jemand reagiert mit …", "icon": "😀", "braucht": [],
     "felder": [{"k": "emoji", "typ": "text", "name": "Emoji", "std": "✅"}, {"k": "nachricht", "typ": "text", "name": "Nur auf diese Nachricht (Link/ID, optional)"},
                {"k": "kanal", "typ": "kanal", "name": "Nur in Kanal (optional)"}, {"k": "weg", "typ": "an", "name": "Reaktion wieder weg = Rückgängig (Rollen)"}]},
    {"id": "rolle", "name": "Jemand bekommt/verliert eine Rolle", "icon": "🏷️", "braucht": ["mitglieder"],
     "felder": [{"k": "rolle", "typ": "rolle", "name": "Rolle", "pflicht": True},
                {"k": "richtung", "typ": "auswahl", "name": "Wann", "std": "bekommt", "optionen": {"bekommt": "bekommt sie", "verliert": "verliert sie"}}]},
    {"id": "sprache", "name": "Sprachkanal betreten/verlassen", "icon": "🔊", "braucht": [],
     "felder": [{"k": "richtung", "typ": "auswahl", "name": "Wann", "std": "rein", "optionen": {"rein": "betritt", "raus": "verlässt"}},
                {"k": "kanal", "typ": "sprachkanal", "name": "Sprachkanal (leer = jeder)"}]},
    {"id": "zeit", "name": "Zu einer Uhrzeit", "icon": "⏰", "braucht": [],
     "felder": [{"k": "uhrzeit", "typ": "zeit", "name": "Uhrzeit", "std": "20:00"}, {"k": "tage", "typ": "text", "name": "Tage (leer = täglich)", "hilfe": "z. B. Mo-Fr oder Sa,So"}]},
    {"id": "boost", "name": "Jemand boostet den Server", "icon": "💎", "braucht": ["mitglieder"], "felder": []},
    {"id": "ticket", "name": "Ticket geöffnet/geschlossen", "icon": "🎫", "braucht": [],
     "felder": [{"k": "richtung", "typ": "auswahl", "name": "Wann", "std": "auf", "optionen": {"auf": "geöffnet", "zu": "geschlossen"}}]},
    {"id": "knopf", "name": "Jemand drückt den Knopf", "icon": "🔘", "braucht": [], "felder": [],
     "hilfe": "Den Knopf postest du mit der Einmal-Aktion „Knopf für eigene Automatisierung“."},
    {"id": "jarvis", "name": "Ich sage zu Jarvis …", "icon": "🗣️", "braucht": [],
     "felder": [{"k": "satz", "typ": "text", "name": "Satz (z. B. „Discord Feierabend“)", "pflicht": True}]},
]
DCR_UND = [
    {"id": "kanal", "name": "Im Kanal", "felder": [{"k": "kanaele", "typ": "kanaele", "name": "Kanäle"}]},
    {"id": "nicht_kanal", "name": "Nicht im Kanal", "felder": [{"k": "kanaele", "typ": "kanaele", "name": "Kanäle"}]},
    {"id": "hat_rolle", "name": "Person hat Rolle", "felder": [{"k": "rolle", "typ": "rolle", "name": "Rolle"}]},
    {"id": "nicht_rolle", "name": "Person hat Rolle nicht", "felder": [{"k": "rolle", "typ": "rolle", "name": "Rolle"}]},
    {"id": "zeit", "name": "Uhrzeit zwischen", "felder": [{"k": "von", "typ": "zeit", "name": "von", "std": "09:00"}, {"k": "bis", "typ": "zeit", "name": "bis", "std": "18:00"}]},
    {"id": "tage", "name": "An Tagen", "felder": [{"k": "tage", "typ": "text", "name": "Tage", "std": "Mo-Fr"}]},
    {"id": "verknuepft", "name": "Mit devsven.de verknüpft", "felder": [{"k": "ja", "typ": "auswahl", "name": "", "std": "ja", "optionen": {"ja": "ja", "nein": "nein"}}]},
    {"id": "neues_konto", "name": "Discord-Konto jünger als", "felder": [{"k": "tage", "typ": "zahl", "name": "Tage", "std": 7, "min": 1, "max": 3650}]},
    {"id": "zufall", "name": "Mit Wahrscheinlichkeit", "felder": [{"k": "prozent", "typ": "zahl", "name": "%", "std": 50, "min": 1, "max": 100}]},
]
DCR_DANN = [
    {"id": "antworten", "name": "Antworten", "icon": "↩️", "felder": [{"k": "text", "typ": "textarea", "name": "Text", "pflicht": True}]},
    {"id": "nachricht", "name": "Nachricht in Kanal", "icon": "💬",
     "felder": [{"k": "kanal", "typ": "kanal", "name": "Kanal", "pflicht": True}, {"k": "text", "typ": "textarea", "name": "Text", "pflicht": True},
                {"k": "titel", "typ": "text", "name": "Titel (macht eine Karte)"}]},
    {"id": "dm", "name": "Private Nachricht an die Person", "icon": "✉️", "felder": [{"k": "text", "typ": "textarea", "name": "Text", "pflicht": True}]},
    {"id": "ki", "name": "KI antwortet", "icon": "🤖", "felder": [{"k": "anweisung", "typ": "textarea", "name": "Anweisung/Wissen für die KI", "std": "Antworte kurz und freundlich."}]},
    {"id": "reagieren", "name": "Mit Emoji reagieren", "icon": "😀", "felder": [{"k": "emoji", "typ": "text", "name": "Emoji(s)", "std": "👍"}]},
    {"id": "rolle_geben", "name": "Rolle geben", "icon": "➕", "felder": [{"k": "rolle", "typ": "rolle", "name": "Rolle", "pflicht": True},
                                                                       {"k": "dauer", "typ": "text", "name": "Für (optional, z. B. 1h, 7d)"}]},
    {"id": "rolle_nehmen", "name": "Rolle nehmen", "icon": "➖", "felder": [{"k": "rolle", "typ": "rolle", "name": "Rolle", "pflicht": True}]},
    {"id": "thread", "name": "Thread erstellen", "icon": "🧵", "felder": [{"k": "name", "typ": "text", "name": "Name", "std": "{name}: {titel}"}]},
    {"id": "loeschen", "name": "Nachricht löschen", "icon": "🗑️", "felder": []},
    {"id": "timeout", "name": "Timeout", "icon": "⏳", "felder": [{"k": "dauer", "typ": "text", "name": "Dauer", "std": "10m"}, {"k": "grund", "typ": "text", "name": "Grund", "std": "Automatisierung"}]},
    {"id": "ticket", "name": "Ticket öffnen", "icon": "🎫", "felder": [{"k": "art", "typ": "text", "name": "Ticket-Art", "std": "Frage"}]},
    {"id": "team", "name": "Team rufen", "icon": "🙋", "felder": [{"k": "rolle", "typ": "rolle", "name": "Team-Rolle"}, {"k": "text", "typ": "text", "name": "Text", "std": "Hier braucht jemand Hilfe."}]},
    {"id": "musik", "name": "Musik spielen", "icon": "🎶", "felder": [{"k": "suche", "typ": "text", "name": "Lied/Playlist", "pflicht": True},
                                                                   {"k": "kanal", "typ": "sprachkanal", "name": "Sprachkanal (leer = wo die Person ist)"}]},
    {"id": "spitzname", "name": "Spitzname setzen", "icon": "🪪", "felder": [{"k": "name", "typ": "text", "name": "Name", "std": "{name}"}]},
    {"id": "push", "name": "Push an mich (Jarvis-App)", "icon": "📲", "felder": [{"k": "text", "typ": "text", "name": "Text", "std": "{name} auf {server}: {text}"}]},
    {"id": "protokoll", "name": "Ins Protokoll schreiben", "icon": "📜", "felder": [{"k": "text", "typ": "text", "name": "Text", "std": "{name}: {text}"}]},
    {"id": "warten", "name": "Warten", "icon": "⏱️", "felder": [{"k": "sekunden", "typ": "zahl", "name": "Sekunden", "std": 5, "min": 1, "max": 3600}]},
]
DCR_W = {x["id"]: x for x in DCR_WENN}
DCR_U = {x["id"]: x for x in DCR_UND}
DCR_D = {x["id"]: x for x in DCR_DANN}
DCR_PLATZHALTER = "{name}, {erwaehnung}, {server}, {kanal}, {text}, {titel}, {rolle}, {emoji}, {datum}, {uhrzeit}"


def _dcr_teil(x: dict, katalog: dict) -> dict | None:
    if not isinstance(x, dict):
        return None
    art = str(x.get("art") or "")
    if art not in katalog:
        return None
    out = {"art": art}
    for f in katalog[art]["felder"]:
        if f["k"] in x:
            out[f["k"]] = _dca_wert(f, x[f["k"]])
        else:
            out[f["k"]] = _dca_wert(f, f.get("std", False if f["typ"] == "an" else ([] if f["typ"] in ("liste", "rollen", "kanaele") else "")))
    return out


def _dcr_clean(r: dict) -> dict | None:
    if not isinstance(r, dict):
        return None
    wenn = _dcr_teil(r.get("wenn") or {}, DCR_W)
    dann = [d for d in (_dcr_teil(x, DCR_D) for x in (r.get("dann") or [])) if d][:12]
    if not wenn or not dann:
        return None
    rid = str(r.get("id") or "") or "r" + _secrets_hex(4)
    return {"id": _re.sub(r"[^\w-]", "", rid)[:20] or "r" + _secrets_hex(4), "name": str(r.get("name") or DCR_W[wenn["art"]]["name"]).strip()[:80],
            "an": r.get("an", True) not in (False, 0, "0", "aus", "false"), "wenn": wenn,
            "und": [u for u in (_dcr_teil(x, DCR_U) for x in (r.get("und") or [])) if u][:8], "dann": dann,
            "abklingzeit": max(0, min(86400, int(float(r.get("abklingzeit") or 0)))), "von": str(r.get("von") or "")[:64],
            "geaendert": float(r.get("geaendert") or time.time())}


def _secrets_hex(n: int) -> str:
    import secrets  # noqa: PLC0415
    return secrets.token_hex(n)


_dcx_prev_cfg = _dca_cfg


def _dca_cfg(b: dict) -> dict:  # noqa: F811 - + Liste der eigenen Automatisierungen
    out = _dcx_prev_cfg(b)
    raw = b.get("auto") if isinstance(b.get("auto"), dict) else {}
    rl = ((raw.get("regeln") or {}).get("liste") if isinstance(raw.get("regeln"), dict) else None) or []
    out["regeln"]["liste"] = [x for x in (_dcr_clean(r) for r in rl) if x][:60]
    return out


def _dcr_liste(b: dict) -> list[dict]:
    c = _dca_cfg(b)["regeln"]
    return c["liste"] if c["an"] else []


def _dcr_speichern(b: dict, liste: list[dict], quelle: str = "jarvis") -> None:
    bl = _dc_bots()
    x = next((y for y in bl if y["id"] == b["id"]), None)
    if not x:
        raise RuntimeError("Bot nicht gefunden.")
    cfg = _dca_cfg(x)
    cfg["regeln"]["liste"] = liste[:60]
    x["auto"] = cfg
    x["geaendert"] = time.time()
    x["quelle"] = quelle
    _dc_save_bots(bl)


def _dcr_name(b: dict | None, v) -> str:
    """ID von Rolle/Kanal → Name (wenn der Bot online ist), sonst wie eingegeben."""
    v = str(v or "")
    if not b or not _re.fullmatch(r"\d{15,22}", v):
        return v
    cl = (_dc_run.get(b["id"]) or {}).get("client")
    for g in (cl.guilds if cl and _dc_status(b["id"]) == "online" else []):
        try:
            r = g.get_role(int(v))
            if r:
                return "@" + r.name
            c = g.get_channel(int(v))
            if c:
                return ("🔊 " if hasattr(c, "voice_states") and not hasattr(c, "topic") else "#") + c.name
        except Exception:  # noqa: BLE001
            pass
    return v


def dcr_text(r: dict, b: dict | None = None) -> str:
    """Eine Regel als lesbarer Satz (Fenster, devsven.de, Sprache)."""
    w = r["wenn"]
    n = lambda v: _dcr_name(b, v)  # noqa: E731
    wt = {"nachricht": lambda: ("jemand schreibt" if w.get("modus") == "immer" else f"jemand schreibt „{w.get('muster')}“")
                               + (f" in {', '.join(n(k) for k in w.get('kanaele') or [])}" if w.get("kanaele") else ""),
          "befehl": lambda: f"jemand !{w.get('wort')} schreibt", "reaktion": lambda: f"jemand mit {w.get('emoji')} reagiert",
          "rolle": lambda: f"jemand die Rolle {n(w.get('rolle'))} {'bekommt' if w.get('richtung') != 'verliert' else 'verliert'}",
          "sprache": lambda: f"jemand {n(w.get('kanal')) or 'einen Sprachkanal'} {'betritt' if w.get('richtung') != 'raus' else 'verlässt'}",
          "zeit": lambda: f"es {w.get('uhrzeit')} Uhr ist" + (f" ({w.get('tage')})" if w.get("tage") else ""),
          "ticket": lambda: "ein Ticket " + ("geöffnet" if w.get("richtung") != "zu" else "geschlossen") + " wird",
          "jarvis": lambda: f"ich zu Jarvis „{w.get('satz')}“ sage"}.get(w["art"], lambda: DCR_W[w["art"]]["name"][0].lower() + DCR_W[w["art"]]["name"][1:])()

    def ut(u: dict) -> str:
        a = u["art"]
        return {"kanal": lambda: "in " + ", ".join(n(k) for k in u.get("kanaele") or []), "nicht_kanal": lambda: "nicht in " + ", ".join(n(k) for k in u.get("kanaele") or []),
                "hat_rolle": lambda: f"die Person {n(u.get('rolle'))} hat", "nicht_rolle": lambda: f"die Person {n(u.get('rolle'))} nicht hat",
                "zeit": lambda: f"zwischen {u.get('von')} und {u.get('bis')} Uhr", "tage": lambda: f"an {u.get('tage')}",
                "verknuepft": lambda: "mit devsven.de verknüpft" if u.get("ja") != "nein" else "nicht mit devsven.de verknüpft",
                "neues_konto": lambda: f"Konto jünger als {u.get('tage')} Tage", "zufall": lambda: f"mit {u.get('prozent')} % Chance"}.get(a, lambda: DCR_U[a]["name"].lower())()

    def dt_(d: dict) -> str:
        wert = d.get("text") or d.get("emoji") or d.get("suche") or d.get("anweisung") or ""
        ziel = n(d.get("rolle") or d.get("kanal") or "")
        return DCR_D[d["art"]]["name"].lower() + (f" {ziel}" if ziel else "") + (f" „{str(wert)[:40]}“" if wert else "")
    und = " und ".join(ut(u) for u in r.get("und") or [])
    return f"Wenn {wt}{' und ' + und if und else ''}, dann {', '.join(dt_(d) for d in r['dann'])}."


def _dcr_zeit_in(s: str, now: _dt.datetime) -> bool:
    m = _re.match(r"^\s*(\d{1,2})[:.](\d{2})\s*$", str(s or ""))
    return bool(m) and (now.hour, now.minute) >= (int(m.group(1)), int(m.group(2)))


def _dcx_tage_ok(spec: str, wd: int) -> bool:
    """„Mo-Fr“, „Sa,So“, „Di“ → Wochentag drin? Leer = jeder Tag."""
    s = _re.sub(r"[^a-z,\-]", "", _norm_de(str(spec or "")).lower().replace(";", ",").replace(" bis ", "-"))
    if not s:
        return True
    for teil in s.replace(";", ",").split(","):
        if "-" in teil:
            a, z = teil.split("-", 1)
            a, z = _DCX_TAGE.get(a[:2]), _DCX_TAGE.get(z[:2])
            if a is not None and z is not None and (a <= wd <= z if a <= z else (wd >= a or wd <= z)):
                return True
        elif _DCX_TAGE.get(teil[:2]) == wd:
            return True
    return False


def _dcx_offen_jetzt(zeiten: str, now: _dt.datetime) -> bool:
    """„Mo-Fr 09:00-18:00; Sa 10:00-14:00“ → gerade geöffnet?"""
    for teil in _re.split(r"[;\n]", str(zeiten or "")):
        m = _re.match(r"^\s*([A-Za-zäÄ ,\-]*?)\s*(\d{1,2})[:.](\d{2})\s*-\s*(\d{1,2})[:.](\d{2})\s*$", teil)
        if not m:
            continue
        if not _dcx_tage_ok(m.group(1), now.weekday()):
            continue
        a, z = (int(m.group(2)), int(m.group(3))), (int(m.group(4)), int(m.group(5)))
        if a <= (now.hour, now.minute) < z:
            return True
    return False


def _dcr_und_ok(b: dict, und: list, ctx: dict) -> bool:
    now = _dca_now()
    mem, ch = ctx.get("member"), ctx.get("ch")
    rids = {str(r.id) for r in (getattr(mem, "roles", None) or [])}
    rnames = {_pc_norm(r.name) for r in (getattr(mem, "roles", None) or [])}

    def hat(ref: str) -> bool:
        return bool(ref) and (str(ref) in rids or _pc_norm(str(ref).lstrip("@")) in rnames)
    for u in und or []:
        a = u["art"]
        if a == "kanal" and u["kanaele"] and not _dcr_ch_ok(u["kanaele"], ch):
            return False
        if a == "nicht_kanal" and u["kanaele"] and _dcr_ch_ok(u["kanaele"], ch):
            return False
        if a == "hat_rolle" and not hat(u["rolle"]):
            return False
        if a == "nicht_rolle" and hat(u["rolle"]):
            return False
        if a == "zeit":
            v, z = u["von"], u["bis"]
            ok = _dcr_zeit_in(v, now) and not _dcr_zeit_in(z, now) if v <= z else _dcr_zeit_in(v, now) or not _dcr_zeit_in(z, now)
            if not ok:
                return False
        if a == "tage" and not _dcx_tage_ok(u["tage"], now.weekday()):
            return False
        if a == "verknuepft" and (str(getattr(mem, "id", "")) in _dc_links()) != (u.get("ja", "ja") != "nein"):
            return False
        if a == "neues_konto":
            ca = getattr(mem, "created_at", None)
            if not ca or (_dt.datetime.now(_dt.timezone.utc) - ca).days >= int(u["tage"]):
                return False
        if a == "zufall" and _dca_rnd.randint(1, 100) > int(u["prozent"]):
            return False
    return True


def _dcr_fmt(text: str, ctx: dict) -> str:
    mem, g, ch, msg = ctx.get("member"), ctx.get("g"), ctx.get("ch"), ctx.get("msg")
    inhalt = ctx.get("text") if ctx.get("text") is not None else (getattr(msg, "content", "") or "")
    now = _dca_now()
    werte = {"name": getattr(mem, "display_name", "") or getattr(mem, "name", "") or "", "erwaehnung": getattr(mem, "mention", "") or "",
             "server": getattr(g, "name", "") or "", "kanal": getattr(ch, "name", "") or "", "text": inhalt[:500], "titel": " ".join(inhalt.split()[:8])[:80],
             "rolle": ctx.get("rolle") or "", "emoji": ctx.get("emoji") or "", "datum": now.strftime("%d.%m.%Y"), "uhrzeit": now.strftime("%H:%M"),
             "zeiten": ctx.get("zeiten") or ""}
    out = str(text or "")
    for k, v in werte.items():
        out = out.replace("{" + k + "}", str(v))
    return out[:1990]


_dcr_cd: dict = {}   # (rid, uid) -> letzte Ausführung (Abklingzeit)


def _dcr_stat(rid: str, fehler: str = "") -> None:
    st = _kv_get("dcx_regel_stats", {}) or {}
    s = st.setdefault(rid, {"n": 0})
    s["n"] = int(s.get("n", 0)) + 1
    s["t"] = time.time()
    s["fehler"] = fehler[:200]
    _kv_set("dcx_regel_stats", st)


async def dcr_ausfuehren(b: dict, r: dict, ctx: dict, test: bool = False) -> dict:
    """Aktionen einer Regel nacheinander. Jede Aktion für sich: ein Fehler stoppt nicht die nächste."""
    discord = _dc_lib()
    mem, g, ch, msg = ctx.get("member"), ctx.get("g"), ctx.get("ch"), ctx.get("msg")
    uid = str(getattr(mem, "id", "") or "")
    if r.get("abklingzeit") and uid and not test:
        k = (r["id"], uid)
        if time.time() - _dcr_cd.get(k, 0) < r["abklingzeit"]:
            return {"ok": False, "meldung": "Abklingzeit läuft."}
        _dcr_cd[k] = time.time()
    if not test and not _dcr_und_ok(b, r.get("und") or [], ctx):
        return {"ok": False, "meldung": "Bedingungen passen nicht."}
    fehler, gemacht = [], []
    am = discord.AllowedMentions(everyone=False, roles=True, users=True)
    for d in r["dann"]:
        a = d["art"]
        try:
            if a == "warten":
                await asyncio.sleep(min(int(d["sekunden"]), 3600))
            elif a == "antworten":
                if msg is not None:
                    await msg.reply(_dcr_fmt(d["text"], ctx), mention_author=False, allowed_mentions=am)
                elif ctx.get("inter") is not None:
                    i = ctx["inter"]
                    if i.response.is_done():
                        await i.followup.send(_dcr_fmt(d["text"], ctx), ephemeral=True)
                    else:
                        await i.response.send_message(_dcr_fmt(d["text"], ctx), ephemeral=True)
                elif ch is not None and hasattr(ch, "send"):
                    await ch.send(_dcr_fmt(d["text"], ctx), allowed_mentions=am)
            elif a == "nachricht":
                zch = _dca_ch(g, d["kanal"]) if g is not None else None
                if zch is None and ctx.get("cl") is not None:
                    zch = next((x for x in (_dca_ch(gg, d["kanal"]) for gg in ctx["cl"].guilds) if x), None)
                if not zch:
                    raise RuntimeError(f"Kanal {d['kanal']} fehlt")
                await _dca_post(zch, _dcr_fmt(d["text"], ctx), _dcr_fmt(d.get("titel") or "", ctx))
            elif a == "dm":
                ziel = mem
                if ziel is None and _dc_owners() and ctx.get("cl") is not None:
                    ziel = await ctx["cl"].fetch_user(int(_dc_owners()[0]["id"]))
                if ziel is None:
                    raise RuntimeError("keine Person")
                await ziel.send(_dcr_fmt(d["text"], ctx))
            elif a == "ki":
                frage = ctx.get("text") if ctx.get("text") is not None else (getattr(msg, "content", "") or "")
                ans = await _dcx_ki(b, g, frage or "Hallo", _dcr_fmt(d["anweisung"], ctx))
                if msg is not None:
                    for i, part in enumerate(_dc_split(ans)):
                        await (msg.reply(part, mention_author=False) if i == 0 else msg.channel.send(part))
                elif ch is not None:
                    await ch.send(ans[:1990])
            elif a == "reagieren":
                if msg is None:
                    raise RuntimeError("keine Nachricht zum Reagieren")
                for e in str(d["emoji"]).split()[:10]:
                    await msg.add_reaction(e)
            elif a in ("rolle_geben", "rolle_nehmen"):
                rr = _dca_rolle(g, d["rolle"])
                if not rr or mem is None or not hasattr(mem, "add_roles"):
                    raise RuntimeError(f"Rolle {d['rolle']} oder Person fehlt")
                if a == "rolle_geben":
                    if (d.get("dauer") or "").strip():
                        await dca_rolle_temp(b, str(g.id), str(mem.id), str(rr.id), d["dauer"], "Automatisierung " + r["name"])
                    else:
                        await mem.add_roles(rr, reason="Automatisierung " + r["name"])
                else:
                    await mem.remove_roles(rr, reason="Automatisierung " + r["name"])
            elif a == "thread":
                if msg is None or not hasattr(msg, "create_thread"):
                    raise RuntimeError("Thread geht nur bei einer Nachricht")
                await msg.create_thread(name=_dcr_fmt(d["name"], ctx)[:95] or "Thread", auto_archive_duration=1440)
            elif a == "loeschen":
                if msg is not None:
                    await msg.delete()
            elif a == "timeout":
                if mem is None:
                    raise RuntimeError("keine Person")
                await dca_mod(b, g, "timeout", str(mem.id), d["dauer"], _dcr_fmt(d["grund"], ctx), "Automatisierung " + r["name"])
            elif a == "ticket":
                if mem is None or g is None:
                    raise RuntimeError("keine Person")
                await _dcx_ticket_fuer(b, g, mem, d["art"] or "Frage")
            elif a == "team":
                rr = _dca_rolle(g, d["rolle"]) or _dca_rolle(g, _dca_cfg(b)["support"]["team"])
                ziel = ch if ch is not None and hasattr(ch, "send") else None
                if ziel is None:
                    raise RuntimeError("kein Kanal")
                await ziel.send(f"🙋 {rr.mention + ' ' if rr else ''}{_dcr_fmt(d['text'], ctx)}", allowed_mentions=am)
            elif a == "musik":
                vk = d.get("kanal") or (str(mem.voice.channel.id) if getattr(getattr(mem, "voice", None), "channel", None) else "")
                if not vk:
                    raise RuntimeError("kein Sprachkanal")
                await dc_play(_dcr_fmt(d["suche"], ctx), b["id"], str(getattr(g, "id", "") or ""), vk, "Automatisierung")
            elif a == "spitzname":
                if mem is None or not hasattr(mem, "edit"):
                    raise RuntimeError("keine Person")
                await mem.edit(nick=_dcr_fmt(d["name"], ctx)[:32], reason="Automatisierung " + r["name"])
            elif a == "push":
                push_app(_dcr_fmt(d["text"], ctx)[:300], f"Discord · {r['name']}", kind="discord")
            elif a == "protokoll":
                _dca_log(b, g, "moderation", f"🧩 {r['name']}: {_dcr_fmt(d['text'], ctx)}", getattr(mem, "display_name", ""), getattr(mem, "id", ""))
            gemacht.append(DCR_D[a]["name"])
        except Exception as exc:  # noqa: BLE001
            fehler.append(f"{DCR_D[a]['name']}: {str(exc)[:120]}")
    _dcr_stat(r["id"], "; ".join(fehler))
    if fehler:
        print(f"[Discord] Automatisierung {r['name']}: {fehler}", flush=True)
    return {"ok": not fehler, "meldung": f"„{r['name']}“ ausgeführt" + (f": {', '.join(gemacht)}" if gemacht else "") + (f". Fehler: {'; '.join(fehler)}" if fehler else ".")}


def _dcr_passend(b: dict, art: str):
    return [r for r in _dcr_liste(b) if r["an"] and r["wenn"]["art"] == art]


def _dcr_nachricht_passt(w: dict, text: str) -> bool:
    t = text or ""
    m = w.get("modus") or "enthaelt"
    mu = str(w.get("muster") or "")
    if m == "immer":
        return True
    if not mu.strip():
        return False
    if m == "regex":
        try:
            return bool(_re.search(mu[:200], t[:2000], _re.I))
        except _re.error:
            return False
    nt = _pc_norm(t)
    if m == "genau":
        return nt == _pc_norm(mu)
    if m == "beginnt":
        return nt.startswith(_pc_norm(mu))
    return any(w_ and _re.search(r"(?<!\w)" + _re.escape(w_) + r"(?!\w)", nt) for w_ in (_pc_norm(x) for x in mu.split(",")))


def _dcr_ch_ok(kanaele, ch) -> bool:
    if not kanaele:
        return True
    ids = {str(getattr(ch, "id", ""))}
    if getattr(ch, "parent", None) is not None:
        ids.add(str(ch.parent.id))
    return bool(ids & set(map(str, kanaele))) or any(_pc_norm(str(k).lstrip("#")) == _pc_norm(getattr(ch, "name", "")) for k in kanaele)


async def _dcr_feuern(b, regeln, ctx) -> bool:
    los = False
    for r in regeln:
        if not _dcr_und_ok(b, r.get("und") or [], ctx):
            continue
        los = True
        _dca_task(dcr_ausfuehren(b, r, ctx))
    return los


# ---------------- KI für Support ----------------
async def _dcx_ki(b: dict, g, frage: str, wissen: str, unsicher_zeichen: bool = False) -> str:
    if not b.get("jarvis", True):
        return "Die KI ist bei diesem Bot ausgeschaltet. Das Team meldet sich."
    faq = "\n".join(_dca_cfg(b)["faq"]["eintraege"])
    sys_ = (f"Du bist der Support-Assistent auf dem Discord-Server „{getattr(g, 'name', '')}“. Antworte kurz, freundlich und in der Sprache der Frage. "
            "Nutze nur das folgende Wissen und allgemeines Wissen. Erfinde keine Preise, Termine oder Zusagen. Keine privaten Daten.\n"
            f"WISSEN:\n{(wissen or '')[:6000]}\nFAQ:\n{faq[:3000]}")
    if unsicher_zeichen:
        sys_ += "\nWenn du die Antwort nicht sicher weißt oder ein Mensch nötig ist, beginne deine Antwort genau mit [TEAM] und sag, dass sich das Team meldet."
    try:
        a = await ai_chat([{"role": "system", "content": sys_}, {"role": "user", "content": str(frage)[:3000]}], 600, 0.3)
        return ((a or {}).get("text") or "").strip() or "[TEAM] Das Team meldet sich gleich."
    except Exception as exc:  # noqa: BLE001
        print(f"[Discord] Support-KI: {exc!r}", flush=True)
        return "[TEAM] Das Team meldet sich gleich."


# ---------------- Support-Kanäle: Thread, KI, Knöpfe, Erinnerung ----------------
def _dcx_offen() -> dict:
    o = _kv_get("dcx_offen", {}) or {}
    return o if isinstance(o, dict) else {}


def _dcx_offen_set(o: dict) -> None:
    if len(o) > 400:
        for k in sorted(o, key=lambda k: o[k].get("t", 0))[:len(o) - 400]:
            o.pop(k, None)
    _kv_set("dcx_offen", o)


def _dcx_knoepfe(tid: str):
    discord = _dc_lib()
    v = discord.ui.View(timeout=None)
    v.add_item(discord.ui.Button(custom_id=f"dca:sp:ok:{tid}", label="Gelöst", emoji="✅", style=discord.ButtonStyle.success))
    v.add_item(discord.ui.Button(custom_id=f"dca:sp:mensch:{tid}", label="Mensch bitte", emoji="🙋", style=discord.ButtonStyle.secondary))
    return v


async def _dcx_team_rufen(b, g, ziel, wer: str, grund: str) -> None:
    c = _dca_cfg(b)["support"]
    team = _dca_rolle(g, c["team"])
    discord = _dc_lib()
    try:
        await ziel.send(f"🙋 {team.mention + ' ' if team else ''}{grund}", allowed_mentions=discord.AllowedMentions(roles=True))
    except Exception as exc:  # noqa: BLE001
        print(f"[Discord] Team rufen: {exc!r}", flush=True)
    mk = _dca_ch(g, c["meldekanal"])
    if mk and mk != ziel:
        try:
            await mk.send(f"🙋 {grund} → {getattr(ziel, 'mention', '')}")
        except Exception:  # noqa: BLE001
            pass
    _dca_log(b, g, "tickets", f"Support: {grund} ({getattr(ziel, 'mention', '')})", wer, posten=False)


async def _dcx_support(b, cl, msg) -> bool:
    c = _dca_cfg(b)["support"]
    ch = msg.channel
    o = _dcx_offen()
    # Antwort in einem offenen Support-Thread: Mensch (nicht die fragende Person) hat geantwortet → nicht mehr offen
    k = str(ch.id)
    if k in o:
        if str(msg.author.id) != o[k].get("uid"):
            o[k]["beantwortet"] = time.time()
            _dcx_offen_set(o)
        return False
    if not c["an"] or not c["kanaele"] or not _dcr_ch_ok(c["kanaele"], ch) or getattr(ch, "parent", None) is not None:
        return False
    text = (msg.content or "").strip()
    if not text and not msg.attachments:
        return False
    g = msg.guild
    ziel = ch
    if c["thread"] and hasattr(msg, "create_thread"):
        try:
            ziel = await msg.create_thread(name=_dcr_fmt(c["thread_name"], {"member": msg.author, "g": g, "ch": ch, "msg": msg})[:95] or "Frage", auto_archive_duration=1440)
        except Exception as exc:  # noqa: BLE001
            print(f"[Discord] Support-Thread: {exc!r}", flush=True)
    key = str(ziel.id) if ziel is not ch else f"m{msg.id}"
    o[key] = {"t": time.time(), "bid": b["id"], "gid": str(g.id), "ch": str(ziel.id), "uid": str(msg.author.id), "name": msg.author.display_name,
              "text": text[:300], "erinnert": 0}
    _dcx_offen_set(o)
    _dca_log(b, g, "tickets", f"Support-Frage von {msg.author.mention} in {getattr(ziel, 'mention', '')}: {text[:200]}", msg.author.display_name, msg.author.id, posten=False)
    dringend = [w for w in c["dringend"] if w and _pc_norm(w) in _pc_norm(text)]
    if dringend:
        await _dcx_team_rufen(b, g, ziel, msg.author.display_name, f"Dringend ({dringend[0]}): {msg.author.display_name} braucht Hilfe.")
    v = _dcx_knoepfe(key) if c["knoepfe"] else None
    if not _dcx_offen_jetzt_cfg(b):
        oz = _dca_cfg(b)["oeffnungszeiten"]
        await ziel.send(_dcr_fmt(oz["text"], {"member": msg.author, "g": g, "ch": ch, "zeiten": oz["zeiten"]}))
    if c["ki"] and text:
        async with ziel.typing():
            ans = await _dcx_ki(b, g, text, c["wissen"], unsicher_zeichen=True)
        team = ans.startswith("[TEAM]")
        ans = ans.removeprefix("[TEAM]").strip()
        parts = _dc_split(ans or "Das Team meldet sich gleich.")
        for i, p in enumerate(parts):
            await ziel.send(p, view=v if (i == len(parts) - 1 and v is not None) else None)
        if team and not dringend:
            await _dcx_team_rufen(b, g, ziel, msg.author.display_name, f"Die KI ist unsicher: {msg.author.display_name} braucht einen Menschen.")
    elif v is not None:
        await ziel.send("Danke! Das Team schaut es sich an. Wenn es sich erledigt hat, tippe auf „Gelöst“.", view=v)
    return True


def _dcx_offen_jetzt_cfg(b: dict) -> bool:
    oz = _dca_cfg(b)["oeffnungszeiten"]
    return not oz["an"] or _dcx_offen_jetzt(oz["zeiten"], _dca_now())


async def _dcx_sp_klick(b, inter, was: str, key: str, n: int = 0) -> None:
    o = _dcx_offen()
    e = o.get(key) or {}
    g = inter.guild
    if was == "ok":
        if e and str(inter.user.id) != e.get("uid") and _dc_stufe(b, inter.user, "verwalten") < 1:
            return await inter.response.send_message("Nur wer gefragt hat (oder das Team) kann das als gelöst markieren.", ephemeral=True)
        o.pop(key, None)
        _dcx_offen_set(o)
        c = _dca_cfg(b)["support"]
        discord = _dc_lib()
        v = None
        if c["bewertung"]:
            v = discord.ui.View(timeout=None)
            for s in range(1, 6):
                v.add_item(discord.ui.Button(custom_id=f"dca:sp:st:{key}:{s}", label="⭐" * s, style=discord.ButtonStyle.secondary))
        await inter.response.send_message("✅ Als gelöst markiert. Danke!" + (" Wie zufrieden warst du?" if v else ""), view=v)
        _dca_log(b, g, "tickets", f"Support gelöst: {e.get('name') or inter.user.display_name} – {str(e.get('text') or '')[:80]}", inter.user.display_name, inter.user.id, posten=False)
        ch = inter.channel
        if getattr(ch, "parent", None) is not None:
            try:
                await ch.edit(name=("✅ " + ch.name.lstrip("❓ "))[:95], archived=not c["bewertung"])
            except Exception:  # noqa: BLE001
                pass
        _dcx_trigger_ticket(b, g, inter.user, "zu", inter.channel)
    elif was == "mensch":
        await inter.response.send_message("🙋 Ich hole das Team dazu.", ephemeral=False)
        await _dcx_team_rufen(b, g, inter.channel, inter.user.display_name, f"{inter.user.display_name} möchte mit einem Menschen sprechen.")
        if e:
            e["mensch"] = time.time()
            _dcx_offen_set(o)
    elif was == "st":
        st = _kv_get("dcx_bewertungen", []) or []
        if any(x.get("key") == key for x in st):
            return await inter.response.send_message("Danke, du hast schon bewertet. 🙂", ephemeral=True)
        st.append({"key": key, "bid": b["id"], "gid": str(getattr(g, "id", "")), "sterne": n, "uid": str(inter.user.id), "name": inter.user.display_name, "t": time.time()})
        _kv_set("dcx_bewertungen", st[-500:])
        await inter.response.send_message(f"Danke für {'⭐' * n}!", ephemeral=True)
        _dca_log(b, g, "tickets", f"Support-Bewertung {'⭐' * n} von {inter.user.display_name}", inter.user.display_name, inter.user.id, posten=False)
        ch = inter.channel
        if getattr(ch, "parent", None) is not None:
            try:
                await ch.edit(archived=True)
            except Exception:  # noqa: BLE001
                pass


async def _dcx_erinnern(b, cl) -> None:
    c = _dca_cfg(b)["support"]
    if not c["an"] or not c["erinnern_min"]:
        return
    o = _dcx_offen()
    geaendert = False
    for key, e in list(o.items()):
        if e.get("bid") != b["id"]:
            continue
        if time.time() - e.get("t", 0) > 7 * 86400:
            o.pop(key, None)
            geaendert = True
            continue
        if e.get("beantwortet") or e.get("erinnert") or time.time() - e.get("t", 0) < c["erinnern_min"] * 60:
            continue
        g = cl.get_guild(int(e["gid"]))
        ziel = g.get_channel_or_thread(int(e["ch"])) if g and hasattr(g, "get_channel_or_thread") else (g.get_channel(int(e["ch"])) if g else None)
        e["erinnert"] = time.time()
        geaendert = True
        if ziel:
            await _dcx_team_rufen(b, g, ziel, e.get("name", ""), f"Seit {c['erinnern_min']} Min. unbeantwortet: Frage von {e.get('name')} – „{str(e.get('text') or '')[:120]}“")
    if geaendert:
        _dcx_offen_set(o)


# ---------------- Ticket für eine Person (Aktion „Ticket öffnen“) ----------------
async def _dcx_ticket_fuer(b, g, m, kat: str) -> None:
    discord = _dc_lib()
    offen = next((t for t in _dca_tickets() if t.get("gid") == str(g.id) and t.get("uid") == str(m.id) and t.get("offen")), None)
    if offen and g.get_channel(int(offen["ch"])):
        return
    nr = max([t.get("nr", 0) for t in _dca_tickets()] + [0]) + 1
    ch, team = await _dca_ticket_kanal(b, g, f"ticket-{nr:04d}-{m.name}", m, kat)
    _dca_ticket_save({"nr": nr, "bid": b["id"], "gid": str(g.id), "server": g.name, "ch": str(ch.id), "uid": str(m.id), "name": m.display_name, "kat": kat,
                      "offen": True, "t": time.time(), "quelle": "discord"})
    v = discord.ui.View(timeout=None)
    v.add_item(discord.ui.Button(custom_id=f"dca:tk:zu:{nr}", label="Ticket schließen", emoji="🔒", style=discord.ButtonStyle.danger))
    await ch.send(f"{m.mention}{(' ' + team.mention) if team else ''}\n🎫 **Ticket #{nr} · {kat}**\nBeschreib bitte kurz dein Anliegen.", view=v,
                  allowed_mentions=discord.AllowedMentions(users=True, roles=True))
    _dca_log(b, g, "tickets", f"Ticket #{nr} ({kat}) für {m.mention} geöffnet (Automatisierung).", m.display_name, m.id)
    _dcx_trigger_ticket(b, g, m, "auf", ch)


def _dcx_trigger_ticket(b, g, m, richtung: str, ch) -> None:
    rl = [r for r in _dcr_passend(b, "ticket") if (r["wenn"].get("richtung") or "auf") == richtung]
    if rl:
        _dca_task(_dcr_feuern(b, rl, {"g": g, "member": m, "ch": ch}))


_dcx_prev_tk_open = _dca_ticket_open


async def _dca_ticket_open(b, inter, kat: str) -> None:  # noqa: F811 - + Auslöser „Ticket geöffnet“
    await _dcx_prev_tk_open(b, inter, kat)
    t = next((x for x in reversed(_dca_tickets()) if x.get("uid") == str(inter.user.id) and x.get("offen")), None)
    if t and inter.guild:
        _dcx_trigger_ticket(b, inter.guild, inter.user, "auf", inter.guild.get_channel(int(t["ch"])))
        if not _dcx_offen_jetzt_cfg(b):
            oz = _dca_cfg(b)["oeffnungszeiten"]
            ch = inter.guild.get_channel(int(t["ch"]))
            if ch:
                await ch.send(_dcr_fmt(oz["text"], {"member": inter.user, "g": inter.guild, "ch": ch, "zeiten": oz["zeiten"]}))


_dcx_prev_tk_close = dca_ticket_close


async def dca_ticket_close(b, nr: int, wer=None, grund: str = "") -> dict:  # noqa: F811 - + Auslöser „Ticket geschlossen“
    t = next((x for x in _dca_tickets() if x.get("nr") == int(nr)), None)
    r = await _dcx_prev_tk_close(b, nr, wer, grund)
    if r.get("ok") and t:
        try:
            cl = _dca_client(b)
            g = cl.get_guild(int(t["gid"]))
            m = g.get_member(int(t["uid"])) if g and t.get("uid") else None
            _dcx_trigger_ticket(b, g, m or wer, "zu", None)
        except Exception:  # noqa: BLE001
            pass
    return r


# ---------------- Text-Automatik bei jeder Nachricht ----------------
_dcx_sticky_t: dict = {}
_dcx_oz_hinweis: dict = {}


def _dcx_kanal_liste(zeilen: list, g) -> dict:
    """„#kanal = Wert“-Zeilen → {kanal-id: Wert}"""
    out = {}
    for z in zeilen or []:
        if "=" not in z:
            continue
        k, v = (x.strip() for x in z.split("=", 1))
        ch = _dca_ch(g, k)
        if ch:
            out[str(ch.id)] = v
    return out


async def _dcx_message(b, cl, msg) -> bool:
    """Gibt True zurück, wenn eine Automatik die Nachricht beantwortet hat (dann keine normale KI-Antwort)."""
    if not msg.guild:
        return False
    g, ch = msg.guild, msg.channel
    c = _dca_cfg(b)
    _dcx_aktiv_merken(b, g.id, msg.author.id)
    # Sticky: nach jeder fremden Nachricht unten neu posten (höchstens alle 15 Sek.)
    if c["sticky"]["an"] and not (msg.author.id == getattr(cl.user, "id", 0) and (msg.content or "").startswith("📌")):
        st = _dcx_kanal_liste(c["sticky"]["liste"], g)
        if str(ch.id) in st:
            _dca_task(_dcx_sticky(b, ch, st[str(ch.id)]))
    if msg.author.bot:
        return False
    text = msg.content or ""
    # Auto-Reaktion
    if c["auto_reaktion"]["an"]:
        em = _dcx_kanal_liste(c["auto_reaktion"]["liste"], g).get(str(ch.id))
        for e in (em or "").split()[:10]:
            try:
                await msg.add_reaction(e)
            except Exception:  # noqa: BLE001
                pass
    # Nur-Medien-Kanal
    nm = c["nur_medien"]
    if nm["an"] and _dcr_ch_ok(nm["kanaele"], ch) and nm["kanaele"]:
        medien = any((a.content_type or "").startswith(("image", "video")) for a in msg.attachments) or bool(msg.stickers)
        link = bool(_re.search(r"https?://", text)) and nm["links"]
        if not medien and not link and _dc_stufe(b, msg.author, "verwalten") < 1:
            try:
                await msg.delete()
                await msg.author.send(_dcr_fmt(nm["hinweis"], {"member": msg.author, "g": g, "ch": ch, "msg": msg}))
            except Exception:  # noqa: BLE001
                pass
            return True
    beantwortet = False
    # Befehle !wort aus eigenen Automatisierungen
    pre = b.get("prefix") or "!"
    if text.startswith(pre):
        wort = _pc_norm(text[len(pre):].split(" ", 1)[0])
        rl = [r for r in _dcr_passend(b, "befehl") if _pc_norm(r["wenn"].get("wort") or "").lstrip("!") == wort]
        if rl and await _dcr_feuern(b, rl, {"g": g, "ch": ch, "member": msg.author, "msg": msg, "cl": cl, "text": text[len(pre) + len(wort):].strip()}):
            return True
    # Eigene Automatisierungen „Jemand schreibt …“
    rl = [r for r in _dcr_passend(b, "nachricht") if _dcr_ch_ok(r["wenn"].get("kanaele"), ch) and _dcr_nachricht_passt(r["wenn"], text)]
    if rl and await _dcr_feuern(b, rl, {"g": g, "ch": ch, "member": msg.author, "msg": msg, "cl": cl}):
        beantwortet = any(d["art"] in ("antworten", "ki", "loeschen") for r in rl for d in r["dann"])
    # Support-Kanäle
    if not beantwortet and await _dcx_support(b, cl, msg):
        return True
    # FAQ
    f = c["faq"]
    if not beantwortet and f["an"] and _dcr_ch_ok(f["kanaele"], ch) and text:
        nt = _pc_norm(text)
        for i, z in enumerate(f["eintraege"]):
            if "=" not in z:
                continue
            woerter, antwort = z.split("=", 1)
            if any(w and _re.search(r"(?<!\w)" + _re.escape(w) + r"(?!\w)", nt) for w in (_pc_norm(x) for x in woerter.split(","))):
                k = (b["id"], msg.author.id, i)
                if time.time() - _dcr_cd.get(("faq",) + k, 0) < f["abklingzeit_min"] * 60:
                    return True
                _dcr_cd[("faq",) + k] = time.time()
                await msg.reply(_dcr_fmt(antwort.strip(), {"member": msg.author, "g": g, "ch": ch, "msg": msg}), mention_author=False)
                return True
    # Öffnungszeiten (Kanäle oder Support-Kanäle)
    oz = c["oeffnungszeiten"]
    if oz["an"] and _dcr_ch_ok(oz["kanaele"] or c["support"]["kanaele"], ch) and (oz["kanaele"] or c["support"]["kanaele"]) \
            and not _dcx_offen_jetzt(oz["zeiten"], _dca_now()):
        k = (b["id"], msg.author.id)
        if time.time() - _dcx_oz_hinweis.get(k, 0) > 12 * 3600:
            _dcx_oz_hinweis[k] = time.time()
            await msg.reply(_dcr_fmt(oz["text"], {"member": msg.author, "g": g, "ch": ch, "zeiten": oz["zeiten"]}), mention_author=False)
    return beantwortet


async def _dcx_sticky(b, ch, text: str) -> None:
    k = str(ch.id)
    _dcx_sticky_t[k] = t0 = time.time()
    await asyncio.sleep(15)
    if _dcx_sticky_t.get(k) != t0:
        return
    st = _kv_get("dcx_sticky", {}) or {}
    alt = st.get(k)
    try:
        if alt:
            try:
                old = await ch.fetch_message(int(alt))
                if old and ch.last_message_id == old.id:
                    return   # liegt schon ganz unten
                await old.delete()
            except Exception:  # noqa: BLE001
                pass
        neu = await ch.send("📌 " + text[:1900])
        st[k] = str(neu.id)
        _kv_set("dcx_sticky", st)
    except Exception as exc:  # noqa: BLE001
        print(f"[Discord] Sticky: {exc!r}", flush=True)


# ---------------- Aktivität (Inaktiv-Rolle) ----------------
_dcx_akt_cache: dict = {}


def _dcx_aktiv_merken(b, gid, uid) -> None:
    k = f"{b['id']}:{gid}:{uid}"
    if time.time() - _dcx_akt_cache.get(k, 0) < 3600:
        return
    _dcx_akt_cache[k] = time.time()
    a = _kv_get("dcx_zuletzt", {}) or {}
    a[k] = time.time()
    _kv_set("dcx_zuletzt", a)


async def _dcx_inaktiv(b, cl) -> None:
    c = _dca_cfg(b)["inaktiv"]
    if not c["an"] or not c["rolle"]:
        return
    a = _kv_get("dcx_zuletzt", {}) or {}
    grenze = time.time() - c["tage"] * 86400
    for g in cl.guilds:
        r = _dca_rolle(g, c["rolle"])
        if not r:
            continue
        n = 0
        for m in g.members:
            if m.bot or n >= 20:
                continue
            zl = a.get(f"{b['id']}:{g.id}:{m.id}") or (m.joined_at.timestamp() if m.joined_at else time.time())
            inaktiv = zl < grenze
            try:
                if inaktiv and r not in m.roles:
                    await m.add_roles(r, reason=f"Seit {c['tage']} Tagen inaktiv")
                    n += 1
                elif not inaktiv and r in m.roles:
                    await m.remove_roles(r, reason="Wieder aktiv")
                    n += 1
            except Exception as exc:  # noqa: BLE001
                print(f"[Discord] Inaktiv-Rolle: {exc!r}", flush=True)
                return


# ---------------- Auto-Löschen ----------------
async def _dcx_auto_loeschen(b, cl) -> None:
    c = _dca_cfg(b)["auto_loeschen"]
    if not c["an"]:
        return
    for g in cl.guilds:
        for chid, std in _dcx_kanal_liste(c["liste"], g).items():
            try:
                h = max(0.1, float(_re.sub(r"[^\d.]", "", std) or 24))
            except ValueError:
                continue
            ch = g.get_channel(int(chid))
            if not ch:
                continue
            vor = _dt.datetime.now(_dt.timezone.utc) - _dt.timedelta(hours=h)
            try:
                weg = await ch.purge(limit=100, before=vor, check=lambda m: not m.pinned, reason=f"Auto-Löschen nach {h:g} Std.")
                if weg:
                    _dca_log(b, g, "geloescht", f"Auto-Löschen: {len(weg)} Nachrichten in #{ch.name} (älter als {h:g} Std.)", posten=False)
            except Exception as exc:  # noqa: BLE001
                print(f"[Discord] Auto-Löschen: {exc!r}", flush=True)


# ---------------- Geburtstage ----------------
def dcx_geburtstag_setzen(bid: str, gid, uid, name: str, datum: str) -> str:
    m = _re.match(r"^\s*(\d{1,2})[.\-/](\d{1,2})", str(datum or ""))
    if not m or not (1 <= int(m.group(1)) <= 31 and 1 <= int(m.group(2)) <= 12):
        raise RuntimeError("Bitte so: TT.MM, z. B. 24.12")
    gb = _kv_get("dcx_geburtstage", {}) or {}
    gb[f"{bid}:{gid}:{uid}"] = {"tag": int(m.group(1)), "monat": int(m.group(2)), "name": name[:80]}
    _kv_set("dcx_geburtstage", gb)
    return f"{int(m.group(1)):02d}.{int(m.group(2)):02d}."


async def _dcx_geburtstage(b, cl) -> None:
    c = _dca_cfg(b)["geburtstage"]
    if not c["an"]:
        return
    now = _dca_now()
    if not _dcr_zeit_in(c["uhrzeit"], now):
        return
    heute = now.strftime("%Y-%m-%d")
    st = _dca_state()
    erledigt = st.get("geburtstage") or {}
    gb = _kv_get("dcx_geburtstage", {}) or {}
    for k, v in gb.items():
        bid, gid, uid = k.split(":")
        if bid != b["id"]:
            continue
        g = cl.get_guild(int(gid))
        if not g:
            continue
        m = g.get_member(int(uid))
        r = _dca_rolle(g, c["rolle"])
        ist = v["tag"] == now.day and v["monat"] == now.month
        if m and r and not ist and r in m.roles:
            try:
                await m.remove_roles(r, reason="Geburtstag vorbei")
            except Exception:  # noqa: BLE001
                pass
        if not ist or erledigt.get(k) == heute or not m:
            continue
        erledigt[k] = heute
        _dca_state_set(geburtstage=erledigt)
        ch = _dca_ch(g, c["kanal"]) or g.system_channel
        try:
            if ch:
                await ch.send(_dcr_fmt(c["text"], {"member": m, "g": g, "ch": ch}))
            if r:
                await m.add_roles(r, reason="Geburtstag")
        except Exception as exc:  # noqa: BLE001
            print(f"[Discord] Geburtstag: {exc!r}", flush=True)


# ---------------- Zeit-Auslöser ----------------
async def _dcx_zeit_regeln(b, cl) -> None:
    now = _dca_now()
    st = _dca_state()
    zl = st.get("regel_zeit") or {}
    for r in _dcr_passend(b, "zeit"):
        w = r["wenn"]
        m = _re.match(r"^(\d{1,2}):(\d{2})$", w.get("uhrzeit") or "")
        if not m or not _dcx_tage_ok(w.get("tage") or "", now.weekday()):
            continue
        slot = now.replace(hour=int(m.group(1)), minute=int(m.group(2)), second=0, microsecond=0)
        if now < slot or (now - slot).total_seconds() > 3600 or float(zl.get(r["id"]) or 0) >= slot.timestamp():
            continue
        zl[r["id"]] = now.timestamp()
        _dca_state_set(regel_zeit=zl)
        g = cl.guilds[0] if cl.guilds else None
        await _dcr_feuern(b, [r], {"g": g, "cl": cl, "ch": None, "member": None})


# ---------------- Ereignisse: bestehende Automatik + Auslöser der eigenen Regeln ----------------
_dcx_prev_ev = dict(_DCA_EV)


async def _dcx_ev_join(b, cl, m) -> None:
    await _dcx_prev_ev["member_join"](b, cl, m)
    _dcx_aktiv_merken(b, m.guild.id, m.id)
    c = _dca_cfg(b)["willkommen_dm"]
    if c["an"] and not m.bot:
        try:
            await m.send(_dcr_fmt(c["text"], {"member": m, "g": m.guild}))
        except Exception:  # noqa: BLE001
            pass
    await _dcr_feuern(b, _dcr_passend(b, "beitritt"), {"g": m.guild, "member": m, "ch": m.guild.system_channel, "cl": cl})


async def _dcx_ev_remove(b, cl, m) -> None:
    await _dcx_prev_ev["member_remove"](b, cl, m)
    await _dcr_feuern(b, _dcr_passend(b, "austritt"), {"g": m.guild, "member": m, "ch": m.guild.system_channel, "cl": cl})


async def _dcx_ev_update(b, cl, before, after) -> None:
    await _dcx_prev_ev["member_update"](b, cl, before, after)
    g = after.guild
    if not getattr(before, "premium_since", None) and getattr(after, "premium_since", None):
        c = _dca_cfg(b)["boost"]
        if c["an"]:
            ch = _dca_ch(g, c["kanal"]) or g.system_channel
            if ch:
                await ch.send(_dcr_fmt(c["text"], {"member": after, "g": g, "ch": ch}))
        await _dcr_feuern(b, _dcr_passend(b, "boost"), {"g": g, "member": after, "ch": g.system_channel, "cl": cl})
    alt, neu = {r.id for r in before.roles}, {r.id for r in after.roles}
    if alt == neu:
        return
    for r in _dcr_passend(b, "rolle"):
        rr = _dca_rolle(g, r["wenn"].get("rolle"))
        if not rr:
            continue
        hit = (rr.id in neu - alt) if r["wenn"].get("richtung") != "verliert" else (rr.id in alt - neu)
        if hit:
            await _dcr_feuern(b, [r], {"g": g, "member": after, "ch": g.system_channel, "cl": cl, "rolle": rr.name})


async def _dcx_ev_voice(b, cl, member, before, after) -> None:
    await _dcx_prev_ev["voice"](b, cl, member, before, after)
    if member.bot or before.channel == after.channel:
        return
    _dcx_aktiv_merken(b, member.guild.id, member.id)
    for r in _dcr_passend(b, "sprache"):
        w = r["wenn"]
        ch = after.channel if w.get("richtung") != "raus" else before.channel
        if ch is None or (w.get("kanal") and str(ch.id) != str(w["kanal"]) and _pc_norm(ch.name) != _pc_norm(str(w["kanal"]))):
            continue
        await _dcr_feuern(b, [r], {"g": member.guild, "member": member, "ch": ch, "cl": cl})


async def _dcx_ev_message(b, cl, msg):
    await _dcx_prev_ev["message"](b, cl, msg)
    return await _dcx_message(b, cl, msg)


async def _dcx_ev_reaction(b, cl, p) -> None:
    await _dcx_prev_ev["reaction"](b, cl, p)
    await _dcx_reaktion(b, cl, p, False)


async def _dcx_ev_reaction_weg(b, cl, p) -> None:
    await _dcx_reaktion(b, cl, p, True)


async def _dcx_reaktion(b, cl, p, weg: bool) -> None:
    if not p.guild_id or p.user_id == getattr(cl.user, "id", 0):
        return
    rl = [r for r in _dcr_passend(b, "reaktion") if str(p.emoji) == (r["wenn"].get("emoji") or "").strip()
          and (not r["wenn"].get("nachricht") or str(p.message_id) in str(r["wenn"]["nachricht"]))
          and (not r["wenn"].get("kanal") or str(p.channel_id) == str(r["wenn"]["kanal"]))]
    if weg:
        rl = [r for r in rl if r["wenn"].get("weg")]
    if not rl:
        return
    g = cl.get_guild(p.guild_id)
    m = p.member or (g.get_member(p.user_id) if g else None) or (await g.fetch_member(p.user_id) if g else None)
    if m is None or m.bot:
        return
    ch = g.get_channel(p.channel_id)
    for r in rl:
        if weg:   # Rückgängig: gegebene Rollen wieder nehmen, genommene wieder geben
            r = dict(r, dann=[dict(d, art={"rolle_geben": "rolle_nehmen", "rolle_nehmen": "rolle_geben"}[d["art"]]) for d in r["dann"] if d["art"] in ("rolle_geben", "rolle_nehmen")])
            if not r["dann"]:
                continue
        await _dcr_feuern(b, [r], {"g": g, "member": m, "ch": ch, "cl": cl, "emoji": str(p.emoji)})


async def _dcx_ev_interaction(b, cl, inter) -> None:
    discord = _dc_lib()
    cid = str((inter.data or {}).get("custom_id") or "") if inter.type == discord.InteractionType.component else ""
    teil = cid.split(":")
    if cid.startswith("dca:sp:") or cid.startswith("dca:vf") or cid.startswith("dca:rk:"):
        try:
            if teil[1] == "sp":
                await _dcx_sp_klick(b, inter, teil[2], teil[3], int(teil[4]) if len(teil) > 4 else 0)
            elif teil[1] == "vf":
                await _dcx_verifizieren(b, inter)
            elif teil[1] == "rk":
                r = next((x for x in _dcr_liste(b) if x["id"] == teil[2] and x["an"]), None)
                if not r:
                    return await inter.response.send_message("Diese Automatisierung gibt es nicht mehr.", ephemeral=True)
                await inter.response.defer(ephemeral=True)
                res = await dcr_ausfuehren(b, r, {"g": inter.guild, "member": inter.user, "ch": inter.channel, "cl": cl, "inter": inter})
                if not res.get("ok") and res.get("meldung"):
                    await inter.followup.send("Geht gerade nicht: " + res["meldung"], ephemeral=True)
                elif not any(d["art"] == "antworten" for d in r["dann"]):
                    await inter.followup.send("✅", ephemeral=True)
        except Exception as exc:  # noqa: BLE001
            print(f"[Discord] Knopf {cid}: {exc!r}", flush=True)
            try:
                if not inter.response.is_done():
                    await inter.response.send_message(f"Ging nicht: {str(exc)[:150]}", ephemeral=True)
            except Exception:  # noqa: BLE001
                pass
        return
    await _dcx_prev_ev["interaction"](b, cl, inter)


async def _dcx_verifizieren(b, inter) -> None:
    c = _dca_cfg(b)["verifizierung"]
    g, m = inter.guild, inter.user
    r = _dca_rolle(g, c["rolle"])
    if not c["an"] or not r:
        return await inter.response.send_message("Die Verifizierung ist gerade nicht eingerichtet. Bitte melde dich beim Team.", ephemeral=True)
    if r in getattr(m, "roles", []):
        return await inter.response.send_message("Du hast schon Zugang. 🙂", ephemeral=True)
    await m.add_roles(r, reason="Regeln akzeptiert")
    weg = _dca_rolle(g, c["rolle_weg"])
    if weg and weg in m.roles:
        await m.remove_roles(weg, reason="Regeln akzeptiert")
    await inter.response.send_message(c["antwort"] or "✅", ephemeral=True)
    _dca_log(b, g, "rollen", f"{m.mention} hat die Regeln akzeptiert (+ {r.name}).", m.display_name, m.id)


_DCA_EV.update({"member_join": _dcx_ev_join, "member_remove": _dcx_ev_remove, "member_update": _dcx_ev_update, "voice": _dcx_ev_voice,
                "message": _dcx_ev_message, "reaction": _dcx_ev_reaction, "reaction_weg": _dcx_ev_reaction_weg, "interaction": _dcx_ev_interaction})


async def _dca_ev(bid: str, art: str, cl, *args):  # noqa: F811 - gibt das Ergebnis zurück (True = Nachricht ist beantwortet)
    b = _dc_bot(bid)
    if not b or IS_PC:
        return None
    try:
        fn = _DCA_EV.get(art)
        if fn:
            return await fn(b, cl, *args)
    except Exception as exc:  # noqa: BLE001
        print(f"[Discord] Automatik {art}: {exc!r}", flush=True)
    return None


# ---------------- Slash-Befehle: /geburtstag ----------------
_dcx_prev_cmds = _dca_commands


def _dca_commands(cl, bid: str, discord, app_commands) -> None:  # noqa: F811
    _dcx_prev_cmds(cl, bid, discord, app_commands)
    tree = cl.tree

    @tree.command(name="geburtstag", description="Deinen Geburtstag speichern (TT.MM), der Bot gratuliert dir")
    @app_commands.describe(datum="z. B. 24.12")
    async def geburtstag(inter, datum: str):
        b = _dc_bot(bid) or {}
        if not _dca_cfg(b)["geburtstage"]["an"]:
            return await inter.response.send_message("Geburtstage sind bei diesem Bot aus.", ephemeral=True)
        try:
            d = dcx_geburtstag_setzen(bid, inter.guild_id or 0, inter.user.id, inter.user.display_name, datum)
            await inter.response.send_message(f"🎂 Gespeichert: {d}", ephemeral=True)
        except RuntimeError as exc:
            await inter.response.send_message(str(exc), ephemeral=True)


# ---------------- Planer: neue Aufgaben ----------------
async def _dcx_loop() -> None:
    n = 0
    while True:
        await asyncio.sleep(30)
        n += 1
        for b in _dc_bots():
            cl = (_dc_run.get(b["id"]) or {}).get("client")
            if not cl or _dc_status(b["id"]) != "online":
                continue
            for name, fn, every in (("regeln-zeit", lambda: _dcx_zeit_regeln(b, cl), 1), ("support-erinnern", lambda: _dcx_erinnern(b, cl), 2),
                                    ("geburtstage", lambda: _dcx_geburtstage(b, cl), 4), ("auto-loeschen", lambda: _dcx_auto_loeschen(b, cl), 20),
                                    ("inaktiv", lambda: _dcx_inaktiv(b, cl), 120)):
                if n % every:
                    continue
                try:
                    await fn()
                except Exception as exc:  # noqa: BLE001
                    print(f"[Discord] Planer {name}: {exc!r}", flush=True)


@app.on_event("startup")
async def _dcx_startup() -> None:
    if IS_PC or os.environ.get("JARVIS_DISCORD_OFF") or _dc_extern():
        return
    asyncio.create_task(_dcx_loop())


# ---------------- Regeln anlegen/ändern (Fenster, devsven.de, Sprache) ----------------
def dcr_finden(b: dict, ref: str) -> dict | None:
    rl = _dca_cfg(b)["regeln"]["liste"]
    ref = str(ref or "").strip()
    return next((r for r in rl if r["id"] == ref), None) or _pc_best(ref, [(r["name"], r) for r in rl]) if ref else None


def dcr_speichern(b: dict, r: dict, von: str = "Jarvis") -> dict:
    neu = _dcr_clean(dict(r, von=r.get("von") or von, geaendert=time.time()))
    if not neu:
        raise RuntimeError("Die Automatisierung braucht einen Auslöser (wenn) und mindestens eine Aktion (dann).")
    for d in neu["dann"]:
        miss = [f["name"] for f in DCR_D[d["art"]]["felder"] if f.get("pflicht") and not d.get(f["k"])]
        if miss:
            raise RuntimeError(f"Bei „{DCR_D[d['art']]['name']}“ fehlt: {', '.join(miss)}.")
    miss = [f["name"] for f in DCR_W[neu["wenn"]["art"]]["felder"] if f.get("pflicht") and not neu["wenn"].get(f["k"])]
    if miss:
        raise RuntimeError(f"Beim Auslöser fehlt: {', '.join(miss)}.")
    rl = [x for x in _dca_cfg(b)["regeln"]["liste"] if x["id"] != neu["id"]]
    if len(rl) >= 60:
        raise RuntimeError("Höchstens 60 Automatisierungen je Bot.")
    rl.append(neu)
    _dcr_speichern(b, rl, "devsven" if von.startswith("devsven") else "jarvis")
    hint = ""
    v = _dc_view(b)
    braucht = DCR_W[neu["wenn"]["art"]].get("braucht") or []
    if "nachrichten" in braucht and not v.get("nachrichten_intent"):
        hint = " Achtung: Dafür muss im Developer Portal der „Message Content Intent“ an sein (Automatik → Hinweise → Beheben)."
    if "mitglieder" in braucht and not v.get("mitglieder_intent"):
        hint = " Achtung: Dafür muss im Developer Portal der „Server Members Intent“ an sein (Automatik → Hinweise → Beheben)."
    return {"ok": True, "regel": neu, "meldung": f"Automatisierung „{neu['name']}“ gespeichert: {dcr_text(neu, b)}{hint}"}


def dcr_loeschen(b: dict, ref: str) -> dict:
    r = dcr_finden(b, ref)
    if not r:
        return {"fehler": f"Die Automatisierung „{ref}“ finde ich nicht."}
    _dcr_speichern(b, [x for x in _dca_cfg(b)["regeln"]["liste"] if x["id"] != r["id"]])
    return {"ok": True, "meldung": f"Automatisierung „{r['name']}“ gelöscht."}


def dcr_schalten(b: dict, ref: str, an: bool) -> dict:
    r = dcr_finden(b, ref)
    if not r:
        return {"fehler": f"Die Automatisierung „{ref}“ finde ich nicht."}
    _dcr_speichern(b, [dict(x, an=an) if x["id"] == r["id"] else x for x in _dca_cfg(b)["regeln"]["liste"]])
    return {"ok": True, "meldung": f"Automatisierung „{r['name']}“ {'an' if an else 'aus'}."}


async def dcr_jetzt(b: dict, ref: str, von: str = "Jarvis") -> dict:
    r = dcr_finden(b, ref)
    if not r:
        return {"fehler": f"Die Automatisierung „{ref}“ finde ich nicht."}
    cl = _dca_client(b)
    g = cl.guilds[0] if cl.guilds else None
    owner = None
    if g is not None and _dc_owners():
        owner = g.get_member(int(_dc_owners()[0]["id"]))
    ch = None
    for d in r["dann"]:
        if d.get("kanal") and g is not None:
            ch = _dca_ch(g, d["kanal"]) or ch
    return await dcr_ausfuehren(b, r, {"g": g, "cl": cl, "member": owner, "ch": ch, "text": ""}, test=True)


def dcr_liste_text(b: dict) -> str:
    rl = _dca_cfg(b)["regeln"]["liste"]
    if not rl:
        return f"{b.get('name')}: noch keine eigenen Automatisierungen."
    st = _kv_get("dcx_regel_stats", {}) or {}
    return f"{b.get('name')}: " + "\n".join(f"{'🟢' if r['an'] else '⏸'} {r['name']} ({st.get(r['id'], {}).get('n', 0)}×): {dcr_text(r, b)}" for r in rl)


async def dcx_knopf_posten(b, g, w: dict, art: str) -> dict:
    discord = _dc_lib()
    ch = _dca_ch(g, w.get("kanal"))
    if not ch:
        return {"fehler": f"Kanal „{w.get('kanal')}“ gibt es auf {g.name} nicht."}
    v = discord.ui.View(timeout=None)
    if art == "verifizierung":
        if not _dca_cfg(b)["verifizierung"]["rolle"]:
            return {"fehler": "Erst bei „Regeln akzeptieren“ die Rolle einstellen."}
        v.add_item(discord.ui.Button(custom_id="dca:vf", label="Regeln akzeptieren", emoji="✅", style=discord.ButtonStyle.success))
        txt = str(w.get("text") or DCA_AKT["verifizierung_knopf"]["felder"][1]["std"])
    else:
        r = dcr_finden(b, str(w.get("regel") or ""))
        if not r:
            return {"fehler": f"Die Automatisierung „{w.get('regel')}“ finde ich nicht."}
        v.add_item(discord.ui.Button(custom_id=f"dca:rk:{r['id']}", label=str(w.get("knopf") or "Los")[:80], style=discord.ButtonStyle.primary))
        txt = str(w.get("text") or "Tippe auf den Knopf:")
    await ch.send(txt[:1990], view=v)
    return {"ok": True, "meldung": f"Knopf in #{ch.name} gepostet."}


_dcx_prev_aktion = _dca_aktion


async def _dca_aktion(bot: str, was: str, w: dict, von: str = "Jarvis") -> dict:  # noqa: F811 - + eigene Automatisierungen, neue Knöpfe
    if was not in ("regel_speichern", "regel_loeschen", "regel_schalten", "regel_jetzt", "verifizierung_knopf", "regel_knopf"):
        return await _dcx_prev_aktion(bot, was, w, von)
    b = _dca_bot_by_any(bot)
    w = dict(w or {})
    try:
        if was == "regel_speichern":
            return dcr_speichern(b, w.get("regel") if isinstance(w.get("regel"), dict) else w, von)
        if was == "regel_loeschen":
            return dcr_loeschen(b, str(w.get("id") or w.get("name") or ""))
        if was == "regel_schalten":
            return dcr_schalten(b, str(w.get("id") or w.get("name") or ""), _dca_wert({"typ": "an"}, w.get("an", True)))
        if was == "regel_jetzt":
            return await dcr_jetzt(b, str(w.get("id") or w.get("name") or ""), von)
        cl = _dca_client(b)
        g = _dca_g_for(cl, w)
        return await dcx_knopf_posten(b, g, w, "verifizierung" if was == "verifizierung_knopf" else "regel")
    except RuntimeError as exc:
        return {"fehler": str(exc)[:300]}
    except Exception as exc:  # noqa: BLE001
        print(f"[Discord] Aktion {was}: {exc!r}", flush=True)
        return {"fehler": f"Ging nicht: {str(exc)[:200]}"}


_dcx_prev_sync_raus = _dca_sync_raus


def _dca_sync_raus() -> dict:  # noqa: F811 - + Baukasten, Regeln als Sätze, Support-Zahlen für devsven.de
    out = _dcx_prev_sync_raus()
    if "auto_form" in out:
        out["auto_baukasten"] = dcx_schema()
    if "tickets" in out:
        st = _kv_get("dcx_regel_stats", {}) or {}
        out["regel_saetze"] = {b["id"]: {r["id"]: {"satz": dcr_text(r, b), "n": st.get(r["id"], {}).get("n", 0), "fehler": st.get(r["id"], {}).get("fehler", "")}
                                         for r in _dca_cfg(b)["regeln"]["liste"]} for b in _dc_bots()}
        out["support"] = [dict({k: v.get(k) for k in ("bid", "name", "text", "t", "beantwortet", "erinnert")}) for v in _dcx_offen().values()][-60:]
    return out


def dcx_schema() -> dict:
    return {"wenn": DCR_WENN, "und": DCR_UND, "dann": DCR_DANN, "platzhalter": DCR_PLATZHALTER}


# GET /j/discord/auto liefert zusätzlich den Baukasten, die Regeln als Sätze und die Support-Zahlen
def _dca_get_extra(b: dict, d: dict) -> None:
    try:
        st = _kv_get("dcx_regel_stats", {}) or {}
        d["baukasten"] = dcx_schema()
        d["regeln"] = [dict(r, satz=dcr_text(r, b), n=st.get(r["id"], {}).get("n", 0), zuletzt=st.get(r["id"], {}).get("t", 0),
                            fehler=st.get(r["id"], {}).get("fehler", "")) for r in d["auto"]["regeln"]["liste"]]
        offen = [dict(v, key=k) for k, v in _dcx_offen().items() if v.get("bid") == b["id"]]
        bw = [x for x in (_kv_get("dcx_bewertungen", []) or []) if x.get("bid") == b["id"]]
        d["support"] = {"offen": sorted(offen, key=lambda x: -x.get("t", 0))[:40], "bewertungen": len(bw),
                        "schnitt": round(sum(x["sterne"] for x in bw) / len(bw), 1) if bw else 0}
    except Exception as exc:  # noqa: BLE001
        print(f"[Discord] Automatik GET+: {exc!r}", flush=True)



# ---------------- Werkzeuge (Sprache/Chat ohne Fenster) ----------------
@_tool("discord_regel", "Eigene Discord-Automatisierung (wie Alexa-Routine: wenn … und … dann …). was = neu|liste|zeigen|loeschen|an|aus|ausfuehren. "
       "Bei neu: name, wenn = {art, …}, und = [{art, …}], dann = [{art, …}], abklingzeit (Sek. je Person). "
       "wenn.art: nachricht (modus enthaelt|beginnt|genau|regex|immer, muster, kanaele) · befehl (wort → !wort) · beitritt · austritt · reaktion (emoji, nachricht, kanal, weg) · "
       "rolle (rolle, richtung bekommt|verliert) · sprache (richtung rein|raus, kanal) · zeit (uhrzeit HH:MM, tage z. B. Mo-Fr) · boost · ticket (richtung auf|zu) · knopf · jarvis (satz). "
       "und.art: kanal/nicht_kanal (kanaele) · hat_rolle/nicht_rolle (rolle) · zeit (von, bis) · tage (tage) · verknuepft (ja|nein) · neues_konto (tage) · zufall (prozent). "
       "dann.art: antworten (text) · nachricht (kanal, text, titel) · dm (text) · ki (anweisung) · reagieren (emoji) · rolle_geben (rolle, dauer) · rolle_nehmen (rolle) · "
       "thread (name) · loeschen · timeout (dauer, grund) · ticket (art) · team (rolle, text) · musik (suche, kanal) · spitzname (name) · push (text) · protokoll (text) · warten (sekunden). "
       "Platzhalter in Texten: " + DCR_PLATZHALTER,
       {"was": ("text", True, ""), "name": ("text", False, ""), "wenn": ("objekt", False, ""), "und": ("liste", False, ""), "dann": ("liste", False, ""),
        "abklingzeit": ("ganz", False, ""), "bot": ("text", False, ""), "_satz": ("text", False, "intern")}, "kritisch", group=_DCG)
async def _t_dcr(a, ctx):
    was = _pc_norm(a.get("was") or "")
    b = _dca_bot_by_any(str(a.get("bot") or ""))
    if was.startswith(("list", "zeig", "welche")) and not a.get("name"):
        return {"meldung": dcr_liste_text(b)}
    if was.startswith("zeig"):
        r = dcr_finden(b, str(a.get("name") or ""))
        return {"meldung": f"„{r['name']}“ ({'an' if r['an'] else 'aus'}): {dcr_text(r, b)}" if r else f"„{a.get('name')}“ finde ich nicht."}
    if was.startswith(("loesch", "weg", "entfern")):
        return dcr_loeschen(b, str(a.get("name") or ""))
    if was in ("an", "aus", "ein", "ab"):
        return dcr_schalten(b, str(a.get("name") or ""), was in ("an", "ein"))
    if was.startswith(("ausfuehr", "start", "los", "jetzt")):
        return await dcr_jetzt(b, str(a.get("name") or ""))
    und = a.get("und") or []
    dann = a.get("dann") or []
    return dcr_speichern(b, {"name": a.get("name"), "wenn": a.get("wenn") or {}, "und": und if isinstance(und, list) else [und],
                             "dann": dann if isinstance(dann, list) else [dann], "abklingzeit": a.get("abklingzeit") or 0}, "Jarvis")


TOOLS["discord_regel"]["ask"] = _dca_ask("eine eigene Automatisierung ändern/ausführen")
# Lesen ohne Rückfrage; eigene „Ich sage zu Jarvis …“-Sätze laufen wie bei Alexa ohne Rückfrage (Sven hat sie selbst angelegt)
TOOLS["discord_regel"]["lesen_wenn"] = lambda a: _pc_norm(a.get("was") or "").startswith(("list", "zeig", "welche")) or bool(a.get("_satz"))


@_tool("discord_support", "Discord-Support: offene Fragen in den Support-Kanälen und Bewertungen zeigen", {"bot": ("text", False, "")}, "lesen", group=_DCG)
async def _t_dcx_support(a, ctx):
    b = _dca_bot_by_any(str(a.get("bot") or ""))
    offen = [v for v in _dcx_offen().values() if v.get("bid") == b["id"] and not v.get("beantwortet")]
    bw = [x for x in (_kv_get("dcx_bewertungen", []) or []) if x.get("bid") == b["id"]]
    zeilen = [f"- {v.get('name')}: {str(v.get('text') or '')[:80]} (seit {_dca_dauer_text(max(60, time.time() - v.get('t', 0)))})" for v in offen[:15]]
    return {"meldung": (f"{len(offen)} offene Support-Fragen bei {b.get('name')}" + (":\n" + "\n".join(zeilen) if zeilen else ".")
                        + (f"\nBewertungen: {len(bw)}, Schnitt {sum(x['sterne'] for x in bw) / len(bw):.1f} ⭐" if bw else ""))}


TOOL_BEREICHE[:] = [x if x[0] != "discord" else (x[0], x[1], x[2], (*x[3], "automatisierung", "routine", "wenn", "faq", "support", "sticky", "geburtstag", "verifizierung"),
                                                  x[4] + " Eigene Automatisierungen (wenn … dann …): discord_regel. Support: FAQ, Support-Kanäle mit KI/Threads, Öffnungszeiten, "
                                                  "Sticky; Allgemein: Regeln akzeptieren, Willkommens-DM, Geburtstage, Boost, Auto-Reaktion, Nur-Medien, Auto-Löschen, Inaktiv-Rolle "
                                                  "(alle über discord_automatik).") for x in TOOL_BEREICHE]
TOOLS["discord_automatik"]["desc"] += (
    " · faq: an,kanaele,eintraege (Liste „Stichwort, Stichwort = Antwort“),abklingzeit_min · support: an,kanaele,team,thread,ki,wissen,knoepfe,bewertung,erinnern_min,dringend,meldekanal · "
    "oeffnungszeiten: an,kanaele,zeiten („Mo-Fr 09:00-18:00“),text · sticky: an,liste („#kanal = Text“) · verifizierung: an,rolle,rolle_weg · willkommen_dm: an,text · "
    "geburtstage: an,kanal,text,rolle,uhrzeit · boost: an,kanal,text · auto_reaktion: an,liste („#kanal = 👍 👎“) · nur_medien: an,kanaele,links · "
    "auto_loeschen: an,liste („#kanal = Stunden“) · inaktiv: an,rolle,tage")

# ---------------- Per Sprache ----------------
_DCA_NL_SW.extend((k, _re.compile(rf"\b(?:{pat})\b.*?\b{_DCA_AN}\s*[.!]?\s*$", _re.I)) for k, pat in (
    ("faq", r"faq(?:[-\s]?antworten)?"), ("support", r"support(?:[-\s]?kan(?:ä|ae)le?)?|ki[-\s]?support"), ("oeffnungszeiten", r"(?:ö|oe)ffnungszeiten"),
    ("sticky", r"sticky(?:[-\s]?nachrichten?)?"), ("verifizierung", r"verifizierung|regeln[-\s]?akzeptieren"), ("willkommen_dm", r"willkommens?[-\s]?dm"),
    ("geburtstage", r"geburtstage?"), ("boost", r"boost[-\s]?danke|boosts?"), ("auto_reaktion", r"auto[-\s]?reaktion\w*"), ("nur_medien", r"nur[-\s]?medien(?:[-\s]?kan(?:ä|ae)le?)?"),
    ("auto_loeschen", r"auto[-\s]?l(?:ö|oe)schen"), ("inaktiv", r"inaktiv[-\s]?rolle"), ("regeln", r"eigene\s+automatisierungen")))
# willkommen_dm vor willkommen prüfen (sonst schaltet „Willkommens-DM an“ die Willkommens-Nachricht)
_DCA_NL_SW.sort(key=lambda kv: 0 if kv[0] == "willkommen_dm" else 1)
_DCR_NL_NEU = _re.compile(r"^\s*(?:jarvis[\s,]*)?(?:discord[:\s,]*)?wenn\s+(?:jemand|einer|wer)\s+(?:im\s+discord\s+|auf\s+dem\s+server\s+)?[„\"']?(?P<x>.+?)[“\"']?\s+"
                          r"schreibt\s*,?\s*(?:dann\s+)?(?:soll\s+der\s+bot\s+)?antworte\w*\s+(?:mit\s+)?[„\"']?(?P<y>.+?)[“\"']?\s*[.!]?\s*$", _re.I)
_DCR_NL_LISTE = _re.compile(r"\b(?:zeig\w*|welche|liste)\b.*\b(?:discord[-\s]?)?automatisierungen\b|\b(?:meine|eigene)\s+discord[-\s]?automatisierungen\b", _re.I)
_DCR_NL_RUN = _re.compile(r"^\s*(?:jarvis[\s,]*)?(?:f(?:ü|ue)hr\w*|starte?)\s+(?:die\s+)?(?:discord[-\s]?)?automatisierung\s+[„\"']?(?P<n>.+?)[“\"']?\s+(?:aus|jetzt\s+aus|jetzt)?\s*[.!]?\s*$", _re.I)
_DCR_NL_SW = _re.compile(r"^\s*(?:jarvis[\s,]*)?(?:discord[-\s]?)?automatisierung\s+[„\"']?(?P<n>.+?)[“\"']?\s+(?P<an>an|ein|aus|ab)(?:schalten|stellen)?\s*[.!]?\s*$", _re.I)
_DCR_NL_SUPPORT = _re.compile(r"\b(?:offene|unbeantwortete)\s+support[-\s]?fragen\b|\bwas\s+ist\s+im\s+support\s+offen\b", _re.I)


def _dcr_nl(text: str) -> dict | None:
    t = (text or "").strip()
    if not t:
        return None
    nt = _pc_norm(_re.sub(r"^\s*jarvis[\s,]*", "", t, flags=_re.I)).strip(" .!?")
    for b in _dc_bots():   # eigene Sätze („Ich sage zu Jarvis …“)
        for r in _dcr_liste(b):
            if r["an"] and r["wenn"]["art"] == "jarvis" and nt and nt == _pc_norm(r["wenn"].get("satz") or "").strip(" .!?"):
                return {"tool": ("discord_regel", {"was": "ausfuehren", "name": r["id"], "bot": b["id"], "_satz": "1"})}
    m = _DCR_NL_NEU.search(t)
    if m and _re.search(r"\b(?:discord|bot|server)\b", t, _re.I):
        x = m.group("x").strip()
        return {"tool": ("discord_regel", {"was": "neu", "name": f"Antwort auf „{x[:40]}“",
                                           "wenn": {"art": "nachricht", "modus": "enthaelt", "muster": x}, "dann": [{"art": "antworten", "text": m.group("y").strip()}],
                                           "abklingzeit": 60})}
    if _DCR_NL_LISTE.search(t):
        return {"tool": ("discord_regel", {"was": "liste"})}
    if _DCR_NL_SUPPORT.search(t):
        return {"tool": ("discord_support", {})}
    m = _DCR_NL_RUN.search(t)
    if m:
        return {"tool": ("discord_regel", {"was": "ausfuehren", "name": m.group("n").strip()})}
    m = _DCR_NL_SW.search(t)
    if m:
        return {"tool": ("discord_regel", {"was": "an" if m.group("an").lower() in ("an", "ein") else "aus", "name": m.group("n").strip()})}
    return None


_dcr_prev_nl = dc_nl


def dc_nl(text: str) -> dict | None:  # noqa: F811 - eigene Automatisierungen zuerst
    return _dcr_nl(text) or _dcr_prev_nl(text)
# <<< JARVIS-DISCORD <<<


# =====================================================================================================================
# Botserver: Zugang, Schnittstelle für Jarvis, Umzug, Brücke, Konsole, Selbst-Update, Start
# =====================================================================================================================
DCB_PORT = int(_env("DCB_PORT", "8790") or 8790)
DCB_REPO = _env("DCB_REPO", "Kirakodo/Devsven_DiscordBot_AMP")
DCB_BRANCH = _env("DCB_BRANCH", "main")
DCB_AUTOUPDATE = _env("DCB_AUTOUPDATE", "1") not in ("0", "false", "False", "aus", "nein")
_OFFEN = {"/health", "/favicon.ico", "/dsv/jetzt"}  # /dsv/jetzt prüft seinen eigenen Schlüssel (X-Kick-Key)
# Was beim Umzug von Jarvis mitkommt (und beim Zurückholen wieder zurückgeht)
UMZUG_SECRETS = ("discord_bots", "spotify_client_id", "spotify_refresh_token", "github_token", "systems", "ki")
UMZUG_KV_PRE = ("discord_", "dca_", "dcx_")
UMZUG_KV = ("user_name",)

# devsven.de soll sehen, wo die Bots laufen: beim Abgleich (sync) schickt der Botserver
# quelle/version/jarvis mit. discord_jarvis.php darf die Felder ignorieren (ältere Seite).
_dc_dsv_jarvis = _dc_dsv


async def _dc_dsv(aktion: str, **kw) -> dict:
    if aktion == "sync":
        kw.setdefault("quelle", "botserver")
        kw.setdefault("version", bot_version())
        kw.setdefault("jarvis", {"online": bool(_jv.get("online")), "seit": int(_jv.get("t") or 0)})
        d = _dcb_direkt()
        if d:
            kw.setdefault("direkt", d)
        if _mcb_stand():
            kw.setdefault("mc_bruecke", _mcb_stand())
    j = await _dc_dsv_jarvis(aktion, **kw)
    if aktion == "sync" and isinstance(j, dict):
        ki_anstoss(j.get("ki_pruefen"))
    return j


# KI-Schlüssel über devsven.de prüfen und ersetzen (Sven 30.12.): „Alles prüfen“ unter System › Zugänge setzt eine Prüfzeit. Der
# Botserver sieht sie beim Abgleich, holt neue Schlüssel (Aktion „ki“), testet alle eigenen KIs und meldet das Ergebnis, nie die
# Schlüssel, nur einen Kurzcode zum Vergleichen (fp). Zugleich sagt er Jarvis Bescheid. Jede App hat ihren eigenen Schlüssel: er liegt
# in „ki_eigen“ und bleibt, auch wenn Jarvis seine KI-Liste neu schickt. Kein Bot startet neu.
_ki_pr: dict = {"zeit": 0.0, "laeuft": False}


async def _ki_test(conf: dict) -> dict:
    url = conf["url"].rstrip("/")
    if conf.get("provider") == "ollama" and not url.endswith("/v1"):
        url = _re.sub(r"/api$", "", url) + "/v1"
    aus = {"anbieter": str(conf.get("provider") or "?"), "modell": str(conf["model"]), "ok": False,
           "fp": hashlib.sha256(conf["key"].encode()).hexdigest()[:12] if conf.get("key") else "",
           "ende": str(conf["key"])[-3:] if len(str(conf.get("key") or "")) > 8 else ""}   # letzte 3 Zeichen, für die Anzeige auf devsven.de
    try:
        async with httpx.AsyncClient(timeout=25) as c:
            r = await c.post(url + "/chat/completions", headers=_ai_headers({**conf, "key": conf.get("key") or "x"}),
                             json={"model": conf["model"], "messages": [{"role": "user", "content": "Antworte nur mit: ok"}], "max_tokens": 30})
    except Exception as exc:  # noqa: BLE001
        return {**aus, "text": f"nicht erreichbar ({type(exc).__name__})"}
    if r.status_code == 200:
        return {**aus, "ok": True, "text": "ok"}
    # Sven 31.12.2026: „Testen muss auch ohne Guthaben überall gehen“. Erkennt der Anbieter den Schlüssel, besteht der Test mit Hinweis
    leer = r.status_code == 402 or _re.search(r"insufficient_quota|exceeded your current quota|billing|credit balance|insufficient (credit|balance|funds)", r.text, _re.I)
    if leer and r.status_code != 401:
        return {**aus, "ok": True, "text": "Schlüssel gilt, das Guthaben ist aber leer"}
    if r.status_code == 429:
        return {**aus, "ok": True, "text": "Schlüssel gilt, Limit gerade erreicht (HTTP 429)"}
    if r.status_code == 401 or _re.search(r"API[ _]?key", r.text, _re.I):
        t = "Schlüssel ungültig oder gelöscht"
    else:
        t = f"HTTP {r.status_code}"
    if conf.get("key") and conf["key"] == _env("DCB_KI_KEY", ""):
        t += ". Er steht im AMP-Feld für den KI-Schlüssel: dort leeren, dann gelten die KIs von Jarvis"
    return {**aus, "text": t}


def _ki_uebernehmen(keys: dict) -> list[str]:
    habe, neu, s = dict(_kv_get("ki_habe", {}) or {}), [], _secrets_load()
    for p, x in keys.items():
        if not isinstance(x, dict) or float(x.get("t") or 0) <= float(habe.get(p) or 0):
            continue
        k = str(x.get("key") or "").strip()
        if _re.fullmatch(r"[\w.\-]{20,4000}", k):   # IONOS-Tokens sind lang
            s["ki_eigen"] = {**(s.get("ki_eigen") or {}), p: k}
            neu.append(p)
        habe[p] = float(x["t"])
    if neu:
        _secrets_save(s)
    _kv_set("ki_habe", habe)
    return neu


async def ki_abgleich(zeit: float) -> None:
    j = await _dsv_call(_dsv_sys(), "ki", timeout=30, wer="botserver", eigen=True, habe=_kv_get("ki_habe", {}) or {})
    neu = _ki_uebernehmen(j["keys"]) if isinstance(j.get("keys"), dict) else []
    if neu:
        event("Neuer KI-Schlüssel von devsven.de übernommen: " + ", ".join(neu))
    stand = list(await asyncio.gather(*(_ki_test(c) for c in _ki_confs())))
    await _dsv_call(_dsv_sys(), "ki", timeout=30, wer="botserver", eigen=True, zeit=zeit, habe=_kv_get("ki_habe", {}) or {}, stand=stand)


def ki_anstoss(zeit) -> bool:
    try:
        z = float(zeit or 0)
    except (TypeError, ValueError):
        return False
    if z <= max(_ki_pr["zeit"], float(_kv_get("ki_zeit", 0) or 0)):
        return False
    _ki_pr["zeit"] = z
    asyncio.create_task(_jv_call("ki_pruefen", zeit=z))
    if _ki_pr["laeuft"]:   # läuft gerade für eine ältere Anfrage: danach gleich noch einmal
        return True
    _ki_pr["laeuft"] = True

    async def lauf() -> None:
        fertig = 0.0
        try:
            while fertig < _ki_pr["zeit"]:
                fertig = _ki_pr["zeit"]
                await ki_abgleich(fertig)
                _kv_set("ki_zeit", fertig)
        except Exception as exc:  # noqa: BLE001
            _ki_pr["zeit"] = 0.0   # beim nächsten Abgleich noch einmal
            print(f"[KI] Schlüssel mit devsven.de abgleichen: {exc}", flush=True)
        finally:
            _ki_pr["laeuft"] = False
    asyncio.create_task(lauf())
    return True


# Bezahlte KI je Stelle an/aus (Sven 30.12.: „das ich Kontrolle habe wo ki mein Geld verbrennt“). Die Schalter stehen auf devsven.de unter
# System › KI. Sie gelten für die eigenen Schlüssel des Botservers. Er fragt immer zuerst Jarvis, dort entscheiden dessen eigene Schalter.
# Kein Eintrag = aus (Svens Wahl „Alles aus“). Lokale Modelle (Ollama) kosten nichts und laufen immer.
KIS_AUS = "Bezahlte KI ist hier aus (devsven.de › System › KI)"
KIS_STELLEN = (
    ("fragen", "Fragen an den Bot", "Antworten auf Fragen im Discord, wenn Jarvis nicht antwortet", "Antworten"),
    ("jarvis_aus", "Ersatz für Jarvis", "Antworten an dich, solange Jarvis aus ist", "Antworten"),
    ("support", "Support-Antworten", "Antworten in Tickets, auf Support-Fragen und bei Regeln mit KI", "Antworten"),
    ("tagesfrage", "Frage des Tages", "Neue Frage oder neuer Fakt, einmal am Tag", "Läuft von selbst"),
)
_KIS = contextvars.ContextVar("ki_stelle", default="fragen")
_kis_sync: dict = {"t": 0.0, "fehler": ""}


def _kis_kv() -> dict:
    v = _kv_get("ki_schalter", {})
    return v if isinstance(v, dict) else {}


def kis_an(stelle: str) -> bool:
    e = _kis_kv().get(stelle)
    return isinstance(e, dict) and e.get("an") is True


KIS_WAHL_MAX = 4   # eine Haupt-KI und bis zu 3 Ausfall-KIs


def kis_kis() -> list[dict]:
    """Eigene bezahlte KIs des Botservers, für die Auswahl auf devsven.de."""
    ps = dict.fromkeys(str(c.get("provider") or "") for c in _ki_confs() if c.get("provider") not in ("ollama", "", None))
    return [{"id": p, "name": KI_NAMEN.get(p, p)} for p in ps if _re.fullmatch(r"[a-z0-9_-]{2,40}", p)]


def kis_wahl(stelle: str) -> list[str]:
    """Svens Reihenfolge für diese Stelle: Haupt-KI, dann die Ausfall-KIs. Leer = alle eigenen KIs der Reihe nach wie bisher."""
    w = (_kis_kv().get(stelle) or {}).get("wahl")
    return [str(p) for p in dict.fromkeys(w) if isinstance(p, str)][:KIS_WAHL_MAX] if isinstance(w, list) else []


def kis_reihe(confs: list[dict], stelle: str) -> list[dict]:
    """Mit Wahl: nur die gewählten KIs in Svens Reihenfolge, danach lokale Modelle. Fehlt allen gewählten der Schlüssel, gilt die alte Reihenfolge."""
    w = kis_wahl(stelle)
    vorn = [c for p in w for c in confs if c.get("provider") == p]
    return vorn + [c for c in confs if c.get("provider") == "ollama"] if vorn else confs


def kis_liste() -> list[dict]:
    v = _kis_kv()
    kis = ", ".join(dict.fromkeys(str(c.get("model") or "") for c in _ki_confs() if c.get("provider") != "ollama")) or "kein eigener Schlüssel"
    return [{"id": i, "name": n, "text": t, "gruppe": g, "ki": kis[:80], "kostet": "", "an": kis_an(i),
             "t": int((v.get(i) or {}).get("t") or 0), "wahl": kis_wahl(i)} for i, n, t, g in KIS_STELLEN]


def kis_uebernehmen(neu) -> list[str]:
    v, geaendert = dict(_kis_kv()), []
    for i, name, *_ in KIS_STELLEN:
        e = neu.get(i) if isinstance(neu, dict) else None
        if not isinstance(e, dict) or not isinstance(e.get("an"), bool):
            continue
        t = int(e.get("t") or 0)
        if t < int((v.get(i) or {}).get("t") or 0):
            continue
        if kis_an(i) != e["an"]:
            geaendert.append(f"{name} {'an' if e['an'] else 'aus'}")
        w = [p for p in e["wahl"] if isinstance(p, str)][:KIS_WAHL_MAX] if isinstance(e.get("wahl"), list) else kis_wahl(i)
        if w != kis_wahl(i):
            geaendert.append(f"{name} mit " + (", ".join(KI_NAMEN.get(p, p) for p in w) if w else "allen KIs der Reihe nach"))
        v[i] = {"an": e["an"], "t": t, "wahl": w}
    if v != _kis_kv():
        _kv_set("ki_schalter", v)
    if geaendert:
        event("KI: " + ", ".join(geaendert))
    return geaendert


async def kis_abgleich() -> bool:
    x = _dsv_sys()
    if not x:
        return False
    url = _sys_http_url(x["url"]).rstrip("/")
    if url.endswith(".php"):
        url = url[:-len(DSV_PATH)] if url.endswith(DSV_PATH) else url.rsplit("/", 1)[0]
    try:
        j = await _dsv_call({**x, "url": url + "/_scripts/php/interface/ki_schalter.php"}, "abgleich", timeout=20, wer="botserver", liste=kis_liste(), kis=kis_kis())
        kis_uebernehmen(j.get("schalter"))
        _kis_sync.update(t=time.time(), fehler="")
        return True
    except Exception as exc:  # noqa: BLE001
        _kis_sync["fehler"] = str(exc)[:160]
        return False


async def _kis_loop() -> None:
    await asyncio.sleep(15)
    while True:
        await kis_abgleich()
        await asyncio.sleep(120)


def _kis_stelle(stelle: str, fn):
    @functools.wraps(fn)
    async def lauf(*a, **kw):
        tok = _KIS.set(stelle)
        try:
            return await fn(*a, **kw)
        finally:
            _KIS.reset(tok)
    return lauf


_ha_assist_run = _kis_stelle("jarvis_aus", _ha_assist_run)
_dcx_ki = _kis_stelle("support", _dcx_ki)
_dca_tagesfrage_ohne = _kis_stelle("tagesfrage", _dca_tagesfrage)


async def _dca_tagesfrage(b, cl, jetzt: bool = False) -> dict:  # noqa: F811
    r = await _dca_tagesfrage_ohne(b, cl, jetzt)
    if (r or {}).get("fehler") == "Die KI hat nichts geliefert." and not kis_an("tagesfrage"):
        r["fehler"] = "Jarvis hat nicht geantwortet. " + KIS_AUS + "."
    return r


# Direkt-Weg (Sven 20.12.: „Die Sachen sollen am besten direkt an den Server gesendet werden bei Klick“):
# devsven.de speichert einen Befehl und stößt den Botserver sofort an (POST /dsv/jetzt mit X-Kick-Key). Der holt
# sich den Befehl dann gleich selbst beim Abgleich, statt bis zu 10 s zu warten. Der Anstoß trägt keine Daten: wer den
# Schlüssel nicht kennt, kann nichts auslösen, und auch mit Schlüssel nur einen Abgleich.
def _dcb_kick_key() -> str:
    k = str(_kv_get("dcb_kick_key", "") or "")
    if len(k) < 32:
        k = _secrets.token_hex(24)
        _kv_set("dcb_kick_key", k)
    return k


def _dcb_direkt() -> dict:
    basis = _server_ref.get("basis") or ""
    return {"url": basis.rstrip("/") + "/dsv/jetzt", "key": _dcb_kick_key()} if basis else {}


_dcb_kick_t: dict = {"t": 0.0}


@app.post("/dsv/jetzt")
async def dcb_dsv_jetzt(request: Request):
    k = request.headers.get("x-kick-key", "")
    if not k or not hmac.compare_digest(k.encode(), _dcb_kick_key().encode()):
        return JSONResponse({"fehler": "Schlüssel fehlt oder falsch."}, status_code=401)
    if time.time() - _dcb_kick_t["t"] >= 0.5:  # Doppelklicks zusammenfassen
        _dcb_kick_t["t"] = time.time()
        dc_sync_anstossen()
    return {"ok": True}
_fails: dict[str, list] = {}


def _key_ok(request: Request) -> bool:
    k = request.headers.get("x-bot-key", "")
    if not k:
        auth = request.headers.get("authorization", "")
        if auth.lower().startswith("basic "):
            try:
                k = base64.b64decode(auth[6:]).decode("utf-8", "replace").split(":", 1)[-1]
            except Exception:  # noqa: BLE001
                k = ""
    return bool(k) and hmac.compare_digest(k.encode(), _bot_key().encode())


@app.middleware("http")
async def _zugang(request: Request, call_next):
    if request.url.path in _OFFEN:
        return await call_next(request)
    ip = request.client.host if request.client else "?"
    now = time.time()
    recent = [t for t in _fails.get(ip, []) if now - t < 900]
    if len(recent) >= 20:
        return JSONResponse({"fehler": "Zu viele falsche Schlüssel, bitte später nochmal."}, status_code=429)
    if not _key_ok(request):
        _fails[ip] = recent + [now]
        if request.method == "GET" and "text/html" in request.headers.get("accept", ""):
            return Response("Schlüssel nötig", status_code=401, headers={"WWW-Authenticate": 'Basic realm="Devsven Botserver"'})
        return JSONResponse({"fehler": "Schlüssel fehlt oder falsch (X-Bot-Key)."}, status_code=401)
    _fails.pop(ip, None)
    return await call_next(request)


@app.get("/health")
async def dcb_health():
    return {"ok": True, "dienst": "discord-bot-server", "version": bot_version()}


def dcb_status() -> dict:
    bots = []
    for b in _dc_bots():
        r = _dc_run.get(b["id"]) or {}
        cl = r.get("client")
        bots.append({"id": b["id"], "name": b.get("name"), "typ": DC_ROLLEN.get(b.get("rolle"), b.get("rolle")), "status": _dc_status(b["id"]),
                     "fehler": r.get("fehler", ""), "server": len(getattr(cl, "guilds", []) or []) if cl else 0})
    spielt = [p for p in _dc_player.values() if p.get("cur")]
    return {"ok": True, "version": bot_version(), "stand": BOT_VERSION[:7], "bots": bots, "spielt": len(spielt),
            "jarvis": {"url": _jv_conf()["url"], "online": _jv["online"], "fehler": _jv["fehler"], "t": _jv["t"],
                       "warteschlange": len(_kv_get("jarvis_warteschlange", []) or [])},
            "devsven": {"verbunden": bool(_dsv_sys()), "ok": _dc_sync.get("ok"), "fehler": _dc_sync.get("fehler"), "t": _dc_sync.get("t")},
            "ki": [{"anbieter": c.get("provider"), "modell": c.get("model")} for c in _ki_confs()],
            "spotify": _sp_ready(), "update": _upd, "mc_bruecke": _mcb_stand(), "xbox": _xb_stand()}


@app.get("/")
async def dcb_start_seite():
    s = dcb_status()
    zeilen = "".join(f"<li>{_html.escape(str(b['name']))} ({_html.escape(str(b['typ']))}): <b>{_html.escape(b['status'])}</b></li>" for b in s["bots"])
    return HTMLResponse(f"<!doctype html><meta charset=utf-8><title>Devsven Botserver</title><body style='font-family:sans-serif;background:#0b1220;color:#dde'>"
                        f"<h2>Devsven Botserver</h2><p>Version {bot_version()} · Jarvis {'online' if s['jarvis']['online'] else 'nicht erreichbar'}"
                        f" · devsven.de {'verbunden' if s['devsven']['verbunden'] else 'nicht verbunden'}</p><ul>{zeilen or '<li>Noch keine Bots</li>'}</ul>"
                        "<p>Steuern über Jarvis (Fenster Discord-Bots) oder devsven.de (Inhalte → Discord-Bots).</p></body>")


@app.get("/api/status")
async def dcb_status_get():
    return JSONResponse(dcb_status())


@app.get("/api/werkzeuge")
async def dcb_werkzeuge():
    return JSONResponse({"werkzeuge": [{k: t.get(k) for k in ("name", "desc", "params", "risk", "group")} for t in TOOLS.values()]})


@app.post("/api/werkzeug")
async def dcb_werkzeug(request: Request):
    """Jarvis führt ein discord_*-Werkzeug aus (Rückfragen/Freigaben hat Jarvis schon erledigt)."""
    d = await request.json()
    name, args, ctx = str(d.get("name") or ""), d.get("args") or {}, d.get("ctx") or {}
    t = TOOLS.get(name)
    if not t:
        return JSONResponse({"fehler": f"Werkzeug „{name}“ gibt es auf dem Botserver nicht (Botserver aktualisieren?)."})
    try:
        res = await t["fn"](args if isinstance(args, dict) else {}, ctx if isinstance(ctx, dict) else {})
    except Exception as exc:  # noqa: BLE001
        print(f"[Bots] Werkzeug {name}: {exc!r}", flush=True)
        res = {"fehler": str(exc)[:300]}
    return JSONResponse({"ergebnis": res}, headers={"Cache-Control": "no-store"})


def _umzug_daten() -> dict:
    s = _secrets_load()
    kv = {r["k"]: _kv_get(r["k"]) for r in _q("SELECT k FROM kv")
          if r["k"].startswith(UMZUG_KV_PRE) or r["k"] in UMZUG_KV}
    return {"secrets": {k: s[k] for k in UMZUG_SECRETS if k in s}, "kv": kv}


async def _bots_neu_starten() -> None:
    for bid in list(_dc_run):
        try:
            await asyncio.wait_for(dc_stop(bid), 10)
        except Exception:  # noqa: BLE001
            pass
    _dc_player.clear()
    for b in _dc_bots():
        if b.get("autostart", True):
            try:
                await dc_start(b["id"])
            except Exception as exc:  # noqa: BLE001
                print(f"[Bots] Start {b.get('name')}: {exc!r}", flush=True)
    _dc_sync["naechst"] = 0.0


@app.post("/api/umzug")
async def dcb_umzug(request: Request):
    """Jarvis gibt seine Discord-Bots ab: Tokens, Einstellungen, Automatik, Verläufe, Zugänge (devsven, Spotify, KI)."""
    d = await request.json()
    sec, kv = d.get("secrets") or {}, d.get("kv") or {}
    s = _secrets_load()
    for k in UMZUG_SECRETS:
        if k in sec:
            s[k] = sec[k]
    jv = d.get("jarvis") or {}
    url = str(jv.get("url") or "").strip().rstrip("/")
    if not url and jv.get("port") and request.client:
        host = request.client.host
        url = f"https://{'[' + host + ']' if ':' in host else host}:{int(jv['port'])}"
    if url:
        s["jarvis"] = {"url": url, "insecure": bool(jv.get("insecure", True))}
    _secrets_save(s)
    n = 0
    for k, v in kv.items():
        if isinstance(k, str) and (k.startswith(UMZUG_KV_PRE) or k in UMZUG_KV):
            _kv_set(k, v)
            n += 1
    _kv_set("sp_rt_gemeldet", s.get("spotify_refresh_token", ""))
    event(f"Umzug von Jarvis: {len(_dc_bots())} Bots, {n} Einträge übernommen, Jarvis unter {url or '?'}")
    asyncio.create_task(_bots_neu_starten())
    return JSONResponse({"ok": True, "bots": len(_dc_bots()), "eintraege": n, "jarvis_url": url})


@app.get("/api/export")
async def dcb_export():
    """Alles zurück an Jarvis (wenn die Bots wieder in Jarvis laufen sollen)."""
    return JSONResponse(_umzug_daten(), headers={"Cache-Control": "no-store"})


@app.post("/api/bots/aus")
async def dcb_bots_aus():
    """Beim Zurückholen: Bots hier stoppen und nicht mehr automatisch starten (sonst laufen sie doppelt)."""
    for bid in list(_dc_run):
        try:
            await asyncio.wait_for(dc_stop(bid), 10)
        except Exception:  # noqa: BLE001
            pass
    bl = _dc_bots()
    for b in bl:
        b["autostart"] = False
    _dc_save_bots(bl)
    _kv_set("dcb_abgegeben", time.time())
    return JSONResponse({"ok": True})


@app.post("/api/ki")
async def dcb_ki(request: Request):
    """Jarvis hat seine KI-Zugänge geändert: übernehmen, ohne die Bots neu zu starten. Eigene Schlüssel (ki_eigen) bleiben."""
    ki = [c for c in ((await request.json()).get("ki") or []) if isinstance(c, dict) and c.get("url") and c.get("model")]
    if not ki:
        return JSONResponse({"ok": False, "fehler": "Keine KI in der Liste."})
    s = _secrets_load()
    if s.get("ki") != ki:
        s["ki"] = ki
        _secrets_save(s)
        event(f"KI-Zugänge von Jarvis übernommen ({len(ki)})")
    return JSONResponse({"ok": True, "anzahl": len(ki)})


@app.post("/api/jarvis")
async def dcb_jarvis(request: Request):
    d = await request.json()
    s = _secrets_load()
    s["jarvis"] = {"url": str(d.get("url") or "").strip().rstrip("/"), "insecure": bool(d.get("insecure", True))}
    _secrets_save(s)
    r = await _jv_call("ping")
    return JSONResponse({"ok": True, "online": bool(r)})


@app.post("/api/alarm")
async def dcb_alarm(request: Request):
    """App-Überwachung in Jarvis meldet Störungen → Ankündigung in Discord (wie vorher in Jarvis)."""
    d = await request.json()
    if d.get("art") == "clear":
        alarm_clear(str(d.get("key") or ""))
    else:
        alarm_raise(str(d.get("key") or ""), str(d.get("level") or ""), str(d.get("source") or ""), str(d.get("text") or ""))
    return JSONResponse({"ok": True})


@app.post("/api/spotify")
async def dcb_spotify(request: Request):
    """Jarvis meldet einen neuen Spotify-Schlüssel (Spotify tauscht ihn manchmal aus, beide Seiten bleiben gleich)."""
    d = await request.json()
    s = _secrets_load()
    for k in ("spotify_client_id", "spotify_refresh_token"):
        if d.get(k):
            s[k] = d[k]
    _secrets_save(s)
    _sptok.clear()
    _kv_set("sp_rt_gemeldet", s.get("spotify_refresh_token", ""))
    return JSONResponse({"ok": True})


# ---------------- Brücke: regelmäßig bei Jarvis melden ----------------
def _yt_cookies_schreiben(text: str, h: str) -> None:
    """YouTube-Cookies von Jarvis übernehmen. Die Kopie bleibt hier, auch wenn Jarvis oder HA ausfallen."""
    if not text.startswith("# Netscape HTTP Cookie File"):
        return
    DC_DIR.mkdir(parents=True, exist_ok=True)
    (DC_DIR / "cookies.txt").write_text(text, encoding="utf-8")
    _kv_set("yt_hash", h)
    print("[Bots] YouTube-Cookies von Jarvis übernommen.", flush=True)


def _bs_heim(quelle: str) -> dict | None:
    """Heimweg: Jarvis lässt Home Assistant zuhause den Ton holen, der Bot spielt ihn von Jarvis (läuft im Hilfs-Thread)."""
    c = _jv_conf()
    if not c["url"] or _jv.get("online") is False:
        return None
    with httpx.Client(timeout=60.0, verify=not c["insecure"], follow_redirects=True) as hc:
        r = hc.post(c["url"] + "/j/discord/bruecke", json={"art": "heim_ton", "quelle": quelle},
                    headers={"X-Bot-Key": c["key"], "User-Agent": "DiscordBotServer/1.0"})
    j = r.json() if r.status_code == 200 else {"fehler": f"HTTP {r.status_code}"}
    if not isinstance(j, dict) or j.get("fehler") or not j.get("pfad"):
        raise RuntimeError(str((j or {}).get("fehler") or "keine Antwort"))
    # ffmpeg prüft das Zertifikat sonst selbst: Jarvis hat ein eigenes Zertifikat bzw. wird per IP erreicht
    # -> „certificate verify failed“, kein Ton (Sven 18.12.). Gleiche Regel wie die Brücke oben (verify=not insecure).
    from urllib.parse import urlsplit  # noqa: PLC0415
    host = urlsplit(c["url"]).hostname or ""
    ip = bool(_re.fullmatch(r"[0-9.]+|[0-9a-fA-F:]+", host))
    return {**j, "stream": c["url"] + j["pfad"], "tls_aus": bool(c["insecure"]) or ip}


_dc_heim_fn = _bs_heim


async def _jv_loop() -> None:
    await asyncio.sleep(5)
    while True:
        try:
            if _jv_conf()["url"]:
                yt = _dc_yt_status()
                r = await _jv_call("ping", status={"version": bot_version(), "bots": dcb_status()["bots"], "yt": yt},
                                   yt_hash=_kv_get("yt_hash", "") if yt.get("cookies") else "")
                if r:
                    if r.get("yt_cookies"):
                        _yt_cookies_schreiben(str(r["yt_cookies"]), str(r.get("yt_hash") or ""))
                    await _jv_flush()
                    s = _secrets_load()
                    rt = s.get("spotify_refresh_token", "")
                    if rt and rt != (_kv_get("sp_rt_gemeldet", "") or ""):  # hier ausgetauscht → Jarvis mitteilen
                        x = await _jv_call("spotify", spotify_refresh_token=rt)
                        if x and x.get("ok"):
                            _kv_set("sp_rt_gemeldet", rt)
        except Exception as exc:  # noqa: BLE001
            print(f"[Bots] Brücke: {exc!r}", flush=True)
        await asyncio.sleep(60 if _jv["online"] else 120)


# ---------------- Selbst-Update (wie Jarvis: im Hintergrund, wenn gerade keine Musik läuft) ----------------
_upd: dict = {"neu": "", "seit": 0.0, "t": 0.0, "fehler": ""}


async def _upd_neu() -> str:
    async with httpx.AsyncClient(timeout=20.0) as c:
        r = await c.get(f"https://api.github.com/repos/{DCB_REPO}/commits/{DCB_BRANCH}",
                        headers={"Accept": "application/vnd.github+json", "User-Agent": "DiscordBotServer"})
    sha = (r.json() or {}).get("sha", "") if r.status_code == 200 else ""
    return sha if _re.match(r"^[0-9a-f]{40}$", sha or "") else ""


# Versionsnummer X.Y.N statt Commit-Kürzel (wie Jarvis): X.Y in version-basis.txt, N zählt jeden Merge auf main,
# der Workflow version-tag.yml setzt das Tag vX.Y.N. Hier: Stand -> Nummer über die Tags (Platte als Zwischenspeicher).
VTAGS_CACHE = DATA_DIR / "version_tags.json"
_vtags: dict = {"map": None, "t": 0.0}


def _vtags_map() -> dict:
    if _vtags["map"] is None:
        try:
            _vtags["map"] = dict(_json.loads(VTAGS_CACHE.read_text(encoding="utf-8")).get("map") or {})
        except (OSError, ValueError, AttributeError, TypeError):
            _vtags["map"] = {}
    return _vtags["map"]


async def _vtags_refresh() -> None:
    _vtags_map()
    if time.time() - _vtags["t"] < 300:
        return
    _vtags["t"] = time.time()
    try:
        async with httpx.AsyncClient(timeout=10.0) as c:
            r = await c.get(f"https://api.github.com/repos/{DCB_REPO}/git/matching-refs/tags/v",
                            headers={"Accept": "application/vnd.github+json", "User-Agent": "DiscordBotServer"})
        if r.status_code != 200:
            return
        m = {}
        for x in r.json() or []:
            name, sha = str(x.get("ref", "")).rsplit("/", 1)[-1], str((x.get("object") or {}).get("sha", ""))
            if _re.fullmatch(r"v\d+\.\d+\.\d+", name) and _re.fullmatch(r"[0-9a-f]{40}", sha):
                m[sha] = name[1:]
        if m:
            _vtags["map"] = m
            VTAGS_CACHE.parent.mkdir(parents=True, exist_ok=True)
            VTAGS_CACHE.write_text(_json.dumps({"t": int(time.time()), "map": m}), encoding="utf-8")
    except (httpx.HTTPError, ValueError, OSError):
        pass


def _vname(sha: str) -> str:
    """Lesbare Version zu einem Stand ("1.0.3"), sonst das Commit-Kürzel."""
    sha = (sha or "").strip()
    if not sha or sha == "dev":
        return sha
    m = _vtags_map()
    return m.get(sha) or next((v for k, v in m.items() if len(sha) >= 7 and k.startswith(sha)), "") or sha[:7]


def bot_version() -> str:
    """Version dieses Botservers für Anzeigen (Status, Jarvis, devsven, Konsole)."""
    return _vname(BOT_VERSION)


def dcb_update_anfordern(sha: str, grund: str) -> None:
    _rad_merken()
    (DATA_DIR / "selfupdate.req").write_text(f"{sha}\n{grund}\n", encoding="utf-8")
    event(f"Update auf {_vname(sha)} ({grund}): Bots stoppen kurz und starten neu.")
    _dcb_beenden(42)


async def _upd_loop() -> None:
    await asyncio.sleep(120)
    while True:
        try:
            sha = await _upd_neu()
            await _vtags_refresh()
            _upd.update(t=time.time(), fehler="")
            if sha and BOT_VERSION not in ("dev", sha[:12]) and not sha.startswith(BOT_VERSION):
                if _upd["neu"] != sha:
                    _upd.update(neu=sha, seit=time.time())
                # Radio zählt nicht: es läuft endlos und geht nach dem Update von selbst weiter
                spielt = any(p.get("cur") and not p["cur"].get("radio") and not p.get("pause_t") for p in _dc_player.values())
                nacht = _dt.datetime.now(_tz()).hour == 4
                if DCB_AUTOUPDATE and (not spielt or (nacht and time.time() - _upd["seit"] > 6 * 3600)):
                    dcb_update_anfordern(sha, "automatisch")
        except Exception as exc:  # noqa: BLE001
            _upd.update(fehler=str(exc)[:200], t=time.time())
        await asyncio.sleep(1800)


# ---------------- Brücke Minecraft → devsven.de (23.12.2026, server/mc_bruecke.py) ----------------
# Die Minecraft-Server auf diesem Rechner fragen http://127.0.0.1:8791 statt der Webseite. Zur Webseite geht alle paar Sekunden EIN Aufruf.
DCB_MC_PORT = int(_env("DCB_MC_PORT", "8791") or 8791)
_mcb: dict = {"b": None}


def _mcb_basis() -> str:
    x = _dsv_sys()
    return (_re.sub(r"/_scripts/.*$", "", _sys_http_url(x["url"]).rstrip("/")) if x else "") or "https://devsven.de"


def _mcb_start() -> None:
    if DCB_MC_PORT <= 0:
        return
    try:
        import mc_bruecke  # noqa: PLC0415
        waechter = _env("DCB_START_PID", "")   # start.sh: gleiche Nummer auch nach einem Update, die Brücke läuft solange weiter
        _mcb["b"] = (mc_bruecke.starten_eigen(_mcb_basis, bot_version, DCB_MC_PORT, DATA_DIR, int(waechter)) if waechter.isdigit()
                     else mc_bruecke.starten(_mcb_basis, bot_version, port=DCB_MC_PORT))
    except Exception as exc:  # noqa: BLE001 - die Bots laufen auch ohne Brücke
        event(f"Minecraft-Brücke nicht gestartet: {exc}")


def _mcb_stand() -> dict | None:
    b = _mcb["b"]
    return {"port": DCB_MC_PORT, "laeuft": b.laeuft, **b.stand()} if b else None


# ---------------- Xbox-Freund-Bot (25.12.2026, server/xbox_bot.py) ----------------
# Eigener Prozess in data/xboxbot/, eigener Thread. Einstellungen und Befehle kommen von devsven.de › System › Xbox-Bot.
_xb: dict = {"b": None, "m": None}


def _xb_start() -> None:
    try:
        import xbox_bot  # noqa: PLC0415
        b = xbox_bot.XboxBot(DATA_DIR / "xboxbot")
        b.starten()
        _xb.update(b=b, m=xbox_bot)
    except Exception as exc:  # noqa: BLE001 - die Discord-Bots laufen auch ohne ihn
        event(f"Xbox-Bot nicht gestartet: {exc}")


def _xb_stand() -> dict | None:
    return _xb["b"].stand() if _xb["b"] else None


def _xb_text() -> str:
    return _xb["m"].text(_xb["b"].stand()) if _xb["b"] else "läuft nicht"


# ---------------- Einträge in der Konsole: Verbindungen (23.12.2026) ----------------
# Gemeldet wird nur ein Wechsel, der zwei Prüfungen lang hält. Kurze Aussetzer füllen die Konsole sonst.
_mld: dict = {"ist": {}, "kandidat": {}}


def _melder_stand() -> dict:
    """Name -> (geht, Grund), nur was schon einmal geprüft wurde. devsven.de meldet der Abgleich selbst."""
    o = {}
    if _jv_conf()["url"] and _jv["t"]:
        o["Jarvis"] = (bool(_jv["online"]), str(_jv["fehler"] or ""))
    for b in _dc_bots():
        r = _dc_run.get(b["id"]) or {}
        st = _dc_status(b["id"])
        if st in ("online", "aus", "fehler"):
            o[f"Bot {b.get('name')}"] = (st == "online", str(r.get("fehler") or st))
    return o


def _melder_pruefen() -> None:
    neu = _melder_stand()
    for k, (gut, grund) in neu.items():
        if _mld["ist"].get(k) == gut:
            _mld["kandidat"].pop(k, None)
        elif _mld["kandidat"].get(k) != gut:
            _mld["kandidat"][k] = gut
        else:
            erst = k not in _mld["ist"]
            _mld["ist"][k] = gut
            _mld["kandidat"].pop(k, None)
            if erst and k.startswith("Bot ") and (gut or grund == "aus"):
                continue   # „online“ meldet der Bot beim Start selbst, abgeschaltete Bots sind kein Fehler
            if gut:
                event(f"{k}: {'verbunden' if erst else 'wieder verbunden'}")
            else:
                event(f"{k}: nicht verbunden ({' '.join(grund.split())[:160] or 'ohne Grund'})")


async def _melder_loop() -> None:
    while True:
        await asyncio.sleep(15)
        try:
            _melder_pruefen()
        except Exception as exc:  # noqa: BLE001
            event(f"Konsole: {exc!r}")


# ---------------- AMP-Konsole ----------------
KONSOLE_BEFEHLE = (("status", "Überblick über alles"), ("bots", "alle Bots mit Zustand"), ("start NAME", "Bot starten"), ("stop NAME", "Bot anhalten"),
                   ("neustart NAME", "Bot neu starten"), ("schluessel", "Schlüssel für Jarvis anzeigen"), ("jarvis ADRESSE", "Adresse von Jarvis ändern"),
                   ("xbox start|stop|neustart", "Xbox-Freund-Bot steuern"),
                   ("update", "neue Version holen"), ("stop", "Botserver beenden"))


def _tafel(titel: str, zeilen) -> str:
    """Überschrift und Zeilen (Name, Wert) mit gerader zweiter Spalte"""
    zeilen = [(str(n), str(w)) for n, w in zeilen]
    breit = max((len(n) for n, _ in zeilen), default=0) + 2
    return "\n".join([f"──── {titel} " + "─" * max(4, 50 - len(titel)), *[f"  {n:<{breit}}{w}".rstrip() for n, w in zeilen], "─" * 56])


def _mcb_text() -> str:
    m = _mcb_stand()
    if not m:
        return "ausgeschaltet" if DCB_MC_PORT <= 0 else "läuft nicht"
    if not m["laeuft"]:
        return f"läuft nicht: {m['fehler'] or 'ohne Grund'}"
    if m["fehler"]:
        return f"läuft, aber devsven.de antwortet nicht ({m['fehler']})"
    return "läuft, " + (f"{m['server']} Server, je Minute {m['abfragen_min']:g} Abfragen in {m['aufrufe_min']:g} Aufrufen" if m["server"] else "noch kein Minecraft-Server verbunden")


def _status_tafel() -> str:
    s = dcb_status()
    j, d = s["jarvis"], s["devsven"]
    an = sum(b["status"] == "online" for b in s["bots"])
    wart = f", {j['warteschlange']} Einträge warten" if j["warteschlange"] else ""
    return _tafel(f"Devsven Botserver {s['version']}", [
        ("Bots", f"{an} von {len(s['bots'])} online" + (f", {s['spielt']} mit Musik" if s["spielt"] else "")),
        ("Jarvis", (f"{'online' if j['online'] else 'nicht erreichbar'} ({j['url']})" if j["url"] else "keine Adresse") + wart),
        ("devsven.de", "verbunden" if d["ok"] else (d["fehler"] or "nicht verbunden")),
        ("KI", ", ".join(c["anbieter"] or "?" for c in s["ki"]) or "nur über Jarvis"),
        ("Minecraft-Brücke", _mcb_text()),
        ("Xbox-Bot", _xb_text())])


def _bots_tafel() -> str:
    bots = dcb_status()["bots"]
    return _tafel("Bots", [(b["name"], " · ".join(x for x in (b["status"], f"{b['server']} Server", b["typ"], b["fehler"]) if x)) for b in bots]
                  or [("Noch keine Bots", "Umzug in Jarvis starten")])


async def _konsole(zeile: str) -> None:
    t = zeile.strip()
    cmd, _, rest = t.partition(" ")
    cmd, rest = cmd.lower(), rest.strip()
    if not cmd:
        return
    if cmd in ("hilfe", "help", "?"):
        print(_tafel("Befehle", KONSOLE_BEFEHLE), flush=True)
    elif cmd == "status":
        print(_status_tafel(), flush=True)
    elif cmd == "bots":
        print(_bots_tafel(), flush=True)
    elif cmd == "xbox":
        if rest and not (_xb["b"] and rest.lower() in ("start", "stop", "neustart") and _xb["b"].befehl(rest.lower())):
            print("So geht es: xbox start, xbox stop oder xbox neustart.", flush=True)
            return
        print(f"Xbox-Bot: {rest.lower() + ' angenommen' if rest else _xb_text()}", flush=True)
    elif cmd in ("start", "neustart", "stop") and rest:
        b = _dc_bot(rest)
        if not b:
            print(f"Bot „{rest}“ nicht gefunden.", flush=True)
            return
        if cmd != "start":
            await dc_stop(b["id"])
        r = await dc_start(b["id"]) if cmd != "stop" else {"meldung": "gestoppt"}
        print(f"{b['name']}: {r.get('meldung') or r.get('fehler') or 'ok'}", flush=True)
    elif cmd in ("schluessel", "schlüssel", "key"):
        print(f"Schlüssel für Jarvis: {_bot_key()}", flush=True)
    elif cmd == "jarvis" and rest:
        s = _secrets_load()
        s["jarvis"] = {"url": rest.rstrip("/"), "insecure": True}
        _secrets_save(s)
        r = await _jv_call("ping")
        print(f"Jarvis-Adresse gespeichert: {rest} ({'erreichbar' if r else 'nicht erreichbar: ' + _jv['fehler']})", flush=True)
    elif cmd == "update":
        sha = await _upd_neu()
        if not sha:
            print("GitHub nicht erreichbar.", flush=True)
        elif sha.startswith(BOT_VERSION):
            print("Schon aktuell.", flush=True)
        else:
            dcb_update_anfordern(sha, "Konsole")
    elif cmd in ("stop", "exit", "quit"):
        print("Botserver wird beendet ...", flush=True)
        _dcb_beenden(0)
    else:
        print(f"Den Befehl „{t}“ gibt es nicht. „hilfe“ zeigt alle Befehle.", flush=True)


def _konsole_lesen(loop) -> None:
    for zeile in _sys.stdin:
        asyncio.run_coroutine_threadsafe(_konsole(zeile), loop)


_server_ref: dict = {}
_EXIT = {"code": 0}


DCB_STOP_MAX = 6.0  # Sekunden: so lange darf das Beenden höchstens dauern (AMP „Stop“ soll nicht ewig hängen)


def _dcb_pot_aus() -> None:
    """Token-Helfer (Deno) mit beenden, sonst wartet AMP beim Stoppen auf ihn."""
    pr = _dc_pot_st.get("proc")
    if pr is not None and pr.poll() is None:
        try:
            pr.kill()
        except Exception:  # noqa: BLE001
            pass


def _dcb_beenden(code: int) -> None:
    _EXIT["code"] = code
    srv = _server_ref.get("srv")
    if code == 0:  # gewolltes Beenden (AMP „Stop“): start.sh startet dann nicht neu, auch wenn AMP hart beendet
        try:
            (Path(os.environ.get("DCB_DATA_DIR") or ".") / "stop.req").write_text(str(time.time()), encoding="ascii")
        except Exception:  # noqa: BLE001
            pass
    _dcb_pot_aus()
    if _xb["b"]:
        _xb["b"].beenden()

    def _notaus():  # hängt etwas (Sprachverbindung, yt-dlp im Hilfs-Thread, offene Verbindung): hart beenden
        time.sleep(DCB_STOP_MAX)
        print(f"Botserver beendet (nach {int(DCB_STOP_MAX)} s hart beendet).", flush=True)
        _dcb_pot_aus()
        if _xb["b"]:
            _xb["b"].toeten(0)
        os._exit(code)

    threading.Thread(target=_notaus, daemon=True, name="notaus").start()
    if srv:
        srv.should_exit = True
    else:
        os._exit(code)


@app.on_event("startup")
async def _dcb_startup() -> None:
    if os.environ.get("JARVIS_DISCORD_OFF"):
        return
    asyncio.create_task(_jv_loop())
    asyncio.create_task(_upd_loop())
    asyncio.create_task(_vtags_refresh())
    _mcb_start()
    _xb_start()
    asyncio.create_task(_melder_loop())
    asyncio.create_task(_kis_loop())
    if _sys.stdin and not _sys.stdin.isatty() and os.environ.get("DCB_KONSOLE", "1") == "1":
        threading.Thread(target=_konsole_lesen, args=(asyncio.get_running_loop(),), daemon=True).start()


# ---------------- Start ----------------
def _zertifikat() -> tuple[str, str] | None:
    """Eigenes Zertifikat (wie Jarvis): HTTPS, Jarvis prüft den Schlüssel, nicht das Zertifikat."""
    d = DATA_DIR / "cert"
    crt, key = d / "server.crt", d / "server.key"
    if crt.exists() and key.exists():
        return str(crt), str(key)
    try:
        from cryptography import x509  # noqa: PLC0415
        from cryptography.hazmat.primitives import hashes, serialization  # noqa: PLC0415
        from cryptography.hazmat.primitives.asymmetric import ec  # noqa: PLC0415
        from cryptography.x509.oid import NameOID  # noqa: PLC0415
    except ImportError:
        return None
    d.mkdir(parents=True, exist_ok=True)
    k = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "discord-bot-server")])
    now = _dt.datetime.now(_dt.timezone.utc)
    c = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(k.public_key())
         .serial_number(x509.random_serial_number()).not_valid_before(now - _dt.timedelta(days=1))
         .not_valid_after(now + _dt.timedelta(days=3650)).sign(k, hashes.SHA256()))
    key.write_bytes(k.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
    os.chmod(key, 0o600)
    crt.write_bytes(c.public_bytes(serialization.Encoding.PEM))
    return str(crt), str(key)


def _adressen() -> list[str]:
    out = [x.strip() for x in _env("DCB_PUBLIC_HOST", "").split(",") if x.strip()]
    try:
        import socket  # noqa: PLC0415
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("1.1.1.1", 80))
        out.append(s.getsockname()[0])
        s.close()
    except OSError:
        pass
    return out or ["127.0.0.1"]


def main() -> None:
    import uvicorn  # noqa: PLC0415
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    cert = _zertifikat()
    proto = "https" if cert else "http"
    config = uvicorn.Config(app, host=_env("DCB_HOST", "0.0.0.0"), port=DCB_PORT, log_level=_env("DCB_LOG_LEVEL", "warning"),
                            ssl_certfile=cert[0] if cert else None, ssl_keyfile=cert[1] if cert else None, timeout_graceful_shutdown=3)
    srv = uvicorn.Server(config)
    _server_ref["srv"] = srv
    _bot_key()
    gen = not len(_env("DCB_KEY", "").strip()) >= 16

    async def _bereit():
        while not srv.started:
            await asyncio.sleep(0.2)
        _server_ref["basis"] = f"{proto}://{_adressen()[0]}:{DCB_PORT}"
        print(f"Discord-Bot-Server bereit: {', '.join(f'{proto}://{a}:{DCB_PORT}' for a in _adressen())}", flush=True)
        for _ in range(50):   # die Brücke startet nebenher
            if DCB_MC_PORT <= 0 or not _mcb["b"] or _mcb["b"].laeuft or _mcb["b"].fehler:
                break
            await asyncio.sleep(0.2)
        zeilen = [("Bots", f"{len(_dc_bots())} eingerichtet, starten jetzt" if _dc_bots() else "noch keine, Umzug in Jarvis starten"), ("Jarvis", _jv_conf()["url"] or "noch nicht verbunden"),
                  ("Minecraft-Brücke", _mcb_text())]
        if gen and not _jv_conf()["url"]:
            zeilen.append(("Schlüssel", "„schluessel“ zeigt den Schlüssel für Jarvis"))
        print(_tafel(f"Devsven Botserver {bot_version()}", [*zeilen, ("Befehle", "„hilfe“ zeigt alle Befehle")]), flush=True)

    async def _run():
        asyncio.get_running_loop().create_task(_bereit())
        await srv.serve()
    asyncio.run(_run())
    print("Botserver beendet.", flush=True)
    _dcb_pot_aus()
    if _xb["b"]:
        _xb["b"].toeten()
    os._exit(_EXIT["code"])  # nicht auf Hilfs-Threads warten (yt-dlp, Token-Helfer)


import hashlib

# ---------------- Tickets im Interface von devsven.de (/Interface/Tickets) ----------------
# Jede Nachricht in einem offenen Ticket-Kanal geht als Verlauf an devsven.de (kv dct_verlauf, nach dem Abgleich gekürzt).
# devsven.de schickt „ticket_befehle“ (antworten, schliessen, oeffnen, zuweisen, prio, verlauf). Jeder Befehl läuft genau einmal;
# das Ergebnis geht als „ticket_erledigt“ zurück. Antworten aus dem Interface tragen DCT_FUSS und werden nicht doppelt gespiegelt.
DCT_FUSS = "Antwort über devsven.de"
DCT_PRIO = {"niedrig": "⚪", "normal": "🔵", "hoch": "🟠", "dringend": "🔴"}
DCT_FELDER = ("nr", "bid", "gid", "server", "ch", "uid", "name", "kat", "offen", "t", "zu", "zu_von", "bewertung", "quelle", "web_id",
              "zugewiesen", "prio", "nachrichten", "wieder")


def _dct_msg(t: dict, msg, befehl: str = "") -> dict:
    emb = []
    for e in getattr(msg, "embeds", None) or []:
        x = " · ".join(s for s in (getattr(e, "title", "") or "", getattr(e, "description", "") or "") if s).strip()
        if x:
            emb.append(x[:1900])
    anh = [{"name": str(getattr(a, "filename", "") or "Datei")[:120], "url": str(getattr(a, "url", "") or ""),
            "bild": str(getattr(a, "content_type", "") or "").startswith("image/")} for a in (getattr(msg, "attachments", None) or [])]
    au = msg.author
    ts = getattr(msg, "created_at", None)
    return {"nr": int(t["nr"]), "mid": str(msg.id), "von": str(getattr(au, "display_name", "") or getattr(au, "name", ""))[:80],
            "uid": str(getattr(au, "id", "")), "bot": bool(getattr(au, "bot", False)), "text": str(msg.content or "")[:3900],
            "embeds": emb[:3], "anhaenge": anh[:10], "t": ts.timestamp() if ts else time.time(), "befehl": befehl}


def _dct_add(items: list) -> None:
    if not items:
        return
    q = _kv_get("dct_verlauf", []) or []
    q.extend(items)
    _kv_set("dct_verlauf", q[-1500:])


def _dct_ist_eigene(cl, msg) -> bool:
    me = getattr(cl, "user", None)
    if not me or getattr(msg.author, "id", None) != me.id:
        return False
    return any(getattr(getattr(e, "footer", None), "text", "") == DCT_FUSS for e in (msg.embeds or []))


_dct_prev_msg = _DCA_EV["message"]


async def _dct_ev_message(b, cl, msg):
    try:
        t = _dca_ticket_by_ch(msg.channel.id) if getattr(msg, "guild", None) else None
        if t and t.get("offen") and not _dct_ist_eigene(cl, msg):
            _dct_add([_dct_msg(t, msg)])
    except Exception as exc:  # noqa: BLE001
        print(f"[Discord] Ticket-Verlauf: {exc!r}", flush=True)
    return await _dct_prev_msg(b, cl, msg)


_DCA_EV["message"] = _dct_ev_message


def _dct_view(nr: int):
    discord = _dc_lib()
    v = discord.ui.View(timeout=None)
    v.add_item(discord.ui.Button(custom_id=f"dca:tk:zu:{nr}", label="Ticket schließen", emoji="🔒", style=discord.ButtonStyle.danger))
    return v


async def _dct_befehl(c: dict) -> dict:
    """Ein Befehl aus /Interface/Tickets."""
    discord = _dc_lib()
    was = str(c.get("was") or "")
    nr = int(_re.sub(r"\D", "", str(c.get("nr") or "0")) or 0)
    von = str(c.get("von") or "devsven.de").strip()[:60] or "devsven.de"
    t = next((x for x in _dca_tickets() if x.get("nr") == nr), None)
    if not t:
        return {"fehler": f"Ticket #{nr} gibt es nicht."}
    b = next((x for x in _dc_bots() if x["id"] == t.get("bid")), None) or _dc_bot("")
    if not b:
        return {"fehler": "Kein Bot für dieses Ticket."}
    cl = _dca_client(b)
    g = cl.get_guild(int(t["gid"])) if str(t.get("gid") or "").isdigit() else None
    if not g:
        return {"fehler": "Der Discord-Server des Tickets ist nicht erreichbar."}
    ch = g.get_channel(int(t["ch"])) if str(t.get("ch") or "").isdigit() else None
    if was == "oeffnen":
        if t.get("offen") and ch:
            return {"ok": True, "meldung": f"Ticket #{nr} ist schon offen."}
        m = g.get_member(int(t["uid"])) if str(t.get("uid") or "").isdigit() else None
        ch, team = await _dca_ticket_kanal(b, g, f"ticket-{nr:04d}-{t.get('name') or 'wieder'}", m, str(t.get("kat") or ""))
        t.update(ch=str(ch.id), offen=True, wieder=time.time())
        t.pop("zu", None)
        _dca_ticket_save(t)
        wer = " ".join(x for x in ((m.mention if m else ""), (team.mention if team else "")) if x)
        await ch.send(f"{wer}\n🔓 **Ticket #{nr} · {t.get('kat')}** wurde von {von} über devsven.de wieder geöffnet.".strip(), view=_dct_view(nr))
        _dca_log(b, g, "tickets", f"Ticket #{nr} wieder geöffnet (devsven.de): {ch.mention}", von)
        return {"ok": True, "meldung": f"Ticket #{nr} ist wieder offen: #{ch.name}", "ch": str(ch.id)}
    if not t.get("offen") or not ch:
        return {"fehler": f"Ticket #{nr} ist nicht offen."}
    if was == "schliessen":
        grund = str(c.get("grund") or "").strip()[:300]
        r = await dca_ticket_close(b, nr, None, f"über devsven.de von {von}" + (f": {grund}" if grund else ""))
        if r.get("ok"):
            t2 = next((x for x in _dca_tickets() if x.get("nr") == nr), None)
            if t2:
                t2["zu_von"] = von
                _dca_ticket_save(t2)
        return r
    if was == "antworten":
        text = str(c.get("text") or "").strip()[:3900]
        if not text:
            return {"fehler": "Leere Antwort."}
        em = discord.Embed(description=text, color=0x3FB6FF)
        em.set_author(name=f"{von} · devsven.de")
        em.set_footer(text=DCT_FUSS)
        ping = f"<@{t['uid']}>" if c.get("erwaehnen") and str(t.get("uid") or "").isdigit() else None
        m = await ch.send(content=ping, embed=em)
        e = _dct_msg(t, m, str(c.get("id") or ""))
        e.update(von=von, text=text, embeds=[], web=True)
        _dct_add([e])
        if t.get("web_id"):
            _dca_web_antwort(t, von, text)
        return {"ok": True, "meldung": f"Antwort in Ticket #{nr} gesendet.", "mid": str(m.id)}
    if was == "zuweisen":
        an = str(c.get("an") or "").strip()[:60]
        t["zugewiesen"] = an
        _dca_ticket_save(t)
        await ch.send(f"📌 Ticket #{nr} ist jetzt bei **{an}**." if an else f"📌 Ticket #{nr}: Zuweisung aufgehoben.")
        return {"ok": True, "meldung": f"Ticket #{nr}: " + (f"zugewiesen an {an}." if an else "Zuweisung aufgehoben.")}
    if was == "prio":
        p = str(c.get("prio") or "normal")
        if p not in DCT_PRIO:
            return {"fehler": "Priorität: niedrig, normal, hoch oder dringend."}
        t["prio"] = p
        _dca_ticket_save(t)
        await ch.send(f"{DCT_PRIO[p]} Priorität von Ticket #{nr}: **{p}**")
        return {"ok": True, "meldung": f"Ticket #{nr}: Priorität {p}."}
    if was == "verlauf":
        items = []
        async for m in ch.history(limit=500, oldest_first=True):
            items.append(_dct_msg(t, m))
        _dct_add(items)
        return {"ok": True, "meldung": f"Ticket #{nr}: {len(items)} Nachrichten geholt."}
    return {"fehler": f"Unbekannter Ticket-Befehl „{was}“."}


_dct_prev_raus = _dca_sync_raus


def _dca_sync_raus() -> dict:  # noqa: F811 - + Ticket-Verlauf, volle Ticketliste (bei Änderung), Ergebnisse der Ticket-Befehle
    out = _dct_prev_raus()
    v = (_kv_get("dct_verlauf", []) or [])[:150]
    if v:
        out["ticket_verlauf"] = v
    tk = [{k: t.get(k) for k in DCT_FELDER} for t in _dca_tickets()[-300:]]
    h = hashlib.md5(_json.dumps(tk, sort_keys=True, default=str).encode("utf-8")).hexdigest()
    if h != _dc_sync.get("dct_hash") or time.time() - float(_dc_sync.get("dct_t") or 0) > 300:
        out["tickets_voll"] = tk
        out["_dct_hash"] = h
    er = (_kv_get("dct_erledigt", []) or [])[:100]
    if er:
        out["ticket_erledigt"] = er
    return out


_dct_prev_rein = _dca_sync_rein


async def _dca_sync_rein(j: dict, raus: dict) -> None:  # noqa: F811 - + Ticket-Befehle aus /Interface/Tickets
    await _dct_prev_rein(j, raus)
    for k, n in (("dct_verlauf", len(raus.get("ticket_verlauf") or [])), ("dct_erledigt", len(raus.get("ticket_erledigt") or []))):
        if n:
            _kv_set(k, (_kv_get(k, []) or [])[n:])
    if "_dct_hash" in raus:
        _dc_sync["dct_hash"] = raus["_dct_hash"]
        _dc_sync["dct_t"] = time.time()
    for c in j.get("ticket_befehle") or []:
        if not isinstance(c, dict) or not str(c.get("id") or "").strip():
            continue
        cid = str(c["id"])[:40]
        fertig = _kv_get("dct_fertig", []) or []
        if cid in fertig:
            continue
        try:
            r = await _dct_befehl(c)
        except Exception as exc:  # noqa: BLE001
            r = {"fehler": str(exc)[:300]}
        _kv_set("dct_fertig", (fertig + [cid])[-500:])
        er = _kv_get("dct_erledigt", []) or []
        er.append({"id": cid, "nr": c.get("nr"), "was": c.get("was"), **r, "t": time.time()})
        _kv_set("dct_erledigt", er[-300:])


# ---------------- Tickets einfach einstellen: klare Felder + „Ticketsystem einrichten“ mit einem Klick ----------------
DCA_BEREICHE["tickets"]["text"] = ("So geht's: 1) Unten bei Einmal-Aktionen „🪄 Ticketsystem einrichten“ – legt Kategorie, Team-Rolle und "
                                   "Protokoll-Kanal an und postet den Ticket-Knopf. 2) Leute ins Team (Rolle geben). 3) Tickets bearbeiten "
                                   "in Discord oder auf devsven.de → Interface → Tickets (Verlauf, Antworten, Zuweisen, Priorität).")
for _f in DCA_BEREICHE["tickets"]["felder"]:
    _f.setdefault("hilfe", {"an": "Aus = der Ticket-Knopf öffnet keine neuen Tickets.",
                            "kategorie": "Hier entstehen die privaten Ticket-Kanäle. Leer = Kategorie „Tickets“ wird angelegt.",
                            "team": "Wer diese Rolle hat, sieht alle Tickets und darf sie schließen.",
                            "kategorien": "Je Zeile eine Art. Erscheint als Auswahl am Ticket-Knopf.",
                            "log_kanal": "Nach dem Schließen landet hier der Verlauf als Datei. Am besten ein Kanal nur fürs Team.",
                            "web": "Fehlermeldungen aus devsven.de werden automatisch zu Tickets.",
                            "web_kanal": "Optional: hier kommt ein Hinweis, wenn eine neue Fehlermeldung eintrifft."}.get(_f["k"], ""))

DCA_AKTIONEN.insert(0, {"id": "ticket_einrichten", "name": "Ticketsystem einrichten", "icon": "🪄", "paket": "9A",
                        "rechte": ["manage_channels", "manage_roles", "send_messages"],
                        "felder": [{"k": "kanal", "typ": "kanal", "name": "Wo der Ticket-Knopf hin soll (z. B. #support)", "pflicht": True},
                                   {"k": "team", "typ": "text", "name": "Team-Rolle (gibt es sie nicht, wird sie angelegt)", "std": "Ticket-Team"},
                                   {"k": "arten", "typ": "liste", "name": "Ticket-Arten (je Zeile)", "std": ["App-Fehler", "Firmware", "Frage"]},
                                   {"k": "text", "typ": "textarea", "name": "Text am Knopf",
                                    "std": "Brauchst du Hilfe? Wähle die Art und es öffnet sich ein privates Ticket nur für dich und das Team."}]})
DCA_AKT.update({a["id"]: a for a in DCA_AKTIONEN})


async def dct_einrichten(b: dict, g, w: dict) -> dict:
    """Alles für Tickets in einem Schritt: Kategorie, Team-Rolle, Protokoll-Kanal, Einstellungen, Ticket-Knopf."""
    discord = _dc_lib()
    if g is None:
        return {"fehler": "Kein Discord-Server gefunden."}
    ziel = _dca_ch(g, str(w.get("kanal") or ""))
    if not ziel:
        return {"fehler": "Den Kanal für den Ticket-Knopf finde ich nicht."}
    c = _dca_cfg(b)["tickets"]
    schritte = []
    tname = str(w.get("team") or "Ticket-Team").strip()[:90] or "Ticket-Team"
    team = _dca_rolle(g, c["team"]) or _dca_rolle(g, tname)
    if not team:
        team = await g.create_role(name=tname, mentionable=True, reason="Ticketsystem einrichten")
        schritte.append(f"Rolle @{team.name} angelegt")
    cat = _dca_ch(g, c["kategorie"], "kategorie") or next((x for x in g.categories if _pc_norm(x.name) == "tickets"), None)
    if not cat:
        cat = await g.create_category("Tickets", reason="Ticketsystem einrichten")
        schritte.append("Kategorie „Tickets“ angelegt")
    log = _dca_ch(g, c["log_kanal"])
    if not log:
        ow = {g.default_role: discord.PermissionOverwrite(view_channel=False),
              g.me: discord.PermissionOverwrite(view_channel=True, send_messages=True, attach_files=True),
              team: discord.PermissionOverwrite(view_channel=True, read_message_history=True)}
        log = await g.create_text_channel("ticket-protokoll", category=cat, overwrites=ow, reason="Ticketsystem einrichten")
        schritte.append("Kanal #ticket-protokoll angelegt (nur Team)")
    arten = _dca_wert({"typ": "liste"}, w.get("arten")) or c["kategorien"] or ["Frage"]
    _dca_set(b["id"], "tickets", {"an": True, "team": f"<@&{team.id}>", "kategorie": f"<#{cat.id}>", "log_kanal": f"<#{log.id}>", "kategorien": arten})
    r = await dca_ticket_panel(_dc_bot(b["id"]) or b, g, f"<#{ziel.id}>", str(w.get("text") or ""))
    if r.get("fehler"):
        return r
    schritte.append(f"Ticket-Knopf in #{ziel.name} gepostet")
    _dca_log(b, g, "tickets", "Ticketsystem eingerichtet: " + ", ".join(schritte), "devsven.de", posten=False)
    return {"ok": True, "meldung": "Ticketsystem fertig: " + ", ".join(schritte) + ". Bearbeiten: devsven.de → Interface → Tickets."}


_dct_prev_aktion = _dca_aktion


async def _dca_aktion(bot: str, was: str, w: dict, von: str = "Jarvis") -> dict:  # noqa: F811 - + Ticketsystem einrichten
    if was != "ticket_einrichten":
        return await _dct_prev_aktion(bot, was, w, von)
    try:
        b = _dca_bot_by_any(bot)
        cl = _dca_client(b)
        return await dct_einrichten(b, _dca_g_for(cl, dict(w or {})), dict(w or {}))
    except RuntimeError as exc:
        return {"fehler": str(exc)[:300]}
    except Exception as exc:  # noqa: BLE001
        print(f"[Discord] Ticketsystem einrichten: {exc!r}", flush=True)
        return {"fehler": f"Ging nicht: {str(exc)[:200]}"}



# ---------------- Eigene Cronjobs (angelegt auf devsven.de › System › Cronjobs, 18.12.2026) ----------------
# devsven.de schickt beim Abgleich die Liste „cronjobs“ (immer komplett) und „cron_jetzt“ (Knopf „Jetzt ausführen“).
# Der Botserver prüft alle 20 s, welche Jobs in dieser Minute dran sind (Cron mit 5 Teilen, Zeitzone wie die Automatik),
# und führt sie aus: Art „url“ = Adresse aufrufen (nur https, keine internen Adressen), Art „discord“ = ein Befehl wie
# von der Discord-Seite (Nachricht, Abspielen, Start/Stopp …). Ergebnisse gehen beim nächsten Abgleich als „cron_laeufe“ zurück.
import ipaddress as _ipaddress
import socket as _socket

DCC_DISCORD = {"nachricht", "play", "steuern", "start", "stop", "neustart", "beitreten", "verlassen", "aufraeumen", "rolle", "auto"}
DCC_METHODEN = ("GET", "POST", "HEAD")
_dcc_laeuft: set = set()


def _dcc_jobs() -> list:
    j = _kv_get("dcc_jobs", []) or []
    return [x for x in j if isinstance(x, dict) and x.get("id")]


def _dcc_adresse_ok(url: str) -> str:
    """Leer = in Ordnung, sonst Grund. Nur https und keine Adressen im eigenen Netz (Schutz für AMP-Panel & Co.)."""
    try:
        u = urlparse(url)
    except ValueError:
        return "Adresse ist ungültig."
    if u.scheme != "https" or not u.hostname:
        return "Nur https://-Adressen sind erlaubt."
    try:
        infos = _socket.getaddrinfo(u.hostname, u.port or 443, proto=_socket.IPPROTO_TCP)
    except OSError:
        return f"Den Namen „{u.hostname}“ finde ich nicht (DNS)."
    for i in infos:
        ip = _ipaddress.ip_address(i[4][0])
        if not ip.is_global or ip.is_multicast:
            return f"„{u.hostname}“ zeigt auf eine interne Adresse ({ip}) – nicht erlaubt."
    return ""


async def _dcc_url(job: dict) -> dict:
    url = str(job.get("url") or "").strip()
    grund = await asyncio.to_thread(_dcc_adresse_ok, url)
    if grund:
        return {"ok": False, "meldung": grund}
    m = str(job.get("methode") or "GET").upper()
    m = m if m in DCC_METHODEN else "GET"
    kopf = {"User-Agent": "Devsven-Bot-Server-Cron/1"}
    for z in str(job.get("kopf") or "").splitlines()[:10]:
        if ":" in z:
            k, v = z.split(":", 1)
            if k.strip():
                kopf[k.strip()[:60]] = v.strip()[:500]
    body = str(job.get("body") or "")
    to = max(5.0, min(300.0, float(job.get("timeout") or 30)))
    t0 = time.time()
    try:
        async with httpx.AsyncClient(timeout=to, follow_redirects=False) as hc:
            if m == "POST":
                if body.lstrip().startswith(("{", "[")):
                    kopf.setdefault("Content-Type", "application/json")
                elif body:
                    kopf.setdefault("Content-Type", "application/x-www-form-urlencoded")
                r = await hc.request(m, url, headers=kopf, content=body.encode("utf-8"))
            else:
                r = await hc.request(m, url, headers=kopf)
    except httpx.TimeoutException:
        return {"ok": False, "meldung": f"Keine Antwort nach {int(to)} s.", "ms": int((time.time() - t0) * 1000)}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "meldung": f"Nicht erreichbar: {str(exc)[:200] or type(exc).__name__}", "ms": int((time.time() - t0) * 1000)}
    ms = int((time.time() - t0) * 1000)
    text = ""
    if m != "HEAD":
        text = " ".join(r.text[:400].split())[:300]
    ok = r.status_code < 400
    return {"ok": ok, "status": r.status_code, "ms": ms, "meldung": (f"HTTP {r.status_code}" + (f" · {text}" if text else ""))[:300]}


async def _dcc_discord(job: dict) -> dict:
    c = job.get("befehl") if isinstance(job.get("befehl"), dict) else {}
    if str(c.get("aktion") or "") not in DCC_DISCORD:
        return {"ok": False, "meldung": "Diese Discord-Aktion geht als Cronjob nicht."}
    c = dict(c, von="Cronjob „" + str(job.get("name") or job.get("id")) + "“")
    t0 = time.time()
    r = await _dc_befehl(c)
    return {"ok": not r.get("fehler") and r.get("ok", True) is not False, "ms": int((time.time() - t0) * 1000),
            "meldung": str(r.get("fehler") or r.get("meldung") or "Erledigt.")[:300]}


_dcc_gemeldet: dict = {}


def _dcc_melden(job: dict, r: dict, wie: str) -> None:
    """Konsole: jeder Wechsel zwischen Erfolg und Fehler und jeder Start von Hand sofort, sonst höchstens einmal je Stunde."""
    jid, ok = str(job.get("id")), bool(r.get("ok"))
    war, t = _dcc_gemeldet.get(jid, (None, 0.0))
    if wie == "plan" and war == ok and time.time() - t < 3600:
        return
    _dcc_gemeldet[jid] = (ok, time.time())
    grund = "" if ok else ": " + " ".join(str(r.get("meldung") or "ohne Grund").split())[:160]
    print(f"[Cron] „{job.get('name') or jid}“ {'erledigt' if ok else 'fehlgeschlagen'}{grund}", flush=True)


async def dcc_ausfuehren(job: dict, wie: str = "plan") -> dict:
    jid = str(job.get("id"))
    if jid in _dcc_laeuft:
        return {"ok": False, "meldung": "Läuft noch vom letzten Mal."}
    _dcc_laeuft.add(jid)
    t = time.time()
    try:
        r = await (_dcc_discord(job) if job.get("art") == "discord" else _dcc_url(job))
    except Exception as exc:  # noqa: BLE001
        print(f"[Cron] {jid}: {exc!r}", flush=True)
        r = {"ok": False, "meldung": f"Fehler: {str(exc)[:200]}"}
    finally:
        _dcc_laeuft.discard(jid)
    _dcc_melden(job, r, wie)
    lauf = {"job": jid, "t": int(t), "wie": wie, "ok": bool(r.get("ok")), "status": r.get("status"), "ms": r.get("ms"), "meldung": r.get("meldung", "")}
    q = _kv_get("dcc_laeufe", []) or []
    q.append(lauf)
    _kv_set("dcc_laeufe", q[-300:])
    return lauf


async def _dcc_tick() -> None:
    now = _dca_now()
    slot = now.replace(second=0, microsecond=0)
    zuletzt = _kv_get("dcc_zuletzt", {}) or {}
    neu = False
    for job in _dcc_jobs():
        jid = str(job["id"])
        if not job.get("an", True) or float(zuletzt.get(jid) or 0) >= slot.timestamp():
            continue
        if not _dca_cron_ok(str(job.get("cron") or ""), slot):
            continue
        zuletzt[jid] = slot.timestamp()
        neu = True
        asyncio.create_task(dcc_ausfuehren(job, "plan"))
    if neu:
        _kv_set("dcc_zuletzt", {k: v for k, v in zuletzt.items() if any(str(j["id"]) == k for j in _dcc_jobs())})


async def _dcc_loop() -> None:
    while True:
        await asyncio.sleep(20)
        try:
            await _dcc_tick()
        except Exception as exc:  # noqa: BLE001
            print(f"[Cron] Planer: {exc!r}", flush=True)


@app.on_event("startup")
async def _dcc_startup() -> None:
    if os.environ.get("JARVIS_DISCORD_OFF"):
        return
    asyncio.create_task(_dcc_loop())


_dcc_prev_raus = _dca_sync_raus


def _dca_sync_raus() -> dict:  # noqa: F811 - + Ergebnisse der Cronjobs
    out = _dcc_prev_raus()
    out["cron_kann"] = 1
    q = (_kv_get("dcc_laeufe", []) or [])[:150]
    if q:
        out["cron_laeufe"] = q
    return out


_dcc_prev_rein = _dca_sync_rein


async def _dca_sync_rein(j: dict, raus: dict) -> None:  # noqa: F811 - + Cronjobs von devsven.de
    await _dcc_prev_rein(j, raus)
    n = len(raus.get("cron_laeufe") or [])
    if n:
        _kv_set("dcc_laeufe", (_kv_get("dcc_laeufe", []) or [])[n:])
    if isinstance(j.get("cronjobs"), list):
        jobs = []
        for x in j["cronjobs"][:200]:
            if isinstance(x, dict) and str(x.get("id") or "").strip():
                jobs.append({k: x.get(k) for k in ("id", "name", "an", "cron", "art", "url", "methode", "kopf", "body", "timeout", "befehl")})
        _kv_set("dcc_jobs", jobs)
    for c in j.get("cron_jetzt") or []:
        if not isinstance(c, dict) or not str(c.get("id") or "").strip():
            continue
        cid = str(c["id"])[:40]
        fertig = _kv_get("dcc_fertig", []) or []
        if cid in fertig:
            continue
        _kv_set("dcc_fertig", (fertig + [cid])[-300:])
        job = next((x for x in _dcc_jobs() if str(x["id"]) == str(c.get("job"))), None)
        if job:
            asyncio.create_task(dcc_ausfuehren(job, "hand"))


# ---------------------------------------------------------------------------------------------------------------------
# Minecraft-Chat (22.12.2026): Schreibt jemand in den Kanal, den devsven.de beim Abgleich als mc_chat_kanal nennt, geht die
# Nachricht sofort an devsven.de (Aktion mc_chat) und von dort ins Spiel. Vom Spiel nach Discord schickt das Plugin selbst.
# ---------------------------------------------------------------------------------------------------------------------
_mcc: dict = {"kanal": "", "gesehen": [], "schlange": None}
_mcc_prev_msg = _DCA_EV["message"]
_mcc_prev_rein = _dca_sync_rein


async def _dca_sync_rein(j: dict, raus: dict) -> None:  # noqa: F811 - + Kanal für den Minecraft-Chat
    await _mcc_prev_rein(j, raus)
    if "mc_chat_kanal" in j:
        _mcc["kanal"] = "".join(c for c in str(j.get("mc_chat_kanal") or "") if c.isdigit())


async def _mcc_senden() -> None:
    """Der Reihe nach, damit die Nachrichten im Spiel in der richtigen Reihenfolge stehen."""
    q = _mcc["schlange"]
    while not q.empty():
        d = q.get_nowait()
        try:
            await _dc_dsv("mc_chat", **d)
        except Exception as exc:  # noqa: BLE001
            print(f"[Discord] Minecraft-Chat: {exc!r}", flush=True)


async def _mcc_ev_message(b, cl, msg):
    try:
        a = msg.author
        if (_mcc["kanal"] and getattr(msg, "guild", None) and str(msg.channel.id) == _mcc["kanal"]
                and not getattr(msg, "webhook_id", None) and not a.bot and msg.id not in _mcc["gesehen"]):
            text = " ".join(str(msg.clean_content or "").split())
            if msg.attachments:
                text = (text + " [Anhang]").strip()
            if text:  # leer = Bot darf den Text nicht lesen; dann darf es ein anderer Bot versuchen
                _mcc["gesehen"] = (_mcc["gesehen"] + [msg.id])[-200:]
                if _mcc["schlange"] is None:
                    _mcc["schlange"] = asyncio.Queue(maxsize=50)
                    _mcc["lauf"] = None
                if not _mcc["schlange"].full():
                    _mcc["schlange"].put_nowait({"kanal": _mcc["kanal"], "discord_id": str(a.id), "name": str(a.display_name)[:32], "text": text[:256]})
                if _mcc["lauf"] is None or _mcc["lauf"].done():
                    _mcc["lauf"] = asyncio.create_task(_mcc_senden())
    except Exception as exc:  # noqa: BLE001
        print(f"[Discord] Minecraft-Chat: {exc!r}", flush=True)
    return await _mcc_prev_msg(b, cl, msg)


_DCA_EV["message"] = _mcc_ev_message


# ---------------- Minecraft-Ränge ↔ Discord-Rollen (/Interface/Minecraft → Berechtigungen) ----------------
# devsven.de ordnet jedem Minecraft-Rang vorhandene Discord-Rollen zu (hier wird nie eine Rolle angelegt).
# Hin: Rollen aller verbundenen Konten melden (mc_rollen). Zurück: wen beobachten (mc_konten) und wer eine Rolle
# bekommt oder verliert (mc_soll {discord_id: {geben: [Rollen, erste mögliche zählt], nehmen: [Rollen]}}).
# Verbunden wird im Spiel mit /verbinden, dann hier mit /minecraft <Code>. Ein devsven.de-Konto ist nicht nötig.
DCM_TAKT_S = 30.0  # Rollen neu lesen
DCM_VOLL_S = 300.0  # auch ohne Änderung wieder schicken
DCM_GEFAHR = ("administrator", "manage_guild", "manage_roles")  # Rollen mit diesen Rechten vergibt der Bot nie automatisch
_dcm: dict = {"t": 0.0, "mitglieder": {}, "rollen": [], "weg": [], "hash": "", "gesendet": 0.0, "log": {}}


def _dcm_konten() -> list[str]:
    ids = set(_dc_links()) | {str(x) for x in (_kv_get("discord_mc_konten", []) or [])}
    return sorted(i for i in ids if i.isdigit())


def _dcm_server():
    """Jeder Discord-Server einmal: (Client, Server) über alle laufenden Bots."""
    gesehen = set()
    for b in _dc_bots():
        cl = (_dc_run.get(b["id"]) or {}).get("client")
        if not cl or _dc_status(b["id"]) != "online":
            continue
        for g in cl.guilds:
            if g.id not in gesehen and not getattr(g, "unavailable", False):
                gesehen.add(g.id)
                yield cl, g


def _dcm_gebbar(g, r) -> bool:
    """Darf ein Bot diese Rolle vergeben? Irgendein laufender Bot auf dem Server mit „Rollen verwalten“ und höherer Rolle."""
    if r.is_default() or r.managed or any(getattr(r.permissions, k, False) for k in DCM_GEFAHR):
        return False
    return _dcm_geber(g.id, r.id) is not None


def _dcm_geber(gid: int, rid: int):
    """(Server, Rolle) aus Sicht des ersten Bots, der die Rolle vergeben darf."""
    for b in _dc_bots():
        cl = (_dc_run.get(b["id"]) or {}).get("client")
        if not cl or _dc_status(b["id"]) != "online":
            continue
        for g in cl.guilds:
            if g.id != gid or g.me is None or not g.me.guild_permissions.manage_roles:
                continue
            r = next((x for x in g.roles if x.id == rid), None)
            if r is not None and r < g.me.top_role:
                return g, r
    return None


async def _dcm_mitglied(cl, g, did: str):
    """Mitglied oder None (nicht auf dem Server). Ohne Mitglieder-Intent ist der Zwischenspeicher veraltet, dann immer frisch holen."""
    if getattr(cl.intents, "members", False):
        m = g.get_member(int(did))
        if m is not None:
            return m
    try:
        return await g.fetch_member(int(did))
    except Exception as exc:  # noqa: BLE001
        if getattr(exc, "status", 0) == 404:
            return None
        raise


async def dcm_rollen_lesen() -> None:
    """Rollen aller verbundenen Konten über alle laufenden Bots. Nicht lesbare Konten bleiben, wie sie waren."""
    mitglieder, rollen, unklar, da, gesehen = {}, {}, set(), set(), False
    for cl, g in _dcm_server():
        gesehen = True
        for r in g.roles:
            booster = bool(getattr(r, "is_premium_subscriber", lambda: False)())
            if not r.is_default() and (not r.managed or booster):
                rollen[str(r.id)] = {"id": str(r.id), "name": r.name[:100], "server": g.name[:100], "gebbar": _dcm_gebbar(g, r)}
        for did in _dcm_konten():
            try:
                m = await _dcm_mitglied(cl, g, did)
            except Exception:  # noqa: BLE001
                unklar.add(did)
                continue
            l = mitglieder.setdefault(did, [])
            if m is not None:
                da.add(did)
                l += [str(r.id) for r in m.roles if not r.is_default()]
    if not gesehen:
        return
    for did in unklar:
        if did in _dcm["mitglieder"]:
            mitglieder[did] = _dcm["mitglieder"][did]
            if did not in _dcm["weg"]:
                da.add(did)
        else:
            mitglieder.pop(did, None)
    _dcm.update(mitglieder={k: sorted(set(v)) for k, v in mitglieder.items()}, weg=sorted(k for k in mitglieder if k not in da),
                rollen=sorted(rollen.values(), key=lambda x: (x["server"], x["name"])), bereit=True)


async def dcm_soll(soll) -> int:
    """Rollen geben/nehmen, wie devsven.de es aus den Minecraft-Rängen berechnet hat. Mehrfach dasselbe schadet nicht."""
    n = 0
    if not isinstance(soll, dict):
        return 0
    for did, x in list(soll.items())[:200]:
        if not str(did).isdigit() or not isinstance(x, dict):
            continue
        for aktion in ("nehmen", "geben"):
            for rid in [str(r) for r in (x.get(aktion) or []) if str(r).isdigit()]:
                g0, r0 = next(((g, r) for _, g in _dcm_server() for r in g.roles if r.id == int(rid)), (None, None))
                if r0 is None or not _dcm_gebbar(g0, r0):
                    continue
                g, r = _dcm_geber(g0.id, r0.id)
                try:
                    m = await g.fetch_member(int(did))
                    hat = any(y.id == r.id for y in m.roles)
                    if aktion == "geben" and not hat:
                        await m.add_roles(r, reason="Minecraft-Rang (devsven.de)")
                    elif aktion == "nehmen" and hat:
                        await m.remove_roles(r, reason="Minecraft-Rang beendet (devsven.de)")
                    else:
                        n += 1  # schon so: nur neu lesen
                        if aktion == "geben":
                            break
                        continue
                    n += 1
                    event(f"Discord: {m.display_name} {'bekommt' if aktion == 'geben' else 'verliert'} Rolle {r.name} (Minecraft-Rang)")
                    if aktion == "geben":
                        break  # eine Rolle reicht
                except Exception as exc:  # noqa: BLE001
                    k = f"{did}:{rid}:{aktion}"
                    if getattr(exc, "status", 0) != 404 and _dcm["log"].get(k, 0) < time.time() - 3600:
                        _dcm["log"][k] = time.time()
                        print(f"[Discord] Minecraft-Rolle {r.name} {aktion}: {str(exc)[:150]}", flush=True)
    return n


_dcm_prev_raus = _dca_sync_raus


def _dca_sync_raus() -> dict:  # noqa: F811 - + Discord-Rollen für Minecraft-Ränge
    out = _dcm_prev_raus()
    if _dcm.get("bereit"):
        stand = {"mitglieder": _dcm["mitglieder"], "rollen": _dcm["rollen"], "weg": _dcm["weg"]}
        h = hashlib.md5(_json.dumps(stand, sort_keys=True).encode("utf-8")).hexdigest()
        if h != _dcm["hash"] or time.time() - _dcm["gesendet"] > DCM_VOLL_S:
            out["mc_rollen"] = stand
            out["_dcm_hash"] = h
    return out


_dcm_prev_rein = _dca_sync_rein


async def _dca_sync_rein(j: dict, raus: dict) -> None:  # noqa: F811 - + Discord-Rollen für Minecraft-Ränge
    await _dcm_prev_rein(j, raus)
    if "_dcm_hash" in raus:
        _dcm.update(hash=raus["_dcm_hash"], gesendet=time.time())
    try:
        if isinstance(j.get("mc_konten"), list):
            neu = sorted({str(x) for x in j["mc_konten"] if str(x).isdigit()})
            if neu != (_kv_get("discord_mc_konten", []) or []):
                _kv_set("discord_mc_konten", neu)
                _dcm["t"] = 0.0
        if await dcm_soll(j.get("mc_soll")):
            _dcm["t"] = 0.0  # gleich neu lesen, damit devsven.de es bestätigt sieht
        if time.time() - _dcm["t"] >= DCM_TAKT_S:
            _dcm["t"] = time.time()
            await dcm_rollen_lesen()
    except Exception as exc:  # noqa: BLE001
        print(f"[Discord] Rollen für Minecraft: {exc!r}", flush=True)


def _dcm_code(code) -> str:
    return _re.sub(r"[^A-Za-z0-9]", "", str(code or "")).upper()[:12]


async def dcm_code_name(uid, code: str) -> tuple[str, str]:
    """(Minecraft-Name zum Code, Fehlertext)"""
    try:
        return str((await _dc_dsv("mc_code", code=_dcm_code(code), discord_id=str(uid))).get("name") or ""), ""
    except DsvError as exc:
        return "", f"Das ging nicht: {exc}"


async def dcm_verbinden(uid, name: str, code: str) -> str:
    """/minecraft <Code>: Minecraft-Konto mit dem Discord-Konto verbinden."""
    try:
        j = await _dc_dsv("mc_verbinden", code=_dcm_code(code), discord_id=str(uid), discord_name=str(name)[:80])
    except DsvError as exc:
        return f"Das ging nicht: {exc}"
    _kv_set("discord_mc_konten", sorted({*(_kv_get("discord_mc_konten", []) or []), str(uid)}))
    _dcm["t"] = 0.0
    dc_sync_anstossen()
    return (f"✅ Verbunden mit Minecraft-Konto **{_dc_md(j.get('name') or '')}**. Dein Rang kommt in etwa einer Minute im Spiel an. "
            "Trennen kannst du mit **/minecraft-trennen**.")


async def dcm_trennen(uid) -> str:
    try:
        j = await _dc_dsv("mc_trennen", discord_id=str(uid))
    except DsvError as exc:
        return f"Das ging nicht: {exc}"
    dc_sync_anstossen()
    return f"Getrennt von Minecraft-Konto **{_dc_md(j.get('name') or '')}**." if j.get("name") else "Es war kein Minecraft-Konto verbunden."


def _dc_md(t) -> str:
    return _re.sub(r"([\\*_`~|>])", r"\\\1", str(t))[:80]


def _dcm_frage(uid, name: str, mc: str, code: str) -> dict:
    """Rückfrage mit Knopf. Ohne sie könnte jemand anderes seinen Code schicken und bekäme im Spiel deinen Rang."""
    view = discord.ui.View(timeout=300)
    ja = discord.ui.Button(label="Ja, verbinden", style=discord.ButtonStyle.success)

    async def klick(i2):
        if str(i2.user.id) != str(uid):  # nach einer normalen Nachricht sehen auch andere den Knopf
            return await i2.response.send_message("Das ist nicht deine Anfrage.", ephemeral=True)
        await i2.response.edit_message(content="Einen Moment …", view=None)
        await i2.edit_original_response(content=await dcm_verbinden(uid, name, code))
    ja.callback = klick
    view.add_item(ja)
    return {"content": f"Gehört dir das Minecraft-Konto **{_dc_md(mc)}**?\nHat dir jemand anderes diesen Code geschickt? Dann verbinde nicht, "
                       "sonst bekommt er im Spiel deinen Rang.", "view": view}


_dcm_prev_cmds = _dca_commands


def _dca_commands(cl, bid: str, discord, app_commands) -> None:  # noqa: F811 - + /minecraft
    _dcm_prev_cmds(cl, bid, discord, app_commands)
    # bei allen Bots außer den reinen Musik-Bots (gibt es nur solche, dann doch dort)
    if (_dc_bot(bid) or {}).get("rolle") == "musik" and any(b.get("rolle") != "musik" for b in _dc_bots()):
        return
    tree = cl.tree

    @tree.command(name="minecraft", description="Minecraft-Konto verbinden: im Spiel /verbinden tippen, dann hier den Code")
    @app_commands.describe(code="Code aus dem Spiel, z. B. ABCD-2345")
    async def minecraft(inter, code: str):
        await inter.response.defer(ephemeral=True)
        mc, fehler = await dcm_code_name(inter.user.id, code)
        if not mc:
            return await inter.followup.send(fehler or "Diesen Code gibt es nicht.", ephemeral=True)
        await inter.followup.send(**_dcm_frage(inter.user.id, inter.user.display_name, mc, code), ephemeral=True)

    @tree.command(name="minecraft-trennen", description="Verbindung zu deinem Minecraft-Konto lösen")
    async def minecraft_trennen(inter):
        await inter.response.defer(ephemeral=True)
        await inter.followup.send(await dcm_trennen(inter.user.id), ephemeral=True)


# ---------------- Befehle, die als normale Nachricht ankommen ----------------
# In Direktnachrichten gibt es keine Slash-Befehle, und eingefügter Text wird auch auf dem Server keiner. Dann kam „/minecraft CODE“
# als Frage an die KI an. /minecraft geht deshalb auch als Text, andere Befehle bekommen einen Hinweis.
_dcm_text_da: dict = {}  # Nachricht schon beantwortet (mehrere Bots sehen dieselbe)
_DCM_TEXT = _re.compile(r"^/\s*minecraft(?P<weg>\s*-\s*trennen)?(?:\s+(?P<rest>.*))?$", _re.I | _re.S)


async def _dcm_text(msg, m) -> None:
    uid, name = msg.author.id, msg.author.display_name
    if m["weg"]:
        return await msg.reply(await dcm_trennen(uid), mention_author=False)
    code = _dcm_code(_re.sub(r"^\W*code\s*:", "", m["rest"] or "", flags=_re.I))
    if not code:
        return await msg.reply("Tippe im Minecraft-Netzwerk **/verbinden** und schreib dann hier **/minecraft** mit dem Code.", mention_author=False)
    mc, fehler = await dcm_code_name(uid, code)
    if not mc:
        return await msg.reply(fehler or "Diesen Code gibt es nicht.", mention_author=False)
    await msg.reply(**_dcm_frage(uid, name, mc, code), mention_author=False)


_dcm_prev_msg = _DCA_EV["message"]


async def _dcm_ev_message(b, cl, msg):
    text = _re.sub(r"^(?:<@!?\d+>\s*)+", "", (getattr(msg, "content", "") or "").strip()).strip("` \n")
    if not text.startswith("/") or msg.author.bot:
        return await _dcm_prev_msg(b, cl, msg)
    m = _DCM_TEXT.match(text)
    if m:  # vor allem anderen: der Code soll nicht in den Minecraft-Chat und nicht an die KI
        if msg.id not in _dcm_text_da:
            _dcm_text_da[msg.id] = 1
            while len(_dcm_text_da) > 200:
                _dcm_text_da.pop(next(iter(_dcm_text_da)))
            await _dcm_text(msg, m)
        return True
    r = await _dcm_prev_msg(b, cl, msg)
    if r is True:
        return r
    b2 = _re.match(r"^/([a-zäöüß][\w-]*)", text, _re.I)
    gemeint = msg.guild is None or cl.user in (msg.mentions or []) or str(msg.channel.id) in [str(x) for x in (b.get("frage_kanaele") or [])]
    if b2 and gemeint and any(c.name == b2[1].lower() for c in cl.tree.get_commands()):
        await msg.reply(f"`/{b2[1].lower()}` ist ein Befehl und keine Frage. Tippe auf dem Server **/** und wähle ihn aus der Liste aus. "
                        "In Direktnachrichten gibt es diese Liste nicht.", mention_author=False)
        return True
    return r


_DCA_EV["message"] = _dcm_ev_message


# ---------------- Owner scheitert nie an einer Bot-Gruppe ----------------
# Discord-Rollen werden automatisch Bot-Gruppen ohne Rechte. Ohne Kopplung mit Jarvis landete so auch der Owner bei „darf deine Gruppe nicht“.
def _dc_ist_chef(b: dict, user) -> bool:
    """devsven.de-Gruppe Owner (0) oder Inhaber des Discord-Servers."""
    uid = str(getattr(user, "id", user))
    if str((_dc_links().get(uid) or {}).get("gruppe_id", "")) == "0":
        return True
    g = getattr(user, "guild", None)
    cl = (_dc_run.get(b.get("id")) or {}).get("client")
    return any(str(getattr(x, "owner_id", "")) == uid for x in ([g] if g is not None else getattr(cl, "guilds", None) or []))


_dcm_prev_stufe = _dc_stufe


def _dc_stufe(b: dict, user, recht: str) -> int:  # noqa: F811 - + Owner
    st = _dcm_prev_stufe(b, user, recht)
    # „aktionen“ (Smart Home, Termine, Mails) bleibt Sache der Gruppen und der mit /koppeln verbundenen Besitzer
    if recht == "aktionen" or (recht == "fragen" and not b.get("jarvis", True)) or st >= DC_RECHTE[recht][1]:
        return st
    return DC_RECHTE[recht][1] if _dc_ist_chef(b, user) else st


# ---------------- Xbox-Freund-Bot: Abgleich mit devsven.de › System › Xbox-Bot (25.12.2026) ----------------
_xb_prev_raus = _dca_sync_raus


def _dca_sync_raus() -> dict:  # noqa: F811 - + Zustand des Xbox-Bots
    out = _xb_prev_raus()
    if _xb["b"]:
        out["xbox"] = _xb_stand()
    return out


_xb_prev_rein = _dca_sync_rein


async def _dca_sync_rein(j: dict, raus: dict) -> None:  # noqa: F811 - + Einstellungen und Befehle für den Xbox-Bot
    await _xb_prev_rein(j, raus)
    b, x = _xb["b"], j.get("xbox")
    if not b or not isinstance(x, dict):
        return
    if isinstance(x.get("einstellungen"), dict):
        b.einstellen(x["einstellungen"])
    if isinstance(x.get("banner"), dict):  # Bild für die Profilseite, von devsven.de › Minecraft › Switch
        b.banner(x["banner"])
    for c in x.get("befehle") or []:
        cid = str(c.get("id") or "")[:40] if isinstance(c, dict) else ""
        fertig = _kv_get("xb_fertig", []) or []
        if cid and cid not in fertig:
            _kv_set("xb_fertig", (fertig + [cid])[-100:])
            b.befehl(str(c.get("aktion") or ""))


# ---------------- Webradio: Senderliste, Knöpfe, Autostart, Pause im leeren Kanal (26.12.2026) ----------------
# Die Liste (höchstens 16) kommt von devsven.de › Discord-Bots › Webradio. Ohne Abgleich gelten diese Sender.
RAD_MAX = 16
RAD_STD = [{"id": i, "name": n, "genre": g, "farbe": f, "url": u} for i, n, g, f, u in (
    ("technobase", "TechnoBase.FM", "Techno, Hands Up", "#e11d48", "https://listen.technobase.fm/tunein-mp3-pls"),
    ("housetime", "HouseTime.FM", "House", "#2563eb", "https://listen.housetime.fm/tunein-mp3-pls"),
    ("hardbase", "HardBase.FM", "Hardstyle", "#b45309", "https://listen.hardbase.fm/tunein-mp3-pls"),
    ("trancebase", "TranceBase.FM", "Trance", "#7c3aed", "https://listen.trancebase.fm/tunein-mp3-pls"),
    ("sunshine", "Sunshine Live", "Electronic", "#ca8a04", "http://stream.sunshine-live.de/live/mp3-192/stream.sunshine-live.de/"),
    ("iloveradio", "I Love Radio", "Charts, Dance", "#db2777", "https://streams.ilovemusic.de/iloveradio1.mp3"),
    ("bigfm", "bigFM", "Hip-Hop, Charts", "#059669", "https://stream.bigfm.de/deutschland/mp3-128/radio-browser"),
    ("1live", "1LIVE", "Pop, NRW", "#0891b2", "https://wdr-1live-live.icecastssl.wdr.de/wdr/1live/live/mp3/128/stream.mp3"),
    ("swr3", "SWR3", "Pop, Südwest", "#dc2626", "https://liveradio.swr.de/sw282p3/swr3/play.mp3"),
    ("bayern3", "Bayern 3", "Pop, Bayern", "#0284c7", "https://dispatcher.rndfnk.com/br/br3/live/mp3/mid"),
    ("antenne", "Antenne Bayern", "Hits", "#1d4ed8", "https://stream.antenne.de/antenne/stream/mp3"),
    ("rockantenne", "Rock Antenne", "Rock", "#991b1b", "https://stream.rockantenne.de/rockantenne/stream/mp3"),
    ("radiobob", "Radio BOB!", "Rock", "#9a3412", "https://streams.radiobob.de/bob-live/mp3-192/streams.radiobob.de/"),
    ("80s80s", "80s80s", "80er", "#a21caf", "https://streams.80s80s.de/web/mp3-192/streams.80s80s.de/"),
    ("90s90s", "90s90s", "90er", "#0d9488", "http://streams.90s90s.de/pop/mp3-192/streams.90s90s.de/"),
    ("chillhouse", "Chillhouse", "Chill, Lounge", "#475569", "https://stream.chillhouse-live.com/live"))]
RAD_TAKT_S = 3.0          # so oft schaut der Wächter nach Ton und Titel
RAD_STILL_S = 20.0        # so lange kein Ton: Verbindung neu aufbauen
RAD_WARTEN = (2, 5, 10, 30, 60)   # Sekunden bis zum nächsten Versuch, danach immer RAD_WARTEN_MAX
RAD_WARTEN_MAX = 300
RAD_ANZEIGE_S = 20        # Nachricht in Discord höchstens so oft ändern
RAD_LEER_S = 5.0          # Kanal so lange leer: Radio pausieren
RAD_MERKEN_S = 12 * 3600  # so lange geht ein von Hand gestarteter Sender beim nächsten Besucher weiter
RAD_LOG_MAX = 5 << 20
_rad_halt: dict = {}      # (bid, gid) -> stopp | verlassen | weg: von Hand beendet, nicht von selbst wieder starten
_rad_sperre: dict = {}    # bid -> Lock: Autostart nie doppelt
_RAD_FERTIG: contextvars.ContextVar = contextvars.ContextVar("rad_fertig", default=None)
_RAD_LEISE: contextvars.ContextVar = contextvars.ContextVar("rad_leise", default=False)


def _rad_sauber(liste) -> list[dict]:
    out, ids = [], set()
    for x in liste if isinstance(liste, list) else []:
        if not isinstance(x, dict) or len(out) >= RAD_MAX:
            continue
        i = _re.sub(r"[^a-z0-9-]", "", str(x.get("id") or "").lower())[:24]
        n, u = str(x.get("name") or "").strip()[:40], str(x.get("url") or "").strip()[:400]
        if not i or i in ids or not n or not _re.match(r"^https?://[^\s\"'<>]+$", u, _re.I):
            continue
        ids.add(i)
        f = str(x.get("farbe") or "")
        out.append({"id": i, "name": n, "genre": str(x.get("genre") or "").strip()[:30], "url": u,
                    "farbe": f if _re.fullmatch(r"#[0-9a-fA-F]{6}", f) else "#475569"})
    return out


def _rad_liste() -> list[dict]:
    return _rad_sauber(_kv_get("discord_radio_sender", []) or []) or RAD_STD


def _rad_cfg(b: dict | None) -> dict:
    r = (b or {}).get("radio")
    r = r if isinstance(r, dict) else {}
    an = lambda k, std: r[k] in (True, 1, "1", "an", "true") if k in r else std  # noqa: E731
    return {"sender": _re.sub(r"[^a-z0-9-]", "", str(r.get("sender") or "").lower())[:24], "kanal": _re.sub(r"\D", "", str(r.get("kanal") or ""))[:22],
            "an_start": an("an_start", False), "an_beitritt": an("an_beitritt", False), "an_leer": an("an_leer", False), "pause_leer": an("pause_leer", True)}


def _rad_schluessel(t: str) -> str:
    return _re.sub(r"[^a-z0-9]", "", _pc_norm(t))


def _rad_finden(name: str, kurzname: bool = True) -> dict | None:
    """Sender der eigenen Liste mit genau diesem Namen („housetime“, „HouseTime.FM“, „radio bob“). Kurznamen wie „sunshine“ nur, wenn Radio gemeint ist."""
    k = _rad_schluessel(name)
    kurz = lambda s: _re.sub(r"^radio|fm$", "", s) or s  # noqa: E731
    li = _rad_liste()
    return next((s for s in li if k and (k == _rad_schluessel(s["name"]) or (kurzname and k == s["id"]))), None) \
        or next((s for s in li if k and kurz(k) == kurz(_rad_schluessel(s["name"]))), None)


def _rad_track(s: dict, von: str = "") -> dict:
    return {"url": s["url"], "titel": f"📻 {s['name']}", "dauer": 0, "von": von, "bild": "", "direkt": True, "live": True, "radio": s["id"]}


def _rad_kopf(t: dict) -> dict:
    """Nur das, was zum Weiterspielen nötig ist (ohne laufende Quelle)."""
    return {k: t[k] for k in ("url", "titel", "dauer", "von", "bild", "direkt", "live", "radio", "auto") if k in t}


def _rad_std_track(b: dict) -> dict | None:
    s = next((x for x in _rad_liste() if x["id"] == _rad_cfg(b)["sender"]), None)
    return dict(_rad_track(s, "Autostart"), auto=True) if s else None


async def _rad_wunsch(query: str, von: str, quelle: str) -> tuple | None:
    """Ist der Wunsch ein Radiosender? Dann (Titelliste, Name), sonst None (normale Suche)."""
    q = (query or "").strip().strip("<>")
    if quelle == "sender":  # Knopf in Discord oder Kachel auf devsven.de: Nummer aus der Liste
        s = next((x for x in _rad_liste() if x["id"] == q), None)
        if not s:
            raise RuntimeError("Diesen Sender gibt es nicht mehr in der Liste.")
        return [_rad_track(s, von)], f"📻 {s['name']}"
    if _re.match(r"^https?://", q, _re.I):
        if quelle.lower() not in ("radio", "webradio"):
            return None
        name = _re.sub(r"^(www|stream|streams|listen)\.", "", _re.split(r"[/:?]", q.split("://", 1)[1])[0])[:60]
        return [_rad_track({"id": "x", "name": name, "url": q}, von)], f"📻 {name}"
    wo, rest = _dc_quelle_aus_text(q, quelle)
    if wo not in ("", "radio", "radio?"):
        return None
    s = _rad_finden(rest, bool(wo)) or _rad_finden(q, bool(wo))
    if s:
        return [_rad_track(s, von)], f"📻 {s['name']}"
    if not wo:
        return None
    st = await _dc_radio(rest, von)
    if st:
        return [dict(st[0], radio="x")], st[0]["titel"]
    if wo == "radio":
        raise RuntimeError(f"Einen Radiosender „{rest}“ habe ich nicht gefunden.")
    return None


_rad_prev_resolve = _dc_resolve


async def _dc_resolve(query: str, von: str = "", quelle: str = "") -> tuple[list[dict], str]:  # noqa: F811 - + schon gefundener Sender
    return _RAD_FERTIG.get() or await _rad_prev_resolve(query, von, quelle)


# ---- Wer ist im Kanal? ----
def _rad_menschen(ch) -> int:
    """Menschen im Sprachkanal. Andere Bots zählen nicht (auch die eigenen Musik-Bots nicht)."""
    bots = {str(b.get("user_id") or "") for b in _dc_bots()}
    bots |= {str(getattr(getattr(r.get("client"), "user", None), "id", "")) for r in _dc_run.values()}
    da = {m.id: m for m in getattr(ch, "members", None) or []}
    n = 0
    for uid in set(getattr(ch, "voice_states", None) or {}) | set(da):
        m = da.get(uid)
        n += str(uid) not in bots and not getattr(m, "bot", False)
    return n


def _rad_vc(p: dict):
    cl = (_dc_run.get(p["bid"]) or {}).get("client")
    g = cl.get_guild(p["gid"]) if cl else None
    return g.voice_client if g else None


def _rad_bleibt(bid: str, g) -> bool:
    """Bleibt der Bot auch allein im Kanal? Beim Autostart-Kanal immer, sonst solange das Radio ohne Pause weiterlaufen soll."""
    vc, c = g.voice_client, _rad_cfg(_dc_bot(bid))
    ch = getattr(vc, "channel", None)
    if ch is None or _rad_halt.get((bid, g.id)) == "verlassen":
        return False
    p = _dc_player.get((bid, g.id)) or {}
    return bool((c["an_start"] and str(ch.id) == c["kanal"]) or (not c["pause_leer"] and (p.get("cur") or {}).get("radio")))


# ---- Ton: eigene Quelle, eigener Wächter, neu verbinden ----
async def _rad_adresse(url: str) -> str:
    """Wiedergabelisten (.pls/.m3u) kann ffmpeg nicht: die erste Adresse daraus nehmen."""
    if not _re.search(r"\.(pls|m3u)(\?|$)", url, _re.I):
        return url
    try:
        async with httpx.AsyncClient(timeout=10, follow_redirects=True) as c, c.stream("GET", url) as r:
            t = b""
            async for teil in r.aiter_bytes():
                t += teil
                if len(t) > 20000:
                    break
        m = _re.search(r"https?://[^\s\"'<>]+", t.decode("utf-8", "replace"), _re.I)
        return m[0] if m else url
    except httpx.HTTPError:
        return url


def _rad_quelle(discord, url: str, vol: int, key: str):
    """Wie _dc_source, aber ausführliches Protokoll: darin steht der laufende Titel (StreamTitle), wenn der Sender ihn schickt."""
    ff = _ffmpeg() or "ffmpeg"
    DC_DIR.mkdir(parents=True, exist_ok=True)
    log_pfad = DC_DIR / f"ton-{_re.sub(r'[^0-9A-Za-z_-]', '', key)[:60] or 'x'}.log"
    log_pfad.unlink(missing_ok=True)
    logf = open(log_pfad, "ab")  # noqa: SIM115 (schließt der Zähler; „ab“: Datei darf zwischendurch gekürzt werden)
    v = max(0, min(200, int(vol))) / 100
    try:
        if not discord.opus.is_loaded():
            discord.opus._load_default()
    except Exception:  # noqa: BLE001
        pass
    before = "-nostdin -hide_banner"
    if url.lower().startswith("http"):
        before += " -reconnect 1 -reconnect_streamed 1 -reconnect_delay_max 5 -rw_timeout 15000000"
    if discord.opus.is_loaded():
        inner = discord.PCMVolumeTransformer(discord.FFmpegPCMAudio(url, executable=ff, before_options=before, options="-vn -loglevel verbose", stderr=logf), volume=v)
    else:
        inner = discord.FFmpegOpusAudio(url, executable=ff, before_options=before, options=f"-vn -af volume={v:.2f} -loglevel verbose", bitrate=128, stderr=logf)
    return _dc_zaehler_kl(discord)(inner, 0.0, log_pfad, logf, None)


def _rad_titel_lesen(src) -> str:
    """Letzter Titel, den der Sender geschickt hat. Leer, wenn er keinen schickt."""
    try:
        with open(src.log_pfad, "rb") as f:
            gross = f.seek(0, 2)
            f.seek(max(0, gross - 65536))
            t = f.read()
        if gross > RAD_LOG_MAX:
            os.truncate(src.log_pfad, 0)
    except OSError:
        return ""
    m = _re.findall(rb"StreamTitle\s*:[ \t]*(.*)", t)
    if not m:
        return ""
    try:
        titel = m[-1].decode("utf-8")
    except UnicodeDecodeError:  # ältere Sender schicken Latin-1
        titel = m[-1].decode("latin-1")
    return _re.sub(r"\s+", " ", titel).strip(" -|")[:150]


async def _rad_stumm(p: dict, vc, haengt: bool = False) -> None:
    """Laufende Quelle beenden, ohne dass ihr after() etwas Neues startet."""
    p["gen"] += 1
    src = p.get("_src")
    try:
        if vc and (vc.is_playing() or vc.is_paused()):
            vc.stop()
    except Exception:  # noqa: BLE001
        pass
    if haengt and getattr(src, "_rad", False):  # ffmpeg beenden, sonst wartet der Ton-Faden auf Daten, die nie kommen
        try:
            await asyncio.to_thread(src.cleanup)
        except Exception:  # noqa: BLE001
            pass


_rad_prev_start = _dc_start_source


async def _dc_start_source(p: dict, vc, info: dict, start: float, versuch: int = 0) -> None:  # noqa: F811 - Radio bekommt einen eigenen Wächter
    cur = p.get("cur") or {}
    p["rad_titel"] = ""
    alt = p.get("_src")
    if not cur.get("radio"):
        await _rad_prev_start(p, vc, info, start, versuch)
        if getattr(alt, "_rad", False):
            asyncio.ensure_future(_rad_anzeige(p))
        return
    discord = _dc_lib()
    await _rad_stumm(p, vc)
    p["gen"] += 1
    gen = p["gen"]
    url = await _rad_adresse(str(info["stream"]))
    if p["gen"] != gen or p.get("cur") is not cur:
        return  # inzwischen gestoppt oder etwas anderes gewählt
    loop = asyncio.get_running_loop()
    src = _rad_quelle(discord, url, p["vol"], f"{p['bid']}-{p['gid']}")
    src._rad = True

    def _after(err):
        if err:
            print(f"[Discord] Radio: {err!r}", flush=True)
        if p["gen"] == gen:
            loop.call_soon_threadsafe(lambda: asyncio.ensure_future(_rad_abgerissen(p, gen)))

    p["_src"], p["_src_gen"], p["t0"], p["pause_t"] = src, gen, time.time(), 0.0
    p["rad_letzt"], p["rad_kanal"] = _rad_kopf(cur), str(getattr(getattr(vc, "channel", None), "id", ""))
    vc.play(src, after=_after)
    asyncio.ensure_future(_rad_waechter(p, gen, src))
    asyncio.ensure_future(_dc_dave_pruefen(vc))
    asyncio.ensure_future(_rad_anzeige(p))


async def _rad_waechter(p: dict, gen: int, src) -> None:
    """Solange der Sender läuft: kommt noch Ton? Wie heißt der Titel? Darf der Bot sprechen?"""
    letzt, seit, geprueft, gezeigt = 0, time.time(), False, 0.0
    while True:
        await asyncio.sleep(RAD_TAKT_S)
        if p["gen"] != gen:
            return
        if p.get("pause_t"):
            seit = time.time()
            continue
        if src.frames != letzt:
            letzt, seit = src.frames, time.time()
            if letzt > 500:  # 10 s Ton: Verbindung steht
                p["rad_n"] = 0
            if not geprueft:
                geprueft, vc = True, _rad_vc(p)
                hin = _dc_sprech_hinweis(vc.guild, vc.channel) if vc and getattr(vc, "guild", None) else ""
                p["fehler"] = hin or ""
                if hin:
                    print(f"[Discord] Radio läuft, aber: {hin}", flush=True)
                    if not (p.get("cur") or {}).get("auto"):
                        await _dc_say(p, f"🔇 {hin}")
        elif time.time() - seit > RAD_STILL_S:
            asyncio.ensure_future(_rad_abgerissen(p, gen))
            return
        t = _rad_titel_lesen(src)
        if _rad_schluessel(t).startswith(_rad_schluessel((p.get("cur") or {}).get("titel") or "") or "-"):
            t = ""  # manche schicken nur ihren eigenen Namen („80s80s Digital Web“)
        if t != p.get("rad_titel"):
            p["rad_titel"], gezeigt = t, gezeigt or -1.0
        if gezeigt < 0 or (gezeigt and t != p.get("_rad_gezeigt") and time.time() - gezeigt > RAD_ANZEIGE_S):
            gezeigt, p["_rad_gezeigt"] = time.time(), t
            await _rad_anzeige(p)


async def _rad_abgerissen(p: dict, gen: int) -> None:
    """Der Sender ist weg: neu verbinden, mit immer längeren Pausen. Warten Musikwünsche, spielen nach 3 Versuchen die."""
    t = p.get("cur") or {}
    if p["gen"] != gen or not t.get("radio"):
        return
    log = _dc_ff_log(p.get("_src"))
    await _rad_stumm(p, _rad_vc(p), haengt=True)
    p["rad_n"] = n = int(p.get("rad_n") or 0) + 1
    name = str(t.get("titel") or "").replace("📻 ", "")
    p["fehler"], p["rad_titel"] = f"{name} antwortet gerade nicht, ich verbinde neu (Versuch {n}).", ""
    if n in (1, 3) or n % 20 == 0:
        print(f"[Discord] Radio {name}: Verbindung weg, Versuch {n}. {log[-300:]}", flush=True)
    if n == 3:
        if not t.get("auto"):
            await _dc_say(p, f"📻 {name} antwortet gerade nicht. Ich versuche es weiter" + (" und spiele solange die Warteschlange." if p["queue"] else "."))
        if p["queue"]:
            p["_skip"] = True
            return await _dc_play_next(p)
    gen = p["gen"]
    await asyncio.sleep(RAD_WARTEN[n - 1] if n <= len(RAD_WARTEN) else RAD_WARTEN_MAX)
    if p["gen"] == gen and p.get("cur") is t:
        await _rad_los(p, t)


async def _rad_los(p: dict, t: dict) -> bool:
    """Sender in der bestehenden Sprachverbindung starten."""
    vc = _rad_vc(p)
    if not vc:  # Sprachverbindung ganz weg: sobald jemand im Kanal ist, holt _rad_abgleich den Bot zurück
        p["cur"], p["rad_pause"] = None, {"track": _rad_kopf(t), "kanal": p.get("rad_kanal") or "", "t": time.time()}
        return False
    p["cur"] = t
    if vc.is_connected():
        try:
            t["_info"] = await asyncio.to_thread(_dc_stream_sync, t)
            await _dc_start_source(p, vc, t["_info"], 0.0)
            return True
        except Exception as exc:  # noqa: BLE001
            print(f"[Discord] Radio starten: {exc!r}", flush=True)
    p["gen"] += 1
    asyncio.ensure_future(_rad_abgerissen(p, p["gen"]))
    return False


# ---- Warteschlange: Radio läuft endlos, Wünsche gehen vor, danach geht es weiter ----
_rad_prev_next = _dc_play_next


async def _dc_play_next(p: dict, nachricht: bool = True) -> None:  # noqa: F811 - + Radio
    cur, q = p.get("cur") or {}, p["queue"]
    skip, zurueck, b = p.get("_skip"), p.get("_zurueck"), _dc_bot(p["bid"]) or {}
    war = cur if cur.get("radio") else None
    if war and not zurueck:  # Sender nie wieder anstellen (Wiederholen), nur in den Verlauf
        p["cur"] = None
        p.setdefault("verlauf", []).append(_rad_kopf(war))
        if skip and not q:  # „Nächster“ beim Radio: nächster Sender der Liste
            li = _rad_liste()
            i = next((n for n, s in enumerate(li) if s["id"] == war["radio"]), -1)
            q.append(_rad_track(li[(i + 1) % len(li)], war.get("von") or ""))
        else:
            p["_rad_davor"] = _rad_kopf(war)
    elif not q and not zurueck and not (cur and (p.get("loop") == "liste" or (p.get("loop") == "titel" and not skip) or p.get("_hinten"))) \
            and _rad_cfg(b)["an_leer"] and not _rad_halt.get((p["bid"], p["gid"])):
        t = p.get("rad_letzt") or _rad_std_track(b)  # Warteschlange leer: zuletzt gehörter, sonst eingestellter Sender
        if t:
            q.append(_rad_kopf(t))
            p["_fehl_folge"], nachricht = 0, False
    p["rad_n"] = 0
    await _rad_prev_next(p, nachricht and not _RAD_LEISE.get())
    if p.get("cur"):
        p.pop("_rad_davor", None)


_rad_prev_pausef = _dc_pause_fehler


async def _dc_pause_fehler(p: dict, vc) -> None:  # noqa: F811 - Wunsch geht nicht: statt Stille läuft das Radio weiter
    await _rad_prev_pausef(p, vc)
    b = _dc_bot(p["bid"]) or {}
    t = p.pop("_rad_davor", None) or (_rad_cfg(b)["an_leer"] and (p.get("rad_letzt") or _rad_std_track(b)))
    if t and not _rad_halt.get((p["bid"], p["gid"])):
        fehler = p.get("fehler")
        await _rad_los(p, _rad_kopf(t))
        p["fehler"] = fehler


_rad_prev_pick = _dc_pick_channel


def _dc_pick_channel(b: dict, cl, server: str = "", kanal: str = "", member=None) -> tuple:  # noqa: F811 - devsven.de schickt Nummern statt Namen
    ch = _dc_voice_by_id(cl, kanal) if _re.fullmatch(r"\d{5,}", str(kanal or "")) else None
    if ch is not None and not (member is not None and getattr(getattr(member, "voice", None), "channel", None)):
        return ch.guild, ch
    g = next((x for x in cl.guilds if str(x.id) == str(server)), None) if server else None
    return _rad_prev_pick(b, cl, g.name if g else server, kanal, member)


def _rad_wohin(b: dict, cl) -> str:
    """Sender von der Webseite ohne Kanal: wo der Besitzer ist, sonst wo der Bot schon Zuhörer hat, sonst der Autostart-Kanal."""
    if _dc_owner_voice(cl):
        return ""
    vc = next((g.voice_client for g in cl.guilds if g.voice_client and g.voice_client.channel and _rad_menschen(g.voice_client.channel)), None)
    return str(vc.channel.id) if vc else _rad_cfg(b)["kanal"]


_rad_prev_kern = _dc_play_kern
_rad_startet: dict = {}   # Bot -> laufende Starts. Solange greifen Leer-Pause, 24/7-Kanal und Autostart nicht dazwischen (27.12.2026)


async def _dc_play_kern(query: str, bot: str = "", server: str = "", kanal: str = "", von: str = "Jarvis", quelle: str = "",  # noqa: F811 - + Radio
                        member=None, text_ch: int = 0, sofort: bool = False) -> dict:
    b = _dc_bot(bot)
    if not b or not _dc_kann_musik(b):
        return await _rad_prev_kern(query, bot, server, kanal, von, quelle, member, text_ch, sofort)
    try:
        fertig = await _rad_wunsch(query, von, quelle)
    except RuntimeError as exc:
        return {"fehler": str(exc)[:300]}
    _b, cl = _dc_client(b["id"])
    if quelle == "sender" and cl and not kanal and member is None:
        kanal = _rad_wohin(b, cl)
    g = _dc_pick_channel(b, cl, server, kanal, member)[0] if cl and cl.guilds else None
    p = _dc_player.get((b["id"], g.id)) if g else None
    laeuft = bool(p and (p.get("cur") or {}).get("radio"))
    alt = []
    if fertig or laeuft:  # Sender starten sofort, Wünsche unterbrechen das Radio sofort. Die übrige Liste bleibt.
        sofort = True
        vc = g.voice_client if g else None
        if p and not (p.get("cur") and vc and (vc.is_playing() or vc.is_paused())):
            alt, p["queue"][:] = p["queue"][:], []
    tok = _RAD_FERTIG.set(fertig)
    _rad_startet[b["id"]] = _rad_startet.get(b["id"], 0) + 1
    try:
        for _ in range(2 if fertig else 1):
            r = await _rad_prev_kern(query, b["id"], server, kanal, von, quelle, member, text_ch, sofort)
            if not str(r.get("fehler") or "").endswith("ließ sich nicht abspielen."):
                break  # läuft, oder es gibt einen Grund
            print(f"[Discord] {r['fehler']} Kein Grund bekannt, Sprachverbindung: "
                  f"{'da' if g and g.voice_client and g.voice_client.is_connected() else 'weg'}", flush=True)
            r = {"fehler": r["fehler"][:-1] + ". Grund: Die Sprachverbindung ist beim Start abgebrochen. Bitte noch einmal versuchen."}
    finally:
        _rad_startet[b["id"]] -= 1
        _RAD_FERTIG.reset(tok)
        if alt:
            p["queue"].extend(alt)
    if not r.get("ok"):
        return r
    p = _dc_find_player(b["id"], g.id if g else 0)
    if not p:
        return r
    _rad_halt.pop((b["id"], p["gid"]), None)
    p["rad_pause"] = None
    if fertig and _rad_cfg(b)["pause_leer"] and (p.get("cur") or {}).get("radio"):
        vc = _rad_vc(p)
        if vc and vc.channel and not _rad_menschen(vc.channel):
            await _rad_pausieren(p, vc)
            return {"ok": True, "titel": r.get("titel"), "meldung": f"{fertig[1]} ist gewählt. Im Kanal „{vc.channel.name}“ ist gerade niemand, das Radio startet, sobald jemand kommt."}
    return r


# ---- Leerer Kanal: Pause und weiter ----
async def _rad_pausieren(p: dict, vc) -> None:
    cur = p.get("cur") or {}
    p["rad_pause"] = {"track": _rad_kopf(cur), "kanal": str(vc.channel.id), "t": time.time()}
    p["cur"], p["rad_titel"], p["fehler"] = None, "", ""
    await _rad_stumm(p, vc)
    await _rad_anzeige(p)


async def _rad_auto(b: dict, ch, track: dict) -> bool:
    """Sender ohne Zutun starten: Autostart, Beitritt, Ende der Pause. Schreibt nichts in den Chat."""
    sp = _rad_sperre.setdefault(b["id"], asyncio.Lock())
    if sp.locked() or _rad_startet.get(b["id"]):
        return False
    async with sp:
        g = ch.guild
        p = _dc_p(b["id"], g.id)
        vc = g.voice_client
        if p.get("cur") or (vc and (vc.is_playing() or vc.is_paused())):
            return False  # läuft schon etwas
        if vc and vc.is_connected() and vc.channel and vc.channel.id != ch.id and _rad_menschen(vc.channel):
            return False  # wird gerade woanders gebraucht
        await _dc_verbinden(ch)
        await _dc_sprechen_lassen(g, ch)
        if p.get("cur"):
            return False  # jemand war während des Verbindens schneller
        p["kanal_name"] = ch.name
        track = _rad_kopf(track)
        if _rad_cfg(b)["pause_leer"] and not _rad_menschen(ch):
            p["rad_pause"] = {"track": track, "kanal": str(ch.id), "t": time.time()}
            return True
        p["rad_pause"], p["rad_n"] = None, 0
        await _rad_los(p, track)
        event(f"Discord: {track.get('titel')} auf {b.get('name')} in {ch.name}")
        return True


async def _rad_abgleich(b: dict, cl, g) -> None:
    """Passt das Radio zu den Leuten im Kanal? Niemand da: Pause. Wieder jemand da: weiter."""
    p, vc, c = _dc_player.get((b["id"], g.id)), g.voice_client, _rad_cfg(b)
    if not p or _rad_startet.get(b["id"]):
        return  # startet gerade: _dc_play_kern prüft danach selbst, ob jemand da ist
    if (p.get("cur") or {}).get("radio"):
        if c["pause_leer"] and not p.get("pause_t") and vc and vc.is_connected() and vc.channel and not _rad_menschen(vc.channel):
            await _rad_pausieren(p, vc)
        return
    rp = p.get("rad_pause")
    if not rp or p.get("cur"):
        return
    ch = _dc_voice_by_id(cl, rp["kanal"])
    fest = (c["an_start"] or c["an_beitritt"]) and rp["kanal"] == c["kanal"]
    if ch is None or (not fest and time.time() - rp["t"] > RAD_MERKEN_S):
        p["rad_pause"] = None
    elif _rad_menschen(ch) or not c["pause_leer"]:
        await _rad_auto(b, ch, rp["track"])


async def _rad_sprache(b: dict, cl, member, before, after) -> None:
    """Jemand kommt oder geht."""
    g, c, k = member.guild, _rad_cfg(b), (b["id"], member.guild.id)
    rein = after.channel if not before.channel or not after.channel or after.channel.id != before.channel.id else None
    raus = before.channel if rein is not None or not after.channel else None
    mensch = member.id != cl.user.id and not member.bot
    if mensch and rein is not None:
        await _rad_abgleich(b, cl, g)
        p = _dc_player.get(k) or {}
        aj = _dca_cfg(b)["auto_join"]
        if c["an_beitritt"] and str(rein.id) == c["kanal"] and not p.get("cur") and _rad_halt.get(k) not in ("stopp", "verlassen") \
                and not (aj["an"] and _dca_ch(g, aj["kanal"], "sprache") == rein):  # „Musik Auto-Join“ für denselben Kanal hat Vorrang
            t = p.get("rad_letzt") or _rad_std_track(b)
            if t:
                await _rad_auto(b, rein, dict(t, auto=True))
    if raus is not None or not mensch:
        await asyncio.sleep(RAD_LEER_S)
        if raus is not None and not _rad_menschen(raus) and k in _rad_halt:  # alle weg: beim nächsten Besucher darf es wieder von selbst losgehen
            _rad_halt.pop(k) if _rad_halt[k] == "stopp" else _rad_halt.update({k: "weg"})
        await _rad_abgleich(b, cl, g)


_rad_prev_voice = _DCA_EV["voice"]


async def _rad_ev_voice(b, cl, member, before, after) -> None:
    if _dc_kann_musik(b) and getattr(before.channel, "id", 0) != getattr(after.channel, "id", 0):
        t = asyncio.ensure_future(_rad_sprache(b, cl, member, before, after))
        t.add_done_callback(lambda x: x.cancelled() or not x.exception() or print(f"[Discord] Radio im Kanal: {x.exception()!r}", flush=True))
    await _rad_prev_voice(b, cl, member, before, after)


_DCA_EV["voice"] = _rad_ev_voice
_rad_prev_client = _dc_make_client


def _dc_make_client(b: dict, discord, intents_msg: bool, intents_mem: bool = False):  # noqa: F811 - im Radio-Kanal auch allein bleiben
    cl = _rad_prev_client(b, discord, intents_msg, intents_mem)
    bid, normal = b["id"], cl.on_voice_state_update

    async def on_voice_state_update(member, before, after):
        selbst = member.id == cl.user.id
        if selbst and after.channel is None:  # Aufräumen sofort, nicht erst nach dem Protokoll: sonst trifft es den nächsten Sender
            if (_dc_bot(bid) or {}).get("bleiben_kanal"):
                asyncio.ensure_future(_dc_bleiben(bid, warten=5.0))
            vc, p = member.guild.voice_client, _dc_player.get((bid, member.guild.id))
            if p and vc and vc.channel and not _rad_startet.get(bid):
                p["queue"].clear()
                p["cur"] = None
                p["gen"] += 1
            return await _dca_ev(bid, "voice", cl, member, before, after)
        if selbst and before.channel is None:
            await asyncio.sleep(8)  # gerade erst beigetreten: der Sender steht noch nicht fest
        if _rad_bleibt(bid, member.guild):
            await _dca_ev(bid, "voice", cl, member, before, after)
        else:
            await normal(member, before, after)

    cl.on_voice_state_update = on_voice_state_update
    return cl


# ---- Autostart beim Bot-Start, weiter nach einem Update ----
def _rad_merken() -> None:
    """Vor einem Update: welcher Sender läuft (oder wartet) wo?"""
    li = []
    for (bid, gid), p in list(_dc_player.items()):
        t, vc = p.get("cur") or {}, _rad_vc(p)
        if t.get("radio") and vc and vc.channel:
            li.append({"bot": bid, "kanal": str(vc.channel.id), "track": _rad_kopf(t)})
        elif p.get("rad_pause") and not t:
            li.append({"bot": bid, "kanal": p["rad_pause"]["kanal"], "track": p["rad_pause"]["track"]})
    _kv_set("discord_radio_weiter", {"t": time.time(), "liste": li})


async def _rad_takt(bid: str) -> None:
    """Beim Online-Gehen und danach alle paar Sekunden."""
    b, cl = _dc_client(bid)
    if not cl or not _dc_kann_musik(b):
        return
    r, c = _dc_run[b["id"]], _rad_cfg(b)
    if "rad_soll" not in r:
        w = _kv_get("discord_radio_weiter", {}) or {}
        auf = [x for x in w.get("liste") or [] if x.get("bot") == b["id"]] if time.time() - float(w.get("t") or 0) < 900 else []
        if auf:
            _kv_set("discord_radio_weiter", dict(w, liste=[x for x in w["liste"] if x.get("bot") != b["id"]]))
        elif c["an_start"] and _rad_std_track(b):
            auf = [{"kanal": c["kanal"], "track": _rad_std_track(b)}]
        r["rad_soll"] = auf
    for x in list(r["rad_soll"]):
        ch = _dc_voice_by_id(cl, x["kanal"])
        if ch is None:
            r["rad_soll"].remove(x)
            continue
        if time.time() < float(x.get("bis") or 0):
            continue
        try:
            await _rad_auto(b, ch, x["track"])
            r["rad_soll"].remove(x)
            r["rad_war"] = True
        except Exception as exc:  # noqa: BLE001
            x["n"] = n = int(x.get("n") or 0) + 1
            x["bis"] = time.time() + min(900, 30 * 2 ** (n - 1))
            if n in (1, 5):
                print(f"[Discord] Radio-Autostart {b.get('name')} › {ch.name}: {_dc_vgrund(exc)}", flush=True)
    ch = _dc_voice_by_id(cl, c["kanal"]) if c["an_start"] and r.get("rad_war") and not r["rad_soll"] else None
    if ch is not None and not ch.guild.voice_client and not _rad_halt.get((b["id"], ch.guild.id)):  # Verbindung verloren: zurück in den Kanal
        t = (_dc_player.get((b["id"], ch.guild.id)) or {}).get("rad_letzt") or _rad_std_track(b)
        if t:
            r["rad_soll"].append({"kanal": c["kanal"], "track": t, "bis": time.time() + 10})
    for g in list(cl.guilds):  # falls ein Ereignis verloren ging
        await _rad_abgleich(b, cl, g)


_rad_prev_bleiben = _dc_bleiben


async def _dc_bleiben(bid: str, warten: float = 0.0) -> None:  # noqa: F811 - + Radio
    if warten:
        await asyncio.sleep(warten)
    if _rad_startet.get(bid):
        return  # nicht gleichzeitig verbinden, der nächste Takt holt es nach
    await _rad_prev_bleiben(bid)
    r = _dc_run.get(bid)
    if r is None or r.get("rad_takt"):
        return
    r["rad_takt"] = True
    try:
        await _rad_takt(bid)
    except Exception as exc:  # noqa: BLE001
        print(f"[Discord] Radio: {exc!r}", flush=True)
    finally:
        r["rad_takt"] = False


# ---- Steuern ----
_rad_prev_control = dc_control


async def dc_control(bot: str, aktion: str, wert: float | None = None, gid: int = 0, von: str = "") -> dict:  # noqa: F811 - + Radio
    b = _dc_bot(bot)
    p = _dc_find_player(b["id"], gid) if b else None
    if not p:
        return await _rad_prev_control(bot, aktion, wert, gid, von)
    a, vc, cur = _pc_norm(aktion).replace(" ", ""), _rad_vc(p), p.get("cur") or {}
    name = str((cur or (p.get("rad_pause") or {}).get("track") or {}).get("titel") or "")
    if a in ("pauseweiter", "playpause"):
        a = "weiter" if not vc or vc.is_paused() or not vc.is_playing() else "pause"
    if vc and cur.get("radio") and a in ("weiter", "fortsetzen", "resume", "play"):
        if p.get("pause_t") or not vc.is_playing():  # live: neu verbinden statt altem Ton aus dem Puffer
            p["rad_n"] = 0
            await _rad_los(p, cur)
        return {"ok": True, "meldung": f"{name} läuft weiter."}
    if vc and not cur and p.get("rad_pause") and a in ("weiter", "fortsetzen", "resume", "play", "pause", "anhalten") and not p["queue"]:
        return {"ok": True, "meldung": f"{name} wartet, bis jemand in den Kanal kommt."}
    ende = {"stop": "stopp", "stopp": "stopp", "leeren": "stopp", "clear": "stopp",
            "verlassen": "verlassen", "leave": "verlassen", "raus": "verlassen", "trennen": "verlassen"}.get(a)
    if ende:
        _rad_halt[(b["id"], p["gid"])] = ende
        p["rad_pause"], p["rad_titel"] = None, ""
    r = await _rad_prev_control(b["id"], a, wert, p["gid"], von)
    if ende:
        await _rad_anzeige(p)
    elif cur.get("radio") and "lautstaerke" in r and vc and not hasattr(vc.source, "volume") and not p.get("pause_t"):
        await _rad_los(p, cur)  # ohne libopus steckt die Lautstärke in ffmpeg
    return r


_rad_prev_verlassen = dc_verlassen


async def dc_verlassen(bot: str, server: str = "") -> dict:  # noqa: F811 - + Radio nicht von selbst wieder starten
    b, cl = _dc_client(bot)
    for g in cl.guilds if cl else []:
        if not server or str(g.id) == server:
            _rad_halt[(b["id"], g.id)] = "verlassen"
            p = _dc_player.get((b["id"], g.id))
            if p:
                p["rad_pause"], p["rad_titel"] = None, ""
    return await _rad_prev_verlassen(bot, server)


# ---- Einstellungen und Stand für devsven.de ----
DC_FELDER = (*DC_FELDER, "radio")
_rad_prev_apply, _rad_prev_view, _rad_prev_np = _dc_apply, _dc_view, _dc_np_view


def _dc_apply(b: dict, d: dict) -> None:  # noqa: F811 - + Radio
    _rad_prev_apply(b, d)
    if isinstance(d.get("radio"), dict):
        b["radio"] = _rad_cfg({"radio": {**_rad_cfg(b), **d["radio"]}})


def _dc_view(b: dict) -> dict:  # noqa: F811 - + Radio
    return {**_rad_prev_view(b), "radio": _rad_cfg(b)}


def _dc_np_view(p: dict) -> dict:  # noqa: F811 - + Radio
    v = _rad_prev_np(p)
    if v:
        rp = p.get("rad_pause") if not p.get("cur") else None
        v.update(radio=str((p.get("cur") or {}).get("radio") or ""), radio_titel=p.get("rad_titel") or "",
                 radio_wartet={"id": rp["track"].get("radio"), "titel": rp["track"].get("titel")} if rp else None)
    return v


_rad_prev_rein = _dca_sync_rein


async def _dca_sync_rein(j: dict, raus: dict) -> None:  # noqa: F811 - + Senderliste von devsven.de
    await _rad_prev_rein(j, raus)
    li = _rad_sauber(j.get("radio_sender"))
    if li and li != _kv_get("discord_radio_sender", []):
        _kv_set("discord_radio_sender", li)


# ---- Discord: /radio, Knöpfe, Anzeige ----
_rad_prev_embed, _rad_prev_queue, _rad_prev_help, _rad_prev_msgcmd = _dc_embed, _dc_queue_text, _dc_help, _dc_message_cmd


def _dc_embed(discord, p: dict):  # noqa: F811 - + laufender Titel
    e = _rad_prev_embed(discord, p)
    if (p.get("cur") or {}).get("radio"):
        e.description = "📻 Webradio, live" + (f"\n🎵 **{discord.utils.escape_markdown(p['rad_titel'])}**" if p.get("rad_titel") else "")
    return e


def _dc_queue_text(b: dict, gid: int) -> str:  # noqa: F811 - + Radio
    p = _dc_find_player(b["id"], gid) or {}
    if not p.get("cur") and p.get("rad_pause"):
        return f"{p['rad_pause']['track'].get('titel')} wartet, bis jemand in den Kanal kommt."
    t = _rad_prev_queue(b, gid)
    if (p.get("cur") or {}).get("radio") and p.get("rad_titel"):
        kopf, _x, rest = t.partition("\n")
        t = f"{kopf}\n🎵 {p['rad_titel']}\n{rest}"
    return t


def _dc_help(b: dict) -> str:  # noqa: F811 - + Senderliste
    return _re.sub(r"📻 `/radio <Sender>` \([^)]*\)", "📻 `/radio` zeigt die Sender zum Antippen, `/radio <Sender>` findet auch andere", _rad_prev_help(b))


def _rad_tafel(discord, b: dict, gid: int = 0) -> tuple:
    """Nachricht mit allen Sendern als Knöpfe. Die Knöpfe gehen auch nach einem Neustart (custom_id „rad:…“)."""
    p = _dc_find_player(b["id"], gid) or {}
    cur, rp, md = p.get("cur") or {}, p.get("rad_pause") or {}, discord.utils.escape_markdown
    jetzt = cur.get("radio") or (rp.get("track") or {}).get("radio") if not cur or cur.get("radio") else ""
    if cur.get("radio"):
        text = f"Jetzt läuft: **{md(cur['titel'].replace('📻 ', ''))}**" + (f"\n🎵 {md(p['rad_titel'])}" if p.get("rad_titel") else "")
    elif rp and not cur:
        text = f"**{md(rp['track']['titel'].replace('📻 ', ''))}** wartet, bis jemand in den Kanal kommt."
    else:
        text = "Tippe auf einen Sender, dann komme ich in deinen Sprachkanal."
    e = discord.Embed(title="📻 Webradio", description=text, color=0x22C55E if cur.get("radio") else 0x3FB6FF)
    e.set_footer(text="Andere Sender: /radio und den Namen dazu")
    v = discord.ui.View(timeout=None)
    for n, s in enumerate(_rad_liste()):
        v.add_item(discord.ui.Button(label=s["name"], custom_id=f"rad:{s['id']}", row=n // 4,
                                     style=discord.ButtonStyle.success if s["id"] == jetzt else discord.ButtonStyle.secondary))
    v.add_item(discord.ui.Button(label="Stopp", emoji="⏹️", custom_id="rad:!stop", row=4, style=discord.ButtonStyle.danger, disabled=not jetzt))
    return e, v


async def _rad_anzeige(p: dict) -> None:
    """Sendertafel und „Jetzt läuft“ in Discord auf den neuen Stand bringen."""
    discord, b = _dc_lib(), _dc_bot(p["bid"])
    if not b:
        return
    tafel, msg = p.get("rad_tafel"), p.get("msg")
    if tafel:
        try:
            e, v = _rad_tafel(discord, b, p["gid"])
            await tafel.edit(embed=e, view=v)
        except Exception:  # noqa: BLE001 - Nachricht gelöscht oder kein Zugriff mehr
            if p.get("rad_tafel") is tafel:
                p["rad_tafel"] = None
    if msg and (p.get("cur") or {}).get("radio") and p.get("rad_msg_fuer") == (msg.id, p["cur"].get("titel")):
        try:
            await msg.edit(embed=_dc_embed(discord, p))
        except Exception:  # noqa: BLE001
            p["rad_msg_fuer"] = None


_rad_prev_npmsg = _dc_np_msg


async def _dc_np_msg(p: dict) -> None:  # noqa: F811 - merkt sich, zu welchem Sender die Nachricht gehört
    alt = p.get("msg")
    await _rad_prev_npmsg(p)
    if p.get("msg") is not None and p["msg"] is not alt:
        p["rad_msg_fuer"] = (getattr(p["msg"], "id", 0), (p.get("cur") or {}).get("titel"))


async def _rad_klick(b: dict, inter, was: str) -> None:
    stopp = was == "!stop"
    if not _dc_kann_musik(b) or _dc_stufe(b, inter.user, "musik") < (2 if stopp else 1):
        return await inter.response.send_message("Musik steuern darf deine Gruppe nicht." if stopp else "Musik darf deine Gruppe hier nicht.", ephemeral=True)
    await inter.response.defer()
    gid, wer = inter.guild_id or 0, inter.user.display_name
    if stopp:
        r = await dc_control(b["id"], "stop", None, gid, wer)
    else:
        tok = _RAD_LEISE.set(True)  # die Tafel zeigt schon, was läuft
        try:
            r = await dc_play(was, b["id"], von=wer, quelle="sender", member=inter.user if inter.guild else None, text_ch=inter.channel_id or 0)
        finally:
            _RAD_LEISE.reset(tok)
    p = _dc_find_player(b["id"], gid)
    if p and inter.message is not None:
        p["rad_tafel"] = inter.message
    e, v = _rad_tafel(_dc_lib(), b, gid)
    await inter.edit_original_response(embed=e, view=v)
    if r.get("fehler"):
        await inter.followup.send(r["fehler"][:1900], ephemeral=True)


_rad_prev_inter = _DCA_EV["interaction"]


async def _rad_ev_inter(b, cl, inter):
    cid = str((getattr(inter, "data", None) or {}).get("custom_id") or "")
    if not cid.startswith("rad:"):
        return await _rad_prev_inter(b, cl, inter)
    await _rad_klick(b, inter, cid[4:])


_DCA_EV["interaction"] = _rad_ev_inter
_rad_prev_cmds = _dc_commands


def _dc_commands(cl, bid: str, discord, app_commands) -> None:  # noqa: F811 - /radio ohne Namen zeigt die Sender
    _rad_prev_cmds(cl, bid, discord, app_commands)
    tree = cl.tree
    tree.remove_command("radio")

    @tree.command(name="radio", description="Webradio: Sender zum Antippen zeigen oder einen Sender abspielen")
    @app_commands.describe(sender="leer = Senderliste, sonst Name (auch andere Sender) oder Stream-Adresse")
    async def radio(inter, sender: str = ""):
        b = _dc_bot(bid) or {}
        if not _dc_kann_musik(b):
            return await inter.response.send_message(f"Ich bin {_dc_typ_text(b)} da. 🙂", ephemeral=True)
        if _dc_stufe(b, inter.user, "musik") < 1:
            return await inter.response.send_message("Musik darf deine Gruppe hier nicht.", ephemeral=True)
        if not sender.strip():
            e, v = _rad_tafel(discord, b, inter.guild_id or 0)
            await inter.response.send_message(embed=e, view=v)
            p = _dc_find_player(bid, inter.guild_id or 0)
            if p and inter.guild:
                m = await inter.original_response()
                p["rad_tafel"] = inter.channel.get_partial_message(m.id) if hasattr(inter.channel, "get_partial_message") else m
            return
        await inter.response.defer(thinking=True)
        r = await dc_play(sender, bid, von=inter.user.display_name, quelle="radio", member=inter.user if inter.guild else None, text_ch=inter.channel_id or 0)
        await inter.followup.send((r.get("meldung") or r.get("fehler") or "?")[:1990])

    @radio.autocomplete("sender")
    async def _radio_vorschlag(inter, text: str):
        k = _rad_schluessel(text)
        return [app_commands.Choice(name=f"{s['name']} ({s['genre']})" if s["genre"] else s["name"], value=s["name"])
                for s in _rad_liste() if k in _rad_schluessel(s["name"] + s["genre"])][:25]


async def _dc_message_cmd(b: dict, msg, text: str) -> str | None:  # noqa: F811 - + !radio
    pre = b.get("prefix") or "!"
    m = _re.match(r"^(?:web)?radio\b\s*(.*)$", text.strip()[len(pre):], _re.I | _re.S) if text.strip().startswith(pre) else None
    if not m or not _dc_kann_musik(b):
        return await _rad_prev_msgcmd(b, msg, text)
    if _dc_stufe(b, msg.author, "musik") < 1:
        return "Musik darf deine Gruppe hier nicht."
    if m[1].strip():
        r = await dc_play(m[1].strip(), b["id"], von=msg.author.display_name, quelle="radio", member=msg.author if msg.guild else None, text_ch=msg.channel.id)
        return r.get("meldung") or r.get("fehler")
    gid = getattr(msg.guild, "id", 0)
    e, v = _rad_tafel(_dc_lib(), b, gid)
    gesendet, p = await msg.channel.send(embed=e, view=v), _dc_find_player(b["id"], gid)
    if p:
        p["rad_tafel"] = gesendet
    return None


if __name__ == "__main__":
    main()
