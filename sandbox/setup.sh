#!/usr/bin/env bash
# Builds the OpenHands environment inside a Render Sandbox. Runs once; the
# workflow then snapshots the sandbox, and every agent run starts from that
# snapshot. Also usable by hand:
#   render sandboxes create --wait ...; copy this dir in; bash setup.sh
set -euo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
VENV=/opt/openhands
PYTHON_VERSION=3.12

# git and tmux: the agent clones and diffs with git, and OpenHands' terminal
# tool uses tmux when it's there (it falls back to plain subprocesses if not).
if ! command -v git >/dev/null || ! command -v tmux >/dev/null; then
  export DEBIAN_FRONTEND=noninteractive
  apt-get update -qq
  apt-get install -y -qq --no-install-recommends git tmux ca-certificates curl >/dev/null
fi

# The OpenHands SDK needs Python 3.12+. The default image is Debian 12, whose
# python3 is 3.11, so install a standalone 3.12 with uv.
if ! command -v uv >/dev/null; then
  curl -LsSf https://astral.sh/uv/install.sh | env UV_INSTALL_DIR=/usr/local/bin sh
fi
export UV_PYTHON_INSTALL_DIR=/opt/python
uv python install "$PYTHON_VERSION"
# Also expose it as python3.12 for the agent and for verify commands.
ln -sf "$(uv python find "$PYTHON_VERSION")" /usr/local/bin/python3.12
uv venv --python "$PYTHON_VERSION" "$VENV"
uv pip install --python "$VENV/bin/python" --quiet -r "$HERE/requirements.txt"

mkdir -p /workspace/out
git config --system user.name "OpenHands on Render"
git config --system user.email "openhands@users.noreply.github.com"
git config --system init.defaultBranch main

"$VENV/bin/python" -c "import openhands.sdk, openhands.tools; print('openhands ready')"
