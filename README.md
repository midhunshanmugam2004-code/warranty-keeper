# Warranty Keeper

A local-first web & installable PWA application that tracks product warranties, stores uploaded bills (JPG, PNG, PDF) on your device, and emails you **30 days and 7 days before expiry** using Gmail SMTP (configured right inside the **Settings** page or `.env`). No AWS or cloud storage.

## Quick Local Setup (Desktop, Laptop & Mobile)

### Linux / macOS
```bash
./install.sh         # localhost only (http://127.0.0.1:8000) + Linux app launcher
./install.sh --lan   # also allow phones/tablets on your home Wi-Fi
```

### Windows
Double-click **`install.bat`** *(or run `install.bat --lan` in Command Prompt for mobile access on home Wi-Fi)*.

- **Instant local account:** Click **Sign up** and start immediately — no email verification OTP needed.
- **30-day & 7-day reminders:** Open **Settings** after logging in to enter your Gmail App Password (encrypted locally) and send a test email to your login address.
- **Mobile install (Android / iOS):** Open the printed Wi-Fi URL (`http://<laptop-ip>:8000`) on your phone browser and tap **Install app** / **Add to Home Screen**.

---

## Stack

- **Web & Templates:** Python 3.12, FastAPI, Uvicorn, Jinja2 HTML/CSS
- **Security:** Argon2id (`pwdlib[argon2]`), signed HTTP-only cookies (`itsdangerous`), CSRF tokens, HMAC-hashed 6-digit OTPs with 10-minute expiry and 5-attempt limit
- **Database:** MongoDB Community (`mongo:8.0`) via PyMongo (private Docker network only)
- **Worker:** Python daily reminder scheduler with startup catch-up
- **Email:** Gmail SMTP (`smtp.gmail.com:587` STARTTLS) with an App Password
- **Containers & Volumes:** Docker Compose (`web`, `worker`, `mongodb` + persistent `mongo_data` and `bills_data` volumes)
- **Testing & CI/CD:** `pytest` + `mongomock`, GitHub Actions workflow on a self-hosted laptop runner

---

## Architecture Diagram

```mermaid
flowchart LR
    Browser["Browser (http://127.0.0.1:8000)"]
    Gmail["Gmail SMTP (smtp.gmail.com:587)"]
    Backup["scripts/backup.sh -> ./backups/"]
    GH["GitHub Private Repo (Actions)"]
    Runner["Self-Hosted Runner (Laptop)"]

    subgraph DockerHost["Docker Compose (private network: internal)"]
        Web["wk_web (FastAPI + Uvicorn + Jinja2)"]
        Worker["wk_worker (Daily + Startup Catch-up)"]
        Mongo["wk_mongodb (MongoDB 8.0, no host port)"]
        BillsVol[("bills_data volume (/data/uploads)")]
        MongoVol[("mongo_data volume (/data/db)")]
    end

    Browser -->|"HTTP (127.0.0.1:8000)"| Web
    Web -->|"TCP mongodb:27017"| Mongo
    Web -->|"Save / serve random filenames"| BillsVol
    Web -->|"OTP verification email"| Gmail
    Worker -->|"Poll due warranties & mark sent"| Mongo
    Worker -->|"7-day reminder email"| Gmail
    Mongo --- MongoVol
    Backup -->|"mongodump"| Mongo
    Backup -->|"tar.gz (read-only)"| BillsVol
    GH -->|"push to main"| Runner
    Runner -->|"pytest, docker compose build/up, /health"| DockerHost
```

---

## How Requests & Emails Flow

### 1. Browser → Web → Database
1. Your browser sends an HTTP request to `http://127.0.0.1:8000` (bound to localhost only).
2. Docker forwards port `8000` to `wk_web` (Uvicorn running FastAPI).
3. FastAPI validates the signed HTTP-only session cookie (`wk_session`) and, on every `POST`, checks that the hidden form `csrf_token` matches the signed HTTP-only `wk_csrf` cookie.
4. For uploads, FastAPI checks the extension, enforces the **5 MB** limit, verifies the file signature (magic bytes for JPG/PNG/PDF), and writes the file with a random UUID filename into the persistent `bills_data` volume (`/data/uploads`).
5. FastAPI talks to `wk_mongodb` over the private Docker `internal` network (`mongodb:27017`). MongoDB has **no `ports:` mapping**, so nothing outside Docker can reach it.
6. Queries for viewing, serving bills, and deleting always filter by both `_id` and `user_id`, so each user sees only their own items and bills.

### 2. Worker → Email (Gmail SMTP)
1. When `wk_worker` starts, it **immediately** runs `run_reminder_job()` to catch up on any warranty reminders missed while your laptop was off.
2. It finds items where `expiry_date <= today + 7 days` and `reminder_sent == False`, and atomically claims each one with `find_one_and_update` (`reminder_status: "sending"`) so a restart cannot double-send.
3. For each claimed item whose owner is verified, it connects to `smtp.gmail.com:587`, upgrades with `STARTTLS`, logs in with `SMTP_USER` and `SMTP_APP_PASSWORD`, and sends the reminder email.
4. On success it sets `reminder_sent: True`, `reminder_status: "sent"`, and `reminder_sent_at`. On SMTP failure it sets `reminder_status: "failed"` so the next run retries it.
5. After the startup catch-up, it sleeps until `REMINDER_RUN_HOUR:REMINDER_RUN_MINUTE` (default `09:00` in `TZ`, default `Asia/Kolkata`) and repeats every day.

---

## Step-by-Step: How to Run the Project

### 1. Go to the project directory
```bash
cd /home/midhun/warranty-keeper
```

### 2. Configure Gmail SMTP in `.env`
`.env` already exists with randomly generated `SECRET_KEY` and `MONGO_ROOT_PASSWORD`. To send real verification and reminder emails:
1. Enable **2-Step Verification** in your Google Account.
2. Go to **Google Account → Security → App passwords** and create a 16-character App Password.
3. Edit `.env` and fill in:
   ```env
   SMTP_USER=your-address@gmail.com
   SMTP_APP_PASSWORD=your16charapppassword
   ```
   *(Remove spaces from the 16-character app password. Never commit `.env`.)*

### 3. Build and start all containers
```bash
docker compose up --build -d
docker compose ps
```
You should see `wk_mongodb` (`healthy`), `wk_web` (`healthy`), and `wk_worker` (`Up`).

### 4. Check health & database isolation
```bash
curl -i http://127.0.0.1:8000/health
docker compose port mongodb 27017
```
- `/health` should return `HTTP/1.1 200 OK` and `{"status":"ok","database":"connected"}`.
- `docker compose port mongodb 27017` should print **nothing** (MongoDB is not exposed).

### 5. Open the app
Visit **http://127.0.0.1:8000** in your browser:
1. Click **Sign up**, enter your email & password.
2. Check your Gmail inbox for the 6-digit code and enter it on `/verify`.
3. Click **+ Add Warranty**, upload a JPG/PNG/PDF bill (max 5 MB), and save.
4. View, preview, or delete items from your dashboard (sorted by earliest expiry date).

### 6. Run the automated tests
```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements-dev.txt
.venv/bin/pytest -v
```

### 7. Back up MongoDB and uploaded bills
```bash
bash scripts/backup.sh
```
This writes timestamped `mongo_*.archive.gz` and `bills_*.tar.gz` files to `./backups/` and prunes backups older than 14 days (`KEEP_DAYS=14`).

To restore:
```bash
# Restore MongoDB
docker compose exec -T mongodb sh -c \
  'mongorestore --username "$MONGO_INITDB_ROOT_USERNAME" --password "$MONGO_INITDB_ROOT_PASSWORD" --authenticationDatabase admin --archive --gzip --drop' \
  < backups/mongo_YYYYMMDD_HHMMSS.archive.gz

# Restore bills volume
PROJECT_NAME="$(docker compose config --format json | python3 -c 'import json, sys; print(json.load(sys.stdin)["name"])')"
docker run --rm -v "${PROJECT_NAME}_bills_data:/target" -v "$PWD/backups:/backup:ro" \
  alpine:3.20 tar -xzf /backup/bills_YYYYMMDD_HHMMSS.tar.gz -C /target
```

### 8. Set up GitHub Actions with a self-hosted runner (private repo)
1. Push this repo to a **private** GitHub repository (`.env`, `backups/`, and `uploads/` are gitignored).
2. On your laptop, copy `.env` to a safe persistent path outside the runner checkout:
   ```bash
   mkdir -p ~/.config/warranty-keeper
   cp /home/midhun/warranty-keeper/.env ~/.config/warranty-keeper/.env
   chmod 600 ~/.config/warranty-keeper/.env
   ```
3. In your GitHub repo: **Settings → Actions → Runners → New self-hosted runner** (Linux x64). Run the commands GitHub shows you on this laptop.
4. On every push to `main`, `.github/workflows/ci-cd.yml` will:
   - Run `pytest -v` in an isolated venv
   - Copy `.env` from `~/.config/warranty-keeper/.env`
   - Run `docker compose build`
   - Run `docker compose up -d --remove-orphans`
   - Poll `http://127.0.0.1:8000/health` until it confirms `{"status":"ok"}`

---

## Project Layout

```text
warranty-keeper/
├── .env.example              # Safe template for all environment variables
├── .github/workflows/
│   └── ci-cd.yml             # Self-hosted runner CI/CD workflow
├── Dockerfile                # Shared image for web and worker (non-root user)
├── docker-compose.yml        # mongodb, web, worker + persistent volumes
├── pytest.ini
├── requirements.txt          # Runtime dependencies
├── requirements-dev.txt      # pytest, httpx, mongomock
├── scripts/
│   └── backup.sh             # Local backup for MongoDB + bills volume
├── app/
│   ├── config.py             # Pydantic settings from .env
│   ├── db.py                 # MongoDB client & indexes
│   ├── security.py           # Argon2, signed cookies, CSRF, OTP hashing
│   ├── email_service.py      # Gmail SMTP sender (STARTTLS)
│   ├── utils.py              # Calendar month math & magic-byte upload validator
│   ├── web.py                # Shared Jinja2 renderer + current user lookup
│   ├── main.py               # FastAPI app + /health
│   ├── worker.py             # Startup catch-up + daily reminder loop
│   ├── routes/
│   │   ├── auth.py           # Signup, 6-digit verify, resend, login, logout
│   │   └── items.py          # List, upload, view, serve bill, delete
│   ├── templates/            # Jinja2 HTML pages
│   └── static/style.css      # Clean responsive CSS
└── tests/                    # pytest tests for health, auth, items, worker
```

## Notes

- **Storage note:** The project code lives in `/home/midhun/warranty-keeper`, while Docker's `mongo_data` and `bills_data` named volumes live inside Docker storage.
- **Stopping / viewing logs:**
  ```bash
  docker compose logs -f web worker mongodb
  docker compose down          # stops containers; keeps volumes/data safe
  ```
- OCR and Gmail bill import were later updated per user request — bill reading (`pypdf` + Tesseract OCR) runs 100% locally.

---

## Kubernetes + Helm (Local Minikube)

A complete Helm v3 chart is included at `helm/warranty-keeper/` mirroring the Docker Compose stack:
- **`mongodb` StatefulSet** (`mongo:8.0`) with a persistent `5Gi` PVC, internal-only `ClusterIP` Service, and a `NetworkPolicy` allowing only `web` and `worker` pods on port `27017`.
- **`web` Deployment** (`warranty-keeper:local`) with non-root `securityContext`, `/health` readiness/liveness probes, and a persistent `5Gi` PVC for `/data/uploads`.
- **`worker` Deployment** (`python -m app.worker`) running a single replica (`strategy: Recreate`).
- **`ConfigMap` + `Secret`** (populated securely from `.env` by `scripts/deploy-k8s.sh` without committing secrets).

### 1. Install Helm (once)
`kubectl` and `minikube` are already installed on this laptop. Install Helm 3:
```bash
curl -fsSL https://raw.githubusercontent.com/helm/helm/main/scripts/get-helm-3 | bash
helm version
```

### 2. Deploy to Minikube
```bash
cd /home/midhun/warranty-keeper
bash scripts/deploy-k8s.sh
```

### 3. Access the Kubernetes app
```bash
kubectl port-forward -n warranty-keeper svc/warranty-keeper-web 8080:8000
```
Open **http://127.0.0.1:8080** and verify **http://127.0.0.1:8080/health**. *(Port `8080` avoids colliding with Docker Compose on port `8000`.)*

### 4. Useful Helm & kubectl commands
```bash
helm lint ./helm/warranty-keeper
kubectl get pods,svc,pvc,networkpolicy -n warranty-keeper
kubectl logs -n warranty-keeper -l app.kubernetes.io/component=worker -f
helm uninstall warranty-keeper -n warranty-keeper   # removes release (PVCs kept safe)
```
