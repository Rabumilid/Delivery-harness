# Delivery factory: front door (Factory contract v1) + factory agents + runtime kernel.
# Build:  docker build --platform linux/amd64 -t delivery-factory .
# Run:    docker run -e PORT=8080 -e SIMHOURS_... -p 8080:8080 delivery-factory
# All dependencies are installed at build time; at run time only the world, the model gateway,
# the git remote (and a package mirror, if the client's builder tests need one) are reached.
FROM --platform=linux/amd64 python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 \
    UV_LINK_MODE=copy UV_COMPILE_BYTECODE=1 UV_PYTHON_DOWNLOADS=never \
    SIMHOURS_WORKDIR=/work PORT=8080

RUN apt-get update && apt-get install -y --no-install-recommends git ca-certificates \
    && rm -rf /var/lib/apt/lists/* \
    && pip install --no-cache-dir uv==0.9.*

WORKDIR /app
COPY pyproject.toml uv.lock ./
# dev group included: the builder agent runs the generated pack's unit tests with pytest
RUN uv sync --frozen --no-install-project
COPY harness ./harness
COPY app ./app
COPY packs ./packs
COPY config ./config
COPY scripts ./scripts
COPY docs ./docs
COPY tests ./tests
COPY README.md ./
RUN uv sync --frozen && useradd -m -u 10001 factory && mkdir -p /work && chown -R factory /work /app

USER factory
ENV PATH="/app/.venv/bin:$PATH"
EXPOSE 8080
ENTRYPOINT ["/app/scripts/docker_entry.sh"]
