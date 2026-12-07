# PartTrail: one image for the web app, its deploy step (migrations) and scheduled jobs.
#   docker build -t parttrail .
#   docker run -p 8080:8080 --env-file backend/.env parttrail

# --- 1. The web app: built to static files -----------------------------------------------
FROM node:24-slim AS web
WORKDIR /web
COPY frontend/package.json ./
RUN npm install --no-audit --no-fund
COPY frontend/ ./
RUN npm run build

# --- 2. The server ------------------------------------------------------------------------
FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PARTTRAIL_EMBEDDING_MODEL_DIR=/opt/models/minilm \
    PARTTRAIL_FRONTEND_DIR=/opt/web \
    PORT=8080

# Tesseract reads photos and scans, in English and French.
RUN apt-get update \
 && apt-get install -y --no-install-recommends tesseract-ocr tesseract-ocr-eng tesseract-ocr-fra \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /srv/parttrail
COPY backend/pyproject.toml ./
COPY backend/app ./app
COPY backend/migrations ./migrations
COPY backend/migrations_platform ./migrations_platform
COPY backend/alembic.ini ./
RUN pip install -e .

# The local question-filter model, fetched at build time and checked against pinned hashes,
# so the server never downloads anything at start.
RUN python -m app.cli download-model --to "$PARTTRAIL_EMBEDDING_MODEL_DIR"

COPY --from=web /web/dist /opt/web

# Never root.
RUN useradd --system --uid 10001 --no-create-home parttrail
USER parttrail

EXPOSE 8080
# Two worker processes fit a 1 GB instance (each holds the question-filter model).
CMD ["sh", "-c", "exec uvicorn app.main:create_app --factory --host 0.0.0.0 --port ${PORT} --workers ${WEB_CONCURRENCY:-2} --no-access-log --no-server-header"]
