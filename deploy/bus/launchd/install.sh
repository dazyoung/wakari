#!/bin/sh
# Installs the Wakari bus as a per-user launchd agent on macOS.
# Requires: brew install nats-server   (and deploy/bus/auth.conf filled in)
set -eu

HERE="$(cd "$(dirname "$0")" && pwd)"
BUS_DIR="$(cd "$HERE/.." && pwd)"
NATS_SERVER="$(command -v nats-server || true)"
[ -n "$NATS_SERVER" ] || { echo "nats-server not found. Try: brew install nats-server" >&2; exit 1; }
[ -f "$BUS_DIR/auth.conf" ] || { echo "Missing $BUS_DIR/auth.conf (copy auth.example.conf and edit it)." >&2; exit 1; }

SUPPORT="$HOME/Library/Application Support/Wakari"
STORE="$SUPPORT/nats"
LOGS="$HOME/Library/Logs/Wakari"
PLIST="$HOME/Library/LaunchAgents/wakari.nats-server.plist"
mkdir -p "$STORE" "$LOGS" "$HOME/Library/LaunchAgents"
chmod 600 "$BUS_DIR/auth.conf"

sed -e "s|__NATS_SERVER__|$NATS_SERVER|" \
    -e "s|__CONF__|$BUS_DIR/nats-server.conf|" \
    -e "s|__STORE__|$STORE|" \
    -e "s|__LOGS__|$LOGS|" \
    "$HERE/wakari.nats-server.plist.template" > "$PLIST"

launchctl bootout "gui/$(id -u)" "$PLIST" 2>/dev/null || true
launchctl bootstrap "gui/$(id -u)" "$PLIST"
echo "Wakari bus started. Logs: $LOGS/nats-server.log"
