# Breakwater runtime image: API + reaper, worker, and the `breakwater` CLI.
#
#   DOCKER_CONFIG=$HOME/.breakwater/docker-config docker build -t breakwater:dev .
#
# Two stages. The builder resolves dependencies with uv strictly from uv.lock
# (--frozen: the lockfile is the source of truth, nothing is re-resolved) into a
# self-contained virtualenv at /opt/venv, then installs the project itself as a
# regular (non-editable) wheel. The runtime stage copies only that venv onto the
# same slim base, so no uv, no build tools, no source tree and no Docker daemon
# ship in the final image. On Kubernetes the pod is the sandbox
# (BW_EXECUTOR=subprocess).
#
# The base is pinned by digest so a rebuild never silently moves Python; pass
# --build-arg PYTHON_IMAGE=... to change it. Both stages must use the same base:
# the venv's interpreter symlinks point at /usr/local/bin/python3.11.

ARG PYTHON_IMAGE=python:3.11-slim@sha256:9534e5a8e315485d4061ed659af0fd78a284c015f9b73661b41d6bab25604534
ARG UV_VERSION=0.9.8

FROM ${PYTHON_IMAGE} AS builder
ARG UV_VERSION
ENV PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PIP_NO_CACHE_DIR=1 \
    UV_NO_CACHE=1 \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    UV_PYTHON=/usr/local/bin/python3.11 \
    UV_PROJECT_ENVIRONMENT=/opt/venv
RUN pip install "uv==${UV_VERSION}"
WORKDIR /build

# Dependencies first, in their own layer: source edits do not reinstall them.
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project

# Then the project itself, as a wheel inside the venv (no editable link to /build).
COPY README.md LICENSE ./
COPY src ./src
RUN uv sync --frozen --no-dev --no-editable \
 && /opt/venv/bin/python -c "import breakwater.core.api, breakwater.core.worker, breakwater.core.setup" \
 && test -x /opt/venv/bin/breakwater


FROM ${PYTHON_IMAGE}
LABEL org.opencontainers.image.title="breakwater" \
      org.opencontainers.image.description="Breakwater API, reaper, worker and CLI" \
      org.opencontainers.image.source="https://github.com/arhaamatiq/Breakwater" \
      org.opencontainers.image.licenses="MIT"

# git: `breakwater nightly` clones/diffs benchmark repos. Nothing else from apt.
RUN apt-get update \
 && apt-get install -y --no-install-recommends git ca-certificates \
 && rm -rf /var/lib/apt/lists/*

RUN groupadd --system --gid 10001 breakwater \
 && useradd --system --uid 10001 --gid 10001 --create-home \
            --home-dir /home/breakwater --shell /usr/sbin/nologin breakwater

COPY --from=builder /opt/venv /opt/venv

ENV PATH=/opt/venv/bin:$PATH \
    VIRTUAL_ENV=/opt/venv \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    BW_API_HOST=0.0.0.0 \
    BW_EXECUTOR=subprocess

WORKDIR /home/breakwater
USER 10001:10001
EXPOSE 8400 9100

# API + reaper by default; the worker Deployment overrides the command with
# `python -m breakwater.core.worker --id $(POD_NAME)`.
CMD ["python", "-m", "breakwater.core.api"]
