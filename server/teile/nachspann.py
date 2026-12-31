# =====================================================================================================================
# Botserver: Zugang, Schnittstelle für Jarvis, Umzug, Brücke, Konsole, Selbst-Update, Start
# =====================================================================================================================
DCB_PORT = int(_env("DCB_PORT", "8790") or 8790)
DCB_REPO = _env("DCB_REPO", "Kirakodo/Devsven_DiscordBot_AMP")
DCB_BRANCH = _env("DCB_BRANCH", "main")
DCB_AUTOUPDATE = _env("DCB_AUTOUPDATE", "1") not in ("0", "false", "False", "aus", "nein")
_OFFEN = {"/health", "/favicon.ico", "/dsv/jetzt"}  # /dsv/jetzt prüft seinen eigenen Schlüssel (X-Kick-Key)
# Was beim Umzug von Jarvis mitkommt (und beim Zurückholen wieder zurückgeht)
UMZUG_SECRETS = ("discord_bots", "spotify_client_id", "spotify_refresh_token", "github_token", "systems", "ki")
UMZUG_KV_PRE = ("discord_", "dca_", "dcx_")
UMZUG_KV = ("user_name",)

# devsven.de soll sehen, wo die Bots laufen: beim Abgleich (sync) schickt der Botserver
# quelle/version/jarvis mit. discord_jarvis.php darf die Felder ignorieren (ältere Seite).
_dc_dsv_jarvis = _dc_dsv


async def _dc_dsv(aktion: str, **kw) -> dict:
    if aktion == "sync":
        kw.setdefault("quelle", "botserver")
        kw.setdefault("version", bot_version())
        kw.setdefault("jarvis", {"online": bool(_jv.get("online")), "seit": int(_jv.get("t") or 0)})
        d = _dcb_direkt()
        if d:
            kw.setdefault("direkt", d)
        if _mcb_stand():
            kw.setdefault("mc_bruecke", _mcb_stand())
    j = await _dc_dsv_jarvis(aktion, **kw)
    if aktion == "sync" and isinstance(j, dict):
        ki_anstoss(j.get("ki_pruefen"))
    return j


# KI-Schlüssel über devsven.de prüfen und ersetzen (Sven 30.12.): „Alles prüfen“ unter System › Zugänge setzt eine Prüfzeit. Der
# Botserver sieht sie beim Abgleich, holt neue Schlüssel (Aktion „ki“), testet alle eigenen KIs und meldet das Ergebnis, nie die
# Schlüssel, nur einen Kurzcode zum Vergleichen (fp). Zugleich sagt er Jarvis Bescheid. Jede App hat ihren eigenen Schlüssel: er liegt
# in „ki_eigen“ und bleibt, auch wenn Jarvis seine KI-Liste neu schickt. Kein Bot startet neu.
_ki_pr: dict = {"zeit": 0.0, "laeuft": False}


async def _ki_test(conf: dict) -> dict:
    url = conf["url"].rstrip("/")
    if conf.get("provider") == "ollama" and not url.endswith("/v1"):
        url = _re.sub(r"/api$", "", url) + "/v1"
    aus = {"anbieter": str(conf.get("provider") or "?"), "modell": str(conf["model"]), "ok": False,
           "fp": hashlib.sha256(conf["key"].encode()).hexdigest()[:12] if conf.get("key") else "",
           "ende": str(conf["key"])[-3:] if len(str(conf.get("key") or "")) > 8 else ""}   # letzte 3 Zeichen, für die Anzeige auf devsven.de
    try:
        async with httpx.AsyncClient(timeout=25) as c:
            r = await c.post(url + "/chat/completions", headers=_ai_headers({**conf, "key": conf.get("key") or "x"}),
                             json={"model": conf["model"], "messages": [{"role": "user", "content": "Antworte nur mit: ok"}], "max_tokens": 30})
    except Exception as exc:  # noqa: BLE001
        return {**aus, "text": f"nicht erreichbar ({type(exc).__name__})"}
    if r.status_code == 200:
        return {**aus, "ok": True, "text": "ok"}
    # Sven 31.12.2026: „Testen muss auch ohne Guthaben überall gehen“. Erkennt der Anbieter den Schlüssel, besteht der Test mit Hinweis
    leer = r.status_code == 402 or _re.search(r"insufficient_quota|exceeded your current quota|billing|credit balance|insufficient (credit|balance|funds)", r.text, _re.I)
    if leer and r.status_code != 401:
        return {**aus, "ok": True, "text": "Schlüssel gilt, das Guthaben ist aber leer"}
    if r.status_code == 429:
        return {**aus, "ok": True, "text": "Schlüssel gilt, Limit gerade erreicht (HTTP 429)"}
    if r.status_code == 401 or _re.search(r"API[ _]?key", r.text, _re.I):
        t = "Schlüssel ungültig oder gelöscht"
    else:
        t = f"HTTP {r.status_code}"
    if conf.get("key") and conf["key"] == _env("DCB_KI_KEY", ""):
        t += ". Er steht im AMP-Feld für den KI-Schlüssel: dort leeren, dann gelten die KIs von Jarvis"
    return {**aus, "text": t}


def _ki_uebernehmen(keys: dict) -> list[str]:
    habe, neu, s = dict(_kv_get("ki_habe", {}) or {}), [], _secrets_load()
    for p, x in keys.items():
        if not isinstance(x, dict) or float(x.get("t") or 0) <= float(habe.get(p) or 0):
            continue
        k = str(x.get("key") or "").strip()
        if _re.fullmatch(r"[\w.\-]{20,4000}", k):   # IONOS-Tokens sind lang
            s["ki_eigen"] = {**(s.get("ki_eigen") or {}), p: k}
            neu.append(p)
        habe[p] = float(x["t"])
    if neu:
        _secrets_save(s)
    _kv_set("ki_habe", habe)
    return neu


async def ki_abgleich(zeit: float) -> None:
    j = await _dsv_call(_dsv_sys(), "ki", timeout=30, wer="botserver", eigen=True, habe=_kv_get("ki_habe", {}) or {})
    neu = _ki_uebernehmen(j["keys"]) if isinstance(j.get("keys"), dict) else []
    if neu:
        event("Neuer KI-Schlüssel von devsven.de übernommen: " + ", ".join(neu))
    stand = list(await asyncio.gather(*(_ki_test(c) for c in _ki_confs())))
    await _dsv_call(_dsv_sys(), "ki", timeout=30, wer="botserver", eigen=True, zeit=zeit, habe=_kv_get("ki_habe", {}) or {}, stand=stand)


def ki_anstoss(zeit) -> bool:
    try:
        z = float(zeit or 0)
    except (TypeError, ValueError):
        return False
    if z <= max(_ki_pr["zeit"], float(_kv_get("ki_zeit", 0) or 0)):
        return False
    _ki_pr["zeit"] = z
    asyncio.create_task(_jv_call("ki_pruefen", zeit=z))
    if _ki_pr["laeuft"]:   # läuft gerade für eine ältere Anfrage: danach gleich noch einmal
        return True
    _ki_pr["laeuft"] = True

    async def lauf() -> None:
        fertig = 0.0
        try:
            while fertig < _ki_pr["zeit"]:
                fertig = _ki_pr["zeit"]
                await ki_abgleich(fertig)
                _kv_set("ki_zeit", fertig)
        except Exception as exc:  # noqa: BLE001
            _ki_pr["zeit"] = 0.0   # beim nächsten Abgleich noch einmal
            print(f"[KI] Schlüssel mit devsven.de abgleichen: {exc}", flush=True)
        finally:
            _ki_pr["laeuft"] = False
    asyncio.create_task(lauf())
    return True


# Bezahlte KI je Stelle an/aus (Sven 30.12.: „das ich Kontrolle habe wo ki mein Geld verbrennt“). Die Schalter stehen auf devsven.de unter
# System › KI. Sie gelten für die eigenen Schlüssel des Botservers. Er fragt immer zuerst Jarvis, dort entscheiden dessen eigene Schalter.
# Kein Eintrag = aus (Svens Wahl „Alles aus“). Lokale Modelle (Ollama) kosten nichts und laufen immer.
KIS_AUS = "Bezahlte KI ist hier aus (devsven.de › System › KI)"
KIS_STELLEN = (
    ("fragen", "Fragen an den Bot", "Antworten auf Fragen im Discord, wenn Jarvis nicht antwortet", "Antworten"),
    ("jarvis_aus", "Ersatz für Jarvis", "Antworten an dich, solange Jarvis aus ist", "Antworten"),
    ("support", "Support-Antworten", "Antworten in Tickets, auf Support-Fragen und bei Regeln mit KI", "Antworten"),
    ("tagesfrage", "Frage des Tages", "Neue Frage oder neuer Fakt, einmal am Tag", "Läuft von selbst"),
)
_KIS = contextvars.ContextVar("ki_stelle", default="fragen")
_kis_sync: dict = {"t": 0.0, "fehler": ""}


def _kis_kv() -> dict:
    v = _kv_get("ki_schalter", {})
    return v if isinstance(v, dict) else {}


def kis_an(stelle: str) -> bool:
    e = _kis_kv().get(stelle)
    return isinstance(e, dict) and e.get("an") is True


KIS_WAHL_MAX = 4   # eine Haupt-KI und bis zu 3 Ausfall-KIs


def kis_kis() -> list[dict]:
    """Eigene bezahlte KIs des Botservers, für die Auswahl auf devsven.de."""
    ps = dict.fromkeys(str(c.get("provider") or "") for c in _ki_confs() if c.get("provider") not in ("ollama", "", None))
    return [{"id": p, "name": KI_NAMEN.get(p, p)} for p in ps if _re.fullmatch(r"[a-z0-9_-]{2,40}", p)]


def kis_wahl(stelle: str) -> list[str]:
    """Svens Reihenfolge für diese Stelle: Haupt-KI, dann die Ausfall-KIs. Leer = alle eigenen KIs der Reihe nach wie bisher."""
    w = (_kis_kv().get(stelle) or {}).get("wahl")
    return [str(p) for p in dict.fromkeys(w) if isinstance(p, str)][:KIS_WAHL_MAX] if isinstance(w, list) else []


def kis_reihe(confs: list[dict], stelle: str) -> list[dict]:
    """Mit Wahl: nur die gewählten KIs in Svens Reihenfolge, danach lokale Modelle. Fehlt allen gewählten der Schlüssel, gilt die alte Reihenfolge."""
    w = kis_wahl(stelle)
    vorn = [c for p in w for c in confs if c.get("provider") == p]
    return vorn + [c for c in confs if c.get("provider") == "ollama"] if vorn else confs


def kis_liste() -> list[dict]:
    v = _kis_kv()
    kis = ", ".join(dict.fromkeys(str(c.get("model") or "") for c in _ki_confs() if c.get("provider") != "ollama")) or "kein eigener Schlüssel"
    return [{"id": i, "name": n, "text": t, "gruppe": g, "ki": kis[:80], "kostet": "", "an": kis_an(i),
             "t": int((v.get(i) or {}).get("t") or 0), "wahl": kis_wahl(i)} for i, n, t, g in KIS_STELLEN]


def kis_uebernehmen(neu) -> list[str]:
    v, geaendert = dict(_kis_kv()), []
    for i, name, *_ in KIS_STELLEN:
        e = neu.get(i) if isinstance(neu, dict) else None
        if not isinstance(e, dict) or not isinstance(e.get("an"), bool):
            continue
        t = int(e.get("t") or 0)
        if t < int((v.get(i) or {}).get("t") or 0):
            continue
        if kis_an(i) != e["an"]:
            geaendert.append(f"{name} {'an' if e['an'] else 'aus'}")
        w = [p for p in e["wahl"] if isinstance(p, str)][:KIS_WAHL_MAX] if isinstance(e.get("wahl"), list) else kis_wahl(i)
        if w != kis_wahl(i):
            geaendert.append(f"{name} mit " + (", ".join(KI_NAMEN.get(p, p) for p in w) if w else "allen KIs der Reihe nach"))
        v[i] = {"an": e["an"], "t": t, "wahl": w}
    if v != _kis_kv():
        _kv_set("ki_schalter", v)
    if geaendert:
        event("KI: " + ", ".join(geaendert))
    return geaendert


async def kis_abgleich() -> bool:
    x = _dsv_sys()
    if not x:
        return False
    url = _sys_http_url(x["url"]).rstrip("/")
    if url.endswith(".php"):
        url = url[:-len(DSV_PATH)] if url.endswith(DSV_PATH) else url.rsplit("/", 1)[0]
    try:
        j = await _dsv_call({**x, "url": url + "/_scripts/php/interface/ki_schalter.php"}, "abgleich", timeout=20, wer="botserver", liste=kis_liste(), kis=kis_kis())
        kis_uebernehmen(j.get("schalter"))
        _kis_sync.update(t=time.time(), fehler="")
        return True
    except Exception as exc:  # noqa: BLE001
        _kis_sync["fehler"] = str(exc)[:160]
        return False


async def _kis_loop() -> None:
    await asyncio.sleep(15)
    while True:
        await kis_abgleich()
        await asyncio.sleep(120)


def _kis_stelle(stelle: str, fn):
    @functools.wraps(fn)
    async def lauf(*a, **kw):
        tok = _KIS.set(stelle)
        try:
            return await fn(*a, **kw)
        finally:
            _KIS.reset(tok)
    return lauf


_ha_assist_run = _kis_stelle("jarvis_aus", _ha_assist_run)
_dcx_ki = _kis_stelle("support", _dcx_ki)
_dca_tagesfrage_ohne = _kis_stelle("tagesfrage", _dca_tagesfrage)


async def _dca_tagesfrage(b, cl, jetzt: bool = False) -> dict:  # noqa: F811
    r = await _dca_tagesfrage_ohne(b, cl, jetzt)
    if (r or {}).get("fehler") == "Die KI hat nichts geliefert." and not kis_an("tagesfrage"):
        r["fehler"] = "Jarvis hat nicht geantwortet. " + KIS_AUS + "."
    return r


# Direkt-Weg (Sven 20.12.: „Die Sachen sollen am besten direkt an den Server gesendet werden bei Klick“):
# devsven.de speichert einen Befehl und stößt den Botserver sofort an (POST /dsv/jetzt mit X-Kick-Key). Der holt
# sich den Befehl dann gleich selbst beim Abgleich, statt bis zu 10 s zu warten. Der Anstoß trägt keine Daten: wer den
# Schlüssel nicht kennt, kann nichts auslösen, und auch mit Schlüssel nur einen Abgleich.
def _dcb_kick_key() -> str:
    k = str(_kv_get("dcb_kick_key", "") or "")
    if len(k) < 32:
        k = _secrets.token_hex(24)
        _kv_set("dcb_kick_key", k)
    return k


def _dcb_direkt() -> dict:
    basis = _server_ref.get("basis") or ""
    return {"url": basis.rstrip("/") + "/dsv/jetzt", "key": _dcb_kick_key()} if basis else {}


_dcb_kick_t: dict = {"t": 0.0}


@app.post("/dsv/jetzt")
async def dcb_dsv_jetzt(request: Request):
    k = request.headers.get("x-kick-key", "")
    if not k or not hmac.compare_digest(k.encode(), _dcb_kick_key().encode()):
        return JSONResponse({"fehler": "Schlüssel fehlt oder falsch."}, status_code=401)
    if time.time() - _dcb_kick_t["t"] >= 0.5:  # Doppelklicks zusammenfassen
        _dcb_kick_t["t"] = time.time()
        dc_sync_anstossen()
    return {"ok": True}
_fails: dict[str, list] = {}


def _key_ok(request: Request) -> bool:
    k = request.headers.get("x-bot-key", "")
    if not k:
        auth = request.headers.get("authorization", "")
        if auth.lower().startswith("basic "):
            try:
                k = base64.b64decode(auth[6:]).decode("utf-8", "replace").split(":", 1)[-1]
            except Exception:  # noqa: BLE001
                k = ""
    return bool(k) and hmac.compare_digest(k.encode(), _bot_key().encode())


@app.middleware("http")
async def _zugang(request: Request, call_next):
    if request.url.path in _OFFEN:
        return await call_next(request)
    ip = request.client.host if request.client else "?"
    now = time.time()
    recent = [t for t in _fails.get(ip, []) if now - t < 900]
    if len(recent) >= 20:
        return JSONResponse({"fehler": "Zu viele falsche Schlüssel, bitte später nochmal."}, status_code=429)
    if not _key_ok(request):
        _fails[ip] = recent + [now]
        if request.method == "GET" and "text/html" in request.headers.get("accept", ""):
            return Response("Schlüssel nötig", status_code=401, headers={"WWW-Authenticate": 'Basic realm="Devsven Botserver"'})
        return JSONResponse({"fehler": "Schlüssel fehlt oder falsch (X-Bot-Key)."}, status_code=401)
    _fails.pop(ip, None)
    return await call_next(request)


@app.get("/health")
async def dcb_health():
    return {"ok": True, "dienst": "discord-bot-server", "version": bot_version()}


def dcb_status() -> dict:
    bots = []
    for b in _dc_bots():
        r = _dc_run.get(b["id"]) or {}
        cl = r.get("client")
        bots.append({"id": b["id"], "name": b.get("name"), "typ": DC_ROLLEN.get(b.get("rolle"), b.get("rolle")), "status": _dc_status(b["id"]),
                     "fehler": r.get("fehler", ""), "server": len(getattr(cl, "guilds", []) or []) if cl else 0})
    spielt = [p for p in _dc_player.values() if p.get("cur")]
    return {"ok": True, "version": bot_version(), "stand": BOT_VERSION[:7], "bots": bots, "spielt": len(spielt),
            "jarvis": {"url": _jv_conf()["url"], "online": _jv["online"], "fehler": _jv["fehler"], "t": _jv["t"],
                       "warteschlange": len(_kv_get("jarvis_warteschlange", []) or [])},
            "devsven": {"verbunden": bool(_dsv_sys()), "ok": _dc_sync.get("ok"), "fehler": _dc_sync.get("fehler"), "t": _dc_sync.get("t")},
            "ki": [{"anbieter": c.get("provider"), "modell": c.get("model")} for c in _ki_confs()],
            "spotify": _sp_ready(), "update": _upd, "mc_bruecke": _mcb_stand(), "xbox": _xb_stand()}


@app.get("/")
async def dcb_start_seite():
    s = dcb_status()
    zeilen = "".join(f"<li>{_html.escape(str(b['name']))} ({_html.escape(str(b['typ']))}): <b>{_html.escape(b['status'])}</b></li>" for b in s["bots"])
    return HTMLResponse(f"<!doctype html><meta charset=utf-8><title>Devsven Botserver</title><body style='font-family:sans-serif;background:#0b1220;color:#dde'>"
                        f"<h2>Devsven Botserver</h2><p>Version {bot_version()} · Jarvis {'online' if s['jarvis']['online'] else 'nicht erreichbar'}"
                        f" · devsven.de {'verbunden' if s['devsven']['verbunden'] else 'nicht verbunden'}</p><ul>{zeilen or '<li>Noch keine Bots</li>'}</ul>"
                        "<p>Steuern über Jarvis (Fenster Discord-Bots) oder devsven.de (Inhalte → Discord-Bots).</p></body>")


@app.get("/api/status")
async def dcb_status_get():
    return JSONResponse(dcb_status())


@app.get("/api/werkzeuge")
async def dcb_werkzeuge():
    return JSONResponse({"werkzeuge": [{k: t.get(k) for k in ("name", "desc", "params", "risk", "group")} for t in TOOLS.values()]})


@app.post("/api/werkzeug")
async def dcb_werkzeug(request: Request):
    """Jarvis führt ein discord_*-Werkzeug aus (Rückfragen/Freigaben hat Jarvis schon erledigt)."""
    d = await request.json()
    name, args, ctx = str(d.get("name") or ""), d.get("args") or {}, d.get("ctx") or {}
    t = TOOLS.get(name)
    if not t:
        return JSONResponse({"fehler": f"Werkzeug „{name}“ gibt es auf dem Botserver nicht (Botserver aktualisieren?)."})
    try:
        res = await t["fn"](args if isinstance(args, dict) else {}, ctx if isinstance(ctx, dict) else {})
    except Exception as exc:  # noqa: BLE001
        print(f"[Bots] Werkzeug {name}: {exc!r}", flush=True)
        res = {"fehler": str(exc)[:300]}
    return JSONResponse({"ergebnis": res}, headers={"Cache-Control": "no-store"})


def _umzug_daten() -> dict:
    s = _secrets_load()
    kv = {r["k"]: _kv_get(r["k"]) for r in _q("SELECT k FROM kv")
          if r["k"].startswith(UMZUG_KV_PRE) or r["k"] in UMZUG_KV}
    return {"secrets": {k: s[k] for k in UMZUG_SECRETS if k in s}, "kv": kv}


async def _bots_neu_starten() -> None:
    for bid in list(_dc_run):
        try:
            await asyncio.wait_for(dc_stop(bid), 10)
        except Exception:  # noqa: BLE001
            pass
    _dc_player.clear()
    for b in _dc_bots():
        if b.get("autostart", True):
            try:
                await dc_start(b["id"])
            except Exception as exc:  # noqa: BLE001
                print(f"[Bots] Start {b.get('name')}: {exc!r}", flush=True)
    _dc_sync["naechst"] = 0.0


@app.post("/api/umzug")
async def dcb_umzug(request: Request):
    """Jarvis gibt seine Discord-Bots ab: Tokens, Einstellungen, Automatik, Verläufe, Zugänge (devsven, Spotify, KI)."""
    d = await request.json()
    sec, kv = d.get("secrets") or {}, d.get("kv") or {}
    s = _secrets_load()
    for k in UMZUG_SECRETS:
        if k in sec:
            s[k] = sec[k]
    jv = d.get("jarvis") or {}
    url = str(jv.get("url") or "").strip().rstrip("/")
    if not url and jv.get("port") and request.client:
        host = request.client.host
        url = f"https://{'[' + host + ']' if ':' in host else host}:{int(jv['port'])}"
    if url:
        s["jarvis"] = {"url": url, "insecure": bool(jv.get("insecure", True))}
    _secrets_save(s)
    n = 0
    for k, v in kv.items():
        if isinstance(k, str) and (k.startswith(UMZUG_KV_PRE) or k in UMZUG_KV):
            _kv_set(k, v)
            n += 1
    _kv_set("sp_rt_gemeldet", s.get("spotify_refresh_token", ""))
    event(f"Umzug von Jarvis: {len(_dc_bots())} Bots, {n} Einträge übernommen, Jarvis unter {url or '?'}")
    asyncio.create_task(_bots_neu_starten())
    return JSONResponse({"ok": True, "bots": len(_dc_bots()), "eintraege": n, "jarvis_url": url})


@app.get("/api/export")
async def dcb_export():
    """Alles zurück an Jarvis (wenn die Bots wieder in Jarvis laufen sollen)."""
    return JSONResponse(_umzug_daten(), headers={"Cache-Control": "no-store"})


@app.post("/api/bots/aus")
async def dcb_bots_aus():
    """Beim Zurückholen: Bots hier stoppen und nicht mehr automatisch starten (sonst laufen sie doppelt)."""
    for bid in list(_dc_run):
        try:
            await asyncio.wait_for(dc_stop(bid), 10)
        except Exception:  # noqa: BLE001
            pass
    bl = _dc_bots()
    for b in bl:
        b["autostart"] = False
    _dc_save_bots(bl)
    _kv_set("dcb_abgegeben", time.time())
    return JSONResponse({"ok": True})


@app.post("/api/ki")
async def dcb_ki(request: Request):
    """Jarvis hat seine KI-Zugänge geändert: übernehmen, ohne die Bots neu zu starten. Eigene Schlüssel (ki_eigen) bleiben."""
    ki = [c for c in ((await request.json()).get("ki") or []) if isinstance(c, dict) and c.get("url") and c.get("model")]
    if not ki:
        return JSONResponse({"ok": False, "fehler": "Keine KI in der Liste."})
    s = _secrets_load()
    if s.get("ki") != ki:
        s["ki"] = ki
        _secrets_save(s)
        event(f"KI-Zugänge von Jarvis übernommen ({len(ki)})")
    return JSONResponse({"ok": True, "anzahl": len(ki)})


@app.post("/api/jarvis")
async def dcb_jarvis(request: Request):
    d = await request.json()
    s = _secrets_load()
    s["jarvis"] = {"url": str(d.get("url") or "").strip().rstrip("/"), "insecure": bool(d.get("insecure", True))}
    _secrets_save(s)
    r = await _jv_call("ping")
    return JSONResponse({"ok": True, "online": bool(r)})


@app.post("/api/alarm")
async def dcb_alarm(request: Request):
    """App-Überwachung in Jarvis meldet Störungen → Ankündigung in Discord (wie vorher in Jarvis)."""
    d = await request.json()
    if d.get("art") == "clear":
        alarm_clear(str(d.get("key") or ""))
    else:
        alarm_raise(str(d.get("key") or ""), str(d.get("level") or ""), str(d.get("source") or ""), str(d.get("text") or ""))
    return JSONResponse({"ok": True})


@app.post("/api/spotify")
async def dcb_spotify(request: Request):
    """Jarvis meldet einen neuen Spotify-Schlüssel (Spotify tauscht ihn manchmal aus, beide Seiten bleiben gleich)."""
    d = await request.json()
    s = _secrets_load()
    for k in ("spotify_client_id", "spotify_refresh_token"):
        if d.get(k):
            s[k] = d[k]
    _secrets_save(s)
    _sptok.clear()
    _kv_set("sp_rt_gemeldet", s.get("spotify_refresh_token", ""))
    return JSONResponse({"ok": True})


# ---------------- Brücke: regelmäßig bei Jarvis melden ----------------
def _yt_cookies_schreiben(text: str, h: str) -> None:
    """YouTube-Cookies von Jarvis übernehmen. Die Kopie bleibt hier, auch wenn Jarvis oder HA ausfallen."""
    if not text.startswith("# Netscape HTTP Cookie File"):
        return
    DC_DIR.mkdir(parents=True, exist_ok=True)
    (DC_DIR / "cookies.txt").write_text(text, encoding="utf-8")
    _kv_set("yt_hash", h)
    print("[Bots] YouTube-Cookies von Jarvis übernommen.", flush=True)


def _bs_heim(quelle: str) -> dict | None:
    """Heimweg: Jarvis lässt Home Assistant zuhause den Ton holen, der Bot spielt ihn von Jarvis (läuft im Hilfs-Thread)."""
    c = _jv_conf()
    if not c["url"] or _jv.get("online") is False:
        return None
    with httpx.Client(timeout=60.0, verify=not c["insecure"], follow_redirects=True) as hc:
        r = hc.post(c["url"] + "/j/discord/bruecke", json={"art": "heim_ton", "quelle": quelle},
                    headers={"X-Bot-Key": c["key"], "User-Agent": "DiscordBotServer/1.0"})
    j = r.json() if r.status_code == 200 else {"fehler": f"HTTP {r.status_code}"}
    if not isinstance(j, dict) or j.get("fehler") or not j.get("pfad"):
        raise RuntimeError(str((j or {}).get("fehler") or "keine Antwort"))
    # ffmpeg prüft das Zertifikat sonst selbst: Jarvis hat ein eigenes Zertifikat bzw. wird per IP erreicht
    # -> „certificate verify failed“, kein Ton (Sven 18.12.). Gleiche Regel wie die Brücke oben (verify=not insecure).
    from urllib.parse import urlsplit  # noqa: PLC0415
    host = urlsplit(c["url"]).hostname or ""
    ip = bool(_re.fullmatch(r"[0-9.]+|[0-9a-fA-F:]+", host))
    return {**j, "stream": c["url"] + j["pfad"], "tls_aus": bool(c["insecure"]) or ip}


_dc_heim_fn = _bs_heim


async def _jv_loop() -> None:
    await asyncio.sleep(5)
    while True:
        try:
            if _jv_conf()["url"]:
                yt = _dc_yt_status()
                r = await _jv_call("ping", status={"version": bot_version(), "bots": dcb_status()["bots"], "yt": yt},
                                   yt_hash=_kv_get("yt_hash", "") if yt.get("cookies") else "")
                if r:
                    if r.get("yt_cookies"):
                        _yt_cookies_schreiben(str(r["yt_cookies"]), str(r.get("yt_hash") or ""))
                    await _jv_flush()
                    s = _secrets_load()
                    rt = s.get("spotify_refresh_token", "")
                    if rt and rt != (_kv_get("sp_rt_gemeldet", "") or ""):  # hier ausgetauscht → Jarvis mitteilen
                        x = await _jv_call("spotify", spotify_refresh_token=rt)
                        if x and x.get("ok"):
                            _kv_set("sp_rt_gemeldet", rt)
        except Exception as exc:  # noqa: BLE001
            print(f"[Bots] Brücke: {exc!r}", flush=True)
        await asyncio.sleep(60 if _jv["online"] else 120)


# ---------------- Selbst-Update (wie Jarvis: im Hintergrund, wenn gerade keine Musik läuft) ----------------
_upd: dict = {"neu": "", "seit": 0.0, "t": 0.0, "fehler": ""}


async def _upd_neu() -> str:
    async with httpx.AsyncClient(timeout=20.0) as c:
        r = await c.get(f"https://api.github.com/repos/{DCB_REPO}/commits/{DCB_BRANCH}",
                        headers={"Accept": "application/vnd.github+json", "User-Agent": "DiscordBotServer"})
    sha = (r.json() or {}).get("sha", "") if r.status_code == 200 else ""
    return sha if _re.match(r"^[0-9a-f]{40}$", sha or "") else ""


# Versionsnummer X.Y.N statt Commit-Kürzel (wie Jarvis): X.Y in version-basis.txt, N zählt jeden Merge auf main,
# der Workflow version-tag.yml setzt das Tag vX.Y.N. Hier: Stand -> Nummer über die Tags (Platte als Zwischenspeicher).
VTAGS_CACHE = DATA_DIR / "version_tags.json"
_vtags: dict = {"map": None, "t": 0.0}


def _vtags_map() -> dict:
    if _vtags["map"] is None:
        try:
            _vtags["map"] = dict(_json.loads(VTAGS_CACHE.read_text(encoding="utf-8")).get("map") or {})
        except (OSError, ValueError, AttributeError, TypeError):
            _vtags["map"] = {}
    return _vtags["map"]


async def _vtags_refresh() -> None:
    _vtags_map()
    if time.time() - _vtags["t"] < 300:
        return
    _vtags["t"] = time.time()
    try:
        async with httpx.AsyncClient(timeout=10.0) as c:
            r = await c.get(f"https://api.github.com/repos/{DCB_REPO}/git/matching-refs/tags/v",
                            headers={"Accept": "application/vnd.github+json", "User-Agent": "DiscordBotServer"})
        if r.status_code != 200:
            return
        m = {}
        for x in r.json() or []:
            name, sha = str(x.get("ref", "")).rsplit("/", 1)[-1], str((x.get("object") or {}).get("sha", ""))
            if _re.fullmatch(r"v\d+\.\d+\.\d+", name) and _re.fullmatch(r"[0-9a-f]{40}", sha):
                m[sha] = name[1:]
        if m:
            _vtags["map"] = m
            VTAGS_CACHE.parent.mkdir(parents=True, exist_ok=True)
            VTAGS_CACHE.write_text(_json.dumps({"t": int(time.time()), "map": m}), encoding="utf-8")
    except (httpx.HTTPError, ValueError, OSError):
        pass


def _vname(sha: str) -> str:
    """Lesbare Version zu einem Stand ("1.0.3"), sonst das Commit-Kürzel."""
    sha = (sha or "").strip()
    if not sha or sha == "dev":
        return sha
    m = _vtags_map()
    return m.get(sha) or next((v for k, v in m.items() if len(sha) >= 7 and k.startswith(sha)), "") or sha[:7]


def bot_version() -> str:
    """Version dieses Botservers für Anzeigen (Status, Jarvis, devsven, Konsole)."""
    return _vname(BOT_VERSION)


def dcb_update_anfordern(sha: str, grund: str) -> None:
    _rad_merken()
    (DATA_DIR / "selfupdate.req").write_text(f"{sha}\n{grund}\n", encoding="utf-8")
    event(f"Update auf {_vname(sha)} ({grund}): Bots stoppen kurz und starten neu.")
    _dcb_beenden(42)


async def _upd_loop() -> None:
    await asyncio.sleep(120)
    while True:
        try:
            sha = await _upd_neu()
            await _vtags_refresh()
            _upd.update(t=time.time(), fehler="")
            if sha and BOT_VERSION not in ("dev", sha[:12]) and not sha.startswith(BOT_VERSION):
                if _upd["neu"] != sha:
                    _upd.update(neu=sha, seit=time.time())
                # Radio zählt nicht: es läuft endlos und geht nach dem Update von selbst weiter
                spielt = any(p.get("cur") and not p["cur"].get("radio") and not p.get("pause_t") for p in _dc_player.values())
                nacht = _dt.datetime.now(_tz()).hour == 4
                if DCB_AUTOUPDATE and (not spielt or (nacht and time.time() - _upd["seit"] > 6 * 3600)):
                    dcb_update_anfordern(sha, "automatisch")
        except Exception as exc:  # noqa: BLE001
            _upd.update(fehler=str(exc)[:200], t=time.time())
        await asyncio.sleep(1800)


# ---------------- Brücke Minecraft → devsven.de (23.12.2026, server/mc_bruecke.py) ----------------
# Die Minecraft-Server auf diesem Rechner fragen http://127.0.0.1:8791 statt der Webseite. Zur Webseite geht alle paar Sekunden EIN Aufruf.
DCB_MC_PORT = int(_env("DCB_MC_PORT", "8791") or 8791)
_mcb: dict = {"b": None}


def _mcb_basis() -> str:
    x = _dsv_sys()
    return (_re.sub(r"/_scripts/.*$", "", _sys_http_url(x["url"]).rstrip("/")) if x else "") or "https://devsven.de"


def _mcb_start() -> None:
    if DCB_MC_PORT <= 0:
        return
    try:
        import mc_bruecke  # noqa: PLC0415
        waechter = _env("DCB_START_PID", "")   # start.sh: gleiche Nummer auch nach einem Update, die Brücke läuft solange weiter
        _mcb["b"] = (mc_bruecke.starten_eigen(_mcb_basis, bot_version, DCB_MC_PORT, DATA_DIR, int(waechter)) if waechter.isdigit()
                     else mc_bruecke.starten(_mcb_basis, bot_version, port=DCB_MC_PORT))
    except Exception as exc:  # noqa: BLE001 - die Bots laufen auch ohne Brücke
        event(f"Minecraft-Brücke nicht gestartet: {exc}")


def _mcb_stand() -> dict | None:
    b = _mcb["b"]
    return {"port": DCB_MC_PORT, "laeuft": b.laeuft, **b.stand()} if b else None


# ---------------- Xbox-Freund-Bot (25.12.2026, server/xbox_bot.py) ----------------
# Eigener Prozess in data/xboxbot/, eigener Thread. Einstellungen und Befehle kommen von devsven.de › System › Xbox-Bot.
_xb: dict = {"b": None, "m": None}


def _xb_start() -> None:
    try:
        import xbox_bot  # noqa: PLC0415
        b = xbox_bot.XboxBot(DATA_DIR / "xboxbot")
        b.starten()
        _xb.update(b=b, m=xbox_bot)
    except Exception as exc:  # noqa: BLE001 - die Discord-Bots laufen auch ohne ihn
        event(f"Xbox-Bot nicht gestartet: {exc}")


def _xb_stand() -> dict | None:
    return _xb["b"].stand() if _xb["b"] else None


def _xb_text() -> str:
    return _xb["m"].text(_xb["b"].stand()) if _xb["b"] else "läuft nicht"


# ---------------- Einträge in der Konsole: Verbindungen (23.12.2026) ----------------
# Gemeldet wird nur ein Wechsel, der zwei Prüfungen lang hält. Kurze Aussetzer füllen die Konsole sonst.
_mld: dict = {"ist": {}, "kandidat": {}}


def _melder_stand() -> dict:
    """Name -> (geht, Grund), nur was schon einmal geprüft wurde. devsven.de meldet der Abgleich selbst."""
    o = {}
    if _jv_conf()["url"] and _jv["t"]:
        o["Jarvis"] = (bool(_jv["online"]), str(_jv["fehler"] or ""))
    for b in _dc_bots():
        r = _dc_run.get(b["id"]) or {}
        st = _dc_status(b["id"])
        if st in ("online", "aus", "fehler"):
            o[f"Bot {b.get('name')}"] = (st == "online", str(r.get("fehler") or st))
    return o


def _melder_pruefen() -> None:
    neu = _melder_stand()
    for k, (gut, grund) in neu.items():
        if _mld["ist"].get(k) == gut:
            _mld["kandidat"].pop(k, None)
        elif _mld["kandidat"].get(k) != gut:
            _mld["kandidat"][k] = gut
        else:
            erst = k not in _mld["ist"]
            _mld["ist"][k] = gut
            _mld["kandidat"].pop(k, None)
            if erst and k.startswith("Bot ") and (gut or grund == "aus"):
                continue   # „online“ meldet der Bot beim Start selbst, abgeschaltete Bots sind kein Fehler
            if gut:
                event(f"{k}: {'verbunden' if erst else 'wieder verbunden'}")
            else:
                event(f"{k}: nicht verbunden ({' '.join(grund.split())[:160] or 'ohne Grund'})")


async def _melder_loop() -> None:
    while True:
        await asyncio.sleep(15)
        try:
            _melder_pruefen()
        except Exception as exc:  # noqa: BLE001
            event(f"Konsole: {exc!r}")


# ---------------- AMP-Konsole ----------------
KONSOLE_BEFEHLE = (("status", "Überblick über alles"), ("bots", "alle Bots mit Zustand"), ("start NAME", "Bot starten"), ("stop NAME", "Bot anhalten"),
                   ("neustart NAME", "Bot neu starten"), ("schluessel", "Schlüssel für Jarvis anzeigen"), ("jarvis ADRESSE", "Adresse von Jarvis ändern"),
                   ("xbox start|stop|neustart", "Xbox-Freund-Bot steuern"),
                   ("update", "neue Version holen"), ("stop", "Botserver beenden"))


def _tafel(titel: str, zeilen) -> str:
    """Überschrift und Zeilen (Name, Wert) mit gerader zweiter Spalte"""
    zeilen = [(str(n), str(w)) for n, w in zeilen]
    breit = max((len(n) for n, _ in zeilen), default=0) + 2
    return "\n".join([f"──── {titel} " + "─" * max(4, 50 - len(titel)), *[f"  {n:<{breit}}{w}".rstrip() for n, w in zeilen], "─" * 56])


def _mcb_text() -> str:
    m = _mcb_stand()
    if not m:
        return "ausgeschaltet" if DCB_MC_PORT <= 0 else "läuft nicht"
    if not m["laeuft"]:
        return f"läuft nicht: {m['fehler'] or 'ohne Grund'}"
    if m["fehler"]:
        return f"läuft, aber devsven.de antwortet nicht ({m['fehler']})"
    return "läuft, " + (f"{m['server']} Server, je Minute {m['abfragen_min']:g} Abfragen in {m['aufrufe_min']:g} Aufrufen" if m["server"] else "noch kein Minecraft-Server verbunden")


def _status_tafel() -> str:
    s = dcb_status()
    j, d = s["jarvis"], s["devsven"]
    an = sum(b["status"] == "online" for b in s["bots"])
    wart = f", {j['warteschlange']} Einträge warten" if j["warteschlange"] else ""
    return _tafel(f"Devsven Botserver {s['version']}", [
        ("Bots", f"{an} von {len(s['bots'])} online" + (f", {s['spielt']} mit Musik" if s["spielt"] else "")),
        ("Jarvis", (f"{'online' if j['online'] else 'nicht erreichbar'} ({j['url']})" if j["url"] else "keine Adresse") + wart),
        ("devsven.de", "verbunden" if d["ok"] else (d["fehler"] or "nicht verbunden")),
        ("KI", ", ".join(c["anbieter"] or "?" for c in s["ki"]) or "nur über Jarvis"),
        ("Minecraft-Brücke", _mcb_text()),
        ("Xbox-Bot", _xb_text())])


def _bots_tafel() -> str:
    bots = dcb_status()["bots"]
    return _tafel("Bots", [(b["name"], " · ".join(x for x in (b["status"], f"{b['server']} Server", b["typ"], b["fehler"]) if x)) for b in bots]
                  or [("Noch keine Bots", "Umzug in Jarvis starten")])


async def _konsole(zeile: str) -> None:
    t = zeile.strip()
    cmd, _, rest = t.partition(" ")
    cmd, rest = cmd.lower(), rest.strip()
    if not cmd:
        return
    if cmd in ("hilfe", "help", "?"):
        print(_tafel("Befehle", KONSOLE_BEFEHLE), flush=True)
    elif cmd == "status":
        print(_status_tafel(), flush=True)
    elif cmd == "bots":
        print(_bots_tafel(), flush=True)
    elif cmd == "xbox":
        if rest and not (_xb["b"] and rest.lower() in ("start", "stop", "neustart") and _xb["b"].befehl(rest.lower())):
            print("So geht es: xbox start, xbox stop oder xbox neustart.", flush=True)
            return
        print(f"Xbox-Bot: {rest.lower() + ' angenommen' if rest else _xb_text()}", flush=True)
    elif cmd in ("start", "neustart", "stop") and rest:
        b = _dc_bot(rest)
        if not b:
            print(f"Bot „{rest}“ nicht gefunden.", flush=True)
            return
        if cmd != "start":
            await dc_stop(b["id"])
        r = await dc_start(b["id"]) if cmd != "stop" else {"meldung": "gestoppt"}
        print(f"{b['name']}: {r.get('meldung') or r.get('fehler') or 'ok'}", flush=True)
    elif cmd in ("schluessel", "schlüssel", "key"):
        print(f"Schlüssel für Jarvis: {_bot_key()}", flush=True)
    elif cmd == "jarvis" and rest:
        s = _secrets_load()
        s["jarvis"] = {"url": rest.rstrip("/"), "insecure": True}
        _secrets_save(s)
        r = await _jv_call("ping")
        print(f"Jarvis-Adresse gespeichert: {rest} ({'erreichbar' if r else 'nicht erreichbar: ' + _jv['fehler']})", flush=True)
    elif cmd == "update":
        sha = await _upd_neu()
        if not sha:
            print("GitHub nicht erreichbar.", flush=True)
        elif sha.startswith(BOT_VERSION):
            print("Schon aktuell.", flush=True)
        else:
            dcb_update_anfordern(sha, "Konsole")
    elif cmd in ("stop", "exit", "quit"):
        print("Botserver wird beendet ...", flush=True)
        _dcb_beenden(0)
    else:
        print(f"Den Befehl „{t}“ gibt es nicht. „hilfe“ zeigt alle Befehle.", flush=True)


def _konsole_lesen(loop) -> None:
    for zeile in _sys.stdin:
        asyncio.run_coroutine_threadsafe(_konsole(zeile), loop)


_server_ref: dict = {}
_EXIT = {"code": 0}


DCB_STOP_MAX = 6.0  # Sekunden: so lange darf das Beenden höchstens dauern (AMP „Stop“ soll nicht ewig hängen)


def _dcb_pot_aus() -> None:
    """Token-Helfer (Deno) mit beenden, sonst wartet AMP beim Stoppen auf ihn."""
    pr = _dc_pot_st.get("proc")
    if pr is not None and pr.poll() is None:
        try:
            pr.kill()
        except Exception:  # noqa: BLE001
            pass


def _dcb_beenden(code: int) -> None:
    _EXIT["code"] = code
    srv = _server_ref.get("srv")
    if code == 0:  # gewolltes Beenden (AMP „Stop“): start.sh startet dann nicht neu, auch wenn AMP hart beendet
        try:
            (Path(os.environ.get("DCB_DATA_DIR") or ".") / "stop.req").write_text(str(time.time()), encoding="ascii")
        except Exception:  # noqa: BLE001
            pass
    _dcb_pot_aus()
    if _xb["b"]:
        _xb["b"].beenden()

    def _notaus():  # hängt etwas (Sprachverbindung, yt-dlp im Hilfs-Thread, offene Verbindung): hart beenden
        time.sleep(DCB_STOP_MAX)
        print(f"Botserver beendet (nach {int(DCB_STOP_MAX)} s hart beendet).", flush=True)
        _dcb_pot_aus()
        if _xb["b"]:
            _xb["b"].toeten(0)
        os._exit(code)

    threading.Thread(target=_notaus, daemon=True, name="notaus").start()
    if srv:
        srv.should_exit = True
    else:
        os._exit(code)


@app.on_event("startup")
async def _dcb_startup() -> None:
    if os.environ.get("JARVIS_DISCORD_OFF"):
        return
    asyncio.create_task(_jv_loop())
    asyncio.create_task(_upd_loop())
    asyncio.create_task(_vtags_refresh())
    _mcb_start()
    _xb_start()
    asyncio.create_task(_melder_loop())
    asyncio.create_task(_kis_loop())
    if _sys.stdin and not _sys.stdin.isatty() and os.environ.get("DCB_KONSOLE", "1") == "1":
        threading.Thread(target=_konsole_lesen, args=(asyncio.get_running_loop(),), daemon=True).start()


# ---------------- Start ----------------
def _zertifikat() -> tuple[str, str] | None:
    """Eigenes Zertifikat (wie Jarvis): HTTPS, Jarvis prüft den Schlüssel, nicht das Zertifikat."""
    d = DATA_DIR / "cert"
    crt, key = d / "server.crt", d / "server.key"
    if crt.exists() and key.exists():
        return str(crt), str(key)
    try:
        from cryptography import x509  # noqa: PLC0415
        from cryptography.hazmat.primitives import hashes, serialization  # noqa: PLC0415
        from cryptography.hazmat.primitives.asymmetric import ec  # noqa: PLC0415
        from cryptography.x509.oid import NameOID  # noqa: PLC0415
    except ImportError:
        return None
    d.mkdir(parents=True, exist_ok=True)
    k = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "discord-bot-server")])
    now = _dt.datetime.now(_dt.timezone.utc)
    c = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(k.public_key())
         .serial_number(x509.random_serial_number()).not_valid_before(now - _dt.timedelta(days=1))
         .not_valid_after(now + _dt.timedelta(days=3650)).sign(k, hashes.SHA256()))
    key.write_bytes(k.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
    os.chmod(key, 0o600)
    crt.write_bytes(c.public_bytes(serialization.Encoding.PEM))
    return str(crt), str(key)


def _adressen() -> list[str]:
    out = [x.strip() for x in _env("DCB_PUBLIC_HOST", "").split(",") if x.strip()]
    try:
        import socket  # noqa: PLC0415
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("1.1.1.1", 80))
        out.append(s.getsockname()[0])
        s.close()
    except OSError:
        pass
    return out or ["127.0.0.1"]


def main() -> None:
    import uvicorn  # noqa: PLC0415
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    cert = _zertifikat()
    proto = "https" if cert else "http"
    config = uvicorn.Config(app, host=_env("DCB_HOST", "0.0.0.0"), port=DCB_PORT, log_level=_env("DCB_LOG_LEVEL", "warning"),
                            ssl_certfile=cert[0] if cert else None, ssl_keyfile=cert[1] if cert else None, timeout_graceful_shutdown=3)
    srv = uvicorn.Server(config)
    _server_ref["srv"] = srv
    _bot_key()
    gen = not len(_env("DCB_KEY", "").strip()) >= 16

    async def _bereit():
        while not srv.started:
            await asyncio.sleep(0.2)
        _server_ref["basis"] = f"{proto}://{_adressen()[0]}:{DCB_PORT}"
        print(f"Discord-Bot-Server bereit: {', '.join(f'{proto}://{a}:{DCB_PORT}' for a in _adressen())}", flush=True)
        for _ in range(50):   # die Brücke startet nebenher
            if DCB_MC_PORT <= 0 or not _mcb["b"] or _mcb["b"].laeuft or _mcb["b"].fehler:
                break
            await asyncio.sleep(0.2)
        zeilen = [("Bots", f"{len(_dc_bots())} eingerichtet, starten jetzt" if _dc_bots() else "noch keine, Umzug in Jarvis starten"), ("Jarvis", _jv_conf()["url"] or "noch nicht verbunden"),
                  ("Minecraft-Brücke", _mcb_text())]
        if gen and not _jv_conf()["url"]:
            zeilen.append(("Schlüssel", "„schluessel“ zeigt den Schlüssel für Jarvis"))
        print(_tafel(f"Devsven Botserver {bot_version()}", [*zeilen, ("Befehle", "„hilfe“ zeigt alle Befehle")]), flush=True)

    async def _run():
        asyncio.get_running_loop().create_task(_bereit())
        await srv.serve()
    asyncio.run(_run())
    print("Botserver beendet.", flush=True)
    _dcb_pot_aus()
    if _xb["b"]:
        _xb["b"].toeten()
    os._exit(_EXIT["code"])  # nicht auf Hilfs-Threads warten (yt-dlp, Token-Helfer)


import hashlib

# ---------------- Tickets im Interface von devsven.de (/Interface/Tickets) ----------------
# Jede Nachricht in einem offenen Ticket-Kanal geht als Verlauf an devsven.de (kv dct_verlauf, nach dem Abgleich gekürzt).
# devsven.de schickt „ticket_befehle“ (antworten, schliessen, oeffnen, zuweisen, prio, verlauf). Jeder Befehl läuft genau einmal;
# das Ergebnis geht als „ticket_erledigt“ zurück. Antworten aus dem Interface tragen DCT_FUSS und werden nicht doppelt gespiegelt.
DCT_FUSS = "Antwort über devsven.de"
DCT_PRIO = {"niedrig": "⚪", "normal": "🔵", "hoch": "🟠", "dringend": "🔴"}
DCT_FELDER = ("nr", "bid", "gid", "server", "ch", "uid", "name", "kat", "offen", "t", "zu", "zu_von", "bewertung", "quelle", "web_id",
              "zugewiesen", "prio", "nachrichten", "wieder")


def _dct_msg(t: dict, msg, befehl: str = "") -> dict:
    emb = []
    for e in getattr(msg, "embeds", None) or []:
        x = " · ".join(s for s in (getattr(e, "title", "") or "", getattr(e, "description", "") or "") if s).strip()
        if x:
            emb.append(x[:1900])
    anh = [{"name": str(getattr(a, "filename", "") or "Datei")[:120], "url": str(getattr(a, "url", "") or ""),
            "bild": str(getattr(a, "content_type", "") or "").startswith("image/")} for a in (getattr(msg, "attachments", None) or [])]
    au = msg.author
    ts = getattr(msg, "created_at", None)
    return {"nr": int(t["nr"]), "mid": str(msg.id), "von": str(getattr(au, "display_name", "") or getattr(au, "name", ""))[:80],
            "uid": str(getattr(au, "id", "")), "bot": bool(getattr(au, "bot", False)), "text": str(msg.content or "")[:3900],
            "embeds": emb[:3], "anhaenge": anh[:10], "t": ts.timestamp() if ts else time.time(), "befehl": befehl}


def _dct_add(items: list) -> None:
    if not items:
        return
    q = _kv_get("dct_verlauf", []) or []
    q.extend(items)
    _kv_set("dct_verlauf", q[-1500:])


def _dct_ist_eigene(cl, msg) -> bool:
    me = getattr(cl, "user", None)
    if not me or getattr(msg.author, "id", None) != me.id:
        return False
    return any(getattr(getattr(e, "footer", None), "text", "") == DCT_FUSS for e in (msg.embeds or []))


_dct_prev_msg = _DCA_EV["message"]


async def _dct_ev_message(b, cl, msg):
    try:
        t = _dca_ticket_by_ch(msg.channel.id) if getattr(msg, "guild", None) else None
        if t and t.get("offen") and not _dct_ist_eigene(cl, msg):
            _dct_add([_dct_msg(t, msg)])
    except Exception as exc:  # noqa: BLE001
        print(f"[Discord] Ticket-Verlauf: {exc!r}", flush=True)
    return await _dct_prev_msg(b, cl, msg)


_DCA_EV["message"] = _dct_ev_message


def _dct_view(nr: int):
    discord = _dc_lib()
    v = discord.ui.View(timeout=None)
    v.add_item(discord.ui.Button(custom_id=f"dca:tk:zu:{nr}", label="Ticket schließen", emoji="🔒", style=discord.ButtonStyle.danger))
    return v


async def _dct_befehl(c: dict) -> dict:
    """Ein Befehl aus /Interface/Tickets."""
    discord = _dc_lib()
    was = str(c.get("was") or "")
    nr = int(_re.sub(r"\D", "", str(c.get("nr") or "0")) or 0)
    von = str(c.get("von") or "devsven.de").strip()[:60] or "devsven.de"
    t = next((x for x in _dca_tickets() if x.get("nr") == nr), None)
    if not t:
        return {"fehler": f"Ticket #{nr} gibt es nicht."}
    b = next((x for x in _dc_bots() if x["id"] == t.get("bid")), None) or _dc_bot("")
    if not b:
        return {"fehler": "Kein Bot für dieses Ticket."}
    cl = _dca_client(b)
    g = cl.get_guild(int(t["gid"])) if str(t.get("gid") or "").isdigit() else None
    if not g:
        return {"fehler": "Der Discord-Server des Tickets ist nicht erreichbar."}
    ch = g.get_channel(int(t["ch"])) if str(t.get("ch") or "").isdigit() else None
    if was == "oeffnen":
        if t.get("offen") and ch:
            return {"ok": True, "meldung": f"Ticket #{nr} ist schon offen."}
        m = g.get_member(int(t["uid"])) if str(t.get("uid") or "").isdigit() else None
        ch, team = await _dca_ticket_kanal(b, g, f"ticket-{nr:04d}-{t.get('name') or 'wieder'}", m, str(t.get("kat") or ""))
        t.update(ch=str(ch.id), offen=True, wieder=time.time())
        t.pop("zu", None)
        _dca_ticket_save(t)
        wer = " ".join(x for x in ((m.mention if m else ""), (team.mention if team else "")) if x)
        await ch.send(f"{wer}\n🔓 **Ticket #{nr} · {t.get('kat')}** wurde von {von} über devsven.de wieder geöffnet.".strip(), view=_dct_view(nr))
        _dca_log(b, g, "tickets", f"Ticket #{nr} wieder geöffnet (devsven.de): {ch.mention}", von)
        return {"ok": True, "meldung": f"Ticket #{nr} ist wieder offen: #{ch.name}", "ch": str(ch.id)}
    if not t.get("offen") or not ch:
        return {"fehler": f"Ticket #{nr} ist nicht offen."}
    if was == "schliessen":
        grund = str(c.get("grund") or "").strip()[:300]
        r = await dca_ticket_close(b, nr, None, f"über devsven.de von {von}" + (f": {grund}" if grund else ""))
        if r.get("ok"):
            t2 = next((x for x in _dca_tickets() if x.get("nr") == nr), None)
            if t2:
                t2["zu_von"] = von
                _dca_ticket_save(t2)
        return r
    if was == "antworten":
        text = str(c.get("text") or "").strip()[:3900]
        if not text:
            return {"fehler": "Leere Antwort."}
        em = discord.Embed(description=text, color=0x3FB6FF)
        em.set_author(name=f"{von} · devsven.de")
        em.set_footer(text=DCT_FUSS)
        ping = f"<@{t['uid']}>" if c.get("erwaehnen") and str(t.get("uid") or "").isdigit() else None
        m = await ch.send(content=ping, embed=em)
        e = _dct_msg(t, m, str(c.get("id") or ""))
        e.update(von=von, text=text, embeds=[], web=True)
        _dct_add([e])
        if t.get("web_id"):
            _dca_web_antwort(t, von, text)
        return {"ok": True, "meldung": f"Antwort in Ticket #{nr} gesendet.", "mid": str(m.id)}
    if was == "zuweisen":
        an = str(c.get("an") or "").strip()[:60]
        t["zugewiesen"] = an
        _dca_ticket_save(t)
        await ch.send(f"📌 Ticket #{nr} ist jetzt bei **{an}**." if an else f"📌 Ticket #{nr}: Zuweisung aufgehoben.")
        return {"ok": True, "meldung": f"Ticket #{nr}: " + (f"zugewiesen an {an}." if an else "Zuweisung aufgehoben.")}
    if was == "prio":
        p = str(c.get("prio") or "normal")
        if p not in DCT_PRIO:
            return {"fehler": "Priorität: niedrig, normal, hoch oder dringend."}
        t["prio"] = p
        _dca_ticket_save(t)
        await ch.send(f"{DCT_PRIO[p]} Priorität von Ticket #{nr}: **{p}**")
        return {"ok": True, "meldung": f"Ticket #{nr}: Priorität {p}."}
    if was == "verlauf":
        items = []
        async for m in ch.history(limit=500, oldest_first=True):
            items.append(_dct_msg(t, m))
        _dct_add(items)
        return {"ok": True, "meldung": f"Ticket #{nr}: {len(items)} Nachrichten geholt."}
    return {"fehler": f"Unbekannter Ticket-Befehl „{was}“."}


_dct_prev_raus = _dca_sync_raus


def _dca_sync_raus() -> dict:  # noqa: F811 - + Ticket-Verlauf, volle Ticketliste (bei Änderung), Ergebnisse der Ticket-Befehle
    out = _dct_prev_raus()
    v = (_kv_get("dct_verlauf", []) or [])[:150]
    if v:
        out["ticket_verlauf"] = v
    tk = [{k: t.get(k) for k in DCT_FELDER} for t in _dca_tickets()[-300:]]
    h = hashlib.md5(_json.dumps(tk, sort_keys=True, default=str).encode("utf-8")).hexdigest()
    if h != _dc_sync.get("dct_hash") or time.time() - float(_dc_sync.get("dct_t") or 0) > 300:
        out["tickets_voll"] = tk
        out["_dct_hash"] = h
    er = (_kv_get("dct_erledigt", []) or [])[:100]
    if er:
        out["ticket_erledigt"] = er
    return out


_dct_prev_rein = _dca_sync_rein


async def _dca_sync_rein(j: dict, raus: dict) -> None:  # noqa: F811 - + Ticket-Befehle aus /Interface/Tickets
    await _dct_prev_rein(j, raus)
    for k, n in (("dct_verlauf", len(raus.get("ticket_verlauf") or [])), ("dct_erledigt", len(raus.get("ticket_erledigt") or []))):
        if n:
            _kv_set(k, (_kv_get(k, []) or [])[n:])
    if "_dct_hash" in raus:
        _dc_sync["dct_hash"] = raus["_dct_hash"]
        _dc_sync["dct_t"] = time.time()
    for c in j.get("ticket_befehle") or []:
        if not isinstance(c, dict) or not str(c.get("id") or "").strip():
            continue
        cid = str(c["id"])[:40]
        fertig = _kv_get("dct_fertig", []) or []
        if cid in fertig:
            continue
        try:
            r = await _dct_befehl(c)
        except Exception as exc:  # noqa: BLE001
            r = {"fehler": str(exc)[:300]}
        _kv_set("dct_fertig", (fertig + [cid])[-500:])
        er = _kv_get("dct_erledigt", []) or []
        er.append({"id": cid, "nr": c.get("nr"), "was": c.get("was"), **r, "t": time.time()})
        _kv_set("dct_erledigt", er[-300:])


# ---------------- Tickets einfach einstellen: klare Felder + „Ticketsystem einrichten“ mit einem Klick ----------------
DCA_BEREICHE["tickets"]["text"] = ("So geht's: 1) Unten bei Einmal-Aktionen „🪄 Ticketsystem einrichten“ – legt Kategorie, Team-Rolle und "
                                   "Protokoll-Kanal an und postet den Ticket-Knopf. 2) Leute ins Team (Rolle geben). 3) Tickets bearbeiten "
                                   "in Discord oder auf devsven.de → Interface → Tickets (Verlauf, Antworten, Zuweisen, Priorität).")
for _f in DCA_BEREICHE["tickets"]["felder"]:
    _f.setdefault("hilfe", {"an": "Aus = der Ticket-Knopf öffnet keine neuen Tickets.",
                            "kategorie": "Hier entstehen die privaten Ticket-Kanäle. Leer = Kategorie „Tickets“ wird angelegt.",
                            "team": "Wer diese Rolle hat, sieht alle Tickets und darf sie schließen.",
                            "kategorien": "Je Zeile eine Art. Erscheint als Auswahl am Ticket-Knopf.",
                            "log_kanal": "Nach dem Schließen landet hier der Verlauf als Datei. Am besten ein Kanal nur fürs Team.",
                            "web": "Fehlermeldungen aus devsven.de werden automatisch zu Tickets.",
                            "web_kanal": "Optional: hier kommt ein Hinweis, wenn eine neue Fehlermeldung eintrifft."}.get(_f["k"], ""))

DCA_AKTIONEN.insert(0, {"id": "ticket_einrichten", "name": "Ticketsystem einrichten", "icon": "🪄", "paket": "9A",
                        "rechte": ["manage_channels", "manage_roles", "send_messages"],
                        "felder": [{"k": "kanal", "typ": "kanal", "name": "Wo der Ticket-Knopf hin soll (z. B. #support)", "pflicht": True},
                                   {"k": "team", "typ": "text", "name": "Team-Rolle (gibt es sie nicht, wird sie angelegt)", "std": "Ticket-Team"},
                                   {"k": "arten", "typ": "liste", "name": "Ticket-Arten (je Zeile)", "std": ["App-Fehler", "Firmware", "Frage"]},
                                   {"k": "text", "typ": "textarea", "name": "Text am Knopf",
                                    "std": "Brauchst du Hilfe? Wähle die Art und es öffnet sich ein privates Ticket nur für dich und das Team."}]})
DCA_AKT.update({a["id"]: a for a in DCA_AKTIONEN})


async def dct_einrichten(b: dict, g, w: dict) -> dict:
    """Alles für Tickets in einem Schritt: Kategorie, Team-Rolle, Protokoll-Kanal, Einstellungen, Ticket-Knopf."""
    discord = _dc_lib()
    if g is None:
        return {"fehler": "Kein Discord-Server gefunden."}
    ziel = _dca_ch(g, str(w.get("kanal") or ""))
    if not ziel:
        return {"fehler": "Den Kanal für den Ticket-Knopf finde ich nicht."}
    c = _dca_cfg(b)["tickets"]
    schritte = []
    tname = str(w.get("team") or "Ticket-Team").strip()[:90] or "Ticket-Team"
    team = _dca_rolle(g, c["team"]) or _dca_rolle(g, tname)
    if not team:
        team = await g.create_role(name=tname, mentionable=True, reason="Ticketsystem einrichten")
        schritte.append(f"Rolle @{team.name} angelegt")
    cat = _dca_ch(g, c["kategorie"], "kategorie") or next((x for x in g.categories if _pc_norm(x.name) == "tickets"), None)
    if not cat:
        cat = await g.create_category("Tickets", reason="Ticketsystem einrichten")
        schritte.append("Kategorie „Tickets“ angelegt")
    log = _dca_ch(g, c["log_kanal"])
    if not log:
        ow = {g.default_role: discord.PermissionOverwrite(view_channel=False),
              g.me: discord.PermissionOverwrite(view_channel=True, send_messages=True, attach_files=True),
              team: discord.PermissionOverwrite(view_channel=True, read_message_history=True)}
        log = await g.create_text_channel("ticket-protokoll", category=cat, overwrites=ow, reason="Ticketsystem einrichten")
        schritte.append("Kanal #ticket-protokoll angelegt (nur Team)")
    arten = _dca_wert({"typ": "liste"}, w.get("arten")) or c["kategorien"] or ["Frage"]
    _dca_set(b["id"], "tickets", {"an": True, "team": f"<@&{team.id}>", "kategorie": f"<#{cat.id}>", "log_kanal": f"<#{log.id}>", "kategorien": arten})
    r = await dca_ticket_panel(_dc_bot(b["id"]) or b, g, f"<#{ziel.id}>", str(w.get("text") or ""))
    if r.get("fehler"):
        return r
    schritte.append(f"Ticket-Knopf in #{ziel.name} gepostet")
    _dca_log(b, g, "tickets", "Ticketsystem eingerichtet: " + ", ".join(schritte), "devsven.de", posten=False)
    return {"ok": True, "meldung": "Ticketsystem fertig: " + ", ".join(schritte) + ". Bearbeiten: devsven.de → Interface → Tickets."}


_dct_prev_aktion = _dca_aktion


async def _dca_aktion(bot: str, was: str, w: dict, von: str = "Jarvis") -> dict:  # noqa: F811 - + Ticketsystem einrichten
    if was != "ticket_einrichten":
        return await _dct_prev_aktion(bot, was, w, von)
    try:
        b = _dca_bot_by_any(bot)
        cl = _dca_client(b)
        return await dct_einrichten(b, _dca_g_for(cl, dict(w or {})), dict(w or {}))
    except RuntimeError as exc:
        return {"fehler": str(exc)[:300]}
    except Exception as exc:  # noqa: BLE001
        print(f"[Discord] Ticketsystem einrichten: {exc!r}", flush=True)
        return {"fehler": f"Ging nicht: {str(exc)[:200]}"}



# ---------------- Eigene Cronjobs (angelegt auf devsven.de › System › Cronjobs, 18.12.2026) ----------------
# devsven.de schickt beim Abgleich die Liste „cronjobs“ (immer komplett) und „cron_jetzt“ (Knopf „Jetzt ausführen“).
# Der Botserver prüft alle 20 s, welche Jobs in dieser Minute dran sind (Cron mit 5 Teilen, Zeitzone wie die Automatik),
# und führt sie aus: Art „url“ = Adresse aufrufen (nur https, keine internen Adressen), Art „discord“ = ein Befehl wie
# von der Discord-Seite (Nachricht, Abspielen, Start/Stopp …). Ergebnisse gehen beim nächsten Abgleich als „cron_laeufe“ zurück.
import ipaddress as _ipaddress
import socket as _socket

DCC_DISCORD = {"nachricht", "play", "steuern", "start", "stop", "neustart", "beitreten", "verlassen", "aufraeumen", "rolle", "auto"}
DCC_METHODEN = ("GET", "POST", "HEAD")
_dcc_laeuft: set = set()


def _dcc_jobs() -> list:
    j = _kv_get("dcc_jobs", []) or []
    return [x for x in j if isinstance(x, dict) and x.get("id")]


def _dcc_adresse_ok(url: str) -> str:
    """Leer = in Ordnung, sonst Grund. Nur https und keine Adressen im eigenen Netz (Schutz für AMP-Panel & Co.)."""
    try:
        u = urlparse(url)
    except ValueError:
        return "Adresse ist ungültig."
    if u.scheme != "https" or not u.hostname:
        return "Nur https://-Adressen sind erlaubt."
    try:
        infos = _socket.getaddrinfo(u.hostname, u.port or 443, proto=_socket.IPPROTO_TCP)
    except OSError:
        return f"Den Namen „{u.hostname}“ finde ich nicht (DNS)."
    for i in infos:
        ip = _ipaddress.ip_address(i[4][0])
        if not ip.is_global or ip.is_multicast:
            return f"„{u.hostname}“ zeigt auf eine interne Adresse ({ip}) – nicht erlaubt."
    return ""


async def _dcc_url(job: dict) -> dict:
    url = str(job.get("url") or "").strip()
    grund = await asyncio.to_thread(_dcc_adresse_ok, url)
    if grund:
        return {"ok": False, "meldung": grund}
    m = str(job.get("methode") or "GET").upper()
    m = m if m in DCC_METHODEN else "GET"
    kopf = {"User-Agent": "Devsven-Bot-Server-Cron/1"}
    for z in str(job.get("kopf") or "").splitlines()[:10]:
        if ":" in z:
            k, v = z.split(":", 1)
            if k.strip():
                kopf[k.strip()[:60]] = v.strip()[:500]
    body = str(job.get("body") or "")
    to = max(5.0, min(300.0, float(job.get("timeout") or 30)))
    t0 = time.time()
    try:
        async with httpx.AsyncClient(timeout=to, follow_redirects=False) as hc:
            if m == "POST":
                if body.lstrip().startswith(("{", "[")):
                    kopf.setdefault("Content-Type", "application/json")
                elif body:
                    kopf.setdefault("Content-Type", "application/x-www-form-urlencoded")
                r = await hc.request(m, url, headers=kopf, content=body.encode("utf-8"))
            else:
                r = await hc.request(m, url, headers=kopf)
    except httpx.TimeoutException:
        return {"ok": False, "meldung": f"Keine Antwort nach {int(to)} s.", "ms": int((time.time() - t0) * 1000)}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "meldung": f"Nicht erreichbar: {str(exc)[:200] or type(exc).__name__}", "ms": int((time.time() - t0) * 1000)}
    ms = int((time.time() - t0) * 1000)
    text = ""
    if m != "HEAD":
        text = " ".join(r.text[:400].split())[:300]
    ok = r.status_code < 400
    return {"ok": ok, "status": r.status_code, "ms": ms, "meldung": (f"HTTP {r.status_code}" + (f" · {text}" if text else ""))[:300]}


async def _dcc_discord(job: dict) -> dict:
    c = job.get("befehl") if isinstance(job.get("befehl"), dict) else {}
    if str(c.get("aktion") or "") not in DCC_DISCORD:
        return {"ok": False, "meldung": "Diese Discord-Aktion geht als Cronjob nicht."}
    c = dict(c, von="Cronjob „" + str(job.get("name") or job.get("id")) + "“")
    t0 = time.time()
    r = await _dc_befehl(c)
    return {"ok": not r.get("fehler") and r.get("ok", True) is not False, "ms": int((time.time() - t0) * 1000),
            "meldung": str(r.get("fehler") or r.get("meldung") or "Erledigt.")[:300]}


_dcc_gemeldet: dict = {}


def _dcc_melden(job: dict, r: dict, wie: str) -> None:
    """Konsole: jeder Wechsel zwischen Erfolg und Fehler und jeder Start von Hand sofort, sonst höchstens einmal je Stunde."""
    jid, ok = str(job.get("id")), bool(r.get("ok"))
    war, t = _dcc_gemeldet.get(jid, (None, 0.0))
    if wie == "plan" and war == ok and time.time() - t < 3600:
        return
    _dcc_gemeldet[jid] = (ok, time.time())
    grund = "" if ok else ": " + " ".join(str(r.get("meldung") or "ohne Grund").split())[:160]
    print(f"[Cron] „{job.get('name') or jid}“ {'erledigt' if ok else 'fehlgeschlagen'}{grund}", flush=True)


async def dcc_ausfuehren(job: dict, wie: str = "plan") -> dict:
    jid = str(job.get("id"))
    if jid in _dcc_laeuft:
        return {"ok": False, "meldung": "Läuft noch vom letzten Mal."}
    _dcc_laeuft.add(jid)
    t = time.time()
    try:
        r = await (_dcc_discord(job) if job.get("art") == "discord" else _dcc_url(job))
    except Exception as exc:  # noqa: BLE001
        print(f"[Cron] {jid}: {exc!r}", flush=True)
        r = {"ok": False, "meldung": f"Fehler: {str(exc)[:200]}"}
    finally:
        _dcc_laeuft.discard(jid)
    _dcc_melden(job, r, wie)
    lauf = {"job": jid, "t": int(t), "wie": wie, "ok": bool(r.get("ok")), "status": r.get("status"), "ms": r.get("ms"), "meldung": r.get("meldung", "")}
    q = _kv_get("dcc_laeufe", []) or []
    q.append(lauf)
    _kv_set("dcc_laeufe", q[-300:])
    return lauf


async def _dcc_tick() -> None:
    now = _dca_now()
    slot = now.replace(second=0, microsecond=0)
    zuletzt = _kv_get("dcc_zuletzt", {}) or {}
    neu = False
    for job in _dcc_jobs():
        jid = str(job["id"])
        if not job.get("an", True) or float(zuletzt.get(jid) or 0) >= slot.timestamp():
            continue
        if not _dca_cron_ok(str(job.get("cron") or ""), slot):
            continue
        zuletzt[jid] = slot.timestamp()
        neu = True
        asyncio.create_task(dcc_ausfuehren(job, "plan"))
    if neu:
        _kv_set("dcc_zuletzt", {k: v for k, v in zuletzt.items() if any(str(j["id"]) == k for j in _dcc_jobs())})


async def _dcc_loop() -> None:
    while True:
        await asyncio.sleep(20)
        try:
            await _dcc_tick()
        except Exception as exc:  # noqa: BLE001
            print(f"[Cron] Planer: {exc!r}", flush=True)


@app.on_event("startup")
async def _dcc_startup() -> None:
    if os.environ.get("JARVIS_DISCORD_OFF"):
        return
    asyncio.create_task(_dcc_loop())


_dcc_prev_raus = _dca_sync_raus


def _dca_sync_raus() -> dict:  # noqa: F811 - + Ergebnisse der Cronjobs
    out = _dcc_prev_raus()
    out["cron_kann"] = 1
    q = (_kv_get("dcc_laeufe", []) or [])[:150]
    if q:
        out["cron_laeufe"] = q
    return out


_dcc_prev_rein = _dca_sync_rein


async def _dca_sync_rein(j: dict, raus: dict) -> None:  # noqa: F811 - + Cronjobs von devsven.de
    await _dcc_prev_rein(j, raus)
    n = len(raus.get("cron_laeufe") or [])
    if n:
        _kv_set("dcc_laeufe", (_kv_get("dcc_laeufe", []) or [])[n:])
    if isinstance(j.get("cronjobs"), list):
        jobs = []
        for x in j["cronjobs"][:200]:
            if isinstance(x, dict) and str(x.get("id") or "").strip():
                jobs.append({k: x.get(k) for k in ("id", "name", "an", "cron", "art", "url", "methode", "kopf", "body", "timeout", "befehl")})
        _kv_set("dcc_jobs", jobs)
    for c in j.get("cron_jetzt") or []:
        if not isinstance(c, dict) or not str(c.get("id") or "").strip():
            continue
        cid = str(c["id"])[:40]
        fertig = _kv_get("dcc_fertig", []) or []
        if cid in fertig:
            continue
        _kv_set("dcc_fertig", (fertig + [cid])[-300:])
        job = next((x for x in _dcc_jobs() if str(x["id"]) == str(c.get("job"))), None)
        if job:
            asyncio.create_task(dcc_ausfuehren(job, "hand"))


# ---------------------------------------------------------------------------------------------------------------------
# Minecraft-Chat (22.12.2026): Schreibt jemand in den Kanal, den devsven.de beim Abgleich als mc_chat_kanal nennt, geht die
# Nachricht sofort an devsven.de (Aktion mc_chat) und von dort ins Spiel. Vom Spiel nach Discord schickt das Plugin selbst.
# ---------------------------------------------------------------------------------------------------------------------
_mcc: dict = {"kanal": "", "gesehen": [], "schlange": None}
_mcc_prev_msg = _DCA_EV["message"]
_mcc_prev_rein = _dca_sync_rein


async def _dca_sync_rein(j: dict, raus: dict) -> None:  # noqa: F811 - + Kanal für den Minecraft-Chat
    await _mcc_prev_rein(j, raus)
    if "mc_chat_kanal" in j:
        _mcc["kanal"] = "".join(c for c in str(j.get("mc_chat_kanal") or "") if c.isdigit())


async def _mcc_senden() -> None:
    """Der Reihe nach, damit die Nachrichten im Spiel in der richtigen Reihenfolge stehen."""
    q = _mcc["schlange"]
    while not q.empty():
        d = q.get_nowait()
        try:
            await _dc_dsv("mc_chat", **d)
        except Exception as exc:  # noqa: BLE001
            print(f"[Discord] Minecraft-Chat: {exc!r}", flush=True)


async def _mcc_ev_message(b, cl, msg):
    try:
        a = msg.author
        if (_mcc["kanal"] and getattr(msg, "guild", None) and str(msg.channel.id) == _mcc["kanal"]
                and not getattr(msg, "webhook_id", None) and not a.bot and msg.id not in _mcc["gesehen"]):
            text = " ".join(str(msg.clean_content or "").split())
            if msg.attachments:
                text = (text + " [Anhang]").strip()
            if text:  # leer = Bot darf den Text nicht lesen; dann darf es ein anderer Bot versuchen
                _mcc["gesehen"] = (_mcc["gesehen"] + [msg.id])[-200:]
                if _mcc["schlange"] is None:
                    _mcc["schlange"] = asyncio.Queue(maxsize=50)
                    _mcc["lauf"] = None
                if not _mcc["schlange"].full():
                    _mcc["schlange"].put_nowait({"kanal": _mcc["kanal"], "discord_id": str(a.id), "name": str(a.display_name)[:32], "text": text[:256]})
                if _mcc["lauf"] is None or _mcc["lauf"].done():
                    _mcc["lauf"] = asyncio.create_task(_mcc_senden())
    except Exception as exc:  # noqa: BLE001
        print(f"[Discord] Minecraft-Chat: {exc!r}", flush=True)
    return await _mcc_prev_msg(b, cl, msg)


_DCA_EV["message"] = _mcc_ev_message


# ---------------- Minecraft-Ränge ↔ Discord-Rollen (/Interface/Minecraft → Berechtigungen) ----------------
# devsven.de ordnet jedem Minecraft-Rang vorhandene Discord-Rollen zu (hier wird nie eine Rolle angelegt).
# Hin: Rollen aller verbundenen Konten melden (mc_rollen). Zurück: wen beobachten (mc_konten) und wer eine Rolle
# bekommt oder verliert (mc_soll {discord_id: {geben: [Rollen, erste mögliche zählt], nehmen: [Rollen]}}).
# Verbunden wird im Spiel mit /verbinden, dann hier mit /minecraft <Code>. Ein devsven.de-Konto ist nicht nötig.
DCM_TAKT_S = 30.0  # Rollen neu lesen
DCM_VOLL_S = 300.0  # auch ohne Änderung wieder schicken
DCM_GEFAHR = ("administrator", "manage_guild", "manage_roles")  # Rollen mit diesen Rechten vergibt der Bot nie automatisch
_dcm: dict = {"t": 0.0, "mitglieder": {}, "rollen": [], "weg": [], "hash": "", "gesendet": 0.0, "log": {}}


def _dcm_konten() -> list[str]:
    ids = set(_dc_links()) | {str(x) for x in (_kv_get("discord_mc_konten", []) or [])}
    return sorted(i for i in ids if i.isdigit())


def _dcm_server():
    """Jeder Discord-Server einmal: (Client, Server) über alle laufenden Bots."""
    gesehen = set()
    for b in _dc_bots():
        cl = (_dc_run.get(b["id"]) or {}).get("client")
        if not cl or _dc_status(b["id"]) != "online":
            continue
        for g in cl.guilds:
            if g.id not in gesehen and not getattr(g, "unavailable", False):
                gesehen.add(g.id)
                yield cl, g


def _dcm_gebbar(g, r) -> bool:
    """Darf ein Bot diese Rolle vergeben? Irgendein laufender Bot auf dem Server mit „Rollen verwalten“ und höherer Rolle."""
    if r.is_default() or r.managed or any(getattr(r.permissions, k, False) for k in DCM_GEFAHR):
        return False
    return _dcm_geber(g.id, r.id) is not None


def _dcm_geber(gid: int, rid: int):
    """(Server, Rolle) aus Sicht des ersten Bots, der die Rolle vergeben darf."""
    for b in _dc_bots():
        cl = (_dc_run.get(b["id"]) or {}).get("client")
        if not cl or _dc_status(b["id"]) != "online":
            continue
        for g in cl.guilds:
            if g.id != gid or g.me is None or not g.me.guild_permissions.manage_roles:
                continue
            r = next((x for x in g.roles if x.id == rid), None)
            if r is not None and r < g.me.top_role:
                return g, r
    return None


async def _dcm_mitglied(cl, g, did: str):
    """Mitglied oder None (nicht auf dem Server). Ohne Mitglieder-Intent ist der Zwischenspeicher veraltet, dann immer frisch holen."""
    if getattr(cl.intents, "members", False):
        m = g.get_member(int(did))
        if m is not None:
            return m
    try:
        return await g.fetch_member(int(did))
    except Exception as exc:  # noqa: BLE001
        if getattr(exc, "status", 0) == 404:
            return None
        raise


async def dcm_rollen_lesen() -> None:
    """Rollen aller verbundenen Konten über alle laufenden Bots. Nicht lesbare Konten bleiben, wie sie waren."""
    mitglieder, rollen, unklar, da, gesehen = {}, {}, set(), set(), False
    for cl, g in _dcm_server():
        gesehen = True
        for r in g.roles:
            booster = bool(getattr(r, "is_premium_subscriber", lambda: False)())
            if not r.is_default() and (not r.managed or booster):
                rollen[str(r.id)] = {"id": str(r.id), "name": r.name[:100], "server": g.name[:100], "gebbar": _dcm_gebbar(g, r)}
        for did in _dcm_konten():
            try:
                m = await _dcm_mitglied(cl, g, did)
            except Exception:  # noqa: BLE001
                unklar.add(did)
                continue
            l = mitglieder.setdefault(did, [])
            if m is not None:
                da.add(did)
                l += [str(r.id) for r in m.roles if not r.is_default()]
    if not gesehen:
        return
    for did in unklar:
        if did in _dcm["mitglieder"]:
            mitglieder[did] = _dcm["mitglieder"][did]
            if did not in _dcm["weg"]:
                da.add(did)
        else:
            mitglieder.pop(did, None)
    _dcm.update(mitglieder={k: sorted(set(v)) for k, v in mitglieder.items()}, weg=sorted(k for k in mitglieder if k not in da),
                rollen=sorted(rollen.values(), key=lambda x: (x["server"], x["name"])), bereit=True)


async def dcm_soll(soll) -> int:
    """Rollen geben/nehmen, wie devsven.de es aus den Minecraft-Rängen berechnet hat. Mehrfach dasselbe schadet nicht."""
    n = 0
    if not isinstance(soll, dict):
        return 0
    for did, x in list(soll.items())[:200]:
        if not str(did).isdigit() or not isinstance(x, dict):
            continue
        for aktion in ("nehmen", "geben"):
            for rid in [str(r) for r in (x.get(aktion) or []) if str(r).isdigit()]:
                g0, r0 = next(((g, r) for _, g in _dcm_server() for r in g.roles if r.id == int(rid)), (None, None))
                if r0 is None or not _dcm_gebbar(g0, r0):
                    continue
                g, r = _dcm_geber(g0.id, r0.id)
                try:
                    m = await g.fetch_member(int(did))
                    hat = any(y.id == r.id for y in m.roles)
                    if aktion == "geben" and not hat:
                        await m.add_roles(r, reason="Minecraft-Rang (devsven.de)")
                    elif aktion == "nehmen" and hat:
                        await m.remove_roles(r, reason="Minecraft-Rang beendet (devsven.de)")
                    else:
                        n += 1  # schon so: nur neu lesen
                        if aktion == "geben":
                            break
                        continue
                    n += 1
                    event(f"Discord: {m.display_name} {'bekommt' if aktion == 'geben' else 'verliert'} Rolle {r.name} (Minecraft-Rang)")
                    if aktion == "geben":
                        break  # eine Rolle reicht
                except Exception as exc:  # noqa: BLE001
                    k = f"{did}:{rid}:{aktion}"
                    if getattr(exc, "status", 0) != 404 and _dcm["log"].get(k, 0) < time.time() - 3600:
                        _dcm["log"][k] = time.time()
                        print(f"[Discord] Minecraft-Rolle {r.name} {aktion}: {str(exc)[:150]}", flush=True)
    return n


_dcm_prev_raus = _dca_sync_raus


def _dca_sync_raus() -> dict:  # noqa: F811 - + Discord-Rollen für Minecraft-Ränge
    out = _dcm_prev_raus()
    if _dcm.get("bereit"):
        stand = {"mitglieder": _dcm["mitglieder"], "rollen": _dcm["rollen"], "weg": _dcm["weg"]}
        h = hashlib.md5(_json.dumps(stand, sort_keys=True).encode("utf-8")).hexdigest()
        if h != _dcm["hash"] or time.time() - _dcm["gesendet"] > DCM_VOLL_S:
            out["mc_rollen"] = stand
            out["_dcm_hash"] = h
    return out


_dcm_prev_rein = _dca_sync_rein


async def _dca_sync_rein(j: dict, raus: dict) -> None:  # noqa: F811 - + Discord-Rollen für Minecraft-Ränge
    await _dcm_prev_rein(j, raus)
    if "_dcm_hash" in raus:
        _dcm.update(hash=raus["_dcm_hash"], gesendet=time.time())
    try:
        if isinstance(j.get("mc_konten"), list):
            neu = sorted({str(x) for x in j["mc_konten"] if str(x).isdigit()})
            if neu != (_kv_get("discord_mc_konten", []) or []):
                _kv_set("discord_mc_konten", neu)
                _dcm["t"] = 0.0
        if await dcm_soll(j.get("mc_soll")):
            _dcm["t"] = 0.0  # gleich neu lesen, damit devsven.de es bestätigt sieht
        if time.time() - _dcm["t"] >= DCM_TAKT_S:
            _dcm["t"] = time.time()
            await dcm_rollen_lesen()
    except Exception as exc:  # noqa: BLE001
        print(f"[Discord] Rollen für Minecraft: {exc!r}", flush=True)


def _dcm_code(code) -> str:
    return _re.sub(r"[^A-Za-z0-9]", "", str(code or "")).upper()[:12]


async def dcm_code_name(uid, code: str) -> tuple[str, str]:
    """(Minecraft-Name zum Code, Fehlertext)"""
    try:
        return str((await _dc_dsv("mc_code", code=_dcm_code(code), discord_id=str(uid))).get("name") or ""), ""
    except DsvError as exc:
        return "", f"Das ging nicht: {exc}"


async def dcm_verbinden(uid, name: str, code: str) -> str:
    """/minecraft <Code>: Minecraft-Konto mit dem Discord-Konto verbinden."""
    try:
        j = await _dc_dsv("mc_verbinden", code=_dcm_code(code), discord_id=str(uid), discord_name=str(name)[:80])
    except DsvError as exc:
        return f"Das ging nicht: {exc}"
    _kv_set("discord_mc_konten", sorted({*(_kv_get("discord_mc_konten", []) or []), str(uid)}))
    _dcm["t"] = 0.0
    dc_sync_anstossen()
    return (f"✅ Verbunden mit Minecraft-Konto **{_dc_md(j.get('name') or '')}**. Dein Rang kommt in etwa einer Minute im Spiel an. "
            "Trennen kannst du mit **/minecraft-trennen**.")


async def dcm_trennen(uid) -> str:
    try:
        j = await _dc_dsv("mc_trennen", discord_id=str(uid))
    except DsvError as exc:
        return f"Das ging nicht: {exc}"
    dc_sync_anstossen()
    return f"Getrennt von Minecraft-Konto **{_dc_md(j.get('name') or '')}**." if j.get("name") else "Es war kein Minecraft-Konto verbunden."


def _dc_md(t) -> str:
    return _re.sub(r"([\\*_`~|>])", r"\\\1", str(t))[:80]


def _dcm_frage(uid, name: str, mc: str, code: str) -> dict:
    """Rückfrage mit Knopf. Ohne sie könnte jemand anderes seinen Code schicken und bekäme im Spiel deinen Rang."""
    view = discord.ui.View(timeout=300)
    ja = discord.ui.Button(label="Ja, verbinden", style=discord.ButtonStyle.success)

    async def klick(i2):
        if str(i2.user.id) != str(uid):  # nach einer normalen Nachricht sehen auch andere den Knopf
            return await i2.response.send_message("Das ist nicht deine Anfrage.", ephemeral=True)
        await i2.response.edit_message(content="Einen Moment …", view=None)
        await i2.edit_original_response(content=await dcm_verbinden(uid, name, code))
    ja.callback = klick
    view.add_item(ja)
    return {"content": f"Gehört dir das Minecraft-Konto **{_dc_md(mc)}**?\nHat dir jemand anderes diesen Code geschickt? Dann verbinde nicht, "
                       "sonst bekommt er im Spiel deinen Rang.", "view": view}


_dcm_prev_cmds = _dca_commands


def _dca_commands(cl, bid: str, discord, app_commands) -> None:  # noqa: F811 - + /minecraft
    _dcm_prev_cmds(cl, bid, discord, app_commands)
    # bei allen Bots außer den reinen Musik-Bots (gibt es nur solche, dann doch dort)
    if (_dc_bot(bid) or {}).get("rolle") == "musik" and any(b.get("rolle") != "musik" for b in _dc_bots()):
        return
    tree = cl.tree

    @tree.command(name="minecraft", description="Minecraft-Konto verbinden: im Spiel /verbinden tippen, dann hier den Code")
    @app_commands.describe(code="Code aus dem Spiel, z. B. ABCD-2345")
    async def minecraft(inter, code: str):
        await inter.response.defer(ephemeral=True)
        mc, fehler = await dcm_code_name(inter.user.id, code)
        if not mc:
            return await inter.followup.send(fehler or "Diesen Code gibt es nicht.", ephemeral=True)
        await inter.followup.send(**_dcm_frage(inter.user.id, inter.user.display_name, mc, code), ephemeral=True)

    @tree.command(name="minecraft-trennen", description="Verbindung zu deinem Minecraft-Konto lösen")
    async def minecraft_trennen(inter):
        await inter.response.defer(ephemeral=True)
        await inter.followup.send(await dcm_trennen(inter.user.id), ephemeral=True)


# ---------------- Befehle, die als normale Nachricht ankommen ----------------
# In Direktnachrichten gibt es keine Slash-Befehle, und eingefügter Text wird auch auf dem Server keiner. Dann kam „/minecraft CODE“
# als Frage an die KI an. /minecraft geht deshalb auch als Text, andere Befehle bekommen einen Hinweis.
_dcm_text_da: dict = {}  # Nachricht schon beantwortet (mehrere Bots sehen dieselbe)
_DCM_TEXT = _re.compile(r"^/\s*minecraft(?P<weg>\s*-\s*trennen)?(?:\s+(?P<rest>.*))?$", _re.I | _re.S)


async def _dcm_text(msg, m) -> None:
    uid, name = msg.author.id, msg.author.display_name
    if m["weg"]:
        return await msg.reply(await dcm_trennen(uid), mention_author=False)
    code = _dcm_code(_re.sub(r"^\W*code\s*:", "", m["rest"] or "", flags=_re.I))
    if not code:
        return await msg.reply("Tippe im Minecraft-Netzwerk **/verbinden** und schreib dann hier **/minecraft** mit dem Code.", mention_author=False)
    mc, fehler = await dcm_code_name(uid, code)
    if not mc:
        return await msg.reply(fehler or "Diesen Code gibt es nicht.", mention_author=False)
    await msg.reply(**_dcm_frage(uid, name, mc, code), mention_author=False)


_dcm_prev_msg = _DCA_EV["message"]


async def _dcm_ev_message(b, cl, msg):
    text = _re.sub(r"^(?:<@!?\d+>\s*)+", "", (getattr(msg, "content", "") or "").strip()).strip("` \n")
    if not text.startswith("/") or msg.author.bot:
        return await _dcm_prev_msg(b, cl, msg)
    m = _DCM_TEXT.match(text)
    if m:  # vor allem anderen: der Code soll nicht in den Minecraft-Chat und nicht an die KI
        if msg.id not in _dcm_text_da:
            _dcm_text_da[msg.id] = 1
            while len(_dcm_text_da) > 200:
                _dcm_text_da.pop(next(iter(_dcm_text_da)))
            await _dcm_text(msg, m)
        return True
    r = await _dcm_prev_msg(b, cl, msg)
    if r is True:
        return r
    b2 = _re.match(r"^/([a-zäöüß][\w-]*)", text, _re.I)
    gemeint = msg.guild is None or cl.user in (msg.mentions or []) or str(msg.channel.id) in [str(x) for x in (b.get("frage_kanaele") or [])]
    if b2 and gemeint and any(c.name == b2[1].lower() for c in cl.tree.get_commands()):
        await msg.reply(f"`/{b2[1].lower()}` ist ein Befehl und keine Frage. Tippe auf dem Server **/** und wähle ihn aus der Liste aus. "
                        "In Direktnachrichten gibt es diese Liste nicht.", mention_author=False)
        return True
    return r


_DCA_EV["message"] = _dcm_ev_message


# ---------------- Owner scheitert nie an einer Bot-Gruppe ----------------
# Discord-Rollen werden automatisch Bot-Gruppen ohne Rechte. Ohne Kopplung mit Jarvis landete so auch der Owner bei „darf deine Gruppe nicht“.
def _dc_ist_chef(b: dict, user) -> bool:
    """devsven.de-Gruppe Owner (0) oder Inhaber des Discord-Servers."""
    uid = str(getattr(user, "id", user))
    if str((_dc_links().get(uid) or {}).get("gruppe_id", "")) == "0":
        return True
    g = getattr(user, "guild", None)
    cl = (_dc_run.get(b.get("id")) or {}).get("client")
    return any(str(getattr(x, "owner_id", "")) == uid for x in ([g] if g is not None else getattr(cl, "guilds", None) or []))


_dcm_prev_stufe = _dc_stufe


def _dc_stufe(b: dict, user, recht: str) -> int:  # noqa: F811 - + Owner
    st = _dcm_prev_stufe(b, user, recht)
    # „aktionen“ (Smart Home, Termine, Mails) bleibt Sache der Gruppen und der mit /koppeln verbundenen Besitzer
    if recht == "aktionen" or (recht == "fragen" and not b.get("jarvis", True)) or st >= DC_RECHTE[recht][1]:
        return st
    return DC_RECHTE[recht][1] if _dc_ist_chef(b, user) else st


# ---------------- Xbox-Freund-Bot: Abgleich mit devsven.de › System › Xbox-Bot (25.12.2026) ----------------
_xb_prev_raus = _dca_sync_raus


def _dca_sync_raus() -> dict:  # noqa: F811 - + Zustand des Xbox-Bots
    out = _xb_prev_raus()
    if _xb["b"]:
        out["xbox"] = _xb_stand()
    return out


_xb_prev_rein = _dca_sync_rein


async def _dca_sync_rein(j: dict, raus: dict) -> None:  # noqa: F811 - + Einstellungen und Befehle für den Xbox-Bot
    await _xb_prev_rein(j, raus)
    b, x = _xb["b"], j.get("xbox")
    if not b or not isinstance(x, dict):
        return
    if isinstance(x.get("einstellungen"), dict):
        b.einstellen(x["einstellungen"])
    if isinstance(x.get("banner"), dict):  # Bild für die Profilseite, von devsven.de › Minecraft › Switch
        b.banner(x["banner"])
    for c in x.get("befehle") or []:
        cid = str(c.get("id") or "")[:40] if isinstance(c, dict) else ""
        fertig = _kv_get("xb_fertig", []) or []
        if cid and cid not in fertig:
            _kv_set("xb_fertig", (fertig + [cid])[-100:])
            b.befehl(str(c.get("aktion") or ""))


# ---------------- Webradio: Senderliste, Knöpfe, Autostart, Pause im leeren Kanal (26.12.2026) ----------------
# Die Liste (höchstens 16) kommt von devsven.de › Discord-Bots › Webradio. Ohne Abgleich gelten diese Sender.
RAD_MAX = 16
RAD_STD = [{"id": i, "name": n, "genre": g, "farbe": f, "url": u} for i, n, g, f, u in (
    ("technobase", "TechnoBase.FM", "Techno, Hands Up", "#e11d48", "https://listen.technobase.fm/tunein-mp3-pls"),
    ("housetime", "HouseTime.FM", "House", "#2563eb", "https://listen.housetime.fm/tunein-mp3-pls"),
    ("hardbase", "HardBase.FM", "Hardstyle", "#b45309", "https://listen.hardbase.fm/tunein-mp3-pls"),
    ("trancebase", "TranceBase.FM", "Trance", "#7c3aed", "https://listen.trancebase.fm/tunein-mp3-pls"),
    ("sunshine", "Sunshine Live", "Electronic", "#ca8a04", "http://stream.sunshine-live.de/live/mp3-192/stream.sunshine-live.de/"),
    ("iloveradio", "I Love Radio", "Charts, Dance", "#db2777", "https://streams.ilovemusic.de/iloveradio1.mp3"),
    ("bigfm", "bigFM", "Hip-Hop, Charts", "#059669", "https://stream.bigfm.de/deutschland/mp3-128/radio-browser"),
    ("1live", "1LIVE", "Pop, NRW", "#0891b2", "https://wdr-1live-live.icecastssl.wdr.de/wdr/1live/live/mp3/128/stream.mp3"),
    ("swr3", "SWR3", "Pop, Südwest", "#dc2626", "https://liveradio.swr.de/sw282p3/swr3/play.mp3"),
    ("bayern3", "Bayern 3", "Pop, Bayern", "#0284c7", "https://dispatcher.rndfnk.com/br/br3/live/mp3/mid"),
    ("antenne", "Antenne Bayern", "Hits", "#1d4ed8", "https://stream.antenne.de/antenne/stream/mp3"),
    ("rockantenne", "Rock Antenne", "Rock", "#991b1b", "https://stream.rockantenne.de/rockantenne/stream/mp3"),
    ("radiobob", "Radio BOB!", "Rock", "#9a3412", "https://streams.radiobob.de/bob-live/mp3-192/streams.radiobob.de/"),
    ("80s80s", "80s80s", "80er", "#a21caf", "https://streams.80s80s.de/web/mp3-192/streams.80s80s.de/"),
    ("90s90s", "90s90s", "90er", "#0d9488", "http://streams.90s90s.de/pop/mp3-192/streams.90s90s.de/"),
    ("chillhouse", "Chillhouse", "Chill, Lounge", "#475569", "https://stream.chillhouse-live.com/live"))]
RAD_TAKT_S = 3.0          # so oft schaut der Wächter nach Ton und Titel
RAD_STILL_S = 20.0        # so lange kein Ton: Verbindung neu aufbauen
RAD_WARTEN = (2, 5, 10, 30, 60)   # Sekunden bis zum nächsten Versuch, danach immer RAD_WARTEN_MAX
RAD_WARTEN_MAX = 300
RAD_ANZEIGE_S = 20        # Nachricht in Discord höchstens so oft ändern
RAD_LEER_S = 5.0          # Kanal so lange leer: Radio pausieren
RAD_MERKEN_S = 12 * 3600  # so lange geht ein von Hand gestarteter Sender beim nächsten Besucher weiter
RAD_LOG_MAX = 5 << 20
_rad_halt: dict = {}      # (bid, gid) -> stopp | verlassen | weg: von Hand beendet, nicht von selbst wieder starten
_rad_sperre: dict = {}    # bid -> Lock: Autostart nie doppelt
_RAD_FERTIG: contextvars.ContextVar = contextvars.ContextVar("rad_fertig", default=None)
_RAD_LEISE: contextvars.ContextVar = contextvars.ContextVar("rad_leise", default=False)


def _rad_sauber(liste) -> list[dict]:
    out, ids = [], set()
    for x in liste if isinstance(liste, list) else []:
        if not isinstance(x, dict) or len(out) >= RAD_MAX:
            continue
        i = _re.sub(r"[^a-z0-9-]", "", str(x.get("id") or "").lower())[:24]
        n, u = str(x.get("name") or "").strip()[:40], str(x.get("url") or "").strip()[:400]
        if not i or i in ids or not n or not _re.match(r"^https?://[^\s\"'<>]+$", u, _re.I):
            continue
        ids.add(i)
        f = str(x.get("farbe") or "")
        out.append({"id": i, "name": n, "genre": str(x.get("genre") or "").strip()[:30], "url": u,
                    "farbe": f if _re.fullmatch(r"#[0-9a-fA-F]{6}", f) else "#475569"})
    return out


def _rad_liste() -> list[dict]:
    return _rad_sauber(_kv_get("discord_radio_sender", []) or []) or RAD_STD


def _rad_cfg(b: dict | None) -> dict:
    r = (b or {}).get("radio")
    r = r if isinstance(r, dict) else {}
    an = lambda k, std: r[k] in (True, 1, "1", "an", "true") if k in r else std  # noqa: E731
    return {"sender": _re.sub(r"[^a-z0-9-]", "", str(r.get("sender") or "").lower())[:24], "kanal": _re.sub(r"\D", "", str(r.get("kanal") or ""))[:22],
            "an_start": an("an_start", False), "an_beitritt": an("an_beitritt", False), "an_leer": an("an_leer", False), "pause_leer": an("pause_leer", True)}


def _rad_schluessel(t: str) -> str:
    return _re.sub(r"[^a-z0-9]", "", _pc_norm(t))


def _rad_finden(name: str, kurzname: bool = True) -> dict | None:
    """Sender der eigenen Liste mit genau diesem Namen („housetime“, „HouseTime.FM“, „radio bob“). Kurznamen wie „sunshine“ nur, wenn Radio gemeint ist."""
    k = _rad_schluessel(name)
    kurz = lambda s: _re.sub(r"^radio|fm$", "", s) or s  # noqa: E731
    li = _rad_liste()
    return next((s for s in li if k and (k == _rad_schluessel(s["name"]) or (kurzname and k == s["id"]))), None) \
        or next((s for s in li if k and kurz(k) == kurz(_rad_schluessel(s["name"]))), None)


def _rad_track(s: dict, von: str = "") -> dict:
    return {"url": s["url"], "titel": f"📻 {s['name']}", "dauer": 0, "von": von, "bild": "", "direkt": True, "live": True, "radio": s["id"]}


def _rad_kopf(t: dict) -> dict:
    """Nur das, was zum Weiterspielen nötig ist (ohne laufende Quelle)."""
    return {k: t[k] for k in ("url", "titel", "dauer", "von", "bild", "direkt", "live", "radio", "auto") if k in t}


def _rad_std_track(b: dict) -> dict | None:
    s = next((x for x in _rad_liste() if x["id"] == _rad_cfg(b)["sender"]), None)
    return dict(_rad_track(s, "Autostart"), auto=True) if s else None


async def _rad_wunsch(query: str, von: str, quelle: str) -> tuple | None:
    """Ist der Wunsch ein Radiosender? Dann (Titelliste, Name), sonst None (normale Suche)."""
    q = (query or "").strip().strip("<>")
    if quelle == "sender":  # Knopf in Discord oder Kachel auf devsven.de: Nummer aus der Liste
        s = next((x for x in _rad_liste() if x["id"] == q), None)
        if not s:
            raise RuntimeError("Diesen Sender gibt es nicht mehr in der Liste.")
        return [_rad_track(s, von)], f"📻 {s['name']}"
    if _re.match(r"^https?://", q, _re.I):
        if quelle.lower() not in ("radio", "webradio"):
            return None
        name = _re.sub(r"^(www|stream|streams|listen)\.", "", _re.split(r"[/:?]", q.split("://", 1)[1])[0])[:60]
        return [_rad_track({"id": "x", "name": name, "url": q}, von)], f"📻 {name}"
    wo, rest = _dc_quelle_aus_text(q, quelle)
    if wo not in ("", "radio", "radio?"):
        return None
    s = _rad_finden(rest, bool(wo)) or _rad_finden(q, bool(wo))
    if s:
        return [_rad_track(s, von)], f"📻 {s['name']}"
    if not wo:
        return None
    st = await _dc_radio(rest, von)
    if st:
        return [dict(st[0], radio="x")], st[0]["titel"]
    if wo == "radio":
        raise RuntimeError(f"Einen Radiosender „{rest}“ habe ich nicht gefunden.")
    return None


_rad_prev_resolve = _dc_resolve


async def _dc_resolve(query: str, von: str = "", quelle: str = "") -> tuple[list[dict], str]:  # noqa: F811 - + schon gefundener Sender
    return _RAD_FERTIG.get() or await _rad_prev_resolve(query, von, quelle)


# ---- Wer ist im Kanal? ----
def _rad_menschen(ch) -> int:
    """Menschen im Sprachkanal. Andere Bots zählen nicht (auch die eigenen Musik-Bots nicht)."""
    bots = {str(b.get("user_id") or "") for b in _dc_bots()}
    bots |= {str(getattr(getattr(r.get("client"), "user", None), "id", "")) for r in _dc_run.values()}
    da = {m.id: m for m in getattr(ch, "members", None) or []}
    n = 0
    for uid in set(getattr(ch, "voice_states", None) or {}) | set(da):
        m = da.get(uid)
        n += str(uid) not in bots and not getattr(m, "bot", False)
    return n


def _rad_vc(p: dict):
    cl = (_dc_run.get(p["bid"]) or {}).get("client")
    g = cl.get_guild(p["gid"]) if cl else None
    return g.voice_client if g else None


def _rad_bleibt(bid: str, g) -> bool:
    """Bleibt der Bot auch allein im Kanal? Beim Autostart-Kanal immer, sonst solange das Radio ohne Pause weiterlaufen soll."""
    vc, c = g.voice_client, _rad_cfg(_dc_bot(bid))
    ch = getattr(vc, "channel", None)
    if ch is None or _rad_halt.get((bid, g.id)) == "verlassen":
        return False
    p = _dc_player.get((bid, g.id)) or {}
    return bool((c["an_start"] and str(ch.id) == c["kanal"]) or (not c["pause_leer"] and (p.get("cur") or {}).get("radio")))


# ---- Ton: eigene Quelle, eigener Wächter, neu verbinden ----
async def _rad_adresse(url: str) -> str:
    """Wiedergabelisten (.pls/.m3u) kann ffmpeg nicht: die erste Adresse daraus nehmen."""
    if not _re.search(r"\.(pls|m3u)(\?|$)", url, _re.I):
        return url
    try:
        async with httpx.AsyncClient(timeout=10, follow_redirects=True) as c, c.stream("GET", url) as r:
            t = b""
            async for teil in r.aiter_bytes():
                t += teil
                if len(t) > 20000:
                    break
        m = _re.search(r"https?://[^\s\"'<>]+", t.decode("utf-8", "replace"), _re.I)
        return m[0] if m else url
    except httpx.HTTPError:
        return url


def _rad_quelle(discord, url: str, vol: int, key: str):
    """Wie _dc_source, aber ausführliches Protokoll: darin steht der laufende Titel (StreamTitle), wenn der Sender ihn schickt."""
    ff = _ffmpeg() or "ffmpeg"
    DC_DIR.mkdir(parents=True, exist_ok=True)
    log_pfad = DC_DIR / f"ton-{_re.sub(r'[^0-9A-Za-z_-]', '', key)[:60] or 'x'}.log"
    log_pfad.unlink(missing_ok=True)
    logf = open(log_pfad, "ab")  # noqa: SIM115 (schließt der Zähler; „ab“: Datei darf zwischendurch gekürzt werden)
    v = max(0, min(200, int(vol))) / 100
    try:
        if not discord.opus.is_loaded():
            discord.opus._load_default()
    except Exception:  # noqa: BLE001
        pass
    before = "-nostdin -hide_banner"
    if url.lower().startswith("http"):
        before += " -reconnect 1 -reconnect_streamed 1 -reconnect_delay_max 5 -rw_timeout 15000000"
    if discord.opus.is_loaded():
        inner = discord.PCMVolumeTransformer(discord.FFmpegPCMAudio(url, executable=ff, before_options=before, options="-vn -loglevel verbose", stderr=logf), volume=v)
    else:
        inner = discord.FFmpegOpusAudio(url, executable=ff, before_options=before, options=f"-vn -af volume={v:.2f} -loglevel verbose", bitrate=128, stderr=logf)
    return _dc_zaehler_kl(discord)(inner, 0.0, log_pfad, logf, None)


def _rad_titel_lesen(src) -> str:
    """Letzter Titel, den der Sender geschickt hat. Leer, wenn er keinen schickt."""
    try:
        with open(src.log_pfad, "rb") as f:
            gross = f.seek(0, 2)
            f.seek(max(0, gross - 65536))
            t = f.read()
        if gross > RAD_LOG_MAX:
            os.truncate(src.log_pfad, 0)
    except OSError:
        return ""
    m = _re.findall(rb"StreamTitle\s*:[ \t]*(.*)", t)
    if not m:
        return ""
    try:
        titel = m[-1].decode("utf-8")
    except UnicodeDecodeError:  # ältere Sender schicken Latin-1
        titel = m[-1].decode("latin-1")
    return _re.sub(r"\s+", " ", titel).strip(" -|")[:150]


async def _rad_stumm(p: dict, vc, haengt: bool = False) -> None:
    """Laufende Quelle beenden, ohne dass ihr after() etwas Neues startet."""
    p["gen"] += 1
    src = p.get("_src")
    try:
        if vc and (vc.is_playing() or vc.is_paused()):
            vc.stop()
    except Exception:  # noqa: BLE001
        pass
    if haengt and getattr(src, "_rad", False):  # ffmpeg beenden, sonst wartet der Ton-Faden auf Daten, die nie kommen
        try:
            await asyncio.to_thread(src.cleanup)
        except Exception:  # noqa: BLE001
            pass


_rad_prev_start = _dc_start_source


async def _dc_start_source(p: dict, vc, info: dict, start: float, versuch: int = 0) -> None:  # noqa: F811 - Radio bekommt einen eigenen Wächter
    cur = p.get("cur") or {}
    p["rad_titel"] = ""
    alt = p.get("_src")
    if not cur.get("radio"):
        await _rad_prev_start(p, vc, info, start, versuch)
        if getattr(alt, "_rad", False):
            asyncio.ensure_future(_rad_anzeige(p))
        return
    discord = _dc_lib()
    await _rad_stumm(p, vc)
    p["gen"] += 1
    gen = p["gen"]
    url = await _rad_adresse(str(info["stream"]))
    if p["gen"] != gen or p.get("cur") is not cur:
        return  # inzwischen gestoppt oder etwas anderes gewählt
    loop = asyncio.get_running_loop()
    src = _rad_quelle(discord, url, p["vol"], f"{p['bid']}-{p['gid']}")
    src._rad = True

    def _after(err):
        if err:
            print(f"[Discord] Radio: {err!r}", flush=True)
        if p["gen"] == gen:
            loop.call_soon_threadsafe(lambda: asyncio.ensure_future(_rad_abgerissen(p, gen)))

    p["_src"], p["_src_gen"], p["t0"], p["pause_t"] = src, gen, time.time(), 0.0
    p["rad_letzt"], p["rad_kanal"] = _rad_kopf(cur), str(getattr(getattr(vc, "channel", None), "id", ""))
    vc.play(src, after=_after)
    asyncio.ensure_future(_rad_waechter(p, gen, src))
    asyncio.ensure_future(_dc_dave_pruefen(vc))
    asyncio.ensure_future(_rad_anzeige(p))


async def _rad_waechter(p: dict, gen: int, src) -> None:
    """Solange der Sender läuft: kommt noch Ton? Wie heißt der Titel? Darf der Bot sprechen?"""
    letzt, seit, geprueft, gezeigt = 0, time.time(), False, 0.0
    while True:
        await asyncio.sleep(RAD_TAKT_S)
        if p["gen"] != gen:
            return
        if p.get("pause_t"):
            seit = time.time()
            continue
        if src.frames != letzt:
            letzt, seit = src.frames, time.time()
            if letzt > 500:  # 10 s Ton: Verbindung steht
                p["rad_n"] = 0
            if not geprueft:
                geprueft, vc = True, _rad_vc(p)
                hin = _dc_sprech_hinweis(vc.guild, vc.channel) if vc and getattr(vc, "guild", None) else ""
                p["fehler"] = hin or ""
                if hin:
                    print(f"[Discord] Radio läuft, aber: {hin}", flush=True)
                    if not (p.get("cur") or {}).get("auto"):
                        await _dc_say(p, f"🔇 {hin}")
        elif time.time() - seit > RAD_STILL_S:
            asyncio.ensure_future(_rad_abgerissen(p, gen))
            return
        t = _rad_titel_lesen(src)
        if _rad_schluessel(t).startswith(_rad_schluessel((p.get("cur") or {}).get("titel") or "") or "-"):
            t = ""  # manche schicken nur ihren eigenen Namen („80s80s Digital Web“)
        if t != p.get("rad_titel"):
            p["rad_titel"], gezeigt = t, gezeigt or -1.0
        if gezeigt < 0 or (gezeigt and t != p.get("_rad_gezeigt") and time.time() - gezeigt > RAD_ANZEIGE_S):
            gezeigt, p["_rad_gezeigt"] = time.time(), t
            await _rad_anzeige(p)


async def _rad_abgerissen(p: dict, gen: int) -> None:
    """Der Sender ist weg: neu verbinden, mit immer längeren Pausen. Warten Musikwünsche, spielen nach 3 Versuchen die."""
    t = p.get("cur") or {}
    if p["gen"] != gen or not t.get("radio"):
        return
    log = _dc_ff_log(p.get("_src"))
    await _rad_stumm(p, _rad_vc(p), haengt=True)
    p["rad_n"] = n = int(p.get("rad_n") or 0) + 1
    name = str(t.get("titel") or "").replace("📻 ", "")
    p["fehler"], p["rad_titel"] = f"{name} antwortet gerade nicht, ich verbinde neu (Versuch {n}).", ""
    if n in (1, 3) or n % 20 == 0:
        print(f"[Discord] Radio {name}: Verbindung weg, Versuch {n}. {log[-300:]}", flush=True)
    if n == 3:
        if not t.get("auto"):
            await _dc_say(p, f"📻 {name} antwortet gerade nicht. Ich versuche es weiter" + (" und spiele solange die Warteschlange." if p["queue"] else "."))
        if p["queue"]:
            p["_skip"] = True
            return await _dc_play_next(p)
    gen = p["gen"]
    await asyncio.sleep(RAD_WARTEN[n - 1] if n <= len(RAD_WARTEN) else RAD_WARTEN_MAX)
    if p["gen"] == gen and p.get("cur") is t:
        await _rad_los(p, t)


async def _rad_los(p: dict, t: dict) -> bool:
    """Sender in der bestehenden Sprachverbindung starten."""
    vc = _rad_vc(p)
    if not vc:  # Sprachverbindung ganz weg: sobald jemand im Kanal ist, holt _rad_abgleich den Bot zurück
        p["cur"], p["rad_pause"] = None, {"track": _rad_kopf(t), "kanal": p.get("rad_kanal") or "", "t": time.time()}
        return False
    p["cur"] = t
    if vc.is_connected():
        try:
            t["_info"] = await asyncio.to_thread(_dc_stream_sync, t)
            await _dc_start_source(p, vc, t["_info"], 0.0)
            return True
        except Exception as exc:  # noqa: BLE001
            print(f"[Discord] Radio starten: {exc!r}", flush=True)
    p["gen"] += 1
    asyncio.ensure_future(_rad_abgerissen(p, p["gen"]))
    return False


# ---- Warteschlange: Radio läuft endlos, Wünsche gehen vor, danach geht es weiter ----
_rad_prev_next = _dc_play_next


async def _dc_play_next(p: dict, nachricht: bool = True) -> None:  # noqa: F811 - + Radio
    cur, q = p.get("cur") or {}, p["queue"]
    skip, zurueck, b = p.get("_skip"), p.get("_zurueck"), _dc_bot(p["bid"]) or {}
    war = cur if cur.get("radio") else None
    if war and not zurueck:  # Sender nie wieder anstellen (Wiederholen), nur in den Verlauf
        p["cur"] = None
        p.setdefault("verlauf", []).append(_rad_kopf(war))
        if skip and not q:  # „Nächster“ beim Radio: nächster Sender der Liste
            li = _rad_liste()
            i = next((n for n, s in enumerate(li) if s["id"] == war["radio"]), -1)
            q.append(_rad_track(li[(i + 1) % len(li)], war.get("von") or ""))
        else:
            p["_rad_davor"] = _rad_kopf(war)
    elif not q and not zurueck and not (cur and (p.get("loop") == "liste" or (p.get("loop") == "titel" and not skip) or p.get("_hinten"))) \
            and _rad_cfg(b)["an_leer"] and not _rad_halt.get((p["bid"], p["gid"])):
        t = p.get("rad_letzt") or _rad_std_track(b)  # Warteschlange leer: zuletzt gehörter, sonst eingestellter Sender
        if t:
            q.append(_rad_kopf(t))
            p["_fehl_folge"], nachricht = 0, False
    p["rad_n"] = 0
    await _rad_prev_next(p, nachricht and not _RAD_LEISE.get())
    if p.get("cur"):
        p.pop("_rad_davor", None)


_rad_prev_pausef = _dc_pause_fehler


async def _dc_pause_fehler(p: dict, vc) -> None:  # noqa: F811 - Wunsch geht nicht: statt Stille läuft das Radio weiter
    await _rad_prev_pausef(p, vc)
    b = _dc_bot(p["bid"]) or {}
    t = p.pop("_rad_davor", None) or (_rad_cfg(b)["an_leer"] and (p.get("rad_letzt") or _rad_std_track(b)))
    if t and not _rad_halt.get((p["bid"], p["gid"])):
        fehler = p.get("fehler")
        await _rad_los(p, _rad_kopf(t))
        p["fehler"] = fehler


_rad_prev_pick = _dc_pick_channel


def _dc_pick_channel(b: dict, cl, server: str = "", kanal: str = "", member=None) -> tuple:  # noqa: F811 - devsven.de schickt Nummern statt Namen
    ch = _dc_voice_by_id(cl, kanal) if _re.fullmatch(r"\d{5,}", str(kanal or "")) else None
    if ch is not None and not (member is not None and getattr(getattr(member, "voice", None), "channel", None)):
        return ch.guild, ch
    g = next((x for x in cl.guilds if str(x.id) == str(server)), None) if server else None
    return _rad_prev_pick(b, cl, g.name if g else server, kanal, member)


def _rad_wohin(b: dict, cl) -> str:
    """Sender von der Webseite ohne Kanal: wo der Besitzer ist, sonst wo der Bot schon Zuhörer hat, sonst der Autostart-Kanal."""
    if _dc_owner_voice(cl):
        return ""
    vc = next((g.voice_client for g in cl.guilds if g.voice_client and g.voice_client.channel and _rad_menschen(g.voice_client.channel)), None)
    return str(vc.channel.id) if vc else _rad_cfg(b)["kanal"]


_rad_prev_kern = _dc_play_kern
_rad_startet: dict = {}   # Bot -> laufende Starts. Solange greifen Leer-Pause, 24/7-Kanal und Autostart nicht dazwischen (27.12.2026)


async def _dc_play_kern(query: str, bot: str = "", server: str = "", kanal: str = "", von: str = "Jarvis", quelle: str = "",  # noqa: F811 - + Radio
                        member=None, text_ch: int = 0, sofort: bool = False) -> dict:
    b = _dc_bot(bot)
    if not b or not _dc_kann_musik(b):
        return await _rad_prev_kern(query, bot, server, kanal, von, quelle, member, text_ch, sofort)
    try:
        fertig = await _rad_wunsch(query, von, quelle)
    except RuntimeError as exc:
        return {"fehler": str(exc)[:300]}
    _b, cl = _dc_client(b["id"])
    if quelle == "sender" and cl and not kanal and member is None:
        kanal = _rad_wohin(b, cl)
    g = _dc_pick_channel(b, cl, server, kanal, member)[0] if cl and cl.guilds else None
    p = _dc_player.get((b["id"], g.id)) if g else None
    laeuft = bool(p and (p.get("cur") or {}).get("radio"))
    alt = []
    if fertig or laeuft:  # Sender starten sofort, Wünsche unterbrechen das Radio sofort. Die übrige Liste bleibt.
        sofort = True
        vc = g.voice_client if g else None
        if p and not (p.get("cur") and vc and (vc.is_playing() or vc.is_paused())):
            alt, p["queue"][:] = p["queue"][:], []
    tok = _RAD_FERTIG.set(fertig)
    _rad_startet[b["id"]] = _rad_startet.get(b["id"], 0) + 1
    try:
        for _ in range(2 if fertig else 1):
            r = await _rad_prev_kern(query, b["id"], server, kanal, von, quelle, member, text_ch, sofort)
            if not str(r.get("fehler") or "").endswith("ließ sich nicht abspielen."):
                break  # läuft, oder es gibt einen Grund
            print(f"[Discord] {r['fehler']} Kein Grund bekannt, Sprachverbindung: "
                  f"{'da' if g and g.voice_client and g.voice_client.is_connected() else 'weg'}", flush=True)
            r = {"fehler": r["fehler"][:-1] + ". Grund: Die Sprachverbindung ist beim Start abgebrochen. Bitte noch einmal versuchen."}
    finally:
        _rad_startet[b["id"]] -= 1
        _RAD_FERTIG.reset(tok)
        if alt:
            p["queue"].extend(alt)
    if not r.get("ok"):
        return r
    p = _dc_find_player(b["id"], g.id if g else 0)
    if not p:
        return r
    _rad_halt.pop((b["id"], p["gid"]), None)
    p["rad_pause"] = None
    if fertig and _rad_cfg(b)["pause_leer"] and (p.get("cur") or {}).get("radio"):
        vc = _rad_vc(p)
        if vc and vc.channel and not _rad_menschen(vc.channel):
            await _rad_pausieren(p, vc)
            return {"ok": True, "titel": r.get("titel"), "meldung": f"{fertig[1]} ist gewählt. Im Kanal „{vc.channel.name}“ ist gerade niemand, das Radio startet, sobald jemand kommt."}
    return r


# ---- Leerer Kanal: Pause und weiter ----
async def _rad_pausieren(p: dict, vc) -> None:
    cur = p.get("cur") or {}
    p["rad_pause"] = {"track": _rad_kopf(cur), "kanal": str(vc.channel.id), "t": time.time()}
    p["cur"], p["rad_titel"], p["fehler"] = None, "", ""
    await _rad_stumm(p, vc)
    await _rad_anzeige(p)


async def _rad_auto(b: dict, ch, track: dict) -> bool:
    """Sender ohne Zutun starten: Autostart, Beitritt, Ende der Pause. Schreibt nichts in den Chat."""
    sp = _rad_sperre.setdefault(b["id"], asyncio.Lock())
    if sp.locked() or _rad_startet.get(b["id"]):
        return False
    async with sp:
        g = ch.guild
        p = _dc_p(b["id"], g.id)
        vc = g.voice_client
        if p.get("cur") or (vc and (vc.is_playing() or vc.is_paused())):
            return False  # läuft schon etwas
        if vc and vc.is_connected() and vc.channel and vc.channel.id != ch.id and _rad_menschen(vc.channel):
            return False  # wird gerade woanders gebraucht
        await _dc_verbinden(ch)
        await _dc_sprechen_lassen(g, ch)
        if p.get("cur"):
            return False  # jemand war während des Verbindens schneller
        p["kanal_name"] = ch.name
        track = _rad_kopf(track)
        if _rad_cfg(b)["pause_leer"] and not _rad_menschen(ch):
            p["rad_pause"] = {"track": track, "kanal": str(ch.id), "t": time.time()}
            return True
        p["rad_pause"], p["rad_n"] = None, 0
        await _rad_los(p, track)
        event(f"Discord: {track.get('titel')} auf {b.get('name')} in {ch.name}")
        return True


async def _rad_abgleich(b: dict, cl, g) -> None:
    """Passt das Radio zu den Leuten im Kanal? Niemand da: Pause. Wieder jemand da: weiter."""
    p, vc, c = _dc_player.get((b["id"], g.id)), g.voice_client, _rad_cfg(b)
    if not p or _rad_startet.get(b["id"]):
        return  # startet gerade: _dc_play_kern prüft danach selbst, ob jemand da ist
    if (p.get("cur") or {}).get("radio"):
        if c["pause_leer"] and not p.get("pause_t") and vc and vc.is_connected() and vc.channel and not _rad_menschen(vc.channel):
            await _rad_pausieren(p, vc)
        return
    rp = p.get("rad_pause")
    if not rp or p.get("cur"):
        return
    ch = _dc_voice_by_id(cl, rp["kanal"])
    fest = (c["an_start"] or c["an_beitritt"]) and rp["kanal"] == c["kanal"]
    if ch is None or (not fest and time.time() - rp["t"] > RAD_MERKEN_S):
        p["rad_pause"] = None
    elif _rad_menschen(ch) or not c["pause_leer"]:
        await _rad_auto(b, ch, rp["track"])


async def _rad_sprache(b: dict, cl, member, before, after) -> None:
    """Jemand kommt oder geht."""
    g, c, k = member.guild, _rad_cfg(b), (b["id"], member.guild.id)
    rein = after.channel if not before.channel or not after.channel or after.channel.id != before.channel.id else None
    raus = before.channel if rein is not None or not after.channel else None
    mensch = member.id != cl.user.id and not member.bot
    if mensch and rein is not None:
        await _rad_abgleich(b, cl, g)
        p = _dc_player.get(k) or {}
        aj = _dca_cfg(b)["auto_join"]
        if c["an_beitritt"] and str(rein.id) == c["kanal"] and not p.get("cur") and _rad_halt.get(k) not in ("stopp", "verlassen") \
                and not (aj["an"] and _dca_ch(g, aj["kanal"], "sprache") == rein):  # „Musik Auto-Join“ für denselben Kanal hat Vorrang
            t = p.get("rad_letzt") or _rad_std_track(b)
            if t:
                await _rad_auto(b, rein, dict(t, auto=True))
    if raus is not None or not mensch:
        await asyncio.sleep(RAD_LEER_S)
        if raus is not None and not _rad_menschen(raus) and k in _rad_halt:  # alle weg: beim nächsten Besucher darf es wieder von selbst losgehen
            _rad_halt.pop(k) if _rad_halt[k] == "stopp" else _rad_halt.update({k: "weg"})
        await _rad_abgleich(b, cl, g)


_rad_prev_voice = _DCA_EV["voice"]


async def _rad_ev_voice(b, cl, member, before, after) -> None:
    if _dc_kann_musik(b) and getattr(before.channel, "id", 0) != getattr(after.channel, "id", 0):
        t = asyncio.ensure_future(_rad_sprache(b, cl, member, before, after))
        t.add_done_callback(lambda x: x.cancelled() or not x.exception() or print(f"[Discord] Radio im Kanal: {x.exception()!r}", flush=True))
    await _rad_prev_voice(b, cl, member, before, after)


_DCA_EV["voice"] = _rad_ev_voice
_rad_prev_client = _dc_make_client


def _dc_make_client(b: dict, discord, intents_msg: bool, intents_mem: bool = False):  # noqa: F811 - im Radio-Kanal auch allein bleiben
    cl = _rad_prev_client(b, discord, intents_msg, intents_mem)
    bid, normal = b["id"], cl.on_voice_state_update

    async def on_voice_state_update(member, before, after):
        selbst = member.id == cl.user.id
        if selbst and after.channel is None:  # Aufräumen sofort, nicht erst nach dem Protokoll: sonst trifft es den nächsten Sender
            if (_dc_bot(bid) or {}).get("bleiben_kanal"):
                asyncio.ensure_future(_dc_bleiben(bid, warten=5.0))
            vc, p = member.guild.voice_client, _dc_player.get((bid, member.guild.id))
            if p and vc and vc.channel and not _rad_startet.get(bid):
                p["queue"].clear()
                p["cur"] = None
                p["gen"] += 1
            return await _dca_ev(bid, "voice", cl, member, before, after)
        if selbst and before.channel is None:
            await asyncio.sleep(8)  # gerade erst beigetreten: der Sender steht noch nicht fest
        if _rad_bleibt(bid, member.guild):
            await _dca_ev(bid, "voice", cl, member, before, after)
        else:
            await normal(member, before, after)

    cl.on_voice_state_update = on_voice_state_update
    return cl


# ---- Autostart beim Bot-Start, weiter nach einem Update ----
def _rad_merken() -> None:
    """Vor einem Update: welcher Sender läuft (oder wartet) wo?"""
    li = []
    for (bid, gid), p in list(_dc_player.items()):
        t, vc = p.get("cur") or {}, _rad_vc(p)
        if t.get("radio") and vc and vc.channel:
            li.append({"bot": bid, "kanal": str(vc.channel.id), "track": _rad_kopf(t)})
        elif p.get("rad_pause") and not t:
            li.append({"bot": bid, "kanal": p["rad_pause"]["kanal"], "track": p["rad_pause"]["track"]})
    _kv_set("discord_radio_weiter", {"t": time.time(), "liste": li})


async def _rad_takt(bid: str) -> None:
    """Beim Online-Gehen und danach alle paar Sekunden."""
    b, cl = _dc_client(bid)
    if not cl or not _dc_kann_musik(b):
        return
    r, c = _dc_run[b["id"]], _rad_cfg(b)
    if "rad_soll" not in r:
        w = _kv_get("discord_radio_weiter", {}) or {}
        auf = [x for x in w.get("liste") or [] if x.get("bot") == b["id"]] if time.time() - float(w.get("t") or 0) < 900 else []
        if auf:
            _kv_set("discord_radio_weiter", dict(w, liste=[x for x in w["liste"] if x.get("bot") != b["id"]]))
        elif c["an_start"] and _rad_std_track(b):
            auf = [{"kanal": c["kanal"], "track": _rad_std_track(b)}]
        r["rad_soll"] = auf
    for x in list(r["rad_soll"]):
        ch = _dc_voice_by_id(cl, x["kanal"])
        if ch is None:
            r["rad_soll"].remove(x)
            continue
        if time.time() < float(x.get("bis") or 0):
            continue
        try:
            await _rad_auto(b, ch, x["track"])
            r["rad_soll"].remove(x)
            r["rad_war"] = True
        except Exception as exc:  # noqa: BLE001
            x["n"] = n = int(x.get("n") or 0) + 1
            x["bis"] = time.time() + min(900, 30 * 2 ** (n - 1))
            if n in (1, 5):
                print(f"[Discord] Radio-Autostart {b.get('name')} › {ch.name}: {_dc_vgrund(exc)}", flush=True)
    ch = _dc_voice_by_id(cl, c["kanal"]) if c["an_start"] and r.get("rad_war") and not r["rad_soll"] else None
    if ch is not None and not ch.guild.voice_client and not _rad_halt.get((b["id"], ch.guild.id)):  # Verbindung verloren: zurück in den Kanal
        t = (_dc_player.get((b["id"], ch.guild.id)) or {}).get("rad_letzt") or _rad_std_track(b)
        if t:
            r["rad_soll"].append({"kanal": c["kanal"], "track": t, "bis": time.time() + 10})
    for g in list(cl.guilds):  # falls ein Ereignis verloren ging
        await _rad_abgleich(b, cl, g)


_rad_prev_bleiben = _dc_bleiben


async def _dc_bleiben(bid: str, warten: float = 0.0) -> None:  # noqa: F811 - + Radio
    if warten:
        await asyncio.sleep(warten)
    if _rad_startet.get(bid):
        return  # nicht gleichzeitig verbinden, der nächste Takt holt es nach
    await _rad_prev_bleiben(bid)
    r = _dc_run.get(bid)
    if r is None or r.get("rad_takt"):
        return
    r["rad_takt"] = True
    try:
        await _rad_takt(bid)
    except Exception as exc:  # noqa: BLE001
        print(f"[Discord] Radio: {exc!r}", flush=True)
    finally:
        r["rad_takt"] = False


# ---- Steuern ----
_rad_prev_control = dc_control


async def dc_control(bot: str, aktion: str, wert: float | None = None, gid: int = 0, von: str = "") -> dict:  # noqa: F811 - + Radio
    b = _dc_bot(bot)
    p = _dc_find_player(b["id"], gid) if b else None
    if not p:
        return await _rad_prev_control(bot, aktion, wert, gid, von)
    a, vc, cur = _pc_norm(aktion).replace(" ", ""), _rad_vc(p), p.get("cur") or {}
    name = str((cur or (p.get("rad_pause") or {}).get("track") or {}).get("titel") or "")
    if a in ("pauseweiter", "playpause"):
        a = "weiter" if not vc or vc.is_paused() or not vc.is_playing() else "pause"
    if vc and cur.get("radio") and a in ("weiter", "fortsetzen", "resume", "play"):
        if p.get("pause_t") or not vc.is_playing():  # live: neu verbinden statt altem Ton aus dem Puffer
            p["rad_n"] = 0
            await _rad_los(p, cur)
        return {"ok": True, "meldung": f"{name} läuft weiter."}
    if vc and not cur and p.get("rad_pause") and a in ("weiter", "fortsetzen", "resume", "play", "pause", "anhalten") and not p["queue"]:
        return {"ok": True, "meldung": f"{name} wartet, bis jemand in den Kanal kommt."}
    ende = {"stop": "stopp", "stopp": "stopp", "leeren": "stopp", "clear": "stopp",
            "verlassen": "verlassen", "leave": "verlassen", "raus": "verlassen", "trennen": "verlassen"}.get(a)
    if ende:
        _rad_halt[(b["id"], p["gid"])] = ende
        p["rad_pause"], p["rad_titel"] = None, ""
    r = await _rad_prev_control(b["id"], a, wert, p["gid"], von)
    if ende:
        await _rad_anzeige(p)
    elif cur.get("radio") and "lautstaerke" in r and vc and not hasattr(vc.source, "volume") and not p.get("pause_t"):
        await _rad_los(p, cur)  # ohne libopus steckt die Lautstärke in ffmpeg
    return r


_rad_prev_verlassen = dc_verlassen


async def dc_verlassen(bot: str, server: str = "") -> dict:  # noqa: F811 - + Radio nicht von selbst wieder starten
    b, cl = _dc_client(bot)
    for g in cl.guilds if cl else []:
        if not server or str(g.id) == server:
            _rad_halt[(b["id"], g.id)] = "verlassen"
            p = _dc_player.get((b["id"], g.id))
            if p:
                p["rad_pause"], p["rad_titel"] = None, ""
    return await _rad_prev_verlassen(bot, server)


# ---- Einstellungen und Stand für devsven.de ----
DC_FELDER = (*DC_FELDER, "radio")
_rad_prev_apply, _rad_prev_view, _rad_prev_np = _dc_apply, _dc_view, _dc_np_view


def _dc_apply(b: dict, d: dict) -> None:  # noqa: F811 - + Radio
    _rad_prev_apply(b, d)
    if isinstance(d.get("radio"), dict):
        b["radio"] = _rad_cfg({"radio": {**_rad_cfg(b), **d["radio"]}})


def _dc_view(b: dict) -> dict:  # noqa: F811 - + Radio
    return {**_rad_prev_view(b), "radio": _rad_cfg(b)}


def _dc_np_view(p: dict) -> dict:  # noqa: F811 - + Radio
    v = _rad_prev_np(p)
    if v:
        rp = p.get("rad_pause") if not p.get("cur") else None
        v.update(radio=str((p.get("cur") or {}).get("radio") or ""), radio_titel=p.get("rad_titel") or "",
                 radio_wartet={"id": rp["track"].get("radio"), "titel": rp["track"].get("titel")} if rp else None)
    return v


_rad_prev_rein = _dca_sync_rein


async def _dca_sync_rein(j: dict, raus: dict) -> None:  # noqa: F811 - + Senderliste von devsven.de
    await _rad_prev_rein(j, raus)
    li = _rad_sauber(j.get("radio_sender"))
    if li and li != _kv_get("discord_radio_sender", []):
        _kv_set("discord_radio_sender", li)


# ---- Discord: /radio, Knöpfe, Anzeige ----
_rad_prev_embed, _rad_prev_queue, _rad_prev_help, _rad_prev_msgcmd = _dc_embed, _dc_queue_text, _dc_help, _dc_message_cmd


def _dc_embed(discord, p: dict):  # noqa: F811 - + laufender Titel
    e = _rad_prev_embed(discord, p)
    if (p.get("cur") or {}).get("radio"):
        e.description = "📻 Webradio, live" + (f"\n🎵 **{discord.utils.escape_markdown(p['rad_titel'])}**" if p.get("rad_titel") else "")
    return e


def _dc_queue_text(b: dict, gid: int) -> str:  # noqa: F811 - + Radio
    p = _dc_find_player(b["id"], gid) or {}
    if not p.get("cur") and p.get("rad_pause"):
        return f"{p['rad_pause']['track'].get('titel')} wartet, bis jemand in den Kanal kommt."
    t = _rad_prev_queue(b, gid)
    if (p.get("cur") or {}).get("radio") and p.get("rad_titel"):
        kopf, _x, rest = t.partition("\n")
        t = f"{kopf}\n🎵 {p['rad_titel']}\n{rest}"
    return t


def _dc_help(b: dict) -> str:  # noqa: F811 - + Senderliste
    return _re.sub(r"📻 `/radio <Sender>` \([^)]*\)", "📻 `/radio` zeigt die Sender zum Antippen, `/radio <Sender>` findet auch andere", _rad_prev_help(b))


def _rad_tafel(discord, b: dict, gid: int = 0) -> tuple:
    """Nachricht mit allen Sendern als Knöpfe. Die Knöpfe gehen auch nach einem Neustart (custom_id „rad:…“)."""
    p = _dc_find_player(b["id"], gid) or {}
    cur, rp, md = p.get("cur") or {}, p.get("rad_pause") or {}, discord.utils.escape_markdown
    jetzt = cur.get("radio") or (rp.get("track") or {}).get("radio") if not cur or cur.get("radio") else ""
    if cur.get("radio"):
        text = f"Jetzt läuft: **{md(cur['titel'].replace('📻 ', ''))}**" + (f"\n🎵 {md(p['rad_titel'])}" if p.get("rad_titel") else "")
    elif rp and not cur:
        text = f"**{md(rp['track']['titel'].replace('📻 ', ''))}** wartet, bis jemand in den Kanal kommt."
    else:
        text = "Tippe auf einen Sender, dann komme ich in deinen Sprachkanal."
    e = discord.Embed(title="📻 Webradio", description=text, color=0x22C55E if cur.get("radio") else 0x3FB6FF)
    e.set_footer(text="Andere Sender: /radio und den Namen dazu")
    v = discord.ui.View(timeout=None)
    for n, s in enumerate(_rad_liste()):
        v.add_item(discord.ui.Button(label=s["name"], custom_id=f"rad:{s['id']}", row=n // 4,
                                     style=discord.ButtonStyle.success if s["id"] == jetzt else discord.ButtonStyle.secondary))
    v.add_item(discord.ui.Button(label="Stopp", emoji="⏹️", custom_id="rad:!stop", row=4, style=discord.ButtonStyle.danger, disabled=not jetzt))
    return e, v


async def _rad_anzeige(p: dict) -> None:
    """Sendertafel und „Jetzt läuft“ in Discord auf den neuen Stand bringen."""
    discord, b = _dc_lib(), _dc_bot(p["bid"])
    if not b:
        return
    tafel, msg = p.get("rad_tafel"), p.get("msg")
    if tafel:
        try:
            e, v = _rad_tafel(discord, b, p["gid"])
            await tafel.edit(embed=e, view=v)
        except Exception:  # noqa: BLE001 - Nachricht gelöscht oder kein Zugriff mehr
            if p.get("rad_tafel") is tafel:
                p["rad_tafel"] = None
    if msg and (p.get("cur") or {}).get("radio") and p.get("rad_msg_fuer") == (msg.id, p["cur"].get("titel")):
        try:
            await msg.edit(embed=_dc_embed(discord, p))
        except Exception:  # noqa: BLE001
            p["rad_msg_fuer"] = None


_rad_prev_npmsg = _dc_np_msg


async def _dc_np_msg(p: dict) -> None:  # noqa: F811 - merkt sich, zu welchem Sender die Nachricht gehört
    alt = p.get("msg")
    await _rad_prev_npmsg(p)
    if p.get("msg") is not None and p["msg"] is not alt:
        p["rad_msg_fuer"] = (getattr(p["msg"], "id", 0), (p.get("cur") or {}).get("titel"))


async def _rad_klick(b: dict, inter, was: str) -> None:
    stopp = was == "!stop"
    if not _dc_kann_musik(b) or _dc_stufe(b, inter.user, "musik") < (2 if stopp else 1):
        return await inter.response.send_message("Musik steuern darf deine Gruppe nicht." if stopp else "Musik darf deine Gruppe hier nicht.", ephemeral=True)
    await inter.response.defer()
    gid, wer = inter.guild_id or 0, inter.user.display_name
    if stopp:
        r = await dc_control(b["id"], "stop", None, gid, wer)
    else:
        tok = _RAD_LEISE.set(True)  # die Tafel zeigt schon, was läuft
        try:
            r = await dc_play(was, b["id"], von=wer, quelle="sender", member=inter.user if inter.guild else None, text_ch=inter.channel_id or 0)
        finally:
            _RAD_LEISE.reset(tok)
    p = _dc_find_player(b["id"], gid)
    if p and inter.message is not None:
        p["rad_tafel"] = inter.message
    e, v = _rad_tafel(_dc_lib(), b, gid)
    await inter.edit_original_response(embed=e, view=v)
    if r.get("fehler"):
        await inter.followup.send(r["fehler"][:1900], ephemeral=True)


_rad_prev_inter = _DCA_EV["interaction"]


async def _rad_ev_inter(b, cl, inter):
    cid = str((getattr(inter, "data", None) or {}).get("custom_id") or "")
    if not cid.startswith("rad:"):
        return await _rad_prev_inter(b, cl, inter)
    await _rad_klick(b, inter, cid[4:])


_DCA_EV["interaction"] = _rad_ev_inter
_rad_prev_cmds = _dc_commands


def _dc_commands(cl, bid: str, discord, app_commands) -> None:  # noqa: F811 - /radio ohne Namen zeigt die Sender
    _rad_prev_cmds(cl, bid, discord, app_commands)
    tree = cl.tree
    tree.remove_command("radio")

    @tree.command(name="radio", description="Webradio: Sender zum Antippen zeigen oder einen Sender abspielen")
    @app_commands.describe(sender="leer = Senderliste, sonst Name (auch andere Sender) oder Stream-Adresse")
    async def radio(inter, sender: str = ""):
        b = _dc_bot(bid) or {}
        if not _dc_kann_musik(b):
            return await inter.response.send_message(f"Ich bin {_dc_typ_text(b)} da. 🙂", ephemeral=True)
        if _dc_stufe(b, inter.user, "musik") < 1:
            return await inter.response.send_message("Musik darf deine Gruppe hier nicht.", ephemeral=True)
        if not sender.strip():
            e, v = _rad_tafel(discord, b, inter.guild_id or 0)
            await inter.response.send_message(embed=e, view=v)
            p = _dc_find_player(bid, inter.guild_id or 0)
            if p and inter.guild:
                m = await inter.original_response()
                p["rad_tafel"] = inter.channel.get_partial_message(m.id) if hasattr(inter.channel, "get_partial_message") else m
            return
        await inter.response.defer(thinking=True)
        r = await dc_play(sender, bid, von=inter.user.display_name, quelle="radio", member=inter.user if inter.guild else None, text_ch=inter.channel_id or 0)
        await inter.followup.send((r.get("meldung") or r.get("fehler") or "?")[:1990])

    @radio.autocomplete("sender")
    async def _radio_vorschlag(inter, text: str):
        k = _rad_schluessel(text)
        return [app_commands.Choice(name=f"{s['name']} ({s['genre']})" if s["genre"] else s["name"], value=s["name"])
                for s in _rad_liste() if k in _rad_schluessel(s["name"] + s["genre"])][:25]


async def _dc_message_cmd(b: dict, msg, text: str) -> str | None:  # noqa: F811 - + !radio
    pre = b.get("prefix") or "!"
    m = _re.match(r"^(?:web)?radio\b\s*(.*)$", text.strip()[len(pre):], _re.I | _re.S) if text.strip().startswith(pre) else None
    if not m or not _dc_kann_musik(b):
        return await _rad_prev_msgcmd(b, msg, text)
    if _dc_stufe(b, msg.author, "musik") < 1:
        return "Musik darf deine Gruppe hier nicht."
    if m[1].strip():
        r = await dc_play(m[1].strip(), b["id"], von=msg.author.display_name, quelle="radio", member=msg.author if msg.guild else None, text_ch=msg.channel.id)
        return r.get("meldung") or r.get("fehler")
    gid = getattr(msg.guild, "id", 0)
    e, v = _rad_tafel(_dc_lib(), b, gid)
    gesendet, p = await msg.channel.send(embed=e, view=v), _dc_find_player(b["id"], gid)
    if p:
        p["rad_tafel"] = gesendet
    return None


if __name__ == "__main__":
    main()
