# citadel-mosquitto - MQTT broker with its config baked in (PC #3 Control Room, Purdue L3)
# Build context = this folder:  docker build -t citadel/mosquitto:dev deploy/mosquitto
# US-406: PC #3 is deployed remotely, where a bind mount would resolve on the wrong PC. No bind mounts on OT hosts.
# Base image pinned by multi-arch index digest (US-206).
FROM eclipse-mosquitto:2.0.20@sha256:21421af7b32bf9ce508e9090c8eb13bb81f410ca778dc205506180a6f862d0eb
ARG IMAGE_SOURCE=""
ARG IMAGE_REVISION=""
LABEL org.opencontainers.image.title="citadel-mosquitto" \
      org.opencontainers.image.description="Citadel MQTT broker with baked-in config (PC #3 Control Room, Purdue L3)" \
      org.opencontainers.image.source="${IMAGE_SOURCE}" \
      org.opencontainers.image.revision="${IMAGE_REVISION}"
COPY --chmod=0644 mosquitto.conf /mosquitto/config/mosquitto.conf
