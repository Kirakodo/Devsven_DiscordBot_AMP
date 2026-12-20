"""Discord-Ton: Bot sitzt im Kanal, Konsole meldet Ton, aber man hört nichts (Sven 20.12.).
Ursache: davey 0.2 braucht prepare_transition/execute_transition, discord.py 2.7.1 ruft das nicht auf -> DAVE wird nie
„bereit“, der Ton geht unverschlüsselt raus und Discord verwirft ihn. Prüft ohne Netz:
- davey >= 0.2 + discord.py ohne prepare_transition -> passende davey-Version (<0.2) wird installiert, vor „import discord“,
- passende Kombination -> nichts installieren,
- schon geladenes davey -> Hinweis „wirkt nach Neustart“,
- Wiedergabe: DAVE nach ein paar Sekunden nicht bereit -> klare Konsolen-Zeile + Umstellung,
- requirements/pip-Aufruf pinnen davey < 0.2.
Aufruf: python tests/dave_test.py
"""
import asyncio
import importlib.metadata as md
import os
import shutil
import sys
import tempfile
import types
from pathlib import Path

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

ROOT = Path(__file__).resolve().parent.parent
QUELLE = ROOT / "server" / "botserver.py"
if not QUELLE.exists():
    QUELLE = ROOT / "server" / "hud" / "hud_server.py"
tmp = Path(tempfile.mkdtemp(prefix="hud-dave-"))
shutil.copy2(QUELLE, tmp / "hud_server.py")
(tmp / "autoupdate.flag").write_text("0", encoding="ascii")
for k in [k for k in os.environ if k.startswith(("JARVIS_", "OPENJARVIS_"))]:
    os.environ.pop(k)
os.environ.update({"JARVIS_DATA_DIR": str(tmp / "data"), "JARVIS_DISCORD_OFF": "1", "JARVIS_DC_POT": "0", "HF_HUB_OFFLINE": "1"})
os.chdir(tmp)
sys.path.insert(0, str(tmp))
import hud_server as h  # noqa: E402

fehler = []


def check(ok, msg):
    print(("OK   " if ok else "FEHL ") + str(msg)[:300])
    if not ok:
        fehler.append(str(msg)[:300])


pip = []
h._pip_install = lambda *a, **kw: pip.append(a) or ""
echt_version = md.version
ver = {"davey": "0.2.1"}
md.version = lambda name: ver[name] if name in ver else echt_version(name)


def lauf(davey_geladen=False):
    h._dc_davey_st.clear()
    pip.clear()
    alt = sys.modules.pop("davey", None)
    if davey_geladen:
        sys.modules["davey"] = types.ModuleType("davey")
    try:
        h._dc_davey_passend()
    finally:
        sys.modules.pop("davey", None)
        if alt is not None:
            sys.modules["davey"] = alt


# discord.py installiert? Dann prüfen wir gegen dessen echte gateway.py
import importlib.util as iu  # noqa: E402
spec = iu.find_spec("discord")
gw = (Path(spec.origin).parent / "gateway.py").read_text(encoding="utf-8") if spec else ""
kann_02 = "prepare_transition" in gw

# 1) davey 0.2.1 + discord.py ohne prepare_transition -> davey < 0.2
lauf()
if kann_02:
    check(pip == [], "neues discord.py kann davey 0.2: nichts ändern")
else:
    check(pip == [(h.DC_DAVEY,)] and h.DC_DAVEY.endswith("<0.2"), f"davey 0.2.1 -> {h.DC_DAVEY} installiert ({pip})")
    check(h._dc_davey_st.get("ok") is True, "danach in Ordnung (davey noch nicht geladen)")

# 2) passende Version -> nichts tun
ver["davey"] = "0.1.7"
lauf()
check(pip == [], f"davey 0.1.7 passt: nichts installieren ({pip})")

# 3) schon geladen -> Hinweis Neustart
ver["davey"] = "0.2.0"
if not kann_02:
    lauf(davey_geladen=True)
    check(pip and h._dc_davey_st.get("fehler") == "neustart", f"schon geladen -> wirkt nach Neustart ({h._dc_davey_st})")

# 4) einmal je Start
pip.clear()
h._dc_davey_passend()
check(pip == [], "Prüfung läuft nur einmal je Start")

# 5) Wiedergabe: DAVE nicht bereit -> Meldung + Umstellung
class Conn:
    dave_protocol_version = 1
    can_encrypt = False


class VC:
    _connection = Conn()

    def is_connected(self):
        return True


st = h._dc_dave_stand(VC())
check(st == {"version": 1, "bereit": False, "verbunden": True}, f"Stand erkannt ({st})")
Conn.can_encrypt = True
check(h._dc_dave_stand(VC())["bereit"], "verschlüsselt -> bereit")
Conn.can_encrypt, Conn.dave_protocol_version = False, 0
check(h._dc_dave_stand(VC())["bereit"], "ohne DAVE (Version 0) -> bereit")
Conn.dave_protocol_version = 1
h.DC_DAVE_PRUEF_S = 0.01
gerufen = []
h._dc_davey_passend = lambda: gerufen.append(1)
import io, contextlib  # noqa: E401,E402
buf = io.StringIO()
with contextlib.redirect_stdout(buf):
    asyncio.run(h._dc_dave_pruefen(VC()))
check("nicht bereit" in buf.getvalue() and gerufen, f"Wiedergabe ohne DAVE -> Meldung + Umstellung ({buf.getvalue().strip()[:150]})")

# 6) Pins
src = QUELLE.read_text(encoding="utf-8")
check('_pip_install("discord.py[voice]>=2.7", DC_DAVEY' in src, "Nachinstallieren pinnt davey")
req = ROOT / "server" / "requirements.txt"
if req.exists():
    check("davey>=0.1.4,<0.2" in req.read_text(encoding="utf-8"), "requirements.txt pinnt davey < 0.2")

md.version = echt_version
print("\n" + ("ALLES OK" if not fehler else f"{len(fehler)} FEHLER"))
sys.exit(1 if fehler else 0)
