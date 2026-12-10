# relay/mcp.py - MCP endpoint (50th round): POST /mcp speaks MCP "Streamable HTTP"
# (protocol revision 2025-06-18) over JSON-RPC 2.0. Auth: Bearer token of a submitter of
# type "mcp" in the Authorization header (RFC 6750) - deliberately no OAuth.
# An MCP submitter is a second submitter type: in the admin UI choose "MCP" when creating
# a submitter; its token works only on /mcp, standard submitter tokens only on the REST API.
#
# Quellen:
# 218 MCP spec 2025-06-18 Transports (Streamable HTTP): single POST endpoint; client MUST send
#     Accept: application/json, text/event-stream; server may answer with one JSON document;
#     notifications -> 202 Accepted with empty body; GET may be answered 405 (no SSE stream);
#     Mcp-Session-Id / MCP-Protocol-Version headers (we run stateless and ignore them).
#     https://modelcontextprotocol.io/specification/2025-06-18/basic/transports
# 219 MCP spec 2025-06-18 Server Tools: tools/list -> {tools: [{name, description, inputSchema
#     (JSON Schema)}]}; tools/call {name, arguments} -> {content: [{type: "text", text}], isError};
#     unknown tool -> JSON-RPC -32602; tool failures SHOULD be isError:true inside the result,
#     not a protocol error; structuredContent SHOULD also be serialized in a text block.
#     https://modelcontextprotocol.io/specification/2025-06-18/server/tools
# 220 MCP spec 2025-06-18 Lifecycle: initialize -> {protocolVersion, capabilities, serverInfo};
#     notifications/initialized -> 202.
#     https://modelcontextprotocol.io/specification/2025-06-18/basic/lifecycle
# 221 JSON-RPC 2.0: request {jsonrpc: "2.0", method, params, id}; notification = no id;
#     error codes -32700 parse error, -32600 invalid request, -32601 method not found,
#     -32602 invalid params, -32603 internal error. https://www.jsonrpc.org/specification
# 222 RFC 6750: Authorization: Bearer <token>. https://www.rfc-editor.org/rfc/rfc6750.html
import asyncio
import base64
import binascii
import json
import time

from fastapi import APIRouter, Header, HTTPException, Request
from fastapi.responses import JSONResponse, Response

from . import auth, config, store
from . import files as files_mod
from . import jobs as jobs_mod

router = APIRouter()

try:
    with open(__file__.rsplit("/", 1)[0] + "/VERSION", encoding="utf-8") as _f:
        SERVER_VERSION = _f.read().strip()
except OSError:
    SERVER_VERSION = "0.0.0"

TOOLS = [
    {
        "name": "sandbox_run",
        "description": "Befehl auf dem zugeordneten VM-Worker ausfuehren (Pull-Agent). wait=true wartet bis "
                       "fertig oder timeout_s (max 300; Agent-Cap ist 900 s). Output wird auf %d KiB gedeckelt."
                       % (config.MCP_OUTPUT_CAP // 1024),
        "inputSchema": {
            "type": "object",
            "properties": {
                "cmd": {"type": "string", "description": "Shell-Befehl in der VM (z.B. 'uname -a'); FETCH <fid> <pfad> / SEND <pfad> fuer Datei-Transfer"},
                "wait": {"type": "boolean", "default": True, "description": "auf Fertigstellung warten"},
                "timeout_s": {"type": "integer", "minimum": 1, "maximum": 300, "default": 60, "description": "Wartezeit des MCP-Aufrufs"},
                "job_timeout_s": {"type": "integer", "minimum": 1, "maximum": 900, "description": "Job-Spec timeout_s (Agent setzt timeout, Server validiert 1-900)"},
                "cwd": {"type": "string", "maxLength": 256},
                "env": {"type": "object", "additionalProperties": {"type": "string"}, "description": "max 32 Eintraege"},
                "daemon": {"type": "boolean", "default": False, "description": "Hintergrund-/Daemon-Job: Worker blockiert die Queue nicht; wait wartet dann max timeout_s, Fortschritt danach per sandbox_output pollen (63. Runde)"},
            },
            "required": ["cmd"],
        },
    },
    {
        "name": "sandbox_output",
        "description": "Output eines eigenen Jobs ab Byte-Offset pollen (REST GET /jobs/<id>/output) - auch fuer Daemon-Jobs (laufend: Partial-Puffer, fertig: voller Output). SSE-Stream GET /jobs/<id>/events hat keine MCP-Entsprechung (tools/call ist Request/Response) - dies ist die Poll-Alternative.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "id": {"type": "string"},
                "offset": {"type": "integer", "minimum": 0, "default": 0, "description": "Byte-Offset im Output"},
            },
            "required": ["id"],
        },
    },
    {
        "name": "sandbox_job",
        "description": "Status/Ergebnis eines eigenen Jobs abfragen (id von sandbox_run).",
        "inputSchema": {
            "type": "object",
            "properties": {"id": {"type": "string"}},
            "required": ["id"],
        },
    },
    {
        "name": "sandbox_jobs",
        "description": "eigene Jobs, neueste zuerst (ohne Output).",
        "inputSchema": {
            "type": "object",
            "properties": {"limit": {"type": "integer", "minimum": 1, "maximum": 100, "default": 20}},
        },
    },
    {
        "name": "sandbox_batch",
        "description": "mehrere Jobs auf einmal einreichen (REST POST /jobs/batch; max 50). wait=true wartet, bis alle fertig sind oder timeout_s ablaeuft. Jedem Eintrag entspricht eine JobSpec {cmd, timeout_s?, cwd?, env?, delay_s?, run_at?}.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "cmds": {"type": "array", "minItems": 1, "maxItems": 50, "items": {"type": "object"}},
                "wait": {"type": "boolean", "default": True},
                "timeout_s": {"type": "integer", "minimum": 1, "maximum": 300, "default": 60},
            },
            "required": ["cmds"],
        },
    },
    {
        "name": "sandbox_wait",
        "description": "auf die Fertigstellung eines eigenen Jobs warten (REST GET /jobs/<id>/wait): liefert den Job bei done/failed/cancelled, sonst nach timeout_s den Zwischenstand.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "id": {"type": "string"},
                "timeout_s": {"type": "integer", "minimum": 1, "maximum": 300, "default": 60},
            },
            "required": ["id"],
        },
    },
    {
        "name": "sandbox_cancel",
        "description": "eigenen Job abbrechen (REST POST /jobs/<id>/cancel): Status sofort 'cancelled', laufender Prozess wird auf dem Worker per Control-Frame beendet.",
        "inputSchema": {
            "type": "object",
            "properties": {"id": {"type": "string"}},
            "required": ["id"],
        },
    },
    {
        "name": "sandbox_usage",
        "description": "API-Dokumentation des Relays (REST GET /usage): Rollen, Grenzen, Endpunkte, MCP-Tools. Hinweis: der SSE-Stream GET /jobs/<id>/events hat keine MCP-Entsprechung - tools/call ist in MCP 2025-06-18 strikt Request/Response (kein Streaming innerhalb eines Tool-Results); Fortschritt stattdessen per sandbox_wait/sandbox_job abfragen.",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "sandbox_upload",
        "description": "Datei in den Relay-Dateispeicher laden (base64); die id per Job 'FETCH <id> <zielpfad>' "
                       "in die VM holen. Limit: datei_bytes_roh (siehe /usage).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "data_base64": {"type": "string", "description": "Inhalt der Datei, base64-kodiert"},
                "name": {"type": "string", "maxLength": 128, "description": "optionaler Anzeigename"},
            },
            "required": ["data_base64"],
        },
    },
    {
        "name": "sandbox_processes",
        "description": "Prozessliste des zugeordneten VM-Workers (immer mit PID); optionaler Filter als Substring auf Befehl/User. Queue-unabhaengig (Control-Frame).",
        "inputSchema": {
            "type": "object",
            "properties": {"filter": {"type": "string", "maxLength": 128, "description": "optionaler Substring-Filter"}},
        },
    },
    {
        "name": "sandbox_kill",
        "description": "Prozess auf dem VM-Worker per PID beenden (SIGTERM; force=true -> SIGKILL). Die PID des agent-sandbox-agent ist ausgeschlossen. Queue-unabhaengig.",
        "inputSchema": {
            "type": "object",
            "properties": {"pid": {"type": "integer", "minimum": 2}, "force": {"type": "boolean", "default": False}},
            "required": ["pid"],
        },
    },
    {
        "name": "sandbox_sysinfo",
        "description": "Statische Systeminfos des VM-Workers: CPU-Modell/Kerne, RAM gesamt, Disk (Mount/Belegung). Queue-unabhaengig.",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "sandbox_status",
        "description": "Aktueller Systemstatus des VM-Workers: CPU-/RAM-/IO-/Netzwerk-Auslastung und Uptime. Queue-unabhaengig.",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "sandbox_metrics",
        "description": "Metrik-Ring des VM-Workers: letzte 2 h alle 5 s CPU/RAM/IO/Netzwerk-Raten [{ts, cpu_pct, mem_pct, io_read_Bps, io_write_Bps, net_rx_Bps, net_tx_Bps}]. Queue-unabhaengig.",
        "inputSchema": {"type": "object", "properties": {"limit": {"type": "integer", "minimum": 1, "maximum": 1440, "default": 1440}}},
    },
    {
        "name": "sandbox_units",
        "description": "systemd-Units des VM-Workers mit Status. Queue-unabhaengig.",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "sandbox_unit_status",
        "description": "Status + Journal-Auszug (letzte 30 Zeilen) einer Unit. Bei agent-sandbox-agent.service nur status erlaubt.",
        "inputSchema": {"type": "object", "properties": {"unit": {"type": "string", "pattern": "^[A-Za-z0-9_.@-]+\\.service$"}}, "required": ["unit"]},
    },
    {
        "name": "sandbox_unit_action",
        "description": "Unit starten/neu starten/stoppen (start|restart|stop). agent-sandbox-agent.service ist ausgeschlossen (nur status).",
        "inputSchema": {"type": "object", "properties": {"unit": {"type": "string"}, "action": {"type": "string", "enum": ["start", "restart", "stop"]}}, "required": ["unit", "action"]},
    },
    {
        "name": "sandbox_reboot",
        "description": "VM-Worker rebooten (queue-unabhaengig). delay_s: 0 = sofort, 1-3600 = verzoegert (Agent startet sleep+reboot detached).",
        "inputSchema": {"type": "object", "properties": {"delay_s": {"type": "integer", "minimum": 0, "maximum": 3600, "default": 0}}},
    },
    {
        "name": "sandbox_download",
        "description": "Datei aus dem Relay-Dateispeicher laden (base64). Groesser als %d MiB -> REST GET /files/<id>."
                       % (config.MCP_DOWNLOAD_CAP // (1024 * 1024)),
        "inputSchema": {
            "type": "object",
            "properties": {"id": {"type": "string"}},
            "required": ["id"],
        },
    },
]

_TOOL_NAMES = {t["name"] for t in TOOLS}


class _RpcError(Exception):
    def __init__(self, code, message, data=None):
        super().__init__(message)
        self.code, self.message, self.data = code, message, data


class _ToolError(Exception):
    """tool-level failure -> isError:true inside the result (Quelle 219), not a protocol error"""


def _rpc_error(rid, code, message, data=None):
    err = {"code": code, "message": message}
    if data is not None:
        err["data"] = data
    return {"jsonrpc": "2.0", "error": err, "id": rid}


def _cap_output(out):
    # MCP-Output-Deckel (config.MCP_OUTPUT_CAP) mit Marker - 8 MiB serverseitig waeren Gift fürs Kontextfenster
    if isinstance(out, str) and len(out) > config.MCP_OUTPUT_CAP:
        return out[:config.MCP_OUTPUT_CAP] + "\n[agent-sandbox-relay: MCP-Output gedeckelt auf %d Bytes - Rest per sandbox_job/REST]" % config.MCP_OUTPUT_CAP
    return out


def _job_view(j, with_output=True):
    v = {"id": j["id"], "cmd": j["cmd"], "status": j["status"], "rc": j.get("rc"),
         "worker": j.get("worker"), "submitter": j.get("submitter"), "ts": j.get("ts"),
         "daemon": bool(j.get("daemon"))}  # 63rd round
    if with_output:
        v["output"] = _cap_output(j.get("output"))
    return v


async def _wait_done(jid, timeout_s):
    deadline = time.monotonic() + timeout_s
    ev = store.job_done.setdefault(jid, asyncio.Event())
    while True:
        ev.clear()  # clear first, then check: no lost wakeup
        j = store.jobs.get(jid)
        if j is not None and j["status"] == "done":
            return
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return
        try:
            await asyncio.wait_for(ev.wait(), timeout=remaining)
        except asyncio.TimeoutError:
            return


_FINAL_STATUSES = ("done", "failed", "cancelled")


async def _wait_final(jid, timeout_s):
    # wie REST GET /jobs/<id>/wait: wartet auf done/failed/cancelled (nicht nur done)
    deadline = time.monotonic() + timeout_s
    ev = store.job_done.setdefault(jid, asyncio.Event())
    while True:
        ev.clear()
        j = store.jobs.get(jid)
        if j is not None and j["status"] in _FINAL_STATUSES:
            return
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return
        try:
            await asyncio.wait_for(ev.wait(), timeout=remaining)
        except asyncio.TimeoutError:
            return


def _spec_from_args(item):
    # MCP-Batch-Eintrag -> JobSpec (gleiche Validierung wie REST POST /jobs)
    from .jobs import JobSpec
    if not isinstance(item, dict) or not isinstance(item.get("cmd"), str):
        raise _RpcError(-32602, "Invalid params", "jeder cmds-Eintrag braucht cmd (string)")
    env = item.get("env")
    if env is not None and not isinstance(env, dict):
        raise _RpcError(-32602, "Invalid params", "env muss Objekt sein")
    try:
        return JobSpec(cmd=item["cmd"], timeout_s=item.get("timeout_s"), cwd=item.get("cwd"),
                       env=env, delay_s=item.get("delay_s"), run_at=item.get("run_at"))
    except Exception as e:
        raise _RpcError(-32602, "Invalid params", "ungueltige JobSpec: %s" % e)


def _arg(args, key, typ, required=False, default=None, lo=None, hi=None, maxlen=None):
    if key not in args or args[key] is None:
        if required:
            raise _RpcError(-32602, "Invalid params", "missing required argument: %s" % key)
        return default
    v = args[key]
    if not isinstance(v, typ) or isinstance(v, bool) and typ is not bool:
        raise _RpcError(-32602, "Invalid params", "argument %s must be %s" % (key, typ.__name__))
    if maxlen is not None and isinstance(v, str) and len(v) > maxlen:
        raise _RpcError(-32602, "Invalid params", "argument %s too long (max %d)" % (key, maxlen))
    if lo is not None and v < lo:
        raise _RpcError(-32602, "Invalid params", "argument %s < %s" % (key, lo))
    if hi is not None and v > hi:
        raise _RpcError(-32602, "Invalid params", "argument %s > %s" % (key, hi))
    return v


async def _call_tool(sub, name, args):
    if not isinstance(args, dict):
        raise _RpcError(-32602, "Invalid params", "arguments must be an object")
    if name == "sandbox_run":
        from .jobs import JobSpec
        cmd = _arg(args, "cmd", str, required=True, maxlen=config.CMD_ZEICHEN_HARD)
        wait = _arg(args, "wait", bool, default=True)
        wait_s = _arg(args, "timeout_s", int, default=60, lo=1, hi=300)  # wait-Timeout des MCP-Calls
        job_timeout = _arg(args, "job_timeout_s", int, default=None, lo=1, hi=900)  # 54.: Job-Spec timeout_s
        cwd = _arg(args, "cwd", str, default=None, maxlen=256)
        daemon = _arg(args, "daemon", bool, default=False)  # 63rd round: Daemon-Job (Queue nicht blockiert)
        env = args.get("env")
        if env is not None and not isinstance(env, dict):
            raise _RpcError(-32602, "Invalid params", "env muss Objekt sein")
        spec = JobSpec(cmd=cmd, timeout_s=job_timeout, cwd=cwd, env=env, daemon=daemon)
        try:
            jid, _replayed = jobs_mod.submit_job(sub, spec)
        except (ValueError, LookupError) as e:
            raise _ToolError(str(e))
        if wait:
            await _wait_done(jid, wait_s)
        try:
            j = jobs_mod.own_job(sub, jid)
        except (KeyError, PermissionError) as e:
            raise _ToolError("job nicht gefunden/eigen: %s" % e)
        res = _job_view(j)
        if j["status"] != "done":
            res["hinweis"] = "noch nicht fertig (timeout_s erreicht) - spaeter mit sandbox_job id=%s abfragen" % jid
        return res
    if name == "sandbox_job":
        jid = _arg(args, "id", str, required=True, maxlen=64)
        try:
            return _job_view(jobs_mod.own_job(sub, jid))
        except (KeyError, PermissionError):
            raise _ToolError("Job nicht gefunden oder nicht eigener: %s" % jid)
    if name == "sandbox_jobs":
        limit = _arg(args, "limit", int, default=20, lo=1, hi=100)
        mine = [j for j in store.jobs.values() if j.get("submitter_id") == sub["id"]]
        mine.sort(key=lambda j: j.get("ts") or 0, reverse=True)
        return {"jobs": [_job_view(j, with_output=False) for j in mine[:limit]], "count": len(mine[:limit])}
    if name == "sandbox_batch":
        # REST-Aequivalent POST /jobs/batch (54. Runde): mehrere Jobs, max 50
        cmds = args.get("cmds")
        if not isinstance(cmds, list) or not 1 <= len(cmds) <= 50:
            raise _RpcError(-32602, "Invalid params", "cmds muss Array mit 1-50 Eintraegen sein")
        wait = _arg(args, "wait", bool, default=True)
        wait_s = _arg(args, "timeout_s", int, default=60, lo=1, hi=300)
        out = []
        jids = []
        for item in cmds:
            spec = _spec_from_args(item)
            try:
                jid, replayed = jobs_mod.submit_job(sub, spec)
            except (ValueError, LookupError) as e:
                raise _ToolError(str(e))
            jids.append(jid)
            out.append({"id": jid, "status": "queued", "idempotency_replay": replayed,
                        "status_url": "/jobs/%s" % jid, "cancel_url": "/jobs/%s/cancel" % jid})
        if wait:
            for jid in jids:
                await _wait_final(jid, wait_s)
        res = {"jobs": out, "count": len(out)}
        if wait:
            res["results"] = [_job_view(jobs_mod.own_job(sub, jid)) for jid in jids]
        return res
    if name == "sandbox_output":
        # 63rd round: REST-Aequivalent GET /jobs/<id>/output - Output-Chunk ab Offset (Polling, auch Daemon-Jobs)
        jid = _arg(args, "id", str, required=True, maxlen=64)
        offset = _arg(args, "offset", int, default=0, lo=0)
        try:
            j = jobs_mod.own_job(sub, jid)
        except (KeyError, PermissionError):
            raise _ToolError("Job nicht gefunden oder nicht eigener: %s" % jid)
        src = j.get("output")
        if src is None:
            src = j.get("partial") or ""
        if not isinstance(src, str):
            src = ""
        chunk = src[offset:offset + 1024 * 1024]
        return {"id": jid, "status": j["status"], "rc": j.get("rc"), "daemon": bool(j.get("daemon")),
                "offset": offset, "total_bytes": len(src), "output": chunk,
                "more": offset + len(chunk) < len(src)}
    if name == "sandbox_wait":
        # REST-Aequivalent GET /jobs/<id>/wait
        jid = _arg(args, "id", str, required=True, maxlen=64)
        wait_s = _arg(args, "timeout_s", int, default=60, lo=1, hi=300)
        try:
            jobs_mod.own_job(sub, jid)
        except (KeyError, PermissionError):
            raise _ToolError("Job nicht gefunden oder nicht eigener: %s" % jid)
        await _wait_final(jid, wait_s)
        return _job_view(jobs_mod.own_job(sub, jid))
    if name == "sandbox_cancel":
        # REST-Aequivalent POST /jobs/<id>/cancel (52. Runde)
        jid = _arg(args, "id", str, required=True, maxlen=64)
        try:
            jobs_mod.own_job(sub, jid)
        except (KeyError, PermissionError):
            raise _ToolError("Job nicht gefunden oder nicht eigener: %s" % jid)
        try:
            jobs_mod.cancel_job(jid)
        except ValueError as e:
            raise _ToolError(str(e))
        return {"ok": True, "id": jid, "status": "cancelled"}
    if name == "sandbox_usage":
        # REST-Aequivalent GET /usage
        return jobs_mod.usage_data()
    if name == "sandbox_upload":
        data_b64 = _arg(args, "data_base64", str, required=True)
        name_a = _arg(args, "name", str, default=None, maxlen=128)
        try:
            raw = base64.b64decode(data_b64, validate=True)
        except (binascii.Error, ValueError):
            raise _RpcError(-32602, "Invalid params", "data_base64 ist kein gueltiges Base64")
        try:
            return files_mod.store_file(raw, sub, "submitter", name=name_a)
        except (ValueError, MemoryError) as e:
            raise _ToolError(str(e))
    if name in ("sandbox_processes", "sandbox_kill", "sandbox_sysinfo", "sandbox_status"):
        # 51st round: queue-unabhaengiger Worker-Zugriff ueber den Control-Kanal (control.py)
        from . import control as _control
        op = {"sandbox_processes": "ps", "sandbox_kill": "kill", "sandbox_sysinfo": "sysinfo", "sandbox_status": "status"}[name]
        if name == "sandbox_processes":
            args = {"filter": _arg(args, "filter", str, default="", maxlen=128)}
        elif name == "sandbox_kill":
            args = {"pid": _arg(args, "pid", int, required=True, lo=2), "force": _arg(args, "force", bool, default=False)}
        else:
            args = {}
        try:
            return await _control.send_control(sub, op, args)
        except HTTPException as e:
            raise _ToolError(str(e.detail))
    if name in ("sandbox_metrics", "sandbox_units", "sandbox_unit_status", "sandbox_unit_action"):
        # 52nd round: Metriken + systemd-Units ueber den Control-Kanal
        from . import control as _control
        op = {"sandbox_metrics": "metrics", "sandbox_units": "units",
              "sandbox_unit_status": "unit_status", "sandbox_unit_action": "unit_action"}[name]
        if name == "sandbox_metrics":
            args = {"limit": _arg(args, "limit", int, default=1440, lo=1, hi=1440)}
        elif name == "sandbox_unit_status":
            args = {"unit": _arg(args, "unit", str, required=True, maxlen=128)}
        elif name == "sandbox_unit_action":
            args = {"unit": _arg(args, "unit", str, required=True, maxlen=128),
                    "action": _arg(args, "action", str, required=True)}
            if args["action"] not in ("start", "restart", "stop"):
                raise _RpcError(-32602, "Invalid params", "action muss start|restart|stop sein")
            if args["unit"] == "agent-sandbox-agent.service":
                raise _ToolError("agent-sandbox-agent.service: nur status erlaubt")
        else:
            args = {}
        try:
            return await _control.send_control(sub, op, args)
        except HTTPException as e:
            raise _ToolError(str(e.detail))
    if name == "sandbox_reboot":
        # 53rd round: Worker-Reboot via Control-Kanal
        from . import control as _control
        delay_s = _arg(args, "delay_s", int, default=0, lo=0, hi=3600)
        try:
            return await _control.send_control(sub, "reboot", {"delay_s": delay_s})
        except HTTPException as e:
            raise _ToolError(str(e.detail))
    if name == "sandbox_download":
        fid = _arg(args, "id", str, required=True, maxlen=64)
        try:
            raw = files_mod.load_file(fid)
        except KeyError:
            raise _ToolError("Datei nicht gefunden: %s" % fid)
        if len(raw) > config.MCP_DOWNLOAD_CAP:
            raise _ToolError("Datei zu gross fuer MCP (%d Bytes > %d) - REST GET /files/%s mit Submitter-Token nutzen"
                            % (len(raw), config.MCP_DOWNLOAD_CAP, fid))
        store.audit("file_down", fid=fid, size=len(raw), rolle="submitter", name=sub["name"])
        return {"id": fid, "size": len(raw), "data_base64": base64.b64encode(raw).decode("ascii")}
    raise _RpcError(-32602, "Unknown tool: %s" % name)  # Quelle 219: unknown tool -> -32602


async def _dispatch(sub, method, params):
    if not isinstance(params, dict):
        params = {}
    if method == "initialize":
        pv = params.get("protocolVersion")
        if pv not in config.MCP_SUPPORTED_VERSIONS:
            pv = config.MCP_PROTOCOL_VERSION  # we answer with the newest we support (Quelle 220)
        return {
            "protocolVersion": pv,
            "capabilities": {"tools": {"listChanged": False}},
            "serverInfo": {"name": "agent-sandbox-relay", "version": SERVER_VERSION},
            "instructions": "Tools sandbox_* greifen auf den zugeordneten VM-Worker zu: sandbox_run fuehrt Befehle "
                            "aus (FETCH <fid> <pfad> / SEND <pfad> fuer Dateien), sandbox_upload/sandbox_download "
                            "laden/herunterladen Dateien im Relay-Speicher. Auth: Bearer-Token dieses MCP-Submitters.",
        }
    if method == "ping":
        return {}
    if method == "tools/list":
        return {"tools": TOOLS}
    if method == "tools/call":
        name = params.get("name")
        if not isinstance(name, str) or name not in _TOOL_NAMES:
            raise _RpcError(-32602, "Invalid params", "unknown tool: %r" % name)
        args = params.get("arguments") or {}
        try:
            res = await _call_tool(sub, name, args)
        except _ToolError as e:
            # tool failure inside the result with isError:true, not a protocol error (Quelle 219)
            res = {"error": str(e)}
            return {"content": [{"type": "text", "text": json.dumps(res, ensure_ascii=False)}],
                    "structuredContent": res, "isError": True}
        return {"content": [{"type": "text", "text": json.dumps(res, ensure_ascii=False, default=str)}],
                "structuredContent": res, "isError": False}
    raise _RpcError(-32601, "Method not found")  # Quelle 221


@router.post("/mcp")
async def mcp_post(request: Request, authorization: str | None = Header(None)):
    # Streamable HTTP endpoint (Quelle 218): single POST, answer as one JSON document
    # (client must accept application/json AND text/event-stream - we choose JSON).
    sub = auth.auth_mcp(request, authorization)  # 401 ohne/gueltigem MCP-Token
    raw = await request.body()
    if len(raw) > config.MCP_MAX_BODY:
        raise HTTPException(status_code=413)
    try:
        msg = json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return JSONResponse(status_code=400, content=_rpc_error(None, -32700, "Parse error"))  # Quelle 221
    if not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0" or not isinstance(msg.get("method"), str):
        rid = msg.get("id") if isinstance(msg, dict) else None
        return JSONResponse(status_code=400, content=_rpc_error(rid, -32600, "Invalid Request"))
    method = msg["method"]
    params = msg.get("params")
    is_notification = "id" not in msg  # JSON-RPC 2.0: ohne id keine Antwort (Quelle 221)
    store.audit("mcp", submitter=sub["name"], method=method,
                tool=params.get("name") if isinstance(params, dict) else None)
    if is_notification:
        return Response(status_code=202)  # z.B. notifications/initialized -> 202 Accepted, leer (Quellen 218/220)
    rid = msg["id"]
    try:
        result = await _dispatch(sub, method, params if isinstance(params, dict) else {})
    except _RpcError as e:
        return JSONResponse(content=_rpc_error(rid, e.code, e.message, e.data))
    except Exception as e:  # noqa: BLE001 - JSON-RPC internal error
        return JSONResponse(content=_rpc_error(rid, -32603, "Internal error", str(e)[:200]))
    return JSONResponse({"jsonrpc": "2.0", "id": rid, "result": result})


@router.get("/mcp")
@router.delete("/mcp")
async def mcp_not_allowed():
    # kein standalone SSE-Stream: 405 ist laut Spec erlaubt (Quelle 218)
    return JSONResponse(status_code=405, headers={"Allow": "POST"},
                        content={"error": "Method Not Allowed: POST /mcp only (MCP Streamable HTTP, 2025-06-18)"})
