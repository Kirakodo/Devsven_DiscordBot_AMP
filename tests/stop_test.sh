#!/usr/bin/env bash
# Sven (18.12.): „Verhindere, dass so etwas nie wieder passiert“ – AMP blieb bei „Stopping“ hängen, Kill half nicht.
# Prüft start.sh mit einem Ersatz-Bot-Server, der wie der echte einen Hilfsprozess (Token-Helfer) startet:
#  1) Konsole „stop“ (so stoppt AMP)        -> start.sh endet schnell, kein Neustart, kein Rest-Prozess
#  2) Botserver hängt, AMP killt ihn (137)  -> kein Neustart, kein Rest-Prozess
#  3) TERM an start.sh, Botserver hängt     -> nach höchstens ~7 s alles aus
#  4) Absturz (Code 1)                       -> Neustart bleibt erhalten
set -u
HIER="$(cd "$(dirname "$0")/.." && pwd)"
FEHLER=0
ok()   { echo "OK   $*"; }
fehl() { echo "FEHL $*"; FEHLER=$((FEHLER + 1)); }

aufbau() {  # $1 = Verhalten des Ersatz-Bot-Servers
  T=$(mktemp -d)
  mkdir -p "$T/app/server" "$T/.venv/bin" "$T/data"
  cp "$HIER/server/start.sh" "$HIER/server/progress.sh" "$T/app/server/"
  cat > "$T/.venv/bin/python" <<EOF
#!/usr/bin/env bash
# Hilfsprozess wie der Token-Helfer (Deno): gleiche Kommandozeile, überlebt den Botserver
( exec -a "deno run ../src/main.ts --port 4416" sleep 600 ) &
( exec -a "java -jar $T/data/xboxbot/MCXboxBroadcastStandalone.jar" sleep 600 ) &   # Xbox-Bot
echo "lauf \$\$" >> "$T/data/laeufe"
$1
EOF
  chmod +x "$T/.venv/bin/python"
}
reste() { pgrep -f "main.ts --port 4416|$T/data/xboxbot/" >/dev/null; }
laeufe() { wc -l < "$T/data/laeufe" 2>/dev/null || echo 0; }

# 1) Konsole „stop“: Botserver legt stop.req an und endet (Hilfsprozess bleibt übrig wie früher)
aufbau 'while read -r z; do [[ "$z" == stop ]] && { touch "$DCB_DATA_DIR/stop.req"; exit 0; }; done'
t0=$SECONDS
timeout 20 bash "$T/app/server/start.sh" < <(sleep 1; echo stop; sleep 30) > "$T/log" 2>&1 &
SP=$!
wait $SP; rc=$?
dauer=$((SECONDS - t0))
[[ $rc == 0 && $dauer -le 5 ]] && ok "Konsole stop: start.sh endet in ${dauer} s" || fehl "Konsole stop: rc=$rc nach ${dauer} s ($(tail -3 "$T/log"))"
[[ $(laeufe) == 1 ]] && ok "Konsole stop: kein Neustart" || fehl "Konsole stop: $(laeufe) Starts"
reste && fehl "Konsole stop: Hilfsprozess läuft noch" || ok "Konsole stop: kein Rest-Prozess"
pkill -KILL -f "main.ts --port 4416|$T/data/xboxbot/" 2>/dev/null; rm -rf "$T"

# 2) Botserver hängt, AMP killt ihn (SIGKILL = 137)
aufbau 'sleep 600'
timeout 20 bash "$T/app/server/start.sh" < /dev/null > "$T/log" 2>&1 &
SP=$!
sleep 1.5
kill -KILL "$(awk '{print $2}' "$T/data/laeufe" | tail -1)"
t0=$SECONDS
wait $SP; rc=$?
dauer=$((SECONDS - t0))
[[ $rc == 0 && $dauer -le 5 ]] && ok "Kill: start.sh endet in ${dauer} s" || fehl "Kill: rc=$rc nach ${dauer} s ($(tail -3 "$T/log"))"
[[ $(laeufe) == 1 ]] && ok "Kill: kein Neustart (Wächter überstimmt den Kill nicht)" || fehl "Kill: $(laeufe) Starts"
reste && fehl "Kill: Hilfsprozess läuft noch" || ok "Kill: kein Rest-Prozess"
pkill -KILL -f "main.ts --port 4416|$T/data/xboxbot/" 2>/dev/null; rm -rf "$T"

# 3) TERM an start.sh, Botserver ignoriert TERM
aufbau 'trap "" TERM; sleep 600'
bash "$T/app/server/start.sh" < /dev/null > "$T/log" 2>&1 &
SP=$!
sleep 1.5
t0=$SECONDS
kill -TERM $SP
for _ in $(seq 1 15); do kill -0 $SP 2>/dev/null || break; sleep 1; done
dauer=$((SECONDS - t0))
if kill -0 $SP 2>/dev/null; then fehl "TERM: start.sh läuft nach ${dauer} s noch"; kill -KILL $SP; else ok "TERM: start.sh endet in ${dauer} s"; fi
kill -0 "$(awk '{print $2}' "$T/data/laeufe" | tail -1)" 2>/dev/null && fehl "TERM: Botserver läuft noch" || ok "TERM: Botserver ist aus"
reste && fehl "TERM: Hilfsprozess läuft noch" || ok "TERM: kein Rest-Prozess"
kill -KILL "$(awk '{print $2}' "$T/data/laeufe" | tail -1)" 2>/dev/null; pkill -KILL -f "main.ts --port 4416|$T/data/xboxbot/" 2>/dev/null; rm -rf "$T"

# 4) Absturz -> Neustart bleibt
aufbau 'exit 1'
timeout 8 bash "$T/app/server/start.sh" < /dev/null > "$T/log" 2>&1
[[ $(laeufe) -ge 2 ]] && ok "Absturz: Neustart ($(laeufe) Starts)" || fehl "Absturz: kein Neustart ($(tail -3 "$T/log"))"
pkill -KILL -f "main.ts --port 4416|$T/data/xboxbot/" 2>/dev/null; rm -rf "$T"

echo
[[ $FEHLER == 0 ]] && { echo "ALLES OK"; exit 0; } || { echo "$FEHLER FEHLER"; exit 1; }
