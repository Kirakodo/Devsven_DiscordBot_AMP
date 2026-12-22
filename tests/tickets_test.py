"""Tickets im Interface von devsven.de: Verlauf spiegeln, Befehle von devsven.de (antworten, zuweisen, prio, verlauf,
schliessen, oeffnen), genau einmal ausführen, Abgleich raus/rein, „Ticketsystem einrichten“.
Kein Netz, kein echtes Discord nötig. Aufruf: python tests/tickets_test.py
"""
import asyncio
import datetime as dt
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
tmp = Path(tempfile.mkdtemp(prefix="hud-dct-"))
shutil.copy2(ROOT / "server" / "botserver.py", tmp / "hud_server.py")
(tmp / "autoupdate.flag").write_text("0", encoding="ascii")
for k in [k for k in os.environ if k.startswith(("JARVIS_", "OPENJARVIS_"))]:
    os.environ.pop(k)
os.environ["JARVIS_DISCORD_OFF"] = "1"
os.chdir(tmp)
sys.path.insert(0, str(tmp))
import hud_server as h  # noqa: E402
sys.path.insert(0, str(ROOT / "tests"))
import _jarvis_attrappe  # noqa: E402
_jarvis_attrappe.einbauen(h)

fehler = []


def check(ok, msg):
    print(("OK   " if ok else "FEHL ") + str(msg)[:300])
    if not ok:
        fehler.append(str(msg)[:300])


class Embed:
    def __init__(self, title=None, description=None, color=None, **kw):
        self.title, self.description, self.footer, self.author = title, description, None, None

    def set_footer(self, text=""):
        self.footer = types.SimpleNamespace(text=text)

    def set_author(self, name=""):
        self.author = name

    def add_field(self, **kw):
        pass


class View:
    def __init__(self, timeout=None):
        self.items = []

    def add_item(self, x):
        self.items.append(x)


FAKE = types.SimpleNamespace(Embed=Embed, ui=types.SimpleNamespace(View=View, Button=lambda **kw: kw, Select=lambda **kw: kw),
                             ButtonStyle=types.SimpleNamespace(danger=2, secondary=4), SelectOption=lambda **kw: kw,
                             PermissionOverwrite=lambda **kw: kw, File=lambda *a, **kw: None)
NOW = dt.datetime(2026, 12, 18, 12, 0, tzinfo=dt.timezone.utc)


class Msg:
    n = 1000

    def __init__(self, ch, author, content="", embed=None):
        Msg.n += 1
        self.id, self.channel, self.author, self.content, self.guild = Msg.n, ch, author, content or "", ch.guild
        self.embeds, self.attachments, self.created_at = ([embed] if embed else []), [], NOW


class Chan:
    def __init__(self, cid, name, guild):
        self.id, self.name, self.guild, self.msgs, self.mention, self.deleted = cid, name, guild, [], f"<#{cid}>", False

    async def send(self, content=None, embed=None, **kw):
        m = Msg(self, self.guild.me, content, embed)
        self.msgs.append(m)
        return m

    def history(self, limit=100, oldest_first=True):
        async def gen():
            for m in self.msgs[:limit]:
                yield m
        return gen()

    async def delete(self, reason=""):
        self.deleted = True


class User:
    def __init__(self, uid, name, bot=False):
        self.id, self.name, self.display_name, self.bot, self.mention, self.roles = uid, name, name, bot, f"<@{uid}>", []

    async def send(self, *a, **kw):
        pass


class Role:
    def __init__(self, rid, name):
        self.id, self.name, self.mention, self.managed = rid, name, f"<@&{rid}>", False

    def is_default(self):
        return self.name == "@everyone"


class Guild:
    def __init__(self):
        self.id, self.name = 7, "Svens Server"
        self.me = User(900, "Bot", True)
        self.default_role = Role(7, "@everyone")
        self.text_channels = [Chan(701, "support", self)]
        self.categories, self.roles, self.voice_channels = [], [], []
        self.members = [User(501, "Anna")]
        self.n = 800

    def get_channel(self, cid):
        return next((c for c in self.text_channels + self.categories if c.id == cid), None)

    def get_role(self, rid):
        return next((r for r in self.roles if r.id == rid), None)

    def get_member(self, uid):
        return next((m for m in self.members if m.id == uid), None)

    async def create_category(self, name, reason=""):
        self.n += 1
        c = Chan(self.n, name, self)
        self.categories.append(c)
        return c

    async def create_text_channel(self, name, category=None, overwrites=None, topic="", reason=""):
        self.n += 1
        c = Chan(self.n, name, self)
        self.text_channels.append(c)
        return c

    async def create_role(self, name="", mentionable=False, reason=""):
        self.n += 1
        r = Role(self.n, name)
        self.roles.append(r)
        return r


class Client:
    def __init__(self):
        self.guilds = [Guild()]
        self.user = types.SimpleNamespace(id=900, name="Bot")

    def get_guild(self, gid):
        return next((g for g in self.guilds if g.id == gid), None)

    async def fetch_user(self, uid):
        return User(uid, "x")


async def main():
    h._db_init()
    h._dc_lib = lambda: FAKE
    cl = Client()
    g = cl.guilds[0]
    h._dc_save_bots([{"id": "b1", "name": "Support", "token": "x", "app_id": "900", "rolle": "beides", "gruppen": [], "auto": {}}])
    h._dc_run["b1"] = {"status": "online", "client": cl, "fehler": ""}
    b = h._dc_bot("b1")

    # ---------- Einrichten ----------
    r = await h._dca_aktion("b1", "ticket_einrichten", {"kanal": "#support", "team": "Ticket-Team", "arten": "Frage\nFehler"})
    c = h._dca_cfg(h._dc_bot("b1"))["tickets"]
    check(r.get("ok") and c["an"] and c["kategorien"] == ["Frage", "Fehler"], f"Einrichten: {r}")
    check(any(x.name == "Ticket-Team" for x in g.roles) and any(x.name == "ticket-protokoll" for x in g.text_channels)
          and any(x.name == "Tickets" for x in g.categories), "Rolle, Protokoll-Kanal, Kategorie angelegt")
    check(len(g.text_channels[0].msgs) == 1, "Ticket-Knopf in #support gepostet")
    check(h.DCA_AKTIONEN[0]["id"] == "ticket_einrichten" and all(f.get("hilfe") for f in h.DCA_BEREICHE["tickets"]["felder"]), "Aktion vorn + Hilfe je Feld")
    r2 = await h._dca_aktion("b1", "ticket_einrichten", {"kanal": "#support"})
    check(r2.get("ok") and sum(1 for x in g.roles if x.name == "Ticket-Team") == 1, "Zweimal einrichten legt nichts doppelt an")

    # ---------- Ticket anlegen (wie Knopf) ----------
    ch, _team = await h._dca_ticket_kanal(b, g, "ticket-0001-anna", g.members[0], "Frage")
    h._dca_ticket_save({"nr": 1, "bid": "b1", "gid": "7", "server": g.name, "ch": str(ch.id), "uid": "501", "name": "Anna", "kat": "Frage",
                        "offen": True, "t": 1.0})
    m = Msg(ch, g.members[0], "Hilfe, App stürzt ab")
    ch.msgs.append(m)
    await h._DCA_EV["message"](h._dc_bot("b1"), cl, m)
    v = h._kv_get("dct_verlauf", [])
    check(len(v) == 1 and v[0]["text"] == "Hilfe, App stürzt ab" and v[0]["nr"] == 1 and v[0]["von"] == "Anna", f"Nachricht gespiegelt: {v}")

    # ---------- Abgleich raus/rein + Befehle ----------
    raus = h._dca_sync_raus()
    check(raus.get("ticket_verlauf") and raus.get("tickets_voll") and raus["tickets_voll"][-1]["nr"] == 1, "Raus: Verlauf + Ticketliste")
    befehle = [{"id": "c1", "nr": 1, "was": "antworten", "text": "Schau ich mir an", "von": "Sven"},
               {"id": "c2", "nr": 1, "was": "zuweisen", "an": "Sven"},
               {"id": "c3", "nr": 1, "was": "prio", "prio": "hoch"},
               {"id": "c4", "nr": 9, "was": "antworten", "text": "x"}]
    await h._dca_sync_rein({"ticket_befehle": befehle}, raus)
    check(h._kv_get("dct_verlauf", []) [:1] and h._kv_get("dct_verlauf", [])[0].get("befehl") == "c1", "Verlauf gekürzt, eigene Antwort mit Befehls-ID")
    em = ch.msgs[1].embeds[0]
    check(em.description == "Schau ich mir an" and em.author == "Sven · devsven.de" and em.footer.text == h.DCT_FUSS, "Antwort als Embed im Kanal")
    await h._DCA_EV["message"](h._dc_bot("b1"), cl, ch.msgs[1])
    check(sum(1 for x in h._kv_get("dct_verlauf", []) if x["mid"] == str(ch.msgs[1].id)) == 1, "Eigene Antwort nicht doppelt gespiegelt")
    t = next(x for x in h._dca_tickets() if x["nr"] == 1)
    check(t.get("zugewiesen") == "Sven" and t.get("prio") == "hoch", "Zuweisung + Priorität gespeichert")
    er = h._kv_get("dct_erledigt", [])
    check([x["id"] for x in er] == ["c1", "c2", "c3", "c4"] and er[3].get("fehler"), f"Ergebnisse: {er}")
    await h._dca_sync_rein({"ticket_befehle": befehle}, {})
    check(len(ch.msgs) == 4, "Gleiche Befehle laufen nur einmal")
    raus2 = h._dca_sync_raus()
    check(len(raus2.get("ticket_erledigt") or []) == 4, "Ergebnisse gehen raus")
    await h._dca_sync_rein({}, raus2)
    check(not h._kv_get("dct_erledigt", []) and "tickets_voll" in raus2, "Ergebnisse nach Abgleich weg")
    raus3 = h._dca_sync_raus()
    check("tickets_voll" not in raus3, "Ticketliste nur bei Änderung")

    # ---------- Verlauf holen, schließen, wieder öffnen ----------
    h._kv_set("dct_verlauf", [])
    await h._dca_sync_rein({"ticket_befehle": [{"id": "c5", "nr": 1, "was": "verlauf"}]}, {})
    check(len(h._kv_get("dct_verlauf", [])) == len(ch.msgs), "Verlauf komplett geholt")
    await h._dca_sync_rein({"ticket_befehle": [{"id": "c6", "nr": 1, "was": "schliessen", "von": "Sven", "grund": "erledigt"}]}, {})
    t = next(x for x in h._dca_tickets() if x["nr"] == 1)
    check(not t["offen"] and t.get("zu_von") == "Sven", f"Geschlossen von Sven: {t}")
    await h._dca_sync_rein({"ticket_befehle": [{"id": "c7", "nr": 1, "was": "oeffnen", "von": "Sven"}]}, {})
    t = next(x for x in h._dca_tickets() if x["nr"] == 1)
    check(t["offen"] and t["ch"] != str(ch.id) and g.get_channel(int(t["ch"])) is not None, "Wieder geöffnet in neuem Kanal")

    # ---------- Tickets von devsven.de: Titel je Art ----------
    for kat, titel in (("Minecraft-Ticket", "🎫 Minecraft-Ticket #"), ("Kunden-Anfrage", "🎫 Kunden-Anfrage #"), ("Website-Fehler", "🌐 Fehlermeldung #")):
        w = await h.dca_ticket_web(h._dc_bot("b1"), {"web_id": "x-" + kat, "kategorie": kat, "name": "Lena_MC", "betreff": "Test", "text": "Hallo"})
        k = g.get_channel(int(w["ch"]))
        em = next(m.embeds[0] for m in k.msgs if m.embeds)
        check(em.title.startswith(titel) and w["kat"] == kat, f"Titel: {em.title}")
        check(any(("ins Spiel" in m.content) == (kat == "Minecraft-Ticket") for m in k.msgs if "Antwort" in (m.content or "")), "Hinweis, wohin die Antwort geht")
    await asyncio.sleep(0)


asyncio.run(main())
print(f"\n{'ALLES OK' if not fehler else str(len(fehler)) + ' FEHLER'}")
sys.exit(1 if fehler else 0)
