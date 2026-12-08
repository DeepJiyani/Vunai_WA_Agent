# Phase 1 Report: Durable WhatsApp chat

Written on Tuesday 8 December 2026. The detailed plan is `docs/phase_plans/phase_1.md`. The main plan stays at version 1.1.

Phase 1 was planned for 9 to 21 December. The building was finished, and the gate was run with real messages from your phone, on 8 December.

## 1. Gate results

| Item | Result | Evidence |
|---|---|---|
| **G1** Real conversation in Gujarati, Hindi and English | **Passed** | Messages from your phone, each answered exactly once in its own language and script: Gujarati script, Hindi (Devanagari), English, Gujarati in English letters, and Hindi in English letters (twice). The first try at 7:58 PM hit a Gemini overload (section 5): three messages got the fixed "couldn't reply" text, in the right language each time, and were sent again later |
| **G2** Killing the worker mid-reply gives exactly one reply | **Passed** | The worker was crashed while you wrote, once at each point, and restarted. Every message got exactly one reply on the phone and one outbound row (table below) |
| **G3** Messages sent while the API was down are answered when it comes back | **Passed, short form** | The API was stopped while you sent a message at 8:03 PM. Meta delivered it again 1 minute after the restart, 2 min 42 s after it was sent, and it was answered 13 seconds later, once. The plan's longer test (15 minutes down, two messages, and once with the PC asleep) was not run; you accepted the short form |
| **G4** A number that is not served gets nothing | **Passed** | Your number was blocked and a worker was running. Your message got grey ticks only (no "read" mark) and no reply. Nothing was stored for it: no message, no inbox event, no outbound row, no model call. Your number was then set back to active |
| **G5** `scripts/check.ps1` is green | **Passed** | ruff, the format check and pyright found 0 problems; pytest: **447 passed**, including the crash tests that run the worker as a separate process |
| **G6** No drop in the language evals | **Passed** | Gate run `evals/results/20261208-193303` (same model and prompt `2048a0a8570a` as the baseline, rule checks only): 129 turns, **1927/1935 checks (99.59%)**, 0 errors. The baseline was 99.64%, so the bar was 98.64%. Six conversations first failed on Gemini 503 errors and were resumed the same evening |

**G2 in detail** (the worker was started with `--crash-at`, or killed, while you wrote)

| Crash point | Your message | What happened |
|---|---|---|
| After Gemini answered (`after_llm`) | Gujarati script | The answer was lost with the process. After the restart Gemini was asked again (2 calls), and one reply went out |
| After the reply was saved (`after_draft`) | Hindi | The saved reply went out after the restart. Your English message, sent during the crash, was answered right after it: one reply each |
| Before the send to Meta (`after_sending`) | Hinglish | Meta had nothing. After the restart the worker waited for a status update (2 minutes), got none while the API was up, and sent once more: one reply, 2 minutes late |
| After Meta accepted (`after_accept`) | Hinglish | You had the reply at once. Meta's status update arrived through the API and closed the record, so it was not sent again |
| Killed during the Gemini call | Gujarati in English letters | After the restart Gemini was asked again (a 503, then an answer): one reply |

## 2. What was built

**Saving what Meta sends** (steps 2 to 5)
- Seven new tables (`002_chat.sql`): users, conversations, messages, events (each user's inbox), outbound_messages, jobs, llm_calls, plus service_heartbeats.
- The webhook checks each message and status on its own, so one odd item cannot lose the others. Each is saved in its own short transaction; a database that cannot save gives 503, so Meta sends it again.
- All message types are understood: text, buttons, lists, template buttons, media, reactions, quoted replies, and users known by their Meta user ID (BSUID) without a phone number.
- Only invited numbers are served (decision D2): any other number leaves no trace.
- `scripts/add_user.py` invites, blocks and lists users; `scripts/simulate_webhook.py` posts signed test messages.

**The reply** (steps 6, 7 and 11)
- One reply function (`app/bot/reply.py`) used by the worker, the terminal chat and the evals. It finds blocked, cut-off and empty answers from Gemini's finish reason, and cleans the reply (no markdown, no leaked reasoning, at most 4096 characters).
- A shared limiter for model calls in Postgres (`app/integrations/llm_limiter.py`): every call is a row in `llm_calls`, counted against the free-tier limits per minute and per day. Chat may use all of it; evals stop at 70% of the day and leave room for chat.
- One turn (`app/worker/turn.py`): sends any reply still waiting, loads the unhandled messages, marks the newest as read with the typing indicator (sent while Gemini works), builds the recent history (`app/bot/context.py`) and asks Gemini, at most three times. A late answer (15 minutes or more) and a quoted message get a note for the model.
- Fixed texts in Gujarati, Hindi and English (`app/messaging/fallbacks.py`) when there can be no normal reply: the model failed, the day's calls are used up (with the reset time in India time), or the user sent only a photo or voice message.
- A message that made three turns fail gets the "couldn't reply" text and is closed, so it cannot use up the quota.

**Sending exactly once** (steps 8 and 9)
- The WhatsApp client says what is known after a send: accepted, certainly not sent (retried after 5, 15, 45 and 135 seconds), refused by Meta, or in doubt.
- The reply is saved, together with marking its messages handled, before it is sent. A reply moves `draft → sending → sent → delivered → read`.
- Outside the 24-hour window a reply is held, and goes out when the user next writes.
- A send in doubt is checked after 2 minutes: if no status update came although the API was up to receive one, it is sent once more; otherwise the worker waits for Meta.
- `WHATSAPP_DRY_RUN=true` prints replies in the terminal instead of sending them.

**The worker** (steps 10 and 12)
- Claims a user once they have been quiet for 2.5 seconds (or 8 seconds after their first unanswered message), so a burst gets one reply. Up to four users are answered at once; one user is never in two turns.
- A lock per user with a lease and a fencing token: a worker that lost the lock cannot write anything for that user.
- Woken by Postgres notifications, with a once-a-second check as well; the listener reconnects by itself, and the worker opens fresh connections after the PC wakes from sleep.
- One worker per PC. A restarted worker frees the locks its crashed predecessor left, so it answers at once.
- A jobs loop runs timed work with retries; Phase 1 has a daily housekeeping job.
- The admin send route now queues the message; the worker sends it.

**Tests and tools** (step 13)
- A stand-in Meta server on a local port, and crash tests that start the real worker as a separate process, crash it at each point, restart it, and count what Meta received.
- `--crash-at <point>` for the worker (development only).

**Documents** (step 14): the runbook (inviting users, sending by hand, what happens while something is down, a local run without WhatsApp or quota, new troubleshooting rows), the architecture (how a message is answered, and the rules that keep it correct), the README and the Meta notes.

**Commits** (branch `phase-1`, local, not pushed; `main` is unchanged at `1ad1056`):

| Commit | Content |
|---|---|
| `19fcc00` | Step 1: the plan, the model from `AGENT_MODEL` |
| `5130904` | Step 2: chat tables and plain-SQL repos |
| `a2399bf` | Steps 3 and 4: the webhook saves every message and status, item by item |
| `31c25ac` | Step 5: scripts to invite users and post signed test webhooks |
| `d815f55` | Step 6: one reply function with clean-up, and a fake model |
| `2b697ab` | Step 7: shared model-call limiter in Postgres |
| `10cb595` | D2: serve invited numbers only |
| `9e9e0b8` | Step 8: WhatsApp send outcomes, read mark with typing, dry run |
| `911578d` | Step 9: outbound protocol |
| `724bd04` | Step 10: chat worker |
| `f364cf9` | Step 11: one chat turn |
| `531743b` | Step 12: jobs loop, worker process, admin send through the worker |
| `3a944bf` | Step 13: crash recovery and end-to-end tests |
| `1c4c93f` | Step 14: documents |
| `666de17` | Step 16: this report |

Only the last commit's state was tested as a whole (447 tests); the commits were split by file.

## 3. Tests

| | After Phase 0 | After Phase 1 |
|---|---|---|
| Tests | 214 | 447 |
| Database tests | migration runner, pool, table rule | also: saving webhooks, the limiter, the send protocol, the turn, the worker loop, the listener, jobs, crash recovery |
| Crash tests across processes | none | 4 crash points, "the PC was off", and the whole path from a signed webhook to a delivered reply |

Every test listed in section 6 of the plan exists in some form, except D10's "one notice a day", which D2 removed. The tests for D2 check that an uninvited or blocked number leaves no rows at all.

## 4. Changes against the plan

| Change | Size | Why |
|---|---|---|
| **D2: only invited numbers are served.** No "private test" notice, no `users` row for unknown numbers, no `unknown_contact` event; gate G4 reworded | Small | Your decision on 8 December: chats handled by hand on the same number must not be touched |
| D1: the language evals use the rule checks only, without the LLM judge | Minor | Your decision on 8 December |
| G3 run in a short form (about 3 minutes down, one message) | Minor | You accepted it; the "sorry for the delay" note (15 minutes or more) was therefore not seen live, only in tests |
| Fixed texts ("couldn't reply", "limit reached", "text only") are sent but not kept in the history the model sees | Minor | The model should not believe it said them |
| A user whose reply could not be sent (no connection) waits: new messages are answered only after it | Minor | Keeps the answers in order |
| Housekeeping does not delete unknown users | Minor | Under D2 there are none |
| `generate_reply` takes the whole turn note instead of `model` and `extra_hints` | Minor | The worker builds the note (language hints, delay, quoted message) in one place |
| A send's outcome is a return value (`Accepted`, `NotSent`, `Rejected`, `Doubtful`), not an exception | Minor | Every caller must handle every case |
| The worker loads only the Gemini client, not every provider's SDK | Minor | A restart takes under 1 second instead of about 5 |
| The read mark and typing indicator are sent while Gemini works, not before | Minor | Found in the first live chat; saves 1 to 3 seconds a reply |
| Steps 3 and 4 were one commit; the step 1 to 7 commits were split by file, and only the last one was tested on its own | Minor | They share the webhook route |
| Two baseline eval conversations were resumed after step 6 | Minor | They had hit Gemini 503 errors; the resumed ones ran with the new reply clean-up |
| Finished on 8 December instead of 21 December | None | |

## 5. What the live tests showed

- **Gemini overloads happen.** On 8 December between 7:58 and 8:02 PM, `gemini-3.5-flash-lite` answered most calls with 503 "high demand", for us and for the evals. The three tries inside a turn are only 2 and 4 seconds apart, so three of your messages got "couldn't reply". During the later tests the same errors were absorbed by the retries, and you saw nothing.
- **Reply time** (from your message to the reply on the phone): about 10 to 21 seconds when nothing crashed. Gemini itself took 3 to 11 seconds a call (10 calls); the rest is Meta's delivery (2 to 4 seconds) and the 2.5 seconds of quiet the worker waits for.
- **Meta sends both the phone number and the BSUID** for a normal user (no username). Both are stored. The read mark with the typing indicator works on Graph API v22.0.
- **Model calls on 8 December:** 23 for chat (10 answered, 12 failed with 503 or network errors, 1 left by the killed worker) and about 200 for the gate evals. Well under the 500 a day.

## 6. Open items

| Item | Who | When |
|---|---|---|
| Merge `phase-1` into `main` | You decide | Before Phase 2 |
| Check the Gujarati and Hindi fixed texts (plan section 3.8; `private_test` is no longer used) | You | Any time |
| Payment method on the WhatsApp account | You | Before Phase 4 |

## 7. Findings for later phases

**Phase 2**
- **Wait longer when Gemini is overloaded.** Recommended: on a 503, timeout or network error, keep the messages open and try the turn again after 30 seconds and then 90 seconds, sending the "couldn't reply" text only if the third turn fails too. Users would wait up to about two minutes during a spike, but would usually get a real answer. Not built in Phase 1, because it changes the plan's behaviour.
- **First call after a start is slow** (10.5 seconds against 3 to 6 after). Worth watching once the prompt grows with memory.
- The history is the last 20 messages; Phase 2 replaces it with a token budget, sessions and summaries, as planned.

- **One eval reply came in Urdu script** (`switch-english-to-hindi`: the user switched to Devanagari, and Gemini answered in Urdu script). The check failed it, but only as "no letters", because `detect_script` does not recognise Arabic script at all. It is one reply in 129, but a wrong script is the worst language error for these users. Phase 2: teach `detect_script` the Arabic script, and watch for it when the prompt changes.

**Phase 4**
- A user known only by their BSUID cannot be sent to yet (the send fails with "user has no phone"). None has been seen so far.

## 8. Phase 2 readiness

Phase 2 can start once you say "proceed". It begins with its detailed plan, `docs/phase_plans/phase_2.md`, which comes to you for approval before any code is written.
