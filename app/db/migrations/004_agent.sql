-- Phase 3: the agent core.
-- A run of the agent loop for one batch of a user's messages, the journal of every
-- tool call in it, and the key a tool stores on a fact it creates.

-- One run: the model calls and tool calls that answer one batch of messages. At most
-- one run of a user is open. While it is open it keeps what a restarted worker needs
-- to carry on: the prompt it began with and the model's own turns. Both are emptied
-- when the run finishes; the digest stays for the next turns.
CREATE TABLE agent_runs (
    id          bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    user_id     bigint NOT NULL REFERENCES users (id) ON DELETE CASCADE,
    session_id  bigint REFERENCES sessions (id) ON DELETE SET NULL,
    event_ids   bigint[] NOT NULL,                -- the inbox entries this run answers
    status      text NOT NULL DEFAULT 'running'
                CHECK (status IN ('running', 'done', 'step_limit', 'time_limit', 'failed')),
    model_calls smallint NOT NULL DEFAULT 0,      -- model answers written to the journal
    work_ms     integer NOT NULL DEFAULT 0,       -- working time; waits between turns do not count
    prompt      jsonb,                            -- the prompt and history it began with
    turns       jsonb NOT NULL DEFAULT '[]',      -- the model's turns that asked for tools
    digest      text CHECK (length(digest) <= 800),  -- what its tools did, for the next turns
    started_at  timestamptz NOT NULL DEFAULT now(),
    finished_at timestamptz,
    CHECK ((status = 'running') = (finished_at IS NULL))
);
CREATE UNIQUE INDEX agent_runs_one_open ON agent_runs (user_id) WHERE status = 'running';
CREATE INDEX agent_runs_session ON agent_runs (session_id, id DESC);
CREATE INDEX agent_runs_finished ON agent_runs (finished_at) WHERE finished_at IS NOT NULL;

-- The journal: each tool call is written down before it runs. Arguments are kept
-- only in the redacted form the tool allows; the full call lives in the run's turns
-- until the run finishes.
CREATE TABLE tool_calls (
    id            bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    run_id        bigint NOT NULL REFERENCES agent_runs (id) ON DELETE CASCADE,
    step          smallint NOT NULL,              -- which model turn of the run asked for it
    position      smallint NOT NULL,              -- its place among that turn's calls
    call_id       text NOT NULL,                  -- the provider's ID of the call
    name          text NOT NULL,
    risk          text NOT NULL CHECK (risk IN ('READ', 'WRITE', 'IRREVERSIBLE', 'NONE')),
    idem_key      uuid NOT NULL UNIQUE,           -- stored by the tool on what it creates
    status        text NOT NULL
                  CHECK (status IN ('pending', 'started', 'done', 'failed', 'rejected', 'unknown')),
    args_redacted jsonb NOT NULL,
    result        jsonb,                          -- what the model was given; emptied at the end
    error_code    text,
    created_at    timestamptz NOT NULL DEFAULT now(),
    started_at    timestamptz,
    finished_at   timestamptz,
    UNIQUE (run_id, step, position)
);

-- The key of the tool call that created a fact, so a call is never applied twice.
ALTER TABLE memories ADD COLUMN tool_key uuid;
CREATE UNIQUE INDEX memories_tool_key ON memories (tool_key) WHERE tool_key IS NOT NULL;
