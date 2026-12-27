"""Xbox-Freund-Bot (devsven.de › System › Xbox-Bot): Laden nur mit richtiger Prüfsumme, config.yml, Anmelde-Code, Wächter, Abgleich,
keine Anmeldedaten nach außen. Statt Java läuft ein kleines Ersatzprogramm. Kein Netz nötig. Aufruf: python tests/xbox_bot_test.py
"""
import asyncio
import base64
import hashlib
import io
import json
import os
import shutil
import stat
import struct
import sys
import tarfile
import tempfile
import time
from pathlib import Path

import httpx
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import encode_dss_signature

ROOT = Path(__file__).resolve().parent.parent
tmp = Path(tempfile.mkdtemp(prefix="hud-xb-"))
shutil.copy2(ROOT / "server" / "botserver.py", tmp / "hud_server.py")
for k in [k for k in os.environ if k.startswith(("JARVIS_", "OPENJARVIS_"))]:
    os.environ.pop(k)
os.environ["JARVIS_DISCORD_OFF"] = "1"
os.chdir(tmp)
sys.path[:0] = [str(tmp), str(ROOT / "server"), str(ROOT / "tests")]
import hud_server as h  # noqa: E402
import _jarvis_attrappe  # noqa: E402
import xbox_bot as xb  # noqa: E402
_jarvis_attrappe.einbauen(h)
fehler = []
SCHLUESSEL = ec.generate_private_key(ec.SECP256R1())
GERAET = base64.b64encode(SCHLUESSEL.private_bytes(serialization.Encoding.DER, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())).decode()
TOKEN = "eyJhbGciOiJSUzI1NiJ9.geheimesToken0123456789abcdefghijklmnop"


def check(ok, msg):
    print(("OK   " if ok else "FEHL ") + str(msg)[:300])
    if not ok:
        fehler.append(str(msg)[:300])


def bis(f, s=15.0):
    ende = time.time() + s
    while time.time() < ende:
        if f():
            return True
        time.sleep(0.05)
    return False


CONFIG = """# Kommentar mit remote-address: bleibt
session:
  # Adresse
  remote-address: auto

  remote-port: auto
  query-server: true
  allow-ipv6: false
  session-info:
    host-name: Test
friend-sync:
  auto-friend: true
  initial-invite: true
  expiry:
    enabled: true
    days: 15
notifications:
  enabled: false
  text: |-
    enabled: true

    debug-mode: true
debug-mode: false
config-version: 9
"""
# Ersatz für Java + Programm: legt die config.yml an, fragt ohne cache nach Anmeldung, „exit“ beendet
ERSATZ = f"""#!{sys.executable}
import os, sys, threading, time
from pathlib import Path
if not Path("config.yml").exists():
    Path("config.yml").write_text({CONFIG!r})
def z(s, stufe="INFO"): print(f"[12:00:00 {{stufe}}] \\x1b[36m{{s}}\\x1b[m", flush=True)
Path("laeufe").open("a").write("x")
if Path("kein_profil").exists():
    z("[Primary Session] [Auth] Failed to get/refresh auth token", "ERROR")
    print("net.raphimc.minecraftauth.xbl.exception.XblRequestException: status 401, XO_E_ACCOUNT_CREATION_REQUIRED: Your account doesn't have an Xbox profile.", flush=True)
    sys.exit(1)
z("Starting MCXboxBroadcast Standalone build 167 (git) for Bedrock 1.26.70 (2259)")
def ende():
    for l in sys.stdin:
        if l.strip() == "exit": os._exit(0)
threading.Thread(target=ende, daemon=True).start()
if Path("absturz").exists(): sys.exit(3)
c = Path("cache/cache.json")
if not c.exists():
    z("[Primary Session] [Auth] To sign in, use a web browser to open the page https://www.microsoft.com/link and enter the code ABCD1234 to authenticate.")
    while not Path("angemeldet").exists(): time.sleep(0.05)
    c.parent.mkdir(exist_ok=True); c.write_text('{{"xboxLiveXstsToken": {{"expireTimeMs": 99999999999999, "token": "{TOKEN}", "userHash": "77"}}, "deviceKeyPair": {{"algorithm": "EC", "privateKey": "{GERAET}"}}, "xblUserToken": {{"token": "eyU", "expireTimeMs": 9}}, "xblDeviceToken": {{"token": "eyD", "expireTimeMs": 9}}, "xblTitleToken": {{"token": "eyT", "expireTimeMs": 9}}}}')
z("[Primary Session] Successfully authenticated as Test Bot (2535400000000000) with 3/1000 friends")
if Path("weg").exists(): z("[Primary Session] Failed to ping server", "ERROR")
z("[Primary Session] Creation of Xbox LIVE session was successful!")
if Path("screenshot.jpg").exists():
    if Path("bild_zu").exists(): z("[Primary Session] Unable to set showcase image, you are likely being rate limited", "ERROR")
    else: z("[Primary Session] Setting showcase image"); z("[Primary Session] Successfully set showcase image")
z("[Primary Session] Failed to get auth header {TOKEN}", "ERROR")
z("[Primary Session] Added Beispiel Freund (2535411111111111) as a friend")
while True:
    if Path("weg").exists():
        z("[Primary Session] Failed to ping server", "ERROR")
        print("java.util.concurrent.ExecutionException: java.net.ConnectException: amp.devsven.de/1.2.3.4:19132 could not be reached", flush=True)
    if Path("sitzung_nein").exists():
        z("[Primary Session] Failed to update session", "ERROR")
        print("com.rtm516.mcxboxbroadcast.core.exceptions.SessionUpdateException: Unable to update session information, got status 401 trying to update: ", flush=True)
        time.sleep(0.2)
        continue
    z("[Primary Session] Updated session!")
    time.sleep(0.2)
"""


def java_tgz() -> bytes:
    b = io.BytesIO()
    with tarfile.open(fileobj=b, mode="w:gz") as t:
        i = tarfile.TarInfo("jdk-21-jre/bin/java")
        i.size, i.mode = len(ERSATZ.encode()), 0o755
        t.addfile(i, io.BytesIO(ERSATZ.encode()))
    return b.getvalue()


JAVA, PROG = java_tgz(), b"programm 167"
netz = {"java_sha": "0" * 64, "digest": "sha256:" + hashlib.sha256(PROG).hexdigest(), "tag": "167", "prog": PROG, "geholt": [], "bild": b"<html>",
        "xbox": {"status": 200, "offen": {}, "nein": set(), "put": [], "kopf": ""}}


def unterschrift_stimmt(r: httpx.Request) -> bool:
    """Prüft die Unterschrift so, wie Xbox es tut (Aufbau aus MinecraftAuth SignedXblPostRequest)"""
    b = base64.b64decode(r.headers.get("Signature", ""))
    if len(b) != 76 or b[:4] != b"\0\0\0\1" or abs(struct.unpack(">q", b[4:12])[0] / 1e7 - 11644473600 - time.time()) > 5:
        return False
    daten = b[:4] + b"\0" + b[4:12] + b"\0" + b"\0".join([r.method.encode(), r.url.raw_path, r.headers["Authorization"].encode(), b"", b""])
    try:
        SCHLUESSEL.public_key().verify(encode_dss_signature(int.from_bytes(b[12:44], "big"), int.from_bytes(b[44:], "big")), daten, ec.ECDSA(hashes.SHA256()))
    except InvalidSignature:
        return False
    return True


def antwort(r: httpx.Request) -> httpx.Response:
    u = str(r.url)
    netz["geholt"].append(u)
    if "xboxlive.com" in u:
        x = netz["xbox"]
        if u == xb.XSTS:
            x["frisch"] = x.get("frisch", 0) + 1
            p = json.loads(r.content)["Properties"]
            if x.get("xsts") == 401 or p != {"SandboxId": "RETAIL", "UserTokens": ["eyU"], "DeviceToken": "eyD", "TitleToken": "eyT"}:
                return httpx.Response(401, json={"XErr": 0})
            return httpx.Response(200, json={"Token": "eyNEU", "DisplayClaims": {"xui": [{"uhs": "88"}]}})
        x["kopf"] = r.headers.get("Authorization")
        if x.get("abgelaufen") and TOKEN in x["kopf"]:
            return httpx.Response(401, headers={"WWW-Authenticate": "Token realm='xboxlive.com', error='token_expired', Token realm='x', error='token_required'"})
        if not unterschrift_stimmt(r) or x["status"] == 401 and "friendrequests" in u:
            return httpx.Response(401, headers={"WWW-Authenticate": "Token realm='xboxlive.com', error='signature_required', Token realm='x', error='signature_required'"})
        if r.method == "GET":
            if x["status"] not in (200, 401):
                return httpx.Response(x["status"], json={"code": 1049, "description": f"Not allowed {TOKEN}"})
            return httpx.Response(200, json={"people": [{"xuid": k, "gamertag": v} for k, v in x["offen"].items()],
                                             "friendRequestSummary": {"friendRequestsReceivedCount": x.get("zurueck", 0)}})
        xuid = u.split("xuid(")[1].rstrip(")")
        x["put"].append(xuid)
        if xuid in x["nein"]:
            return httpx.Response(400, json={"code": 1011, "description": "The requested friend operation was forbidden."})
        x["offen"].pop(xuid, None)
        return httpx.Response(200, json={"isFriend": True})
    if u.startswith(xb.BANNER_URL):
        return httpx.Response(200, content=netz["bild"])
    if u.startswith(xb.JAVA_API):
        return httpx.Response(200, json=[{"binary": {"package": {"link": "https://github.com/adoptium/x/jre.tar.gz", "checksum": netz["java_sha"]}}}])
    if "adoptium" in u:
        return httpx.Response(200, content=JAVA)
    if u == "https://api.github.com/repos/MCXboxBroadcast/Broadcaster/releases/latest":
        return httpx.Response(200, json={"tag_name": netz["tag"], "assets": [{"name": xb.JAR, "digest": netz["digest"]}]})
    if u == f"https://github.com/MCXboxBroadcast/Broadcaster/releases/download/{netz['tag']}/{xb.JAR}":
        return httpx.Response(200, content=netz["prog"])
    return httpx.Response(404)


def http():
    return httpx.Client(transport=httpx.MockTransport(antwort))


def main():
    # ---------- Einstellungen + config.yml ----------
    e = xb.einstellungen_sauber({"adresse": "x\ndebug-mode: true", "port": "99999", "inaktive": 1, "fremd": 1})
    check(e["adresse"] == "amp.devsven.de" and e["port"] == 19132 and e["inaktive"] is True and "fremd" not in e, f"Ungültiges fällt auf die Vorgabe: {e}")
    neu, fehlt = xb.config_setzen(CONFIG, xb.config_werte(xb.einstellungen_sauber({})))
    check(not fehlt and "remote-address: amp.devsven.de" in neu and "remote-port: 19132" in neu and "    enabled: false\n    days: 15" in neu, "Ziel und „Inaktive entfernen“ stehen in der config.yml")
    check("  allow-ipv6: true" in neu, "Beitritt auch über IPv6")
    check(neu.count("# Kommentar mit remote-address: bleibt") == 1 and "    enabled: true\n\n    debug-mode: true" in neu, "Kommentare und mehrzeilige Texte bleiben")
    check(xb.config_setzen("session:\n  a: 1", {("session", "remote-address"): "x"})[1] == ["session.remote-address"], "Fehlende Schlüssel werden gemeldet, nicht geraten")

    # ---------- Fehlt die IPv6-Zeile, startet der Bot trotzdem und die Seite zeigt es ----------
    d6 = tmp / "ohne6"
    d6.mkdir(parents=True)
    b6 = xb.XboxBot(d6, http)
    b6.e = xb.einstellungen_sauber({})
    (d6 / "config.yml").write_text(CONFIG.replace("  allow-ipv6: false\n", ""), encoding="utf-8")
    b6._einrichten()
    check(b6.stand()["hinweis"] == xb.OHNE_IPV6 and b6.log[-1]["art"] == "fehler", "Fehlende IPv6-Einstellung wird gemeldet")
    (d6 / "config.yml").write_text(CONFIG, encoding="utf-8")
    b6._einrichten()
    check(b6.stand()["hinweis"] == "", "Meldung verschwindet, wenn die Einstellung wieder da ist")

    # ---------- Laden nur mit richtiger Prüfsumme ----------
    d = tmp / "data" / "xboxbot"
    xb.PAUSEN, xb.TAKT = (0.2,), 0.2
    b = xb.XboxBot(d, http)
    b.starten()
    time.sleep(0.5)
    check(not netz["geholt"] and b.stand()["zustand"] == "aus", "Ohne Einstellungen von devsven.de passiert nichts")
    b.einstellen({"adresse": "amp.devsven.de", "port": 19132})
    check(bis(lambda: "Prüfsumme" in b.stand()["fehler"]) and not (d / "java").exists(), f"Falsche Prüfsumme bei Java: verworfen ({b.stand()['fehler']})")
    netz["java_sha"] = hashlib.sha256(JAVA).hexdigest()
    netz["prog"] = b"verfaelscht"
    check(bis(lambda: "MCXboxBroadcastStandalone.jar stimmt nicht" in b.stand()["fehler"]) and not (d / xb.JAR).exists(), "Falsche Prüfsumme beim Programm: verworfen")
    netz["prog"] = PROG

    # ---------- Anmelden ----------
    check(bis(lambda: b.stand()["code"] == "ABCD1234"), f"Code kommt an: {b.stand()['zustand']}")
    s = b.stand()
    check(s["zustand"] == "anmelden" and s["link"] == "https://www.microsoft.com/link" and s["code_bis"] > time.time() + 800, "Link und Ablaufzeit dabei")
    check("ABCD1234" not in json.dumps(s["log"]) and "ABCD1234" not in xb.text(s), "Code steht nicht im Protokoll und nicht in der Konsole")
    check("remote-address: amp.devsven.de" in (d / "config.yml").read_text(), "config.yml vom Programm angelegt, Ziel eingetragen")
    (d / "angemeldet").touch()
    check(bis(lambda: b.stand()["zustand"] == "angemeldet" and b.stand()["freunde"] == 4), f"Angemeldet: {xb.text(b.stand())}")
    s = b.stand()
    check(s["gamertag"] == "Test Bot" and not s["code"] and s["netz"] is True and s["build"] == "167", "Gamertag, Netzwerk, Version stimmen, Code ist weg")
    check("eyJ" not in json.dumps(s) and "geheimesToken" not in json.dumps(s), "Kein Token im Stand für devsven.de")
    check(any("Beispiel Freund als Freund angenommen" in x["text"] for x in s["log"]), "Protokoll auf Deutsch")
    check(all(stat.S_IMODE(os.stat(d / p).st_mode) == m for p, m in ((".", 0o700), ("cache/cache.json", 0o600), ("config.yml", 0o600), ("einstellungen.json", 0o600))), "Ordner und Anmeldung nur für den Botserver lesbar")

    # ---------- Freundschaftsanfragen, die das Programm liegen lässt ----------
    x, xb.ANFRAGEN_TAKT = netz["xbox"], 0.3
    hat = lambda t: any(t in y["text"] for y in b.stand()["log"])  # noqa: E731
    x["nein"].add("2535400000000003")
    x["offen"].update({"2535400000000002": "Kirakodo", "2535400000000003": "Gesperrt", str((1 << 52) + 5): "Gast", "../x": "Böse"})
    check(bis(lambda: hat("Kirakodo als Freund angenommen")) and b.stand()["freunde"] == 5, "Liegen gelassene Anfrage wird angenommen")
    check(x["kopf"] == f"XBL3.0 x=77;{TOKEN}", "Mit der Anmeldung des Bots")
    check(bis(lambda: hat("Gesperrt ließ sich nicht annehmen: Xbox meldet 400 (1011")), "Ablehnung durch Xbox steht im Protokoll")
    time.sleep(1.5)
    check(sorted(x["put"]) == ["2535400000000002", "2535400000000003"], f"Jede Anfrage nur einmal, keine Gastkonten, nichts Fremdes: {x['put']}")
    x["status"] = 403
    check(bis(lambda: hat("nicht abrufen: Xbox meldet 403 (1049")) and "eyJ" not in json.dumps(b.stand()), "Fehler beim Abrufen wird gemeldet, ohne Anmeldedaten")
    x["status"], alt = 200, b._proc.pid
    check(b.stand()["zustand"] == "angemeldet" and b._proc.pid == alt, "Bot läuft dabei weiter")
    x["offen"].clear()
    x["zurueck"] = 1
    check(bis(lambda: hat("Xbox hält 1 Freundschaftsanfrage(n) zurück")), "Zurückgehaltene Anfragen werden gemeldet")
    x["zurueck"] = 0

    # ---------- Xbox erklärt die Anmeldung vor ihrem Ablauf für abgelaufen ----------
    alt, x["abgelaufen"] = b._proc.pid, True
    x["offen"]["2535400000000004"] = "Neuling"
    check(bis(lambda: hat("Neuling als Freund angenommen")) and x["kopf"] == "XBL3.0 x=88;eyNEU", "Abgelaufene Anmeldung: holt sich eine frische und nimmt an")
    check(x["frisch"] == 1 and b._proc.pid == alt and not hat("401"), "Dafür kein Neustart, nur eine neue Anmeldung und keine Fehlermeldung")
    x["xsts"], b._xsts = 401, {}
    check(bis(lambda: b._proc is not None and b._proc.pid != alt and b.stand()["zustand"] == "angemeldet") and hat("401 (token_expired, token_required), frische Anmeldung abgelehnt"), "Geht auch das nicht: Meldung und Xbox-Bot startet mit erneuerter Anmeldung")
    j = json.loads((d / "cache/cache.json").read_text())
    check([j[k]["expireTimeMs"] for k in ("xboxLiveXstsToken", "xblUserToken", "xblTitleToken", "xblDeviceToken")] == [0, 0, 0, 9] and "deviceKeyPair" in j and stat.S_IMODE(os.stat(d / "cache/cache.json").st_mode) == 0o600, "Nur die Xbox-Teile werden erneuert, die Anmeldung bei Microsoft bleibt")
    alt, x["xsts"], x["abgelaufen"] = b._proc.pid, 200, False
    (d / "sitzung_nein").touch()
    check(bis(lambda: hat("Xbox nimmt den Eintrag nicht an (401)")), "Abgelehnter Eintrag in der Freundesliste wird auf Deutsch gemeldet")
    time.sleep(1)
    check(b._proc.pid == alt and not hat("Failed to update"), "Höchstens ein solcher Neustart je Stunde")
    b._erneuert_t = 0
    (b.d / "sitzung_nein").unlink()
    check(bis(lambda: hat("Freunden wieder angezeigt")), "Danach wieder gut")
    (d / "sitzung_nein").touch()
    check(bis(lambda: b._proc is not None and b._proc.pid != alt), "Eintrag dauerhaft abgelehnt: Anmeldung wird erneuert")
    (d / "sitzung_nein").unlink()
    check(bis(lambda: b.stand()["zustand"] == "angemeldet"), "Danach wieder angemeldet")

    # ---------- Netzwerk weg, Absturz, Einstellungen, Stop ----------
    (d / "weg").touch()
    check(bis(lambda: b.stand()["netz"] is False and "could not be reached" in b.stand()["netz_grund"]), f"Netzwerk weg wird gemeldet: {b.stand()['netz_grund']}")
    b.befehl("neustart")
    check(bis(lambda: hat("beitreten geht erst, wenn das Netzwerk wieder läuft")), "Start bei ausgeschaltetem Netzwerk: kein widersprüchliches „Netzwerk wird angezeigt“")
    (d / "weg").unlink()
    check(bis(lambda: b.stand()["netz"] is True), "Netzwerk wieder da")
    alt = b._proc.pid
    b._proc.kill()
    check(bis(lambda: b._proc is not None and b._proc.pid != alt and b.stand()["zustand"] == "angemeldet"), "Nach Absturz von selbst wieder da, ohne neue Anmeldung")
    alt = b._proc.pid
    check(not b.einstellen({"adresse": "amp.devsven.de", "port": 19132}) and b._proc.pid == alt, "Gleiche Einstellungen: kein Neustart")
    b.einstellen({"adresse": "amp.devsven.de", "port": 19133, "annehmen": False})
    check(bis(lambda: b._proc is not None and b._proc.pid != alt and b.stand()["zustand"] == "angemeldet") and "remote-port: 19133" in (d / "config.yml").read_text() and "auto-friend: false" in (d / "config.yml").read_text(), "Neue Einstellungen: übernommen und neu gestartet")
    n = len(netz["geholt"])
    time.sleep(1)
    check(not any("xboxlive" in u for u in netz["geholt"][n:]), "Annehmen ausgeschaltet: keine Abfrage")
    (d / "kein_profil").touch()
    b.befehl("neustart")
    check(bis(lambda: "noch kein Xbox-Profil" in b.stand()["fehler"]), f"Grund der abgelehnten Anmeldung steht da: {b.stand()['fehler']}")
    (d / "kein_profil").unlink()
    check(bis(lambda: b.stand()["zustand"] == "angemeldet"), "Danach wieder angemeldet")

    # ---------- Banner ----------
    bild = b"\xff\xd8\xff" + b"bild" * 50
    soll = {"url": xb.BANNER_URL + "switch-banner-1.jpg", "sha256": hashlib.sha256(bild).hexdigest()}
    check(not b.banner({**soll, "url": "https://boese.example/a.jpg"}) and not b.banner({**soll, "url": xb.BANNER_URL + "../../x.jpg"}) and not b.banner(None), "Banner nur aus dem Ordner auf devsven.de")
    alt, xb.BANNER_WIEDER = b._proc.pid, 0.5
    check(b.banner(soll) and not b.banner(soll), "Neuer Banner wird einmal vorgemerkt")
    check(bis(lambda: hat("Banner ließ sich nicht holen")) and not (d / "screenshot.jpg").exists() and b._proc.pid == alt, "Falsche Datei: verworfen, Bot läuft weiter")
    netz["bild"] = bild
    check(bis(lambda: b._proc is not None and b._proc.pid != alt and b.stand()["banner_lage"] == "ok") and (d / "screenshot.jpg").read_bytes() == bild, "Banner geholt, Xbox-Bot neu gestartet, Banner gesetzt")
    check(b.stand()["banner"] == soll["sha256"] and hat("Banner auf der Profilseite gesetzt"), "Stand für die Seite „Switch“ stimmt")
    bis(lambda: b.stand()["zustand"] == "angemeldet")
    alt = b._proc.pid
    time.sleep(1)
    check(not b.banner(soll) and b._proc.pid == alt, "Gleicher Banner: kein Neustart")
    (d / "bild_zu").touch()
    b.befehl("neustart")
    check(bis(lambda: b.stand()["banner_lage"] == "fehler"), "Xbox lehnt das Bild ab: steht im Stand")
    (d / "bild_zu").unlink()

    b.befehl("stop")
    check(bis(lambda: b.stand()["zustand"] == "aus" and b._proc is None), "Stop")
    check(not b.befehl("dumpsession") and not b.befehl(""), "Unbekannte Befehle abgelehnt")

    # ---------- Neue Version ----------
    netz.update(tag="168", prog=b"programm 168", digest="sha256:" + hashlib.sha256(b"programm 168").hexdigest())
    b.befehl("start")
    check(bis(lambda: b.stand()["zustand"] == "angemeldet"), "Start")
    b.befehl("update")
    check(bis(lambda: b.stand()["build"] == "168" and b.stand()["zustand"] == "angemeldet") and (d / xb.JAR).read_bytes() == b"programm 168", "Update geholt und neu gestartet")

    # ---------- Neu anmelden, abgelaufene Codes ----------
    (d / "angemeldet").unlink()
    b.befehl("neu_anmelden")
    check(bis(lambda: b.stand()["code"] == "ABCD1234") and not (d / "cache").exists(), "Neu anmelden löscht die alte Anmeldung")
    xb.CODE_GILT = 0.1
    b._weck.set()
    check(bis(lambda: b.stand()["zustand"] == "warten", 30) and not b.soll, "Nach mehreren abgelaufenen Codes ist Ruhe bis zum Knopfdruck")
    xb.CODE_GILT = 900
    b.befehl("start")
    check(bis(lambda: b.stand()["zustand"] == "anmelden"), "Neuer Code auf Knopfdruck")

    # ---------- Abgleich mit devsven.de ----------
    h._xb.update(b=b, m=xb)
    check(h._dca_sync_raus()["xbox"]["code"] == "ABCD1234", "Zustand geht beim Abgleich mit")
    gerufen = []
    b.befehl = gerufen.append
    vorgemerkt = []
    b.banner = vorgemerkt.append
    j = {"xbox": {"banner": soll, "einstellungen": b.e, "befehle": [{"id": "k1", "aktion": "stop"}]}}
    for _ in range(2):
        asyncio.run(h._dca_sync_rein(j, {}))
    asyncio.run(h._dca_sync_rein({"xbox": None}, {}))
    check(vorgemerkt == [soll, soll], "Banner kommt beim Abgleich an")
    check(gerufen == ["stop"], f"Befehl genau einmal ausgeführt: {gerufen}")
    p = b._proc
    t = time.time()
    b.toeten()
    check(p.poll() is not None and time.time() - t < 4, "Beenden nimmt das Programm mit")
    # ---------- Nach dem Neustart des Botservers ----------
    (d / "angemeldet").touch()
    b2 = xb.XboxBot(d, http)
    b2.starten()
    check(bis(lambda: b2.stand()["zustand"] == "angemeldet") and b2.e["port"] == 19133 and b2.stand()["banner"] == soll["sha256"], "Botserver-Neustart: läuft von selbst mit denselben Einstellungen")
    b2.toeten()

    # ---------- Trennungen von Xbox: kurze sind still, echte Ausfälle nicht ----------
    b3 = xb.XboxBot(tmp / "trennung", http)
    texte = lambda: [x["text"] for x in b3.log]  # noqa: E731

    def z(*zeilen):
        for t in zeilen:
            b3.zeile(f"[12:00:00 INFO] [Primary Session] {t}")
    weg, da, bild_ok, takt = "Connection to websocket lost, re-creating session...", "WebSocket session reconnected", "Successfully set showcase image", "Updated session!"
    tot = "Session is dead and hit exception trying to re-create it"
    z("Creation of Xbox LIVE session was successful!", bild_ok, takt)
    vorher = texte()
    check(vorher.count("Banner auf der Profilseite gesetzt") == 1, "Banner beim Start gemeldet")
    for _ in range(5):
        z(weg, bild_ok, da, takt)
        b3._trennungen = xb.deque((t - 7000 for t in b3._trennungen), maxlen=xb.TRENN_OFT)
    b3.zeile("[12:00:00 ERROR] [Primary Session] RTA Websocket [abc] error: Connection reset")
    check(texte() == vorher, f"Trennung alle zwei Stunden: keine Meldung {texte()[len(vorher):]}")
    b3._trennungen.clear()
    z(weg, da, takt, weg, da, takt)
    check(texte() == vorher, "Zwei Trennungen kurz hintereinander: noch still")
    z(weg, da, takt)
    check("bricht oft ab (3-mal in 30 Minuten)" in texte()[-1] and len(texte()) == len(vorher) + 1, "Drei in 30 Minuten: eine Meldung")
    for _ in range(4):
        z(weg, tot, takt)
    check("Neuaufbau ging nicht" in texte()[-1] and len(texte()) == len(vorher) + 2, "Neuaufbau scheitert: einmal gemeldet")
    z(weg, da, takt)
    check(texte()[-1] == "Verbindung zu Xbox Live steht wieder", "Danach wieder da")
    z(weg, tot, takt)
    n = len(texte())
    z(takt, takt)
    check(len(texte()) == n + 1 and texte()[-1] == "Verbindung zu Xbox Live steht wieder", "Auch ohne eigene Zeile: beim nächsten guten Takt wieder da")


try:
    main()
finally:
    os.chdir(ROOT)
    shutil.rmtree(tmp, ignore_errors=True)
print("\n" + ("ALLES OK" if not fehler else f"{len(fehler)} FEHLER"))
os._exit(1 if fehler else 0)
