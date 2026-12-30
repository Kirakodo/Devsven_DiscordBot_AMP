"""Die Minecraft-Brücke läuft weiter, wenn der Botserver neu startet, abstürzt oder ein Update bekommt (30.12.2026:
jeder Neustart gab auf allen Minecraft-Servern „Connection refused“). Mit „stop“, Kill und TERM endet sie mit.
Aufruf: python tests/bruecke_neustart_test.py
"""
import http.client
import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
fehler = []


def check(ok, msg):
    print(("OK   " if ok else "FEHL ") + str(msg)[:400], flush=True)
    if not ok:
        fehler.append(msg)


def frei() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def warte(was, sek=40):
    ende = time.time() + sek
    while time.time() < ende:
        if x := was():
            return x
        time.sleep(0.1)
    return None


def lebt(pid) -> bool:
    try:
        return b"mc_bruecke.py" in Path(f"/proc/{pid}/cmdline").read_bytes()
    except OSError:
        return False


class Web(BaseHTTPRequestHandler):
    """devsven.de nachgestellt: beantwortet das Bündel"""
    versionen = set()

    def do_POST(self):
        d = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        Web.versionen.add(d["bruecke"]["version"])
        t = json.dumps({"ok": True, "antworten": [{"id": j["id"], "code": 200, "text": '{"ok":true}'} for j in d["jobs"]]}).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(t)))
        self.end_headers()
        self.wfile.write(t)

    def log_message(self, *a):
        pass


class Plugins:
    """Fragt ohne Pause wie die Plugins, jede Abfrage mit neuer Verbindung und ohne zweiten Versuch"""

    def __init__(self, port, n=8):
        self.port, self.gut, self.schlecht, self.aus = port, 0, [], False
        self.t = [threading.Thread(target=self.lauf, args=(i,), daemon=True) for i in range(n)]
        for t in self.t:
            t.start()

    def lauf(self, i):
        while not self.aus:
            c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=30)
            try:
                c.request("POST", "/minecraft_netz.php", json.dumps({"aktion": "sync", "server": f"s{i}"}), {"X-Netz-Key": "k" * 40})
                r = c.getresponse()
                r.read()
                if r.status != 200:
                    raise OSError(f"Antwort {r.status}")
                self.gut += 1
            except (OSError, http.client.HTTPException) as exc:
                self.schlecht.append(f"{type(exc).__name__}: {exc}")
                time.sleep(0.2)
            finally:
                c.close()
            time.sleep(0.05)

    def ende(self):
        self.aus = True
        for t in self.t:
            t.join(35)
        return self.gut, self.schlecht


tmp = Path(tempfile.mkdtemp())
web = ThreadingHTTPServer(("127.0.0.1", 0), Web)
threading.Thread(target=web.serve_forever, daemon=True).start()
p = None
try:
    # ---------- 1) Wechsel auf eine neue Fassung der Brücke ----------
    (tmp / "a").mkdir()
    datei = tmp / "mc_bruecke.py"
    shutil.copy(ROOT / "server" / "mc_bruecke.py", datei)
    sys.path.insert(0, str(tmp))
    import mc_bruecke as m  # noqa: E402
    waechter = subprocess.Popen(["sleep", "600"])
    port = frei()

    def fern(version):
        return m.Fern(lambda: f"http://127.0.0.1:{web.server_port}", lambda: version, port, tmp / "a", waechter.pid)

    a = fern("1.0.1")
    a.pruefen()
    pid1 = json.loads((tmp / "a" / "bruecke.json").read_text())["pid"]
    check(a.laeuft and lebt(pid1), "Brücke läuft als eigener Prozess")
    pl = Plugins(port)
    time.sleep(6)
    b = fern("1.0.2")   # Botserver neu gestartet, Brücke unverändert
    b.pruefen()
    check(json.loads((tmp / "a" / "bruecke.json").read_text())["pid"] == pid1, "Neustart des Botservers: dieselbe Brücke läuft weiter")
    time.sleep(6)
    datei.write_text(datei.read_text() + "\n# neue Fassung\n")
    c = fern("1.0.3")
    c.pruefen()
    pid2 = json.loads((tmp / "a" / "bruecke.json").read_text())["pid"]
    check(pid2 != pid1 and c.laeuft, "Neue Fassung: neue Brücke übernimmt")
    check(warte(lambda: not lebt(pid1), 20), "Neue Fassung: alte Brücke endet")
    time.sleep(6)
    gut, schlecht = pl.ende()
    check(gut >= 16 and not schlecht, f"Keine einzige Abfrage verloren ({gut} gut, {len(schlecht)} schlecht {schlecht[:3]})")
    check(Web.versionen >= {"1.0.1", "1.0.2", "1.0.3"}, f"Version kommt ohne Neustart der Brücke mit: {sorted(Web.versionen)}")
    os.kill(pid2, signal.SIGKILL)
    check(warte(lambda: not lebt(pid2), 5), "Brücke abgeschossen")
    c.pruefen()
    pid3 = json.loads((tmp / "a" / "bruecke.json").read_text())["pid"]
    check(c.laeuft and pid3 != pid2, "Abgestürzte Brücke wird neu gestartet")
    waechter.kill()
    waechter.wait()
    check(warte(lambda: not lebt(pid3), 5), "start.sh weg (Kill): Brücke endet von selbst")

    # ---------- 2) Der echte Botserver mit start.sh ----------
    r = tmp / "b"
    shutil.copytree(ROOT / "server", r / "app" / "server", ignore=shutil.ignore_patterns("__pycache__"))
    shutil.copytree(ROOT / "assets", r / "app" / "assets")
    (r / ".venv" / "bin").mkdir(parents=True)
    py = r / ".venv" / "bin" / "python"
    # Ende mit Code 42 (Update) statt Absturz, wenn data/ende42 da ist
    py.write_text(f'''#!/bin/bash
case "$*" in *botserver.py*) ;; *) exec "{sys.executable}" "$@";; esac
"{sys.executable}" "$@" <&0 & k=$!; trap 'kill -TERM $k' TERM; wait $k; c=$?; [ $c -gt 128 ] && {{ wait $k; c=$?; }}
if [ -f "{r}/data/ende42" ]; then rm "{r}/data/ende42"; exit 42; fi
exit $c
''')
    py.chmod(0o755)
    # Laden: das Paket von nebenan statt von GitHub
    pr = r / "app/server/progress.sh"
    pr.write_text(pr.read_text() + f'\ndl() {{ cp "{r}/neu.tgz" "$2"; }}\n')
    (r / "app/server/install.sh").write_text("exit 0\n")
    mc, port = frei(), frei()
    log = r / "log.txt"

    def los():
        with log.open("a") as f:
            return subprocess.Popen(["bash", str(r / "app/server/start.sh")], cwd="/", stdin=subprocess.PIPE, stdout=f, stderr=subprocess.STDOUT, text=True,
                                    env={**os.environ, "DCB_PORT": str(port), "DCB_MC_PORT": str(mc), "DCB_HOST": "127.0.0.1", "DCB_AUTOUPDATE": "false"})

    def bpid():
        try:
            x = json.loads((r / "data" / "bruecke.json").read_text())["pid"]
        except (OSError, ValueError):
            return None
        return x if lebt(x) else None

    def bot():
        o = subprocess.run(["pgrep", "-f", f"^{sys.executable} -I app/server/botserver.py"], capture_output=True, text=True).stdout.split()
        return next((int(x) for x in o if Path(f"/proc/{x}/cwd").resolve() == r.resolve()), None)

    bereit = lambda n: warte(lambda: log.read_text().count("Discord-Bot-Server bereit") >= n, 60)  # noqa: E731
    p = los()
    check(bereit(1), "Botserver bereit")
    x, bot1 = warte(bpid), bot()
    check(x and bot1, "Brücke und Botserver laufen")
    refused, halt = [], threading.Event()

    def horchen():
        while not halt.is_set():
            try:
                socket.create_connection(("127.0.0.1", mc), 2).close()
            except OSError as exc:
                refused.append(str(exc))
            time.sleep(0.02)

    h = threading.Thread(target=horchen, daemon=True)
    h.start()
    os.kill(bot1, signal.SIGABRT)   # Absturz, start.sh startet neu
    check(bereit(2) and bot() != bot1, "Absturz: Botserver startet neu")
    time.sleep(2)
    check(bpid() == x and not refused, f"Absturz: Brücke läuft durch, keine abgewiesene Verbindung ({len(refused)})")
    # Selbst-Update: echter Ablauf aus start.sh, nur Laden und Installieren sind nachgestellt
    subprocess.run(["tar", "-czf", str(r / "neu.tgz"), "-C", str(r), "--exclude=__pycache__", "app"], check=True)
    bot2 = bot()
    (r / "data" / "selfupdate.req").write_text("0" * 40 + "\ntest\n")
    (r / "data" / "ende42").touch()
    os.kill(bot2, signal.SIGABRT)
    check(bereit(3) and "[Update 3/3]" in log.read_text(), "Update: neuer Stand läuft")
    time.sleep(2)
    check(bpid() == x and not refused, f"Update: Brücke läuft durch, keine abgewiesene Verbindung ({len(refused)})")
    halt.set()
    h.join()
    p.stdin.write("stop\n")
    p.stdin.flush()
    check(p.wait(25) == 0, "stop beendet den Botserver")
    check(warte(lambda: not lebt(x), 3), "stop: keine Brücke bleibt übrig")
    p = los()
    check(bereit(4), "Neuer Start nach stop")
    x = warte(bpid)
    p.terminate()
    p.wait(25)
    check(x and warte(lambda: not lebt(x), 3), "TERM: keine Brücke bleibt übrig")
    t = log.read_text()
    check("Traceback" not in t, "keine Fehler im Protokoll")
finally:
    if p and p.poll() is None:
        p.terminate()
    subprocess.run(["pkill", "-KILL", "-f", str(tmp)])
    if fehler and (tmp / "b/log.txt").exists():
        print((tmp / "b/log.txt").read_text()[-3000:])
    shutil.rmtree(tmp, ignore_errors=True)
print("\n" + ("ALLES OK" if not fehler else f"{len(fehler)} FEHLER"))
sys.exit(1 if fehler else 0)
