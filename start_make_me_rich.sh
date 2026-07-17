#!/usr/bin/env sh
set -eu

ROOT_DIR=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
cd "$ROOT_DIR"

MMR_HOST=${MMR_HOST:-127.0.0.1}
MMR_PORT=${MMR_PORT:-8765}
VENV_PYTHON="$ROOT_DIR/.venv/bin/python"

if [ ! -x "$VENV_PYTHON" ]; then
  PYTHON_BIN=${PYTHON:-python3}
  if ! command -v "$PYTHON_BIN" >/dev/null 2>&1; then
    echo "Python executable was not found. Install Python 3.11 or newer." >&2
    exit 1
  fi
  if ! "$PYTHON_BIN" -c 'import sys; raise SystemExit(sys.version_info < (3, 11))'; then
    echo "Python 3.11 or newer is required." >&2
    exit 1
  fi

  echo "Creating .venv virtual environment."
  "$PYTHON_BIN" -m venv "$ROOT_DIR/.venv"
fi

export PYTHONPATH="$ROOT_DIR/src${PYTHONPATH:+:$PYTHONPATH}"

"$VENV_PYTHON" scripts/open_dashboard.py "$MMR_HOST" "$MMR_PORT" &
OPENER_PID=$!

cleanup() {
  if kill -0 "$OPENER_PID" 2>/dev/null; then
    kill "$OPENER_PID" 2>/dev/null || true
  fi
}
trap cleanup EXIT HUP INT TERM

echo
echo "Starting Make Me Rich."
echo "Dashboard and automated order worker start together in this one program."
echo "If the browser does not open automatically, open this URL:"
echo "http://$MMR_HOST:$MMR_PORT/"
echo
echo "Press Ctrl+C to stop dashboard, order monitoring, and automation."
echo

"$VENV_PYTHON" scripts/kis_check.py run --host "$MMR_HOST" --port "$MMR_PORT"
