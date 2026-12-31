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
