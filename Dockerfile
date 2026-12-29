# Stage 1: Build static frontend bundle (Node is NOT included in runtime image)
FROM node:22-slim AS web-builder
WORKDIR /build/web
COPY web/package.json web/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY assets/logo /build/assets/logo
COPY web ./
RUN npm run build

# Stage 2: Minimal Python runtime
FROM python:3.12-slim AS runtime
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    CHASQUI_DATA=/data \
    CHASQUI_WEB=/app/web/dist \
    CHASQUI_HOST=0.0.0.0 \
    CHASQUI_PORT=8080

RUN apt-get update \
 && apt-get install -y --no-install-recommends fonts-noto-cjk fonts-dejavu-core \
 && rm -rf /var/lib/apt/lists/* \
 && groupadd --system chasqui \
 && useradd --system --gid chasqui --home-dir /app --shell /usr/sbin/nologin chasqui \
 && mkdir -p /app /data \
 && chown -R chasqui:chasqui /app /data

WORKDIR /app
COPY pyproject.toml README.md ./
COPY src ./src
RUN pip install --no-cache-dir .

COPY --from=web-builder /build/web/dist /app/web/dist
RUN chown -R chasqui:chasqui /app /data

USER chasqui
VOLUME ["/data"]
EXPOSE 8080

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8080/api/v1/health', timeout=3)" || exit 1

# Container listens on 0.0.0.0 internally while docker-compose binds 127.0.0.1:8080:8080 on host by default.
# Pass --allow-insecure-lan only inside loopback-mapped container; enable web password before exposing on LAN.
CMD ["chasqui", "serve", "--host", "0.0.0.0", "--port", "8080", "--allow-insecure-lan"]
