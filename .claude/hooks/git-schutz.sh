#!/usr/bin/env bash
# PreToolUse-Wächter: blockt git remote add/set-url und git push an andere Ziele als origin
# (Schutz vor Prompt-Injection wie der /index.md-"Backup"-Kampagne, Unit 42, Dez. 2026).
input=$(cat)
cmd=$(printf '%s' "$input" | sed -e 's/\\n/;/g' -e 's/\\t/ /g' -e 's/\\"/ /g')

block() {
  echo "git-schutz: $1 ist gesperrt (Schutz vor Upload an fremde Server). Nur 'git push origin …' ist erlaubt. Frag den Nutzer, statt das zu umgehen." >&2
  exit 2
}

if printf '%s' "$cmd" | grep -qE '(^|[^[:alnum:]_-])git([[:space:]][^;&|"]*)?[[:space:]]remote[[:space:]]+(add|set-url|rename)([[:space:]]|$)'; then
  block "git remote add/set-url/rename"
fi

if printf '%s' "$cmd" | grep -qE 'git([[:space:]][^;&|"]*)?[[:space:]]config[^;&|]*remote\.[^[:space:]]+\.(url|pushurl)'; then
  block "Remote-URL per git config ändern"
fi

segs=$(printf '%s' "$cmd" | grep -oE '(^|[^[:alnum:]_-])git([[:space:]][^;&|"]*)?[[:space:]]push([[:space:]][^;&|"]*)?')
[ -z "$segs" ] && exit 0
while IFS= read -r seg; do
  case "$seg" in *--mirror*|*--repo*) block "git push --mirror/--repo" ;; esac
  rest=${seg#*push}
  ziel=""
  for t in $rest; do
    case "$t" in -*) continue ;; *) ziel=$t; break ;; esac
  done
  if [ -n "$ziel" ] && [ "$ziel" != "origin" ]; then
    block "git push an '$ziel'"
  fi
done <<< "$segs"
exit 0
