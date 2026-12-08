-- Runs once, when the Postgres volume is first created.
-- The test suite uses this database; it never touches wa_agent.
CREATE DATABASE wa_agent_test;
