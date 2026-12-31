@echo off
setlocal
cd /d "%~dp0"

echo === Warranty Keeper — Windows Installer (Docker, localhost-only) ===

where docker >nul 2>nul
if errorlevel 1 (
    echo ERROR: Docker Desktop is not installed. Download it from https://www.docker.com/products/docker-desktop/
    pause
    exit /b 1
)

docker compose version >nul 2>nul
if errorlevel 1 (
    echo ERROR: Docker Compose v2 is not available. Start Docker Desktop first.
    pause
    exit /b 1
)

if not exist ".env" (
    echo Creating secure .env...
    powershell -NoProfile -Command "$b = New-Object byte[] 32; [System.Security.Cryptography.RandomNumberGenerator]::Create().GetBytes($b); $sk = ($b | ForEach-Object { $_.ToString('x2') }) -join ''; $c = 'abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789'; $mp = -join ((1..32) | ForEach-Object { $c[(Get-Random -Maximum $c.Length)] }); @('APP_ENV=production', 'SECRET_KEY=' + $sk, 'APP_BASE_URL=http://127.0.0.1:8000', 'COOKIE_SECURE=false', 'SESSION_MAX_AGE_SECONDS=43200', 'KEEP_SIGNED_IN_MAX_AGE_SECONDS=2592000', 'MONGO_ROOT_USER=warranty_admin', 'MONGO_ROOT_PASSWORD=' + $mp, 'MONGO_DB_NAME=warranty_keeper', 'MONGO_URI=mongodb://warranty_admin:' + $mp + '@mongodb:27017/warranty_keeper?authSource=admin', 'UPLOAD_DIR=/data/uploads', 'MAX_UPLOAD_MB=5', 'REMINDER_DAYS_LIST=30,7', 'REMINDER_RUN_HOUR=9', 'REMINDER_RUN_MINUTE=0', 'REMINDER_POLL_SECONDS=900', 'TZ=Asia/Kolkata', 'SMTP_HOST=smtp.gmail.com', 'SMTP_PORT=587', 'SMTP_USER=', 'SMTP_APP_PASSWORD=', 'SMTP_FROM_NAME=Warranty Keeper') | Set-Content -Encoding UTF8 .env"
    icacls ".env" /inheritance:r /grant:r "%USERNAME%:F" >nul 2>nul
)

echo Building and starting Warranty Keeper...
docker compose up --build -d
if errorlevel 1 (
    echo ERROR: Failed to start containers. Make sure Docker Desktop is running.
    pause
    exit /b 1
)

for /L %%i in (1,1,20) do (
    curl -fsS http://127.0.0.1:8000/health >nul 2>nul && goto ready
    timeout /t 2 /nobreak >nul
)

:ready
echo.
echo Warranty Keeper is running at: http://127.0.0.1:8000
echo   1. Sign up with email or mobile number (no OTP/SMS) and save your recovery code.
echo   2. Open Settings to configure reminders and store your Gmail App Password in Windows Credential Manager.
echo   3. For native Windows toast notifications in the tray, run: python -m app.tray
start "" "http://127.0.0.1:8000"
endlocal
