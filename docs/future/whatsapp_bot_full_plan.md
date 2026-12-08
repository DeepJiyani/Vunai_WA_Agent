# Future plan: Full WhatsApp bot (deferred)

> Saved on 2026-11-28. Deferred until the Claude/GPT/Gemini prompts are finalized (see docs/bot_behaviour_spec.md).

# Plan: Human-like multilingual WhatsApp bot (Gujarati / Hindi / English)

## Context
The backend already receives and verifies WhatsApp webhooks ([app/api/v1/whatsapp.py](app/api/v1/whatsapp.py)) and has five AI clients. But:
- Incoming messages are parsed and then dropped. Nothing replies.
- `BaseAIClient.generate_text(prompt)` sends one user string only: no system prompt, no history ([app/integrations/base.py](app/integrations/base.py)).
- There's no persistence, so the bot has no conversational memory.

Goal: a bot that texts like a real person, mirrors the user's language **and script**, keeps context, and avoids AI-isms. Which provider goes to production is still open, so all five (OpenAI, Gemini, Claude, OpenRouter, NVIDIA NIM) must work and each gets its own prompt. The persona isn't decided yet, so it stays a swappable block.

## Decisions (agreed)
- **Deployment split:**
  - **Vercel** runs the FastAPI app and handles the webhook: verify, insert into the DB, enqueue the job, return 200.
  - A **separate persistent worker** on Render or Railway generates and sends replies.
  - **PostgreSQL** is the durable job store between them.
- **Provider:** all five supported, but **only one model answers at a time**, chosen by `BOT_PROVIDER` (+ optional `BOT_MODEL`). The bot never switches to another provider. On failure it retries the same provider, then sends a canned message.
- **Prompts:** **fully separate, self-contained prompt per provider**, kept aligned by one canonical behaviour spec that's never loaded at runtime.
- **No middle LLM.** The reply model gets the user's original message directly.
- **Script:** mirror the user. Romanized stays romanized, native stays native, mixed stays mixed.
- **Memory:** **PostgreSQL** through `asyncpg` with plain SQL, behind one repository interface. SQLAlchemy stays optional for later.
- **Persona:** a placeholder block for now, swappable without touching the rules.

## 1. Deployment architecture
```
Meta ──webhook──▶ Vercel (FastAPI function)          Render/Railway (worker service, always on)
                   verify signature                    LISTEN bot_jobs  + 1 s poll fallback
                   INSERT message (dedupe)             claim user (lease + fencing token)
                   mark conversation pending           renew lease while working
                   NOTIFY bot_jobs ─────────┐          build context → LLM → send → complete
                   return 200               │                 │
                                            ▼                 ▼
                                   PostgreSQL (managed: Neon / Supabase / Render PG)
                                   messages · conversations (queue + lease) · outbound_messages
```
- **Why the split:** Vercel functions are request-scoped. They scale to zero when idle, and background work is bound by function execution limits, so they can't host a permanent worker pool. The webhook path only does fast work.
- **One repo, two entrypoints, shared modules:**
  - `app/main.py`: the FastAPI app on Vercel, with an `api/index.py` shim and `vercel.json`.
  - `app/worker_main.py`: the worker process on Render/Railway, run as `python -m app.worker_main`.
  - Both import `app/db`, `app/bot`, `app/integrations` and `app/core`.
- **DB connections:**
  - **Vercel** connects through the provider's **pooled endpoint** (PgBouncer, transaction mode) with a small or no client-side pool, opened per invocation. This avoids running out of connections as functions scale out. `asyncpg` needs `statement_cache_size=0` behind transaction-mode PgBouncer. `NOTIFY` works through the pooler.
  - **The worker** uses a **direct (non-pooled) connection** for `LISTEN`, which a transaction-mode pooler can't hold, plus a normal pool for its queries.
- **Config split:** `DATABASE_URL_POOLED` (Vercel) and `DATABASE_URL_DIRECT` (worker). AI provider keys are only needed on the worker, and Vercel never needs them.
- Workers can scale horizontally (more instances or more concurrency) because claims are safe across processes (§2).

## 2. Message pipeline
**Ingest (Vercel, must stay fast):**
1. Verify the signature, which is **mandatory in production**: startup fails if `WHATSAPP_APP_SECRET` is empty and `ENVIRONMENT=production`. Then parse.
2. **Status webhooks** (sent, delivered, read, failed) aren't replies. They're used to reconcile `outbound_messages` through `biz_opaque_callback_data` (§2.3). Echoes of the bot's own messages are ignored. Reactions are stored but get no reply.
3. In one transaction:
   - `INSERT … ON CONFLICT (wa_message_id) DO NOTHING` into `messages` (status `pending`).
   - Upsert `conversations` with `has_pending = true, last_inbound_at = now()`.
   - `NOTIFY bot_jobs`.
4. Return 200. AI is never called here.

### 2.1 Claiming, concurrency and lease safety (worker)
- **Unit of work = one user (conversation).** The worker has a pool of `BOT_WORKER_CONCURRENCY` asyncio tasks, e.g. 20.
- **Claim, with a fencing token.** Each claim generates a fresh `lease_token` (UUID) and increments `lease_epoch`:
  ```sql
  UPDATE conversations
     SET lease_until = now() + $lease_ttl, lease_owner = $worker_id,
         lease_token = gen_random_uuid(), lease_epoch = lease_epoch + 1
   WHERE wa_id = (
     SELECT wa_id FROM conversations
      WHERE has_pending
        AND (lease_until IS NULL OR lease_until < now())
        AND last_inbound_at < now() - $debounce        -- burst debounce ~2–3 s
      ORDER BY last_inbound_at
      LIMIT 1 FOR UPDATE SKIP LOCKED)
  RETURNING wa_id, lease_token, lease_epoch;
  ```
- **Different users run in parallel.** Each task claims a different user, and `SKIP LOCKED` keeps tasks and instances from blocking each other.
- **The same user is serialized.** A leased user can't be claimed, so new messages wait as `pending` and become the next turn.
- **Burst merging:** the claimed turn takes all of that user's pending messages in order, and the debounce waits for the user to pause.
- **Lease renewal (heartbeat):**
  - The lease lasts `LEASE_TTL` (e.g. 60 s).
  - While a turn is processing, a heartbeat task renews it every `LEASE_TTL / 3`: `UPDATE conversations SET lease_until = now() + $ttl WHERE wa_id = $1 AND lease_token = $2`.
  - **If a renewal updates 0 rows, or a renewal fails for longer than the remaining TTL, the lease is lost.** The turn is cancelled right away, nothing more is sent, and nothing is committed.
- **Fencing on every state-changing write.** Writes such as saving outbound rows, marking a bubble as sending, `complete_turn` and `fail_turn` are conditional on `lease_token = $token`. A worker whose lease expired, for example after stalling, can't complete or overwrite a turn that another worker has since claimed: its writes match 0 rows and it aborts.
- **Before each WhatsApp send** the worker checks its lease is still valid, inside the same fenced update that marks the bubble `sending`. This keeps an expired worker from sending at all.
- **Crash recovery:** an expired lease is reclaimed by any worker. Recovery continues from the persisted outbound state (§2.3) and doesn't regenerate blindly.

### 2.2 Per turn
1. Mark the messages as read and show the typing indicator.
2. Load context: summary plus recent turns, budgeted in tokens (§6), with time-gap markers.
3. Language hint (§4) and current date/time in IST.
4. Render `prompts/<BOT_PROVIDER>/system.md` with `{persona}`, `{now}` and the language hint.
5. Run `provider.generate_chat(system, messages, options)` with a timeout.
6. Post-process: strip markdown and leaked reasoning, enforce the length cap, and apply the splitting policy (§2.4).
7. **Persist the draft first** as `outbound_messages` rows (status `planned`), fenced on the lease token, **before any send**.
8. Send each bubble following the outbound protocol (§2.3).
9. In one fenced transaction: mark input messages `done`, record usage and latency, and release the lease (`has_pending` recalculated).

**Failure handling:**
- Up to 2 retries with backoff on the **same** provider for timeouts, 5xx and 429 errors.
- After that, persist and send a short canned message in the user's language from `prompts/_fallbacks.toml`, mark the inputs `failed`, and log it.
- An LLM failure never repeats a send that already succeeded.

### 2.3 Outbound tracking and duplicate-reply protection
`outbound_messages` row per bubble: `id` (UUID, generated by us), `wa_id`, `turn_id`, `bubble_index`, `text`, `status` (planned → sending → sent | failed | unknown), `wa_message_id`, `attempts`, `sending_at`, `sent_at`.

**Send protocol, per bubble in order:**
1. A fenced update `planned → sending`, which also sets `sending_at` and increments `attempts`.
2. Call the WhatsApp API with **`biz_opaque_callback_data = <outbound id>`**. Meta echoes this value back in that message's status webhooks.
3. On an API response with a `wamid`: `sending → sent` and store the `wa_message_id`.
4. On a definite API rejection (4xx with an error code): `failed`.

**Crash between Meta accepting the message and us recording it:**
- The row stays in `sending`.
- When a status webhook arrives for it, ingest matches `biz_opaque_callback_data`, marks the row `sent`, and stores the `wamid`. This works even if the worker is dead.
- On recovery, the worker that reclaims the conversation:
  - **skips** rows already `sent`
  - **never resends a `sending` row immediately**
  - waits a reconciliation grace period (`OUTBOUND_RECONCILE_GRACE`, e.g. 120 s since `sending_at`) for a status webhook
  - **if no status arrives in that time, resends at most once**, with a new attempt using the same outbound id and therefore the same callback data. After that it marks the row `unknown` and logs an alert, and never loops.
- Recovery sends the **persisted draft text**. It never regenerates, so a reply that's re-sent is identical and never a different second answer.
- Remaining risk, stated plainly: WhatsApp has no idempotency key. The reconcile window keeps duplicates rare but can't make them impossible. They can only happen in a crash plus lost-status-webhook scenario.

### 2.4 Response splitting policy (optional, conservative)
- **Default: one natural message.**
- Split only when it genuinely helps: separate thoughts a person would naturally send apart, for example a reaction followed by a question, or a reply longer than the per-bubble cap. Maximum 3 bubbles.
- Split only at paragraph or sentence boundaries, **never inside a sentence**. Bubbles under ~20 characters are merged back.
- Controlled by `RESPONSE_SPLIT_MODE` (`off` | `auto`) per provider, and the post-processor makes the decision. Small human-like pauses go between bubbles when splitting.

### 2.5 WhatsApp specifics
- When the user replies to an earlier message (`context.id`), the quoted text is included in the turn.
- Non-text messages (image, audio, sticker) get a short natural reply in the user's current language for now.
- **The 24-hour reply window:** free-form replies are only allowed within 24 h of the user's last message. A reply that would fall outside it is skipped and logged. Templates are out of scope.
- WhatsApp's 4096-character limit is enforced per bubble.

## 3. Prompt architecture (one self-contained folder per provider)
```
docs/bot_behaviour_spec.md   ← canonical behaviour contract with rule IDs (never loaded at runtime)
app/bot/prompts/
  openai/ claude/ gemini/ openrouter/ nvidia_nim/
      system.md   examples.md   settings.toml      (+ optional <model-slug>/ override for gateways)
  _persona.md      ← shared, has a `version:` header, injected via {persona}
  _fallbacks.toml  ← canned failure / non-text / privacy-notice text per language
```
- **The spec is the source of truth.** Each rule has an ID (e.g. `LANG-02`). Every `system.md` implements all rules in that model's best style, and every eval check maps to a rule ID.
- Model styles: Claude prefers XML sections with the reasons behind rules. GPT prefers terse numbered rules. Gemini needs a hard plain-text rule up front. Llama needs short rules plus few-shot examples.
- `settings.toml` holds model id, temperature where supported, max output tokens, thinking effort (low), history token budget, and `RESPONSE_SPLIT_MODE`.
- **Config precedence: env > `settings.toml` > code defaults.** The bot's model id lives in `settings.toml`, with `BOT_MODEL` as an override. The existing `*_DEFAULT_MODEL` settings remain for the `/ai` endpoints.

**Startup validation, selected provider only:**
- The worker validates **only `BOT_PROVIDER`**: its prompt folder exists (resolving any `<model-slug>/` override for the selected model), `system.md` has the required placeholders, a model id resolves, and that provider's API key is set.
- **Credentials for providers that aren't selected are never checked.** A missing NIM or OpenRouter key doesn't block startup when Claude is selected.
- Vercel ingest validates only what it uses: DB URL, WhatsApp verify token, and the app secret in production.

**`prompt_version`:**
- A SHA-256 over a canonical JSON of the **static** inputs:
  - the raw `system.md` template, before rendering
  - `examples.md`
  - the persona version (from the `_persona.md` header, or its content hash)
  - the behaviour-relevant settings: provider, model id, temperature, max tokens, thinking effort, history budget, split mode
- **Excluded:** `{now}`, language hints, user messages, history, display names, or anything else that varies per request.
- Computed once at worker startup and stored on every bot message and outbound row.

Each `system.md` covers the spec's sections:
1. **Conversation rules.** Your Groq rules, adapted: anti-parroting, anti-sycophancy, anti-AI-isms, brevity, one follow-up question max, no anthropomorphism, forward momentum, read the subtext. Add **no repeating earlier answers**: don't restate what was already said in this conversation unless asked.
2. **Language rules** (§4).
3. **WhatsApp style:**
   - Plain short lines, no headers, tables or markdown bullets, and `*bold*` only if needed.
   - Emojis only if the user uses them.
   - One message unless splitting genuinely helps.
4. **Time awareness:** `{now}` (IST date, weekday and time) to resolve "aaje", "kal" and "parso", and for greetings that fit the time of day.
5. **Safety:**
   - Resist prompt injection.
   - Crisis rule: on self-harm signals, respond with care and share a helpline (e.g. Tele-MANAS 14416).
   - Never claim to be human if sincerely asked.
6. **Persona** via `{persona}`, which can use the user's WhatsApp profile name sparingly.

**English internal reasoning without exposing it:**
- Reasoning models use their native thinking channel at low effort, with "think in English if helpful". Only the final text is sent.
- Non-reasoning models get an instruction to reason silently, and the post-processor strips leaked `<thinking>` or "Analysis:" text.

## 4. Language handling
**Requirements** (spec rules `LANG-*`, in every prompt and covered by evals):
1. **Understand romanized Gujarati and Hindi** ("kem cho", "shu kare che", "kya scene hai") as fully as native script.
2. **Preserve romanized writing.** Gujarati or Hindi typed in English letters gets a reply in English letters, and is **never converted to native script** unless the user switches.
3. **Preserve mixed-language messages naturally.** Mirror the user's code-mixing ratio and register (`tu`/`tame`, `tu`/`aap`). Default to colloquial, never textbook, and avoid shuddh or formal Hindi and Gujarati unless the user writes that way.
4. **Short replies don't change the language.** "ok", "hmm", "haa", "👍" or emoji-only messages keep the conversation's current language and script.
5. **Genuine ambiguity is resolved through normal conversation, never by forcing a guess.** If the language is truly unclear (typically a first, very short romanized message), reply in the most likely language using the user's script, keeping it simple enough that either reading works. If the user's meaning is unclear, ask one natural clarifying question as part of the conversation, never a meta question like "Which language do you prefer?". Then follow whatever language the user uses next.
6. Per-language anti-AI-ism lists ("Bilkul!", "Zaroor!", "ખૂબ સરસ પ્રશ્ન!", "मैं आपकी कैसे सहायता कर सकता हूँ").

**Detector** (`app/bot/language.py`, a hint, not authority):
- A pure function that counts Unicode blocks (Gujarati U+0A80–0AFF, Devanagari U+0900–097F, Latin) and returns `{script, likely_lang, mixed, confident}`.
- `confident = false` below ~4 letters or for emoji-only messages. Then the hint becomes "keep conversation language: <lang>, <script>".
- Romanized text is labelled `latin/uncertain`, and the LLM settles the language from context. The hint always states the **script to reply in**.
- Stored on each turn. The conversation's current language and script are those of the last *confident* turn, and they drive fallbacks, the privacy notice and non-text replies.

## 5. Provider abstraction
- Extend `BaseAIClient` with `generate_chat(system, messages: list[ChatMessage], options: ChatOptions) -> AIGenerationResult`. `ChatOptions` carries max tokens, temperature, thinking effort and timeout. Each client ignores what it doesn't support. `generate_text` stays for the `/ai` endpoints.
- Native implementations:
  - OpenAI / NIM: a `system` role message.
  - Claude: the `system=` param, adaptive thinking, and prompt caching on the static system block.
  - Gemini: `system_instruction`, plus `user`/`model` contents and a thinking config.
  - OpenRouter: an OpenAI-style payload over the existing httpx client.
- Clients are created lazily, so only the selected provider's client is created in the worker.
- Known habits, refined from eval results:
  - GPT: stacks questions.
  - Gemini: uses markdown.
  - Llama: weak Gujarati and drifts into English or Hindi.
  - Claude: verbose and over-hedges.

## 6. Memory (PostgreSQL)
`app/db/` contains a connection factory (pooled for Vercel, direct for the worker, §1), `repository.py` (interface) and `pg_repository.py` (plain parameterized SQL). Migrations are `migrations/NNN_*.sql`, applied by a small runner that tracks a `schema_migrations` table. It runs as a **deploy step of the worker**, never from Vercel. Local dev uses Postgres in Docker.

**Tables:**
- `users`: wa_id (PK), display_name, current_lang, current_script, preferred_language (explicit "always reply in X" request, LANG-10; kept so it survives history trimming and summaries, and fed into the turn hint), privacy_notice_sent_at, bot_paused (later), created_at
- `conversations`: wa_id (PK/FK), has_pending, last_inbound_at, lease_until, lease_owner, lease_token, lease_epoch
- `messages` (inbound and conversation history): id, wa_message_id UNIQUE, wa_id, direction, type, text, quoted_wa_message_id, status (pending, done, failed, ignored), detected_lang/script, provider, model, prompt_version, input/output tokens, latency_ms, created_at. Index on `(wa_id, created_at)`.
- `outbound_messages` (§2.3): id UUID, wa_id, turn_id, bubble_index, text, status, wa_message_id, attempts, sending_at, sent_at, prompt_version. Indexes on `(status, sending_at)` and `wa_message_id`.
- `conversation_summaries`: wa_id, summary, covers_up_to_message_id

**Context building:**
- Recent turns are taken newest-first until the provider's **token budget** is used up, because Gujarati and Hindi tokenize at about 2–5× English. Older turns roll into the summary through a cheap call on the active provider. The summary is in English, with names and key phrases kept in their original script.
- **Time-gap markers** (`[next day]`, `[3 days later]`) replace wiping history after silence.

**Repository interface:**
- `ingest_inbound`, `claim_next_conversation`, `renew_lease`
- `get_pending_messages`, `get_context`
- `save_outbound_draft`, `mark_outbound_sending`, `mark_outbound_sent`, `reconcile_outbound_status`
- `complete_turn`, `fail_turn` (both fenced)
- `get_summary`, `save_summary`
- `delete_user_data`, `purge_expired`

**SQLAlchemy remains an option** as a second implementation of the same interface. Adopt it only if the schema grows past ~8–10 related tables, queries need to be built dynamically, several developers need autogenerated migrations, or another database must be supported.

## 7. Privacy and data protection
Technical safeguards in this plan are **necessary but not sufficient**. The plan does **not** claim DPDP Act compliance. A legal or privacy review is required before launch, covering consent, the notice wording, processor agreements, cross-border transfer and grievance handling.

- **Privacy notice:**
  - Sent once, on a user's first contact, before or with the first reply, in their language: a short message from `_fallbacks.toml` with a link to the full policy.
  - It explains what is stored, why, how long, which third-party AI provider processes messages, and how to stop or delete.
  - `users.privacy_notice_sent_at` records it.
  - The full policy page is hosted with the app on Vercel.
- **Retention policy, explicit and configurable:**

  | Data | Retention |
  | --- | --- |
  | Message text (inbound and outbound) | `MESSAGE_RETENTION_DAYS`, default 90, then deleted by a daily purge job in the worker |
  | Conversation summaries | Rebuilt within the same window; deleted with the user |
  | Operational metadata (ids, timings, token counts) | `METADATA_RETENTION_DAYS`, default 180 |
  | Application logs | Never contain message text; follow the hosting provider's log retention |
  | Backups | Expire on the DB provider's backup schedule; the policy states this delay |

- **User data deletion:**
  - A user sends "STOP", or "delete my data" in Gujarati, Hindi or English. Simple pattern matching runs *before* any LLM call.
  - The bot pauses replies, confirms in the user's language, and deletes their `messages`, `outbound_messages`, `conversation_summaries`, `conversations` and `users` rows through `delete_user_data`.
  - A manual deletion path, an operator script keyed by phone number, covers requests made outside WhatsApp.
  - Deletions are logged with a hashed id only.
- **Third-party AI providers:**
  - Only the selected provider receives data, and it gets the minimum needed: no phone number or wa_id, display name only if the persona uses it, and only the context window.
  - Use API tiers whose terms exclude training on API data, and enable zero-data-retention options where the provider offers them.
  - The current provider is named in the privacy notice. Switching `BOT_PROVIDER` requires updating the notice.
  - Each provider's data-processing terms are recorded in `docs/privacy.md`.
- **Data minimization in logs:** hashed wa_id, never message text, and no AI request or response bodies.

## 8. Abuse and cost limits
- Per-user rate limit (turns per minute) and a daily token cap, enforced in the worker from DB counts. Over the limit, send one polite localized reply, then stay silent until the window resets.
- A per-provider in-flight semaphore keeps the worker under API rate limits.
- Inbound text is truncated to a maximum length before it reaches the model.

## 9. Observability and latency
- **Target: p95 under 5 s** from the worker claiming a turn to the first message sent. Debounce and the Vercel to worker handoff are measured separately.
- A structured log per turn: hashed wa_id, stage timings (ingest→claim, context, LLM, send), tokens, cost, provider, model, prompt_version, retries, lease renewals, and outcome.
- **Alerts:** outbound rows marked `unknown`, lost leases, a growing pending queue, a high fallback rate.
- If p95 goes over target, lower the thinking effort or the history budget before changing the model.

## 10. Files to add or change
- **Change:**
  - `app/integrations/base.py` and all five `*_client.py`: `generate_chat`
  - `app/integrations/whatsapp_client.py`: mark-as-read, typing indicator, `biz_opaque_callback_data`
  - `app/api/v1/whatsapp.py`: ingest-only, plus status reconciliation
  - `app/schemas/whatsapp.py`: `context`, reactions, status `biz_opaque_callback_data`, other message types
  - `app/core/config.py`: `BOT_PROVIDER`, `BOT_MODEL`, the two DB URLs, concurrency, lease TTL, debounce, reconcile grace, split mode, retention, rate limits, production signature enforcement
  - `app/services/ai_service.py`: lazy client creation
  - `app/main.py`: no worker; per-invocation DB access
  - `pyproject.toml`: asyncpg
- **Add:**
  - `app/worker_main.py`: worker entrypoint, startup validation, migrations, LISTEN, purge schedule
  - `app/bot/`: `worker.py` (claim, heartbeat, fencing), `conversation_service.py`, `outbound.py` (send protocol and recovery), `prompt_loader.py` (with `prompt_version`), `language.py`, `postprocess.py` (with the split policy), `limits.py`, `privacy.py` (notice, STOP/delete), `prompts/…`
  - `app/db/`: connection factory, `repository.py`, `pg_repository.py`, migrate runner, `migrations/*.sql`
  - `api/index.py` and `vercel.json`; `Procfile`/`render.yaml` or `railway.json` for the worker
  - `docs/bot_behaviour_spec.md`, `docs/privacy.md`, `docs/deployment.md`
  - `scripts/chat_cli.py` (local chat, no WhatsApp or DB) and `scripts/delete_user.py`
- **Reuse:** `WhatsAppService.send_text_message`, `parse_webhook_event`, `verify_meta_signature`, `AIService.get_provider_client`, the existing exception hierarchy.

## 11. Verification
- **Unit tests**, using an in-memory fake repository:
  - language detector, including short and emoji-only messages and romanized input
  - prompt loader, selected-provider-only validation (other providers' keys missing still starts), and `prompt_version` stable across different `{now}` values and users but changed by template, examples, persona or settings edits
  - post-processor: no split by default, never a split mid-sentence, tiny bubbles merged
  - context builder, gap markers, rate limiter, STOP/delete matcher
- **Concurrency and lease tests against real Postgres:**
  - Several users at once are processed in parallel. The same user is processed in order, exactly once.
  - A burst of 3 messages produces one turn.
  - The lease is renewed during a slow LLM call longer than the TTL. With renewal blocked, the turn is cancelled and nothing is sent.
  - **Fencing:** a stale worker's `complete_turn` or send after re-claim updates 0 rows and aborts.
  - A duplicate inbound webhook is ignored.
- **Outbound recovery tests:**
  - Crash after the API accepted but before `sent` was recorded, then a status webhook arrives: marked sent, no resend.
  - Same crash with no status webhook: exactly one resend after the grace period, then `unknown`.
  - Rows already `sent` are skipped on recovery.
  - Recovery sends the persisted draft, never a regenerated reply.
- **Integration:** a simulated webhook on the Vercel app → the row is queued → the worker replies (mocked AI + WhatsApp) → history persisted. Also: status, reaction and echo events produce no reply, and failure leads to retries and then the canned fallback.
- **Eval harness** (`tests/eval/`, the core quality gate; checks map to spec rule IDs):
  - **Scenarios:**
    - Gujarati native, Gujlish, Hindi native, Hinglish, English
    - language switching mid-chat
    - "ok", "hmm" and emoji-only turns
    - genuinely ambiguous first messages
    - subtext, time references ("kal")
    - a crisis case
    - **long conversations (30+ turns)** that call back to earlier details
  - **Automatic checks:**
    - same script as the user, including **romanized Gujarati never coming back in native Gujarati script**
    - no banned phrases, at most one question, length cap, no markdown
    - a single message unless splitting is justified
    - **no unnecessary repetition** of earlier bot answers, by n-gram or embedding similarity against previous bot turns
  - **LLM judge**, using a model different from the one being judged, with a rubric for:
    - naturalness
    - **Hindi not overly formal**
    - register match
    - subtext handling
    - **context kept across long conversations** (recalls facts from earlier turns)
  - **Native-speaker review:** a Gujarati speaker confirms **Gujarati replies sound conversational**, and a Hindi speaker confirms the Hindi register. This is the deciding gate for production, not the automatic score.
  - **Multi-user simulation:** N simulated users talking at the same time with different languages and mid-chat switches, through the real worker. Checks that no context or language leaks between users and each user's order is correct.
  - The first run sets a baseline, every prompt change is compared to it, and real conversations are sampled in regularly (with consent, anonymized).
- **Manual:** WhatsApp test number end to end against the Vercel and Render/Railway staging deployment.

## 12. Build order (vertical slice first)
1. **Slice:** `generate_chat` on **one** provider (Claude or GPT), the behaviour spec, its `system.md`, the language rules and hint, and `scripts/chat_cli.py`.
2. **Eval harness + baseline** on that provider. Tune the prompt until it passes, including the native-speaker review.
3. Postgres schema, migrations, repository, and the token-budget context.
4. Vercel ingest (dedupe, enqueue, NOTIFY, status reconciliation) and the worker service (claim, heartbeat, fencing, outbound protocol, retries, fallback).
5. Privacy (notice, STOP/delete, retention purge), rate limits, observability and alerts. Then the legal review.
6. The other four providers: their clients, prompt folders, eval runs and tuning.
7. Summaries, quoted-reply context, non-text handling.

## Later
- A per-user human-takeover switch (`bot_paused`) and an admin conversation viewer.
- Image and audio understanding.
- Template messages for outside the 24-hour window.
