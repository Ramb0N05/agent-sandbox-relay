#!/bin/sh
# entrypoint.sh - container worker (62nd round): writes endpoint + token from the
# environment into the writable tmpfs dir (/run/agent-sandbox, see compose.yml) and
# execs the agent. The agent reads both files only at start (same contract as the VM).
set -eu
D=/run/agent-sandbox
mkdir -p "$D" 2>/dev/null || true  # Mountpoint existiert als tmpfs (compose), owned by uid 10001
: "${AGENT_SANDBOX_ENDPOINT:?AGENT_SANDBOX_ENDPOINT fehlt (https://<relay-host> oder http://<relay-alias>:8000 im internen Netz)}"
: "${AGENT_SANDBOX_TOKEN:?AGENT_SANDBOX_TOKEN fehlt (w-Token aus der Relay-Verwaltung)}"
printf '%s\n' "$AGENT_SANDBOX_ENDPOINT" > "$D/endpoint"
printf '%s\n' "$AGENT_SANDBOX_TOKEN" > "$D/worker-token"
chmod 600 "$D/endpoint" "$D/worker-token" 2>/dev/null || true
exec /usr/local/bin/agent-sandbox-agent
