# agent-sandbox-relay

Job-queue service (`relay`) plus the sandbox worker VM (`worker`) it executes jobs on. The relay runs as a Docker service behind Traefik (TLS); the worker is a libvirt VM whose pull agent fetches jobs over the relay API and runs them inside the VM. A file store (gzip+base64 in the relay, raw bytes over the API) and an MCP endpoint for LLM agents are included.

AI disclosure: this project is maintained with an AI assistant (Mistral Vibe); see [AI_DISCLOSURE.md](AI_DISCLOSURE.md).

[![relay tests](https://github.com/Ramb0N05/agent-sandbox-relay/actions/workflows/tests-relay.yml/badge.svg?branch=main)](https://github.com/Ramb0N05/agent-sandbox-relay/actions/workflows/tests-relay.yml?branch=main)
[![worker tests](https://github.com/Ramb0N05/agent-sandbox-relay/actions/workflows/tests-worker.yml/badge.svg?branch=main)](https://github.com/Ramb0N05/agent-sandbox-relay/actions/workflows/tests-worker.yml?branch=main)
[![relay version](https://img.shields.io/github/v/release/Ramb0N05/agent-sandbox-relay?include_prereleases=true&filter=relay-v*&label=relay)](https://github.com/Ramb0N05/agent-sandbox-relay/releases)
[![worker version](https://img.shields.io/github/v/release/Ramb0N05/agent-sandbox-relay?include_prereleases=true&filter=worker-v*&label=worker)](https://github.com/Ramb0N05/agent-sandbox-relay/releases)

## Layout

- `relay/` — the relay service (FastAPI): `agent_sandbox_relay.py` entry point, package `relay/relay/`, `Dockerfile`. Version: `relay/relay/VERSION`.
- `worker/` — the VM side: `vm/vm-install.sh` (host-side install/update), `files/` (vm-bootstrap, agent, vmadmin UI, systemd units), `cloud-init/` (user-data loads only the bootstrap binary). Version: `worker/VERSION`.
- `tests/` — self-contained test suites (`test_relay.py`, `test_worker.py`, `harness.py`, `stubs/`); run in CI on every push.
- `docker-compose.yml` — relay stack only (build from this repo; Traefik labels are comments).
- `AGENTS.md` — conventions for agents/humans working on this repo (stable IDs).

## How it works

Relay (Docker, port 8000 internal, TLS via Traefik): roles with bearer tokens — `worker` (pulls `GET /jobs/next`, posts results, answers control frames on `GET /worker/ctrl/next`), `submitter` (two types: `standard` for the REST API, `mcp` for `POST /mcp`), `admin` (HTTP Basic / optional mTLS for `/admin`). Jobs are long-polled; results carry output (8 MiB cap), stderr separately, agent version; leases with heartbeat; partial results + SSE stream (`GET /jobs/<id>/events`); scheduled jobs (`delay_s`/`run_at`); idempotency keys; LRO submit (202 + Location); round-robin fairness per submitter; batch submit. Queue-independent worker control (control channel): process list, kill by PID (agent PID protected), sysinfo, status, metrics ring (2 h), systemd units (start/restart/stop/status+journal; the agent unit is status-only), reboot with optional delay.

Worker (libvirt VM on the host): cloud-init writes only the `vm-bootstrap` binary; the bootstrap downloads all worker files from the repo at a pinned commit SHA and installs them (packages, units, agent, vmadmin UI on port 80, ttyd on 127.0.0.1:7681 proxied by vmadmin). The agent long-polls the relay on a persistent connection (plus a second connection for control frames), executes jobs with `timeout(1)` (per-job `timeout_s` 1–900, optional cwd/env), heartbeats the lease, posts partials, and logs a history with start/end/duration/output. vmadmin UI: status with 2 h graphs (CPU/RAM/IO/net, scales, hover, averages) and relay-connection LED, history with details, services (systemd start/restart/stop), terminal, settings (single save button with restart detection), update via bootstrap.

## Install

Relay: `docker compose up -d` (see `docker-compose.yml`; build from this repo). Set `AGENT_SANDBOX_ADMIN_PASSWORD` (and optionally `AGENT_SANDBOX_ADMIN_USERNAME`, mTLS fingerprints via `AGENT_SANDBOX_ADMIN_CLIENT_CERT_SHA256`). Data dir via `AGENT_SANDBOX_RELAY_DATA` volume.

Worker VM (on the libvirt host): `sudo worker/vm/vm-install.sh --domain https://<relay-host> [--worker-token <w-token>] [--admin-password <pw>] [--recreate]` — creates the VM (NoCloud seed ISO), waits for readiness via the vmadmin API, and can update a running VM (`--update`, or in-VM via vmadmin) and reset the web UI password (`--reset-admin-password`, host-gateway only; the password is never stored readably, only its sha256 hash in the VM).

## Use

REST: `POST /jobs` (202 + Location; body `{cmd, timeout_s?, cwd?, env?, delay_s?/run_at?}`, header `Idempotency-Key`), `GET /jobs/<id>[/wait|/events]`, `POST /jobs/<id>/cancel`, `POST /jobs/batch`, files `POST/GET /files[/<id>]`, worker control `/worker/*` — full reference: `GET /usage`. MCP: `POST /mcp` with an `mcp`-type submitter token (Streamable HTTP 2025-06-18; tools `sandbox_*` incl. run/job/jobs/upload/download/processes/kill/sysinfo/status/metrics/units/unit_status/unit_action/reboot). Admin UI: `GET /admin` (tabs per submitter for jobs/files, budget graph + worker list with version drift, audit, settings, API docs).

## Tests and releases

`tests/test_relay.py` and `tests/test_worker.py` run in CI on every push (badges above). On green tests, per-part releases are created automatically: tag `relay-v<VERSION>` / `worker-v<VERSION>` (from the part's VERSION file; pre-release versions marked as pre-release) with a zip artifact each containing only the files needed to install/run that part. Same version overwrites its tag/release.

## License

0BSD — see [LICENSE](LICENSE).
