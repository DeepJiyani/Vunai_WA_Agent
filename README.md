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

- **[Development Plan](docs/agent_development_plan_v1.1.md)**: The approved main plan: decisions, rules, phases 0 to 12, gates and timeline.
- **[Phase Plans](docs/phase_plans/)** and **Phase Reports** (`docs/phase_reports/`): the detailed plan and the results of each phase.
- **[Runbook](docs/runbook.md)**: Setup, everyday commands, automatic start after a reboot, logs and troubleshooting.
- **[LLM Limits](docs/llm_limits.md)**: Models per role, free-tier limits, smoke-test results and model-call budgets.
- **[Meta Notes](docs/meta_notes.md)**: How WhatsApp identifies users, account state, templates.
- **[System Architecture](docs/architecture.md)**: Layered architecture, folder structure, data flows, and health check design.
- **[API Integrations Guide](docs/integrations.md)**: Provider configuration, environment variables, model notes, and live-test status.
- **[Development & Deployment Guide](docs/development.md)**: Local setup, webhook tunneling (Cloudflare/ngrok), adding providers, and production readiness.
- **[Prompt Workflow](docs/prompt_workflow.md)**: How the Claude, GPT and Gemini conversation prompts are organised, tested and refined.
- **[Bot Behaviour Spec](docs/bot_behaviour_spec.md)**: The rules every bot prompt must follow (language, tone, safety).

---

## Quick Start (Local Development)

Needs Python 3.11+, [uv](https://docs.astral.sh/uv/) and Docker Desktop. Full details and recovery steps: [Runbook](docs/runbook.md).

```powershell
cp .env.example .env                    # then fill in the Meta and Gemini values
uv sync
uv run python -m scripts.init_env       # local database password and admin key
docker compose up -d --wait             # PostgreSQL 18 with pgvector
uv run python -m app.db.migrate
scripts\check.ps1                       # lint, format, types, all tests
scripts\dev.ps1                         # API (auto-reload) and worker in their own windows
uv run python -m scripts.add_user --phone 9198XXXXXXXX   # invite a number: only invited numbers are answered
```

Interactive docs at `/docs` exist only with `DOCS_ENABLED=true` in `.env`.

---

## API Endpoints & Examples

All JSON endpoints return a consistent `StandardResponse[T]` envelope (`success`, `data`, `error`, `timestamp`).

**Admin routes** (sending a WhatsApp message, calling a model, health details) need the header `X-Admin-Key` with the `ADMIN_API_KEY` from `.env`; without it they answer `401 ADMIN_KEY_REQUIRED`. Only the webhook path is published through the Cloudflare tunnel.

### 1. Health Check (`GET /api/v1/health`)
Without the admin key: `{"status": "healthy", "version": "0.1.0"}` only. With it: environment and each provider's configuration, and live connectivity with `?check_connectivity=true` (admin only, because it makes outbound calls).

**Request:**
```http
GET /api/v1/health
X-Admin-Key: <ADMIN_API_KEY>
```

**Response (`200 OK`, with the admin key):**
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

### 2. AI Text Generation (`POST /api/v1/ai/{provider}/generate`, admin only)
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

### 3. Queue a WhatsApp Text Message (`POST /api/v1/whatsapp/messages/text`, admin only)
The API does not send. It queues the text for an invited or active user and the worker sends it, like any reply. A recipient who is not an invited user gets `404 USER_NOT_INVITED`.

**Request:**
```json
{
  "recipient": "+919800000000",
  "message": "Hello from the admin."
}
```

**Response (`202 Accepted`):**
```json
{
  "success": true,
  "data": { "outbound_id": 42, "status": "queued" },
  "error": null,
  "timestamp": "2026-12-09T14:00:00Z"
}
```

### 4. WhatsApp Webhook Verification & Events
- **`GET /api/v1/whatsapp/webhook`**: Verifies `hub.mode=subscribe` and `hub.verify_token`, returning `hub.challenge` as `text/plain`.
- **`POST /api/v1/whatsapp/webhook`**: Always verifies the `X-Hub-Signature-256` HMAC-SHA256 signature (403 if missing or wrong; the app refuses to start without `WHATSAPP_APP_SECRET`). A signed body that is not usable JSON is answered with 200 and ignored, so Meta does not retry it. Each message and status is saved in its own transaction (503 if the database cannot save, so Meta retries); the worker process answers. Only invited numbers are served: a message from anyone else is ignored and leaves no trace. Message IDs are logged; message text never is.

---

## Testing & Quality Assurance

```powershell
scripts\check.ps1
```

Runs ruff, the format check, pyright and every test. Unit and route tests use mocked APIs and need no keys; the database tests in `tests/db/` run against the `wa_agent_test` database in Docker, each in a throwaway schema. They include crash tests that start the real worker as a separate process against a stand-in Meta server.

Two eval sets use the real model and count against its daily calls (see [LLM Limits](docs/llm_limits.md)):

```powershell
uv run python -m scripts.run_evals            # language and style: 44 conversations
uv run python -m scripts.run_memory_evals     # memory across sessions: 10 scenarios
```
