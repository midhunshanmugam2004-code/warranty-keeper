# Warranty Keeper (Windows & Linux)

A simple, secure, local-first warranty vault for **Windows and Linux** powered by **Docker**. Store your bills offline on this computer, get **30-day & 7-day reminders** via **desktop notifications and email**, and export a **shareable PDF** for email or WhatsApp.

## Security Built In
- **Local-only:** bound strictly to `127.0.0.1:8000`; MongoDB has no exposed host port.
- **Passwords & recovery codes:** hashed with **Argon2**. No OTPs or SMS.
- **SMTP app password:** stored exclusively via the OS **`keyring`** (Linux SecretService / Windows Credential Manager) — never in the database, code, or logs.
- **Strict isolation:** each user sees, edits, shares, and deletes only their own items and bills.
- **Web hardening:** CSRF on every `POST`, HTTP-only `SameSite=Lax` cookies, session rotation on sign-out/password reset, rate-limiting & lockout, SSRF protection on SMTP host, magic-byte upload checks (5 MB cap), strict CSP (`script-src 'self'`), non-root container (`read_only`, `cap_drop: ALL`, `no-new-privileges`).
- **Private `.env`:** `chmod 600` on Linux, restricted `icacls` on Windows, excluded from Git and Docker build context (`.dockerignore`).

## Quick Install & Run

### Linux
```bash
./install.sh
```
*(Checks Docker, creates a secure `chmod 600 .env` if missing, builds & starts containers, adds an app-menu shortcut, and opens http://127.0.0.1:8000.)*

### Windows
Double-click **`install.bat`**.
*(Checks Docker Desktop, creates a restricted `.env` if missing, builds & starts containers, and opens http://127.0.0.1:8000.)*

### Manual Docker Commands
```bash
docker compose up --build -d    # start
docker compose logs -f          # logs
docker compose restart          # restart
docker compose down             # stop (keeps data safe)
bash scripts/backup.sh          # Linux backup (mongo + bills, chmod 600)
```

## Using the App
1. **Sign up** with an **email or mobile number** + password (no OTP/SMS).
2. **Save your one-time recovery code** shown once after signup.
3. Tick **Keep me signed in** to receive background reminders while in the tray.
4. Open **Settings** to toggle **Email** / **Desktop** reminders, add your **reminder email** (required for mobile-only accounts), save your **Gmail App Password** (in OS `keyring`), and test delivery.
5. Offline emails stay queued and retry automatically every 15 minutes until internet returns.
6. Click **Share** on any item to download a PDF with details, days left, and the bill *(tick **Include notes** only if you want notes included)*.

## Desktop Tray Companion (Native Alerts)
Run on your **Linux or Windows** desktop (outside Docker) for native OS notifications:
```bash
pip install pystray Pillow keyring pymongo pydantic-settings
python -m app.tray
```
*(Linux: install `libnotify-bin` for `notify-send`.)*

## Tests (No Real Emails Sent)
```bash
docker run --rm --user 0 -v "$PWD:/src:ro" -w /src -e PYTHONDONTWRITEBYTECODE=1 \
  warranty-keeper:local sh -c "pip install -q pytest httpx mongomock && pytest -v -o cache_dir=/tmp/.pytest_cache"
```
