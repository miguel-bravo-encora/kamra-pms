FROM ghcr.io/astral-sh/uv:python3.12-bookworm-slim

WORKDIR /app
COPY pyproject.toml ./
RUN uv sync --no-dev

COPY src ./src
EXPOSE 8000

CMD ["uv", "run", "--project", "/app", "python", "src/server.py"]
