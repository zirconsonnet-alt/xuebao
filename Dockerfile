FROM xuebao-bot:browser-base AS browser_cache

FROM python:3.12-slim-bookworm AS dependencies

ARG PIP_INDEX_URL=https://pypi.org/simple
ARG DEBIAN_MIRROR=http://deb.debian.org

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    POETRY_VERSION=2.2.1 \
    POETRY_VIRTUALENVS_CREATE=false \
    POETRY_INSTALLER_MAX_WORKERS=2 \
    VIRTUAL_ENV=/opt/venv \
    PATH="/opt/venv/bin:$PATH"

RUN sed -i "s|http://deb.debian.org|${DEBIAN_MIRROR}|g" /etc/apt/sources.list.d/debian.sources \
    && apt-get update \
    && apt-get install -y --no-install-recommends build-essential libffi-dev \
    && python -m pip install --no-cache-dir --index-url "${PIP_INDEX_URL}" "poetry==${POETRY_VERSION}" \
    && python -m venv /opt/venv \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY pyproject.toml poetry.lock ./
RUN --mount=type=cache,target=/root/.cache/pypoetry \
    poetry install --only main --no-interaction --no-ansi \
    && python -m pip check

FROM python:3.12-slim-bookworm AS runtime

ARG DEBIAN_MIRROR=http://deb.debian.org

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    VIRTUAL_ENV=/opt/venv \
    PATH="/opt/venv/bin:$PATH" \
    ENVIRONMENT=production \
    LOCALSTORE_USE_CWD=True

WORKDIR /app
RUN sed -i "s|http://deb.debian.org|${DEBIAN_MIRROR}|g" /etc/apt/sources.list.d/debian.sources \
    && apt-get update \
    && apt-get install -y --no-install-recommends \
        curl ffmpeg graphviz libffi8 libglib2.0-0 libgl1 libgomp1 libsndfile1 nodejs \
    && rm -rf /var/lib/apt/lists/*

COPY --from=dependencies /opt/venv /opt/venv
ARG PLAYWRIGHT_CHROMIUM_DOWNLOAD_HOST
RUN python -m playwright install-deps chromium \
    && rm -rf /var/lib/apt/lists/*
COPY --from=browser_cache /root/.cache/ms-playwright /root/.cache/ms-playwright

COPY bot.py ./
COPY pyproject.toml poetry.lock ./
COPY src ./src
COPY laws ./laws
RUN mkdir -p /app/data /app/cache /app/config
CMD ["python", "bot.py"]
