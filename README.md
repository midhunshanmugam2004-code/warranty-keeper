# Warranty Keeper

A local-first web & installable PWA application that stores your product warranties and bills (JPG, PNG, PDF) on **this computer**, works **offline** for everything except sending email, and sends **30-day & 7-day expiry reminders** via **desktop notifications (Linux & Windows)** and **SMTP email**.

Runs purely with **Docker Compose** (no cloud, no CI/CD, no Kubernetes).

## Key Features

- **Local Accounts (No OTP / SMS):**
  - Sign up and sign in with **an email address OR a mobile number**, plus a password (hashed with **Argon2**).
  - Receive a **one-time recovery code** at sign-up (`XXXX-XXXX-XXXX-XXXX`, Argon2-hashed) for resetting a forgotten password. Using it issues a new recovery code and signs out old sessions.
  - Each user sees **only their own** items and bills.
  - **"Keep me signed in"** (30-day persistent cookie + tray reminder support) and **"Sign out"**.
- **30-Day & 7-Day Reminders (Email + Desktop, Tracked Separately):**
  - Sends **both** desktop notifications (Linux `notify-send` / Windows PowerShell toast) and email reminders at **30 days** and **7 days** before expiry.
  - Tracks `email` and `desktop` separately per item and per window so each is sent **once**.
  - Turn each channel on/off and set the reminder email address inside **Settings** (mobile-only signups must add a reminder email there to receive emails).
  - Default SMTP is Gmail (`smtp.gmail.com:587` STARTTLS) with an App Password stored exclusively via **`keyring`** (never in the database, source code, or logs).
  - Includes **Send test email** and **Test desktop alert** buttons.
  - **Offline retry:** if there is no internet, waiting emails stay queued and retry automatically every 15 minutes until sent.
  - **System tray app** (`python -m app.tray`) delivers desktop notifications while minimized in the tray for users who chose **Keep me signed in**.
- **Share Warranty PDF:**
  - Click **Share** on any item to download a single PDF with item details, days left, and the attached bill — ready to send via email or WhatsApp.
  - **Notes are left out by default** unless you tick **Include notes**.

## Quick Local Setup (Docker)

### Linux / macOS
```bash
./install.sh         # localhost only (http://127.0.0.1:8000) + Linux app launcher
./install.sh --lan   # also allow phones/tablets on your home Wi-Fi (PWA install)
```

### Windows
Double-click **`install.bat`** *(or run `install.bat --lan` for home Wi-Fi mobile access)*.

### Manual Docker Compose
```bash
docker compose up --build -d
docker compose ps
curl http://127.0.0.1:8000/health
```
Open **http://127.0.0.1:8000**.

## System Tray Companion (Desktop Notifications)
Docker containers cannot draw native OS popups/tray icons directly, so run the lightweight tray companion on your Linux or Windows desktop for native desktop notifications:
```bash
pip install pystray Pillow keyring pymongo pydantic-settings
python -m app.tray
```
On Linux, install `libnotify-bin` so `notify-send` is available.

## Backups
```bash
bash scripts/backup.sh
```
Writes `mongo_*.archive.gz` and `bills_*.tar.gz` (`chmod 600`) to `./backups/` (`chmod 700`) and prunes backups older than 14 days.

## Running Tests (No Real Emails Sent)
```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements-dev.txt
.venv/bin/pytest -v
```

## Notes
- **`.env`:** Never commit `.env`. `install.sh` / `install.bat` create a random `.env` only when one does not already exist.
- **Mobile PWA:** Open `http://<laptop-ip>:8000` (with `--lan`) on Android/iOS and tap **Install app** / **Add to Home Screen**.
