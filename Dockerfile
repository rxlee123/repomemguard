FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app
LABEL org.opencontainers.image.source="https://github.com/rxlee123/repomemguard" \
      io.modelcontextprotocol.server.name="io.github.rxlee123/repomemguard"
COPY pyproject.toml README.md LICENSE ./
COPY src ./src
RUN pip install --no-cache-dir . && useradd --create-home mcp
WORKDIR /home/mcp
USER mcp
RUN mkdir -p .rmg
CMD ["rmg", "serve"]
