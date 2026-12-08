# syntax=docker/dockerfile:1.7

# node only runs the poster renderer, so take the binary and modules from the official image
# instead of debian's nodejs + npm packages (those pull in hundreds of extra packages)
FROM node:22-bookworm-slim AS node-deps
WORKDIR /app
COPY package.json package-lock.json ./
RUN --mount=type=cache,target=/root/.npm \
    npm ci --omit=dev --no-audit --no-fund

FROM python:3.14-slim

WORKDIR /app

RUN apt-get update \
    && apt-get install -y --no-install-recommends bubblewrap fonts-noto-cjk \
    && rm -rf /var/lib/apt/lists/* \
    && useradd --uid 1000 --create-home appuser

COPY --from=node-deps /usr/local/bin/node /usr/local/bin/node

COPY requirements.txt ./
RUN --mount=type=cache,target=/root/.cache/pip \
    pip install -r requirements.txt

COPY --from=node-deps --chown=appuser:appuser /app/node_modules ./node_modules
COPY --chown=appuser:appuser . .
RUN mkdir -p /app/data && chown appuser:appuser /app/data

USER appuser

EXPOSE 8000

# the app mostly waits on upstream apis, so a couple of threaded workers is plenty.
# fewer workers also means fewer copies of every in-memory cache
ENV WEB_CONCURRENCY=2 \
    MALLOC_ARENA_MAX=2 \
    PYTHONUNBUFFERED=1

ARG APP_VERSION=unknown
ENV APP_VERSION=${APP_VERSION}

CMD ["gunicorn", "--worker-class", "gthread", "--threads", "16", "--backlog", "512", "--max-requests", "5000", "--max-requests-jitter", "500", "-b", "0.0.0.0:8000", "--timeout", "180", "wrapped-fm:app"]
