-- Phase 7: an approval of an email shows its whole body (at most 2,000 characters),
-- so a summary may be longer than 600 characters.
ALTER TABLE approvals DROP CONSTRAINT approvals_summary_check;
ALTER TABLE approvals ADD CONSTRAINT approvals_summary_check
    CHECK (length(summary) BETWEEN 1 AND 3000);
