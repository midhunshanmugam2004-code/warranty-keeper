# Warranty Keeper

A simple, secure, local-first warranty web app powered by **Docker**. Store your bills inside **MongoDB**, auto-read purchase & expiry dates from uploaded bills, and get **automatic email reminders before expiry**.

## Security Built In
- **Local-only:** bound strictly to `127.0.0.1:8000`; MongoDB has no exposed host port.
- **Passwords & OTPs:** hashed with **Argon2**. Forgot-password resets use a 6-digit email OTP (expiring in 10 minutes, max 5 attempts).
- **Outgoing mail credentials:** loaded strictly from `.env` on the host (never exposed as SMTP/keyring fields in user Settings, never stored in MongoDB or logs).
- **Strict isolation:** each user sees, edits, shares, and deletes only their own items and bills.
- **Web hardening:** CSRF on every `POST`, HTTP-only `SameSite=Lax` cookies, session rotation on sign-out/password reset, rate-limiting & lockout, SSRF protection on SMTP host, magic-byte upload checks (5 MB cap), strict CSP (`script-src 'self'`), non-root container (`read_only`, `cap_drop: ALL`, `no-new-privileges`).
- **Private `.env`:** `chmod 600` on Linux, restricted `icacls` on Windows, excluded from Git and Docker build context (`.dockerignore`).

## Quick Start (Docker)
Copy `.env.example` to `.env`, set `SECRET_KEY`, `MONGO_ROOT_PASSWORD`, `MONGO_URI`, `SMTP_USER`, and `SMTP_APP_PASSWORD`, then run:
```bash
docker compose up --build -d    # start
docker compose logs -f          # logs
docker compose restart          # restart
docker compose down             # stop (keeps data safe)
bash scripts/backup.sh          # backup (mongo + legacy bills, chmod 600)
```
Open **http://127.0.0.1:8000** in your browser.

## Using the App
1. **Fresh install:** `/` opens straight to **Sign up** until the first account is created. Sign up with your **email address** + password — no recovery code needed.
2. **Forgot password:** Uses a 6-digit **email OTP** sent via the shared sender account in `.env`.
3. **Uploaded bills** (JPG/PNG/PDF, max 5 MB) are scanned locally for expiry dates and stored directly inside **MongoDB** (`bill_files` collection, with automatic fallback for any older files in `/data/uploads`). You can also tick **I don't have a file** to track dates only.
4. Tick **Keep me signed in** to stay signed in for 30 days.
5. Open **Settings** to toggle **Email** reminders, customize reminder days/timezone, or send a test email. Reminders go automatically to your login email. Outgoing email credentials live only in `.env`.
6. Offline emails stay queued and retry automatically every 15 minutes until internet returns.

## Tests (No Real Emails Sent)
```bash
docker run --rm --user 0 -v "$PWD:/src:ro" -w /src -e PYTHONDONTWRITEBYTECODE=1 \
  warranty-keeper:local sh -c "pip install -q pytest httpx mongomock && pytest -v -o cache_dir=/tmp/.pytest_cache"
```
