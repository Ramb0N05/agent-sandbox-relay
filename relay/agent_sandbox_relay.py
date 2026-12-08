# agent_sandbox_relay.py - entry (11th round): app assembly and startup; logic in package relay/
# Quelle: https://github.com/Ramb0N05/agent-sandbox-relay (Branch main)
# run: uvicorn agent_sandbox_relay:app (see Dockerfile); the docker service is called agent-sandbox-relay
# modules: relay/config.py (env, budget syntax), relay/store.py (state, persistence, audit, OOM eviction),
# relay/auth.py (role tokens, admin login with lockout), relay/jobs.py (job endpoints incl. /usage),
# relay/files.py (file endpoints), relay/admin.py (management) with relay/templates/admin.html (admin UI).
# no public API docs: /docs, /redoc, /openapi.json return 404 (user decision 2026-11-03)
from fastapi import FastAPI

from relay import store
from relay.admin import router as admin_router
from relay.files import router as files_router
from relay.jobs import router as jobs_router
from relay.mcp import router as mcp_router  # 50th round: POST /mcp (MCP Streamable HTTP)
from relay.control import router as control_router  # 51st round: queue-unabhaengiger Worker-Steuerkanal

app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)


@app.get("/healthz")
async def healthz():
    return {"ok": True}


app.include_router(jobs_router)
app.include_router(files_router)
app.include_router(admin_router)
app.include_router(mcp_router)  # POST /mcp, GET/DELETE /mcp -> 405
app.include_router(control_router)  # /worker/* (Submitter) + /worker/ctrl/<cid> (Worker)

store.init()


@app.on_event("startup")
async def _metrics_sampler():
    # 51st round: Budget alle 5 s in den Ring-Puffer (1440 Samples = letzte 2 h)
    import asyncio as _aio
    async def _loop():
        while True:
            store.metrics.append({"ts": store._now(), "bytes": store.data_bytes})
            if len(store.metrics) > store.METRICS_MAX:
                del store.metrics[:len(store.metrics) - store.METRICS_MAX]
            await _aio.sleep(5)
    _aio.create_task(_loop())


@app.on_event("startup")
async def _scheduler():
    # 55th round: faellige geplante Jobs (eta_ts) alle 5 s -> queued
    import asyncio as _aio
    from relay.jobs import promote_scheduled
    async def _loop():
        while True:
            promote_scheduled()
            await _aio.sleep(5)
    _aio.create_task(_loop())


@app.on_event("startup")
async def _lease_reaper():
    # 54th round: Lease-Reaper alle 10 s - abgelaufene laufende Jobs -> failed (rc -2)
    import asyncio as _aio
    from relay.jobs import reap_leases
    async def _loop():
        while True:
            reap_leases()
            await _aio.sleep(10)
    _aio.create_task(_loop())
