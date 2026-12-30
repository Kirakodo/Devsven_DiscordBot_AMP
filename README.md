<p align="center"><img src="assets/banner.png" alt="Devsven Botserver" width="100%"></p>

# Devsven Botserver (eigener AMP-Server)

Die Discord-Bots aus [Jarvis](https://github.com/Kirakodo/Jarvis_AMP) als eigene AMP-Instanz.
Die Bots bleiben an, auch wenn Jarvis aus ist. Steuern geht weiter über Jarvis (Fenster, Sprache)
und über devsven.de (Inhalte → Discord-Bots).

## Einrichten

1. AMP: **Configuration → Instance Deployment → Configuration Repositories** `Kirakodo/Devsven_DiscordBot_AMP:main` eintragen, **Fetch**.
2. Instanz **Devsven Botserver** anlegen.
3. **Update**, dann **Start**. Fertig, wenn in der Konsole `Discord-Bot-Server bereit: https://…` steht.
4. Port **8790** (TCP) für Jarvis erreichbar machen (gleicher Server: nichts zu tun).
5. In der AMP-Konsole `schluessel` eingeben und den Schlüssel kopieren.
6. In Jarvis: **Discord-Bots → Reiter Botserver** → Adresse (`https://IP:8790`) und Schlüssel eintragen → **Verbinden**.
7. **Umziehen** (zweimal tippen). Jarvis schickt Bots, Tokens, Spotify, devsven-Zugang und KI-Einstellungen hinüber und stoppt die Bots bei sich.

Auf devsven.de ist nichts hochzuladen: der Botserver gleicht die Seite selbst ab (gleicher Schlüssel wie vorher).

## Was läuft wo

| | Jarvis an | Jarvis aus |
|---|---|---|
| Musik, Automatik, Moderation, Tickets … | Botserver | Botserver |
| devsven.de (Bots einstellen, Abspielen) | Botserver | Botserver |
| Fragen an die Bots | Jarvis (voller Jarvis für Besitzer) | eigene KI des Botservers |
| Bezahlte KI | eigene Schalter in Jarvis | eigene Schalter je Stelle auf devsven.de, System › KI (am Anfang alles aus) |
| Pushes, Gelerntes ins Gehirn | sofort an Jarvis | gesammelt, kommt nach |

## Tickets

1. devsven.de → Inhalte → Discord-Bots → Automatik → Einmal-Aktion **🪄 Ticketsystem einrichten**: Kanal für den Knopf wählen (z. B. `#support`). Legt Kategorie „Tickets“, Rolle „Ticket-Team“ und `#ticket-protokoll` an und postet den Ticket-Knopf.
2. Wer helfen soll, bekommt die Rolle **Ticket-Team**.
3. Bearbeiten in Discord oder auf devsven.de → **Interface → Tickets**: Verlauf, Antworten (gehen als Nachricht in den Ticket-Kanal), Zuweisen, Priorität, Schließen, Wieder öffnen.

Für den Verlauf muss im Discord Developer Portal der **Message Content Intent** an sein.

## Minecraft-Brücke

Die Devsven-Plugins der Minecraft-Server auf demselben Rechner fragen `http://127.0.0.1:8791` statt der Webseite. Der Botserver sammelt
die Abfragen einige Sekunden und schickt sie als einen Aufruf an devsven.de. Ist die Webseite nicht erreichbar, laufen die Server mit dem letzten Stand weiter.

- Umstellen: devsven.de → Interface → Minecraft → Verbindung. Von außen ist der Port nicht erreichbar, in der Firewall ist nichts zu öffnen.
- Prüfen: AMP-Konsole `status`. Dort erscheinen auch von selbst Einträge mit `[Brücke]`: neue und verschwundene Server, Ausfälle der Webseite, alle 5 Minuten eine Zusammenfassung.
- Die Brücke ist ein eigener Prozess und läuft weiter, wenn der Botserver neu startet, abstürzt oder ein Update bekommt. Mit AMP `Stop` endet sie.
- Anderer Port oder aus (`0`): Umgebungsvariable `DCB_MC_PORT`.

## Xbox-Freund-Bot

Startet [MCXboxBroadcast Standalone](https://github.com/MCXboxBroadcast/Broadcaster/releases) neben den Discord-Bots (`server/xbox_bot.py`).
Wer das Xbox-Konto des Bots als Freund hat, sieht das Minecraft-Netzwerk in der Freundesliste, auch auf der Nintendo Switch.

- Einstellen, anmelden, starten, stoppen: devsven.de → Interface → System → Xbox-Bot. AMP-Konsole: `xbox start`, `xbox stop`, `xbox neustart`, `status`.
- Alles liegt in `data/xboxbot/` (eigenes Java, Programm, `config.yml`). `cache/` ist die Anmeldung bei Microsoft: nie weitergeben.
- Freundschaftsanfragen, die das Programm liegen lässt, nimmt der Botserver nach etwa zwei Minuten selbst an. Lehnt Xbox ab, steht der Grund im Protokoll der Seite.
- Banner auf der Profilseite des Bot-Kontos: devsven.de → Interface → Minecraft → Switch. Ein neues Bild startet nur den Xbox-Bot neu.
- Java und Programm werden nur mit passender Prüfsumme benutzt. Nach einem Absturz oder Neustart läuft der Bot von selbst wieder an.

## Bedienen

- **Jarvis:** Fenster Discord-Bots wie gewohnt, oder per Sprache („Spiel Get Lucky im Discord“, „Wie geht es dem Botserver?“).
- **AMP-Konsole:** `hilfe`, `status`, `bots`, `start NAME`, `stop NAME`, `neustart NAME`, `schluessel`, `jarvis URL`, `update`, `stop`.
- **Einstellungen (AMP → Configuration → Botserver):** Schlüssel, Jarvis-Adresse, eigene KI (falls ohne Jarvis-Übernahme), Selbst-Update, Zeitzone.
- **Selbst-Update:** Standard an. Holt neue Versionen aus GitHub, nur wenn keine Musik läuft (sonst nachts um 4 Uhr). Webradio zählt nicht als Musik und läuft nach dem Update von selbst weiter. Bei Fehlern zurück zur alten Version.
- **Zurückholen:** In Jarvis Reiter Botserver → „Zurückholen“.

## Entwickeln

`server/botserver.py` wird aus dem Discord-Teil von Jarvis gebaut:

```
python tools/aus_jarvis_holen.py ../Jarvis_AMP/server/hud/hud_server.py
```

Eigene Teile: `server/teile/vorspann.py` (Ersatz für Jarvis-Funktionen, Brücke zu Jarvis) und
`server/teile/nachspann.py` (Schnittstelle, Konsole, Update). Tests: `tests/*_test.py`.
