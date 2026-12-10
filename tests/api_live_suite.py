#!/usr/bin/env python3
# api_live_suite.py - comprehensive live API suite for agent-sandbox-relay (64th round).
# Runs against the real docker containers in CI (.github/workflows/tests-live.yml) and
# against the real relay (Schritt D) - stdlib only, driven purely by env vars:
#   RELAY_BASE_URL      e.g. http://127.0.0.1:18001 (CI) or https://<relay-host> (real)
#   RELAY_SUBMIT_TOKEN  standard submitter token (required)
#   RELAY_MCP_TOKEN     mcp submitter token (optional - MCP section skipped without it)
#   RELAY_WORKER_TOKEN  worker token (optional - worker-side checks skipped without it)
#   RELAY_ADMIN_USER / RELAY_ADMIN_PW  admin basic auth (optional - admin section limited without it)
#   MODE                "ci" (default: full incl. admin writes + lockout probe) or
#                       "real" (gentle: no admin writes, no lockout probe, no reboot/unit_action calls;
#                       VM jobs only harmless commands + writes under /tmp only, NEVER /home)
#   RELAY_INSECURE=1    skip TLS verification (self-signed)
# The token is never printed. Exit code 0 = all checks passed.
import base64
import http.client
import json
import os
import ssl
import statistics
import sys
import time
import urllib.parse

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BASE_URL = os.environ.get("RELAY_BASE_URL", "http://127.0.0.1:18001").rstrip("/")
SUBMIT_TOKEN = os.environ.get("RELAY_SUBMIT_TOKEN", "")
MCP_TOKEN = os.environ.get("RELAY_MCP_TOKEN", "")
WORKER_TOKEN = os.environ.get("RELAY_WORKER_TOKEN", "")
ADMIN_USER = os.environ.get("RELAY_ADMIN_USER", "admin")
ADMIN_PW = os.environ.get("RELAY_ADMIN_PW", "")
MODE = os.environ.get("MODE", "ci")
INSECURE = os.environ.get("RELAY_INSECURE") == "1"

_u = urllib.parse.urlsplit(BASE_URL)
HOST, PORT, SCHEME, PREFIX = _u.hostname, _u.port or (443 if _u.scheme == "https" else 80), _u.scheme, _u.path.rstrip("/")
CTX = ssl._create_unverified_context() if INSECURE else ssl.create_default_context()

PASS = 0
FAIL = 0
SKIP = 0


def check(cond, name):
    global PASS, FAIL
    if cond:
        PASS += 1
    else:
        FAIL += 1
        print("FAIL:", name)


def skip(name):
    global SKIP
    SKIP += 1
    print("SKIP:", name)


class Client:
    """keep-alive HTTP client (like relay_agent_client._Relay)"""

    def __init__(self, token=""):
        self.token = token
        self.conn = None

    def _connect(self):
        # 45 s: GET /jobs/<id>/wait?timeout=30 long-polls server-side up to 30 s
        if SCHEME == "https":
            self.conn = http.client.HTTPSConnection(HOST, PORT, timeout=45, context=CTX)
        else:
            self.conn = http.client.HTTPConnection(HOST, PORT, timeout=45)

    def req(self, method, path, body=None, headers=None, raw_body=None):
        # sock is None: server closed the keep-alive connection; getresponse() would
        # raise AttributeError (not OSError) on the dead socket, so reconnect proactively
        if self.conn is None or self.conn.sock is None:
            self._connect()
        h = {"Authorization": "Bearer " + self.token} if self.token else {}
        data = raw_body if raw_body is not None else (json.dumps(body).encode() if body is not None else None)
        if body is not None and raw_body is None and not any(k.lower() == "content-type" for k in (headers or {})):
            h["Content-Type"] = "application/json"
        if headers:
            h.update(headers)
        try:
            self.conn.request(method, PREFIX + path, body=data, headers=h)
            r = self.conn.getresponse()
            payload = r.read()
            return r.status, {k.lower(): v for k, v in r.getheaders()}, payload
        except (http.client.HTTPException, OSError):
            try:
                self.conn.close()
            except Exception:
                pass
            self.conn = None
            self._connect()
            self.conn.request(method, PREFIX + path, body=data, headers=h)
            r = self.conn.getresponse()
            return r.status, {k.lower(): v for k, v in r.getheaders()}, r.read()


def fresh_req(method, path, token="", body=None, raw_body=None, headers=None):
    """one request per fresh connection (cold) - performance comparison"""
    h = {"Authorization": "Bearer " + token} if token else {}
    data = raw_body if raw_body is not None else (json.dumps(body).encode() if body is not None else None)
    if body is not None and raw_body is None and not any(k.lower() == "content-type" for k in (headers or {})):
        h["Content-Type"] = "application/json"
    if headers:
        h.update(headers)
    if SCHEME == "https":
        c = http.client.HTTPSConnection(HOST, PORT, timeout=30, context=CTX)
    else:
        c = http.client.HTTPConnection(HOST, PORT, timeout=30)
    c.request(method, PREFIX + path, body=data, headers=h)
    r = c.getresponse()
    payload = r.read()
    st, hd = r.status, {k.lower(): v for k, v in r.getheaders()}
    c.close()
    return st, hd, payload


def jbody(payload):
    try:
        return json.loads(payload.decode("utf-8"))
    except Exception:
        return None


def mcp(client, token, method, params=None, rid=1, raw=None):
    body = raw if raw is not None else json.dumps({"jsonrpc": "2.0", "id": rid, "method": method, "params": params or {}}).encode()
    st, hd, payload = client.req("POST", "/mcp", raw_body=body,
                                  headers={"Content-Type": "application/json",
                                           "Accept": "application/json, text/event-stream",
                                           "Authorization": "Bearer " + token})
    return st, jbody(payload)


# ---------------------------------------------------------------- sections

def sec_health_auth(sc, wc, mc):
    st, _, p = fresh_req("GET", "/healthz")
    check(st == 200 and jbody(p) == {"ok": True}, "healthz ohne Token -> 200 {ok:true}")
    st, _, _ = fresh_req("GET", "/usage")
    check(st == 401, "usage ohne Token -> 401")
    st, _, _ = fresh_req("GET", "/usage", token=SUBMIT_TOKEN)
    check(st == 200, "usage mit Submitter-Token -> 200")
    st, _, _ = fresh_req("POST", "/healthz", token=SUBMIT_TOKEN, body={})
    check(st == 405, "POST /healthz -> 405")
    st, _, _ = fresh_req("GET", "/gibts-nicht", token=SUBMIT_TOKEN)
    check(st == 404, "unbekannter Pfad -> 404")
    if WORKER_TOKEN:
        st, _, _ = fresh_req("POST", "/jobs", token=WORKER_TOKEN, body={"cmd": "echo x"})
        check(st == 401, "Worker-Token auf POST /jobs -> 401 (Rollen-Trennung)")
        st, _, _ = fresh_req("GET", "/jobs/next", token=SUBMIT_TOKEN)
        check(st in (401, 403), "Submitter-Token auf /jobs/next -> 401/403 (Rollen-Trennung)")
    if MCP_TOKEN:
        st, _, _ = fresh_req("POST", "/jobs", token=MCP_TOKEN, body={"cmd": "echo x"})
        check(st == 401, "MCP-Token auf REST -> 401")
        st, b = mcp(sc, SUBMIT_TOKEN, "ping")
        check(st == 401, "Standard-Token auf /mcp -> 401")


def _admin_aux_pair():
    """CI only: dedicated worker+submitter token pair pinned to each other, so the
    worker-pull test is deterministic (the live container worker cannot see these
    jobs - no race on GET /jobs/next). Returns None without admin rights."""
    if MODE != "ci" or not ADMIN_PW:
        return None
    ac = Client()
    ah = {"Authorization": "Basic " + base64.b64encode((ADMIN_USER + ":" + ADMIN_PW).encode()).decode()}
    st, _, p = ac.req("POST", "/admin/api/tokens", body={"role": "worker", "name": "suite-w2"},
                      headers={**ah, "Content-Type": "application/json"})
    if st != 200:
        return None
    w2tok, w2id = jbody(p)["token"], jbody(p)["id"]
    st, _, p = ac.req("POST", "/admin/api/tokens", body={"role": "submitter", "name": "suite-s2", "worker_id": w2id},
                      headers={**ah, "Content-Type": "application/json"})
    if st != 200:
        ac.req("DELETE", "/admin/api/tokens/" + w2id, headers=ah)
        return None
    return {"wtok": w2tok, "stok": jbody(p)["token"], "w2id": w2id, "s2id": jbody(p)["id"], "ac": ac, "ah": ah}


def _admin_drop_aux(aux):
    if not aux:
        return
    aux["ac"].req("DELETE", "/admin/api/tokens/" + aux["s2id"], headers=aux["ah"])
    aux["ac"].req("DELETE", "/admin/api/tokens/" + aux["w2id"], headers=aux["ah"])


def sec_jobs(sc, wc):
    # submit + LRO + idempotency
    st, hd, p = sc.req("POST", "/jobs", body={"cmd": "echo suite-1"}, headers={"Content-Type": "application/json", "Idempotency-Key": "suite-key-1"})
    check(st == 202 and hd.get("location", "").startswith("/jobs/"), "POST /jobs -> 202 + Location")
    j1 = jbody(p)["id"]
    st, hd2, p2 = sc.req("POST", "/jobs", body={"cmd": "echo suite-1"}, headers={"Content-Type": "application/json", "Idempotency-Key": "suite-key-1"})
    check(st == 202 and jbody(p2)["id"] == j1 and hd2.get("idempotency-replay") == "true", "Idempotency-Key Replay -> gleiche id + Header")
    # invalid specs -> 422
    for bad, name in [({"cmd": "x", "timeout_s": 0}, "timeout_s=0 -> 422"),
                      ({"cmd": "x" * 100001}, "cmd > 100000 -> 422"),
                      ({"cmd": "x", "env": {str(i): "v" for i in range(33)}}, "env > 32 -> 422")]:
        st, _, _ = sc.req("POST", "/jobs", body=bad, headers={"Content-Type": "application/json"})
        check(st == 422, name)
    # batch
    st, _, p = sc.req("POST", "/jobs/batch", body={"cmds": [{"cmd": "echo b1"}, {"cmd": "echo b2"}, {"cmd": "echo b3"}]},
                      headers={"Content-Type": "application/json"})
    check(st == 202 and len(jbody(p)["jobs"]) == 3, "POST /jobs/batch -> 202 mit 3 Jobs")
    st, _, _ = sc.req("POST", "/jobs/batch", body={"cmds": [{"cmd": "x"}] * 51}, headers={"Content-Type": "application/json"})
    check(st == 422, "batch mit 51 cmds -> 422")
    # worker holt Jobs, postet Results -> wait + output (deterministic via aux token pair in CI)
    aux = _admin_aux_pair()
    pull_s = aux["stok"] if aux else (SUBMIT_TOKEN if WORKER_TOKEN else None)
    pull_w = aux["wtok"] if aux else (WORKER_TOKEN or None)
    if pull_s and pull_w:
        pc, pw = Client(pull_s), Client(pull_w)
        ids = []
        for i in range(2):
            st, _, p = pc.req("POST", "/jobs", body={"cmd": "echo pull-%d" % i}, headers={"Content-Type": "application/json"})
            check(st == 202, "Pull-Test: Job submitten -> 202")
            ids.append(jbody(p)["id"])
        for _ in range(len(ids) + 1):
            st, _, p = pw.req("GET", "/jobs/next")
            if st == 204:
                break
            check(st == 200, "GET /jobs/next -> 200 mit Job")
            j = jbody(p)
            check(j and j.get("id") in ids, "Worker zieht Job des eigenen Submitters")
            st2, _, _ = pw.req("POST", "/jobs/%s/result" % j["id"], body={"id": j["id"], "rc": 0, "output": "out-" + j["id"], "version": "suite"},
                               headers={"Content-Type": "application/json"})
            check(st2 == 200, "POST /jobs/<id>/result -> 200")
        st, _, p = pc.req("GET", "/jobs/%s/wait?timeout=30" % ids[0])
        check(st == 200 and jbody(p)["status"] == "done", "Result gepostet -> wait liefert done")
    st, _, p = sc.req("GET", "/jobs/%s/wait?timeout=30" % j1)
    check(st == 200, "GET /jobs/<id>/wait -> 200")
    jw = jbody(p)
    check(jw["status"] in ("done", "running", "queued"), "wait liefert Job-Status (%s)" % jw["status"])
    st, _, p = sc.req("GET", "/jobs/%s/output?offset=0" % j1)
    check(st == 200 and "total_bytes" in jbody(p) and "daemon" in jbody(p), "GET /jobs/<id>/output -> 200 mit total_bytes/daemon")
    # BOLA: zweiter Submitter darf fremde Jobs nicht sehen
    # (nur wenn ADMIN_PW gesetzt - Token anlegen; sonst ueberspringen)
    if ADMIN_PW:
        ac = Client()
        ah = {"Authorization": "Basic " + base64.b64encode((ADMIN_USER + ":" + ADMIN_PW).encode()).decode()}
        st, _, p = ac.req("GET", "/admin/api/tokens", headers=ah)
        wid = jbody(p)["workers"][0]["id"] if jbody(p) and jbody(p).get("workers") else None
        if wid:
            st, _, p = ac.req("POST", "/admin/api/tokens", body={"role": "submitter", "name": "suite-b", "worker_id": wid},
                              headers={**ah, "Content-Type": "application/json"})
            if st == 200:
                btok = jbody(p)["token"]
                bid = jbody(p).get("id")
                bc = Client(btok)
                st, _, _ = bc.req("GET", "/jobs/%s" % j1)
                check(st in (403, 404), "BOLA: Submitter B sieht Job von A nicht (%s)" % st)
                st, _, _ = bc.req("GET", "/jobs/%s/output" % j1)
                check(st in (403, 404), "BOLA: Submitter B pollt Output von A nicht")
                st, _, _ = bc.req("POST", "/jobs/%s/cancel" % j1)
                check(st in (403, 404), "BOLA: Submitter B kann Job von A nicht canceln")
                if bid:
                    ac.req("DELETE", "/admin/api/tokens/" + bid, headers=ah)
    # daemon job: submit daemon, poll output, cancel
    st, _, p = sc.req("POST", "/jobs", body={"cmd": "echo d-start; sleep 25; echo d-end", "daemon": True},
                      headers={"Content-Type": "application/json"})
    dj = jbody(p)["id"]
    check(jbody(p).get("id") == dj, "Daemon-Job submitted")
    st, _, p = sc.req("GET", "/jobs/%s" % dj)
    check(jbody(p).get("daemon") is True, "Job-Status zeigt daemon:true")
    time.sleep(2)
    st, _, p = sc.req("GET", "/jobs/%s/output?offset=0" % dj)
    o = jbody(p)
    check(st == 200 and o["status"] in ("running", "queued", "done") and o["daemon"] is True, "Daemon-Output pollbar waehrend Lauf")
    st, _, p = sc.req("POST", "/jobs/%s/cancel" % dj)
    check(st == 200 and jbody(p)["status"] == "cancelled", "Daemon-Job cancel -> cancelled")
    # SSE: fertiger Job liefert event: done (deterministic via aux pair when available,
    # otherwise the real worker executes it / the wc client drains the queue up to sj)
    sse_sub = Client(aux["stok"]) if aux else sc
    st, _, p = sse_sub.req("POST", "/jobs", body={"cmd": "echo sse-ok"}, headers={"Content-Type": "application/json"})
    sj = jbody(p)["id"]
    pull_w = aux["wtok"] if aux else (WORKER_TOKEN or None)
    if pull_w:
        pw2 = Client(pull_w)
        for _ in range(8):
            st, _, p = pw2.req("GET", "/jobs/next")
            if st == 204:
                break
            j = jbody(p)
            if not j:
                continue
            pw2.req("POST", "/jobs/%s/result" % j["id"], body={"id": j["id"], "rc": 0, "output": "sse-ok\n"},
                     headers={"Content-Type": "application/json"})
            if j.get("id") == sj:
                break
    # SSE lesen (max 40 s bis event: done oder keepalive)
    sse_ok = False
    try:
        if SCHEME == "https":
            c = http.client.HTTPSConnection(HOST, PORT, timeout=120, context=CTX)
        else:
            c = http.client.HTTPConnection(HOST, PORT, timeout=120)
        c.request("GET", PREFIX + "/jobs/%s/events" % sj, headers={"Authorization": "Bearer " + sse_sub.token})
        r = c.getresponse()
        check(r.status == 200 and "text/event-stream" in r.getheader("Content-Type", ""), "SSE /jobs/<id>/events -> 200 text/event-stream")
        # line-based read (HTTPResponse is line-iterable); keepalives arrive every ~15 s,
        # so a line always arrives well within the socket timeout; deadline 90 s covers
        # slow VM pickup over the internet (MODE=real)
        buf = b""
        t0 = time.time()
        while time.time() - t0 < 90:
            line = next(r, None)
            if line is None:
                break
            buf += line
            if b"event: done" in buf or b"event: gone" in buf:
                sse_ok = True
                break
        c.close()
    except Exception:
        pass
    check(sse_ok, "SSE liefert event: done/gone")
    _admin_drop_aux(aux)


def sec_files(sc):
    payload = b"api-live-suite-file-" + str(time.time()).encode()
    st, _, p = sc.req("POST", "/files", raw_body=payload, headers={"Content-Type": "application/octet-stream"})
    check(st == 200 and "id" in jbody(p), "POST /files -> 200 mit id")
    fid = jbody(p)["id"]
    st, _, p = sc.req("GET", "/files/%s" % fid)
    check(st == 200 and p == payload, "GET /files/<id> roundtrip identisch")
    st, _, _ = sc.req("GET", "/files/gibts-nicht-42")
    check(st == 404, "GET /files/<unbekannt> -> 404")
    if MODE == "ci":
        st, _, _ = sc.req("POST", "/files", raw_body=b"x" * (8 * 1024 * 1024 + 1), headers={"Content-Type": "application/octet-stream"})
        check(st == 413, "Datei ueber 8 MiB -> 413 (Cap)")


def sec_worker_control(sc):
    for path, name in [("/worker/sysinfo", "sysinfo"), ("/worker/status", "status"),
                       ("/worker/metrics?limit=10", "metrics"), ("/worker/processes?filter=", "processes")]:
        st, _, p = sc.req("GET", path)
        check(st == 200 and jbody(p) is not None, "GET %s -> 200 mit JSON" % path)
    st, _, _ = sc.req("POST", "/worker/processes/999999/kill", body={})
    check(st in (400, 404, 422, 502), "kill ungueltige PID -> 4xx/502 worker-error (%s)" % st)
    st, _, p = sc.req("GET", "/worker/units")
    check(st == 200, "GET /worker/units -> 200 (Container: evtl. isError-Result, aber HTTP 200 via Control)")


def sec_admin():
    if not ADMIN_PW:
        skip("Admin-Section (kein RELAY_ADMIN_PW)")
        return
    ac = Client()
    ah = {"Authorization": "Basic " + base64.b64encode((ADMIN_USER + ":" + ADMIN_PW).encode()).decode()}
    st, _, p = ac.req("GET", "/admin/api/state", headers=ah)
    check(st == 200 and "version" in jbody(p), "admin state -> 200 mit version")
    st, hd, p = ac.req("GET", "/admin", headers=ah)
    check(st == 200 and "content-security-policy" in hd and "nosniff" in hd.get("x-content-type-options", ""),
          "/admin -> 200 mit CSP + nosniff")
    for path, name in [("/admin/lang/de.json", "lang de"), ("/admin/lang/en.json", "lang en")]:
        st, _, p = ac.req("GET", path)
        check(st == 200 and isinstance(jbody(p), dict) and len(jbody(p)) > 50, "GET %s -> 200 JSON-Dict (%s)" % (path, name))
    st, _, _ = ac.req("GET", "/admin/lang/../relay/auth.py.json")
    check(st == 404, "lang Pfad-Traversal -> 404")
    st, _, _ = ac.req("GET", "/admin/api/settings", headers=ah)
    check(st == 200, "admin settings GET -> 200")
    st, _, _ = ac.req("GET", "/admin/api/audit?limit=10", headers=ah)
    check(st == 200, "admin audit -> 200")
    if MODE == "ci":
        # Token CRUD + Settings-Mutation nur im CI-Container (nie gegen das reale Relay)
        st, _, p = ac.req("GET", "/admin/api/tokens", headers=ah)
        workers = (jbody(p) or {}).get("workers") or []
        check(len(workers) >= 1, "admin tokens: mind. 1 Worker registriert")
        st, _, p = ac.req("POST", "/admin/api/tokens", body={"role": "worker", "name": "suite-w"}, headers={**ah, "Content-Type": "application/json"})
        check(st == 200 and "token" in jbody(p), "admin Token anlegen -> 200")
        tid = jbody(p)["id"]
        st, _, _ = ac.req("PATCH", "/admin/api/tokens/" + tid, body={"name": "suite-w-renamed"}, headers={**ah, "Content-Type": "application/json"})
        check(st == 200, "admin Token umbenennen -> 200")
        st, _, _ = ac.req("DELETE", "/admin/api/tokens/" + tid, headers=ah)
        check(st == 200, "admin Token loeschen -> 200")
        st, _, p = ac.req("GET", "/admin/api/settings", headers=ah)
        old = jbody(p).get("long_poll_s")
        st, _, _ = ac.req("POST", "/admin/api/settings", body={"long_poll_s": 2}, headers={**ah, "Content-Type": "application/json"})
        check(st == 200, "admin settings POST -> 200")
        if old is not None:
            ac.req("POST", "/admin/api/settings", body={"long_poll_s": old}, headers={**ah, "Content-Type": "application/json"})
        # Lockout: nach LOCK_FAILS falschen Logins -> 429 mit Retry-After (nur CI!)
        bad = {"Authorization": "Basic " + base64.b64encode((ADMIN_USER + ":falsch-falsch").encode()).decode()}
        st, hd = None, {}
        for _ in range(8):
            st, hd, _ = ac.req("GET", "/admin/api/state", headers=bad)
            if st == 429:
                break
        check(st == 429 and "retry-after" in hd, "admin Lockout nach Fehlversuchen -> 429 + Retry-After")


def sec_mcp(mc):
    if not MCP_TOKEN:
        skip("MCP-Section (kein RELAY_MCP_TOKEN)")
        return
    st, b = mcp(mc, MCP_TOKEN, "initialize", {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "suite", "version": "0"}})
    check(st == 200 and b["result"]["protocolVersion"] == "2025-06-18" and "tools" in b["result"]["capabilities"], "MCP initialize -> 2025-06-18 + capabilities.tools")
    st, b = mcp(mc, MCP_TOKEN, "initialize", {"protocolVersion": "1999-01-01"})
    check(st == 200 and b["result"]["protocolVersion"] in ("2025-06-18",), "MCP initialize alte Version -> neueste unterstuetzte")
    st, _ = mcp(mc, MCP_TOKEN, "notifications/initialized", raw=json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}).encode())
    check(st == 202, "MCP notification -> 202")
    st, b = mcp(mc, MCP_TOKEN, "tools/list")
    tools = {t["name"]: t for t in b["result"]["tools"]}
    check(len(tools) >= 18, "MCP tools/list -> %d Tools (>=18)" % len(tools))
    check(all("inputSchema" in t for t in tools.values()), "jedes Tool hat inputSchema")
    # negative protocol paths
    st, b = mcp(mc, MCP_TOKEN, "gibts-nicht")
    check(b["error"]["code"] == -32601, "MCP unbekannte Methode -> -32601")
    st, b = mcp(mc, MCP_TOKEN, "tools/call", {"name": "gibts-nicht", "arguments": {}})
    check(b["error"]["code"] == -32602, "MCP unknown tool -> -32602")
    st, b = mcp(mc, MCP_TOKEN, "tools/call", {"name": "sandbox_run", "arguments": {}})
    check(b["error"]["code"] == -32602, "MCP fehlendes required arg -> -32602")
    st, b = mcp(mc, MCP_TOKEN, "ping", raw=b"{kaputt")
    check(st == 400 and b["error"]["code"] == -32700, "MCP kaputtes JSON -> 400 + -32700")
    st, b = mcp(mc, MCP_TOKEN, "ping", raw=b"[1,2]")
    check(st == 400 and b["error"]["code"] == -32600, "MCP Array-Body -> 400 + -32600")
    st, _, _ = fresh_req("GET", "/mcp", token=MCP_TOKEN)
    check(st == 405, "GET /mcp -> 405")
    if MODE == "ci":
        st, _, _ = mc.req("POST", "/mcp", raw_body=b"x" * (1024 * 1024 + 10),
                          headers={"Content-Type": "application/json", "Accept": "application/json, text/event-stream",
                                   "Authorization": "Bearer " + MCP_TOKEN})
        check(st == 413, "MCP Body > 1 MiB -> 413")
    # every advertised tool called at least once (safe args; reboot/unit_action nur in ci)
    def call_tool(name, args):
        st, b = mcp(mc, MCP_TOKEN, "tools/call", {"name": name, "arguments": args})
        return st, b
    safe_args = {
        "sandbox_run": {"cmd": "echo mcp-suite", "wait": False},
        "sandbox_batch": {"cmds": [{"cmd": "echo mb1"}, {"cmd": "echo mb2"}], "wait": True, "timeout_s": 60},
        "sandbox_jobs": {"limit": 5},
        "sandbox_wait": None,  # needs a real id - below
        "sandbox_output": None,
        "sandbox_cancel": None,
        "sandbox_usage": {},
        "sandbox_upload": {"data_base64": base64.b64encode(b"mcp-suite-file").decode(), "name": "suite.txt"},
        "sandbox_download": None,
        "sandbox_processes": {"filter": ""},
        "sandbox_sysinfo": {},
        "sandbox_status": {},
        "sandbox_metrics": {"limit": 5},
        "sandbox_units": {},
        "sandbox_unit_status": {"unit": "agent-sandbox-agent.service"},
        "sandbox_kill": {"pid": 999999},  # ungueltig -> isError, harmlos
        "sandbox_job": None,
    }
    # run first to get an id for job/wait/output/cancel/download
    st, b = call_tool("sandbox_run", {"cmd": "echo mcp-run; sleep 20", "wait": False, "daemon": True})
    res = b["result"]["structuredContent"]
    check(b["result"]["isError"] is False and res.get("daemon") is True, "MCP sandbox_run daemon=true -> daemon Job")
    rid = res["id"]
    st, b = call_tool("sandbox_job", {"id": rid})
    check(b["result"]["isError"] is False, "MCP sandbox_job eigener Job -> ok")
    if "sandbox_output" in tools:
        st, b = call_tool("sandbox_output", {"id": rid, "offset": 0})
        check(b["result"]["isError"] is False and "total_bytes" in b["result"]["structuredContent"], "MCP sandbox_output -> Chunk-Felder")
    else:
        skip("sandbox_output (live relay listet es noch nicht - alte Version)")
    if "sandbox_wait" in tools:
        st, b = call_tool("sandbox_wait", {"id": rid, "timeout_s": 1})
        check(b["result"]["isError"] is False, "MCP sandbox_wait -> Zwischenstand")
    st, b = call_tool("sandbox_cancel", {"id": rid})
    check(b["result"]["isError"] is False and b["result"]["structuredContent"]["status"] == "cancelled", "MCP sandbox_cancel -> cancelled")
    st, b = call_tool("sandbox_upload", safe_args["sandbox_upload"])
    ufid = b["result"]["structuredContent"]["id"]
    check(b["result"]["isError"] is False, "MCP sandbox_upload -> id")
    st, b = call_tool("sandbox_download", {"id": ufid})
    check(b["result"]["isError"] is False and base64.b64decode(b["result"]["structuredContent"]["data_base64"]) == b"mcp-suite-file",
          "MCP sandbox_download roundtrip")
    for name in ("sandbox_processes", "sandbox_sysinfo", "sandbox_status", "sandbox_metrics", "sandbox_units", "sandbox_unit_status", "sandbox_usage", "sandbox_jobs", "sandbox_batch"):
        if name in tools:
            st, b = call_tool(name, safe_args.get(name) or {})
            check(st == 200 and "error" not in b, "MCP tool %s aufrufbar" % name)
    st, b = call_tool("sandbox_kill", {"pid": 999999})
    check(b["result"]["isError"] is True, "MCP sandbox_kill ungueltige PID -> isError (kein Protokollfehler)")
    if MODE == "ci" and "sandbox_unit_action" in tools:
        st, b = call_tool("sandbox_unit_action", {"unit": "gibts-nicht.service", "action": "start"})
        check(st == 200, "MCP sandbox_unit_action (Container: isError ok) -> HTTP 200")
    if MODE == "real":
        skip("sandbox_reboot/sandbox_unit_action werden gegen das reale Relay nicht ausgefuehrt")
    # unknown job -> isError
    st, b = call_tool("sandbox_job", {"id": "unbekannt-1"})
    check(b["result"]["isError"] is True, "MCP sandbox_job unbekannt -> isError")


def sec_fuzz(sc, mc):
    # 65th round: robustness - no input may crash the relay; every malformed request
    # must get a clean 4xx (never 5xx), and the relay must stay alive afterwards
    J = {"Content-Type": "application/json"}
    probes = [
        ("POST", "/jobs", dict(raw_body=b"{kaputt", headers=J)),
        ("POST", "/jobs", dict(raw_body=b"[1,2]", headers=J)),
        ("POST", "/jobs", dict(raw_body=b"null", headers=J)),
        ("POST", "/jobs", dict(raw_body=b"42", headers=J)),
        ("POST", "/jobs", dict(body={"cmd": 123}, headers=J)),
        ("POST", "/jobs", dict(body={"cmd": ["echo"]}, headers=J)),
        ("POST", "/jobs", dict(body={"cmd": "x", "timeout_s": "abc"}, headers=J)),
        ("POST", "/jobs", dict(body={"cmd": "x", "env": ["a"]}, headers=J)),
        ("POST", "/jobs", dict(body={"cmd": "x", "env": {"A": None}}, headers=J)),
        ("POST", "/jobs", dict(body={"cmd": "x" * 200000}, headers=J)),
        ("POST", "/jobs", dict(body={"cmd": "x", "delay_s": 10**12}, headers=J)),
        ("POST", "/jobs/batch", dict(body={"cmds": "echo x"}, headers=J)),
        ("POST", "/jobs/batch", dict(body={"cmds": []}, headers=J)),
        ("POST", "/jobs/batch", dict(body={"cmds": [None]}, headers=J)),
        ("POST", "/jobs/batch", dict(body={"cmds": [{"cmd": "x"}] * 1000}, headers=J)),
        ("GET", "/jobs/%00", {}),
        ("GET", "/jobs/" + "a" * 5000, {}),
        ("GET", "/jobs/../admin", {}),
        ("GET", "/files/..%2F..%2Fetc%2Fpasswd", {}),
        ("GET", "/files/%FF%FE", {}),
        ("GET", "/admin/lang/..%2F..%2Frelay%2Fconfig.py.json", {}),
        ("GET", "/jobs/abc/wait?timeout=abc", {}),
        ("GET", "/jobs/abc/wait?timeout=-99999", {}),
        ("GET", "/jobs/abc/output?offset=-5", {}),
        ("GET", "/jobs/abc/output?offset=abc", {}),
        ("POST", "/worker/processes/1.5/kill", dict(body={}, headers=J)),
        ("POST", "/worker/units/..%2F..%2Fetc/start", {}),
        ("PUT", "/jobs", dict(body={"cmd": "x"}, headers=J)),
        ("DELETE", "/usage", {}),
        ("POST", "/files", dict(raw_body=b"", headers={"Content-Type": "application/octet-stream"})),
    ]
    if MODE == "ci":
        probes.append(("POST", "/files", dict(raw_body=b"x" * (9 * 1024 * 1024), headers={"Content-Type": "application/octet-stream"})))
    if mc is not None:
        MH = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream"}
        probes += [
            ("POST", "/mcp", dict(raw_body=b"{kaputt", headers=MH)),
            ("POST", "/mcp", dict(raw_body=b"[1,2]", headers=MH)),
            ("POST", "/mcp", dict(raw_body=b'"x"', headers=MH)),
            ("POST", "/mcp", dict(raw_body=b'{"jsonrpc":"2.0","id":1}', headers=MH)),
            ("POST", "/mcp", dict(raw_body=b'{"jsonrpc":"1.0","id":1,"method":"ping"}', headers=MH)),
            ("POST", "/mcp", dict(raw_body=b'{"jsonrpc":"2.0","id":1,"method":"tools/list","params":"x"}', headers=MH)),
            ("POST", "/mcp", dict(raw_body=b'{"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"arguments":{}}}', headers=MH)),
            ("POST", "/mcp", dict(raw_body=b'{"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":"sandbox_run","arguments":"x"}}', headers=MH)),
            ("POST", "/mcp", dict(raw_body=json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "sandbox_batch", "arguments": {"cmds": [{"cmd": "x"}] * 500}}}).encode(), headers=MH)),
            ("GET", "/mcp", {}),
            ("DELETE", "/mcp", {}),
        ]
    bad = []
    for method, path, kw in probes:
        st, _, _ = sc.req(method, path, **kw)
        if st >= 500:
            bad.append("%s %s -> %s" % (method, path[:40], st))
    check(not bad, "Fuzz: keine 5xx bei %d Probes (%s)" % (len(probes), "; ".join(bad[:3])))
    st, _, p = fresh_req("GET", "/healthz")
    check(st == 200 and jbody(p) == {"ok": True}, "Fuzz: Relay nach %d Probes weiterhin gesund (healthz 200)" % len(probes))


def sec_performance():
    # relay_agent_client.py einbinden (Repo-Root) - Performance steht hier im Vordergrund
    sys.path.insert(0, BASE)
    os.environ["RELAY_BASE_URL"] = BASE_URL
    os.environ["RELAY_SUBMIT_TOKEN"] = SUBMIT_TOKEN
    import relay_agent_client as rac
    check(rac.health() is True, "relay_agent_client.health() -> True")
    u = rac.usage()
    check(isinstance(u, dict) and "endpunkte" in u, "relay_agent_client.usage() -> API-Doku")
    # keep-alive vs fresh connection: N sequenzielle GET /usage, Median vergleichen
    N = 15
    warm = []
    for _ in range(N):
        t0 = time.perf_counter()
        rac.call("GET", "/usage")
        warm.append((time.perf_counter() - t0) * 1000)
    cold = []
    for _ in range(N):
        t0 = time.perf_counter()
        fresh_req("GET", "/usage", token=SUBMIT_TOKEN)
        cold.append((time.perf_counter() - t0) * 1000)
    wm, cm = statistics.median(warm), statistics.median(cold)
    print("PERF: keep-alive p50 %.1f ms vs fresh-connection p50 %.1f ms (%.2fx) over %d calls" % (wm, cm, (cm / wm) if wm else 0, N))
    check(wm <= cm * 1.25 + 5, "keep-alive (relay_agent_client) nicht langsamer als fresh connection (p50 %.1f vs %.1f ms)" % (wm, cm))
    # end-to-end job via client (laeuft auf dem Worker - harmlos)
    t0 = time.perf_counter()
    j = rac.run("echo client-perf-ok")
    dt = time.perf_counter() - t0
    check(j["status"] == "done" and "client-perf-ok" in (j.get("output") or ""), "relay_agent_client.run() -> done mit Output (%.1f s)" % dt)
    st = rac.status(j["id"])
    check(st["id"] == j["id"] and st["status"] == "done", "relay_agent_client.status() konsistent")
    bj = rac.batch([{"cmd": "echo pb1"}, {"cmd": "echo pb2"}, {"cmd": "echo pb3"}])
    check(len(bj.get("jobs", [])) == 3, "relay_agent_client.batch() -> 3 Jobs")
    # daemon via client spec
    dj = rac.submit("echo client-daemon; sleep 15", daemon=True)
    check(dj.get("id"), "relay_agent_client.submit(daemon=True) -> id")
    rac.cancel(dj["id"])
    check(rac.status(dj["id"])["status"] == "cancelled", "relay_agent_client.cancel(daemon) -> cancelled")


def main():
    global FAIL
    if not SUBMIT_TOKEN:
        print("RELAY_SUBMIT_TOKEN fehlt")
        return 2
    sc = Client(SUBMIT_TOKEN)
    wc = Client(WORKER_TOKEN) if WORKER_TOKEN else None
    mc = Client(MCP_TOKEN) if MCP_TOKEN else None
    print("MODE=%s BASE=%s" % (MODE, BASE_URL))
    import traceback
    for name, fn, args in [("health_auth", sec_health_auth, (sc, wc, mc)),
                           ("jobs", sec_jobs, (sc, wc)),
                           ("files", sec_files, (sc,)),
                           ("worker_control", sec_worker_control, (sc,)),
                           ("admin", sec_admin, ()),
                           ("mcp", sec_mcp, (mc,)),
                           ("fuzz", sec_fuzz, (sc, mc)),
                           ("performance", sec_performance, ())]:
        try:
            fn(*args)
        except Exception:
            FAIL += 1
            print("FAIL: section %s raised:" % name)
            traceback.print_exc()
    print("SUITE RESULT: PASS=%d FAIL=%d SKIP=%d" % (PASS, FAIL, SKIP))
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
