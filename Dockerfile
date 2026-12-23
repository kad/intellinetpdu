# syntax=docker/dockerfile:1
FROM ghcr.io/astral-sh/uv:0.14.0@sha256:63f073253f2826c7776cfd6072c08003422c4ada0ed87c7edc734ad2358f2c7f AS uv

FROM docker.io/library/python:3.15-slim@sha256:0f67aa500f18586fe4e9bb124c4431661e28e5254fddab76027fc8b8fc751b8a AS build
COPY --from=uv /uv /usr/local/bin/uv
ENV UV_PROJECT_ENVIRONMENT=/opt/intellinetpdu UV_PYTHON_DOWNLOADS=never UV_LINK_MODE=copy
WORKDIR /src
# Dependencies first, so a source change does not download them again.
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project
COPY README.md LICENSE ./
COPY src ./src
RUN uv sync --frozen --no-dev --no-editable --compile-bytecode

FROM docker.io/library/python:3.15-slim@sha256:0f67aa500f18586fe4e9bb124c4431661e28e5254fddab76027fc8b8fc751b8a
COPY --from=build /opt/intellinetpdu /opt/intellinetpdu
ENV PATH=/opt/intellinetpdu/bin:$PATH PYTHONUNBUFFERED=1
LABEL org.opencontainers.image.licenses="MIT"
# The mount point for the config file, so a bind mount never has to create it.
RUN mkdir -p /etc/intellinetpdu
USER 10001:10001
EXPOSE 16368
# Bypasses HTTP_PROXY: the check is for this container only.
HEALTHCHECK --interval=30s --timeout=10s --start-period=15s CMD ["python", "-c", "import urllib.request as u; u.build_opener(u.ProxyHandler({})).open('http://127.0.0.1:16368/health', timeout=5)"]
ENTRYPOINT ["intellinetpdu"]
CMD ["export", "--config", "/etc/intellinetpdu/pdus.toml", "--listen", "0.0.0.0:16368"]
