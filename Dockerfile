FROM ghcr.io/astral-sh/uv:python3.13-bookworm-slim
WORKDIR /app
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy
COPY pyproject.toml uv.lock README.md ./
RUN uv sync --frozen --no-dev --no-install-project
COPY garmin_mcp ./garmin_mcp
RUN uv sync --frozen --no-dev
ENV GARMIN_TOKEN_PATH=/data/garmin_tokens.json \
    FASTMCP_HOME=/data/fastmcp \
    PORT=8000
EXPOSE 8000
CMD ["/app/.venv/bin/garmin-mcp"]
