#!/usr/bin/env bash
set -euo pipefail

# Warranty Keeper — Linux Installer & Launcher (Docker, localhost-only)
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"

if [ "$(uname -s)" != "Linux" ]; then
  echo "ERROR: install.sh is for Linux only. On Windows, run install.bat." >&2
  exit 1
fi

for cmd in docker python3; do
  if ! command -v "$cmd" >/dev/null 2>&1; then
    echo "ERROR: '$cmd' is required. Please install it first." >&2
    exit 1
  fi
done

if ! docker compose version >/dev/null 2>&1; then
  echo "ERROR: Docker Compose v2 is not available." >&2
  exit 1
fi

# Create a private .env only if missing (never overwrite an existing one)
if [ ! -f .env ]; then
  echo "Creating secure .env..."
  umask 077
  SECRET_KEY="$(python3 -c 'import secrets; print(secrets.token_hex(32))')"
  MONGO_PW="$(python3 -c 'import secrets, string; a=string.ascii_letters+string.digits; print("".join(secrets.choice(a) for _ in range(32)))')"
  cat > .env <<EOF
APP_ENV=production
SECRET_KEY=${SECRET_KEY}
APP_BASE_URL=http://127.0.0.1:8000
COOKIE_SECURE=false
SESSION_MAX_AGE_SECONDS=43200
KEEP_SIGNED_IN_MAX_AGE_SECONDS=2592000

MONGO_ROOT_USER=warranty_admin
MONGO_ROOT_PASSWORD=${MONGO_PW}
MONGO_DB_NAME=warranty_keeper
MONGO_URI=mongodb://warranty_admin:${MONGO_PW}@mongodb:27017/warranty_keeper?authSource=admin

UPLOAD_DIR=/data/uploads
MAX_UPLOAD_MB=5

REMINDER_DAYS_LIST=30,7
REMINDER_RUN_HOUR=9
REMINDER_RUN_MINUTE=0
REMINDER_POLL_SECONDS=900
TZ=Asia/Kolkata

SMTP_HOST=smtp.gmail.com
SMTP_PORT=587
SMTP_USER=
SMTP_APP_PASSWORD=
SMTP_FROM_NAME=Warranty Keeper
EOF
  chmod 600 .env
fi

echo "Building and starting Warranty Keeper (Docker)..."
docker compose up --build -d

echo "Waiting for /health..."
for i in $(seq 1 20); do
  if curl -fsS http://127.0.0.1:8000/health 2>/dev/null | grep -q '"status":"ok"'; then
    break
  fi
  sleep 2
done

# Add Linux desktop launcher shortcut
if [ -d "${HOME:-}" ]; then
  DESKTOP_DIR="$HOME/.local/share/applications"
  mkdir -p "$DESKTOP_DIR"
  cat > "$DESKTOP_DIR/warranty-keeper.desktop" <<EOF
[Desktop Entry]
Type=Application
Name=Warranty Keeper
Comment=Local warranty bill vault with 30-day & 7-day reminders
Exec=xdg-open http://127.0.0.1:8000
Icon=${SCRIPT_DIR}/app/static/icon-512.png
Terminal=false
Categories=Utility;Office;
EOF
  chmod 644 "$DESKTOP_DIR/warranty-keeper.desktop" 2>/dev/null || true
fi

echo ""
echo "Warranty Keeper is running at: http://127.0.0.1:8000"
echo "  1. Sign up with email or mobile number (no OTP/SMS) and save your recovery code."
echo "  2. Open Settings to configure reminders and store your Gmail App Password in keyring."
echo "  3. For native Linux desktop alerts, install libnotify-bin and run: python3 -m app.tray"

if command -v xdg-open >/dev/null 2>&1; then
  xdg-open "http://127.0.0.1:8000" >/dev/null 2>&1 || true
fi
