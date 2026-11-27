# System Architecture

This document describes the layered architecture, module responsibilities, data flows, and design principles of the **Modular WhatsApp AI API Integration Backend**.

---

## 1. Architectural Principles

- **Strict Layer Separation**: Presentation (`api/`), Orchestration (`services/`), External Connectivity (`integrations/`), Validation (`schemas/`), and Cross-Cutting Concerns (`core/`) are cleanly decoupled.
- **Provider Independence**: Each AI integration implements the minimal `BaseAIClient` contract independently. There is **no automatic fallback** between providers—errors from a selected provider are surfaced directly for transparent diagnostics.
- **Configuration-Driven**: All API keys, base URLs, default models, and Meta Graph API versions are loaded from environment variables via Pydantic Settings.
- **Asynchronous I/O**: All network requests use `async`/`await` (`httpx.AsyncClient`, `openai.AsyncOpenAI`, `google-genai` async client).
- **Security by Default**: Sensitive tokens are redacted in logs, and incoming Meta webhooks are verified using constant-time HMAC-SHA256 signature validation.

---

## 2. Folder Structure & Responsibilities

```text
./
├── .env.example                     # Environment variable template
├── .gitignore                       # Excludes .env, .venv, caches, and build artifacts
├── pyproject.toml                   # UV project manifest, Ruff, Pytest, and Pyright config
├── README.md                        # Project overview, quickstart, and API summary
├── docs/                            # Technical documentation
│   ├── architecture.md              # System architecture and data flows
│   ├── integrations.md              # Provider setup, credentials, and live-test status
│   └── development.md               # Local setup, tunnel webhooks, testing, and deployment
├── app/
│   ├── main.py                      # FastAPI app factory, lifespan, CORS, global error handlers
│   ├── core/
│   │   ├── config.py                # Pydantic Settings (env loading & computed properties)
│   │   ├── constants.py             # Immutable constants, prefixes, timeouts, base URLs
│   │   ├── exceptions.py            # Domain exception hierarchy mapped to HTTP status codes
│   │   ├── logging.py               # Structured logging with RedactingFilter
│   │   └── security.py              # HMAC-SHA256 signature verification for Meta webhooks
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
│   │   └── whatsapp_client.py       # Meta WhatsApp Cloud API async HTTPX client
│   ├── services/
│   │   ├── ai_service.py            # Direct provider resolution and concurrent health probes
│   │   └── whatsapp_service.py      # WhatsApp message dispatch and webhook delegation
│   ├── api/
│   │   ├── router.py                # Aggregates v1 routers under /api/v1
│   │   ├── dependencies.py          # FastAPI Depends() factories
│   │   └── v1/
│   │       ├── health.py            # GET /api/v1/health (configured vs connected status)
│   │       ├── ai.py                # POST /api/v1/ai/{provider}/generate
│   │       └── whatsapp.py          # GET/POST /api/v1/whatsapp/webhook, POST /messages/text
│   └── utils/
│       └── helpers.py               # Phone number E.164 normalization and secret masking
└── tests/
    ├── conftest.py                  # Shared fixtures (mock_settings, unconfigured_settings, client)
    ├── unit/                        # Isolated unit tests (config, security, integrations, services)
    └── integration/                 # FastAPI route tests with dependency overrides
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

The `GET /api/v1/health` endpoint separates configuration state from live reachability:
- **Default (`check_connectivity=false`)**: Zero external network calls. Reports `configured: true/false`, `connected: null`, and `status: "ready" | "not_configured"`.
- **Active Probe (`check_connectivity=true`)**: Executes lightweight concurrent probes across all providers (`check_connection()`), updating `connected: true/false` and `status: "connected" | "unreachable" | "not_configured"`.
