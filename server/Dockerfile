# The Seed server image: seed-server (MCP over HTTP) and the SDK packages it uses, built from this repository.
#
#   docker build -f server/Dockerfile -t the-seed/seed-server:0.2.0 .          (from the repository root)
#
# The base is pinned by the digest of the multi-platform index of python:3.11-slim (amd64 and arm64 alike). Our own
# code comes from the build context only (server/Dockerfile.dockerignore lets in nothing else). From PyPI come only
# the build backend (server/requirements-build.txt) and PyYAML, markdown-it-py and mdurl (server/requirements.txt), each pinned by version and
# SHA-256 and fetched with pip --require-hashes: the packages are built without build isolation, so nothing else is
# fetched for them, and the image installs from those wheels alone (--no-index). compose.yaml never pulls the image
# either (pull_policy: never): the run scripts build it from this checkout. The server runs as an unprivileged user,
# the root file system can be read only, and the health check asks /health, which is ok only while the mounted pack
# root audits cleanly: it asks the server itself on the container's loopback (http.client), never through a proxy the
# container's environment names (docker passes its client's proxy settings on), which could answer for a server that
# is down or hide one that is healthy.

FROM python:3.11-slim@sha256:7032841967d07aa3353905945dc186901c89b6b319c61425f4439f677a4a8a34 AS build
ENV PIP_DISABLE_PIP_VERSION_CHECK=1 PIP_NO_CACHE_DIR=1 PYTHONDONTWRITEBYTECODE=1
WORKDIR /build
COPY sdk/python/theseed-core/ sdk/python/theseed-core/
COPY sdk/python/theseed-fs/ sdk/python/theseed-fs/
COPY sdk/python/theseed-pack/ sdk/python/theseed-pack/
COPY sdk/python/theseed-world/ sdk/python/theseed-world/
COPY sdk/python/theseed-llm/ sdk/python/theseed-llm/
COPY sdk/python/theseed-memory/ sdk/python/theseed-memory/
COPY sdk/python/theseed-session/ sdk/python/theseed-session/
COPY sdk/python/theseed-nexus/ sdk/python/theseed-nexus/
COPY sdk/python/theseed-mcp/ sdk/python/theseed-mcp/
COPY server/seed-server/ server/seed-server/
COPY server/requirements-build.txt server/requirements.txt server/
RUN python -m pip install --require-hashes --no-deps --root-user-action=ignore -r server/requirements-build.txt \
 && python -m pip wheel --no-deps --no-build-isolation --wheel-dir /wheels \
        sdk/python/theseed-core sdk/python/theseed-fs sdk/python/theseed-pack sdk/python/theseed-world \
        sdk/python/theseed-llm sdk/python/theseed-memory sdk/python/theseed-session sdk/python/theseed-nexus \
        sdk/python/theseed-mcp server/seed-server \
 && python -m pip download --require-hashes --no-deps --only-binary=:all: --dest /wheels -r server/requirements.txt
# The checkout the MCP tools serve templates and specs from: those files of the repository and nothing else.
COPY templates/ /checkout/templates/
COPY kernel/KERNEL_SPEC.md kernel/world-pack.schema.yaml kernel/sensory-bus.schema.yaml \
     kernel/combat-physics.schema.yaml /checkout/kernel/
COPY kernel/runtime/README.md /checkout/kernel/runtime/
COPY systems/CORE_MECHANICS_SPEC.md /checkout/systems/
COPY nexus/NEXUS_PROTOCOL.md /checkout/nexus/
COPY AI_COLLABORATION.md LICENSE /checkout/

FROM python:3.11-slim@sha256:7032841967d07aa3353905945dc186901c89b6b319c61425f4439f677a4a8a34
LABEL org.opencontainers.image.title="seed-server" \
      org.opencontainers.image.description="The Seed server: MCP over HTTP for one trusted world-pack root" \
      org.opencontainers.image.version="0.2.0" \
      org.opencontainers.image.licenses="MIT"
ENV PIP_DISABLE_PIP_VERSION_CHECK=1 PIP_NO_CACHE_DIR=1 PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
RUN --mount=type=bind,from=build,source=/wheels,target=/wheels \
    python -m pip install --root-user-action=ignore --no-index --find-links /wheels seed-server \
 && groupadd --gid 10001 seed \
 && useradd --uid 10001 --gid seed --no-create-home --home-dir /nonexistent --shell /usr/sbin/nologin seed
COPY --from=build /checkout/ /opt/the-seed/checkout/
USER 10001:10001
EXPOSE 8765
HEALTHCHECK --interval=30s --timeout=10s --start-period=15s --retries=3 \
    CMD ["python", "-c", "import http.client, sys\ntry:\n    connection = http.client.HTTPConnection('127.0.0.1', 8765, timeout=8)\n    connection.request('GET', '/health')\n    answer = connection.getresponse()\n    ok = answer.status == 200 and answer.read() == b'ok\\n'\nexcept Exception:\n    ok = False\nsys.exit(0 if ok else 1)"]
ENTRYPOINT ["seed-server", "--host", "0.0.0.0", "--port", "8765", "--root", "/packs", "--data", "/data", \
            "--config-dir", "/config", "--checkout", "/opt/the-seed/checkout"]
