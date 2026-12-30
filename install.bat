@echo off
setlocal enabledelayedexpansion
cd /d "%~dp0"

echo === Warranty Keeper Windows Installer ===

where docker >nul 2>nul
if errorlevel 1 (
    echo ERROR: Docker Desktop is not installed or not in PATH.
    echo Download Docker Desktop from https://www.docker.com/products/docker-desktop/
    pause
    exit /b 1
)

docker compose version >nul 2>nul
if errorlevel 1 (
    echo ERROR: Docker Compose v2 is not available. Please start Docker Desktop.
    pause
    exit /b 1
)

if not exist ".env" (
    echo Creating .env with random SECRET_KEY and MONGO_ROOT_PASSWORD...
    powershell -NoProfile -Command "$bytes = New-Object byte[] 32; [System.Security.Cryptography.RandomNumberGenerator]::Create().GetBytes($bytes); $sk = ($bytes | ForEach-Object { $_.ToString('x2') }) -join ''; $chars = 'abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789'; $mp = -join ((1..32) | ForEach-Object { $chars[(Get-Random -Maximum $chars.Length)] }); @('APP_ENV=development', 'SECRET_KEY=' + $sk, 'APP_BASE_URL=http://127.0.0.1:8000', 'APP_BIND_HOST=127.0.0.1', 'COOKIE_SECURE=false', 'SESSION_MAX_AGE_SECONDS=604800', 'MONGO_ROOT_USER=warranty_admin', 'MONGO_ROOT_PASSWORD=' + $mp, 'MONGO_DB_NAME=warranty_keeper', 'MONGO_URI=mongodb://warranty_admin:' + $mp + '@mongodb:27017/warranty_keeper?authSource=admin', 'UPLOAD_DIR=/data/uploads', 'MAX_UPLOAD_MB=5', 'OTP_EXPIRE_MINUTES=10', 'OTP_MAX_ATTEMPTS=5', 'OTP_RESEND_COOLDOWN_SECONDS=60', 'REMINDER_DAYS_BEFORE=7', 'REMINDER_DAYS_LIST=30,7', 'REMINDER_RUN_HOUR=9', 'REMINDER_RUN_MINUTE=0', 'TZ=Asia/Kolkata', 'SMTP_HOST=smtp.gmail.com', 'SMTP_PORT=587', 'SMTP_USER=', 'SMTP_APP_PASSWORD=', 'SMTP_FROM_NAME=Warranty Keeper') | Set-Content -Encoding UTF8 .env"
)

if /I "%~1"=="--lan" (
    set "APP_BIND_HOST=0.0.0.0"
) else (
    if "%APP_BIND_HOST%"=="" set "APP_BIND_HOST=127.0.0.1"
)

echo Building and starting Warranty Keeper...
docker compose up --build -d
if errorlevel 1 (
    echo ERROR: Failed to start containers. Make sure Docker Desktop is running.
    pause
    exit /b 1
)

echo Waiting for Warranty Keeper to start...
for /L %%i in (1,1,20) do (
    curl -fsS http://127.0.0.1:8000/health >nul 2>nul && goto ready
    timeout /t 2 /nobreak >nul
)

:ready
echo.
echo Warranty Keeper is running!
echo   Desktop / Laptop: http://127.0.0.1:8000
if /I "%~1"=="--lan" (
    echo   Mobile (same Wi-Fi): Run 'ipconfig' and open http://^<Your-IPv4^>:8000 on your phone
)
echo.
echo Tip: Open Settings inside the app to configure Gmail SMTP for 30-day and 7-day reminders.
echo      On mobile/desktop browsers, tap 'Install app' or 'Add to Home Screen'.
start "" "http://127.0.0.1:8000"
endlocal
