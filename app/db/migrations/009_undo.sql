-- Phase 7: Undo for the Calendar changes the bot made.
-- A created or changed event can be undone with a button for UNDO_MINUTES. The tool
-- writes what undoing needs (the event's ID, and its earlier values for a change);
-- the reply offers the button; a press undoes it once.
CREATE TABLE undo_actions (
    id         bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    user_id    bigint NOT NULL REFERENCES users (id) ON DELETE CASCADE,
    call_key   uuid NOT NULL UNIQUE,
    kind       text NOT NULL CHECK (kind IN ('calendar_create', 'calendar_update')),
    label      text NOT NULL CHECK (length(label) BETWEEN 1 AND 300),
    data       jsonb NOT NULL,
    offered    boolean NOT NULL DEFAULT false,
    created_at timestamptz NOT NULL DEFAULT now(),
    expires_at timestamptz NOT NULL,
    done_at    timestamptz
);
CREATE INDEX undo_actions_user ON undo_actions (user_id) WHERE NOT offered;
