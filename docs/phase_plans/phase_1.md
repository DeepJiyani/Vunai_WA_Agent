# Phase 1 Detailed Plan: Durable WhatsApp chat

This plan is based on `docs/agent_development_plan_v1.1.md` (section 5, Phase 1) and on the code as of Tuesday 8 December 2026, after Phase 0 (last commit `1ad1056`).

The phase runs from Wednesday 9 December to Monday 21 December 2026, 9 working days. The main plan dated it 14 to 24 December; Phase 0 finished three days early.

Status: approved on 8 December 2026. The main plan stays at version 1.1.

## Context

Today the bot receives WhatsApp messages and only writes them to the log. Nothing is saved, nothing is answered, and nothing survives a restart.

Phase 1 makes it a real chat:
- each message is saved;
- it is answered exactly once, in the user's language;
- that holds through crashes, restarts and the PC being off;
- only invited numbers get answers.

Every later phase uses what this phase builds:
- the per-user inbox and lock;
- the jobs loop;
- the outbound protocol;
- the shared model-call limiter.

## 1. Goal and scope

**Goal (from the main plan):** a message comes in, is saved, and gets exactly one reply, even across crashes and restarts. Only invited numbers are served.

| In Phase 1 | Not in Phase 1 |
|---|---|
| Tables `users`, `conversations`, `events`, `messages`, `outbound_messages`, `jobs`, `llm_calls` | Sessions, summaries, long-term memory, token budget (Phase 2) |
| Webhook saves every message type, ignores duplicates, wakes the worker; status updates reconcile sends | Tool calls, JSON output (Phases 2 and 3) |
| Access: unknown / invited / active / blocked; `scripts/add_user.py`; one "private test" notice a day | Templates and messages outside the 24-hour window (Phase 4) |
| Chat worker: claim, renewable lock with fencing, burst merge, parallel users, wake-up plus polling, recovery after sleep | Reading images, voice or documents (later, section 10 of the main plan) |
| Turn: mark as read, typing indicator, recent history, existing Gemini prompt and hints, 2 retries, clean-up, fallbacks | "Delete my data", STOP (Phase 2) |
| Outbound protocol: draft → sending → sent; doubtful sends; held replies (24-hour window) | Proactive messages (out of scope) |
| Jobs loop with a housekeeping job | Automatic start of API and worker (decision D4, Phase 0) |
| Shared model-call limiter in Postgres, with priorities | |
| `WHATSAPP_DRY_RUN`, `scripts/simulate_webhook.py`, a fake model for tests | |

## 2. Starting point (checked today)

**Ready from Phase 0**
- Postgres 18 with pgvector, the migration runner, the table convention test, and throwaway-schema database tests.
- The app factory and lifespan, the services built once, and the admin key.
- Webhook signature always checked. The tunnel `chat.vunarc.com` works and the WhatsApp account is subscribed.
- An empty worker that starts, checks the database and stops cleanly.
- 214 tests, `check.ps1` green.

**Gaps found in the code**

| Where | Gap |
|---|---|
| `app/schemas/whatsapp.py` | Only text messages and statuses are modelled. `from`, `wa_id` and `recipient_id` are required, which loses username (BSUID) users. Quoted replies, buttons, lists, media, reactions, `user_id` and `biz_opaque_callback_data` are dropped silently |
| `app/api/v1/whatsapp.py` | The whole body is validated at once, so one odd item loses every other item. Nothing is saved |
| `app/integrations/whatsapp_client.py` | It can't tell "never sent" from "maybe sent": connect errors and read timeouts both become 504. A reply without a message ID becomes the string `"unknown_wamid"`. There is no mark-as-read, no typing indicator and no dry run |
| `app/integrations/gemini_client.py` | No timeout. `finish_reason` is buried; the block reason, thinking tokens and cached tokens are not captured |
| `app/bot/chat_session.py` | `ChatSession.send` turns an empty reply into "Sorry, I can't help with that one.", which hides the failure. History lives only in memory |
| Model name | It comes from `app/bot/prompts/gemini/settings.toml`; `AGENT_MODEL` is not used |
| Reply clean-up | None. Markdown and a too-long reply are only detected in the eval checks (`evals/checks.py`) |
| `POST /api/v1/whatsapp/messages/text` | Sends directly, outside any lock (would break rule 3 once the worker sends) |
| Evals | No full baseline on the current Gemini prompt (`2048a0a8570a`); the last full run was on an older prompt |

**Reused as it is**
- From `app/bot/`:
  - `build_turn_hint`, `build_language_hint` and `detect_script`;
  - `load_prompt` and the `PromptBundle.render` function;
  - the Gemini prompt files.
- `verify_meta_signature` and `generate_meta_signature`.
- `call_with_retry`'s backoff rules, as a model for the new retry loop.
- `RedactingFilter`; `create_pool`, `run_migrations` and `assert_schema_current`.
- The test fixtures in `tests/db/conftest.py`.

## 3. Design

### 3.1 One message, end to end

1. **The API saves it.** Meta posts the message. The API checks the signature, then splits the body into items. For each message it runs one short transaction:
   - finds or creates the user;
   - saves the message (a duplicate stops here);
   - adds an inbox event;
   - updates the time of the user's last message;
   - sends `pg_notify`.

   It answers 200 straight away. If the database fails, it answers 503 so that Meta sends the message again.
2. **The worker picks it up.** It is woken by the notify, or by its 1-second poll. It claims the user once that user has been quiet for 2.5 seconds, or at most 8 seconds after their first unhandled message. The claim raises the user's lock token, which is the fencing token.
3. **The turn runs.** The worker:
   - loads the unhandled events by ID;
   - marks the last message as read and shows "typing";
   - builds the recent history;
   - calls Gemini through the shared limiter (at most 3 attempts);
   - cleans the reply.
4. **The reply is saved before it is sent.** One fenced transaction saves the reply in the history, creates an outbound draft and marks exactly those events as handled.
5. **The reply is sent.** One fenced transaction checks the 24-hour window and moves the draft to `sending`. The worker calls Meta, then records the outcome without the fence.
6. **Meta's status updates complete the record.** Later status updates (sent, delivered, read, failed) are matched by the message ID, or by our own reference `ob:<id>:<attempt>:<nonce>`, which Meta returns in `biz_opaque_callback_data`.

### 3.2 Files

| New file | Job |
|---|---|
| `app/db/migrations/002_chat.sql` | The Phase 1 tables (section 4) |
| `app/db/repos/users.py`, `conversations.py`, `messages.py`, `events.py`, `outbound.py`, `jobs.py`, `llm_calls.py`, `heartbeats.py` | One file per table, plain SQL |
| `app/messaging/parse.py` | Raw webhook JSON → `InboundMessage` / `StatusUpdate`, item by item |
| `app/messaging/inbound.py` | The ingest transactions (message, status) |
| `app/messaging/outbound.py` | The send protocol: draft → sending → result, doubtful check, held release |
| `app/messaging/fallbacks.py` | Fixed texts in Gujarati, Hindi and English (section 3.8) |
| `app/worker/chat_worker.py` | Claim loop, parallel turns, start-up clean-up of this PC's old locks |
| `app/worker/lock.py` | Claim, renew, fence, release; one heartbeat task for all held locks |
| `app/worker/wakeup.py` | LISTEN on its own connection, watchdog, reconnect, detection of the PC waking from sleep |
| `app/worker/turn.py` | One turn for one user |
| `app/worker/model_call.py` | Limiter, 3 attempts, failure kinds, `llm_calls` rows |
| `app/bot/reply.py` | One model attempt → cleaned reply or `ReplyFailure`. Used by the worker, `chat_cli` and the evals |
| `app/bot/cleanup.py` | Removes markdown and caps the reply at 4096 characters. The markdown and reasoning-leak patterns move here from `evals/checks.py` |
| `app/bot/context.py` | DB rows → `list[ChatMessage]` (Phase 2 extends it) |
| `app/scheduler/jobs_loop.py`, `handlers.py` | Generic jobs loop; Phase 1 handler: `housekeeping` |
| `app/integrations/llm_limiter.py` | The shared limiter (section 3.9) |
| `app/integrations/fake_client.py` | Scripted model for tests and quota-free local runs (`LLM_PROVIDER=fake`, refused in production) |
| `scripts/add_user.py` | Invite, block, unblock, list |
| `scripts/simulate_webhook.py` | Posts signed test webhooks to the local API |
| `tests/support/` | Shared signing helper, fake Meta server, worker subprocess runner |

| Changed file | Change |
|---|---|
| `app/schemas/whatsapp.py` | All message types; `from`, `wa_id` and `recipient_id` optional; `user_id`, `parent_user_id`, `recipient_user_id`, `context`, `biz_opaque_callback_data`; typed status errors |
| `app/api/v1/whatsapp.py` | Webhook calls `parse` and `inbound`, one transaction per item. The admin send route queues an outbound draft instead of sending |
| `app/api/dependencies.py` | `get_pool` |
| `app/main.py` | API pool settings (section 3.10); a heartbeat row written every 30 s |
| `app/db/pool.py` | `command_timeout`, extra server settings, optional `search_path` (tests) |
| `app/bootstrap.py` | httpx timeouts: connect 5 s, read 30 s, keep-alive 5 s |
| `app/worker_main.py` | Runs the chat worker and the jobs loop. Adds `--crash-at <point>` (development only) |
| `app/integrations/base.py`, `gemini_client.py` | `finish_reason`, `block_reason`, normalised usage (input, output, thinking, cached, total), request timeout |
| `app/integrations/whatsapp_client.py`, `app/services/whatsapp_service.py` | `send_text` raises `NotSent`, `Rejected(code)` or `Doubtful`; `mark_read(typing=True)`; dry run |
| `app/bot/chat_session.py` | Calls `reply.py`; no more hidden fallback |
| `app/bot/prompt_loader.py`, `prompts/gemini/settings.toml` | The model comes from `AGENT_MODEL`; `settings.toml` keeps temperature, token limit and thinking level |
| `app/core/config.py`, `.env.example` | New settings (section 3.11) |
| `evals/checks.py`, `evals/runner.py`, `scripts/run_evals.py` | Import the patterns from `cleanup.py`; use the shared limiter with priority "eval" when the database is configured |
| `tests/db/table_convention.py` | Allow-list `llm_calls` and `service_heartbeats` |
| `docs/runbook.md`, `docs/meta_notes.md`, README, `docs/architecture.md` | Running the worker, inviting users, the new checks |

### 3.3 Webhook: parse and save

- **Parsing** (`parse.py`):
  - Each message and status is checked on its own. A bad item is logged (its type and ID, never its text) and skipped; the others are saved.
  - A message of a type we don't know is saved as `unsupported`, so the user still gets an answer.
- **Types:**

  | Type | What is saved | What the turn does |
  |---|---|---|
  | `text` | The text | Answered |
  | `interactive` (button or list reply) | The button title, and its ID in `payload` | Answered as text |
  | `button` (tap on a template's quick-reply button) | The button text and payload | Answered as text (Phase 4 routes it) |
  | `image`, `audio`, `video`, `document`, `sticker`, `location`, `contacts` | The type, and a caption if any | A media-only turn gets the fixed "text only" message. Mixed with text: the text is answered and the history shows `[photo]` and so on |
  | `reaction` | The emoji and the message it reacts to | No reply |
  | `system` (number changed) | Logged | No reply |
  | quoted reply (`context.id`) | `reply_to_wa_id` | The quoted text is looked up in our messages and our sent replies, and given in the turn notes |
- **Finding the user:** by Meta user ID (BSUID) first, then by phone number. A missing identifier is filled in, but never when another user already has it.
- **Access check while saving:**
  - **Unknown or blocked users:** the message row keeps no text and no content. It exists only so that duplicates are recognised.
  - **Unknown users:** an `unknown_contact` event is added. It records only the detected script, for the notice language.
  - **Blocked users:** no event.
  - **Invited users:** their first message makes them active.
- **Order of locks:** users → conversations → messages, events, outbound messages. One transaction per item, no network calls inside a transaction.
- **API pool:**
  - `lock_timeout` 500 ms and `statement_timeout` 2 s, so a stuck database gives a quick 503, never a hang.
  - `idle_in_transaction_session_timeout` 5 s.
- **Status updates:**
  - They only ever move forward (sent < delivered < read).
  - `failed` with code 131047 (outside the 24-hour window) makes the reply `held`; any other failure makes it `failed`, and it is logged loudly.
  - Our reference is unique per attempt, so a late status from an old attempt cannot change a new one.
- **API heartbeat:** a row in `service_heartbeats` (started at, last seen), updated every 30 s. The doubtful-send check uses it (section 3.7).

### 3.4 Access

| Status | Set by | Gets |
|---|---|---|
| unknown | First message from a number we don't have | At most one "private test" notice a day, in the script they wrote in. **No model call** |
| invited | `add_user.py --phone 9198...` | Becomes active with their first message, which is answered |
| active | | Normal chat |
| blocked | `add_user.py --block` | Nothing; their messages are not even stored with text |

The worker checks the status again at the start of each turn. A user blocked after their message arrived gets no reply.

### 3.5 Chat worker

- **Claim** (section 4 shows the query):
  - A user can be claimed when their lock is free or expired, and they have either:
    - unhandled events that are ready (quiet for 2.5 s, or 8 s since the first one, or a non-message event); or
    - a draft due to be sent; or
    - a `sending` reply whose check time has passed.
  - The claim uses `FOR UPDATE OF conversations SKIP LOCKED`, gives a 60-second lease and raises the token. Only database time is used.
- **Parallel users:** up to `WORKER_CONCURRENCY` (4) turns at once. One user is never in two turns.
- **Heartbeat:**
  - One task renews all locks this process holds, every 15 s, in a single statement.
  - A lost lock cancels that turn. A send already in flight is protected (`asyncio.shield`), and its outcome is still recorded.
- **Fence:** the first statement of every fenced transaction is `UPDATE conversations ... WHERE user_id = $1 AND lock_token = $2 RETURNING ...`. No row back means a stale worker: roll back and stop.
- **Wake-up:**
  - LISTEN runs on its own connection.
  - A watchdog runs `SELECT 1` every 15 s with a 5-second timeout. If it fails, the worker reconnects with backoff, listens again and polls at once.
  - The 1-second poll keeps working even while LISTEN is down.
- **After sleep:** if the poll sees the wall clock jump by more than 30 s, the worker:
  - expires the pool's connections;
  - restarts the listener;
  - logs it.

  Every loop runs under a supervisor that restarts it after an error.
- **Restart after a crash:**
  - Only one worker process runs per PC. This is enforced by a session advisory lock on the listener connection.
  - When the lock is taken, the new process releases locks left by its dead predecessor on this PC, so a restart answers at once instead of waiting 60 s.
- **Worker pool:** the connection pool holds `WORKER_CONCURRENCY + 4` connections. Settings:
  - `command_timeout` 10 s;
  - `idle_in_transaction_session_timeout` 30 s;
  - `max_inactive_connection_lifetime` 60 s.

### 3.6 The turn

1. **Resume first.**
   - Send any due drafts, oldest first.
   - Check any `sending` reply whose check time has passed (3.7).
   - If the user wrote again, release `held` replies: they become drafts and go out before the new reply.
2. **Load the unhandled events by ID**, at most 20. Increase their attempt count in a fenced transaction.
   - An event that has failed 3 times gets the "model failure" fallback and is closed with its error. A bad message can never use up the quota.
3. If the turn only has outbound work, it ends there: no model call, no "read" mark and no typing indicator.
4. **Mark as read and show typing** for the latest message. This is best effort; a failure is logged, not retried.
5. **Decide what the turn does:**

   | Turn contents | Action |
   |---|---|
   | `unknown_contact` | Fixed notice, if the last notice was more than 24 h ago. No model call |
   | Only media | Fixed "text only" message |
   | Only reactions | No reply |
   | At least one text-like message | Model reply |
6. **Model reply:**
   - The history is the last `CONTEXT_MESSAGES` (20) messages. It skips our replies that never reached the user (failed, unknown, held), merges consecutive messages from the same side, and ends with the user's merged burst.
   - `build_turn_hint` from `app/bot/turn_hint.py` gives the turn notes, plus two extras:
     - a delay note when the newest message is more than `LATE_REPLY_MINUTES` (15) old: "sent about 3 hours ago; acknowledge the delay briefly and answer as of now";
     - the quoted message, if any.
   - Gemini is called through `model_call.py`:
     - the limiter waits for a free slot;
     - each attempt is a row in `llm_calls`;
     - at most 3 attempts.
   - These failures are retried:
     - 429 per minute;
     - Gemini 5xx;
     - timeout;
     - an empty reply;
     - a blocked prompt (`block_reason`);
     - a reply cut off by the token limit (`finish_reason` other than `STOP`).
   - Not retried: authentication errors and the daily quota.
   - After 3 failures, the user gets the "model failure" fallback. With the daily quota reached, they get the "limit reached" fallback, with the reset time in India time.
   - Time spent waiting for the limiter does not count as turn time. The lock keeps being renewed meanwhile.
7. **Clean the reply:**
   - Remove markdown: headings, `**`, bullets, tables, code fences.
   - Remove leaked reasoning.
   - Cut at the last sentence end before 4096 characters.
   - An empty result after cleaning counts as a failure.
8. **Commit in one fenced transaction:**
   - the reply in `messages`;
   - an outbound draft;
   - the loaded events marked handled, by their exact IDs (the row count must match);
   - for a notice, `last_notice_at`.
9. **Send** (3.7), then release the lock.

**Shared reply function** (`app/bot/reply.py`):

```python
async def generate_reply(client: BaseAIClient, bundle: PromptBundle, history: list[ChatMessage],
                         *, now: datetime, model: str, extra_hints: Sequence[str] = ()) -> BotReply
# One attempt. Raises ReplyFailure(kind) with kind in "empty", "blocked", "cut_off".
```

`ChatSession.send`, which `chat_cli` and the evals use, calls this same function. The evals therefore test the code the worker runs.

### 3.7 Outbound protocol

```
draft --(fenced: window open)--> sending --(2xx)----------------> sent -> delivered -> read
  ^                                 |--(NotSent: connect error, 429, 131056)--> draft, with backoff; failed after 5 tries
  |                                 |--(Rejected 131047)---------> held  (released when the user writes)
  |                                 |--(Rejected, other code)----> failed (logged)
  |                                 '--(Doubtful: read timeout, 5xx, crash)--> stays sending until check_after
  '-- doubtful check: retry once ----'                                          then: retry once, or unknown
```

- **The 24-hour window:** checked in the fenced draft→sending step. The draft goes out if the user's last message is less than 23 h 55 min old; otherwise the reply is `held`. Meta's error 131047 has the final word.
- **Every attempt carries `biz_opaque_callback_data = ob:<id>:<attempt>:<nonce>`.** Moving to `sending` also sets `check_after = now + SEND_DOUBT_GRACE_SECONDS` (120), so even a crash leaves a time at which the row is checked.
- **Recording the outcome is not fenced.** It is keyed to the outbound ID and the attempt, and it only ever moves the status forward.
- **The doubtful check** runs when `check_after` has passed and no status has arrived:

  | Situation | Action |
  |---|---|
  | The API (and therefore status delivery) was not up the whole time since sending | Wait longer: until the API start + 15 min, at most 1 hour in total |
  | First doubt, and no newer reply to this user has been sent | Retry once, as a new attempt |
  | Otherwise | `unknown`, logged loudly |

  The Cloud API offers no idempotency key, so this is the best available. A duplicate is possible only if Meta accepted the message, the response was lost, and the status update never arrived while the API was up.
- **Dry run** (`WHATSAPP_DRY_RUN=true`):
  - Sends are printed to the terminal ("[dry run] to …0812: …") and get a fake ID, `dry:<id>:<attempt>`.
  - "Read" marks and the typing indicator are skipped.
  - The same state machine runs.
  - Dry run prints message text by design. It is only for local testing.

### 3.8 Fixed texts (fallbacks)

The language comes from `users.language` if it is set, otherwise from the script of the user's latest text: Gujarati → gu, Devanagari → hi, anything else → en. Romanized Gujarati or Hindi gets English; these are only fixed system messages. The wording avoids gendered verbs, as the persona requires. **Please check the Gujarati and Hindi.**

| Key | English | Gujarati | Hindi |
|---|---|---|---|
| `model_failure` | Sorry, I couldn't reply just now. Please send your message again in a minute. | માફ કરજો, અત્યારે જવાબ આપી શકાયો નહીં. થોડી વાર પછી ફરી મેસેજ મોકલજો. | माफ़ कीजिए, अभी जवाब नहीं दिया जा सका। थोड़ी देर बाद फिर से मैसेज भेजिए। |
| `daily_limit` | I've reached today's limit and can't reply right now. Please write again after {time}. | આજની લિમિટ પૂરી થઈ ગઈ છે, એટલે અત્યારે જવાબ નહીં આપી શકાય. {time} પછી ફરી લખજો. | आज की लिमिट पूरी हो गई है, इसलिए अभी जवाब नहीं दिया जा सकता। {time} के बाद फिर से लिखिए। |
| `text_only` | For now I can only read text messages. Please type what you'd like to say. | હાલ ફક્ત લખેલા મેસેજ જ વાંચી શકાય છે. જે કહેવું હોય તે લખીને મોકલજો. | अभी सिर्फ़ लिखे हुए मैसेज ही पढ़े जा सकते हैं। जो कहना है, लिखकर भेजिए। |
| `private_test` | Hi! This assistant is in a private test, and only invited numbers can use it for now. | નમસ્તે! આ આસિસ્ટન્ટ હાલ પ્રાઇવેટ ટેસ્ટિંગમાં છે, અત્યારે ફક્ત ઇન્વાઇટ કરેલા નંબર જ તેનો ઉપયોગ કરી શકે છે. | नमस्ते! यह असिस्टेंट अभी प्राइवेट टेस्टिंग में है, फ़िलहाल सिर्फ़ इनवाइट किए गए नंबर ही इसे इस्तेमाल कर सकते हैं। |

### 3.9 Shared model-call limiter

- **Limits:** set per model in config (`LLM_LIMITS`). The defaults come from `docs/llm_limits.md`; for example `gemini-3.5-flash-lite` has 15 calls a minute and 500 a day.
- **`acquire(model, purpose, user_id)`**, in one transaction:
  1. `pg_advisory_xact_lock(<namespace>, hashtext(model))`, as its own statement;
  2. count the `llm_calls` rows for that model in the last 60 s and since midnight Pacific time. Every status counts, including reserved rows from a process that died, because the request may have reached Google;
  3. compare the counts with the cap for this priority;
  4. insert a `reserved` row, using `clock_timestamp()`.

  If the cap is reached, it returns either the wait time or "daily limit reached".
- **Priorities:**

  | Purpose | Share of the daily limit it may use | Calls a minute |
  |---|---|---|
  | chat | 100% | All |
  | task (Phase 6) | 90% | 2 left free for chat |
  | browser (Phase 8) | 80% | 2 left free for chat |
  | eval | 70% (350 of 500) | 2 left free for chat |
- **Google's quota answers:**
  - A 429 "per day" writes `error_code = quota_day`. The model then counts as used up until midnight Pacific (1:30 PM in India).
  - A 429 "per minute" writes `quota_minute`. Calls wait 60 s from that row.
- **Rows:**
  - Each row is finished with its status, latency, tokens and finish reason.
  - The housekeeping job turns `reserved` rows older than 10 min into `abandoned`; they still count.
  - It deletes rows older than 30 days.
- **Evals** use the limiter with priority "eval" when `DATABASE_URL` is set, so an eval run can never use up the chat's calls.

### 3.10 Jobs loop

- **Claiming:** due jobs are claimed with `FOR UPDATE SKIP LOCKED` and a `locked_until`. Each handler runs with a timeout. Errors are retried with backoff up to `max_attempts`.
- **Jobs never send messages.** A job that concerns a user adds an event to that user's inbox, in the same transaction that marks the job done.
- **`dedupe_key`** is unique only among pending and running jobs, so the same key can be scheduled again later. Phase 2 needs this for `session_close`.
- **Phase 1 handler: `housekeeping`**, daily. It:
  - marks abandoned limiter rows;
  - deletes old `llm_calls` rows;
  - deletes `unknown` users silent for 30 days, with their dedupe-only message rows;
  - reschedules itself.
- **Tests:** a test handler checks the job → inbox event path.

### 3.11 Config

| Setting | Default | Note |
|---|---|---|
| `WHATSAPP_DRY_RUN` | `false` | |
| `LLM_PROVIDER` | `gemini` | Adds `fake` (refused in production) |
| `LLM_LIMITS` | the table in `docs/llm_limits.md` | JSON: model → requests a minute, requests a day |
| `WORKER_CONCURRENCY` | 4 | |
| `CHAT_QUIET_SECONDS` / `CHAT_MAX_WAIT_SECONDS` | 2.5 / 8 | How messages in a burst are merged |
| `LOCK_TTL_SECONDS` | 60 | Renewed every 15 s |
| `CONTEXT_MESSAGES` | 20 | Phase 2 replaces this with a token budget |
| `LATE_REPLY_MINUTES` | 15 | |
| `SEND_DOUBT_GRACE_SECONDS` | 120 | |
| `META_GRAPH_BASE_URL` | Meta's address | Becomes a setting so tests can point at a fake Meta server |
| (constant `AI_REQUEST_TIMEOUT`, existing) | 60 s | Not a setting; now also applied to Gemini calls |

The model for chat is `AGENT_MODEL`. `GEMINI_DEFAULT_MODEL` is no longer used on the chat path.

### 3.12 Developer tools

- **`scripts/add_user.py`**:
  - `--phone 919800000000 [--name] [--language gu|hi|en]` invites;
  - `--block` / `--unblock`;
  - `--list` shows users with their status and last message time.

  It creates the users row and the conversations row together.
- **`scripts/simulate_webhook.py`**:
  - `--text "kem cho" [--from 919800000000] [--type image] [--burst 3] [--reply-to wamid] [--status delivered --id wamid]`;
  - it signs with the app secret from `.env` and posts to `http://127.0.0.1:8000`.
- **Local run with no quota and no Meta:** `LLM_PROVIDER=fake`, `WHATSAPP_DRY_RUN=true`, `scripts\dev.ps1`, then `simulate_webhook.py`.
- **Crash points:** `python -m app.worker_main --crash-at after_llm|after_draft|after_sending|after_accept`. The process exits hard (`os._exit`) at that point. Only allowed with `ENVIRONMENT=development`. Used by the tests and by gate item G2.

## 4. Database

`app/db/migrations/002_chat.sql`:

```sql
CREATE TABLE users (
    id           bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    phone        text UNIQUE,                 -- digits with country code
    wa_user_id   text UNIQUE,                 -- Meta business-scoped user ID (BSUID)
    status       text NOT NULL DEFAULT 'unknown'
                 CHECK (status IN ('unknown', 'invited', 'active', 'blocked')),
    display_name text,
    language     text CHECK (language IN ('gu', 'hi', 'en')),
    timezone     text NOT NULL DEFAULT 'Asia/Kolkata',
    created_at   timestamptz NOT NULL DEFAULT now(),
    activated_at timestamptz,
    CHECK (phone IS NOT NULL OR wa_user_id IS NOT NULL)
);

CREATE TABLE conversations (                  -- one row per user, created with the user
    user_id              bigint PRIMARY KEY REFERENCES users (id) ON DELETE CASCADE,
    lock_owner           text,
    lock_token           bigint NOT NULL DEFAULT 0,   -- fencing token
    lock_expires_at      timestamptz,
    last_user_message_at timestamptz,                 -- Meta time of the latest inbound message
    last_notice_at       timestamptz,
    updated_at           timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE messages (                       -- the chat history
    id             bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    user_id        bigint NOT NULL REFERENCES users (id) ON DELETE CASCADE,
    role           text NOT NULL CHECK (role IN ('user', 'assistant')),
    wa_message_id  text UNIQUE,               -- inbound only; duplicates stop here
    type           text NOT NULL,
    text           text,                      -- NULL for users who are not active
    reply_to_wa_id text,
    payload        jsonb,                     -- type details; nothing for users who are not active
    sent_at        timestamptz,               -- Meta's timestamp (inbound)
    created_at     timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX messages_user_recent ON messages (user_id, id DESC);

CREATE TABLE events (                         -- the per-user inbox
    id           bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    user_id      bigint NOT NULL REFERENCES users (id) ON DELETE CASCADE,
    kind         text NOT NULL,               -- message, unknown_contact, job events later
    message_id   bigint REFERENCES messages (id) ON DELETE CASCADE,
    payload      jsonb,
    dedupe_key   text UNIQUE,
    attempts     smallint NOT NULL DEFAULT 0,
    last_error   text,
    created_at   timestamptz NOT NULL DEFAULT now(),
    processed_at timestamptz
);
CREATE INDEX events_pending ON events (user_id, id) WHERE processed_at IS NULL;

CREATE TABLE outbound_messages (
    id               bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    user_id          bigint NOT NULL REFERENCES users (id) ON DELETE CASCADE,
    message_id       bigint REFERENCES messages (id) ON DELETE CASCADE,
    kind             text NOT NULL CHECK (kind IN ('reply', 'fallback', 'notice', 'admin')),
    body             text NOT NULL,
    status           text NOT NULL DEFAULT 'draft' CHECK (status IN
                     ('draft', 'sending', 'sent', 'delivered', 'read', 'failed', 'held', 'unknown')),
    send_attempt     int NOT NULL DEFAULT 0,
    nonce            text NOT NULL DEFAULT substr(md5(gen_random_uuid()::text), 1, 8),
    next_attempt_at  timestamptz NOT NULL DEFAULT now(),
    check_after      timestamptz,
    doubtful_retries smallint NOT NULL DEFAULT 0,
    wa_message_id    text UNIQUE,
    error            jsonb,
    created_at       timestamptz NOT NULL DEFAULT now(),
    sending_at       timestamptz,
    updated_at       timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX outbound_open ON outbound_messages (user_id, id)
    WHERE status IN ('draft', 'sending', 'held');

CREATE TABLE jobs (
    id           bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    user_id      bigint REFERENCES users (id) ON DELETE CASCADE,   -- NULL for system jobs
    kind         text NOT NULL,
    payload      jsonb,
    due_at       timestamptz NOT NULL,
    status       text NOT NULL DEFAULT 'pending'
                 CHECK (status IN ('pending', 'running', 'done', 'failed')),
    attempts     smallint NOT NULL DEFAULT 0,
    max_attempts smallint NOT NULL DEFAULT 5,
    locked_by    text,
    locked_until timestamptz,
    dedupe_key   text,
    last_error   text,
    created_at   timestamptz NOT NULL DEFAULT now(),
    finished_at  timestamptz
);
CREATE UNIQUE INDEX jobs_dedupe_open ON jobs (dedupe_key) WHERE status IN ('pending', 'running');
CREATE INDEX jobs_due ON jobs (due_at) WHERE status = 'pending';

CREATE TABLE llm_calls (                      -- usage per call; also the limiter's counters
    id              bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    user_id         bigint REFERENCES users (id) ON DELETE SET NULL,  -- counters stay when a user is deleted
    purpose         text NOT NULL CHECK (purpose IN ('chat', 'task', 'browser', 'eval', 'smoke')),
    model           text NOT NULL,
    status          text NOT NULL DEFAULT 'reserved'
                    CHECK (status IN ('reserved', 'ok', 'failed', 'abandoned')),
    started_at      timestamptz NOT NULL DEFAULT clock_timestamp(),
    finished_at     timestamptz,
    latency_ms      int,
    input_tokens    int,
    output_tokens   int,
    thinking_tokens int,
    cached_tokens   int,
    finish_reason   text,
    error_code      text                       -- quota_day, quota_minute, timeout, empty, blocked, cut_off ...
);
CREATE INDEX llm_calls_window ON llm_calls (model, started_at);

CREATE TABLE service_heartbeats (             -- holds no user data
    name       text PRIMARY KEY,               -- 'api'
    started_at timestamptz NOT NULL,
    seen_at    timestamptz NOT NULL
);
```

- **Table convention:** `llm_calls` (usage counters, no content) and `service_heartbeats` are added to the allow-list, each with its reason. All other tables cascade to `users`.
- **Claim query** (the heart of the worker). Parameters: `$1` owner, `$2` lease in seconds, `$3` quiet time, `$4` maximum wait:

```sql
WITH due AS (
  SELECT e.user_id, min(e.id) AS first_id
  FROM events e WHERE e.processed_at IS NULL
  GROUP BY e.user_id
  HAVING bool_or(e.kind <> 'message')
      OR max(e.created_at) <= now() - make_interval(secs => $3)
      OR min(e.created_at) <= now() - make_interval(secs => $4)
  UNION ALL
  SELECT o.user_id, 0 FROM outbound_messages o
  WHERE (o.status = 'draft' AND o.next_attempt_at <= now())
     OR (o.status = 'sending' AND o.check_after <= now())
), pick AS (
  SELECT c.user_id FROM conversations c
  JOIN (SELECT user_id, min(first_id) AS first_id FROM due GROUP BY user_id) d USING (user_id)
  WHERE c.lock_expires_at IS NULL OR c.lock_expires_at <= now()
  ORDER BY d.first_id LIMIT 1
  FOR UPDATE OF c SKIP LOCKED
)
UPDATE conversations c
SET lock_token = c.lock_token + 1, lock_owner = $1,
    lock_expires_at = now() + make_interval(secs => $2), updated_at = now()
FROM pick WHERE c.user_id = pick.user_id
RETURNING c.user_id, c.lock_token;
```

- **Fence** (first statement of every fenced transaction):

```sql
UPDATE conversations
SET lock_expires_at = GREATEST(lock_expires_at, now() + make_interval(secs => $3))
WHERE user_id = $1 AND lock_token = $2
RETURNING last_user_message_at, last_notice_at;
```

## 5. Build order

Each step ends with `check.ps1` green and is one commit, made when you ask.

| # | Step | Day | Gate item |
|---|---|---|---|
| 1 | Save this plan + PDF. Model from `AGENT_MODEL`. **Run the eval baseline** in the background (rule checks, about 130 calls) | Wed 9 | G6 |
| 2 | Migration 002, repos, table convention, users+conversations together | Wed 9 | G5 |
| 3 | Webhook schema for all types, per-item parser, fixtures (BSUID, media, buttons, quoted, failed status) | Thu 10 | G5 |
| 4 | Ingest transactions, access on save, status updates, API pool settings, API heartbeat, `get_pool` | Thu 10 | G3, G4 |
| 5 | `add_user.py`, `simulate_webhook.py`, shared signing helper | Thu 10 | G4 |
| 6 | Gemini client: finish reason, block reason, usage, timeout. `reply.py`, `cleanup.py`, `ChatSession` on top. Fake model | Fri 11 | G1, G6 |
| 7 | `llm_calls` and the shared limiter, `model_call.py`; evals on the limiter | Fri 11 | G4 |
| 8 | WhatsApp client: three send outcomes, `mark_read` with typing, dry run, `META_GRAPH_BASE_URL` | Mon 14 | G2 |
| 9 | Outbound protocol: fenced draft → sending, unfenced recording, held and release, doubtful check | Mon 14 | G2 |
| 10 | Worker: claim, heartbeat, fence, release, one process per PC, LISTEN plus watchdog plus wake detection, concurrency | Tue 15 | G2, G3 |
| 11 | Turn: events by ID with attempts, history, hints (delay, quoted), model call, fallbacks, notice, commit | Wed 16 | G1, G4 |
| 12 | Jobs loop with `housekeeping`; admin send route through the protocol | Wed 16 | G5 |
| 13 | `--crash-at`, fake Meta server, crash and recovery tests across processes, end-to-end test | Thu 17 | G2 |
| 14 | Runbook, Meta notes (real BSUID fields from a saved webhook), README, architecture. First real chat on your phone | Thu 17 | G1 |
| 15 | Gate run: live checks, eval rerun | Fri 18 | all |
| 16 | Fixes, `docs/phase_reports/phase_1.md` | Mon 21 | all |

## 6. Tests

**Unit and route tests (no database)**

| ID | Test | Gate |
|---|---|---|
| U1 | Parser: every type in section 3.3; missing `from` with `user_id`; one bad item plus one good item; unknown type → `unsupported` | G5 |
| U2 | Status parser: our reference split into ID, attempt and nonce; typed errors (131047, 131056) | G5 |
| U3 | Clean-up: headings, bold, bullets, tables, code fences, leaked reasoning, 4096 cut at a sentence end, empty result is a failure | G1 |
| U4 | `generate_reply` with the fake model: empty, blocked and cut-off replies raise the right `ReplyFailure`; a normal reply is cleaned | G1 |
| U5 | Gemini result mapping: finish reason, block reason, usage keys (recorded SDK responses) | G1 |
| U6 | WhatsApp client with a mock transport: 2xx without an ID still counts as accepted; connect error → `NotSent`; read timeout → `Doubtful`; 429 / 131056 → `NotSent`; 131047 → `Rejected` | G2 |
| U7 | Fallback language choice; reset time shown in India time | G4 |
| U8 | Context: undelivered replies skipped, same-side messages merged, ends with a user turn; delay note and quoted note | G1 |
| U9 | Webhook route: 503 when the database is unavailable; message text never in the log | G3 |
| U10 | Dry run: unique fake IDs, nothing sent | G5 |

**Database tests** (real Postgres, throwaway schema, fake model, fake WhatsApp)

| ID | Test | Gate |
|---|---|---|
| D1 | Duplicate webhook: one message row, one event | G5 |
| D2 | Burst of 3 messages → one model call, one reply (event times moved back instead of sleeping) | G1 |
| D3 | Constant typing (a message every 2 s) is cut off at 8 s | G1 |
| D4 | A message arriving during the model call starts a second turn and is not lost; an event committed after the load stays unhandled | G2 |
| D5 | Several users in parallel; the same user strictly in order; two worker instances never claim the same user | G2 |
| D6 | Lost lock before the draft: no draft, no send, events stay unhandled. After the draft: the old worker cannot move it to sending, and the new owner sends once. During the send: the outcome is still recorded | G2 |
| D7 | Crash after Meta accepted, with a status update: no retry. Without one, API up the whole time: exactly one retry. Without one, API restarted: no retry before the longer wait. Second doubt → `unknown` | G2 |
| D8 | A status update arrives before the worker records "sent" → the final status is `delivered`; a late status for attempt 1 does not change attempt 2 | G2 |
| D9 | 24-hour window: an old last message → held; a new message → the held reply goes out first, then the new one; 131047 in the send reply and in a status update | G3 |
| D10 | Unknown number sends 3 messages in a day: 1 notice, 0 model calls, no `llm_calls` rows, no text stored | G4 |
| D11 | Invited user's first message activates and is answered; blocked user gets nothing; blocked after save gets no reply | G4 |
| D12 | Poison event: fallback after 3 attempts, model calls bounded; connect error backs off (no claim every second) | G2 |
| D13 | Limiter: 20 concurrent `acquire` calls never exceed the cap; a reserved row from a dead process counts; Pacific midnight boundary including the daylight-saving days; eval capped at 70% | G4 |
| D14 | Jobs: due job runs once with two loops racing; retry with backoff; the dedupe key can be reused after done; job → inbox event in one transaction | G5 |
| D15 | Identifier owned by another user: saved without a 503 loop; ingest while the conversation row is locked → 503 within the lock timeout | G3 |
| D16 | Listener connection killed (`pg_terminate_backend`) → reconnects and polls at once; pool connections killed during a turn → no double reply | G3 |
| D17 | Every `users` row has a `conversations` row; table convention passes with the new tables | G5 |

**Crash tests across processes** (the worker runs as a separate process; the fake Meta server runs on a local port)
- C1: `--crash-at after_llm`, `after_draft`, `after_sending`, `after_accept`, each followed by a normal restart. In every case the fake Meta server receives exactly one accepted send for the reply.
- C2: Messages saved while no worker runs are all answered after the worker starts (the "PC was off" case).

**End to end:** signed webhook → API → worker with the fake model and the fake Meta server → reply rows and the status update saved.

**Evals:** the 44 language scenarios, rule checks only (decision D1), at step 1 (baseline) and step 15 (gate).

## 7. Test data

- **Webhook fixtures:**
  - text;
  - button reply;
  - list reply;
  - template quick-reply button;
  - image with a caption;
  - audio;
  - sticker;
  - reaction;
  - a quoted reply;
  - a BSUID-only message (no `from`);
  - an unknown type;
  - a statuses list with `sent`, `delivered`, `read`, and `failed` with 131047.

  Numbers are replaced by test values.
- **One real webhook body** from your phone, saved after the first live message with the text removed. It settles which BSUID fields Meta actually sends us (`docs/meta_notes.md`).
- **Recorded Gemini responses** (normal, cut off, empty) for the client mapping tests.
- No new eval scenarios.

## 8. Your actions

| When | Action |
|---|---|
| Today | Approve this plan. Check the Gujarati and Hindi texts in section 3.8 |
| Wed 9 Dec | Tell me which number(s) to invite (yours at least), or run `add_user.py` yourself after step 5 |
| Thu 17 Dec | First real chat on your phone, after step 14 |
| Fri 18 Dec (gate) | About 1 hour of phone tests: chats in three languages; I crash the worker while you message; API and worker stopped for 15 minutes while you message; your number set to unknown for one test, then invited again (or a second phone) |
| Throughout | Keep an eye on AI Studio usage: the two eval runs use about 130 calls each, and development and the gate use the rest of the 500 a day |

## 9. Decisions, risks and open questions

**Decided**
- **D1 (8 Dec):** the language evals at the baseline and at the gate use the rule checks only, without the LLM judge. Phase 1 does not change the prompt. The main plan (section 6) says "with the LLM judge at every gate", so this is a minor change, recorded in the phase report.
- **D2 (8 Dec, after steps 1 to 7): only invited numbers are served.** A message from a number that was never invited, or that is blocked, is ignored completely: nothing is stored, nothing is logged about it, no "read" mark, no typing indicator and no reply, not even the "private test" notice. People chat by hand on the same WhatsApp number, and the bot must not touch those chats. This replaces the parts of sections 3.3, 3.4, 3.6 and 3.8 that describe unknown numbers and the notice:
  - No `users` row is created from a webhook. Only `add_user.py` creates users, so the `unknown` status, the `unknown_contact` event, the `private_test` text and the `notice` kind are not used. The migration already ran, so its columns stay.
  - Housekeeping has no unknown users to delete.
  - Tests D10 and D11 check that an uninvited or blocked number leaves no rows at all.
  - **Gate G4 becomes:** messages from an uninvited number get no reply, no "read" mark and no model call, and nothing about them is stored.
- **Recommended in this plan; your approval of the plan confirms them:**
  - The model comes from `AGENT_MODEL` only.
  - Unknown numbers get a `users` row with status `unknown`. *(Replaced by D2.)*
  - `llm_calls` keeps its counters when a user is deleted (`SET NULL`, allow-listed).
  - Doubtful sends are followed up by the claim query instead of a job.
  - The admin send route goes through the worker.
  - The fake model and the crash points are for development only.

**Risks**

| Risk | What we do |
|---|---|
| Meta takes long to redeliver after the PC was off | Gate item G3 allows 1 hour after the restart and records the actual delay. Meta keeps retrying for up to 7 days |
| A message sent twice after a crash | Only when Meta accepted, the response was lost, and the status update never came while the API was up. Then at most one duplicate, logged as such |
| A user known only by their Meta user ID (no phone) | We cannot send to them yet. Their message is saved and logged; Meta's send-by-user-ID is checked in Phase 4 |
| Free-tier quota: 500 calls a day for everything | Limiter with priorities; evals capped at 70%; the fake model for development; the "limit reached" message to users |
| Database clock lags after the PC wakes (Docker runs in a VM) | Locks compare database time with database time; Meta's 131047 has the final word on the window; the gap between Meta's and our clocks is logged |
| The typing indicator is not available on our Graph API version (v22.0) | Best effort only; checked on day 4, and the version is raised if needed |
| The phase is the largest so far | The order of steps builds the risky core (protocol, worker) by day 6, leaving 3 days for recovery tests and the gate. Up to 2 buffer days can be used with your agreement |

**Open**
- Wording of the four fixed texts (section 3.8).
- The number(s) to invite.

**Changes against the main plan (for the report):**
- **Minor:**
  - judge skipped (D1);
  - the fourth user status `unknown`;
  - the `service_heartbeats` table;
  - the `llm_calls` delete rule;
  - doubtful sends checked by the claim instead of a job;
  - the admin route goes through the worker;
  - the fake model and the crash points;
  - the phase moved 3 working days earlier.
- **Small:** none.

## 10. Day-by-day schedule

| Day | Work |
|---|---|
| Wed 9 Dec | Steps 1 and 2 (plan saved, model setting, eval baseline, migration and repos) |
| Thu 10 Dec | Steps 3 to 5 (webhook types, saving, access, scripts) |
| Fri 11 Dec | Steps 6 and 7 (reply function, clean-up, limiter) |
| Mon 14 Dec | Steps 8 and 9 (WhatsApp client, outbound protocol) |
| Tue 15 Dec | Step 10 (worker core) |
| Wed 16 Dec | Steps 11 and 12 (turn, jobs loop) |
| Thu 17 Dec | Steps 13 and 14 (crash tests, docs, first real chat) |
| Fri 18 Dec | Step 15 (gate run with you) |
| Mon 21 Dec | Step 16 (fixes, report) |

## 11. Done when (the gate)

- [ ] **G1** A real conversation on your phone in Gujarati, Hindi and English. Script, Gujlish and Hinglish each get one reply in the right language.
- [ ] **G2** Killing the worker mid-reply and restarting gives exactly one reply.
  - *Check:* the worker is crashed at each of `after_llm`, `after_draft`, `after_sending` and `after_accept` while you send a message, and once by closing its window during the model call. Each time the phone shows exactly one reply, and the database shows one outbound row with one accepted attempt.
- [ ] **G3** Messages sent while the PC was off or asleep are answered when it comes back.
  - *Check:* stop the API and worker for 15 minutes, send two messages, start them again. Both get replies within 1 hour, and the actual delay is recorded. Repeat once with the PC asleep.
- [ ] **G4** An uninvited number gets no model call.
  - *Check:* messages from an unknown number get one "private test" notice per day. `llm_calls` has no row for that user, and no text is stored.
- [ ] **G5** `scripts/check.ps1` is green with all unit, database, crash and end-to-end tests above.
- [ ] **G6** The language evals show no drop: the rule-check pass rate is at least the baseline's minus 1 percentage point, with 0 errors.
- [ ] `docs/phase_reports/phase_1.md` is written.

## Verification summary

- **Automatic:** `scripts\check.ps1`, which covers G5 and includes the crash tests that run the worker as a separate process.
- **Locally, with no quota used:** `LLM_PROVIDER=fake`, `WHATSAPP_DRY_RUN=true`, `scripts\dev.ps1`, then `uv run python -m scripts.simulate_webhook --text "kem cho" --burst 3`. The dry-run reply appears in the worker window.
- **Live:** G1 to G4 on your phone through `chat.vunarc.com`, and G6 with `uv run python -m scripts.run_evals --providers gemini`.
