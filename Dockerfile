FROM docker.io/library/python:3.13.18-slim-trixie@sha256:8ecf205d1da0963036b80808e1d91b2a92c6eb305ecf9e663b5b4934e33d0f1f AS base

FROM base AS packages
COPY --from=ghcr.io/astral-sh/uv:0.9.30@sha256:538e0b39736e7feae937a65983e49d2ab75e1559d35041f9878b7b7e51de91e4 /uv /usr/local/bin/uv
WORKDIR /srv
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never
COPY pyproject.toml uv.lock ./
RUN --mount=type=cache,target=/root/.cache/uv uv sync --frozen --no-dev --no-install-project

FROM base
RUN apt-get update && apt-get install -y --no-install-recommends tesseract-ocr zbar-tools && rm -rf /var/lib/apt/lists/* \
 && useradd --uid 10001 --no-create-home app && mkdir /state && chown app /state
WORKDIR /srv
ENV PATH="/srv/.venv/bin:$PATH" OMP_THREAD_LIMIT=1 PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
COPY --from=packages /srv/.venv .venv
COPY db db
COPY ops ops
COPY web web
COPY app app
USER app
# The website, for a host that starts the image without a command. compose.yaml and render.yaml name what each service runs
CMD ["sh", "-c", "exec uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8000} --no-access-log"]
