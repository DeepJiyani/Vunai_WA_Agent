# Modular WhatsApp AI API Integration Backend

A production-ready, modular backend built with FastAPI, Pydantic v2, and Python that integrates:

1. **Meta WhatsApp Business Cloud API**
2. **OpenAI API (ChatGPT)**
3. **Google Gemini API**
4. **OpenRouter API**
5. **NVIDIA NIM API**

---

## Architecture Overview

The application follows a clean, layered architecture ensuring separation of concerns, high maintainability, and zero cross-coupling between external integrations:

- `app/api/`: FastAPI route controllers, dependency injection, and versioned routing.
- `app/core/`: Application settings, logging, domain exceptions, constants, and webhook security.
- `app/schemas/`: Pydantic v2 data models for request validation and response serialization.
- `app/integrations/`: Independent external API clients (strictly decoupled, no FastAPI awareness).
- `app/services/`: Application-level orchestration and provider routing.
- `app/utils/`: Reusable helper utilities.
- `tests/`: Automated unit and integration test suite.
- `docs/`: In-depth documentation on architecture, integrations, and local development.

---

## Quick Start (Local Development)

### 1. Prerequisites
- Python >= 3.10
- [uv](https://docs.astral.sh/uv/) package manager

### 2. Environment Configuration
Copy `.env.example` to `.env`:
```powershell
cp .env.example .env
```
Update `.env` with your API credentials (Meta, OpenAI, Gemini, OpenRouter, NVIDIA NIM).

### 3. Install Dependencies
Using `uv`:
```powershell
uv sync
```

### 4. Run Development Server
```powershell
uv run uvicorn app.main:app --reload --host 127.0.0.1 --port 8000
```
Open [http://127.0.0.1:8000/docs](http://127.0.0.1:8000/docs) in your browser to interact with the OpenAPI Swagger documentation.

---

## Testing & Quality Assurance

Run test suite:
```powershell
uv run pytest
```

Run code formatting and linting:
```powershell
uv run ruff check .
uv run ruff format .
```

Run type checking:
```powershell
uv run pyright
```
