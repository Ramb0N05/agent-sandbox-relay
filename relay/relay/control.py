# relay/control.py - queue-unabhaengiger Steuerkanal Relay -> Worker (51st round).
# Kanal: Control-Frame ueber den Agent-Long-Poll (GET /jobs/next antwortet bei offenem
# Steuerbefehl mit {"control": {...}} statt einem Job - kein Job-Eintrag, kein Queue-Einfluss).
# Der Agent fuehrt den Befehl lokal aus und postet das Ergebnis an POST /worker/ctrl/<cid>.
# Aufrufer: Submitter (REST, eigener Worker) und MCP-Tools; Admin fuer Cancel.
# Ops: ps (filter), kill (pid, force), sysinfo, status, killjob (jid) - agentseitig gegen die
# eigene Agent-PID geschuetzt.
import asyncio
import time
import uuid

from fastapi import APIRouter, Header, HTTPException, Request

from . import auth, config, store

router = APIRouter()

CTRL_TIMEOUT_S = 30  # max wait for the worker to answer a control frame


async def send_control(sub, op, args, timeout_s=CTRL_TIMEOUT_S):
    # an den Worker des Submitters schicken und auf das Ergebnis warten
    w = next((w for w in store.workers if w["id"] == sub["worker_id"]), None)
    if w is None:
        raise HTTPException(status_code=409, detail="zugeordneter Worker existiert nicht mehr")
    cid = uuid.uuid4().hex[:12]
    store.ctrl[w["id"]] = {"id": cid, "op": op, "args": args, "ts": time.time()}
    store.ctrl_done[cid] = asyncio.Event()
    store.evs.setdefault(w["id"], asyncio.Event()).set()  # Agent wecken (Job-Long-Poll)
    store.ctrl_evs.setdefault(w["id"], asyncio.Event()).set()  # 54th round: eigener Control-Long-Poll wecken
    store.audit("ctrl_send", cid=cid, op=op, worker=w["name"], submitter=sub["name"])
    ev = store.ctrl_done[cid]
    try:
        await asyncio.wait_for(ev.wait(), timeout=timeout_s)
    except asyncio.TimeoutError:
        store.ctrl_result.pop(cid, None)
        store.ctrl_done.pop(cid, None)
        raise HTTPException(status_code=504, detail="Worker antwortet nicht innerhalb von %d s (offline?)" % timeout_s)
    res = store.ctrl_result.pop(cid, None)
    store.ctrl_done.pop(cid, None)
    if res is None:
        raise HTTPException(status_code=504, detail="kein Ergebnis vom Worker")
    if not res.get("ok"):
        raise HTTPException(status_code=502, detail=res.get("error") or "Worker-Fehler")
    return res["result"]


@router.get("/worker/ctrl/next")
async def ctrl_next(request: Request, authorization: str | None = Header(None)):
    # 54th round: EIGENER Long-Poll nur fuer Control-Frames (zweite Verbindung des Agents,
    # komplett entkoppelt von der Job-Queue): liefert store.ctrl[worker_id] oder 204 nach Timeout
    w = auth.auth_bearer(request, authorization, "worker")
    w["last_seen"] = time.time()
    ev = store.ctrl_evs.setdefault(w["id"], asyncio.Event())
    ev.clear()
    c = store.ctrl.pop(w["id"], None)
    if c is None:
        try:
            await asyncio.wait_for(ev.wait(), timeout=config.poll_seconds())
        except asyncio.TimeoutError:
            return Response(status_code=204)
        if await request.is_disconnected():
            return Response(status_code=204)
        c = store.ctrl.pop(w["id"], None)
    if c is None:
        return Response(status_code=204)
    store.audit("ctrl_deliver", cid=c["id"], op=c["op"], worker=w["name"])
    return {"control": c}


@router.post("/worker/ctrl/{cid}")
async def ctrl_result(cid: str, body: dict, request: Request, authorization: str | None = Header(None)):
    # Worker-seitiger Eingang fuer Control-Ergebnisse (Worker-Token)
    w = auth.auth_bearer(request, authorization, "worker")
    w["last_seen"] = time.time()
    ok = bool(body.get("ok"))
    store.ctrl_result[cid] = {"ok": ok, "result": body.get("result"), "error": body.get("error"), "ts": time.time()}
    ev = store.ctrl_done.get(cid)
    if ev is not None:
        ev.set()
    store.audit("ctrl_result", cid=cid, ok=ok, worker=w["name"])
    return {"ok": True}


def _sub(request, authorization):
    return auth.auth_bearer(request, authorization, "submitter")  # eigener Worker, MCP-Tokens -> 401 auf REST


@router.get("/worker/processes")
async def worker_processes(request: Request, filter: str = "", authorization: str | None = Header(None)):
    # Prozessliste des eigenen Workers, immer mit PID; optionaler Filter (Substring auf cmd/user)
    sub = _sub(request, authorization)
    if len(filter) > 128:
        raise HTTPException(status_code=422, detail="filter zu lang")
    return await send_control(sub, "ps", {"filter": filter})


@router.post("/worker/processes/{pid}/kill")
async def worker_kill(pid: int, request: Request, body: dict | None = None, authorization: str | None = Header(None)):
    # Prozess per PID beenden; SIGTERM default, force=true -> SIGKILL.
    # Die PID des agent-sandbox-agent wird agentseitig verweigert (Eigenk Schutz).
    sub = _sub(request, authorization)
    if pid <= 1:
        raise HTTPException(status_code=422, detail="ungueltige PID")
    force = bool((body or {}).get("force", False))
    return await send_control(sub, "kill", {"pid": pid, "force": force})


@router.get("/worker/sysinfo")
async def worker_sysinfo(request: Request, authorization: str | None = Header(None)):
    # statische Systeminfos des eigenen Workers: CPU-Modell/Kerne, RAM, Disk
    sub = _sub(request, authorization)
    return await send_control(sub, "sysinfo", {})


@router.get("/worker/status")
async def worker_status(request: Request, authorization: str | None = Header(None)):
    # aktueller Systemstatus des eigenen Workers: CPU/RAM/IO/Netzwerk-Auslastung + Uptime
    sub = _sub(request, authorization)
    return await send_control(sub, "status", {})


@router.get("/worker/metrics")
async def worker_metrics(request: Request, limit: int = 1440, authorization: str | None = Header(None)):
    # 52nd round: Metrik-Ring des Workers (CPU/RAM/IO/Netz, letzte 2 h alle 5 s)
    sub = _sub(request, authorization)
    limit = max(1, min(int(limit), 1440))
    res = await send_control(sub, "metrics", {"limit": limit})
    return res


import re as _re
_UNIT_RE = _re.compile(r"^[A-Za-z0-9_.@-]+\.service$")


@router.get("/worker/units")
async def worker_units(request: Request, authorization: str | None = Header(None)):
    # 52nd round: systemd-Units des Workers mit Status
    sub = _sub(request, authorization)
    return await send_control(sub, "units", {})


@router.get("/worker/units/{unit}")
async def worker_unit_status(unit: str, request: Request, authorization: str | None = Header(None)):
    # Status + Journal-Auszug einer Unit; agent-sandbox-agent.service: NUR status erlaubt
    sub = _sub(request, authorization)
    if not _UNIT_RE.match(unit):
        raise HTTPException(status_code=422, detail="unit muss *.service sein")
    return await send_control(sub, "unit_status", {"unit": unit})


@router.post("/worker/reboot")
async def worker_reboot(request: Request, body: dict | None = None, authorization: str | None = Header(None)):
    # 53rd round: eigenen Worker rebooten, queue-unabhaengig. delay_s: 0 = sofort, 1-3600 = verzoegert
    sub = _sub(request, authorization)
    delay_s = int((body or {}).get("delay_s", 0) or 0)
    if not 0 <= delay_s <= 3600:
        raise HTTPException(status_code=422, detail="delay_s muss 0-3600 sein")
    return await send_control(sub, "reboot", {"delay_s": delay_s})


@router.post("/worker/units/{unit}/{action}")
async def worker_unit_action(unit: str, action: str, request: Request, authorization: str | None = Header(None)):
    # start|restart|stop; agent-sandbox-agent.service ist ausgeschlossen (nur status)
    sub = _sub(request, authorization)
    if not _UNIT_RE.match(unit):
        raise HTTPException(status_code=422, detail="unit muss *.service sein")
    if action not in ("start", "restart", "stop"):
        raise HTTPException(status_code=422, detail="action muss start|restart|stop sein")
    if unit == "agent-sandbox-agent.service":
        raise HTTPException(status_code=403, detail="agent-sandbox-agent.service: nur status erlaubt")
    return await send_control(sub, "unit_action", {"unit": unit, "action": action})
