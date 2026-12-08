-- Phase 2: sessions and long-term memory.
-- Sessions, the facts remembered about a user and their embeddings, the markers of
-- deleted numbers, a pending command, the user status 'stopped', and two more purposes
-- for model calls.

-- A stretch of conversation. A gap of 45 minutes between a user's messages starts a
-- new one. Only the worker that holds the user's lock writes here.
CREATE TABLE sessions (
    id                bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    user_id           bigint NOT NULL REFERENCES users (id) ON DELETE CASCADE,
    started_at        timestamptz NOT NULL,     -- Meta time of its first message
    last_message_at   timestamptz NOT NULL,     -- Meta time of the user's latest message in it
    close_after       timestamptz NOT NULL,     -- when the close is due; moved by each message
                                                -- and by a failed close
    closed_at         timestamptz,              -- set when the summary and facts are saved
    close_attempts    smallint NOT NULL DEFAULT 0,
    close_error       text,                     -- why it was closed without a summary
    summary           text,                     -- written at close
    rolling_summary   text,                     -- older turns of a long session
    folded_through_id bigint,                   -- messages up to this ID are in rolling_summary
    fold_failures     smallint NOT NULL DEFAULT 0,
    created_at        timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX sessions_user_recent ON sessions (user_id, id DESC);
CREATE INDEX sessions_to_close ON sessions (close_after) WHERE closed_at IS NULL;

ALTER TABLE messages ADD COLUMN session_id bigint REFERENCES sessions (id) ON DELETE SET NULL;
CREATE INDEX messages_session ON messages (session_id, id);
CREATE INDEX messages_unassigned ON messages (user_id, id) WHERE session_id IS NULL;

-- Lasting facts about a user, in plain English with names in their original script.
CREATE TABLE memories (
    id                bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    user_id           bigint NOT NULL REFERENCES users (id) ON DELETE CASCADE,
    kind              text NOT NULL CHECK (kind IN ('profile', 'preference', 'fact')),
    text              text NOT NULL CHECK (length(text) BETWEEN 1 AND 300),
    importance        smallint NOT NULL DEFAULT 3 CHECK (importance BETWEEN 1 AND 5),
    source_session_id bigint REFERENCES sessions (id) ON DELETE SET NULL,
    created_at        timestamptz NOT NULL DEFAULT now(),
    updated_at        timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX memories_user ON memories (user_id, kind, importance DESC);
CREATE INDEX memories_words ON memories USING gin (to_tsvector('simple', text));

-- One row per memory and embedding model, so a model change only needs new rows.
-- The column has no fixed size for the same reason; searches compare rows of one model.
CREATE TABLE memory_embeddings (
    memory_id  bigint NOT NULL REFERENCES memories (id) ON DELETE CASCADE,
    model      text NOT NULL,
    dimensions int NOT NULL,
    embedding  vector NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (memory_id, model)
);

-- Numbers whose owner asked for deletion: keyed hashes only, no user data.
CREATE TABLE deleted_contacts (
    id           bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    phone_hash   text UNIQUE,
    wa_user_hash text UNIQUE,
    deleted_at   timestamptz NOT NULL DEFAULT now(),
    CHECK (phone_hash IS NOT NULL OR wa_user_hash IS NOT NULL)
);

-- A command that waits for the user's confirmation ("delete my data").
ALTER TABLE conversations
    ADD COLUMN pending_command text CHECK (pending_command IN ('delete')),
    ADD COLUMN pending_command_expires_at timestamptz;

-- A user who sent STOP: ignored until they send START.
ALTER TABLE users DROP CONSTRAINT users_status_check;
ALTER TABLE users ADD CONSTRAINT users_status_check
    CHECK (status IN ('unknown', 'invited', 'active', 'blocked', 'stopped'));

ALTER TABLE llm_calls DROP CONSTRAINT llm_calls_purpose_check;
ALTER TABLE llm_calls ADD CONSTRAINT llm_calls_purpose_check
    CHECK (purpose IN ('chat', 'task', 'browser', 'eval', 'smoke', 'memory', 'embed'));
