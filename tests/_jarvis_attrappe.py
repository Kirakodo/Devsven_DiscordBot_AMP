"""Jarvis-Teile, die die übernommenen Discord-Tests brauchen, auf dem Bot-Server aber Jarvis erledigt:
Rückfrage vor kritischen Werkzeugen (Jarvis fragt, bevor er an den Bot-Server weiterleitet) und Hilfen für den Testaufbau."""
import re as _re

RISK_DEFAULT = {"lesen": "sofort", "normal": "sofort", "kritisch": "fragen"}
_SECRET_ARG = _re.compile(r"pass|token|secret|key|pin|kennwort", _re.I)


def einbauen(h) -> None:
    h._listen_init = lambda: None
    h._key_ok = lambda request: True   # Schlüssel prüft tests/botserver_test.py
    h._tool_rate = {}

    def _tool_policy(name, risk):
        pol = (h._kv_get("tool_policy", {}) or {}).get(name)
        return pol if pol in ("sofort", "fragen", "aus") else RISK_DEFAULT.get(risk, "fragen")

    def _tool_ask_text(t, args):
        say = t.get("ask")
        if callable(say):
            try:
                return say(args)
            except Exception:  # noqa: BLE001
                pass
        shown = ", ".join(f"{k}: {str(v)[:60]}" for k, v in args.items() if not _SECRET_ARG.search(k))
        return f"„{t['name']}“ ausführen" + (f" ({shown})" if shown else "")

    async def tool_run(name, args, ctx, confirmed=False):
        t = h.TOOLS.get(str(name))
        if not t:
            return {"fehler": f"Unbekanntes Werkzeug „{name}“."}
        args = args if isinstance(args, dict) else {}
        pol = _tool_policy(t["name"], t["risk"])
        if pol == "aus":
            return {"fehler": "gesperrt"}
        if pol == "fragen" and not confirmed and not (callable(t.get("lesen_wenn")) and t["lesen_wenn"](args)):
            return {"_needs_ok": True}
        res = await t["fn"](args, ctx or {})
        return res if isinstance(res, dict) else {"ergebnis": res}

    h._tool_policy, h._tool_ask_text, h.tool_run = _tool_policy, _tool_ask_text, tool_run
