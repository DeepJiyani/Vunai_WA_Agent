# Runbook

How to set up, run, check and recover WA_Agent on the development PC. Commands run in PowerShell from the project folder.

## 1. First setup on a new checkout

1. Install Docker Desktop (start at sign-in on), `uv`, and Python 3.11 or newer.
2. Copy `.env.example` to `.env` and fill in the Meta and Gemini values.
3. `uv sync`
4. `uv run python -m scripts.init_env` adds a random database password, both database URLs and an admin key if they are missing. It never prints them; read them from `.env` when needed.
5. `docker compose up -d --wait` starts Postgres. The first start also creates the `wa_agent_test` database.
6. `uv run python -m app.db.migrate` applies the migrations.
7. `scripts\check.ps1` should end with "All checks passed."

## 2. Everyday commands

| Task | Command |
|---|---|
| Start everything for development (API with auto-reload, worker) | `scripts\dev.ps1` |
| All checks (lint, format, types, tests) | `scripts\check.ps1` |
| Migration status / apply | `uv run python -m app.db.migrate --status` / `uv run python -m app.db.migrate` |
| New migration | Add `app/db/migrations/NNN_name.sql` with the next number. Never edit a file that has been applied |
| Gemini capability check | `uv run python -m scripts.llm_smoke --model <id>` (about 8 calls) |
| Terminal chat with the bot prompt | `uv run python -m scripts.chat_cli` |
| Plan or report as PDF | `scripts\md_to_pdf.ps1 docs\phase_plans\phase_N.md` |

Admin routes need the header `X-Admin-Key: <ADMIN_API_KEY from .env>`. Without it, `GET /api/v1/health` shows only status and version. `/docs` exists only when `DOCS_ENABLED=true` (keep it off while the tunnel runs).

## 3. After a reboot

| Part | How it starts |
|---|---|
| Cloudflare tunnel | By itself: Windows service `cloudflared`, starts at boot |
| Postgres | By itself, once you sign in: Docker Desktop starts at sign-in and the container has `restart: unless-stopped` |
| API | **By hand** (decided 8 December 2026): open a terminal in the project folder and run the command below |
| Worker | By hand from Phase 1, in a second terminal (Phase 0's worker does no work yet) |

```powershell
uv run uvicorn app.main:app --host 127.0.0.1 --port 8000 --no-access-log
uv run python -m app.worker_main        # from Phase 1, in a second terminal
```

Always keep `--no-access-log`: uvicorn's access log would write the webhook verify token from Meta's handshake URL into the terminal and logs. `scripts\dev.ps1` starts Postgres, migrates and opens both in their own windows.

If the API refuses to start with "Pending migrations", run `uv run python -m app.db.migrate` first.

While the PC is off, asleep, or the API is not running, Meta keeps retrying messages for a while; nothing is answered until the API runs again.

## 4. Logs

| File | Contents |
|---|---|
| The terminal running the API or worker | Everything, as it happens |
| `data\logs\api.log`, `data\logs\worker.log` | Only when `LOG_DIR=data/logs` is set in `.env`: the same lines, rotating (10 MB x 5), keys redacted |
| `docker compose logs postgres` | Postgres |
| Event Viewer → Windows Logs → Application, source `cloudflared` | Tunnel |

Message text is never written to the logs; message IDs and the last four digits of the sender are.

## 5. Checks when something is wrong

| Symptom | Check |
|---|---|
| Nothing answers on `chat.vunarc.com` | `Get-Service cloudflared` is Running; `curl.exe -s -o NUL -w "%{http_code}" https://chat.vunarc.com/api/v1/whatsapp/webhook` gives 422 (app answers; the query parameters are missing) or 502 (tunnel up, app down or wrong service URL) |
| 502 through the tunnel | Is anything listening? `Get-NetTCPConnection -LocalPort 8000 -State Listen`. The tunnel's service must be `http://localhost:8000` (set by the owner in Cloudflare) |
| API or worker will not start | Read the terminal. "Pending migrations" means run the migrate command; "Cannot start" lists missing settings |
| Database not reachable | `docker compose ps`; Docker Desktop running? |
| Meta sends nothing | `GET /<WABA_ID>/subscribed_apps` must list our app (see `docs/meta_notes.md`) |
| Bot stops answering mid-day | Gemini daily limit (`docs/llm_limits.md`); it resets at 1:30 PM India time |

## 6. Data and the Postgres container

- All data lives in the Docker volume `wa_agent_pgdata`. Recreating the container (Docker sometimes does this after a compose change) keeps the data.
- `docker compose down` keeps the data. **`docker compose down -v` deletes it.** Never use `-v` on the real database.
- Backups and restore drills start in Phase 11.
