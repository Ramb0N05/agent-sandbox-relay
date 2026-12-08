# test_api_live.py — real-ASGI smoke test (no fastapi stubs): runs only when the real
# pinned deps are importable (CI installs them: fastapi==0.162.0 uvicorn==0.54.0
# pydantic==2.14.2 httpx). Locally it skips itself when the deps are missing.
import asyncio
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
BASE = os.path.dirname(HERE) if os.path.basename(HERE) == "tests" else HERE
RP = os.path.join(BASE, "relay")
sys.path.insert(0, RP)

import tempfile as _tf
os.environ.setdefault("AGENT_SANDBOX_RELAY_DATA", _tf.mkdtemp())
os.environ.setdefault("AGENT_SANDBOX_ADMIN_PASSWORD", "ci-test-pw")
try:
    import httpx  # noqa: F401
    from fastapi.testclient import TestClient  # real fastapi, no stubs
    import agent_sandbox_relay as app_mod
    REAL = True
except ImportError:
    REAL = False

PASS = 0
FAIL = 0


def check(cond, name):
    global PASS, FAIL
    if cond:
        PASS += 1
    else:
        FAIL += 1
        print("FAIL:", name)


def main():
    if not REAL:
        print("SKIP: real fastapi/httpx not installed (lokal nur mit Stubs; CI installiert die gepinnten Deps)")
        return 0
    from relay import store
    store.reset_for_tests() if hasattr(store, "reset_for_tests") else None
    store.init()
    client = TestClient(app_mod.app)
    check(client.get("/healthz").json() == {"ok": True}, "healthz 200")
    r = client.get("/usage")
    check(r.status_code == 401, "usage ohne token -> 401")
    r = client.post("/admin/api/tokens", json={"role": "worker", "name": "ci-w"}, auth=("admin", "ci-test-pw"))
    w = r.json()["token"]
    r = client.get("/admin/api/tokens", auth=("admin", "ci-test-pw"))
    wid = r.json()["workers"][0]["id"]
    r = client.post("/admin/api/tokens", json={"role": "submitter", "name": "ci-s", "worker_id": wid}, auth=("admin", "ci-test-pw"))
    s = r.json()["token"]
    r = client.post("/jobs", json={"cmd": "echo ci-ok"}, headers={"Authorization": "Bearer " + s})
    check(r.status_code == 202 and r.headers.get("location", "").startswith("/jobs/"), "POST /jobs -> 202 + Location (real ASGI)")
    jid = r.json()["id"]
    r = client.get("/jobs/next", headers={"Authorization": "Bearer " + w})
    j = r.json()
    check(j["id"] == jid, "worker pulls the job (real ASGI)")
    r = client.post("/jobs/%s/result" % jid, json={"output": "ci-ok", "rc": 0, "version": "ci"}, headers={"Authorization": "Bearer " + w})
    check(r.status_code == 200, "result accepted")
    r = client.get("/jobs/%s/wait?timeout=5" % jid, headers={"Authorization": "Bearer " + s})
    d2 = r.json()
    check(d2["status"] == "done" and d2["output"].strip() == "ci-ok", "wait -> done with output (real ASGI)")
    print("PASS: %d FAIL: %d" % (PASS, FAIL))
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
