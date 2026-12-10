# AGENTS.md — agent-sandbox-relay

Operating rules for agents and humans working on this repository. Every rule is one sentence with a stable ID (`[CONV-…]`) so it can be referenced precisely. Language: English.

## Conventions

- [CONV-VERSION-1] The version of each program part is maintained in its `VERSION` file and nowhere else; never hardcode a version string in the program (relay part: `relay/relay/VERSION`, worker part: `worker/VERSION`).
- [CONV-BUMP-1] At most ONE version bump per run/turn/round, regardless of level.
- [CONV-BUMP-2] Patch: bump automatically when fixes are made and the intended behavior stays identical.
- [CONV-BUMP-3] Minor: bump only when the intended behavior changes.
- [CONV-BUMP-4] Major: bump only for breaking changes, massive restructuring, or many combined changes to the intended behavior; ALWAYS ask in chat first; NEVER bump major automatically.
- [CONV-BUMP-5] Explicit pin, jump, or downgrade on request: ALWAYS ask for a justification and document it (pin: document only until the pin is lifted, then remove every doc remnant; jumps and downgrades: document permanently).
- [CONV-BUMP-6] Permanent record (per CONV-BUMP-5): 65th round jumped both parts from `0.0.2-dev.*` to exactly `0.0.3` on user request - reason: milestone after the feature rounds 62-64 (MCP parity, i18n, container worker, daemon jobs, comprehensive live API suite); all `0.*` versions stay pre-releases (CONV-RELEASE-2).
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
- [CONV-TEST-4] In CI the pinned real deps are installed (exact pins, see CONV-DEPS-1), so `tests/test_api_live.py` runs against real ASGI (no stubs); locally the stub harness is the fallback.
- [CONV-DEPS-1] Runtime dependencies (fastapi, uvicorn, pydantic) are pinned to exact versions in `relay/Dockerfile` and `.github/workflows/tests-relay.yml` and bumped deliberately per round (65th round: fastapi 0.166.0, uvicorn 0.56.0, pydantic 2.14.4; user decision: exact pins over always-latest, because FastAPI 0.x ships behavior changes in minor releases). Never use unpinned or range installs for these.
- [CONV-TEST-2] All workflow files are named `.github/workflows/tests-*.yml`. The live-test workflow (`.github/workflows/tests-live.yml`, 65th round: absorbed the former tests-docker.yml) builds the relay image plus the container worker image (`worker/container/`), validates both compose stacks, runs them as real containers and asserts a full REST + MCP roundtrip plus the comprehensive API suite (`tests/api_live_suite.py`, MODE=ci: security/authorization, validation caps, MCP protocol errors, admin CRUD + lockout, keep-alive performance via `relay_agent_client.py`). A shell workflow (`.github/workflows/tests-shell.yml`) runs `bash -n` + shellcheck over all shell scripts (65th round). Both are required release gates like the other CI workflows.
- [CONV-TEST-6] The fast stub-based runners `tests/test_relay.py` / `tests/test_worker.py` (workflows tests-relay / tests-worker) intentionally stay separate from tests-live: they need no Docker and give quick parallel feedback; their real-ASGI part (`tests/test_api_live.py`) complements the container-level `api_live_suite.py`.
- [CONV-TEST-5] Whenever the REST or MCP API changes, check `relay_agent_client.py` (repo root) against the change and adjust it if needed; the live suite exercises it (`tests/api_live_suite.py` sec_performance, performance-weighted there).

## Releases

- [CONV-RELEASE-1] On green CI (tests-relay, tests-worker, tests-live, tests-shell), `.github/workflows/release.yml` creates one tag+release per program part: `relay-v<VERSION>` / `worker-v<VERSION>` from the part's VERSION file.
- [CONV-RELEASE-2] Versions matching `0.*` are marked as pre-releases (65th round; before: versions containing `-`).
- [CONV-RELEASE-3] Each release carries one zip artifact with the files needed to install/run that part plus README.md, LICENSE and AI_DISCLOSURE.md (no tests, workflows, .gitignore, AGENTS.md).
- [CONV-RELEASE-4] An identical version overwrites its own tag/release.

## Git hygiene

- [CONV-GIT-1] No `__pycache__` or `*.pyc` in the repo (root `.gitignore`); remove any that were tracked before.
- [CONV-GIT-2] No secrets, tokens, or internal URLs in the repo.
- [CONV-GIT-3] Direct pushes to `main` are the convention; no pull requests.
