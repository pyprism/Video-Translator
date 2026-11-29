#!/usr/bin/env bash
# Run Video Translator. Settings come from .env (see .env_example); real env vars override it.
set -euo pipefail
cd "$(dirname "$0")"

command -v ffmpeg >/dev/null || { echo "ffmpeg not found (brew install ffmpeg)"; exit 1; }
command -v ffprobe >/dev/null || { echo "ffprobe not found (brew install ffmpeg)"; exit 1; }

if [ ! -d .venv ]; then
  PY=""
  for c in python3.15 python3.14 python3.13 python3.12 python3.11 python3; do
    command -v "$c" >/dev/null || continue
    "$c" -c 'import sys; sys.exit(not (3, 11) <= sys.version_info[:2] <= (3, 15))' && { PY="$c"; break; }
  done
  [ -n "$PY" ] || { echo "Python 3.11 to 3.15 not found"; exit 1; }
  echo "Creating .venv with $PY"
  "$PY" -m venv .venv
fi

# reinstall deps only when requirements.txt changes
STAMP=.venv/.requirements.stamp
if [ ! -f "$STAMP" ] || ! cmp -s requirements.txt "$STAMP"; then
  echo "Installing dependencies"
  .venv/bin/pip install -q -r requirements.txt
  cp requirements.txt "$STAMP"
fi

if [ ! -f .env ] && [ -z "${ADMIN_PASSWORD:-}" ]; then
  echo "Create .env first: cp .env_example .env  (then set ADMIN_PASSWORD)"; exit 1
fi

exec .venv/bin/python -m app
