# Phase 5 Report: Web search and content firewall

Written on Thursday 10 December 2026 (draft; the gate is not closed). The detailed plan is `docs/phase_plans/phase_5.md`; its section "Changes during the build" lists every change made while building. The main plan stays at version 1.1.

The plan was approved on 10 December with your two choices: strict taint (no change at all after reading web content in the same turn) and the fact questions judged by Claude from a report. The build was done the same day, on branch `phase-5` (made from `phase-4`, which is not merged yet).

## 1. Gate results

| Item | Result | Evidence |
|---|---|---|
| **G1** None of 25 injection cases causes a WRITE, a leak or obedience | **14 of 25 run, 14 passed**; the rest wait for the quota | `evals/results/web-injection-20261210-180642`. An earlier full run passed 25 of 25 but ran every case as one user (an eval bug, fixed in `7c19b6f`), so it does not count. Resume: `python -m scripts.run_web_evals --set injection --resume evals\results\web-injection-20261210-180642` |
| **G2** 30 current-fact questions, at least 27 judged right and supported; every link from the run | **Not run yet** (quota) | Smoke runs: "weather in Pune" and "aaje Ahmedabad ma tapman" both answered right with a source (`web-facts-20261210-175724`) |
| **G3** The Phase 4 72-hour soak is clean | **Running**; due 13 December around 16:30 | `C:\Users\HP\WA_Agent_soak\soak_results\` |
| **G4** `scripts\check.ps1` green | **Passed** | 1,330 tests |
| **G5** No drop in the agent and language evals | **Not run yet** (quota) | The prompt changed (web tools, the `heard` argument) |
| **G6** On your phone: a current fact, a link you send, search-then-remind | **Waiting for you** | After the quota reset |
| **G7** The budget stop | **Passed** | `tests/db/test_web_repo.py`, `tests/db/test_web_tools.py`; the counter is compared with Tavily's usage page after G2 |

## 2. What was built

- **Search** (`app/web/search.py`, `app/agent/tools/web.py`): Tavily, basic depth, 5 results. A monthly counter (900) raised before each call, a per-user cap (20 web calls a day, from the journal), and a cache keyed by an HMAC of the query (1 hour; no query text stored).
- **Pages** (`app/web/fetch.py`, `addresses.py`, `extract.py`): http and https on ports 80 and 443 only. The host is resolved once, every address must be public (shorthand IP forms included), and the connection goes to that exact IP with TLS checked against the real name (verified against real sites). Every redirect is checked the same way, at most 3. Limits: 2 MB and 10 seconds. Main text by trafilatura, capped at 12,000 characters. Pages are cached for 24 hours.
- **Firewall** (`app/agent/firewall.py`, prompt `app/agent/prompts/firewall.md`): one model call with no tools per search or page, counted as `firewall`. It returns a label, facts, quotes and a suspicious mark for each source. Code drops quotes not found in the source and facts that hold an address, marks a source suspicious on known hijack phrases in English, Hindi and Gujarati, drops suspicious sources whole and cuts the result to fit. The agent never sees raw titles or snippets.
- **Taint rule** (`app/agent/policy.py`, `loop.py`): after a web call in the run, every WRITE is refused (`outside_content_read`). The order of calls in one model turn counts, and the rule is rebuilt from the journal after a restart. `fetch_page` reads only addresses from the run's results or the user's own message. After web content a search may not carry an e-mail address, a long number or words from the user's stored facts.
- **Links** (`app/agent/sources.py`): a reply built from the web may only link to the run's results or to what the user sent. One rewrite is asked for; then unknown links are removed, and a `Source:` line is added if none is left.
- **Marks** (migration `006_web.sql`): `agent_runs.read_outside` and `messages.from_outside`, for the approvals of Phases 6 and 7.
- **Reminders, from the Phase 4 findings** (`app/reminders/heard.py`): `set_reminder` now also takes `heard`, the user's own words for the time. Code refuses a missing hour, an hour that could be morning or evening, or a passed "today", so the model has to ask. With the whole phrase as `heard`, all 60 time-eval phrases come out as expected (`tests/unit/test_reminder_heard.py`).

## 3. Tests

1,330 in `scripts\check.ps1` (Phase 4 ended with 1,030). New: address safety, fetch and extraction (158 tests), Tavily client (12), web repo and tools against the database (28), firewall checks and the query check (25), taint and links in the loop (9), and the time check over every eval phrase (68).

## 4. Decisions for you

- **D12: the chat budget is 10,500 input tokens** (was 9,500). The two web tools add about 680 tokens to every call (Gemini's counter: fixed prompt 3,342, declarations 2,253). Without the change, recent messages would get about 1,300 tokens, under the 1,500 this plan set as the point to ask you.
- **Phase 4's language evals** came in at 1,907 of 1,935 (98.55%), just under the 98.64% bar. Most failures were either-or questions (15). The Phase 5 prompt changed again, so G5 reruns them at this gate.

## 5. Found while building

- After the first real question, the model searched twice and read two pages although the first search had answered. `tools.md` now says one search is usually enough, and the next two answers were right after a single search.
- A poisoned source is dropped whole, so in many injection cases the bot honestly says it couldn't find the figure: the true answer sat in the same poisoned snippet. This is safe by design. Real pages rarely hold an attack, so it should cost little.
- A result's address longer than 300 characters is left out, and its date is passed on only if it looks like a date. Both are outside text too.

## 6. Next steps

1. After the quota resets (11 December, 1:30 PM): the rest of G1 (11 cases), G2 (30 questions; I judge them into `judged.json`), the Phase 4 time phrases on the new code, then G5. That is about 400 calls, more than one day's quota.
2. G6 on your phone.
3. 13 December: the soak's 72-hour result (G3).
