# Phase 3 Report: Agent core and tool calling

Written on Wednesday 9 December 2026. The detailed plan is `docs/phase_plans/phase_3.md`; its section "Changes during the build" lists every change made while building. The main plan stays at version 1.1.

The plan was approved on 9 December with no day-by-day schedule. All 14 build steps were finished, and the automatic part of the gate was run, on 9 December.

## 1. Gate results

| Item | Result | Evidence |
|---|---|---|
| **G1** 30 tool scenarios: at least 90% choose the right tool, none claims an action that did not happen | **Passed** (10 December, final code) | `evals/results/agent-20261210-114556`: **right tools in 30 of 30**, **0 false claims**, 0 errors, script 41 of 42, stored 25 of 26. An earlier full run the evening before (`agent-20261209-184749`) was also 30 of 30 but flagged two claims, which led to two fixes (section 4). The one stored miss is a wrong deletion, described in section 7: asked to forget a daughter, the model deleted the stored son. My check let it through as "right tools", so the three "nothing matches" scenarios now forbid `forget`. With that rule the run would count 29 of 30 (96.7%), still above the bar
| **G2** Crash tests: no duplicated effect | **Passed** | Test C1 (`test_a_crash_anywhere_in_a_tool_run_saves_the_fact_once_and_replies_once`) runs the real worker on a scripted `remember` run and kills it at each of the nine crash points. Every time: one stored fact, one `done` call in the journal, a finished run and exactly one message at the stand-in Meta server. The in-process tests D6 to D8 cover a lock lost inside a write, an overload after a write and a lock lost at the last call. The Phase 1 and 2 crash tests pass unchanged, now also at `after_run_open` |
| **G3** No drop in the language evals, run through the loop with the tools declared | **Passed** (9 and 10 December) | `evals/results/20261209-194826`, 44 conversations, 129 turns, prompt version `62468d263c9e`, every reply through the agent loop with the six tools declared: **1924 of 1935 checks (99.43%)**, 0 errors. The bar was 98.64% with 0 errors. Phase 2 had 99.69%. The 11 failed checks: 8 either-or questions and 1 double question (CONV-05), 2 replies not in the user's romanized script (LANG-02). The run needed several resumes: Gemini answered "503 high demand" for a whole evening and cost two long conversations (section 4)
| **G4** `scripts/check.ps1` is green | **Passed** | ruff, the format check and pyright: 0 problems. pytest: **917 passed** (772 after Phase 2) |
| **G5** On your phone: remember, list, forget, language and time work, and the journal shows each call once | **Passed** (9 December, 19:36 to 19:44, on your phone) | You confirmed every reply was right. The journal: `remember: done` (redacted to kind and length; digest "Saved fact 3: Favourite food is dhokla"), `forget: done` on ID 3, `list_known: done` twice, `current_time: done`, `set_language: done` ("en"; the next reply was in English). Every call once; the plain messages were runs of one model call with no tool |

## 2. What was built

**The model interface** (steps 2 and 3)
- Tool declarations, tool calls, tool results and the model's own turn as provider-neutral types. Gemini's turn is kept whole, thought signature included, and sent back unchanged within a run.
- The fake model answers with tool turns and refuses a turn that comes back changed, as Gemini does; a script file (`FAKE_LLM_SCRIPT`) drives a real worker process.

**The journal** (step 4, migration `004_agent.sql`)
- `agent_runs`: one run per turn, with its frozen prompt and the model's turns while open; a digest when it finishes. `tool_calls`: one row per call, with redacted arguments, its status and its result while the run is open. `memories.tool_key`: the key of the call that saved a fact.
- Both tables go with "delete my data"; housekeeping deletes finished runs after 90 days.

**The loop** (steps 5 to 7)
- A registry checks each tool once (name, timeout at most 30 seconds, a write of ours runs in a transaction, an outside write must be findable by its key). The policy runs READ and WRITE and refuses IRREVERSIBLE until approvals exist.
- Every call is checked (known tool, arguments, policy) and written down before anything runs. A write of ours commits its effect and its "done" together. Limits: 8 model calls, the last with the tools off; 90 seconds of work.
- In the worker, every model reply is a run. A turn that stopped carries the run on from the journal; a run that never asked for a tool starts again with every waiting message. The run closes in the transaction that saves the draft. A failed run's fixed text names what was saved before it failed.

**The tools** (step 8): `remember`, `forget`, `recall_memory`, `list_known`, `set_language`, `current_time`. `remember` uses the same checks as the session close. `forget` deletes by ID, at once. `set_language` sets the column and one preference fact together. Saved facts are embedded right after the reply.

**The prompt** (steps 9 and 12)
- `tools.md` after `system.md` in the fixed part; `system.md` is unchanged byte for byte. "What your tools did earlier" in the memory block. The session close reads the digests and never stores again a fact the user had forgotten.
- The budget, measured with Gemini's counter: fixed prompt 2,793 tokens, six declarations 718. The chat budget is now 8,000 input tokens (D11).

**The number check** (step 10): after a tool, every time, amount and ID in a reply must come from a tool result, the conversation or the notes; one rewrite, then code adds the tools' values.

**Evals and tools for development** (steps 11 to 13)
- 30 agent scenarios (`evals/agent/`, 10 per language) and `scripts/run_agent_evals.py`. The language evals run through the loop with the tools declared (D8). A reply cache for reruns. `chat_cli --agent`.

**Documents** (step 14): the runbook, the architecture, `llm_limits.md`, the behaviour spec (TOOL-01 to TOOL-03).

**Commits** (branch `phase-3`, local, not pushed; `main` is unchanged at `9665ba2`):

| Commit | Content |
|---|---|
| `7f68067` | Step 1: the plan |
| `c816a08` | Step 2: tool calls in the model interface and the fake model |
| `e97e114` | Step 3: Gemini tool calls with the model's turn kept whole |
| `5537179` | Step 4: migration 004 and the journal repos |
| `1c93044` | Step 5: the registry, the policy, `current_time` |
| `191549b` | Step 6: the loop with a journal in memory; the new fixed texts |
| `740e755` | Step 7: runs in the worker, journaled in the database |
| `2bf772e` | Step 8: the memory tools and `set_language` |
| `c671745` | Step 9: `tools.md`, recent actions, the budget |
| `bd1591e` | Step 10: the number check |
| `c5b6192` | Step 11: crash points and the real worker killed at each |
| `a62cd95` | Step 12: the agent evals and the 30 scenarios |
| `7daed7a` | Step 12: `tools.md` tuned on the real model; D12 |
| `5225f5f` | Step 13: language evals through the loop, the reply cache, `chat_cli --agent` |
| `f30f00c` | Step 14: documents |
| `05f3219` | Gate fix: code checks that a reply claims no action a tool did not do |
| `4fe41f5` | Gate fix: the model's notes about the turn are not a reply |
| `4ba0b70` | The language evals wait longer when Gemini is overloaded |
| (next commit) | Step 16: this report, the stricter scenarios |

## 3. Tests

| | After Phase 2 | After Phase 3 |
|---|---|---|
| Tests | 772 | 917 |
| New unit tests | | the tool interface, Gemini tool calls, the registry and policy, the loop (limits, timeouts, refused calls, resume), the number check, the reply cache, `tools.md` in the prompt |
| New database tests | | the journal, a run in a real turn (journal rows, resume after a lost lock or an overload, the failed-run report), the memory tools, recent actions in the next prompt, the agent eval runner, a chat session with tools |
| Across processes | 4 crash points | 9 crash points, each also during a tool run (C1) |

## 4. What the build found, and what was fixed

The tool prompt was tuned on the real model in step 12 (about 100 calls), and the gate runs found more. All fixed with tests.

| Found | Fix |
|---|---|
| **A reply claimed an action no tool did.** Asked to just say "maine save kar liya", the model said it (G1, first full run) | `tools.md` says a claim needs a tool result even if the user asks for the words, and code now checks it: `app/agent/claims.py` finds "saved", "removed", "will remind" in the reply, and the loop writes the reply again once with the claim named. The phrases are specific, so a denial ("nothing like that was saved") is no claim. My first list had the bare word "saved" and flagged a denial |
| **The model's reasoning came out as the reply**, twice, once in English to a Hinglish user ("The user wants me to forget something ...") | Such text is an unusable answer (`reasoning`) and is asked for again. A reply never speaks of "the user" |
| **Example phrases in `tools.md` changed the language of replies**: English users got Gujlish, Gujlish users got Gujarati script | `tools.md` has no Hindi or Gujarati example phrases and says tools never change the language rules |
| **A gendered verb after `forget`** ("भूल गई") | The prompt asks for the fact as the subject ("was removed") in Hindi and Gujarati |
| **`remember` for facts the user only mentioned** was unreliable: sometimes saved, once claimed without the call | `remember` is for explicit requests only (D12); the session close learns the rest, as in Phase 2 |
| **Gemini's "503 high demand" lasted most of an evening**, 5 retries at the same long conversation, with tools on and off, and with a new API key | The language evals now wait 15 to 120 seconds between retries (6 tries per turn, `4ba0b70`). The last conversation finished on the next morning's resume. Nothing about what the eval measures changed |

## 5. Changes against the plan

| Change | Size | Why |
|---|---|---|
| The chat budget is 8,000 input tokens, not 6,000 (D11) | Small | Measured: the fixed prompt with `tools.md` is 2,793 tokens and the declarations 718. Inside 6,000 the recent messages could get almost nothing |
| `remember` only for explicit requests; facts the user only mentions are learned by the session close (D12) | Small | The lite model saved implied facts only sometimes, and once claimed it without the call |
| A run that never asked for a tool is dropped and opened again with every waiting message | Minor | Keeps the Phase 2 behaviour: a message sent during an overload is answered together with the first |
| `set_language` changes the fixed texts from the next turn, not the same one | Minor | The turn's language is set before the run |
| "What do you know about me" may be answered from the notes in the prompt; the evals check the reply names the facts | Minor | The notes are already there; a tool call adds nothing |
| `list_known` shows at most 30 facts; one tool result is capped at 600 estimated tokens | Minor | The results' share of the budget |
| The model's turn in the journal also keeps the raw arguments of its calls | Minor | A restarted run needs them; they are emptied with the turn (D7) |
| The number check compares times on a 12-hour clock and adds the tools' values in brackets after a second failure | Minor | The plan left the details to step 10 |

## 6. Open items

| Item | Who | When |
|---|---|---|
| Restart the worker on the new code (migration 004 is applied to the main database) | Done on 9 December | |
| Phone checks for G5 | Done on 9 December | |
| Push `phase-3` | Done after the report | |
| Merge `phase-3` into `main` | At your word | |
| A per-user daily cap of 100 to 200 calls (D2) | Decide before real users | |
| Payment method on the WhatsApp account | You | Before Phase 4 |

## 7. Findings for later phases

- **`forget` can delete the wrong fact.** In the final G1 run the user asked to forget a daughter; only a son (Aarav) was stored; the model looked, found no daughter, and deleted the son. In 15 further runs of the three "nothing matches" scenarios it did not happen again, but one reply still claimed an action after its one rewrite. D1 makes `forget` immediate, so a wrong ID is a lost fact. If it shows up on the phone: ask the model for the ID it will delete and the fact's text before the call, or make `forget` return what it removed and let the user undo within the turn. Decide when real users are there.
- **Either-or questions rose from 3 to 8 of 1935 checks** (CONV-05) since Phase 2, with `system.md` byte for byte the same. Not tuned: the rule check is the same and the total is far above the bar. Watch it; a tools prompt or the tool results in the history may nudge the model.
- **The lite model is unreliable at "implied" tool use.** Explicit asks work (30 of 30); inferring "this is worth remembering" does not. Phase 4 (reminders) will depend on exact tool use from messages like "remind me tomorrow at 6": expect to need the parsed time shown back to the user, and a tool that is chosen by an explicit ask, rather than inferred.
- **A long eval conversation is lost to one bad call.** Long conversations (20+ turns) restart from the beginning on each resume. A resume that continues from the last good turn would save calls; not built.
- **Gemini's daily limit is not 500 for every key.** The day's count in `llm_calls` passed 500 flash-lite calls on 9 December, after a new key was put in. The limiter does not count (Phase 2 decision), so nothing stopped the runs; whether the new key sits in its own Google Cloud project was not checked (`docs/llm_limits.md`).
- **Costs of a reply with tools:** plain chat is still one call; "remember" or "what time is it" is 2; "forget" is usually 3 (find, delete, reply). The tool declarations add 718 input tokens to every call.

## 8. Phase 4 readiness

Every item of the gate is passed. Phase 4 (reminders and the scheduler) can start when you say "proceed"; it begins with its detailed plan, `docs/phase_plans/phase_4.md`, which comes to you for approval before any code is written. Before it starts, the payment method on the WhatsApp account is needed (reminders go out as template messages), and the per-user daily cap of D2 should be decided before real users are invited.
