# --- frontend ---------------------------------------------------------------
FROM node:22-alpine AS web
WORKDIR /web
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci
COPY frontend/ ./
RUN npm run build

# --- app --------------------------------------------------------------------
FROM python:3.13-slim
RUN apt-get update \
 && apt-get install -y --no-install-recommends ffmpeg mkvtoolnix tini tzdata \
 && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY backend/requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt
COPY backend/curatarr ./curatarr
COPY --from=web /web/dist ./static

ENV CURATARR_CONFIG=/config \
    CURATARR_STATIC=/app/static \
    PYTHONUNBUFFERED=1 \
    PUID=99 PGID=100
VOLUME ["/config"]
EXPOSE 8611

COPY docker/entrypoint.sh /entrypoint.sh
RUN chmod +x /entrypoint.sh
ENTRYPOINT ["/usr/bin/tini", "--", "/entrypoint.sh"]
CMD ["uvicorn", "curatarr.main:app", "--host", "0.0.0.0", "--port", "8611", "--no-access-log"]
