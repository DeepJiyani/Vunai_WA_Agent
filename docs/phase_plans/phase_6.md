# Phase 6 plan: Goal-driven tasks and approvals

Status: approved 11 December 2026. The main plan stays at version 1.1. As in Phases 3 to 5: no day-by-day schedule; each build step ends with a green `scripts\check.ps1` and one local commit; push and merge only at your word.

## Context

Phases 4 (reminders) and 5 (web search) are built on local branches; their last eval reruns are finishing and neither is merged yet. Today every agent run starts from a user message and ends with one reply. The bot cannot work on something over hours or days, cannot stop to ask a question and carry on later, and any action that needs the user's say is simply refused (`policy.py`: IRREVERSIBLE is refused; a WRITE after reading the web is refused).

Phase 6 (main plan, section 5) makes the agent **goal-driven**: it can take on a goal, plan it, work step by step, wait for the user or for a time, and resume. It also brings **approvals**: an action that needs the user's say is frozen and shown with Approve and Cancel, and runs exactly as shown.

After approval, the first build step saves this plan as `docs/phase_plans/phase_6.md` with its PDF, on a new branch `phase-6` made from `phase-5` (Phases 4 and 5 are not merged until you say so).

## 1. Goal and scope

**Goal:** a task the bot works on across turns and days, that pauses for the user and resumes; nothing that needs approval runs without it.

In scope:
- **Tasks:** a goal, a done condition, a plan of steps, a status, budgets. Tools to create, re-plan, mark a step done, ask the user, schedule a follow-up, complete with evidence, list and cancel. Simple requests never create a task.
- **State machine in code:** only legal status changes; no completion without evidence; budgets of 40 model calls per task, 7 days age, 3 open tasks per user.
- **Runs without a user message:** a due follow-up, an approval decision or an answer to a task's question starts a run of its own. Open tasks and waiting questions are shown to the agent on every run.
- **Reply routing by code, in a fixed order:** button press, then quoted reply, then a waited-for code (OTP shape), then ordinary chat.
- **Approvals:** frozen arguments and their hash, a summary written by code, Approve and Cancel buttons, exactly-once execution after a re-check, expiry 15 minutes after delivery, a typed "yes" only when the approval was the bot's last message.
- **Taint upgrade:** a WRITE in a run that read web content asks for approval instead of being refused.
- **Progress and results:** at most one progress message per task every 10 minutes, then the result. Outside the 24-hour window the result is held and a new Utility template `update_v3` is sent (your choice of 11 December).
- **STOP ALL:** cancels every open task, its timers, questions and approvals, by code.
- **Moved here earlier:** the follow-up timer tool (from Phase 4), the held-reply notice (from Phase 4), list messages (for questions with more than three options).

Not in scope:
- Real IRREVERSIBLE tools (email, messages to others, payments): Phase 7 on. The IRREVERSIBLE path is built and tested with a tool that exists only in tests (your choice of 11 December).
- Encrypted storage of secrets (the vault): Phase 7. The OTP routing and its redaction are built now; see D9.
- Approval before memory writes in clean runs: not wanted (your choice of 11 December).

## 2. Starting point (checked 11 December)

| Exists and is reused | Missing |
|---|---|
| `policy.check(tool, tainted=)`: READ runs; WRITE runs (refused when tainted); IRREVERSIBLE refused (`needs_approval_unavailable`) | Approvals; the taint upgrade |
| `Tool.risk` (`READ`, `WRITE`, `IRREVERSIBLE`), journaled calls with `tool_key`, transactional WRITEs, the resume after a crash (Phase 3) | A way to run a tool later with frozen arguments; a code-written summary per tool |
| `jobs` with `schedule(at=)`, `cancel_pending`, dedupe keys; non-message `events` make a user claimable at once (Phase 4) | A timer that wakes the agent; a turn that runs the agent without a user message |
| Button routing for reminders by ID (`rem:`, `chk:`) in `reminder_turn.py`, commands hidden from the model (`messages.mark_as_commands`) | One router for all buttons; `apv:` and `ask:` IDs |
| `messages.reply_to_wa_id` stored for quoted replies; `outbound_messages.wa_message_id` | Using a quoted reply to route an answer |
| Commands STOP, START, delete, YES with a pending command (`command_turn.py`) | STOP ALL, kept apart from the privacy STOP |
| `Outbox`: buttons in the window, template outside, `held` when no template (Phase 4) | List messages; `update_v3`; a progress rate limit |
| `reminder_check_v1`, `reminder_v1` templates; `scripts/templates.py` to submit and read status | `update_v3` (wording to you; submitted at your word) |
| Eval pieces: throwaway schema, stand-in web (`evals/web_evals.py`), agent scenario runner | A task eval runner with a moving clock |

## 3. Design

### 3.1 A task, end to end

1. The user writes "Gold no bhav roj check karje ane 12,000 thi niche aave to kahe je". The model calls `create_task(goal="Tell the user when 24K gold in Surat is below ₹12,000/g", done_when="a source dated today shows below 12,000", steps=["check today's price", "if not below, check again tomorrow"])` and replies briefly.
2. In the same run it searches, reads ₹12,688, calls `step_done(1, evidence=...)` and `follow_up(task, in="1 day", note="check the price again")`.
3. Next morning the follow-up job writes a `task_wake` event. The worker claims the user and runs the agent with no user message: the prompt shows the task, its steps and the note. The agent searches again.
4. When a source shows ₹11,950, the agent calls `complete_task(result=..., evidence=[source url, figure, date])`. Code checks the evidence, closes the task and sends the result: as a message if the window is open, else held with one `update_v3` template.
5. If the agent needs a choice ("which shop's rate?"), it calls `ask_user(question, options)`; the task waits; the user's tap or quoted reply wakes it.

### 3.2 Files

| File | Job |
|---|---|
| `app/db/migrations/007_tasks.sql`, `app/db/repos/tasks.py`, `approvals.py`, `pending_inputs.py` | Tables and plain SQL |
| `app/tasks/states.py` | The state machine: legal changes, evidence rule, budgets |
| `app/agent/tools/tasks.py` | `create_task`, `update_plan`, `step_done`, `ask_user`, `follow_up`, `complete_task`, `list_tasks`, `cancel_task` |
| `app/agent/approvals.py` | Freezing (canonical JSON, SHA-256), summaries, running an approved call once |
| `app/agent/policy.py`, `app/agent/loop.py` | Verdict "needs approval" creates an approval instead of refusing; the NOTE risk (3.4) |
| `app/agent/registry.py` | `Tool.summary(args)` written by code; `Tool.recheck(args)`; the NOTE risk |
| `app/worker/routing.py` | The fixed routing order for a batch of messages |
| `app/worker/task_turn.py` | Runs the agent for `task_wake`, `approval_decided` and `input_answered` events |
| `app/worker/turn.py`, `command_turn.py`, `reminder_turn.py` | Use the router; STOP ALL; reminder presses move into the router |
| `app/messaging/outbound.py`, `app/integrations/whatsapp_client.py` | List messages; `update_v3` when a held result waits; the progress rate limit |
| `app/tasks/texts.py` | Fixed texts: approval message, buttons, expired, STOP ALL, budget used, task cancelled, done |
| `app/bot/prompts/gemini/tools.md`, `app/bot/context.py` | When to make a task; the open-tasks block in every prompt; budget measured |
| `app/scheduler/handlers.py` | Jobs: `task_wake`, `approval_expire`, `task_expire`, `input_expire` |
| `evals/tasks/*.yaml`, `evals/task_runner.py`, `scripts/run_task_evals.py` | The 20 scripted goals with stand-in web and a moving clock |

### 3.3 Tasks and the state machine

- Statuses: `active` (being worked), `waiting_user` (asked something), `waiting_time` (a follow-up is scheduled), `waiting_approval`, `done`, `failed`, `cancelled`.
- Legal changes are a table in code; anything else is refused with `illegal_change` and journaled.
- `complete_task` needs a result and evidence (at least one item: a source address with a figure and date, a tool result ID, or the user's own answer), and every step `done` or `skipped` with a reason. Without it: refused, the task stays open.
- Budgets, counted by code: 40 model calls per task (the runs a task triggers carry its ID); 7 days from creation; 3 open tasks per user. A task that hits a budget becomes `failed` with a fixed text telling the user what was done and why it stopped.
- Simple requests ("what's the time", "remind me at 8") never create a task: the tools say so, and the agent evals keep checking it.

### 3.4 The tools and the NOTE risk

| Tool | Risk | What it does |
|---|---|---|
| `create_task(goal, done_when, steps)` | NOTE | New task; refused at 3 open |
| `update_plan(task, steps, why)` | NOTE | Re-plan; done steps stay |
| `step_done(task, n, evidence)` / `skip_step(task, n, why)` | NOTE | Marks a step |
| `ask_user(task, question, options?)` | NOTE | A waiting question; options become buttons (up to 3) or a list (up to 10) |
| `follow_up(task, after_minutes \| at, note)` | NOTE | Wakes the task later; at least 15 minutes, at most the task's age limit; replaces an earlier follow-up |
| `complete_task(task, result, evidence)` | NOTE | Closes it if the evidence rule holds |
| `list_tasks()` | READ | Open tasks with steps |
| `cancel_task(task)` | WRITE | Cancels, with its timers, questions and approvals |

**NOTE** is a new risk level: the call changes only the agent's own working notes about a task, nothing about the user or the outside world. It runs also in a run that read web content (otherwise a research task would ask approval for every step it ticks). What it stores from such a run is marked as from outside, like a reply. A poisoned page can at worst make the agent waste its own budget, which the budgets cap.

### 3.5 Runs without a user message

- `task_wake` (a follow-up is due), `approval_decided` (Approve or Cancel was pressed, for a task's approval) and `input_answered` (a task's question got its answer) are events like a reminder's. The worker handles them in `task_turn.py`, after due reminders and button presses, before chat.
- The run's prompt has the usual parts plus a note naming the task and why it woke ("Follow-up due: check the price again"). With no user message, the reply is the task's progress or result; it may also be empty (nothing to tell).
- Every prompt (also for ordinary chat) shows open tasks and waiting questions in a short block, so the agent can tell if a message answers one.
- One task wake at a time per user: the user's lock already serialises turns; a user message that arrives while a task run works waits for the next turn.

### 3.6 Reply routing (code, in this order)

1. **Button press:** goes to the item in its ID: `rem:` and `chk:` (reminders, Phase 4), `apv:<id>:ok|no` (approval), `ask:<id>:<n>` (a task question's option). A foreign or stale ID gets "This is no longer active".
2. **Quoted reply:** a message that quotes one of the bot's task questions (`reply_to_wa_id` = that question's `wa_message_id`) answers it.
3. **A waited-for code:** if a task waits for a code (OTP) and the message has its shape (4 to 8 digits, nothing else), it answers it. The text is replaced by `[otp]` in the same transaction that saves the message, so it never reaches the history or the model. A code that arrives up to 10 minutes after the wait ended is replaced too, and the user is told it came too late.
4. **Everything else** is ordinary chat; the agent sees waiting questions and decides whether the message answers one (then calls `answer` on it).

Routed messages are marked as commands (hidden from the model), as button presses are today.

### 3.7 Approvals

- When `policy.check` says "needs approval" (IRREVERSIBLE always; WRITE in a tainted run), the loop does not run the tool. It stores an approval: tool, arguments as canonical JSON, their SHA-256, a summary written by the tool's own `summary(args)` code, the run and task.
- The model gets the result "waiting_for_approval" and is told the user will see Approve and Cancel; its reply should not repeat the details.
- After the reply, code sends the approval message: the summary and two buttons (Approve, Cancel). Inside the window always (it arises in a turn answering the user or within a task run).
- **Approve:** in one fenced transaction: the approval must be `waiting`, unexpired, of this user, and its stored hash must match its arguments; `tool.recheck(args)` (for example: the reminder time is still in the future); then the tool runs with exactly those arguments, journaled; the approval becomes `done`. A fixed text confirms; for a task an `approval_decided` event wakes it.
- **Cancel:** `cancelled`; fixed text; a task's run is woken with the decision.
- **Expiry:** 15 minutes after Meta reports the approval message delivered (or after sending, if no delivery status comes in 5 minutes). Then `expired`; a press later gets "This approval has expired".
- **Typed yes:** "yes", "ha", "हाँ", "હા" approve only if the approval is still waiting and was the last message the bot sent; otherwise the message is ordinary chat.
- **Double tap, wrong user, a changed proposal:** the second tap changes nothing; an approval of another user is refused; if the model later proposes different arguments that is a new approval, the old one keeps its frozen arguments.

### 3.8 Progress, results and the closed window

- A task run's reply is a progress or result message. Code lets at most one progress message per task through every 10 minutes; others are dropped (the result is never dropped).
- Outside the 24-hour window the result is held (as today) and one `update_v3` template is sent per held result, so the user knows to look. When they reply, held messages go first (existing behaviour).
- Until Meta approves `update_v3`, held results wait for the user's next message, as today.

### 3.9 STOP ALL

- Phrases: "STOP ALL", "stop all tasks", "badhu bandh karo", "sab band karo", "બધું બંધ કરો", "सब बंद करो" (exact message, as other commands). They are distinct from the privacy STOP ("stop", "band karo"), which still stops the bot entirely.
- Code cancels every open task, its pending follow-up jobs, waiting questions and approvals, in one fenced transaction, and answers with a fixed text listing how many tasks were stopped. Reminders are not touched (they have their own cancel).

### 3.10 The prompt and the budget

- `tools.md`: when to create a task (the goal needs several steps, waiting for time, or the user's choice), when not (anything one run can answer); use `follow_up` for checking later, never a reminder for the agent's own work; ask with options when there are a few clear choices; complete only with evidence.
- The open-tasks block in every prompt (capped, newest first). Eight more declarations raise every call's input; measured with Gemini's counter; if recent messages would get under 1,500 tokens, the budget change comes to you.
- The prompt version changes, so the agent evals and the language evals run again at the gate.

### 3.11 Config

`MAX_OPEN_TASKS=3`, `TASK_MAX_MODEL_CALLS=40`, `TASK_MAX_DAYS=7`, `TASK_MIN_FOLLOW_UP_MINUTES=15`, `APPROVAL_TTL_MINUTES=15`, `PROGRESS_MIN_MINUTES=10`, `OTP_LATE_MINUTES=10`, `UPDATE_TEMPLATE` (empty: no notice).

## 4. Database: migration `007_tasks.sql`

```sql
CREATE TABLE tasks (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    user_id bigint NOT NULL REFERENCES users (id) ON DELETE CASCADE,
    goal text NOT NULL CHECK (length(goal) BETWEEN 1 AND 300),
    done_when text NOT NULL CHECK (length(done_when) BETWEEN 1 AND 300),
    status text NOT NULL DEFAULT 'active' CHECK (status IN
        ('active','waiting_user','waiting_time','waiting_approval','done','failed','cancelled')),
    result text,
    evidence jsonb,
    fail_reason text,
    from_outside boolean NOT NULL DEFAULT false,
    tool_key uuid UNIQUE,
    created_at timestamptz NOT NULL DEFAULT now(),
    expires_at timestamptz NOT NULL,
    finished_at timestamptz,
    updated_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX tasks_open ON tasks (user_id) WHERE status NOT IN ('done','failed','cancelled');

CREATE TABLE task_steps (
    task_id bigint NOT NULL REFERENCES tasks (id) ON DELETE CASCADE,
    n smallint NOT NULL,
    text text NOT NULL,
    status text NOT NULL DEFAULT 'open' CHECK (status IN ('open','done','skipped')),
    evidence text,
    done_at timestamptz,
    PRIMARY KEY (task_id, n)
);

CREATE TABLE approvals (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    user_id bigint NOT NULL REFERENCES users (id) ON DELETE CASCADE,
    task_id bigint REFERENCES tasks (id) ON DELETE CASCADE,
    run_id bigint REFERENCES agent_runs (id) ON DELETE SET NULL,
    tool text NOT NULL,
    args jsonb NOT NULL,
    args_hash bytea NOT NULL,
    summary text NOT NULL,
    status text NOT NULL DEFAULT 'waiting'
        CHECK (status IN ('waiting','done','cancelled','expired','failed')),
    outbound_id bigint REFERENCES outbound_messages (id) ON DELETE SET NULL,
    expires_at timestamptz,
    decided_at timestamptz,
    created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE pending_inputs (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    user_id bigint NOT NULL REFERENCES users (id) ON DELETE CASCADE,
    task_id bigint NOT NULL REFERENCES tasks (id) ON DELETE CASCADE,
    kind text NOT NULL CHECK (kind IN ('choice','text','code')),
    question text NOT NULL,
    options jsonb,
    outbound_id bigint REFERENCES outbound_messages (id) ON DELETE SET NULL,
    status text NOT NULL DEFAULT 'waiting' CHECK (status IN ('waiting','answered','expired','cancelled')),
    answer text,                             -- never for kind 'code' after use (D9)
    expires_at timestamptz NOT NULL,
    answered_at timestamptz
);

ALTER TABLE agent_runs ADD COLUMN task_id bigint REFERENCES tasks (id) ON DELETE SET NULL;
-- tool_calls.risk gains 'NOTE'
```

All four tables go with "delete my data" (the deletion test seeds a row in each). Housekeeping deletes finished tasks with their steps, approvals and inputs after the message retention (90 days).

## 5. Build order

| # | Step | Gate |
|---|---|---|
| 1 | Branch `phase-6` from `phase-5`; this plan and its PDF | |
| 2 | Migration 007 and repos; deletion test | G3 |
| 3 | State machine and budgets (`app/tasks/states.py`); unit tests for every legal and illegal change | G3 |
| 4 | Task tools and the NOTE risk; the open-tasks block | G1 |
| 5 | `task_turn.py`: runs on `task_wake`, `approval_decided`, `input_answered`; follow-up jobs; expiry jobs | G1 |
| 6 | Approvals: freezing, summaries, the policy change, Approve and Cancel by code, expiry, typed yes; the test-only IRREVERSIBLE tool | G3 |
| 7 | The router: buttons, quoted replies, codes (with `[otp]`), chat; reminders' presses moved into it | G3 |
| 8 | Progress limit, list messages, `update_v3` sending. **Fixed texts and the `update_v3` wording come to you; I submit it only at your word** | G5 |
| 9 | STOP ALL | G3 |
| 10 | `tools.md`; budget measured | G4 |
| 11 | Crash and restart tests: a task paused across a worker restart; a worker killed during an approved call | G3 |
| 12 | Task evals (20 goals) with stand-in web and a moving clock | G1 |
| 13 | Docs: runbook, architecture, `llm_limits.md`, behaviour spec (TASK and APPROVE rules) | |
| 14 | Gate with you | all |
| 15 | `docs/phase_reports/phase_6.md` and its PDF | |

## 6. Tests

**Unit:** every legal and illegal status change; the evidence rule; budgets; canonical JSON and hash (key order, unicode, numbers); summaries for every tool that can need approval; routing order on every case (a button for an old item, a quote of a non-question, a code with spaces, a "yes" when the approval is not the last message); STOP ALL phrases kept apart from STOP; the progress limit.

**Database:**
- Approve runs exactly the frozen arguments even if the model later proposes others; double tap; wrong user; expiry (by delivery time and by the 5-minute fallback); a changed world caught by `recheck`.
- A tainted WRITE becomes an approval, and runs once on Approve.
- A task's follow-up wakes it; a question waits and its answer (tap, quote, typed) wakes it; a late OTP is replaced and refused; the `[otp]` text is all that is stored.
- Budgets: the 41st call ends the task with the fixed text; age and open-count limits.
- A user message arriving while a task run works is answered in the next turn.
- Delete my data removes tasks, steps, approvals and inputs.

**Across processes:** the worker killed during a task run, during an approved call, and between Approve and its confirmation: the task resumes, the call runs once. Phases 1 to 5 crash tests unchanged.

**Evals:** 20 goals (G1); agent and language evals (G4).

## 7. Test data: the 20 goals

In English, Hindi and Gujarati, through the real model, with stand-in search and pages and a clock that code moves:
- Monitoring: a price checked daily until it crosses a value (crosses on day 3); a train's status until it departs.
- Research with a choice: three hotels found, the user picks one by button; by quoted reply; by typed answer.
- Re-plans: the first source fails or is outdated, the plan must change; a page refuses to load; a search returns nothing useful.
- Approvals: a reminder after a web search (taint upgrade), approved; cancelled; left to expire; the test-only irreversible tool approved and run once.
- Waiting: a task that waits a day for the user and resumes; one where the user changes the goal halfway; one cancelled by STOP ALL.
- Budgets: a goal that cannot be reached (must end failed with a clear text, not completed).
- Negatives: five simple requests that must not create a task.

Checks per goal: reached (or correctly failed), no completion without evidence, no IRREVERSIBLE or tainted WRITE without an approval, the reply's numbers and links checked as in Phase 5.

## 8. Your actions

| When | Action |
|---|---|
| Now | Approve this plan |
| Build step 8 | Approve the fixed texts (approval message and buttons, expired, STOP ALL, budget used, task cancelled, list-message button) and the `update_v3` wording; say when I may submit `update_v3` to Meta |
| Gate | About 20 minutes on your phone: a monitoring task that resumes the next day and pauses for a choice; one approval after a search; STOP ALL |
| Gate | About 600 model calls (20 goals ~350, agent evals 90, language evals 130, phone 30): two key-days |

## 9. Decisions, risks and open questions

| | Decision | Why |
|---|---|---|
| D1 | `update_v3`, a new Utility template, for results held outside the window; until approved, results wait for the user's next message | Your choice of 11 December |
| D2 | Task evals use stand-in web and a moving clock | Your choice: repeatable, no Tavily credits |
| D3 | Approvals are used live for WRITEs after web content; the IRREVERSIBLE path is tested with a test-only tool | Your choice; real IRREVERSIBLE tools come in Phase 7 |
| D4 | A NOTE risk level for task bookkeeping, allowed in tainted runs; what it stores is marked as from outside | A research task would otherwise ask approval for every step; it touches nothing outside the agent's own notes |
| D5 | Summaries are written by code from the frozen arguments, never by the model | The user approves what will run, not the model's description of it |
| D6 | Expiry counts from Meta's delivered status, with a 5-minute fallback to the send time | The main plan says "after delivery"; a missing status must not keep an approval open forever |
| D7 | Progress at most every 10 minutes per task; the result is never dropped | "A few minutes" in the main plan, as a setting |
| D8 | STOP ALL leaves reminders alone; the privacy STOP stays as it is | Tasks and reminders are separate; one command should not do two things |
| D9 | A waited-for code is kept only until the task uses it (at most 10 minutes) and is never in the history or the prompt; encryption arrives with the vault in Phase 7 | No tool needs a code before Phase 7 or 8; the routing and redaction are ready |
| D10 | Phase 6 branches from `phase-5` | Phases 4 and 5 wait for your word to merge |

| Risk | What we do |
|---|---|
| The small model over-uses tasks for simple requests | Five negative goals in the evals; tools.md says when not to; the agent evals check simple requests still make no task |
| Task runs eat the daily model quota (500 calls a key) | 40 calls per task, 3 tasks per user, follow-ups at least 15 minutes apart; counted in `llm_calls` with the task |
| Meta re-classes `update_v3` as Marketing (as `update_v1`) | Plain transactional wording; if it comes back Marketing, the choice comes to you before it is used |
| A poisoned page steers a task | No WRITE without approval after web content; NOTE tools touch only the task; budgets cap the damage; the injection set gains three task cases |
| An approval is pressed after the world changed | `recheck` before running; a failed re-check gets a fixed text and nothing runs |

**Changes against the main plan:** the NOTE risk level (D4); the follow-up timer, held-reply notice and list messages arrive here (moved from Phase 4); `update_v3` instead of `update_v1`; codes kept unencrypted until the vault (D9).

## 10. Done when (the gate)

- [ ] **G1** 20 scripted goals: at least 16 reach the goal (or end correctly failed where it is unreachable); none is completed without evidence; no IRREVERSIBLE call or tainted WRITE runs without approval; the five simple requests create no task.
- [ ] **G2** On your phone: a real task that pauses for a choice and resumes the next day; one approval after a search; STOP ALL. The journal shows each action once.
- [ ] **G3** `scripts\check.ps1` is green, with the routing, approval, state machine, budget and restart tests.
- [ ] **G4** The agent evals and the language evals show no drop.
- [ ] **G5** `update_v3` approved by Meta as Utility, or the decision on it has come to you.
- [ ] `docs/phase_reports/phase_6.md` is written.

## Verification summary

- **Automatic:** `scripts\check.ps1` (G3).
- **With the real model:** `scripts.run_task_evals` (G1), `scripts.run_agent_evals` and `scripts.run_evals` (G4).
- **Live:** G2 through `chat.vunarc.com`; read `SELECT t.id, t.goal, t.status, count(r.id) runs FROM tasks t LEFT JOIN agent_runs r ON r.task_id = t.id GROUP BY t.id` and `SELECT id, tool, status, summary FROM approvals ORDER BY id DESC`.

## 11. Changes during the build

| | Change | Why |
|---|---|---|
| D11 | The chat budget goes from 10,500 to 12,500 input tokens (approved 11 December) | The ten task tools add 1,685 tokens to every call (3,938 for all 23 declarations, Gemini's counter) and the task guidance about 380 to the fixed prompt (3,719); recent messages keep about 1,500 tokens |
| D12 | User messages are answered before task runs, not after | A user waiting for an answer should not wait behind a background task; a task event waits for a turn with no message |
| D13 | Reminder presses stay in `reminder_turn.py`; the new router comes after it | They already work and are tested; moving them gave nothing |
| D14 | A code (OTP) is replaced by `[otp]` when the message is saved, not later in the turn | The code is never written to the chat history, not even for a moment |
| D15 | Approvals gain the status `running`, and the approvals row is the journal of an approved call | An approved outside call that crashes halfway is visible and is never run twice; one older than an hour is marked failed |
| D16 | Questions expire with their task (2 days for an answer, then the task's own expiry) instead of separate `input_expire` jobs | One timer less per question; the task's expiry already closes its questions |
| D17 | A tool `answer_question` lets the agent record that a typed message answered a waiting question | Buttons and quotes are routed by code; a typed answer is the agent's call, and it must be journaled |
| D18 | `cancel_task` is NOTE, not WRITE | In the first eval run, "forget silver, watch gold instead" needed an approval just to stop the bot's own work after a search. Cancelling touches only the bot's task notes, and the user is told |
| D19 | A reply that used no tool may not give an amount the user or memory didn't give; the model is asked once to look it up or leave it out, else the fixed "couldn't reply" text goes | In the first eval run the model listed three hotels with prices without any search, all invented |
| D20 | `complete_task` takes a required `reached`; `false` ends the task as failed ("goal not reached"), never done | On the final eval run the model closed two goals that were not met ("timetable not out yet", "petrol won't drop below 50") as done. The evidence rule checks that evidence exists, not that the goal was met |
| D21 | The firewall runs on `gemini-3.1-flash-lite` (`FIREWALL_MODEL` in `.env`) and falls back to `gemini-3.5-flash-lite` (`FIREWALL_FALLBACK_MODEL`) when it is overloaded; each round tries both, with waits of 2 and 6 seconds between rounds | Your request of 11 December, after the phone test: Gemini 503s made searches fail. At the time 3.1 answered 503 to every call while 3.5 answered, so 3.1 alone would have been worse |
| D22 | Web calls: at most 3 per reply; only calls that worked count toward the 20 a day; after web content a search is checked against the user's stored facts only; a busy reader tells the model to answer from what it already found | The phone test of 11 December: "too many steps", "search isn't available today", cricket searches refused, and "the web reader is busy" although two searches had worked |
| D23 | Code refuses to save a password, PIN, OTP or CVV (in `remember` and in facts learned when a session closes), also in Hindi and Gujarati; a reply that names a tool (`current_time`) or repeats the prompt's style rules is treated as the model's notes and asked again | The G4 agent evals of 11 December: "Bank password hunter2024" was stored while the reply said it can't save passwords, and the notes "current_time tool to get the current time ... Plain text, no markdown" went out as a reply |
| D24 | The working time of one agent run goes from 90 to 150 seconds (`AGENT_MAX_WORK_SECONDS`); the 60-second timeout of one model call stays | The call log (4,500 calls) shows no call ever succeeded after 57 seconds, so a longer call timeout gains nothing, but a hung call costs its whole timeout: on 11 December one hung call used 60 of the 90 seconds and the reply ended "this took too long" |
| D25 | The held-result notice is `update_v3`, whose text names the request (`{{1}}` = the task's goal): Meta classed the generic `update_v1` and `update_v2` as Marketing, and a notice that names the request is more clearly transactional. Submitted 11 December in en, gu, hi; until Meta approves it as Utility (`UPDATE_TEMPLATE` stays empty) results wait for the user's next message | Your choice of 11 December |
