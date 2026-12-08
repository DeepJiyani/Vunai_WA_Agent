# Development & Deployment Guide

This guide covers local development, automated testing, webhook tunneling, extending the backend with new AI providers, and production deployment prerequisites.

---

## 1. Local Development Setup

Follow the [Runbook](runbook.md), section 1. In short:

```powershell
cp .env.example .env
uv sync
uv run python -m scripts.init_env
docker compose up -d --wait
uv run python -m app.db.migrate
scripts\dev.ps1
```

`scripts\dev.ps1` opens the API (`uvicorn --reload` on `127.0.0.1:8000`) and the worker in their own windows. Interactive docs (`/docs`, `/redoc`, `/openapi.json`) exist only when `DOCS_ENABLED=true`.

---

## 2. Testing & Quality Checks

```powershell
scripts\check.ps1
```

It runs `ruff check`, `ruff format --check`, `pyright`, starts Postgres if needed and runs `pytest`, stopping at the first failure.

- `tests/unit/` and `tests/integration/` use mocked APIs and need no keys. Each route test gets its own app from the `app` fixture in `tests/conftest.py`; admin routes need `headers=ADMIN_HEADERS`.
- `tests/db/` runs against the `wa_agent_test` database (never anything else) in a throwaway schema per test. If Postgres is not running these tests fail with a hint; they are never skipped.
- New tables must be deleted with their user: `tests/db/test_table_convention.py` fails otherwise.

---

## 3. Webhook and Tunnel

The webhook is public at `https://chat.vunarc.com/api/v1/whatsapp/webhook` through a named Cloudflare tunnel in the company's Cloudflare account. The tunnel publishes **only that path**; everything else returns 404 at Cloudflare. The `cloudflared` Windows service on this PC runs it. Tunnel settings are changed by the account owner; see the Phase 0 plan, section 3.9.

Meta App Dashboard → WhatsApp → Configuration → Webhook:
- Callback URL: `https://chat.vunarc.com/api/v1/whatsapp/webhook`
- Verify token: `WHATSAPP_VERIFY_TOKEN` from `.env`
- Subscribed field: `messages`

The WhatsApp Business Account must also list the app in `subscribed_apps` (see [Meta Notes](meta_notes.md)).

---

## 4. Adding a New AI Provider

1. Create `app/integrations/<provider>_client.py` subclassing `BaseAIClient` (`generate_text` and `check_connection`).
2. Add provider API key, optional base URL, and default model to `Settings` in `app/core/config.py` and `.env.example`.
3. Add a provider-specific exception class in `app/core/exceptions.py`.
4. Register the client in `AIService` (`app/services/ai_service.py`) and `get_health_status` (`app/api/v1/health.py`).
5. Add unit and route tests in `tests/unit/` and `tests/integration/`.

---

## 5. Before Real Users

Deployment to a server, backups, monitoring and the switch away from the free Gemini tier are Phase 11 of the development plan. What already holds today:

- The API and worker refuse to start without `WHATSAPP_APP_SECRET`, `WHATSAPP_VERIFY_TOKEN` and `DATABASE_URL` (unless `ENVIRONMENT=testing`), and while a migration is pending.
- Every webhook POST is signature-checked; admin routes need `X-Admin-Key`; there is no CORS; docs are off by default.
- Logs redact keys and tokens and never contain message text.
- Set `ENVIRONMENT=production` on a server so error responses carry no exception details.
