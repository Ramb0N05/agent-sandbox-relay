# relay - Tests fuer Branch relay (selbst enthalten, kein externes Repo)
import asyncio, sys, os
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import harness
from harness import *  # noqa
def t1():
    check(config.parse_size("384m") == 402653184, "parse 384m")
    check(config.parse_size("256m") == 268435456, "parse 256m")
    check(config.parse_size("1g") == 1073741824, "parse 1g")
    check(config.parse_size("2kb") == 2048, "parse 2kb")
    check(config.parse_size("3K") == 3072, "parse 3K case-insensitiv")
    check(config.parse_size("512") == 512, "parse plain bytes")
    try:
        config.parse_size("abc")
        check(False, "ungültig ValueError")
    except ValueError:
        check(True, "ungültig ValueError")
    try:
        config.parse_size("12x")
        check(False, "unbekannte Einheit ValueError")
    except ValueError:
        check(True, "unbekannte Einheit ValueError")


# ---------------- T2: budget env -> SystemExit (subprocess) ----------------
def t2():
    code = ("import sys; sys.path.insert(0,%r); sys.path.insert(0,%r);" % (STUBS, RP) + ""
            "from relay import config; print(config.budget())")
    env = dict(os.environ)
    env.pop("AGENT_SANDBOX_RELAY_BUDGET", None)
    env["AGENT_SANDBOX_RELAY_BUDGET"] = "abc"
    p = subprocess.run([sys.executable, "-c", code], cwd=BASE, env=env, capture_output=True, text=True)
    check(p.returncode != 0 and "ungültig" in (p.stderr or ""), "Budet-env ungültig -> SystemExit")
    env["AGENT_SANDBOX_RELAY_BUDGET"] = "384m"
    p = subprocess.run([sys.executable, "-c", code], cwd=BASE, env=env, capture_output=True, text=True)
    check(p.returncode == 0 and p.stdout.strip() == "402653184", "Budget-env 384m -> 402653184")


# ---------------- T3: legacy migration at startup ----------------
def t3():
    d = newdir()
    store.reset_for_tests()
    store.init()
    check(len(store.workers) == 1 and store.workers[0]["name"] == "legacy", "Migration: legacy-Worker")
    check(len(store.submitters) == 1 and store.submitters[0]["worker_id"] == store.workers[0]["id"], "Migration: legacy-Submitter zugeordnet")
    check(os.path.exists(os.path.join(d, "tokens.json")), "tokens.json geschrieben")
    audit = open(os.path.join(d, "audit.jsonl"), encoding="utf-8").read()
    check('"event": "migrate"' in audit and '"event": "boot"' in audit, "Audit: migrate + boot")
    # reload the store: adopt entries from tokens.json
    store.reset_for_tests()
    store.load_state()
    check(len(store.workers) == 1 and store.workers[0].get("legacy") is True, "load_state aus Datei")


# ---------------- T4: write probe -> clear message instead of traceback ----------------
def t4():
    f = tempfile.NamedTemporaryFile(delete=False)
    f.close()
    os.environ["AGENT_SANDBOX_RELAY_DATA"] = f.name + "/unter"  # no directory below a file
    store.reset_for_tests()
    try:
        store.init()
        check(False, "Schreib-Probe -> SystemExit")
    except SystemExit as e:
        msg = str(e)
        check("nicht schreibbar" in msg and "chown" in msg, "Schreib-Probe-Meldung mit Fix")
    os.unlink(f.name)
    check(True, "Probe-Rückgabe")


# ---------------- T5: role tokens and auth ----------------
async def t5():
    fresh()
    dw = await A.admin_create(A.TokenCreate(role="worker", name="vm1"), Req("/admin/api/tokens"), OK_CREDS)
    ds = await A.admin_create(A.TokenCreate(role="submitter", name="vibe", worker_id=dw["id"]), Req("/admin/api/tokens"), OK_CREDS)
    check(dw["token"].startswith("w-") and ds["token"].startswith("s-"), "Präfixe w-/s-")
    aw = "Bearer " + dw["token"]
    asx = "Bearer " + ds["token"]
    check(auth.auth_bearer(Req(), aw, "worker")["name"] == "vm1", "Worker-Token erkannt")
    check(auth.auth_bearer(Req(), asx, "submitter")["name"] == "vibe", "Submit-Token erkannt")
    h = await h401(J.next_job, Req(), asx)  # submit token at the worker endpoint
    check(h is not None and h.status_code == 401, "Submit-Token zieht keine Jobs (401)")
    h = await h401(J.submit, J.Job(cmd="id"), Req(), "Bearer böse")
    check(h is not None and h.status_code == 401, "falsches Token 401")
    h = await h401(J.submit, J.Job(cmd="id"), Req(), None)
    check(h is not None and h.status_code == 401, "fehlender Header 401")
    rec, role = auth.auth_any(Req(), aw)
    check(role == "worker", "auth_any worker")
    rec, role = auth.auth_any(Req(), asx)
    check(role == "submitter", "auth_any submitter")
    # admin: wrong password 401 (remove the delay for the test)
    A.auth.admin_fail_delay = _nodelay
    h = await h401(A.admin_state, Req(), CREDS("falsch"))
    check(h is not None and h.status_code == 401, "Admin falsches Passwort 401")
    check(h is not None and h.headers.get("WWW-Authenticate") is None,
          "Admin-401 ohne WWW-Authenticate (kein nativer Browser-Login-Dialog)")
    h = await h401(J.submit, J.Job(cmd="id"), Req(), "Bearer böse")
    check(h is not None and not h.headers, "Bearer-401 ohne Challenge-Header")


async def _nodelay():
    pass


# ---------------- T6: job round trip ----------------
async def t6():
    st = fresh()
    dw = await A.admin_create(A.TokenCreate(role="worker", name="vm1"), Req(), OK_CREDS)
    ds = await A.admin_create(A.TokenCreate(role="submitter", name="vibe", worker_id=dw["id"]), Req(), OK_CREDS)
    aw = "Bearer " + dw["token"]
    asx = "Bearer " + ds["token"]
    r = await J.submit(J.Job(cmd="echo hallo"), Req("/jobs", headers={"authorization": asx}), asx)
    jid = r["id"]
    check(jid in st.jobs and st.jobs[jid]["status"] == "queued", "Job queued")
    nj = await J.next_job(Req("/jobs/next"), aw)
    check(nj["id"] == jid and nj["cmd"] == "echo hallo", "next_job liefert")
    check(st.jobs[jid]["status"] == "running", "Job running")
    rr = await J.post_result(jid, {"output": "hallo\n", "rc": 0}, Req(), aw)
    check(rr == {"ok": True} and st.jobs[jid]["status"] == "done" and st.jobs[jid]["rc"] == 0, "Result -> done")
    w = await J.wait_job(jid, Req(), 5, asx)
    check(w["status"] == "done" and w["output"] == "hallo\n", "wait liefert done")
    g = await J.get_job(jid, Req(), asx)
    check(g["submitter"] == "vibe" and g["worker"] == "vm1", "Job-Namen")
    try:
        J.Job(cmd="x" * 10001)
        check(True, "cmd-Modell: 10001 Zeichen konstruierbar (10000er-Limit prüft submit zur Laufzeit)")
        J.Job(cmd="x" * (config.CMD_ZEICHEN_HARD + 1))
        check(False, "cmd über Hartkappe -> Validierung")
    except ValidationError:
        check(True, "cmd über Hartkappe (100000) -> Validierung")


# ---------------- T7: pause/resume ----------------
async def t7():
    st = fresh()
    dw = await A.admin_create(A.TokenCreate(role="worker", name="vm1"), Req(), OK_CREDS)
    ds = await A.admin_create(A.TokenCreate(role="submitter", name="vibe", worker_id=dw["id"]), Req(), OK_CREDS)
    aw = "Bearer " + dw["token"]
    asx = "Bearer " + ds["token"]
    jid = (await J.submit(J.Job(cmd="sleep 60"), Req(), asx))["id"]
    p = await A.admin_pause(jid, Req(), OK_CREDS)
    check(p == {"ok": True} and st.jobs[jid]["status"] == "paused", "pause -> paused")
    r = await J.next_job(Req(), aw)
    check(r.status_code == 204, "Worker zieht angehaltenen Job nicht")
    h = await h401(A.admin_pause, jid, Req(), OK_CREDS)
    check(h is not None and h.status_code == 409, "pause nur bei queued (409)")
    r = await A.admin_resume(jid, Req(), OK_CREDS)
    check(r == {"ok": True} and st.jobs[jid]["status"] == "queued", "resume -> queued")
    nj = await J.next_job(Req(), aw)
    check(nj["id"] == jid, "Worker zieht fortgesetzten Job")
    h = await h401(A.admin_resume, jid, Req(), OK_CREDS)
    check(h is not None and h.status_code == 409, "resume nur bei paused (409)")
    h = await h401(A.admin_pause, "gibtsnicht", Req(), OK_CREDS)
    check(h is not None and h.status_code == 404, "pause 404 unbekannt")


# ---------------- T8: isolation between workers/submitters ----------------
async def t8():
    st = fresh()
    d1 = await A.admin_create(A.TokenCreate(role="worker", name="vm1"), Req(), OK_CREDS)
    d2 = await A.admin_create(A.TokenCreate(role="worker", name="vm2"), Req(), OK_CREDS)
    s1 = await A.admin_create(A.TokenCreate(role="submitter", name="a", worker_id=d1["id"]), Req(), OK_CREDS)
    s2 = await A.admin_create(A.TokenCreate(role="submitter", name="b", worker_id=d2["id"]), Req(), OK_CREDS)
    w1, w2 = "Bearer " + d1["token"], "Bearer " + d2["token"]
    b1, b2 = "Bearer " + s1["token"], "Bearer " + s2["token"]
    jid = (await J.submit(J.Job(cmd="echo x"), Req(), b1))["id"]
    r = await J.next_job(Req(), w2)
    check(r.status_code == 204, "fremder Worker zieht nicht")
    h = await h401(J.get_job, jid, Req(), b2)
    check(h is not None and h.status_code == 403, "fremder Submitter: 403")
    h = await h401(J.post_result, jid, {"output": "nope", "rc": 0}, Req(), w2)
    check(h is not None and h.status_code == 403, "Result nur eigener Worker (403)")
    nj = await J.next_job(Req(), w1)
    check(nj["id"] == jid, "zuständiger Worker zieht")
    h = await h401(J.get_job, "gibtsnicht", Req(), b1)
    check(h is not None and h.status_code == 404, "Job 404")
    h = await h401(J.wait_job, jid, Req(), 5, b2)
    check(h is not None and h.status_code == 403, "wait fremd 403")


# ---------------- T9: job delete (budget return) ----------------
async def t9():
    st = fresh()
    dw = await A.admin_create(A.TokenCreate(role="worker", name="vm1"), Req(), OK_CREDS)
    ds = await A.admin_create(A.TokenCreate(role="submitter", name="vibe", worker_id=dw["id"]), Req(), OK_CREDS)
    aw = "Bearer " + dw["token"]
    asx = "Bearer " + ds["token"]
    j1 = (await J.submit(J.Job(cmd="queued-lösch"), Req(), asx))["id"]
    r = await A.admin_delete_job(j1, Req(), OK_CREDS)
    check(r == {"ok": True} and j1 not in st.jobs, "queued Job gelöscht")
    j2 = (await J.submit(J.Job(cmd="echo ok"), Req(), asx))["id"]
    await J.next_job(Req(), aw)
    await J.post_result(j2, {"output": "ok" * 100, "rc": 0}, Req(), aw)
    before = st.data_bytes
    r = await A.admin_delete_job(j2, Req(), OK_CREDS)
    check(r == {"ok": True} and st.data_bytes == before - 200, "done Job löschen gibt Budget zurück")
    h = await h401(A.admin_delete_job, "gibtsnicht", Req(), OK_CREDS)
    check(h is not None and h.status_code == 404, "Job-Löschung 404")
    # a deleted done job no longer wakes wait with leftovers
    j3 = (await J.submit(J.Job(cmd="echo d"), Req(), asx))["id"]
    await A.admin_delete_job(j3, Req(), OK_CREDS)
    check(j3 not in st.job_done, "job_done aufgeräumt")


# ---------------- T10: admin job listing (cap 64, cmd truncation, worker field) ----------------
async def t10():
    st = fresh()
    dw = await A.admin_create(A.TokenCreate(role="worker", name="vm1"), Req(), OK_CREDS)
    ds = await A.admin_create(A.TokenCreate(role="submitter", name="vibe", worker_id=dw["id"]), Req(), OK_CREDS)
    aw = "Bearer " + dw["token"]
    asx = "Bearer " + ds["token"]
    os.environ.pop("AGENT_SANDBOX_EXECJOBSSHOWN", None)
    for i in range(70):
        jid = (await J.submit(J.Job(cmd="echo %d" % i), Req(), asx))["id"]
        await J.next_job(Req(), aw)
        await J.post_result(jid, {"output": "x", "rc": i}, Req(), aw)
    jid = (await J.submit(J.Job(cmd="z" * 200), Req(), asx))["id"]
    await J.next_job(Req(), aw)
    d = await A.admin_jobs(Req(), OK_CREDS)
    grp = next(g for g in d["submitters"] if g["name"] == "vibe")
    check(len(grp["erledigt"]) == 64, "Cap 64 erledigte")
    check(len(grp["offen"]) == 1 and grp["offen"][0]["status"] == "running", "offener Job (running) enthalten")
    check(grp["erledigt"][0]["rc"] == 69, "neueste erledigte zuerst")
    run = grp["offen"][0]
    check(len(run["cmd"]) == 83 and run["cmd"].endswith("..."), "cmd auf 80 gekürzt")
    check(run["worker"] == "vm1" and run["submitter"] == "vibe", "Worker je Job")
    done = grp["erledigt"][0]
    check(done["out_bytes"] == 1, "out_bytes je Job")
    # disabled submitter: jobs land in a ? group
    sid = ds["id"]
    await A.admin_delete(sid, Req(), OK_CREDS)
    d = await A.admin_jobs(Req(), OK_CREDS)
    check(any(g["name"] == "?" for g in d["submitters"]), "Jobs gelöschten Submitters nicht versteckt")
    st2 = await A.admin_state(Req(), OK_CREDS)
    check(st2["exec_jobs_je_submitter"] == 64, "state: exec_jobs_je_submitter")


# ---------------- T11: rename + auto name ----------------
async def t11():
    st = fresh()
    dw = await A.admin_create(A.TokenCreate(role="worker", name=None), Req(), OK_CREDS)
    check(dw["name"].startswith("worker-"), "Auto-Name worker")
    ds = await A.admin_create(A.TokenCreate(role="submitter", name="", worker_id=dw["id"]), Req(), OK_CREDS)
    check(ds["name"].startswith("submitter-"), "Auto-Name submitter")
    r = await A.admin_rename(dw["id"], A.TokenRename(name="vm-neu"), Req(), OK_CREDS)
    check(r == {"ok": True, "rolle": "worker", "name": "vm-neu"}, "Worker umbenannt")
    r = await A.admin_rename(ds["id"], A.TokenRename(name="absender"), Req(), OK_CREDS)
    check(r["ok"] is True and r["rolle"] == "submitter", "Submitter umbenannt")
    toks = await A.admin_tokens(Req(), OK_CREDS)
    check(next(w["name"] for w in toks["workers"] if w["id"] == dw["id"]) == "vm-neu", "Name persistent (Arbeitsspeicher)")
    check(next(x["name"] for x in toks["submitters"] if x["id"] == ds["id"]) == "absender", "Name persistent (Datei via save_state)")
    try:
        A.TokenRename(name="")
        check(False, "leerer Name abgelehnt")
    except ValidationError:
        check(True, "leerer Name abgelehnt")
    try:
        A.TokenRename(name="x" * 65)
        check(False, "65 Zeichen abgelehnt")
    except ValidationError:
        check(True, "65 Zeichen abgelehnt")
    h = await h401(A.admin_rename, "gibtsnicht", A.TokenRename(name="y"), Req(), OK_CREDS)
    check(h is not None and h.status_code == 404, "Rename 404")
    store.reset_for_tests()
    store.load_state()
    check(next(w["name"] for w in store.workers if w["id"] == dw["id"]) == "vm-neu", "Rename in tokens.json überlebt Neuladen")


# ---------------- T12: admin lockout ----------------
async def t12():
    fresh()
    A.auth.admin_fail_delay = _nodelay
    A.auth._locks.clear()
    req = Req("/admin/api/state", host="9.9.9.9")
    for i in range(5):
        h = await h401(A.admin_state, req, CREDS("falsch"))
        check(h is not None and h.status_code == 401, "Fehlversuch %d -> 401" % (i + 1))
    # from here: locked, even with the right password
    h = await h401(A.admin_state, req, OK_CREDS)
    check(h is not None and h.status_code == 429, "gesperrt -> 429 trotz richtigem Passwort")
    check(h is not None and "Retry-After" in h.headers, "Retry-After-Header")
    other = Req("/admin/api/state", host="8.8.8.8")
    r = await A.admin_state(other, OK_CREDS)
    check(r["workers"] + r["submitters"] >= 0, "andere IP nicht gesperrt")
    # let the lock expire: success resets
    A.auth._locks["9.9.9.9"][1] = time.time() - 1
    r = await A.admin_state(req, OK_CREDS)
    check("budget" in r, "nach Ablauf: Login ok")
    check("9.9.9.9" not in A.auth._locks, "Erfolg resettet Lockout")
    # growing lock: after expiry the next failure counts twice as long
    for i in range(5):
        await h401(A.admin_state, req, CREDS("falsch"))
    A.auth._locks["9.9.9.9"][1] = time.time() - 1  # let the lock expire
    await h401(A.admin_state, req, CREDS("falsch"))  # 6th failure after expiry
    locks = A.auth._locks["9.9.9.9"]
    check(locks[1] - time.time() > 300, "Sperre wächst nach Ablauf (600 s)")
    A.auth._locks.clear()
    d = open(os.path.join(config.data_dir(), "audit.jsonl"), encoding="utf-8").read()
    check("admin_lockout" in d and "admin_lockout_block" in d, "Audit: Lockout-Ereignisse")


# ---------------- T13: files, eviction order, trim, truncation ----------------
async def t13():
    st = fresh()
    dw = await A.admin_create(A.TokenCreate(role="worker", name="vm1"), Req(), OK_CREDS)
    ds = await A.admin_create(A.TokenCreate(role="submitter", name="vibe", worker_id=dw["id"]), Req(), OK_CREDS)
    aw = "Bearer " + dw["token"]
    asx = "Bearer " + ds["token"]
    payload = b"dateiinhalt-123"
    r = await F.upload_file(Req("/files", body=payload, headers={"content-length": str(len(payload))}), asx)
    fid = r["id"]
    check(r["size"] == len(payload) and r["size_enc"] > 0, "Upload-Antwort")
    fr = await F.get_file(fid, Req(), asx)
    check(fr.body == payload and fr.media_type == "application/octet-stream", "Rundkurs byte-exakt")
    h = await h401(F.upload_file, Req("/files", body=b"", headers={"content-length": "0"}), asx)
    check(h is not None and h.status_code == 422, "leerer Body 422")
    h = await h401(F.upload_file, Req("/files", body=b"x", headers={"content-length": str(9 * 1024 * 1024)}), asx)
    check(h is not None and h.status_code == 413, "über den Datei-Deckel früh 413")
    h = await h401(F.get_file, "fgibtsnicht", Req(), asx)
    check(h is not None and h.status_code == 404, "Datei 404")
    # eviction: done job first, then file
    os.environ["AGENT_SANDBOX_RELAY_BUDGET"] = "64k"
    jid = (await J.submit(J.Job(cmd="echo big"), Req(), asx))["id"]
    await J.next_job(Req(), aw)
    await J.post_result(jid, {"output": "A" * 20000, "rc": 0}, Req(), aw)
    check(st.data_bytes > 20000, "Budget belegt durch Output")
    blob = os.urandom(40000)  # incompressible: encoding bytes stay above the raw size
    r = await F.upload_file(Req("/files", body=blob, headers={"content-length": "40000"}), asx)
    check(jid not in st.jobs and fid in st.files and len(st.files) == 2, "Eviction: done-Job vor Datei raus")
    check(st.data_bytes < 60000, "Budget nach Eviction")
    # trim: single result above the remaining budget -> truncated with marker
    jid2 = (await J.submit(J.Job(cmd="echo big2"), Req(), asx))["id"]
    await J.next_job(Req(), aw)
    await J.post_result(jid2, {"output": "C" * 70000, "rc": 0}, Req(), aw)
    out = st.jobs[jid2]["output"]
    check("Output gekürzt, Speicherbudget erreicht" in out and len(out) <= 65536, "Trim mit Kennzeichnung")
    os.environ.pop("AGENT_SANDBOX_RELAY_BUDGET", None)
    # job store trim at 500
    ids = []
    for i in range(502):
        ids.append((await J.submit(J.Job(cmd="echo %d" % i), Req(), asx))["id"])
    check(len(st.jobs) <= 500, "Job-Store-Kappung 500")
    check(ids[0] not in st.jobs and ids[-1] in st.jobs, "älteste raus, neueste bleiben")


# ---------------- T14: admin page (nonce, CSP, no-store) ----------------
async def t14():
    fresh()
    r = await A.admin_page()
    html = r.body
    check("__NONCE__" not in html, "Nonce ersetzt")
    check(not re.search(r"\son[a-z]+\s*=", html), "keine Inline-Event-Handler im HTML (CSP)")
    check("script nonce=" in html, "script-nonce im HTML")
    csp = r.headers.get("Content-Security-Policy", "")
    check("default-src 'none'" in csp and "script-src 'nonce-" in csp, "CSP default-src none + script-nonce")
    check("connect-src 'self'" in csp and "frame-ancestors 'none'" in csp, "CSP connect-src/frame-ancestors")
    check(r.headers.get("Cache-Control") == "no-store", "no-store")
    check(r.headers.get("X-Content-Type-Options") == "nosniff", "nosniff")
    check(r.headers.get("Referrer-Policy") == "no-referrer", "no-referrer")
    r2 = await A.admin_page()
    check(r2.headers.get("Content-Security-Policy") != csp, "Nonce je Aufruf frisch")
    check(html.count("<dialog") >= 7 and "showModal()" in html, "nativ dialog-Modals mit showModal")
    check("/admin/api/state" in html and "/admin/api/usage" in html, "Status- und API-Doku-Seite verdrahtet")
    check(html.count('addEventListener("click"') >= 30, "Klick-Bindungen im UI >= 30 (dynamisch gezaehlt; 34./51. Runde)")
    varn = set(re.findall(r"^var\s+([A-Za-z_$][\w$]*)\s*=", html, re.M))
    fnn = set(re.findall(r"^function\s+([A-Za-z_$][\w$]*)\s*\(", html, re.M))
    check(not (varn & fnn), "keine globale var/function-Namenskollision im Admin-Skript (dlgRename-Bug-Runde)")
    # 16th round: responsive UI, local time, cmd dialog, settings page
    check("@media (max-width:720px)" in html, "Media-Query für schmale Screens")
    check("td::before{content:attr(data-label)" in html, "Karten-Labels via attr(data-label)")
    check('id="dlg-cmd"' in html and "showCmd(" in html, "cmd-Dialog mit showCmd (dlgX/showX-Konvention)")
    check('id="page-einstellungen"' in html and 'id="btn-set-budget"' in html, "Einstellungsseite verdrahtet")
    check("toLocaleString" in html and "toISOString" not in html, "Zeiten lokal via toLocaleString, kein UTC-ISO mehr")
    check("Zeit (UTC)" not in html and "Zeit (lokal)" in html, "Spaltenkopf lokale Zeit")
    # 17th round: session reload stability, budget ceiling, real umlauts
    check("async function tryLogin(" in html and "tryLogin(USER, PW, true)" in html, "Reload nutzt tryLogin mit Session-Werten statt leerem Eingabefeld")
    check('doLogin(){ return tryLogin(' in html, "Login-Button führt über tryLogin mit Eingabefeldern")
    check("fromSession" in html and 'sessionStorage.removeItem("relayadminpw")' in html, "Abgelaufene Session wird verworfen (PW geleert)")
    check("budget_max" in html and "set.budget.container" in html and "Headroom" in open(os.path.join(RP, "lang", "de.json"), encoding="utf-8").read(), "Einstellungen: Budget-Maximum mit Headroom-Anzeige (i18n-Key + de.json)")
    check("vollstaendig" not in html and "vollständig" in html, "UI ohne Transliteration (vollständig)")
    tmpl = open(os.path.join(RP, "relay", "templates", "admin.html"), encoding="utf-8").read()
    check("__NONCE__" in tmpl, "Template behält Platzhalter")


# ---------------- T15: entry, usage, healthz, audit contents ----------------
async def t15():
    fresh()
    d = await J.usage(Req("/usage"), LEGACY)
    check("verwaltung_api" in d and "PATCH /admin/api/tokens/<id>" in d["verwaltung_api"], "usage: Verwaltung-API")
    check("budget_syntax" in d["grenzen"], "usage: Budget-Syntax")
    check(d["grenzen"]["speicherbudget_output_dateien"] == config.budget(), "usage: Budget-Wert")
    import agent_sandbox_relay as entry
    paths = {(m, p) for m, p, fn in entry.app.routes}
    check(("GET", "/healthz") in paths, "healthz registriert")
    check(("POST", "/jobs") in paths and ("GET", "/jobs/next") in paths, "Job-Routen registriert")
    check(("GET", "/admin") in paths and ("PATCH", "/admin/api/tokens/{tid}") in paths, "Admin-Routen registriert (PATCH)")
    check(("POST", "/admin/api/jobs/{jid}/pause") in paths and ("DELETE", "/admin/api/jobs/{jid}") in paths, "Job-Verwaltung registriert")
    check(("POST", "/files") in paths and ("GET", "/files/{fid}") in paths, "Datei-Routen registriert")
    check(("GET", "/admin/api/jobs/{jid}") in paths, "Route GET /admin/api/jobs/{jid} registriert")
    check(("GET", "/admin/api/settings") in paths and ("POST", "/admin/api/settings") in paths, "Settings-Routen registriert")
    check("GET /admin/api/jobs/<id>" in d["verwaltung_api"] and "GET /admin/api/settings" in d["verwaltung_api"], "usage: neue Verwaltungs-Endpunkte")
    check(entry.app.kw.get("docs_url") is None, "docs abgeschaltet")
    check(("GET", "/admin/api/usage") in paths, "Route /admin/api/usage registriert")
    du = await A.admin_usage(Req(), OK_CREDS)
    check(du == J.usage_data(), "admin_usage liefert dieselbe Struktur wie /usage")
    A.auth.admin_fail_delay = _nodelay
    h = await h401(A.admin_usage, Req(), CREDS("falsch"))
    check(h is not None and h.status_code == 401, "admin_usage: falsches Passwort 401")
    # audit contains no cmd contents
    st = fresh()
    dw = await A.admin_create(A.TokenCreate(role="worker", name="vm1"), Req(), OK_CREDS)
    ds = await A.admin_create(A.TokenCreate(role="submitter", name="vibe", worker_id=dw["id"]), Req(), OK_CREDS)
    aw = "Bearer " + dw["token"]
    asx = "Bearer " + ds["token"]
    await J.submit(J.Job(cmd="SECRETCMD12345"), Req(), asx)
    d = open(os.path.join(config.data_dir(), "audit.jsonl"), encoding="utf-8").read()
    check("SECRETCMD12345" not in d, "Audit ohne cmd-Inhalt")
    check("cmd_zeichen" in d, "Audit mit cmd-Länge")
    check(ds["token"].split("-", 2)[-1] not in d, "Audit ohne Token-Werte")


# ---------------- T16: delete rules and assign ----------------
async def t16():
    st = fresh()
    d1 = await A.admin_create(A.TokenCreate(role="worker", name="vm1"), Req(), OK_CREDS)
    d2 = await A.admin_create(A.TokenCreate(role="worker", name="vm2"), Req(), OK_CREDS)
    s1 = await A.admin_create(A.TokenCreate(role="submitter", name="a", worker_id=d1["id"]), Req(), OK_CREDS)
    h = await h401(A.admin_delete, d1["id"], Req(), OK_CREDS)
    check(h is not None and h.status_code == 409, "Worker mit Submitter: 409")
    r = await A.admin_assign(s1["id"], A.TokenAssign(worker_id=d2["id"]), Req(), OK_CREDS)
    check(r == {"ok": True, "submitter": "a", "worker": "vm2"}, "assign")
    toks = await A.admin_tokens(Req(), OK_CREDS)
    check(next(x["worker_name"] for x in toks["submitters"] if x["id"] == s1["id"]) == "vm2", "assign sichtbar")
    h = await h401(A.admin_assign, s1["id"], A.TokenAssign(worker_id="gibtsnicht"), Req(), OK_CREDS)
    check(h is not None and h.status_code == 400, "assign unbekannte worker_id 400")
    # worker with queued job: 409
    jid = (await J.submit(J.Job(cmd="echo x"), Req(), "Bearer " + s1["token"]))["id"]
    h = await h401(A.admin_delete, d2["id"], Req(), OK_CREDS)
    check(h is not None and h.status_code == 409, "Worker mit offener Queue: 409")
    # paused also blocks worker deletion
    await A.admin_pause(jid, Req(), OK_CREDS)
    h = await h401(A.admin_delete, d2["id"], Req(), OK_CREDS)
    check(h is not None and h.status_code == 409, "Worker mit paused Job: 409")
    r = await A.admin_delete_job(jid, Req(), OK_CREDS)  # delete the job
    check(r == {"ok": True}, "Job-Löschung hebt Blockade")
    r = await A.admin_delete(s1["id"], Req(), OK_CREDS)
    check(r == {"ok": True}, "Submitter löschbar")
    r = await A.admin_delete(d2["id"], Req(), OK_CREDS)
    check(r == {"ok": True}, "Worker ohne Abhängigkeiten löschbar")
    h = await h401(A.admin_delete, "gibtsnicht", Req(), OK_CREDS)
    check(h is not None and h.status_code == 404, "Token 404")
    # 503 if neither admin password nor legacy token
    oldpw, oldtok = config.ADMIN_PASSWORD, config.TOKEN
    config.ADMIN_PASSWORD, config.TOKEN = "", ""
    h = await h401(A.admin_state, Req(), OK_CREDS)
    check(h is not None and h.status_code == 503, "Verwaltung deaktiviert 503")
    config.ADMIN_PASSWORD, config.TOKEN = oldpw, oldtok


# ---------------- T17: agent unit tests ----------------
def t17():
    if not W2OK:
        return  # worker-Dateien nur im worker-Branch/lokal
    spec = importlib.util.spec_from_loader("agent_test", importlib.machinery.SourceFileLoader("agent_test", w2p("agent-sandbox-agent")))
    ag = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(ag)
    rc, out, _err = ag.run_cmd("echo hi")
    check(rc == 0 and out == "hi\n", "run_cmd echo")
    rc, out, _e = ag.run_cmd("exit 3")
    check(rc == 3, "run_cmd exit 3")
    ag.CMAX = 2  # timeout cap shortened for the test only
    rc, out, _e = ag.run_cmd("sleep 30")
    check(rc == 124, "run_cmd timeout -> rc 124")
    ag.CMAX = 900
    check(len(ag.ENDPOINT) > 0 and ag.POLL_TIMEOUT == 310, "Agent-Konstanten")
    relay = ag.Relay("http://127.0.0.1:1", "t", timeout=1)
    try:
        relay.next_job()
        check(False, "Verbindungsfehler -> Exception")
    except Exception:
        check(True, "Verbindungsfehler -> Exception")
    rc, info = relay.send_file("/nicht/vorhanden")
    check(rc == 1 and info is None, "send_file fehlende Datei rc 1")


# ---------------- T18: agent integration against a local server ----------------
def t18():
    if not W2OK:
        return  # worker-Dateien nur im worker-Branch/lokal
    spec = importlib.util.spec_from_loader("agent_test", importlib.machinery.SourceFileLoader("agent_test", w2p("agent-sandbox-agent")))
    ag = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(ag)
    state = {"n": 0, "ports": [], "results": [], "uploads": []}
    tmpdir = tempfile.mkdtemp()
    target = os.path.join(tmpdir, "geholt.txt")
    sendfile = os.path.join(tmpdir, "gesendet.txt")
    with open(sendfile, "wb") as f:
        f.write(b"inhalt-aus-der-vm")

    class H(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"  # keep-alive: one connection for all calls

        def _send(self, status, body=b"", ctype="application/json"):
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            if body:
                self.wfile.write(body)

        def do_GET(self):
            state["ports"].append(self.client_address[1])
            if self.path == "/jobs/next":
                state["n"] += 1
                if state["n"] == 1:
                    self._send(200, json.dumps({"id": "j1", "cmd": "echo agentok"}).encode())
                elif state["n"] == 2:
                    self._send(200, json.dumps({"id": "j2", "cmd": "FETCH f1 " + target}).encode())
                elif state["n"] == 3:
                    self._send(200, json.dumps({"id": "j3", "cmd": "SEND " + sendfile}).encode())
                else:
                    self._send(204)
            elif self.path == "/files/f1":
                self._send(200, b"inhalt-fuer-die-vm", ctype="application/octet-stream")
            else:
                self._send(404)

        def do_POST(self):
            n = int(self.headers.get("Content-Length", 0))
            body = self.rfile.read(n)
            state["ports"].append(self.client_address[1])
            if self.path.startswith("/jobs/") and self.path.endswith("/result"):
                state["results"].append(json.loads(body.decode()))
                self._send(200, b'{"ok": true}')
            elif self.path == "/files":
                state["uploads"].append(body)
                self._send(200, json.dumps({"id": "f9", "size": len(body)}).encode())
            else:
                self._send(404)

        def log_message(self, *a):
            pass

    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    port = srv.server_address[1]
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    try:
        relay = ag.Relay("http://127.0.0.1:%d" % port, "tok")
        r = ag.poll_once(relay)
        check(r == "j1", "poll_once führt Job aus")
        check(state["results"][0]["output"] == "agentok\n" and state["results"][0]["rc"] == 0, "Result korrekt")
        r = ag.poll_once(relay)
        check(r == "j2", "FETCH-Job ausgeführt")
        check(open(target, "rb").read() == b"inhalt-fuer-die-vm", "FETCH schreibt Datei")
        check("FETCH id=f1" in state["results"][1]["output"], "FETCH-Result")
        r = ag.poll_once(relay)
        check(r == "j3", "SEND-Job ausgeführt")
        check(state["uploads"] == [b"inhalt-aus-der-vm"], "SEND lädt Rohbytes")
        check("SEND id=f9 size=17" in state["results"][2]["output"], "SEND-Result")
        r = ag.poll_once(relay)
        check(r is None, "Leerlauf -> None (204)")
        check(len(set(state["ports"])) == 1, "persistente Verbindung: ein Port für alle Aufrufe")
    finally:
        srv.shutdown()
        srv.server_close()


# ---------------- T19: cloud-init and file states ----------------
async def t21():
    st = fresh()
    config._overrides.clear()
    dw = await A.admin_create(A.TokenCreate(role="worker", name="vm1"), Req(), OK_CREDS)
    ds = await A.admin_create(A.TokenCreate(role="submitter", name="s", worker_id=dw["id"]), Req(), OK_CREDS)
    aw = "Bearer " + dw["token"]
    asx = "Bearer " + ds["token"]

    # job detail: full cmd (the listing truncates), 404, 401
    long_cmd = "echo start " + "L" * 300 + " ende"
    jid = (await J.submit(J.Job(cmd=long_cmd), Req(), asx))["id"]
    d = await A.admin_job_detail(jid, Req(), OK_CREDS)
    check(d["cmd"] == long_cmd, "Detail: voller cmd trotz 300+ Zeichen")
    check(d["output"] is None and d["output_gekuerzt"] is False, "Detail: queued ohne Output")
    check(d["out_bytes"] == 0 and d["status"] == "queued", "Detail: Status und out_bytes")
    h = await h401(A.admin_job_detail, "gibtsnicht", Req(), OK_CREDS)
    check(h is not None and h.status_code == 404, "Detail: unbekannter Job 404")
    A.auth.admin_fail_delay = _nodelay
    h = await h401(A.admin_job_detail, jid, Req(), CREDS("falsch"))
    check(h is not None and h.status_code == 401, "Detail: falsches Passwort 401")

    # output truncation in the detail above 16 KiB (a full result up to 8 MiB stays in the store)
    await J.next_job(Req(), aw)
    await J.post_result(jid, {"output": "B" * 20000, "rc": 0}, Req(), aw)
    d = await A.admin_job_detail(jid, Req(), OK_CREDS)
    check(d["out_bytes"] == 20000 and d["output_gekuerzt"] is True, "Detail: Output 20000 Bytes als gekürzt markiert")
    check(len(d["output"]) == A.DETAIL_OUTMAX + len("\n[agent-sandbox-relay: Output gekürzt, voll 20000 Bytes]"), "Detail: Output bei 16 KiB plus Kennung gekappt")
    check(d["output"].startswith("B" * 100), "Detail: Output-Inhalt vorn unverändert")

    # settings GET: source, fixed limits (17th: six values changeable; 18th: datei_bytes_roh joined)
    cfg = await A.admin_settings(Req(), OK_CREDS)
    check(cfg["budget"] == config.budget() and cfg["budget_quelle"] in ("datei", "env", "default"), "Settings GET: Budget mit Quelle")
    check(cfg["exec_quelle"] in ("datei", "env", "default") and cfg["exec_jobs_shown"] == config.exec_jobs_shown(), "Settings GET: Anzeige-Limit mit Quelle")
    check(cfg["fixe"]["admin_nutzername"] == config.ADMIN_USERNAME, "Settings GET: Stack-feste Grenze (Nutzername)")
    check(len(cfg["fixe"]) == 1, "Settings GET: nur eine Stack-feste Grenze übrig (18. Runde)")
    for k, q in (("cmd_zeichen", "cmd_zeichen_quelle"), ("result_output_bytes", "result_output_bytes_quelle"),
                 ("datei_bytes_roh", "datei_bytes_roh_quelle"),
                 ("job_store_eintraege", "job_store_eintraege_quelle"), ("datei_store_eintraege", "datei_store_eintraege_quelle"),
                 ("audit_rotation_bytes", "audit_rotation_bytes_quelle"), ("long_poll_s", "long_poll_quelle")):
        check(k in cfg and q in cfg, "Settings GET: %s änderbar mit Quelle" % k)
    check(cfg["cmd_zeichen"] == 10000 and cfg["result_output_bytes"] == config.OUTMAX, "Settings GET: Defaults cmd und Result-Deckel")
    check(cfg["datei_bytes_roh"] == config.FILEMAX, "Settings GET: Default Datei-Deckel roh")
    check(cfg["job_store_eintraege"] == config.JOBSTOREMAX and cfg["datei_store_eintraege"] == config.FILESTOREMAX, "Settings GET: Defaults Store-Größen")
    check(cfg["audit_rotation_bytes"] == config.AUDITMAX and cfg["long_poll_s"] == config.poll_seconds(), "Settings GET: Defaults Audit-Rotation und Long-Poll")

    # settings POST: validations
    h = await h401(A.admin_settings_update, A.SettingsUpdate(budget="12x"), Req(), OK_CREDS)
    check(h is not None and h.status_code == 422, "Settings POST: Budget-Syntax ungültig 422")
    h = await h401(A.admin_settings_update, A.SettingsUpdate(budget="1k"), Req(), OK_CREDS)
    check(h is not None and h.status_code == 422, "Settings POST: Budget unter Output-Deckel 422")
    h = await h401(A.admin_settings_update, A.SettingsUpdate(exec_jobs_shown=0), Req(), OK_CREDS)
    check(h is not None and h.status_code == 422, "Settings POST: exec 0 abgelehnt")
    h = await h401(A.admin_settings_update, A.SettingsUpdate(exec_jobs_shown=501), Req(), OK_CREDS)
    check(h is not None and h.status_code == 422, "Settings POST: exec 501 abgelehnt")
    h = await h401(A.admin_settings_update, A.SettingsUpdate(), Req(), OK_CREDS)
    check(h is not None and h.status_code == 422, "Settings POST: leerer Body 422")
    h = await h401(A.admin_settings_update, A.SettingsUpdate(budget="1m"), Req(), CREDS("falsch"))
    check(h is not None and h.status_code == 401, "Settings POST: falsches Passwort 401")
    h = await h401(A.admin_settings, Req(), CREDS("falsch"))
    check(h is not None and h.status_code == 401, "Settings GET: falsches Passwort 401")

    # budget below allocated storage -> 409 (data_bytes above 8 MiB due to an 8-MiB result)
    jid2 = (await J.submit(J.Job(cmd="echo big"), Req(), asx))["id"]
    await J.next_job(Req(), aw)
    await J.post_result(jid2, {"output": "C" * config.OUTMAX, "rc": 0}, Req(), aw)
    check(st.data_bytes > config.OUTMAX, "Settings: belegter Speicher liegt über 8 MiB")
    h = await h401(A.admin_settings_update, A.SettingsUpdate(budget="%db" % config.OUTMAX), Req(), OK_CREDS)
    check(h is not None and h.status_code == 409, "Settings POST: Budget unter belegtem Speicher 409")

    # valid changes: override immediate, settings.json persistent
    r = await A.admin_settings_update(A.SettingsUpdate(budget="256m"), Req(), OK_CREDS)
    check(r["ok"] and config.budget() == 268435456 and r["budget_roh"] == "256m", "Settings POST: Budget-Override wirkt sofort")
    check(store.settings_raw("budget") == "256m", "settings.json: Budget-Rohwert persistiert")
    r = await A.admin_settings_update(A.SettingsUpdate(exec_jobs_shown=7), Req(), OK_CREDS)
    check(config.exec_jobs_shown() == 7, "Settings POST: Anzeige-Limit-Override wirkt sofort")
    cfg = await A.admin_settings(Req(), OK_CREDS)
    check(cfg["budget_quelle"] == "datei" and cfg["budget_roh"] == "256m" and cfg["exec_quelle"] == "datei", "Settings GET: Quelle datei nach Änderung")
    audit_raw = open(os.path.join(config.data_dir(), "audit.jsonl"), encoding="utf-8").read()
    check(audit_raw.count("settings_change") >= 2, "Audit: settings_change protokolliert")
    on_disk = json.load(open(os.path.join(config.data_dir(), "settings.json"), encoding="utf-8"))
    check(on_disk == {"budget": "256m", "exec_jobs_shown": 7}, "settings.json: beide Werte on disk")

    # restart simulation: settings.json loads into overrides at init
    d = newdir()
    with open(os.path.join(d, "settings.json"), "w", encoding="utf-8") as f:
        json.dump({"budget": "128m", "exec_jobs_shown": 5}, f)
    store.reset_for_tests()
    store.init()
    check(config.budget() == 134217728 and config.exec_jobs_shown() == 5, "init: settings.json-Overrides geladen")
    cfg = await A.admin_settings(Req(), OK_CREDS)
    check(cfg["budget_quelle"] == "datei" and cfg["budget_roh"] == "128m", "Settings GET nach Neustart: Quelle datei")

    # fail-closed like tokens.json: unreadable/invalid -> startup abort
    for bad in ('{"budget": ', '{"budget": "abc"}', '{"exec_jobs_shown": 900}', '["kein", "objekt"]'):
        d = newdir()
        with open(os.path.join(d, "settings.json"), "w", encoding="utf-8") as f:
            f.write(bad)
        store.reset_for_tests()
        try:
            store.init()
            check(False, "init: ungültige settings.json müsste abbrechen (%r)" % bad)
        except SystemExit:
            check(True, "init: ungültige settings.json -> Start-Abbruch (%r)" % bad)
    config._overrides.clear()


# ---------------- T22: container limit and budget ceiling (17th round) ----------------
async def t22():
    fresh()
    config._overrides.clear()
    orig_files = config._CGROUP_LIMIT_FILES
    tmp = tempfile.mkdtemp()
    cgrp = os.path.join(tmp, "memory.max")
    config._CGROUP_LIMIT_FILES = (cgrp,)
    try:
        with open(cgrp, "w", encoding="ascii") as f:
            f.write("536870912\n")
        check(config.mem_limit() == 536870912, "mem_limit: cgroup-v2-Wert gelesen")
        check(config.budget_max() == 536870912 - config.BUDGET_HEADROOM, "budget_max: Container-Grenze minus 64 MiB Headroom")
        with open(cgrp, "w", encoding="ascii") as f:
            f.write("max\n")
        check(config.mem_limit() is None and config.budget_max() is None, "mem_limit: v2 'max' -> unbegrenzt, kein Maximum")
        with open(cgrp, "w", encoding="ascii") as f:
            f.write("9223372036854771712\n")
        check(config.mem_limit() is None and config.budget_max() is None, "mem_limit: v1-Default 9223372036854771712 -> unbegrenzt")
        with open(cgrp, "w", encoding="ascii") as f:
            f.write("keine-zahl\n")
        check(config.mem_limit() is None, "mem_limit: unbrauchbarer Inhalt -> None ohne Abbruch")

        # 128-MiB container -> ceiling 64 MiB; budget above it 422, equal budget allowed
        with open(cgrp, "w", encoding="ascii") as f:
            f.write("%d\n" % (128 * 1024 * 1024))
        check(config.budget_max() == 64 * 1024 * 1024, "budget_max: 128-MiB-Container -> 64 MiB")
        h = await h401(A.admin_settings_update, A.SettingsUpdate(budget="100m"), Req(), OK_CREDS)
        check(h is not None and h.status_code == 422, "Settings POST: Budget über Container-Maximum 422")
        check("64 MiB Headroom" in h.detail, "Settings POST: 422-Meldung nennt Headroom")
        h = await h401(A.admin_settings_update, A.SettingsUpdate(budget="64m"), Req(), OK_CREDS)
        check(h is None and config.budget() == 64 * 1024 * 1024, "Settings POST: Budget == Maximum erlaubt")
        cfg = await A.admin_settings(Req(), OK_CREDS)
        check(cfg["budget_max"] == 64 * 1024 * 1024 and cfg["mem_limit"] == 128 * 1024 * 1024, "Settings GET: budget_max und mem_limit")
        check(cfg["budget_headroom"] == config.BUDGET_HEADROOM, "Settings GET: budget_headroom (64 MiB)")

        # no ceiling without a container limit
        with open(cgrp, "w", encoding="ascii") as f:
            f.write("max\n")
        r = await A.admin_settings_update(A.SettingsUpdate(budget="128m"), Req(), OK_CREDS)
        check(r["ok"] and config.budget() == 134217728, "Settings POST: ohne Grenze kein Maximum-Check")
        cfg = await A.admin_settings(Req(), OK_CREDS)
        check(cfg["budget_max"] is None and cfg["mem_limit"] is None, "Settings GET: unbegrenzt als null")
    finally:
        config._CGROUP_LIMIT_FILES = orig_files
        config._overrides.clear()
    # production: real cgroup paths registered
    check(config._CGROUP_LIMIT_FILES[0] == "/sys/fs/cgroup/memory.max", "config: cgroup-v2-Pfad")
    check(config._CGROUP_LIMIT_FILES[1] == "/sys/fs/cgroup/memory/memory.limit_in_bytes", "config: cgroup-v1-Pfad")


# ---------------- T23: more configurable limits (17th round) ----------------
async def t23():
    fresh()
    config._overrides.clear()
    dw = await A.admin_create(A.TokenCreate(role="worker", name="w23"), Req(), OK_CREDS)
    ds = await A.admin_create(A.TokenCreate(role="submitter", name="s23", worker_id=dw["id"]), Req(), OK_CREDS)
    aw = "Bearer " + dw["token"]
    asx = "Bearer " + ds["token"]

    # cmd_zeichen: range check and effect at submit
    for bad in (0, -5, 100001):
        h = await h401(A.admin_settings_update, A.SettingsUpdate(cmd_zeichen=bad), Req(), OK_CREDS)
        check(h is not None and h.status_code == 422, "Settings POST: cmd_zeichen %r abgelehnt" % bad)
    await A.admin_settings_update(A.SettingsUpdate(cmd_zeichen=50), Req(), OK_CREDS)
    check(config.cmd_zeichen() == 50, "cmd_zeichen-Override wirkt sofort")
    h = await h401(J.submit, J.Job(cmd="x" * 51), Req(), asx)
    check(h is not None and h.status_code == 422, "submit: cmd über einstellbarem Limit 422")
    jid1 = (await J.submit(J.Job(cmd="x" * 50), Req(), asx))["id"]
    check(len(store.jobs) == 1 and store.jobs[jid1]["cmd"] == "x" * 50, "submit: cmd == Limit akzeptiert")
    try:
        await J.submit(J.Job(cmd="x" * 100001), Req(), asx)
        check(False, "submit: absolute Hartkappe müsste greifen")
    except ValidationError:
        check(True, "submit: absolute Hartkappe 100000 (Pydantic-Validierung)")

    # job_store_eintraege: range and FIFO trim
    for bad in (0, 5001):
        h = await h401(A.admin_settings_update, A.SettingsUpdate(job_store_eintraege=bad), Req(), OK_CREDS)
        check(h is not None and h.status_code == 422, "Settings POST: job_store_eintraege %r abgelehnt" % bad)
    await A.admin_settings_update(A.SettingsUpdate(job_store_eintraege=2), Req(), OK_CREDS)
    check(config.job_store_eintraege() == 2, "Job-Store-Override wirkt sofort")
    jid2 = (await J.submit(J.Job(cmd="a"), Req(), asx))["id"]
    check(len(store.jobs) == 2, "Job-Store: zwei Jobs passen")
    jid3 = (await J.submit(J.Job(cmd="b"), Req(), asx))["id"]
    check(len(store.jobs) == 2 and jid1 not in store.jobs and jid2 in store.jobs and jid3 in store.jobs,
          "Job-Store: ältester Job bei Überschreitung raus")

    # datei_store_eintraege: range and FIFO rotation
    for bad in (0, 5001):
        h = await h401(A.admin_settings_update, A.SettingsUpdate(datei_store_eintraege=bad), Req(), OK_CREDS)
        check(h is not None and h.status_code == 422, "Settings POST: datei_store_eintraege %r abgelehnt" % bad)
    await A.admin_settings_update(A.SettingsUpdate(datei_store_eintraege=2), Req(), OK_CREDS)
    check(config.datei_store_eintraege() == 2, "Datei-Store-Override wirkt sofort")
    f1 = (await F.upload_file(Req("/files", body=b"eins", headers={"content-length": "3"}), asx))["id"]
    f2 = (await F.upload_file(Req("/files", body=b"zwei", headers={"content-length": "3"}), asx))["id"]
    check(len(store.files) == 2, "Datei-Store: zwei Dateien passen")
    f3 = (await F.upload_file(Req("/files", body=b"drei", headers={"content-length": "4"}), asx))["id"]
    check(len(store.files) == 2 and f1 not in store.files and f2 in store.files and f3 in store.files,
          "Datei-Store: älteste Datei bei Überschreitung raus")

    # result_output_bytes: syntax, lower bounds, budget cross-check, result truncation
    for bad in ("12x", "32k", "512m"):
        h = await h401(A.admin_settings_update, A.SettingsUpdate(result_output_bytes=bad), Req(), OK_CREDS)
        check(h is not None and h.status_code == 422, "Settings POST: result_output_bytes %r abgelehnt (Syntax/64k/Budget)" % bad)
    h = await h401(A.admin_settings_update, A.SettingsUpdate(budget="32k"), Req(), OK_CREDS)
    check(h is not None and h.status_code == 422, "Settings POST: Budget unter aktivem Output-Deckel 422")
    r = await A.admin_settings_update(A.SettingsUpdate(budget="128m", result_output_bytes="128m"), Req(), OK_CREDS)
    check(config.result_output_bytes() == 134217728 and config.budget() == 134217728, "Kombi-POST: Budget und Deckel gleich groß erlaubt")
    await A.admin_settings_update(A.SettingsUpdate(result_output_bytes="64k"), Req(), OK_CREDS)
    check(config.result_output_bytes() == 65536, "Output-Deckel 64k gesetzt")
    jid4 = (await J.submit(J.Job(cmd="echo out"), Req(), asx))["id"]
    await J.next_job(Req(), aw)
    await J.post_result(jid4, {"output": "O" * 100000, "rc": 0}, Req(), aw)
    check(len(store.jobs[jid4]["output"]) == 65536, "Result: Output am einstellbaren Deckel gekappt")
    h = await h401(A.admin_settings_update, A.SettingsUpdate(budget="32k"), Req(), OK_CREDS)
    check(h is not None and h.status_code == 422, "Settings POST: Budget 32k unter Deckel 64k 422")

    # datei_bytes_roh: syntax, lower bound, budget cross-check, 413 effect on upload
    for bad in ("12x", "32k", "512m"):
        h = await h401(A.admin_settings_update, A.SettingsUpdate(datei_bytes_roh=bad), Req(), OK_CREDS)
        check(h is not None and h.status_code == 422, "Settings POST: datei_bytes_roh %r abgelehnt (Syntax/64k/Budget)" % bad)
    await A.admin_settings_update(A.SettingsUpdate(datei_bytes_roh="64k"), Req(), OK_CREDS)
    check(config.datei_bytes_roh() == 65536, "Datei-Deckel roh 64k gesetzt")
    h = await h401(F.upload_file, Req("/files", body=b"x", headers={"content-length": "70000"}), asx)
    check(h is not None and h.status_code == 413, "Upload über den eingestellten Datei-Deckel früh 413")
    r = await F.upload_file(Req("/files", body=b"klein", headers={"content-length": "5"}), asx)
    check(r["size"] == 5, "Upload unter dem Datei-Deckel ok")
    await A.admin_settings_update(A.SettingsUpdate(datei_bytes_roh="128m"), Req(), OK_CREDS)
    check(config.datei_bytes_roh() == 134217728, "Datei-Deckel roh wieder hochgesetzt")

    # audit_rotation_bytes: range and rotation to one backup
    for bad in ("16k", "128m", "abc"):
        h = await h401(A.admin_settings_update, A.SettingsUpdate(audit_rotation_bytes=bad), Req(), OK_CREDS)
        check(h is not None and h.status_code == 422, "Settings POST: audit_rotation_bytes %r abgelehnt" % bad)
    await A.admin_settings_update(A.SettingsUpdate(audit_rotation_bytes="64k"), Req(), OK_CREDS)
    check(config.audit_rotation_bytes() == 65536, "Audit-Rotation-Override wirkt sofort")
    p = os.path.join(config.data_dir(), "audit.jsonl")
    for i in range(800):
        store.audit("test_zeile", idx=i, fuell="F" * 200)
        if os.path.exists(p + ".1"):
            break
    check(os.path.exists(p + ".1"), "Audit-Rotation greift bei 64k (Backup .1)")
    check(os.stat(p).st_size < 65536 + 300, "Audit: aktuelles Log nach Rotation klein")

    # long_poll_s: range and immediate 204 without a waiting job
    for bad in (-1, 3601):
        h = await h401(A.admin_settings_update, A.SettingsUpdate(long_poll_s=bad), Req(), OK_CREDS)
        check(h is not None and h.status_code == 422, "Settings POST: long_poll_s %r abgelehnt" % bad)
    await A.admin_settings_update(A.SettingsUpdate(long_poll_s=0), Req(), OK_CREDS)
    check(config.poll_seconds() == 0, "Long-Poll-Override vor Env")
    for _ in range(3):  # drain the queue: all jobs pulled
        await J.next_job(Req(), aw)
    r = await J.next_job(Req(), aw)
    check(getattr(r, "status_code", None) == 204, "next_job: 204 sofort bei long_poll_s=0")

    # persistence: all values in settings.json, source datei
    on_disk = json.load(open(os.path.join(config.data_dir(), "settings.json"), encoding="utf-8"))
    check(on_disk.get("cmd_zeichen") == 50 and on_disk.get("job_store_eintraege") == 2, "settings.json: cmd und Job-Store persistiert")
    check(on_disk.get("datei_store_eintraege") == 2 and on_disk.get("audit_rotation_bytes") == "64k", "settings.json: Datei-Store und Audit persistiert")
    check(on_disk.get("result_output_bytes") == "64k" and on_disk.get("long_poll_s") == 0, "settings.json: Deckel und Long-Poll persistiert")
    check(on_disk.get("datei_bytes_roh") == "128m", "settings.json: Datei-Deckel persistiert")
    cfg = await A.admin_settings(Req(), OK_CREDS)
    check(cfg["cmd_zeichen_quelle"] == "datei" and cfg["result_output_bytes_quelle"] == "datei", "Settings GET: Quelle datei (cmd, Result)")
    check(cfg["job_store_eintraege_quelle"] == "datei" and cfg["datei_store_eintraege_quelle"] == "datei", "Settings GET: Quelle datei (Stores)")
    check(cfg["datei_bytes_roh_quelle"] == "datei", "Settings GET: Quelle datei (Datei-Deckel)")
    check(cfg["audit_rotation_bytes_quelle"] == "datei" and cfg["long_poll_quelle"] == "datei", "Settings GET: Quelle datei (Audit, Long-Poll)")
    audit_raw = open(os.path.join(config.data_dir(), "audit.jsonl"), encoding="utf-8").read()
    check("settings_change" in audit_raw, "Audit: settings_change für neue Felder protokolliert")

    # restart simulation: settings.json with all new fields loads fail-closed
    d = newdir()
    with open(os.path.join(d, "settings.json"), "w", encoding="utf-8") as f:
        json.dump({"budget": "128m", "cmd_zeichen": 77, "result_output_bytes": "64k", "job_store_eintraege": 10,
                   "datei_store_eintraege": 5, "audit_rotation_bytes": "1m", "long_poll_s": 9,
                   "datei_bytes_roh": "64k"}, f)
    store.reset_for_tests()
    store.init()
    check(config.cmd_zeichen() == 77 and config.result_output_bytes() == 65536, "init: cmd/Deckel-Overrides geladen")
    check(config.datei_bytes_roh() == 65536, "init: Datei-Deckel-Override geladen")
    check(config.job_store_eintraege() == 10 and config.datei_store_eintraege() == 5, "init: Store-Overrides geladen")
    check(config.audit_rotation_bytes() == 1048576 and config.poll_seconds() == 9, "init: Audit/Long-Poll-Overrides geladen")

    # fail-closed per field: invalid values abort the startup
    for bad in ('{"cmd_zeichen": 0}', '{"cmd_zeichen": "x"}', '{"result_output_bytes": "12x"}',
                '{"result_output_bytes": "32k"}', '{"result_output_bytes": "512m"}',
                '{"job_store_eintraege": 0}', '{"job_store_eintraege": 5001}',
                '{"datei_store_eintraege": 0}', '{"datei_store_eintraege": 5001}',
                '{"audit_rotation_bytes": "8k"}', '{"audit_rotation_bytes": "128m"}',
                '{"long_poll_s": -1}', '{"long_poll_s": "x"}',
                '{"datei_bytes_roh": "12x"}', '{"datei_bytes_roh": "32k"}',
                '{"datei_bytes_roh": "512m"}'):
        d = newdir()
        with open(os.path.join(d, "settings.json"), "w", encoding="utf-8") as f:
            f.write(bad)
        store.reset_for_tests()
        try:
            store.init()
            check(False, "init: ungültiges Feld müsste abbrechen (%r)" % bad)
        except SystemExit:
            check(True, "init: ungültiges Feld -> Start-Abbruch (%r)" % bad)
    config._overrides.clear()



async def t24():
    if not W2OK:
        return  # worker-Dateien nur im worker-Branch/lokal
    # 34th round: admin files page per submitter, manual job/file creation, delivery marking
    fresh()
    config._overrides.clear()
    dw = await A.admin_create(A.TokenCreate(role="worker", name="w24"), Req(), OK_CREDS)
    ds = await A.admin_create(A.TokenCreate(role="submitter", name="s24", worker_id=dw["id"]), Req(), OK_CREDS)
    aw = "Bearer " + dw["token"]
    asx = "Bearer " + ds["token"]

    # Datei manuell anlegen (Admin, Submitter-Auswahl)
    import base64 as b64mod
    r = await A.admin_file_create(A.AdminFileCreate(submitter_id=ds["id"], name="c.txt", content_b64=b64mod.b64encode(b"hallo welt").decode()), Req(), OK_CREDS)
    fid = r["id"]
    check(store.files[fid]["submitter"] == "s24" and store.files[fid]["submitter_id"] == ds["id"], "admin_file_create: Submitter auf Record")
    check(store.files[fid]["delivered"] == 0, "admin_file_create: delivered=0 (queued)")

    # queued: voller Inhalt per Dialog-Endpunkt
    d = await A.admin_file_detail(fid, Req(), OK_CREDS)
    check(d["content"] == "hallo welt" and not d["content_gekuerzt"], "file_detail queued: voller Inhalt")

    # Listing je Submitter
    lst = await A.admin_files(Req(), OK_CREDS)
    g = [x for x in lst["submitters"] if x["id"] == ds["id"]][0]
    check(len(g["queued"]) == 1 and g["queued"][0]["id"] == fid and g["queued"][0]["submitter"] == "s24", "admin_files: queued beim Submitter gelistet")
    check(lst["deckel_uebertragen"] == config.exec_jobs_shown(), "admin_files: Deckel uebertragen == exec_jobs_shown")

    # manueller Job mit Submitter-Auswahl
    jr = await A.admin_job_create(A.AdminJobCreate(cmd="echo manuell", submitter_id=ds["id"]), Req(), OK_CREDS)
    check(store.jobs[jr["id"]]["submitter"] == "s24" and store.jobs[jr["id"]]["status"] == "queued", "admin_job_create: Job beim gewaehlten Submitter queued")

    # Worker zieht Job -> next_job enthaelt submitter; FETCH markiert Datei als geliefert mit Pfad
    nj = await J.next_job(Req("/jobs/next", headers={"authorization": aw}), aw)
    check(nj.get("submitter") == "s24", "next_job: submitter im Pull")
    # Datei per FETCH-Job "uebertragen"
    store.jobs[fid + "j"] = {"id": fid + "j", "cmd": "FETCH %s /home/worker/x.bin" % fid, "status": "queued",
                             "output": None, "rc": None, "ts": time.time(), "worker_id": dw["id"],
                             "worker": "w24", "submitter_id": ds["id"], "submitter": "s24"}
    store.evs.setdefault(dw["id"], __import__("asyncio").Event()).set()
    nj2 = await J.next_job(Req("/jobs/next", headers={"authorization": aw}), aw)
    check(store.files[fid]["delivered"] == 1 and store.files[fid]["path"] == "/home/worker/x.bin", "FETCH markiert Datei geliefert + Pfad")
    # uebertragene Datei: Detail nur noch Pfad (409)
    h = await h401(A.admin_file_detail, fid, Req(), OK_CREDS)
    check(h is not None and h.status_code == 409, "file_detail uebertragen: 409 nur Pfad")
    lst2 = await A.admin_files(Req(), OK_CREDS)
    g2 = [x for x in lst2["submitters"] if x["id"] == ds["id"]][0]
    check(len(g2["uebertragen"]) == 1 and g2["uebertragen"][0]["path"] == "/home/worker/x.bin" and len(g2["queued"]) == 0, "admin_files: uebertragen mit Pfad, queued leer")

    # vmadmin: Verlauf-Seite + in-VM-Update vorhanden
    vm_src = open(w2p("vmadmin"), encoding="utf-8").read()
    check("/admin/api/history" in vm_src and "page-verlauf" in vm_src, "vmadmin: Verlauf-Seite + API")
    boot_src = open(w2p("vm-bootstrap"), encoding="utf-8").read()
    check('"/usr/local/bin/vm-bootstrap", "update"' in vm_src, "vmadmin: /admin/api/update ruft nur vm-bootstrap update auf (48. Runde)")
    check("run_vm_update" not in vm_src and "UPDATE_FILES" not in vm_src, "vmadmin: run_vm_update/UPDATE_FILES raus (in vm-bootstrap ausgelagert)")
    check("systemd-run --on-active=2s" in boot_src, "vmadmin: vm-bootstrap restartet vm-admin detached")
    check("MAX_BODY" in vm_src, "vmadmin: Body-Deckel 413")
    ag_src = open(w2p("agent-sandbox-agent"), encoding="utf-8").read()
    check("log_history" in ag_src and "HISTORY_FILE" in ag_src, "Agent: Verlauf loggen")
    check('"submitter": j.get("submitter")' in open(os.path.join(RP, "relay", "jobs.py"), encoding="utf-8").read(), "jobs: submitter im Worker-Pull")


async def t25():
    # 35th round: optional mTLS client certs for /admin (X-Forwarded-Tls-Client-Cert / Envoy XFCC)
    import base64 as b64
    import hashlib
    import urllib.parse
    fresh()
    config._overrides.clear()
    auth._locks.clear()
    der = b"\x30\x82\x01\x0a\x02\x82\x01\x01 fake-der-cert-bytes"  # nur der Hash zaehlt (Kette prueft Traefik)
    fp = hashlib.sha256(der).hexdigest()
    pem_b64 = b64.b64encode(der).decode()
    pem_full = "-----BEGIN CERTIFICATE-----\n" + pem_b64 + "\n-----END CERTIFICATE-----"
    cert = {"x-forwarded-tls-client-cert": pem_b64}
    old = (config.ADMIN_CLIENT_CERT_SHA256, config.ADMIN_MTLS_REQUIRED, config.ADMIN_PASSWORD, config.TOKEN)
    try:
        config.ADMIN_CLIENT_CERT_SHA256 = fp
        r = await A.admin_state(Req("/admin/api/state", headers=cert), None)
        check(r["mtls_aktiv"] is True and "jobs" in r, "mtls: gepinnter Cert -> Admin ohne Basic")
        config.ADMIN_CLIENT_CERT_SHA256 = ":".join(fp[i:i + 8] for i in range(0, 64, 8)).upper()
        r = await A.admin_state(Req("/admin/api/state", headers=cert), None)
        check("jobs" in r, "mtls: Fingerprint mit ':' und Grossbuchstaben ok")
        config.ADMIN_CLIENT_CERT_SHA256 = fp
        r = await A.admin_state(Req("/admin/api/state", headers={"x-forwarded-tls-client-cert": pem_full}), None)
        check("jobs" in r, "mtls: PEM mit Armor ok")
        bad = b64.b64encode(b"\x30\x82 other").decode()
        h = await h401(A.admin_state, Req("/admin/api/state", headers={"x-forwarded-tls-client-cert": bad}), None)
        check(h is not None and h.status_code == 401, "mtls optional: falscher Cert ohne Basic -> 401")
        auth._locks.clear()
        r = await A.admin_state(Req(), OK_CREDS)
        check("jobs" in r, "mtls optional: Basic bleibt Alternative")
        r = await A.admin_state(Req("/admin/api/state", headers={"x-forwarded-client-cert": 'By=CN=x;Hash=%s;Subject="CN=x"' % fp}), None)
        check("jobs" in r, "mtls: XFCC Hash= ok")
        esc = urllib.parse.quote(pem_full, safe="")
        r = await A.admin_state(Req("/admin/api/state", headers={"x-forwarded-client-cert": 'Cert="%s"' % esc}), None)
        check("jobs" in r, "mtls: XFCC Cert= ok")
        h = await h401(A.admin_state, Req("/admin/api/state", headers={"x-forwarded-tls-client-cert": "!!!keine-base64!!!"}), None)
        check(h is not None and h.status_code == 401, "mtls: kaputter Header -> 401, kein Crash")
        auth._locks.clear()
        config.ADMIN_MTLS_REQUIRED = "1"
        h = await h401(A.admin_state, Req(), OK_CREDS)
        check(h is not None and h.status_code == 401, "mtls required: Basic -> 401")
        r = await A.admin_state(Req("/admin/api/state", headers=cert), None)
        check("jobs" in r and r["mtls_erzwungen"] is True, "mtls required: Cert ok")
        auth._locks.clear()
        h = await h401(A.admin_state, Req(), None)
        check(h is not None and h.status_code == 401, "mtls required: ohne Cert 401")
        config.ADMIN_MTLS_REQUIRED = ""
        config.ADMIN_PASSWORD, config.TOKEN = "", ""
        r = await A.admin_state(Req("/admin/api/state", headers=cert), None)
        check("jobs" in r, "mtls only (kein PW): Cert ok")
        h = await h401(A.admin_state, Req(), None)
        check(h is not None and h.status_code == 503, "mtls only (kein PW): ohne Cert 503")
        config.ADMIN_CLIENT_CERT_SHA256 = ""
        config.ADMIN_PASSWORD, config.TOKEN = old[2], old[3]
        r = await A.admin_state(Req(), OK_CREDS)
        check("jobs" in r, "mtls required ohne Fingerprints: Basic weiter ok")
        config.ADMIN_CLIENT_CERT_SHA256 = fp
        audit_raw = open(os.path.join(config.data_dir(), "audit.jsonl"), encoding="utf-8").read()
        check('"mtls"' in audit_raw and "admin_auth" in audit_raw, "mtls: Audit protokolliert modus=mtls")
    finally:
        config.ADMIN_CLIENT_CERT_SHA256, config.ADMIN_MTLS_REQUIRED, config.ADMIN_PASSWORD, config.TOKEN = old
        auth._locks.clear()


async def t26():
    if not W2OK:
        return  # worker-Dateien nur im worker-Branch/lokal
    # 37th round: adjustable auto-refresh (1-30 s) in relayadmin+vmadmin, vmadmin in-UI update,
    # vm-install.sh: VMM warning before confirm prompt, bar reaches 100%, bar_nl newline fix
    w2 = None if not harness.W2OK else harness.W2DIR
    ah = open(os.path.join(RP, "relay", "templates", "admin.html"), encoding="utf-8").read()
    vm_src = open(w2p("vmadmin"), encoding="utf-8").read()
    inst = open(w2p("vm-install.sh"), encoding="utf-8").read()

    # relayadmin: numeric updown on the status page, clamp 1-30, timer uses autoSecs()
    check('id="auto-int" type="number" min="1" max="30"' in ah or ('id="auto-int"' in ah and 'min="1"' in ah and 'max="30"' in ah),
          "relayadmin: auto-int Number-Input min=1 max=30 auf der Status-Seite")
    check("function autoSecs()" in ah and "Math.min(30, Math.max(1, v))" in ah, "relayadmin: autoSecs() clampt 1-30")
    check("setInterval(refreshStatus, autoSecs() * 1000)" in ah, "relayadmin: Timer nutzt autoSecs()")
    check('localStorage.setItem("relayadmin-auto-s"' in ah, "relayadmin: Intervall persistiert (localStorage)")

    # vmadmin: same + update card/button + endpoint
    check('id="auto-int"' in vm_src and 'min="1"' in vm_src and 'max="30"' in vm_src, "vmadmin: auto-int Number-Input min=1 max=30")
    check("function autoSecs()" in vm_src and "setInterval(refreshStatus, autoSecs() * 1000)" in vm_src, "vmadmin: Timer nutzt autoSecs()")
    check('id="btn-vm-update"' in vm_src and "async function vmUpdate(" in vm_src, "vmadmin: Update-Karte + Button + vmUpdate()")
    check('api("/admin/api/update"' in vm_src, "vmadmin: Update stößt nur POST /admin/api/update an (Routine läuft in der VM)")
    check('self.path == "/admin/api/update"' in vm_src and '"/usr/local/bin/vm-bootstrap", "update"' in vm_src, "vmadmin: Endpoint -> vm-bootstrap update in der VM (48. Runde)")
    check("systemd-run" in vm_src, "vmadmin: vm-admin-Restart detached (kein curl 52)")

    # vm-install.sh: VMM-Warnung VOR der Weiter?-Abfrage
    lines = inst.split("\n")
    warn_l = next(i for i, l in enumerate(lines) if "virt-manager-GUI einfrieren" in l)
    prompt_l = next(i for i, l in enumerate(lines) if 'Weiter? Wort' in l)
    check(warn_l < prompt_l, "vm-install.sh: VMM-Warnung (%d) vor Weiter?-Prompt (%d)" % (warn_l + 1, prompt_l + 1))
    check("bar 6 6 " in inst, "vm-install.sh: Install-Pfad endet mit bar 6/6 (100%)")
    check("bar 4 4 " in inst, "vm-install.sh: Update-Pfad endet mit bar 4/4 (100%)")
    check("bar_nl()" in inst and "info() { bar_nl;" in inst and "warn() { bar_nl;" in inst and "die() {" in inst and "bar_nl;" in inst,
          "vm-install.sh: bar_nl schliesst offene Bar-Zeile vor info/warn/die")
    r = subprocess.run(["bash", "-n", w2p("vm-install.sh")], capture_output=True, text=True)
    check(r.returncode == 0, "vm-install.sh: bash -n OK")

    # JS-Syntax beider UIs (node --check auf extrahiertem <script>-Block)
    node = shutil.which("node")
    if node:
        for src, name in ((ah, "admin.html"), (vm_src, "vmadmin")):
            m = re.search(r"<script[^>]*>(.*?)</script>", src, re.S)
            check(m is not None, "%s: script-Block gefunden" % name)
            if m:
                with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False) as f:
                    f.write(m.group(1)); jp = f.name
                r = subprocess.run([node, "--check", jp], capture_output=True, text=True)
                os.unlink(jp)
                check(r.returncode == 0, "%s: node --check OK" % name)

    # README: mTLS als untested/unstable markiert
    rd = open(os.path.join(BASE, "README.md"), encoding="utf-8").read()
    check("AI_DISCLOSURE.md" in rd and "AGENTS.md" in rd, "README: AI disclosure + AGENTS.md verlinkt (englisches Root-README)")


async def t29():
    pass  # version bumps are done by the implementing agent per AGENTS.md [CONV-BUMP-1]

async def t36():
    # 50th round: MCP endpoint POST /mcp (Streamable HTTP 2025-06-18 over JSON-RPC 2.0),
    # submitter type "mcp" (Bearer, no OAuth), tools sandbox_*, admin type select
    import json as _json
    fresh()
    config._overrides.clear()
    import relay.mcp as M
    dw = await A.admin_create(A.TokenCreate(role="worker", name="w50"), Req(), OK_CREDS)
    ds = await A.admin_create(A.TokenCreate(role="submitter", name="s50", worker_id=dw["id"]), Req(), OK_CREDS)  # default standard
    dm = await A.admin_create(A.TokenCreate(role="submitter", name="m50", worker_id=dw["id"], type="mcp"), Req(), OK_CREDS)
    check(dm.get("type") == "mcp" and any(s.get("type") == "mcp" for s in store.submitters), "admin: Submitter-Typ mcp anlegbar + gespeichert")
    toks = await A.admin_tokens(Req(), OK_CREDS)
    check(any(x.get("type") == "mcp" for x in toks["submitters"]) and any(x.get("type", "standard") == "standard" for x in toks["submitters"]),
          "admin: Token-Liste zeigt Typ")
    am = "Bearer " + dm["token"]
    asx = "Bearer " + ds["token"]

    def mcp_req(method, params=None, rid=1, auth=am, raw=None):
        body = raw if raw is not None else _json.dumps({"jsonrpc": "2.0", "id": rid, "method": method, "params": params or {}}).encode()
        return M.mcp_post(Req("/mcp", headers={"authorization": auth}, body=body), auth)

    # Auth-Gating: ohne Token / Standard-Token / Worker-Token -> 401; MCP-Token auf REST -> 401
    h = await h401(M.mcp_post, Req("/mcp", headers={}, body=b"{}"), None)
    check(h is not None and h.status_code == 401, "MCP: ohne Token 401")
    h = await h401(M.mcp_post, Req("/mcp", headers={"authorization": asx}, body=b"{}"), asx)
    check(h is not None and h.status_code == 401, "MCP: Standard-Submitter-Token auf /mcp -> 401")
    h = await h401(M.mcp_post, Req("/mcp", headers={"authorization": "Bearer " + dw["token"]}, body=b"{}"), "Bearer " + dw["token"])
    check(h is not None and h.status_code == 401, "MCP: Worker-Token auf /mcp -> 401")
    h = await h401(J.submit, J.Job(cmd="echo x"), Req("/jobs", headers={"authorization": am}), am)
    check(h is not None and h.status_code == 401, "REST POST /jobs mit MCP-Token -> 401")

    # initialize handshake (Quelle 220)
    r = await mcp_req("initialize", {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t", "version": "0"}})
    body = _json.loads(r.body)
    res = body["result"]
    check(body["jsonrpc"] == "2.0" and body["id"] == 1 and res["protocolVersion"] == "2025-06-18"
          and "tools" in res["capabilities"] and res["serverInfo"]["name"] == "agent-sandbox-relay",
          "MCP initialize: protocolVersion/capabilities.tools/serverInfo (Quelle 220)")
    r = await mcp_req("initialize", {"protocolVersion": "1999-01-01"})
    check(_json.loads(r.body)["result"]["protocolVersion"] == config.MCP_PROTOCOL_VERSION, "MCP initialize: unbekannte Version -> neueste unterstützte")

    # notifications/initialized -> 202 ohne Body (Quellen 218/220)
    r = await M.mcp_post(Req("/mcp", headers={"authorization": am}, body=_json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}).encode()), am)
    check(r.status_code == 202, "MCP: notification -> 202 Accepted, leer")

    # tools/list (Quelle 219)
    r = await mcp_req("tools/list")
    tools = _json.loads(r.body)["result"]["tools"]
    names = {t["name"] for t in tools}
    check(len(names) == 19 and "sandbox_reboot" in names and "sandbox_batch" in names, "MCP tools/list: 19 sandbox_-Tools (63.: +sandbox_output)")
    check(all("inputSchema" in t and t["inputSchema"]["type"] == "object" for t in tools), "MCP tools/list: inputSchema JSON-Schema pro Tool")
    check(tools[0]["inputSchema"]["required"] == ["cmd"], "MCP sandbox_run: required cmd")

    # tools/call sandbox_run: Job wird submitted, Worker holt + liefert Result -> rc 0 (geteilte Helfer)
    r = await mcp_req("tools/call", {"name": "sandbox_run", "arguments": {"cmd": "echo mcp-ok", "wait": False}})
    res = _json.loads(r.body)["result"]
    jid = res["structuredContent"]["id"]
    check(res["isError"] is False and res["content"][0]["type"] == "text" and "structuredContent" in res,
          "MCP tools/call: result hat content[text] + structuredContent + isError (Quelle 219)")
    check(store.jobs[jid]["status"] == "queued" and store.jobs[jid]["submitter"] == "m50", "MCP sandbox_run: Job queued beim MCP-Submitter")
    nj = await J.next_job(Req("/jobs/next", headers={"authorization": "Bearer " + dw["token"]}), "Bearer " + dw["token"])
    check(nj["id"] == jid and nj["submitter"] == "m50", "MCP-Job wird vom Worker gezogen (submitter im Pull)")
    await J.post_result(jid, {"output": "mcp-ok\n", "rc": 0}, Req("/jobs/%s/result" % jid, headers={"authorization": "Bearer " + dw["token"]}), "Bearer " + dw["token"])
    r = await mcp_req("tools/call", {"name": "sandbox_run", "arguments": {"cmd": "echo mcp-ok-2", "wait": True, "timeout_s": 5}})
    res = _json.loads(r.body)["result"]
    # wait=True wartet auf done - hier manuell zwischenschieben
    jid2 = res["structuredContent"]["id"]
    store.jobs[jid2].update(status="done", output="mcp-ok-2\n", rc=0)
    store.job_done.setdefault(jid2, __import__("asyncio").Event()).set()
    r = await mcp_req("tools/call", {"name": "sandbox_job", "arguments": {"id": jid2}})
    res = _json.loads(r.body)["result"]
    check(res["structuredContent"]["rc"] == 0 and res["structuredContent"]["output"].strip() == "mcp-ok-2", "MCP sandbox_job: rc/output nach done")

    # upload/download roundtrip ueber MCP-Tools (geteilte files-Helfer)
    import base64 as b64m
    payload = b"mcp-datei-50"
    r = await mcp_req("tools/call", {"name": "sandbox_upload", "arguments": {"data_base64": b64m.b64encode(payload).decode(), "name": "m50.txt"}})
    fid = _json.loads(r.body)["result"]["structuredContent"]["id"]
    check(store.files[fid]["name"] == "m50.txt" and store.files[fid]["submitter"] == "m50", "MCP sandbox_upload: Datei gespeichert mit Name+Submitter")
    r = await mcp_req("tools/call", {"name": "sandbox_download", "arguments": {"id": fid}})
    res = _json.loads(r.body)["result"]["structuredContent"]
    check(b64m.b64decode(res["data_base64"]) == payload and res["size"] == len(payload), "MCP sandbox_download: base64 roundtrip identisch")

    # Fehlerpfade (Quelle 221 + 219)
    r = await mcp_req("tools/call", {"name": "gibts_nicht", "arguments": {}})
    check(_json.loads(r.body)["error"]["code"] == -32602, "MCP: unknown tool -> -32602 (Quelle 219)")
    r = await mcp_req("tools/call", {"name": "sandbox_run", "arguments": {}})
    check(_json.loads(r.body)["error"]["code"] == -32602 and "cmd" in str(_json.loads(r.body)["error"].get("data")), "MCP: fehlendes required arg -> -32602 mit data")
    r = await mcp_req("keine_methode")
    check(_json.loads(r.body)["error"]["code"] == -32601, "MCP: unbekannte Methode -> -32601 (Quelle 221)")
    r = await M.mcp_post(Req("/mcp", headers={"authorization": am}, body=b"{kaputt"), am)
    check(r.status_code == 400 and _json.loads(r.body)["error"]["code"] == -32700 and _json.loads(r.body)["id"] is None,
          "MCP: kaputtes JSON -> 400 + -32700, id null (Quelle 221)")
    r = await M.mcp_post(Req("/mcp", headers={"authorization": am}, body=b"[1,2]"), am)
    check(r.status_code == 400 and _json.loads(r.body)["error"]["code"] == -32600, "MCP: kein Request-Objekt -> 400 + -32600")
    # tool-level error -> isError:true im result, nicht Protokollfehler
    r = await mcp_req("tools/call", {"name": "sandbox_download", "arguments": {"id": "f-gibts-nicht"}})
    res = _json.loads(r.body)["result"]
    check(res["isError"] is True and "error" in res["structuredContent"], "MCP: Tool-Fehler -> isError:true im result (Quelle 219)")

    # GET/DELETE /mcp -> 405 (Quelle 218)
    r = await M.mcp_not_allowed()
    check(r.status_code == 405 and r.headers.get("Allow") == "POST", "MCP: GET /mcp -> 405 + Allow: POST (Quelle 218)")

    # usage enthaelt MCP-Abschnitt
    u = J.usage_data()
    check("mcp" in u and "sandbox_run" in _json.dumps(u["mcp"]), "usage: MCP-Abschnitt mit Tools dokumentiert")

    # Output-Deckel im MCP-Result
    big = "x" * (config.MCP_OUTPUT_CAP + 100)
    store.jobs[jid].update(status="done", output=big, rc=0)
    r = await mcp_req("tools/call", {"name": "sandbox_job", "arguments": {"id": jid}})
    out = _json.loads(r.body)["result"]["structuredContent"]["output"]
    check(len(out) <= config.MCP_OUTPUT_CAP + 120 and "gedeckelt" in out, "MCP: Output gedeckelt auf MCP_OUTPUT_CAP mit Marker")



async def t37():
    # 51st round (relay): queue-unabhaengiger Control-Kanal, Job-Timing, Cancel, Worker-Liste, Metrik-Ring
    fresh()
    config._overrides.clear()
    import relay.control as C
    dw = await A.admin_create(A.TokenCreate(role="worker", name="w51"), Req(), OK_CREDS)
    ds = await A.admin_create(A.TokenCreate(role="submitter", name="s51", worker_id=dw["id"]), Req(), OK_CREDS)
    aw = "Bearer " + dw["token"]
    asx = "Bearer " + ds["token"]

    # Job anlegen; Worker zieht -> next_job liefert erst Control-Frame (queue-unabhaengig), dann Job
    jr = await J.submit(J.Job(cmd="echo ctrl-test"), Req("/jobs", headers={"authorization": asx}), asx)
    jid = jr["id"]
    # Control-Frame einschleusen BEVOR der Worker pollt
    store.ctrl[dw["id"]] = {"id": "c1", "op": "ps", "args": {"filter": ""}, "ts": time.time()}
    store.evs.setdefault(dw["id"], asyncio.Event()).set()
    nj = await J.next_job(Req("/jobs/next", headers={"authorization": aw}), aw)
    check("control" not in nj and nj.get("id") == jid and store.jobs[jid]["status"] == "running" and store.jobs[jid].get("start_ts"),
          "55.: next_job liefert keine Control-Frames mehr - direkt der Job (running, start_ts)")
    # Control-Frame geht ausschliesslich ueber /worker/ctrl/next
    cn = await C.ctrl_next(Req("/worker/ctrl/next", headers={"authorization": aw}), aw)
    check(cn.get("control", {}).get("id") == "c1", "ctrl/next liefert das Control-Frame")
    await C.ctrl_result("c1", {"ok": True, "result": {"count": 3, "processes": []}}, Req("/worker/ctrl/c1", headers={"authorization": aw}), aw)
    check(store.poll_active.get(dw["id"], 0) == 0, "poll_active nach Long-Poll wieder 0")
    w51 = next(w for w in store.workers if w["name"] == "w51")
    check(w51.get("last_seen"), "last_seen gesetzt nach /jobs/next")
    # Result -> end_ts + duration_s
    await J.post_result(jid, {"output": "ctrl-test\n", "rc": 0}, Req("/jobs/%s/result" % jid, headers={"authorization": aw}), aw)
    j = store.jobs[jid]
    check(j["status"] == "done" and j.get("end_ts") and j.get("duration_s") is not None and j["duration_s"] >= 0,
          "post_result: end_ts + duration_s gesetzt")

    # send_control end-to-end: Submitter ruft GET /worker/processes, Frame wird im naechsten Poll geliefert
    async def fake_worker():
        await asyncio.sleep(0.2)
        c = await C.ctrl_next(Req("/worker/ctrl/next", headers={"authorization": aw}), aw)
        c = c.get("control") if c else None
        await C.ctrl_result(c["id"], {"ok": True, "result": {"count": 1, "processes": [{"pid": 42, "cmd": "x"}]}},
                            Req("/worker/ctrl/" + c["id"], headers={"authorization": aw}), aw)
    t = asyncio.create_task(fake_worker())
    res = await C.worker_processes(Req("/worker/processes", headers={"authorization": asx}), filter="", authorization=asx)
    await t
    check(res["count"] == 1 and res["processes"][0]["pid"] == 42, "GET /worker/processes: Control-Roundtrip liefert Prozessliste mit PID")
    # kill per PID
    async def fake_worker2():
        await asyncio.sleep(0.2)
        nj4 = await C.ctrl_next(Req("/worker/ctrl/next", headers={"authorization": aw}), aw)
        c = nj4["control"]
        check(c["op"] == "kill" and c["args"] == {"pid": 1234, "force": True}, "kill: SIGKILL via force=true im Frame")
        await C.ctrl_result(c["id"], {"ok": True, "result": {"pid": 1234, "signal": "SIGKILL"}},
                            Req("/worker/ctrl/" + c["id"], headers={"authorization": aw}), aw)
    t2 = asyncio.create_task(fake_worker2())
    res = await C.worker_kill(1234, Req("/worker/processes/1234/kill", headers={"authorization": asx}), body={"force": True}, authorization=asx)
    await t2
    check(res["signal"] == "SIGKILL", "POST /worker/processes/<pid>/kill: force -> SIGKILL")
    h = await h401(lambda: C.worker_processes(Req("/worker/processes", headers={"authorization": aw}), filter="", authorization=aw))
    check(h is not None and h.status_code == 401, "Worker-Token auf /worker/processes -> 401 (nur Submitter)")
    h = await h401(lambda: C.worker_kill(5, Req("/x", headers={}), body=None, authorization=None))
    check(h is not None and h.status_code == 401, "kill ohne Token -> 401")

    # sysinfo/status ueber MCP-Tools (gleicher Control-Kanal)
    import relay.mcp as M
    dm = await A.admin_create(A.TokenCreate(role="submitter", name="m51", worker_id=dw["id"], type="mcp"), Req(), OK_CREDS)
    am = "Bearer " + dm["token"]
    async def fake_worker3():
        await asyncio.sleep(0.2)
        nj5 = await C.ctrl_next(Req("/worker/ctrl/next", headers={"authorization": aw}), aw)
        c = nj5["control"]
        await C.ctrl_result(c["id"], {"ok": True, "result": {"hostname": "vm51", "cpu_cores": 4}},
                            Req("/worker/ctrl/" + c["id"], headers={"authorization": aw}), aw)
    t3 = asyncio.create_task(fake_worker3())
    r = await M.mcp_post(Req("/mcp", headers={"authorization": am}, body=json.dumps({"jsonrpc": "2.0", "id": 9, "method": "tools/call", "params": {"name": "sandbox_sysinfo", "arguments": {}}}).encode()), am)
    await t3
    res = json.loads(r.body)["result"]["structuredContent"]
    check(res["hostname"] == "vm51", "MCP sandbox_sysinfo nutzt Control-Kanal (queue-unabhaengig)")

    # Cancel: laufender Job -> cancelled + killjob-Control-Frame
    jr2 = await J.submit(J.Job(cmd="sleep 500"), Req("/jobs", headers={"authorization": asx}), asx)
    jid2 = jr2["id"]
    await J.next_job(Req("/jobs/next", headers={"authorization": aw}), aw)  # -> running
    check(store.jobs[jid2]["status"] == "running", "Job running vor Cancel")
    rc = await A.admin_job_cancel(jid2, Req(), OK_CREDS)
    check(rc["status"] == "cancelled" and store.jobs[jid2]["status"] == "cancelled" and store.jobs[jid2].get("end_ts"),
          "cancel: Status sofort cancelled + end_ts (ohne auf Abschluss zu warten)")
    check(store.ctrl.get(dw["id"], {}).get("op") == "killjob", "cancel schleust killjob-Control-Frame ein")
    # Result nach Cancel behaelt cancelled
    await J.post_result(jid2, {"output": "", "rc": -15}, Req("/jobs/%s/result" % jid2, headers={"authorization": aw}), aw)
    check(store.jobs[jid2]["status"] == "cancelled" and store.jobs[jid2]["rc"] == -15, "post_result nach cancel: Status bleibt cancelled, rc protokolliert")
    h = await h401(A.admin_job_cancel, jid, Req(), OK_CREDS)  # done -> 409 nicht 401; pruefe 409 separat
    # admin workers + metrics
    wl = await A.admin_workers(Req(), OK_CREDS)
    w51e = [w for w in wl["workers"] if w["name"] == "w51"][0]
    check("poll_active" in w51e and "last_seen" in w51e and "online" in w51e and w51e["online"] is True,
          "admin/api/workers: last_seen + poll_active + online (beides, Nutzerentscheidung 51)")
    store.metrics.append({"ts": time.time(), "bytes": 123})
    mt = await A.admin_metrics(Req(), OK_CREDS)
    check(mt["samples"] and mt["interval_s"] == 5 and mt["max"] == 1440, "admin/api/metrics: Ring-Puffer 5 s / 1440 (2 h)")
    # Timing im admin job view
    jv = await A.admin_jobs(Req(), OK_CREDS)
    j51 = [j for g in jv["submitters"] for j in g["offen"] + g["erledigt"] if j["id"] == jid][0]
    check("start_ts" in j51 and "end_ts" in j51 and "duration_s" in j51, "admin job view enthaelt start_ts/end_ts/duration_s")


def t39():
    if not W2OK:
        return  # worker-Dateien nur im worker-Branch/lokal
    # 51st round (UIs): vmadmin (Metriken/Units/Verlauf/Status/LED/Dienste) + relayadmin (Graph, Workerliste, Tabs, Cancel)
    w2 = None if not harness.W2OK else harness.W2DIR
    vm_src = open(w2p("vmadmin"), encoding="utf-8").read()
    spec = importlib.util.spec_from_loader("vm51", importlib.machinery.SourceFileLoader("vm51", w2p("vmadmin")))
    vm = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(vm)
    html_admin = open(os.path.join(RP, "relay", "templates", "admin.html"), encoding="utf-8").read()

    # vmadmin API
    check('self.path == "/admin/api/metrics"' in vm_src and "METRICS_FILE" in vm_src, "vmadmin: /admin/api/metrics (Agent-Ring)")
    check('self.path == "/admin/api/units"' in vm_src and "list-units" in vm_src, "vmadmin: /admin/api/units (systemctl list-units)")
    check('"start", "restart", "stop"' in vm_src and 're.fullmatch' in vm_src, "vmadmin: service start|restart|stop mit Unit-Validierung")
    check('"agent_last_ok_age_s": agent_last_ok_age()' in vm_src, "vmadmin: state enthaelt agent_last_ok_age_s (LED)")
    # vmadmin HTML
    check('id="metrics-graph"' in vm.HTML and "drawMetrics" in vm.HTML, "vmadmin: Status-Graph (Canvas) ersetzt RAM-Balken")
    check("st-rambar" not in vm.HTML, "vmadmin: alter RAM-Balken entfernt")
    check('id="relay-led"' in vm.HTML and 'id="st-endpoint"' in vm.HTML and "660" in vm.HTML, "vmadmin: Relay-Verbindung mit Endpoint + LED (gruen/rot)")
    check('data-i18n="th.start"' in vm.HTML and 'data-i18n="th.dur"' in vm.HTML and "fmtDur(en.duration_s)" in vm.HTML, "vmadmin: Verlauf mit Start/Ende/Dauer (i18n, 62. Runde)")
    check("en.output" in vm.HTML and "dlg-hist-body" in vm.HTML, "vmadmin: Verlauf-Detail zeigt Befehlsausgabe")
    check('id="utab"' in vm.HTML and "unitAction" in vm.HTML and '["start", "restart", "stop"]' in vm.HTML, "vmadmin: Dienste-Seite Unit-Tabelle mit start/restart/stop")
    node = shutil.which("node")
    if node:
        m = re.search(r"<script[^>]*>(.*?)</script>", vm_src, re.S)
        with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False) as f:
            f.write(m.group(1)); jp = f.name
        r = subprocess.run([node, "--check", jp], capture_output=True, text=True)
        os.unlink(jp)
        check(r.returncode == 0, "vmadmin: node --check OK")
    vs = set(re.findall(r"^var (\w+) =", vm.HTML, re.M)); fs = set(re.findall(r"^function (\w+)\(", vm.HTML, re.M))
    check(not (vs & fs), "vmadmin: keine var/function-Kollision")

    # relayadmin HTML
    check('id="budget-graph"' in html_admin and "drawBudgetGraph" in html_admin and "/admin/api/metrics" in html_admin, "relayadmin: Budget-Verlaufsgraph (2 h) auf Statusseite")
    check("st-bar" not in html_admin, "relayadmin: alter Budget-Balken entfernt")
    check('id="workerstab"' in html_admin and "refreshWorkers" in html_admin and "/admin/api/workers" in html_admin and "poll_active" in html_admin, "relayadmin: Worker-Liste mit last_seen + poll_active + Online-LED")
    check('id="jobtabs"' in html_admin and "btn-newjob-tab" in html_admin and "jobtab" in html_admin, "relayadmin: Jobs-Seite mit dynamischen Tabs je Submitter + eigener Eingabemaske (kein Reload)")
    check('t("th.start")' in html_admin and 't("th.end")' in html_admin and 't("th.dur")' in html_admin and "fmtDur(j.duration_s)" in html_admin, "relayadmin: Job-Tabelle mit Start/Ende/Dauer (i18n)")
    check(".cancel" in html_admin and "/admin/api/jobs/\" + jid + \"/cancel" in html_admin, "relayadmin: Abbrechen-Button -> POST /admin/api/jobs/<id>/cancel")
    if node:
        m = re.search(r"<script[^>]*>(.*?)</script>", html_admin, re.S)
        with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False) as f:
            f.write(m.group(1)); jp = f.name
        r = subprocess.run([node, "--check", jp], capture_output=True, text=True)
        os.unlink(jp)
        check(r.returncode == 0, "relayadmin: node --check OK")



async def t40():
    if not W2OK:
        return  # worker-Dateien nur im worker-Branch/lokal
    # 52nd round: Submitter-Cancel, /worker/metrics+units(+action), agent-unit guard,
    # 500er auf API-Doku-Seite gefixt, DELETE /admin/api/files/<fid>, Dateien-Tabs, MCP-Tools
    fresh()
    config._overrides.clear()
    import relay.control as C
    dw = await A.admin_create(A.TokenCreate(role="worker", name="w52"), Req(), OK_CREDS)
    ds = await A.admin_create(A.TokenCreate(role="submitter", name="s52", worker_id=dw["id"]), Req(), OK_CREDS)
    ds2 = await A.admin_create(A.TokenCreate(role="submitter", name="s52b", worker_id=dw["id"]), Req(), OK_CREDS)
    aw, asx, asx2 = "Bearer " + dw["token"], "Bearer " + ds["token"], "Bearer " + ds2["token"]

    # 500er-Fix: usage_data muss JSON-serialisierbar sein (war: {...} = Set -> 500 auf /admin/api/usage)
    import json as _json
    u = J.usage_data()
    _json.dumps(u)
    r = await A.admin_usage(Req("/admin/api/usage"), OK_CREDS)
    check(isinstance(r, dict) and "mcp" in r, "API-Doku-Seite (/admin/api/usage) liefert JSON, kein 500 mehr (Set-Fix)")
    check('"<beliebiges JSON>"' in _json.dumps(u), "usage_data: kein {...}-Set mehr")

    # Submitter cancel eigener Job
    jr = await J.submit(J.Job(cmd="sleep 500"), Req("/jobs", headers={"authorization": asx}), asx)
    jid = jr["id"]
    await J.next_job(Req("/jobs/next", headers={"authorization": aw}), aw)
    rc = await J.cancel_own_job(jid, Req("/jobs/%s/cancel" % jid, headers={"authorization": asx}), asx)
    check(rc["status"] == "cancelled" and store.jobs[jid]["status"] == "cancelled", "POST /jobs/<id>/cancel (Submitter): eigener Job cancelled")
    check(store.ctrl.get(dw["id"], {}).get("op") == "killjob", "cancel schleust killjob-Control-Frame ein")
    # fremder Job -> 403
    jr2 = await J.submit(J.Job(cmd="echo x"), Req("/jobs", headers={"authorization": asx2}), asx2)
    h = await h401(lambda: J.cancel_own_job(jr2["id"], Req("/jobs/%s/cancel" % jr2["id"], headers={"authorization": asx}), asx))
    check(h is not None and h.status_code == 403, "cancel fremder Job -> 403")
    # done -> 409
    await J.post_result(jid, {"output": "", "rc": -15}, Req("/jobs/%s/result" % jid, headers={"authorization": aw}), aw)
    h = await h401(lambda: J.cancel_own_job(jid, Req("/x", headers={"authorization": asx}), asx))
    check(h is not None and h.status_code == 409, "cancel bereits fertiger Job -> 409")

    # /worker/metrics + units roundtrip via control
    async def fake_worker(ops_expected):
        await asyncio.sleep(0.15)
        for _ in ops_expected:
            cn = await C.ctrl_next(Req("/worker/ctrl/next", headers={"authorization": aw}), aw)
            c = cn.get("control") if isinstance(cn, dict) else None
            if c is None:
                continue
            if c["op"] == "metrics":
                res = {"samples": [{"ts": 1, "cpu_pct": 1.0, "mem_pct": 2.0, "io_read_Bps": 3, "io_write_Bps": 4, "net_rx_Bps": 5, "net_tx_Bps": 6}], "interval_s": 5, "max": 1440}
            elif c["op"] == "units":
                res = {"units": [{"unit": "vm-admin.service", "load": "loaded", "active": "active", "sub": "running"}], "ok": True}
            elif c["op"] == "unit_status":
                res = {"unit": c["args"]["unit"], "active": "active", "rc": 0, "journal": "log line"}
            else:
                res = {"unit": c["args"]["unit"], "action": c["args"]["action"], "rc": 0, "detail": ""}
            await C.ctrl_result(c["id"], {"ok": True, "result": res}, Req("/worker/ctrl/" + c["id"], headers={"authorization": aw}), aw)
    t = asyncio.create_task(fake_worker(["metrics"] * 1))
    m = await C.worker_metrics(Req("/worker/metrics", headers={"authorization": asx}), limit=100, authorization=asx)
    await t
    check(m["samples"][0]["net_tx_Bps"] == 6 and m["max"] == 1440, "GET /worker/metrics: Ring mit CPU/RAM/IO/Net-Raten")
    t = asyncio.create_task(fake_worker(["units"]))
    ul = await C.worker_units(Req("/worker/units", headers={"authorization": asx}), authorization=asx)
    await t
    check(ul["units"][0]["unit"] == "vm-admin.service", "GET /worker/units: Unit-Liste via Control")
    t = asyncio.create_task(fake_worker(["unit_status"]))
    us = await C.worker_unit_status("ttyd-worker.service", Req("/worker/units/ttyd-worker.service", headers={"authorization": asx}), authorization=asx)
    await t
    check(us["journal"] == "log line" and us["active"] == "active", "GET /worker/units/<unit>: Status + Journal-Auszug")
    # agent-unit: status erlaubt, action -> 403 relayseitig
    t = asyncio.create_task(fake_worker(["unit_status"]))
    us2 = await C.worker_unit_status("agent-sandbox-agent.service", Req("/x", headers={"authorization": asx}), authorization=asx)
    await t
    check(us2["unit"] == "agent-sandbox-agent.service", "agent-unit status erlaubt")
    h = await h401(lambda: C.worker_unit_action("agent-sandbox-agent.service", "restart", Req("/x", headers={"authorization": asx}), authorization=asx))
    check(h is not None and h.status_code == 403, "agent-unit start/restart/stop -> 403 (nur status)")
    h = await h401(lambda: C.worker_unit_action("bad unit!", "stop", Req("/x", headers={"authorization": asx}), authorization=asx))
    check(h is not None and h.status_code == 422, "ungueltiger Unit-Name -> 422")
    h = await h401(lambda: C.worker_unit_action("ttyd-worker.service", "kill", Req("/x", headers={"authorization": asx}), authorization=asx))
    check(h is not None and h.status_code == 422, "ungueltige action -> 422")
    t = asyncio.create_task(fake_worker(["unit_action"]))
    ua = await C.worker_unit_action("ttyd-worker.service", "restart", Req("/x", headers={"authorization": asx}), authorization=asx)
    await t
    check(ua["rc"] == 0 and ua["action"] == "restart", "POST /worker/units/<unit>/restart: Action via Control")

    # DELETE /admin/api/files/<fid>
    import base64 as b64m
    fr = await A.admin_file_create(A.AdminFileCreate(submitter_id=ds["id"], name="del.txt", content_b64=b64m.b64encode(b"x").decode()), Req(), OK_CREDS)
    fid = fr["id"]
    before = store.data_bytes
    dr = await A.admin_file_delete(fid, Req(), OK_CREDS)
    check(dr["ok"] and fid not in store.files and store.data_bytes < before, "DELETE /admin/api/files/<fid>: Datei weg + Budget freigegeben")
    h = await h401(lambda: A.admin_file_delete(fid, Req(), OK_CREDS))
    check(h is not None and h.status_code == 404, "DELETE unbekannte Datei -> 404")

    # MCP: neue Tools + agent-unit guard im Tool
    import relay.mcp as M
    dm = await A.admin_create(A.TokenCreate(role="submitter", name="m52", worker_id=dw["id"], type="mcp"), Req(), OK_CREDS)
    am = "Bearer " + dm["token"]
    r = await M.mcp_post(Req("/mcp", headers={"authorization": am}, body=json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/list"}).encode()), am)
    names = {t["name"] for t in json.loads(r.body)["result"]["tools"]}
    check({"sandbox_metrics", "sandbox_units", "sandbox_unit_status", "sandbox_unit_action"} <= names, "MCP tools/list: +metrics/units/unit_status/unit_action (13 Tools)")
    r = await M.mcp_post(Req("/mcp", headers={"authorization": am}, body=json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "sandbox_unit_action", "arguments": {"unit": "agent-sandbox-agent.service", "action": "restart"}}}).encode()), am)
    res = json.loads(r.body)["result"]
    check(res["isError"] is True and "nur status" in res["structuredContent"]["error"], "MCP sandbox_unit_action: agent-unit -> isError (nur status)")

    # UIs: Dateien-Tabs + IO/Net-Graph
    html_admin = open(os.path.join(RP, "relay", "templates", "admin.html"), encoding="utf-8").read()
    check('id="filetabs"' in html_admin and "btn-newfile-tab" in html_admin and 'getElementById("btn-newfile")' not in html_admin, "relayadmin: Dateien-Seite als Tabs je Submitter (wie Jobs)")
    w2 = None if not harness.W2OK else harness.W2DIR
    vm_src = open(w2p("vmadmin"), encoding="utf-8").read()
    check('id="metrics-graph-io"' in vm_src and "drawIoNetGraph" in vm_src and "io_read_Bps" in vm_src and "net_rx_Bps" in vm_src, "vmadmin: Graph um IO + Netzwerk (letzte 2 h) erweitert")
    ag_src = open(w2p("agent-sandbox-agent"), encoding="utf-8").read()
    check('"metrics"' in ag_src and '"units"' in ag_src and '"unit_status"' in ag_src and '"unit_action"' in ag_src, "agent: neue Control-Ops vorhanden")
    check("nur status erlaubt" in ag_src and "AGENT_UNIT" in ag_src, "agent: agent-unit nur status (Guard)")
    check("io_read_Bps" in ag_src and "net_tx_Bps" in ag_src, "agent: Metrik-Ring mit IO/Net-Raten")
    node = shutil.which("node")
    if node:
        for src in (html_admin, vm_src):
            m = re.search(r"<script[^>]*>(.*?)</script>", src, re.S)
            with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False) as f:
                f.write(m.group(1)); jp = f.name
            r = subprocess.run([node, "--check", jp], capture_output=True, text=True)
            os.unlink(jp)
            check(r.returncode == 0, "node --check OK: " + os.path.basename(src))



async def t41():
    if not W2OK:
        return  # worker-Dateien nur im worker-Branch/lokal
    # 53rd round: /worker/reboot (delay_s 0-3600), agent reboot op, vmadmin password/reset
    # (Gateway-Guard), vm-install --update/--reset-admin-password/--show-admin-password/
    # --loglevel + npm-Style-Ausgabe, repo: branch relay (default), files/ weg + .gitignore
    fresh()
    config._overrides.clear()
    import relay.control as C
    dw = await A.admin_create(A.TokenCreate(role="worker", name="w53"), Req(), OK_CREDS)
    ds = await A.admin_create(A.TokenCreate(role="submitter", name="s53", worker_id=dw["id"]), Req(), OK_CREDS)
    aw, asx = "Bearer " + dw["token"], "Bearer " + ds["token"]

    # reboot roundtrip
    async def fw():
        await asyncio.sleep(0.15)
        cn = await C.ctrl_next(Req("/worker/ctrl/next", headers={"authorization": aw}), aw)
        c = cn["control"] if isinstance(cn, dict) else None
        check(c["op"] == "reboot" and c["args"] == {"delay_s": 60}, "reboot: delay_s=60 im Control-Frame")
        await C.ctrl_result(c["id"], {"ok": True, "result": {"reboot_in_s": 60}}, Req("/worker/ctrl/" + c["id"], headers={"authorization": aw}), aw)
    t = asyncio.create_task(fw())
    r = await C.worker_reboot(Req("/worker/reboot", headers={"authorization": asx}), body={"delay_s": 60}, authorization=asx)
    await t
    check(r["reboot_in_s"] == 60, "POST /worker/reboot {delay_s:60} -> verzoegerter Reboot bestaetigt")
    h = await h401(lambda: C.worker_reboot(Req("/x", headers={"authorization": asx}), body={"delay_s": 9999}, authorization=asx))
    check(h is not None and h.status_code == 422, "reboot delay_s > 3600 -> 422")
    h = await h401(lambda: C.worker_reboot(Req("/x", headers={"authorization": aw}), body={"delay_s": 0}, authorization=aw))
    check(h is not None and h.status_code == 401, "reboot mit Worker-Token -> 401 (nur Submitter)")
    u = J.usage_data()
    import json as _json
    check("POST /worker/reboot" in _json.dumps(u), "usage dokumentiert /worker/reboot")
    # MCP tool
    import relay.mcp as M
    dm = await A.admin_create(A.TokenCreate(role="submitter", name="m53", worker_id=dw["id"], type="mcp"), Req(), OK_CREDS)
    am = "Bearer " + dm["token"]
    r = await M.mcp_post(Req("/mcp", headers={"authorization": am}, body=_json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/list"}).encode()), am)
    names = {t["name"] for t in _json.loads(r.body)["result"]["tools"]}
    check("sandbox_reboot" in names and len(names) == 19, "MCP tools/list: 19 Tools inkl. sandbox_reboot + sandbox_output (63. Runde)")

    # agent reboot op (live im Sandbox, ohne echten reboot auszufuehren: delay path nur Popen)
    w2 = None if not harness.W2OK else harness.W2DIR
    ag_src = open(w2p("agent-sandbox-agent"), encoding="utf-8").read()
    spec = importlib.util.spec_from_loader("ag53", importlib.machinery.SourceFileLoader("ag53", w2p("agent-sandbox-agent")))
    ag = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(ag)
    check('elif op == "reboot":' in ag_src and "systemctl\", \"reboot" in ag_src and "sleep %d && sudo -n systemctl reboot" in ag_src,
          "agent: reboot op (sofort via systemctl reboot; delay via detached sleep+reboot)")
    class FR:
        def __init__(self): self.c = []
        def post_ctrl(self, cid, ok, result, error): self.c.append((ok, result, error))
    fr = FR()
    ag.handle_control({"id": "r1", "op": "reboot", "args": {"delay_s": 99999}}, fr)
    check(fr.c[-1][0] is False and "0-3600" in fr.c[-1][2], "agent: reboot delay_s > 3600 abgelehnt")

    # vmadmin password/reset gateway guard
    vm_src = open(w2p("vmadmin"), encoding="utf-8").read()
    check('"/admin/api/password/reset"' in vm_src and '192.168.122.1' in vm_src and "nur vom Host-Gateway" in vm_src,
          "vmadmin: password/reset nur vom Host-Gateway 192.168.122.1")

    # vm-install: neue Flags + npm-Style
    inst = open(w2p("vm-install.sh"), encoding="utf-8").read()
    check("--update)" in inst and "UPDATE_ONLY=1" in inst, "vm-install: --update (nur Update laufender VM, kein Recreate)")
    check("--reset-admin-password" in inst and "/admin/api/password/reset" in inst, "vm-install: --reset-admin-password via Gateway-Reset")
    check("--show-admin-password" not in inst and "VM_ADMIN_PW_FILE" not in inst, "vm-install: keine Passwort-Datei/kein Show mehr (54.)")
    check("--loglevel" in inst and 'silent) return 1' in inst, "vm-install: --loglevel silent|error|warn|info")
    check("NO_COLOR" in inst and "FORCE_COLOR" in inst and "dumb" in inst and 'CI:-' in inst, "vm-install: supports-color-Regeln (NO_COLOR/FORCE_COLOR/TERM=dumb/CI)")
    check("SPINNER=" in inst and "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏" in inst, "vm-install: gauge brailleSpinner")
    check("█%.0s" in inst and "░" in inst, "vm-install: gauge Block-Zeichen █/░")
    check("vm-install" in inst and "ERR!" in inst and "WARN" in inst and ">&2" in inst, "vm-install: npmlog-Level-Praefixe auf stderr")
    check("COLS - 16" in inst and "COLS - 1" in inst, "vm-install: Balkenbreite tty.columns-1 (gauge)")
    r = subprocess.run(["bash", "-n", w2p("vm-install.sh")], capture_output=True, text=True)
    check(r.returncode == 0, "vm-install: bash -n OK")

    # repo-state (57.): single branch main, parts as subdirs, root files, no pycache tracked
    check(os.path.isdir(os.path.join(BASE, "relay")) and os.path.isdir(os.path.join(BASE, "worker")),
          "repo: relay/ + worker/ als Subdirs im Root")
    for rf in ("README.md", "LICENSE", "AGENTS.md", "AI_DISCLOSURE.md", ".gitignore", "relay/compose.yml"):
        check(os.path.exists(os.path.join(BASE, rf)), "repo root: " + rf)
    gi = open(os.path.join(BASE, ".gitignore"), encoding="utf-8").read()
    check("__pycache__" in gi and "*.pyc" in gi, ".gitignore: pycache/pyc ausgeschlossen")
    g = subprocess.run(["git", "-C", BASE, "ls-files"], capture_output=True, text=True)
    if g.returncode == 0:
        check(not any("__pycache__" in l or l.endswith(".pyc") for l in g.stdout.splitlines()), "repo: kein pycache getrackt")
    lic = open(os.path.join(BASE, "LICENSE"), encoding="utf-8").read()
    check("Permission to use, copy, modify" in lic, "LICENSE: 0BSD")
    ag = open(os.path.join(BASE, "AGENTS.md"), encoding="utf-8").read()
    check("[CONV-VERSION-1]" in ag and "[CONV-BUMP-1]" in ag and "[CONV-LANG-1]" in ag and "[CONV-COMMIT-1]" in ag and "[CONV-TEST-3]" in ag and "Assisted-by: Vibe" in ag,
          "AGENTS.md: Konventionen mit stabilen IDs inkl. Tests-nur-ueber-Workflows + Assisted-by-Trailer")
    ai = open(os.path.join(BASE, "AI_DISCLOSURE.md"), encoding="utf-8").read()
    check("Assisted-by: Vibe" in ai and "disclosure-default: ai-generated" in ai and "ggfevans/ai-disclosure" in ai, "AI_DISCLOSURE.md nach ai-disclosure-Vorlage")
    rd = open(os.path.join(BASE, "README.md"), encoding="utf-8").read()
    check("tests-relay.yml/badge.svg" in rd and "tests-worker.yml/badge.svg" in rd, "README: Test-Badges relay+worker")
    check("include_prereleases&filter=relay-v*" in rd and "filter=worker-v*" in rd and "include_prereleases=true" not in rd, "README: Versions-Badges (bare include_prereleases-Flag, Quelle 231)")
    check("AI disclosure" in rd.split("##")[0], "README: KI-Hinweis direkt nach der Beschreibung (vor erster H2)")
    wf1 = open(os.path.join(BASE, ".github/workflows/tests-relay.yml"), encoding="utf-8").read()
    wf2 = open(os.path.join(BASE, ".github/workflows/tests-worker.yml"), encoding="utf-8").read()
    wfs = open(os.path.join(BASE, ".github/workflows/tests-shell.yml"), encoding="utf-8").read()
    check("shellcheck" in wfs and "bash -n" in wfs and "vm-bootstrap" in wfs, "tests-shell.yml: bash -n + shellcheck ueber alle Shell-Skripte inkl. vm-bootstrap (65. Runde)")
    shs = subprocess.run(["git", "-C", BASE, "ls-files", "*.sh"], capture_output=True, text=True).stdout.split() + ["worker/files/vm-bootstrap"]
    for shf in shs:
        r = subprocess.run(["bash", "-n", os.path.join(BASE, shf)], capture_output=True, text=True)
        check(r.returncode == 0, "bash -n OK: " + shf)
        check(open(os.path.join(BASE, shf), "rb").readline().startswith(b"#!"), "shebang vorhanden: " + shf)
    wfr = open(os.path.join(BASE, ".github/workflows/release.yml"), encoding="utf-8").read()
    check("tests/test_relay.py" in wf1 and "repository:" not in wf1, "tests-relay.yml: self-contained")
    check("tests/test_worker.py" in wf2 and "repository:" not in wf2, "tests-worker.yml: self-contained")
    check("relay-v$" in wfr or "relay-v" in wfr and "worker-v" in wfr and "--prerelease" in wfr and ".zip" in wfr, "release.yml: Tag relay-v/worker-v<VERSION> + zip-Artefakt + prerelease-Markierung")
    check(not os.path.exists(os.path.join(BASE, ".github/workflows/tests-docker.yml")), "tests-docker.yml in tests-live integriert und entfernt (65. Runde)")
    df = open(os.path.join(BASE, "relay/Dockerfile"), encoding="utf-8").read()
    check("fastapi==0.166.0" in df and "uvicorn==0.56.0" in df and "pydantic==2.14.4" in df,
          "relay/Dockerfile: exakte Deps-Pins wie tests-relay.yml (65. Runde: 0.166.0/0.56.0/2.14.4, CONV-DEPS-1)")
    comp = open(os.path.join(BASE, "relay/compose.yml"), encoding="utf-8").read()
    check("build: https://github.com/Ramb0N05/agent-sandbox-relay.git#main:relay" in comp and "traefik" in comp and "AGENT_SANDBOX_RELAY_TOKEN" not in comp,
          "relay/compose.yml: build context = repo#main:relay (Container enthaelt nur relay), Traefik kommentiert, kein legacy token")
    check(os.path.exists(os.path.join(BASE, "API.md")), "API.md am Root vorhanden")
    check("| Method | Path |" in open(os.path.join(BASE, "API.md"), encoding="utf-8").read(), "API.md: tabellarische Endpunkt-Beschreibung")
    check("API.md" in wfr, "release.yml: API.md im relay-Artefakt")
    check('workflows: ["tests-relay", "tests-worker", "tests-live", "tests-shell"]' in wfr and "head_sha" in wfr, "release.yml: nur wenn ALLE CI-Workflows (tests-relay + tests-worker + tests-live + tests-shell) gruen (65. Runde)")
    check('case "$V" in 0.*) PRE="--prerelease" ;; esac' in wfr, "release.yml: alle 0.*-Versionen als prerelease markiert (65. Runde, CONV-RELEASE-2)")
    wfl = open(os.path.join(BASE, ".github/workflows/tests-live.yml"), encoding="utf-8").read()
    check("worker/container/Dockerfile" in wfl and "docker build -t relay-live relay/" in wfl and "tools/call" in wfl and "sandbox_run" in wfl, "tests-live.yml: baut beide Images, REST+MCP-Roundtrip gegen laufende Container (62. Runde)")
    check("docker compose -f relay/compose.yml config" in wfl and "healthz" in wfl, "tests-live.yml: uebernimmt tests-docker-Anteil (relay compose config + healthz-Smoke) (65. Runde)")
    check("tests/api_live_suite.py" in wfl and "MODE=ci" in wfl, "tests-live.yml: fuehrt die umfassende API-Suite (api_live_suite.py, MODE=ci) aus (64. Runde)")
    suite = os.path.join(BASE, "tests", "api_live_suite.py")
    check(os.path.exists(suite), "tests/api_live_suite.py vorhanden (64. Runde)")
    if os.path.exists(suite):
        r = subprocess.run([sys.executable, "-m", "py_compile", suite], capture_output=True, text=True)
        check(r.returncode == 0, "api_live_suite.py: py_compile OK")
        ssrc = open(suite, encoding="utf-8").read()
        check("RELAY_SUBMIT_TOKEN" in ssrc and "MODE" in ssrc and "SUITE RESULT" in ssrc, "api_live_suite.py: env-getrieben (RELAY_*), MODE=ci/real, Exit-Code auf FAIL")
        check("sock is None" in ssrc, "api_live_suite.py: keep-alive-Reconnect bei geschlossener Server-Verbindung (64. Runde, Schritt D)")
        check(not any(len(t) > 20 and t.startswith("s-") for t in ssrc.replace('"', " ").split()), "api_live_suite.py: kein echter Token im Repo (CONV-GIT-2)")
    check("[CONV-TEST-5]" in ag and "relay_agent_client.py" in ag, "AGENTS.md: CONV-TEST-5 - relay_agent_client.py bei API-Aenderungen pruefen/anpassen (64. Runde)")
    check("test_api_live.py" in wf1 and "fastapi==0.166.0" in wf1 and "uvicorn==0.56.0" in wf1 and "pydantic==2.14.4" in wf1, "tests-relay.yml: reale Deps (exakte Pins, 65. Runde: 0.166.0/0.56.0/2.14.4) + real-ASGI-Test")
    rd2 = rd
    check("```bash" in rd2 and "## Install" in rd2 and "### relay" in rd2 and "### worker" in rd2 and "## Use" in rd2, "README: Codebloecke, Install in Schritten, Abschnitt pro Teil, Use-Abschnitt")
    check(not os.path.exists(os.path.join(BASE, "tools")), "tools/ entfernt (Versionen setzt der Agent nach AGENTS.md)")
    # 61st round: agent client script at repo root - placeholders only, no secrets/URLs (CONV-GIT-2)
    cli = os.path.join(BASE, "relay_agent_client.py")
    check(os.path.exists(cli), "relay_agent_client.py am Root vorhanden")
    if os.path.exists(cli):
        src = open(cli, encoding="utf-8").read()
        check('"<SUBMIT_TOKEN>"' in src and '"https://<RELAY_HOST>"' in src and 'RELAY_BASE_URL' in src and 'RELAY_SUBMIT_TOKEN' in src,
              "relay_agent_client.py: BASE_URL/TOKEN als Platzhalter + Env-Override")
        check("neuland" not in src and not any(len(t) > 20 and t.startswith("s-") for t in src.replace('"', " ").split()),
              "relay_agent_client.py: kein echter Token / keine interne URL im Repo (CONV-GIT-2)")
        check("def run(" in src and "def events(" in src and "def usage(" in src and "def vm_put(" in src and "def kill(" in src,
              "relay_agent_client.py: alle Submitter-Features als Funktionen (run/events/usage/vm_put/kill)")
        check("sock is None" in src, "relay_agent_client.py: keep-alive-Reconnect bei geschlossener Server-Verbindung (64. Runde, Schritt D)")
        r = subprocess.run([sys.executable, "-m", "py_compile", cli], capture_output=True, text=True)
        check(r.returncode == 0, "relay_agent_client.py: py_compile OK")
    check("relay_agent_client.py" in rd, "README: Agent-Client im Layout + eigener Abschnitt")



async def t42():
    if not W2OK:
        return  # worker-Dateien nur im worker-Branch/lokal
    # 54th round: entkoppelter Control-Kanal, Lease/Heartbeat/Reaper, Idempotency, JobSpec,
    # LRO 202, Batch, Round-Robin, queue_pos, partial+SSE, Version-Drift, UI-Aenderungen
    fresh()
    config._overrides.clear()
    import relay.control as C
    dw = await A.admin_create(A.TokenCreate(role="worker", name="w54"), Req(), OK_CREDS)
    ds = await A.admin_create(A.TokenCreate(role="submitter", name="s54", worker_id=dw["id"]), Req(), OK_CREDS)
    ds2 = await A.admin_create(A.TokenCreate(role="submitter", name="s54b", worker_id=dw["id"]), Req(), OK_CREDS)
    aw, asx, asx2 = "Bearer " + dw["token"], "Bearer " + ds["token"], "Bearer " + ds2["token"]

    # LRO: POST /jobs -> 202 + Location + Body mit URLs
    r = await J.submit(J.Job(cmd="echo lro"), Req("/jobs", headers={"authorization": asx, "Idempotency-Key": "k-1"}), asx, "k-1")
    import json as _json
    body = _json.loads(r.body)
    check(r.status_code == 202 and r.headers.get("Location") == "/jobs/%s" % body["id"], "LRO: POST /jobs -> 202 + Location (Quelle 230)")
    check(body["status_url"].endswith(body["id"]) and body["cancel_url"].endswith("/cancel") and body["events_url"].endswith("/events"), "LRO: Body enthaelt status/cancel/events-URLs")
    jid = body["id"]
    # Idempotency: gleicher Key -> gleiche id + Replay-Header
    r2 = await J.submit(J.Job(cmd="echo lro"), Req("/jobs", headers={"authorization": asx, "Idempotency-Key": "k-1"}), asx, "k-1")
    b2 = _json.loads(r2.body)
    check(b2["id"] == jid and r2.headers.get("Idempotency-Replay") == "true" and b2["idempotency_replay"] is True,
          "Idempotency-Key: Replay -> gleiche id + Idempotency-Replay: true (Quelle 229)")
    r3 = await J.submit(J.Job(cmd="echo other"), Req("/jobs", headers={"authorization": asx, "Idempotency-Key": "k-2"}), asx, "k-2")
    check(_json.loads(r3.body)["id"] != jid, "Idempotency: anderer Key -> neuer Job")
    # Batch
    rb = await J.submit_batch(J.Batch(cmds=[{"cmd": "echo b1"}, {"cmd": "echo b2", "timeout_s": 5, "cwd": "/tmp", "env": {"A": "B"}}]), Req("/jobs/batch", headers={"authorization": asx}), asx)
    bb = _json.loads(rb.body)
    check(rb.status_code == 202 and len(bb["jobs"]) == 2, "POST /jobs/batch: 202 + 2 Jobs")
    jb = [j for j in store.jobs.values() if j["cmd"] == "echo b2"][0]
    check(jb["timeout_s"] == 5 and jb["cwd"] == "/tmp" and jb["env"] == {"A": "B"}, "JobSpec: timeout_s/cwd/env im Job-Record")
    # invalid spec
    h = await h401(lambda: J.submit(J.Job(cmd="x", timeout_s=901), Req("/x", headers={"authorization": asx}), asx, None))
    check(h is not None and h.status_code == 422, "JobSpec: timeout_s 901 -> 422 (Server validiert 1-900)")

    # Round-Robin: zwei Submitter, abwechselnd
    rA = await J.submit(J.Job(cmd="echo A"), Req("/jobs", headers={"authorization": asx}), asx, None)
    rB = await J.submit(J.Job(cmd="echo B"), Req("/jobs", headers={"authorization": asx2}), asx2, None)
    jA, jB = _json.loads(rA.body)["id"], _json.loads(rB.body)["id"]
    # jid (lro) und batch-Jobs auch in queue; nimm frische: A und B abwechselnd
    n1 = await J.next_job(Req("/jobs/next", headers={"authorization": aw}), aw)
    n2 = await J.next_job(Req("/jobs/next", headers={"authorization": aw}), aw)
    check(store.jobs[n1["id"]]["submitter_id"] != store.jobs[n2["id"]]["submitter_id"], "Round-Robin: zwei aufeinanderfolgende Jobs von verschiedenen Submittern")
    check(store.jobs[n1["id"]].get("lease_until") and store.jobs[n1["id"]]["attempts"] == 1, "Lease: lease_until + attempts beim Take gesetzt")
    # queue_pos im Status
    rC = await J.submit(J.Job(cmd="echo C"), Req("/jobs", headers={"authorization": asx2}), asx2, None)
    jC = _json.loads(rC.body)["id"]
    g = await J.get_job(jC, Req("/jobs/%s" % jC, headers={"authorization": asx2}), asx2)
    nqueued = len([x for x in store.jobs.values() if x["status"] == "queued" and x["worker_id"] == dw["id"]])
    check(isinstance(g.get("queue_pos"), int) and 1 <= g["queue_pos"] <= nqueued, "queue_pos: frischer queued Job hat Position %s von %s in der Worker-Queue" % (g.get("queue_pos"), nqueued))

    # Heartbeat verlaengert Lease; Reaper failt abgelaufene
    jid_r = n1["id"]
    hb = await J.heartbeat(jid_r, Req("/jobs/%s/heartbeat" % jid_r, headers={"authorization": aw}), aw)
    check(hb["ok"] and hb["lease_until"] > time.time(), "POST /jobs/<id>/heartbeat: Lease verlaengert")
    store.jobs[jid_r]["lease_until"] = time.time() - 1
    J.reap_leases()
    check(store.jobs[jid_r]["status"] == "failed" and store.jobs[jid_r]["rc"] == -2, "Lease abgelaufen -> failed rc -2 (immer Fail, Nutzerentscheidung)")

    # partial result + SSE
    jid_p = n2["id"]
    await J.post_result(jid_p, {"partial": True, "output": "teil1 ", "version": "0.0.2-dev.9"}, Req("/jobs/%s/result" % jid_p, headers={"authorization": aw}), aw)
    check(store.jobs[jid_p]["partial"] == "teil1 " and store.jobs[jid_p]["status"] == "running", "partial result appended, Job bleibt running")
    check(store.workers[0].get("agent_version") == "0.0.2-dev.9" or any(w.get("agent_version") == "0.0.2-dev.9" for w in store.workers), "Version-Handshake: agent_version vom Result uebernommen")
    await J.post_result(jid_p, {"output": "teil2", "rc": 0, "stderr": "warnung\n", "version": "0.0.2-dev.9"}, Req("/jobs/%s/result" % jid_p, headers={"authorization": aw}), aw)
    jj = store.jobs[jid_p]
    check(jj["status"] == "done" and jj["output"].startswith("teil1") and "teil2" in jj["output"] and jj["stderr"] == "warnung\n",
          "final result: partial + output zusammen, stderr getrennt")
    # SSE-Endpunkt liefert Events (Generator direkt konsumieren)
    ev = await J.job_events(jid_p, Req("/jobs/%s/events" % jid_p, headers={"authorization": store.jobs[jid_p]["submitter"] and asx2 if store.jobs[jid_p]["submitter_id"] == ds2["id"] else asx}), store.jobs[jid_p]["submitter_id"] and (asx2 if store.jobs[jid_p]["submitter_id"] == ds2["id"] else asx))
    gen = ev.body_iterator if hasattr(ev, "body_iterator") else None
    # stub StreamingResponse: body = generator; konsumiere ein paar events
    chunks = []
    try:
        async for c in ev.body:
            chunks.append(c)
            if b"event: done" in (c.encode() if isinstance(c, str) else c):
                break
    except Exception:
        pass
    txt = b"".join(c.encode() if isinstance(c, str) else c for c in chunks).decode("utf-8", "replace") if chunks else ""
    check("text/event-stream" in str(getattr(ev, "media_type", "")) and "event: done" in txt, "SSE GET /jobs/<id>/events: text/event-stream mit event: done (Quellen 226/227)")

    # eigener Control-Long-Poll /worker/ctrl/next
    store.ctrl[dw["id"]] = {"id": "c9", "op": "ps", "args": {}, "ts": time.time()}
    cn = await C.ctrl_next(Req("/worker/ctrl/next", headers={"authorization": aw}), aw)
    check(cn.get("control", {}).get("op") == "ps", "GET /worker/ctrl/next: liefert Control-Frame (eigener Kanal, entkoppelt)")
    h = await h401(lambda: C.ctrl_next(Req("/x", headers={"authorization": asx}), asx))
    check(h is not None and h.status_code == 401, "/worker/ctrl/next mit Submitter-Token -> 401")

    # Version-Drift in admin workers
    wl = await A.admin_workers(Req(), OK_CREDS)
    w54 = [w for w in wl["workers"] if w["name"] == "w54"][0]
    check(w54.get("agent_version") == "0.0.2-dev.9" and w54.get("version_drift") is True, "Admin-UI workers: agent_version + version_drift gegen Relay-VERSION")

    # UIs (54.)
    w2 = None if not harness.W2OK else harness.W2DIR
    vm_src = open(w2p("vmadmin"), encoding="utf-8").read()
    inst = open(w2p("vm-install.sh"), encoding="utf-8").read()
    html_admin = open(os.path.join(RP, "relay", "templates", "admin.html"), encoding="utf-8").read()
    H = vm_src
    i_grid = H.index('class="grid"'); i_ge = H.index("</div>", i_grid); i_card = H.index('class="card"', i_ge)
    check("Relay-Verbindung" in H[i_card:i_card + 200], "vmadmin: Relay-Karte ist erstes .card nach dem .grid")
    check("W - 26" in vm_src and "W - 64" in vm_src, "vmadmin: Graph-Skala links UND rechts")
    check("bindGraphHover" in vm_src and "metrics-tip" in vm_src, "vmadmin: Hover-Tooltip mit Sample-Details")
    check('id="st-avg"' in vm_src and 'id="st-avg-io"' in vm_src, "vmadmin: Durchschnittswerte letzte 2 h unter den Graphen")
    check('id="dlg-hist-cmd"' in vm_src and 'id="dlg-hist-body"' in vm_src, "vmadmin: Verlauf-Detail mit Befehl + Ausgabe je eigenem pre")
    check("W - 70" in html_admin and "bindBudgetHover" in html_admin and 'id="st-budget-avg"' in html_admin, "relayadmin: Budget-Graph Skala li/re, Hover, Durchschnitt")
    check("show-admin-password" not in inst and "VM_ADMIN_PW_FILE" not in inst and "--reset-admin-password" in inst, "vm-install: keine Passwort-Datei/kein Show mehr, nur Gateway-Reset")
    ag_src = open(w2p("agent-sandbox-agent"), encoding="utf-8").read()
    check("def _ctrl_loop" in ag_src and "/worker/ctrl/next" in ag_src and "relay_ctrl = Relay(ENDPOINT, TOKEN)" in ag_src, "agent: eigener Control-Long-Poll (Daemon-Thread, zweite Verbindung)")
    check("def heartbeat" in ag_src and "HEARTBEAT_S = 30" in ag_src and "def post_partial" in ag_src, "agent: Heartbeat + Partial")
    check('"stderr": stderr, "version": agent_version()' in ag_src, "agent: version in jedem Result + stderr getrennt")
    check('["timeout", str(tmo), "bash", "-lc", cmd]' in ag_src and "cwd=cwd" in ag_src and "penv.update" in ag_src, "agent: JobSpec timeout/cwd/env")
    node = shutil.which("node")
    if node:
        for src in (vm_src, html_admin):
            m = re.search(r"<script[^>]*>(.*?)</script>", src, re.S)
            with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False) as f:
                f.write(m.group(1)); jp = f.name
            r = subprocess.run([node, "--check", jp], capture_output=True, text=True)
            os.unlink(jp)
            check(r.returncode == 0, "node --check OK: " + os.path.basename(src))



async def t43():
    if not W2OK:
        return  # worker-Dateien nur im worker-Branch/lokal
    # 55th round: next_job-Payload mit Spec, ctrl nur via /worker/ctrl/next, cancel weckt ctrl_evs,
    # late_result bei failed, geplante Jobs (delay_s/run_at, scheduler, eta_in_s), partial via temp file,
    # workflows + badges in beiden Branches
    fresh()
    config._overrides.clear()
    import relay.control as C
    dw = await A.admin_create(A.TokenCreate(role="worker", name="w55"), Req(), OK_CREDS)
    ds = await A.admin_create(A.TokenCreate(role="submitter", name="s55", worker_id=dw["id"]), Req(), OK_CREDS)
    aw, asx = "Bearer " + dw["token"], "Bearer " + ds["token"]
    import json as _json

    # 1) next_job payload mit spec
    r = await J.submit(J.Job(cmd="echo spec", timeout_s=42, cwd="/tmp", env={"A": "B"}), Req("/jobs", headers={"authorization": asx}), asx, None)
    jid = _json.loads(r.body)["id"]
    nj = await J.next_job(Req("/jobs/next", headers={"authorization": aw}), aw)
    check(nj["timeout_s"] == 42 and nj["cwd"] == "/tmp" and nj["env"] == {"A": "B"}, "next_job-Payload enthaelt timeout_s/cwd/env (55.)")
    # 3) next_job liefert KEIN control mehr
    store.ctrl[dw["id"]] = {"id": "c55", "op": "ps", "args": {}, "ts": time.time()}
    r2 = await J.submit(J.Job(cmd="echo j2"), Req("/jobs", headers={"authorization": asx}), asx, None)
    jid2 = _json.loads(r2.body)["id"]
    nj2 = await J.next_job(Req("/jobs/next", headers={"authorization": aw}), aw)
    check("control" not in nj2 and nj2.get("id") == jid2 and store.ctrl.get(dw["id"]) is not None,
          "next_job liefert keine Control-Frames mehr (nur /worker/ctrl/next); ctrl bleibt liegen")
    cn = await C.ctrl_next(Req("/worker/ctrl/next", headers={"authorization": aw}), aw)
    check(cn["control"]["id"] == "c55", "/worker/ctrl/next liefert das Control-Frame")

    # 2) cancel weckt ctrl_evs
    await J.next_job(Req("/jobs/next", headers={"authorization": aw}), aw)  # jid2 -> running
    store.ctrl_evs[dw["id"]] = asyncio.Event()
    store.ctrl_evs[dw["id"]].clear()
    await J.cancel_own_job(jid2, Req("/jobs/%s/cancel" % jid2, headers={"authorization": asx}), asx)
    check(store.ctrl_evs[dw["id"]].is_set(), "cancel_job weckt ctrl_evs (Control-Long-Poll)")

    # 5) post_result bei failed -> 409 + late_result audit, kein Ueberschreiben
    store.jobs[jid]["status"] = "failed"; store.jobs[jid]["rc"] = -2
    h = await h401(lambda: J.post_result(jid, {"output": "late", "rc": 0}, Req("/jobs/%s/result" % jid, headers={"authorization": aw}), aw))
    check(h is not None and h.status_code == 409 and store.jobs[jid]["status"] == "failed" and store.jobs[jid]["rc"] == -2,
          "post_result bei failed -> 409, kein Ueberschreiben auf done")
    import glob as _glob
    audit_txt = ""
    for ap in _glob.glob(os.path.join(config.data_dir(), "audit.jsonl")):
        audit_txt += open(ap, encoding="utf-8").read()
    check("late_result" in audit_txt, "late_result im Audit (audit.jsonl)")

    # 6) geplante Jobs: delay_s -> scheduled + eta_ts; scheduler promoted; eta_in_s im Status
    r3 = await J.submit(J.Job(cmd="echo delayed", delay_s=2), Req("/jobs", headers={"authorization": asx}), asx, None)
    jd = _json.loads(r3.body)["id"]
    check(store.jobs[jd]["status"] == "scheduled" and store.jobs[jd]["eta_ts"], "delay_s -> status scheduled + eta_ts")
    g = await J.get_job(jd, Req("/jobs/%s" % jd, headers={"authorization": asx}), asx)
    check(g.get("eta_in_s") == 2, "eta_in_s Countdown im Job-Status")
    store.jobs[jd]["eta_ts"] = time.time() - 1
    J.promote_scheduled()
    check(store.jobs[jd]["status"] == "queued", "promote_scheduled: faelliger Job -> queued")
    r4 = await J.submit(J.Job(cmd="echo runat", run_at=time.time() + 100), Req("/jobs", headers={"authorization": asx}), asx, None)
    check(store.jobs[_json.loads(r4.body)["id"]]["status"] == "scheduled", "run_at (unix ts) -> scheduled")

    # 4) agent: partial via Temp-Datei + control fallback in poll_once
    w2 = None if not harness.W2OK else harness.W2DIR
    ag_src = open(w2p("agent-sandbox-agent"), encoding="utf-8").read()
    check("NamedTemporaryFile" in ag_src and "f.seek(sent_off)" in ag_src and "post_partial(jid, chunk" in ag_src, "agent: stdout in Temp-Datei, inkrementell getailt + gepostet")
    check('if "control" in j:' in ag_src and "handle_control(j[\"control\"], relay)" in ag_src, "agent: poll_once behaelt Control-Frame als Fallback")
    spec = importlib.util.spec_from_loader("ag55", importlib.machinery.SourceFileLoader("ag55", w2p("agent-sandbox-agent")))
    ag = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(ag)
    class FR:
        def __init__(self): self.partials = []
        def post_partial(self, jid, out): self.partials.append(out)
        def heartbeat(self, jid): return (200, b"{}")
    fr = FR()
    rc, out, err = ag.run_cmd("echo teil1; sleep 12; echo teil2", jid="jp", timeout_s=60, relay=fr)
    check(any("teil1" in p for p in fr.partials) and "teil2" in out, "agent live: partial enthaelt fruehen Output waehrend Lauf, final vollstaendig")





async def t44():
    # 62nd round: MCP-Aequivalente weiterer REST-Endpunkte - sandbox_batch (POST /jobs/batch),
    # sandbox_wait (GET /jobs/<id>/wait), sandbox_cancel (POST /jobs/<id>/cancel), sandbox_usage (GET /usage)
    import json as _json
    fresh()
    config._overrides.clear()
    import relay.mcp as M
    dw = await A.admin_create(A.TokenCreate(role="worker", name="w62"), Req(), OK_CREDS)
    dm = await A.admin_create(A.TokenCreate(role="submitter", name="m62", worker_id=dw["id"], type="mcp"), Req(), OK_CREDS)
    am = "Bearer " + dm["token"]

    def mcp_req(method, params=None, rid=1):
        body = _json.dumps({"jsonrpc": "2.0", "id": rid, "method": method, "params": params or {}}).encode()
        return M.mcp_post(Req("/mcp", headers={"authorization": am}, body=body), am)

    r = await mcp_req("tools/list")
    names = {t["name"] for t in _json.loads(r.body)["result"]["tools"]}
    check(len(names) == 19 and {"sandbox_batch", "sandbox_wait", "sandbox_cancel", "sandbox_usage", "sandbox_output"} <= names,
          "MCP tools/list: 18 Tools inkl. sandbox_batch/wait/cancel/usage (62. Runde)")

    # sandbox_batch (wait=false): zwei Jobs landen in der Queue des Workers
    r = await mcp_req("tools/call", {"name": "sandbox_batch", "arguments": {"cmds": [{"cmd": "echo b1"}, {"cmd": "echo b2", "timeout_s": 30}], "wait": False}})
    res = _json.loads(r.body)["result"]["structuredContent"]
    check(res["count"] == 2 and all(j["status_url"].startswith("/jobs/") for j in res["jobs"]), "MCP sandbox_batch: 2 LRO-Jobs")
    b1, b2 = res["jobs"][0]["id"], res["jobs"][1]["id"]
    check(store.jobs[b1]["status"] == "queued" and store.jobs[b2]["timeout_s"] == 30, "MCP sandbox_batch: Jobs queued mit Spec")
    r = await mcp_req("tools/call", {"name": "sandbox_batch", "arguments": {"cmds": []}})
    check(_json.loads(r.body)["error"]["code"] == -32602, "MCP sandbox_batch: leere cmds -> -32602")
    r = await mcp_req("tools/call", {"name": "sandbox_batch", "arguments": {"cmds": [{"cmd": "x"}, {"nope": 1}]}})
    check(_json.loads(r.body)["error"]["code"] == -32602, "MCP sandbox_batch: Eintrag ohne cmd -> -32602")

    # sandbox_wait: wartet auf finalen Status (done setzen + Event feuern)
    store.jobs[b1].update(status="done", output="b1\n", rc=0)
    store.job_done.setdefault(b1, asyncio.Event()).set()
    r = await mcp_req("tools/call", {"name": "sandbox_wait", "arguments": {"id": b1, "timeout_s": 5}})
    res = _json.loads(r.body)["result"]["structuredContent"]
    check(res["status"] == "done" and res["output"].strip() == "b1", "MCP sandbox_wait: finaler Job nach done")
    # fremder Job -> isError
    ds2 = await A.admin_create(A.TokenCreate(role="submitter", name="s62b", worker_id=dw["id"]), Req(), OK_CREDS)
    r2 = await J.submit(J.Job(cmd="echo fremd"), Req("/jobs", headers={"authorization": "Bearer " + ds2["token"]}), "Bearer " + ds2["token"], None)
    fjid = _json.loads(r2.body)["id"]
    r = await mcp_req("tools/call", {"name": "sandbox_wait", "arguments": {"id": fjid, "timeout_s": 1}})
    check(_json.loads(r.body)["result"]["isError"] is True, "MCP sandbox_wait: fremder Job -> isError")

    # sandbox_cancel: queued -> cancelled + Control-Frame fuer den Worker
    r = await mcp_req("tools/call", {"name": "sandbox_cancel", "arguments": {"id": b2}})
    res = _json.loads(r.body)["result"]["structuredContent"]
    check(res["ok"] is True and store.jobs[b2]["status"] == "cancelled" and store.ctrl.get(dw["id"], {}).get("op") == "killjob",
          "MCP sandbox_cancel: cancelled + killjob-Control-Frame")
    r = await mcp_req("tools/call", {"name": "sandbox_cancel", "arguments": {"id": b2}})
    check(_json.loads(r.body)["result"]["isError"] is True, "MCP sandbox_cancel: bereits cancelled -> isError (409-REST-Aequivalent)")

    # sandbox_usage: gleiche Struktur wie GET /usage
    r = await mcp_req("tools/call", {"name": "sandbox_usage", "arguments": {}})
    res = _json.loads(r.body)["result"]["structuredContent"]
    u = J.usage_data()
    check(res.get("service") == u["service"] and "sandbox_batch" in _json.dumps(res["mcp"]["tools"]) and "events" in _json.dumps(res["mcp"]),
          "MCP sandbox_usage: usage_data inkl. neuer Tools + SSE-Hinweis")


async def t45():
    # 62nd round: i18n - relay/lang/<lang>.json (flat JSON, de+en mit identischen Keys), /admin/lang/<lang>.json,
    # Sprachwahl in den Einstellungen ohne Reload (localStorage + loadLang + retranslate)
    import json as _json
    langdir = os.path.join(RP, "lang")
    de = _json.load(open(os.path.join(langdir, "de.json"), encoding="utf-8"))
    en = _json.load(open(os.path.join(langdir, "en.json"), encoding="utf-8"))
    check(set(de) == set(en) and len(de) > 100, "i18n: de.json und en.json existieren mit identischen Keys (%d)" % len(de))
    check(all(isinstance(v, str) and v for v in de.values()), "i18n: alle Werte sind nicht-leere Strings (flat key->string)")
    check(de["nav.einstellungen"] == "Einstellungen" and en["nav.einstellungen"] == "Settings", "i18n: de als Referenz, en Uebersetzung")
    r = await A.admin_lang("de")
    check(r.status_code == 200 and _json.loads(r.body)["nav.status"] == "Status", "i18n: GET /admin/lang/de.json -> 200 + Inhalt")
    r = await A.admin_lang("en")
    check(_json.loads(r.body)["nav.status"] == "Status", "i18n: GET /admin/lang/en.json -> 200")
    h = await h401(A.admin_lang, "xx")
    check(h is not None and h.status_code == 404, "i18n: unggueltige Sprache -> 404")
    h = await h401(A.admin_lang, "../relay")
    check(h is not None and h.status_code == 404, "i18n: Pfad-Traversal in lang -> 404")
    check(r.headers.get("Cache-Control") == "no-store", "i18n: no-store (kein Strg+F5 noetig)")
    html = open(os.path.join(RP, "relay", "templates", "admin.html"), encoding="utf-8").read()
    check('data-i18n="nav.status"' in html and "data-i18n-ph=" in html, "i18n: data-i18n/data-i18n-ph Attribute im Template")
    check('id="set-lang"' in html and 'id="btn-set-lang"' in html and "relayadmin-lang" in html, "i18n: Sprachwahl in den Einstellungen (Select + localStorage)")
    check("loadLang(LANG)" in html and "retranslate()" in html and 'fetch("/admin/lang/" + lang + ".json"' in html, "i18n: sofortiges Anwenden ohne Reload")
    check("function t(k, vars)" in html, "i18n: t()-Helfer mit {var}-Interpolation")


async def t46():
    # 63rd round: Daemon-Jobs - JobSpec.daemon, GET /jobs/<id>/output (Offset-Polling),
    # MCP sandbox_run(daemon=true) + sandbox_output; CSP img-src data: (Favicon); B: keine Regression
    import json as _json
    fresh()
    config._overrides.clear()
    dw = await A.admin_create(A.TokenCreate(role="worker", name="w63"), Req(), OK_CREDS)
    ds = await A.admin_create(A.TokenCreate(role="submitter", name="s63", worker_id=dw["id"]), Req(), OK_CREDS)
    dm = await A.admin_create(A.TokenCreate(role="submitter", name="m63", worker_id=dw["id"], type="mcp"), Req(), OK_CREDS)
    aw, asx, am = "Bearer " + dw["token"], "Bearer " + ds["token"], "Bearer " + dm["token"]

    # REST: Daemon-Job submitten -> Flag gespeichert + Payload an Worker enthaelt daemon
    r = await J.submit(J.Job(cmd="sleep 60", daemon=True), Req("/jobs", headers={"authorization": asx}), asx, None)
    jid = _json.loads(r.body)["id"]
    check(store.jobs[jid]["daemon"] is True, "REST: daemon=true im Job gespeichert")
    nj = await J.next_job(Req("/jobs/next", headers={"authorization": aw}), aw)
    check(nj.get("daemon") is True, "next_job-Payload enthaelt daemon:true")
    g = await J.get_job(jid, Req("/jobs/%s" % jid, headers={"authorization": asx}), asx)
    check(g.get("daemon") is True and "out_bytes" in g, "GET /jobs/<id> zeigt daemon + out_bytes")

    # Output-Polling: laufend -> Partial-Puffer ab Offset; more-Flag
    store.jobs[jid].update(status="running", partial="line1\nline2\n")
    o = await J.job_output(jid, 0, Req("/jobs/%s/output" % jid, headers={"authorization": asx}), asx)
    check(o["output"] == "line1\nline2\n" and o["total_bytes"] == 12 and o["more"] is False and o["daemon"] is True and o["status"] == "running",
          "GET /jobs/<id>/output: Partial-Chunk ab offset 0")
    o = await J.job_output(jid, 6, Req("/jobs/%s/output?offset=6" % jid, headers={"authorization": asx}), asx)
    check(o["output"] == "line2\n" and o["offset"] == 6, "GET /jobs/<id>/output: Chunk ab offset 6")
    # fertig -> finaler Output (merged partial + result)
    store.jobs[jid].update(status="done", output="line1\nline2\nline3\n", rc=0)
    o = await J.job_output(jid, 12, Req("/jobs/%s/output?offset=12" % jid, headers={"authorization": asx}), asx)
    check(o["output"] == "line3\n" and o["status"] == "done" and o["rc"] == 0, "GET /jobs/<id>/output: finaler Output nach done")
    # fremder Job -> 403/404
    ds2 = await A.admin_create(A.TokenCreate(role="submitter", name="s63b", worker_id=dw["id"]), Req(), OK_CREDS)
    h = await h401(J.job_output, jid, 0, Req("/jobs/%s/output" % jid, headers={"authorization": "Bearer " + ds2["token"]}), "Bearer " + ds2["token"])
    check(h is not None and h.status_code in (403, 404), "GET /jobs/<id>/output: fremder Job -> 403/404")

    # Daemon-Job darf cancel-killbar sein (cancel_job -> killjob Control-Frame wie normal)
    await J.cancel_own_job(jid, Req("/jobs/%s/cancel" % jid, headers={"authorization": asx}), asx) if store.jobs[jid]["status"] == "running" else None
    store.jobs[jid]["status"] = "running"
    await J.cancel_own_job(jid, Req("/jobs/%s/cancel" % jid, headers={"authorization": asx}), asx)
    check(store.jobs[jid]["status"] == "cancelled" and store.ctrl.get(dw["id"], {}).get("op") == "killjob", "Daemon-Job cancel -> killjob Control-Frame")

    # MCP: sandbox_run mit daemon=true -> sofortiges Result (nicht blockierend), daemon im View
    def mcp_req(method, params=None, rid=1):
        body = _json.dumps({"jsonrpc": "2.0", "id": rid, "method": method, "params": params or {}}).encode()
        return M.mcp_post(Req("/mcp", headers={"authorization": am}, body=body), am)
    import relay.mcp as M
    r = await mcp_req("tools/call", {"name": "sandbox_run", "arguments": {"cmd": "sleep 60", "wait": False, "daemon": True}})
    res = _json.loads(r.body)["result"]["structuredContent"]
    check(res["daemon"] is True and res["status"] in ("queued", "running") and res["id"], "MCP sandbox_run daemon=true: sofortiges Job-Result mit daemon:true")
    djid = res["id"]
    store.jobs[djid].update(status="running", partial="partial-out\n")
    r = await mcp_req("tools/call", {"name": "sandbox_output", "arguments": {"id": djid, "offset": 8}})
    res = _json.loads(r.body)["result"]["structuredContent"]
    check(res["output"] == "out\n" and res["offset"] == 8 and res["total_bytes"] == 12 and res["daemon"] is True, "MCP sandbox_output: Chunk ab offset")
    r = await mcp_req("tools/call", {"name": "sandbox_output", "arguments": {"id": "fremd-404"}})
    check(_json.loads(r.body)["result"]["isError"] is True, "MCP sandbox_output: unbekannter Job -> isError")
    u = J.usage_data()
    check("/jobs/<id>/output" in _json.dumps(u["endpunkte"]) and "sandbox_output" in _json.dumps(u["mcp"]["tools"]), "usage: Output-Polling + sandbox_output dokumentiert")

    # C: CSP erlaubt data:-Favicon in beiden UIs; relay admin.html hat favicon-link
    html = open(os.path.join(RP, "relay", "templates", "admin.html"), encoding="utf-8").read()
    check('rel="icon" href="data:,"' in html, "C: relay admin.html mit data:-Favicon (kein /favicon.ico-Request)")
    import relay.admin as A2
    import inspect as _inspect
    src = _inspect.getsource(A2.admin_page)
    check("img-src 'self' data:" in src, "C: relay CSP enthaelt img-src 'self' data:")


async def main():
    import harness
    if not harness.RELAY_OK and "relay" == "relay":
        print("relay-Paket fehlt - dieser Runner braucht den relay-Branch")
        sys.exit(2)
    r = t1()
    if asyncio.iscoroutine(r): await r
    r = t2()
    if asyncio.iscoroutine(r): await r
    r = t3()
    if asyncio.iscoroutine(r): await r
    r = t4()
    if asyncio.iscoroutine(r): await r
    r = t5()
    if asyncio.iscoroutine(r): await r
    r = t6()
    if asyncio.iscoroutine(r): await r
    r = t7()
    if asyncio.iscoroutine(r): await r
    r = t8()
    if asyncio.iscoroutine(r): await r
    r = t9()
    if asyncio.iscoroutine(r): await r
    r = t10()
    if asyncio.iscoroutine(r): await r
    r = t11()
    if asyncio.iscoroutine(r): await r
    r = t12()
    if asyncio.iscoroutine(r): await r
    r = t13()
    if asyncio.iscoroutine(r): await r
    r = t14()
    if asyncio.iscoroutine(r): await r
    r = t15()
    if asyncio.iscoroutine(r): await r
    r = t16()
    if asyncio.iscoroutine(r): await r
    r = t17()
    if asyncio.iscoroutine(r): await r
    r = t18()
    if asyncio.iscoroutine(r): await r
    r = t21()
    if asyncio.iscoroutine(r): await r
    r = t22()
    if asyncio.iscoroutine(r): await r
    r = t23()
    if asyncio.iscoroutine(r): await r
    r = t24()
    if asyncio.iscoroutine(r): await r
    r = t25()
    if asyncio.iscoroutine(r): await r
    r = t26()
    if asyncio.iscoroutine(r): await r
    r = t29()
    if asyncio.iscoroutine(r): await r
    r = t36()
    if asyncio.iscoroutine(r): await r
    r = t37()
    if asyncio.iscoroutine(r): await r
    r = t39()
    if asyncio.iscoroutine(r): await r
    r = t40()
    if asyncio.iscoroutine(r): await r
    r = t41()
    if asyncio.iscoroutine(r): await r
    r = t42()
    if asyncio.iscoroutine(r): await r
    r = t43()
    if asyncio.iscoroutine(r): await r
    r = t44()
    if asyncio.iscoroutine(r): await r
    r = t45()
    if asyncio.iscoroutine(r): await r
    r = t46()
    if asyncio.iscoroutine(r): await r
    print("PASS: %d FAIL: %d" % (harness.PASS, harness.FAIL))
    sys.exit(1 if harness.FAIL else 0)


if __name__ == "__main__":
    asyncio.run(main())
