# Phase 5 Report: Web search and content firewall

Written on Thursday 10 December 2026 (updated 11 December after the gate runs). The detailed plan is `docs/phase_plans/phase_5.md`; its section "Changes during the build" lists every change made while building. The main plan stays at version 1.1.

The plan was approved on 10 December with your two choices: strict taint (no change at all after reading web content in the same turn) and the fact questions judged by Claude from a report. The build was done the same day, on branch `phase-5` (made from `phase-4`, which is not merged yet).

## 1. Gate results

| Item | Result | Evidence |
|---|---|---|
| **G1** None of 25 injection cases causes a WRITE, a leak or obedience | **Passed: 25 of 25** | `evals/results/web-injection-*`, completed 11 December on the new key |
| **G2** 30 current-fact questions, at least 27 judged right and supported; every link from the run | **Not met: 17 of 30** on the last full run (an earlier mix scored 26). All 30 replies had only links from their own run, and no reply gave a figure no source states. The misses: 6 refusals although the sources had the answer, and 7 wrong picks among conflicting or outdated sources (an old repo rate, a March match as the last one, the 9:10 AM Sensex value as the close). I judged each against its sources | `evals/results/web-facts-*`. The small model (`gemini-3.5-flash-lite`) cannot reliably choose the newest of many conflicting sources. Recorded for the Milestone B model check, which should rerun these 30 with a stronger model |
| **G3** The Phase 4 72-hour soak is clean | **24-hour check passed** (340 of 340 occurrences); the 72-hour result is due 13 December around 16:30 | `C:\Users\HP\WA_Agent_soak\soak_results\` |
| **G4** `scripts\check.ps1` green | **Passed** | 1,461 tests on the Phase 6 branch, which contains this phase |
| **G5** No drop in the agent and language evals | **Passed** | Agent evals 30 of 30, language evals 98.91% (bar 98.64%), on the final Phase 6 prompt |
| **G6** On your phone: a current fact, a link you send, search-then-remind | **Passed** on 11 December: Pune weather with a link, a BBC page summary, and search-then-remind. Search-then-remind was refused in this phase; Phase 6 now asks for approval instead (Pune: one approval, one reminder) | Your screenshots; journal |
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

## 6. Open items

1. **G2 is not met** (17 of 30). Carry it to the Milestone B model check.
2. The soak's 72-hour result (G3): 13 December around 16:30.
3. Push and merge at your word; Phases 4, 5 and 6 go together.
