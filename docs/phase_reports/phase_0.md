# Phase 0 Report: Foundations

Written on Tuesday 8 December 2026. The detailed plan is `docs/phase_plans/phase_0.md`. The main plan stays at version 1.1.

Phase 0 was planned for 7 to 11 December. The building is finished and the gate was run on 8 December. One gate check is still open: the reboot test in G4, which needs you at the PC.

## 1. Gate results

| Item | Result | Evidence |
|---|---|---|
| **G1** A clean checkout gives a working database | **Passed** | Fresh `git clone` of commit `4ad6e1c` into a temporary folder, with its own Compose project (`wa_agent_gate`) on port 5433. `scripts.init_env` filled `.env`, `docker compose up -d --wait` came up healthy, and `python -m app.db.migrate` applied `001_extensions`. `--status` listed it as applied, and `psql` showed `vector 0.8.7` and both databases (`wa_agent` and `wa_agent_test`). The temporary project and its volume were then removed; the real volume `wa_agent_pgdata` was not touched |
| **G2** `scripts/check.ps1` is green | **Passed** | ruff check, ruff format check and pyright found 0 problems; pytest: **214 passed** (unit, route and database tests) |
| **G3** Webhook through `chat.vunarc.com`, real message logged | **Passed** | Meta's handshake through the tunnel returned the challenge. A "Hi" sent from a phone arrived with a valid signature; the log line has the message ID (`wamid.HBgM…`), the type and the sender's last four digits (`…0812`), and no message text. Through the tunnel, `/docs` and `/api/v1/health` return 404 (only the webhook path is published), and an unsigned POST to the webhook returns 403 |
| **G4** After a reboot and sign-in, the tunnel and database come back by themselves; the API and worker start with one command each | **Settings checked; reboot test open** | `cloudflared` is a Windows service, Running, start type Automatic. The Postgres container has `restart: unless-stopped`. **Docker Desktop's own "start when you sign in" setting reads off** (a Windows startup entry for it exists, but Docker follows its own setting), so please turn it on (section 5). The reboot test itself is listed in section 5 |
| **G5** Smoke test, limits, templates, website | **Passed, with notes** | Smoke test on `gemini-3.5-flash-lite`: all must-pass cases passed. Limits and gate budgets are in `docs/llm_limits.md`. All six template versions were submitted and **approved by Meta**; Meta moved `update_v1` from Utility to **Marketing** (section 4). Website: `vunarc.com` and `www.vunarc.com` have no web address in DNS, so there is no website on this domain to check; the nameserver move that this check was meant to guard against never happened |

## 2. What was built

**Database**
- PostgreSQL 18 with pgvector 0.8.7 in Docker, reachable only from this PC (127.0.0.1). It has two databases: `wa_agent` for real data and `wa_agent_test` for the tests.
- One connection pool (`app/db/pool.py`). Connections run in UTC and turn JSON columns into Python values automatically.
- A plain-SQL migration runner (`app/db/migrate.py`) with `--status` and `--test`:
  - it refuses a migration file that was edited after it was applied, one that is missing, or one numbered below an applied one;
  - two runners starting together cannot both apply migrations;
  - each migration runs in one transaction.
- The API and the worker refuse to start while a migration is pending.
- A table rule, checked by a test: every table that holds user data must be deleted together with its user, directly or through a chain of tables.

**Configuration and start-up**
- New settings:
  - the two database URLs and the public address;
  - the app time zone;
  - the model for each of the four roles;
  - the admin key, the docs switch and the log folder.
- Start-up checks list every missing or wrong setting in one error.
- `scripts/init_env.py` adds a random database password, both database URLs and an admin key to `.env`, without printing them.

**API safety**
- The two routes that send or generate (WhatsApp send, AI generate) need the `X-Admin-Key` header, compared in constant time.
- Without the key, the health route shows only status and version.
- `/docs` is off unless `DOCS_ENABLED` is set. The setting that let any website call the API (CORS) was removed.
- Webhook:
  - the signature is always checked;
  - a signed body that is not JSON, or is JSON in the wrong shape, is answered 200 and ignored instead of crashing;
  - message text is never logged.

**Structure**
- `app/bootstrap.py` builds the HTTP client, the WhatsApp service and the AI service once, for the API and the worker. A bug that closed the shared HTTP client after the first WhatsApp send is fixed.
- The request throttle moved from `evals/` into `app/integrations/throttle.py`.
- An empty worker (`python -m app.worker_main`) starts, checks the database once a minute, and shuts down cleanly.
- Logs can also go to rotating files; keys are hidden in them the same way as on screen.

**Tools and documents**
- Scripts:
  - `scripts/check.ps1` runs all the checks;
  - `scripts/dev.ps1` starts Postgres, migrates, and opens the API and the worker in their own windows;
  - `scripts/llm_smoke.py` tests what a Gemini model can do;
  - `scripts/md_to_pdf.ps1` makes the PDFs.
- New documents:
  - `docs/runbook.md`: setup, the start after a reboot, logs and troubleshooting;
  - `docs/llm_limits.md`;
  - `docs/meta_notes.md`.
- README, `docs/development.md` and `docs/architecture.md` were updated.

**Outside accounts**
- The tunnel `wa-agent` serves `chat.vunarc.com`, with only the webhook path published.
- The WhatsApp Business Account is subscribed to the app `WA_AGENT`.
- The six templates are approved.
- The Gemini key was checked with the smoke test.

**Commits** (local, not pushed):

| Commit | Content |
|---|---|
| `2956d10` | Line endings, Python 3.11 minimum, asyncpg, tzdata |
| `2834698` | Bot core, chat clients, eval harness |
| `ff43a1c` | Postgres in Docker, migration runner |
| `80a1131` | API safety, shared clients, worker |
| `dc07d42` | Test suite tracked and extended |
| `43ba77c` | Developer scripts |
| `067e460` | Plans, runbook, notes |
| `fbd293e` | Template notes |
| `4ad6e1c` | Gemini limits |

## 3. Tests

| | Before Phase 0 | After |
|---|---|---|
| Tests | 135 (not tracked in git) | 214 (tracked) |
| Database tests | none | the migration runner, the pool, the table rule, the worker heartbeat and the test-database guard, all against real Postgres |
| ruff | `app/` only | `app/` and `tests/` |

Every test in sections 6 U1 to U14 and D1 to D11 of the plan exists and passes. The database tests fail with a clear message when Postgres is not running; they are never skipped. No eval was rerun, because no prompt or model changed.

## 4. Changes against the plan

| Change | Size | Why |
|---|---|---|
| D2 is recorded in the Phase 0 plan only; there is no main plan version 1.2 | Minor | Your decision on 8 December: the main plan stays as it is, and each phase records its own decisions |
| Domain: `chat.vunarc.com`, in the company owner's Cloudflare account, instead of moving your own domain to Cloudflare. Steps 1 to 5 of plan section 3.9 (DNS export, nameserver move) were not needed | Minor | The domain was already on Cloudflare; the owner created the tunnel route |
| The tunnel's service address is `http://localhost:8000` | Minor | With `https` the tunnel returned 502, because the API serves plain HTTP on this PC; Cloudflare still gives Meta HTTPS |
| **D4: no automatic start for the API and worker.** `run_service.ps1` and `install_tasks.ps1` were written, then deleted; Autologon, the lock-screen task and the power settings were dropped; G4 was reworded | Small | Your decision on 8 December: you start the API by hand after a reboot |
| `--no-access-log` is now part of every start command | Minor, security | uvicorn's access log wrote the webhook verify token from Meta's handshake URL into the log. The line was removed from the log file and the flag added to the scripts and the runbook |
| `POST /<WABA_ID>/subscribed_apps` was sent (with your approval) | Minor | The list was empty, so Meta sent no message events to the app |
| Templates were created through the Graph API instead of by hand in WhatsApp Manager | Minor | Same result, recorded exactly; your account was used with your go-ahead |
| `reminder_v1` has a fixed closing line | Minor (planned) | Meta rejects a body that ends with a variable |
| Meta re-classed `update_v1` as **Marketing** | Needs a decision in Phase 4 | See section 6 |
| `scripts/init_env.py` and `scripts/md_to_pdf.ps1` added | Minor | Secrets are written without being shown; plans and reports as PDF (D3) |
| One Gemini account and one key; all four roles on `gemini-3.5-flash-lite` | Minor | Your decision on 8 December. Rotating keys across several accounts to get around the free limits was not built, because it works around Google's quota rules; enabling billing on one project is the way to more calls |
| No payment method on the WhatsApp account yet | Deferred to Phase 4 | Only needed to send templates outside the 24-hour window |
| Finished on 8 December instead of 11 December | None | |

## 5. Open items

| Item | Who | When |
|---|---|---|
| **G4 reboot test.** Restart Windows and sign in. Then check four things: `docker compose ps` shows Postgres healthy (after Docker Desktop has started); `Get-Service cloudflared` shows Running; you start the API with the runbook command; `curl.exe -s -o NUL -w "%{http_code}" https://chat.vunarc.com/api/v1/whatsapp/webhook` prints 422. Send one WhatsApp message and look for the log line | You (I can read the results with you) | Before or during the Phase 1 planning |
| Docker Desktop → Settings → General → turn on "Start Docker Desktop when you sign in" | You | Before the reboot test |
| Payment method on the WhatsApp Business Account | You | Before Phase 4 |
| The `update_v1` category (Marketing) | Phase 4 plan | Phase 4 |

## 6. Findings for later phases

**Phase 1**
- **Cut-off reply:** a reply cut off by the token limit still has text (`finish_reason=MAX_TOKENS`, 33 characters). Cut-offs must be found from `finish_reason`, not from an empty reply. A blocked prompt shows `prompt_feedback.block_reason` and no candidates.
- **Thought signatures:** the model's turn carries a thought signature. Inside a run it must be sent back to the model unchanged.
- **Usernames (BSUID):** webhooks may arrive without `from` and `wa_id`, and with a `user_id`. The Phase 1 schema needs nullable phone and `user_id` columns (`docs/meta_notes.md`, section 1). Those notes come from third-party sources, so the first Phase 1 step is to record which fields a real webhook carries.
- **Agent model:** `AGENT_MODEL` must be wired into the chat turn and reconciled with the model named in `app/bot/prompts/gemini/settings.toml`.
- **Worker:** it is started by hand: `uv run python -m app.worker_main`.
- **Daily calls:** the agent model allows 500 calls a day, and 317 were already used on 8 December. The Phase 1 gate (about 200 calls) should be spread across days. `gemini-3.1-flash-lite` has a separate 500 a day and could take the utility role from Phase 2 after its smoke test (to be asked then).

**Phase 4**
- **`update_v1` is now Marketing.** Marketing messages cost more than utility messages, and Meta may hold back marketing messages to a person who receives many of them. The options are to accept it, or to submit a new utility wording (for example one that names the request) and see whether Meta keeps it as Utility.
- **`reminder_v1` text:** a template variable may not contain line breaks, tabs, or more than four spaces in a row. The reminder text must be flattened and kept short before it goes into `{{1}}`.
- **Payment method:** sending templates outside the 24-hour window needs one on the account.

## 7. Phase 1 readiness

Phase 1 can start once you say "proceed". It begins with its detailed plan, `docs/phase_plans/phase_1.md`, which comes to you for approval before any code is written. The plan can be written before the G4 reboot test, because nothing in it depends on that test.
