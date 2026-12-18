# =====================================================================================================================
# Bot-Server: Zugang, Schnittstelle für Jarvis, Umzug, Brücke, Konsole, Selbst-Update, Start
# =====================================================================================================================
DCB_PORT = int(_env("DCB_PORT", "8790") or 8790)
DCB_REPO = _env("DCB_REPO", "Kirakodo/Devsven_DiscordBot_AMP")
DCB_BRANCH = _env("DCB_BRANCH", "main")
DCB_AUTOUPDATE = _env("DCB_AUTOUPDATE", "1") not in ("0", "false", "False", "aus", "nein")
_OFFEN = {"/health", "/favicon.ico"}
# Was beim Umzug von Jarvis mitkommt (und beim Zurückholen wieder zurückgeht)
UMZUG_SECRETS = ("discord_bots", "spotify_client_id", "spotify_refresh_token", "github_token", "systems", "ki")
UMZUG_KV_PRE = ("discord_", "dca_", "dcx_")
UMZUG_KV = ("user_name",)

# devsven.de soll sehen, wo die Bots laufen: beim Abgleich (sync) schickt der Bot-Server
# quelle/version/jarvis mit. discord_jarvis.php darf die Felder ignorieren (ältere Seite).
_dc_dsv_jarvis = _dc_dsv


async def _dc_dsv(aktion: str, **kw) -> dict:
    if aktion == "sync":
        kw.setdefault("quelle", "botserver")
        kw.setdefault("version", BOT_VERSION)
        kw.setdefault("jarvis", {"online": bool(_jv.get("online")), "seit": int(_jv.get("t") or 0)})
    return await _dc_dsv_jarvis(aktion, **kw)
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
            return Response("Schlüssel nötig", status_code=401, headers={"WWW-Authenticate": 'Basic realm="Discord-Bot-Server"'})
        return JSONResponse({"fehler": "Schlüssel fehlt oder falsch (X-Bot-Key)."}, status_code=401)
    _fails.pop(ip, None)
    return await call_next(request)


@app.get("/health")
async def dcb_health():
    return {"ok": True, "dienst": "discord-bot-server", "version": BOT_VERSION}


def dcb_status() -> dict:
    bots = []
    for b in _dc_bots():
        r = _dc_run.get(b["id"]) or {}
        cl = r.get("client")
        bots.append({"id": b["id"], "name": b.get("name"), "typ": DC_ROLLEN.get(b.get("rolle"), b.get("rolle")), "status": _dc_status(b["id"]),
                     "fehler": r.get("fehler", ""), "server": len(getattr(cl, "guilds", []) or []) if cl else 0})
    spielt = [p for p in _dc_player.values() if p.get("cur")]
    return {"ok": True, "version": BOT_VERSION, "bots": bots, "spielt": len(spielt),
            "jarvis": {"url": _jv_conf()["url"], "online": _jv["online"], "fehler": _jv["fehler"], "t": _jv["t"],
                       "warteschlange": len(_kv_get("jarvis_warteschlange", []) or [])},
            "devsven": {"verbunden": bool(_dsv_sys()), "ok": _dc_sync.get("ok"), "fehler": _dc_sync.get("fehler"), "t": _dc_sync.get("t")},
            "ki": [{"anbieter": c.get("provider"), "modell": c.get("model")} for c in _ki_confs()],
            "spotify": _sp_ready(), "update": _upd}


@app.get("/")
async def dcb_start_seite():
    s = dcb_status()
    zeilen = "".join(f"<li>{_html.escape(str(b['name']))} ({_html.escape(str(b['typ']))}): <b>{_html.escape(b['status'])}</b></li>" for b in s["bots"])
    return HTMLResponse(f"<!doctype html><meta charset=utf-8><title>Discord-Bot-Server</title><body style='font-family:sans-serif;background:#0b1220;color:#dde'>"
                        f"<h2>Discord-Bot-Server</h2><p>Version {BOT_VERSION} · Jarvis {'online' if s['jarvis']['online'] else 'nicht erreichbar'}"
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
        return JSONResponse({"fehler": f"Werkzeug „{name}“ gibt es auf dem Bot-Server nicht (Bot-Server aktualisieren?)."})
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
async def _jv_loop() -> None:
    await asyncio.sleep(5)
    while True:
        try:
            if _jv_conf()["url"]:
                r = await _jv_call("ping", status={"version": BOT_VERSION, "bots": dcb_status()["bots"]})
                if r:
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


def dcb_update_anfordern(sha: str, grund: str) -> None:
    (DATA_DIR / "selfupdate.req").write_text(f"{sha}\n{grund}\n", encoding="utf-8")
    event(f"Update auf {sha[:7]} ({grund}): Bots stoppen kurz und starten neu.")
    _dcb_beenden(42)


async def _upd_loop() -> None:
    await asyncio.sleep(120)
    while True:
        try:
            sha = await _upd_neu()
            _upd.update(t=time.time(), fehler="")
            if sha and BOT_VERSION not in ("dev", sha[:12]) and not sha.startswith(BOT_VERSION):
                if _upd["neu"] != sha:
                    _upd.update(neu=sha, seit=time.time())
                spielt = any(p.get("cur") and not p.get("pause_t") for p in _dc_player.values())
                nacht = _dt.datetime.now(_tz()).hour == 4
                if DCB_AUTOUPDATE and (not spielt or (nacht and time.time() - _upd["seit"] > 6 * 3600)):
                    dcb_update_anfordern(sha, "automatisch")
        except Exception as exc:  # noqa: BLE001
            _upd.update(fehler=str(exc)[:200], t=time.time())
        await asyncio.sleep(1800)


# ---------------- AMP-Konsole ----------------
KONSOLE_HILFE = ("Befehle: status · bots · start NAME · stop NAME · neustart NAME · schluessel · jarvis ADRESSE · update · hilfe · stop")


async def _konsole(zeile: str) -> None:
    t = zeile.strip()
    cmd, _, rest = t.partition(" ")
    cmd, rest = cmd.lower(), rest.strip()
    if not cmd:
        return
    if cmd in ("hilfe", "help", "?"):
        print(KONSOLE_HILFE, flush=True)
    elif cmd == "status":
        s = dcb_status()
        print(f"Version {s['version']} | Bots: {len(s['bots'])} ({sum(b['status'] == 'online' for b in s['bots'])} online) | spielt: {s['spielt']}"
              f" | Jarvis: {'online' if s['jarvis']['online'] else 'nicht erreichbar'} ({s['jarvis']['url'] or 'keine Adresse'})"
              f" | devsven: {'ok' if s['devsven']['ok'] else (s['devsven']['fehler'] or 'nicht verbunden')}"
              f" | KI: {', '.join(c['anbieter'] or '?' for c in s['ki']) or 'nur über Jarvis'}"
              f" | Warteschlange an Jarvis: {s['jarvis']['warteschlange']}", flush=True)
    elif cmd == "bots":
        for b in dcb_status()["bots"] or [{"name": "(noch keine Bots – Umzug in Jarvis starten)", "typ": "", "status": "", "server": 0, "fehler": ""}]:
            print(f"  {b['name']} [{b['typ']}] {b['status']} · {b['server']} Server {b['fehler']}".rstrip(), flush=True)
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
        print("Bot-Server wird beendet ...", flush=True)
        _dcb_beenden(0)
    else:
        print(f"Unbekannt: {t}. {KONSOLE_HILFE}", flush=True)


def _konsole_lesen(loop) -> None:
    for zeile in _sys.stdin:
        asyncio.run_coroutine_threadsafe(_konsole(zeile), loop)


_server_ref: dict = {}
_EXIT = {"code": 0}


def _dcb_beenden(code: int) -> None:
    _EXIT["code"] = code
    srv = _server_ref.get("srv")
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
                            ssl_certfile=cert[0] if cert else None, ssl_keyfile=cert[1] if cert else None)
    srv = uvicorn.Server(config)
    _server_ref["srv"] = srv
    _bot_key()
    gen = not len(_env("DCB_KEY", "").strip()) >= 16
    print(f"Version {BOT_VERSION} | Bots: {len(_dc_bots())} | Jarvis: {_jv_conf()['url'] or 'noch nicht verbunden'}", flush=True)
    if gen:
        print("Schlüssel für Jarvis: in der Konsole „schluessel“ eingeben (oder in AMP unter Bot-Server → Schlüssel selbst festlegen).", flush=True)

    async def _bereit():
        while not srv.started:
            await asyncio.sleep(0.2)
        print(f"Discord-Bot-Server bereit: {', '.join(f'{proto}://{a}:{DCB_PORT}' for a in _adressen())}", flush=True)
        print(KONSOLE_HILFE, flush=True)

    async def _run():
        asyncio.get_running_loop().create_task(_bereit())
        await srv.serve()
    asyncio.run(_run())
    _sys.exit(_EXIT["code"])


if __name__ == "__main__":
    main()
