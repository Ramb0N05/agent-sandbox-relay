"""Stdlib-only REST client for agents driving the agent-sandbox-relay API.

Reference: API.md in the repo github.com/Ramb0N05/agent-sandbox-relay.
Scope: submitter endpoints only (bearer token "s-...", type standard). Worker endpoints
(/jobs/next, /jobs/<id>/result, /jobs/<id>/heartbeat, /worker/ctrl/*) and admin endpoints
(/admin*) reject this token; POST /mcp needs a submitter token of type "mcp" instead.

Config: set env RELAY_BASE_URL / RELAY_SUBMIT_TOKEN, or edit BASE_URL / TOKEN below.
Never commit a real token or URL ([CONV-GIT-2]).

CLI: python3 relay_agent_client.py "<cmd>"  -> submits the job, waits for the final
state, prints the job dict as JSON on stdout; errors go to stderr (red on a TTY), exit 1.

Endpoint limits (cmd length, output/file caps, stores, budget) are machine-readable at
GET /usage - call usage() when in doubt.
"""

import http.client
import json
import os
import sys
import threading
import time
import urllib.parse

BASE_URL = os.environ.get("RELAY_BASE_URL", "https://<RELAY_HOST>")  # placeholder; set once
TOKEN = os.environ.get("RELAY_SUBMIT_TOKEN", "<SUBMIT_TOKEN>")  # placeholder; replace once before first use
FINAL = ("done", "failed", "cancelled")  # non-final: queued, scheduled, running, paused
WAIT_MAX_S = 300   # server clamps GET /jobs/<id>/wait?timeout to 1..300
CTRL_WAIT_S = 30   # server waits this long for the worker's control answer -> 504 after


class _Relay:
    """Keep-alive HTTP client for one relay: one http.client connection is reused for
    all requests (urllib would pay a TCP+TLS handshake per call). A second, dedicated
    connection serves streams (events()) so a long-lived SSE stream never blocks normal
    calls; both are guarded by a lock, so the helpers are safe to call from threads.
    GET is retried once after a dropped connection; POST is never auto-retried
    (use submit(..., idempotency_key=...) for safe retries)."""

    def __init__(self, base_url, token):
        p = urllib.parse.urlsplit(base_url if "://" in base_url else "https://" + base_url)
        self._scheme = p.scheme or "https"
        self._host = p.hostname
        self._port = p.port or (443 if self._scheme == "https" else 80)
        self._prefix = p.path.rstrip("/")
        self._token = token
        self._conn = None    # regular requests
        self._sconn = None   # stream (SSE) requests
        self._lock = threading.Lock()

    def _new_conn(self, timeout):
        cls = http.client.HTTPSConnection if self._scheme == "https" else http.client.HTTPConnection
        return cls(self._host, self._port, timeout=timeout)

    def _connection(self, timeout):
        # sock is None: the relay closed the keep-alive connection; getresponse() would
        # raise AttributeError (not OSError) on the dead socket, so reconnect proactively
        if self._conn is None or self._conn.sock is None:
            self._conn = self._new_conn(timeout)
        return self._conn

    def _drop(self):
        if self._conn is not None:
            try:
                self._conn.close()
            except OSError:
                pass
            self._conn = None

    def _drop_stream(self):
        if self._sconn is not None:
            try:
                self._sconn.close()
            except OSError:
                pass
            self._sconn = None

    @staticmethod
    def _norm_path(path):
        # percent-encode spaces etc. in path and query (http.client rejects control
        # chars); already-encoded sequences stay intact ('%' is safe)
        if "?" in path:
            p, q = path.split("?", 1)
            return urllib.parse.quote(p, safe="/:@-._~!$&'()*+,;=%") + "?" + urllib.parse.quote(q, safe="=&?/:@-._~!$'()*+,;")
        return urllib.parse.quote(path, safe="/:@-._~!$&'()*+,;=%")

    def _send(self, method, path, body, hdrs, timeout):
        """One request; returns the open HTTPResponse. Raises RuntimeError on transport
        errors (after dropping the connection) - GET retry happens in request()."""
        try:
            conn = self._connection(timeout)
            conn.request(method, self._norm_path(self._prefix + path), body=body, headers=hdrs)
            return conn.getresponse()
        except (OSError, http.client.HTTPException) as exc:
            self._drop()
            raise RuntimeError("relay unreachable: %s" % exc) from exc

    def request(self, method, path, payload=None, raw=None, timeout=320, headers=None):
        """Send a request, return the response body as bytes.
        Dict payload -> JSON body; bytes/str raw -> octet-stream body; neither -> no body.
        Raises RuntimeError("relay <code>: <detail>") on HTTP status >= 400."""
        body, hdrs = self._encode(payload, raw, headers)
        with self._lock:
            for attempt in (0, 1):
                try:
                    resp = self._send(method, path, body, hdrs, timeout)
                except RuntimeError:
                    if method == "GET" and attempt == 0:
                        continue  # dropped keep-alive connection: safe to retry a read
                    raise
                data = resp.read()
                if resp.status >= 400:
                    raise RuntimeError("relay %d: %s" % (resp.status, data.decode(errors="replace")[:200]))
                return data

    def stream(self, method, path, timeout=3600, headers=None):
        """Like request(), but returns the open HTTPResponse for line-by-line reading
        (SSE) on the dedicated stream connection, so normal calls keep working meanwhile.
        Caller must close the response (resp.close()) and call drop_stream() when done."""
        body, hdrs = self._encode(None, None, headers)
        with self._lock:
            if self._sconn is None or self._sconn.sock is None:
                self._sconn = self._new_conn(timeout)
            try:
                self._sconn.request(method, self._norm_path(self._prefix + path), body=body, headers=hdrs)
                resp = self._sconn.getresponse()
            except (OSError, http.client.HTTPException) as exc:
                self._drop_stream()
                raise RuntimeError("relay unreachable: %s" % exc) from exc
        if resp.status >= 400:
            data = resp.read()
            resp.close()
            self._drop_stream()
            raise RuntimeError("relay %d: %s" % (resp.status, data.decode(errors="replace")[:200]))
        return resp

    def drop_stream(self):
        """Release the dedicated stream connection (call after a stream ended)."""
        with self._lock:
            self._drop_stream()

    def _encode(self, payload, raw, headers):
        body = None
        hdrs = {"Authorization": "Bearer " + self._token, "Connection": "keep-alive"}
        if payload is not None:
            body = json.dumps(payload).encode()
            hdrs["Content-Type"] = "application/json"
        elif raw is not None:
            body = raw.encode() if isinstance(raw, str) else raw
            hdrs["Content-Type"] = "application/octet-stream"
        if headers:
            hdrs.update(headers)
        return body, hdrs


_R = _Relay(BASE_URL, TOKEN)  # default client for the module-level helpers


def call(method, path, payload=None, raw=None, timeout=320, headers=None):
    """Low-level request on the keep-alive connection; returns the response body as bytes.
    Raises RuntimeError("relay <code>: <detail>") on HTTP errors."""
    return _R.request(method, path, payload=payload, raw=raw, timeout=timeout, headers=headers)


def _json(method, path, timeout=60, **kw):
    return json.loads(call(method, path, timeout=timeout, **kw))


def health():
    """Return True if the relay is reachable (GET /healthz, no token needed)."""
    return bool(_json("GET", "/healthz", timeout=30).get("ok", True))


def usage():
    """GET /usage (any bearer token): machine-readable endpoint table, roles, limits, examples."""
    return _json("GET", "/usage", timeout=30)


def submit(cmd, **spec):
    """POST /jobs -> 202 body {id, status, status_url, cancel_url, events_url, idempotency_replay}
    (+ Location: /jobs/<id>; replay also sets header Idempotency-Replay: true).
    Spec fields (JobSpec): timeout_s (1-900, kills the process on the VM), cwd (<=256 chars),
    env (<=32 entries, key <=64 chars without '='/NUL, value <=1024 chars),
    delay_s (0-86400) or run_at (unix ts) for scheduled jobs (status "scheduled", eta_ts),
    idempotency_key (sent as header; a replay returns the same id instead of duplicating).
    Errors: 422 invalid spec, 409 assigned worker gone."""
    key = spec.pop("idempotency_key", None)
    headers = {"Idempotency-Key": key} if key else None
    return _json("POST", "/jobs", payload={"cmd": cmd, **spec}, headers=headers)


def batch(cmds):
    """POST /jobs/batch {cmds: [JobSpec, ...]} (1-50 entries) -> 202 {jobs: [LRO, ...]}."""
    return _json("POST", "/jobs/batch", payload={"cmds": cmds})


def status(job_id):
    """GET /jobs/<id> -> job dict incl. queue_pos, eta_in_s, start_ts, end_ts, duration_s,
    output, stderr, rc, partial. 404 unknown job, 403 job of another submitter."""
    return _json("GET", f"/jobs/{job_id}")


def wait(job_id, timeout_s=60):
    """GET /jobs/<id>/wait?timeout=1..300 (server clamps): long-poll until the job reaches a
    final state (done/failed/cancelled) or the timeout; returns the job dict either way."""
    return _json("GET", f"/jobs/{job_id}/wait?timeout={max(1, min(int(timeout_s), WAIT_MAX_S))}")


def events(job_id, timeout=3600):
    """GET /jobs/<id>/events as SSE stream: yields (event, data) pairs with data parsed as
    JSON. Server sends 'retry: 5000', an optional initial 'partial', then 'partial'/'done'
    events and ': keepalive' comments every ~15 s; the stream ends after 'done' or 'gone'."""
    resp = _R.stream("GET", f"/jobs/{job_id}/events", timeout=timeout)
    try:
        event, data_lines = "message", []
        for raw_line in resp:  # HTTPResponse is line-iterable; chunked encoding is decoded
            line = raw_line.decode("utf-8", "replace").rstrip("\r\n")
            if line == "":  # blank line = dispatch
                if data_lines:
                    data = "\n".join(data_lines)
                    try:
                        data = json.loads(data)
                    except ValueError:
                        pass
                    yield event, data
                event, data_lines = "message", []
            elif line.startswith(":"):
                continue  # SSE comment (keepalive)
            elif line.startswith("event:"):
                event = line[len("event:"):].strip()
            elif line.startswith("data:"):
                data_lines.append(line[len("data:"):].strip())
            # retry:/id:/unknown fields are ignored
    finally:
        resp.close()
        _R.drop_stream()


def cancel(job_id):
    """POST /jobs/<id>/cancel -> {ok, id, status: "cancelled"}; a running process on the VM
    is killed via control frame. 409 if the job is already final, 404 unknown."""
    return _json("POST", f"/jobs/{job_id}/cancel")


def upload(content):
    """POST /files with raw bytes (or str) -> file id. Response {id, size, size_enc};
    413 over the raw-file cap/budget, 422 empty body. Caps: usage()."""
    return _json("POST", "/files", raw=content)["id"]


def download(file_id):
    """GET /files/<id> -> stored raw bytes (application/octet-stream); 404 unknown id."""
    return call("GET", f"/files/{file_id}")


def run(cmd, total_wait_s=900, poll_s=60, **spec):
    """Standard entry point: submit(cmd, **spec), then poll wait() until the job reaches a
    final state; returns the job dict (status, rc, output, stderr). Raises RuntimeError if
    it is still unfinished (queued/scheduled/running/paused) after total_wait_s."""
    job_id = submit(cmd, **spec)["id"]
    poll_s = max(1, min(int(poll_s), WAIT_MAX_S))
    deadline = time.monotonic() + total_wait_s
    while True:
        remaining = max(1, int(deadline - time.monotonic()))
        job = wait(job_id, min(poll_s, remaining))
        if job["status"] in FINAL:
            return job
        if time.monotonic() >= deadline:
            raise RuntimeError(f"job {job_id} unfinished after {total_wait_s}s (status={job['status']})")


def vm_put(local_path, vm_path):
    """Push a local file into the VM: upload() + job 'FETCH <id> <vm_path>' run to final."""
    with open(local_path, "rb") as fh:
        file_id = upload(fh.read())
    return run(f"FETCH {file_id} {vm_path}")


def vm_get(vm_path, local_path=None):
    """Pull a VM file via job 'SEND <vm_path>'; the job output line is 'SEND id=<fid> size=<n>'
    (or 'SEND fehlgeschlagen rc=<n>' on error). Returns the bytes, or writes them to
    local_path and returns that path."""
    job = run(f"SEND {vm_path}")
    file_id = None
    for line in (job.get("output") or "").splitlines():
        if line.startswith("SEND id="):
            file_id = line.split("SEND id=", 1)[1].split()[0]  # drop trailing ' size=<n>'
        elif line.startswith("SEND fehlgeschlagen"):
            raise RuntimeError(f"SEND failed on the VM: {line}")
    if file_id is None:
        raise RuntimeError(f"no 'SEND id=' line in job {job['id']} output")
    data = download(file_id)
    if local_path:
        with open(local_path, "wb") as fh:
            fh.write(data)
        return local_path
    return data


def worker(path):
    """GET /worker/<path> with path in: processes(?filter=<substr on cmd/user, <=128>),
    sysinfo, status, metrics(?limit=1..1440, last 2 h), units, units/<unit>.service.
    Queue-independent control channel: the server waits up to 30 s for the worker, so use a
    generous timeout; 504 worker offline, 502 worker error, 409 worker gone.
    Returns the worker's result dict (e.g. {count, processes: [...]} for processes)."""
    return _json("GET", f"/worker/{path}", timeout=CTRL_WAIT_S + 10)


def kill(pid, force=False):
    """POST /worker/processes/<pid>/kill {"force": bool} -> {pid, signal: SIGTERM|SIGKILL}.
    SIGTERM by default, SIGKILL with force=True; pid <= 1 -> 422 client- and server-side;
    the PID of agent-sandbox-agent is refused on the VM (agent-side protection)."""
    pid = int(pid)
    if pid <= 1:
        raise ValueError("pid must be > 1")
    return _json("POST", f"/worker/processes/{pid}/kill", payload={"force": bool(force)},
                 timeout=CTRL_WAIT_S + 10)


def unit_action(unit, action):
    """POST /worker/units/<unit>/<start|restart|stop> (no request body) -> {unit, action, rc,
    detail}. <unit> must match *.service; agent-sandbox-agent.service -> 403 (status only)."""
    if action not in ("start", "restart", "stop"):
        raise ValueError("action must be start|restart|stop")
    return _json("POST", f"/worker/units/{unit}/{action}", timeout=CTRL_WAIT_S + 10)


def reboot(delay_s=0):
    """POST /worker/reboot {"delay_s": 0..3600} -> {"reboot": "now"} or {"reboot_in_s": n};
    0 = immediately, otherwise delayed. 422 outside 0..3600."""
    return _json("POST", "/worker/reboot", payload={"delay_s": int(delay_s)}, timeout=CTRL_WAIT_S + 10)


if __name__ == "__main__":
    # CLI: python3 relay_agent_client.py "<cmd>" -> final job dict as JSON on stdout
    if len(sys.argv) < 2:
        sys.exit("usage: python3 relay_agent_client.py \"<cmd>\"")
    try:
        print(json.dumps(run(" ".join(sys.argv[1:]))))
    except RuntimeError as exc:
        msg = str(exc)
        print("\033[31m%s\033[0m" % msg if sys.stderr.isatty() else msg, file=sys.stderr)
        sys.exit(1)
