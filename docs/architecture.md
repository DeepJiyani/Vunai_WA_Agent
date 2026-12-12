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
│   ├── worker_main.py               # Worker process: chat worker + jobs loop
│   ├── bootstrap.py                 # Builds the API's shared clients once
│   ├── db/
│   │   ├── pool.py                  # asyncpg pool (UTC, json/jsonb codecs)
│   │   ├── repos/                   # One file per table, plain SQL
│   │   ├── migrate.py               # Migration runner: python -m app.db.migrate
│   │   └── migrations/NNN_name.sql  # Plain SQL migrations, applied once each, in order
│   ├── bot/                         # Prompts, hints, reply.py (one model attempt),
│   │                                #   cleanup.py, context.py (history for a turn)
│   ├── messaging/                   # parse.py (webhook items), inbound.py (save),
│   │                                #   outbound.py (send protocol), fallbacks.py,
│   │                                #   commands.py and privacy.py (STOP, START, delete)
│   ├── memory/                      # sessions.py, summarizer.py (fold, summary),
│   │                                #   extractor.py (facts), close.py, embedder.py,
│   │                                #   retrieval.py, json_call.py, prompts/
│   ├── agent/                       # registry.py (Tool, ToolOutput), policy.py, loop.py,
│   │                                #   journal.py (in memory), db_journal.py, digest.py,
│   │                                #   number_check.py, tools/ (memory, language, clock)
│   ├── worker/                      # chat_worker.py (claim loop), turn.py (one turn),
│   │                                #   agent_turn.py (the run of a turn), command_turn.py,
│   │                                #   session_work.py (fold, close), lock.py, wakeup.py,
│   │                                #   model_call.py, supervisor.py
│   ├── scheduler/                   # jobs_loop.py, handlers.py (housekeeping: model-call
│   │                                #   records, retention, missing embeddings)
│   ├── core/
│   │   ├── config.py                # Pydantic Settings (env loading & computed properties)
│   │   ├── constants.py             # Immutable constants, prefixes, timeouts, base URLs
│   │   ├── exceptions.py            # Domain exception hierarchy mapped to HTTP status codes
│   │   ├── logging.py               # Logging with RedactingFilter, optional rotating file
│   │   ├── security.py              # Meta signature check, admin-key comparison
│   │   ├── startup_checks.py        # Config guards run when a process starts
│   │   └── crash_points.py          # --crash-at points for recovery tests (development)
│   ├── schemas/
│   │   ├── common.py                # StandardResponse[T], ErrorDetail, HealthData, ProviderHealth
│   │   ├── ai.py                    # AIGenerateRequest, AIGenerateResponse
│   │   └── whatsapp.py              # SendTextMessageRequest, QueuedMessageResponse, Webhook models
│   ├── integrations/
│   │   ├── base.py                  # BaseAIClient ABC and AIGenerationResult dataclass
│   │   ├── openai_client.py         # OpenAI AsyncOpenAI client
│   │   ├── gemini_client.py         # Google Gemini google-genai async client
│   │   ├── openrouter_client.py     # OpenRouter async HTTPX client
│   │   ├── nvidia_nim_client.py     # NVIDIA NIM OpenAI-compatible AsyncOpenAI client
│   │   ├── claude_client.py         # Anthropic Claude AsyncAnthropic client
│   │   ├── fake_client.py           # Scripted model for tests and local runs
│   │   ├── throttle.py              # Retries for provider calls
│   │   ├── llm_limiter.py           # Shared model-call limiter in Postgres
│   │   ├── http.py                  # The shared HTTPX client and its timeouts
│   │   └── whatsapp_client.py       # Meta Cloud API: send_text outcomes, mark_read, dry run
│   ├── services/
│   │   ├── ai_service.py            # Direct provider resolution and concurrent health probes
│   │   └── whatsapp_service.py      # Webhook handshake and connection check
│   ├── api/
│   │   ├── router.py                # Aggregates v1 routers under /api/v1
│   │   ├── dependencies.py          # Settings, shared services, admin-key check
│   │   └── v1/
│   │       ├── health.py            # GET /api/v1/health (configured vs connected status)
│   │       ├── ai.py                # POST /api/v1/ai/{provider}/generate
│   │       └── whatsapp.py          # GET/POST /api/v1/whatsapp/webhook, POST /messages/text
│   └── utils/
│       └── helpers.py               # Phone number E.164 normalization and secret masking
├── evals/                           # Language evals (scenarios, checks, LLM judge), memory
│                                    #   evals (memory/*.yaml), agent evals (agent/*.yaml),
│                                    #   reply_cache.py
├── scripts/                         # check.ps1, dev.ps1, CLI tools
└── tests/
    ├── conftest.py                  # mock settings, a fresh app per test, ADMIN_HEADERS
    ├── unit/                        # Isolated unit tests
    ├── integration/                 # FastAPI route tests with dependency overrides
    ├── db/                          # Real Postgres tests (wa_agent_test, throwaway schemas),
    │                                #   including crash tests that run the worker as a process
    ├── support/                     # Fake WhatsApp, fake Meta server, worker process runner
    └── fixtures/                    # Sample webhook bodies
```

---

## 3. Request & Data Flow

1. **Inbound HTTP Request** hits FastAPI (`app/main.py` -> `app/api/router.py` -> `app/api/v1/*`).
2. **Validation** is performed automatically by Pydantic v2 schemas (`app/schemas/*`). Validation errors return HTTP `422` wrapped in `StandardResponse`.
3. **Dependency Injection** (`app/api/dependencies.py`) provides `Settings`, `AIService`, or `WhatsAppService`.
4. **Service Layer** (`app/services/*`) resolves the requested provider (no fallback) or delegates WhatsApp operations.
5. **Integration Layer** (`app/integrations/*`) executes async calls to external APIs, normalizes outputs into `AIGenerationResult`, and maps SDK/HTTP errors to domain exceptions (`app/core/exceptions.py`). A WhatsApp send returns an outcome (`Accepted`, `NotSent`, `Rejected`, `Doubtful`) and never raises.
6. **Global Exception Handlers** in `app/main.py` catch `AppException` and return a consistent `StandardResponse` JSON envelope.

---

## 4. Health Check Design

Without the admin key, `GET /api/v1/health` returns only `status` and `version`. With the `X-Admin-Key` header it separates configuration state from live reachability:
- **Default (`check_connectivity=false`)**: Zero external network calls. Reports `configured: true/false`, `connected: null`, and `status: "ready" | "not_configured"`.
- **Active Probe (`check_connectivity=true`, admin only)**: Executes lightweight concurrent probes across all providers (`check_connection()`), updating `connected: true/false` and `status: "connected" | "unreachable" | "not_configured"`.

---

## 5. How a WhatsApp message is answered (Phase 1)

Two processes share one Postgres database. The **API** only saves what Meta sends; the **worker** answers. The detailed design is in [the Phase 1 plan](phase_plans/phase_1.md), section 3.

1. **The API saves it** (`app/messaging/inbound.py`). After the signature check, each message is saved in its own short transaction: the message row (a duplicate stops here), an inbox event, the time of the user's last message, and a `pg_notify` to wake the worker. A message from a number that is not invited is ignored and leaves no trace. If the database cannot save, the answer is 503 and Meta sends the message again.
2. **The worker claims the user** (`app/worker/chat_worker.py`, `app/db/repos/conversations.py`). A user is claimed once they have been quiet for 2.5 seconds (or 8 seconds after their first unanswered message), so a burst of messages gets one reply. The claim takes the user's lock: a 60-second lease, renewed every 15 seconds, plus a fencing token that is raised on every claim. Up to four users are served at once; one user is never in two turns.
3. **The turn runs** (`app/worker/turn.py`). It sends any reply that is still waiting, loads the unhandled events, marks the newest message as read, builds the history (`app/bot/context.py`) and asks the model, at most three times, through the shared limiter (`app/integrations/llm_limiter.py`). If the model cannot answer, the user gets a fixed message in their language (`app/messaging/fallbacks.py`).
4. **The reply is saved before it is sent.** One transaction saves the reply, an outbound draft, and marks exactly the loaded events as handled.
5. **The reply is sent** (`app/messaging/outbound.py`): `draft → sending → sent → delivered → read`. Moving to `sending` happens in a fenced transaction that also checks the 24-hour window. The outcome of the call to Meta is recorded without the fence, because the message is out or not whoever holds the lock.
6. **Status updates** from Meta are matched by message ID or by our own reference (`ob:<id>:<attempt>:<nonce>`), which Meta returns with every status.

**Rules that keep it correct**

| Rule | How it is enforced |
|---|---|
| The webhook never calls the model | The API process has no chat code path; it only writes rows |
| Only the lock holder writes for a user | Every such transaction starts with `conversations.fence`: an `UPDATE ... WHERE lock_token = $2`. No row back means another worker took over, and the transaction rolls back |
| Only the worker sends | The admin send route queues a draft; jobs add inbox events; neither calls Meta |
| A crash never loses or doubles a reply | The draft and the handled events commit together. A `sending` row always has a time at which it is looked at again (`check_after`). A send in doubt is retried once, and only when no status update came although the API was up to receive it |
| A bad message cannot eat the quota | An event gets three turns; then the user gets the fixed "couldn't reply" message and the event is closed |
| One worker per PC | A Postgres advisory lock held on the worker's LISTEN connection. At start, the worker frees locks its dead predecessor left behind |

**The jobs loop** (`app/scheduler/`) runs timed work from the `jobs` table with retries. A job never sends a message; one that concerns a user adds an inbox event in the transaction that marks the job done. Phase 1 has one job: daily housekeeping of the model-call records.

**The model-call limiter** counts every call in `llm_calls`, per model, against the free-tier limits per minute and per day (the quota day starts at midnight Pacific time). Chat may use the whole limit; evals stop at 70% of the day and leave two calls a minute free, so an eval run cannot silence the chat.

---

## 6. Sessions and memory (Phase 2)

The detailed design is in [the Phase 2 plan](phase_plans/phase_2.md), section 3. All of it runs in the worker, under the user's lock.

1. **Sessions** (`app/memory/sessions.py`). A turn gives the user's new messages their session; a gap of 45 minutes starts a new one. The reply joins the session of what it answers.
2. **The prompt** (`app/bot/context.py`). A chat call has a budget of 6,000 input tokens (8,000 since Phase 3, for the tools). A "what you remember" block comes before "THIS TURN": the profile facts, the facts that may matter now, the summary of the previous session with how long ago it was, and the running notes of a long session. The rest of the budget goes to the newest messages.
3. **Fold.** When the session's older turns no longer fit, one call after the reply folds them into the running notes (at most 180 words). The newest turns stay as they were written.
4. **Close** (`app/worker/session_work.py`, `app/memory/close.py`). The claim query also finds sessions that are due, once the user has been quiet for 2 minutes; waiting messages always come first. Two calls run at the same time: a summary that sees both sides, and a fact extractor that sees only what the user wrote. Code checks every fact (no long numbers, no fact it was not shown, at most 8 new, at most 300 per user). One fenced transaction saves the summary, the facts and `closed_at`. A failed close is tried again after 2 minutes and 10 minutes; the third failure closes the session without a summary.
5. **Embeddings and recall** (`app/memory/embedder.py`, `retrieval.py`). New and changed facts are embedded right after the close, 768 dimensions in one request. A reply gets every profile fact, and all other facts while they fit; beyond that the 8 closest to the message above a similarity of 0.60, or a search by words when the embedding call fails or is slow.
6. **Commands** (`app/messaging/commands.py`, `app/worker/command_turn.py`). STOP, START, DELETE MY DATA and its YES are answered by code before any model call. A deletion sends its last text first, then deletes the user's row in one transaction; every table that holds user data goes with it, and a keyed hash of the number stays.
7. **Retention** (`app/scheduler/handlers.py`). Daily housekeeping deletes messages of closed sessions after 90 days, and embeds facts that have no vector of the current model.

Summaries, facts and message text are never logged: only IDs and counts.

---

## 7. The agent: tools, run and journal (Phase 3)

The detailed design is in [the Phase 3 plan](phase_plans/phase_3.md), section 3. Every model reply of a turn is now an **agent run** (`app/worker/agent_turn.py`, `app/agent/loop.py`); plain chat is a run of one call.

1. **A run opens** with its prompt frozen in `agent_runs.prompt`: the history, the memory block, the notes for the turn. A turn that stopped in the middle carries on with the same prompt and only the messages it began with. A run that never asked for a tool is dropped and opened again with every message that waits.
2. **The model may ask for tools.** The declarations come from the registry (`app/agent/registry.py`); `tools.md` in the fixed prompt says when to use them. The model's turn (with Gemini's thought signature) and one `tool_calls` row per call are written in one fenced transaction **before** any tool runs.
3. **Code checks each call:** the tool exists, its arguments fit its model, and the policy allows it (`app/agent/policy.py`: READ and WRITE run; IRREVERSIBLE is refused until approvals exist in Phase 6). A refused call is written down as `rejected` and the reason goes back to the model.
4. **Calls run one after another.** A READ runs with a timeout. A WRITE of ours (`transactional`) runs inside the fenced transaction that marks its row `done`, so its effect and its record cannot differ. An outside WRITE (from Phase 4) will be marked `started` first and looked up by its key after a crash.
5. **The results go back** as function responses, until the model writes text. Limits: 8 model calls (the last with the tools off), 90 seconds of working time (the next call is the last when less than 20 are left; with none, a fixed text plus a report of what was done).
6. **The number check** (`app/agent/number_check.py`): after a tool, every time, amount and ID in the reply must come from a tool result, the conversation or the memory block. A reply that fails is written again once; then code adds the tools' own values.
7. **The run closes** in the transaction that saves the draft, with a digest by code ("Saved fact 12: Lives in Surat"). The next turns of the session see the last three digests under "What your tools did earlier"; the session close reads them, and never stores again a fact the user had forgotten. The model's turns and the tools' results are emptied; the audit row keeps only redacted arguments.

**The tools of Phase 3** (`app/agent/tools/`): `remember` (explicit requests only, with the extractor's checks), `forget` (by ID, at once), `recall_memory`, `list_known`, `set_language` (column and preference fact together), `current_time`.

**Crash recovery.** Five crash points cover a run (`after_run_open`, `after_tool_request`, `after_journal`, `in_write_tool`, `after_tool`); the test kills the real worker at each of the nine points during a scripted `remember` run and finds one fact, one finished call and one reply.

## 8. Reminders (Phase 4)

The detailed design is in [the Phase 4 plan](phase_plans/phase_4.md), section 3. A reminder goes from a tool call to a WhatsApp message in four steps, each in one transaction:

1. **Set.** `set_reminder` (a transactional WRITE, `app/agent/tools/reminders.py`) checks the local time (`app/reminders/schedule.py`), stores the row in `reminders` and schedules the job of its first occurrence, with the key `reminder:<id>:<epoch>`. The model gives a local date and time; code does no language parsing.
2. **Fire.** The jobs loop claims the job at its time. Its finish step (`app/reminders/firing.py`, in the transaction that completes the job) checks the reminder still wants this occurrence, writes one `reminder_occurrences` row (unique per reminder and time) and one `reminder_due` inbox event (key `occurrence:<id>`), and schedules the next occurrence of a repeat. More than 6 hours late it is `missed` and nothing is sent.
3. **Send.** The chat worker claims the user for the event. `app/worker/reminder_turn.py` writes the message as a draft (and as an assistant message, so the model knows what it reminded about) and the Phase 1 send protocol sends it once. `Outbox` picks the form when it sends: buttons inside the 24-hour window, the template from `outbound_messages.content` outside it, `held` if there is none.
4. **Press.** A button press (`rem:<occurrence>:done|s10|s60`, `chk:<occurrence>:yes|no`) is handled by code and hidden from the model.

**Silence.** A repeat whose user has sent nothing for 3 days asks whether to go on (with the approved template set in `REMINDER_CHECK_TEMPLATE`) and stops without an answer after 12 hours (the `reminder_answer` job); with no template it stops at once. Stopped and missed reminders are listed by a fixed text before the reply to the user's next message.

**Crash recovery.** Two more crash points (`in_reminder_fire` inside the firing transaction, `after_job` after it), with `after_draft`, `after_sending` and `after_accept` of the send: the test kills the real worker at each and finds one occurrence and one message at the stand-in Meta. Two workers racing for the same due job fire it once.

## 9. Web search and the content firewall (Phase 5)

The detailed design is in [the Phase 5 plan](phase_plans/phase_5.md), section 3. Text from the web is written by strangers and may try to steer the bot, so it never reaches the agent:

1. **Search.** `web_search` (`app/agent/tools/web.py`) checks the user's daily cap, looks in `web_cache` (keyed by an HMAC of the query, 1 hour), else counts one search against the month (`search_usage`, before the call) and asks Tavily (`app/web/search.py`).
2. **Pages.** `fetch_page` reads an address only if this run's results or the user's own message gave it. `app/web/fetch.py` resolves the host once, refuses non-public addresses, connects to that exact IP (TLS still checks the real host name), re-checks every redirect, and stops at 2 MB or 10 seconds; `app/web/extract.py` keeps the main text.
3. **Firewall.** `app/agent/firewall.py` sends the outside text to a separate model call with no tools (`FIREWALL_MODEL`, prompt `app/agent/prompts/firewall.md`), which returns per source a label, facts, quotes and a suspicious mark. Code drops quotes not found in the source, marks a source suspicious on known hijack phrases in three languages, drops suspicious sources whole and cuts the result to one tool result. The agent sees only that.
4. **Taint.** `app/agent/policy.py` and the loop: once a web call is in the run (in the journal, so the same after a restart), every WRITE is refused with `outside_content_read`. Tools get a `RunView` (tainted, the seen addresses, the user's addresses). After web content a search may not carry an e-mail address, a long number or words of the user's stored facts.
5. **Sources and marks.** The loop's link check (`app/agent/sources.py`) asks for one rewrite when a reply has a link from nowhere or none at all, then removes such links or adds `Source: <address>`. The run is stored with `agent_runs.read_outside` and its reply with `messages.from_outside`, for the approvals of Phases 6 and 7.

## 10. Tasks and approvals (Phase 6)

The detailed design is in [the Phase 6 plan](phase_plans/phase_6.md), section 3.

1. **Tasks.** `create_task`, `update_plan`, `step_done`, `skip_step`, `ask_user`, `answer_question`, `follow_up` and `complete_task` (`app/agent/tools/tasks.py`) have the new risk NOTE: they change only the task's own notes, run inside the journal's transaction, and are allowed after web content. `app/tasks/states.py` holds the legal status changes, the evidence rule and the budgets; `app/tasks/ops.py` moves a task and schedules or cancels its jobs.
2. **Runs without a message.** A due follow-up (`task_wake` job), a decided approval and an answered question write an event (`task_wake`, `approval_decided`, `input_answered`). `app/worker/task_turn.py` runs the agent for it with a note saying why the task woke; the run carries `agent_runs.task_id`, which is how the 40-call budget is counted. User messages always go before task events in a turn.
3. **Routing.** `app/worker/routing.py`, after the reminder presses: approval buttons (`apv:`), question buttons and list rows (`ask:`), a quoted reply to a question, a code the task waits for (redacted to `[otp]` already in `save_message`), and a typed "yes" only when the approval was the bot's last message. Everything else is chat; the prompt lists open tasks and waiting questions.
4. **Approvals.** `app/agent/policy.py` returns APPROVAL for an IRREVERSIBLE call and for a WRITE after web content; the loop returns `waiting_for_approval` to the model and keeps the call as a proposal. `app/agent/approvals.py` freezes it (canonical JSON and SHA-256), writes the summary by the tool's own code, and `app/worker/commit.py` stores it with the reply and sends it with Approve and Cancel. On Approve the stored arguments are checked against their hash, the tool re-checks the world, and runs once: a transactional tool in the same transaction as the decision, an outside one with status `running` committed first. Expiry is 15 minutes after Meta reports the message delivered (`approval_expire` job).
5. **Results outside the window.** A task's reply that cannot be sent is held, and if `UPDATE_TEMPLATE` is set one template notice follows.

## 11. Vault, one-time links and Google (Phase 7)

The detailed design is in [the Phase 7 plan](phase_plans/phase_7.md), section 3.

1. **Vault.** `app/vault/crypto.py`: AES-256-GCM. A master key from `.env` wraps one random data key per user (`user_keys`); every secret (`vault_items`) is sealed with the user's key, a fresh nonce and the associated data `user_id|item_id|kind`, so a row moved to another user or item does not open. `app/vault/service.py` is the only code that decrypts; each read writes `vault_reads` (item, tool, run; never the value). Kinds: `google_token`, `site_login`, `otp` (a code a task waits for, deleted when used or after 10 minutes).
2. **One-time links and pages.** `app/vault/links.py`, the routes in `app/api/pages.py`, the HTML in `app/vault/pages.py`: a link `/l/<token>` stores only the token's SHA-256, works once, for 10 minutes, for one user. GET shows a page and changes nothing (link previews cannot use it); POST uses it. Pages are plain HTML from code with `no-store`, `noindex`, `DENY` framing and a strict content policy. A new Google connection or login is `pending` until **Yes, it's me** (`cfm:` button, `app/vault/confirm.py` and `app/worker/vault_turn.py`); No or 30 minutes deletes it and revokes the token.
3. **Google sign-in.** `app/vault/google_oauth.py` with plain `httpx`: authorise with a `state` tied to the link, `/connect/google/callback` exchanges the code, tokens go into the vault. `app/vault/google.py` refreshes the access token near expiry and marks the connection `expired` on `invalid_grant`.
4. **Calendar tools** (`app/agent/tools/calendar.py`, client `app/google/calendar.py`): list and free time (READ; a list taints the run only when it returns an event organised by someone else), create and update (WRITE, with an **Undo** button for 30 minutes, `undo_actions`), delete (IRREVERSIBLE). A created event's ID comes from the call's key, so a retry after a crash finds it instead of making a second one.
5. **Gmail tools** (`app/agent/tools/gmail.py`, client `app/google/gmail.py`): search and read go through the content firewall, so the agent sees sender, subject, date (by code) and the firewall's facts, never the raw body; a subject that looks like an instruction is hidden. Draft (WRITE) and send (IRREVERSIBLE) carry a Message-ID from the call's key. After a crash during an approved send, the `approval_check` job searches the Sent folder for that ID and records done or not done, never sending twice. The approval adds a warning when the recipient appears only in an email's text.
6. **Vault tools** (`app/agent/tools/vault.py`): `connect_google`, `add_login`, `list_logins`, `delete_login`, `disconnect_google`. A link is drafted as an outbound message by the tool itself; neither the model nor the journal sees the token. Links are refused after web or email content and limited to 5 a day.

## 12. Browser: read-only lookups (Phase 8)

The detailed design is in [the Phase 8 plan](phase_plans/phase_8.md), section 3.

1. **The browse tool** (`app/agent/tools/browse.py`, WRITE and transactional, so it asks approval after web content): checks each site against `site_policies` (`blocked` refused, `assist` handed over as a link), the daily limit (10 runs a user), makes a lookup task when the run has none, queues one `browser_runs` row per site and moves the task to `waiting_browser`.
2. **The browser worker** (`app/browser_main.py`, `app/browser/worker.py`, its own process and container): takes runs with `FOR UPDATE SKIP LOCKED` and a lease renewed in the background and at every step; a cancelled run stops at its next step; a run whose worker died or whose browser crashed is taken once more; then it fails. Never two running runs of a user on one site.
3. **Network guard** (`app/browser/net_filter.py`): Chromium's only proxy, in the same process. Ports 80 and 443; the host is resolved once, every address checked with `is_public_ip`, and the connection made to the checked address. QUIC and non-proxied WebRTC are off.
4. **Read-only rules** (`app/browser/controller.py`, `app/browser/sites.py`): a page or frame navigation that is not GET is aborted; the main frame stays on the allowed sites; clicks named buy, pay, book, confirm, submit, sign in and the like (English, Gujarati, Hindi), submit buttons of POST forms, and typing into password or payment fields are refused; downloads, service workers and popups to other sites are blocked.
5. **Page reader** (`app/browser/reader.py`): Playwright's accessibility snapshot (`aria_snapshot`, mode `ai`) becomes a numbered list of up to 60 things to click or type into, plus a text digest of up to 6,000 characters; a screenshot goes with it when fewer than 5 items are found or the model asks to look.
6. **Sub-agent** (`app/browser/sub_agent.py`): its own stateless loop on `BROWSER_MODEL`, one model call a step with the goal, the answer fields, the last 3 steps and the page; at most 30 steps, 300 seconds and 25 calls. Steps are journaled in `browser_steps` (typed text and answers redacted).
7. **Result**: the sub-agent's answer, note or question passes through the content firewall; the run stores what the firewall kept. When the task's last run ends, one `browser_done` event wakes it with all of them; that run of the agent counts as having read web content from its start, so any change it then wants needs approval.

