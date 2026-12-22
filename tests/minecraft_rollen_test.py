"""Discord-Rollen für Minecraft-Ränge: was der Bot-Server beim Abgleich an devsven.de meldet (mc_rollen). Ohne Netz.
Aufruf: python tests/minecraft_rollen_test.py
"""
import asyncio
import os
import shutil
import sys
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace as NS

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

ROOT = Path(__file__).resolve().parent.parent
tmp = Path(tempfile.mkdtemp(prefix="dcb-mc-"))
shutil.copy2(ROOT / "server" / "botserver.py", tmp / "botserver.py")
for k in [k for k in os.environ if k.startswith(("DCB_", "JARVIS_"))]:
    os.environ.pop(k)
os.environ["JARVIS_DISCORD_OFF"] = "1"
os.environ["DCB_DATA_DIR"] = str(tmp / "data")
os.chdir(tmp)
sys.path.insert(0, str(tmp))
import botserver as b  # noqa: E402

fehler = []


def check(ok, msg):
    print(("OK   " if ok else "FEHL ") + str(msg)[:300])
    if not ok:
        fehler.append(str(msg)[:300])


def rolle(i, name, managed=False, booster=False, std=False):
    return NS(id=i, name=name, managed=managed, is_default=lambda: std, is_premium_subscriber=lambda: booster)


class Weg(Exception):
    def __init__(self, status):
        super().__init__(str(status))
        self.status = status


async def main():
    alle, vip, boost, bot = rolle(1, "@everyone", std=True), rolle(2, "VIP"), rolle(3, "Server Booster", True, True), rolle(4, "Bot", True)
    mitglieder = {100000000000000001: NS(roles=[alle, vip, boost])}
    antwort = {100000000000000002: 404, 100000000000000003: 500}

    async def fetch(i):
        raise Weg(antwort[i])
    g = NS(id=9, name="Devsven", roles=[alle, vip, boost, bot], get_member=mitglieder.get, fetch_member=fetch)
    b._kv_set("discord_dsv_links", [{"discord_id": str(100000000000000000 + n)} for n in (1, 2, 3)])
    b._dc_bots = lambda: [{"id": "x"}]
    b._dc_status = lambda i: "online"
    b._dc_run["x"] = {"client": NS(guilds=[g])}

    check(not b._dcm.get("bereit"), "vor dem ersten Lesen nichts melden")
    await b.dcm_rollen_lesen()
    m = b._dcm["mitglieder"]
    check(m.get("100000000000000001") == ["2", "3"], f"Rollen des Mitglieds ohne @everyone: {m}")
    check(m.get("100000000000000002") == [], "nicht auf dem Server (404) = keine Rollen")
    check("100000000000000003" not in m, "Discord-Fehler = Konto nicht melden statt Rang wegnehmen")
    check([r["name"] for r in b._dcm["rollen"]] == ["Server Booster", "VIP"], "Auswahl enthält Booster, aber keine Bot-Rollen")
    b._dcm_prev_raus = lambda: {}

    async def rein(j, raus):
        return None
    b._dcm_prev_rein = rein
    raus = b._dca_sync_raus()
    check(raus.get("mc_rollen", {}).get("mitglieder") == m, "erster Abgleich schickt die Rollen")
    b._dcm["t"] = time.time()
    await b._dca_sync_rein({}, raus)
    check("mc_rollen" not in b._dca_sync_raus(), "unverändert = nicht noch einmal")
    mitglieder[100000000000000001].roles.remove(boost)
    b._dcm["t"] = 0
    await b._dca_sync_rein({}, {})
    check(b._dca_sync_raus()["mc_rollen"]["mitglieder"]["100000000000000001"] == ["2"], "Booster weg → neuer Stand geht raus")

    async def kaputt(i):
        raise Weg(500)
    g.get_member, g.fetch_member = (lambda i: None), kaputt
    await b.dcm_rollen_lesen()
    check(b._dcm["mitglieder"]["100000000000000001"] == ["2"], "Discord-Fehler: letzter Stand bleibt")


asyncio.run(main())
print("ALLES OK" if not fehler else f"{len(fehler)} FEHLER")
sys.exit(1 if fehler else 0)
