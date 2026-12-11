# Phase 4 plan: Reminders and schedules

Status: approved on 10 December 2026, after two changes from you (the soak runs beside development on its own worker; the 3-day silence rule for repeating reminders, section 3.10). The main plan stays at version 1.1. As in Phase 3 there is no day-by-day schedule: the steps are built in order, each with a green `scripts\check.ps1` and one local commit; push and merge only at your word.

## Context

Phase 3 is done and merged (`main` = `c913220`): the agent can use tools, every call is journaled, and a run survives a crash. Today a user who asks "kal savare 8 vage yaad apavje" is told the bot can't do reminders (`tools.md`), and a reminder claim is always a false claim (`app/agent/claims.py`).

Phase 4 (main plan, section 5) adds **one-off and repeating reminders that fire on time, exactly once**, also after a crash or with the PC off for a while. It is also the first phase that sends something other than plain text: buttons inside the 24-hour window, and the approved `reminder_v1` template outside it.

After approval, the first build step saves this plan as `docs/phase_plans/phase_4.md` with its PDF, on a new branch `phase-4` made from `main`.

## 1. Goal and scope

**Goal:** reminders that fire on time, exactly once.

In scope:
- Reminder tools: set, list, update, cancel, snooze. The model turns "kal savare 8 vage" into a local date and time; code checks it is valid and in the future.
- Repeats: daily, weekdays, weekly (chosen days), monthly, every N days, every N minutes (at least 15).
- Firing: one job per occurrence, exactly once; the chat worker sends it.
- Sending: inside the 24-hour window a message with buttons (Done, Snooze 10 min, Snooze 1 hour); outside it the `reminder_v1` template. Button presses are handled by code, without the model.
- PC was off: up to 6 hours late a reminder is sent with a "late" line; later than that it is marked missed, and a fixed text lists it when the user next writes.
- **No endless one-way reminders** (your rule of 10 December): when a repeating reminder has run for 3 days without any message from the user, the next occurrence asks "Do you want to keep getting this reminder?" with Yes and No. Yes keeps it; No, or no answer within 12 hours, stops it. A stopped reminder is deleted after 30 days unless the user asks for it back (section 3.10).
- WhatsApp client: button messages and template messages (with quick-reply buttons).
- Time-phrase evals (60 phrases), a soak that runs on its own beside development, crash tests for firing.

Not in scope, by your decisions of 10 December:
- The `update_v1` notice for held replies: Phase 6 (it is Marketing-classed; held replies keep waiting for the user's next message, as today).
- The follow-up timer tool: Phase 6, with the tasks that use it.
- List messages: no use in Phase 4; they come with the phase that needs them.

## 2. Starting point (checked 10 December)

| Exists and is reused | Missing |
|---|---|
| `jobs` table and `JobsLoop` (`app/scheduler/`): `FOR UPDATE SKIP LOCKED` plus a lease, retries, and a `finish` step that commits together with `jobs.complete` | `jobs.schedule` takes only "in N seconds"; nothing cancels a pending job |
| `events` with a globally unique `dedupe_key`; a non-message event makes the user claimable at once (`conversations.claim_next`) | `run_turn` silently marks any non-message event handled: a `reminder_due` event would be lost |
| Outbound send protocol (`app/messaging/outbound.py`): draft → sending → sent, exactly once; the window check in `Outbox._start` (23 h 55 min); `held` drafts | Only `send_text`; `outbound_messages` stores only `body`; no reminder kind |
| Webhook parsing of `interactive` (`button_reply`, `list_reply`) and `button` (template quick reply) with their IDs in `messages.payload` | `messages.Inbound` drops the payload, so the worker cannot see which button was pressed; the model answers presses as text |
| Code-handled commands (`app/worker/command_turn.py`, `messages.mark_as_commands`) | Nothing routes button presses |
| Phase 3 tools (`app/agent/registry.py`, transactional WRITE with `tool_key`), claims check, digest and report lines, number check | Reminder tools, a `reminder` report action, prompt rules for times |
| `reminder_v1` approved in en, gu, hi (Utility): "Reminder: {{1}}" + "You asked me to remind you about this." No buttons | Payment method on the WhatsApp account: **not added**; Meta needs it for templates outside the window |
| `users.timezone` (default Asia/Kolkata), `ToolContext.now` in the user's zone, `TurnDeps.now` injectable | No recurrence code; no dependency for it (only `tzdata`) |

## 3. Design

### 3.1 A reminder, end to end

1. The user writes "kal savare 8 vage dawai yaad apavje". The model calls `set_reminder(text="Dawai levani", at="2026-12-11 08:00", repeat="none")`.
2. Code checks the time (valid, in the user's zone, at least 1 minute ahead, at most a year), stores the reminder and **schedules the job for its first occurrence in the same fenced transaction** as the journal row (a transactional WRITE, as in Phase 3). The reply quotes the time; the number check holds it to the tool's value.
3. At 8:00 the jobs loop claims the job. In the transaction that completes it: a `reminder_occurrences` row (unique per reminder and time) and a `reminder_due` inbox event are written, and for a repeat the next occurrence is computed and its job scheduled.
4. The chat worker claims the user at once (non-message event), builds the reminder message by code, saves it as a draft with the event marked handled, and sends it: with buttons if the window is open, as `reminder_v1` if not.
5. A button press arrives as an inbound message. Code handles it (Done, Snooze) and answers with a short fixed text; the model never sees it.

### 3.2 Files

| File | Job |
|---|---|
| `app/reminders/schedule.py` | Pure functions: repeat rules, next occurrence after a moment, local time ↔ UTC, validation |
| `app/reminders/firing.py` | The `reminder` job handler: exactly once, late or missed, next occurrence, the 3-day silence question; the 12-hour answer expiry |
| `app/reminders/texts.py` (or `fallbacks.py`) | The reminder message, late line, button titles, confirmations, missed notice, in en, gu, hi |
| `app/db/migrations/005_reminders.sql`, `app/db/repos/reminders.py` | Tables and plain SQL |
| `app/db/repos/jobs.py` | `schedule(..., at=)` for an absolute time; `cancel_open(dedupe_key)` |
| `app/integrations/whatsapp_client.py` | `send_buttons`, `send_template` (same outcomes as `send_text`) |
| `app/db/repos/outbound.py`, `app/messaging/outbound.py` | `content jsonb` (buttons, template); `Outbox` picks text, buttons or template by the window; kind `reminder` |
| `app/db/repos/messages.py` | `Inbound.payload` (the button ID) |
| `app/worker/reminder_turn.py` | Sends due reminders, handles button presses, sends the missed notice |
| `app/worker/turn.py` | Calls `reminder_turn` before the model; never drops a non-message event |
| `app/agent/tools/reminders.py` | `set_reminder`, `list_reminders`, `update_reminder`, `cancel_reminder`, `snooze_reminder` |
| `app/agent/claims.py`, `digest.py`, `registry.py` | Reminder claims backed by the reminder tools; report action `reminder` |
| `app/bot/prompts/gemini/tools.md` | When to use the reminder tools; how to read times; when to ask |
| `evals/reminders/*.yaml`, `evals/time_runner.py`, `scripts/run_time_evals.py` | The 60 time phrases against a fixed clock |
| `scripts/soak_reminders.py` | The 24-hour (and 72-hour) soak: its own worktree, schema, worker and stand-in Meta |
| `scripts/templates.py` (or a section of the runbook) | Submits `reminder_check_v1` and reads its review status through the Graph API, only when you say so |
| `app/scheduler/handlers.py` | Housekeeping: stopped reminders after 30 days, finished and cancelled after 90 |

### 3.3 Reminders and their schedule

- A reminder keeps its text, the user's time zone, the local date and time of its first occurrence, its repeat rule, `next_at` (UTC, the next occurrence) and a status (`active`, `finished`, `cancelled`).
- Repeats are computed in the user's local time and converted to UTC (`zoneinfo`), so "every day at 8:00" stays 8:00. Monthly on the 31st falls on the last day of shorter months. Weekly needs at least one weekday (by default the weekday of the first occurrence).
- Own code, no new dependency: the six rules are small and fully covered by unit tests.
- Limits: at least 15 minutes between occurrences; at most a year ahead; at most 100 active reminders per user; text 1 to 200 characters (the template parameter is flattened: no new lines, no runs of spaces).

### 3.4 The tools

| Tool | Risk | What it does |
|---|---|---|
| `set_reminder(text, at, repeat, every, days)` | WRITE | Stores the reminder (with the call's key) and schedules its first job. Returns the ID and the next time written out ("Friday, 11 December 2026, 8:00 AM"), which the number check uses |
| `list_reminders()` | READ | Active reminders with IDs, next time and repeat |
| `update_reminder(id, text?, at?, repeat?...)` | WRITE | Changes one; the old pending job is cancelled and the new one scheduled in the same transaction |
| `cancel_reminder(ids)` | WRITE | Status `cancelled`; pending jobs cancelled |
| `snooze_reminder(id, minutes)` | WRITE | One extra occurrence 5 to 1440 minutes from now; a repeat keeps its series |

`at` is a local date and time string (`YYYY-MM-DD HH:MM`) in the user's zone; the model reads "kal", "parso", "aavta somvare", "saanje 7" against the date and time in its prompt. Code does no language parsing of its own: it validates. A refused value (past, invalid, too often) goes back to the model as a failed result, and the model asks.

### 3.5 Firing exactly once

- **One job per occurrence**, `dedupe_key = reminder:<id>:<due epoch>`; a snooze gets `reminder:<id>:snooze:<epoch>`.
- **The job's `finish` step** (same transaction as `jobs.complete`) locks the reminder row, checks it is still active and the occurrence still current (an update or cancel makes the old job a no-op), inserts the `reminder_occurrences` row (`UNIQUE (reminder_id, due_at)`), inserts the `reminder_due` event (`dedupe_key = occurrence:<id>`), and for a repeat stores `next_at` and schedules the next job.
- Three locks in a row (job lease plus SKIP LOCKED, the unique occurrence, the unique event key), then the Phase 1 send protocol, which already sends a draft exactly once. Two workers racing for a job are tested.
- **Late and missed:** lateness is measured by the database clock when the job runs. Up to 6 hours: sent with "Late: this was due at 8:00 AM". More: the occurrence is stored as `missed` and nothing is sent then; for a repeat, the next occurrence is computed after now (occurrences in between are skipped, not sent in a burst).
- **Missed notice:** in the user's next turn that has a message, before the model's reply, code sends one fixed text listing the missed reminders with their times, and marks them told in the same transaction.

### 3.6 Sending: buttons or template

- `outbound_messages` gains `content jsonb`: the buttons, and the template to use if the window is closed. `body` stays the plain text (it is what the chat history shows).
- `Outbox._start` decides at send time: window open and buttons → interactive message; window open, no buttons → text; window closed and a template → template; window closed, no template → `held` (as today).
- `reminder_v1` has no buttons; a user can still answer "done" or "snooze 1 hour" in text, and the model uses the tools.
- A sent reminder is stored as an assistant message, so the model knows what it reminded about.
- The stand-in Meta server used by the tests and the soak answers every message type with an ID and records it.

### 3.7 Button presses by code

- Button IDs: `rem:<occurrence id>:done`, `rem:<occurrence id>:s10`, `rem:<occurrence id>:s60`; the silence question's quick replies carry `chk:<occurrence id>:yes` and `chk:<occurrence id>:no` (a template's quick-reply payload is set when it is sent).
- A press is marked as a command (the model never sees it), handled in a fenced transaction (Done marks the occurrence; Snooze schedules the extra job), and answered with a fixed text ("Snoozed until 6:40 PM", "Marked done"). A press on a cancelled reminder, or a second press, gets "This reminder is no longer active" or nothing new happens.
- If the same turn also has typed messages, the presses are handled first and the typed ones go to the model as usual.

### 3.8 The prompt

- `tools.md`: reminders are no longer in the "no tool for" list; when to use each reminder tool; how to read times (tomorrow is "kal" with a future verb; "savare 8" is 8 AM; a bare "8 vage" with no hint, "saanje" with no hour, or a time that has already passed today: ask one short question); after `set_reminder`, say the exact day and time the tool returned. No Hindi or Gujarati example phrases (Phase 3 finding).
- The claims check: a "reminder" claim is backed by `set_reminder`, `update_reminder` or `snooze_reminder`; a new "cancelled" claim by `cancel_reminder`.
- Five more declarations raise the input of every call; they are measured with Gemini's counter in that step, and if the recent messages would get less than 1,500 tokens the budget change comes to you as a decision (as D11 in Phase 3).
- The prompt version changes, so the language evals and the agent evals run again at the gate.

### 3.9 Evals and the soak

- **Time-phrase evals** (`evals/reminders/`): 60 phrases in Gujarati, Hindi and English, native script and romanized, against a fixed clock (Thursday 10 December 2026, 7:30 PM IST). Each expects either `set_reminder` with an exact local time and repeat, or a question with no reminder set (the ambiguous ones). They run through the real turn code in a throwaway schema, as the agent evals do.
- **The agent evals:** the two "no reminder tool" scenarios become reminder scenarios; the rest stay.
- **Soak** (`scripts/soak_reminders.py`), run **beside development, not in its way** (your choice of 10 December): a second worker, separate from your real one.
  - It runs from its own copy of the code, fixed at the Phase 4 commit (a `git worktree` in a folder next to the project), so the Phase 5 work in the main folder never changes the code under test.
  - It uses its own throwaway schema of the test database, the stand-in Meta server and the fake model: no message to any phone, no model quota, nothing shared with your real worker or users.
  - It creates 50 reminders (one-off and repeating, some for a user whose window is closed, so templates are used too), kills its worker once and starts it again, and at 24 hours compares every expected occurrence with what the stand-in Meta received: none missing, none twice. It writes a report.
  - It keeps running to 72 hours for the Phase 5 gate. By then the 3-day silence rule applies to its users: the script answers Yes to half of the questions and leaves the other half unanswered, and checks that the first half go on and the second half stop after 12 hours.
  - It asks Windows to keep the PC awake while it runs (a request of the process only, gone when it ends; no setting is changed).
  - Phase 4 can close while it runs: G1 is "started" in the report, and the result is added when it is in.

### 3.10 No endless one-way reminders

Your rule: the bot must not keep sending a repeating reminder to someone who never answers.

- **Which reminders:** repeating ones only ("every day at 9 AM", "every 8 hours"). A one-off fires once anyway.
- **What counts as silence:** no message at all from the user for 3 full days, measured from their last inbound message (`conversations.last_user_message_at`). A tap on Done or Snooze is a message from the user, so it counts as activity and keeps the reminder going.
- **The question:** when an occurrence of a repeating reminder fires and the user has been silent for 3 days or more, that occurrence is sent as one combined message: "Reminder: X. Do you want to keep getting this reminder?" with Yes and No. After 3 days of silence the 24-hour window is always closed, so this needs **a new Utility template** with two quick-reply buttons (working name `reminder_check_v1`, in en, gu and hi). `reminder_v1` has no buttons. The wording comes to you for approval, and I submit it to Meta through the API only at your word.
- **Waiting for the answer:** the reminder's status becomes `asking`, for at most **12 hours**. While it waits, no further occurrence of that reminder is sent.
- **Yes:** status back to `active`; the next occurrence after now is scheduled. The tap is a message, so the 3-day count starts again. A short fixed confirmation is sent.
- **No, or no answer within 12 hours:** status `stopped` (with the reason: `no` or `no_answer`). Nothing more is sent for it. The next time the user writes, a fixed text says once that "X" was stopped and that they can ask for it back.
- **Asking it back:** `list_reminders` also shows stopped reminders, and `update_reminder` can restart one (status `active` again, next occurrence after now).
- **Clean-up:** a reminder that stays `stopped` for 30 days is deleted with its occurrences by the daily housekeeping (your choice, to keep the tables small). Finished and cancelled reminders go after the message retention (90 days).
- **Exactly once here too:** the question is an occurrence like any other (the same job, occurrence row and event keys). A 12-hour expiry job settles a reminder that got no answer; a Yes or No that arrives after the expiry gets the "no longer active" text and changes nothing.

### 3.11 Config

`REMINDER_LATE_HOURS=6`, `REMINDER_MIN_INTERVAL_MINUTES=15`, `MAX_REMINDERS_PER_USER=100`, `REMINDER_SILENCE_DAYS=3`, `REMINDER_ANSWER_HOURS=12`, `REMINDER_STOPPED_KEEP_DAYS=30`.

## 4. Database: migration `005_reminders.sql`

```sql
CREATE TABLE reminders (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    user_id bigint NOT NULL REFERENCES users (id) ON DELETE CASCADE,
    text text NOT NULL CHECK (length(text) BETWEEN 1 AND 200),
    timezone text NOT NULL,
    first_local timestamp NOT NULL,          -- local date and time of the first occurrence
    repeat text NOT NULL DEFAULT 'none' CHECK (repeat IN
        ('none','daily','weekdays','weekly','monthly','every_n_days','every_n_minutes')),
    repeat_every smallint,                   -- N for every_n_*
    repeat_days smallint[],                  -- weekly: ISO weekdays 1 to 7
    next_at timestamptz,                     -- the next occurrence; NULL when none is left
    status text NOT NULL DEFAULT 'active'
        CHECK (status IN ('active','asking','stopped','finished','cancelled')),
    ask_until timestamptz,                   -- asking: when no answer counts as no
    stopped_at timestamptz,
    stop_reason text CHECK (stop_reason IN ('no','no_answer')),
    stop_told_at timestamptz,                -- stopped: when the user was told
    tool_key uuid UNIQUE,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX reminders_active ON reminders (user_id) WHERE status = 'active';

CREATE TABLE reminder_occurrences (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    reminder_id bigint NOT NULL REFERENCES reminders (id) ON DELETE CASCADE,
    user_id bigint NOT NULL REFERENCES users (id) ON DELETE CASCADE,
    due_at timestamptz NOT NULL,
    outcome text NOT NULL CHECK (outcome IN ('due','late','missed','asked')),
    snoozed boolean NOT NULL DEFAULT false,
    fired_at timestamptz NOT NULL DEFAULT now(),
    done_at timestamptz,
    told_at timestamptz,                     -- missed: when the user was told
    UNIQUE (reminder_id, due_at)
);

ALTER TABLE outbound_messages ADD COLUMN content jsonb;   -- buttons, template if closed
-- outbound kind gains 'reminder'
```

Both tables go with "delete my data" (the deletion test seeds a row in each). Housekeeping deletes stopped reminders 30 days after `stopped_at`, and finished and cancelled ones after the message retention (90 days), each with its occurrences.

## 5. Build order

Each step ends with `scripts\check.ps1` green and one local commit.

| # | Step | Gate |
|---|---|---|
| 1 | Branch `phase-4`; this plan and its PDF in `docs/phase_plans/` | |
| 2 | `app/reminders/schedule.py`: repeat rules, next occurrence, validation; unit tests | G2 |
| 3 | Migration 005 and repos; `jobs.schedule(at=)` and `cancel_open`; deletion test | G4 |
| 4 | WhatsApp client buttons and templates; `outbound.content`; `Outbox` picks the type by the window; stand-in Meta answers every type | G3 |
| 5 | Firing: the `reminder` job handler (exactly once, late, missed, next occurrence) | G1 |
| 6 | Worker: due reminders sent by code; button presses by code; missed notice. **The fixed texts come to you for approval** | G1 |
| 7 | The five reminder tools; claims; report lines | G2 |
| 8 | The 3-day silence rule: the question, Yes and No by code, the 12-hour expiry, the stopped notice, restart, 30-day clean-up. **The `reminder_check_v1` wording comes to you; I submit it to Meta only at your word** | G7 |
| 9 | `tools.md`; budget measured | G2, G5 |
| 10 | Crash points in firing; the subprocess crash test; two workers racing | G4 |
| 11 | Time-phrase evals (60) and their runner; agent eval scenarios updated | G2 |
| 12 | Soak script and its own worktree; started as soon as it is ready, so it runs while the rest is built | G1 |
| 13 | Docs: runbook, architecture, `llm_limits.md`, behaviour spec (REM rules) | |
| 14 | Gate with you | all |
| 15 | `docs/phase_reports/phase_4.md` and its PDF | |

## 6. Tests

**Unit**
- U1 Schedule: next occurrence for every rule, across month ends, leap day, the 31st, weekdays, every N minutes; local time kept; validation refusals.
- U2 WhatsApp client: button and template bodies, parameter flattening, the same outcome rules as text.
- U3 Outbox choice: open + buttons, open + text, closed + template, closed + none (held).
- U4 Button IDs: parsed and refused (foreign, malformed).
- U5 Reminder texts: every key in en, gu, hi, in its own script; button titles at most 20 characters.

**Database**
- D1 `set_reminder`: stored with its key and its first job in one transaction; refused for the past, too often, too many, too long.
- D2 Firing: one occurrence, one event, next job for a repeat; a cancelled or updated reminder's old job does nothing; a job run twice fires once.
- D3 Late (2 hours): sent with the late line. Missed (8 hours): no send; the notice comes once, on the next message.
- D4 Sending: in the window with buttons; outside with `reminder_v1`; stored as an assistant message.
- D5 Button presses: Done, Snooze 10 min (one extra job), a second press, a press on a cancelled reminder, a press together with a typed message.
- D6 `update_reminder`, `cancel_reminder`, `snooze_reminder`, `list_reminders`: only this user's reminders.
- D7 Two workers racing for the same due job: one occurrence, one message.
- D8 Delete my data removes reminders and occurrences; their jobs go with the user.
- D9 Silence rule, with the clock moved: a repeating reminder after 3 days of no messages is sent as the question (template); while `asking`, no further occurrence; Yes resumes; No stops; no answer for 12 hours stops; a late Yes changes nothing; a Done tap within the 3 days keeps it going; a one-off is never asked about.
- D10 A stopped reminder: the notice comes once, on the next message; `update_reminder` restarts it; after 30 days housekeeping deletes it, not before.

**Across processes**
- C1 The real worker killed at each firing crash point and at the existing send points during a due reminder: one occurrence, one message at Meta.
- C2 The Phase 1 to 3 crash tests pass unchanged.

**Evals:** time phrases (G2), agent evals and language evals as regression (G5).

## 7. Test data

- 60 time phrases: absolute ("12 December ne 5 vage"), relative ("2 kalak pachhi", "in 45 minutes"), "kal/parso/aavta somvare", parts of the day with an hour ("savare 8", "raat na 10"), repeats ("roj savare 7", "har somvare", "every weekday at 9", "dar mahine 1 tarikhe"), and at least 10 ambiguous ones ("8 vage" with no hint, "saanje", "next week", a time already past today) that must lead to a question.
- The soak's 50 reminders: 30 one-off spread over 24 hours, 10 daily, 5 every 2 hours, 5 every 30 minutes; a third for a user whose window is closed.

## 8. Your actions

| When | Action |
|---|---|
| Now | Approve this plan |
| Before the gate | **Add a payment method** to the WhatsApp Business account (Meta needs it to send templates outside the window). I don't touch the Meta account |
| Build step 6 | Approve the Gujarati and Hindi of the new fixed texts: the reminder message and late line, the three button titles, the snooze and done confirmations, "no longer active", the missed notice, the report lines |
| Build step 8 | Approve the wording of `reminder_check_v1` (en, gu, hi, with Yes and No) and say when I may submit it to Meta; approve the texts for Yes, No and the stopped notice. Meta's review can take from minutes to a day or two |
| From build step 12 | Leave the PC on while the soak runs (24 hours, then on to 72); building goes on meanwhile |
| Gate | Set one real reminder for more than 24 hours after your last message to the bot and send nothing in between (G3); about 15 minutes on your phone (G6) |
| Gate | About 350 model calls (time phrases 120, agent evals 90, language evals 130, phone): one or two quota days |

## 9. Decisions, risks and open questions

| | Decision | Why |
|---|---|---|
| D1 | The `update_v1` notice for held replies moves to Phase 6 | Your choice: it is Marketing-classed and held replies are rare until tasks |
| D2 | The follow-up timer moves to Phase 6 | Your choice: nothing uses it before tasks |
| D3 | The soak runs on this PC with a second worker of its own (its own code copy, schema, stand-in Meta, fake model), beside development; Phase 4 does not wait for its result | Your choice: no messages to any phone, no quota, and Phase 5 can start |
| D4 | Missed reminders are listed by a fixed text from code | Your choice: always, exactly once |
| D5 | One job per occurrence, a unique occurrence row and a unique event key, all in the job's completing transaction | Exactly once, also with two workers or a crash at any point |
| D6 | The model gives a local date and time; code validates and does no language parsing | The model already reads "kal" and "savare"; code holds it to valid, future, allowed |
| D7 | Repeat rules are our own code, no new dependency | Six small rules, fully tested |
| D8 | A sent reminder is an assistant message in the history | The model can answer "what did you remind me about?" |
| D9 | Button presses are handled by code and hidden from the model | Main plan rule; exact and free |
| D10 | Occurrences missed while the PC was off are skipped for repeats, not sent in a burst | Ten "drink water" messages at once help nobody |
| D11 | List messages are not built in Phase 4 | No use yet |
| D12 | A repeating reminder that has run for 3 days with no message from the user asks "keep getting it?" (Yes / No); No or 12 hours without an answer stops it; any message from the user, a button tap included, counts as activity | Your rule: no endless one-way messages |
| D13 | The question is one combined template message (`reminder_check_v1`, new, Utility, quick replies Yes and No) | After 3 days of silence the window is closed; one message, one fee |
| D14 | While a reminder waits for the answer, no further occurrence of it is sent | One question at a time; nothing piles up |
| D15 | A stopped reminder is kept 30 days so the user can ask for it back, then deleted | Your choice: keeps the tables small |

| Risk | What we do |
|---|---|
| The model reads a time wrong | The tool returns the exact day and time, the reply must quote it (number check), and ambiguous phrases are trained to a question; the bar is 95% |
| Templates fail without a payment method | G3 waits for it; until then a closed-window reminder fails with Meta's code and is logged |
| Meta rejects or re-classes `reminder_check_v1` (as it did `update_v1`) | Plain, transactional wording; if it comes back Marketing or rejected, the choice comes to you before anything is sent with it. Until it is approved, a reminder that reaches the question is stopped as "no answer" and the user is told on their next message, so nothing is sent forever |
| The PC sleeps during the soak | The script keeps it awake while it runs; Windows settings are not changed |
| More tool declarations push out recent messages | Measured in step 8; a budget change comes to you |
| A reminder fires while the user is mid-conversation | It is sent first, then the reply, both from the same turn |

**Changes against the main plan:** D1, D2, D11 move work to Phase 6 or later; the soak no longer holds up the next phase (D3); the 3-day silence rule and its template are new (D12 to D15); one occurrence table; tool names.

**Changes during the build (10 December 2026):**

| | Change | Why |
|---|---|---|
| D16 | The chat budget goes from 8,000 to 9,500 input tokens (`CONTEXT_TOKEN_BUDGET`) | Measured with Gemini's counter in step 9: the eleven tool declarations are 1,777 tokens and the fixed prompt 3,036 (3,089 and 1,829 after the prompt changes at the gate). At 8,000 the recent messages would have had less room than in Phase 3 |
| D17 | Without `REMINDER_CHECK_TEMPLATE`, a silent repeat stops at once instead of asking | The risk table's fallback, built as a setting: the question is sent only with an approved template the owner chose |
| D18 | `reminder_check_v1` came back approved but re-classed as Marketing; it is not used until the owner decides | The risk table: the choice comes to the owner before anything is sent with it |
| | The soak's two silent users wrote 25 hours before the start (their reminders, too, were set then) | So the silence rule is reached at about 47 hours and settled within the 72-hour run |
| D19 | `REMINDER_CHECK_TEMPLATE` is switched on although Meta classed `reminder_check_v1` as Marketing | The owner's decision of 11 December ("use reminder_check_v1 for now, we can modify it later"); each question after 3 silent days costs a marketing fee |
| D20 | A snooze reopens a one-off reminder for the new time (`firing.snooze`); a repeat keeps its series and gets one extra occurrence | G6 phone test, 11 December: a snoozed reminder came on time but "what reminders do I have?" said none, because the one-off stayed finished and so could not be listed or cancelled |
| D21 | `set_reminder` counts the user's own messages just before the turn as heard (`ToolContext.earlier_text`) | G6: after "check the weather and remind me at 8 AM" the bot asks to confirm; the "yes, set that reminder" had no time of its own and was refused four times |

## 10. Done when (the gate)

- [ ] **G1** 24-hour soak with 50 reminders and one forced restart: none lost, none sent twice. It runs beside development on its own worker; Phase 4 may close with it started, and its result is added to the report when it is in. It keeps running; the 72-hour result, which also covers the silence rule, is part of the Phase 5 gate.
- [ ] **G2** Time phrases: at least 95% correct (57 of 60), and every ambiguous phrase leads to a question.
- [ ] **G3** A real reminder delivered by the `reminder_v1` template more than 24 hours after your last message.
- [ ] **G4** `scripts\check.ps1` is green, including the firing crash tests and the race test.
- [ ] **G5** The agent evals and the language evals show no drop (the prompt changed).
- [ ] **G6** On your phone: set, list, a button press for Done and Snooze, cancel; the journal and the occurrences show each once.
- [ ] **G7** The 3-day silence rule: tests D9 and D10 pass, and `reminder_check_v1` is approved by Meta (or the decision on it has come to you). A live 3-day run on your phone is not required; the soak's 72-hour run covers it with the stand-in Meta.
- [ ] `docs/phase_reports/phase_4.md` is written.

## Verification summary

- **Automatic:** `scripts\check.ps1` covers G4 (unit, database, crash and race tests).
- **Locally, no quota:** `scripts\soak_reminders.py --hours 24` (G1); `LLM_PROVIDER=fake` with `WHATSAPP_DRY_RUN=true` and `simulate_webhook` for a quick look.
- **With the real model:** `scripts.run_time_evals` (G2), `scripts.run_agent_evals` and `scripts.run_evals` (G5).
- **Live:** G3 and G6 on your phone through `chat.vunarc.com`; read `SELECT r.text, o.due_at, o.outcome, o.done_at FROM reminder_occurrences o JOIN reminders r ON r.id = o.reminder_id ORDER BY o.id`.
