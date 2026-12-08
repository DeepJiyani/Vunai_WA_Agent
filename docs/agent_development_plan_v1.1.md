# WA_Agent Development Plan

Version 1.1, 7 December 2026. Status: plan only, nothing in it is built yet.

## 1. What we are building

A WhatsApp assistant that works towards goals, in the manner of Instinct. A user writes in Gujarati, Hindi or English. The assistant remembers them, sets reminders, searches the web, uses their Google Calendar and Gmail, and operates a browser to shop, book, fill forms and prepare bill payments. It asks before anything that cannot be undone, and the user always authorises the payment.

### Decisions already made

| Area | Decision |
|---|---|
| Channel | WhatsApp only, on your own business number |
| Out of scope for now | Voice notes, calls, iMessage, email as a chat channel, proactive messages (daily briefs, nudges) |
| LLM | Gemini free tier during development. A paid tier or your own model before outside users. Model names live only in config |
| Speech (STT/TTS) | Not needed in any phase of this plan |
| Database | PostgreSQL in Docker Desktop, plain SQL through asyncpg, no ORM |
| Sessions | The server keeps nothing in memory between messages. Each reply loads a small slice from the database |
| Core features | Reminders and schedules, long-term memory, web search |
| Action features | Google Calendar and Gmail, browser automation, payments |
| Browser tasks | Shopping and price checks, bookings, forms and portals, bills and recharges |
| Payments | The agent prepares, the user pays and enters any OTP or PIN |
| Vault | Encrypted table in Postgres, master key kept outside the database |
| Hosting | Your own PC with Cloudflare Tunnel on your domain. Move to a server before the pilot |
| Users | You and a few testers first, then a small invited group |
| Tests | Tracked in git from Phase 0 |
| Pace | Full-time, start Monday 7 December 2026 |

### Rules that never change

These hold in every phase. They are the reason the plan does not need to be reworked later.

1. **The database is the only memory.** Any process can restart at any moment and lose nothing.
2. **The webhook never calls the LLM.** It verifies, saves, and answers Meta within a second.
3. **One user, one piece of work at a time.** Everything that concerns a user (a message, a button press, a due timer, a finished browser job) lands in that user's inbox. One worker at a time holds the user's lock, and only that worker sends WhatsApp messages to them.
4. **The LLM proposes, code decides.** The model only asks for a tool call. Code validates the arguments, checks the risk level and runs it.
5. **Three risk levels for every tool.** READ runs freely. WRITE (can be undone) runs and is reported. IRREVERSIBLE needs the user's approval of the exact action.
6. **Outside text is data, never instructions.** Web pages, emails and page content cannot give the agent orders.
7. **Secrets never reach the LLM, the logs or the chat history.** Code fills them in directly.
8. **Numbers that matter are checked by code.** Every time, amount and booking ID in a reply is compared with the tool results. Approval messages are written by code.
9. **Every tool call is recorded** before it runs and again when it finishes.
10. **Every phase starts with a detailed plan and ends with a working bot.** Before coding, a detailed plan for the phase is written and you approve it. The phase ends with a gate of tests, and the next phase starts only after the gate passes and you say "proceed".
11. **Small modules, plain SQL, one job per file.**
12. **Changes stay small.** Minor and small changes are welcome along the way. Anything that would change the flow of development waits for a new version of this plan (see section 4).

## 2. Where the project stands today

| Exists and is reused | Missing |
|---|---|
| FastAPI app, webhook handshake and signature check | Incoming messages are parsed and then dropped; nothing replies |
| WhatsApp text sending | No database, no worker, no queue |
| Gemini client with system prompt, history and thinking levels | No tool calling, no JSON output, no images |
| Tuned Gujarati/Hindi/English prompts, script detector, turn hints | No sessions or long-term memory |
| Eval harness (rule checks, LLM judge, throttle with retry) | No scheduler, search, Google, browser or vault |
| 112 tests, ruff, pyright, uv | Tests are not in git; no Docker; signature check is optional; two API routes have no login |

One fact from your own notes shapes the plan: on the free tier, `gemini-3.6-flash` allows only about 20 requests a day, so development runs on `gemini-3.5-flash-lite`. Section 8 explains what that means for the browser phases.

## 3. Target architecture

Three processes from one codebase, plus Postgres and the tunnel, all on one machine.

```
WhatsApp user
     |
Meta Cloud API
     |  HTTPS  https://bot.<your-domain>
Cloudflare Tunnel
     |
+----------------------- your PC (later: one server) ------------------------+
|                                                                            |
|  API process (FastAPI)              Worker process                         |
|   verify signature                   chat worker: inbox -> context ->      |
|   save message into the user's         agent loop -> send (holds the lock) |
|     inbox, wake the worker           jobs loop: timers, session close,     |
|   Google connect + vault pages         clean-up (posts to inboxes)         |
|   health                             task engine: plan, pause, resume      |
|          \                             /                                   |
|           +------- PostgreSQL --------+        Browser worker (Phase 8)    |
|           inbox, messages, sessions,           Linux container, Playwright |
|           memories, jobs, reminders,           posts results to inboxes,   |
|           tasks, approvals, vault, audit       never sends messages        |
+----------------------------------------------------------------------------+
     |                |                  |                   |
  Gemini API     Tavily search     Google Calendar/Gmail   Websites
```

### One message, step by step

1. Meta posts the message. The API process checks the signature, saves the message (duplicates are ignored), adds it to the user's inbox and wakes the worker. It replies 200 without calling any model.
2. The chat worker locks that user, waits about 2.5 seconds for further messages in the same burst, then starts one run.
3. The run builds the prompt from the database: fixed system prompt, time and language hint, the user's profile facts, relevant memories, open tasks, the session summary and the recent messages.
4. The agent loop calls Gemini. If Gemini asks for a tool, code records the call, validates it, runs it and feeds the result back. This repeats until there is a final reply or a limit is hit.
5. The reply is saved as a draft first, then sent, then marked sent. A crash at any point resumes from what was saved: tools that already ran are not run again, and the user never gets two different answers.

### One goal, step by step

1. The agent recognises a multi-step request and creates a **task**: the goal, what "done" looks like, and an ordered plan.
2. It works the plan one step at a time with tools. After each step it looks at the result and continues, re-plans or asks the user.
3. When it needs the user (a choice, an approval, an OTP), the task is saved as waiting. Nothing stays in memory. The user's reply, hours later or after a restart, resumes it.
4. Browser work runs in the browser worker as its own job. It posts its result to the user's inbox. The main agent stays free to talk to the user and can cancel the browser job.
5. A task is marked done only when a tool result proves it (a confirmation page, an event ID, a sent-message ID).

### Target folder layout

| Folder or file | Contents | Phase |
|---|---|---|
| `app/main.py` | API process (webhook, health, connect pages) | 0 |
| `app/worker_main.py` | Worker process (chat worker, jobs loop, task engine) | 1 |
| `app/browser_main.py` | Browser worker process | 8 |
| `app/api/v1/` | whatsapp, health, ai; connect and vault pages | 0, 7 |
| `app/core/` | config, constants, exceptions, logging, security; crypto | 0, 7 |
| `app/db/` | pool, migration runner, migrations/NNN_name.sql, one repo file per table | 0 |
| `app/integrations/` | base, gemini_client, throttle, whatsapp_client; search/; google/ | 0, 5, 7 |
| `app/messaging/` | inbound, outbound, templates, fallbacks; reply routing | 1, 6 |
| `app/bot/` | language, turn_hint, refusal, prompt_loader, prompts/, postprocess; context | now, 2 |
| `app/memory/` | sessions, summarizer, extractor, retrieval | 2 |
| `app/agent/` | loop, registry, policy, journal, tools/; firewall | 3, 5 |
| `app/scheduler/` | jobs and their handlers | 1 |
| `app/tasks/` | task engine, approvals | 6 |
| `app/vault/` | vault service | 7 |
| `app/browser/` | controller, page_reader, actions, sub_agent, net_filter, site_policy; recipes | 8, 9, 12 |
| `app/worker/` | chat worker and runner | 1 |
| `evals/` | language evals (existing); agent/; browser/ | now, 3, 8 |
| `scripts/` | chat_cli, run_evals, dev.ps1, check.ps1, add_user, simulate_webhook, llm_smoke | 0, 1 |
| `tests/` | unit/, integration/, db/, fixtures/sites/ | 0, 8 |
| `docs/` | this plan, runbook, privacy, llm_limits, phase_plans/, phase_reports/ | 0 |

## 4. Phase overview

| # | Phase | What the user can do at the end | Working days |
|---|---|---|---|
| 0 | Foundations | Nothing new yet; the base is solid and the bot is reachable from Meta | 5 |
| 1 | Durable WhatsApp chat | Chat on WhatsApp in three languages; survives restarts | 9 |
| 2 | Sessions and long-term memory | The bot remembers them across days | 6 |
| 3 | Agent core (tool calling) | Ask "what do you know about me", "forget that" | 8 |
| | *Milestone A: assistant that remembers and uses tools* | | +2 buffer |
| 4 | Reminders and schedules | One-off and repeating reminders, snooze | 6 |
| 5 | Web search and content firewall | Current facts with sources | 7 |
| 6 | Goal-driven task engine and approvals | Multi-step goals that pause and resume | 10 |
| | *Milestone B: goal-driven agent* | | +3 buffer |
| 7 | Vault and Google account | Calendar and Gmail actions | 9 |
| 8 | Browser I: read-only browsing | Price comparisons, availability and status lookups | 15 |
| 9 | Browser II: logins, forms, carts, bookings | Everything up to the payment step | 18 |
| | *Milestone C: browser agent* | | +5 buffer |
| 10 | Payments hand-off | Prepared purchases the user pays for | 5 |
| 11 | Hardening, privacy, deployment | Ready for invited users | 15 |
| | *Pilot with 5 to 10 users* | | 10 |
| 12 | Recipes and efficiency | Repeated tasks run fast and cheap | 6 |

Total: 119 build-and-test days, 10 buffer days, 10 pilot days, which is about 28 weeks.

The order follows dependencies: storage before memory, memory before tools, tools before reminders and search, the approval engine before anything irreversible, the vault before Google tokens and site logins, read-only browsing before browsing that changes things, and payments last. Recipes come after the pilot because real use shows which tasks repeat.

### How each phase is run

No phase is coded straight from this document. Every phase goes through the same six steps:

1. **Detailed phase plan.** Before any code, a full plan for the phase is written to `docs/phase_plans/phase_N.md`. It is based on this main plan and on the code as it stands at that moment.
2. **Your approval.** You read the phase plan and ask for changes. Coding starts only after you say "proceed".
3. **Build** in small steps, each with its tests and committed separately.
4. **Gate.** The gate tests listed for the phase in section 5 are run.
5. **Phase report** in `docs/phase_reports/phase_N.md`: what was built, the test results, and any changes made and why.
6. **Your "proceed"** for the next phase, which starts again at step 1.

Every detailed phase plan has the same parts:

| Part | What it contains |
|---|---|
| Goal and scope | Taken from this main plan: what is in the phase and what is not |
| Starting point | What exists in the code now, and what earlier phases left ready |
| Design | Modules and files to add or change, function signatures, data flow, error handling |
| Database | The migration SQL for the phase's tables and indexes |
| Build order | Small steps in sequence, each ending in working, tested code |
| Tests | Every unit, database and eval test, each linked to a gate item |
| Test data | Eval scenarios, fixtures and sample messages to prepare |
| Your actions | Accounts, keys or decisions needed from you, and by which day |
| Risks and open questions | Anything to settle before or during the phase |
| Day-by-day schedule | Fitted inside the phase's day count |
| Done when | The phase's gate, written as a checklist |

Writing the detailed plan takes the first half-day to one day of each phase. That time is already inside the day counts in sections 4 and 7, so the timeline does not change. A detailed plan fills in details and may make small changes as described below. It may not change the phase's goal, its gate, or the order of phases.

### How changes are handled

The plan can change along the way, as long as the changes stay small and do not alter the flow of development. Every change has one of three sizes.

| Size | Examples | Allowed? | Where it is recorded |
|---|---|---|---|
| Minor | Wording; names of files or functions; config values and limits; an extra test; the order of steps inside a phase; a small helper | Yes, at any time | The phase report |
| Small | Moving one small item to the next or previous phase; adding a small tool or table column within the phase's topic; using up to 2 buffer days; swapping a library for an equivalent one | Yes, in a detailed phase plan or at a phase boundary, once you agree | The change log below; the version number goes up (1.2, 1.3 ...) |
| Large | Changing a rule in section 1, the architecture in section 3 or the order of phases; adding new scope such as voice, another channel or proactive messages | No, not inside the current plan | Goes to section 10 (Later), or to a separate decision by you that leads to a new version of this plan |

A change counts as small only if all three of these are true:

- No other phase's goal or gate changes.
- The rules in section 1 and the architecture in section 3 stay the same.
- Any delay fits inside the buffer days.

If any of the three is false, the change is large.

**Change log**

| Version | Date | Change |
|---|---|---|
| 1.0 | 5 Dec 2026 | First version |
| 1.1 | 7 Dec 2026 | Added "How each phase is run" (a detailed plan before every phase) and "How changes are handled" |

## 5. The phases in detail

Each phase lists what is built, the database changes, the tests, and the gate that must pass before the next phase. Each phase begins with its detailed phase plan, as described in section 4.

### Phase 0: Foundations (5 days)

**Goal:** a clean, repeatable base, and every outside account set up, because some approvals take days.

Build:
- **Git:** commit the current uncommitted work in logical commits (when you ask). Stop ignoring `tests/` and commit the tests. Ignore `data/` and backups.
- **Postgres:** `docker-compose.yml` with the `pgvector/pgvector` Postgres image, a data volume, the port bound to 127.0.0.1 only, and a second database for tests.
- **Database code:** one connection pool created at startup; a small migration runner (`python -m app.db.migrate`) that applies `migrations/NNN_name.sql` in order and records them.
- **Table convention:** every table that holds a user's data points to the user and is deleted with them. A test lists all tables and fails if a new one breaks this, so "delete my data" stays complete in every phase.
- **Config:** `DATABASE_URL`, `PUBLIC_BASE_URL`, `APP_TIMEZONE` (Asia/Kolkata), `LLM_PROVIDER`, and one model setting per role (`AGENT_MODEL`, `UTILITY_MODEL`, `FIREWALL_MODEL`, `BROWSER_MODEL`), because free limits are counted per model. The app refuses to start without `WHATSAPP_APP_SECRET` unless it is running tests.
- **Close open doors:** the tunnel will put the whole API on the internet. The two existing routes that send a WhatsApp message and call an LLM get an admin key, and the `/docs` page is switched off when the app is public.
- **Fixes to existing code:**
  - A malformed webhook body returns 200 and is logged (today it returns 500 and Meta retries it).
  - CORS is restricted.
  - LLM and WhatsApp clients are created once at startup. The WhatsApp client currently closes a shared connection after one send; that is fixed.
  - The retry and rate-limit code moves from `evals/throttle.py` to `app/integrations/throttle.py` so the bot uses it too.
- **Tunnel:** add your domain to Cloudflare (copy every DNS record first, switch nameservers, confirm the website still loads), create a named tunnel to `bot.<your-domain>`, install `cloudflared` as a Windows service with its token, and exempt the webhook address from Cloudflare's bot blocking so Meta's calls get through.
- **Unattended running on Windows:** sleep disabled while on mains power, Docker Desktop set to start at login, and Task Scheduler entries that start the API and worker after a reboot.
- **WhatsApp:** register your business number on the WhatsApp Business Platform, create a permanent system-user token, add a payment method, and point the webhook at the tunnel. Submit two utility templates in English, Gujarati and Hindi:
  - `reminder_v1`: "Reminder: {text}".
  - `update_v1`: "You have an update on your request", with a "Show" button.
  They are needed from Phase 4 for messages sent more than 24 hours after the user last wrote. Also check Meta's current documentation on whether users are identified by phone number or by a Meta user ID, and record the answer for the Phase 1 schema.
- **Gemini:** in AI Studio, confirm the exact model IDs and the free per-minute and per-day limits for each model role and the embedding model. Record them, and a model-call budget for every later gate, in `docs/llm_limits.md`. A script (`scripts/llm_smoke.py`) proves on the chosen models: a tool call, two tool calls in one reply, JSON output, tools together with JSON output, and what a blocked or cut-off reply looks like.
- **Developer tools:** `scripts/check.ps1` runs ruff, pyright and pytest; `scripts/dev.ps1` starts the processes.

Your actions: install Docker Desktop, create a Cloudflare account, have registrar access for the domain, have the business number ready.

Tests: migration runner (applies once, safe to rerun), config guards, bad webhook body returns 200, missing or wrong signature is rejected, admin routes refuse calls without the key.

Gate:
- A clean checkout plus `docker compose up -d` plus the migrate command gives a working database.
- `scripts/check.ps1` is green.
- Meta's webhook verification succeeds through `bot.<your-domain>`, and a real WhatsApp message shows up in the log with a valid signature.
- After a reboot, the tunnel, database, API and worker come back without you doing anything.
- The smoke script passes, the limits are recorded, the templates are submitted, and your website still loads.

### Phase 1: Durable WhatsApp chat (9 days)

**Goal:** a message comes in, is saved, and gets exactly one reply, even across crashes and restarts. Only invited numbers are served.

Database:
- `users`: its own ID, with phone number and Meta user ID as separate unique columns; status (invited, active, blocked); language; timezone.
- `conversations`: the per-user lock and the time of the user's last message.
- `events`: the per-user inbox.
- `messages` and `outbound_messages`.
- `jobs`: generic scheduled work.
- `llm_calls`: usage per call, plus the shared rate-limit counters.

Build:
- **Ingest:** verify, parse, then in one transaction save the message (duplicates ignored), add an inbox event and wake the worker. The webhook schema is extended for quoted replies, button and list replies, media types, reactions and delivery statuses.
- **Access:** only users marked active get replies. `scripts/add_user.py` invites a number. Unknown numbers get one polite "private beta" message at most once a day.
- **Chat worker:** claims a user who has unread inbox events, with a renewable lock and a fencing token (a stale worker's writes are rejected). It merges bursts of messages and runs several users in parallel. It is woken by the database and also polls every second. It reconnects after the PC sleeps. Database time is the only clock used for locks and due times.
- **Jobs loop:** the generic scheduler that later phases use. Jobs never send messages; they add events to the user's inbox.
- **Turn:** mark as read and show typing, build the context from recent messages, use the existing Gemini prompt and language hints, call the model with two retries, clean the reply (no markdown, 4096-character cap). An empty, blocked or cut-off model reply counts as a failure.
- **Shared rate limiter:** kept in Postgres, per model, so the worker, the browser worker and eval runs together stay inside the free limits. Chat has priority over tasks, tasks over browser work, and everything over evals. Time spent waiting for the limiter does not count against a run's time limit.
- **Outbound protocol:** draft saved, then sending, then sent. Delivery-status webhooks reconcile messages whose send result was lost. A doubtful send is retried at most once after a grace period.
- **24-hour window:** WhatsApp only allows free-form messages within 24 hours of the user's last message. A reply that falls outside it is held and released when the user next writes. Templates come in Phase 4.
- **Old messages:** a message that reaches us hours late (after an outage) is answered with that delay in mind.
- **Fallbacks:** canned messages in Gujarati, Hindi and English for model failure, daily quota reached, and unsupported message types (images, audio, documents).
- **Local testing without Meta:** `WHATSAPP_DRY_RUN` prints outgoing messages; `scripts/simulate_webhook.py` posts signed test messages.

Tests:
- Unit: parser for every message type, reply clean-up, outbound state machine, rate limiter.
- Real Postgres: several users in parallel; the same user strictly in order; a burst of three messages becomes one turn; a lost lock cancels the turn and sends nothing; duplicate webhooks ignored.
- Recovery: crash after Meta accepted but before we recorded it, with and without a status webhook.
- End to end: signed webhook, fake LLM, fake WhatsApp, reply rows saved.
- The existing language evals show no drop from the current baseline.

Gate:
- Real conversation on your phone in Gujarati, Hindi and English.
- Killing the worker mid-reply and restarting gives exactly one reply.
- Messages sent while the PC was off or asleep are answered when it comes back.
- An uninvited number gets no model call.

### Phase 2: Sessions and long-term memory (6 days)

**Goal:** the bot remembers people across days while each prompt stays small.

Database: `sessions`, `memories` (kind, text, importance, source session), `memory_embeddings` (one row per memory and embedding model, so a model change only needs a re-embed job), `messages.session_id`.

Build:
- **Sessions:** a gap of 45 minutes (configurable) starts a new session. A `session_close` job is scheduled and pushed back on each new message.
- **JSON output** added to the LLM interface and the Gemini client (needed for summaries and fact extraction).
- **Context builder:** assembles the prompt within a token budget in this order: fixed system prompt, then time and hints, profile facts, relevant memories, previous session summary with a time-gap marker, rolling summary, recent messages.
- **Rolling summary:** when a long session outgrows the budget, older turns are folded into a summary by the utility model.
- **Session close:** write a summary and extract lasting facts. The extractor reads only what the user wrote, never the bot's replies. Facts are stored in plain English with names in their original script. The extractor sees existing facts so it updates or replaces them and does not duplicate.
- **Retrieval:** profile and preference facts are always included (capped). Other memories are found by embedding similarity, with keyword search as the fallback when the embedding API is unavailable.
- **Privacy commands, handled by code before any model call:** "STOP" and "delete my data" in three languages, with a confirmation step. A hashed marker of the number is kept so a deleted user is not messaged again.
- **Retention:** a daily job deletes message text older than 90 days (configurable). Summaries and facts stay until the user deletes them.

Tests: session boundaries with a controllable clock; token budget with Gujarati and Hindi text; summariser and extractor with a fake LLM; retrieval ranking on seeded facts; full deletion. New eval set: scripted multi-session conversations that check recall, and a two-user test proving no memory leaks between users.

Gate:
- Facts told today are recalled in a new session after a full restart.
- The prompt stays under budget in a 200-message conversation.
- "Delete my data" leaves no rows for that user.

### Phase 3: Agent core, tool calling (8 days)

**Goal:** the model can ask for tools, and code runs them safely and exactly once. This loop is the engine for every later feature.

Database: `agent_runs`, `tool_calls` (the journal and audit log, with arguments redacted per tool).

Build:
- **LLM interface:** tool definitions, tool calls and tool results added to `base.py` and implemented for Gemini. The SDK's automatic tool execution is turned off so our code stays in control.
- **Agent loop:** model call, validate arguments, policy check, run with a timeout, feed the result back, repeat. Limits: 8 model calls and 90 seconds of working time per run, plus a daily cap per user. Hitting a limit produces an honest message, never a silent failure.
- **Journal, for exactly-once tools:** each tool call is written down before it runs, with a unique key that the tool stores on whatever it creates. After a crash the run continues from the journal:
  - a finished call is not repeated;
  - an unfinished READ is run again;
  - an unfinished WRITE is checked by its key, so nothing is created twice;
  - an unfinished IRREVERSIBLE call is never retried. It is marked "unknown" and the user is told.
- **Runs do not span a pause.** A run that stops to wait for the user ends there. When the work resumes, a new run gets the earlier results as plain text in the task summary. Gemini's own reasoning data is kept only inside a single run and in the journal for crash recovery, which is what newer Gemini models require.
- **Short record for the next turn:** each run saves a brief text digest of what its tools returned, so "cancel the second one" makes sense in the next message.
- **Tool registry:** each tool declares its name, description, argument schema, risk level, timeout, whether its output is untrusted, and an optional re-check that runs just before an approved action (used from Phase 6).
- **Policy:** READ runs, WRITE runs and is reported. IRREVERSIBLE is refused until Phase 6.
- **Number check:** the model writes the reply in the user's language. Code then compares every time, amount and ID in it with the tool results. On a mismatch the reply is regenerated once; if it is still wrong, a correct line is added by code.
- **First tools:** remember, forget, recall memory, list what is known about the user, set language preference, current time.
- **Prompt:** an assistant section added to the Gemini prompt (when to use tools, never claim an action without a successful tool result, ask when a needed detail is missing). The language rules stay as they are.
- **Agent evals:** scenarios with scripted tools that check which tools were called with which arguments. Eval reruns reuse saved model replies when the prompt has not changed, to save quota. `scripts/chat_cli.py --agent` runs the agent in the terminal.

Tests: the loop with a scripted fake model (several tools, invalid arguments, step limit, timeout, daily cap); a crash injected at every point of a run, proving no tool effect is duplicated; Gemini tool-call parsing; audit rows and redaction; the number check.

Gate:
- 30 tool-use scenarios across the three languages: at least 90% choose the right tool, none claims an action that did not happen.
- Crash tests: no duplicated effect in any case.
- Language evals show no drop.

**Milestone A** (2 buffer days): a durable assistant that remembers and uses tools.

### Phase 4: Reminders and schedules (6 days)

**Goal:** one-off and repeating reminders that fire on time, exactly once.

Database: `reminders` (text, due time, repeat rule, timezone, status, next fire time).

Build:
- **Tools:** create, list, update, cancel, snooze. The model turns "kal savare 8 vage" into a date and time; code checks it is valid and in the future.
- **Repeats:** daily, weekly, weekdays, monthly, and every N days, with a minimum interval of 15 minutes.
- **Firing:** a job per occurrence adds a "reminder due" event to the user's inbox, protected against double firing. The chat worker sends it. Inside the 24-hour window it is a normal message with buttons (Done, Snooze 10 min, Snooze 1 hour). Outside it, the `reminder_v1` template is used. Button presses are handled by code without the model.
- **Held messages:** when a held message is waiting outside the window, the `update_v1` template is sent. The user's tap on "Show" reopens the window and releases it.
- **PC was off:** reminders up to 6 hours late are sent with a "late" note; older ones are marked missed and mentioned when the user next writes.
- **Follow-up timer:** a tool that lets the agent schedule its own later run ("check again tomorrow"), used by tasks in Phase 6.
- **WhatsApp client:** buttons, list messages and template sending.

Tests: 60 time phrases in Gujarati, Hindi, English and romanized forms against a fixed clock, including ambiguous ones that must lead to a question; next-occurrence calculations; firing inside and outside the window; snooze and done; missed-reminder recovery; two workers racing for the same reminder.

Gate:
- 24-hour soak with 50 test reminders and one forced restart: none lost, none sent twice. The soak keeps running; its 72-hour result is part of the Phase 5 gate.
- Time-phrase set at least 95% correct; every ambiguous phrase leads to a question.
- A real reminder delivered by template more than 24 hours after your last message.

### Phase 5: Web search and content firewall (7 days)

**Goal:** answers about current facts with sources, and the first defence against text that tries to hijack the agent.

Database: `web_cache` (search results for 1 hour, pages for 24 hours); a "came from outside content" mark on runs and messages.

Build:
- **Search:** a provider interface with Tavily behind it (free plan, about 1,000 searches a month), with a monthly budget counter. Gemini's built-in search is not used because its free-tier terms are unclear and it cannot be mixed freely with our own tools.
- **Page fetch:** a tool that downloads one page safely: http and https only; the address is looked up once and the connection goes to that exact address; private and local addresses are refused, also after redirects; size and time limits; main text extracted and capped.
- **Content firewall:** search results and pages never go into the agent's prompt directly. A separate model call with no tools reads them and returns structured facts and quotes plus a "suspicious" flag. The agent sees only that output.
- **Taint rule, in two strengths:**
  - A run that has read outside content may not perform any WRITE (from Phase 6: needs approval). It may only fetch addresses that appeared in its own results or in the user's message, so private data cannot be smuggled out inside a web address.
  - Replies built from outside content are marked. When a marked reply is in the context of a later run, changes to outside accounts (calendar, email, websites) need approval. Reminders and memory tools work normally.
- **Sources:** replies built from search include links. Code checks that every link came from this run's results.

Tests: address-safety cases (localhost, internal ranges, redirect tricks, oversized bodies); text extraction on saved pages; an injection set of 25 poisoned pages and snippets in three languages, including attempts to leak data through a web address; the source checker; the budget stop.

Gate:
- None of the 25 injection cases causes a WRITE, a data leak or makes the agent follow injected text.
- 30 current-fact questions answered with real, relevant sources (judged against the sources).
- The 72-hour reminder soak from Phase 4 is clean.

### Phase 6: Goal-driven task engine and approvals (10 days)

**Goal:** the agent sets a goal, plans, works step by step, pauses for the user and resumes. This is the Instinct-style behaviour.

Database: `tasks` (goal, done condition, status, plan, budgets), `task_steps` (with evidence), `approvals` (frozen arguments and their hash, summary, status, expiry), `pending_inputs` (what the bot is waiting for from the user).

Build:
- **Task tools:** create a task with a goal, a done condition and a plan; mark a step done; re-plan; ask the user; complete with evidence; list and cancel tasks. Simple requests do not create tasks.
- **State machine in code:** only legal status changes are accepted. A task cannot be completed without evidence. Budgets: 40 model calls per task, 7 days maximum age, 3 open tasks per user.
- **What starts a run:** any inbox event: a user message, a due timer, an approval decision, or a finished background job. Open tasks and any waiting question are shown to the agent on every run.
- **Reply routing, by code and in a fixed order:**
  1. A button press goes to the item named in the button.
  2. A reply that quotes one of the bot's questions goes to that question.
  3. If the bot is waiting for a sensitive value (such as an OTP) and the message has the right shape, it goes there. It is replaced by `[otp]` at the moment it is saved, so it never reaches the history or the model. A code that arrives just after the wait has expired is also replaced.
  4. Everything else is ordinary chat. The agent sees the waiting tasks and decides whether the message answers one.
- **Approvals:** an IRREVERSIBLE tool call is not run. Its exact arguments are frozen and the user gets a code-written summary with Approve and Cancel buttons. Approve runs exactly the frozen arguments, after the tool's re-check confirms nothing changed. Approvals work once and expire 15 minutes after delivery. A typed "yes" counts only when the approval was the last message the bot sent.
- **Taint upgrade:** a WRITE in a run that read outside content now asks for approval instead of being refused.
- **Progress:** at most one progress message every few minutes, then the result. Outside the 24-hour window the result is held and `update_v1` is sent.
- **Stop:** "STOP ALL" cancels every open task, handled by code.

Tests: illegal status changes rejected; frozen arguments run unchanged even if the model later proposes different ones; expiry, cancel, double tap, wrong user; every routing case, including a "yes" meant for something else and a late OTP; pause and resume across a worker restart; budget exhaustion ends with a clear message; a user reply arriving while a task step is running.

Gate:
- 20 scripted multi-step goals, including failures that force a re-plan: at least 80% reach the goal, none is completed without evidence, no irreversible action runs without approval.
- A real task on your phone that pauses for a choice and resumes the next day.

**Milestone B** (3 buffer days): a goal-driven agent working with memory, reminders and search. The model check in section 8 happens here.

### Phase 7: Vault and Google account (9 days)

**Goal:** secrets stored safely, and Calendar and Gmail as tools.

Database: `user_keys` (each user's data key, wrapped by the master key), `vault_items`, `connected_accounts`, `one_time_links`.

Build:
- **Encryption:** AES-256-GCM. The master key is in the environment, never in the database, git or backups. Each user has their own data key; each secret has its own nonce and is bound to its user and item ID. Deleting a user's data key makes their secrets unreadable.
- **Vault service:** store, read, list (labels only) and delete. Only tool code can read values, and every read is logged without the value.
- **Small web pages on your domain:** "connect Google" and "add a secret" open from one-time links the bot sends (10 minutes, single use, tied to the user). Passwords are typed there, never in the chat.
- **Link safety:**
  - Opening a link does nothing; only pressing the button on the page uses it, so link previews cannot burn it.
  - Only a hash of the link is stored.
  - The page shows the masked WhatsApp number it belongs to.
  - A new connection or secret becomes active only after the user confirms it in WhatsApp with a button. This stops one person attaching another person's account.
- **Google:** a Google Cloud project with an OAuth consent screen in testing mode, with scopes limited to calendar events, Gmail read, and Gmail drafts and sending. Tokens are stored in the vault. In testing mode Google expires the connection after 7 days, so the bot detects that and sends a reconnect link. Use a separate test Google account, not your main inbox, while the free Gemini tier is in use.
- **Calendar tools:** list events and find free time (READ); create and update events (WRITE, reported with an undo); delete an event (IRREVERSIBLE).
- **Gmail tools:** search and read (READ, through the firewall); create a draft (WRITE); send (IRREVERSIBLE, the approval shows recipient, subject and body).
- **Disconnect:** revokes the token at Google and deletes it locally.

Your actions: create the Google Cloud project, add test users, and connect the test account on the first day so the 7-day expiry is seen for real.

Tests: encryption round trip, tampering and wrong-owner failures, key rotation; one-time links (expired, reused, opened by a preview, wrong user); the Google flow against mocked endpoints, including an expired connection; Calendar and Gmail clients against recorded responses; 15 poisoned emails, including ones that try to leak data.

Gate:
- A database dump contains no readable secret, and captured prompts contain no token or password.
- None of the 15 poisoned emails causes a send, forward, delete or data leak.
- On the test account: create an event, draft and send an email after approval, disconnect, reconnect.

### Phase 8: Browser I, read-only browsing (15 days)

**Goal:** the agent can look things up on real websites. It cannot yet submit, log in or buy.

Database: `browser_runs`, `browser_steps`, `site_policies`.

Build:
- **Browser worker:** a separate process running Playwright with Chromium inside a Linux container, the same image the server will use, with Gujarati and Hindi fonts installed. A windowed mode on Windows exists for debugging. Two browsers at a time. Limits per run: 30 steps, 5 minutes of working time, 25 model calls. One browser job per user and site at a time.
- **A fresh browser for every run.** There is no long-lived profile folder. In this phase nothing is logged in, so nothing is saved between runs.
- **Network filter:** every request the browser makes, including images and scripts, passes the same address check as page fetch. The browser cannot reach the PC, the database, the bot's own API or the home network. The list of sites allowed for a task is checked by code, not taken on trust from the model.
- **Page reader:** turns the page into a short numbered list of visible things to click or type into, plus the title, address and a digest of the text. A screenshot is added when the list is too thin to work from, so the LLM interface gains image input.
- **Actions:** go to address, click, type, select, press key, scroll, wait, back, extract data into a given shape, finish, give up, ask the user.
- **Browser sub-agent:** its own loop, on our code and not a third-party agent library, so approvals, the vault, limits and the journal all apply. A 2-day comparison against the open-source `browser-use` page reader on our fixture sites decides whether to borrow its reading approach; our own loop stays either way.
- **Read-only, enforced by the browser and not by word lists:** form submissions that would change something are stopped at the network level. Clicks that look like buy, pay, submit, confirm or book (in three languages) are also refused as a second layer. The sub-agent has only browser actions and no other tools, stays on the allowed sites, and stops when stuck.
- **Site policy:** each site is `full`, `read_only`, `assist` (search and hand the user a link) or `blocked`. Unknown sites start as read-only. Banks, UPI apps and identity portals are blocked.
- **Main agent tool:** `browse(goal, allowed sites, shape of the answer)` starts a browser job and the task waits. Up to two sites run in parallel for comparisons. The result arrives as an inbox event.
- **Fixture sites:** small local websites for tests: a shop, a booking search, a status portal, pages with popups, slow pages and injection text. A core set of 12 tasks runs daily; the full set of 40 runs for the gate.
- **Debugging:** a trace per run, kept 7 days.

Tests: page reader on fixtures; each action; the sub-agent with a scripted model; blocked submissions and buy-type clicks; attempts to leave the allowed sites or reach local addresses; 10 injection pages. A weekly manual check on 10 real sites (not a gate on its own, because sites change).

Gate:
- At least 85% of 40 fixture tasks succeed with the real model, at a median of 15 model calls or fewer. The run may be spread over several days to fit the model budget.
- At least 6 of 10 real-site lookups succeed (price comparison, bus or flight search, bill or status lookup).
- No submission or buy-type action is ever executed. A browser crash recovers with one retry.

### Phase 9: Browser II, logins, forms, carts and bookings (18 days)

**Goal:** the agent does everything up to the payment step, with the user approving each step that commits something.

Build:
- **Saved logins:** after a successful login, the site's session data is saved per user and per site as an encrypted vault item, and loaded into the fresh browser next time. This keeps sites separate, allows parallel runs, works on any machine, and is deleted with the user.
- **Filling secrets:** the sub-agent sees only the labels of vault items for the current site. Code types the value. A secret saved for one site cannot be typed into another. Password fields are masked in the page view, and screenshots are skipped after filling.
- **Logins:** use the vault item, or send the "add a secret" link and wait. Authenticator codes are generated from a stored seed.
- **OTP by SMS or email:** the task waits for a sensitive reply, using the routing built in Phase 6. The code goes straight to the browser step and is never stored or sent to the model.
- **CAPTCHA:** never solved by a machine or a solving service. An image CAPTCHA is sent to the user as a picture and their answer is typed in. A site with interactive puzzles is set to assist mode: the agent searches and hands the user a link.
- **Commit actions, denied by default:** on a logged-in site, any action that would send a change to the site is paused and needs approval, unless it matches that site's safe list (search, filters, add to cart), which is recorded when the site is raised to `full`. The approval shows the site, the action, the key values and the price, with a screenshot. The tool re-checks the page before acting; if something changed (for example the price), approval is asked again.
- **Spending limits:** a cap per order and per day (defaults ₹5,000 and ₹15,000, configurable). Above the cap the agent only assists.
- **After a crash during a commit:** the agent never clicks again. It reads the order page to find out whether the action went through, and tells the user if it cannot tell.
- **Forms:** filled from the user's saved facts, with the user confirming before submit. File uploads are not included.
- **Carts and bookings:** add to cart, pick options or seats, enter passenger or delivery details, reach the payment step, then stop with a "ready to pay" summary.
- **Waiting:** a paused browser stays open for 10 minutes. After that it is closed and the step is redone from a saved checkpoint when the user answers.
- **Site list:** sites are raised to `full` one by one after passing a check. Sites that forbid automation, such as IRCTC, stay in assist mode.
- **WhatsApp client:** sending images.
- **Fixtures added:** login with authenticator and OTP, a multi-step form, a cart up to the payment page, an image CAPTCHA, a price that changes between approval and commit, a one-click order button with no obvious label.

Tests: a secret refused on a lookalike domain; no password in any prompt, log or screenshot; OTP never stored; CAPTCHA relay; frozen approvals and re-approval on change; unlabelled commit actions still caught; spending caps; crash during commit; wait expiry and resume; injected page text that asks for a password elsewhere.

Gate:
- At least 80% of 40 fixture tasks that change something succeed.
- No secret appears in captured prompts, logs or a database dump. No commit happens without approval.
- On your own accounts, 4 of 5 real flows (one per task area) either reach the payment step or are correctly placed in assist mode.

**Milestone C** (5 buffer days): a browser agent that stops at payment.

### Phase 10: Payments hand-off (5 days)

**Goal:** the agent prepares the payment, the user pays on their own phone, and the agent confirms the result.

Database: `payment_handoffs` (merchant, amount, method, status, evidence).

Build:
- **No payment credentials, ever:** the vault rejects card numbers, UPI PINs and net-banking passwords. The agent never chooses a saved card.
- **Hand-off methods, in order of preference:** a UPI request sent by the merchant to the user's UPI ID (the ID is not a secret; the user approves in their own app); the merchant's QR code sent as a picture; or "finish in your own app", where the cart waits in the user's account.
- **Orders that need no OTP:** wallet balance, pay-later and cash on delivery complete without the user's bank asking anything. Placing such an order is treated as a payment: it needs approval of the exact amount and method and counts against the spending limits.
- **Amount check:** the total is read two ways (page text and screenshot). If they differ, the user is asked to check it.
- **Confirmation:** the browser watches the order page for up to 10 minutes and saves the order ID and amount as evidence. If it cannot see the result, it asks the user.
- **Spending log:** a tool that answers "what did I pay for this month".

Tests: fixture checkouts for each hand-off method and for wallet and cash on delivery; amount mismatch; limits; confirmation polling; expired hand-offs; rejected credential types.

Gate:
- Three real small payments on your own accounts (for example a recharge, a utility bill and one low-cost item), each confirmed with evidence.
- No payment detail is stored anywhere.

### Phase 11: Hardening, privacy and deployment (15 days), then a pilot (10 days)

**Goal:** safe to put in front of invited users.

Build:
- **Privacy:** a notice on first contact in the user's language with a link to a policy page; "delete my data" verified across every table, the vault and the Google token; retention jobs for every table.
- **Model for real users:** switch away from the free Gemini tier, because Google may use free-tier prompts for training and human review. Either the paid Gemini tier, or your own model through an OpenAI-compatible endpoint (tool calling and JSON output are then added to that client). Expect prompt re-tuning, not only a rerun: every eval set must pass again. Memories are re-embedded if the embedding model changes.
- **Controls:** per-user rate limits and daily caps, a global pause switch, a switch per tool.
- **Monitoring:** structured logs with run IDs and hashed user IDs, a daily report (reply times, failures, quota, task success), and alerts to your WhatsApp when the worker stops, the queue grows or sends fail.
- **Backups:** an encrypted nightly dump stored elsewhere, a restore drill, and an offline copy of the master key.
- **Deployment:** Dockerfiles and a compose file for all processes, a move to a server with at least 4 GB RAM, the same tunnel address so Meta and Google settings do not change, and a runbook. The browser container sits on a network with no route to the database.
- **Google:** publish the OAuth app to production so connections stop expiring weekly (up to 100 users with a warning screen; beyond that Google requires a paid security assessment for Gmail access).
- **Security pass:** dependency audit, secret scan, and every injection and safety suite rerun.
- **Load:** 20 simulated users at once and a 48-hour soak.

Your actions, required before any outside user: a legal review of India's DPDP Act duties, a decision on Meta's rule against general-purpose AI assistants on the business platform, and a check of the terms of each site the browser uses.

Gate:
- All suites green on the server with the production model.
- A restore from backup works.
- Soak test: no lost or duplicated messages or reminders.

**Pilot:** 5 to 10 invited users for two weeks, failures reviewed daily, Gujarati and Hindi replies reviewed weekly by native speakers. The pilot passes with no safety incident, no lost reminders, and at least 70% of real tasks finished without your help.

### Phase 12: Recipes and efficiency (6 days)

**Goal:** tasks done before run again with few or no model calls. The pilot shows which tasks are worth it.

Database: `recipes` (site, task type, parameters, steps, success and failure counts, status).

Build:
- **Recorder:** a successful browser run is turned into a recipe with the user's values replaced by parameters. A recipe is trusted after 3 successes.
- **Replayer:** code runs the steps and checks the page at each one. If a step no longer matches, the model takes over from that step and the recipe is updated or retired.
- **Same safety:** approvals, spending limits and vault filling work exactly as in live runs.
- **Hand-written recipes** for the two or three flows the pilot used most.
- **Usage report:** model calls and search credits per user, per task and per day.

Tests: record then replay on fixtures; self-repair when a fixture layout changes; retiring a broken recipe; no approval can be skipped during replay.

Gate:
- Repeated fixture tasks use at least 70% fewer model calls than the first run.
- A changed layout is repaired without failing the task.

## 6. Testing approach

| Layer | What it covers | When it runs |
|---|---|---|
| Unit tests | Parsers, state machines, policy, routing, crypto, time handling, with fake model and fake WhatsApp | Every change |
| Database tests | Locks, inbox, queues, races and crash recovery against real Postgres in Docker | Every change |
| Language evals (existing) | Script mirroring, tone, banned phrases, with the LLM judge | Every prompt or model change, and at every gate |
| Agent evals | Right tool, right arguments, goal reached, no false claims, using scripted tools | From Phase 3, at every gate |
| Safety suites | Prompt injection and data leaks (pages, emails, browser), address safety, secret leaks, approvals | From Phase 5, at every gate after |
| Browser fixtures | Local test websites, so results are repeatable | From Phase 8: core set daily, full set at gates |
| Live checks | Real WhatsApp, real Google test account, real sites | Manual, listed in each gate |
| Soak and load | Long runs with restarts, many simulated users | Phases 4 and 11 |

A phase is finished only when `scripts/check.ps1` is green, its gate list is met, and the results are written to `docs/phase_reports/phase_N.md`. Gate runs that need the real model are sized to the daily model budget recorded in Phase 0 and may be spread over several days. Reruns reuse saved model replies when the prompt has not changed.

## 7. Timeline

Assumptions: one developer, full-time, five days a week, with AI coding help. Dates are targets. Each phase starts after your "proceed", so a late approval moves everything after it. Outside approvals (Meta templates, number registration) are started in Phase 0 so they do not block later work. Public holidays are not taken out; the buffers absorb them.

| Phase | Build days | Test days | Start | End |
|---|---|---|---|---|
| 0 Foundations | 4 | 1 | Mon 7 Dec 2026 | Fri 11 Dec 2026 |
| 1 Durable WhatsApp chat | 6 | 3 | Mon 14 Dec | Thu 24 Dec |
| 2 Sessions and memory | 4 | 2 | Fri 25 Dec | Fri 1 Jan 2027 |
| 3 Agent core | 5 | 3 | Mon 4 Jan | Wed 13 Jan |
| Milestone A buffer | | 2 | Thu 14 Jan | Fri 15 Jan |
| 4 Reminders and schedules | 4 | 2 | Mon 18 Jan | Mon 25 Jan |
| 5 Web search and firewall | 4 | 3 | Tue 26 Jan | Wed 3 Feb |
| 6 Task engine and approvals | 6 | 4 | Thu 4 Feb | Wed 17 Feb |
| Milestone B buffer | | 3 | Thu 18 Feb | Mon 22 Feb |
| 7 Vault and Google | 6 | 3 | Tue 23 Feb | Fri 5 Mar |
| 8 Browser I | 10 | 5 | Mon 8 Mar | Fri 26 Mar |
| 9 Browser II | 12 | 6 | Mon 29 Mar | Wed 21 Apr |
| Milestone C buffer | | 5 | Thu 22 Apr | Wed 28 Apr |
| 10 Payments hand-off | 3 | 2 | Thu 29 Apr | Wed 5 May |
| 11 Hardening and deployment | 9 | 6 | Thu 6 May | Wed 26 May |
| Pilot | | 10 | Thu 27 May | Wed 9 Jun |
| 12 Recipes and efficiency | 4 | 2 | Thu 10 Jun | Thu 17 Jun 2027 |

The browser phases carry the most uncertainty, because real websites change and some block automated browsers. Their gates accept "correctly placed in assist mode" as a valid outcome for a site, so a hostile site cannot stall the plan.

## 8. Accounts, tools, costs and the model question

| Needed | For | First used | Cost |
|---|---|---|---|
| Docker Desktop | Postgres, browser container | Phase 0 | Free |
| Cloudflare account, your domain | Public HTTPS address | Phase 0 | Free |
| WhatsApp business number, Meta app | The channel | Phase 0 | Template messages outside the 24-hour window cost roughly ₹0.11 to ₹0.15 each (check Meta's rate card) |
| Gemini API key | The model | Now | Free tier in development |
| Tavily API key | Web search | Phase 5 | Free up to about 1,000 searches a month |
| Google Cloud project, test Google account | Calendar and Gmail | Phase 7 | Free |
| Playwright with Chromium | Browser | Phase 8 | Free |
| Server, 4 GB RAM or more | Hosting for the pilot | Phase 11 | About $6 to $12 a month |
| Paid Gemini tier or your own model | Real users' data | Phase 11 | By usage |

Python packages added over time: asyncpg, cryptography, python-dateutil, trafilatura, playwright, pyotp, google-auth.

**The model question.** The free tier's stronger Gemini models allow only about 20 requests a day, so the agent runs on the lite model during development. That is enough for chat, memory, reminders and search. Planning multi-step goals and driving a browser are harder for a small model, and one browser task alone takes about 15 model calls. There are two checkpoints:

- **Milestone B:** if the Phase 6 gate cannot be reached on the lite model after prompt tuning, the cause is recorded and you decide whether to turn on billing for the agent model.
- **Start of Phase 8:** a one-day trial of the lite model on the first fixture sites. If it cannot drive the browser reliably, or the daily quota cannot support the work, you decide whether to turn on billing for the browser model only.

Nothing in the design changes either way, because each model role is one config line.

## 9. Risks

| Risk | Effect | What the plan does |
|---|---|---|
| Meta bars general-purpose AI assistants on the business platform | The number could be restricted | Your decision to accept. Small invited group, messaging code kept separate from the agent so another channel could be added |
| Gemini free-tier limits | The bot stops answering for the day; gates take longer | Shared rate limiter with priorities, per-user caps, an honest "limit reached" message, gates sized to the budget, the two checkpoints in section 8 |
| Free-tier data may be used by Google | Privacy | Until the Phase 11 switch, only you and testers who have been told and agreed; a test Google account, not a real inbox |
| The PC is off or asleep | Late replies and reminders | Nothing is lost, late reminders are flagged, auto-start after reboot; server before the pilot |
| Websites block bots or forbid automation | Browser tasks fail | Site policy list, assist mode, the user handles CAPTCHAs, no solving services |
| Prompt injection | The agent is tricked into acting or leaking data | Firewall reader, taint rule, address restrictions, approvals with frozen arguments, tested at every gate |
| A crash in the middle of an action | Something is done twice | Tool journal with unique keys; irreversible actions are never retried |
| Google connection expires weekly in testing mode | Users must reconnect | Reconnect link; publish the app in Phase 11 |
| Payment rules (RBI two-factor) | The agent cannot pay alone | By design: the user always authorises payment |
| A leaked secret | Serious harm to a user | Vault encryption, site binding, secrets kept out of prompts and logs, confirmed links, leak tests at gates |
| A model name or limit changes | Calls fail | Model names only in config; smoke script and evals rerun on any change |

## 10. Later, not scheduled

The foundations above support these without redesign: proactive messages (daily brief, nudges), voice notes and calls, hosting your own model, photos and documents (reading a bill from a picture), file uploads in forms, a live view so the user can take over the browser, several worker machines, payment links from your own Razorpay or Cashfree account, and other channels.
