FROM python:3.12-slim
ENV PYTHONPATH=/app/src PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app
LABEL org.opencontainers.image.source="https://github.com/rxlee123/repomemguard" \
      io.modelcontextprotocol.server.name="io.github.rxlee123/repomemguard"
# No package index needed; keep the rmg command for explicit --db overrides.
RUN useradd --create-home mcp && \
    printf '%s\n' '#!/bin/sh' 'exec python -m repomemguard "$@"' > /usr/local/bin/rmg && \
    chmod +x /usr/local/bin/rmg
COPY LICENSE ./
COPY src ./src
WORKDIR /home/mcp
USER mcp
RUN mkdir -p .rmg
CMD ["rmg", "serve"]
