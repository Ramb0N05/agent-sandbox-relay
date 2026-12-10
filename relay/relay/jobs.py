# relay/jobs.py - job endpoints (11th round: paused jobs are not picked up)
import asyncio
import time
import uuid

from fastapi import APIRouter, Header, HTTPException, Request, Response
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from . import auth, config, store

router = APIRouter()


class JobSpec(BaseModel):
    # 54th round: Job-Spec statt reiner cmd-Zeichenkette
    cmd: str = Field(max_length=config.CMD_ZEICHEN_HARD)  # absolute cap; submit checks the configurable limit
    timeout_s: int | None = Field(default=None, ge=1, le=900)  # Server validiert 1-900 (Agent setzt timeout)
    cwd: str | None = Field(default=None, max_length=256)
    env: dict[str, str] | None = None  # max 32 Eintraege, Werte max 1024 Zeichen (validiert unten)
    delay_s: int | None = Field(default=None, ge=0, le=86400)   # 55th round: verzoegerter Job (ETA = now + delay_s)
    run_at: float | None = None                                  # 55th round: absolute ETA (unix ts)
    daemon: bool = False                                         # 63rd round: Hintergrund-/Daemon-Job (Worker blockiert die Queue nicht; Output per /jobs/<id>/output + SSE pollen)


class Job(JobSpec):
    pass  # alias fuer bestehende Aufrufer


class Batch(BaseModel):
    cmds: list[JobSpec] = Field(min_length=1, max_length=config.BATCH_MAX)


def _validate_spec(spec: JobSpec):
    if spec.env is not None:
        if len(spec.env) > 32:
            raise HTTPException(status_code=422, detail="env: max 32 Eintraege")
        for k, v in spec.env.items():
            if not k or len(k) > 64 or any(c in k for c in "=\0") or not isinstance(v, str) or len(v) > 1024:
                raise HTTPException(status_code=422, detail="env: ungueltiger Key/Value (Key <=64 ohne '='/'\0', Value <=1024)")
    ts = getattr(spec, "timeout_s", None)
    if ts is not None and not (isinstance(ts, int) and 1 <= ts <= 900):
        raise HTTPException(status_code=422, detail="timeout_s muss 1-900 sein")
    if spec.cwd is not None and (len(spec.cwd) > 256 or "\0" in spec.cwd):
        raise HTTPException(status_code=422, detail="cwd ungueltig")


def lease_ttl_s(spec) -> int:
    t = spec.get("timeout_s") if isinstance(spec, dict) else getattr(spec, "timeout_s", None)
    return max(config.LEASE_MIN_S, (t or 900) + config.LEASE_SLACK_S)


def submit_job(sub, spec, idem_key=None):
    # shared by POST /jobs, POST /jobs/batch (REST) and the MCP tool sandbox_run;
    # spec: JobSpec; idem_key: optional Idempotency-Key (Replay -> gleicher jid).
    # raises ValueError (cmd zu lang) / LookupError (Worker weg); returns (jid, replayed: bool)
    if isinstance(spec, dict):  # Stub/Kompat: dict -> JobSpec
        spec = JobSpec(**spec)
    if len(spec.cmd) > config.cmd_zeichen():  # einstellbares Limit (Standard 10000)
        raise ValueError("cmd zu lang: %d Zeichen, Limit %d (einstellbar über /admin/api/settings, Feld cmd_zeichen)" % (len(spec.cmd), config.cmd_zeichen()))
    _validate_spec(spec)
    # Stub/Real-Kompat: timeout_s nur int oder None uebernehmen
    ts = getattr(spec, "timeout_s", None)
    spec.timeout_s = ts if isinstance(ts, int) and 1 <= ts <= 900 else None
    if idem_key:
        now = time.time()
        for k in [k for k, v in store.idem.items() if now - v["ts"] > config.IDEM_TTL_S]:
            store.idem.pop(k, None)  # TTL-Ablauf
        old = store.idem.get(idem_key)
        if old and old["sub_id"] == sub["id"] and old["jid"] in store.jobs:
            return old["jid"], True  # Replay: gleiche id (Quelle 229)
        if len(store.idem) >= config.job_store_eintraege():  # absolute Grenze = Store-Deckel
            k0 = min(store.idem, key=lambda k: store.idem[k]["ts"])
            store.idem.pop(k0, None)
    w = next((w for w in store.workers if w["id"] == sub["worker_id"]), None)
    if w is None:
        raise LookupError("zugeordneter Worker existiert nicht mehr")
    jid = uuid.uuid4().hex[:12]
    # 55th round: geplante/verzoegerte Jobs starten als "scheduled" mit eta_ts (Scheduler setzt um)
    eta_ts = None
    if getattr(spec, "run_at", None) is not None:
        eta_ts = float(spec.run_at)
    elif getattr(spec, "delay_s", None):
        eta_ts = time.time() + int(spec.delay_s)
    status = "scheduled" if eta_ts else "queued"
    store.jobs[jid] = {"id": jid, "cmd": spec.cmd, "status": status, "output": None, "rc": None,
                       "eta_ts": eta_ts,
                       "ts": time.time(), "worker_id": w["id"], "worker": w["name"],
                       "submitter_id": sub["id"], "submitter": sub["name"],
                       "timeout_s": spec.timeout_s, "cwd": spec.cwd, "env": spec.env,
                       "daemon": bool(getattr(spec, "daemon", False)),
                       "attempts": 0, "lease_until": None, "partial": "", "stderr": None}
    if status == "scheduled":
        store.audit("schedule", jid=jid, eta_ts=eta_ts, submitter=sub["name"])
    if idem_key:
        store.idem[idem_key] = {"jid": jid, "ts": time.time(), "sub_id": sub["id"]}
    if len(store.jobs) > config.job_store_eintraege():
        _, old = store.jobs.popitem(last=False)  # limit: oldest jobs dropped first
        if old.get("output") is not None:
            store.data_bytes -= len(old["output"])
        store.job_done.pop(old["id"], None)
        store.audit("evict", ursache="job_store_voll", entfernt=[{"kind": "job", "id": old["id"]}])
    store.evs.setdefault(w["id"], asyncio.Event()).set()
    store.audit("submit", jid=jid, submitter=sub["name"], worker=w["name"], cmd_zeichen=len(spec.cmd))
    return jid, False


def _lro_body(jid):
    # 54th round LRO-Konvention (Quelle 230): Status-Ressource inkl. Cancel-Action + Events
    return {"id": jid, "status": "queued", "status_url": "/jobs/%s" % jid,
            "cancel_url": "/jobs/%s/cancel" % jid, "events_url": "/jobs/%s/events" % jid}


@router.post("/jobs", status_code=202)
async def submit(job: Job, request: Request, authorization: str | None = Header(None),
                 idempotency_key: str | None = Header(None, alias="Idempotency-Key")):
    # 54th round: LRO - 202 Accepted + Location-Header (Quelle 230); Idempotency-Key dedupliziert
    # Netzwerk-Retries, Replay wird mit Idempotency-Replay: true gekennzeichnet (Quelle 229)
    sub = auth.auth_bearer(request, authorization, "submitter")
    key = idempotency_key.strip()[:128] if isinstance(idempotency_key, str) and idempotency_key.strip() else None
    try:
        jid, replayed = submit_job(sub, job, key)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e))
    except LookupError as e:
        raise HTTPException(status_code=409, detail=str(e))
    body = _lro_body(jid)
    body["idempotency_replay"] = replayed
    return Response(content=__import__("json").dumps(body), status_code=202, media_type="application/json",
                    headers={"Location": "/jobs/%s" % jid,
                             **({"Idempotency-Replay": "true"} if replayed else {})})


@router.post("/jobs/batch", status_code=202)
async def submit_batch(batch: Batch, request: Request, authorization: str | None = Header(None)):
    # 54th round: Batch-Submit mehrerer Jobs (max BATCH_MAX cmds)
    sub = auth.auth_bearer(request, authorization, "submitter")
    out = []
    for spec in batch.cmds:
        try:
            jid, replayed = submit_job(sub, spec)
        except ValueError as e:
            raise HTTPException(status_code=422, detail=str(e))
        except LookupError as e:
            raise HTTPException(status_code=409, detail=str(e))
        out.append(dict(_lro_body(jid), idempotency_replay=replayed))
    return Response(content=__import__("json").dumps({"jobs": out}), status_code=202,
                    media_type="application/json", headers={"Location": "/jobs"})


def _mark_file_delivery(j):
    # cmd "FETCH <fid> <zielpfad>": Datei als uebertragen markieren + Zielpfad merken
    # (damit die Admin-UI uebertragene Dateien nur mit Pfad anzeigt)
    parts = (j.get("cmd") or "").split()
    if len(parts) >= 3 and parts[0] == "FETCH":
        rec = store.files.get(parts[1])
        if rec is not None:
            rec["delivered"] = rec.get("delivered", 0) + 1
            rec["path"] = parts[2]
            store.audit("file_deliver", fid=rec["id"], path=parts[2], jid=j["id"])


def cancel_job(jid):
    # shared by POST /admin/api/jobs/<id>/cancel and POST /jobs/<id>/cancel (52nd round);
    # returns the job dict or None; raises KeyError (404) / ValueError (409)
    j = store.jobs.get(jid)
    if j is None:
        raise KeyError(jid)
    if j["status"] not in ("queued", "paused", "running"):
        raise ValueError("Job ist bereits %s" % j["status"])
    j["status"] = "cancelled"
    j["end_ts"] = time.time()
    if j.get("start_ts"):
        j["duration_s"] = j["end_ts"] - j["start_ts"]
    # Worker killt den laufenden Prozess per Control-Frame (fire-and-forget)
    cid = uuid.uuid4().hex[:12]
    store.ctrl[j["worker_id"]] = {"id": cid, "op": "killjob", "args": {"jid": jid}, "ts": time.time()}
    store.evs.setdefault(j["worker_id"], asyncio.Event()).set()
    store.ctrl_evs.setdefault(j["worker_id"], asyncio.Event()).set()  # 55th round: Control-Long-Poll wecken
    store.audit("cancel", jid=jid, worker=j.get("worker"), submitter=j.get("submitter"), cid=cid)
    return j


def _job_payload(j):
    # 55th round: Job-Antwort an den Worker um Spec-Felder erweitert (timeout_s, cwd, env)
    # 63rd round: + daemon (Daemon-Job blockiert die Worker-Queue nicht)
    return {"id": j["id"], "cmd": j["cmd"], "submitter": j.get("submitter"),
            "timeout_s": j.get("timeout_s"), "cwd": j.get("cwd"), "env": j.get("env"),
            "daemon": bool(j.get("daemon"))}


def _take_queued(worker_id):
    # 54th round: Round-Robin pro Submitter (Fairness, kein Verhungern): aktive Submitter
    # abwechselnd bedienen - Startindex rotiert (store.rr), ältester queued Job gewinnt.
    # only status=="queued": the worker skips paused jobs
    cands = [j for j in store.jobs.values() if j["status"] == "queued" and j["worker_id"] == worker_id]
    if not cands:
        return None
    subs = sorted({j["submitter_id"] for j in cands})
    if not subs:
        return None
    start = store.rr % len(subs)
    for off in range(len(subs)):
        sid = subs[(start + off) % len(subs)]
        js = sorted((j for j in cands if j["submitter_id"] == sid), key=lambda j: j["ts"])
        if js:
            store.rr = (store.rr + 1) % max(1, len(subs))
            j = js[0]
            j["status"] = "running"
            j["start_ts"] = time.time()  # 51st round: Startzeit fuer Dauer-Anzeige
            j["attempts"] = (j.get("attempts") or 0) + 1
            j["lease_until"] = time.time() + lease_ttl_s(j)  # 54th round: Lease (Heartbeat verlaengert)
            return j
    return None


def queue_position(j):
    # 54th round: Position in der Queue des Workers (1-basiert), nur bei status queued
    if j.get("status") != "queued":
        return None
    q = [x for x in store.jobs.values() if x["status"] == "queued" and x["worker_id"] == j["worker_id"]]
    q.sort(key=lambda x: x["ts"])
    for i, x in enumerate(q, 1):
        if x["id"] == j["id"]:
            return i
    return None


def promote_scheduled():
    # 55th round: faellige geplante Jobs (eta_ts erreicht) -> queued + Worker wecken
    now = time.time()
    for j in store.jobs.values():
        if j["status"] == "scheduled" and j.get("eta_ts") and j["eta_ts"] <= now:
            j["status"] = "queued"
            store.evs.setdefault(j["worker_id"], asyncio.Event()).set()
            store.audit("promote", jid=j["id"], worker=j.get("worker"))


def reap_leases():
    # 54th round: Lease-Reaper - abgelaufene laufende Jobs -> fail (Nutzerentscheidung: immer Fail)
    now = time.time()
    for j in store.jobs.values():
        if j["status"] == "running" and j.get("lease_until") and j["lease_until"] < now:
            j["status"] = "failed"
            j["rc"] = -2
            j["output"] = (j.get("partial") or "") + "\n[agent-sandbox-relay: Lease abgelaufen (Heartbeat fehlt) - Job failed]"
            j["end_ts"] = now
            if j.get("start_ts"):
                j["duration_s"] = now - j["start_ts"]
            store.job_done.setdefault(j["id"], asyncio.Event()).set()
            _sse_push(j["id"], "done", {"id": j["id"], "status": "failed", "rc": -2})
            store.audit("lease_fail", jid=j["id"], worker=j.get("worker"), attempts=j.get("attempts"))


@router.get("/jobs/next")
async def next_job(request: Request, authorization: str | None = Header(None)):
    w = auth.auth_bearer(request, authorization, "worker")
    w["last_seen"] = time.time()          # 51st round: fuer Worker-Liste (relayadmin)
    store.poll_active[w["id"]] = store.poll_active.get(w["id"], 0) + 1
    try:
        return await _next_job_inner(request, w)
    finally:
        store.poll_active[w["id"]] = max(0, store.poll_active.get(w["id"], 1) - 1)


async def _next_job_inner(request: Request, w):
    ev = store.evs.setdefault(w["id"], asyncio.Event())
    ev.clear()  # clear first, then pick: no lost wakeup
    # 55th round: Control-Frames gehen AUSSCHLIESSLICH ueber /worker/ctrl/next
    # (Fallback fuer alte Agents liegt agentseitig in poll_once)
    j = _take_queued(w["id"])
    if j:
        _mark_file_delivery(j)
        store.audit("deliver", jid=j["id"], worker=w["name"])
        return _job_payload(j)
    try:
        await asyncio.wait_for(ev.wait(), timeout=config.poll_seconds())
    except asyncio.TimeoutError:
        return Response(status_code=204)
    if await request.is_disconnected():  # verwaister Long-Poll: toter Client zieht keinen Job aus der Queue
        return Response(status_code=204)
    j = _take_queued(w["id"])
    if j:
        _mark_file_delivery(j)
        store.audit("deliver", jid=j["id"], worker=w["name"])
        return _job_payload(j)
    return Response(status_code=204)


@router.post("/jobs/{jid}/heartbeat")
async def heartbeat(jid: str, request: Request, authorization: str | None = Header(None)):
    # 54th round: Lease verlaengern (Worker-Token, nur eigener Job)
    w = auth.auth_bearer(request, authorization, "worker")
    j = store.jobs.get(jid)
    if j is None:
        raise HTTPException(status_code=404)
    if j["worker_id"] != w["id"]:
        raise HTTPException(status_code=403)
    if j["status"] == "running":
        j["lease_until"] = time.time() + lease_ttl_s(j)
    return {"ok": True, "lease_until": j.get("lease_until")}


@router.get("/jobs/{jid}/events")
async def job_events(jid: str, request: Request, authorization: str | None = Header(None)):
    # 54th round: SSE-Stream fuer Job-Events (partial/done) - text/event-stream (Quellen 226/227),
    # submitter-seitig, eigene Jobs; FastAPI StreamingResponse reicht (kein neues Paket)
    sub, j = _own_job(request, jid, authorization)

    async def gen():
        yield "retry: 5000\n\n"
        if j.get("partial"):
            yield "event: partial\ndata: " + __import__("json").dumps({"id": jid, "output": j["partial"]}) + "\n\n"
        q = store.sse_q.setdefault(jid, asyncio.Queue())
        while True:
            if await request.is_disconnected():
                return
            j2 = store.jobs.get(jid)
            if j2 is None:
                yield "event: gone\ndata: {}\n\n"
                return
            if j2["status"] in ("done", "failed", "cancelled"):
                yield "event: done\ndata: " + __import__("json").dumps({"id": jid, "status": j2["status"], "rc": j2.get("rc")}) + "\n\n"
                return
            try:
                ev = await asyncio.wait_for(q.get(), timeout=15)
            except asyncio.TimeoutError:
                yield ": keepalive\n\n"  # SSE-Kommentar gegen Proxy-Timeouts (WHATWG SSE)
                continue
            yield "event: %s\ndata: %s\n\n" % (ev["event"], __import__("json").dumps(ev["data"]))

    return StreamingResponse(gen(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@router.post("/jobs/{jid}/result")
async def post_result(jid: str, body: dict, request: Request, authorization: str | None = Header(None)):
    w = auth.auth_bearer(request, authorization, "worker")
    if jid not in store.jobs:
        raise HTTPException(status_code=404)
    if store.jobs[jid]["worker_id"] != w["id"]:
        store.audit("auth_fail", path="result", detail="falscher Worker", jid=jid, worker=w["name"])
        raise HTTPException(status_code=403)
    # 54th round: Version-Handshake - Agent-Version in jedem Result -> Drift in der Admin-UI
    if isinstance(body.get("version"), str) and body["version"]:
        w["agent_version"] = body["version"][:32]
    if body.get("partial"):
        # partial-Result: anhängen (gedeckelt), Job bleibt running, SSE-Event an Listener
        chunk = body.get("output") or ""
        j = store.jobs[jid]
        if isinstance(chunk, str) and j["status"] == "running":
            j["partial"] = (j.get("partial") or "") + chunk
            if len(j["partial"]) > config.PARTIAL_MAX:
                j["partial"] = j["partial"][-config.PARTIAL_MAX:]
            j["lease_until"] = time.time() + lease_ttl_s(j)  # partial zaehlt auch als Lebenszeichen
            _sse_push(jid, "partial", {"id": jid, "output": chunk[-65536:], "total": len(j["partial"])})
            store.audit("partial", jid=jid, bytes=len(chunk))
        return {"ok": True, "partial": True}
    out = body.get("output")
    if isinstance(out, str):
        if len(out) > config.result_output_bytes():
            out = out[:config.result_output_bytes()]  # Output-Deckel auch serverseitig (einstellbar)
        store._evict_for(len(out))
        budget = config.budget()
        if store.data_bytes + len(out) > budget:  # single result larger than the remaining budget: truncate instead of OOM
            marker = "\n[agent-sandbox-relay: Output gekürzt, Speicherbudget erreicht]"
            allowed = max(0, budget - store.data_bytes - len(marker))
            out = out[:allowed] + marker
            store.audit("trim", jid=jid, bytes_gekuerzt=len(out))
        store.data_bytes += len(out)
    j = store.jobs[jid]
    if j["status"] == "failed":
        # 55th round: late Result nach fail (Lease) darf nicht auf done ueberschreiben
        store.audit("late_result", jid=jid, rc=body.get("rc"), worker=w["name"])
        raise HTTPException(status_code=409, detail="Job ist bereits failed - late result wird nur auditiert")
    err = body.get("stderr")  # 54th round: stdout/stderr getrennt
    if isinstance(err, str):
        err = err[:config.result_output_bytes()]
        j["stderr"] = err
    if j["status"] == "cancelled":
        # 51st round: Job wurde per Cancel beendet - Status bleibt "cancelled",
        # rc/output werden nur protokolliert (kill auf dem Worker lief ueber Control-Frame)
        j["rc"] = body.get("rc")
        j["output"] = out
        j["end_ts"] = time.time()
        if j.get("start_ts"):
            j["duration_s"] = j["end_ts"] - j["start_ts"]
        store.audit("result_cancelled", jid=jid, rc=body.get("rc"))
    else:
        if j.get("partial"):
            out = (j["partial"] + ("\n" if j["partial"] and not j["partial"].endswith("\n") else "") + out) if isinstance(out, str) else out
        j.update(status="done", output=out, rc=body.get("rc"))
        j["end_ts"] = time.time()  # 51st round: Endzeit fuer Dauer-Anzeige
        if j.get("start_ts"):
            j["duration_s"] = j["end_ts"] - j["start_ts"]
        _sse_push(jid, "done", {"id": jid, "status": "done", "rc": body.get("rc")})
    store.job_done.setdefault(jid, asyncio.Event()).set()
    store.audit("result", jid=jid, worker=w["name"], rc=body.get("rc"), out_bytes=len(out) if isinstance(out, str) else 0)
    return {"ok": True}


def _sse_push(jid, ev, data):
    q = store.sse_q.get(jid)
    if q is not None:
        q.put_nowait({"event": ev, "data": data})


def _job_public(j):
    v = dict(j)
    v["queue_pos"] = queue_position(j)  # 54th round
    if j.get("eta_ts"):
        v["eta_in_s"] = max(0, round(j["eta_ts"] - time.time()))  # 55th round: Countdown
    v["daemon"] = bool(j.get("daemon"))  # 63rd round
    v["out_bytes"] = len(j.get("output") or j.get("partial") or "")  # 63rd round
    v.pop("enc", None)
    return v


@router.get("/jobs/{jid}/output")
async def job_output(jid: str, offset: int = 0, request: Request = None, authorization: str | None = Header(None)):
    # 63rd round: Output-Polling (Submitter, eigene Jobs - auch Daemon-Jobs): liefert den Output
    # ab Byte-Offset als Chunk (max 1 MiB pro Aufruf), damit Langlaeuferfortschritt pollbar ist.
    # Quelle: finaler Output, solange laufend der Partial-Puffer. Stream siehe GET /jobs/<id>/events (SSE).
    _, j = _own_job(request, jid, authorization)
    try:
        offset = max(0, min(int(offset), 1024 * 1024 * 1024))
    except (TypeError, ValueError):
        offset = 0
    src = j.get("output")
    if src is None:
        src = j.get("partial") or ""
    if not isinstance(src, str):
        src = ""
    total = len(src)
    chunk = src[offset:offset + 1024 * 1024]
    return {"id": jid, "status": j["status"], "rc": j.get("rc"), "daemon": bool(j.get("daemon")),
            "offset": offset, "total_bytes": total, "output": chunk,
            "more": offset + len(chunk) < total}


def own_job(sub, jid):
    # shared by REST and MCP (50th round): nur eigene Jobs; KeyError/PermissionError
    j = store.jobs.get(jid)
    if j is None:
        raise KeyError(jid)
    if j["submitter_id"] != sub["id"]:
        raise PermissionError(jid)
    return j


def _own_job(request, jid, authorization):
    sub = auth.auth_bearer(request, authorization, "submitter")
    try:
        return sub, own_job(sub, jid)
    except KeyError:
        raise HTTPException(status_code=404)
    except PermissionError:
        store.audit("auth_fail", path="job_zugriff", detail="fremder Job", jid=jid, submitter=sub["name"])
        raise HTTPException(status_code=403)


@router.post("/jobs/{jid}/cancel")
async def cancel_own_job(jid: str, request: Request, authorization: str | None = Header(None)):
    # 52nd round: Submitter darf eigene Jobs abbrechen (Worker-Prozess wird per
    # Control-Frame gekillt, Status sofort "cancelled" - ohne auf Abschluss zu warten)
    sub = auth.auth_bearer(request, authorization, "submitter")
    try:
        j = own_job(sub, jid)
    except KeyError:
        raise HTTPException(status_code=404)
    except PermissionError:
        store.audit("auth_fail", path="job_cancel", detail="fremder Job", jid=jid, submitter=sub["name"])
        raise HTTPException(status_code=403)
    try:
        cancel_job(jid)
    except ValueError as e:
        raise HTTPException(status_code=409, detail=str(e))
    return {"ok": True, "id": jid, "status": "cancelled"}


@router.get("/jobs/{jid}")
async def get_job(jid: str, request: Request, authorization: str | None = Header(None)):
    _, j = _own_job(request, jid, authorization)
    return _job_public(j)


@router.get("/jobs/{jid}/wait")
async def wait_job(jid: str, request: Request, timeout: int = 25, authorization: str | None = Header(None)):
    # status long poll: waits until the result arrives or the timeout expires - replaces sender polling
    _own_job(request, jid, authorization)
    timeout = max(1, min(int(timeout), 300))
    deadline = time.monotonic() + timeout
    ev = store.job_done.setdefault(jid, asyncio.Event())
    while True:
        ev.clear()  # clear first, then check state: no lost wakeup
        j = store.jobs.get(jid)
        if j is None:
            raise HTTPException(status_code=404)
        if j["status"] in ("done", "failed", "cancelled"):
            return _job_public(j)
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return j
        try:
            await asyncio.wait_for(ev.wait(), timeout=remaining)
        except asyncio.TimeoutError:
            j = store.jobs.get(jid)
            if j is None:
                raise HTTPException(status_code=404)
            return _job_public(j)


def usage_data():
    # structure for GET /usage and the admin API docs page (GET /admin/api/usage, HTTP basic session)
    return {
        "service": "agent-sandbox-relay",
        "auth": "Authorization: Bearer <token>; Rollen: Submitter (Jobs einspeisen/abfragen) und Worker (Jobs ziehen/Resultate liefern); alle Endpunkte ausser GET /healthz",
        "rollen": {
            "submit": "Submit-Token: POST /jobs, GET /jobs/<id>, GET /jobs/<id>/wait, Datei-Endpunkte",
            "worker": "Worker-Token: GET /jobs/next, POST /jobs/<id>/result, Datei-Endpunkte",
            "admin": "Verwaltung (Tokens erstellen/benennen/zuordnen/löschen, Jobs anhalten/fortsetzen/löschen, Audit): GET /admin, Login mit AGENT_SANDBOX_ADMIN_USERNAME und AGENT_SANDBOX_ADMIN_PASSWORD (HTTP Basic) und/oder optional per mTLS-Client-Cert (AGENT_SANDBOX_ADMIN_CLIENT_CERT_SHA256 = komma-getrennte SHA-256-Fingerprints der DER-Certs, vom TLS-Proxy per X-Forwarded-Tls-Client-Cert/X-Forwarded-Client-Cert weitergereicht; AGENT_SANDBOX_ADMIN_MTLS_REQUIRED=1 macht das Cert zur Pflicht und schaltet Basic ab)",
        },
        "grenzen": {"cmd_zeichen": config.cmd_zeichen(), "result_output_bytes": config.result_output_bytes(),
                    "datei_bytes_roh": config.datei_bytes_roh(), "job_store": config.job_store_eintraege(),
                    "datei_store": config.datei_store_eintraege(),
                    "speicherbudget_output_dateien": config.budget(),
                    "budget_syntax": "b, k|kb, m|mb, g|gb case-insensitiv, ohne Einheit Bytes (wie mem_limit im Compose-File)",
                    "long_poll_s": config.poll_seconds(), "wait_s_max": 300},
        "endpunkte": {
            "POST /jobs": {"body": {"cmd": "...", "timeout_s": "1-900 optional", "cwd": "optional", "env": {"K": "V", "max 32": "optional"}, "delay_s": "0-86400 optional (geplant: status scheduled + eta_ts/eta_in_s)", "run_at": "unix ts optional (absolute ETA)", "daemon": "bool optional (63. Runde: Hintergrundjob - Worker blockiert die Queue nicht; Output per GET /jobs/<id>/output pollen oder SSE streamen)"}, "header": "Idempotency-Key (optional, Replay -> gleiche id + Idempotency-Replay: true)", "antwort": "202 Accepted + Location: /jobs/<id>; Body {id, status, status_url, cancel_url, events_url} (LRO, 54. Runde)", "aufrufer": "Submit-Token"},
            "GET /jobs/<id>/output": {"query": "offset=Byte-Offset (default 0)", "antwort": "{id, status, rc, daemon, offset, total_bytes, output (Chunk ab offset, max 1 MiB), more} - Output-Polling, eigene Jobs (63. Runde; Quelle: finaler Output bzw. laufender Partial-Puffer)", "aufrufer": "Submit-Token (nur eigene Jobs)"},
            "POST /jobs/batch": {"body": {"cmds": ["...", "..."]}, "antwort": "202 + {jobs: [...]} (max 50, 54. Runde)", "aufrufer": "Submit-Token"},
            "POST /jobs/<id>/heartbeat": {"antwort": "Lease verlaengern (lease_until = now + TTL); nur laufende eigene Jobs", "aufrufer": "Worker-Token"},
            "GET /jobs/<id>/events": {"antwort": "SSE text/event-stream: event partial/done (54. Runde)", "aufrufer": "Submit-Token (nur eigene Jobs)"},
            "GET /worker/ctrl/next": {"antwort": "eigener Long-Poll NUR fuer Control-Frames (204 bei leer) - zweite Agent-Verbindung, entkoppelt von der Queue (54. Runde)", "aufrufer": "Worker-Token"},
            "GET /jobs/next": {"antwort": "{'id': '...', 'cmd': '...'} oder 204 (Long-Poll, nur Jobs des eigenen Workers; angehaltene Jobs werden nicht ausgeliefert)", "aufrufer": "Worker-Token"},
            "POST /jobs/<id>/result": {"body": {"output": "...", "rc": 0}, "aufrufer": "Worker-Token (nur eigene Jobs)"},
            "GET /jobs/<id>": {"antwort": "Status/Output", "aufrufer": "Submit-Token (nur eigene Jobs)"},
            "GET /jobs/<id>/wait": {"query": "timeout=Sekunden (Default 25, max 300)", "antwort": "Job-Zustand, wartet bis done oder Timeout (kein Pollen nötig)", "aufrufer": "Submit-Token (nur eigene Jobs)"},
            "POST /files": {"body": "Rohbytes der Datei; Server speichert gzip+base64-kodiert", "antwort": {"id": "...", "size": 0, "size_enc": 0}, "aufrufer": "beide Rollen"},
            "GET /files/<id>": {"antwort": "Rohbytes (application/octet-stream)", "aufrufer": "beide Rollen"},
            "GET /usage": {"antwort": "diese Dokumentation", "aufrufer": "beide Rollen"},
            "GET /worker/processes": {"query": "filter=optional (Substring, max 128)", "antwort": "Prozessliste des eigenen Workers, immer mit PID [{pid, user, cpu_pct, mem_pct, cmd}] - queue-unabhaengig (Control-Frame)", "aufrufer": "Submit-Token"},
            "POST /worker/processes/<pid>/kill": {"body": {"force": False}, "antwort": "SIGTERM; force=true -> SIGKILL; Agent-PID ausgeschlossen", "aufrufer": "Submit-Token"},
            "GET /worker/sysinfo": {"antwort": "CPU-Modell/Kerne, RAM, Disk - queue-unabhaengig", "aufrufer": "Submit-Token"},
            "GET /worker/status": {"antwort": "CPU/RAM/IO/Netzwerk-Auslastung + Uptime - queue-unabhaengig", "aufrufer": "Submit-Token"},
            "POST /jobs/<id>/cancel": {"antwort": "Job des eigenen Submitters abbrechen: Status sofort 'cancelled' + Prozess auf dem Worker per Control-Frame killen (52. Runde)", "aufrufer": "Submit-Token (nur eigene Jobs)"},
            "GET /worker/metrics": {"query": "limit=optional (max 1440)", "antwort": "Metrik-Ring des Workers: letzte 2 h alle 5 s [{ts, cpu_pct, mem_pct, io_read_Bps, io_write_Bps, net_rx_Bps, net_tx_Bps}] - queue-unabhaengig", "aufrufer": "Submit-Token"},
            "GET /worker/units": {"antwort": "systemd-Units des Workers [{unit, load, active, sub}] - queue-unabhaengig", "aufrufer": "Submit-Token"},
            "GET /worker/units/<unit>": {"antwort": "Status + Journal-Auszug (letzte 30 Zeilen) einer Unit; bei agent-sandbox-agent.service NUR das erlaubt", "aufrufer": "Submit-Token"},
            "POST /worker/units/<unit>/<action>": {"action": "start|restart|stop", "antwort": "Unit starten/neu starten/stoppen; agent-sandbox-agent.service nur status (403 sonst)", "aufrufer": "Submit-Token"},
            "POST /worker/reboot": {"body": {"delay_s": 0}, "antwort": "Worker rebooten (queue-unabhaengig); 0=sofort, 1-3600 s verzoegert (53. Runde)", "aufrufer": "Submit-Token"},
            "POST /worker/ctrl/<cid>": {"body": {"ok": True, "result": "<beliebiges JSON>"}, "aufrufer": "Worker-Token (Control-Ergebnis)"},
            "GET /healthz": {"antwort": {"ok": True}, "aufrufer": "Healthcheck, ohne Token"},
            "GET /admin": {"antwort": "Verwaltungsoberfläche (Login)", "aufrufer": "Verwaltung"},
        },
        "verwaltung_api": {
            "GET /admin/api/tokens": "Worker und Submitter mit Namen",
            "POST /admin/api/tokens": "Token anlegen; name optional (leer -> automatisch benannt), submitter braucht worker_id",
            "PATCH /admin/api/tokens/<id>": "Umbenennen {name: 1-64 Zeichen}",
            "POST /admin/api/tokens/<id>/assign": "Submitter an anderen Worker hängen {worker_id}",
            "DELETE /admin/api/tokens/<id>": "Token löschen (409, solange Abhängigkeiten offen)",
            "GET /admin/api/jobs": "je Submitter offene Jobs und die zuletzt erledigten (Default 64, AGENT_SANDBOX_EXECJOBSSHOWN), cmd nur gekürzt",
            "GET /admin/api/jobs/<id>": "Job-Detail mit vollem cmd (Dialog der Jobsseite), Output bis 16 KiB gekürzt",
            "POST /admin/api/jobs/<id>/pause": "wartender Job -> angehalten (Worker zieht ihn nicht)",
            "POST /admin/api/jobs/<id>/resume": "angehaltener Job -> zurück in die Queue, Worker wird geweckt",
            "DELETE /admin/api/jobs/<id>": "Job löschen (jeder Status; Budget wird bei erledigten Jobs zurückgegeben)",
            "GET /admin/api/audit": "Protokoll (neueste zuerst)",
            "GET /admin/api/state": "Budget/Jobs/Dateien/Zähler",
            "GET /admin/api/settings": "zentrale Einstellungen: Budget, Anzeige-Limit, cmd-Länge, Result-Deckel, Store-Größen, Audit-Rotation und Long-Poll änderbar; nur Datei-Deckel und Nutzername sind Stack-fest",
            "POST /admin/api/settings": "Einstellungen ändern {budget: Env-Syntax, exec_jobs_shown: 1-500, cmd_zeichen: 1-100000, result_output_bytes: Env-Syntax ab 64k bis Budget, job_store_eintraege: 1-5000, datei_store_eintraege: 1-5000, audit_rotation_bytes: 64k-64m, long_poll_s: 0-3600}; wirksam sofort und in settings.json dauerhaft",
            "GET /admin/api/usage": "diese Dokumentation mit der Admin-Session (HTTP Basic) statt Bearer-Token",
            "POST /admin/api/jobs/<id>/cancel": "Job abbrechen: Status sofort 'cancelled' + Prozess auf dem Worker per Control-Frame killen (51. Runde)",
            "GET /admin/api/workers": "verbundene Worker: last_seen, last_seen_age_s, poll_active (offener Long-Poll), online (51. Runde)",
            "GET /admin/api/metrics": "Budget-Ring-Puffer: samples [{ts, bytes}] alle 5 s, letzte 2 h (1440) + budget/bytes (51. Runde)",
        },
        "mcp": {
            "endpunkt": "POST /mcp (MCP Streamable HTTP, Protokoll-Revision 2025-06-18, JSON-RPC 2.0; GET/DELETE /mcp -> 405)",
            "auth": "Authorization: Bearer <token> eines Submitters vom Typ 'mcp' (in der Verwaltung beim Anlegen waehlbar); kein OAuth. Standard-Submitter-Token funktionieren nur auf der REST-API, MCP-Token nur auf /mcp.",
            "transport": "Client sendet Accept: application/json, text/event-stream; Antworten als einzelnes JSON-Dokument; Notifications (z.B. notifications/initialized) -> 202 ohne Body",
            "methoden": "initialize, ping, tools/list, tools/call, notifications/*",
            "tools": {
                "sandbox_run": {"args": {"cmd": "Shell-Befehl in der VM", "wait": "bool, default true", "timeout_s": "1-300, default 60", "daemon": "bool, default false (Hintergrundjob; wait wartet dann max timeout_s, Fortschritt per sandbox_output pollen)"}, "rueckgabe": "Job {id, status, rc, output (gedeckelt), worker, daemon}"},
                "sandbox_job": {"args": {"id": "Job-id"}, "rueckgabe": "Job-Detail (eigene Jobs)"},
                "sandbox_jobs": {"args": {"limit": "1-100, default 20"}, "rueckgabe": "eigene Jobs neueste zuerst (ohne Output)"},
                "sandbox_batch": {"args": {"cmds": "[JobSpec...] (max 50)", "wait": "bool, default true", "timeout_s": "1-300, default 60"}, "rueckgabe": "{jobs: [LRO...]} + bei wait: results mit Status/Output (REST POST /jobs/batch)"},
                "sandbox_wait": {"args": {"id": "Job-id", "timeout_s": "1-300, default 60"}, "rueckgabe": "Job bei done/failed/cancelled, sonst Zwischenstand nach timeout_s (REST GET /jobs/<id>/wait)"},
                "sandbox_output": {"args": {"id": "Job-id", "offset": "Byte-Offset, default 0"}, "rueckgabe": "Output-Chunk ab offset {offset, total_bytes, output, more, status, rc, daemon} (REST GET /jobs/<id>/output) - Poll-Alternative zum SSE-Stream, auch fuer Daemon-Jobs (63. Runde)"},
                "sandbox_cancel": {"args": {"id": "Job-id"}, "rueckgabe": "{ok, id, status: cancelled}; laufender Prozess wird auf dem Worker beendet (REST POST /jobs/<id>/cancel)"},
                "sandbox_usage": {"args": {}, "rueckgabe": "diese Dokumentation (REST GET /usage). SSE GET /jobs/<id>/events hat keine MCP-Entsprechung: tools/call ist in MCP 2025-06-18 strikt Request/Response - Fortschritt per sandbox_wait/sandbox_job abfragen"},
                "sandbox_upload": {"args": {"data_base64": "...", "name": "optional"}, "rueckgabe": "{id, size, size_enc}"},
                "sandbox_download": {"args": {"id": "Datei-id"}, "rueckgabe": "{id, size, data_base64} (bis 4 MiB, groesser -> REST)"},
            },
            "beispiel": "curl -X POST https://<agent-sandbox-relay-domain>/mcp -H 'Authorization: Bearer <mcp-token>' -H 'Accept: application/json, text/event-stream' -H 'Content-Type: application/json' -d '{\"jsonrpc\":\"2.0\",\"id\":1,\"method\":\"tools/call\",\"params\":{\"name\":\"sandbox_run\",\"arguments\":{\"cmd\":\"uname -a\"}}}'",
        },
        "dateitransfer": {
            "datei_in_die_vm": "1) POST /files mit Rohbytes -> id; 2) Job cmd 'FETCH <id> <zielpfad>'",
            "datei_aus_der_vm": "Job cmd 'SEND <pfad>' -> Result enthält 'SEND id=<id>'; dann GET /files/<id>",
            "fallback": "Job cmd 'base64 -w0 <datei>' (Base64-Text im Result, ohne Datei-Endpunkte)",
        },
        "beispiele": [
            "curl -X POST https://<agent-sandbox-relay-domain>/jobs -H 'Authorization: Bearer <token>' -H 'Content-Type: application/json' -d '{\"cmd\":\"uname -a\"}'",
            "curl 'https://<agent-sandbox-relay-domain>/jobs/<id>/wait?timeout=25' -H 'Authorization: Bearer <token>'",
            "curl -X POST https://<agent-sandbox-relay-domain>/files -H 'Authorization: Bearer <token>' --data-binary @datei.bin",
        ],
    }


@router.get("/usage")
async def usage(request: Request, authorization: str | None = Header(None)):
    auth.auth_any(request, authorization)
    return usage_data()
