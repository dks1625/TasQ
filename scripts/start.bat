@echo off
setlocal
cd /d "%~dp0.."

REM Prefer the repository virtual environment; fall back to python on PATH.
set "PYTHON=%CD%\.venv\Scripts\python.exe"
if not exist "%PYTHON%" set "PYTHON=python"

echo Starting TasQ infrastructure...
docker compose up -d postgres redis
if errorlevel 1 (
    echo ERROR: Docker Compose could not start PostgreSQL and Redis.
    exit /b 1
)

echo Waiting for PostgreSQL...
set "POSTGRES_READY="
for /L %%i in (1,1,30) do (
    docker compose exec -T postgres pg_isready -U taskqueue -d taskqueue >nul 2>&1
    if not errorlevel 1 (
        set "POSTGRES_READY=1"
        goto :postgres_ready
    )
    timeout /t 2 /nobreak >nul
)
:postgres_ready
if not defined POSTGRES_READY (
    echo ERROR: PostgreSQL did not become ready within 60 seconds.
    exit /b 1
)


echo Waiting for Redis...
set "REDIS_READY="
for /L %%i in (1,1,30) do (
    docker compose exec -T redis redis-cli ping >nul 2>&1
    if not errorlevel 1 (
        set "REDIS_READY=1"
        goto :redis_ready
    )
    timeout /t 2 /nobreak >nul
)
:redis_ready
if not defined REDIS_READY (
    echo ERROR: Redis did not become ready within 60 seconds.
    docker compose logs --tail=30 redis
    exit /b 1
)


echo Applying database migrations...
"%PYTHON%" manage.py migrate --noinput
if errorlevel 1 (
    echo ERROR: Django migrations failed. Services were not launched.
    exit /b 1
)

echo Starting TasQ API, worker, and relay...
start "TasQ API" cmd /k ""%PYTHON%" manage.py runserver 127.0.0.1:8000"
start "TasQ Worker" cmd /k ""%PYTHON%" manage.py run_worker"
start "TasQ Relay" cmd /k ""%PYTHON%" manage.py run_relay"

echo.
echo TasQ backend is starting. PostgreSQL and Redis are running in Docker.
echo Start the frontend separately with: cd frontend ^&^& npm run dev
endlocal
