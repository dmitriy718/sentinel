# Sentinel core runtime: portable across linux/amd64 and linux/arm64.
# GPU frameworks intentionally live in the separate inference image.
FROM python:3.12-slim-bookworm@sha256:44cf1793efa7c7a476bb0f2cff81443f4a072c90c1cb127e2924933daa3e8c64 AS dependencies

ENV PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PIP_NO_CACHE_DIR=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

RUN python -m venv /opt/sentinel/venv
COPY requirements-core.lock /tmp/requirements-core.lock
RUN /opt/sentinel/venv/bin/pip install --upgrade pip \
    && /opt/sentinel/venv/bin/pip install \
       --require-hashes -r /tmp/requirements-core.lock

FROM python:3.12-slim-bookworm@sha256:44cf1793efa7c7a476bb0f2cff81443f4a072c90c1cb127e2924933daa3e8c64 AS runtime

ENV PATH="/opt/sentinel/venv/bin:${PATH}" \
    PYTHONPATH="/opt/sentinel" \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

RUN apt-get update \
    && apt-get install -y --no-install-recommends ffmpeg libglib2.0-0 \
    && rm -rf /var/lib/apt/lists/* \
    && (getent group video >/dev/null || groupadd --system video) \
    && groupadd --system --gid 10001 sentinel \
    && useradd --system --uid 10001 --gid sentinel --home /opt/sentinel sentinel \
    && mkdir -p /opt/sentinel /mnt/sentinel-data/analytics \
       /mnt/sentinel-data/clips /mnt/sentinel-data/models \
       /mnt/sentinel-data/logs /mnt/sentinel-data/backups \
       /mnt/sentinel-data/exports /mnt/sentinel-data/secrets/key_vault \
       /mnt/sentinel-data/timelapses /mnt/sentinel-data/faces \
       /mnt/sentinel-data/false_positives /mnt/sentinel-data/pattern-dpia \
    && chmod 0700 /mnt/sentinel-data/secrets/key_vault \
    && chown -R sentinel:sentinel /opt/sentinel /mnt/sentinel-data

COPY --from=dependencies /opt/sentinel/venv /opt/sentinel/venv
WORKDIR /opt/sentinel
COPY --chown=sentinel:sentinel sentinel/ ./sentinel/
COPY --chown=sentinel:sentinel scripts/ ./scripts/
COPY --chown=sentinel:sentinel config/sentinel.yaml.example ./config/sentinel.yaml.example

ARG SENTINEL_VERSION=4.0.0
LABEL org.opencontainers.image.title="sentinel-core" \
      org.opencontainers.image.description="Sentinel by Horizon control plane (API, worker, watchdog)" \
      org.opencontainers.image.version="${SENTINEL_VERSION}" \
      org.opencontainers.image.licenses="AGPL-3.0-or-later" \
      org.opencontainers.image.vendor="Horizon Services" \
      org.opencontainers.image.source="https://github.com/dmitriy718/sentinel"

USER sentinel
EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
    CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/api/live', timeout=3)"]

CMD ["uvicorn", "sentinel.main:app", "--host", "0.0.0.0", "--port", "8000"]
