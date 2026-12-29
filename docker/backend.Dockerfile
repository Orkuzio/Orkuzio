# Backend: API, coda dei lavori e migrazioni. Contesto: la cartella del repository.
FROM docker:29-cli AS docker-cli

FROM ghcr.io/astral-sh/uv:python3.12-bookworm-slim
RUN apt-get update \
  && apt-get install -y --no-install-recommends git ca-certificates \
  && rm -rf /var/lib/apt/lists/*
# Solo il client: la sandbox usa il Docker del computer (compose.sandbox.yaml).
COPY --from=docker-cli /usr/local/bin/docker /usr/local/bin/docker

WORKDIR /app/backend
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never
COPY backend/pyproject.toml backend/uv.lock backend/.python-version ./
RUN uv sync --frozen --no-dev && rm -rf /root/.cache

COPY backend/alembic.ini ./
COPY backend/migrations ./migrations
COPY backend/app ./app
COPY skills /app/skills
COPY evals /app/evals
COPY LICENSE NOTICE TRADEMARKS.md THIRD_PARTY.md /app/

ENV PATH=/app/backend/.venv/bin:$PATH PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
CMD ["sh", "-c", "alembic upgrade head && exec uvicorn app.main:app --host \"${API_HOST:-127.0.0.1}\" --port \"${API_PORT:-8010}\" --no-access-log"]
