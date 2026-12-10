# Phase 4 Report: Reminders and schedules

Written on Thursday 10 December 2026. The detailed plan is `docs/phase_plans/phase_4.md`; its section "Changes during the build" lists every change made while building. The main plan stays at version 1.1.

The plan was approved on 10 December with two changes from you: the soak runs beside development on a worker of its own, and the 3-day silence rule for repeating reminders. All build steps were finished on 10 December.

## 1. Gate results

Status on the evening of 10 December. The items still open need tomorrow's model quota (it resets at 1:30 PM India time), the soak's time, or your phone.

| Item | Result | Evidence |
|---|---|---|
| **G1** 24-hour soak, 50 reminders, one forced restart: none lost, none sent twice | **Started** 10 December 16:29; the 24-hour check is due on 11 December around 16:30 | Runs from its own worktree (`C:\Users\HP\WA_Agent_soak`, commit `53f78d2`) in schema `soak_20261210_1629`; report `soak_results\soak_20261210_1629\report.md` there. A 15-minute smoke run of the same script on 10 December passed both its checks: 44 occurrences, 44 messages at the stand-in Meta, one through a forced kill. The commits after `53f78d2` do not touch firing or sending |
| **G2** Time phrases: at least 57 of 60, every ambiguous phrase a question | **Not run on the final code yet** (quota) | Earlier runs on 10 December: 56 of 60 twice (`evals/results/time-g2`, `time-g2-final2`). Their misses led to the fixes in section 4; the six relative-time phrases then all passed (`time-relative2`). The final run stopped when the day's calls were used up: `python -m scripts.run_time_evals --resume evals\results\time-g2-gate` |
| **G3** A real reminder by the `reminder_v1` template more than 24 hours after your last message | **Set, waiting** | Reminder 1 for your number, due 10 December 20:00 (your window closed at 19:45). Needs the API and worker on Phase 4 code, and no message from you before it arrives |
| **G4** `scripts\check.ps1` green, with the firing crash tests and the race test | **Passed** | 1030 tests, 0 lint, format or type problems |
| **G5** No drop in the agent evals and the language evals | **Not run yet** (quota) | About 220 calls, after the reset |
| **G6** On your phone: set, list, Done and Snooze presses, cancel | **Waiting for you** | After the reset, so the replies have model calls |
| **G7** Silence rule: tests D9 and D10 pass; `reminder_check_v1` approved or the decision with you | **Passed**, decision with you | D9 and D10 pass. The template is approved but Meta made it Marketing; your decision is section 6 |

## 2. What was built

**The schedule** (step 2, `app/reminders/schedule.py`)
- Seven repeat rules: none, daily, weekdays, weekly on chosen days, monthly, every N days, every N minutes (at least 15). Computed in the user's local time and turned into UTC, so "every day at 8:00" stays 8:00. Monthly on the 31st falls on the last day of shorter months.
- Checks: a valid date and time, at least 1 minute ahead, at most a year ahead. Our own code, no new dependency.

**The tables** (step 3, migration `005_reminders.sql`)
- `reminders`: the text, the zone, the local time of the first occurrence, the rule, the next time and a status (active, asking, stopped, finished, cancelled). `reminder_occurrences`: one row per reminder and time (unique), with its outcome (due, late, missed, asked) and when Done was pressed.
- `outbound_messages.content`: the buttons, and the template to use if the window is closed. Both new tables go with "delete my data"; housekeeping deletes a stopped reminder after 30 days and a finished or cancelled one after 90.
- `jobs.schedule(at=)` for an absolute time and `jobs.cancel_pending` for a job that is no longer wanted.

**Sending more than text** (step 4)
- The WhatsApp client sends reply buttons and templates (with quick-reply payloads), with the same outcomes as text. The template parameter is flattened (no new lines, no runs of spaces).
- `Outbox` picks the form when it sends: buttons inside the 24-hour window, the template outside it, `held` if there is none.

**Firing** (steps 5 and 10, `app/reminders/firing.py`)
- One job per occurrence. The job's finish step, in the transaction that completes the job, writes the occurrence row and the inbox event and schedules the next occurrence. A reminder that was changed or cancelled since makes its old job do nothing.
- Up to 6 hours late: sent with a "late" line. Later: stored as `missed`, nothing sent; a repeat goes on from its next time after now.
- Two new crash points, `in_reminder_fire` and `after_job`.

**The worker** (step 6, `app/worker/reminder_turn.py`)
- A due reminder becomes a draft and an assistant message in the history, and is sent once by the Phase 1 send protocol.
- Done, Snooze 10 min and Snooze 1 hour are handled by code; the model never sees a press. A second press, or a press on a cancelled reminder, changes nothing.
- Missed reminders are listed in one fixed text before the reply to the user's next message.

**The tools** (step 7, `app/agent/tools/reminders.py`)
- `set_reminder`, `list_reminders`, `update_reminder`, `cancel_reminder`, `snooze_reminder`. Writes run in the fenced transaction with their journal row. At most 100 open reminders per user.
- The claims check: "reminder" is backed by set, update or snooze; "cancelled" by cancel. Report lines for a run that stops early.

**The silence rule** (step 8)
- A repeat whose user has sent nothing for 3 days asks "keep getting this reminder?" with Yes and No, if `REMINDER_CHECK_TEMPLATE` names an approved template. No, or no answer within 12 hours, stops it; Yes goes on from its next time. Without the template it stops at once.
- A stopped reminder is told once on the user's next message; `update_reminder` starts it again.
- `scripts/templates.py` reads, shows and submits templates.

**The prompt** (step 9): `tools.md` says when to use each reminder tool, how to read times, when to ask one question, and to quote the tool's time. The chat budget went to 9,500 tokens (D16).

**Evals and the soak** (steps 11 and 12)
- `evals/reminders/phrases.yaml`: 60 time phrases (20 each in Gujarati, Hindi and English, native script and romanized, 15 of them ambiguous), run by `scripts/run_time_evals.py` through the real turn code against a fixed clock.
- The two agent scenarios that asked for a reminder with no tool for it now expect `set_reminder`.
- `scripts/soak_reminders.py`: the real worker for 72 hours against a stand-in Meta server, in its own worktree and schema.

## 3. Tests

`scripts\check.ps1`: **1030 passed** (917 after Phase 3), with ruff, the format check and pyright at 0 problems. The new tests follow the plan's section 6:

| Plan | What | Where |
|---|---|---|
| U1 | Every repeat rule, month ends, the 31st, weekdays, every N minutes, local time kept, refusals | `tests/unit/test_reminder_schedule.py` |
| U2, U3 | Button and template bodies, parameter flattening; the outbox's choice by the window | `test_whatsapp_send.py`, `test_outbound.py` |
| U4, U5 | Button IDs parsed and refused; every text in en, gu, hi in its own script, button titles at most 20 characters | `test_reminder_texts.py` |
| D1 to D8 | Set, fire once, late and missed, buttons, presses, the tools on this user's reminders only, two workers racing, delete my data | `tests/db/test_reminders_repo.py`, `test_reminder_firing.py`, `test_reminder_turn.py`, `test_reminder_tools.py`, `test_commands.py` |
| D9, D10 | The silence rule with the clock moved: asked after 3 days, nothing while asking, Yes, No, no answer in 12 hours, a late Yes, a Done tap keeps it, a one-off never asked; stopped told once, restarted, deleted after 30 days | `test_reminder_silence.py` |
| C1, C2 | The real worker killed at each of five points of a due reminder: one occurrence, one message at the stand-in Meta. The Phase 1 to 3 crash tests unchanged | `test_crash_recovery.py` |
| | The soak's plan and its "what should have fired" rules; the time evals' judge | `test_soak_plan.py`, `test_time_evals.py` |

## 4. What the build found, and what was fixed

- **The model swapped day and month.** Writing "10 December 2026" as `YYYY-MM-DD`, it sent `2026-10-10 21:30` for "in 2 hours", and the tool rightly refused it as past. The turn's time now also comes in that form ("Thursday, 10 December 2026, 7:30 PM IST (2026-12-10 19:30)"), and the refusal says the time now and that the field is on a 24-hour clock. The six relative-time phrases then all came out right.
- **A false claim could be sent.** The loop asks once more when a reply claims what no tool did; if the second reply claimed it again, it was sent anyway ("9:30 PM par yaad dila dunga" after `set_reminder` had failed). Now the approved "couldn't reply just now" text goes instead, with what was done. The claim check also learned more phrasings ("yaad dila denge", "I'll set that", "set kar diya", Hindi forms).
- **A tool call written out as text.** Twice the model answered with `set_reminder(remind_at="2026-12-10 21:30", ...)` as its reply text; it would have reached the user. Such a reply is now unusable (`tool_text`) and the model is asked again, as with leaked reasoning in Phase 3.
- **The soak's worker stopped the test suite's workers.** The one-worker-per-PC lock is a database-wide advisory lock, so a worker in the soak's schema blocked every test worker in the test database. The lock is now per PC and schema; on the real database, which has one schema, nothing changes. A listener test that killed every listener connection now kills only its own.
- **Meta re-classed `reminder_check_v1` as Marketing** (approved on 10 December, all three languages), as it did `update_v1`. It is not used until you decide (section 6).
- The template submission timed out at httpx's 5-second default: 60 seconds now, and languages already submitted are skipped.

## 5. Changes against the plan

| | Change | Why |
|---|---|---|
| D16 | Chat budget 9,500 input tokens (from 8,000) | The eleven declarations are 1,829 tokens and the fixed prompt 3,089 (Gemini's counter, after the gate fixes) |
| D17 | Without `REMINDER_CHECK_TEMPLATE`, a silent repeat stops at once instead of asking | The risk table's fallback, built as a setting |
| D18 | `reminder_check_v1` is not used until you decide | Meta re-classed it as Marketing |
| | The turn's time is also shown as `YYYY-MM-DD HH:MM` | Section 4 |
| | The soak's two silent users wrote 25 hours before the start | So the silence rule is reached and settled within the 72 hours |
| | The G3 test reminder was set directly in the database for your number | Setting it by chat would have opened the 24-hour window that G3 needs closed |

## 6. Open items

- **Your decision on `reminder_check_v1` (Marketing).** Either use it anyway (set `REMINDER_CHECK_TEMPLATE=reminder_check_v1` in `.env`; each question costs a marketing message), or keep it off: a repeating reminder then stops by itself after 3 silent days and the user is told on their next message.
- **Payment.** ₹40 of prepaid credit was added. The Graph API cannot show whether that is enough without a card; the G3 reminder shows it. A failed template send would come back with Meta's code in `outbound_messages.error`.
- G2, G5 and G6 after the quota reset; the soak's 24-hour result; then this report and its PDF are finished.
- The per-user daily message cap (Phase 3, D2) is still unset.

## 7. Findings for later phases

- **The small model is inconsistent with times.** The same phrase can be right in one run and wrong in the next ("in the evening" was asked about in one run and set at a guessed 8 PM in another). The tool's exact time in the reply and the claim check keep it honest; a wrong guess is visible to the user in the confirmation.
- **Fixed texts beat the model where the words matter.** Reminders, button answers and notices are code; nothing about them depends on the model.
- **Advisory locks are per database.** Any later process that holds one (Phase 8 browser workers, for example) should key it by schema too, or test runs beside a long soak will collide.

## 8. Phase 5 readiness

The soak keeps running to 72 hours; its result is part of the Phase 5 gate. Phase 5 starts with its plan for your approval once you say "proceed".
