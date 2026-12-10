-- Phase 4: reminders and schedules.
-- A reminder and its repeat rule, one row per occurrence that fired (or was missed),
-- and outbound messages that carry buttons or a template besides their text.

-- A reminder. Its schedule is its first local date and time in the user's time zone
-- plus a repeat rule; next_at is the next occurrence in UTC. A repeating reminder
-- that got no message from the user for 3 days asks whether to go on ('asking'),
-- and stops on No or after 12 hours without an answer ('stopped').
CREATE TABLE reminders (
    id           bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    user_id      bigint NOT NULL REFERENCES users (id) ON DELETE CASCADE,
    text         text NOT NULL CHECK (length(text) BETWEEN 1 AND 200),
    timezone     text NOT NULL,
    first_local  timestamp NOT NULL,              -- local date and time of the first occurrence
    repeat       text NOT NULL DEFAULT 'none' CHECK (repeat IN
                     ('none', 'daily', 'weekdays', 'weekly', 'monthly',
                      'every_n_days', 'every_n_minutes')),
    repeat_every smallint,                        -- N for every_n_*
    repeat_days  smallint[],                      -- weekly: ISO weekdays 1 (Monday) to 7
    next_at      timestamptz,                     -- the next occurrence; NULL when none is left
    status       text NOT NULL DEFAULT 'active'
                 CHECK (status IN ('active', 'asking', 'stopped', 'finished', 'cancelled')),
    ask_until    timestamptz,                     -- asking: when no answer counts as no
    stopped_at   timestamptz,
    stop_reason  text CHECK (stop_reason IN ('no', 'no_answer')),
    stop_told_at timestamptz,                     -- stopped: when the user was told
    tool_key     uuid UNIQUE,                     -- the tool call that created it
    created_at   timestamptz NOT NULL DEFAULT now(),
    updated_at   timestamptz NOT NULL DEFAULT now(),
    CHECK ((status = 'asking') = (ask_until IS NOT NULL)),
    CHECK ((status = 'stopped') = (stopped_at IS NOT NULL))
);
CREATE INDEX reminders_user ON reminders (user_id, status);
CREATE INDEX reminders_closed ON reminders (status, updated_at)
    WHERE status IN ('stopped', 'finished', 'cancelled');

-- One occurrence that fired: sent ('due'), sent late ('late'), not sent because it was
-- too late ('missed'), or sent as the question whether to go on ('asked'). The unique
-- pair is what makes an occurrence fire once, whatever the jobs do.
CREATE TABLE reminder_occurrences (
    id          bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    reminder_id bigint NOT NULL REFERENCES reminders (id) ON DELETE CASCADE,
    user_id     bigint NOT NULL REFERENCES users (id) ON DELETE CASCADE,
    due_at      timestamptz NOT NULL,
    outcome     text NOT NULL CHECK (outcome IN ('due', 'late', 'missed', 'asked')),
    snoozed     boolean NOT NULL DEFAULT false,   -- an extra occurrence from a snooze
    fired_at    timestamptz NOT NULL DEFAULT now(),
    done_at     timestamptz,                      -- the user pressed Done
    told_at     timestamptz,                      -- missed: when the user was told
    UNIQUE (reminder_id, due_at)
);
CREATE INDEX reminder_occurrences_untold ON reminder_occurrences (user_id)
    WHERE outcome = 'missed' AND told_at IS NULL;

-- What a message carries besides its text: buttons for inside the 24-hour window, and
-- the template to send instead when the window is closed.
ALTER TABLE outbound_messages ADD COLUMN content jsonb;
ALTER TABLE outbound_messages DROP CONSTRAINT outbound_messages_kind_check;
ALTER TABLE outbound_messages ADD CONSTRAINT outbound_messages_kind_check
    CHECK (kind IN ('reply', 'fallback', 'notice', 'admin', 'reminder'));
