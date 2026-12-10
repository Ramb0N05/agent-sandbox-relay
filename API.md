# API reference — agent-sandbox-relay

Base URL: the relay's public HTTPS host (Traefik-terminated TLS). All endpoints except
`GET /healthz` and `/admin*` require `Authorization: Bearer <token>` (RFC 6750).
Roles: **worker** (prefix `w-`), **submitter** (prefix `s-`; type `standard` = REST,
type `mcp` = `POST /mcp` only), **admin** (HTTP Basic on `/admin`, or mTLS client cert).
A submitter is bound to exactly one worker; its jobs are only delivered to that worker.

Full machine-readable copy of this table: `GET /usage` (any bearer token) or
`GET /admin/api/usage` (admin session).

## Lifecycle / conventions

| Convention | Value |
|---|---|
| Submit response | `202 Accepted` + `Location: /jobs/<id>` + body `{id, status, status_url, cancel_url, events_url}` (LRO) |
| Idempotency | Header `Idempotency-Key` on `POST /jobs[/batch]`; replay → same id + `Idempotency-Replay: true` (in-memory, ≤24 h) |
| Job status values | `queued`, `scheduled` (has `eta_ts`, `eta_in_s`), `running` (has `start_ts`, `lease_until`), `paused`, `done`, `failed` (rc −2 on lease expiry), `cancelled` |
| Job spec (submit body) | `{cmd, timeout_s? (1–900), cwd?, env? (≤32 entries), delay_s? (0–86400) or run_at? (unix ts), daemon? (bool)}` — `daemon: true` starts a background/daemon job: the worker runs it in a separate thread and does **not** block the queue; poll output via `GET /jobs/{id}/output` or stream via SSE `GET /jobs/{id}/events` (partial events); cancel via `POST /jobs/{id}/cancel` kills the daemon process |
| Result body (worker) | `{id, rc, output? (stdout, ≤8 MiB), stderr?, partial?, version}` — `partial: true` appends and keeps the job running |
| Limits | cmd length, output cap 8 MiB, file raw cap, store caps, budget (env syntax `b/kb/mb/gb`), long-poll seconds — see `GET /usage` |

## Jobs

| Method | Path | Auth | Body / Query | Response |
|---|---|---|---|---|
| POST | `/jobs` | submitter | JobSpec JSON; header `Idempotency-Key?` | 202 + Location; body LRO links; 422 invalid spec; 409 worker gone |
| POST | `/jobs/batch` | submitter | `{cmds: [JobSpec, …]}` (≤50) | 202 + `{jobs: [LRO…]}` |
| GET | `/jobs/next` | worker | — | `{"id", "cmd", "submitter", "timeout_s", "cwd", "env"}` or 204 (long poll) |
| POST | `/jobs/{id}/result` | worker (own) | result body | `{ok}`; partial → appended; on `failed` → 409 (`late_result` audit) |
| POST | `/jobs/{id}/heartbeat` | worker (own, running) | — | `{ok, lease_until}` (extends lease) |
| GET | `/jobs/{id}` | submitter (own) | — | job incl. `queue_pos`, `start_ts`, `end_ts`, `duration_s`, `eta_in_s` |
| GET | `/jobs/{id}/wait` | submitter (own) | `?timeout=1..300` | job when done/failed/cancelled or timeout |
| GET | `/jobs/{id}/output` | submitter (own) | `?offset=` (byte offset, default 0) | `{id, status, rc, daemon, offset, total_bytes, output (chunk ≤1 MiB from offset), more}` — output polling, incl. daemon jobs (running → partial buffer, final → output) |
| GET | `/jobs/{id}/events` | submitter (own) | — | SSE `text/event-stream`: `event: partial/done` |
| POST | `/jobs/{id}/cancel` | submitter (own) / admin | — | `{ok, status: "cancelled"}`; running process killed on the worker via control frame |

## Files

| Method | Path | Auth | Body / Query | Response |
|---|---|---|---|---|
| POST | `/files` | any role | raw bytes | `{id, size, size_enc}` (413 over cap/budget) |
| GET | `/files/{id}` | any role | — | raw bytes (`application/octet-stream`) |

VM transfer: submit `FETCH <id> <path>` / `SEND <path>` as job cmd; SEND result contains `SEND id=<id>`.

## Worker control (queue-independent, control channel via `/worker/ctrl/next`)

| Method | Path | Auth | Body / Query | Response |
|---|---|---|---|---|
| GET | `/worker/ctrl/next` | worker | — | `{"control": {id, op, args, ts}}` or 204 (long poll, own connection) |
| POST | `/worker/ctrl/{cid}` | worker | `{ok, result?, error?}` | `{ok}` |
| GET | `/worker/processes` | submitter (own worker) | `?filter=` (≤128) | `{count, processes: [{pid, user, cpu_pct, mem_pct, cmd}]}` |
| POST | `/worker/processes/{pid}/kill` | submitter | `{force?: bool}` | SIGTERM; `force` → SIGKILL; agent PID protected; 422 bad pid |
| GET | `/worker/sysinfo` | submitter | — | `{hostname, kernel, cpu_model, cpu_cores, ram_total_kb, disk: [...]}` |
| GET | `/worker/status` | submitter | — | current sample: cpu/mem %, io, net, uptime, load |
| GET | `/worker/metrics` | submitter | `?limit=1..1440` | ring buffer: last 2 h, 5 s samples (cpu/mem %, io/net B/s) |
| GET | `/worker/units` | submitter | — | `{units: [{unit, load, active, sub, description}]}` |
| GET | `/worker/units/{unit}` | submitter | — | `{unit, active, rc, journal}` (last 30 lines) |
| POST | `/worker/units/{unit}/{start\|restart\|stop}` | submitter | — | action result; `agent-sandbox-agent.service` → 403 (status only) |
| POST | `/worker/reboot` | submitter | `{delay_s: 0..3600}` | 0 = now, else delayed |

## MCP

| Method | Path | Auth | Notes |
|---|---|---|---|
| POST | `/mcp` | submitter type `mcp` | MCP Streamable HTTP 2025-06-18 over JSON-RPC 2.0; `Accept: application/json, text/event-stream`; notifications → 202; `GET/DELETE /mcp` → 405 |
| methods | `initialize`, `ping`, `tools/list`, `tools/call` | | tools: `sandbox_run` (cmd, wait, timeout_s, job_timeout_s, cwd, env, daemon), `sandbox_batch` (cmds ≤50, wait, timeout_s), `sandbox_job`, `sandbox_jobs`, `sandbox_wait` (id, timeout_s), `sandbox_output` (id, offset — output polling incl. daemon jobs), `sandbox_cancel` (id), `sandbox_usage`, `sandbox_upload`, `sandbox_download`, `sandbox_processes`, `sandbox_kill`, `sandbox_sysinfo`, `sandbox_status`, `sandbox_metrics`, `sandbox_units`, `sandbox_unit_status`, `sandbox_unit_action`, `sandbox_reboot` |
| not mapped | `GET /jobs/{id}/events` (SSE) | — | no MCP-conformant equivalent: `tools/call` is strictly request/response in MCP 2025-06-18 (no streaming inside a tool result); poll progress via `sandbox_wait`/`sandbox_job` instead |

## Admin (HTTP Basic or mTLS client cert)

| Method | Path | Notes |
|---|---|---|
| GET | `/admin` | admin UI |
| GET/POST/PATCH/DELETE | `/admin/api/tokens[/<id>[/assign]]` | create (role, name?, worker_id?, type standard\|mcp), list, rename, assign, delete (409 with deps) |
| GET | `/admin/api/tokens` | workers + submitters incl. type, last_seen, poll_active, online, agent_version, version_drift |
| GET/POST | `/admin/api/jobs[/<id>[/pause\|resume\|cancel]]` | list per submitter (tabs), detail, pause/resume/cancel/delete |
| GET/POST/DELETE | `/admin/api/files[/<id>]` | per-submitter lists, create, detail (409 when delivered), delete (frees budget) |
| GET | `/admin/api/audit?limit=` | audit log |
| GET | `/admin/api/state` | budget/jobs/files/counters |
| GET/POST | `/admin/api/settings` | runtime settings (budget, caps, long-poll) |
| GET | `/admin/api/workers` | connected workers + online + version drift |
| GET | `/admin/api/metrics` | budget ring (2 h) |
| GET | `/admin/api/usage` | this table with admin session |
| GET | `/healthz` | no auth; `{ok: true}` |
