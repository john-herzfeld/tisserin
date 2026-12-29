# The editor is the same for every processor: built once, on the one at hand
FROM --platform=$BUILDPLATFORM node:24.24.0-slim AS web
WORKDIR /web
COPY web/package.json web/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY web ./
RUN npm run build

FROM python:3.14.8-slim AS base
RUN useradd --create-home tisserin
WORKDIR /app
RUN mkdir -m 700 keys worker-keys && chown tisserin keys worker-keys
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY tisserin tisserin
ENV TISSERIN_HOST=0.0.0.0 PYTHONUNBUFFERED=1
USER tisserin
CMD ["python", "-m", "tisserin", "web"]

FROM base AS test
USER root
RUN pip install --no-cache-dir pytest==9.2.0
COPY pyproject.toml .
COPY tests tests
CMD ["python", "-m", "pytest", "-p", "no:cacheprovider"]

FROM base
LABEL org.opencontainers.image.source="https://github.com/john-herzfeld/tisserin" \
      org.opencontainers.image.description="Visual workflows for the agents and tools you already have" \
      org.opencontainers.image.licenses="Apache-2.0"
COPY --from=web /web/dist tisserin/static
