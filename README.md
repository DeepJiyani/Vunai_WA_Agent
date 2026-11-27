# Modular WhatsApp AI API Integration Backend

A production-ready, modular backend built with **FastAPI**, **Pydantic v2**, and **Python** establishing isolated, maintainable API connectivity for:

1. **Meta WhatsApp Business Cloud API**
2. **OpenAI API (ChatGPT)**
3. **Google Gemini API**
4. **OpenRouter API**
5. **NVIDIA NIM API**
6. **Anthropic Claude API**

---

## Documentation Index

- **[System Architecture](docs/architecture.md)**: Layered architecture, folder structure, data flows, and health check design.
- **[API Integrations Guide](docs/integrations.md)**: Provider configuration, environment variables, model notes, and live-test status.
- **[Development & Deployment Guide](docs/development.md)**: Local setup, webhook tunneling (Cloudflare/ngrok), adding providers, and production readiness.

---

## Quick Start (Local Development)

### 1. Prerequisites
- Python `>= 3.10`
- [uv](https://docs.astral.sh/uv/) package manager

### 2. Environment Configuration
Copy `.env.example` to `.env`:
```powershell
cp .env.example .env
```
Update `.env` with your API credentials (`Meta`, `OpenAI`, `Gemini`, `OpenRouter`, `NVIDIA NIM`, `Anthropic`).

### 3. Install Dependencies
```powershell
uv sync
```

### 4. Run Development Server
```powershell
uv run uvicorn app.main:app --reload --host 127.0.0.1 --port 8000
```
Open [http://127.0.0.1:8000/docs](http://127.0.0.1:8000/docs) for interactive Swagger UI documentation.

---

## API Endpoints & Examples

All JSON endpoints return a consistent `StandardResponse[T]` envelope (`success`, `data`, `error`, `timestamp`).

### 1. Health Check (`GET /api/v1/health`)
Checks configuration status (`configured`) and, optionally, live connectivity (`?check_connectivity=true`).

**Request:**
```http
GET /api/v1/health?check_connectivity=false
```

**Response (`200 OK`):**
```json
{
  "success": true,
  "data": {
    "status": "healthy",
    "environment": "development",
    "version": "0.1.0",
    "providers": {
      "whatsapp": { "configured": false, "connected": null, "status": "not_configured", "details": "Missing META_ACCESS_TOKEN or WHATSAPP_PHONE_NUMBER_ID" },
      "openai": { "configured": true, "connected": null, "status": "ready", "details": "Configured model: gpt-4o-mini" },
      "gemini": { "configured": true, "connected": null, "status": "ready", "details": "Configured model: gemini-2.5-flash" },
      "openrouter": { "configured": false, "connected": null, "status": "not_configured", "details": "Missing OPENROUTER_API_KEY" },
      "nvidia_nim": { "configured": true, "connected": null, "status": "ready", "details": "Configured model: meta/llama-3.3-70b-instruct" },
      "claude": { "configured": false, "connected": null, "status": "not_configured", "details": "Missing ANTHROPIC_API_KEY" }
    }
  },
  "error": null,
  "timestamp": "2026-11-25T14:00:00Z"
}
```

### 2. AI Text Generation (`POST /api/v1/ai/{provider}/generate`)
Supported `{provider}` values: `openai`, `gemini`, `openrouter`, `nvidia_nim`, `claude` (alias: `anthropic`).

**Request:**
```json
{
  "prompt": "Explain what an API is in exactly two simple sentences.",
  "model": "gpt-4o-mini",
  "temperature": 0.2
}
```

**Response (`200 OK`):**
```json
{
  "success": true,
  "data": {
    "text": "An API, or Application Programming Interface, is a set of rules and protocols that allows different software applications to communicate with each other. It enables developers to access specific features or data from a service without needing to understand its internal workings.",
    "provider": "openai",
    "model": "gpt-4o-mini",
    "usage": { "prompt_tokens": 18, "completion_tokens": 46, "total_tokens": 64 },
    "raw_response": { "id": "chatcmpl-...", "finish_reason": "stop" }
  },
  "error": null,
  "timestamp": "2026-11-25T14:00:00Z"
}
```

### 3. Send WhatsApp Text Message (`POST /api/v1/whatsapp/messages/text`)
**Request:**
```json
{
  "recipient": "+15551234567",
  "message": "Hello from WhatsApp Cloud API Backend!",
  "preview_url": false
}
```

**Response (`200 OK`):**
```json
{
  "success": true,
  "data": {
    "messaging_product": "whatsapp",
    "message_id": "wamid.HBgL...",
    "recipient": "15551234567",
    "status": "accepted"
  },
  "error": null,
  "timestamp": "2026-11-25T14:00:00Z"
}
```

### 4. WhatsApp Webhook Verification & Events
- **`GET /api/v1/whatsapp/webhook`**: Verifies `hub.mode=subscribe` and `hub.verify_token`, returning `hub.challenge` as `text/plain`.
- **`POST /api/v1/whatsapp/webhook`**: Verifies `X-Hub-Signature-256` HMAC-SHA256 signature (when `WHATSAPP_APP_SECRET` is configured) and validates incoming Meta webhook payloads.

---

## Testing & Quality Assurance

All unit and integration tests run with mocked API responses (no live keys required):

```powershell
uv run pytest -v
uv run ruff check .
uv run ruff format --check .
uv run pyright
```
