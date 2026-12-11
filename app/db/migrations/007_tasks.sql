-- Phase 6: goal-driven tasks and approvals.
-- A task the agent works on across turns and days, its plan of steps, the questions
-- it waits on, and actions frozen until the user approves them.

-- A task: a goal, when it counts as reached, and where it stands. Runs that work on it
-- carry its ID (agent_runs.task_id), which is how its model calls are counted.
CREATE TABLE tasks (
    id            bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    user_id       bigint NOT NULL REFERENCES users (id) ON DELETE CASCADE,
    goal          text NOT NULL CHECK (length(goal) BETWEEN 1 AND 300),
    done_when     text NOT NULL CHECK (length(done_when) BETWEEN 1 AND 300),
    status        text NOT NULL DEFAULT 'active' CHECK (status IN
                      ('active', 'waiting_user', 'waiting_time', 'waiting_approval',
                       'done', 'failed', 'cancelled')),
    result        text CHECK (length(result) <= 1000),
    evidence      jsonb,
    fail_reason   text,
    follow_up_note text CHECK (length(follow_up_note) <= 300),
    from_outside  boolean NOT NULL DEFAULT false,  -- something in it came after web content
    last_progress_at timestamptz,                  -- the last progress message sent for it
    tool_key      uuid UNIQUE,                     -- the tool call that created it
    created_at    timestamptz NOT NULL DEFAULT now(),
    expires_at    timestamptz NOT NULL,
    finished_at   timestamptz,
    updated_at    timestamptz NOT NULL DEFAULT now(),
    CHECK ((status IN ('done', 'failed', 'cancelled')) = (finished_at IS NOT NULL))
);
CREATE INDEX tasks_open ON tasks (user_id)
    WHERE status NOT IN ('done', 'failed', 'cancelled');
CREATE INDEX tasks_finished ON tasks (finished_at) WHERE finished_at IS NOT NULL;

-- The plan: numbered steps; a re-plan keeps the done ones.
CREATE TABLE task_steps (
    task_id  bigint NOT NULL REFERENCES tasks (id) ON DELETE CASCADE,
    n        smallint NOT NULL CHECK (n BETWEEN 1 AND 20),
    text     text NOT NULL CHECK (length(text) BETWEEN 1 AND 200),
    status   text NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'done', 'skipped')),
    evidence text CHECK (length(evidence) <= 500),  -- done: what shows it; skipped: why
    done_at  timestamptz,
    PRIMARY KEY (task_id, n)
);

-- An action that needs the user's say, frozen: the tool and its exact arguments with
-- their hash, and the summary code wrote from them. It runs only on Approve, once.
CREATE TABLE approvals (
    id           bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    user_id      bigint NOT NULL REFERENCES users (id) ON DELETE CASCADE,
    task_id      bigint REFERENCES tasks (id) ON DELETE CASCADE,
    run_id       bigint REFERENCES agent_runs (id) ON DELETE SET NULL,
    tool         text NOT NULL,
    args         jsonb NOT NULL,
    args_hash    bytea NOT NULL,
    summary      text NOT NULL CHECK (length(summary) BETWEEN 1 AND 600),
    key          uuid NOT NULL UNIQUE,              -- the call's key when it runs
    status       text NOT NULL DEFAULT 'waiting' CHECK (status IN
                     ('waiting', 'running', 'done', 'cancelled', 'expired', 'failed')),
    result       jsonb,                             -- what the tool returned, or why not
    outbound_id  bigint REFERENCES outbound_messages (id) ON DELETE SET NULL,
    delivered_at timestamptz,                       -- Meta said the message was delivered
    decided_at   timestamptz,
    created_at   timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX approvals_waiting ON approvals (user_id) WHERE status = 'waiting';
CREATE INDEX approvals_outbound ON approvals (outbound_id) WHERE outbound_id IS NOT NULL;

-- A question a task waits on: a choice (buttons or a list), free text, or a code. A
-- code's answer is kept only until the task reads it, and never enters the history.
CREATE TABLE pending_inputs (
    id          bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    user_id     bigint NOT NULL REFERENCES users (id) ON DELETE CASCADE,
    task_id     bigint NOT NULL REFERENCES tasks (id) ON DELETE CASCADE,
    kind        text NOT NULL CHECK (kind IN ('choice', 'text', 'code')),
    question    text NOT NULL CHECK (length(question) BETWEEN 1 AND 500),
    options     jsonb,
    outbound_id bigint REFERENCES outbound_messages (id) ON DELETE SET NULL,
    status      text NOT NULL DEFAULT 'waiting'
                CHECK (status IN ('waiting', 'answered', 'expired', 'cancelled')),
    answer      text CHECK (length(answer) <= 500),
    created_at  timestamptz NOT NULL DEFAULT now(),
    expires_at  timestamptz NOT NULL,
    answered_at timestamptz
);
CREATE INDEX pending_inputs_waiting ON pending_inputs (user_id) WHERE status = 'waiting';

ALTER TABLE agent_runs ADD COLUMN task_id bigint REFERENCES tasks (id) ON DELETE SET NULL;
CREATE INDEX agent_runs_task ON agent_runs (task_id) WHERE task_id IS NOT NULL;

ALTER TABLE tool_calls DROP CONSTRAINT tool_calls_risk_check;
ALTER TABLE tool_calls ADD CONSTRAINT tool_calls_risk_check
    CHECK (risk IN ('READ', 'NOTE', 'WRITE', 'IRREVERSIBLE', 'NONE'));
