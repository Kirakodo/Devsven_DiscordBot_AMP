"""Direkt-Weg devsven.de -> Bot-Server (Sven 20.12.: „Buttons wie nächster Titel gehen gar nicht“, „direkt an den Server
senden bei Klick“). Prüft ohne Netz:
- /dsv/jetzt: ohne/mit falschem X-Kick-Key 401, mit Schlüssel sofort abgleichen (Wecker), Doppelklick zusammengefasst,
- Abgleich schickt direkt={url, key} an devsven.de mit,
- Abgleich-Schleife: Fehler -> nach 15 s wieder (nicht 60 s), Befehle -> gleich nochmal (Ergebnis zurück), Anstoß weckt sofort.
Aufruf: python tests/direkt_test.py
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
tmp = Path(tempfile.mkdtemp(prefix="dcb-direkt-"))
shutil.copy2(ROOT / "server" / "botserver.py", tmp / "botserver.py")
for k in [k for k in os.environ if k.startswith(("DCB_", "JARVIS_"))]:
    os.environ.pop(k)
os.environ["JARVIS_DISCORD_OFF"] = "1"
os.environ["DCB_DATA_DIR"] = str(tmp / "data")
os.chdir(tmp)
sys.path.insert(0, str(tmp))
import botserver as b  # noqa: E402
import httpx  # noqa: E402

fehler = []


def check(ok, msg):
    print(("OK   " if ok else "FEHL ") + str(msg)[:300])
    if not ok:
        fehler.append(str(msg)[:300])


async def main():
    c = httpx.AsyncClient(transport=httpx.ASGITransport(app=b.app, client=("10.0.0.9", 5555)), base_url="http://test")
    r = await c.post("/dsv/jetzt")
    check(r.status_code == 401, "ohne Schlüssel: 401")
    r = await c.post("/dsv/jetzt", headers={"X-Kick-Key": "falsch"})
    check(r.status_code == 401, "falscher Schlüssel: 401")
    k = b._dcb_kick_key()
    check(len(k) >= 32 and b._dcb_kick_key() == k, "Anstoß-Schlüssel einmal erzeugt, bleibt gleich")

    ev = b._dc_sync["wecker"] = asyncio.Event()
    b._dc_sync["naechst"] = time.time() + 999
    r = await c.post("/dsv/jetzt", headers={"X-Kick-Key": k})
    check(r.status_code == 200 and ev.is_set() and b._dc_sync["naechst"] == 0.0, f"Anstoß weckt den Abgleich sofort ({r.status_code})")
    ev.clear()
    r = await c.post("/dsv/jetzt", headers={"X-Kick-Key": k})
    check(r.status_code == 200 and not ev.is_set(), "Doppelklick (< 0,5 s) nur einmal")

    # Abgleich schickt den Direkt-Weg mit
    b._server_ref["basis"] = "https://51.195.61.132:8790"
    gesendet = {}

    async def fake_jarvis(aktion, **kw):
        gesendet.update(kw)
        return {}
    b._dc_dsv_jarvis = fake_jarvis
    await b._dc_dsv("sync")
    check(gesendet.get("direkt") == {"url": "https://51.195.61.132:8790/dsv/jetzt", "key": k}, f"direkt im Abgleich ({gesendet.get('direkt')})")
    check(gesendet.get("quelle") == "botserver", "quelle bleibt")

    # Abgleich-Schleife
    b.DC_SYNC_TAKT_S = 0.05
    runden = []
    plan = [b.DsvError("devsven.de: HTTP 500"), {"befehle": 1}, {"befehle": 0}]

    async def fake_sync():
        runden.append(time.time())
        x = plan.pop(0) if plan else {"befehle": 0}
        if isinstance(x, Exception):
            raise x
        return x
    b.dc_dsv_sync = fake_sync
    b._dsv_sys = lambda: {"url": "https://devsven.de"}
    b._dc_sync["naechst"] = 0.0
    task = asyncio.ensure_future(b._dc_sync_loop())
    await asyncio.sleep(0.3)
    check(len(runden) == 1 and b._dc_sync["naechst"] - time.time() > 10 and b._dc_sync["naechst"] - time.time() <= b.DC_SYNC_FEHLER_S,
          f"Fehler -> nächster Versuch nach {b.DC_SYNC_FEHLER_S:.0f} s ({len(runden)} Runden)")
    b.dc_sync_anstossen()
    await asyncio.sleep(0.03)
    check(len(runden) >= 3 and runden[2] - runden[1] < 0.04, f"Anstoß nach Fehler gleich; mit Befehlen gleich nochmal ({len(runden)} Runden)")
    task.cancel()
    await c.aclose()


asyncio.run(main())
print("\n" + ("ALLES OK" if not fehler else f"{len(fehler)} FEHLER"))
sys.exit(1 if fehler else 0)
