# Optional: a custom sandbox image instead of the default image plus snapshot.
# Build for linux/amd64, push to a registry, then import it into your sandbox group:
#
#   docker build --platform linux/amd64 -t ghcr.io/<you>/openhands-sandbox:1.64.1 sandbox/
#   docker push ghcr.io/<you>/openhands-sandbox:1.64.1
#   render sandbox-groups images import ghcr.io/<you>/openhands-sandbox:1.64.1 \
#     --name openhands-sandbox --wait
#
# Then set SANDBOX_IMAGE=openhands-sandbox on the workflow service.
# Render ignores USER, ENTRYPOINT and CMD; commands run as root from WORKDIR.
FROM python:3.12-slim-bookworm

RUN apt-get update \
 && apt-get install -y --no-install-recommends git tmux ca-certificates curl \
 && rm -rf /var/lib/apt/lists/*

COPY requirements.txt /opt/openhands-setup/requirements.txt
RUN python -m venv /opt/openhands \
 && /opt/openhands/bin/pip install --no-cache-dir -r /opt/openhands-setup/requirements.txt

RUN git config --system user.name "OpenHands on Render" \
 && git config --system user.email "openhands@users.noreply.github.com" \
 && mkdir -p /workspace/out

ENV OPENHANDS_SUPPRESS_BANNER=1
WORKDIR /workspace
