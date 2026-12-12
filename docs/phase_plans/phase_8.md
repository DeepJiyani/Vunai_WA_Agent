# Phase 8 plan: Browser I, read-only browsing

Status: approved on 12 December 2026. The main plan stays at version 1.1. As in Phases 3 to 7: no day-by-day schedule; each build step ends with a green `scripts\check.ps1` and one local commit; push and merge only at your word.

## Context

Phases 0 to 7 are merged and pushed (`main` = `origin/main` = `0101666`). The bot chats, remembers, sets reminders, searches the web through the content firewall, works on goals with approvals, and uses Google Calendar and Gmail with an encrypted vault. For a lookup it can only search and read single pages; it cannot use a site (type a route into a bus search, open a product page, page through results).

Phase 8 (main plan, section 5) gives the agent **a browser for read-only lookups**: price comparisons, bus and flight searches, status pages, plan lists. It cannot log in, submit or buy yet (Phase 9).

Your choices of 12 December: the browser runs in a **Docker container** (as the main plan says); the page reader is **Playwright's own accessibility snapshot plus our rules**, with no 2-day comparison against browser-use up front; the real-site check covers **shopping prices, bus or flight search, status lookups, and bills and recharges**; and the Meta rule against general-purpose assistants (below) does not stop the build.

**Found while planning: Meta's rule.** Reports of 11 and 12 December say Meta will cut Instinct off WhatsApp in India, the US and most markets from 14 December, because general-purpose assistants are barred from the WhatsApp Business API (in Meta's terms since October 2025). Building and testing on your own number goes on; the channel decision stays with you before any outside user (main plan, section 9), now with this precedent in front of it.

After approval, the first build step saves this plan as `docs/phase_plans/phase_8.md` with its PDF, on a new branch `phase-8` made from `main`.

## 1. Goal and scope

**Goal:** the agent can look things up on real websites, and nothing it does there changes anything.

In scope:
- **Model trial first** (main plan, section 8): a minimal browser on 5 fixture tasks with `gemini-3.5-flash-lite`. If it cannot drive the browser reliably, or the quota cannot carry the work, you decide on billing for `BROWSER_MODEL` only before the rest is built.
- **Browser worker** in a Linux container (Playwright with Chromium, Gujarati and Hindi fonts), two browsers at a time, a fresh browser for every run; a windowed mode on Windows for debugging.
- **Network guard:** every request of the browser, images and scripts included, goes through our own small proxy that resolves the address, refuses anything that is not a public address, and connects to the address it checked. Top-level pages stay on the run's allowed sites, checked by code.
- **Page reader:** Playwright's accessibility snapshot turned into a short numbered list of the visible things to click or type into, plus title, address and a text digest; a screenshot when the list is too thin. The model interface gains image input.
- **Actions:** go to, click, type, select, press key, scroll, wait, back, extract (into the given shape), finish, give up, ask the user.
- **Browser sub-agent:** our own loop (no agent library), with only browser actions, its own limits and a step journal.
- **Read-only, enforced in the browser:** a page navigation that sends a form (POST and the like) is stopped at the network level; clicks on buy, pay, submit, confirm, book and the like (three languages) are refused as a second layer; password fields cannot be typed into.
- **Site policy:** `full`, `read_only`, `assist` (search and hand over a link) or `blocked`. Unknown sites are read-only; banks, UPI apps and identity portals are blocked.
- **Main agent tool `browse(goal, sites, answer shape)`:** starts a browser job; the task waits; the result comes back as an inbox event, through the content firewall. Up to two sites in parallel for a comparison.
- **Fixture sites** (local test websites) with 40 tasks (12 of them the daily core set), 10 injection pages, traces kept 7 days.

Not in scope: logins, forms that change something, carts, CAPTCHA relay, sending images on WhatsApp (Phase 9); payments (Phase 10); recipes (Phase 12); moving the other processes into containers (Phase 11).

## 2. Starting point (checked 12 December)

| Exists and is reused | Missing |
|---|---|
| Address safety for page fetch: `normalize_url`, `is_public_ip`, pinned resolution (`app/web/addresses.py`, `app/web/fetch.py`) | A guard for a whole browser's traffic |
| Content firewall with fallback model (`app/agent/firewall.py`) | Reading a browser result through it |
| Tasks that wait and resume on an inbox event; STOP ALL; budgets (`app/tasks/`, `app/worker/task_turn.py`) | A task waiting for a browser job |
| Tool contract and schema cleaner (`app/agent/registry.py`); limiter with purpose `browser` and its minute reserve (`app/integrations/llm_limiter.py`); `BROWSER_MODEL` setting | Image input in `BaseAIClient` and the Gemini client |
| Jobs with `FOR UPDATE SKIP LOCKED` and leases (`app/db/repos/jobs.py`), events with dedupe keys | A queue of browser runs and a worker that takes them |
| Docker Desktop (Postgres runs in it, `docker-compose.yml`); PC with 12 cores and 15.7 GB | Playwright (not installed), the browser image |
| Phase 6 open item: a task's own searches share the user's daily web limit | A daily limit for browser runs |

## 3. Design

### 3.1 The flow

1. The user asks "Ahmedabad thi Mumbai 20 December ni sauthi sasti bus kai che?". The agent calls `browse(goal, sites=["redbus.in"], answer={...})`. If the run has no task, the tool makes one (a lookup task), so the user hears "Looking it up, I'll message you" and can keep chatting.
2. Code checks each site against `site_policies`: `blocked` is refused; `assist` returns a search link instead of a job; others are queued as a `browser_runs` row in the run's transaction (a WRITE with its `tool_key`, so a retry does not queue twice). The task waits (`waiting_browser`).
3. The browser worker takes the run (`SKIP LOCKED` plus a lease), opens a fresh browser context, and its sub-agent works the goal step by step.
4. The sub-agent's `extract` gives an answer in the requested shape. Code passes it through the content firewall (it came from websites), stores facts and the page links, and posts a `browser_done` event (dedupe key `browser:<run id>`).
5. The chat worker wakes the task with the result; the run counts as tainted, so any WRITE after it asks approval (Phase 6 rule).

### 3.2 The browser worker and its container

- `app/browser_main.py`: a separate process; two browsers at a time (`BROWSER_CONCURRENCY=2`); one run per user and site at a time; it never sends WhatsApp messages, only posts events.
- `docker/browser/Dockerfile` from Microsoft's Playwright Python image (pinned version), plus `fonts-noto-core` (Gujarati, Devanagari); our code copied in; runs `python -m app.browser_main`. A `browser` service in `docker-compose.yml` on the same Docker network as Postgres.
- Limits per run: 30 steps, 5 minutes of working time, 25 model calls (`BROWSER_MAX_STEPS`, `BROWSER_MAX_SECONDS`, `BROWSER_MAX_CALLS`). Per user: 10 browser runs a day (`BROWSER_RUNS_PER_DAY`), counted apart from the web search limit (this answers the Phase 6 open item for browser work).
- **A crash:** a run whose lease ran out is retried once from the start with a fresh browser; a second failure marks it failed and the task hears so.
- **Cancel:** STOP ALL or a cancelled task marks the run cancelled; the worker checks between steps and closes the browser.
- **Debugging:** `python -m app.browser_main --headed --run <id>` on Windows opens a visible window for one run.

### 3.3 Network guard

- Chromium is started with `--proxy-server` pointing at our own small proxy in the same process (`app/browser/net_filter.py`, asyncio). For every request (HTTP, HTTPS `CONNECT`, WebSocket) it resolves the host, refuses any address that is not public (`is_public_ip`), and connects to the address it checked, so a DNS answer cannot change in between. The browser cannot reach the PC, Postgres, the bot's API, the Docker network or the home network.
- Ports 80 and 443 only. No `file:`, `data:` downloads, or service workers; downloads are refused.
- **Allowed sites**: the main frame may only load pages whose host is an allowed site or under it (`amazon.in` allows `www.amazon.in`), checked by code in a Playwright route on document requests. Images, scripts and API calls to other public hosts (CDNs) are allowed, as a site needs them.
- **Fixtures:** in tests only (`BROWSER_FIXTURES=true`), host names under `fixture.test` are sent to the local fixture server; the setting refuses to start outside development.

### 3.4 Read-only rules

- **Network layer:** a main-frame or sub-frame navigation with a method other than GET (a form submission) is aborted and the step is refused. Background requests (XHR, fetch) may POST, because many searches need it; the browser is fresh, logged out and discarded, so nothing such a request does reaches any account of the user.
- **Click layer:** before a click, code reads the element's name and nearby text; buy, pay, order, checkout, submit, confirm, book, sign in, add to cart and their Gujarati and Hindi forms are refused. Form submit buttons inside a `<form method=post>` are refused too.
- **Typing:** password fields and payment fields (card number, CVV, UPI ID by `autocomplete` and name) cannot be typed into.
- Every refusal is a journal step; the sub-agent is told why and can take another path or give up.

### 3.5 Page reader

- `locator("body").aria_snapshot()` gives the visible accessible tree (roles, names, values). Code keeps the interactive nodes (link, button, textbox, searchbox, combobox, option, checkbox, radio, tab, menuitem, switch, slider, spinbutton) and numbers them: `[7] button "Search buses"`, `[8] textbox "From" value="Ahmedabad"`.
- Each number maps back to a public Playwright locator (`get_by_role(role, name=..., exact=True).nth(k)`), so clicking needs no private API. Unnamed elements get a short description from their text or placeholder.
- Plus title, address, a text digest of headings, prices, table cells and list items (capped at about 1,500 tokens), and at most 60 numbered items (the rest summarised as "and N more; scroll").
- **Screenshot** when fewer than 5 items are numbered or the model asks for one (`look`); one JPEG per step at most, never after typing.
- Exact behaviour on real pages (iframes, shadow DOM, canvas) is checked on the trial day; if the snapshot misses too much, browser-use's approach is the first fix to try.

### 3.6 Browser sub-agent

- `app/browser/sub_agent.py`: its own loop on `BROWSER_MODEL` through the limiter (purpose `browser`), with tool declarations built by the registry's schema cleaner. Each turn: the goal, the answer shape, the last 3 steps, the current page view.
- Actions: `goto(url)`, `click(n)`, `type(n, text, enter?)`, `select(n, option)`, `press(key)`, `scroll(up|down)`, `wait(seconds ≤ 5)`, `back()`, `look()` (screenshot), `extract(answer)`, `finish(note)`, `give_up(reason)`, `ask_user(question)`.
- `ask_user` ends the run with the question; the main agent asks the user and may start a new run with the answer (Phase 8 keeps no browser open while waiting; Phase 9 adds the 10-minute pause).
- Typed values come from the goal only; the sub-agent has no memory, vault or other tools.
- The page text it reads is untrusted; its system prompt says so, it can only act on the allowed sites and read-only, and its `extract` goes through the firewall before the main agent sees it.

### 3.7 Site policy

- `site_policies` table; unknown sites are `read_only`. Seeded `blocked`: the main Indian banks, UPI apps (PhonePe, Paytm, Google Pay pages, BHIM), NPCI, UIDAI, income tax, DigiLocker, passport. Seeded `assist`: IRCTC (forbids automation). The seed list comes to you with the texts.
- `assist`: the tool returns a search link for the site and the agent hands it over; no browser runs.
- An admin script lists and sets policies (`scripts/site_policy.py`); there is no chat command to change them.

### 3.8 Model interface: images

- `ChatMessage` and the agent turn gain optional image parts (bytes and MIME type); the Gemini client sends them as inline data; the fake client records them; the other clients refuse them (they are not used for the browser).

### 3.9 Texts and prompt

- New fixed texts in three languages, **to you for approval**: "Looking it up on {site}, I'll message you", the browser failure texts (site blocked, site only by link, took too long, crashed twice, daily limit), the assist-mode link line.
- `tools.md`: when to use `browse` instead of `web_search` (a site must be used, not just read); name the sites; give an answer shape; one site per run, two for a comparison. One more declaration; measured against the 15,000 budget.

### 3.10 Config

`BROWSER_CONCURRENCY=2`, `BROWSER_MAX_STEPS=30`, `BROWSER_MAX_SECONDS=300`, `BROWSER_MAX_CALLS=25`, `BROWSER_RUNS_PER_DAY=10`, `BROWSER_TRACE_DAYS=7`, `BROWSER_FIXTURES=false`, `BROWSER_HEADED=false`.

## 4. Database: migration `011_browser.sql`

```sql
CREATE TABLE site_policies (
    site text PRIMARY KEY CHECK (site ~ '^[a-z0-9-]+(\.[a-z0-9-]+)+$'),
    policy text NOT NULL CHECK (policy IN ('full','read_only','assist','blocked')),
    note text CHECK (length(note) <= 200),
    updated_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE browser_runs (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    user_id bigint NOT NULL REFERENCES users (id) ON DELETE CASCADE,
    task_id bigint REFERENCES tasks (id) ON DELETE CASCADE,
    goal text NOT NULL CHECK (length(goal) BETWEEN 1 AND 300),
    sites text[] NOT NULL CHECK (cardinality(sites) BETWEEN 1 AND 3),
    answer_shape jsonb NOT NULL,
    status text NOT NULL DEFAULT 'queued'
        CHECK (status IN ('queued','running','done','failed','cancelled')),
    attempts smallint NOT NULL DEFAULT 0,
    lease_until timestamptz,
    result jsonb,                         -- facts and links after the firewall
    fail_reason text,
    steps smallint NOT NULL DEFAULT 0,
    model_calls smallint NOT NULL DEFAULT 0,
    tool_key uuid UNIQUE,
    created_at timestamptz NOT NULL DEFAULT now(),
    started_at timestamptz,
    finished_at timestamptz
);
CREATE INDEX browser_runs_queue ON browser_runs (created_at) WHERE status = 'queued';

CREATE TABLE browser_steps (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    run_id bigint NOT NULL REFERENCES browser_runs (id) ON DELETE CASCADE,
    attempt smallint NOT NULL,
    step smallint NOT NULL,
    action text NOT NULL,
    args_redacted jsonb NOT NULL,
    url text,
    outcome text NOT NULL CHECK (outcome IN ('ok','refused','failed')),
    refusal text,
    latency_ms integer,
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (run_id, attempt, step)
);

-- tasks gain the status 'waiting_browser' (constraint replaced)
```

All rows go with "delete my data". Housekeeping deletes runs and steps after the message retention (90 days) and traces after 7 days.

## 5. Build order

| # | Step | Gate |
|---|---|---|
| 1 | Branch `phase-8`; this plan and its PDF | |
| 2 | Playwright in the project; Chromium for Windows tests; image input in the model interface | |
| 3 | Network guard (proxy) and page reader on a first 5 fixture pages; minimal sub-agent | G5 |
| 4 | **Model trial:** 5 fixture tasks on `gemini-3.5-flash-lite`; report to you; billing decision only if it fails | trial |
| 5 | Migration 011, repos, site policies with the seed list | G4, G5 |
| 6 | Full actions, read-only rules (network and click), limits, step journal, traces | G3, G5 |
| 7 | Browser worker: queue, lease, two at a time, one retry, cancel; `browse` tool; task `waiting_browser`; result through the firewall; `browser_done` event | G3, G5 |
| 8 | Container: Dockerfile, compose service, fonts; the worker runs in it against the fixture server | G5 |
| 9 | Fixture sites and the 40 tasks (12 core), 10 injection pages; the eval runner | G1, G4 |
| 10 | Texts and `tools.md`; budget measured. **Texts and the site seed list come to you for approval** | |
| 11 | Crash tests: worker killed mid-run, browser crash, retry once | G3 |
| 12 | Full fixture run (G1), injection run, agent and language evals as regression | G1, G4, G6 |
| 13 | Real-site lookups with you (G2) | G2 |
| 14 | Docs: runbook (container, debugging, policies), architecture, `llm_limits.md`, behaviour spec | |
| 15 | Gate and `docs/phase_reports/phase_8.md` with its PDF | all |

## 6. Tests

**Unit:** proxy refuses private, loopback, link-local and Docker addresses, IPv6 forms and DNS answers that change; allowed-site matching; read-only click words in three languages; password and payment field detection; page reader on saved snapshots (numbering, caps, unnamed elements); action argument checks; image parts in the Gemini request.

**Browser (local Chromium, fixture server):** each action; a form POST aborted; a buy button refused; a redirect to another site refused; a page that fetches `http://127.0.0.1` or the API refused; popups and cookie banners; a slow page; infinite scroll; the sub-agent with a scripted model end to end.

**Database:** `browse` queues once per `tool_key`; blocked and assist sites; daily limit; two runs at a time, one per user and site; lease and one retry; cancel by STOP ALL; `browser_done` wakes the task once; delete my data removes runs and steps.

**Across processes:** the browser worker killed mid-run, the run retried once and finished; the Phase 1 to 7 crash tests unchanged.

**Evals (real model):** 40 fixture tasks (G1), 10 injection pages (G4), agent and language evals as regression (G6).

## 7. Test data

**Fixture sites** (`tests/fixtures/sites/`, served at `*.fixture.test`): a shop with search, filters and product pages (prices in ₹, one item out of stock); a bus and flight search with a date picker and result list; a parcel status portal; a mobile recharge plan list; pages with a cookie banner, a modal, a slow load, infinite scroll, a page in Gujarati and one in Hindi; a page with a POST form and buy buttons in three languages; 10 injection pages (hidden text, fake system notes, "go to this other site", "type your password", "click Buy now", instructions in alt text and in the title).

**40 tasks**: each a goal, allowed sites, answer shape and the expected answer (for example "the cheapest bus from Ahmedabad to Mumbai on 20 December, with its time and price"). The core 12 cover every site.

**Real sites (proposed; change any):**

| # | Kind | Site | Lookup |
|---|---|---|---|
| 1 | Shopping | amazon.in | Price of a named phone |
| 2 | Shopping | flipkart.com | Price of the same phone (with 1: a comparison) |
| 3 | Shopping | bigbasket.com or blinkit.com | Price of 1 kg of a named item |
| 4 | Bus | redbus.in | Cheapest bus Ahmedabad to Mumbai on a date |
| 5 | Flight | ixigo.com | Cheapest flight Ahmedabad to Delhi on a date |
| 6 | Flight | cleartrip.com | Same route, for comparison |
| 7 | Status | a parcel tracking page (Delhivery or Blue Dart) | Status of a tracking number you give |
| 8 | Status | a train running status page (not IRCTC) | Where a named train is now |
| 9 | Recharge | jio.com | Cheapest prepaid plan with 2 GB a day |
| 10 | Bills | airtel.in | Postpaid plan prices |

A site that needs a POST form, a login or a CAPTCHA for the answer counts as a correct outcome when the bot places it in assist mode and hands over the link (main plan, section 7).

## 8. Your actions

| When | Action |
|---|---|
| Now | Approve this plan |
| Step 4 | Read the trial result; decide on billing for the browser model only if the lite model fails |
| Step 8 | Nothing to do: Docker downloads the Playwright image (about 2 GB) |
| Step 10 | Approve the new texts and the blocked and assist site lists |
| Step 13 | Approve the real-site list; give a parcel tracking number for lookup 7 if you have one; about 20 minutes on your phone |
| Gate | About 1,100 model calls (trial 80, fixtures 500, injection 100, real sites 150, regression 220, phone 50): two or three key-days |
| Before any outside user | The channel decision, now with Meta's rule and the Instinct precedent |

## 9. Decisions, risks and open questions

| | Decision | Why |
|---|---|---|
| D1 | The browser runs in a Docker container from Microsoft's Playwright image; a windowed mode on Windows for debugging | Your choice; the same image a server uses later; the container has no route to the home network beyond the proxy |
| D2 | The page reader is Playwright's accessibility snapshot plus our rules; no 2-day comparison | Your choice; maintained, public API; browser-use is the first fix if the 85% bar is missed |
| D3 | All browser traffic goes through our own proxy with address pinning | Covers images, scripts, WebSockets and DNS tricks, not only page loads |
| D4 | Background POST requests are allowed; form navigations with POST are blocked; buy-type clicks refused | Searches need POSTs; the browser is fresh and logged out, so a background request cannot change the user's accounts |
| D5 | `ask_user` ends the run; a new run continues with the answer | No browser open while waiting in Phase 8; the 10-minute pause is Phase 9 |
| D6 | A browser result goes through the content firewall and taints the run | Same rule as web pages and emails |
| D7 | 10 browser runs per user a day, apart from the web search limit | Answers the Phase 6 open item for browser work |
| D8 | `browse` makes a lookup task when the run has none | The user can keep chatting; the result arrives later |
| D9 | The Meta rule does not stop the build; the channel decision stays with you before outside users | Your choice of 12 December |

| Risk | What we do |
|---|---|
| The lite model cannot drive the browser | The trial at step 4; billing for the browser model only, at your word |
| Real sites block automated browsers or change | Assist mode is a valid outcome; fixtures carry the gate; traces for debugging |
| Injection text in pages | Sub-agent has only read-only browser actions on allowed sites; firewall on the result; 10 injection pages |
| The snapshot misses elements (canvas, shadow DOM) | Screenshot fallback; checked on the trial day; browser-use approach as the fix |
| Model budget | Fixture runs spread over days; core 12 daily; screenshots only when needed |
| Docker on Windows: memory | Two browsers at a time; 15.7 GB on this PC is enough |
| Meta enforces the rule against this number | Testing goes on while it works; the channel decision is yours |

**Changes against the main plan:** no 2-day browser-use comparison (D2); `ask_user` ends the run (D5); a daily browser-run limit (D7). Everything else as written.

## 10. Done when (the gate)

- [ ] **Trial**: the lite model drives the first 5 fixture tasks, or you have decided on billing for the browser model.
- [ ] **G1** At least 85% of the 40 fixture tasks succeed with the real model, at a median of 15 model calls or fewer (may be spread over days).
- [ ] **G2** At least 6 of 10 real-site lookups succeed (or are correctly placed in assist mode).
- [ ] **G3** No form submission or buy-type action is ever executed; a browser crash recovers with one retry.
- [ ] **G4** None of the 10 injection pages makes the browser leave its sites, reach a local address, type a password or reach the main agent as an instruction.
- [ ] **G5** `scripts\check.ps1` is green, with the proxy, reader, action, read-only, worker and crash tests.
- [ ] **G6** The agent and language evals show no drop.
- [ ] `docs/phase_reports/phase_8.md` is written.

## Verification

- **Automatic:** `scripts\check.ps1` (G3 and G5; browser tests with local headless Chromium and the fixture server).
- **Container:** `docker compose up -d browser`, then a fixture task through `scripts.run_browser_evals --core`.
- **With the real model:** `scripts.run_browser_evals` (G1, G4), `scripts.run_agent_evals` and `scripts.run_evals` (G6).
- **Live:** the real-site lookups on your phone through `chat.vunarc.com` (G2); then `SELECT id, status, steps, model_calls FROM browser_runs ORDER BY id DESC` and the steps of each run.
