# Phase 6 Report: Goal-driven tasks and approvals

Written on Friday 11 December 2026 (draft; the gate is not closed). The detailed plan is `docs/phase_plans/phase_6.md`; its section 11, "Changes during the build", lists every change made while building. The main plan stays at version 1.1.

The plan was approved on 11 December with your three choices: a new Utility template `update_v2`, task evals with a stand-in web and a moving clock, and approvals used live for changes after web content, with the irreversible path tested by a tool that exists only in tests. The build was done the same day, on branch `phase-6` (made from `phase-5`; Phases 4 and 5 are not merged yet).

## 1. Gate results

| Item | Result | Evidence |
|---|---|---|
| **G1** 20 scripted goals: at least 16 reached (or correctly failed); none completed without evidence; no irreversible call or change after web content without approval; the five simple requests make no task | **Passed: 17 of 20** on the final prompt | `evals/results/tasks-20261211-151009`. Every approval check and every "no task" check passed. See section 5 for the three misses |
| **G2** On your phone: a task that pauses for a choice and resumes; one approval after a search; STOP ALL | **Partly done**: the hotel choice (buttons, then the task finished), a gold task with its 15-minute follow-up, and STOP ALL worked. The approval after a search is not seen yet: Gemini was overloaded and the cricket searches failed | Journal runs 29 to 38; section 5 |
| **G3** `scripts\check.ps1` green | **Passed** | 1,461 tests |
| **G4** No drop in the agent and language evals | **Agent evals: right tools 29 of 30, 0 false claims** (Phase 5: 30 of 30). Language evals: stopped after 1 conversation, the day's quota was used up | `evals/results/agent-20261211-160139`; both misses are fixed in code (section 5); both evals run again on the next key |
| **G5** `update_v2` approved by Meta as Utility, or the decision has come to you | **Submitted** 11 December, all three languages, status PENDING, category UTILITY | `python -m scripts.templates --status` |

## 2. What was built

- **Tasks** (migration `007_tasks.sql`, `app/db/repos/tasks.py`, `app/tasks/`): a goal, a done condition, numbered steps, a status from a fixed table of legal changes, and budgets (3 open tasks per user, 40 model calls and 7 days per task). `complete_task` needs evidence and every step done or skipped, and says whether the goal was reached; "not reached" ends the task failed.
- **Task tools** (`app/agent/tools/tasks.py`): create, re-plan, step done or skipped, ask the user, record a typed answer, follow up, complete, list, cancel. All but `list_tasks` have the new risk NOTE: they change only the task's own notes and may run after web content.
- **Runs without a message** (`app/worker/task_turn.py`, `app/tasks/jobs.py`): a due follow-up, an answered question or a decided approval wakes the task's run. The run carries the task's ID, which is how its budget is counted. User messages always go first.
- **Approvals** (`app/agent/approvals.py`, `app/db/repos/approvals.py`, `app/worker/commit.py`): an irreversible call, or a change after web content, is frozen (canonical JSON and its SHA-256) with a summary written by the tool's own code, and sent with Approve and Cancel. On Approve the hash is checked, the tool re-checks the world and runs once. Expiry is 15 minutes after Meta reports delivery.
- **Routing** (`app/worker/routing.py`): approval and question buttons, list rows, quoted replies to a question, a code the task waits for (replaced by `[otp]` when the message is saved), and a typed "yes" only when the approval was the bot's last message.
- **STOP ALL** cancels every open task with its timers, questions and approvals; reminders are not touched.
- **Messages**: list messages for more than three options; a result held outside the window is followed by the `update_v2` notice once it is approved (`UPDATE_TEMPLATE`).
- **From the eval runs**: an amount in a reply that used no tool must come from the user or memory (asked once, else the fixed text); a woken task is told the user's language.

## 3. Tests

1,461 in `scripts\check.ps1` (Phase 5 ended with 1,340). New: the state machine, budgets, evidence rule, canonical JSON and hashes, summaries, routing order, STOP ALL phrases and OTP shapes (75 unit tests); tasks, approvals, expiry, double taps, another user's tap, typed yes, budgets, the progress limit, the update notice and a crash during an approved call, against the database (18).

## 4. Decisions

- **D11: the chat budget is 12,500 input tokens** (was 10,500; approved 11 December). The 23 declarations are 3,938 tokens and the fixed prompt 3,719 (Gemini's counter); recent messages keep about 1,500.
- **D18: `cancel_task` is NOTE.** Stopping the bot's own work needs no approval, also after a search.
- **D19: invented amounts are caught without a tool too.**
- **D20: `complete_task` says whether the goal was reached.**
- **D21: the firewall runs on `gemini-3.1-flash-lite` and falls back to `gemini-3.5-flash-lite`.** At the time of the switch 3.1 answered 503 to every call while 3.5 answered.
- **D22, D23:** the web call limits and checks, and the password and leaked-notes checks (section 5).
- The others (D12 to D17) are in the plan's section 11.

## 5. Found while building

- **The model did not make tasks** for "tell me when" or "ask me which one" in the first run (13 of 20): it answered once, or asked in its reply text. The prompt now says such goals are tasks, created first, and choices go through `ask_user`.
- **Invented hotels.** Asked in Gujarati for three hotels, the model listed three names and prices without any search. The number check only looked at replies that used a tool. Now an amount needs a source either way.
- **Goals closed as done although not met** (final run, 2 of the 3 misses): "the timetable is not out yet" and "petrol won't drop below 50" were completed with evidence that showed the opposite. Fixed with D20; the goals are being rerun.
- **The third miss:** in the Gujarati flight goal the model asked for the date in its reply text instead of with `ask_user`, so the task never waited for the answer.
- **A woken task replied in Gujlish to an English user**: the run had no message of the user's to follow. The wake note now names the language.
- **Your phone test (G2), Gemini overloaded.** From 3:19 to 3:44 PM Gemini answered 503 again and again. Every search needs a second Gemini call (the firewall), so searches failed; the model kept searching until the 8-call limit ("too many steps"), the failed searches used up the user's 20 a day ("search isn't available today"), and the private-details check refused "next India cricket match" because it looked at every word of the memory block. Fixed (D22): at most 3 web calls a reply, only working calls count, the check uses the stored facts only, the firewall waits and asks again, and then falls back to a second model (D21). A busy reader no longer makes the model drop results it already had.
- **G4 agent evals.** A bank password was stored by `remember` while the reply said it couldn't be saved, and in one reply the model's notes ("current_time tool to get the current time ... no markdown, WhatsApp style") went out. Both are now caught by code (D23).

## 6. Next steps

1. G2 on your phone; I then read the journal.
2. G4: the agent and language evals (about 220 model calls).
3. Approve the fixed texts of `app/tasks/texts.py` (the table sent on 11 December).
4. G5: Meta's review of `update_v2`; then set `UPDATE_TEMPLATE=update_v2` in `.env`.
5. Push and merge of Phases 4, 5 and 6 at your word.
