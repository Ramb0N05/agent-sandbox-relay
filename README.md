# agent-sandbox-relay

Job-queue service (`relay`) plus the sandbox worker VM (`worker`) it executes jobs on. The relay runs as a Docker service behind Traefik (TLS); the worker is a libvirt VM whose pull agent fetches jobs over the relay API and runs them inside the VM. A file store and an MCP endpoint for LLM agents are included.

AI disclosure: this project is maintained with an AI assistant (Mistral Vibe); see [AI_DISCLOSURE.md](AI_DISCLOSURE.md).

[![relay tests](https://github.com/Ramb0N05/agent-sandbox-relay/actions/workflows/tests-relay.yml/badge.svg?branch=main)](https://github.com/Ramb0N05/agent-sandbox-relay/actions/workflows/tests-relay.yml?branch=main)
[![worker tests](https://github.com/Ramb0N05/agent-sandbox-relay/actions/workflows/tests-worker.yml/badge.svg?branch=main)](https://github.com/Ramb0N05/agent-sandbox-relay/actions/workflows/tests-worker.yml?branch=main)
[![relay version](https://img.shields.io/github/v/release/Ramb0N05/agent-sandbox-relay?include_prereleases&filter=relay-v*&label=relay)](https://github.com/Ramb0N05/agent-sandbox-relay/releases)
[![worker version](https://img.shields.io/github/v/release/Ramb0N05/agent-sandbox-relay?include_prereleases&filter=worker-v*&label=worker)](https://github.com/Ramb0N05/agent-sandbox-relay/releases)

## Layout

- `relay/` — queue service (FastAPI): `agent_sandbox_relay.py`, package `relay/relay/`, `Dockerfile`, `compose.yml`. Version file: `relay/relay/VERSION`.
- `worker/` — VM side: `vm/vm-install.sh` (host install/update), `files/` (vm-bootstrap, agent, vmadmin, units), `cloud-init/`. Version file: `worker/VERSION`.
- `tests/` — self-contained suites (`test_relay.py`, `test_worker.py`, `test_api_live.py`, `harness.py`, `stubs/`), run in CI on every push.
- `API.md` — exact tabular API reference (also shipped in the relay release zip).
- `relay_agent_client.py` — stdlib-only Python client that exposes the submitter REST API to LLM agents (see "Agent client" below).
- `AGENTS.md` — operating conventions with stable IDs. `LICENSE` (0BSD), `AI_DISCLOSURE.md`.

## Install

### relay (Docker host with Traefik)

1. Clone or reference this repo.
2. Set a strong admin password in `relay/compose.yml` (`AGENT_SANDBOX_ADMIN_PASSWORD`).
3. Start the stack:

```bash
docker compose -f relay/compose.yml up -d --build
```

The compose build context is the repo subdirectory `relay/` (`...git#main:relay`), so the
image contains only the relay (`Dockerfile` copies `agent_sandbox_relay.py` + `relay/`).
Traefik routing labels are present as comments — enable them for your public hostname.

4. Create tokens in the admin UI at `https://<relay-host>/admin` (login: admin + password):
   one **worker** token for the VM, one **submitter** token (type `standard` for REST or
   `mcp` for MCP) for each sender.

### worker (libvirt host)

On the libvirt host, as root:

```bash
sudo worker/vm/vm-install.sh \
  --domain https://<relay-host> \
  --worker-token <w-token-from-admin-ui> \
  --admin-password <vmadmin-web-ui-password>
```

This creates the VM (NoCloud seed ISO), waits for readiness via the vmadmin API
(`http://<vm-ip>/admin/api/state`), and prints the initial values. Useful flags:
`--recreate` (drops the existing VM — data loss), `--update` (update a running VM in place
via the vmadmin API), `--reset-admin-password <pw>` (reset the web UI password without the
old one; host-gateway only — the password is never stored readably, only its sha256 hash
in the VM), `--dry-run`, `--loglevel silent|error|warn|info`.

Update a running VM later (in-VM, keeps config):

```bash
sudo worker/vm/vm-install.sh --update --domain https://<relay-host> --admin-password <pw>
```

or from inside the VM via the vmadmin UI (Settings → Update).

## Use (operating a running setup)

- **Submit a job** (submitter token): `POST /jobs` — see [API.md](API.md). MCP agents use
  `POST /mcp` with an `mcp`-type token and the `sandbox_*` tools.
- **Watch jobs**: `GET /jobs/<id>`, `GET /jobs/<id>/wait`, SSE stream `GET /jobs/<id>/events`;
  admin UI shows per-submitter tabs with start/end/duration and cancel.
- **Files**: `POST /files` / `GET /files/<id>`; in the VM use job cmds `FETCH <id> <path>` /
  `SEND <path>`.
- **Worker control** (queue-independent): `/worker/processes`, `/worker/processes/<pid>/kill`,
  `/worker/sysinfo`, `/worker/status`, `/worker/metrics`, `/worker/units…`, `/worker/reboot`.
- **Relay admin**: `https://<relay-host>/admin` — tokens, jobs, files, audit, settings,
  budget graph + worker list with version drift, API docs page.
- **VM admin**: `http://<vm-ip>/` (vmadmin, login with the admin password) — status graphs
  (2 h CPU/RAM/IO/net with scales, hover, averages) + relay connection LED, history with
  details, systemd services start/restart/stop, web terminal, settings, update.

## Agent client (`relay_agent_client.py`)

`relay_agent_client.py` at the repo root is a stdlib-only Python client for LLM agents. It covers
every submitter-reachable endpoint: jobs (`submit`/`batch`/`status`/`wait`/`events` (SSE)/`cancel`,
with `run()` as the standard "submit + wait for final state" entry point), files
(`upload`/`download`; VM transfer via `vm_put`/`vm_get` using `FETCH`/`SEND` job cmds), worker
diagnostics and control (`worker(...)`, `kill`, `unit_action`, `reboot`), plus `health()` and
`usage()`. It reuses one keep-alive HTTP connection (measured ~3.8x lower latency per call over
HTTPS vs. a fresh connection per request) and is thread-safe; SSE streams use a separate
connection. Errors raise `RuntimeError("relay <code>: <detail>")`.

Configure once via environment (preferred — nothing to edit, nothing to leak):

```bash
export RELAY_BASE_URL="https://<relay-host>"
export RELAY_SUBMIT_TOKEN="<s-token-from-admin-ui>"   # type standard, never commit it
```

or edit the `BASE_URL` / `TOKEN` placeholders at the top of the file.

CLI: `python3 relay_agent_client.py "<cmd>"` — submits the job, waits for the final state,
prints the job dict as JSON on stdout (errors on stderr, exit 1).

Short instruction template to hand to an agent together with the script:

```text
Run shell jobs on the sandbox VM with relay_agent_client.py (Python stdlib only).
Config comes from env RELAY_BASE_URL + RELAY_SUBMIT_TOKEN; never edit, log, or print them.
Use run("<cmd>") -> final job dict (status, rc, output, stderr); batch([...]) for many jobs;
status(id)/wait(id)/events(id)/cancel(id) for job control; vm_put(local, vm_path) and
vm_get(vm_path) for file transfer; worker("sysinfo"|"status"|"metrics?limit=N"|
"processes?filter=x"|"units"|"units/<u>.service") for diagnostics; kill(pid, force=True),
unit_action("<u>.service", "start|restart|stop"), reboot(delay_s) for control
(agent-sandbox-agent.service is protected). usage() lists limits; API.md is the reference.
Errors raise RuntimeError("relay <code>: <detail>").
```

## Tests and releases

CI on every push (badges above): `tests-relay.yml` / `tests-worker.yml` (unit suites +
real-ASGI smoke) and `docker-test.yml` (image build, compose validation, container smoke).
Releases are created only when **all** CI workflows are green: per-part tag
`relay-v<VERSION>` / `worker-v<VERSION>` (from each part's VERSION file; `-` ⇒ pre-release)
plus one zip artifact per part (install/run files + README.md, LICENSE, AI_DISCLOSURE.md;
relay also API.md). Same version overwrites its own tag/release.

## License

0BSD — see [LICENSE](LICENSE).
