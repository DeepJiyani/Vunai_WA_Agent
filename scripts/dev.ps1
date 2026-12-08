# Start everything for local development: Postgres, migrations, the API and the worker.
# Usage:  scripts\dev.ps1
# The API (with auto-reload) and the worker each open in their own window.

$ErrorActionPreference = "Stop"
$root = Split-Path $PSScriptRoot -Parent
Set-Location $root

docker compose up -d --wait
if ($LASTEXITCODE -ne 0) { throw "Postgres did not start. Is Docker Desktop running?" }

uv run python -m app.db.migrate
if ($LASTEXITCODE -ne 0) { throw "Migrations failed." }

$api = "Set-Location '$root'; uv run uvicorn app.main:app --reload --host 127.0.0.1 --port 8000 --no-access-log"
$worker = "Set-Location '$root'; uv run python -m app.worker_main"
Start-Process powershell -ArgumentList "-NoExit", "-Command", $api
Start-Process powershell -ArgumentList "-NoExit", "-Command", $worker

Write-Host "API:    http://127.0.0.1:8000  (window 'uvicorn')"
Write-Host "Worker: separate window"
