#!/usr/bin/env bash
set -euo pipefail

export OPENMESSAGES_PORT="${OPENMESSAGES_PORT:-7008}"
export OPENMESSAGES_DATA_DIR="${OPENMESSAGES_DATA_DIR:-$HOME/.local/share/openmessage}"
OPENMESSAGE_BIN="${OPENMESSAGE_BIN:-openmessage}"

if [ $# -eq 0 ]; then
  exec "$OPENMESSAGE_BIN" serve --web --mcp-sse
fi
exec "$OPENMESSAGE_BIN" serve "$@"
