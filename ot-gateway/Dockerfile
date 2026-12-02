# citadel-ot-gateway — OPC UA -> MQTT gateway (PC #3 Control Room, Purdue L2-3)
# Build context = repo root:  docker build -f ot-gateway/Dockerfile -t citadel/ot-gateway:dev .
# Same pattern as simulators/Dockerfile: locked wheels-only venv, non-root, nothing downloaded at runtime.
# Base image pinned by multi-arch index digest (US-206); keep in step with simulators/Dockerfile.

ARG PYTHON_IMAGE=python:3.12.16-slim-trixie@sha256:5e2bdb1b0d542d5039cffb8181c65930093949194a65c365dfb1b0fe13a4fa5b

# --- build stage: resolve the locked dependency set into a self-contained venv --------------------
FROM ${PYTHON_IMAGE} AS build
ENV PIP_NO_CACHE_DIR=1     PIP_DISABLE_PIP_VERSION_CHECK=1
COPY constraints.txt /tmp/deps/
COPY ot-gateway/requirements.txt /tmp/deps/ot-gateway/
RUN python -m venv /opt/venv  && /opt/venv/bin/pip install --only-binary=:all: -r /tmp/deps/ot-gateway/requirements.txt

# --- runtime stage: non-root, read-only friendly (heartbeat file lives on the /tmp tmpfs) --------
FROM ${PYTHON_IMAGE} AS runtime
ARG IMAGE_SOURCE=""
ARG IMAGE_REVISION=""
LABEL org.opencontainers.image.title="citadel-ot-gateway"       org.opencontainers.image.description="OPC UA -> MQTT gateway (PC #3 Control Room, Purdue L2-3)"       org.opencontainers.image.source="${IMAGE_SOURCE}"       org.opencontainers.image.revision="${IMAGE_REVISION}"

RUN groupadd --system --gid 10001 citadel  && useradd --system --uid 10001 --gid citadel --no-create-home --shell /usr/sbin/nologin citadel

COPY --from=build /opt/venv /opt/venv
WORKDIR /app
COPY --chown=root:root ot-gateway/ot_gateway/ ./ot_gateway/
# Only the tag contract from the plant package (stdlib-only modules), not the simulator itself.
COPY --chown=root:root simulators/__init__.py simulators/citadel_reactor.py ./simulators/
COPY --chown=root:root simulators/virtual_plc/__init__.py simulators/virtual_plc/tag_map.py ./simulators/virtual_plc/
ENV PATH=/opt/venv/bin:$PATH     PYTHONUNBUFFERED=1     PYTHONDONTWRITEBYTECODE=1     HEALTH_FILE=/tmp/citadel-healthy     HEALTH_MAX_AGE_S=30

USER 10001:10001

HEALTHCHECK --interval=15s --timeout=5s --start-period=30s --retries=3   CMD ["python", "-m", "ot_gateway.healthcheck"]

CMD ["python", "-m", "ot_gateway"]
