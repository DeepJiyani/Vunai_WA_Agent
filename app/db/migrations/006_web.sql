-- Phase 5: web search and the content firewall.
--
-- web_cache keeps search results (1 hour) and pages (24 hours). Its key is an HMAC of
-- the normalised query or address, so neither the query text nor a user id is stored:
-- the table holds only public web content, and "delete my data" has nothing to find.
CREATE TABLE web_cache (
    key bytea PRIMARY KEY,
    kind text NOT NULL CHECK (kind IN ('search', 'page')),
    content jsonb NOT NULL,
    fetched_at timestamptz NOT NULL DEFAULT now(),
    expires_at timestamptz NOT NULL
);
CREATE INDEX web_cache_expires ON web_cache (expires_at);

-- Searches sent to the provider, per month, counted before each call.
CREATE TABLE search_usage (
    month date PRIMARY KEY,
    searches integer NOT NULL DEFAULT 0 CHECK (searches >= 0)
);

-- The marks: a run that read outside content, and the reply it sent.
ALTER TABLE agent_runs ADD COLUMN read_outside boolean NOT NULL DEFAULT false;
ALTER TABLE messages ADD COLUMN from_outside boolean NOT NULL DEFAULT false;

ALTER TABLE llm_calls DROP CONSTRAINT llm_calls_purpose_check;
ALTER TABLE llm_calls ADD CONSTRAINT llm_calls_purpose_check
    CHECK (purpose IN ('chat', 'task', 'browser', 'eval', 'smoke', 'memory', 'embed', 'firewall'));
