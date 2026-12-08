-- Phase 1: durable WhatsApp chat.
-- Every table that holds a user's data is deleted with the user (ON DELETE CASCADE);
-- llm_calls and service_heartbeats hold no content and are allow-listed in the
-- table-convention test.

-- People who write to the bot. A row is created for any number that writes; only
-- 'active' users get replies. phone and wa_user_id are separate identifiers: a user
-- with a WhatsApp username may arrive with only the business-scoped user ID (BSUID).
CREATE TABLE users (
    id           bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    phone        text UNIQUE,                 -- digits with country code, no '+'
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

-- One row per user, always created together with the user. Holds the per-user lock:
-- lock_token is the fencing token, raised on every claim; a worker whose token is no
-- longer current cannot write.
CREATE TABLE conversations (
    user_id              bigint PRIMARY KEY REFERENCES users (id) ON DELETE CASCADE,
    lock_owner           text,
    lock_token           bigint NOT NULL DEFAULT 0,
    lock_expires_at      timestamptz,
    last_user_message_at timestamptz,         -- Meta's time of the latest inbound message
    last_notice_at       timestamptz,         -- last "private test" notice
    updated_at           timestamptz NOT NULL DEFAULT now()
);

-- A user without a conversations row could never be claimed by the worker, so the
-- database creates it, whichever code path adds the user.
CREATE FUNCTION create_conversation_for_user() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    INSERT INTO conversations (user_id) VALUES (NEW.id);
    RETURN NEW;
END
$$;

CREATE TRIGGER users_create_conversation
    AFTER INSERT ON users
    FOR EACH ROW EXECUTE FUNCTION create_conversation_for_user();

-- The chat history: the user's messages and the bot's replies.
CREATE TABLE messages (
    id             bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    user_id        bigint NOT NULL REFERENCES users (id) ON DELETE CASCADE,
    role           text NOT NULL CHECK (role IN ('user', 'assistant')),
    wa_message_id  text UNIQUE,               -- inbound only; a duplicate webhook stops here
    type           text NOT NULL,             -- text, interactive, button, image, ..., unsupported
    text           text,                      -- NULL for users who are not active
    reply_to_wa_id text,                      -- the message this one quotes
    payload        jsonb,                     -- type details; nothing for users who are not active
    sent_at        timestamptz,               -- Meta's timestamp (inbound)
    created_at     timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX messages_user_recent ON messages (user_id, id DESC);

-- The per-user inbox. Everything that concerns a user lands here; the worker that
-- holds the user's lock handles it and marks it processed.
CREATE TABLE events (
    id           bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    user_id      bigint NOT NULL REFERENCES users (id) ON DELETE CASCADE,
    kind         text NOT NULL,               -- message, unknown_contact, ...
    message_id   bigint REFERENCES messages (id) ON DELETE CASCADE,
    payload      jsonb,
    dedupe_key   text UNIQUE,
    attempts     smallint NOT NULL DEFAULT 0, -- turns that tried this event
    last_error   text,
    created_at   timestamptz NOT NULL DEFAULT now(),
    processed_at timestamptz
);
CREATE INDEX events_pending ON events (user_id, id) WHERE processed_at IS NULL;

-- Messages we send. draft -> sending -> sent -> delivered -> read; or failed, held
-- (outside the 24-hour window) or unknown (a doubtful send we gave up on).
-- Every send attempt carries biz_opaque_callback_data = 'ob:<id>:<send_attempt>:<nonce>',
-- which Meta returns in its status webhooks.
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
    check_after      timestamptz,             -- when a 'sending' row counts as doubtful
    doubtful_retries smallint NOT NULL DEFAULT 0,
    wa_message_id    text UNIQUE,
    error            jsonb,
    created_at       timestamptz NOT NULL DEFAULT now(),
    sending_at       timestamptz,
    updated_at       timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX outbound_open ON outbound_messages (user_id, id)
    WHERE status IN ('draft', 'sending', 'held');

-- Generic scheduled work. Jobs never send messages; a job that concerns a user adds
-- an event to that user's inbox.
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
-- A key is unique only while its job is open, so it can be scheduled again later.
CREATE UNIQUE INDEX jobs_dedupe_open ON jobs (dedupe_key) WHERE status IN ('pending', 'running');
CREATE INDEX jobs_due ON jobs (due_at) WHERE status = 'pending';

-- One row per model call: usage, and the counters of the shared rate limiter.
-- Holds no message content; the counters stay when a user is deleted.
CREATE TABLE llm_calls (
    id              bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    user_id         bigint REFERENCES users (id) ON DELETE SET NULL,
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
    error_code      text                      -- quota_day, quota_minute, timeout, empty, ...
);
CREATE INDEX llm_calls_window ON llm_calls (model, started_at);

-- When each service process started and was last seen. The doubtful-send check uses
-- the API's row to know whether Meta's status webhooks could reach us.
CREATE TABLE service_heartbeats (
    name       text PRIMARY KEY,              -- 'api'
    started_at timestamptz NOT NULL,
    seen_at    timestamptz NOT NULL
);
