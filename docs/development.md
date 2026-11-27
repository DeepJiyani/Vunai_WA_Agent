# Development & Deployment Guide

This guide covers local development, automated testing, webhook tunneling, extending the backend with new AI providers, and production deployment prerequisites.

---

## 1. Local Development Setup

### Prerequisites
- **Python**: `>= 3.10` (verified on Python 3.14.6)
- **UV (Astral)**: Package and virtual environment manager (`pip install uv` or via official installer)
- **Git**: Version control

### Installation
```powershell
# 1. Copy environment template
cp .env.example .env

# 2. Install dependencies and create .venv
uv sync
```

### Running the Server
```powershell
uv run uvicorn app.main:app --reload --host 127.0.0.1 --port 8000
```
- **Swagger UI**: `http://127.0.0.1:8000/docs`
- **ReDoc**: `http://127.0.0.1:8000/redoc`
- **OpenAPI JSON**: `http://127.0.0.1:8000/openapi.json`

---

## 2. Testing & Quality Checks

All automated tests use mocked responses and **do not require live API keys**.

```powershell
# Run full test suite
uv run pytest -v

# Run Ruff linter
uv run ruff check .

# Run Ruff formatting check
uv run ruff format --check .

# Run Pyright static type checker
uv run pyright
```

---

## 3. Local Webhook Testing (Cloudflare Tunnel / ngrok)

Meta WhatsApp Cloud API requires a publicly reachable **HTTPS** URL for webhook verification (`GET /api/v1/whatsapp/webhook`) and event delivery (`POST /api/v1/whatsapp/webhook`).

### Using Cloudflare Tunnel (`cloudflared`)
```powershell
cloudflared tunnel --url http://127.0.0.1:8000
```

### Using ngrok
```powershell
ngrok http 8000
```

### Meta App Dashboard Configuration
1. Copy the generated `https://<tunnel-domain>` URL.
2. In Meta App Dashboard &rarr; **WhatsApp** &rarr; **Configuration** &rarr; **Webhook**:
   - **Callback URL**: `https://<tunnel-domain>/api/v1/whatsapp/webhook`
   - **Verify Token**: Must match `WHATSAPP_VERIFY_TOKEN` in `.env`.
3. Click **Verify and Save** (triggers `GET /api/v1/whatsapp/webhook`).
4. Subscribe to `messages` webhook fields.

---

## 4. Adding a New AI Provider

1. Create `app/integrations/<provider>_client.py` subclassing `BaseAIClient` (`generate_text` and `check_connection`).
2. Add provider API key, optional base URL, and default model to `Settings` in `app/core/config.py` and `.env.example`.
3. Add a provider-specific exception class in `app/core/exceptions.py`.
4. Register the client in `AIService` (`app/services/ai_service.py`) and `get_health_status` (`app/api/v1/health.py`).
5. Add unit and route tests in `tests/unit/` and `tests/integration/`.

---

## 5. Production Deployment Readiness

Before deploying to a production environment, verify the following prerequisites:

### Required Production Environment Variables
- `ENVIRONMENT=production` (prevents raw exception details from appearing in HTTP 500 responses)
- `HOST=0.0.0.0` and `PORT=8000` (or reverse-proxy port)
- `LOG_LEVEL=INFO`
- `META_ACCESS_TOKEN`, `META_GRAPH_API_VERSION`, `WHATSAPP_PHONE_NUMBER_ID`, `WHATSAPP_ACCOUNT_ID`, `WHATSAPP_VERIFY_TOKEN`, `WHATSAPP_APP_SECRET`
- Active AI provider keys and verified model IDs (`OPENAI_API_KEY` / `OPENAI_DEFAULT_MODEL`, `GEMINI_API_KEY` / `GEMINI_DEFAULT_MODEL`, `OPENROUTER_API_KEY` / `OPENROUTER_DEFAULT_MODEL`, `NVIDIA_API_KEY` / `NVIDIA_NIM_DEFAULT_MODEL`, `ANTHROPIC_API_KEY` / `ANTHROPIC_DEFAULT_MODEL`)

### Infrastructure & Security Checklist
- **HTTPS / TLS Termination**: Required by Meta for all webhook endpoints. Terminate TLS at your load balancer, reverse proxy (Nginx, Caddy, Cloudflare), or cloud platform.
- **Public Webhook URL**: Stable domain pointing to `/api/v1/whatsapp/webhook`.
- **Enforce `WHATSAPP_APP_SECRET`**: Ensure `WHATSAPP_APP_SECRET` is always set in production so `X-Hub-Signature-256` HMAC verification is enforced on every `POST /webhook` request.
- **Restrict CORS**: Update `allow_origins=["*"]` in `app/main.py` to your trusted frontend/dashboard domains before public deployment.
- **Process Management**: Run Uvicorn behind a process manager or multiple workers (e.g., `uvicorn app.main:app --host 0.0.0.0 --port 8000 --workers 4`).
