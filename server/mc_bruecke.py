"""Brücke Minecraft → devsven.de (23.12.2026).

Die Devsven-Plugins der Minecraft-Server fragen nicht mehr einzeln die Webseite, sondern diesen Dienst auf demselben Rechner
(web.json: http://127.0.0.1:8791/minecraft_netz.php). Er sammelt die Abfragen einige Sekunden und schickt sie als EIN Bündel an
minecraft_buendel.php. Jede Abfrage bekommt genau ihre eigene Antwort, für die Plugins ändert sich nichts.
Ein kurzer Aussetzer bekommt einen zweiten Versuch. Ist die Webseite länger weg, kommt sofort 503 zurück und die Pause bis zum nächsten Versuch wächst. Die Plugins arbeiten dann mit ihrem letzten Stand weiter.

Unter AMP läuft die Brücke als eigener Prozess (Fern): Sie bleibt an, wenn der Botserver neu startet oder ein Update bekommt
(30.12.2026: jeder Neustart gab auf allen Servern „Connection refused“). Hat sich diese Datei geändert, startet erst die neue Brücke,
dann endet die alte. Endet start.sh (AMP „Stop“, Kill), endet sie auch. Ohne start.sh läuft sie wie früher als Thread im Botserver.
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import os
import re
import signal
import socket
import subprocess
import sys
import threading
import time
import urllib.request
from collections import deque
from pathlib import Path

import httpx
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response

PFAD = "/_scripts/php/interface/"
NAME = re.compile(r"^minecraft_(?:([a-z]{1,20})_)?netz\.php$")
WARTEN = 5.0          # so lange sammeln (die Plugins warten 10 Sekunden auf eine Antwort)
WARTEN_PROTOKOLL = 1.0  # kommt auch beim Stoppen eines Servers, da wartet das Plugin nur 2,5 Sekunden
WARTEN_EILIG = 0.05   # ein Spieler wartet auf die Antwort (Ticket, /verbinden)
MAX_BUENDEL = 4_000_000
MAX_ROH = 8_388_608
MAX_JOBS = 100
PAUSE_MAX = 60.0
NOCHMAL_NACH = 1.5      # kurzer Aussetzer: so lange warten, dann ein zweiter Versuch
NOCHMAL_BIS = 2.0       # nur wenn der erste Versuch schnell gescheitert ist, sonst geben die Plugins vorher auf
LEERLAUF = 2.0          # Strato schließt ungenutzte Verbindungen nach 3 s (gemessen 27.12.2026), httpx nutzt sie sonst bis 5 s weiter: die Abfrage geht dann ins Leere
WEG_NACH = 300          # so lange ohne Abfrage gilt ein Server als weg
BERICHT = 300.0         # Zusammenfassung in der Konsole
MELDER_TAKT = 10.0


def melde(text: str) -> None:
    """Eintrag in der AMP-Konsole"""
    print(f"[Brücke] {text}", flush=True)


def _zahl(n: int, eins: str, viele: str) -> str:
    return f"{n} {eins if n == 1 else viele}"


def neuer_client() -> httpx.AsyncClient:
    return httpx.AsyncClient(timeout=httpx.Timeout(40.0, connect=6.0), follow_redirects=False,
                             limits=httpx.Limits(max_connections=4, max_keepalive_connections=2, keepalive_expiry=LEERLAUF))


class Job:
    __slots__ = ("ziel", "key", "roh", "karte", "agent", "art", "bis", "eilig", "fertig")

    def __init__(self, ziel, key, roh, karte, agent, art, warten, eilig, fertig):
        self.ziel, self.key, self.roh, self.karte, self.agent, self.art = ziel, key, roh, karte, agent, art
        self.bis, self.eilig, self.fertig = time.monotonic() + warten, eilig, fertig


def _einordnen(ziel: str, roh: bytes, karte) -> tuple[float, bool, str]:
    """(Wartezeit, eilig, Server-Kennung)"""
    if karte is not None:
        return WARTEN, False, karte.split("|", 1)[0].lower()
    try:
        d = json.loads(roh)
    except ValueError:
        d = None
    if not isinstance(d, dict):
        return WARTEN, False, ""
    sid = d.get("server") if isinstance(d.get("server"), str) else ""
    aktion = d.get("aktion")
    if (ziel == "tickets" and aktion not in ("abgleich", "zugestellt")) or (ziel == "" and aktion == "verbinden") or (ziel == "events" and aktion == "schicht") or d.get("aus") is True:
        return WARTEN_EILIG, True, sid.lower()
    return (WARTEN_PROTOKOLL if ziel == "protokoll" else WARTEN), False, sid.lower()


class Bruecke:
    def __init__(self, basis, version=lambda: "", client=None):
        self.basis, self.version = basis, version       # basis() -> "https://devsven.de"
        self.normal: deque[Job] = deque()
        self.eilig: deque[Job] = deque()
        self.wach: dict[str, asyncio.Event] = {}
        self.client = client
        self.server: dict[str, int] = {}                # Kennung -> letzte Abfrage (Unixzeit)
        self.direkt: dict[str, float] = {}              # Endpunkte, die nicht ins Bündel passen
        self.solo: dict[str, float] = {}                # Endpunkte, bei denen PHP ausgestiegen ist
        self.pause, self.pause_bis, self.fehler = 0.0, 0.0, ""
        self.takt: deque[tuple[float, int]] = deque(maxlen=2000)  # (Zeit, Abfragen je Aufruf der Webseite)
        self.direkt_sperre = asyncio.Semaphore(1)
        self.seit = time.time()
        self.laeuft = False
        self.namen: dict[str, str] = {}                 # Kennung -> Name, kommt von der Webseite mit
        self.da: set[str] = set()                       # Server, die in der Konsole schon gemeldet sind
        self.weg_seit = 0.0                             # Beginn der Störung (Unixzeit)
        self.schluessel_t = 0.0

    # ---------- Konsole ----------
    def name(self, sid: str) -> str:
        return self.namen.get(sid) or f"Server {sid[:8]}"

    def _namen_merken(self, d) -> None:
        if isinstance(d, dict):
            self.namen = {str(k).lower(): n for k, v in list(d.items())[:200] if (n := "".join(z for z in str(v) if z.isprintable()).strip()[:40])}

    def server_melden(self) -> None:
        """Neue und verschwundene Server"""
        jetzt = time.time()
        for sid, t in list(self.server.items()):
            if sid not in self.da and jetzt - t < WEG_NACH:
                self.da.add(sid)
                melde(f"{self.name(sid)} fragt jetzt über die Brücke.")
            elif sid in self.da and jetzt - t >= WEG_NACH:
                self.da.discard(sid)
                melde(f"{self.name(sid)} hat seit {WEG_NACH // 60} Minuten nichts mehr gefragt (Server aus oder direkt verbunden).")

    def bericht(self) -> str:
        """Zusammenfassung der letzten 5 Minuten, leer wenn nichts los war"""
        ab = time.time() - 300
        t = [n for z, n in self.takt if z > ab]
        if self.weg_seit:
            return f"devsven.de antwortet seit {max(1, round((time.time() - self.weg_seit) / 60))} Min. nicht ({self.fehler}). Die Server laufen mit dem letzten Stand weiter."
        if not t:
            return ""
        return f"Letzte 5 Min.: {_zahl(len(self.da), 'Server', 'Server')}, {_zahl(sum(t), 'Abfrage', 'Abfragen')} in {_zahl(len(t), 'Aufruf', 'Aufrufen')} an devsven.de."

    async def melder(self) -> None:
        naechster = time.monotonic() + BERICHT
        while True:
            await asyncio.sleep(MELDER_TAKT)
            self.server_melden()
            if time.monotonic() >= naechster:
                naechster = time.monotonic() + BERICHT
                if text := self.bericht():
                    melde(text)

    # ---------- Annahme ----------
    async def frage(self, ziel: str, key: str, roh: bytes, karte=None, art="application/json", agent="") -> tuple[int, bytes]:
        warten, eilig, sid = _einordnen(ziel, roh, karte)
        if sid and re.fullmatch(r"[a-z0-9-]{1,64}", sid):
            self.server[sid] = int(time.time())
        if time.monotonic() < self.pause_bis:
            return self._weg()
        job = Job(ziel, key, roh, karte, agent, art, warten, eilig, asyncio.get_running_loop().create_future())
        spur = "eilig" if eilig else "normal"
        (self.eilig if eilig else self.normal).append(job)
        self.wach[spur].set()
        return await job.fertig

    def _weg(self) -> tuple[int, bytes]:
        return 503, json.dumps({"ok": False, "fehler": f"Webseite gerade nicht erreichbar ({self.fehler})"}, ensure_ascii=False).encode()

    # ---------- Sammeln ----------
    async def lauf(self) -> None:
        self.wach = {"normal": asyncio.Event(), "eilig": asyncio.Event()}
        self.client = self.client or neuer_client()
        await asyncio.gather(self._spur("normal", self.normal), self._spur("eilig", self.eilig))

    async def _spur(self, name: str, reihe: deque) -> None:
        wach = self.wach[name]
        while True:
            if not reihe:
                wach.clear()
                await wach.wait()
            rest = min(j.bis for j in reihe) - time.monotonic()
            if rest > 0 and len(reihe) < MAX_JOBS and sum(len(j.roh) for j in reihe) < MAX_BUENDEL:
                wach.clear()
                try:
                    await asyncio.wait_for(wach.wait(), rest)
                except asyncio.TimeoutError:
                    pass
                continue
            jobs = self._nehmen(reihe)
            try:
                await self._schicken(jobs)
            except Exception as exc:  # noqa: BLE001
                self._stoerung(type(exc).__name__)
            for j in jobs:
                if not j.fertig.done():
                    j.fertig.set_result(self._weg())

    def _nehmen(self, reihe: deque) -> list[Job]:
        """Nächstes Bündel: gleicher Schlüssel, Größe begrenzt, Problemfälle für sich."""
        jetzt, erster = time.monotonic(), reihe[0]

        def allein(j):
            return next((j.ziel for d in (self.direkt, self.solo) if d.get(j.ziel, 0) > jetzt), None) if j.ziel in self.direkt or j.ziel in self.solo else None

        art, raus, bleibt, groesse = allein(erster), [], [], 0
        while reihe:
            j = reihe.popleft()
            if j.key == erster.key and allein(j) == art and len(raus) < MAX_JOBS and (not raus or groesse + len(j.roh) <= MAX_BUENDEL):
                raus.append(j)
                groesse += len(j.roh)
            else:
                bleibt.append(j)
        reihe.extend(bleibt)
        return raus

    # ---------- Senden ----------
    def _stoerung(self, grund: str) -> None:
        self.fehler = grund
        self.pause = min(PAUSE_MAX, self.pause * 2 or 10.0)
        self.pause_bis = time.monotonic() + self.pause
        if not self.weg_seit:
            self.weg_seit = time.time()
            melde(f"devsven.de antwortet nicht ({grund}). Die Server laufen mit dem letzten Stand weiter, ich versuche es von selbst wieder.")

    def _gut(self) -> None:
        self.pause, self.pause_bis, self.fehler = 0.0, 0.0, ""
        if self.weg_seit:
            melde(f"devsven.de antwortet wieder (Ausfall {_zahl(max(1, round(time.time() - self.weg_seit)), 'Sekunde', 'Sekunden')}).")
            self.weg_seit = 0.0

    async def _post(self, datei: str, eilig: bool, **kw) -> httpx.Response:
        """Ein Aufruf der Webseite. Ein einzelner Aussetzer (26.12.2026: jedes Mal ~40 Warnungen auf allen Servern) bekommt einen
        zweiten Versuch. Während einer Störung nicht, das würde die Webseite nur belasten."""
        url = self.basis().rstrip("/") + PFAD + datei
        start = time.monotonic()
        try:
            r = await self.client.post(url, **kw)
            if r.status_code not in (502, 503, 504):   # 500: PHP lief schon, nicht doppelt ausführen
                return r
            fehler = None
        except httpx.TimeoutException:
            raise
        except httpx.TransportError as exc:
            # Abriss ohne Antwort: vielleicht kam die Anfrage doch an. Ein neues Ticket darf nicht doppelt entstehen.
            if eilig and not isinstance(exc, httpx.ConnectError):
                raise
            r, fehler = None, exc
        if self.weg_seit or time.monotonic() - start > NOCHMAL_BIS:
            if fehler:
                raise fehler
            return r
        await asyncio.sleep(NOCHMAL_NACH)
        return await self.client.post(url, **kw)

    async def _schicken(self, jobs: list[Job]) -> None:
        jetzt = time.monotonic()
        if jetzt < self.pause_bis:
            return
        if self.direkt.get(jobs[0].ziel, 0) > jetzt or self.direkt.get("*", 0) > jetzt:
            for j in jobs:
                await self._einzeln(j)
            return
        liste = []
        for i, j in enumerate(jobs):
            d = {"id": i, "ziel": j.ziel}
            try:
                d["roh"] = j.roh.decode("utf-8") if j.karte is None else ""
            except UnicodeDecodeError:
                d["roh"] = ""
            if not d["roh"] and j.roh:
                d.pop("roh")
                d["b64"] = base64.b64encode(j.roh).decode()
            if j.karte is not None:
                d["karte"] = j.karte
            liste.append(d)
        grenze = time.time() - 900
        stand = {"version": self.version(), "server": {k: v for k, v in self.server.items() if v > grenze}}
        self.takt.append((time.time(), len(jobs)))
        r = await self._post("minecraft_buendel.php", any(j.eilig for j in jobs),
                                   content=json.dumps({"v": 1, "bruecke": stand, "jobs": liste}, ensure_ascii=False).encode(),
                                   headers={"Content-Type": "application/json", "X-Netz-Key": jobs[0].key, "User-Agent": "Devsven_Bruecke/1", "Accept-Encoding": "identity"})
        if r.status_code == 403:       # falscher Schlüssel: keine Störung der Webseite
            if time.time() - self.schluessel_t > 600:
                self.schluessel_t = time.time()
                melde("devsven.de lehnt den Schlüssel eines Servers ab. Auf Minecraft › Verbindung noch einmal umstellen.")
            for j in jobs:
                j.fertig.set_result((403, b'{"ok":false,"fehler":"Schl\\u00fcssel abgelehnt."}'))
            return
        if r.status_code in (301, 302, 404):   # Webseite kennt das Bündel (noch) nicht
            if "*" not in self.direkt:
                melde("devsven.de kennt die gebündelte Abfrage nicht, ich reiche alles einzeln weiter.")
            self.direkt["*"] = jetzt + 600
            for j in jobs:
                await self._einzeln(j)
            return
        if r.status_code != 200:
            return self._stoerung(f"Antwort {r.status_code}")
        try:
            d = r.json()
            antworten = {int(a["id"]): a for a in d["antworten"]}
        except (ValueError, KeyError, TypeError):
            return self._stoerung("Antwort nicht lesbar")
        self._gut()
        self._namen_merken(d.get("namen"))
        if isinstance(d.get("abbruch"), str):
            self.solo["" if d["abbruch"] == "netz" else d["abbruch"]] = jetzt + 3600
            melde(f"devsven.de bricht bei „{d['abbruch']}“ ab, das wird eine Stunde lang einzeln gefragt.")
        for i, j in enumerate(jobs):
            a = antworten.get(i)
            if not a:
                continue               # kam nicht mehr dran, das Plugin fragt gleich noch einmal
            if a.get("direkt"):
                self.direkt[j.ziel] = jetzt + 600
                await self._einzeln(j)
            else:
                j.fertig.set_result((int(a["code"]), str(a.get("text", "")).encode()))

    async def _einzeln(self, j: Job) -> None:
        kopf = {"Content-Type": j.art, "X-Netz-Key": j.key, "User-Agent": j.agent or "Devsven_Bruecke/1", "Accept-Encoding": "identity"}
        if j.karte is not None:
            kopf["X-Karte"] = j.karte
        async with self.direkt_sperre:
            if time.monotonic() < self.pause_bis:
                return
            self.takt.append((time.time(), 1))
            r = await self._post(f"minecraft_{j.ziel + '_' if j.ziel else ''}netz.php", j.eilig, content=j.roh, headers=kopf)
        if r.status_code >= 500 or r.status_code in (301, 302):
            return self._stoerung(f"Antwort {r.status_code}")
        self._gut()
        j.fertig.set_result((r.status_code, r.content))

    # ---------- Anzeige ----------
    def stand(self) -> dict:
        ab = time.time() - 300
        t = [n for z, n in self.takt if z > ab]
        dauer = max(1.0, min(300.0, time.time() - self.seit)) / 60
        return {"server": sum(v > ab for v in self.server.values()), "abfragen_min": round(sum(t) / dauer, 1), "aufrufe_min": round(len(t) / dauer, 1),
                "fehler": self.fehler if time.monotonic() < self.pause_bis else ""}


def app_bauen(b: Bruecke) -> FastAPI:
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)

    @app.on_event("startup")
    async def _start():
        app.state.lauf = asyncio.create_task(b.lauf())
        while not b.wach:
            await asyncio.sleep(0)
        b.laeuft = True
        app.state.melder = asyncio.create_task(b.melder())

    @app.get("/health")
    async def _health():
        return {"ok": True, "dienst": "minecraft-bruecke", **b.stand()}

    @app.post("/{pfad:path}")
    async def _post(pfad: str, request: Request):
        m = NAME.match(pfad.rsplit("/", 1)[-1])
        key = request.headers.get("x-netz-key", "")
        if not m:
            return JSONResponse({"ok": False, "fehler": "Diese Adresse gibt es nicht."}, status_code=404)
        if len(key) < 32:
            return JSONResponse({"ok": False, "fehler": "Schlüssel fehlt."}, status_code=403)
        teile, groesse = [], 0
        async for t in request.stream():
            groesse += len(t)
            if groesse > MAX_ROH:
                return JSONResponse({"ok": False, "fehler": "Zu groß."}, status_code=413)
            teile.append(t)
        code, text = await b.frage(m[1] or "", key, b"".join(teile), request.headers.get("x-karte"),
                                   request.headers.get("content-type", "application/json"), request.headers.get("user-agent", ""))
        return Response(text, status_code=code, media_type="application/json; charset=utf-8")

    return app


def starten(basis, version, host: str = "127.0.0.1", port: int = 8791) -> Bruecke:
    """Startet die Brücke im Hintergrund. Klappt es nicht (Port belegt), laufen die Bots trotzdem."""
    import uvicorn  # noqa: PLC0415
    b = Bruecke(basis, version)

    def _lauf():
        try:
            # h11 statt httptools: Java bietet beim ersten Aufruf HTTP/2 an („Upgrade: h2c“), dann verliert httptools den Inhalt (Tickets, 23.12.2026)
            uvicorn.Server(uvicorn.Config(app_bauen(b), host=host, port=port, http="h11", log_level="error", access_log=False, timeout_graceful_shutdown=2)).run()
        except BaseException as exc:  # noqa: BLE001 - uvicorn beendet sich bei belegtem Port mit SystemExit
            b.fehler, b.pause_bis = f"nicht gestartet ({type(exc).__name__})", float("inf")
        b.laeuft = False
        melde(f"Minecraft-Brücke auf Port {port} läuft nicht mehr.")

    threading.Thread(target=_lauf, daemon=True, name="mc-bruecke").start()
    return b


# ---------- Eigener Prozess (30.12.2026) ----------
DATEI = Path(__file__).resolve()
ZIEL = "bruecke_ziel.json"      # schreibt der Botserver: Adresse der Webseite, Version
PROZESS = "bruecke.json"        # schreibt die Brücke, sobald sie Anfragen annimmt: pid, port, code, waechter
AUSLAUFEN = 12                  # so lange darf die alte Brücke angefangene Abfragen noch beantworten


def code_stand() -> str:
    return hashlib.sha256(DATEI.read_bytes()).hexdigest()[:16]


def _json_lesen(p: Path) -> dict:
    try:
        d = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return d if isinstance(d, dict) else {}


def _json_schreiben(p: Path, d: dict) -> None:
    neu = p.with_name(f"{p.name}.{os.getpid()}")
    neu.write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")
    neu.replace(p)


def _ist_bruecke(pid) -> bool:
    """Läuft unter dieser Nummer wirklich eine Brücke? (Nummern werden wiederverwendet)"""
    try:
        return isinstance(pid, int) and pid > 1 and DATEI.name.encode() in Path(f"/proc/{pid}/cmdline").read_bytes()
    except OSError:
        return False


def _lebt(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        pass
    return True


class Fern:
    """Die Brücke als eigener Prozess, vom Botserver aus gesehen: starten, wenn keine passende läuft, und den Stand abfragen."""

    def __init__(self, basis, version, port: int, ordner: Path, waechter: int):
        self.basis, self.version, self.port, self.ordner, self.waechter = basis, version, port, ordner, waechter
        self.code = code_stand()
        self.laeuft, self.fehler = False, ""
        self._stand = {"server": 0, "abfragen_min": 0.0, "aufrufe_min": 0.0, "fehler": ""}
        self._ziel: dict = {}
        self._netz = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def stand(self) -> dict:
        return {**self._stand, "fehler": self.fehler or self._stand["fehler"]}

    def _ziel_schreiben(self) -> None:
        z = {"basis": self.basis(), "version": self.version()}
        if z != self._ziel:
            _json_schreiben(self.ordner / ZIEL, z)
            self._ziel = z

    def _abfragen(self) -> bool:
        try:
            with self._netz.open(f"http://127.0.0.1:{self.port}/health", timeout=5) as r:
                d = json.load(r)
        except (OSError, ValueError):
            return False
        if not isinstance(d, dict) or d.get("dienst") != "minecraft-bruecke":
            return False
        self._stand = {k: d.get(k, v) for k, v in self._stand.items()}
        return True

    def _starten(self, alt: int | None) -> None:
        p = subprocess.Popen([sys.executable, "-I", "-W", "ignore", str(DATEI), str(self.port), str(self.ordner), str(self.waechter)],
                             stdin=subprocess.DEVNULL, cwd=self.ordner, start_new_session=True)
        ende = time.monotonic() + 30
        while _json_lesen(self.ordner / PROZESS).get("pid") != p.pid:
            if p.poll() is not None:
                raise RuntimeError(f"nicht gestartet (Code {p.returncode}, Port {self.port} belegt?)")
            if time.monotonic() > ende:
                p.kill()
                p.wait()
                raise RuntimeError("nicht gestartet (keine Antwort)")
            time.sleep(0.1)
        threading.Thread(target=p.wait, daemon=True, name="mc-bruecke-ende").start()   # sonst bliebe sie nach ihrem Ende als Zombie stehen
        if alt:   # erst jetzt: beide nehmen kurz gemeinsam an, es wird keine Abfrage abgewiesen
            try:
                os.kill(alt, signal.SIGTERM)
            except ProcessLookupError:
                pass

    def pruefen(self) -> None:
        self._ziel_schreiben()
        d = _json_lesen(self.ordner / PROZESS)
        pid = d.get("pid") if _ist_bruecke(d.get("pid")) else None
        if not pid or (d.get("code"), d.get("port"), d.get("waechter")) != (self.code, self.port, self.waechter):
            self._starten(pid)
        ok = self._abfragen()
        self.laeuft, self.fehler = ok, "" if ok else "antwortet nicht"

    def lauf(self) -> None:
        while True:
            try:
                self.pruefen()
            except Exception as exc:  # noqa: BLE001 - die Bots laufen auch ohne Brücke
                grund = str(exc) or type(exc).__name__
                if grund != self.fehler:
                    melde(f"Minecraft-Brücke: {grund}")
                self.laeuft, self.fehler = False, grund
            time.sleep(5 if self.laeuft else 10)


def starten_eigen(basis, version, port: int, ordner, waechter: int) -> Fern:
    f = Fern(basis, version, port, Path(ordner), waechter)
    threading.Thread(target=f.lauf, daemon=True, name="mc-bruecke").start()
    return f


def haupt(port: int, ordner: Path, waechter: int) -> int:
    import uvicorn  # noqa: PLC0415
    gelesen: dict = {"t": None, "d": {}}

    def ziel(feld: str, sonst: str) -> str:
        try:
            t = (ordner / ZIEL).stat().st_mtime_ns
            if t != gelesen["t"]:
                gelesen.update(t=t, d=_json_lesen(ordner / ZIEL))
        except OSError:
            pass
        return str(gelesen["d"].get(feld) or sonst)

    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)   # alte und neue Brücke dürfen kurz gleichzeitig annehmen
    try:
        s.bind(("127.0.0.1", port))
    except OSError:
        return 3
    srv = uvicorn.Server(uvicorn.Config(app_bauen(Bruecke(lambda: ziel("basis", "https://devsven.de"), lambda: ziel("version", ""))),
                                        http="h11", log_level="error", access_log=False, timeout_graceful_shutdown=AUSLAUFEN))

    def _wache():
        while not srv.started:
            time.sleep(0.05)
        _json_schreiben(ordner / PROZESS, {"pid": os.getpid(), "port": port, "code": code_stand(), "waechter": waechter})
        while _lebt(waechter):
            time.sleep(1)
        os._exit(0)   # AMP hat den Botserver beendet: nichts übrig lassen, sonst bleibt AMP bei „Stopping“ hängen

    threading.Thread(target=_wache, daemon=True, name="wache").start()
    srv.run(sockets=[s])
    return 0


if __name__ == "__main__":
    sys.exit(haupt(int(sys.argv[1]), Path(sys.argv[2]), int(sys.argv[3])))
