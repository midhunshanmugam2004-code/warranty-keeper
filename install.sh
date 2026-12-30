#!/usr/bin/env bash
set -euo pipefail

# Warranty Keeper — One-click installer & launcher for Linux / macOS
# Usage:
#   ./install.sh          # Localhost only (http://127.0.0.1:8000)
#   ./install.sh --lan    # Also accessible to phones/tablets on your home Wi-Fi

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"

# Run the Docker Compose local setup (never overwrites an existing .env)
bash "$SCRIPT_DIR/scripts/setup-local.sh" "$@"

# Install a desktop app menu entry on Linux so Warranty Keeper appears in your launcher
if [ "$(uname -s)" = "Linux" ] && [ -d "${HOME:-}" ]; then
  DESKTOP_DIR="$HOME/.local/share/applications"
  mkdir -p "$DESKTOP_DIR"
  cat > "$DESKTOP_DIR/warranty-keeper.desktop" <<EOF
[Desktop Entry]
Type=Application
Name=Warranty Keeper
Comment=Local warranty bill vault with 30-day & 7-day email reminders
Exec=xdg-open http://127.0.0.1:8000
Icon=${SCRIPT_DIR}/app/static/icon-512.png
Terminal=false
Categories=Utility;Office;
EOF
  chmod 644 "$DESKTOP_DIR/warranty-keeper.desktop" 2>/dev/null || true
  echo "  Launcher added: $DESKTOP_DIR/warranty-keeper.desktop"
fi

# Open in the default browser if available
URL="http://127.0.0.1:8000"
if command -v xdg-open >/dev/null 2>&1; then
  xdg-open "$URL" >/dev/null 2>&1 || true
elif command -v open >/dev/null 2>&1; then
  open "$URL" >/dev/null 2>&1 || true
fi
