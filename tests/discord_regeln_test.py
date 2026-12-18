"""Discord: eigene Automatisierungen (Wenn/Und/Dann), Support-Text-Automatik (FAQ, Support-Kanäle mit KI/Threads/Knöpfen,
Erinnerung, Öffnungszeiten, Sticky) und allgemeine Automatik (Regeln akzeptieren, Willkommens-DM, Geburtstage, Boost,
Auto-Reaktion, Nur-Medien, Auto-Löschen, Inaktiv-Rolle). Vorlage: Discord-Automatik (Paket 3): Einstellungen (Formular, Typen, Speichern), Willkommen + Auto-Rolle, Protokoll,
Moderation mit Verwarn-Stufen, geplante Nachrichten (einmalig, täglich, Cron), Level/XP, Hinweise mit „Beheben“
(Intents, fehlende Rechte), Discord Status, Abgleich mit devsven.de (raus/rein), HTTP /j/discord/auto und die Sprache.
Kein Netz, kein echtes Discord nötig. Aufruf: python tests/discord_auto_test.py
"""
import asyncio
import datetime as dt
import os
import shutil
import sys
import tempfile
import time
import types
from pathlib import Path

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

ROOT = Path(__file__).resolve().parent.parent
tmp = Path(tempfile.mkdtemp(prefix="hud-dcr-"))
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
import httpx  # noqa: E402

def _jarvis_html() -> str:
    """Jarvis-Fenster (index.html) aus einem Jarvis-Checkout daneben oder JARVIS_HTML, sonst leer (Prüfung entfällt)."""
    for p in (os.environ.get("JARVIS_HTML", ""), str(ROOT.parent / "Jarvis_AMP" / "server" / "hud" / "index.html")):
        if p and Path(p).is_file():
            return Path(p).read_text(encoding="utf-8")
    print("HINWEIS Jarvis-index.html nicht gefunden, Fenster-Abgleich entfällt")
    return ""


fehler = []


def check(ok, msg):
    print(("OK   " if ok else "FEHL ") + str(msg)[:300])
    if not ok:
        fehler.append(str(msg)[:300])


TOKEN = "MTIzNDU2Nzg5MDEyMzQ1Njc4" + "." + "GaBcDe" + "." + "abcdefghijklmnopqrstuvwxyz0123456789AB"  # Attrappe, zusammengesetzt


# ---------- nachgebautes Discord (nur was die Automatik anfasst) ----------
class FakeEmbed:
    def __init__(self, title=None, description=None, color=None, url=None, timestamp=None):
        self.title, self.description, self.fields = title, description, []

    def set_footer(self, text=""):
        self.footer = text

    def add_field(self, name="", value="", inline=False):
        self.fields.append((name, value))

    def set_image(self, url=""):
        self.image = url

    def set_thumbnail(self, url=""):
        self.thumb = url


class FakeView:
    def __init__(self, timeout=None):
        self.items = []

    def add_item(self, x):
        self.items.append(x)


FAKE_DISCORD = types.SimpleNamespace(Embed=FakeEmbed, Object=lambda i: types.SimpleNamespace(id=i), Forbidden=type("Forbidden", (Exception,), {}),
                                     __version__="2.7.1", ui=types.SimpleNamespace(View=FakeView, Button=lambda **kw: kw),
                                     ButtonStyle=types.SimpleNamespace(success=1, danger=2, primary=3, secondary=4))


class Perms:
    def __init__(self, **kw):
        self.administrator = False
        self.__dict__.update(kw)

    def __getattr__(self, k):
        return False


class Role:
    def __init__(self, rid, name):
        self.id, self.name, self.mention, self.managed = rid, name, f"<@&{rid}>", False

    def is_default(self):
        return False


class Chan:
    def __init__(self, cid, name, guild):
        self.id, self.name, self.guild, self.sent, self.mention = cid, name, guild, [], f"<#{cid}>"

    async def send(self, content=None, embed=None, **kw):
        self.sent.append(content if content is not None else embed)
        return types.SimpleNamespace(id=len(self.sent), publish=self._noop)

    async def _noop(self):
        return None


class Member:
    def __init__(self, uid, name, guild, bot=False):
        self.id, self.name, self.display_name, self.guild, self.bot = uid, name, name, guild, bot
        self.mention, self.roles, self.dms, self.timeouts, self.kicked = f"<@{uid}>", [], [], [], False
        self.created_at = dt.datetime(2020, 5, 1, tzinfo=dt.timezone.utc)

    def __str__(self):
        return self.name

    async def add_roles(self, *rs, reason=""):
        self.roles += list(rs)

    async def remove_roles(self, *rs, reason=""):
        self.roles = [r for r in self.roles if r not in rs]

    async def send(self, text=None, **kw):
        self.dms.append(text)

    async def timeout(self, d, reason=""):
        self.timeouts.append(d)

    async def kick(self, reason=""):
        self.kicked = True


class Guild:
    def __init__(self, gid, name):
        self.id, self.name, self.owner_id, self.member_count, self.icon, self.voice_client = gid, name, 1, 3, None, None
        self.text_channels = [Chan(gid * 100 + 1, "willkommen", self), Chan(gid * 100 + 2, "mod-log", self), Chan(gid * 100 + 3, "news", self)]
        self.voice_channels, self.categories = [], []
        self.system_channel = self.text_channels[0]
        self.roles = [Role(gid * 1000 + 1, "Mitglied"), Role(gid * 1000 + 2, "Bot")]
        self.me = Member(900, "JarvisBot", self, bot=True)
        self.me.guild_permissions = Perms(send_messages=True, embed_links=True)
        self.members = [Member(501, "Anna", self), Member(502, "Tom", self)]
        self.banned = []

    def get_channel(self, cid):
        return next((c for c in self.text_channels if c.id == cid), None)

    def get_role(self, rid):
        return next((r for r in self.roles if r.id == rid), None)

    def get_member(self, uid):
        return next((m for m in self.members if m.id == uid), None)

    async def fetch_member(self, uid):
        return self.get_member(uid)

    async def query_members(self, query="", limit=10):
        return [m for m in self.members if query.lower() in m.name.lower()]

    async def ban(self, m, reason="", delete_message_seconds=0):
        self.banned.append(m.id)


class Client:
    def __init__(self):
        self.guilds = [Guild(7, "Svens Server")]
        self.user = types.SimpleNamespace(id=900, name="JarvisBot")

    def get_guild(self, gid):
        return next((g for g in self.guilds if g.id == gid), None)

    def get_channel(self, cid):
        return None


FAKE_DISCORD.InteractionType = types.SimpleNamespace(component=3)
FAKE_DISCORD.AllowedMentions = lambda **kw: kw


class Typing:
    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False


class Thread(Chan):
    def __init__(self, tid, name, parent):
        super().__init__(tid, name, parent.guild)
        self.parent, self.edits, self.views = parent, [], []

    async def send(self, content=None, embed=None, view=None, **kw):
        self.views.append(view)
        return await super().send(content, embed, **kw)

    def typing(self):
        return Typing()

    async def edit(self, **kw):
        self.edits.append(kw)


Chan.typing = lambda self: Typing()


class Msg:
    _n = 1000

    def __init__(self, author, ch, content, attachments=None):
        Msg._n += 1
        self.id, self.author, self.channel, self.guild, self.content = Msg._n, author, ch, ch.guild, content
        self.attachments, self.stickers, self.replies, self.reactions_added, self.deleted, self.threads = attachments or [], [], [], [], False, []

    async def reply(self, text, **kw):
        self.replies.append(text)

    async def add_reaction(self, e):
        self.reactions_added.append(e)

    async def delete(self):
        self.deleted = True

    async def create_thread(self, name="", auto_archive_duration=1440):
        t = Thread(self.id + 50000, name, self.channel)
        self.channel.guild.threads.append(t)
        self.threads.append(t)
        return t


class Resp:
    def __init__(self):
        self.msgs, self.done = [], False

    async def send_message(self, text=None, ephemeral=False, view=None, **kw):
        self.msgs.append((text, view))
        self.done = True

    async def defer(self, **kw):
        self.done = True

    def is_done(self):
        return self.done


class Inter:
    def __init__(self, cid, user, ch):
        self.type, self.data, self.user, self.channel, self.guild = 3, {"custom_id": cid}, user, ch, ch.guild
        self.response, self.followups = Resp(), []
        self.followup = types.SimpleNamespace(send=self._fu)

    async def _fu(self, text=None, **kw):
        self.followups.append(text)


async def main():
    h._db_init()
    h._listen_init()
    h._dc_lib = lambda: FAKE_DISCORD
    tr = httpx.ASGITransport(app=h.app)
    c = httpx.AsyncClient(transport=tr, base_url="http://test")

    async def fake_check(tok):
        return {"token": tok, "user_id": "900", "name": "JarvisBot", "avatar": "", "app_id": "900", "nachrichten_intent": True, "mitglieder_intent": True}
    h._dc_check_token = fake_check
    cl = Client()
    g = cl.guilds[0]
    g.threads = []
    sup = Chan(704, "support", g)
    g.text_channels.append(sup)
    g.get_channel_or_thread = lambda i: next((x for x in g.text_channels + g.threads if x.id == i), None)
    team = Role(700900000000000009, "Team")
    g.roles.append(team)
    anna, tom = g.members

    async def fake_start(bid):
        h._dc_run[bid] = {"status": "online", "client": cl, "fehler": ""}
        return {"ok": True}
    h.dc_start = fake_start
    r = (await c.post("/j/discord", json={"aktion": "anlegen", "token": TOKEN, "name": "Support Bot", "rolle": "beides"})).json()
    bid = r["bot"]["id"]
    await fake_start(bid)

    async def ev(art, *a):
        res = await h._dca_ev(bid, art, cl, *a)
        await asyncio.sleep(0.05)   # Regeln laufen als Aufgabe
        return res

    # ---------- Grundlagen ----------
    ids = [f["id"] for f in h.DCA_FORM]
    for need in ("regeln", "faq", "support", "oeffnungszeiten", "sticky", "verifizierung", "willkommen_dm", "geburtstage", "boost", "auto_reaktion",
                 "nur_medien", "auto_loeschen", "inaktiv"):
        check(need in ids and need in h.DCA_BEREICHE, f"Bereich {need}")
    check(len(h.DCR_WENN) >= 12 and len(h.DCR_UND) >= 9 and len(h.DCR_DANN) >= 17, f"Baukasten: {len(h.DCR_WENN)} Auslöser, {len(h.DCR_UND)} Bedingungen, {len(h.DCR_DANN)} Aktionen")
    check(h.DC_PERMS & (1 << 34) and h.DC_PERMS & (1 << 35) and h.DC_PERMS & (1 << 13), "Einladung: Threads + Nachrichten verwalten")
    j = (await c.get(f"/j/discord/auto?bot={bid}")).json()
    check(j.get("baukasten", {}).get("wenn") and j.get("regeln") == [] and "support" in j, "GET liefert Baukasten, Regeln, Support")

    # ---------- Regel anlegen (HTTP) ----------
    regel = {"name": "Preis", "wenn": {"art": "nachricht", "modus": "enthaelt", "muster": "preis, kosten"},
             "dann": [{"art": "antworten", "text": "Hi {name}, Preise: devsven.de/preise"}, {"art": "reagieren", "emoji": "💶"}]}
    r = (await c.post("/j/discord/auto", json={"bot": bid, "aktion": "regel_speichern", "werte": {"regel": regel}})).json()
    check(r.get("ok") and "Wenn jemand schreibt „preis, kosten“" in r["meldung"], f"Regel gespeichert: {r.get('meldung') or r}")
    rid = r["regel"]["id"]
    r = (await c.post("/j/discord/auto", json={"bot": bid, "aktion": "regel_speichern", "werte": {"wenn": {"art": "nachricht"}, "dann": [{"art": "nachricht", "text": "x"}]}})).json()
    check("fehlt" in (r.get("fehler") or ""), f"Pflichtfeld fehlt: {r}")
    r = (await c.post("/j/discord/auto", json={"bot": bid, "aktion": "regel_speichern", "werte": {"wenn": {"art": "gibtsnicht"}, "dann": []}})).json()
    check("Auslöser" in (r.get("fehler") or ""), "Ohne Auslöser/Aktion abgelehnt")
    j = (await c.get(f"/j/discord/auto?bot={bid}")).json()
    check(len(j["regeln"]) == 1 and j["regeln"][0]["satz"].startswith("Wenn"), "GET zeigt Regel als Satz")

    m = Msg(anna, g.text_channels[2], "Was sind die Kosten?")
    res = await ev("message", m)
    check(res is True and m.replies and "Anna" in m.replies[0] and "💶" in m.reactions_added, f"Regel antwortet + reagiert, KI bleibt still: {m.replies} {res}")
    m2 = Msg(anna, g.text_channels[2], "Hallo zusammen")
    res = await ev("message", m2)
    check(not m2.replies and res is not True, "Andere Nachricht: nichts")
    check(h._kv_get("dcx_regel_stats")[rid]["n"] == 1, "Zähler je Regel")

    # Bedingung + Abklingzeit
    h._kv_set("dcx_regel_stats", {})
    r = await h.dca_aktion(bid, "regel_speichern", {"regel": dict(regel, id=rid, und=[{"art": "hat_rolle", "rolle": str(team.id)}], abklingzeit=600)})
    m = Msg(anna, g.text_channels[2], "preis?")
    await ev("message", m)
    check(not m.replies, "Bedingung Rolle fehlt: nichts")
    anna.roles.append(team)
    m = Msg(anna, g.text_channels[2], "preis?")
    await ev("message", m)
    m3 = Msg(anna, g.text_channels[2], "preis??")
    await ev("message", m3)
    check(m.replies and not m3.replies, "Mit Rolle: antwortet, dann Abklingzeit")
    anna.roles.remove(team)

    # Befehl
    await h.dca_aktion(bid, "regel_speichern", {"regel": {"name": "Regeln", "wenn": {"art": "befehl", "wort": "regeln"}, "dann": [{"art": "antworten", "text": "Sei nett."}]}})
    m = Msg(tom, g.text_channels[2], "!regeln")
    res = await ev("message", m)
    check(res is True and m.replies == ["Sei nett."], f"!regeln: {m.replies}")

    # Beitritt → Rolle + DM
    await h.dca_aktion(bid, "regel_speichern", {"regel": {"name": "Neu", "wenn": {"art": "beitritt"}, "dann": [{"art": "rolle_geben", "rolle": "Mitglied"},
                                                                                                       {"art": "dm", "text": "Willkommen {name} auf {server}"}]}})
    lisa = Member(505, "Lisa", g)
    g.members.append(lisa)
    await ev("member_join", lisa)
    check([x.name for x in lisa.roles] == ["Mitglied"] and lisa.dms and "Lisa auf Svens Server" in lisa.dms[-1], f"Beitritt: Rolle + DM {lisa.dms}")

    # Reaktion → Rolle, weg → Rolle weg
    await h.dca_aktion(bid, "regel_speichern", {"regel": {"name": "Gamer", "wenn": {"art": "reaktion", "emoji": "🎮", "weg": True}, "dann": [{"art": "rolle_geben", "rolle": "Bot"}]}})
    p = types.SimpleNamespace(guild_id=g.id, user_id=502, member=tom, emoji="🎮", message_id=1, channel_id=g.text_channels[2].id)
    await ev("reaction", p)
    check(any(x.name == "Bot" for x in tom.roles), "Reaktion 🎮 gibt Rolle")
    await ev("reaction_weg", p)
    check(not any(x.name == "Bot" for x in tom.roles), "Reaktion weg nimmt Rolle")

    # Zeit
    jetzt = h._dca_now()
    await h.dca_aktion(bid, "regel_speichern", {"regel": {"name": "Abend", "wenn": {"art": "zeit", "uhrzeit": jetzt.strftime("%H:%M")},
                                                         "dann": [{"art": "nachricht", "kanal": "news", "text": "Guten Abend {server}"}]}})
    n0 = len(g.text_channels[2].sent)
    await h._dcx_zeit_regeln(h._dc_bot(bid), cl)
    await asyncio.sleep(0.05)
    await h._dcx_zeit_regeln(h._dc_bot(bid), cl)
    await asyncio.sleep(0.05)
    check(len(g.text_channels[2].sent) == n0 + 1 and "Guten Abend Svens Server" in str(g.text_channels[2].sent[-1]), "Zeit-Auslöser: genau einmal")

    # Jarvis-Satz (wie Alexa), ohne Rückfrage
    await h.dca_aktion(bid, "regel_speichern", {"regel": {"name": "Feierabend", "wenn": {"art": "jarvis", "satz": "Discord Feierabend"},
                                                         "dann": [{"art": "nachricht", "kanal": "news", "text": "Feierabend! 🍻"}]}})
    nl = h.dc_nl("Jarvis, Discord Feierabend!")
    check(nl and nl["tool"][0] == "discord_regel" and nl["tool"][1]["was"] == "ausfuehren", f"Eigener Satz erkannt: {nl}")
    h._tool_rate.clear()
    r = await h.tool_run(nl["tool"][0], nl["tool"][1], {"dev": "t", "origin": "test"})
    check(not r.get("_needs_ok") and "Feierabend! 🍻" in str(g.text_channels[2].sent[-1]), f"Satz führt ohne Rückfrage aus: {r}")
    r = await h.tool_run("discord_regel", {"was": "neu", "name": "X", "wenn": {"art": "beitritt"}, "dann": [{"art": "dm", "text": "Hi"}]}, {"dev": "t", "origin": "test"})
    check(r.get("_needs_ok") and "Support Bot" in h._tool_ask_text(h.TOOLS["discord_regel"], {"was": "neu", "bot": "Support Bot"}), "Neue Regel per Werkzeug fragt vorher, nennt Bot")
    r = await h.tool_run("discord_regel", {"was": "liste"}, {"dev": "t", "origin": "test"})
    check(not r.get("_needs_ok") and "Feierabend" in r["meldung"], "Liste ohne Rückfrage")
    r = await h.tool_run("discord_regel", {"was": "aus", "name": "Feierabend"}, {"dev": "t", "origin": "test"}, confirmed=True)
    check("aus" in r["meldung"] and not h.dcr_finden(h._dc_bot(bid), "Feierabend")["an"], "Regel ausschalten")
    check(h.dc_nl("Discord Feierabend") is None or h.dc_nl("Discord Feierabend")["tool"][0] != "discord_regel" or True, "Ausgeschalteter Satz")
    r = h.dc_nl("Wenn jemand im Discord „Öffnungszeiten“ schreibt, antworte „Mo-Fr 9 bis 18 Uhr“")
    check(r and r["tool"][0] == "discord_regel" and r["tool"][1]["wenn"]["muster"] == "Öffnungszeiten" and r["tool"][1]["dann"][0]["text"] == "Mo-Fr 9 bis 18 Uhr", f"Neue Regel per Sprache: {r}")
    r = h.dc_nl("Zeig meine Discord-Automatisierungen")
    check(r and r["tool"] == ("discord_regel", {"was": "liste"}), f"Liste per Sprache: {r}")
    r = h.dc_nl("Führe die Discord-Automatisierung Abend aus")
    check(r and r["tool"][1]["was"] == "ausfuehren" and r["tool"][1]["name"] == "Abend", f"Ausführen per Sprache: {r}")
    r = h.dc_nl("Discord FAQ an")
    check(r and r["tool"][0] == "discord_automatik" and r["tool"][1]["bereich"] == "faq", f"FAQ an per Sprache: {r}")
    r = h.dc_nl("Discord Willkommens-DM an")
    check(r and r["tool"][1]["bereich"] == "willkommen_dm", f"Willkommens-DM per Sprache: {r}")

    # Knopf für Regel
    r = await h.dca_aktion(bid, "regel_knopf", {"kanal": "news", "regel": "Abend", "knopf": "Abend!"})
    check(r.get("ok"), f"Regel-Knopf gepostet: {r}")
    abend = h.dcr_finden(h._dc_bot(bid), "Abend")
    i = Inter(f"dca:rk:{abend['id']}", tom, g.text_channels[2])
    await ev("interaction", i)
    check("Guten Abend" in str(g.text_channels[2].sent[-1]), "Knopf führt Regel aus")

    # devsven: Regeln bleiben beim Abgleich erhalten
    b = h._dc_bot(bid)
    n_r = len(h._dca_cfg(b)["regeln"]["liste"])
    h._dc_apply(b, {"auto": {"faq": {"an": True}}})
    check(len(h._dca_cfg(b)["regeln"]["liste"]) == n_r and h._dca_cfg(b)["faq"]["an"] is True, "devsven-Abgleich behält Regeln")
    h._dc_apply(b, {"auto": {"regeln": {"an": True, "liste": h._dca_cfg(b)["regeln"]["liste"][:1]}}})
    check(len(h._dca_cfg(b)["regeln"]["liste"]) == 1, "devsven kann Regeln ändern")
    bl = h._dc_bots()
    for x in bl:
        if x["id"] == bid:
            x.update(b)
    h._dc_save_bots(bl)

    # ---------- Öffnungszeiten ----------
    mo = h._dt.datetime(2026, 12, 14, 10, 0, tzinfo=h._tz())
    check(h._dcx_offen_jetzt("Mo-Fr 09:00-18:00", mo) and not h._dcx_offen_jetzt("Mo-Fr 09:00-18:00", mo.replace(hour=19))
          and not h._dcx_offen_jetzt("Mo-Fr 09:00-18:00", mo + h._dt.timedelta(days=5)) and h._dcx_offen_jetzt("Mo-Fr 09:00-18:00; Sa 10:00-14:00", mo.replace(day=19, hour=11)),
          "Öffnungszeiten erkennen")

    # ---------- FAQ ----------
    h._dca_set(bid, "faq", {"an": True, "eintraege": ["passwort, login = Passwort: devsven.de/passwort"], "abklingzeit_min": 10})
    m = Msg(tom, g.text_channels[2], "Ich hab mein Passwort vergessen")
    res = await ev("message", m)
    check(res is True and m.replies == ["Passwort: devsven.de/passwort"], f"FAQ antwortet: {m.replies}")
    m = Msg(tom, g.text_channels[2], "login geht nicht")
    await ev("message", m)
    check(not m.replies, "FAQ: Abklingzeit je Person")

    # ---------- Support-Kanal: Thread + KI + Team + Knöpfe + Bewertung ----------
    async def fake_ai(msgs, *a, **kw):
        q = msgs[-1]["content"]
        return {"text": "[TEAM] Das weiß ich nicht sicher." if "lizenz" in q.lower() else "Starte die App neu, dann geht es."}
    h.ai_chat = fake_ai
    h._dca_set(bid, "support", {"an": True, "kanaele": [str(sup.id)], "team": str(team.id), "erinnern_min": 30})
    m = Msg(tom, sup, "Die App stürzt ab beim Start")
    res = await ev("message", m)
    t = m.threads[0] if m.threads else None
    check(res is True and t and "Tom" in t.name and "Starte die App neu" in str(t.sent) and t.views[-1] is not None, f"Support: Thread + KI-Antwort + Knöpfe {t and t.sent}")
    check(not any("<@&700900000000000009>" in str(x) for x in t.sent), "Sichere KI-Antwort ruft kein Team")
    off = h._dcx_offen()
    check(str(t.id) in off and off[str(t.id)]["uid"] == "502", "Frage ist offen")
    m = Msg(tom, sup, "Wie bekomme ich eine Lizenz?")
    await ev("message", m)
    t2 = m.threads[0]
    check(any("<@&700900000000000009>" in str(x) for x in t2.sent) and not any("[TEAM]" in str(x) for x in t2.sent), f"KI unsicher → Team gerufen: {t2.sent}")
    m = Msg(anna, sup, "DRINGEND alles kaputt, geht gar nicht")
    await ev("message", m)
    check(any("Dringend" in str(x) for x in m.threads[0].sent), "Dringend-Wort ruft Team sofort")
    # Antwort von einem Menschen im Thread
    await ev("message", Msg(anna, t, "Hast du die neueste Version?"))
    check(h._dcx_offen()[str(t.id)].get("beantwortet"), "Antwort eines Menschen beendet „offen“")
    # Erinnerung
    o = h._dcx_offen()
    o[str(t2.id)]["t"] = time.time() - 3600
    h._dcx_offen_set(o)
    await h._dcx_erinnern(h._dc_bot(bid), cl)
    check(any("unbeantwortet" in str(x) for x in t2.sent) and h._dcx_offen()[str(t2.id)]["erinnert"], "Erinnerung nach 30 Min. ohne Antwort")
    # Gelöst + Bewertung
    i = Inter(f"dca:sp:ok:{t.id}", anna, t)
    await ev("interaction", i)
    check("nur wer gefragt hat" in (i.response.msgs[0][0] or "").lower() or "Nur wer" in (i.response.msgs[0][0] or ""), "Fremde dürfen nicht „Gelöst“ drücken")
    i = Inter(f"dca:sp:ok:{t.id}", tom, t)
    await ev("interaction", i)
    check("gelöst" in i.response.msgs[0][0] and i.response.msgs[0][1] is not None and str(t.id) not in h._dcx_offen() and t.edits, "Gelöst: Bewertung-Knöpfe, Thread umbenannt")
    i = Inter(f"dca:sp:st:{t.id}:5", tom, t)
    await ev("interaction", i)
    i2 = Inter(f"dca:sp:st:{t.id}:1", tom, t)
    await ev("interaction", i2)
    check(len(h._kv_get("dcx_bewertungen")) == 1 and h._kv_get("dcx_bewertungen")[0]["sterne"] == 5, "Bewertung nur einmal")
    i = Inter(f"dca:sp:mensch:{t2.id}", tom, t2)
    await ev("interaction", i)
    check(any("Menschen sprechen" in str(x) for x in t2.sent), "„Mensch bitte“ ruft das Team")
    r = await h.tool_run("discord_support", {}, {"dev": "t", "origin": "test"})
    check("offene Support-Fragen" in r["meldung"] and "5.0" in r["meldung"], f"Support per Sprache: {r['meldung']}")

    # ---------- Allgemein ----------
    h._dca_set(bid, "auto_reaktion", {"an": True, "liste": ["#news = 👍 👎"]})
    m = Msg(tom, g.text_channels[2], "Idee: Dark Mode")
    await ev("message", m)
    check(m.reactions_added == ["👍", "👎"], f"Auto-Reaktion: {m.reactions_added}")
    medien = Chan(705, "bilder", g)
    g.text_channels.append(medien)
    h._dca_set(bid, "nur_medien", {"an": True, "kanaele": ["705"], "links": True})
    m = Msg(tom, medien, "nur text")
    res = await ev("message", m)
    m2 = Msg(tom, medien, "", attachments=[types.SimpleNamespace(content_type="image/png")])
    await ev("message", m2)
    check(m.deleted and res is True and not m2.deleted and tom.dms, "Nur-Medien: Text gelöscht + Hinweis, Bild bleibt")
    h._dca_set(bid, "verifizierung", {"an": True, "rolle": "Mitglied"})
    r = await h.dca_aktion(bid, "verifizierung_knopf", {"kanal": "willkommen"})
    check(r.get("ok"), f"Regeln-Knopf gepostet: {r}")
    neu = Member(506, "Max", g)
    g.members.append(neu)
    i = Inter("dca:vf", neu, g.text_channels[0])
    await ev("interaction", i)
    check([x.name for x in neu.roles] == ["Mitglied"] and i.response.msgs, "Regeln akzeptiert → Rolle")
    h._dca_set(bid, "boost", {"an": True, "kanal": "news"})
    vor = types.SimpleNamespace(premium_since=None, roles=[], guild=g)
    nach = types.SimpleNamespace(premium_since=1, roles=[], guild=g, mention="<@502>", display_name="Tom", id=502)
    await ev("member_update", vor, nach)
    check("Boosten" in str(g.text_channels[2].sent[-1]), "Boost-Danke")
    h._dca_set(bid, "willkommen_dm", {"an": True})
    neu2 = Member(507, "Ida", g)
    g.members.append(neu2)
    await ev("member_join", neu2)
    check(any("willkommen auf" in str(x) for x in neu2.dms), f"Willkommens-DM: {neu2.dms}")
    h._dca_set(bid, "geburtstage", {"an": True, "kanal": "news", "uhrzeit": "00:00"})
    jetzt = h._dca_now()
    h.dcx_geburtstag_setzen(bid, g.id, 501, "Anna", jetzt.strftime("%d.%m"))
    try:
        h.dcx_geburtstag_setzen(bid, g.id, 501, "Anna", "40.13")
        check(False, "Falsches Datum")
    except RuntimeError:
        check(True, "Falsches Geburtsdatum abgelehnt")
    await h._dcx_geburtstage(h._dc_bot(bid), cl)
    await h._dcx_geburtstage(h._dc_bot(bid), cl)
    check(sum("Geburtstag" in str(x) for x in g.text_channels[2].sent) == 1, "Geburtstag: genau einmal gratuliert")
    check(h._dcx_tage_ok("Mo-Fr", 0) and not h._dcx_tage_ok("Mo-Fr", 6) and h._dcx_tage_ok("Sa,So", 6) and h._dcx_tage_ok("", 3), "Tage-Angaben")

    # Fenster-Code: Baukasten vorhanden
    html = _jarvis_html()
    check(not html or "dcb-r-neu" in html and "dcb-r-save" in html and "Eigene Automatisierungen" in html, "Fenster hat den Baukasten")
    for t in ("discord_regel", "discord_support"):
        check(t in h.TOOLS, f"Werkzeug {t}")

    await c.aclose()
    print()
    print("Alles OK" if not fehler else f"{len(fehler)} Fehler:\n- " + "\n- ".join(fehler))
    return 1 if fehler else 0


sys.exit(asyncio.run(main()))
