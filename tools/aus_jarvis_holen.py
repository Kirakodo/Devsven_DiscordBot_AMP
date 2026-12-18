"""Baut server/botserver.py: Vorspann + aus Jarvis übernommene Hilfsfunktionen + Discord-Abschnitte aus Jarvis + Nachspann.

Aufruf: python tools/aus_jarvis_holen.py <Pfad zu Jarvis_AMP/server/hud/hud_server.py>
Ohne Pfad wird der Jarvis-Teil aus der vorhandenen server/botserver.py weiterverwendet (nur Vor-/Nachspann neu).
"""
from __future__ import annotations

import ast
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "server" / "botserver.py"
TEILE = ROOT / "server" / "teile"
M_HILF = "# >>> JARVIS-HILFSFUNKTIONEN >>>"
M_HILF_E = "# <<< JARVIS-HILFSFUNKTIONEN <<<"
M_DC = "# >>> JARVIS-DISCORD (aus Jarvis_AMP server/hud/hud_server.py) >>>"
M_DC_E = "# <<< JARVIS-DISCORD <<<"

HILFS = ["_secrets_load", "_secrets_save", "_q", "_kv_get", "_kv_set", "_norm_de", "_pc_norm", "_pc_best", "_sys_http_url",
         "DSV_PATH", "DsvError", "_dsv_call", "_ffmpeg", "_esp_uv", "_pip_install", "_fx_ytdlp", "_strip_think", "_ai_headers",
         "SPOTIFY_TOKEN", "SPOTIFY_API", "_sptok", "_sp_ready", "_sp_token", "SpotifyError", "_SP_REASONS", "_sp", "_sp_artists",
         "_SP_KIND", "_SP_LIKED", "_SP_BY"]


def _name(n) -> str | None:
    if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
        return n.name
    if isinstance(n, (ast.Assign, ast.AnnAssign)):
        ts = n.targets if isinstance(n, ast.Assign) else [n.target]
        for t in ts:
            if isinstance(t, ast.Name):
                return t.id
    return None


def hilfs(src: str) -> str:
    lines = src.split("\n")
    found = {}
    for n in ast.parse(src).body:
        nm = _name(n)
        if nm in HILFS and nm not in found:
            s = n.lineno - 1 - len(getattr(n, "decorator_list", []) or [])
            found[nm] = "\n".join(lines[s:n.end_lineno])
    fehlt = [h for h in HILFS if h not in found]
    if fehlt:
        sys.exit(f"Hilfsfunktionen fehlen in Jarvis: {fehlt}")
    return "\n\n\n".join(found[h] for h in HILFS)


def discord_teil(src: str) -> str:
    """Alle Abschnitte, deren Kopf-Banner mit „# Discord“ beginnt, bis zum nächsten Banner."""
    lines = src.split("\n")
    bar = lambda s: s.startswith("# ====")  # noqa: E731
    # Banner = Strichzeile, Text, Strichzeile. Ein Abschnitt endet an der nächsten Strichzeile, die einen neuen Banner
    # öffnet (danach Kommentartext) oder allein steht (danach Code).
    kopf = [i for i in range(len(lines) - 1) if bar(lines[i]) and lines[i + 1].startswith("#") and not bar(lines[i + 1])
            and (i == 0 or not lines[i - 1].startswith("#"))]
    allein = [i for i in range(len(lines) - 1) if bar(lines[i]) and not lines[i + 1].startswith("#")
              and (i == 0 or not lines[i - 1].startswith("#"))]
    grenzen = sorted(set(kopf) | set(allein)) + [len(lines)]
    out = []
    for k, i in enumerate(grenzen[:-1]):
        if i in kopf and lines[i + 1].startswith("# Discord"):
            out.append("\n".join(lines[i:grenzen[k + 1]]).rstrip())
    if len(out) < 2:
        sys.exit("Discord-Abschnitte in Jarvis nicht gefunden.")
    return "\n\n\n".join(out)


def alt(marker: str, ende: str) -> str:
    t = OUT.read_text(encoding="utf-8")
    return t.split(marker + "\n", 1)[1].split("\n" + ende, 1)[0]


def main() -> None:
    if len(sys.argv) > 1:
        src = Path(sys.argv[1]).read_text(encoding="utf-8")
        h, d = hilfs(src), discord_teil(src)
    else:
        h, d = alt(M_HILF, M_HILF_E), alt(M_DC, M_DC_E)
    text = "\n".join([(TEILE / "vorspann.py").read_text(encoding="utf-8").rstrip(), M_HILF, h, M_HILF_E, "", "", M_DC, d, M_DC_E, "", "",
                      (TEILE / "nachspann.py").read_text(encoding="utf-8").rstrip(), ""])
    ast.parse(text)
    OUT.write_text(text, encoding="utf-8")
    print(f"{OUT.relative_to(ROOT)}: {text.count(chr(10))} Zeilen")


if __name__ == "__main__":
    main()
