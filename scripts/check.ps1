# Run every quality check: lint, format, types, then all tests (Postgres included).
# Usage:  scripts\check.ps1
# Stops at the first failure and exits with a non-zero code.

$ErrorActionPreference = "Stop"
Set-Location (Split-Path $PSScriptRoot -Parent)

function Invoke-Step([string]$Name, [scriptblock]$Command) {
    Write-Host ""
    Write-Host "== $Name" -ForegroundColor Cyan
    & $Command
    if ($LASTEXITCODE -ne 0) {
        Write-Host "FAILED: $Name" -ForegroundColor Red
        exit $LASTEXITCODE
    }
}

Invoke-Step "ruff check" { uv run ruff check . }
Invoke-Step "ruff format --check" { uv run ruff format --check . }
Invoke-Step "pyright" { uv run pyright }
Invoke-Step "postgres" { docker compose up -d --wait }
Invoke-Step "pytest" { uv run pytest -q }

Write-Host ""
Write-Host "All checks passed." -ForegroundColor Green
