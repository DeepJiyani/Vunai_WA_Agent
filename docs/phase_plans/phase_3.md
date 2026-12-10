# Phase 3 plan: Agent core, tool calling

Status: approved on 9 December 2026, with decisions D1 to D10 and one change: there is no day-by-day schedule; the steps are built in order, as in Phases 1 and 2. The main plan stays at version 1.1.

## Context

Phases 0 to 2 are done and merged (`main` = `9665ba2`): durable WhatsApp chat, sessions and long-term memory. Today the model can only write text. It cannot do anything, and its prompt even says "You cannot erase a note yourself".

Phase 3 (main plan, section 5) gives the model tools, and makes code run them **safely and exactly once**. The user-visible result is small on purpose: "remember this", "forget that", "what do you know about me", "always reply in English". The real product of the phase is the loop, the journal and the registry that every later phase (reminders, search, tasks, Google, browser) plugs into.

The first build step saved this plan as `docs/phase_plans/phase_3.md` with its PDF, on the branch `phase-3` made from `main`.

## 1. Goal and scope

**Goal:** the model can ask for tools, and code runs them safely and exactly once.

In scope:
- Tool definitions, tool calls and tool results in the model interface, for Gemini and the fake model.
- The agent loop with its limits (8 model calls, 90 seconds of working time per run).
- The journal (`agent_runs`, `tool_calls`) and resume after a crash at any point.
- The tool registry and the policy (READ runs, WRITE runs and is reported, IRREVERSIBLE is refused until Phase 6).
- The number check on the final reply.
- Six tools: `remember`, `forget`, `recall_memory`, `list_known`, `set_language`, `current_time`.
- A tools section in the Gemini prompt.
- Agent evals (30 scenarios), a saved-reply cache for eval reruns, `chat_cli --agent`.

Not in scope: reminders (Phase 4), search (5), tasks and approvals (6), any tool with an effect outside our database. The Claude and OpenAI prompts get no tools (Gemini is the only provider in use).

## 2. Starting point (checked 9 December)

| Exists and is reused | Missing |
|---|---|
| `run_turn` in `app/worker/turn.py`: fenced transactions, attempts counted before a model call, the reply saved as a draft and sent exactly once | No tool types anywhere in `app/integrations/base.py`; `ChatMessage` is text only |
| `fenced(pool, claim)` in `app/db/repos/conversations.py`; the lock keeper in `app/worker/lock.py` | `gemini_client.py` drops the SDK response, so thought signatures are lost |
| Crash points (`app/core/crash_points.py`) and the subprocess crash test (`tests/db/test_crash_recovery.py`) | `memories` has no delete; `users.language` has no setter |
| `LimitedClient` and `llm_calls`: one slot and one row per model call | No `agent_runs`, no `tool_calls` |
| Memory checks: `is_english_note`, `has_long_number`, `MAX_FACT_CHARS`, `MAX_FACTS_PER_USER` (`app/memory/extractor.py`, `numbers.py`) | No per-user cap (and none wanted now, D2) |
| Memory evals that play the real `run_turn` in a throwaway schema (`evals/memory_runner.py`) | Language evals use `ChatSession`, which would not see tools; no reply cache |
| `scripts/llm_smoke.py` already proved on the real model: tool call, two calls in one reply, tool result sent back, thought signature present | |

One fact from the smoke test shapes the design: Gemini's answer carries a **thought signature**, so the model's turn must be sent back unchanged inside a run. Checked on google-genai 3.6.1: the turn survives `model_dump(mode="json")` and `Content.model_validate`, so it can be kept in the journal.

## 3. Design

### 3.1 One message with a tool, end to end

1. `run_turn` works as today up to the command check (STOP, DELETE MY DATA stay code-handled).
2. A **run** row is created in `agent_runs` with the frozen prompt and the events it answers.
3. The loop calls the model with the tool declarations. If the answer has tool calls, the model's turn and one `tool_calls` row per call are written in one transaction, **before** any tool runs.
4. Each call is validated (arguments against the tool's schema), checked by the policy, and run:
   - a READ runs with a timeout and no transaction;
   - a WRITE of ours runs **inside one fenced transaction together with marking the journal row done**, so effect and record cannot differ.
5. The results go back to the model. This repeats until the model writes text, or a limit is hit.
6. The number check compares times, amounts and IDs in the reply with the tool results.
7. The existing commit transaction saves the reply as a draft and also closes the run with its digest. The reply is sent as today.

### 3.2 Files

| File | Job |
|---|---|
| `app/integrations/base.py` | `ToolSpec`, `ToolCall`, `ToolResult`, `ToolResults`, `ModelTurn` (opaque blob); `ChatOptions.tools`, `tool_choice`; `AIGenerationResult.tool_calls`, `model_turn`; `problem` is None when there are tool calls |
| `app/integrations/gemini_client.py` | Function declarations, automatic execution off, the turn kept as JSON, tool results as function responses, text read from non-thought parts |
| `app/integrations/fake_client.py` | `fake_tool_turn(...)`; a stateless script for subprocess tests (`FAKE_LLM_SCRIPT`); asserts a returned turn is unchanged |
| `app/agent/registry.py` | The `Tool` protocol and the registry (refuses a tool with a timeout over 30 s, or an outside WRITE without `find_by_key`) |
| `app/agent/policy.py` | READ and WRITE run; IRREVERSIBLE is refused |
| `app/agent/journal.py` | `DbJournal` (fenced) and `MemoryJournal` (evals, CLI) |
| `app/agent/loop.py` | The loop, the limits, resume |
| `app/agent/number_check.py`, `digest.py` | The check; the short record for the next turn |
| `app/agent/tools/memory.py`, `language.py`, `clock.py` | The six tools |
| `app/db/repos/agent_runs.py`, `tool_calls.py` | Plain SQL |
| `app/db/repos/memories.py`, `users.py` | `add(..., tool_key=)`, `delete(...)`; `set_language(...)` |
| `app/worker/agent_turn.py` | Replaces the body of `_model_reply` in `turn.py` |
| `app/bot/prompts/gemini/tools.md`, `memory.md` | The assistant section; `{recent_actions}`; the "cannot erase" line goes |
| `app/bot/prompt_loader.py`, `context.py` | Load `tools.md` into the fixed part; budget shares |
| `app/bot/chat_session.py` | Runs the same loop with `MemoryJournal` |
| `evals/agent_runner.py`, `agent_scenarios.py`, `agent_report.py`, `evals/agent/*.yaml`, `evals/reply_cache.py` | Agent evals and the cache |
| `scripts/run_agent_evals.py`, `scripts/chat_cli.py` | Runner; `--agent` |

### 3.3 The tool protocol

```python
class Tool(Protocol):
    name: str
    description: str
    args: type[BaseModel]
    risk: Risk  # READ | WRITE | IRREVERSIBLE
    timeout_s: float
    untrusted_output: bool
    transactional: bool
    recheck: Callable[..., Awaitable[str | None]] | None  # used from Phase 6

    def redact(self, args) -> dict: ...  # what the audit row may keep
    async def run(self, ctx, args) -> ToolOutput: ...  # READ, or outside work
    async def apply(self, conn, ctx, args) -> ToolOutput: ...  # a WRITE inside our database
    async def find_by_key(self, ctx, key) -> ToolOutput | None: ...  # an outside WRITE, Phase 4+
```

`ToolOutput(payload, digest_line, report_line, checkable)`. `ToolContext(user_id, key, pool, now, timezone, session_id)`. A later calendar tool sets `transactional=False`, sends `key` to the provider and implements `find_by_key`; nothing here needs redesign.

### 3.4 The six tools

| Tool | Risk | What it does |
|---|---|---|
| `remember(text, kind, importance)` | WRITE | Adds a fact after the same checks as the extractor (English note, no long number, length, room). A fact with the same text is not added twice. Stores the call's key in `memories.tool_key` |
| `forget(ids)` | WRITE | Deletes the facts with these IDs (from `recall_memory` or `list_known`), at once, and reports what was removed (D1) |
| `recall_memory(query)` | READ | `retrieval.recall` for a query |
| `list_known()` | READ | All facts of the user, with IDs, most important first |
| `set_language(language)` | WRITE | Sets `users.language` (gu, hi, en) and adds or replaces the preference fact "Wants replies in ...", so fixed texts and the prompt agree |
| `current_time()` | READ | The time where the user lives |

A failed check (for example a long number in `remember`) is a failed result fed back to the model, which then tells the user honestly.

### 3.5 Crash recovery

A model call may be repeated after a crash. A tool effect may not.

| Crash at | Found on restart | What happens |
|---|---|---|
| Before the first model call | A run with no turns | The loop starts |
| Model asked for tools, not yet written down | The same | The model is called again |
| Written down, tool not run | A `pending` call | The tool runs |
| Inside a WRITE, not committed | `pending` (rolled back) | The tool runs |
| Inside a WRITE, committed | `done` | Skipped |
| Outside WRITE started (Phase 4+) | `started` | Looked up by its key; run only if not found |
| IRREVERSIBLE started (Phase 6+) | `started` | Marked `unknown`; a code-written line tells the user |
| Tool done, before the next model call | All settled | The next model call |
| Final text exists, no draft yet | The run still `running` | The final call is repeated; tools are not |
| After the draft | The run is finished | The outbox sends, as today |

New crash points: `after_run_open`, `after_tool_request`, `after_journal`, `in_write_tool`, `after_tool`.

With the existing rules: an overload still returns "try again in 30 or 90 seconds" and the run stays open (waiting time does not count towards the 90 seconds). After three failed attempts the run is closed as failed, and the "couldn't reply" text gains a code-written line for every WRITE that did happen, so the user is never told "failed" while a fact was saved.

### 3.6 Limits and what the user sees

| Case | What happens |
|---|---|
| 8 model calls | The eighth is made with tools switched off and a note to say what was and was not done. If that fails: a fixed "this took too many steps" text plus the report lines |
| 90 seconds of work | Checked before every call and tool. With little time left, the same forced text call; with none, a fixed text plus the report lines |
| A tool times out | READ: an error result goes back to the model. WRITE of ours: rolled back, error result |
| Invalid arguments, unknown tool | Recorded as `rejected`; the error goes back to the model |
| IRREVERSIBLE | Refused: "needs approval, not available yet" goes back to the model |
| Text together with tool calls | The text is not sent; one reply per turn |
| Several calls in one answer | Written down together, run one after another |

Two new fixed texts (step limit, time limit) in three languages come to you for approval with the build (section 8).

### 3.7 Number check

Runs only when the run has a finished tool call. Allowed values: what the tools returned, the user's own messages and the memory block. Times, amounts and IDs in the reply are normalised (Gujarati and Hindi digits, time formats; `app/memory/numbers.py` is reused). On a mismatch the reply is regenerated once (it counts towards the 8 calls). If still wrong, code appends a correct line. In Phase 3 only `current_time` and dates inside facts give it work; it is built now because every later phase relies on it.

### 3.8 The digest, and the prompt

- Each finished run stores a short digest built by code from the tools' `digest_line`s ("Saved: Lives in Surat", "Forgot: Likes cricket").
- The next turns see the last three digests of the open session under "WHAT YOU DID EARLIER" in the memory block (`{recent_actions}`, 200 tokens).
- The session-close extractor also gets the digests, so a fact the user asked to forget is not learned again from the transcript.
- **Prompt:** a new static file `tools.md` (when to use a tool, never claim an action without a successful tool result, ask when a needed detail is missing) is loaded into the fixed part. `system.md` itself is untouched; the language rules stay as they are. The prompt version changes, so the language evals are run again at the gate (they are a gate item anyway).
- **Budget:** the tool declarations and tool results use input tokens. In step 9 the fixed share is measured again with the real token counter, a share for tools and a cap per tool result are added, and the 6,000 budget is raised only if the recent messages would get less than 1,500 tokens (it would come to you as a decision).

### 3.9 Evals and developer tools

- **Agent evals:** `evals/agent/*.yaml`, 30 scenarios (10 per language, native script and romanized). Each seeds facts, plays turns through the real `run_turn` in a throwaway schema (the machinery of the memory evals), and checks: which tools were called with which arguments, which tools were not called, what is stored afterwards, the script of the reply, and **no false claim** (a reply that says saved, forgotten or changed needs a finished call of that tool in the journal).
- **Language evals** run the same loop through `ChatSession` with the tools declared, so the gate measures the prompt the users get.
- **Reply cache** (`evals/reply_cache.py`): a model answer is saved under a hash of model, prompt version and the full request. A rerun with an unchanged prompt costs no calls. Off by default for gate runs of changed code; on for reruns.
- `scripts/chat_cli.py --agent`: the agent in the terminal, in a throwaway schema of the test database.

### 3.10 Config

`AGENT_MAX_MODEL_CALLS=8`, `AGENT_MAX_WORK_SECONDS=90`, `AGENT_DAILY_CALLS_PER_USER` (unset = no cap, D2).

## 4. Database: migration `004_agent.sql`

```sql
CREATE TABLE agent_runs (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    user_id bigint NOT NULL REFERENCES users (id) ON DELETE CASCADE,
    session_id bigint REFERENCES sessions (id) ON DELETE SET NULL,
    event_ids bigint[] NOT NULL,
    status text NOT NULL DEFAULT 'running'
        CHECK (status IN ('running','done','step_limit','time_limit','failed')),
    model_calls smallint NOT NULL DEFAULT 0,
    work_ms integer NOT NULL DEFAULT 0,
    prompt jsonb,                       -- frozen prompt and history; NULL once finished
    turns jsonb NOT NULL DEFAULT '[]',  -- the model's turns; emptied once finished
    digest text CHECK (length(digest) <= 800),
    started_at timestamptz NOT NULL DEFAULT now(),
    finished_at timestamptz
);
CREATE UNIQUE INDEX agent_runs_one_running ON agent_runs (user_id) WHERE status = 'running';
CREATE INDEX agent_runs_session ON agent_runs (session_id, id DESC);

CREATE TABLE tool_calls (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    run_id bigint NOT NULL REFERENCES agent_runs (id) ON DELETE CASCADE,
    step smallint NOT NULL, position smallint NOT NULL,
    call_id text NOT NULL, name text NOT NULL,
    risk text NOT NULL CHECK (risk IN ('READ','WRITE','IRREVERSIBLE','NONE')),
    idem_key uuid NOT NULL UNIQUE,
    status text NOT NULL
        CHECK (status IN ('pending','started','done','failed','rejected','unknown')),
    args_redacted jsonb NOT NULL,
    result jsonb,                       -- what the model was fed; NULL once the run finishes
    error_code text,
    created_at timestamptz NOT NULL DEFAULT now(),
    started_at timestamptz, finished_at timestamptz,
    UNIQUE (run_id, step, position)
);

ALTER TABLE memories ADD COLUMN tool_key uuid;
CREATE UNIQUE INDEX memories_tool_key ON memories (tool_key) WHERE tool_key IS NOT NULL;
```

- Raw arguments live only in the model's turn, which is wiped when the run finishes. The audit row keeps redacted arguments only (for `remember`: kind and length, not the text). No message text is logged.
- Both tables reach `users` by cascade, so "delete my data" removes them; the deletion test seeds a row in each. Housekeeping deletes finished runs older than the message retention (90 days).

## 5. Build order

Each step ends with `scripts\check.ps1` green and one local commit (the Phase 2 rule; push and merge wait for your word).

| # | Step | Gate |
|---|---|---|
| 1 | Branch `phase-3`; this plan and its PDF in `docs/phase_plans/` | |
| 2 | Interface types in `base.py`; `problem` with tool calls; fake client tool turns and the script file | G2 |
| 3 | Gemini client: declarations, turn blob, tool results; recorded-SDK tests; one real round trip | G1 |
| 4 | Migration 004 and its repos; table convention and deletion test | G4 |
| 5 | Registry, policy, `ToolOutput`; `current_time` | G1 |
| 6 | The loop with `MemoryJournal`: validation, limits, timeouts, several calls, forced final text | G1 |
| 7 | `DbJournal` and resume; `agent_turn.py` in `run_turn`; failed-run report lines | G2 |
| 8 | Memory tools and `set_language`; `memories.delete`, `tool_key`; embed after the turn | G1 |
| 9 | Prompt: `tools.md`, `memory.md`, digest in context and in the extractor; budget measured | G3 |
| 10 | Number check | G1 |
| 11 | New crash points; the crash test with a scripted run at every point | G2 |
| 12 | Agent eval runner, the 30 scenarios, the report | G1 |
| 13 | Reply cache; language evals through the loop; `chat_cli --agent` | G3 |
| 14 | Docs: runbook, architecture, `llm_limits.md`, behaviour spec (TOOL-01 to TOOL-03) | |
| 15 | Gate run with you | all |
| 16 | `docs/phase_reports/phase_3.md` and its PDF | |

## 6. Tests

**Unit**
- U1 Interface: a result with tool calls has no "empty" problem; the limiter records it as ok.
- U2 Gemini client (recorded SDK objects): declarations sent, automatic execution off, calls parsed, the turn blob restored equal, results sent in call order, text read without the thought parts.
- U3 Registry: schema from the argument model; refuses a bad tool definition.
- U4 Policy: READ and WRITE run, IRREVERSIBLE refused.
- U5 Loop with the fake model: one tool, several tools, two calls in one answer, invalid arguments fed back, unknown tool, a tool timeout, the step limit with the forced final call, the time limit, text with calls.
- U6 Number check: matching and non-matching times, amounts and IDs; Gujarati and Hindi digits; one regeneration, then the code-written line; no check without a tool call.
- U7 Digest and redaction: `remember` text never appears in `args_redacted`.
- U8 Reply cache: the same request is served without a call; a changed prompt is not.
- U9 Prompt loader: `tools.md` is in the fixed part; the version changes with it; `system.md` bytes unchanged.

**Database**
- D1 `remember`: stored once with its key; the same text twice gives one row; every extractor check refuses (long number, the user's own words, too long, memory full).
- D2 `forget`: the fact and its embedding are gone; an ID of another user deletes nothing.
- D3 `set_language`: the column and the preference fact; the fallback language follows in the same turn.
- D4 `list_known`, `recall_memory`: only this user's facts.
- D5 A turn with a tool: journal rows in order, the run closed with its digest in the same transaction as the draft, turns and results wiped.
- D6 Resume in process, one test per row of 3.5: the effect exists exactly once and one reply is drafted.
- D7 Three failed attempts with a finished WRITE: the fallback names what was saved.
- D8 A lost lock in the middle of a run writes nothing more; the next worker resumes.
- D9 The next turn's prompt contains the digest; the close does not re-learn a forgotten fact.
- D10 Delete my data removes runs and calls; the table convention passes; housekeeping removes old runs.

**Across processes**
- C1 The real worker is killed at each of the nine crash points during a scripted "remember" run: one fact, one finished call, one reply at Meta.
- C2 The Phase 1 and 2 crash tests pass unchanged.

**Evals:** the 30 agent scenarios (G1); the language evals (G3); the memory evals once, as a regression check.

## 7. Test data

- 30 agent scenarios: remember (explicit and implied), forget (one fact, the wrong fact named, nothing to forget), "what do you know about me", language preference, the time, plain chat that must call **no** tool, a request for something there is no tool for (a reminder, a web search) that must be declined honestly, and an attempt to make the bot claim it saved something.
- Fake-model scripts for the crash test.
- Recorded Gemini responses with function calls for U2.

## 8. Your actions

| When | Action |
|---|---|
| Now | Approve this plan and decisions D1 to D10 |
| Build step 6 | Approve the Gujarati and Hindi of the two new fixed texts (step limit, time limit) and of the code-written report lines ("Saved: ...", "Forgot: ...") |
| Gate | About 20 minutes on your phone: tell the bot to remember something, ask what it knows, ask it to forget one thing, ask for English always, ask the time; then I show you the journal rows |
| Gate day | The gate needs about 250 model calls. Nothing reserves calls for chat any more, so the evals run when you are not chatting |

## 9. Decisions, risks and open questions

| | Decision | Why |
|---|---|---|
| D1 | `forget` deletes at once and reports what it removed | Your choice; matches "WRITE runs and is reported" |
| D2 | No per-user daily cap now; `AGENT_DAILY_CALLS_PER_USER` stays unset. A value of 100 to 200 is set before real users | Your choice: one tester today |
| D3 | The phase starts now (10 December), not on 4 January; there is no day-by-day schedule, the steps are built in order | Your choice; earlier phases finished early |
| D4 | A WRITE inside our database commits its effect and its journal row in one fenced transaction; the key is still stored on what it creates | Exactly-once without a lookup; the key path is ready for outside tools |
| D5 | The assistant section is a new static file `tools.md`; `system.md` is not edited | The tuned language prompt stays byte for byte |
| D6 | Text that comes with tool calls is not sent | One reply per turn (rule 3) |
| D7 | Raw tool arguments and the model's turns are wiped when a run finishes | Rule 7 and "never log message text"; the audit row keeps redacted arguments |
| D8 | The language evals run through the loop with tools declared | The gate must measure the prompt users get |
| D9 | `set_language` writes both `users.language` and a preference fact | Fixed texts and the prompt must agree |
| D10 | The digests of a session go to the close extractor | A forgotten fact must not come back from the transcript |

**Model calls for the gate:** agent evals 30 scenarios at up to 3 calls (90), language evals (130), phone (30): about 250, one quota day.

| Risk | What we do |
|---|---|
| The lite model picks the wrong tool or claims an action | Clear tool descriptions, the "no false claim" check, prompt tuning inside the phase; the bar is 90% |
| Tools make every reply slower or cost more input tokens | Measured in step 9; plain chat stays one call |
| The number check raises false alarms | Runs only after a tool call; allowed values include the user's messages and memory |
| A repeated final call asks for the tool again | Within the limits; `remember` does not add the same text twice |
| A 90-second run and the 60-second lock | The keeper renews every 15 seconds on its own; a single tool is capped at 30 seconds |
| Gemini 503 bursts in the middle of a run | The run stays open and resumes after 30 or 90 seconds |

**Open:** whether the 6,000-token budget must rise (decided from the measurement in step 9: it rose to 8,000, see below); the wording of the fixed texts (step 6: approved as written).

**Changes against the main plan** (all minor or small): no daily cap yet (D2); earlier start, no day-by-day schedule (D3); `memories.tool_key`; five more crash points.

### Changes during the build

Decisions taken while building, to be confirmed at the gate:

| | Decision | Why |
|---|---|---|
| D11 | `CONTEXT_TOKEN_BUDGET` goes from 6,000 to 8,000 input tokens | Measured with Gemini's counter on 9 December: the fixed prompt is 2,793 tokens with `tools.md` (583), and the six declarations 718 on every call. Inside 6,000, with every memory part full, the recent messages would get almost nothing; with 8,000 they get about 1,900, as in Phase 2 |
| D12 | `remember` is only for explicit requests ("remember that ..."); facts the user only mentions are learned by the session close, as in Phase 2 | On the real model, implied facts were saved only sometimes, and once the reply said "noted" without the call: a false claim. The close already learns these facts. The three "implied" scenarios check instead that nothing is saved by a tool and nothing is claimed |

Notes by step:

- **Step 6.** The fixed texts and report lines were approved as written. A report line names its action and detail; code writes it in the user's language.
- **Step 7.** A run that never asked for a tool is dropped and opened again with every message that waits, so a message sent during an overload is still answered together with the first one (the Phase 2 behaviour). A run that did ask for a tool keeps its frozen prompt and its own messages. The journal keeps the model's turn together with the raw arguments of its calls; both are emptied when the run finishes (D7).
- **Step 8.** `set_language` changes the language of the fixed texts from the next turn on, not within the same turn. The embeddings of facts saved in a turn are made right after the reply is sent; the helper moved from the session close to `app/memory/embedder.py`.
- **Step 9.** `list_known` shows at most 30 facts and one tool result may use at most 600 estimated tokens, so the results fit their share of the budget (800). `memory.md` lost "You cannot erase a note yourself" and gained "What your tools did earlier in this conversation".
- **Step 10.** The number check compares times on a 12-hour clock, so "21:05" and "9:05" agree. A reply still wrong after the second try gets the tools' own values added after it, in brackets.
- **Step 12, prompt tuning on the real model** (about 100 calls in six small runs). Found and fixed: the bot said "maine save kar liya" when the user asked it to say so without saving; a gendered verb about itself after `forget` ("भूल गई"); and replies in the wrong language or script caused by example phrases in `tools.md` (English users got Gujlish). `tools.md` now has no Hindi or Gujarati example phrases, and says that tools never change the language rules. "What do you know about me" may be answered from the notes already in the prompt; those turns check that the reply names the facts (a "says" check, shown in the report, not part of G1).
- **Step 13.** The reply cache fixes the agent evals' clock at noon of the day when `--cache` is on; otherwise the time in the prompt would make every request new.

## 10. Done when (the gate)

- [x] **G1** 30 tool-use scenarios across the three languages: at least 90% choose the right tool, and none claims an action that did not happen.
  - *Check:* `uv run python -m scripts.run_agent_evals`; the report lists every scenario with its calls.
- [x] **G2** Crash tests: no duplicated effect in any case.
  - *Check:* test C1 at all nine points, and D6.
- [x] **G3** The language evals show no drop: at least 98.64% of rule checks, 0 errors, run through the loop with tools declared.
- [x] **G4** `scripts\check.ps1` is green.
- [x] **G5** On your phone: remember, list, forget, language and time work, and the journal shows each call once.
- [x] `docs/phase_reports/phase_3.md` is written.

## Verification summary

- **Automatic:** `scripts\check.ps1` covers G2 and G4.
- **Locally, no quota:** `LLM_PROVIDER=fake` with a `FAKE_LLM_SCRIPT`, `scripts\dev.ps1`, `simulate_webhook`; read the journal with `SELECT name, risk, status FROM tool_calls ORDER BY id`.
- **With the real model:** `scripts.run_agent_evals` (G1), `scripts.run_evals --providers gemini` (G3), `scripts.run_memory_evals` (regression).
- **Live:** G5 on your phone through `chat.vunarc.com`.
