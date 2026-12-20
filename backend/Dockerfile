# syntax=docker/dockerfile:1.7
# GeoBIM QA Validator — API + RQ worker image (Python 3.12, pinned)
FROM python:3.12-slim-bookworm

ARG TARGETARCH
ARG IFCCONVERT_VERSION=0.9.0post1
ARG UV_VERSION=0.14.0

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PROJECT_ENVIRONMENT=/opt/venv \
    PATH="/opt/venv/bin:/opt/ifcconvert:${PATH}"

# --- System packages + tools -------------------------------------------------
RUN set -eux; \
    apt-get update; \
    apt-get install -y --no-install-recommends \
        ca-certificates \
        curl \
        unzip \
        libgomp1 \
        libgl1 \
        libxrender1 \
        libxext6 \
        libsm6 \
    ; \
    rm -rf /var/lib/apt/lists/*

# uv (fast, reproducible Python dependency installation from uv.lock)
COPY --from=ghcr.io/astral-sh/uv:0.14.0 /uv /uvx /usr/local/bin/

# --- Official IfcConvert release binary (arch-aware: amd64 + arm64) ---------
RUN set -eux; \
    case "${TARGETARCH:-amd64}" in \
        amd64) asset="ifcconvert-${IFCCONVERT_VERSION}-linux64.zip" ;; \
        arm64) asset="ifcconvert-${IFCCONVERT_VERSION}-linuxarm64.zip" ;; \
        *) echo "Unsupported TARGETARCH: ${TARGETARCH:-<unset>}" >&2; exit 1 ;; \
    esac; \
    mkdir -p /opt/ifcconvert; \
    curl -fsSL --retry 3 --retry-delay 2 -o /tmp/ifcconvert.zip \
        "https://github.com/IfcOpenShell/IfcOpenShell/releases/download/ifcconvert-${IFCCONVERT_VERSION}/${asset}"; \
    unzip -q -o /tmp/ifcconvert.zip -d /opt/ifcconvert; \
    rm -f /tmp/ifcconvert.zip; \
    chmod +x /opt/ifcconvert/IfcConvert; \
    ln -sf /opt/ifcconvert/IfcConvert /usr/local/bin/IfcConvert; \
    ls -la /opt/ifcconvert | head -20

# --- Python dependencies (from uv.lock) --------------------------------------
WORKDIR /app
COPY pyproject.toml uv.lock ./
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-dev --no-install-project

# --- Build-time verification gates ------------------------------------------
RUN set -eux; \
    IfcConvert --version; \
    python -c "import ifcopenshell, ifctester, ifcclash, bcf, fastapi, sqlalchemy, rq; \
print('ifcopenshell', ifcopenshell.version); \
print('ifctester', ifctester.__version__ if hasattr(ifctester, '__version__') else 'ok'); \
print('ifcclash ok; bcf-client ok; fastapi', fastapi.__version__)"

# --- Application code --------------------------------------------------------
COPY alembic.ini ./
COPY alembic ./alembic
COPY app ./app

RUN useradd --create-home --uid 10001 --shell /usr/sbin/nologin appuser \
    && chown -R appuser:appuser /app
USER appuser

EXPOSE 8000
HEALTHCHECK --interval=15s --timeout=5s --start-period=20s --retries=5 \
    CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/api/v1/health/live', timeout=3).status == 200 else 1)"

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
