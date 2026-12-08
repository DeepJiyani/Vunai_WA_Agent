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
| Invite a number / list users | `uv run python -m scripts.add_user --phone 9198XXXXXXXX` / `--list` (section 3) |
| Post a signed test message to the local API | `uv run python -m scripts.simulate_webhook --text "kem cho" --from 9198XXXXXXXX` |
| Plan or report as PDF | `scripts\md_to_pdf.ps1 docs\phase_plans\phase_N.md` |

Admin routes need the header `X-Admin-Key: <ADMIN_API_KEY from .env>`. Without it, `GET /api/v1/health` shows only status and version. `/docs` exists only when `DOCS_ENABLED=true` (keep it off while the tunnel runs).

## 3. Who the bot answers

Only invited numbers are served (decision D2, 8 December 2026). A message from any other number is ignored completely: it gets no reply, no "read" mark, no model call, and nothing about it is stored or logged. Chats that people handle by hand on the same WhatsApp number are not touched.

| Task | Command |
|---|---|
| Invite a number | `uv run python -m scripts.add_user --phone 9198XXXXXXXX [--name "Name"] [--language gu]` |
| Block a number (it is ignored from then on) | `uv run python -m scripts.add_user --block 9198XXXXXXXX` |
| Invite a blocked number again | `uv run python -m scripts.add_user --unblock 9198XXXXXXXX` |
| See everyone and their status | `uv run python -m scripts.add_user --list` |

- Numbers are digits with the country code, no `+`.
- An invited number becomes `active` with its first message.
- `--language` only sets the language of the fixed messages (for example "limit reached"). Normal replies follow the language the user writes in.

**Sending a message by hand.** `POST /api/v1/whatsapp/messages/text` (admin key needed) with `{"recipient": "9198XXXXXXXX", "message": "..."}` queues the text and answers 202. The worker sends it, so the worker must be running. The recipient must be an invited or active user (otherwise 404). If the user has not written in the last 24 hours, the message waits and goes out when they next write.

## 4. Starting after a reboot

| Part | How it starts |
|---|---|
| Cloudflare tunnel | By itself: Windows service `cloudflared`, starts at boot |
| Postgres | By itself, once you sign in: Docker Desktop starts at sign-in and the container has `restart: unless-stopped` |
| API | **By hand** (decided 8 December 2026): open a terminal in the project folder and run the command below |
| Worker | **By hand**, in a second terminal. It answers the messages; without it they are saved and wait |

```powershell
uv run uvicorn app.main:app --host 127.0.0.1 --port 8000 --no-access-log
uv run python -m app.worker_main        # in a second terminal
```

The worker says `worker ready` when it is running. Only one worker runs per PC: a second one stops at once with "Another worker is already running". Stop it with Ctrl+C; a reply that is being sent at that moment is finished first.

Always keep `--no-access-log`: uvicorn's access log would write the webhook verify token from Meta's handshake URL into the terminal and logs. `scripts\dev.ps1` starts Postgres, migrates and opens both in their own windows.

If the API refuses to start with "Pending migrations", run `uv run python -m app.db.migrate` first.

What happens to messages while something is down:

| What is down | What happens |
|---|---|
| The worker only | The API saves every message. The worker answers them when it starts, and tells the user it is answering late if more than 15 minutes passed |
| The API, or the whole PC (off or asleep) | Meta keeps the messages and sends them again for some time after the API is back; then the worker answers them |
| The worker crashes in the middle of a reply | After a restart the user still gets exactly one reply. The one case that can produce a duplicate: Meta accepted the message, its answer was lost, and no status update arrived |

### Trying it without WhatsApp or model calls

Set `LLM_PROVIDER=fake` and `WHATSAPP_DRY_RUN=true` in `.env`, start the API and the worker, and post a test message from an invited number:

```powershell
uv run python -m scripts.simulate_webhook --text "kem cho" --from 9198XXXXXXXX --burst 3
```

The reply is printed in the worker's terminal (`[dry run] to ...XXXX: ...`) and nothing is sent to Meta. Use a test number for this, not a real user's: the test messages are stored in that user's history. Set both values back afterwards.

## 5. Logs

| File | Contents |
|---|---|
| The terminal running the API or worker | Everything, as it happens |
| `data\logs\api.log`, `data\logs\worker.log` | Only when `LOG_DIR=data/logs` is set in `.env`: the same lines, rotating (10 MB x 5), keys redacted |
| `docker compose logs postgres` | Postgres |
| Event Viewer → Windows Logs → Application, source `cloudflared` | Tunnel |

Message text is never written to the logs; message IDs and the last four digits of the sender are.

## 6. Checks when something is wrong

| Symptom | Check |
|---|---|
| Nothing answers on `chat.vunarc.com` | `Get-Service cloudflared` is Running; `curl.exe -s -o NUL -w "%{http_code}" https://chat.vunarc.com/api/v1/whatsapp/webhook` gives 422 (app answers; the query parameters are missing) or 502 (tunnel up, app down or wrong service URL) |
| 502 through the tunnel | Is anything listening? `Get-NetTCPConnection -LocalPort 8000 -State Listen`. The tunnel's service must be `http://localhost:8000` (set by the owner in Cloudflare) |
| API or worker will not start | Read the terminal. "Pending migrations" means run the migrate command; "Cannot start" lists missing settings |
| Database not reachable | `docker compose ps`; Docker Desktop running? |
| Meta sends nothing | `GET /<WABA_ID>/subscribed_apps` must list our app (see `docs/meta_notes.md`) |
| Messages arrive but nobody is answered | Is the worker running and did it say `worker ready`? Is the number invited (`add_user --list`)? |
| Worker says "Another worker is already running" | A worker is still open in another terminal. Close it, or wait a few seconds after closing it |
| Users get "I've reached today's limit" | Gemini daily limit (`docs/llm_limits.md`); it resets at 1:30 PM India time (12:30 PM during US summer time). The worker log says "calls for today are used up" |
| Users get "Sorry, I couldn't reply just now" | The model failed three times for that message, or the same message made three turns fail. Look for `no reply from the model` or `gave up after 3 attempts` in the worker log |
| A reply never reached the user | `SELECT id, kind, status, send_attempt, error FROM outbound_messages ORDER BY id DESC LIMIT 10;` Status `held`: the 24-hour window was closed, it goes out when the user writes. `failed`: Meta refused it (`error` has Meta's code). `unknown`: it could not be confirmed whether it arrived |
| Worker log says "could not connect" for sends | No internet, or Meta unreachable. The reply is retried after 5, 15, 45 and 135 seconds, then marked `failed` |
| Model calls look too many | `SELECT purpose, status, count(*) FROM llm_calls WHERE started_at > now() - interval '1 day' GROUP BY 1, 2;` |

## 7. Data and the Postgres container

- All data lives in the Docker volume `wa_agent_pgdata`. Recreating the container (Docker sometimes does this after a compose change) keeps the data.
- `docker compose down` keeps the data. **`docker compose down -v` deletes it.** Never use `-v` on the real database.
- Backups and restore drills start in Phase 11.
