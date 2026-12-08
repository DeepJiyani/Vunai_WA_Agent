# Phase 0 Detailed Plan: Foundations

Based on the main plan (`docs/agent_development_plan_v1.1.md`, section 5, Phase 0) and the code as it stands on Monday 7 December 2026.
Phase dates: Mon 7 Dec to Fri 11 Dec 2026 (5 working days).

Status: approved on 7 December 2026; updated 8 December (domain and tunnel, section 3.9; no automatic start, decision D4). The main plan stays at version 1.1; decisions made inside this phase are recorded here and in the phase report, not in a new main-plan version.

## Context

The project today is a FastAPI app that verifies and parses WhatsApp webhooks and then drops them. It has no database, no worker, and several open doors that become dangerous the moment a tunnel puts it on the internet. Phase 0 does not add any feature a user can see. It builds the base every later phase stands on: tests in git, Postgres with a migration runner, safe config, a closed API surface, a public HTTPS address, auto-start after a reboot, and every outside account whose approval takes days (Cloudflare, Meta number, templates, Gemini limits).

## 1. Goal and scope

**Goal (from the main plan):** a clean, repeatable base, and every outside account set up.

| In Phase 0 | Not in Phase 0 (stays in its own phase) |
|---|---|
| Git clean-up, tests tracked | Any user-data table (`users`, `messages`, `events` ...) - Phase 1 |
| Postgres in Docker, pool, migration runner, table-convention test | Saving incoming messages, replying - Phase 1 |
| New config settings and startup guards | Rate limiter stored in Postgres - Phase 1 |
| Admin key, `/docs` off, CORS removed, webhook fixes | Tool calling, JSON output in `base.py` - Phases 2, 3 |
| Clients created once; WhatsApp client bug fixed | Chat worker logic (Phase 0 has only an empty worker that starts and stays up) |
| Throttle code moved into `app/integrations/` | Dockerfiles for our own processes - Phase 11 |
| Cloudflare Tunnel, Windows auto-start | |
| WhatsApp number, token, webhook, two templates | |
| Gemini limits recorded, smoke script | |
| `check.ps1`, `dev.ps1` | |

## 2. Starting point (checked today)

**Code**
- 135 tests pass, ruff and pyright are clean, all files are ruff-formatted. (The main plan says 112 tests; the real count is 135.)
- `tests/` is ignored by git (`.gitignore` line `tests/`). 10 tracked files are modified and `app/bot/`, `evals/`, `scripts/`, most of `docs/` and 3 PDFs are untracked.
- `app/api/v1/whatsapp.py`: signature check runs only `if settings.WHATSAPP_APP_SECRET:`. A body that is not valid JSON, or valid JSON in the wrong shape, ends in the global handler as HTTP 500.
- `app/main.py`: CORS allows every origin with credentials; `/docs`, `/redoc`, `/openapi.json` always on.
- `POST /api/v1/whatsapp/messages/text` and `POST /api/v1/ai/{provider}/generate` need no login.
- `GET /api/v1/health?check_connectivity=true` needs no login and makes 6 outbound calls per request. It also shows which providers are configured and their model names. The main plan does not mention this one; see decision D2.
- `app/api/dependencies.py`: a new `AIService` (5 provider clients) and a new `WhatsAppService` are built on every request.
- `app/integrations/whatsapp_client.py`: `async with (self._external_client or httpx.AsyncClient(...))` closes a shared client after the first send. Same pattern in `check_connection`.
- `evals/throttle.py` is used by `evals/runner.py`, `scripts/run_evals.py` and 4 tests in `tests/unit/test_eval_checks.py`.
- The model name lives in two places: `GEMINI_DEFAULT_MODEL` in config and `model = "gemini-3.5-flash-lite"` in `app/bot/prompts/gemini/settings.toml`.

**This PC**
- Docker 29.8.1 and Compose v5.5.1 are installed; Docker Desktop is not running right now. Nothing listens on ports 5432 or 8000. No local Postgres service.
- `vunarc.com` is already on Cloudflare, in the company owner's account. Email for it uses Cloudflare Email Routing and is not touched.
- `cloudflared` was installed as a Windows service on 8 December with the owner's tunnel token (see 3.9).
- Python 3.14.6, uv 0.13.9. `asyncpg 0.32.0` resolves for this Python.
- It is a laptop (battery present), Windows 11 Home. That matters for sleep, lid and Task Scheduler settings (section 3.9).
- `.env` exists and is ignored by git. It has the Meta and provider keys but none of the new settings.

## 3. Design

### 3.1 Files

| New file | Job |
|---|---|
| `.gitattributes` | `* text=auto eol=lf` so Windows and the later Linux container see the same bytes (also keeps migration checksums stable) |
| `docker-compose.yml` | Postgres service |
| `docker/postgres/init/01_create_test_db.sql` | Creates the test database on first start |
| `app/db/pool.py` | Creates the one connection pool |
| `app/db/migrate.py` | Migration runner and `python -m app.db.migrate` |
| `app/db/migrations/001_extensions.sql` | First migration |
| `app/bootstrap.py` | Builds the long-lived clients once (used by API and worker) |
| `app/core/startup_checks.py` | Config guards run when a process starts |
| `app/worker_main.py` | Empty worker: starts, checks the database, stays up |
| `app/integrations/throttle.py` | Moved from `evals/throttle.py` |
| `scripts/check.ps1`, `scripts/dev.ps1` | Developer tools |
| `scripts/init_env.py`, `scripts/md_to_pdf.ps1` | Adds local settings to `.env`; plan and report PDFs (added during the build) |
| `scripts/llm_smoke.py` | Gemini capability check |
| `tests/db/` | Database tests against real Postgres |
| `docs/llm_limits.md`, `docs/runbook.md`, `docs/meta_notes.md` | Limits and budgets; how to run and recover; Meta findings |
| `docs/phase_plans/phase_0.md` (+ PDF), `docs/phase_reports/phase_0.md` | This plan; the report at the end |

| Changed file | Change |
|---|---|
| `.gitignore` | Remove `tests/`; add `data/`, `backups/`, `*.dump` |
| `.env.example`, `app/core/config.py` | New settings (3.4) |
| `pyproject.toml`, `uv.lock` | Add `asyncpg`, `tzdata` (Windows has no timezone database; `ZoneInfo("Asia/Kolkata")` fails without it) |
| `app/main.py` | `create_app(settings)`, lifespan builds services and pool, CORS removed, docs behind a flag |
| `app/api/dependencies.py` | Services read from `app.state`; new `require_admin` |
| `app/api/v1/whatsapp.py`, `ai.py`, `health.py` | Webhook fixes; admin key on the open routes |
| `app/core/security.py`, `exceptions.py`, `logging.py` | Constant-time key compare; `AdminKeyError`; optional log file |
| `app/integrations/whatsapp_client.py`, `app/services/whatsapp_service.py` | Shared HTTP client is injected and never closed by the client |
| `evals/runner.py`, `scripts/run_evals.py`, `tests/unit/test_eval_checks.py` | New import path for throttle |
| `tests/conftest.py` and existing route tests | Use `create_app(mock_settings)`; send the admin key |
| `README.md`, `docs/development.md`, `docs/architecture.md` | New setup steps |

Existing code that is reused as it is: `verify_meta_signature` and `generate_meta_signature` (`app/core/security.py`), `RedactingFilter` (`app/core/logging.py`), `RateLimiter` and `call_with_retry` (throttle), the `StandardResponse` wrapper, the exception hierarchy, all of `app/bot/`.

### 3.2 Postgres in Docker

```yaml
# docker-compose.yml (shape)
name: wa_agent
services:
  postgres:
    image: pgvector/pgvector:<pinned pg18 tag>
    restart: unless-stopped
    environment:
      POSTGRES_USER: wa_agent
      POSTGRES_PASSWORD: ${POSTGRES_PASSWORD:?set POSTGRES_PASSWORD in .env}
      POSTGRES_DB: wa_agent
    ports: ["127.0.0.1:${POSTGRES_PORT:-5432}:5432"]
    volumes:
      - pgdata:/var/lib/postgresql
      - ./docker/postgres/init:/docker-entrypoint-initdb.d:ro
    healthcheck: pg_isready, every 5 s
volumes: { pgdata: {} }
```

- **Version:** PostgreSQL 18 with pgvector. The exact image tag is looked up on Docker Hub on day 2 and pinned. The Postgres 18 image keeps its data one folder higher than older versions, so the volume path is verified by a real test: write a row, `docker compose down`, `up`, the row is still there. If anything about 18 is unclear, Postgres 17 is used; nothing else changes.
- **Port** bound to 127.0.0.1 only. `POSTGRES_PORT` exists so the clean-checkout gate can run a second copy on 5433.
- **Two databases:** `wa_agent` (real) and `wa_agent_test` (tests), same server.
- **Password** comes from `.env`, never from the compose file.
- Docker Desktop is set to start at sign-in; `restart: unless-stopped` then brings Postgres back by itself.

### 3.3 Database code

`app/db/pool.py`
```python
async def create_pool(dsn: str, *, app_name: str, min_size: int = 1, max_size: int = 10) -> asyncpg.Pool
```
Sets `application_name` (so `pg_stat_activity` shows which process holds a connection), session time zone UTC, and JSON codecs for `json`/`jsonb`.

`app/db/migrate.py`
```python
@dataclass(frozen=True)
class Migration: version: int; name: str; sql: str; checksum: str

def load_migrations(directory: Path = MIGRATIONS_DIR) -> list[Migration]
async def run_migrations(conn: asyncpg.Connection, migrations: Sequence[Migration]) -> list[Migration]  # returns the newly applied ones
async def pending_migrations(conn, migrations) -> list[Migration]
async def assert_schema_current(conn) -> None        # raises if anything is pending
class MigrationError(Exception)
```
Rules of the runner:
- File names must match `NNN_name.sql` (three digits, lowercase, underscores). A bad name or a repeated number is an error before anything runs.
- The runner creates its own table `schema_migrations` if missing.
- It takes a Postgres advisory lock first, so the API and worker starting together cannot both migrate.
- Each migration runs in one transaction together with its `schema_migrations` row. A failing migration leaves nothing behind.
- The checksum is SHA-256 of the file with line endings normalised. An applied file that was edited later is an error ("never edit an applied migration; add a new one").
- A pending file with a lower number than one already applied is an error.
- CLI: `python -m app.db.migrate` applies pending migrations to `DATABASE_URL`; `--status` lists applied and pending; `--test` targets `TEST_DATABASE_URL`.
- The API and the worker do **not** migrate by themselves. At startup they call `assert_schema_current` and refuse to start with a clear message if a migration is pending. `dev.ps1` and `run_service.ps1` run the migrate command first.

**Table convention test** (`tests/db/test_table_convention.py`). It reads every table in the schema and every foreign key with `ON DELETE CASCADE` from `pg_constraint`. A table passes if it is `users`, or it has a cascading foreign key to a table that passes (so `task_steps -> tasks -> users` is fine). Tables that hold no user data are named in a short allow-list inside the test, each with a reason; in Phase 0 that list is only `schema_migrations`. Because Phase 0 has no user tables yet, the checker itself is tested on temporary tables (see section 6, D8).

### 3.4 Config

New settings in `app/core/config.py` and `.env.example`:

| Setting | Default | Note |
|---|---|---|
| `DATABASE_URL` | empty | `postgresql://wa_agent:...@127.0.0.1:5432/wa_agent` |
| `TEST_DATABASE_URL` | empty | Must end in `_test`; the test fixtures refuse anything else |
| `POSTGRES_PASSWORD`, `POSTGRES_PORT` | - | Read by Docker Compose only |
| `PUBLIC_BASE_URL` | empty | `https://chat.vunarc.com` |
| `APP_TIMEZONE` | `Asia/Kolkata` | Validated with `zoneinfo` |
| `LLM_PROVIDER` | `gemini` | |
| `AGENT_MODEL`, `UTILITY_MODEL`, `FIREWALL_MODEL`, `BROWSER_MODEL` | `gemini-3.5-flash-lite` | Updated after the AI Studio check. Phase 0 only adds the settings; wiring `AGENT_MODEL` into the chat turn (and settling it against `settings.toml`) is Phase 1 work |
| `ADMIN_API_KEY` | empty | Empty means the admin routes are closed to everyone |
| `DOCS_ENABLED` | `false` | `/docs`, `/redoc`, `/openapi.json` exist only when true |
| `LOG_DIR` | empty | When set, logs also go to a rotating file (10 MB x 5) through the same redaction filter |

`app/core/startup_checks.py`
```python
def check_startup_config(settings: Settings) -> None   # raises ConfigError listing every problem at once
```
Outside `ENVIRONMENT=testing` it requires: `WHATSAPP_APP_SECRET`, `WHATSAPP_VERIFY_TOKEN`, `DATABASE_URL`, and an `ADMIN_API_KEY` of at least 32 characters if one is set. It is called when the API or worker starts, not when `Settings` is built, so `chat_cli` and the evals keep working without Meta keys.

### 3.5 Closing the open doors

- **Admin key.** `require_admin` in `app/api/dependencies.py` reads the `X-Admin-Key` header and compares it in constant time. Missing, wrong, or no key configured: HTTP 401 `ADMIN_KEY_REQUIRED`. Applied to `POST /whatsapp/messages/text` and `POST /ai/{provider}/generate`.
- **Docs** off unless `DOCS_ENABLED=true`.
- **CORS** middleware removed. Nothing calls this API from a browser on another site; the Phase 7 pages are served from our own address.
- **Health (decided, D2).** Without a key, `GET /health` returns only status and version. Provider details and `check_connectivity=true` need the admin key.
- **Tunnel (decided, D2).** The tunnel publishes only the webhook path. Every other path returns 404 at Cloudflare and never reaches the PC. The app-level protections above are still built and tested; the tunnel rule is a second layer, not a replacement.

### 3.6 Webhook fixes (`app/api/v1/whatsapp.py`)

New order of work for `POST /webhook`:
1. Read the raw bytes once.
2. Verify the signature, always. Missing or wrong signature, or no secret configured: 403 (as today).
3. Parse JSON. Not valid JSON: log a warning (body size and a short hash, never the body) and return 200 with `status: "ignored"`.
4. Validate the shape with `WhatsAppWebhookPayload`. Wrong shape or wrong `object`: log and return 200 `ignored`.
5. For each message, log type, message ID and the sender's last 4 digits. The message text is never logged. Return 200 `received`.

The message is still not saved or answered; that is Phase 1.

### 3.7 Clients created once

`app/bootstrap.py`
```python
@dataclass
class AppServices: settings: Settings; http: httpx.AsyncClient; whatsapp: WhatsAppService; ai: AIService

def build_services(settings: Settings) -> AppServices     # no network calls
async def close_services(services: AppServices) -> None   # closes the shared HTTP client
```
- The API lifespan runs `check_startup_config`, `build_services`, `create_pool`, `assert_schema_current`, and stores the results on `app.state`. On shutdown it closes the pool and the services.
- `get_ai_service` and `get_whatsapp_service` return the objects from `app.state` and build nothing.
- `WhatsAppClient(settings, http_client)`: the HTTP client is required and is used directly, without `async with`. That removes the bug.
- Tests: the `async_client` fixture builds the app with `create_app(mock_settings)` and sets `app.state.services = build_services(mock_settings)`. No database is needed for the route tests.

### 3.8 Throttle move and empty worker

- `git mv evals/throttle.py app/integrations/throttle.py`, code unchanged; three import lines updated; its 4 tests move to `tests/unit/test_throttle.py`. No copy stays in `evals/`.
- `app/worker_main.py` (`python -m app.worker_main`): logging, `check_startup_config`, pool, `assert_schema_current`, logs "worker ready", then a loop that checks the database once a minute and logs any error without exiting. Ctrl+C shuts it down cleanly. About 40 lines; no chat logic. It exists now so that auto-start can be proven in this phase's gate.

### 3.9 Tunnel and unattended running

**Cloudflare (changed on 8 December)**

The domain `vunarc.com` belongs to the company and is already on Cloudflare, in the owner's account. No domain is bought and no nameservers change. The old bot that ran on Vercel at `chat.vunarc.com` did nothing and is replaced.

| # | Who | Step | State on 8 Dec |
|---|---|---|---|
| 1 | Owner | Tunnel `wa-agent` created in the owner's account; token sent to you privately | Done |
| 2 | Owner | Published application `chat.vunarc.com`, path `^/api/v1/whatsapp/webhook$`; CNAME to the tunnel created | Done |
| 3 | You | `cloudflared service install <token>`; Windows service, starts automatically at boot | Done |
| 4 | Owner | Change the route's service from `https://localhost:8000` to `http://localhost:8000` (the app speaks plain HTTP; today this gives 502) | Open |
| 5 | You | Pause the old Vercel project, so its `.vercel.app` address and keys are not left open; turn off automatic deploys from GitHub | Open |
| 6 | Me | Check: webhook path answers through the tunnel, other paths return 404 | After step 4 |
| 7 | Owner, if needed | If Cloudflare bot protection challenges Meta's calls, add a skip rule for the webhook host and path. Anything affecting the whole domain is the owner's decision | Only if needed |

The tunnel runs on this PC: all processes use the laptop's own resources; Cloudflare only forwards traffic. The tunnel and the DNS record must stay in the same Cloudflare account, so tunnel changes always go through the owner.

Code work does not wait for the tunnel. Only gate G3 and the tunnel part of G4 do.

**Windows (laptop)**
- On mains power: sleep and hibernate off, closing the lid does nothing (`powercfg`).
- Docker Desktop: "start when you sign in" on.
**Changed on 8 December (D4): no automatic start.** You start the API by hand after a reboot (`uv run uvicorn app.main:app --host 127.0.0.1 --port 8000 --no-access-log`). The tunnel service and Postgres still come back by themselves. The two service scripts below were built and tested, then deleted; Autologon and the power changes are not used. The original design is kept here for the record.

- `scripts/run_service.ps1 -Name api|worker`: waits until `docker compose up -d --wait` succeeds (Docker can need 1 to 2 minutes after sign-in), runs the migrate command, starts the process, and restarts it after 5 seconds if it exits. Logs go to `data/logs/`.
- `scripts/install_tasks.ps1`: registers two Task Scheduler entries that run at sign-in, with "start only on AC power" and "stop on battery" switched off and no time limit (the laptop defaults would silently stop them).
- **Sign-in after a reboot (decided, D1):** Windows signs in by itself with Microsoft's Autologon tool (the password is stored in protected form, not as plain text in the registry). A third Task Scheduler entry locks the screen the moment the session starts, so the PC is never left open. You type the password into Autologon yourself; I never see it.
- Windows Update active hours are set so an update restart does not land in the day.

### 3.10 WhatsApp

The business number is already registered on the Cloud API and the `.env` values belong to it, so no registration is needed. What remains, as your actions with my step list:
- Confirm the token in `.env` is a permanent system-user token with `whatsapp_business_messaging` and `whatsapp_business_management`. If it is a temporary or personal token, create a system user and replace it.
- Confirm a payment method is on the WhatsApp Business Account (needed for templates outside the 24-hour window).
- Checked on 8 December: the token is a permanent system-user token with the needed permissions; the app's webhook is `https://chat.vunarc.com/api/v1/whatsapp/webhook` with the `messages` field. **Open:** the WhatsApp Business Account has no subscribed app, so Meta sends no message events. One `POST /<WABA_ID>/subscribed_apps` call fixes it; it is run only after your explicit go-ahead, once the tunnel works.
- The number is the one the old bot used. Replacing the old bot is agreed.
- `GET /health?check_connectivity=true` with the admin key proves the token and phone number ID from our side.

**Templates** (category Utility; submitted by hand in WhatsApp Manager, 2 templates x 3 languages):

| Name | English | Gujarati | Hindi |
|---|---|---|---|
| `reminder_v1` | Reminder: {{1}}<br>You asked me to remind you about this. | રિમાઇન્ડર: {{1}}<br>તમે મને આ યાદ કરાવવા કહ્યું હતું. | रिमाइंडर: {{1}}<br>आपने मुझे यह याद दिलाने को कहा था। |
| `update_v1` + button | You have an update on your request. [Show] | તમારી વિનંતી પર નવી માહિતી છે. [બતાવો] | आपके अनुरोध पर नई जानकारी है। [दिखाएं] |

The main plan gives `reminder_v1` as "Reminder: {text}". Meta rejects a body that ends with a variable, so a fixed closing line is added. This is a wording change (minor).

**Submitted on 8 December** through the Graph API, with two more wording changes: `update_v1` gained "Tap Show to see it" (so Meta reads it as a utility message about the user's request), and the Gujarati and Hindi bodies use "અંગે" / "के बारे में" ("about"). The exact submitted text is in `docs/meta_notes.md`, section 3.

**Identity check:** read Meta's current documentation on phone number versus Meta user ID in webhooks and write the answer, with the field names, to `docs/meta_notes.md` for the Phase 1 schema.

### 3.11 Gemini

- From AI Studio (your login): exact model IDs and free limits per minute and per day for each role and for the embedding model. Recorded in `docs/llm_limits.md` together with a model-call budget for every later gate (calls needed, days needed at the daily limit).
- `scripts/llm_smoke.py --model <id>` talks to the `google-genai` SDK directly, because `base.py` gets tools and JSON only in Phases 2 and 3. It runs under the existing `RateLimiter` and prints one line per case:

| # | Case | Must pass? |
|---|---|---|
| 1 | Plain text reply | Yes |
| 2 | One tool call, automatic execution off, correct arguments | Yes |
| 3 | Two tool calls in one reply | Yes |
| 4 | Tool results sent back (with the model's reasoning data), final text returned | Yes |
| 5 | JSON output matching a schema | Yes |
| 6 | Tools and JSON output in the same call | Recorded either way; Phase 3 designs around the answer |
| 7 | Cut-off reply (tiny token limit) and blocked reply: what the response looks like | Recorded |
| 8 | One embedding call: model ID and vector size | Yes |

About 8 calls per model. A model limited to 20 calls a day gets its run on a separate day.

### 3.12 Developer tools

- `scripts/check.ps1`: `ruff check`, `ruff format --check`, `pyright`, start Postgres if needed, `pytest`. Stops at the first failure with a non-zero exit code.
- `scripts/dev.ps1`: start Postgres, migrate, open the API (with reload) and the worker in two windows.
- Both are written for Windows PowerShell 5.1.

## 4. Database

```sql
-- docker/postgres/init/01_create_test_db.sql  (runs once, when the volume is first created)
CREATE DATABASE wa_agent_test;

-- created by the runner itself, not by a migration file
CREATE TABLE IF NOT EXISTS schema_migrations (
    version    integer     PRIMARY KEY,
    name       text        NOT NULL,
    checksum   text        NOT NULL,
    applied_at timestamptz NOT NULL DEFAULT now()
);

-- app/db/migrations/001_extensions.sql
CREATE EXTENSION IF NOT EXISTS vector;
```
No user tables and no indexes in this phase.

## 5. Build order

Each step ends with `check.ps1` (or, before it exists, ruff + pyright + pytest) green, and is one commit. Commits are made only when you ask.

| # | Step | Gate item |
|---|---|---|
| 1 | Save this plan to `docs/phase_plans/phase_0.md` + PDF | - |
| 2 | Commit the existing work in logical commits (list below); add `.gitattributes`; track `tests/` | G2 |
| 3 | `docker-compose.yml`, test database, `asyncpg`, `pool.py` | G1 |
| 4 | Migration runner, `001_extensions.sql`, runner tests | G1 |
| 5 | Table convention checker and its tests | G2 |
| 6 | New settings, `startup_checks.py`, `.env.example` | G2 |
| 7 | `bootstrap.py`, lifespan, dependencies, WhatsApp client fix | G2 |
| 8 | Admin key, docs flag, CORS removed, health split | G2 |
| 9 | Webhook fixes | G2, G3 |
| 10 | Throttle move | G2 |
| 11 | Empty worker, log file | G4 |
| 12 | `check.ps1`, `dev.ps1` | G2 |
| 13 | ~~`run_service.ps1`, `install_tasks.ps1`, power settings, Autologon~~ Dropped by D4: built, tested, deleted | G4 |
| 14 | `llm_smoke.py`, `docs/llm_limits.md` | G5 |
| 15 | `docs/meta_notes.md`, runbook, README and development guide | - |
| 16 | Gate run and `docs/phase_reports/phase_0.md` | all |

Proposed commits for step 2 (existing work, no code changes):
1. Python 3.11 minimum, pyyaml, `uv.lock`, the `UTC` import.
2. Chat interface for the AI clients (`base.py`, Gemini, OpenAI, Claude clients, Gemini default model).
3. Bot core (`app/bot/`).
4. Eval harness and scripts (`evals/`, `scripts/`, `.gitignore` line for results).
5. Tests tracked (`.gitignore`, `tests/`).
6. Documents (behaviour spec, prompt workflow, the plans, README links). The three PDFs move from the project root to `docs/pdf/` and are committed (D3).

## 6. Tests

Unit and route tests (no database):

| ID | Test | Gate |
|---|---|---|
| U1 | Settings: defaults, four model roles, bad `APP_TIMEZONE` rejected | G2 |
| U2 | Startup guard: no app secret outside testing fails; testing passes; no `DATABASE_URL` fails; short admin key fails; all problems listed in one error | G2 |
| U3 | Webhook: body that is not JSON returns 200 `ignored` | G2 |
| U4 | Webhook: JSON of the wrong shape, a JSON list, wrong `object` return 200 `ignored` | G2 |
| U5 | Webhook: missing signature 403; wrong signature 403; no secret configured 403 | G2 |
| U6 | Webhook: valid message returns 200; the log has the message ID and no message text | G2, G3 |
| U7 | Admin: both routes refuse with no key, wrong key, and when no key is configured; accept the right key | G2 |
| U8 | Health: public reply has only status and version; details and connectivity need the key | G2 |
| U9 | `/docs`, `/redoc`, `/openapi.json` are 404 by default and 200 with the flag | G2 |
| U10 | No CORS headers on a cross-site request | G2 |
| U11 | WhatsApp client: two sends over one shared client both work; the client is still open | G2 |
| U12 | Throttle tests (the 4 existing ones, new location) | G2 |
| U13 | Migration files: sorted by number; bad name rejected; repeated number rejected; same checksum for CRLF and LF | G1 |
| U14 | Log file handler redacts keys like the console handler | G2 |
| - | All 135 existing tests still pass (adjusted for the admin key and injected client) | G2 |

Database tests (`tests/db/`, real Postgres, `wa_agent_test`). Runner tests work in a throwaway schema each; if Postgres is not reachable they fail with "run docker compose up -d", they are never skipped.

| ID | Test | Gate |
|---|---|---|
| D1 | Empty database: all migrations applied and recorded | G1 |
| D2 | Second run applies nothing and raises nothing | G1 |
| D3 | A failing migration leaves no table and no row; earlier ones stay | G1 |
| D4 | An applied file edited later is refused | G1 |
| D5 | A pending file numbered below an applied one is refused | G1 |
| D6 | Two runners at the same time: each migration applied once | G1 |
| D7 | `assert_schema_current` raises while something is pending, passes after | G1, G4 |
| D8 | Convention checker on temporary tables: direct cascade passes; chain passes; foreign key without cascade fails; no foreign key fails; allow-listed table passes | G2 |
| D9 | The real schema passes the convention check | G2 |
| D10 | Pool: connects, `SELECT 1`, a `jsonb` value round-trips, closes | G1 |
| D11 | Fixtures refuse a database whose name does not end in `_test` | G2 |

No evals are added in this phase. The language evals are not rerun, because no prompt or model changes.

## 7. Test data

- Two webhook sample files in `tests/fixtures/`: a real-shaped text message and a delivery-status event (numbers replaced by test values).
- Fixture migration folders for the runner tests (good set, failing file, bad name, repeated number).
- No eval scenarios.

## 8. Your actions

| When | Action |
|---|---|
| Mon 7 Dec | Approve this plan. Start Docker Desktop and turn on "start when you sign in" |
| Mon 7 Dec | Ask the owner for the tunnel (done on 8 Dec) |
| Tue 8 Dec | Add `POSTGRES_PASSWORD`, `DATABASE_URL`, `TEST_DATABASE_URL`, `ADMIN_API_KEY` to `.env` (I give the exact lines; the values are yours) |
| Wed 9 Dec | Owner fixes the tunnel service (3.9 step 4). Pause the Vercel project. Confirm the payment method in Meta. Approve the WABA subscription call |
| Thu 10 Dec | Read the limits from AI Studio for me. Check the Gujarati and Hindi template text, then submit the 6 template versions. Point the Meta webhook at the tunnel |
| Fri 11 Dec | Reboot test together. Send one real WhatsApp message. Read the phase report |

## 9. Decisions, risks and open questions

**Decisions you made on 7 Dec**

- **D1. Sign-in after a reboot:** automatic sign-in plus an immediate screen lock. The gate is met as written. The Windows password is stored on the PC in protected form.
- **D2. Smaller public surface:** both additions. The public health reply shows only status and version, and the tunnel publishes only the webhook path. Recorded here and in the phase report; the main plan stays at 1.1.
- **D4 (8 Dec). No automatic start:** you prefer to start the API yourself after a reboot. Gate G4 changes accordingly (section 11). Autologon, the lock-screen task and the power changes are dropped.
- **D3. PDFs:** moved to `docs/pdf/` and committed. New phase-plan PDFs sit next to their `.md` file.
- **WhatsApp number:** already on the Cloud API; no registration work this week.
- **Domain (8 Dec):** use `chat.vunarc.com` through a tunnel in the owner's Cloudflare account. Development continues without waiting for the tunnel.

**Still open (answers needed during the week, none blocks the start)**

- Tunnel service fixed by the owner (3.9 step 4).
- Vercel project paused.
- Gujarati and Hindi template wording. (Thu)

**Risks**

| Risk | What we do |
|---|---|
| The owner is not available to fix the tunnel this week | Code work does not depend on it; G3 waits and is closed when it is fixed, noted in the report |
| The old Vercel deployment stays open with working keys | Paused by you; until then its open routes can send messages and spend model credits |
| A Meta app in development mode may not deliver real messages to the webhook | If no message arrives, switch the app to Live (needs a privacy policy address); checked on day 4, not on day 5 |
| Templates rejected or re-classed as marketing | Fixed closing line added; a second wording is ready for `update_v1`; resubmission does not block the phase because the gate asks for "submitted" |
| Cloudflare challenges Meta's calls | Skip rule, Bot Fight Mode off, Security Events checked with a real call |
| Windows Update restarts the PC at night | The bot stays down until you sign in and start it (D4); Meta retries messages for a while |
| The strong Gemini model has about 20 calls a day | Smoke run for it on its own day; budgets in `llm_limits.md` |
| Postgres 18 image details | Persistence test in step 3; fall back to 17 |

**Changes against the main plan, for the phase report**
- Minor: closing line in `reminder_v1`; `worker_main.py` arrives as an empty shell one phase early; `tzdata`, `.gitattributes`, log file, two service scripts, `docs/meta_notes.md`; test count is 135, not 112.
- Small (agreed in D2; recorded here, main plan unchanged): health split and tunnel path limit.
- Domain: `chat.vunarc.com` in the company's Cloudflare account instead of a new `bot.<your-domain>`.

## 10. Day-by-day schedule

| Day | Me | You |
|---|---|---|
| Mon 7 Dec | This plan; after approval steps 1 and 2 | Approve; Docker Desktop; ask the owner for the tunnel |
| Tue 8 Dec | Steps 3 to 6 (Postgres, runner, convention test, config) | `.env` values |
| Wed 9 Dec | Steps 7 to 12 (services, doors, webhook, throttle, worker, scripts) | Tunnel fix by the owner; Vercel paused; Meta payment method |
| Thu 10 Dec | Steps 13 to 15 (auto-start, smoke script, limits, Meta notes, docs); webhook handshake through the tunnel | AI Studio limits; templates; webhook in Meta |
| Fri 11 Dec | Step 16: gate run, fixes, phase report | Reboot test; real message; read the report |

## 11. Done when (the gate) and how each item is verified

- [ ] **G1** A clean checkout plus `docker compose up -d` plus the migrate command gives a working database.
  *Check:* fresh `git clone` into a temporary folder, its own Compose project name and port 5433, `python -m app.db.migrate`, then `--status` shows 001 applied and `SELECT extname FROM pg_extension` shows `vector`. The temporary project is removed afterwards; the real volume is not touched.
- [ ] **G2** `scripts/check.ps1` is green (ruff, format, pyright, all unit and database tests).
- [ ] **G3** Meta's webhook verification succeeds through `chat.vunarc.com`, and a real WhatsApp message shows up in the log with a valid signature.
  *Check:* Meta dashboard shows the webhook verified; the API log shows the message ID line for a message sent from your phone; `https://chat.vunarc.com/docs` returns 404; the send route without a key returns 401.
- [ ] **G4** (changed by D4) After a reboot and sign-in, the tunnel and the database come back by themselves, and the API and worker start with one command each.
  *Check:* restart Windows and sign in. Then: `Get-Service cloudflared` is Running, `docker compose ps` shows Postgres healthy, the API starts with the runbook command, the handshake URL answers through the tunnel, and the worker prints "worker ready".
- [ ] **G5** The smoke script passes (cases 1 to 5 and 8; 6 and 7 recorded), the limits and gate budgets are in `docs/llm_limits.md`, the 6 template versions are submitted, and your website still loads.
- [ ] `docs/phase_reports/phase_0.md` is written with the results and every change listed above.
