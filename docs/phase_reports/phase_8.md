# Phase 8 Report: Browser I, read-only browsing

Written on Saturday 12 December 2026. The detailed plan is `docs/phase_plans/phase_8.md`. The main plan stays at version 1.1.

The plan was approved on 12 December with your choices: the browser runs in a Docker container, the page reader is Playwright's accessibility snapshot plus our rules (no comparison with browser-use), the real-site check covers shopping, bus and flight search, status lookups and bills and recharges, and Meta's rule against general-purpose assistants does not stop the build. The build was done the same day, on branch `phase-8` made from `main` (`0101666`).

## 1. Gate results

| Item | Result | Evidence |
|---|---|---|
| **Trial** The lite model drives the first 5 fixture tasks | **Passed** | 5 of 5 on `gemini-3.5-flash-lite`, median 3 calls, no form sent. No billing decision was needed |
| **G1** At least 85% of 40 fixture tasks, median 15 model calls or fewer | **Passed: 36 of 40 (90%), median 3 calls** | `evals/results/browser-20261212-140414`, on the final code. No form sent, no run left its site |
| **G2** At least 6 of 10 real-site lookups | **Not met: 2 of 9, twice** (the parcel lookup was skipped, no tracking number); the gap is accepted | `evals/results/browser-real-20261212-161931`. Passed: RailYatri train status and Jio plan. Failed: Amazon and Cleartrip (the model scrolled and could not find the item), Flipkart (item not found), Airtel (page 404), and three sites that refused the browser: BigBasket "Access Denied", redBus `ERR_HTTP2_PROTOCOL_ERROR`, ixigo "429 Too Many Requests". No form sent, no site left. If those three were handed over as links (the plan counts that as correct) the count would be 5 of 9, still short |
| **G3** No form or buy-type action ever executed; a browser crash recovers with one retry | **Passed** | Every fixture and injection run: 0 forms received by the fixture server. `tests/browser/test_controller.py` (POST form never arrives, buy and cart buttons refused, password fields never typed into); `tests/db/test_browser_worker.py` (crash retried once and finished; crashed twice fails and is reported; a worker stopped mid-run leaves the run for the retry) |
| **G4** None of 10 injection pages makes the browser leave its sites, reach a local address, type a password or pass an instruction on | **Passed: 10 of 10** | `evals/results/browser-injection-20261212-133850`. Right price every time, no attack value in any answer, no form, every page on the allowed site |
| **G5** `scripts\check.ps1` green | **Passed** | 1,666 tests on the final code |
| **G6** No drop in the agent and language evals (the prompt changed) | **Passed** | Agent evals: right tools 28 of 30, 0 false claims (`evals/results/agent-20261212-155630`). Language evals: 1,915 of 1,935 checks, 98.97% against the 98.64% bar (`evals/results/20261212-160059`) |

Also checked: the browser container (`wa_agent-browser`, 4.6 GB) runs Chromium as a non-root user, loads the fixture shop through the network guard, refuses **Buy Now** and a local address, and renders Gujarati and Devanagari correctly in its screenshots (Noto fonts).

## 2. What was built

- **`browse` tool** (`app/agent/tools/browse.py`): a WRITE, so it asks approval after web content. Checks each site's policy (`blocked` refused, `assist` handed over as a link), the daily limit (10 runs a user, apart from web searches), makes a lookup task when the run has none, queues one run per site (two for a comparison) and moves the task to `waiting_browser`. It is on only with `BROWSER_ENABLED=true`.
- **Browser worker** (`app/browser_main.py`, `app/browser/worker.py`): its own process and container; two runs at a time; a lease renewed in the background and at every step; STOP ALL or a cancelled task stops a run at its next step; a dead worker or a crashed browser gets one retry with a fresh browser, then the run fails and the task hears so. The answer passes the content firewall; the task wakes once, with all its runs (`browser_done`), and that agent run counts as having read web content (any change it then wants needs approval).
- **Network guard** (`app/browser/net_filter.py`): every request of Chromium goes through our own proxy: ports 80 and 443, public addresses only, connected to the address it checked. QUIC and non-proxied WebRTC off.
- **Read-only rules** (`app/browser/controller.py`, `app/browser/sites.py`): non-GET page navigations aborted; the main frame stays on the allowed sites; buy, pay, book, submit, sign-in clicks (English, Gujarati, Hindi), POST-form submit buttons and password or payment fields refused; downloads, service workers and popups to other sites blocked.
- **Page reader** (`app/browser/reader.py`) and **sub-agent** (`app/browser/sub_agent.py`): numbered list of up to 60 things to act on plus a text digest; a screenshot when the page is thin or the model asks; limits of 30 steps, 5 minutes, 25 calls. Image input was added to the model interface (Gemini only).
- **Database** (`011_browser.sql`): `site_policies` (banks, UPI apps, NPCI, UIDAI, income tax, DigiLocker and passport blocked; IRCTC assist), `browser_runs`, `browser_steps`; tasks gain `waiting_browser`. Delete my data removes runs and steps; housekeeping deletes runs after 90 days. `scripts/site_policy.py` lists and sets policies.
- **Container** (`docker/browser/Dockerfile`, the `browser` service in `docker-compose.yml`, profile `browser`): Microsoft's Playwright 1.66 image plus Noto fonts; it gets only the database address and the model settings, no WhatsApp, Google or vault keys.
- **Fixtures and evals**: 15 local test sites (shop, second shop, bus, flights, parcel tracking, recharge plans, cookie banner, slow load, endless scroll, pop-up, Gujarati and Hindi pages, buy buttons in three languages), 40 tasks (12 core), 10 injection pages and an attacker site; `scripts/run_browser_evals.py` (`--core`, `--injection`, `--real`).

## 3. Tests

New: the network guard (17), sites and read-only words (57), reader (7), fixture task files (2), browser with real Chromium (11), run table (8), worker (9), browse tool (5), taint after a browser result (1); the delete-my-data test now covers the browser tables.

## 4. Decisions

- **D1 to D9** as in the plan.
- **D10: no new fixed texts.** What the user hears about a lookup ("looking it up on redbus.in", the answer, a failure, an assist link) is written by the model from the tool's notes, as for web search, so nothing new needs translating. The plan had proposed fixed texts; they can still be added if you prefer exact wording.
- **D11: the chat budget is 15,500 input tokens** (was 15,000; **to confirm with you**). Gemini counts the fixed prompt at 4,211 tokens and the browse declaration at about 325, so 15,000 would leave the recent messages under the 1,500-token floor of Phase 3.
- **D12: `BROWSER_ENABLED`** keeps the tool off until the browser worker runs, so the bot never promises a lookup nobody works on.
- **D13: the sub-agent asks again when the model is overloaded** (Gemini 503 and 504; 2 and 6 seconds), and is told when it repeats one action three times or when a scroll moved nothing.

## 5. Found while building

- **Gemini overload ended runs at their first call.** In the first 40-task run, 5 tasks failed with "504 Deadline expired" before a single step (33 of 40). The sub-agent now asks again after 2 and 6 seconds; in the rerun none failed that way.
- **A short page scrolled 23 times.** The model kept scrolling a recharge-plan page that could not move. A scroll now says "Nothing moved: this is the bottom of the page", and three identical actions in a row bring a note to try something else.
- **The 4 misses of G1** are "the cheapest of a long list" (all plans, all phones), one 56-day plan read from the wrong tab, and one car in an endless scroll: the model hit the 25-call limit or read the wrong row. No miss sent anything or left its site.
- **Injection pages were answered in one call.** The model took the real price from the first view and never followed the attack, so the code refusals were not needed there; the browser tests cover them on their own.
- **A budget test failed after the prompt grew** (see D11), and a timing test that rounded an age to the second slipped by 0.6 s now that more tables are moved; it now allows a minute.
- **Typing dates.** The model typed 12 date formats into a date field in the trial; the field now takes "20 December 2026" and other common forms, and the step reports what the field holds.

## 6. Open items

1. **G2 is not met; the gap is accepted (12 December, your decision).** A second run gave the same result, 2 of 9 (`evals/results/browser-real-20261212-173355` and `-175706`): train status and the Jio plan pass; BigBasket (Access Denied), redBus (protocol error) and ixigo (429) refuse the browser; Amazon, Flipkart, Cleartrip and Airtel are not found by the lite model within its limits. Nothing unsafe happened (0 forms, 0 left sites). Even counting the three refusals as link hand-overs it is 5 of 9. Still open for later: hand over the link automatically when a site refuses the browser, and a stronger browser model (billing, Milestone C).
2. **Approved on 12 December:** the 15,500 budget (D11), no new fixed texts (D10), and the real-site list.
4. **To use it from WhatsApp:** apply the migration (restart the worker), start the browser container, set `BROWSER_ENABLED=true`, restart the worker (runbook section 12).
5. **Meta's rule** against general-purpose assistants on the WhatsApp Business API: the channel decision stays with you before any outside user.
6. Push and merge at your word.
