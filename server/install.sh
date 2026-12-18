#!/usr/bin/env bash
# Discord-Bot-Server fuer AMP: installiert bzw. aktualisiert alles im Instanz-Ordner (wird von AMP beim "Update" aufgerufen).
# Ordner (relativ zu discordbots/):
#   app/    dieses Repo (wird bei jedem Update ersetzt)
#   tools/  uv und Python
#   .venv/  Python-Pakete (discord.py, yt-dlp, ...)
#   data/   Bots, Einstellungen, Zertifikat, Schluessel (bleibt bei Updates erhalten)
set -euo pipefail

R="$(cd "$(dirname "$0")/../.." && pwd)"
cd "$R"
mkdir -p tools/bin data
source "$R/app/server/progress.sh"
T0=$SECONDS

case "$(uname -m)" in
  x86_64|amd64) UVARCH=x86_64 ;;
  aarch64|arm64) UVARCH=aarch64 ;;
  *) echo "Nicht unterstuetzte CPU: $(uname -m)"; exit 1 ;;
esac
export UV_PYTHON_INSTALL_DIR="$R/tools/python" UV_CACHE_DIR="$R/tools/uv-cache"
export UV_HTTP_TIMEOUT=300 UV_HTTP_RETRIES=8
UV="$R/tools/bin/uv"

echo "[1/4] uv"
if [[ ! -x "$UV" ]]; then
  dl "https://github.com/astral-sh/uv/releases/latest/download/uv-${UVARCH}-unknown-linux-gnu.tar.gz" uv.tgz
  tar -xzf uv.tgz -C tools/bin --strip-components=1
  rm -f uv.tgz
fi
"$UV" --version

echo "[2/4] Python 3.12"
[[ -x .venv/bin/python ]] || "$UV" venv --python 3.12 .venv

echo "[3/4] Pakete (beim ersten Mal ca. 100 MB, danach nur Neues)"
busy "Pakete installieren" "$UV" pip install --python .venv/bin/python --upgrade -r app/server/requirements.txt
"$UV" pip install --python .venv/bin/python --upgrade yt-dlp-ejs deno || echo "Hinweis: JS-Laufzeit fuer YouTube nicht installiert (wird beim ersten Lied nachgeladen)"

echo "[4/4] Version"
if [[ ! -s app/VERSION ]]; then
  BR="$(cat app/BRANCH 2>/dev/null || echo main)"
  .venv/bin/python - "$BR" > app/VERSION <<'PY' || true
import json, sys, urllib.request
r = urllib.request.urlopen(urllib.request.Request(f"https://api.github.com/repos/Kirakodo/Devsven_DiscordBot_AMP/commits/{sys.argv[1]}",
                           headers={"User-Agent": "DiscordBotServer"}), timeout=20)
print(json.load(r)["sha"])
PY
fi
echo "Stand: $(cut -c1-7 app/VERSION 2>/dev/null || echo unbekannt)"
echo "Bot-Server installiert ($(_dur $((SECONDS - T0)))). Jetzt Start klicken."
