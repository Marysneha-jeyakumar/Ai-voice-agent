# syntax=docker/dockerfile:1
#
# FastAPI backend: the API, the embedded ChromaDB index and the embedding model.
#
# Build context is the REPOSITORY ROOT (see docker-compose.yml), because the image keeps the same
# layout as the repository: /app/backend, /app/scripts (ingestion) and /app/knowledge (documents).
#
#   docker build -f backend/Dockerfile -t taskforce-backend .
#
# Nothing secret is baked in: keys, the database URL and the Google files arrive at run time.

ARG PYTHON_VERSION=3.12

# uv, pinned, used only to read uv.lock
FROM ghcr.io/astral-sh/uv:0.13.8 AS uv


# ---- build: install the locked dependencies and download the embedding model -----------------------------------
FROM python:${PYTHON_VERSION}-slim-bookworm AS build

ENV UV_LINK_MODE=copy \
    UV_COMPILE_BYTECODE=1 \
    UV_PYTHON_DOWNLOADS=never \
    HF_HOME=/opt/hf

COPY --from=uv /uv /usr/local/bin/uv

WORKDIR /app/backend
COPY backend/pyproject.toml backend/uv.lock ./

# The versions come from uv.lock. PyTorch from PyPI bundles about 6 GB of NVIDIA CUDA libraries, which are dead
# weight on a machine without a GPU, so the CPU build of the SAME torch version is installed first and the
# CUDA-only packages are left out (the company voice agents do the same). Production dependencies only.
RUN uv export --frozen --no-dev --no-hashes --no-emit-project \
      | grep -vE '^(nvidia-|triton)' > /tmp/requirements.txt \
 && TORCH="$(grep -E '^torch==' /tmp/requirements.txt | head -1 | sed -E 's/ *;.*//')" \
 && uv venv /opt/venv \
 && uv pip install --python /opt/venv/bin/python --no-deps \
      --index-url https://download.pytorch.org/whl/cpu "${TORCH}" \
 && uv pip install --python /opt/venv/bin/python -r /tmp/requirements.txt

# The local embedding model (no API cost) is downloaded once, here, so a container never needs the internet to start.
ARG EMBEDDING_MODEL=intfloat/multilingual-e5-small
RUN /opt/venv/bin/python -c "from sentence_transformers import SentenceTransformer; SentenceTransformer('${EMBEDDING_MODEL}')"

# Fail the build now, not at start-up, if a core import is broken.
RUN /opt/venv/bin/python -c "import chromadb, torch, sentence_transformers, fastapi, sqlalchemy, alembic, psycopg; print('imports ok, torch', torch.__version__)"


# ---- runtime: no build tools, no uv, a non-root user -----------------------------------------------------------
FROM python:${PYTHON_VERSION}-slim-bookworm

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PATH=/opt/venv/bin:$PATH \
    HF_HOME=/opt/hf

ARG UID=10001
RUN adduser --disabled-password --gecos "" --home /app --shell /sbin/nologin --uid "${UID}" appuser

COPY --from=build /opt/venv /opt/venv
COPY --from=build --chown=appuser:appuser /opt/hf /opt/hf

WORKDIR /app
COPY --chown=appuser:appuser backend/main.py backend/alembic.ini ./backend/
COPY --chown=appuser:appuser backend/app ./backend/app
COPY --chown=appuser:appuser backend/migrations ./backend/migrations
COPY --chown=appuser:appuser scripts/ingest_knowledge.py scripts/query_knowledge.py ./scripts/
COPY --chown=appuser:appuser knowledge ./knowledge

# The ChromaDB index (docker-compose mounts a named volume here) and the Google files (bind-mounted, optional).
RUN mkdir -p /app/backend/data/chroma /app/backend/secrets/google \
 && chown -R appuser:appuser /app/backend/data /app/backend/secrets

USER appuser
WORKDIR /app/backend
EXPOSE 8000

# Liveness only (the process answers). Readiness for the database is handled by the compose start order.
HEALTHCHECK --interval=15s --timeout=5s --start-period=180s --retries=5 \
  CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=4)"]

# One worker: the embedded ChromaDB store must not be opened by several processes.
CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "1"]
