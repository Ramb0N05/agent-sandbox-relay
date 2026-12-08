# harness.py - gemeinsame Test-Infrastruktur (Stubs, Req, check, fresh, w2p)
# test_logic.py - stub logic tests of the 11th round (no installed fastapi/pydantic needed)
# run: python3 test_logic.py  ->  PASS: n FAIL: 0
import asyncio
import hashlib
import importlib.machinery
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
# Layouts: lokal (harness neben relay/ + stubs/, w2/ daneben) oder
# Kanon (harness in tests/, stubs/ in tests/, relay/ oder files+vm+cloud-init/ am Root)
BASE = os.path.dirname(HERE) if os.path.basename(HERE) == "tests" else HERE  # repo root
RP = os.path.join(BASE, "relay")    # relay part root (contains relay/ package)
WP = os.path.join(BASE, "worker")   # worker part root
STUBS = os.path.join(HERE, "stubs") if os.path.isdir(os.path.join(HERE, "stubs")) else os.path.join(BASE, "stubs")
W2DIR = None  # merged layout: worker files live under worker/ (see W2MAP)
sys.path.insert(0, STUBS)
sys.path.insert(0, BASE)
sys.path.insert(0, RP)  # relay package: relay/relay/

# worker-Dateien: lokales Layout (w2/) oder Worker-Branch-Layout (files/, vm/, cloud-init/)
W2MAP = {"vmadmin": "worker/files/vmadmin", "agent-sandbox-agent": "worker/files/agent-sandbox-agent",
         "vm-bootstrap": "worker/files/vm-bootstrap", "vm-install.sh": "worker/vm/vm-install.sh",
         "user-data.yaml": "worker/cloud-init/sandbox-worker-user-data.yaml", "VERSION": "worker/VERSION"}


def w2p(name):
    if W2DIR and os.path.isdir(W2DIR):
        p = os.path.join(W2DIR, name)
        return p if os.path.exists(p) else None
    if name.endswith(".service"):
        rel = os.path.join("worker", "files", name)
    else:
        rel = W2MAP.get(name, name)
    p = os.path.join(BASE, rel)
    return p if os.path.exists(p) else None


def w2read(name):
    p = w2p(name)
    return open(p, encoding="utf-8").read() if p else None


W2OK = w2p("vmadmin") is not None

os.environ["AGENT_SANDBOX_RELAY_TOKEN"] = "q5fd+8RuxpSlmf458kKPo9RRt3JNCcJdbo5wv1JTaTo="
os.environ["AGENT_SANDBOX_ADMIN_PASSWORD"] = "test-admin-pw"
os.environ["AGENT_SANDBOX_RELAY_POLL"] = "0"  # long poll returns immediately in tests

PASS = 0
FAIL = 0


def check(cond, name):
    global PASS, FAIL
    if cond:
        PASS += 1
    else:
        FAIL += 1
        print("FAIL:", name)


def newdir():
    d = tempfile.mkdtemp(prefix="relay-test-")
    os.environ["AGENT_SANDBOX_RELAY_DATA"] = d
    return d


def fresh():
    from relay import store
    store.reset_for_tests()
    newdir()
    store.init()
    return store


try:
    from relay import config, store  # noqa: E402
    from relay import admin as A  # noqa: E402
    from relay import auth  # noqa: E402
    from relay import jobs as J  # noqa: E402
    from relay import files as F  # noqa: E402
    from fastapi import HTTPException  # noqa: E402
    from fastapi.security import HTTPBasicCredentials  # noqa: E402
    from pydantic import ValidationError  # noqa: E402
    RELAY_OK = True
except ImportError:
    RELAY_OK = False
    HTTPBasicCredentials = None
    ValidationError = Exception


class Req:
    def __init__(self, path="/", body=b"", headers=None, host="10.0.0.1"):
        from stubs.fastapi import Request
        self.r = Request(client_host=host, headers=headers if headers is not None else {}, path=path, body=body)

    def __getattr__(self, name):
        return getattr(self.r, name)


async def call(fn, *a, **k):
    return await fn(*a, **k)


async def h401(coro, *args):
    # expect an HTTPException with a status code; return the exception
    try:
        await coro(*args)
        return None
    except HTTPException as e:
        return e


LEGACY = "Bearer " + os.environ["AGENT_SANDBOX_RELAY_TOKEN"]
CREDS = lambda pw, user="admin": HTTPBasicCredentials(user, pw)  # noqa: E731
OK_CREDS = CREDS("test-admin-pw") if RELAY_OK else None


# ---------------- T1: budget parser ----------------


async def run_t(fn):
    r = fn()
    if asyncio.iscoroutine(r):
        await r
