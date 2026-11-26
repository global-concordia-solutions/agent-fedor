FROM python:3.12-slim-bookworm

ENV DEBIAN_FRONTEND=noninteractive \
    UV_LINK_MODE=copy \
    CLONE_DIR=/var/lib/agent-fedor/repos \
    PI_CODING_AGENT_DIR=/var/lib/agent-fedor/pi/agent

RUN apt-get update && apt-get install -y --no-install-recommends \
    ca-certificates curl git gh just nodejs npm \
    && rm -rf /var/lib/apt/lists/* \
    && curl -fsSL https://deb.nodesource.com/setup_22.x | bash - \
    && apt-get update && apt-get install -y --no-install-recommends nodejs \
    && npm install --global @earendil-works/pi-coding-agent \
    && pip install --no-cache-dir uv \
    && useradd --create-home --uid 10001 --shell /bin/bash fedor \
    && mkdir -p /var/lib/agent-fedor/repos /var/lib/agent-fedor/pi \
    && chown -R fedor:fedor /var/lib/agent-fedor

WORKDIR /app
COPY --chown=fedor:fedor pyproject.toml uv.lock ./
RUN uv sync --no-dev --no-install-project
COPY --chown=fedor:fedor src ./src
COPY --chown=fedor:fedor justfile ./justfile

USER fedor
EXPOSE 8000
CMD ["uv", "run", "--no-sync", "uvicorn", "src.github.main:app", "--host", "0.0.0.0", "--port", "8000"]
