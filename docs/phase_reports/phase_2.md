# Phase 2 Report: Sessions and long-term memory

Written on Wednesday 9 December 2026. The detailed plan is `docs/phase_plans/phase_2.md`; its section 9 lists every change made during the build. The main plan stays at version 1.1.

Phase 2 was planned for 9 to 16 December. The building was finished, and the automatic part of the gate was run, on 9 December.

## 1. Gate results

| Item | Result | Evidence |
|---|---|---|
| **G1** Facts told today are recalled in a new session after a full restart | **Passed** (9 December, on your phone) | Test C1: facts are learned and the session closed in one process, then a newly started worker process answers with them. On your phone: three messages in Gujarati, Hindi and English (12:18 to 12:34 PM); the session was closed at 12:36 PM with a summary and the facts `Lives in જામનગર` and `Works as a civil engineer`; the API and the worker were restarted at 12:41 PM; in a new session the three questions were answered correctly. The dish ("Likes पनीर बटर मसाला") came back from the summary, not from a stored fact: my own check had dropped that fact (section 4, fixed in `bfeebaf`) |
| **G2** The prompt stays under budget in a 200-message conversation | **Passed** | Test D8 (`test_a_200_message_conversation_stays_inside_the_budget`). The largest real input of any chat or eval call on the gate day (`llm_calls` of the last 30 hours, covering both quota days of the gate): 3,300 tokens, against the budget of 6,000. The largest call from your phone: 2,854 |
| **G3** "Delete my data" leaves no rows for that user | **Passed** (9 December, on your phone) | Test D15 gives a user a row in every table that refers to users (read from the database catalogue), sends DELETE MY DATA and YES, and finds no row left in any of them. On your own number at 1:25 PM: before, 39 messages, 22 replies, 22 events, 3 sessions, 2 facts, 1 conversation and 38 `llm_calls`; after, 0 rows in every table that refers to users, and no user row. The marker is one row of two 64-character hashes, with no number. Two messages sent afterwards ("main kidhar rehta hu?", "hii") got no reply and left no row. `llm_calls` kept its counters without the user ID. The number was invited again with `--force` |
| **G4** `scripts/check.ps1` is green | **Passed** | ruff, the format check and pyright: 0 problems. pytest: **772 passed** (447 after Phase 1) |
| **G5** No drop in the language evals | **Passed** | `evals/results/20261209-104611`, 44 conversations, 129 turns, prompt version `bd8307b5da61`: **1929 of 1935 checks (99.69%)**, 0 errors. The bar was 98.64% (the Phase 1 baseline of 99.64% minus one point) with 0 errors. The 6 failed checks: 3 times an either-or question (CONV-05), 2 times a romanized reply that was not romanized (LANG-02), once an AI-ism (CONV-03). The run was done in two parts on 9 December because Gemini's daily limit ended the first part; the second part had two infrastructure faults (a 503 and a failed DNS lookup), each retried, none recorded as an error |
| **G6** The memory evals pass | **Passed** | `evals/results/memory-20261209-134135`, ten scenarios, final code, 0 scenarios with an error: **recall 29 of 31 (93.5%)** against the bar of 90%; **absent 37 of 37**; **script 37 of 37** against 95%. The two misses are named in section 7. Two earlier runs the same day found the faults of section 4 |
| **G7** An overload gives "couldn't reply" only after five failed tries | **Passed** | Test D19: two failed turns wait 30 and 90 seconds and send nothing; a success on the third gives one reply; five failed tries give one "couldn't reply" |

## 2. What was built

**Sessions** (step 7)
- A gap of 45 minutes between a user's messages starts a new session. The worker gives messages their session inside the turn, so every session write is under the user's lock.
- A due session is found by the worker's claim query, after the user has been quiet for 2 minutes; a waiting message always comes first.

**The prompt** (steps 5, 8 and 9)
- A local token estimate, checked against Gemini's own counts on 292 texts. A chat call has a budget of 6,000 input tokens.
- A "what you remember" block before "THIS TURN": profile facts, facts that may matter now, the previous session's summary with how long ago it was, and the running notes of a long session. The tuned `system.md` is unchanged.
- A long session is folded into running notes after the reply (at most 180 words), so the prompt keeps the newest messages as written.

**Session close** (step 10)
- Two calls at the same time: a summary that sees both sides, and a fact extractor that sees only what the user wrote, each message with its own date ("kal" becomes the right date).
- Code checks every fact: no long numbers, written as an English note (from the gate, section 4), no fact it was not shown, no duplicates, at most 8 new and 300 per user. A fact is added or replaced, never deleted.
- One fenced transaction saves the summary, the facts and the close. A failed close is tried again after 2 and 10 minutes; the third failure closes the session without a summary. A used-up day waits for the reset.
- `scripts/memory.py --show` lists what is remembered about a user; `--close-now` closes the open session without waiting 45 minutes.

**Embeddings and recall** (step 11)
- `gemini-embedding-001` at 768 dimensions. New and changed facts are embedded in one request right after the close; housekeeping embeds whatever is missing.
- A reply gets every profile fact, and all other facts while they fit. Beyond that, the 8 closest to the message above a similarity of 0.60 (measured on real embeddings), or a search by words if the embedding call fails or takes more than 4 seconds.

**Privacy** (steps 12 and 13)
- STOP, START, DELETE MY DATA and its YES are answered by code with fixed texts in Gujarati, Hindi and English; the model never sees them. A wish to stop or delete in other words gets a note for the model to name the exact command and never claim it was done.
- A deletion sends its last text first, then deletes the user and every row about them. A keyed hash of the number stays, so `add_user` refuses to invite that number again unless `--force`. The worker needs `DATA_HASH_KEY` for this; `scripts/init_env.py` creates it.
- Messages of closed sessions are deleted after 90 days; summaries and facts stay.

**From the Phase 1 report** (steps 2 and 3)
- An overloaded Gemini makes the turn run again after 30 and 90 seconds; "couldn't reply" comes only after five failed tries.
- Arabic script is recognised, and a reply in a script the user never used is asked for again.

**Evals and documents** (step 14)
- Ten memory scenarios (`evals/memory/`) and `scripts/run_memory_evals.py`. Each scenario runs through the real turn and close code in a throwaway schema of the test database, with days passing between sessions.
- The runbook, the architecture, `llm_limits.md`, the behaviour spec (MEM-01 to MEM-03) and the README.

**Commits** (branch `phase-2`, local, not pushed; `main` is unchanged at `d5d3d1d`):

| Commit | Content |
|---|---|
| `dd11818` | Step 1: the plan |
| `46e16de` | Step 2: Arabic script and the wrong-script guard |
| `c78ad79` | Step 3: the overload retry |
| `e89e158` | Fix: worker loops survive a connection that died in a query |
| `10d1610` | Step 4: JSON output and embeddings in the model interface |
| `c02af6a` | Step 5: the token estimate |
| `6c35729` | Step 6: migration 003 and its repos |
| `faba15d` | Plan notes on steps 4 to 6 |
| `4b277d5` | Step 7: sessions |
| `bc628db` | Step 8: the token budget and the memory block |
| `0bdb590` | Step 9: the fold |
| `81a7407` | Step 10: the session close |
| `d6b7adc` | Step 11: embeddings and recall |
| `abacd55` | Step 12: STOP, START and delete |
| `8bd5ae4` | Step 13: retention |
| `e9ceb0c` | Step 14: memory evals, the restart test, documents |
| `c945141` | Gate fix: long numbers in summaries, facts as English notes |
| `d1d732b` | Gate fix: after a new API key, the day's calls stop counting (replaced by `a63c62d`) |
| `e2f8868` | Gate fix: memory evals pause on the provider's daily limit; the moved-city check |
| `a63c62d` | Your decision: only Gemini's own refusal ends the day; the limiter stops counting daily calls |
| `bfeebaf` | Gate fix: a fact with a name in another script is kept when it starts in English |
| `ebbfae1` | The report draft |
| (next commit) | Step 16: this report, finished |

## 3. Tests

| | After Phase 1 | After Phase 2 |
|---|---|---|
| Tests | 447 | 772 |
| New database tests | | sessions, the context budget, the fold, the close and its failures, recall, two users, embeddings, the commands, deletion across every table, retention, the memory eval runner |
| Across processes | 4 crash points, the PC off, webhook to delivered reply | also: a new worker process remembers what an earlier one learned (C1) |

## 4. What the gate found, and what was fixed

The first full memory eval run (on the real model, 9 December) found two faults. Both are fixed in `c945141`, with tests, and the memory evals were run again afterwards.

| Found | Fix |
|---|---|
| **A summary kept an OTP and a card number** (`mem-otp-and-card`), although the summary prompt forbids it. Only facts were checked by code | Code now replaces every long number in a summary and in the running notes before they are saved, with the same rule as the fact check |
| **Facts were stored as the user's own words**: "मैं पूरी तरह शाकाहारी हूँ, मांस-मछली कुछ नहीं खाता" and "Hu Jamnagar ma rahu chhu", instead of English notes. The memory block calls the notes facts in English; a sentence in the first person reads like the user speaking | The prompt asks for a note about the user with two examples, and code drops a fact that is mostly in another script or speaks as the user ("I", "my", "hu", "maru", "mera" ...). On the two conversations, 4 of 4 real answers were then English notes ("Is vegetarian and does not eat meat or fish", "Lives in Jamnagar") |
| **A correct fact was dropped by my own check** (found by your G1 phone test): "Likes पनीर बटर मसाला" was thrown away as "not an English note", because the Hindi dish name made less than 30% of its letters Latin. The fact about the dish was never stored | The rule is now: a fact starts in English (names and things may be in any script) and does not speak as the user. On the same three messages the real model's three answers were all kept |

The same run also showed that the gate does not fit in one quota day when development used the day before: Gemini's day starts at 1:30 PM India time, so the Phase 1 gate on the evening of 8 December and the morning's runs shared one day, and the evals' share (70%) ran out. The runs were resumed after the reset. (That share, and the limiter's daily count, were removed later the same day, see section 5.)

## 5. Changes against the plan

| Change | Size | Why |
|---|---|---|
| A due session is found by the claim query instead of a `session_close` job (D2) | Minor | Approved with the plan |
| STOP has no confirmation step, and START exists (D6); the status `stopped`, the table `deleted_contacts`, the pending command as two columns | Minor | Approved with the plan |
| The limiter purposes `memory` and `embed`; retention deletes rows, not only their text | Minor | Approved with the plan |
| The overload retry (D8) and the wrong-script guard (D9) | Small | From the Phase 1 report; approved with the plan |
| The token estimate may be up to 2.3 times the real count for a single plain-English text (the plan said 1.6) | Minor | An English word is one token, a romanized Gujarati or Hindi word two or three; the rate must be safe for both. All texts together stay at 1.31 times |
| Utility calls use temperature 0 and the model's own thinking, not 0.2 and "low" | Minor | "Low" wrote a Gujarati name with Hindi vowel signs in 2 of 4 summaries; the default in none of 7 |
| The fact extractor sees each message with its own date and time | Minor | A session can pass midnight, and "kal" must count from the right day |
| A fact with digits in groups of 11 or more ("4111 1111 1111 1111") is dropped too, not only 6 digits in a row | Minor | Card and account numbers are written in groups |
| Code removes long numbers from summaries and running notes; a fact must be an English note | Minor | Found at the gate (section 4) |
| The limiter no longer counts the day's calls: only Gemini's own daily-limit refusal sends the limit message or pauses a close or an eval run. The daily shares per purpose are gone; the per-minute limit stays | Medium | Your decision on 9 December: a new API key must work at once. Cost: nothing keeps part of the day for chat |
| Command messages are stored with the type `command` and never shown to the model; YES confirms only as the one message of its turn; STOP wins if any message of the turn is STOP | Minor | Section 3.10 left these open |
| A plain invite leaves a stopped number stopped; `--force` makes it active | Minor | A user's STOP is not undone by accident |
| The memory evals run in a throwaway schema of the test database and move stored times back instead of waiting | Minor | The plan said "throwaway schema"; moving time is what makes days pass |
| The stand-in model's reply lists the notes its prompt carried | Minor | Makes C1 and a local dry run show what was remembered |
| The similarity floor is 0.60, measured on real embeddings | None | The plan left the number to step 11 |
| Finished on 9 December instead of 16 December | None | |

## 6. Open items

| Item | Who | When |
|---|---|---|
| Phone checks for G1 and G3 | Done on 9 December | |
| Merge `phase-2` into `main` and push | Done at your word, after the report | |
| Payment method on the WhatsApp account | You | Before Phase 4 |

## 7. Findings for later phases

- **Recall misses (2 of 31):** (1) `mem-hinglish-job-plan`: the user said they plan to learn automation; in a later session the bot asked a clarifying question instead of bringing the plan up (CONV-11 makes it ask when a message is open). The fact was stored. (2) `mem-moved-city`: the facts were right ("Lives in Surat", "Works as a teacher at a school in Surat"; the old city Rajkot is gone), but to "what is there to do in my city this weekend?" the bot answered with the Tapi riverfront without naming Surat. It used the memory correctly; the check wanted the word. Neither is a code fault; both are things to watch in Phase 3, where answers get longer and use tools.
- **Gemini's free daily limit belongs to the Google Cloud project.** A new key in the same project gives no new calls; one from another project does, at once, since the limiter stopped counting (section 5).
- **The limiter no longer keeps part of the day for chat.** A long eval run can use the day before the users do. Run the gate evals when no one is chatting, or put a daily share back if Phase 3 makes chat calls more costly.
- **Gemini answers "503 high demand" in bursts** (again on 9 December, also on the close of a session). The retry of Phase 2 and the waits of the close cover it; no user message was lost.
- **A close that times out is tried again** (seen once in the memory evals, then fine). The three tries with waits of 2 and 10 minutes handle it.
- **A fact that is a name in another script, for example a Hindi dish, was rejected by a check of mine until the phone test found it.** Checks on what the model writes need a test with real model answers in every script, not only with answers I invent; the memory evals now cover Gujarati and Hindi names, but not yet a Hindi or Gujarati dish or hobby.
- **The PC pausing delays timers:** the waits of two background eval runs did not end at the planned time after a pause, and were started by hand. For a gate, start the runs by hand.

## 8. Phase 3 readiness

Phase 3 can start when you say "proceed"; every item of the gate is passed. It begins with its detailed plan, `docs/phase_plans/phase_3.md`, which comes to you for approval before any code is written.
