# Container worker (62nd round): Arch-based alternative to the libvirt VM worker.
# Runs ONLY the pull agent (agent-sandbox-agent) as a non-root user - no systemd, no
# SSH server, no vmadmin/ttyd (the control ops units*/reboot therefore answer with an error;
# ps/sysinfo/status/metrics/kill work via /proc). Build context = worker/ subdir of the
# repo (compose: context ...git#main:worker, dockerfile container/Dockerfile), so the
# image contains only worker files.
FROM archlinux:latest
# python3 for the agent, coreutils (timeout), ca-certificates for https to the relay;
# pacman cache is cleaned in the same layer (no leftovers in the image)
RUN pacman -Syu --noconfirm --needed python3 coreutils ca-certificates \
    && pacman -Scc --noconfirm
# dedicated non-root user (numeric, no login shell needed by the agent)
RUN useradd --uid 10001 --user-group --no-create-home --shell /usr/bin/nologin worker
COPY files/agent-sandbox-agent /usr/local/bin/agent-sandbox-agent
COPY container/entrypoint.sh /usr/local/bin/entrypoint.sh
COPY VERSION /opt/agent/VERSION
# agent binary stays worker-owned 0700 (like the VM install); the entrypoint is
# root-owned 0755 (no secrets in it) so the non-root user can exec it
RUN chown 10001:10001 /usr/local/bin/agent-sandbox-agent \
    && chmod 0700 /usr/local/bin/agent-sandbox-agent \
    && chmod 0755 /usr/local/bin/entrypoint.sh \
    && mkdir -p /opt/agent /run/agent-sandbox \
    && chown -R 10001:10001 /opt/agent /run/agent-sandbox
USER 10001:10001
# config lives in the writable tmpfs /run/agent-sandbox (see compose.yml); the version
# file is read-only from /opt/agent (AGENT_SANDBOX_VERSION_FILE override, 62nd round)
ENV AGENT_SANDBOX_TOKEN_FILE=/run/agent-sandbox/worker-token \
    AGENT_SANDBOX_ENDPOINT_FILE=/run/agent-sandbox/endpoint \
    AGENT_SANDBOX_VERSION_FILE=/opt/agent/VERSION
ENTRYPOINT ["/usr/local/bin/entrypoint.sh"]
