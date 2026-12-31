<div align="center">

# Warranty Keeper

**Never lose a warranty claim again — built specifically for warranty expiration prevention.**

Automatically extract purchase and expiry dates from your bills, keep every warranty record safe in MongoDB, and receive automatic email reminders before coverage runs out.

![Python](https://img.shields.io/badge/Python-3.12-3776AB?logo=python&logoColor=white)
![FastAPI](https://img.shields.io/badge/FastAPI-009688?logo=fastapi&logoColor=white)
![MongoDB](https://img.shields.io/badge/MongoDB-8.0-47A248?logo=mongodb&logoColor=white)
![Docker](https://img.shields.io/badge/Docker-Compose-2496ED?logo=docker&logoColor=white)
![Kubernetes](https://img.shields.io/badge/Kubernetes-Ready-326CE5?logo=kubernetes&logoColor=white)
![CI/CD](https://img.shields.io/badge/GitHub_Actions-CI%2FCD-2088FF?logo=githubactions&logoColor=white)

![Warranty Keeper Preview](docs/preview.png)

</div>

---

## Why Warranty Keeper?

Most people only look for a bill **after** a laptop, appliance, or gadget breaks — only to discover the receipt is lost or the warranty expired last week. **Warranty Keeper** solves that single problem cleanly: it is designed specifically to **prevent missed warranty expirations** before they cost you money.

## What the Project Does

- **Auto-scans uploaded bills (OCR & PDF text):** Upload a receipt (`JPG`, `PNG`, or `PDF`, up to 5 MB) and Warranty Keeper reads the **purchase date** and **warranty expiry date** automatically using PDF text extraction and Tesseract OCR.
- **No-file tracking option:** Prefer not to upload a confidential receipt? Check **I don't have a file** and track the warranty using only the item name, purchase date, and expiry date.
- **Automatic email reminders before expiry:** A background worker checks every item against each user's configured timezone and lead days (default `30,7` days before expiry) and sends reminder emails straight to the user's **login email address**.
- **Database-backed bill storage:** Uploaded receipts are stored directly inside **MongoDB** (`bill_files` collection) so your items and files stay together in one place.
- **Simple email-only accounts:** Fresh installs open directly to **Sign up**. Log in with your email and password, edit your profile (full name, email, password), and reset forgotten passwords via a **6-digit email OTP**.
- **Clean Vault Pass dashboard:** Track active, expiring-soon, and expired warranties at a glance with animated countdown passes, custom reminder-day chips, and a fully responsive layout.

## Key Advantages

| Without Warranty Keeper | With Warranty Keeper |
| --- | --- |
| Paper receipts fade or get lost | Bills are stored digitally in MongoDB |
| Manually typing dates for every purchase | Dates auto-extracted from PDFs & images |
| Forgetting when coverage ends | Automatic email reminders sent before expiry |
| Complicated mail setup per user | One shared sender in `.env` emails every logged-in user |
| Messy spreadsheets or scattered folders | Single responsive web dashboard |
| Losing access when a password is forgotten | Quick 6-digit email OTP password reset |

## How It Works

```mermaid
flowchart LR
    A[Upload Bill or Enter Dates] --> B[Auto-Scan Purchase & Expiry Date]
    B --> C[(Save Item & File in MongoDB)]
    C --> D[Background Worker Checks Expiry]
    D --> E[Email Reminder Sent to Login Email]
```

1. **Sign up** with your email address and password (no recovery code required).
2. **Add a warranty** by uploading a PDF/image bill — or check **I don't have a file** to enter dates manually.
3. **Verify the extracted dates** and save the item to MongoDB.
4. **Receive automatic reminders** at your login email before the warranty expires. Offline emails stay queued and retry automatically every 15 minutes.

---

## Quick Start (Docker)

### Prerequisites
- [Docker](https://docs.docker.com/get-docker/) and Docker Compose installed.

### 1. Clone the repository
```bash
git clone https://github.com/midhunshanmugam2004-code/warranty-keeper.git
cd warranty-keeper
```

### 2. Configure your environment file
```bash
cp .env.example .env
```
Open `.env` and fill in your values (especially `SECRET_KEY`, `MONGO_ROOT_PASSWORD`, `MONGO_URI`, `SMTP_USER`, and `SMTP_APP_PASSWORD`).

> **Tip (Gmail App Password):** To send real email reminders and OTPs, enable **2-Step Verification** on the sender Google account, create a 16-character **App Password**, and paste it into `SMTP_APP_PASSWORD`.

### 3. Start the application
```bash
docker compose up --build -d
```
Open **http://127.0.0.1:8000** in your browser.

### Useful Docker Commands
```bash
docker compose ps               # check running containers
docker compose logs -f          # view live logs
docker compose restart          # restart services
docker compose down             # stop containers (keeps MongoDB volume safe)
bash scripts/backup.sh          # back up MongoDB data
```

---

## Environment Variables

Copy [`.env.example`](.env.example) to `.env`. Never commit `.env` or `k8s/secret.yaml` to Git (both are already in `.gitignore`).

| Variable | Default / Example | Purpose |
| --- | --- | --- |
| `APP_ENV` | `production` | Runtime mode (`production` enforces a strong `SECRET_KEY`). |
| `SECRET_KEY` | `replace-with-a-64-char-random-hex-string` | Signing key for sessions and CSRF tokens (minimum 32 chars in production). |
| `APP_BASE_URL` | `http://127.0.0.1:8000` | Public or local base URL of the web app. |
| `COOKIE_SECURE` | `false` | Set `true` when serving over HTTPS (e.g., behind a domain/tunnel). |
| `SESSION_MAX_AGE_SECONDS` | `43200` | Standard session duration (12 hours). |
| `KEEP_SIGNED_IN_MAX_AGE_SECONDS` | `2592000` | "Keep me signed in" session duration (30 days). |
| `MONGO_ROOT_USER` | `warranty_admin` | MongoDB root username. |
| `MONGO_ROOT_PASSWORD` | `replace-with-a-strong-password` | MongoDB root password. |
| `MONGO_DB_NAME` | `warranty_keeper` | MongoDB database name. |
| `MONGO_URI` | `mongodb://warranty_admin:<password>@mongodb:27017/warranty_keeper?authSource=admin` | Connection string used by the web app and worker. |
| `UPLOAD_DIR` | `/data/uploads` | Legacy fallback folder for older uploaded bills. |
| `MAX_UPLOAD_MB` | `5` | Maximum allowed bill upload size (MB). |
| `REMINDER_DAYS_LIST` | `30,7` | Default comma-separated lead days before expiry for new accounts (customizable in **Settings**). |
| `REMINDER_POLL_SECONDS` | `900` | How often the worker checks and retries pending emails (seconds; 900 = 15 min). |
| `TZ` | `Asia/Kolkata` | Default timezone for date calculations. |
| `SMTP_HOST` | `smtp.gmail.com` | Shared outgoing mail server host. |
| `SMTP_PORT` | `587` | Outgoing mail server port (TLS). |
| `SMTP_USER` | *(your sender email)* | Shared sender email address used to deliver alerts & OTPs. |
| `SMTP_APP_PASSWORD` | *(16-char app password)* | App password for `SMTP_USER`. |
| `SMTP_FROM_NAME` | `Warranty Keeper` | Display name shown on outgoing emails. |

---

## Kubernetes Deployment

All Kubernetes manifests live in [`k8s/`](k8s/).

```bash
# 1. Create your real secret manifest from the safe template (gitignored)
cp k8s/secret.example.yaml k8s/secret.yaml
# Edit k8s/secret.yaml with your real values

# 2. Validate manifests
kubectl kustomize k8s/

# 3. Apply namespace, secret, MongoDB, web app, and worker
kubectl apply -f k8s/namespace.yaml
kubectl apply -f k8s/secret.yaml
kubectl apply -k k8s/
```

---

## CI/CD Pipeline

The GitHub Actions workflow in [`.github/workflows/ci-cd.yml`](.github/workflows/ci-cd.yml) runs automatically on pushes and pull requests to `main`:

| Job | Runner | What It Does |
| --- | --- | --- |
| `test` | `ubuntu-latest` | Installs Python 3.12 + OCR tools, checks syntax, and runs `pytest -v`. |
| `validate-k8s` | `ubuntu-latest` | Installs `kubectl` and validates manifests with `kubectl kustomize k8s/`. |
| `build-and-push` | `ubuntu-latest` | Builds the Docker image and pushes it to GitHub Container Registry (GHCR) on pushes to `main`. |
| `deploy-local` | `self-hosted` | Rebuilds and restarts the local Docker Compose stack and verifies `/health`. |

---

## Running Tests

Tests run cleanly inside Docker without sending any real emails:

```bash
docker run --rm --user 0 -v "$PWD:/src:ro" -w /src -e PYTHONDONTWRITEBYTECODE=1 \
  warranty-keeper:local sh -c "pip install -q pytest httpx mongomock && pytest -v -o cache_dir=/tmp/.pytest_cache"
```

---

## Project Structure

```text
warranty-keeper/
├── app/
│   ├── routes/           # Auth, dashboard/items, profile, and settings routes
│   ├── static/           # Vault Pass CSS, client JS, icons, and service worker
│   ├── templates/        # Jinja2 HTML pages and delete confirmation modal
│   ├── bill_reader.py    # Automatic PDF text & OCR date extraction
│   ├── config.py         # Environment variable configuration
│   ├── db.py             # MongoDB connection & indexes
│   ├── email_service.py  # Reminder & OTP email delivery
│   ├── security.py       # Password/OTP hashing & CSRF helpers
│   └── worker.py         # Background email reminder worker
├── k8s/                  # Kubernetes manifests + secret.example.yaml
├── .github/workflows/    # GitHub Actions CI/CD workflow
├── scripts/              # MongoDB backup helper
├── tests/                # Pytest suite
├── Dockerfile
├── docker-compose.yml
├── .env.example
└── README.md
```
