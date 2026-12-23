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


class Rolle:
    def __init__(self, i, name, managed, booster, std, rechte):
        self.id, self.name, self.managed, self.permissions = i, name, managed, NS(**{k: True for k in rechte})
        self.is_default, self.is_premium_subscriber = (lambda: std), (lambda: booster)

    def __lt__(self, o):  # wie Discord: Reihenfolge auf dem Server
        return self.id < o.id


def rolle(i, name, managed=False, booster=False, std=False, rechte=()):
    return Rolle(i, name, managed, booster, std, rechte)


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
    chef, hoch = rolle(5, "Chef", rechte=("administrator",)), rolle(99, "Ganz oben")
    ich = NS(guild_permissions=NS(manage_roles=True), top_role=rolle(50, "Bot"))
    g = NS(id=9, name="Devsven", roles=[alle, vip, boost, bot, chef, hoch], get_member=mitglieder.get, fetch_member=fetch, me=ich)
    b._kv_set("discord_dsv_links", [{"discord_id": str(100000000000000000 + n)} for n in (1, 2, 3)])
    b._dc_bots = lambda: [{"id": "x"}]
    b._dc_status = lambda i: "online"
    b._dc_run["x"] = {"client": NS(guilds=[g], intents=NS(members=True))}

    check(not b._dcm.get("bereit"), "vor dem ersten Lesen nichts melden")
    await b.dcm_rollen_lesen()
    m = b._dcm["mitglieder"]
    check(m.get("100000000000000001") == ["2", "3"], f"Rollen des Mitglieds ohne @everyone: {m}")
    check(m.get("100000000000000002") == [], "nicht auf dem Server (404) = keine Rollen")
    check("100000000000000003" not in m, "Discord-Fehler = Konto nicht melden statt Rang wegnehmen")
    check(b._dcm["weg"] == ["100000000000000002"], "„nicht auf dem Server“ wird getrennt gemeldet")
    check({r["name"]: r["gebbar"] for r in b._dcm["rollen"]} == {"Chef": False, "Ganz oben": False, "Server Booster": False, "VIP": True},
          f"nur ungefährliche Rollen unter dem Bot sind vergebbar: {b._dcm['rollen']}")
    check([r["name"] for r in b._dcm["rollen"]] == ["Chef", "Ganz oben", "Server Booster", "VIP"], "Auswahl enthält Booster, aber keine Bot-Rollen")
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

    # ---- Rang im Spiel → Rolle in Discord ----
    mod = rolle(6, "Mod")
    g.roles.append(mod)
    taten = []

    class M:
        display_name = "Lena"

        def __init__(self, rollen):
            self.roles = rollen

        async def add_roles(self, r, reason=""):
            taten.append(("+", r.name))
            self.roles.append(r)

        async def remove_roles(self, r, reason=""):
            taten.append(("-", r.name))
            self.roles.remove(r)
    lena = M([alle, vip])

    async def holen(i):
        if i != 100000000000000009:
            raise Weg(404)
        return lena
    g.get_member, g.fetch_member = (lambda i: None), holen
    L = "100000000000000009"
    await b._dca_sync_rein({"mc_konten": [L], "mc_soll": {L: {"geben": ["5", "99", "6"], "nehmen": ["2"]}}}, {})
    check(taten == [("-", "VIP"), ("+", "Mod")], f"gibt die erste erlaubte Rolle, nimmt die alte: {taten}")
    check(b._dcm["mitglieder"].get(L) == ["6"], "wird ohne devsven-Konto beobachtet und gleich neu gelesen")
    await b._dca_sync_rein({"mc_konten": [L], "mc_soll": {L: {"geben": ["6"], "nehmen": ["2"]}}}, {})
    check(len(taten) == 2, "derselbe Auftrag noch einmal ändert nichts")
    await b.dcm_soll({L: {"geben": ["5"]}, "x": {}, "100000000000000002": {"geben": ["6"]}})
    check(len(taten) == 2, "Admin-Rolle und fremde Leute: nichts")
    await b._dca_sync_rein({}, {})
    check(b._kv_get("discord_mc_konten", []) == [L], "ältere Webseite ohne mc_konten: Liste bleibt")
    ich.guild_permissions.manage_roles = False
    await b.dcm_soll({L: {"nehmen": ["6"]}})
    check(len(taten) == 2, "ohne „Rollen verwalten“ kein Versuch")

    # ---- /minecraft ----
    rufe = []

    async def dsv(aktion, **kw):
        rufe.append((aktion, kw))
        if kw.get("code") == "FALSCH":
            raise b.DsvError("Code unbekannt oder abgelaufen.")
        return {"ok": True, "name": "Len_a" if aktion != "mc_stand" else "", "rang": "VIP"}
    b._dc_dsv = dsv
    t = await b.dcm_verbinden(7, "Lena", "abcd-2345")
    check(rufe[-1][0] == "mc_verbinden" and rufe[-1][1]["code"] == "ABCD2345" and "Len\\_a" in t, f"Code mit Strich, Name ohne Formatierung: {t}")
    check((await b.dcm_code_name(7, "falsch"))[1].startswith("Das ging nicht"), "falscher Code: Fehlertext")
    check("Getrennt" in await b.dcm_trennen(7), "trennen")

    try:
        import discord
        from discord import app_commands
    except ImportError:
        print("     (discord.py fehlt, Befehle nicht geprüft)")
        return
    for typ, alle_bots, soll in (("system", ["system"], True), ("musik", ["musik", "system"], False), ("musik", ["musik"], True), ("fragen", ["fragen", "system", "musik"], True)):
        b._dc_bots = lambda alle_bots=alle_bots: [{"id": r, "rolle": r} for r in alle_bots]
        b._dc_bot = lambda i, typ=typ: {"id": i, "rolle": typ}
        b.discord, b.app_commands = discord, app_commands
        cl = discord.Client(intents=discord.Intents.default())
        cl.tree = app_commands.CommandTree(cl)
        b._dca_commands(cl, typ, discord, app_commands)
        namen = {c.name for c in cl.tree.get_commands()}
        check(({"minecraft", "minecraft-trennen"} <= namen) == soll, f"/minecraft beim {typ}-Bot (von {alle_bots}): {soll}")

    befehl = None
    gesendet = []

    class Antwort:
        async def defer(self, **kw):
            pass

        async def edit_message(self, **kw):
            gesendet.append(kw)

    async def senden(content, **kw):
        gesendet.append({"content": content, **kw})

    async def aendern(**kw):
        gesendet.append(kw)
    befehl = cl.tree.get_command("minecraft")
    inter = NS(response=Antwort(), followup=NS(send=senden), user=NS(id=7, display_name="Lena"), edit_original_response=aendern)
    n = len(rufe)
    await befehl.callback(inter, "ABCD-2345")
    check("Gehört dir" in gesendet[-1]["content"] and [r[0] for r in rufe[n:]] == ["mc_code"], "fragt zuerst nach, verbindet noch nicht")
    await gesendet[-1]["view"].children[0].callback(inter)
    check(rufe[-1][0] == "mc_verbinden" and "Verbunden" in gesendet[-1]["content"], "nach dem Klick verbunden")


    # ---- /minecraft als normale Nachricht (Direktnachricht, eingefügter Text) ----
    antworten, vorher = [], []

    async def alt(b_, cl_, msg):
        vorher.append(msg.content)
    b._dcm_prev_msg = alt
    ich2 = NS(id=77)
    cl2 = NS(user=ich2, tree=cl.tree)

    def nachricht(i, text, dm=True, wer=7):
        async def reply(content=None, **kw):
            antworten.append({"content": content, **kw})
        return NS(id=i, content=text, author=NS(id=wer, bot=False, display_name="Lena"), guild=None if dm else NS(id=1, owner_id=1), mentions=[],
                  channel=NS(id=5), reply=reply)
    ev = b._DCA_EV["message"]
    bot = {"id": "support", "rolle": "fragen", "frage_kanaele": []}
    n = len(rufe)
    check(await ev(bot, cl2, nachricht(1, "/minecraft ABCD-2345")) is True and "Gehört dir" in antworten[-1]["content"], "Direktnachricht /minecraft CODE: Rückfrage statt KI")
    knopf = antworten[-1]["view"].children[0]
    sagt = []

    async def sag(t, **kw):
        sagt.append(t)
    await knopf.callback(NS(user=NS(id=8), response=NS(send_message=sag)))
    check(sagt and [r[0] for r in rufe[n:]] == ["mc_code"], "fremde Person kann den Knopf nicht drücken")
    await knopf.callback(NS(user=NS(id=7), response=Antwort(), edit_original_response=aendern))
    check(rufe[-1][0] == "mc_verbinden" and rufe[-1][1]["code"] == "ABCD2345", "eigener Klick verbindet")
    for i, (text, code) in enumerate((("`/minecraft abcd-2345`", "ABCD2345"), ("/minecraft code: ABCD-2345", "ABCD2345"), ("<@77> /minecraft ABCD2345", "ABCD2345"))):
        await ev(bot, cl2, nachricht(10 + i, text, dm=False))
        check(rufe[-1] == ("mc_code", {"code": code, "discord_id": "7"}), f"erkannt: {text}")
    n = len(antworten)
    check(await ev(bot, cl2, nachricht(12, "/minecraft ABCD2345", dm=False)) is True and len(antworten) == n, "zweiter Bot antwortet nicht doppelt")
    await ev(bot, cl2, nachricht(20, "/minecraft"))
    check("/verbinden" in antworten[-1]["content"], "ohne Code: Anleitung")
    await ev(bot, cl2, nachricht(21, "/minecraft-trennen"))
    check("Getrennt" in antworten[-1]["content"], "trennen als Nachricht")
    check(vorher == [], "nichts davon geht an KI oder Minecraft-Chat")
    check(await ev(bot, cl2, nachricht(22, "/geburtstag 24.12")) is True and "keine Frage" in antworten[-1]["content"], "anderer Befehl als Text: Hinweis")
    n = len(antworten)
    check(await ev(bot, cl2, nachricht(23, "Wie geht /minecraft?")) is None and await ev(bot, cl2, nachricht(24, "/geburtstag 1.1", dm=False)) is None and len(antworten) == n,
          "echte Fragen und fremde Unterhaltungen bleiben unberührt")

    # ---- Owner und Bot-Gruppen ----
    leer = {"id": "x", "jarvis": True, "standard_gruppe": "o", "gruppen": [{"id": "o", "name": "Owner", "rechte": {}, "discord_rollen": ["6"]}]}
    b._dc_run["x"] = {"client": NS(guilds=[NS(id=1, owner_id=7)])}
    b._kv_set("discord_dsv_links", [{"discord_id": "9", "gruppe_id": "0"}, {"discord_id": "10", "gruppe_id": "5"}, {"discord_id": "11"}])
    srv = NS(id=1, owner_id=7)
    wer = {i: NS(id=i, guild=srv, roles=[mod]) for i in (7, 9, 10, 11)}
    check([b._dc_stufe(leer, wer[i], "fragen") for i in (7, 9, 10, 11)] == [1, 1, 0, 0], "Server-Inhaber und devsven-Owner dürfen fragen, andere nicht")
    check(b._dc_stufe(leer, NS(id=7), "fragen") == 1 and b._dc_stufe(leer, wer[9], "verwalten") == 2, "auch in der Direktnachricht, alle Stufen")
    check(b._dc_stufe(leer, wer[7], "aktionen") == 0, "Smart Home und Mails bleiben extra")
    check(b._dc_stufe(dict(leer, jarvis=False), wer[7], "fragen") == 0, "KI aus bleibt aus")


asyncio.run(main())
print("ALLES OK" if not fehler else f"{len(fehler)} FEHLER")
sys.exit(1 if fehler else 0)
