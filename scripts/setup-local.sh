#!/usr/bin/env bash
set -euo pipefail

# One-command local setup for Warranty Keeper (Linux / macOS desktop or laptop).
# Usage:
#   bash scripts/setup-local.sh          # localhost only (http://127.0.0.1:8000)
#   bash scripts/setup-local.sh --lan    # also accessible to phones/tablets on same Wi-Fi

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
LAN_MODE=0

for arg in "$@"; do
  case "$arg" in
    --lan) LAN_MODE=1 ;;
    -h|--help)
      echo "Usage: bash scripts/setup-local.sh [--lan]"
      echo "  --lan   Bind on 0.0.0.0 so mobile devices on your home Wi-Fi can open & install the app."
      exit 0
      ;;
  esac
done

cd "$PROJECT_DIR"

if ! command -v docker >/dev/null 2>&1; then
  echo "ERROR: Docker is not installed. Install Docker Desktop / Docker Engine first." >&2
  exit 1
fi

if ! docker compose version >/dev/null 2>&1; then
  echo "ERROR: Docker Compose v2 is not available." >&2
  exit 1
fi

# Generate a fresh .env ONLY if one does not already exist (never overwrite user secrets).
if [ ! -f .env ]; then
  echo "Creating .env with randomly generated SECRET_KEY and MONGO_ROOT_PASSWORD..."
  umask 077
  SECRET_KEY="$(python3 -c 'import secrets; print(secrets.token_hex(32))')"
  MONGO_PW="$(python3 -c 'import secrets, string; a=string.ascii_letters+string.digits; print("".join(secrets.choice(a) for _ in range(32)))')"
  cat > .env <<EOF
APP_ENV=development
SECRET_KEY=${SECRET_KEY}
APP_BASE_URL=http://127.0.0.1:8000
APP_BIND_HOST=127.0.0.1
COOKIE_SECURE=false
SESSION_MAX_AGE_SECONDS=604800

MONGO_ROOT_USER=warranty_admin
MONGO_ROOT_PASSWORD=${MONGO_PW}
MONGO_DB_NAME=warranty_keeper
MONGO_URI=mongodb://warranty_admin:${MONGO_PW}@mongodb:27017/warranty_keeper?authSource=admin

UPLOAD_DIR=/data/uploads
MAX_UPLOAD_MB=5

OTP_EXPIRE_MINUTES=10
OTP_MAX_ATTEMPTS=5
OTP_RESEND_COOLDOWN_SECONDS=60

REMINDER_DAYS_BEFORE=7
REMINDER_DAYS_LIST=30,7
REMINDER_RUN_HOUR=9
REMINDER_RUN_MINUTE=0
TZ=Asia/Kolkata

# Optional fallback — you can also configure Gmail SMTP inside the app Settings page.
SMTP_HOST=smtp.gmail.com
SMTP_PORT=587
SMTP_USER=
SMTP_APP_PASSWORD=
SMTP_FROM_NAME=Warranty Keeper
EOF
  chmod 600 .env
fi

if [ "$LAN_MODE" -eq 1 ]; then
  export APP_BIND_HOST="0.0.0.0"
else
  export APP_BIND_HOST="${APP_BIND_HOST:-127.0.0.1}"
fi

echo "Building and starting Warranty Keeper..."
docker compose up --build -d

echo "Waiting for /health..."
for i in $(seq 1 20); do
  if curl -fsS http://127.0.0.1:8000/health 2>/dev/null | grep -q '"status":"ok"'; then
    break
  fi
  sleep 2
done

echo ""
echo "Warranty Keeper is running!"
echo "  Desktop / Laptop: http://127.0.0.1:8000"
if [ "$LAN_MODE" -eq 1 ]; then
  LAN_IP="$(hostname -I 2>/dev/null | awk '{print $1}' || true)"
  if [ -n "$LAN_IP" ]; then
    echo "  Mobile (same Wi-Fi): http://${LAN_IP}:8000"
  fi
fi
echo ""
echo "Next steps:"
echo "  1. Open the app and click Sign up (no email OTP needed — instant local account)."
echo "  2. Open Settings to enter your Gmail App Password so 30-day & 7-day reminders are sent to your login email."
echo "  3. On mobile/desktop browsers, click 'Install app' / 'Add to Home Screen' to install as an app."
