# syntax=docker/dockerfile:1
FROM ghcr.io/astral-sh/uv:0.13.8 AS uv

FROM python:3.14.10-slim-trixie AS base

LABEL org.opencontainers.image.source="https://github.com/idmc-labs/hawk-server"

COPY --from=uv /uv /uvx /bin/

ENV PYTHONUNBUFFERED=1 \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    UV_PROJECT_ENVIRONMENT=/usr/local

# true: install the dev dependency group (pytest, stubs, pre-commit).
# banjo-action tests and publishes the same image, so CI images need it.
ARG INSTALL_DEV_DEPS=true

WORKDIR /code

# git: uv fetches git-sourced dependencies (banjo-utils).
# libgdal36, libgeos-c1t64, libproj25: GeoDjango runtime libraries (GDAL, GEOS, PROJ).
# hadolint ignore=DL3008
RUN apt-get update -y \
    && apt-get install -y --no-install-recommends \
        git \
        libgdal36 \
        libgeos-c1t64 \
        libproj25 \
    && rm -rf /var/lib/apt/lists/*

RUN --mount=type=cache,target=/root/.cache/uv \
    --mount=type=bind,source=uv.lock,target=uv.lock \
    --mount=type=bind,source=pyproject.toml,target=pyproject.toml \
    if [ "$INSTALL_DEV_DEPS" = "true" ]; then \
        uv sync --locked --no-install-project --all-groups; \
    else \
        uv sync --locked --no-install-project --no-dev; \
    fi

RUN groupadd --gid 1000 app \
    && useradd --uid 1000 --gid app --create-home app \
    && chown app:app /code

COPY --chown=app:app . /code/

USER 1000:1000

# Default target (last stage). Add other process types as stages above this one,
# e.g. `FROM base AS worker` + `CMD ["celery", "-A", "main", "worker", "-l", "INFO"]`.
FROM base AS web
EXPOSE 8000
CMD ["./scripts/prod/run_web.sh"]
