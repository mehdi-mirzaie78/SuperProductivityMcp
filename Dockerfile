FROM python:3.12-slim AS builder
COPY --from=ghcr.io/astral-sh/uv:0.12.18 /uv /bin/uv

ENV UV_PYTHON_DOWNLOADS=never UV_LINK_MODE=copy
WORKDIR /app
COPY pyproject.toml uv.lock ./
COPY sp_bridge/ sp_bridge/
RUN uv sync --locked --no-dev --no-editable

FROM python:3.12-slim
ENV PATH="/app/.venv/bin:${PATH}" SP_BRIDGE_CONFIG_DIR=/data PYTHONUNBUFFERED=1
COPY --from=builder /app/.venv /app/.venv
RUN install -d -m 0700 -o 10001 -g 10001 /data
USER 10001:10001
ENTRYPOINT ["/app/.venv/bin/super-productivity-mcp"]
CMD ["serve"]
