#!/usr/bin/env bash
# Versionsnummer des Bot-Servers X.Y.N für den aktuellen Commit.
# X.Y steht in der Datei version-basis.txt (von Hand erhöhen bei großen Schritten),
# N = Anzahl Commits seit der letzten Änderung an version-basis.txt (jeder Merge auf main zählt +1).
# Braucht die ganze Git-Geschichte (actions/checkout mit fetch-depth: 0).
set -euo pipefail
cd "$(git rev-parse --show-toplevel)"
base="$(tr -d '[:space:]' < version-basis.txt)"
[[ "$base" =~ ^[0-9]+\.[0-9]+$ ]] || { echo "version-basis.txt muss X.Y sein, ist: '$base'" >&2; exit 1; }
since="$(git log -1 --format=%H -- version-basis.txt)"
n="$(git rev-list --count "${since}..HEAD")"
echo "${base}.${n}"
