FROM python:3.13-slim
WORKDIR /app
# 62nd round: i18n strings for the admin UI (relay/lang/<lang>.json)
COPY agent_sandbox_relay.py .
COPY relay/ relay/
COPY lang/ lang/
RUN pip install --no-cache-dir fastapi==0.166.0 uvicorn==0.56.0 pydantic==2.14.4
RUN mkdir -p /data && chown 65534:65534 /data
USER 65534:65534
CMD ["uvicorn", "agent_sandbox_relay:app", "--host", "0.0.0.0", "--port", "8000"]
