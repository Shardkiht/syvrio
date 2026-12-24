# syntax=docker/dockerfile:1.19
# 多阶段：Node 只用于构建前端，运行镜像不需要 Node、uv、Git 或源码。

FROM node:22-bookworm-slim AS web-builder
WORKDIR /build
COPY src/syvrio/__init__.py ./src/syvrio/__init__.py
COPY web/package.json web/pnpm-lock.yaml web/pnpm-workspace.yaml ./web/
RUN corepack enable && cd web && pnpm install --frozen-lockfile
COPY web/ ./web/
RUN cd web && pnpm build

FROM python:3.12-slim-bookworm AS python-builder
COPY --from=ghcr.io/astral-sh/uv:0.12.5 /uv /uvx /usr/local/bin/
WORKDIR /build
COPY pyproject.toml uv.lock README.md README.en.md LICENSE ./
RUN uv lock --check
COPY src/ ./src/
COPY --from=web-builder /build/web/dist/ ./src/syvrio/clients/web/static/
RUN --mount=type=cache,target=/root/.cache/uv \
    uv build --wheel --out-dir /dist

FROM python:3.12-slim-bookworm AS runtime
LABEL org.opencontainers.image.title="Syvrio" \
      org.opencontainers.image.description="Local-first personal AI agent with persistent memory" \
      org.opencontainers.image.url="https://github.com/Shardkiht/syvrio" \
      org.opencontainers.image.source="https://github.com/Shardkiht/syvrio" \
      org.opencontainers.image.licenses="MIT"

# curl 仅用于容器健康检查；不安装 Docker CLI、systemd 或桌面密钥环。
RUN apt-get update \
    && apt-get install -y --no-install-recommends curl ca-certificates \
    && rm -rf /var/lib/apt/lists/* \
    && groupadd --gid 10001 syvrio \
    && useradd --uid 10001 --gid syvrio --home-dir /var/lib/syvrio --create-home --shell /usr/sbin/nologin syvrio

COPY --from=ghcr.io/astral-sh/uv:0.12.5 /uv /uvx /usr/local/bin/
COPY --from=python-builder /dist/*.whl /tmp/
COPY docker/entrypoint.py /usr/local/lib/syvrio-entrypoint.py
RUN wheel="$(printf '%s' /tmp/*.whl)" \
    && uv pip install --system --no-cache "${wheel}[docker]" \
    && rm -f /tmp/*.whl /usr/local/bin/uv /usr/local/bin/uvx \
    && mkdir -p /var/lib/syvrio/data/vault /var/lib/syvrio/config /var/lib/syvrio/runtime /var/lib/syvrio/credentials \
    && chown -R syvrio:syvrio /var/lib/syvrio \
    && chmod 700 /var/lib/syvrio/credentials

ENV HOME=/var/lib/syvrio \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    SYVRIO_CONFIG=/var/lib/syvrio/config/service.toml \
    SYVRIO_VAULT=/var/lib/syvrio/data/vault \
    SYVRIO_RUNTIME=/var/lib/syvrio/runtime \
    SYVRIO_CREDENTIALS_DIR=/var/lib/syvrio/credentials \
    SYVRIO_CREDENTIAL_BACKEND=file \
    SYVRIO_CREDENTIAL_MASTER_KEY_FILE=/var/lib/syvrio/credentials/.master.key \
    TZ=UTC

WORKDIR /var/lib/syvrio
USER 10001:10001
VOLUME ["/var/lib/syvrio/data", "/var/lib/syvrio/config", "/var/lib/syvrio/runtime", "/var/lib/syvrio/credentials"]
EXPOSE 8746
STOPSIGNAL SIGTERM
HEALTHCHECK --interval=30s --timeout=5s --start-period=45s --retries=3 \
    CMD ["curl", "--fail", "--silent", "--show-error", "--max-time", "4", "http://127.0.0.1:8746/api/health"]
ENTRYPOINT ["python", "/usr/local/lib/syvrio-entrypoint.py"]
CMD []
