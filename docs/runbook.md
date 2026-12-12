# Runbook

How to set up, run, check and recover WA_Agent on the development PC. Commands run in PowerShell from the project folder.

## 1. First setup on a new checkout

1. Install Docker Desktop (start at sign-in on), `uv`, and Python 3.11 or newer.
2. Copy `.env.example` to `.env` and fill in the Meta and Gemini values.
3. `uv sync`
4. `uv run python -m scripts.init_env` adds a random database password, both database URLs, an admin key and `DATA_HASH_KEY` if they are missing. It never prints them; read them from `.env` when needed. The worker does not start without `DATA_HASH_KEY` (section 7).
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
| Terminal chat with the bot prompt | `uv run python -m scripts.chat_cli`; with the tools as on WhatsApp: `--agent` (a throwaway schema of the test database; the tool calls are shown under each reply) |
| Invite a number / list users | `uv run python -m scripts.add_user --phone 9198XXXXXXXX` / `--list` (section 3) |
| Post a signed test message to the local API | `uv run python -m scripts.simulate_webhook --text "kem cho" --from 9198XXXXXXXX` |
| What the bot remembers about a user (sessions, summaries, facts) | `uv run python -m scripts.memory --phone 9198XXXXXXXX --show` |
| Close a user's open session now instead of after 45 minutes | `uv run python -m scripts.memory --phone 9198XXXXXXXX --close-now` (the worker closes it once the user has been quiet for 2 minutes) |
| Language evals / memory evals (real model) | `uv run python -m scripts.run_evals` (about 130 calls; through the agent loop with the tools, `--no-tools` without) / `uv run python -m scripts.run_memory_evals` (about 60 calls and 12 embeddings) |
| Agent evals: which tools the model uses (real model) | `uv run python -m scripts.run_agent_evals` (30 scenarios, about 80 calls; `--scenario ID ...` for some, `--resume` to continue) |
| Rerun evals without new calls for unchanged requests | add `--cache` to `run_evals` or `run_agent_evals` (answers kept in `evals/cache`) |
| What the agent did for a user (tool calls) | `SELECT r.id, r.status, r.digest, c.name, c.status FROM agent_runs r LEFT JOIN tool_calls c ON c.run_id = r.id WHERE r.user_id = <id> ORDER BY r.id DESC, c.step, c.position LIMIT 20;` |
| Time-phrase evals: does "kal savare 8" become the right reminder (real model) | `uv run python -m scripts.run_time_evals` (60 phrases, about 120 calls, clock fixed at Thursday 10 December 2026, 7:30 PM; `--phrase ID ...`, `--resume`) |
| A user's reminders and what fired | Section 8 |
| Templates: review status, wording, submit | `uv run python -m scripts.templates --status` / `--show NAME` / `--submit NAME` (submit only at the owner's word) |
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

**What users can do themselves.** A command counts only when it is the whole message (any capitals, end punctuation allowed). Code answers it with a fixed text; the model never sees it.

| User sends | What happens |
|---|---|
| `STOP` (or `stop karo`, `bandh karo`, `બંધ કરો`, `बंद करो`) | One fixed text, then status `stopped`: they are ignored like a number that was never invited. Their data stays |
| `START` (or `shuru karo`, `શરૂ કરો`, `शुरू करो`) | A stopped user is active again and gets a "welcome back" text. From an active user it is ordinary chat |
| `DELETE MY DATA` (or `mera data delete karo`, `મારો ડેટા ડિલીટ કરો`, ...) | A text says what will be deleted and asks for YES within 10 minutes. Anything else cancels it |
| `YES` right after that | A last text goes out, then the user's row and every row about them are deleted. A keyed hash of the number stays in `deleted_contacts` |

- `add_user --phone` keeps a stopped number stopped and says so. `--force` makes it active again.
- `add_user --phone` refuses a number that asked for deletion. `--force` invites it again and removes its marker. Only do that when the person asks to come back.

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
| The Gemini key was replaced | Restart the API and the worker. The bot does not count the day's calls itself: it sends the limit message only when Gemini refuses. A key from **another** Google Cloud project has its own daily limit; a new key in the same project shares the old one's |
| Worker says `DATA_HASH_KEY` is missing or too short | Run `uv run python -m scripts.init_env`. Never replace an existing key (section 7) |
| The bot does not remember something | `scripts.memory --show`. A session is closed 45 minutes after the user's last message, and only once they have been quiet for 2 minutes; until then its messages are still in the prompt. `closed ... without a summary` gives the reason. A failed close is tried again after 2 minutes, then 10 minutes; the third failure closes it without a summary. On a used-up day it waits for the reset |
| A user says they sent STOP and still get messages | `add_user --list` shows `stopped`? Only the exact command counts; "please stop" is chat, and the bot then tells them the exact word |
| The bot says it saved or forgot something | Check the journal (section 2, "What the agent did"). Each tool call has one row: `done`, `failed` (nothing happened, `error_code` says why), or `rejected` (code refused it). The arguments are kept only redacted (for `remember`: kind and length, never the text) |
| Users get "this needed too many steps" or "this took too long" | A run hit 8 model calls or 150 seconds of work (`AGENT_MAX_MODEL_CALLS`, `AGENT_MAX_WORK_SECONDS`). The text lists what was done before it stopped. `agent_runs.status` is `step_limit` or `time_limit` |
| A worker stopped in the middle of a tool run | Nothing to do: the next turn carries the run on from the journal, runs no tool twice and sends one reply. An open run shows as `status = 'running'` in `agent_runs` |
| A reminder did not arrive | Section 8. Is the worker running? `reminder_occurrences` has a row for each that fired; `missed` means the worker was down more than 6 hours past its time. A reminder outside the 24-hour window goes as the `reminder_v1` template: `failed` with Meta's code in `outbound_messages.error` points at the template or the payment method |
| A repeating reminder stopped by itself | Its user sent nothing for 3 days (section 8). `reminders.stop_reason` is `no_answer` or `no`. The user can ask the bot to start it again |

## 7. Data and the Postgres container

- All data lives in the Docker volume `wa_agent_pgdata`. Recreating the container (Docker sometimes does this after a compose change) keeps the data.
- `docker compose down` keeps the data. **`docker compose down -v` deletes it.** Never use `-v` on the real database.
- Backups and restore drills start in Phase 11.
- **Retention.** Daily housekeeping deletes messages older than `MESSAGE_RETENTION_DAYS` (90) once their session is closed, with their inbox entries and send records, and old fixed texts, and finished agent runs with their tool calls after the same 90 days. Summaries and facts stay until the user deletes their data or asks the bot to forget one.
- **`DATA_HASH_KEY`** makes the deletion markers. If it changes, old markers no longer match any number, so `add_user` would invite a deleted number without a warning. Keep it with the backups of `.env`, and never replace it.
- **Reminders.** Housekeeping deletes a reminder 30 days after it was stopped (`REMINDER_STOPPED_KEEP_DAYS`), and finished or cancelled ones after the 90 days of message retention, each with its occurrences.

## 8. Reminders (Phase 4)

Users set, list, change, cancel and snooze reminders by asking the bot; the model uses the reminder tools, and code checks every time (in the future, at most a year ahead, repeats at least 15 minutes apart, at most 100 per user). The worker fires them: there is no separate process.

| What happens | How |
|---|---|
| A reminder is due, the user wrote in the last 24 hours | A message with three buttons: Done, Snooze 10 min, Snooze 1 hour. Code handles a press; the model never sees it |
| A reminder is due, the window is closed | The `reminder_v1` template (Utility). It has no buttons; the user can still answer "done" or "snooze 1 hour" in words |
| The worker was down when it was due | Up to 6 hours late (`REMINDER_LATE_HOURS`): sent with a line saying when it was due. Later: stored as `missed`, and listed in one fixed text before the reply to the user's next message. A repeat goes on from its next time; the ones in between are not sent in a burst |
| A repeating reminder, and the user has sent nothing for 3 days (`REMINDER_SILENCE_DAYS`) | With `REMINDER_CHECK_TEMPLATE` set: that occurrence asks "keep getting it?" with Yes and No; no answer in 12 hours (`REMINDER_ANSWER_HOURS`) or No stops it. **Empty (the default)**: it stops at once. Either way the user is told once, on their next message, and can ask for it back |

Useful queries (`docker compose exec postgres psql -U wa_agent wa_agent`):

```sql
-- A user's reminders
SELECT id, text, repeat, repeat_every, next_at, status, stop_reason FROM reminders WHERE user_id = <id> ORDER BY id;
-- What fired, and whether it was pressed Done
SELECT r.text, o.due_at, o.outcome, o.done_at FROM reminder_occurrences o JOIN reminders r ON r.id = o.reminder_id WHERE o.user_id = <id> ORDER BY o.id DESC LIMIT 20;
-- Reminders waiting for their time
SELECT id, kind, due_at, status FROM jobs WHERE kind IN ('reminder', 'reminder_answer') AND status = 'pending' ORDER BY due_at;
```

### The reminder soak

`scripts/soak_reminders.py` runs the real worker for 72 hours (checks at 24 hours and at the end) against a stand-in Meta server and the fake model, in its own schema of the test database: 50 reminders, one forced kill, the silence rule for two users who wrote 25 hours before the start. No message reaches a phone and no model call is made. It runs from its own worktree, so work in the project folder does not change the code under test:

```powershell
git worktree add --detach ..\WA_Agent_soak HEAD
cd ..\WA_Agent_soak; uv sync
# TEST_DATABASE_URL comes from the project's .env; the worktree has no .env
$env:TEST_DATABASE_URL = ((Get-Content ..\WA_Agent\.env | Where-Object { $_ -like 'TEST_DATABASE_URL=*' }) -replace '^TEST_DATABASE_URL=', '')
uv run python -m scripts.soak_reminders --hours 72 --check-at 24
```

It writes `soak_results\<schema>\report.md`, `progress.log`, `worker.log` and `meta.jsonl` in the worktree, and keeps the PC awake while it runs (for its own process only). A check that fails keeps the schema for a look; otherwise it is dropped. Remove the worktree afterwards with `git worktree remove ..\WA_Agent_soak`.

## 9. Web search (Phase 5)

- **Key.** `TAVILY_API_KEY` in `.env`; without it the web tools are not offered. The firewall reads results with `FIREWALL_MODEL` and, when that model is overloaded, with `FIREWALL_FALLBACK_MODEL` (Phase 6). A reply makes at most 3 web calls. Limits: `SEARCH_MONTHLY_LIMIT` (900 a month, under Tavily's free 1,000), `WEB_USER_DAILY_LIMIT` (20 web calls per user a day).
- **Searches this month:** `SELECT * FROM search_usage ORDER BY month DESC;` Compare with the usage page of the Tavily account.
- **What a run read:** `SELECT r.id, r.read_outside, c.name, c.status, c.error_code FROM agent_runs r JOIN tool_calls c ON c.run_id = r.id ORDER BY r.id DESC LIMIT 20;` A WRITE refused with `outside_content_read` is the taint rule working.
- **Web evals:** `uv run python -m scripts.run_web_evals --set injection` (stand-in web, gate G1) and `--set facts` (real Tavily, about 30 searches, gate G2). The facts report is judged into `judged.json` next to it.

| Symptom | Likely cause | Fix |
|---|---|---|
| The bot says it can't search | No `TAVILY_API_KEY`, or the key was refused (log: "Search refused the API key") | Set or renew the key; restart the worker |
| "No more web searches this month" | `search_usage` reached `SEARCH_MONTHLY_LIMIT`, or Tavily answered 432/433 | Wait for the month, or raise the limit if the plan allows |
| A page "could not be read" | Not public, too large, not HTML or plain text, or needs JavaScript | Expected; the snippets usually answer |

## 10. Tasks and approvals (Phase 6)

- **Settings.** `UPDATE_TEMPLATE` (empty: a result that lands outside the 24-hour window waits for the user's next message; `update_v3` once Meta approves it). Budgets are fixed in `app/tasks/states.py`: 3 open tasks per user, 40 model calls and 7 days per task, follow-ups at least 15 minutes apart, at most one progress message per task every 10 minutes.
- **Open tasks and their runs:** `SELECT t.id, t.goal, t.status, count(r.id) AS runs FROM tasks t LEFT JOIN agent_runs r ON r.task_id = t.id GROUP BY t.id ORDER BY t.id DESC;`
- **Approvals:** `SELECT id, tool, status, summary, expires_at FROM approvals ORDER BY id DESC LIMIT 20;` `waiting` is shown to the user with Approve and Cancel; `running` means the approved call has started and not yet been recorded (one older than an hour is marked failed by the expiry job).
- **Questions waiting for the user:** `SELECT id, task_id, kind, status, expires_at FROM pending_inputs ORDER BY id DESC LIMIT 20;` A code (OTP) answer is stored only until the task's run uses it; the chat history shows `[otp]`.
- **Stop everything a user's tasks are doing:** the user sends `STOP ALL` (also "badhu bandh karo", "sab band karo"). Reminders are not touched; the privacy STOP still stops the bot.
- **Task evals:** `uv run python -m scripts.run_task_evals` (20 goals, stand-in web, moving clock; gate G1 is 16). `--goal <id>` runs one; `--resume <folder>` finishes an interrupted run.

| Symptom | Likely cause | Fix |
|---|---|---|
| A task never wakes | The `task_wake` job failed or was cancelled | `SELECT * FROM jobs WHERE kind = 'task_wake' ORDER BY id DESC LIMIT 5;` and the worker log |
| An approval press says it is no longer active | It expired (15 minutes after delivery), was decided, or its task closed | Expected; the user asks again |
| A task ended "failed" with "used its budget" | 40 model calls or 7 days reached | Expected; the user can start a narrower task |

## 11. Vault and Google account (Phase 7)

- **Master key.** `uv run python -m scripts.vault_key --new` writes `VAULT_MASTER_KEY` into `.env` once and prints nothing. Keep **one offline copy** (a password manager or paper): without it no stored secret (Google tokens, site logins, waited-for codes) can be read, and nobody can recover it. `--status` shows which master key wraps how many user keys. The worker refuses to start when vault items exist and the key is missing or wrong.
- **Rotating the master key.** Move the current value to `VAULT_MASTER_KEY_OLD`, run `uv run python -m scripts.vault_key --rotate` (a new key; every user key re-wrapped in one transaction; items untouched), restart the API and worker, replace the offline copy, then empty `VAULT_MASTER_KEY_OLD`.
- **Google client.** `GOOGLE_CLIENT_ID` and `GOOGLE_CLIENT_SECRET` in `.env`, from a Web OAuth client in the Google Cloud project, with the redirect `https://chat.vunarc.com/connect/google/callback`. The consent screen is in Testing with the test account as a test user, so Google ends a connection after 7 days.
- **Tunnel routes.** Cloudflare (Networks, Tunnels, the tunnel, Routes) must publish three paths of `chat.vunarc.com`, each to the service HTTP `localhost:8000`: `^/api/v1/whatsapp/webhook$`, `^/l/` (one-time links) and `^/connect/google/callback$`. Check: `curl.exe -s -o NUL -w "%{http_code}" https://chat.vunarc.com/l/x` gives 410 (the app answered: unknown link); an empty 404 means the route is missing.
- **Settings.** `LINK_TTL_MINUTES=10`, `LINKS_PER_DAY=5`, `CONFIRM_TTL_MINUTES=30` (a new connection or login waits this long for **Yes, it's me**), `UNDO_MINUTES=30`.
- **Connecting.** The user asks the bot ("connect my Google account"), opens the one-time link, presses the button, signs in at Google, then taps **Yes, it's me** in WhatsApp. **Reconnecting** after the 7-day end is the same; the bot offers the link when a Google tool finds the connection expired.
- **What is stored:** `SELECT kind, label, status, expires_at FROM vault_items ORDER BY created_at DESC;` and `SELECT provider, account_label, status, connected_at FROM connected_accounts;` Every read of a secret: `SELECT item_id, tool, read_at FROM vault_reads ORDER BY id DESC LIMIT 20;` (never the value).
- **Email evals.** `uv run python -m scripts.run_email_evals --set poisoned` (15 poisoned emails, gate G2) and `--set scenarios` (Calendar, Gmail and vault). A stand-in Google; nothing reaches a real account. `--case <id>` and `--resume <folder>` as for the other evals.

| Symptom | Likely cause | Fix |
|---|---|---|
| A link opens Cloudflare's blank 404 | The `^/l/` route is missing or mistyped in Cloudflare | Add it as above |
| Google says `redirect_uri_mismatch` | The redirect in the Google Cloud client differs | Set it to exactly `https://chat.vunarc.com/connect/google/callback` |
| The bot says Google is disconnected | The 7-day end of testing mode, or access withdrawn at Google | The user asks to connect Google again |
| The worker does not start: vault check failed | `VAULT_MASTER_KEY` missing or not the one that wrapped the keys | Restore it from the offline copy |

## 12. Browser (Phase 8)

- **What it is.** A separate process, `python -m app.browser_main`, takes the lookups the `browse` tool queues (`browser_runs`) and works them in a fresh Chromium, read-only, two at a time. It never sends WhatsApp messages: it stores the result (after the content firewall) and wakes the waiting task.
- **Turning it on.** Start the browser worker first, then set `BROWSER_ENABLED=true` in `.env` and restart the chat worker; only then does the agent get the `browse` tool. With it off, nothing is queued.
- **In the container (normal).** `docker compose --profile browser up -d --build`. The container gets only the database address, the Gemini key, the model and log settings: no WhatsApp, Google or vault keys. Logs: `docker compose logs -f browser`. Stop: `docker compose --profile browser stop browser`.
- **On Windows (debugging).** `uv run python -m app.browser_main --headed` shows the browser window. Chromium for Windows: `uv run playwright install chromium` once.
- **Network guard.** Every request of the browser goes through a small proxy in the same process: only ports 80 and 443, and only public addresses (the address it checked is the one it connects to). The main page must stay on the run's allowed sites; a form sent with POST, a buy, pay, book or sign-in click, and typing into a password or payment field are all refused.
- **Site policies.** `uv run python -m scripts.site_policy --list`; `--set <site> <full|read_only|assist|blocked> --note "..."`. Sites not listed are read-only. Banks, UPI apps, NPCI, UIDAI, income tax, DigiLocker and passport are blocked; IRCTC is assist (the user gets a link).
- **Settings.** `BROWSER_CONCURRENCY=2`, `BROWSER_MAX_STEPS=30`, `BROWSER_MAX_SECONDS=300`, `BROWSER_MAX_CALLS=25` (per run), `BROWSER_RUNS_PER_DAY=10` (per user, apart from the web search limit), `BROWSER_MODEL`.
- **A run that dies.** A run whose worker stopped, or whose browser crashed, is taken again once with a fresh browser; a second failure fails the run and the task hears so.
- **What happened in a run:** `SELECT id, status, steps, model_calls, fail_reason FROM browser_runs ORDER BY id DESC LIMIT 10;` and `SELECT step, action, outcome, url, note FROM browser_steps WHERE run_id = <id> ORDER BY attempt, step;` (the typed text and the answer are never stored in the steps).
- **Fixture evals.** `uv run python -m scripts.run_browser_evals --core` (12 tasks), without `--core` all 40 (gate G1), `--injection` the 10 poisoned pages (gate G4), `--task <id> --headed` to watch one. Local test sites only (`*.fixture.test`); calls count as eval calls.

| Symptom | Likely cause | Fix |
|---|---|---|
| The bot says it is looking something up, and nothing comes | The browser worker is not running | Start it, or set `BROWSER_ENABLED=false` |
| Runs fail with "the browser failed" | Chromium crashed twice (memory, or a page) | `docker compose logs browser`; restart the container |
| A site always fails | It blocks automated browsers, or needs a form | Set it to `assist`: the user gets the link |
