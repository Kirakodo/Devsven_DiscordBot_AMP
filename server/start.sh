#!/usr/bin/env bash
# Devsven Botserver fuer AMP: startet den Dienst und bleibt im Vordergrund.
# - Konsole: Befehle gehen an den Dienst (hilfe, status, bots, start/stop NAME, schluessel, update, stop).
# - Absturz: Neustart nach kurzer Pause (die Bots sollen immer laufen).
# - Selbst-Update: Der Dienst beendet sich mit Code 42 und legt data/selfupdate.req an (Zeile 1: Commit).
#   Dann: neuen Stand laden, install.sh, neu starten. Klappt etwas nicht, bleibt der alte Stand.
set -uo pipefail

R="$(cd "$(dirname "$0")/../.." && pwd)"
cd "$R"
mkdir -p data/logs
source app/server/progress.sh
export DCB_DATA_DIR="$R/data"
export PYTHONUNBUFFERED=1
export DCB_START_PID=$$   # die Minecraft-Brücke läuft, solange dieser Prozess lebt (bleibt beim Selbst-Update gleich)

if [[ ! -x .venv/bin/python ]]; then
  echo "FEHLER: Noch nicht installiert. Bitte in AMP zuerst 'Update' klicken."
  exit 1
fi

self_update() {
  local sha why ok=0 t0=$SECONDS
  { read -r sha; read -r why; } < data/selfupdate.req 2>/dev/null
  rm -f data/selfupdate.req
  if [[ ! "$sha" =~ ^[0-9a-f]{40}$ ]]; then echo "[Update] Ungueltige Anfrage, ignoriert."; return 1; fi
  echo "[Update] Neuer Stand ${sha:0:7} (${why:-automatisch})."
  rm -rf app.new app.tgz
  echo "[Update 1/3] Dateien laden"
  if dl "https://codeload.github.com/${DCB_REPO:-Kirakodo/Devsven_DiscordBot_AMP}/tar.gz/$sha" app.tgz \
     && mkdir app.new && tar -xzf app.tgz -C app.new --strip-components=1 && [[ -f app.new/server/start.sh ]]; then
    cp -f app/BRANCH app.new/BRANCH 2>/dev/null || true
    echo "$sha" > app.new/VERSION
    rm -rf app.alt && mv app app.alt && mv app.new app
    echo "[Update 2/3] Installieren (laedt nur Geaendertes)"
    if bash app/server/install.sh; then
      ok=1; rm -rf app.alt
    else
      echo "[Update] FEHLER bei der Installation. Der alte Stand wird wiederhergestellt."
      rm -rf app && mv app.alt app
    fi
  else
    echo "[Update] FEHLER: Neuer Stand konnte nicht geladen werden. Der alte Stand bleibt."
  fi
  rm -rf app.new app.tgz
  echo "[Update 3/3] $([[ $ok == 1 ]] && echo "Fertig in $(_dur $((SECONDS - t0))).") Botserver startet neu ..."
}

PID=""
# Reste aufräumen: Token-Helfer (Deno) und Xbox-Bot (Java) laufen sonst weiter und AMP bleibt bei „Stopping“ hängen
aufraeumen() {
  pkill -KILL -f "main.ts --port 4416" 2>/dev/null || true
  pkill -KILL -f "$R/data/xboxbot/MCXboxBroadcastStandalone.jar" 2>/dev/null || true
}
# Nur beim echten Ende: Bei Neustart, Update und Absturz läuft die Minecraft-Brücke absichtlich weiter
bruecke_aus() { pkill -KILL -f "mc_bruecke.py [0-9]+ $R/data " 2>/dev/null || true; }
stop_all() {
  touch data/stop.req
  [[ -n "$PID" ]] && kill -TERM "$PID" 2>/dev/null && { sleep 5; kill -KILL "$PID" 2>/dev/null; } &
  [[ -n "$PID" ]] && wait "$PID" 2>/dev/null
  aufraeumen
  bruecke_aus
  echo "Botserver ist beendet."
  exit 0
}
trap stop_all TERM INT HUP

exec 3<&0   # Konsole an den Dienst durchreichen (Hintergrund-Jobs bekaemen sonst /dev/null)
FAILS=0
rm -f data/stop.req
aufraeumen
while :; do
  T=$SECONDS
  .venv/bin/python -I app/server/botserver.py <&3 &
  PID=$!
  wait "$PID"; RC=$?
  PID=""
  aufraeumen
  # Gewollt gestoppt (Konsole „stop“/AMP Stop) oder von außen hart beendet (Kill = 137, TERM = 143): nicht neu starten
  if [[ -f data/stop.req || $RC == 137 || $RC == 143 ]]; then
    rm -f data/stop.req
    bruecke_aus
    echo "Botserver ist beendet (Code $RC)."
    exit 0
  fi
  if [[ $RC == 42 && -f data/selfupdate.req ]]; then
    self_update
    exec bash "$R/app/server/start.sh"
  fi
  if [[ $RC == 0 ]]; then
    bruecke_aus
    echo "Botserver ist beendet."
    exit 0
  fi
  (( SECONDS - T > 300 )) && FAILS=0
  FAILS=$((FAILS + 1))
  if (( FAILS > 5 )); then
    bruecke_aus
    echo "FEHLER: Botserver stuerzt immer wieder ab (Code $RC). Letzte Zeilen oben. Stopp."
    exit 1
  fi
  echo "Botserver wurde beendet (Code $RC). Neustart in $((FAILS * 5)) s ($FAILS/5) ..."
  sleep $((FAILS * 5))
done
