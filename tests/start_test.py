"""Startet den echten Bot-Server so wie AMP (start.sh → „python -I“, Ordner discordbots/app) und prüft, dass die Minecraft-Brücke läuft.
23.12.2026: „No module named 'mc_bruecke'“, weil die anderen Tests ohne „-I“ liefen. Aufruf: python tests/start_test.py
"""
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
fehler = []


def check(ok, msg):
    print(("OK   " if ok else "FEHL ") + str(msg)[:400])
    if not ok:
        fehler.append(msg)


def frei() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


tmp = Path(tempfile.mkdtemp())
shutil.copytree(ROOT / "server", tmp / "app" / "server", ignore=shutil.ignore_patterns("__pycache__"))
shutil.copytree(ROOT / "assets", tmp / "app" / "assets")
(tmp / ".venv" / "bin").mkdir(parents=True)
py = tmp / ".venv" / "bin" / "python"
py.write_text(f'#!/bin/sh\nexec "{sys.executable}" "$@"\n')
py.chmod(0o755)
mc, port = frei(), frei()
log = tmp / "log.txt"
with log.open("w") as f:
    p = subprocess.Popen(["bash", str(tmp / "app/server/start.sh")], cwd="/", stdin=subprocess.PIPE, stdout=f, stderr=subprocess.STDOUT, text=True,
                         env={**os.environ, "DCB_PORT": str(port), "DCB_MC_PORT": str(mc), "DCB_HOST": "127.0.0.1", "DCB_AUTOUPDATE": "false"})
try:
    d, ende = {}, time.time() + 60
    while time.time() < ende and p.poll() is None:
        try:
            d = json.load(urllib.request.build_opener(urllib.request.ProxyHandler({})).open(f"http://127.0.0.1:{mc}/health", timeout=2))
            break
        except OSError:
            time.sleep(0.5)
    check(d.get("dienst") == "minecraft-bruecke", f"Brücke antwortet: {d}")
    time.sleep(3)
    p.stdin.write("status\nbots\nhilfe\nquatsch\n")
    p.stdin.flush()
    time.sleep(1.5)
    t = log.read_text()
    check("\nDiscord-Bot-Server bereit: https://" in "\n" + t and t.count("Minecraft-Brücke  läuft, noch kein Minecraft-Server verbunden") == 2, "Start und status zeigen die Brücke")
    print(t)
    check("No module named" not in t and "nicht gestartet" not in t and "Traceback" not in t, "keine fehlende Datei")
    p.stdin.write("stop\n")
    p.stdin.flush()
    check(p.wait(20) == 0, "stop beendet den Bot-Server")
finally:
    if p.poll() is None:
        p.terminate()
    if fehler:
        print(log.read_text()[-3000:])
    shutil.rmtree(tmp, ignore_errors=True)
print("\n" + ("ALLES OK" if not fehler else f"{len(fehler)} FEHLER"))
sys.exit(1 if fehler else 0)
