# AGENTS.md — agent-sandbox-relay

Conventions for agents and humans working on this repository. Rules carry stable IDs (`[CONV-…]`) so they can be referenced precisely. Language: English.

## [CONV-VERSION-1] Versioning
- The version of each program part is maintained in its `VERSION` file and nowhere else. Never hardcode a version string in the program.
  - relay part: `relay/relay/VERSION` (read at runtime by the service)
  - worker part: `worker/VERSION`
- [CONV-BUMP-1] At most ONE version bump per run/turn/round, regardless of level.
  - Patch: bump automatically when fixes are made and the intended behavior stays identical.
  - Minor: bump only when the intended behavior changes.
  - Major: bump only for breaking changes, massive restructuring, or many combined changes to the intended behavior. ALWAYS ask in chat first; NEVER bump major automatically.
  - Explicit pin, jump, or downgrade on request: ALWAYS ask for a justification and document it (pin: document only until the pin is lifted, then remove every doc remnant; jumps and downgrades: document permanently).

## [CONV-LANG-1] Language
- Identifiers, comments, commit messages: English.
- Terminal output of the programs: English; errors red, warnings orange/yellow.

## [CONV-COMMIT-1] Commit trailer
- Commit messages end with the git trailer `Assisted-by: Vibe` on its own line after a blank line, e.g. `git commit --trailer "Assisted-by: Vibe" -m "..."`.
- The machine-readable disclosure of AI involvement lives in `AI_DISCLOSURE.md`.

## [CONV-LAYOUT-1] Repository layout
- Single branch `main`. Program parts live in subdirectories: `relay/` (queue service) and `worker/` (VM side). Shared files (README.md, LICENSE, AGENTS.md, AI_DISCLOSURE.md, .gitignore, docker-compose.yml, tests/, .github/) live at the repo root.
- `tests/` is self-contained (`harness.py`, `stubs/`, `test_relay.py`, `test_worker.py`); CI runs both on every push. Never reference any external/private repository from this repo.

## [CONV-TEST-1] Tests
- Add tests for every new feature in the matching runner (`tests/test_relay.py` or `tests/test_worker.py`). Runners exit non-zero on failure (CI gate).

## [CONV-RELEASE-1] Releases
- On green CI, `.github/workflows/release.yml` creates one tag+release per program part: `relay-v<VERSION>` / `worker-v<VERSION>` from the part's VERSION file. Versions containing `-` are marked as pre-releases. Each release carries one zip artifact with only the files needed to install/run that part (no tests, workflows, .gitignore, AGENTS.md, AI_DISCLOSURE.md, README.md, LICENSE). An identical version overwrites its own tag/release.

## [CONV-GIT-1] Git hygiene
- No `__pycache__`/`*.pyc` in the repo (root `.gitignore`). No secrets, tokens, or internal URLs in the repo. Direct pushes to `main` are the convention; no PRs.
