# ScrapeGuard AI backend. Build from the repo root:
#   docker build -f backend/Dockerfile -t scrapeguard-backend .
FROM python:3.12-slim

# Node.js is only needed for Bright Data collectors (the backend calls `npx @brightdata/cli`).
ARG WITH_BRIGHTDATA_CLI=false
RUN if [ "$WITH_BRIGHTDATA_CLI" = "true" ]; then \
      apt-get update && apt-get install -y --no-install-recommends nodejs npm && rm -rf /var/lib/apt/lists/*; \
    fi

WORKDIR /app
COPY backend/requirements.txt backend/requirements.txt
RUN pip install --no-cache-dir -r backend/requirements.txt

COPY backend/ backend/
RUN useradd --create-home --uid 10001 scrapeguard && mkdir -p /data && chown scrapeguard /data
USER scrapeguard

ENV SCRAPEGUARD_DATA_DIR=/data \
    PYTHONUNBUFFERED=1
VOLUME ["/data"]
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/api/health', timeout=4)"
CMD ["uvicorn", "backend.app.main:app", "--host", "0.0.0.0", "--port", "8000"]
