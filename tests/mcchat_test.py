"""Minecraft-Chat aus Discord: nur der Kanal aus dem Abgleich, nur Menschen, jede Nachricht einmal, in der richtigen Reihenfolge.
Kein Netz nötig. Aufruf: python tests/mcchat_test.py
"""
import asyncio
import os
import shutil
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace as N

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

ROOT = Path(__file__).resolve().parent.parent
tmp = Path(tempfile.mkdtemp(prefix="dcb-mcchat-"))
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


async def main():
    raus = []

    async def dsv(aktion, **kw):
        await asyncio.sleep(0.01 if not raus else 0)
        raus.append((aktion, kw))
        return {"ok": True}

    async def rest(*_):
        return None

    b._dc_dsv = dsv
    b._mcc_prev_msg = rest

    def msg(nr, text, kanal=111111111111111111, bot=False, webhook=None, anhang=()):
        return N(id=nr, guild=N(id=1), channel=N(id=kanal), webhook_id=webhook, clean_content=text, attachments=list(anhang),
                 author=N(id=222, bot=bot, display_name="Sven"))

    ev = b._DCA_EV["message"]
    await ev({}, None, msg(1, "zu früh"))
    await asyncio.sleep(0.05)
    check(not raus, "ohne Kanal geht nichts raus")

    await b._dca_sync_rein({"mc_chat_kanal": "111111111111111111"}, {})
    for m in (msg(2, "Hallo\n  Welt"), msg(2, "Hallo\n  Welt"), msg(3, "zwei"), msg(4, "falsch", kanal=5), msg(5, "Bot", bot=True),
              msg(6, "Webhook", webhook=9), msg(7, ""), msg(8, "", anhang=[1]), msg(9, "x" * 900)):
        await ev({}, None, m)
    await asyncio.sleep(0.1)
    texte = [k["text"] for _, k in raus]
    check(texte == ["Hallo Welt", "zwei", "[Anhang]", "x" * 256], f"richtige Nachrichten in Reihenfolge: {[t[:20] for t in texte]}")
    check(raus[0] == ("mc_chat", {"kanal": "111111111111111111", "discord_id": "222", "name": "Sven", "text": "Hallo Welt"}), f"Aufbau: {raus[0]}")

    await b._dca_sync_rein({"mc_chat_kanal": ""}, {})
    await ev({}, None, msg(10, "aus"))
    await asyncio.sleep(0.05)
    check(len(raus) == 4, "ausgeschaltet: nichts geht raus")
    await b._dca_sync_rein({}, {})
    check(b._mcc["kanal"] == "", "ältere Webseite ohne Feld stört nicht")


asyncio.run(main())
print("FEHLER: " + str(len(fehler)) if fehler else "Alles OK")
sys.exit(1 if fehler else 0)
