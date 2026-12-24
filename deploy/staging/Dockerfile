# The caller supplies verified official image references with immutable digests.
ARG PYTHON_IMAGE
ARG UV_IMAGE
FROM ${UV_IMAGE} AS uv_binary
FROM ${PYTHON_IMAGE}

ARG SOURCE_SHA
LABEL org.opencontainers.image.revision="${SOURCE_SHA}" \
      org.opencontainers.image.title="SIGNUM isolated local staging"
ENV UV_PYTHON_DOWNLOADS=never \
    UV_PROJECT_ENVIRONMENT=/opt/venv \
    UV_LINK_MODE=copy \
    PATH=/opt/venv/bin:$PATH \
    PYTHONPATH=/app/src \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1
WORKDIR /app
COPY --from=uv_binary /uv /usr/local/bin/uv
COPY pyproject.toml uv.lock .python-version README.md ./
COPY src/ src/

# Install only hash-locked runtime dependencies, not an unpinned project build backend.
RUN test "$(uv --version | cut -d ' ' -f 2)" = "0.10.0" && \
    python -c 'import sys; assert sys.version_info[:2] == (3, 13)' && \
    uv lock --check && \
    uv sync --locked --no-dev --no-install-project && \
    python -m signum --version && \
    mkdir /data && chown 10001:10001 /data && chmod 0700 /data

USER 10001:10001
ENTRYPOINT ["python", "-m", "signum"]
CMD ["serve"]
