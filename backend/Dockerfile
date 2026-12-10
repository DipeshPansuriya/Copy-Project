FROM python:3.15-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

# System deps: libmagic required by python-magic for file type verification.
RUN apt-get update && apt-get install -y --no-install-recommends \
        ca-certificates \
        libmagic1 \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app ./app
COPY static ./static

ENV CLIP_DATA_DIR=/data
# Default to local-disk storage so `docker compose up` works without MinIO.
# Switch CLIP_STORAGE=minio + MINIO_ENDPOINT to use the MinIO service below.
ENV CLIP_STORAGE=local

EXPOSE 8000

# Create a non-root user for running the app (security hardening)
RUN groupadd -r appuser && useradd -r -g appuser -d /app -s /sbin/nologin appuser \
    && mkdir -p /data \
    && chown -R appuser:appuser /app /data

USER appuser

# Health check (every 30s, 3 retries, 10s timeout)
HEALTHCHECK --interval=30s --timeout=10s --retries=3 \
  CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=5).status == 200 else 1)" || exit 1

# Run the app; uvicorn handles graceful shutdown so the purge worker stops cleanly.
# --no-proxy-headers: the app resolves the client IP itself and trusts X-Forwarded-For
# only from CLIP_TRUSTED_PROXIES (app/clientip.py), so uvicorn must not rewrite it.
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--no-proxy-headers"]
