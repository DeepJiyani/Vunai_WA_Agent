-- Phase 7: the vault, one-time links and the Google account.
-- Secrets are stored only sealed (AES-256-GCM, app/vault/crypto.py). The master key is
-- never in the database; each user's data key is stored only wrapped by it.

-- A user's data key, wrapped by the master key whose ID is kept beside it.
-- Deleting this row makes the user's vault items unreadable.
CREATE TABLE user_keys (
    user_id    bigint PRIMARY KEY REFERENCES users (id) ON DELETE CASCADE,
    wrapped    bytea NOT NULL,
    master_id  bytea NOT NULL CHECK (length(master_id) = 8),
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now()
);

-- A secret: a Google token, a site login or a waited-for code. The ID is chosen before
-- sealing, because the sealed value is bound to it. The label never holds the secret.
CREATE TABLE vault_items (
    id         uuid PRIMARY KEY,
    user_id    bigint NOT NULL REFERENCES users (id) ON DELETE CASCADE,
    kind       text NOT NULL CHECK (kind IN ('google_token', 'site_login', 'otp')),
    label      text NOT NULL CHECK (length(label) BETWEEN 1 AND 120),
    sealed     bytea NOT NULL,
    status     text NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'active')),
    expires_at timestamptz,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX vault_items_user ON vault_items (user_id, kind);

-- Who read which secret, when; never the value.
CREATE TABLE vault_reads (
    id      bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    item_id uuid NOT NULL REFERENCES vault_items (id) ON DELETE CASCADE,
    user_id bigint NOT NULL REFERENCES users (id) ON DELETE CASCADE,
    tool    text NOT NULL,
    run_id  bigint REFERENCES agent_runs (id) ON DELETE SET NULL,
    read_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX vault_reads_item ON vault_reads (item_id, read_at);

-- A connected outside account. Pending until the user confirms it in WhatsApp.
CREATE TABLE connected_accounts (
    id            bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    user_id       bigint NOT NULL REFERENCES users (id) ON DELETE CASCADE,
    provider      text NOT NULL CHECK (provider IN ('google')),
    account_label text NOT NULL CHECK (length(account_label) BETWEEN 1 AND 120),
    scopes        text[] NOT NULL,
    status        text NOT NULL CHECK (status IN ('pending', 'active', 'expired', 'revoked')),
    vault_item_id uuid REFERENCES vault_items (id) ON DELETE SET NULL,
    connected_at  timestamptz,
    created_at    timestamptz NOT NULL DEFAULT now(),
    updated_at    timestamptz NOT NULL DEFAULT now()
);
CREATE UNIQUE INDEX connected_accounts_one_live ON connected_accounts (user_id, provider)
    WHERE status IN ('pending', 'active', 'expired');

-- A link the bot sent: only its hash is kept. Opening it (GET) changes nothing; the
-- button on its page (POST) uses it. Google links also keep the hash of their OAuth state.
CREATE TABLE one_time_links (
    id               bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    user_id          bigint NOT NULL REFERENCES users (id) ON DELETE CASCADE,
    purpose          text NOT NULL CHECK (purpose IN ('google', 'login')),
    token_hash       bytea NOT NULL UNIQUE,
    oauth_state_hash bytea UNIQUE,
    language         text NOT NULL DEFAULT 'en',
    expires_at       timestamptz NOT NULL,
    used_at          timestamptz,
    created_at       timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX one_time_links_user ON one_time_links (user_id, created_at);

-- A waited-for code is sealed in the vault, never kept as text (Phase 6, D9 closed).
ALTER TABLE pending_inputs
    ADD COLUMN vault_item_id uuid REFERENCES vault_items (id) ON DELETE SET NULL;
