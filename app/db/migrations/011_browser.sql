-- Phase 8: the browser for read-only lookups.
--
-- site_policies: what the browser may do on a site. Unknown sites are read-only.
-- browser_runs:  one browser job, queued by the browse tool and taken by the browser
--                worker (SKIP LOCKED and a lease; one retry after a crash).
-- browser_steps: every action of a run, for the journal and debugging.
-- A task waits for its browser job in the new status 'waiting_browser'.

CREATE TABLE site_policies (
    site       text PRIMARY KEY CHECK (site ~ '^[a-z0-9-]+(\.[a-z0-9-]+)+$'),
    policy     text NOT NULL CHECK (policy IN ('full', 'read_only', 'assist', 'blocked')),
    note       text CHECK (length(note) <= 200),
    updated_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE browser_runs (
    id           bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    user_id      bigint NOT NULL REFERENCES users (id) ON DELETE CASCADE,
    task_id      bigint REFERENCES tasks (id) ON DELETE CASCADE,
    goal         text NOT NULL CHECK (length(goal) BETWEEN 1 AND 300),
    sites        text[] NOT NULL CHECK (cardinality(sites) BETWEEN 1 AND 3),
    answer_shape jsonb NOT NULL,
    status       text NOT NULL DEFAULT 'queued'
                 CHECK (status IN ('queued', 'running', 'done', 'failed', 'cancelled')),
    attempts     smallint NOT NULL DEFAULT 0,
    lease_until  timestamptz,
    result       jsonb,                          -- facts and links, after the firewall
    fail_reason  text CHECK (length(fail_reason) <= 300),
    steps        smallint NOT NULL DEFAULT 0,
    model_calls  smallint NOT NULL DEFAULT 0,
    tool_key     uuid UNIQUE,                    -- the browse call that queued it
    created_at   timestamptz NOT NULL DEFAULT now(),
    started_at   timestamptz,
    finished_at  timestamptz,
    reported_at  timestamptz,                    -- its task was woken with it
    CHECK ((status IN ('done', 'failed', 'cancelled')) = (finished_at IS NOT NULL))
);
CREATE INDEX browser_runs_queue ON browser_runs (created_at) WHERE status = 'queued';
CREATE INDEX browser_runs_running ON browser_runs (lease_until) WHERE status = 'running';
CREATE INDEX browser_runs_user_day ON browser_runs (user_id, created_at);
CREATE INDEX browser_runs_task ON browser_runs (task_id) WHERE reported_at IS NULL;

CREATE TABLE browser_steps (
    id            bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    run_id        bigint NOT NULL REFERENCES browser_runs (id) ON DELETE CASCADE,
    attempt       smallint NOT NULL,
    step          smallint NOT NULL,
    action        text NOT NULL,
    args_redacted jsonb NOT NULL,
    url           text CHECK (length(url) <= 500),
    outcome       text NOT NULL CHECK (outcome IN ('ok', 'refused', 'failed')),
    note          text CHECK (length(note) <= 300),
    latency_ms    integer,
    created_at    timestamptz NOT NULL DEFAULT now(),
    UNIQUE (run_id, attempt, step)
);

ALTER TABLE tasks DROP CONSTRAINT tasks_status_check;
ALTER TABLE tasks ADD CONSTRAINT tasks_status_check CHECK (status IN
    ('active', 'waiting_user', 'waiting_time', 'waiting_approval', 'waiting_browser',
     'done', 'failed', 'cancelled'));

-- Sites the browser never uses (money, identity) and sites it only hands over as a
-- link (they forbid automation). Changed with scripts/site_policy.py.
INSERT INTO site_policies (site, policy, note) VALUES
    ('onlinesbi.sbi', 'blocked', 'bank'),
    ('sbi.co.in', 'blocked', 'bank'),
    ('hdfcbank.com', 'blocked', 'bank'),
    ('icicibank.com', 'blocked', 'bank'),
    ('axisbank.com', 'blocked', 'bank'),
    ('kotak.com', 'blocked', 'bank'),
    ('pnbindia.in', 'blocked', 'bank'),
    ('bankofbaroda.in', 'blocked', 'bank'),
    ('phonepe.com', 'blocked', 'UPI app'),
    ('paytm.com', 'blocked', 'UPI app'),
    ('pay.google.com', 'blocked', 'UPI app'),
    ('bhimupi.org.in', 'blocked', 'UPI app'),
    ('npci.org.in', 'blocked', 'payments'),
    ('uidai.gov.in', 'blocked', 'identity (Aadhaar)'),
    ('incometax.gov.in', 'blocked', 'identity (tax)'),
    ('digilocker.gov.in', 'blocked', 'identity documents'),
    ('passportindia.gov.in', 'blocked', 'identity (passport)'),
    ('irctc.co.in', 'assist', 'forbids automated use');
