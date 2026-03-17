# ============================================================================
# Sentinel by Horizon — Jetson Container Image
# ============================================================================
# Multi-stage build for NVIDIA Jetson Orin (aarch64, JetPack 6 / L4T R36)
#
# Build:  docker build -t sentinel:latest .
# Run:    docker compose up -d
# ============================================================================

# --- Stage 1: Base with CUDA + TensorRT ---
FROM nvcr.io/nvidia/l4t-tensorrt:r36.4.0-devel AS base

ENV DEBIAN_FRONTEND=noninteractive \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

# System deps: Python 3.10, OpenCV, v4l2 (USB cameras), SQLite
RUN apt-get update && apt-get install -y --no-install-recommends \
    python3 python3-pip python3-dev python3-venv \
    python3-opencv \
    libglib2.0-0 libgl1 libsm6 libxext6 libxrender1 \
    v4l-utils \
    sqlite3 \
    curl \
    && rm -rf /var/lib/apt/lists/*

# --- Stage 2: Python deps ---
FROM base AS deps

WORKDIR /build
COPY requirements.txt .

RUN python3 -m venv /opt/sentinel/venv \
    && /opt/sentinel/venv/bin/pip install --upgrade pip setuptools wheel \
    && /opt/sentinel/venv/bin/pip install -r requirements.txt

# Link system GPU packages into venv (TensorRT, CUDA bindings from L4T)
RUN PYVER=$(python3 -c "import sys; print(f'{sys.version_info.major}.{sys.version_info.minor}')") \
    && VENV_SITE="/opt/sentinel/venv/lib/python${PYVER}/site-packages" \
    && for pkg in cv2 tensorrt tensorrt_dispatch tensorrt_lean; do \
         ln -sf "/usr/lib/python${PYVER}/dist-packages/$pkg" "$VENV_SITE/$pkg" 2>/dev/null || true; \
       done

# --- Stage 3: Application ---
FROM base AS runtime

# Copy venv from deps stage
COPY --from=deps /opt/sentinel/venv /opt/sentinel/venv

# Copy application code
WORKDIR /opt/sentinel
COPY sentinel/ ./sentinel/
COPY scripts/ ./scripts/
COPY config/ ./config/
COPY tests/ ./tests/
COPY pytest.ini .

# Root-level copies (Jetson import path compatibility)
RUN cp sentinel/main.py . \
    && cp sentinel/alert_engine.py . \
    && cp sentinel/constants.py . \
    && cp -r sentinel/api api \
    && cp -r sentinel/models models \
    && cp -r sentinel/services services \
    && cp -r sentinel/notifications notifications \
    && cp -r sentinel/inference inference \
    && cp -r sentinel/profiles profiles \
    && cp -r sentinel/middleware middleware \
    && cp -r sentinel/utils utils \
    && cp -r sentinel/watchdog watchdog \
    && cp sentinel/config.py . \
    && cp sentinel/demo.py . 2>/dev/null || true

# Create data directories
RUN mkdir -p /mnt/sentinel-data/{clips,models,logs,backups,exports,analytics} \
    && mkdir -p /opt/sentinel/Tests/DailyTests/{reviews,legacy,features}

# Ensure scripts are executable
RUN chmod +x scripts/*.sh 2>/dev/null || true

# Link system GPU packages into venv (repeat for runtime stage)
RUN PYVER=$(python3 -c "import sys; print(f'{sys.version_info.major}.{sys.version_info.minor}')") \
    && VENV_SITE="/opt/sentinel/venv/lib/python${PYVER}/site-packages" \
    && for pkg in cv2 tensorrt tensorrt_dispatch tensorrt_lean; do \
         ln -sf "/usr/lib/python${PYVER}/dist-packages/$pkg" "$VENV_SITE/$pkg" 2>/dev/null || true; \
       done

ENV PATH="/opt/sentinel/venv/bin:${PATH}" \
    CUDA_VISIBLE_DEVICES=0 \
    ONNXRUNTIME_LOG_SEVERITY_LEVEL=3

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD curl -f http://127.0.0.1:8000/api/health || exit 1

# Default: run the API server (override in docker-compose for other services)
CMD ["uvicorn", "sentinel.main:app", "--host", "0.0.0.0", "--port", "8000"]
