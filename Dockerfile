# Firebird SQL MCP — obraz produkcyjny
# docker build -t firebird-sql-mcp .
FROM ghcr.io/astral-sh/uv:0.13.1-python3.12-trixie-slim AS build
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never
WORKDIR /app
# najpierw same zależności (cache warstwy), potem kod
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project --no-editable
COPY firebird_sql_mcp ./firebird_sql_mcp
RUN uv sync --frozen --no-dev --no-editable

FROM python:3.12-slim-trixie
RUN groupadd --system --gid 10001 mcp && useradd --system --uid 10001 --gid mcp --home /var/lib/firebird-sql-mcp mcp \
 && mkdir -p /etc/firebird-sql-mcp /var/lib/firebird-sql-mcp && chown mcp:mcp /var/lib/firebird-sql-mcp
COPY --from=build /app/.venv /app/.venv
ENV PATH="/app/.venv/bin:$PATH" PYTHONUNBUFFERED=1 FIREBIRD_MCP_CONFIG=/etc/firebird-sql-mcp/config.toml
USER mcp
WORKDIR /var/lib/firebird-sql-mcp
EXPOSE 8765
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
  CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8765/health', timeout=4).status==200 else 1)"
ENTRYPOINT ["python", "-m", "firebird_sql_mcp"]
