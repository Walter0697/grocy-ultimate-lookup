FROM node:20.19-bookworm-slim AS codex

RUN npm install -g @openai/codex@0.122.0

FROM python:3.12-slim AS base

WORKDIR /app

RUN apt-get update \
    && apt-get install -y --no-install-recommends git ca-certificates \
    && rm -rf /var/lib/apt/lists/*

COPY pyproject.toml ./
COPY app ./app
RUN pip install --no-cache-dir .

# Only the optional, dedicated worker image includes the Codex CLI.
FROM base AS codex-worker
COPY --from=codex /usr/local/bin/node /usr/local/bin/node
COPY --from=codex /usr/local/lib/node_modules /usr/local/lib/node_modules
RUN ln -s /usr/local/lib/node_modules/@openai/codex/bin/codex.js /usr/local/bin/codex \
    && useradd --create-home --uid 10001 codex \
    && install -d -m 700 -o codex -g codex /home/codex/.codex \
    && install -m 600 -o codex -g codex /dev/null /home/codex/.codex/.worker-home
USER codex
ENV HOME=/home/codex CODEX_HOME=/home/codex/.codex
CMD ["uvicorn", "app.codex_worker:app", "--host", "0.0.0.0", "--port", "9291", "--no-access-log"]

# The default release target has no Codex binary or authentication.
FROM base AS lookup
EXPOSE 9290
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:9290/health', timeout=3).read()"
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "9290"]
