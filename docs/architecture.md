# System Architecture

This document describes the layered architecture, module responsibilities, data flows, and design principles of the **Modular WhatsApp AI API Integration Backend**.

---

## 1. Architectural Principles

- **Strict Layer Separation**: Presentation (`api/`), Orchestration (`services/`), External Connectivity (`integrations/`), Validation (`schemas/`), and Cross-Cutting Concerns (`core/`) are cleanly decoupled.
- **Provider Independence**: Each AI integration implements the minimal `BaseAIClient` contract independently. There is **no automatic fallback** between providers—errors from a selected provider are surfaced directly for transparent diagnostics.
- **Configuration-Driven**: All API keys, base URLs, default models, and Meta Graph API versions are loaded from environment variables via Pydantic Settings.
- **Asynchronous I/O**: All network requests use `async`/`await` (`httpx.AsyncClient`, `openai.AsyncOpenAI`, `google-genai` async client).
- **Security by Default**: Sensitive tokens are redacted in logs, every incoming Meta webhook is verified using constant-time HMAC-SHA256 signature validation, routes that send messages or call a model need an admin key, and only the webhook path is published through the tunnel.
- **The database is the only memory**: PostgreSQL (plain SQL through asyncpg, no ORM) holds all state, so any process can restart at any moment. The target design is in the [development plan](agent_development_plan_v1.1.md), section 3.
- **Clients are built once**: each process creates its HTTP client, provider clients and database pool at startup (`app/bootstrap.py`, `app/db/pool.py`) and shares them.

---

## 2. Folder Structure & Responsibilities

```text
./
├── .env.example                     # Environment variable template
├── .gitattributes                   # LF line endings everywhere
├── .gitignore                       # Excludes .env, .venv, caches, data/, backups
├── docker-compose.yml               # PostgreSQL 18 + pgvector, bound to 127.0.0.1
├── docker/postgres/init/            # Creates the wa_agent_test database on first start
├── pyproject.toml                   # UV project manifest, Ruff, Pytest, and Pyright config
├── README.md                        # Project overview, quickstart, and API summary
├── docs/                            # Plans, phase plans and reports, runbook, notes
├── app/
│   ├── main.py                      # API process: app factory, lifespan, error handlers
│   ├── worker_main.py               # Worker process (Phase 0: starts, checks, stays up)
│   ├── bootstrap.py                 # Builds the shared clients once per process
│   ├── db/
│   │   ├── pool.py                  # asyncpg pool (UTC, json/jsonb codecs)
│   │   ├── migrate.py               # Migration runner: python -m app.db.migrate
│   │   └── migrations/NNN_name.sql  # Plain SQL migrations, applied once each, in order
│   ├── bot/                         # Prompts, language and turn hints, chat session
│   ├── core/
│   │   ├── config.py                # Pydantic Settings (env loading & computed properties)
│   │   ├── constants.py             # Immutable constants, prefixes, timeouts, base URLs
│   │   ├── exceptions.py            # Domain exception hierarchy mapped to HTTP status codes
│   │   ├── logging.py               # Logging with RedactingFilter, optional rotating file
│   │   ├── security.py              # Meta signature check, admin-key comparison
│   │   └── startup_checks.py        # Config guards run when a process starts
│   ├── schemas/
│   │   ├── common.py                # StandardResponse[T], ErrorDetail, HealthData, ProviderHealth
│   │   ├── ai.py                    # AIGenerateRequest, AIGenerateResponse
│   │   └── whatsapp.py              # SendTextMessageRequest, SendMessageResponse, Webhook models
│   ├── integrations/
│   │   ├── base.py                  # BaseAIClient ABC and AIGenerationResult dataclass
│   │   ├── openai_client.py         # OpenAI AsyncOpenAI client
│   │   ├── gemini_client.py         # Google Gemini google-genai async client
│   │   ├── openrouter_client.py     # OpenRouter async HTTPX client
│   │   ├── nvidia_nim_client.py     # NVIDIA NIM OpenAI-compatible AsyncOpenAI client
│   │   ├── claude_client.py         # Anthropic Claude AsyncAnthropic client
│   │   ├── throttle.py              # Rate limiter and retries for provider calls
│   │   └── whatsapp_client.py       # Meta WhatsApp Cloud API client (shared HTTPX client)
│   ├── services/
│   │   ├── ai_service.py            # Direct provider resolution and concurrent health probes
│   │   └── whatsapp_service.py      # WhatsApp message dispatch and webhook delegation
│   ├── api/
│   │   ├── router.py                # Aggregates v1 routers under /api/v1
│   │   ├── dependencies.py          # Settings, shared services, admin-key check
│   │   └── v1/
│   │       ├── health.py            # GET /api/v1/health (configured vs connected status)
│   │       ├── ai.py                # POST /api/v1/ai/{provider}/generate
│   │       └── whatsapp.py          # GET/POST /api/v1/whatsapp/webhook, POST /messages/text
│   └── utils/
│       └── helpers.py               # Phone number E.164 normalization and secret masking
├── evals/                           # Language evals (scenarios, checks, LLM judge)
├── scripts/                         # check.ps1, dev.ps1, CLI tools
└── tests/
    ├── conftest.py                  # mock settings, a fresh app per test, ADMIN_HEADERS
    ├── unit/                        # Isolated unit tests
    ├── integration/                 # FastAPI route tests with dependency overrides
    ├── db/                          # Real Postgres tests (wa_agent_test, throwaway schemas)
    └── fixtures/                    # Sample webhook bodies
```

---

## 3. Request & Data Flow

1. **Inbound HTTP Request** hits FastAPI (`app/main.py` -> `app/api/router.py` -> `app/api/v1/*`).
2. **Validation** is performed automatically by Pydantic v2 schemas (`app/schemas/*`). Validation errors return HTTP `422` wrapped in `StandardResponse`.
3. **Dependency Injection** (`app/api/dependencies.py`) provides `Settings`, `AIService`, or `WhatsAppService`.
4. **Service Layer** (`app/services/*`) resolves the requested provider (no fallback) or delegates WhatsApp operations.
5. **Integration Layer** (`app/integrations/*`) executes async calls to external APIs, normalizes outputs into `AIGenerationResult` or `SendMessageResponse`, and maps SDK/HTTP errors to domain exceptions (`app/core/exceptions.py`).
6. **Global Exception Handlers** in `app/main.py` catch `AppException` and return a consistent `StandardResponse` JSON envelope.

---

## 4. Health Check Design

Without the admin key, `GET /api/v1/health` returns only `status` and `version`. With the `X-Admin-Key` header it separates configuration state from live reachability:
- **Default (`check_connectivity=false`)**: Zero external network calls. Reports `configured: true/false`, `connected: null`, and `status: "ready" | "not_configured"`.
- **Active Probe (`check_connectivity=true`, admin only)**: Executes lightweight concurrent probes across all providers (`check_connection()`), updating `connected: true/false` and `status: "connected" | "unreachable" | "not_configured"`.
