"""Xbox-Freund-Bot (25.12.2026): startet MCXboxBroadcast Standalone neben den Discord-Bots und hält ihn am Laufen.

Wer den Xbox-Account des Bots als Freund hat, sieht das Minecraft-Netzwerk in der Freundesliste (Switch, Xbox, PlayStation, Handy).
Der Bot vermittelt nur, die Spieler verbinden sich danach direkt mit Geyser.

Alles liegt in data/xboxbot/ (nur für den Benutzer des Botservers lesbar, bleibt bei Updates erhalten):
  java/            eigenes Java (Temurin), Prüfsumme wird geprüft
  MCXboxBroadcastStandalone.jar  nur von github.com/MCXboxBroadcast/Broadcaster/releases, Prüfsumme wird geprüft
  config.yml       legt das Programm selbst an, hier werden nur vorhandene Schlüssel geändert
  screenshot.jpg   Banner auf der Profilseite des Kontos (devsven.de › Minecraft › Switch), das Programm liest ihn nur beim Start
  cache/           Anmeldung bei Microsoft. Verlässt diesen Ordner nie: nicht ins Protokoll, nicht zur Webseite.

Eingestellt wird auf devsven.de › System › Xbox-Bot. Das Passwort sieht dieser Dienst nie: Angemeldet wird mit einem Code bei Microsoft.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import platform
import re
import shutil
import struct
import subprocess
import tarfile
import threading
import time
from collections import deque
from pathlib import Path

import httpx
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature

JAR = "MCXboxBroadcastStandalone.jar"
REPO = "MCXboxBroadcast/Broadcaster"
RELEASES = f"https://github.com/{REPO}/releases"
# Geprüfter Stand, falls die Release-Abfrage beim ersten Mal nicht geht
FEST = ("167", "a84afe8d8fab85bf5d7ff9ae715f27d6b12f49e5086b99c1716631279088388d")
JAVA_API = "https://api.adoptium.net/v3/assets/latest/21/hotspot"
VORGABE = {"autostart": True, "adresse": "amp.devsven.de", "port": 19132, "abfragen": True, "annehmen": True, "einladen": True,
           "inaktive": False, "updates": True}
PAUSEN = (5, 15, 30, 60, 120, 300)   # Sekunden bis zum nächsten Versuch nach einem Absturz
CODE_GILT = 900                      # so lange gilt ein Anmelde-Code bei Microsoft
CODE_RUNDEN = 4                      # so oft kommt von selbst ein neuer Code, danach erst wieder auf Knopfdruck
STILL_MAX = 600                      # keine Meldung mehr vom Bot: neu starten
TAKT = 5.0                           # so oft sieht der Wächter nach
UPDATE_TAKT = 86400
LOG_TAGE = 14
BANNER_URL = "https://devsven.de/style/interface/minecraft-pakete/"
BANNER_MAX = 3_000_000
BANNER_WIEDER = 300                  # Banner ließ sich nicht holen: so lange warten
ANFRAGEN_TAKT = 60                   # so oft wird nach offenen Freundschaftsanfragen gesehen
ANFRAGEN = "https://peoplehub.xboxlive.com/users/me/people/friendrequests(received)"
XSTS = "https://xsts.auth.xboxlive.com/xsts/authorize"
ERNEUERN_TAKT = 3600                 # so oft darf der Bot höchstens neu starten, um die ganze Xbox-Anmeldung zu erneuern
TRENN_OFT, TRENN_ZEIT = 3, 1800      # so viele Trennungen von Xbox in so vielen Sekunden sind nicht mehr normal
FREUND = "https://social.xboxlive.com/users/me/people/friends/v2/xuid({})"
# Warum Microsoft eine Anmeldung ablehnt: steht in den Zeilen nach „Failed to get/refresh auth token“
ANMELDE_GRUND = [
    (r"XO_E_ACCOUNT_CREATION_REQUIRED|doesn't have an Xbox profile|2148916233", "Das Konto hat noch kein Xbox-Profil. Bitte auf xbox.com anmelden und einen Gamertag anlegen"),
    (r"TERMS_OF_USE_NOT_ACCEPTED|Terms of Service|2148916234", "Das Konto hat die Xbox-Bedingungen noch nicht bestätigt. Bitte einmal auf xbox.com anmelden"),
    (r"AGE_VERIFICATION|proof of age|2148916236", "Microsoft verlangt eine Altersprüfung für das Konto (xbox.com, dort anmelden)"),
    (r"CHILD_NOT_IN_FAMILY|is a child|2148916238", "Das Konto ist ein Kinderkonto und braucht eine Familiengruppe bei Microsoft"),
    (r"ENFORCEMENT_BAN|was banned by Xbox|2148916227", "Das Konto ist bei Xbox gesperrt"),
]

ANSI = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]|\x1b[=>]")
KOPF = re.compile(r"^>?\s*\[(\d\d:\d\d:\d\d) (\w+)\]\s*(.*)$")
GEHEIM = re.compile(r"eyJ[\w.-]{10,}|[A-Za-z0-9+/_=.-]{40,}|(?<=[?&])[\w-]+=[^\s&]+")
ADRESSE = re.compile(r"^(?=.{1,253}$)[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?)*$")

# Meldungen des Programms -> (Art, Text). Unbekannte Warnungen und Fehler kommen gekürzt durch, unbekannte Infos nicht.
TEXTE = [
    (r"Added (.+) \(\d+\) as a friend", "ok", "{0} als Freund angenommen"),
    (r"Sent a friend request to (.+) \(\d+\)", "info", "Freundschaftsanfrage an {0} geschickt"),
    (r"Removed (.+) \(\d+\) as a friend", "info", "{0} ist kein Freund mehr"),
    (r"Removing player (.+) \(\d+\) from friends due to inactivity", "info", "{0} wird wegen Inaktivität entfernt"),
    (r"Relayed bedrock client (.+) \(\d+\) to target server", "ok", "{0} ans Netzwerk weitergeleitet"),
    (r"Creation of Xbox LIVE session was successful", "ok", "Netzwerk wird Freunden angezeigt"),
    (r"Friend list full, unable to add (.+) \(\d+\)", "fehler", "Freundesliste voll, {0} passt nicht mehr hinein"),
    (r"Unable to add (.+) \(\d+\) as a friend due to restrictions", "warn", "{0} kann wegen der eigenen Xbox-Einstellungen nicht Freund werden"),
    (r"Failed to relay offer from \S+ to \S+: (.+)", "fehler", "Weiterleiten ans Netzwerk ging nicht: {0}"),
    (r"Auth grant expired", "warn", "Anmeldung abgelaufen, neuer Code nötig"),
    (r"Re-auth still failed with invalid_grant", "fehler", "Anmeldung abgelehnt. Bitte mit E-Mail und Passwort anmelden, nicht ohne Passwort"),
    (r"account requiring age verification", "fehler", "Microsoft verlangt eine Altersprüfung für das Konto (xbox.com, dort anmelden)"),
    (r"'Others can see if you're online' is set to 'Only Me'", "warn",
     "Freunde sehen das Netzwerk nicht: Beim Bot-Konto steht „Andere können sehen, ob du online bist“ auf „Nur ich“"),
    (r"Failed to get/refresh auth token|Failed to refresh tokens", "fehler", "Anmeldung bei Microsoft ging nicht"),
    (r"Successfully set showcase image", "ok", "Banner auf der Profilseite gesetzt"),
    (r"Unable to set showcase image, you are likely being rate limited", "warn", "Banner nicht gesetzt: Xbox lässt gerade keine weiteren Bilder zu"),
    (r"Failed to upload and set featured gallery image:? ?(.*)", "warn", "Banner nicht gesetzt: {0}"),
]
STILLE = re.compile(r"Connection to websocket lost|^RTA Websocket .* error|Updated session!|Failed to ping server|Failed to update session|Change it to 'Everyone'|Successfully authenticated|To sign in, use a web")


def melde(text: str) -> None:
    """Eintrag in der AMP-Konsole (nie Code oder Anmeldedaten)"""
    print(f"[Xbox-Bot] {text}", flush=True)


def ohne_geheimes(text: str) -> str:
    return GEHEIM.sub("***", text)


def einstellungen_sauber(x) -> dict:
    """Nur bekannte Felder mit gültigen Werten, sonst die Vorgabe."""
    x = x if isinstance(x, dict) else {}
    o = {k: (bool(x[k]) if k in x and x[k] is not None else v) if isinstance(v, bool) else v for k, v in VORGABE.items()}
    a = str(x.get("adresse") or "").strip().lower()
    if ADRESSE.match(a) and a != "auto":
        o["adresse"] = a
    try:
        p = int(x.get("port") or 0)
    except (TypeError, ValueError):
        p = 0
    if 1 <= p <= 65535:
        o["port"] = p
    return o


OHNE_IPV6 = "Die Einstellung für IPv6 fehlt nach einem Update. Spieler kommen nur noch über IPv4 rein"


def config_werte(e: dict) -> dict:
    return {("session", "remote-address"): e["adresse"], ("session", "remote-port"): str(e["port"]), ("session", "query-server"): e["abfragen"],
            ("friend-sync", "auto-friend"): e["annehmen"], ("friend-sync", "initial-invite"): e["einladen"],
            ("friend-sync", "expiry", "enabled"): e["inaktive"],
            # Vorgabe des Programms ist false: Dann fehlen in der Anfrage alle IPv6-Adressen des Spielers. Klappt UDP über IPv4
            # nicht (Firewall, geteilte IPv4 beim Anbieter), meldet die Switch „Door“.
            ("session", "allow-ipv6"): True,
            ("debug-mode",): False}  # Debug schreibt Anmelde-Tokens der Spieler ins Protokoll


def config_setzen(text: str, werte: dict) -> tuple[str, list]:
    """Ändert nur Werte, die in der config.yml schon stehen. Rückgabe: neuer Text und Schlüssel, die fehlen."""
    offen, pfad, block, aus = dict(werte), [], None, []
    for z in text.split("\n"):
        ein = len(z) - len(z.lstrip(" "))
        if block is not None and (not z.strip() or ein > block):  # mehrzeiliger Text
            aus.append(z)
            continue
        block = None
        m = re.match(r"^( *)([\w-]+):(?:\s+(.*))?$", z)
        if not m:
            aus.append(z)
            continue
        while pfad and pfad[-1][0] >= ein:
            pfad.pop()
        pfad.append((ein, m[2]))
        if re.match(r"^[|>]", m[3] or ""):
            block = ein
        k = tuple(p[1] for p in pfad)
        if k in offen:
            w = offen.pop(k)
            z = f"{m[1]}{m[2]}: {('true' if w else 'false') if isinstance(w, bool) else w}"
        aus.append(z)
    return "\n".join(aus), [".".join(k) for k in offen]


def unterschreiben(anfrage: httpx.Request, schluessel) -> None:
    """Unterschreibt eine Anfrage an Xbox wie die Xbox-App, mit dem Geräteschlüssel der Anmeldung. Ohne Schlüssel bleibt sie, wie sie ist."""
    if not isinstance(schluessel, dict) or not schluessel.get("privateKey"):
        return
    k = serialization.load_der_private_key(base64.b64decode(schluessel["privateKey"]), None)
    zeit = (int(time.time()) + 11644473600) * 10_000_000  # Windows-Zeit
    kopf = struct.pack(">Iq", 1, zeit)
    teile = (struct.pack(">I", 1), struct.pack(">q", zeit), anfrage.method.encode(), anfrage.url.raw_path,
             anfrage.headers.get("Authorization", "").encode(), anfrage.content)
    a, b = decode_dss_signature(k.sign(b"".join(t + b"\0" for t in teile), ec.ECDSA(hashes.SHA256())))
    anfrage.headers["Signature"] = base64.b64encode(kopf + a.to_bytes(32, "big") + b.to_bytes(32, "big")).decode()


class XboxBot:
    def __init__(self, ordner: Path, http=None):
        self.d = Path(ordner)
        self._http = http or (lambda: httpx.Client(timeout=httpx.Timeout(30.0, read=120.0), follow_redirects=True,
                                                   headers={"User-Agent": "DevsvenBotserver"}))
        self._schloss = threading.RLock()
        self._weck = threading.Event()
        self._ende = False
        self._proc = None
        self._thread = None
        self._neustart = self._abmelden = self._update = self._frisch = False
        self._erneuert_t = 0.0
        self._runden = 0
        self._probelauf = False  # nur zum Anlegen der config.yml, dessen Code gilt nicht
        self.log: deque = deque(maxlen=60)
        self.e = einstellungen_sauber(self._json("einstellungen.json"))
        self.bekannt = (self.d / "einstellungen.json").exists()  # erst nach dem ersten Abgleich mit devsven.de
        self.soll = self.bekannt and self.e["autostart"]
        self.zustand, self.fehler = "aus", ""
        self._leeren()
        j = self._json("jar.json")
        self.build, self.sha = str(j.get("build") or ""), str(j.get("sha") or "")
        self.geprueft = float(j.get("geprueft") or 0)
        self.gamertag, self.freunde = str(j.get("gamertag") or ""), None
        b = self._json("banner.json")
        da = (self.d / "screenshot.jpg").exists()
        self.banner_ist, self.banner_lage = (str(b.get("sha") or ""), str(b.get("lage") or "")) if da else ("", "")
        self._banner_soll: dict = {}
        self._banner_t = 0.0

    # ---------------- Hilfen ----------------
    def _json(self, name: str) -> dict:
        try:
            x = json.loads((self.d / name).read_text(encoding="utf-8"))
            return x if isinstance(x, dict) else {}
        except (OSError, ValueError):
            return {}

    def _schreiben(self, name: str, text: str) -> None:
        p = self.d / (name + ".neu")
        fd = os.open(p, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
        os.replace(p, self.d / name)

    def _banner_merken(self, lage: str) -> None:
        self.banner_lage = lage
        self._schreiben("banner.json", json.dumps({"sha": self.banner_ist, "lage": lage}))

    def _merken(self) -> None:
        self._schreiben("jar.json", json.dumps({"build": self.build, "sha": self.sha, "geprueft": self.geprueft, "gamertag": self.gamertag}))

    def _leeren(self) -> None:
        self.seit = 0.0
        self.netz, self._ping_weg, self.netz_grund = None, False, ""
        self.code = self.link = ""
        self.code_t = 0.0
        self.hinweis = ""
        self._zuletzt = time.time()
        self._login_weg = False
        self._sitzung_weg, self._sitzung_nein, self._sitzung_grund = 0, 0, ""  # Fehler am Stück, davon 401, Status
        self._trennungen: deque = deque(maxlen=TRENN_OFT)  # wann Xbox die Dauerverbindung zuletzt getrennt hat
        self._trenn_weg = self._trenn_takt = False  # Neuaufbau gescheitert (gemeldet), davon in diesem Takt
        self._banner_text = ""          # zuletzt gemeldetes Ergebnis: Das Programm setzt den Banner bei jedem Neuaufbau noch einmal
        self._xsts: dict = {}           # eigene frische Xbox-Anmeldung, nur im Speicher
        self._nein, self._nein_text = 0, ""  # abgelehnte Runden am Stück, gemeldeter Grund
        self._anfragen_t = time.time()  # erste eigene Abfrage nach einer Minute, dann war das Programm schon dran
        self._gesehen: set = set()      # Anfragen, die das Programm liegen gelassen hat
        self._gesperrt: dict = {}       # xuid -> bis wann nicht noch einmal versuchen

    def _notiz(self, art: str, text: str) -> None:
        text = ohne_geheimes(" ".join(text.split()))[:240]
        with self._schloss:
            if self.log and self.log[-1]["text"] == text:  # gleiche Meldung nur einmal, mit neuer Zeit
                self.log[-1]["t"] = int(time.time())
                return
            self.log.append({"t": int(time.time()), "art": art, "text": text})

    def ordner_sichern(self) -> None:
        self.d.mkdir(parents=True, exist_ok=True)
        os.chmod(self.d, 0o700)
        c = self.d / "cache"
        if c.is_dir():
            os.chmod(c, 0o700)
            for f in c.iterdir():
                if f.is_file():
                    os.chmod(f, 0o600)

    # ---------------- Laden: Java und Programm ----------------
    def _laden(self, c, url: str, ziel: Path, sha: str) -> None:
        h = hashlib.sha256()
        teil = ziel.with_name(ziel.name + ".teil")
        with c.stream("GET", url) as r:
            r.raise_for_status()
            with teil.open("wb") as f:
                for b in r.iter_bytes(1 << 17):
                    h.update(b)
                    f.write(b)
        if not sha or h.hexdigest() != sha.lower():
            teil.unlink(missing_ok=True)
            raise RuntimeError(f"Prüfsumme von {ziel.name} stimmt nicht, Datei verworfen")
        os.replace(teil, ziel)

    def java(self) -> Path:
        j = self.d / "java" / "bin" / "java"
        if j.exists():
            return j
        arch = {"x86_64": "x64", "amd64": "x64", "aarch64": "aarch64", "arm64": "aarch64"}.get(platform.machine().lower())
        if not arch:
            raise RuntimeError(f"Kein Java für diese CPU ({platform.machine()})")
        self._notiz("info", "Java wird geladen (einmalig, etwa 50 MB)")
        with self._http() as c:
            r = c.get(JAVA_API, params={"architecture": arch, "image_type": "jre", "os": "linux", "vendor": "eclipse"})
            r.raise_for_status()
            p = r.json()[0]["binary"]["package"]
            url = str(p["link"])
            if not url.startswith("https://github.com/adoptium/"):
                raise RuntimeError("Unerwartete Adresse für Java")
            tgz = self.d / "java.tgz"
            self._laden(c, url, tgz, str(p["checksum"]))
        neu = self.d / "java.neu"
        shutil.rmtree(neu, ignore_errors=True)
        with tarfile.open(tgz) as t:
            t.extractall(neu, filter="data")
        tgz.unlink()
        innen = next(x for x in neu.iterdir() if (x / "bin" / "java").exists())
        shutil.rmtree(self.d / "java", ignore_errors=True)
        os.replace(innen, self.d / "java")
        shutil.rmtree(neu, ignore_errors=True)
        return j

    def _neueste(self, c) -> tuple[str, str]:
        """(Build, sha256) der neuesten Version laut GitHub"""
        r = c.get(f"https://api.github.com/repos/{REPO}/releases/latest", headers={"Accept": "application/vnd.github+json"})
        r.raise_for_status()
        d = r.json()
        a = next(x for x in d["assets"] if x["name"] == JAR)
        tag, dig = str(d["tag_name"]), str(a.get("digest") or "")
        if not re.match(r"^[\w.-]{1,40}$", tag) or not re.match(r"^sha256:[0-9a-f]{64}$", dig):
            raise RuntimeError("Release ohne Prüfsumme")
        return tag, dig[7:]

    def programm(self) -> bool:
        """Lädt das Programm oder eine neue Version. True, wenn sich etwas geändert hat."""
        da = (self.d / JAR).exists()
        faellig = self._update or (self.e["updates"] and time.time() - self.geprueft > UPDATE_TAKT)
        if da and not faellig:
            return False
        hand, self._update = self._update, False
        with self._http() as c:
            try:
                build, sha = self._neueste(c)
            except Exception as exc:  # noqa: BLE001 - GitHub weg oder zu viele Abfragen: alter Stand bleibt
                if da:
                    self.geprueft = time.time() - UPDATE_TAKT + 3600
                    self._notiz("warn", f"Suche nach neuer Version ging nicht: {exc}")
                    return False
                build, sha = FEST
            self.geprueft = time.time()
            if da and sha == self.sha:
                if hand:
                    self._notiz("ok", f"Build {build} ist die neueste Version")
                self._merken()
                return False
            self._notiz("info", f"Build {build} wird geladen")
            self._laden(c, f"{RELEASES}/download/{build}/{JAR}", self.d / JAR, sha)
        self.build, self.sha = build, sha
        self._merken()
        return True

    # ---------------- Banner ----------------
    def banner(self, x) -> bool:
        """Banner von devsven.de {url, sha256}. Geholt wird er im eigenen Thread, True = es gibt einen neuen."""
        url, sha = str(x.get("url") or "") if isinstance(x, dict) else "", str(x.get("sha256") or "") if isinstance(x, dict) else ""
        if not re.match(r"^[0-9a-f]{64}$", sha) or not re.match(r"^" + re.escape(BANNER_URL) + r"[a-z0-9-]+\.jpg$", url):
            return False
        if sha == self._banner_soll.get("sha", self.banner_ist):
            return False
        self._banner_soll, self._banner_t = {"url": url, "sha": sha}, 0.0
        self._weck.set()
        return True

    def _banner_holen(self) -> bool:
        """True, wenn ein neuer Banner bereitliegt. Klappt es nicht, bleibt der alte und der Bot läuft weiter."""
        soll = self._banner_soll
        if not soll or soll["sha"] == self.banner_ist or time.time() < self._banner_t:
            return False
        self._banner_t = time.time() + BANNER_WIEDER
        try:
            with self._http() as c:
                r = c.get(soll["url"], timeout=30)
                r.raise_for_status()
                b = r.content
            if len(b) > BANNER_MAX or not b.startswith(b"\xff\xd8\xff") or hashlib.sha256(b).hexdigest() != soll["sha"]:
                raise RuntimeError("Datei ist nicht das erwartete Bild")
            neu = self.d / "screenshot.jpg.neu"
            neu.write_bytes(b)
            os.replace(neu, self.d / "screenshot.jpg")
        except Exception as exc:  # noqa: BLE001 - ohne Banner geht alles andere weiter
            self._notiz("warn", f"Banner ließ sich nicht holen: {exc}")
            return False
        self.banner_ist = soll["sha"]
        self._banner_merken("geladen")
        self._notiz("info", "Neuer Banner geladen")
        return True

    # ---------------- Prozess ----------------
    def _befehl(self) -> list:
        return [str(self.java()), "-Xmx256m", "-XX:+UseSerialGC", "-Dterminal.jline=false", "-Dterminal.ansi=false", "-jar", str(self.d / JAR)]

    def _los(self) -> None:
        umg = {k: v for k, v in os.environ.items() if k in ("PATH", "HOME", "LANG", "LC_ALL", "TZ", "TMPDIR")}
        alt = os.umask(0o077)
        try:
            p = subprocess.Popen(self._befehl(), cwd=self.d, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                 env=umg, text=True, encoding="utf-8", errors="replace", bufsize=1)
        finally:
            os.umask(alt)
        with self._schloss:
            self._leeren()
            self._proc = p
        threading.Thread(target=self._lesen, args=(p,), daemon=True, name="xbox-log").start()

    def _lesen(self, p) -> None:
        for z in p.stdout:
            try:
                if p is self._proc and not self._probelauf:
                    self.zeile(z)
            except Exception as exc:  # noqa: BLE001 - eine seltsame Zeile darf das Mitlesen nicht beenden
                melde(f"Zeile nicht verstanden ({type(exc).__name__})")

    def _aus(self, warten: float = 6.0) -> None:
        p = self._proc
        if p is None:
            return
        if p.poll() is None:
            try:
                p.stdin.write("exit\n")
                p.stdin.flush()
            except (OSError, ValueError):
                pass
            try:
                p.wait(warten)
            except subprocess.TimeoutExpired:
                p.kill()
                p.wait(5)
        self._proc = None

    def _einrichten(self) -> None:
        """config.yml vom Programm selbst anlegen lassen, dann nur vorhandene Werte ändern."""
        cfg = self.d / "config.yml"
        if not cfg.exists():
            self._probelauf = True
            self._los()
            bis = time.time() + 60
            while time.time() < bis and self._proc.poll() is None and not self._ende:
                if cfg.exists() and "config-version:" in cfg.read_text(encoding="utf-8"):
                    break
                time.sleep(0.3)
            self._aus(2.0)
            self._probelauf = False
            if not cfg.exists():
                raise RuntimeError("Das Programm hat keine config.yml angelegt")
            self._notiz("info", "config.yml angelegt")
        neu, fehlt = config_setzen(cfg.read_text(encoding="utf-8"), config_werte(self.e))
        ohne6 = "session.allow-ipv6" in fehlt  # config.yml ohne diese Zeile (anderer Aufbau nach einem Update): trotzdem starten
        if ohne6:
            fehlt.remove("session.allow-ipv6")
            if self.hinweis != OHNE_IPV6:
                self._notiz("fehler", OHNE_IPV6)
                melde(OHNE_IPV6)
        if ohne6 or self.hinweis == OHNE_IPV6:  # steht rot auf der Seite „Xbox-Bot“, bis es wieder passt
            self.hinweis = OHNE_IPV6 if ohne6 else ""
        if fehlt:
            raise RuntimeError("In der config.yml fehlt: " + ", ".join(fehlt))
        self._schreiben("config.yml", neu)

    def _logs_aufraeumen(self) -> None:
        for f in (self.d / "logs").glob("*.log.gz"):
            if time.time() - f.stat().st_mtime > LOG_TAGE * 86400:
                f.unlink(missing_ok=True)

    # ---------------- Meldungen des Programms ----------------
    def zeile(self, roh: str) -> None:
        z = ANSI.sub("", roh).strip()
        m = KOPF.match(z)
        if not m:
            if self._login_weg:
                grund = next((t for muster, t in ANMELDE_GRUND if re.search(muster, z)), "")
                if grund:
                    self._login_weg, self.fehler = False, grund
                    self._notiz("fehler", grund)
                return
            if self._sitzung_weg and not self._sitzung_grund and (x := re.search(r"SessionUpdateException: (?:.*got status (\d+))?", z)):
                self._sitzung_fehler(x[1] or "keine Antwort")
                return
            if self._ping_weg and not self.netz_grund and ("Exception" in z or "Caused by" in z):
                self.netz_grund = ohne_geheimes(z.split("Exception: ")[-1])[:160]
            return
        stufe, t = m[2].upper(), re.sub(r"^(\[[^\]]{1,40}\]\s*)+", "", m[3])
        self._zuletzt = time.time()
        self._login_weg = "Failed to get/refresh auth token" in t
        with self._schloss:
            if x := re.search(r"open the page (https://\S+) and enter the code (\S+) to auth", t):
                self.link = x[1] if re.match(r"^https://(www\.)?(microsoft\.com|login\.live\.com|login\.microsoftonline\.com)/", x[1]) else "https://www.microsoft.com/link"
                self.code, self.code_t, self.zustand = x[2][:20], time.time(), "anmelden"
                self._notiz("warn", "Anmeldung nötig, der Code steht oben auf der Seite")
                melde("Anmeldung nötig. Den Code zeigt devsven.de › System › Xbox-Bot.")
                return
            if x := re.search(r"Successfully authenticated as (.+) \(\d+\) with (\d+)/", t):
                self.gamertag, self.freunde = x[1][:40], int(x[2])
                self.code = self.link = ""
                self._runden = 0
                self._merken()
                self._notiz("ok", f"Angemeldet als {self.gamertag}")
                melde(f"Angemeldet als {self.gamertag}.")
            elif "Failed to ping server" in t:
                self._ping_weg, self.netz_grund = True, ""
            elif "Connection to websocket lost" in t:
                self._getrennt()
            elif "Session is dead" in t:
                self._trenn_takt = True
                if not self._trenn_weg:
                    self._trenn_weg = True
                    self._notiz("fehler", "Verbindung zu Xbox Live verloren, der Neuaufbau ging nicht. Der Bot versucht es weiter")
                return
            elif "WebSocket session reconnected" in t:
                self._verbunden()
            elif "Failed to update session" in t:
                self._sitzung_weg, self._sitzung_grund = self._sitzung_weg + 1, ""
            elif "Updated session!" in t or "Creation of Xbox LIVE session was successful" in t:
                netz = None if not self.e["abfragen"] else not self._ping_weg
                if netz != self.netz and netz is not None:
                    self._notiz("ok" if netz else "fehler", "Netzwerk erreichbar" if netz else f"Netzwerk nicht erreichbar: {self.netz_grund or 'keine Antwort'}")
                self.netz, self._ping_weg = netz, False
                if self._sitzung_weg >= 2:
                    self._notiz("ok", "Netzwerk wird Freunden wieder angezeigt")
                self._sitzung_weg = self._sitzung_nein = 0
                if self._trenn_takt:
                    self._trenn_takt = False
                else:
                    self._verbunden()
                if self.zustand != "angemeldet":
                    self.zustand, self.fehler, self.seit = "angemeldet", "", time.time()
            if re.search(r"Added .+ as a friend$", t):
                self.freunde = (self.freunde or 0) + 1
            elif re.search(r"Removed .+ as a friend$", t):
                self.freunde = max(0, (self.freunde or 1) - 1)
            if self.banner_ist and re.search(r"Successfully set showcase image|Showcase image is already set", t):
                self._banner_merken("ok")
            elif self.banner_ist and re.search(r"Unable to set showcase image|Failed to upload and set featured gallery image", t):
                self._banner_merken("fehler")
            for muster, art, text in TEXTE:
                if x := re.search(muster, t):
                    text = text.format(*x.groups())
                    if text == "Netzwerk wird Freunden angezeigt" and self.netz is False:
                        art, text = "warn", "Freunde sehen den Bot, beitreten geht erst, wenn das Netzwerk wieder läuft"
                    if text.startswith("Banner "):
                        if text == self._banner_text:
                            return
                        self._banner_text = text
                    self._notiz(art, text)
                    if "Freunde sehen das Netzwerk nicht" in text:
                        self.hinweis = text
                    elif art == "fehler" and self.zustand != "angemeldet":
                        self.fehler = text
                    return
            if stufe in ("WARN", "ERROR", "FATAL") and not STILLE.search(t):
                self._notiz("warn" if stufe == "WARN" else "fehler", t)

    def _getrennt(self) -> None:
        """Xbox trennt die Dauerverbindung etwa alle zwei Stunden, nach Sekunden steht sie wieder: nur melden, wenn es oft passiert."""
        if self._trenn_weg:  # Folge des gemeldeten Ausfalls
            return
        self._trennungen.append(time.time())
        if len(self._trennungen) == TRENN_OFT and self._trennungen[-1] - self._trennungen[0] < TRENN_ZEIT:
            self._trennungen.clear()
            self._notiz("warn", f"Verbindung zu Xbox Live bricht oft ab ({TRENN_OFT}-mal in {TRENN_ZEIT // 60} Minuten), wird jedes Mal neu aufgebaut")

    def _verbunden(self) -> None:
        if self._trenn_weg:
            self._trenn_weg = self._trenn_takt = False
            self._notiz("ok", "Verbindung zu Xbox Live steht wieder")

    # ---------------- Freundschaftsanfragen ----------------
    def _sitzung_fehler(self, grund: str) -> None:
        """Xbox hat den Eintrag für die Freundesliste abgelehnt. Einmal ist harmlos (der nächste Versuch kommt nach 30 s)."""
        self._sitzung_grund = grund
        self._sitzung_nein = self._sitzung_nein + 1 if grund == "401" else 0
        if self._sitzung_weg == 2:
            self._notiz("fehler", f"Freunde sehen das Netzwerk gerade nicht: Xbox nimmt den Eintrag nicht an ({grund})")
        if self._sitzung_nein >= 2:
            self._erneuern()

    def _erneuern(self) -> None:
        """Ganze Xbox-Anmeldung erneuern: Das Programm holt sie nur beim Start neu, also startet der Xbox-Bot (nur er) einmal neu."""
        if time.time() - self._erneuert_t < ERNEUERN_TAKT:
            return
        self._erneuert_t = time.time()
        self._frisch = self._neustart = True
        self._notiz("info", "Xbox lehnt die Anmeldung ab, sie wird erneuert")
        self._weck.set()

    def _cache_altern(self) -> None:
        """Merkt die Xbox-Anmeldung als abgelaufen vor. Die Anmeldung bei Microsoft bleibt, ein neuer Code ist nicht nötig."""
        j = self._json("cache/cache.json")
        for k in ("xboxLiveXstsToken", "xblUserToken", "xblTitleToken"):
            if isinstance(j.get(k), dict):
                j[k]["expireTimeMs"] = 0
        if j:
            self._schreiben("cache/cache.json", json.dumps(j))

    def _eigene_anmeldung(self, c, cache: dict) -> dict:
        """Frische Xbox-Anmeldung aus den Bausteinen des Programms (wie dessen XblXstsAuthorizeRequest). Leer, wenn Xbox ablehnt."""
        teile = [cache.get(k) for k in ("xblUserToken", "xblDeviceToken", "xblTitleToken")]
        if not all(isinstance(t, dict) and t.get("token") for t in teile):
            return {}
        r = c.post(XSTS, headers={"x-xbl-contract-version": "1"}, timeout=15, json={
            "Properties": {"SandboxId": "RETAIL", "UserTokens": [teile[0]["token"]], "DeviceToken": teile[1]["token"], "TitleToken": teile[2]["token"]},
            "RelyingParty": "http://xboxlive.com", "TokenType": "JWT"})
        if r.status_code != 200:
            return {}
        j = r.json()
        return {"token": j["Token"], "userHash": j["DisplayClaims"]["xui"][0]["uhs"]}

    def anfragen(self) -> None:
        """Nimmt Anfragen an, die das Programm liegen lässt, und meldet, wenn Xbox ablehnt (das Programm verschweigt das).

        Xbox erklärt Anmeldungen oft vor ihrem Ablauf für abgelaufen (401 token_expired). Das Programm merkt das nicht und
        nimmt sie weiter, deshalb holt sich diese Abfrage dann selbst eine frische."""
        cache = self._json("cache/cache.json")
        x = self._xsts or cache.get("xboxLiveXstsToken")
        if not isinstance(x, dict) or not x.get("token"):
            return
        with self._http() as c:
            def frage(art: str, url: str, version: str = ""):
                kopf = {"Authorization": f"XBL3.0 x={x.get('userHash')};{x['token']}", "Accept-Language": "en-GB"}
                anfrage = c.build_request(art, url, headers=kopf | ({"x-xbl-contract-version": version} if version else {}), timeout=15)
                unterschreiben(anfrage, cache.get("deviceKeyPair"))
                return c.send(anfrage)

            r = frage("GET", ANFRAGEN, "7")
            woher = ""
            if r.status_code == 401:
                frisch = self._eigene_anmeldung(c, cache)
                woher = ", auch mit frischer Anmeldung" if frisch else ", frische Anmeldung abgelehnt"
                if frisch:
                    self._xsts = x = frisch
                    r = frage("GET", ANFRAGEN, "7")
            if r.status_code == 429:
                self._anfragen_t = time.time() + self._spaeter(r)
                return
            if r.status_code != 200:
                self._nein += 1
                text = f"Freundschaftsanfragen lassen sich nicht abrufen: Xbox meldet {self._xbox_fehler(r)}{woher}"
                if text != self._nein_text and (r.status_code != 401 or self._nein >= 3):  # einzelne 401 kommen vor
                    self._nein_text = text
                    self._notiz("warn", text)
                if r.status_code == 401 and self._nein >= 3:
                    self._anfragen_t = time.time() + 4 * ANFRAGEN_TAKT  # seltener fragen, solange Xbox ablehnt
                    self._erneuern()
                return
            if self._nein_text:
                self._notiz("ok", "Freundschaftsanfragen lassen sich wieder abrufen")
            self._nein, self._nein_text = 0, ""
            j = r.json()
            leute = {str(p.get("xuid")): str(p.get("gamertag") or "Unbekannt")[:40] for p in j.get("people") or [] if isinstance(p, dict)}
            summe = j.get("friendRequestSummary")
            zahl = max([v for v in summe.values() if type(v) is int], default=0) if isinstance(summe, dict) else 0
            if zahl and not leute:
                self._notiz("warn", f"Xbox hält {zahl} Freundschaftsanfrage(n) zurück, bitte mit dem Bot-Konto auf play.xbox.com annehmen")
            # xuid >> 52 == 1 sind Gastkonten (geteilter Bildschirm)
            leute = {k: v for k, v in leute.items() if k.isascii() and k.isdigit() and int(k) >> 52 != 1}
            offen = {k: v for k, v in leute.items() if k in self._gesehen and self._gesperrt.get(k, 0) < time.time()}
            self._gesehen = set(leute)
            for xuid, name in offen.items():
                r = frage("PUT", FREUND.format(xuid))
                if r.status_code == 429:
                    self._anfragen_t = time.time() + self._spaeter(r)
                    return
                if r.status_code == 200 and r.json().get("isFriend"):
                    self.freunde = (self.freunde or 0) + 1
                    self._notiz("ok", f"{name} als Freund angenommen")
                    continue
                if r.status_code == 401:  # nächste Runde mit frischer Anmeldung noch einmal
                    self._xsts = {}
                    continue
                self._gesperrt[xuid] = time.time() + 3600
                self._notiz("warn", f"{name} ließ sich nicht annehmen: Xbox meldet {self._xbox_fehler(r)}")

    @staticmethod
    def _spaeter(r) -> int:
        w = r.headers.get("Retry-After", "")
        return min(3600, int(w)) if w.isascii() and w.isdigit() else 300

    @staticmethod
    def _xbox_fehler(r) -> str:
        try:
            j = r.json()
            zusatz = f"{j.get('code') or ''} {j.get('description') or ''}".strip()
        except (ValueError, AttributeError):
            zusatz = ""
        if not zusatz:  # ohne Text steht der Grund im Kopf, z. B. error='token_required'
            zusatz = ", ".join(dict.fromkeys(re.findall(r"error=['\"]?([\w-]{1,40})", r.headers.get("WWW-Authenticate", ""))))
        return f"{r.status_code}" + (f" ({zusatz[:140]})" if zusatz else "")

    # ---------------- Wächter ----------------
    def _warten(self, s: float) -> bool:
        """True, wenn etwas zu tun ist (Befehl, neue Einstellungen, Ende)"""
        r = self._weck.wait(s)
        self._weck.clear()
        return r

    def _runde(self) -> bool:
        """Ein Leben des Programms. True = lief ordentlich, False = Absturz (Pause wächst)."""
        self.zustand, self.fehler = "startet", ""
        self.ordner_sichern()
        self._neustart = False
        if self._abmelden:
            self._abmelden = False
            shutil.rmtree(self.d / "cache", ignore_errors=True)
            self.gamertag, self.freunde = "", None
            self._merken()
            self._notiz("info", "Anmeldung gelöscht")
        if self._frisch:
            self._frisch = False
            self._cache_altern()
        self.java()
        self.programm()
        self._logs_aufraeumen()
        self._einrichten()
        self._banner_holen()
        if self._ende or not self.soll:
            return True
        t0 = time.time()
        self._probelauf = False
        self._los()
        self._notiz("info", f"Bot gestartet (Build {self.build or '?'})")
        while True:
            self._warten(TAKT)
            if self._ende or not self.soll or self._neustart:
                return True
            if self._proc.poll() is not None:
                self.fehler = self.fehler or f"Das Programm hat sich beendet (Code {self._proc.returncode})"
                self._notiz("fehler", self.fehler)
                return time.time() - t0 > 600
            jetzt = time.time()
            if self.zustand == "angemeldet" and self._banner_holen():
                return True  # Neustart nur des Xbox-Bots, das Programm setzt den Banner beim Start
            if self.zustand == "anmelden":
                if jetzt - self.code_t > CODE_GILT:
                    self.code = self.link = ""
                    self._runden += 1
                    if self._runden >= CODE_RUNDEN:
                        self.soll, self.zustand, self.fehler = False, "warten", "Kein Code wurde eingegeben. Mit „Neuer Code“ geht es weiter."
                    return True
            elif jetzt - self._zuletzt > STILL_MAX or (self.zustand == "startet" and jetzt - t0 > STILL_MAX):
                self.fehler = self.fehler or "Der Bot meldet sich nicht mehr"
                self._notiz("fehler", self.fehler + ", Neustart")
                return False
            if self.zustand == "angemeldet" and self.e["annehmen"] and jetzt - self._anfragen_t > ANFRAGEN_TAKT:
                self._anfragen_t = jetzt
                try:
                    self.anfragen()
                except Exception as exc:  # noqa: BLE001 - Xbox nicht erreichbar: der Bot läuft weiter
                    self._notiz("warn", f"Freundschaftsanfragen lassen sich nicht abrufen ({type(exc).__name__})")
            if self.e["updates"] and jetzt - self.geprueft > UPDATE_TAKT or self._update:
                try:
                    if self.programm():
                        self._notiz("info", "Neue Version, Neustart")
                        return True
                except Exception as exc:  # noqa: BLE001 - die laufende Version läuft weiter
                    self.geprueft = jetzt - UPDATE_TAKT + 3600
                    self._notiz("warn", f"Update ging nicht: {exc}")

    def _lauf(self) -> None:
        n = 0
        while not self._ende:
            if not self.soll:
                if self.zustand != "warten":
                    self.zustand = "aus"
                self._warten(30)
                continue
            try:
                gut = self._runde()
            except Exception as exc:  # noqa: BLE001 - nie die Discord-Bots stören
                self.fehler, gut = ohne_geheimes(str(exc) or type(exc).__name__)[:240], False
                self._notiz("fehler", self.fehler)
                melde(self.fehler)
            finally:
                self._aus(2.0 if self._ende else 6.0)
                with self._schloss:
                    self._leeren()
            n = 0 if gut else n + 1
            if n and not self._ende:
                self.zustand = "pause"
                self._warten(PAUSEN[min(n, len(PAUSEN)) - 1])

    # ---------------- Bedienen ----------------
    def starten(self) -> None:
        self.ordner_sichern()
        self._thread = threading.Thread(target=self._lauf, daemon=True, name="xbox-bot")
        self._thread.start()

    def einstellen(self, x) -> bool:
        """Einstellungen von devsven.de. True, wenn sich etwas geändert hat (der Bot startet dann neu)."""
        e = einstellungen_sauber(x)
        if self.bekannt and e == self.e:
            return False
        erstes, alt, self.e = not self.bekannt, self.e, e
        self.bekannt = True
        self._schreiben("einstellungen.json", json.dumps(e))
        if erstes:
            self.soll = e["autostart"]
            self._weck.set()
        elif config_werte(alt) != config_werte(e):
            self._neustart = True
            self._notiz("info", "Neue Einstellungen übernommen")
            self._weck.set()
        return True

    def befehl(self, aktion: str) -> bool:
        if aktion == "stop":
            self.soll = False
            self._notiz("info", "Bot angehalten")
        elif aktion in ("start", "neustart", "neu_anmelden"):
            self._abmelden = self._abmelden or aktion == "neu_anmelden"
            self._runden, self._neustart, self.soll = 0, True, True
            if self.zustand == "warten":
                self.zustand = "startet"
        elif aktion == "update":
            self._update = True
        else:
            return False
        self._weck.set()
        return True

    def beenden(self) -> None:
        """Botserver geht aus: Programm mitnehmen, ohne lange aufzuhalten."""
        self._ende = True
        self._weck.set()

    def toeten(self, warten: float = 2.5) -> None:
        self.beenden()
        if self._thread is not None:
            self._thread.join(warten)
        p = self._proc
        if p is not None and p.poll() is None:
            p.kill()

    def stand(self) -> dict:
        """Für devsven.de und die Konsole: nie Anmeldedaten, der Code nur solange er gebraucht wird."""
        with self._schloss:
            return {"zustand": self.zustand, "soll": self.soll, "fehler": self.fehler, "hinweis": self.hinweis, "gamertag": self.gamertag,
                    "freunde": self.freunde, "netz": self.netz, "netz_grund": "" if self.netz is not False else self.netz_grund, "seit": int(self.seit),
                    "banner": self.banner_ist, "banner_lage": self.banner_lage, "build": self.build, "code": self.code, "link": self.link, "code_bis": int(self.code_t + CODE_GILT) if self.code else 0,
                    "log": list(self.log)[-40:]}


def text(s: dict) -> str:
    """Eine Zeile für die AMP-Konsole"""
    z = s["zustand"]
    if z == "angemeldet":
        return f"angemeldet als {s['gamertag']}" + {True: ", Netzwerk erreichbar", False: ", Netzwerk nicht erreichbar"}.get(s["netz"], "")
    return {"aus": "aus", "startet": "startet", "anmelden": "wartet auf Anmeldung (Code auf devsven.de › System › Xbox-Bot)",
            "warten": "wartet auf neuen Code (devsven.de › System › Xbox-Bot)"}.get(z, z) + (f": {s['fehler']}" if s["fehler"] and z == "pause" else "")
