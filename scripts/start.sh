#!/usr/bin/env bash
#
# Start the Land.com MCP server.
#   - creates/activates a virtualenv (.venv)
#   - installs dependencies when requirements.txt changes
#   - copies .env from .env.example on first run
#   - runs the server, teeing diagnostic logs to logs/start.log
#
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT_DIR="$(cd "${SCRIPT_DIR}/.." && pwd)"
cd "${ROOT_DIR}"

VENV_DIR=".venv"
mkdir -p logs

# 1. Virtualenv
if [ ! -d "${VENV_DIR}" ]; then
    echo "[start] Creating virtualenv in ${VENV_DIR}"
    python3 -m venv "${VENV_DIR}"
fi
# shellcheck disable=SC1091
source "${VENV_DIR}/bin/activate"

# 2. Dependencies (only when requirements.txt is newer than the stamp)
STAMP="${VENV_DIR}/.requirements.stamp"
if [ ! -f "${STAMP}" ] || [ requirements.txt -nt "${STAMP}" ]; then
    echo "[start] Installing dependencies"
    pip install --upgrade pip >/dev/null
    pip install -r requirements.txt
    touch "${STAMP}"
else
    echo "[start] Dependencies up to date"
fi

# 3. Environment
if [ ! -f ".env" ]; then
    echo "[start] No .env found; copying from .env.example"
    cp .env.example .env
    echo "[start] (Optional) edit .env, then re-run. Free defaults work as-is."
fi

# 4. Run. The MCP server speaks JSON-RPC over stdout, so logs go to stderr;
#    we tee stderr to the log file.
echo "[start] Starting MCP server (logging to logs/start.log)"
exec python run_server.py 2> >(tee -a "logs/start.log" >&2)
