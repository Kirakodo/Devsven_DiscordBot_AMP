"""Discord-Automatik (Paket 3): Einstellungen (Formular, Typen, Speichern), Willkommen + Auto-Rolle, Protokoll,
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
tmp = Path(tempfile.mkdtemp(prefix="hud-dca-"))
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


async def main():
    h._db_init()
    h._listen_init()
    h._dc_lib = lambda: FAKE_DISCORD
    tr = httpx.ASGITransport(app=h.app)
    c = httpx.AsyncClient(transport=tr, base_url="http://test")

    # ---------- Grundlagen ----------
    check(h.DC_PERMS & (1 << 40) and h.DC_PERMS & (1 << 1) and h.DC_PERMS & (1 << 2) and h.DC_PERMS & (1 << 33),
          "Einladungs-Rechte: Timeout, Kick, Bann, Events")
    ids = [f["id"] for f in h.DCA_FORM]
    for need in ("willkommen", "abschied", "auto_rolle", "log", "moderation", "ankuendigungen", "geplant", "events", "umfragen", "zaehler",
                 "auto_join", "jtc", "tickets", "rollen_sync", "erfolge", "jarvis_befehl", "level", "tagesfrage", "starboard"):
        check(need in ids, f"Bereich {need} im Formular")
    check(all(a.get("id") for a in h.DCA_AKTIONEN) and {"umfrage", "event", "automod", "rollen_knoepfe", "ticket_knopf"} <= {a["id"] for a in h.DCA_AKTIONEN},
          "Aktionen (Umfrage, Event, AutoMod, Rollen-Knöpfe, Ticket-Knopf)")
    std = h._dca_cfg({})
    check(std["moderation"]["an"] is True and std["moderation"]["stufen"] == ["3 = timeout 60", "5 = kick"] and std["willkommen"]["an"] is False,
          "Standardwerte (Moderation an, Rest aus)")
    zf = {"k": "x", "typ": "zahl", "min": 1, "max": 10, "std": 5}
    check(h._dca_wert(zf, "99") == 10 and h._dca_wert(zf, "abc") == 5, "Zahl wird begrenzt")
    check(h._dca_wert({"k": "a", "typ": "an"}, "ja") is True and h._dca_wert({"k": "a", "typ": "an"}, "aus") is False, "An/Aus aus Text")
    check(h._dca_wert({"k": "z", "typ": "zeit"}, "7.5") == "09:00" and h._dca_wert({"k": "z", "typ": "zeit"}, "7:05") == "07:05", "Uhrzeit")
    check(h._dca_wert({"k": "l", "typ": "liste"}, "a\n\n b ") == ["a", "b"], "Liste aus Zeilen")
    check(h._dca_sek("10m") == 600 and h._dca_sek("2h") == 7200 and h._dca_sek("1 tag") == 86400, f"Dauer: {h._dca_sek('10m')} {h._dca_sek('2h')} {h._dca_sek('1 tag')}")

    # ---------- Bot anlegen ----------
    async def fake_check(tok):
        return {"token": tok, "user_id": "900", "name": "JarvisBot", "avatar": "", "app_id": "900", "nachrichten_intent": True, "mitglieder_intent": False}
    h._dc_check_token = fake_check
    cl = Client()

    async def fake_start(bid):
        h._dc_run[bid] = {"status": "online", "client": cl, "fehler": ""}
        return {"ok": True, "meldung": "startet"}

    async def fake_stop(bid):
        h._dc_run[bid] = {"status": "aus"}
        return {"ok": True}
    h.dc_start, h.dc_stop = fake_start, fake_stop
    r = (await c.post("/j/discord", json={"aktion": "anlegen", "token": TOKEN, "name": "DJ Jarvis", "rolle": "beides"})).json()
    bid = r["bot"]["id"]
    check(r["bot"].get("mitglieder_intent") is False, "Bot kennt den Stand des Server Members Intent")
    g = cl.guilds[0]

    # ---------- Speichern über HTTP + Hinweise ----------
    r = (await c.post("/j/discord/auto", json={"bot": bid, "aktion": "speichern", "bereich": "willkommen", "werte": {"an": True, "kanal": "#willkommen"}})).json()
    check(r.get("ok") and r["auto"]["willkommen"]["an"] is True and r["auto"]["willkommen"]["kanal"] == "#willkommen", "Willkommen per HTTP gespeichert")
    r = (await c.post("/j/discord/auto", json={"bot": bid, "aktion": "speichern", "bereich": "gibtsnicht", "werte": {}})).json()
    check("Unbekannter Bereich" in (r.get("fehler") or ""), "Unbekannter Bereich wird abgelehnt")
    h._dca_set(bid, "auto_rolle", {"an": "ja", "menschen": "Mitglied", "bots": "Bot"})
    h._dca_set(bid, "log", {"an": True, "kanal": "mod-log"})
    hw = h._dca_hinweise(h._dc_bot(bid))
    intent = [x for x in hw if x["art"] == "intent"]
    check(intent and "Server Members Intent" in intent[0]["text"] and any(k.get("aktion") == "pruefen" for k in intent[0]["knoepfe"])
          and any("discord.com/developers" in (k.get("link") or "") for k in intent[0]["knoepfe"]), "Hinweis Intent aus + Knöpfe Portal / neu prüfen")
    rechte = [x for x in hw if x["art"] == "rechte"]
    check(rechte and "Rollen verwalten" in rechte[0]["text"] and "permissions=" in rechte[0]["knoepfe"][0]["link"], "Hinweis fehlende Rechte + Einladungs-Link")
    j = (await c.get(f"/j/discord/auto?bot={bid}")).json()
    check(j["auto"]["auto_rolle"]["menschen"] == "Mitglied" and j["form"] and j["hinweise"], "GET /j/discord/auto liefert Einstellungen, Formular, Hinweise")

    # neu prüfen: Intent jetzt an
    async def fake_check_an(tok):
        return dict(await fake_check(tok), mitglieder_intent=True)
    h._dc_check_token = fake_check_an
    r = (await c.post("/j/discord/auto", json={"bot": bid, "aktion": "pruefen_neustart"})).json()
    check(r.get("ok") and "an ✓" in r["meldung"] and h._dc_bot(bid)["mitglieder_intent"] is True, f"Neu prüfen übernimmt Intent: {r.get('meldung')}")
    check(not [x for x in h._dca_hinweise(h._dc_bot(bid)) if x["art"] == "intent"], "Intent-Hinweis danach weg")

    # ---------- Beitritt: Auto-Rolle + Willkommen + Protokoll ----------
    neu = Member(503, "Lisa", g)
    g.members.append(neu)
    await h._dca_ev(bid, "member_join", cl, neu)
    await asyncio.sleep(0.05)
    check([r.name for r in neu.roles] == ["Mitglied"], "Auto-Rolle für Menschen vergeben")
    check(any("<@503>" in str(s) and "Svens Server" in str(s) for s in g.text_channels[0].sent), f"Willkommen gepostet: {g.text_channels[0].sent}")
    check(any(isinstance(s, FakeEmbed) and "Lisa" in (s.description or "") for s in g.text_channels[1].sent), "Beitritt im Protokoll-Kanal")
    pl = h.dca_protokoll(bid, art="beitritt")
    check(len(pl) == 1 and pl[0]["wer"] == "Lisa" and "@Lisa" in pl[0]["text"] and "<@" not in pl[0]["text"], f"Beitritt im Jarvis-Protokoll, lesbar: {pl[0]['text'] if pl else ''}")
    bot_m = Member(504, "OtherBot", g, bot=True)
    await h._dca_ev(bid, "member_join", cl, bot_m)
    check([r.name for r in bot_m.roles] == ["Bot"] and len(g.text_channels[0].sent) == 1, "Bot bekommt Bot-Rolle, kein Willkommen")

    # ---------- Moderation + Verwarn-Stufen ----------
    b = h._dc_bot(bid)
    r = await h.dca_mod(b, g, "timeout", "Tom", "10m", "Spam")
    check(r.get("ok") and g.members[1].timeouts and g.members[1].timeouts[0].total_seconds() == 600 and g.members[1].dms, f"Timeout 10 Min + DM: {r}")
    for i in range(3):
        r = await h.dca_mod(b, g, "warn", "Anna", grund=f"Regel {i + 1}")
    check(r.get("anzahl") == 3 and g.members[0].timeouts and g.members[0].timeouts[-1].total_seconds() == 3600, f"3. Verwarnung -> Timeout 60 Min: {r.get('meldung')}")
    r = await h.dca_mod(b, g, "verwarnungen", "Anna")
    check(r.get("anzahl") == 3 and "Regel 3" in r["meldung"], "Verwarnungen anzeigen")
    r = await h.dca_mod(b, g, "kick", "900")
    check(r.get("fehler"), "Bot moderiert sich nicht selbst")
    r = await h.dca_mod(b, g, "kick", "Tom", grund="Test")
    check(r.get("ok") and g.members[1].kicked, "Kick")
    check(len(h.dca_protokoll(bid, art="moderation")) >= 5, "Moderation im Protokoll")

    # ---------- Geplante Nachrichten ----------
    now = dt.datetime(2026, 12, 18, 18, 0, 30, tzinfo=h._tz())
    check(h._dca_cron_ok("0 18 * * 5", now.replace(second=0)) and not h._dca_cron_ok("0 18 * * 1", now), "Cron: Freitag 18:00")
    check(h._dca_cron_ok("*/15 8-20 * * *", now.replace(minute=45)) and not h._dca_cron_ok("*/15 8-20 * * *", now.replace(minute=46)), "Cron mit Schritt + Bereich")
    e1 = {"an": True, "wiederholen": "nie", "wann": "18.12.2026 17:00"}
    check(h._dca_geplant_faellig(e1, now, 0) and not h._dca_geplant_faellig(e1, now, time.time()), "Einmalig: fällig, danach nicht mehr")
    e2 = {"an": True, "wiederholen": "taeglich", "wann": "01.12.2026 17:30"}
    slot = now.replace(hour=17, minute=30, second=0).timestamp()
    check(h._dca_geplant_faellig(e2, now, slot - 86400) and not h._dca_geplant_faellig(e2, now, slot + 1), "Täglich: einmal pro Tag")
    r = h.dca_geplant_neu(h._dc_bot(bid), {"kanal": "news", "text": "Wochenende!", "wiederholen": "cron", "cron": "0 18 * * 5"})
    check(r.get("ok") and len(h._dca_cfg(h._dc_bot(bid))["geplant"]["liste"]) == 1, f"Geplante Nachricht angelegt: {r}")
    r2 = h.dca_geplant_neu(h._dc_bot(bid), {"kanal": "news", "text": "x", "wiederholen": "cron", "cron": "0 18"})
    check(r2.get("fehler"), "Kaputter Cron wird abgelehnt")
    gid_ = h._dca_cfg(h._dc_bot(bid))["geplant"]["liste"][0]["id"]
    h._dca_set(bid, "geplant", {"an": True})
    h._dca_now = lambda: now.replace(second=0)
    await h._dca_geplant(h._dc_bot(bid), cl)
    check(any("Wochenende" in str(s) for s in g.text_channels[2].sent), "Geplante Nachricht gesendet")
    n_sent = len(g.text_channels[2].sent)
    await h._dca_geplant(h._dc_bot(bid), cl)
    check(len(g.text_channels[2].sent) == n_sent, "Nicht doppelt gesendet")
    r = h.dca_geplant_loeschen(h._dc_bot(bid), gid_)
    check(r.get("ok") and not h._dca_cfg(h._dc_bot(bid))["geplant"]["liste"], "Geplante Nachricht gelöscht")

    # ---------- Level ----------
    check(h._dca_lvl(0) == 0 and h._dca_lvl(100) >= 1 and h._dca_lvl(100000) > h._dca_lvl(1000), "Level wächst mit XP")
    h._dca_set(bid, "level", {"an": True, "rollen": ["1 = Mitglied"]})
    await h._dca_xp_add(h._dc_bot(bid), g, neu, 500)
    xs = h._kv_get("dca_xp", {})
    check(any(k.endswith(":503") and v["xp"] == 500 for k, v in xs.items()), "XP gespeichert")
    check("Lisa" in h.dca_rangliste_text(bid, g.id), "Rangliste nennt Lisa")

    # ---------- Status ----------
    st = h.dca_status()
    check("DJ Jarvis" in st["meldung"] and "Willkommen" in st["meldung"] and "Seit gestern" in st["meldung"], f"Discord Status: {st['meldung'][:200]}")

    # ---------- Abgleich mit devsven.de ----------
    h._dc_sync.pop("dca_t", None)
    h._dc_sync.pop("dca_form_t", None)
    h._dc_sync.pop("dca_info_t", None)
    h._kv_set("dca_gruppen_wunsch", [{"discord_id": "503", "benutzer": "lisa", "gruppe_id": "5", "t": time.time()}])
    raus = h._dca_sync_raus()
    check(raus["ereignisse"] and raus.get("auto_form") and "verwarnungen" in raus and raus["gruppen_wunsch"], "Raus: Ereignisse, Formular, Verwarnungen, Gruppen-Wünsche")
    check(TOKEN not in str(raus), "Kein Token im Abgleich")
    await h._dca_sync_rein({"neuigkeiten": [], "tickets_neu": [], "erfolge_neu": []}, raus)
    raus2 = h._dca_sync_raus()
    check(not raus2["ereignisse"] and "auto_form" not in raus2 and not raus2["gruppen_wunsch"], "Rein: nur Neues wird beim nächsten Mal geschickt")
    v = h._dc_view(h._dc_bot(bid))
    check("auto" in v and v["auto"]["willkommen"]["an"] is True and "auto_hinweise" in v, "Bot-Ansicht enthält Automatik + Hinweise")

    # devsven schaltet etwas um (über den normalen Bot-Abgleich)
    bl = h._dc_bots()
    x = next(x for x in bl if x["id"] == bid)
    h._dc_apply(x, {"auto": {"starboard": {"an": True, "kanal": "news", "anzahl": "4"}}})
    h._dc_save_bots(bl)
    check(h._dca_cfg(h._dc_bot(bid))["starboard"]["anzahl"] == 4, "Einstellung von devsven.de übernommen (geprüft)")
    check(h._dca_cfg(h._dc_bot(bid))["willkommen"]["an"] is True and h._dca_cfg(h._dc_bot(bid))["auto_rolle"]["menschen"] == "Mitglied", "Andere Bereiche bleiben dabei erhalten")

    # ---------- Rollen-Sync (Systembot) ----------
    kunde = Role(7003, "Kunde")
    g.roles.append(kunde)
    tom = g.members[1]
    h._kv_set("discord_dsv_links", [{"discord_id": "501", "benutzer": "anna", "gruppe_id": "5", "gruppe": "Kunden"},
                                    {"discord_id": "502", "benutzer": "tom", "gruppe_id": "3", "gruppe": "Gast"}])
    tom.roles.append(kunde)
    r = await h.dca_rollen_sync_jetzt(h._dc_bot(bid))
    check(r.get("fehler") and "Zuordnung" in r["fehler"], "Ohne Zuordnung: klare Meldung")
    h._dca_set(bid, "rollen_sync", {"an": True, "zuordnung": ["Kunden = Kunde"]})
    r = await h.dca_rollen_sync_jetzt(h._dc_bot(bid))
    check(r.get("gegeben") == 1 and r.get("genommen") == 1 and kunde in g.members[0].roles and kunde not in tom.roles, f"Sync: Anna bekommt Kunde, Tom verliert sie: {r.get('meldung')}")
    r = await h.dca_rollen_sync_jetzt(h._dc_bot(bid))
    check(r.get("gegeben") == 0 and r.get("genommen") == 0, "Zweiter Lauf ändert nichts")
    h._tool_rate.clear()
    r = await h.tool_run("discord_rollen_sync", {"bot": "DJ Jarvis"}, {"dev": "t", "origin": "test"})
    check(r.get("_needs_ok"), f"Rollen-Sync per Werkzeug fragt vorher {r}")
    r = await h.tool_run("discord_rollen_sync", {"bot": "DJ Jarvis"}, {"dev": "t", "origin": "test"}, confirmed=True)
    check("Kunden = Kunde" in (r.get("meldung") or ""), f"Rollen-Sync per Werkzeug: {r.get('meldung')}")
    r = h.dc_nl("Synchronisiere die Gruppen und Rollen mit dem Systembot")
    check(r and r["tool"][0] == "discord_rollen_sync" and r["tool"][1].get("bot", "").lower().startswith("system"), f"Sprache Rollen-Sync Systembot: {r}")

    # ---------- Temporäre Rolle, Gewinnspiel, Wünsche ----------
    h._kv_set("dca_temp_rollen", [{"bid": bid, "gid": str(g.id), "uid": "501", "rid": str(kunde.id), "bis": time.time() - 1, "name": "Anna", "rolle": "Kunde"}])
    await h._dca_temp_rollen(h._dc_bot(bid), cl)
    check(kunde not in g.members[0].roles and not h._kv_get("dca_temp_rollen"), "Temporäre Rolle läuft ab")
    r = await h.dca_aktion(bid, "gewinnspiel", {"kanal": "news", "preis": "Steam-Key", "ende": "31.12.2026 18:00", "gewinner": 1})
    check(r.get("ok") and "DJ Jarvis · Svens Server · #news" in r["meldung"], f"Gewinnspiel + Bot/Server/Kanal in der Meldung: {r.get('meldung')}")
    gw = h._kv_get("dca_gewinnspiele")[-1]
    gw["teilnehmer"], gw["ende"] = ["501", "502"], time.time() - 1
    h._kv_set("dca_gewinnspiele", [gw])
    await h._dca_gewinnspiele(h._dc_bot(bid), cl)
    check(any("Gewonnen" in str(x) for x in g.text_channels[2].sent) and h._kv_get("dca_gewinnspiele")[-1]["offen"] is False, "Gewinnspiel ausgelost")
    h._tool_rate.clear()
    r = await h.tool_run("discord_wunsch", {"text": "Gewinnspiele mit Bedingungen"}, {"dev": "t", "origin": "test"})
    check("Kann ich noch nicht" in r["meldung"] and h._kv_get("discord_wuensche"), "Wunsch auf Liste „Discord-Wünsche“")
    r = await h.tool_run("discord_planen", {"was": "liste"}, {"dev": "t", "origin": "test"})
    check(not r.get("_needs_ok"), "Nur Anzeigen fragt nicht")
    r = await h.tool_run("discord_automatik", {"bereich": "willkommen", "an": "aus"}, {"dev": "t", "origin": "test"})
    check(r.get("_needs_ok"), "Ändern fragt vorher (Ja/Nein)")
    r = await h.dca_aktion(bid, "slowmode", {"kanal": "news", "sekunden": 0})
    check("[DJ Jarvis · Svens Server · #news]" in (r.get("meldung") or r.get("fehler") or ""), f"Meldung nennt Bot, Server, Kanal: {r}")
    check("DJ Jarvis" in h._tool_ask_text(h.TOOLS["discord_nachricht"], {"text": "Hi", "kanal": "news", "bot": "DJ Jarvis"}), "Rückfrage nennt Bot und Kanal")

    # ---------- Sprache ohne Fenster ----------
    nl = h.dc_nl
    check(nl("Discord Status")["tool"][0] == "discord_status", "„Discord Status“")
    r = nl("Gib Tom einen Timeout für 10 Minuten im Discord, Grund: Spam")
    check(r and r["tool"][0] == "discord_moderieren" and r["tool"][1]["aktion"] == "timeout" and r["tool"][1]["nutzer"] == "Tom", f"Timeout per Sprache: {r}")
    r = nl("Verwarne Anna im Discord wegen Beleidigung")
    check(r and r["tool"][1]["aktion"] == "warn" and r["tool"][1]["nutzer"] == "Anna", f"Verwarnen per Sprache: {r}")
    r = nl("Kick Tom im Discord")
    check(r and r["tool"][0] == "discord_kick_ban", f"Kick per Sprache (fragt nach): {r}")
    r = nl("Discord Willkommen aus")
    check(r and r["tool"] == ("discord_automatik", {"bereich": "willkommen", "an": "aus"}), f"Willkommen aus per Sprache: {r}")
    r = nl("Was ist heute auf dem Discord passiert?")
    check(r and r["tool"][0] == "discord_protokoll", f"Protokoll per Sprache: {r}")
    r = nl("Umfrage im Discord in #news: Pizza oder Döner? Pizza, Döner")
    check(r and r["tool"][0] == "discord_umfrage" and r["tool"][1]["antworten"] == ["Pizza", "Döner"], f"Umfrage per Sprache: {r}")
    check(nl("Mach das Licht aus") is None, "Fremde Sätze bleiben unberührt")
    for satz in ("Gleiche devsven-Gruppen mit Discord-Rollen ab", "Discord Rollen synchronisieren"):
        r = nl(satz)
        check(r and r["tool"][0] == "discord_rollen_sync", f"„{satz}“ -> {r}")
    check(nl("Spiel Get Lucky im Discord") is not None and nl("Spiel Get Lucky im Discord")["tool"][0] != "discord_status", "Musik-Sätze gehen weiter")
    check(h.TOOLS["discord_kick_ban"]["risk"] == "kritisch" and h._tool_policy("discord_kick_ban", "kritisch") == "fragen", "Kick/Bann nur mit Rückfrage")
    for t in ("discord_status", "discord_automatik", "discord_moderieren", "discord_automod", "discord_protokoll", "discord_planen", "discord_event",
              "discord_umfrage", "discord_tickets", "discord_rollen_knoepfe", "discord_rangliste", "discord_mitglieder", "discord_tagesfrage"):
        check(t in h.TOOLS, f"Werkzeug {t}")

    await c.aclose()
    print()
    print("Alles OK" if not fehler else f"{len(fehler)} Fehler:\n- " + "\n- ".join(fehler))
    return 1 if fehler else 0


sys.exit(asyncio.run(main()))
