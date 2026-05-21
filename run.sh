#!/bin/bash
# Entry point for launchd — locates uv and runs the sync script.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"

# Search common uv install locations
for UV in \
    "$HOME/.local/bin/uv" \
    "$HOME/.platformio/penv/bin/uv" \
    "/opt/homebrew/bin/uv" \
    "$(command -v uv 2>/dev/null || true)"
do
    [ -x "$UV" ] && break
done

if [ ! -x "$UV" ]; then
    echo "ERROR: uv not found. Install it: curl -LsSf https://astral.sh/uv/install.sh | sh" >&2
    exit 1
fi

exec "$UV" run "$SCRIPT_DIR/sync_to_safari.py"
