# Discord-Bot-Server fuer AMP: Fortschritt in der AMP-Konsole anzeigen (von install.sh und start.sh eingebunden).
# Die Konsole zeigt nur ganze Zeilen. Lange Schritte melden sich deshalb regelmaessig mit einer neuen Zeile,
# damit man sieht, dass nichts haengt.

PROGRESS_EVERY="${JARVIS_PROGRESS_EVERY:-10}"   # Sekunden zwischen zwei Meldungen

_mb() { awk -v b="${1:-0}" 'BEGIN { if (b >= 1073741824) printf "%.1f GB", b/1073741824; else printf "%.0f MB", b/1048576 }'; }
_dur() { local s=$1; if (( s >= 60 )); then printf '%d:%02d min' $((s / 60)) $((s % 60)); else printf '%d s' "$s"; fi; }
_size() { # Groesse einer Datei oder eines Ordners in Bytes
  [[ -e "$1" ]] || { echo 0; return; }
  if [[ -d "$1" ]]; then du -sb "$1" 2>/dev/null | cut -f1; else stat -c %s "$1" 2>/dev/null || echo 0; fi
}

# dl <url> <datei>: Download mit Anzeige "45 MB von 170 MB (26 %)"
dl() {
  local url=$1 out=$2 name total pid start rc last=0 now cur pct
  name="${out##*/}"
  start=$SECONDS
  total=0
  if command -v curl >/dev/null 2>&1; then
    total=$(curl -fsSLI --connect-timeout 20 "$url" 2>/dev/null | tr -d '\r' | awk 'tolower($1)=="content-length:" {v=$2} END {print v+0}')
    curl -fsSL --retry 5 --retry-delay 10 --retry-all-errors --connect-timeout 30 -o "$out" "$url" &
  else
    wget -q --tries=5 --timeout=60 -O "$out" "$url" &
  fi
  pid=$!
  echo "  Download $name$( (( total > 0 )) && printf ' (%s)' "$(_mb "$total")") ..."
  while kill -0 "$pid" 2>/dev/null; do
    sleep 1
    now=$SECONDS
    (( now - last >= PROGRESS_EVERY )) || continue
    last=$now
    kill -0 "$pid" 2>/dev/null || break
    cur=$(_size "$out")
    if (( total > 0 )); then
      pct=$(( cur * 100 / total ))
      echo "  ... $name: $(_mb "$cur") von $(_mb "$total") ($pct %), $(_dur $((now - start)))"
    else
      echo "  ... $name: $(_mb "$cur") geladen, $(_dur $((now - start)))"
    fi
  done
  wait "$pid"; rc=$?
  if (( rc == 0 )); then
    echo "  Fertig: $name, $(_mb "$(_size "$out")") in $(_dur $((SECONDS - start)))."
  else
    echo "  FEHLER beim Download von $name (Code $rc)."
  fi
  return $rc
}

# busy <text> <befehl...>: fuehrt den Befehl aus und meldet regelmaessig "laeuft noch".
# Mit BUSY_WATCH=<ordner> wird zusaetzlich angezeigt, wie viel dort schon angekommen ist (z. B. Download-Zwischenspeicher).
busy() {
  local text=$1; shift
  local watch="${BUSY_WATCH:-}" start=$SECONDS last=$SECONDS base=0 pid rc cur extra
  [[ -n $watch ]] && base=$(_size "$watch")
  echo "  $text ..."
  "$@" &
  pid=$!
  while kill -0 "$pid" 2>/dev/null; do
    sleep 1
    (( SECONDS - last >= PROGRESS_EVERY * 2 )) || continue
    last=$SECONDS
    kill -0 "$pid" 2>/dev/null || break
    extra=""
    if [[ -n $watch ]]; then
      cur=$(_size "$watch")
      (( cur > base )) && extra=", bisher $(_mb $((cur - base))) geladen"
    fi
    echo "  ... $text laeuft noch ($(_dur $((SECONDS - start)))$extra)"
  done
  wait "$pid"; rc=$?
  if (( rc == 0 )); then echo "  Fertig: $text ($(_dur $((SECONDS - start))))."; fi
  return $rc
}
