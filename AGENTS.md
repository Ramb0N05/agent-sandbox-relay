# AGENTS.md — agent-sandbox-relay

Operating rules for agents and humans working on this repository. Every rule is one sentence with a stable ID (`[CONV-…]`) so it can be referenced precisely. Language: English.

## Conventions

- [CONV-VERSION-1] The version of each program part is maintained in its `VERSION` file and nowhere else; never hardcode a version string in the program (relay part: `relay/relay/VERSION`, worker part: `worker/VERSION`).
- [CONV-BUMP-1] At most ONE version bump per run/turn/round, regardless of level.
- [CONV-BUMP-2] Patch: bump automatically when fixes are made and the intended behavior stays identical.
- [CONV-BUMP-3] Minor: bump only when the intended behavior changes.
- [CONV-BUMP-4] Major: bump only for breaking changes, massive restructuring, or many combined changes to the intended behavior; ALWAYS ask in chat first; NEVER bump major automatically.
- [CONV-BUMP-5] Explicit pin, jump, or downgrade on request: ALWAYS ask for a justification and document it (pin: document only until the pin is lifted, then remove every doc remnant; jumps and downgrades: document permanently).
- [CONV-LANG-1] Identifiers, comments, and commit messages are in English.
- [CONV-LANG-2] Terminal output of the programs is in English; errors are red, warnings orange/yellow.
- [CONV-COMMIT-1] Commit messages end with the git trailer `Assisted-by: Vibe` on its own line after a blank line (e.g. `git commit --trailer "Assisted-by: Vibe" -m "..."`).
- [CONV-COMMIT-2] The machine-readable disclosure of AI involvement lives in `AI_DISCLOSURE.md`.

## Repository layout

- [CONV-LAYOUT-1] There is a single branch `main`; program parts live in subdirectories `relay/` (queue service) and `worker/` (VM side).
- [CONV-LAYOUT-2] Shared files (README.md, LICENSE, AGENTS.md, AI_DISCLOSURE.md, .gitignore, tests/, .github/) live at the repo root.
- [CONV-LAYOUT-3] The relay's compose file is `relay/compose.yml` and covers only the relay.
- [CONV-LAYOUT-4] Never reference any external or private repository from this repo; `tests/` is self-contained (`harness.py`, `stubs/`, `test_relay.py`, `test_worker.py`, `test_api_live.py`, `api_live_suite.py`).

## Tests

- [CONV-TEST-1] Add tests for every new feature in the matching runner (`tests/test_relay.py` or `tests/test_worker.py`); runners exit non-zero on failure and CI gates on them.
- [CONV-TEST-3] Always run tests via the GitHub workflows and wait for their status; on failure, fix and rerun; in the local sandbox only run short tests.
- [CONV-TEST-4] In CI the pinned real deps are installed, so `tests/test_api_live.py` runs against real ASGI (no stubs); locally the stub harness is the fallback.
- [CONV-TEST-2] All workflow files are named `.github/workflows/tests-*.yml`. A docker workflow (`.github/workflows/tests-docker.yml`) builds the relay image, validates the compose file, and smoke-tests a running container (healthz, token creation, job roundtrip). A live-test workflow (`.github/workflows/tests-live.yml`) additionally runs the relay image plus the container worker image (`worker/container/`) as real containers and asserts a full REST + MCP roundtrip plus the comprehensive API suite (`tests/api_live_suite.py`, MODE=ci: security/authorization, validation caps, MCP protocol errors, admin CRUD + lockout, keep-alive performance via `relay_agent_client.py`); it is a required release gate like the other CI workflows.
- [CONV-TEST-5] Whenever the REST or MCP API changes, check `relay_agent_client.py` (repo root) against the change and adjust it if needed; the live suite exercises it (`tests/api_live_suite.py` sec_performance, performance-weighted there).

## Releases

- [CONV-RELEASE-1] On green CI (tests-relay, tests-worker, tests-docker, tests-live), `.github/workflows/release.yml` creates one tag+release per program part: `relay-v<VERSION>` / `worker-v<VERSION>` from the part's VERSION file.
- [CONV-RELEASE-2] Versions containing `-` are marked as pre-releases.
- [CONV-RELEASE-3] Each release carries one zip artifact with the files needed to install/run that part plus README.md, LICENSE and AI_DISCLOSURE.md (no tests, workflows, .gitignore, AGENTS.md).
- [CONV-RELEASE-4] An identical version overwrites its own tag/release.

## Git hygiene

- [CONV-GIT-1] No `__pycache__` or `*.pyc` in the repo (root `.gitignore`); remove any that were tracked before.
- [CONV-GIT-2] No secrets, tokens, or internal URLs in the repo.
- [CONV-GIT-3] Direct pushes to `main` are the convention; no pull requests.
